"""One call over two crashes is saved once, and each start of the service tells the truth about it.

The engine is killed at a step of its commit. The call comes again, and the service ends before it can answer. The
service starts, and the call comes a third time. `tests/second_writer_process.py` runs the processes: a page's save
stops in the engine's own transaction, and a row's in Python's, which has the same four points around its outcome.

Run it as ``native/test_save_commit.py``: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_save_chain.py``.
"""

from __future__ import annotations

import time
from contextlib import suppress
from typing import Any

import pytest
from hard_kill import KILLED
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_commit import OBSERVE, save_binary  # noqa: F401
from test_store_save_settling import (  # noqa: F401
    LOST_REPLY,
    NOTE,
    RECORD,
    Process,
    outcome,
    sent_after_a_start,
    service,
    template,
)
from test_store_second_writer import arranged, refusal, serve
from write_conformance import cases, planned

from evermatter import read_engine_client, runtime_resources, save_protocol, save_route

pytestmark = pytest.mark.timeout(600)

TEXT = "Kelp was counted along the breakwater."
#: The first recap of a vault makes its folder and the lines of its index. The stand-in for the engine makes no such plan.
EARLIER = ("save_episode", {"subject": "Mussel survey", "summary": "Mussels were counted.", "worked_on": ["Counted them"]}, "mussels")
PLANS = cases.plans("root")
CALLS = {
    "note": NOTE,
    "remark": OBSERVE,
    "recap": ("save_episode", {"subject": "Kelp survey", "summary": TEXT, "worked_on": ["Counted the kelp"]}, "kelp-recap"),
    # Made twice, it adds the text twice.
    "edit": ("edit_note", {"note": cases.TIDE, "action": "replace_text", "old_text": "Tides were logged",
                           "new_text": f"{TEXT} Tides were logged", "why": "An invented addition.",
                           "unlinked_reason": "An invented remark stands alone."}, "kelp-edit"),
    "row": RECORD,
    "plan item": ("add_plan_item", {"collection": PLANS[1]["arguments"]["manifest_path"], "why": "An invented aim.",
                                    "item": {"title": "Count the kelp"}}, "kelp-plan"),
}
READS = {"add_record": "query_records", "add_plan_item": "query_plan_items"}
#: The steps of `save/txn.rs`, and those of `second_writer_process.end_at`. The core has made the save from ``committed`` on.
PAGE_STEPS = ("journal", "boundary", "before", "after", "pages", "whole", "committed", "advanced")
ROW_STEPS = ("before", "after", "whole", "committed")
MADE = ("committed", "advanced")
#: The saves that may leave a part of their input out, which only their reply says. The note names a project.
MAY_LEAVE_OUT = ("note", "recap")
CHAINS = pytest.mark.parametrize(("kind", "step"), [
    pytest.param(kind, step, id=f"{kind}-{step}")
    for kind, call in CALLS.items() for step in (ROW_STEPS if call[0] in READS else PAGE_STEPS)])


def times(running: Process, kind: str) -> int:
    """How often the store holds what the call of ``kind`` saves: its text in every page, or its row."""
    tool, arguments, _key = CALLS[kind]
    assert running.ask("settle")
    if tool in READS:
        reply = running.ask("call", READS[tool], {"collection": arguments["collection"]})["reply"]
        return str(reply).count(repr(next(iter(arguments["item"].values()))))
    held = running.ask("rows", "SELECT CAST(body AS TEXT) FROM store_pages WHERE instr(CAST(body AS TEXT), ?)", TEXT)
    return sum(body.count(TEXT) for (body,) in held)


@pytest.fixture(scope="module")
def counted() -> dict[str, int]:
    return {}


@pytest.fixture
def once(template, counted, kind) -> int:  # noqa: F811
    """What `times` says after the call of ``kind`` was made once, by a service that nothing stopped."""
    if kind not in counted:
        with arranged(template) as (root, url):
            running = serve(root, url)
            try:
                arrange(running, kind)
                reply = sent_after_a_start(running, CALLS[kind])
                assert refusal(reply) is None, reply
                counted[kind] = times(running, kind)
            finally:
                running.child.kill()
                running.child.wait(60)
    assert counted[kind]
    return counted[kind]


@pytest.fixture
def core_dies(request, monkeypatch, once, kind) -> None:
    """The process that dies is the engine for a page. The commands are on, so that the service asks for the core at
    each call. None runs, as after its process ended, and each save of the service passes it by."""
    monkeypatch.delenv(planned.BINARY, raising=False)
    if CALLS[kind][0] not in READS:
        monkeypatch.setenv(planned.BINARY, request.getfixturevalue("save_binary"))
    monkeypatch.setenv("EVERMATTER_SAVE_AUDIT", "on")
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(runtime_resources.READ_ENGINE_MEMORY_ENV, "1")
    for command in save_route.commands():
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")


def arrange(running: Process, kind: str) -> None:
    """What the call of ``kind`` needs in the vault, which holds nothing of its own yet."""
    for call in {"plan item": (PLANS,), "recap": (EARLIER,)}.get(kind, ()):
        reply = sent_after_a_start(running, call)
        assert refusal(reply) is None, reply
    assert times(running, kind) == 0


def second_end(step: str) -> str:
    """Where the service ends that has to answer the save: after its own commit, or after it heard from the store that
    the core had made the save."""
    return "settled" if step in MADE else "committed"


def ends_as(kind: str, step: str) -> str:
    """What the service says of a save whose reply died with it. The reply of a save that the core made is in the store."""
    return "reply lost" if kind in MAY_LEAVE_OUT and step not in MADE else "applied"


def held(running: Process, kind: str, token: str) -> tuple[int, list[Any]]:
    return times(running, kind), outcome(running, token)


@CHAINS
def test_a_call_that_comes_three_times_over_two_crashes_is_saved_once(core_dies, service, once, kind, step):  # noqa: F811
    """Catches a service that saves the retry under a token that its claim does not name. It ends before it answers, so
    its next start reads the claim's own token as ``cancelled`` and tells the person that nothing was saved. The third
    call then saves again: the note, the remark or the recap is there twice, or the edit is refused as one that does not
    fit the page any more. A row is there once by its key, with the same false answer."""
    running, restarted = service
    call, token = CALLS[kind], save_protocol.new_token()
    arrange(running, kind)
    assert running.ask("core", step, token, None, *call) == {"died": KILLED}
    assert outcome(running, token) == (["saved"] if step in MADE else [])
    assert running.ask("end at", second_end(step))
    with pytest.raises(AssertionError):
        running.ask("call", *call)
    running = restarted()
    # The start ends the claim of the process that died, and keeps for the person what it found. It also closes a save of the
    # set-up that it finds in the store.
    told, ends = {"applied", ends_as(kind, step)}, time.monotonic() + 120
    while not set(running.ask("states")) <= told and time.monotonic() < ends:
        time.sleep(0.5)
    assert set(running.ask("states")) <= told
    assert refusal(reply := running.ask("call", *call)) in (None, LOST_REPLY), reply
    assert refusal(reply) == LOST_REPLY or reply["reply"]["replayed"], "the third call made the save"
    assert held(running, kind, token) == (once, ["saved"])


@CHAINS
def test_a_queued_save_over_two_crashes_is_made_once(core_dies, service, once, kind, step):  # noqa: F811
    """Catches the same fault in the queue's turns, which send the save again by themselves: a save that the queue makes
    twice, and one that it reports as failed although the store holds it."""
    running, restarted = service
    call, token = CALLS[kind], save_protocol.new_token()
    arrange(running, kind)
    earlier = running.ask("states")  # a slow machine may queue a save that builds the vault
    assert running.ask("queue", *call)["reply"].get("state") == "queued"
    assert running.ask("turn", step, token, None, *call) == {"died": KILLED}
    assert running.ask("end at", second_end(step))
    with suppress(AssertionError):  # the service may end before it can say that the queue goes on
        running.ask("drain")
    running = restarted()
    assert running.ask("drain")
    ends = time.monotonic() + 120
    while {"queued", "applying"} & set(running.ask("states")) and time.monotonic() < ends:
        time.sleep(0.5)
    assert held(running, kind, token) == (once, ["saved"])
    *before, last = running.ask("states")
    assert last == ends_as(kind, step)
    # The start also closes a save of the set-up that it finds in the store.
    assert all(now in (was, "applied") for was, now in zip(earlier, before, strict=True)), (earlier, before)
    if kind == "recap":
        assert running.ask("rows", "SELECT 1 FROM store_pages WHERE instr(CAST(body AS TEXT), ?)", EARLIER[1]["subject"])
    assert refusal(running.ask("call", *call)) in (None, LOST_REPLY)
    assert held(running, kind, token) == (once, ["saved"])
