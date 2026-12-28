"""Private native input copies stay owned until process-tree settlement."""
from contextlib import contextmanager
from pathlib import Path
import tempfile

from .backends.processes import defer_workspace_cleanup, release_workspace
from .filesystem import TempWorkspace
from .process_contracts import NativeCleanupError
from .source_files import workspace_identity


def _allocate_inputs():
    directory = Path(tempfile.mkdtemp(prefix='articulous-native-input-'))
    try:
        return directory, workspace_identity(directory)
    except BaseException as error:
        raise RuntimeError(f'Native input workspace needs inspection: {directory}') from error


@contextmanager
def native_workspace():
    directory, identity = _allocate_inputs()
    with workspace_lifetime(directory, identity, 'Native input'):
        yield TempWorkspace(directory)


@contextmanager
def workspace_lifetime(directory, identity, label):
    deferred = False
    try:
        yield directory
    except NativeCleanupError as error:
        deferred = True
        try:
            defer_workspace_cleanup(error.token, directory, identity)
        except BaseException as transfer_error:
            error.add_note(f'{label} workspace requires manual recovery: {directory}')
            raise error from transfer_error
        raise
    finally:
        if not deferred:
            release_workspace(directory, identity)
