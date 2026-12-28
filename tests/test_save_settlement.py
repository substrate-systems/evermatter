"""A save whose result did not arrive leaves one canonical change and keeps its identity."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from test_collection_store_writer import CID, create, store  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault as vault_fixture  # noqa: F401
from test_vault_store_read_write import ALPHA, DIAGRAM, put, rows, stored, stored_body, writer  # noqa: F401

from evermatter import (
    edit,
    public_surface,
    save_audit,
    save_audit_expiry,
    save_protocol,
    save_route,
    save_settle,
    vault,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime, views
from evermatter.vault_store import derivation, write

LINE = b"The outer buoy is unlit."
SECTION = b"\n## Markers\n\nThe inner buoy is lit.\n"


@pytest.fixture(name="vault")
def _vault(vault_fixture):  # noqa: F811
    return vault_fixture


def _stop_after_commit(monkeypatch, check):
    usual = derivation.committed

    def stop_once(*args):
        monkeypatch.setattr(derivation, "committed", usual)
        check()
        raise OSError("derivation unavailable")

    monkeypatch.setattr(derivation, "committed", stop_once)


def _reply(operation):
    # The command wrapper converts a caught error using the writer's actual commit mark.
    try:
        return operation()
    except Exception as error:
        if writer_lease._raised_after_commit(error, writer_lease.active_mutation_committed()):
            raise writer_lease.committed_result_lost() from error
        raise


def _attempt(claims, operation, **options):
    active = writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "observe_memory", "receipt"))
    observed = writer_lease._ACTIVE_MUTATION_COMMITTED.set(False)
    requested = writer_lease._ACTIVE_REQUESTED_COMMIT.set(False)
    try:
        return claims.run("buoy", "same-edit", lambda: _reply(operation),
                          commit_observed=writer_lease.active_mutation_committed, **options)
    except (OSError, OpError) as error:
        return getattr(error, "code", type(error).__name__)
    finally:
        writer_lease._ACTIVE_REQUESTED_COMMIT.reset(requested)
        writer_lease._ACTIVE_MUTATION_COMMITTED.reset(observed)
        writer_lease._ACTIVE_MUTATION_TRACE.reset(active)


def _settlement_guard(monkeypatch):
    monkeypatch.setattr(writer_lease.LeaseManager, "projection_guard", lambda *_a, **_kw: nullcontext())


@pytest.mark.parametrize("route", ["python", "core-then-python", "core-then-core"])
def test_caught_error_after_an_append_keeps_its_request_key(stored, writer, tmp_path, monkeypatch, route):  # noqa: F811
    write.commit(writer, put(ALPHA, stored_body(stored, ALPHA) + SECTION))
    audit = "SELECT count(*) FROM store_audit WHERE path = ?"
    before = rows(stored, audit, ALPHA)[0][0]
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")
    switches = route != "python"
    monkeypatch.setattr(save_route, "is_on", lambda _: switches)
    monkeypatch.setattr(public_surface, "spelled", lambda _command, _arguments: ("edit_note", {"action": "replace_section"}))
    _settlement_guard(monkeypatch)

    def request(manager, _root, _tool, token, _wire, *, key, public_key):
        assert manager.idempotency.ask_core(key, token)
        return SimpleNamespace(heard=lambda _reason: None), {}, lambda: True

    monkeypatch.setattr(save_route, "_request", request)
    monkeypatch.setattr(save_route, "_ask", lambda *_a: save_protocol.SaveReply(save_protocol.REFUSED, "journal"))

    def leaf(root):
        edit.edit(root, path=ALPHA, why="Add the survey result.", heading="Markers",
                  section_position="append", new_string=LINE.decode())
        return "saved"

    def send():
        manager = SimpleNamespace(idempotency=claims)
        command = SimpleNamespace(name="observe_memory", leaf=leaf)
        return save_route.run(manager, command, (stored,), {}, key="buoy", public_key="buoy")[0]

    def check():
        assert stored_body(stored, ALPHA).count(LINE) == 1
        if switches:
            token = claims.open_token("buoy")
            assert token is not None
            assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", save_settle.OUTCOME + token) == [("saved",)]

    with preview.preview_store(stored, writer.handle):
        _stop_after_commit(monkeypatch, check)
        first = _attempt(claims, send, settle=lambda token: save_settle.settle(stored, token))
        claims = writer_lease.IdempotencyStore(claims.path)
        switches = route == "core-then-core"
        retried = _attempt(claims, send, settle=lambda token: save_settle.settle(stored, token))

    assert (stored_body(stored, ALPHA).count(LINE), rows(stored, audit, ALPHA)[0][0] - before) == (1, 1)
    assert (first, retried) == ("saved", "saved")


def test_caught_error_after_the_python_commit_preserves_the_original(stored, writer, monkeypatch):  # noqa: F811
    original = b"The new diagram shows the outer buoy.\n"
    digest = hashlib.sha256(original).hexdigest()
    destination = DIAGRAM.replace("diagram.bin", "survey.bin")
    plan = vault.PlannedWrite(stored / destination, vault.PreparedBinaryContent(io.BytesIO(original), len(original), digest),
                              create_only=True, expected_hash=vault.MISSING_CONTENT_HASH)
    sql = "SELECT sha256, size FROM store_binaries WHERE path = ?"

    def check():
        assert rows(stored, sql, destination) == [(digest, len(original))]
        assert (stored / destination).read_bytes() == original

    with preview.preview_store(stored, writer.handle):
        _stop_after_commit(monkeypatch, check)
        vault.batch_atomic_write([plan], vault_root=stored, post_commit_fanout=False)
    assert rows(stored, sql, destination) == [(digest, len(original))]
    assert (stored / destination).read_bytes() == original


def test_record_with_unfinished_view_work_is_saved_if_publication_loses_authority(store, monkeypatch):  # noqa: F811
    create(store)
    stage_all, boundary = views.PublicationBatch.stage_all, views.PublicationBatch._boundary
    refused = []

    def stage_with_cleanup(batch):
        stage_all(batch)
        # A recovered view can leave a stage to clean after the record commits.
        batch.cleanup.append((None, None, "unfinished-stage", ""))

    @contextmanager
    def lose_the_boundary_after_commit(batch):
        if batch.committed:
            refused.append(batch)
            assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (1,)
            raise OpError("MUTATION_BUSY", "View publication could not take the boundary.", None)
        with boundary(batch):
            yield

    with monkeypatch.context() as planted:
        planted.setattr(views.PublicationBatch, "stage_all", stage_with_cleanup)
        planted.setattr(views.PublicationBatch, "_boundary", lose_the_boundary_after_commit)
        try:
            result = store.append_record(CID, item={"title": "Outer buoy"}, why="Record the survey result.")
        except OpError as error:
            result = {"error": error.code}
    assert len(refused) == 1
    assert store.connection.execute("SELECT count(*) FROM items").fetchone() == (1,)
    assert result.get("outcome") == "committed", result
    assert "projection_pending" in result.get("warnings", ())


@pytest.mark.parametrize("found", ["saved", "not known", "nothing written"])
def test_a_caught_error_asks_the_store_before_releasing_a_bound_key(tmp_path, found):
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")
    token = save_protocol.new_token()
    saved_reply = {"page": ALPHA}
    checks = []

    def errors_after_core_refusal():
        assert claims.ask_core("buoy", token)
        claims.core_refused("buoy")
        raise OSError("save interrupted")

    def settle(asked):
        assert claims.open_token("buoy") == asked == token
        checks.append(asked)
        if found == "not known":
            raise save_settle.not_known()
        return save_settle.Settled(asked, found == "saved", saved_reply if found == "saved" else None)

    reply = _attempt(claims, errors_after_core_refusal, settle=settle)
    assert checks == [token]
    if found == "saved":
        replayed = {**saved_reply, "replayed": True}
        assert reply == replayed
        assert _attempt(claims, lambda: pytest.fail("a saved call ran again"), settle=settle) == replayed
    elif found == "not known":
        assert (reply, claims.open_token("buoy")) == ("MUTATION_ACKNOWLEDGEMENT_PENDING", token)
    else:
        assert (reply, claims.open_token("buoy")) == ("OSError", None)


def test_an_old_claim_replays_the_save_that_its_store_still_holds(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    token = save_protocol.new_token()
    now = save_settle.asked_at(token)
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite", clock=lambda: now)
    assert save_settle.claim(claims, "buoy", "same-edit", token)
    now += 6 * 86_400 + 1
    terminal = {"page": ALPHA}
    change = put(ALPHA, stored_body(stored, ALPHA) + b"\n" + LINE + b"\n", meta_entries=(
        (save_settle.OUTCOME + token, save_settle.SAVED),
        (save_settle.RESULT + token, json.dumps({"terminal": terminal, "intents": []})),
    ))
    write.commit(writer, change)
    _settlement_guard(monkeypatch)
    with preview.preview_store(stored, writer.handle):
        sent = _attempt(claims, lambda: pytest.fail("the saved call ran again"),
                        settle=lambda attempt: save_settle.settle(stored, attempt))
    assert sent == {**terminal, "replayed": True}
    assert stored_body(stored, ALPHA).count(LINE) == 1


def test_a_stopped_save_whose_store_cannot_be_asked_says_what_to_do(tmp_path):
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")

    def stop():
        assert claims.ask_core("buoy", save_protocol.new_token())
        claims.core_refused("buoy")
        raise OpError("STALE_EDIT", "The page has moved on.")

    def settle(_token):
        raise save_settle.not_known()

    with pytest.raises(OpError) as raised:
        claims.run("buoy", "same-edit", stop, commit_observed=lambda: False, settle=settle)
    assert raised.value.details == {"status": "uncertain", "committed": None, "stopped_by": "STALE_EDIT"}
    assert "Send the same call again" in raised.value.remediation


def test_a_python_only_claim_with_no_proof_answers_unknown_on_a_direct_retry(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    class Stopped(BaseException):
        pass

    monkeypatch.setattr(save_route, "is_on", lambda _: False)
    moment = time.time()
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite", clock=lambda: moment)

    def stop_after_write():
        def leaf(_root):
            write.commit(writer, put(ALPHA, stored_body(stored, ALPHA) + b"\n" + LINE + b"\n"))
            raise Stopped

        command = SimpleNamespace(name="observe_memory", leaf=leaf)
        return save_route.run(None, command, (stored,), {}, key="buoy", public_key="buoy")

    with pytest.raises(Stopped):
        _attempt(claims, stop_after_write)
    moment += 6 * 86_400 + 1
    assert _attempt(claims, lambda: pytest.fail("the unknown claim ran the save")) == "MUTATION_OUTCOME_UNKNOWN"
    assert stored_body(stored, ALPHA).count(LINE) == 1


def test_an_old_claim_without_an_outcome_is_cancelled_and_then_made_once(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    """This test replaced one that expected an unknown answer here for ever. Its outcome could have been dropped by age
    then. Now neither the core nor the audit drops one that a claim names, so a missing outcome says that the save never
    landed. The first look writes `cancelled` in its place, after which no late attempt can commit it."""
    fresh = save_protocol.new_token()
    old_ms = int((time.time() - save_audit_expiry.ENDS_AFTER_SECONDS - 1) * 1000)
    token = f"{old_ms:012x}{fresh[12:]}"
    now = save_settle.asked_at(token)
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite", clock=lambda: now)
    assert save_settle.claim(claims, "buoy", "same-edit", token)
    now = time.time()
    _settlement_guard(monkeypatch)
    runs = []
    with preview.preview_store(stored, writer.handle):
        for _ in range(2):
            _attempt(claims, lambda: runs.append(1) or {"page": ALPHA}, settle=lambda attempt: save_settle.settle(stored, attempt))
    assert runs == [1]
    assert rows(stored, "SELECT value FROM store_meta WHERE key = ?", save_settle.OUTCOME + token) == [("cancelled",)]


def test_two_audits_with_a_jumped_clock_leave_an_unsettled_outcome(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    token = save_protocol.new_token()
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite")
    assert save_settle.claim(claims, "buoy", "same-edit", token)
    journals = connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME)
    journals.mkdir(mode=0o700)
    journal = journals / f"{token}.jsonl"
    journal.write_bytes(b'{"command":"edit_note"}\n')
    terminal = {"page": ALPHA}
    change = put(ALPHA, stored_body(stored, ALPHA) + b"\n" + LINE + b"\n", meta_entries=(
        (save_settle.OUTCOME + token, save_settle.SAVED),
        (save_settle.RESULT + token, json.dumps({"terminal": terminal, "intents": []})),
    ))
    write.commit(writer, change)
    ahead = save_settle.asked_at(token) + save_audit_expiry.ENDS_AFTER_SECONDS + 1
    server = SimpleNamespace(call=lambda operation, **_kwargs: operation(), manager=SimpleNamespace(idempotency=claims))
    monkeypatch.setattr(runtime, "_server", lambda _root: server)
    _settlement_guard(monkeypatch)
    with preview.preview_store(stored, writer.handle):
        assert save_audit._end_old(stored, [{"at": ahead - 2}], ahead, threading.Event()) == 0
        removed = save_audit._end_old(stored, [{"at": ahead}], ahead + 1, threading.Event())
        retry = _attempt(claims, lambda: "ran again", settle=lambda attempt: save_settle.settle(stored, attempt))
    assert (removed, retry, journal.is_file()) == (0, {**terminal, "replayed": True}, True)
