"""What a signed client is told, and what the vault then holds, for calls that meet a busy or unusual state.

Every call goes through a connected client and the typed tool, in a vault whose pages are in the store and in a
vault whose pages are files.
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
import test_vault_store_read_write as read_write
from conftest import FIXTURE_VAULT
from fastmcp import Client
from test_collection_store_service import _store_thread_held_with_intake_on
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import store_thread
from test_write_intake import _Hold, _remote_owner
from test_write_no_loss import _mcp

from evermatter import (
    held_uploads,
    source_corrections,
    write_intake,
    write_intake_pins,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.collection_store import capability
from evermatter.governance.principal import request_scope, resolve_mcp_principal
from evermatter.init import init_vault
from evermatter.vault_store import write

stored = read_write.stored
pytestmark = pytest.mark.timeout(300)

# The migration suite's vault narrows what this release serves from the store; a client meets the shipped set.
_SHIPPED = capability.RELEASED
_INSIGHTS = "Knowledge Base/Notes/Insights"
_ROW_FIELDS = """item_schema:
  natural_key: [title]
  fields:
    title: {type: string, required: true}
    status: {type: enum, enum: [open, closed]}
"""
_PLAN_FIELDS = "item_schema:\n  natural_key: [title]\n  fields:\n    title: {type: string, required: true}\n" + "".join(
    f"    {name}: {{type: string}}\n"
    for name in ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent"))


class _Served:
    """One connected client session on a served vault."""

    def __init__(self, mode, root, mcp, busy):
        self.mode, self.root, self.busy = mode, root, busy
        self._loop = asyncio.new_event_loop()
        self._client = Client(mcp)
        self._loop.run_until_complete(self._client.__aenter__())

    def close(self):
        self._loop.run_until_complete(self._client.__aexit__(None, None, None))
        self._loop.close()

    async def _send(self, tool, arguments):
        result = await self._client.call_tool(tool, arguments, raise_on_error=False)
        reply = result.structured_content or json.loads(result.content[0].text)
        return reply["result"] if set(reply) == {"result"} else reply

    def call(self, tool, **arguments):
        return self._loop.run_until_complete(self._send(tool, arguments))

    def during(self, started, answered, first, second):
        """The replies of two calls: the client sends the second once the first set `started`, and its reply sets
        `answered`."""

        async def later():
            assert await asyncio.to_thread(started.wait, 30), "the first call did not get that far"
            reply = await self._send(*second)
            answered.set()
            return reply

        async def both():
            return await asyncio.gather(self._send(*first), later())

        return self._loop.run_until_complete(both())

    def rows(self, collection, tool="query_records"):
        reply = self.call(tool, collection=collection)
        assert "error" not in reply, reply
        return reply["rows"]

    def saves(self):
        """The state of each save that the intake holds, and whether a later save replaced it."""
        path = write_intake.store_path(self.root)
        if not path.exists():
            return []
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT state, superseded_at IS NOT NULL FROM intake ORDER BY seq").fetchall()

    def settle(self):
        deadline = time.monotonic() + 60
        while any(state in (write_intake.QUEUED, write_intake.APPLYING) for state, _replaced in self.saves()):
            assert time.monotonic() < deadline, self.saves()
            time.sleep(0.05)
        return [state for state, _replaced in self.saves()]

    def pages(self, name):
        """The paths of the pages whose file name starts with `name`."""
        if self.mode == "store":
            found = [path for (path,) in read_write.rows(self.root, "SELECT path FROM store_pages WHERE body IS NOT NULL")]
        else:
            found = [path.relative_to(self.root).as_posix() for path in self.root.rglob("*.md")]
        return [path for path in found if path.rsplit("/", 1)[-1].startswith(name)]

    def text(self, path):
        if self.mode == "store":
            return read_write.stored_body(self.root, path).decode()
        return (self.root / path).read_text(encoding="utf-8")

    def manifest(self, title, *, profile="records", fields=_ROW_FIELDS, collection_id="3f0c8a52-6d1e-4b7a-9c35-1e2d4f6a8b90"):
        strategy, source = ("sqlite", "Summary") if self.mode == "store" else ("markdown-items", "Items")
        return (
            f"---\ntype: collection\nexomem_id: {collection_id}\n"
            f"title: {json.dumps(title)}\nsemantic_profile: {profile}\ncollection_version: 1\nschema_version: 1\n"
            f"lifecycle: active\nstorage:\n  strategy: {strategy}\n  source: {source}\n  format_version: 1\n"
            f"{fields}---\n\nRows.\n")

    def create_collection(self, title, folder, **declared):
        profile = declared.get("profile", "records")
        parent, operation = ("Records", "records.create") if profile == "records" else ("Planning", "plans.create")
        return self.call("manage_memory", operation=operation, arguments={
            "manifest_path": f"Knowledge Base/{parent}/{folder}/_collection.md", "why": "keep a list",
            "manifest_text": self.manifest(title, **declared),
        })


@pytest.fixture(params=["store", "files"])
def served(request, tmp_path, monkeypatch):
    """A signed owner's client on a vault in the store, and on a vault of files."""
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    _remote_owner(tmp_path, monkeypatch)
    if request.param == "store":
        root = request.getfixturevalue("stored")
        shutil.copytree(FIXTURE_VAULT / "Knowledge Base/_Schema", root / "Knowledge Base/_Schema", dirs_exist_ok=True)
        monkeypatch.setattr(capability, "RELEASED", _SHIPPED)
        with store_thread(root):
            service = SimpleNamespace(root=root.resolve(), manager=writer_lease.get_manager())
            write_intake.start(service.root)
            client = _Served("store", root, _mcp(monkeypatch),
                             lambda: _store_thread_held_with_intake_on(service, monkeypatch))
            try:
                yield client
            finally:
                client.close()
                write_intake.stop(service.root)
        return
    root = tmp_path / "files"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "files-state"))
    init_vault(root)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    config = writer_lease.LeaseConfig(state_dir=tmp_path / "files-lease")
    writer = writer_lease.LeaseManager(config, mutation_timeout_seconds=0.05)
    holder = writer_lease.LeaseManager(config)
    monkeypatch.setattr(writer_lease, "get_manager", lambda: writer)
    write_intake.start(root)
    client = _Served("files", root, _mcp(monkeypatch), lambda: _Hold(holder, root))
    try:
        yield client
    finally:
        client.close()
        write_intake.stop(root)
        writer_lease.reset_managers_for_tests()


def _note(title, relation=""):
    return {"title": title, "type": "insight", "unlinked_reason": "It stands alone.",
            "content": f"# {title}\n\n## Observations\n\n- [finding] {title} drains well after rain #garden\n{relation}"}


def _refused_for_its_value(reply):
    assert reply.get("error", {}).get("code") == "SCHEMA_ENUM", reply
    assert '"open", "closed"' in reply["error"]["message"], reply


def _ruling(reply):
    """What a refusal says is wrong, without its lead and without what became of the input."""
    return reply["error"]["code"], reply["error"]["message"].removeprefix("Not saved: ").split(". ")[0]


def test_a_new_row_with_a_value_outside_the_list_is_refused_while_saves_wait(served):
    served.create_collection("Repairs", "Repairs")
    with served.busy():
        reply = served.call("add_record", collection="Repairs", item={"title": "Gate", "status": "broken"}, why="log")
    _refused_for_its_value(reply)
    assert served.settle() == ["kept"]
    assert served.rows("Repairs") == []


def test_an_edit_to_a_value_outside_the_list_is_refused_while_saves_wait(served):
    served.create_collection("Repairs", "Repairs")
    served.call("add_record", collection="Repairs", item={"title": "Gate", "status": "open"}, why="log")
    row = served.rows("Repairs")[0]["id"]
    edit = {"collection": "Repairs", "record": row, "why": "log"}
    direct = served.call("edit_record", changes={"status": "broken"}, **edit)
    _refused_for_its_value(direct)
    with served.busy():
        waiting = served.call("create_note", **_note("Clay soil"))
        reply = served.call("edit_record", changes={"status": "broken"}, **edit)
    assert waiting["state"] == "queued", waiting
    _refused_for_its_value(reply)
    assert _ruling(reply) == _ruling(direct)
    assert sorted(served.settle()) == ["applied", "kept"]
    assert served.rows("Repairs")[0]["status"] == "open"


@pytest.mark.parametrize("tool", ["save_evidence", "save_source"])
def test_an_upload_survives_two_busy_answers_and_its_third_save_lands_once(served, tool):
    data = b"\x89PNG\r\n\x1a\n" + b"garden plan" * 50
    with request_scope(resolve_mcp_principal()):
        upload = held_uploads.hold(
            served.root, io.BytesIO(data), lane=tool.removeprefix("save_"), filename="plan.png",
            content_type="image/png", max_bytes=1 << 20)["file"]
    save = {"files": [upload], **({"scope": "Garden", "category": "Plans"} if tool == "save_evidence"
                                  else {"title": "Garden plan", "source_kind": "app-note", "why": "keep it"})}

    for _attempt in range(2):
        with served.busy():
            refused = served.call(tool, **save)
        assert refused["error"]["code"] in ("COLLECTION_STORE_BUSY", "MUTATION_BUSY"), refused
        assert refused["error"]["message"].startswith("Not saved:"), refused
    landed = served.call(tool, **save)

    assert landed["user_summary"].startswith("Saved"), landed
    copies = [path.relative_to(served.root).as_posix() for path in (served.root / "Knowledge Base").rglob("*")
              if path.is_file() and path.read_bytes() == data]
    assert copies == [landed["path"]]
    assert served.pages(landed["path"].rsplit("/", 1)[-1]) == [f"{landed['path']}.md"]
    # A refused save is open while it is kept and no later save has replaced it.
    assert ("kept", 0) not in served.saves(), served.saves()
    assert list(write_intake_pins._store(served.root).glob("*.bin")) == []  # noqa: SLF001


def test_a_relation_to_a_page_that_is_still_queued_reaches_that_page(served):
    served.call("create_note", **_note("Lower path"))
    with served.busy():
        waiting = [
            served.call("create_note", **_note("Clay soil")),
            served.call("create_note", **_note("Drain plan", "\n## Relations\n\n- depends_on [[Clay soil]]\n")),
            served.call("add_observation", note="Lower path", category="finding", kind="hypothesis",
                        text="It floods too.", links=[{"relation": "depends_on", "page": "Clay soil"}]),
        ]
    assert [reply.get("state") for reply in waiting] == ["queued"] * 3, waiting
    assert served.settle() == ["applied"] * 3

    target = f"{_INSIGHTS}/Clay soil.md"
    assert served.pages("Clay soil") == [target]
    linked = served.call("inspect_memory", operation="connections.inbound_links", arguments={"path": target})
    assert [link["path"] for link in linked["inbound"]] == [f"{_INSIGHTS}/Drain plan.md"], linked
    if served.mode == "store":
        # The store keeps an observation's relation beside the page, not in its text.
        ref = served.call("read_page", page=target)["ref"].rsplit("/", 1)[-1]
        found = read_write.rows(served.root, "SELECT relation_type, target_page_path, target_page_ref "
                                             "FROM store_relationships WHERE retired_revision IS NULL")
        assert [(kind, path, page_ref.rsplit("/", 1)[-1]) for kind, path, page_ref in found] == [
            ("depends_on", target, ref)]
    else:
        assert "- relations: depends_on: Clay soil\n" in served.text(f"{_INSIGHTS}/Lower path.md")


def test_a_row_saved_by_title_right_after_its_collection_lands_and_is_read_by_title(served):
    first = {"collection": "Visits", "why": "keep visits", "new_collection": {"natural_key": ["place"]}}
    assert "error" not in served.call("add_record", item={"place": "North bed"}, **first)
    assert "error" not in served.call("add_record", collection="Visits", item={"place": "South bed"}, why="keep visits")
    assert {row["place"] for row in served.rows("Visits")} == {"North bed", "South bed"}


def test_a_row_saved_by_title_while_its_collection_is_queued_lands_without_another_call(served):
    with served.busy():
        waiting = [
            served.call("add_record", collection="Visits", item={"place": "North bed"}, why="keep visits",
                        new_collection={"natural_key": ["place"]}),
            served.call("add_record", collection="Visits", item={"place": "South bed"}, why="keep visits"),
        ]
    assert [reply.get("state") for reply in waiting] == ["queued", "queued"], waiting
    assert served.settle() == ["applied", "applied"]
    assert {row["place"] for row in served.rows("Visits")} == {"North bed", "South bed"}


def _reads_by_title(served, title="Repairs"):
    """What each read that names a collection by its title answers."""
    return [served.call("query_records", collection=title),
            served.call("inspect_memory", operation="records.inspect", arguments={"collection": title})]


@pytest.mark.parametrize("way", ["manifest", "first_row"])
def test_a_read_by_title_says_that_its_collection_is_still_being_created(served, way):
    with served.busy():
        waiting = (served.create_collection("Repairs", "Repairs") if way == "manifest" else served.call(
            "add_record", collection="Repairs", item={"title": "Gate"}, why="log",
            new_collection={"natural_key": ["title"]}))
        replies = _reads_by_title(served, " repairs ")
        plans = served.call("query_plan_items", collection="Repairs")
        unknown = served.call("query_records", collection="Visits")
    assert waiting["state"] == "queued", waiting
    for reply in replies:
        assert "still being created" in reply["error"]["message"], reply
        assert reply["error"]["code"] == "COLLECTION_STORE_BUSY", reply
    # The title names no plan, and no save gives the other title.
    assert [reply["error"]["code"] for reply in (plans, unknown)] == ["INVALID_COLLECTION_PATH"] * 2, (plans, unknown)
    assert served.settle() == ["applied"]
    assert [row["title"] for row in served.rows("Repairs")] == (["Gate"] if way == "first_row" else [])


def test_a_title_that_a_queued_revision_gives_is_not_being_created(served):
    served.create_collection("Repairs", "Repairs")
    with served.busy():
        waiting = served.call("manage_memory", operation="records.revise", arguments={
            "collection": "Repairs", "manifest_text": served.manifest("Garden repairs"), "why": "a clearer name",
            "expected_manifest_hash": "0" * 64, "expected_container_hash": "0" * 64})
        reply = served.call("query_records", collection="Garden repairs")
    assert waiting.get("state") == "queued", waiting
    assert reply["error"]["code"] == "INVALID_COLLECTION_PATH", reply


def test_another_login_hears_nothing_of_a_collection_that_is_being_created(served, monkeypatch):
    from fastmcp.server import dependencies
    from test_session_oauth import _proxy

    from evermatter import auth_sessions, server_auth

    mine, authority = dependencies.get_access_token(), server_auth.build_session_authority()

    async def another():
        access, _, _ = await authority.issue_offline(
            client_id="another-reader", scopes=("offline_access", "exomem:read", "exomem:write"),
            identity=auth_sessions.SessionIdentity(42, "fixture-owner"))
        return await _proxy(authority=authority).load_access_token(access)

    other = asyncio.run(another())
    with served.busy():
        assert served.create_collection("Repairs", "Repairs")["state"] == "queued"
        monkeypatch.setattr(dependencies, "get_access_token", lambda: other)
        replies = _reads_by_title(served)
        unknown = _reads_by_title(served, "Visits")
        monkeypatch.setattr(dependencies, "get_access_token", lambda: mine)
    assert "still being created" not in json.dumps(replies), replies
    assert [reply["error"]["message"] for reply in replies] == [reply["error"]["message"] for reply in unknown]
    assert served.settle() == ["applied"]


@pytest.mark.parametrize("what", ["page", "row"])
def test_a_save_whose_reply_was_lost_is_answered_as_saved_when_it_is_sent_again(served, what):
    served.create_collection("Repairs", "Repairs")
    tool, save = (("create_note", _note("Clay soil")) if what == "page" else
                  ("add_record", {"collection": "Repairs", "item": {"title": "Gate"}, "why": "log"}))
    served.call(tool, **save)  # The client never sees this reply.

    again = served.call(tool, **save)

    assert "error" not in again and "saved" in again["user_summary"].lower(), again
    if what == "page":
        assert served.pages("Clay soil") == [f"{_INSIGHTS}/Clay soil.md"]
    else:
        assert [row["title"] for row in served.rows("Repairs")] == ["Gate"]


@pytest.mark.parametrize("served", ["store"], indirect=True)
@pytest.mark.parametrize("what", ["page", "row"])
def test_a_store_save_that_was_not_confirmed_is_answered_as_saved_when_it_is_sent_again(served, monkeypatch, what):
    from evermatter.collection_store.writer import CollectionWriter

    served.create_collection("Repairs", "Repairs")
    tool, save = (("create_note", _note("Clay soil")) if what == "page" else
                  ("add_record", {"collection": "Repairs", "item": {"title": "Gate"}, "why": "log"}))
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "1000")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "2000")
    owner, name = (write, "commit") if what == "page" else (CollectionWriter, "append_record")
    commit, release, committed = getattr(owner, name), threading.Event(), []

    def answers_late(*args, **kwargs):
        result = commit(*args, **kwargs)
        committed.append(True)
        if len(committed) == 1:
            assert release.wait(60)
        return result

    monkeypatch.setattr(owner, name, answers_late)
    try:
        first = served.call(tool, **save)
    finally:
        release.set()
    assert committed and first["user_summary"].startswith("Not confirmed yet:"), first
    assert served.settle() == ["applied"]

    again = served.call(tool, **save)

    assert again["user_summary"].startswith("Saved"), again
    if what == "page":
        assert served.pages("Clay soil") == [f"{_INSIGHTS}/Clay soil.md"]
    else:
        assert [row["title"] for row in served.rows("Repairs")] == ["Gate"]


def test_a_to_do_is_done_from_the_inbox_by_the_id_of_its_add_and_by_the_id_of_the_list(served):
    served.create_collection("Errands", "Errands", profile="planning", fields=_PLAN_FIELDS)
    added = {title: served.call("add_plan_item", collection="Errands", item={"title": title}, why="needed")["id"]
             for title in ("Buy seed trays", "Order compost", "Oil hinges")}
    listed = {row["title"]: row for row in served.rows("Errands", "query_plan_items")}
    assert {row["horizon"] for row in listed.values()} == {"inbox"}

    # The one call that the planning reference of the shipped skill gives for a finished inbox item.
    done = {"collection": "Errands", "status": "completed", "why": "done",
            "changes": {"commitment": "committed", "horizon": "week", "lifecycle": "archived"}}
    for item in (added["Buy seed trays"], listed["Order compost"]["id"]):
        reply = served.call("edit_plan_item", plan_item=item, **done)
        assert "error" not in reply and reply["outcome"] == "committed", reply

    assert [row["title"] for row in served.rows("Errands", "query_plan_items")] == ["Oil hinges"]
    every = served.call("query_plan_items", collection="Errands", options={"lifecycle": "all"})["rows"]
    assert {row["title"]: row["status"] for row in every} == {
        "Buy seed trays": "completed", "Order compost": "completed", "Oil hinges": "candidate"}


def test_a_move_to_a_name_with_an_apostrophe_keeps_the_header_list_readable_and_every_link(served):
    old, new = "Knowledge Base/Notes/Butter.md", "Knowledge Base/Notes/Anna's butter.md"
    citing = "Knowledge Base/Notes/Shopping.md"
    for path, text in (
        (old, "---\ntitle: Butter\ntype: note\n---\n# Butter\n\nKeep it cool.\n"),
        (citing, "---\ntitle: Shopping\ntype: note\nrelated:\n- '[[Butter]]'\n- 'other'\n---\n# Shopping\n\n"
                 "See [[Butter]] first.\n"),
    ):
        created = served.call("manage_memory", operation="files.create", arguments={"path": path, "content": text})
        assert "error" not in created, created

    moved = served.call("manage_memory", operation="files.move", arguments={"old_path": old, "new_path": new})

    assert moved["user_summary"].startswith("Moved"), moved
    header, body, _ = vault_module.parse_frontmatter(served.text(citing))
    assert header["related"] == ["[[Knowledge Base/Notes/Anna's butter]]", "other"]
    assert "See [[Knowledge Base/Notes/Anna's butter]] first." in body
    linked = served.call("inspect_memory", operation="connections.inbound_links", arguments={"path": new})
    assert [link["path"] for link in linked["inbound"]] == [citing, citing], linked
    assert served.call("read_page", page=new)["title"] == "Butter"


@pytest.mark.parametrize("way", ["manifest", "first_row"])
def test_a_collection_whose_title_holds_a_colon_is_created_filled_and_read(served, way):
    title = "Repairs: garden"
    declared = {}
    if way == "manifest":
        assert "error" not in served.create_collection(title, "Repairs")
    else:
        declared = {"new_collection": {"natural_key": ["title"]}}
    for item in ("Gate", "Fence"):
        saved = served.call("add_record", collection=title, item={"title": item}, why="log", **declared)
        assert "error" not in saved and "queued_write" not in saved, saved
        declared = {}
    assert {row["title"] for row in served.rows(title)} == {"Gate", "Fence"}


def test_a_collection_folder_that_holds_a_colon_is_refused_at_once_with_the_character(served):
    refused = served.create_collection("Repairs", "Repairs: garden")
    assert refused["error"]["code"] == "INVALID_COLLECTION_PATH", refused
    assert "'Repairs: garden' (character ':')" in refused["error"]["message"], refused
    assert served.settle() == ["kept"]
    assert "error" in served.call("query_records", collection="Repairs")


def test_a_collection_folder_that_holds_a_colon_is_refused_at_once_while_saves_wait(served):
    kinds = {"records": _ROW_FIELDS, "planning": _PLAN_FIELDS}

    def refusals():
        return [served.create_collection("Repairs", "Repairs: garden", profile=profile, fields=fields)
                for profile, fields in kinds.items()]

    with served.busy():
        waiting = served.create_collection("Visits", "Visits")
        refused = refusals()
    # The store may still be applying the first create.
    direct = refusals()
    assert waiting["state"] == "queued", waiting
    for early, late in zip(refused, direct, strict=True):
        assert early["error"]["code"] == "INVALID_COLLECTION_PATH", early
        assert "'Repairs: garden' (character ':')" in early["error"]["message"], early
        assert _ruling(early) == _ruling(late), (early, late)
    assert sorted(set(served.settle())) == ["applied", "kept"]


def test_a_note_of_an_entity_type_names_the_call_that_creates_the_entity(served):
    for named, entity_type in (("person", "person"), ("People", "person"), ("company", "organization")):
        note = {**_note("Ada Lovelace"), "type": named}
        for reply in (served.call("create_note", preview=True, **note), served.call("create_note", **note)):
            said = json.dumps(reply, ensure_ascii=False).replace('\\"', '"')
            assert 'operation="connections.create_entity"' in said, reply
            assert f'arguments={{"entity_type": "{entity_type}", "name": ..., "summary": ...}}' in said, reply
    assert served.pages("Ada") == []
    created = served.call("manage_memory", operation="connections.create_entity", arguments={
        "entity_type": "person", "name": "Ada Lovelace", "summary": "She wrote about engines."})
    assert "error" not in created, created
    assert len(served.pages("Ada")) == 1


def _correction(served, named_by):
    """A stored Source as it reads, and the call that corrects it."""
    first = served.call("save_source", title="Gauge log", source_kind="session", content="The gauge read 4.")
    old = served.call("read_page", page=first["cite_as"][0])
    return old, ("save_source", {
        "title": "Gauge log corrected", "source_kind": "session", "content": "The gauge read 5.",
        "options": {"correction": {"supersedes": old[named_by], "expected_hash": old["content_hash"],
                                   "reason": "It was misread."}}})


@pytest.mark.parametrize("named_by", ["ref", "path"])
def test_a_source_correction_lands_and_the_old_page_leads_to_it(served, named_by):
    old, (tool, correction) = _correction(served, named_by)

    corrected = served.call(tool, **correction)

    assert corrected["user_summary"].startswith("Saved"), corrected
    current = served.call("read_page", page=old["path"])
    assert current["path"] == corrected["cite_as"][0] and "The gauge read 5." in current["body"], current
    assert current["frontmatter"]["supersedes"] == old["ref"]
    assert current["source_resolution"]["requested_path"] == old["path"]


def _save_during_the_lookup_of_a_correction(served, monkeypatch):
    """The replies of a correction and of a note sent while the correction still looks its Source up, and whether the
    note was answered before that lookup went on."""
    _old, correction = _correction(served, "path")
    started, answered, before = threading.Event(), threading.Event(), []
    prepare = source_corrections.prepare_correction

    def prepare_slowly(root, value):
        if not started.is_set():
            started.set()
            before.append(answered.wait(8))
        return prepare(root, value)

    monkeypatch.setattr(source_corrections, "prepare_correction", prepare_slowly)
    corrected, other = served.during(started, answered, correction, ("create_note", _note("Clay soil")))
    return corrected, other, before


def test_a_source_correction_by_path_holds_up_no_other_save(served, monkeypatch):
    corrected, other, answered_before = _save_during_the_lookup_of_a_correction(served, monkeypatch)
    assert answered_before == [True]
    assert other["user_summary"].startswith("Saved"), other
    assert corrected["user_summary"].startswith("Saved"), corrected


def test_a_source_that_is_corrected_after_its_lookup_gets_no_second_successor(served, monkeypatch):
    old, (tool, correction) = _correction(served, "ref")
    rival = (tool, {**correction, "title": "Gauge log by another", "content": "The gauge read 6."})
    looked_up, landed = threading.Event(), threading.Event()
    prepare = source_corrections.prepare_correction

    def wait_after_the_first(root, value):
        plan = prepare(root, value)
        if not looked_up.is_set():
            looked_up.set()
            landed.wait(8)
        return plan

    monkeypatch.setattr(source_corrections, "prepare_correction", wait_after_the_first)
    refused, first = served.during(looked_up, landed, (tool, correction), rival)

    assert first["user_summary"].startswith("Saved"), first
    assert "SOURCE_ALREADY_CORRECTED" in json.dumps(refused["error"]), refused
    current = served.call("read_page", page=old["path"])
    assert "The gauge read 6." in current["body"] and current["frontmatter"]["supersedes"] == old["ref"], current
    assert served.pages("Gauge log corrected") == []
