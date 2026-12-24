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

    __slots__ = ("_built", "_released", "_root", "_rows", "_who")

    def __init__(self, vault_root: Path, principal: Any = None) -> None:
        self._root = Path(vault_root)
        self._who = principal if principal is not None else effective_principal()
        #: Each plan anchor of the activation index, with the store row that it names or None, and the build it is from.
        self._rows: dict[str, tuple[str, str] | None] | None = None
        self._built: object = None
        self._released: dict[str, frozenset[str]] = {}

    def released(self, anchor_id: str, *, has_page: bool = False) -> bool | None:
        """Whether the caller may read the store row that anchor `anchor_id` names; `None` when it names none.

        `None` leaves the anchor to the page rule: it is not a row of the collection store. An anchor that the index
        does not hold either is left to that rule only when it `has_page` of its own. Any other can be a row that a
        rule withholds, and the page of its plan, which the reader may read, would admit it.
        """
        if self._rows is None or anchor_id not in self._rows and self._newer():
            self._read_anchors()
        rows = self._rows or {}
        if anchor_id not in rows:
            return None if has_page else False
        row = rows[anchor_id]
        if row is None:
            return None
        collection_id, item_key = row
        if collection_id not in self._released:
            self._released[collection_id] = self._decide(collection_id, self._anchored(collection_id))
        return item_key in self._released[collection_id]

    def readable(self, collection_id: str, keys: frozenset[str]) -> frozenset[str]:
        """Those of these rows of a collection that the caller may read. None of them when nothing decides it (`_read`).

        They are asked together with the collection's anchored rows. So a row that has an anchor costs no read beside
        the one that decides the anchors.
        """
        if self._rows is None:
            self._read_anchors()
        return self._decide(collection_id, keys | self._anchored(collection_id)) & keys

    def _newer(self) -> bool:
        """Whether the index was built again since its anchors were read."""
        from .working_set_index import WorkingSetIndex

        return WorkingSetIndex(self._root).token() != self._built

    def _read_anchors(self) -> None:
        """Take the plan anchors from the activation index's cached rows; what was decided for earlier ones goes."""
        from .working_set_index import PLAN_ANCHOR_KIND, WorkingSetIndex

        index = WorkingSetIndex(self._root)
        self._built = index.token()  # before the rows, so a build between the two is read again and never missed
        self._rows = {
            anchor.anchor_id: structured_collections.parse_plan_ref(anchor.row_ref) if anchor.row_ref else None
            for anchor in index.anchors() if anchor.kind == PLAN_ANCHOR_KIND}
        self._released.clear()

    def _anchored(self, collection_id: str) -> frozenset[str]:
        return frozenset(row[1] for row in (self._rows or {}).values() if row is not None and row[0] == collection_id)

    def _decide(self, collection_id: str, keys: frozenset[str]) -> frozenset[str]:
        decisions = published_admission.request_decisions()
        if decisions is None:
            return self._read(collection_id, keys)
        return cast(frozenset[str], decisions.once(
            ("plan-row-release", self._root, self._who, collection_id, keys),
            lambda: self._read(collection_id, keys),
        ))

    def _read(self, collection_id: str, keys: frozenset[str]) -> frozenset[str]:
        """The keys of the rows that the store releases to the caller: none when it cannot decide them now.

        Fail closed: an undecided row must neither name its title to a restricted reader nor tell them that it is there.
        The cost is that the reader loses that anchor; `query_plan_items` still serves the rows they may read.
        """
        writer = bound_writer(self._root)
        # The store decides for the request's own caller only; another principal's rows are not ours to decide. A
        # request that no store is bound to names no such row in any reply.
        if writer is None or self._who != effective_principal():
            return frozenset()
        try:
            return writer.released_item_keys(collection_id, keys)
        except (structured_collections.CollectionError, store_connection.CollectionStoreError,
                store_connection.CollectionStoreUnavailable):
            return frozenset()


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
