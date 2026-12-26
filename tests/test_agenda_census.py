"""The agenda census: every open item on the owner's agenda in one reply, for a script, from the running service."""

import datetime as dt
import types

import pytest
from test_agenda import NOW, VISITS, dated_plan, key, plan, visit
from test_agenda import vault as vault  # noqa: F401 - the agenda's store fixture
from test_collection_store_writer import CID
from test_records_bulk_upsert import EVIDENCE, _evidence
from test_restructure import make_store_work

from evermatter import agenda, agenda_census, commands, page_ids
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.init import init_vault
from evermatter.plan_memory import plan_memory
from evermatter.query_engine import runtime
from evermatter.writer_lease import invoke_command

CHORES = "0c0c0000-0000-4000-8000-000000000001"
CHORES_PATH = "Knowledge Base/Planning/Chores/_collection.md"
TRIPS = "7a7a0000-0000-4000-8000-000000000001"
TRIPS_PATH = "Knowledge Base/Records/Trips/_collection.md"
FOLLOWED = "{owner: assignee, deferred_until: snooze_until, deferral_note: note}"


@pytest.fixture(autouse=True)
def census_clock(monkeypatch):
    monkeypatch.setattr(agenda_census, "_now", lambda: NOW)


def census(root):
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_agenda")
    return invoke_command(command, root)


def followed_plan(follow_up: str = FOLLOWED) -> str:
    return dated_plan().replace(
        "    deadline: {type: date}\n",
        "    deadline: {type: date}\n    assignee: {type: string}\n    snooze_until: {type: date}\n"
        "    note: {type: string}\n").replace("lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1)


def chores(follow_up: str | None = None) -> str:
    """A second plan, undated, optionally with a follow-up declaration."""
    from test_collection_store_writer import manifest_text

    text = manifest_text("planning").replace(CID, CHORES).replace("title: Work\n", "title: Chores\n")
    text = text.replace("    area: {type: string}\n", "    area: {type: string}\n    assignee: {type: string}\n")
    return text.replace("lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1) if follow_up else text


def trips() -> str:
    """A dated Records collection with no state role, whose follow-up names an owner and no deferral."""
    return (f"---\ntype: collection\nexomem_id: {TRIPS}\ntitle: Trips\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\ndated: {starts: leaves}\n"
            "follow_up: {owner: guide}\nview_mode: summary\nstorage:\n  strategy: sqlite\n  source: Items\n"
            "  format_version: 1\nitem_schema:\n  natural_key: [title]\n  fields:\n"
            "    title: {type: string, required: true}\n    leaves: {type: date}\n    guide: {type: string}\n---\n")


def area(writer, number: int, title: str):
    """An area: a plan row with no delivery state."""
    writer.append_record(CID, item={"title": title, "kind": "area"}, item_key=key(number), why="plan")


def revise(writer, cid, text):
    writer.revise_collection(cid, manifest_text=text, why="declare", **writer.inspect_collection(cid)["lifecycle_guards"])


def rows_by_title(reply):
    return {row["title"]: row for row in reply["rows"]}


def reasons(reply):
    return [entry["reason"] for entry in reply["unchecked"]]


def entries(reply, name):
    return [entry for entry in reply["coverage"] if entry["entry"] == name]


@pytest.fixture
def commit_at(monkeypatch):
    """Set the instant the store's next commits record, as a clock on the writer alone."""
    from evermatter.collection_store import writer as writer_module

    instant = [NOW]

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return instant[0]

    monkeypatch.setattr(writer_module, "dt", types.SimpleNamespace(datetime=Clock, UTC=dt.UTC))
    return lambda text: instant.__setitem__(0, dt.datetime.fromisoformat(text))


# --- the reply ------------------------------------------------------------------------------------------------


def test_each_row_carries_its_fields_and_an_unknown_is_null(vault, monkeypatch, commit_at):
    """A script that triages by owner, commitment or age needs each value as stored, and a null where none is known."""
    root, writer = vault
    commit_at("2026-12-11T09:58:30Z")
    revise(writer, CID, followed_plan())
    writer.create_collection(TRIPS_PATH, trips(), why="trips", scaffold=False)
    plan(writer, 1, "Await the quote", status="waiting", kind="outcome", commitment="committed", horizon="week",
         window_start="2026-12-11", window_end="2026-12-11", assignee="builder", snooze_until="2026-12-20",
         note="after the holidays")
    plan(writer, 2, "Order tiles", window_start="2026-12-15", snooze_until="2026-12-14")
    visit(writer, 3, "Dentist", "2026-12-11T15:00:00Z")
    writer.append_record(TRIPS, item={"title": "Coast walk", "leaves": "2026-12-12", "guide": "ranger"},
                         item_key=key(4), why="book")
    # A plan that stores an invalid follow-up, as one an older release accepted would.
    with monkeypatch.context() as older:
        older.setattr(collections, "require_valid_follow_up", lambda _manifest: None)
        writer.create_collection(CHORES_PATH, chores("{owner: assignee, deferral_note: assignee}"), why="chores",
                                 scaffold=False)

    reply = census(root)

    rows = rows_by_title(reply)
    _, version = writer.current_guards(CID, key(1))
    assert rows["Await the quote"] == {
        "id": f"{CID}/{page_ids.part_head(key(1))}", "part_id": page_ids.part_id(key(1), version),
        "title": "Await the quote", "row_kind": "plan_item", "collection_id": CID, "collection": "Work",
        "part": "today", "state": "waiting", "state_class": "open",
        "starts": "2026-12-11", "ends": "2026-12-11", "due": None,
        "commitment": {"value": "committed", "attributes": {"agreed": True}},
        "horizon": {"value": "week", "attributes": {}},
        "owner_key": "builder", "deferral": {"until": "2026-12-20", "words": "after the holidays"},
        "last_change_age_s": 90,
    }
    tiles = rows["Order tiles"]
    # Planning stores its defaults for an item added without a commitment or a horizon.
    assert tiles["commitment"] == {"value": "uncommitted", "attributes": {"agreed": False}}
    assert tiles["horizon"] == {"value": "inbox", "attributes": {}}
    assert (tiles["owner_key"], tiles["ends"]) == (None, None)
    assert tiles["deferral"] == {"until": "2026-12-14", "words": None}
    dentist, walk = rows["Dentist"], rows["Coast walk"]
    assert (dentist["row_kind"], dentist["state"], dentist["state_class"]) == ("dated_record", "booked", "open")
    assert (dentist["commitment"], dentist["owner_key"], dentist["deferral"]) == (None, None, None)
    assert (walk["state"], walk["state_class"], walk["owner_key"], walk["deferral"]) == (None, None, "ranger", None)
    # The coverage says why a value is null; none of it makes the census incomplete.
    assert [entry["collection_id"] for entry in entries(reply, "no_owner_role")] == [VISITS]
    assert [entry["collection_id"] for entry in entries(reply, "no_deferral_role")] == [TRIPS]
    invalid = entries(reply, "invalid_follow_up")
    assert [entry["collection_id"] for entry in invalid] == [CHORES] and "deferral_note" in invalid[0]["detail"]
    assert reply["complete"] is True, reply["unchecked"]
    assert reply["counts"] == {"today": 2, "waiting": 0, "overdue": 0, "next_days": 2, "ended_open": 0,
                               "agreed_undated": 0, "open": 0}
    assert [part["part"] for part in reply["row_schema"]["parts"]] == list(agenda_census.PARTS)
    assert reply["as_of"] == NOW.isoformat() and reply["day"]["date"] == "2026-12-11"
    assert reply["day"]["time_zone"] == "UTC" and "UTC date" in reply["day"]["note"]


def test_the_age_counts_from_the_last_write_of_any_kind(vault, commit_at):
    """An age read from a field the import never sets would call a freshly imported row stale, or an edit old."""
    root, writer = vault
    commit_at("2026-12-11T09:00:00Z")
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    plan(writer, 2, "Order tiles", window_start="2026-12-12")
    commit_at("2026-12-11T09:59:00Z")
    container, version = writer.current_guards(CID, key(2))
    writer.update_record(CID, item_key=key(2), changes={"title": "Order the tiles"}, expected_container_hash=container,
                         expected_item_version=version, why="rename")
    commit_at("2026-12-11T09:59:50Z")
    _evidence(root)
    container, _ = writer.current_guards(VISITS)
    writer.bulk_upsert_records(VISITS, rows=[{"item": {"title": "Dentist", "begins": "2026-12-11T15:00:00Z"}}],
                               why="import", source=EVIDENCE, expected_container_hash=container)

    ages = {title: row["last_change_age_s"] for title, row in rows_by_title(census(root)).items()}

    assert ages == {"Paint the fence": 3600, "Order the tiles": 60, "Dentist": 10}


def test_a_write_that_lands_during_the_census_never_gives_an_age_below_zero(vault, monkeypatch, commit_at):
    """A write that commits after `as_of` but before the snapshot would be served as younger than the reply itself."""
    root, writer = vault
    commit_at("2026-12-11T09:00:00Z")
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    written = []

    def clock_while_a_write_lands():
        if not written:
            commit_at("2026-12-11T10:00:30Z")
            container, version = writer.current_guards(CID, key(1))
            writer.update_record(CID, item_key=key(1), changes={"title": "Paint the gate"},
                                 expected_container_hash=container, expected_item_version=version, why="rename")
            written.append(True)
        return NOW

    monkeypatch.setattr(agenda_census, "_now", clock_while_a_write_lands)
    rows = census(root)["rows"]

    assert written and [(row["title"], row["last_change_age_s"]) for row in rows] == [("Paint the fence", 3600)]


def test_a_past_dated_open_booking_is_not_served_and_the_records_window_is_named(vault):
    """A script that never hears of the window would read a missed booking as nothing to do."""
    root, writer = vault
    visit(writer, 1, "Missed visit", "2026-12-01T08:00:00Z")
    visit(writer, 2, "Dentist", "2026-12-12T08:00:00Z")
    visit(writer, 3, "Cancelled visit", "2026-12-12T09:00:00Z", phase="cancelled")
    area(writer, 4, "Garden")

    reply = census(root)

    assert list(rows_by_title(reply)) == ["Dentist"]
    window = entries(reply, "records_window")
    assert [(entry["collection_id"], entry["from"], entry["through"]) for entry in window] == [
        (VISITS, "2026-12-11", "2026-12-18")]
    assert [(entry["collection_id"], entry["rows"]) for entry in entries(reply, "closed_states")] == [(VISITS, 1)]
    assert [(entry["collection_id"], entry["rows"]) for entry in entries(reply, "no_delivery_state")] == [(CID, 1)]
    assert reply["complete"] is True


# --- one reading with recall ----------------------------------------------------------------------------------


def test_an_undated_open_item_is_in_part_open_only_for_the_census(vault):
    """Recall's block has no room for the backlog; the census must still serve it, or a script loses it."""
    root, writer = vault
    plan(writer, 1, "Sort the shed")
    plan(writer, 2, "Paint the fence", window_start="2027-02-01")
    plan(writer, 3, "Begin the course", window_start="2026-12-01")

    block = agenda.prepare(root, 40000)
    reply = census(root)

    assert "open" not in block["counts"] and "Sort the shed" not in str(block)
    assert reply["counts"]["open"] == 3
    assert {row["title"]: row["part"] for row in reply["rows"]} == {
        "Sort the shed": "open", "Paint the fence": "open", "Begin the course": "open"}


def test_unclassed_statuses_in_two_plans_are_each_named_with_their_plan(vault):
    """One list of status names cannot say which plan to fix, and a cap of eight hid the rest."""
    root, writer = vault
    writer.create_collection(CHORES_PATH, chores(), why="chores", scaffold=False)
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    writer.append_record(CHORES, item={"title": "Sweep", "status": "candidate"}, item_key=key(2), why="plan")
    connection_ = writer.handle.connection
    connection_.execute("UPDATE item_dates SET status='parked' WHERE collection_id=?", (CID,))
    connection_.execute("UPDATE item_dates SET status='on_ice' WHERE collection_id=?", (CHORES,))
    connection_.commit()

    reply = census(root)

    named = sorted((entry["collection_id"], entry["status"], entry["collection"])
                   for entry in reply["unchecked"] if entry["reason"] == "unclassed_status")
    assert named == sorted([(CID, "parked", "Work"), (CHORES, "on_ice", "Chores")])
    assert reply["complete"] is False and reply["rows"] == []


def test_an_area_is_counted_as_having_no_delivery_state_and_never_named_as_a_status(vault):
    """Naming an area's empty status `(none)` told the owner every day that a plan held an unreadable status."""
    root, writer = vault
    area(writer, 1, "Garden")
    plan(writer, 2, "Paint the fence", window_start="2026-12-11")

    block = agenda.prepare(root, 40000)
    reply = census(root)

    assert "unchecked_statuses" not in block.get("unchecked", {}), block
    assert "unclassed_status" not in reasons(reply) and reply["complete"] is True
    assert [(entry["collection_id"], entry["rows"]) for entry in entries(reply, "no_delivery_state")] == [(CID, 1)]


def test_a_plan_kept_in_files_is_named_and_a_store_only_vault_names_none(vault):
    """A census that cannot read file plans must say which; one that names files in a store-only vault cries wolf."""
    from test_planning_mutation import _manifest

    from evermatter import planning

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    assert not [reason for reason in reasons(census(root)) if "file" in reason]

    path = "Knowledge Base/Planning/Trips/_collection.md"
    planning.create_collection(root, path, _manifest().replace("title: Planning work", "title: Trips"),
                               why="make a file plan")
    reply = census(root)

    named = [entry for entry in reply["unchecked"] if entry["reason"] == "file_collection"]
    assert [(entry["collection"], entry["path"]) for entry in named] == [("Trips", path)]
    assert reply["complete"] is False and list(rows_by_title(reply)) == ["Paint the fence"]

    made = next(entry["collection_id"] for entry in named)
    plan_memory(root, "restructure", collection=made, steps=[{"step": "retire"}], why="set aside")
    assert census(root)["complete"] is True, "a retired plan holds nothing that the census misses"


def test_a_retired_collection_is_due_nowhere_until_it_is_restored(vault):
    """Catches a reminder for a row of a collection that was set aside, and one that a merge would say twice."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    visit(writer, 2, "Dentist", "2026-12-12T08:00:00Z")
    visits = make_store_work(writer, created=False, collection_id=VISITS)

    def due() -> tuple[list[str], dict, bool]:
        reply = census(root)
        return sorted(rows_by_title(reply)), agenda.prepare(root, 40000)["counts"], reply["complete"]

    in_use = due()
    assert in_use[0] == ["Dentist", "Paint the fence"] and in_use[2]
    visits.restructure(steps=[{"step": "retire"}])
    titles, counts, complete = due()
    assert (titles, complete) == (["Paint the fence"], True)
    assert sum(counts.values()) == sum(in_use[1].values()) - 1
    visits.restructure(steps=[{"step": "restore"}])
    assert due() == in_use


def test_recall_and_the_census_count_each_part_alike(vault):
    """Two readings that disagree would give the owner one number in conversation and another in the script."""
    root, writer = vault
    for number in range(1, 15):
        plan(writer, number, f"Errand {number}", window_start="2026-12-11")
    plan(writer, 20, "Await the quote", status="waiting")
    plan(writer, 21, "Renew the permit", deadline="2026-12-09")
    plan(writer, 22, "Survey the roof", window_start="2026-12-01", window_end="2026-12-03")
    visit(writer, 23, "Dentist", "2026-12-13T08:00:00Z")
    visit(writer, 24, "Clinic", "2026-12-11T08:00:00Z")

    recall = agenda.prepare(root, 40000)["counts"]
    reply = census(root)

    assert recall["today"] == 15 > agenda.MAX_ROWS
    assert recall == {part: reply["counts"][part] for part in recall}
    assert len(reply["rows"]) == sum(reply["counts"].values())


# --- the cap and a stopped read -------------------------------------------------------------------------------


def test_the_cap_serves_an_exact_fit_whole_and_names_the_row_past_it(vault):
    """Without the row past the cap, an agenda of exactly 2,000 rows and one of 2,001 would read alike."""
    root, writer = vault
    _evidence(root)

    def book(first, count):
        container, _ = writer.current_guards(VISITS)
        writer.bulk_upsert_records(VISITS, rows=[
            {"item": {"title": f"Slot {number:04d}", "begins": "2026-12-12T08:00:00Z"}}
            for number in range(first, first + count)], why="import", source=EVIDENCE,
            expected_container_hash=container)

    for first in range(0, agenda_census.CAP, 500):
        book(first, 500)
    whole = census(root)
    book(agenda_census.CAP, 1)
    cut = census(root)

    assert len(whole["rows"]) == agenda_census.CAP and whole["complete"] is True, whole["unchecked"]
    assert len(cut["rows"]) == agenda_census.CAP and cut["counts"]["next_days"] == agenda_census.CAP + 1
    assert cut["unchecked"] == [{"reason": "truncated", "collection_id": None, "collection": None, "rows": 1}]


@pytest.fixture
def past_the_cap(vault, monkeypatch):
    """Four dated rows under a cap of four, and four undated open items past it."""
    root, writer = vault
    monkeypatch.setattr(agenda_census, "CAP", 4)
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    plan(writer, 2, "Order tiles", window_start="2026-12-13")
    plan(writer, 3, "Renew the permit", deadline="2026-12-09")
    visit(writer, 4, "Dentist", "2026-12-11T15:00:00Z")
    for number in range(5, 9):
        plan(writer, number, f"Someday {number}")
    return root


COUNTS = {"today": 2, "waiting": 0, "overdue": 1, "next_days": 1, "ended_open": 0, "agreed_undated": 0, "open": 4}


def test_a_cut_at_the_cap_falls_on_the_undated_backlog_and_keeps_every_dated_row(past_the_cap):
    """A cut by date across all parts would drop today's booking to keep a someday item."""
    reply = census(past_the_cap)
    assert {row["title"] for row in reply["rows"]} == {"Paint the fence", "Order tiles", "Renew the permit", "Dentist"}
    assert reply["counts"] == COUNTS
    assert [(entry["reason"], entry["rows"]) for entry in reply["unchecked"]] == [("truncated", 4)]


def test_the_read_titles_one_row_past_the_cap_and_no_more(past_the_cap, monkeypatch):
    """Titling every counted row first would make the cap bound the reply but not the read."""
    with request_scope(owner_principal(surface="rest")), runtime.read_session(
            past_the_cap, connection.store_path(past_the_cap), limits=runtime.QueryLimits(profile="census")) as session:
        reading = agenda.read(session, past_the_cap, agenda.local_day(past_the_cap, NOW), census_cap=5)
    assert len(reading.rows) == 5 and agenda.PART_NAMES[reading.rows[-1].part] == agenda.OPEN


def arm_after_dated_rows(monkeypatch, dated: int):
    """Stop the session at the first visit past the dated rows, as a deadline that passed in part `open` would."""
    charged, armed = [0], [False]
    charge = runtime.ReadSession.charge_visits

    def counted(session, count):
        armed[0] = armed[0] or charged[0] + count > dated
        charged[0] += count
        return charge(session, count)

    monkeypatch.setattr(runtime.ReadSession, "charge_visits", counted)
    expired = runtime.Deadline.expired
    monkeypatch.setattr(runtime.Deadline, "expired",
                        lambda deadline: runtime.QueryError("QUERY_TIMEOUT") if armed[0] else expired(deadline))


@pytest.mark.parametrize("stop", ["session_timeout", "session_cost_limit"])
def test_a_session_stopped_in_part_open_serves_the_dated_rows_and_keeps_exact_counts(past_the_cap, monkeypatch, stop):
    """A stopped read reported as a busy store would hide today's rows the read had already titled."""
    if stop == "session_timeout":
        arm_after_dated_rows(monkeypatch, 4)
    else:
        monkeypatch.setitem(runtime.PROFILES["census"], "max_row_visits", 4)

    reply = census(past_the_cap)

    assert {row["title"] for row in reply["rows"]} == {"Paint the fence", "Order tiles", "Renew the permit", "Dentist"}
    assert all(row["id"] and row["part_id"] for row in reply["rows"])
    assert reply["counts"] == COUNTS
    assert reply["unchecked"] == [{"reason": stop, "collection_id": CID, "collection": "Work", "part": "open",
                                   "rows": 4}]


def hold_every_reader(root, stack):
    from evermatter.collection_store import reader_gate

    store = connection.store_path(root)
    gate = reader_gate.gate_for(store)
    for _ in range(gate.slots + gate.reserve):
        stack.enter_context(runtime.read_session(root, store))


@pytest.mark.parametrize("reason", ["session_timeout", "store_busy", "no_store", "store_unavailable"])
def test_a_store_the_census_cannot_count_is_a_reply_with_null_counts_and_coverage(vault, tmp_path, monkeypatch, reason):
    """A failed read served as zero counts would tell the script the owner has nothing to do."""
    from contextlib import ExitStack

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    with ExitStack() as stack:
        if reason == "session_timeout":
            monkeypatch.setattr(runtime.Deadline, "expired", lambda _deadline: runtime.QueryError("QUERY_TIMEOUT"))
        elif reason == "store_busy":
            hold_every_reader(root, stack)
        else:
            root = tmp_path / "bare"
            init_vault(root)
            if reason == "store_unavailable":
                store = connection.store_path(root)
                store.parent.mkdir(parents=True, exist_ok=True)
                store.write_bytes(b"not a database " * 512)
        reply = census(root)

    assert reply["complete"] is False and reply["rows"] is None
    assert reply["counts"] == dict.fromkeys(agenda_census.PARTS) and reply["coverage"] is None
    assert reply["unchecked"][0] == {"reason": reason, "collection_id": None, "collection": None}
    # A store that cannot be opened cannot say which collections it owns, so the files are unchecked too.
    assert reasons(reply)[1:] == (["files_not_checked"] if reason == "store_unavailable" else [])


# --- who may read ---------------------------------------------------------------------------------------------


def test_the_census_is_served_on_rest_only_and_listed_for_no_agent():
    """An agent tool that served the whole agenda would put every plan in a model's context on each call."""
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_agenda")
    assert command in commands.product_commands_for("rest")
    assert command.name not in {found.name for found in commands.product_commands_for("mcp")}
    assert command.name not in {found.name for found in commands.product_commands_for("cli")}
    assert command.agent_listed is False and command.params == ()


@pytest.mark.parametrize("caller", ["guest", "ceiling", "unreadable"])
def test_only_the_owner_with_unrestricted_access_reads_the_census(vault, monkeypatch, caller):
    """The census holds the owner's whole schedule; a guest, or a connection with a ceiling, must get none of it."""
    from evermatter.governance import connector_boundary

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    who = owner_principal(surface="rest")
    if caller == "guest":
        who = RequestPrincipal(audience_id="principal:guest", surface="rest")
    elif caller == "ceiling":
        monkeypatch.setattr(connector_boundary, "unrestricted", lambda *_args, **_kwargs: False)
    else:
        def unreadable(*_args, **_kwargs):
            raise connector_boundary.BoundaryUnavailable()

        monkeypatch.setattr(connector_boundary, "unrestricted", unreadable)
    opened = []
    monkeypatch.setattr(runtime, "read_session", lambda *args, **kwargs: opened.append(args))
    # Through the dispatcher: its disclosure receipt reads the boundary again, and must not replace the refusal.
    with request_scope(who), pytest.raises(OpError) as refused:
        census(root)
    expected = "AGENDA_BOUNDARY_UNREADABLE" if caller == "unreadable" else "AGENDA_OWNER_ONLY"
    assert refused.value.code == expected and "Paint the fence" not in str(refused.value.as_public_dict())
    assert opened == []

