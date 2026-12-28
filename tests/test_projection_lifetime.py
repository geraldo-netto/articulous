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
