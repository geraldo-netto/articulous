"""Bounded sitemap serialization and disk-backed shard inputs."""
import hashlib
import json
import struct
from contextlib import closing
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import NamedTuple
from xml.sax.saxutils import escape

from .filesystem import TempWorkspace
from .json_lines import encode_line


class SitemapLimits(NamedTuple):
    max_urls: int = 50_000
    max_bytes: int = 52_428_800


LIMITS = SitemapLimits()


def sitemap_entry(value) -> tuple[str, str]:
    if isinstance(value, dict):
        return value["url"], value["modified"]
    return value, ""


def native_entry(value) -> str:
    url, modified = sitemap_entry(value)
    lastmod = f"<lastmod>{escape(modified)}</lastmod>" if modified else ""
    return f"<url><loc>{escape(url)}</loc>{lastmod}</url>"


def _envelope(tag: str) -> tuple[str, str]:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<{tag} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        f"</{tag}>",
    )


def _validate_limits(max_urls, max_bytes):
    if any(type(limit) is not int or limit <= 0 for limit in (max_urls, max_bytes)):
        raise ValueError("Sitemap limits must be positive integers")


def _document_parts(values, tag, render, max_urls, max_bytes):
    _validate_limits(max_urls, max_bytes)
    label = "Sitemap index" if tag == "sitemapindex" else "Sitemap"
    header, footer = _envelope(tag)
    size = len((header + footer).encode("utf-8"))
    if size > max_bytes:
        raise ValueError(f"{label} envelope exceeds the {max_bytes:,} byte limit")
    yield header
    for count, value in enumerate(values, start=1):
        entry = render(value)
        size += len(entry.encode("utf-8"))
        if count > max_urls:
            raise ValueError(f"{label} exceeds the {max_urls:,} URL limit")
        if size > max_bytes:
            raise ValueError(f"{label} exceeds the {max_bytes:,} byte limit")
        yield entry
    yield footer


def write_document(output, values, tag, render, max_urls, max_bytes) -> None:
    parts = _document_parts(values, tag, render, max_urls, max_bytes)
    header = next(parts)
    with output.open("w", encoding="utf-8") as out:
        out.write(header)
        out.writelines(parts)


def write_index(output, urls) -> None:
    write_document(output, urls, "sitemapindex", _index_entry, *LIMITS)


def validate_index(urls) -> None:
    for _ in _document_parts(urls, "sitemapindex", _index_entry, *LIMITS):
        pass


def _index_entry(url: str) -> str:
    return f"<sitemap><loc>{escape(url)}</loc></sitemap>"


_FRAME = struct.Struct('>I')


@dataclass(frozen=True)
class SitemapSlice:
    path: Path
    offset: int
    size: int
    fingerprint: str
    integrity: str

    def values(self):
        digest = hashlib.sha256()
        with self.path.open("rb") as source:
            source.seek(self.offset)
            remaining = self.size
            while remaining:
                header, entry = _read_frame(source, remaining)
                remaining -= len(header) + len(entry)
                digest.update(header)
                digest.update(entry)
                yield entry
        if digest.hexdigest() != self.integrity:
            raise ValueError("Sitemap spool changed")

    def write(self, output) -> None:
        header, footer = _envelope("urlset")
        with output.open("wb") as out, closing(self.values()) as entries:
            out.write(header.encode("utf-8"))
            for entry in entries:
                out.write(entry)
            out.write(footer.encode("utf-8"))


def _read_frame(source, remaining):
    header = source.read(min(_FRAME.size, remaining))
    if len(header) != _FRAME.size:
        raise ValueError("Sitemap spool truncated")
    size, = _FRAME.unpack(header)
    if size == 0 or size > remaining - _FRAME.size:
        raise ValueError("Sitemap spool changed")
    entry = source.read(size)
    if len(entry) != size:
        raise ValueError("Sitemap spool truncated")
    return header, entry


@dataclass(frozen=True)
class PreparedSitemapEntry:
    value: str | dict
    encoded: bytes

    @classmethod
    def from_line(cls, line: bytes):
        return cls(json.loads(line), line)


def _prepared_entry(value) -> PreparedSitemapEntry:
    if isinstance(value, PreparedSitemapEntry):
        return value
    return PreparedSitemapEntry(value, encode_line(value))


class _ShardBuilder:
    def __init__(self, out, envelope_size):
        self.out = out
        self.envelope_size = envelope_size
        self._reset()

    def _reset(self):
        self.start = self.out.tell()
        self.size = self.envelope_size
        self.count = 0
        self.fingerprint = hashlib.sha256()
        self.integrity = hashlib.sha256()

    def append(self, encoded, entry):
        header = _FRAME.pack(len(entry))
        self.out.write(header)
        self.out.write(entry)
        self.integrity.update(header)
        self.integrity.update(entry)
        self.fingerprint.update(encoded)
        self.size += len(entry)
        self.count += 1

    def finish(self):
        shard = SitemapSlice(Path(self.out.name), self.start, self.out.tell() - self.start,
                             self.fingerprint.hexdigest(), self.integrity.hexdigest())
        self._reset()
        return shard


def _reject_sitemap(values, problem):
    for _ in values:
        pass
    raise ValueError(problem)


def _encoded_entries(values, envelope_size, max_bytes):
    for value in values:
        prepared = _prepared_entry(value)
        entry = native_entry(prepared.value).encode("utf-8")
        if envelope_size + len(entry) > max_bytes:
            _reject_sitemap(values, f"Sitemap entry exceeds the {max_bytes:,} byte limit")
        yield prepared.encoded, entry


def _shards(out, entries, envelope_size, max_urls, max_bytes):
    shard = _ShardBuilder(out, envelope_size)
    for encoded, entry in entries:
        if shard.count >= max_urls or shard.size + len(entry) > max_bytes:
            yield shard.finish()
        shard.append(encoded, entry)
    yield shard.finish()


def _indexed_shards(shards, index_url):
    first = next(shards)
    second = next(shards, None)
    if second is None:
        return [first]
    retained = []

    def urls():
        for number, shard in enumerate(chain((first, second), shards), start=1):
            retained.append(shard)
            yield index_url(number, shard)

    validate_index(urls())
    return retained


def partition_sitemap(workspace: TempWorkspace, values, max_urls: int, max_bytes: int, *,
                      index_url=None) -> list[SitemapSlice]:
    _validate_limits(max_urls, max_bytes)
    values = iter(values)
    envelope_size = len("".join(_envelope("urlset")).encode("utf-8"))
    if envelope_size > max_bytes:
        _reject_sitemap(values, f"Sitemap envelope exceeds the {max_bytes:,} byte limit")
    entries = _encoded_entries(values, envelope_size, max_bytes)
    with workspace.named_file("w+b") as out:
        shards = _shards(out, entries, envelope_size, max_urls, max_bytes)
        if index_url is None:
            return list(shards)
        try:
            return _indexed_shards(shards, index_url)
        except ValueError:
            # Later source-scope and entry errors take precedence over index overflow.
            for _ in entries:
                pass
            raise
