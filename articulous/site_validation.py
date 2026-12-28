"""Check generated artifacts before making a completed build visible."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import chain
from typing import NamedTuple
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
import os
import stat
import re

import lxml.etree as etree
from .backends.cpu_capacity import available_cpus
from .html_documents import HTMLParsers, parse_html
from .json_array import search_rows
from .output_paths import validate_relative_output
from .search_destination import check_search_destination, has_search_href
from .sections import decode_url_component, decode_web_url_path, url_origin
from .tree_entries import tree_entries
from .validation_contracts import PageReferences, ReferenceSource, ValidationPlan, ValidationResult


def page_route(output, path):
    route = '/' + path.relative_to(output).as_posix()
    route = route.removesuffix('index.html') if path.name == 'index.html' else route
    return quote(route, safe='/')


def _same_publication_origin(parsed, origin):
    if not origin.scheme and not origin.netloc:
        return not parsed.scheme and not parsed.netloc
    return parsed.scheme in ('http', 'https') and url_origin(parsed) == url_origin(origin)


def _physical_path(path):
    return Path(os.path.realpath(path))


def _contained_target(root, path, value):
    target = _physical_path(path)
    if not target.is_relative_to(root):
        raise ValueError(f'Local URL escapes output: {value}')
    return target


def local_path(output, value, base):
    parsed = urlsplit(urljoin(base.rstrip('/') + '/', value))
    origin = urlsplit(base)
    if not _same_publication_origin(parsed, origin):
        return None
    prefix = decode_web_url_path(origin.path).rstrip('/') + '/'
    decoded = decode_web_url_path(parsed.path)
    if decoded == prefix.rstrip('/'):
        decoded += '/'
    if not decoded.startswith(prefix):
        return None
    root = output.resolve()
    target = _contained_target(root, root / decoded[len(prefix):], value)
    if parsed.path.endswith('/') or target.is_dir():
        target /= 'index.html'
        if target.is_symlink():
            target = _contained_target(root, target, value)
    return target


_MAX_LINK_CACHE_ENTRIES = 4096


def _remember_link_resolution(cache, key, value):
    if len(cache) >= _MAX_LINK_CACHE_ENTRIES:
        cache.clear()
    cache[key] = value


def resolved_path(output, value, base, resolved_paths):
    if resolved_paths is None:
        return local_path(output, value, base)
    parsed = urlsplit(urljoin(base.rstrip('/') + '/', value))
    key = output, base, parsed.scheme, parsed.netloc, parsed.path
    if key not in resolved_paths:
        _remember_link_resolution(resolved_paths, key, local_path(output, value, base))
    return resolved_paths[key]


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


def _page_source(root, path):
    resolved = _physical_path(path)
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
    return _PageRead(page.path, page_references(document), retained)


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


def _parse_batch(batch, keep_source):
    parsers = HTMLParsers()
    return [_parse_page(page, parsers, keep_source) for page in batch]


def _page_reads(root, paths, keep_source):
    sources = (_page_source(root, path) for path in paths)
    if len(paths) < 64 or available_cpus() < 2:
        parsers = HTMLParsers()
        for page in sources:
            yield _parse_page(page, parsers, keep_source)
        return
    pending = deque()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for batch in _page_batches(sources):
            pending.append(pool.submit(_parse_batch, batch, keep_source))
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
        if path.is_symlink() or _regular_html_alias(path):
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


def _group_page_paths(root, planned_paths):
    paths, planned = _output_pages(root, planned_paths)
    groups = {}
    for path in paths:
        physical = _physical_path(path)
        logical = path if path in planned else physical
        if physical in groups:
            groups[physical].add(logical)
        else:
            groups[physical] = _PageGroup(path, logical)
    return groups.values()


def _record_page(page, path, root, failures, html_errors):
    if page.source is not None and html_errors is not None:
        errors = html_errors(page.source)
        if errors:
            failures.append(f'{path.relative_to(root)}: HTML parse errors: {errors}')
    if page.problem:
        failures.append(f'{path.relative_to(root)}: {page.problem}')


def read_pages(output, failures, html_errors=None, *, planned_paths=()):
    pages = {}
    root = output.resolve()
    groups = _group_page_paths(root, planned_paths)
    sources = [group.source for group in groups]
    with closing(_page_reads(root, sources, html_errors is not None)) as results:
        for group, page in zip(groups, results, strict=True):
            _record_page(page, group.source, root, failures, html_errors)
            if page.references is not None:
                group.store(pages, page.references)
    return pages


def _canonical_links(document):
    links = '//link[@rel and @href and not(ancestor::template)]'
    attributes = zip(document.xpath(links + '/@rel'), document.xpath(links + '/@href'), strict=True)
    return tuple(str(href) for rel, href in attributes
                 if 'canonical' in re.split(r'[ \t\r\n\f]+', str(rel).lower()))


def page_references(document: ReferenceSource) -> PageReferences:
    """Detach plain values; never retain the borrowed document or smart strings."""
    return PageReferences(
        _canonical_links(document),
        tuple(map(str, document.xpath('//@href[not(ancestor::template) and not(parent::base)] | //@src[not(ancestor::template)] | '
                                      '//head/meta[@property="og:image" or @name="twitter:image"]/@content'))),
        frozenset(map(str, document.xpath('//@id[not(ancestor::template)] | //a/@name[not(ancestor::template)]'))),
        next(map(str, document.xpath('//base[not(ancestor::template)]/@href')), None),
    )


def _redirect_url(previous, destination):
    if '#' in destination:
        return destination
    return urlunsplit(urlsplit(destination)._replace(fragment=urlsplit(previous).fragment))


@dataclass(frozen=True)
class _RedirectSuffix:
    target: object = None
    url: str = ''
    error: str = ''

    def after(self, url):
        if not self.error and '#' not in self.url and '#' in url:
            return replace(self, url=self.url + '#' + urlsplit(url).fragment)
        return self


class _RedirectResolver:
    def __init__(self, output, base, redirects, paths):
        self.output = output
        self.base = base
        self.redirects = redirects
        self.prefix = urlsplit(base).path.rstrip('/')
        self.paths = paths
        self.suffixes = {}
        self.links = {}

    def _route(self, url):
        path = urlsplit(url).path
        route = path.removeprefix(self.prefix) or '/'
        if route in self.redirects:
            return route
        relative = decode_web_url_path(path).removeprefix(decode_web_url_path(self.prefix)) or '/'
        return quote(relative, safe='/')

    def _step(self, route):
        value = self.redirects[route]
        url = self.base.rstrip('/') + value
        target = resolved_path(self.output, url, self.base, self.paths)
        if target is None:
            self.suffixes[route] = _RedirectSuffix(error=f'missing redirect target {value}')
            return None, url
        following = self._route(url)
        if following not in self.redirects:
            self.suffixes[route] = _RedirectSuffix(target, url)
            return None, url
        return following, url

    def _record_loop(self, trail, repeated):
        routes = tuple(trail)
        for route in routes[routes.index(repeated):]:
            self.suffixes[route] = _RedirectSuffix(error=f'redirect loop for {route}')

    def _resolve(self, first):
        route = first
        trail = {}
        while route is not None and route not in self.suffixes:
            if route in trail:
                self._record_loop(trail, route)
                break
            following, url = self._step(route)
            trail[route] = following, url
            route = following
        for route in reversed(trail):
            if route not in self.suffixes:
                following, url = trail[route]
                self.suffixes[route] = self.suffixes[following].after(url)
        return self.suffixes[first]

    def follow(self, target, resolved, failures, label):
        route = self._route(resolved)
        if route not in self.redirects:
            return target, resolved
        suffix = self._resolve(route)
        if suffix.error:
            failures.append(f'{label}: {suffix.error}')
            return None, resolved
        return suffix.target, _redirect_url(resolved, suffix.url)

    def validate_unreferenced(self, pages, failures):
        for route in self.redirects:
            if route in self.suffixes:
                continue
            try:
                suffix = self._resolve(route)
                if suffix.error:
                    failures.append(f'{route}: {suffix.error}')
                elif not suffix.target.is_file():
                    failures.append(f'{route}: missing redirect target {suffix.url}')
                else:
                    _check_fragment(suffix.url, pages.get(suffix.target), suffix.url, failures, route)
            except ValueError as error:
                failures.append(f'{route}: invalid redirect: {error}')

    def _link_target(self, url, failures, label):
        target = resolved_path(self.output, url, self.base, self.paths)
        if target is None:
            return None, url, False
        target, final = self.follow(target, url, failures, label)
        return target, final, target is not None and target.is_file()

    def link(self, resolved, failures, label):
        url = resolved.partition('#')[0]
        key = url.partition('?')[0]
        if key not in self.links:
            result = self._link_target(url, failures, label)
            if result[0] is None:
                return result
            _remember_link_resolution(self.links, key, result)
        target, final, exists = self.links[key]
        return target, final if '#' in final else resolved, exists


def check_link(output, value, page_url, base, redirects, pages, failures, label, resolved_paths=None):
    try:
        resolved = urljoin(page_url, value)
        if not isinstance(redirects, _RedirectResolver):
            redirects = _RedirectResolver(output, base, redirects, resolved_paths)
        target, final, exists = redirects.link(resolved, failures, label)
        if target is not None:
            if exists:
                _check_fragment(final, pages.get(target), value, failures, label)
            else:
                failures.append(f'{label}: missing {value}')
    except ValueError as error:
        failures.append(f'{label}: invalid link {value}: {error}')


def _check_fragment(resolved, document, value, failures, label):
    fragment = decode_url_component(urlsplit(resolved).fragment.partition(':~:text=')[0])
    if not fragment:
        return
    if document is not None and fragment.lower() != 'top':
        if fragment not in document.anchors:
            failures.append(f'{label}: missing fragment {value}')


def document_base(page_url, href):
    if href is None:
        return page_url
    try:
        resolved = urljoin(page_url, href)
        parsed = urlsplit(resolved)
        if parsed.scheme in ('http', 'https') and not url_origin(parsed)[1]:
            return page_url
        if parsed.scheme in ('data', 'javascript'):
            return page_url
        return resolved
    except ValueError:
        return page_url


_MAX_VERIFIED_LINKS = 4096


def _remember_rooted_link(verified, value):
    if not value.startswith(('/', 'https://', 'http://')):
        return
    parts = urlsplit(value)
    if parts.netloc or parts.path.startswith('/'):
        if len(verified) >= _MAX_VERIFIED_LINKS:
            verified.clear()
        verified.add(value)


def _check_page_links(redirects, targets, path, references, failures, label, verified):
    page_url = redirects.base + page_route(redirects.output, path)
    reference_base = document_base(page_url, references.base_href)
    shared = references.base_href is None
    for value in references.links:
        if shared and value in verified:
            continue
        previous = len(failures)
        check_link(redirects.output, value, reference_base, redirects.base, redirects, targets, failures, label)
        if shared and previous == len(failures):
            _remember_rooted_link(verified, value)


def validate_pages(output, base, plan, pages, failures, resolved_paths=None):
    redirects = _RedirectResolver(output, base, plan.redirects, resolved_paths)
    verified = set()
    targets = {_physical_path(path): references for path, references in pages.items()}
    for filename in plan.page_urls:
        if output / filename not in pages:
            failures.append(f'{filename}: expected HTML page missing')
    try:
        for path, references in pages.items():
            filename = path.relative_to(output).as_posix()
            _check_page(plan, filename, references, failures)
            _check_page_links(redirects, targets, path, references, failures, filename, verified)
        redirects.validate_unreferenced(targets, failures)
    finally:
        verified.clear()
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


def validate_search(output, plan, failures, base=''):
    count = 0
    urls = set()
    try:
        for url in _search_urls(output / plan.search_path, plan.require_search_client_rows, base):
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


def sitemap_document(path):
    with closing(_sitemap_entries(path)) as values:
        kind = next(values)
        return kind, tuple(values)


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
    if len(nodes) != 1 or len(nodes[0]) or not (nodes[0].text or '').strip():
        raise ValueError('Sitemap entry requires one nonempty loc')
    return nodes[0].text.strip()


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


def sitemap_locations(output, base, path, failures, resolved_paths=None):
    return list(_sitemap_urls(output, base, path, failures, resolved_paths, complete=True))


def _sitemap_urls(output, base, path, failures, resolved_paths, *, complete=False):
    pending, seen = [_physical_path(path)], set()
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
                    yield from tuple(values) if complete else values
        except (OSError, ValueError, etree.XMLSyntaxError) as error:
            del pending[initial:]
            failures.append(f'{current}: {error}')


def validate_sitemap(output, base, plan, failures, resolved_paths=None):
    urls = _sitemap_urls(output, base, output / plan.sitemap_path, failures, resolved_paths)
    canonicals = {(_physical_path(output / name), url) for name, url in plan.page_urls.items()}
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
    pages = read_pages(output, failures, html_errors, planned_paths=plan.page_urls)
    resolved_paths = {}
    try:
        validate_pages(output, base, plan, pages, failures, resolved_paths)
        search = validate_search(output, plan, failures, base)
        sitemap = validate_sitemap(output, base, plan, failures, resolved_paths)
        if failures:
            raise ValueError('\n'.join(failures))
        return ValidationResult(len(pages), search, sitemap)
    finally:
        resolved_paths.clear()
