"""Parse generated HTML with a UTF-8 fallback for undeclared input."""
from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF8
from html.parser import HTMLParser
import re

from lxml import html


_ENCODING_MARKER = re.compile(rb'<(?:meta\b|\?xml\b)', re.IGNORECASE)
_CHARSET = re.compile(r'\bcharset\s*=', re.IGNORECASE)


class _EncodingDeclaration(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag != 'meta':
            return
        attrs = dict(attrs)
        if attrs.get('charset') or _content_type_charset(attrs):
            self.found = True

    def handle_pi(self, data):
        if re.match(r'^xml\s+.*\bencoding\s*=', data, re.IGNORECASE | re.DOTALL):
            self.found = True


def _content_type_charset(attrs):
    return ((attrs.get('http-equiv') or '').lower() == 'content-type'
            and _CHARSET.search(attrs.get('content') or '') is not None)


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


def parse_html(raw, parser=None):
    if _use_utf8_fallback(raw):
        parser = html.HTMLParser(encoding='UTF-8')
    return html.fromstring(raw, parser=parser)
