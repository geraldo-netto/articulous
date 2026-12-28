"""
Build pipeline: typed BuildCtx, section builders, and the
:func:`run_build` orchestrator.

This layer composes :mod:`articulous.runtime` (cache, parallel, file
I/O) and :mod:`articulous.engines` (transform strategies) into the
end-to-end build. Section builders here are intentionally thin: they
synthesise per-section model XML and hand it to the shared
:func:`_make_xslt_task` plumbing.
"""
from __future__ import annotations
from operator import attrgetter

import hashlib
import heapq
import json
import logging
import os
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from contextlib import ExitStack, closing, contextmanager
from collections.abc import Collection, Mapping
from functools import partial
from itertools import chain, islice
from pathlib import Path

from types import MappingProxyType
from typing import Any, Callable, NamedTuple, Optional, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape as _xml_escape, quoteattr as _xml_attr

from .articles import ArticleSnapshot, ArticleStats, iter_articles
from .article_store import ArticleStore, SortedArticleBatch
from .asset_mirror import plan_asset_mirror
from .output_admission import AdmittedOutput, admit_output
from .xslt_tasks import TaskQueue, TransformSpec, XsltTask, input_bytes
from .cache_activity import CacheActivity
from .cache_store import cache_payload, finish_cache_update, lock_selected_cache, selected_roots
from .config import admit_configuration, normalize_configuration, validate_output_layout
from .configuration_contracts import BuildOptions, ConfigurationInput, DEFAULT_CACHE_RETENTION_DAYS, SiteConfiguration
from .composition import route_from_output, validate_page_url
from .composition_contracts import ExtraArtifact, ExtraPage, Route, RouteWriter, artifact_values, page_values
from .engines import (
    NativeEngine,
    StylesheetCapture,
    configure_saxonc,
    make_engine,
)
from .transform_contracts import TransformEngine, require_transform
from .extensions import ModelProjection
from .filesystem import (
    StagedOutput, TempWorkspace, atomic_output, cache_lock_path,
    lock_file, open_regular_file,
    remove_empty_parents,
)
from .models import (
    IndexOptions,
    Sitemap,
    build_index_models,
    build_rss_model,
    build_search_model,
    build_sitemap_model,
    _iter_tag_pages,
    build_url_from_pattern,
    section_pattern,
)
from .migrations import OutputMigrations
from .output_cache import last_used, refresh_output_cache
from .runtime import (
    TrackedCache,
    WeightedTask,
    WorkerCount,
    file_hash,
    load_cache,
    run_parallel_tasks,
    save_cache,
    _admitted_rebuild,
    _worker_count,
    timed,
    update_cache,
)
from .publication_paths import transaction_path
from .ownership import Ownership, journal_ownership, load_ownership, ownership_file_matches, ownership_path, save_ownership
from .sections import (
    CROSS_LANG_SECTIONS,
    PER_LANG_SECTIONS,
    SECTION_NAMES,
    SECTION_XSL,
    output_path_from_pattern,
    section_is_per_lang,
    url_origin,
    validate_sitemap_location,
)
from .sitemaps import (
    LIMITS as SITEMAP_LIMITS,
    PreparedSitemapEntry, SitemapSlice, native_entry as _native_sitemap_entry, partition_sitemap,
    sitemap_entry as _sitemap_entry, write_document, write_index,
)
from .projection_routes import projection_route_check
from .slugs import normalize_slug
from .translations import TranslationStore, translation_history
from .structured_data import article_jsonld


_RENDER_INPUT_BUDGET = 64 * 1024 * 1024


# ================================================================
# Build context
# ================================================================

@dataclass(frozen=True)
class BuildCtx:
    """
    Typed projection of the inputs each build step needs.

    Section / model builders consume ``BuildCtx`` fields and never read
    the raw config dict. :func:`build_ctx_from_config` is the only
    place that knows the config dict's deep shape.
    """
    # paths
    content_dir: Path
    xsl_dir: Path
    output_dir: Path
    assets_dir: Path
    # build flags
    force: bool = False
    dry_run: bool = False
    parallelism: WorkerCount = "auto"
    cache_file: str = ".build-cache.json"
    # engine map: section name -> TransformEngine
    engines: dict = field(default_factory=dict)
    saxonc_bin: Path | None = None
    # site / URL model
    site_name: str = ""
    base_url: str = ""
    languages: list = field(default_factory=list)
    default_language: str = "en"
    bare_default_language: tuple = ()
    url_patterns: dict = field(default_factory=dict)
    per_page: int = 10
    index_options: IndexOptions = field(default_factory=IndexOptions)
    rss_items: int = 20
    paginate_tags: bool = False
    sitemap_listings: bool = False
    robots_enabled: bool = False
    output_migrations: Optional[OutputMigrations] = None
    previous_translations: dict = field(default_factory=dict)
    translations: Optional[TranslationStore] = None
    extra_pages: tuple[ExtraPage, ...] = ()
    extra_artifacts: tuple[ExtraArtifact, ...] = ()
    retained_page_routes: tuple[Route, ...] = ()
    stylesheet_capture: StylesheetCapture | None = None
    model_projection: ModelProjection | None = None
    captured_batches: Callable[[str], SortedArticleBatch] | None = None
    cache_retention_days: int = DEFAULT_CACHE_RETENTION_DAYS
    partition_cache: bool = False
    _stylesheets: dict[tuple[int, Path], str] | None = field(default=None, repr=False, compare=False, kw_only=True)

    def xsl_for(self, section: str) -> Path:
        return self.xsl_dir / "pages" / SECTION_XSL[section]

    def engine_for(self, section: str) -> TransformEngine | NativeEngine:
        return self.engines[section]


def build_ctx_from_config(config: ConfigurationInput, dry_run: bool) -> BuildCtx:
    """
    Project the raw config dict into a :class:`BuildCtx`.

    Configuration shape and values have already been validated by
    :func:`articulous.config.load_or_create_config`.
    """
    config = admit_configuration(config)
    validate_output_layout(config["paths"])
    return _normalized_build_ctx(config, dry_run)


def _normalized_build_ctx(config: SiteConfiguration, dry_run: bool) -> BuildCtx:
    saxonc_bin = configure_saxonc(config)
    engines = {
        section: make_engine(name, saxonc_bin)
        for section, name in config["engines"].items()
    }
    pagination = config["site"]["pagination"]
    return BuildCtx(
        content_dir=Path(config["paths"]["content_dir"]),
        xsl_dir=Path(config["paths"]["xsl_dir"]),
        output_dir=Path(config["paths"]["output_dir"]),
        assets_dir=Path(config["paths"]["assets_dir"]),
        force=config["build"]["force_full_build"],
        dry_run=dry_run,
        parallelism=config["build"]["parallelism"],
        # Reduce user-controlled value to a bare filename; the path
        # prefix is added in _cache_path_for to prevent traversal.
        cache_file=Path(config["build"]["cache_file"]).name,
        cache_retention_days=config["build"]["cache_retention_days"],
        partition_cache=config["build"]["partition_cache"],
        engines=engines,
        saxonc_bin=saxonc_bin,
        site_name=config["site"]["site_name"],
        base_url=config["site"]["base_url"],
        languages=list(config["site"]["languages"]),
        default_language=config["site"]["default_language"],
        bare_default_language=tuple(config["site"]["bare_default_language"]),
        url_patterns=dict(config["urls"]),
        per_page=pagination["per_page"],
        index_options=IndexOptions(config['urls'].get('index_first'), pagination.get('empty_index', False)),
        rss_items=pagination["rss_items"],
        paginate_tags=pagination["paginate_tags"],
        sitemap_listings=config["sitemap"]["include_listings"],
        robots_enabled=config["robots"]["enabled"],
    )


# ================================================================
# URL and XML helpers
# ================================================================

def _article_url_builder(ctx: BuildCtx):
    """
    Return a ``(lang, slug) -> url`` callable bound to ``ctx``. Used by
    :func:`iter_articles` so each :class:`Article` is constructed with
    its public URL already attached.
    """
    base_url = ctx.base_url

    def build(lang: str, slug: str) -> str:
        pattern = section_pattern(ctx, "articles", lang)
        return build_url_from_pattern(base_url, pattern, lang=lang, slug=slug)

    return build


# ================================================================
# XML synthesis helpers
# ================================================================

def _xml_doc(root_tag: str, children: list, attrs: str = "") -> str:
    return f"<{root_tag}{attrs}>{''.join(children)}</{root_tag}>"


def _article_xml(a) -> str:
    return (
        f"<article><title>{_xml_escape(a.title)}</title>"
        f"<url>{_xml_escape(a.url)}</url></article>"
    )


def _rss_item_xml(a) -> str:
    return (
        f"<item><title>{_xml_escape(a.title)}</title>"
        f"<url>{_xml_escape(a.url)}</url></item>"
    )


def _sitemap_url_xml(value) -> str:
    url, modified = _sitemap_entry(value)
    attrs = f" lastmod={_xml_attr(modified)}" if modified else ""
    return f"<url{attrs}>{_xml_escape(url)}</url>"


def _search_item_xml(item) -> str:
    tags = "".join(f"<tag>{_xml_escape(t)}</tag>" for t in item["tags"])
    return (
        f"<item><title>{_xml_escape(item['title'])}</title>"
        f"<description>{_xml_escape(item['description'])}</description>"
        f"<url>{_xml_escape(item['url'])}</url>"
        f"<tags>{tags}</tags></item>"
    )


# Per-section root-element synthesisers. Each one folds the page-model
# metadata (canonical URL, pagination counters, display name) into the
# XML attributes / children so XSL templates can render headers,
# `<link rel="canonical">`, "page N of M", etc. Without these helpers
# the model fields would be computed and discarded.
def _index_doc(page, site_name: str) -> str:
    attrs = (
        f" site={_xml_attr(site_name)} "
        f"lang={_xml_attr(page.lang)} "
        f'page="{page.page}" total="{page.total_pages}" '
        f"self={_xml_attr(page.url)} "
        f"previous={_xml_attr(page.previous_url)} next={_xml_attr(page.next_url)}"
    )
    return _xml_doc(
        "index", [_article_xml(a) for a in page.articles], attrs,
    )


def _tag_doc(page, site_name: str) -> str:
    attrs = (
        f" site={_xml_attr(site_name)} "
        f"lang={_xml_attr(page.lang)} "
        f"slug={_xml_attr(page.tag_slug)} "
        f'page="{page.page}" total="{page.total_pages}" '
        f"self={_xml_attr(page.url)} "
        f"previous={_xml_attr(page.previous_url)} next={_xml_attr(page.next_url)}"
    )
    children = [f"<display-name>{_xml_escape(page.tag)}</display-name>"]
    children.extend(_article_xml(a) for a in page.articles)
    return _xml_doc("tag", children, attrs)


def _rss_doc(feed, site_name: str, lang: str | None = None) -> str:
    attrs = f" site={_xml_attr(site_name)} self={_xml_attr(feed.url)}"
    if lang:
        attrs += f" lang={_xml_attr(lang)}"
    return _xml_doc(
        "rss", [_rss_item_xml(a) for a in feed.articles], attrs,
    )


def _sitemap_doc(sitemap, site_name: str) -> str:
    attrs = f" site={_xml_attr(site_name)} self={_xml_attr(sitemap.url)}"
    return _xml_doc(
        "sitemap", [_sitemap_url_xml(u) for u in sitemap.urls], attrs,
    )


def _search_doc(index, site_name: str) -> str:
    attrs = f" site={_xml_attr(site_name)}"
    json_text = json.dumps(index.items, indent=2)
    children = [f"<json>{_xml_escape(json_text)}</json>"]
    children.extend(_search_item_xml(item) for item in index.items)
    return _xml_doc("search", children, attrs)


def _encode_json_line(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")


class _JsonLinesSink:
    def __init__(self, workspace: TempWorkspace):
        self._workspace = workspace
        self._file: Any = None
        self.count = 0
        self._digest = hashlib.sha256()

    def _open_file(self):
        if self._file is None:
            self._file = self._workspace.named_file("w+b")
        return self._file

    @property
    def path(self) -> Path:
        return Path(self._open_file().name)

    def append(self, value) -> None:
        line = _encode_json_line(value)
        self._open_file().write(line)
        self._digest.update(line)
        self.count += 1

    def encoded_lines(self):
        self.flush()
        if self._file is not None:
            with self.path.open("rb") as source:
                yield from source

    def values(self):
        with closing(self.encoded_lines()) as lines:
            yield from map(json.loads, lines)

    def fingerprint(self) -> str:
        return self._digest.hexdigest()

    def flush(self) -> None:
        if self._file is not None:
            self._file.flush()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()

    def __len__(self) -> int:
        return self.count


class SitemapSink(_JsonLinesSink):
    def append_url(self, url: str, modified: str = "") -> None:
        self.append({"url": url, "modified": modified} if modified else url)


class SearchSink(_JsonLinesSink):
    def append_item(self, item: dict) -> None:
        self.append(item)


@dataclass(frozen=True)
class _NativeSearchSource:
    rows: tuple[bytes, ...] | SearchSink
    count: int
    fingerprint: str


def _native_search_source(items) -> _NativeSearchSource:
    if isinstance(items, SearchSink):
        return _NativeSearchSource(items, len(items), items.fingerprint())
    digest = hashlib.sha256()
    rows = []
    for item in items:
        line = _encode_json_line(item)
        rows.append(line)
        digest.update(line)
    return _NativeSearchSource(tuple(rows), len(rows), digest.hexdigest())


@dataclass
class _FilteredArticles:
    articles: SortedArticleBatch | _FilteredArticles
    count: int
    eligible: Callable

    def __iter__(self):
        with closing(iter(self.articles)) as articles:
            yield from filter(self.eligible, articles)

    def __len__(self):
        return self.count


class _OutputRecorder(Protocol):
    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        ...


class _ListingRecords:
    def __init__(self):
        self.records: list[tuple[str, str, Route | None]] = []

    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        self.records.append((cache_key, relpath, route))

    def replay(self, manifest: _OutputRecorder | None) -> None:
        if manifest is not None:
            for record in self.records:
                manifest.record(*record)


def _record_output_path(owners: dict, relpath: str) -> None:
    *parents, leaf = Path(relpath).parts
    for part in parents:
        child = owners.setdefault(part, {})
        if child is None:
            raise ValueError(f"Duplicate generated output path: {relpath}")
        owners = child
    if leaf in owners:
        raise ValueError(f"Duplicate generated output path: {relpath}")
    owners[leaf] = None


class OutputManifest(dict):
    def __init__(self, ctx=None, catalog: RouteWriter | None = None, *, route_store: RouteWriter | None = None):
        super().__init__()
        self._owners: dict = {}
        self.ctx = ctx
        self.catalog = catalog
        self._route_store = route_store
        self._routes: dict[str, Route] = {}

    def overlaps_path(self, relpath: str) -> bool:
        node = self._owners
        for part in Path(relpath).parts:
            if node is None:
                return True
            if part not in node:
                return False
            node = node[part]
        return True

    def release_path_index(self) -> None:
        self._owners.clear()

    def reserve_path(self, relpath: str) -> None:
        _record_output_path(self._owners, relpath)

    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        if cache_key in self:
            raise ValueError(f"Duplicate generated cache key: {cache_key}")
        self.reserve_path(relpath)
        super().__setitem__(cache_key, relpath)
        if self.ctx is not None:
            self.record_route(route or route_from_output(self.ctx.base_url, cache_key, relpath))

    def record_route(self, route: Route) -> None:
        if self._route_store is None:
            self._routes[route.key] = route
        else:
            self._route_store.record(route)
        if self.catalog is not None:
            self.catalog.record(route)

    def retains_route_order(self):
        return self.catalog is not None or self._route_store is not None

    def route_values(self):
        if self._route_store is None:
            return MappingProxyType(self._routes)
        return MappingProxyType({route.key: route for route in self._route_store})


def _write_sitemap_model_file(
    workspace: TempWorkspace, attrs: str, sink: SitemapSink,
) -> Path:
    with workspace.named_file("w", encoding="utf-8") as out:
        out.write(f"<sitemap{attrs}>")
        for url in sink.values():
            out.write(_sitemap_url_xml(url))
        out.write("</sitemap>")
        return Path(out.name)


def _write_search_json_xml(out, sink: SearchSink) -> None:
    out.write("[\n")
    with closing(sink.encoded_lines()) as lines:
        for index, line in enumerate(lines):
            if index:
                out.write(",\n")
            out.write(_xml_escape(str(_search_row_view(line), "utf-8")))
    out.write("\n]")


def _write_search_model_file(
    workspace: TempWorkspace, attrs: str, sink: SearchSink,
) -> Path:
    with workspace.named_file("w", encoding="utf-8") as out:
        out.write(f"<search{attrs}><json>")
        _write_search_json_xml(out, sink)
        out.write("</json>")
        for item in sink.values():
            out.write(_search_item_xml(item))
        out.write("</search>")
        return Path(out.name)


def _source_values(source):
    if isinstance(source, _JsonLinesSink):
        return source.values()
    return iter(source)


def _source_hash(source) -> str:
    if isinstance(source, bytes):
        return hashlib.sha256(source).hexdigest()
    if isinstance(source, (SitemapSlice, _NativeSearchSource)):
        return source.fingerprint
    if isinstance(source, _JsonLinesSink):
        return source.fingerprint()
    digest = hashlib.sha256()
    for value in source:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode()
        digest.update(encoded)
        digest.update(b"\n")
    return digest.hexdigest()


def _write_native_sitemap(output_path: Path | StagedOutput, source) -> None:
    if isinstance(source, SitemapSlice):
        source.write(output_path)
        return
    write_document(
        output_path, _source_values(source), "urlset", _native_sitemap_entry,
        *SITEMAP_LIMITS,
    )


def _search_rows(source: _NativeSearchSource):
    if isinstance(source.rows, SearchSink):
        with closing(source.rows.encoded_lines()) as lines:
            yield from map(_search_row_view, islice(lines, source.count))
        return
    yield from map(_search_row_view, source.rows)


def _search_row_view(line):
    view = memoryview(line)
    return view[:-1] if line.endswith(b"\n") else view


def _write_native_search(output_path: Path | StagedOutput, source: _NativeSearchSource) -> None:
    with output_path.open("wb") as out, closing(_search_rows(source)) as rows:
        out.write(b"[\n")
        for index, row in enumerate(rows):
            if index:
                out.write(b",\n")
            out.write(row)
        out.write(b"\n]")


def _write_robots(output_path: Path | StagedOutput, source) -> None:
    output_path.write_text(f"User-agent: *\nAllow: /\nSitemap: {source[0]}\n", encoding="utf-8")


def _build_robots(ctx: BuildCtx, cache, manifest) -> list:
    if not ctx.robots_enabled:
        return []
    url = build_url_from_pattern(ctx.base_url, ctx.url_patterns["sitemap"])
    validate_sitemap_location(url)
    task = _make_native_task(
        source=[url], output_path=ctx.output_dir / "robots.txt", cache=cache,
        cache_key="sitemap:robots", engine=NativeEngine(), writer=_write_robots,
        ctx=ctx, manifest=manifest,
    )
    return [task] if task is not None else []


# ================================================================
# Shared XSLT task plumbing
# ================================================================

def _admitted_tasks(plan):
    for tasks in plan.values():
        if isinstance(tasks, TaskQueue):
            yield from tasks.admitted()
        else:
            yield from _weighted_direct_tasks(tasks)


def _weighted_direct_tasks(tasks):
    for task in tasks:
        if isinstance(task, XsltTask):
            yield WeightedTask(input_bytes(task.spec.xml_input), task)
        else:
            yield task


def _record_planned_output(
    manifest: Optional[_OutputRecorder],
    ctx: BuildCtx,
    cache_key: str,
    output_path: Path | AdmittedOutput,
    route: Route | None = None,
) -> AdmittedOutput:
    output = output_path if isinstance(output_path, AdmittedOutput) else admit_output(ctx, output_path)
    if Path(output.relative).parts[:1] == ("assets",):
        raise ValueError(f"Generated output uses the reserved assets directory: {output.relative}")
    if route is not None and (route.key, route.output_path) != (cache_key, output.relative):
        raise ValueError(f"Route does not match planned output: {output.relative}")
    if manifest is not None:
        manifest.record(cache_key, output.relative, route)
    return output


def _needs_output_rebuild(ctx: BuildCtx, cache_key, cache, fingerprint, output_path: Path) -> bool:
    if ctx.output_migrations is not None and ctx.output_migrations.admitted_requires_rebuild(output_path):
        return True
    return _admitted_rebuild(cache_key, cache, fingerprint, ctx.force, output_path)


def _transform_input_hash(source: Path | bytes | ArticleSnapshot) -> str:
    if isinstance(source, ArticleSnapshot):
        return source.fingerprint
    if isinstance(source, bytes):
        return hashlib.sha256(source).hexdigest()
    return file_hash(source)


def _transform_options_fingerprint(parameters, xml_base_uri):
    fields = ()
    if parameters:
        encoded = json.dumps(parameters, sort_keys=True, separators=(',', ':')).encode()
        fields += (hashlib.sha256(encoded).hexdigest(),)
    if xml_base_uri is not None:
        fields += (xml_base_uri,)
    if parameters and (group := parameters.get('articulous-translation')):
        fields += ([group, parameters.get('articulous-alternates', '')],)
    return fields


def _make_xslt_task(
    *,
    xml_input: Path | bytes | ArticleSnapshot,
    xsl_path: Path,
    xsl_hash: str,        # PERF-01: caller hashes the section's XSL once
    output_path: Path | AdmittedOutput,
    cache: dict,
    cache_key: str,
    engine: TransformEngine,
    ctx: BuildCtx,
    manifest: Optional[_OutputRecorder] = None,
    xml_base_uri: Optional[str] = None,
    parameters: Optional[dict[str, str]] = None,
    route: Route | None = None,
) -> Optional[XsltTask]:
    """
    Return a transform task for an XSLT-driven section, or ``None`` if
    the cache says the output is up to date.

    Captured articles already have a digest and are read only for a queued
    transform. Bytes are hashed directly and file-backed models are hashed
    through their path.

    ``xsl_hash`` is precomputed by the caller so per-section XSL hashing
    is amortised across every page in that section.

    The returned task updates its in-memory cache entry after a successful
    transform. The pipeline saves the cache after the build succeeds;
    a failed transform leaves its prior in-memory entry intact.
    """
    output_path, relpath = _record_planned_output(manifest, ctx, cache_key, output_path, route)
    xml_hash = _transform_input_hash(xml_input)

    fingerprint = (xml_hash, xsl_hash, engine.cache_identity, relpath)
    fingerprint += _transform_options_fingerprint(parameters, xml_base_uri)
    projected = ctx.model_projection is not None and isinstance(xml_input, (bytes, ArticleSnapshot))
    if not projected and not _needs_output_rebuild(ctx, cache_key, cache, fingerprint, output_path):
        return None

    spec = TransformSpec(xml_input, xsl_path, output_path, cache_key, fingerprint, xml_base_uri, parameters or {})
    return XsltTask(spec, engine, ctx, cache)


def _make_native_task(
    *,
    source,
    output_path: Path,
    cache: dict,
    cache_key: str,
    engine: NativeEngine,
    writer: Callable,
    ctx: BuildCtx,
    manifest: Optional[_OutputRecorder] = None,
    route: Route | None = None,
) -> Optional[Callable]:
    output_path, relpath = _record_planned_output(
        manifest, ctx, cache_key, output_path, route,
    )
    fingerprint = (_source_hash(source), engine.cache_identity, relpath)
    if not _needs_output_rebuild(ctx, cache_key, cache, fingerprint, output_path):
        return None

    def task(output_path=output_path):
        if not ctx.dry_run:
            with atomic_output(output_path, generated=True) as staged:
                writer(staged, source)
        update_cache(cache, cache_key, fingerprint)

    invoke = timed(cache_key, task)
    return WeightedTask(len(source), invoke) if isinstance(source, bytes) else invoke


# ================================================================
# Section builders
# ================================================================

def _encode_xml(content: str) -> bytes:
    return content.encode("utf-8")


def _section_runtime(ctx: BuildCtx, section: str) -> tuple[Path, str, TransformEngine]:
    xsl_path = ctx.xsl_for(section)
    engine = require_transform(ctx.engine_for(section))
    revisions = ctx._stylesheets
    if revisions is None:
        return xsl_path, engine.prepare_stylesheet(xsl_path), engine
    key = (id(engine), xsl_path)
    if key not in revisions:
        revisions[key] = engine.prepare_stylesheet(xsl_path)
    return xsl_path, revisions[key], engine


def _append_task(tasks: TaskQueue, task: Optional[XsltTask], skip_message: str) -> None:
    if task is None:
        logging.debug(skip_message)
        return
    tasks.append(task)


def _article_input(art) -> bytes:
    if art.source_xml is None:
        with open_regular_file(art.source_path) as source:
            return source.read()
    if isinstance(art.source_xml, bytes):
        return art.source_xml
    return art.source_xml.read_bytes()


def _article_parameters(art, ctx: BuildCtx) -> dict[str, str]:
    return {
        "articulous-url": art.url,
        "articulous-lang": art.lang,
        "articulous-site": ctx.site_name,
        "articulous-indexing": art.indexing,
        "articulous-translation": art.translation,
        "articulous-alternates": _article_alternates(art, ctx),
        "articulous-jsonld": article_jsonld(art),
        "articulous-title": art.title,
        "articulous-description": art.description,
        "articulous-author": art.author,
        "articulous-image": art.image,
        "articulous-published": art.datetime.isoformat(),
        "articulous-modified": art.modified,
    }


def _article_alternates(art, ctx: BuildCtx) -> str:
    if ctx.translations is None or not art.indexable or not art.translation:
        return ""
    return ctx.translations.markup(art.translation)


def build_articles_section(lang_articles, ctx: BuildCtx, cache, manifest=None, tasks=None):
    """
    Build article pages for one language's article batch.

    The planner supplies a filtered article batch for one
    language. The returned task queue is spooled to a temporary file.
    """
    xsl_path, xsl_hash, engine = _section_runtime(ctx, "articles")
    if tasks is None:
        tasks = TaskQueue(ctx, cache)

    for art in lang_articles:
        relative_path = output_path_from_pattern(
            "articles", section_pattern(ctx, "articles", art.lang), lang=art.lang, slug=art.slug,
        )
        output = admit_output(ctx, ctx.output_dir / relative_path)
        source = art.source_xml
        task = _make_xslt_task(
            xml_input=source if isinstance(source, ArticleSnapshot) else _article_input(art),
            parameters=_article_parameters(art, ctx),
            xml_base_uri=art.source_base_uri or art.source_path.resolve().as_uri(),
            xsl_path=xsl_path,
            xsl_hash=xsl_hash,
            output_path=output,
            cache=cache,
            cache_key=f"article:{art.lang}:{art.slug}",
            route=Route(f'article:{art.lang}:{art.slug}', 'articles', art.url,
                        output.relative, art.lang, 'article', art.policy.sitemap),
            engine=engine,
            ctx=ctx,
            manifest=manifest,
        )
        _append_task(tasks, task, f"Skipping unchanged article: {art.slug}")

    return tasks


def build_index_section(lang_articles, lang: str, ctx: BuildCtx, cache, manifest=None, tasks=None, *, pages=None):
    """Build paginated index pages for one language."""
    xsl_path, xsl_hash, engine = _section_runtime(ctx, "index")
    if tasks is None:
        tasks = TaskQueue(ctx, cache)

    if pages is None:
        pages = build_index_models(lang_articles, lang, ctx)
    for page in pages:
        xml_bytes = _encode_xml(_index_doc(page, ctx.site_name))
        output = admit_output(ctx, ctx.output_dir / page.output_path)
        cache_key = f"index:{page.lang}:{page.page}"
        task = _make_xslt_task(
            xml_input=xml_bytes,
            xsl_path=xsl_path,
            xsl_hash=xsl_hash,
            output_path=output,
            cache=cache,
            cache_key=cache_key,
            route=Route(cache_key, 'index', page.url, output.relative, page.lang, 'listing'),
            engine=engine,
            ctx=ctx,
            manifest=manifest,
        )
        _append_task(tasks, task, f"Skipping unchanged index page {page.page}")

    return tasks


def _tag_cache_key(page) -> str:
    key = f"tag:{page.lang}:{page.tag_slug}"
    return key if page.page == 1 else f"{key}/page/{page.page}"


def build_tags_section(lang_articles, lang: str, ctx: BuildCtx, cache, manifest=None, tasks=None, *, pages=None):
    """Build tag pages for one language."""
    xsl_path, xsl_hash, engine = _section_runtime(ctx, "tags")
    if tasks is None:
        tasks = TaskQueue(ctx, cache)

    if pages is None:
        pages = _iter_tag_pages(lang_articles, lang, ctx, paginate=ctx.paginate_tags)
    for page in pages:
        xml_bytes = _encode_xml(_tag_doc(page, ctx.site_name))
        output = admit_output(ctx, ctx.output_dir / page.output_path)
        cache_key = _tag_cache_key(page)
        task = _make_xslt_task(
            xml_input=xml_bytes,
            xsl_path=xsl_path,
            xsl_hash=xsl_hash,
            output_path=output,
            cache=cache,
            cache_key=cache_key,
            route=Route(cache_key, 'tags', page.url, output.relative, page.lang, 'listing'),
            engine=engine,
            ctx=ctx,
            manifest=manifest,
        )
        _append_task(
            tasks, task,
            f"Skipping unchanged tag page: {page.lang}/{page.tag_slug}",
        )

    return tasks


def build_rss_section(projection, ctx: BuildCtx, cache, manifest=None, tasks=None):
    """Build the feeds selected by the projection, newest first."""
    if tasks is None:
        tasks = []
    if projection.rss_by_lang is None:
        articles = _rss_sorted_from_heap(projection.rss_heap)
        tasks.extend(_build_rss_feed(articles, ctx, cache, manifest))
        return tasks
    # Every enabled language gets a feed, so a reader can subscribe before the
    # first article in that language exists.
    for lang in ctx.languages:
        articles = _rss_sorted_from_heap(projection.rss_by_lang.get(lang, ()))
        tasks.extend(_build_rss_feed(articles, ctx, cache, manifest, lang))
    return tasks


def _build_rss_feed(articles, ctx: BuildCtx, cache, manifest, lang=None) -> list:
    feed = build_rss_model(articles, ctx, lang)
    xml_bytes = _encode_xml(_rss_doc(feed, ctx.site_name, lang))
    return _single_xslt_section(
        "rss", xml_bytes, ctx.output_dir / feed.output_path,
        "rss" if lang is None else f"rss:{lang}",
        "Skipping unchanged RSS feed", ctx, cache, manifest,
    )


def _single_xslt_section(
    section: str,
    xml_input,
    output_path: Path,
    cache_key: str,
    skip_message: str,
    ctx: BuildCtx,
    cache,
    manifest,
) -> list:
    xsl_path, xsl_hash, engine = _section_runtime(ctx, section)
    task = _make_xslt_task(
        xml_input=xml_input,
        xsl_path=xsl_path,
        xsl_hash=xsl_hash,
        output_path=output_path,
        cache=cache,
        cache_key=cache_key,
        engine=engine,
        ctx=ctx,
        manifest=manifest,
    )
    if task is None:
        logging.debug(skip_message)
        return []
    return [task]


def _single_native_section(
    section: str,
    source,
    output_path: Path,
    writer: Callable,
    ctx: BuildCtx,
    cache,
    manifest,
) -> list:
    engine = ctx.engine_for(section)
    assert isinstance(engine, NativeEngine)
    task = _make_native_task(
        source=source,
        output_path=output_path,
        cache=cache,
        cache_key=section,
        engine=engine,
        writer=writer,
        ctx=ctx,
        manifest=manifest,
    )
    if task is None:
        logging.debug(f"Skipping unchanged {section}")
        return []
    return [task]


def _prepared_sitemap_source(source):
    if isinstance(source, SitemapSink):
        with closing(source.encoded_lines()) as lines:
            for line in lines:
                yield PreparedSitemapEntry(json.loads(line), line)
        return
    yield from _source_values(source)


def _validated_sitemap_source(base_url: str, sitemap_url: str, source):
    validate_sitemap_location(base_url)
    validate_sitemap_location(sitemap_url)
    sitemap = urlsplit(sitemap_url)
    origin = url_origin(sitemap)
    prefix = sitemap.path.rsplit("/", 1)[0] + "/"
    for entry in source:
        value = entry.value if isinstance(entry, PreparedSitemapEntry) else entry
        url, _ = _sitemap_entry(value)
        validate_sitemap_location(url)
        location = urlsplit(url)
        if url_origin(location) != origin or not (location.path or "/").startswith(prefix):
            raise ValueError(f"Sitemap URL is outside its host or directory scope: {url}")
        yield entry


def _require_workspace(workspace):
    if not isinstance(workspace, TempWorkspace):
        raise TypeError("workspace must be a TempWorkspace")


def build_sitemap_section(urls, ctx: BuildCtx, cache, workspace=None, manifest=None):
    """Build sitemap.xml from a streamed list of URL strings."""
    if workspace is not None:
        _require_workspace(workspace)
    sitemap = build_sitemap_model([], ctx)
    if isinstance(ctx.engine_for("sitemap"), NativeEngine):
        if workspace is not None:
            with closing(_prepared_sitemap_source(urls)) as source:
                with closing(_validated_sitemap_source(ctx.base_url, sitemap.url, source)) as validated:
                    return _build_partitioned_sitemap(validated, sitemap, ctx, cache, workspace, manifest)
        with closing(_validated_sitemap_source(ctx.base_url, sitemap.url, _source_values(urls))) as validated:
            source = [value.copy() if isinstance(value, dict) else value for value in validated]
        return _single_native_section(
            "sitemap", source, ctx.output_dir / sitemap.output_path,
            _write_native_sitemap, ctx, cache, manifest,
        )
    if isinstance(urls, SitemapSink):
        assert isinstance(workspace, TempWorkspace)
        attrs = f" site={_xml_attr(ctx.site_name)} self={_xml_attr(sitemap.url)}"
        xml_input = _write_sitemap_model_file(workspace, attrs, urls)
    else:
        sitemap = build_sitemap_model(urls, ctx)
        xml_input = _encode_xml(_sitemap_doc(sitemap, ctx.site_name))
    return _single_xslt_section(
        "sitemap", xml_input, ctx.output_dir / sitemap.output_path,
        "sitemap", "Skipping unchanged sitemap", ctx, cache, manifest,
    )


@dataclass(frozen=True)
class _SitemapIndex:
    sitemap: Sitemap
    shards: tuple[SitemapSlice, ...]

    def entry(self, index, shard):
        stem = self.sitemap.output_path.stem[:40]
        filename = f"{stem}-{index:05d}-{shard.fingerprint}.xml"
        prefix = self.sitemap.url.rsplit("/", 1)[0] + "/"
        return filename, prefix + quote(filename, safe="")

    def __iter__(self):
        for index, shard in enumerate(self.shards, 1):
            yield self.url(index, shard)

    def url(self, index, shard):
        return self.entry(index, shard)[1]


def _build_partitioned_sitemap(source, sitemap, ctx, cache, workspace, manifest):
    index = _SitemapIndex(sitemap, ())
    shards = partition_sitemap(workspace, source, *SITEMAP_LIMITS, index_url=index.url)
    if len(shards) == 1:
        return _single_native_section(
            "sitemap", shards[0], ctx.output_dir / sitemap.output_path,
            _write_native_sitemap, ctx, cache, manifest,
        )
    tasks = []
    index_source = replace(index, shards=tuple(shards))
    for index, shard in enumerate(shards, start=1):
        filename, url = index_source.entry(index, shard)
        validate_sitemap_location(url)
        task = _make_native_task(
            source=shard, output_path=ctx.output_dir / sitemap.output_path.parent / filename,
            cache=cache, cache_key=f"sitemap:shard:{index}", engine=ctx.engine_for("sitemap"),
            writer=_write_native_sitemap, ctx=ctx, manifest=manifest,
        )
        if task is not None:
            tasks.append(task)
    tasks.extend(_single_native_section(
        "sitemap", index_source, ctx.output_dir / sitemap.output_path, write_index, ctx, cache, manifest,
    ))
    return [_sequential_tasks(tasks)] if tasks else []


def _sequential_tasks(tasks):
    def run():
        for task in tasks:
            task()
    return run


def build_search_section(items, ctx: BuildCtx, cache, workspace=None, manifest=None):
    """Build the search output with the configured native or XSLT engine."""
    if workspace is not None:
        _require_workspace(workspace)
    index = build_search_model([], ctx)
    if isinstance(ctx.engine_for("search"), NativeEngine):
        source = _native_search_source(items)
        return _single_native_section(
            "search", source, ctx.output_dir / index.output_path,
            _write_native_search, ctx, cache, manifest,
        )
    if isinstance(items, SearchSink):
        assert isinstance(workspace, TempWorkspace)
        attrs = f" site={_xml_attr(ctx.site_name)}"
        items.flush()
        xml_input = _write_search_model_file(workspace, attrs, items)
    else:
        index = build_search_model(items, ctx)
        xml_input = _encode_xml(_search_doc(index, ctx.site_name))
    return _single_xslt_section(
        "search", xml_input, ctx.output_dir / index.output_path,
        "search", "Skipping unchanged search index", ctx, cache, manifest,
    )


# ================================================================
# Streaming dispatch
# ================================================================

def _default_sections():
    return frozenset(SECTION_NAMES)


@dataclass
class StreamProjection:
    sitemap_urls: SitemapSink
    search_items: SearchSink
    rss_heap: list
    total: int
    # Filled instead of rss_heap when the site publishes one feed per language.
    rss_by_lang: dict | None = None
    skipped_by_publication: dict = field(default_factory=dict)
    articles_by_lang: ArticleStore | None = None
    listings_by_lang: ArticleStore | None = None
    sections: frozenset[str] = field(default_factory=_default_sections)
    sitemap_listings: bool = False
    translations: Optional[TranslationStore] = None
    shared_listing_counts: dict[str, int] | None = None
    article_counts: dict[str, int] = field(default_factory=dict)
    captured_batches: Callable[[str], SortedArticleBatch] | None = None

    def sorted_article_batch(self, lang):
        if self.captured_batches is None:
            return _sorted_store_articles(self.articles_by_lang, lang)
        count = self.article_counts.get(lang, 0)
        if count == 0:
            return ()
        return _FilteredArticles(self.captured_batches(lang), count, attrgetter("policy.page"))

    def listing_batch(self, lang, articles):
        if self.shared_listing_counts is None:
            return _sorted_store_articles(self.listings_by_lang, lang)
        count = self.shared_listing_counts.get(lang, 0)
        if not count:
            return []
        return articles if len(articles) == count else _FilteredArticles(articles, count, attrgetter("policy.listing"))


class BuildPlan(dict):
    def __init__(self, plan: dict, projection: StreamProjection):
        super().__init__(plan)
        self.projection = projection
        self._queues_closed = False
        self._projection_closed = False

    def close_queues(self):
        if not self._queues_closed:
            _close_task_queues(self)
            self._queues_closed = True

    def _close_projection(self):
        if not self._projection_closed:
            _cleanup_stream_projection(self.projection)
            self._projection_closed = True

    def close(self):
        try:
            self.close_queues()
        finally:
            self._close_projection()

    def render(self, ctx):
        try:
            _run_plan(self, ctx)
        finally:
            self._close_projection()


class _BuildSelection(NamedTuple):
    only_sections: frozenset[str]
    only_langs: frozenset[str]
    only_slugs: frozenset[str]

    @classmethod
    def from_request(cls, request: BuildOptions):
        return cls(frozenset(request.only_sections or ()), frozenset(request.only_langs or ()),
                   frozenset(request.only_slugs or ()))


def _passes_cli_filters(art, cli) -> bool:
    if cli.only_langs and art.lang not in cli.only_langs:
        return False
    if cli.only_slugs and art.slug not in cli.only_slugs:
        return False
    return True


def _projection_sections(cli, collect_cross: bool, collect_articles: bool) -> frozenset[str]:
    enabled = set()
    if collect_cross:
        enabled.update(CROSS_LANG_SECTIONS)
    if collect_articles:
        enabled.update(PER_LANG_SECTIONS)
    return frozenset(enabled.intersection(cli.only_sections or SECTION_NAMES))


def _listing_storage(workspace, sections, sitemap_listings, cli):
    if not (sitemap_listings or sections.intersection({"index", "tags"})):
        return None, None
    if "articles" in sections and not (cli.only_langs or cli.only_slugs):
        return None, {}
    return ArticleStore(workspace), None


def _spool_article_pages(ctx, sections):
    return "articles" in sections and ctx.captured_batches is None


def _stream_projections(
    stream_factory,
    cli,
    ctx: BuildCtx,
    workspace: TempWorkspace | None = None,
    *,
    cache=None,
    check_route=None,
    collect_cross: bool = True,
    collect_articles: bool = False,
) -> StreamProjection:
    """
    Single article pass with complete shared projections.

    Sitemap/search use disk-backed sinks and RSS uses a bounded heap.
    Unfiltered listings borrow the sorted article batch. Filtered builds
    spool complete listings separately from selected article snapshots.
    """
    workspace = workspace or TempWorkspace()
    sections = _projection_sections(cli, collect_cross, collect_articles)
    per_language = "rss" in sections and section_is_per_lang("rss", ctx.url_patterns["rss"])
    article_store = ArticleStore(workspace, cache) if _spool_article_pages(ctx, sections) else None
    sitemap_listings = ctx.sitemap_listings and "sitemap" in sections
    listing_store, listing_counts = _listing_storage(workspace, sections, sitemap_listings, cli)
    projection = StreamProjection(
        SitemapSink(workspace), SearchSink(workspace), [], 0,
        rss_by_lang={} if per_language else None,
        articles_by_lang=article_store,
        listings_by_lang=listing_store,
        shared_listing_counts=listing_counts,
        captured_batches=ctx.captured_batches,
        sections=sections,
        sitemap_listings=sitemap_listings,
        translations=TranslationStore() if "articles" in sections else None,
    )
    try:
        _fill_projection(projection, stream_factory, cli, ctx, check_route)
    except BaseException:
        _cleanup_stream_projection(projection)
        raise
    return projection


def _declared_page_routes(ctx):
    for page in ctx.extra_pages:
        validate_page_url(page, ctx.base_url)
        yield page.route


def _append_extra_sitemap(projection, ctx, check_route):
    for route in chain(_declared_page_routes(ctx), ctx.retained_page_routes):
        if 'sitemap' in projection.sections and route.included(ctx.sitemap_listings):
            if check_route is not None:
                check_route(route.url)
            projection.sitemap_urls.append_url(route.url)


def _collect_extra_plan(ctx, cache, manifest, tasks):
    engines: dict[str, TransformEngine] = {}
    fingerprints: dict[tuple[str, Path], str] = {}
    for page in ctx.extra_pages:
        if page.engine not in engines:
            engines[page.engine] = _extra_page_engine(ctx, page.engine)
        engine = engines[page.engine]
        xsl_path = Path(os.path.abspath(page.stylesheet))
        key = (page.engine, xsl_path)
        if key not in fingerprints:
            fingerprints[key] = engine.prepare_stylesheet(xsl_path)
        task = _make_xslt_task(
            xml_input=page.model, xsl_path=xsl_path, xsl_hash=fingerprints[key],
            output_path=ctx.output_dir / page.route.output_path, cache=cache,
            cache_key=page.route.key, engine=engine, ctx=ctx, manifest=manifest, route=page.route,
        )
        if task is not None:
            tasks.append(task)
    return tasks


def _extra_page_engine(ctx, name):
    engine = make_engine(name, ctx.saxonc_bin)
    if ctx.stylesheet_capture is not None:
        engine = ctx.stylesheet_capture.wrap(engine)
    return require_transform(engine)


def _write_extra_artifact(output, content):
    with output.open('wb') as destination:
        destination.write(content)


def build_artifacts_section(artifacts, ctx, cache, manifest):
    tasks = []
    for artifact in artifact_values(artifacts):
        path = artifact.output_path
        route = Route('artifact:' + path, 'artifacts', ctx.base_url.rstrip('/') + '/' + quote(path, safe='/'),
                      path, category='excluded', sitemap=False)
        task = _make_native_task(source=artifact.content, output_path=ctx.output_dir / path,
                                 cache=cache, cache_key=route.key, engine=NativeEngine(),
                                 writer=_write_extra_artifact, ctx=ctx, manifest=manifest, route=route)
        if task is not None:
            tasks.append(task)
    return tasks


def _observed_listings(pages, projection, check_route):
    for page in pages:
        if check_route is not None:
            check_route(page.url)
        projection.sitemap_urls.append_url(page.url)
        yield page


def _has_language_work(projection, lang, listings, ctx):
    return bool(projection.article_counts.get(lang, 0) or listings or ctx.index_options.include_empty)


def _shared_listings_for_language(plan, ctx, cache, projection, lang, listings, selected, want, check_route):
    records = _ListingRecords()
    indexes = _observed_listings(build_index_models(listings, lang, ctx), projection, check_route)
    if selected and want("index"):
        build_index_section(listings, lang, ctx, cache, records,
                            _tasks_for(plan, "index", ctx, cache), pages=indexes)
    else:
        for _ in indexes:
            pass
    tags = _observed_listings(_iter_tag_pages(listings, lang, ctx, paginate=ctx.paginate_tags), projection, check_route)
    if selected and want("tags"):
        build_tags_section(listings, lang, ctx, cache, records,
                           _tasks_for(plan, "tags", ctx, cache), pages=tags)
    else:
        for _ in tags:
            pass
    return records


def _prepare_shared_listings(plan, projection, cli, ctx, cache, want, check_route):
    if not projection.sitemap_listings:
        return None
    pending = {}
    for lang in ctx.languages:
        articles = None
        if projection.shared_listing_counts is not None:
            articles = projection.sorted_article_batch(lang)
        listings = projection.listing_batch(lang, articles)
        selected = not cli.only_langs or lang in cli.only_langs
        selected = selected and _has_language_work(projection, lang, listings, ctx)
        records = _shared_listings_for_language(plan, ctx, cache, projection, lang, listings, selected, want, check_route)
        if selected:
            pending[lang] = (records, articles)
        if projection.listings_by_lang is not None:
            listings.discard_chunks()
    return pending


def _fill_projection(projection: StreamProjection, stream_factory, cli, ctx, check_route) -> None:
    for seq, art in enumerate(stream_factory()):
        if projection.translations is not None:
            projection.translations.add(art, _passes_cli_filters(art, cli))
        if not art.policy.page:
            if _passes_cli_filters(art, cli):
                _record_skipped_publication(projection, art)
            continue
        if check_route is not None and _article_route_used(projection, art, cli):
            check_route(art.url)
        _record_projection_article(projection, art, cli)
        _record_metadata(projection, cli, ctx, seq, art)
    if check_route is not None:
        _check_rss_routes(projection, cli, check_route)


def _record_metadata(projection, cli, ctx, seq, art):
    feed = "rss" in projection.sections and ctx.rss_items > 0 and art.policy.rss
    listing = _needs_listing(projection, cli, art)
    if art.source_xml is not None and (feed or (listing and projection.listings_by_lang is not None)):
        art = replace(art, source_xml=None)
    if listing:
        _record_listing(projection, art)
    if feed:
        _add_rss_article(projection, ctx, (art.datetime, -seq, art))


def _check_rss_routes(projection, cli, check_route):
    heaps = (projection.rss_heap,) if projection.rss_by_lang is None else projection.rss_by_lang.values()
    for heap in heaps:
        for _, _, art in heap:
            if not _article_route_used(projection, art, cli):
                check_route(art.url)


def _add_rss_article(projection, ctx, entry):
    if projection.rss_by_lang is not None:
        heap = projection.rss_by_lang.setdefault(entry[2].lang, [])
    else:
        heap = projection.rss_heap
    _push_rss_entry(heap, entry, ctx.rss_items)


def _article_route_used(projection, art, cli):
    sections = projection.sections
    return (("sitemap" in sections and art.policy.sitemap)
            or ("search" in sections and art.policy.search)
            or ("articles" in sections and _passes_cli_filters(art, cli))
            or _listing_uses_article(projection, art, cli))


def _listing_uses_article(projection, art, cli):
    if not art.policy.listing or (cli.only_langs and art.lang not in cli.only_langs):
        return False
    if "index" in projection.sections:
        return True
    return "tags" in projection.sections and any(map(normalize_slug, art.tags))


def _record_skipped_publication(projection: StreamProjection, art) -> None:
    name = art.publication_state.name
    projection.skipped_by_publication[name] = (
        projection.skipped_by_publication.get(name, 0) + 1
    )


def _record_projection_article(projection: StreamProjection, art, cli):
    if _passes_cli_filters(art, cli):
        projection.total += 1
        counts = projection.article_counts
        counts[art.lang] = counts.get(art.lang, 0) + 1
        if projection.articles_by_lang is not None:
            projection.articles_by_lang.append(art.lang, art)
    _add_cross_projection(projection, art)


def _needs_listing(projection, cli, art):
    if projection.shared_listing_counts is None and projection.listings_by_lang is None:
        return False
    return art.policy.listing and (projection.sitemap_listings or not cli.only_langs or art.lang in cli.only_langs)


def _record_listing(projection, art):
    if projection.shared_listing_counts is not None:
        counts = projection.shared_listing_counts
        counts[art.lang] = counts.get(art.lang, 0) + 1
    else:
        projection.listings_by_lang.append(art.lang, art)


def _add_cross_projection(projection: StreamProjection, art) -> None:
    if "sitemap" in projection.sections and art.policy.sitemap:
        projection.sitemap_urls.append_url(art.url, art.modified)
    if "search" in projection.sections and art.policy.search:
        item = {
            "title": art.title,
            "description": art.description,
            "url": art.url,
            "tags": list(art.tags),
        }
        projection.search_items.append_item(item)


def _push_rss_entry(rss_heap: list, entry: tuple, limit: int) -> None:
    if len(rss_heap) < limit:
        heapq.heappush(rss_heap, entry)
    elif entry > rss_heap[0]:
        heapq.heapreplace(rss_heap, entry)


def _rss_sorted_from_heap(rss_heap) -> list:
    """Newest-first list extracted from the min-heap."""
    return [art for _, _, art in sorted(rss_heap, reverse=True)]


def _collect_cross_lang_plan(
    plan, projection: StreamProjection, ctx, cache, want, workspace, manifest,
) -> None:
    """Plan cross-language sections from the completed projections."""
    if want("rss"):
        queue = _tasks_for(plan, "rss", ctx, cache)
        build_rss_section(projection, ctx, cache, manifest, tasks=queue)
    if want("sitemap"):
        plan["sitemap"] = build_sitemap_section(
            projection.sitemap_urls, ctx, cache, workspace, manifest,
        )
        plan["sitemap"].extend(_build_robots(ctx, cache, manifest))
    if want("search"):
        plan["search"] = build_search_section(
            projection.search_items, ctx, cache, workspace, manifest,
        )


def _sorted_store_articles(store: ArticleStore | None, lang: str):
    if store is None:
        return []
    return store.sorted(lang)


def _tasks_for(plan: dict, section: str, ctx: BuildCtx, cache) -> TaskQueue:
    if section not in plan:
        plan[section] = TaskQueue(ctx, cache)
    return plan[section]


def _add_per_lang_tasks(
    plan: dict, lang_articles, listing_articles, lang, ctx, cache, want, manifest, prepared=None,
) -> None:
    if want("articles"):
        build_articles_section(
            lang_articles, ctx, cache, manifest, _tasks_for(plan, "articles", ctx, cache),
        )
    if prepared is not None:
        prepared.replay(manifest)
        return
    if want("index"):
        build_index_section(
            listing_articles, lang, ctx, cache, manifest, _tasks_for(plan, "index", ctx, cache),
        )
    if want("tags"):
        build_tags_section(
            listing_articles, lang, ctx, cache, manifest, _tasks_for(plan, "tags", ctx, cache),
        )


def _collect_per_lang_plan(
    plan: dict, projection: StreamProjection, cli, ctx: BuildCtx, cache, want, manifest, prepared,
) -> None:
    """Plan per-language sections from the spooled article/listing stores."""
    for lang in ctx.languages:
        if cli.only_langs and lang not in cli.only_langs:
            continue
        if prepared is not None and lang not in prepared:
            continue
        records, articles = prepared.pop(lang) if prepared is not None else (None, None)
        if articles is None:
            articles = _article_page_batch(projection, lang, manifest)
        listings = [] if records is not None else projection.listing_batch(lang, articles)
        _plan_language(plan, articles, listings, lang, ctx, cache, want, manifest, records)


def _article_page_batch(projection, lang, manifest):
    if projection.captured_batches is not None:
        return projection.sorted_article_batch(lang)
    store = projection.articles_by_lang
    if store is None:
        return ()
    if projection.shared_listing_counts is not None or (manifest is not None and manifest.retains_route_order()):
        return store.sorted(lang)
    return store.raw_spool(lang) or ()


def _plan_language(plan, articles, listings, lang, ctx, cache, want, manifest, records):
    if articles or listings or records is not None or ctx.index_options.include_empty:
        _add_per_lang_tasks(plan, articles, listings, lang, ctx, cache, want, manifest, records)
    if isinstance(articles, SortedArticleBatch):
        articles.discard_chunks()
    if listings is not articles and isinstance(listings, SortedArticleBatch):
        listings.discard_chunks()


def _translation_context(projection, cli, ctx):
    if projection.translations is None:
        return ctx
    ctx = replace(ctx, translations=projection.translations)
    if cli.only_langs or cli.only_slugs:
        def selected(key):
            return _selected_output_key(key, cli)
        projection.translations.validate_filters(ctx.previous_translations, selected)
    return ctx


def _collect_explicit_outputs(plan, ctx, cache, manifest):
    if ctx.extra_pages:
        _collect_extra_plan(ctx, cache, manifest, _tasks_for(plan, 'pages', ctx, cache))
    if ctx.extra_artifacts:
        plan['artifacts'] = build_artifacts_section(ctx.extra_artifacts, ctx, cache, manifest)


def _collect_tasks(
    stream_factory, cli, ctx: BuildCtx, cache, workspace: TempWorkspace, manifest=None,
) -> BuildPlan:
    """
    Stream the article set and dispatch every requested section.

    Returns a dict-like plan ready for parallel execution.
    """
    _require_workspace(workspace)
    sections = frozenset(cli.only_sections or SECTION_NAMES)
    with projection_route_check(cli, sections, ctx.sitemap_listings) as check_route:
        return _plan_sections(stream_factory, cli, ctx, cache, workspace, manifest, sections, check_route)


def _plan_sections(stream_factory, cli, ctx, cache, workspace, manifest, sections, check_route):
    want = sections.__contains__
    plan: dict = {}
    need_cross = any(want(s) for s in CROSS_LANG_SECTIONS)
    need_per_lang = any(want(s) for s in PER_LANG_SECTIONS)
    projection = _stream_projections(
        stream_factory,
        cli,
        ctx,
        workspace,
        cache=cache, check_route=check_route, collect_cross=need_cross,
        collect_articles=need_per_lang,
    )
    try:
        logging.info("Discovered %d article(s) after filters", projection.total)
        ctx = replace(_translation_context(projection, cli, ctx), _stylesheets={})
        prepared = _prepare_shared_listings(plan, projection, cli, ctx, cache, want, check_route)
        _append_extra_sitemap(projection, ctx, check_route)
        if need_cross:
            _collect_cross_lang_plan(plan, projection, ctx, cache, want, workspace, manifest)
        if need_per_lang:
            _collect_per_lang_plan(
                plan, projection, cli, ctx, cache, want, manifest, prepared,
            )
        _collect_explicit_outputs(plan, ctx, cache, manifest)
    except BaseException:
        BuildPlan(plan, projection).close()
        raise
    sections = (*CROSS_LANG_SECTIONS, *PER_LANG_SECTIONS, "pages", "artifacts")
    return BuildPlan({section: plan[section] for section in sections if section in plan}, projection)


def _article_stream_factory(ctx: BuildCtx, stats: ArticleStats, evaluated_at=None):
    url_builder = _article_url_builder(ctx)
    allowed_langs = frozenset(ctx.languages)
    evaluated_at = evaluated_at or datetime.now(timezone.utc)

    def stream_factory():
        with closing(iter_articles(
            ctx.content_dir,
            default_lang=ctx.default_language,
            url_builder=url_builder,
            allowed_langs=allowed_langs,
            stats=stats,
        )) as source:
            for article in source:
                state = replace(article.publication_state, evaluated_at=evaluated_at)
                yield replace(article, publication=state)

    return stream_factory


def _run_plan(plan: BuildPlan, ctx: BuildCtx) -> None:
    try:
        _execute_plan(plan, ctx)
    finally:
        plan.close_queues()


def _close_task_queues(plan: dict) -> None:
    with ExitStack() as cleanup:
        for tasks in reversed(plan.values()):
            if isinstance(tasks, TaskQueue):
                cleanup.callback(tasks.close)


def _execute_plan(plan: dict, ctx: BuildCtx) -> None:
    total = sum(len(tasks) for tasks in plan.values())
    if not total:
        logging.info("Nothing to build — all pages up to date.")
        return
    logging.info(f"Build plan: {total} task(s) across {len(plan)} section(s)")
    for section, tasks in plan.items():
        logging.info(f"  {section}: {len(tasks)} task(s)")
    t0 = time.perf_counter()
    run_parallel_tasks(
        _admitted_tasks(plan), _resolve_parallelism(ctx), collect_results=False,
        max_inflight_bytes=_RENDER_INPUT_BUDGET,
    )
    elapsed = time.perf_counter() - t0
    rate = f" ({total / elapsed:.1f} task/s)" if elapsed > 0 else ""
    logging.info(f"Ran {total} task(s) in {elapsed:.2f}s{rate}")


def _log_article_stats(stats: ArticleStats, projection: StreamProjection) -> None:
    logging.info(
        f"Article scan: {stats.scanned} file(s), {stats.parsed} parsed, "
        f"{stats.skipped} invalid"
    )
    for state, count in sorted(projection.skipped_by_publication.items()):
        logging.info(f"Article scan: {count} {state} article(s) skipped")


def _load_build_cache(cache_path: Path, output_dir: Path, partitioned=False) -> tuple[TrackedCache, dict]:
    stored = load_cache(cache_path)
    root = str(output_dir.resolve())
    roots = selected_roots(stored, root, partitioned)
    data = roots.get(root)
    cache = TrackedCache(data if last_used(data) is not None else {})
    if "__routes__" in cache or "__outputs__" in cache:
        cache.clear()
    return cache, roots


def _extra_output_keys(ctx):
    return {page.route.key for page in ctx.extra_pages} | {
        'artifact:' + artifact.output_path for artifact in ctx.extra_artifacts
    }


def _retained_outputs(cli, old_manifest: dict, extra_keys=()) -> dict:
    return {} if _can_prune_outputs(cli) else {
        path: key for path, key in old_manifest.items()
        if key not in extra_keys and not _selected_output_key(key, cli)
    }


def _validate_retained_outputs(ctx: BuildCtx, retained, current_manifest) -> set[Path] | None:
    if not retained:
        return None
    root = ctx.output_dir.resolve()
    checked: set[Path] = set()
    for relpath in retained:
        current_manifest.reserve_path(relpath)
    for relpath in chain(retained, current_manifest.values()):
        _manifest_target(root, relpath, checked)
    return checked


def _next_output_paths(old_manifest, current_manifest, retained):
    retained.update((path, key) for key, path in current_manifest.items())
    return old_manifest if old_manifest == retained else retained


@dataclass(frozen=True)
class _OutputUpdate:
    previous_generation: str | None
    previous_translations: dict
    paths: _OutputPaths
    routes: Mapping[str, Route]
    planned: Collection[str]
    unchanged_file: list[int] | None


def _published_translations(outputs, cache):
    if cache['__generation__'] == outputs.previous_generation:
        return outputs.previous_translations
    history = {key: pair for key, pair in outputs.previous_translations.items()
               if key not in outputs.planned and key in outputs.routes}
    history.update(translation_history(cache, outputs.planned))
    return history


def _save_fingerprints(ctx, cache, roots, selected):
    activity = CacheActivity(selected.path, selected.base)
    try:
        if not refresh_output_cache(roots, str(ctx.output_dir.resolve()), cache, ctx.cache_retention_days, activity):
            logging.debug("Cache unchanged — skipping save")
            return True
        activity.prepare_retirement()
    except OSError as error:
        logging.warning("Cache activity update failed: %s", error)
        return False
    return save_cache(selected.path, cache_payload(selected, roots))


def _finalize_cache(ctx, cache, roots, outputs, selected, checked_parents) -> None:
    outputs.paths.prune(ctx, cache, checked_parents)
    if not _save_fingerprints(ctx, cache, roots, selected):
        logging.warning("Cache save failed; retry without --only, --lang or --slug for recovery")
        return
    if not ownership_file_matches(ctx.output_dir, outputs.unchanged_file):
        save_ownership(ctx.output_dir, outputs.paths.current, routes=outputs.routes, generation=cache['__generation__'],
                       translations=_published_translations(outputs, cache))
    finish_cache_update(selected, ctx.cache_retention_days, ctx.partition_cache, roots=roots)


def _cache_path_for(ctx: BuildCtx, project_root: Path) -> Path:
    """Resolve the cache file path. ``ctx.cache_file`` is already a bare
    filename (see :func:`build_ctx_from_config`)."""
    return (project_root / ctx.cache_file).resolve()


def _lock_path_for(ctx: BuildCtx, project_root: Path) -> Path:
    output = ctx.output_dir.resolve()
    lock = output.parent / f".{output.name}.articulous.lock"
    if _cache_path_for(ctx, project_root).resolve() == lock:
        raise ValueError("Cache file must not alias the output build lock")
    return lock


@contextmanager
def _cache_build_lock(cache, output_lock):
    with lock_file(cache_lock_path(cache)), lock_file(output_lock):
        yield


def _resolve_parallelism(ctx: BuildCtx) -> WorkerCount:
    return _worker_count(ctx.parallelism)


def _can_prune_outputs(cli) -> bool:
    return not (cli.only_sections or cli.only_langs or cli.only_slugs)


def _selected_output_key(key: str, cli) -> bool:
    prefix, _, tail = key.partition(":")
    section = {"article": "articles", "tag": "tags"}.get(prefix, prefix)
    if section not in (cli.only_sections or SECTION_NAMES):
        return False
    if prefix in ("article", "index", "tag"):
        lang, _, slug = tail.rpartition(":")
        if cli.only_langs and lang not in cli.only_langs:
            return False
        return prefix != "article" or not cli.only_slugs or slug in cli.only_slugs
    return True


def _require_manifest_parent(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"Manifest output ancestor is a symlink: {path}")


def _manifest_target(root: Path, relpath: str, checked: set[Path] | None = None) -> Path:
    rel = Path(relpath)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Manifest output path must be relative without traversal: {relpath}")
    for parent in rel.parents:
        if checked is not None and parent in checked:
            break
        _require_manifest_parent(root / parent)
        if checked is not None:
            checked.add(parent)
    return root / rel


def _delete_output_file(path: Path, root: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        raise ValueError(f"Owned output file became a directory; refusing deletion: {path}")
    try:
        path.unlink(missing_ok=True)
    except NotADirectoryError:
        return
    remove_empty_parents(path, root)


class _OutputPaths:
    def __init__(self, previous: dict, current: dict, manifest: OutputManifest):
        self.current = current
        self.stale: list[str] = []
        self.retired_keys: set[str] = set()
        if previous is not current:
            self.stale = sorted(path for path in previous.keys() - current.keys() if not manifest.overlaps_path(path))
            self.retired_keys = set(previous.values()) - set(current.values())

    def prune(self, ctx: BuildCtx, cache: dict, checked_parents: set[Path] | None = None) -> None:
        root = ctx.output_dir.resolve()
        _validate_current_parents(root, self.current, checked_parents)
        if self.stale:
            _remove_stale_paths(root, self.stale)
        for key in self.retired_keys:
            cache.pop(key, None)


def _validate_current_parents(root: Path, manifest: dict, checked_parents) -> None:
    if checked_parents is not None:
        for parent in checked_parents:
            _require_manifest_parent(root / parent)
        return
    checked: set[Path] = set()
    for relpath in manifest:
        _manifest_target(root, relpath, checked)


def _remove_stale_paths(root: Path, stale_paths: list[str]) -> None:
    for relpath in stale_paths:
        try:
            target = _manifest_target(root, relpath)
        except ValueError as e:
            logging.warning(f"Skipping invalid output ownership entry: {e}")
        else:
            if not target.is_relative_to(root / "assets"):
                _delete_output_file(target, root)


def _cleanup_stream_projection(projection: Optional[StreamProjection]) -> None:
    if projection is None:
        return
    resources = (projection.sitemap_urls, projection.search_items, projection.articles_by_lang,
                 projection.listings_by_lang, projection.translations)
    with ExitStack() as cleanup:
        for resource in reversed(resources):
            if resource is not None:
                cleanup.callback(resource.close)


# ================================================================
# Top-level build pipeline
# ================================================================

def _remove_output_obstructions(ctx: BuildCtx, before_mutation) -> None:
    assert ctx.output_migrations is not None
    for path in ctx.output_migrations.removals():
        logging.info(f"{'Would remove' if ctx.dry_run else 'Removing'} obsolete route obstruction: {path}")
        if not ctx.dry_run:
            before_mutation()
            _delete_output_file(path, ctx.output_dir.resolve())


def _ownership_will_change(ctx, ownership: Ownership, next_paths, routes, plan) -> bool:
    return (
        ownership.pending or any(plan.values()) or ownership.paths != next_paths
        or ownership.routes != routes or not ownership_path(ctx.output_dir).is_file()
        or not ctx.output_dir.is_dir()
    )


def _prepare_outputs(ctx, cache, ownership, current_manifest, next_paths, plan) -> _OutputUpdate:
    apply_assets = plan_asset_mirror(ctx, cache)
    pending = False
    routes = current_manifest.route_values()

    def start_journal():
        nonlocal pending
        if not pending:
            planned_paths = {path: key for key, path in current_manifest.items()}
            journal_ownership(ctx.output_dir, ownership.paths, planned_paths, routes=routes)
            pending = True

    # Reject unsafe removals before journaling; deletion repeats these checks.
    ctx.output_migrations.removals()
    if not ctx.dry_run and _ownership_will_change(ctx, ownership, next_paths, routes, plan):
        start_journal()
        cache['__generation__'] = uuid4().hex
    _remove_output_obstructions(ctx, start_journal)
    if apply_assets is not None:
        apply_assets(start_journal)
    if not ctx.dry_run:
        ctx.output_dir.mkdir(parents=True, exist_ok=True)

    ctx.output_migrations.finish_planning()
    planned = routes.keys() if len(routes) == len(current_manifest) else frozenset(current_manifest)
    unchanged = ownership.source_generation if not pending and cache['__generation__'] == ownership.generation else None
    return _OutputUpdate(ownership.generation, ownership.translations, _OutputPaths(ownership.paths, next_paths, current_manifest),
                         routes, planned, unchanged)


def _retained_page_routes(cli, ownership, retained):
    if 'sitemap' not in (cli.only_sections or SECTION_NAMES):
        return ()
    return tuple(ownership.routes[key] for key in retained.values() if key.startswith('page:'))


def _record_retained_routes(ownership, manifest, retained):
    for key in retained.values():
        manifest.record_route(ownership.routes[key])


def _incremental_state(cli, ctx, selected):
    cache, roots = _load_build_cache(selected.path, ctx.output_dir, selected.partitioned)
    ownership = load_ownership(ctx.output_dir, allow_pending=_can_prune_outputs(cli))
    if not ownership.generation or cache.get('__generation__') != ownership.generation:
        for key in list(cache):
            if not key.startswith('__'):
                cache.pop(key)
        cache['__generation__'] = uuid4().hex
    return cache, roots, ownership


def run_build(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *, extra_pages=(), extra_artifacts=(), route_catalog=None) -> None:
    """Orchestrate the entire build process."""
    logging.info("Starting build...")

    config = normalize_configuration(config, cli, project_root)
    _run_normalized_build(cli, config, project_root, extra_pages=extra_pages,
                          extra_artifacts=extra_artifacts, route_catalog=route_catalog)


def _run_normalized_build(cli: BuildOptions, config: SiteConfiguration, project_root: Path, *,
                          extra_pages=(), extra_artifacts=(), route_catalog=None) -> None:
    ctx = replace(_normalized_build_ctx(config, dry_run=cli.dry_run), extra_pages=page_values(extra_pages),
                  extra_artifacts=artifact_values(extra_artifacts))
    selection = _BuildSelection.from_request(cli)
    cache_path = _cache_path_for(ctx, project_root)
    locked = partial(_cache_build_lock, output_lock=_lock_path_for(ctx, project_root))
    with lock_selected_cache(cache_path, ctx.output_dir, locked, project=project_root.resolve()) as selected:
        if os.path.lexists(transaction_path(ctx.output_dir)):
            raise ValueError("Whole-site publication requires recovery before an incremental build")
        with TempWorkspace() as workspace:
            plan = None
            try:
                cache, roots, ownership = _incremental_state(selection, ctx, selected)
                old_manifest = ownership.paths
                ctx = replace(ctx, force=ctx.force or ownership.pending, previous_translations=ownership.translations)
                retained = _retained_outputs(selection, old_manifest, _extra_output_keys(ctx))
                ctx = replace(ctx, output_migrations=OutputMigrations(
                    ctx.output_dir, old_manifest, retained,
                ), retained_page_routes=_retained_page_routes(selection, ownership, retained))
                stats = ArticleStats()
                stream_factory = _article_stream_factory(ctx, stats)
                current_manifest = OutputManifest(ctx, route_catalog)
                plan = _collect_tasks(
                    stream_factory, selection, ctx, cache, workspace, current_manifest,
                )
                projection = plan.projection
                checked_parents = _validate_retained_outputs(ctx, retained, current_manifest)
                _record_retained_routes(ownership, current_manifest, retained)
                next_paths = _next_output_paths(old_manifest, current_manifest, retained)
                del retained
                outputs = _prepare_outputs(ctx, cache, ownership, current_manifest, next_paths, plan)
                del current_manifest, old_manifest, ownership
                _run_plan(plan, ctx)
                _log_article_stats(stats, projection)
                if not cli.dry_run:
                    _finalize_cache(ctx, cache, roots, outputs, selected, checked_parents)
            finally:
                if plan is not None:
                    plan.close()

    logging.info("Build complete.")
