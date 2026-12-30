"""SQLite route catalog and output-to-route boundary projections."""
from collections import deque
from contextlib import closing
from pathlib import PurePosixPath
from threading import current_thread
import sqlite3
from urllib.parse import quote

from . import composition_contracts as contracts
from .filesystem import release_all


_SCHEMA = """CREATE TABLE routes (
    key TEXT PRIMARY KEY, section BLOB NOT NULL, url TEXT NOT NULL, path TEXT NOT NULL,
    language BLOB, category TEXT NOT NULL, sitemap INTEGER NOT NULL
)"""
_ROUTES = 'SELECT key, section, url, path, language, category, sitemap FROM routes'


def _route_fields(row):
    key, section, url, path, language, category, sitemap = row
    return dict(key=key, section=section.decode('utf-8', 'surrogatepass'), url=url, output_path=path,
                language=None if language is None else language.decode('utf-8', 'surrogatepass'),
                category=category, sitemap=bool(sitemap))


class RouteCatalog:
    def __init__(self):
        self._thread = current_thread()
        self._db = sqlite3.connect('')
        self._readers = set()
        self._abandoned = deque()
        self._closed = False
        self._count = 0
        try:
            with closing(self._db.execute(_SCHEMA)):
                pass
        except BaseException:
            self._db.close()
            raise

    def _require_open(self):
        if self._closed:
            raise ValueError('Route catalog is closed')
        if self._abandoned and current_thread() is self._thread:
            while self._abandoned:
                self._release(self._abandoned[0])
                self._abandoned.popleft()

    def record(self, route: contracts.Route) -> None:
        self._require_open()
        language = None if route.language is None else route.language.encode('utf-8', 'surrogatepass')
        row = (route.key, route.section.encode('utf-8', 'surrogatepass'), route.url,
               route.output_path, language, route.category, route.sitemap)
        with closing(self._db.execute('INSERT INTO routes VALUES (?, ?, ?, ?, ?, ?, ?)', row)):
            self._count += 1

    def _reader(self, query=_ROUTES + ' ORDER BY rowid'):
        self._require_open()
        reader = self._db.execute(query)
        try:
            self._readers.add(reader)
        except BaseException:
            reader.close()
            raise
        return reader

    def _release(self, resource):
        resource.close()
        if resource is self._db:
            self._readers.clear()
            self._abandoned.clear()
        else:
            self._readers.remove(resource)

    def _rows(self, query=None):
        reader = self._reader() if query is None else self._reader(query)
        try:
            while True:
                self._require_open()
                row = reader.fetchone()
                if row is None:
                    return
                yield row
        finally:
            if current_thread() is not self._thread:
                self._abandoned.append(reader)
            elif reader in self._readers:
                self._release(reader)

    def __iter__(self):
        with closing(self._rows()) as rows:
            for row in rows:
                yield contracts.Route(**_route_fields(row))

    def serialized_routes(self):
        with closing(self._rows(_ROUTES + ' ORDER BY key')) as rows:
            for row in rows:
                yield row[0], _route_fields(row)

    def article_keys(self):
        with closing(self._rows("SELECT key FROM routes WHERE key GLOB 'article:*' ORDER BY key")) as rows:
            for key, in rows:
                yield key

    def output_paths(self, *, inverse=False):
        query = 'SELECT path, key FROM routes ORDER BY path' if inverse else 'SELECT key, path FROM routes ORDER BY key'
        return self._rows(query)

    def __len__(self):
        self._require_open()
        if current_thread() is not self._thread:
            raise sqlite3.ProgrammingError('Route count requires the catalog thread')
        return self._count

    def close(self):
        self._closed = True
        release_all(self._release, (*self._readers, self._db))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def route_from_output(base_url: str, key: str, output_path: str) -> contracts.Route:
    prefix, _, tail = key.partition(':')
    section = {'article': 'articles', 'tag': 'tags'}.get(prefix, prefix)
    directory = prefix in ('article', 'index', 'tag')
    relative = str(PurePosixPath(output_path).parent) + '/' if directory else output_path
    relative = '' if relative == './' else relative
    category = {'article': 'article', 'index': 'listing', 'tag': 'listing'}.get(prefix, 'excluded')
    language = tail.split(':', 1)[0] if directory else None
    if prefix == 'rss':
        language = tail or None
    return contracts.Route(key, section, base_url.rstrip('/') + '/' + quote(relative, safe='/'),
                 output_path, language, category)


def validate_page_url(page: contracts.ExtraPage, base_url: str) -> None:
    relative = page.route.output_path
    if page.route.url.endswith('/'):
        relative = relative.removesuffix('index.html')
    if page.route.url != base_url.rstrip('/') + '/' + quote(relative, safe='/'):
        raise ValueError('Extra page canonical URL does not match its output path')
