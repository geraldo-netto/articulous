"""REVIEW-013: independent publication inputs and borrowed validation lifetime."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import operator
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from articulous.backends.posix import PosixPublicationBackend
from articulous.builds import prepare_build, render_prepared, validate_generated
from articulous.publication import build_site, publish_validated
from articulous.publication_contracts import PublicationCapabilities


def test_review013_contract_import_does_not_load_native_or_build_modules():
    script = '''
import sys, typing
sys.modules['fcntl'] = None
from articulous.publication_contracts import PublicationBackend, PublicationInput
assert typing.get_type_hints(PublicationBackend.publish)['publication'] is PublicationInput
assert 'articulous.builds' not in sys.modules
assert 'articulous.filesystem' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()


class IndependentBackend:
    capabilities = PublicationCapabilities('contract-test', True, True, True, True)

    def __init__(self):
        self.active = False
        self.received = []
        self.recovered = []

    @contextmanager
    def locked(self, destination, cache_path):
        self.active = True
        try:
            yield
        finally:
            self.active = False

    def recover(self, destination, cache_path):
        assert self.active
        self.recovered.append((destination, cache_path))

    def publish(self, publication):
        assert self.active
        assert not hasattr(publication, 'staged')
        publication.verify()
        cache = json.loads(publication.cache_text)['__output_roots__'][str(publication.destination)]
        assert '__routes__' not in cache and '__outputs__' not in cache
        assert {route.output_path: key for key, route in publication.output_routes.items()} == publication.output_owners
        assert all((publication.root / path).is_file() for path in publication.output_owners)
        with pytest.raises(TypeError):
            operator.setitem(publication.output_owners, 'unowned', 'injected')
        with pytest.raises(TypeError):
            operator.setitem(publication.output_routes, 'unowned', 'injected')
        self.received.append(publication)


def test_review013_independent_backend_receives_narrow_borrow(site_root, seo_config):
    cli, config = seo_config
    backend = IndependentBackend()
    with prepare_build(cli, config, site_root, backend=backend) as prepared:
        checked = validate_generated(render_prepared(prepared))
        publish_validated(checked, backend=backend)
        assert prepared.state == 'published'
        assert len(backend.received) == 1
        assert backend.received[0].destination == site_root / 'output'
        assert backend.received[0].cache_path == site_root / '.build-cache.json'
    assert not backend.active
    with pytest.raises(ValueError):
        backend.received[0].verify()
    assert len(backend.recovered) == 2


def test_review30_050_publication_uses_owner_of_preparation_locks(site_root, seo_config):
    cli, config = seo_config
    backend = IndependentBackend()
    other = IndependentBackend()
    with prepare_build(cli, config, site_root, backend=backend) as prepared:
        checked = validate_generated(render_prepared(prepared))
        with pytest.raises(ValueError, match='does not own'):
            publish_validated(checked, backend=other)
        assert not other.recovered and not other.received
        publish_validated(checked)
        assert prepared.state == 'published'
        assert len(backend.received) == 1
        assert len(backend.recovered) == 2


def test_review30_050_implicit_preparation_rejects_custom_lock_backend(site_root, seo_config):
    cli, config = seo_config
    backend = IndependentBackend()
    with prepare_build(cli, config, site_root) as prepared:
        checked = validate_generated(render_prepared(prepared))
        with pytest.raises(ValueError, match='does not own'):
            publish_validated(checked, backend=backend)
        assert not backend.recovered and not backend.received
        publish_validated(checked)
        assert prepared.state == 'published'


def test_review30_176_capability_flags_reject_false_like_values_before_lock(site_root, seo_config, monkeypatch):
    from dataclasses import asdict
    from random import Random
    from types import SimpleNamespace

    cli, config = seo_config
    backend = IndependentBackend()
    flags = asdict(backend.capabilities)
    rng = Random(176)
    for name in sorted(flags.keys() - {'platform'}):
        for value in rng.sample(['false', 0, 1, None, [], {}, 0.0], 7):
            monkeypatch.setattr(backend, 'capabilities', SimpleNamespace(**(flags | {name: value})))
            with pytest.raises(ValueError, match='flags must be booleans'):
                build_site(cli, config, site_root, backend=backend)
            assert not backend.active and not backend.recovered
    monkeypatch.setattr(backend, 'capabilities', SimpleNamespace(**flags))
    with pytest.raises(ValueError, match='Atomic whole-site visibility is unsupported'):
        build_site(cli, config, site_root, backend=backend, require_atomic=True)
    build_site(cli, config, site_root, backend=backend)
    assert len(backend.received) == 1



def test_review30_176_prepare_rejects_bad_flags_before_lock(site_root, seo_config, monkeypatch):
    from dataclasses import replace
    from typing import cast

    cli, config = seo_config
    backend = IndependentBackend()
    backend.capabilities = replace(backend.capabilities, journal_recovery=cast(bool, 'false'))
    monkeypatch.setattr(backend, 'locked', Mock(side_effect=AssertionError('unexpected lock')))
    with pytest.raises(ValueError, match='flags must be booleans'):
        with prepare_build(cli, config, site_root, backend=backend):
            pytest.fail('prepared backend with an invalid guarantee')


@pytest.mark.parametrize('operation', [prepare_build, build_site])
@pytest.mark.parametrize('capability', ['available', 'staging', 'rollback', 'journal_recovery'])
def test_review31_136_unsupported_backends_are_never_called(site_root, seo_config, monkeypatch, operation, capability):
    from contextlib import ExitStack
    from dataclasses import replace

    cli, config = seo_config
    backend = IndependentBackend()
    backend.capabilities = replace(backend.capabilities, **{capability: False})
    calls = Mock(side_effect=AssertionError('unsupported backend called'))
    for name in ('locked', 'recover', 'publish'):
        monkeypatch.setattr(backend, name, calls)
    with ExitStack() as stack:
        with pytest.raises(ValueError, match='Required publication capabilities are unsupported'):
            stack.enter_context(operation(cli, config, site_root, backend=backend))
    calls.assert_not_called()
    assert not list(site_root.glob('.articulous-stage-*'))


@pytest.mark.parametrize('concurrent', [False, True])
@pytest.mark.parametrize('native', [False, True])
def test_review31_121_reserves_handoff(site_root, seo_config, monkeypatch, concurrent, native):
    cli, config = seo_config
    backend = PosixPublicationBackend() if native else IndependentBackend()
    attempts = []

    def during_handoff(original, source, *args):
        attempts.append(source)
        if len(attempts) == 1:
            _assert_handoff_unavailable(prepared, checked, concurrent)
        original(source, *args)

    if native:
        name = '_verify_handoff'
    else:
        name = 'publish'
    original = getattr(backend, name)
    monkeypatch.setattr(backend, name, lambda source, *args: during_handoff(original, source, *args))
    with prepare_build(cli, config, site_root, backend=backend) as prepared:
        checked = validate_generated(render_prepared(prepared))
        publish_validated(checked)
        assert prepared.state == 'published'
        assert len(attempts) == 1
        with pytest.raises(ValueError, match='publication.*expired'):
            attempts[0].verify()
    with pytest.raises(ValueError, match='closed'):
        attempts[0].verify()


def _assert_handoff_unavailable(prepared, checked, concurrent):
    with pytest.raises(ValueError, match='state: publishing'):
        if concurrent:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                pool.submit(publish_validated, checked).result(timeout=5)
            finally:
                pool.shutdown(wait=False)
        else:
            publish_validated(checked)
    with pytest.raises(ValueError, match='state: publishing'):
        checked.assert_unchanged()
    with pytest.raises(ValueError, match='state: publishing'):
        validate_generated(checked.staged)
    with pytest.raises(ValueError, match='state: publishing'):
        prepared.close()


def test_review31_121_retry_rejects_previous_backend_callback(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    backend = IndependentBackend()
    callbacks = []
    original = backend.publish

    def publish(source):
        if not callbacks:
            source.verify()
            callbacks.append(source.verify)
            raise OSError('retry before handoff')
        with pytest.raises(ValueError, match='publication.*expired'):
            callbacks[0]()
        original(source)

    monkeypatch.setattr(backend, 'publish', publish)
    with prepare_build(cli, config, site_root, backend=backend) as prepared:
        checked = validate_generated(render_prepared(prepared))
        with pytest.raises(OSError, match='retry before handoff'):
            publish_validated(checked)
        assert prepared.state == 'validated'
        publish_validated(checked)
        assert prepared.state == 'published'
        assert len(backend.received) == 1
