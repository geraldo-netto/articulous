"""Translate private article spools into lifetime-scoped public snapshots."""
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from os import fsencode

from .articles import ArticleStats
from .extensions import CapturedArticle
from .article_store import ArticleStore, consolidate_sorted_chunks, merge_sorted_chunks
from .pipeline import _article_input, _article_stream_factory


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _capture_order(article):
    return _EPOCH - article.datetime, fsencode(article.source_path)


def _discovery_order(article):
    return fsencode(article.source_path)


class Snapshot:
    def __init__(self, context, workspace):
        self._languages = tuple(context.languages)
        self._captured_at = datetime.now(timezone.utc)
        self._invalid_articles = 0
        self._store = ArticleStore(workspace)
        self._batches = {}
        self._ordered_runs = {}
        self._active = set()
        self._closed = False
        self._capture(context)

    @property
    def languages(self):
        return self._languages

    @property
    def captured_at(self):
        return self._captured_at

    @property
    def invalid_articles(self):
        return self._invalid_articles

    def _capture(self, context):
        stats = ArticleStats()
        try:
            for article in _article_stream_factory(context, stats, self.captured_at)():
                self._store.append(article.lang, article)
            self._invalid_articles = stats.skipped
        except BaseException:
            self.close()
            raise

    def _require_open(self):
        if self._closed:
            raise ValueError('Captured site is closed')

    def sorted_batch(self, language):
        self._require_open()
        if language not in self._batches:
            self._batches[language] = self._store.sorted(language)
        return self._batches[language]

    def _read_ordered(self, key, runs):
        if key not in self._ordered_runs:
            self._ordered_runs[key] = consolidate_sorted_chunks(
                self._store._workspace, list(runs), keep_inputs=True, key=key, reverse=False,
            )
        yield from merge_sorted_chunks(self._ordered_runs[key], key=key, reverse=False)

    def _read_original(self, language):
        if language is not None:
            if language not in self.languages:
                raise ValueError('Captured language is disabled')
            with closing(iter(self.sorted_batch(language))) as articles:
                yield from articles
            return
        runs = (run for lang in self.languages for run in self.sorted_batch(lang)._chunks)
        yield from self._read_ordered(_capture_order, runs)

    def _read_discovery(self):
        runs = self._discovery_runs()
        yield from self._read_ordered(_discovery_order, runs)

    def _discovery_runs(self):
        for lang in self.languages:
            spool = self._store.raw_spool(lang)
            if spool:
                yield spool.path, spool.count

    def discovery_articles(self):
        return self._tracked_articles(self._read_discovery())

    def original_articles(self, language=None):
        return self._tracked_articles(self._read_original(language))

    def _tracked_articles(self, source):
        self._require_open()
        self._active.add(source)
        try:
            while True:
                self._require_open()
                try:
                    article = next(source)
                except StopIteration:
                    return
                yield article
        finally:
            self._active.discard(source)
            source.close()

    def articles(self, language=None):
        for article in self.original_articles(language):
            yield CapturedArticle(
                article.title, article.slug, article.lang, article.date, article.datetime,
                article.description, article.tags, article.url, article.policy, _article_input(article),
                article.modified, article.author, article.image, article.indexing, article.translation,
                article.display_date,
            )

    def close(self):
        self._closed = True
        with ExitStack() as cleanup:
            cleanup.callback(self._store.close)
            cleanup.callback(self._batches.clear)
            cleanup.callback(self._ordered_runs.clear)
            cleanup.callback(self._active.clear)
            for source in tuple(self._active):
                cleanup.callback(source.close)
