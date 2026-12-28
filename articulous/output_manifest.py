"""Register generated paths and cross-section routes in planning order."""
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from .composition import route_from_output
from .composition_contracts import Route, RouteWriter


class OutputRecorder(Protocol):
    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        ...


def _record_output_path(owners: dict, relpath: str) -> None:
    *parents, leaf = Path(relpath).parts
    for part in parents:
        child = owners.setdefault(part, {})
        if child is None:
            raise ValueError(f"Duplicate generated output path: {relpath}")
        owners = child
    if leaf in owners:
        raise ValueError(f"Duplicate generated output path: {relpath}")
    owners[leaf] = None


class OutputManifest(dict):
    def __init__(self, ctx=None, catalog: RouteWriter | None = None, *, route_store: RouteWriter | None = None):
        super().__init__()
        self._owners: dict = {}
        self.ctx = ctx
        self.catalog = catalog
        self._route_store = route_store
        self._routes: dict[str, Route] = {}

    def overlaps_path(self, relpath: str) -> bool:
        node = self._owners
        for part in Path(relpath).parts:
            if node is None:
                return True
            if part not in node:
                return False
            node = node[part]
        return True

    def release_path_index(self) -> None:
        self._owners.clear()

    def reserve_path(self, relpath: str) -> None:
        _record_output_path(self._owners, relpath)

    def record(self, cache_key: str, relpath: str, route: Route | None = None) -> None:
        if cache_key in self:
            raise ValueError(f"Duplicate generated cache key: {cache_key}")
        self.reserve_path(relpath)
        super().__setitem__(cache_key, relpath)
        if self.ctx is not None:
            self.record_route(route or route_from_output(self.ctx.base_url, cache_key, relpath))

    def record_route(self, route: Route) -> None:
        if self._route_store is None:
            self._routes[route.key] = route
        else:
            self._route_store.record(route)
        if self.catalog is not None:
            self.catalog.record(route)

    def retains_route_order(self):
        return self.catalog is not None or self._route_store is not None

    def route_values(self):
        if self._route_store is None:
            return MappingProxyType(self._routes)
        return MappingProxyType({route.key: route for route in self._route_store})
