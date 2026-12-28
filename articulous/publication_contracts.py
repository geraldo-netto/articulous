"""Native publication capability data, independent of lifecycle implementations."""
from dataclasses import dataclass, field
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol, TypeGuard, TypeVar
from weakref import ReferenceType, ref

from .composition_contracts import Route


@dataclass(frozen=True)
class PublicationCapabilities:
    platform: str
    available: bool
    staging: bool
    rollback: bool
    journal_recovery: bool
    atomic_visibility: bool = False
    power_loss_durability: bool = False


def require_core_capabilities(capabilities):
    names = ('available', 'staging', 'rollback', 'journal_recovery',
             'atomic_visibility', 'power_loss_durability')
    flags = tuple(getattr(capabilities, name, None) for name in names)
    if any(type(flag) is not bool for flag in flags):
        raise ValueError('Publication capability flags must be booleans')
    if not all((capabilities.available, capabilities.staging, capabilities.rollback, capabilities.journal_recovery)):
        raise ValueError('Required publication capabilities are unsupported')


@dataclass(frozen=True)
class PublicationInput:
    root: Path
    destination: Path
    cache_path: Path
    cache_text: str
    output_owners: Mapping[str, str]
    output_routes: Mapping[str, Route]
    verify: Callable[[], None]
    generation: str | None = None
    translations: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class StagedStateFile:
    path: Path
    digest: str


@dataclass(frozen=True)
class StagedPublicationInput:
    root: Path
    destination: Path
    cache_path: Path
    cache: StagedStateFile
    ownership: StagedStateFile
    verify: Callable[[], None]


StagedPublisher = Callable[[StagedPublicationInput], None]
_Operation = TypeVar('_Operation', bound=Callable[..., None])


def accepts_staged_publication(operation: _Operation) -> _Operation:
    """Opt this publish operation into borrowed, pre-serialized state files."""
    setattr(operation, 'staged_publication_owner', ref(operation))
    return operation


def uses_staged_publication(operation: Callable[[PublicationInput], None]) -> TypeGuard[StagedPublisher]:
    owner = getattr(operation, 'staged_publication_owner', None)
    return isinstance(owner, ReferenceType) and owner() is getattr(operation, '__func__', operation)


class PublicationBackend(Protocol):
    @property
    def capabilities(self) -> PublicationCapabilities:
        ...

    def locked(self, destination: Path, cache_path: Path) -> AbstractContextManager:
        ...

    def recover(self, destination: Path, cache_path: Path) -> None:
        ...

    def publish(self, publication: PublicationInput) -> None:
        ...

