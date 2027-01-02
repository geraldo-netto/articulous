"""
Configuration loading, defaults, and CLI overrides.

Independent request/configuration schemas live in configuration_contracts.
This adapter owns JSON/default merging, validation and root-relative path
normalization. Build orchestration consumes its admitted schema values.
"""
from collections.abc import Mapping
from copy import deepcopy
import json
from pathlib import Path
from typing import Any, cast

from .cache_activity import reserved_activity_path
from .cache_store import cache_namespace
from .configuration_contracts import (
    ConfigurationOptions, CONFIG_BLOCK_KEYS, CONFIG_KEYS, ConfigurationError,
    ConfigurationInput, DEFAULT_CACHE_RETENTION_DAYS, SEARCH_SORT_FIELDS, SiteConfiguration, validate_engines,
)
from .filesystem import (
    assert_disjoint_trees, cache_lock_path, sibling_lock_path, open_regular_file,
    validate_path_length, validate_regular_file, validate_output_path, write_text_if_absent,
)
from .sections import (
    PER_LANG_SECTIONS,
    SECTION_NAMES,
    bare_pattern,
    section_is_per_lang,
    url_key_for_section,
    validate_base_url,
    validate_expanded_route,
    validate_url_pattern,
    validate_index_first_pattern,
)
from .json_objects import unique_object
from .languages import validate_languages
from .ownership import ownership_path
from .xml_fields import xml_text_valid
from .publication_paths import reserved_journal_marker, validate_publication_paths


DEFAULT_CONFIG = {
    "paths": {
        "content_dir": "content",
        "output_dir": "output",
        "xsl_dir": "xsl",
        "assets_dir": "assets",
    },
    "engines": {
        **dict.fromkeys(SECTION_NAMES, "lxml"),
        "sitemap": "native",
        "search": "native",
    },
    "saxonc": {"home": None},
    "sitemap": {"include_listings": False},
    "search": {"sort_by": None, "descending": False},
    "robots": {"enabled": False},
    "site": {
        "site_name": "My Site",
        "base_url": "https://example.com",
        "languages": ["en"],
        "default_language": "en",
        "bare_default_language": [],
        "pagination": {"per_page": 10, "rss_items": 20, "paginate_tags": False, "empty_index": False},
    },
    "urls": {
        "article": "/{lang}/articles/{slug}/",
        "index": "/{lang}/page/{page}/",
        "index_first": None,
        "tag": "/{lang}/tags/{tag}/",
        "rss": "/rss.xml",
        "sitemap": "/sitemap.xml",
        "search": "/search.json",
    },
    "build": {
        "cache_file": ".build-cache.json",
        "cache_retention_days": DEFAULT_CACHE_RETENTION_DAYS,
        "partition_cache": False,
        "parallelism": "auto",
        "force_full_build": False,
    },
    "logging": {"level": "INFO", "file": None},
}

_BARE_SECTIONS = frozenset(PER_LANG_SECTIONS) | {"rss"}
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge ``override`` into ``base``. ``override`` wins."""
    for key, value in override.items():
        if (
            key in base
            and isinstance(base[key], dict)
            and isinstance(value, dict)
        ):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _default_config_copy() -> dict:
    return deepcopy(DEFAULT_CONFIG)


def _require_object(value, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"config {name} must be an object")
    return value


def _require_exact_keys(value: dict, expected, name: str) -> None:
    actual = set(value)
    expected = set(expected)
    if actual != expected:
        missing = sorted(expected - actual)
        unknown = sorted(actual - expected)
        raise ValueError(
            f"config {name} keys invalid; missing={missing}, unknown={unknown}"
        )


def _require_string(value, name: str, *, nonempty: bool = False) -> str:
    if not isinstance(value, str) or (nonempty and not value):
        qualifier = "non-empty " if nonempty else ""
        raise ValueError(f"config {name} must be a {qualifier}string")
    return value


def _require_path(value, name, *, nonempty=False):
    path = _require_string(value, name, nonempty=nonempty)
    if "\0" in path:
        raise ValueError(f"config {name} cannot contain NUL")
    return path


def _require_bool(value, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"config {name} must be a boolean")
    return value


def _require_positive_int(value, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"config {name} must be a positive int, got {value!r}")
    return value


def _require_non_negative_int(value, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(
            f"config {name} must be a non-negative int, got {value!r}"
        )
    return value


def _require_block(config: dict, key: str) -> dict:
    block = _require_object(config[key], key)
    _require_exact_keys(block, CONFIG_BLOCK_KEYS[key], key)
    return block


def _validate_paths(config: dict) -> None:
    paths = _require_block(config, "paths")
    for key, value in paths.items():
        _require_path(value, f"paths.{key}", nonempty=True)


def _validate_engines(config: dict) -> None:
    block = _require_block(config, "engines")
    validate_engines(block)


def _validate_saxonc(config: dict) -> None:
    saxonc = _require_block(config, "saxonc")
    home = saxonc["home"]
    if home is not None:
        _require_path(home, "saxonc.home")


def _require_languages(languages, default_language) -> None:
    if not isinstance(languages, list) or not languages:
        raise ValueError("config site.languages must be a non-empty list of strings")
    validate_languages(languages, label="config site.languages")
    _require_string(default_language, "site.default_language", nonempty=True)
    if default_language not in languages:
        raise ValueError(
            "config site.default_language must be present in config site.languages"
        )


def _validate_site_name(value):
    name = _require_string(value, "site.site_name")
    if not xml_text_valid(name):
        raise ValueError("config site.site_name contains text invalid in XML")


def _validate_site(config: dict) -> None:
    site = _require_block(config, "site")
    _validate_site_name(site["site_name"])
    _require_string(site["base_url"], "site.base_url")
    _validate_site_base_url(site["base_url"])
    _require_languages(site["languages"], site["default_language"])
    pagination = _require_object(site["pagination"], "site.pagination")
    _require_exact_keys(
        pagination, CONFIG_BLOCK_KEYS["site.pagination"], "site.pagination"
    )
    _require_positive_int(pagination["per_page"], "site.pagination.per_page")
    _require_bool(pagination["paginate_tags"], "site.pagination.paginate_tags")
    _require_bool(pagination['empty_index'], 'site.pagination.empty_index')
    _require_non_negative_int(
        pagination["rss_items"], "site.pagination.rss_items"
    )


def _validate_site_base_url(value: str) -> None:
    try:
        validate_base_url(value)
    except ValueError as error:
        raise ValueError(f"config site.base_url: {error}") from error


def _validate_urls(config: dict) -> None:
    urls = _require_block(config, "urls")
    if urls['index_first'] is not None:
        validate_index_first_pattern(urls['index_first'])
    for section in SECTION_NAMES:
        key = url_key_for_section(section)
        pattern = _require_string(urls[key], f"urls.{key}", nonempty=True)
        validate_url_pattern(section, pattern)


def _validate_build(config: dict) -> None:
    build = _require_block(config, "build")
    cache_file = _require_path(build["cache_file"], "build.cache_file", nonempty=True)
    if not Path(cache_file).name:
        raise ValueError("config build.cache_file must contain a filename")
    _require_non_negative_int(build["cache_retention_days"], "build.cache_retention_days")
    _require_bool(build["partition_cache"], "build.partition_cache")
    parallelism = build["parallelism"]
    if parallelism != "auto":
        _require_positive_int(parallelism, "build.parallelism")
    _require_bool(build["force_full_build"], "build.force_full_build")


def _validate_logging(config: dict) -> None:
    logging_config = _require_block(config, "logging")
    level = _require_string(logging_config["level"], "logging.level", nonempty=True)
    if level.upper() not in LOG_LEVELS:
        raise ValueError(f"config logging.level must be one of {sorted(LOG_LEVELS)}")
    log_file = logging_config["file"]
    if log_file is not None:
        _require_path(log_file, "logging.file")


def _validate_sitemap(config: dict) -> None:
    sitemap = _require_block(config, "sitemap")
    _require_bool(sitemap["include_listings"], "sitemap.include_listings")


def _validate_search(config: dict) -> None:
    search = _require_block(config, "search")
    descending = _require_bool(search["descending"], "search.descending")
    if search["sort_by"] is None:
        if descending:
            raise ValueError("config search.descending requires search.sort_by")
    elif search["sort_by"] not in SEARCH_SORT_FIELDS:
        raise ValueError(
            f"config search.sort_by must be null or one of {list(SEARCH_SORT_FIELDS)}, got {search['sort_by']!r}"
        )


def _validate_robots(config: dict) -> None:
    robots = _require_block(config, "robots")
    _require_bool(robots["enabled"], "robots.enabled")


def _require_bare_default_language(sections, urls: dict) -> None:
    name = "site.bare_default_language"
    if not isinstance(sections, list) or not all(isinstance(s, str) for s in sections):
        raise ValueError(f"config {name} must be a list of section names")
    if len(sections) != len(set(sections)):
        raise ValueError(f"config {name} must not contain duplicates")
    for section in sections:
        if section not in _BARE_SECTIONS:
            raise ValueError(
                f"config {name} names unknown section {section!r}; "
                f"choose from {sorted(_BARE_SECTIONS)}"
            )
        key = url_key_for_section(section)
        bare_pattern(urls[key], label=f"config {name} lists {section!r}, but urls.{key}")


def _validate_bare_default_language(config: dict) -> None:
    sections = config["site"]["bare_default_language"]
    urls = config["urls"]
    _require_bare_default_language(sections, urls)
    if "index" in sections and urls["index_first"] is not None:
        bare_pattern(urls["index_first"], label="config urls.index_first")


def _language_patterns(urls):
    for section in SECTION_NAMES:
        key = url_key_for_section(section)
        if section_is_per_lang(section, urls[key]):
            yield section, key, urls[key]
    if urls["index_first"] is not None:
        yield "index", "index_first", urls["index_first"]


def _validate_language_routes(config: dict) -> None:
    site = config["site"]
    for section, key, pattern in _language_patterns(config["urls"]):
        bare = section in site["bare_default_language"]
        for language in site["languages"]:
            effective = bare_pattern(pattern) if bare and language == site["default_language"] else pattern
            try:
                validate_expanded_route(section, effective, lang=language)
            except ValueError as error:
                raise ValueError(f"config urls.{key} for language {language!r}: {error}") from error


def _validate_configuration(config) -> None:
    config = _require_object(config, "root")
    _require_exact_keys(config, CONFIG_KEYS, "root")
    for validator in (
        _validate_paths,
        _validate_engines,
        _validate_saxonc,
        _validate_site,
        _validate_urls,
        _validate_bare_default_language,
        _validate_language_routes,
        _validate_build,
        _validate_logging,
        _validate_sitemap,
        _validate_search,
        _validate_robots,
    ):
        validator(config)


def validate_config(config: object) -> None:
    try:
        _validate_configuration(config)
    except ConfigurationError:
        raise
    except (ValueError, TypeError) as error:
        raise ConfigurationError(str(error)) from error


def admit_configuration(value: ConfigurationInput) -> SiteConfiguration:
    if not isinstance(value, Mapping):
        raise ConfigurationError('Configuration must be an object')
    value = dict(value)
    validate_config(value)
    admitted = cast(SiteConfiguration, value)
    site = admitted['site']
    base = site['base_url']
    scheme, _, resource = base.partition(':')
    if scheme.lower() in ('http', 'https') and scheme != scheme.lower():
        admitted['site'] = {**site, 'base_url': scheme.lower() + ':' + resource}
    return admitted


def load_or_create_config(path: Path) -> SiteConfiguration:
    """
    Load config from JSON file. Missing config creates defaults;
    malformed existing config fails fast.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        cfg = admit_configuration(_default_config_copy())
        if write_text_if_absent(path, json.dumps(cfg, indent=2)):
            return cfg
    return _load_config(path)


def _load_config(path):

    with open_regular_file(path.resolve()) as source:
        try:
            data = json.loads(source.read().decode("utf-8"), object_pairs_hook=unique_object)
        except (ValueError, RecursionError) as e:
            raise ConfigurationError(f"Invalid config JSON at {path}: {e}") from e

    if not isinstance(data, dict):
        raise ConfigurationError(
            f"Config at {path} is not a JSON object "
            f"(got {type(data).__name__})"
        )

    cfg = _default_config_copy()
    deep_merge(cfg, data)
    return admit_configuration(cfg)


def validate_output_layout(paths: Mapping[str, Any]) -> None:
    output = Path(paths["output_dir"])
    for key in ("content_dir", "xsl_dir", "assets_dir"):
        assert_disjoint_trees(Path(paths[key]), output)


def _paths_alias(left: Path, right: Path, resolved) -> bool:
    return resolved[left] == resolved[right] or (
        left.exists() and right.exists() and left.samefile(right)
    )


def _paths_nested(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def _validate_state_path(path: Path, root: Path, source: Path, trees, paths) -> None:
    resolved = paths[path]
    if not resolved.is_relative_to(root):
        raise ValueError(f"Build state path resolves outside project root: {path}")
    if _paths_alias(path, source, paths):
        raise ValueError(f"Build state path aliases the configuration input: {path}")
    metadata = validate_regular_file(path)
    if metadata is not None and metadata.st_nlink > 1:
        raise ValueError(f"Build state path contains multiple hardlinks: {path}")
    if _paths_nested(resolved, paths[source]):
        raise ValueError(f"Build state path overlaps the configuration input: {path}")
    if any(_paths_nested(resolved, tree) for tree in trees):
        raise ValueError(f"Build state path overlaps a source or output tree: {path}")


def _validate_cache_namespace(namespace, destination, paths):
    validate_output_path(namespace)
    validate_path_length(cache_lock_path(namespace / ('0' * 64 + '.json')))
    physical = namespace.resolve()
    for path, resolved in paths.items():
        if _paths_nested(namespace, path.absolute()) or _paths_nested(physical, resolved):
            raise ValueError(f'Build state path overlaps fingerprint cache directory: {path}')
    validate_publication_paths(destination, [namespace])


def _validate_cache_sidecars(cache, paths):
    forms = [form for path, physical in paths.items() for form in (path.absolute(), physical)]
    if any(reserved_journal_marker(form, cache.parent) for form in forms):
        raise ValueError('Build state path overlaps reserved publication journal marker')
    if any(reserved_activity_path(form, cache.parent) for form in forms):
        raise ValueError('Build state path overlaps reserved fingerprint cache activity file')


def _validate_partition_paths(build, cache, output, paths):
    _validate_cache_sidecars(cache, paths)
    namespace = cache_namespace(cache)
    if build["partition_cache"] or namespace.exists() or namespace.is_symlink():
        _validate_cache_namespace(namespace, output, paths)


def validate_state_paths(config: Mapping[str, Any], cli: ConfigurationOptions, project_root: Path) -> None:
    root = project_root.resolve()
    source = root / cli.config_path
    directories = {key: (root / path).resolve() for key, path in config["paths"].items()}
    trees = directories.values()
    output = directories["output_dir"]
    resolved = {source: source.resolve()}
    if any(path.is_relative_to(output) for path in (source.parent.resolve() / source.name, resolved[source])):
        raise ValueError(f"Configuration input must stay outside the output tree: {source}")
    cache = root / Path(config["build"]["cache_file"]).name
    state = [cache, cache_lock_path(cache),
             sibling_lock_path(output), ownership_path(output)]
    if log_file := config["logging"].get("file"):
        state.append(root / log_file)
    resolved.update({path: path.resolve() for path in state})
    resolved.update({tree: tree for tree in trees})
    validate_publication_paths(output, resolved)
    _validate_partition_paths(config["build"], resolved[cache], output, resolved)
    for index, path in enumerate(state):
        _validate_state_path(path, root, source, trees, resolved)
        _validate_distinct_state_paths(path, state[:index], resolved)


def _validate_distinct_state_paths(path, previous_paths, resolved):
    for previous in previous_paths:
        if _paths_alias(path, previous, resolved):
            raise ValueError(f"Build state paths must not alias each other: {path}")
        if _paths_nested(resolved[path], resolved[previous]):
            raise ValueError(f"Build state paths must not overlap each other: {path}")


def apply_cli_overrides(config: SiteConfiguration | dict, cli: ConfigurationOptions, project_root: Path) -> None:
    """
    Apply CLI overrides to the loaded config, in place.

    Each configured directory is resolved relative to ``project_root``
    and then constrained to live underneath it — a config that sets
    ``content_dir: "../../etc"`` will be rejected with ValueError
    instead of silently resolving outside the project tree.
    """
    selected = getattr(cli, 'only_langs', None)
    if selected:
        languages = config['site']['languages']
        unknown = sorted(set(selected).difference(languages))
        if unknown:
            raise ConfigurationError(f'Unknown language(s) in --lang: {unknown}. Configured languages: {languages}')
    validate_output_path(project_root / config['paths']['output_dir'])
    paths = config["paths"].copy()
    root_resolved = project_root.resolve()
    for key in ("content_dir", "output_dir", "xsl_dir", "assets_dir"):
        p = config["paths"][key]
        resolved = (project_root / p).resolve()
        if not resolved.is_relative_to(root_resolved):
            raise ValueError(
                f"Config path {key}={p!r} resolves outside project root: "
                f"{resolved} (project_root={root_resolved})"
            )
        paths[key] = str(resolved)
    validate_output_layout(paths)
    validate_state_paths({**config, "paths": paths}, cli, project_root)
    config["paths"].update(paths)
    if cli.force_full_build:
        config["build"]["force_full_build"] = True
    if cli.verbose:
        config["logging"]["level"] = "DEBUG"


def normalize_configuration(config: ConfigurationInput, request: ConfigurationOptions, root: Path) -> SiteConfiguration:
    try:
        if not isinstance(config, Mapping):
            raise ConfigurationError('Configuration must be an object')
        result = deep_merge(_default_config_copy(), deepcopy(dict(config)))
        admitted = admit_configuration(result)
        apply_cli_overrides(admitted, request, root)
        return admitted
    except ConfigurationError:
        raise
    except (ValueError, TypeError) as error:
        raise ConfigurationError(str(error)) from error
