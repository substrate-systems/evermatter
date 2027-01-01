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
import record_fixtures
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
    with_a_method,
)

from evermatter import (
    access,
    hook_cadence_carrier,
    kbdir,
    read_door,
    read_door_recall,
    read_door_state,
    read_engine_client,
    recall_summary,
    reply_volatile,
    served_context,
)
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(1500, method="signal")

COMMAND = "activate_context"
SETTING = "EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT"
SHADOW, ON = {SETTING: "shadow"}, {SETTING: "on"}
PERSON = "Orrin Vale"
SAID = "How often the invented ferry retries its mooring"
#: The parts of a recall that its caller is told once.
TOLD_ONCE = ("episode_due", "vocabulary_delta")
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
    """Room for a recall that the worker cuts and that fits its size, with some to spare: a later reply can be a little longer."""
    for room in range(1000, 6000, 500):
        found = result_of(recall(service, f"What do I know about {PERSON}?", max_chars=room)())["structuredContent"]
        # A size too small for an answer grows, so the reply is then longer than asked.
        if len(json.dumps(found, ensure_ascii=False, separators=(",", ":"))) <= room:
            response = recall(service, f"What do I know about {PERSON}?", max_chars=room + 250)()
            assert result_of(response)["structuredContent"].get("omitted"), response.text
            return room + 250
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
        token = result_of(recall(found, "What is our retry policy?")())["structuredContent"]["continuity"]
        found.held_method = with_a_method(token, found.page["id"])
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
    # Of the times that a caller asked for, only that they are there: they are measured in each call.
    return {name: "measured" if name == "timings" else value for name, value in reply.items() if name not in TOLD_ONCE}


def tells(response) -> list[str]:
    """What this recall tells its caller once."""
    reply = result_of(response)["structuredContent"]
    return [part for part in TOLD_ONCE if part in reply or part in reply.get("diagnostics", {})]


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
            "focus": SAID, "refs": [service.page["id"]]})),
        "a new subject": ("served", recall(service, "What is our retry policy?", trigger="task_refresh")),
        "an anchor": ("served", recall(service, "And the wait?", anchor=service.page["id"])),
        "a purpose": ("args_unported", recall(service, "And the wait?", purpose="planning")),
        "the links of a draft": ("args_unported", recall(service, "And the wait?", pending_write_refs=[service.page["id"]])),
        "times that the reply drops": ("served", recall(service, "What is our retry policy?", include_timings=True)),
        "a conversation alone": ("args_unported", recall(service, "", conversation={"focus": SAID})),
        "a new subject alone": ("args_unported", recall(service, "", trigger="task_refresh")),
        "a token that names a method": ("args_unported", recall(service, "And the wait?", continuity=service.held_method)),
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
    # The eighth recall of a caller brings advice, and the map gives way to it. So that recall is over before any is held
    # against another.
    for _ in range(8):
        recall(service, "gannet")()
    by_the_worker = {}
    for name, (way, call) in recalls(service).items():
        if way == "served":
            found = compared(service, COMMAND, call, "same", "differs")
            print("== shadow", name, json.dumps(found))
            assert found.get("differs", {}).get("count", 0) == 0, (name, found)
            by_the_worker[name] = packet(call())
        elif way != "not_owner":
            handed_back(service, way, call, COMMAND)
            by_the_worker[name] = packet(call())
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
    # The new worker counts its callers' recalls from none, and may quote another line of a linked page at first.
    service.until(lambda: "episode_due" in tells(recall(service, "gannet")()), 120)
    # One that goes to the worker, for its times in full.
    workers = recall(service, "And the wait?", include_timings=True, response_detail="full")
    service.until(lambda: "caps the wait as in" in workers().text, 120)
    for name, (way, call) in recalls(service).items():
        if way == "served":
            assert served(service, call) == by_the_worker[name], name
        else:
            reply, by = pages.in_time(service, call)
            assert by == way, name
            assert way == "not_owner" or packet(reply) == by_the_worker[name], name
    found = compared(service, COMMAND, recalls(service)["a page"][1], "same", "differs")["this_release"]
    # As one text: pytest cuts a nested value, and the classes are what names a difference.
    assert found["sampled"] >= 1 and found["differs"]["count"] == 0, json.dumps(
        {"differs": found["differs"], "classes": found["classes"]})
    time.sleep(1)  # the rows of the recalls before this one
    asked.clear()
    left = rows_left(service)
    served(service, page)
    # The door leaves its row to the worker, which writes it after the reply.
    service.until(lambda: rows_left(service) == left + len(asked), 30)
    held = [file for file in service.state().rglob("*") if file.is_file() and SAID.encode() in file.read_bytes()]
    assert not held, "a conversation is in no file of the service"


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


PROPOSED = """
from pathlib import Path
from evermatter import dreamer_store
store = dreamer_store.DreamerStore(Path({root!r}))
conn = store.connect()
page = {{"path": "Knowledge Base/Notes/Insights/quay.md", "ref": "quay", "sig": "1:2:3", "role": "contributor", "origin": "source:quay"}}
with store.write(conn):
    store.upsert_proposal(
        conn, family="upkeep_hydration", kind="curation.hydrate", subject_path="Knowledge Base/Notes/Entities/quay.md",
        subject_ref="quay", proposal_key="", evidence=[page], route={{"tool": "maintain_memory", "args": {{"mode": "curation"}}}},
        reason_code="newer_linked_facts", producer="dreamer", signal_version="v1", now=1_800_000_000.0)
conn.close()
print(sum(row["state"] == "open" for row in dreamer_store.read_view(Path({root!r})).candidates))
"""


def test_the_engine_answers_the_first_recall_while_a_proposal_waits(service):
    """Catches an upkeep proposal that hands the first recall of each conversation to the worker."""
    service.running(**ON, EVERMATTER_DREAMER="paused")
    try:
        served(service, recall(service, "What is our retry policy?", session="before"))
        assert service.run(PROPOSED.format(root=str(service.root / "vault"))) >= 1
        ways = [service.through(recall(service, "What is our retry policy?", connection=name, session=name))[1]
                for name in ("first", "second", "third")]
        assert "served" in ways, ways
    finally:
        service.running(**SHADOW)


#: A recall of each step, or two at the same moment, and what its callers are told once.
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


RECAP = "a recap"
#: Who answers each recall of one conversation, what somebody saves right before it, and what it tells. A recap starts the
#: count of the recalls again, and the eighth after it brings the advice.
BY_TURNS = [
    ("door", RECAP, []),
    ("worker", "vault.ties", ["vocabulary_delta"]),
    ("door", None, []),
    ("door", "vault.hauls", ["vocabulary_delta"]),
    ("worker", None, []),
    ("door", None, []),
    ("worker", None, []),
    ("door", None, ["episode_due"]),
    ("worker", None, []),
    ("door", None, []),
    ("door", RECAP, []),
    *[("door", None, [])] * 6,
    ("worker", None, ["episode_due"]),
    ("door", None, []),
    ("worker", None, []),
]


def test_what_was_told_once_stays_told_when_recalls_fall_back_in_between(tmp_path_factory, built_engine):  # noqa: F811
    """Catches a notice that comes again, or never, because the engine and the worker answer one conversation by turns. A
    fault in the access file hands every recall to the worker while it is there."""
    with store_mode_service(tmp_path_factory.mktemp("by-turns"), built_engine) as service:
        service.running(EVERMATTER_SURFACE="claude-ai", **ON, **{REST_SETTING: "on"})
        filled(service)
        rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
        turn = "What is our retry policy?"
        ask = recall(service, turn, connection="turns", session="turns", response_detail="full")
        # A recall over REST counts for nobody, so it finds out who answers now. It asks the same: a recap that names the
        # policy leaves this turn to the worker until the index holds it, and no other turn.
        probe = hook(service, turn, unnamed=True)

        def answers(way: str) -> bool:
            """Whether these recalls end so, also once the door's copy of the counts is new."""
            if service.through(probe)[1] != way:
                return False
            time.sleep(BEHIND_SECONDS)
            return service.through(probe)[1] == way

        def hand_to(who: str) -> None:
            if who == "door":
                rules.unlink(missing_ok=True)
            else:
                rules.write_text("mine: 1\n", encoding="utf-8")
            service.until(lambda: answers("served" if who == "door" else "governance"), 180)

        def save(what: str) -> None:
            if what == RECAP:
                # The same save again within minutes is a retry: it is answered from the first one and records nothing.
                saved(service, "save_episode", {
                    "summary": f"An invented recap after {len(heard)} recalls.", "subject": "Retry policy", "worked_on": ["The cap"]})
                return
            held = service.mcp(
                "inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "relations"}}, service.owner)
            saved(service, "manage_memory", {"operation": "schema.save", "arguments": {
                "subject": "relations", "why": "Invented", "expected_hash": held["content_hash"],
                "proposal": {"upsert": {what: {"parent": "relates_to", "description": "Makes fast at the quay."}}}}})
            service.until(lambda: what in service.run(HEARD.format(root=str(service.root / "vault"))), 120)

        heard, ways, now = [], [], None
        for who, what, _ in BY_TURNS:
            if what:
                save(what)
            if what or who != now:
                hand_to(who)
                now = who
            reply, way = service.through(ask)
            heard.append((who, what, tells(reply)))
            ways.append((who, way))
        print("== ways", ways)
        assert heard == BY_TURNS
        assert all(way != "served" for who, way in ways if who == "worker"), ways
        # A busy machine may cost the door one or two, and the worker may have to give the advice of the eighth.
        assert ways.count(("door", "served")) >= 10, ways


@pytest.mark.parametrize("args", [
    {"turn": "What holds the wall?", "anchor": "Breakwater survey"},
    {"turn": "What holds the wall?", "anchor": 7},
    {"turn": "What holds the wall?", "pending_write_refs": ["invented"]},
    {"turn": "What holds the wall?", "include_timings": True},
    {"turn": "What holds the wall?", "purpose": "planning"},
    {"turn": "What holds the wall?", "purpose": ""},
    {"turn": "What holds the wall?", "purpose": None},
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


# -- the hook's recall over REST ---------------------------------------------------------------------------------


OVER_REST, REST_SETTING = "activate_context_rest", "EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST"
REPOSITORY = "ab" * 12


def hook(service, turn: str = "", *, path: str = "recall_context", unnamed: bool = False, **more):
    """A call that fetches what the hook of a coding agent does: under its session header, or as its other mode."""
    headers = {} if unnamed else {hook_cadence_carrier.HEADER: "1", hook_cadence_carrier.FETCH_HEADER: f"prompt.{7:016x}"}
    return lambda: service.post_rest(path, {"turn": turn, "client": "claude-code", **more}, **headers)


def level_alone(service):
    return lambda: service.post_rest(
        "recall_context", {"turn": ""}, **{hook_cadence_carrier.HEADER: "1", hook_cadence_carrier.ONLY_HEADER: "1"})


def fetched(response) -> dict:
    """The envelope of a reply over REST, without what two calls of one process differ in, or what is told once."""
    envelope = response.json()
    assert response.status_code == 200 and envelope["success"] is True, response.text
    data = reply_volatile.normalise({"reply": envelope["data"]})["reply"]
    return {**envelope, "data": {name: value for name, value in data.items() if name not in TOLD_ONCE}}


def served_to_the_hook(service, call) -> dict:
    """The envelope of ``call`` once the door serves it. One late engine is enough for a rest, which is woken from."""
    replies, ways = [], []

    def through() -> bool:
        pages.wake(service)
        reply, way = service.through(call)
        replies.append(reply)
        ways.append(way)
        return way == "served"

    try:
        service.until(through, 120)
    except AssertionError as error:
        raise AssertionError(f"not served: {ways[-10:]}") from error
    print("== ways", ways)
    return fetched(replies[-1])


def fetches(service, continuity: str) -> dict:
    """What the hook sends, in each of its modes."""
    whole = {"max_chars": 3000, "session": "ep-" + "5a" * 16, "workspace": "northern-corridor", "repository": REPOSITORY,
             "repositories": ["cd" * 12, "ef" * 12], "native_skills": ["lantern-care"]}
    return {
        "a session": hook(service, max_chars=3000),
        "a session with all that it knows": hook(service, **whole),
        # The folder key as a hook derives it, with which the reply names the tools of its agent.
        "a session in a folder that the hook names": hook(service, **{**whole, "workspace": "7c" * 12}),
        "a session that goes on": hook(service, **whole, continuity=continuity),
        "the command's own path": hook(service, path="activate_context", max_chars=3000),
        "a prompt": hook(service, "What is our retry policy?", unnamed=True, conversation={
            "recent": [{"role": "user", "text": "And the backoff?"}]}),
        "a person": hook(service, f"What do I know about {PERSON}?", unnamed=True),
    }


def test_a_hook_gets_the_workers_reply_in_the_shadow_and_through_the_door(service):
    """Catches a hook that gets another context, level or envelope from the door than from the worker; one that the switch
    of the MCP recall opens; and a recall over REST that counts for that switch."""
    service.running(**ON)
    continuity = hook(service, max_chars=3000)().json()["data"]["continuity"]
    assert service.through(hook(service))[1] == "", "the door never sees a request whose switch is off"

    def saved_level(level: str) -> None:
        held = service.post_rest("configure_memory", {}).json()["data"]
        reply = service.post_rest("configure_memory", {
            "action": "set", "prominence": level, "expected_revision": held["revision"]})
        assert reply.status_code == 200, reply.text

    service.running(**{REST_SETTING: "shadow", SETTING: "shadow"})
    over_mcp = service.door()["door"]["shadow"].get(COMMAND)
    # A worker that has just started knows no title yet, and may quote another line of a linked page. The door passes a
    # request for timings, so nobody compares these.
    warm = hook(service, "What is our retry policy?", unnamed=True, include_timings=True)
    service.until(lambda: "caps the wait as in" in str(warm().json()["data"]["task_context"]), 120)
    by_the_worker = {}
    for level in (None, "maximal"):
        if level is not None:
            saved_level(level)
        for name, call in fetches(service, continuity).items():
            found = compared(service, OVER_REST, call, "same", "differs")
            assert found["differs"]["count"] == 0, (level, name, found)
            by_the_worker[level, name] = fetched(call())
        assert ("hook_cadence" in by_the_worker[level, "a session"]["data"])
    assert by_the_worker[None, "a session"]["data"]["hook_cadence"] == {"source": "none"}
    assert by_the_worker["maximal", "a session"]["data"]["hook_cadence"]["level"] == "maximal"
    assert "hook_cadence" not in by_the_worker["maximal", "a person"]["data"]
    derived = by_the_worker[None, "a session in a folder that the hook names"]["data"]
    assert "read_page(" in derived["map"]["description"], derived["map"]
    assert by_the_worker[None, "a prompt"]["data"].get("turn_slice", {}).get("items"), "control: the vault has an answer"
    found = service.shadow(OVER_REST)
    print("== shadow", json.dumps(found))
    handed_back(service, "level_alone", level_alone(service), OVER_REST)
    handed_back(service, "args_unported", hook(service, "And the wait?", include_timings=True), OVER_REST)
    assert service.door()["door"]["shadow"].get(COMMAND) == over_mcp, "nobody asked over MCP"

    service.running(**{REST_SETTING: "on"})
    for name, call in fetches(service, continuity).items():
        assert served_to_the_hook(service, call) == by_the_worker["maximal", name], name
    assert pages.in_time(service, level_alone(service))[1] == "level_alone"
    assert level_alone(service)().json()["data"]["hook_cadence_only"] is True
    assert pages.in_time(service, hook(service, "And the wait?", include_timings=True))[1] == "args_unported"
    assert service.through(recall(service, "gannet"))[1] == "", "the switch of the REST name opens no MCP recall"

    pages.created(service, "Lantern care", "Trim the wick each week #reliability")
    ask = hook(service, "How do we care for the lantern?", unnamed=True)
    through_the_door = served_to_the_hook(service, ask)
    session = served_to_the_hook(service, hook(service, max_chars=3000))
    assert "antern" in str(through_the_door)
    found = service.door()
    assert found["door"]["withdrawn"] == {} and found["ingress"]["samples"].get("kept"), found["ingress"]
    service.running()
    service.until(lambda: fetched(ask()) == through_the_door, 120)
    assert fetched(hook(service, max_chars=3000)()) == session


def ledger_rows(service) -> list[dict]:
    path = service.root / "ledger/ledger.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [row for row in rows if row.get("transport") == "rest"]


def test_an_engine_that_hangs_costs_the_hook_one_short_wait(service):
    """Catches a hook that gives up because the door waits for a stopped engine, one that meets that wait again at its next
    fetch, and a served fetch without its row."""
    service.running(**{REST_SETTING: "on"})
    call = hook(service, max_chars=3000)
    expected = served_to_the_hook(service, call)

    def row_of_it() -> bool:
        rows = ledger_rows(service)  # the worker writes a served one after the reply
        return bool(rows) and rows[-1]["implementation"] == "core" and rows[-1]["hook_fetch"] == {
            "for": "prompt", "id": f"{7:016x}"}

    service.until(row_of_it, 30)
    try:
        with pages.suspended(service.pid("engine")):
            began = time.monotonic()
            reply = call()
            waited = (time.monotonic() - began) * 1000
            ingress = service.door()["ingress"]
            assert fetched(reply) == expected
            assert ingress["resting"][OVER_REST]["reason"] == "deadlines", ingress
            assert [service.through(call)[1] for _ in range(4)] == ["resting"] * 4
        # The worker writes each row a moment after the reply. It says of a rest only that Python stood in, since a row
        # keeps its longest spans.
        service.until(lambda: [row["implementation"] for row in ledger_rows(service)[-5:]] == ["fallback"] * 5, 30)
        [span] = [span for row in ledger_rows(service)[-5:] for span in row["spans"]
                  if span["name"].startswith("door.pass.") and span["name"] != "door.pass.resting"]
        print("== waited", waited, json.dumps(span))
        limit = read_door.budget_ms(OVER_REST) + read_door.silence_ms(OVER_REST)
        assert span["ms"] < limit + 100, "the ingress waits no longer, but for a busy machine"
    finally:
        service.stop()  # the rest is longer than the other tests may wait


@pytest.fixture
def logbooks(tmp_path_factory, built_engine):  # noqa: F811
    """A vault of its own: a map holds what fits its room, and the collections of the other tests would take some of it."""
    with store_mode_service(tmp_path_factory.mktemp("logbooks"), built_engine) as found:
        found.running(**ON)
        filled(found)
        yield found


def test_a_recall_without_a_turn_leaves_the_workers_receipt(logbooks):
    """Catches a receipt that lists the collections of the map in the order of the reply, where the worker decides them by
    their paths."""
    service, logs = logbooks, []
    for number, name in enumerate(("Anchor log", "Buoy log", "Cask log")):
        logs.append(f"Knowledge Base/Records/{name}/_collection.md")
        saved(service, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": logs[-1], "scaffold": True, "why": "Track an invented log",
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite")
            .replace("title: Publications ledger", f"title: {name}")
            .replace("5e9d1e2f-", f"5e9d1e2{9 - number}-")}})

    def listed() -> list[str]:
        items = hook(service)().json()["data"]["map"]["items"]
        return [item["path"] for item in items if item.get("path") in logs]

    service.until(lambda: len(listed()) == len(logs), 180)
    assert listed() != logs, "control: the map lists them in another order than that of their paths"
    service.running(**{REST_SETTING: "shadow", SETTING: "shadow"})
    for command, call in ((COMMAND, recall(service, "")), (OVER_REST, hook(service))):
        found = compared(service, command, call, "same", "differs")
        assert found["differs"]["count"] == 0, (command, found)
