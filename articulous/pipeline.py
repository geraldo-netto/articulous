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
from operator import attrgetter, call

import hashlib
import heapq
import json
import logging
import os
import pickle
import tempfile
import time
from dataclasses import dataclass, field, replace
from contextlib import closing, contextmanager, nullcontext
from functools import cached_property, partial
from itertools import chain
from pathlib import Path

from typing import Callable, NamedTuple, Optional
from urllib.parse import quote, urlsplit
from uuid import uuid4
from xml.sax.saxutils import quoteattr as _xml_attr

from .articles import ArticleSnapshot, ArticleStats, owned_iterator
from .article_store import ArticleStore, SortedArticleBatch
from . import incremental_outputs, projection_writers as writers
from .build_inputs import (
    article_input, article_stream_factory, cache_build_lock, cache_path_for, lock_path_for, selected_output_key,
)
from .output_admission import AdmittedOutput, admit_output
from .xslt_tasks import TaskQueue, TransformSpec, XsltTask, input_bytes
from .cache_activity import CacheActivity
from .cache_store import cache_payload, finish_cache_update, lock_selected_cache, selected_roots
from .config import admit_configuration, normalize_configuration, validate_output_layout
from .configuration_contracts import BuildOptions, ConfigurationInput, DEFAULT_CACHE_RETENTION_DAYS, SiteConfiguration, snapshot_request
from .composition import validate_page_url
from .composition_contracts import ExtraArtifact, ExtraPage, Route, artifact_values, page_values
from .engines import (
    NativeEngine,
    StylesheetCapture,
    configure_saxonc,
    make_engine,
)
from .transform_contracts import TransformEngine, require_transform
from .extensions import ModelProjection
from .filesystem import (
    StagedOutput, TempWorkspace, atomic_output, release_all,
)
from .models import (
    IndexOptions,
    Sitemap,
    build_index_models,
    _selected_rss_model,
    build_search_model,
    build_sitemap_model,
    _iter_tag_pages,
    build_url_from_pattern,
    section_pattern,
)
from .output_manifest import OutputManifest, OutputRecorder
from .projection_writers import SearchSink, SitemapSink
from .migrations import OutputMigrations
from .output_cache import LAST_USED_KEY, last_used, refresh_output_cache
from .runtime import (
    TrackedCache,
    WeightedTask,
    WorkerCount,
    file_hash,
    load_cache,
    run_parallel_tasks,
    run_timed,
    save_cache,
    _admitted_rebuild,
    _worker_count,
    timed,
    update_cache,
)
from .publication_paths import transaction_path
from .ownership import load_ownership, ownership_file_matches, save_ownership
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
from .translations import TranslationStore, alternate_fingerprint, translation_history
from .structured_data import article_jsonld


_RENDER_INPUT_BUDGET = 64 * 1024 * 1024


# ================================================================
# Build context
# ================================================================

@dataclass(frozen=True)
class _SaxonDiscovery:
    home: str | None = None

    @cached_property
    def executable(self) -> Path | None:
        return configure_saxonc({"saxonc": {"home": self.home}})


@dataclass(frozen=True)
class BuildCtx:
    """
    Typed projection of the inputs each build step needs.

    Section / model builders consume ``BuildCtx`` fields and never read
    the raw config dict. :func:`_normalized_build_ctx` is the only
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
    saxonc: _SaxonDiscovery = field(default_factory=_SaxonDiscovery)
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
        engine = self.engines[section]
        if isinstance(engine, _SaxonDiscovery):
            engine = self.engines[section] = _transform_engine(self, "saxonc")
        return engine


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
    saxonc = _SaxonDiscovery(config["saxonc"]["home"])
    engines = {
        section: saxonc if name == "saxonc" else make_engine(name, None)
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
        # prefix is added in cache_path_for to prevent traversal.
        cache_file=Path(config["build"]["cache_file"]).name,
        cache_retention_days=config["build"]["cache_retention_days"],
        partition_cache=config["build"]["partition_cache"],
        engines=engines,
        saxonc=saxonc,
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


class _ListingRecords:
    def __init__(self, spool):
        self.spool = spool
        self.offset = spool.tell() if spool is not None else 0
        self.count = 0

    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        if self.spool is not None:
            pickle.dump((cache_key, relpath, route), self.spool, protocol=pickle.HIGHEST_PROTOCOL)
            self.count += 1

    def replay(self, manifest: OutputRecorder | None) -> None:
        if manifest is not None:
            self.spool.seek(self.offset)
            for _ in range(self.count):
                manifest.record(*pickle.load(self.spool))


def _write_native_sitemap(output_path: Path | StagedOutput, source) -> None:
    if isinstance(source, SitemapSlice):
        source.write(output_path)
        return
    write_document(
        output_path, writers.source_values(source), "urlset", _native_sitemap_entry,
        *SITEMAP_LIMITS,
    )


def _build_robots(ctx: BuildCtx, cache, manifest) -> list:
    if not ctx.robots_enabled:
        return []
    url = build_url_from_pattern(ctx.base_url, ctx.url_patterns["sitemap"])
    validate_sitemap_location(url)
    task = _make_native_task(
        source=[url], output_path=ctx.output_dir / "robots.txt", cache=cache,
        cache_key="sitemap:robots", engine=NativeEngine(), writer=writers.write_robots,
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
            yield WeightedTask(input_bytes(task.admitted_input()), task)
        else:
            yield task


def _record_planned_output(
    manifest: Optional[OutputRecorder],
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
        fields += ([group, alternate_fingerprint(parameters.get('articulous-alternates', ''))],)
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
    manifest: Optional[OutputRecorder] = None,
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


class _NativeWrite(NamedTuple):
    path: Path
    key: str
    fingerprint: tuple
    source: object


def _plan_native_write(source, output_path, cache_key, engine, ctx, cache, manifest, route=None):
    output_path, relpath = _record_planned_output(
        manifest, ctx, cache_key, output_path, route,
    )
    fingerprint = (writers.source_hash(source), engine.cache_identity, relpath)
    if not _needs_output_rebuild(ctx, cache_key, cache, fingerprint, output_path):
        return None

    return _NativeWrite(output_path, cache_key, fingerprint, source)


def _write_native(entry, writer, ctx, cache):
    if not ctx.dry_run:
        with atomic_output(entry.path, generated=True) as staged:
            writer(staged, entry.source)
    update_cache(cache, entry.key, entry.fingerprint)


def _make_native_task(
    *,
    source,
    output_path: Path,
    cache: dict,
    cache_key: str,
    engine: NativeEngine,
    writer: Callable,
    ctx: BuildCtx,
    manifest: Optional[OutputRecorder] = None,
    route: Route | None = None,
) -> Optional[Callable]:
    entry = _plan_native_write(source, output_path, cache_key, engine, ctx, cache, manifest, route)
    if entry is None:
        return None
    invoke = timed(cache_key, partial(_write_native, entry, writer, ctx, cache))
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


@contextmanager
def _section_queue(ctx, cache, tasks):
    if tasks is not None:
        yield tasks
        return
    queue = TaskQueue(ctx, cache)
    try:
        yield queue
    except BaseException:
        queue.close()
        raise


def build_articles_section(lang_articles, ctx: BuildCtx, cache, manifest=None, tasks=None):
    """
    Build article pages for one language's article batch.

    The planner supplies a filtered article batch for one
    language. The returned task queue is spooled to a temporary file.
    """
    xsl_path, xsl_hash, engine = _section_runtime(ctx, "articles")
    with _section_queue(ctx, cache, tasks) as tasks:
        for art in lang_articles:
            relative_path = output_path_from_pattern(
                "articles", section_pattern(ctx, "articles", art.lang), lang=art.lang, slug=art.slug,
            )
            output = admit_output(ctx, ctx.output_dir / relative_path)
            source = art.source_xml
            task = _make_xslt_task(
                xml_input=source if isinstance(source, ArticleSnapshot) else article_input(art),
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
    with _section_queue(ctx, cache, tasks) as tasks:
        if pages is None:
            pages = build_index_models(lang_articles, lang, ctx)
        for page in pages:
            xml_bytes = _encode_xml(writers.index_doc(page, ctx.site_name))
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
    with _section_queue(ctx, cache, tasks) as tasks:
        if pages is None:
            pages = _iter_tag_pages(lang_articles, lang, ctx, paginate=ctx.paginate_tags)
        for page in pages:
            xml_bytes = _encode_xml(writers.tag_doc(page, ctx.site_name))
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
        articles = _rss_sorted_from_heap(projection.rss_by_lang.get(lang, []))
        tasks.extend(_build_rss_feed(articles, ctx, cache, manifest, lang))
    return tasks


def _build_rss_feed(articles, ctx: BuildCtx, cache, manifest, lang=None) -> list:
    feed = _selected_rss_model(articles, ctx, lang)
    xml_bytes = _encode_xml(writers.rss_doc(feed, ctx.site_name, lang))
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
                yield PreparedSitemapEntry.from_line(line)
        return
    yield from writers.source_values(source)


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
        with closing(_validated_sitemap_source(ctx.base_url, sitemap.url, writers.source_values(urls))) as validated:
            source = [value.copy() if isinstance(value, dict) else value for value in validated]
        return _single_native_section(
            "sitemap", source, ctx.output_dir / sitemap.output_path,
            _write_native_sitemap, ctx, cache, manifest,
        )
    if isinstance(urls, SitemapSink):
        assert isinstance(workspace, TempWorkspace)
        attrs = f" site={_xml_attr(ctx.site_name)} self={_xml_attr(sitemap.url)}"
        xml_input = writers.write_sitemap_model_file(workspace, attrs, urls)
    else:
        sitemap = build_sitemap_model(urls, ctx)
        xml_input = _encode_xml(writers.sitemap_doc(sitemap, ctx.site_name))
    return _single_xslt_section(
        "sitemap", xml_input, ctx.output_dir / sitemap.output_path,
        "sitemap", "Skipping unchanged sitemap", ctx, cache, manifest,
    )


class _ShardLocation(NamedTuple):
    filename: str
    url: str


@dataclass(frozen=True)
class _SitemapIndex:
    stem: str
    url_stem: str
    shards: tuple[SitemapSlice, ...] = ()

    @classmethod
    def for_sitemap(cls, sitemap: Sitemap):
        stem = sitemap.output_path.stem[:40]
        prefix = sitemap.url.rsplit("/", 1)[0] + "/"
        return cls(stem, prefix + quote(stem, safe=""))

    def __iter__(self):
        for index, shard in enumerate(self.shards, 1):
            yield self.url(index, shard)

    def location(self, index, shard):
        suffix = f"-{index:05d}-{shard.fingerprint}.xml"
        return _ShardLocation(self.stem + suffix, self.url_stem + suffix)

    def url(self, index, shard):
        return self.location(index, shard).url


def _build_partitioned_sitemap(source, sitemap, ctx, cache, workspace, manifest):
    index = _SitemapIndex.for_sitemap(sitemap)
    shards = partition_sitemap(workspace, source, *SITEMAP_LIMITS, index_url=index.url)
    if len(shards) == 1:
        return _single_native_section(
            "sitemap", shards[0], ctx.output_dir / sitemap.output_path,
            _write_native_sitemap, ctx, cache, manifest,
        )
    index_source = replace(index, shards=tuple(shards))
    pending = []
    engine = ctx.engine_for("sitemap")
    for number, shard in enumerate(index_source.shards, start=1):
        location = index_source.location(number, shard)
        validate_sitemap_location(location.url)
        path = ctx.output_dir / sitemap.output_path.parent / location.filename
        entry = _plan_native_write(shard, path, f"sitemap:shard:{number}", engine, ctx, cache, manifest)
        if entry is not None:
            pending.append(entry)
    index_tasks = _single_native_section(
        "sitemap", index_source, ctx.output_dir / sitemap.output_path, write_index, ctx, cache, manifest,
    )
    if not pending:
        return index_tasks
    return [partial(_write_sitemap_batch, pending, index_tasks, ctx, cache)]


def _write_sitemap_batch(pending, index_tasks, ctx, cache):
    for entry in pending:
        run_timed(entry.key, partial(_write_native, entry, _write_native_sitemap, ctx, cache))
    for task in index_tasks:
        task()


def build_search_section(items, ctx: BuildCtx, cache, workspace=None, manifest=None):
    """Build the search output with the configured native or XSLT engine."""
    if workspace is not None:
        _require_workspace(workspace)
    index = build_search_model([], ctx)
    if isinstance(ctx.engine_for("search"), NativeEngine):
        source = writers.native_search_source(items)
        return _single_native_section(
            "search", source, ctx.output_dir / index.output_path,
            writers.write_native_search, ctx, cache, manifest,
        )
    if isinstance(items, SearchSink):
        assert isinstance(workspace, TempWorkspace)
        attrs = f" site={_xml_attr(ctx.site_name)}"
        items.flush()
        xml_input = writers.write_search_model_file(workspace, attrs, items)
    else:
        index = build_search_model(items, ctx)
        xml_input = _encode_xml(writers.search_doc(index, ctx.site_name))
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
    owned_workspace: TempWorkspace | None = None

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
        self._projection: StreamProjection | None = projection
        self._queues_closed = False

    @property
    def projection(self) -> StreamProjection:
        if self._projection is None:
            raise ValueError("Build projection is closed")
        return self._projection

    def close_queues(self):
        if not self._queues_closed:
            _close_task_queues(self)
            self.clear()
            self._queues_closed = True

    def _close_projection(self):
        if self._projection is not None:
            _cleanup_stream_projection(self._projection)
            self._projection = None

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
    if "articles" in sections and not cli.only_slugs and not (cli.only_langs and sitemap_listings):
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
    Listings borrow sorted article batches when both select the same languages.
    Slug filters and broader sitemap listings require separate storage.
    """
    owned_workspace = None
    if workspace is None:
        workspace = owned_workspace = TempWorkspace()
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
        owned_workspace=owned_workspace,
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
            engines[page.engine] = _transform_engine(ctx, page.engine)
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


def _transform_engine(ctx, name):
    engine = make_engine(name, ctx.saxonc.executable if name == 'saxonc' else None)
    if ctx.stylesheet_capture is not None:
        engine = ctx.stylesheet_capture.wrap(engine)
    return require_transform(engine)


def build_artifacts_section(artifacts, ctx, cache, manifest):
    tasks = []
    for artifact in artifact_values(artifacts):
        path = artifact.output_path
        route = Route('artifact:' + path, 'artifacts', ctx.base_url.rstrip('/') + '/' + quote(path, safe='/'),
                      path, category='excluded', sitemap=False)
        task = _make_native_task(source=artifact.content, output_path=ctx.output_dir / path,
                                 cache=cache, cache_key=route.key, engine=NativeEngine(),
                                 writer=writers.write_extra_artifact, ctx=ctx, manifest=manifest, route=route)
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


def _shared_listings_for_language(plan, ctx, cache, projection, lang, listings, selected, want, check_route, spool):
    records = _ListingRecords(spool)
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


def _listing_spool(projection, manifest):
    if projection.sitemap_listings and manifest is not None:
        return tempfile.SpooledTemporaryFile(max_size=64 * 1024)
    return nullcontext()


def _prepare_shared_listings(plan, projection, cli, ctx, cache, want, check_route, spool):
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
        records = _shared_listings_for_language(plan, ctx, cache, projection, lang, listings, selected, want, check_route, spool)
        if selected:
            pending[lang] = (records, articles)
        if projection.listings_by_lang is not None:
            listings.discard_chunks()
    return pending


def _fill_projection(projection: StreamProjection, stream_factory, cli, ctx, check_route) -> None:
    with owned_iterator(stream_factory()) as articles:
        for seq, art in enumerate(articles):
            policy = art.policy
            selected = _passes_cli_filters(art, cli)
            if not policy.page:
                if selected:
                    _record_skipped_publication(projection, art)
                continue
            if projection.translations is not None:
                projection.translations.add_page(art, selected)
            if check_route is not None and _article_route_used(projection, art, cli, policy, selected):
                check_route(art.url)
            _record_projection_article(projection, art, selected)
            _add_cross_projection(projection, art, policy)
            _record_metadata(projection, cli, ctx, seq, art, policy)
    if check_route is not None:
        _check_rss_routes(projection, cli, check_route)


def _record_metadata(projection, cli, ctx, seq, art, policy):
    feed = "rss" in projection.sections and ctx.rss_items > 0 and policy.rss
    listing = _needs_listing(projection, cli, art, policy)
    if listing and projection.listings_by_lang is not None and art.source_xml is not None:
        art = replace(art, source_xml=None)
    if listing:
        _record_listing(projection, art)
    if feed:
        _add_rss_article(projection, ctx, (art.datetime, -seq, art))


def _check_rss_routes(projection, cli, check_route):
    heaps = (projection.rss_heap,) if projection.rss_by_lang is None else projection.rss_by_lang.values()
    for heap in heaps:
        for _, _, art in heap:
            if not _article_route_used(projection, art, cli, art.policy, _passes_cli_filters(art, cli)):
                check_route(art.url)


def _add_rss_article(projection, ctx, entry):
    if projection.rss_by_lang is not None:
        heap = projection.rss_by_lang.setdefault(entry[2].lang, [])
    else:
        heap = projection.rss_heap
    _push_rss_entry(heap, entry, ctx.rss_items)


def _article_route_used(projection, art, cli, policy, selected):
    sections = projection.sections
    return (("sitemap" in sections and policy.sitemap)
            or ("search" in sections and policy.search)
            or ("articles" in sections and selected)
            or _listing_uses_article(projection, art, cli, policy))


def _listing_uses_article(projection, art, cli, policy):
    if not policy.listing or (cli.only_langs and art.lang not in cli.only_langs):
        return False
    if "index" in projection.sections:
        return True
    return "tags" in projection.sections and any(map(normalize_slug, art.tags))


def _record_skipped_publication(projection: StreamProjection, art) -> None:
    name = art.publication_state.name
    projection.skipped_by_publication[name] = (
        projection.skipped_by_publication.get(name, 0) + 1
    )


def _record_projection_article(projection: StreamProjection, art, selected):
    if selected:
        projection.total += 1
        counts = projection.article_counts
        counts[art.lang] = counts.get(art.lang, 0) + 1
        if projection.articles_by_lang is not None:
            projection.articles_by_lang.append(art.lang, art)


def _needs_listing(projection, cli, art, policy):
    if projection.shared_listing_counts is None and projection.listings_by_lang is None:
        return False
    return policy.listing and (projection.sitemap_listings or not cli.only_langs or art.lang in cli.only_langs)


def _record_listing(projection, art):
    if projection.shared_listing_counts is not None:
        counts = projection.shared_listing_counts
        counts[art.lang] = counts.get(art.lang, 0) + 1
    else:
        projection.listings_by_lang.append(art.lang, art)


def _add_cross_projection(projection: StreamProjection, art, policy) -> None:
    if "sitemap" in projection.sections and policy.sitemap:
        projection.sitemap_urls.append_url(art.url, art.modified)
    if "search" in projection.sections and policy.search:
        item = {
            "title": art.title,
            "description": art.description,
            "url": art.url,
            "tags": list(art.tags),
        }
        projection.search_items.append_item(item)


def _push_rss_entry(rss_heap: list, entry: tuple, limit: int) -> None:
    if not limit or (len(rss_heap) == limit and entry <= rss_heap[0]):
        return
    if entry[2].source_xml is not None:
        entry = (entry[0], entry[1], replace(entry[2], source_xml=None))
    if len(rss_heap) < limit:
        heapq.heappush(rss_heap, entry)
    else:
        heapq.heapreplace(rss_heap, entry)


def _rss_sorted_from_heap(rss_heap) -> list:
    """Newest-first list extracted from the min-heap."""
    rss_heap.sort()
    return [art for _, _, art in reversed(rss_heap)]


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
            return selected_output_key(key, cli)
        projection.translations.validate_filters(ctx.previous_translations, selected)
    return ctx


def _collect_explicit_outputs(plan, ctx, cache, manifest):
    if ctx.extra_pages:
        _collect_extra_plan(ctx, cache, manifest, _tasks_for(plan, 'pages', ctx, cache))
    if ctx.extra_artifacts:
        plan['artifacts'] = build_artifacts_section(ctx.extra_artifacts, ctx, cache, manifest)


def collect_tasks(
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
        with _listing_spool(projection, manifest) as spool:
            prepared = _prepare_shared_listings(plan, projection, cli, ctx, cache, want, check_route, spool)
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


def _run_plan(plan: BuildPlan, ctx: BuildCtx) -> None:
    try:
        _execute_plan(plan, ctx)
    finally:
        plan.close_queues()


def _close_task_queues(plan: dict) -> None:
    release_all(call, (tasks.close for tasks in plan.values() if isinstance(tasks, TaskQueue)))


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
        if not refresh_output_cache(roots, str(ctx.output_dir.resolve()), cache, ctx.cache_retention_days,
                                    activity, transfer=True):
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


def _resolve_parallelism(ctx: BuildCtx) -> WorkerCount:
    return _worker_count(ctx.parallelism)


def _cleanup_stream_projection(projection: Optional[StreamProjection]) -> None:
    if projection is None:
        return
    resources = (projection.sitemap_urls, projection.search_items, projection.articles_by_lang,
                 projection.listings_by_lang, projection.translations)
    callbacks = [resource.close for resource in resources if resource is not None]
    if projection.owned_workspace is not None:
        callbacks.append(projection.owned_workspace.cleanup)
    release_all(call, callbacks)


# ================================================================
# Top-level build pipeline
# ================================================================

def _incremental_state(cli, ctx, selected):
    cache, roots = _load_build_cache(selected.path, ctx.output_dir, selected.partitioned)
    ownership = load_ownership(ctx.output_dir, allow_pending=incremental_outputs.can_prune_outputs(cli))
    if not ownership.generation or cache.get('__generation__') != ownership.generation:
        cache = TrackedCache((key, value) for key, value in cache.items() if key.startswith("__"))
        if selected.partitioned:
            cache.setdefault(LAST_USED_KEY, 0)
        cache['__generation__'] = uuid4().hex
    return cache, roots, ownership


def run_build(cli: BuildOptions, config: ConfigurationInput, project_root: Path, *, extra_pages=(), extra_artifacts=(), route_catalog=None) -> None:
    """Orchestrate the entire build process."""
    logging.info("Starting build...")

    request = snapshot_request(cli)
    config = normalize_configuration(config, request, project_root)
    _run_normalized_build(request, config, project_root, extra_pages=extra_pages,
                          extra_artifacts=extra_artifacts, route_catalog=route_catalog)


def _run_normalized_build(cli: BuildOptions, config: SiteConfiguration, project_root: Path, *,
                          extra_pages=(), extra_artifacts=(), route_catalog=None) -> None:
    ctx = replace(_normalized_build_ctx(config, dry_run=cli.dry_run), extra_pages=page_values(extra_pages),
                  extra_artifacts=artifact_values(extra_artifacts))
    selection = _BuildSelection.from_request(cli)
    cache_path = cache_path_for(ctx, project_root)
    locked = partial(cache_build_lock, output_lock=lock_path_for(ctx, project_root))
    with lock_selected_cache(cache_path, ctx.output_dir, locked, project=project_root.resolve()) as selected:
        if os.path.lexists(transaction_path(ctx.output_dir)):
            raise ValueError("Whole-site publication requires recovery before an incremental build")
        with TempWorkspace() as workspace:
            plan = None
            try:
                cache, roots, ownership = _incremental_state(selection, ctx, selected)
                old_manifest = ownership.paths
                ctx = replace(ctx, force=ctx.force or ownership.pending, previous_translations=ownership.translations)
                retained = incremental_outputs.retained_outputs(
                    selection, old_manifest, incremental_outputs.extra_output_keys(ctx),
                )
                ctx = replace(ctx, output_migrations=OutputMigrations(
                    ctx.output_dir, old_manifest, retained,
                ), retained_page_routes=incremental_outputs.retained_page_routes(selection, ownership, retained))
                stats = ArticleStats()
                stream_factory = article_stream_factory(ctx, stats)
                current_manifest = OutputManifest(ctx, route_catalog)
                plan = collect_tasks(
                    stream_factory, selection, ctx, cache, workspace, current_manifest,
                )
                projection = plan.projection
                checked_parents = incremental_outputs.validate_retained_outputs(ctx, retained, current_manifest)
                incremental_outputs.record_retained_routes(ownership, current_manifest, retained)
                next_paths = incremental_outputs.next_output_paths(old_manifest, current_manifest, retained)
                del retained
                outputs = incremental_outputs.prepare_outputs(ctx, cache, ownership, current_manifest, next_paths, plan)
                del current_manifest, old_manifest, ownership
                plan.render(ctx)
                _log_article_stats(stats, projection)
                del projection
                if not ctx.dry_run:
                    _finalize_cache(ctx, cache, roots, outputs, selected, checked_parents)
            finally:
                if plan is not None:
                    plan.close()

    logging.info("Build complete.")
