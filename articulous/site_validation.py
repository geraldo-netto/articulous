"""Check generated artifacts before making a completed build visible."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import chain
from threading import local
from typing import NamedTuple
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit
import stat
import re

import lxml.etree as etree
from .backends.cpu_capacity import available_cpus
from .html_documents import HTMLParsers, parse_html
from .json_array import search_rows
from .link_resolution import (
    RedirectResolver, ValidationPaths, check_link, document_base, local_path as local_path, physical_path, resolved_path,
)
from .output_paths import validate_relative_output
from .search_destination import check_search_destination, has_search_href
from .tree_entries import tree_entries
from .validation_contracts import PageReferences, ReferenceSource, ValidationPlan, ValidationResult
from .xml_fields import scalar_text


def page_route(output, path):
    route = '/' + path.relative_to(output).as_posix()
    route = route.removesuffix('index.html') if path.name == 'index.html' else route
    return quote(route, safe='/')


def _html_candidate(entry):
    return entry.name.endswith('.html') and (entry.is_symlink() or entry.is_file(follow_symlinks=False))


def _regular_html_alias(path):
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


class _PageRead(NamedTuple):
    path: Path
    references: PageReferences | None = None
    source: bytes | None = None
    problem: str = ''


def _page_source(root, path, resolved):
    if not resolved.is_relative_to(root):
        return _PageRead(resolved, problem='HTML page escapes output')
    try:
        if path.is_symlink() and not _regular_html_alias(path):
            return _PageRead(resolved)
        source = resolved.read_bytes()
    except OSError as error:
        return _PageRead(resolved, problem=f'cannot read HTML page: {error}')
    return _PageRead(resolved, source=source)


def _parse_page(page, parsers, keep_source):
    if page.source is None:
        return page
    retained = page.source if keep_source else None
    try:
        document = parse_html(page.source, parsers)
    except etree.ParserError as error:
        return _PageRead(page.path, source=retained, problem=f'HTML parse errors: {error}')
    return _PageRead(page.path, _native_references(document), retained)


def _page_batches(sources):
    batch = []
    size = 0
    for page in sources:
        length = len(page.source or b'')
        if batch and (len(batch) == 16 or size + length > 1024 * 1024):
            yield batch
            batch = []
            size = 0
        batch.append(page)
        size += length
    if batch:
        yield batch


def _parse_batch(batch, keep_source, worker):
    if not hasattr(worker, 'parsers'):
        worker.parsers = HTMLParsers()
    parsers = worker.parsers
    return [_parse_page(page, parsers, keep_source) for page in batch]


def _page_reads(root, groups, keep_source):
    sources = (_page_source(root, group.source, physical) for physical, group in groups.items())
    if len(groups) < 64 or available_cpus() < 2:
        parsers = HTMLParsers()
        for page in sources:
            yield _parse_page(page, parsers, keep_source)
        return
    worker = local()
    pending = deque()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for batch in _page_batches(sources):
            pending.append(pool.submit(_parse_batch, batch, keep_source, worker))
            if len(pending) == 3:
                yield from pending.popleft().result()
        while pending:
            yield from pending.popleft().result()


def _output_pages(root, planned_paths):
    paths = set(tree_entries(root, include=_html_candidate))
    planned = set()
    for filename in planned_paths:
        validate_relative_output(filename, reserved=())
        path = root / filename
        planned.add(path)
        if path not in paths and (path.is_symlink() or _regular_html_alias(path)):
            paths.add(path)
    return sorted(paths), planned


@dataclass(slots=True)
class _PageGroup:
    source: Path
    first: Path
    aliases: set[Path] | None = None

    def add(self, path):
        if path != self.first:
            if self.aliases is None:
                self.aliases = {self.first}
            self.aliases.add(path)

    def store(self, pages, references):
        if self.aliases is None:
            pages[self.first] = references
        else:
            for path in sorted(self.aliases):
                pages[path] = references


def _group_page_paths(root, planned_paths, identities):
    paths, planned = _output_pages(root, planned_paths)
    groups = {}
    for path in paths:
        physical = physical_path(path)
        logical = path if path in planned else physical
        if identities is not None:
            identities[logical] = physical
        if physical in groups:
            groups[physical].add(logical)
        else:
            groups[physical] = _PageGroup(path, logical)
    return groups


def _record_page(page, path, root, failures, html_errors):
    if page.source is not None and html_errors is not None:
        errors = html_errors(page.source)
        if errors:
            failures.append(f'{path.relative_to(root)}: HTML parse errors: {errors}')
    if page.problem:
        failures.append(f'{path.relative_to(root)}: {page.problem}')


def read_pages(output, failures, html_errors=None, *, planned_paths=()):
    return _read_pages(output.resolve(), failures, html_errors, planned_paths, None)


def _read_pages(root, failures, html_errors, planned_paths, identities):
    pages = {}
    groups = _group_page_paths(root, planned_paths, identities)
    with closing(_page_reads(root, groups, html_errors is not None)) as results:
        for group, page in zip(groups.values(), results, strict=True):
            _record_page(page, group.source, root, failures, html_errors)
            if page.references is not None:
                group.store(pages, page.references)
    return pages


def _native_references(document):
    if document.xpath('boolean(//template)'):
        return page_references(document)
    canonicals, links, anchors = [], [], set()
    base = None
    for node in document.xpath('//*[@*]'):
        if node.tag == 'base' and base is None:
            base = node.get('href')
        if node.tag == 'link' and _is_canonical(node.get('rel', '')) and 'href' in node.attrib:
            canonicals.append(node.get('href'))
        _collect_references(node, links, anchors)
    return PageReferences(tuple(canonicals), tuple(links), frozenset(anchors), base)


def _collect_references(node, links, anchors):
    for key, value in node.items():
        if key == 'id' or key == 'name' and node.tag == 'a':
            anchors.add(value)
        elif _is_link_attribute(node, key):
            links.append(value)
        elif key == 'content' and _is_head_image(node):
            links.append(value)


def _is_link_attribute(node, key):
    return key == 'src' or key == 'href' and node.tag != 'base'


def _is_head_image(node):
    parent = node.getparent()
    return (node.tag == 'meta' and parent is not None and parent.tag == 'head'
            and (node.get('property') == 'og:image' or node.get('name') == 'twitter:image'))


def _is_canonical(rel):
    return 'canonical' in re.split(r'[ \t\r\n\f]+', rel.lower())


def _canonical_links(document):
    links = '//link[@rel and @href and not(ancestor::template)]'
    attributes = zip(document.xpath(links + '/@rel'), document.xpath(links + '/@href'), strict=True)
    return tuple(str(href) for rel, href in attributes if _is_canonical(str(rel)))


def page_references(document: ReferenceSource) -> PageReferences:
    """Detach plain values; never retain the borrowed document or smart strings."""
    return PageReferences(
        _canonical_links(document),
        tuple(map(str, document.xpath('//@href[not(ancestor::template) and not(parent::base)] | //@src[not(ancestor::template)] | '
                                      '//head[not(ancestor::template)]/meta[@property="og:image" or @name="twitter:image"]/@content'))),
        frozenset(map(str, document.xpath('//@id[not(ancestor::template)] | //a/@name[not(ancestor::template)]'))),
        next(map(str, document.xpath('//base[not(ancestor::template)]/@href')), None),
    )


def _check_page_links(redirects, targets, path, references, failures, label):
    page_url = redirects.base + page_route(redirects.output, path)
    reference_base = document_base(page_url, references.base_href)
    shared = references.base_href is None
    for value in references.links:
        if shared and redirects.already_verified(value):
            continue
        previous = len(failures)
        check_link(redirects.output, value, reference_base, redirects.base, redirects, targets, failures, label)
        if shared and previous == len(failures):
            redirects.remember_rooted_link(value)


def validate_pages(output, base, plan, pages, failures, resolved_paths=None):
    redirects = RedirectResolver(output, base, plan.redirects, resolved_paths)
    targets = {physical_path(path, resolved_paths): references for path, references in pages.items()}
    for filename in plan.page_urls:
        if output / filename not in pages:
            failures.append(f'{filename}: expected HTML page missing')
    try:
        for path, references in pages.items():
            filename = path.relative_to(output).as_posix()
            _check_page(plan, filename, references, failures)
            _check_page_links(redirects, targets, path, references, failures, filename)
        redirects.validate_unreferenced(targets, failures)
    finally:
        redirects.verified.clear()
        redirects.links.clear()


def _check_page(plan, filename, references, failures):
    if filename not in plan.page_urls:
        failures.append(f'{filename}: unexpected HTML page')
        return
    expected = plan.page_urls[filename]
    canonicals = (expected,) if plan.require_canonicals else ()
    if references.canonicals != canonicals:
        message = f'canonical must be {expected}' if plan.require_canonicals else 'canonical must be absent'
        failures.append(f'{filename}: {message}')


def _search_urls(path, require_search_client_rows=False, base=''):
    base_scheme = (urlsplit(base).scheme or 'https') if require_search_client_rows else ''
    with path.open(encoding='utf-8') as source:
        for row in search_rows(source):
            if not isinstance(row.get('url'), str):
                raise ValueError('Search entry must have a string URL')
            if require_search_client_rows:
                _validate_search_client_row(row, base_scheme)
            yield row['url']


def _validate_search_client_row(row, base_scheme='https'):
    if not has_search_href(row['url']) or not all(isinstance(row.get(field), str) for field in ('title', 'description')):
        raise ValueError('SearchClient rows require a nonempty URL and string title and description')
    tags = row.get('tags')
    if tags is not None and (not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags)):
        raise ValueError('SearchClient row tags must be an array of strings')
    try:
        check_search_destination(row['url'], base_scheme)
    except ValueError as error:
        raise ValueError(f'SearchClient row URL is not a valid HTTP(S) destination: {error}') from error


def _artifact_path(output, name):
    validate_relative_output(name, reserved=())
    path = physical_path(output / name)
    if not path.is_relative_to(output.resolve()):
        raise ValueError(f'Artifact escapes output: {name}')
    return path


def validate_search(output, plan, failures, base=''):
    count = 0
    urls = set()
    try:
        path = _artifact_path(output, plan.search_path)
        for url in _search_urls(path, plan.require_search_client_rows, base):
            urls.add(url)
            count += 1
    except (OSError, ValueError, RecursionError) as error:
        failures.append(f'{plan.search_path}: {error}')
        return 0
    if count != len(plan.search_urls) or urls != plan.search_urls:
        failures.append('Search article set does not match publication policies')
    return count


_SITEMAP_NAMESPACE = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
_SITEMAP_ENTRIES = {_SITEMAP_NAMESPACE + 'urlset': 'url', _SITEMAP_NAMESPACE + 'sitemapindex': 'sitemap'}


def _sitemap_entries(path):
    with Path(path).open('rb') as source:
        events = iter(etree.iterparse(source, events=('end',), resolve_entities=False, no_network=True))
        first = next(events)
        root = first[1].getroottree().getroot()
        if root.tag not in _SITEMAP_ENTRIES:
            raise ValueError(f'Unsupported sitemap document: {root.tag}')
        yield etree.QName(root).localname
        expected = _SITEMAP_NAMESPACE + _SITEMAP_ENTRIES[root.tag]
        for _, entry in chain((first,), events):
            if entry.getparent() is root:
                if entry.tag != expected:
                    raise ValueError('Unexpected sitemap entry')
                value = _sitemap_location(entry, _SITEMAP_NAMESPACE)
                root.remove(entry)
                yield value


def _sitemap_location(entry, namespace):
    nodes = entry.findall(namespace + 'loc')
    value = scalar_text(nodes[0]).strip() if len(nodes) == 1 else ""
    if not value:
        raise ValueError('Sitemap entry requires one nonempty loc')
    return value


def _sitemap_target(output, value, base, resolved_paths):
    try:
        return resolved_path(output, value, base, resolved_paths)
    except ValueError:
        return None


def sitemap_index_targets(output, base, values, failures, resolved_paths=None):
    for value in values:
        target = _sitemap_target(output, value, base, resolved_paths)
        if target is None or not target.is_file():
            failures.append(f'Sitemap index target missing: {value}')
        else:
            yield target


def _sitemap_urls(output, base, path, failures, resolved_paths):
    pending, seen = [physical_path(path)], set()
    while pending:
        current = pending.pop()
        if current in seen:
            failures.append(f'Duplicate or cyclic sitemap index target: {current}')
            continue
        seen.add(current)
        initial = len(pending)
        try:
            with closing(_sitemap_entries(current)) as values:
                if next(values) == 'sitemapindex':
                    pending.extend(sitemap_index_targets(output, base, values, failures, resolved_paths))
                else:
                    yield from values
        except (OSError, ValueError, etree.XMLSyntaxError) as error:
            del pending[initial:]
            failures.append(f'{current}: {error}')


def validate_sitemap(output, base, plan, failures, resolved_paths=None):
    try:
        path = _artifact_path(output, plan.sitemap_path)
    except (OSError, ValueError) as error:
        failures.append(f'{plan.sitemap_path}: {error}')
        return 0
    urls = _sitemap_urls(output, base, path, failures, resolved_paths)
    canonicals = {(physical_path(output / name, resolved_paths), url) for name, url in plan.page_urls.items()}
    seen = set()
    invalid_targets = []
    count = 0
    for url in urls:
        count += 1
        seen.add(url)
        target = _sitemap_target(output, url, base, resolved_paths)
        if (target, url) not in canonicals:
            invalid_targets.append(f'Sitemap target missing or noncanonical: {url}')
    if count != len(seen):
        failures.append('Duplicate sitemap URLs')
    if seen != plan.sitemap_urls:
        failures.append('Sitemap URL set does not match publication plan')
    failures.extend(invalid_targets)
    return count


def validate_site(output, base: str, plan: ValidationPlan, *, html_errors=None):
    """Borrow the stable output/plan during validation; return only scalar counts."""
    output = output.resolve()
    base = base.rstrip('/')
    failures = []
    resolved_paths = ValidationPaths(base, resolved_root=output)
    try:
        pages = _read_pages(output, failures, html_errors, plan.page_urls, resolved_paths.pages)
        validate_pages(output, base, plan, pages, failures, resolved_paths)
        page_count = len(pages)
        del pages
        search = validate_search(output, plan, failures, base)
        sitemap = validate_sitemap(output, base, plan, failures, resolved_paths)
        if failures:
            raise ValueError('\n'.join(failures))
        return ValidationResult(page_count, search, sitemap)
    finally:
        resolved_paths.clear()
