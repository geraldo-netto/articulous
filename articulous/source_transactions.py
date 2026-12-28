"""Stage import files and roll back failed publication without replacing the repository."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
import stat
from pathlib import Path

from .tree_entries import tree_entries
from .filesystem import file_generation, open_regular_file, regular_file_opener
from .source_files import SOURCE_STAGE_PREFIX, allocate_workspace, cleanup_workspace, require_edit_flag, require_workspace, workspace_identity


@dataclass(frozen=True)
class SourceVersion:
    device: int
    inode: int
    mode: int
    digest: bytes


@dataclass
class SourceChange:
    target: Path
    backup: Path
    staged: Path
    existed: bool
    version: SourceVersion | None
    moved: bool = False


def _source_digest(path, *, versioned):
    try:
        with open_regular_file(path) as source:
            metadata = os.fstat(source.fileno()) if versioned else None
            return metadata, hashlib.file_digest(source, 'sha256').digest()
    except FileNotFoundError:
        return None, None


def source_version(path):
    metadata, digest = _source_digest(path, versioned=True)
    if metadata is None or digest is None:
        return None
    return SourceVersion(metadata.st_dev, metadata.st_ino, metadata.st_mode, digest)


def restore_source(change):
    if change.existed and not change.backup.exists():
        if change.moved:
            raise ValueError(f'Import rollback backup missing: {change.backup}')
        return
    expected = None if change.staged.exists() else change.version
    if source_version(change.target) != expected:
        raise ValueError(f'Import rollback target changed: {change.target}')
    if change.backup.exists():
        change.backup.replace(change.target)
    else:
        change.target.unlink(missing_ok=True)


def fingerprint(path):
    return _source_digest(path, versioned=False)[1]


def _check_overwrites(target, previous, staged, content):
    digest = None
    if previous is not None:
        digest = hashlib.sha256(content).digest()
        if previous != digest:
            raise ValueError(f'Refusing to overwrite edited source: {target}; review and use --force deliberately')
    existing = fingerprint(staged)
    if existing is not None and existing != (digest or hashlib.sha256(content).digest()):
        raise ValueError(f'Refusing to overwrite edited source: {staged}; review and use --force deliberately')


def _relative_path(value):
    path = Path(value)
    if path.is_absolute() or not path.parts or '..' in path.parts or '\0' in str(path):
        raise ValueError(f'Invalid source path: {path}')
    return path


class SourceTransaction:
    def __init__(self, output, workspace, final_paths=(), *, identity=None):
        self.output = output
        if isinstance(final_paths, (str, bytes, os.PathLike)):
            raise ValueError('Expected a collection of final paths')
        self.final_paths = frozenset(_relative_path(path) for path in final_paths)
        self.workspace = workspace
        self.identity = workspace_identity(workspace) if identity is None else identity
        self.stage = workspace / 'new'
        self.stage.mkdir()
        self.expected = {}
        self._observed = {}
        self.recovery_required = False
        self._closed = False

    def _require_active(self):
        if self._closed:
            raise RuntimeError('Source transaction is closed')

    def destination(self, relative):
        relative = _relative_path(relative)
        target = self.output / relative
        current = target
        while current != self.output:
            if current.is_symlink():
                raise ValueError(f'Refusing symlink import destination: {current}')
            current = current.parent
        return target

    def capture(self, relative):
        self._require_active()
        return self._capture(Path(relative))

    def _capture(self, relative, target=None):
        if relative not in self.expected:
            self.expected[relative] = fingerprint(target or self.destination(relative))
        return self.expected[relative]

    def capture_bytes(self, relative):
        self._require_active()
        relative = Path(relative)
        target = self.destination(relative)
        with open_regular_file(target) as source:
            content = source.read()
        digest = hashlib.sha256(content).digest()
        if self.expected.setdefault(relative, digest) != digest:
            raise ValueError(f'Import destination changed during staging: {target}')
        return content, digest

    def write(self, relative, content, force=False):
        require_edit_flag(force, "force")
        self._require_active()
        relative = Path(relative)
        target = self.destination(relative)
        previous = self._capture(relative, target)
        staged = self.stage / relative
        if not force:
            _check_overwrites(target, previous, staged, content)
        staged.parent.mkdir(parents=True, exist_ok=True)
        scratch = self.workspace / 'writing'
        stream = open(scratch, 'xb', opener=regular_file_opener)
        try:
            with stream as output:
                output.write(content)
            os.replace(scratch, staged)
        finally:
            scratch.unlink(missing_ok=True)

    def _changed(self, source, relative, metadata):
        if relative not in self.expected:
            raise ValueError(f'Call capture() before writing a staged file directly: {relative}')
        if self.expected[relative] is None:
            return True
        digest = fingerprint(source)
        if digest is None:
            raise ValueError(f'Staged source disappeared: {source}')
        if digest == self.expected[relative]:
            return False
        self._observed[relative] = file_generation(metadata), digest
        return True

    def changes(self):
        self._require_active()
        require_workspace(self.workspace, self.identity)
        changes = []
        self._observed.clear()
        self._validate_destinations()
        for source in tree_entries(self.stage):
            metadata = source.lstat()
            mode = metadata.st_mode
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                raise ValueError(f'Unsupported staged source entry: {source}')
            relative = source.relative_to(self.stage)
            if self._changed(source, relative, metadata):
                changes.append(relative)

        def publication_order(path):
            return path in self.final_paths, path
        changes.sort(key=publication_order)
        return changes

    def _validate_destinations(self):
        for relative, expected in self.expected.items():
            if fingerprint(self.destination(relative)) != expected:
                raise ValueError(f'Import destination changed during staging: {relative}')

    def _install_version(self, relative, staged, target):
        if self.expected[relative] is None:
            return source_version(staged)
        mode = target.stat().st_mode
        metadata = staged.lstat()
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f'Unsupported staged source entry: {staged}')
        observed = self._observed.pop(relative, None)
        if metadata.st_mode != mode:
            staged.chmod(mode)
        elif observed and observed[0] == file_generation(metadata):
            return SourceVersion(metadata.st_dev, metadata.st_ino, mode, observed[1])
        return source_version(staged)

    def publish(self):
        try:
            changes = self.changes()
        finally:
            self._closed = True
        journal, directories = [], []
        try:
            for relative in changes:
                target = self.destination(relative)
                if fingerprint(target) != self.expected[relative]:
                    raise ValueError(f'Import destination changed during publication: {relative}')
                make_parents(target.parent, directories)
                backup = self.workspace / 'previous' / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                staged = self.stage / relative
                change = SourceChange(target, backup, staged, self.expected[relative] is not None,
                                      self._install_version(relative, staged, target))
                journal.append(change)
                if change.existed:
                    target.replace(backup)
                    change.moved = True
                staged.replace(target)
        except BaseException:
            self.recovery_required = True
            _rollback(self.workspace, journal, directories)
            self.recovery_required = False
            raise


def _rollback(workspace, journal, directories):
    errors = []
    for change in reversed(journal):
        try:
            restore_source(change)
        except (OSError, ValueError) as error:
            error.add_note(f'Failed to restore {change.target}')
            errors.append(error)
    for directory in reversed(directories):
        try:
            directory.rmdir()
        except OSError as error:
            error.add_note(f'Failed to remove {directory}')
            errors.append(error)
    if errors:
        cause = errors[0] if len(errors) == 1 else ExceptionGroup('Source rollback failures', errors)
        raise RuntimeError(f'Import rollback needs recovery; retained workspace: {workspace}') from cause


def make_parents(directory, created):
    missing = []
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir()
        created.append(directory)


@contextmanager
def source_transaction(output, *, final_paths=(), prefix=''):
    output = Path(output).resolve()
    parent = output.parent
    while not parent.exists():
        parent = parent.parent
    workspace, identity = allocate_workspace(SOURCE_STAGE_PREFIX + prefix, 'Source transaction', parent)
    transaction = None
    try:
        transaction = SourceTransaction(output, workspace, final_paths, identity=identity)
        yield transaction
        if not transaction._closed:
            transaction.publish()
    finally:
        if transaction is not None:
            transaction._closed = True
        if transaction is None or not transaction.recovery_required:
            cleanup_workspace(workspace, identity)
