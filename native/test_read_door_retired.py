"""No read of a real managed service comes from its engine while a collection of the store is retired.

``tests/test_read_door_retired.py`` proves the same with a stand-in for the engine; here the shipped one would answer.
Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_retired.py``.
"""

from __future__ import annotations

import time

import pytest
import retired_collection_vault as shared
from test_read_door_service import handed_back, in_time, store_mode_service
from test_read_engine import built_engine  # noqa: F401

from evermatter import read_door

pytestmark = pytest.mark.timeout(1500, method="signal")

ON = {f"EVERMATTER_READ_DOOR_{command.upper()}": "on" for command in read_door.COMMANDS}
SHADOW = dict.fromkeys(ON, "shadow")


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    """A service whose vault holds both collections in use, read through its door."""
    with store_mode_service(tmp_path_factory.mktemp("door-retired"), built_engine) as found:
        found.running(**ON)
        found.owner = found.token()
        shared.fill(lambda tool, arguments: found.mcp(tool, arguments, found.owner))
        yield found


def asked(service, name: str) -> dict:
    read = shared.READS[name]
    return service.mcp(read.tool, dict(read.arguments), service.owner)


def ends(service, name: str, wanted: str, *, retired: bool) -> None:
    """Wait until the read goes the ``wanted`` way with a reply that treats the collection as ``retired`` or not. The
    indexes that a search and a recall read follow a save a moment later. A read that the engine answers although the
    door must hand it back ends the wait at once."""
    seen: list[tuple[str, bool]] = []

    def reached() -> bool:
        reply, way = in_time(service, lambda: asked(service, name))
        seen.append((way, shared.READS[name].retired(reply)))
        if retired:
            assert way != "served", f"the engine answered {name}: {reply}"
        time.sleep(0.2)
        return "error" not in reply and seen[-1] == (wanted, retired)

    try:
        service.until(reached, 180)
    except AssertionError as error:
        raise AssertionError(f"{name}: {seen[-10:]}") from error


def test_no_read_comes_from_the_engine_between_a_retirement_and_the_restore(service):
    """Catches a retired collection that the engine answers like one in use, for each command and each way to read, and
    a door that stays shut once the collection is back."""
    in_use = {name: "full_list" if name == "list" else "served" for name in shared.READS}
    call = lambda tool, arguments: service.mcp(tool, arguments, service.owner)  # noqa: E731
    for name, way in in_use.items():
        ends(service, name, way, retired=False)
    shared.retire(call)
    for name in shared.READS:
        ends(service, name, "collection_retired", retired=True)
    service.running(**SHADOW)
    for name, read in shared.READS.items():
        found = handed_back(service, "collection_retired", lambda name=name: asked(service, name), read.command)
        assert found["answered"]["count"] == 0, (name, found)
    service.running(**ON)  # a door that comes up while the collection is retired serves after the restore
    ends(service, "rows", "collection_retired", retired=True)
    shared.restore(call)
    for name, way in in_use.items():
        ends(service, name, way, retired=False)
