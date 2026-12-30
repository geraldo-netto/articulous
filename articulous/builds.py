"""Prepared whole-site builds with validation before publication."""
from __future__ import annotations

from _thread import LockType
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from operator import call
from pathlib import Path
from threading import Condition, Lock, Thread, current_thread
from typing import BinaryIO
import logging
import os

from .runtime import TrackedCache
from .articles import ArticleStats, owned_iterator
from .cache_store import CacheSelection, lock_selected_cache
from .composition import RouteCatalog
from .composition_contracts import ExtraArtifact, ExtraPage, RouteReader, artifact_values, page_values
from .build_contracts import (
    ArtifactReader, BuildError, Composer, Diagnostic, PreparedBuild, StagedBuild,
    ValidatedBuild, ValidationReport, Validator,
)
from .publication_contracts import PublicationBackend, require_core_capabilities
from .extensions import CapturedSite
from .engines import NativeEngine, StylesheetCapture
from .stylesheet_graph import StylesheetOverlay
from .extensions import BuildComposition, TemplateInput
from .config import normalize_configuration
from .configuration_contracts import BuildOptions, ConfigurationInput, snapshot_request
from .filesystem import (
    TempWorkspace, open_regular_file, private_directory,
    release_all, tree_fingerprint, validate_output_path,
)
from .asset_mirror import copy_assets
from .output_paths import validate_artifact_path
from .build_inputs import article_stream_factory, cache_build_lock, cache_path_for, lock_path_for
from .output_manifest import OutputManifest
from .pipeline import BuildCtx, BuildPlan, build_artifacts_section, _normalized_build_ctx, collect_tasks
from .capture_adapter import Snapshot


@dataclass
class _BuildState:
    context: BuildCtx
    destination: Path
    cache_selection: CacheSelection
    routes: RouteCatalog
    manifest: OutputManifest
    plan: BuildPlan
    cache: dict
    release_workspace: Callable[[], None]
    close_routes: Callable[[], None]
    backend: PublicationBackend | None = None
    state: str = 'prepared'
    validation_revision: int = 0
    validator_thread: Thread | None = None
    committed: bool = False
    owner_thread: Thread = field(default_factory=current_thread)
    lifecycle: Condition = field(default_factory=Condition)
    publication_token: object | None = None
    readers: set[_ArtifactReader] = field(default_factory=set)

    @property
    def cache_path(self) -> Path:
        return self.cache_selection.path

    def require_thread(self):
        if current_thread() is not self.owner_thread:
            raise BuildError('Operation requires the preparation thread')

    def require_live(self):
        if self.state == 'closed':
            raise BuildError('Prepared build is closed')

    def require_state(self, *states):
        self.require_live()
        if self.state not in states:
            raise BuildError(f'Invalid prepared build state: {self.state}')

    def open_reader(self, path):
        with self.lifecycle:
            self.require_state('rendered', 'validated')
            cleanup = ExitStack()
            try:
                source = cleanup.enter_context(open_regular_file(path))
                reader = _ArtifactReader(self, source, cleanup, os.fstat(source.fileno()).st_size)
                self.readers.add(reader)
            except BaseException:
                cleanup.close()
                raise
        return reader

    def release_reader(self, reader):
        with reader._lock:
            with self.lifecycle:
                if reader not in self.readers:
                    return
            reader._cleanup.close()
            if not reader._source.closed:
                reader._source.close()
            with self.lifecycle:
                self.readers.remove(reader)

    def settle_readers(self):
        with self.lifecycle:
            readers = tuple(self.readers)
        release_all(self.release_reader, readers)

    def close(self):
        with self.lifecycle:
            if self.state in ('publishing', 'rendering'):
                raise BuildError(f'Invalid prepared build state: {self.state}')
            self.require_thread()
            if self.validator_thread is current_thread():
                raise BuildError('Cannot close a build during validation')
            while self.validator_thread is not None:
                self.lifecycle.wait()
            self.state = 'closed'
        release_all(call, (self.settle_readers, self.close_routes))

    def expire_publication_verification(self):
        with self.lifecycle:
            self.publication_token = None

    def finish_publication(self, state):
        with self.lifecycle:
            self.publication_token = None
            self.state = state
            self.committed = state == 'published'


@dataclass(frozen=True, eq=False)
class _ArtifactReader:
    _owner: _BuildState
    _source: BinaryIO
    _cleanup: ExitStack
    _limit: int
    _lock: LockType = field(default_factory=Lock)

    @property
    def closed(self) -> bool:
        with self._owner.lifecycle:
            return self._owner.state == 'closed' or self not in self._owner.readers

    def read(self, size: int = -1) -> bytes:
        with self._lock:
            if self.closed:
                raise BuildError('Artifact reader is closed')
            self._owner.require_state('rendered', 'validated')
            if type(size) is not int or size < -1:
                raise BuildError('Artifact read size must be -1 or a nonnegative integer')
            remaining = max(0, self._limit - self._source.tell())
            amount = remaining if size == -1 else min(size, remaining)
            return self._source.read(amount)


@dataclass(frozen=True)
class _RouteView:
    _owner: _BuildState

    def __iter__(self):
        self._owner.require_thread()
        self._owner.require_live()
        with closing(iter(self._owner.routes)) as source:
            while True:
                self._owner.require_thread()
                self._owner.require_live()
                try:
                    route = next(source)
                except StopIteration:
                    return
                yield route

    def __len__(self):
        self._owner.require_thread()
        self._owner.require_live()
        return len(self._owner.routes)


@dataclass(frozen=True)
class _PreparedBuild:
    _owner: _BuildState

    @property
    def state(self) -> str:
        return self._owner.state

    @property
    def closed(self) -> bool:
        return self._owner.state == 'closed'

    @property
    def routes(self) -> RouteReader:
        return _RouteView(self._owner)

    def close(self) -> None:
        self._owner.close()


@dataclass(frozen=True)
class _StagedBuild:
    _owner: _BuildState
    _fingerprint: str
    _missing_artifact: str | None

    @property
    def root(self) -> Path:
        return self._owner.context.output_dir

    @property
    def routes(self) -> RouteReader:
        return _RouteView(self._owner)

    def assert_unchanged(self):
        self._owner.require_state('rendered', 'validated')
        self._verify_fingerprint()

    def _verify_fingerprint(self):
        if tree_fingerprint(self.root) != self._fingerprint:
            raise BuildError('Staged artifacts changed after rendering or validation')

    @contextmanager
    def open_artifact(self, relative: str) -> Iterator[ArtifactReader]:
        self._owner.require_state('rendered', 'validated')
        try:
            validate_artifact_path(relative, reserved=())
        except ValueError:
            raise BuildError('Invalid artifact path') from None
        path = self.root / relative
        validate_output_path(path)
        reader = self._owner.open_reader(path)
        try:
            yield reader
        finally:
            self._owner.release_reader(reader)


@dataclass(frozen=True)
class _ValidatedBuild:
    _staged: _StagedBuild
    _diagnostics: tuple[Diagnostic, ...]
    _revision: int

    @property
    def staged(self) -> StagedBuild:
        return self._staged

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        return self._diagnostics

    def assert_unchanged(self):
        self.require_current()
        self._staged.assert_unchanged()

    def require_current(self):
        self._staged._owner.require_state('validated')
        if self._revision != self._staged._owner.validation_revision:
            raise BuildError('Validation handle has been superseded')

    def reserve_publication(self) -> Callable[[], None]:
        owner = self._staged._owner
        token = object()
        with owner.lifecycle:
            self.require_current()
            owner.require_thread()
            owner.state = 'publishing'
            owner.publication_token = token
        return partial(self._verify_publication, token)

    def _verify_publication(self, token):
        owner = self._staged._owner
        with owner.lifecycle:
            owner.require_live()
            if token is not owner.publication_token:
                raise BuildError('Backend publication verification callback expired')
        self._staged._verify_fingerprint()


def _owned_prepared(value: PreparedBuild) -> _BuildState:
    if not isinstance(value, _PreparedBuild):
        raise BuildError('Unrecognized prepared build handle')
    return value._owner


def _owned_staged(value: StagedBuild) -> _StagedBuild:
    if not isinstance(value, _StagedBuild):
        raise BuildError('Unrecognized staged build handle')
    return value


def _owned_validated(value: ValidatedBuild) -> _ValidatedBuild:
    if not isinstance(value, _ValidatedBuild):
        raise BuildError('Unrecognized validated build handle')
    return value


@contextmanager
def capture_site(cli: BuildOptions, config: ConfigurationInput, project_root: Path) -> Iterator[CapturedSite]:
    context = _normalized_build_ctx(normalize_configuration(config, cli, project_root), dry_run=True)
    with TempWorkspace() as workspace:
        snapshot = Snapshot(context, workspace)
        try:
            yield snapshot
        finally:
            snapshot.close()


@contextmanager
def _publication_workspace(parent: Path, committed: Callable[[], bool]) -> Iterator[Path]:
    cleanup = ExitStack()
    private = cleanup.enter_context(private_directory(parent))
    try:
        yield private
    finally:
        try:
            cleanup.close()
        except (OSError, ValueError):
            if not committed():
                raise
            logging.warning('Publication committed; cleanup pending at %s', private, exc_info=True)


def _capture_context(private, original, extra_pages, cache, extra_artifacts=()):
    capture = replace(original, output_dir=private / 'inputs', dry_run=False, force=True)
    copy_assets(capture, cache)
    return replace(capture, output_dir=private / 'output',
                   assets_dir=capture.output_dir / 'assets', extra_pages=extra_pages,
                   extra_artifacts=extra_artifacts)


def _stylesheet_roots(context, dependencies):
    for section, engine in context.engines.items():
        if not isinstance(engine, NativeEngine):
            yield context.xsl_for(section)
    for page in context.extra_pages:
        yield page.stylesheet
    yield from dependencies


def _composition_context(callbacks, context, composer, dependencies):
    if composer is None:
        return context, None, None
    if not callable(composer):
        raise ValueError('Build composer must be callable')
    roots = _stylesheet_roots(context, dependencies)
    capture = StylesheetCapture(StylesheetOverlay(context.xsl_dir, roots))
    context = replace(context, stylesheet_capture=capture,
                      engines={name: capture.wrap(engine) for name, engine in context.engines.items()})
    workspace = TempWorkspace()
    callbacks.append(workspace.cleanup)
    snapshot = Snapshot(context, workspace)
    callbacks.append(snapshot.close)
    composition = composer(snapshot)
    if not isinstance(composition, BuildComposition):
        raise ValueError('Build composer must return BuildComposition')
    pages = context.extra_pages + composition.pages
    return replace(context, extra_pages=pages, model_projection=composition.project_model,
                   captured_batches=snapshot.sorted_batch), snapshot, composition


def _finish_composition(context, snapshot, composition, routes):
    if composition is None:
        return
    paths = OutputManifest()
    inputs = composition.templates(snapshot, routes) if composition.templates is not None else ()
    with owned_iterator(inputs) as templates:
        for item in templates:
            if not isinstance(item, TemplateInput) or paths.overlaps_path(item.path):
                raise ValueError('Template inputs must be unique TemplateInput values')
            paths.reserve_path(item.path)
            context.stylesheet_capture.overlay.install(item)
    context.stylesheet_capture.freeze()


def _finish_artifacts(context, snapshot, composition, routes, manifest, plan, cache):
    if composition is None or composition.artifacts is None:
        return
    artifacts = artifact_values(composition.artifacts(snapshot, routes))
    tasks = build_artifacts_section(artifacts, context, cache, manifest)
    plan.setdefault('artifacts', []).extend(tasks)


def _release_resources(callbacks, committed):
    def release(callback):
        try:
            callback()
        except Exception:
            if not committed():
                raise
            logging.warning('Publication committed; cleanup pending for %s', getattr(callback, '__qualname__', type(callback).__name__), exc_info=True)

    release_all(release, reversed(callbacks))


def _registered_cleanup(callbacks, release):
    pending = True

    def close():
        nonlocal pending
        if pending:
            release()
            pending = False

    callbacks.append(close)
    return close


def _prepare_locked(stack, cli, original, selected, pages, composer, artifacts, dependencies, *, backend=None):
    cache = TrackedCache()
    owner: _BuildState | None = None
    parent = original.output_dir.parent
    parent.mkdir(parents=True, exist_ok=True)

    def committed():
        return owner is not None and owner.committed

    private = stack.enter_context(_publication_workspace(parent, committed))
    callbacks = []
    stack.callback(_release_resources, callbacks, committed)
    context = _capture_context(private, original, pages, cache, artifacts)
    context, snapshot, composition = _composition_context(callbacks, context, composer, dependencies)
    workspace = TempWorkspace()
    release_workspace = _registered_cleanup(callbacks, workspace.cleanup)
    routes = RouteCatalog()
    close_routes = _registered_cleanup(callbacks, routes.close)
    manifest = OutputManifest(context, route_store=routes)
    stream = snapshot.discovery_articles if snapshot is not None else article_stream_factory(context, ArticleStats())
    plan = collect_tasks(stream, cli, context,
                          cache, workspace, manifest)
    callbacks.append(plan.close)
    owner = _BuildState(context, original.output_dir, selected,
                        routes, manifest, plan, cache, release_workspace, close_routes, backend)
    callbacks.append(owner.close)
    view = _RouteView(owner)
    _finish_artifacts(context, snapshot, composition, view, manifest, plan, cache)
    _finish_composition(context, snapshot, composition, view)
    manifest.release_path_index()
    return _PreparedBuild(owner)


@contextmanager
def _preparation_lock(original, root, backend):
    cache = cache_path_for(original, root)
    if backend is not None:
        require_core_capabilities(backend.capabilities)
        locked = partial(backend.locked, original.output_dir)
    else:
        locked = partial(cache_build_lock, output_lock=lock_path_for(original, root))
    with lock_selected_cache(cache, original.output_dir, locked, project=root.resolve()) as selected:
        if backend is not None:
            backend.recover(original.output_dir, selected.path)
        yield selected


def _declared_stylesheets(values, composer):
    dependencies = tuple(values)
    if dependencies and composer is None:
        raise ValueError('Stylesheet dependencies require a composer')
    for path in dependencies:
        if not isinstance(path, Path) or path.name in ('', '..') or '\0' in str(path):
            raise ValueError('Stylesheet dependencies must be Paths naming files')
    return dependencies


@contextmanager
def prepare_build(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *,
                  extra_pages: Iterable[ExtraPage] = (), extra_artifacts: Iterable[ExtraArtifact] = (),
                  backend: PublicationBackend | None = None, composer: Composer | None = None,
                  stylesheet_dependencies: Iterable[Path] = ()) -> Iterator[PreparedBuild]:
    cli = snapshot_request(cli)
    if cli.only_sections or cli.only_langs or cli.only_slugs:
        raise ValueError('Whole-site preparation requires an unfiltered build')
    pages = page_values(extra_pages)
    artifacts = artifact_values(extra_artifacts)
    dependencies = _declared_stylesheets(stylesheet_dependencies, composer)
    original = _normalized_build_ctx(normalize_configuration(config, cli, project_root), dry_run=False)
    validate_output_path(original.output_dir)
    with ExitStack() as stack:
        selected = stack.enter_context(_preparation_lock(original, project_root, backend))
        yield _prepare_locked(stack, cli, original, selected, pages, composer, artifacts, dependencies, backend=backend)


def render_prepared(prepared: PreparedBuild) -> StagedBuild:
    owner = _owned_prepared(prepared)
    with owner.lifecycle:
        owner.require_state('prepared')
        owner.require_thread()
        owner.state = 'rendering'
    try:
        staged = _render_stage(owner)
    except BaseException:
        with owner.lifecycle:
            owner.state = 'failed'
        raise
    with owner.lifecycle:
        owner.state = 'rendered'
    return staged


class _ExpectedArtifacts:
    def __init__(self, paths):
        self.paths = sorted(paths)
        self.present = bytearray(len(self.paths))

    def observe(self, path: str) -> None:
        index = bisect_left(self.paths, path)
        if index < len(self.paths) and self.paths[index] == path:
            self.present[index] = 1

    def first_missing(self) -> str | None:
        index = self.present.find(0)
        return self.paths[index] if index >= 0 else None


def _render_stage(owner: _BuildState) -> _StagedBuild:
    owner.context.output_dir.mkdir(parents=True)
    validate_output_path(owner.context.assets_dir)
    if owner.context.assets_dir.exists():
        owner.context.assets_dir.rename(owner.context.output_dir / 'assets')
    owner.plan.render(owner.context)
    owner.release_workspace()
    expected = _ExpectedArtifacts(owner.manifest.values())
    fingerprint = tree_fingerprint(owner.context.output_dir, on_file=expected.observe)
    return _StagedBuild(owner, fingerprint, expected.first_missing())


def _validator_diagnostics(validator, staged):
    values = validator(staged)
    if values is None:
        return
    try:
        diagnostics = owned_iterator(values)
    except TypeError as error:
        raise BuildError('Validators must return Diagnostic values or None') from error
    with diagnostics as iterator:
        for item in iterator:
            if not isinstance(item, Diagnostic):
                raise BuildError('Validators must return Diagnostic values or None')
            yield item


def validate_generated(staged: StagedBuild, *, validators: Iterable[Validator] = ()) -> ValidatedBuild:
    return _validate_stage(_owned_staged(staged), validators, fresh=False)


def _render_validated(prepared, validators):
    return _validate_stage(render_prepared(prepared), validators, fresh=True)


def _raise_validator_errors(diagnostics):
    errors = [f'{item.path}: {item.message}' if item.path else item.message
              for item in diagnostics if item.severity == 'error']
    if errors:
        raise BuildError('\n'.join(errors), diagnostics=tuple(diagnostics))


def _validate_stage(handle, validators, *, fresh):
    owner = handle._owner
    with owner.lifecycle:
        owner.require_state('rendered', 'validated')
        if owner.validator_thread is not None:
            raise BuildError('Staged validation is already in progress')
        owner.state = 'rendered'
        owner.validation_revision += 1
        owner.validator_thread = current_thread()
    try:
        diagnostics = _check_staged_artifacts(handle, validators, fresh)
        with owner.lifecycle:
            owner.state = 'validated'
            return _ValidatedBuild(handle, tuple(diagnostics), owner.validation_revision)
    finally:
        with owner.lifecycle:
            owner.validator_thread = None
            owner.lifecycle.notify_all()


def _check_staged_artifacts(handle, validators, fresh):
    if not fresh:
        handle.assert_unchanged()
    if handle._missing_artifact is not None:
        raise BuildError(f'Staged route is missing a regular artifact: {handle._missing_artifact}')
    diagnostics = []
    for validator in validators:
        diagnostics.extend(_validator_diagnostics(validator, handle))
    _raise_validator_errors(diagnostics)
    if type(validators) is not tuple or validators:
        handle.assert_unchanged()
    return diagnostics


def check_build(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *,
                extra_pages: Iterable[ExtraPage] = (), extra_artifacts: Iterable[ExtraArtifact] = (),
                validators: Iterable[Validator] = (), composer: Composer | None = None,
                stylesheet_dependencies: Iterable[Path] = ()) -> ValidationReport:
    with prepare_build(cli, config, project_root, extra_pages=extra_pages, extra_artifacts=extra_artifacts,
                       composer=composer, stylesheet_dependencies=stylesheet_dependencies) as prepared:
        checked = _render_validated(prepared, validators)
        return ValidationReport(len(prepared.routes), checked.diagnostics)
