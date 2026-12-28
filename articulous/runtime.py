"""
Build runtime primitives: fingerprint cache, hashing, parallel execution
and per-task timing.

Everything here is independent of the build pipeline — it operates on
paths, dicts, and callables, with no knowledge of articles, models, or
transform engines. This is the layer the pipeline composes on top of.
"""
from __future__ import annotations

from functools import partial
import hashlib
import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Union

from .backends.cpu_capacity import available_cpus
from .json_objects import unique_object
from .filesystem import (
    atomic_output, open_regular_file, validate_regular_file,
)

WorkerCount = Union[int, str]  # int or the sentinel "auto"


# ================================================================
# Content-addressed cache
# ================================================================

_cache_lock = threading.Lock()


_MISSING = object()


class TrackedCache(dict):
    def __init__(self, entries=()):
        super().__init__(entries)
        self.write_lock = threading.Lock()
        self.dirty = False

    def mark_clean(self) -> None:
        self.dirty = False

    def __setitem__(self, key, value) -> None:
        if self.get(key, _MISSING) != value:
            self.dirty = True
        super().__setitem__(key, value)

    def __delitem__(self, key) -> None:
        super().__delitem__(key)
        self.dirty = True

    def __ior__(self, other):
        self.update(other)
        return self

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]

    def popitem(self):
        item = super().popitem()
        self.dirty = True
        return item

    def pop(self, key, default=_MISSING):
        value = super().pop(key, _MISSING)
        if value is not _MISSING:
            self.dirty = True
            return value
        if default is _MISSING:
            raise KeyError(key)
        return default

    def clear(self) -> None:
        if self:
            self.dirty = True
        super().clear()

    def update(self, *args, **kwargs) -> None:
        for key, value in dict(*args, **kwargs).items():
            self[key] = value


def cache_changed(cache: dict) -> bool:
    return bool(getattr(cache, "dirty", True))


def file_hash(path: Path) -> str:
    """
    SHA-256 hex digest of ``path``. Raises :class:`FileNotFoundError`
    if the path does not exist, or :class:`ValueError` if the path
    points at a directory (programmer error — file_hash is only
    meaningful for regular files).
    """
    with open_regular_file(path) as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load_cache(cache_path: Path) -> dict:
    """Load regular cache files; reject special files, recover missing/invalid data."""
    if not cache_path.exists():
        logging.debug("Cache file not found — starting with empty cache")
        return TrackedCache()
    try:
        with open_regular_file(cache_path.resolve()) as source:
            try:
                data = json.loads(source.read().decode("utf-8"), object_pairs_hook=unique_object)
            except (ValueError, RecursionError) as error:
                logging.warning("Failed to load cache: %s", error)
                return TrackedCache()
        if isinstance(data, dict):
            logging.debug("Cache loaded successfully")
            return TrackedCache(data)
    except OSError as e:
        logging.warning(f"Failed to load cache: {e}")
    logging.debug("Cache invalid — starting fresh")
    return TrackedCache()


class _CacheEncodingError(Exception):
    pass


def _write_cache_atomic(cache_path, cache):
    with atomic_output(cache_path) as staged, staged.open("w", encoding="utf-8") as output:
        try:
            json.dump(cache, output, indent=2)
        except (TypeError, ValueError, RecursionError) as error:
            raise _CacheEncodingError from error


def save_cache(cache_path: Path, cache: dict) -> bool:
    """Log encoding and I/O failures. Propagate output path policy errors."""
    try:
        _write_cache_atomic(cache_path, cache)
    except (OSError, _CacheEncodingError):
        logging.exception("Failed to save cache")
        return False
    if isinstance(cache, TrackedCache):
        cache.mark_clean()
    logging.debug("Cache saved successfully")
    return True


def _admitted_rebuild(key, cache, new_hashes, force, output_path):
    if output_path is not None and validate_regular_file(output_path) is None:
        return True
    old = cache.get(key)
    return force or not old or old != list(new_hashes)


def update_cache(cache: dict, key: str, new_hashes: tuple) -> None:
    """Thread-safe cache write. Workers commit their own entries on success."""
    with cache.write_lock if isinstance(cache, TrackedCache) else _cache_lock:
        cache[key] = list(new_hashes)


# ================================================================
# Parallel executor + per-task timing
# ================================================================

def run_timed(label: str, fn: Callable):
    if not logging.getLogger().isEnabledFor(logging.DEBUG):
        return fn()
    started = time.perf_counter()
    try:
        return fn()
    finally:
        logging.debug("task %s took %.3fs", label, time.perf_counter() - started)


def timed(label: str, fn: Callable) -> Callable:
    return partial(run_timed, label, fn)


def _cancel_pending(futures) -> None:
    for other in futures:
        if not other.done():
            other.cancel()


def _collect_one(fut, results: list | None, errors: list, futures=None) -> None:
    if fut.cancelled():
        return
    try:
        result = fut.result()
        if results is not None:
            results.append(result)
    except Exception as e:
        logging.exception("Task failed")
        errors.append(e)
        if len(errors) == 1 and futures is not None:
            _cancel_pending(futures)


def _raise_if_errors(errors: list) -> None:
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("parallel task failures", errors)


@dataclass(frozen=True)
class WeightedTask:
    charge: int
    run: Callable

    def __post_init__(self):
        if type(self.charge) is not int or self.charge < 0:
            raise ValueError("Task input charge must be a nonnegative integer")

    def __call__(self):
        return self.run()


_EXHAUSTED = object()


class _TaskAdmission:
    def __init__(self, tasks, limit, budget):
        if budget is not None and (type(budget) is not int or budget < 1):
            raise ValueError("In-flight input budget must be a positive integer")
        self.tasks = tasks
        self.limit = limit
        self.budget = budget
        self.pending = {}
        self.completed = SimpleQueue()
        self.cost = 0
        self.deferred = _EXHAUSTED

    def close(self):
        self.deferred = _EXHAUSTED
        close = getattr(self.tasks, "close", None)
        if close is not None:
            close()

    def _next(self):
        task = self.deferred
        if task is _EXHAUSTED:
            return next(self.tasks, _EXHAUSTED)
        self.deferred = _EXHAUSTED
        return task

    def _fits(self, charge):
        return not self.pending or self.budget is None or self.cost + charge <= self.budget

    def fill(self, pool):
        for _ in range(min(self.limit - len(self.pending), sys.maxsize)):
            task = self._next()
            if task is _EXHAUSTED:
                return
            charge = task.charge if isinstance(task, WeightedTask) else 0
            if not self._fits(charge):
                self.deferred = task
                return
            future = pool.submit(task)
            self.pending[future] = charge
            future.add_done_callback(self.completed.put)
            self.cost += charge

    def settle(self, done):
        for future in done:
            self.cost -= self.pending.pop(future)


def _drain_tasks(pool, admission, results, errors) -> None:
    admission.tasks = iter(admission.tasks)
    admission.fill(pool)
    while admission.pending:
        done = [admission.completed.get()]
        while not admission.completed.empty():
            done.append(admission.completed.get())
        admission.settle(done)
        for future in done:
            _collect_one(future, results, errors, admission.pending)
        if not errors:
            admission.fill(pool)


def _worker_count(value: WorkerCount) -> int:
    if value == "auto":
        return min(2, available_cpus())
    if type(value) is not int or value < 1:
        raise ValueError("max_workers must be a positive integer or auto")
    return value


def run_parallel_tasks(
    tasks, max_workers: WorkerCount = "auto", *, collect_results: bool = True,
    max_inflight_bytes: int | None = None,
) -> list:
    """
    Consume callables with at most twice the worker count in flight.

    Set ``collect_results=False`` for tasks whose return values are unused.
    A positive byte budget limits admitted weighted tasks. A task larger than
    the budget is admitted by itself.

    ``max_workers`` accepts either a positive ``int`` or the sentinel
    string ``"auto"`` (up to two workers within the effective CPU limit).

    Ordinary task or producer failures cancel pending work and drain
    submitted tasks. Task failures are logged; one error is re-raised
    directly and multiple errors form an :class:`ExceptionGroup`.
    """
    workers = _worker_count(max_workers)

    results: list = []
    errors: list = []
    admission = _TaskAdmission(tasks, 2 * workers, max_inflight_bytes)
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        _drain_tasks(
            pool, admission, results if collect_results else None, errors,
        )
    except BaseException as error:
        _cancel_pending(admission.pending)
        for future in admission.pending:
            _collect_one(future, results if collect_results else None, errors)
        if isinstance(error, Exception):
            errors.insert(0, error)
            _raise_if_errors(errors)
        raise
    finally:
        pool.shutdown(wait=True)
        admission.close()

    _raise_if_errors(errors)
    return results
