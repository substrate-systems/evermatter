"""A complete one-request upload can outlast the busy store that refused its save."""

import asyncio
import contextvars
import errno
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
import test_vault_store_served as served
from test_agent_upload_handoff import upload_env  # noqa: F401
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
    held_uploads,
    schema,
    server_transfer,
    upload_handoff,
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


@pytest.mark.parametrize("case", ["fault", "timer", "limit", "expiry", "logout", "nonowner", "rollback"])
def test_busy_arrival_custody(upload_env, monkeypatch, case):  # noqa: F811
    root, who, authority, bearer, _ = upload_env
    if case == "nonowner":
        who = replace(who, remote_owner=False)
        upload_env = (root, who, *upload_env[2:])
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    attempted = []
    now = time.time()
    if case == "rollback":
        monkeypatch.setattr(held_uploads, "_now", lambda: now)
        monkeypatch.setattr(upload_handoff, "_now", lambda: now)
        monkeypatch.setattr(held_uploads, "_linked", lambda *_: False)

    def no_room(*args, **kwargs):
        nonlocal now
        if case == "rollback":
            now += 10
        attempted.append(True)
        raise OSError("no space for a session")

    if case == "fault":
        monkeypatch.setattr(upload_sessions, "_write_record", no_room)
    if case in ("timer", "rollback"):
        monkeypatch.setattr(upload_sessions, "_schedule_reattempt", no_room)
        # Lose the final status write as well. The pre-publication fallback must stand alone.
        monkeypatch.setattr(server_transfer, "_record_send_outcome", lambda *args: None)
    if case == "limit":
        monkeypatch.setattr(upload_sessions, "MAX_ARRIVALS_PER_BINDING", 0)
        # A stop during admission must also leave the original hold discoverable.
        monkeypatch.setattr(server_transfer, "_record_send_outcome", lambda *args: None)

    def busy(*args, **kwargs):
        nonlocal now
        if case == "rollback":
            now += held_uploads.HOLD_TTL_SECONDS - 1
        raise OpError("COLLECTION_STORE_BUSY", "the store is busy", details={"committed": False})

    issue = _issue(upload_env)
    try:
        with monkeypatch.context() as refusal:
            refusal.setattr(server_transfer, "_arrival_invoke", busy)
            sent = _send(upload_env, _ticket(issue), b"sample")
        if case in ("fault", "timer", "limit", "nonowner", "rollback"):
            assert case in ("limit", "nonowner") or attempted
            assert sent.status_code == 202 and "held for now" in sent.json()["outcome"], sent.text
            status = _status(upload_env, issue["diagnostics"]["status"])
            assert status["state"] == "held" and "save_source" in status["next"]
            with principal.request_scope(who):
                assert held_uploads.live(root, status["file"]["download_url"])
            assert not upload_sessions.startup_sweep(root)
            return
        name = _waiting(upload_env, issue, sent)
        pending, = upload_sessions.startup_sweep(root)
        if case == "expiry":
            # A second busy answer must not leave the hold that the retry created behind.
            with monkeypatch.context() as refusal:
                refusal.setattr(server_transfer, "_arrival_invoke", busy)
                server_transfer.resume_upload_sessions(root)
                with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                    _waiting(upload_env, issue, sent)
            monkeypatch.setattr(upload_sessions, "_now", lambda: pending.expires + 1)
            upload_sessions.sweep(root)
            assert _status(upload_env, name)["code"] == "UPLOAD_SESSION_EXPIRED"
        else:
            assert asyncio.run(authority.revoke_bearer(bearer, reason="ended"))
            server_transfer.resume_upload_sessions(root)
            _drain(root, pending)
            assert _status(upload_env, name)["code"] == "UPLOAD_HANDOFF_UNAVAILABLE"
        # The terminal record is visible before the worker releases its payload and lock.
        with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
            assert not pending.part.exists()
            assert not list(held_uploads._store(root).glob("*.bin"))
    finally:
        _stop(root)


def _park(env, monkeypatch):
    def busy(*args, **kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "the store is busy", details={"committed": False})

    issue = _issue(env)
    with monkeypatch.context() as first:
        first.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
        first.setattr(server_transfer, "_arrival_invoke", busy)
        name = _waiting(env, issue, _send(env, _ticket(issue), b"sample"))
    pending, = upload_sessions.startup_sweep(env[0])
    upload_sessions._forget(pending.id)
    return name, pending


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


def test_unknown_arrival_is_not_saved_again_on_restart(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    name, pending = _park(upload_env, monkeypatch)
    calls = []

    def uncertain(*args, **kwargs):
        calls.append(True)
        raise OpError("MUTATION_OUTCOME_UNKNOWN", "unknown", details={"committed": None})

    monkeypatch.setattr(server_transfer, "_arrival_invoke", uncertain)
    try:
        with monkeypatch.context() as stop:
            # The status landed, but the worker stopped before publishing its session receipt.
            stop.setattr(upload_sessions, "_finish", lambda *args: None)
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                assert _status(upload_env, name)["state"] == "unknown"
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        _drain(root)
        assert len(calls) == 1
        assert _status(upload_env, name)["state"] == "unknown"
        with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
            assert pending.part.read_bytes() == b"sample"
        later = time.time() + upload_sessions.TTL_SECONDS + 1
        monkeypatch.setattr(upload_sessions, "_now", lambda: later)
        upload_sessions.sweep(root)
        assert not pending.part.exists()
    finally:
        _stop(root)


@pytest.mark.parametrize("when", ["arrival", "retry"])
@pytest.mark.parametrize("loss", ["expiry", "space"])
def test_busy_save_survives_lost_hold(upload_env, monkeypatch, when, loss):  # noqa: F811
    root = upload_env[0]
    lost = []

    def full(*args):
        raise OSError(errno.ENOSPC, "no room for hold metadata")

    def busy(command, injected, arguments, **options):
        claimed = held_uploads.redeem(root, arguments["files"][0]["download_url"], lane="source")
        with monkeypatch.context() as fault:
            if loss == "expiry":
                fault.setattr(held_uploads, "_now", lambda: claimed.record["expires"] + 1)
            else:
                fault.setattr(held_uploads, "_write_record", full)
            lost.append(not held_uploads.restore(root, claimed))
        raise OpError("COLLECTION_STORE_BUSY", "busy after staging", details={"committed": False})

    try:
        if when == "retry":
            name, pending = _park(upload_env, monkeypatch)
        with monkeypatch.context() as refusal:
            refusal.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
            refusal.setattr(server_transfer, "_arrival_invoke", busy)
            if when == "arrival":
                issue = _issue(upload_env)
                name = _waiting(upload_env, issue, _send(upload_env, _ticket(issue), b"sample"))
                pending, = upload_sessions.startup_sweep(root)
            else:
                server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                assert lost == [True]
                assert _status(upload_env, name)["state"] == "waiting"
                assert pending.part.read_bytes() == b"sample"
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert _status(upload_env, name)["state"] == "saved"
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


@pytest.mark.parametrize("state", ["held", "kept"])
def test_restart_respects_manual_remedy(upload_env, monkeypatch, state):  # noqa: F811
    root, who, *_ = upload_env
    name, pending = _park(upload_env, monkeypatch)
    calls = []

    def refuse(*args, **kwargs):
        raise OpError("INVALID_SOURCE", "refused", details={"committed": False})

    invoke = server_transfer._arrival_invoke

    def count(*args, **kwargs):
        calls.append(True)
        return invoke(*args, **kwargs)

    try:
        with monkeypatch.context() as stop:
            stop.setattr(upload_sessions, "_finish", lambda *args: None)
            if state == "held":
                stop.setattr(server_transfer, "_arrival_invoke", refuse)
            else:
                stop.setattr(client_artifacts, "_earlier_source", refuse)
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                status = _status(upload_env, name)
                assert status["state"] == state, status
        upload_sessions._forget(pending.id)
        monkeypatch.setattr(server_transfer, "_arrival_invoke", count)
        with monkeypatch.context() as unavailable:
            unavailable.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
            unavailable.setattr(held_uploads, "live", lambda *_: None)
            unavailable.setattr(write_intake_pins, "upload_custody", lambda *_: "unknown")
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                assert not calls and pending.part.read_bytes() == b"sample"
        upload_sessions._forget(pending.id)
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        assert not calls
        if state == "held":
            _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
        else:
            with principal.request_scope(who):
                write_intake_redeem.redeem(root, status["kept_as"], None)
        assert _status(upload_env, name)["state"] == "saved"
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


@pytest.mark.parametrize("failure", ["unreadable", "different_session"])
def test_restart_waits_for_readable_status(upload_env, monkeypatch, failure):  # noqa: F811
    root = upload_env[0]
    name, pending = _park(upload_env, monkeypatch)
    read, invoke = Path.read_text, server_transfer._arrival_invoke
    calls = []

    def unreadable(path, *args, **kwargs):
        if path.name == f"{name}.json":
            if failure == "unreadable":
                raise OSError("status read failed")
            record = json.loads(read(path, *args, **kwargs))
            record["arrival_fallback"]["session"] = "source-" + "0" * 32
            return json.dumps(record)
        return read(path, *args, **kwargs)

    def count(*args, **kwargs):
        calls.append(True)
        return invoke(*args, **kwargs)

    monkeypatch.setattr(server_transfer, "_arrival_invoke", count)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.3)
    try:
        with monkeypatch.context() as fault:
            fault.setattr(Path, "read_text", unreadable)
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
                assert not calls
                assert pending.part.is_file()
        _drain(root, pending)
        assert len(calls) == 1
        assert _status(upload_env, name)["state"] == "saved"
    finally:
        _stop(root)


@pytest.mark.parametrize("past_expiry", [-1, 1])
def test_admission_fallback_still_redeems(upload_env, monkeypatch, past_expiry):  # noqa: F811
    root = upload_env[0]
    now = time.time()
    original = upload_sessions._open_sessions

    def delayed(*args, **kwargs):
        nonlocal now
        now += held_uploads.HOLD_TTL_SECONDS + past_expiry
        return original(*args, **kwargs)

    def busy(*args, **kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "busy", details={"committed": False})

    issue = _issue(upload_env)
    monkeypatch.setattr(held_uploads, "_now", lambda: now)
    monkeypatch.setattr(upload_handoff, "_now", lambda: now)
    monkeypatch.setattr(upload_sessions, "_open_sessions", delayed)
    monkeypatch.setattr(upload_sessions, "MAX_ARRIVALS_PER_BINDING", 0)
    monkeypatch.setattr(server_transfer, "_arrival_invoke", busy)
    sent = _send(upload_env, _ticket(issue), b"sample")
    assert sent.status_code == 202
    status = _status(upload_env, issue["diagnostics"]["status"])
    assert status["state"] == "held" and status["file"] == sent.json()["diagnostics"]["file"]
    # Even a hold still alive by one second needs a new window for the sender.
    now += 2
    _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
    assert len(_stored(root, b"sample")) == 1


@pytest.mark.parametrize("stop", [False, True])
def test_service_name_precedes_save(upload_env, monkeypatch, stop):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    invoke = server_transfer._arrival_invoke
    parts = upload_sessions._store(root, delegated=True)
    witnessed = []

    def observe(*args, **kwargs):
        payload, = held_uploads._store(root).glob("*.bin")
        witnessed.extend(part for part in parts.glob("*.part") if part.samefile(payload))
        if stop:
            raise OpError("COLLECTION_STORE_BUSY", "busy", details={"committed": False})
        return invoke(*args, **kwargs)

    def interrupted(*args, **kwargs):
        raise OSError("stopped before writing the wait")

    monkeypatch.setattr(server_transfer, "_arrival_invoke", observe)
    if stop:
        monkeypatch.setattr(upload_handoff, "prepare_arrival", interrupted)
        monkeypatch.setattr(server_transfer, "_record_send_outcome", lambda *args: None)
    sent = _send(upload_env, _ticket(issue), b"sample")
    assert len(witnessed) == 1
    if stop:
        assert _status(upload_env, issue["diagnostics"]["status"])["state"] == "arriving"
        assert witnessed[0].read_bytes() == b"sample"
        later = time.time() + upload_sessions.TTL_SECONDS + 1
        monkeypatch.setattr(upload_sessions, "_now", lambda: later)
        upload_sessions.sweep(root)
    else:
        assert sent.status_code == 201
    assert not witnessed[0].exists()
