"""The cases of an export of a pack, as `pack.export` of `manage_memory` asks for it.

Each case makes the parts that it needs, and exports them. The engine answers an export that must first change or be
accepted without a save, and this comparison takes only saves of the engine. So a case accepts what the export lists,
under the ids that `export_checks` gives it, and `native/test_pack_export.py` compares the other answers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from evermatter import owner_identity
from evermatter.domain_packs.export_checks import LISTED, Finding

from .cases import READ, SAVED, Case, Edit, Replies, Step

_WHY = "An invented pack."
#: The example pack of the tests: collections, a skill and a relation that name each other.
_READING = Path(__file__).resolve().parents[2] / "tests/pack_fixtures/reading-list/v1"
_PYTHONS = "Only Python words this refusal and writes this text as YAML, so the core gives the call back."


def listed(kind: str, part: str, found: str) -> str:
    """The id under which an export lists this finding."""
    return Finding(LISTED, kind, part, "", found, "").id


#: What an export lists of a vault whose names it could not look up, whatever is in the pack.
UNCHECKED = (
    listed("names_unchecked", "pack.yaml", "incomplete"),
    *(listed("owner_unchecked", "pack.yaml", state) for state in (
        owner_identity.UNIDENTIFIED, owner_identity.AMBIGUOUS, owner_identity.UNKNOWN)),
)

Given = Callable[[Replies], Any]


def _id(number: int) -> str:
    return f"00000000-0000-4000-8000-0000000f{number:04x}"


def _records(replies: Replies) -> str:
    """The folder of the records. The first step of each case reads a collection that the vault has."""
    return replies[0]["contract"]["path"].rsplit("/", 2)[0]


def _shelf(title: str) -> Given:
    return lambda replies: f"{_records(replies)}/{title}/_collection.md"


def _skill(name: str) -> Given:
    return lambda replies: f"{_records(replies).removesuffix('Records')}Skills/{name}/SKILL.md"


_LOOK = Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": "Harbor deliveries"}}, READ)


def _keep(name: str, number: int, *, body: str | Given = "Keep the tool dry.\n", more: str = "", description: str = "") -> Step:
    """A new skill, whose body may name what the other steps make."""
    def arguments(replies: Replies) -> dict[str, Any]:
        text = body(replies) if callable(body) else body
        return {"operation": "files.create", "arguments": {"path": _skill(name)(replies), "content": (
            f"---\nname: {name}\ndescription: {description or 'Use when a tool is kept.'}\nevermatter_id: {_id(number)}\n"
            f"status: active\n{more}---\n\n{text}")}}

    return Step("manage_memory", arguments, SAVED)


def _collect(title: str, number: int, *, fields: str = "", more: str | Given = "", body: str | Given = "Tools on a shelf.\n",
             text: Given | None = None) -> Step:
    """A new collection."""
    def arguments(replies: Replies) -> dict[str, Any]:
        end, said = (value(replies) if callable(value) else value for value in (more, body))
        manifest = text(replies) if text else (
            f"---\ntype: collection\nexomem_id: {_id(number)}\ntitle: {title}\nsemantic_profile: records\ncollection_version: 1\n"
            "schema_version: 1\nlifecycle: active\nstorage: {strategy: sqlite, source: Items, format_version: 1}\n"
            f"item_schema:\n  natural_key: [tool]\n  fields:\n    tool: {{type: string, required: true}}\n{fields}{end}---\n\n{said}")
        return {"operation": "records.create", "arguments": {
            "manifest_path": _shelf(title)(replies), "manifest_text": manifest, "why": _WHY}}

    return Step("manage_memory", arguments, READ)


def _word(key: str) -> tuple[Step, Step]:
    """A relation that this vault adds."""
    row = {"parent": "supports", "description": "Is a note kept while reading",
           "attributes": {"origins": ["semantic_relation", "collection_link"]}}

    def arguments(replies: Replies) -> dict[str, Any]:
        return {"operation": "schema.save", "arguments": {
            "subject": "relations", "why": _WHY, "proposal": {"upsert": {key: row}},
            "expected_hash": replies[-1]["content_hash"]}}

    look = {"operation": "schema.inspect", "arguments": {"subject": "relations"}}
    return Step("inspect_memory", look, READ), Step("manage_memory", arguments, READ)


def _export(pack: str, *, expect: str = READ, accept: Iterable[str] = (), meanwhile: Sequence[Edit] = (),
            collections: Sequence[Any] = (), skills: Sequence[Any] = (), detail: str | None = None, **more: Any) -> Step:
    # `SAVED` asks for a row or a page as the proof, and an export stores neither. The zip is compared file by file.
    def said(item: Any, replies: Replies) -> Any:
        if isinstance(item, Mapping):
            return {name: said(value, replies) for name, value in item.items()}
        return item(replies) if callable(item) else item

    def arguments(replies: Replies) -> dict[str, Any]:
        chosen = {"version": "1.0.0", "title": "Tool shelf", "description": "Keep the tools.", **more,
                  **({"collections": [said(item, replies) for item in collections]} if collections else {}),
                  **({"skills": [said(item, replies) for item in skills]} if skills else {})}
        return {"operation": "pack.export", **({"detail": detail} if detail else {}), "arguments": {
            "pack": pack, "selection": chosen, "accept": [*UNCHECKED, *accept]}}

    return Step("manage_memory", arguments, expect, meanwhile=meanwhile)


def _reading(part: str, **ids: str) -> Given:
    """A collection of the example pack as a vault holds it, with an id and a storage, and names in place of symbols."""
    def text(replies: Replies) -> str:
        held = (_READING / f"collections/{part}.md").read_text(encoding="utf-8")
        # A new collection can refer to one that stands already, and to no other.
        held = "".join(line for line in held.splitlines(keepends=True) if "'@sessions'" not in line and "'@opinions'" not in line)
        for name, identity in ids.items():
            held = held.replace(f"collection: '@{name}'", f"collection: {identity}")
            held = held.replace(f"[[@{name}]]", f"[[{_shelf(f'Example {name}')(replies)}]]")
        held = held.replace("[[@sessions]]", f"[[{_shelf('Example sessions')(replies)}]]").replace(
            "[[@opinions]]", f"[[{_shelf('Example opinions')(replies)}]]").replace("'@reading'", f"'[[{_skill('reading')(replies)}]]'")
        return held.replace("item_schema:", f"exomem_id: {ids[part]}\nstorage: {{strategy: sqlite, source: Items, format_version: 1}}\n"
                                            "item_schema:", 1)

    return text


def _reading_skill(replies: Replies) -> str:
    text = (_READING / "skills/reading/SKILL.md").read_text(encoding="utf-8").split("---\n\n", 1)[1]
    for name in ("books", "sessions", "opinions"):
        text = text.replace(f"[[@{name}]]", f"[[{_shelf(f'Example {name}')(replies)}]]")
    return text


_BOOKS = {"books": _id(1), "sessions": _id(2), "opinions": _id(3)}
_ADDRESS = "https://tools.example/guide"

CASES = (
    Case("manage_packs/collection", (
        _LOOK, _collect("Tool shelf", 16),
        _export("one-shelf", collections=[_shelf("Tool shelf")]),
        _export("one-shelf", collections=[_shelf("Tool shelf")], detail="full"),  # over the zip of the first one
        _export("one-shelf", collections=[_id(16)], version="1.0.1"),
    )),
    Case("manage_packs/skill", (  # named by its path, its id and its address
        _LOOK, _keep("oil", 17), *(_export(f"oil-{at}", skills=[named]) for at, named in enumerate((
            _skill("oil"), f"evermatter://memory/{_id(17)}", f"exomem://memory/{_id(17)}",
            lambda replies: f"[[{_skill('oil')(replies)}|the skill]]", {"ref": _skill("oil"), "id": "keeper"}))),
    )),
    Case("manage_packs/registry", (
        _LOOK, *_word("vault.oiled_with"), _export("one-word", vocabulary={"relations": ["vault.oiled_with"]}),
    )),
    Case("manage_packs/reading_list", (  # each part names the others
        _LOOK, *_word("vault.reading_note"),
        _keep("reading", 4, body=_reading_skill, description="Use when the user reports finishing a reading session."),
        _collect("Example books", 1, text=_reading("books", **_BOOKS)),
        _collect("Example sessions", 2, text=_reading("sessions", **_BOOKS)),
        _collect("Example opinions", 3, text=_reading("opinions", **_BOOKS)),
        _export("reading-list", collections=[{"ref": _shelf(f"Example {name}"), "id": name} for name in _BOOKS],
                skills=[_skill("reading")], vocabulary={"relations": ["vault.reading_note"]}, capabilities=[{
                    "id": "reading-history", "description": "A library service that reports what you read.", "optional": True,
                    "used_by": ["reading"], "without_it": "Reading sessions come only from what you tell the assistant."}]),
    )),
    Case("manage_packs/accepted", (  # an address, a mark and a literal, which the user accepts
        _LOOK, _collect("Marked shelf", 18, more="views:\n  open:\n    query:\n      filters: [{column: tool, op: eq, value: plane}]\n"),
        _keep("marked", 19, body=f"Read {_ADDRESS} first.\n", more="sensitivity: private\n"),
        _export("marked", collections=[_shelf("Marked shelf")], skills=[_skill("marked")], accept=[
            listed("url", "marked", _ADDRESS), listed("sensitivity", "marked", "private"),
            listed("view_literal", "marked-shelf", "plane")]),
    )),
    Case("manage_packs/again", (  # the page changed, and the new zip takes the place of the earlier one
        _LOOK, _keep("sharpen", 20), _export("again", skills=[_skill("sharpen")]),
        Step("manage_memory", lambda replies: {"operation": "files.append", "arguments": {
            "path": _skill("sharpen")(replies), "content": "Then wipe it.\n"}}, SAVED),
        _export("again", skills=[_skill("sharpen")]),
    )),
    Case("manage_packs/meanwhile_skill", (  # another writer changes the page between the core's plan and its commit
        _LOOK, _keep("polish", 21),
        _export("meanwhile", skills=[_skill("polish")], meanwhile=(
            Edit("Skills/polish/SKILL", "Keep the tool dry.", "Keep the tool bright."),)),
    )),
    Case("manage_packs/pythons", (
        _LOOK, _keep("wax", 22),
        _export("wax", skills=[_skill("wax")], description="Planes\u2028and saws."),
        _export("wax", skills=[_skill("wax"), _skill("wax")], expect="PACK_PART_INVALID"),
    ), python=_PYTHONS),
)
