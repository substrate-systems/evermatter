"""The vault map through the read door of a real managed service.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_map.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import test_read_door_service as pages
from read_door_service import result_of
from test_read_door_service import compared, in_time, store_mode_service
from test_read_page_parity import built_engine, release, runtime_dir  # noqa: F401
from test_recall_map_parity import MAP, place_of, products

pytestmark = pytest.mark.timeout(1500, method="signal")


@pytest.fixture(scope="module", params=["nested", "root"])
def service(request, tmp_path_factory, built_engine):  # noqa: F811
    """A service whose map has two parts."""
    with store_mode_service(tmp_path_factory.mktemp("door-map"), built_engine, request.param) as found:
        found.base = "Knowledge Base/" if request.param == "nested" else ""
        found.running(**pages.SHADOW)
        found.owner = found.token()
        pages.created(found, "Retry policy", "Keep retries bounded #reliability")
        for path, text in products(45, found.base).items():
            file = found.root / "vault" / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
        whole = lambda: len(said := parts(found)) > 1 and "Lamp 44" in str(said)  # noqa: E731
        found.until(whole, 240)
        yield found


def ask(service, more: str | None = None):
    arguments = {"page": MAP} | ({"more": more} if more else {})
    return lambda: service.post_mcp("read_page", arguments, service.owner)


def parts(service) -> list[dict]:
    """Every part of the map, from whichever process answers."""
    found = [result_of(ask(service)())["structuredContent"]]
    while token := found[-1].get("continuation"):
        found.append(result_of(ask(service, token)())["structuredContent"])
    return found


def released(service) -> list:
    """What each receipt says of what was released, in either layout."""
    logs = sorted((service.root / "vault" / service.base / "_Governance/events").glob("*/*.jsonl"))
    said = [json.loads(line).get("outcomes") for log in logs for line in log.read_text(encoding="utf-8").splitlines()]
    return [outcomes for outcomes in said if outcomes]


def timeless(reply: dict) -> dict:
    """A reply without the time of its token and the signature that covers the time."""
    token = reply["continuation"]
    return {**reply, "continuation": token and {**place_of(token), "minted": None}}


def test_the_map_through_the_door_is_the_workers(service):
    """Catches a map without its items, one that leaves other receipts, and a token of one process that the other one
    does not take."""
    service.running()
    service.until(lambda: len(parts(service)) > 1, 120)
    receipts = len(released(service))
    by_the_worker = parts(service)
    left = released(service)[receipts:]

    service.running(**pages.ON)
    in_time(service, ask(service))
    receipts = len(released(service))
    first, way = in_time(service, ask(service))
    assert way == "served", way
    by_the_door = [result_of(first)["structuredContent"]]
    # The worker made the token of the second part.
    second, way = in_time(service, ask(service, by_the_worker[0]["continuation"]))
    assert way == "served", way
    by_the_door.append(result_of(second)["structuredContent"])
    assert [*map(timeless, by_the_door)] == [*map(timeless, by_the_worker)]
    assert len(by_the_door) == 2 and "Lamp 44" in str(by_the_door)
    assert released(service)[receipts:] == left, "the door leaves the receipts that the worker leaves"

    refused, way = in_time(service, ask(service, "00.00"))
    assert way == "token_invalid" and "INVALID_CONTINUATION" in refused.text

    service.running()
    onward = ask(service, by_the_door[0]["continuation"])
    service.until(lambda: "items" in onward().text and "error" not in result_of(onward())["structuredContent"], 60)
    assert timeless(result_of(onward())["structuredContent"]) == timeless(by_the_worker[1])


def test_a_shadowed_map_is_the_workers_whenever_its_token_was_made(service):
    """Catches a map that the shadow calls different because two processes made the next token at two moments."""
    service.running(**pages.SHADOW)
    token = parts(service)[0]["continuation"]
    before = service.shadow().get("differs", {}).get("count", 0)
    for more in (None, None, token):
        found = compared(service, "read_memory", ask(service, more), "same", "differs")
    assert found["differs"]["count"] == before, json.dumps(found)
    service.fault({"continuation": token[:-1] + ("0" if token[-1] != "0" else "1")})
    try:
        found = compared(service, "read_memory", ask(service), "differs")
    finally:
        service.fault(None)
    assert found["differs"]["count"] > before, "control: a token of another time than the read's counts"


def closing(service, path: str) -> dict[Path, Path]:
    """A rule that closes one page to its owner: the place of each of its folders, and where that is until then."""
    governance, aside = service.root / "vault" / service.base / "_Governance", service.root / "aside"
    governance.mkdir(exist_ok=True)
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    for kind, text in (
            ("scopes", f'id: {scope}\nname: Closed\npaths: ["{path}"]\n'),
            ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: owner\nceiling: 0\n')):
        (aside / kind).mkdir(parents=True, exist_ok=True)
        (aside / kind / "closed.yaml").write_text("governance_version: 1\n" + text, encoding="utf-8")
    return {governance / kind: aside / kind for kind in ("scopes", "rules")}


def test_a_page_that_may_not_leave_is_on_no_map_of_the_door(service):
    """Catches a map that names a page whose release nobody decided."""
    service.running(**pages.ON)
    assert in_time(service, ask(service))[1] == "served"
    for _attempt in range(20):
        # The rule comes into place once the engine has answered this very read.
        with service.meanwhile(closing(service, "Products/Lamp 8.md")):
            reply, way = service.through(ask(service))
        if way not in (*pages.BUSY, "resting", "governance"):
            break
        pages.wake(service)
        time.sleep(0.2)
    assert way == "withheld", (way, reply.text[:300])
    service.fault({"items": [{"ref": "evermatter://memory/none", "kind": "anchor", "title": "Lamp", "path": "Knowledge Base/x.md"}]})
    try:
        reply, way = in_time(service, ask(service))
    finally:
        service.fault(None)
    assert way == "unrecorded" and "Lamp 44" in str(parts(service)), (way, reply.text[:300])
    assert in_time(service, ask(service))[1] == "served"
