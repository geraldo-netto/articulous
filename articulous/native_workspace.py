"""Private native input copies stay owned until process-tree settlement."""
from contextlib import contextmanager

from .backends.processes import defer_workspace_cleanup, release_workspace
from .filesystem import TempWorkspace
from .process_contracts import NativeCleanupError
from .source_files import allocate_workspace


@contextmanager
def native_workspace():
    directory, identity = allocate_workspace('articulous-native-input-', 'Native input')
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
