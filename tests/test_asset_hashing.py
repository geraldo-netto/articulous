"""Asset type changes must fail instead of blocking fingerprint reads."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from articulous.runtime import file_hash


def test_file_hash_rejects_symlink_aliases(tmp_path):
    target = tmp_path / "target"
    target.write_text("data")
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    with pytest.raises(OSError):
        file_hash(alias)


def test_asset_replaced_by_fifo_before_hashing_fails_promptly(site_root):
    script = '''
from pathlib import Path
import os
import articulous.pipeline as pipeline
from articulous import asset_mirror
from articulous.cli import build_request, parse_cli_args
from articulous.config import apply_cli_overrides, load_or_create_config
root = Path.cwd()
cli = build_request(parse_cli_args([]))
config = load_or_create_config(root / "config.json")
apply_cli_overrides(config, cli, root)
ctx = pipeline.build_ctx_from_config(config, False)
original_hash = asset_mirror.file_hash
def change_before_hash(path):
    path.unlink()
    os.mkfifo(path)
    return original_hash(path)
asset_mirror.file_hash = change_before_hash
asset_mirror.copy_assets(ctx, {})
'''
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    result = subprocess.run([sys.executable, "-c", script], cwd=site_root, env=environment,
                            capture_output=True, timeout=5)
    assert result.returncode != 0
    assert b"must be a regular file" in result.stderr
    assert not (site_root / "output/assets").exists()


def test_audit1121_22_asset_target_reads_each_component_once(tmp_path, monkeypatch):
    from articulous.asset_mirror import _asset_target
    folder = tmp_path / 'icons'
    folder.mkdir()
    target = folder / 'symbol.png'
    target.touch()
    probes = []
    def count(operation):
        def observed(path, *args, **kwargs):
            probes.append(Path(path))
            return operation(path, *args, **kwargs)
        return observed
    with monkeypatch.context() as monitor:
        monitor.setattr(os, 'stat', count(os.stat))
        monitor.setattr(os, 'lstat', count(os.lstat))
        assert _asset_target(tmp_path, 'icons/symbol.png') == target
    assert sorted(probes) == sorted([tmp_path, folder, target])
