"""A path in an `excluded` folder of `_access.yaml` answers at every door as a path that does not exist, and no
door changes a page in an `excluded` or `readonly` folder. The owner is the caller: no caller may do more.

The twins have the same `_access.yaml` and the same folders. Twin A holds the excluded pages and twin B does not.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _vault_backend import backend_writer, page_bytes
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from access_door_calls import CALLS, CLOSED, PLACES, SECRET, SKIPPED, TITLE, Call, Door, declared, pages
from test_derived_identifier_egress import KB, NOTES, _call, _filler, _materialize, _page

from evermatter import delete_directory, originals, page_ids, records
from evermatter.domain_packs import source as pack_source
from evermatter.domain_packs.errors import PackError
from evermatter.governance.principal import library_scope, owner_principal
from evermatter.structured_collections import CollectionError
from evermatter.vault_store import mode, read

HIDDEN = f"{NOTES}/Closed/hidden.md"
SOURCE = f"{KB}/Sources/Articles/Closed/hidden.md"
OUTSIDE = "Outside/hidden.md"
DEEP = f"{NOTES}/Closed/sub/deep.md"
FROZEN = f"{NOTES}/Frozen/deep/still.md"
OPEN = f"{NOTES}/lonely.md"
ID = "6f1f3a52-3c55-4d0b-9a53-0c4f6b0f7a11"
RULES = "excluded:\n  - Notes/Closed\n  - Sources/Articles/Closed\n  - Outside\nreadonly:\n  - Notes/Frozen\n"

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
_RUN_VALUES = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|\b[0-9a-f]{12,}\b|(?:\d\d:){2}[.\d]+")


def _build(root: Path, pages: dict[str, str], rules: str = "") -> Path:
    """A vault with `RULES`; `rules` are further lines of its `readonly` list."""
    files = {
        **_filler(), f"{KB}/_access.yaml": RULES + rules, FROZEN: _page("Still", "Frozen words.", type="insight"),
        f"{KB}/_trash/t/lonely.md": _page("Thrown away", "Old words.", type="insight"),
        **{f"{folder}/.keep": "" for folder in FOLDERS}, **pages,
    }
    _materialize(root, files, "external")
    return root


def _owner(vault: Path, command: str, arguments: dict[str, Any]) -> Any:
    return _call(vault, owner_principal(surface="mcp"), command, **arguments)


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
    return {rel: (
        page_bytes(vault, rel) if rel.startswith(KB) and rel.endswith(".md") and read.page_exists(vault, rel) else None,
        (vault / rel).read_bytes() if (vault / rel).is_file() else None,
    ) for rel in rels}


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
                faults.append((command, arguments, present[:400], absent[:400]))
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
    called = {(call.command, call.action, call.argument) for call in CALLS}
    assert called | set(SKIPPED) == declared() and not called & set(SKIPPED)


@pytest.mark.timeout(900)
@pytest.mark.parametrize("command", sorted({call.command for call in CALLS}))
def test_every_path_argument_of_a_command_answers_a_closed_place_as_an_absent_one(tmp_path: Path, command: str) -> None:
    """The same calls find the place when the rules are gone, so no refusal here comes from a wrong argument."""
    calls = [call for call in CALLS if call.command == command]
    files: dict[bool, dict[str, bytes]] = {True: {}, False: {}}
    for call in calls:
        for kind in call.needs:
            files[kind != "own"].update(pages(kind, call.name))
    with_pages, without = tmp_path / "A" / "vault", tmp_path / "B" / "vault"
    for vault, held in ((with_pages, files[True] | files[False]), (without, files[False])):
        for rel, body in held.items():
            (vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (vault / rel).write_bytes(body)
        keep = {f"{folder}/.keep": "" for folder in {str(Path(place).parents[1]) for place in PLACES.values()}}
        keep = {rel: text for rel, text in keep.items() if "Closed" in rel} | {f"{KB}/log.md": "# Activity\n"}
        _materialize(vault, _filler() | keep, "external")
    doors = {call: Door(with_pages, call.name, _owner) for call in calls}
    arguments = {call: call.arguments(door) for call, door in doors.items()}
    rules = "excluded:\n" + "".join(f"  - {folder}\n" for folder in CLOSED)
    for vault in (with_pages, without):
        (vault / KB / "_access.yaml").write_text(rules, encoding="utf-8")
    before = _state(with_pages, tuple(files[True]))
    faults, closed = [], {}
    for call in calls:
        present, absent = (_answer(vault, call, arguments[call]) for vault in (with_pages, without))
        told = present.replace(json.dumps(arguments[call]), "")
        if _RUN_VALUES.sub("#", present) != _RUN_VALUES.sub("#", absent) or SECRET in told or TITLE in told:
            faults.append((call.name, arguments[call], "present:", present[:600], "absent:", absent[:600]))
        assert _state(with_pages, tuple(files[True])) == before, (call.name, present[:600])
        closed[call] = present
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
}
NAMES = (f"{TITLE} Tide", "tide", FORMER, "before", f"evermatter://memory/{ID}", page_ids.id_head(ID, ""), SHARED)


def _name_doors(name: str, number: int) -> Iterator[tuple[str, dict[str, Any]]]:
    """Calls that take a page by its name, then writes whose text, sources and title use the name."""
    for command, field, rest in (
        ("read_memory", "path", {}), ("read_guarded_note", "path", {}), ("ask_memory", "relation_of", {"query": "words"}),
        ("review_memory", "path", {"mode": "evolution"}), ("review_memory", "path", {"mode": "provenance"}),
        ("connect_memory", "path", {"operation": "graph-context"}), ("connect_memory", "path", {"operation": "context"}),
        ("connect_memory", "path", {"operation": "suggest-links"}), ("connect_memory", "path", {"operation": "suggest-relations"}),
        ("connect_memory", "path", {"operation": "inbound-links"}), ("connect_memory", "target", {"operation": "inbound-links"}),
        ("query_dataset", "path", {}), ("maintain_memory", "refs", {"mode": "curation", "curation_action": "work-item"}),
        ("compile_source", "sources", {}), ("review_memory", "sources", {"mode": "compilation"}),
    ):
        yield command, {field: [name] if field in ("sources", "refs") else name, **rest}
    yield from _edits(name, SECRET)
    reviewed = {"relation_disposition": "reviewed_none", "relation_review_reason": "none"}
    text = f"# Fresh {number}\n\n- [fact] Words about [[{name}]].\n"
    yield "remember", {"title": f"Fresh {number}", "content": text, "sources": [name], **reviewed}
    yield "remember", {"title": name, "content": "# T\n\n- [fact] Words.\n", **reviewed}
    yield "observe_memory", {
        "path": OPEN, "operation": "add", "category": "claim", "kind": "claim", "content": f"Point {number}.",
        "relations": [{"kind": "supports", "target": f"[[{name}]]"}], **reviewed}
    yield "connect_memory", {
        "operation": "create-entity", "entity_type": "concept", "name": name, "summary": "Words.", "connections": [f"[[{name}]]"]}
    yield "edit_memory", {"path": OPEN, "why": "w", "operation": {
        "kind": "edit_section", "heading": "Lonely", "new_string": f"See [[{name}]].", **reviewed}}


def test_the_name_of_an_excluded_page_leads_nowhere(tmp_path: Path) -> None:
    """By title, file name, former path or id. The open page that shares a title with a closed one is still found."""
    shared = {f"{NOTES}/shared.md": _page(SHARED, "Open words.", type="insight")}
    vaults = _build(tmp_path / "A" / "vault", shared | NAMED), _build(tmp_path / "B" / "vault", shared)
    before, faults = _state(vaults[0], tuple(NAMED)), []
    for number, name in enumerate(NAMES):
        for command, arguments in _name_doors(name, number):
            present, absent = (_RUN_VALUES.sub("#", json.dumps(_owner(vault, command, arguments), sort_keys=True)) for vault in vaults)
            if present != absent:
                faults.append((command, arguments, present[:600], absent[:600]))
        assert _state(vaults[0], tuple(NAMED)) == before, name
    assert "Open words." in json.dumps(_owner(vaults[0], "read_memory", {"path": f"{NOTES}/shared.md"}))
    assert not faults, "\n\n".join(map(str, faults))
    listed = [json.dumps(_owner(vault, "browse_memory", {"path": KB, "mode": "list", "recursive": True})) for vault in vaults]
    pages_of = [sorted(set(re.findall(rf'{KB}/[^"]+?\.md', answer))) for answer in listed]
    assert pages_of[0] == pages_of[1]
    for rel in pages_of[0]:
        texts = [_RUN_VALUES.sub("#", json.dumps(_owner(vault, "read_memory", {"path": rel}), sort_keys=True)) for vault in vaults]
        assert texts[0] == texts[1], rel
