"""Run the save core's side of the wire against the worker's client: ``evermatter.save_protocol``.

Run it as ``native/test_read_engine.py`` says; it uses the same engine.
"""

from __future__ import annotations

import copy
import dataclasses
import os
import re
import signal
import sqlite3
import time
import uuid
from pathlib import Path

import pytest
from test_read_engine import (  # noqa: F401 - fixtures
    OWNER,
    built_engine,
    engine,
    release,
    runtime_dir,
    store,
    store_path,
)

from evermatter import read_engine_client, read_gate, save_protocol, save_settle
from evermatter.collection_store import core_witness

pytestmark = [
    pytest.mark.timeout(240),
    pytest.mark.skipif(not os.path.isdir("/proc"), reason="the engine runs on Linux"),
]
RUST = Path(__file__).resolve().parent / "read-engine/src/save/mod.rs"
#: An owner from whom the connector ceiling withholds nothing, so each command gets to its own answer.
CALLER = {**OWNER, "unrestricted": True,
          "ceiling": {"denied_scope_ids": [], "read_view_scope": None, "restricts": False}}


@pytest.fixture
def client(engine):  # noqa: F811
    found = save_protocol.SaveClient(engine[1])
    found.reopen_store(1)
    yield found
    found.end_grant()


@pytest.fixture
def grant(client, store, tmp_path):  # noqa: F811
    """Grant the store as the worker does, or with one field changed."""
    boundary = save_protocol.Boundary(
        **{each.name: tmp_path / each.name for each in dataclasses.fields(save_protocol.Boundary)})

    def give(**changes):
        frame = {
            "store": store[1](), "fencing_token": 1, "follows": True, "coordinated": False,
            "expires_ns": boot_ns() + 60_000_000_000, "sqlite_version": "3.51.3",
            "boundary": boundary, "journal": tmp_path / "journal", "pointer_writes": tmp_path / "pointer-writes",
        }
        return client.grant(**{**frame, **changes})

    return give


def boot_ns() -> int:
    return int(read_gate.boot_clock() * 1e9)


def ask(client, store, command="add_observation", *, args=None, **changes):  # noqa: F811
    given = save_protocol.Given.here(request_id="r", receipt_id=None)
    frame = {"token": save_protocol.new_token(), "principal": CALLER, "given": given, "budget_ms": 2000,
             "store": store[1](), **changes}
    if args is None:
        args = {"note": "Jetty", "category": "event", "text": "The beacon was lit."}
    return client.save(command, args, **frame)


def lease(client) -> bool:
    return read_engine_client.probe(client.socket_path)["saves"]["lease"]


def declared(block: str) -> str:
    """The body of one item of the engine's contract, without its comments."""
    body = RUST.read_text(encoding="utf-8").split(f"pub {block} {{\n", 1)[1].split("\n}\n", 1)[0]
    return re.sub(r"//.*", "", body)


def wire(names: list[str]) -> list[str]:
    """A Rust enum's names as serde's ``snake_case`` spells them."""
    return [re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() for name in names]


def variants(enum: str) -> list[str]:
    return wire(re.findall(r"\w+", declared(f"enum {enum}")))


def test_both_sides_spell_every_row_status_and_command_alike():
    """Catches a name that changed on one side only. A witness row that Python does not find makes it drop its caches
    on every read, and an outcome row that it does not find makes it save again."""
    rows = dict(re.findall(r'pub const (\w+): &str = "([^"]+)";', declared("mod rows")))
    assert rows == {
        "OUTCOME": save_settle.OUTCOME, "RESULT": save_settle.RESULT, "SAVED": save_settle.SAVED,
        "COMMITS": core_witness.COMMITS, "REVISIONS": core_witness.REVISIONS, "MIXED": core_witness.MIXED,
    }
    assert variants("Command") == list(save_protocol.COMMANDS)
    assert variants("Status") == [
        save_protocol.SAVED, save_protocol.ANSWERED, save_protocol.REFUSED, save_protocol.UNSETTLED]


def test_every_command_is_known_and_its_refusal_leaves_the_store_and_the_token_free(client, store, grant, monkeypatch):  # noqa: F811
    """Catches a field or a command that one side spells differently. The engine refuses it as a bad frame, so that
    command would go to Python for good. A command that the engine decides refuses this call for reasons of its own."""
    answers = []
    read = save_protocol._read
    monkeypatch.setattr(save_protocol, "_read", lambda answer, token: answers.append(answer) or read(answer, token))
    assert grant() is None
    ported = set(wire(re.findall(r"Command::(\w+) => Some\(", RUST.read_text(encoding="utf-8"))))
    with sqlite3.connect(store[0]) as held:
        before = list(held.iterdump())
        for command in save_protocol.COMMANDS:
            refused = ask(client, store, command, args={})
            assert refused.status == "refused", command
            assert refused.reason == ("bad_frame" if command in ported else "not_ported"), command
            assert bool(refused.field) == (command in ported), command
        assert list(held.iterdump()) == before
    fields = {each.name for each in dataclasses.fields(save_protocol.SaveReply)}
    assert {frozenset(answer) for answer in answers} == {frozenset({"id", "token", *fields})}

    unknown = ask(client, store, "read_page")
    assert (unknown.status, unknown.reason, unknown.field) == ("refused", "bad_frame", "command")
    # A token without a time could not be pruned, so none is ever stored.
    timeless = ask(client, store, token=uuid.uuid4().hex)
    assert (timeless.status, timeless.reason, timeless.field) == ("refused", "bad_frame", "token")
    counted = read_engine_client.probe(client.socket_path)["saves"]
    assert counted["refused"]["bad_frame"] == len(ported) + 2
    assert sum(counted["refused"].values()) == len(save_protocol.COMMANDS) + 2


def test_a_state_that_does_not_fit_the_core_is_refused_with_what_is_wrong(client, store, grant):  # noqa: F811
    """Catches a refusal that leaves open which table differs, and one that hands out a text of the vault."""
    with sqlite3.connect(store[0]) as held:
        held.execute("INSERT INTO store_mode VALUES (1, 'store', 1, '2026-02-10T09:00:00Z', '0.0.0')")
    assert grant() is None
    for state, field in (
        ({}, "state.inputs"),
        ({"inputs": {}, "note": {}}, "state.inputs.versions"),
        ({"inputs": {"versions": "A misplaced sentence"}, "note": {}}, "state.inputs.versions"),
    ):
        refused = ask(client, store, state=state)
        assert (refused.status, refused.reason, refused.field) == ("refused", "bad_frame", field)
        assert refused.skew is None
    # A worker with Unicode tables that the engine lacks is of another release. The version tells the owner which.
    older = {"inputs": {"versions": {"unicode": "0.0.1"}}}
    for state in (older, {**older, "note": {}}):
        refused = ask(client, store, state=state)
        assert (refused.status, refused.reason, refused.field) == ("refused", "registry_skew", None)
        assert refused.skew == "the state's inputs: this engine has no tables of Unicode 0.0.1"


@pytest.mark.parametrize(("command", "args"), [
    ("add_observation", {"note": "Jetty", "category": "finding", "text": "The bell was rung.", "replaces": "bell"}),
    ("supersede_note", {"note": "Jetty", "by": "Quay"}),
    ("edit_note", {"action": "link_observation", "unit": "bell", "links": [{"relation": "supports", "page": "Quay"}],
                   "review": "seen"}),
    ("edit_note", {"action": "remove_observation", "observation": "bell", "review": "seen"}),
    ("edit_note", {"action": "fill_row", "row": "Bell", "take": "loud", "review": "seen"}),
    ("manage_memory_file", {"operation": "files.append", "arguments": {"path": "Jetty.md"}}),
    ("manage_memory_file", {"operation": "files.append", "detail": "full", "arguments": {
        "path": "Jetty.md", "content": "Lit."}}),
    ("manage_memory_file", {"operation": "files.append", "arguments": {
        "path": "Jetty.md", "content": "Lit.", "allow_curated": True}}),
    # The arguments of each of these are the operation's own to judge.
    ("manage_memory_file", {"operation": "files.move", "arguments": {
        "old_path": "Jetty.md", "new_path": "Pier.md", "unheard": None}}),
    ("manage_memory_file", {"operation": "files.delete", "detail": "full", "arguments": {"path": "Jetty.md", "confirm": True}}),
    ("manage_memory_file", {"operation": "files.recover", "arguments": {"path": "_trash/Jetty.md"}}),
    ("manage_memory_file", {"operation": "files.classify", "arguments": {
        "path": "Jetty.md", "why": "Update the log.", "add": ["sealed"]}}),
    ("connect_memory", {"operation": "connections.create_entity", "arguments": {"ref": "Jetty"}}),
    ("connect_memory", {"operation": "connections.accept_relation", "arguments": {"vocabulary_decision": {}}}),
    ("schema_memory", {"operation": "schema.unheard", "arguments": {}}),
    ("manage_packs", {"operation": "pack.export", "detail": "full", "arguments": {}}),
    ("add_record", {"collection": "Lamps", "item": {}, "options": {"unheard": None}}),
    ("edit_record", {"collection": "Lamps", "record": "bell", "changes": {}, "options": {"unheard": None}}),
    ("change_records", {"operation": "records.retract", "arguments": {
        "collection": "Lamps", "why": "Update the log.", "item_key": "bell"}}),
])
def test_a_valid_call_that_the_core_does_not_carry_out_is_no_bad_frame(client, store, command, args):  # noqa: F811
    """The caller would hear that a sound call is malformed. The door looks for the ids of a save after its arguments."""
    if "operation" not in args:
        args = {"why": "Update the log.", **({"note": "Jetty"} if command == "edit_note" else {}), **args}
    given = dataclasses.replace(save_protocol.Given.here(request_id="r", receipt_id=None), ids=[])
    refused = ask(client, store, command, args=args, given=given)
    assert (refused.status, refused.reason, refused.field) == ("refused", "no_ids", None)


@pytest.mark.parametrize(("command", "operation", "stated"), [
    ("manage_memory_file", "files.append", {"classify"}),
    ("manage_memory_file", "files.classify", {"classify"}),
    ("manage_memory_file", "files.move", {"classify", "move"}),
    ("manage_memory_file", "files.delete", {"classify", "lifecycle"}),
    ("manage_memory_file", "files.recover", {"classify", "lifecycle"}),
    ("connect_memory", "connections.create_entity", {"hub"}),
    ("connect_memory", "connections.accept_relation", {"accept"}),
    ("schema_memory", "schema.save", {"binding", "schema"}),
    ("schema_memory", "schema.bind_project", {"binding", "schema"}),
    ("manage_packs", "pack.export", set()),
])
def test_the_core_takes_each_part_that_the_worker_states(client, store, command, operation, stated):  # noqa: F811
    """Every save of the operation would go to Python as a bad frame, and only a log line for a developer would say so."""
    call = {"path": "Jetty.md", "content": "Lit."} if operation == "files.append" else {}
    owners = {"export": {}} if command == "manage_packs" else {"inputs": {"versions": "A misplaced sentence"}, "note": {}}
    if command == "schema_memory":
        del owners["note"]
    refused = ask(client, store, command, args={"operation": operation, "arguments": call},
                  state={**{name: {} for name in stated}, **owners})
    # The parts are known, so the engine goes on to what the first of them holds, or to the grant that it has not got.
    assert (refused.reason, refused.field) == (
        ("no_lease", None) if command == "manage_packs" else ("bad_frame", "state.inputs.versions"))
    unknown = ask(client, store, command, args={"operation": operation, "arguments": call}, state={**owners, "typo": {}})
    assert (unknown.reason, unknown.field) == ("bad_frame", "state.typo")


@pytest.mark.parametrize(("command", "args", "changes", "field"), [
    ("manage_memory_file", {"operation": "files.move", "arguments": []}, {}, "args.arguments"),
    ("manage_memory_file", {"operation": "files.unheard", "arguments": {"path": "Jetty.md"}}, {}, "args.operation"),
    ("schema_memory", {"operation": "schema.save", "arguments": {}, "typo": None}, {}, "args.typo"),
    ("create_note", {"content": "The beacon was lit."}, {}, "args.title"),
    ("create_note", {"title": "Jetty", "content": "The beacon was lit.", "typo": None}, {}, "args.typo"),
    ("edit_note", {"note": "Jetty", "why": "Update the log.", "action": "typo"}, {}, "args.action"),
    ("edit_note", {"note": "Jetty", "why": "Update the log.", "action": "replace_section", "new_text": ""},
     {}, "args.heading"),
    ("edit_note", {"note": "Jetty", "why": "Update the log.", "action": "replace_text",
                   "edits": [{"old_text": "lit", "new_text": False}]}, {}, "args.edits[0].new_text"),
    ("add_record", {"collection": "Lamps", "why": "Update the log.", "item": []}, {}, "args.item"),
    ("add_record", {"collection": "Lamps", "why": "Update the log.", "item": {}, "options": {"new_fields": False}},
     {}, "args.options.new_fields"),
    ("edit_record", {"collection": "Lamps", "record": "bell", "why": "Update the log.", "changes": {},
                     "options": {"corrects": 1}}, {}, "args.options.corrects"),
    ("create_note", {"title": "Jetty", "content": "The beacon was lit."},
     {"given": {"turn_ns": ...}}, "given.turn_ns"),
    ("create_note", {"title": "Jetty", "content": "The beacon was lit."},
     {"principal": {"unrestricted": ...}}, "principal.unrestricted"),
    ("create_note", {"title": "Jetty", "content": "The beacon was lit."},
     {"digests": {"governance": []}}, "digests.governance"),
    ("create_note", {"title": "Jetty", "content": "The beacon was lit."},
     {"state": {"inputs": {}, "note": {}, "typo": None}}, "state.typo"),
])
def test_bad_save_frames_name_the_field_before_the_core_needs_a_grant(client, store, monkeypatch,  # noqa: F811
                                                                        command, args, changes, field):
    # Patch the bytes after the worker builds the frame so this can delete mandatory fields.
    encoded = read_engine_client._encoded

    def broken(frame):
        if frame.get("op") == "save":
            frame = copy.deepcopy(frame)  # its parts belong to every case
            for part, values in changes.items():
                for key, value in values.items():
                    if value is ...:
                        del frame[part][key]
                    else:
                        frame[part][key] = value
        return encoded(frame)

    monkeypatch.setattr(read_engine_client, "_encoded", broken)
    with sqlite3.connect(store[0]) as held:
        before = list(held.iterdump())
        refused = ask(client, store, command, args=args)
        assert (refused.status, refused.reason, getattr(refused, "field", None)) == ("refused", "bad_frame", field)
        assert list(held.iterdump()) == before


def test_the_core_holds_a_grant_only_while_the_worker_can_stand_behind_it(client, grant):
    """Catches a grant that outlives what it rests on: the core would write beside a new owner, or unseen by the
    caches."""
    assert not lease(client)
    assert grant(sqlite_version="3.50.4") == "sqlite_unfixed"
    assert grant(follows=False) == "not_followed"
    assert not lease(client)

    assert grant() is None
    assert lease(client)
    assert grant(follows=False) == "not_followed", "a worker that stops following takes the grant back"
    assert not lease(client)

    assert grant(expires_ns=boot_ns() + 200_000_000) is None
    time.sleep(0.25)
    assert not lease(client), "the grant outlived its time"

    assert grant() is None
    client.end_grant()
    deadline = time.monotonic() + 5
    while lease(client):
        assert time.monotonic() < deadline, "the grant outlived the connection that carried it"
        time.sleep(0.01)

    assert grant() is None
    assert client.close_store(1)
    assert not lease(client), "the grant outlived the acknowledged close"


def test_an_engine_of_another_release_gets_no_grant_and_no_save(client, store, grant, monkeypatch):  # noqa: F811
    """Catches an engine that an upgrade left running. It would save by the rules of its own release."""
    monkeypatch.setattr(client, "release", "an earlier one")
    refused = ask(client, store)
    assert (refused.status, refused.reason) == ("refused", "engine_version")
    assert grant() == "engine_version"
    assert not lease(client)


def test_a_save_with_half_a_character_never_leaves_this_process(client, store, grant):  # noqa: F811
    """Catches an error of the encoder in place of an answer. The route takes only an answer to Python's save."""
    assert grant() is None
    refused = ask(client, store, principal={**CALLER, "name": "kelp \ud83d"})
    assert (refused.status, refused.reason) == ("refused", "unencodable")
    assert not read_engine_client.probe(client.socket_path)["saves"]["refused"]


def test_a_save_that_was_sent_and_not_answered_is_unsettled(client, engine, store):  # noqa: F811
    """Catches silence that is called refused: Python would save again beside a core that may still commit."""
    process, _socket = engine
    assert ask(client, store).status == "refused"  # its connection stays open for the next one
    process.send_signal(signal.SIGSTOP)
    try:
        os.waitid(os.P_PID, process.pid, os.WSTOPPED)  # a busy machine lets it answer once more after the signal
        silent = ask(client, store, budget_ms=100)
        assert (silent.status, silent.reason) == ("unsettled", "engine_timeout")
        unsent = ask(client, store, budget_ms=100)
        assert (unsent.status, unsent.reason) == ("refused", "engine_unavailable")
    finally:
        process.send_signal(signal.SIGCONT)
