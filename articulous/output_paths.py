"""Path syntax shared by configured routes and generated output."""


def _invalid_output_character(char):
    code = ord(char)
    return char in '\\:' or code < 32 or code == 127 or 0xD800 <= code <= 0xDFFF


def validate_relative_output(value, *, reserved=('assets',)):
    if not isinstance(value, str) or not value:
        raise ValueError('Invalid output path')
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts) or parts[0] in reserved:
        raise ValueError('Invalid output path: empty/dot segments or reserved assets')
    if any(_invalid_output_character(char) for char in value):
        raise ValueError('Invalid output path')
