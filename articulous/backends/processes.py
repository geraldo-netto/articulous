"""Linux process groups; retain a child PID lease until every member is quiescent."""
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from operator import call, methodcaller
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import sys
import time

from .process_groups import possible_group_member, process_status
from ..process_contracts import ProcessSession, SessionOptions, RecoveryToken, NativeCleanupError, deadline_seconds
from ..tooling_resources import tooling_resources
from ..source_files import allocate_workspace, cleanup_workspace, require_workspace, workspace_identity
from ..recovery_contracts import RecoveryRecord

_RETAINED = {}


@contextmanager
def _proc_stat_paths(group):
    with os.scandir('/proc') as entries:
        yield (f'{entry.path}/stat' for entry in entries
               if entry.name.isascii() and entry.name.isdecimal() and possible_group_member(int(entry.name), group))


def _read_proc_stat(path: str) -> bytes:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        return os.read(descriptor, 4096)
    finally:
        os.close(descriptor)


def _live_group_member(path: str, group: int) -> bool:
    try:
        member_group, state, _ = process_status(_read_proc_stat(path))
    except (FileNotFoundError, ProcessLookupError):
        return False
    return member_group == group and state != b'Z'


def group_running(group: int) -> bool:
    with _proc_stat_paths(group) as paths:
        return any(_live_group_member(path, group) for path in paths)


def await_group_exit(group: int) -> None:
    deadline = time.monotonic() + 1
    while group_running(group):
        if time.monotonic() >= deadline:
            raise TimeoutError('Owned process group did not stop after SIGKILL')
        time.sleep(.01)


class LinuxSession:
    def __init__(self, process: subprocess.Popen[str], options: SessionOptions = SessionOptions()):
        stdout, stderr = process.stdout, process.stderr
        if stdout is None or stderr is None:
            raise ValueError('Native session requires captured stdout and stderr')
        self._process = process
        self._stdout, self._stderr = stdout, stderr
        self._scratch = memoryview(bytearray(65536))
        self._selector = selectors.DefaultSelector()
        self._buffers = {'stdout': bytearray(), 'stderr': bytearray()}
        self._options = options
        self._checkpoint_scanned = 0
        self._checkpoint_emitted = 0
        self._code = None
        self.settled = False
        self._quiet = False
        self._fence_expiry = None
        self._drained = False
        self._decoded_output = None
        try:
            self._selector.register(self._stdout, selectors.EVENT_READ, 'stdout')
            self._selector.register(self._stderr, selectors.EVENT_READ, 'stderr')
        except BaseException:
            self._selector.close()
            raise

    def _observe_exit(self):
        evidence = os.waitid(os.P_PID, self._process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if evidence is not None:
            self._code = evidence.si_status if evidence.si_code == os.CLD_EXITED else -evidence.si_status
        return self._code

    @property
    def returncode(self):
        return self._code if self.settled else self._observe_exit()

    def _read_ready(self, timeout):
        ready = self._selector.select(timeout)
        for key, _ in ready:
            size = os.readv(key.fd, [self._scratch])
            if size:
                with self._scratch[:size] as chunk:
                    self._buffers[key.data].extend(chunk)
            else:
                self._selector.unregister(key.fileobj)
        return bool(ready)

    def _output(self):
        if self._decoded_output is not None:
            return self._decoded_output
        stdout, stderr = (self._buffers[name].decode('utf-8', errors='replace')
                          for name in ('stdout', 'stderr'))
        output = stdout, stderr
        if self._drained:
            self._decoded_output = output
            self._buffers.clear()
            self._scratch.release()
        return output

    def _checkpoint_stderr(self):
        buffer = self._buffers['stderr']
        end = buffer.rfind(b'\n', self._checkpoint_scanned) + 1
        if not end:
            self._checkpoint_scanned = len(buffer)
            return b''
        with memoryview(buffer)[self._checkpoint_emitted:end] as borrowed:
            result = bytes(borrowed)
        self._checkpoint_scanned = len(buffer)
        self._checkpoint_emitted = end
        return result

    def _timeout(self, seconds):
        if self._options.checkpoint_output:
            return subprocess.TimeoutExpired(self._process.args, seconds, stderr=self._checkpoint_stderr())
        return subprocess.TimeoutExpired(self._process.args, seconds,
            output=bytes(self._buffers['stdout']), stderr=bytes(self._buffers['stderr']))

    def _collect(self, timeout):
        seconds = deadline_seconds(timeout) if timeout is not None else None
        deadline = time.monotonic() + seconds if seconds is not None else None
        # Each call reads and records at least once, so budgets too short to wait still progress.
        wait = 0
        while not self._drained:
            activity = self._read_ready(wait)
            self._drained = self._streams_finished()
            remaining = self._remaining(deadline, seconds)
            if not self._drained:
                interval = .01 if activity or self._fence_expiry else min(.1, max(.01, 2 * wait))
                wait = min(interval, remaining)

    def _remaining(self, deadline, seconds):
        if deadline is None:
            return .1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise self._timeout(seconds)
        return remaining

    def _streams_finished(self):
        if self._observe_exit() is None:
            return False
        if self._options.seal_on_exit and not self._seal_exited_group():
            return False
        return not self._selector.get_map()

    def _seal_exited_group(self):
        if not self._quiet:
            self._fence_expiry = self._fence_expiry or time.monotonic() + 1
            self.signal_group(signal.SIGKILL)
            self._quiet = not group_running(self._process.pid)
            if not self._quiet and time.monotonic() >= self._fence_expiry:
                raise TimeoutError('Owned native group did not stop after SIGKILL')
        return self._quiet

    def communicate(self, timeout=None):
        if not self.settled:
            self._collect(timeout)
        return self._output()

    def signal_group(self, number):
        if self.settled:
            return
        self._observe_exit()
        try:
            os.killpg(self._process.pid, number)
        except ProcessLookupError:
            pass

    def stop(self):
        from ..filesystem import release_all
        if self.settled:
            return self._output()
        if not self._quiet:
            self.signal_group(signal.SIGTERM)
            try:
                self._collect(1)
            except (subprocess.TimeoutExpired, TimeoutError):
                pass
            finally:
                self.signal_group(signal.SIGKILL)
                await_group_exit(self._process.pid)
                self._quiet = True
        self._collect(1)
        release_all(methodcaller("close"), (self._selector, self._stdout, self._stderr))
        self._reap()
        if not self.settled:
            raise RuntimeError('Native wait returned without exit evidence')
        return self._output()

    def _reap(self):
        try:
            self._process.wait()
        finally:
            self._code = self._process.returncode
            self.settled = self._code is not None


def stop_uninitialized(process):
    from ..filesystem import release_all
    if process.returncode is None:
        os.killpg(process.pid, signal.SIGKILL)
        await_group_exit(process.pid)
    pending = [pipe.close for pipe in (process.stdout, process.stderr) if not pipe.closed]
    if process.returncode is None:
        pending.append(process.wait)
    release_all(call, pending)


def native_settled(session, process):
    if session is not None:
        return session.settled
    return process.returncode is not None and process.stdout.closed and process.stderr.closed


def finish_native(session, process):
    if session is None:
        stop_uninitialized(process)
    else:
        session.stop()


@dataclass(frozen=True)
class WorkspaceReservation:
    path: Path
    identity: tuple[int, int, int]


@dataclass
class NativeRecovery:
    session: LinuxSession | None
    process: subprocess.Popen
    workspace: WorkspaceReservation
    borrowed: list[WorkspaceReservation] = field(default_factory=list)
    record: RecoveryRecord | None = None


def defer_workspace_cleanup(token, path, identity):
    from .recovery import persist_reservation
    require_workspace(path, identity)
    _RETAINED[token].borrowed.append(WorkspaceReservation(path, identity))
    persist_reservation(_RETAINED[token])


def cleanup_recovery(reservation):
    for workspace in (reservation.workspace, *reservation.borrowed):
        try:
            workspace.path.lstat()
        except FileNotFoundError:
            continue
        cleanup_workspace(workspace.path, workspace.identity)
        if workspace.path.exists() or workspace.path.is_symlink():
            raise RuntimeError(f'Native workspace cleanup is incomplete: {workspace.path}')


def complete_recovery(token, reservation):
    from .recovery import remove_record
    try:
        cleanup_recovery(reservation)
        remove_record(reservation)
    except BaseException:
        _RETAINED[token] = reservation
        raise


def recover_session(token):
    reservation = _RETAINED.pop(token)
    try:
        if not native_settled(reservation.session, reservation.process):
            finish_native(reservation.session, reservation.process)
    except BaseException:
        if native_settled(reservation.session, reservation.process):
            complete_recovery(token, reservation)
        else:
            _RETAINED[token] = reservation
        raise
    complete_recovery(token, reservation)


def recover_orphan(path):
    if sys.platform != 'linux':
        raise NotImplementedError('Durable native recovery is validated only on Linux')
    from .recovery import recover_orphan as recover
    recover(path, group_running)


def _still_owned(path, identity):
    try:
        return workspace_identity(path) == identity
    except OSError:
        return False


def release_workspace(path, identity):
    try:
        cleanup_workspace(path, identity)
    finally:
        if _still_owned(path, identity):
            _record_retry(path, identity)


def _record_retry(path, identity):
    from .recovery import persist_settled
    try:
        journal = persist_settled(path, identity)
    except (OSError, RuntimeError, ValueError) as error:
        print(f'Native workspace retry record failed: {path}: {error}', file=sys.stderr)
    else:
        print(f'Retry native workspace cleanup: python -m articulous.backends.processes {shlex.quote(str(journal))}',
              file=sys.stderr)


def settle_session(session, process, scratch, identity):
    if process is None:
        release_workspace(scratch, identity)
        return
    try:
        finish_native(session, process)
    except BaseException as error:
        if native_settled(session, process):
            release_workspace(scratch, identity)
            raise
        token = RecoveryToken(process.pid, str(scratch))
        _RETAINED[token] = NativeRecovery(session, process, WorkspaceReservation(scratch, identity))
        try:
            from .recovery import persist_reservation
            persist_reservation(_RETAINED[token])
        except BaseException as storage_error:
            raise NativeCleanupError(token) from storage_error
        raise NativeCleanupError(token) from error
    release_workspace(scratch, identity)


def session_environment(scratch, options: SessionOptions = SessionOptions()):
    environment = dict(os.environ, TMPDIR=str(scratch), ARTICULOUS_PYTHON=sys.executable)
    for name in ('ARTICULOUS_BROWSER_SESSION', 'ARTICULOUS_NATIVE_COVERAGE'):
        environment.pop(name, None)
    if not options.tooling:
        return environment
    tools = scratch / 'tools'
    tools.mkdir()
    for resource in tooling_resources():
        (tools / resource.path).write_bytes(resource.content)
    environment.update(ARTICULOUS_BROWSER_SESSION=(tools / 'browser-session.mjs').as_uri(),
                       ARTICULOUS_NATIVE_COVERAGE=(tools / 'native-coverage.mjs').as_uri())
    return environment


def _allocate_workspace():
    from .recovery import journal_path
    while True:
        scratch, identity = allocate_workspace('articulous-owned-', 'Native process')
        journal = journal_path(scratch)
        if not journal.exists() and not journal.is_symlink():
            return scratch, identity
        require_workspace(scratch, identity)
        scratch.rmdir()


def _require_descriptors(values):
    from .pidfds import native_integer
    if not isinstance(values, tuple):
        raise ValueError('Inherited descriptors must be a unique tuple')
    for descriptor in values:
        native_integer(descriptor, 0)
        os.fstat(descriptor)
    if len(set(values)) != len(values):
        raise ValueError('Inherited descriptors must be a unique tuple')


@contextmanager
def open_session(command: Sequence[str], *, options: SessionOptions = SessionOptions(), pass_fds=()) -> Iterator[ProcessSession]:
    if not isinstance(options, SessionOptions):
        raise ValueError('Native session requires SessionOptions')
    _require_descriptors(pass_fds)
    if sys.platform != 'linux':
        raise NotImplementedError('Native process supervision is validated only on Linux')
    scratch, identity = _allocate_workspace()
    process, session = None, None
    try:
        environment = session_environment(scratch, options)
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='utf-8', start_new_session=True, env=environment,
                                   pass_fds=pass_fds)
        session = LinuxSession(process, options)
        yield session
    finally:
        settle_session(session, process, scratch, identity)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Recover a retained native reservation after owner loss')
    parser.add_argument('journal', type=Path)
    args = parser.parse_args(argv)
    recover_orphan(args.journal)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
