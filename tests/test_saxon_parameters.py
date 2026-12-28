"""REVIEW31-114/115: Saxon parameter capacity and expanded-name matching."""
import random
import sys

import pytest
from lxml import etree  # type: ignore[attr-defined]

from articulous.engines import SaxonCEngine
from articulous.backends.saxon_input import _saxon_parameters
from articulous.transform_contracts import TransformFailure

XSL = 'http://www.w3.org/1999/XSL/Transform'
STYLESHEET = f'<xsl:stylesheet version="3.0" xmlns:xsl="{XSL}">{{}}</xsl:stylesheet>'
BUDGET = 32 * 1024


def argument_bytes(parameters):
    return sum(len(f'{name}={value}'.encode()) + 9 for name, value in parameters.items())


def literal_values(root):
    return {node.get('name'): node.get('select')[1:-1].replace("''", "'")
            for node in root.iterchildren(f'{{{XSL}}}param') if node.get('select') is not None}


def recording_transform(tmp_path):
    binary = tmp_path / 'Transform'
    binary.write_text(f'''#!{sys.executable}
import sys
from pathlib import Path
options = dict(argument[1:].split(':', 1) for argument in sys.argv[1:] if argument.startswith('-'))
Path({str(tmp_path / 'arguments')!r}).write_text(str(sum(not a.startswith('-') for a in sys.argv[1:])))
Path(options['o']).write_bytes(Path(options['xsl']).read_bytes())
''')
    binary.chmod(0o700)
    return binary


def test_review31_114_many_long_parameters_reach_the_native_command(tmp_path):
    stylesheet = tmp_path / 'style.xsl'
    stylesheet.write_text(STYLESHEET.format(''))
    output = tmp_path / 'out.xml'
    parameters = {f'name-{index}': f"é'{index}" + 'x' * 31_490 for index in range(90)}
    SaxonCEngine(recording_transform(tmp_path)).run(b'<root/>', stylesheet, output, parameters=parameters)
    embedded = literal_values(etree.fromstring(output.read_bytes()))
    assert embedded.items() <= parameters.items()
    assert len(embedded) == 89 and (tmp_path / 'arguments').read_text() == '1'


@pytest.mark.parametrize('excess', [-1, 0, 1])
def test_review31_114_argument_budget_boundary(excess):
    root = etree.fromstring(STYLESHEET.format(''))
    parameters = {'a': 'x' * 100, 'b': 'y' * (BUDGET - 100 - 3 * 11 + excess), 'c': ''}
    expected = {'a', 'c'} if excess > 0 else {'a', 'b', 'c'}
    assert _saxon_parameters(root, parameters).keys() == expected
    assert literal_values(root).keys() == parameters.keys() - expected


def test_review31_114_large_values_do_not_displace_typed_short_values():
    root = etree.fromstring(STYLESHEET.format(
        '<xsl:param name="count" as="xs:integer" xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'))
    parameters = {'large': 'x' * (BUDGET - 20), 'count': '12'}
    assert _saxon_parameters(root, parameters) == {'count': '12'}
    assert literal_values(root) == {'large': parameters['large']}


@pytest.mark.parametrize('seed', [31, 114])
def test_review31_114_parameter_fuzz_preserves_values_within_budget(seed):
    randomizer = random.Random(seed)
    for _ in range(40):
        root = etree.fromstring(STYLESHEET.format('<xsl:param name="p1">default</xsl:param>'))
        parameters = {f'p{index}': randomizer.choice(["é'", '日=', '&<>', 'plain ']) * randomizer.choice([0, 1, 90, 4000, 20000])
                      for index in range(randomizer.randrange(12))}
        arguments = _saxon_parameters(root, parameters)
        assert argument_bytes(arguments) <= BUDGET
        assert {**literal_values(root), **arguments} == parameters



QUALIFIED = f'<xsl:stylesheet version="3.0" xmlns:xsl="{XSL}" xmlns:a="urn:test" xmlns:b="urn:test" xmlns:c="urn:other">{{}}</xsl:stylesheet>'


@pytest.mark.parametrize('size', [5, 32_800])
@pytest.mark.parametrize('declaration', [
    '<xsl:param name="a:test" required="yes"/>', '<xsl:param name=" b:test "><old/><old/></xsl:param>',
    '<xsl:param name="Q{urn:test}test"/>', '<xsl:param xmlns:z="urn:test" name="z:test">old</xsl:param>',
    '<xsl:param name="a:test" use-when="false()"/><xsl:param name="b:test"/>',
])
def test_review31_115_values_bind_to_the_equivalent_declaration(tmp_path, size, declaration):
    stylesheet = tmp_path / 'style.xsl'
    others = '<xsl:param name="c:test"/><xsl:param name="test"/><xsl:param name="gone:test"/><xsl:param/>'
    stylesheet.write_text(QUALIFIED.format(declaration + others))
    output = tmp_path / 'out.xml'
    value = "é'" + 'x' * size
    SaxonCEngine(recording_transform(tmp_path)).run(b'<root/>', stylesheet, output, parameters={'b:test': value})
    declared = etree.fromstring(output.read_bytes()).findall(f'{{{XSL}}}param')
    selected = [node for node in declared if node.get('select') is not None]
    assert len(declared) == declaration.count('<xsl:param') + 4
    assert (tmp_path / 'arguments').read_text() == str(int(size == 5))
    assert len(selected) == (0 if size == 5 else declaration.count('<xsl:param'))
    assert all(node.get('select') == "'" + value.replace("'", "''") + "'" for node in selected)
    assert all(len(node) == 0 and not node.text and node.get('required') is None for node in selected)


@pytest.mark.parametrize('size', [5, 32_800])
def test_review31_115_equivalent_supplied_names_reject_before_execution(tmp_path, size):
    stylesheet = tmp_path / 'style.xsl'
    stylesheet.write_text(QUALIFIED.format('<xsl:param name="a:test"/>'))
    output = tmp_path / 'out.xml'
    output.write_bytes(b'previous')
    engine = SaxonCEngine(recording_transform(tmp_path))
    with pytest.raises(TransformFailure, match="'a:test' and 'b:test' name the same parameter"):
        engine.run(b'<root/>', stylesheet, output, parameters={'a:test': 'x' * size, 'b:test': 'y'})
    assert output.read_bytes() == b'previous'
    assert not (tmp_path / 'arguments').exists()


@pytest.mark.parametrize('seed', [31, 115])
def test_review31_115_supplied_name_fuzz(seed):
    randomizer = random.Random(seed)
    expansion = {'a': '{urn:test}', 'b': '{urn:test}', 'c': '{urn:other}', 'xml': '{http://www.w3.org/XML/1998/namespace}'}
    for _ in range(100):
        root = etree.fromstring(QUALIFIED.format(''))
        pairs = {(randomizer.choice([*expansion, 'gone']), randomizer.choice('xy')) for _ in range(randomizer.randrange(1, 4))}
        expanded = {expansion.get(prefix, '') + local for prefix, local in pairs}
        parameters = {f'{prefix}:{local}': 'value' for prefix, local in pairs}
        if any(prefix == 'gone' for prefix, _ in pairs) or len(expanded) < len(pairs):
            with pytest.raises(ValueError, match='Undeclared transform parameter|name the same parameter'):
                _saxon_parameters(root, parameters)
        else:
            assert _saxon_parameters(root, parameters).keys() == expanded


def test_embedding_indexes_declarations_once_and_only_when_needed(monkeypatch):
    from unittest.mock import Mock
    from articulous.backends import saxon_input
    root = etree.fromstring(STYLESHEET.format('<xsl:param name="name0"/>' * 2))
    index = Mock(wraps=saxon_input._parameter_declarations)
    monkeypatch.setattr(saxon_input, '_parameter_declarations', index)
    assert _saxon_parameters(root, {'name0': 'short'}) == {'name0': 'short'}
    index.assert_not_called()
    monkeypatch.setattr(saxon_input, '_SAXON_ARGUMENT_BYTES', 0)
    parameters = {f'name{i}': str(i) for i in range(500)}
    assert _saxon_parameters(root, parameters) == {}
    index.assert_called_once_with(root)
    assert literal_values(root) == parameters
    assert [node.get('select') for node in root if node.get('name') == 'name0'] == ["'0'", "'0'"]
