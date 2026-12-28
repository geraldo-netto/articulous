"""BUILD-009/013: owned browser sessions with explicit deadlines or suite checkpoints."""
from collections.abc import Sequence
from pathlib import Path
import subprocess
import sys

from .backends.processes import open_session
from .process_contracts import ProcessSession, SessionOptions, deadline_seconds


def command_arguments(command: object) -> list[str]:
    if isinstance(command, (str, bytes)) or not isinstance(command, Sequence):
        raise ValueError('Native command must be a sequence of string arguments')
    command = list(command)
    if not command:
        raise ValueError('Native command is empty')
    for argument in command:
        if not isinstance(argument, str) or '\x00' in argument:
            raise ValueError('Native arguments must be strings without NUL')
    if not command[0]:
        raise ValueError('Native executable is empty')
    return command


def run_browser(command: object, *, timeout: object) -> subprocess.CompletedProcess[str]:
    arguments = command_arguments(command)
    seconds = deadline_seconds(timeout)
    with open_session(arguments) as session:
        try:
            stdout, stderr = session.communicate(seconds)
        except subprocess.TimeoutExpired as error:
            stdout, stderr = session.stop()
            raise subprocess.TimeoutExpired(arguments, seconds, output=stdout, stderr=stderr) from error
        return completed_session(arguments, session, stdout, stderr)


def completed_session(arguments, session, stdout, stderr):
    code = session.returncode
    if code is None:
        raise RuntimeError('Native session completed without exit evidence')
    return subprocess.CompletedProcess(arguments, code, stdout, stderr)


def report_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _latest_stage(output, previous, newline, marker):
    end = output.rfind(newline)
    if end < 0:
        return previous
    start = output.rfind(newline + marker, 0, end) + 1
    if not start and not output.startswith(marker):
        return previous
    line = output[start:output.find(newline, start)]
    return line.decode(errors='replace') if isinstance(line, bytes) else line


def settled_checkpoint(stderr: str | bytes | None, previous: str, report) -> str:
    if isinstance(stderr, bytes):
        latest = _latest_stage(stderr, previous, b'\n', b'[BUILD-013] settled ')
    else:
        latest = _latest_stage(stderr or '', previous, '\n', '[BUILD-013] settled ')
    if latest != previous:
        report(latest)
    else:
        report('[BUILD-013] no newly settled stage; native operation progress uncertain; protocol bounds remain active')
    return latest


def run_browser_suite(command: object, *, checkpoint: object = 30, report=report_progress, tooling=True, pass_fds=()) -> subprocess.CompletedProcess[str]:
    """Observe a protocol-bounded finite suite; checkpoint expiry is not failure.

    The caller owns case admission; native CDP commands retain their 10-second
    deadlines. Cancellation and errors leave through the same owned-tree fence
    as fixed-deadline sessions. Missing stage progress is reported as uncertainty,
    never invented progress or a passing result.
    """
    return _run_observed(command, checkpoint, report, tooling, pass_fds, browser_stages=True)


def _run_observed(command, checkpoint, report, tooling, pass_fds, *, browser_stages):
    arguments = command_arguments(command)
    seconds = deadline_seconds(checkpoint)
    with open_session(arguments, options=SessionOptions(tooling=tooling, checkpoint_output=True), pass_fds=pass_fds) as session:
        return observe_session(arguments, session, seconds, report, browser_stages=browser_stages)


def observe_session(arguments: list[str], session: ProcessSession, seconds: float, report=report_progress, *, browser_stages=False):
    """Borrow an admitted session through complete output observation; its caller owns settlement."""
    previous = ''
    while True:
        try:
            stdout, stderr = session.communicate(seconds)
            return completed_session(arguments, session, stdout, stderr)
        except subprocess.TimeoutExpired as error:
            if browser_stages:
                previous = settled_checkpoint(error.stderr, previous, report)
            else:
                report(f'Native command {Path(arguments[0]).name!r} has not completed; progress uncertain')


def run_owned(command, *, tooling=True, pass_fds=()):
    result = _run_observed(command, 30, report_progress, tooling, pass_fds, browser_stages=False)
    result.check_returncode()
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    result = run_browser_suite(args.command)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
