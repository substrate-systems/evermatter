"""The guard of the topic offer costs a save a short wait at most, and a queued save nothing.

The guard decides every collection view of the vault before a save may offer a topic. The offer is
optional, so a long guard gives it up: the client of a direct save, and every save queued behind a
replayed one, would otherwise wait for a suggestion that nobody asked for.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_collection_store_view_paths import CID, KEY, OPEN, _as
from test_collection_store_view_paths import routed as routed
from test_collection_store_view_paths import store as store
from test_collection_store_view_paths import vault as governed  # noqa: F401 - a fixture
from test_collection_store_writer import OTHER, manifest_path, manifest_text
from test_context_catalogue import INSIGHTS, _built
from test_topic_carrier_considerations import TAG, _world
from test_topic_carrier_considerations import world as world
from test_write_intake import (
    _command,
    _Hold,
    _send,
    _short_intake_wait,  # noqa: F401 - the queue's short wait, for every test here
    _wait_for_state,
)
from test_write_intake import drainer as drainer
from test_write_intake import managers as managers

from evermatter import mutation_lock, request_budget, vocabulary_delivery
from evermatter import topic_carrier_considerations as tcc
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, owner_principal, request_scope

_WAIT_SECONDS = 30.0
#: The limit that a save's guard must keep, in seconds.
_LIMIT = 0.5
WRITTEN = f"{INSIGHTS}/quay-0.md"


def _guard(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """Answer the offer's guard alone: every other caller of the aggregate keeps the real one."""
    monkeypatch.setattr(tcc, "egress", SimpleNamespace(owner_only_aggregate=answer))


def _edit(number: int) -> dict[str, Any]:
    return {
        "path": f"{INSIGHTS}/quay-{number}.md", "why": "The survey closed.",
        "operation": {"kind": "replace_string", "old_string": "Body.", "new_string": f"Surveyed berth {number}."},
    }


class _Clock:
    """The budget's clock: it moves only by what a test adds, and by `tick` seconds each time a guard reads it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.start = time.monotonic()
        self.added = self.tick = 0.0
        self.asked = 0
        monkeypatch.setattr(request_budget, "time", SimpleNamespace(monotonic=self.monotonic))

    def monotonic(self) -> float:
        if self.tick:
            self.asked += 1
            self.added += self.tick
        return self.start + self.added


# -- a replayed save ------------------------------------------------------------------------


def test_a_replayed_save_never_asks_the_guard_and_the_next_queued_save_settles(
    world: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the queue thread ran the guard before it settled the row, so every later save waited for it."""
    asked, let_go = threading.Event(), threading.Event()

    def held_open(*_arguments: object, **_options: object) -> None:
        asked.set()
        let_go.wait(_WAIT_SECONDS * 3)

    _guard(monkeypatch, held_open)
    _writer, holder = managers
    try:
        with _Hold(holder, world):
            first = _send(_command("edit_memory"), world, _edit(0))["queued_write"]["ref"]
            second = _send(_command("edit_memory"), world, _edit(1), scope="principal:session-b")["queued_write"]["ref"]
        _wait_for_state(world, first, "applied")
        _wait_for_state(world, second, "applied")
        assert not asked.is_set()
    finally:
        let_go.set()

    # The offer was waiting all along: the replays reserved nothing, so a direct save still gives it.
    _guard(monkeypatch, lambda *_arguments, **_options: None)
    with library_scope():
        offered = vocabulary_delivery._with_carrier_advisory(world, {"state": "committed"}, WRITTEN)  # noqa: SLF001
    assert offered["vocabulary_advisory"]["family"] == tcc.FAMILY


# -- a direct save --------------------------------------------------------------------------


def _endless(clock: _Clock, seen: dict[str, Any]):
    """A guard that ends only when its checkpoint stops it, a tenth of a second at a time."""

    def walk(*_arguments: object, checkpoint: Any = None, **_options: object) -> None:
        began = clock.added
        # Without a checkpoint nothing could ever stop this walk, so the test ends it and says so.
        while seen.setdefault("limited", checkpoint is not None):
            try:
                checkpoint()
            except request_budget.ReadBudgetExhausted:
                seen["ran"] = clock.added - began
                raise
            clock.added += 0.1

    return walk


def test_a_direct_save_gives_up_a_guard_that_does_not_end_and_keeps_its_committed_reply(
    world: Path, managers, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, seen = _Clock(monkeypatch), {}
    _guard(monkeypatch, _endless(clock, seen))
    budget = request_budget.RequestBudget(seconds=600)
    token = request_budget.set_current(budget)
    try:
        reply = _send(_command("edit_memory"), world, _edit(0))
    finally:
        request_budget.reset_current(token)

    assert seen["limited"]
    assert tcc.GUARD_SECONDS == _LIMIT
    assert 0.3 < seen["ran"] < 0.7
    assert reply["path"] == WRITTEN and reply["after_hash"]
    assert "Surveyed berth 0." in (world / WRITTEN).read_text(encoding="utf-8")
    # The same reply as a save whose guard says no, apart from the reminder that one conversation gets once.
    _guard(monkeypatch, lambda *_arguments, **_options: {"available": False, "reason": "audience_restricted"})
    refused = _send(_command("edit_memory"), world, _edit(1))
    assert "vocabulary_advisory" not in reply and reply.keys() - {"next_action"} == refused.keys()
    assert reply["user_summary"].replace("quay-0", "quay-1") == refused["user_summary"]
    # The stop is the offer's own: the call around it lost no time to it and reports nothing left out.
    assert budget.remaining() > 0
    assert not budget.yielded() and "budget" not in reply


def test_a_direct_save_still_gives_an_offer_that_is_ready_within_the_limit(
    world: Path, managers, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock(monkeypatch)
    # A slow machine must not cost this test the offer through the advice's other, separate wait.
    monkeypatch.setattr(mutation_lock, "OPTIONAL_WAIT_SECONDS", _WAIT_SECONDS)

    def quick(*_arguments: object, checkpoint: Any = None, **_options: object) -> None:
        clock.added += _LIMIT / 5
        if checkpoint is not None:
            checkpoint()

    _guard(monkeypatch, quick)
    reply = _send(_command("edit_memory"), world, _edit(0))

    assert reply["path"] == WRITTEN and reply["after_hash"]
    assert reply["vocabulary_advisory"]["family"] == tcc.FAMILY


def test_explicit_review_asks_the_guard_without_a_limit(world: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    given = []
    _guard(monkeypatch, lambda *_arguments, **options: given.append(options.get("checkpoint")))
    with library_scope():
        assert tcc.rank(world)
    assert given == [None]


# -- a stopped guard is not asked again for a while ----------------------------------------------


class _Asked:
    """A guard that the test answers, with the times it was asked and the times an offer was counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = _Clock(monkeypatch)
        self.answer = self.stop
        self.asked = self.counted = 0
        counts = tcc._cached_counts  # noqa: SLF001

        def guard(*_arguments: object, checkpoint: Any = None, **_options: object) -> Any:
            self.asked += 1
            return self.answer(checkpoint)

        def counting(*arguments: Any) -> Any:
            self.counted += 1
            return counts(*arguments)

        _guard(monkeypatch, guard)
        monkeypatch.setattr(tcc, "_cached_counts", counting)

    def stop(self, checkpoint: Any) -> None:
        """A guard that is still busy when its limit ends."""
        self.clock.added += _LIMIT * 2
        checkpoint()

    def offer(self, vault: Path, **caller: Any) -> Any:
        with request_scope(replace(owner_principal(surface="library"), **caller)):
            return tcc.after_write(vault, WRITTEN)


@pytest.fixture
def guard(world: Path, monkeypatch: pytest.MonkeyPatch) -> _Asked:
    return _Asked(monkeypatch)


def test_a_save_after_a_stopped_guard_neither_asks_it_nor_counts_for_it(world: Path, guard: _Asked) -> None:
    """Defect: a guard that never ends inside its limit cost every save the whole limit and gave none an offer."""
    assert guard.offer(world) is None
    assert (guard.asked, guard.counted) == (1, 1)
    guard.answer = lambda _check: None
    for _save in range(3):
        assert guard.offer(world) is None
    assert (guard.asked, guard.counted) == (1, 1)


def _refuse(_check: Any) -> dict[str, Any]:
    return {"available": False, "reason": "audience_restricted"}


def _fail(_check: Any) -> None:
    raise OSError("the guard could not read a view")


@pytest.mark.parametrize("answer", [_refuse, _fail])
def test_a_guard_that_was_not_stopped_is_asked_by_the_next_save(world: Path, guard: _Asked, answer: Any) -> None:
    guard.answer = answer
    assert guard.offer(world) is None
    guard.answer = lambda _check: None
    assert guard.offer(world).family == tcc.FAMILY
    guard.answer = _refuse
    assert guard.offer(world) is None
    assert guard.asked == 3


def test_a_stop_by_the_calls_own_deadline_is_not_the_guards(world: Path, guard: _Asked) -> None:
    def nearly_over(checkpoint: Any) -> None:
        guard.clock.added += _LIMIT / 5
        checkpoint()

    guard.answer = nearly_over
    token = request_budget.set_current(request_budget.RequestBudget(seconds=_LIMIT / 10))
    try:
        assert guard.offer(world) is None
    finally:
        request_budget.reset_current(token)
    guard.answer = lambda _check: None
    assert guard.offer(world).family == tcc.FAMILY


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock of the remembered stops, which moves only by what a test adds."""
    at = [1000.0]
    monkeypatch.setattr(tcc, "time", SimpleNamespace(monotonic=lambda: at[0]))
    return at


def _saves(vault: Path, guard: _Asked, now: list[float], *, every: float, until: float) -> list[float]:
    """Save once each `every` seconds until `until`; the times, from the first save, that asked the guard."""
    start, asked_at = now[0], []
    while now[0] - start < until:
        before = guard.asked
        guard.offer(vault)
        if guard.asked > before:
            asked_at.append(now[0] - start)
        now[0] += every
    return asked_at


def test_a_guard_that_two_stops_brought_further_gives_its_offer_within_a_few_saves(
    world: Path, guard: _Asked, now: list[float]
) -> None:
    """Defect: one stop withheld the offer for `COUNT_TTL_SECONDS`, also where the next questions would have
    ended, because a stopped guard keeps the views it decided."""
    guard.answer = lambda check: guard.stop(check) if guard.asked < 3 else None
    offered = []
    for _save in range(5):
        offered.append(guard.offer(world) is not None)
        now[0] += 60
    assert any(offered)
    assert guard.asked >= 3


@pytest.mark.parametrize("every", [5, 60, 400])
def test_a_guard_that_never_ends_is_asked_a_few_times_in_a_session(
    world: Path, guard: _Asked, now: list[float], every: float
) -> None:
    asked_at = _saves(world, guard, now, every=every, until=tcc.COUNT_TTL_SECONDS)
    assert 2 <= len(asked_at) <= 4
    pauses = [later - earlier for earlier, later in zip(asked_at, asked_at[1:], strict=False)]
    assert pauses == sorted(pauses)
    # The pause stops growing there, so a guard that became quicker is asked again.
    later = _saves(world, guard, now, every=every, until=3 * tcc.COUNT_TTL_SECONDS)
    assert 2 <= len(later) <= 4


@pytest.mark.parametrize("answer", [None, {"available": False, "reason": "audience_restricted"}])
def test_an_answer_ends_the_series_of_stops(
    world: Path, guard: _Asked, now: list[float], answer: dict[str, Any] | None
) -> None:
    def pause() -> float:
        """Seconds from a stop until the guard is asked again."""
        asked, since = guard.asked, now[0]
        while guard.asked == asked:
            now[0] += 5
            guard.offer(world)
        return now[0] - since

    guard.offer(world)
    first, second = pause(), pause()
    assert second > first
    guard.answer = lambda _check: answer
    pause()
    guard.answer = guard.stop
    guard.offer(world)
    assert pause() == first


def test_a_guard_that_failed_leaves_the_series_as_it_was(world: Path, guard: _Asked, now: list[float]) -> None:
    """A failed read is no answer: it does not say that the guard ends inside its limit."""
    def fail_once(_check: Any) -> None:
        guard.answer = guard.stop
        raise OSError("the guard could not read a view")

    guard.offer(world)
    now[0] += tcc.STOP_PAUSE_SECONDS
    guard.answer = fail_once
    guard.offer(world)
    guard.offer(world)
    assert guard.asked == 3
    now[0] += tcc.STOP_PAUSE_SECONDS
    guard.offer(world)
    assert guard.asked == 3


def test_two_saves_that_waited_together_lengthen_the_pause_once(world: Path, guard: _Asked, now: list[float]) -> None:
    def together(check: Any) -> None:
        guard.answer = guard.stop
        guard.offer(world)
        guard.stop(check)

    guard.answer = together
    guard.offer(world)
    assert guard.asked == 2
    now[0] += tcc.STOP_PAUSE_SECONDS
    guard.offer(world)
    assert guard.asked == 3


def test_a_stop_holds_for_every_login_of_one_caller_and_for_no_other_caller(world: Path, guard: _Asked) -> None:
    """The guard reads a caller's purpose, never the login that the caller came by."""
    guard.offer(world, session_id="first")
    guard.answer = lambda _check: None
    assert guard.offer(world, session_id="second") is None
    assert guard.asked == 1
    assert guard.offer(world, session_id="second", purpose="survey").family == tcc.FAMILY


def _new_policy(vault: Path) -> None:
    scopes = vault / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True)
    (scopes / "quays.yaml").write_text(
        f"schema_version: 1\ngoverned_kind: scope\nid: {uuid.uuid4()}\nname: quays\n"
        "paths:\n  - Notes/Quays\n",
        encoding="utf-8",
    )


def _new_access(vault: Path) -> None:
    (vault / "Knowledge Base/_access.yaml").write_text("readonly:\n  - Sealed\n", encoding="utf-8")


def _new_registry(vault: Path) -> None:
    taxonomy = vault / "Knowledge Base/_Schema/source-taxonomy.yaml"
    taxonomy.write_text(taxonomy.read_text(encoding="utf-8") + "  tides: {label: Tides, path_label: Tides}\n",
                        encoding="utf-8")


@pytest.mark.parametrize("change", [_new_policy, _new_access, _new_registry])
def test_a_changed_policy_or_registry_asks_the_guard_again(world: Path, guard: _Asked, change: Any) -> None:
    guard.offer(world)
    change(world)
    guard.offer(world)
    assert guard.asked == 2
    guard.offer(world)
    assert guard.asked == 2


def test_the_remembered_stops_are_bounded(world: Path, guard: _Asked, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tcc, "COUNT_LIMIT", 3)
    for number in range(6):
        guard.offer(world, purpose=f"survey-{number}")
    assert guard.asked == 6
    assert len(tcc._STOPS) == 3  # noqa: SLF001
    guard.offer(world, purpose="survey-5")
    assert guard.asked == 6


def test_explicit_review_asks_the_guard_after_a_stop_and_without_a_limit(world: Path, guard: _Asked) -> None:
    guard.offer(world)
    given = []
    guard.answer = given.append
    with library_scope():
        assert tcc.rank(world)
        assert tcc.current(world, f"tag:{TAG}")
    assert given == [None, None]


# -- a stopped guard leaves nothing behind -----------------------------------------------------


@pytest.fixture
def offering(tmp_path: Path) -> Path:
    """A vault beside the store's own, whose tagged page has an offer to give."""
    pages = tmp_path / "pages"
    _world(pages)
    _built(pages)
    return pages


def _withhold(store: Any) -> None:
    store.connection.execute("UPDATE item_rows SET body='Changed in the store.' WHERE item_key=?", (KEY,))


@pytest.mark.parametrize("withheld", [False, True])
def test_a_stopped_guard_that_runs_again_in_full_gives_the_right_answer(
    offering: Path, governed, monkeypatch: pytest.MonkeyPatch, withheld: bool  # noqa: F811
) -> None:
    """The guard is stopped after every few questions in turn, history checks included, always from a cold cache."""
    if withheld:
        _withhold(governed)
    cache = governed.handle.release_cache
    clock = _Clock(monkeypatch)
    tick = 0.0

    def real_guard(_root: Path, **options: Any) -> Any:
        clock.tick, clock.asked = tick, 0
        try:
            return egress.owner_only_aggregate(governed.root, **options)
        finally:
            clock.tick = 0.0

    _guard(monkeypatch, real_guard)

    def offer() -> Any:
        return _as(governed, owner_principal(), lambda: tcc.after_write(offering, WRITTEN))

    cache.clear()
    tick = 1e-9
    whole = offer()
    asked = clock.asked
    assert (whole is None) == withheld
    assert asked > 20
    last = governed.connection.execute("SELECT MAX(txn_id) FROM txns WHERE collection_id=?", (CID,)).fetchone()[0]
    full = {key[0]: value[0] for key, value in cache.projections.items()}
    for stop in range(1, asked - 2, 3):
        cache.clear()
        tick = _LIMIT / stop
        assert offer() is None
        tcc._STOPS.clear()  # noqa: SLF001 - the next question is the guard's, not the memory of its stop
        assert clock.asked < asked
        assert not governed.connection.in_transaction
        assert all(window.through_txn == last for window in cache.history_windows.values())
        assert all(proof[0] == last for proof in cache.history.collections.values())
        assert all(full[key[0]] == value[0] for key, value in cache.projections.items())
        tick = 1e-9
        again = offer()
        assert (again and again.fingerprint) == (whole and whole.fingerprint)


def test_a_guard_stops_inside_the_check_of_one_long_history(
    governed, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """One view can carry a long history, so a stop only between two views would not bound the walk."""
    from evermatter.collection_store import history

    for count in range(12):
        container, version = governed.current_guards(CID, KEY)
        governed.update_record(CID, item_key=KEY, changes={"count": count}, expected_item_version=version,
                               expected_container_hash=container, why="recount")
    governed.reconcile_views()
    clock = _Clock(monkeypatch)
    verified = []
    verify_event = history.verify_event

    def spending(conn: Any, txn: Any, **options: Any) -> None:
        verified.append(txn["txn_id"])
        clock.added += _LIMIT / 4
        verify_event(conn, txn, **options)

    monkeypatch.setattr(history, "verify_event", spending)
    cache = governed.handle.release_cache
    cache.clear()

    def served() -> bool:
        check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=_LIMIT))
        return tcc._aggregate_served(governed.root, check=check)  # noqa: SLF001

    assert _as(governed, owner_principal(), served) is False
    assert 0 < len(verified) <= 5
    assert not cache.history.collections and not cache.history_windows
    assert _as(governed, owner_principal(), lambda: egress.owner_only_aggregate(governed.root)) is None
    assert OPEN in {key[0] for key in cache.projections}


def test_a_guard_stops_inside_the_render_of_one_long_log(store) -> None:  # noqa: F811
    """A whole log is one view too, and its render grows with its rows."""
    from evermatter.collection_store import log_view, views

    text = manifest_text(layout="markdown-log").replace(
        "  item: {level: 3, key: record_id}",
        "  item_heading: {level: 3, fields: [{name: title, type: string}], separator: ' · '}\n"
        "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n"
        "  insertion: newest-first",
    ).replace("    count: {type: integer}", "    count: {type: integer}\n"
                                            "    details: {type: array, items: {type: object}}")
    store.create_collection(manifest_path(), text, why="create")
    for key in (KEY, OTHER):
        store.append_record(CID, item={"title": f"Entry {key[:4]}"}, item_key=key, why="capture")
    store.reconcile_views()
    connection, manifest = store.connection, store._projection_manifest(CID)  # noqa: SLF001
    projection = {"kind": "log", "collection_id": CID}
    identity = views.store_identity(connection)
    rows = len(log_view.rows(connection, manifest))
    asked = []

    checked = views.render_view(connection, identity, projection, manifest, check=lambda: asked.append(None))
    assert checked == views.render_view(connection, identity, projection, manifest)
    assert rows == 2 and len(asked) >= rows
