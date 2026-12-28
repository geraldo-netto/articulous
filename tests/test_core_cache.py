"""Incremental cache semantics and maintenance boundaries."""
import json
import random

import pytest

from articulous import cache_activity, runtime


def test_cache_pop_tracks_only_successful_removals():
    cache = runtime.TrackedCache({'active': None})
    with pytest.raises(KeyError, match='missing'):
        cache.pop('missing')
    assert cache.pop('missing', None) is None
    assert cache.pop('missing', 0) == 0
    assert not cache.dirty
    assert cache.pop('active') is None
    assert cache.dirty and not cache


def test_retirement_queue_rejects_duplicate_roots(tmp_path):
    activity = cache_activity.CacheActivity(tmp_path / 'cache', tmp_path / 'cache')
    root = str(tmp_path / 'output')
    stamp = cache_activity.activity_path(activity.base, root)
    first = [stamp.name, 'active', 0, 0]
    stamp.write_text(json.dumps(first))
    rng = random.Random(33063)
    for generation in ['active', *[rng.randbytes(12).hex() for _ in range(16)]]:
        second = [stamp.name, generation, 0, 0]
        data = '{' + ','.join(json.dumps(root) + ':' + json.dumps(item) for item in (first, second)) + '}'
        activity.queue.write_text(data)
        with pytest.raises(ValueError, match='duplicate key'):
            activity.recover(tmp_path, {})
        assert activity.queue.read_text() == data and stamp.exists()
    activity.queue.write_text(json.dumps({root: first}))
    activity.recover(tmp_path, {})
    assert not stamp.exists() and not activity.queue.exists()
