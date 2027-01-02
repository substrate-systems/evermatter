"""An agent reads what is due across every plan with `query_plan_items`, and changes any row from that reply alone."""

import asyncio
import datetime as dt
import shutil
from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT
from fastmcp import Client
from test_agenda import HOUSEHOLD, NOW, VISITS_PATH, dated_plan, other_plan, plan, visit, visits
from test_agenda import vault as vault  # noqa: F401 - the agenda's store fixture
from test_collection_store_service import RELEASE_PLAN_ID
from test_collection_store_service import call as grouped
from test_collection_store_service import service as service  # noqa: F401 - the running service
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID
from test_write_intake import _mcp_server

from evermatter import agenda, agenda_census, commands, public_tools, query_data
from evermatter.cli_ops import OpError
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.query_engine import runtime
from evermatter.writer_lease import invoke_command

TODAY = NOW.date()
STUDIO, GARDEN = RELEASE_PLAN_ID, HOUSEHOLD


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [NOW]
    monkeypatch.setattr(agenda, "_now", lambda: now[0])
    monkeypatch.setattr(agenda_census, "_now", lambda: now[0])
    return now


def ask(root, *, who=None, **wire):
    """`query_plan_items` as its public tool translates it, through the dispatcher."""
    tool = public_tools.TOOLS["query_plan_items"]
    sent = tool.model.model_validate(wire).model_dump(exclude_none=True)
    name, leaf = tool.translate(sent, public_tools.Context(lambda _name: frozenset()))
    assert name == "read_agenda"
    command = next(one for one in commands.product_commands_for("mcp") if one.name == name)
    with request_scope(who or owner_principal(surface="mcp")):
        return invoke_command(command, root, **leaf)


def titles(reply):
    return [row["title"] for row in reply["rows"]]


async def mcp(client, tool, *, refused=False, **args):
    result = await client.call_tool(tool, args, raise_on_error=False)
    reply = result.structured_content
    failed = result.is_error or not isinstance(reply, dict) or "error" in reply or reply.get("success") is False
    assert failed is refused, result
    return str(result.content) if refused else reply


@pytest.fixture
def studio(service, monkeypatch, tmp_path):  # noqa: F811
    """Two plans and a dated Records collection in a running service, and its MCP server."""
    schema = Path("Knowledge Base/_Schema")
    shutil.copytree(FIXTURE_VAULT / schema, service.root / schema, dirs_exist_ok=True)
    for cid, name in ((STUDIO, "Studio"), (GARDEN, "Garden")):
        text = sqlite_text(dated_plan()).replace(CID, cid).replace("title: Work", f"title: {name}")
        grouped(service.root, "plan_memory", action="create", why="Keep the jobs",
                manifest_path=f"Knowledge Base/Planning/{name}/_collection.md", manifest_text=text)
    grouped(service.root, "record_memory", action="create", why="Keep the visits",
            manifest_path=VISITS_PATH, manifest_text=visits())
    return service.root, _mcp_server(monkeypatch, tmp_path)


def day(offset: int) -> str:
    return (TODAY + dt.timedelta(days=offset)).isoformat()


def test_an_agent_pages_through_what_is_due_and_completes_and_moves_rows_from_that_reply_alone(studio):
    """An agent saw a count and no rows, or a row that no edit took, and had to guess which plan to open."""
    root, server = studio

    async def scenario():
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(Client(server))
            for plan_name, title, dates in (
                ("Studio", "Return the gallery keys", {"window_start": day(0), "window_end": day(0)}),
                ("Garden", "Prune the quince", {"window_start": day(-1), "window_end": day(1)}),
                ("Garden", "Pay the seed invoice", {"deadline": day(-2)}),
                ("Studio", "Hang the lights", {"window_start": day(3), "window_end": day(3)}),
                ("Studio", "Write the catalogue", {}),
            ):
                await mcp(client, "add_plan_item", collection=plan_name, why="Agreed on site", item={
                    "title": title, "kind": "outcome", "status": "active", "commitment": "committed",
                    "horizon": "week", **dates})
            await mcp(client, "add_record", collection="Visits", why="Booked", item={
                "title": "Glazier", "begins": f"{day(2)}T09:00:00Z", "phase": "booked"})

            # A small recall holds the counts and not every row, and names the call that serves the rest.
            packet = await mcp(client, "recall_context", turn="What do I have to do?", max_chars=2500)
            rest = packet["agenda"]["read_all"]
            assert rest == {"tool": "query_plan_items", "args": {"due": "all"}}, packet["agenda"]

            first = await mcp(client, rest["tool"], **rest["args"], limit=2)
            assert titles(first) == ["Prune the quince", "Return the gallery keys"]
            assert first["counts"] == {"today": 2, "waiting": 0, "overdue": 1, "next_days": 2, "ended_open": 0,
                                       "agreed_undated": 0, "open": 1}
            assert (first["total"], first["returned"], first["truncated"]) == (5, 2, True)
            assert first["user_summary"].startswith(f"Agenda for {day(0)}")
            assert "This page holds 2 of 5 items, and more follow. 1 more open" in first["user_summary"]

            # A row that the agent closes before it reads on must not make the next page skip one.
            done = first["rows"][1]
            await mcp(client, "edit_plan_item", collection=done["collection"], plan_item=done["id"],
                      status="completed", why="Handed back")
            second = await mcp(client, "query_plan_items", due="all", limit=2, more=first["continuation"])
            assert titles(second) == ["Pay the seed invoice", "Glazier"] and second["total"] == 4
            last = await mcp(client, "query_plan_items", due="all", limit=2, more=second["continuation"])
            assert titles(last) == ["Hang the lights"]
            assert last["truncated"] is False and last["continuation"] is None

            # The reply names each row's date field, so a move needs no look at the plan first.
            late = second["rows"][0]
            fields = second["collections"][late["collection"]]["fields"]
            await mcp(client, "edit_plan_item", collection=late["collection"], plan_item=late["id"],
                      changes={fields["due"]: day(4)}, why="The seller agreed")
            booked = second["rows"][1]
            held = second["collections"][booked["collection"]]
            assert held["row_kind"] == "dated_record"
            change = second["change_with"][held["row_kind"]]
            assert change["tool"] == "edit_record"
            await mcp(client, change["tool"], collection=booked["collection"], record=booked["id"],
                      changes={held["fields"]["starts"]: f"{day(5)}T09:00:00Z"}, why="He asked for a later day")

            after = await mcp(client, "query_plan_items", due="all")
            assert titles(after) == ["Prune the quince", "Hang the lights", "Pay the seed invoice", "Glazier"]
            assert {row["title"]: row.get("due") or row["starts"][:10] for row in after["rows"][2:]} == {
                "Pay the seed invoice": day(4), "Glazier": day(5)}
            overdue = await mcp(client, "query_plan_items", due="overdue")
            assert overdue["rows"] == [] and overdue["total"] == 0 and overdue["counts"]["next_days"] == 3
            rest = await mcp(client, "query_plan_items", due="open")
            assert titles(rest) == ["Write the catalogue"]

            # Without `due`, the tool reads plans as it did.
            plans = await mcp(client, "query_plan_items")
            assert "counts" not in plans and "Studio" in str(plans)
            one = await mcp(client, "query_plan_items", collection="Garden")
            assert {row["title"] for row in one["rows"]} == {"Prune the quince", "Pay the seed invoice"}

    asyncio.run(scenario())


def test_a_connection_with_a_ceiling_gets_no_row_and_no_title(studio, monkeypatch):
    """The agenda crosses every plan, so a connector that sees one plan must not read the others through it."""
    from evermatter.governance import connector_boundary

    root, server = studio
    grouped(root, "plan_memory", action="add", collection=STUDIO, why="Agreed", item={
        "title": "Return the gallery keys", "window_start": day(0)})
    monkeypatch.setattr(connector_boundary, "unrestricted", lambda *_args, **_kwargs: False)

    async def scenario():
        async with Client(server) as client:
            return await mcp(client, "query_plan_items", due="all", refused=True)

    refused = asyncio.run(scenario())
    assert "AGENDA_OWNER_ONLY" in refused and "gallery" not in refused


@pytest.mark.parametrize("caller", ["guest", "unreadable"])
def test_a_page_opens_the_store_for_the_owner_only(vault, monkeypatch, caller):  # noqa: F811
    from evermatter.governance import connector_boundary

    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start=day(0))
    who = None
    if caller == "guest":
        who = RequestPrincipal(audience_id="principal:guest", surface="mcp")
    else:
        def unreadable(*_args, **_kwargs):
            raise connector_boundary.BoundaryUnavailable()

        monkeypatch.setattr(connector_boundary, "unrestricted", unreadable)
    opened = []
    monkeypatch.setattr(runtime, "read_session", lambda *args, **kwargs: opened.append(args))
    with pytest.raises(OpError) as refused:
        ask(root, who=who, due="today")
    assert refused.value.code == ("AGENDA_OWNER_ONLY" if caller == "guest" else "AGENDA_BOUNDARY_UNREADABLE")
    assert not opened


@pytest.fixture
def busy(vault):  # noqa: F811
    """Two plans and a Records collection with rows of one day in all three, an undated one and a late one."""
    root, writer = vault
    other_plan(writer, GARDEN, "Garden", "{owner: who}")
    for number in range(1, 8):
        plan(writer, number, f"Job {number}", window_start=day(number % 3))
    for number in range(11, 15):
        visit(writer, number, f"Visit {number}", f"{day(number % 3)}T10:00:00Z")
    plan(writer, 21, "Late", deadline=day(-3))
    plan(writer, 22, "Ended", window_start=day(-9), window_end=day(-8))
    for number in range(31, 34):
        writer.append_record(GARDEN, item={"title": f"Bed {number}", "status": "candidate"},
                             item_key=f"{number:08d}-0000-4000-8000-000000000000", why="plan")
    return root, writer


@pytest.mark.parametrize("due", ["all", "next_days", "open"])
@pytest.mark.parametrize("limit", [1, 3, 100])
def test_the_pages_hold_each_row_of_the_census_once_and_in_order(busy, due, limit):
    root, _writer = busy
    command = next(one for one in commands.PRODUCT_COMMANDS if one.name == "read_agenda")
    whole = invoke_command(command, root)
    expected = {row["part_id"] for row in whole["rows"]
                if row["part"] == due or due == "all" and row["part"] != "open"}

    seen, more = [], None
    while True:
        page = ask(root, due=due, limit=limit, **({"more": more} if more else {}))
        assert page["counts"] == whole["counts"] and page["total"] == len(expected)
        assert page["returned"] == len(page["rows"]) <= limit
        seen += page["rows"]
        more = page["continuation"]
        assert page["truncated"] is (more is not None)
        if more is None:
            break

    assert [row["id"] for row in seen] == list(dict.fromkeys(row["id"] for row in seen))
    assert {row["id"] for row in seen} == expected and expected
    order = [(agenda_census.PARTS.index(row["part"]), (row.get("starts") or row.get("due") or "")[:10]) for row in seen]
    assert order == sorted(order)


def test_more_alone_goes_on_with_the_same_part(busy):
    """An agent sends `more` and forgets `due`; the list of plans in reply would read as the end of the agenda."""
    root, _writer = busy
    first = ask(root, due="next_days", limit=2)
    second = ask(root, more=first["continuation"])
    assert second["part"] == "next_days" and first["returned"] + second["returned"] == first["total"]


def test_a_page_past_the_reply_bound_ends_early_and_goes_on_from_its_last_row(busy, monkeypatch):
    root, _writer = busy
    whole = ask(root, due="all")
    assert whole["truncated"] is False
    bound = agenda_census._bytes({**whole, "rows": whole["rows"][:3]}) + 400
    monkeypatch.setattr(query_data, "MAX_RESPONSE_BYTES", bound)

    seen, more, pages = [], None, 0
    while more is not None or not pages:
        page = ask(root, due="all", **({"more": more} if more else {}))
        assert agenda_census._bytes(page) <= bound or page["returned"] == 1
        seen += titles(page)
        more, pages = page["continuation"], pages + 1
    assert pages > 1 and seen == titles(whole)


def test_a_stopped_read_says_that_more_follow_and_the_next_call_serves_them(busy, monkeypatch):
    """A page that a time limit cut must never look like the last one."""
    root, _writer = busy
    whole = ask(root, due="all")
    monkeypatch.setitem(runtime.PROFILES["census"], "max_row_visits", 8)
    cut = ask(root, due="all")
    assert cut["truncated"] is True and cut["counts"] == whole["counts"] and cut["returned"] < whole["total"]
    assert cut["complete"] is False and "session_cost_limit" in {entry["reason"] for entry in cut["unchecked"]}
    monkeypatch.undo()


def test_a_continuation_that_cannot_go_on_says_what_to_send(busy, clock):
    root, _writer = busy
    more = ask(root, due="all", limit=1)["continuation"]
    for wire, code, words in (({"due": "overdue", "more": more}, "AGENDA_CONTINUATION_INVALID", "'all'"),
                              ({"due": "all", "more": "not-a-token"}, "AGENDA_CONTINUATION_INVALID", "first page")):
        with pytest.raises(OpError) as refused:
            ask(root, **wire)
        assert refused.value.code == code and words in refused.value.remediation
    clock[0] = NOW + dt.timedelta(days=1)
    with pytest.raises(OpError) as refused:
        ask(root, due="all", more=more)
    assert refused.value.code == "AGENDA_DAY_CHANGED" and "first page" in refused.value.remediation


@pytest.mark.parametrize("wire, named", [
    ({"due": "all", "collection": "Work"}, "collection"),
    ({"due": "today", "filters": [{"column": "status", "op": "eq", "value": "active"}], "sort_by": "title"},
     "filters, sort_by"),
])
def test_due_with_a_plans_own_settings_names_what_to_leave_out(wire, named):
    """Serving every plan to a call that named one would look like that plan's answer."""
    tool = public_tools.TOOLS["query_plan_items"]
    with pytest.raises(public_tools.Refusal, match=f"Leave out {named}"):
        tool.translate(wire, public_tools.Context(lambda _name: frozenset()))


def test_due_offers_each_part_of_the_agenda_and_all():
    """The tool names the parts itself, since a tool list must not load the store that defines them."""
    offered = public_tools.QueryPlanItems.model_json_schema()["properties"]["due"]["anyOf"][0]["enum"]
    assert offered == [agenda.EVERY, *agenda.PART_NAMES.values()]


def test_empty_fields_beside_due_are_no_settings():
    """A client may fill each declared field with an empty value."""
    tool = public_tools.TOOLS["query_plan_items"]
    wire = {"due": "all", "collection": "", "filters": [], "options": {}}
    assert tool.translate(wire, public_tools.Context(lambda _name: frozenset())) == ("read_agenda", {"part": "all"})


def test_a_store_that_cannot_be_read_is_never_an_empty_agenda(vault, monkeypatch):  # noqa: F811
    root, _writer = vault

    def busy_store(*_args, **_kwargs):
        raise runtime.QueryError("QUERY_BUSY")

    monkeypatch.setattr(runtime, "read_session", busy_store)
    reply = ask(root, due="today")
    assert reply["total"] is None and reply["complete"] is False and reply["counts"]["today"] is None
    assert "could not be read: store busy" in reply["user_summary"]
    assert "query_plan_items" in reply["read_instead"] or "plan_memory" in reply["read_instead"]


def test_a_page_that_cannot_hold_a_row_never_says_it_is_complete(vault):  # noqa: F811
    """A past-dated row of a dated list and a plan with no dates were both left out under "nothing overdue"."""
    root, writer = vault
    visit(writer, 1, "Licence", f"{day(-4)}T10:00:00Z")
    other_plan(writer, GARDEN, "Garden", "{owner: who}")  # declares no date field

    for due in ("all", "overdue"):
        reply = ask(root, due=due)
        assert reply["complete"] is False and reply["rows"] == []
        assert {(entry["reason"], entry["collection"]) for entry in reply["unchecked"]} == {
            ("past_dated_rows_not_listed", "Visits"), ("no_dates", "Garden")}
        assert "Visits (past dated rows not listed)" in reply["user_summary"]
    assert {entry["reason"] for entry in ask(root, due="today")["unchecked"]} == {"no_dates"}


def test_a_command_line_is_sent_to_the_subcommand_it_has():
    """`read_agenda` is no command of the CLI, so a pointer to it would send the caller to a command that fails."""
    from evermatter import agenda, capabilities

    with capabilities.active_surface(capabilities.ActiveSurfaceDescriptor("cli", "full", True, ("recall_context",))):
        assert agenda.read_all() == {"tool": "agenda", "args": {}}
