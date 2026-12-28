"""Route changes remove only selected owned obstructions, including on recovery."""
import logging
import os
import random
from pathlib import Path
from typing import NamedTuple

import pytest

from dataclasses import replace

from articulous.cli import build_request, parse_cli_args
from articulous.config import apply_cli_overrides, load_or_create_config
from articulous.migrations import OutputMigrations
from articulous.output_admission import admit_output
from articulous.ownership import journal_ownership, load_ownership, ownership_path
from articulous.pipeline import run_build


def _configuration(root, sections):
    cli = build_request(parse_cli_args(["--only", sections]))
    config = load_or_create_config(root / "config.json")
    apply_cli_overrides(config, cli, root)
    return cli, config


@pytest.mark.parametrize("section,filename", [("rss", "rss.xml"), ("search", "search.json")])
def test_owned_routes_migrate_both_directions(site_root, caplog, section, filename):
    cli, config = _configuration(site_root, section)
    output = site_root / "output"
    run_build(cli, config, site_root)
    leaf = output / filename
    original = leaf.read_bytes()
    for route in (f"/{filename}/nested/{filename}", f"/{filename}"):
        config["urls"][section] = route
        cli = replace(cli, dry_run=True)
        journal = ownership_path(output).read_bytes()
        with caplog.at_level(logging.INFO):
            run_build(cli, config, site_root)
        assert "Would remove obsolete route obstruction" in caplog.text
        assert leaf.read_bytes() == original
        assert ownership_path(output).read_bytes() == journal
        cli = replace(cli, dry_run=False)
        run_build(cli, config, site_root)
        leaf = output / route.lstrip("/")
        original = leaf.read_bytes()
        assert original
        assert load_ownership(output).paths == {route.lstrip("/"): section}
        before = leaf.stat().st_mtime_ns
        run_build(cli, config, site_root)
        assert leaf.stat().st_mtime_ns == before


def _obstruction(path, kind):
    makers = {
        "file": lambda: path.write_bytes(b"keep"),
        "fifo": lambda: os.mkfifo(path),
        "directory": lambda: path.mkdir(),
        "symlink": lambda: path.symlink_to("missing"),
    }
    makers[kind]()


@pytest.mark.parametrize("seed", [2026, 0xC0FFEE])
def test_migration_rejects_unsafe_obstructions_fuzz(tmp_path, seed):
    cases = [(kind, owner) for kind in ("file", "fifo", "directory", "symlink")
             for owner in ("unowned", "retained", "selected")]
    rng = random.Random(seed)
    rng.shuffle(cases)
    for index, (kind, owner) in enumerate(cases):
        root = tmp_path / str(index)
        root.mkdir()
        entry = root / "old.xml"
        _obstruction(entry, kind)
        old = {} if owner == "unowned" else {"old.xml": "rss"}
        retained = old if owner == "retained" else {}
        plan = OutputMigrations(root, old, retained)
        target = entry / Path(*(["nested"] * rng.randint(0, 4))) / "feed.xml"
        _check_obstruction(plan, target, kind, owner)
        assert entry.lstat()


class MigrationContext(NamedTuple):
    output_dir: Path
    output_migrations: OutputMigrations


def _requires_rebuild(plan, target):
    ctx = MigrationContext(output_dir=plan.root, output_migrations=plan)
    admitted = admit_output(ctx, target)
    return plan.admitted_requires_rebuild(admitted.path)


def test_migration_admission_rejects_direct_target_symlink(tmp_path):
    target = tmp_path / "feed"
    target.symlink_to(tmp_path / "absent")
    with pytest.raises(ValueError, match="symlink"):
        _requires_rebuild(OutputMigrations(tmp_path, {}, {}), target)


def _check_obstruction(plan, target, kind, owner):
    if kind == "directory":
        assert not _requires_rebuild(plan, target)
    elif kind == "file" and owner == "selected":
        assert _requires_rebuild(plan, target)
        assert len(plan.removals()) == 1
    else:
        with pytest.raises((ValueError, OSError)):
            _requires_rebuild(plan, target)


@pytest.mark.parametrize("kind", ["file", "fifo", "directory", "symlink"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_directory_migration_preserves_unowned_entries(site_root, kind, dry_run):
    cli, config = _configuration(site_root, "rss")
    config["urls"]["rss"] = "/feed.xml/old.xml"
    run_build(cli, config, site_root)
    directory = site_root / "output/feed.xml"
    extra = directory / "manual"
    _obstruction(extra, kind)
    owned = directory / "old.xml"
    before = owned.read_bytes()
    config["urls"]["rss"] = "/feed.xml"
    cli = replace(cli, dry_run=dry_run)
    with pytest.raises(ValueError, match="unowned|symlink"):
        run_build(cli, config, site_root)
    assert owned.read_bytes() == before
    assert extra.lstat()
    assert not load_ownership(site_root / "output").pending


@pytest.mark.parametrize("reverse", [False, True])
def test_migration_failure_recovers_with_full_build(site_root, monkeypatch, reverse):
    cli, config = _configuration(site_root, "rss")
    routes = ["/rss.xml", "/rss.xml/nested/feed.xml"]
    if reverse:
        routes.reverse()
    config["urls"]["rss"] = routes[0]
    run_build(cli, config, site_root)
    config["urls"]["rss"] = routes[1]
    with monkeypatch.context() as patch:
        patch.setattr("articulous.pipeline._run_plan", _fail_publication)
        with pytest.raises(OSError, match="interrupted"):
            run_build(cli, config, site_root)
    assert load_ownership(site_root / "output").pending
    with pytest.raises(ValueError, match="full recovery"):
        run_build(cli, config, site_root)
    cli = replace(cli, only_sections=[])
    run_build(cli, config, site_root)
    assert (site_root / "output" / routes[1].lstrip("/")).is_file()
    assert not load_ownership(site_root / "output").pending


def _fail_publication(*_args):
    raise OSError("interrupted publication")


def test_migration_indexes_prior_descendants_only_for_conflicting_routes(tmp_path):
    previous = {"other/file": "rss", "feed": "rss", "feed-more/file": "rss", "last": "rss"}
    for name in ("early", "middle"):
        previous[name] = previous[name + "/file"] = "rss"
    plan = OutputMigrations(tmp_path, previous, {})
    assert not _requires_rebuild(plan, tmp_path / "absent")
    assert plan._previous_paths is None
    expected = []
    for name in ("other", "early", "middle"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "file").write_bytes(b"owned")
        expected.append(directory / "file")
        assert _requires_rebuild(plan, directory)
    index = plan._previous_paths
    assert index is not None
    for name in ("feed", "last"):
        (tmp_path / name).mkdir()
        with pytest.raises(ValueError, match="regular file"):
            _requires_rebuild(plan, tmp_path / name)
    assert plan.removals() == sorted(expected)
    assert plan._previous_paths is index
    plan.finish_planning()
    assert plan._previous_paths is None


@pytest.mark.parametrize("stage", ["admission", "removals"])
def test_migration_rechecks_nested_symlinks_each_pass(tmp_path, stage):
    directory = tmp_path / "feed"
    nested = directory / "nested"
    nested.mkdir(parents=True)
    old = nested / "old.xml"
    old.write_bytes(b"keep")
    plan = OutputMigrations(tmp_path, {"feed/nested/old.xml": "rss"}, {})
    if stage == "removals":
        assert _requires_rebuild(plan, directory)
    moved = tmp_path / "moved"
    nested.rename(moved)
    nested.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        if stage == "admission":
            _requires_rebuild(plan, directory)
        else:
            plan.removals()
    assert old.read_bytes() == b"keep"


def test_migration_revalidates_before_removal(tmp_path):
    directory = tmp_path / "feed"
    directory.mkdir()
    old = directory / "old.xml"
    old.write_bytes(b"keep")
    plan = OutputMigrations(tmp_path, {"feed/old.xml": "rss"}, {})
    assert _requires_rebuild(plan, directory)
    (directory / "manual").write_bytes(b"manual")
    with pytest.raises(ValueError, match="unowned"):
        plan.removals()
    assert old.read_bytes() == b"keep"


@pytest.mark.parametrize("reverse", [False, True])
def test_interrupted_migration_can_revert_routes(site_root, monkeypatch, reverse):
    import articulous.pipeline as pipeline

    cli, config = _configuration(site_root, "rss")
    routes = ["/rss.xml", "/rss.xml/nested/feed.xml"]
    if reverse:
        routes.reverse()
    config["urls"]["rss"] = routes[0]
    run_build(cli, config, site_root)
    config["urls"]["rss"] = routes[1]
    real_run = pipeline._run_plan

    def publish_then_fail(*args):
        real_run(*args)
        _fail_publication()

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_run_plan", publish_then_fail)
        with pytest.raises(OSError, match="interrupted"):
            run_build(cli, config, site_root)
    config["urls"]["rss"] = routes[0]
    cli = replace(cli, only_sections=[])
    run_build(cli, config, site_root)
    assert (site_root / "output" / routes[0].lstrip("/")).is_file()
    assert not load_ownership(site_root / "output").pending


def test_asset_preflight_leaves_ownership_and_route_obstruction_unchanged(site_root):
    cli, config = _configuration(site_root, "rss")
    run_build(cli, config, site_root)
    output = site_root / "output"
    old = output / "rss.xml"
    before = old.read_bytes()
    ownership = ownership_path(output).read_bytes()
    (output / "assets" / "invalid").symlink_to("missing")
    config["urls"]["rss"] = "/rss.xml/nested/feed.xml"
    cli = replace(cli, force_full_build=True)

    with pytest.raises(ValueError, match="Asset destination contains a symlink"):
        run_build(cli, config, site_root)

    assert old.read_bytes() == before
    assert ownership_path(output).read_bytes() == ownership
    assert not load_ownership(output).pending


@pytest.mark.parametrize("stage", ["admission", "removals"])
def test_migration_propagates_partial_walk_failure(tmp_path, monkeypatch, stage):
    root = tmp_path / "feed"
    root.mkdir()
    original = root / "old.xml"
    original.write_bytes(b"keep")
    other = root / "other.xml"
    other.write_bytes(b"keep this too")
    plan = OutputMigrations(tmp_path, {"feed/old.xml": "rss", "feed/other.xml": "rss"}, {})
    if stage == "removals":
        assert _requires_rebuild(plan, root)

    def interrupted(path):
        assert path == root
        yield original
        raise OSError("directory read interrupted")

    monkeypatch.setattr("articulous.migrations.tree_entries", interrupted)
    with pytest.raises(OSError, match="directory read interrupted"):
        if stage == "admission":
            _requires_rebuild(plan, root)
        else:
            plan.removals()
    assert original.read_bytes() == b"keep"
    assert other.read_bytes() == b"keep this too"


@pytest.mark.parametrize("reverse", [False, True])
def test_review31_090_failed_removal_check_leaves_build_uninterrupted(site_root, monkeypatch, reverse):
    cli, config = _configuration(site_root, "rss")
    routes = ["/rss.xml", "/rss.xml/nested/feed.xml"]
    if reverse:
        routes.reverse()
    config["urls"]["rss"] = routes[0]
    run_build(cli, config, site_root)
    output = site_root / "output"
    old = output / routes[0].lstrip("/")
    before = old.read_bytes()
    ownership = ownership_path(output).read_bytes()
    config["urls"]["rss"] = routes[1]
    removals = OutputMigrations.removals

    def interrupted(plan):
        with monkeypatch.context() as patch:
            patch.setattr(plan, "_obstructions", _fail_publication)
            return removals(plan)

    with monkeypatch.context() as patch:
        patch.setattr(OutputMigrations, "removals", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            run_build(cli, config, site_root)

    assert old.read_bytes() == before
    assert ownership_path(output).read_bytes() == ownership
    assert not load_ownership(output).pending
    run_build(cli, config, site_root)
    assert (output / routes[1].lstrip("/")).read_bytes()


def test_review31_090_removal_repeats_checks_after_journaling(site_root, monkeypatch):
    cli, config = _configuration(site_root, "rss")
    config["urls"]["rss"] = "/feed.xml/old.xml"
    run_build(cli, config, site_root)
    output = site_root / "output"
    old = output / "feed.xml/old.xml"
    before = old.read_bytes()
    config["urls"]["rss"] = "/feed.xml"

    def journal_then_add_file(*args, **kwargs):
        journal_ownership(*args, **kwargs)
        (output / "feed.xml/manual").write_bytes(b"manual")

    monkeypatch.setattr("articulous.incremental_outputs.journal_ownership", journal_then_add_file)
    with pytest.raises(ValueError, match="unowned"):
        run_build(cli, config, site_root)
    assert old.read_bytes() == before
    assert (output / "feed.xml/manual").read_bytes() == b"manual"


def test_shared_directory_coverage_stops_at_migration_root(tmp_path, monkeypatch):
    from articulous.migrations import _covered_directories

    root = tmp_path / 'old'
    directory = root.joinpath(*['child'] * 25)
    files = [directory / str(i) for i in range(1000)]
    visited = []
    original = Path.parent

    def track(path):
        visited.append(path)
        return original.__get__(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'parent', property(track))
        covered = _covered_directories(files, root)
    assert root in covered
    assert len(covered) == 26
    assert len(visited) == len(files) + 25
