"""PERF-017: validation-scoped resolution, with fresh identities on each call."""
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import call, patch
import pytest
from articulous import link_resolution, site_validation as validation
from articulous.validation_contracts import ValidationPlan


class ResolutionScope(unittest.TestCase):
    def setUp(self):
        owner = tempfile.TemporaryDirectory()
        self.addCleanup(owner.cleanup)
        self.root = Path(owner.name)
        self.output = self.root / 'output'
        self.output.mkdir()
        self.base = 'https://example.test'
        self.page('<a href="target.html#anchor">target</a>' * 100)
        (self.output / 'target.html').write_text(
            '<html><head><link rel="canonical" href="https://example.test/target.html"></head>'
            '<body><p id="anchor">Target</p></body></html>')
        (self.output / 'search.json').write_text('[]')
        (self.output / 'sitemap.xml').write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>')
        self.plan = ValidationPlan({'index.html': self.base + '/', 'target.html': self.base + '/target.html'},
                                   frozenset(), frozenset(), 'search.json', 'sitemap.xml', {})

    def page(self, body):
        (self.output / 'index.html').write_text(
            '<html><head><link rel="canonical" href="https://example.test/"></head><body>'
            + body + '</body></html>')

    def test_perf017_each_resolved_url_is_computed_once(self):
        with patch.object(link_resolution, '_local_target', wraps=link_resolution._local_target) as resolve:
            result = validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(2, result.html_pages)
        self.assertEqual(2, resolve.call_count, 'PERF-017 repeated target resolution')

    def test_page_physical_identities_are_resolved_once_per_pass(self):
        with patch.object(link_resolution.os.path, 'realpath', wraps=link_resolution.os.path.realpath) as realpath:
            validation.validate_site(self.output, self.base, self.plan)
        for filename in self.plan.page_urls:
            self.assertEqual(realpath.call_args_list.count(call(self.output / filename)), 1)

    def test_perf017_diagnostics_remain_per_reference(self):
        self.page('<base href="https://example.test/"><a href="target.html?x=1#missing">bad</a>' * 2)
        with self.assertRaises(ValueError) as failure:
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(2, str(failure.exception).count('missing fragment'))

    def test_perf017_new_validation_rechecks_symlink_containment(self):
        link = self.output / 'link.html'
        link.symlink_to(self.output / 'target.html')
        self.page('<a href="link.html#anchor">target</a>')
        validation.validate_site(self.output, self.base, self.plan)
        link.unlink()
        outside = self.root / 'outside.html'
        outside.write_text('outside')
        link.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'escapes output'):
            validation.validate_site(self.output, self.base, self.plan)

    def test_perf017_failed_validation_does_not_retain_cache(self):
        retained = []
        original = validation.validate_pages

        def failed(*args):
            original(*args)
            retained.append((args[-1].cache, args[-1].pages))
            raise KeyboardInterrupt

        with patch.object(validation, 'validate_pages', failed), self.assertRaises(KeyboardInterrupt):
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual([({}, {})], retained)

    def test_perf18_fragment_and_query_variants_share_the_path(self):
        source = ''.join(f'<a href="target.html?view={index}#anchor">target</a>' for index in range(100))
        self.page(source)
        with patch.object(link_resolution, '_local_target', wraps=link_resolution._local_target) as resolve:
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(2, resolve.call_count)

    def test_review28_43_redirect_target_checked_once_across_query_and_fragment_variants(self):
        self.plan.redirects['/old.html'] = '/target.html'
        links = ('old.html#anchor', 'old.html#absent', 'old.html#',
                 'old.html?variant=1#missing', 'old.html#absent')
        self.page(''.join(f'<a href="{link}">link</a>' for link in links))
        with patch.object(Path, 'is_file', autospec=True, side_effect=Path.is_file) as exists:
            with self.assertRaises(ValueError) as failure:
                validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(str(failure.exception).splitlines(), [
            'index.html: missing fragment old.html#absent',
            'index.html: missing fragment old.html?variant=1#missing',
            'index.html: missing fragment old.html#absent',
        ])
        self.assertLessEqual(exists.call_args_list.count(call(self.output / 'target.html')), 2)

    def test_review28_43_missing_target_rechecked_on_next_validation(self):
        self.page('<img src="picture.png#x"><img src="picture.png#y">')
        with patch.object(Path, 'is_file', autospec=True, side_effect=Path.is_file) as exists:
            with self.assertRaises(ValueError) as failure:
                validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(str(failure.exception).splitlines(), [
            'index.html: missing picture.png#x', 'index.html: missing picture.png#y',
        ])
        self.assertEqual(exists.call_args_list.count(call(self.output / 'picture.png')), 1)
        (self.output / 'picture.png').touch()
        validation.validate_site(self.output, self.base, self.plan)

    def test_review28_43_aborted_validation_releases_link_cache(self):
        retained = []
        original = validation.check_link

        def interrupt(output, value, page_url, base, redirects, *rest):
            original(output, value, page_url, base, redirects, *rest)
            self.assertTrue(redirects.links)
            retained.append(redirects.links)
            raise KeyboardInterrupt

        with patch.object(validation, 'check_link', interrupt), self.assertRaises(KeyboardInterrupt):
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(retained, [{}])

    def test_review28_43_redirect_outcomes_remain_per_link_and_in_order(self):
        self.plan.redirects.update({
            '/replace': '/target.html#missing',
            '/clear': '/next#',
            '/next': '/target.html',
            '/cycle': '/cycle',
        })
        links = ('/replace#anchor', '/clear#absent', '/cycle#one', '/cycle#two', '/replace#top')
        self.page(''.join(f'<a href="{link}">link</a>' for link in links))
        with self.assertRaises(ValueError) as failure:
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(str(failure.exception).splitlines(), [
            'index.html: missing fragment /replace#anchor',
            'index.html: redirect loop for /cycle',
            'index.html: redirect loop for /cycle',
            'index.html: missing fragment /replace#top',
        ])

    def test_audit1121_21_reuses_only_successful_page_independent_links(self):
        body = '<a href="/target.html#anchor">good</a><a href="/target.html#absent">bad</a>'
        self.page(body)
        (self.output / 'other.html').write_text(
            f'<link rel="canonical" href="{self.base}/other.html">{body}')
        self.plan.page_urls['other.html'] = self.base + '/other.html'
        with patch.object(validation, 'check_link', wraps=validation.check_link) as check:
            with self.assertRaises(ValueError) as failure:
                validation.validate_site(self.output, self.base, self.plan)
        checked = [args[1] for args, _ in check.call_args_list]
        self.assertEqual(checked.count('/target.html#anchor'), 1)
        self.assertEqual(checked.count('/target.html#absent'), 2)
        self.assertEqual(str(failure.exception).count('missing fragment'), 2)

    def test_audit1121_21_eviction_and_base_dependent_references(self):
        self.page('<p id="first"></p><a href="#first">self</a><a href="//">page</a>'
                  '<a href="/target.html#anchor">one</a><a href="/search.json">two</a>'
                  '<a href="/target.html#anchor">one</a>')
        (self.output / 'second.html').write_text(
            f'<link rel="canonical" href="{self.base}/second.html"><a href="#first">missing</a>')
        self.plan.page_urls['second.html'] = self.base + '/second.html'
        with patch.object(link_resolution, '_MAX_LINK_CACHE_ENTRIES', 1):
            with self.assertRaises(ValueError) as failure:
                validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(str(failure.exception), 'second.html: missing fragment #first')

    def test_audit1121_21_explicit_base_never_shares_default_base_results(self):
        self.page('<base href="https://elsewhere.test/"><img src="/absent.png">')
        (self.output / 'second.html').write_text(
            f'<link rel="canonical" href="{self.base}/second.html"><img src="/absent.png">')
        self.plan.page_urls['second.html'] = self.base + '/second.html'
        with self.assertRaises(ValueError) as failure:
            validation.validate_site(self.output, self.base, self.plan)
        self.assertEqual(str(failure.exception), 'second.html: missing /absent.png')

    def test_audit1121_23_parallel_extraction_keeps_callbacks_on_caller(self):
        import threading
        from articulous import html_documents
        pages = 80
        for index in range(pages):
            (self.output / f'p{index:02}.html').write_text(f'<p>{index}</p>')
        caller = threading.get_ident()
        parsing_threads = set()
        observed = []
        parser = html_documents.html.fromstring

        def parse(*args, **kwargs):
            parsing_threads.add(threading.get_ident())
            return parser(*args, **kwargs)

        def inspect_source(source):
            self.assertEqual(caller, threading.get_ident())
            observed.append(source)
            return []

        with patch.object(validation, 'available_cpus', return_value=2), patch.object(html_documents.html, 'fromstring', parse):
            refs = validation.read_pages(self.output, [], inspect_source)
        self.assertEqual(observed, [p.read_bytes() for p in sorted(self.output.glob('*.html'))])
        self.assertEqual(len(refs), pages + 2)
        self.assertNotIn(caller, parsing_threads)

    def test_audit1121_23_parallel_and_serial_preserve_diagnostic_order(self):
        for index in range(65):
            (self.output / f'e{index:02}.html').write_bytes(b'' if index % 3 == 0 else b'<p>ok</p>')
        def warnings(source):
            return ['empty source'] if not source else []
        def inspect(cpus):
            failures = []
            with patch.object(validation, 'available_cpus', return_value=cpus):
                pages = validation.read_pages(self.output, failures, warnings)
            return list(pages.items()), failures
        serial, parallel = inspect(1), inspect(2)
        self.assertEqual(serial, parallel)
        self.assertIn('empty source', parallel[1][0])
        self.assertIn('Document is empty', parallel[1][1])

    def test_audit1121_23_workers_settle_when_checker_raises(self):
        import threading
        for index in range(65):
            (self.output / f'p{index:02}.html').write_bytes(b'<p>ok</p>')
        workers = set()
        parse_batch = validation._parse_batch
        def observe(*args):
            workers.add(threading.current_thread())
            return parse_batch(*args)
        def cancel(_):
            raise KeyboardInterrupt
        with patch.object(validation, 'available_cpus', return_value=2), patch.object(validation, '_parse_batch', observe):
            with self.assertRaises(KeyboardInterrupt):
                validation.read_pages(self.output, [], cancel)
        self.assertTrue(workers)
        self.assertFalse(any(worker.is_alive() for worker in workers))

    def test_audit1121_23_batches_bound_bytes_and_keep_oversize_pages_whole(self):
        sizes = (1, 1024 * 1024 - 1, 2, 1024 * 1024 + 1, 0)
        values = [validation._PageRead(self.output, source=bytes(size)) for size in sizes]
        batches = list(validation._page_batches(values))
        self.assertEqual(batches, [values[:2], values[2:3], values[3:4], values[4:]])
        self.assertEqual(list(validation._page_batches([])), [])


@pytest.mark.parametrize('cpus', [1, 2])
def test_generated_html_encoding_for_declared_and_undeclared_anchors(tmp_path, cpus):
    utf8 = b'<p id="caf\xc3\xa9">UTF-8</p>'
    cases = {
        'utf8': utf8,
        'comment': b'<!-- <meta charset="iso-8859-1"> -->' + utf8,
        'bom': b'\xef\xbb\xbf' + utf8,
        'charset': b'<meta charset="iso-8859-1">' + utf8,
        'http-equiv': b'<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1">' + utf8,
        'legacy': b'<p id="caf\xe9">Legacy</p>',
    }
    for count in range(12):
        for name, source in cases.items():
            (tmp_path / f'{name}-{count}.html').write_bytes(source)
    with patch.object(validation, 'available_cpus', return_value=cpus):
        pages = validation.read_pages(tmp_path, [])
    for name in cases:
        expected = 'cafÃ©' if name in ('charset', 'http-equiv') else 'café'
        assert pages[tmp_path / f'{name}-0.html'].anchors == {expected}


@pytest.mark.parametrize('remove_comments', [False, True])
def test_review31_134_parser_options_survive_encoding_selection(remove_comments):
    from articulous.html_documents import HTMLParsers, parse_html
    from lxml import html

    parsers = HTMLParsers(remove_comments=remove_comments)
    rng = random.Random(31134)
    cases = [(b'ascii', 'ascii'), (b'caf\xe9', 'café'), ('café'.encode(), 'café')]
    for size in (1, 2, 1023, 1024, 1025):
        text = ''.join(rng.choices('éλ🌲', k=size))
        cases.append((text.encode(), text))
        truncated = text.encode()[:-1]
        cases.append((truncated, html.fromstring(b'<p>' + truncated + b'</p>').text))
    for raw, expected in cases:
        page = parse_html(b'<p>' + raw + b'<!--marker--></p>', parsers)
        assert page.text == expected
        assert bool(page.xpath('//comment()')) is not remove_comments


def test_review31_134_batches_reuse_one_parser_pair_per_worker(tmp_path):
    from articulous import html_documents

    sources = (b'<p>ASCII</p>', '<p>café</p>'.encode()) * 2
    batch = [validation._PageRead(tmp_path, source=source) for source in sources]
    with patch.object(html_documents.html, 'fromstring', wraps=html_documents.html.fromstring) as parse:
        worker = validation.local()
        validation._parse_batch(batch, False, worker)
        validation._parse_batch(batch, False, worker)
        validation._parse_batch(batch, False, validation.local())
    parsers = [entry.kwargs['parser'] for entry in parse.call_args_list]
    assert len(set(parsers)) == 4
    assert parsers[:2] == parsers[2:4]
    assert parsers[:4] == parsers[4:8]
    assert parsers[8:10] == parsers[10:]


def test_html_encoding_declaration_probe_handles_processing_instructions_and_malformed_markup():
    from articulous.html_documents import _EncodingDeclaration, _declares_encoding

    assert _declares_encoding(b'<?xml version="1.0" encoding="iso-8859-1"?><p>Valid</p>')
    assert not _declares_encoding(b'<?other instruction?><meta name="viewport" content="width=device-width">')
    with patch.object(_EncodingDeclaration, 'feed', side_effect=AssertionError('malformed declaration')):
        assert _declares_encoding(b'<meta name="viewport" content="width=device-width">')


@pytest.mark.parametrize('declaration', [
    b'<meta charset="utf-8">', b'<?xml version="1.0" encoding="utf-8"?>',
    b'<META HTTP-EQUIV="Content-Type" content="text/html; charset=UTF-8">',
])
def test_encoding_probe_stops_at_declaration_before_large_body(declaration, monkeypatch):
    from articulous import html_documents

    sizes = []
    feed = html_documents._EncodingDeclaration.feed

    def observe(parser, data):
        sizes.append(len(data))
        return feed(parser, data)

    monkeypatch.setattr(html_documents._EncodingDeclaration, 'feed', observe)
    body = '<p>café</p>'.encode() * 20000
    assert html_documents._declares_encoding(declaration + body)
    assert 0 < sum(sizes) <= 4096


@pytest.mark.parametrize('declaration,expected', [
    (b'<meta charset="not-a-charset">', 'café'),
    (b'<meta http-equiv="Content-Type" content="text/html; charset=not-a-charset">', 'café'),
    (b'<meta charset="not-a-charset"><meta charset="iso-8859-1">', 'cafÃ©'),
    (b'<meta charset="not-a-charset" http-equiv="Content-Type" content="charset=iso-8859-1">', 'cafÃ©'),
    (b'\xef\xbb\xbf<meta charset="not-a-charset">', 'café'),
    (b'<meta charset="utf-8">', 'café'),
    (b'<meta charset="windows-1252">', 'cafÃ©'),
])
def test_unsupported_charsets_keep_the_utf8_fallback(declaration, expected):
    from articulous.html_documents import parse_html

    document = parse_html(declaration + '<p id="café">text</p>'.encode())
    assert document.xpath('string(//p/@id)') == expected


def test_unsupported_charset_keeps_native_handling_of_legacy_bytes():
    from articulous.html_documents import parse_html

    document = parse_html(b'<meta charset="not-a-charset"><p id="caf\xe9">text</p>')
    assert document.xpath('string(//p/@id)') == 'café'


def test_seeded_charset_declarations_agree_with_the_native_parser():
    from lxml import html
    from articulous.html_documents import parse_html

    rng = random.Random(31086)
    supported = ('utf-8', 'UTF8', 'latin1', 'windows-1252', 'koi8-r', 'gbk', 'shift_jis')
    body = '<p id="café">text</p>'.encode()
    ignored = 0
    for _ in range(600):
        name = rng.choice(supported)
        if rng.random() < 0.6:
            position = rng.randrange(len(name) + 1)
            name = name[:position] + rng.choice((' ', ';', 'q', '\0', '&#233;', '&#xD800;', "'", '/')) + name[position:]
        form = rng.choice(('<meta charset="{}">', '<meta http-equiv="content-type" content="text/html; charset={}">'))
        raw = form.format(name).encode() + body
        native = html.fromstring(raw)
        unused = native.getroottree().docinfo.encoding == 'ISO-8859-1'
        ignored += unused
        if 'http-equiv' in form and name.strip() in supported:
            native = html.fromstring(form.format(name.strip()).encode() + body)
            unused = False
        expected = 'café' if unused else native.xpath('string(//p/@id)')
        assert parse_html(raw).xpath('string(//p/@id)') == expected, raw
    assert 100 < ignored < 500


def test_encoding_probe_preserves_context_at_feed_boundaries():
    from articulous.html_documents import _declares_encoding

    meta = b'<meta charset="iso-8859-1">'
    for boundary in (1024, 2048, 4096, 8192):
        for offset in range(-len(meta) - 5, 2):
            padding = b' ' * (boundary + offset)
            assert _declares_encoding(padding + meta)
            assert not _declares_encoding(padding + b'<!--' + meta + b'-->')
            assert not _declares_encoding(padding + b'<script>' + meta + b'</script>')
            assert not _declares_encoding(padding + meta[:-1])


def test_parsed_targets_and_publication_prefix_are_reused(tmp_path):
    base = 'https://example.test:8443/caf%C3%A9'
    paths = link_resolution.ValidationPaths(base)
    with (
        patch.object(link_resolution, 'urljoin', wraps=link_resolution.urljoin) as join,
        patch.object(link_resolution, 'urlsplit', wraps=link_resolution.urlsplit) as split,
        patch.object(link_resolution, 'decode_web_url_path', wraps=link_resolution.decode_web_url_path) as decode,
    ):
        for name in ('one.html', 'two.html', 'one.html#fragment'):
            assert validation.resolved_path(tmp_path, name, base, paths) == tmp_path / name.partition('#')[0]
    assert join.call_count == 3
    assert split.call_count == 4
    assert decode.call_args_list.count(call('/caf%C3%A9')) == 1
    assert len(paths.cache) == 2


def test_page_groups_keep_sorted_aliases_and_share_references(tmp_path):
    target = tmp_path / 'middle.html'
    target.write_text('<p id="one">first</p>')
    (tmp_path / 'other.html').write_text('<p id="two">second</p>')
    for name in ('z.html', 'a.html', 'extra.html'):
        (tmp_path / name).symlink_to(target)
    failures = []
    pages = validation.read_pages(tmp_path, failures, planned_paths=('z.html', 'a.html'))
    assert failures == []
    assert [path.name for path in pages] == ['a.html', 'middle.html', 'z.html', 'other.html']
    assert pages[tmp_path / 'a.html'] is pages[target] is pages[tmp_path / 'z.html']
    assert pages[tmp_path / 'other.html'].anchors == {'two'}


def test_hot_navigation_survives_incremental_eviction(tmp_path):
    base = 'https://example.test'
    paths = link_resolution.ValidationPaths(base)
    redirects = link_resolution.RedirectResolver(tmp_path, base, {}, paths)
    (tmp_path / 'menu.html').touch()
    with (
        patch.object(link_resolution, '_MAX_LINK_CACHE_ENTRIES', 3),
        patch.object(link_resolution, '_local_target', wraps=link_resolution._local_target) as resolve,
        patch.object(Path, 'is_file', autospec=True, side_effect=Path.is_file) as exists,
    ):
        for index in range(10):
            for name in ('/menu.html', f'/{index}.html'):
                validation.resolved_path(tmp_path, base + name, base, paths)
                redirects.link(base + name, [], 'index')
                if not redirects.already_verified(name):
                    redirects.remember_rooted_link(name)
            assert len(redirects.verified) <= 3
    assert list(redirects.verified) == ['/8.html', '/menu.html', '/9.html']
    assert resolve.call_count == 11
    assert exists.call_args_list.count(call(tmp_path / 'menu.html')) == 1


def test_high_cardinality_path_and_link_caches_stay_bounded(tmp_path):
    base = 'https://example.test'
    path_cache = {}
    redirects = link_resolution.RedirectResolver(tmp_path, base, {}, path_cache)
    failures = []
    limit = link_resolution._MAX_LINK_CACHE_ENTRIES
    for index in range(limit + 3):
        name = f'/{index}.html'
        redirects.link(base + name + '#x', failures, 'index')
        assert len(redirects.links) <= limit and len(path_cache) <= limit
    assert (len(redirects.links), len(path_cache)) == (limit, limit)
    target = tmp_path / 'last.html'
    target.touch()
    refs = validation.PageReferences((), (), frozenset({'yes'}))
    for fragment in ('yes', 'no', 'yes'):
        validation.check_link(tmp_path, f'/last.html#{fragment}', base, base, redirects, {target: refs}, failures, 'index')
    assert failures == ['index: missing fragment /last.html#no']


def test_review33_059_xml_encoding_probe():
    from articulous.html_documents import _declares_encoding, _html_encoding, parse_html

    rng = random.Random(33059)
    body = '<p id="café"></p>'.encode()
    for quote in ("'", '"'):
        for name in ('utf-8', 'iso-8859-1'):
            pi = f'<?xml version="1.0" encoding={quote}{name}{quote}?>'.encode()
            assert _declares_encoding(pi)
            assert not _html_encoding(pi + body)
    tokens = ['', 'utf-8', '"UTF-8', "''", "'?'", '"wrong-name"']
    tokens.extend('"bad-' + str(rng.getrandbits(64)) + '"' for _ in range(32))
    for token in tokens:
        raw = f'<?xml version="1.0" encoding={token}?>'.encode() + body
        assert _html_encoding(raw) == 'UTF-8'
        assert parse_html(raw).xpath('string(//p/@id)') == 'café'
        assert not _html_encoding(b'\xef\xbb\xbf' + raw)


@pytest.mark.parametrize('count', [63, 64])
def test_parallel_threshold_counts_physical_page_groups(tmp_path, count):
    for index in range(count):
        (tmp_path / f'{index}.html').write_text(f'<p>{index}</p>')
    aliases = [f'alias{i}.html' for i in range(4)]
    for name in aliases:
        (tmp_path / name).symlink_to('0.html')
    calls = []
    failures = []
    with patch.object(validation, 'available_cpus', return_value=2), patch.object(
            validation, 'ThreadPoolExecutor', wraps=validation.ThreadPoolExecutor) as pool:
        pages = validation.read_pages(tmp_path, failures, calls.append, planned_paths=iter(aliases))
    assert pool.call_count == int(count == 64)
    assert len(calls) == count
    assert len(pages) == count + len(aliases)
    assert not failures


def test_fuzz_content_type_charset_parameters():
    from articulous.html_documents import _content_type_charset, parse_html

    rng = random.Random(35035)
    for _ in range(60):
        quote = rng.choice(('', '&quot;', "'"))
        pad = rng.choice(('', ' ', '\t'))
        tail = rng.choice(('', '; other=1', '; profile=x'))
        content = f'text/html; Charset{pad}={pad}{quote}iso-8859-1{quote}{tail}'
        raw = f'<meta http-equiv="Content-type" content="{content}"><p>café</p>'.encode()
        assert parse_html(raw).xpath('string(//p)') == 'cafÃ©'
        assert parse_html(raw.replace(b'iso-8859-1', b'utf-8')).xpath('string(//p)') == 'café'
    for value in ('notcharset=utf-8', 'charset=""', 'charset=utf-8 junk', 'charset="utf-8'):
        assert _content_type_charset({'http-equiv': 'content-type', 'content': value}) is None
