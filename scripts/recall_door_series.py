#!/usr/bin/env python3
"""Time the core read doors of a served Evermatter, paired against a reference release.

Each run starts two served services on one runner, the reference and the candidate, and
times one door on both in alternating pairs. A door is one way a client reaches a core
read: an MCP tool over HTTP, or the Claude Code hook's per-prompt session fetch, run as a
client runs it. The verdict is a tail test: the share of each arm's calls above the
reference arm's own p95 in the same run (design D2 of keep-recall-under-its-bar-once-met).

This file is the instrument. An armed door runs it, with its profile, cases and bars, from
the door's `recall-ratchet/<door>` tag, and takes only the service and the hook script
from the candidate. It therefore imports nothing from `evermatter`: it reaches a service
through the CLI, HTTP and the hook script only, so an internal refactor cannot break an
armed instrument. The base page corpus is the one exception: `synth_vault` writes it in the
reference arm's own interpreter, because it reads that release's registries.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import http.client
import http.server
import json
import math
import os
import posixpath
import random
import secrets
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Run with `python -I`, the instrument puts only its own directory on the path, never the caller's.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from release_arm import (  # noqa: E402
    MeasurementRefused,
    extract_release,
    latest_release_tag,
    prepare_tag_runtime,
)

ROOT = Path(__file__).resolve().parents[1]
PROFILE_FILE = "benchmarks/recall-doors/profile.json"
CONTRACT_FILE = "src/evermatter/request_latency_contract.json"
PROFILE_PATH = ROOT / PROFILE_FILE
CONTRACT_PATH = ROOT / CONTRACT_FILE
SERIES_REFERENCE = "recall-door-series"
HOOK_SCRIPT = Path("src/evermatter/_hooks/evermatter_retrieve_nudge.py")
#: The hook's own budget constant, read from the instrument tree's hook script.
HOOK_BUDGET_NAME = "SESSION_CONTEXT_BUDGET_SECONDS"
#: The candidate's hook reads this override; the series extends the budget so a slow fetch is timed, not cut off.
HOOK_BUDGET_ENV = "EVERMATTER_RETRIEVE_SESSION_BUDGET_SECONDS"
#: The verdicts the spec fixes; nothing else reads as a verdict.
MET, MISSED, UNKNOWN = "met", "missed", "unknown"
VERDICTS = (MET, MISSED, UNKNOWN)
#: The read engine switch of the served service (design D1); unset means the service default.
READ_ENGINES = ("off", "shadow", "on")
SCHEMA_VERSION = 1
#: The harness files of the instrument; a harness-only re-arm may change these and nothing else (design D3).
HARNESS_FILES = ("scripts/recall_door_series.py", "scripts/synth_vault.py", "scripts/release_arm.py")
#: The service's documented error code for a search index that is still warming (find.py).
WARMING_CODE = "RETRIEVAL_INDEX_WARMING"
#: Exit status of a local run: every judged door met, any door missed, any door unknown.
EXIT_MET, EXIT_MISSED, EXIT_UNKNOWN = 0, 1, 2


# --- The instrument: contract, profile and cases ------------------------------


def load_instrument(root: Path = ROOT) -> dict[str, Any]:
    """Everything that judges a door, read from one tree: its contract block, profile and hook budget."""
    contract = json.loads((root / CONTRACT_PATH.relative_to(ROOT)).read_text(encoding="utf-8"))
    series = contract["references"][SERIES_REFERENCE]
    paired = contract["references"][series["paired_from"]]["paired"]
    bars = {bar["id"]: bar for bar in contract["bars"]}
    profile = json.loads((root / PROFILE_PATH.relative_to(ROOT)).read_text(encoding="utf-8"))
    return {
        "root": root,
        "contract_revision": contract["revision"],
        "series": series,
        "doors": {door["id"]: door for door in series["doors"]},
        # D2: the 1.1 factor and the 0.95 level are the existing paired method's own values.
        "factor": paired["margin"],
        "confidence": paired["confidence"],
        "bars": bars,
        "profile": profile,
        "hook_budget_seconds": hook_budget_constant(root / HOOK_SCRIPT),
        "digest": instrument_digest(tree_reader(root)),
    }


def hook_budget_constant(script: Path) -> float | None:
    """The hook's session budget, parsed from its source; the instrument never imports the hook."""
    try:
        tree = ast.parse(script.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == HOOK_BUDGET_NAME
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float))):
            return float(node.value.value)
    return None


def tree_reader(root: Path) -> Callable[[str], bytes | None]:
    """Read a repository-relative file from the tree at `root`; None when it is absent."""
    return lambda relative: (root / relative).read_bytes() if (root / relative).is_file() else None


def instrument_data_files(read: Callable[[str], bytes | None]) -> tuple[str, ...]:
    """The data that judges a door: the door profile and the reference profile and cases it names."""
    profile = json.loads(read(PROFILE_FILE) or b"{}")
    base = posixpath.dirname(PROFILE_FILE)
    named = (profile.get(key) for key in ("reference_profile", "case_file"))
    return (PROFILE_FILE, *(posixpath.normpath(posixpath.join(base, name)) for name in named if name))


def instrument_digest(read: Callable[[str], bytes | None]) -> str:
    """One digest over the harness, the contract and the data that judge a door, so a verdict names its instrument.

    The release cut recomputes it from the armed commit with this same function, so the two never drift apart.
    """
    digest = hashlib.sha256()
    for relative in (*HARNESS_FILES, CONTRACT_FILE, *instrument_data_files(read)):
        digest.update(relative.encode() + b"\0")
        digest.update(read(relative) or b"")
    return digest.hexdigest()


# --- The tail test --------------------------------------------------------------


def nearest_rank(values: list[float], q: float) -> float | None:
    """The nearest-rank percentile, the definition the live watcher's p95 bar uses."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def one_sided_two_proportion(hits_a: int, n_a: int, hits_b: int, n_b: int) -> float:
    """p-value of `share a > share b` under a pooled two-proportion z test; 1.0 when the pool is degenerate."""
    pooled = (hits_a + hits_b) / (n_a + n_b)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    if spread == 0:
        return 1.0
    z = (hits_a / n_a - hits_b / n_b) / spread
    return 0.5 * math.erfc(z / math.sqrt(2))


def tail_verdict(reference: list[float], candidate: list[float], *, minimum: int, factor: float,
                 confidence: float, share_ratio: float, fault: str | None = None) -> dict[str, Any]:
    """The door verdict of design D2 from both arms' call latencies in one run.

    T is the reference arm's own p95. `missed` needs the candidate's share above T x factor to be
    at least `share_ratio` times the reference's share above T, and the one-sided test to reject
    equality at `confidence`. Too few samples or a fault is `unknown`, never `met`.
    """
    counts = {"reference": len(reference), "candidate": len(candidate)}
    if fault is not None:
        return {"verdict": UNKNOWN, "reason": fault, "samples": counts}
    if min(counts.values()) < minimum:
        return {"verdict": UNKNOWN, "reason": "too-few-samples", "samples": counts, "minimum_samples": minimum}
    threshold = nearest_rank(reference, 95)
    above_reference = sum(value > threshold for value in reference)
    above_candidate = sum(value > threshold * factor for value in candidate)
    share_reference = above_reference / len(reference)
    share_candidate = above_candidate / len(candidate)
    p_value = one_sided_two_proportion(above_candidate, len(candidate), above_reference, len(reference))
    missed = share_candidate >= share_ratio * share_reference and p_value < 1 - confidence
    return {
        "verdict": MISSED if missed else MET,
        "samples": counts,
        "minimum_samples": minimum,
        "t_ms": threshold,
        "factor": factor,
        "share_ratio": share_ratio,
        "confidence": confidence,
        "share_reference_above_t": share_reference,
        "share_candidate_above_t_factor": share_candidate,
        "p_value": p_value,
    }


def arm_summary(samples: list[dict]) -> dict[str, Any]:
    """Each arm's p50 and p95 over its timed calls, and the share that followed a write."""
    values = [sample["elapsed_ms"] for sample in samples if sample["outcome"] == "ok"]
    return {
        "timed": len(samples),
        "ok": len(values),
        "failed": len(samples) - len(values),
        "p50_ms": nearest_rank(values, 50),
        "p95_ms": nearest_rank(values, 95),
        "after_write_share": (sum(bool(sample.get("after_write")) for sample in samples) / len(samples))
        if samples else None,
    }


def door_bars(instrument: dict, door: str) -> list[dict]:
    """The door's live bars, stated beside the verdict for information only (D2)."""
    entry = instrument["doors"][door]
    return [{"id": bar_id, "threshold_ms": instrument["bars"][bar_id]["threshold_ms"]}
            for bar_id in entry.get("live_bars", ())]


def sample_test(samples: list[dict], *, minimum: int, factor: float, confidence: float, share_ratio: float,
                fault: str | None = None) -> dict[str, Any]:
    """The tail test over recorded samples of one run, or of two runs pooled to confirm a first miss.

    Every sample was timed after both arms were served. A failed reference call is an instrument fault, so the
    door is `unknown`. A failed or timed-out candidate call counts as a call above T x factor: a candidate is
    never judged better for failing than for being slow.
    """
    if fault is None and any(sample["arm"] == "reference" and sample["outcome"] != "ok" for sample in samples):
        fault = "reference-call-failed"
    reference = [sample["elapsed_ms"] for sample in samples if sample["arm"] == "reference"]
    candidate = [sample["elapsed_ms"] if sample["outcome"] == "ok" else math.inf
                 for sample in samples if sample["arm"] == "candidate"]
    verdict = tail_verdict(reference, candidate, minimum=minimum, factor=factor, confidence=confidence,
                           share_ratio=share_ratio, fault=fault)
    verdict["candidate_failed"] = sum(value == math.inf for value in candidate)
    return verdict


def judge(instrument: dict, door: str, samples: list[dict], *, fault: str | None = None,
          minimum: int | None = None) -> dict[str, Any]:
    """The verdict block of one door's verdict document, from its recorded samples."""
    series = instrument["series"]
    arms = {arm: [sample for sample in samples if sample["arm"] == arm] for arm in ("reference", "candidate")}
    verdict = sample_test(samples, minimum=minimum or series["minimum_samples"], factor=instrument["factor"],
                          confidence=instrument["confidence"], share_ratio=series["miss_share_ratio"], fault=fault)
    after_write = [sample for sample in samples if sample.get("after_write")]
    return {
        **verdict,
        "arms": {arm: arm_summary(rows) for arm, rows in arms.items()},
        "bars": door_bars(instrument, door),
        "after_write_share": len(after_write) / len(samples) if samples else None,
    }


def read_verdict(document: Any) -> dict[str, Any]:
    """A verdict document as agents and the release cut read it: `met` passes, `missed` fails, `unknown` is unjudged.

    A document of another schema, or with no door or verdict from the closed set, reads as `unknown` for its door,
    never as a pass.
    """
    if not isinstance(document, dict) or not isinstance(document.get("door"), str):
        return {"door": None, "verdict": UNKNOWN, "reason": "unreadable"}
    if document.get("schema_version") != SCHEMA_VERSION or document.get("verdict") not in VERDICTS:
        return {"door": document["door"], "verdict": UNKNOWN, "reason": "unreadable"}
    return document


# --- MCP over HTTP, stdlib only ----------------------------------------------------


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        # The worker accepts a stamped request only with a literal loopback Host.
        super().__init__("127.0.0.1", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class McpClient:
    """A minimal streamable-HTTP MCP client: initialize once, then call tools."""

    PROTOCOL = "2025-06-18"

    def __init__(self, socket_path: Path, headers: dict[str, str], timeout: float = 300.0):
        self.socket_path, self.headers, self.timeout = str(socket_path), headers, timeout
        self.session: str | None = None
        self.counter = 0

    def _post(self, body: dict) -> dict | None:
        connection = _UnixConnection(self.socket_path, self.timeout)
        headers = {**self.headers, "content-type": "application/json",
                   "accept": "application/json, text/event-stream"}
        if self.session:
            headers |= {"mcp-session-id": self.session, "mcp-protocol-version": self.PROTOCOL}
        try:
            connection.request("POST", "/mcp", json.dumps(body), headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
        finally:
            connection.close()
        self.session = response.getheader("mcp-session-id") or self.session
        if response.status >= 400:
            raise MeasurementRefused(f"mcp-http-{response.status}", phase="mcp-call")
        if not raw.strip():
            return None
        if (response.getheader("content-type") or "").startswith("text/event-stream"):
            # One reply per request: the last data line that carries the request id.
            messages = [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:")]
            replies = [message for message in messages if message.get("id") == body.get("id")]
            return replies[-1] if replies else None
        return json.loads(raw)

    def initialize(self) -> None:
        self.counter += 1
        reply = self._post({"jsonrpc": "2.0", "id": self.counter, "method": "initialize", "params": {
            "protocolVersion": self.PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "recall-door-series", "version": str(SCHEMA_VERSION)}}})
        if not reply or "result" not in reply:
            raise MeasurementRefused("mcp-initialize-failed", phase="arm-start")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name: str, arguments: dict) -> tuple[float, dict]:
        """One timed tool call: (wall milliseconds from request to parsed reply, the reply's result)."""
        self.counter += 1
        started = time.perf_counter()
        reply = self._post({"jsonrpc": "2.0", "id": self.counter, "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}})
        elapsed = (time.perf_counter() - started) * 1000
        return elapsed, (reply or {}).get("result") or {"isError": True, "error": (reply or {}).get("error")}


def tool_outcome(result: dict) -> tuple[str, dict]:
    """`ok` or a closed failure class, and the structured content."""
    data = result.get("structuredContent")
    if not isinstance(data, dict):
        text = " ".join(block.get("text", "") for block in result.get("content") or () if isinstance(block, dict))
        try:
            data = json.loads(text) if text.strip().startswith("{") else {}
        except ValueError:
            data = {}
    if result.get("isError"):
        return "tool-error", data
    error = data.get("error")
    if data.get("success") is False or isinstance(error, dict):
        code = error.get("code") if isinstance(error, dict) else None
        return ("warming" if code == WARMING_CODE else "refused"), data
    return "ok", data


#: Top-level fields a sample keeps when the service returns them (agreed with the read-engine owner).
SAMPLE_FIELDS = ("door_wall_ms", "filter", "receipt")


def sample_fields(data: dict) -> dict[str, Any]:
    found = {}
    for container in (data, data.get("diagnostics") if isinstance(data.get("diagnostics"), dict) else {}):
        for name in SAMPLE_FIELDS:
            if name in container and name not in found:
                found[name] = container[name]
    return found


# --- The local listener: what the managed supervisor does for same-machine clients -----


class LocalListener(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Forward loopback requests to the worker's socket with the local ingress stamp.

    The managed supervisor owns this listener in an installed service (`EVERMATTER_LOCAL_PORT`).
    A CI runner has no systemd unit for the supervisor, so the series plays its part: strip every
    inbound internal header, add the stamp and the per-run proof, and pass the request on.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, socket_path: Path, stamp: dict[str, str]):
        self.socket_path, self.stamp = str(socket_path), stamp
        super().__init__(("127.0.0.1", 0), _Forward)

    @property
    def port(self) -> int:
        return self.server_address[1]


class _Forward(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # noqa: D102 - the series logs no request lines
        return

    def _forward(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {name: value for name, value in self.headers.items()
                   if not name.lower().startswith(("x-evermatter-internal-", "x-exomem-internal-"))
                   and name.lower() not in ("connection", "host")}
        headers |= self.server.stamp
        connection = _UnixConnection(self.server.socket_path, 600)
        try:
            connection.request(self.command, self.path, body, headers)
            response = connection.getresponse()
            payload = response.read()
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(name, value)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            self.send_error(502)
        finally:
            connection.close()

    do_GET = do_POST = _forward


# --- One arm: a release, its interpreter and the served worker -----------------------


#: The runner's own keys and service settings never reach an arm.
_HOST_PREFIXES = ("EVERMATTER_", "EXOMEM_", "KB_", "FASTMCP_", "GITHUB_")
_HOST_SUFFIXES = ("_API_KEY", "_ACCESS_TOKEN", "_TOKEN", "_SECRET")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def progress(line: str) -> None:
    """Phase and sample progress without request or response content."""
    print(line, file=sys.stderr, flush=True)


class Arm:
    """One served release with a private root, reached as an installed service's clients reach it."""

    def __init__(self, name: str, source: Path, python: Path, root: Path, *, read_engine: str | None,
                 setup_patience: float = 0.0):
        self.name, self.source, self.python, self.root = name, source, python, root
        # How long a setup call may keep resending when the service itself advises the same call again later.
        self.setup_patience = setup_patience
        self.bin = python.parent
        self.vault, self.state, self.logs = root / "vault", root / "state", root / "logs"
        self.hook_home = root / "hook-home"
        # The worker refuses a socket directory that others can read.
        run = root / "run"
        run.mkdir(mode=0o700, parents=True, exist_ok=True)
        run.chmod(0o700)
        self.socket = run / "worker.sock"
        for directory in (self.state, root / "lease", self.logs, root / "tmp", root / "xdg", root / "config",
                          root / "data", root / "auth-home", self.hook_home):
            directory.mkdir(parents=True, exist_ok=True)
        self.public_port, self.coordinator_port = free_port(), free_port()
        self.coordinator_token, self.ingress_key = secrets.token_hex(32), secrets.token_urlsafe(32)
        self.read_engine = read_engine
        self.env = self._environment()
        self.worker: subprocess.Popen | None = None
        self.coordinator: subprocess.Popen | None = None
        self.listener: LocalListener | None = None
        self.client: McpClient | None = None
        self.token_file = root / "local-token"
        self.paused = False

    def _environment(self) -> dict[str, str]:
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(_HOST_PREFIXES) and not key.endswith(_HOST_SUFFIXES)}
        root = self.root
        environment.update({
            "EVERMATTER_VAULT_PATH": str(self.vault), "EVERMATTER_STATE_ROOT": str(self.state),
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(root / "lease"), "EVERMATTER_LOG_DIR": str(self.logs),
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1", "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_DISABLE_FILE_WATCHER": "1", "CUDA_VISIBLE_DEVICES": "",
            "EVERMATTER_WRITER_LEASE_URL": f"http://127.0.0.1:{self.coordinator_port}",
            "EVERMATTER_WRITER_LEASE_VAULT_ID": "door-series", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "door-series",
            "EVERMATTER_WRITER_LEASE_TOKEN": self.coordinator_token,
            "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
            "EVERMATTER_LEASE_COORDINATOR_TOKEN": self.coordinator_token,
            "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN": secrets.token_hex(32),
            # An OAuth block the worker needs to start; nothing in the run contacts GitHub.
            "FASTMCP_HOME": str(root / "auth-home"), "EVERMATTER_BASE_URL": f"http://127.0.0.1:{self.public_port}",
            "GITHUB_CLIENT_ID": "door-series", "GITHUB_CLIENT_SECRET": secrets.token_hex(32),
            "EVERMATTER_GITHUB_USERNAME": "series-owner", "EVERMATTER_GITHUB_USER_ID": "42",
            "EVERMATTER_JWT_SIGNING_KEY": secrets.token_hex(32), "TMPDIR": str(root / "tmp"),
            "XDG_STATE_HOME": str(root / "xdg"), "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
        })
        if self.read_engine is not None:
            environment["EVERMATTER_READ_ENGINE"] = self.read_engine
        return environment

    def cli(self, *arguments: str, timeout: float = 600) -> str:
        """Run the arm's own `evermatter` command; its output stays in the arm's log."""
        try:
            done = subprocess.run([str(self.bin / "evermatter"), *arguments], env=self.env, cwd=self.root,
                                  capture_output=True, text=True, timeout=timeout)
        except (subprocess.SubprocessError, OSError) as error:
            raise MeasurementRefused("arm-command-failed", phase="arm-setup") from error
        if done.returncode:
            with (self.logs / "series-cli.log").open("a", encoding="utf-8") as log:
                log.write(f"$ evermatter {arguments[0]}\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}\n")
            raise MeasurementRefused(f"arm-{arguments[0]}-failed", phase="arm-setup")
        return done.stdout

    def start(self) -> float:
        """Start the coordinator, the worker and the local listener; returns the seconds to healthy."""
        started = time.perf_counter()
        self.coordinator = subprocess.Popen(
            [str(self.python), "-I", "-m", "evermatter.lease_coordinator", "--host", "127.0.0.1",
             "--port", str(self.coordinator_port), "--database", str(self.root / "coordinator.sqlite")],
            env=self.env, stdout=(self.logs / "coordinator.log").open("ab"), stderr=subprocess.STDOUT, cwd=self.root)
        self._wait("coordinator-start", 60, lambda: self._port_open(self.coordinator_port, self.coordinator))
        self.worker = subprocess.Popen(
            [str(self.python), "-I", "-m", "evermatter.service_manager", "worker", "--socket", str(self.socket),
             "--host", "127.0.0.1", "--port", str(self.public_port)],
            env={**self.env, "EVERMATTER_INTERNAL_INGRESS_KEY": self.ingress_key},
            stdout=(self.logs / "worker.log").open("ab"), stderr=subprocess.STDOUT, cwd=self.root)
        self._wait("worker-start", 1800, self._healthy)
        # Issued per start: the token is bound to this arm's signing key, which is new for every arm.
        self.token_file.unlink(missing_ok=True)
        self.cli("auth", "issue-local", "--client", "door-series", "--output", str(self.token_file))
        token = self.token_file.read_text(encoding="utf-8").strip()
        # The older spelling: every release that can be a reference honours it.
        stamp = {"x-exomem-internal-ingress": "local", "x-exomem-internal-ingress-proof": self.ingress_key}
        self.listener = LocalListener(self.socket, stamp)
        threading.Thread(target=self.listener.serve_forever, daemon=True).start()
        self.client = McpClient(self.socket, {"authorization": f"Bearer {token}", **stamp})
        self.client.initialize()
        return time.perf_counter() - started

    def _healthy(self) -> bool:
        if self.worker.poll() is not None:
            raise MeasurementRefused("worker-exited", phase="worker-start")
        if not self.socket.exists():
            return False
        connection = _UnixConnection(str(self.socket), 5)
        try:
            connection.request("GET", "/health")
            return connection.getresponse().status < 500
        except OSError:
            return False
        finally:
            connection.close()

    @staticmethod
    def _port_open(port: int, process: subprocess.Popen) -> bool:
        if process.poll() is not None:
            raise MeasurementRefused("coordinator-exited", phase="coordinator-start")
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", port)) == 0

    @staticmethod
    def _wait(phase: str, limit: float, check) -> None:
        deadline = time.perf_counter() + limit
        while not check():
            if time.perf_counter() > deadline:
                raise MeasurementRefused("startup-timeout", phase=phase)
            time.sleep(0.25)

    def worker_cpu_seconds(self) -> float:
        if self.worker is None or self.worker.poll() is not None:
            raise MeasurementRefused("arm-worker-exited", phase="quiescence")
        fields = Path(f"/proc/{self.worker.pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")

    def quiesce(self, *, limit: float, window: float = 10.0, share: float = 0.2) -> float:
        """Wait until the worker used under `share` of one CPU for `window` seconds."""
        started = time.perf_counter()
        history = [(started, self.worker_cpu_seconds())]
        while time.perf_counter() - started < limit:
            time.sleep(1)
            now = time.perf_counter()
            history.append((now, self.worker_cpu_seconds()))
            history = [entry for entry in history if now - entry[0] <= window + 0.5]
            span, used = history[-1][0] - history[0][0], history[-1][1] - history[0][1]
            if span >= window and used / span < share:
                return now - started
        busy = self.busy_threads(window)
        # The job log names the busy threads; the run's scratch, with the worker's own log, is gone afterwards.
        print(f"arm-not-quiescent arm={self.name} share={used / span:.2f} threads="
              + ",".join(f"{name}:{seconds:.1f}s" for name, seconds in busy), file=sys.stderr, flush=True)
        raise MeasurementRefused("arm-not-quiescent", phase="quiescence")

    def busy_threads(self, window: float, top: int = 6) -> list[tuple[str, float]]:
        """The worker's threads that used the most CPU over `window` seconds, by thread name."""
        def sample() -> dict[str, float]:
            used: dict[str, float] = {}
            for task in Path(f"/proc/{self.worker.pid}/task").iterdir():
                try:
                    name, rest = task.joinpath("stat").read_text().split("(", 1)[1].rsplit(")", 1)
                except (OSError, ValueError):
                    continue  # a thread that exited between the listing and the read
                fields = rest.split()
                used[name] = used.get(name, 0.0) + (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            return used

        before = sample()
        time.sleep(window)
        after = sample()
        spent = {name: after[name] - before.get(name, 0.0) for name in after}
        return sorted(((name, seconds) for name, seconds in spent.items() if seconds > 0), key=lambda item: -item[1])[:top]

    def tool(self, name: str, arguments: dict) -> dict:
        """One unmeasured call; a refusal stops the run with a closed code, its detail in the log.

        A refusal whose `retry` names this same call after a wait, such as a service still starting up, is resent
        after that wait while the arm's setup patience lasts.
        """
        deadline = time.monotonic() + self.setup_patience
        while True:
            self.resume()  # a stopped worker would never answer; the next timed call stops it again
            _, result = self.client.call(name, arguments)
            outcome, data = tool_outcome(result)
            if outcome == "ok":
                return data
            with (self.logs / "series-cli.log").open("a", encoding="utf-8") as log:
                log.write(f"{name} {json.dumps(arguments)[:300]} {outcome}: {json.dumps(data)[:1500]}\n")
            error = data.get("error") if isinstance(data.get("error"), dict) else {}
            retry = error.get("retry") if isinstance(error.get("retry"), dict) else {}
            wait = retry.get("after_s") if retry.get("tool") == name and "arguments" not in retry else None
            if not isinstance(wait, int | float) or time.monotonic() + wait > deadline:
                # The job log keeps the service's closed code; the scratch with the full reply is gone after a run.
                print(f"setup-refused arm={self.name} call={name} code={error.get('code')}", file=sys.stderr,
                      flush=True)
                raise MeasurementRefused(f"setup-call-{outcome}", phase=f"setup-{name}")
            time.sleep(wait)

    def pause(self) -> None:
        if self.worker is not None and not self.paused and self.worker.poll() is None:
            self.worker.send_signal(signal.SIGSTOP)
            os.waitpid(self.worker.pid, os.WUNTRACED)
            self.paused = True

    def resume(self) -> None:
        if self.paused:
            self.worker.send_signal(signal.SIGCONT)
            self.paused = False

    def stop(self) -> None:
        self.resume()
        if self.listener is not None:
            self.listener.shutdown()
            self.listener.server_close()
        for process in (self.worker, self.coordinator):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


# --- The reference vault -------------------------------------------------------------------


def base_profile(instrument: dict) -> tuple[dict, Path]:
    directory = (PROFILE_PATH.parent if instrument["root"] == ROOT
                 else instrument["root"] / PROFILE_PATH.parent.relative_to(ROOT))
    path = (directory / instrument["profile"]["reference_profile"]).resolve()
    return json.loads(path.read_text(encoding="utf-8")), path.parent


def instrument_words(instrument: dict) -> list[str]:
    import synth_vault  # stdlib and yaml only; the base corpus generator alone needs the arm's interpreter

    profile, directory = base_profile(instrument)
    return synth_vault.reference_source(profile, directory)[0]


def write_schema(vault: Path, extension: dict) -> None:
    """Declare the fixture's domains and the projects that bind them to repositories.

    These are the vault's hand-written schema files: the product has no write command for a domain's
    registry entry or a project's `repositories:` line, so a person writes them as the series does here.
    """
    import yaml

    schema = vault / "Knowledge Base/_Schema"
    taxonomy_path, keys_path = schema / "source-taxonomy.yaml", schema / "project-keys.yaml"
    if not taxonomy_path.is_file() or not keys_path.is_file():
        raise MeasurementRefused("fixture-schema-missing", phase="fixture-schema")
    taxonomy = yaml.safe_load(taxonomy_path.read_text(encoding="utf-8")) or {}
    taxonomy["domains"] = {**(taxonomy.get("domains") or {}),
                           **{domain["key"]: {"label": domain["label"]} for domain in extension["domains"]}}
    taxonomy_path.write_text(yaml.safe_dump(taxonomy, sort_keys=False), encoding="utf-8")
    keys = yaml.safe_load(keys_path.read_text(encoding="utf-8")) or {}
    for project in extension["projects"]:
        keys[project["key"]] = {"folder": project["folder"], "category": "product", "domain": project["domain"],
                                "repositories": [f"https://{project['repository']}.git"]}
    keys_path.write_text(yaml.safe_dump(keys, sort_keys=False), encoding="utf-8")


def generate_corpus(arm: Arm, instrument: dict, pages: int | None) -> list[str]:
    """Write the base pages in `arm`'s vault with its own interpreter, which reads that release's registries."""
    profile, directory = base_profile(instrument)
    if pages is not None:
        profile = {**profile, "pages": pages}
    profile_file = arm.root / "corpus-profile.json"
    profile_file.write_text(json.dumps(profile), encoding="utf-8")
    program = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import synth_vault as s; "
               "p = json.loads(Path(sys.argv[2]).read_text()); w, _ = s.reference_source(p, Path(sys.argv[3])); "
               "print(json.dumps(s.gen_reference_vault(Path(sys.argv[4]), p, w)))")
    try:
        done = subprocess.run([str(arm.python), "-I", "-c", program, str(instrument["root"] / "scripts"),
                               str(profile_file), str(directory), str(arm.vault)],
                              env=arm.env, capture_output=True, text=True, timeout=3600)
    except (subprocess.SubprocessError, OSError) as error:
        raise MeasurementRefused("corpus-generation-failed", phase="fixture-corpus") from error
    if done.returncode:
        (arm.logs / "series-cli.log").open("a", encoding="utf-8").write(done.stderr[-3000:])
        raise MeasurementRefused("corpus-generation-failed", phase="fixture-corpus")
    return json.loads(done.stdout.splitlines()[-1])


def copy_corpus(rels: list[str], source: Path, destination: Path) -> None:
    for rel in [*rels, "Knowledge Base/_Governance"]:
        origin = source / rel
        if origin.is_dir():
            shutil.copytree(origin, destination / rel, dirs_exist_ok=True)
        else:
            (destination / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, destination / rel)


def load_extension(arm: Arm, extension: dict) -> None:
    """Send the fixture's skills, marked pages, profiles and Records through the arm's own write commands."""
    standalone = {"relation_disposition": "reviewed_none", "relation_review_reason": "a generated fixture page"}
    for page in extension["skills"]:
        arm.tool("manage_memory", {"operation": "files.create", "arguments": {
            "path": page["path"], "frontmatter": page["frontmatter"], "content": page["content"]}})
    for page in extension["marked"]:
        arm.tool("manage_memory", {"operation": "files.create", "arguments": {
            "path": page["path"], "frontmatter": page["frontmatter"], "content": page["content"], **standalone}})
    for note in extension["profiles"]:
        # A profile page changes only from a reviewed preview; the series reviews its own fixture.
        preview = arm.tool("create_note", {**note, "preview": True})
        arm.tool("create_note", {**note, "review": preview.get("review_token")})
    why = "recall door series fixture"
    for collection in extension["records"]:
        path = collection["manifest_path"]
        arm.tool("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": path, "manifest_text": collection["manifest_text"], "why": why}})
        rows = collection["items"]
        # A bulk upsert cites a kept Source page, as an import of real rows would; one add_record per row costs
        # a governed write each, which would take most of a job's budget.
        source = arm.tool("save_source", {
            "title": collection["source_title"], "source_kind": collection["source_kind"], "why": why,
            "content": "\n".join(json.dumps(item, sort_keys=True) for item in rows) + "\n"})
        source_path = next(iter(source.get("cite_as") or ()), None)
        if not source_path:
            with (arm.logs / "series-cli.log").open("a", encoding="utf-8") as log:
                log.write(f"save_source: {json.dumps(source)[:3000]}\n")
            raise MeasurementRefused("source-path-missing", phase="fixture-load")
        guard = arm.tool("inspect_memory", {"operation": "records.inspect",
                                            "arguments": {"collection": path}}).get("snapshot")
        appended: dict = {}
        step = 50  # the product's bulk upsert ceiling; a smaller chunk only costs calls
        for first in range(0, len(rows), step):
            appended = arm.tool("manage_memory", {"operation": "records.bulk_upsert", "arguments": {
                "collection": path, "rows": [{"item": item} for item in rows[first:first + step]],
                "source": source_path, "expected_container_hash": guard, "why": why}})
            guard = arm.tool("inspect_memory", {"operation": "records.inspect",
                                                "arguments": {"collection": path}}).get("snapshot")
        held = arm.tool("query_records", {"collection": path, "limit": 1})
        if held.get("total_matched") != len(rows):
            with (arm.logs / "series-cli.log").open("a", encoding="utf-8") as log:
                log.write(f"query_records {path}: {json.dumps(held)[:2000]}\nlast upsert: {json.dumps(appended)[:2000]}\n")
            raise MeasurementRefused("collection-load-incomplete", phase="fixture-load")


def wait_until_served(arm: Arm, limit: float) -> None:
    """Probe search until it is served rather than refused as warming, letting the arm settle between probes."""
    deadline = time.perf_counter() + limit
    while True:
        _, result = arm.client.call("search_memory", {"query": "door series readiness probe"})
        outcome, _ = tool_outcome(result)
        if outcome == "ok":
            return
        if outcome != "warming" or time.perf_counter() > deadline:
            raise MeasurementRefused("search-index-not-ready", phase="readiness")
        arm.quiesce(limit=max(1.0, deadline - time.perf_counter()))


# --- Doors ---------------------------------------------------------------------------------


def door_cases(instrument: dict, door: str, count: int, extension: dict, rels: list[str]) -> list[dict]:
    """The arguments of each timed call, in order; both arms get the same list."""
    profile = instrument["profile"]
    case_path = (instrument["root"] / PROFILE_PATH.parent.relative_to(ROOT) / profile["case_file"]).resolve()
    queries = sorted({case["query"] for case in json.loads(case_path.read_text(encoding="utf-8"))})
    rng = random.Random(f"{profile['seed']}:{door}")
    repositories = [project["repository"] for project in extension["projects"]]
    collections = [collection["manifest_path"] for collection in extension["records"]]
    pages = rels + [page["path"] for page in extension["marked"]]
    cases = []
    for index in range(count):
        query = rng.choice(queries)
        cases.append({
            "recall_context": {"turn": query, "repository": repositories[index % len(repositories)]},
            "hook_session": {"prompt": query, "repository": repositories[index % len(repositories)]},
            "search_memory": {"query": query},
            "read_page": {"page": rng.choice(pages)},
            "bootstrap": {},
            "query_records": {"collection": collections[index % len(collections)],
                              "limit": profile["query_records_limit"]},
        }[door])
    return cases


#: The hook's per-prompt outcomes that delivered session context in time (the hook's own `session=` states).
def hook_state(log: Path, offset: int) -> tuple[str | None, int]:
    """The `session=` state of the last per-prompt line written after `offset`, and the new offset."""
    try:
        with log.open("rb") as handle:
            handle.seek(offset)
            text = handle.read().decode("utf-8", "replace")
            offset = handle.tell()
    except OSError:
        return None, offset
    state = None
    for line in text.splitlines():
        if "nudge fired" in line:
            state = next((field.split("=", 1)[1] for field in line.split() if field.startswith("session=")), None)
    return state, offset


class HookDoor:
    """Run the candidate's hook script as Claude Code runs it, once per timed prompt."""

    def __init__(self, arm: Arm, script: Path, budget: float, repositories: list[str], ready_states: list[str]):
        # The hook's on-time `session=` states come from the contract's hook door, not from this harness.
        self.arm, self.script, self.budget, self.ready_states = arm, script, budget, tuple(ready_states)
        self.repos: dict[str, Path] = {}
        for repository in repositories:
            folder = arm.root / "repos" / repository.rsplit("/", 1)[1]
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", str(folder)], check=True)
            subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", f"https://{repository}.git"],
                           check=False, capture_output=True)
            self.repos[repository] = folder
        self.log = arm.hook_home / "evermatter-retrieve-nudge.log"
        self.offset = 0
        self.counter = 0

    def environment(self) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.arm.hook_home), "TMPDIR": str(self.arm.root / "tmp"),
            "EVERMATTER_HOOK_HOME": str(self.arm.hook_home), "EVERMATTER_RETRIEVE_INJECT": "mcp",
            "EVERMATTER_LOCAL_TOKEN_FILE": str(self.arm.token_file),
            "EVERMATTER_LOCAL_PORT": str(self.arm.listener.port), HOOK_BUDGET_ENV: str(self.budget),
            "XDG_CONFIG_HOME": str(self.arm.root / "hook-config"), "XDG_DATA_HOME": str(self.arm.root / "hook-data"),
        }

    def call(self, case: dict) -> tuple[float, str, dict]:
        self.counter += 1
        event = {"hook_event_name": "UserPromptSubmit", "session_id": f"door-series-{self.counter:05d}",
                 "prompt": case["prompt"], "cwd": str(self.repos[case["repository"]]), "transcript_path": ""}
        started = time.perf_counter()
        try:
            subprocess.run([str(self.arm.python), str(self.script)], input=json.dumps(event), text=True,
                           capture_output=True, env=self.environment(), cwd=self.repos[case["repository"]],
                           timeout=self.budget + 30)
        except subprocess.TimeoutExpired:
            return (time.perf_counter() - started) * 1000, "hook-timeout", {}
        elapsed = (time.perf_counter() - started) * 1000
        state, self.offset = hook_state(self.log, self.offset)
        return elapsed, "ok" if state in self.ready_states else f"hook-{state or 'silent'}", {"hook_state": state}


# --- Server-side evidence: the ledger row of each timed call --------------------------------


def ledger_offset(arm: Arm, ledger: dict | None) -> int:
    path = arm.logs / (ledger or {}).get("log", "ledger.jsonl")
    return path.stat().st_size if path.exists() else 0


def ledger_rows(arm: Arm, offset: int, ledger: dict) -> list[dict]:
    """The door's rows in its log after `offset`, in order: every field but `log` must match; null matches any."""
    path = arm.logs / ledger.get("log", "ledger.jsonl")
    match = {key: value for key, value in ledger.items() if key != "log"}
    if not path.exists():
        return []
    with path.open("rb") as handle:
        handle.seek(offset)
        lines = handle.read().decode("utf-8", "replace").splitlines()
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if all(value is None or row.get(key) == value for key, value in match.items()):
            rows.append(row)
    return rows


def server_fields(row: dict) -> dict[str, Any]:
    """Request-thread CPU, waiting (wall minus that CPU) and stage spans from one ledger row."""
    spans = {span["name"]: span.get("ms") for span in row.get("spans") or () if isinstance(span, dict)}
    cpu = row.get("command_cpu_ms")
    if cpu is None:
        body = next((span for span in row.get("spans") or () if span.get("name") == "command.body"), None)
        cpu_us = ((body or {}).get("fields") or {}).get("thread_cpu_us")
        cpu = cpu_us / 1000 if isinstance(cpu_us, (int, float)) else None
    duration = row.get("duration_ms")
    return {"server_ms": duration, "cpu_ms": cpu,
            "waiting_ms": duration - cpu if isinstance(duration, (int, float)) and cpu is not None else None,
            "spans": spans}


# --- One door, both arms --------------------------------------------------------------------


def time_door(arms: dict[str, Arm], door: str, cases: list[dict], instrument: dict, *, extension: dict,
              writer_words: list[str], warmup: int) -> list[dict]:
    """Interleave the arms call by call, with the writer saving a page to both at the profile's rate."""
    import synth_vault

    entry = instrument["doors"][door]
    profile = instrument["profile"]
    hooks = {}
    if entry["surface"] == "hook":
        hooks = {name: HookDoor(arm, arm.source / HOOK_SCRIPT, profile["hook_budget_seconds"],
                                [project["repository"] for project in extension["projects"]], entry["ready_states"])
                 for name, arm in arms.items()}

    def one(name: str, case: dict) -> tuple[float, str, dict]:
        # Only the arm being timed runs; the other is stopped so it cannot take the runner's CPU.
        for other, arm in arms.items():
            (arm.resume if other == name else arm.pause)()
        started = time.perf_counter()
        try:
            if entry["surface"] == "hook":
                return hooks[name].call(case)
            elapsed, result = arms[name].client.call(entry["tool"], case)
        except (TimeoutError, OSError) as error:
            if name != "candidate":
                raise MeasurementRefused(f"door-call-{type(error).__name__}", phase="measure") from error
            # Both arms are served: a candidate that times out or drops the call is timed as a failed call.
            return (time.perf_counter() - started) * 1000, f"call-{type(error).__name__}", {}
        outcome, data = tool_outcome(result)
        return elapsed, outcome, sample_fields(data)

    for name in arms:
        for case in cases[:warmup]:
            one(name, case)
    offsets = {name: ledger_offset(arm, entry.get("ledger")) for name, arm in arms.items()}
    samples: list[dict] = []
    written = {name: False for name in arms}
    last_write, ordinal = time.perf_counter(), 0
    order = list(arms)
    for index, case in enumerate(cases[warmup:]):
        if time.perf_counter() - last_write >= profile["writer"]["interval_seconds"]:
            note = synth_vault.door_writer_note(profile, writer_words, ordinal)
            for name, arm in arms.items():
                arm.tool("create_note", note)
                written[name] = True
            last_write, ordinal = time.perf_counter(), ordinal + 1
        for name in (order if index % 2 == 0 else order[::-1]):
            elapsed, outcome, fields = one(name, case)
            samples.append({"arm": name, "index": index, "elapsed_ms": round(elapsed, 3), "outcome": outcome,
                            "after_write": written[name], **fields})
            written[name] = False
    for arm in arms.values():
        arm.resume()
    ledger = entry.get("ledger")
    if ledger:
        for name, arm in arms.items():
            rows = ledger_rows(arm, offsets[name], ledger)
            mine = [sample for sample in samples if sample["arm"] == name]
            if len(rows) == len(mine):
                for sample, row in zip(mine, rows, strict=True):
                    sample.update(server_fields(row))
            else:
                # Unmatched rows leave the server fields absent rather than attached to the wrong call.
                for sample in mine:
                    sample["server_rows"] = "unmatched"
    return samples


# --- The run and its verdict documents ------------------------------------------------------


def git_text(source: Path, *arguments: str) -> str | None:
    done = subprocess.run(["git", "-C", str(source), *arguments], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def candidate_identity(source: Path) -> dict[str, Any]:
    """The candidate's commit and tree; a tree with local edits is named so, never passed off as its commit."""
    dirty = git_text(source, "status", "--porcelain", "--untracked-files=no")
    return {"commit": git_text(source, "rev-parse", "HEAD"), "tree": git_text(source, "rev-parse", "HEAD^{tree}"),
            "clean": dirty == ""}


def spread(values: list[float]) -> dict[str, Any]:
    present = [value for value in values if isinstance(value, (int, float))]
    return {"count": len(present), "p50": nearest_rank(present, 50), "p95": nearest_rank(present, 95)}


def server_summary(samples: list[dict]) -> dict[str, Any]:
    """Each arm's request-thread CPU, waiting and median stage spans, over the calls whose row matched."""
    out = {}
    for arm in ("reference", "candidate"):
        mine = [sample for sample in samples if sample["arm"] == arm]
        names = sorted({name for sample in mine for name in sample.get("spans") or {}})
        out[arm] = {
            "cpu_ms": spread([sample.get("cpu_ms") for sample in mine]),
            "waiting_ms": spread([sample.get("waiting_ms") for sample in mine]),
            "spans_p50_ms": {name: nearest_rank([sample["spans"][name] for sample in mine
                                                 if isinstance((sample.get("spans") or {}).get(name), (int, float))],
                                                50) for name in names},
            "rows_unmatched": any(sample.get("server_rows") == "unmatched" for sample in mine),
        }
    return out


def verdict_document(instrument: dict, door: str, header: dict, samples: list[dict],
                     *, fault: str | None = None, phase: str | None = None, minimum: int | None = None) -> dict:
    judged = judge(instrument, door, samples, fault=fault, minimum=minimum)
    return {
        "schema_version": SCHEMA_VERSION, "door": door, "verdict": judged.pop("verdict"),
        **header, "fault_phase": phase if fault else None, "test": judged,
        "server": server_summary(samples), "samples": samples,
    }


def run_series(args: argparse.Namespace, emit) -> list[dict]:
    """Prepare both arms once, then time each requested door; one verdict document per door."""
    instrument = load_instrument(ROOT)
    doors = args.door or list(instrument["doors"])
    unknown = [door for door in doors if door not in instrument["doors"]]
    if unknown:
        raise SystemExit(f"unknown door: {', '.join(unknown)}")
    profile = instrument["profile"]
    candidate_source = (args.candidate_source or ROOT).resolve()
    # A local run judges at its own, smaller sample count; its documents say so and never count for a cut.
    minimum = args.samples if args.local else None
    header = {
        "instrument": {"digest": instrument["digest"], "contract_revision": instrument["contract_revision"],
                       "tag": args.instrument_tag, "hook_budget_constant_s": instrument["hook_budget_seconds"]},
        "candidate": candidate_identity(candidate_source),
        "reference": {"tag": args.reference, "commit": None},
        "read_engine": args.read_engine,
        "local": bool(args.local),
        "reduced": bool(args.pages or args.samples or args.local),
        "runner": {"cpus": len(os.sched_getaffinity(0)), "python": sys.version.split()[0]},
    }
    import contextlib

    scratch_root = (contextlib.nullcontext(tempfile.mkdtemp(prefix="door-series-", dir=args.scratch))
                    if args.keep_scratch else tempfile.TemporaryDirectory(prefix="door-series-", dir=args.scratch))
    with scratch_root as temporary:
        scratch = Path(temporary)
        arms: dict[str, Arm] = {}
        try:
            # The candidate checkout holds the tags; an armed instrument runs from an extracted tree without them.
            reference_tag = args.reference or latest_release_tag(candidate_source)
            header["reference"] = {"tag": reference_tag,
                                   "commit": git_text(candidate_source, "rev-list", "-n", "1", reference_tag)}
            base = extract_release(candidate_source, reference_tag, scratch)
            base_python = prepare_tag_runtime(base, scratch)
            candidate_python = Path(args.candidate_python or sys.executable)
            arms = {
                "reference": Arm("reference", base, base_python, scratch / "arms/reference", read_engine=args.read_engine,
                                 setup_patience=profile["setup_patience_seconds"]),
                "candidate": Arm("candidate", candidate_source, candidate_python, scratch / "arms/candidate",
                                 read_engine=args.read_engine, setup_patience=profile["setup_patience_seconds"]),
            }
            for arm in arms.values():
                arm.cli("init", "--vault", str(arm.vault), "--layout", "nested")
            rels = generate_corpus(arms["reference"], instrument, args.pages)
            copy_corpus(rels, arms["reference"].vault, arms["candidate"].vault)
            import synth_vault

            words = instrument_words(instrument)
            extension = synth_vault.gen_door_extension(profile, words)
            for arm in arms.values():
                write_schema(arm.vault, extension)
            for name, arm in arms.items():
                progress(f"arm-start arm={name} seconds={arm.start():.0f}")
                wait_until_served(arm, profile["start_seconds"])
                load_extension(arm, extension)
                arm.quiesce(limit=profile["quiesce_seconds"])
                arm.pause()
        except MeasurementRefused as refused:
            for arm in arms.values():
                arm.stop()
            refusals = [verdict_document(instrument, door, header, [], fault=refused.code, phase=refused.phase,
                                         minimum=minimum) for door in doors]
            for document in refusals:
                emit(document)
            return refusals
        documents = []
        try:
            for door in doors:
                count = args.samples or profile["samples"][door]
                cases = door_cases(instrument, door, profile["warmup_calls"] + count, extension, rels)
                try:
                    samples = time_door(arms, door, cases, instrument, extension=extension, writer_words=words,
                                        warmup=profile["warmup_calls"])
                except MeasurementRefused as refused:
                    documents.append(verdict_document(instrument, door, header, [], fault=refused.code,
                                                      phase=refused.phase, minimum=minimum))
                    emit(documents[-1])
                    continue
                documents.append(verdict_document(instrument, door, header, samples, minimum=minimum))
                emit(documents[-1])
                progress(f"door-done door={door} verdict={documents[-1]['verdict']}")
                for arm in arms.values():
                    arm.pause()
        finally:
            for arm in arms.values():
                arm.stop()
    return documents


LOCAL_HELP = """\
Local mode (--local) is the scoreboard an agent climbs while it works. One command judges the
working tree against a reference for one door (--door, repeatable) or every door, and writes
the same verdict documents as CI to --output: `verdict` is `met` (pass), `missed` (fail) or
`unknown` (not judged), under a `schema_version` field. The reference is --reference (a tag or
a commit), or by default each door's armed tag `recall-ratchet/<door>`, or the latest release
for a door that is not armed. A local run is short: it takes the profile's `local` pages and
samples, judges at that sample count, and marks each document `local`, so a release cut never
counts it. Exit status: 0 when every door met, 1 when any door missed, 2 when any door is
unknown and none missed.

  .venv/bin/python -I scripts/recall_door_series.py --local --door read_page --output /tmp/doors
"""


def local_groups(args: argparse.Namespace, doors: list[str]) -> dict[str | None, list[str]]:
    """The doors of a local run grouped by reference: the named one, else each door's armed reference."""
    if args.reference:
        return {args.reference: doors}
    import recall_ratchet  # the one reader of the armed tags; the armed instrument itself never needs it

    armed = recall_ratchet.armed_doors((args.candidate_source or ROOT).resolve())
    groups: dict[str | None, list[str]] = {}
    for door in doors:
        groups.setdefault((armed.get(door) or {}).get("reference"), []).append(door)
    return groups


def exit_status(documents: list[dict]) -> int:
    """A local run's exit status, read with the parser the release cut uses."""
    verdicts = [read_verdict(document)["verdict"] for document in documents]
    if MISSED in verdicts:
        return EXIT_MISSED
    return EXIT_UNKNOWN if UNKNOWN in verdicts or not verdicts else EXIT_MET


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=LOCAL_HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--door", action="append", help="a door to time; repeat for more (default: every door)")
    parser.add_argument("--reference", "--reference-tag", dest="reference",
                        help="the reference arm, a tag or a commit (default: the latest release; "
                             "in local mode, each door's armed tag)")
    parser.add_argument("--instrument-tag", help="the armed tag this instrument came from, recorded in each verdict")
    parser.add_argument("--candidate-source", type=Path, help="the candidate tree (default: this checkout)")
    parser.add_argument("--candidate-python", help="the candidate's interpreter (default: this one)")
    parser.add_argument("--read-engine", choices=READ_ENGINES,
                        help="set EVERMATTER_READ_ENGINE on both served arms (default: unset, the service default)")
    parser.add_argument("--output", type=Path, required=True, help="directory for one <door>.json per door")
    parser.add_argument("--scratch", type=Path, help="parent directory of the run's scratch")
    parser.add_argument("--keep-scratch", action="store_true", help="keep the arms' roots and logs after the run")
    parser.add_argument("--local", action="store_true",
                        help="a short local run for the working tree, with an exit status per verdict (see below)")
    parser.add_argument("--pages", type=int, help="reduced run: base pages instead of the profile's")
    parser.add_argument("--samples", type=int, help="reduced run: samples per door instead of the profile's")
    args = parser.parse_args(argv)
    instrument_doors = list(load_instrument(ROOT)["doors"])
    doors = args.door or instrument_doors
    if args.local:
        local = load_instrument(ROOT)["profile"]["local"]
        args.pages, args.samples = args.pages or local["pages"], args.samples or local["samples"]
    args.output.mkdir(parents=True, exist_ok=True)
    # A job timeout sends SIGTERM: exit through the arms' cleanup and leave a verdict for every door.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    written: dict[str, dict] = {}

    def emit(document: dict) -> None:
        path = args.output / f"{document['door']}.json"
        path.write_text(json.dumps(document, indent=1), encoding="utf-8")
        written[document["door"]] = document
        print(f"{document['door']}: {document['verdict']} ({path})", flush=True)

    try:
        groups = local_groups(args, doors) if args.local else {args.reference: doors}
        for reference, group in groups.items():
            run_series(argparse.Namespace(**{**vars(args), "door": group, "reference": reference}), emit)
    finally:
        for door in doors:
            if door not in written:
                emit({"schema_version": SCHEMA_VERSION, "door": door, "verdict": UNKNOWN, "local": bool(args.local),
                      "fault_phase": "terminated", "test": {"reason": "terminated"}, "samples": []})
    return exit_status([written[door] for door in doors]) if args.local else 0


if __name__ == "__main__":
    raise SystemExit(main())
