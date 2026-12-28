"""
Transform engines and the dependency-check machinery that backs them.

Concrete XSLT adapters share :class:`XsltEngine` snapshot and dry-run machinery.
The pipeline calls these adapters through the internal ``TransformEngine``
protocol. NativeEngine
identifies native writers implemented by the build pipeline.

Section-to-XSL metadata lives in :mod:`articulous.sections` so config,
CLI validation, dependency checks, and the build pipeline cannot drift.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Optional
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

from lxml import etree  # type: ignore[attr-defined]

from .filesystem import StagedOutput, atomic_output, file_generation, open_regular_file, validate_output_path
from .backends.saxon import run_transform_command
from .backends.lxml_output import serialized_result
from .native_workspace import native_workspace
from . import configuration_contracts, sections
from .transform_contracts import (
    TransformEngine, TransformFailure, TransformParameters,
    XmlInput, require_parameters,
)

__all__ = [
    "LxmlEngine",
    "NativeEngine",
    "SaxonCEngine",
    "check_dependencies",
    "configure_saxonc",
    "make_engine",
    "safe_xml_parser",
    "safe_xslt_access_control",
]

_XSL_NAMESPACE = {"xsl": "http://www.w3.org/1999/XSL/Transform"}
# Linux admits at least 128 KiB of arguments plus environment; parameters use at most a quarter.
_SAXON_ARGUMENT_BYTES = 32 * 1024
_ARGUMENT_OVERHEAD = 9  # terminating NUL and argv pointer
_ADAPTER_ERRORS = (ValueError, TypeError, OSError, etree.Error, subprocess.CalledProcessError)


def _transform_failure(operation, error):
    return TransformFailure(operation, str(error), getattr(error, 'returncode', None))


def safe_xml_parser() -> etree.XMLParser:
    """
    Parser settings for in-process article and stylesheet XML reads.

    Disables external entity resolution, network access, and DTD loading
    so untrusted article XML cannot exfiltrate files or hit internal
    endpoints (SonarQube python:S2755).
    """
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )


def reject_entity_references(root):
    if root.getroottree().docinfo.doctype and next(root.iter(etree.Entity), None) is not None:
        raise ValueError("Unsupported XML entity reference")


def safe_xslt_access_control() -> etree.XSLTAccessControl:
    return etree.XSLTAccessControl(
        read_file=False,
        write_file=False,
        create_dir=False,
        read_network=False,
        write_network=False,
    )


def _stylesheet_uri_path(value: str) -> Path:
    uri = urlsplit(value)
    if uri.scheme != "file" or uri.netloc not in ("", "localhost"):
        raise ValueError("Stylesheet dependencies must use local file URIs")
    if uri.query or uri.fragment:
        raise ValueError("Stylesheet dependency URIs cannot include queries or fragments")
    return Path(url2pathname(uri.path))


@dataclass(frozen=True)
class _StylesheetSnapshot:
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


def _capture_stylesheet(path, documents, active, standalone, overlay):
    logical = Path(os.path.abspath(path))
    uri = logical.as_uri()
    resolved = overlay.resolve(logical) if overlay is not None else logical.resolve()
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
    pending: list[tuple[Path | None, Iterator[Path]]] = [(None, iter((path,)))]
    while pending:
        owner, dependencies = pending[-1]
        dependency = next(dependencies, None)
        if dependency is None:
            active.discard(owner)
            pending.pop()
            continue
        resolved, children, explicit = _capture_stylesheet(dependency, documents, active, standalone, overlay)
        active.add(resolved)
        pending.append((resolved, children))
        explicit_method = explicit_method or explicit
    return explicit_method


def _snapshot_stylesheet(path: Path, *, standalone=False, overlay=None) -> _StylesheetSnapshot:
    if overlay is not None:
        path = overlay.logical_path(Path(os.path.abspath(path)))
    documents: dict[str, bytes] = {}
    explicit_method = _collect_stylesheets(path, documents, standalone=standalone, overlay=overlay)
    digest = hashlib.sha256()
    for uri, content in documents.items():
        for data in (uri.encode("utf-8"), content):
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    return _StylesheetSnapshot(next(iter(documents)), tuple(documents.items()), digest.hexdigest(), explicit_method)


class _SnapshotResolver(etree.Resolver):
    def __init__(self, snapshot: _StylesheetSnapshot):
        self._documents = dict(snapshot.documents)

    def resolve(self, url, pubid, context):
        uri = Path(os.path.abspath(_stylesheet_uri_path(url))).as_uri()
        if uri not in self._documents:
            raise ValueError(f"Stylesheet resource is outside the captured snapshot: {uri}")
        return self.resolve_string(self._documents[uri], context, base_url=uri)


# ------------------------------------------------------------
# Engine strategy
# ------------------------------------------------------------

class XsltEngine(ABC):
    """
    Abstract base class for XSLT transformation engines.

    Subclasses implement ``_do_transform``; ``run`` owns the dry-run
    guard, path coercion, and parent-dir creation so every engine
    behaves identically at the call site.

    ``xml_input`` may be a :class:`Path` (existing file on disk) or
    :class:`bytes` (an in-memory XML document). The latter lets the
    pipeline hand a freshly-synthesised model XML to lxml without the
    write-temp-then-re-read round-trip; engines that need a real path
    (SaxonC) materialise the bytes themselves.
    """
    # ``name`` is the strategy-registry key (see :func:`make_engine`) and
    # also identifies the engine in the dry-run debug log.
    name: ClassVar[str]
    _standalone_stylesheets = False

    def __init__(self):
        self._snapshots: dict[tuple[str, str], _StylesheetSnapshot] = {}

    def prepare_stylesheet(self, path: Path) -> str:
        return self._prepare_stylesheet(path, None)

    def _prepare_stylesheet(self, path, overlay):
        try:
            snapshot = _snapshot_stylesheet(path, standalone=self._standalone_stylesheets, overlay=overlay)
        except _ADAPTER_ERRORS as error:
            raise _transform_failure('prepare_stylesheet', error) from error
        self._snapshots[(Path(os.path.abspath(path)).as_uri(), snapshot.fingerprint)] = snapshot
        return snapshot.fingerprint

    def resolve_stylesheet_fingerprint(self, path: Path, fingerprint: str) -> str:
        return fingerprint

    def _stylesheet_snapshot(self, path: Path, fingerprint: Optional[str]) -> _StylesheetSnapshot:
        uri = Path(os.path.abspath(path)).as_uri()
        snapshot = self._snapshots.get((uri, fingerprint or ""))
        if snapshot is None:
            snapshot = _snapshot_stylesheet(path, standalone=self._standalone_stylesheets)
            if fingerprint is not None and fingerprint != snapshot.fingerprint:
                raise ValueError(f"Stylesheet fingerprint changed since planning: {path}")
        return snapshot

    @property
    @abstractmethod
    def cache_identity(self) -> str:
        ...

    def run(
        self,
        xml_input: XmlInput,
        xsl_path: Path,
        output_path: Path,
        dry_run: bool = False,
        stylesheet_fingerprint: Optional[str] = None,
        xml_base_uri: Optional[str] = None,
        parameters: TransformParameters | None = None,
    ) -> None:
        """Run the transform unless dry-run is set; returns ``None``."""
        try:
            require_parameters(parameters)
            self._run_transform(xml_input, xsl_path, output_path, dry_run,
                                stylesheet_fingerprint, xml_base_uri, parameters)
        except TransformFailure:
            raise
        except _ADAPTER_ERRORS as error:
            raise _transform_failure('transform', error) from error

    _atomic_writer = False

    def _run_transform(self, xml_input, xsl_path, output_path, dry_run,
                       stylesheet_fingerprint, xml_base_uri, parameters):
        if type(dry_run) is not bool:
            raise ValueError('Transform dry_run must be boolean')
        xsl_path = Path(xsl_path)
        output_path = Path(output_path)
        normalised: XmlInput = (
            xml_input if isinstance(xml_input, bytes) else Path(xml_input)
        )

        if dry_run:
            if self._standalone_stylesheets:
                self._stylesheet_snapshot(xsl_path, stylesheet_fingerprint)
            label = "<bytes>" if isinstance(normalised, bytes) else normalised
            logging.debug(f"[DRY RUN] {self.name}: {label} -> {output_path}")
            return

        if not self._atomic_writer:
            validate_output_path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
        self._do_transform(
            normalised, xsl_path, output_path, stylesheet_fingerprint, xml_base_uri, parameters,
        )

    @abstractmethod
    def _do_transform(
        self,
        xml_input: XmlInput,
        xsl_path: Path,
        output_path: Path,
        stylesheet_fingerprint: Optional[str] = None,
        xml_base_uri: Optional[str] = None,
        parameters: TransformParameters | None = None,
    ) -> None:
        ...


class NativeEngine:
    name = "native"

    @property
    def cache_identity(self) -> str:
        return "native:v3"


class StylesheetCapture:
    def __init__(self, overlay=None):
        self._engines = []
        self._overlay = overlay

    def wrap(self, engine):
        if not isinstance(engine, TransformEngine):
            return engine
        captured = _DeferredEngine(engine, self._overlay)
        self._engines.append(captured)
        return captured

    def freeze(self):
        for engine in self._engines:
            engine.freeze()


class _DeferredEngine(XsltEngine):
    name = 'captured'

    def __init__(self, engine, overlay):
        super().__init__()
        self._engine = engine
        self._overlay = overlay
        self._paths = {}
        self._frozen = False

    @property
    def cache_identity(self):
        return self._engine.cache_identity

    def prepare_stylesheet(self, path):
        if self._frozen:
            raise TransformFailure('capture', 'Stylesheet capture is frozen')
        path = Path(path)
        self._paths[path] = ''
        return path.as_posix()

    def freeze(self):
        for path in self._paths:
            self._paths[path] = self._prepare_captured_stylesheet(path)
        self._frozen = True

    def _prepare_captured_stylesheet(self, path):
        if isinstance(self._engine, XsltEngine):
            return self._engine._prepare_stylesheet(path, self._overlay)
        return self._engine.prepare_stylesheet(path)

    def resolve_stylesheet_fingerprint(self, path, fingerprint):
        if not self._frozen:
            raise TransformFailure('capture', 'Stylesheet capture is not frozen')
        try:
            return self._paths[Path(path)]
        except (KeyError, TypeError, ValueError) as error:
            raise TransformFailure('capture', 'Stylesheet was not captured') from error

    def _do_transform(self, xml_input, xsl_path, output_path, stylesheet_fingerprint=None,
                      xml_base_uri=None, parameters=None):
        self._engine.run(xml_input, xsl_path, output_path,
                         stylesheet_fingerprint=self.resolve_stylesheet_fingerprint(xsl_path, ''),
                         xml_base_uri=xml_base_uri, parameters=parameters)


def _lxml_input(xml_input, base_uri):
    if isinstance(xml_input, bytes):
        return xml_input, base_uri
    with open_regular_file(Path(os.path.realpath(xml_input))) as source:
        return source.read(), str(xml_input)


class LxmlEngine(XsltEngine):
    _atomic_writer = True
    name = "lxml"

    def __init__(self):
        super().__init__()
        self._thread_local = threading.local()

    @property
    def cache_identity(self) -> str:
        return f"{self.name}:libxslt={etree.LIBXSLT_VERSION}:serialization=v7"

    def _stylesheet_cache(self) -> dict:
        cache = getattr(self._thread_local, "stylesheets", None)
        if cache is None:
            cache = {}
            self._thread_local.stylesheets = cache
        return cache

    def _compiled_stylesheet(self, xsl_path: Path, fingerprint: Optional[str]):
        snapshot = self._stylesheet_snapshot(xsl_path, fingerprint)
        key = (snapshot.root_uri, snapshot.fingerprint)
        cache = self._stylesheet_cache()
        if key not in cache:
            parser = safe_xml_parser()
            parser.resolvers.add(_SnapshotResolver(snapshot))
            transform = etree.XSLT(
                etree.fromstring(snapshot.documents[0][1], parser=parser, base_url=snapshot.root_uri),
                access_control=safe_xslt_access_control(),
            )
            cache[key] = transform, snapshot.explicit_method
        return cache[key]

    def _do_transform(
        self, xml_input, xsl_path, output_path, stylesheet_fingerprint=None, xml_base_uri=None,
        parameters=None,
    ):
        logging.debug(f"Running lxml transform -> {output_path}")
        try:
            content, base_uri = _lxml_input(xml_input, xml_base_uri)
            dom = etree.fromstring(content, parser=safe_xml_parser(), base_url=base_uri)
            reject_entity_references(dom)
            xslt, explicit_method = self._compiled_stylesheet(
                xsl_path, stylesheet_fingerprint,
            )
            result = xslt(dom, **{key: etree.XSLT.strparam(value) for key, value in (parameters or {}).items()})
        except (etree.XMLSyntaxError, etree.XSLTParseError, etree.XSLTApplyError):
            logging.exception("lxml transform failed")
            raise
        with atomic_output(output_path, generated=True) as staged:
            staged.write_bytes(serialized_result(result, infer_html=not explicit_method))


def _xml_with_base(content: bytes, base_uri: Optional[str]) -> bytes:
    if base_uri is None:
        return content
    root = etree.fromstring(content, parser=safe_xml_parser(), base_url=base_uri)
    reject_entity_references(root)
    root.set("{http://www.w3.org/XML/1998/namespace}base", root.base)
    return etree.tostring(root.getroottree(), doctype="")


def _saxon_input_bytes(xml_input, base_uri):
    if isinstance(xml_input, bytes):
        return _xml_with_base(xml_input, base_uri)
    with open_regular_file(xml_input) as source:
        content = source.read()
    return _xml_with_base(content, base_uri or xml_input.resolve().as_uri())


def _expanded_name(node, name: str) -> Optional[str]:
    if name.startswith("Q{"):
        namespace, _, local = name[2:].partition("}")
        return f"{{{namespace.strip()}}}{local}" if namespace.strip() else local
    prefix, separator, local = name.partition(":")
    if not separator:
        return name
    namespace = "http://www.w3.org/XML/1998/namespace" if prefix == "xml" else node.nsmap.get(prefix)
    return None if namespace is None else f"{{{namespace}}}{local}"


def _parameter_declarations(root, expanded: str):
    return [node for node in root.iterchildren("{http://www.w3.org/1999/XSL/Transform}param")
            if _expanded_name(node, node.get("name", "").strip()) == expanded]


def _materialize_parameter(root, name: str, expanded: str, value: str) -> None:
    nodes = _parameter_declarations(root, expanded)
    if not nodes:
        nodes = [etree.Element("{http://www.w3.org/1999/XSL/Transform}param", name=name)]
        root.insert(0, nodes[0])
    for node in nodes:
        for child in node:
            node.remove(child)
        node.text = None
        node.attrib.pop("required", None)
        node.set("select", "'" + value.replace("'", "''") + "'")


def _saxon_parameter_name(root, name: str) -> str:
    expanded = _expanded_name(root, name)
    if expanded is None:
        raise ValueError(f"Undeclared transform parameter namespace prefix: {name.partition(':')[0]}")
    return expanded


def _expanded_parameters(root, parameters):
    names = {}
    for name in parameters or {}:
        expanded = _saxon_parameter_name(root, name)
        if expanded in names:
            raise ValueError(f"Transform parameters {names[expanded]!r} and {name!r} name the same parameter")
        names[expanded] = name
    return names


def _argument_cost(name: str, value: str) -> int:
    return len(f"{name}={value}".encode("utf-8")) + _ARGUMENT_OVERHEAD


def _saxon_parameters(root, parameters) -> dict[str, str]:
    command_parameters = {}
    remaining = _SAXON_ARGUMENT_BYTES
    entries = [(_argument_cost(expanded, parameters[name]), expanded, name)
               for expanded, name in _expanded_parameters(root, parameters).items()]
    # Embedding turns untyped arguments into strings, so short, possibly typed values get the budget first.
    for cost, expanded, name in sorted(entries):
        value = parameters[name]
        if "=" not in expanded and cost <= remaining:
            command_parameters[expanded] = value
            remaining -= cost
        else:
            _materialize_parameter(root, name, expanded, value)
    return command_parameters


def _saxon_configuration(workspace):
    payload = (b'<configuration xmlns="http://saxon.sf.net/ns/configuration">'
               b'<global allowedProtocols="#none"/></configuration>')
    with workspace.named_file('w+b', suffix='.xml') as configuration:
        configuration.write(payload)
        return Path(configuration.name)


def _emit_native_output(stdout, stderr):
    if stdout:
        sys.stdout.write(stdout)
    if stderr:
        sys.stderr.write(stderr)


class SaxonCEngine(XsltEngine):
    _atomic_writer = True
    _standalone_stylesheets = True
    name = "saxonc"

    def __init__(self, saxonc_bin: Path):
        super().__init__()
        self.saxonc_bin = saxonc_bin
        self._binary_revision = None

    @property
    def cache_identity(self) -> str:
        binary, revision = self._bound_binary()
        return f"{self.name}:{binary}:{revision}:ext=off:xi=off:protocols=none:owned-inputs=v2"

    def _current_binary(self):
        binary = self.saxonc_bin.resolve()
        try:
            revision = ':'.join(str(part) for part in file_generation(binary.stat()))
        except OSError:
            revision = "missing"
        return binary, revision

    def _bound_binary(self):
        if self._binary_revision is None:
            self._binary_revision = self._current_binary()
        return self._binary_revision

    def _require_bound_binary(self):
        current = self._current_binary()
        if self._binary_revision is None:
            self._binary_revision = current
        if current != self._binary_revision:
            raise ValueError(f'SaxonC executable changed since planning: {self.saxonc_bin}')
        return current[0]

    def _do_transform(
        self, xml_input, xsl_path, output_path, stylesheet_fingerprint=None, xml_base_uri=None,
        parameters=None,
    ):
        snapshot = self._stylesheet_snapshot(xsl_path, stylesheet_fingerprint)
        root = etree.fromstring(
            snapshot.documents[0][1], parser=safe_xml_parser(), base_url=snapshot.root_uri,
        )
        root.set("{http://www.w3.org/XML/1998/namespace}base", root.base)
        parameters = _saxon_parameters(root, parameters)
        with native_workspace() as workspace:
            with workspace.named_file("w+b", suffix=".xsl") as stylesheet:
                stylesheet.write(etree.tostring(root))
                captured_xsl = Path(stylesheet.name)
            with workspace.named_file("w+b", suffix=".xml") as f:
                f.write(_saxon_input_bytes(xml_input, xml_base_uri))
                xml_input = Path(f.name)
            self._run_saxon(xml_input, captured_xsl, output_path, parameters)

    def _run_saxon(self, xml_path: Path, xsl_path: Path, output_path: Path, parameters=None):
        # Absolute paths prevent filenames from being interpreted as CLI flags.
        resolved = {
            "xml": xml_path.resolve(),
            "xsl": xsl_path.resolve(),
            "output": output_path.absolute(),
        }
        for label, p in resolved.items():
            if str(p).startswith("-"):
                raise ValueError(
                    f"SaxonC {label} path begins with '-', which can be "
                    f"misparsed by the Saxon CLI: {p}"
                )
        with native_workspace() as workspace, atomic_output(resolved["output"], generated=True) as staged:
            assert isinstance(staged, StagedOutput)
            configuration = _saxon_configuration(workspace)
            cmd = [
                str(self._require_bound_binary()),
                "-ext:off",
                "-xi:off",
                f"-config:{configuration}",
                f"-s:{resolved['xml']}",
                f"-xsl:{resolved['xsl']}",
                f"-o:/dev/fd/{staged.fd}",
            ]
            _invoke_saxon(cmd, parameters or {}, staged.fd)
            self._require_bound_binary()


def _invoke_saxon(command, parameters, fd):
    logging.debug("Running SaxonC: %s; parameter lengths: %s",
                  ' '.join(command), {name: len(value) for name, value in parameters.items()})
    arguments = [*command, *(f"{name}={value}" for name, value in parameters.items())]
    try:
        result = run_transform_command(arguments, pass_fds=(fd,))
    except subprocess.CalledProcessError as error:
        _emit_native_output(error.stdout, error.stderr)
        logging.error("SaxonC transform failed (exit %s)", error.returncode)
        raise subprocess.CalledProcessError(error.returncode, command, error.stdout, error.stderr) from None
    else:
        _emit_native_output(result.stdout, result.stderr)


# ------------------------------------------------------------
# Engine factories + validation
# ------------------------------------------------------------

def configure_saxonc(config) -> Optional[Path]:
    """
    Find an executable Transform binary, or return ``None``.
    The engine factory applies lxml fallback to configured SaxonC sections.
    """
    saxon_home = config["saxonc"].get("home")
    if not saxon_home:
        discovered = shutil.which("Transform")
        if discovered:
            logging.info(f"SaxonC detected on PATH: {discovered}")
            return Path(discovered)
        logging.debug("SaxonC home not configured and Transform not on PATH")
        return None

    transform_bin = Path(saxon_home) / "bin" / "Transform"
    if not transform_bin.is_file() or not os.access(transform_bin, os.X_OK):
        logging.warning(f"SaxonC Transform binary not executable at: {transform_bin}")
        return None

    logging.info(f"SaxonC detected at: {transform_bin}")
    return transform_bin


def make_engine(
    name: object, saxonc_bin: Optional[Path],
) -> TransformEngine | NativeEngine:
    """
    Return the engine instance for a configured engine name.

    Unknown engine names raise :class:`ValueError` so a typo in the
    config surfaces at build-context construction rather than as a
    surprising silent fallback. (The same set of names is enforced
    earlier by :func:`validate_engines`; the check here protects
    direct callers.) Requesting ``"saxonc"`` without a usable binary
    still falls back to the lxml engine, matching the historical
    behaviour.
    """
    if not configuration_contracts.valid_engine_name(name):
        raise ValueError(
            f"Unknown engine name {name!r}; "
            f"must be one of {sorted(configuration_contracts.VALID_ENGINES)}"
        )
    if name == "native":
        return NativeEngine()
    if name == "saxonc" and saxonc_bin is not None:
        return SaxonCEngine(saxonc_bin)
    return LxmlEngine()


# ------------------------------------------------------------
# Dependency check
# ------------------------------------------------------------

def check_dependencies(config, project_root: Path) -> None:
    """
    Ensure required *input* directories and XSL files exist. Raises
    :class:`FileNotFoundError` on anything missing. The output directory
    is intentionally not checked here — :func:`run_build` creates it.
    """
    paths = config["paths"]
    content_dir = project_root / paths["content_dir"]
    xsl_dir = project_root / paths["xsl_dir"]

    for d, name in [
        (content_dir, "content_dir"),
        (xsl_dir, "xsl_dir"),
    ]:
        if not d.is_dir():
            raise FileNotFoundError(
                f"Required directory '{name}' not found: {d}"
            )

    pages_dir = xsl_dir / "pages"
    if not pages_dir.is_dir():
        raise FileNotFoundError(f"Missing XSL pages directory: {pages_dir}")

    configured = config.get("engines")
    required_xsl = sections.REQUIRED_XSL_FILES
    if isinstance(configured, dict):
        required_xsl = sorted(
            sections.SECTION_XSL[section]
            for section, name in configured.items()
            if name != "native"
        )
    for fname in required_xsl:
        f = pages_dir / fname
        if not f.is_file():
            raise FileNotFoundError(f"Missing required XSL file: {f}")

    logging.debug("All dependencies verified successfully.")
