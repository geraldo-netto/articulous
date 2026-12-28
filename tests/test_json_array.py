"""Search metadata must be readable by the browser JSON parser."""
import io
import json
import random

import pytest

from articulous import json_array
from articulous.site_validation import validate_search
from articulous.validation_contracts import ValidationPlan


@pytest.mark.parametrize('strict', [False, True])
def test_search_numeric_tokens_across_chunk_boundaries(tmp_path, monkeypatch, strict):
    url = 'https://example.test/'
    plan = ValidationPlan({}, frozenset({url}), frozenset(), 'search.json', 'sitemap.xml', {},
                          require_search_client_rows=strict)
    path = tmp_path / plan.search_path
    row = json.dumps({'url': url, 'title': 'Valid', 'description': '', 'metadata': ['TOKEN']})
    rng = random.Random(31129)
    for token in ('NaN', 'Infinity', '-Infinity'):
        for size in (1, 2, rng.randrange(3, 64), row.index('"TOKEN"') + 2, len(row) + 2):
            monkeypatch.setattr(json_array, '_CHUNK_SIZE', size)
            path.write_text('[' + row.replace('"TOKEN"', token) + ']')
            failures = []
            assert validate_search(tmp_path, plan, failures) == 0
            assert token in failures[0]
            for valid in (json.dumps(token), '-0', '1.7976931348623157e308', '5e-324'):
                path.write_text('[' + row.replace('"TOKEN"', valid) + ']')
                failures = []
                assert validate_search(tmp_path, plan, failures) == 1
                assert failures == []


class _CountedSource(io.StringIO):
    consumed = 0

    def read(self, size: int | None = -1):
        chunk = super().read(size)
        self.consumed += len(chunk)
        return chunk


@pytest.mark.parametrize('size', [1, 7, 64, 1024])
@pytest.mark.parametrize('row', [
    '{!! ', '{"url" 1', '{"url":!', '{"url":1 2', '{"url":[1 2', '{"url":tru!', '{"url":1.x',
    '{"url":"\\x"', '{"url":"\\u12x4"', '{"url":"a\nb"', '{"url":1,}',
])
def test_definite_syntax_errors_stop_reading_early(monkeypatch, size, row):
    monkeypatch.setattr(json_array, '_CHUNK_SIZE', size)
    source = _CountedSource('[{"url":"first"},' + row + ' ' * 40 + 'x' * 500_000)
    rows = json_array.search_rows(source)
    assert next(rows) == {'url': 'first'}
    with pytest.raises(ValueError):
        next(rows)
    assert source.consumed <= 4096


def _rows_or_error(text):
    try:
        return list(json_array.search_rows(io.StringIO(text)))
    except ValueError:
        return None


def _reference_rows(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def test_seeded_truncated_tokens_match_a_complete_read(monkeypatch):
    rng = random.Random(31084)
    values = ('caf\u00e9\U0001f600"\\' * 9, -1.5e-300, -0.0, 10 ** 40, True, False, None, [[], {}, [1, 'x']])
    rejected = 0
    for _ in range(1500):
        monkeypatch.setattr(json_array, '_CHUNK_SIZE', rng.randrange(1, 40))
        rows = [{'url': 'u' * rng.randrange(80), 'value': rng.choice(values)} for _ in range(rng.randrange(1, 4))]
        text = json.dumps(rows, ensure_ascii=rng.random() < 0.5, indent=rng.choice((None, 24)))
        assert _rows_or_error(text) == rows
        position = rng.randrange(1, len(text))
        mutated = text[:position] + rng.choice(('', '!', '"', '\\', ',', '\n')) + text[position + 1:]
        expected = _reference_rows(mutated)
        rejected += expected is None
        assert _rows_or_error(mutated) == expected
    assert 500 < rejected < 1500


def test_stream_reports_full_document_syntax_positions(monkeypatch):
    rng = random.Random(31085)
    for size in (1, 23, 65536):
        monkeypatch.setattr(json_array, '_CHUNK_SIZE', size)
        rows = 1000 if size == 65536 else rng.randrange(1, 20)
        for sep in (',\n', ', ', ',\n  '):
            text = '[\n' + ('{"url":"' + 'é' * 72 + '"}' + sep) * rows + '{"url":}]'
            with pytest.raises(json.JSONDecodeError) as expected:
                json.loads(text)
            with pytest.raises(ValueError) as caught:
                list(json_array.search_rows(io.StringIO(text)))
            assert str(caught.value) == str(expected.value)
