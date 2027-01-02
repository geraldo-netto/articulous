"""SEARCH-ORDER: the index keeps discovery order or sorts by one article field."""
from datetime import datetime, timedelta, timezone
import json
import random
from types import SimpleNamespace

import pytest

from articulous import search_order
from articulous.builds import prepare_build, render_prepared
from articulous.config import DEFAULT_CONFIG, ConfigurationError, deep_merge, load_or_create_config, validate_config
from articulous.extensions import BuildComposition
from articulous.filesystem import TempWorkspace
from articulous.search_order import SearchOrder

ARTICLES = [
    # slug, language, date, modified, title
    ('a', 'en', '2020-01-01', '2026-03-01', 'zebra'),
    ('b', 'en', '2024-01-01', '', 'Élan'),
    ('c', 'en', '2025-01-01', '2026-03-01T01:00:00+02:00', 'eland'),
    ('d', 'en', '2024-01-01', '', 'apple'),
    ('a', 'fr', '2026-01-01', '2025-01-01', 'Zebra'),
]
DISCOVERY = ['en/a', 'en/b', 'en/c', 'en/d', 'fr/a']
ORDERS = [
    (None, False, DISCOVERY),
    ('date', True, ['fr/a', 'en/c', 'en/b', 'en/d', 'en/a']),
    ('date', False, ['en/a', 'en/b', 'en/d', 'en/c', 'fr/a']),
    # en/c is 2026-02-28T23:00Z; articles without <modified> stay last both ways.
    ('modified', True, ['en/a', 'en/c', 'fr/a', 'en/b', 'en/d']),
    ('modified', False, ['fr/a', 'en/c', 'en/a', 'en/b', 'en/d']),
    ('title', False, ['en/d', 'en/b', 'en/c', 'en/a', 'fr/a']),
    ('title', True, ['en/a', 'fr/a', 'en/c', 'en/b', 'en/d']),
]


def _write_articles(root):
    for path in (root / 'content').rglob('*.xml'):
        path.unlink()
    for slug, language, date, modified, title in ARTICLES:
        path = root / 'content' / language / f'{slug}.xml'
        path.parent.mkdir(parents=True, exist_ok=True)
        extra = f'<modified>{modified}</modified>' if modified else ''
        path.write_text(f'<article><title>{title}</title><slug>{slug}</slug><lang>{language}</lang>'
                        f'<date>{date}</date>{extra}<body><p>Text</p></body></article>')


def _published(cli, config, root, composer=None):
    with prepare_build(cli, config, root, composer=composer) as prepared:
        output = render_prepared(prepared).root
        rows = json.loads((output / 'search.json').read_text())
        others = {path.name: path.read_bytes() for path in [output / 'rss.xml', *output.glob('sitemap*.xml')]}
    return ['/'.join(row['url'].strip('/').split('/')[-3::2]) for row in rows], others


@pytest.mark.parametrize('composer', [None, lambda snapshot: BuildComposition()])
@pytest.mark.parametrize('engine', ['native', 'lxml'])
@pytest.mark.parametrize('sort_by,descending,expected', ORDERS)
def test_search_index_follows_the_configured_field(site_root, seo_config, sort_by, descending, expected, engine, composer):
    _write_articles(site_root)
    cli, config = seo_config
    config['engines']['search'] = engine
    _, unsorted_outputs = _published(cli, config, site_root, composer)
    config['search'] = {'sort_by': sort_by, 'descending': descending}
    order, outputs = _published(cli, config, site_root, composer)
    assert order == expected
    assert outputs == unsorted_outputs


def _rows(articles, sort_by, descending):
    written = []
    with TempWorkspace() as workspace:
        order = SearchOrder(workspace, sort_by, descending)
        for position, article in enumerate(articles):
            order.append(article, position)
        order.write(SimpleNamespace(append_item=written.append))
    return written


@pytest.mark.parametrize('descending', [False, True])
@pytest.mark.parametrize('sort_by', ['date', 'modified', 'title'])
@pytest.mark.parametrize('count', [0, 1, 3, 4, 200])
def test_disk_runs_match_one_stable_sort(monkeypatch, sort_by, descending, count):
    monkeypatch.setattr(search_order, '_RUN_ROWS', 4)
    rng = random.Random(f'{sort_by}{descending}{count}')
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    articles = [SimpleNamespace(datetime=start + timedelta(days=rng.randrange(9)),
                                modified=rng.choice(['', '2026-01-02', '2026-01-02T00:00:00Z', '2025-07-01']),
                                title=rng.choice(['', 'Ação', 'acao', 'Zoë', 'zoo'])) for _ in range(count)]
    value = {'date': lambda article: article.datetime, 'modified': lambda article: article.modified[:10],
             'title': lambda article: {'Ação': 'acao', 'Zoë': 'zoe'}.get(article.title, article.title)}[sort_by]
    present = [index for index in range(count) if value(articles[index])]
    missing = [index for index in range(count) if not value(articles[index])]
    expected = sorted(present, key=lambda index: value(articles[index]), reverse=descending) + missing
    assert _rows(articles, sort_by, descending) == expected


def _config(search):
    return deep_merge(json.loads(json.dumps(DEFAULT_CONFIG)), {'search': search})


@pytest.mark.parametrize('search', [
    {'sort_by': None, 'descending': False}, {'sort_by': 'date', 'descending': True},
    {'sort_by': 'modified'}, {'sort_by': 'title'}, {},
])
def test_valid_search_settings(search):
    validate_config(_config(search))


@pytest.mark.parametrize('search', [
    {'sort_by': 'Date'}, {'sort_by': ''}, {'sort_by': 'description'}, {'sort_by': ['date']}, {'sort_by': {}},
    {'sort_by': 1}, {'sort_by': False}, {'sort_by': 'date', 'descending': 1},
    {'sort_by': 'date', 'descending': None}, {'sort_by': 'date', 'descending': 'true'},
    {'descending': True}, {'order': 'date'}, [], None, 'date',
])
def test_invalid_search_settings_are_rejected(search):
    with pytest.raises(ConfigurationError, match='search'):
        validate_config(_config(search))


@pytest.mark.parametrize('seed', [30002, 2026])
def test_fuzz_unknown_sort_fields_are_rejected(seed):
    rng = random.Random(seed)
    for _ in range(64):
        field = ''.join(rng.choices('adeilmotf _-\0é', k=rng.randrange(12)))
        if field in ('date', 'modified', 'title'):
            continue
        with pytest.raises(ConfigurationError, match='search.sort_by'):
            validate_config(_config({'sort_by': field}))


def test_omitted_search_settings_keep_discovery_order(tmp_path):
    path = tmp_path / 'config.json'
    path.write_text('{}')
    assert load_or_create_config(path)['search'] == {'sort_by': None, 'descending': False}


def test_changing_the_order_refreshes_an_incremental_index(site_root, run_sitegen):
    _write_articles(site_root)
    path = site_root / 'config.json'
    config = json.loads(path.read_text())
    seen = []
    for search in ({}, {'sort_by': 'date', 'descending': True}, {}):
        path.write_text(json.dumps({**config, 'search': search}))
        run_sitegen([])
        seen.append([row['title'] for row in json.loads((site_root / 'output/search.json').read_text())])
    assert seen[0] == seen[2] == ['zebra', 'Élan', 'eland', 'apple', 'Zebra']
    assert seen[1] == ['Zebra', 'eland', 'Élan', 'apple', 'zebra']
