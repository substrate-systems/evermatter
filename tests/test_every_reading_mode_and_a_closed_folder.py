"""Every way to read that the registry declares, asked about folders that `_access.yaml` closes.

Two vaults differ in the files of the closed folders alone. Each reading mode must answer both of them alike, for the
owner and for a restricted caller, when the folders were closed from the start and when they are closed after every mode
has read them. The commands and their modes come from the registry. A new mode is asked without arguments, and the test
fails until one of its questions gives another answer while the folders are open, or `UNMOVED` says why none does.
`test_reading_modes_are_named.py` asks each pull request to name a new mode here, so that this module runs with it.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_derived_identifier_egress as calls
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import mode as store_mode
from _vault_backend import vault_backend as vault_backend
from access_door_calls import PIXEL, PLACES, page_id, pages
from test_access_doors import (
    _COMMANDS,
    LOG,
    _ask,
    _from_the_difference,
    _owner,
    _regraph,
    _scrubbed,
    _twins,
)
from test_derived_identifier_egress import KB, NOTES, _page, _principal

from evermatter import (
    bootstrap_core,
    commands,
    context_views,
    domain_profiles,
    due_state,
    epistemic_graph,
    find,
    find_corpus,
    freshness,
    graph_sync,
    layout,
    lexstore,
    media_jobs,
    review_pass,
    saves_of_days,
    schema,
    semantic_contract,
    unit_corrections,
)
from evermatter import vault as vault_module
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, owner_principal

SECRET = "tidemarkword"
OPEN = f"{NOTES}/lantern.md"
SHUT = f"{NOTES}/Shut/harbour.md"
SOURCE = f"{KB}/Sources/Articles/Shut/tide.md"
PICTURE = f"{KB}/Evidence/Shut/quay.png"
TABLE = f"{KB}/Evidence/Shut/rows.csv"
THROWN = f"{KB}/_trash/2026-01-01/thrown.md"
MOVED = {"path": f"{KB}/Sources/Papers/left.md", "kind": "paper", "domain": None}
LEDGER, PLANS = (PLACES[kind].format("quay").replace("Closed", "Shut") for kind in ("records", "plans"))
REPOSITORY = "github.com/acme/pier"
RULES = "excluded:\n" + "".join(f"  - {place}\n" for place in (
    "Notes/Shut", "Sources/Articles/Shut", "Entities/Organizations/Shut", "Entities/Concepts", "Evidence/Shut", "Skills/shutskill",
    "Records/Shut", "Planning/Shut", "Loose/Shut"))


def _id(number: int) -> str:
    return f"6f1f3a52-3c55-4d0b-9a53-{number:012d}"


def _log(closed: bool) -> str:
    """The log of the saves. Each of the two days has a save of an open page; `closed` adds all that a log can say of the closed ones."""
    text = "# Activity\n\n---\n"

    def entry(at: str, op: str, path: str, body: str = "Saved.", **more: Any) -> None:
        nonlocal text
        text = vault_module.prepend_log_entry(text, date_iso=at, op=op, rel_path_no_ext=path.removesuffix(".md"), body=body, **more)

    def moved(at: str, op: str, verb: str, old: str, new: str) -> None:
        entry(at, op, old if verb == "Trashed" else new, f"{verb} {old!r} → {new!r} via the file tool.")

    thrown, day = f"{NOTES}/Shut/thrown.md", "2025-12-30"
    entry(f"{day}T08:00:00Z", "note", OPEN)
    if closed:
        ledger = page_id(PLACES["records"].format("quay"))
        entry(f"{day}T08:10:00Z", "note", SHUT)
        entry(f"{day}T08:20:00Z", "observe", SHUT, saves_of_days.fact_entry_body("add", None))
        entry(f"{day}T08:30:00Z", "add", SOURCE)
        entry(f"{day}T08:40:00Z", "preserve", f"{PICTURE}.md")
        entry(f"{day}T08:50:00Z", "note", thrown)
        entry(f"{day}T08:55:00Z", "note", f"{NOTES}/Shut/lost.md")
        entry(f"{day}T09:00:00Z", "note", f"{NOTES}/before.md")
        entry(f"{day}T09:10:00Z", "adopt-copy", "Loose/Shut", provenance={
            "version": 1, "import_chunk": "one", "paths": ["Loose/Shut/draft.md", "Loose/Shut/other.txt"]})
        entry(f"{day}T09:20:00Z", "record_memory", LEDGER, "Records " + json.dumps({
            "collection_id": ledger, "item_key": _id(30), "manifest_path": LEDGER, "before_item_hash": None, "after_item_hash": "a" * 64}),
            machine_generated=True)
        text = text.replace("---\n", f"---\n\n## [{day}T09:30:00Z] polish | ./{NOTES}/before\n\n> Saved.\n", 1)  # No operation of today.
        moved(f"{day}T10:00:00Z", "delete_file (trash)", "Trashed", thrown, THROWN)
        moved(f"{day}T10:10:00Z", "move_file", "Moved", f"{NOTES}/before.md", f"{NOTES}/Shut/next.md")
    entry("2025-12-31T08:00:00Z", "edit", OPEN)
    return text


def _shut(backend: str) -> dict[str, str]:
    """The files of the closed folders. Each one holds the word, and stands in a way of its own beside an open page."""
    cases = ("Two", "two") if backend == "file" else ("Two",)  # A store holds no two paths that differ in letter case alone.
    body = (f"{SECRET} is the first line. See [[missing-page]] and [[lantern]].\n\n- [decision] Tide is at noon {SECRET}. ^one\n"
            f"- [fact] Lamp oil {SECRET}. #quays ^two\n\n## Relations\n\n- supports [[{NOTES}/lantern]]\n- lights_up [[{NOTES}/lantern]]\n")
    collections = {path.replace("Closed", "Shut"): text.decode().replace("Closed", "Shut")
                   for kind in ("records", "plans") for path, text in pages(kind, "quay").items()}
    return {
        SHUT: _page("Harbour", body, type="insight", status="active", updated="2020-01-01", tags=["quays", "Harbour-Tag"],
                    exomem_id=_id(1), aliases=["Quay"], project="tides"),
        f"{NOTES}/Shut/twin.md": _page("Shared Title", f"{SECRET} twin.", type="insight", exomem_id=_id(2)),
        f"{NOTES}/Shut/next.md": _page("Next", f"{SECRET} next.", type="insight", supersedes=[f"[[{NOTES}/old]]"], exomem_id=_id(3)),
        f"{NOTES}/Shut/baking.md": _page("Baking", f"## Rules\n\n- [rule] Weigh the {SECRET} before the oven. ^weigh\n",
                                         type="profile", status="active", topics=["health"]),
        **{f"{NOTES}/Shut/deep/part{n}.md": _page(f"Part {n}", f"{SECRET} [[lantern]]", type="insight", status="active") for n in range(4)},
        SOURCE: _page("Tide", f"## Capture\n\n{SECRET} source.", type="source", source_type="article", url="https://example.test/tide", exomem_id=_id(4),
                      moved_from=[MOVED]),
        f"{KB}/Entities/Organizations/Shut/quayco.md": _page(
            "Quayco", f"{SECRET} entity.", type="entity", entity_type="organization", aliases=["Quayside"], exomem_id=_id(5)),
        f"{KB}/Entities/Concepts/slack.md": _page("Slack Water", f"{SECRET} concept.", type="entity", entity_type="concept",
                                                 status="active", aliases=["Still Water"], exomem_id=_id(7)),
        f"{PICTURE}.md": _page("Picture", f"{SECRET} words", type="evidence", evidence_file=PICTURE, original_filename="quay.png", exomem_id=_id(6),
                               binary_sha256=hashlib.sha256(PIXEL).hexdigest(), binary_size=len(PIXEL)),
        PICTURE: "",
        TABLE: f"day,count\n2026-01-01,41\n{SECRET},3\n",
        **{f"{NOTES}/Shut/{folder}/page.md": _page(f"Folder {folder}", f"{SECRET} {folder}", type="insight") for folder in cases},
        f"{KB}/Skills/shutskill/SKILL.md": f"---\nname: shutskill\ndescription: Use for the {SECRET} of the oven.\n---\n\n# Steps\n\nWeigh first.\n",
        "Loose/Shut/draft.md": f"# Loose draft\n\n{SECRET} loose words\n",
        "Loose/Shut/other.txt": f"{SECRET} loose text\n",
        THROWN: _page("Thrown", f"{SECRET} thrown.", type="insight"),
        f"{THROWN}.meta.json": json.dumps({"original_path": f"{NOTES}/Shut/thrown.md", "trashed_at": "2026-01-01T00:00:00+00:00",
                                           "deleted_by": "exomem", "inbound_link_count_at_trash": 0}),
        LOG: _log(closed=True),
        **collections,
    }


def _beside() -> dict[str, str]:
    """The open pages. They name the closed ones by path, by name and by alias, and share an ID, a title and a tag with them."""
    body = (f"See [[harbour]], [[Quayside]] and [[{NOTES}/Shut/harbour]]; also [[next]] and [[tide]].\n\n- [fact] Lantern light. ^l1\n\n"
            f"## Relations\n\n- supports [[{NOTES}/Shut/harbour]]\n- mentions [[{KB}/Entities/Organizations/Shut/quayco]]\n")
    return {
        OPEN: _page("Lantern", body, type="insight", status="active", exomem_id=_id(20),
                    sources=["[[Sources/Articles/Shut/tide]]", "[[Sources/Articles/open]]"]),
        f"{NOTES}/pier.md": _page("Pier", f"Pier words, oven rules, [[{NOTES}/twin2]] and [[{PICTURE}]].\n\n- [decision] Tide is at midnight. ^p1\n",
                                  type="insight", status="active", updated="2020-01-01", tags=["quay", "harbour-tag"], exomem_id=_id(21)),
        f"{NOTES}/old.md": _page("Old", f"Old words, [[{PICTURE}]].", type="insight", exomem_id=_id(22), superseded_by="[[Notes/Shut/next]]",
                                sources=[f"[[{SOURCE}]]"]),
        f"{NOTES}/twin2.md": _page("Shared Title", "Open twin.", type="insight", exomem_id=_id(2)),
        f"{KB}/Sources/Articles/open.md": _page("Open Source", "Open source words.", type="source", source_type="article",
                                                url="https://example.test/open", exomem_id=_id(23), moved_from=[MOVED]),
        f"{KB}/Entities/Organizations/openco.md": _page("Openco", "Open entity.", type="entity", entity_type="organization", exomem_id=_id(24)),
        # The run of the import is longer than any other file in both vaults, so a list of the largest files keeps its order.
        **{f"Loose/open{n}.md": f"# Loose open {n}\n\nOpen words.\n" for n in range(12)},
        f"{KB}/Skills/openskill/SKILL.md": "---\nname: openskill\ndescription: Use for the lamp.\n---\n\n# Steps\n\nLight it.\n",
        f"{KB}/_Schema/contracts/quays.yaml": json.dumps({
            "schema_version": 1, "name": "quays", "scope": {}, "sample_size": 0, "blocks": {}, "relations": {},
            "fields": {"harbourmaster": {"required": True}}}),
        # The product of a repository, whose profile is the closed page about health.
        f"{KB}/_Schema/project-keys.yaml": f"projects:\n  pier:\n    path: Projects/Pier\n    domain: health\n    repositories:\n      - {REPOSITORY}\n",
        f"{KB}/Planning/open.md": _page("Open Planning", "Open planning words.", type="insight"),
        f"{KB}/_trash/2026-01-01/aside.md": _page("Aside", "Open thrown words.", type="insight"),
        LOG: _log(closed=False),
    }


#: What a page is called by: its path, the reference with its ID, its title and its alias. Two open pages, then closed ones.
NAMES = (OPEN, f"{NOTES}/twin2.md", SHUT, f"evermatter://memory/{_id(1)}", f"evermatter://memory/{_id(2)}", "Shared Title", "Quay")
PLACES_TO_LIST = ("", KB, NOTES, "Loose", f"{NOTES}/Shut", f"{KB}/_trash")
MAPS = (context_views.MAP_REF, context_views.UNFILED_REF, context_views.topic_ref("health"))
TURNS = ("What about the harbour and the quay?", f"Which health rule of the oven says {SECRET}?")
DRAFT = {"draft_title": "Pier", "draft_body": "See [[harbour]] and [[Quay]], Quayco and lantern."}
LISTING = {"limit": 50}


def _each(name: str, values: tuple[str, ...], **others: Any) -> list[dict[str, Any]]:
    return [{name: value, **others} for value in values]


def _sections() -> list[dict[str, Any]]:
    return [{}, *_each("profile", ("full", "diagnostics")), *_each("section", tuple(bootstrap_core.accepted_sections()))]


#: The questions of a mode that needs arguments, or that says more with them. Any other mode is asked once without.
QUESTIONS: dict[str, list[dict[str, Any]]] = {
    "ask_memory": [
        {"query": SECRET}, {"query": "harbour quay", "detail": "full"}, {"query": SECRET, "result_level": "unit"},
        {"query": "words", "relation_of": OPEN}, {"query": "words", "tags": ["quays"]}, {"query": "words", "projects": ["tides"]},
        {"query": "loose words", "scope": "all", "widen_outside_kb": True}, {"query": "Shared Title"},
        # The counts of a list of statements: whole, widened, and by the categories in use.
        {"query": "", "result_level": "unit", "list_categories": True},
        {"query": "", "result_level": "unit", "categories": ["decision"], "limit": 1},
        {"query": "", "result_level": "unit", "categories": ["decision"], "limit": 1, "widen_categories": True},
        {"query": "", "result_level": "unit", "categories": ["decisoin"]}],
    "bootstrap": _sections(),
    "activate_context trigger=user_turn": _each("turn", TURNS),
    "activate_context trigger=task_refresh": _each("turn", TURNS[:1]),
    "read_memory": [*_each("path", NAMES, links=True, include_history=True), *_each("path", (*MAPS, THROWN)),
                    {"path": OPEN, "follow_corrections": True, "expand_embeds": True, "units": True}],
    "browse_memory": [*_each("path", PLACES_TO_LIST), {"path": "", "include_hidden": True, "samples": 5, "max_depth": 6},
                      {"path": KB, "mode": "list", "recursive": True}],
    "session_profile": [{"repositories": [REPOSITORY]}],
    "read_guarded_note": _each("path", (SHUT,)),
    "query_dataset": _each("path", (TABLE,)),
    "compile_source": _each("sources", ([SOURCE], [OPEN])),
    "review_item_context": _each("ref", ("<review>", f"evermatter://memory/{_id(1)}", f"evermatter://memory/{_id(20)}")),
    "inspect_source_url": _each("url", ("https://example.test/tide",)),
    **{f"read_media media={media}": _each("path", (PICTURE,)) for media in ("image", "preview", "video", "audio")},
    "process_media operation=status": [{}, {"path": PICTURE}],
    "transfer_artifact operation=download": _each("artifact", (PICTURE,)),
    "episode_memory action=material": _each("about", ([SHUT], [OPEN])),
    **{f"review_memory mode={mode}": [LISTING] for mode in (
        "attention", "activation", "stale", "contradiction", "unprocessed-sources", "relation-debt", "relation-queue", "adoption",
        "plan-progress", "procedure_approvals", "held", "vocabulary")},
    "review_memory mode=audit": [{"detail": "full"}],
    **{f"{command} detail=counts": [{}] for command in ("audit", "maintain_memory", "review_memory")},
    "review_memory mode=item": _each("ref", ("<review>",)),
    "review_memory mode=evolution": [{"query": "harbour"}, *_each("path", (SHUT, f"{NOTES}/old.md"))],
    "review_memory mode=provenance": [{"tag": "quays"}, {"key": "project", "value": "tides"}, {"path": SHUT}, {"path": OPEN}],
    "review_memory mode=compilation": _each("sources", ([SOURCE],)),
    "connect_memory operation=suggest-links": [{"path": OPEN}, DRAFT],
    "connect_memory operation=suggest-relations": [{"path": OPEN}, DRAFT],
    "connect_memory operation=context": _each("path", NAMES),
    "connect_memory operation=graph-context": _each("path", NAMES, depth=2),
    "connect_memory operation=inbound-links": _each("path", NAMES),
    "connect_memory operation=resolve-entity": _each("name", ("slack", "Still Water")),
    "connect_memory operation=resolve-relation": [{"requested_relation": "lights_up", "path": OPEN, "target": "harbour"}],
    "adopt_vault mode=scan-only": [{}, *_each("path", PLACES_TO_LIST, include_hidden=True)],
    **{f"adoption_studio view={view}": [{"run_id": "<run>"}] for view in ("summary", "inventory", "selection", "plan", "outcomes", "stale", "filing", "full")},
    "adoption_studio action=status": [{"run_id": "<run>"}],
    "adoption_studio action=work-item": [{"run_id": "<run>", "sources": ["Loose/Shut/draft.md"]}],
    "maintain_memory mode=audit": [{"detail": "full"}],
    "maintain_memory mode=structured-files": [{"collection": LEDGER}],
    "maintain_memory curation_action=work-item": _each("refs", ([SHUT], [OPEN], [f"evermatter://memory/{_id(1)}"])),
    **{f"manage_memory_file operation={operation}": [{"path": place, "recursive": True, "include_hidden": True} for place in PLACES_TO_LIST]
       for operation in ("list",)},
    "manage_memory_file operation=propose-reclassification": _each("path", (SOURCE,)),
    "govern_memory operation=explain": _each("path", (SHUT, OPEN), audience="external"),
    "govern_memory operation=simulate": [{"paths": [SHUT, OPEN], "audience": "external"}],
    "record_memory action=inspect": [{}, {"collection": LEDGER}],
    **{f"record_memory action={action}": [{"collection": LEDGER} | more] for action, more in (
        ("query", {}), ("history", {"item_key": "x"}), ("find_title", {"title": "x"}))},
    "plan_memory action=inspect": [{}, {"collection": PLANS}],
    **{f"plan_memory action={action}": [{"collection": PLANS} | more] for action, more in (("query", {}), ("history", {"plan_id": "x"}))},
    **{f"schema_memory operation={operation}": [{"name": "quays"}] for operation in ("infer", "validate", "diff")},
    "schema_memory operation=resolve-entity-type": [{"subject": "entity-types", "requested_type": "concept", "query": "Slack Water"}],
}
#: The leaf commands behind the product commands. A product command asks more of the same service.
QUESTIONS |= {
    "find": [{"query": SECRET}], "search": [{"query": SECRET}], "fetch": _each("id", (SHUT, OPEN)), "get": _each("path", NAMES),
    "suggest_links": [DRAFT], "suggest_relations": [DRAFT], "graph_context": _each("path", (SHUT, OPEN)),
    "list_inbound_links": _each("target", (OPEN, SHUT)), "evolution": [{"query": "harbour"}, {"query": "old"}], "provenance_report": _each("path", (SHUT, OPEN)),
    "inspect_saved_days": [{"from_day": "2025-12-30"}, {"from_day": "2025-12-30", "to_day": "2025-12-31"}],
    "propose_compilation": _each("sources", ([SOURCE],)), "query_data": _each("path", (TABLE,)),
    "list_directory": [{"path": NOTES, "recursive": True}], "get_video_frames": _each("path", (PICTURE,)),
}

def _all(reason: str, *modes: str) -> dict[str, str]:
    return dict.fromkeys(modes, reason)


def _of(command: str, name: str, *values: str) -> tuple[str, ...]:
    return tuple(f"{command} {name}={value}" for value in values)


#: The modes that need no argument to answer from the pages.
PLAIN = {
    "attention", "inspect_name_drift", "list_trash", "manage_memory_file operation=trash-list", "memory_settings", "overview",
    "read_agenda", "record_memory detail=full", "review_memory mode=dispositions", "viewer_map",
    *(f"{command} detail={value}" for command in ("audit", "maintain_memory", "review_memory") for value in ("actionable", "full")),
    *_of("maintain_memory", "mode", "backfill-ids", "capture-metadata", "collections-cutover", "collections-store", "fix",
         "reconcile", "rewrite-identity", "rollback-identity", "tag-variants"),
    *(f"{command} output_format={value}" for command in ("plan_memory", "record_memory") for value in ("csv", "json", "markdown")),
    *_of("plan_memory", "hierarchy_mode", "ancestors", "descendants", "none"),
    *_of("plan_memory", "lifecycle", "active", "all", "archived"),
    *_of("schema_memory", "detail", "counts", "keys"), *_of("schema_memory", "operation", "census", "inspect"),
}
#: The modes that answer alike while the folders are open, with the reason. The test asks them after the closing too.
UNMOVED = {
    **_all("it previews or checks a write, and test_access_doors.py asks the writes for each kind of place",
           "create_guarded_note", "supersede_guarded_note", "remember", "edit_memory", "replace_memory",
           *_of("observe_memory", "operation", "validate", "assess", "move", "remove", "supersede", "embed"),
           *_of("manage_memory_file", "operation", "move", "append", "classify", "create"),
           *_of("record_memory", "action", "validate", "import"), *_of("record_memory", "on_reject", "abort", "skip"),
           "plan_memory action=validate"),
    **_all("it reads settings, a definition or the state of the service, and no page",
           "coordination_status", *_of("configure_memory", "context", "coding", "conversation"), "configure_memory action=inspect",
           "record_memory action=describe", *_of("govern_memory", "operation", "list", "vocabulary-request", "vocabulary-status"),
           *_of("manage_packs", "action", "list", "preview"), "maintain_memory mode=maintenance-job",
           *_of("maintain_memory", "mode", "collections-store-adopt-local", "collections-store-export"),
           "inspect_capture_erasure_policy", *_of("observe_transfer", "action", "import_handoff", "status"),
           *_of("review_memory", "mode", "queued-write", "held", "procedure_approvals", "upkeep", "write-advisory-result"),
           *_of("schema_memory", "operation", "history", "inventory", "resolve", "resolve-entity-type",
                "preview", "preview-binding", "propose", "propose-relation")),
    **_all("it reads one record by a key that the service gave out, and these vaults hold none",
           "inspect_captured_sources", *_of("episode_memory", "action", "candidates", "coverage", "inspect", "material"),
           *_of("maintain_memory", "curation_action", "preview", "status"), "transfer_artifact operation=status",
           "adoption_studio view=filing", "review_memory mode=adoption", "served_context"),
    **_all("it needs a part that no test machine has: a signing key, vectors, a store of originals or a model of faces",
           "transfer_artifact operation=download", "review_memory mode=contradiction", "manage_faces action=status",
           *_of("maintain_memory", "mode", "convert-originals", "markdown-originals")),
    "search_public_transcripts": "it asks a public site, which no test does; test_video_research.py closes the folder of a saved video",
    "read_public_page": "it reads a page of a public site and never one of the vault, and a test server holds no key for it",
    "record_memory action=find_title": "it looks up only a collection that indexes its titles",
}
#: The same for a vault with a store.
UNMOVED_IN_A_STORE = {
    "maintain_memory mode=path-variants": "a store refuses two names that differ in capital letters alone",
    "review_memory mode=relation-queue": "it answers there only while no page has an id; test_closed_folders_in_replies.py asks it of such pages",
}


def _choices(command: commands.Command) -> dict[str, set[str]]:
    """The parameters with a closed set of values. `response_detail` alone is none: it shortens one and the same answer."""
    closed = {param.name: set(param.choices) for param in command.params if param.choices and param.name != "response_detail"}
    selector = egress.selector_for_command(command.name)
    if selector is not None:
        closed[selector] = set(egress.selector_registry()[command.name, selector])
    return closed


#: What a parameter goes with. One that is not named here is asked beside each value of its command's own selector.
UNDER = {
    ("maintain_memory", "curation_action"): {"mode": "curation"},
    ("maintain_memory", "detail"): {"mode": "audit"},
    ("review_memory", "detail"): {"mode": "audit"},
    ("schema_memory", "detail"): {"operation": "census", "subject": "relations"},
    ("adoption_studio", "view"): {"action": "status"},
    ("govern_memory", "session_action"): {"operation": "session"},
    ("govern_memory", "backfill_action"): {"operation": "backfill_companion"},
    ("episode_memory", "disposition"): {"action": "disposition"},
    ("manage_faces", "state"): {"action": "set"},
    ("record_memory", "on_reject"): {"action": "import"},
    **{("record_memory", name): {"action": "query", "collection": LEDGER} for name in ("output_format", "detail")},
    **{("plan_memory", name): {"action": "query", "collection": PLANS} for name in ("output_format", "lifecycle", "hierarchy_mode")},
}


def _reading(command: commands.Command, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """The call that leaves the vault as it is: these arguments, or those of their preview. None when it writes."""
    if commands.invocation_writes_outside_writer(command, arguments):
        return None
    previews = ({}, {"validate_only": True}, {"dry_run": True}, {"import_request": {"mode": "preview"}})
    return next((arguments | preview for preview in previews if commands.invocation_is_read_only(command, arguments | preview)), None)


def _modes() -> dict[str, tuple[str, dict[str, Any]]]:
    """Each reading mode by its name: the command, and the value of one parameter with a closed set of values."""
    modes = {}
    for command in {item.name: item for item in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS)}.values():
        choices = _choices(command)
        if not choices and (call := _reading(command, {})) is not None:
            modes[command.name] = (command.name, call)
        selector = egress.selector_for_command(command.name)
        for name, values in choices.items():
            others = [{}] if name == selector or selector is None else [{selector: value} for value in choices[selector]]
            for value in values:
                beside = UNDER.get((command.name, name))
                calls_of = [_reading(command, {**other, name: value}) for other in (others if beside is None else [beside])]
                if call := next((call for call in calls_of if call), None):
                    modes[f"{command.name} {name}={value}"] = (command.name, call)
    return modes


#: The commands that a case of its own asks, so that the shards of a run share the work. The last case asks every other command.
CASES = {
    "registries": {"schema_memory"},
    # A recall comes before the reviews, because it finds the topics that the review of the vocabulary lists.
    "reviews": {"activate_context", "adoption_studio", "audit", "bootstrap", "connect_memory", "maintain_memory", "review_memory"},
    "the rest": None,
}


def _in_case(case: str, command: str) -> bool:
    named = CASES[case]
    return command in named if named is not None else not any(command in names for names in CASES.values() if names)


def _questions() -> Iterator[tuple[str, str, dict[str, Any]]]:
    modes = _modes()
    assert not (unknown := set(QUESTIONS) - set(modes)), f"no such reading mode: {sorted(unknown)}"
    for mode, (command, chosen) in modes.items():
        yield from ((mode, command, chosen | arguments) for arguments in QUESTIONS.get(mode, [{}]))
    for operation in ("infer", "inventory", "census", "inspect", "history", "validate"):
        for subject in sorted(commands._registry_subjects()):
            yield f"schema_memory operation={operation}", "schema_memory", {"operation": operation, "subject": subject}


#: What the two vaults say apart of themselves: a run's name inside an address, how large the files of the service are, how full the
#: disk is, how old a row is, how many steps an index or a log has taken and whether it has caught up, and how much was shown or
#: decided before the folders were closed. A number of files or of pages is compared.
_OWN = re.compile(
    r'adr-\d{8}-[0-9a-f]{8}|"(?:bytes|size_bytes|free_bytes|used_bytes|state|age_seconds|generation|graph_generation|tail_seq|acquire_attempts|commit_seq)": [\d.]+'
    r'|"(?:surfaced|cleared|ref_occurrences)": \d+|"rows": \d+, "state": "current"|"generation": "\d+"|"graph_status": "\w+"')
_SHOWN_BEFORE = re.compile(r'"(?:typed_relation_debt|unregistered_relation)": \{[^}]*\}, ')


def _plain(answer: str) -> str:
    return _OWN.sub("#", _SHOWN_BEFORE.sub("", _scrubbed(answer)))


def _schema(command: str) -> dict[str, Any]:
    """The argument that the service adds to a call."""
    return {"source_schema": schema.load_source_schema(Path(__file__).parent / "fixtures")} if _COMMANDS[command].needs_schema else {}


def _answers(vaults: tuple[Path, Path], held: tuple[dict[str, str], dict[str, str]], case: str, caller: str) -> dict[str, list[tuple[str, dict[str, Any], str, str]]]:
    """The two answers to each question, by mode. `held` gives each vault's own value of a `<name>`."""
    principal = _principal(caller) if caller else owner_principal(surface="mcp")
    told: dict[str, list[tuple[str, dict[str, Any], str, str]]] = {}
    for mode, command, arguments in _questions():
        if not _in_case(case, command):
            continue
        present, absent = (json.dumps(_ask(vault, principal, command, _schema(command) | {
            name: own.get(value, value) if isinstance(value, str) else value for name, value in arguments.items()}), sort_keys=True)
            for vault, own in zip(vaults, held, strict=True))
        told.setdefault(mode, []).append((command, arguments, present, absent))
    return told


def _held(vaults: tuple[Path, Path]) -> tuple[dict[str, str], dict[str, str]]:
    """The import run of each vault, and the review item of the closed page, which the first vault alone has."""
    runs = [_owner(vault, "adoption_studio", {"action": "start", "path": "Loose"})["run_id"] for vault in vaults]
    items = _owner(vaults[0], "review_memory", {"mode": "attention", **LISTING})["items"]
    review = next(item["ref"] for item in items if item["path"] == SHUT)
    return tuple({"<run>": run, "<review>": review} for run in runs)


def _faults(when: str, vaults: tuple[Path, Path], held: tuple[dict[str, str], dict[str, str]], case: str) -> list[str]:
    faults = []
    for caller in ("", "external"):
        for mode, answers in _answers(vaults, held, case, caller).items():
            for _command, arguments, present, absent in answers:
                if _plain(present) != _plain(absent) or SECRET in present.replace(json.dumps(arguments), "").replace(json.dumps(arguments, sort_keys=True), ""):
                    faults.append(f"{when}, {caller or 'owner'}: {mode} {arguments}\n  present: {_from_the_difference(_plain(present), _plain(absent))}"
                                  f"\n  absent: {_from_the_difference(_plain(absent), _plain(present))}")
    return faults


def _with_pictures(vaults: tuple[Path, Path]) -> None:
    """A picture that can be shown, a failed one of the closed folder and one beside it, for the status of the media work."""
    (vaults[0] / PICTURE).write_bytes(PIXEL)
    for vault, folders in zip(vaults, (("Evidence", "Evidence/Shut"), ("Evidence",)), strict=True):
        store = media_jobs.MediaJobStore(vault)
        for folder in folders:
            picture = vault / KB / folder / f"lamp-{folder[9:]}.png"
            picture.write_bytes(b"x")
            store.enqueue(media_jobs.MediaJob(picture, picture.with_name(f"{picture.name}.md"), "image", do_ocr=True))
            assert store.mark(store.claim_next(), media_jobs.FAILED, f"no text in {picture.name}")


def _seen_by_the_service(vault: Path) -> None:
    """What the watcher and the upkeep of a running service do. Without it the map of the graph and the relation queue only answer "not yet"."""
    due_state.reconcile(vault)  # The items that wait for the person are counted from it.
    if store_mode.store_mode_for_reads(vault):
        return
    for scope, pages_of in (("vault", vault_module.walk_vault_md(vault)), ("kb", find_corpus.walk_md(vault / KB))):
        freshness.seed(vault, scope, [(str(page), freshness.stat_signature(page)) for page in pages_of])
    with library_scope():
        assert epistemic_graph.EpistemicGraphIndex(vault).available()
        find.evict_resolver_caches(vault)
        find.recall_resolver_snapshot(vault)
        semantic_contract.build_corpus_context(vault)


def _count(vaults: tuple[Path, Path]) -> None:
    """The kept counts of the audit, which the worker of a running service makes. Without them `detail=counts` says "unavailable"."""
    for vault in vaults:
        counted = review_pass._compute_counts(vault)
        assert counted is not None and review_pass._publish_counts(review_pass._Worker(vault), counted)


def _set(vaults: tuple[Path, Path], rules: str, *, derived: bool) -> None:
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(rules, encoding="utf-8")
        if derived:
            _regraph(vault)  # It empties the caches of the process, so the watchers look at both vaults after it.
        elif not store_mode.store_mode_for_reads(vault):
            # The graph file answers "not yet" until it has followed the rules. Every other copy is from before.
            graph_sync.await_active_rebuild(vault)
            with library_scope():
                epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    for vault in vaults:
        if derived:
            _seen_by_the_service(vault)
        if derived or not store_mode.store_mode_for_reads(vault):
            lexstore.ensure_fresh(vault)  # Else a busy machine answers one vault before its word index has caught up.


@pytest.mark.timeout(900)
@pytest.mark.parametrize("case", CASES)
def test_no_reading_mode_tells_a_closed_folder_from_none(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vault_backend: str,  # noqa: F811
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(calls, "_reset", lambda: None)  # A running service keeps what it holds between two calls.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)  # A busy machine overruns the shipped limits.
    monkeypatch.setattr(domain_profiles, "SESSION_REPLACEMENT_SECONDS", 30.0)
    vaults = _twins(tmp_path, "readonly: []\n", _shut(vault_backend), _beside())
    _with_pictures(vaults)
    # The layout of a vault stays as it is from here, so it is read once: each look at it opens the store, and a call takes many.
    monkeypatch.setattr(layout, "managed_of", functools.cache(layout.managed_of))
    _set(vaults, "readonly: []\n", derived=True)
    held = _held(vaults)
    if _in_case(case, "audit"):
        _count(vaults)
    open_answers = _answers(vaults, held, case, "")
    moved = {mode for mode, answers in open_answers.items() if any(_plain(one) != _plain(other) for *_, one, other in answers)}
    _set(vaults, RULES, derived=False)
    faults = _faults("closed later", vaults, held, case)
    _set(vaults, RULES, derived=True)
    if _in_case(case, "audit"):
        _count(vaults)
    faults += _faults("closed before the indexes were made", vaults, held, case)
    assert not faults, f"{len(faults)} answers\n" + "\n\n".join(faults)
    unmoved = {mode for mode in {*UNMOVED, *(UNMOVED_IN_A_STORE if vault_backend == "store" else ())} if _in_case(case, mode.split()[0])}
    assert not (blind := set(open_answers) - moved - unmoved), f"ask what tells the open folder, or say why nothing does: {sorted(blind)}"
    assert not (gone := unmoved - set(open_answers)), f"no such reading mode: {sorted(gone)}"
