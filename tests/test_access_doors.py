"""A path in an `excluded` folder of `_access.yaml` answers at every door as a path that does not exist, and no
door changes a page in an `excluded` or `readonly` folder. The owner is the caller: no caller may do more.

The twins have the same `_access.yaml` and the same folders. Twin A holds the excluded pages and twin B does not.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
from collections.abc import Iterable, Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_face_operations as face_tests
from _vault_backend import backend_writer
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from access_door_calls import (
    CALLS,
    CLOSED,
    OPEN_KINDS,
    PLACES,
    SECRET,
    SKIPPED,
    TITLE,
    Call,
    Door,
    creations,
    declared,
    page_id,
    pages,
)
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from test_derived_identifier_egress import (
    _COMMANDS,
    KB,
    NOTES,
    _call,
    _filler,
    _materialize,
    _page,
    _principal,
)
from test_upload_endpoint import _client

from evermatter import (
    adoption_run,
    artifact_recovery,
    commands,
    deferred_index,
    delete_directory,
    epistemic_graph,
    face_groups,
    face_models,
    face_naming,
    find,
    graph_sync,
    lexstore,
    originals,
    page_ids,
    preserve,
    public_surface,
    public_tools,
    records,
    semantic_writes,
    title_occupancy,
    writer_lease,
)
from evermatter.collection_store import preview
from evermatter.domain_packs import source as pack_source
from evermatter.domain_packs.errors import PackError
from evermatter.governance import egress
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.structured_collections import CollectionError
from evermatter.vault import WikilinkResolver, unique_path
from evermatter.vault_store import mode, read, relationships, write

HIDDEN = f"{NOTES}/Closed/hidden.md"
SOURCE = f"{KB}/Sources/Articles/Closed/hidden.md"
OUTSIDE = "Outside/hidden.md"
DEEP = f"{NOTES}/Closed/sub/deep.md"
FROZEN = f"{NOTES}/Frozen/deep/still.md"
OPEN = f"{NOTES}/lonely.md"
LOG = f"{KB}/log.md"
ID = "6f1f3a52-3c55-4d0b-9a53-0c4f6b0f7a11"
RULES = "excluded:\n  - Notes/Closed\n  - Sources/Articles/Closed\n  - Outside\n  - Records/Closed\nreadonly:\n  - Notes/Frozen\n"

EXCLUDED = {
    HIDDEN: _page("Hidden", f"{SECRET}\n\n- [fact] {SECRET} ^u1", type="insight", exomem_id=ID),
    SOURCE: _page("Hidden Source", SECRET, type="source", source_type="article"),
    OUTSIDE: _page("Hidden Outside", SECRET, type="insight"),
    DEEP: _page("Hidden Deep", SECRET, type="insight"),
}
#: The excluded folders that both twins have. The folder of `DEEP` is one that only twin A has.
FOLDERS = tuple(Path(rel).parent.as_posix() for rel in (HIDDEN, SOURCE, OUTSIDE))
#: Other spellings that lead to the hidden page: through a parent folder, without the root, by its id, by a link.
LINKED = f"{NOTES}/link/hidden.md"
#: A link that lies in the excluded folder of twin A and leads to an open page.
ALIAS = f"{NOTES}/Closed/alias.md"
SPELLINGS = (HIDDEN, f"{NOTES}/x/../Closed/hidden.md", "Notes/Closed/hidden", f"evermatter://memory/{ID}", LINKED)
_RUN_VALUES = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|\b[0-9a-f]{12,}\b|(?:\d\d:){2}[.\d]+|\b\d{10}\.\d+|\badr-\d{8}-[0-9a-f]{8}\b"
                         r'|"freshness_key": "[^"]*"|"serialized_chars": \d+'  # The length counts the digits of the key.
                         r'|"index_generation": \d+')
#: How far the page file is behind the store. It tells the time since the save, and nothing of a page.
_FILE_LAG = re.compile(r'"projection": \{"age_seconds": [^}]*\}, ')
#: The short id of a page. Two vaults give a new page two ids, so an answer is searched for a closed page's own id first.
_SHORT_ID = re.compile(r"\b[a-z2-7]{7}\.[a-z2-7]{4}\b")


#: The open collection that both twins have, so that both vaults have a collection store where one holds a closed collection.
SHELF = f"{KB}/Records/Open/shelf/_collection.md"
_SHELF_TEXT = pages("records", "shelf")[PLACES["records"].format("shelf")].replace(TITLE.encode(), b"Open")


def _build(root: Path, pages: dict[str, str], rules: str = "") -> Path:
    """A vault with `RULES`; `rules` are further lines of its `readonly` list. Its collections are made before the rules hold."""
    made = {rel: text.encode() for rel, text in pages.items() if rel.endswith("/_collection.md")}
    pages = {rel: text for rel, text in pages.items() if not rel.endswith("/_collection.md")}
    files = {
        **_filler(), f"{KB}/_access.yaml": RULES + rules, FROZEN: _page("Still", "Frozen words.", type="insight"),
        f"{KB}/_trash/t/lonely.md": _page("Thrown away", "Old words.", type="insight"), LOG: "# Activity\n",
        **{f"{folder}/.keep": "" for folder in FOLDERS}, **pages,
    }
    _materialize(root, files, "external")
    (root / KB / "_access.yaml").unlink()
    _make(root, creations(root, {SHELF: _SHELF_TEXT} | made))
    if not mode.store_mode_for_reads(root):  # The log tells what was made before the folder was closed, as it should.
        (root / LOG).write_text(files[LOG], encoding="utf-8")
    (root / KB / "_access.yaml").write_text(files[f"{KB}/_access.yaml"], encoding="utf-8")
    _regraph(root)
    return root


def _regraph(vault: Path) -> None:
    """The graph under the rules that hold now. A store derives it by itself."""
    find.clear_cache()
    if mode.store_mode_for_reads(vault):
        return
    graph_sync.await_active_rebuild(vault)  # The write of a collection starts a rebuild of its own.
    with library_scope():
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()


def _make(vault: Path, calls: Iterable[tuple[str, dict[str, Any]]]) -> None:
    for command, arguments in calls:
        if arguments.get("action") == "create" and mode.store_mode_for_reads(vault):
            # No service runs here, so the store's own writer makes the collection.
            with backend_writer(vault), library_scope():
                preview.bound_writer(vault).create_collection(
                    arguments["manifest_path"], arguments["manifest_text"], why=arguments["why"], scaffold=False)
            continue
        assert "__error__" not in (answer := _owner(vault, command, arguments)), (command, arguments, answer)
        if not mode.store_mode_for_reads(vault):
            graph_sync.await_active_rebuild(vault)  # Writes close together outrun the rebuild that each one starts.


def _ask(vault: Path, principal: RequestPrincipal, command: str, arguments: dict[str, Any]) -> Any:
    """The answer, or the refusal: `_call` leaves an empty message for an error that keeps its reason in fields."""
    refused: list[Any] = []

    def invoke(*args: Any, **kwargs: Any) -> Any:
        try:
            return invoke_command(*args, **kwargs)
        except Exception as error:
            refused.append(error.as_dict() if hasattr(error, "as_dict") else "")
            raise

    # `_call` binds the writer for a write alone, and a collection of the store is read through it too.
    unbound = commands.invocation_is_read_only(_COMMANDS[command], arguments)
    with pytest.MonkeyPatch.context() as patch, backend_writer(vault) if unbound else nullcontext():
        invoke_command = writer_lease.invoke_command
        patch.setattr(writer_lease, "invoke_command", invoke)
        answer = _call(vault, principal, command, **arguments)
    if refused and not answer.get("message"):
        answer["message"] = json.dumps(refused[-1], sort_keys=True, default=str).replace(str(vault), "<vault>")
    return answer


def _owner(vault: Path, command: str, arguments: dict[str, Any]) -> Any:
    return _ask(vault, owner_principal(surface="mcp"), command, arguments)


def _edits(path: str, text: str) -> Iterator[tuple[str, dict[str, Any]]]:
    replace = {"kind": "replace_string", "old_string": text, "new_string": "x"}
    for operation in (
        replace,
        {"kind": "batch_replace", "edits": [{"old_string": text, "new_string": "x"}]},
        {"kind": "patch_frontmatter", "field": "status", "value": "active"}, {"kind": "replace_tags", "tags": ["a"]},
    ):
        yield "edit_memory", {"path": path, "why": "w", "operation": operation}
    yield "observe_memory", {"path": path, "operation": "add", "category": "fact", "content": "new"}
    yield "replace_memory", {
        "old_path": path, "content": "# Fresh page\n\n- [fact] Words.", "title": "Fresh page", "reason": "r",
        "relation_disposition": "reviewed_none", "relation_review_reason": "none",
    }


def _file(operation: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return "manage_memory_file", {"operation": operation, **arguments}


def _changes(path: str, text: str = SECRET) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every call that writes, moves, deletes or overwrites `path`."""
    yield from _edits(path, text)
    yield _file("create", path=path, content="# X\n\nx", overwrite=True)
    yield _file("append", path=path, content="x")
    yield _file("move", old_path=path, new_path=f"{NOTES}/moved.md")
    yield _file("move", old_path=OPEN, new_path=path)
    yield _file("delete", path=path, confirm=True)
    yield _file("delete", path=Path(path).parent.as_posix(), confirm=True, recursive=True)
    yield _file("recover", trash_path=f"{KB}/_trash/t/lonely.md", restore_path=path)


def _doors(path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every call that takes `path`: the reads and the previews, then the calls that would change it."""
    yield "read_memory", {"path": path}
    yield "browse_memory", {"path": path}
    if path != ALIAS:
        yield "approve_procedure", {"action": "revoke", "ref": path}
    yield "maintain_memory", {"mode": "curation", "curation_action": "work-item", "paths": [path]}
    yield "maintain_memory", {"mode": "curation", "curation_action": "relocate", "pages": [path], "folder": "Notes/Other"}
    preview = {"kind": "replace_string", "old_string": SECRET, "new_string": "x", "validate_only": True}
    yield "edit_memory", {"path": path, "why": "w", "operation": preview}
    for kind, args in {
        "edit": {"path": path, "why": "w", "operation": {
            "kind": "replace_string", "old_string": SECRET, "new_string": "x", "expected_hash": "0" * 64,
            "relation_disposition": "reviewed_none", "relation_review_reason": "none"}},
        "move": {"old_path": OPEN, "new_path": path},
    }.items():
        if path == ALIAS:  # The refusal shows a path that is a link as `[withheld]`, and an absent path as sent.
            continue
        yield "maintain_memory", {"mode": "curation", "curation_action": "propose", "plan": {
            "version": 1, "title": "Plan", "steps": [{"step_id": "s1", "kind": kind, "args": args}]}}
    yield _file("move", old_path=path, new_path=f"{NOTES}/moved.md", validate_only=True)
    yield _file("move", old_path=OPEN, new_path=path, validate_only=True)
    yield _file("delete", path=path)
    yield _file("delete", path=f"{path}/", confirm=True, recursive=True)
    yield _file("propose-reclassification", path=path, source_kind="paper")
    yield _file("reclassify", path=path, source_kind="paper", reason="r")
    yield _file("revert-reclassification", path=path, reason="r")
    yield _file("classify", path=path, sensitivity=[], reason="r")
    if path not in (LINKED, ALIAS):  # An import report leaves out the row of a link that leads to an excluded page.
        yield "adopt_vault", {"mode": "copy-as-sources", "selected_paths": [path]}
        yield "adopt_vault", {"mode": "compile-selected", "selected_paths": [path]}
    yield from _changes(path)


def _folder_doors(folder: str) -> Iterator[tuple[str, dict[str, Any]]]:
    yield "browse_memory", {"path": folder}
    yield _file("delete", path=folder)
    yield _file("delete", path=folder, confirm=True)
    yield _file("delete", path=folder, confirm=True, recursive=True)


def _state(vault: Path, rels: tuple[str, ...]) -> dict[str, tuple[bytes | None, bytes | None]]:
    """The bytes that the vault serves for each page, and the bytes of its file."""
    with read.request_snapshot(vault):
        return {rel: (
            _served(vault, rel) if rel.startswith(KB) and rel.endswith(".md") else None,
            (vault / rel).read_bytes() if (vault / rel).is_file() else None,
        ) for rel in rels}


def _served(vault: Path, rel: str) -> bytes | None:
    """The bytes of a page in the store; None for a vault of files, and for a collection, which the store keeps as rows."""
    if not mode.store_mode_for_reads(vault):
        return None
    with read.snapshot(vault) as view:
        page = view.page(rel)
    return page.body if page else None


def _logged(vault: Path) -> str:
    return (_served(vault, LOG) or (vault / LOG).read_bytes()).decode()


@pytest.mark.timeout(900)
def test_an_excluded_page_answers_as_an_absent_one_and_never_changes(tmp_path: Path) -> None:
    with_page, without = _build(tmp_path / "A" / "vault", EXCLUDED), _build(tmp_path / "B" / "vault", {})
    watched = (*EXCLUDED, OPEN)
    before = {vault: _state(vault, watched) for vault in (with_page, without)}
    faults = []
    short_id = page_ids.id_head(ID, "")
    calls = {path: list(_doors(path)) for path in (SOURCE, OUTSIDE, *SPELLINGS, ALIAS)}
    calls[DEEP] = list(_folder_doors(Path(DEEP).parent.as_posix()))
    calls = {path: calls[path] for path in (DEEP, *(path for path in calls if path != DEEP))}
    for path, doors in {short_id: [("read_memory", {"path": short_id}), *_edits(short_id, SECRET)], **calls}.items():
        if path == LINKED:  # Last: a vault of files that holds a link refuses most writes.
            for vault in before:
                (vault / NOTES / "link").symlink_to("Closed", target_is_directory=True)
            (with_page / ALIAS).symlink_to("../lonely.md")
        for command, arguments in doors:
            present, absent = (
                _RUN_VALUES.sub("#", json.dumps(_owner(vault, command, arguments), sort_keys=True)) for vault in (with_page, without)
            )
            if present != absent or SECRET in present.replace(json.dumps(arguments), ""):
                at = max(0, len(os.path.commonprefix((present, absent))) - 100)
                faults.append((command, arguments, present[at : at + 400], absent[at : at + 400]))
            changed = [vault.parent.name for vault, state in before.items() if _state(vault, watched) != state]
            assert not changed, (command, arguments, present[:400], changed)
    assert not faults, "\n".join(map(str, faults))


def test_a_read_only_page_is_read_and_never_changed(tmp_path: Path) -> None:
    vault = _build(tmp_path / "vault", {})
    before = _state(vault, (FROZEN, OPEN))
    for command, arguments in _changes(FROZEN, "Frozen"):
        answer = _owner(vault, command, arguments)
        assert re.search("readonly|protects a path inside", json.dumps(answer)), (command, arguments, answer)
        assert _state(vault, (FROZEN, OPEN)) == before, (command, arguments)
    assert "Frozen words." in json.dumps(_owner(vault, "read_memory", {"path": FROZEN}))
    (vault / NOTES / "link").symlink_to("Frozen/deep", target_is_directory=True)
    for command, arguments in _changes(f"{NOTES}/link/still.md", "Frozen"):
        answer = _owner(vault, command, arguments)
        assert _state(vault, (FROZEN,)) == {FROZEN: before[FROZEN]}, (command, arguments, answer)


def test_a_folder_that_holds_a_protected_folder_is_not_deleted(tmp_path: Path) -> None:
    """The refusal is the same whether the excluded folder holds a page, so it tells nothing about it."""
    vaults = _build(tmp_path / "A" / "vault", EXCLUDED), _build(tmp_path / "B" / "vault", {})
    before = _state(vaults[0], (*EXCLUDED, FROZEN))
    answers = [_owner(vault, *_file("delete", path=NOTES, confirm=True, recursive=True, force_orphan=True)) for vault in vaults]
    assert "READONLY_PROTECTED" in answers[0]["message"] and answers[0] == answers[1]
    # A folder that is protected itself has no other files to delete one by one.
    folder = _owner(vaults[0], *_file("delete", path=str(Path(FROZEN).parent), confirm=True, recursive=True, force_orphan=True))
    assert "READONLY_PROTECTED: path is in a `readonly` tree" in folder["message"]
    assert _state(vaults[0], (*EXCLUDED, FROZEN)) == before


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # A store keeps one spelling of a name.
def test_two_spellings_of_an_excluded_name_answer_as_an_absent_page(tmp_path: Path) -> None:
    """Both spellings of one name are on disk, which every door refuses as ambiguous for an open page."""
    vaults = _build(tmp_path / "A" / "vault", {}), _build(tmp_path / "B" / "vault", {})
    composed, decomposed = f"{NOTES}/Closed/caf\u00e9.md", f"{NOTES}/Closed/cafe\u0301.md"
    for path in (composed, decomposed):
        (vaults[0] / path).write_text(_page("Hidden", SECRET, type="insight"), encoding="utf-8")
    for command, arguments in _changes(composed):
        present, absent = (_RUN_VALUES.sub("#", json.dumps(_owner(vault, command, arguments), sort_keys=True)) for vault in vaults)
        assert present == absent, (command, arguments)
    assert all((vaults[0] / path).is_file() for path in (composed, decomposed))


def test_a_source_does_not_tell_whether_its_protected_destination_is_taken(tmp_path: Path) -> None:
    """The undo of a correction and the preview of one name a protected destination; twin A has a page there."""
    kept, taken, papers = (f"{KB}/Sources/{folder}/kept.md" for folder in ("Articles", "Articles/Closed", "Papers"))
    page = _page("Kept", "Words.", type="source", source_type="article", moved_from=[{"path": taken, "kind": "article", "domain": None}])
    occupied = {path: _page("Taken", SECRET, type="source") for path in (taken, papers)}
    vaults = [
        _build(tmp_path / name / "vault", {kept: page, **pages}, "  - Sources/Papers\n") for name, pages in (("A", occupied), ("B", {}))]
    for call in (_file("revert-reclassification", path=kept, reason="r"), _file("propose-reclassification", path=kept, source_kind="paper")):
        answers = [json.dumps(_owner(vault, *call)) for vault in vaults]
        assert all("READONLY_PROTECTED" in answer and not re.search("DEST_EXISTS|OCCUPIED", answer) for answer in answers), answers


def test_a_folder_is_not_restored_over_a_protected_place_below_it(tmp_path: Path) -> None:
    upper = f"{NOTES}/Upper"
    vault = _build(tmp_path / "vault", {f"{upper}/a.md": _page("A", "Words.", type="insight")})
    with library_scope(), backend_writer(vault):  # The door's short answer does not name the place in the trash.
        trashed = delete_directory.delete_directory(vault, path=upper, confirm=True, recursive=True).trash_path
    (vault / KB / "_access.yaml").write_text(f"{RULES}  - Notes/Upper/Held\n", encoding="utf-8")
    before = _state(vault, (f"{upper}/a.md",))
    answer = _owner(vault, *_file("recover", trash_path=trashed))
    assert "protects a path inside the restore folder" in json.dumps(answer), answer
    assert _state(vault, (f"{upper}/a.md",)) == before


def test_a_file_does_not_carry_its_protected_companion_page_along(tmp_path: Path) -> None:
    """The rule names the companion page alone, once at the old place and once at the new one."""
    held, free = f"{KB}/Evidence/Held/one.png", f"{KB}/Evidence/Free/two.png"
    files = {path: "bytes" for path in (held, free)} | {
        f"{path}.md": _page("Picture", "Words.", type="evidence", evidence_file=path) for path in (held, free)}
    vault = _build(tmp_path / "vault", files, "  - Evidence/Held/one.png.md\n  - Evidence/Held/new.png.md\n")
    before = _state(vault, tuple(files))
    for old, new in ((held, f"{KB}/Evidence/Free/one.png"), (free, f"{KB}/Evidence/Held/new.png")):
        answer = _owner(vault, *_file("move", old_path=old, new_path=new))
        assert "READONLY_PROTECTED" in json.dumps(answer), answer
        assert _state(vault, tuple(files)) == before


def test_an_excluded_file_is_no_original_no_pack_and_no_receipt(tmp_path: Path) -> None:
    vault = _build(tmp_path / "vault", EXCLUDED)
    (vault / NOTES / "Closed/pack.zip").write_bytes(b"zip")
    fields = {"proof": "link", "remote": "string", "seen": "boolean"}
    manifest = SimpleNamespace(schema=SimpleNamespace(fields={name: SimpleNamespace(type=kind) for name, kind in fields.items()}))

    def refusal(call: Any, name: str) -> str:
        with pytest.raises((PackError, CollectionError)) as caught:
            call(name)
        return f"{caught.value.code} {caught.value}".replace(name, "NAME")

    def pack(name: str) -> None:
        pack_source.open_source(vault, {"zip": f"{NOTES}/Closed/{name}"}, surface=pack_source.REMOTE)

    def delivery(name: str) -> None:
        records._validate_artifact_delivery(vault, manifest, {}, {
            "evidence_page": f"{NOTES}/Closed/{name}", "link_field": "proof", "reported_remote_ref": "ref",
            "reported_remote_field": "remote", "verified_remote_field": "seen"})

    with library_scope():
        assert not originals.caller_may_see(vault, HIDDEN) and originals.caller_may_see(vault, OPEN)
        assert refusal(pack, "pack.zip") == refusal(pack, "none.zip")
        assert refusal(delivery, "hidden.md") == refusal(delivery, "none.md")


def _answer(vault: Path, call: Call, arguments: dict[str, Any]) -> str:
    return json.dumps(_owner(vault, call.command, arguments), sort_keys=True)


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The registry is the same on both.
def test_every_declared_path_argument_has_a_call_or_a_reason() -> None:
    called = {(call.command, call.action, call.argument, call.preview) for call in CALLS}
    skipped = {(*door, False) for door in SKIPPED}
    assert called | skipped == declared() and not called & skipped


@pytest.mark.timeout(900)
@pytest.mark.parametrize("command", sorted({call.command for call in CALLS}))
def test_every_path_argument_of_a_command_answers_a_closed_place_as_an_absent_one(tmp_path: Path, command: str) -> None:
    """The same calls find the place when the rules are gone, so no refusal here comes from a wrong argument."""
    calls = [call for call in CALLS if call.command == command]
    files: dict[bool, dict[str, bytes]] = {True: {}, False: {}}
    for call in calls:
        for kind in call.needs:
            files[kind not in OPEN_KINDS].update(pages(kind, call.fixture_name))
    with_pages, without = tmp_path / "A" / "vault", tmp_path / "B" / "vault"
    for vault, held in ((with_pages, files[True] | files[False]), (without, files[False])):
        for rel, body in held.items():
            if not rel.endswith("/_collection.md"):
                (vault / rel).parent.mkdir(parents=True, exist_ok=True)
                (vault / rel).write_bytes(body)
        keep = {f"{folder}/.keep": "" for folder in {str(Path(place).parents[1]) for place in PLACES.values()}}
        keep = {rel: text for rel, text in keep.items() if "Closed" in rel} | {LOG: "# Activity\n"}
        _materialize(vault, _filler() | keep, "external")
        _make(vault, creations(vault, held | {SHELF: _SHELF_TEXT}))
        _regraph(vault)
    doors = {call: Door(with_pages, call.fixture_name, _owner) for call in calls}
    arguments = {call: call.arguments(door) for call, door in doors.items()}
    observation = None
    if command == "observe_memory":
        door = next(door for call, door in doors.items() if call.name == "remove-path")
        answer = door.ask("read_memory", path=door.note, units=True)
        observation = (door.note, answer["units"][0]["id"])
    _make(without, [("process_media", {"operation": "process", "paths": [doors[call].seen]}) for call in calls if "seen" in call.needs])
    rules = "excluded:\n" + "".join(f"  - {folder}\n" for folder in CLOSED)
    for vault in (with_pages, without):
        (vault / KB / "_access.yaml").write_text(rules, encoding="utf-8")
    watched = tuple(files[True] | (files[False] if command == "observe_memory" else {}))
    before = _state(with_pages, watched)
    absent_before = _state(without, watched) if command == "observe_memory" else None
    logged = {vault: _logged(vault) for vault in (with_pages, without)}
    faults, closed = [], {}
    for call in calls:
        present, absent = (_answer(vault, call, arguments[call]) for vault in (with_pages, without))
        told = present.replace(json.dumps(arguments[call]), "")
        ids = {page_id(PLACES[kind].format(call.fixture_name)) for kind in call.needs if kind not in OPEN_KINDS}
        named = any(ident in told and ident not in json.dumps(arguments[call]) for ident in ids)
        if _RUN_VALUES.sub("#", present) != _RUN_VALUES.sub("#", absent) or SECRET in told or TITLE in told or named:
            faults.append((call.name, arguments[call], "present:", present[:600], "absent:", absent[:600]))
        assert _state(with_pages, watched) == before, (call.name, present[:600])
        if absent_before is not None:
            assert _state(without, watched) == absent_before, (call.name, absent[:600])
        closed[call] = present
    if observation is not None:
        faults.extend(_observation_wire_faults((with_pages, without), *observation))
        assert _state(with_pages, watched) == before
        assert _state(without, watched) == absent_before
    written = [_RUN_VALUES.sub("#", _logged(vault).removeprefix(logged[vault])) for vault in (with_pages, without)]
    if written[0] != written[1]:
        faults.append(("the log", written[0][:1500], written[1][:1500]))
    (with_pages / KB / "_access.yaml").unlink()
    for call in calls:
        answer = _answer(with_pages, call, arguments[call])
        if call.store_only and call.store_only in answer and not mode.store_mode_for_reads(with_pages):
            continue
        if ('"__error__"' in answer and not (call.late and call.late in answer)) or answer == closed[call]:
            faults.append((call.name, "OPEN", answer[:600]))
    assert not faults, "\n\n".join(map(str, faults))


#: A closed page with a title, a former path and an id, and a closed page that shares its title with an open one.
FORMER, SHARED = f"{NOTES}/before.md", f"{TITLE} Shared"
NAMED = {
    f"{NOTES}/Closed/tide.md": _page(
        f"{TITLE} Tide", f"{SECRET}\n\n- [fact] {SECRET} ^u1", type="insight", exomem_id=ID, moved_from=[{"path": FORMER}]),
    f"{NOTES}/Closed/other.md": _page(SHARED, SECRET, type="insight"),
    **{rel: data.decode() for rel, data in pages("records", "ledger").items() if data},
}
NAMES = (f"{TITLE} Tide", "tide", FORMER, "before", f"evermatter://memory/{ID}", page_ids.id_head(ID, ""), SHARED, f"{TITLE} ledger")


def test_the_path_that_a_closed_page_left_is_free(tmp_path: Path) -> None:
    """A page that is gone reserves no path, so a refusal or a number behind the new name would tell of a closed one."""
    mine = {f"{NOTES}/mine.md": "# Mine\n\nOpen words.\n"}
    vaults = _twins(tmp_path, RULES, NAMED, mine)
    for vault in vaults:
        with request_scope(owner_principal(surface="mcp")):
            assert unique_path(vault / NOTES, "before", vault_root=vault).name == "before.md"
    assert not (faults := _told(vaults, [
        ("manage_memory_file", {"operation": "move", "old_path": f"{NOTES}/mine.md", "new_path": FORMER, "validate_only": True}),
        ("manage_memory_file", {"operation": "create", "path": FORMER, "content": "# New\n\nOpen words.\n"}),
    ])), "\n\n".join(faults)
    assert "Open words." in json.dumps(_owner(vaults[0], "read_memory", {"path": FORMER}))


def _name_reads(name: str) -> Iterator[tuple[str, dict[str, Any]]]:
    for command, field, rest in (
        ("read_memory", "path", {}), ("read_guarded_note", "path", {}), ("ask_memory", "relation_of", {"query": "words"}),
        ("review_memory", "path", {"mode": "evolution"}), ("review_memory", "path", {"mode": "provenance"}),
        ("connect_memory", "path", {"operation": "graph-context"}), ("connect_memory", "path", {"operation": "context"}),
        ("connect_memory", "path", {"operation": "suggest-links"}), ("connect_memory", "path", {"operation": "suggest-relations"}),
        ("connect_memory", "path", {"operation": "inbound-links"}), ("connect_memory", "target", {"operation": "inbound-links"}),
        ("query_dataset", "path", {}), ("maintain_memory", "refs", {"mode": "curation", "curation_action": "work-item"}),
        ("compile_source", "sources", {}), ("review_memory", "sources", {"mode": "compilation"}),
        ("record_memory", "collection", {"action": "inspect"}), ("record_memory", "collection", {"action": "query"}),
        ("transfer_artifact", "artifact", {"operation": "download"}),
    ):
        yield command, {field: [name] if field in ("sources", "refs") else name, **rest}


def _name_doors(name: str, number: int) -> Iterator[tuple[str, dict[str, Any]]]:
    """Calls that would change a page by its name, then writes whose text, sources and title use the name."""
    yield from _edits(name, SECRET)
    reviewed = {"relation_disposition": "reviewed_none", "relation_review_reason": "none"}
    text = f"# Fresh {number}\n\n- [fact] Words about [[{name}]].\n"
    yield "remember", {"title": f"Fresh {number}", "content": text, "sources": [name], **reviewed}
    yield "observe_memory", {
        "path": OPEN, "operation": "add", "category": "claim", "kind": "claim", "content": f"Point {number}.",
        "relations": [{"kind": "supports", "target": f"[[{name}]]"}], **reviewed}
    yield "edit_memory", {"path": OPEN, "why": "w", "operation": {
        "kind": "edit_section", "heading": "Lonely", "new_string": f"See [[{name}]].", **reviewed}}
    yield "remember", {"title": name, "content": "# T\n\n- [fact] Words.\n", **reviewed}
    yield "connect_memory", {
        "operation": "create-entity", "entity_type": "concept", "name": name, "summary": "Words.", "connections": [f"[[{name}]]"]}


@pytest.mark.timeout(900)
def test_the_name_of_an_excluded_page_leads_nowhere(tmp_path: Path) -> None:
    """By title, file name, former path or id. The open page that shares a title with a closed one is still found."""
    shared = {f"{NOTES}/shared.md": _page(SHARED, "Open words.", type="insight")}
    vaults = _build(tmp_path / "A" / "vault", shared | NAMED), _build(tmp_path / "B" / "vault", shared)
    before, faults = _state(vaults[0], tuple(NAMED)), []
    for name in NAMES:  # Before the writes, which make open pages with these titles.
        faults += _told(vaults, _name_reads(name)) + _told(vaults, _name_reads(name), "external")
    for number, name in enumerate(NAMES):
        faults += _told(vaults, _name_doors(name, number))
        assert _state(vaults[0], tuple(NAMED)) == before, name
    assert "Open words." in json.dumps(_owner(vaults[0], "read_memory", {"path": f"{NOTES}/shared.md"}))
    assert not faults, "\n\n".join(faults)
    listed = [json.dumps(_owner(vault, "browse_memory", {"path": KB, "mode": "list", "recursive": True})) for vault in vaults]
    pages_of = [sorted(set(re.findall(rf'{KB}/[^"]+?\.md', answer))) for answer in listed]
    assert pages_of[0] == pages_of[1]
    for rel in pages_of[0]:
        texts = [_scrubbed(json.dumps(_owner(vault, "read_memory", {"path": rel}), sort_keys=True)) for vault in vaults]
        parted = difflib.unified_diff(*(text.split("\\n") for text in texts), lineterm="", n=0)
        assert texts[0] == texts[1], "\n".join((rel, *parted))


def _twins(tmp_path: Path, rules: str, closed: dict[str, str], both: dict[str, str] | None = None) -> tuple[Path, Path]:
    """Two vaults with the same `_access.yaml`, of which the first holds the `closed` pages."""
    kept = {f"{Path(rel).parent.as_posix()}/.keep": "" for rel in closed} | {f"{KB}/_access.yaml": rules} | (both or {})
    return _build(tmp_path / "A" / "vault", kept | closed), _build(tmp_path / "B" / "vault", kept)


def _scrubbed(answer: str) -> str:
    return _SHORT_ID.sub("#", _RUN_VALUES.sub("#", _FILE_LAG.sub("", answer)))


def _from_the_difference(answer: str, other: str) -> str:
    """A part of `answer` that starts shortly before the first place where the two answers part."""
    answer, other = _scrubbed(answer), _scrubbed(other)
    first = next((at for at, (one, two) in enumerate(zip(answer, other, strict=False)) if one != two), min(len(answer), len(other)))
    return answer[max(0, first - 150):first + 450]


def _told(vaults: tuple[Path, Path], calls: Iterable[tuple[str, dict[str, Any]]], caller: str = "") -> list[str]:
    """The calls that tell the two vaults apart, or that show a closed page in the first. `caller` is an audience, else the owner."""
    faults = []
    principal = _principal(caller) if caller else owner_principal(surface="mcp")
    for command, arguments in calls:
        present, absent = (json.dumps(_ask(vault, principal, command, arguments), sort_keys=True) for vault in vaults)
        told, sent = present.replace(json.dumps(arguments), ""), json.dumps(arguments)
        named = any(ident in told and ident not in sent for ident in (ID, page_ids.id_head(ID, "")))
        if _scrubbed(present) != _scrubbed(absent) or SECRET in told or named:
            faults.append(f"{command} {arguments}\n  present: {_from_the_difference(present, absent)}\n  absent: {_from_the_difference(absent, present)}")
    return faults


def _observation_wire_faults(
    vaults: tuple[Path, Path], note: str, observation: str,
) -> list[tuple[str, bool, str, str]]:
    """Ask the public actions, including those that share the same command operation."""
    actions = {
        "remove_observation": {"observation": observation},
        "edit_observation": {"observation": observation, "text": "Changed words."},
        "assess_observation": {"unit": "u1", "kind": "claim", "check_by": "2026-03-01"},
        "link_observation": {"unit": "u1", "kind": "claim", "links": [{"relation": "supports", "page": "#u2"}]},
    }
    schema = public_tools.EditNote.model_json_schema()["properties"]["action"]
    assert actions.keys() == {action for action in schema["enum"] if action.endswith("_observation")}
    # Listed no more, and still accepted, so its refusals keep the same rule.
    actions["supersede_observation"] = {"unit": "u1", "text": "Newer words."}

    surface = public_surface.public_surface()
    faults = []
    for action, fields in actions.items():
        for previewing in (True, False):
            arguments = {
                "note": note, "why": "Review the line.", "action": action, "preview": previewing,
                "unlinked_reason": "The page stands alone.", **fields,
            }
            command, leaf = surface.resolve(
                "edit_note", arguments, commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset(),
            )
            assert command.name == "observe_memory"
            replies = [_owner(vault, command.name, leaf) for vault in vaults]
            present, absent = (json.dumps(reply, sort_keys=True) for reply in replies)
            if _scrubbed(present) != _scrubbed(absent) or SECRET in present or page_id(note) in present:
                faults.append((action, previewing, _from_the_difference(present, absent),
                               _from_the_difference(absent, present)))
    return faults


@pytest.mark.parametrize("vault_backend", ["store"], indirect=True)
def test_a_removal_preview_tells_nothing_about_a_relationship_from_a_closed_page(tmp_path: Path) -> None:
    note = f"{NOTES}/tide.md"
    guide = f"{NOTES}/guide.md"
    link = f"- [fact] See [[{note.removesuffix('.md')}#^u1]]. ^u1"
    both = {
        note: _page("Tide", "- [fact] Open words. ^u1", type="insight", exomem_id=page_id(note)),
        guide: _page("Guide", link, type="insight", exomem_id=page_id(guide)),
    }
    hidden = _page("Hidden", link, type="insight", exomem_id=ID)
    vaults = _twins(tmp_path, "readonly: []\n", {HIDDEN: hidden}, both)
    open_source = relationships.UnitIdentity("open-source", guide, "u1", f"exomem://memory/{page_id(guide)}")
    closed_source = relationships.UnitIdentity("closed-source", HIDDEN, "u1", f"exomem://memory/{ID}")
    target = relationships.UnitIdentity("open-unit", note, "u1", f"exomem://memory/{page_id(note)}")
    for vault in vaults:
        sources = (open_source, closed_source) if vault == vaults[0] else (open_source,)
        with backend_writer(vault), library_scope():
            write.commit(preview.bound_writer(vault), write.StoreChange(
                write.Origin.GOVERNED, "Record the relationships.",
                relationship_change=relationships.Change(
                    actor="owner", identities=(*sources, target),
                    added=tuple(relationships.Relationship(
                        source.id, source.id, "supports", target_unit_id=target.id,
                    ) for source in sources),
                ),
            ))
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    arguments = {"operation": "remove", "path": note, "unit_ref": f"exomem://memory/{page_id(note)}#u1"}
    watched = (note, guide, HIDDEN, LOG)
    before = [_state(vault, watched) for vault in vaults]
    answers = [_owner(vault, "observe_memory", {**arguments, "validate_only": True}) for vault in vaults]
    assert all(answer.get("mutated") is False for answer in answers), answers
    assert [_state(vault, watched) for vault in vaults] == before
    tokens = [answer["semantic"]["transition_token"] for answer in answers]
    digests = [semantic_writes._decode_existing_transition_token(token).get("relationship_digest") for token in tokens]
    assert digests[1] and digests[0] == digests[1]

    for vault, token, state in zip(vaults, tokens, before, strict=True):
        answer = _owner(vault, "observe_memory", {**arguments, "transition_token": token, "response_detail": "legacy"})
        assert "__error__" not in answer, answer
        assert answer.get("links_broken") == ["Guide"] and answer.get("links_broken_count") == 1, answer
        after = _state(vault, (note, guide, HIDDEN))
        assert after[note][0] is not None and b"Open words." not in after[note][0]
        assert all(after[path] == state[path] for path in (guide, HIDDEN))
        with read.snapshot(vault) as snapshot:
            assert not relationships.active_incident_ids(snapshot.connection, target.id)


def _reads(path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    yield "read_memory", {"path": path}
    yield "read_guarded_note", {"path": path}
    yield "query_dataset", {"path": path}
    yield from (("read_media", {"media": media, "path": path}) for media in ("preview", "image", "video", "audio"))
    yield "transfer_artifact", {"operation": "download", "artifact": path}


def test_a_rule_that_names_one_file_holds_for_every_spelling_of_its_name(tmp_path: Path) -> None:
    """An accent is one character or two and a letter may be full-width: a door finds the same file under each."""
    folder = f"{NOTES}/Named"
    on_disk = {f"{folder}/{name}": _page(TITLE, SECRET, type="insight") for name in ("cafe\u0301.md", "tide.md")}
    on_disk[f"{folder}/table.csv"] = f"name,count\n{SECRET},3\n"
    rules = "excluded:\n  - Notes/Named/caf\u00e9.md\n  - Notes/Named/tide.md\n  - Notes/Named/\uff54able.csv\n"
    vaults = _twins(tmp_path, rules, on_disk)
    before, faults = _state(vaults[0], tuple(on_disk)), []
    for name in ("caf\u00e9.md", "cafe\u0301.md", "\uff43afe\u0301.md", "\uff54ide.md", "\uff54able.csv"):
        faults += _told(vaults, (*_reads(f"{folder}/{name}"), *_changes(f"{folder}/{name}")))
        assert _state(vaults[0], tuple(on_disk)) == before, ascii(name)
    assert not faults, "\n\n".join(faults)
    (vaults[0] / KB / "_access.yaml").unlink()
    found = (("read_memory", "tide.md"), ("query_dataset", "table.csv")) if mode.store_mode_for_reads(vaults[0]) else (
        ("read_memory", "caf\u00e9.md"), ("read_memory", "\uff54ide.md"), ("query_dataset", "\uff54able.csv"))
    for command, name in found:
        assert SECRET in json.dumps(_owner(vaults[0], command, {"path": f"{folder}/{name}"})), ascii(name)


def test_the_functions_behind_the_doors_answer_a_closed_place_as_an_absent_one(tmp_path: Path) -> None:
    """More than one door calls each of them, so each holds the rules itself."""
    stored = pages("rows", "Check")
    [path, record] = stored
    plain = f"{NOTES}/Closed/plain.md"  # In the store, a page without links or units is admitted by its stored facts.
    digest = hashlib.sha256(stored[path]).hexdigest()
    calls = {
        "released": lambda vault: sorted(egress.full_release_among(vault, [plain, record])),
        "original": lambda vault: originals.resolve_original_path(vault, path)[1],
        "original name": lambda vault: originals.resolve_original_relative(vault, path),
        "record": lambda vault: artifact_recovery._companion(vault, path)[0],
        "stored": lambda vault: preserve.stored_artifact(
            vault, scope="Closed", category="Check", filename="rows.csv", sha256=digest) is not None,
        "taken": lambda vault: getattr(preserve.taken_name_refusal(vault, vault / path), "code", None),
        "admitted": lambda vault: preserve.admit_destination(vault, vault / path),
    }

    def answers(vault: Path) -> dict[str, str]:
        found = {}
        with request_scope(owner_principal(surface="mcp")), read.request_snapshot(vault):
            for name, call in calls.items():
                try:
                    found[name] = repr(call(vault))
                except Exception as error:  # noqa: BLE001 - the refusal is the answer
                    found[name] = f"{getattr(error, 'code', '')} {error}".replace(str(vault), "")
        return found

    archive = f"{NOTES}/Closed/pack.zip"
    skill = f"{NOTES}/Closed/tide/SKILL.md"
    manifests = {rel: data.decode() for rel, data in pages("records", "tide").items()}
    closed = {
        **{rel: data.decode() for rel, data in stored.items()}, **manifests, archive: "pack",
        plain: _page("Plain", SECRET, type="insight"),
        skill: _page("Tide", "Check the tide.", name="tide", description="Check the tide before leaving."),
    }
    ledger = f"{KB}/Records/Open/tide/_collection.md"
    manifest = f"""---
type: collection
title: Tide ledger
exomem_id: {page_id(ledger)}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [day]
  fields:
    day: {{type: date, required: true}}
    count: {{type: integer}}
---
"""
    with_file, without = _twins(tmp_path, "excluded: []\n", closed, {ledger: manifest})
    pack_calls = [
        ("manage_packs", {"action": action, "source": {"zip": archive}})
        for action in ("preview", "install", "upgrade")
    ]
    open_archive = _told((with_file, without), pack_calls)
    assert open_archive, "an open archive must reach the pack reader"
    pack_calls.extend(("manage_packs", {
        "action": "export", "pack": "tide",
        "selection": {"title": "Tide", "version": "1.0.0", "description": "Check the tide.", **selection},
    }) for selection in ({"collections": list(manifests)}, {"skills": [skill]}))
    import_calls = [
        ("record_memory", {"action": "import", "import_request": {"mode": "preview", "source_ref": record, "format": "csv"}}),
        ("record_memory", {"action": "import", "collection": ledger, "import_request": {
            "mode": "start", "source_ref": record, "format": "csv", "mapping": {
                "fields": {"day": "day", "count": "count"},
                "coverage": {"day": {"classification": None}, "count": {"classification": None}},
            },
        }}),
    ]
    seen = answers(with_file)
    assert [name for name, told in answers(without).items() if told == seen[name]] == ["admitted"], seen

    for vault in (with_file, without):
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Evidence/Closed\n  - Notes/Closed\n  - Records/Closed\n", encoding="utf-8")
    watched = (*closed, ledger, LOG)
    before = [_state(vault, watched) for vault in (with_file, without)]
    for command, arguments in import_calls:
        if mode.store_mode_for_reads(with_file):
            answer = _owner(with_file, command, arguments)
            assert "IMPORT_SOURCE_NOT_FOUND" in json.dumps(answer), answer
    faults = _told((with_file, without), [*pack_calls, *import_calls])
    assert not faults, "\n".join(faults)

    bulk = []
    for vault in (with_file, without):
        # The two independently created collections have different container hashes.
        guards = _owner(vault, "record_memory", {"action": "inspect", "collection": ledger})["lifecycle_guards"]
        reply = _owner(vault, "record_memory", {
            "action": "bulk_upsert", "collection": ledger, "why": "Record the count.", "source": record,
            "expected_container_hash": guards["expected_container_hash"],
            "rows": [{"item": {"day": "2026-01-01", "count": 2}}],
        })
        assert not reply["committed"] and reply["rows"][0]["code"] == "SOURCE_NOT_FOUND", reply
        bulk.append(_scrubbed(json.dumps(reply, sort_keys=True)))
    assert bulk[0] == bulk[1]
    assert [_state(vault, watched) for vault in (with_file, without)] == before

    told = answers(with_file)
    assert told == answers(without)
    assert [name for name, answer in told.items() if answer == seen[name]] == []

    (with_file / KB / "_access.yaml").write_text("excluded:\n  - Evidence/Closed/Check/rows.csv.md\n", encoding="utf-8")
    assert answers(with_file)["record"] == told["record"]


def test_a_closed_page_holds_no_name_for_another_page(tmp_path: Path) -> None:
    """The writer's resolver read the vault before the folder was closed, so it still knows the page."""
    closed = f"{NOTES}/Closed/tide.md"
    vault, _ = _twins(tmp_path, "excluded: []\n", {closed: _page(TITLE, SECRET, type="insight")})
    resolver = WikilinkResolver(vault)
    assert title_occupancy.owned_pages(vault)(closed)
    assert title_occupancy.TitleCheck(vault, None, resolver=lambda: resolver, rename=True).name_held("tide.md")

    (vault / KB / "_access.yaml").write_text("excluded:\n  - Notes/Closed\n", encoding="utf-8")

    assert not title_occupancy.owned_pages(vault)(closed)
    assert not title_occupancy.TitleCheck(vault, None, resolver=lambda: resolver, rename=True).name_held("tide.md")


def test_the_index_work_of_a_closed_page_is_that_of_an_absent_one(vault: Path) -> None:
    """The work was queued before the folder was closed."""
    closed, seen = f"{NOTES}/Closed/tide.md", f"{NOTES}/tide.md"
    deferred_index.add_full(vault, [closed, seen])
    assert deferred_index.exact_full_status(vault, closed)["paths"] == [closed]

    (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")

    absent = deferred_index.exact_full_status(vault, f"{NOTES}/Closed/other.md")
    assert deferred_index.exact_full_status(vault, closed) == absent
    assert deferred_index.exact_full_status(vault, seen)["paths"] == [seen]


def test_the_links_to_a_closed_page_are_those_to_an_absent_one(tmp_path: Path) -> None:
    linking = {f"{NOTES}/linking.md": _page(
        "Linking", "See [[tide]], [[Notes/Closed/tide]], [[before]] and [[Notes/before]].", type="insight")}
    vaults = _twins(tmp_path, RULES, NAMED, linking)
    faults = _told(vaults, (
        ("connect_memory", {"operation": "inbound-links", field: name}) for field in ("path", "target")
        for name in (f"{NOTES}/Closed/tide.md", "Notes/Closed/tide", *NAMES)))
    assert not faults, "\n\n".join(faults)
    (vaults[0] / KB / "_access.yaml").unlink()
    found = _owner(vaults[0], "connect_memory", {"operation": "inbound-links", "path": f"{NOTES}/Closed/tide.md"})
    assert found.get("count"), found


@pytest.mark.parametrize("tier", ["excluded", "readonly"])
def test_a_protected_folder_does_not_tell_whether_it_holds_a_name(tmp_path: Path, tier: str) -> None:
    """Every call that files something new names a page or a file that the first vault holds in the folder."""
    reviewed = {"relation_disposition": "reviewed_none", "relation_review_reason": "none"}
    failure = {"note_type": "failure", "severity": "minor", "content": "# X\n\n- [fact] Words.", **reviewed}
    proof = {"scope": "Rental", "category": "Check"}
    taken = {
        f"{NOTES}/Failures/Broken pump.md": _page("Broken pump", SECRET, type="failure"),
        f"{NOTES}/Failures/broken-pump.md": _page("Broken valve", SECRET, type="failure"),
        f"{KB}/Entities/Concepts/Tidal.md": _page("Tidal", SECRET, type="entity", entity_type="concept"),
        f"{KB}/Sources/Articles/broken-pump.md": _page("Broken pump", SECRET, type="source", source_type="article"),
        f"{KB}/Evidence/Rental/Check/one.md": _page("One", SECRET, type="evidence"),
        f"{KB}/Evidence/Rental/Check/map.json": "{}",
    }
    calls = (
        *(("remember", {"title": "Broken pump", **failure, **more}) for more in ({"validate_only": True}, {}, {"slug": "broken-pump"})),
        ("connect_memory", {"operation": "create-entity", "entity_type": "concept", "name": "Tidal", "summary": "Words."}),
        ("capture_source", {
            "title": "Broken pump", "slug": "broken-pump", "content": "Words.", "source_kind": "article", "source_schema": None,
            "url": "https://example.org/pump"}),
        ("preserve_evidence", {**proof, "filename": "one.md", "content": "Words."}),
        ("preserve_evidence", {**proof, "filename": "one.md", "content": "Words.", "title": "One"}),
        ("adopt_vault", {"mode": "save-manifest", "manifest_path": f"{KB}/Evidence/Rental/Check/map.json"}),
    )
    rules = "".join(f"  - {folder}\n" for folder in ("Notes/Failures", "Entities/Concepts", "Sources/Articles", "Evidence/Rental"))
    vaults = _twins(tmp_path, f"{tier}:\n{rules}", taken)
    before = _state(vaults[0], tuple(taken))
    assert not (faults := _told(vaults, calls)), "\n\n".join(faults)
    for command, arguments in calls:
        assert "READONLY_PROTECTED" in json.dumps(_owner(vaults[1], command, arguments)), (command, arguments)
    assert _state(vaults[0], tuple(taken)) == before
    (vaults[1] / KB / "_access.yaml").unlink()
    for command, arguments in calls:
        assert "READONLY_PROTECTED" not in json.dumps(_owner(vaults[1], command, arguments)), (command, arguments)


def test_a_web_address_does_not_lead_to_a_closed_source(tmp_path: Path) -> None:
    address = {"url": "https://example.org/tide"}
    vaults = _twins(tmp_path, "readonly: []\n", {}, {f"{KB}/Sources/Articles/.keep": "", f"{KB}/index.md": "# Knowledge Base\n", f"{KB}/Sources/index.md": "# Sources\n", LOG: "# Activity\n"})
    _make(vaults[0], [("capture_source", {
        "title": f"{TITLE} Tide", "slug": "tide", "content": SECRET, "source_kind": "article", "source_schema": None, **address})])
    for vault in vaults:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("EVERMATTER_LEXICAL_BACKEND", "fts5")  # As `prepare_vault` builds its rows.
            graph_sync.await_active_rebuild(vault)  # It reads the catalogue that this replaces.
            assert lexstore.get_store(vault).rebuild_atomic()
    found = _owner(vaults[0], "inspect_source_url", address)
    assert found["count"] == 1 and found["sources"][0]["path"].startswith(f"{KB}/Sources/Articles/"), found
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Sources/Articles\n", encoding="utf-8")
    assert not (faults := _told(vaults, [("inspect_source_url", address)])), faults
    assert _owner(vaults[0], "inspect_source_url", address)["state"] == "none"


def test_the_owner_approves_no_closed_procedure_by_its_name(tmp_path: Path) -> None:
    path = f"{NOTES}/Closed/tide.md"
    closed = {path: _page(f"{TITLE} Tide", SECRET, type="procedure", exomem_id=ID)}
    vaults = _twins(tmp_path, RULES, closed)
    names = (f"{TITLE} Tide", "tide", path, "Notes/Closed/tide", page_ids.id_head(ID, ""), f"evermatter://memory/{ID}")
    version = hashlib.sha256(closed[path].encode()).hexdigest()
    calls = [
        ("approve_procedure", {"action": action, "ref": name, **guard})
        for name in names
        for action, guard in (("approve", {}), ("revoke", {}), ("approve", {"expected_version": version}), ("quarantine", {}))
    ]
    before = _state(vaults[0], (path, LOG))
    faults = _told(vaults, calls) + _told(vaults, calls, "external")
    assert not faults, "\n\n".join(faults)
    assert _state(vaults[0], (path, LOG)) == before


def test_a_source_is_not_pointed_at_a_closed_file(tmp_path: Path) -> None:
    """`artifact_path` names the original of a Source whose pointer is broken."""
    folder = f"{KB}/Sources/Articles"
    source = {f"{folder}/open.md": _page("Open", "Words.", type="source", source_type="article", evidence_file=f"{folder}/gone.csv")}
    closed = {f"{folder}/Closed/rows.csv": f"{SECRET}\n"}
    vaults = _twins(tmp_path, RULES, closed, source)
    before = _state(vaults[0], tuple(source))
    call = _file("reclassify", path=f"{folder}/open.md", source_kind="paper", reason="r", artifact_path=f"{folder}/Closed/rows.csv")
    assert not (faults := _told(vaults, [call])), faults
    assert _state(vaults[0], tuple(source)) == before
    told = json.dumps(_owner(vaults[1], *call))
    (vaults[0] / KB / "_access.yaml").unlink()
    assert _RUN_VALUES.sub("#", json.dumps(_owner(vaults[0], *call))) != _RUN_VALUES.sub("#", told)


def test_a_relation_of_a_closed_page_is_not_accepted(tmp_path: Path) -> None:
    """The pages have no id, so the queue answers without a running service."""
    closed = {f"{NOTES}/Closed/tide.md": _page("Tide", f"{SECRET}\n\n## Relations\n\nSee [[filler-orchard]].", type="insight")}
    vaults = _twins(tmp_path, "readonly: []\n", closed)  # The rules come after the queue has read the page.
    queue = _owner(vaults[0], "review_memory", {"mode": "relation-queue", "limit": 100})
    group = next(group for group in queue["groups"] if group["path"] in closed)
    item = group["items"][0]
    guards = {"operation": "accept-relation", "expected_hash": group["content_hash"], "expected_fingerprint": item["fingerprint"],
              "requested_relation": item["options"][0]["key"], "why": "w", "ref": item["ref"]}
    calls = [("connect_memory", guards), ("connect_memory", {**guards, "path": group["path"]})]
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    before = _state(vaults[0], tuple(closed))
    assert not (faults := _told(vaults, calls)), "\n\n".join(faults)
    assert _state(vaults[0], tuple(closed)) == before
    (vaults[0] / KB / "_access.yaml").unlink()
    _regraph(vaults[0])
    _owner(vaults[0], "review_memory", {"mode": "relation-queue", "limit": 100})
    assert "__error__" not in (accepted := _owner(vaults[0], *calls[1])), accepted


@pytest.mark.parametrize(("draft", "rule"), [
    ("Attic/draft.md", "Attic"), ("Loose/Closed/draft.md", "Loose/Closed"), ("Loose/Closed/draft.md", "Loose/Closed/draft.md")])
def test_an_import_run_tells_nothing_about_a_closed_folder(tmp_path: Path, draft: str, rule: str) -> None:
    """The run starts beside or above the closed folder; each later step names the closed file or the closed Source."""
    source = f"{KB}/Sources/Articles/Closed/tide.md"
    closed = {draft: f"# Draft\n\n{SECRET}\n", source: _page("Tide", SECRET, type="source")}
    rules = RULES.replace("readonly:", f"  - {rule}\nreadonly:")
    vaults = _twins(tmp_path, rules, closed, {"Loose/open.md": "# Open\n\nOpen words.\n"})
    before = _state(vaults[0], tuple(closed))
    told: list[list[str]] = []
    for vault in vaults:
        answers: list[str] = []

        def ask(action: str, _vault: Path = vault, _answers: list[str] = answers, **arguments: Any) -> Any:
            answer = _owner(_vault, "adoption_studio", {"action": action, "response_detail": "full", **arguments})
            _answers.append(_scrubbed(json.dumps(answer, sort_keys=True)))
            details = answer.get("diagnostics", answer)
            return details.get("leaf_result", details)

        run = {"run_id": ask("start", path="Loose")["run_id"]}
        ask("select", **run, include=[draft])
        ask("select", **run, include=[draft], overrides=[draft])
        ask("select", **run, include=[str(Path(draft).parent)])
        ask("select", **run, include=["Loose"])
        chosen = ask("select", **run, include=["Loose/open.md"], exclude=[draft])
        assert chosen["selection"]["paths"] == ["Loose/open.md"], chosen
        planned = ask("plan", **run)
        assert "plan" in planned, planned
        ask("apply", **run, plan_id=planned["plan"]["plan_id"], only_paths=[draft])
        applied = ask("apply", **run, plan_id=planned["plan"]["plan_id"], only_paths=["Loose/open.md"])
        assert "__error__" not in applied, applied
        ask("work-item", **run, sources=[source])
        told.append(answers)
    parted = [(step, _from_the_difference(*pair), _from_the_difference(*reversed(pair)))
              for step, pair in enumerate(zip(*told, strict=True)) if pair[0] != pair[1]]
    assert not parted, "\n\n".join(map(str, parted))
    assert SECRET not in json.dumps(told) and _state(vaults[0], tuple(closed)) == before


LOOSE = "excluded:\n  - Attic\n  - .attic\n  - .hold/Attic\n  - Loose/shut.md\n"


def test_an_import_scan_lists_no_closed_file(tmp_path: Path) -> None:
    closed = {name: f"# Draft\n\n{SECRET}\n" for name in ("Attic/draft.md", ".attic/draft.md", ".hold/Attic/x.md", "Loose/shut.md")}
    vaults = _twins(tmp_path, LOOSE, closed, {"Loose/open.md": "# Open\n\nOpen words.\n"})
    assert not (faults := _told(vaults, [
        ("adoption_studio", {"action": "start", "path": path, "response_detail": "full"}) for path in ("", "Loose")])), faults


def test_an_import_behind_a_link_counts_a_closed_file_as_gone(tmp_path: Path) -> None:
    """The rule closes the file, however the run spells its path. An answer leaves such a path out, so the steps are asked."""
    files = {"Loose/shut.md": f"# Draft\n\n{SECRET}\n", "Loose/open.md": "# Open\n\nOpen words.\n"}
    vault = _twins(tmp_path, "readonly: []\n", files)[0]
    (vault / "Way").symlink_to(vault / "Loose", target_is_directory=True)

    def steps() -> tuple[list[str], list[str]]:
        rows = adoption_run.walk_inventory(vault, path="Way")[0]
        return [row["path"] for row in rows], adoption_run.probe_staleness(vault, run)

    scanned = adoption_run.walk_inventory(vault, path="Way")[0]
    run = {"source_root": "Way", "inventory": scanned, "selection": {"paths": ["Way/open.md", "Way/shut.md"]}}
    assert steps() == (["Way/open.md", "Way/shut.md"], [])
    (vault / KB / "_access.yaml").write_text(LOOSE, encoding="utf-8")
    assert steps() == (["Way/open.md"], ["Way/shut.md"])


def test_an_import_run_answers_for_a_file_closed_after_the_scan_as_for_one_that_is_gone(tmp_path: Path) -> None:
    draft = "Loose/shut.md"
    files = {draft: f"# Draft\n\n{SECRET}\n", "Loose/open.md": "# Open\n\nOpen words.\n"}
    vaults = tuple(_twins(tmp_path / name, "readonly: []\n", files)[0] for name in ("closed", "gone"))
    told: list[list[str]] = []
    for vault, gone in zip(vaults, (False, True), strict=True):
        answers: list[str] = []

        def ask(action: str, _vault: Path = vault, _answers: list[str] = answers, **arguments: Any) -> Any:
            answer = _owner(_vault, "adoption_studio", {"action": action, "response_detail": "full", **arguments})
            _answers.append(_scrubbed(json.dumps(answer, sort_keys=True)))
            details = answer.get("diagnostics", answer)
            return details.get("leaf_result", details)

        early = {"run_id": ask("start", path="Loose")["run_id"]}
        late = {"run_id": ask("start", path="Loose")["run_id"]}
        ask("select", **early, include=["Loose"])
        plan = ask("plan", **early)["plan"]["plan_id"]
        (vault / KB / "_access.yaml").write_text(LOOSE, encoding="utf-8")
        if gone:
            (vault / draft).unlink()
        answers.clear()
        ask("status", **early)
        ask("status", **early, view="stale")
        applied = ask("apply", **early, plan_id=plan)
        assert "__error__" not in applied, applied
        ask("select", **late, include=["Loose"])
        ask("plan", **late)
        ask("status", **late)
        for name, run in (("early", early), ("late", late)):  # A link holds the id in a spelling that the scrubber misses.
            answers = [answer.replace(run["run_id"], name) for answer in answers]
        told.append(answers)
    assert SECRET not in json.dumps(told)
    parted = [step for step, pair in enumerate(zip(*told, strict=True)) if pair[0] != pair[1]]
    assert not parted, "\n\n".join(f"step {step}: {_from_the_difference(told[0][step], told[1][step])}\n  gone: "
                                   f"{_from_the_difference(told[1][step], told[0][step])}" for step in parted)
    assert (vaults[0] / draft).read_text(encoding="utf-8") == files[draft]


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The face index is a file of its own on both.
def test_the_face_status_names_and_counts_no_picture_of_a_closed_folder(tmp_path: Path) -> None:
    folder = f"{KB}/Evidence/Photos"
    ada, guest, pier, dock = f"{folder}/Closed/ada.jpg", f"{folder}/Closed/guest.jpg", f"{folder}/pier.jpg", f"{folder}/dock.jpg"
    quay = f"{folder}/quay.jpg"
    names = ("Ada Fixture", "Guest Fixture", "Dock Fixture")
    vaults = _twins(tmp_path, "excluded:\n  - Evidence/Photos/Closed\n", {})
    model = face_models.embedder_model_id()
    for vault, pictures in zip(vaults, ((ada, guest, pier, dock, quay), (pier, dock, quay)), strict=True):
        face_tests.turn_on(vault)
        for page, axis in ((dock, 2), (quay, 2), (pier, 0), (ada, 0), (guest, 1)):
            if page in pictures:
                [group, *_] = face_groups.record_page(vault, page, [face_tests.face(axis)], model_id=model)
                face_naming.name_group(vault, group, names[axis])
    shown, counted = [], []
    for vault in vaults:
        assert [face["person"] for face in _owner(vault, "manage_faces", {"action": "status", "page": pier})["faces"]] == ["Ada Fixture"]
        assert not _owner(vault, "manage_faces", {"action": "status", "page": ada})["faces"]
        listed = [_owner(vault, "manage_faces", {"action": "status"} | more) for more in ({}, {"limit": 1})]
        listed.append(_owner(vault, "manage_faces", {"action": "status", "limit": 1, "cursor": listed[1]["next_cursor"]}))
        shown.append([
            [(group["person"], group["face_count"], [sample["page"] for sample in group["samples"]]) for group in status["groups"]]
            for status in listed
        ])
        counted.append((listed[0]["counts"]["faces"], listed[0]["counts"]["groups"], listed[0]["progress"]))
        assert face_groups.counts(vault, with_closed_pages=True).faces == (5 if vault == vaults[0] else 3)
    both = [("Dock Fixture", 2, [dock, quay]), ("Ada Fixture", 1, [pier])]
    assert shown[0] == shown[1] == [both, both[:1], both[1:]]
    assert counted[0] == counted[1] and counted[0][:2] == (3, 2)


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The routes ask the same functions on both.
def test_the_transfer_routes_tell_nothing_about_a_closed_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed = {rel: data.decode() for rel, data in pages("rows", "Check").items()} | {HIDDEN: EXCLUDED[HIDDEN]}
    for name in ("A", "B"):  # The routes start a server, which takes a vault only when its state is ready.
        (tmp_path / name / "vault").mkdir(parents=True)
        shutil.copytree(FIXTURE_VAULT / KB / "_Schema", tmp_path / name / "vault" / KB / "_Schema")
        initialize_vault_state_offline(tmp_path / name / "vault", source="folder rules fixture")
    vaults = _twins(tmp_path, RULES.replace("readonly:", "  - Evidence/Closed\nreadonly:"), closed)
    key = {"Authorization": "Bearer sekret"}
    settings = {
        "EVERMATTER_UPLOAD_TOKEN": "sekret", "EVERMATTER_JWT_SIGNING_KEY": "signing", "EVERMATTER_BASE_URL": "https://archive.example"}
    for vault in vaults:  # A policy would refuse the token's caller every upload, whatever the folder rules say.
        shutil.rmtree(vault / KB / "_Governance")

    def ask(vault: Path) -> list[Any]:
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
        client = _client(vault, monkeypatch, **settings)
        got = [client.get("/download", params={"path": path}, headers=key) for path in closed]
        got += [client.post(
            "/upload", files={"file": (name, b"new words", "text/plain")}, data={"scope": "Closed", "category": "Check"}, headers=key,
        ) for name in ("rows.csv", "rows.csv.md")]
        handed = [_owner(vault, "transfer_artifact", {"operation": "download", "artifact": path}) for path in closed]
        handed.append(_owner(vault, "transfer_artifact", {"operation": "download", "artifacts": list(closed)}))
        return [(reply.status_code, _RUN_VALUES.sub("#", reply.text)) for reply in got] + [
            _RUN_VALUES.sub("#", json.dumps(reply, sort_keys=True)) for reply in handed]

    before = _state(vaults[0], tuple(closed))
    present, absent = ask(vaults[0]), ask(vaults[1])
    assert present == absent and SECRET not in str(present)
    assert _state(vaults[0], tuple(closed)) == before and not [*(vaults[1] / KB / "Evidence/Closed/Check").glob("rows*")]
    (vaults[0] / KB / "_access.yaml").unlink()
    opened = ask(vaults[0])
    same = [number for number, (was, now) in enumerate(zip(present, opened, strict=True)) if was == now]
    # No route takes the upload of a companion page, or hands out a page as an original, wherever it lies.
    always = {len(closed) + 1, len(present) - 2}
    assert opened[0][0] == 200 and set(same) <= always, (same, [opened[number] for number in same])
