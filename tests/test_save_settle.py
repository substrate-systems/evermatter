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
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read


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
    with pytest.raises(OpError, match="IDEMPOTENCY_KEY_REUSED"):
        claims.run(key, "changed", _unexpected)
    assert claims.run(key, "input", lambda: "saved", commit_evidence=_unexpected) == "saved"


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
        later = save_settle.Proof(f"{int(token[:12], 16) + 1:012x}{token[12:]}", "later", "receipt", marker)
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


def test_another_scope_cannot_collect_a_dead_owners_reply_with_the_same_key(claims, tmp_path):
    manager = SimpleNamespace(config=writer_lease.LeaseConfig(state_dir=tmp_path))

    def key(scope):
        with library_scope():
            return writer_lease._effective_idempotency_key(
                manager, command=None, mutation_subject=tmp_path, digest="input",
                idempotency_key="same-public-key", principal_scope=scope,
            )[0]

    token = _interrupt(claims, key("first"), tmp_path)
    result = {"path": "Notes/Harbour.md", "leaf_result": {"unit_ref": "mem:1#obs-1"}}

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
def store(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT")
        monkeypatch.setattr(read, "snapshot", lambda root, join_request: nullcontext(SimpleNamespace(connection=db)))
        yield db


@pytest.mark.parametrize("by_python", [False, True])
def test_the_store_terminal_survives_even_when_the_graph_receipt_exists(store, claims, tmp_path, by_python):
    token = _interrupt(claims, "key", tmp_path)
    proof = save_settle.Proof(token, "request", "receipt")
    leaf = {"path": "Notes/Beacon.md", "unit_ref": "mem:1#obs-1"}
    with store:
        if by_python:
            proof.begin(store)
            proof.finish(store, 11, leaf)
        else:
            store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
            terminal = {"state": "committed", "path": leaf["path"], "leaf_result": leaf}
            stored = json.dumps({"terminal": terminal, "revision": 11, "intents": []})
            store.execute("INSERT INTO store_meta VALUES (?, ?)", (save_settle.RESULT + token, stored))
    answer = claims.run("key", "input", _unexpected, commit_evidence=lambda *args: True,
                        resume_canonically_committed=_unexpected)
    assert answer["path"] == leaf["path"] and answer["leaf_result"] == leaf
    with pytest.raises(OpError, match="MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"), store:
        proof.begin(store)
        pytest.fail("a second attempt reached the content write")


def test_a_legacy_python_result_without_a_terminal_still_proves_the_save(store, claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    store.execute("INSERT INTO store_meta VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
    store.execute("INSERT INTO store_meta VALUES (?, ?)", (save_settle.RESULT + token, save_settle.BY_PYTHON))
    with pytest.raises(OpError, match="MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"):
        claims.run("key", "input", _unexpected, unknown_hold=lambda: None)


def test_the_page_proof_keeps_only_the_reply_fields(store):
    store.execute("CREATE TABLE store_pages(path TEXT, frontmatter_json TEXT, sha256 TEXT)")
    note_id = "725c36af-0686-462e-873e-076ccb56666f"
    front = {"title": "The harbour", "evermatter_id": note_id, "summary": "Private text"}
    token = save_protocol.new_token()
    with store:
        proof = save_settle.Proof(token, "request", "receipt")
        proof.begin(store)
        store.execute("INSERT INTO store_pages VALUES ('Notes/Beacon.md', ?, ?)", (json.dumps(front), "b" * 64))
        proof.page(store, 11, "Notes/Beacon.md")
    rows = dict(store.execute("SELECT key, value FROM store_meta"))
    assert rows.pop(save_settle.OUTCOME + token) == "saved"
    raw = rows.pop(save_settle.RESULT + token)
    assert not rows and "Private text" not in raw
    kept = json.loads(raw)
    assert kept["by"] == "python" and kept["revision"] == 11 and kept["intents"] == []
    assert kept["terminal"]["state"] == "committed"
    assert kept["terminal"]["leaf_result"] == {
        "path": "Notes/Beacon.md", "after_hash": "b" * 64, "evermatter_id": note_id, "title": "The harbour",
    }


def test_the_record_proof_keeps_the_row_identity_without_field_placements(store, tmp_path):
    store.execute("CREATE TABLE store_mode(id INTEGER, revision INTEGER)")
    store.execute("INSERT INTO store_mode VALUES (1, 21)")
    proof = save_settle.Proof(save_protocol.new_token(), "request", "receipt")
    receipt = {"item_key": "item-1", "affected_paths": ["Entries/1.md"], "outcome": "committed"}
    with store:
        proof.begin(store)
        proof.record(store, {**receipt, "timeline": {"placements": {"notes": "current"}}})
    result = save_settle.settle(tmp_path, proof.token)
    assert result.saved and result.result["leaf_result"] == receipt
    kept, = store.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.RESULT + proof.token,)).fetchone()
    assert json.loads(kept)["revision"] == 21


def test_an_expired_claim_cannot_treat_a_pruned_outcome_as_proof_of_absence(claims, tmp_path):
    token = _interrupt(claims, "key", tmp_path)
    claims.clock = lambda: save_settle.asked_at(token) + save_settle.CLAIM_SECONDS
    with pytest.raises(OpError, match="MUTATION_OUTCOME_UNKNOWN"):
        claims.run("key", "input", _unexpected, settle=_unexpected)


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
    protected = seed(5000, outcome, 8)
    old_result = seed(5001, result, 8)
    newest = seed(9900, result, 8)
    store.execute("INSERT INTO store_meta(rowid, key, value) VALUES (10000, 'other', 'kept')")
    with store:
        proof = save_settle.Proof(save_protocol.new_token(), "request", "receipt")
        proof.begin(store)
        proof.finish(store, 12, {"path": "Notes/Beacon.md"})
    kept = {key for key, in store.execute("SELECT key FROM store_meta")}
    assert 0 < len(kept & expired) < len(expired)
    assert {recent, protected, newest, "other"} <= kept
    assert old_result not in kept
