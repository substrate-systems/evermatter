"""A decision on one review item finds that item at once, and never reads a queue on the store thread.

The store thread serves every save in turn. Each test names the failure that only it catches.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_collection_store_service as store_service
from test_collection_store_file_writers import (
    container_of,
    episode,
    leaf_into_work,
    legacy_vault,
    migrated,
    prepare_and_route,
    record_an_episode,
    titles_in_work,
)
from test_collection_store_migration import env as env
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault as store_vault_source  # noqa: F401
from test_vault_store_served import call, commit, store_thread, worker_writes
from test_vault_store_served import stored as stored  # noqa: F401  (the pytest fixture)
from test_write_intake_redeem import _redeem
from test_write_no_loss import _mcp, _mcp_call

from evermatter import (
    activation,
    attention,
    commands,
    context_refs,
    due_state,
    due_state_queue,
    episode_workflow,
    mutation_journal,
    relation_list_measures,
    relation_queue,
    request_budget,
    request_side,
    review_ids,
    review_pass,
    review_state,
    semantic_contract,
    upkeep,
    vocabulary_application,
    vocabulary_review,
    write_intake,
    writer_lease,
)
from evermatter import audit as audit_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, runtime
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import projector, write
from evermatter.vault_store import read as store_read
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


# --- the time of the relation list ----------------------------------------------------------------


@pytest.fixture
def page_cache(monkeypatch) -> Iterator[SimpleNamespace]:
    """The build of the service's page cache, held until the test lets it go. Ask for it before `served`."""
    asked, free, real = threading.Event(), threading.Event(), semantic_contract.publish_store_corpus

    def when_free(root):
        asked.set()
        assert free.wait(120)
        return real(root)

    monkeypatch.setattr(semantic_contract, "publish_store_corpus", when_free)
    try:
        yield SimpleNamespace(asked=asked, release=free.set)
    finally:
        free.set()


def test_the_list_is_ready_once_the_page_cache_is_built(corpus, page_cache, served) -> None:
    """The list asked a proof that only a file vault has, so a service said "warming" for ever."""
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex(served.root)
    _until(lambda: index.available())
    warming = call(served.root, "review_memory", mode="relation-queue", limit=50)
    assert (warming["status"], warming["retryable"], warming["groups"]) == ("warming", True, [])
    assert page_cache.asked.is_set()

    page_cache.release()
    _suggestions(served.root)
    assert _suggested(served.root)["to"] == PAGE


def _shared_source_pages(root: Path, count: int) -> None:
    source = f"{FOLDER}/fare-report.md"
    commit(root, puts=(
        write.PagePut(source, _page(1).replace("5a1", "5b0").encode()),
        *(
            write.PagePut(
                f"{FOLDER}/trip-{number:02d}.md",
                (_page(1).replace("5a1", f"6{number:02x}") + "\nSee [[seasonal-fare-scouting]].\n").encode(),
            ) for number in range(count)
        ),
    ))
    _until(lambda: _suggestions(root)["coverage"]["eligible_pages"] >= count + 2)


def _slow_measuring(monkeypatch, seconds: float) -> None:
    real = activation.measure_document

    def slow(*args, **kwargs):
        time.sleep(seconds)
        return real(*args, **kwargs)

    monkeypatch.setattr(activation, "measure_document", slow)
    # Each read measures every page, as the first read of a list does.
    relation_list_measures.clear()
    monkeypatch.setattr(relation_list_measures, "keep", lambda *_args: None)


def test_a_list_that_its_budget_cuts_says_that_it_is_partial(corpus, served, monkeypatch) -> None:
    """The scan measured every page however long that took, so the call ended with no list at all."""
    _shared_source_pages(served.root, 20)
    whole = _suggestions(served.root)
    assert "pages_not_reached" not in whole["coverage"]
    _slow_measuring(monkeypatch, 0.4)

    started = time.monotonic()
    with _budget(6):
        partial = call(served.root, "review_memory", mode="relation-queue", limit=50)
    assert time.monotonic() - started < 6

    coverage = partial["coverage"]
    assert (partial["status"], partial["pages_truncated"]) == ("available", True)
    assert partial["groups"] and coverage["relation_scan_complete"] is False
    assert coverage["pages_not_reached"] + coverage["eligible_pages"] == whole["coverage"]["eligible_pages"]
    assert partial["pages_unscanned"] >= coverage["pages_not_reached"] > 0


def test_a_partial_list_calls_no_suggestion_missing(corpus, served, monkeypatch) -> None:
    """The page of a suggestion was not reached, and a decision on it was told that no such item exists."""
    _shared_source_pages(served.root, 20)
    _slow_measuring(monkeypatch, 0.4)

    with _budget(request_budget.DELIVERY_RESERVE_SECONDS + 6), pytest.raises(OpError) as refused:
        call(
            served.root, "connect_memory", operation="accept-relation", item_id="aaaaaaa.bbbb",
            requested_relation="supports", why="the page states the connection",
        )
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


def test_a_statement_that_outlasts_the_budget_ends_with_a_retry(corpus, served, monkeypatch) -> None:
    """No check runs inside a statement, so one long statement took the call past its deadline."""
    _suggested(served.root)
    graph = relation_queue.epistemic_graph_module

    def endless(conn, *_args, **_kwargs):
        conn.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 60000000) SELECT MAX(i) FROM n"
        ).fetchall()
        raise AssertionError("the statement ran to its end")

    with monkeypatch.context() as held:
        held.setattr(graph, "_specific_pairs", endless)
        started = time.monotonic()
        with _budget(3):
            warming = call(served.root, "review_memory", mode="relation-queue", limit=50)
        assert time.monotonic() - started < 3
    assert (warming["status"], warming["retryable"], warming["groups"]) == ("warming", True, [])
    assert _suggestions(served.root)["groups"]


def _relation_vault(root: Path, bullets: int) -> relation_queue.epistemic_graph_module.EpistemicGraphIndex:
    """Twelve pages that share one source. Each states `bullets` relations to pages of no other list."""
    for number in range(12):
        links = "".join(f"- supports [[harbour-{number}-{at}]]\n" for at in range(bullets))
        _put(root, f"{FOLDER}/trip-{number}.md", (
            f"---\ntype: insight\ntitle: Trip {number}\nstatus: active\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
            f'sources:\n  - "[[fare-report]]"\n---\n# Trip {number}\n\n## Relations\n\n{links}'
        ))
    _put(root, "Knowledge Base/Sources/Articles/fare-report.md", (
        "---\ntype: source\ntitle: Fare report\ncreated: 2026-01-01\nsource_type: article\n---\n# Fare report\n"
    ))
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex(root)
    index.rebuild_all()
    return index


def test_shared_source_pages_do_not_search_every_stated_relation(tmp_path, monkeypatch) -> None:
    """For each pair of pages that share a source, the statement read every relation that any page states."""
    from tests import conftest

    graph = relation_queue.epistemic_graph_module.EpistemicGraphIndex
    real, steps = graph._open_read_snapshot, []

    def counted(self, *args, **kwargs):
        conn = real(self, *args, **kwargs)
        if conn is not None:
            conn.set_progress_handler(lambda: steps.append(1) and 0, 100)
        return conn

    monkeypatch.setattr(graph, "_open_read_snapshot", counted)
    taken = {}
    for bullets in (5, 40):
        root = conftest.vault.__wrapped__(tmp_path / str(bullets), monkeypatch)
        index = _relation_vault(root, bullets)
        steps.clear()
        listed = index.relation_review_batch()
        assert listed["status"] == "available"
        assert {item["method"] for group in listed["groups"] for item in group["items"]} >= {"shared_sources"}
        taken[bullets] = len(steps)
    assert taken[40] < 3 * taken[5], taken


# --- accepting a relation suggestion -------------------------------------------------------------


def _suggested(root: Path, name: str = "5d1") -> dict:
    """One listed suggestion between two pages, with a relation that it offers."""
    source = f"{FOLDER}/linked-{name}.md"
    text = _page(2).replace("5a1", name) + "\nSee [[seasonal-fare-scouting]] for the fares.\n"
    _commit(root, source, text)
    _until(lambda: source in {group["path"] for group in _suggestions(root)["groups"]})
    group = next(group for group in _suggestions(root)["groups"] if group["path"] == source)
    return {**group["items"][0], "content_hash": group["content_hash"]}


def _accept(root: Path, item: dict, *, by: str = "id", **arguments) -> dict:
    """`by` "handle" gives the ref where the id is taken, as a client does that keeps only one of them.
    "older handle" gives it in the scheme of an earlier release."""
    older = item["ref"].replace("evermatter://", "exomem://")
    named = {"item_id": {"id": item["id"], "handle": item["ref"], "older handle": older}[by]} if by != "ref" else {
        "ref": item["ref"], "expected_fingerprint": item["fingerprint"], "expected_hash": item["content_hash"],
    }
    return call(
        root, "connect_memory", operation="accept-relation", requested_relation=item["options"][0]["key"],
        why="the page states the connection", **named, **arguments,
    )


def _text(root: Path, page: str) -> str:
    with store_read.snapshot(root):
        return bytes(store_read.owned_page(root, page).body).decode()


def _filler(root: Path, count: int, name: str) -> None:
    commit(root, puts=tuple(
        write.PagePut(
            f"{FOLDER}/{name}-{number}.md",
            _page(1).replace("5a1", f"{name}{number:03x}").encode(),
        ) for number in range(count)
    ))


@pytest.fixture
def lists(monkeypatch) -> list[bool]:
    """Whether each read of the relation list ran on the store thread."""
    index, reads = relation_queue.epistemic_graph_module.EpistemicGraphIndex, []
    real = index.relation_review_batch

    def recorded(self, **kwargs):
        reads.append(runtime.on_store_thread(self.vault_root))
        return real(self, **kwargs)

    monkeypatch.setattr(index, "relation_review_batch", recorded)
    return reads


@pytest.mark.parametrize("by", ["id", "ref", "handle"])
def test_another_save_finishes_while_an_acceptance_reads_the_list(corpus, served, lists, monkeypatch, by: str) -> None:
    """The acceptance read the whole list on the store thread, and every other save waited behind it."""
    item = _suggested(served.root)
    lists.clear()
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex
    real, reading, go_on = index.relation_review_batch, threading.Event(), threading.Event()

    def held(self, **kwargs):
        listed = real(self, **kwargs)
        reading.set()
        assert go_on.wait(60)
        return listed

    monkeypatch.setattr(index, "relation_review_batch", held)
    answers: list = []

    def accept() -> None:
        try:
            answers.append(_accept(served.root, item, by=by))
        except Exception as error:  # noqa: BLE001 - the test's own thread asserts on it
            answers.append(error)

    accepting = threading.Thread(target=accept)
    accepting.start()
    try:
        assert reading.wait(30)
        _commit(served.root, f"{FOLDER}/other.md", _page(2).replace("5a1", "5e1"))
        # The leaf takes no suggestion while the graph trails a commit, with a page named or without.
        _until(index(served.root).available)
    finally:
        go_on.set()
        accepting.join(60)

    assert isinstance(answers[0], dict), answers
    assert lists and not any(lists)
    assert "## Relations" in _text(served.root, item["from"])


def test_the_pages_an_acceptance_reads_on_the_store_thread_do_not_grow(corpus, served, lists, monkeypatch) -> None:
    """A read that grows with the vault on the store thread holds up each save longer every month."""
    from evermatter import find

    pages: list[str] = []
    real = find._parse_page

    def counted(path, *args, **kwargs):
        if runtime.on_store_thread(served.root):
            pages.append(str(path))
        return real(path, *args, **kwargs)

    counts = []
    for size, name in ((20, "a"), (400, "b")):
        _filler(served.root, size, name)
        item = _suggested(served.root, f"5d{name}")
        lists.clear()
        with monkeypatch.context() as patch:
            patch.setattr(find, "_parse_page", counted)
            pages.clear()
            _accept(served.root, item)
            counts.append(len(pages))
        assert lists and not any(lists)
        assert "## Relations" in _text(served.root, item["from"])
    assert counts[0] == counts[1] > 0


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_suggestion_that_changes_after_the_look_up_is_refused(corpus, served, monkeypatch, by: str) -> None:
    """The look-up runs before the save's turn, so the leaf checks that one suggestion again."""
    item = _suggested(served.root)
    changed = _page(3).replace("5a1", "5d1") + "\nSee [[seasonal-fare-scouting]] for the new fares.\n"
    keep = request_side.keep_sent

    def keep_then_change(key, found):
        keep(key, found)
        _commit(served.root, item["from"], changed)

    monkeypatch.setattr(request_side, "keep_sent", keep_then_change)
    with pytest.raises((OpError, ValueError)) as refused:
        _accept(served.root, item, by=by)

    code = getattr(refused.value, "code", None) or str(refused.value).partition(":")[0]
    assert code == ("STALE_ITEM" if by == "id" else "REVIEW_ITEM_CHANGED")
    if by == "id":
        assert refused.value.details["committed"] is False
    assert "## Relations" not in _text(served.root, item["from"])


@pytest.mark.parametrize("by", ["id", "ref", "handle"])
@pytest.mark.parametrize("target", ["renamed", "gone"])
def test_a_suggestion_whose_target_goes_after_the_look_up_is_refused(
    corpus, served, monkeypatch, target: str, by: str,
) -> None:
    """The suggestion's own page stays as it was, so only a check of the target can tell."""
    item = _suggested(served.root)
    before, keep, moved = _text(served.root, item["from"]), request_side.keep_sent, []

    def keep_then_lose_the_target(key, found):
        keep(key, found)
        moved.append(True)
        if target == "gone":
            _delete(served.root)
        else:
            commit(served.root, moves=(write.PageMove(PAGE, f"{FOLDER}/winter-fare-scouting.md"),))

    monkeypatch.setattr(request_side, "keep_sent", keep_then_lose_the_target)
    with pytest.raises((OpError, ValueError)) as refused:
        _accept(served.root, item, by=by)

    code = getattr(refused.value, "code", None) or str(refused.value).partition(":")[0]
    assert moved and code in {"REVIEW_REFRESH_REQUIRED", "STALE_ITEM", "REVIEW_ITEM_CHANGED"}
    if by != "ref":
        assert refused.value.details["committed"] is False
    assert _text(served.root, item["from"]) == before


def test_an_id_on_no_list_is_refused_before_the_save_is_sent(corpus, served, monkeypatch, tmp_path) -> None:
    """A wrong id took a turn on the store thread to learn what a read had already shown."""
    _suggestions(served.root)
    journal = tmp_path / "mutations.jsonl"
    monkeypatch.setattr(mutation_journal, "journal_path", lambda: journal)
    monkeypatch.setattr(
        runtime.StoreServer, "call", lambda *_a, **_k: pytest.fail("the save was sent to the store thread")
    )
    with pytest.raises(OpError) as refused:
        call(served.root, "connect_memory", operation="accept-relation", item_id="aaaaaaa.bbbb", why=WHY)
    assert refused.value.code == "ITEM_NOT_FOUND"
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert [(row["error_code"], row["request_id"]) for row in rows] == [
        ("ITEM_NOT_FOUND", refused.value.details["request_id"])
    ]


def test_a_repeated_acceptance_replays_without_a_read_of_the_list(corpus, served, lists) -> None:
    """The accepted suggestion is on no list any more, so a look-up refuses the repeat."""
    item = _suggested(served.root)
    first = _accept(served.root, item, idempotency_key="one-acceptance")
    lists.clear()
    again = _accept(served.root, item, idempotency_key="one-acceptance")
    assert again == {**first, "replayed": True}
    assert lists == []


def test_the_read_for_an_acceptance_is_not_part_of_its_answer_time(corpus, served, monkeypatch) -> None:
    """A list that takes longer than a save may answer made each acceptance end busy."""
    item = _suggested(served.root)
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "1000")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "3000")
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex
    real = index.relation_review_batch

    def slow(self, **kwargs):
        time.sleep(4)
        return real(self, **kwargs)

    monkeypatch.setattr(index, "relation_review_batch", slow)
    _accept(served.root, item)
    assert "## Relations" in _text(served.root, item["from"])


def test_the_list_is_never_read_on_the_store_thread(corpus, served, lists) -> None:
    """A save inside another save has no thread that reads for it."""
    item = _suggested(served.root)
    lists.clear()
    server = runtime._SERVERS[served.root.resolve()]
    for ask in (
        lambda: relation_queue.resolve_candidate(served.root, item["ref"]),
        lambda: commands._bind_connect_arguments(served.root, operation="accept-relation", item_id=item["id"]),
    ):
        with pytest.raises(OpError) as refused:
            server.call(ask)
        assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_REFRESH_REQUIRED", False)
        assert "in a call of its own, by its id" in refused.value.remediation
    assert lists == []


def test_a_reviewed_vocabulary_choice_takes_the_same_look_up(corpus, served, lists) -> None:
    """The binding of the reviewed choice read the whole list on the store thread a second time."""
    item = _suggested(served.root)
    arguments = {"operation": "accept-relation", "item_id": item["id"]}
    lists.clear()
    with request_side.before_sending():
        key, work = commands._look_up_suggestion(served.root, arguments)
        request_side.keep_sent(key, work())
        bound = runtime._SERVERS[served.root.resolve()].call(
            lambda: vocabulary_application._by_item_id(served.root, "connect_memory", arguments)
        )
    assert (bound["ref"], bound["expected_fingerprint"], bound["path"]) == (
        item["ref"], item["fingerprint"], item["from"]
    )
    assert lists == [False]


def _suggested_beside_a_relation(root: Path, *, target: str = "seasonal-fare-scouting", name: str = "5d1") -> dict:
    """One listed generic suggestion on a page that already states a specific relation to another page."""
    source = f"{FOLDER}/linked-{name}.md"
    _commit(root, f"{FOLDER}/harbour-timetable.md", _page(1).replace("5a1", "5c0"))
    _commit(root, source, _stating("harbour-timetable", target=target, name=name))
    _until(lambda: source in {group["path"] for group in _suggestions(root)["groups"]})
    group = next(group for group in _suggestions(root)["groups"] if group["path"] == source)
    assert "options" in group["items"][0]
    _until(lambda: relation_queue.epistemic_graph_module.EpistemicGraphIndex(root).available())
    return {**group["items"][0], "content_hash": group["content_hash"]}


def _stating(related: str, *, target: str = "seasonal-fare-scouting", name: str = "5d1") -> str:
    return (
        _page(2).replace("5a1", name)
        + f"\nSee [[{target}]] for the fares.\n\n## Relations\n\n- supports [[{related}]]\n"
    )


@pytest.mark.parametrize("by", ["id", "ref", "handle", "older handle"])
def test_a_page_that_states_a_relation_takes_a_suggestion(corpus, served, by: str) -> None:
    """The stated relation was read by a proof that only a file vault has, so every acceptance was refused."""
    item = _suggested_beside_a_relation(served.root)
    _accept(served.root, item, by=by)

    stated = _text(served.root, item["from"]).partition("## Relations")[2]
    assert "[[harbour-timetable]]" in stated and "seasonal-fare-scouting" in stated


@pytest.mark.parametrize("change", ["another page", "the target", "back from the target"])
def test_a_stated_relation_that_changed_refuses_the_suggestion(corpus, served, monkeypatch, change: str) -> None:
    """A relation stated after the suggestion was made can settle it. One that the target states leaves
    the suggestion's own page and fingerprint as they were, so only the stated relations tell."""
    item = _suggested_beside_a_relation(served.root)
    page, text = {
        "another page": (item["from"], _stating("autumn-timetable")),
        "the target": (item["from"], _stating("seasonal-fare-scouting")),
        "back from the target": (
            PAGE, _page(STEP - 1) + "\n## Relations\n\n- supports [[linked-5d1]]\n",
        ),
    }[change]
    keep = request_side.keep_sent
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex(served.root)

    def keep_then_change(key, found):
        keep(key, found)
        _commit(served.root, page, text)
        _until(index.available)

    monkeypatch.setattr(request_side, "keep_sent", keep_then_change)
    before = _text(served.root, item["from"]) if page == PAGE else text
    with pytest.raises((OpError, ValueError)) as refused:
        _accept(served.root, item)

    told = f"{getattr(refused.value, 'code', '')} {refused.value}"
    assert ("authored_edge" if page == PAGE else "STALE_ITEM") in told
    assert _text(served.root, item["from"]) == before


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_caller_who_may_not_read_the_target_learns_nothing(corpus, served, monkeypatch, by: str) -> None:
    """An answer from the stated relations would tell that the withheld page exists and is linked."""
    withheld = "Withheld fare rules"
    _commit(served.root, f"Knowledge Base/Notes/Insights/{withheld}.md", _page(1).replace("5a1", "5e1"))
    item = _suggested_beside_a_relation(served.root, target=withheld)
    assert withheld in item["to"]
    _withhold_notes_from(served.root, "client-a")
    connect = next(c for c in commands.product_commands_for("mcp") if c.name == "connect_memory")
    monkeypatch.setattr(relation_queue, "_authors_toward", lambda *_a, **_k: pytest.fail("a relation was read"))

    def answer(named: str) -> dict:
        arguments = {"item_id": named} if by == "id" else {
            "ref": named, "expected_fingerprint": item["fingerprint"], "expected_hash": item["content_hash"],
        }
        with request_scope(_audience("client-a")), pytest.raises((OpError, ValueError)) as refused:
            writer_lease.invoke_command(
                connect, served.root, operation="accept-relation", why=WHY,
                requested_relation=item["options"][0]["key"], **arguments,
            )
        error = refused.value
        told = error.as_public_dict() if isinstance(error, OpError) else {"error": str(error)}
        told = json.loads(json.dumps(told).replace(named, "<item>"))
        return {key: value for key, value in told.items() if key != "request_id"}

    absent = "aaaaaaa.bbbb" if by == "id" else relation_queue.relation_review_ref("a" * 24)
    told = answer(item[by])
    assert told == answer(absent)
    assert withheld not in json.dumps(told)


def test_an_acceptance_of_another_audience_answers_as_for_no_item(notes, monkeypatch) -> None:
    """A look-up for another audience tells by its answer or its time that the suggestion exists."""
    _withhold_notes_from(notes, "client-a")
    monkeypatch.setattr(commands, "op_review_memory", lambda *_a, **_k: pytest.fail("a list was read"))
    connect = next(c for c in commands.product_commands_for("mcp") if c.name == "connect_memory")
    with request_scope(_audience("client-a")), pytest.raises(OpError) as refused:
        writer_lease.invoke_command(
            connect, notes, operation="accept-relation", item_id="aaaaaaa.bbbb", why=WHY
        )
    assert refused.value.code == "ITEM_NOT_FOUND"


@pytest.mark.parametrize("by", ["id", "ref"])
def test_an_acceptance_from_a_list_that_is_cut_is_not_called_missing(notes, monkeypatch, by: str) -> None:
    """The suggestion can stand past the end of the list."""
    cut = {"status": "available", "groups": [], "pages_truncated": True, "items_truncated": False}
    monkeypatch.setattr(
        relation_queue.epistemic_graph_module.EpistemicGraphIndex, "relation_review_batch", lambda *_a, **_k: dict(cut)
    )
    ref = relation_queue.relation_review_ref("a" * 24)
    named = {"item_id": "aaaaaaa.bbbb"} if by == "id" else {
        "ref": ref, "expected_hash": "b" * 64, "expected_fingerprint": "c" * 24,
    }
    with pytest.raises(OpError) as refused:
        call(notes, "connect_memory", operation="accept-relation", why=WHY, **named)
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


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


def test_a_bare_reference_decides_every_family_of_its_page(mixed) -> None:
    """It names the page's item with no version, so it stands for all that the page shows now."""
    shown = _of_the_trial(mixed)
    call(mixed, "triage_memory", action="dismiss", why=WHY, ref=shown["ref"])
    for arguments in ({}, {"categories": ["unfinished_experiments"]}):
        with pytest.raises(StopIteration):
            _of_the_trial(mixed, **arguments)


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


# --- a list that is cut, or that another save moves -----------------------------------------------




@pytest.mark.parametrize("asked", ["accept by id", "accept by ref", "dismiss by ref", "due id", "wrong id"])
def test_a_partial_list_decides_the_item_that_it_shows(corpus, served, monkeypatch, asked: str) -> None:
    """The cut refused the whole look-up, and a retry stopped at the same pages."""
    _shared_source_pages(served.root, 20)
    # The page of the suggestion sorts before the others, so the part that is read holds it.
    item, due = _suggested(served.root), _debt(served.root)
    # The queues behind the list take their own time, which only the due item needs.
    seconds, slowness = (24, 1.0) if asked == "due id" else (8, 0.4)
    not_reached: list[int] = []
    real = relation_queue.build_queue

    def cut(*args, **kwargs):
        with monkeypatch.context() as slow:
            _slow_measuring(slow, slowness)
            queue = real(*args, **kwargs)
        not_reached.append((queue.get("coverage") or {}).get("pages_not_reached", 0))
        return queue

    monkeypatch.setattr(relation_queue, "build_queue", cut)
    with _budget(request_budget.DELIVERY_RESERVE_SECONDS + seconds):
        if asked == "wrong id":
            with pytest.raises(OpError) as refused:
                _accept(served.root, {**item, "id": "aaaaaaa.bbbb"})
            assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)
        elif asked == "due id":
            assert _dismiss(served.root, due["id"])["ref"] == due["ref"]
        elif asked == "dismiss by ref":
            decided = call(served.root, "triage_memory", ref=item["ref"], action="dismiss", why=WHY)
            assert (decided["ref"], decided["state"]) == (item["ref"], "dismissed")
        else:
            _accept(served.root, item, by=asked.rpartition(" ")[2])
            assert "## Relations" in _text(served.root, item["from"])
    assert not_reached[0] > 0


def _save_during_the_list(monkeypatch, root: Path, page: str, text: str, *, when=lambda: True) -> list[bool]:
    """Commit `text` while the next list is read, after its first statements. Returns whether it landed."""
    graph, landed = relation_queue.epistemic_graph_module, []
    real = graph._specific_pairs

    def commit_first(*args, **kwargs):
        if not landed and when():
            landed.append(True)
            # A fresh context: the save is another client's, not a part of this request.
            contextvars.Context().run(_commit, root, page, text)
        return real(*args, **kwargs)

    monkeypatch.setattr(graph, "_specific_pairs", commit_first)
    return landed


def _another_page() -> tuple[str, str]:
    return f"{FOLDER}/other.md", _page(2).replace("5a1", "5e1")


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_save_that_lands_during_the_list_does_not_stop_an_acceptance(corpus, served, monkeypatch, by: str) -> None:
    """Any save during the read made the whole list "warming", so a busy vault refused each acceptance."""
    item = _suggested(served.root)
    landed = _save_during_the_list(monkeypatch, served.root, *_another_page())
    _accept(served.root, item, by=by)
    assert landed
    assert "## Relations" in _text(served.root, item["from"])


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_save_of_the_suggestions_own_page_during_the_list_refuses_it(corpus, served, monkeypatch, by: str) -> None:
    """The list is older than that save, so only the check on the page can tell."""
    item = _suggested(served.root)
    changed = _page(3).replace("5a1", "5d1") + "\nSee [[seasonal-fare-scouting]] for the new fares.\n"
    landed = _save_during_the_list(monkeypatch, served.root, item["from"], changed)
    with pytest.raises((OpError, ValueError)) as refused:
        _accept(served.root, item, by=by)
    code = getattr(refused.value, "code", None) or str(refused.value).partition(":")[0]
    assert landed and code in {"STALE_ITEM", "REVIEW_ITEM_CHANGED"}
    assert "## Relations" not in _text(served.root, item["from"])


def test_a_wrong_id_during_another_save_is_not_called_missing(corpus, served, monkeypatch) -> None:
    """The list is older than the save, so it proves no suggestion missing."""
    item = _suggested(served.root)
    landed = _save_during_the_list(monkeypatch, served.root, *_another_page())
    with pytest.raises(OpError) as refused:
        _accept(served.root, {**item, "id": "aaaaaaa.bbbb"})
    assert landed
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


def _by_the_worker() -> bool:
    return write_intake._REPLAY.get() is not None


@contextmanager
def _queueing(monkeypatch, root: Path) -> Iterator[None]:
    """The store is busy for each caller, so the worker of the write intake applies the acceptance."""

    def busy_for_the_caller(real):
        def leaf(*args, **kwargs):
            if not _by_the_worker():
                raise OpError("COLLECTION_STORE_BUSY", "the store is busy", "Retry shortly.",
                              details={"committed": False, "status": "retryable"})
            return real(*args, **kwargs)

        return leaf

    # An acceptance by id asks the first, one by reference the second.
    monkeypatch.setattr(review_ids, "bind_suggestion", busy_for_the_caller(review_ids.bind_suggestion))
    monkeypatch.setattr(review_ids, "suggestion_page", busy_for_the_caller(review_ids.suggestion_page))
    write_intake.start(root)
    try:
        yield
    finally:
        write_intake.stop(root)


def _applied(root: Path, ref: str) -> None:
    def outcome() -> dict:
        return write_intake.read(root, ref=ref)["queued_write"]

    _until(lambda: outcome()["state"] in {"applied", "failed"})
    assert outcome()["state"] == "applied", outcome()


@pytest.mark.parametrize("sent", [
    {"idempotency_key": "one-acceptance"}, {"implicit_idempotency_scope": "principal:queued"},
], ids=["key", "no key"])
@pytest.mark.parametrize("by", ["id", "ref"])
@pytest.mark.parametrize("beside", ["a quiet store", "another save"])
def test_a_queued_acceptance_is_applied(
    corpus, served, lists, monkeypatch, beside: str, by: str, sent: dict,
) -> None:
    """The worker reads the list again. It asked for a caller's replay identity, which the key of a queued
    save never has, so each queued acceptance ended as failed. A save during the list ended it too. The
    same call sent again was told that no such item exists, as the list had lost it by then."""
    item = _suggested(served.root)
    landed = _save_during_the_list(monkeypatch, served.root, *_another_page(), when=lambda: (
        beside == "another save" and _by_the_worker()
    ))
    with _queueing(monkeypatch, served.root):
        lists.clear()
        ref = _accept(served.root, item, by=by, **sent)["queued_write"]["ref"]
        _applied(served.root, ref)
        again = _accept(served.root, item, by=by, **sent)
    assert (again["queued_write"]["ref"], again["queued_write"]["state"]) == (ref, "applied"), again
    assert bool(landed) == (beside == "another save")
    assert len(lists) >= 2 and not any(lists)
    stated = _text(served.root, item["from"]).partition("## Relations")[2]
    assert stated.count("seasonal-fare-scouting") == 1


@pytest.mark.parametrize("by", ["id", "ref"])
def test_a_queued_acceptance_waits_for_a_list_that_is_being_built(corpus, served, monkeypatch, by: str) -> None:
    """A service that starts again has no list at first, and the acceptance that it took over ended as failed."""
    item = _suggested(served.root)
    index = relation_queue.epistemic_graph_module.EpistemicGraphIndex
    real, warming = index.relation_review_batch, []

    def built_later(self, **kwargs):
        if _by_the_worker() and len(warming) < 2:
            warming.append(True)
            return {"status": "warming", "groups": [], "coverage": {}}
        return real(self, **kwargs)

    monkeypatch.setattr(index, "relation_review_batch", built_later)
    with _queueing(monkeypatch, served.root):
        _applied(served.root, _accept(served.root, item, by=by, idempotency_key="one-acceptance")["queued_write"]["ref"])
    assert len(warming) == 2
    assert "## Relations" in _text(served.root, item["from"])


def test_a_redeemed_acceptance_goes_on_after_a_save_during_its_list(corpus, served, monkeypatch) -> None:
    """The refusal that keeps the call binds its suggestion from the list. Without that, no redeem applies it."""
    item = _suggested(served.root)
    mcp = _mcp(monkeypatch)
    landed = _save_during_the_list(monkeypatch, served.root, *_another_page())
    refused = _mcp_call(mcp, "decide_review_item", {
        "review_item": item["id"], "decision": "accept", "relation": item["options"][0]["key"], "why": 17,
    })
    refused = refused.get("result", refused)
    assert landed and refused["error"]["code"] == "INVALID_ARGUMENT"

    ref = refused["error"]["kept"]["ref"]
    redeemed = _mcp_call(mcp, "manage_memory", _redeem(ref, {"why": "the page states the connection"}))
    assert redeemed.get("redeemed") == {"ref": ref, "state": "applied"}, redeemed
    assert "## Relations" in _text(served.root, item["from"])


# --- a plan or an episode that accepts a suggestion in a store-mode vault ---------------------------


def _cited(root: Path, name: str) -> dict:
    """The step arguments for one suggestion that a page's `sources` states, so no relation is to be chosen."""
    fact, citing = (f"Knowledge Base/Notes/Insights/{name}-{part}.md" for part in ("fact", "citing"))
    ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, path)) for path in (fact, citing)]
    _commit(root, fact, (
        f"---\nexomem_id: {ids[0]}\ntype: insight\ntitle: {name} fact\nstatus: active\n---\n"
        f"# {name} fact\n\nMeasured.\n"
    ))
    _commit(root, citing, (
        f"---\nexomem_id: {ids[1]}\ntype: insight\ntitle: {name} citing\nstatus: active\n"
        f'sources:\n  - "[[{fact.removesuffix(".md")}]]"\n'
        f"---\n# {name} citing\n\n## Observations\n\n- [finding] It cites the measured fact. ^{name}-citing\n"
    ))

    def listed() -> list[dict]:
        return [{"path": citing, "target": fact, "args": {
            "ref": item["ref"], "expected_hash": group["content_hash"],
            "expected_fingerprint": item["fingerprint"], "why": "The page cites the fact.",
        }} for group in _suggestions(root)["groups"] if group["path"] == citing
            for item in group["items"] if item["to"] == fact]

    _until(listed)
    return listed()[0]


def _settled(root: Path) -> None:
    """Wait for the background work of the last save, which must not outlive the test's own folders."""
    def idle() -> bool:
        covered, queued = due_state_queue.published_points(root)
        return covered is not None and not queued

    _until(idle)


def _plan(*accepted: dict) -> dict:
    return {"version": 1, "title": "Accept the links", "steps": [
        {"step_id": f"link-{number}", "kind": "accept-relation", "args": one["args"]}
        for number, one in enumerate(accepted)
    ]}


def _curate(root: Path, action: str, **arguments) -> dict:
    return call(root, "maintain_memory", mode="curation", curation_action=action, **arguments)


def _link_proposal(one: dict) -> dict:
    return {
        "route": "relation_only", "alternatives": [], "evidence": "complete", "title": "A link",
        "reason": "The page cites the fact.", "target": one["target"],
        "leaves": [{"leaf_key": "accept", "effect_revision": 1, "kind": "accept-relation", "args": one["args"]}],
    }


def test_a_plan_accepts_suggestions_without_a_list_on_the_store_thread(corpus, served, lists) -> None:
    """The step named no page, so a store-mode vault refused each such plan when it was proposed."""
    accepted = [_cited(served.root, "birch"), _cited(served.root, "alder")]
    lists.clear()

    proposed = _curate(served.root, "propose", plan=_plan(*accepted))
    assert lists == [False], "one read of the list, on the thread that sent the plan"
    applied = _curate(
        served.root, "apply", run_id=proposed["run_id"], plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"], why="Approved.",
    )

    assert lists == [False], "the sealed step holds its page, so the apply reads no list"
    assert _curate(served.root, "status", run_id=proposed["run_id"])["phase"] == "completed", json.dumps(applied)
    for one in accepted:
        assert "## Relations" in _text(served.root, one["path"])
    _settled(served.root)


def test_an_episode_accepts_a_suggestion_in_a_store_mode_vault(corpus, served, lists, monkeypatch) -> None:
    """The same change sent again after it is done finds no suggestion any more, and needs none."""
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    accepted = _cited(served.root, "birch")
    record_an_episode(served.root)
    lists.clear()

    episode(served.root, action="prepare", candidate="link", proposal=_link_proposal(accepted))
    assert lists == [False]
    episode(served.root, action="disposition", candidate="link", disposition="routed", reason="Observed.")
    reviewed = episode(served.root, action="candidates")
    resumed = episode(served.root, action="resume", input_revision=reviewed["input_revision"],
                      journal_digest=reviewed["journal_digest"])
    assert [step["outcome"] for step in resumed["executed"]] == ["committed"], resumed
    assert lists == [False]
    assert "## Relations" in _text(served.root, accepted["path"])

    again = episode(served.root, action="prepare", candidate="link", proposal=_link_proposal(accepted))
    assert again["candidates"][0]["leaves"][0]["outcome"] == "committed"
    assert not any(lists)
    _settled(served.root)


@pytest.mark.parametrize("cause", ["no such suggestion", "a list that is being built"])
def test_a_plan_whose_suggestion_is_not_found_is_refused_and_not_sealed(
    corpus, served, lists, monkeypatch, cause: str,
) -> None:
    accepted = _cited(served.root, "birch")
    if cause == "no such suggestion":
        accepted["args"]["ref"] = accepted["args"]["ref"].rpartition("/")[0] + "/" + "a" * 24
    else:
        monkeypatch.setattr(
            relation_queue.epistemic_graph_module.EpistemicGraphIndex, "relation_review_batch",
            lambda *_a, **_k: {"status": "warming", "groups": [], "coverage": {}},
        )
    with pytest.raises((OpError, ValueError)) as refused:
        _curate(served.root, "propose", plan=_plan(accepted))
    code = getattr(refused.value, "code", None) or str(refused.value).partition(":")[0]
    if cause == "no such suggestion":
        assert code == "REVIEW_REFRESH_REQUIRED"
    else:
        assert code == "REVIEW_QUEUES_WARMING"
        assert refused.value.details["committed"] is False and refused.value.details["retry_after_ms"]
    assert not any(lists)
    assert "## Relations" not in _text(served.root, accepted["path"])


@pytest.mark.parametrize("passing", [True, False], ids=["busy", "damaged"])
def test_a_list_that_cannot_be_read_calls_no_suggestion_missing(corpus, served, monkeypatch, passing: bool) -> None:
    """A read that failed was taken for an empty list, so the acceptance was told that no such item exists."""
    item = _suggested(served.root)

    def unreadable(*_args, **_kwargs):
        if passing:
            raise OpError("COLLECTION_STORE_BUSY", "the store is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        raise ValueError("SEMANTIC_STRUCTURE_UNAVAILABLE")

    monkeypatch.setattr(relation_queue, "build_queue", unreadable)
    with pytest.raises(OpError) as refused:
        _accept(served.root, item)
    assert (refused.value.code, refused.value.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)
    assert "could not be read" in str(refused.value)
    assert ("retry_after_ms" in refused.value.details) == passing
    assert "## Relations" not in _text(served.root, item["from"])


# --- a file-mode vault that keeps a collection in the store -----------------------------------------


def test_an_episode_with_a_records_step_and_an_acceptance_finishes_in_file_mode(
    env, capsys, monkeypatch,  # noqa: F811
) -> None:
    """The Records step takes the whole resume to the store thread. There the acceptance was refused after
    the record was committed."""
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    root = legacy_vault(env)
    birch, acorn = (f"Knowledge Base/Notes/Insights/{name}.md" for name in ("birch", "acorn"))
    _put(root, birch, "---\ntype: insight\ntitle: Birch\nstatus: active\n---\n# Birch\n\nA measured fact.\n")
    _put(root, acorn, (
        f'---\ntype: insight\ntitle: Acorn\nstatus: active\nsources:\n  - "[[{birch.removesuffix(".md")}]]"\n---\n'
        "# Acorn\n\n## Observations\n\n- [finding] It cites the measured fact. ^acorn-fact\n"
    ))
    service = migrated(root, capsys)
    try:
        record_an_episode(root)
        prepare_and_route(root, leaf_into_work(container_of(root)))
        _until(lambda: _suggestions(root)["groups"])
        group = next(group for group in _suggestions(root)["groups"] if group["path"] == acorn)
        item = next(item for item in group["items"] if item["to"] == birch)
        episode(root, action="prepare", candidate="link", proposal={
            "route": "relation_only", "alternatives": [], "evidence": "complete", "title": "A link",
            "reason": "The page cites the fact.", "target": birch,
            "leaves": [{"leaf_key": "accept", "effect_revision": 1, "kind": "accept-relation", "args": {
                "ref": item["ref"], "expected_hash": group["content_hash"],
                "expected_fingerprint": item["fingerprint"], "why": "The page states the connection.",
            }}],
        })
        episode(root, action="disposition", candidate="link", disposition="routed", reason="Observed.")
        reviewed = episode(root, action="candidates")
        resumed = episode(root, action="resume", input_revision=reviewed["input_revision"],
                          journal_digest=reviewed["journal_digest"])
        assert [step["outcome"] for step in resumed["executed"]] == ["committed", "committed"], resumed
        assert "From an episode" in titles_in_work(root)
    finally:
        service.stop()
    assert "## Relations" in (root / acorn).read_text(encoding="utf-8")


@pytest.mark.parametrize("kind", store_service.ROUTINE_CREATES)
def test_a_routine_create_in_a_store_mode_vault_walks_once_and_before_its_turn(stored, monkeypatch, kind):
    monkeypatch.setattr(capability, "RELEASED", store_service.ON)
    worker_writes(monkeypatch)
    with store_thread(stored):
        walks, bases = store_service.file_walks(monkeypatch, stored), store_service.chain_proofs(monkeypatch)
        created = store_service.ROUTINE_CREATES[kind](stored)

        assert store_service.operational(created)["status"] == "committed"
        assert [walk for walk in walks if any(walk)] == []
        assert bases.count(0) == 1


def test_a_file_collection_that_a_store_mode_save_adds_after_the_listing_refuses_the_create(stored, monkeypatch):
    """The save puts the file on the disk itself, since the store holds no page of the Records layer."""
    monkeypatch.setattr(capability, "RELEASED", store_service.ON)
    worker_writes(monkeypatch)

    def add():
        call(stored, "manage_memory_file", operation="create", path=store_service.OVERLAP_PATH,
             content=store_service.OVERLAP_TEXT)

    with store_thread(stored):
        done = store_service.after_the_listing(monkeypatch, stored, add)
        store_service.refused(lambda: store_service.create_daily(stored), "COLLECTION_STORE_MARKER_CONFLICT")
        assert done and store_service.DAILY not in store_service._collections(stored)


def test_a_declaration_that_the_projector_places_after_the_listing_refuses_the_create(stored, monkeypatch):
    """The store commits the move and the projector places the file later. No collection may lie outside its layer, so
    the walk of an earlier release refused the create for a declaration that it could not read."""
    monkeypatch.setattr(capability, "RELEASED", store_service.ON)
    worker_writes(monkeypatch)
    page, moved = "Knowledge Base/Notes/declares.md", "Knowledge Base/Notes/Walks/_collection.md"
    with store_thread(stored):
        call(stored, "manage_memory_file", operation="create", path=page, content=store_service.OVERLAP_TEXT)

        call(stored, "manage_memory_file", operation="move", old_path=page, new_path=moved)
        assert not (stored / moved).exists()

        def project():
            projector.Projector(stored).run_pass()
            assert (stored / moved).is_file()

        done = store_service.after_the_listing(monkeypatch, stored, project)
        store_service.refused(lambda: store_service.create_daily(stored), "COLLECTION_STORE_MARKER_CONFLICT")
        assert done and store_service.DAILY not in store_service._collections(stored)
