"""BUILD-037: detached canonical references from one borrowed parsed document."""
import random
from lxml import html
from articulous import site_validation


def test_build037_existing_document_extracts_exact_detached_facts():
    source = ('<html><head><base href="/base/"><link rel="canonical" href="/page/">'
              '<meta property="og:image" content="/image.svg"></head><body>'
              '<a id="live" name="old-anchor" href="next?q=1#x">link</a>'
              '<img src="asset.svg"><template><a href="inert" id="hidden">template</a></template>'
              '</body></html>')
    document = html.fromstring(source)
    references = site_validation.page_references(document)
    assert references.canonicals == ('/page/',)
    assert references.links == ('/page/', '/image.svg', 'next?q=1#x', 'asset.svg')
    assert references.anchors == frozenset(('live', 'old-anchor'))
    assert references.base_href == '/base/'
    assert all(type(value) is str for value in references.links)
    document.clear()
    assert references.base_href == '/base/'
    assert references.anchors == frozenset(('live', 'old-anchor'))


def test_native_references_match_borrowed_xpath_projection():
    randomizer = random.Random(30066)
    elements = (
        '<base href="" src="base-src"><base href="later">',
        '<link rel="alternate CANONICAL" href="first"><link href="" rel="canonical">',
        '<meta content="social" name="twitter:image" href="a" src="b">',
        '<meta src="c" content="open" property="og:image" href="d">',
        '<a name="named" src="first" href="second" id="anchor"></a>',
        '<template id="hidden" src="hidden"><a href="x" id="hidden"></template>',
        '<link href="other" rel="canonical&#160;link">',
        '<p href src id><img name="image" src="&#0;"><!--comment-->',
        '<div class="ordinary"></div>', '<body>', '</head>', '<a href="',
    )
    for _ in range(250):
        source = '<html><head>' + ''.join(randomizer.choices(elements, k=randomizer.randrange(1, 15)))
        document = html.fromstring(source)
        expected = site_validation.page_references(document)
        actual = site_validation._native_references(document)
        document.clear()
        assert actual == expected
        assert all(type(value) is str for value in (*actual.links, *actual.canonicals, *actual.anchors))


def test_build037_reference_projection_does_not_require_concrete_parser_types():
    class EmptySource:
        def xpath(self, expression):
            return ()
    references = site_validation.page_references(EmptySource())
    assert references == ((), (), frozenset(), None)


def test_social_images_inside_templates_are_inert():
    import lxml.etree as etree

    rng = random.Random(33050)
    for count in (0, 1, 2, 16, *[rng.randrange(32) for _ in range(24)]):
        root = etree.Element('html')
        for index in range(count + 1):
            parent = etree.SubElement(root, 'template') if index else root
            head = etree.SubElement(parent, 'head')
            etree.SubElement(head, 'meta', property='og:image', content=f'og-{index}')
            etree.SubElement(head, 'meta', name='twitter:image', content=f'tw-{index}')
        assert site_validation.page_references(root).links == ('og-0', 'tw-0')
        assert site_validation._native_references(root).links == ('og-0', 'tw-0')


def test_late_template_uses_only_the_template_aware_extractor(monkeypatch):
    def unexpected(*args):
        raise AssertionError('duplicate attribute extraction')

    from types import SimpleNamespace
    monkeypatch.setattr(site_validation, '_NATIVE_QUERIES', SimpleNamespace(compiled=(unexpected,)))
    doc = html.fromstring('<div>' + '<a href="live"/>' * 200 + '<template><a href="inert"/></template></div>')
    assert site_validation._native_references(doc).links == ('live',) * 200


def test_empty_template_preserves_head_and_body_projection():
    markup = ('<html><head><base href="/first/"><base href="/second/">'
              '<link rel="alternate CanoniCAL" href="ok"><meta name="twitter:image" content="image">'
              '</head><body><a id="anchor" href="next"></a>{}</body></html>')
    native, fallback = (site_validation._native_references(html.fromstring(markup.format(item)))
                        for item in ('', '<template></template>'))
    assert native == fallback == (('ok',), ('ok', 'image', 'next'), {'anchor'}, '/first/')
