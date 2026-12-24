"""One call for each path argument that the command registry declares, for tests/test_access_doors.py.

Every call names a page, a file or a folder of its own in a folder that a rule will close. The call is built while the
folder is still open, so its hashes, units and item versions are true ones, and it succeeds when no rule closes it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from record_presentation_fixtures import manifest_text as _records_manifest
from record_presentation_fixtures import values as _record_values
from test_derived_identifier_egress import KB, NOTES, _page
from test_planning_mutation import _manifest as _plans_manifest

from evermatter import commands, operation_entries, reserved_paths, semantic_index
from evermatter.edit_operations import OPERATION_MODELS

SECRET, TITLE = "marmalade", "Quincunx"
REVIEWED = {"relation_disposition": "reviewed_none", "relation_review_reason": "The page stands alone."}
FRESH = "# Fresh page\n\n- [fact] Fresh words.\n"
PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000004000000040802000000269309290000001049444154789c63507068802306"
    "e2380066430e01bc2aa16e0000000049454e44ae426082"
)
#: The place of each kind of page, with the folder of one call for `{}`. `own` lies in no closed folder.
PLACES = {
    "note": f"{NOTES}/Closed/{{}}/page.md",
    "source": f"{KB}/Sources/Articles/Closed/{{}}/origin.md",
    "picture": f"{KB}/Evidence/Closed/{{}}/one.png",
    "sound": f"{KB}/Evidence/Closed/{{}}/one.wav",
    "rows": f"{KB}/Evidence/Closed/{{}}/rows.csv",
    "records": f"{KB}/Records/Closed/{{}}/_collection.md",
    "plans": f"{KB}/Planning/Closed/{{}}/_collection.md",
    "trash": f"{KB}/_trash/Closed/{{}}/page.md",
    "loose": "Loose/Closed/{}/draft.md",
    "own": f"{NOTES}/Own/{{}}.md",
}
#: The folders that the rules close, as `_access.yaml` names them.
CLOSED = ("Notes/Closed", "Sources/Articles/Closed", "Evidence/Closed", "Records/Closed", "Planning/Closed", "_trash/Closed", "Loose/Closed")


def _id(place: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, place))


def pages(kind: str, name: str) -> dict[str, bytes]:
    """The files that make one page of `kind`: an original has its companion page beside it."""
    path = PLACES[kind].format(name)
    if kind == "own":
        return {path: _page(f"Own {name}", "- [fact] Open words. ^u1", type="insight", exomem_id=_id(path)).encode()}
    if kind in ("picture", "sound", "rows"):
        original = {"picture": PIXEL, "sound": b"RIFF", "rows": b"day,count\n2026-01-01,41\n"}[kind]
        companion = _page(
            f"{TITLE} {name}", SECRET, type="evidence", evidence_file=path, exomem_id=_id(path), original_filename=Path(path).name,
            binary_sha256=hashlib.sha256(original).hexdigest(), binary_size=len(original))
        return {path: original, f"{path}.md": companion.encode()}
    if kind in ("records", "plans"):
        text = _records_manifest() if kind == "records" else _plans_manifest()
        lines = [f"exomem_id: {_id(path)}" if line.startswith("exomem_id:") else line for line in text.split("\n")]
        text = "\n".join(f"title: {TITLE} {name}" if line.startswith("title:") else line for line in lines)
        return {path: text.encode(), f"{Path(path).parent.as_posix()}/Items/.keep": b""}
    fields: dict[str, Any] = {"type": "insight"}
    if kind == "source":
        before = {"path": f"{KB}/Sources/Papers/{name}.md", "kind": "paper", "domain": None}
        fields = {"type": "source", "source_type": "article", "moved_from": [before]}
    body = f"{SECRET}\n\n- [fact] {SECRET} ^u1\n- [fact] Second {SECRET}. ^u2\n\nSee [[filler-orchard]].\n\n## Table\n\n- Tide (2014) [take: ]\n"
    return {path: _page(f"{TITLE} {name}", body, **fields, tags=["old"], exomem_id=_id(path)).encode()}


@dataclass(frozen=True)
class Door:
    """The pages of one call, and what its caller learnt of them before the rules closed them."""

    vault: Path
    name: str
    ask: Callable[..., Any]

    def __getattr__(self, kind: str) -> str:
        if kind not in PLACES:
            raise AttributeError(kind)
        return PLACES[kind].format(self.name)

    def folder(self, kind: str) -> str:
        return Path(getattr(self, kind)).parent.as_posix()

    def ref(self, kind: str) -> str:
        return f"evermatter://memory/{_id(getattr(self, kind))}"

    def hash(self, kind: str) -> str:
        return hashlib.sha256((self.vault / getattr(self, kind)).read_bytes()).hexdigest()

    def unit(self, kind: str = "note", anchor: str = "u1") -> dict[str, str]:
        """The reference and the fingerprint of one unit, as a call that changes it names them."""
        units = semantic_index.current_parent_index_state(self.vault, getattr(self, kind)).document.units
        found = next(unit for unit in units if unit.anchor == anchor)
        return {"unit_ref": found.unit_ref, "expected_fingerprint": found.fingerprint, "expected_hash": self.hash(kind)}


@dataclass(frozen=True)
class Call:
    command: str
    action: str
    argument: str
    needs: tuple[str, ...]
    build: Callable[[Door], dict[str, Any]]
    #: Why the call cannot succeed in this suite even where no rule closes its place.
    unproved: str = ""

    @property
    def name(self) -> str:
        return "-".join(part for part in (self.action, self.argument) if part).replace("_", "-")

    def arguments(self, door: Door) -> dict[str, Any]:
        table = operation_entries.OPERATIONS.get(self.command)
        selector = table.selector if table else None
        return {**({selector: self.action} if selector and self.action else {}), **self.build(door)}


def declared() -> set[tuple[str, str, str]]:
    """Each command, operation and path argument that the registries declare together."""
    found = set()
    for command in commands.PRODUCT_COMMANDS:
        arguments = {role.argument for role in reserved_paths.path_roles_for_command(command.name)}
        if table := operation_entries.OPERATIONS.get(command.name):
            found |= {(command.name, entry.action, argument) for entry in table.entries for argument in arguments & entry.fields}
        else:
            actions = map(str, OPERATION_MODELS) if command.name == "edit_memory" else ("",)
            found |= {(command.name, action, argument) for action in actions for argument in arguments}
    return found


def _edit(kind: str, **fields: Any) -> Call:
    """One operation of `edit_memory`; a body is replaced by the hash of the page that the caller read."""
    return Call("edit_memory", kind, "path", ("note",), lambda door: {"path": door.note, "why": "w", "operation": {
        "kind": kind, **fields, **REVIEWED, **({"expected_hash": door.hash("note")} if kind == "replace_body" else {})}})


def _unit(action: str, **fields: Any) -> Iterable[Call]:
    """One operation of `observe_memory`, by the path of its page and by the reference of one unit of it."""
    def by_path(door: Door) -> dict[str, Any]:
        return {"path": door.note, **({} if action in ("add", "insert", "validate") else door.unit()), **fields, **REVIEWED}

    def by_unit(door: Door) -> dict[str, Any]:
        return {**by_path(door), "path": door.ref("note"), "unit_ref": door.unit()["unit_ref"]}

    return Call("observe_memory", action, "path", ("note",), by_path), Call("observe_memory", action, "unit_ref", ("note",), by_unit)


def _file(action: str, argument: str = "path", needs: tuple[str, ...] = ("note",), **fields: Any) -> Call:
    return Call("manage_memory_file", action, argument, needs, lambda door: {argument: getattr(door, needs[0]), **fields})


def _collection(command: str, action: str, build: Callable[[Door], dict[str, Any]] = lambda door: {}) -> Call:
    kind = "records" if command == "record_memory" else "plans"
    return Call(command, action, "collection", (kind,), lambda door: {"collection": getattr(door, kind), **build(door)})


def _manifest(door: Door, kind: str) -> str:
    return (door.vault / getattr(door, kind)).read_text(encoding="utf-8")


def _item(door: Door, kind: str) -> dict[str, Any]:
    """The guards of one item, which this adds to the collection."""
    command, action, item, key = {
        "records": ("record_memory", "append", _record_values(), "item_key"), "plans": ("plan_memory", "add", {"title": "Tide"}, "plan_id"),
    }[kind]
    added = door.ask(command, action=action, collection=getattr(door, kind), item=item, why="w")
    row = door.ask(command, action="query", collection=getattr(door, kind))["rows"][0]
    return {
        key: added[key], "expected_container_hash": added["after_container_hash"], "expected_item_version": row["item_version"], "why": "w"}


def _guards(door: Door, kind: str) -> dict[str, Any]:
    command = "record_memory" if kind == "records" else "plan_memory"
    return door.ask(command, action="inspect", collection=getattr(door, kind))["lifecycle_guards"]


def _revision(door: Door) -> str:
    """The version of the page before one edit of it."""
    door.ask("edit_memory", path=door.note, why="w", operation={"kind": "replace_tags", "tags": ["other"], **REVIEWED})
    return door.ask("read_memory", path=door.note, include_history=True)["history"][0]["version"]


def _review(door: Door, mode: str = "attention", kind: str = "source") -> dict[str, Any]:
    """The review item about the page of this call."""
    items = door.ask("review_memory", mode=mode, limit=100)["items"]
    return next(item for item in items if getattr(door, kind) in json.dumps(item))


CALLS: tuple[Call, ...] = (
    Call("ask_memory", "", "relation_of", ("note",), lambda door: {"query": "words", "relation_of": door.note}),
    Call("read_memory", "page", "path", ("note",), lambda door: {"path": door.note}),
    Call("read_memory", "page", "unit_ref", ("note",), lambda door: {"path": door.ref("note"), "unit_ref": door.unit()["unit_ref"]}),
    Call("browse_memory", "overview", "path", ("note",), lambda door: {"path": door.folder("note")}),
    Call("browse_memory", "list", "path", ("note",), lambda door: {"path": door.folder("note")}),
    Call("remember", "", "sources", ("source",), lambda door: {
        "content": FRESH, "title": f"Fresh {door.name}", "sources": [door.source], **REVIEWED}),
    _edit("replace_body", new_body=FRESH),
    _edit("replace_tags", tags=["new"]),
    _edit("replace_string", old_string=SECRET, new_string="x", replace_all=True),
    _edit("batch_replace", edits=[{"old_string": f"Second {SECRET}", "new_string": "x"}]),
    _edit("edit_section", heading="Table", new_string="More words."),
    _edit("patch_frontmatter", field="status", value="active"),
    _edit("fill_row", row_key="Tide (2014)", take="Good."),
    Call("edit_memory", "revert", "path", ("note",), lambda door: {"path": door.note, "why": "w", "operation": {
        "kind": "revert", "revision": _revision(door), **REVIEWED}}),
    *_unit("validate", category="fact", content="Third words."),
    *_unit("add", category="fact", content="Third words."),
    *_unit("insert", category="fact", content="Third words."),
    *_unit("update", category="fact", content="Changed words."),
    *_unit("remove"),
    *_unit("assess", relations=[{"kind": "supports", "target": "#u2"}], reason="r"),
    *_unit("supersede", category="fact", content="Newer words.", reason="r"),
    *(Call("observe_memory", action, "path", ("note", "own"), lambda door: {
        "path": door.note, "unit_ref": door.unit("own")["unit_ref"], **REVIEWED}) for action in ("embed", "move")),
    *(Call("observe_memory", action, "unit_ref", ("note", "own"), lambda door: {
        "path": door.own, "unit_ref": door.unit()["unit_ref"], **REVIEWED}) for action in ("embed", "move")),
    Call("replace_memory", "", "old_path", ("note",), lambda door: {
        "old_path": door.note, "content": FRESH, "title": f"Fresh {door.name}", "reason": "r", **REVIEWED}),
    Call("replace_memory", "", "sources", ("source", "own"), lambda door: {
        "old_path": door.own, "content": FRESH, "title": f"Fresh {door.name}", "reason": "r", "sources": [door.source], **REVIEWED}),
    Call("read_guarded_note", "read", "path", ("note",), lambda door: {"path": door.note}),
    Call("create_guarded_note", "create", "sources", ("source",), lambda door: {
        "text": FRESH, "title": f"Fresh {door.name}", "sources": [door.source], "validate_only": True, **REVIEWED}),
    Call("supersede_guarded_note", "supersede", "path", ("note",), lambda door: {
        "path": door.note, "expected_hash": door.hash("note"), "note_type": "insight", "text": FRESH, "title": f"Fresh {door.name}",
        "validate_only": True, **REVIEWED}),
    Call("supersede_guarded_note", "supersede", "sources", ("source", "own"), lambda door: {
        "path": door.own, "expected_hash": door.hash("own"), "note_type": "insight", "text": FRESH,
        "title": f"Fresh {door.name}", "sources": [door.source], "validate_only": True, **REVIEWED}),
    Call("set_guarded_note_status", "set-status", "path", ("note",), lambda door: {
        "path": door.note, "expected_hash": door.hash("note"), "status": "draft", "why": "w", **REVIEWED}),
    Call("compile_source", "compile", "sources", ("source",), lambda door: {"sources": [door.source]}),
    Call("process_media", "status", "path", ("picture",), lambda door: {"path": door.picture}),
    Call("process_media", "process", "path", ("picture",), lambda door: {"path": door.picture}),
    Call("process_media", "process", "paths", ("picture",), lambda door: {"paths": [door.picture]}),
    Call("process_media", "retry", "path", ("picture",), lambda door: {"path": door.picture}),
    Call("process_media", "retry", "paths", ("picture",), lambda door: {"paths": [door.picture]}),
    Call("process_media", "reprocess", "path", ("picture",), lambda door: {"path": door.picture}),
    Call("process_media", "reprocess", "paths", ("picture",), lambda door: {"paths": [door.picture]}),
    Call("process_media", "attach-readings", "path", ("picture",), lambda door: {
        "path": door.picture, "binary_sha256": door.hash("picture"), "binary_size": len(PIXEL), "engine": "a reader",
        "reader": "client", "readings": [{"region": [0, 0, 1, 1], "text": "Words"}]}),
    Call("review_memory", "provenance", "path", ("source",), lambda door: {"path": door.source}),
    Call("review_memory", "evolution", "path", ("note",), lambda door: {"path": door.note}),
    Call("review_memory", "compilation", "sources", ("source",), lambda door: {"sources": [door.source]}),
    Call("review_memory", "plan-progress", "path", ("plans",), lambda door: {"path": door.plans}),
    Call("review_memory", "item", "ref", ("source",), lambda door: {"ref": _review(door)["ref"]}),
    Call("review_item_context", "item-context", "ref", ("source",), lambda door: {"ref": _review(door)["ref"]}),
    Call("triage_memory", "decision", "ref", ("source",), lambda door: {
        "ref": _review(door)["ref"], "expected_fingerprint": _review(door)["fingerprint"], "action": "dismiss", "why": "handled: w"}),
    Call("review_memory", "vocabulary", "path", ("note",), lambda door: {
        "path": door.note, "query": "What does this mean?", "family": "entity-instance/v1"}),
    *(Call("connect_memory", action, "path", ("note",), lambda door: {"path": door.note})
      for action in ("suggest-links", "suggest-relations", "context", "graph-context", "inbound-links")),
    *(Call("connect_memory", action, "unit_ref", ("note",), lambda door: {"unit_ref": door.unit()["unit_ref"]})
      for action in ("context", "graph-context")),
    Call("connect_memory", "inbound-links", "target", ("note",), lambda door: {"target": door.note}),
    Call("connect_memory", "resolve-relation", "path", ("note",), lambda door: {"path": door.note, "query": "supports"}),
    Call("connect_memory", "resolve-relation", "target", ("note",), lambda door: {"target": door.note, "query": "supports"}),
    Call("adopt_vault", "scan-only", "path", ("loose",), lambda door: {"path": door.folder("loose")}),
    Call("adopt_vault", "save-manifest", "path", ("loose",), lambda door: {
        "path": door.folder("loose"), "manifest_path": f"{KB}/Notes/{door.name}.json"}),
    Call("adopt_vault", "save-manifest", "manifest_path", ("note",), lambda door: {"manifest_path": f"{door.folder('note')}/map.json"}),
    *(Call("adopt_vault", action, "path", ("loose",), lambda door: {
        "path": door.folder("loose"), "selected_paths": [door.loose]}) for action in ("copy-as-sources", "compile-selected")),
    *(Call("adopt_vault", action, "selected_paths", ("loose",), lambda door: {"selected_paths": [door.loose]})
      for action in ("copy-as-sources", "compile-selected")),
    Call("adoption_studio", "start", "path", ("loose",), lambda door: {"path": door.folder("loose")}),
    Call("adoption_studio", "status", "path", ("loose",), lambda door: {"path": door.folder("loose")}),
    Call("maintain_memory", "structured-files", "collection", ("records",), lambda door: {"collection": door.records}),
    Call("maintain_memory", "curation", "paths", ("note",), lambda door: {"curation_action": "work-item", "paths": [door.note]}),
    Call("maintain_memory", "curation", "refs", ("note",), lambda door: {"curation_action": "work-item", "refs": [door.ref("note")]}),
    Call("govern_memory", "explain", "path", ("note",), lambda door: {"path": door.note, "audience": "external"}),
    Call("govern_memory", "simulate", "paths", ("note",), lambda door: {
        "paths": [door.note], "documents": {}, "audience": "external"}),
    Call("manage_memory_file", "list", "path", ("note",), lambda door: {"path": door.folder("note")}),
    _file("propose-reclassification", needs=("source",), source_kind="paper"),
    Call("manage_memory_file", "create", "path", ("note",), lambda door: {
        "path": f"{door.folder('note')}/new.md", "content": f"---\ntype: insight\n---\n{FRESH}", **REVIEWED}),
    _file("append", content="More words."),
    _file("move", "old_path", new_path=f"{NOTES}/Insights/moved.md"),
    Call("manage_memory_file", "move", "new_path", ("note", "own"), lambda door: {
        "old_path": door.own, "new_path": f"{door.folder('note')}/new.md"}),
    _file("delete", confirm=True),
    _file("recover", "trash_path", ("trash",), restore_path=f"{NOTES}/Insights/back.md"),
    _file("recover", "path", ("trash",), restore_path=f"{NOTES}/Insights/again.md"),
    Call("manage_memory_file", "recover", "restore_path", ("trash", "note"), lambda door: {
        "trash_path": door.trash, "restore_path": f"{door.folder('note')}/back.md"}),
    _file("reclassify", needs=("source",), source_kind="paper", reason="r"),
    _file("revert-reclassification", needs=("source",), reason="r"),
    _file("classify", sensitivity=[], reason="r"),
    *(_collection("record_memory", action) for action in ("inspect", "query")),
    _collection("record_memory", "history", lambda door: {"item_key": _item(door, "records")["item_key"]}),
    _collection("record_memory", "update", lambda door: {**_item(door, "records"), "changes": {"note": "New words."}}),
    _collection("record_memory", "retract", lambda door: _item(door, "records")),
    _collection("record_memory", "bulk_upsert", lambda door: {
        "expected_container_hash": _guards(door, "records")["expected_container_hash"], "rows": [_record_values()], "why": "w"}),
    _collection("record_memory", "revise", lambda door: {
        **_guards(door, "records"), "manifest_text": _manifest(door, "records").replace("label: Subject", "label: Matter"), "why": "w"}),
    _collection("record_memory", "find_title", lambda door: {"title": "Sample"}),
    Call("record_memory", "validate", "manifest_path", ("records",), lambda door: {
        "manifest_text": _records_manifest(), "manifest_path": f"{door.folder('records')}/New/_collection.md"}),
    Call("record_memory", "create", "manifest_path", ("records",), lambda door: {
        "manifest_text": _records_manifest(), "manifest_path": f"{door.folder('records')}/New/_collection.md", "why": "w"}),
    _collection("record_memory", "append", lambda door: {"item": _record_values(), "why": "w"}),
    *(_collection("plan_memory", action) for action in ("inspect", "query")),
    _collection("plan_memory", "history", lambda door: {"plan_id": _item(door, "plans")["plan_id"]}),
    _collection("plan_memory", "update", lambda door: {**_item(door, "plans"), "changes": {"title": "High tide"}}),
    _collection("plan_memory", "triage", lambda door: {**_item(door, "plans"), "transition": {"status": "active"}}),
    _collection("plan_memory", "revise", lambda door: {
        **_guards(door, "plans"), "manifest_text": _manifest(door, "plans").replace(TITLE, "Renamed"), "why": "w"}),
    _collection("plan_memory", "validate", lambda door: {"manifest_text": _manifest(door, "plans")}),
    Call("plan_memory", "validate", "manifest_path", ("plans",), lambda door: {
        "manifest_text": _plans_manifest(), "manifest_path": f"{door.folder('plans')}/New/_collection.md"}),
    Call("plan_memory", "create", "manifest_path", ("plans",), lambda door: {
        "manifest_text": _plans_manifest(), "manifest_path": f"{door.folder('plans')}/New/_collection.md", "why": "w"}),
    _collection("plan_memory", "add", lambda door: {"item": {"title": "Release"}, "why": "w"}),
    Call("query_dataset", "dataset", "path", ("rows",), lambda door: {"path": door.rows}),
    Call("read_media", "image", "path", ("picture",), lambda door: {"path": door.picture}),
    Call("read_media", "image", "paths", ("picture",), lambda door: {"paths": [door.picture]}),
    Call("read_media", "preview", "path", ("picture",), lambda door: {"path": door.picture}),
)

#: The path arguments with no call, each with its reason.
SKIPPED: dict[tuple[str, str, str], str] = {}
