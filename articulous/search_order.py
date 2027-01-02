"""Order search rows by one article field using bounded, stable disk runs."""
from contextlib import closing
from operator import attrgetter, itemgetter
from pathlib import Path
import pickle
import unicodedata

from .article_store import consolidate_sorted_chunks, merge_sorted_chunks
from .articles import _parse_utc

_RUN_ROWS = 1024


def _modified(article):
    return _parse_utc(article.modified) if article.modified else None


def _title(article):
    folded = unicodedata.normalize('NFKD', article.title).casefold()
    return ''.join(char for char in folded if not unicodedata.combining(char))


_FIELD_VALUES = {'date': attrgetter('datetime'), 'modified': _modified, 'title': _title}


class SearchOrder:
    """Sort appended rows; ties keep their order and empty values go last."""

    def __init__(self, workspace, sort_by, descending):
        self._workspace = workspace
        self._value = _FIELD_VALUES[sort_by]
        self._descending = descending
        self._order = {'key': itemgetter(0), 'reverse': descending}
        self._rows = []
        self._runs = []

    def append(self, article, row):
        value = self._value(article)
        self._rows.append(((bool(value) == self._descending, value), row))
        if len(self._rows) == _RUN_ROWS:
            self._write_run()

    def _write_run(self):
        self._rows.sort(**self._order)
        with self._workspace.named_file('w+b') as run:
            for entry in self._rows:
                pickle.dump(entry, run)
            self._runs.append((Path(run.name), len(self._rows)))
        self._rows = []

    def write(self, sink):
        if self._rows:
            self._write_run()
        runs = consolidate_sorted_chunks(self._workspace, self._runs, **self._order)
        with closing(merge_sorted_chunks(runs, **self._order)) as entries:
            for _, row in entries:
                sink.append_item(row)
        for path, _ in runs:
            self._workspace.discard(path)
        self._runs = []
