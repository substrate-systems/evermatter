"""The arms: the same vault, served in each of the ways that are compared, and one way to ask them all.

`make` gives an arm over a laid-out vault. Every process that serves the user is started with ``box.popen``. What an
installation has outside the user's own processes stays outside the box too: the coordinator of the writer lease runs
in the process that measures.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .box import REPOSITORY, WORK, moment

NAMES = ("cell", "cell-lean", "worker", "worker-lean", "service", "mix", "engine")
#: The form of the vault that each arm serves.
MODES = {name: "files" if name.startswith("cell") else "store" for name in NAMES}
MIB = 1 << 20
ENGINE_MEMORY_MB, DOOR_MEMORY_MB = 1024, 512
READY_SECONDS, ASK_SECONDS = 400, 180
#: A reply that names a wait is asked for again for this long.
SETTLE_SECONDS = 300
#: Why nobody can say which side answered a request: the product counts, and several callers asked at once.
SEVERAL = "several_callers"
#: Made up, as every credential of a measurement is.
LEASE, OPERATOR = "invented-credential-of-the-lease", "invented-credential-of-the-operator"
OPERATOR_SETTING = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
#: What the launcher proves to its worker that a request came in at the local port. Without a launcher the caller says it.
INGRESS_PROOF = "invented-proof-of-the-local-port"
#: What a process gets from the machine; every other setting is one that an arm names.
_INHERITED = ("PATH", "LANG", "LC_ALL", "TIKTOKEN_CACHE_DIR")
#: The settings of a process that say how it was configured, and those among them whose values no file repeats.
_SETTINGS = ("EVERMATTER_", "EXOMEM_", "KB_MCP_", "MALLOC_", "OMP_", "MKL_", "OPENBLAS_", "HF_", "TRANSFORMERS_",
             "TOKENIZERS_", "PYTHON", "LD_PRELOAD")
_SECRET = ("TOKEN", "SECRET", "_KEY", "PASSWORD")
#: Every reply of a cell names the cell. The replies of two cells are compared, so each arm gives this in place of its own id.
CELL_ID, SAME_CELL = "EVERMATTER_CLOUD_CELL_ID", "cell-user-cost-arm"
_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json",
            "mcp-protocol-version": "2025-11-25"}


def _short() -> Path:
    """A folder for sockets, with a short path, on a disk that a container sees too."""
    folder = WORK / "tmp"
    folder.mkdir(exist_ok=True)
    return folder


def service_of_the_tests() -> Any:
    """The module with which the tests start the real managed service. It lies beside the engine, in no package."""
    if (folder := str(REPOSITORY / "native")) not in sys.path:
        sys.path.append(folder)
    import read_door_service

    return read_door_service


def commit() -> str:
    return subprocess.run(["git", "-c", f"safe.directory={REPOSITORY}", "-C", REPOSITORY, "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def common(root: Path, model: Path) -> dict[str, str]:
    """What holds for every arm, whichever processes it has."""
    from . import encoder

    return {
        **{name: os.environ[name] for name in _INHERITED if name in os.environ},
        "HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
        "XDG_CONFIG_HOME": str(root / "home/.config"), "XDG_STATE_HOME": str(root / "home/.local/state"),
        "XDG_CACHE_HOME": str(root / "home/.cache"), "XDG_DATA_HOME": str(root / "home/.local/share"),
        "MALLOC_ARENA_MAX": "2", "EVERMATTER_ONNX_SHARE_WEIGHTS": "1", "EVERMATTER_DISABLE_RANKING": "1",
        "EVERMATTER_DISABLE_CLIP": "1", "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1", "PYTHONDONTWRITEBYTECODE": "1",
        **encoder.settings(model),
    }


def _matrix_bytes() -> str:
    """The passage matrix that the chart gives each cell."""
    import yaml

    chart = yaml.safe_load((REPOSITORY / "infra/helm/platform/values.yaml").read_text(encoding="utf-8"))
    share = chart["cellctl"]["cellResources"]["passageMatrixBudget"]
    if not share.endswith("Mi"):
        raise ValueError(f"the chart gives the passage matrix as {share!r}, not in Mi")
    return str(int(share[:-2]) * MIB)


def cell_id(root: Path) -> str:
    """An invented id for the cell at ``root``, as long as every other. The product binds a socket of this name that is one
    for the whole machine, and in a cluster each cell has a network of its own. Here the cells stand side by side."""
    return "cell-" + hashlib.sha256(str(root).encode()).hexdigest()[:len(SAME_CELL) - len("cell-")]


def cell(root: Path, model: Path) -> dict[str, str]:
    """The settings of a cell, as the memory profile and the chart give them, with an id of its own."""
    sys.path.insert(0, str(REPOSITORY / "scripts"))
    from cell_memory_profile import cell_environment

    from evermatter.cloud_cell import RESOURCE_POLICY_ENV

    machine = {name: os.environ[name] for name in _INHERITED if name in os.environ}
    found = cell_environment(root, encoder="onnx", base={**machine, RESOURCE_POLICY_ENV: "service-v1"})
    return {**found, **common(root, model), "HOME": found["HOME"], "EVERMATTER_PASSAGE_MATRIX_BYTES": _matrix_bytes(),
            CELL_ID: cell_id(root)}


def personal(root: Path, model: Path, lease_url: str) -> dict[str, str]:
    """The settings of a personal service on a store. Its owner is signed in: without that a store refuses every call."""
    fixture = service_of_the_tests()
    return {
        **common(root, model),
        "EVERMATTER_VAULT_PATH": str(root / "vault"), "EVERMATTER_STATE_ROOT": str(root / "state"),
        "EVERMATTER_LOG_DIR": str(root / "logs"), "EVERMATTER_CALL_LEDGER_DIR": str(root / "ledger"),
        "EVERMATTER_CONFIG_PATH": str(root / "config.json"), "EVERMATTER_REST_API_KEY": fixture.REST_KEY,
        "FASTMCP_HOME": str(root / "auth-home"), "EVERMATTER_BASE_URL": fixture.ISSUER,
        "EVERMATTER_JWT_SIGNING_KEY": fixture.SIGNING_KEY, "GITHUB_CLIENT_ID": "fixture-client",
        "GITHUB_CLIENT_SECRET": "fixture-secret", "EVERMATTER_GITHUB_USERNAME": "fixture-owner",
        "EVERMATTER_GITHUB_USER_ID": "42",
        "EVERMATTER_WRITER_LEASE_URL": lease_url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "user-cost", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": LEASE, "EVERMATTER_WRITER_LEASE_PREFERRED": "1",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(root / "leases"),
    }


class Coordinator:
    """The shipped lease coordinator on a loopback port, over the database that lies beside the vault."""

    def __init__(self, root: Path) -> None:
        import uvicorn

        from evermatter.lease_coordinator import create_app

        (root / "leases").mkdir(mode=0o700, exist_ok=True)
        # Match host/port listeners so asyncio enables TCP_NODELAY for this socket.
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        self._listener.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        self._server = uvicorn.Server(uvicorn.Config(
            create_app(database=root / "leases/coordinator.sqlite", bearer_token=LEASE, operator_token=OPERATOR),
            log_level="error", ws="none", lifespan="off", access_log=False))
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [self._listener]}, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 30
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the lease coordinator did not start")
            time.sleep(0.01)

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(10)
        self._listener.close()


def release(root: Path, engine: Path | None, model: Path, hook: Callable[[Path], None] | None) -> Path:
    """The interpreter of a release as an installation has one, with the encoder's module and without the tests' faults."""
    from . import encoder

    python = service_of_the_tests().make_release(root / "release", engine or Path("/nonexistent"))
    packages = next((root / "release").glob("lib/python*/site-packages"))
    for name in ("z_engine_fault.pth", "engine_fault.py"):
        (packages / name).unlink()
    if engine is None:
        next(path for path in (root / "release").rglob("*") if path.is_symlink() and not path.exists()).unlink()
    encoder.install(packages, model)
    if hook is not None:
        hook(packages)
    return python


# -- asking ----------------------------------------------------------------------------------------------------------


def error_of(reply: Any) -> dict[str, Any] | None:
    """The refusal in a reply, however deep its envelope is."""
    if isinstance(reply, dict):
        inner = reply.get("result", reply) if set(reply) == {"result"} else reply
        if isinstance(inner, dict) and isinstance(inner.get("error"), dict):
            return inner["error"]
    return None


def _name_alike(reply: Any, own: str) -> None:
    """Put `SAME_CELL` where a reply says which vault served it. Only the arm's own id goes: another one is a wrong reply."""
    if isinstance(reply, dict):
        for part in (reply, reply.get("result")):
            store = part.get("store") if isinstance(part, dict) else None
            if isinstance(store, dict) and store.get("vault_id") == own:
                store["vault_id"] = SAME_CELL


def settled(arm: Any, request: dict[str, Any], seconds: float = SETTLE_SECONDS) -> tuple[dict[str, Any], Counter[str]]:
    """The answer to ``request``, asked for again after each wait that a refusal names, and the refusals by code."""
    again: Counter[str] = Counter()
    until = time.monotonic() + seconds
    while True:
        answer = arm.ask(request)
        refusal = error_of(answer["reply"]) or {}
        wait = (refusal.get("retry") or {}).get("after_s")
        if answer["status"] != "refused" or wait is None or time.monotonic() + wait > until:
            return answer, again
        again[refusal.get("code") or "unnamed"] += 1
        time.sleep(wait)


def full(answer: dict[str, Any]) -> bool:
    """Whether an answer is a whole one. While a store warms, a search or a recall is answered, and says what it lacks."""
    if answer["status"] != "ok":
        return False
    reply = answer["reply"]
    if not isinstance(reply, dict):
        return True  # the engine's own answer to a read is what the door puts into a reply, and can be a text
    inner = reply["result"] if isinstance(reply.get("result"), dict) else reply
    step = inner.get("next_action")
    return not (inner.get("notice") or inner.get("warming") or inner.get("degraded")
                or isinstance(step, dict) and str(step.get("state")).endswith("warming"))


def answered(arm: Any, request: dict[str, Any], seconds: float = SETTLE_SECONDS,
             again: Counter[str] | None = None) -> dict[str, Any]:
    """The first whole answer to ``request``. ``again`` counts the refusals, and the answers that were not whole."""
    until = time.monotonic() + seconds
    while True:
        answer, refusals = settled(arm, request, max(0.0, until - time.monotonic()))
        if again is not None:
            again.update(refusals)
        if full(answer):
            return answer
        if answer["status"] != "ok" or time.monotonic() > until:
            raise RuntimeError(f"{request['tool']} got no whole answer: {json.dumps(answer['reply'])[:1500]}")
        if again is not None:
            again["not_whole"] += 1
        time.sleep(0.25)


class _Unix(http.client.HTTPConnection):
    """A connection to the private socket on which a managed worker listens."""

    def __init__(self, path: Path) -> None:
        super().__init__("127.0.0.1", timeout=ASK_SECONDS)
        self._path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class _Loopback(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class Client:
    """Calls of the public tools, each thread on a connection of its own, to a port or to a worker's socket."""

    def __init__(self, at: int | Path, headers: Mapping[str, str]) -> None:
        self.at, self._headers, self._mine = at, {**_HEADERS, **headers}, threading.local()

    def _open(self) -> http.client.HTTPConnection:
        link = _Unix(self.at) if isinstance(self.at, Path) else _Loopback("127.0.0.1", self.at, timeout=ASK_SECONDS)
        link.connect()
        return link

    def _send(self, method: str, path: str, body: bytes | None = None, client: str | None = None) -> tuple[int, str, bytes]:
        headers = {**self._headers, "user-agent": client} if client else self._headers
        for last in (False, True):
            link = getattr(self._mine, "link", None)
            fresh = link is None
            if fresh:
                link = self._mine.link = self._open()
            try:
                link.request(method, path, body, headers)
                got = link.getresponse()
                return got.status, got.getheader("content-type") or "", got.read()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                self._mine.link = None
                link.close()
                if fresh or last:  # a server may close a connection that was idle, and only such a call is sent again
                    raise
            except BaseException:
                self._mine.link = None
                link.close()
                raise
        raise AssertionError

    def get(self, path: str) -> tuple[int, Any]:
        status, _, content = self._send("GET", path)
        return status, json.loads(content) if content[:1] in (b"{", b"[") else None

    def call(self, tool: str, arguments: dict[str, Any], client: str | None = None) -> tuple[str, Any]:
        """``ok``, ``refused`` or ``failed``, and the reply's own content. The call comes from the ``client`` of this name."""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": arguments}}).encode()
        try:
            status, kind, content = self._send("POST", "/mcp", body, client)
        except (OSError, http.client.HTTPException) as error:
            return "failed", {"failure": repr(error)}
        text = content.decode(errors="replace")
        if status != 200:
            return "failed", {"failure": status, "said": text[:2000]}
        if kind.startswith("text/event-stream"):
            text = next((line[len("data: "):] for line in text.splitlines() if line.startswith("data: ")), "null")
        answer = json.loads(text) or {}
        result = answer.get("result") or {}
        if "structuredContent" not in result:
            return "refused" if result.get("isError") else "failed", answer
        reply = result["structuredContent"]
        return "refused" if result.get("isError") or error_of(reply) else "ok", reply


# -- what /proc says ---------------------------------------------------------------------------------------------------


def environment_of(pid: int) -> dict[str, str]:
    """The settings that a process was started with. A secret's value is not repeated."""
    found = {}
    for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
        name, _, value = entry.decode(errors="replace").partition("=")
        if name.startswith(_SETTINGS):
            found[name] = "(kept back)" if any(part in name for part in _SECRET) and value else value
    return dict(sorted(found.items()))


def command_of(pid: int) -> list[str]:
    return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")[:-1]


def switches(processes: Mapping[str, int]) -> dict[str, dict[str, Any]]:
    """What each running process was given: its settings, or for the engine, which gets none, its command line."""
    return {role: {"command": command_of(pid)} if role == "engine" else environment_of(pid)
            for role, pid in processes.items()}


def python_report(pid: int, packages: Path) -> dict[str, Any] | None:
    """What the encoder's module says of the process that it is in; it answers a signal."""
    from .encoder import MODULE

    answer = packages / f"{MODULE}.py.{pid}"
    answer.unlink(missing_ok=True)
    os.kill(pid, signal.SIGUSR2)
    deadline = time.monotonic() + 20
    while not answer.exists():
        if time.monotonic() > deadline:
            return None
        time.sleep(0.05)
    return json.loads(answer.read_text())


# -- the arms ----------------------------------------------------------------------------------------------------------


class Arm:
    """One way to serve the vault. The names of its methods and what they give are the contract of the three jobs."""

    def __init__(self, name: str, root: Path, model: Path, hook: Callable[[Path], None] | None) -> None:
        self.name, self.root, self.model, self.hook = name, root, model, hook
        self.log = root / "arm.log"

    def _lean(self) -> dict[str, str]:
        if not self.name.endswith("-lean"):
            return {}
        from . import lean

        return lean.settings(self.name)

    def processes(self) -> dict[str, int]:
        raise NotImplementedError

    def counts(self) -> dict[str, int] | None:
        """Under `rust`, how many requests Rust has answered so far; None for an arm with one side alone."""
        return None

    def vectors(self) -> dict[str, Any]:
        """The bytes that page vectors take in the process that searches, and what else it says of its memory."""
        packages = next((self.root / "release").glob("lib/python*/site-packages"))
        said = python_report(self.processes()["worker"], packages)
        if said is None or said["vectors"] is None:
            return {"held": None, "why": "the worker has not loaded its vectors, or did not answer"}
        return {"held": said["vectors"]["embedding"]["bytes"], "worker": said}

    def health(self) -> list[str]:
        """What of this arm is not as it should be, beyond the life of its processes."""
        return []

    def facts(self) -> dict[str, Any]:
        import importlib.metadata as versions

        return {"settings": switches(self.processes()), "python": platform.python_version(),
                "versions": {name: versions.version(name) for name in ("evermatter", "onnxruntime", "numpy", "fastmcp")},
                "engine_sha256": None}

    def tail(self) -> str:
        logs = [self.log, self.root / "service.log", *sorted((self.root / "logs").glob("*.log"))]
        return "\n".join(f"== {log.name}\n{log.read_text(errors='replace')[-3000:]}" for log in logs if log.exists())


class Worker(Arm):
    """The worker alone: as a cell's container starts it, or as the launcher of a personal service starts it."""

    process: Any = None
    coordinator: Coordinator | None = None
    runtime: Path | None = None

    def environment(self) -> dict[str, str]:
        from evermatter.service_ingress import INGRESS_KEY_ENV

        if MODES[self.name] == "files":
            return cell(self.root, self.model)
        self.coordinator = Coordinator(self.root)
        return {**personal(self.root, self.model, self.coordinator.url), INGRESS_KEY_ENV: INGRESS_PROOF}

    def headers(self, environment: Mapping[str, str]) -> dict[str, str]:
        """What a call carries: the cell's token, or what the launcher gives to a call at its local port."""
        if MODES[self.name] == "files":
            return {"authorization": f"Bearer {environment['EVERMATTER_CLOUD_CELL_TOKEN']}"}
        from evermatter.service_ingress import INGRESS_PROOF_HEADER, INGRESS_STAMP_HEADER

        signed = object.__new__(service_of_the_tests().Service)  # only its way to sign a session in, which needs the folder alone
        signed.home = self.root / "auth-home"
        return {"authorization": f"Bearer {signed.token()}", INGRESS_STAMP_HEADER.decode(): "local",
                INGRESS_PROOF_HEADER.decode(): INGRESS_PROOF}

    def start(self, box: Any) -> None:
        python = release(self.root, None, self.model, self.hook)
        environment = {**self.environment(), **self._lean()}
        (self.root / "tmp").mkdir(exist_ok=True)
        port = service_of_the_tests().free_port()
        if MODES[self.name] == "files":
            at: int | Path = port
            command = ["evermatter", "--transport", "http", "--host", "127.0.0.1", "--port", port]
        else:
            self.runtime = Path(tempfile.mkdtemp(prefix="w-", dir=_short()))  # a socket's path has a hundred characters
            at = self.runtime / "worker.sock"
            command = ["exomem.service_manager", "worker", "--socket", at, "--host", "127.0.0.1", "--port", port]
        self.client = Client(at, self.headers(environment))
        with self.log.open("a") as log:
            self.process = box.popen([python, "-I", "-m", *command], env=environment, stdout=log, stderr=log, cwd=self.root,
                                     start_new_session=True)
        deadline = time.monotonic() + READY_SECONDS
        while True:
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"{self.name} did not become ready\n{self.tail()}")
            try:
                if self.client.get("/health/ready")[0] == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.05)

    def processes(self) -> dict[str, int]:
        return {"worker": self.process.pid}

    def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        status, reply = self.client.call(request["tool"], request["arguments"], request.get("client"))
        if MODES[self.name] == "files":
            _name_alike(reply, cell_id(self.root))
        return {"status": status, "by": "python", "why": None, "reply": reply}

    def stop(self) -> None:
        process, self.process = self.process, None
        try:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(90)  # it hands its store over first
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            if self.coordinator is not None:
                self.coordinator.close()
                self.coordinator = None
            if self.runtime is not None:
                shutil.rmtree(self.runtime, ignore_errors=True)


class Managed(Arm):
    """The real managed service: launcher and worker, and for `mix` the door and the engine as well."""

    MIX = {"EVERMATTER_READ_ENGINE": "on", "EVERMATTER_SAVE_CORE_ADD_OBSERVATION": "on",
           **{f"EVERMATTER_READ_DOOR_{command}": "on"
              for command in ("READ_MEMORY", "RECORD_MEMORY", "ASK_MEMORY", "ACTIVATE_CONTEXT")}}

    def __init__(self, name: str, root: Path, model: Path, hook: Any, engine: Path | None, engine_memory_mb: int,
                 door_memory_mb: int) -> None:
        super().__init__(name, root, model, hook)
        self.mixed = name == "mix"
        if self.mixed and engine is None:
            raise ValueError("the arm `mix` needs the engine's program")
        self.engine = Path(engine).resolve() if self.mixed else None
        self.memory = {"EVERMATTER_READ_ENGINE_MEMORY_MB": str(engine_memory_mb),
                       "EVERMATTER_READ_DOOR_MEMORY_MB": str(door_memory_mb)}
        self._lock, self._inside, self._crowded = threading.Lock(), 0, False
        #: The counters as the last request that was alone left them, by what they count.
        self._seen: dict[Callable[[], Any], Any] = {}
        self.service: Any = None
        self.coordinator: Coordinator | None = None

    def start(self, box: Any) -> None:
        read_door_service = service_of_the_tests()
        tempfile.tempdir = str(_short())  # there the service makes its folder for sockets
        python = release(self.root, self.engine, self.model, self.hook)
        self.coordinator = Coordinator(self.root)
        off = {"EVERMATTER_READ_ENGINE": "off"}
        settings = {**personal(self.root, self.model, self.coordinator.url), **(
            {**self.MIX, **self.memory} if self.mixed else off)}

        class Boxed(read_door_service.Service):
            """The tests' service, with its processes in the box and without what it adds for tests."""

            def start(self, **more: str) -> None:
                self.port, self.local_port = read_door_service.free_port(), read_door_service.free_port()
                with self.log.open("a") as log:
                    self.process = box.popen(
                        [self.python, "-c", read_door_service.DAEMON, "serve", "--runtime-dir", self.runtime_dir,
                         "--worker-python", self.python, "--unit-name", "user-cost", "--port", self.port],
                        env={**self.environment, "EVERMATTER_LOCAL_PORT": str(self.local_port), **more},
                        stdout=log, stderr=log, start_new_session=True)
                self.until(lambda: self.get("/health/ready").status_code == 200, READY_SECONDS)

        self.service = Boxed(self.root, python, settings)
        for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_READ_ENGINE_MEMORY_MB"):
            self.service.environment.pop(name, None)
        # The service's own values for tests give way to those of the arm.
        self.service.environment.update({name: value for name, value in settings.items()
                                         if name.startswith(("EVERMATTER_READ_", "TMPDIR", "XDG_"))})
        (self.root / "tmp").mkdir(exist_ok=True)
        self.service.start()
        if self.mixed:
            self.service.wait_for_door()
        self.client = Client(self.service.local_port, {"authorization": f"Bearer {self.service.token()}"})
        self.public = Client(self.service.port, {})

    def processes(self) -> dict[str, int]:
        found = self.service.status()
        roles = {"launcher": self.service.process.pid, "worker": found["worker_pid"]}
        for role in ("door", "engine") if self.mixed else ():
            roles[role] = (found.get(f"read_{role}") or {}).get("pid")
        return {role: pid for role, pid in roles.items() if pid is not None}

    def _saves(self) -> Counter[tuple[str, str]]:
        """The saves so far, by who made them and why Python did."""
        from evermatter import save_route

        _, said = self.public.get("/metrics.json")
        return Counter({(entry["labels"]["by"], entry["labels"].get("reason", "")): int(entry["value"])
                        for entry in said["counters"] if entry["name"] == save_route.SAVES_METRIC})

    def _door(self) -> dict[str, Any]:
        return self.service.door()["ingress"]

    def ask(self, request: dict[str, Any], *, later: bool = False) -> dict[str, Any]:
        """Reading the counters takes time and a processor. So the answer says when it came, before they are read, and with
        ``later`` it has no ``by`` and ``why`` but a function ``who`` that reads them."""
        if not self.mixed:
            status, reply = self.client.call(request["tool"], request["arguments"], request.get("client"))
            return {"status": status, "by": "python", "why": None, "reply": reply}
        count, tell = (self._saves, self._saved) if request["tool"] == "add_observation" else (self._door, self._served)
        with self._lock:
            self._inside += 1
            self._crowded = self._crowded or self._inside > 1
            if self._crowded:
                self._seen.clear()
            alone = not self._crowded
        try:
            # The counters are of all callers together, so only a call that was alone from end to end can read them.
            if alone and count not in self._seen:
                self._seen[count] = count()
            before = self._seen.get(count) if alone else None
            status, reply = self.client.call(request["tool"], request["arguments"], request.get("client"))
            answer = {"status": status, "reply": reply, "end": moment()}

            def who() -> tuple[str | None, str | None]:
                if before is None or self._crowded:
                    return None, SEVERAL
                after = count()
                with self._lock:
                    if self._crowded:
                        return None, SEVERAL
                    self._seen[count] = after
                return tell(before, after)

            if later:
                return {**answer, "who": who}
            by, why = who()
            return {**answer, "by": by, "why": why}
        finally:
            with self._lock:
                self._inside -= 1
                self._crowded = self._crowded and self._inside > 0

    @staticmethod
    def _saved(before: Counter, after: Counter) -> tuple[str | None, str | None]:
        new = after - before
        if any(by == "core" for by, _ in new):
            return "rust", None
        return "python", "+".join(sorted(reason for _, reason in new)) or None

    @staticmethod
    def _served(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, str | None]:
        if after["served"] > before["served"]:
            return "rust", None
        # A request that the door was never offered has no reason: Python alone serves its tool.
        return "python", "+".join(reason for reason, count in after["passes"].items()
                                  if count > before["passes"].get(reason, 0)) or None

    def counts(self) -> dict[str, int] | None:
        """What Rust answered so far, reads and saves, and under `pass <reason>` what it gave back to Python."""
        if not self.mixed:
            return None
        door, saves = self._door(), self._saves()
        found = Counter({"rust": door["served"] + sum(count for (by, _), count in saves.items() if by == "core")})
        found.update({f"pass {reason}": count for reason, count in door["passes"].items()})
        for (by, reason), count in saves.items():
            if by != "core":
                found[f"pass {reason}"] += count
        return dict(found)

    def vectors(self) -> dict[str, Any]:
        """Both sides hold vectors in `mix`: ``held`` is their sum, and each side stands beside it."""
        found = super().vectors()
        if self.mixed:
            resident = ((self.service.status()["read_engine"] or {}).get("engine") or {}).get("resident") or {}
            engine = (resident.get("page_vectors") or {}).get("bytes")
            sides = {"worker_bytes": found["held"], "engine_bytes": engine, "engine": resident}
            known = [size for size in (found["held"], engine) if size is not None]
            found = {**found, **sides, "held": sum(known) if known else None}
        return found

    def health(self) -> list[str]:
        if not self.mixed:
            return []
        said, wrong = self.service.status(), []
        for name in ("read_engine", "read_door"):
            part = said.get(name) or {}
            if part.get("state") != "healthy":
                wrong.append(f"{name} is {part.get('state')}: {part.get('reason')}")
            if part.get("restarts"):
                wrong.append(f"{name} began anew: {part.get('restarts_by_reason')}")
        resting = ((said.get("read_door") or {}).get("ingress") or {}).get("resting")
        rested = [reason for reason in (((said.get("read_door") or {}).get("ingress") or {}).get("passes") or {})
                  if reason == "resting"]
        if resting or rested:
            wrong.append(f"the door rested: {resting or 'and was asked again'}")
        return wrong

    def facts(self) -> dict[str, Any]:
        found = super().facts()
        if self.engine is not None:
            found["engine_sha256"] = hashlib.sha256(self.engine.read_bytes()).hexdigest()
        return found

    def stop(self) -> None:
        try:
            if self.service is not None:
                self.service.stop()
                shutil.rmtree(self.service.runtime_dir, ignore_errors=True)
        finally:
            if self.coordinator is not None:
                self.coordinator.close()
                self.coordinator = None

    def tail(self) -> str:
        return super().tail() if self.service is None else self.service.tail()


def make(name: str, root: Path, *, engine: Path | None = None, hook: Callable[[Path], None] | None = None,
         model: Path | None = None, engine_memory_mb: int = ENGINE_MEMORY_MB,
         door_memory_mb: int = DOOR_MEMORY_MB) -> Any:
    """The arm ``name`` over the laid-out vault ``root``. `engine` alone is made elsewhere: it replays a recording.

    ``hook`` gets the site-packages of the release once, before anything starts. ``model`` is the encoder's folder; the
    small one is taken without it."""
    from . import encoder

    if name == "engine":
        raise ValueError("the arm `engine` is user_cost.replay.ReplayArm: it needs a recording, not a vault")
    if name not in NAMES:
        raise ValueError(f"there is no arm {name!r}")
    model = encoder.small() if model is None else Path(model)
    if name in ("service", "mix"):
        return Managed(name, Path(root), model, hook, engine, engine_memory_mb, door_memory_mb)
    return Worker(name, Path(root), model, hook)
