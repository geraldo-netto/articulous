"""Unit tests for articulous.engines."""
import logging
import os
import random
import shutil
import subprocess
import sys
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from unittest import mock

import lxml.etree as etree
import pytest

from articulous.engines import (
    LxmlEngine,
    NativeEngine,
    SaxonCEngine,
    check_dependencies,
    configure_saxonc,
    make_engine,
    safe_xslt_access_control,
    safe_xml_parser,
)
from articulous.filesystem import TempWorkspace
from articulous.stylesheet_graph import SnapshotResolver, snapshot_stylesheet
from articulous.configuration_contracts import VALID_ENGINES, validate_engines
from articulous.sections import REQUIRED_XSL_FILES, SECTION_XSL
from articulous.transform_contracts import TransformEngine, TransformFailure


MINIMAL_XSLT = (
    '<xsl:stylesheet version="1.0" '
    'xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
    '<xsl:template match="/"><out/></xsl:template>'
    "</xsl:stylesheet>"
)


# --- module-level constants ---

def test_compat07_metadata_is_exported_by_its_registry():
    from articulous import engines
    assert {"SECTION_XSL", "REQUIRED_XSL_FILES", "VALID_ENGINES"}.isdisjoint(vars(engines))


def test_required_xsl_files_match_section_xsl():
    assert set(REQUIRED_XSL_FILES) == set(SECTION_XSL.values())


def test_valid_engines_set():
    assert VALID_ENGINES == {"saxonc", "lxml", "native"}


def test_review28_16_engine_owns_stylesheet_preparation():
    from articulous import engines
    assert "stylesheet_hash" not in vars(engines)
    assert "stylesheet_hash" not in engines.__all__


def test_prepare_stylesheet_tracks_transitive_includes(tmp_path):
    included = tmp_path / "included.xsl"
    included.write_text(MINIMAL_XSLT)
    main = tmp_path / "main.xsl"
    main.write_text(
        MINIMAL_XSLT.replace(
            "<xsl:template",
            '<xsl:include href="included.xsl"/><xsl:template',
            1,
        )
    )
    engine = LxmlEngine()
    first = engine.prepare_stylesheet(main)
    included.write_text(MINIMAL_XSLT.replace("<out/>", "<changed/>"))
    assert engine.prepare_stylesheet(main) != first


def test_prepare_stylesheet_handles_repeated_dependency(tmp_path):
    included = tmp_path / "included.xsl"
    included.write_text(MINIMAL_XSLT)
    main = tmp_path / "main.xsl"
    main.write_text(
        MINIMAL_XSLT.replace(
            "<xsl:template",
            '<xsl:include href="included.xsl"/>'
            '<xsl:include href="included.xsl"/>'
            "<xsl:template",
            1,
        )
    )
    assert len(LxmlEngine().prepare_stylesheet(main)) == 64


@pytest.mark.parametrize("kind", ["fifo", "device"])
def test_prepare_stylesheet_rejects_special_dependencies(tmp_path, kind):
    dependency = tmp_path / "included.xsl"
    if kind == "fifo":
        os.mkfifo(dependency)
    else:
        dependency.symlink_to("/dev/null")
    main = tmp_path / "main.xsl"
    main.write_text(MINIMAL_XSLT.replace(
        "<xsl:template", '<xsl:include href="included.xsl"/><xsl:template', 1,
    ))
    result = subprocess.run(
        [sys.executable, "-c", "from pathlib import Path; import sys; "
         "from articulous.engines import LxmlEngine; LxmlEngine().prepare_stylesheet(Path(sys.argv[1]))",
         str(main)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=5,
    )
    assert result.returncode != 0
    assert b"Path must be a regular file" in result.stderr


def test_prepare_stylesheet_rejects_dependency_swapped_during_open(tmp_path, monkeypatch):
    dependency = tmp_path / "included.xsl"
    dependency.write_text(MINIMAL_XSLT)
    main = tmp_path / "main.xsl"
    main.write_text(MINIMAL_XSLT.replace(
        "<xsl:template", '<xsl:include href="included.xsl"/><xsl:template', 1,
    ))
    original_open = os.open

    def swap_before_open(path, flags, mode=0o777):
        if Path(path) == dependency:
            dependency.unlink()
            os.mkfifo(dependency)
        return original_open(path, flags, mode)

    monkeypatch.setattr(os, "open", swap_before_open)
    with pytest.raises(ValueError, match="Opened path must be a regular file"):
        LxmlEngine().prepare_stylesheet(main)


def test_engine_cache_identities_include_runtime(tmp_path):
    binary = tmp_path / "Transform"
    binary.write_text("binary")
    assert "libxslt=" in LxmlEngine().cache_identity
    assert str(binary.resolve()) in SaxonCEngine(binary).cache_identity
    assert "missing" in SaxonCEngine(tmp_path / "missing").cache_identity


@pytest.mark.parametrize("absolute", [False, True])
def test_stylesheet_dependencies_respect_uris_and_xml_base(tmp_path, absolute):
    included = tmp_path / "includes/common file.xsl"
    included.parent.mkdir()
    included.write_text(MINIMAL_XSLT)
    href = included.as_uri() if absolute else "common%20file.xsl"
    main = tmp_path / "main.xsl"
    main.write_text(
        '<xsl:stylesheet version="1.0" xml:base="includes/" '
        'xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:include href="{href}"/></xsl:stylesheet>'
    )
    output = tmp_path / "page.xml"
    engine = LxmlEngine()
    engine.run(b"<root/>", main, output)
    assert etree.parse(str(output)).getroot().tag == "out"
    included.write_text(MINIMAL_XSLT.replace("<out/>", "<changed/>"))
    engine.run(b"<root/>", main, output)
    assert etree.parse(str(output)).getroot().tag == "changed"


def _including_stylesheet(href, xml_base=""):
    return (
        '<xsl:stylesheet version="1.0" '
        'xmlns:xsl="http://www.w3.org/1999/XSL/Transform" '
        f'xml:base="{xml_base}"><xsl:include href="{href}"/></xsl:stylesheet>'
    )


@pytest.mark.parametrize("xml_base", ["", "shared/"])
def test_stylesheet_symlinks_keep_logical_dependency_bases(tmp_path, xml_base):
    pages = tmp_path / "pages"
    templates = tmp_path / "templates"
    library = tmp_path / "library"
    for directory in (pages / xml_base, templates / xml_base, library):
        directory.mkdir(parents=True)
    physical = templates / "main.xsl"
    physical.write_text(_including_stylesheet("common.xsl", xml_base))
    main = pages / "main.xsl"
    main.symlink_to(physical)
    common = library / "common.xsl"
    common.write_text(_including_stylesheet("leaf.xsl"))
    (pages / xml_base / "common.xsl").symlink_to(common)
    (templates / xml_base / "common.xsl").write_text(MINIMAL_XSLT)
    (library / "leaf.xsl").write_text(MINIMAL_XSLT.replace("<out/>", "<physical/>"))
    logical = pages / xml_base / "leaf.xsl"
    logical.write_text(MINIMAL_XSLT)
    engine = LxmlEngine()
    first = engine.prepare_stylesheet(main)
    output = tmp_path / "page.xml"
    engine.run(b"<root/>", main, output, stylesheet_fingerprint=first)
    assert etree.parse(str(output)).getroot().tag == "out"
    logical.write_text(MINIMAL_XSLT.replace("<out/>", "<logical/>"))
    assert engine.prepare_stylesheet(main) != first
    engine.run(b"<root/>", main, output)
    assert etree.parse(str(output)).getroot().tag == "logical"


def test_lxml_compiles_only_captured_stylesheet_bytes(tmp_path, monkeypatch):
    main = tmp_path / "main.xsl"
    main.write_text(_including_stylesheet("included.xsl"))
    included = tmp_path / "included.xsl"
    included.write_text(MINIMAL_XSLT)
    engine = LxmlEngine()
    fingerprint = engine.prepare_stylesheet(main)
    main.unlink()
    included.unlink()

    def unexpected_read(_path):
        pytest.fail("Compilation reopened a stylesheet after capture")

    monkeypatch.setattr("articulous.stylesheet_graph.open_regular_file", unexpected_read)
    output = tmp_path / "page.xml"
    engine.run(b"<root/>", main, output, stylesheet_fingerprint=fingerprint)
    assert etree.parse(str(output)).getroot().tag == "out"


def test_snapshot_resolver_rejects_uncaptured_resources(tmp_path):
    main = tmp_path / "main.xsl"
    main.write_text(MINIMAL_XSLT)
    outside = tmp_path / "outside.xsl"
    outside.write_text(MINIMAL_XSLT)
    resolver = SnapshotResolver(snapshot_stylesheet(main))
    with pytest.raises(ValueError, match="outside the captured snapshot"):
        resolver.resolve(outside.as_uri(), None, None)


def test_stylesheet_alias_cycle_is_rejected(tmp_path):
    main = tmp_path / "main.xsl"
    main.write_text(_including_stylesheet("nested/main.xsl"))
    (tmp_path / "nested").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="Circular stylesheet dependency"):
        LxmlEngine().prepare_stylesheet(main)


def test_engine_rejects_uncaptured_mismatched_fingerprint(tmp_path):
    main = tmp_path / "main.xsl"
    main.write_text(MINIMAL_XSLT)
    output = tmp_path / "page.xml"
    output.write_text("keep")
    with pytest.raises(ValueError, match="fingerprint changed since planning"):
        LxmlEngine().run(b"<root/>", main, output, stylesheet_fingerprint="unverified")
    assert output.read_text() == "keep"


@pytest.mark.parametrize("href", [
    "https://example.invalid/style.xsl", "file://remote/style.xsl",
    "style.xsl?query", "style.xsl#fragment",
])
def test_stylesheet_dependency_policy_rejects_unsupported_uris(tmp_path, href):
    path = tmp_path / "main.xsl"
    path.write_text(
        '<xsl:stylesheet version="1.0" '
        'xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:include href="{href}"/></xsl:stylesheet>'
    )
    with pytest.raises(ValueError, match="Stylesheet dependenc"):
        LxmlEngine().prepare_stylesheet(path)


def test_safe_xml_parser_is_xxe_safe(tmp_path):
    """Behavioural check: external entities do not get expanded."""
    payload = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<foo>&xxe;</foo>'
    )
    root = etree.fromstring(payload.encode(), parser=safe_xml_parser())
    assert (root.text or "") == ""  # entity not expanded


def test_safe_xslt_access_control_disables_reads():
    access = safe_xslt_access_control()
    assert access is not None


# --- LxmlEngine ---

def test_lxml_engine_runs_with_path(tmp_path):
    xml = tmp_path / "x.xml"
    xml.write_text("<root/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    LxmlEngine().run(xml, xsl, out)
    assert out.exists()


def test_lxml_engine_runs_with_bytes(tmp_path):
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    LxmlEngine().run(b"<root/>", xsl, out)
    assert out.exists()


@pytest.mark.parametrize("encoding", ["ISO-8859-1", "UTF-8"])
def test_lxml_html_respects_declared_encoding(tmp_path, encoding):
    xsl = tmp_path / "page.xsl"
    xsl.write_text(
        '<xsl:stylesheet version="1.0" '
        'xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        f'<xsl:output method="html" encoding="{encoding}"/>'
        '<xsl:template match="/"><html><head><title>café</title></head>'
        '<body>café</body></html></xsl:template></xsl:stylesheet>',
        encoding="utf-8",
    )
    output = tmp_path / "page.html"
    LxmlEngine().run(b"<root/>", xsl, output)
    assert etree.HTML(output.read_bytes()).findtext("body") == "café"


def test_lxml_engine_caches_stylesheet_by_fingerprint(tmp_path):
    xml = tmp_path / "x.xml"
    xml.write_text("<root/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    engine = LxmlEngine()
    first = engine.prepare_stylesheet(xsl)
    real_xslt = etree.XSLT
    with mock.patch(
        "articulous.engines.etree.XSLT", side_effect=real_xslt,
    ) as compile_xslt:
        engine.run(xml, xsl, out, stylesheet_fingerprint=first)
        engine.run(xml, xsl, out, stylesheet_fingerprint=first)
        xsl.write_text(MINIMAL_XSLT.replace("<out/>", "<changed/>"))
        second = engine.prepare_stylesheet(xsl)
        engine.run(xml, xsl, out, stylesheet_fingerprint=second)
    assert compile_xslt.call_count == 2


def test_prepared_revisions_release_graphs_and_recompile_live_tokens(tmp_path):
    engine = LxmlEngine()
    path = tmp_path / 'page.xsl'
    output = tmp_path / 'page.xml'
    snapshots = []
    first = token = None
    for number in range(100):
        path.write_text(MINIMAL_XSLT.replace('<out/>', f'<out n="{number}"/>'))
        token = engine.prepare_stylesheet(path)
        if number == 0:
            first = token
        snapshots.append(weakref.ref(engine._stylesheet_snapshot(path, token)))
        engine.run(b'<root/>', path, output, stylesheet_fingerprint=token)
    del token
    assert first is not None
    assert sum(ref() is not None for ref in snapshots) == 1
    assert len(engine._stylesheet_cache()) == 8
    path.unlink()
    engine.run(b'<root/>', path, output, stylesheet_fingerprint=first)
    assert etree.parse(str(output)).getroot().get('n') == '0'
    del first
    assert snapshots[0]() is None


def test_revision_scope_and_plain_digest_fuzz(tmp_path):
    rng = random.Random(33018)
    engine = LxmlEngine()
    path = tmp_path / 'page.xsl'
    path.write_text(MINIMAL_XSLT)
    token = engine.prepare_stylesheet(path)
    output = tmp_path / 'page.xml'
    engine.run(b'<root/>', path, output, stylesheet_fingerprint=str(token))
    for length in (0, 1, 63, 64, 65, 4096):
        with pytest.raises(TransformFailure, match='fingerprint changed'):
            engine.run(b'<root/>', path, output, stylesheet_fingerprint=rng.randbytes(length).hex()[:length])
    path.write_text(MINIMAL_XSLT.replace('<out/>', '<changed/>'))
    with pytest.raises(TransformFailure, match='fingerprint changed'):
        LxmlEngine().run(b'<root/>', path, output, stylesheet_fingerprint=token)
    assert etree.parse(str(output)).getroot().tag == 'out'


def test_lxml_engine_keeps_thread_local_stylesheets(tmp_path):
    xml = tmp_path / "x.xml"
    xml.write_text("<root/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    engine = LxmlEngine()
    fingerprint = engine.prepare_stylesheet(xsl)
    real_xslt = etree.XSLT

    def transform():
        engine.run(xml, xsl, out, stylesheet_fingerprint=fingerprint)

    with mock.patch(
        "articulous.engines.etree.XSLT", side_effect=real_xslt,
    ) as compile_xslt:
        for _ in range(2):
            thread = threading.Thread(target=transform)
            thread.start()
            thread.join()
    assert compile_xslt.call_count == 2


def test_lxml_engine_dry_run_with_path_label(tmp_path, caplog):
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    with caplog.at_level(logging.DEBUG):
        LxmlEngine().run(tmp_path / "x.xml", xsl, out, dry_run=True)
    assert not out.exists()
    assert any("[DRY RUN] lxml" in r.message for r in caplog.records)


def test_lxml_engine_dry_run_with_bytes_label(tmp_path, caplog):
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    with caplog.at_level(logging.DEBUG):
        LxmlEngine().run(b"<root/>", xsl, out, dry_run=True)
    assert any("<bytes>" in r.message for r in caplog.records)


def test_lxml_engine_creates_parent_dir(tmp_path):
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "deep" / "nested" / "out.html"
    LxmlEngine().run(b"<root/>", xsl, out)
    assert out.exists()


def test_lxml_engine_propagates_xslt_parse_error(tmp_path, caplog):
    xsl = tmp_path / "bad.xsl"
    xsl.write_text("<not-a-stylesheet/>")
    out = tmp_path / "out.html"
    engine = LxmlEngine()
    with caplog.at_level(logging.ERROR):
        with pytest.raises(TransformFailure):
            engine.run(b"<root/>", xsl, out)
    assert any("lxml transform failed" in r.message for r in caplog.records)


def test_lxml_engine_blocks_xslt_document_reads(tmp_path, caplog):
    xsl = tmp_path / "doc.xsl"
    secret = tmp_path / "secret.xml"
    secret.write_text("<secret>nope</secret>")
    xsl.write_text(
        '<xsl:stylesheet version="1.0" '
        'xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:template match="/">'
        f'<xsl:value-of select="document({str(secret)!r})/secret"/>'
        "</xsl:template></xsl:stylesheet>"
    )
    engine = LxmlEngine()
    out = tmp_path / "out.txt"
    with caplog.at_level(logging.ERROR):
        with pytest.raises(TransformFailure):
            engine.run(b"<root/>", xsl, out)
    assert any("lxml transform failed" in r.message for r in caplog.records)


# --- SaxonCEngine ---

def test_saxon_engine_records_binary_path():
    e = SaxonCEngine(Path("/usr/local/saxon/bin/Transform"))
    assert e.saxonc_bin == Path("/usr/local/saxon/bin/Transform")


def test_saxon_engine_rejects_leading_dash_path(tmp_path):
    e = SaxonCEngine(tmp_path / "Transform")
    # bypass _do_transform's bytes-handling; call _run_saxon directly with
    # a fake Path whose resolved string begins with '-'.
    class FakePath:
        def __init__(self, s): self.s = s
        def resolve(self): return self
        def absolute(self): return self
        def __str__(self): return self.s

    xml_path = cast(Path, FakePath("-evil.xml"))
    xsl_path = cast(Path, FakePath("/abs/x.xsl"))
    output_path = cast(Path, FakePath("/abs/o.html"))
    with pytest.raises(ValueError, match=r"begins with '-'"):
        e._run_saxon(xml_path, xsl_path, output_path)


def test_saxon_engine_invokes_subprocess(tmp_path):
    e = SaxonCEngine(tmp_path / "Transform")
    xml = tmp_path / "x.xml"
    xml.write_text("<r/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    with mock.patch("articulous.engines.run_transform_command", return_value=subprocess.CompletedProcess([], 0, "", "")) as run_mock:
        e._do_transform(xml, xsl, out)
    assert run_mock.called
    cmd = run_mock.call_args[0][0]
    assert cmd[0] == str(tmp_path / "Transform")
    assert "-ext:off" in cmd
    assert "-xi:off" in cmd
    assert any(arg.startswith("-config:") for arg in cmd)
    assert any(arg.startswith("-s:") for arg in cmd)
    assert any(arg.startswith("-xsl:") for arg in cmd)
    assert any(arg.startswith("-o:") for arg in cmd)


def test_saxon_engine_materialises_bytes_to_tempfile(tmp_path):
    e = SaxonCEngine(tmp_path / "Transform")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    captured = {}

    def fake_run(cmd, pass_fds):
        # -s:VAL — extract VAL and confirm it exists during the call
        s_arg = [a for a in cmd if a.startswith("-s:")][0]
        captured["tmp"] = Path(s_arg[3:])
        captured["existed_during_run"] = captured["tmp"].exists()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with mock.patch("articulous.engines.run_transform_command", side_effect=fake_run):
        e._do_transform(b"<root/>", xsl, out)

    assert captured["existed_during_run"] is True
    # Cleaned up after the subprocess returned
    assert not captured["tmp"].exists()


def test_saxon_uses_captured_stylesheet_and_original_base(tmp_path, monkeypatch):
    xsl = tmp_path / "main.xsl"
    xsl.write_text(MINIMAL_XSLT)
    engine = SaxonCEngine(tmp_path / "Transform")
    fingerprint = engine.prepare_stylesheet(xsl)
    xsl.write_text(MINIMAL_XSLT.replace("<out/>", "<changed/>"))
    captured = []

    def inspect_transform(cmd, pass_fds):
        path = Path(next(arg[5:] for arg in cmd if arg.startswith("-xsl:")))
        captured.append(path)
        root = etree.parse(str(path)).getroot()
        assert root.base == xsl.as_uri()
        assert root.find(".//out") is not None
        assert root.find(".//changed") is None
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("articulous.engines.run_transform_command", inspect_transform)
    engine.run(b"<root/>", xsl, tmp_path / "page.xml", stylesheet_fingerprint=fingerprint)
    assert len(captured) == 1
    assert not captured[0].exists()


def test_saxon_rejects_dependencies_before_subprocess(tmp_path):
    main = tmp_path / "main.xsl"
    main.write_text(_including_stylesheet("included.xsl"))
    (tmp_path / "included.xsl").write_text(MINIMAL_XSLT)
    with mock.patch("articulous.engines.run_transform_command") as run:
        with pytest.raises(ValueError, match="SaxonC stylesheets must be standalone"):
            SaxonCEngine(tmp_path / "Transform").run(b"<root/>", main, tmp_path / "page.xml")
    run.assert_not_called()


@pytest.mark.parametrize("operation", ["write", "close"])
def test_saxon_materialization_failure_cleans_input(tmp_path, monkeypatch, operation):
    allocated = []
    xsl = tmp_path / "stylesheet.xsl"
    xsl.write_text(MINIMAL_XSLT)
    real_named_file = TempWorkspace.named_file

    @contextmanager
    def failing_file(workspace, *args, **kwargs):
        with real_named_file(workspace, *args, **kwargs) as file:
            allocated.append(Path(file.name))
            original_write = file.write
            def fail(data):
                original_write(data)
                raise OSError("materialization failed")
            if operation == "write":
                monkeypatch.setattr(file, "write", fail)
            yield file
        raise OSError("materialization failed")

    monkeypatch.setattr(TempWorkspace, "named_file", failing_file)
    with pytest.raises(TransformFailure, match="materialization failed"):
        SaxonCEngine(tmp_path / "unused").run(b"<root/>", xsl, tmp_path / "out")
    assert len(allocated) == 1
    assert not allocated[0].exists()


def test_saxon_engine_propagates_subprocess_failure(tmp_path, caplog):
    e = SaxonCEngine(tmp_path / "Transform")
    xml = tmp_path / "x.xml"
    xml.write_text("<r/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    out = tmp_path / "out.html"
    with mock.patch(
        "articulous.engines.run_transform_command",
        side_effect=subprocess.CalledProcessError(1, "cmd"),
    ):
        with caplog.at_level(logging.ERROR):
            with pytest.raises(subprocess.CalledProcessError):
                e._do_transform(xml, xsl, out)
    assert any("SaxonC transform failed" in r.message for r in caplog.records)


def test_saxon_partial_failure_preserves_published_output(tmp_path):
    xml = tmp_path / "x.xml"
    xml.write_text("<root/>")
    xsl = tmp_path / "x.xsl"
    xsl.write_text(MINIMAL_XSLT)
    output = tmp_path / "page.html"
    output.write_text("published")

    def fail_transform(cmd, pass_fds):
        staged = Path(next(arg[3:] for arg in cmd if arg.startswith("-o:")))
        staged.write_text("partial")
        raise subprocess.CalledProcessError(1, cmd)

    with mock.patch("articulous.engines.run_transform_command", side_effect=fail_transform):
        with pytest.raises(TransformFailure):
            SaxonCEngine(tmp_path / "Transform").run(xml, xsl, output)
    assert output.read_text() == "published"
    assert len(list(tmp_path.iterdir())) == 3


# --- factories ---

def test_make_engine_lxml():
    e = make_engine("lxml", None)
    assert isinstance(e, LxmlEngine)


def test_make_engine_native():
    assert isinstance(make_engine("native", None), NativeEngine)


def test_make_engine_saxon_without_binary_falls_back_to_lxml():
    e = make_engine("saxonc", None)
    assert isinstance(e, LxmlEngine)


def test_make_engine_saxon_with_binary():
    e = make_engine("saxonc", Path("/some/path"))
    assert isinstance(e, SaxonCEngine)


def test_make_engine_rejects_unknown_name():
    with pytest.raises(ValueError, match="Unknown engine"):
        make_engine("frobnicate", None)


def test_make_engine_rejects_none_name():
    invalid_name = cast(str, None)
    with pytest.raises(ValueError, match="Unknown engine"):
        make_engine(invalid_name, None)


def test_configure_saxonc_no_home_returns_none(monkeypatch):
    monkeypatch.setattr("articulous.engines.shutil.which", lambda name: None)
    assert configure_saxonc({"saxonc": {"home": None}}) is None


def test_configure_saxonc_discovers_path_binary(tmp_path, monkeypatch):
    transform = tmp_path / "Transform"
    transform.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        "articulous.engines.shutil.which", lambda name: str(transform)
    )
    assert configure_saxonc({"saxonc": {"home": None}}) == transform


def test_configure_saxonc_missing_binary_warns(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        result = configure_saxonc({"saxonc": {"home": str(tmp_path)}})
    assert result is None
    assert any("Transform binary not executable" in r.message for r in caplog.records)


def test_configure_saxonc_non_executable_warns(tmp_path, caplog):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    transform = bin_dir / "Transform"
    transform.write_text("#!/bin/sh\n")
    transform.chmod(0o644)
    with caplog.at_level(logging.WARNING):
        result = configure_saxonc({"saxonc": {"home": str(tmp_path)}})
    assert result is None
    assert any("not executable" in r.message for r in caplog.records)


def test_configure_saxonc_finds_binary(tmp_path, caplog):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    transform = bin_dir / "Transform"
    transform.write_text("#!/bin/sh\n")
    transform.chmod(0o755)
    with caplog.at_level(logging.INFO):
        result = configure_saxonc({"saxonc": {"home": str(tmp_path)}})
    assert result == transform
    assert any("SaxonC detected" in r.message for r in caplog.records)


# --- validate_engines ---

def test_validate_engines_accepts_valid():
    validate_engines({"articles": "lxml", "rss": "saxonc", "search": "native"})


def test_validate_engines_rejects_unknown():
    with pytest.raises(ValueError, match="frobnicate"):
        validate_engines({"rss": "frobnicate"})


def test_validate_engines_rejects_native_article_renderer():
    with pytest.raises(ValueError, match="only supported"):
        validate_engines({"articles": "native"})


# --- check_dependencies ---

def _site(tmp_path):
    (tmp_path / "content").mkdir()
    pages = tmp_path / "xsl" / "pages"
    pages.mkdir(parents=True)
    for f in REQUIRED_XSL_FILES:
        (pages / f).write_text(MINIMAL_XSLT)
    return {
        "paths": {
            "content_dir": "content",
            "xsl_dir": "xsl",
        },
    }


def test_check_dependencies_passes(tmp_path):
    check_dependencies(_site(tmp_path), tmp_path)


def test_check_dependencies_skips_native_xsl_files(tmp_path):
    cfg = _site(tmp_path)
    cfg["engines"] = {
        section: "lxml" for section in SECTION_XSL
    }
    cfg["engines"].update({"sitemap": "native", "search": "native"})
    for section in ("sitemap", "search"):
        (tmp_path / "xsl" / "pages" / SECTION_XSL[section]).unlink()
    check_dependencies(cfg, tmp_path)


def test_check_dependencies_missing_content_dir(tmp_path):
    cfg = _site(tmp_path)
    (tmp_path / "content").rmdir()
    with pytest.raises(FileNotFoundError, match="content_dir"):
        check_dependencies(cfg, tmp_path)


def test_check_dependencies_rejects_content_file(tmp_path):
    cfg = _site(tmp_path)
    (tmp_path / "content").rmdir()
    (tmp_path / "content").write_text("not a directory")
    with pytest.raises(FileNotFoundError, match="content_dir"):
        check_dependencies(cfg, tmp_path)


def test_check_dependencies_missing_pages_dir(tmp_path):
    cfg = _site(tmp_path)
    shutil.rmtree(tmp_path / "xsl" / "pages")
    with pytest.raises(FileNotFoundError, match="XSL pages directory"):
        check_dependencies(cfg, tmp_path)


def test_check_dependencies_rejects_pages_file(tmp_path):
    cfg = _site(tmp_path)
    shutil.rmtree(tmp_path / "xsl" / "pages")
    (tmp_path / "xsl" / "pages").write_text("not a directory")
    with pytest.raises(FileNotFoundError, match="XSL pages directory"):
        check_dependencies(cfg, tmp_path)


def test_check_dependencies_missing_xsl_file(tmp_path):
    cfg = _site(tmp_path)
    (tmp_path / "xsl" / "pages" / "article.xsl").unlink()
    with pytest.raises(FileNotFoundError, match="article.xsl"):
        check_dependencies(cfg, tmp_path)


def test_check_dependencies_rejects_xsl_directory(tmp_path):
    cfg = _site(tmp_path)
    article_xsl = tmp_path / "xsl" / "pages" / "article.xsl"
    article_xsl.unlink()
    article_xsl.mkdir()
    with pytest.raises(FileNotFoundError, match="article.xsl"):
        check_dependencies(cfg, tmp_path)


# --- TransformEngine abstract ---

def test_transform_engine_cannot_be_instantiated_directly():
    with pytest.raises(TypeError):
        TransformEngine()  # type: ignore[abstract]


def test_review30_044_same_uri_cycle_is_rejected(tmp_path):
    main = tmp_path / 'main.xsl'
    main.write_text(_including_stylesheet('main.xsl'))
    with pytest.raises(ValueError, match='Circular stylesheet dependency'):
        LxmlEngine().prepare_stylesheet(main)


@pytest.mark.parametrize('instruction', ['include', 'import'])
@pytest.mark.parametrize('href', ['main.xsl', 'missing.xsl', 'other.xsl', None])
def test_review30_044_saxon_admission_rejects_dependencies(tmp_path, instruction, href):
    main = tmp_path / 'main.xsl'
    directive = f' href="{href}"' if href is not None else ''
    main.write_text(_including_stylesheet('dependency.xsl').replace(' href="dependency.xsl"', directive)
                    .replace('xsl:include', f'xsl:{instruction}'))
    (tmp_path / 'other.xsl').write_text(MINIMAL_XSLT)
    if href is None:
        assert LxmlEngine().prepare_stylesheet(main)
    engine = SaxonCEngine(tmp_path / 'Transform')
    with pytest.raises(ValueError, match='stylesheets must be standalone'):
        engine.prepare_stylesheet(main)
    with pytest.raises(ValueError, match='stylesheets must be standalone'):
        engine.run(b'<root/>', main, tmp_path / 'page.xml', dry_run=True)
    main.write_text(MINIMAL_XSLT)
    assert engine.prepare_stylesheet(main)


def test_review30_045_saxon_diagnostics_omit_command_parameter_values(caplog, capsys, monkeypatch):
    from articulous.engines import _invoke_saxon
    opaque = 'private article description café'
    run = mock.Mock(side_effect=subprocess.CalledProcessError(
        7, ['Transform', f'description={opaque}'], stderr='Saxon diagnostic'))
    monkeypatch.setattr('articulous.engines.run_transform_command', run)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(subprocess.CalledProcessError) as failed:
            _invoke_saxon(['Transform'], {'description': opaque}, 15)
    run.assert_called_once_with(['Transform', f'description={opaque}'], pass_fds=(15,))
    assert opaque not in caplog.text and opaque not in str(failed.value)
    assert 'description' in caplog.text and str(len(opaque)) in caplog.text
    assert 'Saxon diagnostic' in capsys.readouterr().err and failed.value.returncode == 7


@pytest.mark.parametrize('name,expanded', [
    ('article:title', '{urn:example}title'),
    ('xml:lang', '{http://www.w3.org/XML/1998/namespace}lang'),
    ('missing:title', None),
])
def test_review30_045_parameter_names_use_declared_namespaces(name, expanded):
    from articulous.backends.saxon_input import _saxon_parameter_name
    root = etree.XML(b'<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" xmlns:article="urn:example"/>')
    if expanded is None:
        with pytest.raises(ValueError, match='Undeclared transform parameter'):
            _saxon_parameter_name(root, name)
    else:
        assert _saxon_parameter_name(root, name) == expanded


@pytest.mark.parametrize('replace_during_run', [False, True])
def test_review30_046_saxon_binary_revision_is_bound_once_and_rechecked(tmp_path, monkeypatch, replace_during_run):
    binary = tmp_path / 'Transform'
    binary.write_bytes(b'old')
    engine = SaxonCEngine(binary)
    observed = mock.Mock(wraps=engine._current_binary)
    monkeypatch.setattr(engine, '_current_binary', observed)
    fingerprint = engine.cache_identity
    assert engine.cache_identity == fingerprint
    observed.assert_called_once()
    xsl = tmp_path / 'main.xsl'
    xsl.write_text(MINIMAL_XSLT)
    output = tmp_path / 'out.html'
    output.write_bytes(b'keep')

    def replace_binary(*args, **kwargs):
        replacement = tmp_path / 'new'
        replacement.write_bytes(b'new')
        replacement.replace(binary)
        return subprocess.CompletedProcess(args, 0, '', '')

    run = mock.Mock(side_effect=replace_binary)
    monkeypatch.setattr('articulous.engines.run_transform_command', run)
    if not replace_during_run:
        replace_binary()
    with pytest.raises(ValueError, match='executable changed since planning'):
        engine.run(b'<root/>', xsl, output)
    assert run.call_count == int(replace_during_run)
    assert output.read_bytes() == b'keep'


def special_source(path, kind):
    if kind == 'fifo':
        os.mkfifo(path)
    elif kind == 'directory':
        path.mkdir()
    elif kind == 'loop':
        path.symlink_to(path)
    elif kind != 'missing':
        path.symlink_to(kind)


@pytest.mark.parametrize('kind', ['fifo', 'directory', 'loop', 'missing', '/dev/null', '/dev/tty'])
def test_review31_113_lxml_rejects_special_sources_without_blocking(tmp_path, kind):
    source, stylesheet, output = (tmp_path / name for name in ('source.xml', 'style.xsl', 'out.xml'))
    special_source(source, kind)
    stylesheet.write_text(MINIMAL_XSLT)
    output.write_bytes(b'previous')
    result = subprocess.run(
        [sys.executable, '-c', 'from pathlib import Path; import sys; from articulous.engines import LxmlEngine; '
         'LxmlEngine().run(*map(Path, sys.argv[1:]))', str(source), str(stylesheet), str(output)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=10,
    )
    assert result.returncode != 0
    assert b'TransformFailure' in result.stderr
    assert output.read_bytes() == b'previous'


@pytest.mark.parametrize('seed', [31, 113])
def test_review31_113_lxml_source_path_fuzz_preserves_base(tmp_path, monkeypatch, seed):
    from articulous import engines
    randomizer = random.Random(seed)
    stylesheet = tmp_path / 'style.xsl'
    stylesheet.write_text(MINIMAL_XSLT)
    engine = LxmlEngine()
    fingerprint = engine.prepare_stylesheet(stylesheet)
    bases = []
    monkeypatch.setattr(engines, 'reject_entity_references', lambda root: bases.append(root.base))
    monkeypatch.chdir(tmp_path)
    for index in range(24):
        name = f'{index}-' + ''.join(randomizer.choices('ab é日#%?&\'"', k=randomizer.randrange(1, 12)))
        target = tmp_path / f'target-{index}.xml'
        target.write_text(f'<!DOCTYPE root><root n="{index}"/>')
        source = tmp_path / name
        if randomizer.random() < .5:
            source.symlink_to(target.name)
        else:
            target.rename(source)
        supplied = randomizer.choice([source, Path(name)])
        engine.run(supplied, stylesheet, tmp_path / 'out.xml', stylesheet_fingerprint=fingerprint)
        assert bases.pop() == etree.parse(str(supplied)).getroot().base


def _stylesheet_chain(directory, length):
    for index in range(length - 1):
        (directory / f"s{index}.xsl").write_text(_including_stylesheet(f"s{index + 1}.xsl"))
    (directory / f"s{length - 1}.xsl").write_text(MINIMAL_XSLT)
    return directory / "s0.xsl"


def test_review31_150_deep_include_chain_reports_transform_failure(tmp_path):
    main = _stylesheet_chain(tmp_path, sys.getrecursionlimit() + 40)
    engine = LxmlEngine()
    fingerprint = engine.prepare_stylesheet(main)
    with pytest.raises(TransformFailure, match="nesting depth"):
        engine.run(b"<root/>", main, tmp_path / "page.xml", stylesheet_fingerprint=fingerprint)


def test_review31_150_deep_cycle_keeps_its_diagnostic(tmp_path):
    length = sys.getrecursionlimit() + 40
    main = _stylesheet_chain(tmp_path, length)
    (tmp_path / f"s{length - 1}.xsl").write_text(_including_stylesheet("s0.xsl"))
    with pytest.raises(TransformFailure, match="Circular stylesheet dependency"):
        LxmlEngine().prepare_stylesheet(main)


def test_review31_150_capture_keeps_depth_first_order(tmp_path):
    include = '<xsl:include href="{}.xsl"/><xsl:template'
    for name, targets in {"main": "ab", "a": "cd", "b": "d", "c": "", "d": ""}.items():
        text = MINIMAL_XSLT
        for target in targets:
            text = text.replace("<xsl:template", include.format(target), 1)
        (tmp_path / f"{name}.xsl").write_text(text)
    snapshot = snapshot_stylesheet(tmp_path / "main.xsl")
    assert [uri.rpartition("/")[2] for uri, _ in snapshot.documents] == [
        "main.xsl", "a.xsl", "c.xsl", "d.xsl", "b.xsl",
    ]


def test_explicit_base_applies_to_both_source_forms_and_engines(tmp_path):
    from io import BytesIO
    from articulous.engines import _lxml_input
    from articulous.backends.saxon_input import _write_saxon_input

    path = tmp_path / 'article.xml'
    path.write_bytes(b'<root xml:base="media/"/>')
    rng = random.Random(31161)
    for count in (0, 1, *rng.sample(range(2, 128), 12)):
        base = 'https://example.test/' + 'a/' * count
        for source in (path, path.read_bytes()):
            content, uri = _lxml_input(source, base)
            assert etree.fromstring(content, base_url=uri).base == base + 'media/'
            result = BytesIO()
            _write_saxon_input(result, source, base)
            assert etree.fromstring(result.getvalue()).base == base + 'media/'


def test_saxon_file_aliases_keep_logical_base(tmp_path):
    from io import BytesIO
    from articulous.backends.saxon_input import _write_saxon_input

    rng = random.Random(31162)
    target = tmp_path / 'real.xml'
    target.write_bytes(b'<root/>')
    for index in range(20):
        alias = tmp_path / (str(index) + ''.join(rng.choices('é ¥#%a', k=index)))
        alias.symlink_to(target)
        data = BytesIO()
        _write_saxon_input(data, alias, None)
        assert etree.fromstring(data.getvalue()).base == alias.as_uri()


@pytest.mark.parametrize('kind', ['fifo', 'directory', 'loop', 'missing', '/dev/null', '/dev/tty'])
def test_saxon_rejects_special_source_aliases(tmp_path, kind):
    from io import BytesIO
    from articulous.backends.saxon_input import _write_saxon_input

    target = tmp_path / 'target'
    special_source(target, kind)
    alias = tmp_path / 'alias.xml'
    alias.symlink_to(target)
    with pytest.raises((OSError, RuntimeError, ValueError)):
        _write_saxon_input(BytesIO(), alias, None)
