"""The dated-row index: kept in the row's own transaction, built by a backfill, and upgraded in place."""

import sqlite3
from contextlib import closing

import pytest
from test_collection_store_writer import CID, KEY, OTHER
from test_collection_store_writer import manifest_path as plan_path
from test_collection_store_writer import manifest_text as plan_text
from test_collection_store_writer import store as store  # noqa: F401

from evermatter.collection_store import connection, date_index, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope

VISITS = "5e7a0000-0000-4000-8000-000000000001"
VISITS_PATH = "Knowledge Base/Records/Visits/_collection.md"
THIRD = "33333333-3333-4333-8333-333333333333"


def visits_text(dated=""):
    return (f"---\ntype: collection\nexomem_id: {VISITS}\ntitle: Visits\nsemantic_profile: records\n"
            f"collection_version: 1\nschema_version: 1\nlifecycle: active\n{dated}"
            # A store-only collection keeps no view file per row, which a retraction needs.
            "view_mode: summary\nstorage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
            "item_schema:\n  natural_key: [title]\n  fields:\n"
            "    title: {type: string, required: true}\n    begins: {type: datetime}\n"
            "    pay_by: {type: date}\n    phase: {type: string}\n---\n")


def windowed_plan_text():
    """The plan manifest of the writer tests, with the two window fields a dated plan carries."""
    return plan_text("planning").replace(
        "    area: {type: string}\n",
        "    area: {type: string}\n    window_start: {type: date}\n    window_end: {type: date}\n")


def entries(writer, collection_id):
    return writer.handle.connection.execute(
        "SELECT status, starts, starts_kind, finishes, due, due_kind FROM item_dates WHERE collection_id=? "
        "ORDER BY row_id", (collection_id,)).fetchall()


def state(writer, collection_id):
    return writer.handle.connection.execute(
        "SELECT built_through > 0, ready, cause FROM item_date_state WHERE collection_id=?",
        (collection_id,)).fetchone()


def guards(writer, collection_id):
    return writer.inspect_collection(collection_id)["lifecycle_guards"]


def test_a_row_is_indexed_when_written_moved_and_retracted(store):  # noqa: F811
    """A write that skips the index leaves the agenda listing a visit at the old time, or one that was cancelled."""
    store.create_collection(VISITS_PATH, visits_text("dated: {starts: begins, due: pay_by, state: phase}\n"),
                            why="declare", scaffold=False)
    store.append_record(VISITS, item={"title": "Dentist", "begins": "2026-12-12T23:30:00+02:00",
                                      "pay_by": "2026-12-20", "phase": "booked"}, item_key=KEY, why="book")
    assert entries(store, VISITS) == [("booked", "2026-12-12T21:30:00.000000+00:00", "datetime",
                                       None, "2026-12-20", "date")]

    container, version = store.current_guards(VISITS, KEY)
    store.update_record(VISITS, item_key=KEY, changes={"begins": "2026-12-14T09:00:00Z"},
                        expected_container_hash=container, expected_item_version=version, why="move")
    assert entries(store, VISITS)[0][1] == "2026-12-14T09:00:00.000000+00:00"

    container, version = store.current_guards(VISITS, KEY)
    store.retract_record(VISITS, item_key=KEY, expected_container_hash=container,
                         expected_item_version=version, why="cancelled")
    assert entries(store, VISITS) == []


def test_a_records_row_with_no_date_has_no_entry_and_a_plan_row_always_has_one(store):  # noqa: F811
    """A Records row with nothing dated would only cost the agenda a scan; an undated plan item can still be awaited."""
    store.create_collection(VISITS_PATH, visits_text("dated: {starts: begins}\n"), why="declare", scaffold=False)
    store.append_record(VISITS, item={"title": "Undated"}, item_key=KEY, why="note")
    store.create_collection(plan_path("planning"), windowed_plan_text(), why="plan", scaffold=False)
    store.append_record(CID, item={"title": "Await the quote", "status": "waiting"}, item_key=OTHER, why="plan")
    store.append_record(CID, item={"title": "Paint", "status": "candidate", "window_start": "2026-12-12"},
                        item_key=THIRD, why="plan")
    assert entries(store, VISITS) == []
    assert entries(store, CID) == [("waiting", None, None, None, None, None),
                                   # A start with no end has no finish, so it never reads as a window that ended.
                                   ("candidate", "2026-12-12", "date", None, None, None)]


def test_a_declaration_added_later_warms_the_collection_and_the_backfill_builds_it(store):  # noqa: F811
    """A late declaration that reported an empty index would tell the owner nothing is booked."""
    store.create_collection(VISITS_PATH, visits_text(), why="declare", scaffold=False)
    store.append_record(VISITS, item={"title": "Dentist", "begins": "2026-12-12T08:00:00Z"}, item_key=KEY, why="book")
    assert state(store, VISITS) is None

    revised = guards(store, VISITS)
    store.revise_collection(VISITS, manifest_text=visits_text("dated: {starts: begins}\n"),
                            expected_manifest_hash=revised["expected_manifest_hash"],
                            expected_container_hash=revised["expected_container_hash"], why="date it")
    assert state(store, VISITS) == (0, 0, date_index.DECLARATION) and entries(store, VISITS) == []

    store.backfill_derived(VISITS)
    assert state(store, VISITS)[1] == 1
    assert [row[1] for row in entries(store, VISITS)] == ["2026-12-12T08:00:00.000000+00:00"]


def test_adding_the_window_fields_to_a_plan_leaves_its_index_ready(store):  # noqa: F811
    """No stored row holds a value for a field its schema lacked, so warming the plan would hide it for nothing."""
    store.create_collection(plan_path("planning"), plan_text("planning"), why="plan", scaffold=False)
    store.append_record(CID, item={"title": "Await the quote", "status": "waiting"}, item_key=KEY, why="plan")
    assert state(store, CID)[1] == 1

    revised = guards(store, CID)
    store.revise_collection(CID, manifest_text=windowed_plan_text(),
                            expected_manifest_hash=revised["expected_manifest_hash"],
                            expected_container_hash=revised["expected_container_hash"], why="add the window fields")
    assert state(store, CID)[1] == 1
    store.append_record(CID, item={"title": "Paint", "status": "candidate", "window_start": "2026-12-12"},
                        item_key=OTHER, why="plan")
    assert [row[0] for row in entries(store, CID)] == ["waiting", "candidate"]


@pytest.fixture
def previous_schema_store(tmp_path, monkeypatch):
    """A plan and a dated Records collection, each with rows, written by the maintained writer one schema earlier."""
    root, path = tmp_path / "vault", tmp_path / "collections.sqlite"
    (root / "Knowledge Base").mkdir(parents=True)
    with monkeypatch.context() as earlier:
        earlier.setattr(schema, "SCHEMA_VERSION", schema.DATE_INDEX_SCHEMA_VERSION - 1)
        with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
            writer = CollectionWriter(root, handle)
            writer.create_collection(plan_path("planning"), windowed_plan_text(), why="plan", scaffold=False)
            writer.append_record(CID, item={"title": "Await the quote", "status": "waiting"}, item_key=KEY, why="plan")
            writer.create_collection(VISITS_PATH, visits_text("dated: {starts: begins}\n"), why="declare",
                                     scaffold=False)
            writer.append_record(VISITS, item={"title": "Dentist", "begins": "2026-12-12T08:00:00Z"},
                                 item_key=OTHER, why="book")
    return root, path


def test_the_upgrade_keeps_every_row_and_warms_the_collections_it_indexes(previous_schema_store):
    """An upgrade that dropped a row, or left a dated collection with no state, would show a silent empty agenda."""
    _, path = previous_schema_store
    with closing(sqlite3.connect(path)) as raw:
        assert schema.schema_version(raw) == schema.DATE_INDEX_SCHEMA_VERSION - 1
        before = raw.execute("SELECT row_id, collection_id, item_key FROM items ORDER BY row_id").fetchall()
    assert len(before) == 2

    with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
        conn = handle.connection
        assert schema.schema_version(conn) == schema.SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("SELECT row_id, collection_id, item_key FROM items ORDER BY row_id").fetchall() == before
        assert conn.execute("SELECT collection_id, ready, cause FROM item_date_state ORDER BY collection_id"
                            ).fetchall() == [(CID, 0, date_index.UPGRADE), (VISITS, 0, date_index.UPGRADE)]
        assert date_index.due(conn) == (CID, VISITS)


ERRANDS = "e4400000-0000-4000-8000-000000000001"
#: An agreed plan item. Planning requires an active item to be committed and out of the inbox, and an outcome
#: needs no parent item.
AGREED = {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}


def followed_plan_text(follow_up="{owner: assignee, deferred_until: snooze_until}"):
    """The windowed plan with an owner field, a deferral field and the `follow_up` that names them."""
    return windowed_plan_text().replace(
        "    area: {type: string}\n",
        "    area: {type: string}\n    assignee: {type: string}\n    snooze_until: {type: date}\n").replace(
        "lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1)


def follow(writer, collection_id):
    return writer.handle.connection.execute(
        "SELECT commitment, follow_owner, deferred, deferred_kind FROM item_dates WHERE collection_id=? "
        "ORDER BY row_id", (collection_id,)).fetchall()


def test_a_plan_row_carries_its_commitment_owner_and_deferral_from_each_write(store):  # noqa: F811
    """An entry that lagged a write would remind the owner of an item they just put off, or hide one they took on."""
    store.create_collection(plan_path("planning"), followed_plan_text(), why="plan", scaffold=False)
    store.append_record(CID, item={"title": "Call the bank", **AGREED, "assignee": "me"}, item_key=KEY, why="agreed")
    assert follow(store, CID) == [("committed", "me", None, None)]

    container, version = store.current_guards(CID, KEY)
    store.update_record(CID, item_key=KEY, changes={"assignee": "team", "snooze_until": "2026-12-20"},
                        expected_container_hash=container, expected_item_version=version, why="put off")
    assert follow(store, CID) == [("committed", "team", "2026-12-20", "date")]

    container, version = store.current_guards(CID, KEY)
    store.update_record(CID, item_key=KEY, changes={"assignee": None, "snooze_until": None},
                        expected_container_hash=container, expected_item_version=version, why="clear")
    assert follow(store, CID) == [("committed", None, None, None)]


def test_only_a_follow_up_change_that_rows_already_hold_warms_the_plan(store):  # noqa: F811
    """Warming a plan for a change no entry holds hides all its dated items until a rebuild, for nothing."""
    store.create_collection(plan_path("planning"), windowed_plan_text(), why="plan", scaffold=False)
    store.append_record(CID, item={"title": "Call the bank", "status": "candidate"}, item_key=KEY, why="plan")

    def revise(text):
        revised = guards(store, CID)
        store.revise_collection(CID, manifest_text=text, expected_manifest_hash=revised["expected_manifest_hash"],
                                expected_container_hash=revised["expected_container_hash"], why="declare")
        return state(store, CID)

    # A new owner field holds no value in any stored row, so no entry changes.
    assert revise(followed_plan_text())[1] == 1
    assert revise(followed_plan_text("{owner: assignee, deferred_until: snooze_until, vault_owner: [me]}"))[1] == 1
    assert revise(followed_plan_text("{owner: assignee, deferred_until: snooze_until, "
                                     "vault_owner_default: true}"))[1] == 1
    # Every stored row holds a priority, so naming it as the owner rewrites each entry.
    assert revise(followed_plan_text("{owner: priority, deferred_until: snooze_until}")) == (
        0, 0, date_index.DECLARATION)


@pytest.fixture
def date_index_schema_store(tmp_path, monkeypatch):
    """Two plans and a dated Records collection with rows, written at schema 24 with its index built and ready."""
    root, path = tmp_path / "vault", tmp_path / "collections.sqlite"
    (root / "Knowledge Base").mkdir(parents=True)

    def schema_24_write(conn, entry):
        # Schema 24's index writer knew only its own eleven columns.
        conn.execute("INSERT OR REPLACE INTO item_dates(row_id, collection_id, family, status, starts, starts_kind,"
                     " finishes, finishes_kind, due, due_kind, window_pivot) VALUES(?,?,?,?,?,?,?,?,?,?,?)", entry[:11])

    with monkeypatch.context() as earlier:
        earlier.setattr(schema, "SCHEMA_VERSION", schema.FOLLOW_UP_INDEX_SCHEMA_VERSION - 1)
        earlier.setattr(date_index, "_write", schema_24_write)
        with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
            writer = CollectionWriter(root, handle)
            writer.create_collection(plan_path("planning"), followed_plan_text(), why="plan", scaffold=False)
            for number, owner in enumerate(("me", "team")):
                writer.append_record(CID, item={"title": f"Call {number}", **AGREED, "assignee": owner},
                                     item_key=f"{number:08d}-1111-4111-8111-111111111111", why="plan")
            writer.create_collection(plan_path("planning").replace("Work", "Errands"),
                                     plan_text("planning").replace(CID, ERRANDS).replace("title: Work", "title: Errands"),
                                     why="plan", scaffold=False)
            writer.append_record(ERRANDS, item={"title": "Post the form", "status": "candidate"}, item_key=KEY,
                                 why="plan")
            writer.create_collection(VISITS_PATH, visits_text("dated: {starts: begins}\n"), why="declare",
                                     scaffold=False)
            writer.append_record(VISITS, item={"title": "Dentist", "begins": "2026-12-12T08:00:00Z"},
                                 item_key=OTHER, why="book")
    return root, path


def test_the_follow_up_upgrade_warms_every_plan_and_keeps_records_ready(date_index_schema_store, tmp_path):
    """A plan left ready after the upgrade would read its new columns as empty and never list an agreed item."""
    root, path = date_index_schema_store
    with closing(sqlite3.connect(path)) as raw:
        assert schema.schema_version(raw) == schema.FOLLOW_UP_INDEX_SCHEMA_VERSION - 1
        assert raw.execute("SELECT collection_id, ready FROM item_date_state ORDER BY collection_id").fetchall() == [
            (CID, 1), (VISITS, 1), (ERRANDS, 1)]
        before = raw.execute("SELECT row_id, collection_id, item_key FROM items ORDER BY row_id").fetchall()
    assert len(before) == 4

    with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
        conn = handle.connection
        assert schema.schema_version(conn) == schema.SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("SELECT row_id, collection_id, item_key FROM items ORDER BY row_id").fetchall() == before
        assert conn.execute("SELECT collection_id, ready, cause FROM item_date_state ORDER BY collection_id"
                            ).fetchall() == [(CID, 0, date_index.UPGRADE), (VISITS, 1, date_index.DECLARATION),
                                             (ERRANDS, 0, date_index.UPGRADE)]
        upgraded = _layout(conn)

        writer = CollectionWriter(root, handle)
        writer.backfill_derived(CID, limit=1)
        assert state(writer, CID)[1] == 0 and follow(writer, CID)[0] == ("committed", "me", None, None)
        writer.backfill_derived(CID, limit=1)
        assert state(writer, CID)[1] == 1
        assert follow(writer, CID) == [("committed", "me", None, None), ("committed", "team", None, None)]

    with connection.open_writer(tmp_path / "fresh.sqlite", lease_check=lambda: True) as fresh:
        # A fresh store runs every revision too, so the two must agree column for column and index for index.
        assert _layout(fresh.connection) == upgraded


def _layout(conn):
    return (conn.execute("PRAGMA table_xinfo(item_dates)").fetchall(),
            conn.execute("SELECT name, sql FROM sqlite_master WHERE tbl_name='item_dates' ORDER BY name").fetchall())
