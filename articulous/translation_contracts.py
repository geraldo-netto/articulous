"""Authoring contracts independent of HTTP, cache storage and document schemas."""
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lxml.etree import QName


class TranslationProvider(Protocol):
    @property
    def model(self) -> str:
        ...

    @property
    def identity(self) -> tuple:
        ...

    def post(self, system: str, user: str) -> str:
        ...


class TranslationCache(Protocol):
    def get(self, key: str) -> object:
        ...
    def put(self, key: str, value: str) -> None:
        ...
    def delete(self, key: str) -> None:
        ...


@dataclass(frozen=True)
class TranslationJob:
    source: Path
    target: Path
    source_language: str
    target_language: str
    label: str
    kind: str = 'document'


@dataclass(frozen=True)
class XmlTranslationLayout:
    prose_fields: tuple[str, ...]
    metadata_attributes: bool
    provenance_attributes: bool
    language_element: str | None
    digest: Callable[[bytes], str]
    source_element: str = 'translated-from'
    generator_element: str = 'translated-by'
    hash_element: str = 'source-hash'
    body_element: str = 'body'

    def __post_init__(self):
        if type(self.metadata_attributes) is not bool or type(self.provenance_attributes) is not bool:
            raise ValueError('Translation storage switches must be boolean')
        if not isinstance(self.prose_fields, tuple):
            raise ValueError('Expected a tuple of XML prose fields')
        for attributes in (False, True):
            names = self.fields(attributes)
            if any(not isinstance(name, str) or QName(name).text != name for name in names):
                raise ValueError('Expected XML field names')
            if len(names) != len(set(names)):
                raise ValueError('Overlapping XML translation fields')

    def fields(self, attributes):
        names = [self.hash_element]
        if not attributes:
            names.append(self.body_element)
            if self.language_element is not None:
                names.append(self.language_element)
        if self.metadata_attributes == attributes:
            names.extend(self.prose_fields)
        if self.provenance_attributes == attributes:
            names.extend((self.source_element, self.generator_element))
        return names
