"""Linux process-group filter. Denied probes require the full identity check."""
import os
from pathlib import Path


def possible_group_member(pid, group):
    try:
        return os.getpgid(pid) == group
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def process_status(record):
    fields = record.rpartition(b') ')[2].split(None, 3)
    return int(fields[2]), fields[0], fields[3]


def process_identity(pid):
    try:
        group, state, rest = process_status(Path(f'/proc/{pid}/stat').read_bytes())
    except (FileNotFoundError, ProcessLookupError):
        return None
    return group, int(rest.split(None, 17)[16]), state.decode('ascii')
