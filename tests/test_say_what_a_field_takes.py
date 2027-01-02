"""A field says which values it takes, and a call in another form that means one thing is read or told what to send.

Every case calls the public tools through an in-process MCP client, as an agent does, with invented data.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastmcp import Client
from test_collection_field_admission import GUEST
from test_collection_store_service import call, service  # noqa: F401
from test_records_receipt_names_the_row import _tool, served  # noqa: F401
from test_single_purpose_tools_mcp import _call, _session, build  # noqa: F401

from evermatter import commands, openai_tools, public_surface, search_scope, writer_lease
from evermatter import server as server_module
from evermatter.capabilities import OPENAI_LIST
from evermatter.cli_ops import OpError
from evermatter.governance.principal import owner_principal, request_scope

FILES = "Knowledge Base/Records/Loans/_collection.md"
LOANS = "8f3c6f0a-6a70-4b43-9a5e-2d1f0c7b9e11"
PLANS = "Knowledge Base/Planning/Repairs/_collection.md"
ROWS = (
    {"title": "Ladder", "status": "out", "kind": "tool", "paid": 5},
    {"title": "Drill", "status": "out", "kind": "tool", "paid": 7},
    {"title": "Atlas", "status": "back", "kind": "book", "paid": 1},
    {"title": "Novel", "status": "out", "kind": "book", "paid": 2},
    {"title": "Rope", "kind": "tool", "paid": 4},
)
BY_STATUS = {"back": 1, "out": 3, None: 1}

#: Every form that means the rows per value of one column.
ONE_GROUP = (
    {"group_by": ["status"], "count": True},
    {"group_by": "status", "count": True},
    {"group_by": ["status"], "op": "count"},
    {"function": "count", "group_by": ["status"]},
    {"group_by": ["status"], "metrics": [{"op": "count"}]},
    {"group_by": ["status"], "measures": [{"op": "count"}]},
    {"op": "group", "column": "status"},
)


def _manifest(strategy: str) -> str:
    return f"""---
type: collection
exomem_id: {LOANS}
title: Loans
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title: {{type: string, required: true}}
    status: {{type: string}}
    kind: {{type: string}}
    paid: {{type: integer}}
views:
  by-status:
    query: {{aggregate: "group:status"}}
---
"""


def _create(root, text: str) -> None:
    call(root, "record_memory", action="create", manifest_path=FILES, manifest_text=text, why="Track loans", scaffold=False)


def _ask(name: str, arguments: dict):
    async def scenario(client):
        return await _call(client, name, arguments)
    return scenario


async def _when_free(ask) -> dict:
    """The reply once it asks for no retry: on a slow machine the store or the search index can still be busy."""
    for _ in range(20):
        reply = await ask()
        retry = (reply.get("result", reply).get("error") or {}).get("retry")
        if not retry:
            break
        await asyncio.sleep(retry["after_s"])
    return reply


def _found(reply: dict) -> list:
    """The hits of an answered search."""
    assert "hits" in reply["result"], json.dumps(reply["result"])
    return reply["result"]["hits"]


def _groups(reply: dict) -> dict:
    return {row["value"]: row["count"] for row in reply["aggregate"]["groups"]}


def _message(reply: dict) -> str:
    assert reply["error"]["code"] == "BAD_AGGREGATE", reply
    return reply["error"]["message"]


def _call_in(message: str) -> dict:
    """The complete call that a refusal gives, read from its text as an agent reads it."""
    return json.JSONDecoder().raw_decode(message[message.index("Call query_records with ") + 24:])[0]


@pytest.fixture
def files(build):  # noqa: F811
    """A server over a vault that keeps `Loans` in files."""
    async def fill(client):
        made = await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": FILES, "manifest_text": _manifest("markdown-items"), "why": "Track loans", "scaffold": True}})
        assert "error" not in made, made
        for row in ROWS:
            added = await _call(client, "add_record", {"collection": "Loans", "item": row, "why": "Lend"})
            assert "error" not in added, added

    server = build()
    _session(server, fill)
    return server


@pytest.fixture
def store(served, service):  # noqa: F811
    """A function that sends calls to a server over a vault that keeps `Loans` in the store."""
    _create(service.root, _manifest("sqlite"))
    for row in ROWS:
        call(service.root, "record_memory", action="append", collection=LOANS, why="Lend", item=row)

    async def run(calls):
        async with Client(server_module.build_server(require_auth=False)) as client:
            return [await _when_free(lambda each=each: _tool(client, *each)) for each in calls]

    return lambda *calls: asyncio.run(run(calls))


def _check_the_forms(replies: list[dict]) -> None:
    """Every object gives the answer of the string that it means, over the rows of `Loans`."""
    *grouped, rows, counted, total = replies
    assert [_groups(reply) for reply in grouped] == [BY_STATUS] * (len(ONE_GROUP) + 2)
    assert rows["aggregate"]["count"] == counted["aggregate"]["count"] == 5 and total["aggregate"]["sum"] == 19


FORMS = [("query_records", {"collection": LOANS, "options": options}) for options in (
    *({"aggregate": form} for form in ONE_GROUP), {"aggregate": "group:status"}, {"view": "by-status"},
    {"aggregate": {"count": True}}, {"aggregate": {"op": "count"}}, {"aggregate": {"op": "sum", "column": "paid"}})]


def test_an_object_that_means_one_form_is_answered_as_that_form_from_files(files) -> None:
    async def scenario(client):
        return [await _call(client, *each) for each in FORMS]

    _check_the_forms(_session(files, scenario))


def test_an_object_that_means_one_form_is_answered_as_that_form_from_the_store(store) -> None:
    _check_the_forms(store(*FORMS))


def test_a_group_by_two_columns_gives_the_query_that_answers_it_with_the_callers_filters(store) -> None:
    filters = [{"column": "status", "op": "ne", "value": "back"}, {"column": "paid", "op": "gt", "value": 1}]
    two = {"group_by": ["kind", "status"], "metrics": [{"op": "sum", "column": "paid"}, {"op": "count"}]}
    asked = {"collection": LOANS, "filters": filters, "options": {"aggregate": two}}
    [refused] = store(("query_records", asked))
    message = _message(refused)
    send = _call_in(message)
    [answer] = store(("query_records", send))
    assert "groups" in answer, answer
    found = {(row["kind"], row.get("status")): (row["sum_paid"], row["count"]) for row in answer["groups"]}
    # `ne` keeps the row with no status, as the same filter does without an aggregate.
    assert found == {("tool", "out"): (12, 2), ("book", "out"): (2, 1), ("tool", None): (4, 1)}
    [plain] = store(("query_records", {"collection": LOANS, "filters": filters}))
    assert len(plain["rows"]) == sum(count for _, count in found.values())

    # Files answer no typed query; the refusal says so and gives the calls that do work there.
    assert "kept in files refuses that query" in message and '"group:kind", "group:status"' in message

    [count_only] = store(("query_records", {"collection": LOANS, "options": {
        "aggregate": {"group_by": ["status", "kind"], "op": "count"}}}))
    [answer] = store(("query_records", _call_in(_message(count_only))))
    assert "groups" in answer, answer
    assert sum(row["count"] for row in answer["groups"]) == 5 and len(answer["groups"]) == 4


def test_a_collection_in_files_refuses_that_query_and_answers_the_strings_beside_it(files) -> None:
    async def scenario(client):
        ask = {"collection": LOANS}
        refused = await _call(client, "query_records", {**ask, "options": {
            "aggregate": {"group_by": ["kind", "status"], "op": "count"}}})
        typed = await _call(client, "query_records", _call_in(_message(refused)))
        kinds = await _call(client, "query_records", {**ask, "options": {"aggregate": "group:kind"}})
        return refused, typed, kinds, await _call(client, "query_records", {
            **ask, "filters": [{"column": "kind", "op": "eq", "value": "book"}], "options": {"aggregate": "group:status"}})

    refused, typed, kinds, books = _session(files, scenario)
    assert 'Send "group:kind" for the values, then filter on kind and send "group:status"' in _message(
        refused).replace("there, send", "Send")
    assert "error" in typed
    assert _groups(kinds) == {"tool": 3, "book": 2} and _groups(books) == {"back": 1, "out": 1}


@pytest.mark.parametrize(("aggregate", "says"), [
    ({"group_by": ["status"]}, ('"group:status"', '"distinct:status"')),
    ({"op": "count", "column": "status"}, ('"count" for all rows', '"group:status"')),
    ({"op": "sum"}, ('"sum:<column>"',)),
    ({"group_by": ["status"], "count": True, "having": {"count": 2}}, ("no part having", "group:<column>")),
    ({"group_by": ["status"], "metrics": [{"op": "count", "as": "n"}]}, ("no part as",)),
    ({"group_by": ["status"], "count": False}, ("count takes only true",)),
    ({"op": "sum", "function": "avg", "column": "paid"}, ("op takes one name",)),
    ({"op": "median", "column": "paid"}, ("median is no function", "min, max, sum")),
    ({"group_by": ["status"], "metrics": []}, ('"group:status"',)),
    ({"group_by": ["status"], "metrics": [{}]}, ("names no function",)),
    ({"group_by": [["status"]], "op": "count"}, ("group_by takes column names",)),
    ({"group_by": ["kind"], "op": "latest", "column": "paid"}, ("no query gives latest:paid", '"group:kind"')),
    ({"metrics": [{"op": "sum", "column": "paid"}, {"op": "count"}]}, ('"sum_paid"', '"sum:paid", "count"')),
    ({"group_by": ["a", "b", "c", "d", "e"], "op": "count"}, ("at most 4 group columns",)),
    ({}, ("names no function", "group:<column>")),
])
def test_an_object_that_means_no_one_form_is_refused_with_what_to_send(build, aggregate, says) -> None:  # noqa: F811
    message = _message(_session(build(), _ask("query_records", {"collection": "Loans", "options": {"aggregate": aggregate}})))
    assert all(part in message for part in says), message


def test_an_object_beside_a_query_is_refused_without_a_second_query_to_send(build) -> None:  # noqa: F811
    options = {"query": {"sql": 'SELECT count(*) AS n FROM "Loans"'},
               "aggregate": {"group_by": ["kind", "status"], "op": "count"}}
    message = _message(_session(build(), _ask("query_records", {"options": options})))
    assert "Leave `aggregate` out" in message and "Call query_records" not in message


def test_a_value_that_is_no_object_keeps_its_refusal_and_a_string_with_no_function_lists_group(files) -> None:
    async def scenario(client):
        ask = {"collection": LOANS}
        return [await _call(client, "query_records", {**ask, "options": {"aggregate": each}}) for each in (3, "status")]

    number, bare = _session(files, scenario)
    assert "aggregate: Input should be a valid string" in json.dumps(number)
    assert "distinct,group" in _message(bare)


def test_a_withheld_column_reads_as_one_that_does_not_exist(service) -> None:  # noqa: F811
    """The object form reaches the same refusal as the string, and a refusal of the form names no more than was sent."""
    _create(service.root, _manifest("sqlite").replace(
        "    status: {type: string}", "    status: {type: string, classification: location}"))
    call(service.root, "record_memory", action="append", collection=LOANS, why="Lend", item=ROWS[0])

    def asked(column, form):
        command, leaf = public_surface.public_surface().resolve(
            "query_records", {"collection": LOANS, "options": {"aggregate": form}}, commands.product_commands_for("mcp"),
            strict=True, passthrough=frozenset())
        return writer_lease.invoke_command(command, service.root, **leaf)

    def refused(column, form):
        with request_scope(GUEST), pytest.raises(OpError) as raised:
            asked(column, form)
        return raised.value.code, str(raised.value).replace(f"{column}", "<asked>")

    forms = {"string": lambda name: f"group:{name}", "object": lambda name: {"group_by": [name], "count": True},
             "two": lambda name: {"group_by": ["kind", name], "op": "count"}}
    for kind, form in forms.items():
        assert refused("status", form("status")) == refused("nowhere", form("nowhere")), kind
    assert refused("status", forms["object"]("status")) == refused("status", forms["string"]("status"))
    with request_scope(owner_principal(surface="mcp")):
        assert asked("status", forms["object"]("status"))["aggregate"]["groups"] == [{"value": "out", "count": 1}]


def test_a_query_of_plans_reads_the_same_forms_and_gives_the_query_of_its_active_items(build) -> None:  # noqa: F811
    from lifecycle_fixtures import PLANNING_PATH, planning_manifest

    async def scenario(client):
        made = await _call(client, "manage_memory", {"operation": "plans.create", "arguments": {
            "manifest_path": PLANNING_PATH, "manifest_text": planning_manifest(), "why": "Plan", "scaffold": True}})
        assert "error" not in made, made
        for title in ("Fix the gate", "Oil the hinge"):
            added = await _call(client, "add_plan_item", {"collection": "Delivery plan", "item": {"title": title}, "why": "Do"})
            assert "error" not in added, added
        ask = {"collection": "Delivery plan"}
        return [await _call(client, "query_plan_items", {**ask, "options": {"aggregate": each}}) for each in (
            *({**form, **({"group_by": "kind"} if "group_by" in form else {"column": "kind"})} for form in ONE_GROUP),
            "group:kind", {"group_by": ["kind", "status"], "op": "count"})]

    *grouped, two = _session(build(), scenario)
    assert [_groups(reply) for reply in grouped] == [{"work-item": 2}] * (len(ONE_GROUP) + 1)
    query = _call_in(_message(two))["options"]["query"]
    assert query["where"] == {"field": "lifecycle", "op": "eq", "value": "active"}
    assert query["group_by"] == [{"field": "kind"}, {"field": "status"}]


#: Pages that all speak of a harbour, by path: each is the answer of another field.
PAGES = {
    "Entities/People/Mara Quill.md": ("type: entity\nentity_type: person", "Mara Quill keeps the harbour."),
    "Entities/Organizations/Tide Office.md": ("type: entity\nentity_type: organization", "The harbour office."),
    "Evidence/Berth Receipt.md": ("type: evidence", "A receipt of the harbour."),
    "Notes/Insights/Berth Choice.md": (
        "type: insight", "## Observations\n\n- [decision] The harbour closes at dusk.\n- [finding] The harbour is deep."),
}


@pytest.mark.parametrize(("scope", "send", "finds"), [
    ("Entities/People", {"types": ["entity"], "filters": {"page.frontmatter:/entity_type": {"$eq": "person"}}},
     {"Mara Quill"}),
    ("Knowledge Base/Entities", {"types": ["entity"]}, {"Mara Quill", "Tide Office"}),
    ("evidence", {"types": ["evidence"]}, {"Berth Receipt"}),
    ("observations", {"options": {"kinds": ["observation"]}}, {"Berth Choice"}),
    ("decisions", {"options": {"categories": ["decision"]}}, {"Berth Choice"}),
])
def test_a_scope_that_names_a_folder_or_a_sort_of_content_names_the_field_for_it(
    build, vault, scope, send, finds,  # noqa: F811
) -> None:
    for path, (front, body) in PAGES.items():
        page = vault / "Knowledge Base" / path
        page.parent.mkdir(parents=True, exist_ok=True)
        title = page.stem
        page.write_text(f"---\n{front}\nstatus: active\ncreated: 2026-03-01\nupdated: 2026-03-01\n---\n\n# {title}\n\n{body}\n",
                        encoding="utf-8")

    async def scenario(client):
        refused = await _call(client, "search_memory", {"query": "harbour", "options": {"scope": scope}})
        return refused, await _when_free(lambda: _call(client, "search_memory", {
            "query": "harbour", **send, "options": {"mode": "keyword", **send.get("options", {})}}))

    refused, answered = _session(build(), scenario)
    message = refused["result"]["error"]["message"]
    assert json.dumps(send)[1:-1] in message and "kb, vault or kb-only" in message
    assert {title for title in (path.split("/")[-1][:-3] for path in PAGES) if title in str(_found(answered))} == finds


@pytest.mark.parametrize(("scope", "left"), [
    ("Entities/People/Harbour Crew", "Harbour Crew"), ("Notes/Insights/Berths/North Quay", "Berths/North Quay"),
    ("Entities/People", None), ("Notes/Insights", None)])
def test_a_folder_inside_the_one_that_a_field_takes_is_named_as_left_out(scope, left) -> None:
    said = str(search_scope.refusal(scope))
    assert ("That searches more than you named" in said) is (left is not None)
    assert left is None or f'the folder "{left}" inside it' in said


def test_a_scope_with_no_field_of_its_own_says_so_and_the_three_values_still_work(build) -> None:  # noqa: F811
    async def scenario(client):
        return [await _call(client, "search_memory", {"query": "harbour", "options": {"scope": scope}})
                for scope in ("Shelf/Box 4", "", "kb", "vault", "kb-only")]

    folder, empty, *taken = _session(build(), scenario)
    for refused in (folder, empty):
        assert "types, projects, tags or filters" in refused["result"]["error"]["message"]
    for reply in taken:
        _found(reply)


def test_the_list_of_openais_apps_reads_the_same_forms_and_lists_one_type() -> None:
    surface = public_surface.public_surface(OPENAI_LIST)
    offered = commands.product_commands_for("mcp")
    def leaf(name, arguments):
        return surface.resolve(name, arguments, offered, strict=True, passthrough=frozenset())[1]

    for name in ("query_records", "query_plan_items"):
        assert leaf(name, {"collection": "Loans", "options": {"aggregate": ONE_GROUP[0]}})["aggregate"] == "group:status"
        assert leaf(name, {"collection": "Loans", "options": {"aggregate": "count"}})["aggregate"] == "count"
        with pytest.raises(OpError, match="valid string"):
            leaf(name, {"collection": "Loans", "options": {"aggregate": 3}})
    with pytest.raises(OpError, match="Leave scope out and send .*types.*evidence"):
        leaf("search_memory", {"query": "harbour", "options": {"scope": "evidence"}})
    with pytest.raises(OpError, match="valid string"):
        leaf("search_memory", {"query": "harbour", "options": {"scope": 3}})
    assert "fields.started" in openai_tools.TOOLS["create_note"].texts["type"]


def test_create_note_says_what_each_type_needs_and_the_note_writer_agrees(build, vault) -> None:  # noqa: F811
    """The text is read from the registry that the writer checks, so each refusal names what the text named."""
    overlay = vault / "Knowledge Base" / "_Schema" / "note-types.yaml"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("schema_version: 1\nentries:\n  field-trial:\n"
                   "    label: Field trial\n    description: A trial outdoors.\n    parent: experiment\n"
                   "    attributes: {role: compiled, folder: Field Trials}\n", encoding="utf-8")

    async def scenario(client):
        listed = {tool.name: tool for tool in await client.list_tools()}["create_note"]
        help_ = await _call(client, "read_instructions", {"topic": "create_note"})
        needs = help_["arguments"]["type"]["description"]
        refusals = {}
        for entry in needs.removeprefix("Needs: ").removesuffix(".").split("; "):
            kind, names = entry.split(": ")
            reply = await _call(client, "create_note", {
                "title": "Cold frame", "content": "## Observations\n- [finding] Seeds sprouted.\n", "type": kind,
                "preview": True})
            refusals[kind] = names.split(", "), reply["error"]["message"]
        complete = await _call(client, "create_note", {
            "title": "Cold frame", "content": "## Observations\n- [finding] Seeds sprouted.\n", "type": "experiment",
            "fields": {"domain": "gardening", "started": "2026-03-01", "duration": "2 weeks"},
            "unlinked_reason": "The first note here"})
        return listed.input_schema["properties"]["type"]["description"], needs, refusals, complete

    text, needs, refusals, complete = _session(build(), scenario)
    assert text == ("Needs: research-note: project; experiment: fields.domain, fields.started, fields.duration; "
                    "production-log: fields.medium.")
    assert set(refusals) == {"research-note", "experiment", "production-log", "field-trial"}, needs
    for names, message in refusals.values():
        assert f"(missing: {names})" in message, message
    assert "error" not in complete, complete
