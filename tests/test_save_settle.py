"""One retry decision for the store writers, with the claim owner and caller boundaries intact."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, nullcontext
from types import SimpleNamespace

import pytest

from evermatter import (
    save_protocol,
    save_settle,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope


class Interrupted(BaseException):
    pass


@pytest.fixture
def claims(tmp_path):
    return writer_lease.IdempotencyStore(tmp_path / "state" / "idempotency.sqlite", wait_seconds=0)


def _unexpected(*args):
    pytest.fail("the retry ran the save or tried to reconstruct it from the graph receipt")


def _interrupt(claims, key, root, *, claim_input=None):
    token = save_protocol.new_token()

    def save():
        assert claims.ask_core(key, token, root)
        raise Interrupted

    with pytest.raises(Interrupted):
        claims.run(key, "input", save, claim_input=claim_input)
    return token


def test_a_failed_store_read_keeps_the_claim_for_the_next_retry(claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    for _ in range(2):
        with pytest.raises(OpError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"):
            claims.run("key", "input", _unexpected, unknown_hold=lambda: None, commit_evidence=_unexpected)
    with pytest.raises(OpError, match="IDEMPOTENCY_KEY_REUSED"):
        claims.run("key", "changed", _unexpected)

    def absent(asked):
        assert asked == token
        return save_settle.Settled(asked, False)

    assert claims.run("key", "input", lambda: "saved", settle=absent, commit_evidence=_unexpected) == "saved"


def test_a_swept_rollback_still_binds_the_key_to_its_input(store, claims, tmp_path):
    root = str(tmp_path)
    token = _interrupt(claims, "key", tmp_path, claim_input=("capture", root))
    (key, row, stored), = claims.dead_claims_with_input(root, limit=1)
    assert stored == "capture" and row[8] == token
    claims.settle_dead_claim(key, _unexpected, settled=save_settle.settle(tmp_path, token))
    assert not claims.dead_claims_with_input(root, limit=1)
    with claims._connect() as conn:
        assert conn.execute("SELECT state FROM mutations WHERE key = ?", (key,)).fetchone() == ("store_rolled_back",)
    assert claims.dead_redeem_claim(key, _unexpected)[0] == "uncommitted"
    with pytest.raises(OpError, match="IDEMPOTENCY_KEY_REUSED"):
        claims.run(key, "changed", _unexpected)
    assert claims.run(key, "input", lambda: "saved", commit_evidence=_unexpected) == "saved"


def test_sweep_keeps_the_first_reply_for_the_claim_window(store, claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path, claim_input=("capture", str(tmp_path)))
    with store:
        proof = save_settle.Proof(token)
        proof.begin(store)
        proof.finish(store, 11, {"kind": "record", "item_key": "item-1"})
    claims.settle_dead_claim("key", _unexpected, settled=save_settle.settle(tmp_path, token))
    first = save_settle.asked_at(token) + 3600
    claims.clock = lambda: first
    origin = writer_lease.ReplayOrigin("row", "key", "input", 600)
    assert claims.completed_claim(origin) == {"committed": True}
    assert claims.run("key", "input", _unexpected, expires_after=600)["replayed"]
    claims.clock = lambda: first + 601
    assert claims.completed_claim(origin) is None
    assert claims.run("key", "input", lambda: "new", expires_after=600) == "new"


@pytest.mark.parametrize("unknown_terminal", [False, True])
def test_old_present_proof_prevents_a_second_write(store, claims, tmp_path, unknown_terminal):
    token = _interrupt(claims, "key", tmp_path)
    with store:
        store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
    if unknown_terminal:
        with claims._connect() as conn:
            conn.execute("UPDATE mutations SET state = 'completed', result = ?, owner = NULL WHERE key = 'key'",
                         (writer_lease._OUTCOME_UNKNOWN_PAYLOAD,))
            conn.execute("UPDATE mutations SET receipt_root = NULL WHERE key = 'key'")
    claims.clock = lambda: save_settle.asked_at(token) + 8 * 86400
    with pytest.raises(OpError, match="MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"):
        claims.run("key", "input", _unexpected, unknown_hold=lambda: None, store_root=tmp_path)


def test_queued_rollback_can_reclaim_a_replay_marked_at_commit(store, claims, tmp_path):
    from evermatter import write_intake

    _interrupt(claims, "key", tmp_path)
    claim = write_intake._Claim("row", "remember", {"content": "input"}, {}, None, 1, 0, None, None)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as intake:
        intake.execute("CREATE TABLE intake (id, generation, state, commit_reached, arguments)")
        intake.execute("INSERT INTO intake VALUES ('row', 0, 'applying', 1, 'input')")
        replay = write_intake._Replay(tmp_path, claim, commit_reached=True, conn=intake)

        def save():
            assert not replay.commit_reached
            assert intake.execute("SELECT commit_reached, arguments FROM intake").fetchone() == (0, "input")
            return "new"

        bound = write_intake._REPLAY.set(replay)
        try:
            assert claims.run("key", "input", save, existing_only=lambda: replay.commit_reached) == "new"
        finally:
            write_intake._REPLAY.reset(bound)


def test_rollback_fences_a_late_writer_and_waits_for_a_busy_store(store, claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    with store:
        store.execute("BEGIN IMMEDIATE")
        with pytest.raises(OpError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"):
            claims.run("key", "input", _unexpected)
    assert claims.run("key", "input", lambda: "new") == "new"
    proof = save_settle.Proof(token)
    with pytest.raises(OpError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"), store:
        proof.begin(store)
    assert store.execute("SELECT key, value FROM store_meta").fetchall() == [
        (save_settle.OUTCOME + token, "cancelled"),
    ]


def test_a_queued_save_that_gave_up_before_rollback_proof_can_queue_again(store, claims, tmp_path, monkeypatch):
    from evermatter import write_intake, write_intake_access, write_intake_unknown

    _interrupt(claims, "key", tmp_path)
    standing, refusal = claims.dead_redeem_claim("key", _unexpected)
    with closing(sqlite3.connect(":memory:")) as intake:
        intake.execute("CREATE TABLE intake (id, generation, state, commit_reached, arguments, error_code, error, "
                       "updated_at, finished_at, origin, origin_ttl, kept_custody, claim_read_at)")
        intake.execute("INSERT INTO intake VALUES ('row', 0, 'failed', 1, 'input', 'MUTATION_OUTCOME_UNKNOWN', "
                       "NULL, 0, 0, 'origin', 600, 0, NULL)")
        monkeypatch.setattr(write_intake, "_write", lambda *a, **k: nullcontext(intake))
        monkeypatch.setattr(write_intake_kept, "_add_late_columns", lambda *_: None)
        assert write_intake_unknown.settle(tmp_path, "row", 0, standing, refusal)
        assert intake.execute(
            f"SELECT arguments, error_code FROM intake WHERE {write_intake_access.queues_again_sql()}",
        ).fetchone() == ("input", "SAVE_NOT_LANDED")


def test_dead_redeem_with_store_rollback_restores_its_row(store, claims, tmp_path, monkeypatch):
    from evermatter import write_intake, write_intake_redeem

    _interrupt(claims, "redeem-key", tmp_path)
    with closing(sqlite3.connect(":memory:")) as intake:
        intake.execute("CREATE TABLE intake (id, redeem_key, owner_attempt, owner_phase, state, seq, arguments, updated_at)")
        intake.execute("INSERT INTO intake VALUES ('row', 'redeem-key', 'dead', 'claimed', 'redeeming', 1, 'input', 0)")
        monkeypatch.setattr(write_intake, "_store", lambda *a, **k: nullcontext(intake))
        monkeypatch.setattr(write_intake, "_write", lambda *a, **k: nullcontext(intake))
        monkeypatch.setattr(write_intake_redeem, "_sweep_unknown", lambda *a: 0)
        monkeypatch.setattr(claims, "process_gone", lambda owner: True)
        manager = SimpleNamespace(idempotency=claims, exact_commit_evidence=_unexpected,
                                  report_collection_head=_unexpected)
        assert write_intake_redeem.sweep_dead(tmp_path, manager, 1) == 1
        assert intake.execute("SELECT state, redeem_key, owner_attempt, arguments FROM intake").fetchone() == (
            "kept", None, None, "input",
        )


@pytest.mark.parametrize("later_proof", ["unattributed", "none", "same_call", "other_scope"])
def test_sweep_distinguishes_a_rollback_from_an_uncertain_resend(
    store, claims, tmp_path, monkeypatch, later_proof,
):
    capture = write_intake_kept.Capture(
        "observe_memory", {"text": "The beacon flashed"}, "leaf", None, {}, None, "owner", "Beacon", "attempt",
    )
    token = _interrupt(claims, "key", tmp_path, claim_input=(capture.encode(), str(tmp_path)))
    if later_proof != "none":
        scope = capture.scope if later_proof == "same_call" else "another owner"
        marker = None if later_proof == "unattributed" else save_settle.call_digest(scope, "input")
        # A previous release's proof supplies no link to this call.
        later = save_settle.Proof(f"{int(token[:12], 16) + 1:012x}{token[12:]}", marker)
        with store:
            later.begin(store)
            later.finish(store, 12, {"path": "Notes/Beacon.md"})

    kept = []

    def keep(_root, attempt):
        kept.append(attempt)
        return SimpleNamespace(intake_id="receipt")

    monkeypatch.setattr(write_intake_kept, "claims_named", lambda *_: set())
    monkeypatch.setattr(write_intake_kept, "keep", keep)
    manager = SimpleNamespace(
        idempotency=claims, exact_commit_evidence=_unexpected,
        config=writer_lease.LeaseConfig(state_dir=tmp_path),
    )
    assert write_intake_sweep._sweep_claims(tmp_path, manager, 1) == 1
    (row,) = kept
    if later_proof == "same_call":
        assert row.state == "applied" and not row.keeps_input
        assert row.outcome["settled_by_resend"]
        return
    assert row.arguments == capture.arguments and row.keeps_input
    if later_proof == "unattributed":
        assert row.outcome["outcome_unknown"] and row.read_first
        assert "later attempt" in row.error["message"]
        assert "Send the save again." not in row.error["remediation"]
    else:
        assert row.outcome["committed"] is False
        assert row.error["message"] == "The save did not commit."
        assert row.error["remediation"] == "Send the save again."


def test_a_live_owner_can_still_commit_after_a_retry(claims):
    def save():
        assert claims.ask_core("key", save_protocol.new_token())
        with pytest.raises(OpError, match="MUTATION_ACKNOWLEDGEMENT_PENDING"):
            claims.run("key", "input", _unexpected, settle=_unexpected, unknown_hold=lambda: None)
        return "saved"

    assert claims.run("key", "input", save) == "saved"
    assert claims.run("key", "input", _unexpected) == "saved"


def test_another_scope_cannot_collect_a_dead_owners_reply_with_the_same_key(claims, tmp_path, monkeypatch):
    manager = SimpleNamespace(config=writer_lease.LeaseConfig(state_dir=tmp_path))

    def key(scope):
        with library_scope():
            return writer_lease._effective_idempotency_key(
                manager, command=None, mutation_subject=tmp_path, digest="input",
                idempotency_key="same-public-key", principal_scope=scope,
            )[0]

    token = _interrupt(claims, key("first"), tmp_path)
    result = {"path": "Notes/Harbour.md", "leaf_result": {"unit_ref": "mem:1#obs-1"}}
    monkeypatch.setattr(save_settle, "replay", lambda root, found: {**found, "replayed": True})

    def settle(asked):
        assert asked == token
        return save_settle.Settled(asked, True, result)

    assert claims.run(key("second"), "input", lambda: "other save", settle=_unexpected) == "other save"

    def denied():
        raise PermissionError

    with pytest.raises(PermissionError):
        claims.run(key("first"), "input", _unexpected, settle=settle, on_replay=denied)
    assert claims.run(key("first"), "input", _unexpected) == {**result, "replayed": True}


@pytest.fixture
def store(monkeypatch, tmp_path):
    database = tmp_path / "store.sqlite"
    monkeypatch.setattr(connection, "store_path", lambda root: database)
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT")
        db.execute("CREATE TABLE store_mode(id INTEGER, mode TEXT, revision INTEGER)")
        db.execute("INSERT INTO store_mode VALUES (1, 'store', 21)")
        db.commit()
        yield db


@pytest.mark.parametrize("by_python", [False, True])
def test_the_store_identity_survives_even_when_the_graph_receipt_exists(store, claims, tmp_path, by_python, monkeypatch):
    token = _interrupt(claims, "key", tmp_path)
    proof = save_settle.Proof(token)
    page_id = "725c36af-0686-462e-873e-076ccb56666f"
    unit_ref = f"evermatter://memory/{page_id}#obs-1"
    identity = {"kind": "page", "page_id": page_id, "page_version": "abc", "unit_ref": unit_ref}
    leaf = {"path": "Notes/Beacon.md", "evermatter_id": page_id, "after_hash": "abc", "unit_ref": unit_ref}

    def replay(root, found):
        assert root == tmp_path and found == identity
        return leaf

    monkeypatch.setattr(save_settle, "replay", replay)
    with store:
        if by_python:
            proof.begin(store)
            proof.finish(store, 11, identity)
        else:
            store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
            terminal = {"state": "committed", "path": leaf["path"], "leaf_result": leaf}
            stored = json.dumps({"terminal": terminal, "revision": 11, "intents": []})
            store.execute("INSERT INTO store_meta VALUES (?, ?)", (save_settle.RESULT + token, stored))
    answer = claims.run("key", "input", _unexpected, commit_evidence=lambda *args: True,
                        resume_canonically_committed=_unexpected)
    assert answer == leaf
    with pytest.raises(OpError, match="MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"), store:
        proof.begin(store)
        pytest.fail("a second attempt reached the content write")


def test_a_legacy_python_result_without_a_terminal_still_proves_the_save(store, claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    with store:
        store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
        store.execute("INSERT INTO store_meta VALUES (?, ?)", (
            save_settle.RESULT + token, '{"terminal": null, "intents": [], "by": "python"}',
        ))
    with pytest.raises(OpError, match="MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"):
        claims.run("key", "input", _unexpected, unknown_hold=lambda: None)


def test_the_page_proof_keeps_only_the_reply_fields(store):
    store.execute("CREATE TABLE store_pages(path TEXT, frontmatter_json TEXT, sha256 TEXT)")
    note_id = "725c36af-0686-462e-873e-076ccb56666f"
    front = {"title": "The harbour", "evermatter_id": note_id, "summary": "Private text"}
    token = save_protocol.new_token()
    with store:
        proof = save_settle.Proof(token)
        proof.begin(store)
        store.execute("INSERT INTO store_pages VALUES ('Notes/Beacon.md', ?, ?)", (json.dumps(front), "b" * 64))
        with save_settle.observation(f"evermatter://memory/{note_id}#obs-1"):
            proof.page(store, 11, "Notes/Beacon.md")
    rows = dict(store.execute("SELECT key, value FROM store_meta"))
    assert rows.pop(save_settle.OUTCOME + token) == "saved"
    raw = rows.pop(save_settle.RESULT + token)
    assert not rows
    assert json.loads(raw) == {
        "kind": "page", "page_id": note_id, "page_version": "b" * 64,
        "unit_ref": f"evermatter://memory/{note_id}#obs-1",
        "by": "python", "revision": 11, "call_digest": None,
    }


def test_the_record_proof_keeps_the_row_identity_without_field_placements(store, tmp_path):
    proof = save_settle.Proof(save_protocol.new_token())
    receipt = {"collection_id": "col-1", "item_key": "item-1", "after_item_hash": "a" * 64,
               "affected_paths": ["Entries/1.md"], "outcome": "committed"}
    with store:
        proof.begin(store)
        proof.record(store, {**receipt, "timeline": {"placements": {"notes": "current"}}})
    result = save_settle.settle(tmp_path, proof.token)
    assert result.saved and result.result == {
        "kind": "record", "collection_id": "col-1", "item_key": "item-1", "row_version": "a" * 64,
    }
    kept, = store.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.RESULT + proof.token,)).fetchone()
    assert json.loads(kept)["revision"] == 21


def test_recovered_page_uses_the_current_name_and_withholds_absence_the_same_way(tmp_path, monkeypatch):
    from evermatter import memory_refs, mutation_terminal, vault
    from evermatter.governance import egress
    from evermatter.vault_store import read

    page_id = "725c36af-0686-462e-873e-076ccb56666f"
    new_path = "Notes/New.md"
    version = "b" * 64
    unit_ref = f"{memory_refs.memory_ref(page_id)}#obs-1"
    identity = {"kind": "page", "page_id": page_id, "page_version": version, "unit_ref": unit_ref}
    monkeypatch.setattr(read, "request_snapshot", lambda *a, **k: nullcontext())
    access = "visible"

    def resolve(root, reference):
        assert root == tmp_path and reference == memory_refs.memory_ref(page_id)
        if access == "withheld":
            raise memory_refs.ReferenceError("REFERENCE_NOT_FOUND", "no page")
        return new_path

    def read_page(root, path):
        assert root == tmp_path and path == tmp_path / new_path
        if access == "removed":
            raise FileNotFoundError(path)
        source = f"---\ntitle: New title\nevermatter_id: {page_id}\n---\n# New title\n"
        return source, SimpleNamespace(expected_content_hash=version, recheck=lambda _: None)

    monkeypatch.setattr(egress, "resolve_visible_identifier", resolve)
    monkeypatch.setattr(egress, "postfilter", lambda _command, leaf, _root: leaf)
    monkeypatch.setattr(vault, "read_guarded_text", read_page)

    def answer():
        return mutation_terminal.project_terminal(save_settle.replay(tmp_path, identity), outcome_verb="saved")

    visible = answer()
    assert "New title" in visible["user_summary"] and visible["path"] == new_path
    assert visible["unit_ref"] == unit_ref
    for access in ("removed", "withheld"):
        unavailable = answer()
        assert unavailable["user_summary"].startswith("Saved. The page cannot be shown now.")
        assert access not in unavailable["user_summary"]
        assert not {"path", "unit_ref", "title"} & unavailable.keys()


def test_an_expired_claim_cannot_treat_a_pruned_outcome_as_proof_of_absence(store, claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    claims.clock = lambda: save_settle.asked_at(token) + save_settle.CLAIM_SECONDS
    with pytest.raises(OpError, match="MUTATION_OUTCOME_UNKNOWN"):
        claims.run("key", "input", _unexpected, unknown_hold=lambda: None)
    assert not store.execute("SELECT 1 FROM store_meta").fetchone()


def test_pruning_preserves_both_age_and_row_number_floors_in_one_bounded_step(store):
    day = 86_400_000
    now = time.time_ns() // 1_000_000
    assert save_settle.CLAIM_SECONDS == 6 * day / 1000

    def seed(number, prefix, days):
        key = f"{prefix}{now - days * day:012x}{number:020x}"
        store.execute("INSERT INTO store_meta(rowid, key, value) VALUES (?, ?, 'saved')", (number, key))
        return key

    outcome, result = save_settle.OUTCOME, save_settle.RESULT
    expired = {seed(n, outcome, 8) for n in range(1, 80)}
    recent = seed(80, outcome, 6)
    protected = seed(9000, outcome, 8)
    old_result = seed(5001, result, 8)
    newest = seed(9900, result, 8)
    store.execute("INSERT INTO store_meta(rowid, key, value) VALUES (10000, 'other', 'kept')")
    with store:
        proof = save_settle.Proof(save_protocol.new_token())
        proof.begin(store)
        proof.finish(store, 12, {"path": "Notes/Beacon.md"})
    kept = {key for key, in store.execute("SELECT key FROM store_meta")}
    assert 0 < len(kept & expired) < len(expired)
    assert {recent, protected, newest, "other"} <= kept
    assert old_result not in kept
