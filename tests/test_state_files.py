"""Regular-file requirements for configuration and build state."""
from contextlib import chdir
import json
import os
import socket
import stat

import pytest

from articulous.cli import main, setup_logging
from articulous.config import load_or_create_config
from articulous.filesystem import open_regular_file
from articulous.runtime import load_cache


def test_config_creation_preserves_symlinked_parent_support(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    config = load_or_create_config(alias / "new-config.json")
    assert json.loads((real / "new-config.json").read_text()) == config
    assert alias.is_symlink()


@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
def test_cli_preserves_configuration_inside_output(site_root, flags):
    config = (site_root / "config.json").read_bytes()
    output = site_root / "output"
    output.mkdir()
    source = output / "search.json"
    source.write_bytes(config)
    with pytest.raises(ValueError, match="Configuration input must stay outside"):
        main(["--config", str(source), *flags])
    assert source.read_bytes() == config
    assert list(output.iterdir()) == [source]
    assert not (site_root / ".build-cache.json").exists()


def _make_socket(path):
    with chdir(path.parent), socket.socket(socket.AF_UNIX) as connection:
        connection.bind(path.name)


def test_verify_socket_01_long_fixture_path(tmp_path):
    directory = tmp_path / ("nested" * 24)
    directory.mkdir()
    sock = directory / "state.sock"
    _make_socket(sock)
    assert sock.is_socket()


def _make_special(path, kind):
    makers = {"fifo": lambda: os.mkfifo(path), "directory": path.mkdir,
              "socket": lambda: _make_socket(path)}
    makers[kind]()


@pytest.mark.parametrize("role", ["config", "cache", "log"])
@pytest.mark.parametrize("kind", ["fifo", "directory", "socket"])
def test_cli_rejects_special_state_files_without_blocking(site_root, run_sitegen, role, kind):
    config_path = site_root / "config.json"
    config = json.loads(config_path.read_text())
    config["logging"]["file"] = "build.log"
    config_path.write_text(json.dumps(config))
    paths = {"config": config_path, "cache": site_root / ".build-cache.json",
             "log": site_root / "build.log"}
    path = paths[role]
    path.unlink(missing_ok=True)
    _make_special(path, kind)
    result = run_sitegen([], check=False, timeout=5)
    assert result.returncode != 0
    assert b"must be a regular file" in result.stderr
    assert not (site_root / "output").exists()
    assert path.exists()


@pytest.mark.parametrize("loader", [load_or_create_config, load_cache])
@pytest.mark.parametrize("kind", ["fifo", "directory", "socket"])
def test_json_readers_reject_special_files(tmp_path, loader, kind):
    path = tmp_path / "input.json"
    _make_special(path, kind)
    with pytest.raises(ValueError, match="^Path must be a regular file"):
        loader(path)


@pytest.mark.parametrize("loader", [load_or_create_config, load_cache])
def test_json_readers_accept_regular_symlink_targets(tmp_path, loader):
    target = tmp_path / "target.json"
    target.write_text('{"site": {"site_name": "Café"}}')
    link = tmp_path / "link.json"
    link.symlink_to(target)
    assert loader(link)["site"]["site_name"] == "Café"
    assert link.is_symlink()


@pytest.mark.parametrize("loader", [load_or_create_config, load_cache])
def test_json_readers_reject_symlink_to_device(tmp_path, loader):
    path = tmp_path / "device.json"
    path.symlink_to("/dev/null")
    with pytest.raises(ValueError, match="must be a regular file"):
        loader(path)


@pytest.mark.parametrize("kind", ["fifo", "directory", "socket"])
def test_logging_rejects_special_files(tmp_path, kind):
    path = tmp_path / "build.log"
    _make_special(path, kind)
    config = {"logging": {"level": "INFO", "file": path.name}}
    with pytest.raises(ValueError, match="must be a regular file"):
        setup_logging(config, tmp_path)


def test_logging_appends_to_regular_symlink_target(tmp_path):
    import logging
    target = tmp_path / "target.log"
    target.write_text("previous message\n")
    link = tmp_path / "build.log"
    link.symlink_to(target)
    setup_logging({"logging": {"level": "INFO", "file": link.name}}, tmp_path)
    logging.info("next message")
    setup_logging({"logging": {"level": "INFO", "file": None}}, tmp_path)
    assert target.read_text().startswith("previous message\n")
    assert "next message" in target.read_text()
    assert link.is_symlink()


def test_regular_reader_rejects_file_swapped_after_validation(tmp_path, monkeypatch):
    path = tmp_path / "input.json"
    path.write_text("{}")
    original_open = os.open
    descriptors = []

    def swap_and_open(filename, flags, mode):
        assert flags & os.O_NONBLOCK
        path.unlink()
        os.mkfifo(path)
        fd = original_open(filename, flags, mode)
        descriptors.append(fd)
        return fd

    monkeypatch.setattr(os, "open", swap_and_open)
    with pytest.raises(ValueError, match="Opened path must be a regular file"):
        with open_regular_file(path):
            pytest.fail("Special file accepted")
    assert stat.S_ISFIFO(path.stat().st_mode)
    with pytest.raises(OSError):
        os.fstat(descriptors[0])


@pytest.mark.parametrize('content', ['{"site": {"site_name": "Winner"}}', 'malformed'])
def test_configuration_creation_preserves_concurrent_winner(tmp_path, monkeypatch, content):
    path = tmp_path / 'config.json'
    link = os.link

    def publish(source, target):
        assert json.loads(open_staged(source))
        path.write_text(content)
        link(source, target)

    monkeypatch.setattr(os, 'link', publish)
    if content == 'malformed':
        with pytest.raises(ValueError, match='Invalid config JSON'):
            load_or_create_config(path)
    else:
        assert load_or_create_config(path)['site']['site_name'] == 'Winner'
    assert path.read_text() == content
    assert list(tmp_path.iterdir()) == [path]


def open_staged(path):
    from pathlib import Path
    return Path(path).read_text()


def test_configuration_stat_errors_do_not_create_defaults(tmp_path, monkeypatch):
    from pathlib import Path

    path = tmp_path / 'config.json'
    lstat = Path.lstat

    def inaccessible(self):
        if self == path:
            raise OSError('injected stat failure')
        return lstat(self)

    monkeypatch.setattr(Path, 'lstat', inaccessible)
    with pytest.raises(OSError, match='injected stat failure'):
        load_or_create_config(path)
    assert list(tmp_path.iterdir()) == []
