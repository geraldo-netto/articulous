"""PERF-004: explicit helper admission and linear checkpoint diagnostics."""
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import SupportsIndex, cast

import pytest

from articulous.backends import processes
from articulous.backends.imagemagick import ImageMagick
from articulous.browser_process import run_browser_suite
from articulous.process_contracts import SessionOptions


def test_perf004_converter_does_not_materialize_browser_helpers(tmp_path, monkeypatch):
    executable = tmp_path / 'identify'
    executable.write_text('#!' + sys.executable + '\nprint("123 45")\n')
    executable.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    sizes = []
    environment = processes.session_environment

    def measured_environment(*args, **kwargs):
        result = environment(*args, **kwargs)
        sizes.extend(path.stat().st_size for path in args[0].rglob('*.mjs'))
        return result

    monkeypatch.setattr(processes, 'session_environment', measured_environment)
    started = time.perf_counter()
    assert ImageMagick().dimensions(tmp_path / 'input.png') == (123, 45)
    print(f'PERF-004 converter files={len(sizes)} bytes={sum(sizes)} seconds={time.perf_counter() - started:.6f}')
    assert sizes == [], 'PERF-004: converters must not admit browser tooling resources'


@pytest.mark.parametrize('chunk_size', [262_144, 1_048_576])
def test_perf004_checkpoint_output_copy_scaling(monkeypatch, tmp_path, chunk_size):
    copied = []
    native_bytes = bytes

    def measured_bytes(source):
        copied.append(len(source))
        return native_bytes(source)

    monkeypatch.setattr(processes, 'bytes', measured_bytes, raising=False)
    code = ('import os,time\nfrom pathlib import Path\nfor index in range(4):\n'
            f' os.write(1,b"x"*{chunk_size})\n'
            ' os.write(2,f"[BUILD-013] settled {index}: case\\n".encode())\n'
            f' while not Path({str(tmp_path / "ack")!r}+str(index)).exists(): time.sleep(.001)\n')
    progress = []

    def report(message):
        progress.append(message)
        if message.startswith('[BUILD-013] settled '):
            (tmp_path / ('ack' + message.split()[2].removesuffix(':'))).touch()

    started = time.perf_counter()
    result = run_browser_suite([sys.executable, '-c', code], checkpoint=.005, report=report)
    total = len(result.stdout.encode()) + len(result.stderr.encode())
    assert result.stdout == 'x' * (4 * chunk_size)
    assert result.stderr.count('settled') == 4
    assert len(progress) >= 4
    print(f'PERF-004 output={total} copied={sum(copied)} checkpoints={len(progress)} seconds={time.perf_counter() - started:.6f}')
    assert sum(copied) <= 3 * total, 'PERF-004: checkpoints must not repeatedly copy accumulated output'


def test_native_session_reuses_scratch_and_separates_channels(monkeypatch):
    readv = os.readv
    seen = set()

    def observe(fd, buffers):
        seen.add(id(buffers[0]))
        return readv(fd, buffers)

    code = "import os; os.write(1, b'a'*131073); os.write(2, b'b'*65537)"
    with processes.open_session([sys.executable, '-c', code]) as session:
        assert isinstance(session, processes.LinuxSession)
        monkeypatch.setattr(os, 'readv', observe)
        assert session.communicate() == ('a' * 131073, 'b' * 65537)
        assert seen == {id(session._scratch)}
        with pytest.raises(ValueError, match='released'):
            len(session._scratch)


def test_perf004_incremental_lines_preserve_complete_output_and_borrows():
    options = SessionOptions(tooling=False, checkpoint_output=True)
    with processes.open_session([sys.executable, '-c', 'pass'], options=options) as session:
        assert isinstance(session, processes.LinuxSession)
        stderr = session._buffers['stderr']
        stderr.extend(b'[BUILD-013] settl')
        assert session._timeout(.01).stderr == b''
        stderr.extend('ed 1: caf'.encode())
        stderr.extend('é\npartial'.encode())
        first = session._timeout(.01)
        assert first.output is None
        assert first.stderr == '[BUILD-013] settled 1: café\n'.encode()
        assert session._timeout(.01).stderr == b''
        stderr.extend(b'x' * 100_000 + b'\n')
        assert session._timeout(.01).stderr == b'partial' + b'x' * 100_000 + b'\n'
        assert first.stderr == '[BUILD-013] settled 1: café\n'.encode()
        assert session.communicate()[1] == stderr.decode()
        session.stop()
        assert session.communicate()[1] == stderr.decode()


def test_perf004_unterminated_line_scanning_is_linear():
    scans = []

    class MeasuredBuffer(bytearray):
        def rfind(self, token, start: SupportsIndex | None = None, end: SupportsIndex | None = None):
            first, stop, _ = slice(start, end).indices(len(self))
            scans.append(max(0, stop - first))
            return super().rfind(token, start, end)

    with processes.open_session([sys.executable, '-c', 'pass']) as session:
        assert isinstance(session, processes.LinuxSession)
        buffer = session._buffers['stderr'] = MeasuredBuffer()
        for _ in range(16):
            buffer.extend(b'x' * 1024)
            assert session._checkpoint_stderr() == b''
        assert sum(scans) == 16 * 1024
        assert len(session.communicate()[1]) == 16 * 1024
        for start, end in ((None, None), (0, 4), (-4, None), (4, 2), (0, -1)):
            assert buffer.rfind(b'x', start, end) == bytearray(buffer).rfind(b'x', start, end), 'QA-001: preserve bytearray bounds'


def test_perf004_failed_snapshot_keeps_cursor_and_releases_borrow(monkeypatch):
    def exhausted_copy(_):
        raise MemoryError('snapshot capacity unavailable')

    options = SessionOptions(tooling=False, checkpoint_output=True)
    with processes.open_session([sys.executable, '-c', 'pass'], options=options) as session:
        assert isinstance(session, processes.LinuxSession)
        session._buffers['stderr'].extend(b'first\n')
        with monkeypatch.context() as fault:
            fault.setattr(processes, 'bytes', exhausted_copy, raising=False)
            with pytest.raises(MemoryError) as failure:
                session._timeout(.01)
        assert isinstance(failure.value, MemoryError)
        session._buffers['stderr'].extend(b'next\n')
        assert session._timeout(.01).stderr == b'first\nnext\n'


def test_perf004_explicit_deadline_preserves_full_timeout_snapshots():
    with processes.open_session([sys.executable, '-c', 'pass']) as session:
        assert isinstance(session, processes.LinuxSession)
        session._buffers['stdout'].extend(b'output')
        session._buffers['stderr'].extend(b'diagnostics')
        assert session._timeout(.01).output == b'output'
        assert session._timeout(.01).stderr == b'diagnostics'
        assert session.communicate() == ('output', 'diagnostics')


@pytest.mark.parametrize('field', ['tooling', 'checkpoint_output'])
@pytest.mark.parametrize('value', [None, False, True, 0, 1, -1, 'false', [], {}])
def test_perf004_session_option_boundaries(field, value):
    if type(value) is bool:
        assert getattr(SessionOptions(**{field: value}), field) is value
    else:
        with pytest.raises(ValueError, match='boolean'):
            SessionOptions(**{field: value})


@pytest.mark.parametrize('seed', [2026, 0xC0FFEE])
def test_perf004_bounded_option_fuzz(seed):
    randomizer = random.Random(seed)
    for _ in range(32):
        number = randomizer.randrange(-2**64, 2**64)
        value = randomizer.choice([None, number, str(number), [number], {'flag': number}, float('nan')])
        field = randomizer.choice(['tooling', 'checkpoint_output'])
        with pytest.raises(ValueError, match='boolean'):
            SessionOptions(**{field: cast(bool, value)})


def test_perf004_invalid_options_rejected_before_resource_admission(monkeypatch):
    def forbidden_admission(**_):
        pytest.fail('resource admitted')

    monkeypatch.setattr(tempfile, 'mkdtemp', forbidden_admission)
    with pytest.raises(ValueError, match='SessionOptions'):
        with processes.open_session(['unused'], options=cast(SessionOptions, None)):
            pytest.fail('invalid options accepted')


def test_perf004_disabled_tooling_clears_inherited_resource_urls(tmp_path, monkeypatch):
    monkeypatch.setenv('ARTICULOUS_BROWSER_SESSION', 'file:///stale-owner/browser.mjs')
    monkeypatch.setenv('ARTICULOUS_NATIVE_COVERAGE', 'file:///stale-owner/coverage.mjs')
    environment = processes.session_environment(tmp_path, SessionOptions(tooling=False))
    assert 'ARTICULOUS_BROWSER_SESSION' not in environment
    assert 'ARTICULOUS_NATIVE_COVERAGE' not in environment
    assert not (tmp_path / 'tools').exists()
    assert Path(environment['TMPDIR']) == tmp_path


def test_review30_043_large_final_diagnostics_decode_once():
    command = [sys.executable, '-c', 'import os;os.write(2,b"x"*1048576+b"\\xff")']
    with processes.open_session(command, options=SessionOptions(checkpoint_output=True)) as session:
        assert isinstance(session, processes.LinuxSession)
        assert session._output() == ('', '')
        assert session._decoded_output is None
        result = session.communicate()
        assert result[1] == 'x' * 1048576 + '\ufffd'
        assert session.stop() is result
        assert session.communicate() is result
        assert not session._buffers


@pytest.mark.parametrize('checkpoint', [False, True])
@pytest.mark.parametrize('finish', [.0005, .001, .0015])
def test_review30_174_short_deadlines_cap_poll_and_check_drained_exit(monkeypatch, checkpoint, finish):
    waits = []
    clock = [0.]
    session = object.__new__(processes.LinuxSession)
    session._process = cast('subprocess.Popen[str]', SimpleNamespace(args=['fake']))
    session._options = SessionOptions(checkpoint_output=checkpoint)
    session._drained = False
    session._fence_expiry = None
    session._checkpoint_scanned = session._checkpoint_emitted = 0
    session._buffers = {'stdout': bytearray(b'output'), 'stderr': bytearray(b'line\npart')}
    monkeypatch.setattr(processes.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(session, '_streams_finished', lambda: clock[0] > 0)

    def poll(seconds):
        waits.append(seconds)
        clock[0] = finish if seconds else 0.

    monkeypatch.setattr(session, '_read_ready', poll)
    if finish < .001:
        session._collect(.001)
    else:
        with pytest.raises(subprocess.TimeoutExpired) as expired:
            session._collect(.001)
        assert expired.value.stderr == (b'line\n' if checkpoint else b'line\npart')
    assert session._drained, 'REVIEW31-159: observed completion must survive an expired budget'
    session._collect(.001)
    assert waits == [0, .001]


def repeated_communication(session, seconds, attempts):
    for expired in range(attempts):
        try:
            return session.communicate(seconds), expired
        except subprocess.TimeoutExpired:
            pass
    pytest.fail(f'REVIEW31-159: no progress after {attempts} calls of {seconds} seconds')


@pytest.mark.parametrize('checkpoint', [False, True])
@pytest.mark.parametrize('seconds', [.005, .01, .05])
def test_review31_159_short_calls_complete_after_early_stream_close(checkpoint, seconds):
    code = 'import os,time\nos.close(1);os.close(2);time.sleep(.1)'
    options = SessionOptions(tooling=False, checkpoint_output=checkpoint)
    with processes.open_session([sys.executable, '-c', code], options=options) as session:
        assert isinstance(session, processes.LinuxSession)
        while session._selector.get_map():
            session._read_ready(1)
        os.waitid(os.P_PID, session._process.pid, os.WEXITED | os.WNOWAIT)
        assert repeated_communication(session, seconds, 20)[0] == ('', '')


@pytest.mark.parametrize('seal', [False, True])
def test_review31_159_unwaitable_budget_still_drains_output(seal):
    code = 'import os\nfor _ in range(8): os.write(1,b"x"*65536)'
    options = SessionOptions(tooling=False, seal_on_exit=seal)
    with processes.open_session([sys.executable, '-c', code], options=options) as session:
        deadline = time.monotonic() + 20
        output = None
        while output is None and time.monotonic() < deadline:
            try:
                output = session.communicate(1e-9)
            except subprocess.TimeoutExpired:
                time.sleep(.001)
        assert output == ('x' * 8 * 65536, '')


def test_review31_159_slow_completion_check_is_recorded_once(monkeypatch):
    options = SessionOptions(tooling=False, checkpoint_output=True)
    with processes.open_session([sys.executable, '-c', 'print("done")'], options=options) as session:
        assert isinstance(session, processes.LinuxSession)
        os.waitid(os.P_PID, session._process.pid, os.WEXITED | os.WNOWAIT)
        finished = session._streams_finished

        def slow_check():
            time.sleep(.01)
            return finished()

        monkeypatch.setattr(session, '_streams_finished', slow_check)
        output, expired = repeated_communication(session, .005, 4)
        assert output == ('done\n', '')
        assert expired


def test_quiet_session_backs_off_until_first_activity(monkeypatch):
    waits = []
    session = object.__new__(processes.LinuxSession)
    session._drained = False
    session._fence_expiry = None

    def poll(delay):
        waits.append(delay)
        return len(waits) == 15

    monkeypatch.setattr(session, '_read_ready', poll)
    monkeypatch.setattr(session, '_streams_finished', lambda: len(waits) == 16)
    session._collect(None)
    assert sum(waits) >= 1
    assert max(waits) == .1
    assert waits[-1] == .01
