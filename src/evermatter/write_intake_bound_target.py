"""Caller-visible page identities for queued replay and versions for kept-save guards."""

from __future__ import annotations

import contextvars
import json
import logging
import sqlite3
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any

from . import (
    collection_refs,
    get_page,
    memory_refs,
    operation_entries,
    page_names,
    record_governance,
    request_budget,
    reserved_paths,
)
from .cli_ops import OpError
from .governance import egress
from .governance.principal import invocation_served

#: The longest that a save which queues waits for its lookup.
_BIND_SECONDS = 0.2
#: The longest that a lookup reads, its wait for a worker included.
_READ_SECONDS = 2.0
_READERS = ThreadPoolExecutor(4, thread_name_prefix="evermatter-intake-page-binding")
#: The lookups that read or wait for a worker at one time. A save beyond them starts none.
_READINGS = BoundedSemaphore(32)
_UNKNOWN_ROWS = count(1)
_log = logging.getLogger(__name__)
#: How a page that is gone, withheld or not named by one path answers a read.
_UNREAD = (ValueError, page_names.AmbiguousTitle, get_page.GetError, memory_refs.ReferenceError)


def _named_values(command: Any, arguments: Mapping[str, Any]) -> Iterator[tuple[operation_entries.PageTarget, str]]:
    from .commands import save_custody

    custody = save_custody(command, arguments)
    if custody is not None and custody.page_targets:
        targets = {field.name: field for field in custody.page_targets}
        for path, value in zip(custody.target, custody.target_values(arguments), strict=True):
            field = targets.get(".".join(path))
            if field is not None and isinstance(value, str) and value.strip():
                yield field, value


def page_key(root: Path, field: operation_entries.PageTarget, name: str, *, resident_only: bool = False,
             shared: bool = False) -> str | None:
    """Resolve the caller's spelling and read only a page they may see whole. None when it names no single page.

    An identity that another page holds names neither, so a save cannot be bound to it; `shared` gives it.
    """
    try:
        page = _page(root, _holder(root, field, name, resident_only=resident_only))
    except _UNREAD:
        return None
    # A content hash would turn an edit to a page without a ref into a change of identity.
    if page is None or (ref := _ref_of(page)) is None:
        return None
    return ref if shared or set(memory_refs.owners_without_walk(root, ref) or ()) <= {page.path} else None


class PageLookup:
    """The page identities that a call's page fields name, read on a worker while the call runs on.

    Only a save that queues takes them, so an ordinary save never waits for this reading. It uses no store-thread turn
    and no cold title build. It never raises: a field that could not be read in time keeps no identity.
    """

    def __init__(self, root: Path, command: Any, arguments: Mapping[str, Any]) -> None:
        #: When the call arrived: a save ahead that ends after this can still give a name to another page.
        self.sent_at = time.time()
        self._keys: dict[str, str | None] = {}
        self._budget: request_budget.RequestBudget | None = None
        self._reading: Future[None] | None = None
        self._wait = _BIND_SECONDS
        try:
            fields = tuple(_named_values(command, arguments))
        except Exception:  # noqa: BLE001 - the call itself refuses arguments that select no operation
            return
        self._keys = dict.fromkeys(field.name for field, _ in fields)
        if not fields or not _READINGS.acquire(blocking=False):
            return
        try:
            # Longer than the acceptance waits: a late reading is never worse than none, because a replay without a
            # binding reads the name later still.
            with request_budget.window(_READ_SECONDS) as self._budget:
                # A detached read borrows the last committed store view, and waits within its allowance for the
                # locks and the coordinator slot that other lookups hold for a moment.
                check = request_budget.ReadCheckpoint(
                    self._budget, bound_store_reads=True, waits_for_store_locks=True, wait_for_coordinator_slot=True,
                )
                with request_budget.checking(check):
                    context = contextvars.copy_context()
            self._reading = _READERS.submit(context.run, self._read, root, fields)
        except RuntimeError:  # The process is shutting down.
            _READINGS.release()
        else:
            # A cancelled reading gives its place back at once, also while it still waits for a worker.
            self._reading.add_done_callback(lambda _reading: _READINGS.release())

    def _read(self, root: Path, fields: tuple[tuple[operation_entries.PageTarget, str], ...]) -> None:
        from .collection_store import preview
        from .vault_store import read as store_read

        request_budget.checkpoint()
        store_read.leave_request_scope()
        with (preview.unbound(), preview.beside_store_only(), store_read.request_snapshot(root),
              egress.decide_without_receipt(root), reserved_paths.whole_budget_identity_wait()):
            for field, name in fields:
                request_budget.checkpoint()
                try:
                    self._keys[field.name] = page_key(root, field, name, resident_only=True)
                except (OSError, OpError, memory_refs.ReferenceError):
                    continue  # Another field may still be readable within the same allowance.

    def keys(self) -> dict[str, str | None]:
        """What the reading found, after one wait of at most `_BIND_SECONDS`. Call it outside every intake lock."""
        if self._reading is not None:
            wait((self._reading,), timeout=self._wait)
            self._wait = 0.0  # An insert that is tried again waits no second time.
        return self._keys.copy()

    def abandon(self) -> None:
        """End a reading that nobody waits for: at its next checkpoint, or before it starts."""
        if self._budget is not None:
            self._budget.deadline = 0.0
        if self._reading is not None:
            self._reading.cancel()


def keep(conn: sqlite3.Connection, intake_id: str, keys: Mapping[str, str | None], sent_at: float | None) -> None:
    if not keys:
        return
    if "page_keys" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN page_keys TEXT")
    conn.execute("UPDATE intake SET page_keys = ? WHERE id = ?", (json.dumps({"keys": keys, "sent_at": sent_at}), intake_id))


def note_accepted(keys: Mapping[str, str | None]) -> None:
    if None in keys.values():
        _log.info("Write intake rows accepted with an unknown page identity since process start: %d", next(_UNKNOWN_ROWS))


def load(row: sqlite3.Row) -> dict[str, str | None]:
    keys = json.loads(row["page_keys"]).get("keys") if "page_keys" in row.keys() and row["page_keys"] else {}
    if not isinstance(keys, dict) or any(
        ref is not None and not memory_refs.is_canonical_ref(ref) for ref in keys.values()
    ):
        raise ValueError("invalid queued page identities")
    return keys


def rebind(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None],
           intake_id: str | None = None) -> dict[str, Any]:
    """The top-level arguments whose name now leads elsewhere, with the reference of the page that it named.

    The reference leads to the page wherever it moved, so a page that took the name is not the target. The name stays as
    written when a save ahead of `intake_id` may have moved it, because its caller can mean the page as that save leaves
    it, and when the page was replaced, because its successor carries it on.
    """
    bound: dict[str, Any] = {}
    for field, name in _named_values(command, arguments):
        if (ref := keys.get(field.name)) is None or page_key(root, field, name, shared=True) == ref:
            continue
        if _ended_ahead(root, intake_id):
            return {}
        if (page := _seen(root, ref)) is None:
            # The same words whoever holds the name now, so the refusal tells nothing of a page the caller may not see.
            raise OpError(
                "NOT_FOUND", f"the page that {field.name} named when this save was sent is gone: {name}",
                "Search for the page, then send the save again with the title or path that it has now.",
                details={"committed": False, "status": "terminal"},
            )
        if page.frontmatter.get("superseded_by"):
            continue
        top, *inner = field.name.split(".")
        if inner:
            bound[top] = {**bound.get(top, arguments[top]), inner[0]: ref}
        else:
            bound[top] = ref
    return bound


def _ended_ahead(root: Path, intake_id: str | None) -> bool:
    """Whether a save queued ahead of `intake_id` ended after it was sent. True also when the queue cannot say in time."""
    from . import write_intake

    if intake_id is None:
        return False
    ended = write_intake._declaration_query(  # noqa: SLF001
        root, _READ_SECONDS,
        "SELECT EXISTS (SELECT 1 FROM intake mine JOIN intake ahead ON ahead.seq < mine.seq WHERE mine.id = ? "
        "AND ahead.finished_at >= json_extract(mine.page_keys, '$.sent_at'))",
        (intake_id,), empty=(0,),
    )
    return ended is None or bool(ended[0])


def _holder(root: Path, field: operation_entries.PageTarget, name: str, *, resident_only: bool = False) -> str:
    return page_names.resolve_page(
        root, name, prefer={"editable": page_names.prefer_editable, "source": page_names.prefer_source}.get(field.mode),
        field=field.name.rsplit(".", 1)[-1], by_stem=field.mode == "editable", resident_only=resident_only,
    )


def _ref_of(page: get_page.GetResult) -> str | None:
    identity = memory_refs.read_identity(page.frontmatter).id
    return None if identity is None else memory_refs.memory_ref(identity)


def still_named(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None] | None) -> bool:
    """Whether each bound name still leads to the page that the save meant, or that page was replaced."""
    if not keys or not any(keys.values()):
        return True
    return all(
        (ref := keys.get(field.name)) is None or page_key(root, field, name, shared=True) == ref
        or ((page := _seen(root, ref)) is not None and bool(page.frontmatter.get("superseded_by")))
        for field, name in _named_values(command, arguments)
    )


def _seen(root: Path, path: str) -> get_page.GetResult | None:
    try:
        return _page(root, path)
    except _UNREAD:
        return None


@dataclass(frozen=True, slots=True)
class Target:
    key: tuple[str, str]
    leaf: dict[str, Any]
    content_hash: str | None = None
    unit: Any = None


def remember_hash(root: Path, path: str, content_hash: str) -> None:
    """Keep the exact snapshot the writer saw, through any later refusal."""
    if (served := invocation_served()) is not None:
        served[(remember_hash, str(root), path)] = content_hash


def seen_hash(root: Path, path: str) -> str | None:
    served = invocation_served()
    return served.get((remember_hash, str(root), path)) if served is not None else None


def resolve(root: Path, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Target | None:
    """Bind the target in its normal served snapshot. A withheld or uncertain target raises or returns None."""
    from .collection_store import runtime

    return runtime.read_served(root, lambda: _resolve(Path(root), custody, leaf))


def named_page(root: Path, supplied: Any) -> Target | None:
    """The page that a save of a statement names, in its normal served snapshot; None where the page is withheld."""
    from .collection_store import runtime

    def read() -> Target | None:
        page = _page(root, page_names.resolve_page(
            root, supplied, prefer=page_names.prefer_editable, field="path", by_stem=True))
        return None if page is None else Target((page.path, ""), {}, page.content_hash)

    return runtime.read_served(root, read) if isinstance(supplied, str) and supplied else None


def _resolve(root: Path, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Target | None:
    if custody.binding == "collection":
        selector = collection_refs.resolve_collection(root, leaf.get("collection"), profile=custody.profile or "", certain=True)
        if not selector:
            return None
        collection = record_governance.resolve_collection_without_receipt(root, selector)
        if collection.semantic_profile != custody.profile:
            return None
        return Target((collection.collection_id, ""), {**leaf, "collection": collection.collection_id})
    if custody.binding == "source_correction":
        return _source(root, leaf)
    field = "old_path" if custody.binding == "predecessor" else "path"
    supplied = leaf.get(field)
    if not isinstance(supplied, str) or not supplied:
        return None
    named = page_names.resolve_page(
        root, supplied, prefer=page_names.prefer_editable, field=field, by_stem=True,
    )
    if custody.binding == "observation":
        return _observation(root, named, leaf)
    page = _page(root, named)
    if page is None:
        return None
    return Target((page.path, ""), {**leaf, field: page.path}, page.content_hash)


def _page(root: Path, path: str) -> get_page.GetResult | None:
    """Only a full, unstripped page read can supply a guard for the original bytes."""
    from . import kbdir

    relative = memory_refs.resolve_identifier_read_only(root, path)
    if not relative.endswith(".md"):
        relative = kbdir.kb_page_relative_form(relative)
    if relative not in egress.full_release_among(root, (relative,), require_unstripped=True):
        return None
    page = get_page.get_page(root, path=relative)
    return page if page.path == relative else None


def _source(root: Path, leaf: Mapping[str, Any]) -> Target | None:
    from . import note_types, source_corrections

    correction = leaf.get("correction")
    if not isinstance(correction, Mapping) or not isinstance(correction.get("supersedes"), str):
        return None
    path = source_corrections._named_path(root, correction["supersedes"])  # noqa: SLF001 - use the correction binder
    text, _guard, metadata, marker = source_corrections._read_page(  # noqa: SLF001 - exact Source authority and read
        root, path, source_corrections._authorizer(root),  # noqa: SLF001
    )
    if marker is None or not note_types.Basis(root).selects(metadata.get("type"), note_types.captured_source):
        return None
    ref = memory_refs.ref_from_markdown(text)
    if ref is None:
        return None
    return Target((ref, ""), {**leaf, "correction": {**correction, "supersedes": ref}})


def _observation(root: Path, path: str, leaf: Mapping[str, Any]) -> Target | None:
    from . import observe_memory, semantic_index, unit_references
    from .vault_store import unit_anchors

    if egress.caller_restricted(root):
        return None  # The unit reader does not release exact unit identities for restricted views.
    ref = leaf.get("unit_ref")
    moving = leaf.get("operation") == "move"
    if isinstance(ref, str) and not moving and (alias := unit_anchors.lookup(root, ref)) is not None:
        path = alias.parent_path
    page = _page(root, path)
    if page is None:
        return None
    if isinstance(ref, str):
        located = unit_references.locate(root, ref)
        if not moving and located.state.path != page.path:
            return None
        unit = located.unit
    else:
        state = semantic_index.selected_parent_index_state(root, page.path, source=page.content)
        unit_id = leaf.get("unit")
        if isinstance(unit_id, str):
            bind = (observe_memory._bind_claim_id if leaf.get("operation") in ("assess", "supersede")  # noqa: SLF001
                    else observe_memory._bind_unit_id)  # noqa: SLF001 - the observation leaf's typed binder
            ref, fingerprint = bind(root, state.document, unit_id, definitions_unavailable=state.definitions_unavailable)
            unit = state.document.resolve_unit(ref, expected_fingerprint=fingerprint).unit
        elif isinstance(span := leaf.get("span"), str):
            claim = observe_memory._span_claim_target(  # noqa: SLF001 - the claim writer's exact span parser
                page.body, span, state.document, {unit.anchor for unit in state.document.units},
            )
            unit = claim.unit
            if unit is None:
                # An unanchored claim has no independent stable ID. Its whole parent is the target.
                return Target((page.path, ""), {**leaf, "path": page.path}, page.content_hash)
        else:
            return None
    if unit is None or not unit.unit_ref:
        return None
    resolved = {**leaf, "path": page.path}
    if leaf.get("span") is None:
        resolved.pop("unit", None)
        resolved["unit_ref"] = unit.unit_ref
        if leaf.get("unit") is not None:
            resolved["expected_hash"] = leaf.get("expected_hash") or page.content_hash
            resolved["expected_fingerprint"] = leaf.get("expected_fingerprint") or unit.fingerprint
    return Target((page.path, unit.unit_ref), resolved, page.content_hash, unit)
