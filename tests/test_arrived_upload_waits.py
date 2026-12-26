"""A complete one-request upload can outlast the busy store that refused its save."""

import asyncio
import contextvars
import errno
import hashlib
import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
import test_vault_store_served as served
from test_agent_upload_handoff import _replace_leaf, upload_env  # noqa: F401
from test_collection_store_service import Service, _store_thread_held_with_intake_on
from test_one_step_upload import (
    _open_session,
    _released_status,
    _save_evidence,
    _save_source,
    _send,
    _status,
    _stored,
    _ticket,
)
from test_vault_store_served import (
    coordinator_url,  # noqa: F401
    store_rows,
    store_thread,
    stored,  # noqa: F401
    worker_writes,
)

from evermatter import (
    client_artifacts,
    commands,
    held_uploads,
    private_state,
    schema,
    server_transfer,
    upload_sessions,
    write_intake,
    write_intake_kept,
    write_intake_pins,
    write_intake_redeem,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal


def _issue(env, number=0, *, evidence=False):
    upload = {"path": f"/data/sample-{number}.png"}
    if evidence:
        return _save_evidence(env, upload=upload)
    return _save_source(env, schema.load_source_schema(env[0]), upload=upload)


def _waiting(env, issued, response):
    assert response.status_code == 202, response.text
    reply = response.json()
    name = issued["diagnostics"]["status"]
    assert reply["diagnostics"]["status"] == name
    assert reply["diagnostics"]["save"]["state"] == "waiting", reply
    # A previous send in the batch can already be in its next attempt.
    # Sample its parked state while the next worker cannot start.
    store = upload_sessions._store(env[0], delegated=True)
    with upload_sessions._session_lock(store, upload_sessions.arrival_id(name), timeout=10):
        status = _status(env, name)
    assert status["state"] == "waiting", status
    assert status["outcome"] == reply["outcome"]
    assert all(word in reply["outcome"] for word in ("arrived", "not saved yet", "automatically", "until", "UTC"))
    for details in (status, reply["diagnostics"]):
        assert not {"next", "file", "redeem", "kept_as"} & details.keys()
        assert "send the file" not in str(details)
    return name


def _drain(root, pending=None):
    deadline = time.monotonic() + 60
    while upload_sessions.open_commit_count(root):
        assert time.monotonic() < deadline, "the service did not finish the save on its own"
        time.sleep(0.05)
    if pending is not None:
        # A terminal record stops counting before its worker finishes moving the receipt.
        with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
            assert not pending.part.exists()


def _stop(root):
    for pending in upload_sessions.startup_sweep(root):
        upload_sessions._forget(pending.id)
    write_intake.stop(root)


def _redeem_any_kept(root, who):
    with write_intake._store(root, mode="create") as conn:
        refs = [write_intake.ref_for(row[0]) for row in conn.execute(
            "SELECT id FROM intake WHERE state = ?", (write_intake_kept.KEPT,))]
    with principal.request_scope(who):
        for ref in refs:
            write_intake_redeem.redeem(root, ref, None)
    assert not refs
    assert not list(write_intake_pins._store(root).glob("*.bin"))


class TestServedUploads:
    vault = staticmethod(served.vault)

    @pytest.mark.parametrize("case", ["five", "restart", "repeat", "evidence", "protected"])
    def test_busy_store_saves_without_another_request(self, stored, upload_env, monkeypatch, case):  # noqa: F811
        worker_writes(monkeypatch)
        monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
        restart = case == "restart"
        monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600 if restart else 0.8)
        count = {"repeat": 2, "evidence": 1, "protected": 1}.get(case, 5)
        payloads = [b"\x89PNG\r\n\x1a\n sample " + bytes([0 if case == "repeat" else n]) for n in range(count)]
        before = len(store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE '%/Sources/%'"))
        with store_thread(stored):
            if case == "protected":
                issues = [_save_source(upload_env, schema.load_source_schema(stored),
                                       upload={"path": "/data/sample.png"}, raw_protection=True)]
            else:
                issues = [_issue(upload_env, n, evidence=case == "evidence") for n in range(count)]
            try:
                with _store_thread_held_with_intake_on(Service(stored, writer_lease.get_manager()), monkeypatch):
                    with ThreadPoolExecutor(count) as pool:
                        requests = [
                            pool.submit(contextvars.copy_context().run, _send, upload_env, _ticket(issue), data)
                            for issue, data in zip(issues, payloads, strict=True)
                        ]
                    sends = [request.result() for request in requests]
                    names = [_waiting(upload_env, issue, send) for issue, send in zip(issues, sends, strict=True)]
                    assert upload_sessions.open_commit_count(stored) == count
                    if case == "protected":
                        _redeem_any_kept(stored, upload_env[1])
                        pending, = upload_sessions.startup_sweep(stored)
                        server_transfer.resume_upload_sessions(stored)
                        with upload_sessions._session_lock(pending.store, pending.id, timeout=6):
                            assert _status(upload_env, names[0])["state"] == "waiting"
                            _redeem_any_kept(stored, upload_env[1])
                if restart:
                    # Arrivals must leave the entire allowance for open uploads available.
                    for n in range(upload_sessions.MAX_LIVE_PER_BINDING):
                        opened = _open_session(upload_env, _ticket(_issue(upload_env, count + n)), 16)
                        assert opened.status_code == 201, opened.text
                        upload_sessions._forget(opened.headers["Location"].rsplit("/", 1)[1])
                else:
                    _drain(stored)
            finally:
                _stop(stored)
        with store_thread(stored):
            if restart:
                # Only the first process needs to stop before its timer runs. Resumed
                # commits may meet each other at the store and need another attempt.
                monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.8)
                try:
                    server_transfer.resume_upload_sessions(stored)
                    _drain(stored)
                finally:
                    _stop(stored)
            if case == "repeat":
                again = _send(upload_env, _ticket(_issue(upload_env, count)), payloads[0])
                assert again.status_code == 201 and again.json()["diagnostics"]["state"] == "already_stored", again.text
            for name, data in zip(names, payloads, strict=True):
                status = _released_status(upload_env, name)
                assert status["state"] == "saved", status
                digest = hashlib.sha256(data).hexdigest()
                assert status["receipt"]["hash"] == digest
                assert len(store_rows(stored, "SELECT path FROM store_binaries WHERE sha256 = ?", digest)) == 1
            after = len(store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE '%/Sources/%'"))
            assert after - before == (0 if case == "evidence" else len(set(payloads)))


def _busy(*args, **kwargs):
    raise OpError("COLLECTION_STORE_BUSY", "busy after staging", details={"committed": False})


def _park(env, monkeypatch):
    issue = _issue(env)
    with monkeypatch.context() as first:
        first.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
        _replace_leaf(first, "capture_source", _busy)
        name = _waiting(env, issue, _send(env, _ticket(issue), b"sample"))
    pending, = upload_sessions.startup_sweep(env[0])
    upload_sessions._forget(pending.id)
    return name, pending


def _cancel(env, name):
    with principal.request_scope(env[1]):
        return commands.op_transfer_artifact(env[0], operation="cancel", uploads=[name])


@pytest.mark.parametrize("case", ["fault", "lock", "limit", "nonowner", "floor", "collision"])
def test_failed_admission_runs_the_original_save(upload_env, monkeypatch, case):  # noqa: F811
    root, who, *rest = upload_env
    if case == "nonowner":
        upload_env = (root, replace(who, remote_owner=False), *rest)
    store = upload_sessions._store(root, delegated=True)
    issue = _issue(upload_env)
    if case == "limit":
        monkeypatch.setattr(upload_sessions, "MAX_ARRIVALS_PER_BINDING", 0)
    if case == "floor":
        monkeypatch.setattr(upload_sessions, "_open_sessions", lambda *a, **k: (0, 10**20, 0))
    if case == "lock":
        def unavailable(*args, **kwargs):
            raise OSError(errno.ENOSPC, "no room for admission")

        monkeypatch.setattr(upload_sessions, "_session_lock", unavailable)
    if case == "fault":
        original = private_state.write_record

        def no_space(folder, *args, **kwargs):
            if store in folder.parents:
                raise OSError(errno.ENOSPC, "no room")
            return original(folder, *args, **kwargs)

        monkeypatch.setattr(private_state, "write_record", no_space)
    if case == "collision":
        part = store / ("source-" + "0" * 32 + ".part")
        part.write_bytes(b"another owner")
        monkeypatch.setattr(upload_sessions, "arrival_id", lambda _: part.stem)
    try:
        monkeypatch.setattr(client_artifacts, "_earlier_source", _busy)
        sent = _send(upload_env, _ticket(issue), b"sample")
        assert sent.status_code == 202
        assert sent.json()["diagnostics"]["save"]["state"] == "kept", sent.text
        assert _status(upload_env, issue["diagnostics"]["status"])["state"] == "kept"
        assert not upload_sessions.startup_sweep(root)
        assert not list(store.glob("*.json"))
        if case == "collision":
            assert part.read_bytes() == b"another owner"
        else:
            assert not list(store.glob("*.part"))
    finally:
        _stop(root)


@pytest.mark.parametrize("end", ["expiry", "logout", "cancel"])
def test_wait_ends_without_another_save(upload_env, monkeypatch, end):  # noqa: F811
    root, who, authority, bearer, _ = upload_env
    name, pending = _park(upload_env, monkeypatch)
    try:
        if end == "expiry":
            monkeypatch.setattr(upload_sessions, "_now", lambda: pending.expires + 1)
            code = "UPLOAD_SESSION_EXPIRED"
        elif end == "cancel":
            assert _cancel((root, replace(who, session_id="unrelated")), name)["unavailable"] == 1
            assert _cancel(upload_env, name)["cancelled"] == 1
            code = "UPLOAD_CANCELLED"
        else:
            assert asyncio.run(authority.revoke_bearer(bearer, reason="ended"))
            code = "UPLOAD_HANDOFF_UNAVAILABLE"
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert _status(upload_env, name)["code"] == code
        assert not _stored(root, b"sample")
        assert not list(held_uploads._store(root).glob("*.bin"))
    finally:
        _stop(root)


def test_cancel_during_admission_cannot_take_the_private_hold(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    original = upload_sessions._open_sessions
    attempts = []

    def delayed(*args, **kwargs):
        assert "file" not in _status(upload_env, name)
        attempts.append(_cancel(upload_env, name))
        return original(*args, **kwargs)

    monkeypatch.setattr(upload_sessions, "_open_sessions", delayed)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    _replace_leaf(monkeypatch, "capture_source", _busy)
    try:
        _waiting(upload_env, issue, _send(upload_env, _ticket(issue), b"sample"))
        assert attempts and not attempts[0]["cancelled"]
        assert _cancel(upload_env, name)["cancelled"] == 1
        server_transfer.resume_upload_sessions(root)
        assert not upload_sessions.open_commit_count(root)
        assert not list(upload_sessions._store(root, delegated=True).glob("*.part"))
    finally:
        _stop(root)


@pytest.mark.parametrize("code", ["HELD_UPLOAD_QUOTA", "HELD_UPLOAD_NO_SPACE", "ENOSPC"])
def test_arrival_retries_a_refused_hold(upload_env, monkeypatch, code):  # noqa: F811
    root = upload_env[0]
    name, pending = _park(upload_env, monkeypatch)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.1)
    hold = held_uploads.hold_verified_file
    retried = threading.Event()

    def refuse_once(*args, **kwargs):
        def available(*args, **kwargs):
            retried.set()
            return hold(*args, **kwargs)

        monkeypatch.setattr(held_uploads, "hold_verified_file", available)
        if code == "HELD_UPLOAD_QUOTA":
            with monkeypatch.context() as full:
                full.setattr(held_uploads, "HOLD_MAX_COUNT", 0)
                return hold(*args, **kwargs)
        if code == "ENOSPC":
            raise OSError(errno.ENOSPC, "disk full during copy")
        raise held_uploads.HeldUploadError(code, "no room for the hold")

    monkeypatch.setattr(held_uploads, "hold_verified_file", refuse_once)
    try:
        server_transfer.resume_upload_sessions(root)
        assert retried.wait(5), "the worker scheduled only expiry"
        _drain(root, pending)
        assert _status(upload_env, name)["state"] == "saved"
    finally:
        _stop(root)


@pytest.mark.parametrize("when", ["arrival", "retry"])
@pytest.mark.parametrize("loss", ["expiry", "space"])
def test_busy_save_survives_lost_hold(upload_env, monkeypatch, when, loss):  # noqa: F811
    root = upload_env[0]
    restore, lost = held_uploads.restore, []

    def lose(*args, **kwargs):
        def full(*args):
            raise OSError(errno.ENOSPC, "no room for hold metadata")

        with monkeypatch.context() as fault:
            if loss == "expiry":
                fault.setattr(held_uploads, "_now", lambda: time.time() + held_uploads.HOLD_TTL_SECONDS + 1)
            else:
                fault.setattr(held_uploads, "_write_record", full)
            result = restore(*args, **kwargs)
            lost.append(not result)
            return result

    try:
        if when == "retry":
            name, pending = _park(upload_env, monkeypatch)
        with monkeypatch.context() as refusal:
            refusal.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
            refusal.setattr(client_artifacts, "_earlier_source", _busy)
            refusal.setattr(held_uploads, "restore", lose)
            if when == "arrival":
                issue = _issue(upload_env)
                name = _waiting(upload_env, issue, _send(upload_env, _ticket(issue), b"sample"))
                pending, = upload_sessions.startup_sweep(root)
            else:
                server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                assert lost and all(lost)
                assert _status(upload_env, name)["state"] == "waiting"
                assert pending.part.read_bytes() == b"sample"
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert _status(upload_env, name)["state"] == "saved"
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


class _Stop(BaseException):
    """Interrupt the writer without taking any ordinary error fallback."""


@pytest.mark.parametrize("point", [
    "staged", "partial_copy", "linked", "ready", "running", "replay", "waiting", "saved", "unreadable", "held", "kept", "before_pin", "pin", "terminal", "releasing",
])
def test_stop_between_writes(upload_env, monkeypatch, point):  # noqa: F811
    root, who, *_ = upload_env
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    store = upload_sessions._store(root, delegated=True)
    replace_file = os.replace
    invoked = []
    actual = server_transfer._arrival_invoke

    def observe(*args, **kwargs):
        invoked.append(True)
        part, = store.glob("*.part")
        payload, = held_uploads._store(root).glob("*.bin")
        if point != "partial_copy":
            assert part.samefile(payload)
        return actual(*args, **kwargs)

    def cut(source, target, *args, **kwargs):
        path = Path(target)
        if path.parent == store and path.suffix == ".json" and point == "linked":
            raise _Stop
        replace_file(source, target, *args, **kwargs)
        if path.suffix != ".json":
            return
        if path.parent.parent == store and path.parent.name == "opening" and point == "staged":
            raise _Stop
        if path.parent == store:
            record = json.loads(path.read_text())
            if (record["state"], point) in (
                (upload_sessions.VERIFYING, "ready"), (upload_sessions.COMMITTING, "running"),
                (upload_sessions.RETRYABLE, "waiting"), (upload_sessions.COMMITTED, "terminal"),
                (upload_sessions.COMMITTED, "releasing"),
            ):
                raise _Stop
        if path.stem == name:
            status = json.loads(path.read_text())
            if (status["state"] == point or (point == "replay" and status.get("replay"))
                    or (point == "unreadable" and status["state"] == "saved")):
                raise _Stop

    def refuse(*args, **kwargs):
        raise OSError("the save failed")

    def kept(*args, **kwargs):
        raise OpError("INVALID_SOURCE", "refused", details={"committed": False})

    def interrupt_pin(*args, **kwargs):
        raise _Stop

    def incomplete(source, target, *args):
        target.write(source.read(2))
        raise _Stop

    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    monkeypatch.setattr(server_transfer, "_arrival_invoke", observe)
    try:
        with monkeypatch.context() as stop:
            if point == "partial_copy":
                stop.setattr(held_uploads, "_linked", lambda *_: False)
                stop.setattr(shutil, "copyfileobj", incomplete)
            if point == "waiting":
                _replace_leaf(stop, "capture_source", _busy)
            if point in ("held", "releasing"):
                _replace_leaf(stop, "capture_source", refuse)
            if point in ("kept", "pin", "before_pin"):
                stop.setattr(client_artifacts, "_earlier_source", kept)
            if point in ("before_pin", "pin"):
                stop.setattr(write_intake_pins, "place" if point == "before_pin" else "published", interrupt_pin)
            stop.setattr(os, "replace", cut)
            with pytest.raises(_Stop):
                _send(upload_env, _ticket(issue), b"sample")
        before = _status(upload_env, name)
        assert "file" not in before and "kept_as" not in before
        if point == "terminal":
            assert before["state"] == "saved"
        if point == "held":
            session = upload_sessions.arrival_record(root, name)
            reference = held_uploads.HELD_SCHEME + session["target"]["hold_secret"]
            with principal.request_scope(who):
                with pytest.raises(held_uploads.HeldUploadError):
                    held_uploads.redeem(root, reference, lane="source")
                with pytest.raises(held_uploads.HeldUploadError):
                    held_uploads.cancel(root, reference)
        if point == "pin":
            with write_intake._store(root, mode="read") as conn:
                row, = conn.execute("SELECT id FROM intake WHERE state = ?", (write_intake_kept.KEPT,))
            with principal.request_scope(who), pytest.raises(OpError):
                write_intake_redeem.redeem(root, write_intake.ref_for(row[0]), None)
            with pytest.raises(OpError):
                write_intake.dismiss(root, row[0], effect_checked=True)
        for part in store.glob("*.part"):
            upload_sessions._forget(part.stem)
        if point == "unreadable":
            read = Path.read_text

            def unavailable(path, *args, **kwargs):
                if path.stem == name:
                    raise OSError("the proof cannot be read")
                return read(path, *args, **kwargs)

            pending, = upload_sessions.startup_sweep(root)
            with monkeypatch.context() as broken:
                broken.setattr(Path, "read_text", unavailable)
                server_transfer.resume_upload_sessions(root)
                with upload_sessions._session_lock(store, pending.id, timeout=15):
                    assert pending.part.exists() and len(invoked) == 1
                    assert _status(upload_env, name)["state"] == "unknown"
            upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        if point in ("running", "replay"):
            pending, = upload_sessions.startup_sweep(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=15):
                assert _status(upload_env, name)["state"] == "unknown"
                assert pending.part.read_bytes() == b"sample"
            assert len(invoked) == int(point == "replay")
            assert _cancel(upload_env, name)["cancelled"] == 1
            return
        _drain(root)
        # A terminal record stops counting before its handoff and cleanup finish.
        with upload_sessions._session_lock(store, upload_sessions.arrival_id(name), timeout=15):
            assert not list(store.glob("*.part"))
            status = _status(upload_env, name)
        if point in ("held", "before_pin", "releasing"):
            saved = _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
            assert saved["files"][0]["outcome"] == "stored", saved
        if point in ("kept", "pin"):
            assert status["redeem"]["arguments"]["arguments"]["ref"] == status["kept_as"]
            with principal.request_scope(who):
                write_intake_redeem.redeem(root, status["kept_as"], None)
        assert _status(upload_env, name)["state"] == "saved"
        assert len(invoked) == (2 if point == "waiting" else 1)
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


@pytest.mark.parametrize("end", ["expiry", "cancel", "logout", "lost_status", "lost_outcome"])
def test_unknown_checks_only_proof_until_cleanup(upload_env, monkeypatch, end):  # noqa: F811
    root, _, authority, bearer, _ = upload_env
    name, pending = _park(upload_env, monkeypatch)
    calls = []

    def uncertain(*args, **kwargs):
        calls.append(True)
        raise OpError("MUTATION_OUTCOME_UNKNOWN", "unknown", details={"committed": None})

    original = private_state.write_record

    def unavailable(store, stem, record, **kwargs):
        if (end == "lost_status" and stem == name and record.get("state") == "unknown"
                or end == "lost_outcome" and stem == pending.id and record["state"] == upload_sessions.RETRYABLE):
            raise OSError("outcome write failed")
        return original(store, stem, record, **kwargs)

    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    _replace_leaf(monkeypatch, "capture_source", uncertain)
    monkeypatch.setattr(type(writer_lease.get_manager().idempotency), "earlier_attempt_committed", lambda *_: None)
    try:
        with monkeypatch.context() as fault:
            fault.setattr(private_state, "write_record", unavailable)
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=15):
                assert calls
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        with upload_sessions._session_lock(pending.store, pending.id, timeout=15):
            assert calls == [True]
            status = _status(upload_env, name)
            assert status["state"] == "unknown" and "cancel_uploads" in str(status)
            assert pending.part.read_bytes() == b"sample"
            assert upload_sessions._open_sessions(root, time.time(), binding=pending.record["binding"], arrivals=True)[0] == 1
        upload_sessions._forget(pending.id)
        if end == "logout":
            assert asyncio.run(authority.revoke_bearer(bearer, reason="ended"))
        elif end == "expiry":
            monkeypatch.setattr(upload_sessions, "_now", lambda: pending.expires + 1)
        else:
            assert _cancel(upload_env, name)["cancelled"] == 1
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert not list(held_uploads._store(root).glob("*.bin"))
        assert len(calls) == 1
        status = _status(upload_env, name)
        expected = {"expiry": "UPLOAD_SESSION_EXPIRED", "logout": "UPLOAD_HANDOFF_UNAVAILABLE"}
        assert status["state"] == "unknown" and status.get("code") == expected.get(end, "UPLOAD_CANCELLED"), status
        assert "file" not in status and "cancel" not in status
    finally:
        _stop(root)


@pytest.mark.parametrize("linked", [True, False])
def test_immediate_save_file_operations(upload_env, monkeypatch, linked):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    store = upload_sessions._store(root, delegated=True)
    links, removals, renames = [], [], []
    link, unlink, rename = os.link, os.unlink, os.replace

    def watch_link(source, dest, *args, **kwargs):
        if Path(dest).parent == store and Path(dest).suffix == ".part":
            links.append(Path(dest))
            if not linked:
                raise OSError(errno.EXDEV, "separate volumes")
        return link(source, dest, *args, **kwargs)

    def watch_unlink(path, *args, **kwargs):
        if Path(path).parent == store and Path(path).suffix == ".part":
            removals.append(Path(path))
        return unlink(path, *args, **kwargs)

    def watch_rename(source, dest, *args, **kwargs):
        if store in Path(dest).parents and Path(dest).suffix == ".json":
            renames.append(Path(dest).parent.name)
        return rename(source, dest, *args, **kwargs)

    with monkeypatch.context() as watch:
        watch.setattr(os, "link", watch_link)
        watch.setattr(os, "unlink", watch_unlink)
        watch.setattr(os, "replace", watch_rename)
        response = _send(upload_env, _ticket(issue), b"sample")
    assert response.status_code == 201, response.text
    assert len(links) == 1 and links == removals
    assert renames == ["opening", store.name, store.name, store.name, "receipts"]
    assert len(_stored(root, b"sample")) == 1


@pytest.mark.parametrize("state", [upload_sessions.COMMITTING, upload_sessions.COMMITTED])
def test_write_fault_cannot_repeat_an_attempt(upload_env, monkeypatch, state):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    store = upload_sessions._store(root, delegated=True)
    actual, write = server_transfer._arrival_invoke, private_state.write_record
    calls = []

    def observe(*args, **kwargs):
        calls.append(True)
        return actual(*args, **kwargs)

    def fault(directory, name, record, **kwargs):
        if directory == store and record["state"] == state:
            raise OSError(errno.ENOSPC, "no room for the record")
        return write(directory, name, record, **kwargs)

    monkeypatch.setattr(server_transfer, "_arrival_invoke", observe)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    try:
        with monkeypatch.context() as fail:
            fail.setattr(private_state, "write_record", fault)
            sent = _send(upload_env, _ticket(issue), b"sample")
        assert sent.status_code == 202, sent.text
        assert len(calls) == int(state == upload_sessions.COMMITTED)
        pending, = upload_sessions.startup_sweep(root)
        assert pending.part.read_bytes() == b"sample"
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert len(calls) == 1 and len(_stored(root, b"sample")) == 1
        assert _status(upload_env, issue["diagnostics"]["status"])["state"] == "saved"
    finally:
        _stop(root)


def test_stop_after_cancellation_cannot_revive_the_wait(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    name, pending = _park(upload_env, monkeypatch)
    write = upload_sessions._write_record

    def interrupted(store, record):
        write(store, record)
        if record["state"] == upload_sessions.FAILED:
            raise _Stop

    try:
        with monkeypatch.context() as stop, pytest.raises(_Stop):
            stop.setattr(upload_sessions, "_write_record", interrupted)
            _cancel(upload_env, name)
        assert pending.part.exists()
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert _status(upload_env, name)["code"] == "UPLOAD_CANCELLED"
        assert not _stored(root, b"sample")
    finally:
        _stop(root)
