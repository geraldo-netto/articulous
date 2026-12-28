"""SEO-08: shard publication is bounded, deterministic and recoverable."""
import json
import tracemalloc
from itertools import repeat

import lxml.etree as etree
import pytest

import articulous.pipeline as pipeline
import articulous.sitemaps as sitemaps
from articulous.sitemaps import SitemapLimits
from articulous.filesystem import TempWorkspace


def _shard_files(root):
    tree = etree.parse(str(root / "output/sitemap.xml"))
    urls = tree.xpath("/*[local-name()='sitemapindex']/*/*[local-name()='loc']/text()")
    return [root / "output" / url.rsplit("/", 1)[-1] for url in urls]


def test_seo08_count_shards_are_deterministic_and_shrinking_prunes(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_urls=2))
    pipeline.run_build(cli, config, site_root)
    shards = _shard_files(site_root)
    assert len(shards) == 2
    counts = [len(etree.parse(str(path)).getroot()) for path in shards]
    assert counts == [2, 1]
    before = {path: path.stat().st_mtime_ns for path in shards}
    pipeline.run_build(cli, config, site_root)
    assert _shard_files(site_root) == shards
    assert before == {path: path.stat().st_mtime_ns for path in shards}
    (site_root / "content/fr/premier.xml").unlink()
    pipeline.run_build(cli, config, site_root)
    assert not _shard_files(site_root)
    assert all(not path.exists() for path in shards)
    assert len(etree.parse(str(site_root / "output/sitemap.xml")).getroot()) == 2


def test_seo08_failed_shard_keeps_old_index_and_recovers(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_urls=1))
    pipeline.run_build(cli, config, site_root)
    index = site_root / "output/sitemap.xml"
    before = index.read_bytes()
    old_shards = {path: path.read_bytes() for path in _shard_files(site_root)}
    source = site_root / "content/en/first-post.xml"
    source.write_text(source.read_text().replace("</article>", "<modified>2025-01-01</modified></article>"))
    original = pipeline._write_native_sitemap
    calls = []

    def fail_shard(output, values):
        calls.append(output)
        original(output, values)
        raise OSError("interrupted shard publication")

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_write_native_sitemap", fail_shard)
        with pytest.raises(OSError, match="interrupted shard"):
            pipeline.run_build(cli, config, site_root)
    assert calls
    assert index.read_bytes() == before
    assert old_shards == {path: path.read_bytes() for path in old_shards}
    assert json.loads((site_root / ".output.articulous-ownership.json").read_text())["pending"]
    pipeline.run_build(cli, config, site_root)
    assert index.read_bytes() != before
    assert not json.loads((site_root / ".output.articulous-ownership.json").read_text())["pending"]


def test_seo08_dry_run_does_not_publish_shards(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    cli.dry_run = True
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_urls=1))
    pipeline.run_build(cli, config, site_root)
    assert not (site_root / "output").exists()


@pytest.mark.parametrize("count,expected", [(50_000, [50_000]), (50_001, [50_000, 1])])
def test_seo08_exact_count_boundaries_use_bounded_memory(count, expected):
    with TempWorkspace() as workspace:
        tracemalloc.start()
        try:
            shards = sitemaps.partition_sitemap(workspace, repeat("https://example.test/a/", count), 50_000, sitemaps.LIMITS.max_bytes)
            assert [sum(1 for _ in shard.values()) for shard in shards] == expected
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert peak < 2_000_000


@pytest.mark.parametrize("delta,expected", [(-1, [1, 1]), (0, [2]), (1, [2])])
def test_seo08_utf8_byte_boundaries(tmp_path, delta, expected):
    url = "https://example.test/é/"
    output = tmp_path / "sample.xml"
    pipeline._write_native_sitemap(output, [url, url])
    budget = output.stat().st_size + delta
    with TempWorkspace() as workspace:
        shards = sitemaps.partition_sitemap(workspace, [url, url], 50_000, budget)
        assert [sum(1 for _ in shard.values()) for shard in shards] == expected


def test_seo08_unshardable_entry_and_empty_envelope_limits(tmp_path):
    output = tmp_path / "empty.xml"
    pipeline._write_native_sitemap(output, [])
    envelope = output.stat().st_size
    with TempWorkspace() as workspace:
        shards = sitemaps.partition_sitemap(workspace, [], 50_000, envelope)
        assert list(shards[0].values()) == []
        with pytest.raises(ValueError, match=f"envelope exceeds the {envelope - 1:,} byte limit"):
            sitemaps.partition_sitemap(workspace, [], 50_000, envelope - 1)
        with pytest.raises(ValueError, match=f"entry exceeds the {envelope:,} byte limit"):
            sitemaps.partition_sitemap(workspace, ["https://example.test/a/"], 50_000, envelope)
    with pytest.raises(ValueError, match=f"{envelope - 1:,} byte limit"):
        sitemaps.write_document(output, [], "urlset", sitemaps.native_entry, 50_000, envelope - 1)


@pytest.mark.parametrize("kind", ["truncated", "short-entry", "changed", "empty-frame", "oversized-frame"])
def test_seo08_corrupt_spool_is_rejected(kind):
    with TempWorkspace() as workspace:
        shard = sitemaps.partition_sitemap(workspace, ["https://example.test/a/"], 50_000, sitemaps.LIMITS.max_bytes)[0]
        original = shard.path.read_bytes()
        controls = {
            "truncated": b"",
            "short-entry": original[:-1],
            "changed": original.replace(b"/a/", b"/b/"),
            "empty-frame": b"\0" * 4 + original[4:],
            "oversized-frame": b"\xff" * 4 + original[4:],
        }
        content = controls[kind]
        shard.path.write_bytes(content)
        with pytest.raises(ValueError, match="Sitemap spool"):
            list(shard.values())


@pytest.mark.parametrize("limit", ["max_urls", "max_bytes"])
def test_seo08_index_limits_are_enforced(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(sitemaps, "LIMITS", SitemapLimits(**{limit: 1}))
    reason = "1 URL" if limit == "max_urls" else "1 byte"
    with pytest.raises(ValueError, match=f"Sitemap index.*{reason} limit"):
        sitemaps.write_index(tmp_path / "index.xml", ["https://example.test/a.xml", "https://example.test/b.xml"])


def test_perf38_scope_rejection_precedes_early_shard_size_error(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    ctx = pipeline.build_ctx_from_config(config, cli.dry_run)
    good = ctx.base_url + '/' + 'a' * 120
    outside = 'https://other.test/outside'
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_bytes=145))
    with TempWorkspace() as workspace:
        with pytest.raises(ValueError, match='outside its host'):
            pipeline.build_sitemap_section([good, outside], ctx, {}, workspace)
    assert not (site_root / 'output').exists()


def test_perf38_size_rejection_consumes_remaining_valid_entries():
    visited = []

    def entries():
        yield 'https://example.test/' + 'a' * 120
        visited.append('second entry')
        yield 'https://example.test/'
    with TempWorkspace() as workspace:
        with pytest.raises(ValueError, match='Sitemap entry'):
            sitemaps.partition_sitemap(workspace, entries(), 50000, 145)
    assert visited == ['second entry']


def test_sitemap_limit_types_and_bounds_fuzz(tmp_path):
    import random

    rng = random.Random(30_069)
    url = "https://example.test/é/"
    output = tmp_path / "sitemap.xml"
    pipeline._write_native_sitemap(output, [url])
    one_entry = output.stat().st_size
    invalid = [False, True, 0, 1.0, None, "1"]
    invalid.extend(rng.randint(-10_000, -1) for _ in range(32))
    with TempWorkspace() as workspace:
        for bad in invalid:
            for count, size in [(bad, one_entry), (1, bad)]:
                _assert_invalid_sitemap_limits(workspace, output, url, count, size)
        assert len(sitemaps.partition_sitemap(workspace, [url], 1, one_entry)) == 1
        sitemaps.write_document(output, [url], "urlset", sitemaps.native_entry, 1, one_entry)
    assert output.stat().st_size == one_entry


def _assert_invalid_sitemap_limits(workspace, output, url, count, size):
    with pytest.raises(ValueError, match="positive integers"):
        sitemaps.partition_sitemap(workspace, [url], count, size)
    with pytest.raises(ValueError, match="positive integers"):
        sitemaps.write_document(output, [url], "urlset", sitemaps.native_entry, count, size)


@pytest.mark.parametrize("limit", ["max_urls", "max_bytes"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_sitemap_index_preflight_rejects_excess_before_mutation(site_root, seo_config, monkeypatch, limit, dry_run):
    from articulous.ownership import ownership_path

    cli, config = seo_config
    monkeypatch.setattr("articulous.pipeline.SITEMAP_LIMITS", SitemapLimits(max_urls=1))
    pipeline.run_build(cli, config, site_root)
    root = site_root / "output"
    index = root / "sitemap.xml"
    before = {path: path.read_bytes() for path in [index, ownership_path(root), *_shard_files(site_root)]}
    cli.dry_run = dry_run
    exact = 3 if limit == "max_urls" else len(before[index])
    monkeypatch.setattr(sitemaps, "LIMITS", SitemapLimits(**{limit: exact}))
    pipeline.run_build(cli, config, site_root)
    monkeypatch.setattr(sitemaps, "LIMITS", SitemapLimits(**{limit: exact - 1}))
    unit = "URL" if limit == "max_urls" else "byte"
    with pytest.raises(ValueError, match=f"Sitemap index exceeds the {exact - 1:,} {unit} limit"):
        pipeline.run_build(cli, config, site_root)
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("limit", [SitemapLimits(max_urls=2), SitemapLimits(max_bytes=300)])
@pytest.mark.parametrize("late_scope_error", [True, False])
def test_index_overflow_bounds_spooling_and_preserves_scope_diagnostics(
    site_root, seo_config, monkeypatch, limit, late_scope_error,
):
    cli, config = seo_config
    ctx = pipeline.build_ctx_from_config(config, cli.dry_run)
    monkeypatch.setattr(pipeline, "SITEMAP_LIMITS", SitemapLimits(max_urls=1))
    monkeypatch.setattr(sitemaps, "LIMITS", limit)
    good = ctx.base_url.rstrip("/") + "/ok/"
    urls = [good] * 2000
    if late_scope_error:
        urls[-1] = "https://outside.test/"
    problem = "outside its host" if late_scope_error else "2 URL limit|300 byte limit"
    with TempWorkspace() as workspace:
        with pytest.raises(ValueError, match=problem):
            pipeline.build_sitemap_section(urls, ctx, {}, workspace)
        frame_size = 4 + len(sitemaps.native_entry(good).encode())
        assert sum(path.stat().st_size for path in workspace._paths) <= 3 * frame_size
    assert not (site_root / "output").exists()


def test_sitemap_index_preflight_counts_xml_escape_and_utf8_bytes(tmp_path, monkeypatch):
    url = "https://example.test/é?a=1&b=2"
    output = tmp_path / "index.xml"
    sitemaps.write_index(output, [url])
    exact = output.stat().st_size
    monkeypatch.setattr(sitemaps, "LIMITS", SitemapLimits(max_bytes=exact))
    sitemaps.validate_index([url])
    monkeypatch.setattr(sitemaps, "LIMITS", SitemapLimits(max_bytes=exact - 1))
    with pytest.raises(ValueError, match=f"{exact - 1:,} byte limit"):
        sitemaps.validate_index([url])


def test_sitemap_invalid_envelope_preserves_existing_file(tmp_path):
    output = tmp_path / "sitemap.xml"
    output.write_bytes(b"keep")
    for size in (0, 1):
        with pytest.raises(ValueError):
            sitemaps.write_document(output, [], "urlset", sitemaps.native_entry, 1, size)
        assert output.read_bytes() == b"keep"


def test_sitemap_shard_keeps_fingerprint_of_prepared_rows(tmp_path, monkeypatch):
    import hashlib

    with TempWorkspace() as workspace:
        sink = pipeline.SitemapSink(workspace)
        sink.append_url("https://example.test/a/", "2025-01-01")
        sink.append_url("https://example.test/é/")
        fingerprint = hashlib.sha256(b"".join(sink.encoded_lines())).hexdigest()
        monkeypatch.setattr(sitemaps.json, "dumps", lambda *args, **kwargs: pytest.fail("row serialized again"))
        with pipeline.closing(pipeline._prepared_sitemap_source(sink)) as rows:
            shard, = sitemaps.partition_sitemap(workspace, rows, 2, sitemaps.LIMITS.max_bytes)
        sink.close()
        assert shard.fingerprint == fingerprint
        output = tmp_path / "sitemap.xml"
        shard.write(output)
    assert b"<lastmod>2025-01-01</lastmod>" in output.read_bytes()


def test_native_sitemap_accepts_a_sink_without_partition_workspace(tmp_path, seo_config):
    cli, config = seo_config
    ctx = pipeline.build_ctx_from_config(config, cli.dry_run)
    with TempWorkspace() as workspace:
        sink = pipeline.SitemapSink(workspace)
        sink.append_url(ctx.base_url.rstrip('/') + '/')
        tasks = pipeline.build_sitemap_section(sink, ctx, {})
        tasks[0]()
        sink.close()
    assert '<loc>' in (ctx.output_dir / 'sitemap.xml').read_text()


def test_shard_urls_escape_the_common_stem_once(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from articulous import pipeline
    from articulous.models import Sitemap

    quote = Mock(wraps=pipeline.quote)
    monkeypatch.setattr(pipeline, 'quote', quote)
    model = Sitemap([], tmp_path / 'café &.xml', 'https://example.test/dir/caf%C3%A9%20%26.xml')
    index = pipeline._SitemapIndex.for_sitemap(model)
    for i in range(1, 1001):
        assert index.url(i, Mock(fingerprint='abc')) == f'https://example.test/dir/caf%C3%A9%20%26-{i:05d}-abc.xml'
    quote.assert_called_once()


def test_sitemap_shard_names_match_across_mixed_and_spooled_inputs(tmp_path):
    import hashlib
    from contextlib import closing
    from articulous.models import Sitemap

    values = ['https://example.test/é/', {'url': 'https://example.test/世界/', 'modified': '2025-01-01'}]
    expected = b''.join((json.dumps(item, ensure_ascii=False) + '\n').encode() for item in values)
    index = pipeline._SitemapIndex.for_sitemap(Sitemap([], tmp_path / 'map.xml', 'https://example.test/map.xml'))
    with TempWorkspace() as workspace, closing(pipeline.SitemapSink(workspace)) as sink:
        for item in values:
            sink.append(item)
        assert b''.join(sink.encoded_lines()) == expected
        rows = list(pipeline._prepared_sitemap_source(sink))
        for source in (values, rows, [rows[0], values[1]]):
            shard, = sitemaps.partition_sitemap(workspace, source, *sitemaps.LIMITS)
            assert index.url(1, shard) == f'https://example.test/map-00001-{hashlib.sha256(expected).hexdigest()}.xml'


def test_long_escaped_index_links_match_truncated_shard_files(site_root, seo_config, monkeypatch):
    from urllib.parse import unquote, urlsplit
    cli, config = seo_config
    stem = 'café & ' * 8
    config['urls']['sitemap'] = f'/{stem}.xml'
    monkeypatch.setattr(pipeline, 'SITEMAP_LIMITS', SitemapLimits(max_urls=1))
    pipeline.run_build(cli, config, site_root)
    root = site_root / 'output'
    index = etree.parse(str(root / f'{stem}.xml'))
    links = index.xpath('//*[local-name()="loc"]/text()')
    assert len(links) == 3
    for url in links:
        filename = unquote(urlsplit(url).path).lstrip('/')
        assert filename.startswith(stem[:40] + '-')
        assert (root / filename).is_file()


def test_dirty_shards_share_one_writer_and_publish_index_last(site_root, seo_config, monkeypatch):
    from unittest.mock import Mock
    ctx = pipeline.build_ctx_from_config(seo_config[1], False)
    monkeypatch.setattr(pipeline, 'SITEMAP_LIMITS', SitemapLimits(max_urls=1))
    timed = Mock(wraps=pipeline.timed)
    monkeypatch.setattr(pipeline, 'timed', timed)
    cache = {}
    urls = [ctx.base_url + f'/{i}' for i in range(32)]
    with TempWorkspace() as workspace:
        task, = pipeline.build_sitemap_section(urls, ctx, cache, workspace)
        assert timed.call_count == 1
        task()
        assert list(cache) == [*(f'sitemap:shard:{i}' for i in range(1, 33)), 'sitemap']
        _shard_files(site_root)[10].unlink()
        task, = pipeline.build_sitemap_section(urls, ctx, cache, workspace)
        task()
        assert all(path.exists() for path in _shard_files(site_root))
