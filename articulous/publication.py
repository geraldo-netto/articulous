"""Whole-site publication contracts and shared orchestration."""
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from .publication_contracts import PublicationBackend, require_capability_flags
from .cache_store import lock_selected_cache
from .config import normalize_configuration
from .configuration_contracts import BuildOptions, ConfigurationInput
from .filesystem import validate_output_path
from .publication_adapter import _publish_current, publish_generation
from .build_contracts import ValidatedBuild, ValidationReport
from .builds import (
    prepare_build, _render_validated, _owned_validated,
)


def _backend(backend, require_atomic, require_durable) -> PublicationBackend:
    from .backends import get_publication_backend
    backend = backend if backend is not None else get_publication_backend()
    if type(require_atomic) is not bool or type(require_durable) is not bool:
        raise ValueError('Publication requirements must be booleans')
    caps = backend.capabilities
    require_capability_flags(caps)
    _require_core_capabilities(caps)
    _require_optional_guarantees(caps, require_atomic, require_durable)
    return backend


def _require_core_capabilities(caps):
    if not all((caps.available, caps.staging, caps.rollback, caps.journal_recovery)):
        raise ValueError('Required publication capabilities are unsupported')


def _require_optional_guarantees(caps, require_atomic, require_durable):
    if require_atomic and not caps.atomic_visibility:
        raise ValueError('Atomic whole-site visibility is unsupported by this backend')
    if require_durable and not caps.power_loss_durability:
        raise ValueError('Power-loss durability is unsupported by this backend')


def _check_publication_lock(locked_backend, selected):
    if selected is locked_backend:
        return
    if locked_backend is None:
        from .backends.posix import PosixPublicationBackend
        if type(selected) is PosixPublicationBackend and getattr(
            selected.locked, '__func__', None
        ) is PosixPublicationBackend.locked:
            return
    raise ValueError('Publication backend does not own the prepared build locks')


def publish_validated(checked: ValidatedBuild, *, backend=None,
                      require_atomic=False, require_durable=False) -> None:
    native = _owned_validated(checked)
    native.require_current()
    locked_backend = native._staged._owner.backend
    selected = _backend(backend if backend is not None else locked_backend, require_atomic, require_durable)
    _check_publication_lock(locked_backend, selected)
    if backend is None:
        _publish_current(checked, selected)
    else:
        publish_generation(checked, selected)


def recover_publication(destination: Path, cache_path: Path, *, backend=None) -> None:
    if not destination.is_absolute() or not cache_path.is_absolute():
        raise ValueError('Publication recovery requires absolute destination and cache paths')
    validate_output_path(destination)
    destination = destination.resolve()
    selected = _backend(backend, False, False)
    with lock_selected_cache(cache_path, destination, partial(selected.locked, destination)) as cache:
        selected.recover(destination, cache.path)


def build_site(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *, extra_pages=(), validators=(),
               backend=None, require_atomic=False, require_durable=False, composer=None,
               extra_artifacts=()) -> ValidationReport:
    selected = _backend(backend, require_atomic, require_durable)
    with prepare_build(cli, config, project_root, extra_pages=extra_pages, extra_artifacts=extra_artifacts,
                       backend=selected, composer=composer) as prepared:
        checked = _render_validated(prepared, validators)
        _publish_current(checked, selected)
        return ValidationReport(len(prepared.routes), checked.diagnostics)


@contextmanager
def lock_site(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *, backend=None):
    from .pipeline import build_ctx_from_config, _cache_path_for
    selected = _backend(backend, False, False)
    context = build_ctx_from_config(normalize_configuration(config, cli, project_root), dry_run=False)
    lock = partial(selected.locked, context.output_dir)
    with lock_selected_cache(_cache_path_for(context, project_root), context.output_dir, lock):
        yield
