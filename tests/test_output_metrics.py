"""REV-087/REV-089: empty archives and actual UTF-8 accounting."""

from contextlib import redirect_stdout
import gzip
import io
from pathlib import Path
import tempfile
import unittest

import pytest
from articulous import output_metrics as report
from articulous.filesystem import regular_size

REGIONS = (("header", "//header"),)


class SizeReport(unittest.TestCase):
    def test_rev087_empty_missing_and_zero_byte_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for directory in (root / "missing", root):
                with redirect_stdout(io.StringIO()) as output:
                    report.overall(report.scan(directory))
                    report.class_weight(report.scan(directory))
                    report.repeated_markup(report.scan(directory))
                self.assertIn("0 pages", output.getvalue())
            (root / "asset.bin").write_bytes(b"asset")
            (root / "empty.html").write_bytes(b"")
            with redirect_stdout(io.StringIO()) as output:
                report.overall(report.scan(root, regions=REGIONS))
                report.class_weight(report.scan(root, regions=REGIONS))
                report.repeated_markup(report.scan(root, regions=REGIONS))
                report.one_page(root / "empty.html")
            self.assertIn("1 pages", output.getvalue())
            (root / "real.html").write_text(
                '<html><body class="long ' + "x" * 50 + '">Text</body></html>'
            )
            with redirect_stdout(io.StringIO()) as output:
                report.overall(report.scan(root, regions=REGIONS))
                report.class_weight(report.scan(root, regions=REGIONS))
                report.repeated_markup(report.scan(root, regions=REGIONS))
                report.one_page(root / "real.html")
            self.assertIn("2 pages", output.getvalue())
            self.assertIn("recipes ranked by total UTF-8 bytes", output.getvalue())

    def test_rev089_utf8_regions_and_classes_count_bytes(self):
        from unittest.mock import patch
        from lxml import html

        for text in ("ASCII", "ação", "日本語", "🌍"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path = root / "index.html"
                markup = f'<html><head><meta charset="utf-8"></head><body><header class="{text * 50}">{text * 100}</header></body></html>'
                path.write_text(markup, encoding="utf-8")
                tree = html.fromstring(markup)
                header = tree.xpath("//header")[0]
                size = len(html.tostring(header, encoding="utf-8"))
                with (
                    patch.object(
                        report, "megabytes", side_effect=lambda n: f"{n} bytes"
                    ),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    report.repeated_markup(report.scan(root, regions=REGIONS))
                    report.class_weight(report.scan(root, regions=REGIONS))
                self.assertIn(str(size) + " bytes", output.getvalue())
                self.assertIn(
                    str(len((text * 50).encode())) + " bytes", output.getvalue()
                )
                self.assertIn(f"{len((text * 50).encode()):4}b", output.getvalue())
                with redirect_stdout(io.StringIO()) as output:
                    report.one_page(path, regions=REGIONS)
                self.assertIn(f"{size / 1024:7.1f} KiB", output.getvalue())


class MetricsBoundaryTests(unittest.TestCase):
    def test_obs001_machine_readable_metrics_and_single_parse(self):
        import json
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "folder").mkdir()
            page = root / "index.html"
            page.write_text(
                '<html><body class="short"><header>ação</header><p>unclosed'
            )
            with patch.object(
                report.html, "fromstring", wraps=report.html.fromstring
            ) as parse:
                metrics = report.scan(root, regions=REGIONS)
            self.assertEqual(1, parse.call_count)
            self.assertEqual(len(page.read_bytes()), metrics["raw"])
            self.assertEqual(5, metrics["class_bytes"])
            with redirect_stdout(io.StringIO()):
                report.one_page(page, regions=(("missing", "//missing"),))
            self.assertEqual(metrics["raw"], json.loads(json.dumps(metrics))["raw"])

    def test_obs001_invalid_selectors_cannot_modify_artifacts(self):
        import lxml.etree as etree

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            page = root / "index.html"
            page.write_text("<html><body>keep</body></html>")
            before = page.read_bytes()
            with self.assertRaises(etree.XPathEvalError):
                report.scan(root, regions=(("invalid", "["),))
            self.assertEqual(before, page.read_bytes())


def test_review29_08_region_bytes_exclude_following_body_text(tmp_path, capsys):
    path = tmp_path / 'page.html'
    selected = '<header>日<em>🌍</em>é</header>'
    tail = 'outside' * 1024
    path.write_text(f'<html><head><meta charset="utf-8"></head><body>{selected}{tail}</body></html>')
    size = len(selected.encode('utf-8'))
    assert report.scan(tmp_path, regions=REGIONS)['regions']['header'] == size
    report.one_page(path, regions=REGIONS)
    assert f'{size / 1024:7.1f} KiB' in capsys.readouterr().out.splitlines()[-1]


@pytest.mark.parametrize('raw', [b'<!--comment-->', b'<!doctype html>', b'<?editor value?>'])
def test_review28_42_element_free_pages_count_all_bytes(tmp_path, raw):
    empty = tmp_path / 'a.html'
    empty.write_bytes(raw)
    markup = b'<header class="used">ok</header>'
    (tmp_path / 'b.html').write_bytes(markup)
    metrics = report.scan(tmp_path, regions=REGIONS)
    assert sorted(metrics['sizes']) == sorted([len(raw), len(markup)])
    assert metrics['raw'] == len(raw) + len(markup)
    assert metrics['gzip'] == len(gzip.compress(raw, 6)) + len(gzip.compress(markup, 6))
    assert metrics['region_pages'] == {'header': 1}
    assert metrics['class_bytes'] == 4


@pytest.mark.parametrize('raw', [b'<!--comment-->', b'<!doctype html>', b'<?editor value?>'])
def test_review28_42_one_element_free_page_reports_size(tmp_path, raw, capsys):
    page = tmp_path / 'one.html'
    page.write_bytes(raw)
    report.one_page(page, regions=REGIONS)
    assert capsys.readouterr().out.splitlines() == [
        f'{page}: {len(raw)/1024:.0f} KiB raw, {len(gzip.compress(raw, 6))/1024:.0f} KiB estimated gzip',
    ]


def test_audit1121_07_top_recipes_keep_first_seen_ties(tmp_path, capsys):
    body = ''.join(f'<p class="{name * 40}"></p>' for name in 'caedbfé')
    (tmp_path / 'index.html').write_text(f'<meta charset="utf-8"><body>{body}</body>', encoding='utf-8')
    report.class_weight(report.scan(tmp_path))
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in lines[-5:]] == [name * 40 + '...' for name in 'écaed']


@pytest.mark.parametrize('encoding', ['utf-8', 'iso-8859-1'])
def test_output_metrics_use_shared_html_encoding_policy(tmp_path, encoding):
    declaration = '' if encoding == 'utf-8' else '<meta charset="iso-8859-1">'
    classes = 'é' * 40
    header = f'<header class="{classes}">café</header>'
    page = (declaration + header).encode(encoding)
    (tmp_path / 'page.html').write_bytes(page)
    metrics = report.scan(tmp_path, regions=REGIONS)
    assert metrics['raw'] == len(page)
    assert metrics['regions']['header'] == len(header.encode('utf-8'))
    assert metrics['class_bytes'] == len(classes.encode('utf-8'))


def test_scan_releases_page_before_next_read(tmp_path, monkeypatch):
    import weakref

    for index in range(6):
        (tmp_path / f'{index}.html').write_text('<header>page</header>' if index % 2 else ' ')
    parse = report._html_document
    read = Path.read_bytes
    pages = []

    def observe(raw, parsers):
        page = parse(raw, parsers)
        pages.append(weakref.ref(page))
        return page

    def next_read(path):
        assert all(ref() is None for ref in pages)
        return read(path)

    monkeypatch.setattr(report, '_html_document', observe)
    monkeypatch.setattr(Path, 'read_bytes', next_read)
    assert report.scan(tmp_path, regions=REGIONS)['region_pages'] == {'header': 3}
    assert len(pages) == 3


def test_scan_one_stat_per_asset(tmp_path, monkeypatch):
    from collections import Counter

    directory = tmp_path / 'assets'
    directory.mkdir()
    for i in range(512):
        (directory / f'{i}.bin').write_bytes(b'x' * (i % 3))
    (directory / 'missing').symlink_to('absent')
    calls = Counter()
    stat = Path.stat

    def observe(path, **kwargs):
        calls[path] += 1
        return stat(path, **kwargs)

    monkeypatch.setattr(Path, 'stat', observe)
    assert report.scan(tmp_path)['extensions'] == {'.bin': 511}
    assert len(calls) == 515
    assert set(calls.values()) == {1}


def test_scan_compiles_selectors_once_before_enumeration(tmp_path, monkeypatch):
    from unittest.mock import Mock

    compiler = Mock(wraps=report.etree.XPath)
    monkeypatch.setattr(report.etree, 'XPath', compiler)
    report.scan(tmp_path, regions=REGIONS)
    assert compiler.call_count == len(REGIONS)
    compiler.reset_mock()
    for i in range(10):
        (tmp_path / f'{i}.html').write_text('<header>ok</header>')
    regions = (('first', '//header'), ('second', '//header'), ('absent', '//aside'))
    measure = Mock(wraps=report._selector_size)
    monkeypatch.setattr(report, '_selector_size', measure)
    result = report.scan(tmp_path, regions=regions)
    assert measure.call_count == 20
    assert result['region_pages'] == {'first': 10, 'second': 10}
    assert compiler.call_count == 2


def test_counted_serialization_matches_fragment_and_gzip_sizes():
    import random
    from lxml import html

    rng = random.Random(30133)
    for length in (0, 1, 65535, 65536, 65537, 300000):
        raw = rng.randbytes(length)
        assert report._gzip_size(raw) == len(gzip.compress(raw, 6))
        body = 'é 🌍&amp;' * length
        tree = html.fromstring(f'<!--a--><html><body><p>{body}<b>bold</b></p>tail<br></body></html><!--b-->')
        for node in tree.iter():
            expected = html.tostring(node, encoding='utf-8', with_tail=False)
            assert report._region_bytes([node]) == len(expected)


def test_bounded_page_median_preserves_exact_values_and_input_order():
    import random
    from statistics import median

    rng = random.Random(31056)
    for count in (8191, 8192, 8193, 10000):
        for limit in (1, 2, 1024, 1025, 2**64):
            sizes = [rng.randrange(limit) for _ in range(count)]
            original = sizes.copy()
            assert report._page_median(sizes, max(sizes)) == median(original)
            assert sizes == original
    sizes = [0] * 4096 + [2**48] * 4096
    assert report._page_median(sizes, max(sizes)) == 2**47


def test_document_root_region_keeps_html_fragment_serialization():
    root = report.html.document_fromstring('<!DOCTYPE html><html><body>é</body></html>')
    expected = report.html.tostring(root, encoding='utf-8', with_tail=False)
    assert report._region_bytes([root]) == len(expected)


@pytest.mark.parametrize('regular', [True, False])
def test_file_stat_errors_apply_only_to_regular_files(regular):
    from unittest.mock import Mock

    path = Mock()
    path.stat.side_effect = PermissionError('denied')
    path.is_file.return_value = regular
    if regular:
        with pytest.raises(PermissionError, match='denied'):
            regular_size(path)
    else:
        assert regular_size(path) is None


@pytest.mark.parametrize('content', [None, b'', b' ', b'<header>ok</header>'])
def test_invalid_regions_rejected_before_output_access(tmp_path, content):
    import random
    root = tmp_path / 'output'
    page = root / 'index.html'
    if content is not None:
        root.mkdir()
        page.write_bytes(content)
    rng = random.Random(30168)
    for count in (1, 2, 8, 64, *[rng.randint(1, 32) for _ in range(10)]):
        regions = [('header', '//header' + '[' * count)]
        for operation, target in ((report.scan, root), (report.one_page, page)):
            with pytest.raises(report.etree.XPathEvalError, match='Invalid XPath.*header'):
                operation(target, regions=regions)
    assert report.scan(root, regions=REGIONS)['region_pages']['header'] == int(bool(content and content.strip()))


@pytest.mark.parametrize('content', [b'<header>broken', b'<meta charset="iso-8859-1"><header>' + bytes([233]) * 128])
def test_region_percentage_states_raw_denominator(tmp_path, capsys, content):
    path = tmp_path / 'page.html'
    path.write_bytes(content)
    report.one_page(path, regions=REGIONS)
    size = report.scan(tmp_path, regions=REGIONS)['regions']['header']
    assert f'{size / len(content):.0%} (UTF-8 reserialization / raw file bytes)' in capsys.readouterr().out


def test_decoded_class_values_exclude_entity_spelling_and_delimiters(tmp_path, capsys):
    raw = '<meta charset="iso-8859-1"><div class="é&amp;é">'.encode('latin-1')
    (tmp_path / 'x.html').write_bytes(raw)
    metrics = report.scan(tmp_path)
    assert metrics['class_bytes'] == len('é&é'.encode())
    report.class_weight(metrics)
    text = capsys.readouterr().out
    assert 'UTF-8 bytes of decoded class values' in text
    assert f'raw HTML ({5 / len(raw):.0%})' in text


def test_report_ties_keep_same_cutoff_across_opposite_creation_orders(tmp_path, capsys):
    results = []
    for order in ('abcdefg', 'gfedcba'):
        root = tmp_path / order
        for name in order:
            directory = root / name
            directory.mkdir(parents=True)
            (directory / f'asset.{name}').write_bytes(b'x')
            (directory / 'index.html').write_text(f'<p class="{name * 40}"></p>')
        metrics = report.scan(root, regions=[(c, f'//p[@class="{c * 40}"]') for c in order])
        report.overall(metrics)
        report.repeated_markup(metrics)
        report.class_weight(metrics)
        results.append(capsys.readouterr().out)
    assert results[0] == results[1]
    assert 'e' * 40 in results[0] and 'f' * 40 not in results[0]


def test_rank_class_recipes_by_weight_not_length(tmp_path, capsys):
    short, long = 'a' * 40, 'b' * 75
    (tmp_path / 'page.html').write_text(''.join(f'<p class="{name}"></p>' for name in (long, short, short)))
    report.class_weight(report.scan(tmp_path))
    result = capsys.readouterr().out
    assert result.index(short) < result.index(long[:52])


def test_binary_metric_units(tmp_path, capsys):
    assert report.megabytes(1024 ** 2) == '1.0 MiB'
    page = tmp_path / 'page.html'
    page.write_bytes(b'x' * 1024)
    report.overall(report.scan(tmp_path))
    report.one_page(page)
    result = capsys.readouterr().out
    assert 'median 1 KiB, largest 1 KiB' in result
    assert '1 KiB raw' in result


def test_region_selectors_must_return_element_lists(tmp_path):
    import random

    page = tmp_path / 'page.html'
    page.write_text('<header class="a">ok<!--note--></header>')
    rng = random.Random(30169)
    invalid = ['count(//header)', '//@class', '//header/text()', 'false()', '//comment()', '//node()']
    invalid.extend(f'//header[{rng.randint(0, 2)}] | //comment()' for _ in range(12))
    for selector in invalid:
        for operation, target in ((report.scan, tmp_path), (report.one_page, page)):
            with pytest.raises(ValueError, match='Region.*heading') as failure:
                operation(target, regions=(('heading', selector),))
            assert selector in str(failure.value)
    for selector in ('//missing', '//header', '//header[1]'):
        report.scan(tmp_path, regions=(('heading', selector),))
        report.one_page(page, regions=(('heading', selector),))


def test_shared_region_label_sums_bytes_and_counts_pages_once(tmp_path, capsys):
    page = tmp_path / 'page.html'
    content = '<header>a</header><footer>b</footer>'
    page.write_text(content)
    for n in (1, 2, 4, 17):
        regions = [('main', '//header'), ('main', '//footer')] * n
        metrics = report.scan(tmp_path, regions=regions)
        assert metrics['regions']['main'] == len(content) * n
        assert metrics['region_pages']['main'] == 1
        report.one_page(page, regions=regions)
        output = capsys.readouterr().out
        assert output.count('main') == 1
        assert f'{n * 100}%' in output


def test_scan_parser_reuse_across_failures_and_encodings(tmp_path, monkeypatch):
    from unittest.mock import Mock

    factory = Mock(wraps=report.HTMLParsers)
    monkeypatch.setattr(report, 'HTMLParsers', factory)
    pages = [b'<header>caf\xc3\xa9</header>', b'<!-- empty -->',
             b'<meta charset="iso-8859-1"><header>caf\xe9</header>']
    for index, content in enumerate(pages * 25):
        (tmp_path / f'{index}.html').write_bytes(content)
    result = report.scan(tmp_path, regions=REGIONS)
    assert result['regions']['header'] == 50 * len('<header>café</header>'.encode())
    assert factory.call_count == 1
