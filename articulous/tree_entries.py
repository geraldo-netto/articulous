"""Enumerate a finite directory tree completely or propagate the filesystem error."""
import os
from operator import attrgetter
from pathlib import Path


def _entries(entries, ordered):
    return sorted(entries, key=attrgetter('name')) if ordered else entries


def tree_entries(root: Path, *, skip_directory_prefix: str | None = None, include=None, ordered=False):
    directories = [root]
    while directories:
        with os.scandir(directories.pop()) as entries:
            previous = len(directories)
            for entry in _entries(entries, ordered):
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if skip_directory_prefix and entry.name.startswith(skip_directory_prefix):
                        continue
                    directories.append(path)
                if include is None or include(entry):
                    yield path
        if ordered:
            directories[previous:] = reversed(directories[previous:])
