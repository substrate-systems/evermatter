"""The recall agenda block: what the owner has today, waiting, overdue and next, read from the dated-row index."""

import datetime as dt

import pytest
from test_collection_store_writer import CID
from test_collection_store_writer import manifest_path as plan_path
from test_collection_store_writer import manifest_text as plan_text

from evermatter import agenda, page_ids, time_zone_setting
from evermatter.collection_store import connection, date_index
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.init import init_vault

VISITS = "5e7a0000-0000-4000-8000-000000000001"
VISITS_PATH = "Knowledge Base/Records/Visits/_collection.md"
NOW = dt.datetime(2026, 12, 11, 10, 0, tzinfo=dt.UTC)


def key(number: int) -> str:
    return f"{number:08d}-0000-4000-8000-000000000000"


def dated_plan() -> str:
    """The writer tests' plan manifest, with its window fields, a deadline field and the dates it declares."""
    return plan_text("planning").replace(
        "    area: {type: string}\n",
        "    area: {type: string}\n    window_start: {type: date}\n    window_end: {type: date}\n"
        "    deadline: {type: date}\n").replace(
        "lifecycle: active\nstorage:",
        "lifecycle: active\ndated: {starts: window_start, ends: window_end, due: deadline}\nstorage:")


def visits() -> str:
    return (f"---\ntype: collection\nexomem_id: {VISITS}\ntitle: Visits\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\n"
            "dated: {starts: begins, ends: finishes, state: phase, closed_states: [cancelled]}\n"
            "view_mode: summary\nstorage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
            "item_schema:\n  natural_key: [title]\n  fields:\n"
            "    title: {type: string, required: true}\n    begins: {type: datetime}\n"
            "    finishes: {type: date}\n    phase: {type: string}\n---\n")


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """A vault whose store holds a plan and a dated Records collection, read as the owner at a fixed instant."""
    root = tmp_path / "cell"
    init_vault(root)
    monkeypatch.setattr(agenda, "_now", lambda: NOW)
    owner = owner_principal(surface="mcp")
    with request_scope(owner), connection.open_writer(
            connection.store_path(root), lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        writer.create_collection(plan_path("planning"), dated_plan(), why="plan", scaffold=False)
        writer.create_collection(VISITS_PATH, visits(), why="visits", scaffold=False)
        yield root, writer


def plan(writer, number: int, title: str, status="candidate", **dates):
    return writer.append_record(CID, item={"title": title, "status": status, **dates}, item_key=key(number),
                                why="plan")


def visit(writer, number: int, title: str, begins: str, phase="booked", **dates):
    return writer.append_record(VISITS, item={"title": title, "begins": begins, "phase": phase, **dates},
                                item_key=key(number), why="book")


def titles(block, part):
    return [row["title"] for row in block.get(part, [])]


#: A plan item agreed and under way. Planning requires an active item to be committed and out of the inbox, and an
#: outcome needs no parent item.
AGREED = {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}
WHO = "    who: {type: enum, enum: [me, programme]}\n"
SNOOZE = "    snooze_until: {type: date}\n    snooze_note: {type: string}\n"
GARAGE = key(90)
HOUSEHOLD = key(91)


def followed(text: str, follow_up: str, fields: str = WHO) -> str:
    """A plan manifest with more fields and the `follow_up` that names them."""
    return text.replace("    area: {type: string}\n", "    area: {type: string}\n" + fields).replace(
        "lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1)


def other_plan(writer, collection_id: str, title: str, follow_up: str, fields: str = WHO) -> None:
    text = plan_text("planning").replace(CID, collection_id).replace("title: Work\n", f"title: {title}\n")
    writer.create_collection(plan_path("planning").replace("/Work/", f"/{title}/"),
                             followed(text, follow_up, fields), why="plan", scaffold=False)


def item(writer, collection_id: str, number: int, title: str, **values) -> int:
    """Add a plan item and return its row id, which the day's draw hashes."""
    writer.append_record(collection_id, item={"title": title, **values}, item_key=key(number), why="plan")
    (row_id,) = writer.handle.connection.execute(
        "SELECT row_id FROM items WHERE collection_id=? AND item_key=?", (collection_id, key(number))).fetchone()
    return row_id


def follow_work(writer, follow_up: str = "{owner: who, deferred_until: snooze_until, deferral_note: snooze_note, "
                                         "vault_owner: [me]}") -> None:
    """Declare who follows up the fixture's plan, with its owner choice, deferral day and words."""
    writer.revise_collection(CID, manifest_text=followed(dated_plan(), follow_up, WHO + SNOOZE), why="declare",
                             **writer.inspect_collection(CID)["lifecycle_guards"])


def drawn(day: str, row_ids: dict[str, int]) -> list[str]:
    """The titles in the day's draw: the hash of the owner-local day and the row id."""
    import hashlib

    return sorted(row_ids, key=lambda title: (
        hashlib.blake2b(f"{day}:{row_ids[title]}".encode(), digest_size=8).digest(), row_ids[title]))


def test_each_row_lands_in_the_first_part_whose_rule_it_meets(vault):
    """A row listed twice, or a window that ended counted as overdue, would make the day's counts add up wrong."""
    root, writer = vault
    time_zone_setting.set_zone(root, "Europe/Athens")
    plan(writer, 1, "Paint the fence", window_start="2026-12-10", window_end="2026-12-12")
    plan(writer, 2, "Await the quote", status="waiting", window_start="2026-12-24")
    plan(writer, 3, "Renew the permit", deadline="2026-12-09")
    plan(writer, 4, "Order tiles", window_start="2026-12-15")
    plan(writer, 5, "Survey the roof", window_start="2026-12-01", window_end="2026-12-03")
    plan(writer, 6, "Mow", status="cancelled", window_start="2026-12-11")
    plan(writer, 7, "Call the plumber", window_start="2026-12-14")
    visit(writer, 8, "Dentist", "2026-12-11T21:30:00Z")
    visit(writer, 9, "Early meeting", "2026-12-11T22:30:00Z")
    visit(writer, 10, "Cancelled visit", "2026-12-11T08:00:00Z", phase="cancelled")
    visit(writer, 11, "Past visit", "2026-12-01T08:00:00Z")

    block = agenda.prepare(root, 40000)

    assert block["available"] is True, block
    assert block["day"] == "2026-12-11 in Europe/Athens"
    assert block["counts"] == {"today": 2, "waiting": 1, "overdue": 1, "next_days": 3, "ended_open": 1,
                               "agreed_undated": 0}
    assert titles(block, "today") == ["Paint the fence", "Dentist"]
    assert titles(block, "waiting") == ["Await the quote"]
    assert titles(block, "overdue") == ["Renew the permit"]
    assert sorted(titles(block, "next_days")) == ["Call the plumber", "Early meeting", "Order tiles"]
    assert block["ended_open"] == ["Survey the roof"]
    assert block["closed_left_out"] == 1


def test_records_include_ongoing_windows_across_the_local_day_boundary(vault):
    root, writer = vault
    time_zone_setting.set_zone(root, "Europe/Athens")
    visit(writer, 1, "Long exhibit", "2024-01-01T10:00:00Z", finishes="2030-01-01")
    visit(writer, 2, "Overnight visit", "2026-12-10T21:59:00Z", finishes="2026-12-11")
    visit(writer, 3, "Ended visit", "2026-12-10T10:00:00Z", finishes="2026-12-10")
    visit(writer, 4, "Future visit", "2027-01-01T10:00:00Z", finishes="2027-01-02")

    block = agenda.prepare(root, 40000)

    assert block["counts"]["today"] == 2, block
    assert titles(block, "today") == ["Long exhibit", "Overnight visit"]


def test_an_end_with_no_start_is_a_due_date_the_week_before_on_its_day_and_after_it(vault):
    """A deadline read as an ended window would stay hidden until it passed, then ask whether it happened."""
    root, writer = vault
    plan(writer, 1, "File the return", window_end="2026-12-18")
    plan(writer, 2, "Pay the deposit", window_end="2026-12-11")
    plan(writer, 3, "Return the form", window_end="2026-12-09")
    plan(writer, 4, "Await the signature", status="waiting", window_end="2026-12-09")
    plan(writer, 5, "Book the venue", window_end="2027-01-10")

    block = agenda.prepare(root, 40000)

    assert titles(block, "next_days") == ["File the return"]
    assert titles(block, "today") == ["Pay the deposit"]
    assert titles(block, "overdue") == ["Return the form"] and block["overdue"][0]["id"]
    assert titles(block, "waiting") == ["Await the signature"]
    assert block["counts"]["ended_open"] == 0 and "Book the venue" not in str(block)


def test_a_due_declaration_keeps_the_planning_window_default(vault):
    root, writer = vault
    declaration = dated_plan().replace(
        "{starts: window_start, ends: window_end, due: deadline}", "{due: deadline}"
    )
    writer.revise_collection(CID, manifest_text=declaration, why="declare deadlines",
                             **writer.inspect_collection(CID)["lifecycle_guards"])
    plan(writer, 1, "Book a trainer", window_start="2026-12-11", window_end="2026-12-11")
    plan(writer, 2, "File the return", deadline="2026-12-09")

    block = agenda.prepare(root, 6000)

    assert titles(block, "today") == ["Book a trainer"]
    assert titles(block, "overdue") == ["File the return"]


@pytest.mark.parametrize("bad_overlay", [b"entries: [", b"\xff"])
def test_an_unreadable_planning_registry_cannot_reopen_a_settled_item(vault, bad_overlay):
    from evermatter.planning_values import registry_path

    root, writer = vault
    overlay = registry_path(root)
    overlay.write_text("schema_version: 1\nentries:\n  status.waiting: {attributes: {class: done}}\n", encoding="utf-8")
    plan(writer, 1, "Await the quote", status="waiting", kind="outcome", commitment="committed",
         window_start="2026-12-11")
    assert agenda.prepare(root, 6000)["counts"]["today"] == 0
    overlay.write_bytes(bad_overlay)
    visit(writer, 2, "Dentist", "2026-12-11T12:00:00Z")

    block = agenda.prepare(root, 6000)

    assert titles(block, "today") == ["Dentist"]
    assert block["counts"]["waiting"] == 0 and not block.get("plans")
    assert any("could not read plan statuses" in text for text in block["unchecked"]["unavailable"])


def test_a_mixed_vault_reports_that_file_plans_are_outside_agenda_coverage(vault):
    from test_planning_mutation import _manifest

    from evermatter import planning
    from evermatter.plan_memory import plan_memory

    root, _ = vault
    path = "Knowledge Base/Planning/Trips/_collection.md"
    manifest = _manifest().replace("title: Planning work", "title: Trips").replace(
        "    area:\n      type: string\n", "    area:\n      type: string\n    window_start: {type: date}\n"
    )
    planning.create_collection(root, path, manifest, why="make a file plan")

    plan_memory(root, "add", collection=path, item={"title": "Book a trainer", "window_start": "2026-12-11"},
                why="capture the visit")
    assert plan_memory(root, "query", collection=path)["rows"][0]["title"] == "Book a trainer"

    block = agenda.prepare(root, 6000)

    assert "no dated, waiting or overdue items found in the collections checked" in agenda.counts_line(block)
    assert "File collections, if present, were unchecked" in agenda.counts_line(block)


def test_a_start_with_no_end_is_on_its_day_and_never_ended(vault):
    """Ending a start-only item on its start day would ask the owner, every day after, whether it happened."""
    root, writer = vault
    plan(writer, 1, "Begin the course", window_start="2026-12-08")
    plan(writer, 2, "Open the shop", window_start="2026-12-11")

    block = agenda.prepare(root, 40000)

    assert block["counts"]["ended_open"] == 0 and "ended_open" not in block
    assert titles(block, "today") == ["Open the shop"]


def test_a_date_value_is_compared_with_the_local_date_not_the_utc_one(vault, monkeypatch):
    """In a zone behind UTC the date 12 December is not today at 22:00 on the 11th, whatever the UTC clock says."""
    root, writer = vault
    time_zone_setting.set_zone(root, "America/New_York")
    plan(writer, 1, "Ship the parcel", window_start="2026-12-12")
    monkeypatch.setattr(agenda, "_now", lambda: dt.datetime(2026, 12, 12, 3, 0, tzinfo=dt.UTC))  # 22:00, 11 Dec, New York

    block = agenda.prepare(root, 40000)

    assert block["counts"]["today"] == 0 and titles(block, "next_days") == ["Ship the parcel"]


def test_a_row_id_is_the_one_the_edit_tools_take(vault):
    """An id that differs from the one the query tools return would send the owner's next edit to a stale row."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    _, version = writer.current_guards(CID, key(1))
    assert agenda.prepare(root, 40000)["today"][0]["id"] == page_ids.part_id(key(1), version)


def test_a_collection_still_building_is_named_with_its_cause_and_never_read_as_empty(vault):
    """A collection that is warming reported as having no dates would tell the owner nothing is booked."""
    root, writer = vault
    writer.handle.connection.execute("UPDATE item_date_state SET ready=0, cause=? WHERE collection_id=?",
                                     (date_index.DECLARATION, VISITS))
    writer.handle.connection.commit()
    block = agenda.prepare(root, 40000)
    assert block["unchecked"]["warming"] == ["Visits (indexing its dates after its date fields changed)"]
    assert "Visits (indexing its dates after its date fields changed)" in agenda.counts_line(block)


def test_a_dated_collection_with_no_index_state_is_named_as_warming(vault):
    """A restored or imported store holds no state row until seeding runs; reading it as ready would show no dates."""
    root, writer = vault
    writer.handle.connection.execute("DELETE FROM item_date_state WHERE collection_id=?", (VISITS,))
    writer.handle.connection.commit()
    block = agenda.prepare(root, 40000)
    assert block["unchecked"]["warming"] == ["Visits (indexing its dates after an upgrade or restore)"]


def test_a_status_the_registry_does_not_know_is_in_no_list_and_is_named(vault):
    """Listing an item whose status class cannot be read could show a finished commitment as open."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    writer.handle.connection.execute("UPDATE item_dates SET status='parked' WHERE family='planning'")
    writer.handle.connection.commit()
    block = agenda.prepare(root, 40000)
    assert block["counts"]["today"] == 0 and block["unchecked"]["unchecked_statuses"] == ["parked"]


def room(block):
    """What the block takes of its cap: all but the call for the rest, which rides on top."""
    return agenda.size({key: value for key, value in block.items() if key != "read_all"})


def test_a_small_budget_keeps_the_counts_and_says_how_many_rows_were_cut(vault):
    """An agenda that outgrew its quarter of a tiny reply would crowd out the answer it is meant to prompt."""
    root, writer = vault
    for number in range(1, 8):
        plan(writer, number, f"Errand {number}", window_start=f"2026-12-{12 + number % 4:02d}")
    full = agenda.prepare(root, 40000)
    tight = agenda.prepare(root, 1200)
    assert full["counts"] == tight["counts"] and "cut" not in full
    assert room(tight) <= 300 and "read_all" in tight and "read_all" not in full
    assert tight["cut"]["rows"] == full["counts"]["next_days"] - len(tight.get("next_days", []))


def test_counts_that_overrun_a_tiny_cap_still_ride_rather_than_the_block_vanishing():
    """At max_chars 500 a busy owner's counts overran the cap, the block was dropped and the day read as empty."""
    day = agenda._Day(dt.date(2026, 12, 11), dt.UTC, None, "no time zone is set")
    reading = agenda.Reading(day)
    reading.counts.update(today=3, waiting=2, overdue=4, next_days=9, ended_open=5)
    reading.undated = [f"Plan {number}" for number in range(8)]
    reading.per = {"Plan A": 18}

    block = agenda.block_for(reading, 125)

    assert block["counts"] == {"today": 3, "waiting": 2, "overdue": 4, "next_days": 9, "ended_open": 5}
    assert block["unchecked"] == {"no_dates": 8} and block["cut"]["rows"] == 18


def test_a_tiny_budget_keeps_all_counts_and_coverage_before_plan_names():
    day = agenda._Day(dt.date(2026, 12, 11), dt.UTC, None, "no time zone is set")
    reading = agenda.Reading(day)
    reading.counts.update(today=100, waiting=100, overdue=100, next_days=100, ended_open=100)
    reading.plans = ["Campsite bookings"]
    reading.per = {"Campsite bookings": 400}

    block = agenda.block_for(reading, 125)

    assert room(block) <= 125 and block["read_all"] == agenda.read_all()
    assert block["counts"] == {part: count for part, count in reading.counts.items() if count}
    assert block["cut"]["rows"] == 400
    assert "File collections, if present, were unchecked" in agenda.counts_line(block)


def test_a_caller_who_is_not_the_owner_gets_no_block(vault):
    """The agenda holds the owner's whole schedule; a guest's recall must not carry it."""
    root, _ = vault
    with request_scope(RequestPrincipal(audience_id="principal:guest", surface="mcp")):
        assert agenda.prepare(root, 40000) is None


@pytest.mark.parametrize("connector_limited", [False, True])
def test_a_vault_whose_plans_live_in_files_spends_no_room_on_the_agenda(tmp_path, monkeypatch, connector_limited):
    """A notice on every recall of a file vault pushed map entries and the next move out of small replies."""
    root = tmp_path / "files"
    init_vault(root)
    if connector_limited:
        from evermatter.governance import connector_boundary

        monkeypatch.setattr(connector_boundary, "unrestricted", lambda *_args, **_kwargs: False)
    with request_scope(owner_principal(surface="mcp")):
        assert agenda.prepare(root, 40000) is None


def test_the_utc_date_stands_in_when_no_time_zone_is_set_and_the_block_says_so(vault):
    """Silently reading the day in UTC would move an evening appointment onto the wrong date."""
    root, _ = vault
    block = agenda.prepare(root, 40000)
    assert block["day"].startswith("2026-12-11, the UTC date")


def recall(root, **kwargs):
    from evermatter import commands
    from evermatter.writer_lease import invoke_command

    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    return invoke_command(command, root, **kwargs)


def test_an_untopical_recall_carries_the_agenda_after_positions_and_before_the_map(vault):
    """The owner's question about the day resolves no anchor, so only a reserved block can answer it."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    packet = recall(root, turn="What do I have on today?", max_chars=6000)
    order = list(packet)
    assert order.index("positions") < order.index("agenda") < order.index("map")
    assert packet["agenda"]["today"][0]["title"] == "Paint the fence"
    assert "Agenda for 2026-12-11" in packet["user_summary"] and "1 today" in packet["user_summary"]
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]


@pytest.mark.parametrize("plans_have_dates", [True, False])
def test_recall_keeps_dated_rows_when_plan_names_do_not_fit(vault, plans_have_dates):
    """Checked plans list their names; plans that declare no dates list theirs as unchecked. Either list could crowd
    out the day's commitments, so each collapses to its count before a dated row goes."""
    root, writer = vault
    manifest = dated_plan() if plans_have_dates else plan_text("planning")
    for number, name in enumerate(
        (
            "Library volunteer rota and the spring collection inventory",
            "Maintenance projects for the community workshop and tool library",
            "School garden planting schedule and irrigation checks",
            "Community theatre rehearsal schedule and equipment handover",
        ),
        start=10,
    ):
        writer.create_collection(
            plan_path("planning").replace("/Work/", f"/{name}/"),
            manifest.replace(CID, key(number)).replace("title: Work\n", f"title: {name}\n"),
            why="Add a dated plan",
            scaffold=False,
        )
    plan(writer, 1, "Return the borrowed tools", window_start="2026-12-11")
    visit(writer, 2, "Dentist appointment", "2026-12-14T10:00:00Z")

    packet = recall(root, turn="What do I have on today?", max_chars=2000)

    block = packet["agenda"]
    assert titles(block, "today") == ["Return the borrowed tools"]
    assert titles(block, "next_days") == ["Dentist appointment"]
    assert "cut" not in block
    assert agenda.size(block) <= 500


def test_the_smallest_budget_still_carries_the_counts_within_the_agendas_quarter(vault):
    """At max_chars 500 the agenda has about 125 characters: it keeps its counts rather than crowding out the reply."""
    root, writer = vault
    for number in range(1, 6):
        plan(writer, number, f"Errand {number}", window_start="2026-12-11")
    packet = recall(root, turn="What do I have on today?", max_chars=500)
    assert room(packet["agenda"]) <= 125
    assert packet["agenda"]["counts"]["today"] == 5 and packet["agenda"]["cut"]["rows"] == 5


@pytest.mark.parametrize("dated", [{"window_start": "2026-12-11"}, {"window_start": "2026-12-13"}],
                         ids=["today", "next days"])
def test_a_reply_with_agreed_follow_ups_stays_within_its_own_limit(vault, dated):
    """The follow-up rule rode past every cap whole, and a reply at the smallest budget came back larger than asked."""
    root, writer = vault
    follow_work(writer)
    for number in range(1, 4):
        item(writer, CID, number, f"Agreed errand {number}", who="me", **AGREED)
    for number in range(4, 10):
        item(writer, CID, number, f"Dated errand {number}", who="me", **dated, **AGREED)
    for max_chars in (500, 600, 700, 1000, 1500, 3000):
        packet = recall(root, turn="What do I have on today?", max_chars=max_chars)
        assert packet["budget"]["used_chars"] <= max_chars, (max_chars, packet["budget"])
        assert packet["agenda"]["agreed_undated"]["move"], max_chars


def test_an_owner_whose_connector_has_a_ceiling_is_told_the_agenda_is_unavailable(vault, monkeypatch):
    """A silent absence would read as an empty day; the owner must hear that this connection cannot see the plans."""
    from evermatter.governance import connector_boundary

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    monkeypatch.setattr(connector_boundary, "unrestricted", lambda *_, **__: False)
    packet = recall(root, turn="What do I have on today?", max_chars=6000)
    assert packet["agenda"]["available"] is False and "ceiling" in packet["agenda"]["reason"]
    assert "today" not in packet["agenda"] and "Paint the fence" not in str(packet)


def test_recall_brings_up_the_owners_agreed_follow_ups_that_hold_no_date(vault, monkeypatch):
    """An agreed item with no date reached only a census script: recall never raised it, so it was forgotten."""
    from test_agenda_census import census

    from evermatter import agenda_census

    monkeypatch.setattr(agenda_census, "_now", lambda: NOW)
    root, writer = vault
    follow_work(writer)
    other_plan(writer, GARAGE, "Garage", "{owner: who}")
    other_plan(writer, HOUSEHOLD, "Household", "{vault_owner_default: true}", fields="")
    mine = {title: item(writer, CID, number, title, who="me", **AGREED, **values) for number, title, values in (
        (1, "Send the signed lease", {}), (2, "Return the drill", {}), (3, "Fix the gate", {}),
        (4, "Renew the passport", {"snooze_until": "2026-12-04", "snooze_note": "after the school run ends"}))}
    item(writer, CID, 5, "Book the venue", who="programme", **AGREED)
    item(writer, CID, 6, "Weigh the offer", who="me", kind="outcome", status="planned", commitment="considering",
         horizon="week")
    item(writer, CID, 7, "Await the quote", who="me", **{**AGREED, "status": "waiting"})
    item(writer, CID, 8, "Pay the deposit", who="me", window_start="2026-12-11", **AGREED)
    item(writer, CID, 9, "Call the bank", who="me", snooze_until="2026-12-12", **AGREED)
    for number, title in enumerate(("Sort the tools", "Oil the hinges", "Sweep the floor"), start=10):
        item(writer, GARAGE, number, title, who="me", **AGREED)
    mine["Clear the gutters"] = item(writer, HOUSEHOLD, 13, "Clear the gutters", **AGREED)

    # At the default budget the owner ask for the undeclared plan outranks the second and third rows.
    tight = recall(root, turn="What do I have on today?", max_chars=6000)["agenda"]["agreed_undated"]
    assert tight["declare"] == agenda.declare_line(["Garage"]) and tight["rows"], tight
    assert tight["more"] == 5 - len(tight["rows"])

    packet = recall(root, turn="What do I have on today?", max_chars=12000)

    block = packet["agenda"]
    part = block["agreed_undated"]
    served = [row["title"] for row in part["rows"]]
    assert block["counts"]["agreed_undated"] == 5 and part["more"] == 2, part
    assert served == drawn("2026-12-11", mine)[:3]
    assert titles(block, "today") == ["Pay the deposit"] and titles(block, "waiting") == ["Await the quote"]
    assert part["put_off"] == 1
    assert part["gaps"] == {"owner_not_declared": {"Garage": 3}}
    # The owner ask outlasts the dated rows, as the part's first row does.
    assert part["move"] == agenda.MOVE and part["declare"] == agenda.declare_line(["Garage"])
    passport = next(row for row in part["rows"] if row["title"] == "Renew the passport")
    assert (passport["deferred_until"], passport["deferral_note"]) == ("2026-12-04", "after the school run ends")
    assert all("deferred_until" not in row for row in part["rows"] if row is not passport)
    assert "5 agreed follow-ups for you with no date" in packet["user_summary"]
    # The gaps ride in the part: the person's sentence stays a plain count.
    assert "owner not declared" not in packet["user_summary"] and "owner_not_declared" not in block.get("unchecked", {})
    reply = census(root)
    assert reply["counts"]["agreed_undated"] == block["counts"]["agreed_undated"]
    assert {name: reply["counts"][name] for name in block["counts"]} == block["counts"]


def test_the_hook_renders_the_served_agenda_inside_its_own_ceiling(vault):
    """A hook-fed agent must read the same day the packet states, framed as retrieved data and never past the reserve."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    plan(writer, 2, "Wait for the permit", status="waiting", window_start="2026-12-24")
    block = recall(root, turn="What do I have on today?", max_chars=6000)["agenda"]
    packet = {"map": {"generation": "map", "ref": "exomem://map", "items": []}, "agenda": block}

    text, *_ = hook._format_map_with_slice(packet, 6000, "")

    assert '- agenda:' in text and "1 today, 1 waiting" in text
    assert '"Paint the fence" in "Work"' in text and '"Wait for the permit"' in text
    assert hook._AGENDA_SHARE == agenda.RESERVE_SHARE
    assert hook._AGENDA_FOLLOW_UP_TENTHS == agenda.FOLLOW_UP_TENTHS
    # The hook runs without the package, so it keeps its own copy of the part names; a renamed part would vanish.
    assert hook._AGENDA_PARTS == agenda.PARTS and hook._AGENDA_ENDED == agenda.ENDED
    assert hook._AGENDA_AGREED == agenda.AGREED_UNDATED
    narrow, *_ = hook._format_map_with_slice(packet, 200, "")
    assert len(hook._format_agenda_block(block, 50)) <= 50 and "- agenda" in narrow


def test_the_hook_cuts_follow_ups_and_dated_lines_apart_at_every_ceiling(vault):
    """A hook client skips `recall_context`, so the hook is its only view: a cut that dropped a dated line for a
    follow-up, kept `move` with no row, or miscounted what it dropped would hide or invent agreed work."""
    import re

    from evermatter._hooks import evermatter_retrieve_nudge as hook

    root, writer = vault
    follow_work(writer)
    other_plan(writer, GARAGE, "Garage", "{owner: who}")
    item(writer, GARAGE, 20, "Sort the tools", who="me", **AGREED)
    for number in range(1, 5):
        item(writer, CID, number, f"Dated errand {number}", who="me", window_start="2026-12-11", **AGREED)
    for number in range(5, 8):
        item(writer, CID, number, f"Agreed errand {number}", who="me", **AGREED)
    block = recall(root, turn="What do I have on today?", max_chars=8000)["agenda"]
    follow_ups = [row["id"] for row in block[agenda.AGREED_UNDATED]["rows"]]
    dated = [row["id"] for row in block["today"]]
    assert len(follow_ups) == 3 and len(dated) == 4 and "cut" not in block

    lines = hook._format_agenda_block(block, 100000).splitlines()
    header = [line for line in lines if "follow-ups for you: 3" in line]
    assert len(header) == 1 and "not checked: 1 " in header[0]
    # The gap rides in the header only: a separate gap line would be one more line for the cut to drop first.
    assert [line for line in lines if "whose items" in line] == header
    start = lines.index(header[0])
    assert lines[start + 1].endswith(agenda.MOVE)
    # The plan with no owner declaration gets the ask, named, right after the first follow-up.
    assert lines[start + 3].endswith(agenda.declare_line(["Garage"])) and '"Garage"' in lines[start + 3]
    # The session context cuts this text again from its end, so the dated lines lead.
    keep_order = [*dated, *follow_ups]
    assert [ref for line in lines for ref in re.findall(r"\[([^\]]+)\]$", line)] == keep_order

    named_apart = False
    # The same day in a vault with no follow-up.
    dated_only = {name: value for name, value in block.items() if name != agenda.AGREED_UNDATED}
    dated_only["counts"] = {**block["counts"], agenda.AGREED_UNDATED: 0}
    # The server's own cut adds rows that no line holds; the hook counts them with the dated rows it dropped.
    for unlisted, served in ((0, block), (2, {**block, "cut": {"rows": 2}})):
        whole = len(hook._format_agenda_block(served, 100000))
        rooms = [(cap, extra) for cap in range(whole, -1, -1) for extra in (0, 600)]
        for cap, extra in rooms:
            text = hook._format_agenda_block(served, cap, extra)
            assert len(text) <= cap + extra
            kept = [ref for line in text.splitlines() for ref in re.findall(r"\[([^\]]+)\]$", line)]
            assert [ref for ref in kept if ref in dated] == dated[:len(set(kept) & set(dated))], (cap, kept)
            assert [ref for ref in kept if ref in follow_ups] == follow_ups[:len(set(kept) & set(follow_ups))], cap
            assert kept == [ref for ref in keep_order if ref in kept], (cap, kept)
            if extra:
                # With room of their own, the follow-ups cost no dated line.
                alone = hook._format_agenda_block({**dated_only, "cut": served.get("cut")}, cap)
                assert [ref for ref in dated if ref in text] == [ref for ref in dated if ref in alone], (cap, text)
            assert (agenda.MOVE in text) == any(ref in follow_ups for ref in kept), cap
            # Below the shortest count line the hook falls back to the heading alone, which counts nothing.
            phrase = re.search(r"((?:\d+ (?:follow-up|dated item)s?(?: and )?)+) not shown", text)
            if kept or phrase:
                expected = {"follow-up": len(follow_ups) - len(set(kept) & set(follow_ups)),
                            "dated item": len(dated) - len(set(kept) & set(dated)) + unlisted}
                not_shown = {noun: int(count) for count, noun in re.findall(r"(\d+) (follow-up|dated item)",
                                                                            phrase.group(1) if phrase else "")}
                # Dropping only the owner ask counts no row, so no "not shown" line is due then.
                assert not_shown == {noun: count for noun, count in expected.items() if count}, (cap, text)
                named_apart = named_apart or len(not_shown) == 2
    assert named_apart

    # Compare like cuts on a client that also renders the stance. The omission notice takes its own space.
    empty_turn = {"map": {"items": [], "generation": "g1"},
                  "stance": {"state": "ready", "items": [{"text": "s" * 80} for _ in range(8)]}}
    for client in range(400, 4000, 50):
        shown, alone = (hook._format_session_context({**empty_turn, "agenda": day}, 6000, "", client_max_chars=client)[0]
                        for day in (block, dated_only))
        # The rule never stands without a follow-up that it rules.
        assert agenda.MOVE not in shown or follow_ups[0] in shown, (client, shown)
        if (hook._CONTEXT_CUT_LINE in shown) != (hook._CONTEXT_CUT_LINE in alone):
            continue  # the day alone just fits; the notice that more was left out takes its own few characters
        assert [ref for ref in dated if ref in shown] == [ref for ref in dated if ref in alone], (client, shown)


def test_the_hook_keeps_follow_ups_and_their_gaps_at_every_ceiling():
    """A narrow ceiling keeps only the heading; a heading that counted dated items alone would say the owner has
    nothing to follow up, or hide what could not be checked."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    gaps_only = {"counts": {"today": 0, agenda.AGREED_UNDATED: 0},
                 agenda.AGREED_UNDATED: {"gaps": {"owner_not_declared": {"Garage": 2}}}}
    five = {"counts": {"today": 0, agenda.AGREED_UNDATED: 5},
            agenda.AGREED_UNDATED: {"rows": [{"title": f"Errand {number}", "id": f"r{number}"} for number in range(3)],
                                    "more": 2, "move": agenda.MOVE,
                                    "gaps": {"unknown_commitment": 1}}}
    for block, says in ((gaps_only, "2 agreed items of no declared owner not checked"), (five, "5 follow-ups for you")):
        for cap in range(len(hook._format_agenda_block(block, 100000)), -1, -1):
            text = hook._format_agenda_block(block, cap)
            # Only the last fallback, a bare "check incomplete", may drop the counts.
            assert not text or text == "- agenda: check incomplete." or says in text or "follow-up" in text, (cap, text)
            assert "no dated, waiting or overdue items found" not in text, (cap, text)


def test_the_hook_says_when_the_agenda_could_not_be_read():
    """A hook that drops an unavailable agenda tells a hook-fed agent the day is empty."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    text = hook._format_agenda_block({"available": False, "reason": "The access boundary could not be read."}, 400)
    assert "agenda (unavailable)" in text and "access boundary could not be read" in text


def test_the_hook_keeps_warming_visible_when_collection_names_do_not_fit():
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    names = ["A long collection name " * 24]
    text = hook._format_agenda_block({"counts": {"today": 0}, "unchecked": {"warming": names}}, 400)

    assert "Not fully checked" in text and "warming 1" in text
    assert names[0] not in text


def test_the_hook_renders_the_agenda_when_the_packet_abstained():
    """An untopical turn often resolves nothing; rendering the agenda only beside a map would drop the day exactly then."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    packet = {"abstained": True, "agenda": {"available": True, "counts": {"today": 1},
                                            "today": [{"title": "Paint the fence", "in": "Work"}]}}

    text = hook._format_working_set_block(packet, 2000)

    assert "1 today" in text and '"Paint the fence" in "Work"' in text


def test_the_hook_carries_the_agenda_on_an_empty_turn_and_counts_it_against_each_ceiling():
    """An empty turn that drops the agenda hides the day; one rendered beside a full map must not overrun the ceiling."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    block = {"available": True, "counts": {"today": 1}, "today": [{"title": "Paint the fence", "in": "Work"}]}
    items = [{"title": f"Page {number}", "ref": f"exomem://memory/{number}", "description": "x" * 80}
             for number in range(40)]
    packet = {"map": {"generation": "map", "ref": "exomem://map", "items": items}, "agenda": block}

    session, *_ = hook._format_session_context(packet, 1200, "")
    layout, *_ = hook._format_map_with_slice(packet, 1200, "")

    assert '"Paint the fence" in "Work"' in session and len(session) <= 1200
    assert '"Paint the fence" in "Work"' in layout and len(layout) <= 1200
