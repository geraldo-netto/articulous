"""Prepared generation ownership and cleanup boundaries."""
from concurrent.futures import ThreadPoolExecutor

from threading import Event
from unittest.mock import Mock
import weakref

import pytest

from articulous import builds, publication, publication_adapter
from test_publication_contract import IndependentBackend
from articulous.build_contracts import BuildError


@pytest.mark.parametrize('failed', [False, True])
def test_render_reservation(site_root, seo_config, monkeypatch, failed):
    cli, config = seo_config
    render = builds.BuildPlan.render

    def paused(plan, ctx):
        with ThreadPoolExecutor(1) as pool:
            with pytest.raises(BuildError, match='rendering'):
                pool.submit(prepared.close).result(timeout=5)
        with pytest.raises(BuildError, match='rendering'):
            builds.render_prepared(prepared)
        if failed:
            raise RuntimeError('interrupted')
        render(plan, ctx)

    monkeypatch.setattr(builds.BuildPlan, 'render', paused)
    with builds.prepare_build(cli, config, site_root) as prepared:
        with ThreadPoolExecutor(1) as pool:
            with pytest.raises(BuildError, match='preparation thread'):
                pool.submit(builds.render_prepared, prepared).result(timeout=5)
        if failed:
            with pytest.raises(RuntimeError, match='interrupted'):
                builds.render_prepared(prepared)
            assert prepared.state == 'failed'
        else:
            builds.render_prepared(prepared)
            assert prepared.state == 'rendered'
    assert prepared.closed


def test_foreign_publish_cannot_outlive_context(site_root, seo_config):
    cli, config = seo_config
    backend = IndependentBackend()
    with builds.prepare_build(cli, config, site_root, backend=backend) as prepared:
        checked = builds.validate_generated(builds.render_prepared(prepared))
        previous = list(backend.recovered)
        with ThreadPoolExecutor(1) as pool:
            with pytest.raises(BuildError, match='preparation thread'):
                pool.submit(publication.publish_validated, checked).result(timeout=5)
        assert backend.recovered == previous
        assert backend.received == []
        publication.publish_validated(checked)
        assert prepared.state == 'published'
    assert not backend.active


def test_reader_settlement_waits_for_read(site_root, seo_config, monkeypatch):
    cli, config = seo_config
    reading, resume = Event(), Event()
    with builds.prepare_build(cli, config, site_root) as prepared:
        staged = builds.render_prepared(prepared)
        with staged.open_artifact('rss.xml') as reader, ThreadPoolExecutor(2) as pool:
            assert isinstance(reader, builds._ArtifactReader)
            read = reader._source.read

            def pause(size):
                reading.set()
                assert resume.wait(5)
                return read(size)

            monkeypatch.setattr(reader._source, 'read', pause)
            work = pool.submit(reader.read, 1)
            assert reading.wait(5)
            cleanup = pool.submit(reader._owner.release_reader, reader)
            try:
                assert not cleanup.done()
            finally:
                resume.set()
            assert len(work.result(timeout=5)) == 1
            cleanup.result(timeout=5)
            with pytest.raises(BuildError, match='reader is closed'):
                reader.read()


def test_foreign_route_reads_reject_before_sqlite(site_root, seo_config):
    cli, config = seo_config
    with builds.prepare_build(cli, config, site_root) as prepared:
        view = prepared.routes
        started = iter(view)
        next(started)
        with ThreadPoolExecutor(1) as pool:
            for operation, arguments in [(len, (view,)), (next, (iter(view),)),
                                         (next, (started,)), (prepared.close, ())]:
                with pytest.raises(BuildError, match='preparation thread'):
                    pool.submit(operation, *arguments).result(timeout=5)
        assert len(view) == len(list(view))
    assert prepared.closed


def test_count_failure_prevents_handoff(site_root, seo_config, monkeypatch):
    backend = IndependentBackend()

    def failed_count(self):
        raise RuntimeError('catalog count')

    monkeypatch.setattr(builds.RouteCatalog, '__len__', failed_count)
    with pytest.raises(RuntimeError, match='catalog count'):
        publication.build_site(seo_config[0], seo_config[1], site_root, backend=backend)
    assert backend.received == []


@pytest.mark.parametrize('publish', [False, True])
def test_preparation_close_failures_observe_commit(site_root, seo_config, monkeypatch, caplog, publish):
    close_routes = builds.RouteCatalog.close
    close_plan = builds.BuildPlan.close

    def routes(self):
        close_routes(self)
        raise OSError('route failure')

    def spool(self):
        close_plan(self)
        raise OSError('spool failure')

    monkeypatch.setattr(builds.RouteCatalog, 'close', routes)
    monkeypatch.setattr(builds.BuildPlan, 'close', spool)
    if publish:
        backend = IndependentBackend()
        publication.build_site(seo_config[0], seo_config[1], site_root, backend=backend)
        assert backend.received
        assert 'route failure' in caplog.text and 'spool failure' in caplog.text
        assert 'Publication committed; cleanup pending' in caplog.text
    else:
        with pytest.raises(ExceptionGroup) as failures:
            builds.check_build(seo_config[0], seo_config[1], site_root)
        assert {str(exc) for exc in failures.value.exceptions} == {'route failure', 'spool failure'}


def test_publication_cache_released_before_ownership(site_root, seo_config, monkeypatch):
    stage = publication_adapter.stage_json
    payload = publication_adapter._cache_payload
    refs = []

    class Payload(dict):
        pass

    def observe(*args):
        data = Payload(payload(*args))
        refs.append(weakref.ref(data))
        return data

    def check(path, data, **kwargs):
        if path.name == 'ownership.json':
            assert refs[0]() is None
        return stage(path, data, **kwargs)

    monkeypatch.setattr(publication_adapter, '_cache_payload', observe)
    monkeypatch.setattr(publication_adapter, 'stage_json', check)
    publication.build_site(seo_config[0], seo_config[1], site_root)
    assert len(refs) == 1


@pytest.mark.parametrize('explicit', [True, False])
@pytest.mark.parametrize('changed', [True, False])
def test_one_fingerprint_at_publication(site_root, seo_config, monkeypatch, explicit, changed):
    backend = IndependentBackend()
    selected = backend if explicit else None
    with builds.prepare_build(seo_config[0], seo_config[1], site_root, backend=backend) as prepared:
        checked = builds.validate_generated(builds.render_prepared(prepared))
        fingerprint = Mock(wraps=builds.tree_fingerprint)
        monkeypatch.setattr(builds, 'tree_fingerprint', fingerprint)
        if changed:
            (checked.staged.root / 'rss.xml').write_bytes(b'changed')
            with pytest.raises(ValueError, match='changed'):
                publication.publish_validated(checked, backend=selected)
            assert not backend.received
        else:
            publication.publish_validated(checked, backend=selected)
            assert len(backend.received) == 1
        fingerprint.assert_called_once()


def test_validator_cannot_close_stage(site_root, seo_config):
    def nested(_):
        with pytest.raises(BuildError, match='during validation'):
            prepared.close()

    with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
        builds.validate_generated(builds.render_prepared(prepared), validators=[nested])


@pytest.mark.parametrize('failed', [False, True])
def test_owner_waits_for_validator_on_exit(site_root, seo_config, monkeypatch, failed):
    entered, closing = Event(), Event()

    def pause(handle):
        entered.set()
        assert closing.wait(5)
        assert handle.root.exists()
        if failed:
            raise RuntimeError('invalid stage')

    with ThreadPoolExecutor(1) as pool:
        with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
            staged = builds.render_prepared(prepared)
            condition = builds._owned_prepared(prepared).lifecycle
            wait = condition.wait

            def observe_wait(*args):
                closing.set()
                return wait(*args)

            monkeypatch.setattr(condition, 'wait', observe_wait)
            work = pool.submit(builds.validate_generated, staged, validators=[pause])
            assert entered.wait(5)
        assert not staged.root.exists()
        if failed:
            with pytest.raises(RuntimeError, match='invalid stage'):
                work.result(timeout=5)
        else:
            assert work.result(timeout=5).staged is staged


def test_explicit_close_attempts_readers_and_routes(site_root, seo_config, monkeypatch):
    with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
        owner = builds._owned_prepared(prepared)
        readers = Mock(side_effect=[OSError('readers'), None])
        routes = Mock(side_effect=[OSError('routes'), None])
        monkeypatch.setattr(owner, 'settle_readers', readers)
        monkeypatch.setattr(owner, 'close_routes', routes)
        with pytest.raises(ExceptionGroup) as errors:
            prepared.close()
        assert [str(error) for error in errors.value.exceptions] == ['readers', 'routes']
        assert prepared.closed
    assert readers.call_count == routes.call_count == 2


def test_slow_reader_close_allows_unrelated_reads(site_root, seo_config, monkeypatch):
    closing, resume = Event(), Event()
    with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
        staged = builds.render_prepared(prepared)
        with staged.open_artifact('rss.xml') as reader, ThreadPoolExecutor(1) as pool:
            assert isinstance(reader, builds._ArtifactReader)
            close = reader._cleanup.close

            def pause():
                closing.set()
                assert resume.wait(5)
                close()

            monkeypatch.setattr(reader._cleanup, 'close', pause)
            work = pool.submit(reader._owner.release_reader, reader)
            assert closing.wait(5)
            try:
                with staged.open_artifact('search.json') as other:
                    assert other.read(1)
                    assert not work.done()
            finally:
                resume.set()
            work.result(timeout=5)
            assert reader.closed


def test_foreign_route_rejection_settles_on_next_owner_access(site_root, seo_config):
    with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared, ThreadPoolExecutor(1) as pool:
        catalog = builds._owned_prepared(prepared).routes
        for _ in range(10):
            iterator = iter(prepared.routes)
            next(iterator)
            assert len(catalog._readers) == 1
            with pytest.raises(BuildError, match='preparation thread'):
                pool.submit(next, iterator).result(timeout=5)
        assert len(prepared.routes)
        assert not catalog._readers


def test_validation_releases_completed_plan_and_projection(site_root, seo_config):
    with builds.prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
        plan = builds._owned_prepared(prepared).plan
        projection = weakref.ref(plan.projection)
        assert plan
        staged = builds.render_prepared(prepared)
        assert not plan
        assert projection() is None
        with pytest.raises(ValueError, match='projection is closed'):
            _ = plan.projection
        builds.validate_generated(staged)
