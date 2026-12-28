"""REVIEW31-126: spool cleanup attempts every owned deletion."""
from pathlib import Path

import pytest

from articulous.filesystem import TempWorkspace


def _spools(workspace, count):
    paths = []
    for _ in range(count):
        with workspace.named_file() as spool:
            paths.append(Path(spool.name))
    return paths


def _fail_unlinks(monkeypatch, failing):
    unlink = Path.unlink

    def faulty(path, missing_ok=False):
        if path in failing:
            raise PermissionError(f'locked {path.name}')
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', faulty)


def _failure_messages(error):
    errors = error.exceptions if isinstance(error, ExceptionGroup) else [error]
    return [str(failure) for failure in errors]


@pytest.mark.parametrize('failed', [{0}, {1}, {2}, {0, 2}, {0, 1, 2}])
def test_review31_126_cleanup_attempts_every_spool_and_retries_failures(tmp_path, monkeypatch, failed):
    workspace = TempWorkspace(tmp_path)
    paths = _spools(workspace, 3)
    failing = {paths[index] for index in failed}
    with monkeypatch.context() as patch:
        _fail_unlinks(patch, failing)
        with pytest.raises((PermissionError, ExceptionGroup)) as error:
            workspace.cleanup()
    assert {path for path in paths if path.exists()} == failing
    assert _failure_messages(error.value) == [f'locked {path.name}' for path in paths if path in failing]
    workspace.cleanup()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('count', [1, 2])
def test_review31_126_cleanup_failures_retain_the_build_error(tmp_path, monkeypatch, count):
    workspace = TempWorkspace(tmp_path)
    paths = _spools(workspace, count)
    _fail_unlinks(monkeypatch, paths)
    failure = LookupError('planning failed')
    with pytest.raises((PermissionError, ExceptionGroup)) as error:
        with workspace:
            raise failure
    assert _failure_messages(error.value) == [f'locked {path.name}' for path in paths]
    assert error.value.__context__ is failure


def test_repeated_discard_preserves_a_reused_spool_name(tmp_path):
    with TempWorkspace(tmp_path) as workspace:
        path, = _spools(workspace, 1)
        workspace.discard(path)
        assert not path.exists()
        path.write_text('replacement')
        workspace.discard(path)
    assert path.read_text() == 'replacement'
