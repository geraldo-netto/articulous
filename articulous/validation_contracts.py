"""Generated-publication expectations independent of parser and theme implementations."""
from dataclasses import dataclass
from typing import NamedTuple, Protocol, Iterable


class ReferenceSource(Protocol):
    """Synchronous borrowed XPath attribute results; no concrete DOM requirement."""

    def xpath(self, expression: str) -> Iterable[str]:
        ...


class PageReferences(NamedTuple):
    canonicals: tuple[str, ...]
    links: tuple[str, ...]
    anchors: frozenset[str]
    base_href: str | None = None


@dataclass(frozen=True)
class ValidationPlan:
    page_urls: dict[str, str]
    search_urls: frozenset[str]
    sitemap_urls: frozenset[str]
    search_path: str
    sitemap_path: str
    redirects: dict[str, str]
    require_canonicals: bool = True
    require_search_client_rows: bool = False

    def __post_init__(self):
        for name in ('require_canonicals', 'require_search_client_rows'):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f'{name} must be boolean')


@dataclass(frozen=True)
class ValidationResult:
    html_pages: int
    search_entries: int
    sitemap_urls: int
