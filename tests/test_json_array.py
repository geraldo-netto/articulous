"""Search metadata must be readable by the browser JSON parser."""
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
