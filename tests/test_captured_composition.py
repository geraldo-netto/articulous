"""ARCH-006: composition shares captured bytes, routes and lifecycle ownership."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import random

import pytest

from articulous.builds import check_build, prepare_build, render_prepared
from articulous.extensions import BuildComposition, TemplateInput
from articulous.composition_contracts import ExtraArtifact, ExtraPage, Route
from articulous.engines import LxmlEngine, StylesheetCapture


STYLE = b'''<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">
<xsl:include href="../generated.xsl"/><xsl:template match="/">
<html><body><xsl:value-of select="$title"/></body></html></xsl:template></xsl:stylesheet>'''


def test_artifact_composer_captures_only_needed_sources(site_root, seo_config, monkeypatch):
    from articulous import stylesheet_graph
    root = site_root / 'xsl'
    article = root / 'pages/article.xsl'
    unused = root / 'pages/unused.xsl'
    unused.write_bytes(b'x' * (8 * 1024**2))
    (root / 'unrelated').mkdir()
    (root / 'unrelated/loop').symlink_to('loop')
    reads = []
    original = stylesheet_graph.open_regular_file

    def observe(path):
        reads.append(path)
        return original(path)

    def compose(_):
        assert article in reads and unused not in reads
        article.write_bytes(b'<broken')
        return BuildComposition(artifacts=lambda *_: [ExtraArtifact('note.txt', b'captured')])

    monkeypatch.setattr(stylesheet_graph, 'open_regular_file', observe)
    with prepare_build(seo_config[0], seo_config[1], site_root, composer=compose) as prepared:
        staged = render_prepared(prepared)
        assert (staged.root / 'note.txt').read_bytes() == b'captured'
        assert b'First Post' in (staged.root / 'en/articles/first-post/index.html').read_bytes()
    assert reads.count(article) == 1 and unused not in reads


@pytest.mark.parametrize('generated', [False, True])
def test_declared_composer_graph_precedes_callback_and_allows_overlay(site_root, seo_config, generated):
    from articulous.publication import build_site
    root = site_root / 'xsl'
    main = root / 'pages/extra.xsl'
    main.write_bytes(STYLE)
    shared = root / 'generated.xsl'
    sheet = (b'<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
             b'<xsl:variable name="title">before</xsl:variable></xsl:stylesheet>')
    shared.write_bytes(sheet)
    route = Route('page:extra', 'pages', seo_config[1]['site']['base_url'] + '/extra/', 'extra/index.html')
    page = ExtraPage(route, b'<extra/>', main)

    def compose(_):
        main.unlink()
        shared.write_bytes(b'<broken')
        additions = [TemplateInput('generated.xsl', sheet.replace(b'before', b'overlay'))] if generated else []
        return BuildComposition((page,), templates=lambda *_: additions)

    build_site(seo_config[0], seo_config[1], site_root, composer=compose, stylesheet_dependencies=iter([main, main]))
    expected = b'overlay' if generated else b'before'
    assert expected in (site_root / 'output/extra/index.html').read_bytes()


def test_generated_stylesheet_requires_declaration_for_disk_include(site_root, seo_config):
    (site_root / 'xsl/pages/article.xsl').write_bytes(b'<broken')
    source = site_root / 'xsl/generated.xsl'
    source.write_bytes(b'<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                       b'<xsl:variable name="title">captured</xsl:variable></xsl:stylesheet>')
    composition = BuildComposition(templates=lambda *_: (TemplateInput('pages/article.xsl', STYLE),))
    with pytest.raises(ValueError, match='Undeclared stylesheet dependency'):
        check_build(seo_config[0], seo_config[1], site_root, composer=lambda _: composition)
    assert not (site_root / 'output').exists()
    assert not list(site_root.glob('.articulous-stage-*'))
    assert check_build(seo_config[0], seo_config[1], site_root, composer=lambda _: composition,
                       stylesheet_dependencies=(source,)).routes


def test_composer_dependency_input_fuzz(site_root, seo_config):
    rng = random.Random(35007)
    invalid = [None, 42, False, '', Path('.'), Path('..'), Path('/')]
    invalid.extend(Path('x' * rng.randrange(1024) + '\0') for _ in range(12))
    for path in invalid:
        with pytest.raises(ValueError, match='Stylesheet dependencies'):
            check_build(seo_config[0], seo_config[1], site_root, composer=lambda _: pytest.fail(), stylesheet_dependencies=[path])
    with pytest.raises(ValueError, match='require a composer'):
        check_build(seo_config[0], seo_config[1], site_root, stylesheet_dependencies=(Path('index.xsl'),))


def test_arch006_single_snapshot_and_route_aware_template_capture(site_root, seo_config):
    cli, config = seo_config
    saved = []
    def compose(snapshot):
        saved.append(snapshot)
        assert len(list(snapshot.articles("en"))) == 2
        first = next(article for article in snapshot.articles('en') if article.slug == 'first-post')
        route = Route('page:extra', 'pages', config['site']['base_url'] + '/extra/', 'extra/index.html', category='static')
        page = ExtraPage(route, b'<extra/>', site_root / 'xsl/pages/extra.xsl')
        def templates(current, routes):
            assert current is snapshot
            assert any(route.key == 'page:extra' for route in routes)
            assert list(snapshot.articles())
            content = ('<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                       '<xsl:variable name="title">' + first.title + '</xsl:variable></xsl:stylesheet>').encode()
            return (TemplateInput('generated.xsl', content), TemplateInput('pages/extra.xsl', STYLE))
        return BuildComposition((page,), templates)
    with prepare_build(cli, config, site_root, composer=compose) as prepared:
        (site_root / 'content/en/first-post.xml').write_text('<broken')
        staged = render_prepared(prepared)
        with staged.open_artifact('extra/index.html') as artifact:
            assert b'First Post' in artifact.read()
        assert not (site_root / 'xsl/generated.xsl').exists()
    with pytest.raises(ValueError, match='closed'):
        next(saved[0].articles())


def test_arch006_snapshot_all_states_clock_and_reader_cutoff(site_root, seo_config):
    cli, config = seo_config
    path = site_root / 'content/en/first-post.xml'
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    path.write_text(path.read_text().replace('</article>', f'<status>scheduled</status><publish-at>{future}</publish-at></article>'))
    snapshots = []
    readers = []
    def compose(snapshot):
        snapshots.append(snapshot)
        readers.append(snapshot.articles('en'))
        assert next(readers[0]).slug == 'second-post'
        assert next(readers[0]).policy.page is False
        with pytest.raises(ValueError, match='disabled'):
            list(snapshot.articles('disabled'))
        return BuildComposition()
    assert check_build(cli, config, site_root, composer=compose).routes > 0
    with pytest.raises(ValueError, match='closed'):
        next(readers[0])
    assert snapshots[0].captured_at.tzinfo is not None


@pytest.mark.parametrize('composer', [42, lambda _: None])
def test_arch006_invalid_composition_preserves_output(site_root, seo_config, composer):
    cli, config = seo_config
    with pytest.raises(ValueError):
        check_build(cli, config, site_root, composer=composer)
    assert not (site_root / 'output').exists()
    assert not list(site_root.glob('.articulous-stage-*'))


@pytest.mark.parametrize('path', ['', '../escape', '/absolute', 'a//b', 'a\\b'])
def test_arch006_template_input_boundaries(path):
    with pytest.raises(ValueError):
        TemplateInput(path, b'content')


def test_arch006_invalid_contracts_and_duplicate_inputs(site_root, seo_config):
    assert TemplateInput('assets/functions.xsl', b'<sheet/>').path == 'assets/functions.xsl'
    cli, config = seo_config
    item = TemplateInput('generated.xsl', b'<ignored/>')
    def compose(snapshot):
        return BuildComposition(templates=lambda *_: (item, item))
    with pytest.raises(ValueError, match='unique'):
        check_build(cli, config, site_root, composer=compose)


def test_arch006_deferred_engines_enforce_capture_phase(tmp_path):
    capture = StylesheetCapture()
    engine = capture.wrap(LxmlEngine())
    path = tmp_path / 'source.xsl'
    path.write_bytes(b'<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0"/>')
    engine.prepare_stylesheet(path)
    with pytest.raises(ValueError, match='not frozen'):
        engine.resolve_stylesheet_fingerprint(path, '')
    capture.freeze()
    with pytest.raises(ValueError, match='frozen'):
        engine.prepare_stylesheet(path)


def test_arch006_invalid_source_policy_and_capture_failure(site_root, seo_config, monkeypatch):
    from articulous import capture_adapter
    cli, config = seo_config
    (site_root / 'content/en/broken.xml').write_text('<broken')
    def reject(snapshot):
        assert snapshot.invalid_articles == 1
        raise ValueError('source policy rejects invalid articles')
    with pytest.raises(ValueError, match='source policy'):
        check_build(cli, config, site_root, composer=reject)
    def failed_factory(*args):
        raise OSError('capture failed')
    monkeypatch.setattr(capture_adapter, 'article_stream_factory', failed_factory)
    with pytest.raises(OSError, match='capture failed'):
        check_build(cli, config, site_root, composer=lambda _: BuildComposition())
    assert not list(site_root.glob('.articulous-stage-*'))


def test_arch006_template_symlink_target_is_preserved(site_root, seo_config):
    cli, config = seo_config
    manual = site_root / 'manual'
    manual.write_bytes(b'keep')
    (site_root / 'xsl/generated.xsl').symlink_to(manual)
    def compose(snapshot):
        return BuildComposition(templates=lambda *_: (TemplateInput('generated.xsl', b'overwrite'),))
    with pytest.raises(ValueError, match='symlink'):
        check_build(cli, config, site_root, composer=compose)
    assert manual.read_bytes() == b'keep'


@pytest.mark.parametrize('contract,fields', [
    (TemplateInput, {'path': 'good.xsl', 'content': 'not bytes'}),
    (BuildComposition, {'pages': []}),
    (BuildComposition, {'pages': ('bad',)}),
    (BuildComposition, {'templates': 42}),
])
def test_arch006_invalid_public_contracts(contract, fields):
    with pytest.raises(ValueError):
        contract(**fields)


@pytest.mark.parametrize('templates', [lambda *_: ['bad']])
def test_arch006_invalid_template_factory_result(site_root, seo_config, templates):
    cli, config = seo_config
    def compose(snapshot):
        return BuildComposition(templates=templates)
    with pytest.raises(ValueError, match='TemplateInput'):
        check_build(cli, config, site_root, composer=compose)


def test_arch006_external_stylesheet_is_captured_without_relocation(site_root, seo_config):
    cli, config = seo_config
    stylesheet = site_root / 'external.xsl'
    stylesheet.write_bytes(STYLE.replace(b'<xsl:include href="../generated.xsl"/>', b'').replace(b'<xsl:value-of select="$title"/>', b'Captured external resource'))
    route = Route('page:external', 'pages', config['site']['base_url'] + '/external/', 'external/index.html')
    def compose(snapshot):
        return BuildComposition((ExtraPage(route, b'<external/>', stylesheet),))
    with prepare_build(cli, config, site_root, composer=compose, stylesheet_dependencies=(stylesheet,)) as prepared:
        stylesheet.write_bytes(b'<broken')
        with render_prepared(prepared).open_artifact('external/index.html') as artifact:
            assert b'Captured external resource' in artifact.read()


def test_arch009_readonly_source_capture_needs_no_render_or_publication(site_root, seo_config):
    from articulous.builds import capture_site
    cli, config = seo_config
    with capture_site(cli, config, site_root) as snapshot:
        rows = list(snapshot.articles())
        assert rows
        assert rows[0].source_xml in {path.read_bytes() for path in (site_root / 'content').rglob('*.xml')}
    assert not (site_root / 'output').exists()
    assert not (site_root / '.build-cache.json').exists()
    with pytest.raises(ValueError, match='closed'):
        list(snapshot.articles())


@pytest.mark.parametrize('link', [False, True])
def test_review30_051_composition_keeps_external_dependency_base(site_root, seo_config, link):
    cli, config = seo_config
    stylesheet = site_root / 'xsl/pages/external.xsl'
    shared = site_root / 'external-template.xsl'
    shared.write_bytes(b'<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">'
                       b'<xsl:variable name="title">external</xsl:variable></xsl:stylesheet>')
    if link:
        (stylesheet.parent / 'linked.xsl').symlink_to('../../external-template.xsl')
    dependency = b'linked.xsl' if link else b'../../external-template.xsl'
    stylesheet.write_bytes(STYLE.replace(b'../generated.xsl', dependency))
    route = Route('page:external', 'pages', config['site']['base_url'] + '/external/', 'external/index.html')
    page = ExtraPage(route, b'<external/>', stylesheet)
    output = []
    for composer in (None, lambda _: BuildComposition()):
        with prepare_build(cli, config, site_root, extra_pages=[page], composer=composer) as prepared:
            with render_prepared(prepared).open_artifact(route.output_path) as artifact:
                output.append(artifact.read())
    assert output[0] == output[1] and b'external' in output[0]


def test_review30_051_overlay_refuses_circular_symlinks(tmp_path):
    from articulous.stylesheet_graph import StylesheetOverlay

    loop = tmp_path / 'loop.xsl'
    loop.symlink_to('loop.xsl')
    with pytest.raises(ValueError, match='Circular stylesheet dependency'):
        StylesheetOverlay(tmp_path, [loop])


def test_duplicate_template_closes_retained_producer(site_root, seo_config):
    settled = []

    def templates():
        item = TemplateInput('generated.xsl', b'<ignored/>')
        try:
            yield item
            yield item
        finally:
            settled.append(True)

    source = templates()
    composition = BuildComposition(templates=lambda *_: source)
    with pytest.raises(ValueError, match='unique'):
        check_build(seo_config[0], seo_config[1], site_root, composer=lambda _: composition)
    assert settled == [True]
