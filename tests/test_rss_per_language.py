"""A site chooses one feed for everything, or one feed per language.

``urls.rss`` decides: naming ``{lang}`` opts into a feed per language, so a
subscriber reads only the language they picked instead of the same article
once per translation. Leaving the pattern alone keeps the single feed.
"""
import json
from pathlib import Path

import pytest
import lxml.etree as etree

from articulous.cli import build_request, parse_cli_args
from articulous.config import apply_cli_overrides, load_or_create_config
from articulous.models import build_rss_model
from articulous.pipeline import BuildCtx, run_build
from articulous.sections import section_is_per_lang, validate_url_pattern


def _build(root):
    cli = build_request(parse_cli_args([]))
    config = load_or_create_config(root / "config.json")
    apply_cli_overrides(config, cli, root)
    run_build(cli, config, root)


def _ctx(rss_pattern: str = "/{lang}/rss.xml") -> BuildCtx:
    return BuildCtx(
        content_dir=Path("content"), xsl_dir=Path("xsl"), output_dir=Path("output"),
        assets_dir=Path("assets"), base_url="https://example.test",
        languages=["en", "fr"], rss_items=5, url_patterns={"rss": rss_pattern},
    )


# --- pattern policy ---

def test_rss_accepts_the_optional_language_placeholder():
    validate_url_pattern("rss", "/rss.xml")
    validate_url_pattern("rss", "/{lang}/rss.xml")


def test_rss_still_rejects_placeholders_it_does_not_offer():
    with pytest.raises(ValueError) as failure:
        validate_url_pattern("rss", "/{tag}/rss.xml")
    message = str(failure.value)
    assert "optional ['lang']" in message
    assert "['tag']" in message


def test_section_scope_follows_the_pattern():
    assert not section_is_per_lang("rss", "/rss.xml")
    assert section_is_per_lang("rss", "/{lang}/rss.xml")
    # A section that is per-language by nature stays that way.
    assert section_is_per_lang("articles", "/{lang}/articles/{slug}/")


# --- model ---

def test_rss_model_places_the_feed_under_its_language():
    feed = build_rss_model([], _ctx(), "fr")
    assert feed.output_path == Path("fr/rss.xml")
    assert feed.url == "https://example.test/fr/rss.xml"


def test_rss_model_without_a_language_keeps_the_single_feed():
    feed = build_rss_model([], _ctx("/rss.xml"))
    assert feed.output_path == Path("rss.xml")


# --- end to end ---

def _configure_per_language_feeds(site_root):
    path = site_root / "config.json"
    config = json.loads(path.read_text())
    config["urls"]["rss"] = "/{lang}/rss.xml"
    path.write_text(json.dumps(config))
    return config["site"]["languages"]


@pytest.mark.parametrize("per_language", [True, False])
def test_feed_mode_resolved_once_and_recorded_on_routes(site_root, seo_config, monkeypatch, per_language):
    from unittest.mock import Mock
    from articulous.builds import prepare_build

    cli, config = seo_config
    pattern = "/{lang}/rss.xml" if per_language else "/rss.xml"
    config["urls"]["rss"] = pattern
    resolve = Mock(wraps=section_is_per_lang)
    monkeypatch.setattr("articulous.pipeline.section_is_per_lang", resolve)
    with prepare_build(cli, config, site_root) as prepared:
        feeds = {route.key: route.language for route in prepared.routes if route.section == "rss"}
    resolve.assert_called_once_with("rss", pattern)
    assert feeds == ({"rss:en": "en", "rss:fr": "fr"} if per_language else {"rss": None})


def test_each_language_gets_its_own_feed(site_root):
    languages = _configure_per_language_feeds(site_root)
    _build(site_root)
    assert not (site_root / "output/rss.xml").exists()
    for lang in languages:
        feed = site_root / "output" / lang / "rss.xml"
        assert feed.is_file(), f"missing feed for {lang}"
        channel = etree.parse(str(feed)).getroot().find("channel")
        links = [item.findtext("link") for item in channel.findall("item")]
        assert links, f"feed for {lang} is empty"
        for link in links:
            assert f"/{lang}/" in link, f"{lang} feed carries {link}"


def test_a_language_without_articles_still_publishes_a_feed(site_root):
    _configure_per_language_feeds(site_root)
    for path in (site_root / "content/fr").glob("*.xml"):
        path.unlink()
    _build(site_root)
    feed = site_root / "output/fr/rss.xml"
    assert feed.is_file(), "an enabled language must be subscribable before it has articles"
    channel = etree.parse(str(feed)).getroot().find("channel")
    assert channel.findall("item") == []


def test_the_single_feed_remains_the_default(site_root):
    _build(site_root)
    assert (site_root / "output/rss.xml").is_file()
    assert not (site_root / "output/en/rss.xml").exists()


def _tied_articles(root):
    for article in root.rglob('*.xml'):
        article.unlink()
    for index, name in enumerate(('Zulu', 'Alpha', 'Extra', 'Newest')):
        for lang in ('fr', 'en'):
            date = '2025-02-01' if name == 'Newest' else '2025-01-01'
            path = root / f'{index}-{0 if lang == "fr" else 1}.xml'
            path.write_text(f'<article><title>{name}-{lang}</title><lang>{lang}</lang>'
                            f'<date>{date}</date><tag>common</tag><content><p>text</p></content></article>')


def _assert_tie_order(output, per_language):
    for lang in ('en', 'fr'):
        expected = [f'{name}-{lang}' for name in ('Newest', 'Zulu', 'Alpha')]
        for listing in (f'{lang}/page/1/index.html', f'{lang}/tags/common/index.html'):
            links = etree.HTML((output / listing).read_bytes()).xpath('//li/a/text()')
            assert links[:3] == expected
        if per_language:
            feed = etree.parse(str(output / lang / 'rss.xml'))
            assert feed.xpath('//item/title/text()') == expected
    if not per_language:
        feed = etree.parse(str(output / 'rss.xml'))
        assert feed.xpath('//item/title/text()') == ['Newest-fr', 'Newest-en', 'Zulu-fr']


@pytest.mark.parametrize('mode', ['direct', 'prepared', 'composed'])
@pytest.mark.parametrize('per_language', [False, True])
def test_review28_06_ties_and_feed_limits_match_listings(site_root, seo_config, mode, per_language):
    from articulous.builds import prepare_build, render_prepared
    from articulous.extensions import BuildComposition

    cli, config = seo_config
    _tied_articles(site_root / 'content')
    config['site']['pagination'].update(rss_items=3, per_page=3)
    if per_language:
        config['urls']['rss'] = '/{lang}/rss.xml'
    if mode == 'direct':
        run_build(cli, config, site_root)
        _assert_tie_order(site_root / 'output', per_language)
    else:
        composer = (lambda _snapshot: BuildComposition()) if mode == 'composed' else None
        with prepare_build(cli, config, site_root, composer=composer) as prepared:
            _assert_tie_order(render_prepared(prepared).root, per_language)
