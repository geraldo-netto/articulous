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

import logging
import os
import shutil
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Optional

from lxml import etree  # type: ignore[attr-defined]

from .filesystem import StagedOutput, atomic_output, file_generation, open_regular_file, validate_output_path
from .backends.saxon import run_transform_command
from .backends.saxon_input import saxon_inputs
from .stylesheet_graph import SnapshotResolver, StylesheetSnapshot, snapshot_stylesheet
from .xml_sources import reject_entity_references, safe_xml_parser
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

_ADAPTER_ERRORS = (ValueError, TypeError, OSError, etree.Error, subprocess.CalledProcessError)


def _transform_failure(operation, error):
    return TransformFailure(operation, str(error), getattr(error, 'returncode', None))


def safe_xslt_access_control() -> etree.XSLTAccessControl:
    return etree.XSLTAccessControl(
        read_file=False,
        write_file=False,
        create_dir=False,
        read_network=False,
        write_network=False,
    )


# ------------------------------------------------------------
# Engine strategy
# ------------------------------------------------------------

@dataclass(frozen=True, slots=True, eq=False, repr=False)
class _StylesheetRevision(str):
    owner: object
    path: str
    snapshot: StylesheetSnapshot

    def __new__(cls, owner, path, snapshot):
        return str.__new__(cls, snapshot.fingerprint)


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
        self._revision_owner = object()

    def prepare_stylesheet(self, path: Path) -> str:
        return self._prepare_stylesheet(path, None)

    def _prepare_stylesheet(self, path, overlay):
        try:
            snapshot = snapshot_stylesheet(path, standalone=self._standalone_stylesheets, overlay=overlay)
        except _ADAPTER_ERRORS as error:
            raise _transform_failure('prepare_stylesheet', error) from error
        return _StylesheetRevision(self._revision_owner, os.path.abspath(path), snapshot)

    def resolve_stylesheet_fingerprint(self, path: Path, fingerprint: str) -> str:
        return fingerprint

    def _stylesheet_snapshot(self, path: Path, fingerprint: Optional[str]) -> StylesheetSnapshot:
        if isinstance(fingerprint, _StylesheetRevision) and fingerprint.owner is self._revision_owner:
            if fingerprint.path == os.path.abspath(path):
                return fingerprint.snapshot
        snapshot = snapshot_stylesheet(path, standalone=self._standalone_stylesheets)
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
        self.overlay = overlay

    def wrap(self, engine):
        if not isinstance(engine, TransformEngine):
            return engine
        captured = _DeferredEngine(engine, self.overlay)
        self._engines.append(captured)
        return captured

    def freeze(self):
        for engine in self._engines:
            engine.freeze()
        self.overlay = None


class _DeferredEngine(XsltEngine):
    name = 'captured'

    def __init__(self, engine, overlay):
        super().__init__()
        self._engine = engine
        self._atomic_writer = type(engine) in (LxmlEngine, SaxonCEngine)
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
        if self._frozen:
            return
        for path in self._paths:
            self._paths[path] = self._prepare_captured_stylesheet(path)
        self._overlay = None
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
        revision = self.resolve_stylesheet_fingerprint(xsl_path, '')
        transform = self._engine._do_transform if self._atomic_writer else self._engine.run
        transform(xml_input, xsl_path, output_path, stylesheet_fingerprint=revision,
                  xml_base_uri=xml_base_uri, parameters=parameters)


def _lxml_input(xml_input, base_uri):
    if isinstance(xml_input, bytes):
        return xml_input, base_uri
    with open_regular_file(Path(os.path.realpath(xml_input))) as source:
        return source.read(), base_uri or str(xml_input)


class LxmlEngine(XsltEngine):
    _atomic_writer = True
    _compiled_limit = 8
    name = "lxml"

    def __init__(self):
        super().__init__()
        self._thread_local = threading.local()

    @property
    def cache_identity(self) -> str:
        return f"{self.name}:libxslt={etree.LIBXSLT_VERSION}:serialization=v7"

    def _stylesheet_cache(self) -> OrderedDict:
        cache = getattr(self._thread_local, "stylesheets", None)
        if cache is None:
            cache = OrderedDict()
            self._thread_local.stylesheets = cache
        return cache

    def _compiled_stylesheet(self, xsl_path: Path, fingerprint: Optional[str]):
        snapshot = self._stylesheet_snapshot(xsl_path, fingerprint)
        key = (snapshot.root_uri, snapshot.fingerprint)
        cache = self._stylesheet_cache()
        if key not in cache:
            parser = safe_xml_parser()
            parser.resolvers.add(SnapshotResolver(snapshot))
            transform = etree.XSLT(
                etree.fromstring(snapshot.documents[0][1], parser=parser, base_url=snapshot.root_uri),
                access_control=safe_xslt_access_control(),
            )
            cache[key] = transform, snapshot.explicit_method
            if len(cache) > self._compiled_limit:
                cache.popitem(last=False)
        else:
            cache.move_to_end(key)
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
        with saxon_inputs(snapshot, xml_input, xml_base_uri, parameters) as (source, stylesheet, arguments):
            self._run_saxon(source, stylesheet, output_path, arguments)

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

def _required_stylesheets(config, only_sections):
    configured = config.get("engines", {})
    sections_to_build = only_sections or configured or sections.SECTION_XSL
    return sorted(sections.SECTION_XSL[name] for name in sections_to_build
                  if configured.get(name) != "native")


def check_dependencies(config, project_root: Path, *, only_sections=None) -> None:
    """
    Ensure required *input* directories and XSL files exist. Raises
    :class:`FileNotFoundError` on anything missing. The output directory
    is intentionally not checked here — :func:`run_build` creates it.
    """
    paths = config["paths"]
    content_dir = project_root / paths["content_dir"]
    xsl_dir = project_root / paths["xsl_dir"]

    if not content_dir.is_dir():
        raise FileNotFoundError(f"Required directory 'content_dir' not found: {content_dir}")
    required_xsl = _required_stylesheets(config, only_sections)
    if not required_xsl:
        return
    if not xsl_dir.is_dir():
        raise FileNotFoundError(f"Required directory 'xsl_dir' not found: {xsl_dir}")

    pages_dir = xsl_dir / "pages"
    if not pages_dir.is_dir():
        raise FileNotFoundError(f"Missing XSL pages directory: {pages_dir}")

    for fname in required_xsl:
        f = pages_dir / fname
        if not f.is_file():
            raise FileNotFoundError(f"Missing required XSL file: {f}")

    logging.debug("All dependencies verified successfully.")
