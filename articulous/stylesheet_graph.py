"""Immutable recursive stylesheet capture and resolution by logical URI."""
from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

import lxml.etree as etree

from .filesystem import open_regular_file
from .xml_sources import reject_entity_references, safe_xml_parser


_XSL_NAMESPACE = {"xsl": "http://www.w3.org/1999/XSL/Transform"}


def _stylesheet_uri_path(value: str) -> Path:
    uri = urlsplit(value)
    if uri.scheme != "file" or uri.netloc not in ("", "localhost"):
        raise ValueError("Stylesheet dependencies must use local file URIs")
    if uri.query or uri.fragment:
        raise ValueError("Stylesheet dependency URIs cannot include queries or fragments")
    return Path(url2pathname(uri.path))


@dataclass(frozen=True)
class StylesheetSnapshot:
    root_uri: str
    documents: tuple[tuple[str, bytes], ...]
    fingerprint: str
    explicit_method: bool


@dataclass(frozen=True)
class StylesheetOverlay:
    source: Path
    private: Path

    def logical_path(self, path):
        if path.is_relative_to(self.private):
            return self.source / path.relative_to(self.private)
        return path

    def resolve(self, logical, seen=frozenset()):
        if not logical.is_relative_to(self.source):
            return logical.resolve()
        current = self.private
        parts = logical.relative_to(self.source).parts
        for index, part in enumerate(parts):
            current /= part
            if current.is_symlink():
                return self._follow_link(current, parts[index + 1:], seen)
        return current

    def _follow_link(self, path, tail, seen):
        if path in seen:
            raise ValueError(f'Circular stylesheet dependency: {self.logical_path(path)}')
        target = self.logical_path(path.parent) / path.readlink()
        return self.resolve(Path(os.path.abspath(target.joinpath(*tail))), seen | {path})


def _stylesheet_dependencies(uri, content, standalone):
    root = etree.fromstring(content, parser=safe_xml_parser(), base_url=uri)
    reject_entity_references(root)
    nodes = root.xpath("//xsl:include | //xsl:import", namespaces=_XSL_NAMESPACE)
    if standalone and nodes:
        raise ValueError("SaxonC stylesheets must be standalone; includes/imports are not supported")
    method = root.xpath('/xsl:stylesheet/xsl:output[@method] | /xsl:transform/xsl:output[@method]',
                        namespaces=_XSL_NAMESPACE)
    dependencies = [urljoin(node.base, node.get('href')) for node in nodes if node.get('href') is not None]
    return map(_stylesheet_uri_path, dependencies), bool(method)


def _capture_stylesheet(path, documents, identities, active, standalone, overlay):
    logical = Path(os.path.abspath(path))
    uri = logical.as_uri()
    if uri not in identities:
        identities[uri] = overlay.resolve(logical) if overlay is not None else logical.resolve()
    resolved = identities[uri]
    if resolved in active:
        raise ValueError(f"Circular stylesheet dependency: {logical}")
    if uri in documents:
        return resolved, iter(()), False
    with open_regular_file(resolved) as source:
        documents[uri] = source.read()
    dependencies, explicit_method = _stylesheet_dependencies(uri, documents[uri], standalone)
    return resolved, dependencies, explicit_method


def _collect_stylesheets(path: Path, documents: dict, *, standalone=False, overlay=None) -> bool:
    explicit_method = False
    active: set[Path | None] = set()
    identities = {}
    pending: list[tuple[Path | None, Iterator[Path]]] = [(None, iter((path,)))]
    while pending:
        owner, dependencies = pending[-1]
        dependency = next(dependencies, None)
        if dependency is None:
            active.discard(owner)
            pending.pop()
            continue
        resolved, children, explicit = _capture_stylesheet(dependency, documents, identities, active, standalone, overlay)
        active.add(resolved)
        pending.append((resolved, children))
        explicit_method = explicit_method or explicit
    return explicit_method


def snapshot_stylesheet(path: Path, *, standalone=False, overlay=None) -> StylesheetSnapshot:
    if overlay is not None:
        path = overlay.logical_path(Path(os.path.abspath(path)))
    documents: dict[str, bytes] = {}
    explicit_method = _collect_stylesheets(path, documents, standalone=standalone, overlay=overlay)
    digest = hashlib.sha256()
    for uri, content in documents.items():
        for data in (uri.encode("utf-8"), content):
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    return StylesheetSnapshot(next(iter(documents)), tuple(documents.items()), digest.hexdigest(), explicit_method)


class SnapshotResolver(etree.Resolver):
    def __init__(self, snapshot: StylesheetSnapshot):
        self._documents = dict(snapshot.documents)

    def resolve(self, url, pubid, context):
        uri = Path(os.path.abspath(_stylesheet_uri_path(url))).as_uri()
        if uri not in self._documents:
            raise ValueError(f"Stylesheet resource is outside the captured snapshot: {uri}")
        return self.resolve_string(self._documents[uri], context, base_url=uri)
