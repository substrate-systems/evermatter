"""The catalogue read model's generations, page IDs, follower, bulk load and switch.

OpenSpec serve-recall-from-a-catalogue-read-model, tasks 1.2 to 1.5 and 1.13. The vault is the migration
suite's vault in store mode, with the store thread's writer bound, so a commit derives its rows on the
committing thread and wakes the follower as a store commit does in a service.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace

import pytest
from test_context_catalogue import _built
from test_governance_egress import write_broken_policy
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_write_path import served  # noqa: F401

from evermatter import catalogue_read_model as crm
from evermatter import commands
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read, write

pytestmark = pytest.mark.timeout(300)

NOTES = "Knowledge Base/Notes"
GAMMA = f"{NOTES}/Gamma.md"
DELTA = f"{NOTES}/Delta.md"


def page(title: str, line: str = "The harbour master logs each ferry.") -> bytes:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n{line}\n".encode()


def commit(writer, **operations):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", **operations))


def put(writer, path, body):  # noqa: F811
    commit(writer, puts=(write.PagePut(path, body),))


@pytest.fixture
def model_vault(served, monkeypatch):  # noqa: F811
    """The served vault with its context catalogue built and the Python read model switched on."""
    _built(served)
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    crm.reset()
    yield served
    crm.reset()


def settled(root):
    assert crm.settle(root), "the follower caught up"
    model = crm._vault(root).model
    assert model is not None
    return model


def live_rows(model):
    """Each live path's row, without the sequence that last changed it: what a request reads."""
    return {path: replace(model.page(path), changed=0) for path in model.ids if model.page_id(path) is not None}


def answer(root):
    """A keyword recall's leads, which every fallback must leave as today's path gives them."""
    hits = commands.op_ask_memory(root, query="ferry tide", mode="keyword", scope="kb-only", graph=False)["hits"]
    return [(hit.get("path"), hit.get("title")) for hit in hits]


def activation(root):
    """An activation packet without its continuity thread, which is new on every call."""
    packet = dict(commands.op_activate_context(root, turn="Which ferry does the lighthouse keeper log?"))
    packet.pop("continuity", None)
    return packet


# -- 1.2 generations and the swap --------------------------------------------- #


def test_a_pinned_generation_stays_whole_while_the_follower_publishes_the_next(model_vault, writer, monkeypatch):  # noqa: F811
    # Small chunks, so the vault's pages span several of them and the swap must share the ones it left.
    monkeypatch.setattr(crm, "CHUNK", 2)
    crm.reset()
    before = settled(model_vault)
    assert crm.pin(model_vault) is before
    held = (before.generation, before.sequence, list(before.pages), dict(before.ids.items()))
    seen = []
    stop = threading.Event()

    def read():
        while not stop.is_set():
            model = crm._vault(model_vault).model
            seen.append((model.sequence, len(model.ids), sum(1 for _ in model.pages)))

    reader = threading.Thread(target=read)
    reader.start()
    try:
        put(writer, GAMMA, page("Gamma"))
        after = settled(model_vault)
    finally:
        stop.set()
        reader.join()

    # The commit and its derivation may publish one generation each; the pinned one is older than both.
    assert after.sequence > before.sequence
    assert (before.generation, before.sequence, list(before.pages), dict(before.ids.items())) == held
    assert GAMMA not in before.ids and after.page(GAMMA).live
    assert after.generation.audit_point > before.generation.audit_point
    # Every chunk that the new page did not land in is the same object in both generations.
    assert all(a is b for a, b in zip(before.pages.chunks[:-1], after.pages.chunks[:-1], strict=False))
    # A reader saw one generation or the other, each with as many rows as it holds IDs.
    assert {(sequence, ids) for sequence, ids, rows in seen if ids == rows} == {
        (sequence, ids) for sequence, ids, _rows in seen
    }
    assert crm.pin(model_vault) is after


def test_a_replica_adopted_at_the_same_head_starts_a_bulk_load(model_vault, writer):  # noqa: F811
    before = settled(model_vault)
    loads = crm.status(model_vault)["bulk_loads"]
    # Adoption writes a new instance ID and no page: the head stays where it was.
    writer.connection.execute(
        "UPDATE store_meta SET value = ? WHERE key = 'instance_id'", (str(uuid.uuid4()),)
    )
    assert crm.pin(model_vault) is None
    after = settled(model_vault)

    assert crm.status(model_vault)["bulk_loads"] == loads + 1
    assert after.generation.identity[0] == before.generation.identity[0]
    assert after.generation.identity[1] != before.generation.identity[1]
    assert after.generation.audit_point == before.generation.audit_point
    assert (after.sequence, after.epoch) == (1, before.epoch + 1)
    assert live_rows(after) == live_rows(before)


# -- 1.3 page IDs, tombstones and compaction ---------------------------------- #


def test_saved_pages_keep_their_ids_through_renames_deletes_and_restores_and_compact_at_a_quarter(
    model_vault, writer  # noqa: F811
):
    put(writer, GAMMA, page("Gamma"))
    gamma = settled(model_vault).page_id(GAMMA)
    put(writer, GAMMA, page("Gamma", "The ferry calls twice on market days."))
    assert settled(model_vault).page_id(GAMMA) == gamma

    commit(writer, moves=(write.PageMove(GAMMA, DELTA),))
    moved = settled(model_vault)
    delta = moved.page_id(DELTA)
    assert moved.page_id(GAMMA) is None and moved.ids[GAMMA] == gamma
    assert delta is not None and delta != gamma
    assert moved.tombstones == 1

    commit(writer, deletes=(write.PageDelete(DELTA),))
    assert settled(model_vault).page_id(DELTA) is None
    put(writer, GAMMA, page("Gamma"))
    restored = settled(model_vault)
    assert restored.page_id(GAMMA) == gamma
    assert restored.tombstones == 1
    epoch = restored.epoch

    # Pages that come and go until tombstones reach a quarter of the IDs.
    added = 0
    while crm.status(model_vault)["compactions"] == 0:
        path = f"{NOTES}/Passing {added}.md"
        put(writer, path, page(f"Passing {added}"))
        commit(writer, deletes=(write.PageDelete(path),))
        settled(model_vault)
        added += 1
        assert added < 128, "compaction ran"
    compacted = crm._vault(model_vault).model
    assert (compacted.epoch, compacted.tombstones) == (epoch + 1, 0)
    assert len(compacted.ids) == compacted.live_pages()

    # The compacted epoch holds what a fresh load of the same state holds.
    crm.reset()
    assert live_rows(settled(model_vault)) == live_rows(compacted)


def test_a_vault_past_its_tombstone_bound_serves_todays_path_until_the_compaction_publishes(
    model_vault, writer, monkeypatch  # noqa: F811
):
    expected = answer(model_vault)
    monkeypatch.setattr(crm, "_compact", lambda state, model: None)
    index = 0
    while not settled(model_vault).past_tombstone_bound():
        path = f"{NOTES}/Passing {index}.md"
        put(writer, path, page(f"Passing {index}"))
        commit(writer, deletes=(write.PageDelete(path),))
        index += 1
        assert index < 128

    assert crm.pin(model_vault) is None
    assert answer(model_vault) == expected
    assert crm.status(model_vault)["fallbacks"][crm.TOMBSTONE_BOUND] >= 1


# -- 1.4 the follower ----------------------------------------------------------- #


def test_one_saved_page_builds_the_next_generation_from_that_page_alone(model_vault, writer, monkeypatch):  # noqa: F811
    before = settled(model_vault)
    loads = crm.status(model_vault)["bulk_loads"]
    read = []
    rows, held = crm._lexical_rows, crm._store_held
    monkeypatch.setattr(crm, "_lexical_rows", lambda conn, paths: read.append(paths) or rows(conn, paths))
    monkeypatch.setattr(crm, "_store_held", lambda conn, paths: read.append(paths) or held(conn, paths))
    vault_state = crm._vault(model_vault)
    vault_state.idle.clear()

    # The commit itself wakes the follower: nothing here asks it to.
    put(writer, GAMMA, page("Gamma"))
    assert vault_state.idle.wait(30)
    after = vault_state.model

    assert after.sequence == before.sequence + 1
    assert crm.status(model_vault)["bulk_loads"] == loads
    assert after.changed == {GAMMA}
    assert read == [frozenset({GAMMA})] * 2
    assert {path for path, row in live_rows_with_stamp(after).items() if row.changed == after.sequence} == {GAMMA}


def live_rows_with_stamp(model):
    return {path: model.page(path) for path in model.ids if model.page_id(path) is not None}


# -- 1.5 the bulk load ---------------------------------------------------------- #


def test_a_request_during_the_bulk_load_serves_todays_path_with_todays_answer(model_vault, monkeypatch):
    monkeypatch.setenv(crm.ENV, crm.OFF)
    expected = answer(model_vault)
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    loading, release = threading.Event(), threading.Event()
    rows = crm._lexical_rows

    def slow(conn, paths):
        if paths is None:
            loading.set()
            assert release.wait(60)
        return rows(conn, paths)

    monkeypatch.setattr(crm, "_lexical_rows", slow)
    crm.wake(model_vault)
    assert loading.wait(30)
    try:
        assert crm.status(model_vault)["loading"] is True
        assert crm.pin(model_vault) is None
        assert answer(model_vault) == expected
        assert crm.status(model_vault)["fallbacks"][crm.GENERATION_MISMATCH] >= 1
    finally:
        release.set()
    settled(model_vault)
    status = crm.status(model_vault)
    assert status["loading"] is False
    assert isinstance(status["bulk_load_seconds"], float) and status["bulk_load_seconds"] >= 0


# -- 1.13 the switch, the fallbacks and status ------------------------------- #


def test_off_starts_nothing_and_an_unknown_value_reads_as_off(model_vault, monkeypatch):
    for value in (crm.OFF, "fast"):
        monkeypatch.setenv(crm.ENV, value)
        assert crm.mode() == crm.OFF
        assert crm.pin(model_vault) is None
        crm.wake(model_vault)
    assert crm.status() == {"mode": crm.OFF, "core": "absent", "vaults": []}


def test_a_file_mode_vault_serves_todays_path_and_counts_file_mode(vault, monkeypatch):  # noqa: F811
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    crm.reset()
    try:
        assert crm.pin(vault) is None
        assert crm.status(vault)["fallbacks"] == {crm.FILE_MODE: 1}
    finally:
        crm.reset()


@pytest.mark.parametrize("reason", [crm.ENGINE_ERROR, crm.VAULT_CAP, crm.EVICTED])
def test_each_fallback_serves_todays_answer_and_counts_its_reason(model_vault, monkeypatch, reason):
    monkeypatch.setenv(crm.ENV, crm.OFF)
    expected = answer(model_vault)
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    model = settled(model_vault)
    assert crm.pin(model_vault) is model
    if reason == crm.ENGINE_ERROR:
        monkeypatch.setattr("evermatter.context_catalogue.read_journal_position", lambda root: 1 / 0)
    elif reason == crm.VAULT_CAP:
        monkeypatch.setenv(crm.MAX_BYTES_ENV, str(model.bytes - 1))
    else:
        # Another vault's publication passes the process cap, and this vault pinned least recently.
        monkeypatch.setenv(crm.PROCESS_MAX_BYTES_ENV, str(model.bytes))
        other = crm._vault(model_vault.parent / "other")
        crm._publish(other, replace(model, sequence=1))

    assert crm.pin(model_vault) is None
    assert answer(model_vault) == expected
    status = crm.status(model_vault)
    assert status["fallbacks"][reason] >= 1
    if reason == crm.EVICTED:
        assert status["evictions"] == 1
        # The next request reloads it in bulk, and the cap then evicts the other vault.
        settled(model_vault)
        assert crm.pin(model_vault) is not None


def test_native_without_the_core_serves_the_python_read_model_and_says_so(model_vault, monkeypatch):
    model = settled(model_vault)
    monkeypatch.setenv(crm.ENV, crm.NATIVE)
    assert crm.pin(model_vault) is model
    status = crm.status(model_vault)
    assert (status["core"], status[crm.MODULE_MISSING]) == ("absent", 1)
    assert status["generation"] == model.sequence and status["pages"] == model.live_pages()


# -- 1.6 admission keys ---------------------------------------------------------- #


@pytest.fixture
def recall_vault(stored, monkeypatch):  # noqa: F811
    """The stored vault with no writer bound, as a recall request meets it, and the Python read model settled."""
    _built(stored)
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    crm.reset()
    yield stored
    crm.reset()


@pytest.mark.parametrize("restricted", [False, True], ids=["owner", "cut-reader"])
def test_activate_search_and_ask_name_a_key_as_the_owner_and_as_a_cut_reader(recall_vault, monkeypatch, restricted):
    if restricted:
        restrict_external(recall_vault, 'tags: ["secret"]')
    settled(recall_vault)
    keys = []
    named = crm.admission_key
    monkeypatch.setattr(crm, "admission_key", lambda root, legs: keys.append(key := named(root, legs)) or key)

    # Activation carries as well as it lists task entries, so these three calls reach every lane's admission.
    with request_scope(EXTERNAL if restricted else owner_principal()), read.request_snapshot(recall_vault):
        commands.op_activate_context(recall_vault, turn="Which ferry does the lighthouse keeper log?")
        commands.op_search(recall_vault, query="tide")
        commands.op_ask_memory(recall_vault, query="lighthouse tide", mode="keyword", scope="kb-only", graph=False)

    assert keys and None not in keys
    assert crm.UNKEYED_LEG not in crm.status(recall_vault)["fallbacks"]
    # A cut reader's key names its cut by digest, and the owner's names none.
    assert any("cut" in repr(key) for key in keys) is restricted


def test_an_unkeyed_leg_serves_todays_answer_and_counts_its_reason(recall_vault, monkeypatch):
    # A blocked policy names no release identity, so no generation can key the caller's release leg.
    write_broken_policy(recall_vault)
    settled(recall_vault)

    def recall():
        answers = []
        with request_scope(EXTERNAL), read.request_snapshot(recall_vault):
            for call in (
                lambda: activation(recall_vault),
                lambda: answer(recall_vault),
            ):
                try:
                    answers.append(call())
                except Exception as error:  # noqa: BLE001 - a refusal is today's answer too
                    answers.append(type(error).__name__)
        return answers

    monkeypatch.setenv(crm.ENV, crm.OFF)
    expected = recall()
    monkeypatch.setenv(crm.ENV, crm.PYTHON)
    assert recall() == expected
    assert crm.status(recall_vault)["fallbacks"][crm.UNKEYED_LEG] >= 1
