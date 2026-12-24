"""A decision on one review item finds that item at once, and never reads a queue on the store thread.

The store thread serves every save in turn. Each test names the failure that only it catches.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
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
    relation_queue,
    request_budget,
    request_side,
    review_ids,
    review_state,
    vocabulary_review,
    writer_lease,
)
from evermatter import audit as audit_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.governance.principal import owner_principal, request_scope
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
    asked = _add_unit(served.root, STEP)["structure_suggestion"]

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


def test_more_new_pages_than_the_cap_refuse_with_a_retry(served, monkeypatch) -> None:
    """A look-up that gives up on the newer pages calls a present item missing."""
    monkeypatch.setattr(due_state, "_NEWER_PAGES_CAP", 1)
    served.hold()
    asked = _add_unit(served.root, STEP)["structure_suggestion"]
    for number in range(3):
        _commit(served.root, f"{FOLDER}/other-{number}.md", _page(2).replace("5a1", f"5b{number}"))

    with _no_audit(monkeypatch):
        refused = _refused(served.root, asked["id"])

    assert refused.code == "REVIEW_QUEUES_WARMING"
    assert refused.details["committed"] is False
    served.release()
    # The retry succeeds once the index holds the pages, also where no queued update names them.
    _until(lambda: not _behind(served.root, asked["id"]))
    assert _dismiss(served.root, asked["id"])["state"] == "dismissed"


def _behind(root: Path, item: str) -> bool:
    try:
        due_state.stored_by_head(root, item.partition(".")[0])
    except due_state.IndexBehind:
        return True
    return False


def test_an_index_without_a_covered_point_refuses_with_a_retry(served, monkeypatch) -> None:
    """An index that a lost update left incomplete answers as if it held every page."""
    asked = _add_unit(served.root, STEP)["structure_suggestion"]
    monkeypatch.setattr(due_state_queue, "published_points", lambda _root: (None, False))

    with _no_audit(monkeypatch):
        refused = _refused(served.root, asked["id"])

    assert (refused.code, refused.details["committed"]) == ("REVIEW_QUEUES_WARMING", False)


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


def test_a_page_that_changes_between_the_look_up_and_the_save_is_refused(served, monkeypatch) -> None:
    """The look-up runs before the save's turn, so its answer can be old when the decision commits."""
    item, before = _debt(served.root), _decisions(served.root)
    real = review_ids._complete_read

    def read_then_change(*args, **kwargs):
        found = real(*args, **kwargs)
        _commit(served.root, PAGE, _page(3))
        return found

    monkeypatch.setattr(review_ids, "_complete_read", read_then_change)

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


def test_an_accept_reads_the_relation_queue_off_the_store_thread(served) -> None:
    with pytest.raises(OpError) as refused:
        call(served.root, "connect_memory", operation="accept-relation", item_id="aaaaaaa.bbbb", why=WHY)

    assert refused.value.code in {"ITEM_NOT_FOUND", "REVIEW_REFRESH_REQUIRED"}
    assert served.reads and not any(on_store for _mode, on_store in served.reads)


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


@pytest.mark.parametrize("item", ["aaaaaaa.bbbb", relation_queue.relation_review_ref("a" * 24)])
def test_a_budget_that_ends_in_the_relation_queue_answers_with_a_retry(notes, monkeypatch, item: str) -> None:
    """An acceptance whose look-up was cut short called the suggestion missing."""
    real = relation_queue.build_queue

    def spent(*args, **kwargs):
        request_budget.current().deadline = 0.0
        request_budget.checkpoint()
        return real(*args, **kwargs)

    monkeypatch.setattr(relation_queue, "build_queue", spent)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=600))
    try:
        with pytest.raises(OpError) as refused:
            commands._bind_connect_arguments(notes, operation="accept-relation", item_id=item, why=WHY)
    finally:
        request_budget.reset_current(token)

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


def _mixed_vault(root: Path) -> None:
    """Pages that several families flag, two of them on one page under one reference."""
    _put(root, PAGE, _page(STEP))
    _experiment(root, "fare-trial", started="2026-01-01", duration="30 days")
    _question_page(root, "fare-sale", created="2026-05-01")
    due_state.reconcile(root)


def _listed(root: Path) -> list[dict]:
    """Each item with an id, over every family's own list, the default lists and activation."""
    replies = [commands.op_review_memory(root, mode="attention", categories=[name], limit=0)
               for name in attention.ATTENTION_CATEGORIES]
    replies += [commands.op_review_memory(root, mode=mode, limit=50)
                for mode in ("attention", "activation", "stale", "relation-debt", "unprocessed-sources")]
    return [item for reply in replies for item in reply["items"]]


def test_every_id_that_a_list_gives_binds_to_its_own_item(notes) -> None:
    """A family that the look-up did not read, or read only fused with others, gave ids that bound nothing."""
    _mixed_vault(notes)
    listed = _listed(notes)
    given = {item["id"]: item for item in listed if "id" in item}
    families = {category for item in given.values() for category in item["categories"]}
    assert {"note_cohesion", "question_aging", "relation_debt", "unfinished_experiments"} <= families
    assert len({item["ref"] for item in given.values()}) < len(given), "no reference is shared between lists"

    for item_id, item in given.items():
        with request_side.binding():
            bound = commands._bind_triage_arguments(notes, item_id=item_id)
            assert context_refs.stored(bound["ref"]) == context_refs.stored(item["ref"])
            assert bound["expected_fingerprint"] == item["fingerprint"]
            assert review_ids.item_to_decide(
                notes, bound["ref"], expected_fingerprint=bound["expected_fingerprint"]
            ).fingerprint == item["fingerprint"]


def test_a_decision_on_a_narrowed_list_leaves_the_other_family_open(notes) -> None:
    """The id of one family's item decided the item that its page shares with other families."""
    _mixed_vault(notes)
    by_ref: dict[str, list[dict]] = {}
    for item in _listed(notes):
        by_ref.setdefault(item["ref"], []).append(item)
    alone = next(item for group in by_ref.values() if len({row["fingerprint"] for row in group}) > 1
                 for item in group if item["categories"] == ["relation_debt"])

    decided = commands.op_triage_memory(notes, item_id=alone["id"], action="dismiss", why=WHY)

    assert decided["fingerprint"] == alone["fingerprint"]
    assert decided["categories"] == ["relation_debt"]


def test_an_item_that_no_decision_takes_has_no_id() -> None:
    row = {"ref": f"{review_state.REVIEW_PREFIX}{'a' * 24}", "fingerprint": "b" * 24}
    undecided = set(attention.ATTENTION_CATEGORIES) - set(attention._TRIAGEABLE_CATEGORIES)
    assert undecided
    for category in undecided:
        assert review_ids.item_id({**row, "categories": [category]}) is None
    for category in attention.DECIDABLE_CATEGORIES:
        assert review_ids.item_id({**row, "categories": [category]}) is not None


@pytest.mark.parametrize("category", ["relation_debt", "note_cohesion"])
def test_a_plain_review_reference_decides_its_item(notes, category: str) -> None:
    """The tool's own text allows a reference, which was read as a short id and matched nothing."""
    _mixed_vault(notes)
    item = next(item for item in _listed(notes) if item["categories"] == [category])

    decided = commands.op_triage_memory(notes, item_id=item["ref"], action="dismiss", why=WHY)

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
