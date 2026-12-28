"""LIFE-001: retained child iterators cannot outlive captured-source ownership."""
from articulous import article_store
from articulous.builds import prepare_build
from articulous.extensions import BuildComposition
from articulous.builds import capture_site
from articulous.capture_adapter import Snapshot
import pytest


class RetainedReader:
    def __init__(self, source):
        self.source = iter(source)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.source)

    def close(self):
        self.source.close()
        self.closed = True


def _retain_spool_readers(monkeypatch, children, reader=RetainedReader):
    original = article_store._read_pickled_articles

    def retained(path, count):
        child = reader(original(path, count))
        children.append(child)
        return child

    monkeypatch.setattr(article_store, '_read_pickled_articles', retained)


def test_life001_snapshot_closes_every_retained_child_reader(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    children = []
    snapshots = []
    readers = []
    def compose(snapshot):
        snapshots.append(snapshot)
        _retain_spool_readers(monkeypatch, children)
        readers.append(snapshot.articles())
        next(readers[0])
        return BuildComposition()
    with prepare_build(cli, config, site_root, composer=compose):
        snapshots[0].close()
        assert children
        assert all(child.closed for child in children)
    readers[0].close()


def test_life001_child_close_failure_still_settles_all_spools(site_root, seo_config, monkeypatch):
    import pytest
    cli, config = seo_config
    failures = []
    children = []
    snapshots = []
    readers = []
    class FaultyReader(RetainedReader):
        def close(self):
            super().close()
            if failures:
                raise OSError('child close failed after settlement')
    def compose(snapshot):
        snapshots.append(snapshot)
        _retain_spool_readers(monkeypatch, children, FaultyReader)
        readers.append(snapshot.articles())
        next(readers[0])
        return BuildComposition()
    with prepare_build(cli, config, site_root, composer=compose):
        failures.append(True)
        with pytest.raises(OSError, match='child close failed'):
            snapshots[0].close()
        assert all(child.closed for child in children)
        assert all(source.closed for source in snapshots[0]._store._files.values())
        assert snapshots[0]._store._sources.closed
    readers[0].close()


def retained_storage(snapshot: Snapshot):
    paths = snapshot._store._workspace._paths
    return len(paths), sum(path.stat().st_size for path in paths)


def test_review011_repeated_reads_reuse_sorted_spools(site_root, seo_config):
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        assert isinstance(snapshot, Snapshot)
        assert retained_storage(snapshot)[0] == 3
        expected = list(snapshot.articles())
        first = retained_storage(snapshot)
        assert first[0] == 5
        for _ in range(9):
            assert list(snapshot.articles()) == expected
            assert retained_storage(snapshot) == first
        paths = list(snapshot._store._workspace._paths)
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("damage", [b"", b"corrupted"])
def test_capture_reuses_and_verifies_content_slices(site_root, seo_config, damage):
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        assert isinstance(snapshot, Snapshot)
        first = snapshot.articles()
        saved = next(first).source_xml
        reader = snapshot._reader
        assert reader is not None
        assert reader.mode == "rb"
        assert next(snapshot.articles()).source_xml == saved
        assert list(first)
        assert snapshot._reader is reader
        assert reader.tell() == 0
        with open(reader.name, "wb") as target:
            target.write(damage)
        with pytest.raises(ValueError, match="changed or truncated") as error:
            next(snapshot.articles())
        assert error.traceback and not snapshot._active
    assert reader.closed
    assert isinstance(saved, bytes) and saved


def test_capture_keeps_live_and_external_snapshots_separate_from_private_slices(site_root, seo_config, monkeypatch):
    from dataclasses import replace
    from hashlib import sha256
    from articulous.articles import ArticleSnapshot, parse_article_xml

    cli, config = seo_config
    path = site_root / "content/en/first-post.xml"
    article = parse_article_xml(path)
    assert article is not None
    original = path.read_bytes()
    live = ArticleSnapshot(path, 0, len(original), sha256(original).hexdigest(), whole_file=True)
    other = site_root / "other.xml"
    other.write_bytes(b"xx<article/>yy")
    external = ArticleSnapshot(other, 2, 10, sha256(b"<article/>").hexdigest())
    records = [article, replace(article, slug="external", source_xml=external),
               replace(article, slug="live", source_xml=live), replace(article, slug="path", source_xml=None)]
    monkeypatch.setattr("articulous.capture_adapter.article_stream_factory", lambda *_: records.__iter__)
    with capture_site(cli, config, site_root) as captured:
        assert [row.source_xml for row in captured.articles("en")] == [original, b"<article/>", original, original]
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="changed or truncated") as error:
            list(captured.articles("en"))
        assert isinstance(captured, Snapshot)
        assert error.traceback and not captured._active


def test_review011_readers_borrow_independent_handles_and_keep_tie_order(site_root, seo_config):
    import lxml.etree as etree
    for path in (site_root / 'content').rglob('*.xml'):
        tree = etree.parse(str(path))
        tree.find('date').text = '2024-01-01'
        tree.write(str(path))
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        assert isinstance(snapshot, Snapshot)
        first, second = snapshot.articles(), snapshot.articles()
        assert next(first).slug == next(second).slug == 'first-post'
        first.close()
        assert [article.slug for article in second] == ['second-post', 'premier-article']
        assert [article.slug for article in snapshot.articles()] == ['first-post', 'second-post', 'premier-article']
        assert retained_storage(snapshot)[0] == 5
        retained = snapshot.articles()
        next(retained)
        paths = list(snapshot._store._workspace._paths)
    with pytest.raises(ValueError, match='closed'):
        next(retained)
    assert all(not path.exists() for path in paths)


def test_capture_orders_have_independent_handles_and_one_cutoff(site_root, seo_config):
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        assert isinstance(snapshot, Snapshot)
        discovery = snapshot.discovery_articles()
        language = snapshot.original_articles("en")
        global_order = snapshot.original_articles()
        readers = (discovery, language, global_order)
        first = [next(reader) for reader in readers]
        assert first[0] == next(snapshot.discovery_articles())
        assert first[1] == next(snapshot.original_articles("en"))
        assert first[2] == next(snapshot.original_articles())
    for reader in readers:
        with pytest.raises(ValueError, match="closed"):
            next(reader)


def test_review011_sort_failure_settles_owned_files_on_context_exit(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    write = article_store._write_sorted_article_chunk
    paths = []

    def fail(workspace, articles):
        write(workspace, articles)
        paths.extend(workspace._paths)
        raise OSError('sort failure after allocation')

    snapshot = None
    with pytest.raises(OSError, match='sort failure'):
        with capture_site(cli, config, site_root) as snapshot:
            monkeypatch.setattr(article_store, '_write_sorted_article_chunk', fail)
            next(snapshot.articles())
    assert isinstance(snapshot, Snapshot)
    assert snapshot._active == set()
    assert paths
    assert all(not path.exists() for path in paths)


def test_review28_38_global_capture_ties_follow_source_path_order(site_root, seo_config):
    import lxml.etree as etree

    content = site_root / 'content'
    french = content / 'fr/premier.xml'
    french.rename(content / 'a.xml')
    for article in content.rglob('*.xml'):
        tree = etree.parse(str(article))
        tree.find('date').text = '2024-01-01'
        tree.write(str(article))
    cli, config = seo_config
    with capture_site(cli, config, site_root) as captured:
        assert [article.slug for article in captured.articles()] == [
            'premier-article', 'first-post', 'second-post']
        assert [article.slug for article in captured.articles('en')] == ['first-post', 'second-post']


def test_multilingual_capture_stays_within_descriptor_budget(tmp_path, monkeypatch):
    import resource
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from articulous.filesystem import TempWorkspace

    languages = tuple(f"x{index:02}" for index in range(40))
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    articles = [
        SimpleNamespace(lang=languages[index % len(languages)], source_xml=None,
                        source_path=tmp_path / f"{index:04}.xml",
                        datetime=start + timedelta(days=index % 3))
        for index in range(120)
    ]

    def article_factory(*_args):
        return articles.__iter__

    monkeypatch.setattr("articulous.capture_adapter.article_stream_factory", article_factory)
    monkeypatch.setattr(article_store, "_SORT_CHUNK_SIZE", 1)
    expected = sorted(articles, key=_test_capture_order)
    limits = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(32, limits[0]), limits[1]))
    try:
        with TempWorkspace() as workspace:
            snapshot = Snapshot(SimpleNamespace(languages=(*languages, "empty")), workspace)
            try:
                assert list(snapshot.discovery_articles()) == articles
                assert list(snapshot.original_articles()) == expected
                assert list(snapshot.original_articles()) == expected
            finally:
                snapshot.close()
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, limits)


def _test_capture_order(article):
    return -article.datetime.timestamp(), article.source_path


def test_workspace_cleanup_retries_only_failed_paths(tmp_path, monkeypatch):
    from pathlib import Path
    from articulous.filesystem import TempWorkspace

    workspace = TempWorkspace(tmp_path)
    for _ in range(5):
        workspace.named_file().close()
    paths = list(workspace._paths)
    attempts = []
    unlink = Path.unlink

    def fail_once(path, **kwargs):
        attempts.append(path)
        if len(attempts) == 2:
            raise OSError('busy')
        unlink(path, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_once)
    with pytest.raises(OSError, match='busy'):
        workspace.cleanup()
    assert attempts == paths
    assert list(workspace._paths) == [paths[1]]
    workspace.cleanup()
    assert attempts == paths + [paths[1]]
    assert not list(tmp_path.iterdir())


def test_sort_retirement_keeps_borrowed_inputs_across_rounds(tmp_path, monkeypatch):
    from articulous.filesystem import TempWorkspace

    monkeypatch.setattr(article_store, '_SORT_MERGE_FAN_IN', 2)
    with TempWorkspace(tmp_path) as workspace:
        inputs = [article_store._write_sorted_article_chunk(workspace, []) for _ in range(13)]
        borrowed = set(workspace._paths)
        runs = article_store.consolidate_sorted_chunks(workspace, inputs, keep_inputs=True)
        assert set(workspace._paths) == borrowed.union(path for path, _ in runs)
        article_store.SortedArticleBatch(workspace, runs, 0).discard_chunks()
        assert set(workspace._paths) == borrowed == set(tmp_path.iterdir())
