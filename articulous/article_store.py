"""Own source snapshots, per-language spools and bounded external article sorting."""
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
import hashlib
import heapq
from operator import attrgetter, call
from pathlib import Path
import pickle
from typing import Any

from .articles import ArticleSnapshot
from .filesystem import TempWorkspace, release_all


_SORT_CHUNK_SIZE = 1024
_SORT_MERGE_FAN_IN = 8
_ARTICLE_WRITER_LIMIT = 4
_PENDING_BYTES = 256 * 1024


class SortedArticleBatch:
    def __init__(self, workspace: TempWorkspace, chunks: list[tuple[Path, int]], count: int):
        self._workspace = workspace
        self._chunks = chunks
        self._count = count

    def __iter__(self):
        yield from merge_sorted_chunks(self._chunks)

    def __len__(self) -> int:
        return self._count

    def discard_chunks(self) -> None:
        for path, _ in self._chunks:
            self._workspace.discard(path)


def _write_sorted_article_chunk(workspace: TempWorkspace, articles: list) -> tuple[Path, int]:
    articles.sort(key=attrgetter("datetime"), reverse=True)
    with workspace.named_file("w+b") as f:
        for art in articles:
            pickle.dump(art, f)
        return Path(f.name), len(articles)


def merge_sorted_chunks(chunks, *, key: Callable = attrgetter("datetime"), reverse=True):
    with ExitStack() as cleanup:
        streams = []
        for path, count in chunks:
            stream = _read_pickled_articles(path, count)
            cleanup.callback(stream.close)
            streams.append(stream)
        yield from heapq.merge(*streams, key=key, reverse=reverse)


def _merge_chunk_group(workspace: TempWorkspace, chunks, order) -> tuple[Path, int]:
    with workspace.named_file("w+b") as output, closing(merge_sorted_chunks(chunks, **order)) as articles:
        for article in articles:
            pickle.dump(article, output)
        return Path(output.name), sum(count for _, count in chunks)


def consolidate_sorted_chunks(workspace: TempWorkspace, chunks, *, keep_inputs=False, **order):
    while len(chunks) > _SORT_MERGE_FAN_IN:
        merged = []
        for start in range(0, len(chunks), _SORT_MERGE_FAN_IN):
            group = chunks[start:start + _SORT_MERGE_FAN_IN]
            if len(group) == 1 and not keep_inputs:
                merged.append(group[0])
                continue
            merged.append(_merge_chunk_group(workspace, group, order))
            if not keep_inputs:
                for path, _ in group:
                    workspace.discard(path)
        keep_inputs = False
        chunks = merged
    return chunks


@dataclass(frozen=True)
class _OrderedSpools:
    chunks: list[tuple[Path, int]]
    key: Callable

    def __iter__(self):
        yield from merge_sorted_chunks(self.chunks, key=self.key, reverse=False)


@dataclass(frozen=True)
class _ArticleSpool:
    path: Path
    count: int

    def __iter__(self):
        with closing(_read_pickled_articles(self.path, self.count)) as articles:
            yield from articles

    def __len__(self):
        return self.count


class ArticleStore:
    def __init__(self, workspace: TempWorkspace, cache=None):
        self._cache = cache
        self._workspace = workspace
        self._paths: dict[str, Path] = {}
        self._files: OrderedDict[str, Any] = OrderedDict()
        self._pending: dict[str, bytearray] = {}
        self._buffered = 0
        self._sources: Any = None
        self.counts: dict[str, int] = {}

    def _snapshot_article(self, art):
        if not isinstance(art.source_xml, bytes):
            return art
        content = art.source_xml
        fingerprint = hashlib.sha256(content).hexdigest()
        key = f"article:{art.lang}:{art.slug}"
        record = self._cache.get(key) if self._cache is not None else None
        if isinstance(record, list) and record[:1] == [fingerprint]:
            snapshot = ArticleSnapshot(art.source_path, 0, len(content), fingerprint, whole_file=True)
            return replace(art, source_xml=snapshot)
        if self._sources is None:
            self._sources = self._workspace.named_file("w+b")
        snapshot = ArticleSnapshot(
            Path(self._sources.name), self._sources.tell(), len(content),
            fingerprint,
        )
        self._sources.write(content)
        return replace(art, source_xml=snapshot)

    def _writer(self, lang):
        active = self._files.get(lang)
        if active is not None:
            self._files.move_to_end(lang)
            return active
        if len(self._files) >= _ARTICLE_WRITER_LIMIT:
            key, oldest = next(iter(self._files.items()))
            oldest.close()
            del self._files[key]
        if lang in self._paths:
            active = self._paths[lang].open("ab")
        else:
            active = self._workspace.named_file("w+b")
            self._paths[lang] = Path(active.name)
        self._files[lang] = active
        return active

    def _flush_pending(self):
        for lang in tuple(self._pending):
            data = self._pending[lang]
            self._writer(lang).write(data)
            self._buffered -= len(data)
            del self._pending[lang]

    def _append_buffered(self, lang, article):
        data = pickle.dumps(article)
        if self._buffered + len(data) > _PENDING_BYTES:
            self._flush_pending()
        if len(data) > _PENDING_BYTES:
            self._writer(lang).write(data)
            return
        self._pending.setdefault(lang, bytearray()).extend(data)
        self._buffered += len(data)

    def append(self, lang: str, art) -> None:
        article = self._snapshot_article(art)
        if lang not in self._pending and (len(self._files) < _ARTICLE_WRITER_LIMIT or lang in self._files):
            pickle.dump(article, self._writer(lang))
        else:
            self._append_buffered(lang, article)
        self.counts[lang] = self.counts.get(lang, 0) + 1

    def raw_spool(self, lang: str) -> _ArticleSpool | None:
        if self._pending:
            self._flush_pending()
        path = self._paths.get(lang)
        if path is None:
            return None
        if self._sources is not None:
            self._sources.flush()
        writer = self._files.get(lang)
        if writer is not None:
            writer.flush()
        return _ArticleSpool(path, self.counts[lang])

    def iter_lang(self, lang: str):
        spool = self.raw_spool(lang)
        if spool is not None:
            yield from spool

    def ordered_spools(self, languages, key, *, sorted_batch=None):
        chunks = []
        for language in languages:
            if sorted_batch is not None:
                chunks.extend(sorted_batch(language)._chunks)
            elif spool := self.raw_spool(language):
                chunks.append((spool.path, spool.count))
        runs = consolidate_sorted_chunks(self._workspace, chunks, keep_inputs=True, key=key, reverse=False)
        return _OrderedSpools(runs, key)

    def sorted(self, lang: str) -> SortedArticleBatch:
        chunks: list[tuple[Path, int]] = []
        chunk = []
        with closing(self.iter_lang(lang)) as articles:
            for art in articles:
                chunk.append(art)
                if len(chunk) == _SORT_CHUNK_SIZE:
                    chunks.append(_write_sorted_article_chunk(self._workspace, chunk))
                    chunk = []
        if chunk:
            chunks.append(_write_sorted_article_chunk(self._workspace, chunk))
        return SortedArticleBatch(
            self._workspace, consolidate_sorted_chunks(self._workspace, chunks), self.counts.get(lang, 0),
        )

    def close(self) -> None:
        try:
            self._flush_pending()
        finally:
            self._close_files()

    def _close_files(self):
        callbacks = [spool.close for spool in self._files.values()]
        if self._sources is not None:
            callbacks.append(self._sources.close)
        release_all(call, callbacks)


def _read_pickled_articles(path: Path, count: int):
    with path.open("rb") as f:
        for _ in range(count):
            yield pickle.load(f)
