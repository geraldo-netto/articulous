"""Source-independent schema and admission bounds for complexity evidence."""
from contextlib import contextmanager
from dataclasses import dataclass
import re
import stat

MAX_EVIDENCE_BYTES = 32 * 1024 * 1024
AGGREGATE_SCHEMA = 2


def valid_component_version(report):
    return isinstance(report, dict) and type(report.get("schema")) is int and report["schema"] == 1


def is_source_file(path, suffixes):
    if path.suffix not in suffixes:
        return False
    mode = path.lstat().st_mode
    if stat.S_ISDIR(mode):
        return False
    if not stat.S_ISREG(mode):
        raise ValueError(f'Unsupported complexity source type: {path}')
    return True


def integral_counts(values):
    return isinstance(values, list) and all(type(value) is int for value in values)


@contextmanager
def evidence_context(name):
    try:
        yield
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f'{name}: invalid complexity evidence ({error})') from error


def source_records(report):
    if not isinstance(report, dict) or not isinstance(report.get('files'), list):
        raise ValueError('Expected a report with a files array')
    for entry in report['files']:
        if not isinstance(entry, dict):
            raise ValueError('Expected a source object in files')
        require_relative(entry.get('path'))
    return report['files']


def require_aggregate(value):
    if not isinstance(value, dict) or set(value) != {'schema', 'python_javascript', 'xslt'}:
        raise ValueError('Missing or unknown aggregate complexity components')
    if type(value['schema']) is not int or value['schema'] != AGGREGATE_SCHEMA:
        raise ValueError('Invalid aggregate complexity evidence schema')
    if not all(isinstance(value[key], dict) for key in ('python_javascript', 'xslt')):
        raise ValueError('Invalid aggregate complexity component')


def require_digest(value):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise ValueError('Invalid complexity source digest')


def require_relative(value):
    if not isinstance(value, str) or not value:
        raise ValueError('Invalid complexity source path')
    if any(part in ('', '.', '..') for part in value.split('/')) or '\\' in value or ':' in value:
        raise ValueError('Invalid complexity source path')


def require_position(line, column):
    if type(line) is not int or type(column) is not int or line < 1 or column < 0:
        raise ValueError('Invalid complexity source position')


@dataclass(frozen=True)
class FunctionMeasurement:
    name: str
    line: int
    column: int
    end_line: int
    end_column: int
    body_sha256: str
    projection_sha256: str
    complexity: int

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name:
            raise ValueError('Invalid complexity function name')
        require_position(self.line, self.column)
        require_position(self.end_line, self.end_column)
        if (self.end_line, self.end_column) <= (self.line, self.column):
            raise ValueError('Invalid complexity function boundary')
        require_digest(self.body_sha256)
        require_digest(self.projection_sha256)
        if type(self.complexity) is not int or self.complexity < 1:
            raise ValueError('Invalid function complexity')


def decode_function(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid complexity function record')
    try:
        return FunctionMeasurement(**value)
    except TypeError as error:
        raise ValueError('Invalid complexity function fields') from error
