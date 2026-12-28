"""Path syntax shared by configured routes and generated output."""


def validate_artifact_path(value, *, reserved):
    if not isinstance(value, str) or not value:
        raise ValueError('Invalid output path')
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts) or parts[0] in reserved:
        raise ValueError('Invalid output path: empty/dot segments or reserved assets')
    if '\\' in value or ':' in value:
        raise ValueError('Invalid output path')


def _invalid_output_character(char):
    code = ord(char)
    return code < 32 or code == 127 or 0xD800 <= code <= 0xDFFF


def validate_relative_output(value, *, reserved=('assets',)):
    validate_artifact_path(value, reserved=reserved)
    if any(_invalid_output_character(char) for char in value):
        raise ValueError('Invalid output path')
