"""What a restricted read of many rows does for each of them, and that each row still reads as it reads alone.

A caller to whom a policy applies pays for every row of the collection: the store releases it, encodes the fields that
it may see, and marks the references that it may not follow. The steps here run once for a batch or once for a query.
Each has two proofs: the work per row, which a step per row fails, and the answer, which a wrong share of it fails.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_collection_rollups import manifest
from test_collection_store_summary import bulk
from test_collection_store_writer import CID, manifest_path
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope
from test_records_bulk_upsert import _evidence

from evermatter import commands
from evermatter import structured_collections as records_model
from evermatter.collection_store.governance import OperationAuthorization
from evermatter.collection_store.preview import preview_store
from evermatter.governance import egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command

OWNER = owner_principal(surface="mcp")
FIELDS = {"id": "{type: string, required: true}", "note": "{type: string}", "count": "{type: integer}",
          "ratio": "{type: number}", "tags": "{type: array, items: {type: string}}"}
HIDDEN = "Notes/Withheld/quiet-otter"


def _page(root: Path, path: str) -> None:
    page = root / "Knowledge Base" / path
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\n---\n# A page\n\nText.\n", encoding="utf-8")


def _saved(store, rows: list[dict[str, Any]]) -> list[str]:  # noqa: F811
    """A summary collection with these rows, a page that the external caller may not see, and one that it may."""
    with request_scope(OWNER):
        store.create_collection(manifest_path(), manifest(fields=FIELDS), why="create", scaffold=False)
        _evidence(store.root)
        bulk(store, rows)
    _page(store.root, HIDDEN + ".md")
    _page(store.root, "Notes/lonely.md")
    return _keys(store)


def _keys(store) -> list[str]:  # noqa: F811
    return [key for (key,) in store.connection.execute(
        "SELECT item_key FROM items WHERE collection_id=? ORDER BY row_id", (CID,))]


def _restrict(store, *, listed: tuple[str, ...] = (), kept: tuple[str, ...] = ()) -> None:  # noqa: F811
    """Withhold the hidden folder, each row tagged ``private`` and the rows ``listed``, but not the rows ``kept``."""
    write_scope(store.root, paths="Notes/Withheld/**")
    scope = store.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    refs, excluded = (json.dumps([records_model.record_ref(CID, key) for key in keys]) for keys in (listed, kept))
    scope.write_text(scope.read_text() + f"tags: [private]\nrefs: {refs}\nexclude: {{refs: {excluded}}}\n")
    write_rule(store.root, ceiling=0)


def _query(store, who, **query) -> dict[str, Any]:  # noqa: F811
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(who), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, action="query", collection=CID, limit=50, **query)


@contextlib.contextmanager
def _calls(found: collections.Counter[tuple[str, str]]) -> Iterator[None]:
    """Count the calls of each Python function by its file and name; the JSON encoder's by the file that asks for it."""
    def seen(frame, event, _argument):
        if event != "call":
            return
        name, asks = frame.f_code.co_name, frame
        while Path(asks.f_code.co_filename).parent.name == "json" and asks.f_back is not None:
            asks = asks.f_back
        found[Path(asks.f_code.co_filename).name, name if asks is frame else f"json {name}"] += 1

    before = sys.getprofile()
    sys.setprofile(seen)
    try:
        yield
    finally:
        sys.setprofile(before)


#: The calls that one more row may cost. Each had a step of its own for each row, or for each value of a row.
PER_ROW = {
    ("egress.py", "reads_as_stored"): 1.1,       # one search finds the marks of a batch's texts; the number goes alone
    ("egress.py", "_artifact_texts"): 0.0,       # a value that reads as stored is not walked again
    ("reader.py", "json decode"): 0.1,           # the rows of a batch are parsed together
    ("governance.py", "json encode"): 2.1,       # a row's visible values once, and its key
    ("governance.py", "json __init__"): 0.0,     # with one encoder
    ("context_refs.py", "stored"): 1.1,          # a row's reference once for all the lists of a policy
    ("record_governance.py", "carries_links"): 0.0,  # what a field can hold is the manifest's, not the row's
    ("record_formats.py", "_safe_presentation_values"): 0.0,  # only a manifest with child tables has a use for it
}


def test_a_restricted_query_repeats_no_step_for_each_row(store):  # noqa: F811
    """A restricted read of a large collection spent most of its time in small steps that it repeated for each row."""
    rows = [{"id": f"r{number}", "note": f"Plain text {number}", "count": number} for number in range(96)]
    keys = _saved(store, rows[:32])
    _restrict(store, listed=(keys[0],), kept=(keys[1],))
    found = {}
    for size in (32, 96):
        if size == 96:
            with request_scope(OWNER):
                bulk(store, rows[32:])
        store.handle.release_cache.clear()
        found[size] = collections.Counter()
        with _calls(found[size]):
            answer = _query(store, _external(), filters=[{"column": "count", "op": "eq", "value": 7}])
        assert [row["id"] for row in answer["rows"]] == ["r7"]
    per_row = {step: (found[96][step] - found[32][step]) / 64 for step in PER_ROW}
    assert {step: cost for step, cost in per_row.items() if cost > PER_ROW[step]} == {}


TEXTS = (
    "Plain text", "Two\nlines", f"See [[{HIDDEN}]] today", f"{HIDDEN}.md", "See [[Notes/lonely]]", "An open [[",
    "lonely]] and a close", "[[", "]]", f"[a link]({HIDDEN}.md)", f"before\n[[{HIDDEN}]]\nafter", "",
    "Knowledge Base/" + HIDDEN + ".md", "evermatter://", "memory/x", "Ünïcode 노트", "quiet-otter",
    egress.raw_protection.PREFIX.swapcase() + "x", egress.raw_protection.PREFIX[:-1], egress.raw_protection.PREFIX[-1:],
)
ROWS: list[Any] = [
    *({"note": text} for text in TEXTS),
    *({text: "a name"} for text in TEXTS if text),
    {"note": [f"{HIDDEN}.md", "x"]}, {"note": [[HIDDEN]]}, {"note": [["Notes/lonely"]]}, {"note": {"inner": f"[[{HIDDEN}]]"}},
    {"note": None, "count": 3, "ratio": 0.5}, {}, {"note": ("a", ["b", {"c": f"[[{HIDDEN}]]"}])},
]


@pytest.mark.parametrize("batch", [1, 2, 7, 32])
def test_a_batch_of_rows_reads_as_each_row_reads_alone(store, monkeypatch, batch):  # noqa: F811
    """One search over many texts must miss no mark, and must find none that two texts only make together."""
    _saved(store, [{"id": "r1"}])
    _restrict(store)
    monkeypatch.setattr(egress, "_ROWS_PER_SEARCH", batch)
    with request_scope(_external()), preview_store(store.root, store.handle):
        def reader():
            return egress.stored_values_by_view(store.root, rows=True)

        alone = [reader()([row])[0] for row in ROWS]
        together = reader().each(list(ROWS))
        reversed_ = reader().each(list(reversed(ROWS)))
    assert together == alone
    assert reversed_ == alone[::-1]
    assert sum(one != row for one, row in zip(alone, ROWS, strict=True)) > 8  # the hidden page was a mark in each form
    assert HIDDEN not in json.dumps(together)


def test_two_texts_hold_a_mark_together_only_when_one_of_them_does(store):  # noqa: F811
    """The end of one text and the start of the next can spell a mark, and a text that follows can lengthen a name."""
    _saved(store, [{"id": "r1"}])
    _restrict(store)
    with request_scope(_external()), preview_store(store.root, store.handle):
        gate = egress.stored_values_by_view(store.root, rows=True)._gate
        alone = {text: gate.reads_as_stored(text) for text in TEXTS}
        wrong = [(one, other) for one in TEXTS for other in TEXTS
                 if gate.all_read_as_stored([{"note": one}, {"note": other}]) != (alone[one] and alone[other])]
    assert wrong == []
    assert 3 < sum(alone.values()) < len(alone) - 3  # texts of both kinds


def test_the_public_version_of_a_row_is_the_digest_of_its_visible_values(store):  # noqa: F811
    """A caller's snapshot and row versions name the bytes that they always named, so that a kept cursor still fits."""
    rows = [{"id": 'a "quoted" key', "note": "Ünïcode 노트\n\t\\", "count": -1, "ratio": 1e-7, "tags": ["b", "a"]},
            {"id": "plain", "ratio": 2.0}, {"id": "r3", "tags": ["private"]}]
    keys = _saved(store, rows)
    _restrict(store)
    with request_scope(_external()), preview_store(store.root, store.handle) as writer:
        found, visible, _held = OperationAuthorization(writer.root, writer.connection, mutation=False).authorized_rows(CID)

    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()

    expected = {key: digest([CID, key, row]) for key, row in zip(keys[:2], rows, strict=False)}
    assert {row["item_key"]: row["public_version"] for row in found} == expected
    assert {row["item_key"]: json.loads(row["values_json"]) for row in found} == dict(zip(keys[:2], rows, strict=False))
    assert visible == digest(sorted(expected.items()))


@pytest.mark.parametrize("size", [1, 511, 512, 513])
def test_each_row_keeps_its_own_values_across_the_batches(store, monkeypatch, size):  # noqa: F811
    """A shift between two batches would show one row's values under another row's identity."""
    monkeypatch.setattr(egress, "_ROWS_PER_SEARCH", 3)
    # The reader batches the released rows. Keep exactly size of them after the scope removes one.
    rows = [{"id": f"r{number}", "note": f"[[{HIDDEN}]]" if number % 5 == 0 else f"Text {number}", "count": number}
            for number in range(size)]
    rows.append({"id": "hidden", "count": size, "tags": ["private"]})
    with request_scope(OWNER):
        store.create_collection(manifest_path(), manifest(fields=FIELDS), why="create", scaffold=False)
        _evidence(store.root)
        for start in range(0, len(rows), 500):
            bulk(store, rows[start:start + 500])
    _page(store.root, HIDDEN + ".md")
    _restrict(store)
    owned = _query(store, OWNER, sort_by="count", descending=True)
    shown = _query(store, _external(), sort_by="count", descending=True)
    released = [row for row in rows if "tags" not in row]
    assert owned["total_matched"] == len(rows) and shown["total_matched"] == size
    assert [row["id"] for row in owned["rows"]] == [row["id"] for row in reversed(rows)][:50]
    assert [row["id"] for row in shown["rows"]] == [row["id"] for row in reversed(released)][:50]
    for row in shown["rows"]:
        number = row["count"]
        assert row["id"] == f"r{number}"
        assert row["note"] == (egress.UNAVAILABLE_REFERENCE if number % 5 == 0 else f"Text {number}")
