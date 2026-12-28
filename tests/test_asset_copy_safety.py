"""Asset copies reject unsafe paths at the actual I/O boundary."""
import errno
import os
import random
import stat
from pathlib import Path

import pytest

from dataclasses import replace

from articulous.cli import build_request, parse_cli_args
from articulous.config import apply_cli_overrides, load_or_create_config
from articulous.filesystem import copy_asset_file
from articulous.pipeline import run_build


def _replace(path, victim, kind):
    path.unlink(missing_ok=True)
    makers = {"symlink": lambda: path.symlink_to(victim),
              "hardlink": lambda: path.hardlink_to(victim),
              "fifo": lambda: os.mkfifo(path), "directory": path.mkdir}
    makers[kind]()


@pytest.mark.parametrize("seed", [2026, 0xC0FFEE])
def test_fuzz_copy_source_swaps_after_hashing(site_root, monkeypatch, seed):
    cli = build_request(parse_cli_args([]))
    config = load_or_create_config(site_root / "config.json")
    apply_cli_overrides(config, cli, site_root)
    victim = site_root.parent / "private.txt"
    victim.write_text("private content")
    kinds = ["symlink", "fifo", "directory"]
    random.Random(seed).shuffle(kinds)
    for kind in kinds:
        with monkeypatch.context() as patch:
            patch.setattr("articulous.asset_mirror.copy_asset_file", _swapped_copy(victim, kind))
            with pytest.raises((ValueError, OSError)):
                run_build(cli, config, site_root)
        source = site_root / "assets/style.css"
        _remove_entry(source)
        source.write_text("asset")
        assert victim.read_text() == "private content"
        assert not (site_root / "output/assets/style.css").exists()


def _swapped_copy(victim, kind):
    def copy(source, destination, *, expected=None):
        _replace(source, victim, kind)
        copy_asset_file(source, destination, expected=expected)
    return copy


def _remove_entry(path):
    if path.is_dir() and not path.is_symlink():
        path.rmdir()
    else:
        path.unlink()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "directory"])
def test_destination_swapped_during_copy_preserves_victim(tmp_path, monkeypatch, kind):
    source, destination, victim = (tmp_path / name for name in ("source", "dest", "manual"))
    source.write_text("asset")
    victim.write_text("keep")
    from articulous.filesystem import _copy_asset_contents

    def swap(input_file, output, size):
        _replace(destination, victim, kind)
        _copy_asset_contents(input_file, output, size)

    monkeypatch.setattr("articulous.filesystem._copy_asset_contents", swap)
    with pytest.raises((OSError, ValueError)):
        copy_asset_file(source, destination)
    assert victim.read_text() == "keep"


@pytest.mark.parametrize("role", ["source", "destination"])
def test_copy_rejects_symlinked_ancestors(tmp_path, role):
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "file").write_text("keep")
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    source = alias / "file" if role == "source" else actual / "file"
    destination = alias / "file" if role == "destination" else tmp_path / "copied"
    with pytest.raises((OSError, ValueError)):
        copy_asset_file(source, destination)
    assert (actual / "file").read_text() == "keep"


@pytest.mark.parametrize("existing", [False, True])
def test_copy_preserves_content_permissions_and_times(tmp_path, existing):
    source, destination = tmp_path / "source", tmp_path / "new/asset"
    source.write_bytes(b"asset\x00data")
    source.chmod(0o640)
    os.utime(source, ns=(1234567890000000000, 1234567890000000000))
    if existing:
        destination.parent.mkdir()
        destination.write_text("previous")
    copy_asset_file(source, destination)
    assert destination.read_bytes() == source.read_bytes()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o640
    assert destination.stat().st_mtime_ns == source.stat().st_mtime_ns


def test_source_ancestor_swapped_while_opening_is_rejected(tmp_path, monkeypatch):
    parent = tmp_path / "source"
    parent.mkdir()
    (parent / "file").write_text("asset")
    victim = tmp_path / "manual"
    victim.mkdir()
    (victim / "file").write_text("keep")
    original = os.open
    def swap(path, flags, *args, **kwargs):
        if Path(path).name == "source":
            parent.rename(tmp_path / "moved")
            parent.symlink_to(victim, target_is_directory=True)
        return original(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(OSError):
        copy_asset_file(parent / "file", tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_same_size_source_change_after_manifest_preserves_installed_asset(site_root, monkeypatch):
    from articulous import asset_mirror

    cli = build_request(parse_cli_args([]))
    config = load_or_create_config(site_root / "config.json")
    apply_cli_overrides(config, cli, site_root)
    run_build(cli, config, site_root)
    source = site_root / "assets/style.css"
    target = site_root / "output/assets/style.css"
    before = target.read_bytes()
    source.write_bytes(b"new")
    before_cache = (site_root / ".build-cache.json").read_bytes()
    manifest = asset_mirror._asset_manifest

    def change_after_admission(root):
        result = manifest(root)
        state = source.stat()
        source.write_bytes(b"bad")
        os.utime(source, ns=(state.st_atime_ns, state.st_mtime_ns))
        return result

    monkeypatch.setattr(asset_mirror, "_asset_manifest", change_after_admission)
    with pytest.raises(ValueError, match="Asset source changed after planning"):
        run_build(cli, config, site_root)
    assert target.read_bytes() == before
    assert (site_root / ".build-cache.json").read_bytes() == before_cache


def test_source_replaced_during_copy_preserves_installed_asset(tmp_path, monkeypatch):
    from articulous.filesystem import _copy_asset_contents

    source, destination, replacement = (tmp_path / name for name in ("source", "dest", "replacement"))
    source.write_bytes(b"old")
    replacement.write_bytes(b"new")
    destination.write_bytes(b"keep")
    def replace_source(input_file, output, size):
        replacement.replace(source)
        _copy_asset_contents(input_file, output, size)

    monkeypatch.setattr("articulous.filesystem._copy_asset_contents", replace_source)
    with pytest.raises(ValueError, match="Asset source changed during copying"):
        copy_asset_file(source, destination)
    assert destination.read_bytes() == b"keep"


@pytest.mark.parametrize("side", ["source", "destination"])
def test_timestamp_only_asset_change_keeps_destination_inode(site_root, side):
    cli = build_request(parse_cli_args([]))
    config = load_or_create_config(site_root / "config.json")
    apply_cli_overrides(config, cli, site_root)
    run_build(cli, config, site_root)
    source = site_root / "assets/style.css"
    target = site_root / "output/assets/style.css"
    data = target.read_bytes()
    before = target.stat()
    timestamp = before.st_mtime_ns + 10_000_000_000
    changed = source if side == "source" else target
    os.utime(changed, ns=(before.st_atime_ns, timestamp))
    run_build(cli, config, site_root)
    assert target.stat().st_ino == before.st_ino
    assert target.stat().st_mtime_ns == source.stat().st_mtime_ns
    assert target.read_bytes() == data

    cli = replace(cli, force_full_build=True)
    run_build(cli, config, site_root)
    assert target.stat().st_ino != before.st_ino


@pytest.mark.parametrize("changed", ["missing", "content"])
def test_timestamp_update_rejects_replaced_or_changed_destination(tmp_path, monkeypatch, changed):
    import hashlib
    from articulous.filesystem import update_asset_times

    source, destination = tmp_path / "source", tmp_path / "dest"
    source.write_bytes(b"old")
    destination.write_bytes(b"new")
    state = destination.stat()
    approved = hashlib.sha256(b"old").hexdigest()
    expected = ["f", state.st_size, 0, approved, stat.S_IMODE(state.st_mode)]
    real_digest = hashlib.file_digest

    def digest_then_remove(target, algorithm):
        digest = real_digest(target, algorithm)
        destination.unlink()
        return digest

    if changed == "missing":
        monkeypatch.setattr(hashlib, "file_digest", digest_then_remove)
    with pytest.raises(ValueError, match="destination changed before updating times"):
        update_asset_times(source, destination, expected)
    if changed == "content":
        assert destination.stat().st_mtime_ns == state.st_mtime_ns


@pytest.mark.parametrize("fallback", [None, "unsupported", "early_eof", "unavailable", "io_error"])
def test_descriptor_copy_handles_short_transfers_and_fallback(tmp_path, monkeypatch, fallback):
    source, destination = tmp_path / "source", tmp_path / "dest"
    payload = b"abc" * 7
    source.write_bytes(payload)
    destination.write_bytes(b"keep")
    calls = []

    def transfer(src, dst, size):
        calls.append(size)
        return _simulate_range_transfer(fallback, calls, src, dst, size)

    if fallback == "unavailable":
        monkeypatch.delattr(os, "copy_file_range", raising=False)
    else:
        monkeypatch.setattr(os, "copy_file_range", transfer, raising=False)

    if fallback == "io_error":
        with pytest.raises(OSError, match="copy failed"):
            copy_asset_file(source, destination)
        assert destination.read_bytes() == b"keep"
    else:
        copy_asset_file(source, destination)
        assert destination.read_bytes() == payload
    if fallback is None:
        assert calls == list(range(len(payload), 0, -3))


def _simulate_range_transfer(fallback, calls, src, dst, size):
    if len(calls) > 1:
        if fallback == "early_eof":
            return 0
        if fallback == "unsupported":
            raise OSError(errno.EXDEV, "not on same filesystem")
        if fallback == "io_error":
            raise OSError(errno.EIO, "copy failed")
    return os.write(dst, os.read(src, min(3, size)))
