"""TEST-001/BUILD-008/REV-108: independent coverage evidence and faulty controls."""
import ast
from hashlib import sha256
from copy import deepcopy
import json
import random
import subprocess
import sys

import pytest
from coverage import Coverage
from coverage.python import PythonFileReporter

from articulous.coverage_gate import check_report, inventory, main

SOURCE = 'def work():\n    x = 1\n    y = 2\n    z = 3\n    q = 4\n    return x + y + z + q\n'


@pytest.fixture
def evidence(tmp_path):
    path = tmp_path / 'code/example.py'
    path.parent.mkdir()
    path.write_text(SOURCE)
    reporter = PythonFileReporter(str(path), Coverage())
    region = next(r for r in reporter.code_regions() if r.kind == 'function')
    lines = sorted(reporter.lines() & region.lines)
    record = {'executed_lines': lines, 'missing_lines': [], 'start_line': region.start,
              'summary': {'percent_covered': 100, 'covered_lines': len(lines),
                          'missing_lines': 0, 'num_statements': len(lines)}}
    report = {'files': {'code/example.py': {
        'source_sha256': sha256(SOURCE.encode()).hexdigest(), 'executed_lines': sorted(reporter.lines()),
        'missing_lines': [], 'functions': {'work': record, '': {'executed_lines': [1], 'missing_lines': []}}}}}
    return tmp_path, report, record


def check(evidence):
    root, report, _ = evidence
    return check_report(root, ['code'], report)


def move_line(counters, line, source, target):
    counters[source].remove(line)
    counters[target].append(line)


def test_test001_valid_and_boundary_evidence(evidence):
    assert check(evidence) == (1, [])
    _, report, record = evidence
    entry = report['files']['code/example.py']
    for counters in (record, entry):
        move_line(counters, 2, 'executed_lines', 'missing_lines')
    record['summary'].update(percent_covered=80, covered_lines=4, missing_lines=1)
    assert check(evidence) == (1, [])
    for counters in (record, entry):
        move_line(counters, 6, 'executed_lines', 'missing_lines')
    record['summary'].update(percent_covered=60, covered_lines=3, missing_lines=2)
    assert 'require 80' in check(evidence)[1][0]


@pytest.mark.parametrize('field', ['executed_lines', 'missing_lines'])
@pytest.mark.parametrize('invalid', [None, '1', [True], [0], [-1], [1.5]])
def test_build008_invalid_counters(evidence, field, invalid):
    evidence[2][field] = invalid
    assert 'native ' + field in check(evidence)[1][0]


@pytest.mark.parametrize('invalid', [None, True, '100', float('nan'), float('inf'), -1, 101])
def test_build008_invalid_percent(evidence, invalid):
    evidence[2]['summary']['percent_covered'] = invalid
    assert check(evidence)[1]


@pytest.mark.parametrize('defect', ['empty', 'overlap', 'duplicate', 'outside', 'omitted', 'percentage', 'summary', 'start'])
def test_rev108_inconsistent_records(evidence, defect):
    record = evidence[2]
    changes = {'empty': [], 'duplicate': record['executed_lines'] * 2,
               'outside': [9999], 'omitted': record['executed_lines'][1:]}
    if defect in changes:
        record['executed_lines'] = changes[defect]
    elif defect == 'overlap':
        record['missing_lines'] = record['executed_lines'][:1]
    elif defect == 'start':
        record['start_line'] += 1
    else:
        key = 'percent_covered' if defect == 'percentage' else 'num_statements'
        record['summary'][key] += 1
    assert check(evidence)[1]


@pytest.mark.parametrize('defect', ['function', 'file', 'stale'])
def test_build008_missing_and_stale(evidence, defect):
    functions = evidence[1]['files']['code/example.py']['functions']
    if defect == 'function':
        del functions['work']
    elif defect == 'file':
        evidence[1]['files'] = {}
    else:
        functions['retired'] = deepcopy(functions['work'])
    assert check(evidence)[1]


def test_test001_empty_declarations_and_nested_inventory(tmp_path):
    path = tmp_path / 'empty.py'
    path.write_text('class Contract:\n    def run(self):\n        ...\n')
    record = {'executed_lines': [], 'missing_lines': [], 'start_line': 2,
              'summary': {'covered_lines': 0, 'missing_lines': 0, 'num_statements': 0, 'percent_covered': 100}}
    assert check_report(tmp_path, ['.'], {'files': {'empty.py': {
        'source_sha256': sha256(path.read_bytes()).hexdigest(), 'executed_lines': [1, 2], 'missing_lines': [],
        'functions': {'Contract.run': record, '': {'executed_lines': [1, 2], 'missing_lines': []}}}}}) == (1, [])
    assert inventory(ast.parse('class A:\n def m(self):\n  def nested():\n   pass\n')) == ['A.m', 'A.m.nested']


@pytest.mark.parametrize(('encoding', 'declaration'), [('utf-8-sig', 'utf-8'), ('latin-1', 'latin-1')])
def test_review29_27_inventory_uses_python_source_encoding(tmp_path, encoding, declaration):
    path = tmp_path / 'example.py'
    source = f'# coding: {declaration}\ndef work():\n    return "café"\n'.encode(encoding)
    path.write_bytes(source)
    record = {'executed_lines': [3], 'missing_lines': [], 'start_line': 2,
              'summary': {'covered_lines': 1, 'missing_lines': 0, 'num_statements': 1, 'percent_covered': 100}}
    entry = {'source_sha256': sha256(source).hexdigest(), 'executed_lines': [2, 3], 'missing_lines': [],
             'functions': {'work': record, '': {'executed_lines': [2], 'missing_lines': []}}}
    report = {'files': {'example.py': entry}}
    assert check_report(tmp_path, ['.'], report) == (1, [])
    record.update(executed_lines=[], missing_lines=[3])
    entry.update(executed_lines=[2], missing_lines=[3])
    record['summary'].update(covered_lines=0, missing_lines=1, percent_covered=0)
    assert 'require 80' in check_report(tmp_path, ['.'], report)[1][0]


@pytest.mark.parametrize('source', [b'\xef\xbb\xbf# coding: latin-1\n', b'# coding: unknown-charset\n', b'# coding: utf-8\n\xff'])
def test_review29_27_invalid_encodings_report_the_file(evidence, source):
    root, _, _ = evidence
    (root / 'code/bad.py').write_bytes(source)
    count, failures = check(evidence)
    assert count == 1
    assert len(failures) == 1
    assert failures[0].startswith('code/bad.py:')


def test_build008_anonymous_callback_rejected(tmp_path):
    (tmp_path / 'bad.py').write_text('callback = lambda value: value\n')
    assert 'named function' in check_report(tmp_path, ['.'], {})[1][0]


def test_test001_cli(evidence, capsys):
    root, report, _ = evidence
    path = root / 'coverage.json'
    path.write_text(json.dumps(report))
    args = [str(path), '--root', str(root), '--directory', 'code']
    subprocess.run([sys.executable, "-m", "articulous.coverage_gate", *args], check=True)
    assert main(args) == 0
    assert '1 maintained' in capsys.readouterr().out
    path.write_text('{}')
    with pytest.raises(SystemExit, match='missing native'):
        main(args)


def test_test001_boolean_summary_is_not_native_evidence(evidence):
    evidence[2]['summary']['missing_lines'] = False
    assert check(evidence)[1]


def test_test001_projection_default_has_native_function_counters():
    from articulous.filesystem import TempWorkspace
    from articulous.pipeline import StreamProjection, SECTION_NAMES, SitemapSink, SearchSink
    with TempWorkspace() as workspace:
        projection = StreamProjection(SitemapSink(workspace), SearchSink(workspace), [], 0)
        assert projection.sections == frozenset(SECTION_NAMES)


@pytest.mark.parametrize('start', [True, 1.0, None, '1', [], -1])
def test_cov001_native_source_position_requires_integer(evidence, start):
    evidence[2]['start_line'] = start
    assert check(evidence)[1], 'COV-001: a native source position must be an actual integer'


def test_matrix06_configured_tracer_observes_exception_only_cleanup_exit(tmp_path):
    from pathlib import Path
    from test_coverage_name_collisions import native_report

    source = """def finish(retain):
    try:
        if retain:
            raise RuntimeError
    finally:
        if not retain:
            cleaned.append(True)
cleaned = []
finish(False)
try:
    finish(True)
except RuntimeError:
    pass
assert cleaned == [True]
"""
    config = Path(__file__).resolve().parents[1] / 'pyproject.toml'
    _, entry = native_report(tmp_path, source, config)
    function = entry['functions']['finish']
    assert function['missing_branches'] == []
    assert [6, -1] in function['executed_branches']


def test_review30_116_requires_digests_even_without_named_functions(tmp_path):
    package = tmp_path / 'articulous'
    package.mkdir()
    (package / '__main__.py').write_text('raise SystemExit(0)\n')
    modules = {'articulous/empty.py': b'', 'articulous/constants.py': b'VALUE = 1\n'}
    for name, source in modules.items():
        (tmp_path / name).write_bytes(source)
    count, errors = check_report(tmp_path, ['articulous'], {})
    assert count == 0
    assert errors == [f'{name}: missing or stale source digest' for name in sorted(modules)]
    report = {'files': {name: {'source_sha256': sha256(source).hexdigest(), 'missing_lines': [],
                               'executed_lines': [1] if source else []} for name, source in modules.items()}}
    assert check_report(tmp_path, ['articulous'], report) == (
        0, ['articulous/constants.py: missing native counters for module code'])
    report['files']['articulous/constants.py']['functions'] = {'': {'executed_lines': [1], 'missing_lines': []}}
    assert check_report(tmp_path, ['articulous'], report) == (0, [])


def test_review30_117_reports_empty_directory_beside_populated_selection(evidence):
    root, report, _ = evidence
    (root / 'empty').mkdir()
    assert check_report(root, ['code', 'empty'], report) == (1, ['Empty coverage source directory: empty'])


@pytest.mark.parametrize('scope', ['file', 'function'])
def test_review31_034_file_and_function_lines_must_agree(evidence, scope):
    _, report, record = evidence
    entry = report['files']['code/example.py']
    contradicted = entry if scope == 'file' else record
    move_line(contradicted, 2, 'executed_lines', 'missing_lines')
    if scope == 'function':
        record['summary'].update(percent_covered=80, covered_lines=4, missing_lines=1)
    count, failures = check(evidence)
    assert count == 1
    assert failures == ['code/example.py: native lines for work disagree with the file']
    move_line(contradicted, 2, 'missing_lines', 'executed_lines')
    record['summary'].update(percent_covered=100, covered_lines=5, missing_lines=0)
    assert check(evidence) == (1, [])


@pytest.mark.parametrize('module', [([], [1]), ([1, 2], []), ([], [])])
def test_review31_034_module_region_must_agree_with_the_file(evidence, module):
    entry = evidence[1]['files']['code/example.py']
    entry['functions'][''] = {'executed_lines': [1], 'missing_lines': []}
    assert check(evidence) == (1, [])
    entry['functions'][''] = dict(zip(('executed_lines', 'missing_lines'), module))
    assert check(evidence)[1] == ['code/example.py: native lines for module code disagree with the file']


@pytest.mark.parametrize('field', ['executed_lines', 'missing_lines'])
@pytest.mark.parametrize('invalid', [None, '1', [True], [0], [-1], [1.5], [1, 1], [9999]])
def test_review31_034_invalid_file_lines_are_rejected(evidence, field, invalid):
    entry = evidence[1]['files']['code/example.py']
    entry[field] = invalid
    assert check(evidence)[1][0].startswith('code/example.py: ')
    del entry[field]
    assert check(evidence)[1] == [f'code/example.py: invalid or missing native {field}']


def test_review31_034_seeded_file_line_partitions(evidence):
    randomizer = random.Random(31034)
    entry = evidence[1]['files']['code/example.py']
    for _ in range(64):
        executed = [line for line in range(1, 7) if randomizer.random() < 0.8]
        missing = [line for line in range(-1, 9) if line not in executed and randomizer.random() < 0.8]
        entry.update(executed_lines=executed, missing_lines=missing)
        entry['functions'][''] = {'executed_lines': sorted({1}.intersection(executed)),
                                  'missing_lines': sorted({1}.intersection(missing))}
        accepted = set(range(2, 7)) <= set(executed) and sorted(executed + missing) == list(range(1, 7))
        assert (check(evidence)[1] == []) is accepted
    entry.update(executed_lines=[2, 3, 4, 5, 6], missing_lines=[1])
    entry['functions'][''] = {'executed_lines': [], 'missing_lines': [1]}
    assert check(evidence) == (1, [])


def test_coverage_configuration_reused_only_within_one_report(evidence, monkeypatch):
    from unittest.mock import Mock

    root, report, _ = evidence
    factory = Mock(wraps=Coverage)
    monkeypatch.setattr('articulous.coverage_gate.Coverage', factory)
    for index in range(12):
        name = f'code/other{index}.py'
        (root / name).write_text(SOURCE)
        report['files'][name] = report['files']['code/example.py']
    for invocation in (1, 2):
        assert check(evidence) == (13, [])
        assert factory.call_count == invocation


@pytest.mark.parametrize('disabled', ['no_cov', 'collectonly', 'no_json', None])
def test_digest_snapshot_only_for_json_coverage(monkeypatch, disabled):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import conftest

    options = {'cov_report': {} if disabled == 'no_json' else {'json': 'coverage.json'}, disabled: True}
    config = SimpleNamespace(stash={}, getoption=Mock(side_effect=lambda name, default: options.get(name, default)))
    entries = Mock(return_value=[])
    monkeypatch.setattr(conftest, 'tree_entries', entries)
    conftest.pytest_sessionstart(SimpleNamespace(config=config))
    assert entries.call_count == int(disabled is None)
    assert (conftest.SOURCE_DIGESTS in config.stash) == (disabled is None)


def test_digest_snapshot_traverses_python_named_directories(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import conftest

    nested = tmp_path / 'articulous' / 'examples.py'
    nested.mkdir(parents=True)
    source = nested / 'example.py'
    source.write_bytes(b'pass\n')
    (nested / 'notes.txt').touch()
    options = {'cov_report': {'json': 'coverage.json'}}
    config = SimpleNamespace(stash={}, getoption=Mock(side_effect=lambda name, default: options.get(name, default)))
    monkeypatch.setattr(conftest, 'PROJECT_ROOT', tmp_path)
    conftest.pytest_sessionstart(SimpleNamespace(config=config))
    assert config.stash[conftest.SOURCE_DIGESTS] == {source: sha256(source.read_bytes()).hexdigest()}


@pytest.mark.parametrize('selection', [['code', 'code'], ['.', 'code'], ['code', '.']])
def test_overlapping_coverage_selections(evidence, selection):
    root, report, _ = evidence
    (root / 'empty').mkdir()
    assert check_report(root, selection, report) == (1, [])
    assert check_report(root, [*selection, 'empty', 'absent'], report) == (
        1, ['Empty coverage source directory: empty', 'Missing coverage source directory: absent'])


def test_required_module_region(evidence):
    del evidence[1]['files']['code/example.py']['functions']['']
    assert check(evidence) == (1, ['code/example.py: missing native counters for module code'])


def test_each_coverage_counter_pair_read_once(evidence, monkeypatch):
    from unittest.mock import Mock
    from articulous import coverage_gate

    counters = Mock(wraps=coverage_gate.line_counters)
    monkeypatch.setattr(coverage_gate, 'line_counters', counters)
    assert check(evidence) == (1, [])
    assert counters.call_count == 6


def test_shared_python_inventory_keeps_coverage_lambda_policy():
    tree = ast.parse('class A:\n @decorator\n async def work(self, x=value()):\n  class B:\n   def nested(self): pass')
    assert inventory(tree) == ['A.work', 'A.work.B.nested']
    with pytest.raises(ValueError, match='named function'):
        inventory(ast.parse('def f(x=lambda: 0): pass'))


def test_malformed_coverage_records_keep_checking_live_neighbors(evidence):
    root, report, _ = evidence
    (root / 'code/other.py').write_text(SOURCE)
    key = 'code/example.py'
    report['files']['code/other.py'] = report['files'][key]
    rng = random.Random(30123)
    for invalid in (None, [], False, 'bad', 0, *[rng.randint(-128, 128) for _ in range(10)]):
        for depth in range(7):
            damaged = deepcopy({'report': report})
            damaged['report']['files'][key] = deepcopy(report['files'][key])
            chain = ['report', 'files', key, 'functions', 'work', 'summary']
            if depth == 6:
                chain[-2:] = ['']
                depth = 4
            parent = damaged
            for field in chain[:depth]:
                parent = parent[field]
            parent[chain[depth]] = invalid
            _, failures = check_report(root, ['code'], damaged['report'])
            assert failures[0].startswith(key + ':')
            assert len(failures) == (2 if depth < 2 else 1)
    assert check(evidence) == (2, [])


def test_branch_partitions_match_summary_on_every_region(evidence):
    from articulous.coverage_gate import _check_branches
    _, report, record = evidence
    entry = report['files']['code/example.py']
    rng = random.Random(30124)
    for region in (entry, record, entry['functions']['']):
        summary = region.setdefault('summary', {})
        region.update(executed_branches=[[2, 3]], missing_branches=[[2, -1]])
        summary.update(num_branches=2, covered_branches=1, missing_branches=1, percent_covered=100 * 6 / 7)
        _check_branches(region, summary)
        for bad in (None, [[]], [[2, 3]], [[0, 3]], [[2, True]], [[2, -1]] * 2, [[2, 1, 4]]):
            region['missing_branches'] = bad
            with pytest.raises(ValueError, match='branch'):
                _check_branches(region, summary)
        region['missing_branches'] = [[2, -1]]
        for number in (True, 1.0, -1, 0, *[rng.randint(2, 500) for _ in range(10)]):
            summary['missing_branches'] = number
            with pytest.raises(ValueError, match='branch'):
                _check_branches(region, summary)
        summary['missing_branches'] = 1
        _check_branches(region, summary)


def test_coverage_selection_containment(evidence):
    root, report, _ = evidence
    (root / 'external').symlink_to(root.parent, target_is_directory=True)
    for outside in (root.parent, '../', 'external', 'code/../external', '../' * 40):
        count, errors = check_report(root, [outside, 'code'], report)
        assert count == 1
        assert errors == [f'Coverage source outside root: {outside}']
    assert check_report(root, ['./code', 'code/../code', root / 'code'], report) == (1, [])
    assert check_report(root, ['code/missing'], report) == (0, ['Missing coverage source directory: code/missing'])


def test_stale_coverage_only_in_selected_sources(evidence):
    root, report, _ = evidence
    files = report['files']
    for path in ('articulous/__main__.py', 'code-shadow/gone.py', 'code/gone.txt'):
        files[path] = {}
    assert check(evidence) == (1, [])
    del files['code-shadow/gone.py']
    assert check_report(root, ['.'], report) == (1, [])
    for depth in (0, 1, 2, 8, 63):
        name = 'code/' + 'nested/' * depth + 'gone.py'
        files[name] = {}
        assert check(evidence) == (1, [f'{name}: stale coverage source'])
        del files[name]


def test_fuzz_source_and_region_branch_agreement(evidence):
    root, report, record = evidence
    source = SOURCE.replace('x = 1', 'if TrueValue:').replace('    y', '        y').replace('    z', '        z').replace('    q', '        q').replace('    return', '        return')
    (root / 'code/example.py').write_text(source)
    entry = report['files']['code/example.py']
    entry['source_sha256'] = sha256(source.encode()).hexdigest()
    for region in (entry, record):
        region.update(executed_branches=[[2, 3]], missing_branches=[[2, -1]])
        count = len(region['executed_lines'])
        region.setdefault('summary', {}).update(num_branches=2, covered_branches=1, missing_branches=1,
                                                percent_covered=100 * (count + 1) / (count + 2),
                                                covered_lines=count, missing_lines=0, num_statements=count)
    entry['functions'][''].update(executed_branches=[], missing_branches=[],
                                   summary=dict(num_branches=0, covered_branches=0, missing_branches=0,
                                                percent_covered=100, covered_lines=1, missing_lines=0, num_statements=1))
    assert check(evidence) == (1, [])
    rng = random.Random(35091)
    for value in [0, -2, *[rng.randrange(7, 100000) for _ in range(16)]]:
        entry['missing_branches'] = [[2, value]]
        assert 'branch' in check(evidence)[1][0]
    entry['missing_branches'] = [[2, -1]]
    record.update(executed_branches=[[2, -1]], missing_branches=[[2, 3]])
    assert 'disagree with the file' in check(evidence)[1][0]


def test_fuzz_module_and_file_line_summaries(evidence):
    entry = evidence[1]['files']['code/example.py']
    module = entry['functions']['']
    rng = random.Random(35092)
    for region in (entry, module):
        move_line(region, 1, 'executed_lines', 'missing_lines')
        size = len(region['executed_lines']) + 1
        region['summary'] = dict(num_statements=size, covered_lines=size - 1, missing_lines=1,
                                 percent_covered=100 * (size - 1) / size)
    assert check(evidence) == (1, [])
    for region in (entry, module):
        for key, value in region['summary'].copy().items():
            region['summary'][key] = value + rng.randrange(1, 21)
            assert 'summary' in check(evidence)[1][0]
            region['summary'][key] = value


@pytest.mark.parametrize('count, issue', [(0, 'mismatch'), (2, 'duplicate')])
def test_native_region_mismatch_is_local(evidence, count, issue, monkeypatch):
    root, report, _ = evidence
    (root / 'code/other.py').write_text(SOURCE)
    report['files']['code/other.py'] = report['files']['code/example.py']
    original = PythonFileReporter.code_regions

    def altered(reporter):
        regions = list(original(reporter))
        return regions * count if reporter.filename.endswith('example.py') else regions

    monkeypatch.setattr(PythonFileReporter, 'code_regions', altered)
    measured, failures = check(evidence)
    assert measured == 1
    assert len(failures) == 1 and issue in failures[0] and 'work' in failures[0]


def test_fuzz_empty_directory_selection(evidence):
    root, report, _ = evidence
    rng = random.Random(35094)
    for count in (0, 1, *[rng.randrange(5) for _ in range(10)]):
        measured, failures = check_report(root, iter(['code'] * count), report)
        assert bool(failures) == (count == 0)
        assert measured == min(1, count)


def test_fuzz_unbounded_coverage_percentages(evidence):
    root, report, record = evidence
    (root / 'code/other.py').write_text(SOURCE)
    report['files']['code/other.py'] = deepcopy(report['files']['code/example.py'])
    rng = random.Random(35126)
    for value in [101, -1, *[10 ** rng.randrange(310, 1200) for _ in range(12)]]:
        record['summary']['percent_covered'] = value
        measured, failures = check(evidence)
        assert measured == 2 and len(failures) == 1
        assert failures[0].startswith('code/example.py:work:')
