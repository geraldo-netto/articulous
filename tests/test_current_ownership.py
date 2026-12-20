"""REVIEW28-26: only the current sidecar can establish live output ownership."""
import json

import pytest

from articulous.ownership import ownership_path
from articulous.pipeline import run_build
from articulous.publication import build_site
from test_prepared_build import snapshot


@pytest.mark.parametrize("publisher", [run_build, build_site])
@pytest.mark.parametrize("defect", ["missing", "version1", "generation", "translations", "routes", "incomplete"])
def test_review28_26_requires_current_ownership(site_root, seo_config, publisher, defect):
    cli, config = seo_config
    publisher(cli, config, site_root)
    output = site_root / "output"
    sidecar = ownership_path(output)
    cache = site_root / ".build-cache.json"
    data = json.loads(sidecar.read_text())
    if defect == "missing":
        sidecar.unlink()
    else:
        _damage_ownership(data, defect)
        sidecar.write_text(json.dumps(data))
    (site_root / "content/en/first-post.xml").unlink()
    before = snapshot(output), cache.read_bytes()
    state = sidecar.read_bytes() if sidecar.exists() else None
    with pytest.raises(ValueError, match="restore|empty output"):
        publisher(cli, config, site_root)
    assert (snapshot(output), cache.read_bytes()) == before
    assert (sidecar.read_bytes() if sidecar.exists() else None) == state


def _damage_ownership(data, defect):
    if defect == "version1":
        data.update(version=1, outputs={key: path for path, key in data["paths"].items()})
    elif defect == "incomplete":
        del data["routes"]["article:en:first-post"]
    else:
        del data[defect]


def test_review30_026_rejects_missing_route_policy(site_root, seo_config):
    from random import Random
    from test_composition import page
    from articulous.ownership import load_ownership

    cli, config = seo_config
    extra = page(config, category='excluded')
    run_build(cli, config, site_root, extra_pages=[extra])
    output = site_root / 'output'
    sidecar = ownership_path(output)
    valid = sidecar.read_bytes()
    before = snapshot(output)
    assert load_ownership(output).routes[extra.route.key] == extra.route
    rng = Random(260)
    for count in range(1, 8):
        data = json.loads(valid)
        route = data['routes'][extra.route.key]
        for field in rng.sample(sorted(route), count):
            del route[field]
        sidecar.write_text(json.dumps(data))
        with pytest.raises(ValueError, match='Invalid output route metadata'):
            run_build(cli, config, site_root, extra_pages=[extra])
        assert snapshot(output) == before


def test_review30_026_rejects_complete_route_with_invalid_eligibility(site_root, seo_config):
    cli, config = seo_config
    run_build(cli, config, site_root)
    output = site_root / 'output'
    sidecar = ownership_path(output)
    data = json.loads(sidecar.read_text())
    data['routes']['article:en:first-post']['sitemap'] = 'false'
    sidecar.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Invalid output route metadata'):
        run_build(cli, config, site_root)


def test_review30_027_committed_ownership_cannot_filter_existing_paths(site_root, seo_config):
    from random import Random
    from test_composition import page
    from articulous.ownership import load_ownership

    cli, config = seo_config
    extra = page(config)
    run_build(cli, config, site_root, extra_pages=[extra])
    output = site_root / 'output'
    sidecar = ownership_path(output)
    data = json.loads(sidecar.read_bytes())
    relative = extra.route.output_path
    metadata = (output / relative).stat()
    matching = {relative: [metadata.st_dev, metadata.st_ino]}
    invalid = [matching, {relative: None}, {relative: [0, -1]}, [], '', 0, False, None]
    for identities in Random(27).sample(invalid, len(invalid)):
        sidecar.write_text(json.dumps(data | {'existing': identities}))
        with pytest.raises(ValueError, match='empty publication identities'):
            load_ownership(output)
    sidecar.write_text(json.dumps(data | {'pending': True, 'existing': matching}))
    assert relative not in load_ownership(output).paths
    sidecar.write_text(json.dumps(data))
    assert load_ownership(output).paths[relative] == extra.route.key


def test_review30_028_nested_duplicate_paths_preserve_output(site_root, seo_config):
    from random import Random

    cli, config = seo_config
    run_build(cli, config, site_root)
    output = site_root / 'output'
    sidecar = ownership_path(output)
    valid = sidecar.read_text()
    before = snapshot(output)
    paths = sorted(json.loads(valid)['paths'])
    for path in Random(28).sample(paths, len(paths)):
        key = json.dumps(path)
        invalid = valid.replace(key + ':', key + ': "corrupt", ' + key + ':', 1)
        sidecar.write_text(invalid)
        with pytest.raises(ValueError, match='Invalid output ownership'):
            run_build(cli, config, site_root)
        assert snapshot(output) == before
    sidecar.write_text(valid)
    run_build(cli, config, site_root)
    assert snapshot(output) == before
