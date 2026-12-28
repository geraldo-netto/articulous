"""Unit tests for articulous.config."""
import copy
import json
import os
from pathlib import Path
from typing import cast

import pytest

from articulous.config import (
    DEFAULT_CONFIG,
    apply_cli_overrides,
    deep_merge,
    load_or_create_config,
    validate_config,
)


class FakeCLI:
    def __init__(self, force=False, verbose=False):
        self.force_full_build = force
        self.verbose = verbose
        self.config_path = Path("config.json")


def test_compat09_required_configuration_input_cannot_be_guessed(tmp_path):
    cli = FakeCLI()
    del cli.config_path
    with pytest.raises(AttributeError, match="config_path"):
        apply_cli_overrides(copy.deepcopy(DEFAULT_CONFIG), cli, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_log_cannot_alias_cache_lock(tmp_path):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["logging"]["file"] = "..build-cache.json.articulous.lock"
    with pytest.raises(ValueError, match="alias each other"):
        apply_cli_overrides(config, FakeCLI(), tmp_path)


@pytest.mark.parametrize("block,key", [("build", "cache_file"), ("logging", "file")])
def test_state_cannot_alias_output_ownership(tmp_path, block, key):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config[block][key] = ".output.articulous-ownership.json"
    with pytest.raises(ValueError, match="alias each other"):
        apply_cli_overrides(config, FakeCLI(), tmp_path)


# --- deep_merge ---

def test_deep_merge_shallow():
    base = {"a": 1, "b": 2}
    deep_merge(base, {"b": 3, "c": 4})
    assert base == {"a": 1, "b": 3, "c": 4}


def test_deep_merge_recurses_into_nested_dicts():
    base = {"x": {"y": 1, "z": 2}}
    deep_merge(base, {"x": {"z": 99, "w": 7}})
    assert base == {"x": {"y": 1, "z": 99, "w": 7}}


def test_deep_merge_returns_base():
    base = {"a": 1}
    returned = deep_merge(base, {"b": 2})
    returned["c"] = 3
    assert base == {"a": 1, "b": 2, "c": 3}


def test_deep_merge_override_non_dict_into_dict():
    base = {"x": {"y": 1}}
    deep_merge(base, {"x": "scalar"})
    assert base == {"x": "scalar"}


# --- load_or_create_config ---

def test_load_or_create_config_missing_path_uses_default(tmp_path):
    path = tmp_path / "missing" / "config.json"
    cfg = load_or_create_config(path)
    assert cfg == DEFAULT_CONFIG
    assert cfg is not DEFAULT_CONFIG  # deep copy, not shared
    assert json.loads(path.read_text()) == DEFAULT_CONFIG


def test_load_or_create_config_invalid_json_fails_fast(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("not-json")
    with pytest.raises(ValueError, match="Invalid config JSON"):
        load_or_create_config(p)


def test_load_or_create_config_non_dict_fails_fast(tmp_path):
    p = tmp_path / "list.json"
    p.write_text("[1, 2, 3]")
    with pytest.raises(ValueError, match="not a JSON object"):
        load_or_create_config(p)


def test_load_or_create_config_scalar_fails_fast(tmp_path):
    p = tmp_path / "scalar.json"
    p.write_text("42")
    with pytest.raises(ValueError, match="not a JSON object"):
        load_or_create_config(p)


def test_load_or_create_config_merges_user_overrides(tmp_path):
    p = tmp_path / "good.json"
    p.write_text(json.dumps({"site": {"site_name": "Custom"}}))
    cfg = load_or_create_config(p)
    assert cfg["site"]["site_name"] == "Custom"
    # default values still present
    assert cfg["site"]["base_url"] == DEFAULT_CONFIG["site"]["base_url"]


def test_load_or_create_config_rejects_invalid_schema(tmp_path):
    p = tmp_path / "bad-schema.json"
    p.write_text(json.dumps({"site": {"languages": ["en", "en"]}}))
    with pytest.raises(ValueError, match="duplicates"):
        load_or_create_config(p)


def _set_nested(config, path, value):
    target = config
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


@pytest.mark.parametrize(
    "path,value,message",
    [
        (("paths",), None, "paths must be an object"),
        (("paths", "content_dir"), "", "non-empty string"),
        (("engines",), {"articles": "lxml"}, "engines keys invalid"),
        (("saxonc", "home"), 7, "saxonc.home"),
        (("site", "site_name"), 7, "site.site_name"),
        (("site", "base_url"), 7, "site.base_url"),
        (("site", "languages"), ["en", "en"], "duplicates"),
        (("site", "pagination"), None, "site.pagination must be an object"),
        (("urls", "rss"), None, "urls.rss"),
        (("build", "cache_file"), "/", "contain a filename"),
        (("build", "force_full_build"), "false", "must be a boolean"),
        (("logging", "level"), "TRACE", "logging.level"),
        (("logging", "file"), 7, "logging.file"),
    ],
)
def test_validate_config_rejects_invalid_fields(path, value, message):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    _set_nested(cfg, path, value)
    with pytest.raises(ValueError, match=message):
        validate_config(cfg)


def test_validate_config_rejects_non_object_root():
    invalid = cast(dict, [])
    with pytest.raises(ValueError, match="root must be an object"):
        validate_config(invalid)


def test_validate_config_rejects_unknown_root_key():
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["typo"] = True
    with pytest.raises(ValueError, match=r"unknown=\['typo'\]"):
        validate_config(cfg)


def test_validate_config_accepts_optional_strings():
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["saxonc"]["home"] = "/opt/saxon"
    cfg["logging"]["level"] = "debug"
    cfg["logging"]["file"] = ""
    validate_config(cfg)


@pytest.mark.parametrize("value", ["not-a-url", "//example.test", "https://example.test?", "https://example.test#"])
def test_base_url_syntax_is_validated_for_custom_backends(value):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["engines"]["sitemap"] = "lxml"
    config["site"]["base_url"] = value
    with pytest.raises(ValueError, match="site.base_url"):
        validate_config(config)


@pytest.mark.parametrize("value", ["", "/", "/blog/", "https://example.test/blog", "/caf%C3%A9"])
def test_valid_base_url_forms_remain_supported(value):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["site"]["base_url"] = value
    validate_config(config)


@pytest.mark.parametrize("language", [
    "en?query", "en#fragment", "en/fr", "en\\fr", ".", "..", "../en",
    "%2e%2e", "en:us", "en us", "en\n", "en\x7f", "français",
])
def test_validate_config_rejects_unsafe_language_segments(language):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["site"].update(languages=[language], default_language=language)
    with pytest.raises(ValueError, match="site.languages.*ASCII"):
        validate_config(config)


@pytest.mark.parametrize("language", ["en", "pt-BR", "zh-Hant", "es-419", "en_US"])
def test_validate_config_accepts_safe_language_segments(language):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["site"].update(languages=[language], default_language=language)
    validate_config(config)


@pytest.mark.parametrize("pattern", [
    "/feed.xml?format=rss", "/feed.xml#section", "/my%20feed.xml",
    "/feed\\name.xml", "/feed\nname.xml", "/feed\x7fname.xml",
    "https://example.test/feed.xml", "//example.test/feed.xml",
])
def test_url_pattern_rejects_non_file_url_components(pattern):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["urls"]["rss"] = pattern
    with pytest.raises(ValueError, match="URL patterns"):
        validate_config(config)


@pytest.mark.parametrize("section", ["rss", "sitemap", "search"])
@pytest.mark.parametrize("ending", ["/", "//"])
def test_file_url_pattern_rejects_trailing_slashes(section, ending):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["urls"][section] += ending
    with pytest.raises(ValueError, match=rf"urls\.{section}.*file-style"):
        validate_config(config)


# --- apply_cli_overrides ---

def test_apply_cli_overrides_force_and_verbose(tmp_path):
    for sub in ("content", "output", "xsl", "assets"):
        (tmp_path / sub).mkdir()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    apply_cli_overrides(cfg, FakeCLI(force=True, verbose=True), tmp_path)
    assert cfg["build"]["force_full_build"] is True
    assert cfg["logging"]["level"] == "DEBUG"


def test_apply_cli_overrides_resolves_paths(tmp_path):
    for sub in ("content", "output", "xsl", "assets"):
        (tmp_path / sub).mkdir()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    apply_cli_overrides(cfg, FakeCLI(), tmp_path)
    assert cfg["paths"]["content_dir"] == str((tmp_path / "content").resolve())


def test_apply_cli_overrides_rejects_traversal(tmp_path):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"]["content_dir"] = "../../etc"
    cli = FakeCLI()
    with pytest.raises(ValueError, match="outside project root"):
        apply_cli_overrides(cfg, cli, tmp_path)


@pytest.mark.parametrize("source", ["content", "xsl", "assets"])
@pytest.mark.parametrize("output", ["{source}", "{source}/generated", "."])
def test_output_layout_rejects_source_overlap(tmp_path, source, output):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"]["output_dir"] = output.format(source=source)
    with pytest.raises(ValueError, match="overlap"):
        apply_cli_overrides(cfg, FakeCLI(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_apply_cli_overrides_rejects_absolute_outside_root(tmp_path):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"]["content_dir"] = "/etc"
    cli = FakeCLI()
    with pytest.raises(ValueError):
        apply_cli_overrides(cfg, cli, tmp_path)


def test_apply_cli_overrides_accepts_absolute_inside_root(tmp_path):
    inside = tmp_path / "mycontent"
    inside.mkdir()
    for sub in ("output", "xsl", "assets"):
        (tmp_path / sub).mkdir()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["paths"]["content_dir"] = str(inside)
    apply_cli_overrides(cfg, FakeCLI(), tmp_path)
    assert Path(cfg["paths"]["content_dir"]) == inside.resolve()


@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
def test_cache_cannot_alias_active_configuration(tmp_path, kind):
    source = tmp_path / "alternate.json"
    source.write_text("configuration")
    aliases = {"same": lambda: None, "symlink": lambda: (tmp_path / "cache.json").symlink_to(source),
               "hardlink": lambda: os.link(source, tmp_path / "cache.json")}
    aliases[kind]()
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["build"]["cache_file"] = source.name if kind == "same" else "cache.json"
    cli = FakeCLI()
    cli.config_path = source
    with pytest.raises(ValueError, match="aliases the configuration"):
        apply_cli_overrides(config, cli, tmp_path)
    assert source.read_text() == "configuration"


@pytest.mark.parametrize("kind", ["direct", "link_inside", "link_outside"])
def test_configuration_must_stay_outside_output(tmp_path, kind):
    output = tmp_path / "output"
    output.mkdir()
    inside, outside = output / "search.json", tmp_path / "alternate.json"
    source = outside if kind == "link_outside" else inside
    target = outside if kind == "link_inside" else inside
    target.write_text("configuration")
    if kind != "direct":
        source.symlink_to(target)
    cli = FakeCLI()
    cli.config_path = source
    with pytest.raises(ValueError, match="Configuration input must stay outside"):
        apply_cli_overrides(copy.deepcopy(DEFAULT_CONFIG), cli, tmp_path)
    assert source.read_text() == "configuration"


@pytest.mark.parametrize("log_file,message", [
    ("content/article.xml", "overlaps"), ("output/build.log", "overlaps"),
    ("../external.log", "outside project root"), (".build-cache.json", "alias each other"),
])
def test_build_state_paths_are_disjoint(tmp_path, log_file, message):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["logging"]["file"] = log_file
    with pytest.raises(ValueError, match=message):
        apply_cli_overrides(config, FakeCLI(), tmp_path)


@pytest.mark.parametrize("block, key", [("logging", "file"), ("build", "cache_file")])
def test_state_hardlinks_cannot_alias_source_inputs(tmp_path, block, key):
    source = tmp_path / "content/article.xml"
    source.parent.mkdir()
    source.write_text("<article/>")
    (tmp_path / "state").hardlink_to(source)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config[block][key] = "state"
    with pytest.raises(ValueError, match="multiple hardlinks"):
        apply_cli_overrides(config, FakeCLI(), tmp_path)
    assert source.read_text() == "<article/>"


@pytest.mark.parametrize('key,data', [
    ('site', '{"site":{"mistyped":true},"site":{}}'),
    ('per_page', '{"site":{"pagination":{"per_page":0,"per_page":4}}}'),
    ('force_full_build', r'{"build":{"force_full_build":false,"force\u005ffull_build":true}}'),
])
def test_review29_17_reject_duplicate_json_members(tmp_path, key, data):
    from articulous.configuration_contracts import ConfigurationError
    path = tmp_path / 'site-config.json'
    path.write_text(data)
    with pytest.raises(ConfigurationError) as caught:
        load_or_create_config(path)
    assert str(path) in str(caught.value)
    assert f'duplicate key {key!r}' in str(caught.value)
    assert path.read_text() == data


def test_review29_17_distinct_objects_can_repeat_a_key(tmp_path):
    path = tmp_path / 'site-config.json'
    path.write_text('{"engines":{"rss":"lxml"},"urls":{"rss":"/feed.xml"}}')
    config = load_or_create_config(path)
    assert config['engines']['rss'] == 'lxml'
    assert config['urls']['rss'] == '/feed.xml'


@pytest.mark.parametrize('state', ['tree_nested', 'state_nested', 'source_nested'])
def test_build_state_file_ancestors_are_rejected(tmp_path, state):
    import random
    from articulous.config import validate_state_paths

    rng = random.Random(72)
    for index in range(24):
        name = f'{index}-{rng.randrange(1000)}.txt'
        config = copy.deepcopy(DEFAULT_CONFIG)
        options = FakeCLI()
        config['logging']['file'] = name
        if state == 'tree_nested':
            config['paths']['content_dir'] = name + '/articles'
        elif state == 'state_nested':
            config['logging']['file'] = config['build']['cache_file'] + '/child.log'
        else:
            options.config_path = Path(name) / "config.json"
        with pytest.raises(ValueError, match='overlap'):
            validate_state_paths(config, options, tmp_path)
        config['logging']['file'] = 'valid.log'
        validate_state_paths(config, options, tmp_path)
        assert list(tmp_path.iterdir()) == []


def test_configured_route_literals_match_generated_output_syntax():
    import random

    config = copy.deepcopy(DEFAULT_CONFIG)
    rng = random.Random(73)
    for _ in range(32):
        literal = ''.join(rng.choices(' café-雪0123', k=10))
        config['urls']['article'] = '/{lang}/' + literal + '/{slug}/'
        validate_config(config)
        config['urls']['article'] = '/{lang}/' + literal + ':v/{slug}/'
        with pytest.raises(ValueError, match='Invalid output path'):
            validate_config(config)
    config['urls']['article'] = '/assets/{lang}/{slug}/'
    with pytest.raises(ValueError, match='reserved assets'):
        validate_config(config)


def test_site_name_requires_xml_representability():
    import random

    config = copy.deepcopy(DEFAULT_CONFIG)
    for code in (9, 10, 13, 32, 0xD7FF, 0xE000, 0xFFFD, 0x10000, 0x10FFFF):
        config['site']['site_name'] = 'Site' + chr(code)
        validate_config(config)
    rng = random.Random(74)
    invalid_controls = list(set(range(32)) - {9, 10, 13})
    invalid = invalid_controls + [0xFFFE, 0xFFFF, 0xD800, 0xDFFF]
    invalid.extend(rng.randrange(0xD800, 0xE000) for _ in range(32))
    for code in invalid:
        config['site']['site_name'] = 'Site' + chr(code)
        with pytest.raises(ValueError, match='site_name contains text invalid in XML'):
            validate_config(config)


@pytest.mark.parametrize('block,key', [
    ('paths', 'output_dir'), ('paths', 'content_dir'), ('paths', 'xsl_dir'),
    ('paths', 'assets_dir'), ('build', 'cache_file'), ('logging', 'file'), ('saxonc', 'home'),
])
def test_configured_paths_reject_embedded_nuls(block, key):
    from random import Random
    from articulous.configuration_contracts import ConfigurationError
    rng = Random(35082)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    for size in (1, 16, 255):
        path = 'x' * size
        cfg[block][key] = path
        validate_config(cfg)
        for offset in (0, size, rng.randrange(size)):
            cfg[block][key] = path[:offset] + '\0' + path[offset:]
            with pytest.raises(ConfigurationError, match=rf'{block}\.{key}.*NUL'):
                validate_config(cfg)


def test_language_independent_routes_are_not_revalidated(monkeypatch):
    from unittest.mock import Mock
    from articulous import config
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg['site']['languages'] = ['en', 'fr', 'es']
    cfg['site']['default_language'] = 'en'
    observe = Mock(wraps=config.validate_expanded_route)
    monkeypatch.setattr(config, 'validate_expanded_route', observe)
    validate_config(cfg)
    assert {call.args[0] for call in observe.call_args_list} == {'articles', 'index', 'tags'}
    observe.reset_mock()
    cfg['urls']['rss'] = '/{lang}/rss.xml'
    validate_config(cfg)
    assert [call.kwargs['lang'] for call in observe.call_args_list if call.args[0] == 'rss'] == ['en', 'fr', 'es']


def test_rejected_overrides_leave_configuration_reusable(tmp_path):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg['logging']['file'] = cfg['build']['cache_file']
    original = copy.deepcopy(cfg)
    with pytest.raises(ValueError, match='alias each other'):
        apply_cli_overrides(cfg, FakeCLI(force=True, verbose=True), tmp_path)
    assert cfg == original
    cfg['logging']['file'] = 'build.log'
    apply_cli_overrides(cfg, FakeCLI(), tmp_path / 'retry')
    assert cfg['paths']['output_dir'] == str(tmp_path / 'retry/output')


def test_layout_resolution_is_linear_in_state_paths(tmp_path, monkeypatch):
    from unittest.mock import create_autospec
    from articulous.config import validate_state_paths
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg['logging']['file'] = 'logs/build.log'
    cfg['build']['partition_cache'] = True
    resolve = create_autospec(Path.resolve, side_effect=Path.resolve)
    monkeypatch.setattr(Path, 'resolve', resolve)
    validate_state_paths(cfg, FakeCLI(), tmp_path)
    assert resolve.call_count < 40
