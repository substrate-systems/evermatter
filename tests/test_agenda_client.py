"""`evermatter agenda`: a scheduled script's one call for the whole agenda, through the running service's listener.

A loopback listener stands in for the service here, answering as each case needs; the end-to-end test in
`test_local_ingress_e2e.py` runs the real service.
"""

from __future__ import annotations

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


@pytest.mark.parametrize("cause", ["no_token_file", "token_file_unreadable", "token_empty", "no_port"])
def test_each_listener_miss_names_its_cause(cause, listener, local, tmp_path, monkeypatch, capsys):
    """A script told only "unreachable" cannot tell a missing setting from a stopped service."""
    local(listener.server_address[1])
    if cause == "no_token_file":
        monkeypatch.delenv("EVERMATTER_LOCAL_TOKEN_FILE")
    elif cause == "token_file_unreadable":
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
    """The census CLI must not bind or open a vault from the script's process; importing vault code is the first step."""
    sentinel = tmp_path / "no-vault-here"
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("EVERMATTER_", "EXOMEM_", "KB_MCP_", "KB_"))
    }
    environment.update(EVERMATTER_VAULT_PATH=str(sentinel), EVERMATTER_SERVICE_ENV=str(tmp_path / "none.env"))
    result = subprocess.run(
        [sys.executable, "-X", "importtime", "-m", "evermatter", "agenda"],
        capture_output=True, text=True, env=environment, cwd=tmp_path, timeout=120,
    )
    assert result.returncode == 1, result.stderr[-2000:]
    assert json.loads(result.stdout)["error"]["details"] == {"cause": "no_token_file"}
    loaded = {line.rsplit("|", 1)[-1].strip() for line in result.stderr.splitlines() if "|" in line}
    assert "evermatter.agenda_client" in loaded
    heavy = sorted(name for name in loaded for module in _VAULT_MODULES
                   if name == f"evermatter.{module}" or name.startswith(f"evermatter.{module}."))
    assert heavy == []
    assert not sentinel.exists()
    assert Path(tmp_path).is_dir()
