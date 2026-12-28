"""Prepared generation ownership and cleanup boundaries."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from articulous import builds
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
