"""The agenda part `agreed_undated`: the owner's agreed plan items with no date, as recall and the census read it."""

import datetime as dt

import pytest
import yaml
from test_agenda import (
    AGREED,
    CID,
    NOW,
    drawn,
    follow_work,
    item,
    other_plan,
)
from test_agenda import vault as vault  # noqa: F401 - the agenda's store fixture
from test_agenda_census import census, rows_by_title

from evermatter import agenda, agenda_census, commands
from evermatter.collection_store import connection, date_index
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.planning_values import registry_path
from evermatter.query_engine import runtime
from evermatter.writer_lease import invoke_command

SHED = "5ed00000-0000-4000-8000-000000000001"
SHED_PATH = "Knowledge Base/Records/Shed/_collection.md"
TRIPS = "7a7a0000-0000-4000-8000-000000000001"
TRIPS_PATH = "Knowledge Base/Records/Trips/_collection.md"


@pytest.fixture(autouse=True)
def census_clock(monkeypatch):
    monkeypatch.setattr(agenda_census, "_now", lambda: NOW)


def part(root, chars=40000):
    return agenda.prepare(root, chars).get(agenda.AGREED_UNDATED, {})


def reading(root, day=NOW):
    """One recall reading of the store, as `prepare` takes it."""
    with request_scope(owner_principal(surface="mcp")), runtime.read_session(
            root, connection.store_path(root), limits=runtime.QueryLimits(profile="records")) as session:
        return agenda.read(session, root, agenda.local_day(root, day))


def overlay(root, entries: dict) -> None:
    path = registry_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"schema_version": 1, "entries": entries}), encoding="utf-8")


def test_an_item_with_no_date_from_today_on_joins_the_part_and_a_deferral_holds_it_back_until_its_day(vault):
    """`NOT` over a role with no date is NULL in SQL, so a row with no date or an old start would vanish from the
    part; a deferral read as in force on its own day would hide the item a day too long."""
    root, writer = vault
    follow_work(writer)
    for number, title, dates in (
            (1, "No date", {}),
            (2, "Started last week", {"window_start": "2026-12-04"}),
            (3, "Started and due last week", {"window_start": "2026-12-04", "deadline": "2026-12-05"}),
            (4, "Due in three days", {"deadline": "2026-12-14"}),
            (5, "Due next month", {"deadline": "2027-01-11"}),
            (6, "Started last week and due next month", {"window_start": "2026-12-04", "deadline": "2027-01-11"}),
            (7, "Put off to tomorrow", {"snooze_until": "2026-12-12"}),
            (8, "Put off to today", {"snooze_until": "2026-12-11"}),
            (9, "Put off to last week", {"snooze_until": "2026-12-04"})):
        item(writer, CID, number, title, who="me", **AGREED, **dates)

    parts = {title: row["part"] for title, row in rows_by_title(census(root)).items()}

    assert parts == {
        "No date": "agreed_undated", "Started last week": "agreed_undated", "Started and due last week": "overdue",
        "Due in three days": "next_days", "Due next month": "open", "Started last week and due next month": "open",
        "Put off to tomorrow": "open", "Put off to today": "agreed_undated", "Put off to last week": "agreed_undated"}
    assert part(root)["put_off"] == 1


def test_the_part_reads_rows_by_the_status_index(vault):
    """A statement that scanned `item_dates` would make every recall pay for every dated row in the store."""
    root, writer = vault
    follow_work(writer)
    other_plan(writer, "5a5a0000-0000-4000-8000-000000000001", "Garage", "{owner: who, vault_owner: []}")
    item(writer, CID, 1, "Send the signed lease", who="me", **AGREED)
    statements: list[str] = []
    with request_scope(owner_principal(surface="mcp")), runtime.read_session(
            root, connection.store_path(root), limits=runtime.QueryLimits(profile="records")) as session:
        session.connection.set_trace_callback(statements.append)
        agenda.read(session, root, agenda.local_day(root, NOW))
        session.connection.set_trace_callback(None)
        follow = [sql for sql in statements if "follow_owner" in sql]
        plans = [[step[-1] for step in session.connection.execute(f"EXPLAIN QUERY PLAN {sql}")] for sql in follow]

    # The count and the part's rows classify through `follow`; the dated and ended rows never pay for it.
    assert len(follow) == 2, follow
    for plan in plans:
        assert any(step.startswith("SEARCH item_dates USING INDEX item_dates_by_status") for step in plan), plan
        assert not any(step.startswith("SCAN item_dates") for step in plan), plan


def test_recall_draws_three_rows_by_the_day_and_writes_nothing(vault, monkeypatch):
    """A stored "last shown" value would write on every read, and an order by age would serve the same three rows
    every day until the owner edited them."""
    root, writer = vault
    follow_work(writer)
    ids = {title: item(writer, CID, number, title, who="me", **AGREED) for number, title in enumerate(
        ("Send the signed lease", "Return the drill", "Fix the gate", "Clean the van", "Call the school"), start=1)}
    store = writer.handle.connection
    written = store.execute("SELECT MAX(txn_id) FROM txns").fetchone()

    first = [row["title"] for row in part(root)["rows"]]
    again = [row["title"] for row in part(root)["rows"]]
    monkeypatch.setattr(agenda, "_now", lambda: NOW + dt.timedelta(days=1))
    tomorrow = [row["title"] for row in part(root)["rows"]]

    assert first == again == drawn("2026-12-11", ids)[:3]
    assert tomorrow == drawn("2026-12-12", ids)[:3] and tomorrow != first
    assert store.execute("SELECT MAX(txn_id) FROM txns").fetchone() == written


def test_a_plan_that_does_not_say_whose_items_it_holds_is_named_and_a_plan_that_holds_none_is_not(vault):
    """Reading an owner value as the owner's without a declaration states an unknown as a fact; naming a plan that
    declared it holds none of the owner's items would nag about another person's work."""
    root, writer = vault
    other_plan(writer, "5a5a0000-0000-4000-8000-000000000001", "Garage", "{owner: who}")
    other_plan(writer, "5b5b0000-0000-4000-8000-000000000001", "Programme", "{owner: who, vault_owner: []}")
    other_plan(writer, "5c5c0000-0000-4000-8000-000000000001", "Loft", "{vault_owner_default: true}", fields="")
    for number, title in enumerate(("Sort the tools", "Oil the hinges", "Sweep the floor"), start=1):
        item(writer, "5a5a0000-0000-4000-8000-000000000001", number, title, who="me", **AGREED)
    item(writer, "5b5b0000-0000-4000-8000-000000000001", 4, "Run the review", who="me", **AGREED)
    item(writer, "5c5c0000-0000-4000-8000-000000000001", 5, "Clear the loft", **AGREED)
    follow_work(writer)
    item(writer, CID, 6, "Book the venue", who="programme", **AGREED)
    item(writer, CID, 7, "Find the receipt", **AGREED)

    found = part(root)

    # A listed plan still cannot say whose an item with no owner value is; another person's item names nothing.
    assert found["gaps"] == {"owner_not_declared": {"Garage": 3, "Work": 1}}
    assert [row["title"] for row in found["rows"]] == ["Clear the loft"]
    assert agenda.prepare(root, 40000)["counts"]["agreed_undated"] == 1
    # Until the person answers, an undeclared plan's items never come up: the part asks the agent to ask once. A plan
    # that declared its owner values has its answer, so the ask leaves it out.
    assert found["declare"] == agenda.declare_line(["Garage"])
    # The guard rides in the line: a hook client never opens the skill reference.
    assert "never in a crisis turn" in found["declare"] and "never decide it yourself" in found["declare"]


def test_a_vault_commitment_value_counts_by_its_agreed_attribute_and_an_unknown_one_is_named(vault):
    """A list of agreed values fixed in code would hide a vault's own agreed value; an unknown value counted as
    not agreed would drop the item with no word."""
    root, writer = vault
    follow_work(writer)
    in_flight = {"status.in-flight": {"attributes": {"class": "open"}}}
    overlay(root, {**in_flight, "commitment.promised": {"attributes": {"agreed": True}}})
    item(writer, CID, 1, "Send the signed lease", who="me", kind="outcome", status="in-flight",
         commitment="promised", horizon="week")
    item(writer, CID, 2, "Run the review", who="programme", kind="outcome", status="in-flight",
         commitment="promised", horizon="week")
    assert [row["title"] for row in part(root)["rows"]] == ["Send the signed lease"]

    overlay(root, in_flight)
    found = part(root)

    # Only the owner's row can be a lost follow-up; a legacy value on another person's row names nothing.
    assert found == {"gaps": {"unknown_commitment": 1}}


def test_an_unreadable_registry_names_the_plans_and_counts_no_follow_up(vault):
    """A registry read as empty would report that the owner has no agreed work, which is a false empty day."""
    root, writer = vault
    follow_work(writer)
    item(writer, CID, 1, "Send the signed lease", who="me", **AGREED)
    registry_path(root).write_bytes(b"entries: [")

    block = agenda.prepare(root, 40000)

    assert block["counts"]["agreed_undated"] == 0 and agenda.AGREED_UNDATED not in block
    assert any(name.startswith("Work") and "could not read plan statuses" in name
               for name in block["unchecked"]["unavailable"])


def shed(dated: bool) -> str:
    """A Records collection that keeps follow-ups in rows, with or without dates."""
    dates = "dated: {starts: due_on}\n" if dated else ""
    return (f"---\ntype: collection\nexomem_id: {SHED}\ntitle: Shed jobs\nsemantic_profile: records\n"
            f"collection_version: 1\nschema_version: 1\nlifecycle: active\n{dates}follow_up: {{owner: who}}\n"
            "view_mode: summary\nstorage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
            "item_schema:\n  natural_key: [title]\n  fields:\n    title: {type: string, required: true}\n"
            "    due_on: {type: date}\n    who: {type: string}\n---\n")


def test_records_that_keep_follow_ups_are_named_with_their_route_and_build_no_index(vault, monkeypatch):
    """Follow-ups kept in Records rows sit outside every part; a silent omission would read as no follow-ups, and
    an index built only to find them would cost every write."""
    root, writer = vault
    writer.create_collection(SHED_PATH, shed(dated=False), why="jobs", scaffold=False)
    writer.create_collection(TRIPS_PATH, shed(dated=True).replace(SHED, TRIPS).replace("Shed jobs", "Trips"),
                             why="trips", scaffold=False)
    writer.append_record(SHED, item={"title": "Fix the hinge", "who": "me"}, why="job")
    parsed: list[str] = []
    check = date_index._needs_index

    def counted(text):
        parsed.append(text)
        return check(text)

    monkeypatch.setattr(date_index, "_needs_index", counted)
    monkeypatch.setattr(date_index, "_NEEDS_INDEX", {})  # a cache filled by an earlier test would hide the parse
    found = part(root)
    again = part(root)

    assert found == again
    assert found["gaps"]["follow_ups_in_records"]["collections"] == ["Shed jobs", "Trips"]
    assert found["gaps"]["follow_ups_in_records"]["read_with"]["tool"]
    assert "rows" not in found and "more" not in found and "declare" not in found
    state = writer.handle.connection.execute("SELECT collection_id FROM item_date_state").fetchall()
    assert (SHED,) not in state and (TRIPS,) in state
    # The manifest check behind the read is cached by the manifest's hash: one parse at most, never one per read.
    assert len([text for text in parsed if "title: Shed jobs" in text]) == 1


def test_a_remainder_in_one_plan_gets_a_ready_call_that_returns_its_items(vault):
    """A remainder with no route leaves the agent to guess a query; a route that returns the wrong items would
    have it raise someone else's work."""
    root, writer = vault
    follow_work(writer)
    mine = [f"Errand {number}" for number in range(1, 6)]
    for number, title in enumerate(mine, start=1):
        item(writer, CID, number, title, who="me", **AGREED)
    item(writer, CID, 6, "Run the review", who="programme", **AGREED)
    item(writer, CID, 7, "Await the quote", who="me", **{**AGREED, "status": "waiting"})

    found = part(root)
    route = found["read"]["route"]
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == route["tool"])
    with request_scope(owner_principal(surface="mcp")), preview_store(root, writer.handle):
        answer = invoke_command(command, root, **route["args"])

    assert found["more"] == 2 and len(found["rows"]) == 3
    assert sorted(row["title"] for row in answer["rows"]) == mine


def test_a_remainder_in_two_plans_names_each_plan_with_its_count(vault):
    root, writer = vault
    follow_work(writer)
    other_plan(writer, "5c5c0000-0000-4000-8000-000000000001", "Loft", "{vault_owner_default: true}", fields="")
    for number in range(1, 5):
        item(writer, CID, number, f"Errand {number}", who="me", **AGREED)
        item(writer, "5c5c0000-0000-4000-8000-000000000001", 10 + number, f"Loft job {number}", **AGREED)

    found = part(root)
    served = {}
    for row in found["rows"]:
        served[row["in"]] = served.get(row["in"], 0) + 1

    assert found["more"] == 5
    assert found["read"]["plans"] == {plan: 4 - served.get(plan, 0) for plan in ("Loft", "Work")}


def test_follow_ups_never_cost_a_dated_row_and_keep_more_exact(vault):
    """Follow-ups that pushed out today's items hid the day itself, `more` that drifted from the count would make
    the agent claim items that do not exist, and a count without `move` let a crisis answer bring up the person's plans.
    The whole rule beside no row pushed a small reply past its limit, so a count alone carries the short rule."""
    import copy

    root, writer = vault
    follow_work(writer)
    for number in range(1, 13):
        item(writer, CID, number, f"Dated errand {number}", who="me", window_start="2026-12-11", **AGREED)
    for number in range(13, 16):
        item(writer, CID, number, f"Agreed errand {number}", who="me", **AGREED)
    read = reading(root)
    dated_only = copy.copy(read)
    dated_only.rows = [row for row in read.rows if row.part != agenda._AGREED_PART]
    dated_only.counts = {**read.counts, agenda.AGREED_UNDATED: 0}

    states, beside_a_cut_day = [], False
    for cap in range(3000, 0, -10):
        block, alone = agenda.block_for(read, cap), agenda.block_for(dated_only, cap)
        found = block.get(agenda.AGREED_UNDATED, {})
        rows = len(found.get("rows", ()))
        assert block.get("today") == alone.get("today") and block.get("cut") == alone.get("cut"), cap
        assert found.get("more", 0) == 3 - rows and found.get("move") == (agenda.MOVE if rows else agenda.MOVE_ALONE)
        # Only the counts and the call for the rest may pass the two rooms.
        rest = agenda.size({"read_all": block["read_all"]}) if "read_all" in block else 0
        assert not rows or agenda.size(block) - rest <= max(cap, agenda.size(alone) + cap * agenda.FOLLOW_UP_TENTHS // 10), cap
        beside_a_cut_day = beside_a_cut_day or bool(rows and alone.get("cut"))
        state = (rows, "read" in found)
        if not states or states[-1] != state:
            states.append(state)

    assert beside_a_cut_day  # a day too full for its own rows still carries a follow-up
    assert states[0] == (3, False) and states[-1] == (0, False)


def test_the_census_serves_the_part_with_owner_values_and_a_put_off_item_in_open(vault):
    """A census that dropped the part, or kept a put-off item there, would disagree with recall about the same day."""
    root, writer = vault
    follow_work(writer)
    other_plan(writer, "5c5c0000-0000-4000-8000-000000000001", "Loft", "{vault_owner_default: true}", fields="")
    item(writer, CID, 1, "Send the signed lease", who="me", **AGREED)
    item(writer, CID, 2, "Call the bank", who="me", snooze_until="2026-12-12", snooze_note="after payday", **AGREED)
    item(writer, "5c5c0000-0000-4000-8000-000000000001", 3, "Clear the loft", **AGREED)

    reply = census(root)
    rows = rows_by_title(reply)

    assert (rows["Send the signed lease"]["part"], rows["Send the signed lease"]["owner_key"]) == (
        "agreed_undated", "me")
    assert (rows["Clear the loft"]["part"], rows["Clear the loft"]["owner_key"]) == ("agreed_undated", None)
    assert rows["Call the bank"]["part"] == "open"
    assert rows["Call the bank"]["deferral"] == {"until": "2026-12-12", "words": "after payday"}
    block = agenda.prepare(root, 40000)
    assert reply["counts"]["agreed_undated"] == block["counts"]["agreed_undated"] == 2
    assert block[agenda.AGREED_UNDATED]["put_off"] == 1
    meanings = {entry["part"]: entry["meaning"] for entry in reply["row_schema"]["parts"]}
    assert list(meanings)[-2:] == ["agreed_undated", "open"]


def test_a_revise_of_who_the_owner_is_changes_the_next_recall_without_a_rebuild(vault):
    """`vault_owner` lives in the manifest, not the index; an index copy would serve the old owner until a rebuild."""
    root, writer = vault
    follow_work(writer, "{owner: who, deferred_until: snooze_until, deferral_note: snooze_note, "
                        "vault_owner: [programme]}")
    item(writer, CID, 1, "Send the signed lease", who="me", **AGREED)
    assert "rows" not in part(root)

    follow_work(writer)

    assert [row["title"] for row in part(root)["rows"]] == ["Send the signed lease"], agenda.prepare(root, 40000)
    assert date_index.unseeded(writer.handle.connection) == []
    assert writer.handle.connection.execute("SELECT ready FROM item_date_state WHERE collection_id=?",
                                            (CID,)).fetchone() == (1,)



def test_a_busy_day_still_carries_the_owner_ask(vault):
    """Without room of its own the ask would never show on a busy day, and an undeclared plan's items never come up."""
    root, writer = vault
    other_plan(writer, "5a5a0000-0000-4000-8000-000000000001", "Garage", "{owner: who}")
    item(writer, "5a5a0000-0000-4000-8000-000000000001", 1, "Sort the tools", who="me", **AGREED)
    follow_work(writer)
    for number in range(2, 14):
        item(writer, CID, number, f"Errand number {number} for the afternoon", who="me",
             window_start="2026-12-11", **AGREED)

    block = agenda.prepare(root, 6000)  # the default recall budget; the agenda gets its reserved share

    assert block["cut"]["rows"] > 0, block  # the dated rows alone fill the reserve
    assert block[agenda.AGREED_UNDATED]["declare"] == agenda.declare_line(["Garage"])


@pytest.mark.parametrize("answer, owner", [("vault_owner: [me]", {}), ("vault_owner_default: true", {"who": "programme"})])
def test_a_plan_that_declared_its_owner_is_not_asked_about_again(vault, answer, owner):
    """One item outside the answer kept the question in every recall after the person had answered it."""
    root, writer = vault
    follow_work(writer, "{owner: who, " + answer + "}")
    item(writer, CID, 1, "Sort the tools", **owner, **AGREED)

    found = part(root)

    assert found["gaps"]["owner_not_declared"] == {"Work": 1} and "declare" not in found
