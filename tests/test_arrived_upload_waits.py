"""A complete one-request upload can outlast the busy store that refused its save."""

import asyncio
import contextvars
import errno
import hashlib
import multiprocessing
import os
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
    add,
    client_artifacts,
    commands,
    graph_sync,
    held_uploads,
    media_capacity,
    private_state,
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
    # A previous send in the batch can already be in its next attempt.
    # Sample its parked state while the next worker cannot start.
    store = upload_sessions._store(env[0], delegated=True)
    with upload_sessions._session_lock(store, upload_sessions.arrival_id(name), timeout=10):
        status = _status(env, name)
    assert status["state"] == "waiting", status
    session = upload_sessions.arrival_record(env[0], name)
    assert session["expires"] - session["created"] == 23 * 3600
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
                    if restart:
                        # Restart the upload service without ever releasing the store thread.
                        for session in upload_sessions.startup_sweep(stored):
                            upload_sessions._forget(session.id)
                        monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.8)
                        server_transfer.resume_upload_sessions(stored)
                        for name in names:
                            sid = upload_sessions.arrival_id(name)
                            with upload_sessions._session_lock(upload_sessions._store(stored, delegated=True), sid, timeout=6):
                                assert upload_sessions._running(sid).parked == "COLLECTION_STORE_BUSY"
                                assert _status(upload_env, name)["state"] == "waiting"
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
                _drain(stored)
            finally:
                _stop(stored)
        with store_thread(stored):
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


@pytest.mark.parametrize("case", ["fault", "lock", "limit", "nonowner", "floor"])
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
            if store == folder:
                raise OSError(errno.ENOSPC, "no room")
            return original(folder, *args, **kwargs)

        monkeypatch.setattr(private_state, "write_record", no_space)
    try:
        monkeypatch.setattr(client_artifacts, "_earlier_source", _busy)
        sent = _send(upload_env, _ticket(issue), b"sample")
        assert sent.status_code == 202
        assert sent.json()["diagnostics"]["save"]["state"] == "kept", sent.text
        assert _status(upload_env, issue["diagnostics"]["status"])["state"] == "kept"
        assert not upload_sessions.startup_sweep(root)
        assert not list(store.glob("*.json"))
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
            stranger = (root, replace(who, session_id="unrelated"))
            with upload_sessions._session_lock(pending.store, pending.id):
                assert _cancel(stranger, name) == _cancel(stranger, "upload-" + "0" * 16)
                assert _cancel(stranger, name)["unavailable"] == 1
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


def _crash_send(env, issue, point):
    """Stop the child at a real persistence boundary. The parent owns no child timer or claim."""
    store = upload_sessions._store(env[0], delegated=True)
    write, rename, event, capture = upload_sessions._write_record, os.replace, writer_lease._log_mutation_event, add.add

    unlink, release = os.unlink, media_capacity.release_commit_credit

    def stop():
        os._exit(73)

    def remove(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if point == "unlinked" and Path(path).parent == store and Path(path).suffix == ".part":
            stop()

    def released(root, sid):
        release(root, sid)
        if point == "credit":
            stop()

    def record(folder, data):
        if folder == store and point == "orphan":
            stop()
        write(folder, data)
        if folder == store and (data["state"] == point or point == "remedy" and data.get("remedy")
                                or point == "held" and data["state"] == upload_sessions.COMMITTED):
            stop()

    def move(source, target, *args, **kwargs):
        into_receipts = Path(target).parent == store / "receipts"
        if point == "before_move" and into_receipts:
            stop()
        rename(source, target, *args, **kwargs)
        if point in ("retired", "retired_hold") and into_receipts:
            stop()

    def observe(kind, *args, **kwargs):
        event(kind, *args, **kwargs)
        if kind == point:
            stop()

    def store_source(*args, **kwargs):
        result = capture(*args, **kwargs)
        if point == "written":
            stop()
        return result

    def refuse(*args, **kwargs):
        if point in ("held", "remedy", "before_move", "retired_hold", "broken"):
            raise OSError("the save failed")
        raise OpError("INVALID_SOURCE", "refused", details={"committed": False})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upload_sessions, "_write_record", record)
        patch.setattr(os, "replace", move)
        patch.setattr(os, "unlink", remove)
        patch.setattr(media_capacity, "release_commit_credit", released)
        patch.setattr(writer_lease, "_log_mutation_event", observe)
        patch.setattr(add, "add", store_source)
        if point == "retryable":
            _replace_leaf(patch, "capture_source", _busy)
        if point in ("held", "remedy", "before_move", "retired_hold", "before_pin", "placed", "pin", "redeem", "broken"):
            patch.setattr(client_artifacts, "_earlier_source", refuse)
            if point in ("held", "remedy", "before_move", "retired_hold"):
                patch.setattr(write_intake_kept, "keep_with_files", _keep_nothing)
            if point == "before_pin":
                patch.setattr(write_intake_pins, "place", lambda *a, **k: stop())
            elif point == "placed":
                place = write_intake_pins.place

                def after_pin(*args, **kwargs):
                    place(*args, **kwargs)
                    stop()

                patch.setattr(write_intake_pins, "place", after_pin)
            elif point in ("pin", "redeem", "broken"):
                patch.setattr(write_intake_pins, "published", lambda *a, **k: stop())
        _send(env, _ticket(issue), b"sample")


def _keep_nothing(*_args, **_kwargs):
    """Stands in for `keep_with_files` where a save that broke cannot be kept, so its file is only held."""
    return write_intake_kept.Keeping(None, not_kept="unavailable")


def _crash(env, issue, point, *, target=_crash_send):
    child = multiprocessing.get_context("fork").Process(target=target, args=(env, issue, point))
    child.start()
    child.join(60)
    if child.is_alive():
        child.kill()
        child.join()
    assert child.exitcode == 73, point


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
@pytest.mark.parametrize("point", [
    "orphan", "verifying", "executing", "retryable", "terminal", "before_pin", "placed", "pin", "redeem", "broken", "held",
    "remedy", "committed", "unlinked", "credit", "retired",
])
def test_stop_between_writes(upload_env, monkeypatch, point):  # noqa: F811
    root, who, *_ = upload_env
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    store = upload_sessions._store(root, delegated=True)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    try:
        _crash(upload_env, issue, point)
        if point == "orphan":
            server_transfer.resume_upload_sessions(root)
            assert not upload_sessions.open_commit_count(root)
            part, = store.glob("*.part")
            payload, = held_uploads._store(root).glob("*.bin")
            upload_sessions._sweep_entry(root, store, part, part.stat().st_mtime + upload_sessions.TTL_SECONDS + 1)
            assert not part.exists() and payload.read_bytes() == b"sample"
            return
        if point == "verifying":
            # The ticket can no longer supply a receipt.
            (private_state.store(root, upload_handoff.STATUS_STORE_DIRNAME) / f"{name}.json").unlink()
        if point in ("pin", "redeem"):
            with write_intake._store(root, mode="read") as conn:
                row, = conn.execute("SELECT id FROM intake WHERE state = ?", (write_intake_kept.KEPT,))
            if point == "redeem":
                with principal.request_scope(who):
                    write_intake_redeem.redeem(root, write_intake.ref_for(row[0]), None)
        if point in ("held", "remedy"):
            assert "file" not in _status(upload_env, name)
            monkeypatch.setattr(held_uploads, "_now", lambda: time.time() + held_uploads.HOLD_TTL_SECONDS + 1)
        server_transfer.resume_upload_sessions(root)
        sid = upload_sessions.arrival_id(name)
        with upload_sessions._session_lock(store, sid, timeout=30):
            status = _status(upload_env, name)
            if point == "executing":
                assert status["state"] == "unknown" and "cancel" in status, status
                assert not _stored(root, b"sample")
            else:
                assert not list(store.glob("*.part")), status
        if point == "executing":
            assert _cancel(upload_env, name)["cancelled"] == 1
            return
        if point in ("held", "remedy", "before_pin", "placed"):
            assert status["state"] == "held", status
            saved = _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
            assert saved["files"][0]["outcome"] == "stored", saved
        if point in ("pin", "broken"):
            assert status["state"] == "kept" and status["redeem"], status
            with principal.request_scope(who):
                write_intake_redeem.redeem(root, status["kept_as"], None)
        assert _status(upload_env, name)["state"] == "saved"
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("end", ["expiry", "cancel", "logout", "readable"])
def test_restart_after_source_write(upload_env, monkeypatch, protected, end):  # noqa: F811
    root, _, authority, bearer, _ = upload_env
    issue = _save_source(upload_env, schema.load_source_schema(root),
                         upload={"path": "/data/sample.png"}, raw_protection=protected)
    name = issue["diagnostics"]["status"]
    _crash(upload_env, issue, "written")
    pending, = upload_sessions.startup_sweep(root)
    read = graph_sync._read_bounded_bytes
    failed = []

    def interrupted(path, **kwargs):
        if not failed and path.parent.name == graph_sync._RECEIPT_DIRNAME:
            failed.append(path)
            raise OSError(errno.EIO, "one failed receipt read")
        return read(path, **kwargs)

    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 600)
    if end != "readable":
        monkeypatch.setattr(graph_sync, "_read_bounded_bytes", interrupted)
    try:
        for _ in range(2):
            upload_sessions._forget(pending.id)
            server_transfer.resume_upload_sessions(root)
            with upload_sessions._session_lock(pending.store, pending.id, timeout=30):
                status = _status(upload_env, name)
                assert status["state"] in ("saved", "unknown"), status
                assert len(_stored(root, b"sample")) == 1
                if status["state"] == "saved":
                    break
                assert "cancel_uploads" in status["cancel"] and pending.part.read_bytes() == b"sample"
        if end != "readable":
            assert failed
        if status["state"] == "unknown":
            upload_sessions._forget(pending.id)
            if end == "logout":
                assert asyncio.run(authority.revoke_bearer(bearer, reason="ended"))
            elif end == "expiry":
                monkeypatch.setattr(upload_sessions, "_now", lambda: pending.expires + 1)
            else:
                assert _cancel(upload_env, name)["cancelled"] == 1
            server_transfer.resume_upload_sessions(root)
            _drain(root, pending)
            status = _status(upload_env, name)
            assert status["state"] in (("unknown",) if end == "cancel" else ("unknown", "saved"))
            assert "cancel" not in status
            if status["state"] == "unknown":
                assert status["outcome"] == "It may not have been saved; look for it before you send it again."
        assert len(_stored(root, b"sample")) == 1
        signature = "binary_sha256: " + hashlib.sha256(b"sample").hexdigest()
        assert len([p for p in root.rglob("*.md") if signature in p.read_text(encoding="utf-8")]) == 1
        assert not list(held_uploads._store(root).glob("*.bin"))
    finally:
        _stop(root)


def test_other_ticket_status_survives_an_unreadable_session_store(upload_env, monkeypatch):  # noqa: F811
    name = _issue(upload_env)["diagnostics"]["status"]
    original = private_state.store

    def unavailable(root, directory):
        if directory == upload_sessions.SOURCE_STORE_DIRNAME:
            raise OSError(errno.EIO, "cannot read the session directory")
        return original(root, directory)

    monkeypatch.setattr(private_state, "store", unavailable)
    assert _status(upload_env, name)["state"] == "not_received"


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
    assert renames == [store.name, store.name, "receipts"]
    assert len(_stored(root, b"sample")) == 1


@pytest.mark.parametrize("point", ["sync", "commit", "busy"])
def test_failed_write_still_schedules_recovery(upload_env, monkeypatch, point):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    store = upload_sessions._store(root, delegated=True)
    write, sync = upload_sessions._write_record, private_state.sync_directory
    failed = []
    sid = upload_sessions.arrival_id(issue["diagnostics"]["status"])
    if point == "sync":
        (store / f"{sid}.part").write_bytes(b"orphan")

    def sync_fault(directory):
        if point == "sync" and directory == store and (store / f"{sid}.json").exists() and not failed:
            failed.append(True)
            raise OSError(errno.EIO, "directory sync failed after the rename")
        sync(directory)

    def fault(directory, record):
        if directory == store and record["state"] == {"commit": "committed", "busy": "retryable"}.get(point) and not failed:
            failed.append(True)
            raise OSError(errno.ENOSPC, "no room for the record")
        return write(directory, record)

    monkeypatch.setattr(private_state, "sync_directory", sync_fault)
    monkeypatch.setattr(upload_sessions, "_write_record", fault)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.5)
    try:
        with monkeypatch.context() as first:
            if point in ("busy", "sync"):
                _replace_leaf(first, "capture_source", _busy)
            sent = _send(upload_env, _ticket(issue), b"sample")
        assert failed and sent.status_code in (201, 202)
        if point == "sync":
            _waiting(upload_env, issue, sent)
        _drain(root)
        assert len(_stored(root, b"sample")) == 1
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


@pytest.mark.parametrize("cut", ["unlink", "move", "status"])
def test_only_a_retired_session_releases_the_hold(upload_env, monkeypatch, cut):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    store = upload_sessions._store(root, delegated=True)
    unlink, rename, write = os.unlink, os.replace, private_state.write_record
    failed = []

    def fail(step):
        if cut == step and not failed:
            failed.append(step)
            raise OSError(errno.EIO, "could not finish retirement")

    def remove(path, *args, **kwargs):
        if Path(path).parent == store and Path(path).suffix == ".part":
            fail("unlink")
        return unlink(path, *args, **kwargs)

    def move(source, target, *args, **kwargs):
        if Path(target).parent == store / "receipts":
            fail("move")
        return rename(source, target, *args, **kwargs)

    def publish(directory, key, record, **kwargs):
        if key == name and record.get("state") == "held":
            fail("status")
        return write(directory, key, record, **kwargs)

    def refuse(*args, **kwargs):
        raise OSError("the save failed before committing")

    with monkeypatch.context() as first:
        first.setattr(os, "unlink", remove)
        first.setattr(os, "replace", move)
        first.setattr(private_state, "write_record", publish)
        first.setattr(client_artifacts, "_earlier_source", refuse)
        first.setattr(write_intake_kept, "keep_with_files", _keep_nothing)
        reply = _send(upload_env, _ticket(issue), b"sample")
    assert failed and reply.status_code == 202
    if cut in ("status", "unlink"):
        # The retired record can offer its remedy even if the secondary ticket write failed.
        assert reply.json()["diagnostics"]["file"] == _status(upload_env, name)["file"]
    else:
        assert "file" not in reply.json()["diagnostics"] and "file" not in _status(upload_env, name)
    upload_sessions.sweep(root)
    status = _status(upload_env, name)
    assert status["state"] == "held"
    _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
    assert _status(upload_env, name)["state"] == "saved" and len(_stored(root, b"sample")) == 1


def test_timer_recovers_from_one_failed_record_read(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    name, pending = _park(upload_env, monkeypatch)
    failed = threading.Event()
    read = Path.read_text

    def fail_timer(path, *args, **kwargs):
        if (path == pending.store / f"{pending.id}.json" and not failed.is_set()
                and threading.current_thread().name.startswith("upload-session-reattempt-")):
            failed.set()
            raise OSError(errno.EIO, "one failed session read")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_timer)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.1)
    try:
        upload_sessions._running(pending.id)
        upload_sessions._schedule_reattempt(pending.store, pending.id, server_transfer._admitted_committer(root), root)
        assert failed.wait(5)
        _drain(root, pending)  # a timer that the failed read stopped never finishes the save
        assert _status(upload_env, name)["state"] == "saved"
    finally:
        _stop(root)


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
def test_receipt_move_leaves_part_and_credit_for_the_sweep(upload_env):  # noqa: F811
    from contextlib import closing

    from evermatter.state_paths import vault_state_dir

    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    sid = upload_sessions.arrival_id(name)
    store = upload_sessions._store(root, delegated=True)
    part = store / f"{sid}.part"
    # A vault without a disk floor does not allocate a credit, so seed the real ledger.
    with closing(media_capacity._open_credits(vault_state_dir(root) / "upload-commit-credit.sqlite", create=True)) as conn:
        media_capacity._set_credit(conn, sid, 4096)
        _crash(upload_env, issue, "retired_hold")
        status = _status(upload_env, name)
        assert status["state"] == "held"
        assert part.read_bytes() == b"sample" and media_capacity._credit_for(conn, sid) > 0
        upload_sessions.sweep(root)
        assert not part.exists() and media_capacity._credit_for(conn, sid) == 0
        saved = _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
        assert saved["files"][0]["outcome"] == "stored", saved


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
def test_stop_before_receipt_move_leaves_a_part_to_rebuild_the_hold(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    _crash(upload_env, issue, "before_move")
    assert "file" not in _status(upload_env, name)
    later = time.time() + held_uploads.HOLD_TTL_SECONDS + 1
    monkeypatch.setattr(held_uploads, "_now", lambda: later)
    server_transfer.resume_upload_sessions(root)
    status = _status(upload_env, name)
    assert status["state"] == "held", status
    saved = _save_source(upload_env, schema.load_source_schema(root), files=[status["file"]])
    assert saved["files"][0]["outcome"] == "stored", saved


def _crash_retry_after_commit(env, pending, point):
    log_event = writer_lease._log_mutation_event

    def log_and_stop(kind, *args, **kwargs):
        log_event(kind, *args, **kwargs)
        if kind == point:
            os._exit(73)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer_lease, "_log_mutation_event", log_and_stop)
        server_transfer.resume_upload_sessions(env[0])
        _drain(env[0], pending)


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
@pytest.mark.parametrize("end", ["expiry", "logout"])
def test_ended_retry_reports_its_saved_claim(upload_env, monkeypatch, end):  # noqa: F811
    root, _, authority, bearer, _ = upload_env
    name, pending = _park(upload_env, monkeypatch)
    _crash(upload_env, pending, "terminal", target=_crash_retry_after_commit)
    assert upload_sessions.arrival_record(root, name)["state"] == upload_sessions.RETRYABLE
    if end == "expiry":
        monkeypatch.setattr(upload_sessions, "_now", lambda: pending.expires + 1)
    else:
        assert asyncio.run(authority.revoke_bearer(bearer, reason="ended"))
    try:
        server_transfer.resume_upload_sessions(root)
        _drain(root, pending)
        status = _status(upload_env, name)
        assert status["state"] == "saved", status
        assert status["receipt"]["hash"] == hashlib.sha256(b"sample").hexdigest()
        assert len(_stored(root, b"sample")) == 1
    finally:
        _stop(root)


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
def test_applied_row_settles_without_its_ticket_status(upload_env, monkeypatch):  # noqa: F811
    root, who, *_ = upload_env
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    _crash(upload_env, issue, "redeem")
    session = upload_sessions.arrival_record(root, name)
    write = private_state.write_record

    def fail_saved_status(store, key, record, **kwargs):
        if key == name and record.get("state") == "saved":
            raise OSError(errno.EIO, "could not publish the saved status")
        return write(store, key, record, **kwargs)

    with monkeypatch.context() as fault, principal.request_scope(who):
        fault.setattr(private_state, "write_record", fail_saved_status)
        write_intake_redeem.redeem(root, session["kept_as"], None)
    server_transfer.resume_upload_sessions(root)
    status = _status(upload_env, name)
    assert status["state"] == "saved", status
    assert not list(upload_sessions._store(root, delegated=True).glob("*.part"))
    assert len(_stored(root, b"sample")) == 1


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
def test_unreadable_custody_expires_without_a_remedy(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    _crash(upload_env, issue, "pin")
    record = upload_sessions.arrival_record(root, name)
    # The clock crosses the deadline with the intake store still unreadable.

    def cannot_read(*args, **kwargs):
        raise OSError(errno.EIO, "cannot read intake")

    monkeypatch.setattr(write_intake, "_bounded_receipt_snapshot", cannot_read)
    monkeypatch.setattr(upload_sessions, "_now", lambda: record["expires"] + 1)
    upload_sessions.sweep(root)
    status = _status(upload_env, name)
    assert status["state"] == "unknown" and "look for it" in status["outcome"], status
    assert not list(upload_sessions._store(root, delegated=True).glob("*.part"))
    assert not list(held_uploads._store(root).glob("*.bin"))


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="needs a forked test vault")
def test_unreadable_session_does_not_expose_a_private_hold(upload_env, monkeypatch):  # noqa: F811
    root = upload_env[0]
    issue = _issue(upload_env)
    name = issue["diagnostics"]["status"]
    _crash(upload_env, issue, "remedy")
    store = upload_sessions._store(root, delegated=True)
    path = store / f"{upload_sessions.arrival_id(name)}.json"
    read = Path.read_text

    def unreadable(file, *args, **kwargs):
        if file == path:
            raise OSError(errno.EIO, "could not read the live session")
        return read(file, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "read_text", unreadable)
        status = _status(upload_env, name)
        assert status["state"] == "unknown" and "read this status again" in status["next"]
        assert "file" not in status
    server_transfer.resume_upload_sessions(root)
    assert _status(upload_env, name)["state"] == "held"
