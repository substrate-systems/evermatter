"""Caller-visible page identities for queued replay and versions for kept-save guards."""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import sqlite3
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from itertools import count
from pathlib import Path, PurePosixPath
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
    vault,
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
#: The longest one-line value that can be a page name: a title, or a path.
_NAME_CHARS = 1024
#: The stored answer for a name that several pages held when the call started.
_SEVERAL = "several"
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
    """Resolve the caller's spelling and read only a page they may see whole. `_SEVERAL` when it names no single page.

    A reference that two pages hold names neither, so a save bound to it could only be refused; `shared` gives it.
    """
    try:
        page = _page(root, _holder(root, field, name, resident_only=resident_only))
    except page_names.AmbiguousTitle:
        return _SEVERAL
    except _UNREAD:
        return None
    # A content hash would turn an edit to a page without a ref into a change of identity.
    if page is None or (ref := _ref_of(page)) is None:
        return None
    return ref if shared or len(memory_refs.owners_without_walk(root, ref) or ()) < 2 else None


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


def names_written(command: Any, arguments: Mapping[str, Any]) -> list[str]:
    """The title and file-name keys that a save's own arguments can give to a page.

    A value of its own field, the title that a text carries, and the file name that each gives. Not the fields that name its target,
    and not a plain value in a list, which is a link or a tag. A value that names no page is a key that nobody asks for.
    """
    try:
        targets = {field.name for field, _ in _named_values(command, arguments)}
    except Exception:  # noqa: BLE001 - the call itself refuses arguments that select no operation
        targets = set()
    keys: set[str] = set()

    def give(name: str) -> None:
        keys.update(_name_keys(name))
        # The file name that a new page gets from its title, in either filename style.
        keys.update({vault.slugify_title(name), vault.title_key(vault.sanitize_title_filename(name))} - {""})

    def walk(value: Any, at: str, *, listed: bool) -> None:
        if isinstance(value, Mapping):
            for key, inner in value.items():
                walk(inner, f"{at}.{key}" if at else str(key), listed=listed)
        elif isinstance(value, list | tuple):
            for inner in value:
                walk(inner, at, listed=True)
        elif isinstance(value, str) and value.strip() and at not in targets:
            if not listed and len(value) <= _NAME_CHARS and len(value.strip().splitlines()) == 1:
                give(value)
            # An edit can carry the title's line alone, outside a whole frontmatter block.
            for text in (value, f"---\n{value.strip()}\n---\n") if "title:" in value else (value,):
                with contextlib.suppress(ValueError):
                    fields, body, _ = vault.parse_frontmatter(vault.markdown_lf(text))
                    if (title := vault.authored_title(fields, body)) is not None:
                        give(title)

    walk(arguments, "", listed=False)
    return sorted(keys)


def _name_keys(name: str) -> set[str]:
    """The keys that a page answers to under `name`: a title as written, and a path by its file name too."""
    file_name = PurePosixPath(name.strip().replace("\\", "/")).name.removesuffix(".md")
    return {vault.title_key(name), vault.title_key(file_name)} - {""}


def keep(conn: sqlite3.Connection, intake_id: str, keys: Mapping[str, str | None], sent_at: float | None,
         names: list[str]) -> None:
    if not keys and not names:
        return
    if "page_keys" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN page_keys TEXT")
    conn.execute("UPDATE intake SET page_keys = ? WHERE id = ?", (
        json.dumps({"keys": keys, "sent_at": sent_at, "names": names}), intake_id))


def note_accepted(keys: Mapping[str, str | None]) -> None:
    if None in keys.values():
        _log.info("Write intake rows accepted with an unknown page identity since process start: %d", next(_UNKNOWN_ROWS))


def load(row: sqlite3.Row) -> dict[str, str | None]:
    keys = json.loads(row["page_keys"])["keys"] if "page_keys" in row.keys() and row["page_keys"] else {}
    if not isinstance(keys, dict) or any(
        ref not in (None, _SEVERAL) and not memory_refs.is_canonical_ref(ref) for ref in keys.values()
    ):
        raise ValueError("invalid queued page identities")
    return keys


def rebind(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None],
           intake_id: str | None = None) -> dict[str, Any]:
    """The top-level arguments that name a bound page, with its reference in place of the caller's spelling.

    The reference leads to the page wherever it moved, so a page that took the name is not the target. When the
    page was replaced and the name left it, the save goes to the replacement, as a save sent now would. A name that
    a save ahead of `intake_id` gave to another page stays as written: its caller means the page as that save leaves it.
    """
    bound: dict[str, Any] = {}
    ahead: list[tuple[frozenset[str], frozenset[str]]] | None = None
    if not any(keys.values()):
        return bound
    for field, name in _named_values(command, arguments):
        if (ref := keys.get(field.name)) is None:
            continue
        if ref == _SEVERAL:
            # One of them can hold the name alone by now. To take it would be a choice that the caller did not make.
            raise OpError(
                "AMBIGUOUS_REFERENCE", f"{field.name} named several pages when this save was sent, so nothing was changed",
                "Name the page by its path or id, and send the save again.",
                details={"committed": False, "status": "terminal"},
            )
        if ahead is None:
            ahead = _named_ahead(root, intake_id)
        # A save of the bound page itself moves the name to no other page, except to its replacement, handled below.
        if any(ref not in pages and names & _name_keys(name) for names, pages in ahead):
            continue
        if _seen(root, ref) is None:
            if page_key(root, field, name, shared=True) == ref:
                continue  # Its folder is not scanned, or a copy repeats its id: the name still leads to it.
            # The same words whoever holds the name now, so the refusal tells nothing of a page the caller may not see.
            raise OpError(
                "NOT_FOUND", f"the page that {field.name} named when this save was sent is gone: {name}",
                "Search for the page, then send the save again with the title or path that it has now.",
                details={"committed": False, "status": "terminal"},
            )
        if (successors := _successors(root, ref)) and (current := page_key(root, field, name)) != ref:
            ref = current if current in successors else successors[-1]
        top, *inner = field.name.split(".")
        if inner:
            bound[top] = {**bound.get(top, arguments[top]), inner[0]: ref}
        else:
            bound[top] = ref
    return bound


def _named_ahead(root: Path, intake_id: str | None) -> list[tuple[frozenset[str], frozenset[str]]]:
    """For each save queued ahead of `intake_id` that landed after it was sent: the names it wrote, the pages it named.

    Its own arguments say this, so neither its answer nor a page is read. A page file can lag behind its commit.
    """
    from . import write_intake

    rows = () if intake_id is None else write_intake._declaration_query(  # noqa: SLF001
        root, _READ_SECONDS,
        "SELECT ahead.page_keys FROM intake mine JOIN intake ahead ON ahead.seq < mine.seq WHERE mine.id = ? "
        "AND ahead.state = ? AND ahead.finished_at >= json_extract(mine.page_keys, '$.sent_at') "
        "AND ahead.page_keys IS NOT NULL",
        (intake_id, write_intake.APPLIED), empty=(), all_rows=True,
    )
    if rows is None:
        raise OpError("MUTATION_BUSY", "the saves ahead of this one could not be read",
                      details={"committed": False, "status": "retryable"})
    kept = [json.loads(row) for row, in rows]
    return [(frozenset(row.get("names") or ()), frozenset(ref for ref in row["keys"].values() if ref)) for row in kept]


def _holder(root: Path, field: operation_entries.PageTarget, name: str, *, resident_only: bool = False) -> str:
    return page_names.resolve_page(
        root, name, prefer={"editable": page_names.prefer_editable, "source": page_names.prefer_source}.get(field.mode),
        field=field.name.rsplit(".", 1)[-1], by_stem=field.mode == "editable", resident_only=resident_only,
    )


def _ref_of(page: get_page.GetResult) -> str | None:
    identity = memory_refs.read_identity(page.frontmatter).id
    return None if identity is None else memory_refs.memory_ref(identity)


def still_named(root: Path, command: Any, arguments: Mapping[str, Any], keys: Mapping[str, str | None] | None) -> bool:
    """Whether each bound name still leads to the page that the save meant, or to one that replaced it."""
    if not keys or not any(keys.values()):
        return True
    return _SEVERAL not in keys.values() and all(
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
