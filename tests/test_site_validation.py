"""VALID-001: neutral publication URLs, compact DOM-free references and faulty output."""
from articulous.site_validation import local_path
from articulous.validation_contracts import ValidationPlan
from urllib.parse import quote


import json
import pytest
from articulous.site_validation import (
    check_link, read_pages, validate_site,
)


def test_valid001_deployment_prefix_resolves_inside_publication(tmp_path):
    assert local_path(tmp_path, 'https://example.test/blog/caf%C3%A9/?q=1#top', 'https://example.test/blog') == tmp_path / 'café/index.html'



def html_page(canonical, body=''):
    return f'<!doctype html><html><head><meta charset="utf-8"><title>Neutral</title><link rel="canonical" href="{canonical}"></head><body>{body}</body></html>'


@pytest.fixture
def publication(tmp_path):
    base = 'https://example.test/blog'
    (tmp_path / 'index.html').write_text(html_page(base + '/', '<h2 id="café">Target</h2><a name="old">Old</a><template><a href="__url__"><span id="inert">Inert</span></a></template>'))
    (tmp_path / 'old.html').write_text(html_page(base + '/'))
    (tmp_path / 'lookup.json').write_text(json.dumps([{'url': base + '/'}]))
    (tmp_path / 'map.xml').write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>' + base + '/</loc></url></urlset>')
    plan = ValidationPlan({'index.html': base + '/', 'old.html': base + '/'},
                          frozenset({base + '/'}), frozenset({base + '/'}),
                          'lookup.json', 'map.xml', {'/old.html': '/'})
    return tmp_path, base, plan


@pytest.mark.parametrize('name', ['require_canonicals', 'require_search_client_rows'])
def test_review31_130_validation_switches_require_booleans(publication, name):
    from dataclasses import replace
    import random

    _, _, plan = publication
    for flag in (False, True):
        assert getattr(replace(plan, **{name: flag}), name) is flag
    rng = random.Random(31130)
    invalid = [None, 0, 1, 0.0, 1.0, 'true', 'false', '', [], {}]
    invalid.extend(rng.randint(-2**128, 2**128) for _ in range(32))
    for value in invalid:
        with pytest.raises(ValueError, match=name):
            replace(plan, **{name: value})


def test_valid001_neutral_publication_and_dom_lifetime(publication):
    root, base, plan = publication
    result = validate_site(root, base, plan)
    assert (result.html_pages, result.search_entries, result.sitemap_urls) == (2, 1, 1)
    failures = []
    pages = read_pages(root, failures)
    record = pages[root / 'index.html']
    assert all(type(value) is str for value in (*record.canonicals, *record.links, *record.anchors))
    assert 'inert' not in record.anchors
    assert '__url__' not in record.links
    for link in ['#caf%C3%A9', '#old', '#top', '#café:~:text=Target', 'old.html#café', 'https://other.test/absent', 'https://example.test/elsewhere/', 'lookup.json#anything']:
        check_link(root, link, base + '/', base, plan.redirects, pages, failures, 'neutral')
    assert failures == []


@pytest.mark.parametrize('link,expected', [('missing.html', 'missing'), ('#absent', 'fragment'), ('#inert', 'fragment')])
def test_valid001_bad_links(publication, link, expected):
    root, base, plan = publication
    (root / 'index.html').write_text(html_page(base + '/', f'<a href="{link}">Broken</a>'))
    with pytest.raises(ValueError, match=expected):
        validate_site(root, base, plan)


@pytest.mark.parametrize('url', ['https://other.test/blog/', 'http://example.test/blog/', 'mailto:a@example.test', 'https://example.test/blogger/'])
def test_valid001_urls_outside_publication_are_unowned(tmp_path, url):
    assert local_path(tmp_path, url, 'https://example.test/blog') is None


def test_valid001_origin_ports_and_escape(tmp_path):
    assert local_path(tmp_path, 'https://example.test:443/blog', 'https://example.test/blog') == tmp_path / 'index.html'
    with pytest.raises(ValueError, match='dot or empty segments'):
        local_path(tmp_path, 'https://example.test/blog/%2e%2e/secret', 'https://example.test/blog')


@pytest.mark.parametrize('name', ['a#b', 'a?b', 'a%b', 'a%23b', '日本語', 'a b'])
@pytest.mark.parametrize('prefix', ['', '/blog%23name'])
def test_review004_filesystem_routes_are_encoded_before_url_resolution(tmp_path, name, prefix):
    from articulous.site_validation import validate_pages
    base = 'https://example.test' + prefix
    directory = tmp_path / name
    directory.mkdir()
    path = directory / 'index.html'
    canonical = base + '/' + quote(name, safe='') + '/'
    path.write_text(html_page(canonical, '<img src="image.png"><a href="#café">self</a><b id="café">anchor</b>'))
    (directory / 'image.png').write_bytes(b'image')
    plan = ValidationPlan({f'{name}/index.html': canonical}, frozenset(), frozenset(), '', '', {})
    failures = []
    pages = read_pages(tmp_path, failures)
    validate_pages(tmp_path, base, plan, pages, failures)
    assert failures == []
    (directory / 'image.png').unlink()
    validate_pages(tmp_path, base, plan, pages, failures)
    assert failures == [f'{name}/index.html: missing image.png']


def test_review004_encoded_redirect_routes_preserve_fragment_checks(publication):
    root, base, plan = publication
    (root / 'old#name.html').write_text(html_page(base + '/'))
    plan.redirects['/old%23name.html'] = '/'
    failures = []
    pages = read_pages(root, failures)
    check_link(root, 'old%23name.html#café', base + '/', base, plan.redirects, pages, failures, 'encoded')
    assert failures == []
    check_link(root, 'old%23name.html#missing', base + '/', base, plan.redirects, pages, failures, 'encoded')
    assert failures == ['encoded: missing fragment old%23name.html#missing']


@pytest.mark.parametrize('fragment', ['', '#top', '#café'])
@pytest.mark.parametrize('target', ['/old.html', '/missing.html'])
def test_review005_redirect_loops_and_missing_targets(publication, target, fragment):
    root, base, plan = publication
    plan.redirects['/old.html'] = target
    failures = []
    pages = read_pages(root, failures)
    check_link(root, 'old.html' + fragment, base + '/', base, plan.redirects, pages, failures, 'neutral')
    assert failures


@pytest.mark.parametrize('fragment', ['', '#top', '#café'])
def test_review005_valid_redirect_chain_and_cycle(publication, fragment):
    root, base, plan = publication
    (root / 'older.html').write_text(html_page(base + '/'))
    plan.redirects['/older.html'] = '/old.html'
    failures = []
    pages = read_pages(root, failures)
    check_link(root, 'older.html' + fragment, base + '/', base, plan.redirects, pages, failures, 'chain')
    assert failures == []
    plan.redirects['/old.html'] = '/older.html'
    check_link(root, 'older.html' + fragment, base + '/', base, plan.redirects, pages, failures, 'chain')
    assert failures == ['chain: redirect loop for /older.html']


@pytest.mark.parametrize('defect', ['canonical', 'missing-page', 'duplicate-search', 'missing-search', 'duplicate-sitemap', 'foreign-sitemap', 'missing-sitemap', 'invalid-html', 'empty-html'])
def test_valid001_output_fault_controls(publication, defect):
    root, base, plan = publication
    if defect == 'invalid-html':
        with pytest.raises(ValueError, match='HTML parse errors'):
            validate_site(root, base, plan, html_errors=reported_errors)
        return
    corrupt_output(root, base, defect)
    with pytest.raises(ValueError):
        validate_site(root, base, plan)


def corrupt_output(root, base, defect):
    if defect == 'canonical':
        (root / 'index.html').write_text(html_page(base + '/wrong'))
    elif defect == 'missing-page':
        (root / 'old.html').unlink()
    elif defect == 'empty-html':
        (root / 'index.html').write_text('')
    elif defect.endswith('search'):
        entries = [{'url': base + '/'}] * (2 if defect.startswith('duplicate') else 0)
        (root / 'lookup.json').write_text(json.dumps(entries))
    else:
        url = base + '/' if defect.startswith('duplicate') else base + '/missing'
        urls = [url, url] if defect.startswith('duplicate') else [url]
        (root / 'map.xml').write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join('<url><loc>' + value + '</loc></url>' for value in urls) + '</urlset>')


def reported_errors(source):
    return ['injected syntax error']


@pytest.mark.parametrize('data', [{}, [None], [{'url': 4}], [{}]])
def test_valid001_invalid_search_schema(publication, data):
    root, base, plan = publication
    (root / 'lookup.json').write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Search'):
        validate_site(root, base, plan)


def test_valid001_sitemap_shards_and_invalid_indexes(publication):
    root, base, plan = publication
    (root / 'shard.xml').write_bytes((root / 'map.xml').read_bytes())
    (root / 'map.xml').write_text('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>' + base + '/shard.xml</loc></sitemap></sitemapindex>')
    assert validate_site(root, base, plan).sitemap_urls == 1
    for location in [base + '/missing.xml', 'https://outside.test/sitemap.xml', base + '/map.xml']:
        (root / 'map.xml').write_text('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>' + location + '</loc></sitemap></sitemapindex>')
        with pytest.raises(ValueError, match='Sitemap|sitemap'):
            validate_site(root, base, plan)
    (root / 'map.xml').write_text('<unexpected/>')
    with pytest.raises(ValueError, match='Unsupported sitemap'):
        validate_site(root, base, plan)


@pytest.mark.parametrize('url', ['http://localhost:PORT/', 'http://localhost:99999/', 'http://[', 'a%00b.html'])
def test_review28_40_malformed_reference_preserves_other_failures(tmp_path, url):
    from articulous.site_validation import check_link, sitemap_index_targets
    failures = ['other.html: missing file']
    check_link(tmp_path, url, 'http://localhost/page', 'http://localhost', {}, {}, failures, 'page.html')
    assert len(failures) == 2
    assert failures[-1].startswith(f'page.html: invalid link {url}:')  # AUDIT1121-19
    assert list(sitemap_index_targets(tmp_path, 'http://localhost', [url], failures)) == []
    assert url in failures[-1]


@pytest.mark.parametrize('port', [0, 80, 65535])
def test_review28_40_valid_ipv6_and_port_boundaries(tmp_path, port):
    from articulous.site_validation import check_link
    base = f'http://[::1]:{port}'
    (tmp_path / 'real.html').write_text('ok')
    failures = []
    check_link(tmp_path, base + '/real.html', base + '/', base, {}, {}, failures, 'index.html')
    assert failures == []


def test_review28_41_directory_with_html_suffix_preserves_page_validation(publication):
    root, base, plan = publication
    directory = root / 'a-folder.html'
    directory.mkdir()
    (directory / 'child.html').write_text(html_page(base + '/a-folder.html/child.html'))
    plan.page_urls['a-folder.html/child.html'] = base + '/a-folder.html/child.html'
    (root / 'alias-file.html').symlink_to('a-folder.html/child.html')
    (root / 'alias-folder.html').symlink_to('a-folder.html', target_is_directory=True)
    (root / 'dangling.html').symlink_to('absent')
    assert validate_site(root, base, plan).html_pages == 3

    (root / 'outside.html').symlink_to(root.parent, target_is_directory=True)
    (directory / 'child.html').write_text(
        html_page(plan.page_urls['a-folder.html/child.html'], '<a href="absent.html">missing</a>')
    )
    with pytest.raises(ValueError) as errors:
        validate_site(root, base, plan)
    assert str(errors.value).splitlines() == [
        'outside.html: HTML page escapes output',
        'a-folder.html/child.html: missing absent.html',
    ]


@pytest.mark.parametrize('search', [None, '{', '[]]', '{}', '[null]'])
def test_audit1121_02_collects_independent_artifact_failures(publication, search):
    root, base, plan = publication
    (root / 'index.html').write_text(html_page(base + '/', '<a href="missing.html">broken</a>'))
    lookup = root / plan.search_path
    if search is None:
        lookup.unlink()
    else:
        lookup.write_text(search)
    (root / plan.sitemap_path).write_text('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f'<sitemap><loc>{base}/one.xml</loc></sitemap><sitemap><loc>{base}/two.xml</loc></sitemap></sitemapindex>')
    (root / 'one.xml').write_text('<broken')
    (root / 'two.xml').write_text('<unexpected/>')
    with pytest.raises(ValueError) as error:
        validate_site(root, base, plan)
    for name in ('missing.html', 'lookup.json', 'one.xml', 'two.xml'):
        assert name in str(error.value)


@pytest.mark.parametrize('end,problem', [('/start/', 'loop'), ('/absent', 'missing'), ('/#lost', 'fragment'),
                                        ('/%00', 'invalid'), ('/#caf%C3%A9', None), ('/lookup.json', None)])
def test_audit1121_10_validates_unlinked_redirects(publication, end, problem):
    root, base, plan = publication
    plan.redirects.update({'/start/': '/middle/', '/middle/': end})
    if problem is None:
        assert validate_site(root, base, plan).html_pages == 2
    else:
        with pytest.raises(ValueError, match=problem):
            validate_site(root, base, plan)


@pytest.mark.parametrize('length', [1, 2, 5])
def test_audit1121_11_symlink_loops_preserve_other_diagnostics(publication, length):
    root, base, plan = publication
    names = [f'loop-{index}.html' for index in range(length)]
    for index, name in enumerate(names):
        (root / name).symlink_to(names[(index + 1) % length])
    plan.page_urls[names[0]] = base + '/' + names[0]
    (root / 'index.html').write_text(html_page(base + '/', f'<a href="{names[0]}">loop</a><img src="absent.png">'))
    with pytest.raises(ValueError) as failure:
        validate_site(root, base, plan)
    for name in names:
        assert f'{name}: cannot read HTML page' in str(failure.value)
    assert 'missing absent.png' in str(failure.value)


def test_audit1121_18_keeps_disappearing_file_diagnostic(publication, monkeypatch):
    from pathlib import Path
    root, base, plan = publication
    page = root / 'disappearing.html'
    page.write_text('temporary')
    (root / 'index.html').write_text(html_page(base + '/', '<img src="absent.png">'))
    read = Path.read_bytes
    def remove_before_read(path):
        if path == page:
            path.unlink()
        return read(path)
    monkeypatch.setattr(Path, 'read_bytes', remove_before_read)
    with pytest.raises(ValueError) as failure:
        validate_site(root, base, plan)
    assert 'disappearing.html: cannot read HTML page' in str(failure.value)
    assert 'missing absent.png' in str(failure.value)


@pytest.mark.parametrize('route', ['/section', '/section/', '/section/index.html'])
def test_audit1121_20_directory_index_alias_checks_target_fragments(tmp_path, route):
    base = 'https://example.test'
    (tmp_path / 'section').mkdir()
    (tmp_path / 'shared.html').write_text(html_page(base + '/shared.html', '<p id="present">ok</p>'))
    (tmp_path / 'section/index.html').symlink_to('../shared.html')
    failures = []
    pages = read_pages(tmp_path, failures)
    for fragment in ('present', 'absent', '%70resent', 'absent%20anchor'):
        check_link(tmp_path, route + '#' + fragment, base + '/', base, {}, pages, failures, 'page')
    assert failures == [f'page: missing fragment {route}#absent', f'page: missing fragment {route}#absent%20anchor']


def test_fragment_directives_are_split_before_percent_decoding(tmp_path):
    import random
    from urllib.parse import quote
    from articulous.link_resolution import _check_fragment
    from articulous.validation_contracts import PageReferences

    rng = random.Random(60)
    failures = []
    for _ in range(32):
        anchor = 'id' + ''.join(rng.choices('é:z~?%=', k=7))
        literal = anchor + ':~:text=world'
        refs = PageReferences((), (), frozenset({anchor, literal}))
        for raw in (quote(literal, safe=''), quote(anchor, safe='') + ':~:text=world', ':~:text=world'):
            _check_fragment('page.html#' + raw, refs, raw, failures, 'page')
    assert failures == []


def test_planned_html_is_discovered_independently_of_file_extension(publication):
    root, base, plan = publication
    for name in ('another.htm', 'case.HTML', 'extensionless'):
        canonical = f'{base}/{name}'
        plan.page_urls[name] = canonical
        (root / name).write_text(html_page(canonical))
    (root / 'not-planned.htm').write_text('ordinary non-page output')
    assert validate_site(root, base, plan).html_pages == 5
    (root / 'extensionless').unlink()
    with pytest.raises(ValueError, match='extensionless: expected HTML page missing'):
        validate_site(root, base, plan)


def test_review31_131_planned_aliases_survive_one_shot_paths(tmp_path):
    import random

    source = tmp_path / 'real.html'
    source.write_text('<p id="one">page</p>')
    names = ['alias.html', 'café.htm', 'other']
    for name in names:
        (tmp_path / name).symlink_to(source)
    rng = random.Random(31131)
    for count in (0, 1, 2, 16, 65):
        planned = rng.choices(names, k=count)
        failures = []
        pages = read_pages(tmp_path, failures, planned_paths=iter(planned))
        assert failures == []
        assert set(pages) == {source, *(tmp_path / name for name in planned)}
        assert all(page is pages[source] for page in pages.values())
        invalid = rng.choice(['', '../outside', '/absolute', './alias.html', 'a//b'])
        planned.insert(rng.randrange(count + 1), invalid)
        with pytest.raises(ValueError, match='Invalid output path'):
            read_pages(tmp_path, [], planned_paths=iter(planned))


def test_planned_alias_validates_its_own_canonical_and_relative_links(publication, monkeypatch):
    from pathlib import Path

    root, base, plan = publication
    actual = root / 'actual.html'
    actual.write_text(html_page(base + '/actual.html', '<img src="local.png"><div id="anchor"></div>'))
    (root / 'local.png').touch()
    alias = root / 'nested/alias.html'
    alias.parent.mkdir()
    alias.symlink_to(actual)
    plan.page_urls['actual.html'] = base + '/actual.html'
    plan.page_urls['nested/alias.html'] = base + '/nested/alias.html'
    reads = []
    read = Path.read_bytes

    def track(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(Path, 'read_bytes', track)
    with pytest.raises(ValueError) as error:
        validate_site(root, base, plan)
    assert 'nested/alias.html: canonical must be' in str(error.value)
    assert 'nested/alias.html: missing local.png' in str(error.value)
    assert reads.count(actual) == 1

    (alias.parent / 'local.png').touch()
    plan.page_urls['nested/alias.html'] = base + '/actual.html'
    assert validate_site(root, base, plan).html_pages == 4


def test_malformed_url_bytes_cannot_alias_valid_replacement_character(tmp_path):
    import random
    from articulous.validation_contracts import PageReferences

    base = 'https://example.test/blog'
    path = tmp_path / '�%.html'
    path.touch()
    pages = {path: PageReferences((), (), frozenset({'�%'}))}
    valid = '%EF%BF%BD%25.html#%EF%BF%BD%25'
    failures = []
    check_link(tmp_path, valid, base + '/', base, {}, pages, failures, 'index')
    assert failures == []
    rng = random.Random(179)
    malformed = ['%00', '%C0%AF', '%ED%A0%80', '%E2%82', '%', '%G0']
    malformed.extend(f'%{byte:02X}' for byte in rng.sample(range(0x80, 0xC0), 32))
    for encoded in malformed:
        check_link(tmp_path, f'{encoded}%25.html', base + '/', base, {}, pages, failures, 'index')
        assert failures[-1].startswith('index: invalid link')
    check_link(tmp_path, valid.replace('#%EF%BF%BD', '#%FF'), base + '/', base, {}, pages, failures, 'index')
    assert 'invalid UTF-8 percent encoding' in failures[-1]


def test_redirect_target_rejects_invalid_utf8_percent_encoding(tmp_path):
    base = 'https://example.test'
    target = tmp_path / '�.html'
    target.touch()
    failures = []
    redirects = {'/from': '/%FF.html'}
    check_link(tmp_path, '/from', base + '/', base, redirects, {}, failures, 'index')
    assert 'invalid UTF-8 percent encoding' in failures[0]


def test_packaged_search_row_contract_is_explicit_and_checks_field_shapes(publication):
    from dataclasses import replace
    import random
    from articulous.site_validation import validate_search

    root, base, plan = publication
    strict = replace(plan, require_search_client_rows=True)
    path = root / plan.search_path
    rng = random.Random(61)
    valid = {'url': base + '/', 'title': '', 'description': 'description'}
    for tags in (None, [], ['café']):
        path.write_text(json.dumps([dict(valid, tags=tags)]))
        assert validate_search(root, strict, []) == 1
    invalid = [{}, {'title': None}, {'description': []}, {'tags': 'bad'}]
    invalid.extend({'tags': [rng.randrange(100)]} for _ in range(32))
    for fields in invalid:
        row = dict(valid, **fields) if fields else {'url': base + '/'}
        path.write_text(json.dumps([row]))
        failures = []
        assert validate_search(root, strict, failures) == 0
        assert 'SearchClient row' in failures[0]
        assert validate_search(root, plan, []) == 1


_SEARCH_WEB_URLS = (
    'article.html', '../article.html', '/article.html', '?q=café', '#section',
    '//example.test/article.html', 'https://other.test/a b', 'http://example.test/a',
    'https://user:pass@example.test:0/a', 'http://[::1]:65535/a',
    'https://example.test:0000065535/a', 'https://example.test:/a',
    'https://127.1/a', 'https://0x7f.1/a', 'https://café.example/a',
    'https:section.html', 'https:', r'//example.test\article.html',
    'https://１２７。１/a', 'https://﷽.test/a',
)


@pytest.mark.parametrize('url', _SEARCH_WEB_URLS)
def test_packaged_search_accepts_web_destinations_at_publication_base(publication, url):
    from dataclasses import replace

    root, base, plan = publication
    strict = replace(plan, require_search_client_rows=True, search_urls=frozenset({url}))
    (root / plan.search_path).write_text(json.dumps([{'url': url, 'title': '', 'description': ''}]))
    assert validate_site(root, base, strict).search_entries == 1


_SEARCH_BAD_URLS = (
    'ftp://example.test/a', 'data:text/plain,x', 'mailto:x@example.test',
    'blob:https://example.test/id', 'javascript:example()', 'http://[xyz',
    '//[::1]suffix/a', 'http://[fe80::a%25en0]/a', '//', 'http:',
    'http://example.test:a/a', 'https://example.test:-1/a',
    'https://example.test:65536/a', 'https://example.test:9999999999999999/a',
    'http://@/a', 'http://[v1.a]/a', 'https://127.0.0.256/a',
    'https://1.2.3.09/a', 'https://1.2.3.4.5/a', 'https://example.9/a',
    'https://bad%ff.example/a', 'https://b\ud800.example/a',
    'https://bad%00.example/a', 'https://bad%2f.example/a', '\ufeff',
    'https://99999999999999/a', 'https://\u00ad/a', 'https://bad＠.test/a',
)


@pytest.mark.parametrize('url', _SEARCH_BAD_URLS)
def test_packaged_search_rejects_bad_destinations_but_custom_indexes_admit_them(publication, url):
    from dataclasses import replace

    root, base, plan = publication
    custom = replace(plan, search_urls=frozenset({url}))
    strict = replace(custom, require_search_client_rows=True)
    (root / plan.search_path).write_text(json.dumps([{'url': url, 'title': '', 'description': ''}]))
    with pytest.raises(ValueError, match='SearchClient row.*URL'):
        validate_site(root, base, strict)
    assert validate_site(root, base, custom).search_entries == 1


def test_packaged_search_cases_match_the_native_client(publication):
    from pathlib import Path

    from articulous.browser_process import run_owned

    _, base, _ = publication
    client = Path(__file__).resolve().parents[1] / 'articulous/theme_assets/assets/js/search-client.js'
    probe = """
        require(process.argv[1]);
        const [base, urls] = JSON.parse(process.argv[2]);
        const accepted = urls.map(url => {
          try {
            SearchClient.prepareIndex([{url, title: '', description: ''}], base, () => ({}));
            return true;
          } catch {
            return false;
          }
        });
        process.stdout.write(JSON.stringify(accepted));
    """
    urls = _SEARCH_WEB_URLS + _SEARCH_BAD_URLS
    result = run_owned(['node', '-e', probe, str(client), json.dumps([base + '/', urls])])
    assert json.loads(result.stdout) == [True] * len(_SEARCH_WEB_URLS) + [False] * len(_SEARCH_BAD_URLS)


def test_packaged_search_authority_seeded_boundary_fuzz(publication):
    from dataclasses import replace
    import random

    from articulous.site_validation import validate_search

    root, base, plan = publication
    rng = random.Random(101)
    cases = [(f'https://example.test:{port}/', int(port <= 65535))
             for port in rng.sample(range(65472, 65600), 64)]
    cases.extend((f'https://bad%{byte:02X}.test/', 0)
                 for byte in rng.sample(range(0x80, 0xC0), 16))
    for url, expected in cases:
        strict = replace(plan, require_search_client_rows=True, search_urls=frozenset({url}))
        (root / plan.search_path).write_text(json.dumps([{'url': url, 'title': '', 'description': ''}]))
        failures = []
        assert validate_search(root, strict, failures) == expected
        assert bool(failures) != bool(expected)


def test_sitemap_validation_streams_completed_entries_without_a_document_tree(publication):
    from articulous import site_validation

    root, base, plan = publication
    expected = base + '/'
    entries = f'<url><loc>{expected}</loc></url>' * 4097
    path = root / plan.sitemap_path
    path.write_text(f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>')

    failures = []
    assert site_validation.validate_sitemap(root, base, plan, failures, {}) == 4097
    assert failures == ['Duplicate sitemap URLs']
    path.write_text(path.read_text().replace('</urlset>', '<unexpected/></urlset>'))
    assert site_validation.validate_sitemap(root, base, plan, failures, {}) == 4097
    assert any('Unexpected sitemap entry' in failure for failure in failures)


def test_sitemap_stream_retains_order_and_supports_string_path(publication):
    from articulous.site_validation import _sitemap_entries

    root, base, plan = publication
    path = root / plan.sitemap_path
    assert list(_sitemap_entries(str(path))) == ['urlset', base + '/']


def test_sitemap_stream_retains_completed_entries_from_malformed_document(publication):
    from articulous.site_validation import _sitemap_urls

    root, base, plan = publication
    path = root / plan.sitemap_path
    path.write_text(f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f'<url><loc>{base}/</loc></url><unexpected/></urlset>')
    failures = []
    assert list(_sitemap_urls(root, base, path, failures, None)) == [base + '/']
    assert 'Unexpected sitemap entry' in failures[0]


def test_search_rows_stream_across_unicode_and_json_syntax_boundaries(publication, monkeypatch):
    from articulous import json_array, site_validation

    root, base, plan = publication
    monkeypatch.setattr(json_array, '_CHUNK_SIZE', 2)
    raw = json.dumps([{'url': base + '/', 'description': 'café雪 \\ "} [ ]'}], ensure_ascii=False)
    path = root / plan.search_path
    path.write_text(' \r\n' + raw + '\t', encoding='utf-8')
    failures = []
    assert site_validation.validate_search(root, plan, failures) == 1
    assert failures == []
    path.write_text(raw[:-1] + ',' + raw[1:])
    assert site_validation.validate_search(root, plan, failures) == 2
    assert failures == ['Search article set does not match publication policies']


def test_search_stream_rejects_seeded_malformed_array_framing(publication, monkeypatch):
    import random
    from articulous import json_array, site_validation

    root, base, plan = publication
    rng = random.Random(65)
    path = root / plan.search_path
    row = json.dumps({'url': base + '/'})
    for _ in range(32):
        monkeypatch.setattr(json_array, '_CHUNK_SIZE', rng.randrange(1, 25))
        raw = rng.choice([f'[{row},]', f'[{row} {row}]', f'[{row}]x', f'[{row}',
                          f'[{row[:-2]}]', '[null]', '[{"url": 5}]'])
        path.write_text(raw)
        failures = []
        assert site_validation.validate_search(root, plan, failures) == 0
        assert failures and failures[0].startswith(plan.search_path)


def test_page_references_expire_before_search(publication, monkeypatch):
    from articulous import site_validation
    import weakref

    class Pages(dict):
        pass

    read = site_validation._read_pages
    search = site_validation.validate_search
    references = []

    def observe(*args):
        pages = Pages(read(*args))
        references.append(weakref.ref(pages))
        return pages

    def check(*args):
        assert references[0]() is None
        return search(*args)

    monkeypatch.setattr(site_validation, '_read_pages', observe)
    monkeypatch.setattr(site_validation, 'validate_search', check)
    assert validate_site(*publication).html_pages == 2


def test_planned_page_probes_skip_discovered_html(tmp_path, monkeypatch):
    from articulous import site_validation

    for name in ('known.html', 'extra'):
        (tmp_path / name).write_bytes(b'<p>ok</p>')
    (tmp_path / 'alias.html').symlink_to('known.html')
    calls = []
    regular = site_validation._regular_html_alias

    def observe(path):
        calls.append(path.name)
        return regular(path)

    monkeypatch.setattr(site_validation, '_regular_html_alias', observe)
    planned = ('known.html', 'extra', 'missing', 'alias.html', 'extra')
    pages, names = site_validation._output_pages(tmp_path, iter(planned))
    assert calls == ['extra', 'missing']
    assert names == {tmp_path / name for name in planned}
    assert set(pages) == names - {tmp_path / 'missing'}


def test_sitemap_location_comment_boundaries_and_malformed_content(tmp_path):
    from articulous.site_validation import _sitemap_entries

    path = tmp_path / 'map.xml'
    url = 'https://example.test/é'
    template = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url>{}</url></urlset>'
    for index in range(len(url) + 1):
        field = f'<loc> {url[:index]}<!--note-->{url[index:]} </loc>'
        path.write_text(template.format(field))
        assert list(_sitemap_entries(path)) == ['urlset', url]
    for field in ('', '<loc> <!--note--></loc>', '<loc>x<b/>y</loc>', '<loc>a</loc><loc>b</loc>'):
        path.write_text(template.format(field))
        with pytest.raises(ValueError):
            list(_sitemap_entries(path))


def test_search_host_joiners_bidi_and_encoded_labels():
    from articulous.search_destination import check_search_destination
    import random

    rng = random.Random(31157)
    for label in ('café', 'مثال', 'क्‍ष', 'ب‌ب', '😀', '﷽'):
        check_search_destination(f'https://{label}.example/', 'https')
        encoded = label.encode('punycode').decode('ascii')
        check_search_destination(f'https://xn--{encoded}.example/', 'https')
    invalid = ['xא', 'אx', '\u0301a', 'a\u202eb', 'ا‌ا']
    for _ in range(32):
        label = 'a' * rng.randrange(1, 24)
        index = rng.randrange(len(label) + 1)
        invalid.append(label[:index] + rng.choice('\u200c\u200d') + label[index:])
    for label in invalid:
        for host in (label, quote(label), 'xn--' + label.encode('punycode').decode('ascii')):
            with pytest.raises(ValueError):
                check_search_destination(f'https://{host}.test/', 'https')


@pytest.mark.parametrize('field', ['search_path', 'sitemap_path'])
def test_fuzz_planned_artifact_paths(publication, field):
    from dataclasses import replace
    import random

    root, base, plan = publication
    name = getattr(plan, field)
    nested = root / 'nested'
    nested.mkdir()
    (nested / name).symlink_to(root / name)
    validate_site(root, base, replace(plan, **{field: 'nested/' + name}))
    (root / 'outside').symlink_to(root.parent)
    rng = random.Random(35033)
    for prefix in [str(root) + '/', 'outside/', '../', 'nested//', *['./' * rng.randrange(1, 16) for _ in range(8)]]:
        with pytest.raises(ValueError, match='output'):
            validate_site(root, base, replace(plan, **{field: prefix + name}))


def test_fuzz_redirect_paths(publication):
    from dataclasses import replace
    import random

    root, base, plan = publication
    rng = random.Random(35034)
    malformed = [None, 0, '', '//other/', '/bad/../path', '/a\\b', *[str(rng.randrange(100)) for _ in range(10)]]
    for value in malformed:
        for redirects in ({value: '/'}, {'/from': value}):
            with pytest.raises(ValueError, match='invalid redirect'):
                validate_site(root, base, replace(plan, redirects=redirects))
    with pytest.raises(ValueError, match='invalid redirect source'):
        validate_site(root, base, replace(plan, redirects={'/from?query': '/'}))
    validate_site(root, base, replace(plan, redirects={'/from': '/?q#'}))


@pytest.mark.parametrize('redirected', [False, True])
def test_root_redirect_handles_both_deployment_spellings(publication, redirected):
    from articulous.link_resolution import RedirectResolver

    root, base, _ = publication
    redirects = {'/': '/old.html'} if redirected else {}
    resolver = RedirectResolver(root, base, redirects, None)
    for spelling in (base, base + '/'):
        target, _, exists = resolver.link(spelling, [], 'index')
        assert exists and target == root / ('old.html' if redirected else 'index.html')


def test_publication_root_resolution_count_is_independent_of_link_count(publication, monkeypatch):
    from pathlib import Path

    root, base, plan = publication
    original = Path.resolve
    calls = []

    def counted(path, *args, **kwargs):
        if path == root:
            calls.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', counted)
    validate_site(root, base, plan)
    baseline = len(calls)
    calls.clear()
    links = []
    for index in range(250):
        (root / f'{index}.txt').touch()
        links.append(f'<a href="{index}.txt">link</a>')
    (root / 'index.html').write_text(html_page(base + '/', ''.join(links)))
    validate_site(root, base, plan)
    assert len(calls) == baseline


def test_sitemap_canonical_aliases_and_unexpected_duplicates(publication):
    from dataclasses import replace
    from articulous.site_validation import validate_sitemap

    root, base, plan = publication
    names = ['index.html', 'one.html', 'two.html']
    for name in names[1:]:
        (root / name).symlink_to(root / 'index.html')
    urls = {name: base + '/' + name for name in names}
    plan = replace(plan, page_urls=urls, sitemap_urls=frozenset(urls.values()))
    for selected in (list(urls.values()), [base + '/bad'] * 2):
        values = ''.join(f'<url><loc>{value}</loc></url>' for value in selected)
        (root / plan.sitemap_path).write_text(
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{values}</urlset>')
        failures = []
        assert validate_sitemap(root, base, plan, failures) == len(selected)
        if len(selected) == 3:
            assert not failures
        else:
            assert failures[:2] == ['Duplicate sitemap URLs', 'Sitemap URL set does not match publication plan']
            assert len(failures) == 4
