"""Generated writes use their original inode across path replacements."""
import os
import random

import pytest

from articulous.filesystem import StagedOutput, atomic_output


def _replace_stage(path, victim, kind):
    path.unlink()
    makers = {"symlink": lambda: path.symlink_to(victim),
              "hardlink": lambda: path.hardlink_to(victim),
              "fifo": lambda: os.mkfifo(path),
              "regular": lambda: path.write_text("replacement")}
    makers[kind]()


@pytest.mark.parametrize("seed", [2026, 0xC0FFEE])
def test_fuzz_staging_swaps_preserve_external_files(tmp_path, seed):
    kinds = ["symlink", "hardlink", "fifo", "regular"]
    random.Random(seed).shuffle(kinds)
    victim = tmp_path / "manual"
    victim.write_text("keep")
    for kind in kinds:
        target = tmp_path / "page"
        with pytest.raises(ValueError, match="staging file changed"):
            with atomic_output(target, generated=True) as staged:
                assert isinstance(staged, StagedOutput)
                _replace_stage(staged.path, victim, kind)
                staged.write_bytes(b"rendered")
        assert victim.read_text() == "keep"
        assert not target.exists()


@pytest.mark.parametrize("linked", [False, True])
def test_directory_swap_before_write_preserves_replacement(tmp_path, linked):
    output = tmp_path / "output"
    output.mkdir()
    moved = tmp_path / "moved"
    manual = tmp_path / "manual" if linked else output
    victim = None
    with pytest.raises(ValueError, match="symlink|directory changed"):
        with atomic_output(output / "page", generated=True) as staged:
            output.rename(moved)
            manual.mkdir()
            if linked:
                output.symlink_to(manual, target_is_directory=True)
            victim = manual / staged.name
            victim.write_text("keep")
            staged.write_text("rendered")
    assert victim is not None
    assert victim.read_text() == "keep"
    assert list(moved.iterdir()) == []


def test_descriptor_output_roundtrip_and_invalid_modes(tmp_path):
    target = tmp_path / "page"
    with atomic_output(target, generated=True) as staged:
        with pytest.raises(ValueError, match="only w and wb"):
            staged.open("r")
        staged.write_bytes(b"long prior content")
        staged.write_text("café")
    assert target.read_text() == "café"


def test_traversal_transfers_child_before_parent_close(tmp_path, monkeypatch):
    from articulous.filesystem import _directory_handle

    closed = []
    close = os.close

    def close_once(fd):
        assert fd not in closed
        close(fd)
        closed.append(fd)
        if len(closed) == 1:
            raise OSError("released parent")

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", close_once)
        with pytest.raises(OSError, match="released parent"), _directory_handle(tmp_path):
            pytest.fail("traversal should stop")
    assert len(closed) == 2


def _raise_after_close(monkeypatch, descriptor):
    close = os.close

    def close_with_error(fd):
        close(fd)
        if fd == descriptor:
            raise OSError("close failed")

    monkeypatch.setattr(os, "close", close_with_error)


def test_failed_render_and_close_retire_temporary_name(tmp_path, monkeypatch):
    target = tmp_path / 'page'
    target.write_bytes(b'old')
    with pytest.raises(OSError, match='close failed') as failure:
        with atomic_output(target, generated=True) as staged:
            assert isinstance(staged, StagedOutput)
            _raise_after_close(monkeypatch, staged.fd)
            raise RuntimeError('failed render')
    assert isinstance(failure.value.__context__, RuntimeError)
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b'old'


def test_installed_output_survives_cleanup_error(tmp_path, monkeypatch, caplog):
    target = tmp_path / 'page'
    target.write_bytes(b'old')
    with atomic_output(target, generated=True) as staged:
        staged.write_bytes(b'new')
        assert isinstance(staged, StagedOutput)
        _raise_after_close(monkeypatch, staged.fd)
    assert target.read_bytes() == b'new'
    assert 'output cleanup failed' in caplog.text


def test_invalid_stream_arguments_leave_staged_bytes_and_descriptors_intact(tmp_path, monkeypatch):
    target = tmp_path / 'page'
    duplicate = os.dup
    descriptors = []

    def track(fd):
        descriptors.append(duplicate(fd))
        return descriptors[-1]

    with atomic_output(target, generated=True) as staged:
        staged.write_bytes(b'preserved')
        monkeypatch.setattr(os, 'dup', track)
        for i in range(10):
            with pytest.raises(ValueError):
                staged.open('wb', encoding='utf-8')
            with pytest.raises(LookupError):
                staged.open('w', encoding=f'unknown-{i}')
        for descriptor in descriptors:
            with pytest.raises(OSError):
                os.fstat(descriptor)
    assert target.read_bytes() == b'preserved'


def test_failed_truncation_closes_staged_stream(tmp_path, monkeypatch):
    from unittest.mock import Mock

    target = tmp_path / 'page'
    with atomic_output(target, generated=True) as staged:
        assert isinstance(staged, StagedOutput)
        with monkeypatch.context() as patch:
            patch.setattr(os, 'ftruncate', Mock(side_effect=OSError('truncate')))
            with pytest.raises(OSError, match='truncate'):
                staged.open()
        staged.write_bytes(b'complete')
    assert target.read_bytes() == b'complete'
