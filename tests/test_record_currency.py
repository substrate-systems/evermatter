"""A row says when it last changed, and a `date` value that passed after that change carries a note.

The note is a fact about the row: the date passed while the row stayed as it was. It never says that anything
renewed, ended or is overdue. A legacy row's last change is the import checkpoint, which only bounds it from above.
Data is invented.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

from test_collection_store_legacy_import import CONTEXT, _capture, _connection, _items
from test_collection_store_writer import CID, KEY, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401

from evermatter import collection_refs, page_ids, record_currency
from evermatter.collection_store import legacy_import, row_ages
from evermatter.query_engine import runtime

UTC_DAY = record_currency.Day(dt.date(2027, 3, 1), dt.UTC)
DATES = frozenset({"renews_on"})


def test_a_date_that_passed_after_the_last_change_gets_a_note_that_claims_nothing_about_what_happened():
    [note] = record_currency.notes((("plan", "Family"), ("renews_on", "2027-02-10")), DATES,
                                   "2027-01-05T09:00:00Z", UTC_DAY)
    assert note == "renews_on 2027-02-10 has passed since this row last changed (2027-01-05)"
    # A text field that reads like a date is not a `date` field, so only the typed field fires.
    assert record_currency.notes((("plan", "2027-02-10"),), DATES, "2027-01-05T09:00:00Z", UTC_DAY) == ()


def test_a_date_already_past_at_the_last_change_or_still_ahead_gets_no_note():
    """The failure this catches: every old row of a ledger flagged, so the note means nothing."""
    changed = "2027-01-05T09:00:00Z"
    assert record_currency.notes((("renews_on", "2026-12-20"),), DATES, changed, UTC_DAY) == ()
    assert record_currency.notes((("renews_on", "2027-04-01"),), DATES, changed, UTC_DAY) == ()
    # A row with no known last change gets no note rather than one measured from nothing.
    assert record_currency.notes((("renews_on", "2027-02-10"),), DATES, None, UTC_DAY) == ()


def test_the_owners_day_decides_a_date_near_midnight():
    """The failure this catches: a note that fires a day early or late for an owner far from UTC."""
    east = record_currency.Day(dt.date(2027, 2, 11), dt.timezone(dt.timedelta(hours=10)))
    # 23:30 UTC on 9 February is already 10 February in the owner's zone, the date's own day: no note.
    assert record_currency.notes((("renews_on", "2027-02-10"),), DATES, "2027-02-09T23:30:00Z", east) == ()
    assert record_currency.notes((("renews_on", "2027-02-10"),), DATES, "2027-02-09T12:00:00Z", east)


def test_five_noted_rows_name_the_three_most_recently_changed_and_count_two():
    noted = [(f"plan-{n}", f"2027-01-0{n}T09:00:00Z", (f"renews_on 2027-02-1{n} has passed",)) for n in range(1, 6)]
    text = record_currency.summary([*noted, ("quiet", "2027-01-09T09:00:00Z", ())])
    assert text.startswith("A date passed since the row last changed: plan-5: ")
    assert "plan-4" in text and "plan-3" in text and "plan-2" not in text and "quiet" not in text
    assert text.endswith(" 2 more rows carry such a note.")
    assert record_currency.summary([("quiet", "2027-01-09T09:00:00Z", ())]) is None


def test_a_legacy_row_states_the_note_only_when_its_checkpoint_proves_it(tmp_path):
    """The failure this catches: an import time served as the row's own change time.

    The import checkpoint bounds the row's last change from above. A date after the checkpoint passed while the row
    stayed as imported; a date before it may have been acted on before the import, so the row says only the bound.
    """
    root, path = _items(tmp_path, values={"title": "One", "count": 3})
    with _capture(tmp_path, root, path) as (audit, captured), _connection() as conn:
        conn.execute("BEGIN")
        legacy_import.import_legacy_collection(conn, captured, audit=audit, context=CONTEXT)
        [age] = row_ages.by_key(conn, CID, [KEY]).values()
    assert age.basis == row_ages.AT_OR_BEFORE and age.changed == CONTEXT.imported_at
    after, before = "2026-10-20", "2026-09-20"
    assert record_currency.notes((("renews_on", after),), DATES, age.changed, UTC_DAY)
    assert record_currency.notes((("renews_on", before),), DATES, age.changed, UTC_DAY) == ()


def test_a_typed_pages_reserve_covers_all_that_its_largest_row_gains():
    """The failure this catches: a page whose rows each grow past their reserve, so the whole reply is refused."""
    fields = {"renews_on": SimpleNamespace(type="date", references=None)}
    row = {"renews_on": "2027-02-10"}
    before = runtime.wire_bytes(row)
    imported = row_ages.Age(KEY, "v1", "2027-01-05T09:00:00.000000Z", row_ages.AT_OR_BEFORE)
    record_currency.mark([row], [imported], fields, UTC_DAY)
    collection_refs.place_row_id(row, page_ids.part_id(KEY, "v1"), declared=fields)
    assert {"changed", "changed_basis", "date_passed", "id"} < set(row)
    assert runtime.wire_bytes(row) - before <= row_ages.reserve_bytes(fields, row_id=True)


def test_a_written_row_carries_its_commit_time_as_an_exact_last_change(store):
    """The failure this catches: a row that a write changed after the import still read as a legacy bound."""
    store.create_collection(manifest_path(), manifest_text(), why="create", scaffold=False)
    written = store.append_record(CID, item={"title": "One", "count": 1}, item_key=KEY, why="observe")
    [age] = row_ages.by_key(store.handle.connection, CID, [KEY]).values()
    assert age.basis is None and age.changed.endswith("Z")
    # The version is the whole-row guard a write expects, so a row id built from it is one `edit_record` accepts.
    assert age.version == written["after_item_hash"]
