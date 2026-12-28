"""Incremental cache semantics and maintenance boundaries."""
import pytest

from articulous import runtime


def test_cache_pop_tracks_only_successful_removals():
    cache = runtime.TrackedCache({'active': None})
    with pytest.raises(KeyError, match='missing'):
        cache.pop('missing')
    assert cache.pop('missing', None) is None
    assert cache.pop('missing', 0) == 0
    assert not cache.dirty
    assert cache.pop('active') is None
    assert cache.dirty and not cache
