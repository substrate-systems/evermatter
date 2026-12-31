"""The latest row that recall reads from the store is the one that the governed query of the same collection puts first.

`test_vault_mode_parity.py` holds the same state against a vault in files, through the recall surface. Data is invented.
"""

from __future__ import annotations

import pytest
import test_subject_records as ledgers
from test_activation_conventions import _override
from test_collection_row_references import path
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope

from evermatter import record_governance, request_budget, stored_latest_rows
from evermatter import structured_collections as collections
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import runtime

LEDGER_PATH = path("Tab")
NEWEST_DAY = "indexes:\n  newest:\n    keys: [{field: day, direction: desc}]\n"
#: What makes the ledger a log, whose own order is the one that its rows were written in.
LOG = ("  strategy: markdown-items\n  source: Items\n  format_version: 1\n",
       "  strategy: markdown-log\n  source: Log.md\n  format_version: 1\n"
       "  section: {level: 2, title: Entries}\n"
       "  item_heading: {level: 3, fields: [{name: label, type: string}], separator: ' · '}\n"
       "  insertion: newest-first\n"
       "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n")
# Two rows share the newest day, and the later one was written first.
TIED = (("r3", None, 3, "settled", "2026-11-20", "third"), ("r1", None, 1, "settled", None, "undated"),
        ("r2", None, 2, "provisional", "2026-11-20", "second"), ("r4", None, 4, "settled", "2026-11-01", "oldest"))


def build(store, monkeypatch, *, layout="sqlite", rows=ledgers.ROWS, fields=ledgers.FIELDS, indexes=""):
    original = ledgers.ledger_text

    def text(**options):
        manifest = original(**options | {"layout": "sqlite" if layout == "sqlite" else "markdown-items"})
        return manifest.replace("item_schema:", indexes + "item_schema:").replace(*LOG if layout == "markdown-log" else ("", ""))

    monkeypatch.setattr(ledgers, "ledger_text", text)
    if layout == "markdown-log":
        fields += "    details: {type: array, items: {type: object}}\n"
    made = ledgers.build(store, monkeypatch, layout, rows=rows, fields=fields, subject="")
    manifest = collections.parse_manifest_bytes(made.root, LEDGER_PATH, text(fields=fields, subject="").encode())
    return made, {LEDGER_PATH: manifest}


def read(build, manifests, date_fields=("day",), who=None):
    with request_scope(who or owner_principal()):
        return stored_latest_rows.read(build.root, manifests, date_fields)


def queried(build, manifests, sort_by="day", who=None):
    """The label of the row that the governed query of a collection's latest row gives, or None when it gives none."""
    with request_scope(who or owner_principal()), preview_store(build.root, build.handle):
        try:
            rows = record_governance.query_collection(
                build.root, manifests[LEDGER_PATH], semantic_profile="records", sort_by=sort_by, descending=True,
                limit=1, late_link_projection=True).rows
        except collections.CollectionError:
            return None
    return rows[0] if rows else None


@pytest.mark.parametrize("dated", [True, False], ids=["by date", "no date field"])
@pytest.mark.parametrize("layout", ["sqlite", "markdown-items", "markdown-log"])
def test_the_latest_row_is_the_one_a_governed_query_puts_first(store, monkeypatch, corpus_cache_on, layout, dated):
    """Catches another order for equal dates, for a row with no date, and for a collection that names no date field."""
    made, manifests = build(store, monkeypatch, layout=layout, rows=TIED)
    expected = queried(made, manifests, "day" if dated else None)
    found = read(made, manifests, ("day",) if dated else ("absent",))[LEDGER_PATH]
    assert found.row["label"] == expected["label"] and found.date_column == ("day" if dated else None)
    assert {name: found.row.get(name) for name in found.fields} == {name: expected.get(name) for name in found.fields}


@pytest.mark.parametrize(("indexes", "rows", "label"), [
    (NEWEST_DAY, ledgers.ROWS, "r2"), (NEWEST_DAY, TIED, "r2"), ("", ledgers.ROWS, None),
], ids=["index", "index and equal dates", "no index"])
def test_a_collection_past_the_bound_answers_only_through_its_index(
        store, monkeypatch, corpus_cache_on, indexes, rows, label):
    """Catches a read that grows with the collection, and a wrong row where only some rows were compared."""
    made, manifests = build(store, monkeypatch, rows=rows, indexes=indexes)
    _override(made.root, {"schema_version": 1, "budgets": {"records_scan_rows": 2}})
    visits = []
    charge = runtime.ReadSession.charge_visits
    monkeypatch.setattr(runtime.ReadSession, "charge_visits",
                        lambda session, count: (visits.append(count), charge(session, count))[1])
    found = read(made, manifests)
    assert (found[LEDGER_PATH].row["label"] if found else None) == label
    assert label is None or queried(made, manifests)["label"] == label
    assert visits[0] == 3  # The bound of two rows, and the one that shows that there are more.


def test_one_snapshot_answers_for_every_collection_and_a_broken_one_stops_no_other(store, monkeypatch, corpus_cache_on):
    """Catches a reader slot for each collection, and a recall that loses every state to one bad collection."""
    made, manifests = build(store, monkeypatch)
    names = ("Alcove", "Zenith")
    for number, name in enumerate(names):
        text = (ledgers.ledger_text(subject="").replace(ledgers.LEDGER, f"{number + 7}" * 8 + ledgers.LEDGER[8:])
                .replace("title: Tab", f"title: {name}"))
        made.create_collection(path(name), text, why="declare", scaffold=False)
        manifest = collections.parse_manifest_bytes(made.root, path(name), text.encode())
        with request_scope(owner_principal()):
            made.append_record(manifest.collection_id, item={"label": name, "day": "2026-11-02"}, why="record")
        manifests[path(name)] = manifest
    opened, admit = [], runtime.ReadSession.admit_lookup
    snapshot = runtime.query_snapshot
    monkeypatch.setattr(runtime, "query_snapshot", lambda *a, **k: (opened.append(1), snapshot(*a, **k))[1])

    def admit_lookup(session, collection_id, **options):
        if collection_id == manifests[path("Alcove")].collection_id:
            raise ValueError("an invented damaged collection")
        return admit(session, collection_id, **options)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", admit_lookup)
    found = read(made, manifests)
    assert {place: latest.row["label"] for place, latest in found.items()} == {LEDGER_PATH: "r2", path("Zenith"): "Zenith"}
    assert opened == [1]


def test_a_recall_with_no_time_left_reads_no_row(store, monkeypatch, corpus_cache_on):
    made, manifests = build(store, monkeypatch)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=0.01))
    try:
        assert read(made, manifests) == {}
    finally:
        request_budget.reset_current(token)


def test_a_restricted_caller_reads_no_withheld_field(store, monkeypatch, corpus_cache_on):
    """The withheld field is neither shown nor named, and the rest is what the caller's own query gives."""
    hidden = ledgers.FIELDS.replace("type: integer,", "type: integer, classification: location,")
    made, manifests = build(store, monkeypatch, fields=hidden)
    expected = queried(made, manifests, who=_external())
    found = read(made, manifests, who=_external())[LEDGER_PATH]
    assert found.row["label"] == expected["label"] == "r2"
    assert "amount" not in found.row and "amount" not in found.fields and "amount" not in expected
    assert read(made, manifests)[LEDGER_PATH].row["amount"] == 25


def test_a_withheld_date_orders_nothing_for_a_restricted_caller(store, monkeypatch, corpus_cache_on):
    """Catches an order that tells which row is newest by a date that the caller may not read."""
    hidden = ledgers.FIELDS.replace("day: {type: date}", "day: {type: date, classification: location}")
    made, manifests = build(store, monkeypatch, fields=hidden)
    assert queried(made, manifests, who=_external()) is None
    assert read(made, manifests, who=_external()) == {}
    assert read(made, manifests)[LEDGER_PATH].row["label"] == "r2"


@pytest.mark.parametrize("withheld", ["row", "collection"])
def test_a_restricted_caller_learns_of_no_withheld_row_or_collection(store, monkeypatch, corpus_cache_on, withheld):
    """The owner of the same vault keeps the state: catches a policy for others that takes it from the owner."""
    made, manifests = build(store, monkeypatch, layout="markdown-items")
    if withheld == "row":
        ledgers.hide_rows(made.root, "r2")
    else:
        write_scope(made.root, paths="Records/Tab/**")
        write_rule(made.root, ceiling=0)
    assert read(made, manifests, who=_external()) == {}
    assert read(made, manifests)[LEDGER_PATH].row["label"] == "r2"


def test_a_link_to_a_withheld_page_is_left_out_as_in_the_callers_query(store, monkeypatch, corpus_cache_on):
    made, manifests = build(store, monkeypatch)
    write_scope(made.root, paths="Entities/People/Mara*")
    write_rule(made.root, ceiling=0)
    expected, found = queried(made, manifests, who=_external()), read(made, manifests, who=_external())
    assert found[LEDGER_PATH].row["label"] == expected["label"]
    assert ledgers.MARA not in str(found) and ledgers.MARA not in str(expected)
