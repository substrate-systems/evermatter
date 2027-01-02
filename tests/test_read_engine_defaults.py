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


@pytest.mark.parametrize(("limits", "expected"), [
    pytest.param({}, 16, id="no limit"),
    pytest.param({"memory.max": "max", "user/memory.high": "max", "user/service/memory.max": "max"}, 16, id="max is no limit"),
    pytest.param({"user/service/memory.max": 6, "user/service/memory.high": 4}, 4, id="its own group"),
    pytest.param({"user/service/memory.max": 6, "user/memory.high": 5}, 5, id="a group above it"),
    pytest.param({"memory.max": 3, "user/service/memory.high": "max"}, 3, id="the root"),
    pytest.param({"user/service/memory.max": 32}, 16, id="above the computer"),
    pytest.param({"user/service/memory.max": "unreadable", "user/memory.max": 5}, 5, id="one that says nothing"),
    pytest.param({"user/other/memory.max": 2}, 16, id="another group"),
])
def test_the_memory_of_the_service_is_its_lowest_limit(monkeypatch, tmp_path, limits, expected):
    """Catches an engine that starts in a service which may use less memory than its computer has."""
    for name, value in limits.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{value << 30 if isinstance(value, int) else value}\n")
    (tmp_path / "cgroup").write_text("1:name=other:/user/other\n0::/user/service\n")
    monkeypatch.setattr(runtime_resources, "_PROC_CGROUP", tmp_path / "cgroup")
    monkeypatch.setattr(runtime_resources, "_CGROUP_ROOT", tmp_path)
    computer = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": (16 << 30) // 4096}
    monkeypatch.setattr(read_engine_defaults.os, "sysconf", computer.__getitem__)
    assert read_engine_defaults._memory() == expected << 30


@pytest.mark.parametrize("groups", [None, "", "1:memory:/user/service\n", "0::/../elsewhere\n"])
def test_a_host_that_names_no_control_group_changes_nothing(monkeypatch, tmp_path, groups):
    """Catches a missing or an older record of the groups that counts as no memory."""
    if groups is not None:
        (tmp_path / "cgroup").write_text(groups)
    monkeypatch.setattr(runtime_resources, "_PROC_CGROUP", tmp_path / "cgroup")
    monkeypatch.setattr(runtime_resources, "_CGROUP_ROOT", tmp_path / "groups")
    assert read_engine_defaults._limits() == []
