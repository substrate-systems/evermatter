"""Many callers at once in the real service, while saves run, an access rule lands and its processes die.

Run it as ``native/test_read_door_service.py`` is run: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_faults.py``.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress

import pytest
from read_door_service import READY_SECONDS, Service
from test_read_door_service import created, in_time, page_of, store_mode_service, suspended
from test_read_engine import built_engine  # noqa: F401

from evermatter import access, kbdir

# By signal: a test that is out of time still stops its service.
pytestmark = pytest.mark.timeout(1500, method="signal")

PAGES_ALONE = {"EVERMATTER_READ_DOOR_READ_MEMORY": "on"}
NAMES = ("Alder", "Birch", "Cedar", "Damson")


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("faults"), built_engine) as found:
        found.running(**PAGES_ALONE)
        found.owner = found.token()
        found.pages = {name: created(found, f"{name} notes", f"Only the {name} page says this #reliability") for name in NAMES}
        yield found


@contextmanager
def meanwhile(*callers: Callable[[], None]) -> Iterator[None]:
    """Each caller asks again and again, all at once, until the block ends. What one of them finds wrong fails the test."""
    over = threading.Event()

    def goes_on(call: Callable[[], None]) -> None:
        while not over.is_set():
            call()

    with ThreadPoolExecutor(len(callers)) as pool:
        running = [pool.submit(goes_on, call) for call in callers]
        try:
            yield
        finally:
            over.set()
        for caller in running:
            caller.result(300)


def body_of(service: Service, page: str) -> str:
    """The body of a page as a caller gets it. The worker can leave it out for a moment while it derives a save."""
    until = time.monotonic() + 60
    while "body" not in (reply := page_of(service, page)):
        assert time.monotonic() < until, reply
    return reply["body"]


def served(service: Service) -> int:
    return service.door()["ingress"]["served"]


def serves(service: Service) -> None:
    """Wait until the door serves a page again."""
    page = service.pages["Alder"]
    service.until(lambda: in_time(service, lambda: page_of(service, page["path"])["body"]) == (page["body"], "served"),
                  READY_SECONDS)


def test_every_caller_gets_their_own_page_while_others_save_and_the_engine_dies(service):
    """Catches a reply that reaches another caller who asks at the same time, a page or an error of an owner's that a
    stranger gets, and a page that a caller reads as it was before their own save."""
    serves(service)
    before, step = served(service), 0
    draft = created(service, "Quince draft", "Step 0 of the quince")["path"]

    def owner(name: str) -> Callable[[], None]:
        page = service.pages[name]

        def asks() -> None:
            assert body_of(service, page["path"]) == page["body"]
        return asks

    def stranger() -> None:
        reply = service.post_mcp("read_page", {"page": service.pages["Alder"]["path"]}, "no-bearer-of-this-service")
        assert reply.status_code == 401 and "page says this" not in reply.text

    def writer() -> None:
        nonlocal step
        saved = service.mcp("edit_note", {
            "note": draft, "action": "replace_text", "old_text": f"Step {step} of", "new_text": f"Step {step + 1} of",
            "why": "The next step", "unlinked_reason": "standalone"}, service.owner)
        step += 1
        assert f"Step {step} of" in body_of(service, draft), saved

    with meanwhile(*map(owner, NAMES), stranger, writer):
        for _death in range(2):
            time.sleep(5)
            with suppress(ProcessLookupError, TypeError):  # between two engines there is none
                os.kill(service.pid("engine"), signal.SIGKILL)
        time.sleep(5)
    assert served(service) > before and step > 1, "control: the door served some of them, and there were saves"
    serves(service)


def test_no_read_that_begins_after_a_rule_shows_the_page_it_closes(service):
    """Catches a door that decides one read by what another one, which began before the rule, leaves in its memory. One read
    at a time never meets that."""
    serves(service)
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    aside = service.root / "rules-aside.yaml"  # outside the vault, which the service watches
    folder = service.pages["Alder"]["path"].removeprefix("Knowledge Base/").rpartition("/")[0]
    seen: list[tuple[float, float, bool]] = []

    def owner(name: str) -> Callable[[], None]:
        def asks() -> None:
            began = time.monotonic()
            reply = service.post_mcp("read_page", {"page": service.pages[name]["path"]}, service.owner)
            seen.append((began, time.monotonic(), f"Only the {name} page says this" in reply.text))
        return asks

    before, closures = served(service), []
    try:
        with meanwhile(*map(owner, NAMES), *map(owner, NAMES)):
            for _rule in range(3):
                time.sleep(3)
                aside.write_text(f"excluded: [{folder!r}]\n", encoding="utf-8")
                os.replace(aside, rules)
                closed = time.monotonic()
                time.sleep(3)
                closures.append((closed, time.monotonic()))
                rules.unlink()
            time.sleep(3)
    finally:
        rules.unlink(missing_ok=True)
    during = [shown for began, ended, shown in seen if any(closed < began and ended < opened for closed, opened in closures)]
    assert during and not any(during), (len(during), sum(during))
    assert served(service) > before and any(shown for *_, shown in seen), "control: the door served the page while it was open"


def test_a_worker_that_dies_while_the_door_waits_leaves_no_caller_waiting(service):
    """Catches a reply that leaves under the lease of a worker that is gone, a caller who waits for ever, and a door that does
    not come back."""
    serves(service)
    page, worker = service.pages["Birch"], service.pid("worker")
    with ThreadPoolExecutor(1) as caller:
        with suspended(service.pid("engine")):
            waiting = caller.submit(service.post_mcp, "read_page", {"page": page["path"]}, service.owner)
            time.sleep(0.3)
            os.kill(worker, signal.SIGKILL)
            reply = waiting.result(120)
    assert "Only the Birch page says this" not in reply.text, "neither of the two could read it"
    service.until(lambda: service.pid("worker") not in (None, worker)
                  and service.get("/health/ready").status_code == 200, READY_SECONDS)
    service.until(lambda: page_of(service, page["path"])["body"] == page["body"], READY_SECONDS)
    serves(service)
