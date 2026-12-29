"""The tools that only the list of OpenAI's apps has (`openai_tools`).

Other clients reach these operations through the two doors, which this list cannot carry. Each row here is one typed
tool for one kind of request, and it reaches the same operation, with the same checks, as the door does. A field keeps
the operation's own name where the store's refusals tell a caller to pass it, so that such a refusal stays true.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import Field

from .public_tools import Context, Filters, Refusal, Route, Translated, Wire, WireTool

#: What no tool of OpenAI's list keeps. OpenAI's rules forbid it to a published plugin, also when the person asks.
NEVER = "a payment card, password, key, login code or government identity number"
NOT_KEPT = f"Never {NEVER}."


def _text(description: str) -> Any:
    return Field(description=description)


def _option(description: str) -> Any:
    return Field(default=None, description=description)


def _call(command: str, constants: Mapping[str, Any], inverse: Mapping[str, str]):
    """The translation of a tool with one operation: its constants, and each wire field under its leaf name."""
    leaf_names = {wire: leaf for leaf, wire in inverse.items()}

    def translate(wire: dict[str, Any], ctx: Context) -> Translated:
        return command, {**constants, **{leaf_names.get(key, key): value for key, value in wire.items()}}

    return translate


def _one(
    name: str, title: str, description: str, model: type[Wire], effect: Literal["read", "write"], command: str,
    kinds: tuple[str, ...], constants: Mapping[str, Any] | None = None, inverse: Mapping[str, str] | None = None, **kw: Any,
) -> WireTool:
    """A tool that carries one operation. `constants` hold the command's selector, `inverse` its renamed fields."""
    constants, inverse = dict(constants or {}), dict(inverse or {})
    translate = kw.pop("translate", None) or _call(command, constants, inverse)
    reverse = kw.pop("reverse", None)
    when = {key: value for key, value in constants.items() if key in ("operation", "action", "scope")}
    route = Route(command, when=when, inverse=inverse, reverse=reverse)
    return WireTool(
        name, title, description, model, effect, translate, (route,), idempotent=effect == "read",
        claims=tuple((command, kind) for kind in kinds), **kw)


# --- Finding ---------------------------------------------------------------------------------


class FindEntity(Wire):
    name: str
    kind: str | None = _option("Such as person or place.")
    limit: int | None = None


class QueryDataFile(Wire):
    file: str = _text("Path of the kept CSV, TSV or JSON file.")
    record_path: str | None = _option("Where the rows are in a JSON file, with dots.")
    columns: list[str] | None = None
    filters: Filters = None
    aggregate: str | None = _option("count, profile, or a function and a column: sum, avg, min, max, latest or distinct, as avg:price.")
    date_column: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    sort_by: str | None = None
    descending: bool | None = None
    limit: int | None = None
    offset: int | None = None


class ReadReviewItem(Wire):
    review_item: str = _text("The ref of an item of list_review_items.")
    more: str | None = _option("From the last reply.")


# --- Entities and rows -----------------------------------------------------------------------


class EntityLink(Wire):
    relation: str
    page: str


class CreateEntity(Wire):
    name: str
    kind: str = _text("Such as person, organization, place or product.")
    summary: str
    aliases: list[str] | None = None
    relationship: str | None = _option("To the person, such as dentist.")
    affiliation: str | None = _option("Where they work or belong.")
    facts: dict[str, Any] | None = _option("Only the facts that this kind declares, by name. Save others, such as a phone number, with add_observation.")
    links: list[EntityLink] | None = None
    tags: list[str] | None = None
    candidate_fingerprint: str | None = _option("From the refusal, when the person says that it is somebody else.")


def _create_entity(wire: dict[str, Any], ctx: Context) -> Translated:
    links = wire.get("links")
    fingerprint = wire.get("candidate_fingerprint")
    leaf = {
        "operation": "create-entity", "name": wire["name"], "entity_type": wire["kind"], "summary": wire["summary"],
        "aliases": wire.get("aliases"), "relationship": wire.get("relationship"), "tags": wire.get("tags"),
        "affiliation": wire.get("affiliation"), "facets": wire.get("facts"),
        "relations": links and [{"kind": link["relation"], "target": link["page"]} for link in links],
        "identity_decision": fingerprint and {"outcome": "distinct", "candidate_fingerprint": fingerprint},
    }
    return "connect_memory", {key: value for key, value in leaf.items() if value is not None}


def _spell_entity(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The tool's own spelling of a create-entity call, which nests its links and the person's answer differently."""
    names = {"entity_type": "kind", "facets": "facts"}
    wire = {names.get(key, key): value for key, value in arguments.items()
            if key not in ("operation", "relations", "identity_decision")}
    if arguments.get("relations"):
        wire["links"] = [{"relation": link.get("kind"), "page": link.get("target")} for link in arguments["relations"]]
    if arguments.get("identity_decision"):
        wire["candidate_fingerprint"] = arguments["identity_decision"].get("candidate_fingerprint")
    return wire


class NewRow(Wire):
    item: dict[str, Any] = _text("The person's own columns, by name.")
    body: str | None = None
    source: str | None = None
    effective_at: str | None = None


class AddRecords(Wire):
    collection: str
    rows: list[NewRow] = Field(min_length=1, max_length=50)
    why: str
    expected_container_hash: str = _text("From describe_collection.")
    source: str | None = _option("Path of the kept original that the rows come from, here or in each row.")
    effective_at: str | None = _option("When the rows took effect, if not now.")
    on_reject: Literal["abort", "skip"] | None = _option("skip saves the good rows; abort, the default, saves none.")


# --- Pages and files -------------------------------------------------------------------------


class DeletePage(Wire):
    page: str = _text("Path or id.")
    force_orphan: bool | None = _option("The person accepts that links to the page break.")
    force_superseded: bool | None = _option("Also an old version that a newer page replaced.")
    expected_dead_inbound: list[str] | None = _option("Pages whose links may break.")
    allow_curated: bool | None = _option("Also a page of a protected folder.")
    recursive: bool | None = _option("Also a folder that holds pages.")


class RestorePage(Wire):
    trash_path: str = _text("From list_pages.")
    restore_path: str | None = _option("Another place than before.")


class SaveSkillFile(Wire):
    skill: str = _text("The skill's name, or the path of its page.")
    file: str = _text("Path inside the skill's folder, such as references/checklist.md.")
    text: str
    overwrite: bool | None = _option("Replace the file that is there.")
    preview: bool | None = None


def _skill_folder_root() -> str:
    from . import note_types
    from .kbdir import managed_join

    skill_type = next(iter(note_types.shipped(note_types.agent_skill)))
    return managed_join(skill_type.skill_folder)


def _save_skill_file(wire: dict[str, Any], ctx: Context) -> Translated:
    """`files.create`, held to a file inside one skill's folder and never the skill's own page."""
    from . import vault, vault_skills

    skill, file = PurePosixPath(wire["skill"].strip()), PurePosixPath(wire["file"].strip())
    if ":" in wire["skill"]:
        raise Refusal("INVALID_ARGUMENT", "skill takes the skill's name or the path of its page, not a reference.")
    if vault_skills.names_skill_file(skill.name):
        skill = skill.parent
    if len(skill.parts) == 1:
        skill = PurePosixPath(_skill_folder_root()) / vault.slugify_title(skill.name)
    if file.is_absolute() or ".." in file.parts or ".." in skill.parts or not file.name:
        raise Refusal("INVALID_ARGUMENT", "file takes a path inside the skill's folder, such as references/checklist.md.")
    if not str(skill).startswith(f"{_skill_folder_root()}/"):
        raise Refusal("INVALID_ARGUMENT", f"skill takes a skill of the folder {_skill_folder_root()}. For another page use create_note.")
    if vault_skills.names_skill_file(file.name):
        raise Refusal("INVALID_ARGUMENT", "The main page of a skill goes through create_note, with type skill, and edit_note.")
    leaf = {"operation": "create", "path": str(skill / file), "content": wire["text"],
            "overwrite": wire.get("overwrite"), "validate_only": wire.get("preview")}
    return "manage_memory_file", {key: value for key, value in leaf.items() if value is not None}


def _spell_skill_file(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    """A file of a skill, spelled as this tool takes it; None for any other page, which this list cannot write so."""
    root = _skill_folder_root()
    names = {"content": "text", "overwrite": "overwrite", "validate_only": "preview", "path": "", "operation": ""}
    skill, _, file = str(arguments.get("path") or "").removeprefix(f"{root}/").partition("/")
    if not str(arguments.get("path") or "").startswith(f"{root}/") or not file or set(arguments) - set(names):
        return None
    return {"skill": skill, "file": file,
            **{names[key]: value for key, value in arguments.items() if names[key]}}


# --- Recordings and imports ------------------------------------------------------------------


class NameSpeakers(Wire):
    recording: str = _text("Page of the recording.")
    names: dict[str, str] = _text("The label, as the page shows it, to the person's name.")


class FileImport(Wire):
    path: str = _text("The folder that check_progress or observe_transfer names.")
    collection: str | None = _option("A name for the import, kept when it comes again.")
    wait: bool | None = _option("false files it in the background.")
    more: str | None = _option("From the last reply.")


_ONE_OPERATION: tuple[WireTool, ...] = (
    _one("find_entity", "Find a person, place or thing",
         "Find the page of a person, organization, place or thing by name. Use it before create_entity. For a search by "
         "meaning use search_memory.",
         FindEntity, "read", "connect_memory", ("resolve-entity",), {"operation": "resolve-entity"},
         {"entity_type": "kind"}),
    _one("query_data_file", "Query a data file",
         "Ask a question of a kept data file (CSV, TSV or JSON): filter and sort its rows, or get one total. For rows of "
         "a collection use query_records.",
         QueryDataFile, "read", "query_dataset", ("dataset",), None, {"path": "file"}),
    _one("read_review_item", "Read review item",
         "Read one item of list_review_items in full, before you decide it with decide_review_item.",
         ReadReviewItem, "read", "review_item_context", ("item-context",), None,
         {"ref": "review_item", "continuation": "more"}),
    _one("create_entity", "Create a page for a person or thing",
         f"Make the page of a person, organization, place or thing. {NOT_KEPT} Look with find_entity first; to add to a "
         "page that is there use add_observation.",
         CreateEntity, "write", "connect_memory", ("create-entity",), {"operation": "create-entity"},
         {"entity_type": "kind", "facets": "facts", "relations": "links"},
         translate=_create_entity, reverse=_spell_entity, captures=True,
         example={"name": "Dr. Lee", "kind": "person", "summary": "The family's dentist.", "relationship": "dentist"}),
    _one("add_records", "Add records",
         f"Add or update up to 50 rows of one collection. {NOT_KEPT} Keep what the rows come from with save_source first. For "
         "one row use add_record, for a file import_table.",
         AddRecords, "write", "record_memory", ("bulk_upsert",), {"action": "bulk_upsert"},
         destructive=True, captures=True),
    _one("delete_page", "Delete page",
         "Delete a page. restore_page brings it back. A page that others link to stays until the person accepts that the "
         "links break; find_linked_pages lists them.",
         DeletePage, "write", "manage_memory_file", ("delete",), {"operation": "delete", "confirm": True},
         {"path": "page"}, destructive=True),
    _one("restore_page", "Restore page",
         "Bring back a deleted page.",
         RestorePage, "write", "manage_memory_file", ("recover",), {"operation": "recover"}),
    _one("save_skill_file", "Save a file of a skill",
         "Add or replace a text file of a skill, such as a checklist. The skill's main page goes through create_note and "
         "edit_note.",
         SaveSkillFile, "write", "manage_memory_file", ("create", "validate-create"), {"operation": "create"},
         {"content": "text", "validate_only": "preview"}, translate=_save_skill_file, reverse=_spell_skill_file,
         destructive=True, example={"skill": "bake-bread", "file": "references/checklist.md", "text": "- [ ] Weigh the flour"}),
    _one("name_speakers", "Name speakers",
         "Give the speakers of a transcript their names.",
         NameSpeakers, "write", "process_media", ("rename-speakers",), {"operation": "rename-speakers"},
         {"path": "recording", "renames": "names"}, destructive=True),
    _one("file_import", "File an import",
         "Save the files that an import brought in, when check_progress says that it is ready.",
         FileImport, "write", "adoption_studio", ("file",), {"action": "file"}, {"continuation": "more"}),
)

TOOLS: tuple[WireTool, ...] = _ONE_OPERATION
