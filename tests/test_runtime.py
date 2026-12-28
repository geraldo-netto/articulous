"""Unit tests for articulous.runtime."""
import errno
import json
import logging
import operator
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from articulous.filesystem import (
    _pid_alive,
    atomic_output,
    ensure_parent_dir,
    lock_file,
    validate_path_length,
    write_text_atomic,
)
from articulous.runtime import (
    TrackedCache,
    _collect_one,
    cache_changed,
    file_hash,
    load_cache,
    run_parallel_tasks,
    save_cache,
    _admitted_rebuild,
    timed,
    update_cache,
)


@pytest.mark.parametrize("name_max,path_max", [(-1, -1), (255, 4096)])
def test_path_length_accepts_limit_boundary(tmp_path, monkeypatch, name_max, path_max):
    limits = {"PC_NAME_MAX": name_max, "PC_PATH_MAX": path_max}
    monkeypatch.setattr(os, "pathconf", lambda _path, key: limits[key])
    validate_path_length(tmp_path / ("x" * 255))


def test_path_length_rejects_encoded_component_bytes(tmp_path):
    name_max = os.pathconf(tmp_path, "PC_NAME_MAX")
    with pytest.raises(ValueError, match="component exceeds filesystem limit"):
        validate_path_length(tmp_path / ("é" * (name_max // 2 + 1)))


def test_path_length_rejects_total_path_at_limit(tmp_path, monkeypatch):
    path = tmp_path / "page.html"
    limits = {"PC_NAME_MAX": 255, "PC_PATH_MAX": len(os.fsencode(path))}
    monkeypatch.setattr(os, "pathconf", lambda _path, key: limits[key])
    with pytest.raises(ValueError, match="output path exceeds filesystem limit"):
        validate_path_length(path)


@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOENT])
def test_path_length_propagates_unavailable_limits(tmp_path, monkeypatch, code):
    def unavailable(_path, _key):
        raise OSError(code, "Cannot determine limits")
    monkeypatch.setattr(os, "pathconf", unavailable)
    with pytest.raises(OSError, match="Cannot determine limits"):
        validate_path_length(tmp_path / "page.html")


# --- _ensure_parent_dir ---

def test_ensure_parent_dir_creates(tmp_path):
    p = tmp_path / "a" / "b" / "c.txt"
    ensure_parent_dir(p)
    assert p.parent.is_dir()


def test_ensure_parent_dir_existing_parent_noop(tmp_path):
    p = tmp_path / "c.txt"
    ensure_parent_dir(p)
    assert tmp_path.is_dir()


def test_write_text_atomic_replaces_existing_file(tmp_path):
    p = tmp_path / "x.txt"
    p.write_text("old")
    write_text_atomic(p, "new")
    assert p.read_text() == "new"


def test_write_text_atomic_cleans_temp_on_encoding_error(tmp_path):
    path = tmp_path / "page.html"
    path.write_text("previous page")
    with pytest.raises(UnicodeEncodeError):
        write_text_atomic(path, "\ud800")
    assert path.read_text() == "previous page"
    assert list(tmp_path.iterdir()) == [path]


def test_write_text_atomic_new_file_is_readable(tmp_path):
    path = tmp_path / "page.html"
    write_text_atomic(path, "page")
    assert path.stat().st_mode & 0o777 == 0o644


def test_write_text_atomic_preserves_existing_permissions(tmp_path):
    path = tmp_path / "page.html"
    path.write_text("old")
    path.chmod(0o640)
    write_text_atomic(path, "new")
    assert path.stat().st_mode & 0o777 == 0o640


def test_atomic_output_rejects_link_created_during_render(tmp_path):
    path = tmp_path / "page.html"
    target = tmp_path / "manual.txt"
    target.write_text("keep")
    with pytest.raises(ValueError, match="Generated output path contains a symlink"):
        with atomic_output(path, generated=True) as staged:
            staged.write_text("rendered")
            path.symlink_to(target)
    assert target.read_text() == "keep"
    assert path.is_symlink()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["manual.txt", "page.html"]


@pytest.mark.parametrize("linked", [False, True])
def test_generated_staging_cleanup_stays_in_original_directory(tmp_path, linked):
    output = tmp_path / "output"
    output.mkdir()
    moved = tmp_path / "moved-output"
    manual = tmp_path / "manual" if linked else output
    victim = None
    with pytest.raises(ValueError, match="symlink|directory changed"):
        with atomic_output(output / "page.html", generated=True) as staged:
            staged.write_text("rendered")
            output.rename(moved)
            manual.mkdir()
            if linked:
                output.symlink_to(manual, target_is_directory=True)
            victim = manual / staged.name
            victim.write_text("keep")
            victim.chmod(0o600)
    assert victim is not None
    assert victim.read_text() == "keep"
    assert victim.stat().st_mode & 0o777 == 0o600
    assert list(moved.iterdir()) == []


def test_write_text_atomic_cleans_temp_on_replace_error(tmp_path, monkeypatch):
    p = tmp_path / "x.txt"

    def boom(self, target):
        if target == p:
            raise OSError("replace")
        return original_replace(self, target)

    original_replace = type(p).replace
    monkeypatch.setattr(type(p), "replace", boom)
    with pytest.raises(OSError, match="replace"):
        write_text_atomic(p, "new")
    assert not p.exists()
    assert list(tmp_path.iterdir()) == []


# --- file_hash ---

def test_file_hash_stable(tmp_path):
    p = tmp_path / "x.txt"
    p.write_bytes(b"hello")
    h1 = file_hash(p)
    h2 = file_hash(p)
    assert h1 == h2
    assert len(h1) == 64


def test_file_hash_changes_on_content_change(tmp_path):
    p = tmp_path / "x.txt"
    p.write_bytes(b"hello")
    h1 = file_hash(p)
    p.write_bytes(b"hellz")
    assert file_hash(p) != h1


def test_file_hash_missing_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        file_hash(tmp_path / "ghost")


def test_file_hash_directory_raises_value_error(tmp_path):
    with pytest.raises(ValueError, match="regular file"):
        file_hash(tmp_path)


# --- load_cache / save_cache ---

def test_load_cache_missing_returns_empty(tmp_path):
    cache = load_cache(tmp_path / "no.json")
    assert cache == {}
    assert isinstance(cache, TrackedCache)


@pytest.mark.parametrize("tracked", [False, True])
def test_load_cache_round_trip(tmp_path, tracked):
    p = tmp_path / "c.json"
    cache = TrackedCache() if tracked else {}
    cache["k"] = [1, 2]
    assert cache_changed(cache)
    save_cache(p, cache)
    assert load_cache(p) == {"k": [1, 2]}
    assert cache_changed(cache) is not tracked


def test_load_cache_invalid_json_warns(tmp_path, caplog):
    p = tmp_path / "c.json"
    p.write_text("not-json")
    with caplog.at_level(logging.WARNING):
        assert load_cache(p) == {}
    assert any("Failed to load cache" in r.message for r in caplog.records)


def test_load_cache_invalid_encoding_warns(tmp_path, caplog):
    p = tmp_path / "c.json"
    p.write_bytes(b"\xff")
    with caplog.at_level(logging.WARNING):
        assert load_cache(p) == {}
    assert any("Failed to load cache" in r.message for r in caplog.records)


def test_cache_utf8_boundaries(tmp_path):
    import random

    rng = random.Random(31109)
    path = tmp_path / 'cache.json'
    for size in (0, 1, 8191, 8192, 8193, 65536):
        data = {'value': 'a' * size + 'é🌿'}
        payload = json.dumps(data, ensure_ascii=False).encode()
        path.write_bytes(payload)
        assert load_cache(path) == data
        start = rng.randrange(len(payload))
        for invalid in (b'\x80', b'\xf4\x90\x80\x80', b'\xff'):
            path.write_bytes(payload[:start] + invalid + payload[start:])
            assert load_cache(path) == {}


def test_load_cache_read_error_warns(tmp_path, caplog, monkeypatch):
    p = tmp_path / "c.json"
    p.write_text("{}")

    def fail_read(_self):
        raise PermissionError("denied")

    monkeypatch.setattr("articulous.runtime.open_regular_file", fail_read)
    with caplog.at_level(logging.WARNING):
        assert load_cache(p) == {}
    assert any("denied" in r.message for r in caplog.records)


def test_load_cache_non_dict_rejected(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("[1, 2, 3]")
    assert load_cache(p) == {}


def test_save_cache_parent_created(tmp_path):
    p = tmp_path / "nonexistent_dir" / "c.json"
    save_cache(p, {"k": [1]})
    assert json.loads(p.read_text()) == {"k": [1]}


def test_save_cache_io_error_logged(tmp_path, caplog, monkeypatch):
    p = tmp_path / "c.json"

    def boom(path, text, encoding="utf-8"):
        raise OSError("disk")

    monkeypatch.setattr("articulous.runtime._write_cache_atomic", boom)
    with caplog.at_level(logging.ERROR):
        save_cache(p, {"k": [1]})
    assert any("Failed to save cache" in r.message for r in caplog.records)


def test_save_cache_non_serialisable_value_logged(tmp_path, caplog):
    # set() isn't JSON-serialisable; save_cache should log and swallow.
    p = tmp_path / "c.json"
    with caplog.at_level(logging.ERROR):
        save_cache(p, {"k": {1, 2, 3}})
    assert any("Failed to save cache" in r.message for r in caplog.records)
    assert not p.exists()


# --- Fingerprint decisions + update_cache ---

def test_should_rebuild_force():
    assert _admitted_rebuild("k", {"k": ["xml", "xsl"]}, ("xml", "xsl"), force=True, output_path=None)


def test_should_rebuild_no_entry():
    assert _admitted_rebuild("k", {}, ("xml", "xsl"), force=False, output_path=None)


def test_should_rebuild_matching_hashes():
    assert not _admitted_rebuild(
        "k", {"k": ["xml", "xsl"]}, ("xml", "xsl"), force=False, output_path=None,
    )


def test_should_rebuild_when_output_missing(tmp_path):
    assert _admitted_rebuild(
        "k",
        {"k": ["xml", "xsl"]},
        ("xml", "xsl"),
        force=False,
        output_path=tmp_path / "missing.html",
    )


def test_should_not_rebuild_when_output_exists(tmp_path):
    output = tmp_path / "out.html"
    output.write_text("cached")
    assert not _admitted_rebuild(
        "k",
        {"k": ["xml", "xsl"]},
        ("xml", "xsl"),
        force=False,
        output_path=output,
    )


def test_should_rebuild_changed_hashes():
    assert _admitted_rebuild(
        "k", {"k": ["xml", "xsl"]}, ("xml", "new"), force=False, output_path=None,
    )


def test_update_cache_writes_list_form():
    cache = {}
    update_cache(cache, "k", ("a", "b"))
    assert cache == {"k": ["a", "b"]}


def test_tracked_cache_dirty_state():
    cache = TrackedCache({"k": ["a"]})
    assert not cache_changed(cache)
    cache["k"] = ["a"]
    assert not cache_changed(cache)
    cache["k"] = ["b"]
    assert cache_changed(cache)
    cache.mark_clean()
    cache.pop("k")
    assert cache_changed(cache)


def test_tracked_cache_mutator_edges():
    cache = TrackedCache()
    assert not cache_changed(cache)
    cache.clear()
    assert not cache_changed(cache)
    assert cache.pop("missing", None) is None
    assert not cache_changed(cache)
    cache.update({"a": 1})
    assert cache_changed(cache)
    cache.mark_clean()
    cache.clear()
    assert cache_changed(cache)


def test_lock_file_excludes_second_holder(tmp_path):
    path = tmp_path / "build.lock"

    def acquire_second_lock():
        with lock_file(path):
            pytest.fail("second lock holder unexpectedly entered")

    with lock_file(path):
        assert path.exists()
        with pytest.raises(FileExistsError):
            acquire_second_lock()
    assert path.exists()


def test_lock_file_recovers_stale_dead_pid(tmp_path, caplog):
    path = tmp_path / "build.lock"
    path.write_text(json.dumps({"pid": 0, "created": time.time()}))
    with caplog.at_level(logging.WARNING):
        with lock_file(path):
            assert json.loads(path.read_text())["pid"] == os.getpid()
    assert any("dead process build lock" in r.message for r in caplog.records)
    assert path.exists()


def test_lock_file_recovers_expired_lock(tmp_path, caplog):
    path = tmp_path / "build.lock"
    path.write_text(json.dumps({"pid": os.getpid(), "created": 0}))
    with caplog.at_level(logging.WARNING):
        with lock_file(path, stale_after=0):
            assert json.loads(path.read_text())["pid"] == os.getpid()
    assert any("expired build lock" in r.message for r in caplog.records)
    assert path.exists()


def test_lock_file_does_not_warn_for_fresh_lock(tmp_path, caplog):
    path = tmp_path / "build.lock"
    with caplog.at_level(logging.WARNING):
        with lock_file(path):
            assert path.exists()
    assert not caplog.records


def test_lock_file_rewrites_released_fresh_lock(tmp_path):
    path = tmp_path / "build.lock"
    path.write_text(json.dumps({"pid": os.getpid(), "created": time.time()}))
    with lock_file(path):
        assert json.loads(path.read_text())["pid"] == os.getpid()
    assert path.exists()


def test_failed_lock_initialization_releases_descriptor(tmp_path, monkeypatch):
    path = tmp_path / "build.lock"

    def fail_write(fd):
        raise OSError("lock write failed")

    with monkeypatch.context() as patch:
        patch.setattr("articulous.filesystem._write_lock", fail_write)
        with pytest.raises(OSError, match="lock write failed"):
            with lock_file(path):
                pytest.fail("lock initialization unexpectedly succeeded")
    with lock_file(path):
        assert json.loads(path.read_text())["pid"] == os.getpid()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_lock_rejects_unsafe_files(tmp_path, kind):
    victim = tmp_path / "outside.txt"
    victim.write_text("keep")
    path = tmp_path / "build.lock"
    makers = {
        "symlink": lambda: path.symlink_to(victim),
        "hardlink": lambda: os.link(victim, path),
        "fifo": lambda: os.mkfifo(path),
    }
    makers[kind]()
    with pytest.raises((OSError, ValueError)):
        with lock_file(path):
            pytest.fail("unsafe lock accepted")
    assert victim.read_text() == "keep"


def test_lock_file_keeps_stable_inode(tmp_path):
    path = tmp_path / "build.lock"
    with lock_file(path):
        inode = path.stat().st_ino
    with lock_file(path):
        assert path.stat().st_ino == inode


@pytest.mark.parametrize("payload", [
    "not-json", "[]", "null", "42", '{"pid": Infinity, "created": Infinity}',
])
def test_lock_file_recovers_malformed_lock(tmp_path, caplog, payload):
    path = tmp_path / "build.lock"
    path.write_text(payload)
    with caplog.at_level(logging.WARNING):
        with lock_file(path):
            assert path.exists()
    assert any("malformed build lock" in r.message for r in caplog.records)


def test_pid_alive_handles_os_errors(monkeypatch):
    def missing(pid, signal):
        raise ProcessLookupError

    monkeypatch.setattr("articulous.filesystem.os.kill", missing)
    assert _pid_alive(123) is False

    def denied(pid, signal):
        raise PermissionError

    monkeypatch.setattr("articulous.filesystem.os.kill", denied)
    assert _pid_alive(123) is True


def test_update_cache_thread_safe():
    cache = {}

    def writer(i):
        update_cache(cache, f"k{i}", (str(i), "s"))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(200)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(cache) == 200


# --- timed ---

def test_timed_samples_clock_only_while_debug_is_enabled(caplog, monkeypatch):
    """AUDIT1121-09: task logging follows the level at invocation."""
    clock = Mock()
    clock.perf_counter.side_effect = (2.0, 2.125)
    monkeypatch.setattr("articulous.runtime.time", clock)
    task = timed("sample", lambda: 42)
    with caplog.at_level(logging.INFO):
        assert task() == 42
        clock.perf_counter.assert_not_called()
    with caplog.at_level(logging.DEBUG):
        assert task() == 42
    assert clock.perf_counter.call_count == 2
    assert caplog.messages == ["task sample took 0.125s"]


def test_timed_logs_duration(caplog):
    with caplog.at_level(logging.DEBUG):
        timed("label", lambda: None)()
    assert any("task label took" in r.message for r in caplog.records)


def test_timed_propagates_exceptions(caplog):
    def boom(): raise ValueError("nope")
    task = timed("bad", boom)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ValueError):
            task()
    assert any("task bad took" in r.message for r in caplog.records)


def test_timed_returns_result():
    assert timed("ok", lambda: 42)() == 42


# --- run_parallel_tasks ---

def test_run_parallel_tasks_returns_results():
    out = run_parallel_tasks([lambda: 1, lambda: 2], max_workers=2)
    assert sorted(out) == [1, 2]


def test_run_parallel_tasks_empty_list():
    assert run_parallel_tasks([], max_workers=2) == []


def test_run_parallel_tasks_bounds_consumption():
    release = threading.Event()
    filled = threading.Event()
    overconsumed = threading.Event()

    def tasks():
        for index in range(20):
            if index == 3:
                filled.set()
            if index == 4:
                overconsumed.set()
            yield release.wait

    with ThreadPoolExecutor(max_workers=1) as caller:
        result = caller.submit(run_parallel_tasks, tasks(), max_workers=2, collect_results=False)
        try:
            assert filled.wait(timeout=2)
            assert not overconsumed.wait(timeout=0.05)
        finally:
            release.set()
        assert result.result(timeout=2) == []
    assert overconsumed.is_set()


def test_run_parallel_tasks_drains_on_producer_failure():
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def running():
        started.set()
        release.wait(timeout=2)
        finished.set()

    def tasks():
        yield running
        assert started.wait(timeout=2)
        release.set()
        raise ValueError("producer failed")

    with pytest.raises(ValueError, match="producer failed"):
        run_parallel_tasks(tasks(), max_workers=1)
    assert finished.is_set()


def test_collect_one_ignores_cancelled_future():
    future = Future()
    future.cancel()
    errors = []
    results = []
    _collect_one(future, results, errors, [future])
    assert errors == results == []


def test_producer_failure_includes_running_worker_errors(caplog, cancellation_count):
    started = threading.Event()
    release = threading.Event()
    def worker():
        started.set()
        release.wait(timeout=2)
        raise RuntimeError("worker failure")
    def tasks():
        yield worker
        assert started.wait(timeout=2)
        release.set()
        raise ValueError("producer failure")
    with pytest.raises(ExceptionGroup) as result:
        run_parallel_tasks(tasks(), max_workers=1, collect_results=False)
    assert [type(error) for error in result.value.exceptions] == [ValueError, RuntimeError]
    assert "worker failure" in caplog.text
    assert cancellation_count.call_count == 1


def test_producer_interrupt_preserves_control_exception():
    def tasks():
        yield lambda: None
        raise KeyboardInterrupt("stop")
    with pytest.raises(KeyboardInterrupt, match="stop"):
        run_parallel_tasks(tasks(), max_workers=1)


def test_run_parallel_tasks_auto_workers():
    out = run_parallel_tasks([lambda: 1, lambda: 2], max_workers="auto")
    assert sorted(out) == [1, 2]


def test_run_parallel_tasks_single_failure_reraises(caplog):
    def good(): return 1
    def bad(): raise ValueError("one")
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ValueError, match="one"):
            run_parallel_tasks([good, bad], max_workers=2)


def test_run_parallel_tasks_multi_failure_raises_group(caplog, cancellation_count):
    """Two failures hitting the pool simultaneously raise as a group."""
    started = threading.Event()
    proceed = threading.Event()

    def bad1():
        started.set()
        # Block until bad2 has also started so both are in flight before
        # either raises. That way no future is cancelled — both errors
        # arrive through the natural ``fut.result()`` path.
        proceed.wait(timeout=2)
        raise ValueError("one")

    def bad2():
        started.wait(timeout=2)
        proceed.set()
        raise RuntimeError("two")

    with caplog.at_level(logging.ERROR):
        with pytest.raises(ExceptionGroup) as info:
            run_parallel_tasks([bad1, bad2], max_workers=2)
    types = sorted(type(e).__name__ for e in info.value.exceptions)
    assert types == ["RuntimeError", "ValueError"]
    assert cancellation_count.call_count == 1


def test_run_parallel_tasks_cancels_pending(caplog):
    """First failure with max_workers=1 cancels the remaining tasks."""
    import time
    def bad(): raise ValueError("first")
    def slow():
        time.sleep(2)
        return 1
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ValueError, match="first"):
            run_parallel_tasks([bad, slow, slow], max_workers=1)


def _delete_item(cache):
    del cache["k"]


def _union_in_place(cache):
    cache |= {"new": 1}


@pytest.mark.parametrize(("mutate", "expected"), [
    (_delete_item, {}),
    (_union_in_place, {"k": None, "new": 1}),
    (operator.methodcaller("popitem"), {}),
    (operator.methodcaller("setdefault", "new"), {"k": None, "new": None}),
    (operator.methodcaller("__setitem__", "new", None), {"k": None, "new": None}),
])
def test_review30_172_every_cache_mutation_is_tracked(mutate, expected):
    cache = TrackedCache({"k": None})
    mutate(cache)
    assert cache == expected
    assert isinstance(cache, TrackedCache)
    assert cache_changed(cache)


def test_review30_172_no_op_mutations_stay_clean():
    cache = TrackedCache({"k": None})
    cache["k"] = None
    cache |= {"k": None}
    assert cache.setdefault("k", 1) is None
    with pytest.raises(KeyError):
        del cache["missing"]
    assert not cache_changed(cache)
    empty = TrackedCache()
    with pytest.raises(KeyError):
        empty.popitem()
    assert not cache_changed(empty)


@pytest.fixture
def cancellation_count(monkeypatch):
    from articulous import runtime

    calls = Mock(wraps=runtime._cancel_pending)
    monkeypatch.setattr(runtime, '_cancel_pending', calls)
    return calls
