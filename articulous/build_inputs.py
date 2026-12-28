"""Capture article inputs and select build paths for incremental and prepared builds."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .articles import ArticleStats, iter_articles
from .filesystem import cache_lock_path, lock_file, open_regular_file
from .models import SiteModelCtx, build_url_from_pattern, section_pattern
from .sections import SECTION_NAMES


class ArticleContext(SiteModelCtx, Protocol):
    @property
    def content_dir(self) -> Path:
        ...


class LockContext(Protocol):
    @property
    def cache_file(self) -> str:
        ...

    @property
    def output_dir(self) -> Path:
        ...


def article_url_builder(ctx: SiteModelCtx):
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


def article_input(art) -> bytes:
    if art.source_xml is None:
        with open_regular_file(art.source_path) as source:
            return source.read()
    if isinstance(art.source_xml, bytes):
        return art.source_xml
    return art.source_xml.read_bytes()


def article_stream_factory(ctx: ArticleContext, stats: ArticleStats, evaluated_at=None):
    url_builder = article_url_builder(ctx)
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


def cache_path_for(ctx: LockContext, project_root: Path) -> Path:
    """Resolve the cache file path. ``ctx.cache_file`` is already a bare
    filename (see :func:`build_ctx_from_config`)."""
    return (project_root / ctx.cache_file).resolve()


def lock_path_for(ctx: LockContext, project_root: Path) -> Path:
    output = ctx.output_dir.resolve()
    lock = output.parent / f".{output.name}.articulous.lock"
    if cache_path_for(ctx, project_root).resolve() == lock:
        raise ValueError("Cache file must not alias the output build lock")
    return lock


@contextmanager
def cache_build_lock(cache, output_lock):
    with lock_file(cache_lock_path(cache)), lock_file(output_lock):
        yield


def selected_output_key(key: str, cli) -> bool:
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
