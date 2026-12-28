"""Admit, compare and apply incremental asset mirrors."""
import logging
import shutil
import stat
from functools import cache as memoize, partial
from pathlib import Path
from typing import Optional, Protocol

from .filesystem import assert_disjoint_trees, copy_asset_file, remove_empty_parents, update_asset_times
from .output_admission import OutputContext, admit_output
from .runtime import file_hash
from .source_files import SOURCE_STAGE_PREFIX
from .tree_entries import tree_entries


_ASSET_CACHE_KEY = "assets"
_ASSET_CACHE_VERSION = 1


class AssetContext(OutputContext, Protocol):
    @property
    def assets_dir(self) -> Path:
        ...

    @property
    def dry_run(self) -> bool:
        ...

    @property
    def force(self) -> bool:
        ...


def _asset_manifest(root: Path) -> dict:
    if not root.is_dir():
        raise ValueError(f"Asset source must be a directory: {root}")
    manifest = {}
    paths = tree_entries(root, skip_directory_prefix=SOURCE_STAGE_PREFIX, ordered=True)
    for path in paths:
        rel = path.relative_to(root).as_posix()
        metadata = path.lstat()
        if stat.S_ISDIR(metadata.st_mode):
            manifest[rel] = ["d", metadata.st_mtime_ns]
        elif stat.S_ISREG(metadata.st_mode):
            if path.name.startswith(".") and path.name[1:].endswith(".articulous.lock"):
                continue
            manifest[rel] = ["f", metadata.st_size, metadata.st_mtime_ns, file_hash(path), stat.S_IMODE(metadata.st_mode)]
        else:
            raise ValueError(f"Asset symlinks and special files are not supported: {path}")
    return manifest


def _asset_cache_entry(manifest: dict) -> dict:
    return {"version": _ASSET_CACHE_VERSION, "manifest": manifest}


def _check_asset_component(path: Path) -> int | None:
    try:
        state = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(state.st_mode):
        raise ValueError(f"Asset destination contains a symlink: {path}")
    if stat.S_ISREG(state.st_mode) and state.st_nlink > 1:
        raise ValueError(f"Asset destination contains a hardlink: {path}")


    return state.st_mode


def _check_wanted_asset_type(mode, target):
    if mode is not None and not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        raise ValueError(f"Asset destination must be a regular file or directory: {target}")


def _asset_target(root: Path, rel: str, *, wanted=False, probe=None) -> Path:
    relative = Path(rel)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError(f"Invalid asset output path: {rel}")
    target = root
    probe = probe or _check_asset_component
    probe(target)
    for part in relative.parts:
        target /= part
        mode = probe(target)
        if wanted:
            _check_wanted_asset_type(mode, target)
    return target


def _valid_asset_metadata(value) -> bool:
    if not isinstance(value, list) or not value or not isinstance(value[0], str):
        return False
    expected = {"d": (str, int), "f": (str, int, int, str, int)}.get(value[0], ())
    return len(value) == len(expected) and all(
        type(item) is kind for item, kind in zip(value, expected)
    )


def _validated_asset_cache_entry(cache: Optional[dict]) -> Optional[dict]:
    if cache is None:
        return None
    entry = cache.get(_ASSET_CACHE_KEY)
    if not isinstance(entry, dict):
        return None
    version = entry.get("version")
    if type(version) is not int or version != _ASSET_CACHE_VERSION:
        return None
    manifest = entry.get("manifest")
    if not isinstance(manifest, dict):
        return None
    if not all(isinstance(key, str) and _valid_asset_metadata(meta) for key, meta in manifest.items()):
        return None
    return entry


def _asset_output_change(path: Path, metadata: list) -> str | None:
    try:
        state = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return "copy"
    if metadata[0] == "d":
        return None if stat.S_ISDIR(state.st_mode) else "copy"
    if (not stat.S_ISREG(state.st_mode) or state.st_size != metadata[1]
            or stat.S_IMODE(state.st_mode) != metadata[4] or file_hash(path) != metadata[3]):
        return "copy"
    return "times" if state.st_mtime_ns != metadata[2] else None


def _asset_output_changes(dest: Path, manifest: dict) -> dict[str, str]:
    return {
        rel: change
        for rel, metadata in manifest.items()
        if (change := _asset_output_change(dest / rel, metadata)) is not None
    }


def _assets_unchanged(
    entry: Optional[dict], manifest: dict, ctx: AssetContext, changes: dict[str, str],
) -> bool:
    if ctx.force:
        return False
    return (
        entry is not None
        and entry.get("manifest") == manifest
        and not changes
    )


def _save_asset_manifest(cache: Optional[dict], previous: Optional[dict], manifest: dict) -> None:
    if cache is None:
        return
    if previous is None:
        # JSON true and 1.0 compare equal to 1 in Python's dictionary change tracking.
        cache.pop(_ASSET_CACHE_KEY, None)
    cache[_ASSET_CACHE_KEY] = _asset_cache_entry(manifest)


def _asset_destination_paths(dest: Path, probe) -> set[str]:
    paths = set()
    for path in tree_entries(dest) if dest.is_dir() else ():
        rel = path.relative_to(dest).as_posix()
        _asset_target(dest, rel, probe=probe)
        paths.add(rel)
    return paths


def _prepare_asset_type(path: Path, directory: bool, root: Path) -> None:
    if path.exists() and path.is_dir() != directory:
        _delete_asset_entry(path, root)


def _remove_asset_type_conflicts(dest: Path, new: dict) -> None:
    for rel, meta in new.items():
        _prepare_asset_type(_asset_target(dest, rel), meta[0] == "d", dest)


def _copy_asset_delta(
    src: Path, dest: Path, new: dict, changes: dict[str, str], stale: set[str],
) -> None:
    _check_wanted_asset_type(_check_asset_component(dest), dest)
    _prepare_asset_type(dest, True, dest.parent)
    dest.mkdir(parents=True, exist_ok=True)
    stale_roots = (rel for rel in stale if rel.rpartition("/")[0] not in stale)
    for rel in sorted(stale_roots):
        target = _asset_target(dest, rel)
        _delete_asset_entry(target, dest)
    _remove_asset_type_conflicts(dest, new)
    for rel, meta in new.items():
        if meta[0] != "d" and rel not in changes:
            continue
        target = _asset_target(dest, rel)
        if meta[0] == "d":
            target.mkdir(parents=True, exist_ok=True)
        elif changes.get(rel) == "times":
            update_asset_times(src / rel, target, meta)
        else:
            copy_asset_file(src / rel, target, expected=meta)


def _prune_missing_assets(ctx: AssetContext, dest: Path, cache: Optional[dict], before_mutation) -> None:
    exists = dest.exists()
    if not exists:
        logging.debug("Assets output already absent: %s", dest)
    if ctx.dry_run:
        if exists:
            logging.debug(f"[DRY RUN] Would remove stale assets output: {dest}")
        return
    if exists:
        if before_mutation is not None:
            before_mutation()
        _delete_asset_entry(dest, ctx.output_dir.resolve())
        logging.info(f"Removed stale assets output: {dest}")
    if cache is not None:
        cache.pop(_ASSET_CACHE_KEY, None)


def copy_assets(ctx: AssetContext, cache: Optional[dict] = None, *, before_mutation=None) -> None:
    """
    Mirror ``ctx.assets_dir`` into ``<output_dir>/assets``.
    If the source is missing, remove stale copied assets; honours dry-run.
    """
    apply = plan_asset_mirror(ctx, cache)
    if apply is not None:
        apply(before_mutation)


def plan_asset_mirror(ctx, cache):
    probe = memoize(_check_asset_component)
    dest = admit_output(ctx, _asset_target(ctx.output_dir, "assets", wanted=True, probe=probe)).path
    destination_paths = _asset_destination_paths(dest, probe)
    try:
        ctx.assets_dir.lstat()
    except FileNotFoundError:
        logging.debug("Missing assets source %s, planning to prune stale output at %s", ctx.assets_dir, dest)
        return partial(_prune_missing_assets, ctx, dest, cache)
    return _plan_existing_assets(ctx, cache, dest, destination_paths, probe)


def _preflight_assets(dest, manifest, previous, probe):
    for rel in manifest:
        _asset_target(dest, rel, wanted=True, probe=probe)
    for rel in previous:
        if rel not in manifest:
            _asset_target(dest, rel, probe=probe)


def _plan_existing_assets(ctx, cache, dest, destination_paths, probe):
    assert_disjoint_trees(ctx.assets_dir, dest)
    manifest = _asset_manifest(ctx.assets_dir)
    entry = _validated_asset_cache_entry(cache)
    old_manifest = (entry or {}).get("manifest", {})
    _preflight_assets(dest, manifest, old_manifest, probe)
    destination_paths.difference_update(manifest)
    stale = destination_paths

    if ctx.dry_run:
        logging.debug(f"[DRY RUN] Would copy assets: {ctx.assets_dir} -> {dest}")
        return None

    changes = dict.fromkeys(manifest, "copy") if ctx.force else _asset_output_changes(dest, manifest)
    if not stale and dest.is_dir() and _assets_unchanged(entry, manifest, ctx, changes):
        logging.debug("Skipping unchanged assets")
        return None

    return partial(_apply_asset_delta, ctx, cache, dest, entry, manifest, changes, stale)


def _apply_asset_delta(ctx, cache, dest, entry, manifest, changes, stale, before_mutation):
    if before_mutation is not None:
        before_mutation()
    _copy_asset_delta(ctx.assets_dir, dest, manifest, changes, stale)
    _save_asset_manifest(cache, entry, manifest)
    logging.info(f"Copied assets: {ctx.assets_dir} -> {dest}")



def _delete_asset_entry(path: Path, root: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)
    remove_empty_parents(path, root)
