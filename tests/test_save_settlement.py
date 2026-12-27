"""A save with a lost result must leave one canonical change and keep its identity."""

from __future__ import annotations

import hashlib
import io
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault as vault_fixture  # noqa: F401
from test_vault_store_read_write import ALPHA, DIAGRAM, put, rows, stored, stored_body, writer  # noqa: F401

from evermatter import edit, public_surface, save_protocol, save_route, save_settle, vault, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import preview
from evermatter.vault_store import derivation, write

LINE = b"The outer buoy is unlit."
SECTION = b"\n## Markers\n\nThe inner buoy is lit.\n"
LOST = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"


@pytest.fixture(name="vault")
def _vault(vault_fixture):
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
    manager = SimpleNamespace(projection_guard=lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(writer_lease, "active_manager", lambda: manager)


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
    assert (first, retried) == (LOST, LOST)


def test_caught_error_after_the_python_commit_preserves_the_original(stored, writer, monkeypatch):  # noqa: F811
    original = b"The new diagram shows the outer buoy.\n"
    digest = hashlib.sha256(original).hexdigest()
    plan = vault.PlannedWrite(stored / DIAGRAM, vault.PreparedBinaryContent(io.BytesIO(original), len(original), digest))
    sql = "SELECT sha256, size FROM store_binaries WHERE path = ?"

    def check():
        assert rows(stored, sql, DIAGRAM) == [(digest, len(original))]
        assert (stored / DIAGRAM).read_bytes() == original

    with preview.preview_store(stored, writer.handle):
        _stop_after_commit(monkeypatch, check)
        with pytest.raises(OSError, match="derivation unavailable"):
            vault.batch_atomic_write([plan], vault_root=stored, post_commit_fanout=False)
    assert rows(stored, sql, DIAGRAM) == [(digest, len(original))]
    assert (stored / DIAGRAM).read_bytes() == original


def test_an_old_claim_replays_the_save_that_its_store_still_holds(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    token = save_protocol.new_token()
    now = save_settle.asked_at(token) + save_settle.CLAIM_SECONDS + 1
    claims = writer_lease.IdempotencyStore(tmp_path / "claims" / "idempotency.sqlite", clock=lambda: now)
    assert save_settle.claim(claims, "buoy", "same-edit", token)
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
    assert sent == terminal
    assert stored_body(stored, ALPHA).count(LINE) == 1
