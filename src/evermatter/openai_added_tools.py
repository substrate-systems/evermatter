"""The tools that only the list of OpenAI's apps has (`openai_tools`).

Other clients reach these operations through the two doors, which this list cannot carry. Each row here is one typed
tool for one kind of request, and it reaches the same operation, with the same checks, as the door does. A field keeps
the operation's own name where the store's refusals tell a caller to pass it, so that such a refusal stays true.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import Field

from . import collection_changes, vault
from .governance.principal import OWNER_AUDIENCE
from .kbdir import managed_join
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
    # nosemgrep: ep-word-membership -- the selector fields of this package's own commands, a closed set.
    when = {key: value for key, value in constants.items() if key in ("operation", "action", "scope")}
    route = Route(command, when=when, inverse=inverse, reverse=reverse, derived=frozenset(constants.keys() - when.keys()))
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
    facts: dict[str, Any] | None = _option("By name. A name that this kind does not declare is refused with the names that it has. Save others, such as a phone number, with add_observation.")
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
    page: str = _text("Its path, from read_page.")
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


class CancelImport(Wire):
    id: str


class FinishKeptSave(Wire):
    save_id: str = _text("From the reply that kept it.")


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
         f"Add or update several rows of one collection in one call, up to 50. {NOT_KEPT} Keep what the rows come from with "
         "save_source first, also the person's own words. For one row use add_record.",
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
    _one("cancel_import", "Cancel an import",
         "Stop a running import of a folder. What is already in stays.",
         CancelImport, "write", "adoption_studio", ("cancel",), {"action": "cancel"}, {"run_id": "id"}, destructive=True),
    _one("finish_kept_save", "Finish a kept save",
         "Finish a save that was kept but did not go through, as it was made. To change it, make the save again.",
         FinishKeptSave, "write", "triage_memory", ("redeem-save",), {"action": "redeem-save"}, {"ref": "save_id"},
         destructive=True),
)

# --- Tools with a choice ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Way:
    """One choice of a grouped tool: the operation behind it, and the wire fields that it takes, by leaf name."""

    command: str
    kind: tuple[str, ...]
    constants: Mapping[str, Any]
    fields: Mapping[str, str]
    needs: tuple[str, ...] = ()
    #: Shapes the leaf call when a field is not simply renamed, and spells such a call back for a reply that names it.
    shape: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    reverse: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None = None
    #: Leaf fields that the server writes itself, for a tool with a `complete` step.
    derived: frozenset[str] = frozenset()


def _ways_translate(field: str, ways: Mapping[str, _Way], pick: Callable[[Mapping[str, Any]], str]):
    """The translation of a grouped tool. It refuses a field that the choice does not take, and names the ones that it needs."""

    def translate(wire: dict[str, Any], ctx: Context) -> Translated:
        choice = pick(wire)
        way = ways[choice]
        sent = {key: value for key, value in wire.items() if key != field}
        subject = f"{field} {choice}" if field else choice
        if stray := sorted(set(sent) - set(way.fields)):
            raise Refusal("INVALID_ARGUMENT", f"{subject} takes no {', '.join(stray)}. It takes {', '.join(way.fields) or 'no other field'}.")
        if missing := tuple(key for key in way.needs if key not in sent):
            raise Refusal("INVALID_ARGUMENT", f"{subject} needs {' and '.join(missing)}.", missing=missing)
        leaf = {**way.constants, **{way.fields[key]: value for key, value in sent.items()}}
        return way.command, way.shape(leaf) if way.shape else leaf

    return translate


def _grouped(
    name: str, title: str, description: str, model: type[Wire], effect: Literal["read", "write"], field: str,
    ways: Mapping[str, _Way], *, pick: Callable[[Mapping[str, Any]], str] | None = None, **kw: Any,
) -> WireTool:
    """A tool that carries a few close operations. `field` holds the person's choice, in the words of a request.

    Every choice only reads or every choice only writes, so that the marks of the tool are true for each call. A tool
    whose other fields say which operation is meant has no choice field; `pick` then reads it from them.
    """
    first = next(iter(ways))
    routes = tuple(
        Route(way.command, when=dict(way.constants), add={field: choice} if field else {}, reverse=way.reverse,
              derived=way.derived,
              inverse={leaf: wire for wire, leaf in way.fields.items() if leaf != wire})
        for choice, way in ways.items())
    return WireTool(
        name, title, description, model, effect,
        _ways_translate(field, ways, pick or (lambda wire: wire.get(field) or first)), routes,
        idempotent=effect == "read",
        claims=tuple((way.command, *kind.split(":")) for way in ways.values() for kind in way.kind), **kw)


def _staged(leaf: dict[str, Any]) -> dict[str, Any]:
    """The state of a folder import: a run by its id, or a staged folder that is being filed, by its path."""
    from .kbdir import IMPORT_STAGE_DIRNAME

    parts = PurePosixPath(leaf.get("run_id") or "").parts
    if IMPORT_STAGE_DIRNAME not in parts:
        return leaf
    folder = PurePosixPath(*parts[parts.index(IMPORT_STAGE_DIRNAME):])
    page = {"after": leaf["after"]} if "after" in leaf else {}
    return {"action": "status", "path": str(folder), "view": "filing", **page}


def _spell_folder_status(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    if set(arguments) - {"action", "run_id", "path", "view", "after"}:
        return None
    subject = arguments.get("run_id") or arguments.get("path")
    page = {"more": arguments["after"]} if arguments.get("after") else {}
    return {"of": "folder_import", **({"id": subject} if subject else {}), **page}


class CheckProgress(Wire):
    of: Literal["upload", "save", "recording", "folder_import"]
    id: str | None = _option("The upload, save or import id that a reply gave, or the page of the recording. Left out, lists what is waiting.")
    more: str | None = _option("For folder_import: next_after of the last reply.")


class ListPages(Wire):
    show: Literal["folder", "deleted"] | None = _option("folder when left out.")
    folder: str | None = _option("The whole memory when left out.")
    recursive: bool | None = _option("Also the folders inside.")
    date: str | None = _option("The day of the deletion, as YYYY-MM-DD.")


class FindLinkedPages(Wire):
    page: str = _text("Path or id.")
    show: Literal["linking_here", "related"] | None = _option("linking_here when left out.")
    limit: int | None = None
    more: str | None = _option("From the last reply.")


class ShowHistory(Wire):
    of: Literal["subject", "record", "plan"]
    subject: str | None = _option("In words.")
    page: str | None = _option("In place of subject.")
    collection: str | None = None
    item: str | None = _option("The id of the row in query_records; for a plan, its plan_id.")
    limit: int | None = None
    more: str | None = _option("From the last reply.")


def _one_subject(leaf: dict[str, Any]) -> dict[str, Any]:
    if ("query" in leaf) == ("path" in leaf):
        raise Refusal("INVALID_ARGUMENT", "of subject takes subject or page, one of the two.")
    return leaf


class DescribeCollection(Wire):
    kind: Literal["records", "plan"] | None = _option("records when left out.")
    collection: str | None = _option("Lists them all when left out.")


class ShowSharing(Wire):
    show: Literal["rules", "one_page", "several_pages"]
    pages: list[str] | None = None
    purpose: str | None = None


def _one_page(leaf: dict[str, Any]) -> dict[str, Any]:
    if len(leaf["path"]) != 1:
        raise Refusal("INVALID_ARGUMENT", "show one_page takes one page in pages. For more use several_pages.")
    return {**leaf, "path": leaf["path"][0]}


def _spell_explain(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    if arguments.get("audience") not in (None, OWNER_AUDIENCE):
        return None
    return {"show": "one_page", **({"pages": [arguments["path"]]} if arguments.get("path") else {}),
            **({"purpose": arguments["purpose"]} if arguments.get("purpose") else {})}


_READS: tuple[WireTool, ...] = (
    _grouped("check_progress", "Check progress",
             "See whether a file arrived, a save went through, a recording is transcribed or an import is done.",
             CheckProgress, "read", "of", {
                 "upload": _Way("transfer_artifact", ("status",), {"operation": "status"}, {"id": "status"}, ("id",)),
                 "save": _Way("review_memory", ("queued-write",), {"mode": "queued-write"}, {"id": "ref"}),
                 "recording": _Way("process_media", ("status",), {"operation": "status"}, {"id": "path"}),
                 "folder_import": _Way("adoption_studio", ("status",), {"action": "status"},
                                       {"id": "run_id", "more": "after"},
                                       shape=_staged, reverse=_spell_folder_status),
             }),
    _grouped("list_pages", "List pages",
             "List the pages of a folder, or the deleted pages that restore_page can bring back. To find a page by what "
             "it says use search_memory.",
             ListPages, "read", "show", {
                 "folder": _Way("manage_memory_file", ("files",), {"operation": "list"},
                                {"folder": "path", "recursive": "recursive"}),
                 "deleted": _Way("manage_memory_file", ("trash-list",), {"operation": "trash-list"}, {"date": "date"}),
             }),
    _grouped("find_linked_pages", "Find linked pages",
             "Pages that link to one page, or pages that it may belong with.",
             FindLinkedPages, "read", "show", {
                 "linking_here": _Way("connect_memory", ("inbound-links",), {"operation": "inbound-links"},
                                      {"page": "path", "limit": "limit", "more": "continuation"}),
                 "related": _Way("connect_memory", ("suggest-links",), {"operation": "suggest-links"},
                                 {"page": "path", "limit": "limit"}),
             }),
    _grouped("show_history", "Show history",
             "How a subject, a row or a plan item changed over time, with its earlier values.",
             ShowHistory, "read", "of", {
                 "subject": _Way("review_memory", ("evolution",), {"mode": "evolution"},
                                 {"subject": "query", "page": "path", "limit": "limit"}, shape=_one_subject),
                 "record": _Way("record_memory", ("history",), {"action": "history"},
                                {"collection": "collection", "item": "item_id", "limit": "limit", "more": "continuation"},
                                ("collection", "item")),
                 "plan": _Way("plan_memory", ("history",), {"action": "history"},
                              {"collection": "collection", "item": "plan_id", "limit": "limit", "more": "continuation"},
                              ("collection", "item")),
             }),
    _grouped("describe_collection", "Describe a collection",
             "How a collection of records, or a plan, is set up: its columns, allowed values, saved overviews and rows "
             "that are held. For the rows use query_records or query_plan_items.",
             DescribeCollection, "read", "kind", {
                 "records": _Way("record_memory", ("inspect",), {"action": "inspect"}, {"collection": "collection"}),
                 "plan": _Way("plan_memory", ("inspect",), {"action": "inspect"}, {"collection": "collection"}),
             }),
    _grouped("show_sharing", "Show sharing",
             "The ids of the active sharing rules, scopes and grants, whether the connected apps can see one page and why, or "
             "how many of several they can see.",
             ShowSharing, "read", "show", {
                 "rules": _Way("govern_memory", ("list",), {"operation": "list"}, {}),
                 # The operation needs an audience, and this list asks about the person's own.
                 "one_page": _Way("govern_memory", ("explain",), {"operation": "explain", "audience": OWNER_AUDIENCE},
                                  {"pages": "path", "purpose": "purpose"}, ("pages",), shape=_one_page,
                                  reverse=_spell_explain),
                 "several_pages": _Way("govern_memory", ("simulate",), {"operation": "simulate", "audience": OWNER_AUDIENCE},
                                       {"pages": "paths", "purpose": "purpose"}, ("pages",)),
             }),
)


class MovePage(Wire):
    page: str = _text("Its path, from read_page.")
    new_path: str | None = None
    kind: str | None = _option("What a kept source is, such as receipt.")
    subject: str | None = _option("What it is about, such as home.")
    reason: str | None = _option("Needed for kind or subject, and to turn a source into evidence.")
    preview: bool | None = None
    preview_digest: str | None = _option("From the preview.")
    preview_run_id: str | None = _option("Reads a preview that takes long.")
    allow_curated: bool | None = _option("Also a page of a protected folder.")


def _pick_move(wire: Mapping[str, Any]) -> str:
    sorts = "kind" in wire or "subject" in wire or "preview_run_id" in wire
    if ("new_path" in wire) == sorts:
        raise Refusal("INVALID_ARGUMENT", "Give new_path, or kind and subject of a kept source: one of the two.")
    if not sorts:
        return "A move"
    return "A preview" if wire.get("preview") or "preview_run_id" in wire else "A new kind or subject"


def _no_preview(leaf: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in leaf.items() if key != "validate_only"}


def _spell_source_preview(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    names = {"path": "page", "source_kind": "kind", "domain": "subject", "reason": "reason", "preview_run_id": "preview_run_id"}
    if set(arguments) - {"operation", *names}:
        return None
    return {**{names[key]: value for key, value in arguments.items() if key in names}, "preview": True}


class SetPageSensitivity(Wire):
    page: str = _text("Its path, from read_page.")
    sensitivity: list[str] | None = _option("Such as identity, health or financial. An empty list clears it.")
    reason: str
    preview: bool | None = None
    revert_record: str | None = _option("Takes back one change, in place of sensitivity: the pointer_write of its reply.")
    expected_hash: str | None = None


class RemoveRecord(Wire):
    collection: str
    record: str | None = _option("The id of the row in query_records.")
    held: str | None = _option("Held id from describe_collection.")
    why: str


def _pick_record(wire: Mapping[str, Any]) -> str:
    if ("record" in wire) == ("held" in wire):
        raise Refusal("INVALID_ARGUMENT", "Give record or held, one of the two.")
    return "A row" if "record" in wire else "A held row"


class TranscribeRecording(Wire):
    recording: str = _text("Path of its page.")
    run: Literal["first", "retry", "again"] | None = _option("first when left out; retry after a fault; again replaces the transcript.")
    languages: list[str] | None = _option("Codes, such as en. Left out, it is detected.")
    diarize: bool | None = _option("Label the speakers.")


def _spoken(leaf: dict[str, Any]) -> dict[str, Any]:
    """One language goes in the field for one, and several go in the field for a recording that switches."""
    languages = leaf.pop("languages", None)
    if not languages:
        return leaf
    return {**leaf, **({"language": languages[0]} if len(languages) == 1 else {"languages": languages})}


def _spell_spoken(choice: str):
    def reverse(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
        if set(arguments) - {"operation", "path", "language", "languages", "diarize"} or not arguments.get("path"):
            return None
        languages = arguments.get("languages") or (arguments.get("language") and [arguments["language"]])
        return {"recording": arguments["path"], "run": choice, **({"languages": languages} if languages else {}),
                **({"diarize": arguments["diarize"]} if arguments.get("diarize") is not None else {})}

    return reverse


_SPOKEN = {"recording": "path", "languages": "languages", "diarize": "diarize"}


class ChangeSharing(Wire):
    do: Literal["undo", "pause", "resume"]
    proposal_id: str | None = _option("For undo, the change to take back: refused when a later one stands.")
    rule_ids: list[str] | None = _option("For pause and resume. show_sharing one_page names the rules of a page.")


_WRITES: tuple[WireTool, ...] = (
    _grouped("move_page", "Move page",
             "Rename or move a page, or put a kept source under the right kind or subject. Links to it follow.",
             MovePage, "write", "", {
                 "A move": _Way("manage_memory_file", ("move", "validate-move"), {"operation": "move"},
                                {"page": "old_path", "new_path": "new_path", "reason": "promotion_reason",
                                 "preview": "validate_only", "preview_digest": "preview_digest",
                                 "allow_curated": "allow_curated"}),
                 "A new kind or subject": _Way("manage_memory_file", ("reclassify",), {"operation": "reclassify"},
                                               {"page": "path", "kind": "source_kind", "subject": "domain", "reason": "reason",
                                                "preview": "validate_only", "preview_digest": "preview_digest"},
                                               ("reason",), shape=_no_preview),
                 "A preview": _Way("manage_memory_file", ("propose-reclassification",),
                                   {"operation": "propose-reclassification"},
                                   {"page": "path", "kind": "source_kind", "subject": "domain", "reason": "reason",
                                    "preview": "validate_only", "preview_run_id": "preview_run_id"}, shape=_no_preview,
                                   reverse=_spell_source_preview),
             }, pick=_pick_move, destructive=True),
    _one("set_page_sensitivity", "Set page sensitivity",
         "Mark how private a page is. The rules of show_sharing decide who then sees it.",
         SetPageSensitivity, "write", "manage_memory_file", ("classify", "validate-classify"), {"operation": "classify"},
         {"path": "page", "validate_only": "preview"}, destructive=True),
    _grouped("remove_record", "Remove record",
             "Take a wrong row out of its collection, or drop one that is held for an answer. Its history stays.",
             RemoveRecord, "write", "", {
                 "A row": _Way("record_memory", ("retract",), {"action": "retract"},
                               {"collection": "collection", "record": "item_id", "why": "why"}),
                 "A held row": _Way("record_memory", ("discard",), {"action": "discard"},
                                    {"collection": "collection", "held": "held", "why": "why"}),
             }, pick=_pick_record, destructive=True),
    _grouped("transcribe_recording", "Transcribe recording",
             "Transcribe a kept recording, try again after a fault, or do it again, such as in another language.",
             TranscribeRecording, "write", "run", {
                 "first": _Way("process_media", ("process",), {"operation": "process"}, _SPOKEN, shape=_spoken,
                               reverse=_spell_spoken("first")),
                 "retry": _Way("process_media", ("retry",), {"operation": "retry"}, {"recording": "path"}),
                 "again": _Way("process_media", ("reprocess",), {"operation": "reprocess"}, _SPOKEN, shape=_spoken,
                               reverse=_spell_spoken("again")),
             }, destructive=True),
    _grouped("change_sharing", "Change sharing",
             "Undo the latest change to the sharing rules, or pause or resume rules. To end one certain rule, pause it. Only "
             "when the person says so.",
             ChangeSharing, "write", "do", {
                 "undo": _Way("govern_memory", ("undo",), {"operation": "undo"}, {"proposal_id": "proposal_id"}),
                 "pause": _Way("govern_memory", ("suspend",), {"operation": "suspend"}, {"rule_ids": "rule_ids"}, ("rule_ids",)),
                 "resume": _Way("govern_memory", ("resume",), {"operation": "resume"}, {"rule_ids": "rule_ids"}, ("rule_ids",)),
             }, destructive=True),
)


# --- Collections, imports, rules and kept saves -----------------------------------------------


class CreatePlan(Wire):
    title: str
    purpose: str | None = None


def _new_plan(leaf: dict[str, Any]) -> dict[str, Any]:
    """The place of a new plan, from its title. `collection_changes.first_plan` writes its manifest."""
    folder = vault.sanitize_title_filename(leaf["title"])
    if not folder:
        raise Refusal("INVALID_ARGUMENT", "title has to be words that can name a folder.")
    return {"action": "create", "manifest_path": managed_join(f"Planning/{folder}/_collection.md"),
            "why": f"start the plan {leaf['title']}"}


def _write_plan(vault_root: Path, wire: Mapping[str, Any], leaf: dict[str, Any]) -> dict[str, Any]:
    return {**leaf, **collection_changes.first_plan(vault_root, wire["title"], wire.get("purpose"))}


def _spell_plan(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """A create names its plan by the folder of its manifest."""
    folder = PurePosixPath(str(arguments.get("manifest_path") or "")).parent.name
    return {"title": folder} if folder else {}


class NewColumn(Wire):
    name: str
    type: Literal["string", "number", "integer", "boolean", "date", "datetime", "link"] | None = None
    required: bool | None = None
    allowed: list[str] | None = _option("Its only values.")


class AllowedValues(Wire):
    column: str
    values: list[str]


class Overview(Wire):
    name: str = _text("As options.view takes it.")
    query: dict[str, Any] = _text("As options.query of query_records. For a plan its filters, columns, sort_by, descending.")


class ChangeCollection(Wire):
    collection: str
    kind: Literal["records", "plan"] | None = _option("records when left out.")
    add_columns: list[NewColumn] | None = None
    retire_columns: list[str] | None = _option("Refused while a row holds a value in it.")
    allowed_values: list[AllowedValues] | None = _option("The whole list for a column.")
    title: str | None = None
    purpose: str | None = None
    why: str
    overview: Overview | None = _option("A question to save for next time.")


_SHAPE = ("add_columns", "retire_columns", "allowed_values", "title", "purpose", "overview")


def _revision(leaf: dict[str, Any]) -> dict[str, Any]:
    if not any(leaf.get(name) for name in _SHAPE):
        raise Refusal("INVALID_ARGUMENT", f"Give what to change: {', '.join(_SHAPE)}.")
    return {name: value for name, value in leaf.items() if name not in _SHAPE}


def _write_revision(vault_root: Path, wire: Mapping[str, Any], leaf: dict[str, Any]) -> dict[str, Any]:
    command = "plan_memory" if wire.get("kind") == "plan" else "record_memory"
    return {**leaf, **collection_changes.revision(vault_root, command, wire["collection"], wire)}


def _spell_revision(kind: str):
    def reverse(arguments: Mapping[str, Any]) -> dict[str, Any]:
        """A revision whose manifest a caller wrote has no typed form, so the call names the collection and the reason."""
        return {**{name: arguments[name] for name in ("collection", "why") if arguments.get(name)}, "kind": kind}

    return reverse


_MANIFEST = frozenset({"manifest_text", "expected_manifest_hash", "expected_container_hash"})
_REVISED = {name: name for name in ("collection", "why", *_SHAPE)}

_SHAPES: tuple[WireTool, ...] = (
    _grouped("create_plan", "Create plan",
             "Start a plan, when query_plan_items finds none that fits. Then use add_plan_item.",
             CreatePlan, "write", "", {
                 "A plan": _Way("plan_memory", ("create",), {"action": "create"}, {"title": "title", "purpose": "purpose"},
                                shape=_new_plan, reverse=_spell_plan, derived=frozenset({"manifest_text"})),
             }, complete=_write_plan),
    _grouped("change_collection", "Change collection",
             "Change how a collection or a plan is set up: its columns, their allowed values, its title or its purpose. Also "
             "keep an overview for next time, such as cheapest first. For rows use edit_record. No column can be renamed.",
             ChangeCollection, "write", "kind", {
                 "records": _Way("record_memory", ("revise",), {"action": "revise"}, _REVISED, ("why",), shape=_revision,
                                 reverse=_spell_revision("records"), derived=_MANIFEST),
                 "plan": _Way("plan_memory", ("revise",), {"action": "revise"}, _REVISED, ("why",), shape=_revision,
                              reverse=_spell_revision("plan"), derived=_MANIFEST),
             }, complete=_write_revision, destructive=True),
)


TOOLS: tuple[WireTool, ...] = (*_ONE_OPERATION, *_READS, *_WRITES, *_SHAPES)
