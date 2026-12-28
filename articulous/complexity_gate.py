"""Optional offline complexity measurement and source-bound evidence acceptance."""
import argparse
import ast
import json
from hashlib import sha256
from collections import Counter
from pathlib import Path

from . import complexity_native as native
from . import complexity_xslt as xslt
from .complexity_contracts import (
    AGGREGATE_SCHEMA, MAX_EVIDENCE_BYTES,
    decode_function, evidence_context, integral_counts, is_source_file,
    require_aggregate, require_digest, require_relative, source_records, valid_component_version,
)
from .complexity_python import BASELINE, CALIBRATIONS, ast_identity, digest, indexed_functions, projection
from .filesystem import atomic_output, file_generation
from .json_objects import unique_object
from .tree_entries import tree_entries

EVIDENCE = 'reviews/complexity/functions.json'
BASELINE_FILE = 'reviews/complexity/baseline.json'
PRISM = 'articulous/theme_assets/third_party/prism/manifest.json'
JS_CALIBRATION = 'tests/fixtures/complexity/calibration.js'
JS_EXPECTED = (("Function 'straight'", 1), ("Function 'choices'", 4), ("Function 'outer'", 1),
               ("Function 'inner'", 2), ('Arrow function', 2), ("Method 'show'", 1),
               ("Method 'restore'", 1), ("Function 'optional'", 4), ("Function 'boundary'", 9),
               ('Class field initializer', 2), ('Class field initializer', 1),
               ("Method 'factory'", 2), ('Class static block', 2))


def source_paths(root):
    paths = {path for path in root.iterdir() if is_source_file(path, ('.py',))}
    for directory in ('articulous', 'tests'):
        paths.update(path for path in tree_entries(root / directory) if is_source_file(path, ('.py', '.js', '.mjs')))
    return sorted(path.relative_to(root).as_posix() for path in paths)


def upstream_files(root):
    manifest = json.loads((root / PRISM).read_text())
    result = {}
    for name, expected in manifest['upstream_unmodified'].items():
        path = 'articulous/theme_assets/' + name
        if not name.endswith('.js'):
            continue
        require_relative(path)
        require_digest(expected)
        if digest((root / path).read_bytes()) != expected:
            raise ValueError('Upstream dependency source changed: ' + path)
        result[path] = expected
    return result


def load_json(path):
    with path.open('rb') as source:
        payload = source.read(MAX_EVIDENCE_BYTES + 1)
    _check_evidence_capacity(len(payload))
    return json.loads(payload, object_pairs_hook=unique_object)


def _check_evidence_capacity(size):
    if size > MAX_EVIDENCE_BYTES:
        raise ValueError('Complexity evidence capacity exceeded')


def write_report(path, report):
    encoder = json.JSONEncoder(indent=2, sort_keys=True, ensure_ascii=True)
    size = 1
    fingerprint = sha256()
    with atomic_output(path) as staged, staged.open('wb') as stream:
        for chunk in encoder.iterencode(report):
            size += len(chunk)
            _check_evidence_capacity(size)
            data = chunk.encode('ascii')
            fingerprint.update(data)
            stream.write(data)
        stream.write(b'\n')
        fingerprint.update(b'\n')
    return fingerprint.digest()


def baseline_data(root):
    result = load_json(root / BASELINE_FILE)
    if result['revision'] != BASELINE:
        raise ValueError('Complexity policy baseline changed')
    for path, functions in result['functions'].items():
        require_relative(path)
        for value in functions.values():
            require_digest(value)
    return result['functions']


def python_identities(content):
    identities = {}
    for node, row in indexed_functions(content):
        name = row['name']
        if name in identities:
            raise ValueError('Ambiguous Python function name: ' + name)
        identities[name] = dict(row, projection_sha256=digest(ast_identity(ast.parse(projection(node))).encode()))
    return identities


def check_python_function(row, identities):
    wanted = identities.get(row.name)
    if wanted is None:
        raise ValueError('Unexpected Python function measurement: ' + row.name)
    actual = {key: getattr(row, key) for key in wanted}
    if actual != wanted:
        raise ValueError('Python function identity or boundary changed: ' + row.name)


def unique_functions(values):
    if not isinstance(values, list):
        raise ValueError('Expected functions array')
    rows = [decode_function(value) for value in values]
    keys = [(row.name, row.line, row.column, row.end_line, row.end_column) for row in rows]
    if len(keys) != len(set(keys)):
        raise ValueError('Duplicate complexity function boundary')
    return rows


def javascript_region_identity(region, encoded):
    node = region['node']
    fingerprint = digest(encoded[2 * node['start']:2 * node['end']].decode('utf-16-le').encode())
    start, end = node['loc']['start'], node['loc']['end']
    return (region['kind'], start['line'], start['column'], end['line'], end['column'],
            fingerprint, fingerprint)


def javascript_record_identity(row):
    return (native.diagnostic_kind(row.name), row.line, row.column, row.end_line, row.end_column,
            row.body_sha256, row.projection_sha256)


def check_javascript_functions(rows, content, tree):
    if not isinstance(tree, dict) or tree.get('type') != 'Program':
        raise ValueError('Missing independent JavaScript function inventory')
    source = content.decode() if isinstance(content, bytes) else content
    encoded = source.encode('utf-16-le')
    expected = Counter(javascript_region_identity(region, encoded) for region in native.function_regions(tree))
    actual = Counter(map(javascript_record_identity, rows))
    if actual != expected:
        raise ValueError('JavaScript function inventory or identity changed')


def check_functions(entry, baseline, content, *, tree=None):
    rows = unique_functions(entry['functions'])
    if entry['language'] == 'javascript':
        check_javascript_functions(rows, content, tree)
    identities = python_identities(content) if entry['language'] == 'python' else None
    for row in rows:
        if identities is not None:
            check_python_function(row, identities)
        if row.complexity > 9 and baseline.get(row.name) != row.body_sha256:
            raise ValueError(f'{entry["path"]}:{row.name}: complexity {row.complexity} exceeds 9')
    if identities is not None and len(rows) != len(identities):
        raise ValueError('Missing Python function measurements')
    return len(rows)


def _inventory_tree(path, content, fingerprint, inventories):
    if inventories is None:
        tree = native.javascript_tree(path)
        unchanged = path.read_bytes() == content
    else:
        measured, tree = inventories[path]
        unchanged = measured == fingerprint
    if not unchanged:
        raise ValueError('JavaScript source changed during inventory check')
    return tree


def check_file(root, entry, baseline, *, inventories=None):
    name = entry['path']
    require_relative(name)
    require_digest(entry['sha256'])
    expected_language = 'python' if name.endswith('.py') else 'javascript'
    if entry['language'] != expected_language:
        raise ValueError('Complexity source language changed')
    content = (root / name).read_bytes()
    fingerprint = digest(content)
    if fingerprint != entry['sha256']:
        raise ValueError('Stale complexity source: ' + name)
    tree = None
    if expected_language == 'javascript':
        tree = _inventory_tree(root / name, content, fingerprint, inventories)
    return check_functions(entry, baseline.get(name, {}), content, tree=tree)


def _valid_version(value):
    return isinstance(value, str) and bool(value.strip())


def check_python_calibration(python):
    if not isinstance(python, dict) or python.get('analyzer') != 'Lizard' or not _valid_version(python.get('version')):
        raise ValueError('Missing Python analyzer provenance')
    _check_python_calibration_rows(python.get('calibration'))
    adapter = python.get('adapter_sha256')
    require_digest(adapter)
    if adapter != native.python_adapter_digest():
        raise ValueError('Python analyzer adapter provenance mismatch')


def _valid_python_probe(row):
    return (isinstance(row, dict) and integral_counts(row.get('expected'))
            and integral_counts(row.get('actual')) and row['expected'] == row['actual'])


def _check_python_calibration_rows(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError('Missing Python analyzer calibration')
    if not all(map(_valid_python_probe, rows)):
        raise ValueError('Failed Python analyzer calibration')
    expected = [{'name': name, 'source': source, 'expected': values, 'actual': values}
                for name, source, values in CALIBRATIONS]
    if rows != expected:
        raise ValueError('Incomplete Python analyzer calibration')


def _check_javascript_provenance(root, js):
    if not isinstance(js, dict) or js.get('analyzer') != 'ESLint' or not _valid_version(js.get('version')) or js.get('parser') != 'Acorn':
        raise ValueError('Missing JavaScript analyzer provenance')
    if not _valid_version(js.get('parser_version')):
        raise ValueError('Missing JavaScript parser provenance')
    rule = js.get('rule_sha256')
    parser = js.get('parser_sha256')
    require_digest(rule)
    require_digest(parser)
    if (js['parser_version'], parser) != native.active_javascript_parser():
        raise ValueError('JavaScript parser provenance mismatch')
    _check_local_eslint(root, js)


def _check_local_eslint(root, js):
    eslint = root / 'node_modules/eslint'
    package = eslint / 'package.json'
    if package.is_file():
        version = json.loads(package.read_bytes())['version']
        compiler = digest((eslint / 'lib/rules/complexity.js').read_bytes())
        if (js['version'], js['rule_sha256']) != (version, compiler):
            raise ValueError('JavaScript analyzer rule provenance mismatch')


def check_javascript_calibration(root, report):
    _check_javascript_provenance(root, report['analyzers']['javascript'])
    with evidence_context(JS_CALIBRATION):
        actual = [(row['name'], row['complexity']) for entry in report['files']
                  if entry['path'] == JS_CALIBRATION for row in entry['functions']]
        if sorted(actual) != sorted(JS_EXPECTED):
            raise ValueError('Failed JavaScript analyzer calibration')


def check_report(root, report):
    with evidence_context('Python/JavaScript'):
        return _check_report(root, report)


def _check_report(root, report):
    if not valid_component_version(report) or report['baseline'] != BASELINE:
        raise ValueError('Invalid complexity evidence version or baseline')
    source_records(report)
    if not isinstance(report.get('analyzers'), dict):
        raise ValueError('Expected analyzers object')
    check_python_calibration(report['analyzers']['python'])
    check_javascript_calibration(root, report)
    baseline = baseline_data(root)
    upstream = upstream_files(root)
    if report['upstream'] != upstream:
        raise ValueError('Upstream source inventory changed')
    paths = [entry['path'] for entry in report['files']]
    if len(paths) != len(set(paths)) or set(paths) | set(upstream) != set(source_paths(root)):
        raise ValueError('Complexity source inventory changed')
    if set(paths) & set(upstream):
        raise ValueError('Upstream functions cannot replace maintained measurements')
    return _check_files(root, report['files'], baseline)


def _check_files(root, entries, baseline):
    javascript = {}
    total = 0
    for entry in entries:
        name = entry['path']
        if not name.endswith('.py'):
            require_relative(name)
            if digest((root / name).read_bytes()) != entry.get('sha256'):
                raise ValueError('Stale complexity source: ' + name)
            javascript[root / name] = entry
        else:
            with evidence_context(name):
                total += check_file(root, entry, baseline)
    return total + _check_javascript_files(root, javascript, baseline)


def _check_javascript_files(root, javascript, baseline):
    total = 0
    snapshots = {path: file_generation(path.stat()) for path in javascript}
    inventories = native.javascript_inventories(list(javascript))
    for expected, (path, inventory) in zip(javascript, inventories, strict=True):
        if path != expected:
            raise ValueError('JavaScript inventory path mismatch')
        entry = javascript[path]
        with evidence_context(entry['path']):
            total += check_file(root, entry, baseline, inventories={path: inventory})
    for path, entry in javascript.items():
        if snapshots[path] != file_generation(path.stat()):
            raise ValueError('Stale complexity source: ' + entry['path'])
    return total


def _measure_sources(root, python, eslint):
    upstream = upstream_files(root)
    paths = [name for name in source_paths(root) if name not in upstream]
    py = native.python_measurements(root, [name for name in paths if name.endswith('.py')], python)
    js = native.javascript_measurements(root, [name for name in paths if not name.endswith('.py')], eslint)
    files = [dict(entry, language='python') for entry in py.pop('files')]
    files.extend(dict(entry, language='javascript') for entry in js.pop('files'))
    return {'schema': 1, 'baseline': BASELINE, 'upstream': upstream, 'files': files,
            'analyzers': {'python': py, 'javascript': js}}


def measured_report(root, python, eslint):
    report = _measure_sources(root, python, eslint)
    check_report(root, report)
    return report


def measured_all(root, python, eslint):
    from .complexity_xpath import compile_xpath

    report = {'schema': AGGREGATE_SCHEMA,
              'python_javascript': _measure_sources(root, python, eslint),
              'xslt': xslt.measured_report(root, compile_xpath)}
    return report, check_all(root, report)


def check_all(root, report):
    require_aggregate(report)
    functions = check_report(root, report['python_javascript'])
    templates = xslt.check_report(root, report['xslt'])
    return functions, templates


def _verify_readback(root, path, fingerprint, report, baseline):
    with path.open('rb') as stream:
        payload = stream.read(MAX_EVIDENCE_BYTES + 1)
    _check_evidence_capacity(len(payload))
    if sha256(payload).digest() != fingerprint:
        raise ValueError('Published complexity evidence changed')
    if digest((root / BASELINE_FILE).read_bytes()) != baseline:
        raise ValueError('Complexity policy baseline changed')
    component = report['python_javascript']
    upstream = upstream_files(root)
    if upstream != component['upstream']:
        raise ValueError('Upstream source inventory changed')
    paths = {entry['path'] for entry in component['files']}
    if paths | upstream.keys() != set(source_paths(root)):
        raise ValueError('Complexity source inventory changed')
    for entry in component['files']:
        if digest((root / entry['path']).read_bytes()) != entry['sha256']:
            raise ValueError('Stale complexity source: ' + entry['path'])
    xslt.check_report(root, report['xslt'])


def _publish_measurements(root, path, python, eslint):
    baseline = digest((root / BASELINE_FILE).read_bytes())
    report, counts = measured_all(root, python, eslint)
    fingerprint = write_report(path, report)
    _verify_readback(root, path, fingerprint, report, baseline)
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('check', 'measure'))
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--report', type=Path, default=Path(EVIDENCE))
    parser.add_argument('--python-analyzer', default='/usr/bin/python3')
    parser.add_argument('--eslint', type=Path)
    args = parser.parse_args(argv)
    report_path = args.root / args.report
    if args.mode == 'measure':
        if args.eslint is None:
            parser.error('--eslint must name an installed ESLint package directory')
        count, templates = _publish_measurements(args.root, report_path, args.python_analyzer, args.eslint)
    else:
        count, templates = check_all(args.root, load_json(report_path))
    print(f'{count} source-bound functions and {templates} XSLT templates accepted; unchanged pre-policy identities remain explicit')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
