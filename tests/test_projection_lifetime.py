"""Interrupted writes release projection readers even when callers retain iterators."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from articulous import sitemaps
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
        assert entries.gi_frame is None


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
    generate = getattr(pipeline, f'_write_{kind}_model_file')
    with TempWorkspace() as store, closing(sink_type(store)) as sink:
        sink.append(dict(title='a', tags=[], description='', url='u', modified=''))
        entries = sink.values()
        monkeypatch.setattr(sink, 'values', lambda: entries)
        with pytest.raises(OSError, match='write failed'):
            generate(workspace, '', sink)
        assert entries.gi_frame is None
