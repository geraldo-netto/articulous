"""ARCH-004: immutable preparation, bounded readers and validation before publication."""
from dataclasses import replace
import random
from unittest.mock import Mock

import pytest

from articulous.builds import (
    check_build, prepare_build, render_prepared, validate_generated,
)
from articulous.pipeline import run_build
from articulous.build_contracts import BuildError, Diagnostic
from articulous.publication import publish_validated
from articulous.transform_contracts import TransformFailure
from test_composition import page


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('render', [False, True])
def test_prepared_resources_released_once(site_root, seo_config, monkeypatch, render):
    from articulous import builds, pipeline

    workspace, routes = builds.TempWorkspace(), builds.RouteCatalog()
    monkeypatch.setattr(builds, 'TempWorkspace', lambda: workspace)
    monkeypatch.setattr(builds, 'RouteCatalog', lambda: routes)
    releases = []
    for owner, name in ((workspace, 'cleanup'), (routes, 'close'),
                        (pipeline, '_close_task_queues'), (pipeline, '_cleanup_stream_projection')):
        release = Mock(wraps=getattr(owner, name))
        monkeypatch.setattr(owner, name, release)
        releases.append(release)

    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        if render:
            render_prepared(prepared)
        prepared.close()
        prepared.close()
    for release in releases:
        release.assert_called_once()


def test_prepared_resources_retry_workspace_cleanup(site_root, seo_config, monkeypatch):
    from articulous import builds

    workspace = builds.TempWorkspace()
    monkeypatch.setattr(builds, 'TempWorkspace', lambda: workspace)
    cleanup = workspace.cleanup

    def retry():
        if attempts.call_count == 1:
            raise OSError('retry cleanup')
        cleanup()

    attempts = Mock(side_effect=retry)
    monkeypatch.setattr(workspace, 'cleanup', attempts)
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        with pytest.raises(OSError, match='retry cleanup'):
            render_prepared(prepared)
    assert attempts.call_count == 2


def test_arch004_preparation_snapshot_and_cleanup(site_root, seo_config):
    cli, config = seo_config
    run_build(cli, config, site_root)
    previous = snapshot(site_root / 'output')
    cache = (site_root / '.build-cache.json').read_bytes()
    with prepare_build(cli, config, site_root, extra_pages=[page(config)]) as prepared:
        assert len(prepared.routes) > 0
        (site_root / 'assets/style.css').write_text('changed after preparation')
        (site_root / 'content/en/first-post.xml').write_text('<broken')
        (site_root / 'xsl/pages/index.xsl').write_text('<broken')
        staged = render_prepared(prepared)
        with staged.open_artifact('assets/style.css') as source:
            assert source.read() == previous['assets/style.css']
        validated = validate_generated(staged)
        validated.assert_unchanged()
        assert snapshot(site_root / 'output') == previous
        assert (site_root / '.build-cache.json').read_bytes() == cache
    assert not staged.root.exists()
    with pytest.raises(ValueError, match='closed'):
        validated.assert_unchanged()


@pytest.mark.parametrize('field', ['only_sections', 'only_langs', 'only_slugs'])
def test_arch004_rejects_partial_builds_before_staging(site_root, seo_config, field):
    cli, config = seo_config
    setattr(cli, field, ['rss' if field == 'only_sections' else 'en'])
    with pytest.raises(ValueError, match='unfiltered'):
        with prepare_build(cli, config, site_root):
            pytest.fail('partial build accepted')
    assert not list(site_root.glob('.articulous-stage-*'))


def test_arch004_validation_diagnostics_and_mutation(site_root, seo_config):
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        warning = Diagnostic('Optional metadata absent', 'warning', 'index.html')
        result = validate_generated(staged, validators=[lambda _: [warning]])
        assert result.diagnostics == (warning,)
        (staged.root / 'rss.xml').write_text('changed')
        with pytest.raises(ValueError, match='changed'):
            result.assert_unchanged()
    assert not (site_root / 'output').exists()


def test_review31_154_validator_type_errors_retain_identity(site_root, seo_config):
    error = TypeError('validator bug')

    def lazy(_):
        yield Diagnostic('warning', 'warning')
        raise error

    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        for validator in (Mock(side_effect=error), lazy):
            with pytest.raises(TypeError) as failure:
                validate_generated(staged, validators=[validator])
            assert failure.value is error
        assert validate_generated(staged).diagnostics == ()


def test_review31_154_validator_return_fuzz():
    from articulous.builds import _validator_diagnostics
    rng = random.Random(31154)
    warning = Diagnostic('optional', 'warning')
    for size in (0, 1, 2, 32):
        valid = [warning] * size
        assert list(_validator_diagnostics(Mock(return_value=iter(valid)), None)) == valid
        for _ in range(8):
            invalid = rng.getrandbits(rng.randrange(1024))
            mixed: list[object] = list(valid)
            mixed.insert(rng.randrange(size + 1), invalid)
            for value in (invalid, iter(mixed)):
                with pytest.raises(BuildError, match='Diagnostic'):
                    list(_validator_diagnostics(Mock(return_value=value), None))


def test_arch004_errors_and_bad_lifecycle(site_root, seo_config):
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        with pytest.raises(ValueError, match='state'):
            render_prepared(prepared)
        with pytest.raises(ValueError, match='missing canonical'):
            validate_generated(staged, validators=[lambda _: [Diagnostic('missing canonical')]])
    with pytest.raises(ValueError, match='severity'):
        Diagnostic('bad', 'other')


@pytest.mark.parametrize('failure', [
    [Diagnostic('API-004 rejected')], ValueError('API-004 callback failed'),
    ['malformed diagnostic'], 42,
])
def test_api004_revalidation_revokes_prior_handle(site_root, seo_config, failure):
    cli, config = seo_config
    validator = Mock(return_value=failure)
    if isinstance(failure, Exception):
        validator.side_effect = failure
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        prior = validate_generated(staged)
        with pytest.raises(ValueError):
            validate_generated(staged, validators=[validator])
        with pytest.raises(ValueError):
            publish_validated(prior)
        assert not (site_root / 'output').exists()
        fresh = validate_generated(staged)
        with pytest.raises(ValueError):
            prior.assert_unchanged()
        publish_validated(fresh)
        assert (site_root / 'output/rss.xml').is_file()


def test_api004_artifact_rejection_revokes_handle_after_restoration(site_root, seo_config):
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        prior = validate_generated(staged)
        artifact = staged.root / 'rss.xml'
        original = artifact.read_bytes()
        artifact.write_bytes(b'changed')
        with pytest.raises(ValueError, match='changed'):
            validate_generated(staged)
        artifact.write_bytes(original)
        with pytest.raises(ValueError):
            prior.assert_unchanged()
        validate_generated(staged).assert_unchanged()


@pytest.mark.parametrize('seed', range(24))
def test_arch004_artifact_path_fuzz(site_root, seo_config, seed):
    cli, config = seo_config
    value = random.Random(seed).choice(['../config.json', '/etc/passwd', 'assets/../rss.xml', 'a\\b', '', 'a//b'])
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        with pytest.raises(BuildError, match='^Invalid artifact path$'):
            with staged.open_artifact(value):
                pytest.fail('unsafe path accepted')


def test_staged_artifact_path_accepts_mirrored_control_characters(site_root, seo_config):
    from articulous.composition_contracts import ExtraArtifact

    cli, config = seo_config
    rng = random.Random(30177)
    controls = [1, 31, 127, *rng.sample(range(2, 31), 10)]
    for code in controls:
        name = f'style{chr(code)}.css'
        (site_root / 'assets' / name).write_bytes(bytes([code]))
        with pytest.raises(ValueError, match='^Invalid output path$'):
            ExtraArtifact(name, b'')
    for code in (32, 126, 128):
        ExtraArtifact(f'style{chr(code)}.css', b'')

    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        for code in controls:
            with staged.open_artifact(f'assets/style{chr(code)}.css') as reader:
                assert reader.read() == bytes([code])
            assert reader.closed


def test_arch004_validator_exception_and_modification(site_root, seo_config):
    cli, config = seo_config
    run_build(cli, config, site_root)
    previous = snapshot(site_root / 'output')
    cache = (site_root / '.build-cache.json').read_bytes()
    def failing(staged):
        raise RuntimeError('validator failed')
    with pytest.raises(RuntimeError, match='validator failed'):
        check_build(cli, config, site_root, validators=[failing])
    def mutate(staged):
        (staged.root / 'new.html').write_text('unvalidated')
    with pytest.raises(ValueError, match='changed'):
        check_build(cli, config, site_root, validators=[mutate])
    assert snapshot(site_root / 'output') == previous
    assert (site_root / '.build-cache.json').read_bytes() == cache


def test_arch004_render_failure_and_lock_release(site_root, seo_config):
    cli, config = seo_config
    invalid = replace(page(config), model=b'<broken')
    with pytest.raises(TransformFailure, match='Start Tag'):
        check_build(cli, config, site_root, extra_pages=[invalid])
    assert check_build(cli, config, site_root).routes > 0
    with prepare_build(cli, config, site_root):
        with pytest.raises(FileExistsError):
            with prepare_build(cli, config, site_root):
                pytest.fail('concurrent writer accepted')


@pytest.mark.parametrize('relative', [None, 42, ['file'], 'C:/file'])
def test_arch004_invalid_artifact_values(site_root, seo_config, relative):
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        with pytest.raises(BuildError, match='^Invalid artifact path$'):
            with staged.open_artifact(relative):
                pytest.fail('invalid value accepted')


def test_arch004_rejects_symlink_output(site_root, seo_config):
    cli, config = seo_config
    target = site_root / 'external'
    target.mkdir()
    (site_root / 'output').symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        check_build(cli, config, site_root)
    assert list(target.iterdir()) == []


@pytest.mark.parametrize('invalid', [None])
@pytest.mark.parametrize('invalid_page', ['invalid'])
def test_arch004_invalid_configuration_and_extra_values(site_root, seo_config, invalid, invalid_page):
    cli, _ = seo_config
    with pytest.raises(ValueError, match='Configuration'):
        check_build(cli, invalid, site_root)
    with pytest.raises(ValueError, match='ExtraPage'):
        check_build(cli, {}, site_root, extra_pages=[invalid_page])


def test_arch005_workspace_swap_never_deletes_replacement(site_root, seo_config):
    cli, config = seo_config
    replacements = []
    def swap(staged):
        workspace = staged.root.parent
        workspace.rename(site_root / 'original-stage')
        workspace.mkdir()
        manual = workspace / 'manual.txt'
        manual.write_text('keep replacement')
        replacements.append(manual)
        raise RuntimeError('validator failed after swap')
    with pytest.raises(RuntimeError, match='validator failed after swap'):
        check_build(cli, config, site_root, validators=[swap])
    assert replacements[0].read_text() == 'keep replacement'
    assert (site_root / 'original-stage/output/rss.xml').exists()


def test_review29_06_failed_fingerprint_leaves_failed_render(site_root, seo_config, monkeypatch):
    from articulous import builds
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        def unreadable(_root, **_kwargs):
            raise OSError('unreadable staged file')
        monkeypatch.setattr(builds, 'tree_fingerprint', unreadable)
        with pytest.raises(OSError, match='unreadable staged file'):
            render_prepared(prepared)
        assert prepared.state == 'failed'


def test_review28_37_rejected_validation_preserves_all_diagnostics(site_root, seo_config):
    from articulous.build_contracts import BuildError
    cli, config = seo_config
    diagnostics = (
        Diagnostic('missing canonical', path='en/a.html'),
        Diagnostic('missing alt text', 'warning', 'images/b.html'),
        Diagnostic('missing canonical', path='fr/c.html'),
        Diagnostic('site-wide error'),
    )
    with pytest.raises(BuildError) as rejected:
        check_build(cli, config, site_root, validators=[
            lambda _: iter(diagnostics[:2]), lambda _: iter(diagnostics[2:]),
        ])
    assert rejected.value.diagnostics == diagnostics
    assert str(rejected.value).splitlines() == [
        'en/a.html: missing canonical', 'fr/c.html: missing canonical', 'site-wide error',
    ]
    assert BuildError('ordinary failure').diagnostics == ()
    assert not (site_root / 'output').exists()


def test_review30_049_reentrant_validation_cannot_publish(site_root, seo_config):
    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        prior = validate_generated(staged)

        def nested(handle):
            with pytest.raises(ValueError, match='already in progress'):
                validate_generated(handle)
            return [Diagnostic('outer validator rejected')]

        with pytest.raises(ValueError, match='outer validator rejected'):
            validate_generated(staged, validators=[nested])
        with pytest.raises(ValueError):
            publish_validated(prior)
        def uncaught(handle):
            validate_generated(handle)

        with pytest.raises(ValueError, match='already in progress'):
            validate_generated(staged, validators=[uncaught])
        assert not (site_root / 'output').exists()
        publish_validated(validate_generated(staged))
        assert (site_root / 'output/rss.xml').is_file()


def test_review30_053_completed_plan_releases_collision_index(site_root, seo_config):
    from articulous.builds import _owned_prepared

    cli, config = seo_config
    with prepare_build(cli, config, site_root) as prepared:
        owner = _owned_prepared(prepared)
        assert not owner.manifest._owners
        count = len(prepared.routes)
        assert len(owner.manifest) == count > 0
        publish_validated(validate_generated(render_prepared(prepared)))
        assert len(prepared.routes) == count


@pytest.mark.parametrize('obstruction', ['missing', 'directory'])
def test_review30_056_validation_checks_regular_artifact_membership_in_walk(site_root, seo_config, monkeypatch, obstruction):
    from articulous import pipeline

    cli, config = seo_config
    run_plan = pipeline._run_plan

    def omit_feed(plan, context):
        run_plan(plan, context)
        feed = context.output_dir / 'rss.xml'
        feed.unlink()
        if obstruction == 'directory':
            feed.mkdir()

    monkeypatch.setattr(pipeline, '_run_plan', omit_feed)
    with prepare_build(cli, config, site_root) as prepared:
        staged = render_prepared(prepared)
        with pytest.raises(ValueError, match='missing a regular artifact: rss.xml'):
            validate_generated(staged)


def test_whole_site_request_precedes_composition(site_root, seo_config):
    from articulous.extensions import BuildComposition
    cli, config = seo_config

    def compose(_):
        cli.only_langs = ['en']
        return BuildComposition()

    with prepare_build(cli, config, site_root, composer=compose) as prepared:
        staged = render_prepared(prepared)
        assert {r.language for r in staged.routes if r.section == 'articles'} == {'en', 'fr'}
        validate_generated(staged)


def test_invalid_diagnostic_stops_validator_immediately(site_root, seo_config):
    def invalid(_):
        yield Diagnostic('valid')
        yield object()
        pytest.fail('consumed beyond invalid diagnostic')

    with prepare_build(seo_config[0], seo_config[1], site_root) as prepared:
        with pytest.raises(BuildError, match='Diagnostic'):
            validate_generated(render_prepared(prepared), validators=[Mock(side_effect=invalid)])


def test_expected_artifacts_report_lexical_first_missing():
    from articulous.builds import _ExpectedArtifacts
    expected = _ExpectedArtifacts(['x/y', 'x-y', 'x0'])
    for path in ('assets/icon.svg', 'z', 'x0'):
        expected.observe(path)
    assert expected.first_missing() == 'x-y'
    expected.observe('x-y')
    assert expected.first_missing() == 'x/y'
    expected.observe('x/y')
    assert expected.first_missing() is None
