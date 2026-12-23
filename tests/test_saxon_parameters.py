"""REVIEW31-114: Saxon parameter transport within native argument capacity."""
import random
import sys

import pytest
from lxml import etree  # type: ignore[attr-defined]

from articulous.engines import SaxonCEngine, _saxon_parameters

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

