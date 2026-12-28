"""Optional native per-function coverage validation; source is the independent oracle."""
import argparse
import ast
import json
import math
from hashlib import sha256
from pathlib import Path

from coverage import Coverage
from coverage.python import PythonFileReporter

from .json_objects import unique_object
from .python_definitions import definitions
from .tree_entries import tree_entries


def inventory(node, prefix=''):
    names = []
    for name, child in definitions(node, prefix):
        if isinstance(child, ast.Lambda):
            raise ValueError('Use a named function so coverage can measure it individually')
        names.append(name)
    return names


def _object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'Invalid coverage {label}, expected an object')
    return value


def _files(report):
    return _object(_object(report, 'report').get('files', {}), 'files')


def line_counters(function, field):
    counters = function.get(field)
    if not isinstance(counters, list):
        raise ValueError('invalid or missing native ' + field)
    if any(type(line) is not int or line < 1 for line in counters):
        raise ValueError('invalid or missing native ' + field)
    unique = set(counters)
    if len(counters) != len(unique):
        raise ValueError('inconsistent native counters or summary')
    return unique


def check_function(function, region, expected):
    _object(function, 'function')
    executed = partition(function, expected)
    if executed is None:
        raise ValueError('inconsistent native counters or summary')
    if type(function.get('start_line')) is not int or function['start_line'] != region.start:
        raise ValueError('inconsistent native counters or summary')
    _check_line_summary(function, executed, expected)
    if expected and len(executed) / len(expected) < 0.8:
        raise ValueError(f'{100 * len(executed) / len(expected):g}% executable lines; require 80–100%')
    return executed


def _check_line_summary(function, executed, expected):
    summary = _object(function.get('summary', {}), 'summary')
    counts = (summary.get('covered_lines'), summary.get('missing_lines'), summary.get('num_statements'))
    if any(type(value) is not int for value in counts):
        raise ValueError('inconsistent native counters or summary')
    if counts != (len(executed), len(expected) - len(executed), len(expected)):
        raise ValueError('inconsistent native counters or summary')
    check_summary_percentages(summary, len(executed), len(expected))


def _arcs(record, key):
    values = record.get(key)
    if not isinstance(values, list):
        raise ValueError('invalid native ' + key)
    arcs = set()
    for pair in values:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int or not n for n in pair):
            raise ValueError('invalid native ' + key)
        arcs.add(tuple(pair))
    if len(arcs) != len(values):
        raise ValueError('duplicate native ' + key)
    return arcs


def _check_branches(record, summary):
    if not any(key in record for key in ('executed_branches', 'missing_branches')) and not any(
            key in summary for key in ('num_branches', 'covered_branches', 'missing_branches')):
        return
    executed = _arcs(record, 'executed_branches')
    missing = _arcs(record, 'missing_branches')
    totals = (summary.get('covered_branches'), summary.get('missing_branches'), summary.get('num_branches'))
    if executed & missing or any(type(n) is not int for n in totals):
        raise ValueError('inconsistent native branch counters')
    if totals != (len(executed), len(missing), len(executed) + len(missing)):
        raise ValueError('inconsistent native branch summary')


def check_summary_percentages(summary, covered, total):
    branches = summary.get('num_branches', 0)
    taken = summary.get('covered_branches', 0)
    if type(branches) is not int or type(taken) is not int or not 0 <= taken <= branches:
        raise ValueError('inconsistent native branch summary')
    check_percent(summary.get('percent_covered'), covered + taken, total + branches)
    if 'percent_statements_covered' in summary:
        check_percent(summary['percent_statements_covered'], covered, total)


def check_percent(percent, executed, expected):
    actual = 100 * executed / expected if expected else 100
    if type(percent) not in (int, float) or not 0 <= percent <= 100 or not math.isclose(percent, actual, abs_tol=1e-8):
        raise ValueError('inconsistent native counters or summary')


def partition(counters, expected):
    _check_branches(counters, _object(counters.get('summary', {}), 'summary'))
    executed = line_counters(counters, 'executed_lines')
    missing = line_counters(counters, 'missing_lines')
    return executed if not executed & missing and executed | missing == expected else None


def _check_optional_summary(record, executed, expected):
    if 'summary' in record:
        _check_line_summary(record, executed, expected)


def check_file_lines(record, lines, statements, covered):
    executed = partition(record, statements)
    if executed is None:
        raise ValueError('inconsistent native file lines')
    functions = record.get('functions', {})
    if lines[''] and '' not in functions:
        raise ValueError('missing native counters for module code')
    if '' in functions and partition(_object(functions[''], 'module'), lines['']) != executed & lines['']:
        raise ValueError('native lines for module code disagree with the file')
    _check_optional_summary(record, executed, statements)
    _check_optional_summary(functions.get('', {}), executed & lines[''], lines[''])
    for name in sorted(covered):
        if covered[name] != executed & lines[name]:
            raise ValueError(f'native lines for {name} disagree with the file')


def _source_branches(reporter):
    exits = reporter.exit_counts()
    excluded = reporter.excluded_lines()
    return {(start, end) for start, end in reporter.arcs()
            if exits.get(start, 0) > 1 and end not in excluded}


def _region_branches(region, starts, taken, key):
    expected = {arc for line in starts for arc in taken.get(line, ())}
    return _arcs(region, key) == expected


def _check_region_branches(functions, lines, executed, missing):
    taken, skipped = {}, {}
    for index, arcs in ((taken, executed), (skipped, missing)):
        for arc in arcs:
            index.setdefault(arc[0], []).append(arc)
    for name, region in functions.items():
        starts = lines[name]
        if not _region_branches(region, starts, taken, 'executed_branches'):
            raise ValueError(f'native executed branches for {name or "module"} disagree with the file')
        if not _region_branches(region, starts, skipped, 'missing_branches'):
            raise ValueError(f'native missing branches for {name or "module"} disagree with the file')


def _check_source_branches(reporter, record, functions, lines):
    if 'executed_branches' not in record:
        if any('executed_branches' in region for region in functions.values()):
            raise ValueError('missing native file branches')
        return
    executed = _arcs(record, 'executed_branches')
    missing = _arcs(record, 'missing_branches')
    if executed | missing != _source_branches(reporter):
        raise ValueError('native branch arcs disagree with source')
    _check_region_branches(functions, lines, executed, missing)


def _function_names(source, filename):
    names = inventory(ast.parse(source, filename=filename))
    if len(names) != len(set(names)):
        raise ValueError('Ambiguous callable names; native counters cannot distinguish definitions')
    return names


def _check_functions(filename, names, functions, regions, lines):
    covered = {}
    failures = []
    for name in names:
        if name not in functions:
            failures.append(f'{filename}:{name}: missing native counters')
            continue
        try:
            covered[name] = check_function(functions[name], regions[name], lines[name])
        except ValueError as error:
            failures.append(f'{filename}:{name}: {error}')
    unexpected = set(functions) - set(names) - {''}
    if unexpected:
        failures.append(f'{filename}: stale function counters: {sorted(unexpected)}')
    return covered, failures


def _function_regions(reporter, names):
    regions = {}
    for region in reporter.code_regions():
        if region.kind != 'function':
            continue
        if region.name in regions:
            raise ValueError(f'duplicate native region: {region.name}')
        regions[region.name] = region
    mismatch = set(names) ^ regions.keys()
    if mismatch:
        raise ValueError(f'native region mismatch: {sorted(mismatch)}')
    return regions


def check_file(path, root, report, *, coverage=None):
    filename = path.relative_to(root).as_posix()
    source = path.read_bytes()
    names = _function_names(source, filename)
    reporter = PythonFileReporter(str(path), coverage if coverage is not None else Coverage())
    statements = reporter.lines()
    regions = _function_regions(reporter, names)
    record = _object(_files(report).get(filename, {}), 'file record')
    functions = _object(record.get('functions', {}), 'functions')
    lines = {name: statements & region.lines for name, region in regions.items()}
    lines[''] = statements.difference(*lines.values())
    covered, failures = _check_functions(filename, names, functions, regions, lines)
    if record.get('source_sha256') != sha256(source).hexdigest():
        failures.append(f'{filename}: missing or stale source digest')
    else:
        failures.extend(file_line_failures(filename, record, lines, statements, covered))
    if not failures:
        _check_source_branches(reporter, record, functions, lines)
    return len(names), failures


def file_line_failures(filename, record, lines, statements, covered):
    try:
        check_file_lines(record, lines, statements, covered)
    except ValueError as error:
        return [f'{filename}: {error}']
    return []


def _coverage_sources(root, directory):
    return sorted(path for path in tree_entries(directory)
                  if path.suffix == '.py' and path.is_file()
                  and path.relative_to(root).as_posix() != 'articulous/__main__.py')


def _selected_sources(root, directories, failures, report):
    selected, seen = set(), set()
    for directory in directories:
        source = (root / directory).resolve()
        if not source.is_relative_to(root):
            failures.append(f'Coverage source outside root: {directory}')
            continue
        if not source.is_dir():
            failures.append(f'Missing coverage source directory: {directory}')
            continue
        selected.add(source)
        paths = _coverage_sources(root, source)
        if not paths:
            failures.append(f'Empty coverage source directory: {directory}')
        for path in paths:
            if path not in seen:
                seen.add(path)
                yield path
    try:
        files = _files(report)
    except ValueError:
        return
    failures.extend(_stale_files(root, files, selected, seen))


def _stale_files(root, files, selected, seen):
    for name in sorted(files):
        path = root / name
        if path.suffix != '.py' or name == 'articulous/__main__.py' or path in seen:
            continue
        if any(parent in selected for parent in path.parents):
            yield f'{name}: stale coverage source'


def check_report(root: Path, directories, report):
    """Borrow source/report for this call; retain only bounded scalar diagnostics."""
    failures = []
    count = 0
    directories = tuple(directories)
    if not directories:
        return 0, ['Select at least one coverage source directory']
    coverage = Coverage()
    root = root.resolve()
    for path in _selected_sources(root, directories, failures, report):
        try:
            measured, errors = check_file(path, root, report, coverage=coverage)
        except (SyntaxError, ValueError) as error:
            failures.append(f'{path.relative_to(root)}: {error}')
            continue
        count += measured
        failures.extend(errors)
    return count, failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--directory', action='append', required=True)
    args = parser.parse_args(argv)
    try:
        report = json.loads(args.report.read_text(), object_pairs_hook=unique_object)
    except ValueError as error:
        raise SystemExit(f'{args.report}: {error}') from error
    count, failures = check_report(args.root, args.directory, report)
    if failures:
        raise SystemExit('\n'.join(failures))
    print(f'{count} maintained Python functions: all have native counters and at least 80% executable-line coverage')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
