"""A complete one-request upload can outlast the busy store that refused its save."""

import asyncio
import contextvars
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor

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
    held_uploads,
    schema,
    server_transfer,
    upload_sessions,
    write_intake,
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


def _drain(root):
    deadline = time.monotonic() + 60
    while upload_sessions.open_commit_count(root):
        assert time.monotonic() < deadline, "the service did not finish the save on its own"
        time.sleep(0.05)


def _stop(root):
    for pending in upload_sessions.startup_sweep(root):
        upload_sessions._forget(pending.id)
    write_intake.stop(root)


class TestServedUploads:
    vault = staticmethod(served.vault)

    @pytest.mark.parametrize("case", ["five", "restart", "repeat", "evidence"])
    def test_busy_store_saves_without_another_request(self, stored, upload_env, monkeypatch, case):  # noqa: F811
        worker_writes(monkeypatch)
        monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
        restart = case == "restart"
        monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600 if restart else 0.8)
        count = {"repeat": 2, "evidence": 1}.get(case, 5)
        payloads = [b"\x89PNG\r\n\x1a\n sample " + bytes([0 if case == "repeat" else n]) for n in range(count)]
        before = len(store_rows(stored, "SELECT path FROM store_pages WHERE path LIKE '%/Sources/%'"))
        with store_thread(stored):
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


@pytest.mark.parametrize("case", ["fault", "timer", "limit", "expiry", "logout"])
def test_busy_arrival_custody(upload_env, monkeypatch, case):  # noqa: F811
    root, who, authority, bearer, _ = upload_env
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    attempted = []

    def no_room(*args, **kwargs):
        attempted.append(True)
        raise OSError("no space for a session")

    if case == "fault":
        monkeypatch.setattr(upload_sessions, "_write_record", no_room)
    if case == "timer":
        monkeypatch.setattr(upload_sessions, "_schedule_reattempt", no_room)
        # Lose the final status write as well. The pre-publication fallback must stand alone.
        monkeypatch.setattr(server_transfer, "_record_send_outcome", lambda *args: None)
    if case == "limit":
        monkeypatch.setattr(upload_sessions, "MAX_ARRIVALS_PER_BINDING", 0)

    def busy(*args, **kwargs):
        raise OpError("COLLECTION_STORE_BUSY", "the store is busy", details={"committed": False})

    issue = _issue(upload_env)
    try:
        with monkeypatch.context() as refusal:
            refusal.setattr(server_transfer, "_arrival_invoke", busy)
            sent = _send(upload_env, _ticket(issue), b"sample")
        if case in ("fault", "timer", "limit"):
            assert case == "limit" or attempted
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
            _drain(root)
            assert _status(upload_env, name)["code"] == "UPLOAD_HANDOFF_UNAVAILABLE"
        # The terminal record is visible before the worker releases its payload and lock.
        with upload_sessions._session_lock(pending.store, pending.id, timeout=10):
            assert not pending.part.exists()
            assert not list(held_uploads._store(root).glob("*.bin"))
    finally:
        _stop(root)
