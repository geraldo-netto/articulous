"""API-003: storage-free composition contracts and bounded catalog borrows."""
from dataclasses import asdict
import json
import random
import sqlite3
import subprocess
import sys
from unittest.mock import DEFAULT, Mock

import pytest

from articulous import composition


def test_api003_contract_import_excludes_storage_and_native_adapters():
    script = '''
import sys
sys.modules['sqlite3'] = None
sys.modules['fcntl'] = None
from articulous.extensions import CapturedSite, BuildComposition
from articulous.composition_contracts import Route, RouteReader, RouteWriter
assert 'articulous.composition' not in sys.modules
assert 'articulous.pipeline' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_api003_catalog_closes_active_readers_before_storage():
    from articulous.composition_contracts import Route
    catalog = composition.RouteCatalog()
    route = Route('page:about', 'pages', '/about/', 'about/index.html')
    catalog.record(route)
    catalog.record(Route('page:other', 'pages', '/other/', 'other/index.html'))
    reader = iter(catalog)
    assert next(reader) == route
    catalog.close()
    with pytest.raises(ValueError, match='closed'):
        next(reader)
    with pytest.raises(ValueError, match='closed'):
        len(catalog)
    with pytest.raises(ValueError, match='closed'):
        list(catalog)
    with pytest.raises(ValueError, match='closed'):
        catalog.record(route)
    catalog.close()


@pytest.mark.parametrize('connection_failure', [False, True])
def test_review31_153_catalog_releases_every_cursor_and_connection(connection_failure):
    from articulous.composition_contracts import Route
    catalog = composition.RouteCatalog()
    route = Route('page:about', 'pages', '/about/', 'about/index.html')
    catalog.record(route)
    reader = iter(catalog)
    assert next(reader) == route
    failed = {Mock(), Mock()}
    for cursor in failed:
        cursor.close.side_effect = [OSError('cursor close interrupted'), None]
    catalog._readers.update(failed)
    if connection_failure:
        catalog._db = Mock(wraps=catalog._db)
        catalog._db.close.side_effect = [OSError('connection close interrupted'), DEFAULT]
    with pytest.raises(ExceptionGroup) as failure:
        catalog.close()
    assert len(failure.value.exceptions) == 2 + connection_failure
    assert catalog._readers == (failed if connection_failure else set())
    with pytest.raises(ValueError, match='closed'):
        next(reader)
    if not connection_failure:
        with pytest.raises(composition.sqlite3.ProgrammingError, match='closed'):
            catalog._db.execute('SELECT 1')
    catalog.close()
    assert not catalog._readers
    for cursor in failed:
        assert cursor.close.call_count == 1 + connection_failure
    with pytest.raises(composition.sqlite3.ProgrammingError, match='closed'):
        catalog._db.execute('SELECT 1')


def test_api003_failed_catalog_initialization_closes_connection(monkeypatch):
    connection = Mock()
    connection.execute.side_effect = RuntimeError('database setup failed')
    monkeypatch.setattr(composition.sqlite3, 'connect', Mock(return_value=connection))
    with pytest.raises(RuntimeError, match='setup failed'):
        composition.RouteCatalog()
    connection.close.assert_called_once_with()


def test_api003_reader_admission_failure_closes_unregistered_cursor():
    catalog = composition.RouteCatalog.__new__(composition.RouteCatalog)
    catalog._closed = False
    catalog._abandoned = composition.deque()
    catalog._db = Mock()
    catalog._readers = Mock()
    catalog._readers.add.side_effect = MemoryError('reader admission failed')
    cursor = catalog._db.execute.return_value
    with pytest.raises(MemoryError, match='admission failed'):
        catalog._reader()
    cursor.close.assert_called_once_with()


def test_catalog_count_tracks_successful_inserts_only():
    from articulous.composition_contracts import Route
    with composition.RouteCatalog() as catalog:
        queries = []
        catalog._db.set_trace_callback(queries.append)
        assert not len(catalog)
        for i in range(32):
            route = Route(f'page:{i}', 'pages', f'/{i}/', f'{i}/index.html')
            catalog.record(route)
            with pytest.raises(sqlite3.IntegrityError):
                catalog.record(route)
            assert len(catalog) == i + 1
        assert not any('COUNT(' in sql for sql in queries)
    with pytest.raises(ValueError, match='closed'):
        len(catalog)


def test_article_keys_preserve_case_and_exact_prefix():
    from articulous.composition_contracts import Route
    with composition.RouteCatalog() as catalog:
        for key in ('Article:a', 'tag:a', 'articles:a', 'page:b'):
            catalog.record(Route(key, 'pages', '/x/', 'x/index.html'))
        assert list(catalog.article_keys()) == []
        for key in ('article:z', 'article:a'):
            catalog.record(Route(key, 'articles', '/x/', 'x/index.html'))
        assert list(catalog.article_keys()) == ['article:a', 'article:z']
        assert not catalog._readers


@pytest.mark.parametrize('serialized', [False, True])
@pytest.mark.parametrize('invalid', [False, True])
def test_route_wrapper_releases_retained_iterator(monkeypatch, serialized, invalid):
    from articulous.composition_contracts import Route
    with composition.RouteCatalog() as catalog:
        catalog.record(Route('page:x', 'pages', '/x/', 'x/index.html'))
        if invalid:
            catalog._db.execute("UPDATE routes SET section = x'ff'").close()
        rows = catalog._rows()
        monkeypatch.setattr(catalog, '_rows', Mock(return_value=rows))
        wrapper = catalog.serialized_routes() if serialized else iter(catalog)
        if invalid:
            with pytest.raises(ValueError):
                next(wrapper)
        else:
            next(wrapper)
            wrapper.close()
        assert not catalog._readers


def test_catalog_columns_round_trip_in_insertion_and_path_order():
    from articulous.composition_contracts import Route
    routes = [Route('page:Ω', 'p\ud800', '/b/', 'b/index.html', '\udfff', 'static', False),
              Route('article:é', 'articles', '/a/', 'a/index.html', None, 'article')]
    with composition.RouteCatalog() as catalog:
        for route in routes:
            catalog.record(route)
        assert list(catalog) == routes
        assert list(catalog.output_paths(inverse=True)) == sorted((r.output_path, r.key) for r in routes)
        assert list(catalog.output_paths()) == sorted((r.key, r.output_path) for r in routes)
        assert not catalog._readers


def test_staged_route_bytes_from_columns_fuzz(tmp_path, monkeypatch):
    from articulous.composition_contracts import Route
    from articulous.publication_json import ObjectMembers, stage_json
    rng = random.Random(30154)
    expected = {}
    with composition.RouteCatalog() as catalog:
        for i in range(64):
            key = f'page:{63-i}:' + ''.join(rng.choices('a\n"\\Ω😀\0', k=i))
            route = Route(key, 'pages', f'/{i}/', f'é"{i}/index.html',
                          rng.choice([None, '', '\ud800', '日本語']), 'static', bool(i % 2))
            catalog.record(route)
            expected[key] = asdict(route)
        monkeypatch.setattr(composition.contracts, 'Route', Mock(side_effect=AssertionError('rebuilt route')))
        path = tmp_path / 'routes.json'
        stage_json(path, {'routes': ObjectMembers(catalog.serialized_routes())}, sorted_keys=True)
        assert path.read_bytes() == json.dumps({'routes': expected}, sort_keys=True, indent=2).encode()
        assert not catalog._readers


def test_route_count_rejects_foreign_thread():
    from concurrent.futures import ThreadPoolExecutor

    with composition.RouteCatalog() as catalog, ThreadPoolExecutor(1) as pool:
        with pytest.raises(sqlite3.ProgrammingError, match='catalog thread'):
            pool.submit(len, catalog).result(timeout=5)
        assert len(catalog) == 0
