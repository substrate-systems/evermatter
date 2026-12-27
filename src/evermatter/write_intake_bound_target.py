"""Caller-visible page identities for queued replay and versions for kept-save guards."""

from __future__ import annotations

import contextvars
import json
import logging
import sqlite3
from collections.abc import Iterator, Mapping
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
)
from .cli_ops import OpError
from .governance import egress
from .governance.principal import invocation_served

_BIND_SECONDS = 0.2
_BIND_SLOTS = BoundedSemaphore(4)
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


def page_key(root: Path, field: operation_entries.PageTarget, name: str, *, resident_only: bool = False) -> str | None:
    """Resolve the caller's spelling and read only a page they may see whole."""
    prefer = {"editable": page_names.prefer_editable, "source": page_names.prefer_source}.get(field.mode)
    try:
        named = page_names.resolve_page(
            root, name, prefer=prefer, field=field.name.rsplit(".", 1)[-1],
            by_stem=field.mode == "editable", resident_only=resident_only,
        )
        page = _page(root, named)
    except _UNREAD:
        return None
    # A content hash would turn an edit to a page without a ref into a change of identity.
    identity = memory_refs.read_identity(page.frontmatter).id if page is not None else None
    if identity is None:
        return None
    ref = memory_refs.memory_ref(identity)
    # A reference that two pages hold names neither, so a save bound to it could only be refused.
    return ref if len(memory_refs.owners_without_walk(root, ref) or ()) < 2 else None


def capture(root: Path, command: Any, arguments: Mapping[str, Any]) -> dict[str, str | None]:
    """Read the page identities at the start of a call, without a store-thread turn or a cold title build.

    Never raises, and takes at most `_BIND_SECONDS`, its own allowance: a call that spent its budget is the one that
    waits. A field that could not be read in time keeps no identity.
    """
    from .collection_store import preview
    from .vault_store import read as store_read

    try:
        fields = tuple(_named_values(command, arguments))
    except Exception:  # noqa: BLE001 - the call itself refuses arguments that select no operation
        return {}
    keys: dict[str, str | None] = dict.fromkeys(field.name for field, _ in fields)
    if not fields:
        return keys

    def read() -> None:
        with store_read.request_snapshot(root), egress.decide_without_receipt(root):
            for field, name in fields:
                request_budget.checkpoint()
                try:
                    key = page_key(root, field, name, resident_only=True)
                    request_budget.checkpoint()
                    keys[field.name] = key
                except (OSError, OpError, memory_refs.ReferenceError):
                    continue  # Another field may still be readable within the same allowance.

    def detached_read() -> None:
        store_read.leave_request_scope()
        with preview.unbound(), preview.beside_store_only():
            read()

    with request_budget.window(_BIND_SECONDS) as budget:
        # A detached read borrows the last committed store view. A stalled lock or file read, or a
        # wait for a slot, costs at most this allowance.
        check = request_budget.ReadCheckpoint(budget, bound_store_reads=True)
        with request_budget.checking(check):
            context = contextvars.copy_context()
            try:
                request_budget.bounded_blocking_call(
                    lambda: context.run(detached_read),
                    remaining=check.remaining, slots=_BIND_SLOTS,
                    thread_name="evermatter-intake-page-binding",
                )
            except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a binding is best effort
                # The worker may still be finishing a field. Keep only the decisions already read.
                return keys.copy()
    return keys


def keep(conn: sqlite3.Connection, intake_id: str, keys: Mapping[str, str | None]) -> None:
    if not keys:
        return
    if "page_keys" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN page_keys TEXT")
    conn.execute("UPDATE intake SET page_keys = ? WHERE id = ?", (json.dumps(keys), intake_id))


def note_accepted(keys: Mapping[str, str | None]) -> None:
    if None in keys.values():
        _log.info("Write intake rows accepted with an unknown page identity since process start: %d", next(_UNKNOWN_ROWS))


def load(row: sqlite3.Row) -> dict[str, str | None]:
    keys = json.loads(row["page_keys"]) if "page_keys" in row.keys() and row["page_keys"] else {}
    if not isinstance(keys, dict) or any(
        ref is not None and not memory_refs.is_canonical_ref(ref) for ref in keys.values()
    ):
        raise ValueError("invalid queued page identities")
    return keys


def rebind(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None]) -> dict[str, Any]:
    """The top-level arguments that name a bound page, with its reference in place of the caller's spelling.

    The reference leads to the page wherever it moved, so a page that took the name is never the target. When the
    page was replaced and the name left it, the save goes to the replacement, as a save sent now would.
    """
    bound: dict[str, Any] = {}
    if not any(keys.values()):
        return bound
    for field, name in _named_values(command, arguments):
        if (ref := keys.get(field.name)) is None:
            continue
        if (successors := _successors(root, ref)) and (current := page_key(root, field, name)) != ref:
            ref = current if current in successors else successors[-1]
        top, *inner = field.name.split(".")
        if inner:
            bound[top] = {**bound.get(top, arguments[top]), inner[0]: ref}
        else:
            bound[top] = ref
    return bound


def still_named(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None] | None) -> bool:
    """Whether each bound name still leads to the page that the save meant, or to one that replaced it."""
    if not keys or not any(keys.values()):
        return True
    return all(
        (ref := keys.get(field.name)) is None
        or (current := page_key(root, field, name)) == ref or current in _successors(root, ref)
        for field, name in _named_values(command, arguments)
    )


def _successors(root: Path, ref: str) -> list[str]:
    """The references of the pages that replaced the page at `ref`, in order, through pages the caller may see whole."""
    from . import context_task, find

    found: list[str] = []
    visible = page_names._nameable(root)  # noqa: SLF001 - the lookup of a page name
    try:
        page = _page(root, ref)
        while page is not None and len(found) < context_task.SUCCESSOR_HOPS:
            links = page.frontmatter.get("superseded_by")
            link = links[0] if isinstance(links, list) and links else links
            if not isinstance(link, str):
                break
            resolver = page_names._default_resolver(root, wait_for_build=False)  # noqa: SLF001 - the lookup of a page name
            written = find.successor_link_paths(root, link, resolver=resolver, visible=visible)
            page = next((seen for path in written if (seen := _seen(root, path)) is not None), None)
            identity = memory_refs.read_identity(page.frontmatter).id if page is not None else None
            if identity is None or (successor := memory_refs.memory_ref(identity)) in found:
                break
            found.append(successor)
    except _UNREAD:
        pass  # An unread chain names no further page: the save keeps the page that it was bound to.
    return found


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
