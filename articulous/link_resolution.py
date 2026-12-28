"""Resolve local publication URLs, fragments and redirects for a single validation pass."""
from collections import OrderedDict
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
import os

from .sections import decode_url_component, decode_web_url_path, url_origin


class ValidationPaths:
    def __init__(self, base, cache=None, *, resolved_root=None):
        self.base = base
        self.resolved_root = resolved_root
        self.cache = OrderedDict() if cache is None else cache
        self.pages = {}

    def clear(self):
        self.cache.clear()
        self.pages.clear()

    @cached_property
    def parsed(self):
        return urlsplit(self.base)

    @cached_property
    def origin(self):
        return url_origin(self.parsed)

    @cached_property
    def prefix(self):
        return decode_web_url_path(self.parsed.path).rstrip('/') + '/'

    def same_origin(self, parsed):
        if not self.parsed.scheme and not self.parsed.netloc:
            return not parsed.scheme and not parsed.netloc
        return parsed.scheme in ('http', 'https') and url_origin(parsed) == self.origin


def physical_path(path, paths=None):
    if isinstance(paths, ValidationPaths) and path in paths.pages:
        return paths.pages[path]
    return Path(os.path.realpath(path))


def _contained_target(root, path, value, paths):
    target = physical_path(path, paths)
    if not target.is_relative_to(root):
        raise ValueError(f'Local URL escapes output: {value}')
    return target


def local_path(output, value, base):
    parsed = urlsplit(urljoin(base.rstrip('/') + '/', value))
    return _local_target(output, value, parsed, ValidationPaths(base))


def _local_target(output, value, parsed, paths):
    if not paths.same_origin(parsed):
        return None
    prefix = paths.prefix
    decoded = decode_web_url_path(parsed.path)
    if decoded == prefix.rstrip('/'):
        decoded += '/'
    if not decoded.startswith(prefix):
        return None
    root = output if output == paths.resolved_root else output.resolve()
    target = _contained_target(root, root / decoded[len(prefix):], value, paths)
    if parsed.path.endswith('/') or target.is_dir():
        target /= 'index.html'
        if target.is_symlink():
            target = _contained_target(root, target, value, paths)
    return target


_MAX_LINK_CACHE_ENTRIES = 4096


def _reuse(cache, key):
    if key not in cache:
        return False
    if isinstance(cache, OrderedDict):
        cache.move_to_end(key)
    else:
        cache[key] = cache.pop(key)
    return True


def _remember_link_resolution(cache, key, value):
    if len(cache) >= _MAX_LINK_CACHE_ENTRIES:
        cache.pop(next(iter(cache)))
    cache[key] = value


def resolved_path(output, value, base, resolved_paths):
    if resolved_paths is None:
        return local_path(output, value, base)
    parsed = urlsplit(urljoin(base.rstrip('/') + '/', value))
    key = output, base, parsed.scheme, parsed.netloc, parsed.path
    paths = resolved_paths if isinstance(resolved_paths, ValidationPaths) else ValidationPaths(base, resolved_paths)
    if not _reuse(paths.cache, key):
        _remember_link_resolution(paths.cache, key, _local_target(output, value, parsed, paths))
    return paths.cache[key]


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


def _validate_redirect_path(value, *, source):
    if not isinstance(value, str) or not value.startswith('/') or value.startswith('//'):
        raise ValueError(f'invalid redirect path: {value!r}')
    if source and ('?' in value or '#' in value):
        raise ValueError(f'invalid redirect source: {value!r}')
    try:
        decode_web_url_path(value.partition('#')[0].partition('?')[0])
    except ValueError as error:
        raise ValueError(f'invalid redirect path: {error}') from error


class RedirectResolver:
    def __init__(self, output, base, redirects, paths):
        self.output = output
        self.base = base
        for source, destination in redirects.items():
            _validate_redirect_path(source, source=True)
            _validate_redirect_path(destination, source=False)
        self.redirects = redirects
        self.paths = paths
        publication = paths if isinstance(paths, ValidationPaths) else ValidationPaths(base)
        self.prefix = publication.parsed.path.rstrip('/')
        self.suffixes = {}
        self.links = OrderedDict()
        self.verified = OrderedDict()

    def already_verified(self, value):
        return _reuse(self.verified, value)

    def remember_rooted_link(self, value):
        if not value.startswith(('/', 'https://', 'http://')):
            return
        parts = urlsplit(value)
        if parts.netloc or parts.path.startswith('/'):
            _remember_link_resolution(self.verified, value, None)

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
        if not _reuse(self.links, key):
            result = self._link_target(url, failures, label)
            if result[0] is None:
                return result
            _remember_link_resolution(self.links, key, result)
        target, final, exists = self.links[key]
        return target, final if '#' in final else resolved, exists


def check_link(output, value, page_url, base, redirects, pages, failures, label, resolved_paths=None):
    try:
        resolved = urljoin(page_url, value)
        if not isinstance(redirects, RedirectResolver):
            redirects = RedirectResolver(output, base, redirects, resolved_paths)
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
