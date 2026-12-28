"""TEST-002/REV-064/095/BUILD-012: real Node transport and source-lifetime controls."""
from copy import deepcopy
import json
from pathlib import Path
import random
import subprocess

import pytest

from articulous.browser_process import run_browser, run_owned

ROOT = Path(__file__).resolve().parent
TOOLS = ('browser-session.mjs', 'javascript-syntax.mjs', 'native-coverage.mjs')


def test_test002_cdp_failures_and_owned_profile_settlement():
    result = run_browser(['node', str(ROOT / 'tooling/browser-session-regressions.mjs')], timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_build012_native_sources_survive_context_destruction():
    result = run_browser(['node', str(ROOT / 'tooling/native-coverage-regressions.mjs')], timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_browser_startup_and_ownership():
    result = run_browser(['node', str(ROOT / 'tooling/browser-startup-regressions.mjs')], timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_review31_009_navigation_waits_for_the_requested_page():
    result = run_browser(['node', str(ROOT / 'tooling/page-navigation-regressions.mjs')], timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope='module')
def node_reports(tmp_path_factory):
    directory = tmp_path_factory.mktemp('node-reports')
    bootstrap = ROOT / 'tooling/native-node-coverage.mjs'
    scripts = []
    for name in ('browser-session', 'native-coverage'):
        report = directory / (name + '.json')
        with pytest.MonkeyPatch.context() as environment:
            environment.setenv('ARTICULOUS_NODE_COVERAGE', str(report))
            result = run_owned(['node', '--import', str(bootstrap), str(ROOT / 'tooling' / (name + '-regressions.mjs'))])
        assert result.returncode == 0
        scripts.extend(json.loads(report.read_text()))
    return scripts


def coverage_rows(directory, *runs):
    paths = []
    for index, scripts in enumerate(runs):
        path = directory / f'run-{index}.json'
        path.write_text(json.dumps(scripts))
        paths.append(str(path))
    return json.loads(run_owned(['node', str(ROOT / 'tooling/coverage-report.mjs'), *paths]).stdout)


def test_test002_native_node_function_counters(tmp_path, node_reports):
    rows = coverage_rows(tmp_path, node_reports)
    assert {row['file'] for row in rows} == set(TOOLS)
    assert all(row['percent'] >= 80 for row in rows)
    assert coverage_rows(tmp_path, node_reports, node_reports) == rows


@pytest.mark.parametrize('name', TOOLS)
@pytest.mark.parametrize('fault', ['missing', 'search', 'extra', 'unrelated'])
def test_review31_007_tooling_report_requires_exact_package_sources(tmp_path, node_reports, name, fault):
    source = 'export const unrelated = 1;'
    counters = [{'functionName': '', 'isBlockCoverage': True,
                 'ranges': [{'startOffset': 0, 'endOffset': len(source), 'count': 1}]}]
    unrelated = {'name': name if fault == 'unrelated' else 'search-client.js', 'source': source, 'functions': counters}
    scripts = [row for row in node_reports if fault == 'extra' or row['name'] != name]
    with pytest.raises(subprocess.CalledProcessError) as error:
        coverage_rows(tmp_path, scripts if fault == 'missing' else [*scripts, unrelated])
    expected = 'Missing native tooling counters' if fault == 'missing' else 'Unexpected native tooling source'
    assert expected in error.value.stderr


@pytest.mark.parametrize('record', [{}, {'name': 'search-client.js'}, {'name': TOOLS[0]}, {'name': None, 'source': ''}])
def test_review31_007_incomplete_script_identities_are_rejected(tmp_path, node_reports, record):
    with pytest.raises(subprocess.CalledProcessError) as error:
        coverage_rows(tmp_path, [*node_reports, dict(record, functions=[])])
    assert 'Unexpected native tooling source' in error.value.stderr


def test_review31_007_seeded_source_mutations_are_rejected(tmp_path, node_reports):
    randomizer = random.Random(31007)
    for _ in range(8):
        scripts = deepcopy(node_reports)
        script = randomizer.choice(scripts)
        offset = randomizer.randrange(len(script['source']) + 1)
        script['source'] = script['source'][:offset] + ' ' + script['source'][offset:]
        with pytest.raises(subprocess.CalledProcessError) as error:
            coverage_rows(tmp_path, node_reports, scripts)
        assert 'Unexpected native tooling source' in error.value.stderr
