"""BUILD-039: captured optional display dates preserve source text once parsed."""
import pytest
from articulous.articles import parse_article_xml
from articulous.builds import capture_site


@pytest.mark.parametrize('field,expected', [
    ('', ''), ('<display-date/>', ''),
    ('<display-date> 30 ottobre — café </display-date>', ' 30 ottobre — café '),
    ('<display-date>first</display-date><display-date>second</display-date>', 'first'),
    ('<display-date><![CDATA[<literal> & text]]></display-date>', '<literal> & text'),
])
def test_build039_native_and_captured_display_date(site_root, seo_config, field, expected):
    path = site_root / 'content/en/first-post.xml'
    path.write_text(path.read_text().replace('</article>', field + '</article>'))
    source = path.read_bytes()
    article = parse_article_xml(path)
    assert article is not None
    assert article.display_date == expected
    assert article.source_xml == source
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        path.write_text('<changed/>')
        captured = next(item for item in snapshot.articles('en') if item.slug == 'first-post')
        assert captured.display_date == expected
        assert captured.source_xml == source


def test_display_date_comment_boundaries_and_invalid_markup(site_root):
    path = site_root / 'content/en/first-post.xml'
    source = path.read_text()
    value = ' 30 March '
    for i in range(len(value) + 1):
        split = value[:i] + '<!-- note -->' + value[i:]
        field = f'<display-date>{split}</display-date><display-date>later</display-date>'
        path.write_text(source.replace('</article>', field + '</article>'))
        article = parse_article_xml(path)
        assert article is not None and article.display_date == value
    for invalid in ('<i/>', '<b>date</b>', '<x><y/></x>'):
        field = f'<display-date>{invalid}</display-date>'
        path.write_text(source.replace('</article>', field + '</article>'))
        assert parse_article_xml(path) is None
