"""Optional XML mirror adapter; layouts, prompts and link policy are caller-owned."""
import hashlib
import io
import lxml.etree as etree
from .translation_client import Translator, scalar_error
from .markup import block_units, encode_block, has_encoded_prose, try_decode, try_decode_fragment, loose_text_nodes, translatable_elements, rewritable_link
from .source_files import replace_file
from .source_transactions import fingerprint
from .translation_contracts import XmlTranslationLayout
from .xml_fields import remove_preserving_tails, scalar_text, set_scalar_text, singleton_element


def _translate_block(block, encoded, translator, source, target, policy):
    if isinstance(translator, Translator):
        applied = False

        def accept(fragment):
            nonlocal applied
            applied = try_decode_fragment(block, fragment, encoded, policy)
            return applied

        result = translator.translate(encoded.text, source, target, accept_fragment=accept)
        return result is not None and applied
    result = translator.translate(encoded.text, source, target)
    return result is not None and try_decode(block, result, encoded, policy)


def translate_blocks(blocks, translator, source, target, stats, policy, log):
    for block in blocks:
        encoded = encode_block(block, policy=policy)
        if not has_encoded_prose(encoded.text):
            encoded.close()
            continue
        try:
            applied = _translate_block(block, encoded, translator, source, target, policy)
            stats['units'] += 1
            if not applied:
                stats['failed'] += 1
                log(f'    ! kept source for a <{block.tag}> unit')
        finally:
            encoded.close()


def _translate_scalar(value, translator, source, target, stats):
    if not value or not value.strip():
        return None
    result = translator.translate(value, source, target, keep_placeholders=False)
    stats['units'] += 1
    if scalar_error(result):
        stats['failed'] += 1
        return None
    return result


def translate_loose(body, blocks, translator, source, target, stats, policy, log):
    for element, kind in loose_text_nodes(body, blocks, policy=policy):
        original = getattr(element, kind)
        result = _translate_scalar(original, translator, source, target, stats)
        if result is None:
            continue
        leading = original[:len(original) - len(original.lstrip())]
        trailing = original[len(original.rstrip()):]
        setattr(element, kind, leading + result.strip() + trailing)


def translate_attributes(body, translator, source, target, stats, policy, log):
    for element in translatable_elements(body, policy):
        for name in policy.translatable_attributes:
            value = element.get(name)
            result = _translate_scalar(value, translator, source, target, stats)
            if result is not None:
                element.set(name, result)


def translate_body(body, translator, source, target, stats, policy, log):
    blocks = block_units(body, policy=policy)
    translate_blocks(blocks, translator, source, target, stats, policy, log)
    translate_loose(body, blocks, translator, source, target, stats, policy, log)
    translate_attributes(body, translator, source, target, stats, policy, log)


def _prose_value(root, name, attributes):
    if attributes:
        return root.get(name)
    element = root.find(name)
    if element is None:
        return None
    return scalar_text(element)


def set_field(root, name, value, attributes):
    if attributes:
        root.set(name, value)
    else:
        old = root.find(name)
        if old is None:
            old = etree.SubElement(root, name)
        set_scalar_text(old, value)


def translate_metadata(root, layout, translator, source, target, stats):
    for name in layout.prose_fields:
        value = _prose_value(root, name, layout.metadata_attributes)
        result = _translate_scalar(value, translator, source, target, stats)
        if result is not None:
            set_field(root, name, result, layout.metadata_attributes)


def clear_hash(root, name):
    root.attrib.pop(name, None)
    remove_preserving_tails(root, root.findall(name))


def translate_links(body, policy, rewrite):
    if rewrite is None:
        return
    for link in translatable_elements(body, policy):
        href = link.get('href')
        if rewritable_link(link, href):
            link.set('href', rewrite(href))


def stamp_provenance(root, layout, source, model, digest):
    markers = [(layout.source_element, source), (layout.generator_element, model)]
    if digest is not None:
        markers.append((layout.hash_element, digest))
    for name, value in markers:
        set_field(root, name, value, layout.provenance_attributes)


def _require_translation_source(source, expected):
    if fingerprint(source.resolve()) != expected:
        raise ValueError(f'Translation source changed: {source}')


def write_translation(tree, source, source_digest, target, expected):
    target.parent.mkdir(parents=True, exist_ok=True)
    def write(path):
        tree.write(str(path), encoding='utf-8', xml_declaration=True)
        _require_translation_source(source, source_digest)
        if fingerprint(target) != expected:
            raise ValueError(f'Translation target changed: {target}')
    replace_file(target, write)


def mirror_xml(source_path, target_path, source_language, target_language, translator, stats,
               layout: XmlTranslationLayout, policy, log, *, rewrite_link=None):
    if target_path.exists() and source_path.samefile(target_path):
        raise ValueError('Translation target must be distinct from the original')
    before = stats['failed']
    expected = fingerprint(target_path)
    snapshot = source_path.read_bytes()
    source_digest = hashlib.sha256(snapshot).digest()
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.parse(io.BytesIO(snapshot), parser)
    root = tree.getroot()
    for name in layout.fields(False):
        singleton_element(root, name)
    clear_hash(root, layout.hash_element)
    translate_metadata(root, layout, translator, source_language, target_language, stats)
    if layout.language_element is not None:
        set_field(root, layout.language_element, target_language, False)
    body = root.find(layout.body_element)
    if body is not None:
        translate_body(body, translator, source_language, target_language, stats, policy, log)
        translate_links(body, policy, rewrite_link)
    _require_translation_source(source_path, source_digest)
    digest = layout.digest(snapshot) if stats['failed'] == before else None
    stamp_provenance(root, layout, source_language, translator.model, digest)
    del snapshot
    write_translation(tree, source_path, source_digest, target_path, expected)
