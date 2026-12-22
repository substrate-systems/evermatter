"""A relocation prepares on its request's worker, and a store-mode write waits only for the store thread.

A relocation derives and prepares its whole plan before it seals. It runs on the request's worker, so
a save sent meanwhile is not queued behind it, and only its seal visits the store thread. A call whose
caller stopped waiting keeps its seal or its refusal for the same call made again. A store-mode write
that is still running at the acknowledgement deadline ends as unconfirmed
(`MUTATION_ACKNOWLEDGEMENT_PENDING`). Each case drives the real dispatcher, the real service and its
store thread. Pages are invented. The relocation's own clock stands in for work that took time, so no
case depends on how fast the machine runs.
"""

from __future__ import annotations

import shutil
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT
from test_collection_store_s1_gate import LATER
from test_collection_store_service import call, service  # noqa: F401
from test_collection_store_writer import CID
from test_name_drift import AREA, _page, _pier_batch, _put

from evermatter import curation, relocate, request_budget, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime

#: The acknowledgement window of a call: its request budget less the delivery reserve. It is wide,
#: so that real work on a loaded machine never ends a call before the clock does.
WINDOW_SECONDS = 40.0


class _Clock:
    """The relocation's clock: the real one, moved on by `ahead` for work that took that long."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead

    def __getattr__(self, name: str) -> object:
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    relocation_clock = _Clock()
    monkeypatch.setattr(relocate, "time", relocation_clock)
    return relocation_clock


@pytest.fixture
def served(service, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """The served vault with its schema and top index, and the store routing that sends a curation
    write to the store thread as a store-mode vault does. A relocation's preparation stays on its own
    worker (`curation.prepares_beside_store`)."""
    root = service.root
    schema = "Knowledge Base/_Schema"
    shutil.copytree(FIXTURE_VAULT / schema, root / schema, dirs_exist_ok=True)
    # The top index anchors the name-drift review item.
    shutil.copy(FIXTURE_VAULT / "Knowledge Base/index.md", root / "Knowledge Base/index.md")
    routed = runtime.route_with_proof

    def to_the_store_thread(command, vault_root, arguments, *, write=False):
        if command == "maintain_memory" and write:
            return runtime.Routed(runtime._server(root))  # noqa: SLF001 -- the service's own store thread
        return routed(command, vault_root, arguments, write=write)

    monkeypatch.setattr(runtime, "route_with_proof", to_the_store_thread)
    return root


@pytest.fixture
def pier_pages(served: Path) -> list[str]:
    """Two pages whose names drift from their titles, in the served vault."""
    pages = []
    for number in (1, 2):
        pages.append(f"{AREA}/pier-note-{number}.md")
        _put(served, pages[-1], _page(f"Pier note {number}", number=60 + number))
    return pages


def _relocate(
    root: Path,
    clock: _Clock,
    action: str = "relocate",
    *,
    window: float = WINDOW_SECONDS,
    ahead: float = 0.0,
    **arguments: object,
) -> dict:
    """One MCP-shaped call: a request budget that the store thread's caller waits inside, and a
    relocation clock that starts `ahead` of the real one."""
    clock.ahead = ahead
    budget = request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + window)
    token = request_budget.set_current(budget)
    try:
        return call(root, "maintain_memory", mode="curation", curation_action=action, **arguments)
    finally:
        request_budget.reset_current(token)


def _spend_until(clock: _Clock, room: float) -> None:
    """Move the relocation's clock to `room` before the store stops waiting for the call."""
    deadline = writer_lease.acknowledgement_budget_deadline()
    clock.ahead += max(0.0, deadline - room - clock.monotonic())


def test_a_paused_review_logs_each_step_once_across_calls(
    served, clock, monkeypatch, caplog  # noqa: F811
) -> None:
    """A call total hides which step overran, and counting a kept prefix twice inflates the cost."""
    ref, _ = _pier_batch(served, monkeypatch, 3)
    caplog.set_level("INFO", logger="exomem.calls")

    # The first short call keeps the selection. The second keeps its first prepared step.
    for prepared in (0, 1):
        paused = _relocate(served, clock, review_ref=ref, ahead=100.0)
        assert paused["progress"]["prepared"] == prepared
    sealed = _relocate(served, clock, review_ref=ref)
    assert sealed["sealed"]

    rows = [
        dict(field.split("=", 1) for field in message.split() if "=" in field)
        for message in caplog.messages if "phase=relocate_" in message
    ]
    assert {row["phase"] for row in rows} >= {
        "relocate_scan", "relocate_select", "relocate_fit", "relocate_derive",
        "relocate_step", "relocate_pause", "relocate_seal",
    }
    assert len({row["request_id"] for row in rows}) == 3
    assert all(float(row["elapsed_ms"]) >= 0 for row in rows)
    steps = [int(row["ordinal"]) for row in rows if row["phase"] == "relocate_step"]
    assert steps == list(range(sealed["steps"]))


def test_a_relocation_that_spent_the_window_answers_preparing_and_the_next_call_goes_on(
    served, pier_pages, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a relocation whose derivation spent the acknowledgement window ran its first
    step anyway, because its check for the time left asked only for the delivery reserve, which the
    store's wait had already spent. The store gave up first, the caller heard that the outcome was
    unconfirmed, and no `preparing` answer arrived."""
    monkeypatch.setattr(relocate, "PAUSE_ROOM_SECONDS", 1.0)
    derive, prepare = relocate._derive, curation._prepare_step  # noqa: SLF001
    derived = []

    def derive_that_spent_the_window(*arguments, **keywords):
        if not derived:
            derived.append(True)
            _spend_until(clock, 0.5)
        return derive(*arguments, **keywords)

    def step_that_took_a_share(*arguments, **keywords):
        # Each move rewrites its own links, so the two pages make two steps: each takes more than
        # half of the window, so that a call holds room for one of them only.
        clock.ahead += WINDOW_SECONDS * 0.6
        return prepare(*arguments, **keywords)

    monkeypatch.setattr(relocate, "_derive", derive_that_spent_the_window)
    monkeypatch.setattr(curation, "_prepare_step", step_that_took_a_share)

    answers = [_relocate(served, clock, pages=pier_pages)]
    while answers[-1].get("phase") == "preparing" and len(answers) < 8:
        answers.append(_relocate(served, clock, pages=pier_pages))

    *paused, sealed = answers
    assert len(paused) >= 2 and all(answer["next_action"] == "relocate" for answer in paused)
    assert sealed["sealed"] is True and sealed["next_action"] == "apply"


@pytest.mark.parametrize(("action", "continues"), [("resume", True), ("propose", False)])
def test_a_store_call_that_outruns_its_caller_says_whether_the_same_call_goes_on(
    served, pier_pages, clock, monkeypatch, action: str, continues: bool  # noqa: F811
) -> None:
    """Failure caught: a caller of a store-mode `resume` whose step outlasted the store's wait was
    told to retry only with a replay identity that it cannot present, because the text that names
    the same call was set only on the in-process route. A call that does not continue keeps the
    replay-identity advice. (A relocation no longer queues on the store thread: its caller's own
    request holds the wait.)"""
    release, finished = threading.Event(), threading.Event()

    def held_past_the_window(real):
        def held(*arguments, **keywords):
            release.wait(30)
            try:
                return real(*arguments, **keywords)
            finally:
                finished.set()

        return held

    plan = {
        "version": 1,
        "title": "Rename one page",
        "steps": [
            {
                "step_id": "move-0001",
                "kind": "move",
                "args": {"old_path": pier_pages[0], "new_path": f"{AREA}/pier-note-one.md"},
            }
        ],
    }
    if continues:
        monkeypatch.setattr(curation, "resume", held_past_the_window(curation.resume))
        arguments = {"run_id": "0" * 32, "plan_id": "0" * 32}
    else:
        monkeypatch.setattr(curation, "_prepare_step", held_past_the_window(curation._prepare_step))  # noqa: SLF001
        arguments = {"plan": plan}

    try:
        with pytest.raises(OpError) as pending:
            _relocate(served, clock, action, window=1.0, **arguments)
    finally:
        release.set()

    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    remediation = pending.value.as_public_dict()["remediation"]
    assert ("same call" in remediation) is continues
    assert ("original replay identity" in remediation) is not continues
    assert finished.wait(10), "the store thread did not finish the accepted call"


def _seal_as_the_store_stops_waiting(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, *, room: float = 0.5
) -> None:
    """Make each seal end `room` seconds before the store stops waiting for its call, or after it
    when `room` is negative."""
    seal = curation.seal_proposal

    def late_seal(*arguments, **keywords):
        _spend_until(clock, room)
        return seal(*arguments, **keywords)

    monkeypatch.setattr(curation, "seal_proposal", late_seal)


@pytest.mark.parametrize(
    ("room", "kept"),
    [(-0.5, True), (0.5, False), (20.0, False)],
    ids=["after-the-deadline", "inside-the-pause-room", "well-before-the-deadline"],
)
def test_a_seal_is_kept_only_when_it_ends_after_its_caller_stopped_waiting(
    served, clock, monkeypatch, room: float, kept: bool  # noqa: F811
) -> None:
    """Failure caught: a seal that its caller could not hear was lost with the caller's wait, so the
    repeat scanned the corpus, prepared every step and sealed again, and could end late again without
    its answer ever arriving. A seal that its caller did hear was kept too, so a caller that changed
    its mind got the old plan back. The repeat is handed a kept seal once, while its run is still
    proposed, and a later call derives afresh."""
    ref, scans = _pier_batch(served, monkeypatch, 3)
    _seal_as_the_store_stops_waiting(clock, monkeypatch, room=room)

    first = _relocate(served, clock, review_ref=ref)
    repeat = _relocate(served, clock, review_ref=ref)
    after_the_repeat = len(scans)
    _relocate(served, clock, review_ref=ref)

    assert first["sealed"] is True
    if kept:
        assert (repeat["run_id"], repeat["plan_fingerprint"]) == (first["run_id"], first["plan_fingerprint"])
    assert (after_the_repeat, len(scans)) == ((1, 2) if kept else (2, 3)), "the scans show what each call was handed"


def test_a_kept_seal_stays_for_a_repeat_that_ends_late_too(
    served, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: the repeat that was handed a kept seal deleted it before it answered, so a
    repeat whose own answer was lost at the store's wait left the third identical call with nothing
    to be handed."""
    ref, scans = _pier_batch(served, monkeypatch, 3)
    _seal_as_the_store_stops_waiting(clock, monkeypatch, room=-0.5)

    first = _relocate(served, clock, review_ref=ref)
    late_repeat = _relocate(served, clock, review_ref=ref, ahead=100.0)
    third = _relocate(served, clock, review_ref=ref)

    assert late_repeat["run_id"] == third["run_id"] == first["run_id"]
    assert len(scans) == 1, "the third call prepared the batch again"


def test_a_kept_seal_is_not_handed_back_once_its_run_was_applied(
    served, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a kept seal was handed back after a caller that received it had applied the
    run to completion, so the next identical call answered with the completed run as a proposal and
    the next batch was never proposed."""
    ref, scans = _pier_batch(served, monkeypatch, 3)
    _seal_as_the_store_stops_waiting(clock, monkeypatch, room=-0.5)
    first = _relocate(served, clock, review_ref=ref)
    run = {"run_id": first["run_id"], "plan_id": first["plan_id"]}

    applied = _relocate(
        served,
        clock,
        "apply",
        **run,
        expected_plan_fingerprint=first["plan_fingerprint"],
        why="Approved.",
    )
    while applied["phase"] == "executing":
        applied = _relocate(served, clock, "resume", **run)
    assert applied["phase"] == "completed"
    with pytest.raises(curation.CurationError) as nothing_left:
        _relocate(served, clock, review_ref=ref)

    assert nothing_left.value.code == "RELOCATE_REVIEW_ITEM_EMPTY"
    assert len(scans) == 2, "the call was answered from the kept seal"


def _refuse_the_first_derivation(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, *, room: float
) -> None:
    """Make the first seal refuse `room` seconds before the store stops waiting for its call, or
    after it when `room` is negative. Later seals go through, as after the cause was fixed."""
    seal = curation.seal_proposal
    refused: list[bool] = []

    def refuse_once(*arguments, **keywords):
        if refused:
            return seal(*arguments, **keywords)
        refused.append(True)
        _spend_until(clock, room)
        raise curation.CurationError("CURATION_BINDING_STALE", "a page changed while it was prepared")

    monkeypatch.setattr(curation, "seal_proposal", refuse_once)


def test_a_refusal_that_ends_after_the_store_stopped_waiting_is_handed_back_once(
    served, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a refusal that ended after the store stopped waiting was lost with its
    caller's wait, so each repeat of a derivation that overran and then refused overran and refused
    again, and no call ever heard the refusal while the text said that what the call finished is
    kept. The repeat is handed the refusal once, and the call after it derives afresh."""
    ref, scans = _pier_batch(served, monkeypatch, 3)
    _refuse_the_first_derivation(clock, monkeypatch, room=-0.5)

    with pytest.raises(curation.CurationError) as first:
        _relocate(served, clock, review_ref=ref)
    with pytest.raises(curation.CurationError) as repeat:
        _relocate(served, clock, review_ref=ref)
    after_the_repeat = len(scans)
    fresh = _relocate(served, clock, review_ref=ref)

    assert (repeat.value.code, repeat.value.reason) == (first.value.code, first.value.reason)
    assert after_the_repeat == 1, "the repeat derived the plan again"
    assert fresh["sealed"] is True and len(scans) == 2, "the call after it was handed the refusal again"


def test_an_empty_review_item_found_after_the_store_stopped_waiting_is_handed_back_once(
    served, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: the refusal of the scan that chooses a review item's batch was dropped with
    the preparation, so on a vault whose scan outlasts the window each repeat scanned the corpus
    again and refused late again, while the pending text said that the call's progress is kept."""
    ref, _scans = _pier_batch(served, monkeypatch, 3)
    covered = curation._pages_of_review_item  # noqa: SLF001 -- the scan that chooses the batch
    scanned: list[bool] = []

    def empty_once_the_window_is_spent(*arguments, **keywords):
        scanned.append(True)
        if len(scanned) > 1:
            return covered(*arguments, **keywords)
        _spend_until(clock, -0.5)
        return []

    monkeypatch.setattr(curation, "_pages_of_review_item", empty_once_the_window_is_spent)

    with pytest.raises(curation.CurationError) as first:
        _relocate(served, clock, review_ref=ref)
    with pytest.raises(curation.CurationError) as repeat:
        _relocate(served, clock, review_ref=ref)
    scans_for_the_repeat = len(scanned)
    fresh = _relocate(served, clock, review_ref=ref)

    assert first.value.code == repeat.value.code == "RELOCATE_REVIEW_ITEM_EMPTY"
    assert scans_for_the_repeat == 1, "the repeat scanned the corpus again"
    assert fresh["sealed"] is True and len(scanned) == 2, "the call after it was refused again"


def test_a_refusal_that_ends_inside_the_pause_room_is_not_kept(
    served, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: every refusal was kept, so a caller that heard a refusal, fixed its cause and
    made the same call again was refused again by the kept answer, without the plan being derived
    from the vault as it now is. Only a refusal that its caller could not hear is kept."""
    ref, scans = _pier_batch(served, monkeypatch, 3)
    _refuse_the_first_derivation(clock, monkeypatch, room=0.5)

    with pytest.raises(curation.CurationError):
        _relocate(served, clock, review_ref=ref)
    repeat = _relocate(served, clock, review_ref=ref)

    assert repeat["sealed"] is True
    assert len(scans) == 2, "the repeat was refused by a kept answer"


@contextmanager
def _relocating_while_its_first_step_is_held(served: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch, pages):
    """A relocation of `pages` on its own worker, held in its first step; yields what it has prepared
    and the thread's answer. The step goes on when the block ends."""
    release, entered = threading.Event(), threading.Event()
    prepared: list[str] = []
    answers: list[dict] = []
    prepare = curation._prepare_step  # noqa: SLF001

    def step_held_until_released(*arguments, **keywords):
        prepared.append("step")
        entered.set()
        assert release.wait(30), "the test released the held step"
        return prepare(*arguments, **keywords)

    monkeypatch.setattr(curation, "_prepare_step", step_held_until_released)
    worker = threading.Thread(target=lambda: answers.append(_relocate(served, clock, pages=pages)), daemon=True)
    worker.start()
    try:
        assert entered.wait(30), "the relocation did not reach its first step"
        yield prepared, answers
    finally:
        release.set()
        worker.join(30)


def test_a_save_commits_within_its_wait_while_a_relocation_prepares(
    served, pier_pages, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a relocation prepared its whole plan on the store thread, so every save sent
    meanwhile queued behind it and was refused as busy when its wait ended, however long the
    preparation took."""
    with _relocating_while_its_first_step_is_held(served, clock, monkeypatch, pier_pages) as (_prepared, answers):
        saved = call(
            served,
            "record_memory",
            action="append",
            collection=CID,
            item={"title": "Saved beside a relocation"},
            item_key=LATER,
            why="a save while a relocation prepares",
        )
        assert answers == [], "the relocation was still preparing when the save committed"

    assert saved["outcome"] == "committed"
    assert answers[0]["sealed"] is True


def test_a_repeat_of_a_relocation_that_is_still_preparing_starts_no_second_preparation(
    served, pier_pages, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a caller that gave up on a slow relocation and sent it again started a second
    preparation of the same pages beside the first, so each retry doubled the work that made the
    first one slow. The repeat answers that the call is still preparing and when to ask again, takes
    none of the first call's progress and prepares nothing."""
    with _relocating_while_its_first_step_is_held(served, clock, monkeypatch, pier_pages) as (prepared, answers):
        repeat = _relocate(served, clock, pages=pier_pages)
        prepared_for_the_repeat = len(prepared)

    assert (repeat["phase"], repeat["sealed"], repeat["progress"]["this_call"]) == ("preparing", False, 0)
    assert repeat["next_action"] == "relocate"
    assert repeat["retry_after_ms"] > 0, "the repeat was told to ask again at once"
    assert prepared_for_the_repeat == 1, "the repeat prepared a step of its own"
    assert answers[0]["sealed"] is True
    assert len(prepared) == answers[0]["steps"], "a step was prepared twice"


@pytest.mark.parametrize("budgeted", [True, False], ids=["connector-request", "unbudgeted-caller"])
def test_an_apply_on_the_store_thread_whose_store_deadline_passed_starts_no_step(
    served, pier_pages, clock, monkeypatch, budgeted: bool  # noqa: F811
) -> None:
    """Failure caught: a curation call that the store thread runs kept starting steps after the
    store had stopped waiting for its acknowledgement, so it ran on, and committed, long after its
    caller gave up. Once the deadline that the store thread reads has passed, the call starts no
    step and answers with its progress and `retry_after`, and the next call goes on. A caller with no
    request budget still waits only until the store's deadline, so its call stops there too."""
    sealed = _relocate(served, clock, pages=pier_pages)
    assert sealed["sealed"] is True
    run = {"run_id": sealed["run_id"], "plan_id": sealed["plan_id"]}
    store_thread = runtime._server(served.resolve()).thread  # noqa: SLF001 -- the service's own store thread
    real = writer_lease.acknowledgement_budget_deadline

    def passed_on_the_store_thread(*arguments, **keywords):
        # Only the store thread reads a passed deadline, so the caller's own wait is untouched.
        if threading.current_thread() is store_thread:
            return time.monotonic() - 1.0
        return real(*arguments, **keywords)

    with monkeypatch.context() as passed:
        passed.setattr(writer_lease, "acknowledgement_budget_deadline", passed_on_the_store_thread)
        approval = {**run, "expected_plan_fingerprint": sealed["plan_fingerprint"], "why": "Approved."}
        if budgeted:
            applied = _relocate(served, clock, "apply", **approval)
        else:
            applied = call(served, "maintain_memory", mode="curation", curation_action="apply", **approval)

    assert applied["next_action"] == "resume", applied
    assert applied["retry_after"] == 0
    assert applied["progress"] == {"steps": len(pier_pages), "committed": 0, "this_call": 0}
    assert curation.CurationStore(served).reconstruct(run["run_id"])["receipts"] == []
    while applied["phase"] in {"approved", "executing"}:
        applied = _relocate(served, clock, "resume", **run)
    assert applied["phase"] == "completed", applied
    assert applied["progress"]["committed"] == len(pier_pages)


def test_a_call_whose_claim_was_taken_over_does_not_release_the_new_calls_claim(
    clock, tmp_path: Path  # noqa: F811
) -> None:
    """Failure caught: a call held its key past its time and another took it over, and the first call's
    exit then released the key by name, so the new call was no longer claimed and a repeat started a
    second preparation beside it."""
    stale, current = ExitStack(), ExitStack()
    with stale, current:
        assert stale.enter_context(relocate._claimed(tmp_path, "one-call")) is True  # noqa: SLF001
        clock.ahead = relocate.PREPARATION_TTL_SECONDS + 1
        assert current.enter_context(relocate._claimed(tmp_path, "one-call")) is True  # noqa: SLF001

        stale.close()

        with relocate._claimed(tmp_path, "one-call") as repeat:  # noqa: SLF001
            assert repeat is False, "the stale call's exit dropped the new call's claim"
