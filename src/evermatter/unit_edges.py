"""Typed edges from governed unit operations and their semantic write view."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from bisect import bisect_right, insort
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache
from itertools import islice
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from . import context_refs, date_precision, relation_registry
from .vault_store import relationships

if TYPE_CHECKING:
    from . import epistemic_graph, semantic_contract, semantic_index, semantic_units, vault
    from .vault_store import read
    from .vault_store.unit_anchors import AnchorLanding

Edge = tuple[str, str]

#: The most stored links that one call returns.
RELATIONSHIP_PAGE_LIMIT = 50


@dataclass(frozen=True, slots=True)
class StoredPlan:
    """One governed unit's relationship intent and any anchors needed by its ends."""

    digest: str | None
    change: relationships.Change | None = None
    writes: tuple[vault.PlannedWrite, ...] = ()
    guards: tuple[vault.PathGuard, ...] = ()
    target_paths: tuple[str, ...] = ()
    anchor_landings: tuple[AnchorLanding, ...] = ()
    moved_unit_refs: tuple[str, ...] = ()
    #: Links that the call left out of its full list and that stay, each as its type and target.
    kept: tuple[tuple[str, str], ...] = ()

    @property
    def relocated_units(self) -> dict[str, relationships.UnitIdentity]:
        return {
            landing.previous.id: landing.identity for landing in self.anchor_landings if landing.previous is not None
        }


@dataclass(frozen=True, slots=True)
class End:
    path: str
    anchor: str | None
    parent_ref: str | None

    def __post_init__(self) -> None:
        # An end locates a stored unit or page target, so it carries the stored reference.
        object.__setattr__(self, "parent_ref", context_refs.stored(self.parent_ref))


@dataclass(frozen=True, slots=True)
class RelationshipPage:
    edges: tuple[relationships.BoundRelationship, ...] = ()
    total: int | None = None
    next_after: tuple[str, str] | None = None
    #: The dates the source unit states, and `history` once its end has passed: each listed edge takes them.
    dates: Mapping[str, object] = field(default_factory=dict)
    targets: Mapping[str, _ReadTarget] = field(default_factory=dict)

    #: The words that name the call for the links that a ranked page does not show.
    rest: str | None = None

    def as_dict(self) -> dict:
        if self.total is None:
            return {"status": "unavailable"}
        # A ranked page has a cursor only where it holds the first links of the store's order: any other would skip some.
        cursor = {} if self.rest is not None and self.next_after is None else {
            "next_after": list(self.next_after) if self.next_after is not None else None,
        }
        return {
            "status": "available",
            "total": self.total,
            **cursor,
            **({"rest": self.rest} if self.rest is not None else {}),
            "items": [
                {
                    "id": edge.relationship.id,
                    "kind": edge.relationship.relation_type,
                    **self.targets.get(edge.relationship.id, _ReadTarget.exact(edge)).as_dict(),
                    **self.dates,
                }
                for edge in self.edges
            ],
        }


def check_relationship_limit(limit: object) -> None:
    if type(limit) is not int or not 1 <= limit <= RELATIONSHIP_PAGE_LIMIT:
        raise ValueError(f"relationship page limit must be between 1 and {RELATIONSHIP_PAGE_LIMIT}")


def relationship_page(
    root: Path, path: str, anchor: str | None, *,
    limit: int = RELATIONSHIP_PAGE_LIMIT, after: tuple[str, str] | None = None, ranked_for: str | None = None,
) -> RelationshipPage:
    """Read an exact visible page and count in one canonical snapshot.

    With `ranked_for`, the unit's reference as the caller gave it, the links that matter most come first, and the page
    names the call for the rest.
    """
    from . import epistemic_graph, request_budget, source_corrections
    from .cli_ops import OpError
    from .governance import egress
    from .vault_store import derivation, mode, read

    check_relationship_limit(limit)
    if not mode.store_mode_for_reads(root):
        return RelationshipPage()
    # As in `page_links`: deciding what a restricted caller may see does not count against the limit.
    restricted = egress.caller_restricted(root)
    with (
        (request_budget.window if restricted else request_budget.bound_to)(derivation.READ_WAIT_SECONDS) as budget,
        egress.release_decision_context(root),
        read.request_snapshot(root),
    ):
        conn = read.lend(root)
        if conn is None:
            return RelationshipPage()

        def expired() -> bool:
            return time.monotonic() >= budget.deadline

        outer_check = request_budget.current_checkpoint()
        check = request_budget.ReadCheckpoint(
            budget, bound_disclosure=outer_check is not None and outer_check.bound_disclosure,
        )
        deciding = budget.paused if restricted else nullcontext
        with closing(conn), read.snapshot(root) as snapshot, request_budget.checking(check):
            conn.set_progress_handler(lambda: int(expired()), 1000)
            try:
                if not conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='store_relationships'",
                ).fetchone():
                    return RelationshipPage()
                # A missing anchor or identity cannot prove a zero total until the pass has covered every page.
                read.require_current_parser(conn, exact=True)
                if anchor is None:
                    return RelationshipPage(total=0)
                meta = snapshot.page_meta(path)
                reference = relationships.page_reference(meta.frontmatter_json) if meta else None
                locator = (path, anchor, reference)
                identity = relationships.identities_at(conn, {locator}).get(locator)
                if identity is None:
                    return RelationshipPage(total=0)
                keep = egress.reader_view(root)
                replaced = source_corrections.silence(root)

                def view() -> epistemic_graph.GraphView:
                    return epistemic_graph.GraphView(
                        root, conn, keep=keep, check=check, replaced=source_corrections.READS_REPLACED_PAGES,
                    )

                with snapshot.prefetch([path]):
                    source_view = view()
                    source_view.admit([path])
                    if replaced.covers(path) or (restricted and path not in egress.full_release_among(root, [path])):
                        return RelationshipPage(total=0)
                    source = _current_parent(snapshot, source_view, path)
                    unit_at = None if source is None else source.structure.resolve_fragment(anchor).index
                    if (source is None
                            or context_refs.stored(source.metadata.get("parent_ref")) != identity.parent_ref
                            or unit_at is None):
                        return RelationshipPage(total=0)
                    registry = source.relations
                    # The relationships hang on this one unit, so its dates are theirs, by the shared rule.
                    dates = date_precision.record(source.structure.units[unit_at], date.today())

                found: list[relationships.BoundRelationship] = []
                ranks: list[int] = []
                targets: dict[str, _ReadTarget] = {}
                endpoints: OrderedDict[str, _RelationshipEndpoint | None] = OrderedDict()
                total = 0
                more = False
                in_store_order = True
                # Seek the next page first. Count the prefix separately so the visible total
                # still includes rows before the cursor, even if policy changed since page one.
                ranges = ((after, None), (None, after)) if after else ((None, None),)

                def released():
                    for lower, upper in ranges:
                        cursor = lower
                        while rows := tuple(relationships.outgoing_unit(
                            conn, identity, after=cursor, through=upper, limit=read.KEYS_PER_QUERY,
                        )):
                            check()
                            cursor = _relationship_key(rows[-1])
                            batch, current_targets = _released_batch(
                                root, view(), rows, replaced, restricted=restricted, follow_corrections=True,
                            )
                            for edge in batch:
                                target = current_targets.get(edge.target_path) or _ReadTarget.exact(edge)
                                yield edge, target, upper is None

                with closing(released()) as links:
                    while True:
                        check()
                        with deciding():
                            batch = tuple(islice(links, read.KEYS_PER_QUERY))
                        if not batch:
                            break
                        judged = {edge.relationship.id: (target, listed) for edge, target, listed in batch}
                        for edge in _visible_relationships(root, snapshot, view, tuple(
                            edge for edge, _, _ in batch
                            if registry.definition(edge.relationship.relation_type) is not None
                        ), restricted, endpoints):
                            target, listed = judged[edge.relationship.id]
                            total += 1
                            if ranked_for is not None:
                                # Every link is ranked. Those of one rank stay in the order in which they come.
                                rank = stored_link_tier(
                                    registry, edge.relationship.relation_type, outgoing=True, dates=dates,
                                )
                                at = bisect_right(ranks, rank)
                                if at < limit:
                                    # One of the first links that stands behind a later one, or out, ends the cursor.
                                    in_store_order = in_store_order and at == total - 1
                                    ranks.insert(at, rank)
                                    found.insert(at, edge)
                                    targets[edge.relationship.id] = target
                                    del ranks[limit:], found[limit:]
                                more = total > limit
                            elif listed:
                                if len(found) < limit:
                                    found.append(edge)
                                    targets[edge.relationship.id] = target
                                else:
                                    more = True
                check()
                next_after = _relationship_key(found[-1]) if more and in_store_order else None
                rest = rest_text("unit", page=path, shown=len(found), total=total, unit=ranked_for) if (
                    more and ranked_for is not None) else None
                return RelationshipPage(tuple(found), total, next_after, dates, targets, rest)
            except (TimeoutError, request_budget.ReadBudgetExhausted, _RelationshipReadUnavailable):
                return RelationshipPage()
            except OpError as error:
                if error.code == read.DERIVED_BEHIND:
                    return RelationshipPage()
                raise
            except sqlite3.OperationalError as error:
                error_code = getattr(error, "sqlite_errorcode", None)
                if error_code == sqlite3.SQLITE_INTERRUPT and expired():
                    return RelationshipPage()
                raise


class _RelationshipReadUnavailable(Exception):
    """An admitted relationship endpoint has no current interpretation."""


def _current_parent(
    snapshot: read.StoreSnapshot, view: epistemic_graph.GraphView, path: str,
) -> semantic_index.SelectedParent | None:
    from .vault_store import read

    # The store holds pages in Trash, where recall does not derive a parent row.
    if not read.walk_member(path):
        return None
    meta = snapshot.page_meta(path)
    if meta is None or not view.allowed(path):
        return None
    parent = view.parent(path)
    if (parent is None or path in view.unavailable
            or parent.metadata.get("parent_source_hash") != meta.sha256):
        raise _RelationshipReadUnavailable()
    return parent


@dataclass(slots=True)
class _RelationshipEndpoint:
    parent_ref: str | None
    anchors: frozenset[str]
    parent: semantic_index.SelectedParent | None = None

    @classmethod
    def from_units(
        cls, reference: str | None,
        units: Iterable[semantic_units.UnitStructure | semantic_units.SemanticUnit],
    ) -> _RelationshipEndpoint:
        from . import semantic_units

        described = tuple(units)
        names = Counter(unit.anchor for unit in described if unit.anchor is not None)
        if reference is None:
            return cls(reference, frozenset(name for name, count in names.items() if count == 1))
        refs = Counter(unit.unit_ref for unit in described)
        # The endpoint is compared with stored edges; its units are bound with the page's own reference.
        return cls(context_refs.stored(reference), frozenset(
            name for name, count in names.items()
            if count == 1 and refs[semantic_units._anchored_unit_ref(reference, name)] == 1
        ))


def _external_endpoint(root: Path, path: str) -> _RelationshipEndpoint | None:
    """Read an admitted read-only reference through the same guarded parser as a write."""
    from . import semantic_index, vault

    try:
        source, _guard = vault.read_guarded_text(root, root / path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise _RelationshipReadUnavailable() from None
    try:
        state = semantic_index.selected_parent_index_state(root, path, source=source)
    except (OSError, ValueError):
        raise _RelationshipReadUnavailable() from None
    if state.definitions_unavailable:
        raise _RelationshipReadUnavailable()
    return _RelationshipEndpoint.from_units(
        state.parent_ref, state.document.units,
    )


def _visible_relationships(
    root: Path, snapshot: read.StoreSnapshot, new_view: Callable[[], epistemic_graph.GraphView],
    batch: tuple[relationships.BoundRelationship, ...], restricted: bool,
    endpoints: OrderedDict[str, _RelationshipEndpoint | None],
    *, end: Literal["source", "target"] = "target",
) -> Iterator[relationships.BoundRelationship]:
    from . import request_budget
    from .governance import egress
    from .vault_store import read

    if not batch:
        return
    locators = [
        (edge.source.parent_path, edge.source, edge.source.parent_ref)
        if end == "source" else (
            edge.target_path, edge.target,
            edge.target.parent_ref if edge.target is not None else edge.relationship.target_page_ref,
        )
        for edge in batch
    ]
    paths = {path for path, _, _ in locators}
    unit_paths = {path for path, unit, _ in locators if unit is not None}
    with snapshot.prefetch(paths):
        full = egress.full_release_among(root, unit_paths) if restricted else unit_paths
        paths = full | {path for path, unit, _ in locators if unit is None}
        missing = paths.difference(endpoints)
        if missing:
            view = new_view()
            owned = read.owned_as_pages(root, missing)
            present = [
                path for path in sorted(missing) if not owned[path] or snapshot.page_meta(path) is not None
            ]
            view.admit(present)
            view.prefetch(path for path in present if owned[path])
            endpoints.update(dict.fromkeys(missing))
            for path in present:
                if owned[path]:
                    parent = _current_parent(snapshot, view, path)
                    if parent is not None:
                        endpoint = _RelationshipEndpoint.from_units(
                            parent.metadata.get("parent_ref"), parent.structure.units,
                        )
                        endpoint.parent = parent
                        endpoints[path] = endpoint
                elif view.allowed(path):
                    endpoints[path] = _external_endpoint(root, path)
        for edge, (path, unit, reference) in zip(batch, locators, strict=True):
            request_budget.checkpoint()
            endpoint = endpoints.get(path) if path in paths else None
            if endpoint is None or (reference is not None and endpoint.parent_ref != reference):
                continue
            if unit is not None and (path not in full or unit.anchor not in endpoint.anchors):
                continue
            yield edge
        # Keep one batch of adjacent endpoint identities under the same pinned caller view.
        for path in sorted(paths):
            endpoints.move_to_end(path)
        while len(endpoints) > read.KEYS_PER_QUERY:
            endpoints.popitem(last=False)

def _relationship_key(edge: relationships.BoundRelationship) -> tuple[str, str]:
    return edge.relationship.relation_type, edge.relationship.id


@dataclass(frozen=True, slots=True)
class _ReadTarget:
    path: str
    anchor: str | None
    linked_version: str | None = None

    @classmethod
    def exact(cls, edge: relationships.BoundRelationship) -> _ReadTarget:
        return cls(edge.target_path, edge.target.anchor if edge.target is not None else None)

    def as_dict(self) -> dict:
        return {
            "target_path": self.path,
            "target_anchor": self.anchor,
            **({"linked_version": self.linked_version} if self.linked_version is not None else {}),
        }


def _admit_corrections(
    root: Path, batch: tuple[relationships.BoundRelationship, ...], replaced, *, restricted: bool,
) -> tuple[tuple[relationships.BoundRelationship, ...], dict[str, _ReadTarget]]:
    from . import recall_policy, record_governance, request_budget, source_corrections

    historical = {edge.target_path for edge in batch if replaced.covers(edge.target_path)} if replaced else set()
    if not historical:
        return batch, {}
    release = record_governance.full_release_filter(root)

    def authorize(candidate: str) -> bool:
        return release(candidate) and candidate in recall_policy.admitted_among(root, (candidate,))

    current_targets = {}
    for path in sorted(historical):
        request_budget.checkpoint()
        try:
            current = source_corrections.resolve_current(root, path, authorize_path=authorize)
        except source_corrections.SourceCorrectionUnchecked:
            # To a restricted caller the notice would tell of a link whose successor may be withheld.
            if not restricted:
                raise _RelationshipReadUnavailable() from None
            continue
        except source_corrections.SourceCorrectionUnavailable:
            continue
        if current.selected_path != path and current.requested_ref is not None:
            current_targets[path] = _ReadTarget(
                current.selected_path, None, context_refs.emitted(current.requested_ref),
            )
    hidden = historical - current_targets.keys()
    return tuple(edge for edge in batch if edge.target_path not in hidden), current_targets


def _released_batch(
    root: Path, view: epistemic_graph.GraphView, batch: tuple[relationships.BoundRelationship, ...], replaced, *,
    restricted: bool, follow_corrections: bool,
) -> tuple[tuple[relationships.BoundRelationship, ...], dict[str, _ReadTarget]]:
    """The edges of `batch` that this caller may see at both ends, and the current page of each replaced target.

    It asks nothing about the parser rows of either page: a page that is visible but stale at one end must not
    make a link that is withheld at the other end report an unavailable total.
    """
    from .governance import egress

    view.admit({path for edge in batch for path in (edge.source.parent_path, edge.target_path)})
    if restricted:
        full = egress.full_release_among(root, {edge.source.parent_path for edge in batch} | {
            edge.target_path for edge in batch if edge.target is not None
        })
        batch = tuple(
            edge for edge in batch
            if edge.source.parent_path in full and (edge.target is None or edge.target_path in full)
        )
    batch = tuple(
        edge for edge in batch if view.allowed(edge.source.parent_path) and view.allowed(edge.target_path)
    )
    return _admit_corrections(root, batch, replaced, restricted=restricted) if follow_corrections else (batch, {})


def stored_link_tier(
    registry: relation_registry.RelationRegistry, kind: str, *, outgoing: bool, dates: Mapping[str, object],
) -> int:
    """How much a stored link says about relying on the page, by the one ranking that recall uses too."""
    return relation_registry.connection_tier(
        registry, kind, generic=registry.is_generic(kind), typed=not registry.has(kind, "plain_link"),
        direction="outbound" if outgoing else "inbound", history=bool(dates.get("history")),
    )


#: The values that a reader writes into the words of `rest_rules`. A name in quotes is written as Python's `repr` of it.
_REST_VALUES = re.compile(r"(\{shown\}|\{hidden\}|\{total\}|'\{page\}'|'\{unit\}')")


def rest_rules() -> dict[str, dict[str, object]]:
    """The words that name the call for the links that a read does not show, by what it read.

    The read engine writes the same sentence from the same words. The call is spelled for the tools that the caller has.
    """
    from . import capabilities

    return _rest_rules(capabilities.current_tool_shape(), capabilities.current_tool_list())


@lru_cache(maxsize=8)
def _rest_rules(shape: str, _tool_list: str) -> dict[str, dict[str, object]]:
    from . import operation_entries
    from .relation_vocabulary import RELATION_CANDIDATE_LIMIT_MAX

    def rule(command: str, arguments: dict[str, object], limit: str, most: int, cursor: str) -> dict[str, object]:
        arguments = {**arguments, limit: most}
        words = (
            "These {shown} links matter most. Not shown here: {hidden} of {total}. This call lists all {total} from the first "
            "on, in the order of relation and id: " + operation_entries.call_text(command, arguments, shape) + "."
        )
        try:
            field = _wire_name(operation_entries.spell_call(command, {**arguments, cursor: "{cursor}"}, shape)[1])
        except operation_entries.LeftOutOperation:
            field = None
        return {
            "words": [word for word in _REST_VALUES.split(words) if word],
            "most": most,
            "further": f" To go on, repeat it with `next_after` of its reply as `{field or cursor}`.",
        }

    read = {"path": "{page}"}
    return {
        "incoming": rule("connect_memory", {"operation": "inbound-links", "path": "{page}"}, "limit",
                         RELATION_CANDIDATE_LIMIT_MAX, "continuation"),
        "outgoing": rule("read_memory", read, "relationship_limit", RELATIONSHIP_PAGE_LIMIT, "relationship_after"),
        "unit": rule("read_memory", {**read, "unit_ref": "{unit}"}, "relationship_limit", RELATIONSHIP_PAGE_LIMIT,
                     "relationship_after"),
    }


def _wire_name(spelled: Mapping[str, object]) -> str | None:
    """The name under which a spelled call carries the cursor, at whatever depth."""
    for name, value in spelled.items():
        if value == "{cursor}":
            return name
        if isinstance(value, Mapping) and (found := _wire_name(value)) is not None:
            return found
    return None


def rest_text(read: str, *, page: str, shown: int, total: int, unit: str | None = None) -> str:
    rule = rest_rules()[read]
    values = {
        "{shown}": str(shown), "{hidden}": str(total - shown), "{total}": str(total),
        "'{page}'": repr(page), "'{unit}'": repr(unit),
    }
    return "".join(values.get(word, word) for word in rule["words"]) + (rule["further"] if total > rule["most"] else "")


PAGE_LINK_LIMIT = 10
PAGE_LINKS_UNCHECKED = "This page may have stored links that could not be checked."
STORED_CURSOR_PREFIX = "stored:"


def stored_cursor(continuation: str | None) -> tuple[str, str] | None:
    if continuation is None or not continuation.startswith(STORED_CURSOR_PREFIX):
        return None
    from .context_views import invalid_continuation

    try:
        key = json.loads(continuation[len(STORED_CURSOR_PREFIX):])
        if not isinstance(key, list) or len(key) != 2 or not all(
            isinstance(value, str) and value and not any(0xD800 <= ord(char) <= 0xDFFF for char in value)
            for value in key
        ):
            raise ValueError
    except (ValueError, RecursionError):
        raise invalid_continuation() from None
    return key[0], key[1]


@dataclass(slots=True)
class _PageDirection:
    total: int | None = None
    items: list[dict] = field(default_factory=list)
    next_after: tuple[str, str] | None = None
    linked_pages: set[str] = field(default_factory=set)

    def as_dict(self, *, cursor: bool, rest: str | None = None) -> dict:
        if self.total is None:
            return {"status": "unavailable"}
        result = {"status": "available", "total": self.total}
        if rest is not None:
            result["rest"] = rest
        if cursor and self.next_after is not None:
            result["next_after"] = STORED_CURSOR_PREFIX + json.dumps(
                self.next_after, separators=(",", ":"), ensure_ascii=False,
            )
        return {**result, "items": self.items}


@dataclass(slots=True)
class PageLinks:
    outgoing: _PageDirection | None = None
    incoming: _PageDirection | None = None

    def fields(self, *, written: int | None = None, cursor: bool = False, page: str | None = None) -> dict:
        """The fields of a reply. With `page`, a direction that hides links names the call that lists them all."""
        def rest(name: str, direction: _PageDirection) -> str | None:
            if page is None or direction.next_after is None or direction.total is None:
                return None
            return rest_text(name, page=page, shown=len(direction.items), total=direction.total)

        directions = (
            (self.outgoing, "outgoing", "start on this page", "from this page"),
            (self.incoming, "incoming", "end here from other pages", "to this page"),
        )
        if not any(direction is not None and direction.total for direction, _, _, _ in directions):
            if any(direction is not None and direction.total is None for direction, _, _, _ in directions):
                return {"stored_links_unchecked": PAGE_LINKS_UNCHECKED}
            return {}
        clauses = []
        for direction, name, described, unchecked in directions:
            if direction is None or direction.total == 0:
                continue
            if direction.total is None:
                clauses.append(f"stored links {unchecked} could not be checked")
            elif direction.total == 1:
                verb = "starts on this page" if name == "outgoing" else "from another page ends here"
                clauses.append(f"one stored link {verb}")
            else:
                clauses.append(f"{direction.total} stored links {described}")
        if written is not None:
            clauses.append(
                "one link is written in page text" if written == 1 else f"{written} links are written in page text"
            )
        outcome = " and ".join(clauses) if len(clauses) <= 2 else ", and ".join((", ".join(clauses[:-1]), clauses[-1]))
        return {"stored_links": {
            "outcome": outcome[0].upper() + outcome[1:] + ".",
            **{name: direction.as_dict(cursor=cursor, rest=rest(name, direction))
               for direction, name, _, _ in directions if direction is not None},
        }}


def _counted_paths(root, snapshot, paths, *, follow_corrections):
    """The pages whose links `paths` count, and each page that could be the Source that one of them replaced."""
    from . import (
        find_corpus,
        memory_refs,
        note_types,
        originals,
        recall_policy,
        source_corrections,
        source_coverage,
        vault,
    )
    from .governance import egress
    from .vault_store import read

    keep = egress.visible_page_filter(root)
    basis = note_types.Basis(root)
    replaced = source_corrections.silence(root)
    result = set(paths)
    markdown = tuple(path for path in paths if path.lower().endswith(".md"))
    metas = snapshot.page_metas(markdown)
    fields = {
        path: json.loads(metas[path].frontmatter_json or "{}") if path in metas else {}
        for path in markdown
    }
    bindings = {path: originals.bound_path(fields[path]) for path in markdown}
    possible = {
        companion
        for path, original in bindings.items()
        if original is None or original.lower().endswith(".md")
        for companion in originals.companion_paths(original or path)
    }
    owned = read.owned_as_pages(root, possible)
    present = snapshot.page_metas(possible)
    candidates = recall_policy.admitted_among(root, {
        path for path in possible if path in present or not owned[path]
    })
    if keep is not None:
        candidates = egress.admitted(keep, candidates)

    def lookup(path):
        if keep is None or keep(path):
            return find_corpus.CACHE.get(root / path, root)
        return None

    alike = set()

    def replaced_source(reference):
        # A withheld page with the same id neither answers nor counts. Of two that the caller sees, either could be it.
        memory_id = memory_refs.parse_memory_ref(vault.split_wikilink_target(reference)[0])
        owners = [] if memory_id is None else memory_refs.owners_read_only(root, memory_id)
        seen = [path for path in owners if keep is None or keep(path)]
        if len(seen) > 1:
            alike.update(seen)
        return seen[0] if len(seen) == 1 else None

    for path, original in bindings.items():
        if original:
            if original.lower().endswith(".md"):
                companion = originals.bound_companion(root, original, visible=candidates.__contains__)
                if companion is not None and companion[0] == path:
                    result.add(original)
        elif companion := originals.bound_companion(root, path, visible=candidates.__contains__):
            result.add(companion[0])
        if (follow_corrections and replaced and fields[path].get("supersedes")
                and basis.selects(fields[path].get("type"), note_types.captured_source)
                and (page := lookup(path)) is not None):
            waiting, walked = [page], set()
            while waiting:
                earlier = source_coverage._corrected_paths(waiting.pop(), lookup=lookup, find=replaced_source)
                result.update(path for path in earlier if replaced.covers(path))
                # Each page that could be the replaced one can have replaced a Source itself.
                waiting.extend(page for path in sorted(alike - walked) if (page := lookup(path)) is not None)
                walked |= alike
    return result, alike


def page_links(
    root: Path, paths: Iterable[str], *,
    outgoing: bool = True, incoming: bool = True, limit: int = PAGE_LINK_LIMIT,
    after: tuple[str, str] | None = None, follow_corrections: bool = True,
    linked_pages: bool = False, exclude_sources: Callable[[str], bool] | None = None,
    ranked: bool = False, paged: bool = False,
) -> PageLinks:
    """Read both ends from the store snapshot, retaining only an exact visible total.

    With `ranked`, the links that decide whether a page may be relied on come first. With `paged`, the outgoing links
    come by relation and id, as the incoming ones do, so that `after` can name a place among them.

    A restricted caller's reply must not depend on links that it may not see. Its lookup therefore has a time limit
    of its own, whatever the call has spent, and deciding what the caller may see does not count against it.
    """
    from . import epistemic_graph, request_budget, reserved_paths, source_corrections
    from .cli_ops import OpError
    from .governance import egress
    from .vault_store import derivation, mode, read

    if not mode.store_mode_for_reads(root) or not (paths := tuple(dict.fromkeys(paths))):
        return PageLinks()
    unchecked = PageLinks(_PageDirection() if outgoing else None, _PageDirection() if incoming else None)
    empty = PageLinks(_PageDirection(0) if outgoing else None, _PageDirection(0) if incoming else None)
    restricted = egress.caller_restricted(root)
    with (
        (request_budget.window if restricted else request_budget.bound_to)(derivation.READ_WAIT_SECONDS) as budget,
        egress.release_decision_context(root),
        read.request_snapshot(root),
    ):
        conn = read.lend(root)
        if conn is None:
            return unchecked
        outer = request_budget.current_checkpoint()
        check = request_budget.ReadCheckpoint(
            budget, bound_disclosure=outer is not None and outer.bound_disclosure,
        )
        deciding = budget.paused if restricted else nullcontext
        with closing(conn), read.snapshot(root) as snapshot, request_budget.checking(check):
            conn.set_progress_handler(lambda: int(check.remaining() <= 0), 1000)
            try:
                if conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='store_relationships'",
                ).fetchone() is None:
                    return empty
                with deciding():
                    counted, alike = (_counted_paths(root, snapshot, paths, follow_corrections=follow_corrections)
                                      if incoming else (set(paths), set()))
                if not restricted and not relationships.touches(conn, counted | alike):
                    return empty
                read.require_current_parser(conn, exact=True)
                replaced = source_corrections.silence(root)
                keep = egress.reader_view(root)
            except (TimeoutError, request_budget.ReadBudgetExhausted, _RelationshipReadUnavailable,
                    OpError, reserved_paths.ReservedPathLeafError, sqlite3.Error, OSError, ValueError):
                return unchecked

            def view() -> epistemic_graph.GraphView:
                return epistemic_graph.GraphView(
                    root, conn, keep=keep, check=check, replaced=source_corrections.READS_REPLACED_PAGES,
                )

            def read_direction(is_outgoing):
                if alike and not is_outgoing:
                    return _PageDirection()
                try:
                    return _page_direction(
                        root, conn, snapshot, view, paths, counted, replaced, restricted, check, deciding,
                        outgoing=is_outgoing, limit=limit, after=None if is_outgoing and not paged else after,
                        follow_corrections=follow_corrections, linked_pages=linked_pages,
                        exclude_sources=exclude_sources, ranked=ranked, paged=paged,
                    )
                except (TimeoutError, request_budget.ReadBudgetExhausted, _RelationshipReadUnavailable,
                        OpError, sqlite3.Error, OSError, ValueError):
                    return _PageDirection()

            return PageLinks(
                read_direction(True) if outgoing else None,
                read_direction(False) if incoming else None,
            )


def _page_direction(
    root, conn, snapshot, new_view, paths, counted, replaced, restricted, check, deciding, *,
    outgoing, limit, after, follow_corrections, linked_pages, exclude_sources, ranked, paged,
) -> _PageDirection:
    from .vault_store import read

    sources: OrderedDict[str, _RelationshipEndpoint | None] = OrderedDict()
    targets: OrderedDict[str, _RelationshipEndpoint | None] = OrderedDict()
    identities = {}
    if outgoing:
        view = new_view()
        view.admit(paths)
        view.prefetch(paths)
        for path in paths:
            if replaced.covers(path):
                continue
            parent = _current_parent(snapshot, view, path)
            if parent is None:
                continue
            endpoint = _RelationshipEndpoint.from_units(parent.metadata.get("parent_ref"), parent.structure.units)
            identities.update({
                identity.id: identity for identity in relationships.identities_at(
                    conn, {(path, anchor, endpoint.parent_ref) for anchor in endpoint.anchors},
                ).values()
            })

    released = _released_relationships(
        root, conn, new_view, set(paths), identities, counted, replaced, restricted, check,
        outgoing=outgoing, follow_corrections=follow_corrections, exclude_sources=exclude_sources,
    )
    result = _PageDirection()
    total = 0
    # The rows come in the order of an index, not of the reply, so the first ones of the reply are kept while counting.
    first: list[tuple[tuple[int | str, ...], dict]] = []
    with closing(released):
        while True:
            check()
            with deciding():
                found = tuple(islice(released, read.KEYS_PER_QUERY))
            if not found:
                break
            view = new_view()
            view.admit({path for edge, _ in found for path in (edge.source.parent_path, edge.target_path)})
            target_of = {edge.relationship.id: target for edge, target in found}
            batch = tuple(
                edge for edge in _visible_relationships(
                    root, snapshot, lambda view=view: view, tuple(edge for edge, _ in found), False, sources, end="source",
                )
                if (source := sources[edge.source.parent_path]) is not None and source.parent is not None
                and source.parent.relations.definition(edge.relationship.relation_type) is not None
            )
            for edge in _visible_relationships(root, snapshot, lambda view=view: view, batch, False, targets):
                target = target_of[edge.relationship.id]
                total += 1
                if linked_pages:
                    result.linked_pages.add(target.path if outgoing else edge.source.parent_path)
                key = _relationship_key(edge)
                if after is not None and key <= after:
                    continue
                place = (edge.source.id, *key) if outgoing and not paged else key
                if not ranked and len(first) > limit and place > first[-1][0]:
                    continue
                source = sources[edge.source.parent_path]
                assert source is not None and source.parent is not None
                structure = source.parent.structure
                index = structure.resolve_fragment(edge.source.anchor).index
                if index is None:
                    # The address of this line still names a line that left the page.
                    raise _RelationshipReadUnavailable()
                dates = date_precision.record(structure.units[index], date.today())
                if ranked:
                    place = (stored_link_tier(source.parent.relations, key[0], outgoing=outgoing, dates=dates), *place)
                    if len(first) > limit and place > first[-1][0]:
                        continue
                insort(first, (place, {
                    "id": edge.relationship.id,
                    "kind": edge.relationship.relation_type,
                    "source_path": edge.source.parent_path,
                    "source_anchor": edge.source.anchor,
                    **target.as_dict(),
                    **dates,
                }), key=itemgetter(0))
                del first[limit + 1:]
    check()
    result.total = total
    result.items = [item for _, item in first[:limit]]
    if len(first) > limit:
        last = result.items[-1]
        result.next_after = last["kind"], last["id"]
    return result


def _released_relationships(
    root, conn, new_view, page_paths, identities, counted, replaced, restricted, check, *,
    outgoing, follow_corrections, exclude_sources,
) -> Iterator[tuple[relationships.BoundRelationship, _ReadTarget]]:
    """The links at one end of the pages that this caller may see, each with the target that a reply names."""
    from .vault_store import read

    def seek_outgoing():
        cursor = None
        while rows := tuple(relationships.outgoing_unit_batch(
            conn, identities, after=cursor, limit=read.KEYS_PER_QUERY,
        )):
            yield from rows
            cursor = (rows[-1].source.id, *_relationship_key(rows[-1]))

    with closing(seek_outgoing() if outgoing else relationships.incoming_at(conn, counted)) as rows:
        while batch := tuple(islice(rows, read.KEYS_PER_QUERY)):
            check()
            batch = tuple(
                edge for edge in batch
                if not replaced.covers(edge.source.parent_path)
                and (outgoing or edge.source.parent_path not in page_paths)
                and (exclude_sources is None or not exclude_sources(edge.source.parent_path))
            )
            batch, current_targets = _released_batch(
                root, new_view(), batch, replaced, restricted=restricted,
                follow_corrections=outgoing or follow_corrections,
            )
            for edge in batch:
                target = current_targets.get(edge.target_path) or _ReadTarget.exact(edge)
                if not outgoing and (target.path not in counted or (
                    replaced.covers(edge.target_path) and follow_corrections and target.path not in page_paths
                )):
                    continue
                yield edge, target


@contextmanager
def _preflight_relationships(root: Path) -> Iterator[tuple[read.StoreSnapshot, sqlite3.Connection]]:
    """The governed write must finish its exact relationship proof before it can commit."""
    from . import request_budget
    from .cli_ops import OpError
    from .governance import egress
    from .vault_store import derivation, read

    unavailable = OpError(
        "RELATIONSHIP_PREFLIGHT_UNAVAILABLE", "The write could not verify its stored relationships.",
        "Retry the write after the store finishes its current work.",
    )
    with (
        # The proof's own window: the corpus build before it may already have spent the call's deadline.
        request_budget.window(derivation.READ_WAIT_SECONDS) as budget,
        egress.release_decision_context(root),
        read.request_snapshot(root),
    ):
        conn = read.lend(root)
        if conn is None:
            raise unavailable
        outer = request_budget.current_checkpoint()
        check = request_budget.ReadCheckpoint(
            budget, bound_disclosure=outer is not None and outer.bound_disclosure,
        )
        with closing(conn), read.snapshot(root) as snapshot, request_budget.checking(check):
            conn.set_progress_handler(lambda: int(check.remaining() <= 0), 1000)
            try:
                yield snapshot, conn
                check()
            except request_budget.ReadBudgetExhausted:
                raise unavailable from None
            except sqlite3.OperationalError as error:
                error_code = getattr(error, "sqlite_errorcode", None)
                if error_code == sqlite3.SQLITE_INTERRUPT and check.remaining() <= 0:
                    raise unavailable from None
                raise


def _write_visible_edges(
    root: Path, snapshot: read.StoreSnapshot, edges: tuple[relationships.BoundRelationship, ...],
    visible: Callable[[str], bool] | None,
) -> tuple[relationships.BoundRelationship, ...]:
    from .governance import egress

    if visible is None:
        return edges
    page_paths = {path for edge in edges for path in (edge.source.parent_path, edge.target_path)}
    unit_paths = {edge.source.parent_path for edge in edges}
    unit_paths.update(edge.target_path for edge in edges if edge.target is not None)
    with snapshot.prefetch(page_paths):
        kept = egress.admitted(visible, page_paths)
        full = egress.full_release_among(root, kept.intersection(unit_paths))
    return tuple(
        edge for edge in edges
        if edge.source.parent_path in full
        and edge.target_path in (full if edge.target is not None else kept)
    )


def plan_change(
    root: Path, *, source: End, targets: tuple[tuple[str, End], ...],
    visible: Callable[[str], bool] | None, replacing: bool, reason: str | None,
    writes: tuple[vault.PlannedWrite, ...], guards: tuple[vault.PathGuard, ...],
    preserved_types: frozenset[str],
    supersession_check: relationships.SupersessionCheck | None = None,
) -> StoredPlan | None:
    """Bind admitted ends to allocated IDs and compute a guarded change of active edges."""
    from . import request_budget
    from .governance.principal import effective_principal
    from .vault_store import read

    assert source.anchor is not None
    source_locator = (source.path, source.anchor, source.parent_ref)
    locations = {source_locator}
    locations.update((end.path, end.anchor, end.parent_ref) for _, end in targets if end.anchor is not None)
    with read.snapshot(root) as view:
        existing = relationships.identities_at(view.connection, locations)
        current_source = existing.get(source_locator)

    allocated: dict[relationships.UnitLocator, relationships.UnitIdentity] = {}

    def identity(end: End) -> str:
        assert end.anchor is not None
        locator = (end.path, end.anchor, end.parent_ref)
        unit = existing.get(locator)
        if unit is not None:
            return unit.id
        if locator not in allocated:
            allocated[locator] = relationships.UnitIdentity(uuid.uuid4().hex, *locator)
        return allocated[locator].id

    if not targets and (not replacing or current_source is None):
        return None
    source_id = identity(source)
    wanted = {
        (kind, identity(end) if end.anchor is not None else None,
         end.path if end.anchor is None else None, end.parent_ref if end.anchor is None else None)
        for kind, end in targets
    }
    wanted_keys = tuple(sorted(wanted, key=repr))
    active: set[relationships.RelationshipKey] = set()
    expected: set[str] = set()
    retired: list[relationships.Retirement] = []
    kept: list[tuple[str, str]] = []
    paths = {end.path for _, end in targets}
    with _preflight_relationships(root) as (snapshot, conn):
        if replacing and current_source is not None:
            cursor = None
            while True:
                request_budget.checkpoint()
                batch = tuple(relationships.outgoing_unit(
                    conn, current_source, after=cursor, limit=read.KEYS_PER_QUERY,
                ))
                active.update(edge.relationship.key for edge in batch)
                expected.update(edge.relationship.id for edge in batch)
                for edge in _write_visible_edges(root, snapshot, batch, visible):
                    if edge.relationship.key in wanted:
                        continue
                    if edge.relationship.relation_type in preserved_types:
                        anchor = f"#{edge.target.anchor}" if edge.target is not None else ""
                        kept.append((edge.relationship.relation_type, edge.target_path + anchor))
                    else:
                        retired.append(relationships.Retirement(edge.relationship.id))
                        paths.add(edge.target_path)
                if len(batch) < read.KEYS_PER_QUERY:
                    break
                cursor = _relationship_key(batch[-1])
        else:
            active = relationships.active_keys(conn, source_id, wanted)
        last_retired = relationships.last_retirement(conn, source_id, wanted_keys)
    added = tuple(relationships.Relationship(uuid.uuid4().hex, source_id, *item)
                  for item in sorted(wanted - active, key=repr))
    # Preview and commit may allocate different IDs for new ends. Pin the locator and guarded
    # versions, plus the exact active edges this operation would retire.
    intent = json.dumps([
        source.path, source.anchor,
        sorted(((kind, end.path, end.anchor, end.parent_ref) for kind, end in targets), key=repr),
        sorted(edge.id for edge in retired),
        sorted((guard.target, guard.expected_content_hash) for guard in guards),
        last_retired,
    ], separators=(",", ":"))
    digest = hashlib.sha256(intent.encode()).hexdigest()
    change = relationships.Change(
        effective_principal().audience_id, tuple(allocated.values()), added, tuple(retired), reason,
        (source_id, frozenset(expected)) if replacing else None,
        supersession_check=supersession_check, expected_retirement=(source_id, wanted_keys, last_retired),
    )
    return StoredPlan(digest, change if added or retired else None, writes, guards, tuple(sorted(paths)),
                      kept=tuple(kept))


def plan_retire(root: Path, location: relationships.UnitLocator, *, reason: str | None) -> StoredPlan | None:
    """Retire all incident edges, binding the preview to the ones the writer can see."""
    from . import request_budget, vault
    from .governance.principal import effective_principal
    from .vault_store import read

    with read.snapshot(root) as view:
        identity = relationships.identities_at(view.connection, {location}).get(location)
        if identity is None:
            return None
        retired = relationships.active_incident_ids(view.connection, identity.id)
        if not retired:
            return None
        reviewed = retired
        if (visible := vault.writer_link_visibility(root)) is not None:
            ids = set(retired)
            visible_ids = []
            with closing(relationships.incident(view.connection, identity.parent_path)) as incident:
                candidates = (edge for edge in incident if edge.relationship.id in ids)
                while batch := tuple(islice(candidates, read.KEYS_PER_QUERY)):
                    request_budget.checkpoint()
                    visible_ids.extend(edge.relationship.id for edge in _write_visible_edges(root, view, batch, visible))
            reviewed = tuple(sorted(visible_ids))
    digest = hashlib.sha256(json.dumps(reviewed, separators=(",", ":")).encode()).hexdigest() if reviewed else None
    return StoredPlan(digest, relationships.Change(
        actor=effective_principal().audience_id,
        retired=tuple(relationships.Retirement(identity) for identity in retired),
        reason=reason or "Retire a semantic unit.",
    ))


def with_stored_facts(
    root: Path,
    path: str,
    before: semantic_contract.SemanticCorpusContext,
    after: semantic_contract.SemanticCorpusContext,
    plan: StoredPlan | None,
) -> tuple[semantic_contract.SemanticCorpusContext, semantic_contract.SemanticCorpusContext]:
    """Read the incident relationships once and bind each side to its own page states."""
    from . import request_budget, vault
    from .vault_store import mode, read

    if not mode.store_mode_for_reads(root):
        return before, after
    change = plan.change if plan is not None else None
    retired = {edge.id for edge in change.retired} if change is not None else set()
    relocated = plan.relocated_units if plan is not None else None
    before_facts: list[semantic_contract.RelationFact] = []
    after_facts: list[semantic_contract.RelationFact] = []
    before_anchors: dict[str, dict[str, semantic_units.SemanticUnit | None]] = {}
    after_anchors: dict[str, dict[str, semantic_units.SemanticUnit | None]] = {}
    with _preflight_relationships(root) as (snapshot, conn):
        visible = vault.writer_link_visibility(root)
        with closing(relationships.incident(conn, path)) as edges:
            while batch := tuple(islice(edges, read.KEYS_PER_QUERY)):
                request_budget.checkpoint()
                admitted = _write_visible_edges(root, snapshot, batch, visible)
                before_facts.extend(_facts(before, admitted, before_anchors))
                after_facts.extend(_facts(
                    after, (item for item in admitted if item.relationship.id not in retired), after_anchors,
                    relocated=relocated,
                ))
        # Keep refusal precedence independent of the order of the incident scans.
        before_facts.sort(key=lambda fact: fact.identity)
        after_facts.sort(key=lambda fact: fact.identity)
        if change is not None:
            after_facts.extend(_facts(after, relationships.bind_additions(conn, change), after_anchors))
    if not before_facts and not after_facts:
        return before, after
    return (
        replace(before, stored_relation_facts=tuple(before_facts)),
        replace(after, stored_relation_facts=tuple(after_facts)),
    )


def _facts(
    corpus: semantic_contract.SemanticCorpusContext,
    stored: Iterable[relationships.BoundRelationship],
    anchors: dict[str, dict[str, semantic_units.SemanticUnit | None]],
    *, relocated: Mapping[str, relationships.UnitIdentity] | None = None,
) -> tuple[semantic_contract.RelationFact, ...]:
    from . import request_budget, semantic_contract

    facts = []
    for item in stored:
        request_budget.checkpoint()
        source_identity, target_identity = item.source, item.target
        if relocated:
            source_identity = relocated.get(source_identity.id, source_identity)
            if target_identity is not None:
                target_identity = relocated.get(target_identity.id, target_identity)
        source = corpus.pages.get(source_identity.parent_path)
        target = corpus.pages.get(target_identity.parent_path if target_identity is not None else item.target_path)
        if source is None or target is None:
            continue
        source_unit = _bound_unit(source, source_identity, anchors)
        if source_unit is None:
            continue
        target_unit = None
        if target_identity is not None:
            target_unit = _bound_unit(target, target_identity, anchors)
            if target_unit is None:
                continue
        elif ((reference := item.relationship.target_page_ref)
              and reference != context_refs.stored(target.document.parent_ref)):
            continue
        facts.append(semantic_contract.stored_relationship_fact(
            corpus, relationship_id=item.relationship.id, source=source, source_unit=source_unit,
            relation_type=item.relationship.relation_type, target=target, target_unit=target_unit,
        ))
    return tuple(facts)


def _bound_unit(
    page: semantic_contract.SemanticPageState,
    identity: relationships.UnitIdentity,
    anchors: dict[str, dict[str, semantic_units.SemanticUnit | None]],
) -> semantic_units.SemanticUnit | None:
    if identity.parent_ref is not None and identity.parent_ref != context_refs.stored(page.document.parent_ref):
        return None
    if page.path not in anchors:
        captured: dict[str, semantic_units.SemanticUnit | None] = {}
        for unit in page.document.units:
            if unit.anchor is not None:
                captured[unit.anchor] = None if unit.anchor in captured else unit
        anchors[page.path] = captured
    return anchors[page.path].get(identity.anchor)


def current_supersessions(
    root: Path, paths: Iterable[str], registry: relation_registry.RelationRegistry,
) -> dict[str, list[tuple[str, str]]]:
    """Read current same-page replacement references in one keyed store query."""
    from . import semantic_units
    from .vault_store import mode, read

    paths = tuple(paths)
    if not paths or not mode.store_mode_for_reads(root):
        return {}
    found: dict[str, list[tuple[str, str]]] = {}
    with read.snapshot(root) as view:
        for path, source_ref, source, target_ref, target in relationships.same_page_pairs(
            view.connection, paths, registry.keys_with("replaces"),
        ):
            found.setdefault(path, []).append((
                semantic_units._anchored_unit_ref(source_ref, source),
                semantic_units._anchored_unit_ref(target_ref, target),
            ))
    return found


def planned_supersessions(
    facts: Sequence[semantic_contract.RelationFact],
    path: str,
    registry: relation_registry.RelationRegistry,
) -> tuple[tuple[str, str], ...]:
    """Use the preflight overlay for lifecycle history before the transaction commits."""
    return tuple(
        (fact.logical_source_ref, fact.logical_target_ref)
        for fact in facts
        if fact.logical_source_path == fact.logical_target_path == path
        and fact.logical_source_ref and fact.logical_target_ref
        and registry.has(fact.canonical_relation or "", "replaces")
    )


def add_unit_edges(current: Iterable[Edge], added: Iterable[Edge]) -> tuple[Edge, ...]:
    """The unit's edges after `added`: the current ones first, each distinct edge once, in order."""
    return tuple(dict.fromkeys((*current, *added)))


def supersession_edge(registry: relation_registry.RelationRegistry, anchor: str) -> Edge:
    """The edge by which a successor replaces the unit `anchor` on the same page.

    The relation is the one shipped relation with the `replaces` behaviour, read from the registry
    rather than named here, so the key lives only in the pack. The shipped pack has exactly one;
    any other count is a defect in the pack.
    """
    keys = sorted(registry.keys_with("replaces") & set(registry.core))
    if len(keys) != 1:
        raise ValueError(f"the relation pack must ship one replacing relation, found {keys}")
    return keys[0], f"[[#{anchor}]]"
