"""The read door's answer to a recall over REST, against the faults that a review from outside looked for.

The first part holds a test for each fault that it found, but for the one of a door that ends: that one stands in
``tests/test_read_door_end.py``. The second part holds the tests for changes to the door that every other test let pass. The
last part mixes the hook's fetches with recalls over MCP while the vault changes.

Run it as its neighbours: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_H1.py``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import random
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY / "tests", REPOSITORY / "native"):
    # The last one comes first: two files bear the name ``test_read_door_recall``.
    if str(entry) in sys.path:
        sys.path.remove(str(entry))
    sys.path.insert(0, str(entry))

import test_read_door_recall as live  # noqa: E402
import test_read_door_service as pages  # noqa: E402
from test_read_door_recall import (  # noqa: E402
    ON,
    REST_SETTING,
    TOLD_ONCE,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    service,  # noqa: F401
)

from evermatter import (  # noqa: E402
    commands,
    context_task,
    context_views,
    hook_cadence_carrier,
    memory_settings,
    read_door,
    read_door_ingress,
    read_door_serve,
    reply_volatile,
    server_rest,
)
from evermatter.governance import principal  # noqa: E402
from evermatter.read_door_process import DOOR  # noqa: E402
from evermatter.read_door_shadow import (  # noqa: E402
    STORE_MOVED,
    compare,
    forbidding,
    settled,
)

_found = importlib.util.spec_from_file_location("read_door_recall_beside", REPOSITORY / "tests/test_read_door_recall.py")
beside = sys.modules.setdefault(_found.name, importlib.util.module_from_spec(_found))
_found.loader.exec_module(beside)
#: The fixtures of the file in ``tests`` that bears the same name as the one here.
ask, built, recall, over_rest, whole = beside.ask, beside.built, beside.recall, beside.over_rest, beside.whole

pytestmark = pytest.mark.timeout(1500, method="signal")

EARLIER = [read_door.mark({"kind": read_door.BEHIND})]
#: What the door adds to a packet of the engine: the notice of saves, and the id under which this recall keeps its receipt.
THE_DOORS_OWN = ("save_notice", "served_context_id")


# -- faults of before ---------------------------------------------------------------------------------------


def named(number: int) -> dict[str, str]:
    """The headers of a hook's fetch of its own, by which its row is found again."""
    return {hook_cadence_carrier.HEADER: "1", hook_cadence_carrier.FETCH_HEADER: f"prompt.{number:016x}"}


def rows_of(service, numbers) -> dict[int, int]:  # noqa: F811
    """How many rows the ledger holds for each of these fetches."""
    seen = Counter((row.get("hook_fetch") or {}).get("id") for row in live.ledger_rows(service))
    return {number: seen[f"{number:016x}"] for number in numbers}


def test_a_fetch_that_the_worker_answered_leaves_no_second_row_from_a_door_that_wakes_up(service):  # noqa: F811
    """Catches one prompt of the hook that stands twice in the ledger, and so in every count of recalls, because the machine
    stood still for a moment: the worker answered it, and the door that woke up read it too and left its own rows."""
    service.running(**{REST_SETTING: "on"})
    live.served_to_the_hook(service, live.hook(service, max_chars=3000))
    time.sleep(1)
    number = 0xA1
    with pages.suspended(service.pid("door")):
        reply = service.post_rest("recall_context", {"turn": "", "client": "claude-code"}, **named(number))
    assert reply.status_code == 200, "control: the worker answered"
    service.until(lambda: rows_of(service, [number])[number] > 0, 30)
    time.sleep(3)
    assert rows_of(service, [number]) == {number: 1}


@pytest.mark.parametrize("change", ["nothing", "the level", "the access rules"])
def test_a_right_engine_keeps_its_command_when_the_person_changes_a_setting_between_two_reads(
    whole, vault, monkeypatch, change,
):
    """Catches a right engine that loses the command until the next release, because a person saved a page and then changed
    the level or an access rule: the door kept a reply from before the change, and the worker's second answer comes from
    after it."""
    monkeypatch.setenv(beside.OVER_REST, "off")
    compiled, body = context_views._activation_packet, {"turn": beside.TURN}

    def from_an_earlier_map(*args, **more):
        if read_door.marking() and not read_door.asked_anew():
            read_door.left_behind()
        return compiled(*args, **more)

    monkeypatch.setattr(context_views, "_activation_packet", from_an_earlier_map)
    answers = whole.worker
    kinds = []

    async def worker(scope, receive, send):
        kind = dict(scope["headers"]).get(read_door.SHADOW_HEADER, b"").partition(b" ")[2]
        kinds.append(kind)
        if kind == b"anew" and change == "the level":
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                memory_settings.op_memory_settings(vault, change={"involvement": "light"})
        if kind == b"anew" and change == "the access rules":
            beside._deny_unrelated_folder_to_owner(vault)
        if kind != b"again":
            return await answers(scope, receive, send)
        kept = []

        async def keep(message):
            kept.append(message)

        await answers(scope, receive, keep)
        reply = json.loads(b"".join(message.get("body", b"") for message in kept))
        reply["data"]["user_summary"] = "Memory found nothing in the map of before."
        await send({**kept[0], "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(reply).encode()})

    whole.worker = worker

    async def scenario():
        async with whole:
            for _ in range(3):  # the first ones tell what a caller is told once
                reply = await whole.ask(body)
            whole.over_rest.reply = {name: value for name, value in reply["data"].items() if name not in THE_DOORS_OWN}
            monkeypatch.setenv(beside.OVER_REST, "on")
            monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
            await whole.ask(body)

    asyncio.run(scenario())
    assert kinds[-2:] == [b"again", b"anew"] and whole.door.status()["served"] == 1, "control: compared twice"
    assert DOOR.withdrawn == {}


@pytest.mark.parametrize("quoted", ["no line", "another line"])
def test_a_worker_that_has_just_started_does_not_take_the_command_from_a_right_engine(whole, monkeypatch, quoted):
    """Catches a right engine that loses the command until the next release, because the service has just started: the
    worker has no titles yet for either of its two answers, and quotes another line of a linked page than the door."""
    monkeypatch.setenv(beside.OVER_REST, "off")
    compiled, body = context_views._activation_packet, {"turn": beside.TURN}
    right, early = "linked (out): Moor it at noon.", "linked (out)" + ": An invented rigger." * (quoted == "another line")

    def without_titles(*args, **more):
        if read_door.marking():
            read_door._LEFT.get().append(read_door.mark({"kind": read_door.COLD_TITLES}))
        return compiled(*args, **more)

    monkeypatch.setattr(context_views, "_activation_packet", without_titles)
    context = lambda why: context_task._with_generation({  # noqa: E731
        "state": "ready", "candidates": [beside.lead(0, why)], "missing": [], "methods": {"items": []}})

    def told(packet, why):
        """The packet with this lead, and with the counts of characters that a real one of that content states."""
        leads, budget = context(why), packet["budget"]
        more = context_task.packet_chars(leads) - context_task.packet_chars(packet.get("task_context") or {})
        packet = {**packet, "task_context": leads, "budget": {**budget, "used_chars": budget["used_chars"] + more}}
        if "serialized_chars" in budget:
            packet["budget"]["serialized_chars"] = context_views.serialized_chars(packet)
        return packet

    answers, copies = whole.worker, []

    async def worker(scope, receive, send):
        copies.append(dict(scope["headers"]).get(read_door.SHADOW_HEADER))
        kept = []

        async def keep(message):
            kept.append(message)

        await answers(scope, receive, keep)
        reply = json.loads(b"".join(message.get("body", b"") for message in kept))
        reply["data"] = told(reply["data"], early)
        await send({**kept[0], "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(reply).encode()})

    whole.worker = worker

    async def scenario():
        async with whole:
            for _ in range(3):  # the first ones tell what a caller is told once
                reply = await whole.ask(body)
            served = {name: value for name, value in reply["data"].items() if name not in THE_DOORS_OWN}
            whole.over_rest.reply = told(served, right)
            monkeypatch.setenv(beside.OVER_REST, "on")
            monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
            copies.clear()
            await whole.ask(body)

    asyncio.run(scenario())
    assert any(copies), "control: the worker was asked for a copy"
    assert DOOR.withdrawn == {}


def test_the_door_logs_no_credential_that_the_worker_refuses(over_rest, monkeypatch):
    """Catches one refused key that stands twice in the logs, once for each process, although one request came."""
    logged = []
    monkeypatch.setattr(server_rest._log, "info", lambda text, *more: logged.append(text % more))
    assert over_rest(authorization="Bearer " + "nobody-s" + "-key")[0] != "served"
    assert logged == []


def packets(**generation) -> list[dict]:
    """The worker's recall, and the engine's right after the save of a page that decides the ``generation``."""
    return [beside.whole_packet(beside.BARE, generation={"freshness_key": f"notes {at}", **{
        name: values[at] for name, values in generation.items()}}) for at in (0, 1)]


@pytest.mark.parametrize("name", ["roles_source", "conventions_source"])
def test_a_registry_that_the_person_just_saved_is_no_page_that_they_may_not_see(name):
    """Catches a status that says that the engine showed a page which its caller may not see, after a person saved
    conventions or roles of their own. The packet says where the registry comes from, under a key that ends as a page's."""
    worker, engine = packets(**{name: ("shipped", "vault")})
    found = compare(beside.rest(worker), beside.rest(engine), ([], []), recall=True, rest=True)
    assert found.verdict == "differs" and "governance" not in found.classes, found
    assert settled(found, moved=True, marked=True, again=False).verdict == STORE_MOVED


@pytest.mark.parametrize("rest", [False, True], ids=["mcp", "rest"])
def test_another_line_that_a_worker_quotes_right_after_its_start_is_no_fault_of_the_engine(rest):
    """Catches a judge that takes a worker without its titles for right when it quotes another line for a link, not only when
    it quotes none."""
    early, right = "linked (out): An invented rigger.", "linked (out): Moor it at noon."
    cold = ([read_door.mark({"kind": read_door.COLD_TITLES})], [])
    if rest:
        worker, engine = (beside.rest(beside.whole_packet(line)) for line in (early, right))
    else:
        worker, engine = (beside.mcp(beside.packet(task_context={
            "state": "ready", "candidates": [beside.lead(0, line)]})) for line in (early, right))
    found = compare(worker, engine, cold, recall=True, rest=rest)
    assert forbidding(found.verdict, found.classes) == [], found


def test_a_hidden_page_in_the_name_of_a_profile_does_not_wait_for_the_next_map():
    """Catches a hidden page that a wrong engine names as a map entry's profile, and that goes on being served after a save
    because the judge waits for the worker's next map."""
    hidden = f"evermatter://profile/anchor/{quote(beside.HIDDEN, safe='')}"
    worker, engine = (beside.rest(beside.whole_packet(beside.BARE, map={
        "generation": "g1", "items": [{"ref": beside.NEW, "profile": profile}]})) for profile in (
            f"evermatter://profile/anchor/{quote(beside.NEW, safe='')}", hidden))
    found = compare(worker, engine, (EARLIER, []), recall=True, rest=True, lets_go=beside.LETS_GO)
    assert found.verdict == "differs" and "governance" in forbidding(found.verdict, found.classes), found


# -- changes that no other test noticed --------------------------------------------------------------------------


def test_a_recall_over_mcp_of_another_reader_is_passed_before_the_engine_is_asked(ask, recall, monkeypatch):
    """Catches a door that serves whoever asks over MCP: the REST route has an owner check of its own, and MCP this one."""
    assert recall()[0] == "served" and len(ask.frames) == 1, "control"
    monkeypatch.setattr(principal, "owner_principal", lambda surface: principal.RequestPrincipal(
        audience_id="another-reader", surface=surface, resolved=True, issuer_family="mcp"))
    for shadow in (False, True):
        assert recall(shadow=shadow)[0] == "not_owner" and len(ask.frames) == 1
        assert ask.attempts[-1].intents == [] and not ask.attempts[-1].owners


def test_a_read_that_only_measures_leaves_the_map_that_callers_hold(vault, monkeypatch):
    """Catches a comparison that changes the map of the person's next recall, and with it the worker's own reply."""
    page = vault / "Knowledge Base/Notes/Insights/mooring-lines.md"

    def recalled(kind: bytes = b"") -> dict:
        token = read_door._AGAIN.set(kind)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                commands.op_activate_context(vault, turn=beside.TURN)
        finally:
            read_door._AGAIN.reset(token)
        return {family: held for family, (held, _) in context_views._OWNER_MAPS.items()}

    before = recalled()
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: insight\ntitle: Mooring lines\n---\n\n# Mooring lines\n\nDouble them at dusk.\n", encoding="utf-8")
    context_views._ASKERS.clear()
    assert before and recalled(b"anew") == before and not context_views._ASKERS, "nor does it ask for a map"
    assert recalled() != before, "control: a caller's own recall takes the new map"


def test_a_worker_says_when_its_map_is_an_earlier_one_and_a_read_that_only_measures_orders_none(vault, monkeypatch):
    """Catches a right engine that counts as wrong after each save, because the worker no longer says that its map is of
    before, and a comparison that sets the worker to work on a map that no caller asked for."""
    ordered, marks = [], []

    def recalled(kind: bytes) -> list[str]:
        marks.clear()
        token, again = read_door._LEFT.set(marks), read_door._AGAIN.set(kind)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                commands.op_activate_context(vault, turn=beside.TURN)
        finally:
            read_door._AGAIN.reset(again)
            read_door._LEFT.reset(token)
        return [mark for mark in marks if mark in EARLIER]

    assert recalled(b"") == []
    monkeypatch.setattr(context_views, "_schedule_refresh", lambda *_, **__: ordered.append("a map"))
    monkeypatch.setattr(context_views.context_catalogue, "_managed", lambda: True)
    monkeypatch.setattr(context_views, "_exact_key", lambda *_: ("the key of after a save",))
    assert recalled(b"anew") == [] and ordered == []
    assert recalled(b"again") == EARLIER and ordered == ["a map"], "control: any other read takes the map that is there"


def test_a_machine_that_is_short_of_memory_ends_the_comparisons_of_both_surfaces(tmp_path):
    """Catches a comparison over one surface that goes on while the other one's found the machine short of memory."""
    door = read_door_ingress.DoorUpstream(tmp_path / "no.sock")
    door._shadow_ended(read_door.RECALL_REST, "memory")
    assert {name for name in read_door.COMMANDS if not door._shadow_rests[name].lasts()} == set()
    door = read_door_ingress.DoorUpstream(tmp_path / "no.sock")
    for _ in range(read_door_ingress.DEADLINES):
        door._shadow_ended(read_door.RECALL_REST, "deadline")
    assert [name for name in read_door.COMMANDS if door._shadow_rests[name].lasts()] == [read_door.RECALL_REST]


# -- everything at once ------------------------------------------------------------------------------------------

SEED = 20
QUESTIONS = (
    "", "What is our retry policy?", f"What do I know about {live.PERSON}?", "gannet", "How do we care for the lantern?",
)
BOTH = {**ON, REST_SETTING: "on"}


def said(response) -> dict:
    """What a recall says over either surface, without what two calls differ in, or what a caller is told once."""
    try:
        data = response.json()["data"]
    except (KeyError, ValueError):  # an MCP reply, or its event stream
        data = pages.result_of(response)["structuredContent"]
    if "budget" in data:  # the timings take room of their own
        data = {**data, "budget": {name: size for name, size in data["budget"].items() if name != "serialized_chars"}}
    reply = reply_volatile.normalise({"reply": data})["reply"]
    return {name: value for name, value in reply.items() if name not in (*TOLD_ONCE, "timings", "diagnostics")}


def ledger(service) -> list[dict]:  # noqa: F811
    return [json.loads(line) for line in (service.root / "ledger/ledger.jsonl").read_text(encoding="utf-8").splitlines()]


def test_recalls_over_both_surfaces_beside_saves_say_and_record_what_the_worker_alone_does(service):  # noqa: F811
    """Catches a recall that says another thing than the worker's, one that leaves no row or two, a right engine that
    loses a command while pages are saved or the level changes, and a door that serves only one of the two surfaces."""
    service.running(**BOTH)

    def warm() -> None:
        """Wait for a worker that quotes the lines which it quotes from then on. One that has just started does not yet."""
        pages.wake(service)
        turn = {"turn": QUESTIONS[1], "include_timings": True}
        service.until(lambda: str(service.post_rest("recall_context", turn).json()).count("caps the wait as in") > 2, 60)

    warm()
    rng, numbers, over_mcp = random.Random(SEED), iter(range(0xB00, 0xFFF)), []
    live.served_to_the_hook(service, live.hook(service, max_chars=3000))
    live.served(service, live.recall(service, QUESTIONS[1]))
    time.sleep(1)
    before, asked = ledger(service), []

    def fetch(turn: str, stranger: bool = False):
        number = next(numbers)
        more = {"authorization": "Bearer " + "nobody-s" + "-key"} if stranger else {}
        if not stranger:
            asked.append(number)
        return lambda: service.post_rest("recall_context", {"turn": turn, "client": "claude-code"}, **named(number), **more)

    def ask_mcp(turn: str, **more):
        over_mcp.append(turn)
        return live.recall(service, turn, **more)()

    def level(name: str) -> None:
        held = service.post_rest("configure_memory", {}).json()["data"]
        reply = service.post_rest("configure_memory", {
            "action": "set", "prominence": name, "expected_revision": held["revision"]})
        assert reply.status_code == 200, reply.text

    changes = [
        lambda: pages.created(service, f"Lantern care {rng.randrange(10**6)}", "Trim the wick each week #reliability"),
        lambda: level(rng.choice(("light", "maximal"))),
    ]
    for change in rng.sample(changes, len(changes)):
        for beside_it in (change, lambda: None):
            calls = []
            for _ in range(9):
                kind, turn = rng.choice(("hook", "hook", "mcp", "mcp", "stranger")), rng.choice(QUESTIONS)
                calls.append(
                    (lambda turn=turn: ask_mcp(turn)) if kind == "mcp" else fetch(turn, kind == "stranger"))
            with ThreadPoolExecutor(3) as pool:
                changing = pool.submit(beside_it)
                replies = list(pool.map(lambda call: call(), calls))
                changing.result()
            assert {reply.status_code for reply in replies} <= {200, 401}, [reply.text for reply in replies]
        for turn in rng.sample(QUESTIONS, 2):
            for ask in (
                lambda turn=turn, **more: service.post_rest("recall_context", {"turn": turn, **more}),
                lambda turn=turn, **more: ask_mcp(turn, **more),
            ):
                # The door passes a recall that asks for its timings, so the worker alone answers that one.
                alone: list[tuple[dict, dict]] = []

                def agree(ask=ask, alone=alone) -> bool:
                    if service.door()["ingress"]["resting"]:
                        warm()
                    reply, way = service.through(ask)
                    alone.append((said(reply), said(ask(include_timings=True))))
                    return way == "served" and alone[-1][0] == alone[-1][1]

                try:
                    # The worker starts a job's next build only a gap after its last one ended (`WARM_COALESCE_SECONDS`),
                    # and serves the build before meanwhile. The engine reads the rows as they stand.
                    service.until(agree, 120)
                except AssertionError as error:
                    ours, its = alone[-1]
                    raise AssertionError({name: (ours.get(name), its.get(name)) for name in {*ours, *its}
                                          if ours.get(name) != its.get(name)}) from error

    time.sleep(3)
    assert set(rows_of(service, asked).values()) == {1}, rows_of(service, asked)
    # The service's own canary asks, too.
    rows = [row for row in ledger(service)[len(before):] if row["tool"] == live.COMMAND and not row.get("probe")]
    assert sum(row["transport"] != "rest" for row in rows) == len(over_mcp)
    served = Counter(row["transport"] for row in rows if row["implementation"] == "core")
    print("== served", served, json.dumps(service.door()["ingress"]["samples"]))
    assert served["rest"] and sum(served.values()) > served["rest"], served
    found = service.door()["door"]
    assert found["withdrawn"] == {}
    # As text: pytest cuts the picture of an object before the classes that say what differed.
    assert all(one["differs"]["count"] == 0 for one in found["shadow"].values()), json.dumps(found["shadow"])
