"""Immutable recursive stylesheet capture and resolution by logical URI."""
from __future__ import annotations

import errno
import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

import lxml.etree as etree

from .filesystem import open_regular_file, validate_output_path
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


def _read_source(logical):
    try:
        resolved = logical.resolve(strict=True)
    except (RuntimeError, OSError) as error:
        if isinstance(error, OSError) and error.errno != errno.ELOOP:
            raise
        raise ValueError(f'Circular stylesheet dependency: {logical}') from error
    with open_regular_file(resolved) as source:
        return resolved, source.read()


class StylesheetOverlay:
    def __init__(self, source, roots):
        self.source = source
        self._paths = {}
        self._documents = {}
        _collect_stylesheets(roots, {}, read=self._capture, discovering=True)

    def _capture(self, logical):
        try:
            resolved, data = _read_source(logical)
        except FileNotFoundError:
            # A template factory may supply a missing include before freeze.
            resolved, data = logical.resolve(), None
        self._paths[logical] = resolved
        self._documents[resolved] = data
        return resolved, data

    def install(self, item):
        logical = self.source / item.path
        validate_output_path(logical)
        if self._paths.get(logical, logical) != logical:
            raise ValueError(f'Cannot replace a captured symlink: {logical}')
        self._paths[logical] = logical
        self._documents[logical] = item.content

    def read(self, logical):
        if logical not in self._paths:
            raise ValueError(f'Undeclared stylesheet dependency: {logical}')
        resolved = self._paths[logical]
        data = self._documents[resolved]
        if data is None:
            raise ValueError(f'Missing stylesheet dependency: {logical}')
        return resolved, data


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


def _capture_stylesheet(path, documents, identities, active, standalone, read):
    logical = Path(os.path.abspath(path))
    uri = logical.as_uri()
    if uri in documents:
        resolved = identities[uri]
        data = None
    else:
        resolved, data = read(logical)
        identities[uri] = resolved
        documents[uri] = data
    if resolved in active:
        raise ValueError(f"Circular stylesheet dependency: {logical}")
    if data is None:
        return resolved, iter(()), False
    dependencies, explicit_method = _stylesheet_dependencies(uri, data, standalone)
    return resolved, dependencies, explicit_method


def _collect_stylesheets(paths, documents: dict, *, standalone=False, read=_read_source, discovering=False) -> bool:
    explicit_method = False
    active: set[Path | None] = set()
    identities = {}
    pending: list[tuple[Path | None, Iterator[Path]]] = [(None, iter(paths))]
    while pending:
        owner, dependencies = pending[-1]
        dependency = next(dependencies, None)
        if dependency is None:
            active.discard(owner)
            pending.pop()
            continue
        try:
            resolved, children, explicit = _capture_stylesheet(dependency, documents, identities, active, standalone, read)
        except etree.XMLSyntaxError:
            # Generated templates may replace an invalid source before final validation.
            if not discovering:
                raise
            continue
        active.add(resolved)
        pending.append((resolved, children))
        explicit_method = explicit_method or explicit
    return explicit_method


def snapshot_stylesheet(path: Path, *, standalone=False, overlay=None) -> StylesheetSnapshot:
    documents: dict[str, bytes] = {}
    read = overlay.read if overlay is not None else _read_source
    explicit_method = _collect_stylesheets((path,), documents, standalone=standalone, read=read)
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
