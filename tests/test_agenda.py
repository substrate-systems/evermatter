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
    assert block["counts"] == {"today": 2, "waiting": 1, "overdue": 1, "next_days": 3, "ended_open": 1}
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


def test_a_small_budget_keeps_the_counts_and_says_how_many_rows_were_cut(vault):
    """An agenda that outgrew its quarter of a tiny reply would crowd out the answer it is meant to prompt."""
    root, writer = vault
    for number in range(1, 8):
        plan(writer, number, f"Errand {number}", window_start=f"2026-12-{12 + number % 4:02d}")
    full = agenda.prepare(root, 40000)
    tight = agenda.prepare(root, 1200)
    assert full["counts"] == tight["counts"] and "cut" not in full
    assert agenda.size(tight) <= 300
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

    assert agenda.size(block) <= 125
    assert block["counts"] == reading.counts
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
    assert agenda.size(packet["agenda"]) <= 125
    assert packet["agenda"]["counts"]["today"] == 5 and packet["agenda"]["cut"]["rows"] == 5


def test_an_owner_whose_connector_has_a_ceiling_is_told_the_agenda_is_unavailable(vault, monkeypatch):
    """A silent absence would read as an empty day; the owner must hear that this connection cannot see the plans."""
    from evermatter.governance import connector_boundary

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-11")
    monkeypatch.setattr(connector_boundary, "unrestricted", lambda *_, **__: False)
    packet = recall(root, turn="What do I have on today?", max_chars=6000)
    assert packet["agenda"]["available"] is False and "ceiling" in packet["agenda"]["reason"]
    assert "today" not in packet["agenda"] and "Paint the fence" not in str(packet)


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
    # The hook runs without the package, so it keeps its own copy of the part names; a renamed part would vanish.
    assert hook._AGENDA_PARTS == agenda.PARTS and hook._AGENDA_ENDED == agenda.ENDED
    narrow, *_ = hook._format_map_with_slice(packet, 200, "")
    assert len(hook._format_agenda_block(block, 50)) <= 50 and "- agenda" in narrow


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
