"""The read engine starts only when a release ships it, its switch is on and the resource policy grants it memory.

``native/test_read_engine.py`` runs the built engine; these checks need no engine, since nothing may start.
"""

from __future__ import annotations

import os

import pytest

from evermatter import read_engine_client, read_engine_supervisor, runtime_resources

pytestmark = pytest.mark.skipif(os.name != "posix", reason="no engine runs on this platform")

GRANT_ENV = runtime_resources.READ_ENGINE_MEMORY_ENV


@pytest.fixture
def release(tmp_path) -> str:
    """A release that ships an engine. Running it fails loudly: none of these checks may start it."""
    scripts = tmp_path / "release" / "bin"
    scripts.mkdir(parents=True)
    engine = scripts / read_engine_client.BINARY_NAME
    engine.write_text(f"#!/bin/sh\ntouch {tmp_path / 'started'}\nexit 99\n")
    engine.chmod(0o755)
    return str(scripts / "python")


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
    assert read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, python=lambda: release) is None
    assert not (tmp_path / "started").exists()
    assert not (tmp_path / read_engine_client.SOCKET_NAME).exists()
    assert read_engine_supervisor.unsupervised_status(release)["summary"] == f"engine off: {reason}"


def test_a_granted_engine_gets_its_memory_from_the_resource_policy(tmp_path, release, monkeypatch):
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "shadow")
    monkeypatch.setenv(GRANT_ENV, "256")
    supervisor = read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, python=lambda: release)
    assert supervisor is not None and supervisor.memory_bytes == 256 << 20
    assert supervisor.pid is None and not (tmp_path / "started").exists()
    policy = runtime_resources.status()
    assert (policy["read_engine_memory_bytes"], policy["read_engine_memory_source"]) == (256 << 20, "env")


def test_a_release_without_the_engine_reports_it_absent(tmp_path, monkeypatch):
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(GRANT_ENV, "256")
    pure = str(tmp_path / "pure" / "bin" / "python")
    assert read_engine_supervisor.ReadEngineSupervisor.for_service(tmp_path, python=lambda: pure) is None
    assert read_engine_supervisor.unsupervised_status(pure)["summary"] == "engine absent: not_installed"
