"""I18N-002: optional provider/cache/XML/job boundaries, entirely offline."""
from contextlib import contextmanager
import io
import json
import random
import sqlite3
from unittest.mock import patch

import pytest
import lxml.etree as etree
from articulous.backends import translation_http
from articulous.translation_cache import SqliteCache, open_cache
from articulous.translation_client import Translator
from articulous.translation_contracts import TranslationJob, XmlTranslationLayout
from articulous.translation_jobs import (collect_variants, file_budget, pending_jobs, original_resolver,
                                         run_jobs, select_original, validate_languages)
from articulous.translation_xml import mirror_xml
from articulous.markup_contracts import MarkupPolicy


class Provider:
    model = 'fake-model'
    identity = ('fake', 'model', 0.2)

    def post(self, system, user):
        return user.upper()


def prompt(source, target, xml):
    return json.dumps([source, target, xml])


def normalize(value):
    return value.strip()


@contextmanager
def client():
    with open_cache(':memory:') as cache:
        yield Translator(Provider(), cache, prompt, normalize, record_log)


def record_log(*parts):
    pass


def digest(value):
    import hashlib
    return hashlib.sha256(value).hexdigest()[:16]


def test_i18n002_client_cache_identity_and_borrow():
    with client() as translator:
        assert translator.model == 'fake-model'
        assert translator.translate('  ', 'aa', 'bb') == '  '
        assert translator.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert translator.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert translator.calls == translator.cache_hits == 1
        key = translator._key('Prose', 'aa', 'bb')
        translator.cache.put(key, ' ')
        assert translator.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert isinstance(translator.cache, SqliteCache)
        translator.cache.put(key, b'poison')
        assert translator.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert translator._key('Prose', 'aa', 'bb', False) != key
        assert translator.translate('Plain', 'aa', 'bb', False) == 'PLAIN'
    with pytest.raises(sqlite3.ProgrammingError):
        translator.cache.get(key)


@pytest.mark.parametrize('invalid', [-1, True, '2', 1.5])
def test_i18n002_invalid_retry_budget(invalid):
    with open_cache(':memory:') as cache:
        with pytest.raises(ValueError, match='retries'):
            Translator(Provider(), cache, prompt, normalize, record_log, retries=invalid)


@pytest.mark.parametrize('responses', [[TimeoutError('timeout'), 'Fixed'], ['', 'Fixed'], [False, 'Fixed'], ['', '', ''], [ConnectionResetError('reset')] * 3])
def test_i18n002_retry_fault_controls(responses, monkeypatch):
    from articulous import translation_client
    monkeypatch.setattr(translation_client.time, 'sleep', record_log)
    with client() as translator, patch.object(translator.provider, 'post', side_effect=responses):
        expected = 'Fixed' if responses[-1] == 'Fixed' else None
        assert translator.translate('Prose', 'aa', 'bb') == expected
        assert translator.calls == len(responses)


@pytest.mark.parametrize('body', [{}, [], {'choices': []}, {'choices': [None]}, {'choices': [{'message': {'content': None}}]}, {'choices': [{'message': {'content': 4}}]}, {'choices': [{'message': {'content': '  Result  '}}]}])
def test_i18n002_native_provider_schema_and_response_close(body):
    response = io.BytesIO(json.dumps(body).encode())
    provider = translation_http.HttpProvider('http://unused/', 'model', .3, 2)
    assert provider.identity == ('openai-compatible', 'http://unused', 'model', .3)
    with patch.object(translation_http.urllib.request, 'urlopen', return_value=response) as opened:
        if body == {'choices': [{'message': {'content': '  Result  '}}]}:
            assert provider.post('System', 'User') == 'Result'
        else:
            with pytest.raises(translation_http.urllib.error.URLError, match='Invalid translation response'):
                provider.post('System', 'User')
    assert response.closed
    request = opened.call_args.args[0]
    assert request.full_url == 'http://unused/v1/chat/completions'
    assert json.loads(request.data)['stream'] is False


@pytest.mark.parametrize('attributes', [False, True])
@pytest.mark.parametrize('failure', [False, True])
def test_i18n002_mirror_schema_and_failed_provenance(tmp_path, attributes, failure):
    source, target = tmp_path / 'original.xml', tmp_path / 'translated.xml'
    source.write_text('<entry title="Title" description="Description" source-hash="inherited"><title>Title</title><description>Description</description><language>aa</language><source-hash>inherited</source-hash><body> Loose <span>inline</span> end<p>Prose <b>bold</b></p><p> </p><pre title="keep">Code</pre><img alt="Image" title=""/><a href="/path">Link</a><a>Blank</a><pre><a href="/keep">Keep</a></pre><!-- note --></body></entry>')
    layout = XmlTranslationLayout(('title', 'description'), attributes, attributes, 'language', digest)
    with client() as translator, patch.object(translator.provider, 'post', side_effect=empty if failure else echo):
        stats = {'units': 0, 'failed': 0}
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log, rewrite_link=normalize)
    root = etree.parse(str(target)).getroot()
    value = root.get('source-hash') if attributes else root.findtext('source-hash')
    assert value == (None if failure else digest(source.read_bytes()))
    assert root.findtext('language') == 'bb'
    assert root.findtext('body/pre') == 'Code'
    assert bool(stats['failed']) is failure


def echo(system, user):
    return user


def empty(system, user):
    return ''


@pytest.mark.parametrize('change', ['source', 'target', 'late-source'])
def test_rev072_rev073_source_and_target_changes_preserve_target(tmp_path, change):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><title>Title</title><body><p>Prose</p></body></entry>')
    target.write_bytes(b'original')
    layout = XmlTranslationLayout(('title', 'absent'), False, False, None, digest)
    def changed(system, user):
        (source if change == 'source' else target).write_bytes(b'owner edit')
        return user
    with client() as translator:
        if change == 'late-source':
            from articulous import translation_xml
            original = translation_xml.replace_file
            def late(path, writer):
                source.write_text('<entry>Owner edit</entry>')
                return original(path, writer)
            with patch.object(translation_xml, 'replace_file', late), pytest.raises(ValueError, match='source changed'):
                mirror_xml(source, target, 'aa', 'bb', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
        else:
            with patch.object(translator.provider, 'post', side_effect=changed), pytest.raises(ValueError, match='changed'):
                mirror_xml(source, target, 'aa', 'bb', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
    assert target.read_bytes() == (b'owner edit' if change == 'target' else b'original')
    assert not list(tmp_path.glob('.articulous-source-stage-*'))


def test_i18n002_neutral_missing_fields_and_language(tmp_path):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry/>')
    layout = XmlTranslationLayout(('missing',), True, True, 'language', digest)
    with client() as translator:
        mirror_xml(source, target, 'aa', 'bb', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
    assert etree.parse(str(target)).getroot().get('source-hash') == digest(source.read_bytes())


@pytest.mark.parametrize('limit', [-1, True, '1', 1.5])
def test_i18n002_invalid_file_budgets(limit):
    with pytest.raises(ValueError, match='limit'):
        file_budget([], limit)


@pytest.mark.parametrize('languages', ['aa', b'aa', [''], ['..'], ['aa', 'AA'], ['aa', 1], ['aa/bb'], None, False, {}])
def test_i18n002_invalid_language_inputs(languages):
    with pytest.raises(ValueError, match='Languages'):
        validate_languages(languages)


def test_file_budget_iterator_fuzz():
    rng = random.Random(30165)
    for size in (0, 1, 23):
        jobs = list(range(size))
        for limit in (None, 0, 1, size, size + 1, 2**128, *range(2, 10)):
            source = iter(jobs)
            end = limit or size
            assert file_budget(source, limit) == jobs[:end]
            assert list(source) == jobs[end:]
    for invalid in [True, False, 1.0, '1', *[-rng.getrandbits(128) - 1 for _ in range(20)]]:
        source = iter([1])
        with pytest.raises(ValueError, match='limit'):
            file_budget(source, invalid)
        assert next(source) == 1


def test_job_iterables_keep_preflight_and_execution_in_sync(tmp_path):
    jobs = [TranslationJob(tmp_path / 'source', tmp_path / str(i), 'aa', 'bb', str(i)) for i in range(3)]
    completed = []
    with pytest.raises(ValueError, match='Duplicate'):
        run_jobs(iter([*jobs, jobs[0]]), completed.append)
    assert not completed
    run_jobs(iter(jobs), completed.append)
    assert completed == jobs

    def edit_next(job):
        jobs[1].target.write_text('owner edit')
        completed.append(job)

    completed.clear()
    with pytest.raises(ValueError, match='target changed'):
        run_jobs(iter(jobs), edit_next)
    assert completed == jobs[:1]


def test_job_iterator_fuzz(tmp_path):
    rng = random.Random(31135)
    for size in (0, 1, 2, 17):
        jobs = [TranslationJob(tmp_path / 'source', tmp_path / str(i), 'aa', 'bb', str(i)) for i in range(size)]
        for _ in range(12):
            batch = rng.choices(jobs, k=size)
            calls = []
            if len({job.target for job in batch}) < size:
                with pytest.raises(ValueError, match='Duplicate'):
                    run_jobs(iter(batch), calls.append)
                assert not calls
            else:
                run_jobs(iter(batch), calls.append)
                assert calls == batch


def test_i18n002_job_planning_and_queue_fences(tmp_path):
    sources = tmp_path / 'sources'
    (sources / 'aa').mkdir(parents=True)
    source = sources / 'aa/item.xml'
    source.write_text('source')
    assert collect_variants(sources, ['aa', 'bb']) == {'item.xml': {'aa': source}}
    jobs = [TranslationJob(source, tmp_path / f'{index}.xml', 'aa', 'bb', str(index)) for index in range(3)]
    assert file_budget(jobs, None) == file_budget(jobs, 0) == jobs
    assert file_budget(jobs, 1) == jobs[:1]
    assert file_budget(jobs, 10) == jobs
    jobs[0].target.write_text('handwritten')
    jobs[1].target.write_text('current')
    assert pending_jobs(jobs, generated, current) == jobs[2:]
    assert pending_jobs(jobs, generated, current, force=True) == jobs[1:]
    jobs[1].target.write_text('stale')
    assert pending_jobs(jobs, generated, current) == jobs[1:]
    completed = []
    run_jobs(jobs, completed.append)
    assert completed == jobs
    with pytest.raises(ValueError, match='Duplicate'):
        run_jobs([jobs[0], jobs[0]], completed.append)
    def edit_next(job):
        jobs[1].target.write_text('owner edit')
    with pytest.raises(ValueError, match='target changed'):
        run_jobs(jobs, edit_next)


def generated(path):
    return path.read_text() != 'handwritten'


def current(job):
    return job.target.read_text() == 'current'


def test_i18n002_original_selection_and_confinement(tmp_path):
    source, mirror = tmp_path / 'original', tmp_path / 'mirror'
    source.write_text('source')
    mirror.write_text('mirror')
    def read(path):
        return ('aa', None) if path == source else ('bb', source)
    resolve = original_resolver(tmp_path, read)
    assert select_original({'bb': mirror}, 'bb', resolve) == ('aa', source)
    assert select_original({'aa': source, 'bb': mirror}, 'aa', resolve) == ('aa', source)
    with pytest.raises(ValueError, match='unavailable'):
        select_original({}, 'aa', resolve)
    with pytest.raises(ValueError, match='escapes'):
        original_resolver(tmp_path / 'elsewhere', read)(source)
    assert original_resolver(tmp_path, no_origin)(mirror) is None
    def cyclic(path):
        return 'bb', path
    assert original_resolver(tmp_path, cyclic)(mirror) is None
    assert resolve(tmp_path / 'missing') is None


def no_origin(path):
    return None


def test_i18n002_unresolvable_variant(tmp_path):
    with pytest.raises(ValueError, match='unavailable'):
        select_original({'aa': tmp_path / 'missing'}, 'aa', no_origin)


def test_i18n002_one_prompt_snapshot_per_request():
    prompts = []
    def changing_prompt(source, target, xml):
        prompts.append(str(len(prompts)))
        return prompts[-1]
    with open_cache(':memory:') as cache:
        translator = Translator(Provider(), cache, changing_prompt, normalize, record_log)
        assert translator.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert len(prompts) == 1, 'I18N-002: cache identity and provider must use the same prompt snapshot'


@pytest.mark.parametrize('char', [chr(code) for code in (*range(9), 11, 12, *range(14, 32), 0xd800, 0xfffe, 0xffff)])
def test_review28_59_reject_invalid_xml_before_cache(char):
    with client() as translator, patch.object(translator.provider, 'post', side_effect=['a' + char + 'b', 'ok\t\U00010000']):
        assert translator.translate('x', 'en', 'fr', False) == 'ok\t\U00010000'
        assert translator.translate('x', 'en', 'fr', False) == 'ok\t\U00010000'
        assert translator.calls == 2


def test_review28_59_evict_legacy_xml_poison():
    with client() as translator:
        translator.cache.put(translator._key('old', 'en', 'fr', False), 'bad\x0breply')
        assert translator.translate('old', 'en', 'fr', False) == 'OLD'
        assert translator.calls == 1 and translator.cache_hits == 0


def test_review29_23_provider_only_receives_text_inside_body(tmp_path):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><body>inside <b>nested</b> inner tail</body> outside tail </entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    with client() as translator, patch.object(translator.provider, 'post', wraps=translator.provider.post) as post:
        mirror_xml(source, target, 'en', 'fr', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
        assert [call.args[1].strip() for call in post.call_args_list] == ['inside', 'nested', 'inner tail']
    body = etree.parse(str(target)).find('body')
    assert ''.join(body.itertext()) == 'INSIDE NESTED INNER TAIL'
    assert body.tail == ' outside tail '


def test_review29_25_commented_scalar_metadata_and_provenance(tmp_path):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><title><!--begin-->Café <!--inner-->news</title>'
                      '<lang><!--locale-->en</lang><translated-from><!--origin-->old</translated-from></entry>')
    layout = XmlTranslationLayout(('title',), False, False, 'lang', digest)
    with client() as translator:
        mirror_xml(source, target, 'en', 'fr', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
    tree = etree.parse(str(target))
    assert tree.xpath('string(/entry/title)') == 'CAFÉ NEWS'
    assert tree.xpath('string(/entry/lang)') == 'fr'
    assert tree.xpath('string(/entry/translated-from)') == 'en'
    assert [node.text for node in tree.xpath('//comment()')] == ['begin', 'inner', 'locale', 'origin']
    assert tree.findtext('source-hash') == digest(source.read_bytes())


@pytest.mark.parametrize('field', ['title', 'lang', 'translated-from'])
def test_review29_25_reject_non_scalar_xml_fields(tmp_path, field):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text(f'<entry><{field}>a<b>b</b>c</{field}></entry>')
    target.write_bytes(b'prior')
    layout = XmlTranslationLayout(('title',), False, False, 'lang', digest)
    with client() as translator, pytest.raises(ValueError, match=f'<{field}> must contain text only'):
        mirror_xml(source, target, 'en', 'fr', translator, {'units': 0, 'failed': 0}, layout, MarkupPolicy(), record_log)
    assert target.read_bytes() == b'prior'


def test_review28_47_configured_identifiers_preserve_translation_paths(tmp_path):
    from copy import deepcopy
    from articulous.config import DEFAULT_CONFIG, validate_config

    codes = ['en', 'pt_BR', 'en_US', 'zh-Hant', 'x_1-2']
    config = deepcopy(DEFAULT_CONFIG)
    config['site'].update(languages=codes, default_language='en')
    validate_config(config)
    paths = {}
    for code in codes:
        directory = tmp_path / code
        directory.mkdir()
        paths[code] = directory / 'entry.xml'
        paths[code].write_text('article')
    assert collect_variants(tmp_path, tuple(codes)) == {'entry.xml': paths}
    assert original_resolver(tmp_path, lambda _: ('pt_BR', None))(paths['pt_BR']) == ('pt_BR', paths['pt_BR'])


@pytest.mark.parametrize('pair', [('en', 'EN'), ('pt_BR', 'PT_br')])
def test_review28_47_config_rejects_case_collisions_before_build(pair):
    from copy import deepcopy
    from articulous.config import DEFAULT_CONFIG, validate_config

    config = deepcopy(DEFAULT_CONFIG)
    config['site'].update(languages=list(pair), default_language=pair[0])
    with pytest.raises(ValueError, match='duplicates'):
        validate_config(config)
    with pytest.raises(ValueError):
        validate_languages(pair)


def test_review28_60_skip_protected_blocks_but_translate_attributes_and_literals(tmp_path):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><body><p> <img src="pic" alt="Alt"/> </p>'
                      '<li><b><code>stay</code></b></li><p>&lt;z1/&gt;</p>'
                      '<p><b>word</b> tail</p></body></entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    def translate(system, text):
        return {'Alt': 'Texte', '&lt;z1/&gt;': 'literal &lt;z1/&gt;',
                '<z1>word</z1> tail': '<z1>mot</z1> fin'}.get(text, '')
    with client() as translator, patch.object(translator.provider, 'post', side_effect=translate) as requests:
        mirror_xml(source, target, 'en', 'fr', translator, stats, layout, MarkupPolicy(), record_log)
    assert [call.args[1] for call in requests.call_args_list] == [
        '&lt;z1/&gt;', '<z1>word</z1> tail', 'Alt']
    assert stats == {'units': 3, 'failed': 0}
    entry = etree.parse(str(target))
    assert entry.findtext('source-hash') == digest(source.read_bytes())
    assert entry.find('body/p/img').get('alt') == 'Texte'
    assert entry.findtext('body/li/b/code') == 'stay'
    assert entry.findtext('body/p[2]') == 'literal <z1/>'


@pytest.mark.parametrize('retries', [0, 2])
@pytest.mark.parametrize('fault', [TimeoutError('offline'), ''])
def test_review28_61_only_real_retries_are_announced_or_delayed(retries, fault):
    messages = []
    with open_cache(':memory:') as cache:
        translator = Translator(Provider(), cache, prompt, normalize, messages.append, retries=retries)
        with patch.object(translator.provider, 'post', side_effect=[fault] * (retries + 1)), \
                patch('articulous.translation_client.time.sleep') as sleep:
            assert translator.translate('Original', 'en', 'fr') is None
    assert translator.calls == retries + 1
    assert len(messages) == retries + 1
    assert [message.split('; retry ')[-1] for message in messages[:-1]] == [
        str(number) for number in range(1, retries + 1)]
    assert 'retry' not in messages[-1]
    assert ('endpoint error' if isinstance(fault, TimeoutError) else 'empty translation') in messages[-1]
    assert [call.args for call in sleep.call_args_list] == [(2,)] * (retries if isinstance(fault, TimeoutError) else 0)


def test_audit1121_06_resolves_each_provenance_hop_once(tmp_path, monkeypatch):
    from pathlib import Path
    paths = [tmp_path / name for name in ('fr.xml', 'en.xml')]
    for path in paths:
        path.touch()
    calls = []
    resolve = Path.resolve

    def counted(path):
        calls.append(path)
        return resolve(path)

    monkeypatch.setattr(Path, 'resolve', counted)
    def origin(path):
        return ('en', paths[1]) if path == paths[0] else ('en', None)
    assert original_resolver(tmp_path, origin)(paths[0]) == ('en', paths[1])
    assert calls == [tmp_path, *paths]


def test_audit1121_14_sorts_only_xml_variants(tmp_path, monkeypatch):
    from articulous import translation_jobs
    directory = tmp_path / 'en'
    directory.mkdir()
    for name in ('b.xml', 'extra.txt', 'a.xml', 'other.png'):
        (directory / name).touch()
    (directory / 'folder.xml').mkdir()
    ordered_sizes = []
    def observe(values):
        ordered = sorted(values)
        ordered_sizes.append(len(ordered))
        return ordered
    monkeypatch.setattr(translation_jobs, 'sorted', observe, raising=False)
    assert list(collect_variants(tmp_path, ['en'])) == ['a.xml', 'b.xml']
    assert ordered_sizes == [2]


def test_translation_job_aliases_fail_before_any_callback(tmp_path):
    import random

    target = tmp_path / 'item.xml'
    nested = tmp_path / 'nested'
    nested.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(tmp_path, target_is_directory=True)
    job = TranslationJob(target, target, 'aa', 'bb', 'one')
    execute = []
    rng = random.Random(30)
    for count in range(1, 25):
        parts = rng.choices(['nested/..', 'alias'], k=count)
        duplicate = TranslationJob(target, tmp_path.joinpath(*parts, 'item.xml'), 'aa', 'bb', 'two')
        with pytest.raises(ValueError, match='Duplicate translation target'):
            run_jobs([job, duplicate], execute.append)
    assert execute == []
    distinct = TranslationJob(tmp_path / 'other.xml', nested / 'item.xml', 'aa', 'bb', 'two')
    run_jobs([job, distinct], execute.append)
    assert execute == [job, distinct]


def test_namespaced_markup_protects_opaque_subtrees(tmp_path):
    source, target = tmp_path / 'original.xml', tmp_path / 'translated.xml'
    source.write_text('''<entry><body xmlns:h="urn:html"><h:p>Visible <h:a href="/link">link</h:a>
      <svg xmlns="urn:svg"><text title="protected">keep</text><a href="/keep">stay</a></svg>
      </h:p><h:p title="title">More</h:p><h:pre><h:p>Opaque</h:p></h:pre></body></entry>''')
    before = etree.parse(str(source))
    ns = {'h': 'urn:html', 's': 'urn:svg'}
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with client() as translator, patch.object(translator.provider, 'post', side_effect=echo) as sent:
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log,
                   rewrite_link=lambda href: '/rewritten' + href)
    assert all('protected' not in call.args[1] and 'Opaque' not in call.args[1] for call in sent.call_args_list)
    after = etree.parse(str(target))
    assert after.find('.//h:a', ns).get('href') == '/rewritten/link'
    assert etree.tostring(after.find('.//s:svg', ns), with_tail=False) == etree.tostring(before.find('.//s:svg', ns), with_tail=False)


@pytest.mark.parametrize('contents,expected', [
    ('left<hash>1</hash>mid<hash>2</hash>right', '<x>leftmidright</x>'),
    ('<b/>left<hash>1</hash>right<b/>tail', '<x><b/>leftright<b/>tail</x>'),
    ('left<b/>right', '<x>left<b/>right</x>'),
])
def test_clearing_translation_hash_preserves_surrounding_text(contents, expected):
    from articulous.translation_xml import clear_hash

    root = etree.fromstring(f'<x hash="old">{contents}</x>')
    clear_hash(root, 'hash')
    assert etree.tostring(root, encoding='unicode') == expected


@pytest.mark.parametrize('reverse', [False, True])
def test_original_selection_rejects_conflicts_and_deduplicates_aliases(tmp_path, reverse):
    first, second = tmp_path / 'first.xml', tmp_path / 'second.xml'
    first.touch()
    second.touch()
    alias = tmp_path / 'alias.xml'
    alias.symlink_to(first)
    paths = [first, second]
    if reverse:
        paths.reverse()
    def resolve(path):
        return 'en', path
    with pytest.raises(ValueError, match='Conflicting.*en'):
        select_original(dict(en=paths[0], fr=paths[1]), 'en', resolve)
    assert select_original(dict(en=first, fr=alias), 'en', resolve) == ('en', first)


def test_original_selection_resolves_once_per_variant_and_falls_back_lexically(tmp_path):
    original = tmp_path / 'a'
    alias = tmp_path / 'alias'
    alias.symlink_to(original)
    variants = {'fr': tmp_path / 'b', 'it': alias, 'de': original}
    resolved = []
    resolve = type(original).resolve

    def track(path):
        resolved.append(path)
        return resolve(path)

    with patch.object(type(original), 'resolve', track):
        found = select_original(variants, 'missing', lambda p: ('en' if p.name == 'b' else 'de', p))
    assert found == ('de', alias)
    assert resolved == list(variants.values())


def test_cached_provider_result_is_normalized_once_per_use():
    with open_cache(':memory:') as cache:
        lower = Translator(Provider(), cache, prompt, lambda value: value.lower() + '!', record_log)
        upper = Translator(Provider(), cache, prompt, str.upper, record_log)
        assert lower.translate('Original', 'aa', 'bb') == 'original!'
        assert lower.translate('Original', 'aa', 'bb') == 'original!'
        assert upper.translate('Original', 'aa', 'bb') == 'ORIGINAL'
        assert (lower.calls, lower.cache_hits, upper.calls, upper.cache_hits) == (1, 1, 0, 1)


def test_invalid_translation_force_flags_do_not_invoke_callbacks(tmp_path):
    import random
    from unittest.mock import Mock

    jobs = [TranslationJob(tmp_path / 'source.xml', tmp_path / state, 'aa', 'bb', state)
            for state in ('current', 'stale', 'handwritten')]
    for job in jobs:
        job.target.write_text(job.target.name)
    observed = Mock(side_effect=generated)
    checked = Mock(side_effect=current)
    rng = random.Random(164)
    invalid = ['false', '', None, 0, 1, [], {}]
    invalid.extend(rng.randrange(-256, 256) for _ in range(32))
    for value in invalid:
        with pytest.raises(ValueError, match='force must be a boolean'):
            pending_jobs(jobs, observed, checked, force=value)
    observed.assert_not_called()
    checked.assert_not_called()
    assert pending_jobs(jobs, observed, checked, force=False) == [jobs[1]]
    assert pending_jobs(jobs, observed, checked, force=True) == jobs[:2]


def test_translation_reads_full_source_only_for_the_initial_snapshot(tmp_path, monkeypatch):
    from pathlib import Path

    source, target = tmp_path / 'original.xml', tmp_path / 'translated.xml'
    source.write_text('<entry><body><p>Text</p></body></entry>')
    read = Path.read_bytes
    observed = []

    def observe(path):
        observed.append(path)
        return read(path)

    monkeypatch.setattr(Path, 'read_bytes', observe)
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with client() as translator:
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
    assert observed == [source]
    assert etree.parse(str(target)).findtext('body/p') == 'TEXT'


def test_mirror_parses_translated_fragment_once_per_candidate(tmp_path):
    from articulous import markup

    source = tmp_path / 'original.xml'
    source.write_text('<entry><body><p>Text <b>word</b></p></body></entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    bad = 'Other <z1></z1>'
    good = 'Other <z1>good</z1>'
    with client() as translator, patch.object(markup, 'parse_fragment', wraps=markup.parse_fragment) as parsed:
        with patch.object(translator.provider, 'post', side_effect=[bad, good]):
            for name in ('generated.xml', 'cached.xml'):
                mirror_xml(source, tmp_path / name, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
                assert etree.parse(str(tmp_path / name)).findtext('body/p/b') == 'good'
        assert [call.args[0] for call in parsed.call_args_list] == [bad, good, good]
    assert stats == {'units': 2, 'failed': 0}


def test_translation_markup_validation_retries_after_invalid_candidates():
    with client() as translator, patch.object(translator.provider, 'post', side_effect=['bad<ordinary/>', 'first', 'second']):
        assert translator.translate('input', 'aa', 'bb', accept=lambda value: value == 'second') == 'second'


@pytest.mark.parametrize('returned,expected,failures', [
    ('<z1/>', b'<p>Keep this<br/></p>', 1),
    ('<z1/>A', b'<p><br/>A</p>', 0),
])
def test_review31_075_mirror_stamps_only_preserved_root_prose(tmp_path, returned, expected, failures):
    source, target = tmp_path / 'original.xml', tmp_path / 'translated.xml'
    source.write_text('<entry><body><p>Keep this<br/></p></body></entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with client() as translator, patch.object(translator.provider, 'post', return_value=returned):
        translator.cache.put(translator._key('Keep this<z1/>', 'aa', 'bb'), '<z1/>')
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
        assert translator.cache_hits == 0
    root = etree.parse(str(target))
    assert etree.tostring(root.find('body/p')) == expected
    assert root.findtext('source-hash') == (None if failures else digest(source.read_bytes()))
    assert stats == {'units': 1, 'failed': failures}


def drop_surrogates(value):
    return value.encode('utf-8', 'ignore').decode()


def test_normalized_surrogate_output_is_accepted_and_reused():
    raw = '\ud800Valid \U0001f600 prose'
    with open_cache(':memory:') as cache:
        translator = Translator(Provider(), cache, prompt, drop_surrogates, record_log)
        with patch.object(translator.provider, 'post', return_value=raw):
            for _ in range(2):
                assert translator.translate('Prose', 'aa', 'bb') == 'Valid \U0001f600 prose'
        assert (translator.calls, translator.cache_hits) == (1, 1)
        assert cache.get(translator._key('Prose', 'aa', 'bb')) == raw
        strict = Translator(Provider(), cache, prompt, normalize, record_log)
        assert strict.translate('Prose', 'aa', 'bb') == 'PROSE'
        assert (strict.calls, strict.cache_hits) == (1, 0)


def test_seeded_cache_text_round_trips_and_foreign_blobs_stay_invalid(tmp_path):
    import random

    rng = random.Random(31076)
    alphabet = ('a', '\0', 'é', '\ud7ff', '\ud800', '\udbff', '\udc00', '\udfff', '\ue000', '\U00010000', '\U0010ffff')
    values = [''.join(rng.choices(alphabet, k=rng.randrange(12))) for _ in range(300)]
    values += [b'', b'poison', b'\xff', b'\xed\xa0', 'é'.encode()]
    path = tmp_path / 'cache.sqlite'
    with open_cache(path) as cache:
        for index, value in enumerate(values):
            cache.put(str(index), value)
    with open_cache(path) as cache:
        assert [cache.get(str(index)) for index in range(len(values))] == values


def test_seeded_translation_job_dependencies_fail_before_execution(tmp_path):
    import random

    alias = tmp_path / 'alias'
    alias.symlink_to(tmp_path, target_is_directory=True)
    a, b, c = (tmp_path / name for name in ('a', 'b', 'c'))
    first = TranslationJob(a, b, 'aa', 'bb', 'first')
    rng = random.Random(33024)
    calls = []
    for _ in range(32):
        source = rng.choice((b, alias / 'b'))
        second = TranslationJob(source, rng.choice((a, c)), 'bb', 'cc', 'second')
        jobs = [first, second]
        rng.shuffle(jobs)
        with pytest.raises(ValueError, match='another job target'):
            run_jobs(jobs, calls.append)
    assert calls == []
    shared = TranslationJob(alias / 'a', c, 'aa', 'cc', 'shared')
    run_jobs([first, shared], calls.append)
    assert calls == [first, shared]


def test_projected_link_signature_matches_xml_rewrites():
    from articulous.markup import markup_signature
    from articulous.translation_xml import translate_links

    body = etree.fromstring('''<body xmlns:h="urn:html"><h:a href="/yes"/><a href=""/>
        <img href="/other"/><a h:href="/qualified"/><code><a href="/opaque"/></code>
        <a translate="no" href="/protected"/></body>''')
    calls = []

    def rewrite(href):
        calls.append(href)
        return '/localized' + href

    expected = markup_signature(body, rewrite_link=rewrite)
    assert calls == ['/yes']
    translate_links(body, MarkupPolicy(), rewrite)
    assert calls == ['/yes', '/yes']
    assert expected == markup_signature(body)


def test_shared_cache_isolates_models_and_provenance(tmp_path):
    source = tmp_path / 'source.xml'
    source.write_text('<entry><body><p>Text</p></body></entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with open_cache(':memory:') as cache:
        for index, model in enumerate(('first', 'second', 'first')):
            target = tmp_path / f'{index}.xml'
            provider = Provider()
            provider.model = model
            translator = Translator(provider, cache, prompt, normalize, record_log)
            with patch.object(provider, 'post', return_value=model.upper()):
                mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
            root = etree.parse(str(target))
            assert root.findtext('translated-by') == model
            assert root.findtext('body/p') == model.upper()
            assert translator.cache_hits == int(index == 2)


def test_empty_placeholder_whitespace_skips_provider_retries():
    with client() as translator, patch.object(translator.provider, 'post', return_value='Text<z1\t\r\n/>'):
        assert translator.translate('Source<z1/>', 'aa', 'bb') == 'Text<z1\t\r\n/>'
        assert translator.calls == 1


def test_translator_subclass_must_apply_fragment_before_stamping(tmp_path):
    class IgnoresCallback(Translator):
        def translate(self, text, source, target, keep_placeholders=True, *, accept=None, accept_fragment=None):
            return 'Unused'

    source, target = tmp_path / 'original.xml', tmp_path / 'generated.xml'
    source.write_text('<entry><body><p>Keep this</p></body></entry>')
    layout = XmlTranslationLayout((), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with open_cache(':memory:') as cache:
        translator = IgnoresCallback(Provider(), cache, prompt, normalize, record_log)
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
    root = etree.parse(str(target))
    assert root.findtext('body/p') == 'Keep this'
    assert root.find('source-hash') is None
    assert stats == {'units': 1, 'failed': 1}


@pytest.mark.parametrize('error', [RuntimeError, KeyboardInterrupt])
def test_cache_batches_flush_and_evict_on_interrupted_exit(tmp_path, error):
    path = tmp_path / 'cache.sqlite'
    statements = []
    with pytest.raises(error):
        with open_cache(path) as cache:
            cache.connection.set_trace_callback(statements.append)
            for index in range(129):
                cache.put(str(index), 'translated')
            assert statements.count('COMMIT') == 2
            assert not cache.connection.in_transaction
            assert cache.get('128') == 'translated'
            cache.delete('0')
            assert cache.get('0') is None
            raise error
    assert statements.count('COMMIT') == 3
    with open_cache(path) as cache:
        assert cache.get('0') is None
        assert cache.get('128') == 'translated'


def test_cache_failed_batch_is_atomic(tmp_path):
    path = tmp_path / 'cache.sqlite'
    with pytest.raises(sqlite3.IntegrityError):
        with open_cache(path) as cache:
            cache.connection.execute("""CREATE TRIGGER reject BEFORE INSERT ON tr WHEN NEW.k = 'bad'
                                      BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            cache.put('ok', 'translated')
            cache.put('bad', 'translated')
    with open_cache(path) as cache:
        assert cache.get('ok') is None
        assert cache.get('bad') is None


@pytest.mark.parametrize('failed', [False, True])
def test_scalar_accounting_includes_only_nonblank_metadata_loose_text_and_attributes(tmp_path, failed):
    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><title>Name</title><blank> </blank><body> Text <img alt="Alt" title=" "/> </body></entry>')
    layout = XmlTranslationLayout(('title', 'blank'), False, False, None, digest)
    stats = {'units': 0, 'failed': 0}
    with client() as translator, patch.object(translator.provider, 'post', side_effect=empty if failed else echo):
        mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
    root = etree.parse(str(target)).getroot()
    assert root.findtext('body') == ' Text '
    assert root.findtext('source-hash') == (None if failed else digest(source.read_bytes()))
    assert stats == {'units': 3, 'failed': 3 if failed else 0}


def test_scalar_metadata_escapes_literal_placeholder_text(tmp_path):
    import random

    source, target = tmp_path / 'source.xml', tmp_path / 'nested/target.xml'
    source.write_text('<entry><title>Instruction</title></entry>')
    layout = XmlTranslationLayout(('title',), False, False, None, digest)
    rng = random.Random(31079)
    for index in (0, 1, 2**64, *[rng.randrange(100000) for _ in range(12)]):
        text = f'Write <z{index}> & <z{index}/> literally'
        stats = {'units': 0, 'failed': 0}
        with client() as translator, patch.object(translator.provider, 'post', return_value=text):
            mirror_xml(source, target, 'aa', 'bb', translator, stats, layout, MarkupPolicy(), record_log)
            assert translator.translate('Instruction', 'aa', 'bb', keep_placeholders=False) == text
            assert translator.calls == 1
            assert translator.translate('Instruction', 'aa', 'bb', keep_placeholders=True) is None
        assert stats == {'units': 1, 'failed': 0}
        assert etree.parse(str(target)).findtext('title') == text
        target.unlink()


def test_fuzz_translation_layout_field_roles():
    from dataclasses import replace
    import random

    original = XmlTranslationLayout(('title',), False, False, 'lang', digest)
    invalid = [dict(prose_fields=('title', 'title')), dict(prose_fields='title'),
               dict(body_element='lang'), dict(metadata_attributes=1),
               dict(provenance_attributes=None), dict(source_element='translated-by'),
               dict(hash_element='title', provenance_attributes=True),
               dict(prose_fields=('source-hash',), metadata_attributes=True)]
    names = random.Random(54).choices(['', 'a/b', '*', None, 'lang', 'body', 'source-hash'], k=24)
    invalid.extend(dict(prose_fields=(name,)) for name in names)
    for change in invalid:
        with pytest.raises(ValueError):
            replace(original, **change)
    assert replace(original, metadata_attributes=True, prose_fields=('lang',)).fields(True) == ['source-hash', 'lang']


def test_fuzz_mirror_duplicate_fields_before_translation(tmp_path):
    import random

    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    layout = XmlTranslationLayout(('title',), False, False, 'lang', digest)
    rng = random.Random(55)
    with client() as translator:
        for name in layout.fields(False):
            for count in (2, rng.randrange(3, 10)):
                duplicate = f'<{name}>value</{name}>' * count
                source.write_text(f'<entry><title>Title</title>{duplicate}</entry>')
                with pytest.raises(ValueError, match='Duplicate XML'):
                    mirror_xml(source, target, 'aa', 'bb', translator, {'failed': 0}, layout, MarkupPolicy(), record_log)
                assert not target.exists()
        assert translator.calls == 0


def test_fuzz_custom_scalar_results_preserve_source_on_failure(tmp_path):
    import random
    from unittest.mock import Mock

    source, target = tmp_path / 'source.xml', tmp_path / 'target.xml'
    source.write_text('<entry><title>Title</title><body> Text <img alt="Alt"/></body></entry>')
    layout = XmlTranslationLayout(('title',), False, False, None, digest)
    invalid = [None, 42, '', ' \n\t', '\ud800', '\ufffe']
    invalid.extend('text' + chr(n) for n in random.Random(56).choices(range(9), k=8))
    adapter = Mock(model='custom')
    for candidate in invalid + ['\tValid\U00010000']:
        adapter.translate.return_value = candidate
        stats = {'failed': 0, 'units': 0}
        mirror_xml(source, target, 'aa', 'bb', adapter, stats, layout, MarkupPolicy(), record_log)
        root = etree.parse(str(target)).getroot()
        assert stats['failed'] == (3 if candidate in invalid else 0)
        if candidate in invalid:
            assert root.findtext('title') == 'Title'
            assert root.findtext('body') == ' Text '
            assert root.find('body/img').get('alt') == 'Alt'
            assert root.find('source-hash') is None
        else:
            assert root.findtext('title') == candidate


@pytest.mark.parametrize('candidate,expected', [
    (' ', 'empty translation'), ('private\0', 'invalid XML characters'),
    ('private<', 'invalid translation markup'), ('private<z1/>', 'placeholder mismatch'),
    ('private', 'markup rejected by policy'), (None, 'non-text translation'),
])
def test_translation_rejection_logs_category_only(candidate, expected):
    logs = []
    with client() as translator, patch.object(translator.provider, 'post', return_value=candidate):
        translator.log = logs.append
        assert translator.translate('input', 'aa', 'bb', accept_fragment=lambda fragment: False) is None
    assert len(logs) == 3
    assert all(expected in line and 'private' not in line for line in logs)


@pytest.mark.parametrize('markup', [True, False])
def test_text_policy_diagnostics(markup):
    logs = []
    with client() as translator:
        translator.log = logs.append
        assert translator.translate('input', 'aa', 'bb', markup, accept=lambda text: False) is None
    assert 'translation rejected by policy' in logs[-1]


@pytest.mark.parametrize('ending', ['missing', 'cycle', 'original'])
def test_fuzz_provenance_shared_tails_read_once(tmp_path, ending):
    import random

    paths = [tmp_path / str(index) for index in range(64)]
    for path in paths:
        path.touch()
    links = dict(zip(paths, paths[1:]))
    links[paths[-1]] = {'missing': tmp_path / 'absent', 'cycle': paths[5], 'original': None}[ending]
    reads = []

    def read(path):
        reads.append(path)
        return 'original', links[path]

    variants = {path.name: path for path in random.Random(58).sample(paths, len(paths))}
    resolve = original_resolver(tmp_path, read)
    if ending == 'original':
        assert select_original(variants, 'original', resolve) == ('original', paths[-1])
    else:
        with pytest.raises(ValueError, match='unavailable'):
            select_original(variants, 'original', resolve)
    assert sorted(reads) == sorted(paths)
    links[paths[0]] = None
    assert original_resolver(tmp_path, read)(paths[0]) == ('original', paths[0])
