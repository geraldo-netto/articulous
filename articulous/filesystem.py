"""Filesystem primitives shared across build layers."""
from __future__ import annotations

import errno
import hashlib
import fcntl
import json
import logging
import os
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .source_files import allocate_workspace


def ensure_parent_dir(path: Path) -> None:
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)


def assert_disjoint_trees(source: Path, output: Path) -> None:
    source = source.resolve()
    output = output.resolve()
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError(f"Source and output trees overlap: {source} <-> {output}")


def cache_lock_path(cache_path: Path) -> Path:
    return sibling_lock_path(cache_path.resolve())


def sibling_lock_path(path: Path) -> Path:
    return path.parent / f".{path.name}.articulous.lock"


def _discover_limits(parent, cache):
    missing = []
    while parent not in cache:
        try:
            cache[parent] = os.pathconf(parent, "PC_NAME_MAX"), os.pathconf(parent, "PC_PATH_MAX")
        except OSError as error:
            if error.errno not in {errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG} or parent == parent.parent:
                raise
            missing.append(parent)
            parent = parent.parent
    limits = cache[parent]
    cache.update(dict.fromkeys(missing, limits))
    return limits


def validate_path_length(path: Path, *, limits=None) -> None:
    path = path.absolute()
    name_max, path_max = _discover_limits(path.parent, {} if limits is None else limits)
    if path_max >= 0 and len(os.fsencode(path)) >= path_max:
        raise ValueError(f"Generated output path exceeds filesystem limit ({path_max} bytes): {path}")
    for part in path.parts:
        if name_max >= 0 and len(os.fsencode(part)) > name_max:
            raise ValueError(f"Generated output component exceeds filesystem limit ({name_max} bytes): {part}")


def validate_regular_file(path: Path) -> os.stat_result | None:
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Path must be a regular file: {path}")
    return metadata


def regular_size(path: Path) -> int | None:
    try:
        metadata = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        if path.is_file():
            raise
        return None
    return metadata.st_size if stat.S_ISREG(metadata.st_mode) else None


def regular_file_opener(path: str | Path, flags: int) -> int:
    validate_regular_file(Path(path))
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Opened path must be a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def open_regular_file(path: Path):
    with open(path, "rb", opener=regular_file_opener) as source:
        yield source


def file_generation(metadata):
    return [metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns, metadata.st_mtime_ns, metadata.st_size]


def validate_output_component(component: Path) -> None:
    if component.is_symlink():
        raise ValueError(f"Generated output path contains a symlink: {component}")


def validate_output_path(path: Path) -> None:
    for component in (path, *path.parents):
        validate_output_component(component)


def _open_directory_at(parent_fd: int, name: str, create: bool) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
    try:
        os.mkdir(name, dir_fd=parent_fd)
    except FileExistsError:
        pass
    return os.open(name, flags, dir_fd=parent_fd)


@contextmanager
def _directory_handle(path: Path, *, create: bool = False):
    path = path.absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            previous, fd = fd, _open_directory_at(fd, part, create)
            os.close(previous)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def partition_directory_lock(namespace: Path, *, pruning: bool = False):
    """Coordinate cache-lock admission with the short expiry check and unlink."""
    with _directory_handle(namespace) as directory:
        mode = fcntl.LOCK_EX | fcntl.LOCK_NB if pruning else fcntl.LOCK_SH
        try:
            fcntl.flock(directory, mode)
        except BlockingIOError as error:
            raise FileExistsError(namespace) from error
        yield


@contextmanager
def _asset_source(path: Path):
    with _directory_handle(path.parent) as directory_fd:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(f"Asset source must be a regular file: {path}")
            with os.fdopen(fd, "rb", closefd=False) as source:
                yield source
        finally:
            os.close(fd)


def _cleanup_private_directory(path, identity):
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino) != identity:
        logging.warning(f'Temporary workspace changed; cleanup refused: {path}')
        return
    with _directory_handle(path.parent) as parent:
        shutil.rmtree(path.name, dir_fd=parent)


@contextmanager
def private_directory(parent: Path):
    path, metadata = allocate_workspace('.articulous-stage-', 'Private', parent, inspect=Path.stat)
    try:
        yield path
    finally:
        _cleanup_private_directory(path, (metadata.st_dev, metadata.st_ino))


def _validate_asset_copy_target(path: Path) -> os.stat_result | None:
    metadata = validate_regular_file(path)
    if metadata is not None and metadata.st_nlink > 1:
        raise ValueError(f"Asset destination contains a hardlink: {path}")
    return metadata


def _verify_asset_bytes(source, input_file, metadata, staged, expected):
    current = os.fstat(input_file.fileno())
    if not os.path.samestat(current, source.lstat()) or metadata.st_ctime_ns != current.st_ctime_ns:
        raise ValueError(f"Asset source changed during copying: {source}")
    if expected is None:
        return
    os.lseek(staged.fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(staged.fd), "rb") as staged_input:
        digest = hashlib.file_digest(staged_input, "sha256").hexdigest()
    actual = ["f", os.fstat(staged.fd).st_size, metadata.st_mtime_ns, digest, stat.S_IMODE(metadata.st_mode)]
    if actual != expected:
        raise ValueError(f"Asset source changed after planning: {source}")


def update_asset_times(source: Path, destination: Path, expected: list) -> None:
    with _asset_source(source) as source_file, _asset_source(destination) as target_file:
        source_state = os.fstat(source_file.fileno())
        target_state = os.fstat(target_file.fileno())
        _validate_asset_time_target(destination, target_file, target_state, expected)
        os.utime(target_file.fileno(), ns=(source_state.st_atime_ns, expected[2]))


def _validate_asset_time_target(destination, target_file, state, expected):
    digest = hashlib.file_digest(target_file, "sha256").hexdigest()
    current = _validate_asset_copy_target(destination)
    if current is None or file_generation(current) != file_generation(state):
        raise ValueError(f"Asset destination changed before updating times: {destination}")
    if [state.st_size, digest, stat.S_IMODE(state.st_mode)] != [expected[1], expected[3], expected[4]]:
        raise ValueError(f"Asset destination changed before updating times: {destination}")


_RANGE_COPY_FALLBACK = {errno.EXDEV, errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.EPERM}


def _copy_asset_contents(source, output, size):
    transfer = getattr(os, "copy_file_range", None)
    if transfer is None:
        shutil.copyfileobj(source, output)
        return
    while size > 0:
        try:
            copied = transfer(source.fileno(), output.fileno(), min(size, 16 * 1024**2))
        except OSError as error:
            if error.errno not in _RANGE_COPY_FALLBACK:
                raise
            break
        if copied == 0:
            break
        size -= copied
    if size > 0:
        shutil.copyfileobj(source, output)


def copy_asset_file(source: Path, destination: Path, *, expected: list | None = None) -> None:
    with _asset_source(source) as input_file:
        metadata = os.fstat(input_file.fileno())
        _validate_asset_copy_target(destination)
        with _generated_output(destination, permissions=stat.S_IMODE(metadata.st_mode)) as staged:
            with staged.open("wb") as output:
                _copy_asset_contents(input_file, output, metadata.st_size)
            _verify_asset_bytes(source, input_file, metadata, staged, expected)
            os.utime(staged.fd, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
            _validate_asset_copy_target(destination)


@dataclass(frozen=True)
class StagedOutput:
    path: Path
    fd: int

    @property
    def name(self) -> str:
        return self.path.name

    def _duplicate(self, _path, _flags):
        return os.dup(self.fd)

    def open(self, mode="w", encoding=None):
        if mode not in {"w", "wb"}:
            raise ValueError("Staged output supports only w and wb modes")
        stream = open(self.path, mode, encoding=encoding, opener=self._duplicate)
        try:
            os.ftruncate(self.fd, 0)
            os.lseek(self.fd, 0, os.SEEK_SET)
        except BaseException:
            stream.close()
            raise
        return stream

    def write_bytes(self, content: bytes) -> int:
        with self.open("wb") as output:
            return output.write(content)

    def write_text(self, content: str, encoding="utf-8") -> int:
        with self.open("w", encoding=encoding) as output:
            return output.write(content)


def _validate_staging_file(staged: StagedOutput, directory_fd: int) -> None:
    current = os.stat(staged.name, dir_fd=directory_fd, follow_symlinks=False)
    original = os.fstat(staged.fd)
    if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
        raise ValueError(f"Generated staging file changed during rendering: {staged.path}")


@contextmanager
def _generated_staging_file(path: Path, directory_fd: int):
    name = f".articulous-{secrets.token_hex(16)}"
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=directory_fd)
    try:
        yield StagedOutput(path.parent / name, fd)
    finally:
        try:
            os.close(fd)
        finally:
            try:
                os.unlink(name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass


@contextmanager
def _generated_output(path: Path, *, permissions: int | None = None):
    validate_output_path(path)
    mode = permissions
    if mode is None:
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    installed = False
    try:
        with _directory_handle(path.parent, create=True) as directory_fd:
            with _generated_staging_file(path, directory_fd) as staged:
                yield staged
                _install_generated(path, staged, directory_fd, mode)
                installed = True
    except OSError as error:
        if not installed:
            raise
        logging.warning("Installed %s but output cleanup failed: %s", path, error)


def _install_generated(path, staged, directory_fd, mode):
    validate_output_path(path)
    if not os.path.samestat(path.parent.stat(), os.fstat(directory_fd)):
        raise ValueError(f"Generated output directory changed during rendering: {path.parent}")
    _validate_staging_file(staged, directory_fd)
    os.fchmod(staged.fd, mode)
    os.replace(staged.name, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)


@contextmanager
def atomic_output(path: Path, *, generated: bool = False):
    if generated:
        with _generated_output(path) as staged:
            yield staged
        return
    ensure_parent_dir(path)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp_path = Path(name)
    try:
        os.close(fd)
        yield tmp_path
        tmp_path.chmod(mode)
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    with atomic_output(path) as tmp_path:
        tmp_path.write_text(text, encoding=encoding)


def write_text_if_absent(path: Path, text: str) -> bool:
    ensure_parent_dir(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as staged:
        staged.write(text)
        staged.flush()
        os.fchmod(staged.fileno(), 0o644)
        try:
            os.link(staged.name, path)
        except FileExistsError:
            return False
    return True


def _entry_digest(directory, name, metadata):
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Staged entry must be a regular file or directory: {name}")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), 'rb') as source:
        actual = os.fstat(source.fileno())
        if not stat.S_ISREG(actual.st_mode) or not os.path.samestat(actual, metadata):
            raise ValueError(f"Staged entry changed during fingerprinting: {name}")
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
        final = os.fstat(source.fileno())
        if (final.st_mode, final.st_ctime_ns) != (metadata.st_mode, metadata.st_ctime_ns):
            raise ValueError(f"Staged entry changed during fingerprinting: {name}")
        return digest


_EMPTY_DIGEST = hashlib.sha256(b'').hexdigest()


class _FingerprintWalk:
    def __init__(self, fd):
        self.fd = fd

    def _switch_directory(self, name, expected):
        fd = _open_directory_at(self.fd, name, False)
        try:
            _require_directory_revision(fd, expected)
        except BaseException:
            os.close(fd)
            raise
        previous, self.fd = self.fd, fd
        os.close(previous)

    def _children(self):
        with os.scandir(self.fd) as entries:
            return iter(sorted(entry.name for entry in entries))

    def records(self):
        root = Path('.')
        metadata = os.fstat(self.fd)
        pending = [(root, metadata, self._children())]
        yield root, 'directory', stat.S_IMODE(metadata.st_mode), _EMPTY_DIGEST
        while pending:
            relative, directory, entries = pending[-1]
            name = next(entries, None)
            if name is None:
                _require_directory_revision(self.fd, directory)
                pending.pop()
                if pending:
                    self._switch_directory('..', pending[-1][1])
                continue
            child = relative / name
            metadata = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            mode = stat.S_IMODE(metadata.st_mode)
            if stat.S_ISDIR(metadata.st_mode):
                self._switch_directory(name, metadata)
                pending.append((child, metadata, self._children()))
                yield child, 'directory', mode, _EMPTY_DIGEST
            else:
                yield child, 'file', mode, _entry_digest(self.fd, name, metadata)


def _require_directory_revision(fd, expected):
    actual = os.fstat(fd)
    if not os.path.samestat(actual, expected) or actual.st_ctime_ns != expected.st_ctime_ns:
        raise ValueError('Staged directory changed during fingerprinting')


def tree_fingerprint(root: Path, *, on_file: Callable[[str], None] | None = None) -> str:
    validate_output_path(root)
    digest = hashlib.sha256()
    with _directory_handle(root) as directory:
        walk = _FingerprintWalk(os.dup(directory))
        try:
            for relative, kind, mode, content in walk.records():
                path = relative.as_posix()
                if on_file is not None and kind == 'file':
                    on_file(path)
                record = json.dumps([path, kind, mode, content], ensure_ascii=True)
                digest.update(record.encode() + b'\n')
        finally:
            os.close(walk.fd)
    return digest.hexdigest()


def _pid_alive(pid: int) -> bool:
    if pid < 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_payload() -> str:
    data = {"pid": os.getpid(), "created": time.time()}
    return json.dumps(data, sort_keys=True)


def _stale_lock_reason(text: str, stale_after: float) -> str:
    if not text:
        return ""
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            return "malformed"
        age = time.time() - float(data.get("created", 0))
        if age > stale_after:
            return "expired"
        if not _pid_alive(int(data.get("pid", 0))):
            return "dead process"
        return ""
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return "malformed"


def _read_lock(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    return os.read(fd, 65536).decode("utf-8", errors="replace")


def _write_lock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, _lock_payload().encode("utf-8"))


def _acquire_lock(path: Path, stale_after: float) -> int:
    ensure_parent_dir(path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError(f"Build lock must be a regular file with one link: {path}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise FileExistsError(path) from e
        reason = _stale_lock_reason(_read_lock(fd), stale_after)
        if reason:
            logging.warning(f"Recovering {reason} build lock: {path}")
        _write_lock(fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def lock_file(path: Path, stale_after: float = 3600):
    fd = _acquire_lock(path, stale_after)
    try:
        yield
        os.ftruncate(fd, 0)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_at(descriptor: int, length: int, offset: int) -> bytes:
    initial = os.pread(descriptor, length, offset)
    if len(initial) == length:
        return initial
    result = bytearray(initial)
    while len(result) < length:
        chunk = os.pread(descriptor, length - len(result), offset + len(result))
        if not chunk:
            break
        result.extend(chunk)
    return bytes(result)


def release_all(release, owned) -> None:
    errors = []
    for resource in tuple(owned):
        try:
            release(resource)
        except Exception as error:
            errors.append(error)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup('resource release failures', errors)


class TempWorkspace:
    def __init__(self, directory: Path | None = None):
        self._paths: dict[Path, None] = {}
        self._directory = directory

    def named_file(self, mode: str = "w+", encoding: str = "utf-8", suffix: str = ""):
        encoding_arg = None if "b" in mode else encoding
        f = tempfile.NamedTemporaryFile(
            mode, encoding=encoding_arg, suffix=suffix, delete=False, dir=self._directory,
        )
        self._paths[Path(f.name)] = None
        return f

    def cleanup(self) -> None:
        release_all(self.discard, self._paths)

    def discard(self, path: Path) -> None:
        if path not in self._paths:
            return
        path.unlink(missing_ok=True)
        del self._paths[path]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.cleanup()

def remove_empty_parents(path: Path, stop: Path) -> None:
    parent = path.parent
    while parent != stop:
        try:
            parent.rmdir()
        except OSError:
            return
        parent = parent.parent
