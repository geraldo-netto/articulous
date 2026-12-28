"""SEO-06: explicit translations render reciprocal, valid hreflang links."""
import random
from datetime import datetime, timedelta, timezone
from itertools import chain, repeat
from unittest.mock import Mock
from xml.sax.saxutils import escape

import lxml.etree as etree
import pytest

from articulous import build_inputs
from articulous.articles import parse_article_xml
from articulous.pipeline import run_build
from articulous.translations import _cached_translation, alternate_fingerprint, hreflang


def _translation_pair(root):
    for relative in ["en/first-post.xml", "fr/premier.xml"]:
        path = root / "content" / relative
        path.write_text(path.read_text().replace("</article>", "<translation>first</translation></article>"))


def _alternates(path):
    root = etree.HTML(path.read_bytes())
    return {node.get("hreflang"): node.get("href") for node in root.xpath("head/link[@rel='alternate']")}


def test_ungrouped_articles_skip_alternate_queries(site_root, seo_config, monkeypatch):
    from articulous.translations import TranslationStore

    cli, config = seo_config
    queries = []
    initialize = TranslationStore._initialize

    def trace(store):
        initialize(store)
        store._database.set_trace_callback(queries.append)

    monkeypatch.setattr(TranslationStore, "_initialize", trace)
    cli.only_sections = ["articles"]
    cli.only_langs = ["en"]
    run_build(cli, config, site_root)
    assert (site_root / "output/en/articles/first-post/index.html").exists()
    assert queries and not any(query.startswith("SELECT locale, url") for query in queries)


def test_seo06_reciprocal_links_use_explicit_relationships(site_root, seo_config):
    cli, config = seo_config
    _translation_pair(site_root)
    config["site"]["base_url"] = "https://example.test/blog"
    config["urls"]["article"] = "/posts/{lang}/{slug}/"
    run_build(cli, config, site_root)
    en = site_root / "output/posts/en/first-post/index.html"
    fr = site_root / "output/posts/fr/premier-article/index.html"
    expected = {"en": "https://example.test/blog/posts/en/first-post/", "fr": "https://example.test/blog/posts/fr/premier-article/"}
    assert _alternates(en) == _alternates(fr) == expected
    assert not _alternates(site_root / "output/posts/en/second-post/index.html")
    cli.only_langs = ["en"]
    run_build(cli, config, site_root)
    assert _alternates(en) == _alternates(fr) == expected


@pytest.mark.parametrize("extra", ["<status>private</status>", "<indexing>noindex</indexing>"])
def test_seo06_ineligible_translations_are_removed_and_invalidate_peers(site_root, seo_config, extra):
    cli, config = seo_config
    _translation_pair(site_root)
    run_build(cli, config, site_root)
    fr = site_root / "content/fr/premier.xml"
    fr.write_text(fr.read_text().replace("</article>", extra + "</article>"))
    run_build(cli, config, site_root)
    en = site_root / "output/en/articles/first-post/index.html"
    assert _alternates(en) == {"en": "https://example.test/en/articles/first-post/"}


def test_seo06_partial_relationship_change_requires_full_build(site_root, seo_config):
    cli, config = seo_config
    _translation_pair(site_root)
    run_build(cli, config, site_root)
    en = site_root / "content/en/first-post.xml"
    en.write_text(en.read_text().replace("<translation>first</translation>", ""))
    cli.only_langs = ["en"]
    with pytest.raises(ValueError, match="full build.*translation"):
        run_build(cli, config, site_root)
    cli.only_langs = None
    run_build(cli, config, site_root)
    assert not _alternates(site_root / "output/en/articles/first-post/index.html")


@pytest.mark.parametrize("locale,expected", [("en_US", "en-US"), ("pt-br", "pt-BR"), ("zh_Hant_TW", "zh-Hant-TW")])
def test_seo06_normalizes_annotation_without_changing_route(site_root, seo_config, locale, expected):
    cli, config = seo_config
    config["site"]["languages"] = [locale, "fr"]
    config["site"]["default_language"] = locale
    _translation_pair(site_root)
    run_build(cli, config, site_root)
    page = site_root / f"output/{locale}/articles/first-post/index.html"
    assert _alternates(page)[expected] == f"https://example.test/{locale}/articles/first-post/"


def test_seo06_duplicate_group_locale_fails_before_publication(site_root, seo_config):
    cli, config = seo_config
    for path in (site_root / "content/en").glob("*.xml"):
        path.write_text(path.read_text().replace("</article>", "<translation>same</translation></article>"))
    with pytest.raises(ValueError, match="Duplicate translation"):
        run_build(cli, config, site_root)
    assert not (site_root / "output").exists()


def test_seo06_reproducible_invalid_identifier_fuzz(tmp_path):
    rng = random.Random(6)
    values = ["", "a" * 129, "../x", "name/path", "white space"]
    values.extend("id" + rng.choice("/<>%&日本") + str(rng.randrange(1000)) for _ in range(40))
    path = tmp_path / "article.xml"
    for value in values:
        path.write_text(f"<article><date>2024-01-01</date><translation>{escape(value)}</translation></article>")
        assert parse_article_xml(path) is None


@pytest.mark.parametrize("extra", ["<translation>x</translation><translation>x</translation>", "<translation>x<child/></translation>"])
def test_seo06_duplicate_nested_identifiers_rejected(tmp_path, extra):
    path = tmp_path / "article.xml"
    path.write_text(f"<article><date>2024-01-01</date>{extra}</article>")
    assert parse_article_xml(path) is None


@pytest.mark.parametrize("identifier", ["x", "a" * 128, "Story-2024_first"])
def test_seo06_valid_identifier_boundaries(tmp_path, identifier):
    path = tmp_path / "article.xml"
    path.write_text(f"<article><date>2024-01-01</date><translation>{identifier}</translation></article>")
    article = parse_article_xml(path)
    assert article is not None
    assert article.translation == identifier


def test_seo06_reproducible_invalid_locale_fuzz():
    rng = random.Random(600)
    values = ["", "en_US_extra", "en-UK", "en-XX", "zz", "eng", "es-419", "en-Abcd", "en/EU"]
    values.extend("en_" + str(rng.randrange(1000)) for _ in range(40))
    for value in values:
        with pytest.raises(ValueError, match="Unsupported translation locale"):
            hreflang(value)


def test_seo06_new_partial_group_requires_full_build(site_root, seo_config):
    cli, config = seo_config
    _translation_pair(site_root)
    cli.only_slugs = ["first-post"]
    with pytest.raises(ValueError, match="full build.*translation"):
        run_build(cli, config, site_root)
    assert not (site_root / "output").exists()


@pytest.mark.parametrize("change", ["private", "deleted", "ungrouped"])
def test_seo06_partial_build_rejects_stale_unselected_peer(site_root, seo_config, change):
    cli, config = seo_config
    _translation_pair(site_root)
    run_build(cli, config, site_root)
    path = site_root / "content/fr/premier.xml"
    replacements = {"private": "<status>private</status>", "ungrouped": ""}
    if change == "deleted":
        path.unlink()
    else:
        path.write_text(path.read_text().replace("<translation>first</translation>", replacements[change]))
    cli.only_langs = ["en"]
    with pytest.raises(ValueError, match="full build.*translation"):
        run_build(cli, config, site_root)


@pytest.mark.parametrize("fingerprint", [None, [], {}, ["base"], [[1, "link"]], [["", "markup"]], [["group"]], [["group", None]]])
def test_seo06_legacy_or_invalid_fingerprints_have_no_translation_metadata(fingerprint):
    assert _cached_translation(fingerprint) is None


def test_seo06_relative_urls_omit_annotations(site_root, seo_config):
    cli, config = seo_config
    cli.only_sections = ["articles"]
    config["site"]["base_url"] = ""
    _translation_pair(site_root)
    run_build(cli, config, site_root)
    assert not _alternates(site_root / "output/en/articles/first-post/index.html")


def scheduled_pair(root, deadline):
    _translation_pair(root)
    path = root / 'content/en/first-post.xml'
    extra = f'<status>scheduled</status><publish-at>{deadline.isoformat()}</publish-at>'
    path.write_text(path.read_text().replace('</article>', extra + '</article>'))


def advancing_clock(monkeypatch, instant):
    from articulous import article_contracts, capture_adapter
    clock = Mock()
    clock.now.side_effect = chain([instant], repeat(instant + timedelta(days=1)))
    for module in (article_contracts, capture_adapter, build_inputs):
        monkeypatch.setattr(module, 'datetime', clock, raising=False)
    return clock


@pytest.mark.parametrize('mode', ['incremental', 'prepared', 'composed'])
@pytest.mark.parametrize('offset', [-1, 0])
def test_review003_one_publication_instant_for_every_projection(site_root, seo_config, monkeypatch, mode, offset):
    from articulous.publication import build_site
    from articulous.extensions import BuildComposition
    cli, config = seo_config
    deadline = datetime(2035, 1, 1, tzinfo=timezone.utc)
    scheduled_pair(site_root, deadline)
    clock = advancing_clock(monkeypatch, deadline + timedelta(seconds=offset))
    if mode == 'incremental':
        run_build(cli, config, site_root)
    else:
        composer = (lambda _: BuildComposition()) if mode == 'composed' else None
        build_site(cli, config, site_root, composer=composer)
    output = site_root / 'output'
    en = output / 'en/articles/first-post/index.html'
    expected = {'fr': 'https://example.test/fr/articles/premier-article/'}
    if offset == 0:
        expected['en'] = 'https://example.test/en/articles/first-post/'
        assert _alternates(en) == expected
    assert en.exists() == (offset == 0)
    assert _alternates(output / 'fr/articles/premier-article/index.html') == expected
    for filename in ('rss.xml', 'sitemap.xml', 'search.json', 'en/page/1/index.html'):
        assert ('first-post' in (output / filename).read_text()) == (offset == 0)
    clock.now.assert_called_once()


def test_review003_stream_close_settles_retained_discovery(site_root, seo_config, monkeypatch):
    from articulous import pipeline
    from articulous.articles import ArticleStats
    _, config = seo_config
    settled = []
    article = parse_article_xml(site_root / 'content/en/first-post.xml')

    def discovery():
        try:
            yield article
        finally:
            settled.append(True)

    retained = discovery()
    monkeypatch.setattr(build_inputs, 'iter_articles', lambda *args, **kwargs: retained)
    reader = build_inputs.article_stream_factory(pipeline.build_ctx_from_config(config, False), ArticleStats())()
    next(reader)
    try:
        reader.close()
        assert settled == [True]
    finally:
        retained.close()


@pytest.mark.parametrize('state', ['draft', 'private', 'scheduled'])
def test_review28_21_unpublished_twin_cannot_replace_a_translated_page(site_root, seo_config, state):
    cli, config = seo_config
    _translation_pair(site_root)
    source = site_root / 'content/en/first-post.xml'
    unpublished = f'<status>{state}</status>'
    if state == 'scheduled':
        unpublished += '<publish-at>2999-01-01T00:00:00Z</publish-at>'
    twin = source.with_name('duplicate.xml')
    twin.write_text(source.read_text().replace('</article>', unpublished + '</article>'))
    run_build(cli, config, site_root)
    cli.only_langs = ['en']
    run_build(cli, config, site_root)
    en = site_root / 'output/en/articles/first-post/index.html'
    fr = site_root / 'output/fr/articles/premier-article/index.html'
    assert _alternates(en) == _alternates(fr) == {
        'en': 'https://example.test/en/articles/first-post/',
        'fr': 'https://example.test/fr/articles/premier-article/',
    }


@pytest.mark.parametrize('scheme', ['HTTPS', 'hTtPs', 'Http'])
def test_review28_45_mixed_case_scheme_preserves_generated_metadata(site_root, seo_config, scheme):
    import json
    cli, config = seo_config
    _translation_pair(site_root)
    first = site_root / 'content/en/first-post.xml'
    first.write_text(first.read_text().replace('</article>', '<structured-data>Article</structured-data></article>'))
    base = scheme + '://Example.test/Blog'
    config['site']['base_url'] = base
    run_build(cli, config, site_root)
    page = site_root / 'output/en/articles/first-post/index.html'
    rendered = page.read_bytes()
    canonical = scheme.lower() + '://Example.test/Blog/en/articles/first-post/'
    assert _alternates(page)['en'] == canonical
    scripts = etree.HTML(rendered).xpath('//script[@type="application/ld+json"]/text()')
    assert json.loads(scripts[0])['mainEntityOfPage'] == canonical
    assert config['site']['base_url'] == base
    config['site']['base_url'] = scheme.lower() + '://Example.test/Blog'
    cli.force_full_build = True
    run_build(cli, config, site_root)
    assert page.read_bytes() == rendered


def test_filter_validation_reuses_markup_for_retained_group_members():
    from contextlib import closing
    from types import SimpleNamespace
    from articulous.translations import TranslationStore

    with closing(TranslationStore()) as store:
        for index, lang in enumerate(("en", "fr", "it", "de")):
            article = SimpleNamespace(translation="group", policy=SimpleNamespace(page=True),
                                      lang=lang, slug="post", indexing="index",
                                      url=f"https://example.test/{lang}/post")
            store.add_page(article, index == 0)
        queries = []
        store._database.set_trace_callback(queries.append)
        markup = store.markup("group")
        history = {f"article:{lang}:post": ("group", alternate_fingerprint(markup)) for lang in ("en", "fr", "it", "de")}
        store.validate_filters(history, _select_english_translation)
    assert sum(query.startswith("SELECT locale, url") for query in queries) == 1


def test_filter_history_is_released_after_failed_and_successful_checks():
    from contextlib import closing
    from articulous.translations import TranslationStore

    history = {"article:en:a": ("group", ""), "article:it:a": ("group", "stale")}
    with closing(TranslationStore()) as store:
        with pytest.raises(ValueError, match="reciprocal"):
            store.validate_filters(history, _select_english_translation)
        store.validate_filters({"article:en:b": ("new", "")}, _select_english_translation)
        with closing(store._database.execute("SELECT name FROM sqlite_master WHERE name='previous'")) as rows:
            assert rows.fetchone() is None


def _select_english_translation(key):
    return key.startswith("article:en:")


def test_translation_markup_cache_is_bounded_and_invalidated():
    from contextlib import closing
    from types import SimpleNamespace
    from articulous.translations import TranslationStore

    with closing(TranslationStore()) as store:
        visits = []
        store._database.set_trace_callback(visits.append)
        for _ in range(10):
            for group in ('one', 'two', 'three'):
                assert store.markup(group) == ''
        assert len(visits) == 3
        store.add_page(SimpleNamespace(translation='two', policy=SimpleNamespace(page=True),
                                  lang='en', slug='post', indexing="index",
                                  url='https://example.test/en/post'), True)
        assert 'hreflang="en"' in store.markup('two')
        for index in range(300):
            store.markup(str(index))
        assert len(store._markup) == 128
    assert not store._markup


@pytest.mark.parametrize('eligible', [True, False])
def test_retained_translation_digest_survives_cache_loss(site_root, seo_config, eligible):
    import json
    from articulous.ownership import ownership_path

    cli, config = seo_config
    _translation_pair(site_root)
    fr = site_root / 'content/fr/premier.xml'
    if not eligible:
        fr.write_text(fr.read_text().replace('</article>', '<indexing>noindex</indexing></article>'))
    run_build(cli, config, site_root)
    history = json.loads(ownership_path(site_root / 'output').read_text())['translations']
    revision = history['article:fr:premier-article'][1]
    assert len(revision) == (64 if eligible else 0)
    cache = site_root / '.build-cache.json'
    assert 'hreflang=' not in cache.read_text()
    cache.unlink()
    cli.only_langs = ['en']
    run_build(cli, config, site_root)
    if eligible:
        cache.unlink()
        fr.unlink()
        with pytest.raises(ValueError, match='reciprocal'):
            run_build(cli, config, site_root)
