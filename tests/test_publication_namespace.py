"""REVIEW-022: transaction storage cannot alias configuration state or sources."""
from copy import deepcopy
import os
from pathlib import Path
from random import Random

import pytest

from articulous.config import DEFAULT_CONFIG, normalize_configuration
from articulous.configuration_contracts import BuildRequest
from articulous.cache_store import _has_pending_journal
from articulous.backends.posix import PosixPublicationBackend
from articulous.publication import build_site, recover_publication
from articulous.publication_paths import retirement_path, transaction_path, validate_publication_paths


@pytest.mark.parametrize('block,key,value', [
    ('build', 'cache_file', '.output.articulous-transaction'),
    ('logging', 'file', '.output.articulous-transaction/journal.json'),
    ('paths', 'content_dir', '.output.articulous-transaction/content'),
    ('paths', 'xsl_dir', '.output.articulous-transaction/xsl'),
])
@pytest.mark.parametrize('existing', [False, True])
def test_review022_reserved_paths_reject_before_effects(tmp_path, block, key, value, existing):
    config = deepcopy(DEFAULT_CONFIG)
    config[block][key] = value
    transaction = tmp_path / '.output.articulous-transaction'
    if existing:
        transaction.mkdir()
        (transaction / 'journal.json').write_bytes(b'keep')
    with pytest.raises(ValueError, match='publication transaction'):
        normalize_configuration(config, BuildRequest(), tmp_path)
    assert not (tmp_path / 'output').exists()
    if existing:
        assert (transaction / 'journal.json').read_bytes() == b'keep'


@pytest.mark.parametrize('operation', ['locked', 'recover'])
def test_review022_direct_backend_rejects_cache_alias(tmp_path, operation):
    backend = PosixPublicationBackend()
    output = tmp_path / 'output'
    cache = tmp_path / '.output.articulous-transaction'
    with pytest.raises(ValueError, match='publication transaction'):
        if operation == 'locked':
            with backend.locked(output, cache):
                pytest.fail('reserved cache admitted')
        else:
            backend.recover(output, cache)
    assert not list(tmp_path.iterdir())


def test_review022_reserved_config_input_and_alias(tmp_path):
    transaction = tmp_path / '.output.articulous-transaction'
    transaction.mkdir()
    (tmp_path / 'alias').symlink_to(transaction, target_is_directory=True)
    for path in (Path('.output.articulous-transaction/config.json'), Path('alias/config.json')):
        with pytest.raises(ValueError, match='publication transaction'):
            normalize_configuration(DEFAULT_CONFIG, BuildRequest(config_path=path), tmp_path)


@pytest.mark.parametrize('name', ['.output.articulous-transaction-cache', 'transaction.json'])
def test_review022_nearby_cache_names_publish_and_recover(site_root, seo_config, name):
    cli, config = seo_config
    config['build']['cache_file'] = name
    build_site(cli, config, site_root)
    before = (site_root / 'output/rss.xml').read_bytes()
    build_site(cli, config, site_root)
    assert (site_root / 'output/rss.xml').read_bytes() == before
    assert (site_root / name).is_file()


@pytest.mark.parametrize('suffix', ['.articulous-transaction-retired', '.articulous-ownership.json'])
def test_review31_120_longest_output_recovers_after_retirement_failure(site_root, seo_config, monkeypatch, suffix):
    cli, config = seo_config
    limit = os.pathconf(site_root, 'PC_NAME_MAX') - len(suffix) - 1
    config['paths']['output_dir'] = 'a' * limit
    destination = site_root / config['paths']['output_dir']
    cache = site_root / config['build']['cache_file']
    backend = PosixPublicationBackend()
    with monkeypatch.context() as patch:
        patch.setattr(backend, '_retire_transaction', _unavailable_retirement)
        assert build_site(cli, config, site_root, backend=backend).routes > 0
    before = (destination / 'rss.xml').read_bytes()
    assert transaction_path(destination).is_dir()
    recover_publication(destination, cache)
    assert not transaction_path(destination).exists()
    assert not retirement_path(transaction_path(destination)).exists()
    build_site(cli, config, site_root)
    assert (destination / 'rss.xml').read_bytes() == before


def _unavailable_retirement(*_args):
    raise OSError('injected retirement failure')


def test_review31_120_rejects_long_output_without_writes(site_root, seo_config):
    cli, config = seo_config
    limit = os.pathconf(site_root, 'PC_NAME_MAX') - len('.articulous-ownership.json') - 1
    config['paths']['output_dir'] = 'a' * (limit + 1)
    destination = site_root / config['paths']['output_dir']
    destination.mkdir()
    sentinel = destination / 'keep'
    sentinel.write_bytes(b'untouched')
    children = set(site_root.iterdir())
    with pytest.raises(ValueError, match='component exceeds filesystem limit'):
        build_site(cli, config, site_root)
    assert sentinel.read_bytes() == b'untouched'
    assert set(site_root.iterdir()) == children


@pytest.mark.parametrize('delta', [0, -1, 1, *range(2, 20)])
def test_review31_120_output_name_admission_is_byte_bounded(tmp_path, delta):
    rng = Random(31 + delta)
    limit = os.pathconf(tmp_path, 'PC_NAME_MAX') - len('.articulous-ownership.json') - 1
    size = limit + delta
    multibyte = rng.randrange(1, size // 2)
    output = 'é' * multibyte + 'x' * (size - multibyte * 2)
    config = deepcopy(DEFAULT_CONFIG)
    config['paths']['output_dir'] = output
    if delta > 0:
        with pytest.raises(ValueError, match='component exceeds filesystem limit'):
            normalize_configuration(config, BuildRequest(), tmp_path)
    else:
        normalize_configuration(config, BuildRequest(), tmp_path)


def test_long_retirement_directory_reserves_journal_and_blocks_cache_activation(tmp_path):
    limit = os.pathconf(tmp_path, 'PC_NAME_MAX') - len('.articulous-ownership.json') - 1
    output = tmp_path / ('x' * limit)
    (tmp_path / '.short.articulous-retired').mkdir()
    assert not _has_pending_journal(tmp_path / 'cache', tmp_path)
    retired = retirement_path(transaction_path(output))
    with pytest.raises(ValueError, match='overlaps publication transaction'):
        validate_publication_paths(output, [retired / 'config.json'])
    retired.mkdir()
    assert _has_pending_journal(tmp_path / 'cache', tmp_path)


@pytest.mark.parametrize('padding', [0, 1])
def test_review31_120_retirement_journal_path_includes_terminator(tmp_path, monkeypatch, padding):
    output = tmp_path / 'output'
    journal = retirement_path(transaction_path(output)) / 'journal.json'
    limits = {'PC_NAME_MAX': 255, 'PC_PATH_MAX': len(os.fsencode(journal)) + padding}
    monkeypatch.setattr(os, 'pathconf', lambda _path, key: limits[key])
    validate_publication_paths(output, [])
    retired = retirement_path(transaction_path(output))
    assert (retired == journal.parent) == bool(padding)
    assert retired.name.endswith('-retired')
    retired.mkdir()
    assert _has_pending_journal(tmp_path / 'cache', tmp_path)
