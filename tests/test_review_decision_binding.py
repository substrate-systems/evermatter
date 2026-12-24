"""A decision on one review item finds that item at once, and never reads a queue on the store thread.

The store thread serves every save in turn. Each test names the failure that only it catches.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault as store_vault_source  # noqa: F401
from test_vault_store_served import call, commit, store_thread, worker_writes
from test_vault_store_served import stored as stored  # noqa: F401  (the pytest fixture)

from evermatter import (
    attention,
    commands,
    context_refs,
    due_state,
    due_state_queue,
    mutation_journal,
    relation_queue,
    request_budget,
    request_side,
    review_ids,
    review_pass,
    review_state,
    upkeep,
    vocabulary_review,
    writer_lease,
)
from evermatter import audit as audit_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read as store_read
from evermatter.vault_store import write
from evermatter.vocabulary_state import VocabularyState
from evermatter.vocabulary_workflow import Evidence, make_item
from tests.test_due_state_projection import _experiment, _question_page
from tests.test_episode_memory_command import _audience, _withhold_notes_from
from tests.test_note_cohesion import _page, _put

WHY = "intentional: the page answers one question"
FOLDER = "Knowledge Base/Notes/Research/Travel"
PAGE = f"{FOLDER}/seasonal-fare-scouting.md"
STEP = 14


@pytest.fixture
def vault(request):  # noqa: F811
    """The store-mode tests build on the migration suite's vault, the file-mode ones on the plain one."""
    return request.getfixturevalue("store_vault_source")


@pytest.fixture
def notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The canonical file-mode vault."""
    from tests import conftest

    return conftest.vault.__wrapped__(tmp_path / "files", monkeypatch)


@pytest.fixture
def served(stored, monkeypatch) -> Iterator[SimpleNamespace]:  # noqa: F811
    """A served store-mode vault whose due-state thread a test can hold, and the queue reads by thread."""
    worker_writes(monkeypatch)
    # A reply waits for its due-state items only up to its allowance, as in a service.
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    free, real_round = threading.Event(), due_state_queue._Projection._round
    free.set()

    def round_when_free(self):
        assert free.wait(60)
        return real_round(self)

    monkeypatch.setattr(due_state_queue._Projection, "_round", round_when_free)
    reads: list[tuple[str, bool]] = []
    real_read = commands.op_review_memory

    def recorded(root, *args, **kwargs):
        reads.append((kwargs.get("mode", "attention"), runtime.on_store_thread(root)))
        return real_read(root, *args, **kwargs)

    monkeypatch.setattr(commands, "op_review_memory", recorded)
    with store_thread(stored):
        _commit(stored, PAGE, _page(STEP - 1))
        _until(lambda: due_state_queue.serves(stored))
        due_state.reconcile(stored)
        _until(lambda: (due_state_queue.published_points(stored) or (None,))[0] is not None)
        try:
            yield SimpleNamespace(root=stored, hold=free.clear, release=free.set, reads=reads)
        finally:
            free.set()


def _until(reached, seconds: float = 30) -> None:
    from test_collection_store_s1_gate import _until as until

    until(reached, seconds=seconds)


def _commit(root: Path, page: str, text: str) -> None:
    """Commit a page with its relation review, which the write gate asks of a compiled page."""
    commit(root, puts=(write.PagePut(page, text.encode()),))


def _delete(root: Path) -> None:
    commit(root, deletes=(write.PageDelete(PAGE),))


def _add_unit(root: Path, number: int, page: str = PAGE) -> dict:
    return call(
        root, "observe_memory", path=page, operation="add", category="decision", tags=["travel"],
        content=f"Booking rule {number}: hold the fare for trip {number} until the sale opens.",
        response_detail="full", relation_disposition="reviewed_none", relation_review_reason="a list of rules",
    )


def _new_question(root: Path, number: int = 0) -> dict:
    """The question that a save returns about a page that the stored entries never held."""
    page = f"{FOLDER}/new-{number}.md"
    _commit(root, page, _page(STEP - 3).replace("5a1", f"5c{number}"))
    return {**_add_unit(root, STEP, page=page)["structure_suggestion"], "path": page}


def _dismiss(root: Path, item: str, **arguments) -> dict:
    return call(root, "triage_memory", item_id=item, action="dismiss", why=WHY, **arguments)


def _refused(root: Path, item: str, **arguments) -> OpError:
    with pytest.raises(OpError) as refused:
        _dismiss(root, item, **arguments)
    return refused.value


def _decisions(root: Path) -> dict:
    return review_state.ReviewStateStore(root).load()


@contextmanager
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def raising(*_args, **_kwargs):
        raise AssertionError("the decision audited the vault")

    with monkeypatch.context() as patch:
        patch.setattr(audit_module, "audit", raising)
        yield


# --- the item of a page that was committed a moment ago ------------------------------------------


def test_the_id_from_a_save_decides_before_the_index_holds_the_page(served, monkeypatch) -> None:
    """The look-up missed the page until a background thread stored it, and read every queue instead."""
    served.hold()
    asked = _new_question(served.root)

    with _no_audit(monkeypatch):
        decided = _dismiss(served.root, asked["id"])

    assert (decided["ref"], decided["state"]) == (asked["ref"], "dismissed")
    assert served.reads == []


def test_a_changed_item_names_its_current_id_before_the_index_holds_it(served, monkeypatch) -> None:
    """A fresh entry that is added beside the stored one of its page leaves the old id deciding."""
    first = _add_unit(served.root, STEP)["structure_suggestion"]
    _until(lambda: due_state.stored_by_head(served.root, first["id"].partition(".")[0]))
    served.hold()
    _commit(served.root, PAGE, _page(STEP + 8))

    with _no_audit(monkeypatch):
        refused = _refused(served.root, first["id"])
        assert refused.code == "STALE_ITEM"
        assert refused.details["current_id"] != first["id"]
        assert _dismiss(served.root, refused.details["current_id"])["state"] == "dismissed"


def test_the_item_of_a_deleted_page_is_not_found(served) -> None:
    """A stored entry that outlives its page decides on an item that is gone."""
    asked = _add_unit(served.root, STEP)["structure_suggestion"]
    _until(lambda: due_state.stored_by_head(served.root, asked["id"].partition(".")[0]))
    served.hold()
    _delete(served.root)
    before = _decisions(served.root)

    refused = _refused(served.root, asked["id"])

    assert refused.code == "ITEM_NOT_FOUND"
    assert served.reads and not any(on_store for _mode, on_store in served.reads)
    assert _decisions(served.root) == before


@pytest.fixture
def behind(served, monkeypatch, request) -> str:
    """The id of a new question that the stored entries do not hold and may miss."""
    served.hold()
    asked = _new_question(served.root)
    if request.param == "too_many_pages":
        monkeypatch.setattr(due_state, "_NEWER_PAGES_CAP", 1)
        for number in range(3):
            _commit(served.root, f"{FOLDER}/other-{number}.md", _page(2).replace("5a1", f"5b{number}"))
    else:
        monkeypatch.setattr(due_state_queue, "published_points", lambda _root: (None, False))
    return asked["id"]


BEHIND = pytest.mark.parametrize("behind", ["too_many_pages", "no_covered_point"], indirect=True)


@BEHIND
def test_the_queues_decide_an_id_that_the_index_may_miss(served, behind: str) -> None:
    """An index that is behind refused each id of the owner, also one that a list had just shown."""
    assert _dismiss(served.root, behind)["state"] == "dismissed"
    assert served.reads and not any(on_store for _mode, on_store in served.reads)


@BEHIND
def test_a_miss_while_the_index_is_behind_answers_with_a_retry(served, behind: str) -> None:
    """A look-up that gives up on the newer pages calls a present item missing."""
    refused = _refused(served.root, "aaaaaaa.bbbb")

    assert (refused.code, refused.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)
    assert refused.details["retry_after_ms"] > 0


def test_an_index_that_is_behind_still_binds_the_entries_that_it_holds(served, monkeypatch) -> None:
    """Each decision was refused until a rebuild ended, also one that the item's own page proves."""
    asked = _add_unit(served.root, STEP)["structure_suggestion"]
    _until(lambda: due_state.stored_by_head(served.root, asked["id"].partition(".")[0]))
    monkeypatch.setattr(due_state_queue, "published_points", lambda _root: (None, False))

    with _no_audit(monkeypatch):
        assert _dismiss(served.root, asked["id"])["state"] == "dismissed"


def test_the_newer_pages_are_checked_once_each_and_not_on_the_store_thread(served, monkeypatch) -> None:
    """The checks of every newer page held up each save, again after each further commit."""
    served.hold()
    others = [f"{FOLDER}/other-{number}.md" for number in range(3)]
    for number, page in enumerate(others):
        _commit(served.root, page, _page(2).replace("5a1", f"5b{number}"))
    asked = _new_question(served.root)
    checked: list[tuple[str, bool]] = []
    real = due_state.recheck_page

    def recorded(root, category, page, **kwargs):
        checked.append((page, runtime.on_store_thread(root)))
        return real(root, category, page, **kwargs)

    monkeypatch.setattr(due_state, "recheck_page", recorded)
    with _no_audit(monkeypatch):
        _dismiss(served.root, asked["id"])
        assert {page for page, on_store in checked if on_store} == {asked["path"]}
        assert set(others) <= {page for page, _on_store in checked}

        checked.clear()
        newest = _new_question(served.root, 1)
        _dismiss(served.root, newest["id"])
    assert newest["path"] in {page for page, _on_store in checked}
    assert not {*others, asked["path"]} & {page for page, _on_store in checked}


def test_a_lost_update_leaves_the_index_without_a_covered_point(served) -> None:
    """The point of the last payload stays readable while the payload misses an update."""
    projection = due_state_queue._held(served.root)
    served.hold()
    with projection.lock:
        projection.lost = True
        projection.lock.notify_all()
    assert due_state_queue.published_points(served.root)[0] is None


# --- where the queues are read -------------------------------------------------------------------


def _debt(root: Path) -> dict:
    listed = call(root, "review_memory", mode="attention", categories=["relation_debt"], limit=0)
    return next(item for item in listed["items"] if item["path"] == PAGE)


def test_no_queue_is_read_on_the_store_thread(served, monkeypatch) -> None:
    """Every save waits behind a queue read on the store thread."""
    item = _debt(served.root)
    served.reads.clear()
    audited: list[bool] = []
    real = audit_module.audit

    def recorded(root, *args, **kwargs):
        audited.append(runtime.on_store_thread(root))
        return real(root, *args, **kwargs)

    monkeypatch.setattr(audit_module, "audit", recorded)

    decided = _dismiss(served.root, item["id"])

    assert decided["ref"] == item["ref"]
    assert served.reads and not any(on_store for _mode, on_store in served.reads)
    assert audited and not any(audited)
    # A decision by reference takes the same route.
    audited.clear()
    call(served.root, "triage_memory", ref=item["ref"], action="reopen")
    assert audited and not any(audited)


def _after_the_look_up(monkeypatch, change) -> list[str]:
    """Run `change` after the queues were read and before the decision commits. Returns the reads."""
    real, looked_up = review_ids._read_for_id, []

    def read_then_change(*args, **kwargs):
        found = real(*args, **kwargs)
        looked_up.append(args[2])
        change()
        return found

    monkeypatch.setattr(review_ids, "_read_for_id", read_then_change)
    return looked_up


def test_a_page_that_changes_between_the_look_up_and_the_save_is_refused(served, monkeypatch) -> None:
    """The look-up runs before the save's turn, so its answer can be old when the decision commits."""
    item, before = _debt(served.root), _decisions(served.root)
    _after_the_look_up(monkeypatch, lambda: _commit(served.root, PAGE, _page(3)))

    with pytest.raises(ValueError, match="REVIEW_ITEM_CHANGED"):
        _dismiss(served.root, item["id"])
    assert _decisions(served.root) == before


def test_a_repeated_call_replays_after_its_item_is_decided_and_gone(served, monkeypatch) -> None:
    """A binding before the replay check refuses the repeat, as its item no longer exists."""
    item = _debt(served.root)
    first = _dismiss(served.root, item["id"], idempotency_key="one-decision")
    _delete(served.root)
    served.reads.clear()

    with _no_audit(monkeypatch):
        again = _dismiss(served.root, item["id"], idempotency_key="one-decision")

    assert again == {**first, "replayed": True}
    assert served.reads == []


def test_a_found_item_outlives_an_attempt_that_ends_busy(served, monkeypatch) -> None:
    """A save that waited its turn again read every queue again, and could end without an answer."""
    item = _debt(served.root)
    looked_up = _after_the_look_up(monkeypatch, lambda: None)
    real, busy = review_ids.bind_decision, []

    def busy_once(*args, **kwargs):
        bound = real(*args, **kwargs)
        if not busy:
            busy.append(True)
            raise OpError("COLLECTION_STORE_BUSY", "the store is busy", "Retry shortly.")
        return bound

    monkeypatch.setattr(review_ids, "bind_decision", busy_once)

    assert _dismiss(served.root, item["id"])["ref"] == item["ref"]
    assert busy and looked_up == [item["id"]]


def test_an_item_that_is_withheld_after_the_look_up_answers_like_a_missing_one(served, monkeypatch) -> None:
    """The look-up can run seconds before the commit, and the release rules can change between them."""
    withheld = "Knowledge Base/Notes/Insights/Withheld fare rules.md"
    _commit(served.root, withheld, _page(STEP - 1, page_type="insight").replace("5a1", "5d1"))
    listed = call(served.root, "review_memory", mode="attention", categories=["relation_debt"], limit=0)
    item = next(item for item in listed["items"] if item["path"] == withheld)
    triage = next(c for c in commands.product_commands_for("mcp") if c.name == "triage_memory")

    def answer(item_id: str) -> dict:
        with request_scope(_audience("client-a")), pytest.raises(OpError) as refused:
            writer_lease.invoke_command(triage, served.root, item_id=item_id, action="dismiss", why=WHY)
        told = json.loads(json.dumps(refused.value.as_public_dict()).replace(item_id, "<item>"))
        return {key: value for key, value in told.items() if key != "request_id"}

    before = _decisions(served.root)
    with monkeypatch.context() as patch:
        looked_up = _after_the_look_up(patch, lambda: _withhold_notes_from(served.root, "client-a"))
        refused = answer(item["id"])
        assert looked_up == [item["id"]]
    assert refused["code"] == "ITEM_NOT_FOUND"
    assert refused == answer("aaaaaaa.bbbb")
    assert _decisions(served.root) == before


def test_no_save_that_the_intake_keeps_hands_a_read_back(notes, monkeypatch) -> None:
    """A caller that left during the first attempt has no thread that reads for it, so a kept save would
    stand as one with an unknown outcome and never run."""

    def handed_back(_root, key, work):
        raise request_side.HandedBack(key, work)

    monkeypatch.setattr(request_side, "off_store_thread", handed_back)
    monkeypatch.setattr(review_ids, "_vocabulary_item", lambda *_args: None)
    plain, relation = f"{review_state.REVIEW_PREFIX}{'a' * 24}", relation_queue.relation_review_ref("a" * 24)
    binding = [c for c in commands.product_commands_for("mcp") if c.prepare_arguments is not None]
    assert {"triage_memory", "connect_memory"} <= {command.name for command in binding}
    hands_back = set()
    for command in binding:
        for named in ({"item_id": "aaaaaaa.bbbb"}, {"item_id": plain}, {"item_id": relation}, {"ref": plain}, {"ref": relation}):
            try:
                command.prepare_arguments(notes, operation="accept-relation", action="dismiss", why=WHY, **named)
            except request_side.HandedBack:
                hands_back.add(command)
            except (OpError, ValueError):
                pass
    assert [command.name for command in hands_back] == ["triage_memory"]
    assert not any(command.busy_intake or command.receipted_intake for command in hands_back)


def test_a_look_up_inside_another_write_is_refused_and_not_read(served) -> None:
    """A decision that a running write makes has no request thread to read for it."""
    server = runtime._SERVERS[served.root.resolve()]

    def ask():
        return request_side.off_store_thread(served.root, "key", lambda: pytest.fail("read on the store thread"))

    with pytest.raises(OpError) as refused:
        server.call(ask)
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


# --- the budget ----------------------------------------------------------------------------------


@pytest.mark.parametrize("ends_in", ["a_queue", "between_queues"])
def test_a_budget_that_ends_in_the_look_up_answers_with_a_retry(notes, monkeypatch, ends_in: str) -> None:
    """A look-up that stopped part of the way called the item missing."""
    _put(notes, PAGE, _page(STEP))
    before = _decisions(notes)
    budget = request_budget.RequestBudget(seconds=600)
    real = commands.op_review_memory

    def spent(root, *args, **kwargs):
        if ends_in == "a_queue":
            request_budget.current().deadline = 0.0
            return real(root, *args, **kwargs)
        reply = real(root, *args, **kwargs)
        request_budget.current().deadline = 0.0
        return reply

    monkeypatch.setattr(commands, "op_review_memory", spent)
    token = request_budget.set_current(budget)
    try:
        with pytest.raises(OpError) as refused:
            commands.op_triage_memory(notes, item_id="aaaaaaa.bbbb", action="dismiss", why=WHY)
    finally:
        request_budget.reset_current(token)

    assert refused.value.code == "REVIEW_QUEUES_WARMING"
    assert refused.value.details["committed"] is False
    assert _decisions(notes) == before


@contextmanager
def _budget(seconds: float) -> Iterator[None]:
    token = request_budget.set_current(request_budget.RequestBudget(seconds=seconds))
    try:
        yield
    finally:
        request_budget.reset_current(token)


def _slow_audit(monkeypatch) -> None:
    """Every whole-vault audit lasts until the budget of its request ends."""

    def audit(*_args, **_kwargs):
        while True:
            request_budget.checkpoint()
            time.sleep(0.02)

    monkeypatch.setattr(audit_module, "audit", audit)


def test_a_served_look_up_that_its_budget_ends_says_so_and_is_recorded(served, tmp_path, monkeypatch) -> None:
    """The write went back to the store with no time left, and the store's busy answer hid the refusal."""
    journal = tmp_path / "mutations.jsonl"
    monkeypatch.setattr(mutation_journal, "journal_path", lambda: journal)
    _slow_audit(monkeypatch)

    with _budget(request_budget.DELIVERY_RESERVE_SECONDS + 2):
        refused = _refused(served.root, "aaaaaaa.bbbb")

    assert (refused.code, refused.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)
    # Whoever retries a wrong id for ever never learns that a list holds the current one.
    assert "list the review items again" in refused.remediation
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert [(row["error_code"], row["request_id"]) for row in rows] == [
        ("REVIEW_QUEUES_WARMING", refused.details["request_id"])
    ]


@pytest.fixture
def corpus(stored, monkeypatch) -> None:  # noqa: F811
    """Let the service keep its parsed pages, as it does outside the tests. Ask for it before `served`."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)


def _suggestions(root: Path) -> dict:
    """The list of relation suggestions, once its own state says that it is built."""
    def listed() -> dict:
        return call(root, "review_memory", mode="relation-queue", limit=50)

    _until(lambda: listed()["status"] == "available")
    return listed()


def test_a_served_decision_under_a_budget_binds_from_a_queue_and_then_proves_a_miss(corpus, served) -> None:
    """The list of relation suggestions never became ready on a served vault, so no miss was ever proved."""
    item = _debt(served.root)
    assert not due_state.stored_by_head(served.root, item["id"].partition(".")[0])
    served.reads.clear()

    with _budget(50):
        assert _dismiss(served.root, item["id"])["state"] == "dismissed"
    assert served.reads and not any(on_store for _mode, on_store in served.reads)

    _suggestions(served.root)
    with _budget(50):
        assert _refused(served.root, "aaaaaaa.bbbb").code == "ITEM_NOT_FOUND"


def test_a_served_relation_suggestion_binds_by_its_listed_id(corpus, served) -> None:
    """The list shows its suggestions, and a page that is saved later is in it."""
    _suggestions(served.root)
    source = f"{FOLDER}/linked.md"
    text = _page(2).replace("5a1", "5d1") + "\nSee [[seasonal-fare-scouting]] for the fares.\n"
    _commit(served.root, source, text)
    _until(lambda: _suggestions(served.root)["groups"])
    group = next(group for group in _suggestions(served.root)["groups"] if group["path"] == source)
    item = group["items"][0]
    assert (item["from"], item["to"]) == (source, PAGE)

    with _budget(50):
        assert _dismiss(served.root, item["id"])["ref"] == item["ref"]
    assert not [group for group in _suggestions(served.root)["groups"] if group["path"] == source]


def test_a_look_up_by_reference_has_the_time_of_one_by_id(notes, monkeypatch) -> None:
    """The look-up by reference held back the time for its reply twice."""
    real, left = audit_module.audit, []

    def recorded(*args, **kwargs):
        left.append(request_budget.current().deadline)
        return real(*args, **kwargs)

    monkeypatch.setattr(audit_module, "audit", recorded)
    with _budget(600):
        latest = []
        for item in ("aaaaaaa.bbbb", f"{review_state.REVIEW_PREFIX}{'a' * 24}"):
            left.clear()
            with pytest.raises(OpError):
                commands.op_triage_memory(notes, item_id=item, action="dismiss", why=WHY)
            latest.append(max(left))
    assert latest[0] == pytest.approx(latest[1])


@pytest.mark.parametrize("item", ["aaaaaaa.bbbb", f"{review_state.REVIEW_PREFIX}{'a' * 24}"])
def test_an_audit_that_the_budget_cut_short_proves_no_item_missing(notes, monkeypatch, item: str) -> None:
    """An audit at its deadline returns what it has and only notes the rest."""
    real = audit_module.audit

    def short(*args, **kwargs):
        request_budget.note_truncated("audit")
        return real(*args, **kwargs)

    monkeypatch.setattr(audit_module, "audit", short)
    with _budget(600), pytest.raises(OpError) as refused:
        commands.op_triage_memory(notes, item_id=item, action="dismiss", why=WHY)
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


def test_an_item_of_a_small_queue_binds_before_a_whole_vault_audit(notes, monkeypatch) -> None:
    """The audits came first, so on a large vault they took the budget and no such id ever bound."""
    row = {"ref": f"{upkeep.UPKEEP_PREFIX}{'c' * 24}", "fingerprint": "d" * 24}
    monkeypatch.setattr(upkeep, "review", lambda *_args, **_kwargs: {"items": [dict(row)]})
    _slow_audit(monkeypatch)

    with _budget(request_budget.DELIVERY_RESERVE_SECONDS + 1):
        bound = commands._bind_triage_arguments(notes, item_id=review_ids.item_id(row))

    assert (bound["ref"], bound["expected_fingerprint"]) == (row["ref"], row["fingerprint"])


def test_look_ups_of_one_vault_audit_it_one_after_the_other(notes, monkeypatch) -> None:
    """Several whole audits side by side slow each other down until none ends in its budget."""
    real, running, most = audit_module.audit, [], []
    monkeypatch.setattr(audit_module, "audit", lambda *args, **kwargs: _counted(running, most, real, args, kwargs))
    answers: list[str] = []

    def ask() -> None:
        with pytest.raises(OpError) as refused:
            commands._bind_triage_arguments(notes, item_id="aaaaaaa.bbbb")
        answers.append(refused.value.code)

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert answers == ["ITEM_NOT_FOUND"] * 3
    assert max(most) == 1


def _counted(running: list, most: list, real, args, kwargs):
    running.append(None)
    most.append(len(running))
    time.sleep(0.1)
    try:
        return real(*args, **kwargs)
    finally:
        running.pop()


@pytest.mark.parametrize("item", ["aaaaaaa.bbbb", f"{review_state.REVIEW_PREFIX}{'a' * 24}"])
@pytest.mark.parametrize("cause", ["older_pass", "underived_rows"])
def test_a_miss_in_an_older_view_answers_with_a_retry(notes, monkeypatch, cause: str, item: str) -> None:
    """A held pass, or a row that is still derived, can predate the page that raised the item."""
    if cause == "older_pass":
        held = review_pass.View([], None, frozenset(), "2026-01-01T00:00:00Z", refreshing=True)
        monkeypatch.setattr(review_pass, "view", lambda *_args, **_kwargs: held)
    else:
        monkeypatch.setattr(store_read, "request_held_back", lambda _root: True)

    with pytest.raises(OpError) as refused:
        commands.op_triage_memory(notes, item_id=item, action="dismiss", why=WHY)

    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


@pytest.mark.parametrize("restricted", [False, True])
def test_a_queue_that_is_busy_is_not_an_empty_queue(notes, monkeypatch, restricted: bool) -> None:
    """A restricted caller's look-up skips the queues it may not read, and skipped a busy one with them."""
    if restricted:
        _withhold_notes_from(notes, "client-a")

    def busy(*_args, **_kwargs):
        raise OpError("QUEUE_BUSY", "the queue is busy", "Retry shortly.", details={"status": "retryable"})

    monkeypatch.setattr(commands, "op_review_memory", busy)
    with request_scope(_audience("client-a") if restricted else owner_principal()), pytest.raises(OpError) as refused:
        commands.op_triage_memory(notes, item_id="aaaaaaa.bbbb", action="dismiss", why=WHY)

    assert refused.value.code == "QUEUE_BUSY"


# --- the ids that a list gives -------------------------------------------------------------------


@pytest.fixture(params=["files", "served"])
def mixed(request, tmp_path: Path) -> Path:
    """Pages that several families flag, two of them on one page under one reference, in both vault modes."""
    if request.param == "files":
        root = pages = request.getfixturevalue("notes")
    else:
        root, pages = request.getfixturevalue("served").root, tmp_path / "pages"
    _put(pages, PAGE, _page(STEP))
    written = [
        PAGE, _experiment(pages, "fare-trial", started="2026-01-01", duration="30 days"),
        _question_page(pages, "fare-sale", created="2026-05-01"),
    ]
    if pages != root:
        for page in written:
            _commit(root, page, (pages / page).read_text(encoding="utf-8"))
    due_state.reconcile(root)
    return root


def _listed(root: Path) -> list[dict]:
    """Each item with an id, over every family's own list, the default lists and activation."""
    replies = [commands.op_review_memory(root, mode="attention", categories=[name], limit=0)
               for name in attention.ATTENTION_CATEGORIES]
    replies += [commands.op_review_memory(root, mode=mode, limit=50)
                for mode in ("attention", "activation", "stale", "relation-debt", "unprocessed-sources")]
    return [item for reply in replies for item in reply["items"]]


def test_every_id_that_a_list_gives_binds_to_its_own_item(mixed) -> None:
    """A family that the look-up did not read, or read only fused with others, gave ids that bound nothing."""
    listed = _listed(mixed)
    given = {item["id"]: item for item in listed if "id" in item}
    families = {category for item in given.values() for category in item["categories"]}
    assert {"note_cohesion", "question_aging", "relation_debt", "unfinished_experiments"} <= families
    assert len({item["ref"] for item in given.values()}) < len(given), "no reference is shared between lists"

    for item_id, item in given.items():
        with request_side.binding():
            bound = commands._bind_triage_arguments(mixed, item_id=item_id)
            assert context_refs.stored(bound["ref"]) == context_refs.stored(item["ref"])
            assert bound["expected_fingerprint"] == item["fingerprint"]
            assert review_ids.item_to_decide(
                mixed, bound["ref"], expected_fingerprint=bound["expected_fingerprint"]
            ).fingerprint == item["fingerprint"]


def _of_the_trial(root: Path, **arguments) -> dict:
    listed = commands.op_review_memory(root, mode="attention", limit=50, **arguments)
    return next(item for item in listed["items"] if item["path"].endswith("fare-trial.md"))


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_decision_on_a_narrowed_list_leaves_the_other_family_open(mixed, by: str) -> None:
    """The default list shows only that the experiment has no links. Its dismissal put the overdue
    experiment down too, which nobody had been shown."""
    shown = _of_the_trial(mixed)
    assert shown["categories"] == ["relation_debt"]
    hidden = _of_the_trial(mixed, categories=["unfinished_experiments"])
    assert hidden["ref"] == shown["ref"]
    named = {"item_id": shown["id"]} if by == "id" else {
        "ref": shown["ref"], "expected_fingerprint": shown["fingerprint"]
    }

    decided = call(mixed, "triage_memory", action="dismiss", why=WHY, **named)

    assert (decided["fingerprint"], decided["categories"]) == (shown["fingerprint"], ["relation_debt"])
    assert _of_the_trial(mixed, categories=["unfinished_experiments"])["fingerprint"] == hidden["fingerprint"]
    with pytest.raises(StopIteration):
        _of_the_trial(mixed)


def test_an_item_that_no_decision_takes_has_no_id() -> None:
    row = {"ref": f"{review_state.REVIEW_PREFIX}{'a' * 24}", "fingerprint": "b" * 24}
    undecided = set(attention.ATTENTION_CATEGORIES) - set(attention._TRIAGEABLE_CATEGORIES)
    assert undecided
    for category in undecided:
        assert review_ids.item_id({**row, "categories": [category]}) is None
    for category in attention.DECIDABLE_CATEGORIES:
        assert review_ids.item_id({**row, "categories": [category]}) is not None


@pytest.mark.parametrize("category", ["relation_debt", "note_cohesion"])
def test_a_plain_review_reference_decides_its_item(mixed, category: str) -> None:
    """The tool's own text allows a reference, which was read as a short id and matched nothing."""
    item = next(item for item in _listed(mixed) if item["categories"] == [category])

    decided = call(mixed, "triage_memory", item_id=item["ref"], action="dismiss", why=WHY)

    assert decided["ref"] == item["ref"]
    assert decided["state"] == "dismissed"


def _vocabulary_item(root: Path):
    page = root / PAGE
    versions = {PAGE: hashlib.sha256(page.read_bytes()).hexdigest()}
    item = make_item(
        family="relation-type/v1", signal="generic-pair", targets=versions,
        evidence=[Evidence(PAGE, versions[PAGE], "origin:one")],
        registry_hashes=vocabulary_review.registry_hashes(root), projection_status="current",
    )
    VocabularyState(root).observe(item)
    return item


def test_the_id_of_a_vocabulary_question_binds_it(notes, monkeypatch) -> None:
    """The list gave such an item an id, and a decision by that id found it on no queue."""
    _put(notes, PAGE, _page(STEP))
    item = _vocabulary_item(notes)
    listed = commands.op_review_memory(notes, mode="vocabulary")["items"][0]
    decision = {
        "item_ref": item.ref, "fingerprint": item.fingerprint, "family": item.family,
        "registry_hashes": listed["registry_hashes"], "target_versions": listed["target_versions"],
        "outcome": "generic", "rationale": "No narrower meaning is supported.", "choice": None,
    }

    def triage(item_id: str, **arguments) -> dict:
        with request_scope(owner_principal(surface="library")), _no_audit(monkeypatch):
            return commands.op_triage_memory(notes, item_id=item_id, **arguments)

    with pytest.raises(OpError) as stale:
        triage(f"{listed['id'].partition('.')[0]}.aaaa", action="decide-vocabulary", decision=decision)
    assert (stale.value.code, stale.value.details["current_id"]) == ("STALE_ITEM", listed["id"])
    with pytest.raises(ValueError, match="vocabulary review refs require decide-vocabulary"):
        triage(listed["id"], action="dismiss", why=WHY)
    assert triage(listed["id"], action="decide-vocabulary", decision=decision)["state"] == "resolved_without_mutation"


def test_a_vocabulary_question_of_a_withheld_page_answers_like_no_item(notes) -> None:
    """A binder that reads the review state itself tells a restricted caller that the question exists."""
    withheld = "Knowledge Base/Notes/Insights/Withheld fare rules.md"
    _put(notes, withheld, _page(STEP, page_type="insight"))
    versions = {withheld: hashlib.sha256((notes / withheld).read_bytes()).hexdigest()}
    item = make_item(
        family="relation-type/v1", signal="generic-pair", targets=versions,
        evidence=[Evidence(withheld, versions[withheld], "origin:one")],
        registry_hashes=vocabulary_review.registry_hashes(notes), projection_status="current",
    )
    VocabularyState(notes).observe(item)
    known = review_ids.item_id({"ref": item.ref, "fingerprint": item.fingerprint})
    _withhold_notes_from(notes, "client-a")

    def answer(item_id: str) -> dict:
        with request_scope(_audience("client-a")), pytest.raises(OpError) as refused:
            commands.op_triage_memory(notes, item_id=item_id, action="dismiss", why=WHY)
        return json.loads(json.dumps(refused.value.as_public_dict()).replace(item_id, "<item>"))

    assert answer(known) == answer(f"{known.partition('.')[0]}.bbbb") == answer("aaaaaaa.bbbb")


@pytest.mark.parametrize(("built", "code"), [(False, "ITEM_NOT_FOUND"), (True, "REVIEW_QUEUES_WARMING")])
def test_a_relation_queue_that_is_not_ready_counts_as_unread(notes, monkeypatch, built: bool, code: str) -> None:
    """A suggestion that a list showed is not missing while its graph is behind. With no graph ever
    built, no list showed one, and a retry would never end."""
    monkeypatch.setattr(relation_queue.epistemic_graph_module, "graph_enabled", lambda *_args: True)
    monkeypatch.setattr(relation_queue, "_graph_was_built", lambda _root: built)
    with pytest.raises(OpError) as refused:
        commands.op_triage_memory(notes, item_id="aaaaaaa.bbbb", action="dismiss", why=WHY)
    assert refused.value.code == code


def test_a_relation_list_that_is_cut_counts_as_unread(notes, monkeypatch) -> None:
    """A suggestion past the end of the list was called missing, and a retry alone never finds it."""
    cut = {"status": "available", "groups": [], "pages_truncated": True, "items_truncated": False}
    monkeypatch.setattr(
        relation_queue.epistemic_graph_module.EpistemicGraphIndex, "relation_review_batch", lambda *_a, **_k: dict(cut)
    )
    with pytest.raises(OpError) as refused:
        commands.op_triage_memory(notes, item_id="aaaaaaa.bbbb", action="dismiss", why=WHY)
    assert refused.value.code == "REVIEW_QUEUES_WARMING"
    assert "retry_after_ms" not in refused.value.details
    assert "List the review items again" in refused.value.remediation


def test_a_reference_that_names_nothing_is_not_found(notes) -> None:
    with pytest.raises(OpError) as refused:
        commands.op_triage_memory(
            notes, item_id=f"{review_state.REVIEW_PREFIX}{'a' * 24}", action="dismiss", why=WHY
        )
    assert refused.value.code == "ITEM_NOT_FOUND"


# --- a caller that may not see every page --------------------------------------------------------


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_withheld_item_answers_like_one_that_does_not_exist(served, by: str) -> None:
    """A binder that consults the owner's index tells a restricted caller that the page has an item."""
    withheld = "Knowledge Base/Notes/Insights/Withheld fare rules.md"
    _commit(served.root, withheld, _page(STEP - 1, page_type="insight").replace("5a1", "5d1"))
    served.hold()
    asked = _add_unit(served.root, STEP, page=withheld)["structure_suggestion"]
    _withhold_notes_from(served.root, "client-a")
    triage = next(c for c in commands.product_commands_for("mcp") if c.name == "triage_memory")
    absent = {"id": "aaaaaaa.bbbb", "ref": f"{review_state.REVIEW_PREFIX}{'a' * 24}"}

    def answer(item: str) -> dict:
        with request_scope(_audience("client-a")), pytest.raises(OpError) as refused:
            writer_lease.invoke_command(triage, served.root, item_id=item, action="dismiss", why=WHY)
        told = json.loads(json.dumps(refused.value.as_public_dict()).replace(item, "<item>"))
        return {key: value for key, value in told.items() if key != "request_id"}

    refused = answer(asked[by])
    assert refused == answer(absent[by])
    assert refused["code"] == "ITEM_NOT_FOUND"


def test_the_file_mode_decision_needs_no_covered_point(notes, monkeypatch) -> None:
    """With no projection queue each update is in the index when its save returns."""
    _put(notes, PAGE, _page(STEP))
    due_state.reconcile(notes, today=dt.date.today())
    item = commands.op_review_memory(notes, mode="attention", categories=["note_cohesion"], limit=0)["items"][0]

    with _no_audit(monkeypatch):
        assert commands.op_triage_memory(notes, item_id=item["id"], action="dismiss", why=WHY)["state"] == "dismissed"
