"""Installed analyzer adapters; owned processes read persistent source snapshots."""
import json
import os
from operator import itemgetter
from pathlib import Path
import re

from .browser_process import run_browser_suite
from .complexity_python import digest

FUNCTION_TYPES = frozenset(('FunctionDeclaration', 'FunctionExpression', 'ArrowFunctionExpression'))
DIAGNOSTIC = re.compile(r'^(.*?) has a complexity of ([0-9]+)\. Maximum allowed is 0\.$')


def command(arguments, *, accepted=(0,)):
    result = run_browser_suite([str(item) for item in arguments], tooling=False)
    if result.returncode not in accepted:
        result.check_returncode()
    return result.stdout


_PATH_BUDGET = 64 * 1024
_SOURCE_BUDGET = 4 * 1024 * 1024


def _batches(paths, sizes=None):
    batch = []
    used = volume = 0
    for path in paths:
        cost = len(os.fsencode(path)) + 1
        size = sizes[path] if sizes else 0
        if batch and (used + cost > _PATH_BUDGET or volume + size > _SOURCE_BUDGET):
            yield batch
            batch = []
            used = volume = 0
        batch.append(path)
        volume += size
        used += cost
    yield batch


def _python_batch(arguments, paths):
    result = json.loads(command([*arguments, *paths]))
    if result.get('analyzer') != 'Lizard' or not result.get('calibration'):
        raise ValueError('Missing calibrated Python analyzer results')
    records = result.pop('files')
    if [row['path'] for row in records] != paths:
        raise ValueError('Python analyzer file inventory mismatch')
    return result, records


def python_adapter_digest():
    worker = Path(__file__).with_name('complexity_python.py')
    return digest(worker.read_bytes() + b'\0' + worker.with_name('python_definitions.py').read_bytes())


def python_measurements(root, files, interpreter):
    worker = Path(__file__).with_name('complexity_python.py')
    adapter = python_adapter_digest()
    arguments = [interpreter, worker, root]
    sizes = {name: (root / name).stat().st_size for name in files}
    batches = _batches(files, sizes)
    result, records = _python_batch(arguments, next(batches))
    for batch in batches:
        identity, rows = _python_batch(arguments, batch)
        if identity != result:
            raise ValueError('Python analyzer changed during measurement')
        records.extend(rows)
    result['files'] = records
    if python_adapter_digest() != adapter:
        raise ValueError('Python adapter changed during measurement')
    result['adapter_sha256'] = adapter
    return result


_INVENTORY = Path(__file__).with_name('tooling_assets') / 'javascript-inventory.mjs'


def active_javascript_parser():
    version, source = json.loads(command(['node', _INVENTORY, 'parser']))
    return version, digest(Path(source).read_bytes())


def javascript_tree(path):
    return json.loads(command(['node', _INVENTORY, 'tree', path]))


def javascript_inventories(paths, *, parser=None):
    arguments = ['node', _INVENTORY, 'inventory', json.dumps(sorted(FUNCTION_TYPES)), parser or '']
    sizes = {path: path.stat().st_size for path in paths}
    for batch in _batches(paths, sizes):
        rows = json.loads(command([*arguments, *batch]))
        if [Path(path) for path, _, _ in rows] != batch:
            raise ValueError('JavaScript inventory path mismatch')
        for path, fingerprint, tree in rows:
            yield Path(path), (fingerprint, tree)


def function_regions(node, parent=None):
    if isinstance(node, dict):
        yield from own_regions(node, parent)
        for value in node.values():
            yield from function_regions(value, node)
    elif isinstance(node, list):
        for child in node:
            yield from function_regions(child, parent)


def own_regions(node, parent):
    if node.get('type') in FUNCTION_TYPES:
        yield function_region(node, parent)
    if node.get('type') == 'PropertyDefinition' and node.get('value') is not None:
        yield function_region(node['value'], None, 'Class field initializer')
    if node.get('type') == 'StaticBlock':
        yield function_region(node, None, 'Class static block')


def function_region(node, parent, kind='function'):
    boundary = node
    if parent is not None and parent.get('type') in ('Property', 'MethodDefinition', 'PropertyDefinition') and parent.get('value') is node:
        boundary = parent
    return {'node': node, 'kind': kind, 'start': location(boundary['loc']['start']),
            'end': location(boundary['loc']['end'])}


def location(value):
    return value['line'], value['column']


def diagnostic_region(message, regions):
    position = message['line'], message['column'] - 1
    kind = diagnostic_kind(message['message'])
    candidates = [item for item in regions if item['kind'] == kind and item['start'] <= position < item['end']]
    if not candidates:
        raise ValueError(f'Analyzer reported a function outside the independent inventory: {message}')
    smallest = min(candidates, key=region_length)
    if sum(region_length(item) == region_length(smallest) for item in candidates) != 1:
        raise ValueError('Ambiguous JavaScript function boundary')
    return smallest


def diagnostic_kind(message):
    for kind in ('Class field initializer', 'Class static block'):
        if message.startswith(kind):
            return kind
    return 'function'


def region_length(region):
    return region['node']['end'] - region['node']['start']


def diagnostic_record(message, region, encoded):
    match = DIAGNOSTIC.fullmatch(message['message'])
    if message.get('ruleId') != 'complexity' or match is None:
        raise ValueError('Unexpected JavaScript analyzer diagnostic')
    node = region['node']
    content = encoded[2 * node['start']:2 * node['end']].decode('utf-16-le')
    fingerprint = digest(content.encode())
    start, end = node['loc']['start'], node['loc']['end']
    return {'name': match[1], 'line': start['line'], 'column': start['column'],
            'end_line': end['line'], 'end_column': end['column'],
            'body_sha256': fingerprint, 'projection_sha256': fingerprint,
            'complexity': int(match[2])}


def _matching_regions(messages, regions):
    ordered = sorted(regions, key=itemgetter('start'))
    active = []
    cursor = 0
    messages = list(messages)
    matches = [None] * len(messages)
    indexed = [(message['line'], message['column'] - 1, index) for index, message in enumerate(messages)]
    for line, column, index in sorted(indexed):
        position = line, column
        while cursor < len(ordered) and ordered[cursor]['start'] <= position:
            active.append(ordered[cursor])
            cursor += 1
        active = [item for item in active if position < item['end']]
        matches[index] = diagnostic_region(messages[index], active)
    return zip(messages, matches)


def javascript_records(messages, tree, source):
    encoded = source.encode('utf-16-le')
    regions = list(function_regions(tree))
    records, seen = [], set()
    for message, region in _matching_regions(messages, regions):
        assert region is not None
        identity = region['kind'], region['node']['start'], region['node']['end']
        if identity in seen:
            raise ValueError('Duplicate JavaScript function measurement')
        seen.add(identity)
        records.append(diagnostic_record(message, region, encoded))
    if len(records) != len(regions):
        raise ValueError('Missing JavaScript function measurements')
    return records


def installed_javascript(eslint):
    acorn = eslint.parent / 'acorn'
    return {'analyzer': 'ESLint', 'version': json.loads((eslint / 'package.json').read_text())['version'],
            'rule_sha256': digest((eslint / 'lib/rules/complexity.js').read_bytes()),
            'parser': 'Acorn', 'parser_version': json.loads((acorn / 'package.json').read_text())['version'],
            'parser_sha256': digest((acorn / 'dist/acorn.js').read_bytes())}


def _javascript_batch(eslint, paths):
    output = command(['node', eslint / 'bin/eslint.js', '--no-config-lookup', '--no-inline-config',
                      '--no-ignore', '--rule', 'complexity: [error, {max: 0, variant: classic}]',
                      '--format', 'json', *paths], accepted=(0, 1))
    results = json.loads(output)
    by_path = {Path(row['filePath']): row for row in results}
    if len(by_path) != len(results) or set(by_path) != set(paths):
        raise ValueError('JavaScript analyzer file inventory mismatch')
    return by_path


def _javascript_records_batch(root, names, batch, eslint, fingerprints):
    results = _javascript_batch(eslint, batch)
    parser = (eslint.parent / 'acorn/dist/acorn.js').absolute()
    inventories = javascript_inventories(batch, parser=parser)
    return [javascript_file(root, names[path], results[path], inventory, fingerprints[path])
            for path, inventory in inventories]


def _snapshot_sources(paths):
    fingerprints, sizes = {}, {}
    for path in paths:
        content = path.read_bytes()
        fingerprints[path] = digest(content)
        sizes[path] = len(content)
    return fingerprints, sizes


def javascript_measurements(root, files, eslint):
    identity = installed_javascript(eslint)
    paths = [(root / name).absolute() for name in files]
    names = dict(zip(paths, files))
    fingerprints, sizes = _snapshot_sources(paths)
    records = []
    for batch in _batches(paths, sizes):
        records.extend(_javascript_records_batch(root, names, batch, eslint, fingerprints))
    if any(digest(path.read_bytes()) != fingerprints[path] for path in paths):
        raise ValueError('JavaScript source changed during analyzer execution')
    if installed_javascript(eslint) != identity:
        raise ValueError('Installed JavaScript analyzer changed during measurement')
    return dict(identity, files=records)


def javascript_file(root, name, result, inventory, expected):
    measured, tree = inventory
    content = (root / name).read_bytes()
    if measured != expected or digest(content) != expected:
        raise ValueError('JavaScript source changed during measurement')
    if result.get('fatalErrorCount') or result.get('suppressedMessages'):
        raise ValueError('Invalid or suppressed JavaScript measurements')
    records = javascript_records(result['messages'], tree, content.decode())
    return {'path': name, 'sha256': expected, 'functions': records}
