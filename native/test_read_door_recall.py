"""Recall through the read door: a real managed service, and the engine's own answer to what the door never asks it.

Run it as the page-read parity test: ``PYTHONPATH=tests pytest -p conftest native/test_read_door_recall.py``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import signal
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
import test_read_door_service as pages
from read_door_service import READY_SECONDS, result_of
from test_agenda import dated_plan
from test_collection_store_writer import manifest_path
from test_read_door_service import compared, handed_back, store_mode_service
from test_recall_parity import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    engine_recall,
    places,
    release,
    runtime_dir,
    vault_root,
)

from evermatter import (
    access,
    kbdir,
    read_door_recall,
    read_door_state,
    read_engine_client,
    recall_summary,
    reply_volatile,
    served_context,
)
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.read_door_shadow import TOLD_ONCE

pytestmark = pytest.mark.timeout(1500, method="signal")

COMMAND = "activate_context"
SETTING = "EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT"
SHADOW, ON = {SETTING: "shadow"}, {SETTING: "on"}
PERSON = "Orrin Vale"
#: How old the door's copy of what the worker counts can be (design D10), and a moment more.
BEHIND_SECONDS = 4


def filled(service) -> None:
    """Two linked notes, and a person whom one of them names."""
    service.owner = service.token()
    service.mcp("manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": "person", "name": PERSON, "summary": "An invented rigger."}}, service.owner)
    service.page = pages.created(service, "Retry policy", "Keep retries bounded #reliability")
    service.linked = pages.created(service, "Backoff policy", f"[[{PERSON}]] caps the wait as in [[Retry policy]] #reliability")


def little_room(service) -> int:
    """The least room, in steps of 500 characters, that the worker does not refuse for a recall that it cuts."""
    for room in range(1000, 6000, 500):
        response = recall(service, f"What do I know about {PERSON}?", max_chars=room)()
        if "RECALL_NEEDS_ROOM" not in response.text:
            assert result_of(response)["structuredContent"].get("omitted"), response.text
            return room
    raise AssertionError("no recall of this vault fits")


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("door-recall"), built_engine) as found:
        found.running(**SHADOW)
        filled(found)
        # The core answers from older rows too, and both processes say so alike. A reply that a later one is held
        # against has to be of the rows that stay.
        about = recall(found, f"What do I know about {PERSON}?", response_detail="full")
        found.until(lambda: not recall_summary.expand(result_of(about())["structuredContent"])["map"]["stale"], 180)
        found.little = little_room(found)
        yield found


def recall(service, turn: str, *, stranger: bool = False, connection: str | None = None, **more):
    """A call that recalls as the owner does, or as nobody that the vault knows. The calls of one ``connection`` are one
    conversation to the server, and without it each is its own."""
    token = service.token(local=False) if stranger else service.owner
    headers = {"mcp-session-id": connection} if connection else {}
    return lambda: service.post_mcp("recall_context", {"turn": turn, **more}, token, local=not stranger, **headers)


def packet(response) -> dict:
    """What a recall says, without what two calls of one process differ in, or what a caller is told once."""
    reply = reply_volatile.normalise({"reply": result_of(response)["structuredContent"]})["reply"]
    return {name: value for name, value in reply.items() if name not in TOLD_ONCE}


def served(service, call) -> dict:
    """The packet of ``call`` once the door serves it: a new engine still reads its indexes, and now and then the
    worker has something to tell."""
    ways: list[str] = []

    def through() -> bool:
        replies.append(None)
        replies[-1], way = service.through(call)
        ways.append(way)
        if way == "episode_due":
            # A reply that is cut to its size leaves the advice out, and it stays due until a whole one brings it.
            service.through(recall(service, "gannet"))
        return way == "served"

    replies: list = []
    try:
        service.until(through, 120)
    except AssertionError as error:
        raise AssertionError(f"not served: {ways[-10:]}") from error
    return packet(replies[-1])


def recalls(service) -> dict:
    """The recalls that the engine answers, and each that goes to the worker by the reason."""
    return {
        "a person": ("served", recall(service, f"What do I know about {PERSON}?")),
        "a page": ("served", recall(service, "What is our retry policy?")),
        "nothing": ("served", recall(service, "gannet")),
        "every detail": ("served", recall(service, f"What do I know about {PERSON}?", response_detail="full")),
        "little room": ("served", recall(service, f"What do I know about {PERSON}?", max_chars=service.little)),
        "a conversation": ("served", recall(service, "And the backoff?", session="one", conversation={
            "focus": "retries", "refs": [service.page["id"]]})),
        "a new subject": ("served", recall(service, "What is our retry policy?", trigger="task_refresh")),
        "an anchor": ("args_unported", recall(service, "And the wait?", anchor=service.page["id"])),
        "a stranger": ("not_owner", recall(service, "What is our retry policy?", stranger=True)),
    }


def rows_left(service) -> int:
    """How many recalls left the row that says what they showed."""
    with closing(sqlite3.connect(f"file:{service.state() / served_context.SIDECAR_NAME}?mode=ro", uri=True)) as sidecar:
        return sidecar.execute("SELECT count(*) FROM served_context").fetchone()[0]


def test_a_recall_is_the_workers_reply_in_the_shadow_and_through_the_door(service):
    """Catches a part of a packet that only one of the two processes gives, a recall of the door that leaves no row of what
    it showed, a copy that leaves one too, and a status that says a recall was compared when the engine never saw it."""
    service.running(**SHADOW)
    by_the_worker = {}
    for name, (way, call) in recalls(service).items():
        if way == "served":
            found = compared(service, COMMAND, call, "same", "differs")
            print("== shadow", name, json.dumps(found))
            assert found.get("differs", {}).get("count", 0) == 0, (name, found)
            by_the_worker[name] = packet(call())
        elif way != "not_owner":
            handed_back(service, way, call, COMMAND)
    found = service.shadow(COMMAND)
    assert found["not_an_owners_read"].get("not_owner", 0) == 0 and found["only_the_door_kept_back"] == 0, found
    asked = []

    def page():
        asked.append(True)
        return recalls(service)["a page"][1]()

    left = rows_left(service)
    compared(service, COMMAND, page, "same")
    assert rows_left(service) == left + len(asked), "a recall leaves one row, and its copy none"
    assert service.door()["ingress"]["served"] == 0

    service.running(**ON)
    for name, (way, call) in recalls(service).items():
        if way == "served":
            assert served(service, call) == by_the_worker[name], name
        else:
            assert pages.in_time(service, call)[1] == way, name
    found = compared(service, COMMAND, recalls(service)["a page"][1], "same", "differs")["this_release"]
    assert found["sampled"] >= 1 and found["differs"]["count"] == 0, ("a served recall and the worker's own", found)
    time.sleep(1)  # the rows of the recalls before this one
    asked.clear()
    left = rows_left(service)
    served(service, page)
    # The door leaves its row to the worker, which writes it after the reply.
    service.until(lambda: rows_left(service) == left + len(asked), 30)


def saved(service, tool: str, arguments: dict) -> dict:
    """The reply of a save once it is done. A new collection, or a busy worker, refuses it for a while."""
    replies: list[dict] = []

    def done() -> bool:
        replies.append(service.mcp(tool, arguments, service.owner))
        return "error" not in replies[-1]

    service.until(done, 120)
    return replies[-1]


def test_what_is_due_since_a_moment_is_in_the_recall_right_after(service):
    """Catches a door that answers from a list of due pages that is older than the page, and says nothing of it, and one
    that reads the plans as they were."""
    service.running(**ON)
    work, today = manifest_path("planning"), dt.datetime.now(dt.UTC).date()
    saved(service, "manage_memory", {"operation": "plans.create", "arguments": {
        "manifest_path": work, "why": "Track the work",
        "manifest_text": dated_plan().replace("strategy: markdown-items", "strategy: sqlite")}})
    due_today = recall(service, "What is due today?")
    assert "Sweep the bench" not in str(served(service, due_today))
    saved(service, "add_plan_item", {"collection": work, "why": "An invented day", "item": {
        "title": "Sweep the bench", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week",
        "window_start": str(today - dt.timedelta(days=1)), "window_end": str(today + dt.timedelta(days=1))}})
    assert "Sweep the bench" in due_today().text
    assert "Sweep the bench" in str(served(service, due_today))

    about = recall(service, f"What do I know about {PERSON}?", response_detail="full")
    assert "relevant_due_refs" not in served(service, about)
    service.mcp("create_note", {
        "title": "Mast rope", "type": "insight", "unlinked_reason": "standalone",
        "content": f"# Mast rope\n\nSee [[{PERSON}]].\n\n## Prediction\n\n- id: p1\n- check_by: 2025-06-01\n\nThe rope holds.\n"},
        service.owner)

    def named() -> bool:
        reply, way = service.through(about)
        whole = recall_summary.expand(result_of(reply)["structuredContent"])
        told = bool(whole.get("relevant_due_refs"))
        assert told or way != "served" or whole["map"]["stale"], "the door knows of the page and not of what is due on it"
        return told and way == "served"

    service.until(named, 180)


def test_a_folder_that_the_owner_closes_leaves_the_recall_at_once(service):
    """Catches a lead that the door sends on from an index that knows no access rule."""
    service.running(**ON)
    ask = recall(service, "What is our retry policy?")
    assert service.page["path"] in str(served(service, ask)) or "Retry policy" in str(served(service, ask))
    folder = service.page["path"].removeprefix("Knowledge Base/").rpartition("/")[0]
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{folder!r}]\n", encoding="utf-8")
    try:
        closed, way = pages.in_time(service, ask)
        assert way != "served" and "Keep retries bounded" not in closed.text
    finally:
        rules.unlink()
    served(service, ask)


def test_the_title_of_a_closed_page_does_not_leave_in_the_reason_of_a_link(service):
    """Catches a title that only the reason of another page's link shows. The lead and the page that it links to are open.
    That page's text names the closed one by its file name, and the recall would show the title.

    The access file closes a page before the door decides, because the engine then answers no recall at all. So this page
    is closed for the door's decision alone as well: it must find the page among those that the engine recorded."""
    service.running(**ON)
    title = "Who splices the wire?"
    closed_page = pages.created(service, title, "Ask at the loft #rigging")["path"].removesuffix(".md")
    assert not closed_page.endswith(title), "control: the file name leaves out what the title has"
    linked = pages.created(service, "Slack water table", f"Read beside [[{closed_page}]] #rigging")["path"].removesuffix(".md")
    pages.created(service, "Forestay tension", f"Set it on a cold morning #rigging\n\n[[{linked}]]")
    ask = recall(service, "What do we know about the forestay tension?")
    shown = places(served(service, ask), title)
    assert shown and all(place.endswith(".why") for place in shown), shown
    service.closed([f"{closed_page}.md"])
    try:
        _, way = pages.in_time(service, ask)
        assert way == "withheld"
    finally:
        service.closed(None)
    served(service, ask)
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{closed_page.removeprefix('Knowledge Base/') + '.md'!r}]\n", encoding="utf-8")
    try:
        closed, way = pages.in_time(service, ask)
        assert way != "served" and "Forestay tension" in closed.text and title not in closed.text
    finally:
        rules.unlink()
    pages.followed(service, rules)
    served(service, ask)


def test_every_recall_is_the_workers_while_the_access_file_has_a_fault(service):
    """Catches a recall without the warning that the owner gets on each reply then. Only the worker adds it. And a door that
    hands every recall back for good once the file had a fault."""
    service.running(**ON)
    calls = {name: call for name, (way, call) in recalls(service).items() if way == "served"}
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    for call in calls.values():
        served(service, call)
    try:
        for fault in ("mine: 1", ": ["):  # a line that is no rule, and no YAML at all; neither closes a folder
            rules.write_text(f"{fault}\n", encoding="utf-8")
            for name, call in calls.items():
                reply, way = pages.in_time(service, call)
                assert way != "served" and "access_warning" in reply.text, (fault, name, way)
    finally:
        rules.unlink()
    for call in calls.values():
        served(service, call)


#: A recall of each step, or two at the same moment, and what its callers are told once. A vault in store mode tells no
#: upkeep item: the upkeep worker waits for the watcher's file signatures, which such a vault does not have.
STORY = {
    "the first two recalls": [],
    "the next one": [],
    "two after a new relation": ["vocabulary_delta"],
    "one while the door starts again": [],
    "one after a save": [],
    "two, of which the first is the eighth": ["episode_due"],
    "the one after the advice": [],
    "two of a new worker": [],
    "the last one": [],
}
#: Beside a door the worker keeps what it told in a file that outlives it. Alone it forgets, and tells it once more.
ALONE = {**STORY, "two of a new worker": ["vocabulary_delta"]}
HEARD = """
import json
from pathlib import Path
from evermatter import read_engine_recall_day
from evermatter.governance.principal import library_scope, owner_principal, request_scope
with request_scope(owner_principal(surface="mcp")), library_scope():
    now = read_engine_recall_day.PARTS["vocabulary_delta"](Path({root!r}), {{"session": "one"}})
print(json.dumps([json.loads(one["entry"])["key"] for one in now["added"]]))
"""


def played(service, *, door: bool) -> dict[str, list[str]]:
    """What the callers of one session are told once, step by step. Each step waits until the door's copy is no longer
    behind, since an advice that comes one recall later would be right too."""
    root, told = str(service.root / "vault"), {}
    steps = iter(STORY)
    ask = recall(service, "What is our retry policy?", connection="story", session="one", response_detail="full")

    def followed() -> bool:
        """Whether the worker's indexes are at the vault's state. A recall at the REST door has no caller to count."""
        return service.post_rest("activate_context", {"turn": "gannet"}).json()["data"]["map"]["stale"] is False

    def ask_at_once(count: int = 1, *, wait: bool = True) -> None:
        if wait:
            service.until(followed, 120)
        time.sleep(BEHIND_SECONDS)
        with ThreadPoolExecutor(count) as callers:
            replies = [result_of(one.result())["structuredContent"] for one in [callers.submit(ask) for _ in range(count)]]
        told[next(steps)] = sorted(
            part for reply in replies for part in TOLD_ONCE if part in reply or part in reply.get("diagnostics", {}))

    warm = recall(service, "What is our retry policy?", session="another")
    served(service, warm) if door else warm()
    # A saved recap starts the count of a caller's recalls again.
    saved(service, "save_episode", {"summary": "An invented recap.", "subject": "Retry policy", "worked_on": ["The cap"]})
    ask_at_once(2)
    ask_at_once()
    held = service.mcp("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "relations"}}, service.owner)
    saved(service, "manage_memory", {"operation": "schema.save", "arguments": {
        "subject": "relations", "why": "Invented", "expected_hash": held["content_hash"],
        "proposal": {"upsert": {"vault.moors": {"parent": "relates_to", "description": "Ties up at the quay."}}}}})
    service.until(lambda: "vault.moors" in service.run(HEARD.format(root=root)), 120)
    ask_at_once(2)
    if door:
        os.kill(service.pid("door"), signal.SIGKILL)
    ask_at_once(wait=False)
    if door:
        service.wait_for_door()
    pages.created(service, "Wait owner", "The pilot sets the wait #reliability")
    ask_at_once()
    ask_at_once(2)
    ask_at_once()

    worker = service.pid("worker")
    os.kill(worker, signal.SIGKILL)
    service.until(lambda: service.pid("worker") not in (None, worker)
                  and service.get("/health/ready").status_code == 200, READY_SECONDS)
    ask_at_once(2)
    ask_at_once()
    return told


def test_a_session_is_told_each_thing_once_with_and_without_the_door(tmp_path_factory, built_engine):  # noqa: F811
    """Catches a new vocabulary entry or an advice to save that comes twice, or never, because one process answers a recall
    that the other one counts: at the same moment, after a save, after either starts again."""
    stories, answered = {}, 0
    for door in (False, True):
        with store_mode_service(tmp_path_factory.mktemp(f"told-{door}"), built_engine) as found:
            found.running(EVERMATTER_SURFACE="claude-ai", **(ON if door else {}))
            filled(found)
            stories[door] = played(found, door=door)
            if door:
                answered = found.door()["ingress"]["served"]
                print("== ingress", json.dumps(found.door()["ingress"]))
    assert stories[False] == ALONE, "control: the worker alone"
    assert stories[True] == STORY
    assert answered >= 3, "the door answered too few of them to say anything"


@pytest.mark.parametrize("args", [
    {"turn": "What holds the wall?", "anchor": "Breakwater survey"},
    {"turn": "What holds the wall?", "pending_write_refs": ["invented"]},
    {"turn": "What holds the wall?", "include_timings": True},
    {"turn": "", "trigger": "task_refresh"},
    {"turn": "", "conversation": {"focus": "the wall"}},
    {"turn": ""},
    {"turn": "What holds the wall?", "trigger": "task_refresh"},
    {"turn": "What holds the wall?", "anchor": "", "pending_write_refs": [], "include_timings": False},
    {"turn": "What holds the wall?", "conversation": {"focus": "the wall"}, "native_skills": ["one"], "workspace": "wall"},
])
def test_the_door_asks_the_engine_every_recall_but_those_whose_arguments_it_refuses(vault_root, engine, monkeypatch, args):  # noqa: F811
    """Catches a recall that the door takes from the engine although the engine answers it, and one that waits for a
    refusal that was known."""
    monkeypatch.setattr(read_door_state, "current", lambda _link: True)
    client = read_engine_client.ReadEngineClient(engine[1])
    client.reopen_store(1)
    with request_scope(owner_principal(surface="mcp")):
        found = engine_recall(client, vault_root, args)
    refused = "args_unported" if found.status != "served" and found.reason == "args_unported" else None
    assert read_door_recall.known_refusal(args) == refused, (args, found.status, found.reason)
