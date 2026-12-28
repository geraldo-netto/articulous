"""PERF-003: one asset materialization per prepared generation."""
import json
import shutil
import time

import pytest

from articulous.sitemaps import SitemapLimits
from articulous import article_store, asset_mirror
from articulous.builds import prepare_build, render_prepared, validate_generated
from articulous.extensions import BuildComposition
from test_publication import detached_input


@pytest.mark.parametrize('composed', [False, True])
def test_perf003_assets_copied_once(site_root, seo_config, monkeypatch, composed):
    cli, config = seo_config
    payload = b'asset payload\0' * 100_000
    (site_root / 'assets/large.bin').write_bytes(payload)
    copies = []
    identities = {}
    native_copy = asset_mirror.copy_asset_file

    def measured_copy(source, destination, *, expected=None):
        copies.append(source.stat().st_size)
        native_copy(source, destination, expected=expected)
        identities[destination.name] = destination.stat().st_ino

    monkeypatch.setattr(asset_mirror, 'copy_asset_file', measured_copy)
    expected = sum(path.stat().st_size for path in (site_root / 'assets').rglob('*') if path.is_file())
    composer = (lambda _: BuildComposition()) if composed else None
    started = time.perf_counter()
    with prepare_build(cli, config, site_root, composer=composer) as prepared:
        identity = identities['large.bin']
        (site_root / 'assets/large.bin').write_bytes(b'edited source')
        staged = render_prepared(prepared)
        checked = validate_generated(staged)
        target = staged.root / 'assets/large.bin'
        assert target.read_bytes() == payload
        print(f'PERF-003 composed={composed} copies={len(copies)} bytes={sum(copies)} seconds={time.perf_counter() - started:.6f}')
        assert sum(copies) == expected, 'PERF-003: rendering must not recopy captured assets'
        assert target.stat().st_ino == identity
        metadata = json.loads(detached_input(checked).cache_text)
        assert 'assets' in metadata['__output_roots__'][str(site_root / 'output')]
    assert not staged.root.exists()


@pytest.mark.parametrize('missing', [False, True])
def test_perf003_empty_and_missing_asset_handoff(site_root, seo_config, missing):
    cli, config = seo_config
    shutil.rmtree(site_root / 'assets')
    if not missing:
        (site_root / 'assets').mkdir()
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        validate_generated(staged)
        assert (staged.root / 'assets').exists() is not missing
    assert not staged.root.exists()


def _projection_outputs(cli, config, root, composer=None):
    with prepare_build(cli, config, root, composer=composer) as prepared:
        output = render_prepared(prepared).root
        return {path.name: path.read_bytes()
                for path in [output / "rss.xml", output / "search.json", *output.glob("sitemap*.xml")]}


def test_noop_composer_preserves_discovery_order_and_shard_bytes(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_urls=2))
    order = []

    def compose(snapshot):
        order.extend(article.title for article in snapshot.articles())
        return BuildComposition()

    assert _projection_outputs(cli, config, site_root) == _projection_outputs(cli, config, site_root, compose)
    assert order == ["Premier article", "Second Post", "First Post"]


def test_composed_planning_reuses_captured_runs_and_filters_publication(site_root, seo_config, monkeypatch):
    from collections import Counter

    cli, config = seo_config
    config["sitemap"]["include_listings"] = True
    second = site_root / "content/en/second-post.xml"
    second.write_text(second.read_text().replace("</article>", "<status>unlisted</status></article>"))
    first = site_root / "content/en/first-post.xml"
    first.write_text(first.read_text().replace("</article>", "<status>draft</status></article>"))
    expected = _projection_outputs(cli, config, site_root)
    calls = Counter()
    sort = article_store.ArticleStore.sorted

    def track_sort(store, lang):
        calls[lang] += 1
        return sort(store, lang)

    def compose(snapshot):
        assert len(list(snapshot.articles())) == 3
        return BuildComposition()

    monkeypatch.setattr(article_store.ArticleStore, "sorted", track_sort)
    assert _projection_outputs(cli, config, site_root, compose) == expected
    assert calls == {"en": 1, "fr": 1}


def test_composed_planning_handles_a_language_with_no_public_pages(site_root, seo_config):
    cli, config = seo_config
    config["sitemap"]["include_listings"] = True
    french = site_root / "content/fr/premier.xml"
    french.write_text(french.read_text().replace("</article>", "<status>draft</status></article>"))
    expected = _projection_outputs(cli, config, site_root)
    assert _projection_outputs(cli, config, site_root, _empty_composition) == expected


def _empty_composition(_snapshot):
    return BuildComposition()
