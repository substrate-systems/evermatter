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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from evermatter import local_ingress, read_engine_client
from evermatter.auth_sessions import SessionAuthority, SessionIdentity
from evermatter.command_surface import MCP_IDEMPOTENCY_META_KEY

SOURCE = Path(__file__).resolve().parents[1]
ISSUER = "https://memory.example"
SIGNING_KEY = "read-door-service-signing-key"
REST_KEY = "read-door-owner-rest-key"
#: How long a process of the service may take to become ready. A limit against a hang, not a measure of speed.
READY_SECONDS = 400
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
#: In the door's process alone, the keys of ``engine-fault.json`` replace the ones of each engine reply, while that file
#: is there. A test writes it to see what the door makes of an engine that is wrong.
FAULT_FILE = "engine-fault.json"
#: The pages that the door's release decision keeps back while this file is there, as if a rule closed them. A real rule
#: never leaves that to the decision alone: the engine answers no recall of a vault that hides a page, and the door looks
#: once more whether the rules moved while it decided.
CLOSED_FILE = "closed-pages.json"
#: What comes into place once the engine has answered and before the door decides, while this file is there: each path
#: with the one that it is moved from. The engine refuses a vault that has rules, so only then does the door decide by one.
MEANWHILE_FILE = "meanwhile.json"
#: Settings that the door's process alone starts with, while this file is there.
DOOR_SETTINGS_FILE = "door-settings.json"
FAULT = f"""
import dataclasses, json, os, pathlib, sys
if "evermatter.read_door_process" in sys.orig_argv:
    settings = pathlib.Path(__file__).with_name({DOOR_SETTINGS_FILE!r})
    if settings.exists():
        os.environ.update(json.loads(settings.read_text()))
    from evermatter import read_engine_client
    ask, fault = read_engine_client.ReadEngineClient.request, pathlib.Path(__file__).with_name({FAULT_FILE!r})
    closed, release, meanwhile = fault.with_name({CLOSED_FILE!r}), [], fault.with_name({MEANWHILE_FILE!r})
    def released(*args, **how):
        return release[0](*args, **how) - {{*(json.loads(closed.read_text()) if closed.exists() else ())}}
    def request(*args, **frame):
        from evermatter.governance import egress
        if not release:
            release.append(egress.release_among)
            egress.release_among = released
        answer = ask(*args, **frame)
        if answer.reply is not None and meanwhile.exists():
            for place, aside in json.loads(meanwhile.read_text()).items():
                if os.path.exists(aside):
                    os.rename(aside, place)
        if answer.reply is None or not fault.exists():
            return answer
        return dataclasses.replace(answer, reply={{**answer.reply, **json.loads(fault.read_text())}})
    read_engine_client.ReadEngineClient.request = request
"""
DAEMON = """
import sys
from evermatter import service_manager
service_manager.verify_systemd_identity = lambda unit: {"unit": unit}
raise SystemExit(service_manager.main(sys.argv[1:]))
"""


def make_release(directory: Path, engine: Path) -> Path:
    """A release directory: an interpreter that finds the package in isolated mode, with its engine."""
    venv.create(directory, with_pip=False, symlinks=True)
    packages = next(directory.glob("lib/python*/site-packages"))
    (packages / "source.pth").write_text(f"{SOURCE / 'src'}\n{sysconfig.get_path('purelib')}\n")
    (packages / "z_engine_fault.pth").write_text("import engine_fault\n")
    (packages / "engine_fault.py").write_text(FAULT)
    version = tomllib.loads((SOURCE / "pyproject.toml").read_text())["project"]["version"]
    metadata = packages / f"evermatter-{version}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: evermatter\nVersion: {version}\n")
    python = directory / "bin" / "python"
    installed = read_engine_client.engine_binary(python, version)
    installed.parent.mkdir(parents=True)
    installed.symlink_to(engine)
    return python


def free_ports() -> tuple[int, int]:
    """Two different free ports. One after the other, the system can give the same port twice, and the service then
    opens no local listener."""
    with socket.socket() as first, socket.socket() as second:
        for reservation in (first, second):
            reservation.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def result_of(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC result of one MCP reply, whichever way the transport framed it."""
    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        text = next(line[len("data: "):] for line in text.splitlines() if line.startswith("data: "))
    return json.loads(text)["result"]


def _any_route(advertised: dict[str, Any]) -> bool:
    """Whether a door asks for any request. Raises ``TypeError`` while there is none, which ``Service.until`` waits out."""
    return bool(advertised["tools"] or advertised["paths"])


class Service:
    def __init__(self, root: Path, python: Path, environment: dict[str, str]):
        self.root, self.python = root, python
        self.runtime_dir = Path(tempfile.mkdtemp(prefix="ds-"))
        self.home = root / "auth-home"
        self.log = root / "service.log"
        self.environment = {
            **environment,
            # The library that lets this Python share a store with the save core (`shared_store_sqlite.sh`).
            **{name: value for name, value in os.environ.items() if name == "LD_PRELOAD"},
            "FASTMCP_HOME": str(self.home),
            "XDG_CONFIG_HOME": str(root / "config"),
            "EVERMATTER_CONFIG_PATH": str(root / "config.json"),  # never the machine's own
            "EVERMATTER_LOG_DIR": str(root / "logs"),
            "EVERMATTER_DISABLE_QUERY_LOG": "",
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
        self.port, self.local_port = free_ports()
        with self.log.open("a") as log:
            self.process = subprocess.Popen(
                [self.python, "-c", DAEMON, "serve", "--runtime-dir", self.runtime_dir, "--worker-python", self.python,
                 "--unit-name", "read-door-test", "--port", str(self.port)],
                env={**self.environment, "EVERMATTER_LOCAL_PORT": str(self.local_port), **settings},
                stdout=log, stderr=log, start_new_session=True,
            )
        self.until(lambda: self.get("/health/ready").status_code == 200, READY_SECONDS)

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
        """The live processes of this service: its private log directory is in their environment, or, for an engine, which
        gets no setting of the service, its release is in their command."""
        mark, found = f"EVERMATTER_LOG_DIR={self.root / 'logs'}".encode(), []
        release = f"{self.python.parents[1]}/".encode()
        for entry in Path("/proc").glob("[0-9]*/environ"):
            try:
                ours = mark in entry.read_bytes().split(b"\0") or (entry.parent / "cmdline").read_bytes().startswith(release)
                if ours and " Z " not in (entry.parent / "stat").read_text():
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
        """What each process of the service wrote last, and what the manager says of them."""
        found = []
        for log in (self.log, *sorted((self.root / "logs").glob("*.log"))):
            lines = log.read_text(errors="replace").splitlines()[-15:] if log.exists() else []
            found += [f"== {log.name}", *(f"{line[:250]} ... {line[-250:]}" if len(line) > 500 else line for line in lines)]
        try:
            return "\n".join([*found, "== status", json.dumps(self.status())])
        except (OSError, ValueError) as error:
            return "\n".join([*found, f"== no status: {error!r}"])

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
        done = subprocess.run([self.python, "-c", code], env=self.environment, capture_output=True, text=True, check=False,
                              timeout=READY_SECONDS)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.splitlines()[-1])

    def fault(self, keys: dict[str, Any] | None) -> None:
        """Make the engine wrong in these keys of every reply, or right again."""
        self._plant(FAULT_FILE, keys)

    def closed(self, pages: list[str] | None) -> None:
        """Have the door's release decision keep back these pages, or none that it lets go by itself."""
        self._plant(CLOSED_FILE, pages)

    @contextmanager
    def meanwhile(self, moves: dict[Path, Path]) -> Iterator[None]:
        """Have each path of ``moves`` come from the other one after the engine's next answer, until the block ends."""
        self._plant(MEANWHILE_FILE, {str(place): str(aside) for place, aside in moves.items()})
        try:
            yield
        finally:
            self._plant(MEANWHILE_FILE, None)
            for place, aside in moves.items():
                if place.exists():
                    place.rename(aside)

    def door_settings(self, settings: dict[str, str] | None) -> None:
        """Give the next door that starts settings that its worker does not have, or the worker's again."""
        self._plant(DOOR_SETTINGS_FILE, settings)

    def _plant(self, name: str, content: dict[str, Any] | list[str] | None) -> None:
        file = next(self.python.parents[1].glob("lib/python*/site-packages")) / name
        file.unlink(missing_ok=True) if content is None else file.write_text(json.dumps(content))

    def shadow(self, command: str = "read_memory") -> dict[str, Any]:
        """What the service's status says of one command in shadow."""
        return self.door()["door"]["shadow"][command]

    def wait_for_door(self, seconds: float = READY_SECONDS) -> None:
        self.until(lambda: _any_route(self.door()["ingress"]["advertised"]), seconds)

    def running(self, **settings: str) -> None:
        """Have the service run with these settings, and with its door ready when they switch it on."""
        if self.process is None or self.settings != settings:
            self.stop()
            self.start(**settings)
            self.settings = settings
        if any(name.startswith("EVERMATTER_READ_DOOR_") and value == "on" for name, value in settings.items()):
            self.wait_for_door()
        if "shadow" in settings.values():
            self.until(lambda: _any_route(self.door()["ingress"]["shadow"]["advertised"]), READY_SECONDS)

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

        try:
            return asyncio.run(whole())
        except TimeoutError as error:
            raise TimeoutError(f"no whole reply to {method} {url} within {seconds} s\n{self.tail()}") from error

    def get(self, path: str) -> httpx.Response:
        return self.ask("GET", f"http://127.0.0.1:{self.port}{path}", 30)

    def post_mcp(
        self, tool: str, arguments: dict[str, Any], token: str, *, local: bool = True, key: str | None = None,
        **headers: str,
    ) -> httpx.Response:
        port = self.local_port if local else self.port
        return self.ask(
            "POST", f"http://127.0.0.1:{port}/mcp", headers={**HEADERS, "authorization": f"Bearer {token}", **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": tool, "arguments": arguments, **({"_meta": {MCP_IDEMPOTENCY_META_KEY: key}} if key else {})}})

    def through(self, call: Callable[[], Any]) -> tuple[Any, str]:
        """What ``call`` returns, and ``served`` or the reason why the door passed it on."""
        before = self.door()["ingress"]
        result = call()
        after = self.door()["ingress"]
        if after["served"] > before["served"]:
            return result, "served"
        return result, "+".join(
            reason for reason, count in after["passes"].items() if count > before["passes"].get(reason, 0))

    def mcp(
        self, tool: str, arguments: dict[str, Any], token: str, *, local: bool = True, key: str | None = None,
    ) -> dict[str, Any]:
        response = self.post_mcp(tool, arguments, token, local=local, key=key)
        assert response.status_code == 200, (response.status_code, response.text, self.tail())
        result = result_of(response)
        assert "structuredContent" in result, (result, self.tail())
        return result["structuredContent"]

    def post_rest(self, command: str, arguments: dict[str, Any], **headers: str) -> httpx.Response:
        return self.ask(
            "POST", f"http://127.0.0.1:{self.port}/api/{command}", json=arguments,
            headers={"authorization": f"Bearer {REST_KEY}", **headers})
