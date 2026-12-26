"""The read door hands every read to the worker while a collection of the store is retired: its engine does not know that
one can be, and answers it like any other.

The vault of ``retired_collection_vault`` is filled, read, retired and restored through the public tools of one server
over a vault in its store, with every switch of the door ON. The door's gate and its checks are the shipped ones, in
the same process. The engine is a stand-in that only says that it was asked. ``native/test_read_door_retired.py`` asks
the real one.
"""

from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
import retired_collection_vault as shared
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_agent_tool_surface import _call
from test_collection_store_migration import OPERATOR, stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, loopback_coordinator
from test_read_door_serve import CID, QUERY, ask  # noqa: F401 - the fixture is used by name
from test_vault_store_default_migration import _lease_environment

from evermatter import (
    client_saves,
    read_door,
    read_door_ingress,
    read_door_serve,
    read_door_state,
    read_engine_client,
    read_gate,
    readiness,
    runtime_state,
    server,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, connection, custody, retirement
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.read_door_process import DOOR
from evermatter.structured_collections import CollectionError
from evermatter.vault_store import mode

pytestmark = [pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows"),
              pytest.mark.timeout(600)]  # the first test waits for every read of the three phases

#: Why the worker answers once the stand-in was asked, and a list of every collection, which no engine is asked for.
ASKED, LIST = "asked_the_stand_in", "full_list"
IN_USE, RETIRED, RESTORED = "in use", "retired", "restored"
SETTLES = 45  #: how many seconds the indexes may take to follow a save


@dataclass(frozen=True)
class Answer:
    """One read: the worker's reply, why the door did not serve it, and how often the engine was asked."""

    reply: dict[str, Any]
    way: str
    asked: int


class Service:
    """One server whose reads all go through the door first, as the ingress sends them, and then to the worker."""

    def __init__(self, root, runtime_dir, call):
        self.root, self._runtime_dir, self.call = root, runtime_dir, call
        self.ways: list[str] = []
        self.asked = 0

    def request(self, *_args: Any, **_frame: Any) -> read_engine_client.EngineReply:
        self.asked += 1
        return read_engine_client.EngineReply("fallback", ASKED)

    def dispatch(self, command: Any, *injected: Any, **arguments: Any) -> Any:
        state = read_gate.read_state(runtime_state.vault_file(runtime_state.GATE_FILE, self.root, self._runtime_dir))
        lease = None if state is None else read_gate.Lease(2, time.monotonic() + 60, state.fencing_token)
        DOOR.link = SimpleNamespace(lease=lease)
        token = read_door.ATTEMPT.set(read_door.Attempt(started=time.monotonic() + 60))
        try:
            return read_door_serve.dispatch(command, *injected, **arguments)
        except read_door_serve.Pass as passed:
            self.ways.append(passed.reason)
        finally:
            read_door.ATTEMPT.reset(token)
        return writer_lease.invoke_command(command, *injected, **arguments)

    def read(self, read: shared.Read, phase: str) -> Answer:
        """The read's first answer that treats the collection as this phase does, or its last one. The indexes that a
        page's id, a search and a recall are read from follow a save a moment later."""
        until = time.monotonic() + SETTLES
        while True:
            self.ways.clear()
            self.asked = 0
            reply = self.call(read.tool, dict(read.arguments))
            [way] = self.ways
            settled = "error" not in reply and read.retired(reply) == (phase == RETIRED)
            if settled or time.monotonic() > until:
                return Answer(reply, way, self.asked)
            working_set_runtime.join_builds(self.root)
            time.sleep(0.2)

    def reads(self, phase: str) -> dict[str, Answer]:
        return {name: self.read(read, phase) for name, read in shared.READS.items()}


@pytest.fixture(scope="module")
def answers(tmp_path_factory):
    """What each read says while both collections are in use, after a merge retired one, and after its restore. The
    server has ended by then: the suite waits after each test for the threads that one leaves."""
    folder = tmp_path_factory.mktemp("retired")
    root, runtime_dir = folder / "vault", folder / "runtime"
    runtime_dir.mkdir(mode=0o700)
    with loopback_coordinator(folder) as url, pytest.MonkeyPatch.context() as patch:
        for name, value in {
            **_lease_environment(folder, url), OPERATOR: OPERATOR_SECRET, "EVERMATTER_STATE_ROOT": str(folder / "state"),
            "EVERMATTER_CALL_LEDGER_DIR": str(folder / "ledger"), "EVERMATTER_DISABLE_EMBEDDINGS": "1",
            **{f"EVERMATTER_READ_DOOR_{command.upper()}": "on" for command in read_door.COMMANDS},
        }.items():
            patch.setenv(name, value)
        patch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
        patch.setattr(capability, "RELEASED", capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
        with library_scope():
            init_vault(root, vault_layout="nested")
        assert mode.store_mode_active(root)
        stop_writer()
        writer_lease.reset_managers_for_tests()
        patch.delenv(OPERATOR)

        # The door shares the worker's process here, so nothing of the worker's memory has to reach it first.
        patch.setattr(read_door_state, "current", lambda _link: True)
        patch.setattr(client_saves, "told", lambda: True)
        patch.setattr(DOOR, "link", None)
        patch.setattr(runtime_state, "worker_directory", lambda: runtime_dir)
        patch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
        try:
            with start_blocking_portal() as portal, portal.wrap_async_context_manager(
                    Client(server.build_server(require_auth=False))) as client:
                service = Service(root, runtime_dir, lambda tool, given: portal.call(_call, client, tool, given))
                patch.setattr(read_engine_client, "client",
                              lambda: SimpleNamespace(hard_bound_ms=100, request=service.request))
                patch.setattr(read_door, "command_dispatcher", lambda: service.dispatch)
                shared.fill(service.call)
                found = {IN_USE: service.reads(IN_USE)}
                shared.retire(service.call)
                found[RETIRED] = service.reads(RETIRED)
                shared.restore(service.call)
                found[RESTORED] = service.reads(RESTORED)
        finally:
            writer_lease.reset_managers_for_tests()
            readiness.reset()
    return found


@pytest.mark.parametrize("name", shared.READS)
def test_python_answers_a_read_and_treats_the_collection_as_retired(answers, name):
    """Catches a retired collection that the engine answers like one in use: its rows a second time beside the copies
    that its successor took, its name in a list, a search or a recall, or its page without the mark."""
    answer = answers[RETIRED][name]
    assert (answer.way, answer.asked) == ("collection_retired", 0)
    assert shared.READS[name].retired(answer.reply), answer.reply


@pytest.mark.parametrize("phase", [IN_USE, RESTORED])
@pytest.mark.parametrize("name", shared.READS)
def test_the_engine_is_asked_while_no_collection_is_retired(answers, name, phase):
    """Catches a door that stays shut after a restore, one that one collection's history shuts for good, and a fixture
    whose reads would call any collection retired."""
    answer = answers[phase][name]
    assert (answer.way, answer.asked) == ((LIST, 0) if name == "list" else (ASKED, 1))
    assert "error" not in answer.reply and not shared.READS[name].retired(answer.reply), answer.reply


ROWS = {"collection_id": CID, "rows": [], "truncated": False}


@pytest.fixture
def retires(monkeypatch):
    """What each look of the door at the store finds, in order: whether a collection is retired, or an error. The last
    one stays."""
    def found(*looks):
        left = list(looks)

        def any_retired(*_args):
            look = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(look, Exception):
                raise look
            return look

        monkeypatch.setattr(retirement, "any_retired", any_retired)

    return found


def test_the_engine_serves_while_nothing_is_retired_and_no_reply_leaves_that_a_retirement_overtook(ask, retires):  # noqa: F811
    """Catches a reply that shows a collection as in use because it was retired after the door's first look and before the
    engine's."""
    retires(False)
    assert ask("record_memory", QUERY, ROWS)[0] == "served"
    retires(False, True)
    assert ask("record_memory", QUERY, ROWS)[::2] == ("collection_retired", [])
    assert len(ask.frames) == 2, "control: the engine had answered"


@pytest.mark.parametrize("how", [{}, {"shadow": True}, {"sampled": True}], ids=["served", "shadow", "sampled"])
def test_no_read_and_no_copy_asks_the_engine_while_a_collection_is_retired(ask, retires, how):  # noqa: F811
    """Catches a copy that asks the engine all the same, and then counts the right answer as a wrong one."""
    retires(True)
    assert ask("record_memory", QUERY, ROWS, **how)[0] == "collection_retired"
    assert ask.frames == []
    assert "collection_retired" in read_door_ingress._UNASKED_REASONS, "it ends no row of deadlines, as an answer would"


def test_a_door_comes_up_while_a_collection_is_retired(ask, retires, vault, monkeypatch):  # noqa: F811
    """Catches a door that waits for its first engine answer until the collection is restored, or that a restart shuts."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    retires(True)
    assert ask("record_memory", QUERY, ROWS)[0] == "collection_retired"
    assert read_door_serve._rehearse("record_memory", QUERY)[1].reason == "rehearsed"


@pytest.mark.parametrize(("fault", "reason"), [
    (connection.CollectionStoreError("COLLECTION_STORE_UNAVAILABLE", "closed"), "store_closed"),
    (sqlite3.OperationalError("disk I/O error"), "collections_unread"),
    (OSError("no such device"), "collections_unread"),
    (CollectionError("INVALID_COLLECTION", "no lifecycle"), "collections_unread"),
], ids=["store", "database", "disk", "manifest"])
def test_a_read_goes_to_the_worker_when_nobody_can_tell_whether_a_collection_is_retired(ask, retires, fault, reason):  # noqa: F811
    """Catches a door that takes a failed look for a no."""
    retires(fault)
    assert ask("record_memory", QUERY, ROWS)[0] == reason
    assert ask.frames == []
