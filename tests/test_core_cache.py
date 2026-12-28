"""Incremental cache semantics and maintenance boundaries."""
import json
import random
import sys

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


def test_cache_encoding_failures_preserve_bytes_and_dirty_state(tmp_path, monkeypatch):
    path = tmp_path / 'cache'
    path.write_text('old')
    cache = runtime.TrackedCache()
    cycle = []
    cycle.append(cycle)
    deep = []
    for _ in range(sys.getrecursionlimit()):
        deep = [deep]
    invalid = [cycle, deep]
    limit = sys.get_int_max_str_digits()
    if limit:
        invalid.append(10 ** limit)
    rng = random.Random(33085)
    for value in invalid:
        cache['key'] = {rng.randbytes(12).hex(): value}
        assert not runtime.save_cache(path, cache)
        assert cache.dirty and path.read_text() == 'old'
    cache['key'] = 10 ** (limit - 1) if limit else 0
    assert runtime.save_cache(path, cache)
    assert not cache.dirty and json.loads(path.read_text()) == cache

    def rejected(*args):
        raise ValueError('unsafe path')

    monkeypatch.setattr(runtime, 'write_text_atomic', rejected)
    with pytest.raises(ValueError, match='unsafe path'):
        runtime.save_cache(path, cache)


def test_rollback_verifies_backup_without_rewriting_identical_cache(tmp_path):
    from articulous.backends import publication_snapshots as snapshots
    path = tmp_path / 'cache'
    path.write_bytes(b'prior' * 250000)
    backup = tmp_path / 'saved'
    claim = snapshots.snapshot(path, backup)
    before = path.stat()
    snapshots.restore_cache(path, backup, claim, 'installed', 'root')
    assert path.stat().st_ino == before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    backup.write_bytes(b'invalid')
    with pytest.raises(ValueError, match='snapshot bytes changed'):
        snapshots.restore_cache(path, backup, claim, 'installed', 'root')
    assert path.stat().st_ino == before.st_ino


@pytest.mark.parametrize('saved', [False, True])
def test_local_incremental_cache_transfers_without_losing_history(tmp_path, monkeypatch, saved):
    from types import SimpleNamespace
    from articulous import pipeline
    from articulous.cache_store import CacheSelection
    cache = runtime.TrackedCache()
    cache['article:en:a'] = ['key', 'en']
    ctx = SimpleNamespace(output_dir=tmp_path, cache_retention_days=1)
    roots = {}
    selected = CacheSelection(tmp_path / 'cache', tmp_path / 'cache')
    if not saved:
        monkeypatch.setattr(pipeline, 'save_cache', lambda *_: False)
    assert pipeline._save_fingerprints(ctx, cache, roots, selected) is saved
    assert roots[str(tmp_path)] is cache and cache.dirty
    assert cache['article:en:a'] == ['key', 'en']
    assert selected.path.exists() is saved


def test_journal_discovery_filters_siblings_in_one_pass(monkeypatch, tmp_path):
    from articulous import cache_store

    class Children(list):
        def remove(self, value):
            pytest.fail('quadratic removal')

    children = Children(['keep', *[f'.out{i}.articulous-transaction' for i in range(5000)], '.keep'])
    monkeypatch.setattr(cache_store.os, 'walk', lambda *args, **kwargs: [(tmp_path, children, [])])
    monkeypatch.setattr(cache_store, '_pending_journal', lambda *_: False)
    assert not cache_store._has_pending_journal(tmp_path / 'cache', tmp_path)
    assert children == ['keep', '.keep']
