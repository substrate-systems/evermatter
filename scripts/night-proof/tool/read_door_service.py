"""Launch the installed manager, worker, engine and door inside the private replay namespace."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx
from evermatter import local_ingress
from evermatter.auth_sessions import SessionAuthority, SessionIdentity

ISSUER = "https://memory.example"
SIGNING_KEY = "replay-only-signing-key"
REST_KEY = "replay-only-rest-key"
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
DAEMON = """
import sys
from evermatter import service_manager
service_manager.verify_systemd_identity = lambda unit: {"unit": unit}
raise SystemExit(service_manager.main(sys.argv[1:]))
"""


def free_port() -> int:
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def result_of(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC result of one MCP reply, whichever way the transport framed it."""
    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        text = next(line[len("data: "):] for line in text.splitlines() if line.startswith("data: "))
    return json.loads(text)["result"]


class Service:
    def __init__(self, root: Path, python: Path, environment: dict[str, str], diagnostics: Path):
        self.root, self.python = root, python
        self.runtime_dir = Path(tempfile.mkdtemp(prefix="ds-", dir="/srv/tmp"))
        self.home = root / "auth-home"
        self.log = diagnostics / "service.log"
        self.environment = {
            **environment,
            "FASTMCP_HOME": str(self.home),
            "XDG_CONFIG_HOME": str(root / "config"),
            "EVERMATTER_LOG_DIR": str(root / "logs"),
            "EVERMATTER_CALL_LEDGER_DIR": str(root / "ledger"),
            "EVERMATTER_BASE_URL": ISSUER,
            "GITHUB_CLIENT_ID": "fixture-client",
            "GITHUB_CLIENT_SECRET": "fixture-secret",
            "EVERMATTER_GITHUB_USERNAME": "fixture-owner",
            "EVERMATTER_GITHUB_USER_ID": "42",
            "EVERMATTER_JWT_SIGNING_KEY": SIGNING_KEY,
            "EVERMATTER_REST_API_KEY": REST_KEY,
            "EVERMATTER_DISABLE_EMBEDDINGS": "1",
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
            "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_READ_ENGINE": "on",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": tempfile.gettempdir(),
        }
        self.process: subprocess.Popen | None = None

    # -- the processes ------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Start the service. The replay supervises readiness and the deadline."""
        self.port, self.local_port = free_port(), free_port()
        with self.log.open("a") as log:
            self.process = subprocess.Popen(
                [self.python, "-IB", "-c", DAEMON, "serve", "--runtime-dir", self.runtime_dir, "--worker-python", self.python,
                 "--unit-name", "read-door-test", "--port", str(self.port)],
                env={**self.environment, "EVERMATTER_LOCAL_PORT": str(self.local_port)},
                stdout=log, stderr=log, start_new_session=True,
            )

    def stop(self) -> None:
        """End the isolated manager. The PID namespace reaps anything it leaves."""
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(16)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(3)

    def status(self, seconds: float = 2) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
            control.settimeout(seconds)
            control.connect(str(self.runtime_dir / "control.sock"))
            control.sendall(b'{"command": "status"}\n')
            with control.makefile("rb") as lines:
                return json.loads(lines.readline())

    # -- the callers --------------------------------------------------------------------------------------------

    def authority(self, *, local: bool = True) -> SessionAuthority:
        return SessionAuthority.local(
            directory=self.home / "oauth-sessions", signing_root=SIGNING_KEY,
            issuer=local_ingress.LOCAL_ISSUER if local else ISSUER,
            audience=local_ingress.LOCAL_AUDIENCE if local else f"{ISSUER}/mcp",
        )

    def token(self, *, local: bool = True) -> str:
        """A session's bearer: the owner's at the local listener, or a remote one, which this vault binds to nobody."""
        scopes = list(local_ingress.LOCAL_SCOPES) if local else ["exomem:read", "exomem:write"]
        return asyncio.run(self.authority(local=local).issue(
            client_id="read-door-test", scopes=scopes,
            identity=SessionIdentity(github_user_id=42, github_login="fixture-owner")))[0]

    def ask(self, method: str, url: str, seconds: float = 120, **request: Any) -> httpx.Response:
        """One whole reply, or a ``TimeoutError`` that names the call. The limit is on the whole call: each ping of an
        event stream would start a limit on a single read again."""
        async def whole() -> httpx.Response:
            async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=None, trust_env=False) as client:
                return await client.request(method, url, **request)

        return asyncio.run(whole())
