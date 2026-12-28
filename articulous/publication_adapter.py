"""Project validated build state into an implementation-independent publication input."""
from collections.abc import Callable
from contextlib import closing
import json
import stat
from types import MappingProxyType
from typing import TypeVar
from uuid import uuid4

from .cache_activity import CacheActivity
from .cache_store import cache_payload, finish_cache_update, selected_roots
from .publication_contracts import (
    PublicationBackend, PublicationInput, StagedPublicationInput, StagedPublisher, uses_staged_publication,
)
from .ownership import ownership_payload
from .publication_json import ObjectMembers, stage_json
from .build_contracts import ValidatedBuild
from .builds import _BuildState, _owned_validated, _publication_workspace
from .output_cache import refresh_output_cache
from .runtime import load_cache
from .translations import translation_history


_Source = TypeVar('_Source', PublicationInput, StagedPublicationInput)


def _cache_payload(prepared, generation, activity):
    selected = prepared.cache_selection
    root = str(prepared.destination)
    roots = selected_roots(load_cache(selected.path), root, selected.partitioned)
    cache = dict(prepared.cache)
    cache['__generation__'] = generation
    refresh_output_cache(roots, root, cache, prepared.context.cache_retention_days, activity, transfer=True)
    return cache_payload(selected, roots)


def publication_input(checked: ValidatedBuild, activity: CacheActivity,
                      verify: Callable[[], None] | None = None) -> PublicationInput:
    native = _owned_validated(checked)
    prepared = native._staged._owner
    routes = prepared.manifest.route_values()
    generation = uuid4().hex
    return PublicationInput(
        checked.staged.root, prepared.destination, prepared.cache_path,
        json.dumps(_cache_payload(prepared, generation, activity), indent=2),
        MappingProxyType({path: key for key, path in prepared.manifest.items()}),
        routes,
        checked.assert_unchanged if verify is None else verify, generation,
        MappingProxyType(dict(translation_history(prepared.cache, prepared.manifest))),
    )


def _ordered_translations(prepared):
    with closing(prepared.routes.output_paths()) as rows:
        yield from translation_history(prepared.cache, (key for key, _ in rows))


def _stage_publication(checked, prepared, directory, activity, verify) -> StagedPublicationInput:
    catalog = prepared.routes
    generation = uuid4().hex
    cache = _cache_payload(prepared, generation, activity)
    cache_file = stage_json(directory / 'cache.json', cache)
    translations = ObjectMembers(_ordered_translations(prepared))
    owners = ownership_payload(prepared.destination, ObjectMembers(catalog.output_paths(inverse=True)),
                               ObjectMembers(catalog.serialized_routes()), generation=generation,
                               translations=translations)
    ownership_file = stage_json(directory / 'ownership.json', owners, sorted_keys=True)
    return StagedPublicationInput(checked.staged.root, prepared.destination, prepared.cache_path,
                                  cache_file, ownership_file, verify)


def publish_generation(checked: ValidatedBuild, backend: PublicationBackend) -> None:
    native = _owned_validated(checked)
    native.assert_unchanged()
    _publish_current(native, backend)


def _publish_current(checked: ValidatedBuild, backend: PublicationBackend):
    native = _owned_validated(checked)
    owner = native._staged._owner
    root = native.staged.root
    identity = None
    verify = native.reserve_publication()
    try:
        identity = _staged_identity(root)
        _handoff(checked, backend, owner, verify)
    except BaseException:
        retryable = identity is not None and _staged_identity(root) == identity
        owner.finish_publication('validated' if retryable else 'failed')
        raise
    owner.finish_publication('published')
    finish_cache_update(owner.cache_selection, owner.context.cache_retention_days,
                        owner.context.partition_cache)


def _staged_identity(root):
    try:
        metadata = root.lstat()
    except OSError:
        return None
    if stat.S_ISDIR(metadata.st_mode):
        return metadata.st_dev, metadata.st_ino
    return None


def _handoff(checked: ValidatedBuild, backend: PublicationBackend, owner: _BuildState, verify: Callable[[], None]):
    owner.settle_readers()
    backend.recover(owner.destination, owner.cache_path)
    activity = CacheActivity(owner.cache_path, owner.cache_selection.base)
    publish = backend.publish
    if uses_staged_publication(publish):
        _handoff_serialized(checked, owner, activity, publish, verify)
    else:
        source = publication_input(checked, activity, verify)
        activity.prepare_retirement()
        _invoke_backend(owner, publish, source)


def _handoff_serialized(checked: ValidatedBuild, owner: _BuildState, activity: CacheActivity,
                        publish: StagedPublisher, verify: Callable[[], None]):
    completed = False

    def committed():
        return completed

    with _publication_workspace(checked.staged.root.parent, committed) as directory:
        source = _stage_publication(checked, owner, directory, activity, verify)
        activity.prepare_retirement()
        _invoke_backend(owner, publish, source)
        completed = True


def _invoke_backend(owner: _BuildState, publish: Callable[[_Source], None], source: _Source):
    try:
        publish(source)
    finally:
        owner.expire_publication_verification()
