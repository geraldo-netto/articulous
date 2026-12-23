"""Incrementally decode a UTF-8 JSON array without retaining earlier values."""
import json
import re


_CHUNK_SIZE = 64 * 1024
# Longest distance from a buffer's end at which a cut-off token can be reported.
_TOKEN_TAIL = 16
_WHITESPACE = re.compile(r'[ \t\r\n]*')


def _reject_constant(token):
    raise ValueError(f'Invalid JSON number: {token}')


def _definitive(error):
    return (not error.msg.startswith('Unterminated string')
            and len(error.doc) - error.pos > _TOKEN_TAIL)


class _ArrayReader:
    def __init__(self, source):
        self.source = source
        self.decoder = json.JSONDecoder(parse_constant=_reject_constant)
        self.buffer = ''
        self.position = 0

    def _refill(self, size):
        chunk = self.source.read(size)
        if not chunk:
            return False
        self.buffer = self.buffer[self.position:] + chunk
        self.position = 0
        return True

    def character(self):
        while True:
            match = _WHITESPACE.match(self.buffer, self.position)
            assert match is not None
            self.position = match.end()
            if self.position < len(self.buffer):
                return self.buffer[self.position]
            if not self._refill(_CHUNK_SIZE):
                return ''

    def consume(self):
        self.position += 1

    def object_value(self):
        if self.character() != '{':
            raise ValueError('Search entry must have a string URL')
        read_size = _CHUNK_SIZE
        while True:
            try:
                value, self.position = self.decoder.raw_decode(self.buffer, self.position)
                return value
            except json.JSONDecodeError as error:
                if _definitive(error) or not self._refill(read_size):
                    raise
                read_size *= 2


def search_rows(source):
    reader = _ArrayReader(source)
    if reader.character() != '[':
        raise ValueError('Search index must be an array')
    reader.consume()
    if reader.character() != ']':
        yield from _search_values(reader)
    reader.consume()
    if reader.character():
        raise ValueError('Unexpected data after search index')


def _search_values(reader):
    while True:
        yield reader.object_value()
        separator = reader.character()
        if separator == ']':
            return
        if separator != ',':
            raise ValueError('Search entries must be comma separated')
        reader.consume()
