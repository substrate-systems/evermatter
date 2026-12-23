"""A real managed service on a scratch store-mode vault, with the read engine and the read door beside the worker.

``Service`` runs ``evermatter.service_manager serve`` as the installed unit does: its ingress, its worker, its engine
and its door are the shipped processes. Three things differ from an installation: the release is a virtual
environment that borrows this interpreter's packages, the systemd identity is a stand-in, and the lease coordinator
runs in the test process.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sysconfig
import tempfile
import time
import tomllib
import venv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from evermatter import local_ingress, read_engine_client
from evermatter.auth_sessions import SessionAuthority, SessionIdentity

SOURCE = Path(__file__).resolve().parents[1]
ISSUER = "https://memory.example"
SIGNING_KEY = "read-door-service-signing-key"
REST_KEY = "read-door-owner-rest-key"
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
DAEMON = """
import sys
from evermatter import service_manager
service_manager.verify_systemd_identity = lambda unit: {"unit": unit}
raise SystemExit(service_manager.main(sys.argv[1:]))
"""


def make_release(directory: Path, engine: Path) -> Path:
    """A release directory: an interpreter that finds the package in isolated mode, with the engine beside it."""
    venv.create(directory, with_pip=False, symlinks=True)
    packages = next(directory.glob("lib/python*/site-packages"))
    (packages / "source.pth").write_text(f"{SOURCE / 'src'}\n{sysconfig.get_path('purelib')}\n")
    version = tomllib.loads((SOURCE / "pyproject.toml").read_text())["project"]["version"]
    metadata = packages / f"evermatter-{version}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: evermatter\nVersion: {version}\n")
    (directory / "bin" / read_engine_client.BINARY_NAME).symlink_to(engine)
    return directory / "bin" / "python"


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
    def __init__(self, root: Path, python: Path, environment: dict[str, str]):
        self.root, self.python = root, python
        self.runtime_dir = Path(tempfile.mkdtemp(prefix="ds-"))
        self.home = root / "auth-home"
        self.log = root / "service.log"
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
            "EVERMATTER_READ_ENGINE_MEMORY_MB": "256",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": tempfile.gettempdir(),
        }
        self.process: subprocess.Popen | None = None
        self.settings: dict[str, str] = {}

    # -- the processes ------------------------------------------------------------------------------------------

    def start(self, **settings: str) -> None:
        """Start the service and wait until it answers. ``settings`` adds to its environment."""
        self.port, self.local_port = free_port(), free_port()
        with self.log.open("a") as log:
            self.process = subprocess.Popen(
                [self.python, "-c", DAEMON, "serve", "--runtime-dir", self.runtime_dir, "--worker-python", self.python,
                 "--unit-name", "read-door-test", "--port", str(self.port)],
                env={**self.environment, "EVERMATTER_LOCAL_PORT": str(self.local_port), **settings},
                stdout=log, stderr=log, start_new_session=True,
            )
        self.until(lambda: self.get("/health/ready").status_code == 200, 120)

    def stop(self) -> None:
        """Stop the manager, then every process that it leaves, as the installed unit's control group does."""
        process, self.process = self.process, None
        if process is None:
            return
        process.terminate()
        try:
            process.wait(60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for number, seconds in ((signal.SIGTERM, 20), (signal.SIGKILL, 10)):
            for pid in self.left():
                os.kill(pid, number)
            deadline = time.monotonic() + seconds
            while self.left() and time.monotonic() < deadline:
                time.sleep(0.1)

    def left(self) -> list[int]:
        """The live processes that carry this service's private log directory in their environment."""
        mark, found = f"EVERMATTER_LOG_DIR={self.root / 'logs'}".encode(), []
        for entry in Path("/proc").glob("[0-9]*/environ"):
            try:
                if mark in entry.read_bytes().split(b"\0") and " Z " not in (entry.parent / "stat").read_text():
                    found.append(int(entry.parent.name))
            except OSError:
                continue
        return found

    def until(self, reached: Any, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            assert self.process.poll() is None, self.tail()
            try:
                if reached():
                    return
            except (httpx.HTTPError, OSError, KeyError, TypeError):
                pass
            assert time.monotonic() < deadline, self.tail()
            time.sleep(0.05)

    def tail(self) -> str:
        return self.log.read_text(errors="replace")[-6000:]

    def status(self) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
            control.settimeout(20)
            control.connect(str(self.runtime_dir / "control.sock"))
            control.sendall(b'{"command": "status"}\n')
            with control.makefile("rb") as lines:
                return json.loads(lines.readline())

    def state(self) -> Path:
        """The vault's private state directory. The suite's own state root differs from this service's."""
        return next((self.root / "state").glob("vault-*"))

    def door(self) -> dict[str, Any]:
        return self.status()["read_door"]

    def pid(self, process: str) -> int:
        """``door``, ``engine`` or ``worker``."""
        found = self.status()
        return found["worker_pid"] if process == "worker" else found[f"read_{process}"]["pid"]

    def run(self, code: str) -> Any:
        """What ``code`` prints as JSON, run by the release's interpreter with the service's own settings."""
        done = subprocess.run([self.python, "-c", code], env=self.environment, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.splitlines()[-1])

    def wait_for_door(self, seconds: float = 90) -> None:
        self.until(lambda: self.door()["ingress"]["advertised"]["tools"], seconds)

    def running(self, **settings: str) -> None:
        """Have the service run with these settings, and with its door ready when they switch it on."""
        if self.process is None or self.settings != settings:
            self.stop()
            self.start(**settings)
            self.settings = settings
        if "on" in settings.values():
            self.wait_for_door()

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

    def get(self, path: str) -> httpx.Response:
        return httpx.get(f"http://127.0.0.1:{self.port}{path}", timeout=10, trust_env=False)

    def post_mcp(
        self, tool: str, arguments: dict[str, Any], token: str, *, local: bool = True, **headers: str,
    ) -> httpx.Response:
        port = self.local_port if local else self.port
        return httpx.post(
            f"http://127.0.0.1:{port}/mcp", headers={**HEADERS, "authorization": f"Bearer {token}", **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
            timeout=60, trust_env=False)

    def through(self, call: Callable[[], Any]) -> tuple[Any, str]:
        """What ``call`` returns, and ``served`` or the reason why the door passed it on."""
        before = self.door()["ingress"]
        result = call()
        after = self.door()["ingress"]
        if after["served"] > before["served"]:
            return result, "served"
        return result, "+".join(
            reason for reason, count in after["passes"].items() if count > before["passes"].get(reason, 0))

    def mcp(self, tool: str, arguments: dict[str, Any], token: str, *, local: bool = True) -> dict[str, Any]:
        response = self.post_mcp(tool, arguments, token, local=local)
        assert response.status_code == 200, (response.status_code, response.text, self.tail())
        return result_of(response)["structuredContent"]

    def post_rest(self, command: str, arguments: dict[str, Any]) -> httpx.Response:
        return httpx.post(
            f"http://127.0.0.1:{self.port}/api/{command}", json=arguments,
            headers={"authorization": f"Bearer {REST_KEY}"}, timeout=60, trust_env=False)
