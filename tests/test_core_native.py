"""Native lifetime and reservation failure boundaries."""
from unittest.mock import Mock

import pytest

from articulous.backends import processes


@pytest.mark.parametrize('failed', [('stdout',), ('stderr',), ('stdout', 'stderr')])
def test_uninitialized_pipe_cleanup_retries_after_reaping(monkeypatch, failed):
    process = Mock(pid=42, returncode=None)
    kill = Mock()
    monkeypatch.setattr(processes.os, 'killpg', kill)
    monkeypatch.setattr(processes, 'await_group_exit', Mock())
    process.wait.side_effect = lambda: setattr(process, 'returncode', -9)
    for name in ('stdout', 'stderr'):
        pipe = getattr(process, name)
        pipe.closed = False
        pipe.close.side_effect = OSError(name) if name in failed else lambda p=pipe: setattr(p, 'closed', True)
    with pytest.raises(ExceptionGroup if len(failed) == 2 else OSError):
        processes.stop_uninitialized(process)
    process.stdout.close.assert_called_once()
    process.stderr.close.assert_called_once()
    assert not processes.native_settled(None, process)
    for name in failed:
        pipe = getattr(process, name)
        pipe.close.side_effect = lambda p=pipe: setattr(p, 'closed', True)
    processes.stop_uninitialized(process)
    assert processes.native_settled(None, process)
    kill.assert_called_once()
    process.wait.assert_called_once()


def test_uninitialized_pid_held_until_quiescence(monkeypatch):
    process = Mock(pid=42, returncode=None)
    monkeypatch.setattr(processes.os, 'killpg', Mock())
    monkeypatch.setattr(processes, 'await_group_exit', Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        processes.stop_uninitialized(process)
    process.wait.assert_not_called()
