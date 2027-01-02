"""API-010: independent request/schema admission and non-CLI consumers."""
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
import subprocess
import sys

import pytest

from articulous import config
from articulous.builds import check_build
from articulous.pipeline import run_build


def test_api010_contract_import_excludes_implementations():
    script = '''
import sys
sys.modules['articulous.engines'] = None
sys.modules['articulous.cli'] = None
sys.modules['fcntl'] = None
from articulous.configuration_contracts import BuildRequest, SiteConfiguration, ConfigurationError
assert BuildRequest().only_sections is None
assert SiteConfiguration.__required_keys__ == {
    'paths', 'engines', 'saxonc', 'sitemap', 'search', 'robots', 'site', 'urls', 'build', 'logging'}
assert 'articulous.config' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_api010_schema_does_not_follow_implementation_defaults(monkeypatch):
    value = deepcopy(config.DEFAULT_CONFIG)
    monkeypatch.setitem(config.DEFAULT_CONFIG['paths'], 'implementation_only', 'unused')
    config.validate_config(value)


def test_api010_non_cli_request_drives_both_build_apis(site_root):
    from articulous.configuration_contracts import BuildRequest
    request = BuildRequest()
    assert check_build(request, {}, site_root).routes > 0
    assert not (site_root / 'output').exists()
    run_build(request, {}, site_root)
    assert (site_root / 'output/rss.xml').is_file()


@pytest.mark.parametrize('field,value', [
    ('dry_run', 1), ('verbose', None), ('force_full_build', 'true'),
    ('only_sections', 'rss'), ('only_sections', ['unknown']),
    ('only_langs', [False]), ('only_slugs', ['']), ('config_path', None),
    ('only_langs', 42),
])
def test_api010_request_invalid_values(field, value):
    from articulous.configuration_contracts import BuildRequest, ConfigurationError
    with pytest.raises(ConfigurationError):
        BuildRequest(**{field: value})


def test_api010_request_copies_selection_borrows():
    from articulous.configuration_contracts import BuildRequest
    sections = ['rss', 'rss']
    request = BuildRequest(only_sections=sections, config_path=Path('alternate.json'))
    sections.append('articles')
    assert request.only_sections == ('rss',)
    assert request.config_path == Path('alternate.json')


@pytest.mark.parametrize('value', [None, [], {'unknown': 'lxml'}, {None: 'native'}])
def test_api010_engine_schema_rejects_invalid_mappings(value):
    from articulous.configuration_contracts import ConfigurationError, validate_engines
    with pytest.raises(ConfigurationError):
        validate_engines(value)


@pytest.mark.parametrize('value', [None, [], 42])
def test_api010_direct_schema_admission_rejects_non_mappings(value):
    from articulous.configuration_contracts import ConfigurationError
    with pytest.raises(ConfigurationError, match='Configuration'):
        config.admit_configuration(value)


def test_loaded_and_normalized_defaults_are_independent(tmp_path):
    from articulous.configuration_contracts import BuildRequest
    expected = deepcopy(config.DEFAULT_CONFIG)
    loaded = config.load_or_create_config(tmp_path / 'config.json')
    normalized = config.normalize_configuration({}, BuildRequest(), tmp_path)
    loaded['site']['languages'].append('zz')
    normalized['site']['pagination']['per_page'] += 1
    assert normalized['site']['languages'] == expected['site']['languages']
    assert loaded['site']['pagination'] == expected['site']['pagination']
    assert config.DEFAULT_CONFIG == expected


def test_api010_readonly_configuration_input_is_captured(site_root):
    from articulous.configuration_contracts import BuildRequest
    original = {'site': {'site_name': 'Independent'}}
    supplied = MappingProxyType(original)
    normalized = config.normalize_configuration(supplied, BuildRequest(only_sections=[]), site_root)
    assert normalized['site']['site_name'] == 'Independent'
    assert normalized['paths']['output_dir'] == str(site_root / 'output')
    normalized['site']['site_name'] = 'Owned copy'
    assert original == {'site': {'site_name': 'Independent'}}


@pytest.mark.parametrize('value', [None, [], {'paths': None}, {'engines': {'articles': []}}])
def test_api010_normalization_errors_leave_inputs_and_output_untouched(site_root, value):
    from articulous.configuration_contracts import BuildRequest, ConfigurationError
    before = deepcopy(value)
    with pytest.raises(ConfigurationError):
        check_build(BuildRequest(), value, site_root)
    assert value == before
    assert not (site_root / 'output').exists()


@pytest.mark.parametrize('base', ['', '/HTTP:Archive/News', 'https://Host.test/UP%2f', 'hTtPs://Host.test/UP%2f'])
def test_review28_45_admission_preserves_url_resource_and_input(base):
    value = deepcopy(config.DEFAULT_CONFIG)
    value['site']['base_url'] = base
    admitted = config.admit_configuration(value)
    expected = base.replace('hTtPs:', 'https:', 1)
    assert admitted['site']['base_url'] == expected
    assert value['site']['base_url'] == base


def test_selection_captured_once_before_validation():
    from random import Random
    from articulous.configuration_contracts import BuildRequest, ConfigurationError

    class Changing(list):
        def __iter__(self):
            items = self[:]
            self[:] = [None]
            return iter(items)

    rng = Random(35010)
    for size in (0, 1, 25):
        good = [str(rng.getrandbits(32)) for _ in range(size)]
        assert BuildRequest(only_slugs=Changing(good)).only_slugs == tuple(good)
        good.insert(rng.randrange(size + 1), '')
        with pytest.raises(ConfigurationError):
            BuildRequest(only_slugs=Changing(good))


@pytest.mark.parametrize('field', ['only_sections', 'only_langs', 'only_slugs'])
def test_run_build_validates_original_filters_before_io(site_root, seo_config, field):
    from random import Random
    from articulous.configuration_contracts import ConfigurationError
    cli, config = seo_config
    rng = Random(35009)
    for value in ('', 'en', False, 0, {}, {'en'}, rng.getrandbits(128), b'cats'):
        setattr(cli, field, value)
        with pytest.raises(ConfigurationError, match=field):
            run_build(cli, config, site_root)
    assert not (site_root / 'output').exists()
    setattr(cli, field, [])
    run_build(cli, config, site_root)
    assert (site_root / 'output/rss.xml').exists()


def test_http_bases_match_search_destination_admission(tmp_path):
    from random import Random
    from articulous.configuration_contracts import BuildRequest
    from articulous.search_destination import check_search_destination

    rng = Random(35080)
    for code in (0, 32, 127, 255, *[rng.randrange(32) for _ in range(12)]):
        base = f'https://foo%{code:02X}bar.example'
        with pytest.raises(ValueError, match='base_url'):
            config.normalize_configuration({'site': {'base_url': base}}, BuildRequest(), tmp_path)
    for host in ('[::1]:65535', '127.0.0.1:1', 'foo%2Dbar.example'):
        base = f'https://{host}/a%20b'
        cfg = config.normalize_configuration({'site': {'base_url': base}}, BuildRequest(), tmp_path)
        check_search_destination(cfg['site']['base_url'] + '/page/', 'https')


@pytest.mark.parametrize('label', ['xn--', 'xn--a-', 'xn--é', 'xn--' + 'Ａ'.encode('punycode').decode()])
def test_web_authority_rejects_invalid_encoded_labels(label):
    from articulous.search_destination import validate_web_authority

    with pytest.raises(ValueError):
        validate_web_authority(label + '.test')
