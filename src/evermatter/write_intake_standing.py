"""Close a refused save whose content stands in the vault.

A later save closes the refused one that it corrects while it lands (OpenSpec keep-every-write-attempt, decision 15).
A row whose correction landed before that rule existed stays open for good, and so does one whose settlement was
missed: each answer about saves then names it as failed, although the vault holds every word of it. This pass asks
the vault instead of the later call (decision 21). It runs once after each start and then once a day.

It is stricter than decision 15. A row closes only when the vault holds exactly what the row would save, because
another value can be older than the refused save. It judges three kinds of save, and every other row stays open:

- A row of a collection: each field has its value, or its removal.
- A new statement of a page: a current statement has its text and each part that was sent beside it.
- A changed statement: the named statement holds them itself, or it is replaced by a statement that does.

The pass reads as the login that sent the save, so it finds only what that login may read. It writes nothing to the
vault, and a doubt of any kind leaves the row open.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from . import collection_refs, context_refs

log = logging.getLogger(__name__)

#: How often the pass runs in a serving process, after its first run once the service is warm.
PASS_INTERVAL_SECONDS = 86400.0
#: What one round of the sweep spends on the pass. The rows that are left wait for the next round, so a slow vault never
#: keeps the sweep from its own work.
ROUND_SECONDS = 15.0
#: The read of one row's target. No request waits for the pass, so this is longer than a check inside a reply.
ROW_SECONDS = 5.0

#: The rows that the pass asks about: open, with their input, and without files, whose bytes no value here shows.
_OPEN = ("state = 'kept' AND kept_custody = 1 AND superseded_at IS NULL AND arguments IS NOT NULL "
         "AND file_states IS NULL AND error_code IS NOT NULL AND NOT commit_reached")

#: What a save gives beside a statement's text, by its argument (`observe_memory`).
# nosemgrep: ep-word-set -- observe_memory's own argument names, fixed by its tool schema
_PARTS = ("category", "kind", "tags", "context", "relations", "verdict", "check_by", "as_of", "until", "id")


@dataclass(slots=True)
class _Turn:
    """Where the pass of one serving process stands: when it is due, and the rows that this run has not read yet."""

    due: float = 0.0
    waiting: list[str] = field(default_factory=list)


#: By the stop event of the process's sweep, so a process that serves again runs the pass again.
_TURNS: WeakKeyDictionary[threading.Event, _Turn] = WeakKeyDictionary()


def settle_when_due(vault_root: Path, stop: threading.Event) -> None:
    """Run the pass once when the service is warm and then once a day, a bounded part in each call. Never raises."""
    turn = _TURNS.setdefault(stop, _Turn())
    now = time.monotonic()
    try:
        if not turn.waiting:
            if now < turn.due or not _warm():
                return
            turn.waiting = _open_rows(vault_root)
            turn.due = now + PASS_INTERVAL_SECONDS
        while turn.waiting and not stop.is_set() and time.monotonic() < now + ROUND_SECONDS:
            _settle(vault_root, turn.waiting.pop(0))
    except Exception:  # noqa: BLE001 - the next round goes on with the rows that are left
        log.warning("the pass over the refused saves that stand could not finish", exc_info=True)


def settle_standing(vault_root: Path) -> int:
    """Run the whole pass once; the number of rows that it closed."""
    return sum(_settle(vault_root, intake_id) for intake_id in _open_rows(vault_root))


def _warm() -> bool:
    from . import readiness, warmup

    return not warmup.warmup_enabled() or readiness.required_warm_finished()


def _open_rows(vault_root: Path) -> list[str]:
    """The rows to ask about, oldest first; none in a store that keeps no refused save yet."""
    from . import serving_vault, write_intake

    if serving_vault.read_only(vault_root):
        return []
    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
            if "kept_custody" not in present:  # an older release wrote it, and nothing was kept in it since
                return []
            return [row["id"] for row in conn.execute(f"SELECT id FROM intake WHERE {_OPEN} ORDER BY seq")]
    except FileNotFoundError:
        return []


def _settle(vault_root: Path, intake_id: str) -> bool:
    """Close the row when its content stands, unless the row changed since it was read."""
    from . import write_intake, write_intake_kept

    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            row = conn.execute("SELECT command, arguments, argument_form, surface, principal, error_code, updated_at "
                               f"FROM intake WHERE id = ? AND {_OPEN}", (intake_id,)).fetchone()
        if row is None or row["error_code"] == write_intake_kept.OUTCOME_UNKNOWN or not stands(vault_root, row):
            return False
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            now = time.time()
            closed = conn.execute(
                f"UPDATE intake SET superseded_at = ?, updated_at = ? WHERE id = ? AND {_OPEN} AND updated_at IS ?",
                (now, now, intake_id, row["updated_at"])).rowcount
    except (OSError, sqlite3.Error, TimeoutError):  # the next pass asks again
        log.warning("a refused save that stands could not be closed", exc_info=True)
        return False
    if closed:
        write_intake._note_failed(vault_root)  # noqa: SLF001 - a reply re-reads the block that listed the row
    return bool(closed)


def stands(vault_root: Path, row: Mapping[str, Any]) -> bool:
    """Whether the vault holds exactly what the stored call would save, read as the login that sent it.

    Never raises: a target that cannot be read in time, or at all, proves nothing.
    """
    from . import request_budget, write_intake
    from .collection_store import runtime
    from .governance.principal import request_scope

    check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=ROW_SECONDS), bound_store_reads=True,
                                          parent=request_budget.current_checkpoint())
    try:
        save = _save_of(row)
        if save is None:
            return False
        command, custody, leaf = save
        with (request_scope(write_intake.restore_principal(json.loads(row["principal"]))),
              request_budget.checking(check)):
            # In a store that closed its writer while idle, the read asks for one, as no later pass would find it open.
            return runtime.read_served(vault_root, lambda: (
                _row_stands(vault_root, custody, leaf) if custody.profile == "records"
                else command == "observe_memory" and _statement_stands(vault_root, custody, leaf, row["error_code"])
            ), queue=True)
    except request_budget.ReadBudgetExhausted:
        return False
    except Exception:  # noqa: BLE001 - an unreadable target leaves the row open
        log.debug("the target of a refused save could not be read", exc_info=True)
        return False


def _save_of(row: Mapping[str, Any]) -> tuple[str, Any, dict[str, Any]] | None:
    """The command of a stored call, its custody and its fields as the command takes them; None where that is unclear."""
    from . import write_intake, write_intake_kept
    from .commands import save_custody
    from .public_tools import TOOLS

    arguments, form = json.loads(row["arguments"]), row["argument_form"] or "leaf"
    tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool") if form == "wire" else None
    command = write_intake.command_named(row["command"])
    leaf = write_intake_kept._leaf_of(row["command"], arguments, form, tool)  # noqa: SLF001
    if command is None or leaf is None:
        return None
    if tool in TOOLS:
        reached, translated = write_intake_kept._translated(TOOLS[tool], arguments)  # noqa: SLF001
        if reached == row["command"] and translated is not None:
            # The tool's own spelling of the links and of a named statement. A field that it does not know still counts.
            known = TOOLS[tool].model.model_fields
            leaf = {**{name: value for name, value in arguments.items() if name not in known}, **translated}
    custody = save_custody(command, leaf)
    return None if custody is None else (row["command"], custody, leaf)


# A row of a collection.


def _row_stands(root: Path, custody: Any, leaf: Mapping[str, Any]) -> bool:
    """Whether the row that the save names holds each field that it sets, and lacks each one that it removes."""
    from . import (
        record_governance,
        records,
        structured_collections,
        write_intake_carried,
        write_intake_target,
    )

    adds = custody.effect == "append"
    leaf = write_intake_carried._opened(custody, leaf)  # noqa: SLF001
    sent = leaf.get(custody.values) if custody.values else None
    if custody.binding is not None or not isinstance(sent, Mapping):
        return False
    judged = {"action", custody.values, custody.deletes} | ({"new_collection"} if adds else set())
    if not write_intake_carried._given(custody, leaf).keys() <= judged:  # noqa: SLF001
        return False  # a text, a date, a correction or a link to another collection
    fields = {str(name): value for name, value in sent.items() if value is not None}
    removed = {str(name) for name, value in sent.items() if value is None}
    removed |= {str(name) for name in (leaf.get(custody.deletes) if custody.deletes else None) or ()}
    if not fields and not removed:
        return False
    # A collection that the call would have started is found by its title: the row proves that it exists by now.
    path = collection_refs.resolve_collection(root, leaf["collection"], profile=custody.profile)
    manifest = record_governance.resolve_collection_without_receipt(root, path)
    fields, _converted = records.coerce_supplied(manifest, fields)
    named = {**leaf, "collection": path}
    if adds and named.get("item_key") is None:
        key = structured_collections.derived_item_key(manifest, fields)
        if key is None:
            return False
        named["item_key"] = key
    row = write_intake_target.find_row(root, custody, named, None)
    if row is None:
        return False
    if removed:
        # A row shows a field that it lacks and one that is withheld alike; naming the field refuses a withheld one.
        shown = write_intake_target.find_row(root, custody, named, sorted(removed))
        if shown is None or any(name not in shown or shown[name] is not None for name in removed):
            return False
    kept = {**leaf, custody.values: fields}

    def measured(name: str) -> bool:
        return row.get(name) is None and write_intake_carried._measured_again(  # noqa: SLF001
            name, custody, kept, custody, {custody.values: row})

    return all(_same(manifest, name, value, row.get(name)) or measured(name) for name, value in fields.items())


def _same(manifest: Any, name: str, sent: Any, held: Any) -> bool:
    """Whether the collection's schema reads the two values of a field as one."""
    from . import structured_collections

    if held is None:
        return False
    schema = manifest.schema
    sent, held = (structured_collections.normalize_item_values(schema, {name: value})[name] for value in (sent, held))
    spec = schema.fields.get(name)
    links = spec is not None and "link" in (spec.type, getattr(spec.items, "type", None))
    return _plain(sent, links) == _plain(held, links)


def _plain(value: Any, links: bool) -> Any:
    """`value` for a comparison that tells a truth value from a number and reads a link in either spelling."""
    if isinstance(value, Mapping):
        return {name: _plain(item, links) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item, links) for item in value]
    if isinstance(value, str) and links:
        return context_refs.stored(value)
    return (type(value) is bool, value)


# A statement of a page.


def _statement_stands(root: Path, custody: Any, leaf: Mapping[str, Any], code: str | None) -> bool:
    """Whether a current statement of the page holds the text of the save and each part that was sent beside it.

    An edit in place asks the statement that it names. A replacement also needs its predecessor to be current no more.
    A label counts as the same when the save was refused for it, because the vault never took it.
    """
    from . import (
        find,
        observe_memory,
        origin_bindings,
        page_names,
        semantic_index,
        unit_edges,
        vault,
        working_set_currency,
        write_intake_bound_target,
        write_intake_carried,
    )

    operation = leaf.get("operation")
    changes, replaces = operation == "update", operation == "supersede"
    if not (changes or replaces or operation == "add"):
        return False
    outside = write_intake_carried._outside(custody) - {"id"}  # noqa: SLF001 - `id` gives a statement its anchor
    sent = {name: value for name, value in leaf.items() if name not in outside and value is not None
            and value is not False and (changes or value not in ("", []))}
    if not sent.keys() <= {"operation", "content", *(("span",) if replaces else ()), *_PARTS}:
        return False
    text, origin = origin_bindings.extract_origin_metadata(str(sent.get("content") or ""))
    text = text.strip()
    if not text or origin is not None:
        return False
    if "[[" in text:
        text, _warnings = vault.normalize_body_wikilinks(text, root, resolver=find.writer_resolver_snapshot(root))
    page = write_intake_bound_target._page(root, page_names.resolve_page(  # noqa: SLF001 - the writer's page binding
        root, leaf["path"], prefer=page_names.prefer_editable, field="path", by_stem=True))
    if page is None:
        return False
    state = semantic_index.selected_parent_index_state(root, page.path, source=page.content)
    if state.definitions_unavailable:
        return False
    registry = observe_memory._relationship_registry(state)  # noqa: SLF001
    past = {target.unit_ref for _successor, target in working_set_currency.same_page_supersessions(
        state.document, page.path, registry,
        unit_edges.current_supersessions(root, (page.path,), registry).get(page.path, ()))}
    units = [unit for unit in state.document.units if unit.unit_ref]
    named = _named(root, page.path, state.document, page.body, leaf) if changes or replaces else None
    if changes:
        units = [unit for unit in units if named is not None and unit.unit_ref == named.unit_ref]
    elif replaces and (named is None or named.unit_ref not in past):
        return False
    refused = observe_memory.refused_arguments(code) & write_intake_carried._LABELS  # noqa: SLF001
    beside = {name: value for name, value in sent.items() if name in _PARTS and name not in refused}
    reader = _Statement(root, page.path, state, registry, named if replaces else None)
    return any(unit.unit_ref not in past and unit.content.strip() == text
               and all(reader.has(unit, name, value) for name, value in beside.items()) for unit in units)


def _named(root: Path, path: str, document: Any, body: str, leaf: Mapping[str, Any]) -> Any | None:
    """The statement that a change names, as it stands now; None where no single one can be told."""
    from . import observe_memory, page_ids, semantic_units
    from .governance import egress
    from .vault_store import unit_anchors

    if egress.caller_restricted(root):
        return None  # this login is given no ids of statements
    if isinstance(span := leaf.get("span"), str):
        return observe_memory._span_claim_target(  # noqa: SLF001 - the claim writer's own span parser
            body, span, document, {unit.anchor for unit in document.units}).unit
    name = str(leaf.get("unit_ref") or leaf.get("unit") or "").strip()
    if (alias := unit_anchors.lookup(root, name)) is not None:
        return unit_anchors.resolve(document, name, alias).unit
    name = observe_memory._unit_id_of_own_reference(document, name)  # noqa: SLF001
    if (unit := document.resolve_fragment(name).unit) is not None:
        return unit
    # An id is the statement and its version. A change moves only the version of a statement with an anchor. One
    # without an anchor gets one, and with it another id. The store keeps its earlier name. In files only the words
    # tell it, which the version names: a replaced statement keeps them, and one changed in place cannot be told.
    head, _dot, version = name.partition(".")
    anchors = {anchor for former, anchor in unit_anchors.former_refs(root, path) if page_ids.part_head(former) == head}
    units = [unit for unit in document.units if unit.unit_ref]
    found = [unit for unit in units if page_ids.part_head(unit.unit_ref) == head or unit.anchor in anchors] or [
        unit for unit in units if version and page_ids.part_id("", semantic_units.fingerprint_semantic_unit(
            replace(unit, anchor=None), occurrence=1)).endswith(f".{version}")]
    return found[0] if len(found) == 1 else None


@dataclass(frozen=True, slots=True)
class _Statement:
    """Reads the parts of a page's statements as `observe_memory` writes them."""

    root: Path
    path: str
    state: Any
    registry: Any
    #: The statement that the save replaces: the replacement links to it, and no save says so.
    replaced: Any | None

    def has(self, unit: Any, name: str, sent: Any) -> bool:
        """Whether `unit` holds the part `name` as it was sent. A value that the writer refuses raises."""
        from . import observe_memory

        # Each argument's own reader, so a part compares as the writer would store it.
        readers: dict[str, Callable[[], bool]] = {  # nosemgrep: ep-word-dict -- observe_memory's own argument names, each with its canonical reader.
            "category": lambda: observe_memory._omitted(sent) or (  # noqa: SLF001
                observe_memory._canonical_category(sent) == observe_memory._authored_categories(unit)),  # noqa: SLF001
            "kind": lambda: self._kind(sent) == (unit.kind if unit.form == "rich" else self._kind(None)),
            "tags": lambda: set(observe_memory._canonical_tags(sent)) == set(unit.tags),  # noqa: SLF001
            "context": lambda: observe_memory._canonical_context(sent) == unit.context,  # noqa: SLF001
            "relations": lambda: self._sent_links(sent) == self._links(unit),
            "id": lambda: str(sent).strip() == unit.anchor,
        }
        if name in readers:
            return readers[name]()
        held = getattr(unit, name)
        if not str(sent).strip():
            return held is None  # an empty value clears the part
        if name == "verdict":
            return held == observe_memory._canonical_verdict(sent, self._language())  # noqa: SLF001
        return held == observe_memory._canonical_date(sent, name)  # noqa: SLF001

    def _language(self) -> Any:
        from . import observe_memory

        return observe_memory._page_language(self.state)  # noqa: SLF001

    def _kind(self, kind: str | None) -> str:
        from . import observe_memory, project_membership

        frontmatter = self.state.frontmatter
        return observe_memory._select_kind(  # noqa: SLF001
            self._language(), kind=kind, current_unit=None, projects=project_membership.page_projects(frontmatter),
            page_type=observe_memory._page_type(frontmatter))  # noqa: SLF001

    def _sent_links(self, sent: Any) -> set[tuple[str, str, str]]:
        from . import observe_memory

        return {self._link(kind, target) for kind, target in observe_memory._canonical_relations(sent)}  # noqa: SLF001

    def _links(self, unit: Any) -> set[tuple[str, str, str]]:
        """The statement's links, from its own rows and from the store's, without the one to what it replaces."""
        from . import unit_edges
        from .vault_store import mode

        links = {self._link(relation.kind, relation.target) for relation in unit.relations}
        if mode.store_mode_for_reads(self.root):
            page = unit_edges.relationship_page(self.root, self.path, unit.anchor)
            if page.total is None or page.next_after is not None:
                raise LookupError("the links of a statement could not be read whole")
            links |= {(edge.relationship.relation_type, edge.target_path,
                       _fragment(None if edge.target is None else edge.target.anchor)) for edge in page.edges}
        if self.replaced is None:
            return links
        return {link for link in links if link[1:] != (self.path, _fragment(self.replaced.anchor))
                or not self.registry.has(link[0], "replaces")}

    def _link(self, kind: str, target: str) -> tuple[str, str, str]:
        """A link by its registered relation and the page and statement that its target names for this login."""
        from . import find, observe_memory, semantic_contract, vault

        canonical = self.registry.resolve(kind).canonical or kind
        visible = vault.writer_link_visibility(self.root)
        by_ref = observe_memory._resolve_ref_target(self.root, target, visible)  # noqa: SLF001
        if by_ref is not None:
            _status, path, fragment = by_ref
        else:
            _status, locator, fragment, _alias = semantic_contract._resolve_target(  # noqa: SLF001
                self.root, target, find.writer_resolver_snapshot(self.root), visible, source_path=self.path)
            path = None if locator is None else locator.partition("#")[0]
        return canonical, path or target, _fragment(fragment)


def _fragment(anchor: str | None) -> str:
    return (anchor or "").removeprefix("^")
