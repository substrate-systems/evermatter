"""A guess of a withheld path in any property or row field, asked for through every reading command.

A caller that may write some pages can put a path into a property or a row and read it back. No answer may differ between
a page that is withheld at that path and no page at all, and none may print the path from a stored value: whoever prints
one reads it by the caller's view first.
"""

from __future__ import annotations

import inspect
import json
import os
import re
from collections.abc import Iterator
from typing import Any

import pytest
import test_rows_in_every_answer as rows
import test_subject_records as ledgers
from _hidden_by import hidden_by as hidden_by
from test_collection_store_writer import store as store  # noqa: F401
from test_context_catalogue import _built
from test_governance_egress import _external
from test_rows_in_every_answer import world as world  # noqa: F401

from evermatter import commands, lexstore, reserved_paths
from evermatter.collection_store.preview import preview_store
from evermatter.governance import egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command

PAGE, FILE = "Private/closed/plan.md", "Private/closed/scan.pdf"
#: These stay readable as a text, for a withheld and an absent file alike: no file ending, one of data, a spaced folder.
STEM, TABLE, SPACED = "Private/closed/plan", "Private/closed/data.csv", "Private stuff/closed/plan.md"
TEXTS = [STEM, TABLE, SPACED]
#: Guesses inside the managed root, which no answer prints anywhere, prose included.
INNER, INNER_FILE, INNER_STEM = (f"Knowledge Base/Notes/closed/draft{ending}" for ending in (".md", ".pdf", ""))
NOTES = "Knowledge Base/Notes"
#: The guess in each property that a read, a list, a graph or a review prints, and in some that none knows.
PROPERTIES: dict[str, dict[str, Any]] = {
    "references": {
        "evidence_file": FILE, "media_type": "pdf", "evidence": [FILE, PAGE, *TEXTS], "evidences": [PAGE], "sources": [FILE, PAGE, *TEXTS],
        "ingested_into": [PAGE], "supersedes": [PAGE, FILE, *TEXTS], "superseded_by": [PAGE, *TEXTS], "duplicate_of": PAGE,
        "parent_media": FILE, "discussion": [FILE], "transcripts": [FILE], "text_from": PAGE, "evidence_paths": [FILE, PAGE, *TEXTS],
    },
    "words": {
        "tags": [PAGE, FILE, *TEXTS], "project": PAGE, "status": PAGE, "kind": FILE, "aliases": [PAGE], "topics": [FILE], "scope": PAGE,
        "path": PAGE, "source_path": FILE, "url": PAGE, "author": PAGE,
    },
}
_INSIDE = {PAGE: INNER, FILE: INNER_FILE, STEM: INNER_STEM, TABLE: INNER.partition("/")[2], SPACED: INNER_FILE.partition("/")[2]}
for _name in ("references", "words"):
    PROPERTIES[f"{_name}-inside"] = {
        key: [_INSIDE[item] for item in value] if isinstance(value, list) else _INSIDE.get(value, value)
        for key, value in PROPERTIES[_name].items()}
#: Keys that the writer chose: the metadata of a block, and a comment, whose value ends at a space.
KEYED = "\n".join([
    *(f"## Decision\n\n- path: {guess}\n- paths: {guess}\n- plan: {guess}\n- source_path: {guess}\n\nA zebra block.\n" for guess in (PAGE, TABLE, SPACED, INNER, INNER_STEM)),
    *(f"- A tagged line. <!-- {key}:{guess} -->" for guess in (PAGE, TABLE) for key in ("path", "plan")),
])
#: A manifest that is only validated, with a field for each guess: a writer chooses the names of fields.
MANIFEST = ledgers.ledger_text(subject="", fields="    label: {type: string, required: true}\n" + "".join(
    f'    "{guess}": {{type: string}}\n' for guess in (PAGE, *TEXTS, INNER))).replace(ledgers.LEDGER, "9a9a9a9a-0000-4000-8000-000000009a9a")
#: A collection with one page per row, whose inspection counts the values of each field, and with the guess in its terms
#: and in a list of a saved view.
SHELF = "8b8b8b8b-0000-4000-8000-000000008b8b"
SHELF_TEXT = (f"---\ntype: collection\nexomem_id: {SHELF}\ntitle: Shelf\nsemantic_profile: records\ncollection_version: 1\n"
              f'schema_version: 1\nlifecycle: active\nclaims:\n  terms: ["{PAGE}", "{INNER}", shelf]\n'
              "storage:\n  strategy: markdown-items\n  source: Items\n  format_version: 1\n"
              "item_schema:\n  natural_key: [label]\n  fields:\n    label: {type: string, required: true}\n"
              "    whole: {type: string}\n    files: {type: array, items: {type: string}}\n"
              f'views:\n  kept:\n    query:\n      filters: [{{column: whole, op: in, value: ["{PAGE}", "{INNER}", plain]}}]\n---\n')
#: A time with its date, which changes between two calls at midnight, and the number of a request inside an error's text.
_CHANGING = re.compile(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T)?[0-9]{2}(:[0-9]{2})+([.][0-9]+)?|(?<="request_id":")[0-9a-f-]+')
_VOLATILE = re.compile(r"mtime|_id$|surfaced|_at$|response|continuity|generation|as_of|elapsed|_ms$|used_chars|remaining")


def _flat(value: Any, place: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{place}/{key}", None
            yield from _flat(item, f"{place}/{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _flat(item, f"{place}[{index}]")
    else:
        yield place, _CHANGING.sub("<changes>", value) if isinstance(value, str) else value


def _parting(before: Any, after: Any) -> tuple[Any, Any]:
    """Two values from shortly before the place where they part."""
    if not (isinstance(before, str) and isinstance(after, str)):
        return before, after
    at = max(0, len(os.path.commonprefix([before, after])) - 40)
    return before[at:at + 120], after[at:at + 120]


def _call(world, who, name: str, arguments: dict[str, Any]) -> Any:
    command = next(command for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS) if command.name == name)
    try:
        with request_scope(who), preview_store(world.root, world.handle):
            answer = invoke_command(command, world.root, **arguments)
    except Exception as error:  # noqa: BLE001 - the text of an error is an answer too
        answer = {"error": type(error).__name__, "message": str(error)}
    return json.loads(json.dumps(answer, default=str))


def _repeats(question: tuple[str, dict[str, Any]], place: str, guesses: set[str]) -> bool:
    """Whether the answer may name one of `guesses` at `place`: the question is about that very path, or the place is the
    field that repeats the argument, a warning about it or the sentence that an operation wrote itself."""
    _name, arguments = question
    if guesses & {arguments.get("path"), arguments.get("id")}:
        return True
    sent = {name for name, value in arguments.items() if guesses & set(value if isinstance(value, list) else [str(value)])}
    return bool(sent) and (place.partition("[")[0] in ("/message", "/outcome", "/warnings") or place.lstrip("/").partition("[")[0] in sent)


def _with_a_guess_beside(asked: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Each question about a page or a collection that holds guesses, once more for each path argument that it leaves
    out, with a guess in it: a command may repeat an argument that it does not use."""
    more = []
    for name, arguments in asked:
        about = str(arguments.get("path") or arguments.get("collection") or "")
        if about.startswith(f"{NOTES}/guess-") or "collection" in arguments:
            inside = "-inside" in about
            guesses = [INNER] if inside else [PAGE] if about.startswith(NOTES) else [PAGE, INNER]
            more += [(name, {**arguments, role.argument: guess if not role.value_kind.endswith("-list") else [guess]})
                     for role in reserved_paths.path_roles_for_command(name)
                     if role.argument not in arguments and role.value_kind != "ref"  # A path is no reference to an identity.
                     for guess in guesses]
    return more


def _questions(world) -> list[tuple[str, dict[str, Any]]]:
    asked: list[tuple[str, dict[str, Any]]] = []
    # A page that holds the guesses, and then each guess itself.
    for name, page in (*((name, f"{NOTES}/guess-{name}.md") for name in PROPERTIES), ("page", PAGE), ("spaced", SPACED), ("table", TABLE), ("inner", INNER)):
        asked += [("read_memory", {"path": page, "links": True, "units": True, "history": True}), ("get", {"path": page}),
                  ("get", {"path": page, "frontmatter_only": True}), ("fetch", {"id": page}), ("graph_context", {"path": page}),
                  ("find", {"query": f"guess-{name} zebra", "detail": "full"}), ("evolution", {"path": page}),
                  ("provenance_report", {"path": page}), ("suggest_links", {"path": page}), ("read_media", {"path": page}),
                  ("read_guarded_note", {"path": page}),
                  *(("connect_memory", {"operation": operation, "path": page}) for operation in
                    ("context", "graph-context", "inbound-links", "suggest-links", "suggest-relations"))]
    owned = _call(world, owner_principal(), "review_memory", {"mode": "attention", "limit": 100})
    asked += [("review_item_context", {"ref": item["ref"]}) for item in owned.get("items", []) if "guess-" in str(item.get("path"))]
    asked += [("provenance_report", {}), ("review_memory", {"mode": "provenance", "path": SPACED})]
    asked += [("review_memory", {"mode": mode}) for mode in ("attention", "upkeep", "evolution")]
    asked += [("activate_context", {"turn": turn}) for turn in ("Aims", "zebra words", "Tab", "What is planned?", ledgers.TURN)]
    asked += [("find", {"query": "zebra", "pack": True}), ("find", {"query": "zebra", "result_level": "unit"}),
              ("find", {"query": "", "filters": {"page.type": {"$eq": "insight"}}}), ("search", {"query": "zebra"}),
              ("ask_memory", {"query": "zebra words", "deep": True}), ("ask_memory", {"query": "zebra words", "graph_enrich": True}),
              ("browse_memory", {"path": NOTES}), ("list_directory", {"path": NOTES}), ("overview", {}), ("viewer_map", {}),
              ("read_agenda", {}), ("read_memory", {"path": rows.RETIRED}), ("connect_memory", {"operation": "context", "path": rows.RETIRED})]
    for command, collection in (("record_memory", ledgers.LEDGER), ("plan_memory", rows.PLANS), ("record_memory", SHELF)):
        asked += [(command, {"action": action, "collection": collection}) for action in
                  ("describe", "inspect", "query", "history", "timeline", "aggregate", "coverage", "validate", "views", "relations")]
    asked += [("record_memory", {"action": "query", "collection": ledgers.LEDGER, "query": {"version": 1}}),
              ("record_memory", {"action": "query", "sql": 'SELECT label, whole, files, note FROM "Tab"'}),
              ("record_memory", {"action": "find_title", "title": "r1"}), ("record_memory", {"action": "find_title", "title": "guess"})]
    # Commands that look no page up for a path that they are sent.
    asked += [("connect_memory", {"operation": operation, **words, argument: guess})
              for operation, words in (("resolve-relation", {"query": "supports"}), ("resolve-entity", {"query": "Mara Quillon"}))
              for argument in ("path", "target") for guess in (PAGE, FILE, INNER)]
    asked += [("review_memory", {"mode": mode, "sources": [guess]}) for mode in ("attention", "upkeep") for guess in (PAGE, INNER)]
    # A warning says that the source was skipped.
    asked += [(name, {"sources": [guess]}) for name in ("propose_compilation", "compile_source") for guess in (PAGE, INNER)]
    return asked


def _other_questions(_world) -> list[tuple[str, dict[str, Any]]]:
    """The reading commands that `_questions` leaves out, and the reading operations of commands that also write."""
    asked: list[tuple[str, dict[str, Any]]] = [
        ("attention", {}), ("audit", {}), ("audit", {"detail": "full"}), ("bootstrap", {}), ("list_trash", {}), ("inspect_name_drift", {}),
        ("maintain_memory", {"mode": "audit", "detail": "full"}), ("maintain_memory", {"mode": "fix", "dry_run": True}),
        ("adopt", {"mode": "scan-only"}), ("adopt_vault", {"mode": "scan-only", "response_detail": "full"}), ("manage_faces", {"action": "status"}),
        ("manage_memory_file", {"operation": "list", "path": NOTES, "recursive": True}), ("manage_memory_file", {"operation": "trash-list"}),
        ("process_media", {"operation": "status"}), ("govern_memory", {"operation": "list"}), ("suggest_relations", {"draft_title": "zebra", "draft_body": "zebra words"}),
        *(("schema_memory", {"operation": operation}) for operation in ("infer", "inventory", "census")),
    ]
    for guess in (*(f"{NOTES}/guess-{name}.md" for name in PROPERTIES), PAGE, FILE, TABLE, SPACED, INNER, INNER_FILE):
        asked += [("list_inbound_links", {"target": guess}), ("suggest_relations", {"path": guess}), ("get_video_frames", {"path": guess}),
                  ("query_data", {"path": guess}), ("query_dataset", {"path": guess}), ("process_media", {"operation": "status", "path": guess}),
                  ("compile_source", {"sources": [guess]}), ("propose_compilation", {"sources": [guess]}), ("observe_memory", {"operation": "validate", "path": guess}),
                  ("manage_memory_file", {"operation": "list", "path": guess.rpartition("/")[0]}), ("manage_memory_file", {"operation": "classify", "path": guess}),
                  ("govern_memory", {"operation": "explain", "path": guess}), ("episode_memory", {"action": "material", "about": [guess]})]
    return asked


#: Reading commands that no question asks, each with the reason.
NOT_ASKED = {
    "coordination_status": "it reads the state of the machine, no page",
    "inspect_capture_erasure_policy": "it reads the settings of one capture system, no page",
    "inspect_captured_sources": "it reads the ledger of one capture system, by its own record ids",
    "inspect_source_url": "it takes a web address, no path",
    "observe_transfer": "it reads the state of an import by its id",
    "read_public_page": "it asks a public site and reads no page of the vault",
    "search_public_transcripts": "it asks a public site and takes no path; test_video_research.py checks the saved Source that its reply names",
    "served_context": "it repeats a packet that this caller was served",
    "session_profile": "it takes a repository and a folder of the host; test_every_reading_mode_and_a_closed_folder.py asks it",
}


def test_every_reading_command_is_asked_or_says_why_not():
    readers = {command.name for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS) if command.read_only}
    named = set(re.findall(r'\("([a-z_]+)", \{', inspect.getsource(_questions) + inspect.getsource(_other_questions)))
    asked = named | {command for command in ("record_memory", "plan_memory") if command in readers}
    assert readers - asked - set(NOT_ASKED) == set(), "ask the new command here, or say why not"
    assert not set(NOT_ASKED) - readers


ASKED = {"the-question": _questions, "a-guess-beside": lambda world: _with_a_guess_beside(_questions(world)), "the-other-commands": _other_questions}


@pytest.mark.timeout(900)
@pytest.mark.parametrize("kind", list(ASKED))
def test_no_answer_tells_a_withheld_page_from_none_or_prints_its_path(world, kind):  # noqa: F811
    for name, properties in PROPERTIES.items():
        rows._page(world.root, f"{NOTES}/guess-{name}.md", f"## {PAGE}\n\n- [decision] zebra words #{STEM}\n\nMore zebra words.\n\n{KEYED}", title=f"Guess {name}", **properties)
    whole = {"whole": PAGE, "source": PAGE, "beside": FILE, "note": PAGE, "files": [PAGE, FILE, *TEXTS], "sources": [PAGE, *TEXTS]}
    plan = {"status": "planned", "lifecycle": "active", "commitment": "considering", "horizon": "quarter"}
    items = ((ledgers.LEDGER, {"label": PAGE, "status": "settled", "path": PAGE, **whole}),
             (rows.PLANS, {**plan, "title": PAGE, "label": "titled", "path": PAGE, **whole}),
             *((collection, {**named, "label": f"inside {collection}", "path": INNER, "whole": INNER, "source": INNER_STEM,
                             "beside": INNER_FILE, "note": INNER, "files": [INNER, INNER_FILE], "sources": [INNER]})
               for collection, named in ((ledgers.LEDGER, {"status": "settled"}), (rows.PLANS, {**plan, "title": INNER}))),
             (rows.PLANS, {**plan, "title": "A folder", "label": "folder", "path": "Private/closed"}))
    with request_scope(owner_principal()):
        for number, (collection, item) in enumerate(items):
            world.append_record(collection, item={"person": ledgers.MARA_REF, "day": "2026-12-01", "amount": 5, **item},
                                item_key=f"00000000-0000-4000-8000-0000000000d{number}", why="record")
        world.create_collection("Knowledge Base/Records/Shelf/_collection.md", SHELF_TEXT, why="declare", scaffold=False)
        for number, guess in enumerate((PAGE, INNER)):
            world.append_record(SHELF, item={"label": f"shelf {number}", "whole": guess, "files": [guess]},
                                item_key=f"00000000-0000-4000-8000-0000000000e{number}", why="record")
    for collection in (ledgers.LEDGER, SHELF):
        ledgers._ready(world, collection)
    world.reconcile_views()
    _built(world.root).close()
    lexstore.ensure_fresh(world.root)
    ledgers.publish(world.root)
    asked = ASKED[kind](world)

    def answers() -> list[dict[str, Any]]:
        return [dict(_flat(_call(world, _external(), name, arguments))) for name, arguments in asked]

    # The filter of a caller that may not declare a collection, over the answer of one that may.
    checked = _call(world, owner_principal(), "record_memory", {
        "action": "validate", "manifest_path": "Knowledge Base/Records/Guess/_collection.md", "manifest_text": MANIFEST})

    def names() -> list[str]:
        with request_scope(_external()), preview_store(world.root, world.handle):
            shown = egress.postfilter("record_memory", json.loads(json.dumps(checked)), world.root)
        return sorted(shown["normalized_contract"]["fields"])

    named = names()
    assert {*TEXTS, "label", egress.UNAVAILABLE_REFERENCE} <= set(named) and PAGE not in named
    counted = _call(world, _external(), "record_memory", {"action": "inspect", "collection": SHELF})
    assert egress.UNAVAILABLE_REFERENCE in json.dumps(counted.get("observed_values")) and "closed/" not in json.dumps(counted), counted
    answers()
    # The first round built the caches that a later answer reports on.
    absent = answers()
    for path in (PAGE, SPACED, INNER):
        rows._page(world.root, path, "- A line of the owner. <!-- conv:2026-01-01 -->")
    for path in (FILE, TABLE, INNER_FILE):
        (world.root / path).write_text("a,b\n", encoding="utf-8")
    withheld = answers()
    assert names() == named, "a name of a field tells whether a withheld page has it"

    wrong = []
    for index, question in enumerate(asked):
        before, after = absent[index], withheld[index]
        # The body of a page is prose, in which a path from a folder that the caller cannot see stays as written.
        # A provenance row prints its line and a claim its section, and a reference field shows no such path from any folder.
        printed = {place: text for place, text in after.items()
                   if (re.search(r"Private/closed/(plan\.md|scan\.pdf)|line of the owner", f"{place} {text}")
                       or SPACED in str(text) and re.match(r"/(supersedes|superseded_by|sources|provenance)\b", place))
                   and not re.search("zebra|A tagged line|^Decision: path", str(text)) and not _repeats(question, place, {PAGE, SPACED, FILE})
                   or "closed/draft" in f"{place} {text}" and not _repeats(question, place, {INNER, INNER_FILE})}
        if printed:
            wrong.append(("prints the path", question, printed))
        differs = {place: _parting(before.get(place, "-"), after.get(place, "-")) for place in sorted({*before, *after})
                   if before.get(place, "-") != after.get(place, "-") and not _VOLATILE.search(place)}
        if differs:
            wrong.append(("tells a withheld file from none", question, differs))
    assert wrong == [], "\n".join(f"{kind}: {question} {str(where)[:300]}" for kind, question, where in wrong)
