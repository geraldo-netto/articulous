"""Resource reuse within a stylesheet capture and transform."""
from pathlib import Path

from articulous.stylesheet_graph import snapshot_stylesheet


def test_repeated_dependencies_resolve_once_per_capture(tmp_path, monkeypatch):
    sheet = '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">{}</xsl:stylesheet>'
    shared = tmp_path / 'shared.xsl'
    shared.write_text(sheet.format(''))
    parents = []
    for i in range(32):
        path = tmp_path / f'{i}.xsl'
        path.write_text(sheet.format('<xsl:include href="shared.xsl"/>'))
        parents.append(f'<xsl:include href="{path.name}"/>')
    root = tmp_path / 'root.xsl'
    root.write_text(sheet.format(''.join(parents)))
    resolve = Path.resolve
    visits = []

    def observed(path, *args, **kwargs):
        visits.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', observed)
    first = snapshot_stylesheet(root)
    assert visits.count(shared) == 1 and len(first.documents) == 34
    shared.write_text(sheet.format('<!-- change -->'))
    assert snapshot_stylesheet(root).fingerprint != first.fingerprint
    assert visits.count(shared) == 2


def test_deferred_builtin_owns_single_admission(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from articulous import engines
    style = tmp_path / 'style.xsl'
    style.write_text('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
                     '<xsl:param name="p"/><xsl:template match="/"><xsl:value-of select="$p"/></xsl:template>'
                     '</xsl:stylesheet>')
    capture = engines.StylesheetCapture()
    engine = capture.wrap(engines.LxmlEngine())
    engine.prepare_stylesheet(style)
    capture.freeze()
    output = tmp_path / 'nested/file'
    params = Mock(wraps=engines.require_parameters)
    paths = Mock(wraps=engines.validate_output_path)
    monkeypatch.setattr(engines, 'require_parameters', params)
    monkeypatch.setattr(engines, 'validate_output_path', paths)
    engine.run(b'<root/>', style, output, parameters={'p': 'value'})
    assert 'value' in output.read_text()
    params.assert_called_once()
    paths.assert_not_called()


def test_deferred_custom_engine_keeps_parent_and_parameter_checks(tmp_path):
    import pytest
    from unittest.mock import Mock
    from articulous import engines
    custom = Mock(spec=engines.TransformEngine)
    custom.prepare_stylesheet.return_value = 'prepared'
    capture = engines.StylesheetCapture()
    engine = capture.wrap(custom)
    style = tmp_path / 'style.xsl'
    engine.prepare_stylesheet(style)
    capture.freeze()
    output = tmp_path / 'nested/file'
    with pytest.raises(engines.TransformFailure):
        engine.run(b'<root/>', style, output, parameters={'!': 'value'})
    assert not output.parent.exists()
    engine.run(b'<root/>', style, output, parameters={'p': 'value'})
    assert output.parent.is_dir()
    custom.run.assert_called_once()
