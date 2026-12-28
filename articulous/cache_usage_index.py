"""Rebuildable cache-usage observations keyed by file generation."""
from hashlib import sha256
import json
import os

from .cache_activity import activity_path
from .filesystem import atomic_output, file_generation, open_regular_file, validate_output_path

_MAX_ENTRIES = 65_536
_MAX_FILE_BYTES = 16 * 1024 * 1024


def _timestamp_is_valid(timestamp):
    return timestamp is None or type(timestamp) is int and timestamp >= 0


def _stamp_matches(stored, base):
    if len(stored) == 6:
        return True
    if base is None or not isinstance(stored[5], str):
        return False
    try:
        metadata = activity_path(base, stored[5]).lstat()
    except (OSError, ValueError):
        return False
    return metadata.st_nlink == 1 and stored[6] == file_generation(metadata)


def reusable_usage(entry, stored, base=None):
    if not isinstance(stored, list) or len(stored) not in (6, 8) or not _timestamp_is_valid(stored[-1]):
        return None
    try:
        metadata = entry.stat(follow_symlinks=False)
    except OSError:
        return None
    if metadata.st_nlink == 1 and stored[:5] == file_generation(metadata) and _stamp_matches(stored, base):
        return stored
    return None


def _load_index(path):
    validate_output_path(path)
    with open_regular_file(path) as source:
        metadata = os.fstat(source.fileno())
        if metadata.st_nlink != 1 or metadata.st_size > _MAX_FILE_BYTES:
            return {}
        data = source.read(metadata.st_size + 1)
    return _decode_index(data) if len(data) == metadata.st_size else {}


def _decode_index(data):
    digest, _, payload = data.partition(b'\n')
    if digest != sha256(payload).hexdigest().encode():
        return {}
    return json.loads(payload)


def read_usage_index(path):
    try:
        data = _load_index(path)
        return data if isinstance(data, dict) and len(data) <= _MAX_ENTRIES else {}
    except (OSError, RecursionError, ValueError):
        return {}


def _write_index(path, entries):
    payload = json.dumps(entries, separators=(',', ':')).encode()
    header = sha256(payload).hexdigest().encode() + b'\n'
    if len(header) + len(payload) > _MAX_FILE_BYTES:
        return
    with atomic_output(path, generated=True) as target:
        with target.open('wb') as stream:
            stream.write(header)
            stream.write(payload)


def _bounded_observations(candidates):
    observed = {}
    remaining = _MAX_FILE_BYTES - 67  # SHA-256 hex line, newline and two braces
    for key, hint in candidates:
        if hint is None or len(observed) >= _MAX_ENTRIES or remaining <= 0:
            continue
        size = len(json.dumps({key: hint}, separators=(',', ':'))) - 2 + bool(observed)
        if size <= remaining:
            observed[key] = hint
            remaining -= size
    return observed


def save_usage_index(path, previous, candidates):
    observed = _bounded_observations(candidates)
    if observed != previous:
        try:
            _write_index(path, observed)
        except (OSError, RecursionError, ValueError):
            pass
