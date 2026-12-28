"""I18N-001/REV-059/081/083/121/134: markup preservation and borrow settlement."""
from copy import deepcopy
from dataclasses import replace
from itertools import permutations
import random
import pytest
import lxml.etree as etree
from articulous import markup
from articulous.markup_contracts import MarkupPolicy


@pytest.mark.parametrize('source', [
    '<p>Hello<!-- private --> world <b>bold</b><?note private?> end</p>',
    '<p><b>A<!-- note -->B<?note x?>C</b></p>',
    '<p>Text &amp; &lt; 2<code>x &lt; 3</code> end<br/><img alt="Text"/></p>',
    '<p> Text <span translate="no">Keep</span> <span/> </p>',
    '<blockquote><p>Block</p><pre>Code</pre></blockquote>',
])
def test_rev059_rev121_exact_round_trip(source):
    block = etree.fromstring(source)
    before = etree.tostring(block)
    encoded = markup.encode_block(block)
    assert markup.decode_block(block, encoded.text, encoded)
    assert etree.tostring(block) == before
    assert encoded.root is None and not encoded.slots and not encoded.snapshot
    assert not markup.decode_block(block, encoded.text, encoded)


@pytest.mark.parametrize('source,translated', [
    ('<p><b>Bold</b><em>Em</em></p>', '<z2>Énfasis</z2><z1>Negrita</z1>'),
    ('<p><b><em>Em</em><a href="/x">Link</a></b></p>', '<z1><z3>Enlace</z3><z2>Énfasis</z2></z1>'),
])
def test_rev083_inline_reordering(source, translated):
    block = etree.fromstring(source)
    encoded = markup.encode_block(block)
    assert markup.decode_block(block, translated, encoded)
    assert markup.markup_signature(block) == markup.markup_signature(etree.fromstring(source))


@pytest.mark.parametrize('source,translated', [
    ('<p><b>Bold</b><em>Em</em></p>', '<z1>Negrita<z2>Énfasis</z2></z1>'),
    ('<p><b><em>Em</em></b></p>', '<z1>Negrita</z1><z2>Énfasis</z2>'),
    ('<p><code>keep</code></p>', '<z1>changed</z1>'),
    ('<p><span translate="no">keep</span></p>', '<z1>changed</z1>'),
    ('<p><b>Bold</b></p>', '<z1 injected="yes">Negrita</z1>'),
    ('<p><b>Bold</b></p>', '<z01>Negrita</z01>'),
    ('<p><b>Bold</b></p>', '<z0>Negrita</z0>'),
    ('<p><b>Bold</b></p>', '<z1>one</z1><z1>duplicate</z1>'),
    ('<p><b>Bold</b></p>', ''),
    ('<p><b>Bold</b></p>', '<broken'),
    ('<blockquote><p id="one">One</p><p id="two">Two</p></blockquote>', '<z2>Dos</z2><z1>Uno</z1>'),
])
def test_i18n001_rejection_preserves_borrowed_child_identities(source, translated):
    block = etree.fromstring(source)
    children = tuple(block)
    before = etree.tostring(block)
    encoded = markup.encode_block(block)
    assert not markup.decode_block(block, translated, encoded)
    assert tuple(block) == children
    assert etree.tostring(block) == before
    assert encoded.root is None and not encoded.slots


def test_i18n001_borrow_identity_and_snapshot_cutoff():
    block = etree.fromstring('<p>Original</p>')
    encoded = markup.encode_block(block)
    assert not markup.decode_block(deepcopy(block), 'Changed', encoded)
    encoded = markup.encode_block(block)
    block.text = 'Owner edit'
    assert not markup.decode_block(block, 'Changed', encoded)
    assert block.text == 'Owner edit'
    encoded = markup.encode_block(block)
    encoded.close()
    encoded.close()
    assert not markup.decode_block(block, 'Changed', encoded)


def test_i18n001_custom_policy_and_link_projection():
    policy = replace(MarkupPolicy(), opaque_tags=MarkupPolicy().opaque_tags | {'widget'})
    block = etree.fromstring('<p><widget>Secret</widget><a href="/old/" title="Title">Link</a></p>')
    encoded = markup.encode_block(block, policy)
    assert 'Secret' not in encoded.text
    assert markup.decode_block(block, '<z1/><z2>Enlace</z2>', encoded, policy)
    target = deepcopy(block)
    target.find('a').set('href', '/new/')
    target.find('a').set('title', 'Título')
    assert markup.markup_signature(block, policy, rewrite_link=new_link) == markup.markup_signature(target, policy)
    assert markup.markup_signature(block, policy, links=False) == markup.markup_signature(target, policy, links=False)


def new_link(value):
    return '/new/'


@pytest.mark.parametrize('text,wanted,xml,valid', [
    ('', [], True, False), ('plain', [], False, True), ('<z1/>', [], True, False),
    ('<z1/>', ['<z1/>'], True, True), ('<z1 x="1"/>', [], True, False),
    ('<z1>', ['<z1>'], True, False), ('<b/>', [], True, False),
    ('<!-- hidden -->', [], True, False), ('<z1 a="1"/>', ['<z1 a="1"/>'], True, False),
])
def test_i18n001_untrusted_provider_text(text, wanted, xml, valid):
    from collections import Counter
    from unittest.mock import create_autospec
    from articulous.translation_client import Translator
    from articulous.translation_contracts import TranslationCache, TranslationProvider

    translator = Translator(create_autospec(TranslationProvider, instance=True),
                            create_autospec(TranslationCache, instance=True), None, None, None)
    assert (translator._rejection(text, Counter(wanted), xml, None, None) is None) is valid


def test_i18n001_bounded_bad_placeholders_and_inline_properties():
    randomizer = random.Random(81)
    for _ in range(32):
        block = etree.fromstring('<p><b>Bold</b></p>')
        encoded = markup.encode_block(block)
        identifier = randomizer.choice(['0', '01', '9' * 5000, str(randomizer.randrange(2, 10000))])
        assert not markup.decode_block(block, '<z' + identifier + '/>', encoded)
    children = ['<b id="one">Bold</b>', '<em>Emphasis</em>', '<code>Keep</code>']
    original = markup.markup_signature(etree.fromstring('<p>' + ''.join(children) + '</p>'))
    for ordering in permutations(children):
        assert markup.markup_signature(etree.fromstring('<p>' + ''.join(ordering) + '</p>')) == original


def test_translation_walk_prunes_protected_descendants_but_retains_their_tails():
    body = etree.fromstring('<root><body>first<code>skip<i>hidden</i></code>after'
                            '<div>visible<span>inside</span></div>outside'
                            '<blockquote><p>nested</p></blockquote>last</body></root>')[0]
    blocks = markup.block_units(body)
    assert blocks == [body[-1]]
    assert [(node.tag, kind) for node, kind in markup.loose_text_nodes(body, blocks)] == [
        ('body', 'text'), ('code', 'tail'), ('div', 'text'), ('div', 'tail'),
        ('span', 'text'), ('blockquote', 'tail')]
    assert markup.loose_text_nodes(body, [body.getparent()]) == []
    body.getparent().set('translate', 'no')
    assert markup.block_units(body) == []
    assert markup.loose_text_nodes(body, []) == []
    assert list(markup.translatable_elements(body, markup.DEFAULT_POLICY)) == []


def test_translation_walk_scales_with_elements(monkeypatch):
    body = etree.Element('body')
    node = body
    for _ in range(512):
        node = etree.SubElement(node, 'span')
        node.text = 'words'
    opaque = markup.opaque
    visited = 0

    def count(element, policy):
        nonlocal visited
        visited += 1
        return opaque(element, policy)

    monkeypatch.setattr(markup, 'opaque', count)
    assert len(markup.loose_text_nodes(body, markup.block_units(body))) == 512
    assert visited == 513 * 2


def test_rev134_block_selection_and_loose_prose():
    body = etree.fromstring('<body>Loose<!-- note --> tail<p>Block <b>bold</b></p><pre><p>Code</p></pre><span translate="no"><p>Skip</p></span><div>Other <i>inline</i> tail</div><blockquote><p>Nested</p></blockquote></body>')
    blocks = markup.block_units(body)
    assert [node.tag for node in blocks] == ['p', 'blockquote']
    units = markup.loose_text_nodes(body, blocks)
    assert [(node.tag if isinstance(node.tag, str) else 'comment', kind) for node, kind in units] == [('body', 'text'), ('comment', 'tail'), ('div', 'text'), ('i', 'text'), ('i', 'tail')]
    assert markup.in_skipped(body.find('span'))
    assert markup.in_skipped(body.find('span/p'))
    assert markup.in_skipped(body.find('pre/p'))


@pytest.mark.parametrize('text', ['\x00', '\ud800', '\uffff'])
def test_i18n001_invalid_unicode_is_rejected_without_mutation(text):
    block = etree.fromstring('<p>Original</p>')
    encoded = markup.encode_block(block)
    assert markup.validated_fragment(text) is None
    assert not markup.decode_block(block, text, encoded)
    assert block.text == 'Original'
    assert encoded.root is None


def test_markup_policy_can_name_a_specific_namespace():
    from dataclasses import replace

    block = etree.fromstring('<p xmlns:a="urn:a" xmlns:b="urn:b"><a:item>keep</a:item><b:item>send</b:item></p>')
    policy = replace(markup.DEFAULT_POLICY, opaque_tags=frozenset({'{urn:a}item'}))
    encoded = markup.encode_block(block, policy)
    assert encoded.text == '<z1/><z2>send</z2>'
    assert markup.decode_block(block, '<z1/><z2>received</z2>', encoded, policy)


@pytest.mark.parametrize('missing', ['', ' ', '\n', '\t', '\u2003'])
def test_nonempty_paired_slots_cannot_discard_prose(missing):
    block = etree.fromstring('<p>ok<b>bold</b></p>')
    encoded = markup.encode_block(block)
    child = block[0]
    assert not markup.decode_block(block, f'yes<z1>{missing}</z1>', encoded)
    assert block[0] is child and child.text == 'bold'
    assert encoded.root is None
    encoded = markup.encode_block(block)
    assert markup.decode_block(block, 'yes<z1>negrita</z1>', encoded)


def test_paired_parent_with_no_direct_prose_can_keep_nested_slot():
    block = etree.fromstring('<p><b><em>word</em></b></p>')
    encoded = markup.encode_block(block)
    assert markup.decode_block(block, '<z1><z2>mot</z2></z1>', encoded)


@pytest.mark.parametrize('placeholder', ['<z1>text</z1>', '<z1> </z1>', '<z1/>', '<z1></z1>'])
def test_void_slot_rejects_discarded_text(placeholder):
    block = etree.fromstring('<p>Before<br/>after</p>')
    encoded = markup.encode_block(block)
    child = block[0]
    valid = placeholder in ('<z1/>', '<z1></z1>')
    assert markup.decode_block(block, f'Now{placeholder}then', encoded) is valid
    if not valid:
        assert block[0] is child and block.text == 'Before'


@pytest.mark.parametrize('modified', ['clone', 'swap', 'none'])
def test_encoded_borrow_checks_child_identity_and_order(modified):
    from copy import deepcopy

    block = etree.fromstring('<p>Before<b>same</b><b>same</b></p>')
    encoded = markup.encode_block(block)
    first, second = block
    if modified == 'clone':
        block.replace(first, deepcopy(first))
        first.text = 'detached edit'
    elif modified == 'swap':
        block.insert(0, second)
    original_nodes = tuple(block)
    assert markup.decode_block(block, 'After<z1>un</z1><z2>deux</z2>', encoded) is (modified == 'none')
    if modified != 'none':
        assert tuple(block) == original_nodes
        assert block.text == 'Before'
    assert not encoded.slots and encoded.root is None


def test_rebuild_copies_only_atomic_subtrees_with_comments_and_namespaces():
    from unittest.mock import patch

    block = etree.fromstring('<p xmlns:a="urn:a">Text<a:b a:key="v"><a:em>old</a:em>tail</a:b>'
                             '<code><!--keep--><a:i>protected</a:i></code>end</p>')
    encoded = markup.encode_block(block)
    with patch.object(markup, 'deepcopy', wraps=markup.deepcopy) as copied:
        assert markup.decode_block(block, 'New<z1><z2>new</z2>suffix</z1><z3/>end', encoded)
        assert [call.args[0].tag for call in copied.call_args_list] == ['code']
    assert etree.tostring(block) == (
        b'<p xmlns:a="urn:a">New<a:b a:key="v"><a:em>new</a:em>suffix</a:b>'
        b'<code><!--keep--><a:i>protected</a:i></code>end</p>'
    )


@pytest.mark.parametrize('source,slots', [
    ('<p>K<br/></p>', '<z1/>'),
    ('<p><b>Word</b>K</p>', '<z1>Mot</z1>'),
    ('<p>K<br/>eep</p>', '<z1/>'),
])
def test_review31_075_root_prose_survives_whitespace_fuzz(source, slots):
    rng = random.Random(31075)
    for size in (0, 1, 16, 512):
        before, after = (''.join(rng.choices(' \t\n\u2003', k=size)) for _ in range(2))
        block = etree.fromstring(source)
        child = block[0]
        assert not markup.decode_block(block, before + slots + after, markup.encode_block(block))
        assert etree.tostring(block) == source.encode()
        assert block[0] is child

    for translated in ('é' + slots, slots + 'é'):
        block = etree.fromstring(source)
        assert markup.decode_block(block, translated, markup.encode_block(block))
        assert ''.join([block.text or '', block[0].tail or '']) == 'é'


@pytest.mark.parametrize('protected,text', [
    ('urn:Case', '<z1/><z2>two</z2>'), ('urn:case', '<z1>one</z1><z2/>'), ('urn:CASE', '<z1>one</z1><z2>two</z2>'),
])
@pytest.mark.parametrize('name', ['widget', 'Widget'])
def test_namespace_policy_tags_keep_uri_case(protected, text, name):
    block = etree.fromstring(f'<p xmlns:a="urn:Case" xmlns:b="urn:case"><a:{name}>one</a:{name}><b:{name}>two</b:{name}></p>')
    policy = replace(markup.DEFAULT_POLICY, opaque_tags=frozenset({f'{{{protected}}}widget'}))
    assert markup.encode_block(block, policy).text == text
    policy = replace(markup.DEFAULT_POLICY, opaque_tags=frozenset({'widget'}))
    assert markup.encode_block(block, policy).text == '<z1/><z2/>'


def test_seeded_namespace_case_changes_do_not_match_a_policy_tag():
    rng = random.Random(31077)
    for _ in range(200):
        namespace = 'urn:' + ''.join(rng.choices('aBcD-.', k=6)) + 'Z'
        policy = replace(markup.DEFAULT_POLICY, opaque_tags=frozenset({f'{{{namespace}}}item'}))
        for uri, expected in ((namespace, '<z1/>'), (namespace.swapcase(), '<z1>text</z1>')):
            block = etree.Element('p')
            etree.SubElement(block, etree.QName(uri, rng.choice(('item', 'ITEM')))).text = 'text'
            assert markup.encode_block(block, policy).text == expected


def test_seeded_empty_placeholder_xml_whitespace():
    rng = random.Random(33092)
    expected = markup.placeholder_signature('text<z1/>')
    for count in range(64):
        gap = ''.join(rng.choices(' \t\r\n', k=count))
        valid = f'text<z1{gap}/>'
        assert markup.placeholder_signature(valid) == expected
        assert markup.validated_fragment(valid) is not None
        invalid = valid.replace('/>', rng.choice('\f\v\u00a0\u2003') + '/>')
        assert markup.placeholder_signature(invalid) != expected
        assert markup.validated_fragment(invalid) is None
    assert markup.placeholder_signature('<z1>text</z1>') != expected


@pytest.mark.parametrize('missing', [True, False])
def test_borrow_rejects_mismatched_slot_count(missing):
    block = etree.fromstring('<p>Before<br/></p>')
    encoded = markup.encode_block(block)
    if missing:
        encoded.slots.pop(1)
    else:
        encoded.slots[2] = etree.Element('br')
    assert not markup._same_borrow(block, encoded, MarkupPolicy())
    encoded.close()


def test_opaque_roots_and_nested_protected_markup():
    rng = random.Random(31078)
    for name in sorted(MarkupPolicy().opaque_tags) + ['p']:
        tag = ''.join(rng.choice((c.lower(), c.upper())) for c in name)
        protected = etree.Element(tag)
        if name == 'p':
            protected.set('translate', 'no')
        protected.text = 'Private text'
        with pytest.raises(ValueError, match='opaque block'):
            markup.encode_block(protected)
        outer = etree.Element('p')
        outer.text = 'Before '
        outer.append(protected)
        encoded = markup.encode_block(outer)
        assert encoded.text == 'Before <z1/>'
        assert markup.decode_block(outer, encoded.text, encoded)
        assert outer[0].text == 'Private text'


def test_fuzz_placeholder_counts_preserve_token_forms():
    import random
    from articulous.markup import placeholder_signature

    tokens = ['<z1>', '</z1>', '<z1/>', '<z2 />'] * 1024
    expected = placeholder_signature(''.join(tokens))
    random.Random(60).shuffle(tokens)
    reordered = ''.join(tokens).replace(' />', '/>')
    assert placeholder_signature(reordered) == expected
    assert placeholder_signature(reordered + '<z1/>') != expected
    assert placeholder_signature(''.join(tokens[:-1])) != expected
    assert placeholder_signature(reordered.replace('</z1>', '<z1/>', 1)) != expected
