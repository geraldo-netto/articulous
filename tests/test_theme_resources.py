"""THEME-001: installed resource provenance and neutral Articulous rendering."""
import hashlib
import re
import random
from importlib.resources import files
import lxml.etree as etree
import lxml.html as html
import pytest
from articulous.engines import LxmlEngine
from articulous.theme_resources import code_resources, prism_provenance


def test_theme001_one_owner_and_pinned_dependency_bytes():
    root = files('articulous').joinpath('theme_assets')
    manifest = prism_provenance()
    assert manifest['version'] == '1.30.0'
    assert manifest['approved_dependency_boundary']
    for name, expected in manifest['files'].items():
        assert hashlib.sha256(root.joinpath(name).read_bytes()).hexdigest() == expected
    assert root.joinpath(manifest['patch']).read_text().startswith('--- prismjs-1.30.0/')
    resources = tuple(code_resources())
    assert len({entry.path for entry in resources}) == len(resources)
    assert any(entry.path.endswith('content.xsl') for entry in resources)
    assert root.joinpath('contracts/code-blocks.d.ts').read_text().find('CodeBlockController') >= 0


def neutral_stylesheet(tmp_path):
    for resource in code_resources():
        target = tmp_path / resource.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(resource.content)
    stylesheet = tmp_path / 'neutral.xsl'
    stylesheet.write_text('''<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
<xsl:include href="xsl/components/articulous/content.xsl"/>
<xsl:template match="/"><html><body><xsl:apply-templates select="root/node()" mode="content"/></body></html></xsl:template>
<xsl:template match="pre" mode="content"><xsl:call-template name="render-code-block"><xsl:with-param name="copy-label" select="'Copiar'"/><xsl:with-param name="success-label" select="'Listo'"/><xsl:with-param name="error-label" select="'Error'"/></xsl:call-template></xsl:template>
<xsl:template match="p" mode="content"><xsl:call-template name="render-paragraph"><xsl:with-param name="paragraph-class" select="'paragraph'"/></xsl:call-template></xsl:template>
</xsl:stylesheet>''')
    return stylesheet


def test_theme001_neutral_sanitized_rendering(tmp_path):
    stylesheet = neutral_stylesheet(tmp_path)
    output = tmp_path / 'neutral.html'
    LxmlEngine().run(b'<root><p onclick="bad()">Safe</p><p><div>Block</div></p><script>bad()</script><a href="javascript:bad()">Link</a><pre><code>\n  exact &amp; text<br/>next\n</code></pre></root>', stylesheet, output)
    document = html.parse(str(output))
    assert not document.xpath('//script | //@onclick | //a/@href')
    assert document.xpath('string(//pre)') == '  exact & text\nnext\n'
    assert document.xpath('//pre/@data-prismjs-copy') == ['Copiar']
    assert document.xpath('//div/@class') == ['paragraph']


@pytest.mark.parametrize('text', ['', ' \t', '\n', ' \n\t\n  exact\n',
                                 '\n' * 5000 + '  example\n', ' \t\n' * 5000,
                                 '\n' + '日本😀' * 65536, '日本😀' * 65536],
                         ids=['empty', 'spaces', 'newline', 'mixed', 'many-lines', 'all-blank', 'wide-unicode', 'visible-unicode'])
def test_review006_leading_lines_have_bounded_recursion(tmp_path, text):
    root = etree.Element('root')
    etree.SubElement(root, 'pre').text = text
    output = tmp_path / 'rendered.html'
    LxmlEngine().run(etree.tostring(root), neutral_stylesheet(tmp_path), output)
    document = html.parse(str(output), parser=html.HTMLParser(encoding='utf-8'))
    assert document.xpath('string(//pre)') == re.sub(r'^(?:[ \t\r]*\n)+', '', text)


def test_review006_wide_markup_preserves_nodes_without_linear_recursion(tmp_path):
    root = etree.Element('root')
    pre = etree.SubElement(root, 'pre')
    for number in range(4096):
        etree.SubElement(pre, 'span', id=f'line-{number}').text = '\n'
    etree.SubElement(pre, 'b').text = '  code & text\n'
    output = tmp_path / 'rendered.html'
    LxmlEngine().run(etree.tostring(root), neutral_stylesheet(tmp_path), output)
    document = html.parse(str(output))
    assert document.xpath('string(//pre)') == '  code & text\n'
    assert document.xpath('//pre/span/@id') == [f'line-{number}' for number in range(4096)]
    assert document.xpath('string(//pre/b)') == '  code & text\n'


def test_code_trim_counts_nested_siblings_and_preserves_markers(tmp_path):
    root = etree.XML(b'<root><pre>\n<a id="first"><b> </b>\n</a>\n<i>  </i>\n'
                     b'<em>  text</em> end\n</pre></root>')
    transform = etree.XSLT(etree.parse(str(neutral_stylesheet(tmp_path))))
    pre = transform(root).xpath("//pre")[0]
    assert "".join(pre.itertext()) == "  text end\n"
    assert [child.tag for child in pre] == ["a", "i", "em"]
    assert pre.xpath("a[@id='first']/b")
    assert pre[-1].tail == " end\n"


def test_code_trim_ignores_comments_and_processing_instructions_kept_by_theme(tmp_path):
    wrapper = neutral_stylesheet(tmp_path)
    preserve = ('<xsl:template match="comment()|processing-instruction()" mode="content" priority="2">'
                '<xsl:copy/></xsl:template>')
    wrapper.write_text(wrapper.read_text().replace('</xsl:stylesheet>', preserve + '</xsl:stylesheet>'))
    transform = etree.XSLT(etree.parse(str(wrapper)))
    root = etree.XML(b'<root><pre><!--comment--><?formatter on?>\n<b>  code</b></pre></root>')
    result = transform(root)
    assert result.xpath("string(//pre)") == "  code"
    assert result.xpath("count(//pre/comment() | //pre/processing-instruction())") == 2


def test_review006_seeded_text_and_markup_boundaries(tmp_path):
    rng = random.Random(6006)
    stylesheet = neutral_stylesheet(tmp_path)
    engine = LxmlEngine()
    output = tmp_path / 'rendered.html'
    for _ in range(128):
        text = ''.join(rng.choice(' \t\r\n') for _ in range(rng.randrange(70)))
        text += rng.choice(('', '  code\n next', '\t世界😀\n', '\r\n '))
        root = etree.Element('root')
        code = etree.SubElement(etree.SubElement(root, 'pre'), 'code')
        for offset in range(0, len(text), 3):
            etree.SubElement(code, 'span', title=str(offset)).text = text[offset:offset + 3]
        engine.run(etree.tostring(root), stylesheet, output)
        document = html.parse(str(output), parser=html.HTMLParser(encoding='utf-8'))
        expected = re.sub(r'^(?:[ \t]*[\r\n])+', '', text)
        assert document.xpath('string(//pre)') == expected.replace('\r\n', '\n').replace('\r', '\n')
        assert document.xpath('//span/@title') == list(map(str, range(0, len(text), 3)))


@pytest.mark.parametrize('upper', [False, True], ids=['lowercase', 'uppercase'])
def test_review29_24_code_toolbar_keeps_configured_labels(tmp_path, upper):
    expected = {'data-toolbar-order': 'copy-to-clipboard', 'data-prismjs-copy': 'Copiar',
                'data-prismjs-copy-success': 'Listo', 'data-prismjs-copy-error': 'Error'}
    root = etree.Element('root')
    pre = etree.SubElement(root, 'pre', id='sample', attrib={'class': 'example', 'data-topic': 'demo'})
    for name in expected:
        pre.set(name.upper() if upper else name, 'stale')
    etree.SubElement(pre, 'code').text = 'some code'
    output = tmp_path / 'code.html'
    LxmlEngine().run(etree.tostring(root), neutral_stylesheet(tmp_path), output)
    tag = re.search(rb'<pre\b[^>]+>', output.read_bytes())
    assert tag is not None
    for name in expected:
        assert tag[0].lower().count(name.encode() + b'=') == 1
    actual = html.parse(str(output)).xpath('//pre')[0].attrib
    assert {name: actual[name] for name in expected} == expected
    assert (actual['id'], actual['class'], actual['data-topic']) == ('sample', 'example', 'demo')


def test_review28_55_stock_prism_files_have_upstream_provenance():
    manifest = prism_provenance()
    maintained = manifest['maintained_plugin']['path']
    expected = {k: v for k, v in manifest['files'].items() if k != maintained}
    assert manifest['upstream_unmodified'] == expected
    assert set(manifest['upstream_sources']) == set(expected)
    assert manifest['upstream_sources']['assets/vendor/prism/LICENSE'] == 'LICENSE'
    for asset, upstream in [('light', 'themes/prism.css'), ('dark', 'themes/prism-tomorrow.css'),
                            ('toolbar', 'plugins/toolbar/prism-toolbar.css')]:
        assert manifest['upstream_sources'][f'assets/css/vendor/prism/{asset}.css'] == upstream


@pytest.mark.parametrize('method', ['xml', 'html'])
def test_review28_70_code_blocks_omit_unused_exslt_namespace(tmp_path, method):
    wrapper = neutral_stylesheet(tmp_path)
    source = etree.parse(str(wrapper))
    etree.SubElement(source.getroot(), '{http://www.w3.org/1999/XSL/Transform}output', method=method)
    transform = etree.XSLT(source)
    markup = etree.XML(b'<root><pre><code>\nvalue</code></pre></root>')
    result = transform(markup)
    assert result.xpath('string(//pre)') == 'value'
    assert b'xmlns:exsl=' not in bytes(result)


@pytest.mark.parametrize("first,last,wrapper", [
    ("DiV", "i", "div"), ("span", "SeCtIoN", "div"), ("span", "i", "p"),
])
def test_nested_paragraph_classification_keeps_early_late_and_inline_children(tmp_path, first, last, wrapper):
    root = etree.Element("root")
    nested = etree.SubElement(root, "p")
    for _ in range(20):
        nested = etree.SubElement(nested, "span")
    etree.SubElement(nested, first).text = "first"
    etree.SubElement(nested, last).text = "last"
    transform = etree.XSLT(etree.parse(str(neutral_stylesheet(tmp_path))))
    output = transform(root)
    assert output.xpath("name(//body/*[1])") == wrapper
    assert output.xpath("//body//text()") == ["first", "last"]


def test_block_paragraph_merges_ascii_case_variants_into_wrapper_class(tmp_path):
    import random

    rng = random.Random(30_136)
    output = tmp_path / "neutral.html"
    stylesheet = neutral_stylesheet(tmp_path)
    root = etree.Element("root")
    expected = []
    variants = [("class",), ("CLASS",), ("CLASS", "class", "cLaSs")]
    for _ in range(20):
        variants.append((_class_attribute_case(rng),))
    for attributes in variants:
        values = {name: "authored" + str(index) for index, name in enumerate(attributes)}
        block = etree.SubElement(root, "p", values)
        etree.SubElement(block, "div")
        expected.append("paragraph " + " ".join(values.values()))
    LxmlEngine().run(etree.tostring(root), stylesheet, output)
    assert html.parse(str(output)).xpath("//body/div/@class") == expected
    assert len(re.findall(rb"\bclass=", output.read_bytes(), re.IGNORECASE)) == len(expected)


def _class_attribute_case(rng):
    return "".join(rng.choice((letter, letter.upper())) for letter in "class")


@pytest.mark.parametrize("theme", ["", "  ", "paragraph", " base  paragraph "])
def test_wrapper_omits_empty_classes_and_separates_tokens_once(tmp_path, theme):
    stylesheet = neutral_stylesheet(tmp_path)
    stylesheet.write_text(stylesheet.read_text().replace("'paragraph'", repr(theme)))
    transform = etree.XSLT(etree.parse(str(stylesheet)))
    root = etree.Element("root")
    expected = []
    rng = random.Random(30137)
    for value in [None, "", " ", "red", "red blue", *rng.choices([" ", " red ", "\tred\nblue "], k=14)]:
        attrs = {} if value is None else {"class": value}
        etree.SubElement(etree.SubElement(root, "p", attrs), "div")
        expected.append(" ".join((theme + " " + (value or "")).split()) or None)
    assert [node.get("class") for node in transform(root).xpath("//body/div")] == expected


def test_skipped_wide_code_prefix_preserves_nested_markup_and_final_indent(tmp_path):
    root = etree.Element("root")
    pre = etree.SubElement(root, "pre")
    for number in range(1024):
        span = etree.SubElement(pre, "span", title=str(number))
        span.text = " "
        etree.SubElement(span, "b", id=f"bold-{number}").text = "\t\n"
        span.tail = " "
    etree.SubElement(pre, "i").text = "\t  code"
    transform = etree.XSLT(etree.parse(str(neutral_stylesheet(tmp_path))))
    result = transform(root)
    assert result.xpath("string(//pre)") == " \t  code"
    assert result.xpath("//pre/span/@title") == list(map(str, range(1024)))
    assert result.xpath("//pre/span/b/@id") == [f"bold-{n}" for n in range(1024)]


def test_fuzz_code_line_breaks_across_inline_markup(tmp_path):
    transform = etree.XSLT(etree.parse(str(neutral_stylesheet(tmp_path))))
    rng = random.Random(35103)
    for count in (0, 1, 2, 1024, *[rng.randrange(8) for _ in range(16)]):
        prefix = ''.join(rng.choices(('&#13;', '&#10;', '&#13;<b>&#10;</b>'), k=count))
        root = etree.XML(f'<root><pre>{prefix}<i>  </i>text&#13;next</pre></root>')
        pre = transform(root).xpath('//pre')[0]
        assert ''.join(pre.itertext()) == '  text\rnext'


def test_leading_whitespace_prefix_boundary(tmp_path):
    transform = etree.XSLT(etree.parse(str(neutral_stylesheet(tmp_path))))
    for offset in (0, 1, 4094, 4095, 4096, 4097, 8192):
        root = etree.Element('root')
        pre = etree.SubElement(root, 'pre')
        pre.text = '\n' * offset + '  λ' + 'x' * 32768
        assert transform(root).xpath('string(//pre)') == '  λ' + 'x' * 32768
