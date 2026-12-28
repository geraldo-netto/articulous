"""Write JSON object members incrementally into a private publication file."""
from collections.abc import Generator
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from .publication_contracts import StagedStateFile

_BATCH_BYTES = 64 * 1024


@dataclass(frozen=True)
class ObjectMembers:
    entries: Generator


def _object_chunks(entries, level, encoder):
    pad = '  ' * level
    separator = '{'
    for key, value in entries:
        if not isinstance(key, str):
            raise TypeError('Publication JSON object keys must be strings')
        yield separator + '\n' + pad + '  ' + json.dumps(key) + ': '
        yield from _chunks(value, level + 1, encoder)
        separator = ','
    yield '{}' if separator == '{' else '\n' + pad + '}'


def _chunks(value, level, encoder):
    if isinstance(value, ObjectMembers):
        with closing(value.entries) as entries:
            yield from _object_chunks(entries, level, encoder)
    elif isinstance(value, dict):
        entries = sorted(value.items()) if encoder.sort_keys else value.items()
        yield from _object_chunks(entries, level, encoder)
    elif isinstance(value, (list, tuple)):
        padding = '\n' + '  ' * level
        for chunk in encoder.iterencode(value):
            yield chunk.replace('\n', padding)
    else:
        yield json.dumps(value)


def _batches(chunks):
    parts = []
    size = 0
    for chunk in chunks:
        if len(chunk) >= _BATCH_BYTES:
            if parts:
                yield ''.join(parts).encode('ascii')
                parts.clear()
                size = 0
            yield chunk.encode('ascii')
            continue
        parts.append(chunk)
        size += len(chunk)
        if size >= _BATCH_BYTES:
            yield ''.join(parts).encode('ascii')
            parts.clear()
            size = 0
    if parts:
        yield ''.join(parts).encode('ascii')


def stage_json(path: Path, data, *, sorted_keys=False):
    digest = sha256()
    encoder = json.JSONEncoder(indent=2, sort_keys=sorted_keys, ensure_ascii=True)
    with path.open('xb') as output, closing(_chunks(data, 0, encoder)) as chunks:
        for encoded in _batches(chunks):
            output.write(encoded)
            digest.update(encoded)
    return StagedStateFile(path, digest.hexdigest())
