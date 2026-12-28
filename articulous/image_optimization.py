"""Explicit source-image optimization; the build asset mirror never calls it."""
import hashlib
import os
from operator import attrgetter
from pathlib import Path
import shutil
import stat

from .image_contracts import ImageBackend, ImageGeneration, ImageResult, KINDS, validate_options, validate_threshold
from .source_files import SOURCE_STAGE_PREFIX, replace_file, require_edit_flag
from .filesystem import regular_size
from .source_transactions import fingerprint
from .resource_locks import resource_lock


ImageKinds = set[str] | frozenset[str] | tuple[str, ...] | list[str]


def candidates(root: Path, threshold: int, kinds: ImageKinds):
    validate_threshold(threshold)
    kinds = validate_kinds(kinds)
    if kinds:
        yield from _candidates(root, threshold, kinds)


def validate_kinds(kinds):
    if not isinstance(kinds, (set, frozenset, tuple, list)):
        raise ValueError('Image kinds must be a collection of supported image kinds')
    selected = tuple(kinds)
    if any(not isinstance(kind, str) or kind not in KINDS.values() for kind in selected):
        raise ValueError('Image kinds must be a collection of supported image kinds')
    return frozenset(selected)


def _sorted_directory(directory):
    with os.scandir(directory) as entries:
        return iter(sorted(entries, key=attrgetter('name')))


def _ordered_files(root):
    stack = [_sorted_directory(root)]
    while stack:
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
        elif not entry.is_dir(follow_symlinks=False):
            yield Path(entry.path)
        elif not entry.name.startswith(SOURCE_STAGE_PREFIX):
            if not stat.S_ISDIR(os.lstat(entry.path).st_mode):
                raise ValueError(f'Image directory changed during discovery: {entry.path}')
            stack.append(_sorted_directory(entry.path))


def _candidates(root, threshold, kinds):
    for path in _ordered_files(root):
        if KINDS.get(path.suffix.lower()) in kinds and _large_enough(path, threshold):
            yield path


def _large_enough(path, threshold):
    size = regular_size(path)
    return size is not None and size >= threshold


def image_generation(path):
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f'Image source must be a regular file: {path}')
    return ImageGeneration(metadata.st_dev, metadata.st_ino, metadata.st_mode,
                           metadata.st_nlink, metadata.st_uid, metadata.st_gid,
                           metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


def _capture_image(path, expected_generation=None):
    try:
        generation = image_generation(path)
        if expected_generation is not None and generation != expected_generation:
            raise ValueError(f'Image source changed during optimization: {path}')
        digest = fingerprint(path)
        if digest is None or image_generation(path) != generation:
            raise ValueError(f'Image source changed during optimization: {path}')
    except FileNotFoundError as error:
        raise ValueError(f'Image source changed during optimization: {path}') from error
    return generation, digest


def require_image(path, generation, digest):
    observed = _capture_image(path, generation)
    if observed != (generation, digest):
        raise ValueError(f'Image source changed during optimization: {path}')


def image_lock_path(path):
    identity = hashlib.sha256(os.fsencode(path.name)).hexdigest()
    return path.with_name(f'.image-{identity}.articulous.lock')


def apply_image(path, target, generation, digest):
    with resource_lock(image_lock_path(path)):
        def write_optimized(staged):
            shutil.copyfile(target, staged)
            require_image(path, generation, digest)
        replace_file(path, write_optimized)


def optimize(root: Path, backend: ImageBackend, *, largest: int, quality: int,
             threshold: int, kinds: ImageKinds, apply: bool = False):
    require_edit_flag(apply, "apply")
    validate_options(largest, quality, threshold)
    kinds = validate_kinds(kinds)
    if not kinds:
        return
    with backend.workspace() as temporary:
        for path in _candidates(root, threshold, kinds):
            generation, digest = _capture_image(path)
            width, height = backend.dimensions(path)
            target = temporary / ('converted' + path.suffix.lower())
            target.unlink(missing_ok=True)
            backend.shrink(path, target, largest, quality)
            old, new = generation.size, target.stat().st_size
            if new == 0:
                raise ValueError(f'Image conversion produced an empty file: {path}')
            if new < old and apply:
                apply_image(path, target, generation, digest)
            else:
                require_image(path, generation, digest)
            yield ImageResult(path, width, height, old, min(old, new))
