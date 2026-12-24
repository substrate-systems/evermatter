"""The engine finds the collection of a saved page as `collection_claims.route_page` does.

Invented collections declare which pages are theirs, and their rows repeat some values. Each page goes through both
sides, and so does each text whose words they compare.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_note_routing.py``. It needs the engine's test binary, as
`test_note_plans.py` does.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import subprocess
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_note_plans import binary  # noqa: F401

from evermatter import collection_claims, due_state, record_governance, save_state_notes

DRIVER = "note::proof::route_the_pages"
#: Each text splits, folds or drops its words by another rule.
TEXTS = [
    "", " ", "a", "ab", "The Tide and its Tables", "tide-tables_and  buoys", "Buses, boxes & buzzes",
    "matches coaches caches niches", "status series news analysis", "berries lies ties dies", "2024 12 3rd 4x4 007",
    "Ropes' ends", "CLASSES glasses gases", "\u00c9t\u00e9 \u00e0 la plage", "Stra\u00dfe STRASSE", "\u0130stanbul",
    "Zorblex\u2122 20\u2103 \u33a1", "caf\u00e9s cafe\u0301s", "\ufb01shes",
    "\u041f\u0440\u0438\u043b\u0438\u0432\u044b \u0438 \u0431\u0443\u0438",
    "\u039b\u03b9\u03bc\u03ac\u03bd\u03b9\u03b1", "\u6e2f\u53e3", "\u30a8\u30a2\u30b3\u30f3\u306e\u6545\u969c",
    "\u3053\u3093\u306b\u3061\u306f", "\u706f\u53f0\u306elamp", "\u7a7a\u8abf\u6a5f",
    "\u0e17\u0e48\u0e32\u0e40\u0e23\u0e37\u0e2d", "\uc870\uc11d\ud45c", "1\u20e3 a\u20ddb", "\u2708\ufe0f plane",
    "\u0301lead", "x\u0301\u0302y bars", "\u0661\u0662\u0663 \u00b2\u00b3\u00b9", "\u2460\u2461\u2462 \u216b",
    "\u0915\u094d\u0937\u0947\u0924\u094d\u0930", "a\u00a0b\u3000tides", "e\u200bnd\u200dings",
    "\uff34\uff49\uff44\uff45\uff53", "\u304c\u3099\u3050", "__--__", "-tides-", "tides-", "\u01c5ungle",
]
WORDS = [
    "tide", "tides", "Table", "buoy", "lamp", "lamps", "Beacon", "horn", "the", "of", "12", "hub", "unknown", "other",
    "snapshot", "\u706f\u53f0", "\u706f\u53f0\u5b88", "\u6545\u969c", "\u00e9t\u00e9", "\u0431\u0443\u0439",
    "tide-table", "Pier 4", "classes", "",
]
TYPES, CATEGORIES = ["insight", "failure", "source", "Sources"], ["tide", "finding", "lamp-care"]
PROJECTS, TAGS = ["lighthouse", "harbor-office"], ["tide-table", "Tide tables", "\u706f\u53f0", "harbor"]
FACETS = {"type": TYPES, "category": CATEGORIES, "project": PROJECTS, "tags": TAGS}
FIELDS = {
    "state": ("enum", None), "place": ("string", None), "tags": ("array", "string"), "count": ("integer", None),
    "marks": ("array", "string"),
}


def some(draw: random.Random, words: list[str], most: int) -> list[str]:
    return draw.sample(words, draw.randint(0, min(most, len(words))))


def values(draw: random.Random) -> dict[str, Any]:
    """One row. Now and then a value has a type that its field does not declare, or a list is too long to count."""
    text = lambda: " ".join(some(draw, WORDS, 3))  # noqa: E731
    row = {"state": draw.choice(WORDS), "place": text(), "count": draw.randint(0, 9), "marks": some(draw, WORDS, 2)}
    listed = [some(draw, WORDS, 3), some(draw, WORDS, 3), ["horn"] * 257, ["lamp", None], "horn", [7, True]]
    row["tags"] = draw.choice(listed)
    if not draw.randint(0, 5):
        row["state"] = draw.choice([None, 12, True, 1.5, ["lamp"]])
    return {name: value for name, value in row.items() if draw.randint(0, 9)}


def collection(draw: random.Random, number: int) -> dict[str, Any]:
    fields = {
        name: SimpleNamespace(type=kind, items=items and SimpleNamespace(type=items))
        for name, (kind, items) in FIELDS.items() if draw.randint(0, 3)
    }
    keys = draw.sample(sorted(FACETS), draw.randint(1, 4))
    manifest = SimpleNamespace(
        schema=SimpleNamespace(fields=fields), claims={"terms": some(draw, WORDS, 4), "tags": some(draw, WORDS, 2)})
    return {
        "id": f"{number:08x}-1111-4111-8111-111111111111", "path": f"Records/Collection {number}/_collection.md",
        "manifest": manifest, "is_whole": draw.randint(0, 4) > 0,
        "match": collection_claims.normalize_match({key: draw.sample(FACETS[key], draw.randint(1, 2)) for key in keys}),
        "rows": [values(draw) for _ in range(draw.choice([0, 1, 5, 40]))],
    }


def target(made: dict[str, Any]) -> collection_claims.RoutingTarget:
    manifest = made["manifest"]
    rows = [{"values": due_state._claim_values(SimpleNamespace(schema=SimpleNamespace(
        fields=manifest.schema.fields, natural_key=())), row)} for row in made["rows"]]
    counted = due_state._observed_claim_counts(manifest, rows) if made["is_whole"] else None
    return collection_claims.RoutingTarget(
        collection=made["path"], title=made["path"], claims=record_governance.effective_claims(manifest, counted),
        natural_key=("place",), declared=record_governance.declared_claims(manifest.claims), match=made["match"],
    )


def stated(made: dict[str, Any], targets: collection_claims.RoutingTarget) -> dict[str, Any]:
    return {
        "id": made["id"], "path": made["path"], "title": made["path"], "natural_key": ["place"], "method": None,
        "filed": {}, "declares": {key: sorted(allowed) for key, allowed in made["match"].items()},
        "claims": sorted(targets.declared), "has_whole_rows": made["is_whole"],
        "fields": save_state_notes._counted(made["manifest"]),
    }


def keep(path: Path, collections: list[dict[str, Any]]) -> None:
    """The rows as a store has them that keeps each as one document."""
    with closing(sqlite3.connect(path)) as store, store:
        store.execute("CREATE TABLE collections(collection_id, generation, updated_txn, audit_head, encoding)")
        store.execute("CREATE TABLE items(row_id INTEGER PRIMARY KEY, collection_id, encoding, values_json)")
        for number, made in enumerate(collections):
            head = f"head {number}" if number % 2 else None
            store.execute("INSERT INTO collections VALUES (?, 1, 1, ?, 'json-v1')", (made["id"], head))
            rows = [json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for row in made["rows"]]
            store.executemany(
                "INSERT INTO items(collection_id, encoding, values_json) VALUES (?, 'json-v1', ?)",
                [(made["id"], row) for row in rows])


def asked(engine: str, file: Path, given: dict[str, Any], collections: list[dict[str, Any]]) -> dict[str, Any]:
    file.write_text(json.dumps({"unicode": unicodedata.unidata_version, **given}), encoding="utf-8")
    keep(file.with_suffix(".sqlite"), collections)
    call = [engine, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(call, check=True, env={**os.environ, "EVERMATTER_NOTE_ROUTES": str(file)})  # noqa: S603
    return json.loads(file.with_suffix(".made").read_text(encoding="utf-8"))


def test_words_are_compared_in_pythons_form(binary, tmp_path):  # noqa: F811
    """Catches a word that the engine splits, folds or drops otherwise, so that a page matches another collection."""
    draw = random.Random(1)
    letters = "aeis\u00e9\u00df\u0301\u0431\u03c2\u706f\u30a2\u3042\u0e17\ud55c"
    letters += "-_ ,2\u0662\u2122\u20dd\ufe0f\u0915\u094d\u3099"
    texts = TEXTS + ["".join(draw.choices(letters, k=draw.randint(1, 8))) for _ in range(4000)]
    ends = ["ies", "es", "s", "ches", "shes", "xes", "sses", "uses", "zzes", "is", "us"]
    texts += ["".join(draw.choices("aeioubcdkty", k=draw.randint(0, 4))) + draw.choice(ends) for _ in range(2000)]
    made = asked(binary, tmp_path / "words.json", {
        "routing": save_state_notes.route([], {}), "texts": texts, "pages": []}, [])
    theirs = [[sorted(collection_claims.normalize_terms([text])), collection_claims.fold_value(text)] for text in texts]
    different = [each for each in zip(texts, theirs, made["texts"], strict=True) if each[1] != each[2]]
    assert not different, different[:5]


@pytest.mark.parametrize("seed", range(6))
def test_a_page_belongs_where_python_says(binary, tmp_path, seed):  # noqa: F811
    """Catches a route that Python does not give or gives to another collection: a tie, a page that says that it is
    something else, a value that only one row has, a field of free text, a row that cannot be read."""
    draw = random.Random(seed)
    collections = [collection(draw, number) for number in range(8)]
    targets = [target(made) for made in collections]
    pages = [{
        "words": some(draw, WORDS, 6), "facets": {
            key: some(draw, values, 2) for key, values in FACETS.items() if draw.randint(0, 1)},
    } for _ in range(400)]
    said = [stated(*pair) for pair in zip(collections, targets, strict=True)]
    routing = save_state_notes.route(said, {made["id"]: "manifest" for made in collections})
    made = asked(binary, tmp_path / "pages.json", {"routing": routing, "texts": [], "pages": pages}, collections)
    theirs = [collection_claims.route_page(page["words"], page["facets"], targets) for page in pages]
    for page, expected, ours in zip(pages, theirs, made["pages"], strict=True):
        assert json.dumps(ours) == json.dumps(expected), page
    said = Counter(route and route["strength"] for route in theirs)
    assert min(said[None], said["strong"], said["moderate"]) > 5, said
