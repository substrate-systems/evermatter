"""A title names a collection while its create or import has not finished, and hears what its manifest path hears."""

from __future__ import annotations

import hashlib
import re

import pytest
from test_collection_field_admission import GUEST
from test_collection_store_service import (
    A_PATH,
    B_PATH,
    DAILY_PATH,
    ON,
    OWNER,
    _retitle,
    _until,
    create_daily,
    cutovers_wait,
    late_clock,
    operational,
)
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_governance_egress import write_rule, write_scope

from evermatter import cli_ops, commands, memory_refs, read_engine_client, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    admission,
    authority,
    capability,
    ownership,
    replica,
    runtime,
    writer,
)
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance import artifact_census, egress
from evermatter.governance.principal import request_scope
from evermatter.structured_collections import CollectionError

PLANS_PATH = manifest_path("planning").replace("Work", "Release")
PLANS_TEXT = sqlite_text(manifest_text("planning").replace(CID, "77777777-7777-4777-8777-777777777777")
                         .replace("title: Work", "title: Release"))


def as_caller(root, tool, *, principal=OWNER, **arguments):
    command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
    with request_scope(principal):
        return writer_lease.invoke_command(command, root, **arguments)


def heard(root, tool, **arguments):
    """The refusal the caller reads, without what is its own call's: its ids, the copy kept of a refused save,
    and the seconds left until the service tries again."""
    with pytest.raises((OpError, CollectionError, CollectionStoreError)) as raised:
        as_caller(root, tool, **arguments)
    said = cli_ops.public_refusal(raised.value)
    return {key: re.sub(r"\d+ s$", "N s", value) if key == "message" else value for key, value in said.items()
            if key not in {"request_id", "receipt_id", "kept", "kept_diagnostics"}}


def create_plans(root):
    return as_caller(root, "plan_memory", action="create", manifest_path=PLANS_PATH, manifest_text=PLANS_TEXT,
                     why="summary", response_detail="full")


ROW = {"action": "append", "item": {"title": "x"}, "why": "row"}
#: Per profile: how to create it, its tool, title, path and governance folder, and one call per kind of route.
CASES = {
    "records": (create_daily, "record_memory", "Daily", DAILY_PATH, "Records/**", {
        "query": {"action": "query"},
        "inspect": {"action": "inspect"},
        "history": {"action": "history", "item_key": CID},
        "append": ROW,
        "append that may create": {**ROW, "new_collection": {"natural_key": ["title"]}},
    }),
    "planning": (create_plans, "plan_memory", "Release", PLANS_PATH, "Planning/**", {
        "query": {"action": "query"},
        "inspect": {"action": "inspect"},
        "add": {"action": "add", "why": "plan", "item": {
            "title": "x", "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter"}},
    }),
}


@pytest.fixture
def pending(service, monkeypatch):
    """The served vault, where each new create stays pending until the test ends."""
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)
    yield service.root
    late[0] = waiting[0] = False


@pytest.mark.parametrize("profile", CASES)
def test_a_title_hears_a_pending_create_as_its_manifest_path_does(pending, profile):
    """Defect: the title of a collection whose create had just committed answered "This collection title is
    unavailable in the connected catalogue", which reads as final, while its path answered to retry."""
    create, tool, title, path, _folder, calls = CASES[profile]
    assert operational(create(pending))["status"] == "committed"

    by_path = {name: heard(pending, tool, collection=path, **call) for name, call in calls.items()}
    # A title compares as the vault compares titles: trimmed and without case.
    by_title = {name: heard(pending, tool, collection=f" {title.upper()} ", **call) for name, call in calls.items()}

    assert {(reply["code"], reply["status"]) for reply in by_path.values()} == {("COLLECTION_STORE_BUSY", "retryable")}
    assert by_title == by_path
    if profile == "records":
        # A title can also name the target of a new collection's reference.
        referring = {**ROW, "item": {"title": "x", "parent": "x"},
                     "new_collection": {"natural_key": ["title"], "references": {"parent": title}}}
        refused = heard(pending, tool, collection="Parts", **referring)
        refused.pop("fate")  # it was a save, so what it sent is kept
        assert refused == by_path["query"]


@pytest.mark.parametrize("profile", CASES)
def test_a_caller_who_may_not_read_a_pending_collection_hears_an_absent_title(pending, profile):
    """A title must not disclose that a withheld collection is being created."""
    create, tool, title, _path, folder, calls = CASES[profile]
    # A create under a title asks for that title's path, which a hidden collection occupies whether pending or not.
    calls = {name: call for name, call in calls.items() if "new_collection" not in call}
    assert operational(create(pending))["status"] == "committed"
    write_scope(pending, paths=folder, default_deny=True)
    write_rule(pending, ceiling=0, audience=GUEST.audience_id)

    by_title = {name: heard(pending, tool, principal=GUEST, collection=title, **call) for name, call in calls.items()}
    absent = {name: heard(pending, tool, principal=GUEST, collection="Nothing", **call) for name, call in calls.items()}

    assert by_title == absent
    assert by_title["query"]["code"] == "INVALID_COLLECTION_PATH"


def test_a_title_that_a_pending_collection_shares_is_ambiguous(pending):
    """Defect: the pending collection was left out, so the title silently named the other one."""
    assert operational(create_daily(pending))["status"] == "committed"
    _retitle(pending, A_PATH, "Daily")

    replies = [heard(pending, "record_memory", collection="Daily", **call) for call in CASES["records"][5].values()]

    assert {reply["code"] for reply in replies} == {"AMBIGUOUS_COLLECTION"}
    assert all(reply["candidates"] == sorted([A_PATH, DAILY_PATH]) for reply in replies)
    # A caller who may not read the pending one has one collection of this title.
    write_scope(pending, paths="Records/Daily/**", default_deny=True)
    write_rule(pending, ceiling=0, audience=GUEST.audience_id)
    query = {"principal": GUEST, "action": "query", "columns": ["title"]}
    assert (as_caller(pending, "record_memory", collection="Daily", **query)["rows"]
            == as_caller(pending, "record_memory", collection=A_PATH, **query)["rows"])


@pytest.mark.parametrize("principal", [OWNER, GUEST], ids=["owner", "guest"])
@pytest.mark.parametrize("call", [{"action": "query", "columns": ["title"]}, ROW], ids=["query", "append"])
def test_a_refusal_that_names_a_pending_collection_records_its_release(pending, monkeypatch, principal, call):
    """Defect: the refusal named both manifests, and its disclosure receipt covered the admitted one only."""
    assert operational(create_daily(pending))["status"] == "committed"
    _retitle(pending, A_PATH, "Daily")
    write_scope(pending, paths="Records/**")
    write_rule(pending, ceiling=6, audience=GUEST.audience_id)
    emitted = []
    emit = egress.emit_boundary_receipt

    def emitting(collector, **kwargs):
        emitted.extend(outcome.value for outcome in collector.outcomes)
        return emit(collector, **kwargs)

    monkeypatch.setattr(egress, "emit_boundary_receipt", emitting)

    reply = heard(pending, "record_memory", principal=principal, collection="Daily", **call)

    assert reply["candidates"] == sorted([A_PATH, DAILY_PATH])
    assert [(row["command"], row["decision"], row["level"]) for row in emitted] == [("record_inspection", "released", 6)] * 2
    assert hashlib.sha256((pending / A_PATH).read_bytes()).hexdigest() in {row["content_hash"] for row in emitted}
    assert len({row["content_hash"] for row in emitted}) == 2


def test_a_title_lookup_reads_only_the_pending_collection_it_names(pending, monkeypatch):
    read = []
    released = writer.CollectionWriter.released_unfinished
    monkeypatch.setattr(writer.CollectionWriter, "released_unfinished",
                        lambda self, entry: read.append(entry["manifest_path"]) or released(self, entry))
    _retitle(pending, A_PATH, "Ledger")
    assert operational(create_daily(pending))["status"] == "committed"

    as_caller(pending, "record_memory", action="query", collection="Ledger")
    heard(pending, "record_memory", action="query", collection="Nothing")
    assert read == []
    heard(pending, "record_memory", action="query", collection="Daily")
    assert set(read) == {DAILY_PATH}


def test_a_list_during_a_pending_create_still_goes_to_the_engine_as_a_list(pending):
    """Catches a store whose engine says that the vault keeps collections in files, when one is only being created."""
    for path in (A_PATH, B_PATH):
        (pending / path).unlink()
    assert operational(create_daily(pending))["status"] == "committed"
    with request_scope(OWNER):
        state = read_engine_client.records_frame_state(pending, {"action": "inspect"}, flat=True, pending_saves=0)
    unfinished = {entry["collection_id"] for entry in ownership.current(pending).entries} - set(state["admitted"])
    assert len(unfinished) == 1 and state["list"] is not None


def test_only_a_title_or_a_list_has_the_vault_searched_for_collections_in_files(pending, monkeypatch):
    """Catches a walk through every folder of the vault for a query that names its collection, which costs time and
    changes no reply."""
    walks, walk = [], artifact_census.vault_listing
    monkeypatch.setattr(artifact_census, "vault_listing", lambda *args: walks.append(args) or walk(*args))
    _retitle(pending, A_PATH, "Ledger")

    def frame(**arguments):
        walks.clear()
        with request_scope(OWNER):
            state = read_engine_client.records_frame_state(pending, arguments, flat=True, pending_saves=0)
        return len(walks), state["file_titles"]

    for named in (A_PATH, CID, f"{memory_refs.REF_PREFIX}{CID}", f" {A_PATH} "):
        assert frame(action="query", collection=named) == (0, []), named
        assert frame(action="find_title", title="x", collection=named) == (0, []), named
    for arguments in ({"action": "query", "collection": "Ledger"}, {"action": "find_title", "title": "x"},
                      {"action": "inspect"}, {"action": "query"}):
        walked, titles = frame(**arguments)
        assert walked == 1 and "ledger" in titles, arguments


@pytest.mark.parametrize("state", ["held", "not-routine"])
def test_a_title_hears_what_the_path_hears_in_the_other_pending_states(service, monkeypatch, state):
    """A held publication ends only once the owner acts, and a create that is not routine holds the whole store."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.5)
    with monkeypatch.context() as fault:
        if state == "held":
            kept = [replica.replica_path(root).parent / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
            for workspace in kept:
                workspace.mkdir()
                (workspace / "stage.sqlite").write_bytes(b"an unproved copy")
        else:
            monkeypatch.setattr(capability, "RELEASED", ON)
            fault.setattr(authority, "routine_create", lambda intent: False)
            fault.setattr(admission, "_publish_current_epoch", lambda *args, **kwargs: replica.PublicationResult(
                "retry_pending", reason="publication interrupted", stopped=True))
        assert operational(create_daily(root))["status"] == "committed"
        calls = [{"action": "query"}, ROW]

        by_path = [heard(root, "record_memory", collection=DAILY_PATH, **call) for call in calls]
        by_title = [heard(root, "record_memory", collection="Daily", **call) for call in calls]

        assert by_title == by_path
        assert by_path[1]["code"] == (replica.HELD_CODE if state == "held" else "COLLECTION_STORE_BUSY")
        write_scope(root, paths="Records/Daily/**", default_deny=True)
        write_rule(root, ceiling=0, audience=GUEST.audience_id)
        for call in calls:
            assert heard(root, "record_memory", principal=GUEST, collection="Daily", **call) == heard(
                root, "record_memory", principal=GUEST, collection="Nothing", **call)
    if state == "held":
        for workspace in kept:
            for path in workspace.iterdir():
                path.unlink()
            workspace.rmdir()

    def finished():
        try:
            return as_caller(root, "record_memory", collection="Daily", action="query") is not None
        except (OpError, CollectionStoreError):
            return False

    _until(finished, seconds=60)
