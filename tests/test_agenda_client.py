"""`evermatter agenda`: a scheduled script's one call for the whole agenda, through the running service's listener.

A loopback listener stands in for the service here, answering as each case needs; the end-to-end test in
`test_local_ingress_e2e.py` runs the real service.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from evermatter import agenda_client

CENSUS = {"success": True, "data": {"complete": False, "unchecked": [{"reason": "warming"}], "rows": []}}


class _Answer(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - the http.server hook name
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        status, body = self.server.answer(self)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def listener():
    """A loopback listener whose answer each test sets; it records the requests it was sent."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answer)
    server.seen = []

    def answer(handler):
        server.seen.append((handler.path, handler.headers.get("Authorization")))
        return server.status, server.body

    server.answer, server.status, server.body = answer, 200, json.dumps(CENSUS).encode()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def local(tmp_path, monkeypatch):
    """The listener settings a scheduled script sets: a token file and a port, and no service.env to fall back on."""
    token = tmp_path / "local-token"
    token.write_text("synthetic-local-token\n", encoding="ascii")
    monkeypatch.setenv("EVERMATTER_LOCAL_TOKEN_FILE", str(token))
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(tmp_path / "missing-service.env"))
    monkeypatch.delenv("EVERMATTER_LOCAL_PORT", raising=False)

    def at(port: int) -> None:
        monkeypatch.setenv("EVERMATTER_LOCAL_PORT", str(port))

    return at


def run(capsys, *argv: str) -> tuple[int, dict]:
    code = agenda_client.run(list(argv), started=time.monotonic())
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines  # one JSON object, always
    return code, json.loads(lines[0])


def test_a_census_prints_the_envelope_and_exits_0_even_when_incomplete(listener, local, capsys):
    """A partial census is still a census: a script that got exit 1 for it would drop every row it holds."""
    local(listener.server_address[1])
    code, printed = run(capsys)
    assert (code, printed) == (0, CENSUS)
    assert listener.seen == [("/api/read_agenda", "Bearer synthetic-local-token")]


def test_a_census_prints_on_a_stdout_that_cannot_encode_its_titles(listener, local, monkeypatch, capsys):
    """A scheduled script on a cp1252 console got exit 1 and no census for a row titled outside that encoding."""
    import io

    row = {"title": "Visa \u4e2d\u6587 \u2713"}
    census = {"success": True, "data": {"complete": True, "unchecked": [], "rows": [row]}}
    listener.body = json.dumps(census).encode()
    local(listener.server_address[1])
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    code = agenda_client.run([], started=time.monotonic())
    out.flush()
    assert code == 0 and json.loads(out.buffer.getvalue().decode("cp1252")) == census


def test_the_port_comes_from_service_env_as_the_hooks_find_it(listener, local, tmp_path, monkeypatch, capsys):
    service_env = tmp_path / "service.env"
    service_env.write_text(f'EVERMATTER_LOCAL_PORT="{listener.server_address[1]}"\n', encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))
    assert run(capsys)[0] == 0


@pytest.mark.parametrize("cause", ["token_file_unreadable", "token_empty", "no_port"])
def test_each_listener_miss_names_its_cause(cause, listener, local, tmp_path, monkeypatch, capsys):
    """A script told only "unreachable" cannot tell a missing setting from a stopped service."""
    local(listener.server_address[1])
    if cause == "token_file_unreadable":
        monkeypatch.setenv("EVERMATTER_LOCAL_TOKEN_FILE", str(tmp_path / "absent-token"))
    elif cause == "token_empty":
        (tmp_path / "local-token").write_text("\n", encoding="ascii")
    else:
        monkeypatch.delenv("EVERMATTER_LOCAL_PORT")
    code, printed = run(capsys)
    assert code == 1
    assert printed["error"]["code"] == "LOCAL_SERVICE_UNREACHABLE"
    assert printed["error"]["details"] == {"cause": cause}
    assert listener.seen == []


def test_a_stopped_service_is_unreachable(local, capsys):
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    local(port)
    code, printed = run(capsys)
    assert (code, printed["error"]["code"]) == (1, "LOCAL_SERVICE_UNREACHABLE")


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_token_is_named_as_refused(status, listener, local, capsys):
    local(listener.server_address[1])
    listener.status, listener.body = status, b'{"detail": "no"}'
    code, printed = run(capsys)
    assert (code, printed["error"]["code"]) == (1, "LOCAL_SERVICE_REFUSED")


def test_the_service_refusal_is_printed_unchanged(listener, local, capsys):
    """The service's own code says what to change; a CLI that replaced it would hide the boundary problem."""
    local(listener.server_address[1])
    refusal = {"success": False, "error": {"code": "AGENDA_BOUNDARY_UNREADABLE", "message": "boundary"}}
    listener.status, listener.body = 400, json.dumps(refusal).encode()
    assert run(capsys) == (1, refusal)


def test_an_answer_that_is_neither_census_nor_refusal_is_unreachable(listener, local, capsys):
    local(listener.server_address[1])
    listener.status, listener.body = 502, b"<html>bad gateway</html>"
    code, printed = run(capsys)
    assert (code, printed["error"]["code"]) == (1, "LOCAL_SERVICE_UNREACHABLE")


@pytest.mark.parametrize("deadline", ["30", "18.5", "0", "-1", "nan", "soon"])
def test_a_deadline_above_the_default_is_a_usage_error(deadline, local, capsys):
    with pytest.raises(SystemExit) as stopped:
        agenda_client.run(["--deadline", deadline], started=time.monotonic())
    assert stopped.value.code == 2


class _Slow(socketserver.BaseRequestHandler):
    """Answers a byte at a time, each byte well inside one socket timeout, or never answers at all."""

    def handle(self) -> None:
        self.request.recv(65536)
        body = json.dumps(CENSUS).encode()
        head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n")
        mode = self.server.mode
        if mode == "silent":
            self.server.release.wait(10)
            return
        if mode == "body":
            self.request.sendall(head)
        try:
            for byte in (body if mode == "body" else head + body):
                self.request.sendall(bytes([byte]))
                time.sleep(0.2)
        except OSError:
            pass


@pytest.mark.parametrize("mode", ["silent", "headers", "body"])
def test_the_deadline_bounds_the_whole_call(mode, local, capsys):
    """A per-read timeout alone lets an answer trickled a byte at a time run far past a scheduler's budget."""
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Slow)
    server.daemon_threads, server.mode, server.release = True, mode, threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    local(server.server_address[1])
    try:
        started = time.monotonic()
        code = agenda_client.run(["--deadline", "1"], started=started)
        elapsed = time.monotonic() - started
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
    printed = json.loads(capsys.readouterr().out)
    assert (code, printed["error"]["code"]) == (1, "AGENDA_DEADLINE_PASSED")
    assert elapsed < 1.5, elapsed


_VAULT_MODULES = ("commands", "command_surface", "vault", "layout", "vault_store", "collection_store",
                  "server_rest", "runtime_resources", "query_engine", "agenda", "governance")


def test_the_subcommand_loads_no_registry_vault_store_or_query_code(tmp_path):
    """The census CLI must not bind or open a vault from the script's process; importing vault code is the first step.

    It runs the longest path: no token file, so the command mints, sends and revokes its own session.
    """
    import socket

    sentinel = tmp_path / "no-vault-here"
    with socket.socket() as probe:  # a port nothing listens on, so the request fails after the mint
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("EVERMATTER_", "EXOMEM_", "KB_MCP_", "KB_", "FASTMCP_"))
    }
    environment.update(
        EVERMATTER_VAULT_PATH=str(sentinel), EVERMATTER_SERVICE_ENV=str(tmp_path / "none.env"),
        EVERMATTER_LOCAL_PORT=str(closed_port), EVERMATTER_JWT_SIGNING_KEY="synthetic-signing-root",
        EVERMATTER_GITHUB_USER_ID="4242", EVERMATTER_GITHUB_USERNAME="example-owner",
        FASTMCP_HOME=str(tmp_path / "fastmcp-home"),
    )
    result = subprocess.run(
        [sys.executable, "-X", "importtime", "-m", "evermatter", "agenda"],
        capture_output=True, text=True, env=environment, cwd=tmp_path, timeout=120,
    )
    assert result.returncode == 1, result.stderr[-2000:]
    printed = json.loads(result.stdout)
    assert printed["error"]["code"] == "LOCAL_SERVICE_UNREACHABLE" and "diagnostics" not in printed
    loaded = {line.rsplit("|", 1)[-1].strip() for line in result.stderr.splitlines() if "|" in line}
    assert {"evermatter.agenda_client", "evermatter.agenda_session", "evermatter.auth_sessions"} <= loaded
    heavy = sorted(name for name in loaded for module in _VAULT_MODULES
                   if name == f"evermatter.{module}" or name.startswith(f"evermatter.{module}."))
    assert heavy == []
    assert not sentinel.exists()
    assert Path(tmp_path).is_dir()


# The command's own session, when no token file is set. These run the real local session authority on a
# temporary session store: the listener stands in for the service, and checks each bearer through the local door.

OWNER_ID = 4242


@pytest.fixture
def own_session(listener, local, tmp_path, monkeypatch):
    """No token file; the service's settings only in its service.env, as a Stop hook's environment has them."""
    from fastmcp import settings

    from evermatter import local_ingress, session_settings

    monkeypatch.setattr(settings, "home", tmp_path / "fastmcp-home")
    monkeypatch.delenv("EVERMATTER_LOCAL_TOKEN_FILE")
    for name in ("EVERMATTER_JWT_SIGNING_KEY", "EVERMATTER_GITHUB_USER_ID", "EVERMATTER_GITHUB_USERNAME",
                 "EVERMATTER_OAUTH_STORAGE_URL"):
        monkeypatch.delenv(name, raising=False)
    service_env = tmp_path / "service.env"
    service_env.write_text(
        f'EVERMATTER_LOCAL_PORT="{listener.server_address[1]}"\n'
        'EVERMATTER_JWT_SIGNING_KEY="synthetic-signing-root"\n'
        f'EVERMATTER_GITHUB_USER_ID="{OWNER_ID}"\nEVERMATTER_GITHUB_USERNAME="example-owner"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(service_env))
    # apply_settings writes into os.environ; monkeypatch restores each name it set.
    for name in ("EVERMATTER_JWT_SIGNING_KEY", "EVERMATTER_GITHUB_USER_ID", "EVERMATTER_GITHUB_USERNAME",
                 "EVERMATTER_LOCAL_PORT"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    checked = []

    def answer(handler):
        listener.seen.append((handler.path, "Bearer <own session>"))
        bearer = handler.headers.get("Authorization", "").removeprefix("Bearer ")
        authority = session_settings.build_local_session_authority()
        grant = asyncio.run(local_ingress.LocalCredentialVerifier(authority).verify(bearer))
        record = asyncio.run(authority.validate(bearer))
        checked.append((bearer, grant, record))
        return (200, json.dumps(CENSUS).encode()) if grant is not None else (401, b"")

    listener.answer = answer
    listener.checked = checked
    return listener


def _authority():
    from evermatter import session_settings

    return session_settings.build_local_session_authority()


def _sessions():
    return asyncio.run(_authority().list_sessions())


def test_repeated_calls_leave_the_session_store_the_same_size(own_session, tmp_path, capsys):
    """A script calls the command repeatedly; records left per call would grow without bound."""
    store = tmp_path / "fastmcp-home" / "oauth-sessions"

    def files():
        return sorted(str(path.relative_to(store)) for path in store.rglob("*") if path.is_file())

    from evermatter import session_settings
    from evermatter.auth_sessions import SessionIdentity

    async def others():
        authority, owner = _authority(), SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")
        _, durable = await authority.issue(client_id="cli-local", scopes=session_settings.LOCAL_SCOPES, identity=owner)
        _, ended = await authority.issue_expiring(
            client_id="another-script", scopes=session_settings.LOCAL_SCOPES, identity=owner, ttl_seconds=60,
        )
        await authority.tombstone(ended.session_id, reason="synthetic")
        return {durable.session_id, ended.session_id}

    assert run(capsys)[0] == 0  # also loads the service settings the other sessions need
    kept = asyncio.run(others())
    after_one = files()
    for _ in range(3):
        assert run(capsys)[0] == 0
    assert files() == after_one
    assert {record.session_id for record in _sessions()} == kept


def test_no_token_file_mints_sends_and_revokes_an_expiring_session(own_session, capsys):
    """A scheduled script with no token file got no census; a standing token would never expire."""
    from evermatter import agenda_session

    code, printed = run(capsys, "--deadline", "10")
    assert (code, printed) == (0, CENSUS)
    [(bearer, grant, record)] = own_session.checked
    assert grant is not None and grant.client_id == "agenda-read"
    assert record.expires_at is not None
    assert 10 < record.expires_at - record.issued_at <= 10 + agenda_session.GRACE_S
    assert bearer not in json.dumps(printed)
    assert _sessions() == []  # revoked, then deleted
    assert asyncio.run(_authority().validate(bearer)) is None


def test_an_unexpected_read_error_answers_one_envelope_after_the_cleanup(own_session, monkeypatch, capsys):
    """A script parses stdout as JSON: a traceback there broke it, and could have skipped the session's cleanup."""
    def broken(request, deadline):
        raise RuntimeError("synthetic transport fault carrying the request")

    monkeypatch.setattr(agenda_client, "_post", broken)
    code, printed = run(capsys)
    assert code == 1 and printed["error"]["code"] == "AGENDA_READ_FAILED"
    assert "RuntimeError" in printed["error"]["message"] and "carrying" not in printed["error"]["message"]
    assert _sessions() == []


def _leave_expired(client_id: str, count: int, *, age_s: float) -> None:
    """Mint `count` sessions as a run killed `age_s` ago would have left them: never revoked, now expired."""
    from evermatter import session_settings
    from evermatter.auth_sessions import SessionIdentity

    killed = _authority()
    killed.clock = lambda: time.time() - age_s
    owner = SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")
    records = []
    for _ in range(count):
        _, record = asyncio.run(killed.issue_expiring(
            client_id=client_id, scopes=session_settings.LOCAL_SCOPES, identity=owner, ttl_seconds=60,
        ))
        family = asyncio.run(killed._load_family(record.family_id))
        assert (family.status, family.expires_at) == ("active", record.expires_at)  # no active record lives forever
        records.append(record)
    return records


def test_a_later_call_removes_what_a_killed_run_left(own_session, capsys):
    """A run killed after its mint never cleans up; without a sweep its records stayed in the store for good."""
    assert run(capsys)[0] == 0  # also loads the service settings the killed runs used
    # Older and more than the sweep's limit: another client's entries must not use up the agenda's sweep.
    _leave_expired("another-script", 4, age_s=7200)
    _leave_expired("agenda-read", 2, age_s=3600)
    assert run(capsys)[0] == 0
    assert sorted(record.client_id for record in _sessions()) == ["another-script"] * 4


def test_an_unreadable_ledger_entry_is_skipped_and_counted(own_session, capsys):
    """One bad ledger entry made every later sweep fail before it reached the sessions behind it."""
    from evermatter.auth_sessions import _ExpiringEntry

    assert run(capsys)[0] == 0
    authority = _authority()
    oldest = _ExpiringEntry.prefix("agenda-read") + f"{int(time.time()) - 7200:012d}.synthetic-unreadable-id"
    asyncio.run(authority._storage.raw.put(oldest, {"not": "encrypted"}, collection=authority.expiring_collection))
    _leave_expired("agenda-read", 1, age_s=3600)
    code, printed = run(capsys)
    problem = printed.pop("diagnostics")["local_session"]
    assert (code, printed) == (0, CENSUS)
    assert problem["code"] == "LOCAL_SESSION_LEDGER_UNREADABLE" and problem["skipped_ledger_entries"] == 1
    assert _sessions() == []


@pytest.mark.parametrize("corrupt", ["undecryptable", "unparsable", "another_session", "another_family"])
def test_a_corrupt_leftover_record_is_skipped_and_later_ones_removed(corrupt, own_session, capsys):
    """A readable ledger entry over a corrupt record made every later sweep fail, oldest first."""
    assert run(capsys)[0] == 0
    authority = _authority()
    [bad] = _leave_expired("agenda-read", 1, age_s=7200)
    _leave_expired("agenda-read", 2, age_s=3600)
    storage = authority._storage.raw if corrupt == "undecryptable" else authority._storage
    value = {"not": "a session record"}
    if corrupt == "another_family":  # the session's family record, stored under a key that is not its own family id
        family = asyncio.run(storage.get(bad.family_id, collection=authority.refresh_families_collection))
        asyncio.run(storage.put(bad.family_id, {**family, "family_id": "synthetic-other-family"},
                                collection=authority.refresh_families_collection))
    else:
        if corrupt == "another_session":  # a valid record, stored under a key that is not its own session id
            value = {**bad.to_dict(), "session_id": "synthetic-other-session"}
        asyncio.run(storage.put(bad.session_id, value, collection=authority.sessions_collection))
    code, printed = run(capsys)
    problem = printed.pop("diagnostics")["local_session"]
    assert (code, printed) == (0, CENSUS)
    assert problem["code"] == "LOCAL_SESSION_LEDGER_UNREADABLE" and problem["skipped_ledger_entries"] == 1
    left = asyncio.run(authority._storage.list_keys(collection=authority.sessions_collection))
    assert list(left) == [bad.session_id]


def test_a_stuck_setup_answers_by_the_deadline(own_session, monkeypatch, capsys):
    """A settings file on a hung mount kept the call open past the scheduler's budget."""
    from evermatter import agenda_session

    release = threading.Event()
    monkeypatch.setattr(agenda_session, "_authority", lambda: release.wait(10))
    try:
        code, printed = run(capsys, "--deadline", "0.5")
    finally:
        release.set()
    assert code == 1 and printed["error"]["code"] == "AGENDA_DEADLINE_PASSED"
    assert "sent no request" in printed["error"]["message"]
    assert own_session.seen == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_settings_file_that_never_answers_ends_by_the_deadline(own_session, tmp_path, monkeypatch, capsys):
    """The port lookup read service.env before the deadline started, so a file that blocked held the call open."""
    pipe = tmp_path / "blocking-service.env"
    os.mkfifo(pipe)
    # The session settings in the environment, so the setup gets past them to the port lookup, which opens the pipe.
    for name, value in (("EVERMATTER_JWT_SIGNING_KEY", "synthetic-signing-root"),
                        ("EVERMATTER_GITHUB_USER_ID", str(OWNER_ID)), ("EVERMATTER_GITHUB_USERNAME", "example-owner")):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(pipe))
    started = time.monotonic()
    try:
        code, printed = run(capsys, "--deadline", "1")
        elapsed = time.monotonic() - started
    finally:
        try:  # a writer that opens and closes ends the left-behind setup thread's read
            os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass
    assert code == 1 and printed["error"]["code"] == "AGENDA_DEADLINE_PASSED"
    assert elapsed < 1.5, elapsed
    assert own_session.seen == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_token_file_call_whose_settings_file_never_answers_ends_by_the_deadline(local, tmp_path, monkeypatch,
                                                                                    capsys):
    """With a token file and the port only in service.env, the port lookup ran before any bound and hung the call."""
    pipe = tmp_path / "blocking-service.env"
    os.mkfifo(pipe)
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(pipe))
    started = time.monotonic()
    try:
        code, printed = run(capsys, "--deadline", "1")
        elapsed = time.monotonic() - started
    finally:
        try:  # a writer that opens and closes ends the left-behind lookup thread's read
            os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass
    assert code == 1 and printed["error"]["code"] == "AGENDA_DEADLINE_PASSED"
    assert elapsed < 1.5, elapsed


def test_a_setup_error_answers_one_envelope(own_session, monkeypatch, capsys):
    """An import that failed inside the setup printed a traceback, and a script parsing stdout got nothing."""
    from evermatter import agenda_session

    def broken():
        raise ImportError("synthetic missing module")

    monkeypatch.setattr(agenda_session, "_authority", broken)
    code, printed = run(capsys)
    assert code == 1 and printed["error"]["code"] == "AGENDA_READ_FAILED"
    assert own_session.seen == []


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_own_session_names_the_settings_that_differ(status, own_session, capsys):
    """The refusal told the caller to unset a token file it never set, and named no cause it could fix.

    A 403 is the local door's own ingress check, which reads no session: it must not send the caller to the settings.
    """
    own_session.answer = lambda handler: (own_session.seen.append(handler.path), (status, b""))[1]
    code, printed = run(capsys)
    assert code == 1 and printed["error"]["code"] == "LOCAL_SERVICE_REFUSED"
    assert printed["error"].get("details") == ({"cause": "session_settings_differ"} if status == 401 else None)
    assert "EVERMATTER_LOCAL_TOKEN_FILE" not in printed["error"]["message"]
    assert _sessions() == []  # the refused session is still revoked and deleted


def test_a_failed_revoke_keeps_the_census_and_names_the_session(own_session, monkeypatch, capsys):
    from evermatter.auth_sessions import SessionAuthority, SessionStoreUnavailable

    async def unavailable(self, session_id, *, reason):
        raise SessionStoreUnavailable("synthetic store outage")

    monkeypatch.setattr(SessionAuthority, "tombstone", unavailable)
    code, printed = run(capsys)
    [stored] = _sessions()
    problem = printed.pop("diagnostics")["local_session"]
    assert (code, printed) == (0, CENSUS)
    assert problem["code"] == "LOCAL_SESSION_NOT_REVOKED" and problem["session_id"] == stored.session_id
    assert f"evermatter auth revoke -- {stored.session_id}" in problem["message"]


def test_an_expired_session_is_refused_at_the_local_door(tmp_path):
    from evermatter import local_ingress, session_settings
    from evermatter.auth_sessions import SessionAuthority, SessionIdentity

    now = [1_800_000_000.0]
    authority = SessionAuthority.local(
        directory=tmp_path / "sessions", signing_root="synthetic-signing-root",
        issuer=session_settings.LOCAL_ISSUER, audience=session_settings.LOCAL_AUDIENCE, clock=lambda: now[0],
    )
    bearer, _ = asyncio.run(authority.issue_expiring(
        client_id="agenda-read", scopes=session_settings.LOCAL_SCOPES,
        identity=SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner"), ttl_seconds=30,
    ))
    door = local_ingress.LocalCredentialVerifier(authority)
    assert asyncio.run(door.verify(bearer)) is not None
    now[0] += 30
    assert asyncio.run(door.verify(bearer)) is None


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user that file modes bind")
@pytest.mark.parametrize("closed", ["folder", "file", "undecodable"])
def test_a_user_that_cannot_read_the_service_settings_is_sent_to_a_token_file(closed, own_session, listener,
                                                                              tmp_path, monkeypatch, capsys):
    """A script under another user got a traceback, or an error that told it to loosen the settings file."""
    folder = tmp_path / "config"
    folder.mkdir()
    (tmp_path / "service.env").rename(folder / "service.env")
    # The port too is only in service.env, as the documented setup has it: the miss must not hide the remedy.
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(folder / "service.env"))
    target = folder if closed == "folder" else folder / "service.env"
    if closed == "undecodable":
        target.write_bytes(b"EVERMATTER_JWT_SIGNING_KEY=\xff\xfe\n")
    else:
        target.chmod(0)
    try:
        code, printed = run(capsys)
    finally:
        target.chmod(0o700)
    message = printed["error"]["message"]
    assert code == 1 and printed["error"]["code"] == "LOCAL_SESSION_UNAVAILABLE"
    assert printed["error"]["details"] == {"cause": "session_settings"}
    assert "EVERMATTER_LOCAL_TOKEN_FILE" in message and "permissions" not in message
    assert own_session.checked == [] and own_session.seen == []


@pytest.mark.parametrize("failure", ["no_signing_key", "store_unavailable"])
def test_a_mint_failure_names_what_to_fix(failure, own_session, tmp_path, monkeypatch, capsys):
    from evermatter.auth_sessions import SessionAuthority, SessionStoreUnavailable

    if failure == "no_signing_key":
        service_env = tmp_path / "service.env"
        text = service_env.read_text(encoding="utf-8")
        service_env.write_text(text.replace('EVERMATTER_JWT_SIGNING_KEY="synthetic-signing-root"\n', ""),
                               encoding="utf-8")
        cause, fix = "session_settings", "EVERMATTER_JWT_SIGNING_KEY"
    else:
        async def unavailable(self, **_arguments):
            raise SessionStoreUnavailable("synthetic store outage")

        monkeypatch.setattr(SessionAuthority, "issue_expiring", unavailable)
        cause, fix = "session_store", "check the session storage settings"
    code, printed = run(capsys)
    assert code == 1 and printed["error"]["code"] == "LOCAL_SESSION_UNAVAILABLE"
    assert printed["error"]["details"] == {"cause": cause}
    assert fix in printed["error"]["message"] and "EVERMATTER_LOCAL_TOKEN_FILE" in printed["error"]["message"]
    assert own_session.checked == [] and own_session.seen == []


@pytest.fixture(params=["default store", "store in service.env"])
def elsewhere(request, own_session, tmp_path, monkeypatch):
    """Run a real command from a folder whose `.env` names another session store than the service's.

    A new process: fastmcp reads that `.env` once, when it loads. Its home is a scratch folder.
    """
    from fastmcp import settings as fastmcp_settings
    from platformdirs import user_data_dir

    if os.name == "nt":
        pytest.skip("the default store cannot be moved to a scratch folder on Windows")
    home = {"HOME": str(tmp_path / "home"), "XDG_DATA_HOME": str(tmp_path / "home" / "data")}
    for name, value in home.items():
        monkeypatch.setenv(name, value)
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / ".env").write_text(f"FASTMCP_HOME={tmp_path / 'other-store'}\n", encoding="utf-8")
    service_env = tmp_path / "service.env"
    if request.param == "default store":
        monkeypatch.setattr(fastmcp_settings, "home", Path(user_data_dir("fastmcp", appauthor=False)))
    else:
        with service_env.open("a", encoding="utf-8") as settings:
            settings.write(f'FASTMCP_HOME="{tmp_path / "fastmcp-home"}"\n')
    # The listener checks each bearer in this process, so it needs the settings that the command reads from the file.
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "synthetic-signing-root")
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", str(OWNER_ID))
    assert tmp_path in fastmcp_settings.home.parents
    (tmp_path / "home").mkdir()

    def command(*argv: str, **exported: str) -> subprocess.CompletedProcess:
        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("EVERMATTER_", "EXOMEM_", "KB_MCP_", "KB_", "FASTMCP_", "XDG_"))
        }
        environment.update({**home, "EVERMATTER_SERVICE_ENV": str(service_env),
                            "EVERMATTER_LOG_DIR": str(tmp_path / "logs"), **exported})
        return subprocess.run([sys.executable, "-m", "evermatter", *argv], capture_output=True, text=True,
                              env=environment, cwd=folder, timeout=120)

    return command


def test_the_agenda_ignores_a_session_store_that_the_working_folder_names(elsewhere, tmp_path):
    """The agenda signs in to the service's own store from any folder."""
    result = elsewhere("agenda")
    assert (result.returncode, json.loads(result.stdout)) == (0, CENSUS), result.stderr[-2000:]
    assert not (tmp_path / "other-store").exists()


@pytest.mark.parametrize("choice", ["FASTMCP_HOME", "FASTMCP_ENV_FILE"])
def test_an_exported_session_store_is_an_explicit_choice(choice, elsewhere, tmp_path):
    """The service looks in its own store, so it refuses a session from the store that the caller chose."""
    chosen = str(tmp_path / ("other-store" if choice == "FASTMCP_HOME" else "project/.env"))
    if choice == "FASTMCP_ENV_FILE":
        # A relative name follows the caller into any folder, so it is a choice only with the folder itself.
        assert json.loads(elsewhere("agenda", **{choice: ".env"}).stdout) == CENSUS
        asked = {choice: ".env", "EVERMATTER_FOLDER_ENV": str(tmp_path / "project")}
        assert json.loads(elsewhere("agenda", **asked).stdout)["error"]["details"] == {"cause": "session_settings_differ"}
    result = elsewhere("agenda", **{choice: chosen})
    assert json.loads(result.stdout)["error"]["details"] == {"cause": "session_settings_differ"}
    assert (tmp_path / "other-store").exists()


OWNER = {"EVERMATTER_JWT_SIGNING_KEY": "synthetic-signing-root", "EVERMATTER_GITHUB_USER_ID": str(OWNER_ID),
         "EVERMATTER_GITHUB_USERNAME": "example-owner", "EVERMATTER_BASE_URL": "https://memory.example"}


def _issue(command, tmp_path, name="issued-token", **exported):
    return command("auth", "issue-local", "--client", "home", "--output", str(tmp_path / name), "--json",
                   **{**OWNER, **exported})


def _dotenv(tmp_path, *lines):
    (tmp_path / "project" / ".env").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def test_the_auth_commands_say_which_store_they_use_when_the_folder_names_another(elsewhere, own_session, tmp_path):
    """A command that writes stops when the folder names another store, and each command names the store in force."""
    from fastmcp import settings

    dotenv = (tmp_path / "project" / ".env").read_text(encoding="utf-8")
    store = str(settings.home / "oauth-sessions")
    stopped = [_issue(elsewhere, tmp_path), elsewhere("auth", "revoke", "--all", **OWNER),
               elsewhere("auth", "revoke", "--", "some-session", **OWNER)]
    for result in stopped:
        assert result.returncode == 2 and result.stdout == "", result
        assert "FASTMCP_HOME" in result.stderr and store in result.stderr, result.stderr[-2000:]
        assert "synthetic-signing-root" not in result.stderr
    assert not (tmp_path / "issued-token").exists()
    assert not settings.home.exists() and not (tmp_path / "other-store").exists()

    _dotenv(tmp_path, "# no store")
    issued = _issue(elsewhere, tmp_path)
    assert issued.returncode == 0, issued.stderr[-2000:]
    session_id = json.loads(issued.stdout)["session_id"]
    (tmp_path / "project" / ".env").write_text(dotenv, encoding="utf-8")
    listed = elsewhere("auth", "sessions", "--json", **OWNER)
    assert [row["session_id"] for row in json.loads(listed.stdout)["sessions"]] == [session_id], listed.stderr[-2000:]
    assert "FASTMCP_HOME" in listed.stderr and store in listed.stderr

    # The same folder in other words is no difference.
    from_home = os.path.relpath(settings.home, tmp_path / "home")
    for line in (f"export fastmcp_home='{settings.home.parent}/./{settings.home.name}/'",
                 f"FASTMCP_HOME=${{HOME}}/{from_home}"):
        _dotenv(tmp_path, line)
        revoked = elsewhere("auth", "revoke", "--json", "--", session_id, **OWNER)
        assert revoked.returncode == 0 and json.loads(revoked.stdout)["revoked"] is True, revoked.stderr
        assert "FASTMCP_HOME" not in revoked.stderr, revoked.stderr
    assert not (tmp_path / "other-store").exists()


@pytest.mark.parametrize("setting", ["XDG_DATA_HOME", "XDG_CONFIG_HOME", "EVERMATTER_SERVICE_ENV", "EXOMEM_SERVICE_ENV",
                                     "KB_MCP_CLOUD_CELL", "EVERMATTER_CLOUD_CELL"])
def test_no_line_of_the_folder_moves_the_session_store(setting, elsewhere, own_session, tmp_path):
    """The store is found before the folder's file is read, and no line of that file changes it."""
    other = tmp_path / "other.env"
    other.write_text(f"FASTMCP_HOME={tmp_path / 'other-store'}\n", encoding="utf-8")
    value = {"SERVICE_ENV": str(other), "CLOUD_CELL": "1"}.get(setting.split("_", 1)[-1].removeprefix("MCP_"),
                                                             str(tmp_path / "other-store"))
    _dotenv(tmp_path, f"{setting}={value}")
    issued = _issue(elsewhere, tmp_path)
    assert issued.returncode == 0, issued.stderr[-2000:]
    assert [record.session_id for record in _sessions()] == [json.loads(issued.stdout)["session_id"]]
    assert not (tmp_path / "other-store").exists()


def test_the_folder_cannot_combine_its_storage_with_an_exported_signing_key(elsewhere, tmp_path):
    elsewhere = functools.partial(elsewhere, EVERMATTER_FOLDER_ENV=str(tmp_path / "project"))
    storage = ("EVERMATTER_OAUTH_STORAGE_URL=http://127.0.0.1:9/v1", "EVERMATTER_OAUTH_STORAGE_TOKEN=synthetic-token",
               "EVERMATTER_OAUTH_STORAGE_NAMESPACE=folder")
    _dotenv(tmp_path, *storage)
    for result in (elsewhere("auth", "sessions", **OWNER), _issue(elsewhere, tmp_path),
                   elsewhere("auth", "sessions", **OWNER, EVERMATTER_OAUTH_STORAGE_URL="http://127.0.0.1:9/v1")):
        assert result.returncode == 2 and "EVERMATTER_OAUTH_STORAGE" in result.stderr, result
        assert "synthetic" not in result.stderr
    # A folder with a key of its own must not get the exported storage token either.
    _dotenv(tmp_path, storage[0], storage[2], "EVERMATTER_JWT_SIGNING_KEY=folder-key")
    keyless = {name: value for name, value in OWNER.items() if name != "EVERMATTER_JWT_SIGNING_KEY"}
    refused = elsewhere("auth", "sessions", **keyless, EVERMATTER_OAUTH_STORAGE_TOKEN="synthetic-token")
    assert refused.returncode == 2 and "storage token" in refused.stderr, refused
    # With the key beside it the folder describes one deployment: the command gets as far as the storage.
    _dotenv(tmp_path, *storage, "EVERMATTER_JWT_SIGNING_KEY=synthetic-signing-root")
    reached = elsewhere("auth", "sessions", **keyless)
    assert reached.returncode == 1 and "session authority unavailable" in reached.stderr, reached


@pytest.mark.parametrize("damage", [b"{", b'{"value": {"__encrypted_data__": "x", "__encryption_version__": 1}}'],
                         ids=["no JSON", "no record"])
def test_a_damaged_generation_record_stops_revoke_all_and_names_the_repair(damage, elsewhere, tmp_path):
    from fastmcp import settings

    _dotenv(tmp_path, "# no store")
    issued = _issue(elsewhere, tmp_path)
    assert issued.returncode == 0, issued.stderr[-2000:]
    [record] = (settings.home / "oauth-sessions").glob("*generations*/*.json")
    record.write_bytes(damage)
    stopped = elsewhere("auth", "revoke", "--all", **OWNER)
    assert (stopped.returncode, stopped.stdout) == (1, ""), stopped
    assert f"delete the file {record}" in stopped.stderr, stopped.stderr
    record.unlink()
    listed = json.loads(elsewhere("auth", "sessions", "--json", **OWNER).stdout)["sessions"]
    assert [row["status"] for row in listed] == ["generation_revoked"]


@pytest.mark.parametrize("line", ["export FASTMCP_HOME={}", "fastmcp_home={}", "FASTMCP_HOME={}"])
@pytest.mark.parametrize("command", ["agenda", "sessions"])
def test_a_chosen_settings_file_names_the_store_in_every_spelling(line, command, elsewhere, tmp_path):
    """Every spelling that fastmcp reads wins over service.env."""
    chosen = tmp_path / "home" / "chosen.env"
    chosen.write_text(line.format(tmp_path / "other-store") + "\n", encoding="utf-8")
    if command == "agenda":
        result = elsewhere("agenda", FASTMCP_ENV_FILE="~/chosen.env")
        assert json.loads(result.stdout)["error"]["details"] == {"cause": "session_settings_differ"}
        assert (tmp_path / "other-store").exists()
    else:
        _dotenv(tmp_path, "# no store")
        assert _issue(elsewhere, tmp_path, FASTMCP_ENV_FILE="~/chosen.env").returncode == 0
        assert (tmp_path / "other-store").exists() and _sessions() == []


def test_a_service_that_reads_its_store_from_another_file_leaves_the_store_unknown(elsewhere, own_session, tmp_path):
    """The service follows a `FASTMCP_ENV_FILE` line of `service.env`; a store that is named beside it still wins."""
    _dotenv(tmp_path, "# no store")
    service_env = tmp_path / "service.env"
    named = "FASTMCP_HOME" in service_env.read_text(encoding="utf-8")
    with service_env.open("a", encoding="utf-8") as settings:
        settings.write(f"FASTMCP_ENV_FILE={tmp_path / 'fastmcp.env'}\n")
    results = {argv: elsewhere("auth", *argv, **OWNER) for argv in (("sessions",), ("revoke", "--", "x"))}
    issued, agenda = _issue(elsewhere, tmp_path), json.loads(elsewhere("agenda").stdout)
    said = [results["revoke", "--", "x"].stderr, issued.stderr, results["sessions",].stderr]
    assert results["sessions",].returncode == 0
    assert all(("sets FASTMCP_ENV_FILE" in text) is not named for text in said), said
    if named:
        assert issued.returncode == 0 and agenda == CENSUS, issued.stderr
        return
    assert issued.returncode == results["revoke", "--", "x"].returncode == 2 and not (tmp_path / "issued-token").exists()
    assert agenda["error"]["code"] == "LOCAL_SESSION_UNAVAILABLE" and "FASTMCP_ENV_FILE" in json.dumps(agenda), agenda
    home = str(tmp_path / "named-store")
    assert _issue(elsewhere, tmp_path, FASTMCP_HOME=home).returncode == 0


def test_an_exported_but_empty_store_counts_as_unset(elsewhere, own_session, tmp_path):
    """The service's store is used, not the current folder, which is what fastmcp makes of an empty home."""
    _dotenv(tmp_path, "# no store")
    agenda = elsewhere("agenda", FASTMCP_HOME="")
    assert (agenda.returncode, json.loads(agenda.stdout)) == (0, CENSUS), agenda.stderr[-2000:]
    issued = _issue(elsewhere, tmp_path, FASTMCP_HOME="")
    assert issued.returncode == 0, issued.stderr[-2000:]
    assert [record.session_id for record in _sessions()] == [json.loads(issued.stdout)["session_id"]]
    assert not (tmp_path / "project" / "oauth-sessions").exists()


@pytest.mark.parametrize("line", ["FASTMCP_HOME=data/fastmcp", "FASTMCP_HOME=~/fastmcp", "FASTMCP_HOME=",
                                  "FASTMCP_HOME=${HOME}/fastmcp", "FASTMCP_HOME='/srv/a$b'",
                                  "EVERMATTER_OAUTH_STORAGE_URL=https://storage.example"])
def test_a_store_that_only_the_service_can_place_stops_a_command_that_writes(line, elsewhere, tmp_path):
    """The service reads such a home from its own folder, and `auth` takes no shared storage from `service.env`."""
    _dotenv(tmp_path, "# no store")
    with (tmp_path / "service.env").open("a", encoding="utf-8") as settings:
        settings.write(f"{line}\n")
    before = sorted(tmp_path.rglob("oauth-sessions"))
    name = line.split("=")[0]
    for result in (_issue(elsewhere, tmp_path), _issue(elsewhere, tmp_path, FASTMCP_HOME=""),
                   elsewhere("auth", "revoke", "--all", **OWNER)):
        assert result.returncode == 2 and name in result.stderr and "service.env" in result.stderr, result
    assert not (tmp_path / "issued-token").exists() and sorted(tmp_path.rglob("oauth-sessions")) == before
    listed = elsewhere("auth", "sessions", **OWNER)
    assert listed.returncode == 0 and "service.env" in listed.stderr, listed
    if line in ("FASTMCP_HOME=data/fastmcp", "FASTMCP_HOME=${HOME}/fastmcp"):
        agenda = json.loads(elsewhere("agenda", FASTMCP_HOME="").stdout)
        assert agenda["error"]["code"] == "LOCAL_SESSION_UNAVAILABLE" and name in json.dumps(agenda), agenda


@pytest.mark.parametrize("line", ["FASTMCP_HOME=${XDG_DATA_HOME}/fastmcp", "EVERMATTER_OAUTH_STORAGE_URL=${SYNTHETIC_NAME}"])
def test_an_unused_store_line_that_needs_the_environment_stops_a_command_that_writes(line, elsewhere, tmp_path):
    """What the line means is unknown, so it counts as another store."""
    _dotenv(tmp_path, line)
    for result in (_issue(elsewhere, tmp_path), elsewhere("auth", "revoke", "--all", **OWNER)):
        assert result.returncode == 2 and line.split("=")[0] in result.stderr, result
    listed = elsewhere("auth", "sessions", **OWNER)
    assert listed.returncode == 0 and line.split("=")[0] in listed.stderr, listed
    assert not (tmp_path / "issued-token").exists()


def test_a_command_that_writes_needs_a_service_env_it_can_read(elsewhere, tmp_path):
    """A listing warns and goes on; a command that writes stops."""
    _dotenv(tmp_path, "# no store")
    damaged = tmp_path / "damaged.env"
    damaged.write_bytes(b"FASTMCP_HOME=\xff\n")
    for path in (damaged, tmp_path / "missing.env"):
        named = {**OWNER, "EVERMATTER_SERVICE_ENV": str(path)}
        for result in (_issue(elsewhere, tmp_path, EVERMATTER_SERVICE_ENV=str(path)),
                       elsewhere("auth", "revoke", "--all", **named), elsewhere("auth", "revoke", "--", "x", **named)):
            assert result.returncode == 2 and str(path) in result.stderr, result
        listed = elsewhere("auth", "sessions", **named)
        assert listed.returncode == 0 and str(path) in listed.stderr, listed
        assert not (tmp_path / "issued-token").exists()
        home = str(tmp_path / "named-store")
        issued = _issue(elsewhere, tmp_path, f"token-{path.stem}", EVERMATTER_SERVICE_ENV=str(path), FASTMCP_HOME=home)
        assert issued.returncode == 0, issued.stderr[-2000:]
