"""An owner step replaces the store's file while the read engine holds an idle connection on it.

The steps are the shipped ones, in the processes of their own service tests:
``PYTHONPATH=tests pytest -p conftest native/test_read_engine_store_swap.py``.
"""

from __future__ import annotations

import uuid
from contextlib import closing

import pytest
from test_collection_store_migration import (  # noqa: F401
    S1_RELEASED,
    crash_apply,
    edit_by_hand,
    env,
    migrate,
    printed,
    s1,
)
from test_collection_store_s1_gate import _handoff_on_b, ab, abc, run_host  # noqa: F401
from test_read_engine import (  # noqa: F401
    PATIENT,
    UNREAD,
    ask,
    built_engine,
    engine,
    release,
    runtime_dir,
    store_files_open,
)

from evermatter import read_engine_client, read_gate, runtime_state
from evermatter.collection_store import connection, takeover, views


@pytest.fixture
def idle_engine(engine, tmp_path, monkeypatch):  # noqa: F811
    """Has this process, as the worker, serve the engine, which then keeps a read connection on ``root``'s store."""
    process, socket_path = engine
    monkeypatch.setenv(read_engine_client.SOCKET_ENV, str(socket_path))
    monkeypatch.setattr(read_engine_client, "_client", read_engine_client.ReadEngineClient(socket_path, **PATIENT))
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: tmp_path / "gate")

    def hold(root):
        path = connection.store_path(root)
        with closing(connection.open_reader(path)) as reader:
            identity = views.store_identity(reader)
        read_gate.publish(root, (identity["store_id"], identity["instance_id"], 1))
        read_engine_client.open_store()
        reply = ask(read_engine_client.client(), {
            "root": str(path.parent), "store_id": identity["store_id"], "instance_id": identity["instance_id"],
            "gate": read_gate.frame_paths(root, runtime_state.worker_directory()),
            "files": {path.name: read_engine_client.file_identity(path)},
        })
        assert reply.reason == UNREAD, "the window opened on the live store"
        assert store_files_open(process.pid, path)
        return lambda: process.poll() is None and not store_files_open(process.pid, path)

    return hold


def test_a_restore_replaces_the_store_under_an_idle_engine(s1, idle_engine, tmp_path, capsys):  # noqa: F811
    """Catches a restore that refuses BUSY for as long as the engine runs."""
    crash_apply(tmp_path, "after-publication", released=S1_RELEASED)
    edit_by_hand(s1)
    let_go = idle_engine(s1)
    capsys.readouterr()
    assert migrate(s1, "apply") == 0
    assert printed(capsys)["restored"]
    assert let_go(), "the engine closed its connections and was not killed for it"


def test_a_takeover_replaces_the_store_under_an_idle_engine(abc, idle_engine, tmp_path):  # noqa: F811
    """Catches a host that cannot adopt the newer store of another host while its engine runs."""
    let_go = idle_engine(abc.root)
    abc.release()
    run_host(tmp_path, tmp_path / "state-b", "host-b", _handoff_on_b)
    assert abc.write_c(str(uuid.uuid4()), "Back on A")["outcome"] == "committed"
    assert list(abc.session.path.parent.glob("*" + takeover.SUPERSEDED + "*")), "the takeover replaced the live store"
    assert abc.read_c() == ["Back on A", "Canonical", "From B"]
    assert let_go(), "the engine closed its connections and was not killed for it"
