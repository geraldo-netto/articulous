"""Optional SQLite adapter; context owns connection, clients borrow it."""
from contextlib import closing, contextmanager
import re
import sqlite3


_SURROGATE = re.compile('[\ud800-\udfff]')


def _stored(value):
    # SQLite TEXT cannot hold unpaired surrogates, which raw provider output may contain.
    if isinstance(value, str) and _SURROGATE.search(value):
        return value.encode('utf-8', 'surrogatepass')
    return value


def _restored(value):
    if not isinstance(value, bytes):
        return value
    try:
        text = value.decode('utf-8', 'surrogatepass')
    except UnicodeDecodeError:
        return value
    return text if _SURROGATE.search(text) else value


_BATCH_SIZE = 64


class SqliteCache:
    def __init__(self, connection):
        self.connection = connection
        self._pending = {}
        self._batching = False

    def get(self, key):
        if key in self._pending:
            return _restored(self._pending[key])
        row = self.connection.execute('SELECT target FROM tr WHERE k = ?', (key,)).fetchone()
        return _restored(row[0]) if row else None

    def put(self, key, value):
        self._queue(key, _stored(value))

    def delete(self, key):
        self._queue(key, None)

    def _queue(self, key, value):
        self._pending[key] = value
        if not self._batching or len(self._pending) >= _BATCH_SIZE:
            self._flush()

    def _flush(self):
        if not self._pending:
            return
        pending, self._pending = self._pending, {}
        with self.connection:
            self.connection.executemany('DELETE FROM tr WHERE k = ?',
                                        ((k,) for k, v in pending.items() if v is None))
            self.connection.executemany('INSERT OR REPLACE INTO tr (k, target) VALUES (?, ?)',
                                        ((k, v) for k, v in pending.items() if v is not None))


@contextmanager
def open_cache(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS tr (k TEXT PRIMARY KEY, target TEXT)')
        cache = SqliteCache(connection)
        cache._batching = True
        try:
            yield cache
        finally:
            cache._batching = False
            cache._flush()
