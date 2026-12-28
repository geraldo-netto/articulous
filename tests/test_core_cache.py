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

    monkeypatch.setattr(runtime, "_write_cache_atomic", rejected)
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
    from articulous import incremental_cache
    from articulous.cache_store import CacheSelection
    cache = runtime.TrackedCache()
    cache['article:en:a'] = ['key', 'en']
    ctx = SimpleNamespace(output_dir=tmp_path, cache_retention_days=1)
    roots = {}
    selected = CacheSelection(tmp_path / 'cache', tmp_path / 'cache')
    if not saved:
        monkeypatch.setattr(incremental_cache, 'save_cache', lambda *_: False)
    assert incremental_cache._save_fingerprints(ctx, cache, roots, selected) is saved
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


def test_touched_partition_hints_follow_stamp_replacement_and_removal(tmp_path, cache_clock, monkeypatch):
    from articulous import cache_store
    from unittest.mock import Mock
    base = tmp_path / 'cache'
    active = cache_store.partition_path(base, tmp_path / 'active')
    active.parent.mkdir()
    now = cache_clock[0]
    record = {'__last_used__': now - 86401, '__generation__': 'fresh'}
    paths = {}
    for i in range(32):
        root = str(tmp_path / str(i))
        path = cache_store.partition_path(base, tmp_path / str(i))
        path.write_text(json.dumps(cache_store.partitioned_payload({root: record}), indent=2))
        cache_activity.CacheActivity(path, base).touch(root, record, now)
        paths[root] = path

    prune = Mock(wraps=cache_store._prune_root)
    monkeypatch.setattr(cache_store, '_prune_root', prune)
    for _ in range(4):
        cache_store._expire_partitions(active, 1, tmp_path, base)
    assert prune.call_count == len(paths)
    first, second = list(paths)[:2]
    cache_activity.activity_path(base, first).unlink()
    cache_activity.CacheActivity(paths[second], base).touch(second, record, now + 1)
    cache_store._expire_partitions(active, 1, tmp_path, base)
    assert prune.call_count == len(paths) + 2
    assert not paths[first].exists() and paths[second].exists()
    cache_clock[0] += 86400
    cache_store._expire_partitions(active, 1, tmp_path, base)
    assert [root for root, path in paths.items() if path.exists()] == [second]


def test_fuzz_activity_hints_require_current_stamp(tmp_path):
    from articulous import cache_usage_index as index
    base = tmp_path / 'cache'
    base.touch()
    root = str(tmp_path)
    stamp = cache_activity.activity_path(base, root)
    stamp.touch()
    header = index.file_generation(base.stat())
    generation = index.file_generation(stamp.stat())
    rng = random.Random(33006)
    assert index.reusable_usage(base, [*header, root, generation, 0], base)
    for _ in range(32):
        size = rng.randrange(0, 10)
        value = rng.choice([None, {}, [], rng.randbytes(size).hex(), -1])
        for tail in ([value, generation, 0], [root, value, 0], [root, generation, -1], [value, 0]):
            assert index.reusable_usage(base, [*header, *tail], base) is None


def test_partition_sweeps_coalesce_without_blocking_admission(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from articulous import cache_store

    base = tmp_path / 'cache'
    first = cache_store.partition_path(base, tmp_path / 'a')
    second = cache_store.partition_path(base, tmp_path / 'b')
    first.parent.mkdir()
    entered, finish = Event(), Event()
    scans = []

    def paused(active, *_):
        scans.append(active)
        entered.set()
        assert finish.wait(5)
        return []

    monkeypatch.setattr(cache_store, '_partition_entries', paused)
    with ThreadPoolExecutor(2) as pool:
        initial = pool.submit(cache_store._expire_partitions, first, 3, tmp_path, base)
        try:
            assert entered.wait(5)
            pool.submit(cache_store._expire_partitions, second, 3, tmp_path, base).result(timeout=3)
            with cache_store.partition_directory_lock(first.parent, pruning=True):
                assert scans == [first]
        finally:
            finish.set()
        initial.result(timeout=5)
    cache_store._expire_partitions(second, 3, tmp_path, base)
    assert scans == [first, second]


def test_ambiguous_cache_is_a_miss_and_defers_retirement(tmp_path):
    activity = cache_activity.CacheActivity(tmp_path / 'cache', tmp_path / 'cache')
    root = str(tmp_path / 'output')
    stamp = cache_activity.activity_path(activity.base, root)
    current = [stamp.name, 'active', 0, 0]
    stamp.write_text(json.dumps(current))
    pending = json.dumps({root: current})
    activity.queue.write_text(pending)
    rng = random.Random(33086)
    for name in ['__generation__', root, *[rng.randbytes(12).hex() for _ in range(24)]]:
        duplicate = json.dumps(name) + ':{}'
        raw = '{"%s":{%s,%s}}' % (cache_activity.CACHE_ROOTS_KEY, duplicate, duplicate)
        activity.cache.write_text(raw)
        assert not runtime.load_cache(activity.cache)
        with pytest.raises(ValueError, match='duplicate key'):
            activity.recover(tmp_path)
        assert activity.queue.read_text() == pending and stamp.exists()
    valid = {cache_activity.CACHE_ROOTS_KEY: {}}
    activity.cache.write_text(json.dumps(valid))
    assert runtime.load_cache(activity.cache) == valid
    activity.recover(tmp_path)
    assert not stamp.exists() and not activity.queue.exists()


@pytest.mark.parametrize('bad_backup', [True, False])
def test_ambiguous_cache_never_replaces_concurrent_roots(tmp_path, bad_backup):
    from articulous.backends import publication_snapshots as state

    rng = random.Random(35017)
    good = '{"__output_roots__":{"other":2,"active":1}}'
    invalid = ['null', '[]', '0', '""', '{"active":0,"active":1}']
    for number, payload in enumerate(rng.sample(invalid, len(invalid))):
        bad = '{"__output_roots__":' + payload + '}'
        path, backup = tmp_path / 'cache', tmp_path / str(number)
        path.write_text(bad if bad_backup else good)
        claim = state.snapshot(path, backup)
        current = good if bad_backup else bad
        path.write_text(current)
        with pytest.raises(ValueError):
            state.restore_cache(path, backup, claim, 'installed', 'active')
        assert path.read_text() == current
        assert backup.read_text() == (bad if bad_backup else good)


def test_pending_ownership_requires_canonical_output_names(tmp_path):
    from articulous.ownership import load_ownership, ownership_path

    target = tmp_path / 'a' / 'b'
    target.parent.mkdir()
    target.write_text('keep')
    data = dict(output_dir=str(tmp_path), version=2, pending=True, routes={}, existing={},
                generation=None, translations=None)
    rng = random.Random(35074)
    paths = ['a//b', 'a/./b', './a/b', 'a/b/', 'a\\b', 'assets/b', 'a/../b', 'a:b', 'a/\ud800']
    paths.extend('a/' + chr(rng.randrange(32)) + 'b' for _ in range(16))
    for name in paths:
        ownership_path(tmp_path).write_text(json.dumps(dict(data, paths={name: 'k'})))
        with pytest.raises(ValueError, match='ownership'):
            load_ownership(tmp_path)
    ownership_path(tmp_path).write_text(json.dumps(dict(data, paths={'a/b': 'k'})))
    assert load_ownership(tmp_path).paths == {'a/b': 'k'}
    assert target.read_text() == 'keep'


def test_recovery_does_not_exclude_disjoint_partition_admission(tmp_path, monkeypatch):
    from articulous import cache_store
    base = tmp_path / 'cache'
    path = cache_store.partition_path(base, tmp_path / 'a')
    path.parent.mkdir()
    visits = []

    def recover(activity, project):
        with cache_store.partition_directory_lock(path.parent, pruning=True):
            visits.append(activity.cache)
        with pytest.raises(FileExistsError), cache_store.lock_file(cache_store.cache_lock_path(path)):
            pytest.fail('maintenance must retain its per-cache lock')

    monkeypatch.setattr(cache_store.CacheActivity, 'recover', recover)
    cache_store._recover_partition_queue(path, tmp_path, base)
    assert visits == [path]


def test_deferred_shared_retirement_prevents_namespace_activation(tmp_path, monkeypatch):
    from articulous import cache_store

    base = tmp_path / 'cache'
    queue = cache_store.retirement_queue(base)
    queue.touch()
    checks = iter((True, False))
    monkeypatch.setattr(cache_store, '_has_pending_journal', lambda *_: next(checks))
    selection = cache_store.CacheSelection(base, base)
    cache_store.finish_cache_update(selection, 0, True)
    assert queue.exists() and not cache_store.cache_namespace(base).exists()
    queue.unlink()
    cache_store.finish_cache_update(selection, 0, True)
    assert cache_store.cache_namespace(base).exists()


def test_ordered_partition_reuses_fingerprint_storage():
    from articulous.cache_store import partitioned_payload

    record = {'__last_used__': 0, '__generation__': 'x', 'article': ['digest']}
    assert partitioned_payload({'root': record})['__output_roots__']['root'] is record
    unordered = dict(reversed(list(record.items())))
    ordered = partitioned_payload({'root': unordered})['__output_roots__']['root']
    assert list(ordered.items()) == list(record.items())


def test_disjoint_task_caches_do_not_share_write_lock():
    from concurrent.futures import ThreadPoolExecutor

    first, second = runtime.TrackedCache(), runtime.TrackedCache()
    with ThreadPoolExecutor(1) as pool, first.write_lock:
        pool.submit(runtime.update_cache, second, 'key', (1,)).result(timeout=5)
    assert not first.dirty and second.dirty and second['key'] == [1]
