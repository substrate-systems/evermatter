"""When a service answers reads from the engine although its owner has set nothing."""

from __future__ import annotations

import sys

import pytest

from evermatter import read_door, read_engine_client, read_engine_defaults, runtime_resources


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(read_engine_defaults, "_memory", lambda: read_engine_defaults.LEAST_MEMORY_BYTES)
    for name in (*read_engine_defaults.DEFAULTS, "EVERMATTER_CLOUD_CELL", "EVERMATTER_HOSTED_CELL"):
        # Set first, so that the end of the test also takes away what the service adds.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return monkeypatch


def test_a_local_service_reads_with_the_engine_when_nothing_is_set(service):
    """Catches a default that the engine, the door or the memory policy does not take."""
    assert read_engine_defaults.apply() is True
    assert read_engine_client.permission().state is None
    assert read_door.commands_in("on") == ("read_memory", "record_memory")
    assert runtime_resources.resolve_policy().read_engine_memory_bytes == 512 << 20


@pytest.mark.parametrize("name", read_engine_defaults.DEFAULTS)
def test_an_owner_who_has_set_one_of_them_has_decided(service, name):
    """Catches an engine that starts although its owner switched it off, or a command that was only to be compared."""
    service.setenv(name, "off")
    assert read_engine_defaults.apply() is False
    assert read_door.commands_in("on", "shadow") == ()


@pytest.mark.parametrize("case", ["a small computer", "a cloud cell", "a hosted cell", "no build"])
def test_no_engine_starts_where_it_has_no_place(service, case):
    """Catches a small computer that runs out of memory, and a cloud service that changes without a decision of its own."""
    if case == "a small computer":
        service.setattr(read_engine_defaults, "_memory", lambda: read_engine_defaults.LEAST_MEMORY_BYTES - 1)
    elif case == "no build":
        service.setattr(sys, "platform", "darwin")
    else:
        service.setenv("EVERMATTER_CLOUD_CELL" if case == "a cloud cell" else "EVERMATTER_HOSTED_CELL", "1")
    assert read_engine_defaults.apply() is False
    assert read_engine_client.switch() == "off"
