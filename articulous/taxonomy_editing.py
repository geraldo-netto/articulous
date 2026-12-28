"""Transactional XML tag corrections with caller-defined provenance semantics."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
from fnmatch import fnmatch
from graphlib import TopologicalSorter
import lxml.etree as etree

from .filesystem import open_regular_file
from .source_files import SOURCE_STAGE_PREFIX
from .tree_entries import tree_entries
from .source_transactions import source_transaction
from .taxonomy_contracts import TaxonomyEdits, TaxonomyLayout
from .xml_fields import remove_preserving_tails, scalar_text, set_scalar_text, singleton_element


def validate_map(mapping):
    if not isinstance(mapping, dict):
        raise ValueError('Tag map must be an object with string keys and string/null values')
    for key, value in mapping.items():
        if not isinstance(key, str) or (value is not None and not isinstance(value, str)):
            raise ValueError('Tag map must have string keys and string/null values')
        _validate_edit(key, value)


def _validate_edit(key, value):
    if not key or key != key.strip():
        raise ValueError('Tag map keys must be nonempty and trimmed')
    for text in (key, value):
        try:
            etree.Element('tag').text = text
        except (ValueError, UnicodeError) as error:
            raise ValueError('Tag map contains text invalid in XML') from error


def _read_document(path, expected):
    with open_regular_file(path) as source:
        content = source.read()
    if sha256(content).digest() != expected:
        raise ValueError(f'Import destination changed during staging: {path}')
    return _parse_document(content, path)


def _parse_document(content, path):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.parse(BytesIO(content), parser, base_url=str(path))


def _provenance_fields(tree, provenance):
    if provenance is None:
        return None
    root = tree.getroot()
    return _optional_scalar(root, provenance.source_element), _optional_scalar(root, provenance.hash_element)


def _optional_scalar(root, name):
    node = singleton_element(root, name)
    return None if node is None else scalar_text(node)


def _advance_pattern(parts, positions, entry):
    matched = set()
    for pos in positions:
        while parts[pos] == '**':
            if not entry.is_symlink():
                matched.add(pos)
            pos += 1
        if fnmatch(entry.name, parts[pos]):
            matched.add(pos + 1)
    return matched


def _glob_documents(root, parts):
    pending = [(root, {0})]
    while pending:
        directory, positions = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                matched = _advance_pattern(parts, positions, entry)
                if len(parts) in matched:
                    if entry.is_file():
                        yield Path(entry.path)
                    matched.remove(len(parts))
                if matched and not entry.name.startswith(SOURCE_STAGE_PREFIX) and entry.is_dir():
                    pending.append((Path(entry.path), matched))


def _recursive_file_matches(root, pattern):
    for path in tree_entries(root, skip_directory_prefix=SOURCE_STAGE_PREFIX):
        if fnmatch(path.name, pattern) and path.is_file():
            yield path


def _pattern_parts(pattern):
    path = Path(pattern)
    if path.is_absolute() or not path.parts or '..' in path.parts:
        raise ValueError('Expected a relative taxonomy file pattern')
    if path.name == '**' or pattern.endswith('/'):
        raise ValueError('Expected a taxonomy pattern selecting files')
    if any('**' in part and part != '**' for part in path.parts):
        raise ValueError('Recursive wildcards must be entire path components')
    return path.parts


def _document_paths(root, pattern):
    parts = _pattern_parts(pattern)
    if set(parts[:-1]) == {'**'}:
        return sorted(_recursive_file_matches(root, parts[-1]))
    return sorted(_glob_documents(root, parts))


def _stage_tags(path, relative, transaction, layout, mapping, staged):
    content, _ = transaction.capture_bytes(relative)
    tree = _parse_document(content, path)
    metadata = _provenance_fields(tree, layout.provenance)
    changed = replace_tags(tree, mapping, layout.tag_element)
    if changed:
        stage_document(transaction, relative, tree, staged=staged)
    return metadata, changed


def _stage_edits(content, transaction, layout, mapping, staged):
    metadata = {}
    rewritten = 0
    for path in _document_paths(content, layout.pattern):
        relative = path.relative_to(content)
        fields, changed = _stage_tags(path, relative, transaction, layout, mapping, staged)
        if fields is not None:
            metadata[relative] = fields
        rewritten += changed
    return metadata, rewritten


def _current_provenance(metadata, transaction, provenance):
    current = {}
    if provenance is None:
        return current
    for relative, (source, recorded) in metadata.items():
        if source:
            source_relative = provenance.source_reference(relative, source)
            if (source_relative in metadata
                    and recorded == provenance.hash_fingerprint(transaction.capture(source_relative))):
                current[relative] = source_relative
    return current


def replace_tags(tree, mapping, tag_element):
    root = tree.getroot()
    seen = set()
    removed = []
    changed = False
    for node in root.findall(tag_element):
        original = scalar_text(node).strip()
        value = (mapping.get(original, original) or '').strip()
        if not value or value in seen:
            removed.append(node)
            changed = True
        else:
            seen.add(value)
            if value != original:
                set_scalar_text(node, value)
                changed = True
    remove_preserving_tails(root, removed)
    return changed


def stage_document(transaction, relative, tree, *, staged=None):
    content = etree.tostring(tree, encoding='utf-8', xml_declaration=True)
    transaction.write(relative, content, force=True)
    if staged is not None:
        staged[relative] = sha256(content).digest()


def _staged_generation(transaction, relative, staged):
    if relative in staged:
        return transaction.stage / relative, staged[relative]
    return transaction.destination(relative), transaction.capture(relative)


def _refresh_document(transaction, relative, source_relative, provenance, staged):
    if relative not in staged and source_relative not in staged:
        return False
    _, source_digest = _staged_generation(transaction, source_relative, staged)
    fresh = provenance.hash_fingerprint(source_digest)
    path, expected = _staged_generation(transaction, relative, staged)
    tree = _read_document(path, expected)
    node = singleton_element(tree.getroot(), provenance.hash_element)
    if scalar_text(node) == fresh:
        return False
    set_scalar_text(node, fresh)
    stage_document(transaction, relative, tree, staged=staged)
    return True


def _refresh_provenance(current, transaction, provenance, staged):
    refreshed = 0
    dependencies = {relative: (source,) for relative, source in current.items()}
    for relative in TopologicalSorter(dependencies).static_order():
        if relative in current and _refresh_document(transaction, relative, current[relative], provenance, staged):
            refreshed += 1
    return refreshed


def apply_map(content: Path, mapping, layout: TaxonomyLayout) -> TaxonomyEdits:
    validate_map(mapping)
    etree.Element(layout.tag_element)
    with source_transaction(content) as transaction:
        staged = {} if layout.provenance is not None else None
        metadata, rewritten = _stage_edits(content, transaction, layout, mapping, staged)
        current = _current_provenance(metadata, transaction, layout.provenance)
        refreshed = _refresh_provenance(current, transaction, layout.provenance, staged)
    return TaxonomyEdits(rewritten, refreshed)
