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
