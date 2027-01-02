"""One call over two crashes is saved once, and each start of the service tells the truth about it.

The engine is killed at a step of its commit. The call comes again, and the service ends before it can answer. The
service starts, and the call comes a third time. `tests/second_writer_process.py` runs the processes: each save stops in
the engine's own transaction. Python plans a page, and the engine plans a row itself.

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
AIM = ("add_plan_item", {"collection": PLANS[1]["arguments"]["manifest_path"], "why": "An invented aim.",
                         "item": {"title": "Count the kelp"}}, "kelp-plan")
OLDER = ("create_note", {"title": "Mussel method", "type": "insight", "unlinked_reason": "An invented remark stands alone.",
                         "content": "Count them twice.\n\n## Observations\n- [finding] Two counts agree.\n"}, "mussel-method")
CLAIM = ("add_observation", {"note": OLDER[1]["title"], "category": "finding", "kind": "hypothesis", "anchor": "thrice",
                             "text": "Three counts agree better."}, "mussel-claim")
CALLS = {
    "note": NOTE,
    "remark": OBSERVE,
    "recap": ("save_episode", {"subject": "Kelp survey", "summary": TEXT, "worked_on": ["Counted the kelp"]}, "kelp-recap"),
    # Made twice, it adds the text twice.
    "edit": ("edit_note", {"note": cases.TIDE, "action": "replace_text", "old_text": "Tides were logged",
                           "new_text": f"{TEXT} Tides were logged", "why": "An invented addition.",
                           "unlinked_reason": "An invented remark stands alone."}, "kelp-edit"),
    "row": RECORD,
    "plan item": AIM,
    "replaced note": ("supersede_note", {
        "note": OLDER[1]["title"], "title": "Kelp method", "why": "An invented change.",
        "content": f"{TEXT}\n\n## Observations\n- [finding] One count is enough.\n",
        "unlinked_reason": "An invented remark stands alone."}, "kelp-method"),
    # `arrange` adds the id of the row that the call changes.
    "changed row": ("edit_record", {
        "collection": RECORD[1]["collection"], "changes": {"quantity": 5}, "why": "An invented miscount."}, "kelp-miscount"),
    "changed plan item": ("edit_plan_item", {
        "collection": AIM[1]["collection"], "changes": {"due": "2030-05-01"}, "why": "An invented delay."}, "kelp-delay"),
    # The page keeps its bytes.
    "linked claim": ("edit_note", {
        "note": OLDER[1]["title"], "action": "link_observation", "unit": "thrice", "kind": "hypothesis",
        "links": [{"relation": "supports", "page": cases.TIDE}], "why": "An invented link."}, "kelp-link"),
}
#: The calls that make what a call needs in the vault, which holds nothing of its own yet.
BEFORE = {"recap": (EARLIER,), "plan item": (PLANS,), "replaced note": (OLDER,), "changed row": (RECORD,),
          "changed plan item": (PLANS, AIM), "linked claim": (OLDER, CLAIM)}
READS = {"add_record": "query_records", "edit_record": "query_records",
         "add_plan_item": "query_plan_items", "edit_plan_item": "query_plan_items"}
#: The argument with the id of the row that a call changes.
CHANGES = {"edit_record": "record", "edit_plan_item": "plan_item"}
#: The steps of `save/txn.rs`. The core has made the save from ``committed`` on.
PAGE_STEPS = ("journal", "boundary", "before", "after", "pages", "whole", "committed", "advanced")
#: The steps around a save's own statements. The others are the same code for every save, and the first four kinds have them.
OWN_STEPS = ("before", "after", "whole", "committed")
MADE = ("committed", "advanced")
#: The saves that may leave a part of their input out, which only their reply says. The note names a project.
MAY_LEAVE_OUT = ("note", "recap")
CHAINS = pytest.mark.parametrize(("kind", "step"), [
    pytest.param(kind, step, id=f"{kind}-{step}")
    for kind in CALLS for step in (PAGE_STEPS if kind in ("note", "remark", "recap", "edit") else OWN_STEPS)])


def stands(running: Process, kind: str) -> dict[str, int]:
    """How often the store holds what the call of ``kind`` saves. For a row that is the row with its values, and each
    change of the records under the reason of the call. For a page it is the text in every page, and for a replaced note
    each page that names the new note as the one in its place. For a link it is what the history of the links has."""
    tool, arguments, _key = CALLS[kind]
    assert running.ask("settle")
    if kind == "linked claim":
        ((links,),) = running.ask("rows", "SELECT count(*) FROM store_relationship_history")
        return {"links": links}
    if tool in READS:
        values = (arguments.get("item") or arguments["changes"]).items()
        reply = running.ask("call", READS[tool], {"collection": arguments["collection"]})["reply"]
        ((changes,),) = running.ask("rows", "SELECT count(*) FROM txns WHERE why = ?", arguments["why"])
        return {"rows": sum(values <= row.items() for row in reply["rows"]), "changes": changes}
    held = running.ask("rows", "SELECT CAST(body AS TEXT) FROM store_pages WHERE instr(CAST(body AS TEXT), ?)", TEXT)
    found = {"texts": sum(body.count(TEXT) for (body,) in held)}
    if tool == "supersede_note":
        ((found["replaced"],),) = running.ask("rows", "SELECT count(*) FROM store_pages WHERE CAST(body AS TEXT) GLOB ?",
                                              "*\nsuperseded_by:*[[][[]Insights/Kelp method[]][]]*\n---\n*")
    return found


@pytest.fixture(scope="module")
def counted() -> dict[str, dict[str, int]]:
    return {}


@pytest.fixture
def once(template, counted, kind) -> dict[str, int]:  # noqa: F811
    """What `stands` says after the call of ``kind`` was made once, by a service that nothing stopped."""
    if kind not in counted:
        with arranged(template) as (root, url):
            running = serve(root, url)
            try:
                call = arrange(running, kind)
                reply = sent_after_a_start(running, call)
                assert refusal(reply) is None, reply
                counted[kind] = stands(running, kind)
            finally:
                running.child.kill()
                running.child.wait(60)
    assert all(counted[kind].values()), counted[kind]
    return counted[kind]


@pytest.fixture
def core_dies(save_binary, monkeypatch, once) -> None:  # noqa: F811
    """The process that dies is the engine. The commands are on, so that the service asks for the core at each call. None
    runs, as after its process ended, and each save of the service passes it by."""
    monkeypatch.setenv(planned.BINARY, save_binary)
    monkeypatch.setenv("EVERMATTER_SAVE_AUDIT", "on")
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(runtime_resources.READ_ENGINE_MEMORY_ENV, "1")
    for command in save_route.commands():
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")


def arrange(running: Process, kind: str) -> tuple[str, dict[str, Any], str]:
    """Make what the call of ``kind`` needs in the vault. Gives the call as its client sends it each time: a changed row
    is named by the id that it had before the change."""
    tool, arguments, key = CALLS[kind]
    for call in BEFORE.get(kind, ()):
        reply = sent_after_a_start(running, call)
        assert refusal(reply) is None, reply
    if tool in CHANGES:
        arguments = {**arguments, CHANGES[tool]: reply["reply"]["id"]}
    assert not any(stands(running, kind).values())
    return tool, arguments, key


def second_end(step: str) -> str:
    """Where the service ends that has to answer the save: after its own commit, or after it heard from the store that
    the core had made the save."""
    return "settled" if step in MADE else "committed"


def ends_as(kind: str, step: str) -> str:
    """What the service says of a save whose reply died with it. The reply of a save that the core made is in the store."""
    return "reply lost" if kind in MAY_LEAVE_OUT and step not in MADE else "applied"


def held(running: Process, kind: str, token: str) -> tuple[dict[str, int], list[Any]]:
    return stands(running, kind), outcome(running, token)


@CHAINS
def test_a_call_that_comes_three_times_over_two_crashes_is_saved_once(core_dies, service, once, kind, step):  # noqa: F811
    """Catches a service that saves the retry under a token that its claim does not name. It ends before it answers, so
    its next start reads the claim's own token as ``cancelled`` and tells the person that nothing was saved. The third
    call then saves again: the note, the remark or the recap is there twice, or the edit is refused as one that does not
    fit the page any more. A row is there once by its key, with the same false answer, and a change of a row is refused as
    one of an older row, or made twice."""
    running, restarted = service
    call, token = arrange(running, kind), save_protocol.new_token()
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
    # Not in the assert: pytest would ask again for its message, and show the answer to that call.
    reply = sent_after_a_start(running, call)
    assert refusal(reply) in (None, LOST_REPLY), reply
    assert refusal(reply) == LOST_REPLY or reply["reply"]["replayed"], "the third call made the save"
    assert held(running, kind, token) == (once, ["saved"])


@CHAINS
def test_a_queued_save_over_two_crashes_is_made_once(core_dies, service, once, kind, step):  # noqa: F811
    """Catches the same fault in the queue's turns, which send the save again by themselves: a save that the queue makes
    twice, and one that it reports as failed although the store holds it."""
    running, restarted = service
    call, token = arrange(running, kind), save_protocol.new_token()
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
