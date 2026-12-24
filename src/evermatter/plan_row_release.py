"""Which Planning rows of the collection store a caller may read, for recall's plan anchors.

A plan anchor of a store row files under the collection's manifest, which a reader may read while a rule
withholds the row itself. The anchor names the row's title, so it reaches a reader only where the store releases
the row to them. A page predicate that carries a `PlanRowRelease` as `plan_rows` makes `anchor_visible` ask it;
a predicate without one decides by path alone, as the owner's does.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import published_admission, structured_collections
from .collection_store import connection as store_connection
from .collection_store.preview import bound_writer
from .governance.principal import effective_principal


class PlanRowRelease:
    """Whether one caller may read a Planning row, decided for every anchored row of its collection at once.

    The first anchor asked of a collection decides all the collection's anchored rows in one store read
    (`CollectionWriter.released_item_keys`); the rest are answered from that decision. A request therefore
    pays one decision set per collection, not one store query per anchor, and shares it between every view
    that the request builds for the same caller.
    """

    __slots__ = ("_released", "_root", "_rows", "_who")

    def __init__(self, vault_root: Path, principal: Any = None) -> None:
        self._root = Path(vault_root)
        self._who = principal if principal is not None else effective_principal()
        self._rows: dict[str, tuple[str, str]] | None = None
        self._released: dict[str, frozenset[str]] = {}

    def released(self, anchor_id: str) -> bool | None:
        """Whether the caller may read the store row that anchor `anchor_id` names; `None` when it names none.

        `None` leaves the anchor to the page rule: it is not a row of the collection store.
        """
        if self._rows is None:
            self._rows = self._anchored_rows()
        row = self._rows.get(anchor_id)
        if row is None:
            return None
        collection_id, item_key = row
        if collection_id not in self._released:
            # Fail closed: an undecided row must not name its title to a restricted reader. The cost is that the
            # reader loses that anchor; `query_plan_items` still serves the rows they may read.
            self._released[collection_id] = self._decide(collection_id, self._anchored(collection_id)) or frozenset()
        return item_key in self._released[collection_id]

    def may_read_any(self, collection_id: str, keys: frozenset[str]) -> bool:
        """Whether the caller may read one of these rows of a collection, or the store fails to say so now.

        They are asked together with the collection's anchored rows. So a row that has an anchor costs no read beside
        the one that decides the anchors. In a request that no store is bound to, none may be read (`_read`).
        """
        if self._rows is None:
            self._rows = self._anchored_rows()
        released = self._decide(collection_id, keys | self._anchored(collection_id))
        return released is None or not released.isdisjoint(keys)

    def _anchored_rows(self) -> dict[str, tuple[str, str]]:
        """`anchor_id` -> (collection id, item key), from the activation index's cached rows."""
        from .working_set_index import WorkingSetIndex

        rows: dict[str, tuple[str, str]] = {}
        for anchor in WorkingSetIndex(self._root).anchors():
            parsed = structured_collections.parse_plan_ref(anchor.row_ref) if anchor.row_ref else None
            if parsed is not None:
                rows[anchor.anchor_id] = parsed
        return rows

    def _anchored(self, collection_id: str) -> frozenset[str]:
        return frozenset(key for cid, key in (self._rows or {}).values() if cid == collection_id)

    def _decide(self, collection_id: str, keys: frozenset[str]) -> frozenset[str] | None:
        decisions = published_admission.request_decisions()
        if decisions is None:
            return self._read(collection_id, keys)
        return cast(frozenset[str] | None, decisions.once(
            ("plan-row-release", self._root, self._who, collection_id, keys),
            lambda: self._read(collection_id, keys),
        ))

    def _read(self, collection_id: str, keys: frozenset[str]) -> frozenset[str] | None:
        """The keys of the rows that the store releases to the caller, or None when it failed to decide them."""
        writer = bound_writer(self._root)
        # The store decides for the request's own caller only; another principal's rows are not ours to decide. A
        # request that no store is bound to names no such row in any reply, before a build and after it.
        if writer is None or self._who != effective_principal():
            return frozenset()
        try:
            return writer.released_item_keys(collection_id, keys)
        except (structured_collections.CollectionError, store_connection.CollectionStoreError,
                store_connection.CollectionStoreUnavailable):
            return None


class PagesWithPlanRows:
    """A page predicate that also carries the caller's `PlanRowRelease`, and offers the predicate's `Admission`."""

    __slots__ = ("_pages", "plan_rows")

    def __init__(self, pages: Callable[[str], bool], plan_rows: PlanRowRelease) -> None:
        self._pages = pages
        self.plan_rows = plan_rows

    def __call__(self, path: str) -> bool:
        return bool(self._pages(path))

    @property
    def pages(self) -> Callable[[str], bool]:
        """The page predicate this one wraps, which a page cut may stand in for (`egress.request_caller_cut`)."""
        return self._pages

    @property
    def admission(self) -> published_admission.Admission | None:
        return published_admission.admission_of(self._pages)
