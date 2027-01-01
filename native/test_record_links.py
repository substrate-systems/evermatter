"""The engine saves the links, the tags and the classes of a row or a plan item as Python does, or gives the save back.

It captures and compares as `test_record_saves` does, on collections whose rows have such fields. The calls that go back
to Python are named below with their reason.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_links.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import call, collection
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_saves import (  # noqa: F401
    PLANNING,
    RECORDS,
    UNDER_WAY,
    Case,
    add,
    change,
    compared,
    edit,
    pages,
    plan,
    replan,
)

from evermatter import structured_collections as collections
from evermatter.collection_store import reference_index, writer

pytestmark = pytest.mark.timeout(900)

PAGE, OTHER, ROW, THIRD, FOURTH, FIFTH = (
    f"00000000-0000-4000-8000-0000000000{number}" for number in ("e1", "e2", "e3", "e4", "e5", "e6"))
NEW, STORED = "evermatter://", "exomem://"
QUAY = f"{NEW}memory/{PAGE}"
PIER = f"{NEW}memory/{OTHER}"


def manifest(number: str, title: str, fields: str, *, key: str = "vessel", more: str = "", profile: str = "records") -> str:
    return f"""---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000{number}
title: {title}
semantic_profile: {profile}
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
{more}item_schema:
  natural_key: [{key}]
  fields:
{fields}---
"""


TEXTS = "{type: array, items: {type: string}}"
MARKS = f"""    vessel: {{type: string, required: true}}
    home: {{type: link}}
    routes: {{type: array, items: {{type: link}}}}
    watch: {{type: object, properties: {{berth: {{type: link}}, hour: {{type: string}}}}}}
    tags: {TEXTS}
    classes: {TEXTS}
    sensitivity: {TEXTS}
    note: {{type: string}}
"""
#: What a manifest says of its rows. Its own tags and classes are none of a row's.
FLOOR = "projects: [Piers, Alpha]\ntags: [Harbor]\nclasses: [Paper]\nsensitivity: [Health, FINANCIAL]\n"
REGISTERS = {
    "Pilots": manifest("a1", "Pilots", MARKS),
    "Pilot papers": manifest("a2", "Pilot papers", MARKS, more=FLOOR),
    # Columns of the same names that mark nothing.
    "Odd marks": manifest("a3", "Odd marks", "    vessel: {type: string, required: true}\n    tags: {type: string}\n"
                                             "    sensitivity: {type: string}\n"),
    # The starting commit took a register of these fields too.
    "Moorings": manifest("a5", "Moorings", "    vessel: {type: string, required: true}\n    home: {type: link}\n    note: {type: string}\n"),
    "Page keys": manifest("a4", "Page keys", "    vessel: {type: link, required: true}\n", key="vessel"),
}
OBJECTS = "{type: array, items: {type: object}}"
CORE = "    title: {type: string, required: true}\n" + "".join(f"    {name}: {{type: string}}\n" for name in saves.CORE)
PLANS = {
    "Harbor plan": manifest("c0", "Harbor plan", CORE + f"    tags: {TEXTS}\n    progress_evidence: {OBJECTS}\n"
                            f"    execution: {OBJECTS}\n    motivation: {TEXTS}\n    results: {{type: array, items: {{type: link}}}}\n",
                            key="title", profile="planning"),
    # An older plan may have both as fields of its own.
    "Pier plan": manifest("c1", "Pier plan", CORE + "    motivation: {type: string}\n    results: {type: string}\n",
                          key="title", profile="planning"),
}

BACK, SHAPE, NAME = "args_unported", "collection_shape", "name_unresolved"
EVIDENCE = [{"collection": QUAY, "role": "progress", "view": "Large crews"}]
WORK = {"kind": "github.pull-request", "ref": "https://example.org/7"}


def pilot(name: str, vessel: str, reason: str | None = None, /, **item: Any) -> Case:
    return add(name, reason, collection="Pilots", item={"vessel": vessel, **item})


def repilot(name: str, vessel: str, reason: str | None = None, /, **changes: Any) -> Case:
    return edit(name, vessel, reason, collection="Pilots", changes=changes)


def some(count: int, namespace: str = "memory") -> list[str]:
    return [f"{NEW}{namespace}/00000000-0000-4000-8000-{number:012x}" for number in range(count)]


CASES = [
    # Links.
    pilot("no_marks", "Heron"),
    pilot("a_page", "Tern", home=QUAY),
    pilot("a_page_as_stored", "Skua", home=f"{STORED}memory/{PAGE}"),
    pilot("a_shouted_scheme", "Knot", home=f"EXOMEM://memory/{PAGE}"),
    pilot("a_record", "Brent", home=f"{NEW}record/{OTHER}/{ROW}"),
    pilot("a_plan_item", "Eider", home=f"{STORED}plan/{OTHER}/{ROW}"),
    pilot("a_page_twice", "Avocet", routes=[PIER, QUAY, f"{STORED}memory/{PAGE}", f"{NEW}record/{OTHER}/{ROW}", QUAY]),
    pilot("no_routes", "Gannet", routes=[], home=None),
    pilot("an_empty_link", "Fulmar", home="", routes=["", QUAY]),
    pilot("in_an_object", "Curlew", watch={"berth": "[[Quay]]", "hour": "9"}),
    # The names of these objects are not in the order of the alphabet.
    pilot("an_object_out_of_order", "Stint", watch={"hour": "9", "berth": "[[Quay]]"}, home=QUAY),
    repilot("another_object_out_of_order", "Stint", watch={"hour": "10", "berth": "Pier"}),
    pilot("by_title", "Dunlin", home="Quay"),
    pilot("by_wikilink", "Dunlin II", home="[[Quay]]"),
    pilot("by_path", "Dunlin III", home="Knowledge Base/Notes/Insights/Quay"),
    pilot("by_two_titles", "Dunlin IV", home="[[Twin]]"),
    pilot("by_no_title", "Dunlin V", home="[[Lost quay]]", routes=["[[Lost quay]]", "Gone", QUAY]),
    pilot("by_a_managed_path", "Dunlin XI", home="[[Notes/Insights/Quay.md]]"),
    pilot("by_a_file_name", "Dunlin XII", home="Twin one", routes=["twin ONE", "QUAY"]),
    pilot("by_a_title_in_other_letters", "Dunlin XIII", home=" étude quai ", routes=["E\u0301tude Quai", "[[ ÉTUDE quai ]]"]),
    pilot("by_a_title_with_a_colon", "Dunlin XIV", home="Quay: the east side"),
    pilot("by_a_path_to_nothing", "Dunlin XLI", home="Notes/Insights/Gone", routes=["Elsewhere/Quay II", "[[Notes/Gone]]"]),
    # Python follows the end of a path for a link in a page, not for a link in a row.
    pilot("by_the_end_of_a_path", "Dunlin XVI", NAME, home="Insights/Quay"),
    pilot("by_a_page_without_an_id", "Dunlin XVII", SHAPE, home="Plain page"),
    # Python keeps the name of a file that is no page, and its reply says nothing of it.
    pilot("by_a_file", "Dunlin XXIV", NAME, home="Knowledge Base/Notes/Insights/Chart.csv"),
    pilot("by_a_managed_file", "Dunlin XXV", NAME, routes=[QUAY, "[[Notes/Insights/Chart.csv]]"]),
    pilot("by_a_file_with_a_page", "Dunlin XXVI", home="Notes/Insights/Scan.pdf"),
    # The service writes a page beside a PDF that nobody captured, and none beside a table.
    pilot("by_a_file_that_got_a_page", "Dunlin XXVIII", home="Notes/Insights/Chart.pdf"),
    pilot("by_a_file_that_is_not_there", "Dunlin XXVII", home="Notes/Insights/Lost.pdf"),
    # The page of a collection is a file without rows of its own in the store.
    pilot("by_the_page_of_a_collection", "Dunlin XXIII", NAME, home="Pilots"),
    pilot("by_an_alias", "Dunlin XVIII", SHAPE, home="[[Quay|the quay]]"),
    pilot("odd_marks_in_a_warning", "Dunlin XIX", home='It\'s "gone"', routes=["it's gone", 'a "gone" one']),
    pilot("more_warnings_than_a_reply_has", "Dunlin XX", home="Gone 1", routes=[f"Gone {number}" for number in range(24)]),
    pilot("more_pages_than_a_reply_has", "Dunlin XXI", routes=[f"{' ' * number}Quay" for number in range(1, 24)]),
    pilot("the_same_title_in_two_fields", "Dunlin XXII", home="Gone", routes=["Gone", "Quay", "Gone", "[[Twin]]", "Quay"]),
    add("a_title_in_a_plain_register", collection="Moorings", item={"vessel": "Heron", "home": "[[Lost quay]]"}),
    edit("a_plain_register_once_more", "Heron", collection="Moorings", changes={"home": "[[Lost quay]]", "note": "Asked."}),
    pilot("a_heading", "Dunlin VI", SHAPE, home="[[Quay#Berths]]"),
    pilot("a_title_in_a_list", "Dunlin VII", routes=[QUAY, "[[Quay]]"]),
    pilot("another_spelling_of_an_id", "Dunlin VIII", SHAPE, home=f"{NEW}memory/{PAGE.upper()}"),
    pilot("blanks_around_a_page", "Dunlin IX", SHAPE, home=f" {QUAY}"),
    pilot("a_key_that_is_no_uuid", "Dunlin X", SHAPE, home=f"{NEW}record/{OTHER}/a%20key"),
    repilot("a_new_link", "Heron", home=PIER, note="Moved."),
    repilot("another_page", "Heron", home=QUAY),
    repilot("the_page_in_the_other_scheme", "Skua", home=QUAY),
    repilot("no_link_left", "Heron", home=None),
    repilot("other_routes", "Avocet", routes=[PIER]),
    repilot("a_new_title", "Avocet", routes=[PIER, "[[Quay]]"]),
    # Python looks for the page of a title again if the call gives it once more.
    repilot("a_kept_title_once_more", "Dunlin V", home="[[Lost quay]]", note="Asked the pilot."),
    repilot("beside_a_kept_title", "Dunlin V", note="Asked the pilot again."),
    repilot("beside_an_odd_id", "Dunlin VIII", SHAPE, note="Asked the pilot."),
    repilot("the_title_of_the_page_it_has", "Dunlin", home="[[Quay]]", note="Once more."),
    repilot("a_title_beside_the_key", "Dunlin II", vessel="Dunlin 2", home="Gone"),
    edit("a_title_in_the_past", "Dunlin III", collection="Pilots", changes={"home": "Twin one"}, effective_at="2026-01-20"),
    change("a_pilot_taken_back", "retract", collection="Pilots", row="Avocet"),
    pilot("a_pilot_who_is_back", "Avocet", home="Quay", routes=["Gone"], tags=["Tide"]),
    add("a_page_as_key", collection="Page keys", item={"vessel": QUAY}),
    add("the_same_page_as_key", BACK, collection="Page keys", item={"vessel": f"{STORED}memory/{PAGE}"}),
    add("a_title_as_key", collection="Page keys", item={"vessel": "[[E\u0301tude Quai]]"}),
    # Tags, classes and sensitivity.
    pilot("tags", "Merlin", tags=["Tide", "tide", "Étude", "z", "9"]),
    pilot("classes", "Osprey", classes=["Paper", "PAPER", "Ink"], tags=[]),
    pilot("no_tags", "Plover", tags=None, classes=None, sensitivity=None),
    pilot("no_class", "Pintail", sensitivity=[]),
    pilot("a_class", "Petrel", sensitivity=["health"]),
    pilot("two_classes", "Petrel II", sensitivity=["financial", "health"], home="Gone"),
    # Python stores a class once and as the registry spells it.
    pilot("a_class_in_other_letters", "Petrel III", SHAPE, sensitivity=["Health"]),
    pilot("a_class_twice", "Petrel IV", SHAPE, sensitivity=["health", "health"]),
    pilot("no_such_class", "Puffin", SHAPE, sensitivity=["a class nobody registered"]),
    pilot("marks_and_links", "Ruff", tags=["Tide"], classes=["Ink"], home=QUAY, routes=[PIER]),
    repilot("other_tags", "Merlin", tags=["Ebb"]),
    repilot("the_same_tags_in_capitals", "Merlin", tags=["EBB"]),
    repilot("tags_taken_away", "Merlin", tags=None),
    repilot("a_new_class", "Merlin", sensitivity=["health"]),
    repilot("beside_a_class", "Petrel", note="Asked the pilot."),
    repilot("a_class_taken_away", "Petrel", SHAPE, sensitivity=[]),
    add("under_a_floor", collection="Pilot papers", item={"vessel": "Heron", "tags": ["Tide"]}),
    add("a_class_and_the_floor", collection="Pilot papers", item={"vessel": "Tern", "sensitivity": ["identity"], "home": "[[Quay]]"}),
    edit("change_under_a_floor", "Heron", collection="Pilot papers", changes={"note": "Seen."}),
    edit("tags_under_a_floor", "Heron", collection="Pilot papers", changes={"tags": ["Ebb", "Alpha"], "classes": ["Ink"]}),
    edit("a_class_beside_the_floor", "Heron", collection="Pilot papers", changes={"sensitivity": ["identity"]}),
    change("taken_back_under_a_floor", "retract", collection="Pilot papers", row="Tern"),
    add("back_under_a_floor", collection="Pilot papers", item={"vessel": "Tern", "sensitivity": ["identity"]}),
    add("columns_that_mark_nothing", collection="Odd marks", item={"vessel": "Heron", "tags": "Tide", "sensitivity": "high"}),
    # Plans.
    plan("an_item", "Dredge the basin"),
    plan("tagged", "Paint the rail", tags=["Pier", "pier", "Étude"]),
    plan("the_most_tags", "Paint the deck", tags=[f"tag {number}" for number in range(32)]),
    plan("a_tag_too_many", "Paint the mast", BACK, tags=[f"tag {number}" for number in range(33)]),
    plan("the_longest_tag", "Paint the hull", tags=["é" * 64]),
    plan("too_long_a_tag", "Paint the keel", BACK, tags=["é" * 64 + "x"]),
    plan("the_same_tag_twice", "Paint the keel", BACK, tags=["pier", "pier"]),
    plan("an_empty_tag", "Paint the keel", BACK, tags=[""]),
    plan("work", "Mend the net", kind="outcome", **UNDER_WAY, execution=[WORK, {**WORK, "label": "The change"}]),
    plan("work_out_of_order", "Mend the rope", execution=[{"ref": "https://example.org/8", "label": "A rope", "kind": "issue"}]),
    replan("other_work_out_of_order", "Mend the rope", changes={
        "execution": [{"ref": "https://example.org/9", "label": "Two ropes", "kind": "issue"}]}),
    plan("the_most_work", "Mend the sail", kind="outcome", **UNDER_WAY, execution=[{"kind": "k" * 64, "ref": "r" * 2048, "label": "l" * 256}, *[WORK] * 15]),
    plan("too_much_work", "Mend the oar", BACK, execution=[WORK] * 17),
    plan("a_kind_in_capitals", "Mend the oar", BACK, execution=[{**WORK, "kind": "Issue"}]),
    plan("too_long_a_kind", "Mend the oar", BACK, execution=[{**WORK, "kind": "k" * 65}]),
    plan("too_long_a_ref", "Mend the oar", BACK, execution=[{**WORK, "ref": "r" * 2049}]),
    plan("too_long_a_label", "Mend the oar", BACK, execution=[{**WORK, "label": "l" * 257}]),
    plan("another_part_of_work", "Mend the oar", BACK, execution=[{**WORK, "note": "x"}]),
    plan("no_ref_of_work", "Mend the oar", BACK, execution=[{"kind": "issue"}]),
    plan("a_reason", "Light the lamp", motivation=[QUAY, f"{STORED}memory/{OTHER}"]),
    plan("the_most_reasons", "Light the pier", motivation=some(16)),
    plan("a_reason_too_many", "Light the deck", BACK, motivation=some(17)),
    plan("a_title_as_reason", "Light the deck", BACK, motivation=["[[Quay]]"]),
    plan("a_row_as_reason", "Light the deck", BACK, motivation=[f"{NEW}record/{OTHER}/{ROW}"]),
    plan("results", "Chart the piles", kind="outcome", **UNDER_WAY, results=[QUAY, f"{NEW}record/{OTHER}/{ROW}"]),
    plan("the_most_results", "Chart the bay", results=some(16)),
    plan("a_result_too_many", "Chart the reef", BACK, results=some(17)),
    plan("a_title_as_result", "Chart the cove", kind="outcome", **UNDER_WAY, results=["[[Lost quay]]"]),
    plan("empty_lists", "Ring the bell", tags=[], progress_evidence=[], execution=[], motivation=[], results=[]),
    plan("evidence", "Count the crews", progress_evidence=EVIDENCE),
    plan("the_most_evidence", "Count the boats", kind="outcome", **UNDER_WAY, progress_evidence=[
        {"view": "é" * 64, "role": "completion", "collection": f"{STORED}memory/{PAGE}"}, *EVIDENCE * 15]),
    plan("too_much_evidence", "Count the nets", BACK, progress_evidence=EVIDENCE * 17),
    plan("another_role", "Count the nets", BACK, progress_evidence=[{**EVIDENCE[0], "role": "result"}]),
    plan("too_long_a_view", "Count the nets", BACK, progress_evidence=[{**EVIDENCE[0], "view": "v" * 129}]),
    plan("no_view", "Count the nets", BACK, progress_evidence=[{"collection": QUAY, "role": "progress"}]),
    plan("a_title_as_evidence", "Count the nets", BACK, progress_evidence=[{**EVIDENCE[0], "collection": "Quay"}]),
    plan("fields_of_its_own", "Watch the tide", collection="Pier plan", motivation="We like it.", results="None yet."),
    replan("set_each", "Dredge the basin", changes={
        "tags": ["Mud"], "execution": [WORK], "motivation": [QUAY], "results": [PIER]}),
    replan("change_each", "Dredge the basin", changes={
        "tags": ["Mud", "Silt"], "execution": [{**WORK, "label": "Dredger"}], "motivation": [PIER], "results": [QUAY, PIER]}),
    replan("empty_two", "Dredge the basin", changes={"tags": [], "results": []}),
    replan("take_each_away", "Dredge the basin", changes={"tags": None, "execution": None, "motivation": None, "results": None}),
    # The scheme alone is no change to Python, which refuses such a call.
    replan("only_another_scheme", "Light the lamp", BACK, changes={"motivation": [f"{STORED}memory/{PAGE}", PIER]}),
    replan("a_title_among_results", "Chart the bay", changes={"results": ["Quay", "Gone"]}),
    replan("the_same_results_by_title", "Chart the bay", BACK, changes={"results": ["[[Quay]]", "Gone"]}),
    replan("the_same_results", "Chart the bay", BACK, changes={"results": [QUAY, "Gone"]}),
    replan("evidence_changed", "Count the crews", changes={"progress_evidence": [{**EVIDENCE[0], "role": "completion"}]}),
    replan("beside_evidence", "Count the crews", changes={"tags": ["Crew"]}),
    replan("evidence_taken_away", "Count the crews", changes={"progress_evidence": None}),
    replan("done_with_results", "Chart the piles", status="completed"),
    replan("done_beside_a_title", "Chart the cove", status="completed"),
    replan("done_without_results", "Mend the net", status="completed"),
    replan("done_as_it_gets_a_title", "Count the boats", changes={"status": "completed", "results": ["Gone"]}),
    replan("done_as_it_loses_its_results", "Dredge the basin", changes={"tags": ["Mud"], "results": ["Gone"]}),
    replan("done_as_it_gets_a_result", "Mend the sail", changes={"status": "completed", "results": [QUAY]}),
]


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch):  # noqa: F811
    async def prepare(server: Client) -> None:
        for title, text in REGISTERS.items():
            await collection(server, f"{RECORDS}/{title}/_collection.md", text, [])
        for name, title, page in (
            ("Quay", "Quay", PAGE), ("Twin one", "Twin", OTHER), ("Twin two", "Twin", ROW), ("Étude", "Étude Quai", THIRD),
            ("East side", "'Quay: the east side'", FOURTH), ("Plain", "Plain page", None), ("Scan.pdf", "Scan", FIFTH),
        ):
            known = "" if page is None else f"exomem_id: {page}\n"
            text = f"---\ntype: insight\n{known}title: {title}\n---\n# {title}\n\n## Berths\n\nNine.\n"
            await asyncio.to_thread(save, vault_root, f"Knowledge Base/Notes/Insights/{name}.md", text)
        for title, text in PLANS.items():
            await call(server, "plan_memory", {"action": "create", "manifest_path": f"{PLANNING}/{title}/_collection.md",
                                               "manifest_text": text, "why": saves.PLAN_WHY})
        # The service writes both some time after the collection or the file is there. Before that they name nothing.
        for page in (RECORDS + "/Pilots/_collection.md", "Knowledge Base/Notes/Insights/Chart.pdf.md"):
            await asyncio.to_thread(saves.until, (vault_root / page).is_file, 60)

    for name in ("Chart.csv", "Chart.pdf", "Scan.pdf"):
        file = vault_root / "Knowledge Base/Notes/Insights" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"%PDF-1.4\n")
    return saves.captured(vault_root, tmp_path / "saves", monkeypatch, CASES, prepare)


#: How far the index of links has come, set before the save.
INDEXED = {
    "ready": "UPDATE item_reference_state SET ready=1",
    "behind": "UPDATE item_reference_state SET ready=0,built_through=0",
    "past_the_row": "UPDATE item_reference_state SET ready=0,built_through=1000000",
    "not_begun": "DELETE FROM item_reference_state",
}


#: What another writer changes between the decision of a save by title and its turn: the page takes another title, a
#: second page takes it, the page takes another id, and a page is saved whose rows are still to come.
RENAMED = {
    "title_gone": "UPDATE wikilink_keys SET title_key='another' WHERE path LIKE '%/East side.md'",
    "title_shared": "UPDATE wikilink_keys SET stem_key='Quay' WHERE path LIKE '%/Plain.md'",
    "id_changed": f"UPDATE identities SET exomem_id='{ROW[:-1]}9' WHERE path LIKE '%/Quay.md'",
    "page_waiting": "INSERT INTO store_derivation_queue(path,revision,operation,queued_at,claim) "
                    "SELECT path,revision,'derive','2026-01-01T00:00:00Z','' FROM store_pages WHERE path LIKE '%/Plain.md'",
}


def _index(path: Path) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT * FROM item_references ORDER BY 1,2,3,4").fetchall()


def _saved(binary: str, folder: Path) -> None:  # noqa: F811
    asked = [binary, "--exact", saves.DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(folder)})  # noqa: S603


def test_a_save_stores_the_links_and_marks_that_python_stores(served, binary):  # noqa: F811
    """Catches a reference in the wrong scheme, a wrong or a missing entry of the index, a row that more or fewer readers
    may see than Python lets see it, an entry of a row that is taken back, a plan past a limit, and a call that the engine
    takes although it is to go back."""
    again = [(name, state) for name in ("a_page_twice", "other_routes", "done_beside_a_title") for state in INDEXED]
    for name, state in again:
        saves._again(served, f"{name}-{state}", name)  # noqa: SLF001
        with closing(sqlite3.connect(served / f"{name}-{state}.sqlite")) as conn, conn:
            assert conn.execute(INDEXED[state]).rowcount > 0
    saves._again(served, "overtaken", "marks_and_links", between=saves.OVERTAKEN["generation"])  # noqa: SLF001
    for name, moved in RENAMED.items():
        saves._again(served, name, "by_title" if name != "title_gone" else "by_a_title_with_a_colon", between=moved)  # noqa: SLF001
    for name in ("file_gone", "file_changed"):
        saves._again(served, name, "by_title")  # noqa: SLF001
        file = served / f"{name}.files/Knowledge Base/Notes/Insights/Quay.md"
        file.unlink() if name == "file_gone" else file.write_text(file.read_text(encoding="utf-8").replace(PAGE, OTHER), encoding="utf-8")
    _saved(binary, served)
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    # Why a link to a file goes back: the engine would say that it names no page, and Python does not.
    told = {name: "links_without_page" in calls[name]["terminal"]["leaf_result"] for name in calls if name.startswith("by_a_") and "file" in name}
    assert told == {"by_a_file_name": False, "by_a_file": False, "by_a_managed_file": False, "by_a_file_with_a_page": False,
                    "by_a_file_that_got_a_page": False, "by_a_file_that_is_not_there": True}

    # Another writer came first, and nothing of the save is left.
    assert json.loads((served / "overtaken.made").read_text(encoding="utf-8")) == {"refused": "conflict"}
    with closing(sqlite3.connect(served / "overtaken.sqlite")) as conn:
        assert conn.execute("SELECT count(*) FROM item_references WHERE row_id NOT IN (SELECT row_id FROM item_rows)").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM item_rows WHERE natural_key LIKE '%Ruff%'").fetchone() == (0,)

    for name in RENAMED:
        assert json.loads((served / f"{name}.made").read_text(encoding="utf-8")) == {"refused": "conflict"}, name
        with closing(sqlite3.connect(served / f"{name}.sqlite")) as conn:
            vessel = calls["by_title" if name != "title_gone" else "by_a_title_with_a_colon"]["args"]["item"]["vessel"]
            assert conn.execute("SELECT count(*) FROM item_rows WHERE instr(natural_key,?)", (json.dumps(vessel),)).fetchone() == (0,), name

    # Another program came to the page's file, and the store does not know of it yet. Python goes by the file.
    for name in ("file_gone", "file_changed"):
        assert json.loads((served / f"{name}.made").read_text(encoding="utf-8")) == {"refused": "name_unresolved"}, name

    for name, state in again:
        made = json.loads((served / f"{name}-{state}.made").read_text(encoding="utf-8"))
        assert "terminal" in made, (name, state, made)
        store, leaf = served / f"{name}-{state}.sqlite", made["terminal"]["leaf_result"]
        with closing(sqlite3.connect(store)) as conn:
            conn.row_factory = sqlite3.Row
            collection_id, key = (leaf["collection_id"], leaf.get("item_key") or leaf["plan_id"])
            row = conn.execute("SELECT row_id FROM item_rows WHERE collection_id=? AND item_key=?", (collection_id, key)).fetchone()[0]
            values = writer.typed_storage.version_values(conn, row, conn.execute(
                "SELECT row_version FROM item_rows WHERE row_id=?", (row,)).fetchone()[0])[0]
        left = _index(store)
        # What Python's own function makes of the same row in the same state.
        with closing(sqlite3.connect(store)) as conn, conn:
            schema = conn.execute("SELECT m.schema_json FROM collection_manifests m JOIN collections c USING(collection_id,manifest_version) "
                                  "WHERE collection_id=?", (collection_id,)).fetchone()[0]
            reference_index.maintain(conn, _Manifest(collection_id, collections._parse_schema(1, json.loads(schema))), row, values)  # noqa: SLF001
        assert left == _index(store), (name, state)
        assert any(entry[-1] == row for entry in left) == (state in ("ready", "past_the_row")), (name, state, left)

    # Each note of a link is in an answer, so that the comparison above said something of it.
    leaves = [calls[case.name]["terminal"]["leaf_result"] for case in CASES if case.reason is None]
    warned = [each.partition(":")[0] for leaf in leaves for each in leaf["warnings"]]
    assert {"LINK_UNRESOLVED", "LINK_AMBIGUOUS"} <= set(warned)
    assert {"links_without_page", "canonical_links", "sensitivity", "no_result_linked"} <= {name for leaf in leaves for name in leaf}

    # Each kind of entry and each mark is there, so that the comparison above said something of it.
    entries = {match.partition(":")[0] for case in CASES if case.reason is None for *_, match, _ in _index(served / f"{case.name}.sqlite")}
    entries |= {match.partition(":")[0] for name, state in again for *_, match, _ in _index(served / f"{name}-{state}.sqlite")}
    assert entries == {"memory", "record", "plan", "unindexed"}
    with closing(sqlite3.connect(served / "tags_under_a_floor.sqlite")) as conn:
        beside = [json.loads(text) for (text,) in conn.execute("SELECT governance_json FROM item_rows")]
    assert {"tags": ["alpha", "ebb"], "classes": ["ink"], "projects": ["alpha", "piers"],
            "sensitivity": ["financial", "health"]} in beside
    assert not any(metadata.get("sensitivity") == [] for metadata in beside)


class _Manifest:
    """What `reference_index.maintain` reads of a manifest."""

    derived = False

    def __init__(self, collection_id: str, schema: collections.ItemSchema) -> None:
        self.collection_id, self.schema = collection_id, schema
