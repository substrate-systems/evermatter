"""The five saves of a note where a save goes wrong most easily: two sends at once, a silent core, and another writer.

`native/test_save_route.py` holds the same for remarks and more, and `native/test_save_commit_hostile.py` holds what the
engine's transaction does alone. Here each save goes through the shipped manager, ingress, worker and engine.

Run it as the read door's test: ``PYTHONPATH=tests:src:benchmarks pytest -p conftest native/test_note_save_faults.py``.
"""

from __future__ import annotations

import itertools
import os
import signal
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

import pytest
from read_door_service import Service
from test_read_door_service import created
from test_read_engine import built_engine  # noqa: F401
from test_save_route import _made, _until_none_waits, service  # noqa: F401

from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(900)

NUMBERS = itertools.count(1)
ALONE = {"unlinked_reason": "An invented remark stands alone."}
EACH = pytest.mark.parametrize("command", ["add_observation", "create_note", "edit_note", "supersede_note", "save_episode"])
#: How often all pages of the store together hold the words. A second save of the same call leaves them there again.
HELD = """
import json, os
from contextlib import closing
from pathlib import Path
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with library_scope(), closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
    print(json.dumps(sum(bytes(body).decode("utf-8", "replace").count(WORDS)
                         for (body,) in store.execute("SELECT body FROM store_pages"))))
"""


def _page(service: Service) -> str:  # noqa: F811
    return created(service, f"Mooring buoy {next(NUMBERS):04d}", "The invented buoy is green.")["path"]


def _call(service: Service, command: str, page: str) -> tuple[str, dict[str, Any]]:  # noqa: F811
    """Words that no other save has, and the arguments that save them. An edit that is made twice adds them twice.

    A note can be replaced once, so each save that does this gets a page of its own."""
    number = next(NUMBERS)
    words = f"The invented tally stood at {number:04d}."
    if command == "supersede_note":
        return words, {"note": _page(service), "title": f"Mooring order {number:04d}", "type": "insight", **ALONE,
                       "content": f"## Observations\n\n- [finding] {words}\n", "why": "An invented change."}
    return words, {
        "add_observation": {"note": page, "category": "finding", "text": words, **ALONE},
        "create_note": {"title": f"Mooring sheet {number:04d}", "type": "insight", **ALONE,
                        "content": f"## Observations\n\n- [finding] {words}\n"},
        "edit_note": {"note": page, "action": "replace_text", "old_text": "is green.", "new_text": f"is green. {words}",
                      "why": "An invented addition.", **ALONE},
        "save_episode": {"subject": f"Mooring round {number:04d}", "summary": words, "worked_on": ["Counted the moorings"]},
    }[command]


def _sent(service: Service, command: str, arguments: dict[str, Any], key: str) -> dict[str, Any]:  # noqa: F811
    """The answer to the save, sent again under its key while the service says that it is busy."""
    for _ in range(40):
        reply = service.mcp(command, arguments, service.owner, key=key)
        if "error" not in reply or not reply["error"].get("retryable"):
            break
        time.sleep(0.5)
    assert "error" not in reply, (reply, service.tail())
    return reply


def _held(service: Service, words: str) -> int:  # noqa: F811
    return service.run(HELD.replace("WORDS", repr(words)))


def _settled(service: Service) -> None:  # noqa: F811
    """Wait until no save is in the queue, which the service makes with the first save that has to wait."""
    if Path(service.intake).exists():
        _until_none_waits(service)


def _ready(service: Service, command: str) -> tuple[str, int]:  # noqa: F811
    """A page of its own, once the core makes this kind of save on it, and how often the store holds the words of one
    save that nothing disturbed."""
    page = _page(service)
    once: list[int] = []

    def core_saved() -> bool:
        words, arguments = _call(service, command, page)
        before = _made(service, command)["core"]
        _sent(service, command, arguments, words)
        _settled(service)
        once[:] = [_held(service, words)]
        return _made(service, command)["core"] > before

    try:
        service.until(core_saved, 120)
    except AssertionError as error:
        error.add_note(f"The saves of {command} by writer: {dict(_made(service, command))}")
        raise
    assert once[0]
    return page, once[0]


@EACH
def test_calls_with_one_key_that_come_at_once_are_one_save(service: Service, command: str) -> None:  # noqa: F811
    """A client that waits too long sends its save again while the first one still runs. Catches a note, a remark, an edit
    or a recap that is there twice, and a caller who hears of a failure although the save is there."""
    page, once = _ready(service, command)
    made = []
    for _round in range(5):
        words, arguments = _call(service, command, page)
        together, before = threading.Barrier(3), _made(service, command)

        def send(key: str, call: dict[str, Any] = arguments, start: threading.Barrier = together) -> tuple[float, float]:
            start.wait(60)
            began = time.monotonic()
            _sent(service, command, call, key)
            return began, time.monotonic()

        with ThreadPoolExecutor(3) as callers:
            times = list(callers.map(send, [words] * 3))
        _settled(service)
        assert max(began for began, _ended in times) < min(ended for _began, ended in times), "no three calls ran at once"
        assert _held(service, words) == once
        made.append(_made(service, command) - before)
        assert made[-1]["core"] <= 1, made
        if made[-1]["core"]:
            break
    print(f"{command}: {[dict(each) for each in made]}")
    assert made[-1]["core"], "the core made none of these saves"


@EACH
def test_a_save_that_meets_a_silent_core_is_made_once_by_python(service: Service, command: str) -> None:  # noqa: F811
    """Catches a save that waits for a core that says nothing, and one that the core makes too, once it runs on."""
    page, once = _ready(service, command)
    words, arguments = _call(service, command, page)
    engine, before = service.pid("engine"), _made(service, command)
    (service.root / "fault").write_text("slow")
    began = time.monotonic()
    _sent(service, command, arguments, words)
    print(f"{command}: answered after {time.monotonic() - began:.2f} s, {dict(_made(service, command) - before)}")
    with suppress(ProcessLookupError):  # the manager may have replaced it, as one that does not answer
        os.kill(engine, signal.SIGCONT)
    _settled(service)
    now = _made(service, command) - before
    assert (now["core"], sum(now.values())) == (0, 1), now
    _ready(service, command)  # on another page, and by the core that runs on or by the one in its place
    assert _held(service, words) == once


@EACH
def test_a_save_that_meets_another_writer_in_the_store_is_made_once_by_python(service: Service, command: str) -> None:  # noqa: F811
    """Catches a save that fails, is lost or is made twice because another program writes to the store when it comes."""
    page, once = _ready(service, command)
    words, arguments = _call(service, command, page)
    before = _made(service, command)
    path = service.state() / connection.STORE_FILENAME
    with closing(sqlite3.connect(path, isolation_level=None, timeout=30)) as other, ThreadPoolExecutor(1) as caller:
        other.execute("BEGIN IMMEDIATE")
        try:
            waiting = caller.submit(_sent, service, command, arguments, words)
            service.until(lambda: bool(_made(service, command) - before), 60)  # the core gave the save back
        finally:
            other.execute("ROLLBACK")
        waiting.result(120)
    _settled(service)
    now = _made(service, command) - before
    assert now == {"turn_busy": 1}, now
    assert _held(service, words) == once
