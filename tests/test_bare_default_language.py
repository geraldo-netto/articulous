"""The default language can own the bare routes.

``site.bare_default_language`` names the sections whose default-language pages
drop the ``/{lang}/`` segment of their pattern: ``/page/2/`` rather than
``/en/page/2/``, ``/tags/linux/`` rather than ``/en/tags/linux/``. Every other
language keeps its prefix. A site whose untranslated pages already live at bare
routes gets listings that behave the same way. The setting is off by default.
"""
import copy
import json
import random
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from articulous.cli import build_request, parse_cli_args
from articulous.config import (
    DEFAULT_CONFIG,
    apply_cli_overrides,
    load_or_create_config,
    validate_config,
)
from articulous.models import (
    IndexOptions,
    build_index_models,
    build_rss_model,
    build_tags_models,
    section_pattern,
)
from articulous.build_inputs import article_url_builder
from articulous.pipeline import BuildCtx, run_build
from articulous.sections import bare_pattern

PATTERNS = {
    "article": "/{lang}/articles/{slug}/",
    "index": "/{lang}/page/{page}/",
    "tag": "/{lang}/tags/{tag}/",
    "rss": "/{lang}/rss.xml",
    "sitemap": "/sitemap.xml",
    "search": "/search.json",
}


def _config(sections, rss="/{lang}/rss.xml"):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["site"]["bare_default_language"] = sections
    config["urls"]["rss"] = rss
    return config


@dataclass
class _ModelContext:
    base_url: str
    languages: list[str]
    per_page: int
    rss_items: int
    url_patterns: dict[str, str]
    default_language: str
    bare_default_language: tuple[str, ...]


def _ctx() -> _ModelContext:
    return _ModelContext(
        base_url="https://example.test", languages=["en", "fr"],
        per_page=2, rss_items=5, url_patterns=dict(PATTERNS),
        default_language="en", bare_default_language=("index", "tags", "rss"),
    )


def _build_ctx() -> BuildCtx:
    return BuildCtx(
        content_dir=Path("content"), xsl_dir=Path("xsl"), output_dir=Path("output"),
        assets_dir=Path("assets"), base_url="https://example.test",
        url_patterns=dict(PATTERNS), default_language="en",
        bare_default_language=("articles",),
    )


def _build(root):
    cli = build_request(parse_cli_args([]))
    config = load_or_create_config(root / "config.json")
    apply_cli_overrides(config, cli, root)
    run_build(cli, config, root)


# --- config ---

def test_the_setting_is_off_by_default():
    assert DEFAULT_CONFIG["site"]["bare_default_language"] == []
    validate_config(copy.deepcopy(DEFAULT_CONFIG))


@pytest.mark.parametrize("sections", [
    ["articles"], ["index"], ["tags"], ["rss"], ["articles", "index", "tags", "rss"],
])
def test_accepts_every_section_that_names_a_language(sections):
    validate_config(_config(sections))


@pytest.mark.parametrize("value,message", [
    (None, "must be a list"),
    ("index", "must be a list"),
    ([7], "must be a list"),
    (["index", "index"], "duplicates"),
    (["sitemap"], "unknown section"),
    (["search"], "unknown section"),
    (["nope"], "unknown section"),
])
def test_rejects_values_that_name_nothing_usable(value, message):
    with pytest.raises(ValueError, match=f"site.bare_default_language.*{message}"):
        validate_config(_config(value))


def test_rejects_a_section_whose_pattern_has_no_language_segment():
    with pytest.raises(ValueError, match=r"urls.rss has no /\{lang\}/ segment"):
        validate_config(_config(["rss"], rss="/rss.xml"))


INVALID_POOL = [None, True, 0, "tags", {"index": True}, [None], [1], ["index", "index"],
                ["sitemap"], ["search"], [""], ["Index"], ["tags", "nope"]]
VALID_POOL = ["articles", "index", "tags", "rss"]


@pytest.mark.parametrize("seed", range(40))
def test_fuzz_invalid_values_are_rejected(seed):
    rng = random.Random(seed)
    value = rng.choice(INVALID_POOL)
    with pytest.raises(ValueError, match="site.bare_default_language"):
        validate_config(_config(value))


@pytest.mark.parametrize("seed", range(40))
def test_fuzz_any_subset_of_real_sections_is_accepted(seed):
    rng = random.Random(seed)
    sections = rng.sample(VALID_POOL, rng.randint(0, len(VALID_POOL)))
    validate_config(_config(sections))


# --- pattern ---

@pytest.mark.parametrize("pattern,expected", [
    ("/{lang}/page/{page}/", "/page/{page}/"),
    ("/{lang}/tags/{tag}/", "/tags/{tag}/"),
    ("/{lang}/rss.xml", "/rss.xml"),
    ("/{lang}/", "/"),
    ("/blog/{lang}/{slug}/", "/blog/{slug}/"),
])
def test_bare_pattern_drops_only_the_language_segment(pattern, expected):
    assert bare_pattern(pattern) == expected


def test_section_pattern_is_bare_only_for_the_default_language_and_listed_sections():
    ctx = _ctx()
    assert section_pattern(ctx, "index", "en") == "/page/{page}/"
    assert section_pattern(ctx, "index", "fr") == "/{lang}/page/{page}/"
    assert section_pattern(ctx, "articles", "en") == "/{lang}/articles/{slug}/"
    assert section_pattern(ctx, "rss", None) == "/{lang}/rss.xml"


@pytest.mark.parametrize("property_name", ["bare_default_language", "default_language"])
@pytest.mark.parametrize("first_pattern", [None, "/{lang}/"])
def test_compat05_index_routes_require_declared_language_properties(property_name, first_pattern):
    ctx = _ctx()
    delattr(ctx, property_name)
    with pytest.raises(AttributeError, match=property_name):
        list(build_index_models([1], "en", ctx, options=IndexOptions(first_pattern=first_pattern)))


# --- models ---

def test_index_pages_of_the_default_language_lose_their_prefix():
    pages = list(build_index_models([1, 2, 3], "en", _ctx()))
    assert [p.url for p in pages] == ["https://example.test/page/1/", "https://example.test/page/2/"]
    assert [str(p.output_path) for p in pages] == ["page/1/index.html", "page/2/index.html"]
    assert pages[0].next_url == "https://example.test/page/2/"


def test_index_pages_of_other_languages_keep_their_prefix():
    pages = list(build_index_models([1, 2, 3], "fr", _ctx()))
    assert pages[0].url == "https://example.test/fr/page/1/"
    assert str(pages[1].output_path) == "fr/page/2/index.html"


def test_tag_pages_follow_the_same_rule():
    articles = [SimpleNamespace(tags=["Linux"])]
    english, = build_tags_models(articles, "en", _ctx())
    french, = build_tags_models(articles, "fr", _ctx())
    assert (english.url, str(english.output_path)) == ("https://example.test/tags/linux/", "tags/linux/index.html")
    assert (french.url, str(french.output_path)) == ("https://example.test/fr/tags/linux/", "fr/tags/linux/index.html")


def test_the_default_language_feed_can_be_the_bare_feed():
    assert str(build_rss_model([], _ctx(), "en").output_path) == "rss.xml"
    assert str(build_rss_model([], _ctx(), "fr").output_path) == "fr/rss.xml"


def test_article_urls_follow_the_rule_when_articles_are_listed():
    build = article_url_builder(_build_ctx())
    assert build("en", "hello") == "https://example.test/articles/hello/"
    assert build("fr", "hello") == "https://example.test/fr/articles/hello/"


# --- end to end ---

def _configure(site_root, sections):
    path = site_root / "config.json"
    config = json.loads(path.read_text())
    config["site"]["bare_default_language"] = sections
    path.write_text(json.dumps(config))


def test_a_built_site_places_default_language_listings_at_the_root(site_root):
    _configure(site_root, ["index", "tags"])
    _build(site_root)
    output = site_root / "output"
    assert (output / "page/1/index.html").is_file()
    assert not (output / "en/page").exists()
    assert (output / "fr/page/1/index.html").is_file()
    assert (output / "tags/intro/index.html").is_file()
    assert not (output / "en/tags").exists()
    assert (output / "fr/tags/intro/index.html").is_file()


def test_a_built_site_keeps_its_prefixes_unless_asked(site_root):
    _build(site_root)
    output = site_root / "output"
    assert (output / "en/page/1/index.html").is_file()
    assert not (output / "page").exists()


@pytest.mark.parametrize("pattern", ["/news-{lang}/", "/{lang}-news/", "/news/lang_{lang}/"])
def test_audit1121_12_bare_first_index_requires_removable_language(pattern):
    config = _config([])
    config["urls"]["index_first"] = pattern
    validate_config(config)
    config["site"]["bare_default_language"] = ["index"]
    with pytest.raises(ValueError, match="index_first"):
        validate_config(config)
    with pytest.raises(ValueError, match="segment"):
        list(build_index_models([1], "en", _ctx(), options=IndexOptions(pattern)))
    config["urls"]["index_first"] = "/news/{lang}/"
    validate_config(config)


@pytest.mark.parametrize('section,key,pattern', [
    ('articles', 'article', '/{lang}/assets/{slug}/'),
    ('index', 'index_first', '/{lang}/assets/'),
])
def test_bare_expansion_cannot_create_routes_in_reserved_assets(section, key, pattern):
    config = _config([section])
    config['urls'][key] = pattern
    with pytest.raises(ValueError, match='reserved assets'):
        validate_config(config)
    config['site']['bare_default_language'] = []
    validate_config(config)


def _language_config(language, sections, **urls):
    config = _config(sections, rss="/rss.xml")
    config["site"].update(languages=["en", language], default_language=language)
    config["urls"].update(urls)
    return config


@pytest.mark.parametrize('language,sections,urls,key', [
    ('assets', [], {}, 'article'),
    ('assets', ['articles', 'tags'], {}, 'index'),
    ('assets', ['articles', 'index'], {}, 'tag'),
    ('assets', ['articles', 'index', 'tags'], {'rss': '/{lang}/rss.xml'}, 'rss'),
    ('ass', [], {'article': '/{lang}ets/{slug}/'}, 'article'),
    ('assets', [], {'article': '/blog/{lang}/{slug}/', 'index': '/blog/{lang}/{page}/',
                    'index_first': '/{lang}/', 'tag': '/blog/{lang}/{tag}/'}, 'index_first'),
])
def test_configured_languages_cannot_create_routes_in_reserved_assets(language, sections, urls, key):
    with pytest.raises(ValueError, match=f'urls.{key} for language .{language}.: .*reserved assets'):
        validate_config(_language_config(language, sections, **urls))


@pytest.mark.parametrize('language,sections,urls', [
    ('assets', ['articles', 'index', 'tags'], {}),
    ('assets', [], {'article': '/blog/{lang}/{slug}/', 'index': '/blog/{lang}/{page}/',
                    'tag': '/blog/{lang}/{tag}/'}),
    ('en-assets', [], {'article': '/{lang}/assets/{slug}/'}),
    ('assets2', [], {}),
])
def test_languages_outside_the_reserved_segment_are_accepted(language, sections, urls):
    validate_config(_language_config(language, sections, **urls))


@pytest.mark.parametrize('seed', range(4))
def test_fuzz_configured_languages_match_the_expanded_first_segment(seed):
    rng = random.Random(seed)
    for _ in range(100):
        size = rng.randrange(1, 7)
        prefix, suffix = rng.choice((('', 'assets'[size:]), ('blog/', ''), ('', '/')))
        language = rng.choice(('assets'[:size], 'x' * size))
        config = _language_config(language, ['articles', 'index', 'tags'])
        config['site']['bare_default_language'] = ['index', 'tags']
        config['urls']['article'] = f'/{prefix}{{lang}}{suffix}/{{slug}}/'.replace('//', '/')
        if (prefix + language + suffix).split('/')[0] == 'assets':
            with pytest.raises(ValueError, match='reserved assets'):
                validate_config(config)
        else:
            validate_config(config)
