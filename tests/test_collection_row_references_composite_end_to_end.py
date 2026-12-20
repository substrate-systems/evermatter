"""End to end: a loan row refers to a catalogue row identified by two fields (OpenSpec reference-composite-record-keys).

Catalogue is identified by `library` and `shelfmark`. Loans declare the reference on `item_mark`
and take the library from `lending_library`; one shelfmark exists in two libraries. Each test below
asks the store through the same governed query route an agent uses.
"""

import json

import pytest
from test_collection_row_references import collection_text, create, revise, row
from test_collection_store_governance import _record_writer
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope
from test_query_engine_governed_sql import sql

from evermatter import structured_collections as collections
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import route, runtime, sql_policy

CATALOGUE = "ffffffff-ffff-4fff-8fff-ffffffffffff"
LOANS = "99999999-9999-4999-8999-999999999999"
RENEWALS = "77777777-7777-4777-8777-777777777777"
C1, C2, C3 = (f"00000000-0000-4000-8000-0000000000f{i}" for i in (1, 2, 3))
L1, L2, L3, L4, L5, L6, L7 = (f"00000000-0000-4000-8000-0000000001{i}0" for i in range(1, 8))
R1, R2, R3 = (f"00000000-0000-4000-8000-0000000002{i}0" for i in range(1, 4))
INVERSE = {"inverse": {"collection": LOANS, "field": "item_mark"}}
INVERSE_KEY = f"inverse:{LOANS}:item_mark"
MAPPED = "{library: lending_library, shelfmark: item_mark}"


def catalogue_text():
    return collection_text(
        CATALOGUE, "Catalogue", "library, shelfmark",
        "    library: {type: string, required: true}\n    shelfmark: {type: string, required: true}\n"
        "    title: {type: string, filterable: true}\n")


def loans_text(declaration="", *, mapping=MAPPED, lending="    lending_library: {type: string}\n", extra=""):
    """Loans; `declaration` is "declared" for the reference on `item_mark`, or the text inside `references: {...}`."""
    if declaration == "declared":
        declaration = f", references: {{collection: {CATALOGUE}, key: {mapping}}}"
    return collection_text(
        LOANS, "Loans", "loan_id",
        "    loan_id: {type: string, required: true}\n" + lending
        + "    owning_library: {type: string}\n    copies: {type: integer}\n" + extra
        + f"    item_mark: {{type: string, filterable: true{declaration}}}\n")


def renewals_text(declaration=f"{{collection: {LOANS}}}"):
    return collection_text(
        RENEWALS, "Renewals", "renewal_id",
        "    renewal_id: {type: string, required: true}\n"
        f"    loan: {{type: string, filterable: true, references: {declaration}}}\n")


@pytest.fixture
def world(store):  # noqa: F811
    """Three catalogue rows (one shelfmark in two libraries) and six loans, with no reference declared yet."""
    create(store, CATALOGUE, catalogue_text(), "Catalogue")
    create(store, LOANS, loans_text(), "Loans")
    for key, library, shelfmark, title in ((C1, "Central", "QA76", "Algorithms"), (C2, "Harbour", "QA76", "Compilers"),
                                           (C3, "Central", "PS12", "Poems")):
        row(store, CATALOGUE, key, {"library": library, "shelfmark": shelfmark, "title": title})
    row(store, LOANS, L1, {"loan_id": "loan-1", "lending_library": "Central", "owning_library": "Harbour",
                           "item_mark": "QA76"})
    row(store, LOANS, L2, {"loan_id": "loan-2", "lending_library": "Harbour", "owning_library": "Central",
                           "item_mark": "QA76"})
    row(store, LOANS, L3, {"loan_id": "loan-3", "item_mark": "PS12"})
    row(store, LOANS, L4, {"loan_id": "loan-4", "lending_library": "Central"})
    row(store, LOANS, L5, {"loan_id": "loan-5", "item_mark": collections.record_ref(CATALOGUE, C3)})
    row(store, LOANS, L6, {"loan_id": "loan-6", "lending_library": "Central", "item_mark": "ZZ99"})
    return store


def ask(store, cid, query, who=None):
    with request_scope(who or owner_principal()):
        return route.run(store, cid, {"version": 1, **query}, facade_profile="records")


def refused(store, cid, query, who=None):
    with pytest.raises(runtime.QueryError) as error:
        ask(store, cid, query, who)
    return error.value


def warm(store, cid):
    """Finish the inverse index build that a changed declaration starts."""
    store.backfill_derived(cid)
    while store.handle.connection.execute(
            "SELECT 1 FROM item_reference_state WHERE collection_id=? AND ready=0", (cid,)).fetchone():
        store.backfill_derived(cid)


def declared(store):
    """Declare the composite reference on Loans, as an owner revises it in."""
    return revise(store, LOANS, loans_text("declared"))


def by_loan(result):
    return {item["loan_id"]: item for item in result["rows"]}


def test_a_declared_two_field_key_resolves_every_loan_by_all_its_parts(world):
    """Forward read, filter, group and the unresolved report, by the parts the loan itself holds."""
    rows_before = world.handle.connection.execute(
        "SELECT item_key, row_version, payload_hash FROM items WHERE collection_id=? ORDER BY item_key",
        (LOANS,)).fetchall()
    declared(world)
    # The declaration changes the manifest and rewrites no loan row.
    assert world.handle.connection.execute(
        "SELECT item_key, row_version, payload_hash FROM items WHERE collection_id=? ORDER BY item_key",
        (LOANS,)).fetchall() == rows_before

    result = ask(world, LOANS, {"select": ["loan_id", "item_mark.title"], "related": ["item_mark"],
                                "order_by": [{"field": "loan_id"}]})
    loans = by_loan(result)
    # The same shelfmark in two libraries reads the loan's own library; a row ref needs no other part.
    assert loans["loan-1"]["item_mark.title"] == "Algorithms"
    assert loans["loan-2"]["item_mark.title"] == "Compilers"
    assert loans["loan-5"]["item_mark.title"] == "Poems"
    assert loans["loan-1"]["related"]["item_mark"]["row"]["library"] == "Central"
    assert loans["loan-2"]["related"]["item_mark"]["row"]["library"] == "Harbour"
    states = {name: item["references"]["item_mark"] for name, item in loans.items()}
    assert states == {"loan-1": "resolved", "loan-2": "resolved", "loan-3": "unresolved",
                      "loan-4": "none", "loan-5": "resolved", "loan-6": "unresolved"}
    # A missing part and a missing row both count, and each report carries the parts it matched on.
    assert result["combined"]["unresolved_rows"] == 2
    assert result["combined"]["unresolved_values"]["values"] == [
        {"reference": "item_mark", "value": "PS12", "key": {"library": None, "shelfmark": "PS12"}, "rows": 1},
        {"reference": "item_mark", "value": "ZZ99", "key": {"library": "Central", "shelfmark": "ZZ99"}, "rows": 1}]

    # A filter through the reference sees the loan's own library, not the shelfmark alone.
    found = ask(world, LOANS, {"select": ["loan_id"], "where": {"field": "item_mark.title", "op": "eq",
                                                                "value": "Compilers"}})
    assert [item["loan_id"] for item in found["rows"]] == ["loan-2"]
    # Grouping keeps the two QA76 loans apart: a collapse of equal shelfmarks would give one group of two.
    grouped = ask(world, LOANS, {"group_by": [{"field": "item_mark.title"}],
                                 "aggregates": {"n": {"op": "count"}}, "related": ["item_mark"]})
    counts = {group["item_mark.title"]: group["n"] for group in grouped["groups"] if "item_mark.title" in group}
    assert counts == {"Algorithms": 1, "Compilers": 1, "Poems": 1}


def test_one_shelfmark_in_two_libraries_names_two_unresolved_values(world):
    """Two loans with one unknown shelfmark but different libraries are different values, not one."""
    declared(world)
    row(world, LOANS, L7, {"loan_id": "loan-7", "lending_library": "Harbour", "item_mark": "ZZ99"})
    result = ask(world, LOANS, {"related": ["item_mark"]})
    gone = [item for item in result["combined"]["unresolved_values"]["values"] if item["value"] == "ZZ99"]
    assert sorted(item["key"]["library"] for item in gone) == ["Central", "Harbour"]
    assert all(item["rows"] == 1 for item in gone)
    assert result["combined"]["unresolved_values"]["total"] == 3


def test_a_catalogue_row_lists_the_loans_that_name_it_and_a_changed_mapping_rebuilds_that(world):
    """The inverse read matches by the same key; a new library field warms, then lists only matching loans."""
    declared(world)
    warm(world, LOANS)
    first = ask(world, CATALOGUE, {"related": [INVERSE], "select": ["title"], "order_by": [{"field": "title"}]})
    entries = {item["title"]: item["related"][INVERSE_KEY] for item in first["rows"]}
    assert entries["Algorithms"]["state"] == "ready" and entries["Algorithms"]["count"] == 1
    assert [item["item_key"] for item in entries["Algorithms"]["items"]] == [L1]
    assert [item["item_key"] for item in entries["Compilers"]["items"]] == [L2]
    assert [item["item_key"] for item in entries["Poems"]["items"]] == [L5]

    revise(world, LOANS, loans_text("declared", mapping="{library: owning_library, shelfmark: item_mark}"))
    reading = ask(world, CATALOGUE, {"related": [INVERSE], "select": ["title"],
                                     "where": {"field": "title", "op": "eq", "value": "Algorithms"}})
    assert reading["rows"][0]["related"][INVERSE_KEY] == {"state": "warming"}
    warm(world, LOANS)
    after = ask(world, CATALOGUE, {"related": [INVERSE], "select": ["title"], "order_by": [{"field": "title"}]})
    entries = {item["title"]: item["related"][INVERSE_KEY] for item in after["rows"]}
    # Loan 1 now names Harbour's copy and loan 2 Central's.
    assert [item["item_key"] for item in entries["Algorithms"]["items"]] == [L2]
    assert [item["item_key"] for item in entries["Compilers"]["items"]] == [L1]


def test_a_two_hop_path_whose_second_hop_is_composite_reads_the_loans_own_parts(world):
    """A renewal reaches the catalogue through its loan; a loan with a missing part ends the path unresolved."""
    declared(world)
    create(world, RENEWALS, renewals_text(), "Renewals")
    for key, loan in ((R1, "loan-1"), (R2, "loan-3"), (R3, "loan-5")):
        row(world, RENEWALS, key, {"renewal_id": f"renewal-{loan}", "loan": loan})
    result = ask(world, RENEWALS, {"select": ["renewal_id", "loan.item_mark.title"],
                                   "order_by": [{"field": "renewal_id"}]})
    one, three, five = result["rows"]
    assert one["loan.item_mark.title"] == "Algorithms" and one["references"]["loan.item_mark"] == "resolved"
    assert "loan.item_mark.title" not in three and three["references"]["loan.item_mark"] == "unresolved"
    assert five["loan.item_mark.title"] == "Poems"
    # The failing hop is the loan's, so the report names the renewal's own first-hop value, with no parts.
    assert result["combined"]["unresolved_values"]["values"] == [
        {"reference": "loan", "value": "loan-3", "rows": 1}]


@pytest.mark.parametrize(("declaration", "names"), [
    pytest.param(f", references: {{collection: {CATALOGUE}}}", ["library", "shelfmark"], id="missing-key"),
    pytest.param(f", references: {{collection: {CATALOGUE}, key: {{library: lending_library}}}}",
                 ["library", "shelfmark"], id="incomplete-key"),
    pytest.param(f", references: {{collection: {CATALOGUE}, key: {{library: copies, shelfmark: item_mark}}}}",
                 ["library", "copies", "integer"], id="mistyped-part"),
    pytest.param(f", references: {{collection: {CATALOGUE}, key: {{library: lending_library, "
                 f"shelfmark: item_mark, title: item_mark}}}}", ["title"], id="a-part-the-target-key-lacks"),
])
def test_a_composite_target_refuses_a_key_that_does_not_map_every_part(world, declaration, names):
    """The refusal names the key fields to map, and the one without a valid source."""
    with pytest.raises(collections.CollectionError) as error:
        revise(world, LOANS, loans_text(declaration))
    assert error.value.code == "UNSUPPORTED_REFERENCE_TARGET"
    assert all(name in error.value.reason or name in str(error.value.details) for name in names)


def test_a_key_on_a_single_field_target_is_refused_as_unneeded(world):
    """The short form stays the one way to write a single-field reference."""
    with pytest.raises(collections.CollectionError) as error:
        create(world, RENEWALS, renewals_text(f"{{collection: {LOANS}, key: {{loan_id: loan}}}}"), "Renewals")
    assert error.value.code == "UNSUPPORTED_REFERENCE_TARGET" and "loan_id" in str(error.value.details)


def test_every_revise_keeps_the_fields_a_key_maps_and_a_gone_target_blocks_nothing_else(world, tmp_path, monkeypatch):
    """Removing a mapped field is refused with the field and the reference; an unrelated revise survives a gone target."""
    declared(world)
    with pytest.raises(collections.CollectionError) as error:
        revise(world, LOANS, loans_text("declared", lending=""))
    assert error.value.code == "INVALID_FIELD_REFERENCE"
    assert "lending_library" in error.value.reason and "item_mark" in error.value.reason

    # A catalogue the author no longer reads blocks a revise that changes neither mapping nor target.
    write_scope(world.root, paths="Records/Catalogue/**")
    write_rule(world.root, ceiling=0)
    author = _record_writer(world, tmp_path, monkeypatch)
    with request_scope(author):
        revise(world, LOANS, loans_text("declared", extra="    notes: {type: string}\n"))
    # So does a catalogue that is gone.
    world.handle.connection.execute("PRAGMA foreign_keys=OFF")
    world.handle.connection.execute("DELETE FROM collections WHERE collection_id=?", (CATALOGUE,))
    world.handle.connection.commit()
    revise(world, LOANS, loans_text("declared", extra="    notes: {type: string}\n    fines: {type: integer}\n"))


def test_a_caller_who_cannot_read_a_part_is_refused_and_withheld_rows_read_like_missing_ones(world):
    """A withheld mapped field refuses everything that depends on it, and a withheld row reads as a missing one."""
    declared(world)
    revise(world, LOANS, loans_text(
        "declared", lending="    lending_library: {type: string, classification: location}\n"))
    for query in ({"select": ["item_mark.title"]}, {"related": ["item_mark"]}):
        assert refused(world, LOANS, query, _external()).code == "QUERY_FIELD_UNAVAILABLE"
    assert ask(world, LOANS, {"select": ["item_mark"]}, _external())["rows"]
    warm(world, LOANS)
    assert refused(world, CATALOGUE, {"related": [INVERSE]}, _external()).code == "QUERY_FIELD_UNAVAILABLE"
    with request_scope(_external()), preview_store(world.root, world.handle) as writer:
        inbound = writer.inspect_collection(CATALOGUE)["inbound"]["declarations"]
    assert all(entry["collection"] != LOANS for entry in inbound)
    with request_scope(owner_principal()), preview_store(world.root, world.handle) as writer:
        assert any(entry["collection"] == LOANS
                   for entry in writer.inspect_collection(CATALOGUE)["inbound"]["declarations"])

    # With every part readable, a catalogue row the caller may not read reads exactly like one that is not there.
    revise(world, LOANS, loans_text("declared"))
    write_scope(world.root, paths="Unrelated/**")
    scope = world.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f'refs: ["{collections.record_ref(CATALOGUE, C1)}"]\n')
    write_rule(world.root, ceiling=0)
    result = ask(world, LOANS, {"select": ["loan_id"], "related": ["item_mark"], "order_by": [{"field": "loan_id"}]},
                 _external())
    loans = by_loan(result)
    withheld, missing = loans["loan-1"], loans["loan-6"]
    assert withheld["references"]["item_mark"] == missing["references"]["item_mark"] == "unresolved"
    assert withheld["related"]["item_mark"].keys() == missing["related"]["item_mark"].keys()
    assert "row" not in withheld["related"]["item_mark"]
    assert loans["loan-2"]["related"]["item_mark"]["row"]["title"] == "Compilers"


def test_a_write_and_inspect_name_an_unresolved_composite_value_by_its_parts(world):
    """The write warns and inspect lists the value with the library and shelfmark the row held."""
    declared(world)
    result = row(world, LOANS, L7, {"loan_id": "loan-7", "lending_library": "Harbour", "item_mark": "ZZ99"})
    assert any(text.startswith("REFERENCE_UNRESOLVED") and "ZZ99" in text and "Harbour" in text
               for text in result["warnings"])

    with request_scope(owner_principal()):
        entry = next(item for item in world.inspect_collection(LOANS)["references"] if item["reference"] == "item_mark")
    assert entry["state"] == "available" and entry["unresolved_rows"] == 3
    values = {(item["value"], item["key"]["library"]): item for item in entry["unresolved_values"]["values"]}
    assert set(values) == {("PS12", None), ("ZZ99", "Central"), ("ZZ99", "Harbour")}
    assert values["ZZ99", "Harbour"]["key"] == {"library": "Harbour", "shelfmark": "ZZ99"}


@pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
def test_a_sql_join_on_the_ref_column_follows_all_the_parts(world, tmp_path, monkeypatch):
    """`item_mark__ref` names the catalogue row that the loan's own library and shelfmark identify."""
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
    declared(world)

    result = sql(world, "SELECT l.loan_id, c.title FROM Loans AS l "
                        "LEFT JOIN Catalogue AS c ON c.item_key = l.item_mark__ref ORDER BY l.loan_id")

    assert result["rows"] == [["loan-1", "Algorithms"], ["loan-2", "Compilers"], ["loan-3", None],
                              ["loan-4", None], ["loan-5", "Poems"], ["loan-6", None]]
    loans = next(source for source in result["sources"] if source.get("unresolved"))
    assert loans["unresolved"] == {"item_mark__ref": 2}


@pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
def test_a_sql_join_holds_when_the_statement_also_reads_a_date_or_time_that_the_key_maps(store, tmp_path, monkeypatch):  # noqa: F811
    """Defect: reading the mapped field decoded it to an instant, so the key part was lost and every row read unresolved."""
    config = tmp_path / "sql-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
    create(store, CATALOGUE, collection_text(
        CATALOGUE, "Showings", "hall, starts_at, day",
        "    hall: {type: string, required: true}\n    starts_at: {type: datetime, required: true}\n"
        "    day: {type: date, required: true}\n    title: {type: string}\n"), "Showings")
    create(store, LOANS, collection_text(
        LOANS, "Bookings", "booking_id",
        "    booking_id: {type: string, required: true}\n    slot: {type: datetime}\n    on_day: {type: date}\n"
        f"    hall_name: {{type: string, references: {{collection: {CATALOGUE}, "
        "key: {hall: hall_name, starts_at: slot, day: on_day}}}\n"), "Bookings")
    for key, hour, title in ((C1, "18", "Early"), (C2, "21", "Late")):
        row(store, CATALOGUE, key, {"hall": "Red", "starts_at": f"2026-03-01T{hour}:00:00+02:00", "day": "2026-03-01",
                                    "title": title})
    for key, hour in ((L1, "18"), (L2, "21")):
        row(store, LOANS, key, {"booking_id": f"booking-{hour}", "slot": f"2026-03-01T{hour}:00:00+02:00",
                                "on_day": "2026-03-01", "hall_name": "Red"})

    for extra in ("", ", b.slot", ", b.slot__day", ", b.on_day"):
        for where in ("", " WHERE b.slot >= '2026-01-01T00:00:00+00:00'"):
            result = sql(store, f"SELECT b.booking_id, e.title{extra} FROM Bookings AS b "  # noqa: S608
                                f"LEFT JOIN Showings AS e ON e.item_key = b.hall_name__ref{where} ORDER BY b.booking_id")
            assert [found[:2] for found in result["rows"]] == [
                ["booking-18", "Early"], ["booking-21", "Late"]], (extra, where)


def test_a_link_reads_fields_a_revise_added_with_their_exact_values(world):
    """Defect: every linked row was read by its own statement and its later-added fields parsed in Python, so a filter
    through a link to a few thousand rows ran out of the interactive time. The shared scan must give the same values."""
    declared(world)
    extra = ("    note: {type: string, filterable: true}\n    pages: {type: integer}\n    weight: {type: number}\n"
             "    rare: {type: boolean, filterable: true}\n")
    revise(world, CATALOGUE, catalogue_text().replace("    title: {type: string, filterable: true}\n",
                                                      "    title: {type: string, filterable: true}\n" + extra))
    added = {"note": '雪 "quoted" \\ line\nbreak', "pages": 2**53 + 1, "weight": 0.1, "rare": True}
    key = "00000000-0000-4000-8000-0000000000f4"
    row(world, CATALOGUE, key, {"library": "Harbour", "shelfmark": "ZZ99", "title": "Atlas", **added})
    row(world, LOANS, L7, {"loan_id": "loan-7", "lending_library": "Harbour", "item_mark": "ZZ99"})

    found = ask(world, LOANS, {"select": ["loan_id", *(f"item_mark.{name}" for name in added)],
                               "where": {"field": "item_mark.rare", "op": "eq", "value": True}})["rows"]
    assert [{name: item[f"item_mark.{name}"] for name in added} for item in found] == [added]
    assert type(found[0]["item_mark.pages"]) is int
    # A row saved before the revise has no value there, which is neither true nor an error.
    missing = ask(world, LOANS, {"select": ["loan_id"], "where": {"field": "item_mark.rare", "op": "missing"},
                                 "order_by": [{"field": "loan_id"}]})
    assert {"loan-1", "loan-2", "loan-5"} <= set(by_loan(missing))
