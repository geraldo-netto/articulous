"""Translate private article spools into lifetime-scoped public snapshots."""
from contextlib import closing
from datetime import datetime, timezone
from operator import call
from os import fsencode

from .articles import ArticleSnapshot, ArticleStats, owned_iterator
from .extensions import CapturedArticle
from .article_store import ArticleStore
from .filesystem import regular_file_opener, release_all
from .build_inputs import article_input, article_stream_factory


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
        self._reader = None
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
            stream = article_stream_factory(context, stats, self.captured_at)
            with owned_iterator(stream()) as articles:
                for article in articles:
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

    def _read_ordered(self, key, *, sorted_batch=None):
        if key not in self._ordered_runs:
            self._ordered_runs[key] = self._store.ordered_spools(self.languages, key, sorted_batch=sorted_batch)
        yield from self._ordered_runs[key]

    def _read_original(self, language):
        if language is not None:
            if language not in self.languages:
                raise ValueError('Captured language is disabled')
            with closing(iter(self.sorted_batch(language))) as articles:
                yield from articles
            return
        yield from self._read_ordered(_capture_order, sorted_batch=self.sorted_batch)

    def discovery_articles(self):
        return self._tracked_articles(self._read_ordered(_discovery_order))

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

    def _content(self, article):
        source = article.source_xml
        if not isinstance(source, ArticleSnapshot) or source.whole_file:
            return article_input(article)
        if self._reader is None:
            self._reader = open(source.path, 'rb', opener=regular_file_opener)
        if self._reader.name != str(source.path):
            return source.read_bytes()
        return source.read_slice(self._reader)

    def articles(self, language=None):
        with closing(self.original_articles(language)) as articles:
            for article in articles:
                yield self._capture_article(article)

    def _capture_article(self, article):
        return CapturedArticle(
            title=article.title, slug=article.slug, lang=article.lang, date=article.date,
            datetime=article.datetime, description=article.description, tags=article.tags,
            url=article.url, policy=article.policy, source_xml=self._content(article),
            modified=article.modified, author=article.author, image=article.image,
            indexing=article.indexing, translation=article.translation, display_date=article.display_date,
        )

    def close(self):
        self._closed = True
        callbacks = [source.close for source in reversed(tuple(self._active))]
        callbacks.extend((self._active.clear, self._ordered_runs.clear, self._batches.clear))
        if self._reader is not None:
            callbacks.append(self._reader.close)
        callbacks.append(self._store.close)
        release_all(call, callbacks)
