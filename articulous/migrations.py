"""Plan removal of owned files that obstruct replacement output routes."""
import stat
from bisect import bisect_left
from pathlib import Path

from .filesystem import validate_output_path, validate_regular_file
from .tree_entries import tree_entries


def _covered_directories(files, root):
    covered = set()
    for entry in files:
        parent = entry.parent
        while parent not in covered:
            covered.add(parent)
            if parent == root:
                break
            parent = parent.parent
    return covered


class OutputMigrations:
    def __init__(self, root: Path, previous: dict, retained: dict):
        self.root = root.resolve()
        self.previous = previous
        self._previous_paths: list[str] | None = None
        self.selected = previous.keys() - retained.keys() if retained else previous.keys()
        self._parents = set()
        self.path_limits: dict[Path, tuple[int, int]] = {}
        self._targets: set[Path] = set()

    def finish_planning(self):
        """Drop admission and obstruction state after the last preflight mutation."""
        self.previous = {}
        self._previous_paths = None
        self.selected = self.previous.keys()
        self._parents.clear()
        self.path_limits.clear()
        self._targets.clear()

    def admit_path(self, path):
        if path.is_symlink():
            raise ValueError(f"Generated output path contains a symlink: {path}")
        newly_checked = []
        for parent in path.parents:
            if parent in self._parents:
                break
            if parent.is_symlink():
                raise ValueError(f"Generated output path contains a symlink: {parent}")
            newly_checked.append(parent)
        self._parents.update(newly_checked)

    def _owned_file(self, path: Path) -> Path:
        if path.relative_to(self.root).as_posix() not in self.selected:
            raise ValueError(f"Output migration would remove an unowned or retained path: {path}")
        validate_regular_file(path)
        return path

    def _had_descendants(self, relative: str) -> bool:
        if self._previous_paths is None:
            self._previous_paths = sorted(self.previous)
        paths = self._previous_paths
        prefix = relative + "/"
        index = bisect_left(paths, prefix)
        return index < len(paths) and paths[index].startswith(prefix)

    def _directory_files(self, path: Path) -> set[Path]:
        relative = path.relative_to(self.root).as_posix()
        if relative in self.previous and not self._had_descendants(relative):
            raise ValueError(f"Path must be a regular file: {path}")
        files = set()
        directories = {path}
        for entry in tree_entries(path):
            if entry.is_symlink():
                raise ValueError(f"Generated output path contains a symlink: {entry}")
            if entry.is_dir():
                directories.add(entry)
            else:
                files.add(self._owned_file(entry))
        parents = _covered_directories(files, path)
        if not directories <= parents:
            raise ValueError(f"Output migration would remove an unowned directory: {path}")
        return files

    def _obstructions(self, path: Path) -> set[Path]:
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return set()
        except NotADirectoryError:
            return self._obstructing_parent(path)
        return self._directory_files(path) if stat.S_ISDIR(mode) else set()

    def _obstructing_parent(self, path):
        ancestors = path.relative_to(self.root).parents
        for relative in reversed(ancestors):
            parent = self.root / relative
            if parent.exists() and not parent.is_dir():
                validate_output_path(parent)
                return {self._owned_file(parent)}
        return set()

    def admitted_requires_rebuild(self, path):
        if not self._obstructions(path):
            return False
        self._targets.add(path)
        return True

    def removals(self) -> list[Path]:
        paths = set()
        for target in self._targets:
            validate_output_path(target)
            paths.update(self._obstructions(target))
        return sorted(paths)
