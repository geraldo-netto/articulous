"""Asset mirror diagnostics and incremental work."""
import logging

import pytest
from dataclasses import replace

from articulous import asset_mirror, builds
from articulous.pipeline import BuildCtx


def test_missing_source_prune_diagnostics(tmp_path, caplog):
    ctx = BuildCtx(tmp_path, tmp_path, tmp_path / "out", tmp_path / "src", dry_run=True)
    dest = ctx.output_dir / 'assets'
    dest.mkdir(parents=True)
    cache = {'assets': {}}
    caplog.set_level(logging.DEBUG)
    asset_mirror.copy_assets(ctx, cache)
    assert 'Would remove stale assets' in caplog.text and dest.exists() and cache
    ctx = replace(ctx, dry_run=False)
    asset_mirror.copy_assets(ctx, cache)
    assert 'Removed stale assets' in caplog.text and not dest.exists() and not cache
    asset_mirror.copy_assets(ctx, cache)
    assert 'Assets output already absent' in caplog.text


def test_missing_source_stage_diagnostics(site_root, seo_config, caplog):
    (site_root / 'assets').rename(site_root / 'archived')
    caplog.set_level(logging.DEBUG)
    builds.check_build(seo_config[0], seo_config[1], site_root)
    assert 'planning to prune' in caplog.text
    assert 'Assets output already absent' in caplog.text


def test_preflight_validates_shared_paths_once_as_wanted(tmp_path, monkeypatch):
    visits = []

    def observed(dest, rel, *, wanted=False, probe):
        visits.append((rel, wanted))

    monkeypatch.setattr(asset_mirror, '_asset_target', observed)
    asset_mirror._preflight_assets(tmp_path, {'same': [], 'added': []}, {'same': [], 'old': []}, None)
    assert visits == [('same', True), ('added', True), ('old', False)]


def test_asset_manifest_uses_deterministic_parent_first_order(tmp_path):
    for name in ('z', 'a/z', 'a-1', 'a/a'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert list(asset_mirror._asset_manifest(tmp_path)) == ['a', 'a-1', 'z', 'a/a', 'a/z']
    for name in ('z-invalid', 'b-invalid'):
        (tmp_path / name).symlink_to(tmp_path / 'z')
    with pytest.raises(ValueError, match='b-invalid'):
        asset_mirror._asset_manifest(tmp_path)


def test_copy_delta_only_rechecks_mutations(tmp_path, monkeypatch):
    src, dest = tmp_path / 'src', tmp_path / 'out'
    folder = src / 'a/b/c'
    folder.mkdir(parents=True)
    for n in range(100):
        (folder / str(n)).touch()
    manifest = asset_mirror._asset_manifest(src)
    asset_mirror._copy_asset_delta(src, dest, manifest, dict.fromkeys(manifest, 'copy'), set())
    (folder / '5').write_text('changed')
    target = asset_mirror._asset_target
    calls = []

    def observed(root, rel):
        calls.append(rel)
        return target(root, rel)

    monkeypatch.setattr(asset_mirror, '_asset_target', observed)
    asset_mirror._copy_asset_delta(src, dest, asset_mirror._asset_manifest(src), {'a/b/c/5': 'copy'}, set())
    assert calls == ['a/b/c/5']
    assert (dest / 'a/b/c/5').read_text() == 'changed'


def test_stale_tree_is_retired_at_its_topmost_entry(tmp_path, monkeypatch):
    src, dest = tmp_path / 'src', tmp_path / 'out'
    (dest / 'keep/gone/sub').mkdir(parents=True)
    (dest / 'keep/gone/sub/page').touch()
    (src / 'keep').mkdir(parents=True)
    manifest = asset_mirror._asset_manifest(src)
    deleted = []
    delete = asset_mirror._delete_asset_entry

    def observe(path):
        deleted.append(path)
        delete(path)

    monkeypatch.setattr(asset_mirror, '_delete_asset_entry', observe)
    stale = {'keep/gone', 'keep/gone/sub', 'keep/gone/sub/page'}
    asset_mirror._copy_asset_delta(src, dest, manifest, {}, stale)
    assert deleted == [dest / 'keep/gone']
    assert list((dest / 'keep').iterdir()) == []


def test_missing_source_validates_destination_without_inventory(tmp_path, monkeypatch):
    ctx = BuildCtx(tmp_path, tmp_path, tmp_path / 'out', tmp_path / 'src')
    dest = ctx.output_dir / 'assets'
    dest.mkdir(parents=True)
    (dest / 'manual').touch()
    (dest / 'alias').symlink_to(dest / 'manual')

    def unexpected(*_):
        pytest.fail('whole mirror removal needs no inventory')

    monkeypatch.setattr(asset_mirror, '_asset_destination_paths', unexpected)
    with pytest.raises(ValueError, match='symlink'):
        asset_mirror.copy_assets(ctx)
    assert (dest / 'manual').exists()
    (dest / 'alias').unlink()
    asset_mirror.copy_assets(ctx)
    assert not dest.exists()
