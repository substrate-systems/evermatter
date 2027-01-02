"""The read engine starts only when a release ships it, its switch is on and the resource policy grants it memory.

``native/test_read_engine.py`` runs the built engine; these checks need no engine, since nothing may start.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import socket
import sys
import threading
import time
import tomllib
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    __version__,
    managed_stop,
    read_door,
    read_door_supervisor,
    read_engine_client,
    read_engine_supervisor,
    runtime_resources,
    service_manager,
)
from evermatter.lease_coordinator import start_embedded
from evermatter.read_door_supervisor import ReadDoorSupervisor
from evermatter.writer_lease import LeaseConfig, LeaseCoordinatorClient

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="no engine runs on this platform")

GRANT_ENV = runtime_resources.READ_ENGINE_MEMORY_ENV


@pytest.fixture
def release(tmp_path) -> str:
    """A release that ships an engine. Running it fails loudly: none of these checks may start it."""
    python = tmp_path / "release" / "bin" / "python"
    engine = read_engine_client.engine_binary(python)
    engine.parent.mkdir(parents=True)
    engine.write_text(f"#!/bin/sh\ntouch {tmp_path / 'started'}\nexit 99\n")
    engine.chmod(0o755)
    return str(python)


def _set(monkeypatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("switch", "grant", "reason"),
    [
        (None, "256", "switch"),
        ("off", "256", "switch"),
        ("sideways", "256", "switch_invalid"),
        ("on", None, "no_memory_grant"),
        ("on", "0", "no_memory_grant"),
        ("shadow", "lots", "no_memory_grant"),
    ],
)
def test_an_engine_switched_off_or_granted_no_memory_never_starts(tmp_path, release, monkeypatch, switch, grant, reason):
    _set(monkeypatch, read_engine_client.SWITCH_ENV, switch)
    _set(monkeypatch, GRANT_ENV, grant)
    assert read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, release=lambda: (release, None)) is None
    assert not (tmp_path / "started").exists()
    assert not (tmp_path / read_engine_client.SOCKET_NAME).exists()
    assert read_engine_supervisor.unsupervised_status(release)["summary"] == f"engine off: {reason}"


def test_a_granted_engine_gets_its_memory_from_the_resource_policy(tmp_path, release, monkeypatch):
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "shadow")
    monkeypatch.setenv(GRANT_ENV, "256")
    supervisor = read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, release=lambda: (release, None))
    assert supervisor is not None and supervisor.memory_bytes == 256 << 20
    assert supervisor.pid is None and not (tmp_path / "started").exists()
    policy = runtime_resources.status()
    assert (policy["read_engine_memory_bytes"], policy["read_engine_memory_source"]) == (256 << 20, "env")


@pytest.mark.parametrize(("switch", "grant"), [("off", "256"), ("on", None)])
def test_a_release_without_the_engine_reports_it_absent(tmp_path, monkeypatch, switch, grant):
    """Also when no engine may run: nobody waits for one then."""
    _set(monkeypatch, read_engine_client.SWITCH_ENV, switch)
    _set(monkeypatch, GRANT_ENV, grant)
    pure = str(tmp_path / "pure" / "bin" / "python")
    assert read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, release=lambda: (pure, None)) is None
    assert read_engine_supervisor.unsupervised_status(pure)["summary"] == "engine absent: not_installed"


def test_an_engine_that_comes_later_starts_without_a_restart_of_the_service(tmp_path, monkeypatch):
    """Catches an owner who has to restart the service by hand after the upgrade that brings the first engine, and a
    door that runs while there is no engine to ask."""
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(GRANT_ENV, "256")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    serving = [str(tmp_path / "without" / "bin" / "python")]
    door = tmp_path / "door"
    door.write_text(f"#!/bin/sh\ntouch {tmp_path / 'door-started'}\nexit 99\n")
    door.chmod(0o755)
    manager = SimpleNamespace(
        serving_python=lambda: serving[0], ingress=SimpleNamespace(door=None), read_door=None,
        read_engine=read_engine_supervisor.ReadEngineSupervisor.for_service(
            tmp_path, release=lambda: (serving[0], None), probe_seconds=0.01),
        runtime=SimpleNamespace(
            _owned_child_environment=lambda _: dict(os.environ), outside_worker=SimpleNamespace(register=lambda _: None)))
    read_door_supervisor.attach(manager, tmp_path, host="127.0.0.1", port=1)
    manager.read_door.probe_seconds = 0.01
    started = lambda: [(tmp_path / name).exists() for name in ("started", "door-started")]  # noqa: E731

    async def scenario():
        manager.read_engine.start()
        manager.read_door.start()
        try:
            await asyncio.sleep(0.2)
            assert manager.read_engine.status()["summary"] == "engine absent: not_installed"
            assert read_door_supervisor.status(manager)["summary"] == "door absent: no_read_engine"
            assert started() == [False, False]
            upgraded = str(tmp_path / "with" / "bin" / "python")
            engine = read_engine_client.engine_binary(upgraded)
            engine.parent.mkdir(parents=True)
            engine.write_text(f"#!/bin/sh\ntouch {tmp_path / 'started'}\nexit 99\n")
            engine.chmod(0o755)
            Path(upgraded).parent.mkdir()
            door.rename(upgraded)
            serving[0] = upgraded
            while started() != [True, True]:
                await asyncio.sleep(0.01)
        finally:
            await manager.read_door.stop()
            await manager.read_engine.stop()
            await manager.ingress.door.aclose()

    asyncio.run(asyncio.wait_for(scenario(), 60))


def test_a_door_that_starts_during_a_release_change_runs_its_own_module(tmp_path, release, monkeypatch):
    """Catches a door that starts through the bootstrap of the workers from before the stop protocol. That one needs
    settings that no door gets, so the door's first start in every release change failed."""
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(GRANT_ENV, "256")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    runtime = service_manager.WorkerRuntime(tmp_path / "worker.sock", host="127.0.0.1", port=1)
    manager = SimpleNamespace(
        serving_python=lambda: release, ingress=SimpleNamespace(door=None), read_door=None, runtime=runtime,
        read_engine=read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, release=lambda: (release, None)))
    read_door_supervisor.attach(manager, tmp_path, host="127.0.0.1", port=1)
    at_rest = manager.read_door._command(Path(release))
    with runtime.pin_transition_environment({managed_stop.EXPECTED_PLACEMENT_ENV: "0" * 64}):
        assert manager.read_door._command(Path(release)) == at_rest
    assert at_rest[:4] == [release, "-I", "-m", "evermatter.read_door_process"]


@pytest.mark.parametrize(("noted", "reason"), [("no_wheel\n", "no_wheel"), ("", "not_installed"), ("no wheel, see /tmp\n", "not_installed")])
def test_the_status_names_why_the_installer_left_the_engine_out(tmp_path, release, monkeypatch, noted, reason):
    """Both for a manager that starts without an engine and for one whose next release has none."""
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "shadow")
    monkeypatch.setenv(GRANT_ENV, "256")
    upgraded = str(tmp_path / "upgraded" / "bin" / "python")
    folder = read_engine_client.engine_binary(upgraded).parents[1]
    folder.mkdir(parents=True)
    (folder / read_engine_client.ABSENCE_NOTE).write_text(noted)
    assert read_engine_supervisor.unsupervised_status(upgraded)["summary"] == f"engine absent: {reason}"

    serving = [release]
    supervisor = read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, release=lambda: (serving[0], None))
    serving[0] = upgraded
    with pytest.raises(TimeoutError):
        asyncio.run(asyncio.wait_for(supervisor.run(), 0.2))
    assert supervisor.status()["summary"] == f"engine absent: {reason}" and not (tmp_path / "started").exists()


def test_a_release_upgraded_in_place_does_not_find_the_engine_of_the_one_before(release):
    here, other = (read_engine_client.availability(environ={}, python=release, version=version).state
                   for version in (__version__, "0.0.1"))
    assert (here, other) == ("off", "absent")


#: One name for each way a setting of the service holds a secret, and what the door needs of them.
_SECRETS = ("EVERMATTER_UPLOAD_TOKEN", "HF_TOKEN", "OPENAI_API_KEY", "B2_APPLICATION_KEY",
            "RESTIC_PASSWORD", "AWS_SECRET_ACCESS_KEY", "Evermatter_Mcp_Token", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN",
            "SENTRY_DSN", "EXOMEM_WRITER_LEASE_TOKEN")
_NEEDED = ("EVERMATTER_JWT_SIGNING_KEY", "KB_MCP_JWT_SIGNING_KEY", "EVERMATTER_OAUTH_STORAGE_TOKEN", "GITHUB_CLIENT_SECRET",
           "EVERMATTER_REST_API_KEY", "EVERMATTER_CLOUD_CELL_TOKEN", "EVERMATTER_CLOUD_PROOF_PUBLIC_KEY")


def test_the_engine_and_the_door_get_no_secret_that_they_do_not_need(tmp_path, monkeypatch):
    """Catches a process that reads the vault's text and also holds what opens the owner's other accounts."""
    for name in (*_SECRETS, *_NEEDED, "EVERMATTER_BASE_URL"):
        monkeypatch.setenv(name, "invented")
    engine = read_engine_supervisor.ReadEngineSupervisor(tmp_path / "e.sock", binary=lambda: None, memory_bytes=1)
    found = engine._environment()
    assert "PATH" in found and "invented" not in found.values()

    door = ReadDoorSupervisor(tmp_path, python=lambda: None, command=lambda python: [python],
                              environment=lambda: dict(os.environ), advertise=lambda *_: None, memory_bytes=1)
    found = door._environment()
    assert not set(_SECRETS) & found.keys()
    assert found.keys() >= {*_NEEDED, "EVERMATTER_BASE_URL", "PATH"}
    read_door.forget_secrets()
    assert dict(os.environ) == found


def test_the_door_asks_the_lease_coordinator_for_its_status_only(tmp_path, monkeypatch):
    """Catches a door that takes, renews or gives back the writer's lease, or moves a fence, with the credential it holds."""
    with closing(start_embedded(tmp_path / "leases.sqlite", bearer_token="invented", operator_token=None)) as coordinator:
        client = LeaseCoordinatorClient(LeaseConfig(
            url=coordinator.url, vault_id="main", replica_id="service", token="invented"))
        held = client.acquire()
        given = {"fencing_token": held.fencing_token, "holder_replica_id": "service", "expected_generation": 1,
                 "schema_version": 4, "store_id": str(uuid.uuid4()), "namespace": "invented", "key": "invented"}
        # `anonymous_status_code` sends no credential, and both others read the status.
        reads = {"status", "stated", "anonymous_status_code"}
        calls = {name: call for name, call in inspect.getmembers(client, inspect.ismethod) if not name.startswith("_")}
        assert calls.keys() >= {*reads, "acquire", "renew", "release"}
        with monkeypatch.context() as door:
            door.setattr(read_door, "_dispatcher", lambda *_: None)
            for name in calls.keys() - reads:
                needed = [asked.name for asked in inspect.signature(calls[name]).parameters.values() if asked.default is asked.empty]
                with pytest.raises(RuntimeError, match="nothing but its status"):
                    calls[name](**{asked: given[asked] for asked in needed})
        found = client.status()
    assert (found.holder, found.fencing_token) == ("service", held.fencing_token)


def test_the_engine_of_this_tree_has_the_release_of_the_package():
    """Catches a release whose own door refuses its engine."""
    crate = Path(__file__).resolve().parents[1] / "native/read-engine/pyproject.toml"
    assert tomllib.loads(crate.read_text(encoding="utf-8"))["project"]["version"] == __version__


@pytest.mark.parametrize(("release", "way"), [(__version__, ("served", None)), ("0.1.0", ("fallback", "engine_version"))])
def test_the_door_asks_no_engine_of_another_release(tmp_path, monkeypatch, release, way):
    """Catches an engine that an upgrade left running, whose replies then count for the release that is installed."""
    monkeypatch.chdir(tmp_path)
    path = Path("engine.sock")  # a socket's path must be short
    asked = []

    def answer(server):
        connection, _ = server.accept()
        with connection:
            for reply in ({"status": "ok", "v": 1, "engine": {"version": release, "pid": os.getpid()}},
                          {"status": "served", "reply": {}}):
                try:
                    frame = read_engine_client._receive(connection, time.monotonic() + 30)
                except read_engine_client.EngineFailure:
                    return
                asked.append(frame["op"])
                read_engine_client._send(connection, read_engine_client._encoded({**reply, "id": frame["id"]}))

    monkeypatch.setenv(read_engine_client.SOCKET_ENV, str(path))
    monkeypatch.setattr(read_engine_client, "_client", None)
    monkeypatch.setattr(read_engine_client, "availability", lambda: read_engine_client.Availability(None))
    monkeypatch.setattr(read_door, "in_door", lambda: True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen()
        engine = threading.Thread(target=answer, args=(server,), daemon=True)
        engine.start()
        client = read_engine_client.client()
        client.connect_timeout = 30
        found = client.request("read", {}, principal={}, budget_ms=30_000, guard_reserve_ms=0, store={})
        engine.join(30)
    assert (found.status, found.reason) == way
    assert asked == ["hello", "read"][:1 + found.served]
