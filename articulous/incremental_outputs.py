"""Retain unselected routes and apply incremental output mutations."""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from .asset_mirror import AssetContext, plan_asset_mirror
from .build_inputs import selected_output_key
from .composition_contracts import Route
from .filesystem import remove_empty_parents
from .output_admission import OutputContext
from .ownership import Ownership, journal_ownership, ownership_path
from .sections import SECTION_NAMES


class _PathIndex(Protocol):
    def overlaps_path(self, relpath: str) -> bool:
        ...


def can_prune_outputs(cli) -> bool:
    return not (cli.only_sections or cli.only_langs or cli.only_slugs)


def extra_output_keys(ctx):
    return {page.route.key for page in ctx.extra_pages} | {
        'artifact:' + artifact.output_path for artifact in ctx.extra_artifacts
    }


def retained_outputs(cli, old_manifest: dict, extra_keys=()) -> dict:
    return {} if can_prune_outputs(cli) else {
        path: key for path, key in old_manifest.items()
        if key not in extra_keys and not selected_output_key(key, cli)
    }


def validate_retained_outputs(ctx: OutputContext, retained, current_manifest) -> set[Path] | None:
    if not retained:
        return None
    root = ctx.output_dir.resolve()
    checked: set[Path] = set()
    for relpath in retained:
        current_manifest.reserve_path(relpath)
    for relpath in chain(retained, current_manifest.values()):
        _manifest_target(root, relpath, checked)
    return checked


def next_output_paths(old_manifest, current_manifest, retained):
    retained.update((path, key) for key, path in current_manifest.items())
    return old_manifest if old_manifest == retained else retained


@dataclass(frozen=True)
class OutputUpdate:
    previous_generation: str | None
    previous_translations: dict
    paths: OutputPaths
    routes: Mapping[str, Route]
    planned: Collection[str]
    unchanged_file: list[int] | None


def _require_manifest_parent(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"Manifest output ancestor is a symlink: {path}")


def _manifest_target(root: Path, relpath: str, checked: set[Path] | None = None) -> Path:
    rel = Path(relpath)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Manifest output path must be relative without traversal: {relpath}")
    for parent in rel.parents:
        if checked is not None and parent in checked:
            break
        _require_manifest_parent(root / parent)
        if checked is not None:
            checked.add(parent)
    return root / rel


def _delete_output_file(path: Path, root: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        raise ValueError(f"Owned output file became a directory; refusing deletion: {path}")
    try:
        path.unlink(missing_ok=True)
    except NotADirectoryError:
        return
    remove_empty_parents(path, root)


class OutputPaths:
    def __init__(self, previous: dict, current: dict, manifest: _PathIndex):
        self.current = current
        self.stale: list[str] = []
        self.retired_keys: set[str] = set()
        if previous is not current:
            self.stale = sorted(path for path in previous
                                if path not in current and not manifest.overlaps_path(path))
            self.retired_keys = set(previous.values())
            self.retired_keys.difference_update(current.values())

    def prune(self, ctx: OutputContext, cache: dict, checked_parents: set[Path] | None = None) -> None:
        root = ctx.output_dir.resolve()
        _validate_current_parents(root, self.current, checked_parents)
        if self.stale:
            _remove_stale_paths(root, self.stale)
        for key in self.retired_keys:
            cache.pop(key, None)


def _validate_current_parents(root: Path, manifest: dict, checked_parents) -> None:
    if checked_parents is not None:
        for parent in checked_parents:
            _require_manifest_parent(root / parent)
        return
    checked: set[Path] = set()
    for relpath in manifest:
        _manifest_target(root, relpath, checked)


def _remove_stale_paths(root: Path, stale_paths: list[str]) -> None:
    for relpath in stale_paths:
        try:
            target = _manifest_target(root, relpath)
        except ValueError as e:
            logging.warning(f"Skipping invalid output ownership entry: {e}")
        else:
            if not target.is_relative_to(root / "assets"):
                _delete_output_file(target, root)


def _remove_output_obstructions(ctx: AssetContext, before_mutation) -> None:
    assert ctx.output_migrations is not None
    for path in ctx.output_migrations.removals():
        logging.info(f"{'Would remove' if ctx.dry_run else 'Removing'} obsolete route obstruction: {path}")
        if not ctx.dry_run:
            before_mutation()
            _delete_output_file(path, ctx.output_dir.resolve())


def _ownership_will_change(ctx, ownership: Ownership, next_paths, routes, plan) -> bool:
    return (
        ownership.pending or any(plan.values()) or ownership.paths != next_paths
        or ownership.routes != routes or not ownership_path(ctx.output_dir).is_file()
        or not ctx.output_dir.is_dir()
    )


def prepare_outputs(ctx, cache, ownership, current_manifest, next_paths, plan) -> OutputUpdate:
    apply_assets = plan_asset_mirror(ctx, cache)
    pending = False
    routes = current_manifest.route_values()

    def start_journal():
        nonlocal pending
        if not pending:
            planned_paths = {path: key for key, path in current_manifest.items()}
            journal_ownership(ctx.output_dir, ownership.paths, planned_paths, routes=routes)
            pending = True

    # Reject unsafe removals before journaling; deletion repeats these checks.
    ctx.output_migrations.removals()
    if not ctx.dry_run and _ownership_will_change(ctx, ownership, next_paths, routes, plan):
        start_journal()
        cache['__generation__'] = uuid4().hex
    _remove_output_obstructions(ctx, start_journal)
    if apply_assets is not None:
        apply_assets(start_journal)
    if not ctx.dry_run:
        ctx.output_dir.mkdir(parents=True, exist_ok=True)

    ctx.output_migrations.finish_planning()
    planned = routes.keys() if len(routes) == len(current_manifest) else frozenset(current_manifest)
    unchanged = ownership.source_generation if not pending and cache['__generation__'] == ownership.generation else None
    return OutputUpdate(ownership.generation, ownership.translations, OutputPaths(ownership.paths, next_paths, current_manifest),
                        routes, planned, unchanged)


def retained_page_routes(cli, ownership, retained):
    if 'sitemap' not in (cli.only_sections or SECTION_NAMES):
        return ()
    return tuple(ownership.routes[key] for key in retained.values() if key.startswith('page:'))


def record_retained_routes(ownership, manifest, retained):
    for key in retained.values():
        manifest.record_route(ownership.routes[key])
