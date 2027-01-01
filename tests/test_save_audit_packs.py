"""What the daily audit says of a pack that a save exported (`save_audit_packs`).

Python's own tool exports each pack, in a vault of either layout, and the test leaves beside it what the core leaves. For a wrong
one the test changes the zip or the reply, or keeps another request in the journal than the one that was carried out.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, room  # noqa: F401 - a fixture
from test_save_audit_asked import judged
from test_save_audit_files import marked
from test_save_audit_moves import (  # noqa: F401 - a fixture among them
    Harbour,
    called,
    harbour,
    identity,
    note,
)
from test_vault_store_default_migration import vault_root  # noqa: F401 - a fixture
from test_vault_store_read_write import rows

from evermatter import (
    access,
    kbdir,
    memory_refs,
    name_mentions,
    owner_identity,
    relation_registry,
    save_audit,
    save_audit_packs,
    save_settle,
)
from evermatter.collection_store import connection
from evermatter.domain_packs import export_checks, source
from evermatter.domain_packs import format as pack_format
from evermatter.governance.principal import library_scope
from evermatter.save_audit import JUDGED
from evermatter.save_audit_names import SETTINGS_CHANGED
from evermatter.save_audit_others import SECOND_PAGE
from evermatter.save_audit_pages import PYTHON_REFUSES
from evermatter.vocabulary import registry

pytestmark = pytest.mark.timeout(900)

COMMAND, EXPORT = "manage_packs", "pack.export"
SHELF = {"version": "1.0.0", "title": "Tool shelf", "description": "Keep the tools."}
OWNER, OTHER = "Copper Lantern", "Silver Thimble"
WORD = "vault.kept_beside"

#: What changes the files of a zip or the reply to its caller. It may return bytes for the whole zip.
Alter = Callable[[dict[str, bytes], dict[str, Any]], bytes | None]


def page_of(name: str) -> str:
    return kbdir.managed_join(f"Skills/{name}/SKILL.md")


def beside_a_skill() -> str:
    return kbdir.managed_join("Skills/saw/Saw notes.md")


def skill(name: str, text: str, *, front: str = "") -> dict[str, str]:
    return {page_of(name): f"---\nname: {name}\ndescription: Use when a tool is kept.\n{front}---\n\n{text}\n"}


def collection(harbour: Harbour, text: str) -> str:  # noqa: F811
    """A collection of the store with the page of its manifest."""
    page = kbdir.managed_join("Records/Shelf/_collection.md")
    with library_scope():
        harbour.writer.create_collection(page, (
            f"---\ntype: collection\nexomem_id: {identity(900)}\ntitle: Shelf\nsemantic_profile: records\ncollection_version: 1\n"
            "schema_version: 1\nlifecycle: active\nstorage:\n  strategy: markdown-items\n  source: Entries\n  format_version: 1\n"
            "item_schema:\n  natural_key: [tool]\n  fields:\n    tool: {type: string, required: true}\n"
            f"---\n\n{text}\n"), why="an invented shelf", scaffold=False)
        harbour.writer.reconcile_views()
    harbour.settle()
    assert (harbour.root / page).is_file()
    return page


def added_word(harbour: Harbour) -> Path:  # noqa: F811
    """The file of the vault's own relations, with one more. The store has the page of a registry, and Python reads it there."""
    root = harbour.root
    entry = {"parent": "supports", "description": "Is kept beside another tool", "attributes": {"origins": ["semantic_relation"]}}
    after = registry.apply_delta(relation_registry.SPEC, registry.load(relation_registry.SPEC, root), {"upsert": {WORD: entry}})[0]
    file = relation_registry.SPEC.overlay(root)
    harbour.write({file.relative_to(root).as_posix(): relation_registry.SPEC.adapter.render(after)})
    assert file.is_file()
    return file


def exported(
    harbour: Harbour, pack: str, selection: Mapping[str, Any], *, asked: Callable[[dict[str, Any]], dict[str, Any]] | None = None,  # noqa: F811
    alter: Alter | None = None, wrote: Mapping[str, str] | None = None,
) -> str:
    """Have Python export a pack, and leave what the core leaves with it. The journal has for the arguments what ``asked`` makes
    of them. ``wrote`` are pages that the save writes too."""
    root, wrote = harbour.root, wrote or {}
    arguments: dict[str, Any] = {"pack": pack, "selection": {**SHELF, **selection}}
    mark, leaf = marked(root), called(root, EXPORT, arguments)
    if not leaf["written"]:
        arguments["accept"] = [item["id"] for item in leaf["listed"]]
        mark, leaf = marked(root), called(root, EXPORT, arguments)
    assert leaf["written"], leaf
    place, leaf = root / leaf["path"], dict(leaf)
    if alter is not None:
        files = pack_format.files_of_zip(place.read_bytes())
        data = alter(files, leaf)
        place.write_bytes(source.zip_bytes(files) if data is None else data)
    if wrote:
        harbour.write(wrote)
    (revision,), = rows(root, "SELECT max(revision) FROM store_audit")
    result = {
        "terminal": {"path": leaf["path"], "leaf_result": leaf, "mutated": True}, "revision": revision,
        "intents": [{"wrote": [*wrote], "created": [page for page in wrote if page not in mark.pages], "governed": None}]}
    with harbour.writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + mark.token, save_settle.SAVED, save_settle.RESULT + mark.token, json.dumps(result)))
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    told = arguments if asked is None else {**arguments, **asked(arguments)}
    lines = [{"token": mark.token, "command": COMMAND, "args": {"operation": EXPORT, "arguments": told}},
             {"original": leaf["path"], "sha256": hashlib.sha256(place.read_bytes()).hexdigest(), "inode": 1}]
    (folder / f"{mark.token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return mark.token


def unjudged(audit: Mapping[str, Any]) -> dict[str, int]:
    """What the audit could not say of the saves, by its reason, without the arguments that no rule reads."""
    left = audit["commands"][COMMAND]["asked"]["unjudged"]
    return {reason: count for reason, count in left.items() if not reason.startswith("request.")}


def found_in(audit: Mapping[str, Any]) -> tuple[dict[str, set[str]], dict[str, int]]:
    """The classes of each save, and why the audit judged none of the others."""
    found, unchecked, _ = judged(audit)
    return {token: {*classes} for token, classes in found.items()}, unchecked


def test_a_right_export_has_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames a pack which Python itself made: of a skill, by its path or its reference, of a collection and
    of a word of the vault, with parts that lead to each other and with what its caller accepted."""
    plane, saw = page_of("plane"), page_of("saw")
    shelf = collection(harbour, f"The [[{plane}]] lies on it.")
    added_word(harbour)
    by_reference = memory_refs.memory_ref(identity(902))
    harbour.write({
        **skill("plane", f"Look on the [[{shelf}#Tools|shelf]], and then at the [[{by_reference}]].", front=f"exomem_id: {identity(901)}\n"),
        **skill("saw", "Read https://tools.invalid/saw first.", front=f"exomem_id: {identity(902)}\nsensitivity: [health]\nstatus: active\n"),
    })
    cut = {"id": "cut-wood", "description": "Cut the wood.", "optional": True, "used_by": ["cutter"], "without_it": "Leave the wood."}
    asked = {
        "saw": {"skills": [kbdir.managed_relative(saw)]},
        "saw-by-reference": {"skills": [{"ref": by_reference, "id": "cutter"}]},
        "word": {"vocabulary": {"relations": [WORD]}},
        "all": {"collections": [{"ref": shelf, "id": "shelf"}], "skills": [plane, {"ref": saw, "id": "cutter"}],
                "vocabulary": {"relations": [WORD]}, "capabilities": [cut]},
    }
    for pack, selection in asked.items():
        exported(harbour, pack, selection)
    audit = audited(harbour.root)
    assert judged(audit) == ({}, {}, len(asked))
    assert unjudged(audit) == {}


def of_tools(harbour: Harbour) -> dict[str, Any]:  # noqa: F811
    """Some skills, and the selection of two of them."""
    harbour.write({
        **skill("saw", "Read https://tools.invalid/saw first."), **skill("file", "Keep it dry."), **skill("hammer", "Keep it clean."),
        **skill("rasp", f"It lies beside the [[{page_of('hammer')}]]."), beside_a_skill(): note("Saw notes", "It is old.", 910),
    })
    return {"skills": [page_of("saw"), page_of("file")]}


def _selecting(*skills: Any, **more: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Another selection than that of the save: one of ``skills``, each by its name or as it is given, or one with ``more``."""
    def asked(arguments: dict[str, Any]) -> dict[str, Any]:
        chosen = [page_of(each) if isinstance(each, str) else {**each, "ref": page_of(each["ref"])} for each in skills]
        return {"selection": {**arguments["selection"], **({"skills": chosen} if chosen else {}), **more}}
    return asked


#: By judged argument: what the caller asked beside an export of the skills "saw" and "file" that Python made, and what to find.
LIES: dict[str, tuple[Callable[[dict[str, Any]], dict[str, Any]], set[str]]] = {
    "pack": (lambda _: {"pack": "another"}, {save_audit_packs.OTHER_PLACE, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection of another version": (
        _selecting(version="1.0.1"), {save_audit_packs.OTHER_PLACE, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection with a title of the same length": (_selecting(title="Tool hooks"), {save_audit_packs.PACK_FILE_TEXT}),
    "selection of one page less": (
        _selecting("saw"), {save_audit_packs.PART_UNASKED, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection of one page more": (
        _selecting("saw", "file", "hammer"), {save_audit_packs.PART_MISSING, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection of another page": (
        _selecting("saw", {"ref": "hammer", "id": "file"}),
        {save_audit_packs.PART_TEXT, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection of a page that leads out of the pack": (
        _selecting("saw", {"ref": "rasp", "id": "file"}),
        {PYTHON_REFUSES, save_audit_packs.PART_TEXT, save_audit_packs.PACK_FILE_TEXT, save_audit_packs.SAID}),
    "selection of a note": (lambda asked: {"selection": {**asked["selection"], "skills": [beside_a_skill()]}}, {PYTHON_REFUSES}),
    "accept": (lambda _: {"accept": []}, {save_audit_packs.NOT_ACCEPTED}),
}


def test_a_pack_that_does_not_fit_its_request_is_found(harbour):  # noqa: F811
    """Catches a rule that does not read an argument which `JUDGED` says that it judges, and an export with a page too many."""
    assert {each.partition(" ")[0] for each in LIES} == {*JUDGED[EXPORT].arguments}
    tools = of_tools(harbour)
    expected = {exported(harbour, f"pack-{number}", tools, asked=asked): classes
                for number, (asked, classes) in enumerate(LIES.values())}
    assert found_in(audited(harbour.root)) == (expected, {})


def _but(items: Iterable[Mapping[str, Any]], kind: str) -> list[Mapping[str, Any]]:
    assert any(item["kind"] == kind for item in items), items
    return [item for item in items if item["kind"] != kind]


#: What a wrong core leaves in the place of Python's zip or reply for the skills "saw" and "file", and what to find.
FAULTS: dict[str, tuple[Alter, str]] = {
    "a lost byte": (
        lambda files, _: files.update({"skills/saw/SKILL.md": files["skills/saw/SKILL.md"][:-1]}), save_audit_packs.PART_TEXT),
    "a page that nobody chose": (
        lambda files, _: files.update({"skills/hammer/SKILL.md": files["skills/file/SKILL.md"]}), save_audit_packs.PART_UNASKED),
    "a page that is not there": (lambda files, _: files.__delitem__("skills/file/SKILL.md"), save_audit_packs.PART_MISSING),
    "another version in the pack": (
        lambda files, _: files.update({pack_format.PACK_FILE: files[pack_format.PACK_FILE].replace(b"1.0.0", b"1.0.1")}),
        save_audit_packs.PACK_FILE_TEXT),
    "bytes that are no zip": (lambda _files, _: b"no zip", save_audit_packs.UNREADABLE),
    "a reply that names one part less": (lambda _, leaf: leaf.update(parts=leaf["parts"][:-1]), save_audit_packs.SAID),
    "a reply without the address in a page": (
        lambda _, leaf: leaf.update(listed=_but(leaf["listed"], "url")), save_audit_packs.OTHER_FINDINGS),
}


def test_each_fault_of_a_pack_is_found(harbour):  # noqa: F811
    """Catches an audit that calls a damaged pack right, or one of which the caller was not told what it holds."""
    tools = of_tools(harbour)
    expected = {exported(harbour, f"pack-{number}", tools, alter=alter): {name} for number, (alter, name) in enumerate(FAULTS.values())}
    # An export writes nothing but its zip.
    expected[exported(harbour, "beside", tools, wrote={harbour.at("Wind"): note("Wind", "It blows.", 911)})] = {SECOND_PAGE}
    assert found_in(audited(harbour.root)) == (expected, {})


def person(name: str, number: int, *, front: str = "") -> dict[str, str]:
    page = kbdir.managed_join(f"Entities/People/{name}.md")
    return {page: note(name, "Invented.", number, front=f"entity_type: person\n{front}", kind="entity")}


def _index(*names: str) -> name_mentions.NameIndex:
    return name_mentions.index_spellings((page, (name,)) for name in names for page in person(name, 0))


def as_indexed(monkeypatch, *others: str, owner: Iterable[str] = (OWNER,)) -> None:
    """Python finds its names in the indexes of a service, which this vault does not have. It gets here what they would say, with
    the names ``owner`` for the owner's."""
    page, = person(OWNER, 0)
    names = export_checks.NameCheck(owner_identity.IDENTIFIED, page, _index(*owner), _index(OWNER, *others), True)
    monkeypatch.setattr(export_checks, "name_check", lambda _root, _texts: names)


def test_the_names_that_a_pack_holds_are_told(harbour, monkeypatch):  # noqa: F811
    """Catches a core that exports the name of another person and does not say so, and one that lets out the name of the owner."""
    harbour.write({**person(OWNER, 920, front="self: true\n"), **person(OTHER, 921),
                   **skill("lend", f"Lend it to {OTHER}, and ask {OTHER} for it."), **skill("keep", f"{OWNER} keeps it.")})
    with monkeypatch.context() as patch:
        as_indexed(patch, OTHER)
        told: list[dict[str, Any]] = []
        exported(harbour, "right", {"skills": [page_of("lend")]}, alter=lambda _, leaf: told.extend(leaf["listed"]))
        assert [(item["kind"], item["found"], item["occurrences"]) for item in told] == [("name", OTHER, 2)]
        silent = exported(harbour, "silent", {"skills": [page_of("lend")]},
                          alter=lambda _, leaf: leaf.update(listed=_but(leaf["listed"], "name")))
        as_indexed(patch, OTHER, owner=())
        owned = exported(harbour, "owned", {"skills": [page_of("keep")]})
    audit = audited(harbour.root)
    assert found_in(audit) == ({silent: {save_audit_packs.OTHER_NAMES}, owned: {PYTHON_REFUSES}}, {})
    assert unjudged(audit) == {}


def test_what_changed_since_an_export_is_left_open(harbour, monkeypatch):  # noqa: F811
    """Catches an audit that blames an export for what a later save changed: its zip, a page of it, a word, or whom a name means."""
    word, tools = added_word(harbour), of_tools(harbour)
    harbour.write({**person(OWNER, 920, front="self: true\n"), **skill("lend", f"Lend it to {OTHER}.")})
    exported(harbour, "gone", tools)
    exported(harbour, "replaced", tools)
    exported(harbour, "changed", {"skills": [page_of("hammer")]})
    exported(harbour, "word", {"vocabulary": {"relations": [WORD]}})
    with monkeypatch.context() as patch:
        as_indexed(patch)
        exported(harbour, "named", {"skills": [page_of("lend")]})
    time.sleep(0.01)  # the time of a save has no finer unit than a millisecond
    folder = harbour.root / kbdir.managed_join("_Packs/exports")
    (folder / "gone-1.0.0.zip").unlink()
    (folder / "replaced-1.0.0.zip").write_bytes((folder / "changed-1.0.0.zip").read_bytes())
    harbour.write({**skill("hammer", "Keep it cleaner."), **person(OTHER, 921)})
    word.touch()
    audit = audited(harbour.root)
    assert found_in(audit) == ({}, {"changed_since": 1, SETTINGS_CHANGED: 1})
    assert unjudged(audit) == {save_audit_packs.REPLACED: 2, save_audit_packs.NAMES: 1}


def test_a_page_that_the_vault_keeps_from_its_owner_is_found(harbour):  # noqa: F811
    """Catches a core that exports a page which the vault's rules exclude, and an audit that applies a later rule to it."""
    token = exported(harbour, "saw", of_tools(harbour))
    rules = access.access_config_path(harbour.root)
    rules.write_text("excluded:\n  - Skills\n", encoding="utf-8")
    later = audited(harbour.root)
    assert (found_in(later), unjudged(later)) == (({}, {}), {save_audit_packs.ACCESS: 1})
    before = time.time() - 3600
    os.utime(rules, (before, before))
    assert found_in(audited(harbour.root)) == ({token: {save_audit_packs.WITHHELD}}, {})
