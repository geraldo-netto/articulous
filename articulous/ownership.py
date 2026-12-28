"""Persistent output ownership, independent of disposable fingerprints."""
import hashlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from .json_objects import unique_object
from .output_paths import validate_relative_output
from .tree_entries import tree_entries
from .filesystem import (
    ensure_parent_dir, file_generation, open_regular_file, private_directory,
    validate_output_component, validate_output_path, validate_regular_file,
)
from .publication_json import ObjectMembers, stage_json
from .composition_contracts import Route


@dataclass(frozen=True)
class Ownership:
    paths: dict[str, str]
    pending: bool = False
    routes: dict[str, Route] = field(default_factory=dict)
    generation: str | None = None
    translations: dict = field(default_factory=dict)
    source_generation: list[int] | None = field(default=None, compare=False, repr=False)


def ownership_path(output_dir: Path) -> Path:
    output = output_dir.resolve()
    return output.parent / f".{output.name}.articulous-ownership.json"


def _valid_output_path(value: str) -> bool:
    try:
        validate_relative_output(value)
    except ValueError:
        return False
    return True


def _validate_outputs(outputs) -> dict:
    if not isinstance(outputs, dict) or not all(
        isinstance(key, str) and _valid_output_path(path) for path, key in outputs.items()
    ):
        raise ValueError("Invalid output ownership entries")
    return outputs


def _file_identity(path: Path) -> list[int] | None:
    try:
        metadata = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [metadata.st_dev, metadata.st_ino] if stat.S_ISREG(metadata.st_mode) else None


def _valid_identity(identity) -> bool:
    return identity is None or (
        isinstance(identity, list) and len(identity) == 2
        and all(type(value) is int and value >= 0 for value in identity)
    )


def _validate_publication_identities(existing, paths):
    if not isinstance(existing, dict) or not all(
        path in paths and _valid_identity(identity) for path, identity in existing.items()
    ):
        raise ValueError("Invalid output ownership publication identities")


def _published_paths(output_dir: Path, paths: dict, existing) -> dict:
    _validate_publication_identities(existing, paths)
    untouched = {
        path for path, identity in existing.items()
        if identity is not None and _file_identity(output_dir / path) == identity
    }
    return {path: key for path, key in paths.items() if path not in untouched}


def _decode_ownership(output_dir: Path, data) -> Ownership:
    if not isinstance(data, dict):
        raise ValueError(f"Invalid output ownership at {ownership_path(output_dir)}; expected a JSON object")
    if data.get("output_dir") != str(output_dir.resolve()):
        raise ValueError(f"Invalid output ownership identity at {ownership_path(output_dir)}")
    if type(data.get('version')) is not int or data['version'] != 2:
        raise ValueError(f"Invalid output ownership version at {ownership_path(output_dir)}")
    if not isinstance(data.get("pending"), bool):
        raise ValueError(f"Invalid output ownership recovery flag at {ownership_path(output_dir)}")
    paths = _validate_outputs(data.get("paths"))
    return _current_ownership(output_dir, data, paths)


_ROUTE_FIELDS = frozenset(item.name for item in fields(Route))


def _decode_routes(values, paths):
    if not isinstance(values, dict):
        raise ValueError('Invalid output route metadata')
    for key, value in values.items():
        if not isinstance(value, dict) or value.keys() != _ROUTE_FIELDS:
            raise ValueError('Invalid output route metadata')
        try:
            route = Route(**value)
        except (TypeError, ValueError) as error:
            raise ValueError('Invalid output route metadata') from error
        if route.key != key or paths.get(route.output_path) != key:
            raise ValueError('Output route metadata does not match ownership')
        values[key] = route
    return values


def _admitted_paths(output_dir, paths, existing, pending):
    if pending:
        return _published_paths(output_dir, paths, existing)
    if existing != {}:
        raise ValueError('Committed ownership must have empty publication identities')
    return paths


def _current_ownership(output_dir, data, paths):
    pending = data['pending']
    published = _admitted_paths(output_dir, paths, data.get('existing'), pending)
    routes = _decode_routes(data.pop('routes', None), paths)
    if pending:
        routes = {key: route for key, route in routes.items() if route.output_path in published}
    elif len(routes) != len(published):
        raise ValueError('Incomplete output route metadata')
    generation = _generation(data.get('generation', ...), pending)
    translations = data.get('translations', ...)
    if pending and translations is None:
        translations = {}
    return Ownership(published, pending, routes, generation, _translation_metadata(translations, published))


def _generation(value, pending):
    if pending and value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{32}', value):
        raise ValueError('Invalid output ownership generation')
    return value


def _valid_translation_pair(pair):
    return isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, str) for value in pair)


def _translation_metadata(values, paths):
    if not isinstance(values, dict):
        raise ValueError('Invalid translation ownership metadata')
    if not values:
        return values
    owned = set(paths.values())
    for key, pair in values.items():
        if key not in owned or not key.startswith('article:') or not _valid_translation_pair(pair):
            raise ValueError('Invalid translation ownership metadata')
    return values


def load_ownership(output_dir: Path, *, allow_pending: bool = True) -> Ownership:
    path = ownership_path(output_dir)
    try:
        with open_regular_file(path) as source:
            generation = file_generation(os.fstat(source.fileno()))
            payload = source.read()
    except FileNotFoundError:
        if output_dir.exists() and any(output_dir.iterdir()):
            raise ValueError("Output ownership unavailable; restore ownership or use an empty output tree")
        return Ownership({})
    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Invalid output ownership at {path}; restore it before building") from error
    del payload
    try:
        ownership = _decode_ownership(output_dir, data)
    except ValueError as error:
        raise ValueError(f"{error}; restore current ownership or use an empty output tree") from error
    if ownership.pending and not allow_pending:
        raise ValueError("Interrupted build requires a full recovery build without --only, --lang or --slug")
    return replace(ownership, source_generation=generation)


def ownership_file_matches(output_dir, generation):
    if generation is None:
        return False
    try:
        metadata = ownership_path(output_dir).lstat()
    except FileNotFoundError:
        return False
    return metadata.st_nlink == 1 and file_generation(metadata) == generation


def ownership_payload(output_dir, paths, route_data, *, generation, translations, pending=False, existing=None):
    return {"version": 2, "output_dir": str(output_dir.resolve()), "generation": _generation(generation, pending),
            "translations": translations, "paths": paths, "pending": pending, "existing": existing or {},
            "routes": route_data}


def save_ownership(output_dir: Path, paths: dict, *, routes, generation, translations, pending: bool = False, existing=None) -> None:
    path = ownership_path(output_dir)
    route_data = ObjectMembers((key, asdict(routes[key])) for key in sorted(routes))
    data = ownership_payload(output_dir, paths, route_data, pending=pending, existing=existing,
                             generation=generation, translations=translations)
    ensure_parent_dir(path)
    with private_directory(path.parent) as directory:
        staged = stage_json(directory / path.name, data, sorted_keys=True)
        mode = _ownership_replacement_mode(path, staged.digest)
        if mode is not None:
            staged.path.chmod(mode)
            staged.path.replace(path)


def _ownership_replacement_mode(path, digest):
    try:
        with open_regular_file(path) as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() == digest:
                return None
            return stat.S_IMODE(os.fstat(source.fileno()).st_mode)
    except FileNotFoundError:
        return 0o644


def journal_ownership(output_dir: Path, previous: dict, planned: dict, *, routes) -> None:
    existing = {path: _file_identity(output_dir / path) for path in planned if path not in previous}
    save_ownership(output_dir, {**previous, **planned}, pending=True, existing=existing, routes=routes,
                   generation=None, translations=None)


def _validate_owned_entry(path, destination, allowed, parents):
    validate_output_component(path)
    relative = path.relative_to(destination)
    if relative.parts[0] == 'assets':
        return
    name = relative.as_posix()
    if name in allowed:
        validate_regular_file(path)
        return
    if name in parents and path.is_dir():
        return
    raise ValueError(f'Refusing to replace unowned output: {relative}')


def _owned_directories(paths):
    parents = set()
    for name in paths:
        parent = name.rpartition('/')[0]
        while parent and parent not in parents:
            parents.add(parent)
            parent = parent.rpartition('/')[0]
    return parents


def validate_owned_output(destination):
    validate_output_path(destination)
    if destination.exists() and not destination.is_dir():
        raise ValueError('Publication output must remain a directory')
    ownership = load_ownership(destination)
    allowed = ownership.paths
    parents = _owned_directories(allowed)
    for path in tree_entries(destination) if destination.is_dir() else ():
        _validate_owned_entry(path, destination, allowed, parents)

    return ownership
