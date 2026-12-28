"""Structural HTTP(S) destination checks for packaged SearchClient rows."""
from functools import lru_cache
from ipaddress import IPv6Address
import re
from urllib.parse import unquote

import idna


_SEARCH_SCHEME = re.compile(r'^([a-zA-Z][a-zA-Z0-9+.-]*):')
_SEARCH_AUTHORITY = re.compile(r'(?:\[([0-9A-Fa-f:.]+)\]|([^\[\]:]+))(?::([0-9]*))?')
_SEARCH_HOST_FORBIDDEN = re.compile(r'[\x00-\x20\x7f#%/:<>?@\[\\\]\^|\ud800-\udfff]')
_SEARCH_IPV4_END = re.compile(r'(?:[0-9]+|0[xX][0-9a-fA-F]*)')
_SEARCH_URL_TRIM = ''.join(map(chr, range(33)))
_SEARCH_TEXT_TRIM = '\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
_SEARCH_IPV4_RADICES = {8: '[0-7]*', 10: '[0-9]+', 16: '[0-9a-fA-F]*'}


def _search_ipv4_number(part):
    if part[:2].lower() == '0x':
        radix, digits = 16, part[2:]
    elif part.startswith('0'):
        radix, digits = 8, part[1:]
    else:
        radix, digits = 10, part
    if not re.fullmatch(_SEARCH_IPV4_RADICES[radix], digits):
        raise ValueError('Invalid IPv4 number')
    digits = digits.lstrip('0')
    if len(digits) > 11:
        raise ValueError('IPv4 number out of range')
    return int(digits or '0', radix)


def _unicode_label(label):
    if not label.isascii() or label.endswith('-'):
        raise ValueError('Invalid encoded host label')
    decoded = label[4:].encode('ascii').decode('punycode')
    if not decoded or decoded != idna.uts46_remap(decoded, std3_rules=False) or '.' in decoded:
        raise ValueError('Invalid encoded host label')
    return decoded


def _check_domain_label(label):
    if label.startswith('xn--'):
        label = _unicode_label(label)
    if label.isascii():
        return
    idna.check_initial_combiner(label)
    idna.check_bidi(label)
    for position, char in enumerate(label):
        if char in '\u200c\u200d' and not idna.valid_contextj(label, position):
            raise ValueError('Invalid host joiner context')


def _search_domain(host):
    host = idna.uts46_remap(unquote(host, errors='strict'), std3_rules=False)
    if not host or _SEARCH_HOST_FORBIDDEN.search(host):
        raise ValueError('Invalid host')
    labels = host.removesuffix('.').split('.')
    for label in labels:
        _check_domain_label(label)
    if not _SEARCH_IPV4_END.fullmatch(labels[-1]):
        return
    numbers = list(map(_search_ipv4_number, labels))
    if len(numbers) > 4 or max(numbers[:-1], default=0) > 255 or numbers[-1] >= 256 ** (5 - len(numbers)):
        raise ValueError('IPv4 host out of range')


def _search_authority(value):
    authority = re.split(r'[/\\?#]', value.lstrip('/\\'), maxsplit=1)[0].rpartition('@')[2]
    validate_web_authority(authority)


@lru_cache(maxsize=32)
def validate_web_authority(authority):
    match = _SEARCH_AUTHORITY.fullmatch(authority)
    if not match:
        raise ValueError('Invalid authority')
    ipv6, host, port = match.groups()
    if ipv6:
        IPv6Address(ipv6)
    else:
        _search_domain(host)
    digits = (port or '').lstrip('0')
    if len(digits) > 5 or int(digits or '0') > 65535:
        raise ValueError('Invalid port')


def check_search_destination(url, base_scheme):
    value = url.translate({9: None, 10: None, 13: None}).strip(_SEARCH_URL_TRIM)
    match = _SEARCH_SCHEME.match(value)
    scheme = match[1].lower() if match else base_scheme
    if scheme not in ('http', 'https'):
        raise ValueError('Expected HTTP(S)')
    destination = value[match.end():] if match else value
    if scheme != base_scheme or destination[:2].replace('\\', '/') == '//':
        _search_authority(destination)


def has_search_href(value):
    return bool(value.strip(_SEARCH_TEXT_TRIM))
