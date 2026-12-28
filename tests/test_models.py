"""Unit tests for articulous.models."""
from collections import UserList
from dataclasses import FrozenInstanceError
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from articulous.articles import Article
from articulous.models import (
    IndexPage,
    RssFeed,
    SearchIndex,
    SiteModelCtx,
    Sitemap,
    TagPage,
    build_index_models,
    build_rss_model,
    build_search_model,
    build_sitemap_model,
    build_tags_models,
    build_url_from_pattern,
)
from articulous.sections import output_path_from_pattern, validate_url_pattern


def _ctx(**overrides):
    base = {
        "base_url": "https://example.test",
        "default_language": "en",
        "bare_default_language": (),
        "languages": ["en", "fr"],
        "per_page": 2,
        "rss_items": 5,
        "url_patterns": {
            "article": "/{lang}/articles/{slug}/",
            "index": "/{lang}/page/{page}/",
            "tag": "/{lang}/tags/{tag}/",
            "rss": "/rss.xml",
            "sitemap": "/sitemap.xml",
            "search": "/search.json",
        },
    }
    base.update(overrides)
    # SimpleNamespace structurally satisfies the SiteModelCtx Protocol
    # but pyright can't see through its dynamic attrs; cast to keep the
    # call sites type-clean.
    return cast(SiteModelCtx, SimpleNamespace(**base))


def _art(slug, lang="en", tags=(), url=None):
    return Article(
        title=slug.replace("-", " ").title(),
        slug=slug,
        lang=lang,
        date="2025-01-01",
        datetime=datetime(2025, 1, 1),
        description="d",
        tags=tags,
        source_path=Path(f"/content/{lang}/{slug}.xml"),
        url=url if url is not None else f"https://example.test/{lang}/articles/{slug}/",
    )


# --- URL helpers ---

def test_build_output_path_from_pattern_directory_section():
    p = output_path_from_pattern(
        "articles", "/{lang}/articles/{slug}/", lang="en", slug="x",
    )
    assert p == Path("en/articles/x/index.html")


@pytest.mark.parametrize("section,pattern", [
    ("rss", "/feed.xml"), ("sitemap", "/feeds/sitemap.xml"),
    ("search", "feeds/search.json"),
])
def test_file_pattern_url_matches_output_path(section, pattern):
    validate_url_pattern(section, pattern)
    output = output_path_from_pattern(section, pattern)
    url = build_url_from_pattern("https://example.test/", pattern)
    assert url == f"https://example.test/{output.as_posix()}"
    assert output.suffix in {".xml", ".json"}


def test_build_url_from_pattern_strips_slashes():
    u = build_url_from_pattern(
        "https://e.test/", "/{lang}/page/{page}/", lang="en", page=2,
    )
    assert u == "https://e.test/en/page/2/"


# --- Page dataclasses are frozen ---

def test_index_page_frozen():
    p = IndexPage(
        lang="en", page=1, total_pages=1,
        articles=[], output_path=Path("x"), url="u",
    )
    with pytest.raises(FrozenInstanceError):
        p.page = 2  # type: ignore[misc]


def test_other_page_frozen():
    for cls, kwargs, attr in [
        (TagPage, {"lang": "en", "tag": "x", "tag_slug": "x", "articles": [],
                   "output_path": Path("p"), "url": "u"}, "url"),
        (RssFeed, {"articles": [], "output_path": Path("p"), "url": "u"}, "url"),
        (Sitemap, {"urls": [], "output_path": Path("p"), "url": "u"}, "url"),
        (SearchIndex, {"items": [], "output_path": Path("p")}, "items"),
    ]:
        obj = cls(**kwargs)
        with pytest.raises(FrozenInstanceError):
            setattr(obj, attr, "y")


# --- build_index_models (per-lang) ---

class SinglePassArticles:
    def __init__(self, articles):
        self.articles = articles
        self.iterations = 0

    def __len__(self):
        return len(self.articles)

    def __iter__(self):
        self.iterations += 1
        if self.iterations > 1:
            raise AssertionError("article stream replayed")
        yield from self.articles


def test_build_index_models_paginates():
    arts = [_art(f"a{i}", lang="en") for i in range(5)]
    stream = SinglePassArticles(arts)
    pages = list(build_index_models(stream, "en", _ctx()))
    # 5 articles, per_page=2 → 3 pages
    assert len(pages) == 3
    assert all(p.total_pages == 3 for p in pages)
    assert all(p.lang == "en" for p in pages)
    assert [len(page.articles) for page in pages] == [2, 2, 1]
    assert stream.iterations == 1


def test_build_index_models_empty_returns_empty():
    assert list(build_index_models([], "en", _ctx())) == []


def test_build_index_models_reads_one_page_at_a_time():
    articles = SinglePassArticles([_art(f"a{i}") for i in range(5)])
    pages = build_index_models(articles, "en", _ctx())
    assert articles.iterations == 0
    first = next(pages)
    assert [art.slug for art in first.articles] == ["a0", "a1"]
    articles.articles[2] = _art("changed-before-next-page")
    second = next(pages)
    assert second.articles[0].slug == "changed-before-next-page"
    assert [page.page for page in pages] == [3]


# --- build_tags_models (per-lang) ---

def test_build_tags_models_group_by_tag():
    arts = [
        _art("a", lang="en", tags=("news", "intro")),
        _art("b", lang="en", tags=("news",)),
    ]
    models = build_tags_models(arts, "en", _ctx())
    tags = sorted(m.tag for m in models)
    assert tags == ["intro", "news"]
    assert all(m.lang == "en" for m in models)


def test_build_tags_models_deduplicates_membership_preserving_order():
    arts = [
        _art("a", tags=("news", "intro", "news", "intro")),
        _art("b", tags=("intro", "news", "intro")),
        _art("c", tags=("news",)),
    ]
    models = build_tags_models(iter(arts), "en", _ctx())
    assert [page.tag for page in models] == ["news", "intro"]
    assert [article.slug for article in models[0].articles] == ["a", "b", "c"]
    assert [article.slug for article in models[1].articles] == ["a", "b"]


def test_build_tags_models_skips_empty_slug(caplog):
    arts = [_art("a", tags=("!!!",))]
    with caplog.at_level("WARNING"):
        models = build_tags_models(arts, "en", _ctx())
    assert models == []
    assert any("slugifies to empty" in r.message for r in caplog.records)


def test_build_tags_models_url_encoded():
    arts = [_art("a", tags=("Hello World",))]
    models = build_tags_models(arts, "en", _ctx())
    assert models[0].tag_slug == "hello-world"
    assert "hello-world" in models[0].url


# --- build_rss_model ---

@pytest.mark.parametrize("collection", [list, tuple, UserList])
@pytest.mark.parametrize("limit", [0, 1, 3, 4, 2**128])
def test_feed_owns_one_bounded_selection(collection, limit):
    source = collection(_art(f"a{i}") for i in range(3))
    result = build_rss_model(source, _ctx(rss_items=limit))
    assert result.articles == list(source[:limit])
    assert result.articles is not source


def test_build_rss_model_respects_limit():
    arts = [_art(f"a{i}") for i in range(20)]
    rss = build_rss_model(arts, _ctx(rss_items=3))
    assert len(rss.articles) == 3
    assert rss.output_path == Path("rss.xml")


# --- build_sitemap_model (urls input) ---

def test_build_sitemap_model_collects_urls():
    urls = ["https://e.test/a/", "https://e.test/b/"]
    sm = build_sitemap_model(urls, _ctx())
    assert sm.urls == urls
    assert sm.output_path == Path("sitemap.xml")


# --- build_search_model (items input) ---

def test_build_search_model_shape():
    items = [{
        "title": "A", "description": "d",
        "url": "https://e.test/a/", "tags": ["news"],
    }]
    idx = build_search_model(items, _ctx())
    assert idx.items[0]["title"] == "A"
    assert idx.items[0]["tags"] == ["news"]
    assert idx.output_path == Path("search.json")


def test_tag_page_size_boundaries_and_invalid_types():
    from random import Random

    rng = Random(30019)
    rows = [_art('a', tags=('news',)), _art('b', tags=('news',))]
    for size in [None, False, True, 0, '1', 1.0, *[rng.randint(-10**9, -1) for _ in range(32)]]:
        ctx = _ctx(per_page=size)
        with pytest.raises(ValueError, match='per_page'):
            build_tags_models(rows, 'en', ctx, paginate=True)
        with pytest.raises(ValueError, match='per_page'):
            build_tags_models([], 'en', ctx, paginate=True)
        assert len(build_tags_models(rows, 'en', ctx)) == 1
    for size, count in ((1, 2), (2, 1), (10**100, 1)):
        ctx = _ctx(per_page=size, url_patterns={'tag': '/tags/{tag}/'})
        assert len(build_tags_models(rows, '', ctx, paginate=True)) == count


def test_selected_rss_model_takes_ownership_of_heap_result():
    from articulous.models import _selected_rss_model
    articles = [_art('a')]
    assert _selected_rss_model(articles, _ctx(), None).articles is articles
