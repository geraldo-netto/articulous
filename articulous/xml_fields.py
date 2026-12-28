"""Read or replace one scalar field in a caller-owned XML tree."""
import re

import lxml.etree as etree


_INVALID_XML = re.compile(r'[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


def xml_text_valid(value):
    return _INVALID_XML.search(value) is None


def _require_scalar(element):
    if any(child.tag is not etree.Comment for child in element):
        raise ValueError(f'<{element.tag}> must contain text only')


def singleton_element(root, name):
    matches = root.iterfind(name)
    first = next(matches, None)
    if next(matches, None) is not None:
        raise ValueError(f'Duplicate XML field: {name}')
    return first


def scalar_text(element):
    if not len(element):
        return element.text or ''
    _require_scalar(element)
    return ''.join(element.itertext())


def set_scalar_text(element, value):
    _require_scalar(element)
    element.text = value
    for comment in element:
        comment.tail = None


def remove_preserving_tails(root, nodes):
    tails = {}
    for node in nodes:
        if node.tail:
            tails.setdefault(node.getprevious(), []).append(node.tail)
        root.remove(node)
    for previous, fragments in tails.items():
        text = ''.join(fragments)
        if previous is None:
            root.text = (root.text or '') + text
        else:
            previous.tail = (previous.tail or '') + text
