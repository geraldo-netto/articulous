"""REVIEW31-095: admitted outputs are rooted once for relative and absolute contexts."""
from pathlib import Path
import random

import pytest

from articulous.asset_mirror import copy_assets
from articulous.config import load_or_create_config, normalize_configuration
from articulous.configuration_contracts import BuildRequest
from articulous.output_admission import admit_output
from articulous.pipeline import BuildCtx, build_ctx_from_config, build_search_section


def _context(output_dir):
    return BuildCtx(Path('content'), Path('xsl'), output_dir, Path('assets'))


@pytest.mark.parametrize('absolute', [False, True])
def test_review31_095_low_level_builders_use_the_configured_output(site_root, absolute):
    config = load_or_create_config(site_root / 'config.json')
    if absolute:
        config = normalize_configuration(config, BuildRequest(), site_root)
    context = build_ctx_from_config(config, False)
    assert context.output_dir.is_absolute() is absolute
    for task in build_search_section([], context, {}):
        task()
    copy_assets(context, {})
    output = site_root / 'output'
    assert sorted(path.name for path in output.iterdir()) == ['assets', 'search.json']
    assert (output / 'assets/style.css').read_bytes() == (site_root / 'assets/style.css').read_bytes()


@pytest.mark.parametrize('seed', [95, 0xC0FFEE])
def test_review31_095_admission_requires_paths_under_output_fuzz(tmp_path, monkeypatch, seed):
    monkeypatch.chdir(tmp_path)
    rng = random.Random(seed)
    for _ in range(100):
        parts = [rng.choice(['a', 'output', 'página', '...', ' ']) for _ in range(rng.randint(1, 5))]
        relative = '/'.join(parts)
        for root in (Path('output'), tmp_path / 'output', Path('nested/output')):
            admitted = admit_output(_context(root), root / relative)
            assert admitted == (tmp_path / root / relative, relative)
            invalid = rng.choice([Path('site') / relative, tmp_path / 'site' / relative, root / '..' / 'site' / relative])
            with pytest.raises(ValueError, match='escapes output_dir'):
                admit_output(_context(root), invalid)
