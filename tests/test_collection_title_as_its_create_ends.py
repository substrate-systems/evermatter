"""A call that meets the end of a collection's create finds the collection, by its title as by its manifest path."""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import FIXTURE_VAULT
from test_collection_field_admission import GUEST
from test_collection_store_service import (
    _until,
    create_daily,
    cutovers_wait,
    late_clock,
    operational,
)
from test_collection_store_service import service as service  # noqa: F401
from test_collection_title_while_creating import CASES, as_caller, heard
from test_governance_egress import write_rule, write_scope
from test_write_no_loss import _mcp, _mcp_call

from evermatter import prominence, write_intake
from evermatter.collection_store import admission, authority, connection, ownership, runtime


@pytest.fixture
def finishing(service, monkeypatch):
    """The served vault, where each create stays pending until `finish()`, or until `meet()` lets the next call meet
    its end: the create then finishes between that call's routing proof and its read."""
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))
    waiting = cutovers_wait(monkeypatch)
    beside = runtime.StoreServer.read_beside
    crossed = []

    def pending_create():
        with connection.store_reader(connection.store_path(service.root)) as reader:
            return authority.pending_create(reader)

    def finish():
        assert pending_create() is not None
        late[0] = waiting[0] = False
        _until(lambda: pending_create() is None, seconds=30)

    def crossing(self, work, **options):
        if not crossed and (options.get("title_preflight") or options.get("records_query")):
            finish()
            crossed.append(True)
        return beside(self, work, **options)

    def meet():
        monkeypatch.setattr(runtime.StoreServer, "read_beside", crossing)
        return crossed

    yield SimpleNamespace(root=service.root, finish=finish, meet=meet)
    late[0] = waiting[0] = False


@pytest.mark.parametrize("profile,name,named", [
    ("records", "query", "title"), ("records", "query", "path"), ("records", "append", "title"),
    ("planning", "query", "title"), ("planning", "add", "title"),
])
def test_a_call_that_meets_the_end_of_a_create_finds_the_collection(finishing, profile, name, named):
    """Defect: a call that was routed while the create was pending, and read the store once it had finished, was told
    that the collection does not exist. A save got that refusal too, and no retry was named."""
    root = finishing.root
    create, tool, title, path, _folder, calls = CASES[profile]
    assert operational(create(root))["status"] == "committed"
    crossed = finishing.meet()

    reply = as_caller(root, tool, collection={"title": title, "path": path}[named], **calls[name])

    assert crossed
    if name == "query":
        assert reply["rows"] == []
    else:
        assert reply["outcome"] == "committed"
        assert len(as_caller(root, tool, collection=path, action="query")["rows"]) == 1


#: The front door's save of one row, per profile.
SAVES = {
    "records": ("add_record", {"title": "Field walk"}),
    "planning": ("add_plan_item", {"title": "Field walk", "kind": "outcome", "status": "planned",
                                   "commitment": "committed", "horizon": "quarter"}),
}


def _front_door(root, monkeypatch):
    schema = "Knowledge Base/_Schema"
    shutil.copytree(FIXTURE_VAULT / schema, root / schema, dirs_exist_ok=True)
    return _mcp(monkeypatch)


@pytest.mark.parametrize("named", ["title", "path"])
@pytest.mark.parametrize("profile", SAVES)
def test_a_front_door_save_during_a_create_is_kept_and_lands_once(finishing, monkeypatch, profile, named):
    """A save that meets the pending create is told to retry and that its input is kept; the retry lands it once."""
    root = finishing.root
    create, tool, title, path, _folder, _calls = CASES[profile]
    mcp = _front_door(root, monkeypatch)
    assert operational(create(root))["status"] == "committed"
    save, item = SAVES[profile]
    call = {"collection": {"title": title, "path": path}[named], "item": item, "why": "agreed on the walk"}

    refused = _mcp_call(mcp, save, call)["error"]
    finishing.finish()
    saved = _mcp_call(mcp, save, call)

    assert (refused["code"], refused["retry"]["tool"]) == ("COLLECTION_STORE_BUSY", save)
    assert "Your input is kept" in refused["message"] and refused["kept"]["ref"]
    assert "error" not in saved
    assert len(as_caller(root, tool, collection=path, action="query")["rows"]) == 1
    with sqlite3.connect(write_intake.store_path(root)) as intake:
        assert intake.execute("SELECT state FROM intake").fetchall() == [(write_intake.APPLIED,)]


@pytest.mark.parametrize("starting", [{}, {"new_collection": {"natural_key": ["title"]}}], ids=["row", "first row"])
def test_a_labelled_row_sent_during_a_create_lands_with_its_label(finishing, monkeypatch, tmp_path, starting):
    """The collection that is being made has no field for the label, so the row that follows must add it."""
    root = finishing.root
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    prominence.write_prominence("balanced")
    create, tool, title, path, _folder, _calls = CASES["records"]
    mcp = _front_door(root, monkeypatch)
    assert operational(create(root))["status"] == "committed"
    row = {"collection": title, "item": SAVES["records"][1], "sensitivity": ["health"], "why": "agreed", **starting}

    refused = _mcp_call(mcp, "add_record", row)["error"]
    finishing.finish()
    saved = _mcp_call(mcp, "add_record", row)

    assert refused["code"] == "COLLECTION_STORE_BUSY" and refused["kept"]["ref"]
    assert "error" not in saved
    (stored,) = as_caller(root, tool, collection=path, action="query")["rows"]
    assert stored["sensitivity"] == ["health"]


@pytest.mark.parametrize("profile", SAVES)
def test_a_front_door_save_by_title_lands_once_as_the_create_ends(finishing, monkeypatch, profile):
    """Defect: the save that followed the create was refused as one into an unknown collection."""
    root = finishing.root
    create, tool, title, path, _folder, _calls = CASES[profile]
    mcp = _front_door(root, monkeypatch)
    assert operational(create(root))["status"] == "committed"
    crossed = finishing.meet()
    save, item = SAVES[profile]

    reply = _mcp_call(mcp, save, {"collection": title, "item": item, "why": "agreed on the walk"})

    assert crossed and "error" not in reply
    assert len(as_caller(root, tool, collection=path, action="query")["rows"]) == 1


def test_a_title_withheld_from_the_caller_hears_an_absent_one_as_its_create_ends(finishing):
    root = finishing.root
    assert operational(create_daily(root))["status"] == "committed"
    write_scope(root, paths="Records/Daily/**", default_deny=True)
    write_rule(root, ceiling=0, audience=GUEST.audience_id)
    crossed = finishing.meet()

    withheld = heard(root, "record_memory", principal=GUEST, collection="Daily", action="query")

    assert crossed
    assert withheld == heard(root, "record_memory", principal=GUEST, collection="Nothing", action="query")
    assert withheld["code"] == "INVALID_COLLECTION_PATH"


@pytest.mark.parametrize("name", ["query", "append"])
def test_a_title_no_proof_can_settle_is_refused_to_be_sent_again(service, monkeypatch, name):
    """Collections that keep changing leave a title unknown, which is no proof that nothing carries it."""
    fresh = ownership.fresh_proof
    moves = iter(range(99))
    monkeypatch.setattr(ownership, "fresh_proof",
                        lambda root: replace(fresh(root), binding=("moved", next(moves))))

    refused = heard(service.root, "record_memory", collection="Nothing", **CASES["records"][5][name])

    assert (refused["code"], refused["status"]) == ("QUERY_RELEASE_CHANGED", "retryable")
    if name == "append":
        assert "nothing was changed" in refused["message"]
        assert "kept" in refused["fate"]
