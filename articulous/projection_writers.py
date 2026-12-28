"""Own search and sitemap spools, render section models, and write native artifacts."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
from io import StringIO
from itertools import islice
import json
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr as _xml_attr

from .filesystem import StagedOutput, TempWorkspace
from .json_lines import encode_line
from .sitemaps import SitemapSlice, sitemap_entry as _sitemap_entry


def _xml_escape(value: str) -> str:
    return escape(value).replace("\r", "&#13;")


def _xml_doc(root_tag: str, children: list, attrs: str = "") -> str:
    return f"<{root_tag}{attrs}>{''.join(children)}</{root_tag}>"


def _summary_fields(article) -> str:
    return f"<title>{_xml_escape(article.title)}</title><url>{_xml_escape(article.url)}</url>"


def _article_xml(a) -> str:
    return f"<article>{_summary_fields(a)}</article>"


def _rss_item_xml(a) -> str:
    return f"<item>{_summary_fields(a)}</item>"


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
def index_doc(page, site_name: str) -> str:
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


def tag_doc(page, site_name: str) -> str:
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


def rss_doc(feed, site_name: str, lang: str | None = None) -> str:
    attrs = f" site={_xml_attr(site_name)} self={_xml_attr(feed.url)}"
    if lang:
        attrs += f" lang={_xml_attr(lang)}"
    return _xml_doc(
        "rss", [_rss_item_xml(a) for a in feed.articles], attrs,
    )


def sitemap_doc(sitemap, site_name: str) -> str:
    attrs = f" site={_xml_attr(site_name)} self={_xml_attr(sitemap.url)}"
    return _xml_doc(
        "sitemap", [_sitemap_url_xml(u) for u in sitemap.urls], attrs,
    )


def search_doc(index, site_name: str) -> str:
    attrs = f" site={_xml_attr(site_name)}"
    with StringIO() as out:
        _write_search_json_xml(out, map(encode_line, index.items))
        children = [f"<json>{out.getvalue()}</json>"]
    children.extend(_search_item_xml(item) for item in index.items)
    return _xml_doc("search", children, attrs)


def _verified_lines(lines, count, fingerprint):
    digest = hashlib.sha256()
    seen = 0
    for line in lines:
        seen += 1
        digest.update(line)
        yield line
    if seen != count or digest.hexdigest() != fingerprint:
        raise ValueError("Projection spool changed or truncated")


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
        line = encode_line(value)
        self._open_file().write(line)
        self._digest.update(line)
        self.count += 1

    def encoded_lines(self):
        with closing(self._raw_lines()) as lines:
            yield from _verified_lines(lines, self.count, self.fingerprint())

    def _raw_lines(self):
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


def native_search_source(items) -> _NativeSearchSource:
    if isinstance(items, SearchSink):
        return _NativeSearchSource(items, len(items), items.fingerprint())
    digest = hashlib.sha256()
    rows = []
    for item in items:
        line = encode_line(item)
        rows.append(line)
        digest.update(line)
    return _NativeSearchSource(tuple(rows), len(rows), digest.hexdigest())


def write_sitemap_model_file(
    workspace: TempWorkspace, attrs: str, sink: SitemapSink,
) -> Path:
    with workspace.named_file("w", encoding="utf-8") as out:
        out.write(f"<sitemap{attrs}>")
        with closing(sink.values()) as values:
            for url in values:
                out.write(_sitemap_url_xml(url))
        out.write("</sitemap>")
        return Path(out.name)


def _write_search_json_xml(out, lines) -> None:
    out.write("[\n")
    for index, line in enumerate(lines):
        if index:
            out.write(",\n")
        out.write(_xml_escape(str(_search_row_view(line), "utf-8")))
    out.write("\n]")


def write_search_model_file(
    workspace: TempWorkspace, attrs: str, sink: SearchSink,
) -> Path:
    with workspace.named_file("w", encoding="utf-8") as out:
        out.write(f"<search{attrs}><json>")
        with closing(sink.encoded_lines()) as lines:
            _write_search_json_xml(out, lines)
        out.write("</json>")
        with closing(sink.values()) as values:
            for item in values:
                out.write(_search_item_xml(item))
        out.write("</search>")
        return Path(out.name)


def source_values(source):
    if isinstance(source, _JsonLinesSink):
        return source.values()
    return iter(source)


def source_hash(source) -> str:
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


def _search_rows(source: _NativeSearchSource):
    if isinstance(source.rows, SearchSink):
        with closing(source.rows._raw_lines()) as lines:
            prefix = islice(lines, source.count)
            yield from map(_search_row_view, _verified_lines(prefix, source.count, source.fingerprint))
        return
    yield from map(_search_row_view, source.rows)


def _search_row_view(line):
    view = memoryview(line)
    return view[:-1] if line.endswith(b"\n") else view


def write_native_search(output_path: Path | StagedOutput, source: _NativeSearchSource) -> None:
    with output_path.open("wb") as out, closing(_search_rows(source)) as rows:
        out.write(b"[\n")
        for index, row in enumerate(rows):
            if index:
                out.write(b",\n")
            out.write(row)
        out.write(b"\n]")


def write_robots(output_path: Path | StagedOutput, source) -> None:
    output_path.write_text(f"User-agent: *\nAllow: /\nSitemap: {source[0]}\n", encoding="utf-8")


def write_extra_artifact(output, content):
    with output.open('wb') as destination:
        destination.write(content)
