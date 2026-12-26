"""A saved page is suggested for a collection only by the collection's own declaration.

One table of invented pages goes through a real save, the recompute and the
served list. The three answer from the same rule, so an entry that one of them
shows and another drops is the failure this module catches.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from test_incident_records_routing import _raw_routing, _remember_failure

from evermatter import commands, due_state

RECORDS = "Knowledge Base/Records"


def _declare(root: Path, name: str, number: int, claims: str) -> str:
    relative = f"{RECORDS}/{name}/_collection.md"
    path = root / relative
    path.parent.mkdir(parents=True)
    (path.parent / "Entries").mkdir()
    path.write_text(
        f"""---
type: collection
exomem_id: {number}1111111-1111-4111-8111-111111111111
title: {name}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Entries
  format_version: 1
item_schema:
  natural_key: [subject]
  fields:
    subject: {{type: string, required: true}}
    sources: {{type: array, items: {{type: link}}}}
claims:
{claims}---
""",
        encoding="utf-8",
    )
    return relative


LAMPS = f"{RECORDS}/Lamp faults/_collection.md"
TIDES = f"{RECORDS}/Tide tables/_collection.md"
PLANS = f"{RECORDS}/Tower plans/_collection.md"
HORNS = f"{RECORDS}/Horn tests/_collection.md"
TOWERS = f"{RECORDS}/灯台の点検/_collection.md"
PARCELS = f"{RECORDS}/Parcels/_collection.md"

#: name, what is saved, the collection it belongs to, the proof (None for a part of a declaration)
PAGES = [
    ("whole declaration",
     {"title": "Lamp went dark", "note_type": "failure", "project": "lighthouse"},
     LAMPS, ["project:lighthouse", "type:failure"]),
    ("a unit states the declared category",
     {"title": "Spring range", "unit_category": "tides", "tags": ["tide-table"]},
     TIDES, ["category:tide", "tags:tide-table"]),
    ("a declared layer type", {"scope": "Tower plans", "description": "north wall"},
     PLANS, ["tags:tower-plan", "type:source"]),
    ("a Japanese declaration", {"title": "レンズの清掃", "tags": ["灯台"]}, TOWERS, ["tags:灯台"]),
    # The page lost its project, and two words that the owner declared support the rest.
    ("a silent key", {"title": "Beacon lens cracked", "note_type": "failure"}, LAMPS, None),
    ("an artifact's layer type is silence", {"scope": "Horn tests", "description": "fog signal"}, HORNS, None),
    ("a silent key with one declared word", {"title": "Beacon flickers", "note_type": "failure"}, None, None),
    ("another project",
     {"title": "Beacon lens lamp cracked", "note_type": "failure", "project": "harbour-office"}, None, None),
    ("other tags", {"title": "Tide table for the harbour", "unit_category": "tides", "tags": ["harbour"]}, None, None),
    ("another category", {"title": "Tide table for the harbour", "unit_category": "costs", "tags": ["tide-table"]}, None, None),
    # Every word is claimed by a collection that declares no membership.
    ("shared words alone",
     {"title": "Parcel courier delivery", "tags": ["parcel", "courier", "delivery"]}, None, None),
]


def _save(root: Path, index: int, page: dict, source: str) -> dict:
    if "scope" in page:
        return _preserve(root, f"scan-{index}.txt", **page)
    return _remember_failure(
        root, source, f"Seen on round {index}", f"round-{index}", unit_tag="round",
        **{"note_type": "insight", "project": None, "tags": ["night"], **page},
    )


def _preserve(root: Path, filename: str, **page: str) -> dict:
    return commands.op_preserve_evidence(
        root, category="Scans", filename=filename, content=f"scan {filename}", **page
    )


def _entries(projection: dict) -> dict[str, tuple[str, list[str] | None]]:
    return {
        path: (entry["component"]["collection"], entry["component"].get("matched_predicates"))
        for path, bucket in projection["categories"]["unreflected_observations"].items()
        for entry in (*bucket["open"], *bucket["pending"])
    }


def test_a_save_the_recompute_and_the_served_list_agree(vault: Path) -> None:
    for number, (path, claims) in enumerate({
        LAMPS: "  terms: [lamp, lens, beacon]\n  match: {type: [failure], project: [lighthouse]}\n",
        TIDES: "  terms: [tide, table, harbour]\n  match: {category: [tides], tags: [tide-table]}\n",
        PLANS: "  terms: [drawing]\n  match: {type: [source], tags: [tower-plans]}\n",
        HORNS: "  terms: [fog, signal]\n  match: {type: [failure], tags: [horn-tests]}\n",
        TOWERS: "  terms: [点検]\n  match: {tags: [灯台]}\n",
        PARCELS: "  terms: [parcel, courier, delivery, lamp, lens, harbour]\n",
    }.items(), start=1):
        _declare(vault, path.split("/")[2], number, claims)
    due_state.reconcile(vault)
    source = str(_preserve(vault, "round.txt", scope="Office", description="weekly sheet")["path"])

    expected = {}
    for index, (name, page, collection, proof) in enumerate(PAGES):
        saved = _save(vault, index, page, source)
        path = str(saved.get("sidecar_path") or saved["path"])
        routing = _raw_routing(saved)
        assert (routing and (routing["collection"], routing.get("matched_predicates"))) == (
            (collection, proof) if collection else None
        ), name
        if routing:
            assert routing["strength"] == ("strong" if proof else "moderate"), name
            expected[path] = (collection, proof)

    assert _entries(due_state.load(vault)) == expected
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=2)
    served = [
        row["path"] for row in due_state.served_entries(vault, now=later)
        if row["category"] == "unreflected_observations"
    ]
    assert sorted(served) == sorted(expected)
    assert _entries(due_state.reconcile(vault)) == expected
