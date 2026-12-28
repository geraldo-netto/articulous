"""Interrupted writes release projection readers even when callers retain iterators."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from articulous import projection_writers, sitemaps
from articulous.filesystem import TempWorkspace


def test_interrupted_shard_write_closes_retained_iterator(monkeypatch):
    with TempWorkspace() as workspace:
        shard, = sitemaps.partition_sitemap(workspace, ['https://example.test/'], *sitemaps.LIMITS)
        entries = shard.values()
        monkeypatch.setattr(sitemaps.SitemapSlice, 'values', lambda _: entries)
        output = Mock()
        writer = Mock()
        writer.write.side_effect = [None, OSError('write failed')]
        output.open.return_value = nullcontext(writer)
        with pytest.raises(OSError, match='write failed'):
            shard.write(output)
        assert getattr(entries, "gi_frame") is None


@pytest.mark.parametrize('kind', ['search', 'sitemap'])
def test_interrupted_model_write_closes_retained_iterator(monkeypatch, kind):
    from contextlib import closing
    from articulous import pipeline

    workspace = Mock()
    writer = Mock()
    workspace.named_file.return_value = nullcontext(writer)

    def write(value):
        if value.startswith(('<url>', '<item>')):
            raise OSError('write failed')

    writer.write.side_effect = write
    sink_type = pipeline.SearchSink if kind == 'search' else pipeline.SitemapSink
    generate = getattr(projection_writers, f'write_{kind}_model_file')
    with TempWorkspace() as store, closing(sink_type(store)) as sink:
        sink.append(dict(title='a', tags=[], description='', url='u', modified=''))
        entries = sink.values()
        monkeypatch.setattr(sink, 'values', lambda: entries)
        with pytest.raises(OSError, match='write failed'):
            generate(workspace, '', sink)
        assert getattr(entries, "gi_frame") is None


@pytest.mark.parametrize('consumer', ['snapshot', 'projection'])
def test_ingestion_failure_closes_retained_source(tmp_path, monkeypatch, consumer):
    from articulous import articles, capture_adapter, pipeline
    from test_pipeline import _art, _ctx_for, _FakeCLI

    def inputs():
        yield _art('first')

    source = inputs()
    ctx = _ctx_for(tmp_path)
    monkeypatch.setattr(pipeline.ArticleStore, 'append', Mock(side_effect=OSError('store failed')))
    with TempWorkspace() as workspace, pytest.raises(OSError, match='store failed'):
        if consumer == 'snapshot':
            monkeypatch.setattr(capture_adapter, 'article_stream_factory', lambda *_: lambda: source)
            capture_adapter.Snapshot(ctx, workspace)
        else:
            pipeline._stream_projections(lambda: source, _FakeCLI(), ctx, workspace, collect_articles=True)
    assert getattr(source, "gi_frame") is None
    with articles.owned_iterator([1]) as plain:
        assert list(plain) == [1]


def test_parse_failure_closes_retained_discovery(tmp_path, monkeypatch):
    from articulous import articles

    paths = (path for path in [tmp_path / 'first.xml'])
    monkeypatch.setattr(articles, '_discover_article_files', lambda _: paths)
    monkeypatch.setattr(articles, 'parse_article_xml', Mock(side_effect=OSError('read failed')))
    with pytest.raises(OSError, match='read failed'):
        next(articles.iter_articles(tmp_path))
    assert getattr(paths, "gi_frame") is None


def _cleanup_callback(owner, resources):
    from functools import partial
    from articulous import pipeline

    if owner == 'store':
        store = pipeline.ArticleStore(Mock())
        store._files.update({'en': resources[0], 'fr': resources[1]})
        store._sources = resources[2]
        return store.close
    projection = pipeline.StreamProjection(resources[0], resources[1], [], 0, translations=resources[2])
    return partial(pipeline._cleanup_stream_projection, projection)


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('failures', [1, 2])
@pytest.mark.parametrize('owner', ['store', 'projection'])
def test_cleanup_preserves_active_error_and_each_callback(active, failures, owner):
    resources = [Mock() for _ in range(3)]
    for index in range(failures):
        resources[index].close.side_effect = OSError(str(index))
    close = _cleanup_callback(owner, resources)
    with pytest.raises(ExceptionGroup if failures > 1 else OSError) as caught:
        try:
            if active:
                raise RuntimeError('building')
        finally:
            close()
    error = caught.value
    errors = error.exceptions if isinstance(error, ExceptionGroup) else [error]
    assert list(map(str, errors)) == list(map(str, range(failures)))
    assert isinstance(error.__context__, RuntimeError) == active
    for resource in resources:
        resource.close.assert_called_once_with()


def test_failed_writer_eviction_is_retried_at_teardown():
    from articulous.article_store import ArticleStore

    with TempWorkspace() as workspace:
        store = ArticleStore(workspace)
        first = Mock()
        first.close.side_effect = [OSError('eviction'), None]
        store._files['a'] = first
        for lang in 'bcd':
            store._writer(lang)
        with pytest.raises(OSError, match='eviction'):
            store._writer('e')
        store.close()
        assert first.close.call_count == 2


def test_sort_failure_settles_retained_article_iterator(monkeypatch):
    from articulous import article_store

    with TempWorkspace() as workspace:
        store = article_store.ArticleStore(workspace)
        source = (n for n in range(3))
        monkeypatch.setattr(store, 'iter_lang', lambda _: source)
        monkeypatch.setattr(article_store, '_SORT_CHUNK_SIZE', 1)
        monkeypatch.setattr(article_store, '_write_sorted_article_chunk', Mock(side_effect=OSError('full')))
        with pytest.raises(OSError, match='full') as error:
            store.sorted('en')
        assert error.traceback and getattr(source, "gi_frame") is None


@pytest.mark.parametrize('borrowed', [False, True])
def test_sort_merges_release_only_owned_groups(monkeypatch, borrowed):
    from articulous import article_store

    monkeypatch.setattr(article_store, '_SORT_MERGE_FAN_IN', 2)
    chunks = [(i, 1) for i in range(5)]
    released = []
    workspace = Mock()
    workspace.discard.side_effect = released.append

    def merge(owner, group, order):
        if group[0][0] == 2:
            assert released == ([] if borrowed else [0, 1])
        return (tuple(item[0] for item in group), sum(item[1] for item in group))

    monkeypatch.setattr(article_store, '_merge_chunk_group', merge)
    result = article_store.consolidate_sorted_chunks(workspace, chunks, keep_inputs=borrowed)
    assert result[-1] == (((4,), 1) if borrowed else (4, 1))
    assert sum(count for _, count in result) == 5
    assert (0 in released) != borrowed


@pytest.mark.parametrize('budget', [1, 100, 200, 450, 262144])
def test_interleaved_articles_batch_writer_misses(monkeypatch, budget):
    from types import SimpleNamespace
    from articulous import article_store

    monkeypatch.setattr(article_store, '_PENDING_BYTES', budget)
    with TempWorkspace() as workspace:
        store = article_store.ArticleStore(workspace)
        writer = store._writer
        misses = []

        def observed(lang):
            if lang not in store._files:
                misses.append(lang)
            return writer(lang)

        monkeypatch.setattr(store, '_writer', observed)
        try:
            for n in range(50):
                for lang in 'abcdef':
                    store.append(lang, SimpleNamespace(source_xml=None, index=n))
                    assert store._buffered <= budget
            for lang in 'abcdef':
                assert [art.index for art in store.iter_lang(lang)] == list(range(50))
            if budget == 262144:
                assert len(misses) == 6
        finally:
            store.close()


def test_pending_language_order_survives_flush_on_the_same_language(monkeypatch):
    from types import SimpleNamespace
    from articulous import article_store

    monkeypatch.setattr(article_store, '_PENDING_BYTES', 100)
    with TempWorkspace() as workspace:
        store = article_store.ArticleStore(workspace)
        try:
            for n, lang in enumerate('abcdeee'):
                store.append(lang, SimpleNamespace(source_xml=None, index=n))
            assert [art.index for art in store.iter_lang('e')] == [4, 5, 6]
        finally:
            store.close()
