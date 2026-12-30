"""Planning operation counts and preserved validation boundaries."""
from collections import Counter
import json
import struct
import weakref
from pathlib import Path

import pytest

from articulous import article_store, asset_mirror, builds, incremental_outputs, output_admission, pipeline, xslt_tasks
from articulous import projection_writers as writers
from articulous.composition_contracts import Route
from articulous.configuration_contracts import BuildRequest
from articulous.config import load_or_create_config
from articulous.engines import LxmlEngine
from test_composition import page


def test_perf10_admits_each_planned_output_once(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    hits = Counter()
    validate = output_admission.validate_path_length

    def count(path, **kwargs):
        hits[path] += 1
        validate(path, **kwargs)
    monkeypatch.setattr(output_admission, 'validate_path_length', count)
    pipeline.run_build(cli, config, site_root)
    assert hits
    assert set(hits.values()) == {1}


def test_perf10_rejects_route_metadata_that_disagrees_with_output(tmp_path):
    ctx = pipeline.BuildCtx(tmp_path, tmp_path, tmp_path, tmp_path / 'assets')
    route = Route('k', 'pages', 'https://example.test/x.html', 'x.html')
    with pytest.raises(ValueError, match='Route does not match planned output'):
        pipeline._record_planned_output(None, ctx, 'k', tmp_path / 'y.html', route)


def test_perf09_sorts_each_listing_language_once(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    cli.only_sections = ['index', 'tags', 'sitemap']
    config['sitemap']['include_listings'] = True
    counts = Counter()
    original = article_store.ArticleStore.sorted

    def count(store, language):
        counts[language] += 1
        return original(store, language)
    monkeypatch.setattr(article_store.ArticleStore, 'sorted', count)
    pipeline.run_build(cli, config, site_root)
    assert counts == dict.fromkeys(config['site']['languages'], 1)


@pytest.mark.parametrize('sitemap_listings', [False, True])
@pytest.mark.parametrize("english_only", [False, True])
def test_review28_12_spools_and_sorts_article_and_listing_inputs_once(
        site_root, seo_config, monkeypatch, sitemap_listings, english_only):
    cli, config = seo_config
    if english_only:
        cli.only_langs = ['en']
        cli.only_sections = ['articles', 'index', 'tags']
    config['sitemap']['include_listings'] = sitemap_listings
    config['site']['pagination']['per_page'] = 1
    source = site_root / 'content/en/first-post.xml'
    source.write_text(source.read_text().replace('</article>', '<status>unlisted</status></article>'))
    appended, sorted_languages = Counter(), Counter()
    append, sort = article_store.ArticleStore.append, article_store.ArticleStore.sorted

    def count_append(store, lang, article):
        appended[lang, article.slug] += 1
        append(store, lang, article)

    def count_sort(store, lang):
        sorted_languages[lang] += 1
        return sort(store, lang)

    monkeypatch.setattr(article_store.ArticleStore, 'append', count_append)
    monkeypatch.setattr(article_store.ArticleStore, 'sorted', count_sort)
    pipeline.run_build(cli, config, site_root)
    expected = {('en', 'first-post'): 1, ('en', 'second-post'): 1}
    if not english_only:
        expected['fr', 'premier-article'] = 1
    assert appended == expected
    assert sorted_languages == dict.fromkeys((lang for lang, _ in expected), 1)
    output = site_root / 'output/en'
    assert (output / 'articles/first-post/index.html').is_file()
    assert not (output / 'page/2/index.html').exists()
    for relative in ['page/1/index.html', 'tags/news/index.html']:
        content = (output / relative).read_text()
        assert 'Second Post' in content and 'First Post' not in content


def test_review28_12_empty_language_has_no_deferred_listing_tasks(site_root, seo_config):
    cli, config = seo_config
    config['sitemap']['include_listings'] = True
    (site_root / 'content/fr/premier.xml').unlink()
    pipeline.run_build(cli, config, site_root)
    output = site_root / 'output'
    assert not (output / 'fr').exists()
    assert '/fr/' not in (output / 'sitemap.xml').read_text()


def test_review28_12_releases_sorted_chunks_between_languages(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    previous = []
    sort = article_store.ArticleStore.sorted

    def track(store, lang):
        assert all(not path.exists() for path in previous)
        batch = sort(store, lang)
        previous.extend(path for path, _ in batch._chunks)
        return batch

    monkeypatch.setattr(article_store.ArticleStore, 'sorted', track)
    pipeline.run_build(cli, config, site_root)
    assert previous and all(not path.exists() for path in previous)


def test_perf12_no_stale_paths_still_checks_current_ancestors(tmp_path):
    ctx = pipeline.BuildCtx(tmp_path, tmp_path, tmp_path, tmp_path / 'assets')
    (tmp_path / 'alias').symlink_to(tmp_path, target_is_directory=True)
    path = 'alias/current.html'
    with pytest.raises(OSError, match='Manifest output ancestor'):
        incremental_outputs.OutputPaths({path: 'old'}, {path: 'new'}, pipeline.OutputManifest()).prune(ctx, {})


def test_perf12_keeps_cache_key_retirement_without_prune(tmp_path, monkeypatch):
    ctx = pipeline.BuildCtx(tmp_path, tmp_path, tmp_path, tmp_path / 'assets')

    def unexpected(*_args):
        pytest.fail('no stale paths should reach deletion planning')
    monkeypatch.setattr(incremental_outputs, '_remove_stale_paths', unexpected)
    cache = {'old': 'retired'}
    path = 'current.html'
    incremental_outputs.OutputPaths({path: 'old'}, {path: 'new'}, pipeline.OutputManifest()).prune(ctx, cache)
    assert cache == {}


def test_perf15_force_skips_destination_content_comparison(site_root, monkeypatch):
    config = load_or_create_config(site_root / 'config.json')
    pipeline.run_build(BuildRequest(), config, site_root)
    copied = site_root / 'output/assets/style.css'
    copied.write_text('unreadable contents are unnecessary for force')

    def unexpected(*_args):
        pytest.fail('forced asset writes must not read destination bytes')
    monkeypatch.setattr(asset_mirror, '_asset_output_changes', unexpected)
    pipeline.run_build(BuildRequest(force_full_build=True), config, site_root)
    assert copied.read_bytes() == (site_root / 'assets/style.css').read_bytes()


def test_perf16_default_validators_use_one_validation_scan(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    calls = []
    actual = builds.tree_fingerprint

    def count(root, **kwargs):
        calls.append(root)
        return actual(root, **kwargs)
    monkeypatch.setattr(builds, 'tree_fingerprint', count)
    with builds.prepare_build(cli, config, site_root) as prepared:
        stage = builds.render_prepared(prepared)
        builds.validate_generated(stage)
    assert len(calls) == 2


def test_perf16_empty_custom_validator_iterable_still_checks_mutation(site_root, seo_config):
    cli, config = seo_config
    with builds.prepare_build(cli, config, site_root) as prepared:
        stage = builds.render_prepared(prepared)

        def mutating():
            (stage.root / 'rss.xml').write_text('changed')
            yield from ()
        with pytest.raises(ValueError, match='changed'):
            builds.validate_generated(stage, validators=mutating())


def test_perf22_extra_pages_share_one_stylesheet_capture(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    template = Path(config['paths']['xsl_dir']) / 'pages/index.xsl'
    calls = []
    capture = LxmlEngine.prepare_stylesheet

    def count(engine, path):
        if path == template:
            calls.append(path)
        return capture(engine, path)
    monkeypatch.setattr(LxmlEngine, 'prepare_stylesheet', count)
    cli.only_sections = ['rss']
    pages = [page(config, name) for name in ('about', 'help', 'legal')]
    pipeline.run_build(cli, config, site_root, extra_pages=pages)
    assert calls == [template]
    assert all((site_root / 'output' / p.route.output_path).is_file() for p in pages)


def test_perf13_clean_build_avoids_ownership_replacements(site_root, monkeypatch):
    from articulous import ownership

    config = load_or_create_config(site_root / 'config.json')
    pipeline.run_build(BuildRequest(), config, site_root)

    def unexpected(*_args):
        pytest.fail('settled no-op must not replace durable ownership')
    monkeypatch.setattr(ownership, 'stage_json', unexpected)
    pipeline.run_build(BuildRequest(), config, site_root)


def test_perf13_asset_delta_journals_before_mutation(site_root, monkeypatch):
    from articulous.ownership import load_ownership

    config = load_or_create_config(site_root / 'config.json')
    pipeline.run_build(BuildRequest(), config, site_root)
    source = site_root / 'assets/style.css'
    source.write_text('p{color:red}')
    original = asset_mirror.copy_asset_file
    calls = []

    def check_pending(src, destination, *, expected=None):
        assert load_ownership(site_root / 'output').pending
        calls.append(destination)
        return original(src, destination, expected=expected)
    monkeypatch.setattr(asset_mirror, 'copy_asset_file', check_pending)
    pipeline.run_build(BuildRequest(), config, site_root)
    assert calls == [site_root / 'output/assets/style.css']
    assert not load_ownership(site_root / 'output').pending


def test_perf13_missing_asset_tree_journals_before_prune(site_root, monkeypatch):
    from articulous.ownership import load_ownership

    config = load_or_create_config(site_root / 'config.json')
    pipeline.run_build(BuildRequest(), config, site_root)
    (site_root / 'assets/style.css').unlink()
    (site_root / 'assets').rmdir()
    before_delete = asset_mirror._delete_asset_entry

    def check_pending(path):
        assert load_ownership(site_root / 'output').pending
        before_delete(path)
    monkeypatch.setattr(asset_mirror, '_delete_asset_entry', check_pending)
    pipeline.run_build(BuildRequest(), config, site_root)
    assert not (site_root / 'output/assets').exists()


def test_perf33_models_are_shared_with_sitemap_and_routes_keep_section_order(site_root, seo_config, monkeypatch):
    from articulous.composition import RouteCatalog

    cli, config = seo_config
    config['sitemap']['include_listings'] = True
    counts = Counter()
    indexes, tags = pipeline.build_index_models, pipeline._iter_tag_pages

    def index(rows, lang, ctx):
        counts['index', lang] += 1
        return indexes(rows, lang, ctx)

    def tag(rows, lang, ctx, **options):
        counts['tags', lang] += 1
        return tags(rows, lang, ctx, **options)

    monkeypatch.setattr(pipeline, 'build_index_models', index)
    monkeypatch.setattr(pipeline, '_iter_tag_pages', tag)
    with RouteCatalog() as catalog:
        pipeline.run_build(cli, config, site_root, route_catalog=catalog)
        routes = list(catalog)
    assert counts == dict.fromkeys(((section, lang) for section in ('index','tags')
                                   for lang in config['site']['languages']),1)
    assert [route.section for route in routes[:3]] == ['rss','sitemap','search']


def test_perf39_publication_projects_the_catalog_once(site_root, seo_config, monkeypatch):
    from articulous.composition import RouteCatalog
    from test_publication import detached_input

    cli, config = seo_config
    calls = []
    read = RouteCatalog._reader

    def observe(catalog):
        calls.append(catalog)
        return read(catalog)

    with builds.prepare_build(cli, config, site_root) as prepared:
        expected = list(prepared.routes)
        checked = builds.validate_generated(builds.render_prepared(prepared))
        monkeypatch.setattr(RouteCatalog, '_reader', observe)
        publication = detached_input(checked)
    assert len(calls) == 1
    assert list(publication.output_routes.values()) == expected
    root_cache = json.loads(publication.cache_text)['__output_roots__'][str(publication.destination)]
    assert '__routes__' not in root_cache and '__outputs__' not in root_cache
    assert {route.output_path: route.key for route in expected} == publication.output_owners
    assert not hasattr(publication.output_routes, 'clear')


def test_perf21_short_pread_completes_a_queued_payload(site_root, monkeypatch):
    import os

    read = os.pread

    def limited(fd, size, offset):
        return read(fd, min(size, 200), offset)
    monkeypatch.setattr(os, 'pread', limited)
    config = load_or_create_config(site_root / 'config.json')
    pipeline.run_build(BuildRequest(), config, site_root)
    assert (site_root / 'output/en/articles/first-post/index.html').is_file()


def test_perf21_truncated_payload_fails_before_write(site_root, monkeypatch):
    import os

    def empty(*_args):
        return b''
    monkeypatch.setattr(os, 'pread', empty)
    config = load_or_create_config(site_root / 'config.json')
    request = BuildRequest(only_sections=['articles'], only_slugs=['first-post'])
    with pytest.raises(ValueError, match='Task spool truncated'):
        pipeline.run_build(request, config, site_root)
    assert not (site_root / 'output/en/articles/first-post/index.html').exists()


def test_perf33_planner_without_manifest_discards_listing_records():
    from articulous.pipeline import _ListingRecords

    records = _ListingRecords(None)
    records.record('index:en:1', 'index.html')
    records.replay(None)


def test_review28_34_integrated_publish_only_hashes_render_and_install(site_root, seo_config, monkeypatch):
    from articulous.publication import build_site
    calls = []
    digest = builds.tree_fingerprint

    def measured(root, **kwargs):
        calls.append(root)
        return digest(root, **kwargs)

    monkeypatch.setattr(builds, 'tree_fingerprint', measured)
    cli, config = seo_config
    build_site(cli, config, site_root)
    assert len(calls) == 2
    assert calls[0] == calls[1]


@pytest.mark.parametrize('capacity,workers', [(1, 1), (2, 2), (32, 2)])
def test_review28_04_auto_worker_plateau(tmp_path, monkeypatch, capacity, workers):
    from articulous import runtime
    ctx = pipeline.BuildCtx(tmp_path, tmp_path, tmp_path, tmp_path)
    monkeypatch.setattr(runtime, 'available_cpus', lambda: capacity)
    assert pipeline._resolve_parallelism(ctx) == workers
    assert runtime._worker_count('auto') == workers
    assert runtime._worker_count(8) == 8


def test_review28_05_warm_build_reuses_route_admission(site_root, seo_config, monkeypatch):
    from articulous.migrations import OutputMigrations
    cli, config = seo_config
    pipeline.run_build(cli, config, site_root)
    admitted = Counter()
    check = OutputMigrations.admit_path

    def observe(self, path):
        admitted[path] += 1
        check(self, path)

    def duplicate(_path):
        pytest.fail('admitted route returned to public path validation')

    monkeypatch.setattr(OutputMigrations, 'admit_path', observe)
    monkeypatch.setattr(output_admission, 'validate_output_path', duplicate)
    pipeline.run_build(cli, config, site_root)
    assert admitted and max(admitted.values()) == 1


def test_review28_34_fingerprint_rejects_replaced_and_special_entries(tmp_path, monkeypatch):
    import os
    from articulous.filesystem import tree_fingerprint
    root = tmp_path / 'stage'
    root.mkdir()
    entry = root / 'artifact'
    entry.symlink_to(tmp_path / 'elsewhere')
    with pytest.raises(ValueError, match='regular file'):
        tree_fingerprint(root)
    entry.unlink()
    entry.write_bytes(b'original')
    opened = os.open

    def swap(name, flags, **kwargs):
        if name == 'artifact':
            replacement = root / 'replaced'
            replacement.write_bytes(b'different')
            replacement.replace(entry)
        return opened(name, flags, **kwargs)

    monkeypatch.setattr(os, 'open', swap)
    with pytest.raises(ValueError, match='changed'):
        tree_fingerprint(root)


def test_review28_05_missing_or_concurrently_created_directory(tmp_path, monkeypatch):
    import os
    from articulous.filesystem import _directory_handle
    absent = tmp_path / 'new'
    with pytest.raises(FileNotFoundError), _directory_handle(absent):
        pytest.fail('admitted missing directory')
    mkdir = os.mkdir

    def concurrent(name, *, dir_fd):
        mkdir(name, dir_fd=dir_fd)
        raise FileExistsError(name)

    monkeypatch.setattr(os, 'mkdir', concurrent)
    with _directory_handle(absent, create=True) as handle:
        assert os.path.samestat(absent.stat(), os.fstat(handle))


def test_review28_05_transient_parent_obstruction(tmp_path):
    from articulous.migrations import OutputMigrations
    mode = OutputMigrations(tmp_path, {}, {})
    assert not mode._obstructing_parent(tmp_path / 'now-missing/item')


def test_review28_34_staged_mode_changes_during_open(tmp_path, monkeypatch):
    import os
    from articulous.filesystem import tree_fingerprint
    entry = tmp_path / 'page'
    entry.write_text('checked')
    opened = os.open

    def change_mode(name, flags, **kwargs):
        if name == 'page':
            entry.chmod(entry.stat().st_mode ^ 0o004)
        return opened(name, flags, **kwargs)

    monkeypatch.setattr(os, 'open', change_mode)
    with pytest.raises(ValueError, match='changed'):
        tree_fingerprint(tmp_path)


@pytest.mark.parametrize('move_rss', [False, True])
def test_review28_13_filtered_build_admits_each_manifest_path_once(site_root, seo_config, monkeypatch, move_rss):
    cli, config = seo_config
    pipeline.run_build(cli, config, site_root)
    cli.only_sections = ['rss']
    if move_rss:
        config['urls']['rss'] = '/moved.xml'
    calls = Counter()
    original = incremental_outputs._manifest_target

    def count(root, relative, checked=None):
        calls[relative] += 1
        return original(root, relative, checked)

    monkeypatch.setattr(incremental_outputs, '_manifest_target', count)
    pipeline.run_build(cli, config, site_root)
    assert calls['en/articles/first-post/index.html'] == 1
    assert set(calls.values()) == {1}
    assert (site_root / 'output/rss.xml').exists() is not move_rss


def test_review28_13_filtered_build_rechecks_retained_ancestors_after_render(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    pipeline.run_build(cli, config, site_root)
    cli.only_sections = ['rss']
    root = site_root / 'output'
    original = pipeline._run_plan

    def replace_after_render(plan, ctx):
        original(plan, ctx)
        parent = root / 'en/articles'
        parent.rename(root / 'saved')
        parent.symlink_to(root / 'saved', target_is_directory=True)

    monkeypatch.setattr(pipeline, '_run_plan', replace_after_render)
    with pytest.raises(OSError, match='ancestor is a symlink'):
        pipeline.run_build(cli, config, site_root)


def test_audit1121_03_indexes_incremental_filters_once(site_root, seo_config):
    cli, config = seo_config
    probes = []

    class ObservedSlugs(tuple):
        def __contains__(self, value):
            probes.append(value)
            return super().__contains__(value)

    cli.only_slugs = ObservedSlugs(('absent', 'first-post'))
    cli.only_sections = ('articles',)
    pipeline.run_build(cli, config, site_root)
    pipeline.run_build(cli, config, site_root)
    assert [p.parent.name for p in (site_root / 'output').rglob('index.html')] == ['first-post']
    assert not probes


def test_review30_054_sorted_fingerprint_keeps_previous_bytes(tmp_path):
    import hashlib
    import json
    import stat
    from articulous.filesystem import tree_fingerprint

    for relative in ('a0', 'a/z', 'a/a', 'Å/file'):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative)
    (tmp_path / 'empty').mkdir()
    digest = hashlib.sha256()
    for path in sorted([tmp_path, *tmp_path.rglob('*')]):
        directory = path.is_dir()
        content = b'' if directory else path.read_bytes()
        record = [path.relative_to(tmp_path).as_posix(), 'directory' if directory else 'file',
                  stat.S_IMODE(path.stat().st_mode), hashlib.sha256(content).hexdigest()]
        digest.update((json.dumps(record, ensure_ascii=True) + '\n').encode())
    assert tree_fingerprint(tmp_path) == digest.hexdigest()


def test_review30_054_rejects_directory_replacement_during_descent(tmp_path, monkeypatch):
    from articulous import filesystem

    target = tmp_path / 'mutable'
    target.mkdir()
    original = filesystem._open_directory_at

    def replace(name, *args, **kwargs):
        return original(name, *args, **kwargs)

    def substituted(parent, name, create):
        if name == 'mutable':
            target.rename(tmp_path / 'previous')
            target.mkdir()
        return replace(parent, name, create)

    monkeypatch.setattr(filesystem, '_open_directory_at', substituted)
    with pytest.raises(ValueError, match='directory changed'):
        filesystem.tree_fingerprint(tmp_path)


@pytest.mark.parametrize("rows", [[], [{"title": "Caffè", "description": "one\ntwo"}, {"tags": ["世界"]}],
                                  [{"title": "日本" * 250000}]])
def test_native_search_reuses_prepared_rows(tmp_path, monkeypatch, rows):
    import hashlib

    from articulous.filesystem import TempWorkspace

    expected = tmp_path / "expected.json"
    writers.write_native_search(expected, writers.native_search_source(rows))
    with TempWorkspace() as workspace:
        sink = pipeline.SearchSink(workspace)
        for row in rows:
            sink.append_item(row)
        digest = hashlib.sha256(b"".join(sink.encoded_lines())).hexdigest()
        assert writers.source_hash(sink) == digest
        with monkeypatch.context() as patch:
            patch.setattr(writers.json, "loads", lambda *args, **kwargs: pytest.fail("row parsed again"))
            patch.setattr(writers.json, "dumps", lambda *args, **kwargs: pytest.fail("row serialized again"))
            actual = tmp_path / "actual.json"
            writers.write_native_search(actual, writers.native_search_source(sink))
        sink.close()
    assert actual.read_bytes() == expected.read_bytes()
    encoded = [json.dumps(row, ensure_ascii=False) for row in rows]
    assert actual.read_bytes() == ("[\n" + ",\n".join(encoded) + "\n]").encode()


@pytest.mark.parametrize("count", [0, 1, 3])
def test_search_model_reuses_serialized_json(count, monkeypatch):
    from types import SimpleNamespace
    from contextlib import closing
    from unittest.mock import Mock
    from xml.sax.saxutils import escape
    from articulous.filesystem import TempWorkspace

    rows = [{"title": f"日本 {i}", "description": "<&\n>", "tags": ['"世界"'], "url": "/?a=b&c",
             "extra": {"nested": [None, i]}} for i in range(count)]
    encoded = "[\n" + ",\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n]"
    items = "".join(writers._search_item_xml(row) for row in rows)
    with TempWorkspace() as workspace, closing(pipeline.SearchSink(workspace)) as sink:
        for row in rows:
            sink.append_item(row)
        loads = Mock(wraps=json.loads)
        with monkeypatch.context() as patch:
            patch.setattr(writers.json, "loads", loads)
            patch.setattr(writers.json, "dumps", lambda *_args, **_kwargs: pytest.fail("row serialized again"))
            model = writers.write_search_model_file(workspace, "", sink)
        assert loads.call_count == count
        assert model.read_bytes() == f"<search><json>{escape(encoded)}</json>{items}</search>".encode()
        direct = writers.search_doc(SimpleNamespace(items=rows), "site")
        assert direct == model.read_text().replace("<search>", '<search site="site">')


def test_xslt_dry_run_reports_article_without_reading_snapshot(site_root, seo_config, monkeypatch, caplog):
    import logging

    cli, config = seo_config
    cli.only_sections = ["articles"]
    cli.only_slugs = ["first-post"]
    cli.dry_run = True

    def unexpected_read(_snapshot):
        pytest.fail("dry run read article XML")

    with monkeypatch.context() as patch, caplog.at_level(logging.DEBUG):
        patch.setattr(pipeline.ArticleSnapshot, "read_bytes", unexpected_read)
        pipeline.run_build(cli, config, site_root)
    expected = site_root / "output/en/articles/first-post/index.html"
    assert f"<bytes> -> {expected}" in caplog.text
    assert not expected.exists()
    cli.dry_run = False
    pipeline.run_build(cli, config, site_root)
    assert expected.is_file()


def test_spool_retains_revision_once_until_close(site_root, seo_config):
    ctx = pipeline.build_ctx_from_config(seo_config[1], False)
    path = site_root / 'template.xsl'
    path.write_text('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
                    '<!--' + 'x' * 65536 + '--><xsl:template match="/"><old/></xsl:template></xsl:stylesheet>')
    cache = {}
    engine = LxmlEngine()
    revision = engine.prepare_stylesheet(path)
    snapshot = weakref.ref(engine._stylesheet_snapshot(path, revision))
    with pipeline.closing(xslt_tasks.TaskQueue(ctx, cache)) as queue:
        for key in ('one', 'two'):
            task = pipeline._make_xslt_task(xml_input=b'<root/>', xsl_path=path, xsl_hash=revision,
                                            output_path=ctx.output_dir / key, cache=cache,
                                            cache_key=key, engine=engine, ctx=ctx)
            assert task is not None
            queue.append(task)
        del task, revision
        assert queue._file.tell() < path.stat().st_size
        path.unlink()
        for job in queue.admitted():
            job.run()
        assert snapshot() is not None
    assert snapshot() is None
    assert type(cache['one'][1]) is str
    assert b'<old/>' in (ctx.output_dir / 'two').read_bytes()


def test_task_render_does_not_retain_serialized_payload(site_root, seo_config, monkeypatch):
    import tracemalloc

    from articulous.engines import LxmlEngine

    cli, config = seo_config
    ctx = pipeline.build_ctx_from_config(config, cli.dry_run)
    source = b"x" * (8 * 1024**2)
    spec = xslt_tasks.TransformSpec(source, site_root / "xsl", site_root / "out", "big", ())
    queue = xslt_tasks.TaskQueue(ctx, {})
    recorded = []

    def measure(task):
        assert task.spec.xml_input == source
        recorded.append(tracemalloc.get_traced_memory()[0])

    monkeypatch.setattr(xslt_tasks.XsltTask, "_run", measure)
    try:
        queue.append(xslt_tasks.XsltTask(spec, LxmlEngine(), ctx, {}, ""))
        tracemalloc.start()
        list(queue.admitted())[0].run()
        assert recorded[0] < len(source) * 1.5
    finally:
        tracemalloc.stop()
        queue.close()


def test_task_index_preserves_frame_order_and_recovers_short_reads(site_root, seo_config, monkeypatch):
    from articulous.engines import LxmlEngine

    cli, config = seo_config
    ctx = pipeline.build_ctx_from_config(config, cli.dry_run)
    queue = xslt_tasks.TaskQueue(ctx, {})
    records = [b"", b"tiny", b"long" * 10_000]
    seen = []
    real_pread = pipeline.os.pread

    def short_read(fd, size, offset):
        return real_pread(fd, max(size // 2, 1), offset)

    def record(task):
        seen.append(task.spec.xml_input)

    monkeypatch.setattr(pipeline.os, "pread", short_read)
    monkeypatch.setattr(xslt_tasks.XsltTask, "_run", record)
    with pipeline.closing(queue):
        engine = LxmlEngine()
        for content in records:
            spec = xslt_tasks.TransformSpec(content, site_root / "xsl", site_root / "out", "test", ())
            queue.append(xslt_tasks.XsltTask(spec, engine, ctx, {}, ""))
        for task in queue.admitted():
            task.run()
        assert seen == records
        assert [task.spec.xml_input for task in queue] == records


def test_article_only_without_route_catalog_avoids_external_sort(site_root, seo_config, monkeypatch):
    from articulous.composition import RouteCatalog

    cli, config = seo_config
    cli.only_sections = ['articles', 'rss']
    with RouteCatalog() as routes:
        pipeline.run_build(cli, config, site_root, route_catalog=routes)
        assert [route.key for route in routes if route.section == "articles"] == [
            "article:en:second-post", "article:en:first-post", "article:fr:premier-article",
        ]
    root = site_root / "output"
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    def unexpected_sort(_store, _lang):
        pytest.fail("unused article sort")

    monkeypatch.setattr(article_store.ArticleStore, "sorted", unexpected_sort)
    cli.force_full_build = True
    pipeline.run_build(cli, config, site_root)
    assert {path: path.read_bytes() for path in before} == before


def test_warm_asset_preflight_shares_component_checks(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    directory = site_root / "assets/shared/nested"
    directory.mkdir(parents=True)
    for index in range(10):
        (directory / f"{index}.txt").write_text("unchanged")
    pipeline.run_build(cli, config, site_root)
    checks = Counter()
    real_check = asset_mirror._check_asset_component

    def track_check(path):
        checks[path] += 1
        return real_check(path)

    monkeypatch.setattr(asset_mirror, "_check_asset_component", track_check)
    pipeline.run_build(cli, config, site_root)
    assert checks
    assert set(checks.values()) == {1}
    assert site_root / "output/assets/shared/nested" in checks


@pytest.mark.parametrize('interrupt', [False, True])
def test_projection_releases_owned_spools(tmp_path, monkeypatch, interrupt):
    from test_pipeline import _art, _FakeCLI, _ctx_for
    from articulous.filesystem import TempWorkspace

    work = tmp_path / 'spools'
    work.mkdir()
    monkeypatch.setattr(pipeline, 'TempWorkspace', lambda: TempWorkspace(work))

    def articles():
        yield _art('one')
        assert list(work.iterdir())
        if interrupt:
            raise KeyboardInterrupt

    ctx = _ctx_for(tmp_path)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            pipeline._stream_projections(articles, _FakeCLI(), ctx)
    else:
        projection = pipeline._stream_projections(articles, _FakeCLI(), ctx)
        pipeline._cleanup_stream_projection(projection)
    assert not list(work.iterdir())


def test_dry_run_admission_charges_only_retained_input(site_root, seo_config):
    ctx = pipeline.build_ctx_from_config(seo_config[1], True)
    path = site_root / 'model.xml'
    path.write_bytes(b'x' * 65536)
    snapshot = pipeline.ArticleSnapshot(path, 0, 10**9, 'unused')
    for source, charge in ((snapshot, 0), (path.read_bytes(), 0), (path, 65536)):
        spec = xslt_tasks.TransformSpec(source, path, path, 'test', ())
        task = xslt_tasks.XsltTask(spec, LxmlEngine(), ctx, {}, "")
        assert next(pipeline._weighted_direct_tasks([task])).charge == charge
        with pipeline.closing(xslt_tasks.TaskQueue(ctx, {})) as queue:
            queue.append(task)
            assert next(queue.admitted()).charge == queue._file.tell() + charge


def test_whole_site_entry_points_admit_layout_once(site_root, seo_config, monkeypatch):
    from articulous import config, publication

    visits = []
    check = config.assert_disjoint_trees

    def counted(left, right):
        visits.append((left, right))
        return check(left, right)

    monkeypatch.setattr(config, 'assert_disjoint_trees', counted)
    cli, settings = seo_config
    for factory in (builds.capture_site, builds.prepare_build, publication.lock_site):
        visits.clear()
        with factory(cli, settings, site_root):
            pass
        assert len(visits) == len(set(visits)) == 3


@pytest.mark.parametrize('direction', ['nested', '..'])
def test_fingerprint_closes_replacement_if_old_descriptor_close_fails(tmp_path, monkeypatch, direction):
    from articulous import filesystem

    (tmp_path / 'nested').mkdir()
    open_directory = filesystem._open_directory_at
    close = filesystem.os.close
    replacement = []

    def observe(fd, name, create):
        opened = open_directory(fd, name, create)
        if name == direction:
            replacement.append((fd, opened))
        return opened

    def close_then_fail(fd):
        close(fd)
        if replacement and fd == replacement[0][0]:
            raise OSError('old directory close')

    with monkeypatch.context() as patch:
        patch.setattr(filesystem, '_open_directory_at', observe)
        patch.setattr(filesystem.os, 'close', close_then_fail)
        with pytest.raises(OSError, match='old directory close'):
            filesystem.tree_fingerprint(tmp_path)
    with pytest.raises(OSError):
        filesystem.os.fstat(replacement[0][1])


def test_task_append_failure_preserves_offsets(tmp_path, seo_config, monkeypatch):
    ctx = pipeline.build_ctx_from_config(seo_config[1], False)
    path = tmp_path / 'absent'
    seen = []
    monkeypatch.setattr(xslt_tasks.XsltTask, '_run', lambda task: seen.append(task.spec.xml_input))
    with pipeline.closing(xslt_tasks.TaskQueue(ctx, {})) as queue:
        for source in (b'first', path, b'last'):
            spec = xslt_tasks.TransformSpec(source, path, path, 'test', ())
            task = xslt_tasks.XsltTask(spec, LxmlEngine(), ctx, {}, "")
            if source == path:
                with pytest.raises(FileNotFoundError):
                    queue.append(task)
                with monkeypatch.context() as patch:
                    patch.setattr(xslt_tasks, 'input_bytes', lambda _: 2**64)
                    with pytest.raises(struct.error):
                        queue.append(task)
            else:
                queue.append(task)
        for job in queue.admitted():
            job.run()
    assert seen == [b'first', b'last']


def test_task_index_rejects_short_and_inconsistent_frames(tmp_path, seo_config):
    ctx = pipeline.build_ctx_from_config(seo_config[1], False)
    spec = xslt_tasks.TransformSpec(b'', tmp_path, tmp_path, 'test', ())
    with pipeline.closing(xslt_tasks.TaskQueue(ctx, {})) as queue:
        queue.append(xslt_tasks.XsltTask(spec, LxmlEngine(), ctx, {}, ""))
        length = queue._file.tell()
        frame = xslt_tasks._TASK_FRAME.pack(length, length)
        for size in range(len(frame)):
            queue._index.seek(0)
            queue._index.write(frame)
            queue._index.truncate(size)
            with pytest.raises(ValueError, match='frame 1'):
                next(queue.admitted())
        for size in (0, length - 1, length + 1, 2**64 - 1, length):
            queue._index.seek(0)
            queue._index.write(xslt_tasks._TASK_FRAME.pack(size, size))
            if size == length:
                assert next(queue.admitted()).charge == length
            else:
                with pytest.raises(ValueError, match='frame 1'):
                    next(queue.admitted())


def test_path_limit_probes_share_only_known_ancestors(tmp_path, monkeypatch):
    calls = Counter()
    limits = {}
    root = tmp_path / 'root'
    mounted = tmp_path / 'mounted'

    def probe(parent, key):
        import errno
        calls[parent] += 1
        if parent == mounted:
            return 5 if key == 'PC_NAME_MAX' else 4096
        if parent != tmp_path:
            raise FileNotFoundError(errno.ENOENT, 'absent')
        return 4096

    monkeypatch.setattr(pipeline.os, 'pathconf', probe)
    for n in range(50):
        output_admission.validate_path_length(root / 'deep' / str(n) / 'page', limits=limits)
    assert calls[root] == calls[root / 'deep'] == 1
    assert calls[tmp_path] == 2
    with pytest.raises(ValueError, match='component exceeds'):
        output_admission.validate_path_length(mounted / 'long-name', limits=limits)
    assert calls[mounted] == 2


def test_listing_batch_spills_and_replays_in_language_order():
    import tempfile
    from unittest.mock import Mock
    from articulous.pipeline import _ListingRecords
    with tempfile.SpooledTemporaryFile(max_size=128) as spool:
        batches = []
        for lang in ('fr', 'en'):
            records = _ListingRecords(spool)
            for page in range(100):
                records.record(f'index:{lang}:{page}', f'{lang}/{page}/index.html')
            batches.append(records)
        assert spool.tell() > 128
        manifest = Mock()
        for batch in reversed(batches):
            batch.replay(manifest)
        assert [call.args[0] for call in manifest.record.call_args_list] == [
            f'index:{lang}:{page}' for lang in ('en', 'fr') for page in range(100)]
