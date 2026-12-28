"""Explicit translation groups and reciprocal-link consistency."""
import hashlib
import re
import sqlite3
from collections import OrderedDict
from contextlib import closing
from html import escape
from itertools import groupby
from operator import itemgetter

from .locale_data import LANGUAGES, REGIONS, SCRIPTS


def hreflang(locale: str) -> str:
    match = re.fullmatch(r"([A-Za-z]{2})(?:[-_]([A-Za-z]{4}))?(?:[-_]([A-Za-z]{2}))?", locale)
    if match is None:
        raise ValueError(f"Unsupported translation locale: {locale}")
    language, script, region = match.groups(default="")
    language, script, region = language.lower(), script.title(), region.upper()
    if language not in LANGUAGES or (script and script not in SCRIPTS) or (region and region not in REGIONS):
        raise ValueError(f"Unsupported translation locale: {locale}")
    return "-".join(part for part in (language, script, region) if part)


def alternate_fingerprint(markup: str) -> str:
    return hashlib.sha256(markup.encode()).hexdigest() if markup else ""


def _cached_translation(fingerprint):
    if not isinstance(fingerprint, list) or not fingerprint:
        return None
    pair = fingerprint[-1]
    if isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, str) for value in pair) and pair[0]:
        return tuple(pair)
    return None


def translation_history(cache, planned):
    for key in planned:
        if key.startswith('article:') and (pair := _cached_translation(cache.get(key))):
            yield key, pair


class TranslationStore:
    def __init__(self):
        self._database = sqlite3.connect("")
        self._markup: OrderedDict[str, str] = OrderedDict()
        try:
            self._initialize()
        except BaseException:
            self._database.close()
            raise

    def _initialize(self):
        statements = (
            "PRAGMA cache_size = -512",
            "CREATE TABLE pages (id TEXT PRIMARY KEY, group_id TEXT, locale TEXT, url TEXT, selected INTEGER, eligible INTEGER)",
            "CREATE UNIQUE INDEX translation_locale ON pages(group_id, locale) WHERE eligible = 1",
        )
        for statement in statements:
            with closing(self._database.execute(statement)):
                pass

    def add_page(self, article, selected: bool) -> None:
        if not article.translation:
            return
        locale = hreflang(article.lang)
        eligible = article.indexing == "index" and article.url.startswith(("https://", "http://"))
        try:
            self._database.execute("INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)", (
                f"article:{article.lang}:{article.slug}", article.translation, locale, article.url, selected, eligible,
            ))
            self._markup.pop(article.translation, None)
        except sqlite3.IntegrityError as error:
            raise ValueError(f"Duplicate translation identifier/locale: {article.translation}/{locale}") from error

    def markup(self, group: str) -> str:
        if group in self._markup:
            self._markup.move_to_end(group)
            return self._markup[group]
        rows = self._database.execute("SELECT locale, url FROM pages WHERE group_id = ? AND eligible = 1 ORDER BY locale", (group,))
        markup = "".join(f'<link rel="alternate" hreflang="{locale}" href="{escape(url, quote=True)}"/>' for locale, url in rows)
        if len(markup) <= 8192:
            self._markup[group] = markup
            if len(self._markup) > 128:
                self._markup.popitem(last=False)
        return markup

    def validate_filters(self, history, selected) -> None:
        self._database.execute("CREATE TABLE previous (id TEXT PRIMARY KEY, group_id TEXT, fingerprint TEXT, selected INTEGER)")
        try:
            self._compare_history(history, selected)
        finally:
            with closing(self._database.execute("DROP TABLE previous")):
                pass

    def _compare_history(self, history, selected):
        self._database.executemany("INSERT INTO previous VALUES (?, ?, ?, ?)", (
            (key, group, revision, selected(key)) for key, (group, revision) in history.items()
        ))
        with closing(self._database.execute("""
            WITH affected AS (
                SELECT group_id FROM pages WHERE selected = 1
                UNION SELECT group_id FROM previous WHERE selected = 1
            ), retained AS (
                SELECT id FROM pages WHERE selected = 0 AND group_id IN affected
                UNION SELECT id FROM previous WHERE selected = 0 AND group_id IN affected
            )
            SELECT pages.group_id, coalesce(previous.fingerprint, '')
            FROM retained
            LEFT JOIN pages ON retained.id = pages.id AND pages.eligible = 1
            LEFT JOIN previous ON retained.id = previous.id
            ORDER BY pages.group_id
        """)) as rows:
            for group, retained in groupby(rows, key=itemgetter(0)):
                revision = alternate_fingerprint(self.markup(group)) if group is not None else ""
                if any(previous != revision for _, previous in retained):
                    raise ValueError("A full build is required to update reciprocal translation links")

    def close(self) -> None:
        self._markup.clear()
        self._database.close()
