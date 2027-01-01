"""Both programs answer some of a Cloud cell's reads (design D19). Here the worker, its gateway's proofs, its dispatcher, the
judge and the store of the comparisons are real, and a stand-in gives the engine's part: what Python answers, or a planted
fault. ``native/test_cell_read_engine.py`` runs the same with the engine itself."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_cloud_upload_bridge import LOGIN_A, _configure_cell, _mcp_origin, _run, _tool

from evermatter import (
    cell_read_compare,
    cell_read_engine,
    cloud_cell,
    command_surface,
    foreground_priority,
    media_brakes,
    privacy_log,
    read_door,
    read_door_serve,
    read_door_shadow,
    read_door_verdict,
    request_budget,
    server,
    state_paths,
    writer_lease,
)
from evermatter.collection_store.governance import _StaleQueryHistoryProjection
from evermatter.governance import principal, raw_protection
from evermatter.log_events import KeyValueFormatter

pytestmark = pytest.mark.timeout(120)

#: Three pages without anything in common, each with a word that nothing else here says.
PAGES = {
    "Kiln schedule": "Bisque firing holds at cone six for twenty minutes.",
    "Choir rota": "The altos rehearse the motet on alternate Thursdays.",
    "Hive inspection": "The northern colony capped four frames of brood.",
}
PRIVATE = ("Kiln", "Bisque", "Choir", "motet", "Hive", "brood")


class Engine:
    """Stands for the engine and for what the worker does around it. It says what Python says, until a fault is planted."""

    def __init__(self, monkeypatch) -> None:
        self.asked: list[read_door.Attempt] = []
        #: Of how many HTTP replies the last byte had left, each time that the engine was asked.
        self.left: list[int] = []
        self.replies, self.on_left = 0, lambda: None
        self.fault = lambda reply, attempt: reply
        self.go, self.entered = threading.Event(), threading.Event()
        self.go.set()
        self.up, self.reason, self.refused, self.state = True, None, None, "down"
        monkeypatch.setattr(cell_read_engine, "CellEngine", lambda *_args, **_options: self)
        monkeypatch.setattr(read_door_serve, "serve_cell", self.answer)

    def start(self) -> None: ...

    async def stop(self) -> None: ...

    def ready(self) -> bool:
        return self.up

    def answer(self, attempt, command, root, arguments, origin):
        self.asked.append(attempt)
        self.left.append(self.replies)
        self.entered.set()
        assert self.go.wait(30)
        marks: list[str] = []

        def read():
            read_door.mark_into(marks, again=b"again")
            return command_surface.as_shown(
                command, root, writer_lease.invoke_command(command, root, **arguments), arguments)

        try:
            reply = contextvars.copy_context().run(read)
        except Exception:  # noqa: BLE001 - as the engine, which leaves every refusal to Python
            reply = None
        if reply is None and self.fault(None, attempt) is None:
            raise read_door_serve.Pass("refused")
        # The engine says nothing of what Python had not read yet.
        attempt.fit_marks = [mark for mark in marks if not mark.startswith("python_cold")]
        return self.fault(reply, attempt)


def wrong(reply, _attempt):
    return reply and {**reply, "title": "Another page"}


class SlowClient:
    """The worker's app under a client that takes each reply slowly, so that nobody mistakes a reply on its way for one
    that has left."""

    def __init__(self, app, engine) -> None:
        self.app, self.router, self.engine = app, app.router, engine

    async def __call__(self, scope, receive, send):
        async def take(message):
            await asyncio.sleep(0.1)
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                self.engine.replies += 1
                self.engine.on_left()

        await self.app(scope, receive, take)


@pytest.fixture
def cell(vault, monkeypatch):
    """A cell whose two switches a test sets. Each ``serving`` is one start of its worker."""
    key = _configure_cell(monkeypatch)
    for title, text in PAGES.items():
        page = vault / "Knowledge Base" / "Notes" / "Insights" / f"{title}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n# {title}\n\n{text}\n")
    monkeypatch.setattr(cell_read_engine, "_why_not",
                        lambda *_: None if cloud_cell.read_engine_enabled() else "switched_off")
    monkeypatch.setattr(cell_read_compare, "STATUS_SECONDS", 0.0)
    monkeypatch.setenv(cloud_cell.READ_ENGINE_ENV, "on")
    for name in ("RECORD_MEMORY", "READ_MEMORY"):
        monkeypatch.setenv(f"EVERMATTER_READ_DOOR_{name}", "off")
    monkeypatch.delenv(cell_read_compare.WORDS_ENV, raising=False)
    engine = Engine(monkeypatch)

    def serve(scenario, pages="shadow", *, opens=True):
        monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", pages)
        mcp = server.build_server(require_auth=True, http_host="127.0.0.1")
        app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
        try:
            async def attached(client):
                await _until(lambda: not cloud_cell.read_engine_enabled() or cell_read_engine._comparer.shadow is not None)
                return await scenario(client)

            return _run(SlowClient(app, engine), attached if opens else scenario)
        finally:
            mcp._evermatter_local_runtime_activation._shutdown.set()

    return SimpleNamespace(key=key, vault=vault, engine=engine, serve=serve, monkeypatch=monkeypatch)


async def _read(cell, client, title="Kiln schedule", *, login=LOGIN_A):
    return await _tool(client, "read_page", {"page": title}, {} if login is None else _mcp_origin(cell.key, login))


async def _until(condition, seconds=20):
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, cell_read_engine.status()
        await asyncio.sleep(0.01)
    return found


def _said():
    return cell_read_engine.status()["comparison"]["read_memory"]


async def _once(**least):
    """The status of the page reads, once each of these counts is there and no comparison runs."""
    return await _until(lambda: (said := _said()) and all(said.get(name, 0) >= count for name, count in least.items())
                        and not cell_read_engine._comparer._busy and said)


async def _idle():
    await _until(lambda: not cell_read_engine._comparer._busy)


def _rows(vault, what="*"):
    with closing(sqlite3.connect(state_paths.vault_state_dir(vault) / read_door_shadow.SIDECAR_NAME)) as store:
        return store.execute(f"SELECT {what} FROM reads ORDER BY id").fetchall()


def _files(vault):
    return b"".join(file.read_bytes() for file in state_paths.vault_state_dir(vault).glob(f"{read_door_shadow.SIDECAR_NAME}*"))


def test_the_engine_is_asked_once_the_reply_has_left_and_about_one_request_at_a_time(cell):
    """Catches a caller who waits for the engine, a copy for each of many requests, and a request that nobody counts."""
    async def scenario(client):
        cell.engine.go.clear()
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        await _until(cell.engine.entered.is_set)
        assert (await _read(cell, client, "Choir rota"))["title"] == "Choir rota"
        cell.engine.go.set()
        said = await _once(compared=1)
        assert (said["mode"], said["compared"], said["equal"], said["different"]) == ("shadow", 1, 1, 0)
        assert said["not_compared"] == {"slots": 1}
        await _read(cell, client, "Hive inspection")
        assert (await _once(compared=2))["equal"] == 2

    cell.serve(scenario)
    assert cell.engine.left[0] == 1, "the engine was asked before the caller had the whole reply"
    assert [attempt.shadow for attempt in cell.engine.asked] == [True, True]


def test_a_difference_in_the_shadow_is_counted_and_changes_nothing_for_the_caller(cell):
    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        said = await _once(compared=1)
        assert (said["equal"], said["different"], said["withdrawn"]) == (0, 1, None)
        assert "truth differences" in said["blocks_a_switch"] or "$.reply.title:value" in str(said["blocks_a_switch"]), said
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        assert (await _once(compared=2))["mode"] == "shadow"

    cell.engine.fault = wrong
    cell.serve(scenario)


def test_a_reply_of_python_s_that_is_a_refusal_is_compared_too(cell):
    """Catches an engine that answers what Python refuses, and nobody hears of it."""
    async def scenario(client):
        assert (await _read(cell, client, "Missing page"))["error"]["code"]
        await _once()
        assert not _said()["different"]
        cell.engine.fault = lambda _reply, _attempt: {"title": "Missing page", "body": "From nowhere."}
        assert (await _read(cell, client, "Missing page"))["error"]["code"]
        assert (await _once(different=1))["different"] == 1

    cell.serve(scenario)


@pytest.mark.parametrize("stands", [False, True])
def test_a_change_between_the_two_reads_asks_both_once_more(cell, stands):
    """Catches a difference that only a change explains and that counts, and one that stands without it and does not."""
    stamps = iter(("before", "after"))
    cell.monkeypatch.setattr(read_door_shadow, "moment", lambda _root: ((next(stamps, "after"), 0, 0),))

    async def scenario(client):
        await _read(cell, client)
        await _until(lambda: len(_rows(cell.vault)) == 2)
        counts = (1, {}) if stands else (0, {"store_moved": 1})
        await _until(lambda: (_said().get("different"), _said().get("not_compared")) == counts)

    cell.engine.fault = lambda reply, _attempt: wrong(reply, None) if stands or len(cell.engine.asked) == 1 else reply
    cell.serve(scenario)
    assert len(cell.engine.asked) == 2
    assert [retry is not None for (retry,) in _rows(cell.vault, "retry_of")] == [False, True]


def test_a_read_that_the_tool_makes_twice_is_one_request(cell):
    """Catches the marks of a read that Python gave up, counted with those of the read that the caller got."""
    invoke, calls = writer_lease.invoke_command, []

    def moves_once(command, *given, **options):
        reply = invoke(command, *given, **options)
        calls.append(command.name)
        if calls == ["read_memory"]:
            raise _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")
        return reply

    cell.monkeypatch.setattr(writer_lease, "invoke_command", moves_once)

    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        said = await _once(compared=1)
        assert (said["compared"], said["equal"], said["not_compared"]) == (1, 1, {}), said

    cell.serve(scenario)


def test_a_read_that_outlives_its_request_holds_no_place(cell):
    """Catches a pair that nobody will ever begin, after which no request is compared any more."""
    answers = cell_read_compare.Comparer.python_answers

    def late(comparer, *given, **options):
        cell.monkeypatch.setattr(cell_read_compare.Comparer, "python_answers", answers)
        cell_read_compare._REQUEST.get().end()
        answers(comparer, *given, **options)

    async def scenario(client):
        cell.monkeypatch.setattr(cell_read_compare.Comparer, "python_answers", late)
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        assert not cell_read_engine._comparer._busy
        await _read(cell, client, "Choir rota")
        assert (await _once(compared=1))["compared"] == 1

    cell.serve(scenario)
    assert len(cell.engine.asked) == 1


def test_a_read_that_outlives_its_request_frees_no_other_place():
    """Catches a read that Python answers after all and that gives up a place which a later request holds by then."""
    request, pair = cell_read_compare._Request(), object()
    assert request.take(pair)
    assert request.end() == [pair]
    assert not request.let_go(pair)


@pytest.mark.parametrize("who", ["a caller without a gateway's proof", "another reader than the owner"])
def test_nobody_but_the_owner_is_compared_or_counted(cell, who):
    async def scenario(client):
        if who == "another reader than the owner":
            cell.monkeypatch.setattr(raw_protection, "is_owner", lambda _who: False)
            await _read(cell, client)
        else:
            await _read(cell, client, login=None)
        await asyncio.sleep(0.3)
        said = await _once()
        assert (said["compared"], said["not_compared"]) == (0, {})

    cell.serve(scenario)
    assert not cell.engine.asked and not _rows(cell.vault)


def test_a_wrong_reply_that_a_second_read_confirms_gives_the_command_back(cell, caplog):
    """Catches a command that goes on with wrong replies, and a next worker that does not know of the first one's."""
    cell.monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "shadow")  # so that the rows stay

    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Another page"
        said = await _until(lambda: _said()["mode"] == "off" and _said()["different"] and _said())
        assert said["withdrawn"]["since"] and said["withdrawn"]["classes"]
        assert (await _read(cell, client))["title"] == "Kiln schedule"

    cell.engine.fault = wrong
    cell.serve(scenario, "on")
    sampled, confirms = cell.engine.asked
    assert sampled.sampled and not sampled.shadow and confirms.shadow and confirms.confirms
    assert [(row[0], row[1] is None) for row in _rows(cell.vault, "reason, retry_of")] == [("served", True), ("served", False)]
    assert "cell_read_withdrawn" in caplog.text

    async def later(client):
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        assert _said()["mode"] == "off" and _said()["withdrawn"]["classes"]

    cell.serve(later, "on")
    assert len(cell.engine.asked) == 2


def test_a_wrong_reply_that_the_second_read_does_not_confirm_is_only_counted(cell):
    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Another page"
        said = await _once(different=1)
        assert (said["mode"], said["withdrawn"]) == ("on", None)

    cell.engine.fault = lambda reply, _attempt: wrong(reply, None) if len(cell.engine.asked) == 1 else reply
    cell.serve(scenario, "on")
    assert len(cell.engine.asked) == 2


def test_an_equal_sample_is_asked_of_python_once_the_caller_has_it(cell):
    """Catches a served command that nobody checks, and a check of every reply."""
    replies_at_python = []
    invoke = writer_lease.invoke_command

    def noted(command, *given, **options):
        if threading.current_thread().name == "cell-read-compare":
            replies_at_python.append(cell.engine.replies)
        return invoke(command, *given, **options)

    cell.monkeypatch.setattr(writer_lease, "invoke_command", noted)

    async def scenario(client):
        await _read(cell, client)
        assert (await _once(compared=1))["equal"] == 1
        assert (await _read(cell, client, "Choir rota"))["title"] == "Choir rota"
        await asyncio.sleep(0.2)
        said = await _once()
        assert (said["compared"], said["not_compared"]) == (1, {}), "the pause after a sample is over too early"

    cell.monkeypatch.setattr("evermatter.read_door_ingress.SAMPLE_PAUSE", 10_000)
    cell.serve(scenario, "on")
    assert replies_at_python == [1]
    assert [attempt.sampled for attempt in cell.engine.asked] == [True, False]


def test_a_command_that_an_earlier_release_gave_back_runs_in_the_shadow_first(cell):
    """Catches an upgrade after which a command that was wrong serves again before anybody compared it."""
    with cell.monkeypatch.context() as earlier, closing(read_door_shadow.Shadow(cell.vault)) as store:
        earlier.setattr(read_door_shadow, "__version__", "0.0.1")
        store.withdraw("read_memory", "2026-03-01T08:00:00+00:00", ["truth"])

    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        said = await _once(compared=1)
        assert (said["mode"], said["withdrawn"]["release"]) == ("shadow", "0.0.1")
        cell.monkeypatch.setattr(read_door_shadow.Shadow, "against_return", lambda _self, _command: [])
        await _until(lambda: _said()["mode"] == "on")
        cell.engine.fault = wrong
        assert (await _read(cell, client))["title"] == "Another page"

    cell.serve(scenario, "on")


def test_no_word_of_a_request_stands_in_the_store_or_the_log(cell, caplog):
    """Catches a title in a row of a difference, which a door keeps, and a log line that quotes one."""
    async def scenario(client):
        for number, title in enumerate(PAGES, 1):
            await _read(cell, client, title)
            await _once(different=number)

    cell.engine.fault = wrong
    privacy_log.install_hosted_log_redaction()
    with caplog.at_level(logging.DEBUG, "evermatter"):
        cell.serve(scenario)
    assert _rows(cell.vault, "request IS NULL, length(input)") == [(1, 16)] * 3
    said = _files(cell.vault) + "\n".join(KeyValueFormatter().format(record) for record in caplog.records).encode()
    assert not [word for word in PRIVATE if word.encode() in said]
    own = "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("evermatter.cell_read"))
    assert not [word for word in PRIVATE if word in own]


def test_the_owner_s_own_setting_keeps_the_words_of_a_difference_until_it_is_gone(cell):
    async def scenario(client):
        await _read(cell, client, "Choir rota")
        await _once(compared=1)
        cell.engine.fault = wrong
        await _read(cell, client)
        await _once(different=1)

    async def nothing(_client):
        await asyncio.sleep(0)

    cell.monkeypatch.setenv(cell_read_compare.WORDS_ENV, "on")
    cell.serve(scenario)
    equal, different = _rows(cell.vault, "request")
    assert equal == (None,) and "Kiln schedule" in different[0]
    cell.monkeypatch.setenv(cell_read_compare.WORDS_ENV, "yes")  # only "on" says so
    cell.serve(nothing)
    assert _rows(cell.vault, "request IS NULL, length(input)") == [(1, 16)] * 2
    assert b"Kiln" not in _files(cell.vault)


@pytest.mark.parametrize("ends", ["every command is off", "the engine is switched off", "the last command is given back"])
def test_the_rows_go_once_nothing_is_compared_and_the_counts_stay(cell, ends):
    async def scenario(client):
        await _read(cell, client)
        await _once(compared=1)

    async def until_gone(_client):
        await _until(lambda: not _rows(cell.vault))

    cell.serve(scenario, "shadow")
    digests = [digest for (digest,) in _rows(cell.vault, "input")]
    assert len(digests) == 1
    if ends == "the last command is given back":
        async def wrongly(client):
            await _read(cell, client)
            await _until(lambda: _said()["withdrawn"] and not _rows(cell.vault))

        cell.engine.fault = wrong
        cell.serve(wrongly, "on")
    else:
        if ends == "the engine is switched off":
            cell.monkeypatch.setenv(cloud_cell.READ_ENGINE_ENV, "off")
        cell.serve(until_gone, "off" if ends == "every command is off" else "shadow")
    assert digests[0].encode() not in _files(cell.vault)
    with closing(read_door_shadow.Shadow(cell.vault)) as store:
        found = store.this_release("read_memory")
        assert found["same"]["count"] == 1
        assert ("read_memory" in store.withdrawn()) == (ends == "the last command is given back")


def test_a_login_that_has_ended_reads_nothing_more(cell):
    """Catches a read of Python's with a login that the cell no longer serves."""
    asked = []
    invoke = writer_lease.invoke_command
    cell.monkeypatch.setattr(writer_lease, "invoke_command", lambda command, *given, **options: (
        asked.append(threading.current_thread().name), invoke(command, *given, **options))[1])

    def ends():
        cell.monkeypatch.setattr(principal, "cloud_owner_binding_matches", lambda _cell: False)

    async def scenario(client):
        cell.engine.on_left = ends
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        await _idle()

    cell.serve(scenario, "on")
    assert len(cell.engine.asked) == 1 and "cell-read-compare" not in asked
    with closing(read_door_shadow.Shadow(cell.vault)) as store:
        found = store.this_release("read_memory")
        assert (found["sampled"], found["compared"]) == (1, 0) and "login_ended" in found["summary"]


def test_short_memory_rests_the_comparisons(cell):
    async def scenario(client):
        cell.monkeypatch.setattr(media_brakes, "short_of_memory", lambda: True)
        await _read(cell, client)
        await _until(lambda: _said()["not_compared"] == {"memory": 1})
        cell.monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
        await _read(cell, client)
        await _until(lambda: _said()["not_compared"] == {"memory": 1, "resting": 1})

    cell.serve(scenario)
    assert not cell.engine.asked


def test_an_engine_that_is_late_three_times_rests(cell):
    def late(_reply, _attempt):
        raise read_door_serve.Pass("engine_timeout")

    async def scenario(client):
        for _ in range(4):
            await _read(cell, client)
            await _idle()
        await _until(lambda: _said()["not_compared"] == {"engine_timeout": 3, "resting": 1})

    cell.engine.fault = late
    cell.serve(scenario)
    assert len(cell.engine.asked) == 3


def test_a_busy_worker_compares_nothing(cell):
    """Catches a comparison beside the requests of callers, which would wait for it."""
    cell.monkeypatch.setattr(cell_read_compare, "QUIET_SECONDS", 0.1)
    go, runs = threading.Event(), threading.Event()

    def request():
        with foreground_priority.foreground():
            runs.set()
            go.wait(20)

    async def scenario(client):
        other = threading.Thread(target=request)
        other.start()
        await _until(runs.is_set)
        await _read(cell, client)
        await _until(lambda: _said()["not_compared"] == {"busy": 1})
        go.set()
        other.join()
        await _read(cell, client)
        assert (await _once(compared=1))["equal"] == 1

    try:
        cell.serve(scenario)
    finally:
        go.set()


def test_an_engine_that_does_not_run_is_counted_and_python_answers(cell):
    async def scenario(client):
        cell.engine.up = False
        assert cell_read_engine.status()["attached"] is False
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        await _until(lambda: _said()["not_compared"] == {"engine_unavailable": 1})

    cell.serve(scenario)
    assert not cell.engine.asked


def test_an_engine_answers_nobody_while_the_withdrawn_commands_cannot_be_read(cell):
    """Catches a command that was given back and serves again because its store is broken."""
    store = state_paths.vault_state_dir(cell.vault) / read_door_shadow.SIDECAR_NAME
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_bytes(b"no database, but as long as the head of one would be" * 100)
    cell.monkeypatch.setattr(cell_read_compare, "RETRY_SECONDS", 0.1)

    async def scenario(client):
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        said = cell_read_engine.status()
        assert (said["attached"], said["reason"], said["comparison"]["read_memory"]["mode"]) == (
            False, "comparison_store", "off")
        store.unlink()
        await _until(lambda: cell_read_engine.status()["attached"])
        assert (await _read(cell, client))["title"] == "Another page"

    cell.engine.fault = wrong
    cell.serve(scenario, "on", opens=False)


@pytest.mark.parametrize("part", [(read_door_verdict, "judged"), (media_brakes, "short_of_memory")], ids=["judge", "brake"])
def test_a_comparison_that_fails_costs_no_caller_anything_and_says_no_text(cell, caplog, part):
    """Catches a fault that ends the comparer's thread, after which nothing is compared and nothing is said."""
    works = getattr(*part)

    def breaks(*given, **options):
        cell.monkeypatch.setattr(*part, works)
        raise RuntimeError("Kiln schedule")

    async def scenario(client):
        cell.monkeypatch.setattr(*part, breaks)
        assert (await _read(cell, client))["title"] == "Kiln schedule"
        await _until(lambda: _said()["not_compared"] == {"error": 1})
        await _read(cell, client)
        assert (await _once(compared=1))["equal"] == 1

    cell.serve(scenario)
    failed = [KeyValueFormatter().format(record) for record in caplog.records if "comparison_failed" in record.getMessage()]
    assert len(failed) == 1 and "RuntimeError" in failed[0] and "Kiln" not in failed[0], failed


@pytest.mark.parametrize("waits_for", ["the engine", "Python"])
def test_a_worker_ends_in_the_middle_of_a_comparison(cell, waits_for):
    """Catches a stop that waits for a read which nobody wants, and a half comparison that counts as a whole one."""
    invoke, entered = writer_lease.invoke_command, threading.Event()

    def slowly(command, *given, **options):
        if threading.current_thread().name != "cell-read-compare":
            return invoke(command, *given, **options)
        entered.set()
        while True:  # A long read, which asks between its steps whether it may go on.
            request_budget.checkpoint()
            time.sleep(0.01)

    async def scenario(client):
        if waits_for == "Python":
            cell.monkeypatch.setattr(writer_lease, "invoke_command", slowly)
            await _read(cell, client)
            await _until(entered.is_set)
        else:
            cell.engine.go.clear()
            await _read(cell, client)
            await _until(cell.engine.entered.is_set)
            threading.Timer(0.3, cell.engine.go.set).start()
        cell.ended = time.monotonic()

    cell.serve(scenario, "on" if waits_for == "Python" else "shadow")
    assert time.monotonic() - cell.ended < cell_read_compare.STOP_SECONDS
    assert cell_read_engine._comparer is None and not _rows(cell.vault)
    assert not [thread for thread in threading.enumerate() if thread.name == "cell-read-compare"]
    with closing(read_door_shadow.Shadow(cell.vault)) as store:
        assert "stopped" in str(store.this_release("read_memory"))
