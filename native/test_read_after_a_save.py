"""A search and a recall straight after a save of the engine, in a real managed service whose engine does all three.

The engine commits on a connection of its own, and what it keeps for its reads, what the door holds and what the worker
tells the door all come from before that commit. A read then has to show the save, or the engine says by name why it does
not answer, and Python does.

Run it as the saves' test: ``PYTHONPATH=tests:src:benchmarks pytest -p conftest native/test_read_after_a_save.py``.
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections import Counter
from collections.abc import Callable, Iterator

import pytest
import test_read_door_service as doors
import test_save_route as saves
from read_door_service import Service, result_of
from test_agenda import dated_plan
from test_collection_store_writer import manifest_path
from test_read_door_recall import ON as RECALL
from test_read_door_recall import recall, saved
from test_read_door_search import ON as SEARCH
from test_read_door_search import search
from test_read_engine import built_engine  # noqa: F401

from evermatter import commands, recall_summary

pytestmark = pytest.mark.timeout(1500, method="signal")

ON = {**saves.ON, **doors.ON, **SEARCH, **RECALL}
#: How many saves of the engine each test looks at. The first ones meet an engine that has kept nothing yet.
SAVES = 4
NAMES = (f"{start}{end}" for start, end in itertools.product(
    ("Tarn", "Corr", "Fenn", "Skerr", "Hest", "Brack"), ("wick", "holm", "vessle", "mouth", "garth", "low", "stead", "by")))


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with doors.store_mode_service(tmp_path_factory.mktemp("read-after"), built_engine) as found:
        saves.open_every_command(found)
        found.running(**ON)
        found.owner, found.intake = found.token(), found.run(saves.INTAKE)
        found.held = doors.created(found, "Harbour rules", "Keep the quay clear #reliability")["path"]
        saves._on_core(found, found.held, **ON)
        yield found


def straight_after(service: Service, command: str, save: Callable[[str], dict], ask: Callable[[str], Callable]):
    """For each of some saves by the engine: the name that it saved, its reply, and the reply to the read that was sent
    next, with the way it took. A save that Python made is made again under another name, so it proves nothing."""
    made: list[tuple] = []

    def by_the_engine() -> bool:
        name, before, replies = next(NAMES), saves._made(service, command)["core"], []
        call = ask(name)

        def both():
            replies.append(save(name))
            return call()

        reply, way = service.through(both)
        if saves._made(service, command)["core"] > before:
            assert "error" not in replies[0], (replies, service.tail())
            made.append((name, replies[0], reply, way))
        return len(made) == SAVES

    try:
        service.until(by_the_engine, 240)
    except AssertionError as error:
        error.add_note(f"The saves by writer: {dict(saves._made(service, command))}")
        raise
    print(f"{command}: a read straight after went {dict(Counter(way or 'nowhere' for *_, way in made))}")
    return made


def noted(service: Service, name: str) -> dict:
    return service.mcp("create_note", {
        "title": f"{name} policy", "type": "insight", "unlinked_reason": "An invented page stands alone.",
        "content": f"# {name} policy\n\n## Observations\n\n- [operating constraint] Ring twice for the {name}bell\n"},
        service.owner)


def path_of(service: Service, said: dict) -> str:
    """The path of the page of a save. The reply names the page by its id instead as soon as its file is written."""
    return said.get("path") or service.mcp("read_page", {"page": said["id"]}, service.owner)["path"]


def by_the_engine_then(service: Service, call: Callable, is_right: Callable, seconds: float = 180) -> None:
    """Send the read until the engine answers it with the save. An answer of the engine without it is a failure at once."""
    def answered() -> bool:
        reply, way = service.through(call)
        if way == "episode_due":
            service.through(recall(service, "gannet"))  # this one is given the advice
        assert way != "served" or is_right(reply), reply.text
        return way == "served"

    service.until(answered, seconds)


@pytest.mark.parametrize("command", ["create_note", "add_observation"])
def test_a_search_straight_after_a_save_of_the_engine_finds_it(service: Service, command: str) -> None:
    """Catches rows, words or a list of pages that an engine kept from before the save: the caller is told that the
    memory holds nothing of what it has just taken in."""
    def save(name: str) -> dict:
        if command == "create_note":
            return noted(service, name)
        return saves._observe(service, service.held, f"The invented quay is swept for the {name}bell.")

    def ask(name: str) -> Callable:
        return search(service, f"{name}bell")

    def listed(reply) -> list[str] | None:
        """The pages that the reply lists, by the part of an id that no edit changes. Python lists a page by its path
        until the page's file is written. None where the worker says that it cannot search yet, as just after its start."""
        said = result_of(reply)["structuredContent"]
        # The MCP library wraps this tool's reply, the engine's as Python's: its schema names no object.
        said = said.get("result", said)
        assert "error" in said or "hits" in said, reply.text
        return None if "error" in said else [hit["id"].partition(".")[0] if "id" in hit else hit["path"] for hit in said["hits"]]

    service.until(lambda: listed(ask("Nowhere")()) is not None, 120)
    assert listed(ask("Nowhere")()) == [], "control: the word stands on no page"
    for name, said, reply, way in straight_after(service, command, save, ask):
        path = path_of(service, said) if command == "create_note" else service.held
        names = {path, service.mcp("read_page", {"page": path}, service.owner)["id"].partition(".")[0]}
        # Python may say that it cannot show the last saves yet. The engine has no such answer.
        found, is_told = listed(reply), commands._SEARCH_NOTICE_RECENT in reply.text
        assert names & set(found or ()) or way != "served" and (found is None or is_told), (way, reply.text)
        by_the_engine_then(service, ask(name), lambda later, names=names: names & set(listed(later) or ()))


def test_a_recall_straight_after_a_save_of_the_engine_knows_the_page(service: Service) -> None:
    """Catches an index of names, a catalogue or a list of what is due that is older than the save and says nothing of it,
    and one that never follows the engine's saves, so that no recall is the engine's again."""
    def ask(name: str) -> Callable:
        return recall(service, f"What is our {name} policy?", response_detail="full")

    def tells(reply, names: tuple) -> bool:
        """Whether the reply names the page. Its title is in the question too, so it proves nothing."""
        return any(name in reply.text for name in names if name)

    def is_open_about_it(reply) -> bool:
        """Whether the recall itself says that its index is older than the store, as Python's says it."""
        return recall_summary.expand(result_of(reply)["structuredContent"])["map"]["stale"]

    for name, said, reply, way in straight_after(service, "create_note", lambda name: noted(service, name), ask):
        names = path_of(service, said), said.get("ref")
        assert tells(reply, names) or way != "served" or is_open_about_it(reply), (way, reply.text)
        service.until(lambda name=name, names=names: tells(ask(name)(), names), 180)
        by_the_engine_then(service, ask(name), lambda later, names=names: tells(later, names) or is_open_about_it(later))


def test_a_day_asked_for_straight_after_a_save_of_the_engine_holds_the_new_item(service: Service) -> None:
    """Catches a day that is read from the plans as they were before the save, by either process."""
    work, today, days = manifest_path("planning"), dt.datetime.now(dt.UTC).date(), itertools.count(1)
    saved(service, "manage_memory", {"operation": "plans.create", "arguments": {
        "manifest_path": work, "why": "Track the work",
        "manifest_text": dated_plan().replace("strategy: markdown-items", "strategy: sqlite")}})

    def planned(name: str) -> dict:
        """An item of today. The list of a day is short and starts with the oldest item, so each one is older."""
        return saved(service, "add_plan_item", {"collection": work, "why": "An invented day", "item": {
            "title": f"Sweep the {name} bench", "kind": "outcome", "status": "active", "commitment": "committed",
            "horizon": "week", "window_start": str(today - dt.timedelta(days=next(days))),
            "window_end": str(today + dt.timedelta(days=1))}})

    day = recall(service, "What is due today?")
    for name, _said, reply, way in straight_after(service, "add_plan_item", planned, lambda _name: day):
        assert f"Sweep the {name} bench" in reply.text, (way, reply.text)
    by_the_engine_then(service, day, lambda later: f"Sweep the {name} bench" in later.text)
