"""Lxml protected-markup codec; provider and language routing stay caller-owned."""
from collections import Counter
from copy import deepcopy
from itertools import zip_longest
import re
import lxml.etree as etree
from .markup_contracts import Encoded, MarkupPolicy

DEFAULT_POLICY = MarkupPolicy()
PH = 'z'
PH_RE = re.compile(r'<' + PH + r'(\d+)[ \t\r\n]*/>|<' + PH + r'(\d+)>|</' + PH + r'(\d+)>')
_PLACEHOLDERS_ONLY = re.compile(rf'(?:{PH_RE.pattern}|\s)*+')


def policy_tag(element):
    return element.tag.rsplit('}', 1)[-1].lower() if isinstance(element.tag, str) else ''


def _policy_has(element, names):
    if not isinstance(element.tag, str):
        return False
    namespace, brace, local = element.tag.rpartition('}')
    local = local.lower()
    return local in names or namespace + brace + local in names


def opaque(element, policy=DEFAULT_POLICY):
    return (not isinstance(element.tag, str) or _policy_has(element, policy.opaque_tags)
            or element.get('translate') == 'no')


def rewritable_link(element, href):
    return bool(href) and policy_tag(element) == 'a'


def attribute_signature(element, policy, rewrite_link, links):
    attributes = []
    for name, value in sorted(element.attrib.items()):
        if name in policy.translatable_attributes:
            value = ''
        elif name in ('href', 'src') and not links:
            value = ''
        elif name == 'href' and rewrite_link is not None and rewritable_link(element, value):
            value = rewrite_link(value)
        attributes.append((name, value))
    return tuple(attributes)


def markup_signature(element, policy=DEFAULT_POLICY, *, rewrite_link=None, links=True):
    if opaque(element, policy):
        return ('opaque', etree.tostring(element, encoding='unicode', with_tail=False))
    children, inline = [], []
    for child in element:
        signature = markup_signature(child, policy, rewrite_link=rewrite_link, links=links)
        if _policy_has(child, policy.inline_tags):
            inline.append(signature)
        else:
            children.extend(sorted(inline))
            inline = []
            children.append(signature)
    children.extend(sorted(inline))
    return element.tag, attribute_signature(element, policy, rewrite_link, links), tuple(children)


def escape(text):
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def atomic_slot(child, policy):
    return (opaque(child, policy) or _policy_has(child, policy.void_tags)
            or len(child) == 0 and not (child.text or '').strip())


def encode_children(element, out, slots, policy):
    for child in element:
        index = len(slots) + 1
        slots[index] = child
        if atomic_slot(child, policy):
            out.append(f'<{PH}{index}/>')
        else:
            out.append(f'<{PH}{index}>')
            if child.text:
                out.append(escape(child.text))
            encode_children(child, out, slots, policy)
            out.append(f'</{PH}{index}>')
        if child.tail:
            out.append(escape(child.tail))


def encode_block(block, policy=DEFAULT_POLICY):
    if opaque(block, policy):
        raise ValueError('Cannot encode an opaque block')
    out, slots = [], {}
    if block.text:
        out.append(escape(block.text))
    encode_children(block, out, slots, policy)
    return Encoded(''.join(out), block, etree.tostring(block), slots)


def has_encoded_prose(text):
    return _PLACEHOLDERS_ONLY.fullmatch(text) is None


def placeholder_signature(text):
    return Counter(f'<{PH}{match[1]}/>' if match[1] else match[0] for match in PH_RE.finditer(text))


def parse_fragment(text):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.fromstring(f'<root>{text}</root>', parser)


def validated_fragment(text):
    try:
        fragment = parse_fragment(text)
    except etree.XMLSyntaxError:
        return None
    if all(isinstance(node.tag, str) and re.fullmatch(r'z[0-9]+', node.tag)
           and not node.attrib for node in fragment.iterdescendants()):
        return fragment
    return None


def _has_direct_prose(element):
    return bool((element.text or '').strip()) or any((child.tail or '').strip() for child in element)


def _lost_direct_prose(node, original):
    return _has_direct_prose(original) and not _has_direct_prose(node)


def _slot_placement(node, fragment, original, identities, names, policy):
    expected = identities.get(original.getparent())
    parent = node.getparent()
    actual = None if parent is fragment else names[parent.tag]
    if actual != expected:
        return False
    if atomic_slot(original, policy):
        return not (node.text or len(node))
    return not _lost_direct_prose(node, original)


def valid_slots(fragment, slots, policy):
    identities = {node: index for index, node in slots.items()}
    names = {f'{PH}{index}': index for index in slots}
    seen = set()
    for node in fragment.iterdescendants():
        if node.tag not in names or node.attrib:
            return False
        index = names[node.tag]
        if index in seen:
            return False
        seen.add(index)
        if not _slot_placement(node, fragment, slots[index], identities, names, policy):
            return False
    return len(seen) == len(slots)


def _element_shell(original):
    return original.makeelement(original.tag, attrib=original.attrib, nsmap=original.nsmap)


def rebuild(source, target, slots, policy):
    target.text = source.text
    for node in source:
        original = slots[int(node.tag[1:])]
        if atomic_slot(original, policy):
            replacement = deepcopy(original)
        else:
            replacement = _element_shell(original)
            rebuild(node, replacement, slots, policy)
        replacement.tail = node.tail
        target.append(replacement)


def apply_decoded(block, fragment, encoded, policy):
    candidate = _element_shell(block)
    rebuild(fragment, candidate, encoded.slots, policy)
    if markup_signature(candidate, policy) != markup_signature(block, policy):
        return False
    block.text = candidate.text
    for child in list(block):
        block.remove(child)
    for child in list(candidate):
        block.append(child)
    return True


def _borrowed_children(block, policy):
    for child in block:
        yield child
        if not atomic_slot(child, policy):
            yield from _borrowed_children(child, policy)


def _same_borrow(block, encoded, policy):
    return (encoded.root is block and etree.tostring(block) == encoded.snapshot
            and all(child is original for child, original in zip_longest(
                _borrowed_children(block, policy), encoded.slots.values(), fillvalue=object())))


def _apply_valid_slots(block, fragment, encoded, policy):
    if _lost_direct_prose(fragment, block) or not valid_slots(fragment, encoded.slots, policy):
        return False
    return apply_decoded(block, fragment, encoded, policy)


def try_decode_fragment(block, fragment, encoded, policy):
    return _same_borrow(block, encoded, policy) and _apply_valid_slots(block, fragment, encoded, policy)


def try_decode(block, translated, encoded, policy):
    if not _same_borrow(block, encoded, policy):
        return False
    try:
        fragment = parse_fragment(translated)
    except etree.XMLSyntaxError:
        return False
    return _apply_valid_slots(block, fragment, encoded, policy)


def decode_block(block, translated, encoded, policy=DEFAULT_POLICY):
    try:
        return try_decode(block, translated, encoded, policy)
    finally:
        encoded.close()


def in_skipped(element, policy=DEFAULT_POLICY):
    return opaque(element, policy) or any(opaque(ancestor, policy) for ancestor in element.iterancestors())


def _translation_nodes(body, policy, blocks=(), *, stop_at_blocks=False):
    parent = body.getparent()
    if parent is not None and in_skipped(parent, policy):
        return
    stack = [iter((body,))]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
            continue
        visible = node not in blocks and not opaque(node, policy)
        yield node, visible
        if visible and not (stop_at_blocks and _policy_has(node, policy.block_tags)):
            stack.append(iter(node))


def translatable_elements(body, policy):
    for node, visible in _translation_nodes(body, policy):
        if visible:
            yield node


def block_units(body, policy=DEFAULT_POLICY):
    return [node for node, visible in _translation_nodes(body, policy, stop_at_blocks=True)
            if visible and _policy_has(node, policy.block_tags)]


def _loose_text(element, policy):
    return (element.text or '').strip() and not _policy_has(element, policy.block_tags)


def loose_text_nodes(body, blocks, policy=DEFAULT_POLICY):
    block_set = set(blocks)
    if any(ancestor in block_set for ancestor in body.iterancestors()):
        return []
    found = []
    for element, visible in _translation_nodes(body, policy, block_set):
        if visible and _loose_text(element, policy):
            found.append((element, 'text'))
        if element is not body and (element.tail or '').strip():
            found.append((element, 'tail'))
    return found
