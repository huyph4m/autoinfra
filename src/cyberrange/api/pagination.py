"""The one list convention every list route follows (task T45).

Query parameters
    ``limit`` (1..``MAX_LIMIT``, default ``DEFAULT_LIMIT``), ``offset`` (>= 0), ``sort``
    (comma-separated fields, ``-field`` descending, at most three, only the route's declared
    fields), ``q`` (case-insensitive substring search over the route's declared text) and the
    route's own exact-match filters (named after the field they filter). **Any other query
    parameter is a 422** ``unknown_parameter`` (a typo never silently returns everything).

Response (:class:`~cyberrange.api.schemas.ListView`)
    ``items``, ``count`` (items on this page), ``total`` (matching items, tenant-scoped and
    filtered to what the caller may see), ``limit``, ``offset`` and ``next_offset`` (``null``
    on the last page).

Order is deterministic: the route's default sort, ties broken by the order the service
returned (which is itself sorted); ``null`` values always sort last.

A route builds its candidate records (tenant-scoped, authorised), then calls :func:`paginate`
and renders only the page.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Query, Request
from fastapi.routing import APIRoute

from cyberrange.domain import DomainValidationError

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
MAX_SORT_FIELDS = 3
MAX_QUERY_LENGTH = 100
STANDARD_PARAMETERS = ("limit", "offset", "sort", "q")


@dataclass(frozen=True)
class ListQuery:
    limit: int
    offset: int
    sort: tuple[tuple[str, bool], ...]
    """``(field, descending)`` pairs as requested; empty means the route's default."""
    q: str | None
    raw_sort: str | None = None


def _declared_query_names(request: Request) -> set[str]:
    route = request.scope.get("route")
    names: set[str] = set()
    if not isinstance(route, APIRoute):
        return names

    def walk(dependant: Any) -> None:
        names.update(p.alias or p.name for p in dependant.query_params)
        for sub in dependant.dependencies:
            walk(sub)

    walk(route.dependant)
    return names


def list_query(
    request: Request,
    limit: Annotated[
        int,
        Query(ge=1, description=f"Page size, at most {MAX_LIMIT} (422 limit_too_large above)."),
    ] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Items to skip.")] = 0,
    sort: Annotated[
        str | None,
        Query(
            max_length=200,
            description="Comma-separated fields; prefix a field with '-' for descending.",
        ),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=MAX_QUERY_LENGTH, description="Case-insensitive substring search."),
    ] = None,
) -> ListQuery:
    declared = _declared_query_names(request)
    unknown = sorted(set(request.query_params) - declared)
    if unknown:
        raise DomainValidationError(
            "unknown query parameter",
            code="unknown_parameter",
            details={"parameters": unknown[:10], "allowed": sorted(declared)},
        )
    fields: list[tuple[str, bool]] = []
    if sort:
        for part in sort.split(","):
            part = part.strip()
            desc = part.startswith("-")
            name = part[1:] if desc else part
            if not name:
                raise DomainValidationError("empty sort field", code="invalid_sort")
            fields.append((name, desc))
        if len(fields) > MAX_SORT_FIELDS:
            raise DomainValidationError(
                f"at most {MAX_SORT_FIELDS} sort fields", code="invalid_sort"
            )
    return ListQuery(
        limit=limit,
        offset=offset,
        sort=tuple(fields),
        q=q.strip() if q and q.strip() else None,
        raw_sort=sort,
    )


ListQueryDep = Annotated[ListQuery, Depends(list_query)]


@dataclass(frozen=True)
class ListSpec[T]:
    """What one list route allows."""

    sorts: Mapping[str, Callable[[T], Any]]
    """Sortable field name to key function (values of one field must be comparable)."""
    default_sort: str | None
    """Sort applied when the request names none (``-field`` allowed); ``None`` keeps the
    order the service returned (used where that order is itself meaningful)."""
    search: Callable[[T], Iterable[str | None]] | None = None


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int

    @property
    def next_offset(self) -> int | None:
        end = self.offset + len(self.items)
        return end if end < self.total else None

    def meta(self) -> dict[str, Any]:
        """The envelope fields besides ``items``."""
        return {
            "count": len(self.items),
            "total": self.total,
            "limit": self.limit,
            "offset": self.offset,
            "next_offset": self.next_offset,
        }


def dict_sorts(*fields: str) -> dict[str, Callable[[Any], Any]]:
    """Sort keys for list items that are plain dicts."""
    return {f: (lambda item, _f=f: item.get(_f)) for f in fields}


def attr_sorts(*fields: str) -> dict[str, Callable[[Any], Any]]:
    """Sort keys for list items that are view models."""
    return {f: (lambda item, _f=f: getattr(item, _f)) for f in fields}


def _sorted[T](items: Sequence[T], key: Callable[[T], Any], desc: bool) -> list[T]:
    present = [i for i in items if key(i) is not None]
    missing = [i for i in items if key(i) is None]
    return sorted(present, key=key, reverse=desc) + missing  # nulls last either way


def paginate[T](
    items: Sequence[T], query: ListQuery, spec: ListSpec[T], *, max_limit: int = MAX_LIMIT
) -> Page[T]:
    """Search, sort and slice ``items`` (already tenant-scoped, authorised and filtered)."""
    if query.limit > max_limit:
        raise DomainValidationError(
            f"limit may be at most {max_limit}",
            code="limit_too_large",
            details={"max": max_limit},
        )
    found: Sequence[T] = items
    if query.q is not None:
        if spec.search is None:
            raise DomainValidationError(
                "this list does not support search", code="search_unsupported"
            )
        needle = query.q.lower()
        search = spec.search
        found = [i for i in found if any(needle in (t or "").lower() for t in search(i))]
    order = list(query.sort)
    if not order and spec.default_sort is not None:
        default = spec.default_sort
        order = [(default.lstrip("-"), default.startswith("-"))]
    for name, _desc in order:
        if name not in spec.sorts:
            raise DomainValidationError(
                "cannot sort by that field",
                code="invalid_sort",
                details={"field": name[:60], "allowed": sorted(spec.sorts)},
            )
    ordered = list(found)
    for name, desc in reversed(order):  # stable sorts: least significant key first
        ordered = _sorted(ordered, spec.sorts[name], desc)
    window = tuple(ordered[query.offset : query.offset + query.limit])
    return Page(window, len(ordered), query.limit, query.offset)
