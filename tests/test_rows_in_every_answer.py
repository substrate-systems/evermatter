"""One stored row, read by a restricted caller through every answer that prints it, on the real commands.

The reader of a row decides its values by the caller's view and puts the marker over an entry. No later pass may drop or
change one: a caller that writes back what it read would erase the owner's value unseen. And no answer may differ
between a page that is withheld and a page that is not there, or a writer could test its guesses.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_subject_records as ledgers
from _hidden_by import hidden_by as hidden_by
from _hidden_by import rule_globs
from test_activate_context_maps import _activate
from test_collection_store_writer import store as store  # noqa: F401
from test_context_catalogue import _built
from test_governance_egress import _external, write_rule, write_scope

from evermatter import commands, lexstore, records_digest
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command

PLANS = "7a7a7a7a-0000-4000-8000-000000007a7a"
RETIRED = "Knowledge Base/Records/Tab/Items/gone.md"
SHEET = "Knowledge Base/Notes/sheet.csv"
KEY = "00000000-0000-4000-8000-0000000000f1"
FIELDS = ("    path: {type: string}\n"
          "    whole: {type: string}\n"
          "    source: {type: string}\n"
          "    beside: {type: string}\n"
          + ledgers.FIELDS
          + "    files: {type: array, items: {type: string}}\n"
          "    sources: {type: array, items: {type: string}}\n")
#: `beside` names a visible page that links the hidden `Alpha note`, so an answer that prints the row hides that name.
TEXT = {"path": "Private/closed", "whole": "Private/closed/plan.md", "source": "Alpha note",
        "beside": "Knowledge Base/Notes/linking.md", "note": "A text that is long enough to have been cut from a page, " * 2}
ROW = {**TEXT, "files": ["plan.md", "Notes/Alpha", "Private/closed/plan.md"], "sources": ["Alpha note", "plain"]}
MARKED = {"whole": "[unavailable]", "files": ["plan.md", "Notes/Alpha", "[unavailable]"]}


def _page(root, name: str, text: str = "Text.", **frontmatter: Any) -> None:
    page = root / name
    page.parent.mkdir(parents=True, exist_ok=True)
    held = "".join(f"{key}: {json.dumps(value)}\n" for key, value in {"type": "insight", **frontmatter}.items())
    page.write_text(f"---\n{held}---\n# A page\n\n{text}\n", encoding="utf-8")


@pytest.fixture
def world(store, monkeypatch, corpus_cache_on):  # noqa: F811
    subject = ledgers.SUBJECT.replace("[note]", "[path, whole, source, beside]")
    lookup = "title_lookup:\n  field: label\n  details: [path, whole, source, beside]\n"
    indexes = "indexes:\n  by_day:\n    keys: [{field: day}]\n  by_label:\n    keys: [{field: label}]\n"
    text = ledgers.ledger_text

    def ledger_text(**options):
        return text(**options)[:-4] + indexes + lookup + "---\n"

    monkeypatch.setattr(ledgers, "ledger_text", ledger_text)
    monkeypatch.setattr(records_digest, "_window", lambda settings, *_: 60.0)  # A slow machine must not lose a block.
    built = ledgers.build(store, monkeypatch, fields=FIELDS, subject=subject, rows=())
    core = "".join(f"    {name}: {{type: string}}\n" for name in
                   ("status", "kind", "lifecycle", "priority", "commitment", "horizon", "health"))
    aims = FIELDS.replace("    status: {type: enum, enum: [settled, provisional]}\n", core)
    plans = text(fields="    title: {type: string, required: true}\n" + aims, subject="").replace(ledgers.LEDGER, PLANS).replace("title: Tab", "title: Aims").replace(
        "semantic_profile: records", "semantic_profile: planning")
    with request_scope(owner_principal()):
        built.create_collection("Knowledge Base/Planning/Aims/_collection.md", plans, why="declare", scaffold=False)
        item = {"label": "r1", "person": ledgers.MARA_REF, "status": "settled", "day": "2026-11-01", **ROW}
        for collection, more in ((ledgers.LEDGER, {}), (PLANS, {"title": "An aim", "status": "planned", "lifecycle": "active",
                                                                     "commitment": "considering", "horizon": "quarter"})):
            first = built.append_record(collection, item={**item, **more, "amount": 30}, item_key=KEY, why="record")
            built.update_record(collection, item_key=KEY, changes={"amount": 40}, why="correct",
                                expected_container_hash=first["after_container_hash"],
                                expected_item_version=first["after_item_hash"])
    built.connection.execute("UPDATE item_rows SET view_path=? WHERE row_id IN (SELECT row_id FROM items WHERE collection_id=?)",
                             (RETIRED, ledgers.LEDGER))
    built.connection.commit()
    _page(built.root, "Knowledge Base/Notes/Withheld/Alpha note.md")
    _page(built.root, "Knowledge Base/Notes/linking.md", "Beside [[Alpha note]].", sources=["[[Alpha note]]"])
    (built.root / SHEET).write_text(",".join(TEXT) + "\n" + ",".join(f'"{value}"' for value in TEXT.values()) + "\n")
    write_scope(
        built.root,
        paths='", "'.join(
            rule_globs(
                built.root,
                "**/closed/**",
                "**/Withheld/**",
                places=("Private/closed", "Private stuff/closed", "Notes/closed", "Notes/Withheld"),
            )
        ),
    )
    write_rule(built.root, ceiling=0)
    ledgers._ready(built, ledgers.LEDGER)
    built.reconcile_views()
    _built(built.root).close()
    lexstore.ensure_fresh(built.root)
    ledgers.publish(built.root)
    return built


def _answers(world) -> dict[str, dict[str, Any]]:
    """The row as each answer prints it."""
    def call(name, **arguments):
        command = next(command for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS) if command.name == name)
        with request_scope(_external()), preview_store(world.root, world.handle):
            return invoke_command(command, world.root, **arguments)

    ledger = {"collection": ledgers.LEDGER}
    history = call("record_memory", action="history", **ledger, natural_key={"label": "r1"})
    context = _activate(world.root, _external(), turn=ledgers.TURN)
    named = _activate(world.root, _external(), turn="Tab")
    return {
        "flat records query": call("record_memory", action="query", **ledger)["rows"][0],
        "typed records query": call("record_memory", action="query", **ledger, query={"version": 1})["rows"][0],
        "flat plan query": call("plan_memory", action="query", collection=PLANS)["rows"][0],
        "history": next(entry["prior"]["values"] for entry in history["revisions"] if entry.get("prior")),
        "title lookup": call("record_memory", action="find_title", title="r1")["matches"][0]["details"],
        "retired item": call("read_memory", path=RETIRED)["store_row"],
        "dataset": call("query_dataset", path=SHEET)["rows"][0],
        "context, newest of a subject": context["subject_records"]["entries"][0]["newest"][0]["values"],
        "context, records": next(entry["rows"][0]["values"] for entry in named["records"]["entries"]
                                 if entry["collection"]["title"] == "Tab"),
    }


def test_every_answer_prints_a_row_as_its_reader_left_it(world):
    absent = _answers(world)
    _page(world.root, "Private/closed/plan.md")
    assert _answers(world) == absent
    read = {name: value for name, value in {**ROW, **MARKED}.items() if name != "note"}  # A context cuts a long text.
    found = {answer: {name: row[name] for name in read if name in row} for answer, row in absent.items()}
    assert found == {answer: {name: read[name] for name in held} for answer, held in found.items()}
    # Each answer prints the fields that the later passes would judge.
    assert {answer for answer, held in found.items() if not {"path", "whole", "source"} <= set(held)} == set()
    whole = {answer for answer, held in found.items() if {"files", "sources"} <= set(held)}
    assert whole == {"flat records query", "typed records query", "flat plan query", "history",
                     "retired item"}
