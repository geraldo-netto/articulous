"""CC-003: independent inventories, calibrated providers and stale-report rejection."""
import json
import os
from pathlib import Path
import ast
from copy import deepcopy
from types import SimpleNamespace
import random
import subprocess

import pytest

from articulous import complexity_native as native
from articulous import complexity_python as worker
from articulous import complexity_gate as gate
from articulous import complexity_contracts as contracts
from articulous.complexity_xpath import compile_xpath


def fake_inventories(paths, *, parser):
    for path in paths:
        yield path, (worker.digest(path.read_bytes()), {})


def test_cc003_javascript_results_are_matched_by_file_identity(tmp_path, monkeypatch):
    files = ['second.js', 'first.js']
    for name in files:
        (tmp_path / name).write_text('')

    def metadata(_):
        return {'analyzer': 'ESLint', 'version': '10.8.1'}

    def output(*_, **kwargs):
        return json.dumps([{'filePath': str(tmp_path / name)} for name in sorted(files)])

    def file_result(root, name, result, *_):
        assert root / name == Path(result['filePath'])
        return {'path': name}

    monkeypatch.setattr(native, 'installed_javascript', metadata)
    monkeypatch.setattr(native, 'command', output)
    monkeypatch.setattr(native, 'javascript_inventories', fake_inventories)
    monkeypatch.setattr(native, 'javascript_file', file_result)
    result = native.javascript_measurements(tmp_path, files, tmp_path / 'eslint')
    assert [row['path'] for row in result['files']] == files


@pytest.fixture
def record():
    source = 'def f(value):\n return value\n'
    row = gate.python_identities(source)['f']
    return dict(row, complexity=1)


@pytest.mark.parametrize('field,value', [
    ('name', ''), ('name', None), ('line', 0), ('line', True), ('column', -1),
    ('column', False), ('end_line', 0), ('end_column', -1), ('line', 3),
    ('body_sha256', 'A' * 64), ('projection_sha256', None),
    ('complexity', 0), ('complexity', True), ('complexity', '2'),
])
def test_cc003_invalid_function_records(record, field, value):
    record[field] = value
    with pytest.raises(ValueError):
        contracts.decode_function(record)


@pytest.mark.parametrize('value', [None, [], {}, {'unknown': 1}])
def test_cc003_invalid_record_shapes(value):
    with pytest.raises(ValueError):
        contracts.decode_function(value)


@pytest.mark.parametrize('value', [None, '', '/a', '../a', 'a//b', 'a/./b', 'a/../b', 'a\\b', 'C:a'])
def test_cc003_invalid_paths(value):
    with pytest.raises(ValueError):
        contracts.require_relative(value)


def test_cc003_bounded_property_records(record):
    for complexity in range(1, 12):
        row = contracts.decode_function(dict(record, complexity=complexity))
        assert row.complexity == complexity
    for column in range(32):
        contracts.require_position(1, column)
    contracts.require_relative('tests/a.py')


def test_cc003_encoding_and_nested_scope_projection():
    source = '# coding: latin-1\ndef f():\n return "é"\n'
    assert worker.python_text(source.encode('latin-1')) == source
    assert worker.python_text(source) == source
    tree = ast.parse('async def outer():\n async def inner():\n  pass\n return lambda x=1: x\n')
    rows = list(worker.definitions(tree))
    assert [name for name, _ in rows] == ['outer', 'outer.inner', 'outer.<lambda>@4:8']
    assert 'inner' not in worker.projection(rows[0][1])
    assert 'return x' in worker.projection(rows[-1][1])
    assert list(worker.identity_fields(ast.Constant(1)))
    node = type('GenericNode', (ast.AST,), {'_fields': ('type_params',), 'type_params': []})()
    assert list(worker.identity_fields(node)) == []


def test_cc003_class_and_async_projection_boundaries():
    source = 'def f():\n class C(Base, metaclass=Meta):\n  def method(self): return 1\n async def inner(): pass\n return C\n'
    rows = list(worker.definitions(ast.parse(source)))
    assert [name for name, _ in rows] == ['f', 'f.C.method', 'f.inner']
    projected = worker.projection(rows[0][1])
    assert 'Base' in projected and 'Meta' in projected
    assert 'async def inner' not in projected
    nested = ast.parse('def outer():\n def inner(value=1): pass\n return inner\n').body[0]
    assert 'def inner' not in worker.projection(nested)
    rows[0][1].end_lineno = None
    with pytest.raises(ValueError, match='no source boundary'):
        worker.function_identity('f', rows[0][1], worker._SourceIndex(source))


def test_cc003_callable_header_decisions_are_preserved():
    source = '@(first if flag else second)\ndef f(value=1 if flag else 2):\n return value\n'
    node = ast.parse(source).body[0]
    projected = ast.parse(worker.projection(node))
    assert sum(isinstance(item, ast.IfExp) for item in ast.walk(projected)) == 2


def test_cc003_formatted_string_decisions_are_visible_to_native_analyzer():
    source = 'def f(flag):\n return f"{1 if flag else 2:{3 if flag else 4}}"\n'
    projected = ast.parse(worker.projection(ast.parse(source).body[0]))
    assert not any(isinstance(item, ast.JoinedStr) for item in ast.walk(projected))
    assert sum(isinstance(item, ast.IfExp) for item in ast.walk(projected)) == 2


@pytest.mark.skipif(not hasattr(ast, 'TemplateStr'), reason='Template strings require Python 3.14')
@pytest.mark.parametrize('body', [
    'literal if and or', '{x if x else y}', '{x and y}', '{x!r:{a if b else c}}',
    '{(lambda: x or y)()}', '{x if x else y}' * 8, '{x if x else y}' * 9,
])
def test_template_string_projects_the_same_decisions_as_an_f_string(body):
    template = f'def f():\n return t"{body}"\n'
    formatted = f'def f():\n return f"{body}"\n'
    assert worker.projection(ast.parse(template).body[0]) == worker.projection(ast.parse(formatted).body[0])


def test_cc003_annotations_and_unsupported_syntax():
    source = 'def f(x: (1 if flag else 2)) -> (3 if flag else 4):\n return x\n'
    node = ast.parse(source).body[0]
    assert sum(isinstance(item, ast.IfExp) for item in ast.walk(ast.parse(worker.projection(node)))) == 2
    for statement in ('match x:\n  case 1: pass', 'try: pass\n except* ValueError: pass'):
        node = ast.parse('def f(x):\n ' + statement + '\n').body[0]
        with pytest.raises(ValueError, match='Unsupported Python decision'):
            worker.projection(node)
    node = type('GenericNode', (ast.AST,), {'_fields': (), 'type_params': [ast.Constant(1)]})()
    with pytest.raises(ValueError, match='generic'):
        worker.require_supported(node)


def analyzer_for(source, complexity=1, *, wrong=False):
    end = ast.parse(source).body[0].end_lineno
    row = SimpleNamespace(name='measurement', start_line=1, end_line=end,
                          cyclomatic_complexity=complexity)
    values = [] if wrong else [row]
    return SimpleNamespace(analyze_file=SimpleNamespace(
        analyze_source_code=lambda *_: SimpleNamespace(function_list=values)))


def test_cc003_worker_measurement_and_missing_boundary():
    source = 'def f():\n return 1\n'
    node = ast.parse(source).body[0]
    analyzer = analyzer_for(worker.projection(node))
    assert worker.measure_source(analyzer, source)[0]['complexity'] == 1
    with pytest.raises(ValueError, match='complete isolated'):
        worker.measure_source(analyzer_for(source, wrong=True), source)


def test_cc003_projection_identity_survives_unparse_quote_changes(monkeypatch):
    source = 'def f():\n return "text"\n'
    projections = iter(['def measurement():\n return "text"\n', "def measurement():\n return 'text'\n"])
    monkeypatch.setattr(worker, 'projection', lambda _: next(projections))
    analyzer = analyzer_for(source)
    first = worker.measure_source(analyzer, source)[0]
    second = worker.measure_source(analyzer, source)[0]
    assert first['projection_sha256'] == second['projection_sha256']


def test_cc003_calibration_controls(monkeypatch):
    expected = {source: values for _, source, values in worker.CALIBRATIONS}

    def measured(_, source):
        return [{'complexity': value} for value in expected[source]]

    monkeypatch.setattr(worker, 'measure_source', measured)
    rows = worker.calibrate(None)
    gate.check_python_calibration({'analyzer': 'Lizard', 'version': '1', 'calibration': rows,
                                   'adapter_sha256': native.python_adapter_digest()})
    expected[worker.CALIBRATIONS[0][1]] = [2]
    with pytest.raises(ValueError, match='calibration failed'):
        worker.calibrate(None)
    rows[0]['actual'] = [2]
    with pytest.raises(ValueError, match='Failed Python'):
        gate.check_python_calibration({'analyzer': 'Lizard', 'version': '1', 'calibration': rows,
                                   'adapter_sha256': native.python_adapter_digest()})


@pytest.mark.parametrize('metadata', [
    {'analyzer': 'Other', 'version': '1', 'calibration': [1]},
    {'analyzer': 'Lizard', 'version': '', 'calibration': [1]},
    {'analyzer': 'Lizard', 'version': '1', 'calibration': []},
    {'analyzer': 'Lizard', 'version': '1', 'calibration': [{'expected': [], 'actual': []}]},
])
def test_cc003_invalid_python_provenance(metadata):
    with pytest.raises(ValueError):
        gate.check_python_calibration(metadata)


def test_cc003_worker_entry_points(tmp_path, monkeypatch, capsys):
    (tmp_path / 'a.py').write_text('def f():\n return 1\n')
    monkeypatch.setattr(worker, 'installed_analyzer', lambda: (analyzer_for('def f():\n return 1\n'), '1'))
    monkeypatch.setattr(worker, 'calibrate', lambda _: ['calibrated'])
    assert worker.main([str(tmp_path), 'a.py']) == 0
    assert json.loads(capsys.readouterr().out)['files'][0]['functions'][0]['complexity'] == 1
    monkeypatch.setattr(worker, 'baseline_inventory', lambda *_: {'revision': worker.BASELINE})
    assert worker.main([str(tmp_path), 'a.py', '--baseline']) == 0
    assert json.loads(capsys.readouterr().out)['revision'] == worker.BASELINE


def test_cc003_installed_analyzer_and_baseline(monkeypatch, tmp_path):
    monkeypatch.setattr(worker.importlib, 'import_module', lambda _: 'analyzer')
    monkeypatch.setattr(worker.importlib.metadata, 'version', lambda _: '1.23.0')
    assert worker.installed_analyzer() == ('analyzer', '1.23.0')

    def run(arguments, **kwargs):
        assert kwargs == {'capture_output': True, 'check': True}
        output = b'a.py\0' if 'ls-tree' in arguments else b'def f():\n return 1\n'
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(worker.subprocess, 'run', run)
    baseline = worker.baseline_inventory(tmp_path, ['a.py', 'new.py'])
    assert list(baseline['functions']) == ['a.py']


def test_cc003_native_command_and_python_adapter(monkeypatch, tmp_path):
    (tmp_path / 'a.py').touch()
    result = SimpleNamespace(returncode=0, stdout='output', check_returncode=lambda: pytest.fail('unexpected'))
    monkeypatch.setattr(native, 'run_browser_suite', lambda *_, **__: result)
    assert native.command(['tool']) == 'output'
    result.returncode = 2
    result.check_returncode = lambda: (_ for _ in ()).throw(ValueError('exit'))
    with pytest.raises(ValueError, match='exit'):
        native.command(['tool'])
    monkeypatch.setattr(native, 'command', lambda _: json.dumps({'analyzer': 'Lizard', 'calibration': [1], 'files': [{'path': 'a.py'}]}))
    assert native.python_measurements(tmp_path, ['a.py'], 'python')['adapter_sha256']


@pytest.mark.parametrize('value', [{}, {'analyzer': 'Lizard', 'calibration': []}])
def test_cc003_native_python_missing_results(monkeypatch, value):
    monkeypatch.setattr(native, 'command', lambda _: json.dumps(value))
    with pytest.raises(ValueError):
        native.python_measurements(Path('.'), [], 'python')


def region_node(kind='FunctionDeclaration', start=0, end=30):
    return {'type': kind, 'start': start, 'end': end,
            'loc': {'start': {'line': 1, 'column': start}, 'end': {'line': 1, 'column': end}}}


def diagnostic(label='Function', column=1):
    return {'ruleId': 'complexity', 'message': f'{label} has a complexity of 2. Maximum allowed is 0.',
            'line': 1, 'column': column}


def test_cc003_javascript_boundaries_and_implicit_scopes():
    node = region_node()
    parent = dict(region_node('MethodDefinition'), value=node)
    assert len(list(native.function_regions([parent]))) == 1
    arrow = region_node('ArrowFunctionExpression', 2, 20)
    field = dict(region_node('PropertyDefinition'), value=arrow)
    scopes = list(native.function_regions([field, region_node('StaticBlock')]))
    assert [row['kind'] for row in scopes] == ['Class field initializer', 'function', 'Class static block']
    assert native.diagnostic_kind('Class static block has') == 'Class static block'
    assert native.diagnostic_region(diagnostic(column=1), scopes)['node'] is arrow
    assert native.diagnostic_region(diagnostic('Class field initializer', 3), scopes)['node'] is arrow
    assert native.javascript_records([diagnostic()], node, 'x' * 30)[0]['complexity'] == 2


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'outside', 'ambiguous', 'rule', 'message'])
def test_cc003_javascript_fault_controls(fault):
    node = region_node()
    messages = [diagnostic()]
    tree = node
    if fault == 'missing':
        messages = []
    if fault == 'duplicate':
        messages *= 2
    if fault == 'outside':
        messages[0]['line'] = 2
    if fault == 'ambiguous':
        tree = [node, deepcopy(node)]
    if fault == 'rule':
        messages[0]['ruleId'] = 'other'
    if fault == 'message':
        messages[0]['message'] = 'Unexpected message'
    with pytest.raises(ValueError):
        native.javascript_records(messages, tree, 'x' * 30)


def test_javascript_digests_use_utf16_offsets_once_per_region(monkeypatch):
    from unittest.mock import Mock

    digest = native.digest
    fingerprint = Mock(wraps=digest)
    monkeypatch.setattr(native, 'digest', fingerprint)
    nodes = [region_node(start=2, end=5), region_node(start=5, end=6)]
    records = native.javascript_records([diagnostic(column=3), diagnostic(column=6)], nodes, '🌐a日βz')
    assert [row['body_sha256'] for row in records] == [digest('a日β'.encode()), digest(b'z')]
    assert all(row['body_sha256'] == row['projection_sha256'] for row in records)
    assert fingerprint.call_count == 2


def test_cc003_installed_javascript_metadata(tmp_path):
    eslint = tmp_path / 'eslint'
    (eslint / 'lib/rules').mkdir(parents=True)
    (eslint / 'package.json').write_text('{"version":"10.8.1"}')
    (eslint / 'lib/rules/complexity.js').write_text('rule')
    acorn = tmp_path / 'acorn'
    (acorn / 'dist').mkdir(parents=True)
    (acorn / 'package.json').write_text('{"version":"8"}')
    (acorn / 'dist/acorn.js').write_text('parser')
    assert native.installed_javascript(eslint)['parser_version'] == '8'


@pytest.mark.parametrize('fault', ['none', 'fatal', 'suppressed', 'source-edit', 'parser-edit'])
def test_cc003_javascript_file_lifetime(tmp_path, fault):
    path = tmp_path / 'a.js'
    path.write_text('x' * 30)
    expected = worker.digest(path.read_bytes())
    inventory = ('changed' if fault == 'parser-edit' else expected, region_node())
    if fault == 'source-edit':
        path.write_text('changed')
    result = {'messages': [diagnostic()], 'fatalErrorCount': fault == 'fatal',
              'suppressedMessages': ['hidden'] if fault == 'suppressed' else []}
    if fault == 'none':
        assert native.javascript_file(tmp_path, 'a.js', result, inventory, expected)['path'] == 'a.js'
    else:
        with pytest.raises(ValueError):
            native.javascript_file(tmp_path, 'a.js', result, inventory, expected)


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'analyzer-edit', 'source-edit'])
def test_cc003_javascript_inventory_lifetime(tmp_path, monkeypatch, fault):
    path = tmp_path / 'a.js'
    path.write_text('initial')
    results = [{'filePath': str(path)}]
    if fault == 'missing':
        results = []
    if fault == 'duplicate':
        results *= 2
    versions = iter([1, 2] if fault == 'analyzer-edit' else [1, 1])
    monkeypatch.setattr(native, 'installed_javascript', lambda _: next(versions))

    def command(*_, **__):
        if fault == 'source-edit':
            path.write_text('edited')
        return json.dumps(results)

    monkeypatch.setattr(native, 'command', command)
    monkeypatch.setattr(native, 'javascript_inventories', fake_inventories)
    monkeypatch.setattr(native, 'javascript_file', lambda *_: {})
    with pytest.raises(ValueError):
        native.javascript_measurements(tmp_path, ['a.js'], tmp_path / 'eslint')


@pytest.fixture
def evidence(tmp_path, record):
    (tmp_path / gate.xslt.DIRECTORY).mkdir(parents=True)
    (tmp_path / 'articulous/a.py').write_text('def f(value):\n return value\n')
    parser_version, parser_digest = native.active_javascript_parser()
    report = {'schema': 1, 'baseline': worker.BASELINE, 'upstream': {},
              'analyzers': {'python': {'analyzer': 'Lizard', 'version': '1.23.0',
                  'adapter_sha256': native.python_adapter_digest(),
                  'calibration': [{'name': name, 'source': source, 'expected': values, 'actual': values}
                                  for name, source, values in worker.CALIBRATIONS]},
                  'javascript': {'analyzer': 'ESLint', 'version': '10.8.1', 'parser': 'Acorn',
                                 'parser_version': parser_version, 'parser_sha256': parser_digest,
                                 'rule_sha256': 'a' * 64}},
              'files': [{'path': 'articulous/a.py', 'language': 'python',
                         'sha256': worker.digest((tmp_path / 'articulous/a.py').read_bytes()),
                         'functions': [record]}]}
    calibration = tmp_path / gate.JS_CALIBRATION
    calibration.parent.mkdir(parents=True)
    original = Path(__file__).resolve().parent / 'fixtures/complexity/calibration.js'
    calibration.write_bytes(original.read_bytes())
    report['files'].append(gate.load_json(original.with_suffix('.json')))
    manifest = tmp_path / gate.PRISM
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"upstream_unmodified": {"LICENSE": "ignored"}}')
    baseline = tmp_path / gate.BASELINE_FILE
    baseline.parent.mkdir(parents=True)
    baseline.write_text(json.dumps({'revision': worker.BASELINE, 'functions': {}}))
    return tmp_path, report


def test_cc003_report_and_prepolicy_identity(evidence):
    root, report = evidence
    assert gate.check_report(root, report) == 14
    entry = report['files'][0]
    entry['functions'][0]['complexity'] = 10
    baseline = {entry['functions'][0]['name']: entry['functions'][0]['body_sha256']}
    assert gate.check_functions(entry, baseline, (root / entry['path']).read_bytes()) == 1
    with pytest.raises(ValueError, match='exceeds 9'):
        gate.check_report(root, report)


def corrupt_report(report, fault):
    entry = report['files'][0]
    mutations = {
        'schema': lambda: report.update(schema=2),
        'baseline': lambda: report.update(baseline='other'),
        'upstream': lambda: report.update(upstream={'unknown': 'a' * 64}),
        'duplicate-file': lambda: report['files'].append(deepcopy(entry)),
        'language': lambda: entry.update(language='javascript'),
        'hash': lambda: entry.update(sha256='a' * 64),
        'missing-function': lambda: entry.update(functions=[]),
        'duplicate-function': lambda: entry['functions'].append(deepcopy(entry['functions'][0])),
        'identity': lambda: entry['functions'][0].update(body_sha256='a' * 64),
        'projection': lambda: entry['functions'][0].update(projection_sha256='a' * 64),
        'unknown-function': lambda: entry['functions'][0].update(name='absent'),
        'js-calibration': lambda: report['files'][1]['functions'].pop(),
    }
    mutations[fault]()


@pytest.mark.parametrize('fault', ['schema', 'baseline', 'upstream', 'duplicate-file', 'language', 'hash',
                                 'missing-function', 'duplicate-function', 'identity', 'projection',
                                 'unknown-function', 'js-calibration'])
def test_cc003_report_fault_controls(evidence, fault):
    root, report = evidence
    corrupt_report(report, fault)
    with pytest.raises(ValueError):
        gate.check_report(root, report)


@pytest.mark.parametrize('field,value', [('analyzer', 'other'), ('version', ''), ('parser', 'other')])
def test_cc003_invalid_js_provenance(evidence, field, value):
    root, report = evidence
    report['analyzers']['javascript'][field] = value
    with pytest.raises(ValueError, match='provenance'):
        gate.check_report(root, report)


def test_cc003_upstream_integrity(evidence):
    root, report = evidence
    path = root / 'articulous/theme_assets/vendor.js'
    path.write_text('original')
    expected = worker.digest(path.read_bytes())
    (root / gate.PRISM).write_text(json.dumps({'upstream_unmodified': {'vendor.js': expected}}))
    assert gate.upstream_files(root) == {'articulous/theme_assets/vendor.js': expected}
    report['upstream'] = gate.upstream_files(root)
    report['files'].append({'path': 'articulous/theme_assets/vendor.js'})
    with pytest.raises(ValueError, match='cannot replace'):
        gate.check_report(root, report)
    path.write_text('modified')
    with pytest.raises(ValueError, match='Upstream dependency'):
        gate.upstream_files(root)


def test_cc003_baseline_validation_and_capacity(evidence, monkeypatch):
    root, _ = evidence
    path = root / gate.BASELINE_FILE
    path.write_text(json.dumps({'revision': worker.BASELINE, 'functions': {'a.py': {'f': 'a' * 64}}}))
    assert gate.baseline_data(root)['a.py']['f'] == 'a' * 64
    path.write_text('{"revision":"other"}')
    with pytest.raises(ValueError, match='baseline changed'):
        gate.baseline_data(root)
    monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', 2)
    path.write_text('{}')
    assert gate.load_json(path) == {}
    path.write_text('{} ')
    with pytest.raises(ValueError, match='capacity'):
        gate.load_json(path)


def test_cc003_measurement_and_cli(evidence, monkeypatch, capsys):
    root, report = evidence
    python = dict(report['analyzers']['python'], files=[report['files'][0]])
    js = dict(report['analyzers']['javascript'], files=[report['files'][1]])
    monkeypatch.setattr(native, 'python_measurements', lambda *_: deepcopy(python))
    monkeypatch.setattr(native, 'javascript_measurements', lambda *_: deepcopy(js))
    assert gate.measured_report(root, 'python', Path('eslint')) == report
    checks = []
    check = gate.check_report

    def counted(directory, data):
        checks.append(data)
        return check(directory, data)

    monkeypatch.setattr(gate, 'check_report', counted)
    path = root / 'result.json'
    assert gate.main(['measure', '--root', str(root), '--report', str(path), '--eslint', 'eslint']) == 0
    assert '14 source-bound' in capsys.readouterr().out
    assert checks == [report]
    assert gate.main(['check', '--root', str(root), '--report', str(path)]) == 0
    assert checks == [report, report]
    assert checks[0] is not checks[1]
    with pytest.raises(SystemExit):
        gate.main(['measure'])


@pytest.mark.parametrize('value', [
    None, [], {}, {'schema': 1},
    {'schema': 1, 'python_javascript': {}, 'xslt': {}},
    {'schema': True, 'python_javascript': {}, 'xslt': {}},
    {'schema': 2.0, 'python_javascript': {}, 'xslt': {}},
    {'schema': 2, 'python_javascript': [], 'xslt': {}},
    {'schema': 2, 'python_javascript': {}, 'xslt': None},
    {'schema': 2, 'python_javascript': {}, 'xslt': {}, 'unknown': 1},
])
def test_cc002_aggregate_input_boundaries(value):
    with pytest.raises(ValueError):
        contracts.require_aggregate(value)


def test_cc002_complete_aggregate_acceptance(evidence):
    root, report = evidence
    aggregate = {'schema': 2, 'python_javascript': report,
                 'xslt': gate.xslt.measured_report(root, compile_xpath)}
    assert gate.check_all(root, aggregate) == (14, 0)
    with pytest.raises(ValueError):
        gate.check_all(root, report)
    aggregate.pop('xslt')
    with pytest.raises(ValueError, match='components'):
        gate.check_all(root, aggregate)


def test_cc002_xslt_failure_preserves_published_aggregate(evidence, monkeypatch):
    root, report = evidence
    monkeypatch.setattr(gate, '_measure_sources', lambda *_: report)
    monkeypatch.setattr(gate.xslt, 'measured_report', lambda *_: {'schema': 99})
    path = root / 'aggregate.json'
    path.write_text('previous')
    with pytest.raises(ValueError, match='XSLT complexity metric'):
        gate.main(['measure', '--root', str(root), '--report', str(path), '--eslint', 'installed'])
    assert path.read_text() == 'previous'


def test_cc002_stale_xslt_fails_with_unchanged_python_and_javascript(evidence):
    root, report = evidence
    path = root / gate.xslt.DIRECTORY / 'test.xsl'
    path.write_text('<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                    '<xsl:template match="/"><out/></xsl:template></xsl:stylesheet>')
    aggregate = {'schema': 2, 'python_javascript': report,
                 'xslt': gate.xslt.measured_report(root, compile_xpath)}
    assert gate.check_all(root, aggregate) == (14, 1)
    path.write_text(path.read_text() + ' ')
    with pytest.raises(ValueError, match='Stale XSLT'):
        gate.check_all(root, aggregate)


def test_review008_missing_javascript_inventory_is_rejected():
    root = Path(__file__).resolve().parents[1]
    report = gate.load_json(root / gate.EVIDENCE)['python_javascript']
    entry = deepcopy(next(item for item in report['files'] if item['path'].endswith('/code-blocks.js')))
    entry['functions'] = []
    with pytest.raises(ValueError, match='JavaScript function'):
        gate.check_file(root, entry, {})


@pytest.fixture
def javascript_entry(tmp_path):
    prefix = "const marker = '🌏'; "
    fragment = "function f(){return '😀';}"
    source = prefix + fragment + '\nf();'
    path = tmp_path / 'unicode.js'
    path.write_text(source)
    start = len(prefix.encode('utf-16-le')) // 2
    end = start + len(fragment.encode('utf-16-le')) // 2
    fingerprint = worker.digest(fragment.encode())
    row = {'name': "Function 'f'", 'line': 1, 'column': start, 'end_line': 1,
           'end_column': end, 'body_sha256': fingerprint, 'projection_sha256': fingerprint, 'complexity': 1}
    return tmp_path, {'path': path.name, 'language': 'javascript',
                      'sha256': worker.digest(source.encode()), 'functions': [row]}


def test_review008_utf16_boundaries_and_order_independent_inventory(javascript_entry, evidence):
    root, entry = javascript_entry
    assert gate.check_file(root, entry, {}) == 1
    root, report = evidence
    entry = report['files'][1]
    entry['functions'].reverse()
    assert gate.check_file(root, entry, {}) == 13


@pytest.mark.parametrize('field,value', [
    ('column', 0), ('end_column', 100), ('body_sha256', '0' * 64),
    ('projection_sha256', '0' * 64), ('name', 'Class field initializer'),
])
def test_review008_javascript_identity_fault_controls(javascript_entry, field, value):
    root, entry = javascript_entry
    entry['functions'][0][field] = value
    with pytest.raises(ValueError, match='JavaScript function'):
        gate.check_file(root, entry, {})


def test_review008_extra_alias_counter_cannot_replace_completeness(javascript_entry):
    root, entry = javascript_entry
    entry['functions'].append(dict(entry['functions'][0], name="Function 'alias'"))
    with pytest.raises(ValueError, match='JavaScript function'):
        gate.check_file(root, entry, {})


def test_review008_seeded_boundary_mutations(javascript_entry):
    root, original = javascript_entry
    source = (root / original['path']).read_text()
    tree = native.javascript_tree(root / original['path'])
    assert gate.check_functions(original, {}, source, tree=tree) == 1
    rng = random.Random(8008)
    for _ in range(64):
        entry = deepcopy(original)
        field = rng.choice(['line', 'column', 'end_line', 'end_column'])
        entry['functions'][0][field] += rng.choice([-1, 1]) * rng.randrange(1, 33)
        with pytest.raises(ValueError):
            gate.check_functions(entry, {}, source, tree=tree)


@pytest.mark.parametrize('tree', [None, [], {}, {'type': 'Expression'}])
def test_review008_missing_parser_inventory_is_not_acceptance(tree):
    with pytest.raises(ValueError, match='independent JavaScript function'):
        gate.check_javascript_functions([], '', tree)


def test_review008_source_changes_during_parse_are_rejected(javascript_entry, monkeypatch):
    root, entry = javascript_entry
    tree = native.javascript_tree(root / entry['path'])

    def changed(path):
        path.write_text('modified after admission')
        return tree

    monkeypatch.setattr(native, 'javascript_tree', changed)
    with pytest.raises(ValueError, match='source changed during inventory'):
        gate.check_file(root, entry, {})


def test_review008_invalid_syntax_fails_even_with_empty_report(tmp_path):
    path = tmp_path / 'invalid.js'
    path.write_text('function broken(')
    entry = {'path': path.name, 'language': 'javascript', 'functions': [],
             'sha256': worker.digest(path.read_bytes())}
    with pytest.raises(subprocess.CalledProcessError):
        gate.check_file(tmp_path, entry, {})


@pytest.mark.parametrize(('codec', 'word'), [('utf-8', '東京'), ('utf-8-sig', '🧪'), ('cp1252', '€'), ('shift_jis', '漢')])
@pytest.mark.parametrize('newline', ['\n', '\r\n', '\r'])
def test_review28_67_byte_columns_preserve_python_segments(codec, word, newline):
    declaration = 'utf-8' if codec == 'utf-8-sig' else codec
    source = newline.join((
        f'# coding: {declaration}', 'def outer():', f'    value = "{word}\v\f"; f = lambda: "{word}"',
        f'    def inner(): return """{word}', f'{word}"""', '    return f, inner',
    ))
    expected = {}
    for name, node in worker.definitions(ast.parse(source)):
        segment = ast.get_source_segment(source, node)
        assert segment is not None
        expected[name] = worker.digest((worker.ast_identity(node) + '\0' + segment).encode())
    rows = gate.python_identities(source.encode(codec))
    assert {name: row['body_sha256'] for name, row in rows.items()} == expected


@pytest.mark.parametrize('consumer', ['check', 'measure', 'baseline'])
def test_review28_67_one_source_index_for_each_inventory(monkeypatch, tmp_path, consumer):
    from unittest.mock import Mock
    source = ''.join(f'def fn{number}():\n    return 1\n' for number in range(32))
    index = Mock(wraps=worker._SourceIndex)
    rescans = Mock(wraps=ast.get_source_segment)
    monkeypatch.setattr(worker, '_SourceIndex', index)
    monkeypatch.setattr(ast, 'get_source_segment', rescans)
    if consumer == 'check':
        result = gate.python_identities(source)
    elif consumer == 'measure':
        result = worker.measure_source(analyzer_for('def measurement():\n    return 1\n'), source)
    else:
        outputs = [SimpleNamespace(stdout=b'code.py\x00'), SimpleNamespace(stdout=source.encode())]
        monkeypatch.setattr(worker.subprocess, 'run', Mock(side_effect=outputs))
        result = worker.baseline_inventory(tmp_path, ['code.py'])['functions']['code.py']
    assert len(result) == 32
    index.assert_called_once()
    rescans.assert_not_called()


def test_review28_65_nested_class_bindings_belong_to_enclosing_callable():
    source = """def outer(xs):
    class A:
        class B:
            selected = [v for v in xs if v]
            def inner(self, x=1 if xs else 2):
                return 3 if x else 4
    return A
"""
    outer, inner = (ast.parse(worker.projection(node)) for _, node in worker.definitions(ast.parse(source)))
    assert len([item for item in ast.walk(outer) if isinstance(item, ast.comprehension)]) == 1
    assert [ast.unparse(item) for item in ast.walk(outer) if isinstance(item, ast.IfExp)] == ['1 if xs else 2']
    assert {ast.unparse(item) for item in ast.walk(inner) if isinstance(item, ast.IfExp)} == {
        '1 if xs else 2', '3 if x else 4',
    }


@pytest.mark.parametrize('backend', ['aggregate', 'xslt'])
@pytest.mark.parametrize('explicit', [False, True])
def test_review28_66_report_paths_follow_root_for_measure_and_check(tmp_path, monkeypatch, backend, explicit):
    from articulous import complexity_xslt
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.chdir(tmp_path)
    payload = {'project': 'first repository'}
    if backend == 'aggregate':
        module = gate
        (root / gate.BASELINE_FILE).parent.mkdir(parents=True)
        (root / gate.BASELINE_FILE).touch()
        monkeypatch.setattr(module, 'measured_all', lambda *_: (payload, (1, 0)))
        monkeypatch.setattr(module, '_verify_readback', lambda *_: None)
        monkeypatch.setattr(module, 'check_all', lambda _root, data: (len(data), 0))
        options = ['--eslint', 'eslint']
    else:
        module = complexity_xslt
        monkeypatch.setattr(module, 'measured_report', lambda *_: payload)
        monkeypatch.setattr(module, 'check_report', lambda _root, data: len(data))
        options = []
    relative = 'reports/snapshot.json' if explicit else module.EVIDENCE
    args = ['--root', 'project', *(['--report', relative] if explicit else [])]
    assert module.main(['measure', *args, *options]) == 0
    assert json.loads((root / relative).read_bytes()) == payload
    assert not (tmp_path / relative).exists()
    assert module.main(['check', *args]) == 0
    _assert_report_capacity(module, root / relative, args, options, monkeypatch)


def _assert_report_capacity(module, path, args, options, monkeypatch):
    prior = path.read_bytes()
    monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', len(prior))
    assert module.main(['measure', *args, *options]) == 0
    monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', len(prior) - 1)
    path.write_bytes(b'{}')
    with pytest.raises(ValueError, match='capacity exceeded'):
        module.main(['measure', *args, *options])
    assert path.read_bytes() == b'{}'


@pytest.mark.parametrize('analyzer,field', [
    ('python', 'adapter_sha256'), ('javascript', 'rule_sha256'),
    ('javascript', 'parser_version'), ('javascript', 'parser_sha256'),
])
@pytest.mark.parametrize('value', [None, 42, False, [], 'invalid'])
def test_review30_120_required_provenance_metadata(evidence, analyzer, field, value):
    root, report = evidence
    metadata = report['analyzers'][analyzer]
    if value is None:
        del metadata[field]
    else:
        metadata[field] = value
    with pytest.raises(ValueError, match='provenance|digest'):
        gate.check_report(root, report)


def test_review30_120_installed_eslint_rule_identity(evidence):
    root, report = evidence
    rule = root / 'node_modules/eslint/lib/rules/complexity.js'
    rule.parent.mkdir(parents=True)
    rule.write_bytes(b'local ESLint complexity rule')
    (rule.parents[2] / 'package.json').write_text('{"version":"10.8.1"}')
    with pytest.raises(ValueError, match='rule provenance mismatch'):
        gate.check_report(root, report)
    report['analyzers']['javascript']['rule_sha256'] = worker.digest(rule.read_bytes())
    assert gate.check_report(root, report) == 14


def test_review30_120_matching_digest_shape_does_not_replace_adapter_identity(evidence):
    root, report = evidence
    report['analyzers']['python']['adapter_sha256'] = 'f' * 64
    with pytest.raises(ValueError, match='adapter provenance mismatch'):
        gate.check_report(root, report)


@pytest.mark.parametrize('analyzer', ['python', 'javascript'])
@pytest.mark.parametrize('record', [None, [], 42])
def test_review30_120_bad_provenance_record_type_is_rejected(evidence, analyzer, record):
    root, report = evidence
    report['analyzers'][analyzer] = record
    with pytest.raises(ValueError, match='provenance'):
        gate.check_report(root, report)


def python_entry(source):
    rows = [dict(row, complexity=1, projection_sha256=worker.digest(
        worker.ast_identity(ast.parse(worker.projection(node))).encode()))
        for node, row in worker.indexed_functions(source)]
    return {'path': 'a.py', 'language': 'python', 'functions': rows}


@pytest.mark.parametrize('source', [
    'def f():\n return 1\ndef f():\n return 2\n',
    'if flag:\n def f(): pass\nelse:\n def f(): pass\n',
    'class A:\n @property\n def x(self): return 1\n @x.setter\n def x(self, value): pass\n',
])
@pytest.mark.parametrize('kept', [slice(None), slice(1), slice(1, None)])
def test_review31_003_duplicate_python_names_are_rejected(source, kept):
    entry = python_entry(source)
    entry['functions'] = entry['functions'][kept]
    with pytest.raises(ValueError, match='Ambiguous Python function name'):
        gate.check_functions(entry, {}, source)


def test_review31_003_seeded_names_require_one_definition_each():
    randomizer = random.Random(31003)
    for _ in range(64):
        names = [randomizer.choice('abcdefgh') for _ in range(randomizer.randrange(1, 6))]
        source = ''.join(f'def {name}():\n return {index}\n' for index, name in enumerate(names))
        if len(set(names)) == len(names):
            assert gate.check_functions(python_entry(source), {}, source) == len(names)
        else:
            with pytest.raises(ValueError, match='Ambiguous Python function name'):
                gate.check_functions(python_entry(source), {}, source)


def test_review31_003_equal_names_in_distinct_scopes_are_accepted():
    source = 'def f(): pass\nclass A:\n def f(self): pass\ncallbacks = lambda: 1, lambda: 2\n'
    assert gate.check_functions(python_entry(source), {}, source) == 4


def measured_javascript(root, functions):
    source = '\n'.join(functions)
    (root / 'a.js').write_text(source)
    messages = [{'ruleId': 'complexity', 'message': 'Arrow function has a complexity of 1. Maximum allowed is 0.',
                 'line': line, 'column': text.index('()') + 1} for line, text in enumerate(functions, 1)]
    acorn = Path(os.environ.get('ARTICULOUS_ACORN', 'node_modules/acorn')).absolute()
    path = root / 'a.js'
    inventory = dict(native.javascript_inventories([path], parser=acorn / 'dist/acorn.js'))[path]
    result = native.javascript_file(root, 'a.js', {'messages': messages}, inventory, worker.digest(path.read_bytes()))
    return dict(result, language='javascript')


def bigint_literal(randomizer):
    prefix, digits = randomizer.choice([('', '123456789'), ('0x', '0123456789abcdef'), ('0o', '01234567'), ('0b', '01')])
    return prefix + ''.join(randomizer.choices(digits, k=randomizer.randrange(1, 40))) + 'n'


def test_review31_004_bigint_literals_measure_and_check(tmp_path):
    randomizer = random.Random(31004)
    literals = ['0n', '1n', '1_000n', '0XFFn', *(bigint_literal(randomizer) for _ in range(32))]
    functions = [f'const big{index}=()=>{literal};' for index, literal in enumerate(literals)]
    entry = measured_javascript(tmp_path, functions)
    assert gate.check_file(tmp_path, entry, {}) == len(literals)
    incomplete = dict(entry, functions=entry['functions'][1:])
    with pytest.raises(ValueError, match='JavaScript function'):
        gate.check_file(tmp_path, incomplete, {})


@pytest.mark.parametrize('literal', ['01n', '1.5n', '1e3n', '0b2n', '0xn', '1__0n', '1nn'])
def test_review31_004_invalid_bigint_literals_fail_parsing(tmp_path, literal):
    path = tmp_path / 'a.js'
    path.write_text(f'const big=()=>{literal};')
    with pytest.raises(subprocess.CalledProcessError):
        native.javascript_tree(path)


def test_ascii_evidence_matches_exact_byte_limit(tmp_path, monkeypatch):
    path = tmp_path / 'evidence.json'
    payload = {'title': '🌍' * 64}
    expected = (json.dumps(payload, indent=2, sort_keys=True) + '\n').encode()
    monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', len(expected))
    gate.write_report(path, payload)
    assert path.read_bytes() == expected
    with pytest.raises(ValueError, match='capacity'):
        gate.write_report(path, {'title': payload['title'] + 'a'})
    assert path.read_bytes() == expected


def test_javascript_scope_sweep_handles_unordered_nested_diagnostics():
    nodes = [region_node(start=index, end=index + 10) for index in range(0, 1000, 10)]
    nodes.append(region_node(start=2, end=5))
    messages = [diagnostic(column=3), *(diagnostic(column=node['start'] + 1) for node in nodes[:-1])]
    records = native.javascript_records(iter(messages), nodes, 'x' * 1000)
    assert [row['column'] for row in records] == [2, *range(0, 1000, 10)]


def test_python_adapter_replacement_rejects_measurements(tmp_path, monkeypatch):
    (tmp_path / 'a.py').touch()
    worker = tmp_path / 'complexity_python.py'
    worker.write_bytes(b'original')
    (tmp_path / 'python_definitions.py').write_bytes(b'definitions')
    monkeypatch.setattr(native, '__file__', str(tmp_path / 'complexity_native.py'))

    def replace_adapter(_):
        worker.write_bytes(b'replacement')
        return json.dumps({'analyzer': 'Lizard', 'calibration': [1], 'files': [{'path': 'a.py'}]})

    monkeypatch.setattr(native, 'command', replace_adapter)
    with pytest.raises(ValueError, match='adapter changed'):
        native.python_measurements(tmp_path, ['a.py'], 'python')


@pytest.mark.parametrize('fault', ['none', 'missing', 'changed'])
@pytest.mark.parametrize('volume', [True, False])
def test_encoded_path_batches_preserve_inventory_and_identity(monkeypatch, tmp_path, fault, volume):
    paths = ['é.py', 'b.py', 'c.py']
    for name in paths:
        (tmp_path / name).write_bytes(name.encode())
    calls = []

    def analyze(args, **kwargs):
        batch = args[3:] if not kwargs else [str(args[-1])]
        calls.append(batch)
        if kwargs:
            return json.dumps([{'filePath': path} for path in batch])
        return json.dumps({'analyzer': 'Lizard', 'calibration': [1],
                           'version': len(calls) if fault == 'changed' else 1,
                           'files': [] if fault == 'missing' else [{'path': path} for path in batch]})

    monkeypatch.setattr(native, 'command', analyze)
    if volume:
        monkeypatch.setattr(native, '_SOURCE_BUDGET', 8)
    else:
        monkeypatch.setattr(native, '_PATH_BUDGET', 10)
    if fault != 'none':
        with pytest.raises(ValueError, match='inventory|changed'):
            native.python_measurements(tmp_path, paths, 'python')
        return
    rows = native.python_measurements(tmp_path, paths, 'python')['files']
    assert [row['path'] for row in rows] == paths
    assert calls == [paths[:1], paths[1:]]
    monkeypatch.setattr(native, '_PATH_BUDGET', 6)
    js = list(map(Path, paths))
    assert [path for batch in native._batches(js)
            for path in native._javascript_batch(Path('eslint'), batch)] == js
    assert calls[2:] == [[path] for path in paths]


def test_batch_javascript_inventory_matches_independent_trees(tmp_path, monkeypatch):
    paths = [tmp_path / 'first.js', tmp_path / 'second.mjs']
    paths[0].write_text("class A { field = () => '🌐'; static { (() => 1n)() } method(){} }")
    paths[1].write_text("const obj={run(){return () => 1}}; function f(){return obj.run()}")
    run = native.command
    calls = []

    def counted(arguments):
        calls.append(arguments)
        return run(arguments)

    monkeypatch.setattr(native, 'command', counted)
    inventories = dict(native.javascript_inventories(paths))
    assert len(calls) == 1
    for path in paths:
        content = path.read_bytes()
        encoded = content.decode().encode('utf-16-le')
        compact = gate._inventory_tree(path, content, worker.digest(content), inventories)
        assert sorted(gate.javascript_region_identity(item, encoded) for item in native.function_regions(compact)) == sorted(
            gate.javascript_region_identity(item, encoded) for item in native.function_regions(native.javascript_tree(path)))
        with pytest.raises(ValueError, match='changed'):
            gate._inventory_tree(path, content, worker.digest(content + b' '), inventories)
    monkeypatch.setattr(native, 'command', lambda _: '[]')
    with pytest.raises(ValueError, match='path mismatch'):
        dict(native.javascript_inventories(paths))


def test_javascript_batch_rejects_stale_input_before_parsing(evidence):
    root, report = evidence
    (root / gate.JS_CALIBRATION).write_text('invalid javascript')
    with pytest.raises(ValueError, match='Stale complexity source'):
        gate.check_report(root, report)


def test_incremental_capacity_rejection_precedes_remaining_values(tmp_path, monkeypatch):
    path = tmp_path / 'evidence.json'
    path.write_bytes(b'prior')
    monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', 256)
    with pytest.raises(ValueError, match='capacity'):
        gate.write_report(path, {'z': object(), 'a': ['🌍' * 40] * 10000})
    assert path.read_bytes() == b'prior'
    assert list(tmp_path.iterdir()) == [path]
    randomizer = random.Random(33104)
    for _ in range(24):
        payload = {'z': randomizer.randint(-99, 99), 'a': randomizer.choice(['🌐', 'x', 'é']) * randomizer.randrange(1, 25)}
        expected = (json.dumps(payload, indent=2, sort_keys=True) + '\n').encode()
        monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', len(expected))
        gate.write_report(path, payload)
        assert path.read_bytes() == expected
        monkeypatch.setattr(gate, 'MAX_EVIDENCE_BYTES', len(expected) - 1)
        with pytest.raises(ValueError, match='capacity'):
            gate.write_report(path, payload)
        assert path.read_bytes() == expected


@pytest.mark.parametrize('order', ['sorted', 'shuffled', 'reversed'])
def test_scope_sweep_bounds_candidates_and_keeps_message_order(order, monkeypatch):
    nodes = [region_node(start=index, end=index + 10) for index in range(0, 1000, 10)]
    messages = [diagnostic(column=node['start'] + 1) for node in nodes]
    if order == 'reversed':
        messages.reverse()
    if order == 'shuffled':
        random.Random(33098).shuffle(messages)
    choose = native.diagnostic_region

    def counted(message, candidates):
        assert len(candidates) <= 2
        return choose(message, candidates)

    monkeypatch.setattr(native, 'diagnostic_region', counted)
    records = native.javascript_records(iter(messages), nodes, 'x' * 1000)
    assert [row['column'] for row in records] == [message['column'] - 1 for message in messages]
    with pytest.raises(ValueError, match='Ambiguous'):
        native.javascript_records(messages, [*nodes, nodes[50]], 'x' * 1000)


@pytest.mark.parametrize('batched', [False, True])
def test_javascript_inventory_source_reads(javascript_entry, monkeypatch, batched):
    root, entry = javascript_entry
    path = root / entry['path']
    read = Path.read_bytes
    reads = []

    def counted(file):
        if file == path:
            reads.append(file)
        return read(file)

    monkeypatch.setattr(Path, 'read_bytes', counted)
    if batched:
        assert gate._check_files(root, [entry], {}) == 1
    else:
        assert gate.check_file(root, entry, {}) == 1
    assert len(reads) == 2


def test_batched_inventory_source_change(javascript_entry, monkeypatch):
    root, entry = javascript_entry
    parse = native.javascript_inventories

    def change(paths):
        yield from parse(paths)
        paths[0].write_text('changed')

    monkeypatch.setattr(native, 'javascript_inventories', change)
    with pytest.raises(ValueError, match='Stale complexity source'):
        gate._check_files(root, [entry], {})


def test_javascript_adapter_is_measurable_source():
    root = Path(__file__).resolve().parents[1]
    path = native._INVENTORY
    assert path.relative_to(root).as_posix() in gate.source_paths(root)
    fingerprint, tree = dict(native.javascript_inventories([path]))[path]
    assert fingerprint == worker.digest(path.read_bytes())
    assert len(list(native.function_regions(tree))) >= 4


@pytest.mark.parametrize('mutated', [None, 0, 2])
def test_javascript_measurement_reduces_one_batch_at_a_time(tmp_path, monkeypatch, mutated):
    paths = [tmp_path / f'{index}.js' for index in range(3)]
    for path in paths:
        path.write_text('1234')
    events = []

    def result(_, batch):
        events.append(('analyze', batch[0]))
        if mutated is not None and batch[0] == paths[1]:
            paths[mutated].write_text('xxxx')
        return {batch[0]: {}}

    def reduce_file(root, name, *_):
        events.append(('reduce', root / name))
        return {'path': name}

    monkeypatch.setattr(native, '_SOURCE_BUDGET', 7)
    monkeypatch.setattr(native, 'installed_javascript', lambda _: {})
    monkeypatch.setattr(native, '_javascript_batch', result)
    monkeypatch.setattr(native, 'javascript_inventories', fake_inventories)
    monkeypatch.setattr(native, 'javascript_file', reduce_file)
    names = [path.name for path in paths]
    if mutated is not None:
        with pytest.raises(ValueError, match='changed'):
            native.javascript_measurements(tmp_path, names, tmp_path / "eslint")
    else:
        assert native.javascript_measurements(tmp_path, names, tmp_path / "eslint")['files'] == [{'path': name} for name in names]
    assert events == [(action, path) for path in paths for action in ('analyze', 'reduce')]


def test_measurement_batches_use_pinned_parser_and_preserve_scope_boundaries(tmp_path, monkeypatch):
    paths = [tmp_path / 'one.js', tmp_path / 'two.js']
    paths[0].write_text('class X { run() { return () => 1n } field = () => () => 0; static { call() } }')
    paths[1].write_text("const x={get value(){return '🌐'}, fn:()=>true, method(){}};")
    acorn = Path(os.environ.get('ARTICULOUS_ACORN', 'node_modules/acorn')).absolute()
    full = {path: native.javascript_tree(path) for path in paths}
    run = native.command
    calls = []

    def counted(arguments):
        calls.append(arguments)
        return run(arguments)

    def spans(tree):
        return sorted((r['kind'], r['start'], r['end'], r['node']['start'], r['node']['end'])
                      for r in native.function_regions(tree))

    monkeypatch.setenv('ARTICULOUS_ACORN', 'missing-default-parser')
    monkeypatch.setattr(native, 'command', counted)
    compact = dict(native.javascript_inventories(paths, parser=acorn / 'dist/acorn.js'))
    assert len(calls) == 1
    for path, (fingerprint, tree) in compact.items():
        assert fingerprint == worker.digest(path.read_bytes())
        assert spans(full[path]) == spans(tree)


def test_duplicate_evidence_keys_rejected_before_inventory_validation(tmp_path):
    from articulous import coverage_gate

    path = tmp_path / 'evidence.json'
    for depth in (0, 1, 2, 9):
        prefix, suffix = '{"nested":' * depth, '}' * depth
        for second in ('0', 'true', '[]', '{}', '1'):
            path.write_text(prefix + '{"score":0,"sc\\u006fre":' + second + '}' + suffix)
            with pytest.raises(ValueError, match='duplicate key'):
                gate.load_json(path)
            with pytest.raises(SystemExit, match='duplicate key'):
                coverage_gate.main([str(path), '--directory', '.'])
        path.write_text(prefix + '{"score":0,"scores":[0,0]}' + suffix)
        assert gate.load_json(path) == json.loads(path.read_text())


def test_component_schema_requires_an_actual_integer(evidence):
    root, report = evidence
    for schema in (True, False, 1.0, '1', None, -1, 0, 2, 10**60):
        with pytest.raises(ValueError, match='version or baseline'):
            gate.check_report(root, dict(report, schema=schema))
    assert gate.check_report(root, report) == 14


def test_complexity_paths_classify_before_reading(tmp_path):
    (tmp_path / 'examples.py').mkdir()
    (tmp_path / 'tests').mkdir()
    nested = tmp_path / gate.xslt.DIRECTORY / 'folder.xsl' / 'nested.js'
    nested.mkdir(parents=True)
    (nested / 'example.py').touch()
    (nested / 'page.xsl').touch()
    prefix = nested.relative_to(tmp_path).as_posix()
    assert gate.source_paths(tmp_path) == [prefix + '/example.py']
    assert gate.xslt.source_paths(tmp_path) == [prefix + '/page.xsl']
    for suffix in ('.xsl', '.py', '.mjs', '.js'):
        path = nested / ('other' + suffix)
        discover = gate.xslt.source_paths if suffix == '.xsl' else gate.source_paths
        os.mkfifo(path)
        with pytest.raises(ValueError, match='Unsupported complexity source type'):
            discover(tmp_path)
        path.unlink()
        path.symlink_to('example.py')
        with pytest.raises(ValueError, match='Unsupported complexity source type'):
            discover(tmp_path)
        path.unlink()


def test_calibration_integer_integrity(evidence):
    _, report = evidence
    python = report['analyzers']['python']
    for replacement in (True, 1.0, False, '1', None, -1, 0, 10**12):
        changed = deepcopy(python)
        changed['calibration'][0].update(actual=[replacement], expected=[replacement])
        with pytest.raises(ValueError, match='calibration'):
            gate.check_python_calibration(changed)
    gate.check_python_calibration(python)


def test_malformed_components_report_context(evidence):
    root, report = evidence
    for invalid in (None, False, 'invalid', {}, [], [None], 0):
        for key in ('analyzers', 'files'):
            with pytest.raises(ValueError, match='Python/JavaScript'):
                gate.check_report(root, dict(report, **{key: invalid}))
    for key in ('functions', 'language', 'sha256'):
        changed = deepcopy(report)
        del changed['files'][0][key]
        with pytest.raises(ValueError, match='Python/JavaScript.*articulous/a.py'):
            gate.check_report(root, changed)
    assert gate.check_report(root, report) == 14


def test_javascript_inventory_bounded_by_source_volume(tmp_path, monkeypatch):
    paths = [tmp_path / f'{number}.js' for number in range(4)]
    for path in paths:
        path.write_text('function first() {}')
    monkeypatch.setattr(native, '_SOURCE_BUDGET', paths[0].stat().st_size)
    calls = []

    def inventory(arguments):
        batch = arguments[5:]
        calls.append(batch)
        return json.dumps([[str(path), '', []] for path in batch])

    monkeypatch.setattr(native, 'command', inventory)
    stream = native.javascript_inventories(paths)
    for index, path in enumerate(paths):
        assert next(stream)[0] == path
        assert calls == [[item] for item in paths[:index + 1]]


@pytest.mark.parametrize('modified', ['serialized', 'baseline', 'extra.py', 'upstream', 'javascript'])
def test_measure_readback_rejects_changes(evidence, tmp_path, modified):
    root, report = evidence
    path = tmp_path / 'readback.json'
    aggregate = {'python_javascript':report}
    fingerprint = gate.write_report(path, aggregate)
    baseline = root / gate.BASELINE_FILE
    expected = worker.digest(baseline.read_bytes())
    if modified == 'upstream':
        report['upstream'] = {'missing': 'abc'}
    else:
        targets = {'serialized': path, 'baseline': baseline, 'extra.py':root / 'extra.py',
                   'javascript':root / gate.JS_CALIBRATION}
        targets[modified].write_bytes(b'changed')
    with pytest.raises(ValueError, match='changed|Stale'):
        gate._verify_readback(root, path, fingerprint, aggregate, expected)
