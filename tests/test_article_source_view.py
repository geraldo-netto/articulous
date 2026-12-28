"""BUILD-038: shared source capture admits metadata and edits with one XML parse."""
from pathlib import Path
from typing import Any
from unittest.mock import patch
import pytest
from articulous import articles


def test_build038_parse_once_and_keep_original_bytes(site_root):
    from articulous.xml_sources import read_source
    path = site_root / 'content/en/first-post.xml'
    before = path.read_bytes()
    with patch.object(articles.etree, 'fromstring', wraps=articles.etree.fromstring) as parse:
        source = read_source(path)
        article = articles.parse_article_source(path, source)
    assert parse.call_count == 1
    assert article is not None
    assert article.source_xml == before
    assert article.slug == 'first-post'
    title = source.root.find('title')
    assert title is not None
    title.text = 'Edited private copy'
    assert b'Edited private copy' in source.serialize()
    assert path.read_bytes() == before
    assert article.title == 'First Post'


def test_build038_invalid_source_contracts_reject_before_metadata(site_root):
    from articulous.xml_contracts import XmlSource
    from articulous.xml_sources import read_source
    source = read_source(site_root / 'content/en/first-post.xml')
    fields = {'content': source.content, 'base_uri': source.base_uri,
              'root': source.root, 'serialize': source.serialize, 'read_scalar': source.read_scalar}
    for name, values in {'content': ('xml', b''), 'base_uri': (None, ''),
                          'root': (None, object()), 'serialize': (None, 1), 'read_scalar': (None, 1)}.items():
        for value in values:
            with pytest.raises((TypeError, ValueError)):
                XmlSource(**{**fields, name: value})
    invalid_source: Any = object()
    with pytest.raises(TypeError):
        articles.parse_article_source(Path('source.xml'), invalid_source)
    invalid_path: Any = 'source.xml'
    with pytest.raises(TypeError):
        articles.parse_article_source(invalid_path, source)


def test_build038_reader_preserves_safe_xml_and_regular_file_admission(tmp_path):
    from articulous.xml_sources import read_source
    path = tmp_path / 'input.xml'
    path.write_text('<article><title>Title</title><date>invalid</date></article>')
    assert articles.parse_article_source(path, read_source(path)) is None
    link = tmp_path / 'link.xml'
    link.symlink_to(path)
    with pytest.raises((OSError, ValueError)):
        read_source(link)
    path.write_text('<broken')
    with pytest.raises(articles.etree.XMLSyntaxError):
        read_source(path)


def _independent_view(path, content):
    import xml.etree.ElementTree as xml
    from articulous.xml_contracts import XmlElement, XmlSource

    def read_scalar(element):
        if any(child.tag is not xml.Comment for child in element):
            raise ValueError('unexpected child')
        return (element.text or '') + ''.join(child.tail or '' for child in element)

    class Element(xml.Element):
        def __iter__(self):
            return iter(self[:])

    builder = xml.TreeBuilder(element_factory=Element, insert_comments=True, insert_pis=True)
    parser = xml.XMLParser(target=builder)
    root = xml.fromstring(content, parser=parser)
    assert isinstance(root, XmlElement)
    return XmlSource(content, path.as_uri(), root, lambda: xml.tostring(root), read_scalar)


def test_independent_view_reads_comments_and_rejects_non_scalar_fields(tmp_path):
    path = tmp_path / 'example.xml'
    template = ('<article><title>{}</title><date>2025-01-01</date>'
                '<display-date> 30<!--note--> March </display-date></article>')
    value = 'Demo title'
    for pos in range(len(value) + 1):
        field = value[:pos] + '<!--note-->' + value[pos:]
        source = _independent_view(path, template.format(field).encode())
        article = articles.parse_article_source(path, source)
        assert article is not None and article.title == value
        assert article.display_date == ' 30 March '
    for child in ('<i/>', '<?note text?>', '<a>more</a>'):
        source = _independent_view(path, template.format(value + child).encode())
        assert articles.parse_article_source(path, source) is None
