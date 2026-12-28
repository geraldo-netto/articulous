"""Shared filesystem admission for the reserved publication transaction tree."""
from pathlib import Path

from .filesystem import validate_path_length
from .ownership import ownership_path


_TRANSACTION = '.articulous-transaction'
_SHORT_RETIREMENT = '.articulous-retired'


def transaction_path(destination: Path) -> Path:
    return destination.parent / f'.{destination.name}{_TRANSACTION}'


def retirement_path(transaction: Path) -> Path:
    retired = transaction.with_name(transaction.name + '-retired')
    try:
        validate_path_length(retired / 'journal.json')
    except ValueError:
        return transaction.with_name(transaction.name.removesuffix(_TRANSACTION) + _SHORT_RETIREMENT)
    return retired


def is_journal_directory(path: Path) -> bool:
    if path.name.endswith(_SHORT_RETIREMENT):
        transaction = path.with_name(path.name.removesuffix(_SHORT_RETIREMENT) + _TRANSACTION)
        return retirement_path(transaction) == path
    return path.name.startswith('.') and path.name.endswith((_TRANSACTION, _TRANSACTION + '-retired'))


def _require_disjoint(left: Path, right: Path) -> None:
    if left.is_relative_to(right) or right.is_relative_to(left):
        raise ValueError(f'State/source path overlaps publication transaction: {left}')


def validate_publication_paths(destination: Path, paths) -> None:
    validate_path_length(ownership_path(destination))
    transaction = transaction_path(destination)
    retired = retirement_path(transaction)
    validate_path_length(transaction / 'ownership.before')
    validate_path_length(retired / 'journal.json')
    reserved = [(path.absolute(), path.resolve()) for path in (transaction, retired)]
    for path in paths:
        absolute, resolved = path.absolute(), path.resolve()
        for lexical, physical in reserved:
            _require_disjoint(absolute, lexical)
            _require_disjoint(resolved, physical)
