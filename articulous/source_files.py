"""Replace one source file atomically after a writer has completed successfully."""
from pathlib import Path
import shutil
import tempfile
import sys


SOURCE_STAGE_PREFIX = '.articulous-source-stage-'


def require_edit_flag(value, name):
    if type(value) is not bool:
        raise ValueError(f'{name} must be a boolean')


def workspace_identity(path):
    metadata = path.lstat()
    return metadata.st_dev, metadata.st_ino, metadata.st_mode


def allocate_workspace(prefix, label, parent=None, *, inspect=None):
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    try:
        return path, (inspect or workspace_identity)(path)
    except BaseException as error:
        raise RuntimeError(f'{label} workspace needs inspection: {path}') from error


def require_workspace(path, identity):
    if workspace_identity(path) != identity:
        raise ValueError(f'Source workspace identity changed; retained for inspection: {path}')


def cleanup_workspace(path, identity):
    try:
        require_workspace(path, identity)
        shutil.rmtree(path)
    except (OSError, ValueError) as error:
        print(f'File workspace cleanup failed; remove manually: {path}: {error}', file=sys.stderr)


def replace_file(path, writer):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary, identity = allocate_workspace(SOURCE_STAGE_PREFIX, 'Source file', path.parent)
    try:
        staged = temporary / path.name
        writer(staged)
        require_workspace(temporary, identity)
        if path.exists():
            staged.chmod(path.stat().st_mode)
        staged.replace(path)
    finally:
        cleanup_workspace(temporary, identity)
