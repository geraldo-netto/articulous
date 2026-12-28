"""Parse generated HTML with a UTF-8 fallback for input without a usable declaration."""
from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF8
from html.parser import HTMLParser
import re

from lxml import html


_ENCODING_MARKER = re.compile(rb'<(?:meta\b|\?xml\b)', re.IGNORECASE)
_CHARSET = re.compile(r'charset=(.*)', re.IGNORECASE | re.DOTALL)


def _supported_charset(name):
    try:
        html.HTMLParser(encoding=name)
    except (LookupError, ValueError):
        return False
    return True


class _EncodingDeclaration(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag != 'meta':
            return
        attrs = dict(attrs)
        names = (attrs.get('charset'), _content_type_charset(attrs))
        if any(name and _supported_charset(name) for name in names):
            self.found = True

    def handle_pi(self, data):
        declaration = re.match(
            r'''^xml\s+(?:version\s*=\s*(["'])1\.[0-9]+\1\s+)?encoding\s*=\s*(["'])([A-Za-z][A-Za-z0-9._-]*)\2''',
            data, re.IGNORECASE | re.ASCII,
        )
        if declaration and _supported_charset(declaration[3]):
            self.found = True


def _content_type_charset(attrs):
    if (attrs.get('http-equiv') or '').lower() != 'content-type':
        return None
    match = _CHARSET.search(attrs.get('content') or '')
    return match and match[1]


def _declares_encoding(raw):
    if not _ENCODING_MARKER.search(raw):
        return False
    declaration = _EncodingDeclaration()
    try:
        start, stop = 0, 1024
        while start < len(raw):
            declaration.feed(raw[start:stop].decode('latin-1'))
            if declaration.found:
                return True
            start, stop = stop, stop * 2
        declaration.close()
    except AssertionError:
        return True
    return declaration.found


def _use_utf8_fallback(raw):
    if raw.isascii() or raw.startswith((BOM_UTF8, BOM_UTF16_LE, BOM_UTF16_BE, b'<\0', b'\0<')):
        return False
    if _declares_encoding(raw):
        return False
    try:
        raw.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return True


class HTMLParsers:
    """Reusable native and UTF-8 parsers with the same non-encoding options."""

    def __init__(self, **options):
        self.native = html.HTMLParser(**options)
        self.utf8 = html.HTMLParser(encoding='UTF-8', **options)


def parse_html(raw, parsers: HTMLParsers | None = None):
    if _use_utf8_fallback(raw):
        parser = parsers.utf8 if parsers is not None else html.HTMLParser(encoding='UTF-8')
    else:
        parser = parsers.native if parsers is not None else None
    return html.fromstring(raw, parser=parser)
