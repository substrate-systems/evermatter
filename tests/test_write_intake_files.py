"""A kept save keeps the files it staged, and a redeem in a later session saves them.

OpenSpec keep-every-write-attempt, design decision 13 (task 7.2).
"""

from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import sqlite3
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_write_intake import (
    _fetch_figures,
    _Hold,
    _remote_owner,
    _send,
    _wait_for_state,
)
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_redeem import _redeem, _redeem_and_die
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    agent_refusal,
    cli_ops,
    client_artifacts,
    command_surface,
    commands,
    evidence_reuse,
    held_uploads,
    local_ingress,
    mutation_terminal,
    private_state,
    save_route,
    source_imports,
    upload_handoff,
    write_intake,
    write_intake_kept,
    write_intake_pins,
    write_intake_redeem,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope, local_owner_principal

#: A file's bytes; the store keeps any content type.
_PHOTO = b"\x89PNG\r\n\x1a\n" + b"appointment card" * 64


@contextmanager
def _local_session(session_id: str) -> Iterator[None]:
    """A verified local client session, as `LocalIngressMiddleware` binds one per request."""
    bearer = f"exo_s1.synthetic-{session_id}"
    grant = local_ingress.LocalGrant(
        bearer=bearer,
        access_token=local_ingress.LocalIngressAccessToken(
            token=bearer, client_id="home", scopes=list(local_ingress.LOCAL_SCOPES),
            expires_at=None,
        ),
        client_id="home",
        session_id=session_id,
    )
    token = local_ingress._GRANT.set(grant)  # noqa: SLF001
    try:
        yield
    finally:
        local_ingress._GRANT.reset(token)  # noqa: SLF001


def _held_photo(vault: Path, *, status: str | None = None) -> dict:
    return held_uploads.hold(
        vault, io.BytesIO(_PHOTO), lane="evidence", filename="card.png", content_type="image/png",
        max_bytes=1024 * 1024, status=status,
    )


#: The owner as a client without a signed login: the holds bind to the local session alone.
_OWNER = local_owner_principal(surface="mcp")


def _evidence(vault: Path, handle: dict) -> dict:
    sent = {"scope": "Clinic", "category": "Appointments", "files": [handle]}
    return _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)


def _kept_evidence_save(vault: Path, holder, monkeypatch, handle: dict) -> str:
    """An Evidence save of `handle` that stages the file and then meets a busy boundary."""
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        _evidence(vault, handle)
    assert busy.value.code == "MUTATION_BUSY"
    return busy.value.kept["ref"]


def _kept_row(vault: Path, ref: str) -> sqlite3.Row:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT state, arguments, pinned_bytes, file_states FROM intake WHERE id = ?",
            (ref.removeprefix(write_intake.REF_PREFIX),),
        ).fetchone()


def _pinned_files(vault: Path) -> list[Path]:
    return sorted(write_intake_pins._store(vault).glob("*.bin"))  # noqa: SLF001


def _vault_files(vault: Path) -> dict[Path, bytes]:
    """The bytes of every file but the access journal, which a read of an owner-only page extends."""
    return {path: path.read_bytes() for path in vault.rglob("*") if path.is_file() and "_Governance" not in path.parts}


def _keep_before_stage(vault, monkeypatch, command, arguments, *, who=_OWNER, injected=()):
    from functools import wraps

    @wraps(command.leaf)
    def refuse(*args, **kwargs):
        raise OpError("INVALID_ARGUMENT", "a required field was refused", details={"committed": False})

    with monkeypatch.context() as refusal, pytest.raises(OpError) as caught:
        refusal.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
        # Refuse at the entry to the leaf, before the file door has staged anything.
        _send(replace(command, leaf=refuse), vault, arguments, principal=who, injected=injected)
    if who == _OWNER:
        assert caught.value.code == "INVALID_ARGUMENT", caught.value
    return caught.value


def _allow_cancellation(monkeypatch):
    """Cancelling a hold needs a launcher that knows its marker, as a standalone server does."""
    from evermatter import artifact_lifecycle

    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())


def _photo_call(*handles):
    return {"scope": "Clinic", "category": "Appointments", "files": list(handles)}


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("hold_end", ["live", "expired", "cancelled"])
def test_unstaged_hold_can_be_redeemed_in_a_later_session(vault, managers, monkeypatch, hold_end):
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        error = _keep_before_stage(vault, monkeypatch, _command("preserve_artifacts"), _photo_call(handle))
    ref = error.kept["ref"]
    row = _kept_row(vault, ref)
    assert row["pinned_bytes"] == len(_PHOTO)
    assert _pinned_files(vault)[0].read_bytes() == _PHOTO
    if hold_end == "expired":
        later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
        monkeypatch.setattr(held_uploads, "_now", lambda: later)
        with _local_session("session-a"):
            assert held_uploads.live(vault, handle["download_url"]) is None
    elif hold_end == "cancelled":
        _allow_cancellation(monkeypatch)
        with _local_session("session-a"):
            assert held_uploads.cancel(vault, handle["download_url"]) == len(_PHOTO)
    with _local_session("session-b"):
        saved = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)
    assert saved["redeemed"]["state"] == "applied"
    assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO
    assert not _pinned_files(vault)
    assert sum(data == _PHOTO for data in _vault_files(vault).values()) == 1


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("other_person", [False, True])
def test_unstaged_foreign_hold_is_never_pinned(vault, managers, monkeypatch, other_person):
    from evermatter.governance.principal import request_scope

    who = replace(_OWNER, audience_id="outside", local_owner=False) if other_person else _OWNER
    with _local_session("session-a"), request_scope(_OWNER):
        handle = _held_photo(vault)["file"]
    with _local_session("session-b"):
        error = _keep_before_stage(vault, monkeypatch, _command("preserve_artifacts"), _photo_call(handle), who=who)
    if other_person:
        assert getattr(error, "kept", None) is None and not _pinned_files(vault)
        with _local_session("session-a"):
            owned = _keep_before_stage(vault, monkeypatch, _command("preserve_artifacts"), _photo_call(handle))
        assert _kept_row(vault, owned.kept["ref"])["pinned_bytes"] == len(_PHOTO)
        return
    row = _kept_row(vault, error.kept["ref"])
    assert row["pinned_bytes"] == 0 and not _pinned_files(vault)
    assert handle["download_url"] not in row["arguments"]
    assert error.kept_diagnostics["attach_again"] == [handle["file_name"]]
    assert "redeem" not in error.kept


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("unavailable", ["gone", "cap", "claimed"])
def test_unstaged_batch_names_only_the_file_to_attach_again(vault, managers, monkeypatch, unavailable):
    with _local_session("session-a"):
        first = _held_photo(vault)["file"]
        second = held_uploads.hold(vault, io.BytesIO(_PHOTO * 2), lane="evidence", filename="other.png",
                                   content_type="image/png", max_bytes=1024 * 1024)["file"]
        held = None
        if unavailable == "gone":
            _allow_cancellation(monkeypatch)
            held_uploads.cancel(vault, second["download_url"])
        elif unavailable == "claimed":
            held = held_uploads.redeem(vault, second["download_url"], lane="evidence")
        else:
            monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_BYTES", str(2 * len(_PHOTO)))
        try:
            error = _keep_before_stage(vault, monkeypatch, _command("preserve_artifacts"), _photo_call(first, second))
        finally:
            if held is not None:
                held_uploads.restore(vault, held)
    ref = error.kept["ref"]
    assert error.kept_diagnostics["attach_again"] == ["other.png"]
    assert "redeem" not in error.kept
    row = _kept_row(vault, ref)
    assert row["pinned_bytes"] == len(_PHOTO)
    kept = write_intake.read(vault, ref=ref)["queued_write"]
    assert kept["attach_again"] == ["other.png"] and "redeem" not in kept


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("parallel", [False, True])
def test_unstaged_protected_source_resend_and_redeem_use_one_row(
    vault, managers, monkeypatch, source_schema, parallel,
):
    command = _command("capture_source")
    with _local_session("session-a"):
        handle = held_uploads.hold(vault, io.BytesIO(_PHOTO), lane="source", filename="sample.png",
                                   content_type="image/png", max_bytes=1024 * 1024)["file"]
        fields = {"title": "Sample attachment", "source_kind": "app-note", "raw_protection": True, "files": [handle]}
        error = _keep_before_stage(vault, monkeypatch, command, fields, injected=(source_schema,))
    ref = error.kept["ref"]
    assert _kept_row(vault, ref)["pinned_bytes"] == len(_PHOTO)

    def resend():
        with _local_session("session-a"):
            return _send(command, vault, fields, principal=_OWNER, injected=(source_schema,))

    def redeem():
        with _local_session("session-b"):
            return _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)

    if parallel:
        entered, finish = threading.Event(), threading.Event()
        stage = client_artifacts.stage_artifact

        def wait_inside_redeem(file, *args, **kwargs):
            if write_intake_pins.is_handle(file["download_url"]):
                entered.set()
                assert finish.wait(10)
            return stage(file, *args, **kwargs)

        monkeypatch.setattr(client_artifacts, "stage_artifact", wait_inside_redeem)
        with ThreadPoolExecutor(1) as pool:
            saving = pool.submit(redeem)
            try:
                assert entered.wait(10)
                with pytest.raises(OpError, match="being sent already"):
                    resend()
            finally:
                finish.set()
            saved = saving.result(timeout=15)
    else:
        saved = resend()
    # The landed save spent the hold. The same call sent once more, after a lost reply, still hears "saved".
    again = resend()
    assert again["redeemed"]["state"] == "applied" and again["redeemed"]["ref"] == saved["redeemed"]["ref"]
    assert saved["redeemed"]["state"] == "applied"
    assert _kept_row(vault, ref)["state"] == "applied"
    assert not _pinned_files(vault)
    assert sum(data == _PHOTO for data in _vault_files(vault).values()) == 1


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
@pytest.mark.usefixtures("ready_intake")
def test_sweep_removes_unpublished_pin_from_an_unstaged_hold(vault, managers, monkeypatch):
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]

    def stop_after_link():
        place = write_intake_pins.place

        def stop(*args, **kwargs):
            place(*args, **kwargs)
            os._exit(73)

        monkeypatch.setattr(write_intake_pins, "place", stop)
        with _local_session("session-a"):
            _keep_before_stage(vault, monkeypatch, _command("preserve_artifacts"), _photo_call(handle))

    child = multiprocessing.get_context("fork").Process(target=stop_after_link)
    child.start()
    child.join(20)
    if child.is_alive():
        child.kill()
        child.join()
    assert child.exitcode == 73
    assert _pinned_files(vault)
    write_intake_pins.sweep_pending(vault, limit=8, deadline=time.monotonic() + 5)
    assert not _pinned_files(vault)
    with _local_session("session-a"):
        assert held_uploads.live(vault, handle["download_url"]) is not None


@pytest.fixture
def ready_intake(vault: Path) -> None:
    """Keep cold schema setup out of file custody assertions with a tight reply deadline."""
    with write_intake._write(vault, create=True):  # noqa: SLF001 - prepare the same store as the keeper
        pass


def test_a_failed_file_save_keeps_its_held_file_for_a_redeem_from_a_later_session(
    vault: Path, managers, drainer, monkeypatch
) -> None:
    """Defect: a kept file save held only the upload's handle, which expires with its session's
    hold; the save could never be sent again with its file."""
    _writer, holder = managers
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        ref = _kept_evidence_save(vault, holder, monkeypatch, handle)

    row = _kept_row(vault, ref)
    stored_file = json.loads(row["arguments"])["files"][0]
    assert stored_file["download_url"].startswith(write_intake_pins.SCHEME)
    assert row["pinned_bytes"] == len(_PHOTO)

    # The session that held the file is gone, and so would be its hold.
    later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
    monkeypatch.setattr(held_uploads, "_now", lambda: later)
    with _local_session("session-b"):
        redeem = {"ref": ref, "action": "redeem-save"}
        saved = _send(_command("triage_memory"), vault, redeem, principal=_OWNER)

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    stored = saved["files"][0]
    assert stored["state"] == "stored"
    assert (vault / stored["stored_path"]).read_bytes() == _PHOTO
    assert _pinned_files(vault) == []
    assert _kept_row(vault, ref)["pinned_bytes"] == 0


@pytest.mark.usefixtures("ready_intake")
def test_a_kept_save_of_two_files_keeps_both_where_the_save_core_gets_neither(vault: Path, managers, monkeypatch) -> None:
    """Catches uploads that go back to their holds, and so end with them, where the core is switched on. This guards what a
    call has with the core switched off."""
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_evidence")
    _writer, holder = managers
    with _local_session("session-a"):
        table = held_uploads.hold(vault, io.BytesIO(b"day,place\n4,pier\n"), lane="evidence", filename="days.csv",
                                  content_type="text/csv", max_bytes=1024)["file"]
        page = held_uploads.hold(vault, io.BytesIO(b"<p>pier</p>"), lane="evidence", filename="pier.html",
                                 content_type="text/html", max_bytes=1024)["file"]  # a kind that the core never gets
        sent = {"scope": "Clinic", "category": "Appointments", "files": [table, page]}
        with _Hold(holder, vault), pytest.raises(OpError) as busy:
            _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)
    assert busy.value.code == "MUTATION_BUSY"
    assert len(_pinned_files(vault)) == 2
    assert list(held_uploads._store(vault).glob("*.claimed*")) == []  # noqa: SLF001


@pytest.mark.usefixtures("ready_intake")
def test_dismissing_a_kept_file_save_releases_its_file(vault: Path, managers, monkeypatch) -> None:
    """Defect: a dismissed save's pinned file would stay on disk, counted by no cap, for good."""
    _writer, holder = managers
    with _local_session("session-a"):
        ref = _kept_evidence_save(vault, holder, monkeypatch, _held_photo(vault)["file"])
    assert len(_pinned_files(vault)) == 1

    write_intake.dismiss(vault, ref)

    assert _pinned_files(vault) == []


def test_a_kept_file_from_an_upload_ticket_says_so_on_its_status(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: the upload's status showed a hold that would expire, though the file was kept."""
    from evermatter import server_transfer

    _writer, holder = managers
    name = "upload-" + "a" * 16
    store = private_state.store(vault, upload_handoff.STATUS_STORE_DIRNAME)
    private_state.write_record(store, name, {
        "state": "held", "binding": "mcp-local:session-a", "expires": time.time() + 3600,
        "hold_expires": time.time() + held_uploads.HOLD_TTL_SECONDS,
    }, temp_suffix=".part")
    with _local_session("session-a"):
        handle = _held_photo(vault, status=name)["file"]
        ref = _kept_evidence_save(vault, holder, monkeypatch, handle)

    record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
    assert (record["state"], record["kept_as"]) == ("kept", ref)
    assert "hold_expires" not in record

    with _local_session("session-a"):
        saved = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    # The redeem can finish before the original send publishes its earlier refusal.
    answer = server_transfer._record_send_outcome(vault, name, 201, {
        "diagnostics": {"save": {"state": "kept", "code": "MUTATION_BUSY", "kept_as": ref}},
    })
    status = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
    assert status["state"] == "saved", status
    assert (vault / status["receipt"]["path"]).read_bytes() == _PHOTO
    assert "kept_as" not in status and "next" not in status
    assert answer["outcome"] == "Saved the file."
    assert answer["diagnostics"]["receipt"] == status["receipt"]
    assert server_transfer._saved_answer(answer)["diagnostics"]["cite"] == saved["files"][0]["cite"]


def test_a_failed_pin_reports_a_retention_miss_and_the_same_hold_can_still_send(
    vault: Path, managers, monkeypatch
) -> None:
    """A pin store failure must leave the upload in its original hold and promise no kept bytes."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")

    def unavailable(*_args, **_kwargs):
        raise OSError("the pin store is unavailable")

    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        with monkeypatch.context() as fail:
            fail.setattr(write_intake_pins, "_place", unavailable)
            with _Hold(holder, vault), pytest.raises(OpError) as busy:
                _evidence(vault, handle)
        assert busy.value.code == "MUTATION_BUSY"
        assert busy.value.kept == "unavailable"
        assert _pinned_files(vault) == []
        saved = _evidence(vault, handle)

    assert saved["files"][0]["state"] == "stored"
    assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO


@pytest.mark.parametrize("committed", [True, False])
def test_the_pin_sweep_checks_the_row_before_reclaiming_interrupted_publication(
    vault: Path, managers, monkeypatch, committed
) -> None:
    """Files placed before an interrupted commit are released only if its row does not own them."""
    _writer, holder = managers
    with write_intake._write(vault, create=True):  # noqa: SLF001 - put the interruption after schema setup
        pass
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    write = write_intake._write  # noqa: SLF001

    @contextmanager
    def interrupt_insert(*args, **kwargs):
        with write(*args, **kwargs) as conn:
            conn.set_authorizer(
                lambda action, table, *_: sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_INSERT and table == "intake" else sqlite3.SQLITE_OK
            )
            yield conn

    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        with monkeypatch.context() as interrupted:
            if committed:
                # The row and pins committed, but the invocation stopped before clearing the pending record.
                interrupted.setattr(write_intake_pins, "published", lambda *_: None)
            else:
                interrupted.setattr(write_intake, "_write", interrupt_insert)
            with _Hold(holder, vault), pytest.raises(OpError) as busy:
                _evidence(vault, handle)
        assert len(_pinned_files(vault)) == 1

        write_intake_sweep.sweep(vault)
        if committed:
            ref = busy.value.kept["ref"]
            saved = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)
            assert saved["redeemed"]["state"] == "applied"
        else:
            assert busy.value.kept == "unavailable"
            assert _pinned_files(vault) == []
            saved = _evidence(vault, handle)

    assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO


def test_a_call_that_names_a_kept_file_cannot_use_it(vault: Path, managers, monkeypatch) -> None:
    """Defect: a pinned handle would let any call read a kept save's file, past its row's scope."""
    _writer, holder = managers
    with _local_session("session-a"):
        ref = _kept_evidence_save(vault, holder, monkeypatch, _held_photo(vault)["file"])
    handle = json.loads(_kept_row(vault, ref)["arguments"])["files"][0]

    with _local_session("session-a"):
        answered = _evidence(vault, handle)

    assert answered["files"][0]["code"] == "KEPT_FILE_UNAVAILABLE"
    assert len(_pinned_files(vault)) == 1


def test_a_plain_retry_of_a_refused_file_save_lands_and_closes_its_kept_row(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: keeping the file spent the upload's hold, so the retry that the busy reply advises
    failed, and a retry that landed left its kept row open, holding a second copy of the file."""
    _writer, holder = managers
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        ref = _kept_evidence_save(vault, holder, monkeypatch, handle)
        saved = _evidence(vault, handle)

    assert saved["files"][0]["state"] == "stored"
    assert _kept_row(vault, ref)["state"] == "applied"
    assert _pinned_files(vault) == []


def _open(vault: Path, ref: str) -> bool:
    """Whether the kept save is still listed: neither closed nor superseded by a later one."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute("SELECT state = 'kept' AND superseded_at IS NULL FROM intake WHERE id = ?",
                            (ref.removeprefix(write_intake.REF_PREFIX),)).fetchone()[0] == 1


@pytest.mark.usefixtures("duplicate_index", "ready_intake")
@pytest.mark.parametrize("tool", ["capture_source", "preserve_artifacts", "save_source", "save_evidence"])
def test_a_later_save_replaces_a_kept_file_only_with_the_same_bytes(
    vault: Path, source_schema, managers, monkeypatch, tool: str,
) -> None:
    """Defect: a later save with the same title and another file took the unsaved file off the open saves."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    lane = "source" if tool.endswith("source") else "evidence"
    sent = ({"title": "Card", "source_kind": "app-note"} if lane == "source"
            else {"scope": "Clinic", "category": "Appointments"})
    mcp = _mcp(monkeypatch) if tool.startswith("save_") else None

    def save(number: int) -> dict:
        """Send the photo `number` as a new upload."""
        upload = held_uploads.hold(
            vault, io.BytesIO(_PHOTO + bytes([number])), lane=lane, filename=f"card-{number}.png",
            content_type="image/png", max_bytes=1024 * 1024)["file"]
        call = {**sent, "files": [upload]}
        if mcp is not None:
            return _mcp_call(mcp, tool, {**call, "why": "keep the card"} if lane == "source" else call)
        return _send(_command(tool), vault, call, principal=_OWNER,
                     injected=(source_schema,) if lane == "source" else ())

    with _local_session("session-a"):
        with _Hold(holder, vault):
            try:
                kept = save(1)["error"]["kept"]
            except OpError as busy:
                kept = busy.kept
        assert len(_pinned_files(vault)) == 1
        other = save(2)
        assert "error" not in other, other
        assert _open(vault, kept["ref"])

        same = save(1)

    assert "error" not in same, same
    assert not _open(vault, kept["ref"])


class _Cards:
    """A client that saves numbered photos over MCP, each time as a new upload."""

    def __init__(self, vault: Path, holder, monkeypatch, tool: str) -> None:
        monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
        self.vault, self.holder, self.tool, self.mcp = vault, holder, tool, _mcp(monkeypatch)
        self.lane = tool.removeprefix("save_")
        self.sent = ({"title": "Card", "source_kind": "app-note", "why": "keep the card"} if self.lane == "source"
                     else {"scope": "Clinic", "category": "Appointments"})
        #: The argument that says why or what the file is, and the name under which a reply reports it.
        self.note, self.reported = ("why", "why_captured") if self.lane == "source" else ("description", "description")

    def upload(self, number: int) -> dict:
        return held_uploads.hold(
            self.vault, io.BytesIO(_PHOTO + bytes([number])), lane=self.lane, filename=f"card-{number}.png",
            content_type="image/png", max_bytes=1024 * 1024)["file"]

    def save(self, *numbers: int, text: str | None = None, note: str | None = None, adopt: str | None = None,
             file_id: str | None = None) -> dict:
        call = {**self.sent, "files": [
            {**self.upload(number), **({"file_id": file_id} if file_id else {})} for number in numbers]}
        options = dict(self.sent.get("options", {}))
        if adopt is not None:
            options["adoption"] = {"key": adopt, "trigger": "handed_over", "selected_file_id": call["files"][0]["file_id"]}
        if text is not None:
            options["transcriptions"] = [{"file_id": file["file_id"], "text": text} for file in call["files"]]
        if options:
            call["options"] = options
        if note is not None:
            call[self.note] = note
        self.call = call
        return _mcp_call(self.mcp, self.tool, call)

    def land(self, *numbers: int, **words: str) -> dict:
        reply = self.save(*numbers, **words)
        assert "error" not in reply, reply
        return reply

    def keep(self, *numbers: int, **words: str) -> str:
        """A save that meets a busy writer after it staged its files; returns the ref of its kept row."""
        with _Hold(self.holder, self.vault):
            return self.save(*numbers, **words)["error"]["kept"]["ref"]

    def redeem(self, ref: str, **overrides) -> dict:
        reply = _mcp_call(self.mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
            "ref": ref, **({"overrides": overrides} if overrides else {})}})
        assert "error" not in reply, reply
        return reply

    def send_links(self, monkeypatch, directory: Path) -> None:
        """Send each photo as a link from now on."""

        def fetch(file, budget, **_options) -> client_artifacts.StagedArtifact:
            data = _PHOTO + bytes([int(file["file_id"])])
            staged = directory / f"{uuid.uuid4().hex}.png"
            staged.write_bytes(data)
            budget.consume(len(data))
            return client_artifacts.StagedArtifact(
                file["file_id"], staged, len(data), hashlib.sha256(data).hexdigest(), "image/png", file["file_name"])

        monkeypatch.setattr(client_artifacts, "stage_direct_artifact", fetch)
        self.upload = lambda number: {"file_id": str(number), "file_name": f"card-{number}.png",
                                      "download_url": f"https://files.invalid/card-{number}.png"}

    def keep_unfetched(self, monkeypatch, *numbers: int, **words: str) -> str:
        """A save that is refused as busy before it fetches a file; returns the ref of its kept row."""
        def busy(*_args, **_kwargs):
            raise OpError("MUTATION_BUSY", "the vault is busy", "Retry shortly.", details={"committed": False})

        with monkeypatch.context() as patch:
            patch.setattr(client_artifacts, "_transcriptions_by_file", busy)
            ref = self.save(*numbers, **words)["error"]["kept"]["ref"]
        assert _kept_row(self.vault, ref)["file_states"] is None
        return ref

    def copies(self) -> list[Path]:
        return sorted(path for path, data in _vault_files(self.vault).items() if data.startswith(_PHOTO))


@pytest.fixture
def cards(request, vault: Path, managers, monkeypatch, duplicate_index, ready_intake) -> Iterator[_Cards]:
    with _local_session("session-a"):
        yield _Cards(vault, managers[1], monkeypatch, request.param)


_BOTH_LANES = pytest.mark.parametrize("cards", ["save_source", "save_evidence"], indirect=True)


@_BOTH_LANES
@pytest.mark.parametrize("landed", [((1,), (2,)), ((2, 1),), ((1, 2, 3),)], ids=["one-by-one", "other-order", "one-more"])
def test_a_redeem_closes_a_kept_file_save_whose_files_the_vault_holds(vault: Path, cards: _Cards, landed) -> None:
    """Defect: the redeem said "Already saved", and the row stayed listed with its files for good."""
    ref = cards.keep(1, 2)
    for numbers in landed:
        cards.land(*numbers)
    before = cards.copies()

    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}

    row = _kept_row(vault, ref)
    assert (row["state"], row["arguments"]) == ("applied", None)
    assert _pinned_files(vault) == [] and cards.copies() == before
    assert not _open(vault, ref)


@_BOTH_LANES
@pytest.mark.parametrize("again", [(1, 2), (2, 1)], ids=["same-order", "other-order"])
def test_a_file_save_sent_again_closes_its_kept_row_when_the_vault_holds_the_files(
    vault: Path, cards: _Cards, again: tuple[int, ...],
) -> None:
    """Defect: the retry said "Already saved", and the save stayed on the list of unsaved items."""
    cards.land(1)
    cards.land(2)
    ref = cards.keep(1, 2)
    before = cards.copies()
    assert _open(vault, ref)

    cards.land(*again)

    assert _kept_row(vault, ref)["state"] == "applied"
    assert _pinned_files(vault) == [] and cards.copies() == before


@_BOTH_LANES
def test_a_kept_file_save_stays_whole_until_every_file_is_stored(vault: Path, cards: _Cards, monkeypatch) -> None:
    cards.land(1)
    ref = cards.keep(1, 2)
    pinned = _pinned_files(vault)
    assert len(pinned) == 2

    def assert_kept() -> None:
        assert _open(vault, ref) and _kept_row(vault, ref)["arguments"] is not None
        assert _pinned_files(vault) == pinned

    cards.land(1)  # the reply names one of the two files
    assert_kept()
    assert cards.redeem(ref, files=[cards.upload(1)])["redeemed"]["state"] == "kept"  # so does this one
    assert_kept()

    cards.land(2)

    def refusing_the_second(name_of, stored_before):
        def run(*args, **kwargs):
            if name_of(args, kwargs) == "card-2.png":
                raise client_artifacts.SafeFetchError("INVALID_FILE", "the second file was refused")
            return stored_before(*args, **kwargs)
        return run

    with monkeypatch.context() as patch:
        patch.setattr(client_artifacts, "_already_stored_outcome", refusing_the_second(
            lambda args, _kwargs: args[0].filename, client_artifacts._already_stored_outcome))  # noqa: SLF001
        patch.setattr(evidence_reuse, "reuse", refusing_the_second(
            lambda _args, kwargs: kwargs["filename"], evidence_reuse.reuse))
        for reply in (cards.save(1, 2), cards.redeem(ref)):
            assert reply["summary"] == {"stored": 0, "failed": 1, "already_stored": 1}, reply
            assert_kept()


_WORDS = pytest.mark.parametrize("words", [{"text": "Card text."}, {"note": "The card of the spring visit."}],
                                 ids=["transcription", "note"])
_EITHER_WAY = pytest.mark.parametrize("again", [False, True], ids=["redeem", "sent-again"])


@_BOTH_LANES
@_WORDS
@_EITHER_WAY
def test_a_kept_file_save_stays_while_the_vault_lacks_its_words(
    vault: Path, cards: _Cards, words: dict[str, str], again: bool,
) -> None:
    """Defect: the row closed and its text went with it, although the reply said that the text was not recorded."""
    cards.land(1)
    ref = cards.keep(1, **words)
    before, pinned, stored = _kept_row(vault, ref)["arguments"], _pinned_files(vault), _vault_files(vault)

    reply = cards.land(1, **words) if again else cards.redeem(ref)

    assert ("transcription" if "text" in words else cards.reported) in reply["next_action"], reply
    assert again or reply["redeemed"] == {"ref": ref, "state": "kept"}
    assert _open(vault, ref) and _kept_row(vault, ref)["arguments"] == before is not None
    assert _pinned_files(vault) == pinned and len(pinned) == 1
    assert _vault_files(vault) == stored


@_BOTH_LANES
@pytest.mark.parametrize("words", [
    {"text": "Card text."}, {"note": "The card of the spring visit."},
    {"note": "The card of the spring visit.\r\n\r\n## Back\r\n\r\nRoom 4."},
], ids=["transcription", "note", "note-with-a-heading"])
@_EITHER_WAY
def test_a_kept_file_save_closes_when_the_vault_holds_its_words_too(
    vault: Path, cards: _Cards, words: dict[str, str], again: bool,
) -> None:
    cards.land(1, **words)
    cards.land(2, **words)
    ref = cards.keep(1, 2, **words)
    stored = _vault_files(vault)

    reply = cards.land(2, 1, **words) if again else cards.redeem(ref)

    assert "next_action" not in reply, reply
    assert (_kept_row(vault, ref)["state"], _kept_row(vault, ref)["arguments"]) == ("applied", None)
    assert _pinned_files(vault) == [] and _vault_files(vault) == stored


@_BOTH_LANES
@pytest.mark.parametrize("way", ["redeem", "redeem-whose-process-died", "sent-again"])
def test_a_kept_save_that_stores_one_file_and_leaves_out_the_text_of_another_stays(
    vault: Path, cards: _Cards, way: str,
) -> None:
    """Defect: the save stored something, so its row closed, and the text of the file that was there already was lost."""
    cards.land(1)
    ref = cards.keep(1, 2, text="Card text.")
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)

    if way == "redeem-whose-process-died":
        _redeem_and_die(vault, "terminal_persisted", ref, {})
    else:
        reply = _mcp_call(cards.mcp, cards.tool, cards.call) if way == "sent-again" else cards.redeem(ref)
        assert reply["summary"]["stored"] == 1 and "transcription" in reply["next_action"], reply
        assert way == "sent-again" or reply["redeemed"] == {"ref": ref, "state": "failed"}
    write_intake_sweep.sweep(vault)

    row = _kept_row(vault, ref)
    assert row["state"] == ("kept" if way == "sent-again" else "failed") and row["arguments"] == before
    assert _pinned_files(vault) == pinned and len(pinned) == 2
    if way == "sent-again":
        assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "kept"}
        assert _open(vault, ref) and _pinned_files(vault) == pinned
        return
    error = write_intake.read(vault, ref)["queued_write"]["error"]
    assert error["code"] == "SAVE_INCOMPLETE" and "transcription" in error["message"], error


def _lose_the_next_reply(monkeypatch) -> None:
    """The next save commits, and the store then fails to record its result."""
    persist = writer_lease.IdempotencyStore._persist_canonically_committed  # noqa: SLF001

    def lose_the_terminal(self, *args, **kwargs):
        monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", persist)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", lose_the_terminal)


@_BOTH_LANES
@pytest.mark.parametrize("way", ["answered", "process-died"])
def test_a_redeem_that_stores_one_file_and_drops_another_keeps_the_row(vault: Path, cards: _Cards, way: str) -> None:
    """Defect: the redeem wrote something, so its row closed, and the only copy of the file that it did not send went."""
    ref = cards.keep(1, 2)
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)
    fewer = {"files": json.loads(before)["files"][:1]}

    if way == "process-died":
        _redeem_and_die(vault, "terminal_persisted", ref, fewer)
        write_intake_sweep.sweep(vault)
    else:
        reply = cards.redeem(ref, **fewer)
        assert reply["summary"]["stored"] == 1 and reply["redeemed"] == {"ref": ref, "state": "failed"}
        assert "file list" in reply["next_action"], reply

    row = _kept_row(vault, ref)
    assert (row["state"], row["arguments"]) == ("failed", before)
    assert _pinned_files(vault) == pinned and len(pinned) == 2 and len(cards.copies()) == 1
    assert "file list" in write_intake.read(vault, ref)["queued_write"]["error"]["remediation"]
    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}
    assert _pinned_files(vault) == [] and len(cards.copies()) == 2


@_BOTH_LANES
@pytest.mark.parametrize("way", ["answered", "process-died"])
def test_a_redeem_that_drops_a_file_that_was_never_fetched_keeps_the_row(
    vault: Path, cards: _Cards, monkeypatch, tmp_path: Path, way: str,
) -> None:
    """Defect: the sweep compared only the fetched files with the reply, so it closed the row that the live redeem keeps."""
    cards.send_links(monkeypatch, tmp_path)
    fewer = {"files": [cards.upload(1)]}
    ref = cards.keep_unfetched(monkeypatch, 1, 2)
    before = _kept_row(vault, ref)["arguments"]

    if way == "process-died":
        with monkeypatch.context() as dies:
            dies.setattr(write_intake_redeem, "_finish", lambda *_args, **_kwargs: None)
            cards.redeem(ref, **fewer)
        assert _kept_row(vault, ref)["state"] == "redeeming"
        monkeypatch.setattr(writer_lease.IdempotencyStore, "process_gone", lambda *_args: True)
        write_intake_sweep.sweep(vault)
    else:
        assert cards.redeem(ref, **fewer)["redeemed"] == {"ref": ref, "state": "failed"}

    row = _kept_row(vault, ref)
    assert (row["state"], row["arguments"]) == ("failed", before) and len(cards.copies()) == 1
    assert "file list" in write_intake.read(vault, ref)["queued_write"]["error"]["remediation"]


def _a_text_instead(cards: _Cards) -> dict:
    """The overrides that put a text in place of the kept files."""
    words = "High water at the pier is at noon.\n"
    return {"files": None, **({"content": words} if cards.lane == "source" else {"name": "tide.txt", "text": words})}


@_BOTH_LANES
@pytest.mark.parametrize("way", ["reply-lost", "process-died"])
def test_a_redeem_that_puts_a_text_in_place_of_a_kept_file_and_loses_its_reply_keeps_the_row(
    vault: Path, cards: _Cards, monkeypatch, way: str,
) -> None:
    """Defect: the redeem sent no file, so its lost reply closed the row, and the only copy of the kept file went."""
    ref = cards.keep(1)
    before, pinned, text = _kept_row(vault, ref)["arguments"], _pinned_files(vault), _a_text_instead(cards)

    def pages_of_the_text() -> set[Path]:
        return {path for path, data in _vault_files(vault).items() if b"High water at the pier" in data}

    if way == "process-died":
        _redeem_and_die(vault, "commit_receipt_written", ref, text)
        write_intake_sweep.sweep(vault)
        assert pages_of_the_text()
    else:
        _lose_the_next_reply(monkeypatch)
        lost = cards.redeem(ref, **text)
        assert lost["committed"] is True and lost["redeemed"] == {"ref": ref, "state": "failed"}, lost
        assert "reply was lost" in lost["user_summary"] and "still holds a file" in lost["next_action"], lost
        written = pages_of_the_text()
        assert cards.redeem(ref, **text)["redeemed"] == {"ref": ref, "state": "failed"}
        assert written and pages_of_the_text() == written

    row = _kept_row(vault, ref)
    assert (row["state"], row["arguments"]) == ("failed", before)
    assert _pinned_files(vault) == pinned and len(pinned) == 1 and cards.copies() == []
    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}
    assert _pinned_files(vault) == [] and len(cards.copies()) == 1


@_BOTH_LANES
def test_a_redeem_that_puts_a_text_in_place_of_a_file_that_was_never_fetched_keeps_the_row(
    vault: Path, cards: _Cards, monkeypatch, tmp_path: Path,
) -> None:
    """Defect: a text of evidence is another command, which declares no files, so the kept file did not count."""
    cards.send_links(monkeypatch, tmp_path)
    ref = cards.keep_unfetched(monkeypatch, 1)
    before = _kept_row(vault, ref)["arguments"]

    reply = cards.redeem(ref, **_a_text_instead(cards))

    assert reply["redeemed"] == {"ref": ref, "state": "failed"} and "still holds a file" in reply["next_action"], reply
    assert (_kept_row(vault, ref)["state"], _kept_row(vault, ref)["arguments"]) == ("failed", before)


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize("way", ["reply-lost", "process-died"])
@pytest.mark.parametrize("fewer", [False, True], ids=["every-file", "one-file-dropped"])
def test_an_owner_only_source_that_lost_its_reply_closes_its_row_only_when_it_sent_every_file(
    vault: Path, cards: _Cards, monkeypatch, way: str, fewer: bool,
) -> None:
    """Defect: it never answers from an earlier copy, but its row stayed, and the next redeem stored a second copy."""
    cards.sent["options"] = {"raw_protection": True}
    ref = cards.keep(1, 2)
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)
    overrides = {"files": json.loads(before)["files"][:1]} if fewer else {}

    if way == "process-died":
        # In this process, because a redeem of another login has another key and the sweep closes nothing by it.
        with monkeypatch.context() as dies:
            dies.setattr(writer_lease.IdempotencyStore, "_exact_evidence", lambda *_args: False)
            dies.setattr(write_intake_redeem, "_finish", lambda *_args, **_kwargs: None)
            _lose_the_next_reply(dies)
            _mcp_call(cards.mcp, "manage_memory", {
                "operation": "review.redeem_save",
                "arguments": {"ref": ref, **({"overrides": overrides} if overrides else {})}})
        assert _kept_row(vault, ref)["state"] == "redeeming"
        with monkeypatch.context() as gone:
            gone.setattr(writer_lease.IdempotencyStore, "process_gone", lambda *_args: True)
            write_intake_sweep.sweep(vault)
    else:
        _lose_the_next_reply(monkeypatch)
        assert cards.redeem(ref, **overrides)["redeemed"] == {"ref": ref, "state": "failed" if fewer else "applied"}

    row = _kept_row(vault, ref)
    if fewer:
        assert (row["state"], row["arguments"]) == ("failed", before) and len(cards.copies()) == 1
        assert _pinned_files(vault) == pinned and len(pinned) == 2
        assert "only the missing ones" in write_intake.read(vault, ref)["queued_write"]["error"]["remediation"]
        return
    assert (row["state"], row["arguments"]) == ("applied", None) and _pinned_files(vault) == []
    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"} and len(cards.copies()) == 2


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize("dismissable", [True, False])
def test_an_owner_only_source_that_dropped_a_file_is_told_to_send_only_the_missing_one(
    vault: Path, cards: _Cards, monkeypatch, dismissable: bool,
) -> None:
    """Defect: the reply asked for the whole file list, and that redeem stored the file that had landed a second time."""
    cards.sent["options"] = {"raw_protection": True}
    ref = cards.keep(1, 2)
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)
    first, second = json.loads(before)["files"]
    monkeypatch.setattr(write_intake_kept, "person_parts_on", lambda: dismissable)
    ending = "then dismiss the kept save." if dismissable else "then leave the kept save as it is."

    for sent, copies in ((first, 1), (second, 2)):
        reply = cards.redeem(ref, files=[sent])
        assert reply["redeemed"] == {"ref": ref, "state": "failed"} and len(cards.copies()) == copies, reply
        error = write_intake.read(vault, ref)["queued_write"]["error"]
        for step in (reply["next_action"], error["remediation"]):
            assert "`files` naming only the missing ones" in step and ending in step, step
            assert "file list" not in step, step

    row = _kept_row(vault, ref)
    assert (row["state"], row["arguments"]) == ("failed", before) and _pinned_files(vault) == pinned


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize("then", ["sweep", "redeem"])
def test_an_owner_only_source_sent_again_that_lost_its_reply_closes_its_row(
    vault: Path, cards: _Cards, monkeypatch, tmp_path: Path, then: str,
) -> None:
    """Defect: the row stayed, and its redeem stored a second copy of each file."""
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "session:meadow")
    cards.sent["options"] = {"raw_protection": True}
    cards.send_links(monkeypatch, tmp_path)
    ref = cards.keep_unfetched(monkeypatch, 1, 2)
    with monkeypatch.context() as lost:
        lost.setattr(writer_lease.IdempotencyStore, "_exact_evidence", lambda *_args: False)
        _lose_the_next_reply(lost)
        assert "error" in _mcp_call(cards.mcp, cards.tool, cards.call) and len(cards.copies()) == 2

    if then == "sweep":
        write_intake_sweep.sweep(vault)
    else:
        assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}

    assert (_kept_row(vault, ref)["state"], len(cards.copies())) == ("applied", 2)


@pytest.mark.parametrize(("carried", "finds"), [
    ({}, True), ({"raw_protection": False}, True), ({"raw_protection": True}, False),
    ({"raw_protection": True, "import_identity": "photo-1"}, True),
    ({"raw_protection": True, "adoption": {"key": "card-1"}}, True),
], ids=["ordinary", "not-owner-only", "owner-only", "with-an-import-id", "with-an-adoption-key"])
def test_an_owner_only_source_finds_an_earlier_copy_only_by_a_key_that_it_carries(carried: dict, finds: bool) -> None:
    custody = commands.save_custody(_command("capture_source"), {"title": "Card", **carried})
    assert custody is not None and custody.effect == "create" and custody.finds_copies is finds


@_BOTH_LANES
@pytest.mark.parametrize("then", ["sweep", "redeem"])
def test_a_file_save_sent_again_that_lost_its_reply_keeps_its_row(
    vault: Path, cards: _Cards, monkeypatch, tmp_path: Path, then: str,
) -> None:
    """Defect: the save stored one file, left out the text of another and lost its reply, and its claim closed the row."""
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "session:meadow")
    cards.land(1)
    cards.send_links(monkeypatch, tmp_path)
    ref = cards.keep_unfetched(monkeypatch, 1, 2, text="Card text.")
    before = _kept_row(vault, ref)["arguments"]
    with monkeypatch.context() as lost:
        lost.setattr(writer_lease.IdempotencyStore, "_exact_evidence", lambda *_args: False)
        _lose_the_next_reply(lost)
        assert "error" in _mcp_call(cards.mcp, cards.tool, cards.call) and len(cards.copies()) == 2

    if then == "sweep":
        write_intake_sweep.sweep(vault)
    else:
        reply = cards.redeem(ref)
        assert "transcription" in reply["next_action"] and reply["redeemed"] == {"ref": ref, "state": "kept"}, reply

    assert (_kept_row(vault, ref)["state"], _kept_row(vault, ref)["arguments"]) == ("kept", before)
    assert len(cards.copies()) == 2


@_BOTH_LANES
@pytest.mark.parametrize("then", ["sweep", "redeem"])
def test_a_file_save_sent_again_whose_claim_holds_its_reply_closes_its_row_later(
    vault: Path, cards: _Cards, monkeypatch, tmp_path: Path, then: str,
) -> None:
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "session:meadow")
    cards.send_links(monkeypatch, tmp_path)
    ref = cards.keep_unfetched(monkeypatch, 1, 2, text="Card text.")

    def past_its_bound(*_args, **_kwargs):
        raise TimeoutError

    with monkeypatch.context() as slow:
        slow.setattr(write_intake_kept, "_transaction", past_its_bound)
        assert "error" not in _mcp_call(cards.mcp, cards.tool, cards.call)
    assert _kept_row(vault, ref)["state"] == "kept"

    if then == "sweep":
        write_intake_sweep.sweep(vault)
    else:
        assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}

    assert (_kept_row(vault, ref)["state"], len(cards.copies())) == ("applied", 2)


@_BOTH_LANES
@pytest.mark.parametrize("landed", [False, True], ids=["new", "stored-before"])
def test_a_redeem_that_selects_one_of_the_kept_files_keeps_the_row(vault: Path, cards: _Cards, landed: bool) -> None:
    """An adoption stores only the file that it selects, so the other kept file is not sent."""
    if landed:
        cards.land(1)
    ref = cards.keep(1, 2)
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)
    chosen = json.loads(before)["files"][0]["file_id"]

    reply = cards.redeem(ref, options={
        "adoption": {"key": "card-1", "trigger": "handed_over", "selected_file_id": chosen}})

    assert reply["redeemed"] == {"ref": ref, "state": "kept" if landed else "failed"}
    assert (_kept_row(vault, ref)["arguments"], _pinned_files(vault)) == (before, pinned) and len(pinned) == 2


@_BOTH_LANES
@pytest.mark.parametrize("landed", [(), (1, 2)], ids=["new", "stored-before"])
def test_a_redeem_that_sends_the_kept_files_as_new_uploads_closes_the_row(
    vault: Path, cards: _Cards, landed: tuple[int, ...],
) -> None:
    for number in landed:
        cards.land(number)
    ref = cards.keep(1, 2)

    reply = cards.redeem(ref, files=[cards.upload(2), cards.upload(1)])

    assert reply["summary"]["stored"] == 2 - len(landed) and reply["redeemed"] == {"ref": ref, "state": "applied"}
    assert _pinned_files(vault) == [] and len(cards.copies()) == 2


@_BOTH_LANES
@pytest.mark.parametrize("way", ["reply-lost", "process-died"])
@pytest.mark.parametrize("missing", [True, False], ids=["a-text-is-missing", "nothing-is-missing"])
def test_the_redeem_after_a_lost_reply_names_what_is_missing_or_closes_the_row(
    vault: Path, cards: _Cards, monkeypatch, way: str, missing: bool,
) -> None:
    """Defect: the row closed after the lost reply, and later when the same redeem read its own claim as "Saved"."""
    cards.land(1, **({} if missing else {"text": "Card text."}))
    ref = cards.keep(1, 2, text="Card text.")
    before, pinned = _kept_row(vault, ref)["arguments"], _pinned_files(vault)

    if way == "process-died":
        _redeem_and_die(vault, "commit_receipt_written", ref, {})
    else:
        _lose_the_next_reply(monkeypatch)
        lost = cards.redeem(ref)
        assert lost["committed"] is True and lost["redeemed"] == {"ref": ref, "state": "failed"}, lost
        assert "reply was lost" in lost["user_summary"] and "Redeem" in lost["next_action"], lost
    write_intake_sweep.sweep(vault)
    row = _kept_row(vault, ref)
    assert len(pinned) == len(cards.copies()) == 2
    # The claim of an Evidence save keeps the reply before the receipt, so the sweep reads there what was left out.
    knows = way == "process-died" and cards.tool == "save_evidence"
    if knows and not missing:
        assert (row["state"], row["arguments"]) == ("applied", None) and _pinned_files(vault) == []
    else:
        assert (row["state"], row["arguments"]) == ("failed", before) and _pinned_files(vault) == pinned
        said = write_intake.read(vault, ref)["queued_write"]["error"]["remediation"]
        assert ("Not saved: transcription." if knows else "Redeem") in said, said

    first, again = cards.redeem(ref), cards.redeem(ref)

    assert first["redeemed"] == again["redeemed"] == {"ref": ref, "state": "failed" if missing else "applied"}, first
    assert first["user_summary"] == again["user_summary"] and len(cards.copies()) == 2
    if missing:
        assert "transcription" in first["next_action"] and "transcription" in again["next_action"], again
        assert _kept_row(vault, ref)["arguments"] == before and _pinned_files(vault) == pinned
    else:
        assert _kept_row(vault, ref)["arguments"] is None and _pinned_files(vault) == []


@pytest.mark.parametrize(("answer", "says"), [
    ({"outcome": "replayed"}, False), ({"outcome": "replayed", "fields_not_applied": []}, True),
], ids=["page-not-compared", "page-compared"])
def test_a_replayed_hand_over_says_what_it_left_out_only_where_its_page_was_compared(answer: dict, says: bool) -> None:
    assert mutation_terminal.says_what_it_left_out({"files": [answer, {"outcome": "unselected"}]}) is says


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
def test_a_redeem_of_a_text_that_lost_its_reply_closes_the_row(vault: Path, cards: _Cards, monkeypatch) -> None:
    """A capture that wrote its text had no earlier copy, so nothing was left out."""
    text = {**cards.sent, "title": "Tide note", "content": "High water at the pier is at noon.\n"}
    with _Hold(cards.holder, vault):
        ref = _mcp_call(cards.mcp, "save_source", text)["error"]["kept"]["ref"]
    _lose_the_next_reply(monkeypatch)

    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "applied"}
    assert _kept_row(vault, ref)["arguments"] is None


@_BOTH_LANES
@_EITHER_WAY
def test_a_kept_hand_over_that_selects_one_of_two_files_closes_when_the_vault_holds_that_one(
    vault: Path, cards: _Cards, again: bool,
) -> None:
    """Defect: the file that the hand-over did not select counted as not found, so the save stayed listed for good."""
    cards.land(1)
    ref = cards.keep(1, 2, adopt="card-1")
    assert _open(vault, ref)

    reply = _mcp_call(cards.mcp, cards.tool, cards.call) if again else cards.redeem(ref)

    assert [row["outcome"] for row in reply["files"]] == ["stored", "unselected"], reply
    assert (_kept_row(vault, ref)["state"], _pinned_files(vault)) == ("applied", []) and len(cards.copies()) == 1


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
def test_a_hand_over_names_the_text_of_a_file_that_it_did_not_select(vault: Path, cards: _Cards) -> None:
    """Defect: the text was dropped without a word, and the kept row that held it closed."""
    ref = cards.keep(1, 2, adopt="card-1", text="Card text.")
    before = _kept_row(vault, ref)["arguments"]

    reply = cards.redeem(ref)

    chosen, other = reply["files"]
    assert chosen["transcription"]["state"] == "recorded" and other["outcome"] == "unselected"
    assert other["transcription"]["state"] == "not_recorded" and "not select" in other["transcription"]["reason"]
    assert "transcription" in reply["next_action"] and "hand" in reply["next_action"], reply
    assert reply["redeemed"] == {"ref": ref, "state": "failed"} and _kept_row(vault, ref)["arguments"] == before


@_BOTH_LANES
def test_a_redeem_that_gives_up_the_missing_text_closes_the_row(vault: Path, cards: _Cards) -> None:
    cards.land(1)
    ref = cards.keep(1, text="Card text.")
    assert cards.redeem(ref)["redeemed"]["state"] == "kept"

    assert cards.redeem(ref, options={"transcriptions": None})["redeemed"] == {"ref": ref, "state": "applied"}


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize(("sent", "differs"), [
    ({}, None), ({"title": "Another note"}, "title"), ({"options": {"custody_only": True}}, "custody_only"),
], ids=["whole", "other-title", "custody-only"])
def test_a_text_save_sent_again_that_finds_its_copy_closes_its_row_only_with_all_its_fields(
    vault: Path, cards: _Cards, sent: dict, differs: str | None,
) -> None:
    landed = {**cards.sent, "title": "Tide note", "content": "High water at the pier is at noon.\n"}
    text = {**landed, **sent}
    with _local_session("session-b"):
        assert "error" not in _mcp_call(cards.mcp, "save_source", landed)
    with _Hold(cards.holder, vault):
        ref = _mcp_call(cards.mcp, "save_source", text)["error"]["kept"]["ref"]
    stored = _vault_files(vault)
    assert _open(vault, ref)

    reply = _mcp_call(cards.mcp, "save_source", text)

    assert reply["capture_outcome"] == "reused" and _vault_files(vault) == stored, reply
    if differs is None:
        assert _kept_row(vault, ref)["state"] == "applied"
        return
    assert differs in reply["next_action"] and _open(vault, ref)
    assert cards.redeem(ref)["redeemed"] == {"ref": ref, "state": "kept"}
    assert _open(vault, ref) and _kept_row(vault, ref)["arguments"] is not None


@_BOTH_LANES
@pytest.mark.parametrize("words", [{}, {"text": "Card text."}], ids=["whole", "without-its-text"])
def test_a_redeem_sent_again_gives_the_same_answer_and_writes_nothing(
    vault: Path, cards: _Cards, words: dict[str, str],
) -> None:
    cards.land(1)
    ref = cards.keep(1, **words)
    first = cards.redeem(ref)
    stored, pinned = _vault_files(vault), _pinned_files(vault)

    again = cards.redeem(ref)

    assert again.pop("replayed", True) is True
    for reply in (first, again):
        reply.pop("diagnostics", None)
    assert again == first and first["redeemed"]["state"] == ("kept" if words else "applied")
    assert _vault_files(vault) == stored and _pinned_files(vault) == pinned


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize(("words", "missing"), [
    ({}, []), ({"text": "Card text."}, ["transcription"]),
    ({"note": "another reason"}, ["title", "tags", "why_captured"]),
], ids=["whole", "transcription", "fields"])
@_EITHER_WAY
def test_a_kept_handed_over_file_closes_only_when_its_page_holds_its_words(
    vault: Path, cards: _Cards, words: dict[str, str], missing: list[str], again: bool,
) -> None:
    """Defect: a file handed over with `adoption` named no field or text that the earlier page lacks, so its row closed."""
    cards.land(1)
    if "note" in words:
        cards.sent.update(title="The spring card", tags=["spring"])
    ref = cards.keep(1, adopt="card-1", **words)
    before, pinned, stored = _kept_row(vault, ref)["arguments"], _pinned_files(vault), _vault_files(vault)

    reply = cards.land(1, adopt="card-1", **words) if again else cards.redeem(ref)

    assert _vault_files(vault) == stored
    assert all(name in reply["next_action"] for name in missing) if missing else "next_action" not in reply, reply
    if missing:
        assert _open(vault, ref) and (_kept_row(vault, ref)["arguments"], _pinned_files(vault)) == (before, pinned)
    else:
        assert (_kept_row(vault, ref)["state"], _pinned_files(vault)) == ("applied", [])


@pytest.mark.parametrize(("cards", "kept", "landed", "options", "missing", "state"), [
    ("save_source", {}, {"text": "Card text."}, {}, [], "applied"),
    ("save_source", {"text": "Other text."}, {"text": "Card text."}, {}, ["transcription"], "kept"),
    ("save_source", {"note": "another reason"}, {}, {}, ["why_captured"], "kept"),
    ("save_evidence", {"sensitivity": ["health"]}, {}, {}, ["sensitivity"], "kept"),
    # An owner-only page is not compared, so the reply cannot say that nothing is missing.
    ("save_source", {"note": "another reason"}, {}, {"raw_protection": True}, [], "kept"),
], ids=["whole", "other-text", "other-reason", "evidence-classes", "owner-only"], indirect=["cards"])
def test_a_kept_hand_over_that_its_adoption_key_finds_closes_only_with_its_words(
    vault: Path, cards: _Cards, monkeypatch, kept: dict, landed: dict, options: dict, missing: list[str], state: str,
) -> None:
    """Defect: the redeem of a hand-over that had landed answered that nobody can tell whether it was saved."""
    cards.sent.update(sensitivity=kept.get("sensitivity", []), options=options)
    ref = cards.keep(1, adopt="card-1", **{name: word for name, word in kept.items() if name != "sensitivity"})
    # The key names the file by its id, so it finds only the page of that id.
    file_id = cards.call["files"][0]["file_id"]
    cards.sent["sensitivity"] = []
    with _local_session("session-b"), monkeypatch.context() as patch:
        if state == "applied":
            # This save holds the whole row and would close it, so its settlement misses the row, as on a loaded vault.
            patch.setattr(write_intake_kept, "_settle_resend", lambda *_args, **_kwargs: None)
        first = cards.land(1, adopt="card-1", file_id=file_id, **landed)["files"][0]
    assert first["outcome"] == "stored" and ("text" not in landed or first["transcription"]["state"] == "recorded")
    assert _open(vault, ref)
    stored = _vault_files(vault)
    assert ("text" in landed) is any(b"Card text." in data for data in stored.values())

    reply = cards.redeem(ref)

    assert reply["files"][0]["outcome"] == "replayed" and _vault_files(vault) == stored, reply
    assert all(name in reply["next_action"] for name in missing) if missing else "next_action" not in reply, reply
    assert reply["redeemed"] == {"ref": ref, "state": state}
    assert (_kept_row(vault, ref)["arguments"] is not None) is (state == "kept")
    assert len(_pinned_files(vault)) == (1 if state == "kept" else 0)


_FIGURES = {"title": "Tide note", "source_type": "research-report",
            "files": [{"download_url": "https://files.example/a", "file_id": "file-a"}]}
_TIDES = {"title": "Tide note", "source_type": "app-note", "content": "High water at the pier is at noon.\n"}


@pytest.mark.usefixtures("duplicate_index", "ready_intake")
@pytest.mark.parametrize(("call", "earlier", "answer", "closes"), [
    pytest.param(_FIGURES, "keep it", "whole", True, id="file-whole-answer"),
    pytest.param(_FIGURES, "another reason", "whole", False, id="file-names-its-reason"),
    pytest.param(_FIGURES, "another reason", "shortened", False, id="file-shortened"),
    pytest.param(_FIGURES, "another reason", "from-the-index", False, id="file-from-the-index"),
    pytest.param(_FIGURES, None, "shortened", True, id="new-file-shortened"),
    pytest.param(_TIDES, None, "shortened", True, id="new-text-shortened"),
    pytest.param(_TIDES, "keep it", "whole", True, id="text-whole-answer"),
    pytest.param(_TIDES, "another reason", "shortened", False, id="text-shortened"),
    pytest.param(_TIDES, "another reason", "from-the-index", False, id="text-from-the-index"),
])
def test_a_queued_answer_that_cannot_name_what_was_left_out_keeps_the_row_of_the_same_save(
    vault: Path, source_schema, tmp_path: Path, managers, monkeypatch, call: dict, earlier: str | None, answer: str,
    closes: bool,
) -> None:
    """Defect: the short answer of a queued save named nothing as left out, so it closed the row of the same save."""
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    monkeypatch.setattr(write_intake, "_ATTACHMENT_RECEIPT_SQL_SECONDS", 5.0)
    monkeypatch.setattr(write_intake, "_ATTACHMENT_PREPARATION_SQL_SECONDS", 5.0)
    caller, retry = _remote_owner(tmp_path, monkeypatch)
    _fetch_figures(monkeypatch, tmp_path)
    # Hold the drainer until the earlier copy is stored: a text that is there already never meets a busy writer.
    allow_apply, real_claim = threading.Event(), write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: real_claim(root) if allow_apply.is_set() else 0.05)
    if answer == "shortened":
        monkeypatch.setattr(write_intake, "_OUTCOME_LIMIT_BYTES", 64)

    def send() -> dict:
        return _send(_command("capture_source"), vault, {**call, "why_captured": "keep it"},
                     principal=caller, scope=retry, injected=(source_schema,))

    with _Hold(managers[1], vault), pytest.raises(OpError) as busy:
        send()
    ref = busy.value.kept["ref"]
    write_intake.start(vault)
    try:
        with write_intake.receipt_delivery(managed_receipts=True, source_mode="accept"):
            with _Hold(managers[1], vault):
                queued = send()["queued_write"]["ref"]
            if earlier is not None:
                with library_scope():
                    commands.op_capture_source(vault, source_schema, **call, why_captured=earlier)
            allow_apply.set()
            state = "applied" if closes else "failed"
            settled = _wait_for_state(vault, queued, state)
            if not closes:
                assert settled["error"]["code"] == write_intake.INCOMPLETE_SAVE
                assert settled["arguments"] and _open(vault, ref)
            if answer == "from-the-index":
                monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda *_args, **_kwargs: False)

            reply = send()
    finally:
        write_intake.stop(vault)

    status = "committed" if closes else "failed"
    assert reply["queued_write"] == {"ref": queued, "state": state, "status": status}, reply
    assert _open(vault, ref) is not closes, reply


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
@pytest.mark.parametrize("text", ["Card text.", None], ids=["with-a-text", "whole"])
def test_a_kept_import_closes_only_when_its_page_holds_the_text(
    vault: Path, cards: _Cards, text: str | None, monkeypatch,
) -> None:
    """Defect: a file that its import ID finds dropped the transcription without a word."""
    monkeypatch.setattr(source_imports, "issuer_key", lambda value: hashlib.sha256(value.encode()).hexdigest())
    cards.sent["options"] = {"import_identity": "photo-1"}
    cards.land(1)
    ref = cards.keep(1, text=text)

    reply = cards.redeem(ref)

    assert reply["redeemed"] == {"ref": ref, "state": "kept" if text else "applied"}, reply
    assert ("transcription" in reply.get("next_action", "")) is bool(text), reply
    assert _open(vault, ref) is bool(text) and len(_pinned_files(vault)) == (1 if text else 0)


@pytest.mark.parametrize("cards", ["save_source"], indirect=True)
def test_a_source_file_saved_again_names_each_field_that_its_page_does_not_hold(cards: _Cards) -> None:
    """Defect: a Source file that was there already dropped the call's reason, tags and link record without a word."""
    post = {"provider": "example", "provider_id": "tide-1", "url": "https://example.com/tide",
            "description": "High water at noon."}
    given = {"url": "https://example.com/tide", "tags": ["Tide Table"], "projects": ["harbour"],
             "document_form": "field-log", "sensitivity": ["health"], "options": {"link": post}}
    cards.sent.update(given)
    cards.land(1)

    assert "fields_not_applied" not in cards.land(1)["files"][0]

    cards.sent.update({
        "title": "Another card", "source_kind": "field-notebook", "why": "another reason",
        "url": "https://example.com/pier",
        "tags": ["Pier"], "projects": ["pier"], "document_form": "abstract", "sensitivity": [],
        "options": {"link": {**post, "url": "https://example.com/pier", "description": "Low water at six."},
                    "custody_only": True},
    })
    reply = cards.land(1)
    fields = [row["field"] for row in reply["files"][0]["fields_not_applied"]]
    assert fields == ["title", "source_kind", "url", "tags", "why_captured", "projects", "sensitivity",
                      "document_form", "custody_only", "link"]
    assert all(field in reply["next_action"] for field in fields)


@pytest.mark.usefixtures("duplicate_index")
def test_a_text_saved_again_compares_its_link_as_the_page_holds_it(vault: Path, source_schema) -> None:
    """Defect: a link sent with outer spaces was reported as not saved, although the page holds it as it was sent."""
    sent = {"title": "Tide note", "source_type": "app-note", "content": "High water at the pier is at noon.\n",
            "url": " https://example.com/tide "}
    with library_scope():
        commands.op_capture_source(vault, source_schema, **sent)
        again = commands.op_capture_source(vault, source_schema, **sent)
        other = commands.op_capture_source(vault, source_schema, **{**sent, "url": "https://example.com/pier"})

    assert again["capture_outcome"] == "reused" and again["fields_not_applied"] == []
    assert [row["field"] for row in other["fields_not_applied"]] == ["url"]


@pytest.mark.parametrize("cards", ["save_evidence"], indirect=True)
@pytest.mark.parametrize("text", ["Card text.", "Other text."], ids=["same-text", "other-text"])
def test_a_transcription_names_its_file_by_the_bytes_when_a_save_replaces_a_kept_one(
    vault: Path, cards: _Cards, text: str,
) -> None:
    """Defect: the id of the new upload in the transcription made the same save look like another one."""
    ref = cards.keep(1, text="Card text.")

    cards.land(1, text=text)

    assert _open(vault, ref) is (text != "Card text.")


@_BOTH_LANES
@pytest.mark.parametrize(("landed", "listed"), [
    ({}, True), ({"text": "Card text."}, True), ({"text": "Card text.", "note": "The card of the spring visit."}, False),
], ids=["bytes-alone", "without-its-note", "whole"])
def test_a_later_save_of_the_same_bytes_replaces_a_kept_file_only_with_its_words(
    vault: Path, cards: _Cards, landed: dict[str, str], listed: bool,
) -> None:
    """Defect: the same bytes alone closed a refused file save, so its transcription and its reason stood nowhere."""
    ref = cards.keep(1, text="Card text.", note="The card of the spring visit.")

    cards.land(1, **landed)

    assert _open(vault, ref) is listed and len(_pinned_files(vault)) == int(listed)


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("crash", [False, True], ids=["live", "signed-receipt-only"])
def test_a_partial_redeem_keeps_the_original_input_and_pins(vault: Path, managers, monkeypatch, crash: bool) -> None:
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    with _local_session("session-a"):
        files = [
            held_uploads.hold(vault, io.BytesIO(_PHOTO + bytes([index])), lane="evidence",
                              filename=f"card-{index}.png", content_type="image/png",
                              max_bytes=1024 * 1024)["file"]
            for index in range(2)
        ]
        sent = {"scope": "Clinic", "category": "Appointments", "files": files}
        with _Hold(holder, vault), pytest.raises(OpError) as busy:
            _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)
    ref = busy.value.kept["ref"]
    before = _kept_row(vault, ref)
    pinned = _pinned_files(vault)
    assert len(pinned) == 2
    reuse = evidence_reuse.reuse

    def refuse_second_file(*args, **kwargs):
        if kwargs["filename"] == "card-1.png":
            raise client_artifacts.SafeFetchError("INVALID_FILE", "the second file was refused")
        return reuse(*args, **kwargs)

    if crash:
        _redeem_and_die(vault, "partial_receipt_written", ref, {})
        assert write_intake_sweep.sweep(vault) == 1
        assert write_intake.read(vault, ref)["queued_write"]["committed"] is None
        assert any(path.read_bytes() == _PHOTO + b"\x00" for path in vault.rglob("*.png"))
    else:
        monkeypatch.setattr(evidence_reuse, "reuse", refuse_second_file)
        result = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)
        assert result["unapplied"] == {"count": 1, "positions": [1]}
        assert result["redeemed"] == {"ref": ref, "state": "failed"}
        stored = result["files"][0]["stored_path"]
        assert (vault / stored).read_bytes() == _PHOTO + b"\x00"

    after = _kept_row(vault, ref)
    assert after["state"] == "failed"
    assert after["arguments"] == before["arguments"] and _pinned_files(vault) == pinned


@pytest.mark.usefixtures("ready_intake")
def test_a_kept_zip_sent_as_members_is_redeemed_as_members(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: the redeem refused the kept zip: only a held upload may be kept as members."""
    _writer, holder = managers
    export = io.BytesIO()
    with zipfile.ZipFile(export, "w") as archive:
        archive.writestr("samples/one.json", '{"day": 1}')
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    with _local_session("session-a"):
        handle = held_uploads.hold(
            vault, io.BytesIO(export.getvalue()), lane="evidence", filename="export.zip",
            content_type="application/zip", max_bytes=1024 * 1024,
        )["file"]
        sent = {
            "scope": "Clinic", "category": "Appointments", "files": [handle], "archive": "members",
        }
        with _Hold(holder, vault), pytest.raises(OpError) as busy:
            _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)

    redeem = {"ref": busy.value.kept["ref"], "action": "redeem-save"}
    saved = _send(_command("triage_memory"), vault, redeem, principal=_OWNER)

    assert saved["files"][0]["state"] == "stored", saved
    assert _pinned_files(vault) == []


@pytest.mark.parametrize(("form", "pins_available"), [("leaf", True), ("wire", True), ("leaf", False)])
@pytest.mark.usefixtures("duplicate_index", "ready_intake")
def test_a_capture_busy_after_some_files_reports_the_landed_files_and_the_rest(
    vault: Path, managers, monkeypatch, form, pins_available
) -> None:
    """Defect: a busy capture that stored some files kept nothing, and a resend of their spent
    handles failed; the reply also omitted the saved and reused files."""
    found = evidence_reuse.reuse
    third = hashlib.sha256(_PHOTO + bytes([2])).hexdigest()

    def store_busy_at_the_third_file(*args, **kwargs):
        if kwargs["sha256"] == third:
            raise OpError("COLLECTION_STORE_BUSY", "collection store handoff is in progress",
                          details={"status": "retryable", "committed": False})
        return found(*args, **kwargs)

    def unavailable(*_args, **_kwargs):
        raise OSError("the pin store is unavailable")

    files = []
    with _local_session("session-a"):
        existing = held_uploads.hold(
            vault, io.BytesIO(_PHOTO + bytes([0])), lane="evidence",
            filename="card-0.png", content_type="image/png", max_bytes=1024 * 1024,
        )["file"]
        first = _send(_command("preserve_artifacts"), vault, {
            "scope": "Clinic", "category": "Appointments", "files": [existing],
        }, principal=_OWNER)["files"][0]
        assert first["state"] == "stored", first
        monkeypatch.setattr(evidence_reuse, "reuse", store_busy_at_the_third_file)
        for number in range(3):
            files.append(held_uploads.hold(
                vault, io.BytesIO(_PHOTO + bytes([number])), lane="evidence",
                filename=f"card-{number}.png", content_type="image/png", max_bytes=1024 * 1024,
            )["file"])
        transcriptions = [{"file_id": file["file_id"], "text": f"Card {number}"}
                          for number, file in enumerate(files)]
        sent = {"scope": "Clinic", "category": "Appointments", "files": files,
                "transcriptions": transcriptions}
        wire = {key: value for key, value in sent.items() if key != "transcriptions"}
        wire["options"] = {"transcriptions": transcriptions}
        stored_form = (write_intake_kept.wire_call("save_evidence", "preserve_artifacts", wire)
                       if form == "wire" else nullcontext())
        with monkeypatch.context() as pin_store:
            if not pins_available:
                pin_store.setattr(write_intake_pins, "_place", unavailable)
            with stored_form, pytest.raises(OpError) as busy:
                _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)
    reply = agent_refusal.reply(
        cli_ops.public_refusal(busy.value), busy.value, command="preserve_artifacts", called=sent,
        parameters=(), write=True, full=False, envelope={},
    )["error"]
    assert reply["message"].startswith("Partly saved: 2 of 3 files are saved.")
    assert reply["diagnostics"]["files_saved"] == 2
    assert "retry" not in reply

    monkeypatch.setattr(evidence_reuse, "reuse", found)
    if not pins_available:
        assert busy.value.kept == "unavailable"
        assert "The other files were not kept. Send only those files again." in reply["message"]
        with _local_session("session-a"):
            saved = _send(_command("preserve_artifacts"), vault, {
                **sent, "files": [files[2]], "transcriptions": [transcriptions[2]],
            }, principal=_OWNER)
        assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO + bytes([2])
        return

    ref = busy.value.kept["ref"]
    assert "The other files are kept: " in reply["message"] and ref not in reply["message"]
    retained = json.loads(_kept_row(vault, ref)["arguments"])
    transcription_fields = retained["options"] if form == "wire" else retained
    assert transcription_fields["transcriptions"] == [transcriptions[2]]
    redeem = {"ref": ref, "action": "redeem-save"}
    saved = _send(_command("triage_memory"), vault, redeem, principal=_OWNER)

    assert [file["state"] for file in saved["files"]] == ["stored"]
    assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO + bytes([2])
    assert [(vault / file["path"]).read_bytes() for file in saved["saved_before"]] == [
        _PHOTO + bytes([0]), _PHOTO + bytes([1]),
    ]
    assert saved["saved_before"][0]["path"] == first["stored_path"]


def _after_the_grace(monkeypatch) -> None:
    later = time.time() + write_intake_kept.GRACE_SECONDS + 1
    monkeypatch.setattr(write_intake_kept, "_now", lambda: later)


def test_link_expiry_preserves_data_fields_in_a_kept_record(vault: Path, monkeypatch) -> None:
    """Records can store a field called download_url without giving it attachment expiry."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    details = {"download_url": "https://links.invalid/reference", "file_id": "catalogue-entry"}
    sent = {"collection": LEDGER_COLLECTION_PATH, "item": ledger_item(details=details),
            "why": "Record this edition", "options": {"colour": "green"}}
    ref = _mcp_call(mcp, "add_record", sent)["error"]["kept"]["ref"]

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)

    assert json.loads(_kept_row(vault, ref)["arguments"])["item"]["details"] == details
    result = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))
    assert result["redeemed"]["state"] == "applied"
    rows = _mcp_call(mcp, "query_records", {"collection": LEDGER_COLLECTION_PATH})["rows"]
    assert rows[0]["details"] == details


def test_a_wire_attachment_expires_without_changing_the_other_wire_options(vault: Path, monkeypatch) -> None:
    """An early typed refusal can retain options that happen to look like file handles."""
    mcp = _mcp(monkeypatch)
    link = {"file_id": "attachment", "file_name": "reference.txt",
            "download_url": "https://files.invalid/original.txt"}
    options = {"extra": {"file_id": "option", "download_url": "https://links.invalid/reference"}}
    with_refusal = _mcp_call(mcp, "save_source", {
        "title": "Field transcript", "source_kind": "session", "content": 17,
        "files": [link], "options": options,
    })
    ref = with_refusal["error"]["kept"]["ref"]

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)

    retained = json.loads(_kept_row(vault, ref)["arguments"])
    assert retained["files"] == [{"file_id": "attachment", "file_name": "reference.txt"}]
    assert retained["options"] == options


def test_a_kept_link_never_fetched_goes_at_the_grace_end_and_its_redeem_asks_for_the_file(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: a kept row held a signed link for good, and its redeem fetched it long after the
    link had expired."""
    link = {"file_id": "att-1", "download_url": "https://files.invalid/card.png?signature=s1",
            "file_name": "card.png"}
    # Refused before anything is fetched: the archive form is not one the call takes.
    sent = {"scope": "Clinic", "category": "Appointments", "files": [link], "archive": "tar"}
    with pytest.raises(OpError) as refused:
        _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)
    ref = refused.value.kept["ref"]
    write_intake_sweep.sweep(vault)
    assert "files.invalid" in _kept_row(vault, ref)["arguments"]

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)
    redeem = {"ref": ref, "action": "redeem-save", "overrides": {"archive": None}}
    with pytest.raises(OpError) as asked:
        _send(_command("triage_memory"), vault, redeem, principal=_OWNER)

    assert "files.invalid" not in _kept_row(vault, ref)["arguments"]
    assert asked.value.code == "KEPT_FILE_LINK_DROPPED"
    assert "card.png" in asked.value.message
    assert _kept_row(vault, ref)["state"] == "kept"


def test_a_refused_redeem_leaves_no_new_link_that_it_sent_on_the_row(vault: Path, managers, monkeypatch) -> None:
    """Defect: a redeem that sent a new signed link, as a dropped link asks, and was refused again left that link on
    the row past the grace end, and a later redeem that the row offered fetched it after it had expired."""
    link = {"file_id": "att-1", "download_url": "https://files.invalid/card.png?signature=s1",
            "file_name": "card.png"}
    # Refused before anything is fetched: the archive form is not one the call takes, and the redeem keeps it.
    sent = {"scope": "Clinic", "category": "Appointments", "files": [link], "archive": "tar"}
    with pytest.raises(OpError) as refused:
        _send(_command("preserve_artifacts"), vault, sent, principal=_OWNER)
    ref = refused.value.kept["ref"]
    fresh = {**link, "download_url": "https://files.invalid/card.png?signature=s2"}
    redeem = {"ref": ref, "action": "redeem-save", "overrides": {"files": [fresh]}}
    with pytest.raises(OpError):
        _send(_command("triage_memory"), vault, redeem, principal=_OWNER)

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        stored = conn.execute("SELECT * FROM intake").fetchall()
    assert [value for row in stored for value in row if "signature=s2" in str(value)] == []
    assert _kept_row(vault, ref)["state"] == "kept"


def test_a_kept_file_that_was_staged_stays_pinned_past_the_grace_end(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: the grace-end drop would take a staged file's handle with the links."""
    _writer, holder = managers
    with _local_session("session-a"):
        ref = _kept_evidence_save(vault, holder, monkeypatch, _held_photo(vault)["file"])
    before = _kept_row(vault, ref)["arguments"]

    _after_the_grace(monkeypatch)
    write_intake_sweep.sweep(vault)

    assert _kept_row(vault, ref)["arguments"] == before
    assert len(_pinned_files(vault)) == 1


@pytest.mark.usefixtures("duplicate_index", "ready_intake")
def test_a_source_capture_that_loses_its_store_after_the_first_file_keeps_the_rest(
    vault: Path, source_schema, managers, monkeypatch
) -> None:
    """Defect: a three-file Source save that stored its first file and then lost the store lock answered only
    that its outcome was uncertain: it named no file it left out and kept nothing for a redeem."""
    found = client_artifacts._earlier_source  # noqa: SLF001
    first = hashlib.sha256(_PHOTO + bytes([0])).hexdigest()

    def store_lock_lost_after_the_first_file(vault_root, sha256, **kwargs):
        if sha256 != first:
            raise sqlite3.OperationalError("database is locked")
        return found(vault_root, sha256, **kwargs)

    files = []
    with _local_session("session-a"):
        for number in range(3):
            files.append(held_uploads.hold(
                vault, io.BytesIO(_PHOTO + bytes([number])), lane="source",
                filename=f"card-{number}.png", content_type="image/png", max_bytes=1024 * 1024,
            )["file"])
        sent = {"title": "Cards", "files": files, "source_kind": "app-note"}
        monkeypatch.setattr(client_artifacts, "_earlier_source", store_lock_lost_after_the_first_file)
        with pytest.raises(OpError) as lost:
            _send(_command("capture_source"), vault, sent, principal=_OWNER, injected=(source_schema,))
        monkeypatch.setattr(client_artifacts, "_earlier_source", found)
        reply = agent_refusal.reply(
            cli_ops.public_refusal(lost.value), lost.value, command="capture_source", called=sent,
            parameters=(), write=True, full=False, envelope={},
        )["error"]
        assert reply["message"].startswith("Partly saved: 1 of 3 files are saved.")
        ref = lost.value.kept["ref"]
        saved = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"},
                      principal=_OWNER)

    assert [file["outcome"] for file in saved["files"]] == ["stored", "stored"], saved
    assert [(vault / file["stored_path"]).read_bytes() for file in saved["files"]] == [
        _PHOTO + bytes([1]), _PHOTO + bytes([2])]
    assert [(vault / file["stored_path"]).read_bytes() for file in saved["saved_before"]] == [_PHOTO + bytes([0])]


@pytest.mark.usefixtures("ready_intake")
def test_sending_an_expired_hold_that_a_queued_save_keeps_names_that_save(
    vault: Path, managers, monkeypatch
) -> None:
    """Defect: the refusal of a held upload whose file a queued save keeps said only that no hold could be
    redeemed, so the agent sent the file again instead of reading the save that held it."""
    _writer, holder = managers
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        ref = _kept_evidence_save(vault, holder, monkeypatch, handle)
        later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
        monkeypatch.setattr(held_uploads, "_now", lambda: later)
        (kept,) = _evidence(vault, handle)["files"]
        # Once the save lands, nothing keeps the file, and the refusal is the plain one again.
        _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"}, principal=_OWNER)
        # A different call, so the first answer is not replayed for it.
        (landed,) = _send(_command("preserve_artifacts"), vault, {
            "scope": "Clinic", "category": "Letters", "files": [handle]}, principal=_OWNER)["files"]

    assert kept["code"] == "HELD_UPLOAD_KEPT", kept
    assert ref in kept["reason"] and "read_page" in kept["reason"]
    assert landed["code"] == "HELD_UPLOAD_UNAVAILABLE", landed
