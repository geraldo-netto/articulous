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


class SqliteCache:
    def __init__(self, connection):
        self.connection = connection

    def get(self, key):
        row = self.connection.execute('SELECT target FROM tr WHERE k = ?', (key,)).fetchone()
        return _restored(row[0]) if row else None

    def put(self, key, value):
        self.connection.execute('INSERT OR REPLACE INTO tr (k, target) VALUES (?, ?)', (key, _stored(value)))
        self.connection.commit()

    def delete(self, key):
        self.connection.execute('DELETE FROM tr WHERE k = ?', (key,))
        self.connection.commit()


@contextmanager
def open_cache(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS tr (k TEXT PRIMARY KEY, target TEXT)')
        yield SqliteCache(connection)
