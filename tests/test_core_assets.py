"""Asset mirror diagnostics and incremental work."""
import logging
from types import SimpleNamespace

from articulous import asset_mirror, builds


def test_missing_source_prune_diagnostics(tmp_path, caplog):
    ctx = SimpleNamespace(assets_dir=tmp_path / 'src', output_dir=tmp_path / 'out',
                          output_migrations=None, dry_run=True)
    dest = ctx.output_dir / 'assets'
    dest.mkdir(parents=True)
    cache = {'assets': {}}
    caplog.set_level(logging.DEBUG)
    asset_mirror.copy_assets(ctx, cache)
    assert 'Would remove stale assets' in caplog.text and dest.exists() and cache
    ctx.dry_run = False
    asset_mirror.copy_assets(ctx, cache)
    assert 'Removed stale assets' in caplog.text and not dest.exists() and not cache
    asset_mirror.copy_assets(ctx, cache)
    assert 'Assets output already absent' in caplog.text


def test_missing_source_stage_diagnostics(site_root, seo_config, caplog):
    (site_root / 'assets').rename(site_root / 'archived')
    caplog.set_level(logging.DEBUG)
    builds.check_build(*seo_config, site_root)
    assert 'planning to prune' in caplog.text
    assert 'Assets output already absent' in caplog.text


def test_preflight_validates_shared_paths_once_as_wanted(tmp_path, monkeypatch):
    visits = []

    def observed(dest, rel, *, wanted=False, probe):
        visits.append((rel, wanted))

    monkeypatch.setattr(asset_mirror, '_asset_target', observed)
    asset_mirror._preflight_assets(tmp_path, {'same': [], 'added': []}, {'same': [], 'old': []}, None)
    assert visits == [('same', True), ('added', True), ('old', False)]
