"""A read answers the same on the snapshot route as on the store thread's queue, shape by shape.

OpenSpec serve-records-reads-from-the-last-commit, design D3. Each case runs one read on the queue
route and on the snapshot route at one commit and compares the normalised replies. `ROUTE` declares
which route a case takes today and the exit that keeps it off the snapshot route; a stage that moves
a shape flips its row, and a stage that forgets one fails here. Invented names only.

The curation preview, the curation status and the episode coverage run on a migrated vault, where a curation run
holds a Records step. A work item names no run, so no store serves it. The queries of collections
migrated from Markdown items and from a log run there too: the store holds such a collection
whole, not as a summary. `uniform_release_unproved` has no case: for the owner it needs a grant,
a tombstone or a scope rule. A release rule and a tombstone now read by the ordinary release path
on the read's own snapshot (`restricted_release`).

The restricted classes compare one read of each caller whose release branches: an owner and a
guest under a release rule, an owner under an Access exclusion, a delegated session and a vault
with a lifecycle marker. All of them read on their snapshot (tasks 4.2 to 4.4).
"""

from __future__ import annotations

import json
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass

import pytest
from test_collection_store_file_writers import (
    container_of,
    episode,
    leaf_into_work,
    maintain,
    migrated,
    prepare_and_route,
    record_an_episode,
)
from test_collection_store_migration import WORK, X3_ID, legacy_vault
from test_collection_store_migration import env as env  # noqa: F401  (the pytest fixture)
from test_collection_store_service import CID, ON, append_once_served, call, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_path, manifest_text
from test_records_reads_last_commit import (
    hold_a_candidate,
    read_as,
    rows_kept_in_typed_v1,
    store_read_slots_held,
    store_thread_held,
    with_spans,
)

from evermatter import commands, context_refs, episode_workflow, memory_refs, writer_lease
from evermatter.governance import receipts
from evermatter.governance.principal import request_scope


@dataclass(frozen=True)
class Shape:
    name: str
    tool: str
    arguments: dict
    #: The exit reason that keeps this shape on the queue today, or None when the snapshot route serves it.
    exit: str | None
    #: What a stage that moves the shape runs first, such as holding a candidate.
    setup: object = None
    #: The label of the ordinary path that the read takes on its own snapshot, instead of leaving it.
    inside: str | None = None


PLAN = "Release Plan"
PLAN_ID = "77777777-7777-4777-8777-777777777777"


def a_plan_with_an_item(root):
    """A Planning collection with one committed outcome, made through the owner's own write."""
    text = sqlite_text(manifest_text("planning").replace(CID, PLAN_ID).replace("title: Work", f"title: {PLAN}"))
    call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
         manifest_text=text, why="plan the releases")
    call(root, "plan_memory", action="add", collection=PLAN, why="plan it", item={
        "title": "Ship the release", "kind": "outcome", "status": "active", "commitment": "committed",
        "horizon": "week"})


LINKED = "88888888-8888-4888-8888-888888888888"


def a_collection_with_a_link(root, *, reference=None):
    """A Records collection whose rows declare a link field, with one committed row that holds a link."""
    text = sqlite_text(manifest_text().replace(CID, LINKED).replace("title: Work", "title: Linked").replace(
        "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n"))
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Linked"),
         manifest_text=text, why="rows with links")
    if reference is None:
        reference = memory_refs.memory_ref(memory_refs.new_id())
    append_once_served(root, LINKED, why="a row with a link", item={"title": "Lead", "related": [reference]})


def a_collection_linked_to_a_page(root):
    a_collection_with_a_link(root, reference=context_refs.vault_ref(manifest_path()))


QUERY = dict(action="query", collection=CID, columns=["title"], limit=10)
LINK_FILTER = {"action": "query", "collection": LINKED, "columns": ["title"],
               "filters": [{"column": "related", "op": "exists"}]}
SHAPES = [
    Shape("filtered page", "record_memory",
          {**QUERY, "filters": [{"column": "title", "op": "eq", "value": "Canonical"}]}, exit=None),
    Shape("held candidate", "record_memory", QUERY, exit=None, setup=hold_a_candidate),
    Shape("system fields inside the query", "record_memory",
          {**QUERY, "filters": [{"column": "item_version", "op": "gte", "value": 1}]}, exit=None,
          inside="system_fields"),
    Shape("projected links", "record_memory", {"action": "query", "collection": LINKED, "columns": ["related"]},
          exit=None, setup=a_collection_with_a_link, inside="projected_links"),
    Shape("every column of a linked row", "record_memory", {"action": "query", "collection": LINKED}, exit=None,
          setup=a_collection_with_a_link, inside="projected_links"),
    # A filter on a link field asks whether the link index can be had: a borrow of the index.
    Shape("a filter on a link field", "record_memory", LINK_FILTER, exit=None,
          setup=a_collection_linked_to_a_page, inside="link_index_borrow"),
    Shape("inventory", "record_memory", {"action": "inspect"}, exit=None),
    Shape("describe", "record_memory", {"action": "describe"}, exit=None),
    Shape("inspect", "record_memory", {"action": "inspect", "collection": CID}, exit=None),
    Shape("title lookup", "record_memory", {"action": "find_title", "title": "Canonical"}, exit=None),
    Shape("plan-progress review", "review_memory", {"mode": "plan-progress"}, exit=None),
    Shape("Planning items", "plan_memory", {"action": "query", "collection": PLAN}, exit=None,
          setup=a_plan_with_an_item),
    Shape("Planning inspect", "plan_memory", {"action": "inspect", "collection": PLAN}, exit=None,
          setup=a_plan_with_an_item),
]


#: What differs between two runs of one read: its diagnostics (timings and ids) and its clock reading.
VOLATILE = frozenset({"diagnostics", "generated_at"})


def normalised(reply):
    """The reply without what differs between two runs of one read, a rendered JSON text read as the data it holds."""
    if isinstance(reply, dict):
        return {key: normalised(value) for key, value in reply.items() if key not in VOLATILE}
    if isinstance(reply, list):
        return [normalised(item) for item in reply]
    if isinstance(reply, str) and reply.startswith(("{", "[")):
        try:
            return normalised(json.loads(reply))
        except ValueError:
            return reply
    return reply


def run(root, server, monkeypatch, shape, route):
    """Run one shape on the named route and report the route that answered it, read from its spans."""
    return read_on(server, monkeypatch, route, lambda: call(root, shape.tool, **shape.arguments))


def read_on(server, monkeypatch, route, read):
    """Run ``read`` on the named route and report the route that answered it, read from its spans."""
    with monkeypatch.context() as forced:
        if route == "queue":
            forced.setattr(server, "read_beside", lambda work, *, initial=None, **_: server.call(
                work, wake_maintenance=False, read_only=True, initial=initial))
        reply, spans = with_spans(read)
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    beside = names.get("store.read_beside")
    answered = "snapshot" if beside is not None and beside["fields"]["served"] else "queue"
    exits = sorted(name.removeprefix("store.read_exit.") for name in names if name.startswith("store.read_exit."))
    inside = sorted(name.removeprefix("store.read_inside.") for name in names if name.startswith("store.read_inside."))
    return reply, answered, exits, inside


def disclosure_outcomes(root, after):
    """Compare the durable disclosures, leaving out their envelope IDs and timestamps."""
    events = receipts.event_records(root)
    return len(events), [
        event["outcomes"] for event in events[after:] if event["event_type"] == "disclosure"
    ]


@pytest.mark.parametrize("shape", SHAPES, ids=lambda shape: shape.name)
def test_a_read_answers_the_same_on_both_routes(service, monkeypatch, shape):
    root, server = service.root, runtime._server(service.root)
    if shape.setup is not None:
        shape.setup(root)
    start, _ = disclosure_outcomes(root, 0)
    queued, queue_route, _, _ = run(root, server, monkeypatch, shape, "queue")
    after_queue, queue_disclosures = disclosure_outcomes(root, start)
    beside, beside_route, exits, inside = run(root, server, monkeypatch, shape, "snapshot")
    _, snapshot_disclosures = disclosure_outcomes(root, after_queue)

    assert queue_route == "queue"
    assert normalised(beside) == normalised(queued)
    assert snapshot_disclosures == queue_disclosures
    assert beside_route == ("queue" if shape.exit else "snapshot"), f"{shape.name} moved: flip its exit to None"
    assert exits == ([shape.exit] if shape.exit else []), "the read names the exit that keeps it on the queue"
    assert inside == ([shape.inside] if shape.inside else []), "the read names the ordinary path it took beside the store"


def test_a_query_that_shows_a_link_runs_its_body_and_its_receipt_once(service):
    """Routing sees from the declaration that the query shows a link value, which only the ordinary release path
    projects, so the read starts there. A first try on the Records snapshot left at the body and paid it twice."""
    root = service.root
    a_collection_with_a_link(root)
    reply, spans = with_spans(lambda: call(root, "record_memory", action="query", collection=LINKED,
                                           columns=["title", "related"],
                                           filters=[{"column": "title", "op": "eq", "value": "Lead"}]))
    assert [row["title"] for row in reply["rows"]] == ["Lead"]
    counts = {span["name"].split("@", 1)[0]: span.get("count", 1) for span in spans}
    assert counts["store.read_inside.projected_links"] == 1
    assert (counts["command.body"], counts["command.disclosure_receipt"]) == (1, 1)


def a_guest_under_a_release_rule(root, monkeypatch):
    from test_collection_field_admission import GUEST

    a_rule_that_withholds_one_row(root)
    return GUEST


def the_owner_under_an_access_exclusion(root, monkeypatch):
    """The owner, with an Access exclusion of the store collection's manifest."""
    from test_collection_store_service import OWNER

    from evermatter import access
    from evermatter.kbdir import managed_split

    access.access_config_path(root).write_text(f"excluded: ['{managed_split(manifest_path())}']\n", encoding="utf-8")
    return OWNER


def a_source_restricted_owner(root, monkeypatch):
    """The owner on a connection whose source access is limited, as a RAW protection or a connector ceiling limits it."""
    from test_collection_store_service import OWNER

    from evermatter.governance import raw_protection

    monkeypatch.setattr(raw_protection, "has_unrestricted_access", lambda root, principal, **_: False)
    return OWNER


def a_delegated_session_under_a_rule_that_withholds_one_row(root, monkeypatch):
    """A delegated session under enrolled governance, whose rule names one row of the store collection."""
    from types import SimpleNamespace

    import test_collection_store_governance
    from test_governance_egress import write_scope

    from evermatter.governance import authorization_custody

    call(root, "record_memory", action="append", collection=CID, item_key=PRIVATE, item={"title": "Private row"},
         why="a row that the rule withholds")

    def a_scope_that_names_the_row(vault, **options):
        write_scope(vault, **options)
        scope = vault / SCOPE
        scope.write_text(scope.read_text(encoding="utf-8") + f"refs: [exomem://record/{CID}/{PRIVATE}]\n",
                         encoding="utf-8")

    # The session's governance compiles the scope as it enrols, so the scope names the row before then.
    monkeypatch.setattr(test_collection_store_governance, "write_scope", a_scope_that_names_the_row)
    who = test_collection_store_governance.session(SimpleNamespace(root=root), monkeypatch, paths="Unrelated/**")
    # A host that enrols governance configures its custody, which names the governance as known, not unproven.
    monkeypatch.setenv(authorization_custody.CONTROL_FILE_ENV, str(root.parent / "control.json"))
    return who


def the_owner_beside_a_lifecycle_marker(root, monkeypatch):
    """The owner, in a vault where a governed deletion of an unrelated page has begun."""
    from test_collection_store_service import OWNER

    an_unrelated_page_deleted(root)
    return OWNER


RESTRICTED_CALLERS = [a_guest_under_a_release_rule, the_owner_under_an_access_exclusion, a_source_restricted_owner,
                      a_delegated_session_under_a_rule_that_withholds_one_row, the_owner_beside_a_lifecycle_marker]
#: The shapes that a restricted caller's read took to the queue before stage S2: every store read but a Records query,
#: whose restricted classes have their own cases below, and one filtered page for the source-restricted owner.
RESTRICTED_SHAPES = [shape for shape in SHAPES if shape.name == "filtered page" or shape.arguments.get("action") != "query"
                     or shape.tool != "record_memory"]


def reply_or_refusal(read):
    """The read's reply, or the code and message of its refusal: two routes must agree on either."""
    from evermatter.cli_ops import OpError

    def answer():
        try:
            return read()
        except OpError as error:
            return {"refused": error.code, "message": str(error)}

    return answer


def taken_route(spans):
    """The route that answered a read, read from its spans, and the exits it named.

    A read that the store thread ran records a read store call; one that ran on its own thread records only
    `store.read_beside`, also when its work refused; one that neither records never reached the store.
    """
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    exits = sorted(name.removeprefix("store.read_exit.") for name in names if name.startswith("store.read_exit."))
    if names.get("store.call", {}).get("fields", {}).get("read"):
        return "queue", exits
    return ("snapshot" if "store.read_beside" in names else "never reached the store"), exits


def as_caller(root, who, tool, arguments):
    command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
    with request_scope(who):
        return writer_lease.invoke_command(command, root, **arguments)


@pytest.mark.parametrize("caller", RESTRICTED_CALLERS, ids=lambda caller: caller.__name__.replace("_", " "))
@pytest.mark.parametrize("shape", RESTRICTED_SHAPES, ids=lambda shape: shape.name)
def test_a_restricted_read_answers_the_same_on_both_routes(service, monkeypatch, shape, caller):
    """A guest under a release rule, the owner under an Access exclusion, a source-restricted owner, a delegated
    session and the owner beside a lifecycle marker read every shape on their own snapshot, not on the queue (tasks
    4.2 to 4.4, design D5), and get the queue's reply or refusal."""
    root, server = service.root, runtime._server(service.root)
    if shape.setup is not None:
        shape.setup(root)
    who = caller(root, monkeypatch)
    read = reply_or_refusal(lambda: as_caller(root, who, shape.tool, shape.arguments))
    start, _ = disclosure_outcomes(root, 0)
    queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
    after_queue, queue_disclosures = disclosure_outcomes(root, start)
    beside, spans = with_spans(read)
    _, snapshot_disclosures = disclosure_outcomes(root, after_queue)

    assert queue_route == "queue"
    assert taken_route(spans) == ("snapshot", []), f"{shape.name} left the snapshot route"
    assert normalised(beside) == normalised(queued)
    assert snapshot_disclosures == queue_disclosures


@pytest.fixture
def off_the_route(request, monkeypatch):
    """Which collection the snapshot route leaves to the queue until S3: the service's store collection kept in
    the older typed-v1 encoding when its rows migrate, or a derived collection that the test creates."""
    if request.param == "typed-v1":
        rows_kept_in_typed_v1(monkeypatch)
    return request.param


def a_guest(root, monkeypatch):
    from test_collection_field_admission import GUEST

    return GUEST


def the_owner_under_an_access_exclusion_of_another_path(root, monkeypatch):
    """The owner, with an Access exclusion of a note that none of the read's rows come from."""
    from test_collection_store_service import OWNER

    from evermatter import access

    access.access_config_path(root).write_text("excluded: ['Private/Secret.md']\n", encoding="utf-8")
    return OWNER


#: The callers whose query of a collection off the route reads the rows that the owner reads, less those that a rule
#: withholds, and whether the read takes a disclosure receipt: a caller from whom something can be withheld takes one,
#: and the owner's own exclusion keeps the receipt-free path. The owner under an exclusion of the queried collection
#: itself reads none on either route.
OFF_ROUTE_CALLERS = [(a_guest, True), (a_guest_under_a_release_rule, True), (a_source_restricted_owner, True),
                     (the_owner_under_an_access_exclusion_of_another_path, False)]


@pytest.mark.parametrize(("caller", "discloses"), OFF_ROUTE_CALLERS,
                         ids=[caller.__name__.replace("_", " ") for caller, _ in OFF_ROUTE_CALLERS])
@pytest.mark.parametrize("off_the_route", ["typed-v1", "derived"], indirect=True)
def test_a_restricted_query_of_a_collection_off_the_route_queues_as_the_owners_does(
        off_the_route, service, monkeypatch, caller, discloses):
    """Defect: a restricted caller's Records query of a typed-v1 or derived collection read on its own snapshot,
    ahead of S3, which moves those collections. It queues and names the exit that the owner's query names.

    Defect: queued, it then took the allowance that serves only the owner's whole release, and every restricted
    caller answered `QUERY_RELEASE_CHANGED`. It reads by its own release: the owner's rows, without the row that a
    rule adds and withholds, and a caller from whom a row can be withheld records its disclosure."""
    from test_collection_store_derived import DERIVED, PATH, TEXT

    from evermatter.collection_store import capability

    root = service.root
    query = QUERY
    if off_the_route == "derived":
        monkeypatch.setattr(capability, "RELEASED", ON)
        call(root, "record_memory", action="create", manifest_path=PATH, manifest_text=TEXT, why="derived samples")
        query = {"action": "query", "collection": DERIVED, "limit": 10}
    owner, owner_spans = with_spans(reply_or_refusal(lambda: call(root, "record_memory", **query)))
    who = caller(root, monkeypatch)
    start, _ = disclosure_outcomes(root, 0)
    reply, restricted_spans = with_spans(reply_or_refusal(lambda: as_caller(root, who, "record_memory", query)))
    _, disclosures = disclosure_outcomes(root, start)

    assert taken_route(owner_spans) == ("queue", ["collection_not_served"])
    assert taken_route(restricted_spans) == ("queue", ["collection_not_served"])
    assert "refused" not in owner and "refused" not in reply, reply
    # A row's version and handle may differ by release, so the rows compare by record and title.
    assert ([(row.get("record_id"), row.get("title")) for row in reply["rows"]]
            == [(row.get("record_id"), row.get("title")) for row in owner["rows"]])
    assert "Private row" not in [row.get("title") for row in reply["rows"]]
    assert len(disclosures) == discloses, "a read that can withhold a row records its disclosure"


@pytest.mark.parametrize("files_present", [False, True], ids=["metadata-only", "files-present"])
def test_inventory_reaches_a_tracker_after_retained_projection_paths(service, monkeypatch, files_present):
    from evermatter.collection_store.preview import bound_writer
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    server = runtime._server(root)
    legacy = "Knowledge Base/Records/Legacy Log.md"
    tracker = "---\ntype: tracker\n---\n\n| Date | Entry |\n|---|---|\n"
    (root / legacy).write_text(tracker)
    row_limit = 32
    projected = [f"Knowledge Base/Records/Archive/Export {number}.md" for number in range(row_limit + 1)]
    if files_present:
        (root / projected[0]).parent.mkdir(exist_ok=True)
        for path in projected:
            (root / path).write_text(tracker)

    def retain_projection_metadata():
        with service.manager.mutation_guard(root), bound_writer(root).handle.transaction() as tx:
            tx.executemany(
                "INSERT INTO projection_state(path, kind, state) VALUES (?, 'history', 'current')",
                ((path,) for path in projected),
            )

    server.call(retain_projection_metadata, wake_maintenance=False)
    monkeypatch.setitem(query_runtime.PROFILES["records"], "max_row_visits", row_limit)
    reply, route, _, _ = read_on(server, monkeypatch, "snapshot", lambda: call(root, "record_memory", action="inspect"))

    assert route == "snapshot"
    assert {row["path"] for row in reply["legacy_trackers"]} == {legacy}
    assert not reply["truncated"]["legacy_trackers"]


def change_before_disclosure(monkeypatch, change):
    from evermatter.governance import egress

    emit = egress.emit_boundary_receipt
    attempts = []

    def emit_after_change(collector, **kwargs):
        if kwargs.get("admit") is not None:
            attempts.append(1)
            if len(attempts) == 1:
                change()
        return emit(collector, **kwargs)

    monkeypatch.setattr(egress, "emit_boundary_receipt", emit_after_change)
    return attempts


def test_inventory_rechecks_view_ownership_at_release(service, monkeypatch):
    from evermatter.collection_store.preview import bound_writer

    root = service.root
    server = runtime._server(root)
    path = "Knowledge Base/Records/Legacy Log.md"
    (root / path).write_text("---\ntype: tracker\n---\n\n| Date | Entry |\n|---|---|\n")
    assert {row["path"] for row in call(root, "record_memory", action="inspect")["legacy_trackers"]} == {path}

    def claim_tracker():
        with service.manager.mutation_guard(root), bound_writer(root).handle.transaction() as tx:
            tx.execute("INSERT INTO projection_state(path, kind, state) VALUES (?, 'history', 'current')", (path,))

    attempts = change_before_disclosure(monkeypatch, lambda: server.call(claim_tracker, wake_maintenance=False))
    reply = call(root, "record_memory", action="inspect")

    assert len(attempts) == 2
    assert reply["legacy_trackers"] == []


def test_a_projected_link_rechecks_its_target_holds_at_release(service, monkeypatch):
    from evermatter.collection_store.preview import bound_writer

    root = service.root
    server = runtime._server(root)
    a_collection_with_a_link(root, reference=context_refs.vault_ref(manifest_path()))
    hold_a_candidate(root)

    def change_target_hold():
        with service.manager.mutation_guard(root), bound_writer(root).handle.transaction() as tx:
            changed = tx.execute("UPDATE held_candidates SET updated_at=? WHERE collection_id=?",
                                 ("2026-01-01T00:00:00Z", CID))
            assert changed.rowcount == 1

    attempts = change_before_disclosure(monkeypatch, lambda: server.call(change_target_hold, wake_maintenance=False))
    reply = call(root, "record_memory", action="query", collection=LINKED, columns=["related"])

    assert len(attempts) == 2
    assert reply["rows"][0]["related"]
    assert not reply.get("links_without_page")


#: The row that the fixture's release rule withholds from the guest audience.
PRIVATE = "a2565079-bb38-4040-9aba-07cc972b5855"
SCOPE = "Knowledge Base/_Governance/scopes/patterns.yaml"


def a_rule_that_withholds_one_row(root):
    """A release policy whose scope names one row of the store collection, at ceiling 0 for the guest audience."""
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_rule, write_scope

    call(root, "record_memory", action="append", collection=CID, item_key=PRIVATE, item={"title": "Private row"},
         why="a row that the rule withholds")
    write_scope(root, paths="Unrelated/**")
    scope = root / SCOPE
    scope.write_text(scope.read_text(encoding="utf-8") + f"refs: [exomem://record/{CID}/{PRIVATE}]\n",
                     encoding="utf-8")
    write_rule(root, ceiling=0, audience=GUEST.audience_id)


def compare_routes(root, server, monkeypatch, read):
    """One read on the queue route, then on the snapshot route: both replies, the snapshot's route, exits and inside
    labels, and the disclosures of each."""
    start, _ = disclosure_outcomes(root, 0)
    queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
    after_queue, queue_disclosures = disclosure_outcomes(root, start)
    beside, route, exits, inside = read_on(server, monkeypatch, "snapshot", read)
    _, snapshot_disclosures = disclosure_outcomes(root, after_queue)
    assert queue_route == "queue"
    return queued, beside, (route, exits, inside), (queue_disclosures, snapshot_disclosures)


@pytest.mark.parametrize("guest, titles", [(False, ["Canonical", "Private row"]), (True, ["Canonical"])],
                         ids=["owner", "guest"])
def test_a_release_rule_keeps_each_callers_rows_on_both_routes(service, monkeypatch, guest, titles):
    """An owner read under a release rule and a guest read that the rule withholds a row from both read by the
    ordinary release path on the read's own snapshot (task 4.2), neither on the queue (task 2.4)."""
    from test_collection_field_admission import GUEST
    from test_collection_store_service import OWNER

    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    who = GUEST if guest else OWNER
    queued, beside, route, disclosures = compare_routes(root, server, monkeypatch, lambda: read_as(root, who, QUERY))

    assert sorted(row["title"] for row in queued["rows"]) == titles
    assert queued["returned"] == queued["total_matched"] == len(titles)
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("snapshot", [], ["restricted_release"])


def test_an_access_exclusion_keeps_the_owners_reads_on_the_snapshot_route(service, monkeypatch):
    """An Access exclusion that withholds a store collection leaves the owner's inventory on the snapshot route and
    the collection withheld on both routes. The owner's query of another collection reads by the ordinary release
    path on its snapshot (tasks 2.4 and 4.2)."""
    from test_collection_store_service import KEY

    from evermatter import access
    from evermatter.cli_ops import OpError
    from evermatter.kbdir import managed_split

    root, server = service.root, runtime._server(service.root)
    call(root, "record_memory", action="append", collection=KEY, item={"title": "Filed row"}, why="a visible row")
    access.access_config_path(root).write_text(f"excluded: ['{managed_split(manifest_path())}']\n", encoding="utf-8")
    queued, beside, route, disclosures = compare_routes(
        root, server, monkeypatch, lambda: call(root, "record_memory", action="inspect"))

    assert {row["collection_id"]: row["committed"] for row in queued["collections"]} == {KEY: 1}
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("snapshot", [], [])
    for forced in ("queue", "snapshot"):
        with pytest.raises(OpError) as withheld:
            read_on(server, monkeypatch, forced, lambda: call(root, "record_memory", **QUERY))
        assert withheld.value.code == "COLLECTION_NOT_FOUND", forced
    a_collection_with_a_link(root)
    rows, beside_rows, query_route, _ = compare_routes(root, server, monkeypatch, lambda: call(
        root, "record_memory", action="query", collection=LINKED, columns=["title"], limit=10))
    assert [row["title"] for row in rows["rows"]] == ["Lead"]
    assert normalised(beside_rows) == normalised(rows)
    assert query_route == ("snapshot", [], ["restricted_release"])


def test_a_host_requirement_that_cannot_be_read_withholds_the_collection_on_both_routes(service, monkeypatch):
    """A host requirement that appears but cannot be read limits the owner's connection. The owner's query reads on
    its own snapshot and answers what the queue answers (task 4.2)."""
    from pathlib import Path

    from evermatter.governance import connector_boundary

    root, server = service.root, runtime._server(service.root)
    requirement = root / connector_boundary.requirement_relative_path()
    stamp = root.parent / "host-requirement-stamp"
    stamp.touch()
    lstat = Path.lstat
    read = reply_or_refusal(lambda: call(root, "record_memory", **QUERY))
    # The service's own stop checks its custody through the same path, so the requirement ends with the reads.
    with monkeypatch.context() as unreadable:
        unreadable.setattr(Path, "lstat", lambda path: lstat(stamp) if path == requirement else lstat(path))
        queued, _, _, _ = read_on(server, monkeypatch, "queue", read)
        beside, spans = with_spans(read)

    assert queued.get("refused") == "COLLECTION_NOT_FOUND", queued
    assert normalised(beside) == normalised(queued)
    assert taken_route(spans) == ("snapshot", [])


def a_delegated_session(service, monkeypatch, tmp_path):
    """A delegated session under enrolled governance, whose rule withholds nothing that the read reads."""
    from test_collection_store_governance import session

    from evermatter.governance import authorization_custody

    who = session(service, monkeypatch, paths="Unrelated/**")
    # A host that enrols governance configures its custody, which names the governance as known, not unproven.
    monkeypatch.setenv(authorization_custody.CONTROL_FILE_ENV, str(tmp_path / "control.json"))
    return who


@pytest.mark.parametrize("delegated", [True, False], ids=["delegated session", "guest"])
def test_enrolled_governance_releases_the_same_rows_on_both_routes(service, monkeypatch, tmp_path, delegated):
    """Under enrolled governance a guest read and a delegated session's read compare their policy stamp, the session's
    purpose and grants included, through the receipt's own transaction and read on their snapshot (tasks 4.2 and 4.3).
    """
    from test_collection_field_admission import GUEST

    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session(service, monkeypatch, tmp_path)
    caller = who if delegated else GUEST
    queued, beside, taken, disclosures = compare_routes(
        root, server, monkeypatch, lambda: read_as(root, caller, QUERY))

    assert [row["title"] for row in queued["rows"]] == ["Canonical"]
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0] == [[]]
    assert taken == ("snapshot", [], ["restricted_release"])


def a_governed_deletion_begun(root, path):
    """A governed deletion of the page at ``path`` that has begun: its lifecycle marker withholds the page."""
    from pathlib import PurePosixPath

    from test_collection_store_service import OWNER
    from test_governance_egress import write_scope

    from evermatter.governance import lifecycle
    from evermatter.kbdir import managed_split

    write_scope(root, paths=managed_split(path), default_deny=True)
    with request_scope(OWNER):
        lifecycle.begin_deletion(root, source_rel=path, trash_rel=f"Knowledge Base/trash/{PurePosixPath(path).name}")
    (root / SCOPE).unlink()
    assert lifecycle.is_tombstoned(root, path)


def an_unrelated_page_deleted(root):
    unrelated = "Knowledge Base/Reference/Unrelated.md"
    (root / unrelated).parent.mkdir(exist_ok=True)
    (root / unrelated).write_text("# Unrelated\n", encoding="utf-8")
    a_governed_deletion_begun(root, unrelated)


def test_a_lifecycle_marker_releases_the_owners_rows_by_the_ordinary_path_on_the_snapshot(service, monkeypatch):
    """A vault with a lifecycle marker reads the owner's rows by the ordinary release path on the read's snapshot,
    with the receipt history that validates the marker (task 4.4)."""
    from test_collection_store_service import OWNER

    root, server = service.root, runtime._server(service.root)
    an_unrelated_page_deleted(root)
    queued, beside, route, disclosures = compare_routes(root, server, monkeypatch, lambda: read_as(root, OWNER, QUERY))

    assert [row["title"] for row in queued["rows"]] == ["Canonical"]
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("snapshot", [], ["restricted_release"])


def another_thread(change):
    """Run ``change`` as another session would: the read's own pinned tombstones do not reach it."""
    import threading

    failed = []

    def run():
        try:
            change()
        except BaseException as error:  # noqa: BLE001 - the read's thread re-raises it
            failed.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    worker.join()
    if failed:
        raise failed[0]


def snapshots_decided(monkeypatch):
    """Count the snapshots that a read decided its release on: each pins the vault's tombstones once."""
    from evermatter.governance import lifecycle

    pin, pins = lifecycle.pinned_tombstones, []

    def pinned(vault_root):
        pins.append(1)
        return pin(vault_root)

    monkeypatch.setattr(lifecycle, "pinned_tombstones", pinned)
    return pins


def test_a_delegated_session_that_expires_before_the_release_withholds_the_page_it_decided(
        service, monkeypatch, tmp_path):
    """The release compares the session's part of the policy stamp again under the receipt (task 4.3). A session that
    expires before then withholds the page, and one fresh snapshot answers what the queue answers a read that starts
    after the expiry."""
    from evermatter.governance import egress

    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session(service, monkeypatch, tmp_path)
    expires = who.verified_authorization_session.expires_at
    asked = reply_or_refusal(lambda: read_as(root, who, QUERY))

    def read():
        try:
            return asked()
        except egress.AuthorizationSessionDecisionUnavailable as refused:
            # The tool's own boundary names this refusal to the agent. Both routes must raise it.
            return {"refused": type(refused).__name__}

    decided = snapshots_decided(monkeypatch)
    attempts = change_before_disclosure(monkeypatch, lambda: monkeypatch.setattr("time.time", lambda: expires + 1))
    start, _ = disclosure_outcomes(root, 0)
    reply = read()
    after_reply, disclosed = disclosure_outcomes(root, start)
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)
    _, queue_disclosed = disclosure_outcomes(root, after_reply)

    assert attempts, "the first page reached its release"
    assert len(decided) == 2, "the first page was withheld and one fresh snapshot decided"
    assert reply == {"refused": "AuthorizationSessionDecisionUnavailable"}, reply
    assert normalised(reply) == normalised(queued)
    assert disclosed == queue_disclosed


def test_a_delegated_sessions_rule_withholds_the_row_it_names_on_both_routes(service, monkeypatch):
    """A delegated session's rule withholds the row that it names from the session's query, on its snapshot as on
    the queue, with the same disclosures (task 4.3)."""
    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session_under_a_rule_that_withholds_one_row(root, monkeypatch)
    queued, beside, taken, disclosures = compare_routes(root, server, monkeypatch, lambda: read_as(root, who, QUERY))

    assert "Private row" not in json.dumps(queued) and "Canonical" in json.dumps(queued), queued
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert taken == ("snapshot", [], ["restricted_release"])


@pytest.mark.parametrize("at_the_cap", [False, True], ids=["one grant", "at the stamp's grant cap"])
def test_a_grant_that_a_delegated_decision_read_and_that_is_revoked_withholds_the_page_it_decided(
        service, monkeypatch, tmp_path, at_the_cap):
    """The release compares the session's grants that its decision itself read (task 4.3). A grant added after the
    read's first stamp and revoked before its release leaves the two stamps equal, yet the page it decided under that
    grant is withheld, and one fresh snapshot decides without it. At the stamp's grant cap the added grant leaves the
    decision's session part unreadable, and the page is withheld all the same."""
    import hashlib

    from test_authorization_session_authority import NOW

    from evermatter.collection_store import governance as store_governance
    from evermatter.governance import authorization_session_authority as authority
    from evermatter.governance import policy
    from evermatter.governance import store as governance_store

    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session(service, monkeypatch, tmp_path)
    context = who.verified_authorization_session
    grant = authority.SessionGrant(
        grant_id="a" * 64, authorization_session_id=context.session_id, principal_id=context.principal_id,
        issuer_family=context.issuer_family, audience=who.audience_id, purpose=None, ceiling=6,
        paths=(f"exomem://record/{CID}/{PRIVATE}",), fingerprints=("b" * 64,), scope_ids=("scope",),
        membership=(authority.SessionMembership(f"exomem://record/{CID}/{PRIVATE}", "b" * 64, ("scope",)),),
        # A grant under another policy is part of the session's stamp, and releases nothing here.
        policy_fingerprint="c" * 64, token_jti="token-between", created_at=NOW, expires_at=NOW + 3_000)

    def on_the_session_store(change):
        conn = governance_store.open_authorization_session_connection(root)
        try:
            with conn:
                change(conn)
        finally:
            conn.close()

    if at_the_cap:
        on_the_session_store(lambda conn: conn.executemany(
            "INSERT INTO governance_session_grants(grant_id, authorization_session_id, principal_id, "
            "issuer_family, audience, purpose, ceiling, paths, fingerprints, scope_ids, membership_manifest, "
            "policy_fingerprint, token_jti, status, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, 1, '[]', '[]', '[]', '[]', '', ?, 'active', ?, ?)",
            [(hashlib.sha256(f"grant-{number}".encode()).hexdigest(), context.session_id, context.principal_id,
              context.issuer_family, who.audience_id, f"token-{number}", NOW, NOW + 3_000)
             for number in range(authority._MAX_ITEMS)]))

    decide, added = store_governance.OperationAuthorization.__init__, []

    def decide_after_a_grant(self, *args, **kwargs):
        # The first decision that a snapshot release records, after that read's first stamp.
        if not added and policy._SESSION_DECISIONS.get() is not None:
            added.append(1)
            on_the_session_store(lambda conn: authority._insert_session_grant(
                conn, grant, status="active", prepared_event_id=None))
        decide(self, *args, **kwargs)

    def revoke():
        on_the_session_store(lambda conn: conn.execute(
            "UPDATE governance_session_grants SET status='revoked', revoked_at=? WHERE grant_id=?",
            (NOW + 2, grant.grant_id)))

    monkeypatch.setattr(store_governance.OperationAuthorization, "__init__", decide_after_a_grant)
    decided = snapshots_decided(monkeypatch)
    attempts = change_before_disclosure(monkeypatch, revoke)
    read = reply_or_refusal(lambda: read_as(root, who, QUERY))
    start, _ = disclosure_outcomes(root, 0)
    reply = read()
    after_reply, disclosed = disclosure_outcomes(root, start)
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)
    _, queue_disclosed = disclosure_outcomes(root, after_reply)

    assert added and attempts, "the grant reached the decision and the first page reached its release"
    assert len(decided) == 2, "the first page was withheld and one fresh snapshot decided"
    assert normalised(reply) == normalised(queued)
    assert disclosed == queue_disclosed


def test_an_ended_sessions_title_release_stays_unproven(service, monkeypatch, tmp_path):
    """An ended session gives a fixed part to a release stamp, but never to a title release, which stays unproven
    (`title_release_unproven`) until title release proves an ended session of its own."""
    from evermatter.governance import policy

    root = service.root
    who = a_delegated_session(service, monkeypatch, tmp_path)
    monkeypatch.setattr("time.time", lambda: who.verified_authorization_session.expires_at + 1)

    assert policy.disclosure_authority_stamp(root, who, title_release=True) is None


def test_a_sessions_purpose_that_fails_validation_leaves_its_release_stamp_unproven(service, monkeypatch, tmp_path):
    """An active session whose stored purpose fails validation gets no fixed part. Defect: a check of the session that
    also read its purpose named it ended, though a request that declares its purpose still decides with its grants."""
    from evermatter.governance import policy
    from evermatter.governance import store as governance_store

    root = service.root
    who = a_delegated_session(service, monkeypatch, tmp_path)
    context = who.verified_authorization_session
    assert policy.disclosure_authority_stamp(root, who) is not None, "the valid session's stamp is unproven"
    conn = governance_store.open_authorization_session_connection(root)
    try:
        with conn:
            conn.execute(
                "INSERT INTO governance_session_purpose(authorization_session_id, principal_id, issuer_family, "
                "audience, purpose, status, created_at, expires_at) VALUES (?, ?, ?, ?, ' padded', 'active', 1, ?)",
                (context.session_id, context.principal_id, context.issuer_family, who.audience_id,
                 context.expires_at))
    finally:
        conn.close()

    assert policy.disclosure_authority_stamp(root, who) is None


def test_a_session_store_lock_that_outlasts_a_delegated_read_names_the_governance_store(
        service, monkeypatch, tmp_path, _query_deadline_off_the_runner_clock):
    """A delegated read opens the session store with the read opener, whose wait for a lock ends at the read's
    deadline (task 4.3). Defect: the write opener's busy timeout of 5 s outlasted the Records deadline."""
    import sqlite3
    import threading
    import time

    from evermatter.cli_ops import OpError
    from evermatter.governance import store as governance_store
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    who = a_delegated_session(service, monkeypatch, tmp_path)
    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    held = []

    def locked_at_the_open(opener):
        def open_locked(vault_root, *args, **kwargs):
            if not held:
                # Another write takes the store's lock as the read opens it, past the read's deadline.
                holder = sqlite3.connect(governance_store.sidecar_path(root), check_same_thread=False,
                                         isolation_level=None)
                holder.execute("PRAGMA locking_mode=EXCLUSIVE")
                holder.execute("BEGIN EXCLUSIVE")
                held.append(threading.Timer(query_runtime.WALL_BACKSTOP_MS / 1000 + 1, holder.close))
                held[0].start()
            return opener(vault_root, *args, **kwargs)

        return open_locked

    for name in ("open_authorization_session_connection", "open_authorization_session_read_connection"):
        monkeypatch.setattr(governance_store, name, locked_at_the_open(getattr(governance_store, name)))
    started = time.monotonic()
    try:
        with pytest.raises(OpError) as refused:
            read_as(root, who, QUERY)
        ended = time.monotonic() - started
    finally:
        for timer in held:
            timer.join()

    assert held, "the read opened the session store"
    assert refused.value.code == "QUERY_BUSY" and "governance store" in str(refused.value), refused.value
    assert ended < 2 * query_runtime.WALL_BACKSTOP_MS / 1000, "the read waited past its own deadline"


def test_a_delegated_session_with_more_grants_than_its_stamp_holds_still_queues(service, monkeypatch, tmp_path):
    """More active grants than a release stamp holds raise the session's unavailable error from the grant read. Such a
    session never gives the fixed part of an expired one, which would hide a grant revocation: the read cannot prove
    its stamp, so it queues (`release_policy_unproven`) until task 4.7 (task 4.3)."""
    import hashlib

    from test_authorization_session_authority import NOW

    from evermatter.governance import authorization_session_authority
    from evermatter.governance import store as governance_store

    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session(service, monkeypatch, tmp_path)
    context = who.verified_authorization_session
    grants = governance_store.open_authorization_session_connection(root)
    try:
        with grants:
            grants.executemany(
                "INSERT INTO governance_session_grants(grant_id, authorization_session_id, principal_id, "
                "issuer_family, audience, purpose, ceiling, paths, fingerprints, scope_ids, membership_manifest, "
                "policy_fingerprint, token_jti, status, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, 1, '[]', '[]', '[]', '[]', '', ?, 'active', ?, ?)",
                [(hashlib.sha256(f"grant-{number}".encode()).hexdigest(), context.session_id, context.principal_id,
                  context.issuer_family, who.audience_id, f"token-{number}", NOW, NOW + 3_000)
                 for number in range(authorization_session_authority._MAX_ITEMS + 1)])
    finally:
        grants.close()
    queued, beside, route, disclosures = compare_routes(
        root, server, monkeypatch, reply_or_refusal(lambda: read_as(root, who, QUERY)))

    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("queue", ["release_policy_unproven"], ["restricted_release"])


def test_a_marker_on_a_page_that_the_read_reads_withholds_it_on_both_routes(service, monkeypatch):
    """A governed deletion of the collection's manifest withholds the collection from the owner's query and its
    inventory on both routes, with the same disclosures, and no exit sends either read to the queue (task 4.4)."""
    from test_collection_store_service import OWNER

    root, server = service.root, runtime._server(service.root)
    a_governed_deletion_begun(root, manifest_path())
    for arguments, withheld, inside in (
            (QUERY, {"refused": "COLLECTION_NOT_FOUND", "message": "COLLECTION_NOT_FOUND: collection was not found"},
             ["restricted_release"]),
            ({"action": "inspect"}, None, [])):
        queued, beside, route, disclosures = compare_routes(
            root, server, monkeypatch, reply_or_refusal(lambda arguments=arguments: read_as(root, OWNER, arguments)))
        assert "Canonical" not in json.dumps(queued), queued
        assert withheld is None or queued == withheld, queued
        assert normalised(beside) == normalised(queued)
        assert disclosures[1] == disclosures[0]
        # A refusal never marks the snapshot read served, so `read_on` names only an answered read's route. The
        # empty exit list shows that no exit queued it.
        assert route == ("queue" if withheld else "snapshot", [], inside)


def test_markers_that_fail_closed_withhold_every_page_on_both_routes(service, monkeypatch):
    """A marker that the receipt history cannot validate makes the tombstones fail closed, which withholds every
    governed path. The owner's query and inventory release that answer on the snapshot as the queue does, and the
    release never takes the fail-closed set for a stale one (task 4.4)."""
    from test_collection_store_service import OWNER

    from evermatter.governance import lifecycle

    root, server = service.root, runtime._server(service.root)
    an_unrelated_page_deleted(root)
    for marker in lifecycle._tombstone_root(root).glob("*.json"):
        marker.write_text("{}", encoding="utf-8")
    # A marker that is not an ordinary file leaves the markers without a revision, so only the fail-closed set's own
    # rule lets the release through.
    (lifecycle._tombstone_root(root) / "not-a-file.json").mkdir()
    assert lifecycle.FAIL_CLOSED_TOMBSTONE in lifecycle.tombstoned_paths(root)
    assert lifecycle.tombstone_marker_revision(root) is None
    for arguments in (QUERY, {"action": "inspect"}):
        read = reply_or_refusal(lambda arguments=arguments: read_as(root, OWNER, arguments))
        queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
        beside, spans = with_spans(read)
        assert queue_route == "queue"
        assert "Canonical" not in json.dumps(queued), queued
        assert normalised(beside) == normalised(queued)
        assert taken_route(spans) == ("snapshot", [])


def test_markers_whose_revision_cannot_be_named_queue_the_read(service, monkeypatch):
    """Markers that validate but whose revision cannot be named, as below a reparse point on Windows, would fail every
    release's recheck on the snapshot. The read queues with its own exit and answers as the queue does (task 4.4)."""
    import dataclasses

    from test_collection_store_service import OWNER

    from evermatter.governance import lifecycle

    root, server = service.root, runtime._server(service.root)
    an_unrelated_page_deleted(root)
    read_markers = lifecycle.tombstone_snapshot
    monkeypatch.setattr(lifecycle, "tombstone_snapshot",
                        lambda vault_root: dataclasses.replace(read_markers(vault_root), marker_revision=None))
    queued, beside, route, disclosures = compare_routes(
        root, server, monkeypatch, reply_or_refusal(lambda: read_as(root, OWNER, QUERY)))

    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route[:2] == ("queue", ["lifecycle_markers_unproven"])


def test_an_empty_marker_set_whose_revision_cannot_be_named_reads_on_the_snapshot(service, monkeypatch):
    """Defect: with no marker at all, a marker set whose revision cannot be named queued every restricted read. An empty
    set that the absence check proves reads on its snapshot, and its release proves the markers still absent: a deletion
    that begins before the release withholds the page. The absence check refuses a reparse point in the marker folders'
    ancestry, so such a vault on Windows still queues (design D5)."""
    import dataclasses

    from test_collection_field_admission import GUEST

    from evermatter.governance import lifecycle

    root, server = service.root, runtime._server(service.root)
    read_markers = lifecycle.tombstone_snapshot
    monkeypatch.setattr(lifecycle, "tombstone_snapshot",
                        lambda vault_root: dataclasses.replace(read_markers(vault_root), marker_revision=None))
    read = reply_or_refusal(lambda: read_as(root, GUEST, QUERY))
    queued, beside, route, disclosures = compare_routes(root, server, monkeypatch, read)

    assert "Canonical" in json.dumps(queued), queued
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("snapshot", [], ["restricted_release"])
    attempts = change_before_disclosure(monkeypatch, lambda: another_thread(
        lambda: a_governed_deletion_begun(root, manifest_path())))
    withheld = read()
    assert attempts, "the page reached its release"
    assert "Canonical" not in json.dumps(withheld), withheld


def test_a_marker_made_before_the_release_withholds_the_page_it_decided(service, monkeypatch):
    """The release compares the markers' revision with the one that its decision pinned (task 4.4). A deletion that
    begins before then withholds the page, and one fresh snapshot answers what the queue answers a read that starts
    after it."""
    from test_collection_store_service import OWNER

    root, server = service.root, runtime._server(service.root)
    an_unrelated_page_deleted(root)
    read = reply_or_refusal(lambda: read_as(root, OWNER, QUERY))
    decided = snapshots_decided(monkeypatch)
    attempts = change_before_disclosure(monkeypatch, lambda: another_thread(
        lambda: a_governed_deletion_begun(root, manifest_path())))
    start, _ = disclosure_outcomes(root, 0)
    reply = read()
    after_reply, disclosed = disclosure_outcomes(root, start)
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)
    _, queue_disclosed = disclosure_outcomes(root, after_reply)

    assert attempts, "the first page reached its release"
    assert len(decided) == 2, "the first page was withheld and one fresh snapshot decided"
    assert "Canonical" not in json.dumps(reply), reply
    assert normalised(reply) == normalised(queued)
    assert disclosed == queue_disclosed


def test_a_receipt_lock_held_past_a_marker_vault_read_ends_it_at_its_deadline(
        service, monkeypatch, _query_deadline_off_the_runner_clock):
    """The read validates its pinned markers against the receipt history under the receipt lock, and waits for that
    lock only within its own deadline (task 4.4). Defect: the pin waited out the lock's 30 s bound."""
    import threading
    import time

    from test_collection_store_service import OWNER

    from evermatter.cli_ops import OpError
    from evermatter.governance import lifecycle
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    an_unrelated_page_deleted(root)
    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    # Another session's receipt append changes the receipt history, so the read validates the markers afresh.
    lifecycle._cached_tombstone_snapshot.cache_clear()
    held, done = threading.Event(), threading.Event()

    def another_append():
        with receipts._receipt_lock(root):
            held.set()
            done.wait(60)

    holder = threading.Thread(target=another_append)
    holder.start()
    assert held.wait(10)
    started = time.monotonic()
    try:
        with pytest.raises(OpError) as refused:
            read_as(root, OWNER, QUERY)
        ended = time.monotonic() - started
    finally:
        done.set()
        holder.join()

    assert refused.value.code == "QUERY_TIMEOUT", refused.value
    assert ended < 2 * query_runtime.WALL_BACKSTOP_MS / 1000, "the read waited past its own deadline"


def test_a_release_rule_tightened_before_the_release_withholds_the_page_it_decided(service, monkeypatch):
    """The release compares the policy stamp of its decision again under the receipt (task 4.2). A rule that
    names one more row before then withholds the page, and one fresh snapshot decides under the new rule."""
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import ROW

    root = service.root
    a_rule_that_withholds_one_row(root)
    assert [row["title"] for row in read_as(root, GUEST, QUERY)["rows"]] == ["Canonical"]

    def name_the_canonical_row():
        scope = root / SCOPE
        scope.write_text(scope.read_text(encoding="utf-8").replace(
            f"refs: [exomem://record/{CID}/{PRIVATE}]",
            f"refs: [exomem://record/{CID}/{PRIVATE}, exomem://record/{CID}/{ROW}]"), encoding="utf-8")

    attempts = change_before_disclosure(monkeypatch, name_the_canonical_row)
    start, _ = disclosure_outcomes(root, 0)
    reply = read_as(root, GUEST, QUERY)
    _, disclosed = disclosure_outcomes(root, start)

    assert len(attempts) == 2, "the first page was withheld and one fresh snapshot decided"
    assert reply["rows"] == [] and reply["returned"] == 0
    assert disclosed == [[]], "only the fresh snapshot's release committed a receipt"


def test_a_receipt_store_that_refuses_the_append_withholds_a_restricted_page(service, monkeypatch):
    """The disclosure receipt commits under the release pin (task 4.5): a refused append releases no rows."""
    from test_collection_field_admission import GUEST

    from evermatter.governance import egress

    root = service.root
    a_rule_that_withholds_one_row(root)
    append = receipts.append_event

    def refuse_disclosures(vault_root, **event):
        if event["event_type"] == "disclosure":
            raise receipts.ReceiptError("the receipt store refused the append")
        return append(vault_root, **event)

    def refused_read():
        with pytest.raises(egress.ReceiptUnavailableError) as refused:
            read_as(root, GUEST, QUERY)
        return refused.value

    start, _ = disclosure_outcomes(root, 0)
    with monkeypatch.context() as refusing:
        refusing.setattr(receipts, "append_event", refuse_disclosures)
        refusal, spans = with_spans(refused_read)
    _, disclosed = disclosure_outcomes(root, start)

    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert "retry the request" in str(refusal) and disclosed == []
    assert "store.call" not in names and "store.read_inside.restricted_release" in names, "the read ran on its snapshot"


def test_a_curation_preview_status_and_episode_coverage_answer_the_same_on_both_routes(env, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    root = legacy_vault(env)
    service = migrated(root, capsys)
    try:
        record_an_episode(root)
        run_id, *_ = prepare_and_route(root, leaf_into_work(container_of(root)))
        server = runtime._server(root)
        reads = {
            "preview": lambda: maintain(root, curation_action="preview", run_id=run_id),
            "status": lambda: maintain(root, curation_action="status", run_id=run_id),
            "episode coverage": lambda: episode(root, action="coverage"),
        }
        for name, read in reads.items():
            start, _ = disclosure_outcomes(root, 0)
            queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
            after_queue, queue_disclosures = disclosure_outcomes(root, start)
            hold = store_thread_held(server, under_boundary=True) if name == "preview" else nullcontext()
            with hold:
                beside, beside_route, exits, inside = read_on(server, monkeypatch, "snapshot", read)
            _, snapshot_disclosures = disclosure_outcomes(root, after_queue)
            assert queue_route == "queue", name
            assert beside_route == "snapshot" and exits == [] and inside == [], f"{name} left the snapshot route: {exits}"
            assert normalised(beside) == normalised(queued), name
            assert snapshot_disclosures == queue_disclosures, name
    finally:
        service.stop()


@pytest.mark.parametrize("caller", ["a guest under a release rule", "the owner under an Access exclusion",
                                    "a source-restricted owner", "a delegated session under a rule",
                                    "the owner beside a lifecycle marker"])
def test_a_restricted_curation_preview_status_and_episode_coverage_answer_the_same_on_both_routes(
        env, capsys, monkeypatch, caller):  # noqa: F811
    """Each restricted caller's curation preview, curation status and episode coverage read on its own snapshot and
    get the queue's reply or refusal (tasks 4.2 to 4.4). The guest and the delegated session read a run of their own
    episode. The guest's rule, the session's rule and the owner's exclusion name the item that the run's collection
    holds."""
    from types import SimpleNamespace

    from test_collection_store_file_writers import (
        EXTERNAL_CALLER,
        ORIGINAL_ITEM,
        commit_one_leaf_as_external,
        episode_as,
        maintain_as,
        withhold_from_external,
    )
    from test_collection_store_governance import session
    from test_collection_store_service import OWNER

    from evermatter import access
    from evermatter.governance import authorization_custody, raw_protection
    from evermatter.governance.principal import RequestPrincipal

    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    root = legacy_vault(env)
    service = migrated(root, capsys)
    try:
        if caller == "a guest under a release rule":
            who, run_id = EXTERNAL_CALLER, commit_one_leaf_as_external(root)
            withhold_from_external(root, ORIGINAL_ITEM)
        elif caller == "a delegated session under a rule":
            # A run of the session principal's own episode, as the guest's, recorded before its governance enrols.
            principal = RequestPrincipal("principal:person-1", surface="mcp")
            episode_as(principal, root, action="record", subject="Work log", summary="Logged one work item.",
                       worked_on=["Logged a work item"])
            prepared = episode_as(principal, root, action="prepare", candidate="work",
                                  proposal=leaf_into_work(container_of(root)))
            run_id = prepared["candidates"][0]["leaves"][0]["run_id"]
            who = session(SimpleNamespace(root=root), monkeypatch, paths=ORIGINAL_ITEM)
            monkeypatch.setenv(authorization_custody.CONTROL_FILE_ENV, str(root.parent / "control.json"))
        else:
            who = OWNER
            record_an_episode(root)
            run_id, *_ = prepare_and_route(root, leaf_into_work(container_of(root)))
            if caller == "the owner under an Access exclusion":
                access.access_config_path(root).write_text(f"excluded: ['{ORIGINAL_ITEM}']\n", encoding="utf-8")
            elif caller == "the owner beside a lifecycle marker":
                an_unrelated_page_deleted(root)
            else:
                monkeypatch.setattr(raw_protection, "has_unrestricted_access", lambda root, principal, **_: False)
        server = runtime._server(root)
        reads = {
            "preview": lambda: maintain_as(who, root, curation_action="preview", run_id=run_id),
            "status": lambda: maintain_as(who, root, curation_action="status", run_id=run_id),
            "episode coverage": lambda: episode_as(who, root, action="coverage"),
        }
        for name, read in reads.items():
            read = reply_or_refusal(read)
            start, _ = disclosure_outcomes(root, 0)
            queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
            after_queue, queue_disclosures = disclosure_outcomes(root, start)
            beside, spans = with_spans(read)
            _, snapshot_disclosures = disclosure_outcomes(root, after_queue)
            assert queue_route == "queue", name
            assert taken_route(spans) == ("snapshot", []), f"{name} left the snapshot route"
            assert normalised(beside) == normalised(queued), name
            assert snapshot_disclosures == queue_disclosures, name
    finally:
        service.stop()


@pytest.mark.parametrize("collection", [
    pytest.param(WORK, id="Markdown items"), pytest.param(X3_ID, id="a log")])
def test_a_query_of_a_collection_migrated_from_files_answers_the_same_on_both_routes(
        env, capsys, monkeypatch, collection):  # noqa: F811
    """Defect: a collection that the store holds whole, not as a summary, left the snapshot route
    for the store thread, so a held store thread refused the owner's query of it as
    `COLLECTION_STORE_BUSY`. Such a query reads by the ordinary release path on the read's own
    snapshot (design D5), and its whole read spends the Records row-visit allowance there (D11)."""
    from evermatter.cli_ops import OpError
    from evermatter.query_engine import runtime as query_runtime

    root = legacy_vault(env)
    service = migrated(root, capsys)
    try:
        server = runtime._server(root)

        def read():
            return call(root, "record_memory", action="query", collection=collection, limit=10)

        start, _ = disclosure_outcomes(root, 0)
        queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
        after_queue, queue_disclosures = disclosure_outcomes(root, start)
        with monkeypatch.context() as short:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
            with store_thread_held(server):
                beside, beside_route, exits, inside = read_on(server, monkeypatch, "snapshot", read)
                _, snapshot_disclosures = disclosure_outcomes(root, after_queue)
                # Fewer visits than the collection's rows: only the snapshot route can answer the
                # cost refusal while the store thread is held; the queue would answer busy.
                fewer = len(queued["rows"]) - 1
                short.setitem(query_runtime.PROFILES["records"], "max_row_visits", fewer)
                with pytest.raises(OpError) as stopped:
                    read()
        assert queue_route == "queue"
        assert (beside_route, exits, inside) == ("snapshot", [], ["whole_collection_read"])
        assert queued["rows"] and normalised(beside) == normalised(queued)
        assert snapshot_disclosures == queue_disclosures
        assert stopped.value.code == "QUERY_COST_LIMIT"
    finally:
        service.stop()


def fill_the_gate_but_one_slot(root, held):
    """Hold every slot of the store's reader gate except one, as other reads in flight do. Returns the gate."""
    from evermatter.collection_store import connection, reader_gate

    gate = reader_gate.gate_for(connection.store_path(root))
    # One client holds at most half of the slots, so each holder is a client of its own.
    keys = [("another client", number) for number in range(gate.slots - 1)]
    held.enter_context(store_read_slots_held(root, keys))
    for _ in range(gate.reserve):
        held.enter_context(gate.take_reserve())
    return gate


@pytest.mark.parametrize("arguments, setup", [
    pytest.param({"action": "find_title", "title": "Canonical"}, None, id="title lookup"),
    pytest.param({"action": "query", "collection": LINKED, "columns": ["related"]}, a_collection_with_a_link,
                 id="link projection"),
])
def test_a_read_that_opens_a_session_inside_answers_when_its_slot_is_the_last_one(service, arguments, setup):
    root = service.root
    if setup is not None:
        setup(root)
    with ExitStack() as held:
        gate = fill_the_gate_but_one_slot(root, held)
        open_before = gate.open_slots()
        # A refused nested reader raises, or marks a lookup unavailable with `QUERY_BUSY`; this collection is not set up
        # for the lookup, and that answer shows that its session opened.
        reply = call(root, "record_memory", **arguments)
        assert reply.get("diagnostics", {}).get("code") != "QUERY_BUSY"
        assert gate.open_slots() == open_before, "the read left its slot taken"


def test_the_same_title_lookup_is_refused_when_its_nested_reader_cannot_reuse_the_slot(service, monkeypatch):
    from evermatter.collection_store import reader_gate

    monkeypatch.setattr(reader_gate, "current", lambda: None)
    with ExitStack() as held:
        fill_the_gate_but_one_slot(service.root, held)
        reply = call(service.root, "record_memory", action="find_title", title="Canonical")
    # The lookup reports the refusal of its own reader as an unavailable check, never as a miss.
    assert reply["coverage"] == "unavailable" and reply["diagnostics"]["code"] == "QUERY_BUSY"


def test_a_planning_query_answers_under_the_row_visit_allowance_of_a_records_query(service, monkeypatch):
    """A Planning query reads its rows beside the store thread, so it spends the Records allowance as a Records query does."""
    from evermatter.cli_ops import OpError
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    a_plan_with_an_item(root)
    call(root, "plan_memory", action="add", collection=PLAN, why="plan it", item={
        "title": "Announce the release", "kind": "outcome", "status": "active", "commitment": "committed",
        "horizon": "week"})
    call(root, "record_memory", action="append", collection=CID, why="a second row", item={"title": "Second", "count": 2})
    records_query = dict(action="query", collection=CID, columns=["title"])
    plan_query = dict(action="query", collection=PLAN)
    assert len(call(root, "record_memory", **records_query)["rows"]) == 2
    assert len(call(root, "plan_memory", **plan_query)["rows"]) == 2

    with monkeypatch.context() as tight:
        tight.setitem(query_runtime.PROFILES["records"], "max_row_visits", 1)
        with pytest.raises(OpError) as records:
            call(root, "record_memory", **records_query)
        with pytest.raises(OpError) as plans:
            call(root, "plan_memory", **plan_query)
    assert records.value.code == plans.value.code == "QUERY_COST_LIMIT"
