#!/usr/bin/env python
"""Rehearse store mode on a copy of a vault: answers, a write stream, hard kills and rollback.

OpenSpec change make-vault-store-canonical, task 7.1. One command takes a vault copy, a scratch
root and two case files, and runs the product code (never a prototype) through these steps:

1. Preflight. The run refuses unless every path, port and environment setting that it uses is
   isolated from the running installation (see "Isolation").
2. A coordinator of its own, the collection-store enrolment and the sidecars a service needs.
3. File mode: serve the copy, run the answer cases, stop. These answers are the baseline.
4. ``store-mode migrate --dry-run`` and ``--apply``, with times and the store's size.
5. Store mode on the same bytes: the same answer cases, compared case by case with the baseline.
6. A write stream through the served door, then hard kills (SIGKILL). Each trial waits for its
   first write to commit. Kills alternate between a random moment of the stream and a random
   moment just after a write's canonical commit starts. A missed trigger fails the trial.
   After each kill the run restarts the service, waits for the projection queue to drain,
   and checks the three things the design
   names: nothing held that the kill created, no differing row in a whole-table diff against
   what the files derive, and every projection equal to the store's bytes.
7. The answer cases again, then ``store-mode rollback --dry-run`` and ``--apply --export-to``.
8. File mode again: the answer cases equal the ones from step 7.

The run reaches the service through the owner's local stdio door, so it has no service port: the
remote door has no owner identity without an OAuth login.

``accept`` is the acceptance run of tasks 7.6 and 5.7 on a copy of a vault that is already
in store mode. It starts from the product backup's state stage of that vault (``--state-from``),
restored from a snapshot, never from a live state root. It times the owner's reads on two copies
of that snapshot, one in store mode and one rolled back to file mode, in alternating pairs of cold
starts (the read rule of design D19); rolls the copy back with ``store-mode rollback --apply
--export-to``; times a governed recovery of a restricted page in both modes; and compares the stored
relationships before the rollback with the ones after ``store-mode migrate --apply``, which names the
rollback's own unit-alias export (``--aliases-from``). ``--embeddings`` serves with vectors on, from a
model cache that the run never downloads into; the stage holds no vectors, so the drain embeds
the whole vault first. Use ``--plant-policy`` with ``--embeddings`` to measure a matched recovery
and three independent ordinary saves. A run without either leaves the recovery comparison incomplete.
One function per criterion of design D19 computes each verdict from the report, and the exit status
follows the verdicts. ``--release-candidate`` names the version that the installed build must match.
``prepare`` puts a generated vault in store mode and stages its state as
the product backup does, so the same ``accept`` command runs on it.

The read rule needs ``--embeddings``: both copies hold complete vectors before the first pair. In
store mode the drain embeds only the pages that the store owns, so the second served start has the
recall job on and embeds the files outside the store; the job is off in every other. The run compares
the paths that hold vectors in the two sidecars, and no pair starts when they differ. ``--pages``
below 9, or an even number, can never pass the rule and is refused without ``--trial-pairs``. The
report is written after every start, so a stopped run keeps its finished pairs, and
``--resume-from`` continues their sequence on a fresh scratch root, on the same installed files.
A start that fails stays in the report and keeps the reads from passing. ``--trial-pairs`` runs
fewer pairs as a trial, which never passes the reads. Before the first pair, six cold starts of the
file copy measure the start noise; above the limit the run stops and judges nothing. ``--noise-only``
makes that check alone.

Answer cases are two files. Recall canary cases use the format that ``python -m
evermatter.recall_canary --cases`` reads. Query cases hold one query per line; each runs with the
graph lane on and off, and the run compares the top ten results in order and each hit's graph
flag. Every difference is reported, none is averaged away.

Isolation. A live service and a live lease coordinator run on a machine that rehearses, and an
unset ``EVERMATTER_STATE_ROOT`` falls back to the live state root. So the run refuses unless:

* the vault, the scratch root, the report directory and every path the run writes neither equal,
  sit inside nor contain a ``--never`` path (after symlinks resolve), and the scratch root is
  new or empty;
* it gives every child process its own state root, log directory, config path, lease state
  directory, temporary directory, home and working directory, all inside the scratch root, and
  strips every inherited ``EVERMATTER_*`` variable;
* an interpreter started as the children are started reports, from inside, the same settings
  (a ``.pth`` file or ``sitecustomize`` that sets one is caught there);
* its coordinator listens on a free port that is not 8765 or 8770, and no served process
  listens on any port (the run reads the sockets of each one and refuses a live port);
* every child sets ``FASTMCP_CHECK_FOR_UPDATES=off``, so no child asks PyPI for a newer release,
  and ``PYTHONDONTWRITEBYTECODE=1``, so none writes bytecode into the interpreter's install.

The driver runs on Linux only: it finds and stops its processes through /proc.

Use an installed build that supports store mode. The driver runs its migration and serving checks as shipped.

The JSON report may hold page paths of the vault it ran on; it goes only where ``--out`` says.
The Markdown summary opens with counts only, safe to quote.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import hashlib
import json
import math
import os
import random
import secrets
import shutil
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from evermatter.env_compat import SETTING_PREFIXES

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import e2e_product_loop as loop  # noqa: E402
import synth_vault  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent

#: The product's default ports for the served process and the lease coordinator, where a live
#: installation listens. The run never binds, nor talks to, either.
LIVE_PORTS = (8765, 8770)
#: The environment that a child may inherit: lookup of executables and the locale, nothing else.
PASS_THROUGH = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
#: What the in-interpreter check compares with the environment that the run passed.
GUARDED_PREFIXES = (*SETTING_PREFIXES, "XDG_")
GUARDED_NAMES = ("HOME", "TMPDIR", "PYTHONPATH")
LEASE_VAULT_ID = "store-rehearsal"
LEASE_REPLICA_ID = "rehearsal-service"
#: The run's lease term: a service's default (`writer_lease.LeaseConfig`), not the journey's short
#: test lease, which one operation on a real vault under load outlasts. A copy, because this
#: process builds the run's environment before it may import product code (see "Isolation").
LEASE_TTL = 30.0


class Refusal(Exception):
    """The run would not be isolated, or an input is unusable; the message says what to change."""


# --- Isolation ------------------------------------------------------------------------------


def _resolved(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _overlap(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def folds_case(path: Path) -> bool:
    """Whether the volume under ``path`` reads two names that differ in case as one name.

    Asks the filesystem, as the product does (``vault._probe_casefolds``): the nearest existing
    ancestor whose name re-cases to a sibling of the same length must give the same file back.
    No such ancestor gives False, which compares the paths exactly, as before.
    """
    for ancestor in (path, *path.parents):
        swapped = ancestor.name.swapcase()
        if not ancestor.exists() or swapped == ancestor.name or len(swapped) != len(ancestor.name):
            continue
        sibling = ancestor.parent / swapped
        return sibling.exists() and os.path.samefile(ancestor, sibling)
    return False


def refuse_overlaps(paths: Mapping[str, Path], never: Sequence[Path], *, guarded_as: str = "--never path") -> None:
    """Refuse a path that equals, sits inside or contains a path the run must never touch."""
    guarded = [(_resolved(path), folds_case(_resolved(path))) for path in never]
    for label, path in paths.items():
        resolved = _resolved(path)
        for protected, folds in guarded:
            same = (
                _overlap(Path(str(resolved).casefold()), Path(str(protected).casefold()))
                if folds
                else _overlap(resolved, protected)
            )
            if same:
                raise Refusal(
                    f"{label} ({resolved}) equals, sits inside or contains the {guarded_as} "
                    f"{protected}. Choose a {label} outside it."
                )


def refuse_shared_files(vault: Path) -> None:
    """Refuse a vault that shares file data with another tree, as a hard-linked copy does."""
    shared = 0
    for directory, _folders, names in os.walk(vault):
        shared += sum(os.lstat(Path(directory, name)).st_nlink > 1 for name in names)
    if shared:
        raise Refusal(
            f"{shared} files of the vault have more than one hard link, so a write could reach "
            "the tree they are linked to. Copy the vault with `cp -a` or rsync, not `cp -al`."
        )


def is_listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def check_port(port: int, label: str) -> int:
    if port in LIVE_PORTS:
        raise Refusal(f"{label} port {port} is where a live installation listens by default.")
    if is_listening(port):
        raise Refusal(f"{label} port {port} already has a listener. Choose a free port.")
    return port


def free_port() -> int:
    """A free loopback port, checked by the same rule as an explicit one."""
    (reservation,) = loop._reserve_port_reservations(1)
    with reservation:
        return check_port(int(reservation.getsockname()[1]), "chosen")


@dataclasses.dataclass(frozen=True)
class Layout:
    """Everything the run writes, all under the scratch root except the vault copy and ``out``."""

    vault: Path
    scratch: Path
    out: Path

    @property
    def home(self) -> Path:
        return self.scratch / "home"

    @property
    def state(self) -> Path:
        return self.scratch / "state"

    @property
    def logs(self) -> Path:
        return self.scratch / "logs"

    @property
    def config(self) -> Path:
        return self.home / "exomem-config.json"

    @property
    def lease(self) -> Path:
        return self.scratch / "lease"

    @property
    def tmp(self) -> Path:
        return self.scratch / "tmp"

    @property
    def work(self) -> Path:
        return self.scratch / "work"

    @property
    def coordinator_db(self) -> Path:
        return self.scratch / "coordinator" / "leases.sqlite"

    @property
    def export(self) -> Path:
        return self.scratch / "export"

    def writes(self) -> dict[str, Path]:
        """Each path the run writes, by the name a refusal gives it."""
        return {
            "vault": self.vault,
            "scratch root": self.scratch,
            "report directory": self.out,
        }


@dataclasses.dataclass(frozen=True)
class Settings:
    """The run's own coordinator port and credentials. The tokens are new for each run."""

    coordinator_port: int
    writer_token: str
    operator_token: str

    @property
    def coordinator_url(self) -> str:
        return f"http://127.0.0.1:{self.coordinator_port}"


@dataclasses.dataclass(frozen=True)
class Vectors:
    """The vector backend on, from a model cache that the run never downloads into.

    A service embeds on the CPU, and its own model is slow there on a large vault. The recovery check
    compares two waits on one drain, so a smaller `model` answers it, and answers it more strictly:
    the ordinary lag that bounds the recovery is shorter.
    """

    model_cache: Path
    cpu_threads: int | None = None
    model: str | None = None


#: Turns the product's recall job off. The job encodes beside whatever is being timed.
REEMBED_ENV = "EVERMATTER_RECALL_REEMBED"


def child_env(
    layout: Layout,
    settings: Settings,
    *,
    file_watcher: bool = True,
    vectors: Vectors | None = None,
) -> dict[str, str]:
    """The whole environment of every child: a closed list, never a copy of the caller's."""
    env = {name: os.environ[name] for name in PASS_THROUGH if name in os.environ}
    env.update(
        {
            "HOME": str(layout.home),
            "TMPDIR": str(layout.tmp),
            "XDG_STATE_HOME": str(layout.state / "xdg"),
            "XDG_CACHE_HOME": str(layout.home / "cache"),
            "XDG_CONFIG_HOME": str(layout.home / "config"),
            "XDG_DATA_HOME": str(layout.home / "data"),
            "FASTMCP_HOME": str(layout.home / "fastmcp"),
            "PYTHONUTF8": "1",
            # No bytecode cache written into the interpreter's own install, which may be shared.
            "PYTHONDONTWRITEBYTECODE": "1",
            # FastMCP's banner asks PyPI for a newer release; the run makes no outbound request.
            "FASTMCP_CHECK_FOR_UPDATES": "off",
            # The writer lease, on this run's coordinator. `single-host` takes a loopback origin.
            "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
            "EVERMATTER_WRITER_LEASE_URL": settings.coordinator_url,
            "EVERMATTER_WRITER_LEASE_VAULT_ID": LEASE_VAULT_ID,
            "EVERMATTER_WRITER_LEASE_REPLICA_ID": LEASE_REPLICA_ID,
            "EVERMATTER_WRITER_LEASE_TOKEN": settings.writer_token,
            "EVERMATTER_WRITER_LEASE_TTL": str(LEASE_TTL),
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(layout.lease),
            "EVERMATTER_VAULT_PATH": str(layout.vault),
            "EVERMATTER_STATE_ROOT": str(layout.state),
            "EVERMATTER_LOG_DIR": str(layout.logs),
            "EVERMATTER_CONFIG_PATH": str(layout.config),
            # Lexical answers only, as the design's offline runs; no model or media extraction.
            "EVERMATTER_DISABLE_EMBEDDINGS": "1",
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
            "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_DISABLE_RELEVANCE_CHECK": "1",
            "EVERMATTER_DISABLE_QUERY_LOG": "1",
            "EVERMATTER_DISABLE_RANKING_CONFIG": "1",
            "EVERMATTER_DISABLE_MODE_WATCH": "1",
        }
    )
    if not file_watcher:
        env["EVERMATTER_DISABLE_FILE_WATCHER"] = "1"
    if vectors is not None:
        # The served model loads from the cache as it stands: the hub's offline switch stops any
        # download, so a missing model fails the start instead of fetching gigabytes mid-run.
        del env["EVERMATTER_DISABLE_EMBEDDINGS"]
        env["HF_HOME"] = str(vectors.model_cache)
        env["HF_HUB_OFFLINE"] = "1"
        # The recall job stays off while anything is timed: it would take the processor from the timings.
        # In store mode it embeds the files outside the store, which the drain does not, so one start
        # before the read pairs runs it (`Acceptance.embed_outside_store`).
        env[REEMBED_ENV] = "off"
        if vectors.cpu_threads is not None:
            env["EVERMATTER_CPU_THREADS"] = str(vectors.cpu_threads)
        if vectors.model is not None:
            env["EVERMATTER_RECALL_MODEL"] = vectors.model
            env["EVERMATTER_EMBED_BACKEND"] = "torch"
            # For the offline step alone: a serving process hides every GPU from itself.
            env["EVERMATTER_EMBED_DEVICE"] = "gpu"
    return env


def _guarded(environment: Mapping[str, str]) -> dict[str, str]:
    return {
        name: value
        for name, value in environment.items()
        if name.startswith(GUARDED_PREFIXES) or name in GUARDED_NAMES
    }


#: Where the product that an interpreter imports comes from, read from the installed distribution's
#: own records: whether its RECORD lists the imported module file, and whether its direct_url.json
#: names an editable install. `build_verdict` judges it. It also hashes the listed files as they are on
#: disk, which is what a resume compares.
_BUILD_PROBE = """
import csv, hashlib, json
from importlib import metadata
from pathlib import Path


def build_origin():
    import evermatter
    module = Path(evermatter.__file__).resolve()
    try:
        dist = metadata.distribution("evermatter")
    except metadata.PackageNotFoundError:
        return {"distribution": None}
    record = dist.read_text("RECORD")
    direct = dist.read_text("direct_url.json")
    try:
        info = json.loads(direct) if direct else {}
        editable = isinstance(info, dict) and (info.get("dir_info") or {}).get("editable") is True
    except (AttributeError, ValueError):
        editable = None  # an unreadable record of the install's origin
    # The wheel's own files as they are on disk now, so that an edit in place shows. What the installer
    # writes itself (the metadata folder, scripts outside site-packages) differs between two installs of
    # one wheel.
    files = []
    for row in csv.reader((record or "").splitlines()):
        if len(row) > 1 and row[1] and not row[0].startswith("..") and ".dist-info/" not in row[0]:
            try:
                files.append((row[0], hashlib.sha256(Path(dist.locate_file(row[0])).read_bytes()).hexdigest()))
            except OSError:
                files.append((row[0], None))
    files.sort()
    return {
        "distribution": dist.metadata["Name"],
        "version": dist.version,
        "listed": record is not None and any(
            row and Path(dist.locate_file(row[0])).resolve() == module
            for row in csv.reader(record.splitlines())
        ),
        "editable": editable,
        "files_sha256": hashlib.sha256(json.dumps(files).encode()).hexdigest() if files else None,
    }
"""

#: Run by the children's interpreter, so that the answer comes from inside it, after every `.pth`
#: file and `sitecustomize` has run. It prints what the product would resolve.
_INTERPRETER_PROBE = _BUILD_PROBE + """
import json, os, sys, tempfile
from pathlib import Path
from evermatter import logging_config, mode, state_paths, writer_lease
lease = writer_lease.LeaseConfig.from_env()
print(json.dumps({
    "build": build_origin(),
    "environment": {k: v for k, v in os.environ.items()},
    "state_root": str(state_paths.state_store_root()),
    "vault_state_dir": str(state_paths.vault_state_dir(Path(sys.argv[1]))),
    "log_dir": str(logging_config.resolve_log_dir()),
    "config_path": str(mode.config_path()),
    "lease_url": lease.url,
    "lease_state_dir": str(lease.state_dir),
    "temp_dir": tempfile.gettempdir(),
    "home": str(Path.home()),
    "cwd": os.getcwd(),
}))
"""


def check_interpreter(
    python: str, env: Mapping[str, str], layout: Layout, settings: Settings
) -> dict[str, Any]:
    """Start an interpreter as the children start, and refuse unless it resolves only to scratch.

    Returns what the interpreter reported, for the report.
    """
    done = subprocess.run(
        [python, "-c", _INTERPRETER_PROBE, str(layout.vault)],
        env=dict(env),
        cwd=layout.work,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        raise Refusal(
            f"the isolated interpreter could not resolve its settings:\n{done.stderr[-1500:]}"
        )
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    arrived = _guarded(seen.pop("environment"))
    passed = _guarded(env)
    if arrived != passed:
        names = sorted(
            name for name in arrived.keys() | passed.keys() if arrived.get(name) != passed.get(name)
        )
        raise Refusal(
            f"the interpreter's environment differs from the one that the run passed for {names}. "
            "A `.pth` file or `sitecustomize` in its environment sets them. "
            "Use another interpreter."
        )
    where = {
        "state root": seen["state_root"],
        "vault state directory": seen["vault_state_dir"],
        "log directory": seen["log_dir"],
        "config path": seen["config_path"],
        "lease state directory": seen["lease_state_dir"],
        "temporary directory": seen["temp_dir"],
        "home": seen["home"],
        "working directory": seen["cwd"],
    }
    scratch = _resolved(layout.scratch)
    for label, value in where.items():
        if not _resolved(value).is_relative_to(scratch):
            raise Refusal(
                f"the interpreter resolves its {label} to {value}, outside the scratch root."
            )
    if seen["lease_url"] != settings.coordinator_url:
        raise Refusal(
            f"the interpreter's lease coordinator is {seen['lease_url']}, not the run's own."
        )
    return seen


def preflight(
    layout: Layout,
    never: Sequence[Path],
    settings: Settings,
    *,
    python: str = sys.executable,
    vectors: Vectors | None = None,
) -> dict[str, Any]:
    """Refuse unless the run is isolated; create the scratch tree; return what was proved."""
    if not never:
        raise Refusal(
            "pass at least one --never path, such as the live vault and the live state root."
        )
    refuse_overlaps(layout.writes(), never)
    if not layout.vault.is_dir():
        raise Refusal("the vault copy is not a directory.")
    for label, path in (("scratch root", layout.scratch), ("report directory", layout.out)):
        if _overlap(_resolved(path), _resolved(layout.vault)):
            raise Refusal(f"the {label} and the vault copy must not contain each other.")
    if layout.scratch.exists() and any(layout.scratch.iterdir()):
        raise Refusal("the scratch root is not empty. Every run starts from fresh state.")
    refuse_shared_files(layout.vault)
    check_port(settings.coordinator_port, "coordinator")
    for directory in (
        layout.home,
        layout.state,
        layout.logs,
        layout.lease,
        layout.tmp,
        layout.work,
        layout.coordinator_db.parent,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    seen = check_interpreter(python, child_env(layout, settings, vectors=vectors), layout, settings)
    return {"interpreter": seen, "never_paths": len(never)}


# --- The run's own processes ------------------------------------------------------------------

#: How long a served process may take to answer its first request, and an ordinary request.
START_TIMEOUT = 240.0
REQUEST_TIMEOUT = 180.0
#: A step that reads or rebuilds every page of a real vault: a sidecar build, a migrate, a fresh
#: derivation, a pass of cold finds. Each took about 20 minutes on a 15,000-page copy under load,
#: and over an hour on a loaded host; `--long-step-seconds` raises it for such a host.
LONG_STEP_SECONDS = 3600.0


def _process_table() -> dict[int, int]:
    """Parent of every process that can be read, from /proc."""
    parents: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError, IndexError, ValueError):
                parents[int(entry.name)] = int(
                    (entry / "stat").read_text().rsplit(")", 1)[1].split()[1]
                )
    return parents


def descendants(pid: int) -> list[int]:
    """Every process below ``pid``."""
    parents = _process_table()
    found: list[int] = []
    frontier = [pid]
    while frontier:
        frontier = [c for c, parent in parents.items() if parent in frontier and c not in found]
        found.extend(frontier)
    return found


def listening_ports(pids: Sequence[int]) -> list[int]:
    """TCP ports that any of ``pids`` listens on, read from /proc."""
    inodes: set[str] = set()
    for pid in pids:
        with contextlib.suppress(OSError):
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                with contextlib.suppress(OSError):
                    target = os.readlink(fd)
                    if target.startswith("socket:["):
                        inodes.add(target[8:-1])
    ports: set[int] = set()
    for table in ("tcp", "tcp6"):
        with contextlib.suppress(OSError):
            for line in Path(f"/proc/net/{table}").read_text().splitlines()[1:]:
                columns = line.split()
                # State 0A is LISTEN; column 9 is the socket inode.
                if columns[3] == "0A" and columns[9] in inodes:
                    ports.add(int(columns[1].rsplit(":", 1)[1], 16))
    return sorted(ports)


class Rig:
    """The coordinator and the owner's offline commands, in the isolated environment."""

    def __init__(
        self,
        layout: Layout,
        settings: Settings,
        python: str = sys.executable,
        *,
        file_watcher: bool = True,
        vectors: Vectors | None = None,
    ) -> None:
        self.layout = layout
        self.settings = settings
        self.python = python
        self.env = child_env(layout, settings, file_watcher=file_watcher, vectors=vectors)
        self.coordinator: subprocess.Popen[str] | None = None
        self.serves = 0

    # The coordinator runs for the whole rehearsal and is never restarted.
    def start_coordinator(self, timeout: float = 60.0) -> None:
        env = dict(self.env)
        env["EVERMATTER_LEASE_COORDINATOR_DB"] = str(self.layout.coordinator_db)
        env["EVERMATTER_LEASE_COORDINATOR_TOKEN"] = self.settings.writer_token
        env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] = self.settings.operator_token
        log_path = self.layout.logs / "coordinator.log"
        with log_path.open("w", encoding="utf-8") as log:
            self.coordinator = subprocess.Popen(
                [
                    self.python,
                    "-m",
                    "evermatter.lease_coordinator",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.settings.coordinator_port),
                    "--database",
                    str(self.layout.coordinator_db),
                ],
                cwd=self.layout.work,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        url = f"{self.settings.coordinator_url}/v1/vaults/{LEASE_VAULT_ID}/lease"
        loop._wait_http_ready(
            lambda: loop._http_json(url, token=self.settings.writer_token, timeout=1.0)[0] == 200,
            proc=self.coordinator,
            deadline=time.monotonic() + timeout,
            log=log_path,
            label="the run's lease coordinator",
        )

    def cli(
        self,
        *arguments: str,
        operator: bool = False,
        wait_for_lease: bool = False,
        timeout: float = 600.0,
    ) -> subprocess.CompletedProcess[str]:
        """An offline owner command; ``operator`` adds the run's operator credential to it alone."""
        env = dict(self.env)
        if operator:
            env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] = self.settings.operator_token
        return loop._owner_cli(
            Path(self.python),
            env,
            self.layout.work,
            "-m",
            "evermatter",
            *arguments,
            timeout=timeout,
            wait_for_lease=wait_for_lease,
        )

    def cli_json(self, what: str, *arguments: str, **options: Any) -> dict[str, Any]:
        return loop._owner_json(self.cli(*arguments, **options), what)

    def store_json(self, name: str, *arguments: str, **options: Any) -> dict[str, Any]:
        """A `store-mode` command and its JSON answer; a refusal is an answer, so it is returned.

        The exit status is under ``_exit``; an answer that is not JSON is under ``unparsed``, and
        a refusal's code, which the command prints as a ``VAULT_STORE_CODE: message`` stderr line,
        under ``code``.
        """
        done = self.cli(
            "store-mode", name, *arguments, "--vault", str(self.layout.vault), **options
        )
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        try:
            data = json.loads(lines[-1])
        except (IndexError, ValueError):
            data = {"unparsed": (done.stdout[-300:] + done.stderr[-300:]).strip()}
            for line in done.stderr.splitlines():
                # An earlier stderr line, such as a log warning, must not hide the refusal's own line.
                head, colon, _ = line.partition(":")
                if colon and head.startswith("VAULT_STORE_") and not any(c.isspace() for c in head):
                    data["code"] = head
                    break
        if not isinstance(data, dict):
            data = {"unparsed": str(data)[:300]}
        data["_exit"] = done.returncode
        return data

    def child(
        self,
        program: str,
        payload: Any = None,
        timeout: float = 900.0,
        *,
        operator: bool = False,
    ) -> Any:
        """Run ``program`` in an interpreter set up as the served process is; return its JSON."""
        env = dict(self.env)
        if operator:
            env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] = self.settings.operator_token
        done = subprocess.run(
            [self.python, "-c", program, str(self.layout.vault)],
            input=json.dumps(payload),
            env=env,
            cwd=self.layout.work,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if done.returncode != 0:
            # The exception's own line first: a step's error is cut short, and a traceback's tail
            # would push the refusal code out of it.
            lines = done.stderr.strip().splitlines() or [""]
            raise RuntimeError(
                f"a helper process failed ({done.returncode}): {lines[-1]}\n{done.stderr[-1500:]}"
            )
        return json.loads(done.stdout.strip().splitlines()[-1])

    def close(self) -> None:
        """Take the coordinator down; the run leaves nothing listening."""
        coordinator, self.coordinator = self.coordinator, None
        if coordinator is not None and coordinator.poll() is None:
            os.killpg(coordinator.pid, signal.SIGKILL)
            coordinator.wait(timeout=30)


class Served:
    """One served process, reached through the owner's local stdio door.

    The remote door needs an OAuth identity, so a rehearsal cannot use it. The stdio door runs the
    same server and lifecycle code with the owner as caller, and it listens on no port at all.
    """

    def __init__(
        self,
        rig: Rig,
        label: str,
        *,
        env: Mapping[str, str] | None = None,
        program: Sequence[str] = ("-m", "evermatter"),
    ) -> None:
        self.rig = rig
        self.env = dict(rig.env if env is None else env)
        self.program = list(program)
        rig.serves += 1
        self.label = f"{rig.serves:03d}-{label}"
        self.client: Any = None
        self.pid = 0
        self.listening: list[int] = []
        self.start_seconds = 0.0
        self.started_at = 0.0

    async def __aenter__(self) -> Served:
        from fastmcp import Client
        from fastmcp.client.transports import StdioTransport

        transport = StdioTransport(
            command=self.rig.python,
            args=[*self.program, "--transport", "stdio"],
            env=self.env,
            cwd=str(self.rig.layout.work),
            keep_alive=False,
            log_file=self.rig.layout.logs / f"served-{self.label}.log",
        )
        self.client = Client(transport, timeout=REQUEST_TIMEOUT, init_timeout=START_TIMEOUT)
        started, self.started_at = time.monotonic(), time.time()
        await asyncio.wait_for(self.client.__aenter__(), START_TIMEOUT + 30)
        self.start_seconds = round(time.monotonic() - started, 1)
        mine = [
            pid
            for pid in descendants(os.getpid())
            if b"--transport" in Path(f"/proc/{pid}/cmdline").read_bytes()
        ]
        if len(mine) != 1:
            raise RuntimeError(f"expected one served process, found {len(mine)}")
        self.pid = mine[0]
        self.listening = listening_ports([self.pid, *descendants(self.pid)])
        if set(self.listening) & set(LIVE_PORTS):
            raise Refusal(f"the served process listens on {self.listening}, a live port.")
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.pid and Path(f"/proc/{self.pid}").exists():
            await self.stop()

    def alive(self) -> bool:
        return bool(self.pid) and Path(f"/proc/{self.pid}").exists()

    async def stop(self) -> dict[str, Any]:
        """Close the session as a client does, and say whether the process left in time."""
        started = time.monotonic()
        peak_mb = self.peak_rss_mb()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.client.__aexit__(None, None, None), 90)
        deadline = time.monotonic() + 30
        while self.alive() and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        clean = not self.alive()
        if not clean:
            self.kill()
        return {
            "clean_exit": clean,
            "seconds": round(time.monotonic() - started, 1),
            "peak_rss_mb": peak_mb,
        }

    def peak_rss_mb(self) -> int | None:
        """The served process's resident-memory high-water mark so far, from the kernel."""
        with contextlib.suppress(OSError, ValueError, IndexError):
            for line in Path(f"/proc/{self.pid}/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) // 1024
        return None

    def kill(self) -> None:
        """SIGKILL the served process and everything below it, as `kill -9` of the unit does."""
        for pid in (*descendants(self.pid), self.pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    async def discard(self) -> None:
        """Drop the client of a process that was killed."""
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.client.__aexit__(None, None, None), 30)


def body(result: Any) -> Any:
    """What a tool call returned, without the transport wrapper."""
    data = result.data if isinstance(result.data, dict) else result.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        return data["result"]
    return data


async def call(client: Any, name: str, arguments: dict[str, Any], *, key: str | None = None) -> Any:
    """One tool call. ``key`` is the call's replay identity, as a client that retries sends it."""
    meta = None
    if key is not None:
        from evermatter.command_surface import MCP_IDEMPOTENCY_META_KEY

        meta = {MCP_IDEMPOTENCY_META_KEY: key}
    result = await asyncio.wait_for(
        client.call_tool(name, arguments, raise_on_error=False, meta=meta), REQUEST_TIMEOUT
    )
    return body(result)


#: The writer's own answer for an accepted write that is still executing. It carries no `retry`,
#: and the documented client step is to repeat the same call under the same identity.
PENDING_CODE = "MUTATION_ACKNOWLEDGEMENT_PENDING"
#: How long one write may be repeated for, and the pause when the refusal names none.
RETRY_BOUND_SECONDS = 900.0
RETRY_PAUSE = 2.0


def retry_pause(data: Any) -> float | None:
    """Seconds to wait before repeating an unchanged call, or None when no repeat should follow.

    A refusal names its own next step: `retry` holds the tool and what to change, and `after_s`
    is the wait it advises. Only a repeat that changes nothing keeps the call's identity.
    """
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return None
    retry = error.get("retry")
    if isinstance(retry, dict) and not retry.get("arguments"):
        return min(float(retry.get("after_s") or RETRY_PAUSE), 30.0)
    return RETRY_PAUSE if error.get("code") == PENDING_CODE else None


async def call_write(client: Any, op: dict[str, Any]) -> tuple[Any, int]:
    """A write, repeated under its own identity for as long as the refusal asks for a repeat."""
    repeats = 0
    deadline = time.monotonic() + RETRY_BOUND_SECONDS
    while True:
        data = await call(client, op["tool"], op["arguments"], key=op["key"])
        pause = retry_pause(data)
        if pause is None or time.monotonic() > deadline:
            return data, repeats
        repeats += 1
        await asyncio.sleep(pause)


def refusal_code(data: Any) -> str | None:
    """The code of a refused call. The error shape is the product's own, not a word list."""
    if isinstance(data, dict):
        error = data.get("error") or (data.get("diagnostics") or {}).get("error")
        if isinstance(error, dict):
            return str(error.get("code"))
    return None


def describe(differences: Sequence[dict[str, Any]]) -> list[str]:
    return [
        f"table {d['table']}: {len(d['keys'])} key(s) differ, e.g. {', '.join(d['keys'][:5])}"
        for d in differences
    ]


#: A failed kill step prints at most this many items of each list, each cut to ``REASON_WIDTH``
#: characters; the report keeps them whole.
REASONS_SHOWN = 3
REASON_WIDTH = 120


def kill_failure_lines(trial: dict[str, Any], trigger_error: str | None) -> list[str]:
    """Why a kill step failed, one short line per reason, printed under its step line."""
    lines = []
    if trigger_error:
        committed = sum(op["outcome"] == "committed" for op in trial["ops"])
        seen = f", commit seen: {trial['commit_seen']}" if "commit_seen" in trial else ""
        lines.append(
            f"  {trigger_error}: {len(trial['ops'])} write(s), {committed} committed{seen}"
        )
    for label, key in (
        ("left for a person", "left_work_for_a_person"),
        ("wrong after recovery", "wrong_after_recovery"),
    ):
        items = trial[key]
        lines += [f"  {label}: {item}"[:REASON_WIDTH] for item in items[:REASONS_SHOWN]]
        if len(items) > REASONS_SHOWN:
            lines.append(f"  {label}: {len(items) - REASONS_SHOWN} more in the report")
    return lines


def write_output(path: Path, text: str) -> None:
    """Replace a directory entry without following a pre-existing output or staging link."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
            output.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_report(out: Path, report: dict[str, Any]) -> None:
    write_output(out / "report.json", json.dumps(report, indent=1, default=str))


def refusal_message(data: Any) -> str | None:
    """What a refused call said, so that the report shows the product's own words."""
    error = data.get("error") if isinstance(data, dict) else None
    return str(error.get("message"))[:240] if isinstance(error, dict) else None


def is_committed(data: Any) -> bool:
    operational = ((data or {}).get("diagnostics") or {}).get("operational") or {}
    return operational.get("state") == "committed" and operational.get("terminal") is True


async def await_warm(client: Any, bound: float = 240.0) -> float:
    """Wait until recall answers; a service that has just started refuses it for a while."""
    # Imported here so the product's settings load only after the rehearsal has set its environment.
    from evermatter.find import RetrievalIndexWarming, SearchDeadlineReached

    # The product's own retry codes for a search with no answer yet: the index is still warming, or the
    # search ran out of time reading it.
    not_yet_answered = (RetrievalIndexWarming.CODE, SearchDeadlineReached.CODE)
    started = time.monotonic()
    while True:
        data = await call(client, "search_memory", {"query": "warm", "limit": 1})
        if refusal_code(data) not in not_yet_answered:
            return round(time.monotonic() - started, 1)
        if time.monotonic() - started > bound:
            raise TimeoutError(f"recall was still warming after {bound:.0f} s")
        await asyncio.sleep(1.0)


# --- Helper programs: run in an interpreter that is set up as the served process is -----------

#: The product's own search command with the graph lane on and off (`--graph`, `--no-graph`). The
#: served door does not expose the graph switch, so these run offline, in one process, through the
#: command line's entry point. A bare `commands.op_find` call on the same vault returned no hit at
#: all in a probe, so it would have compared two empty answers.
_QUERY_CHILD = """
import contextlib, io, json, sys
from evermatter.__main__ import main
payload = json.loads(sys.stdin.read())
rows = []
for query in payload["queries"]:
    for graph in (True, False):
        row = {"query": query, "graph": graph}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            main(["search_memory", query, "--limit", str(payload["limit"]),
                  "--graph" if graph else "--no-graph", "--detail", "full", "--json"])
        envelope = json.loads(buffer.getvalue().strip().splitlines()[-1])
        if envelope.get("success"):
            row["hits"] = [
                {"path": hit.get("path"), "signals": hit.get("signals")}
                for hit in envelope["data"].get("hits") or []
            ]
        else:
            row["error"] = str(envelope.get("error"))[:300]
        rows.append(row)
print(json.dumps(rows))
"""

#: Every table of the store is in exactly one of the lists below, so the run either compares a table with
#: something that the store did not write for itself, or names why not. A test reads the store's table
#: registry (`store_guard.REGISTRY`) and fails for a table in none of them or in two.
#:
#: (a) The whole-table diff after the re-migration (`_VERIFY_CHILD`): the rows that the files derive, and the
#: rows that hold the files themselves.
DERIVED_TABLES = (
    "pages", "wikilink_keys", "semantic_units", "unit_row_keys", "unit_categories", "unit_revisions",
    "fts", "title_fts", "tri", "unit_fts", "name_mention_fts",
    "graph_nodes", "graph_edges", "graph_parent_refs", "graph_dependencies", "graph_dependency_coverage",
    "graph_unit_links", "graph_unit_categories",
    "identities", "prior_paths", "inbound_links", "inbound_sources",
    "page_admission", "page_scope_set", "scope_set", "scope_set_queue",
    "store_unit_block_names", "store_unit_block_conflicts",
)
FILE_TABLES = ("store_pages", "store_binaries", "store_manifest", "store_path_keys")
#: (b) The lineage comparison after serving (`_LINEAGE_CHILD`): a fresh derivation from the stored bytes.
LINEAGE_TABLES = (
    "sensitivity_items", "sensitivity_support", "sensitivity_names", "sensitivity_claims", "sensitivity_edges",
)
#: (c) A snapshot taken before the rollback, compared after the re-migration (`compare_relationships`,
#: `kept_rows_verdict` and `unit_aliases_verdict`). `KEPT_COLUMNS` are the rows that the store keeps of removed
#: pages. `ALIAS_COLUMNS` are the unit aliases, which the re-migration restores from the rollback's export.
KEPT_COLUMNS = {
    "sensitivity_retired": ("lookup_key", "class", "reverse", "name_id"),
    "sensitivity_removals": ("removal_id", "item", "label", "inherited", "unresolved", "inputs"),
    "sensitivity_retired_unknown": ("lookup_key", "reverse", "removal_id", "name_id"),
    "sensitivity_assessments": ("seq", "name_id", "prior", "assessed", "actor", "at"),
}
ALIAS_COLUMNS = {"store_unit_aliases": ("old_ref", "unit_id")}
#: What `_KEPT_ROWS_CHILD` reads before the rollback and again after the re-migration.
SNAPSHOT_COLUMNS = {**KEPT_COLUMNS, **ALIAS_COLUMNS}
SNAPSHOT_TABLES = ("store_relationships", "store_unit_ids", *SNAPSHOT_COLUMNS)
#: (d) Not compared, with the reason. The summary prints this list.
UNCOMPARED = (
    ("the mode switch, the schema and build stamps", (
        "store_mode", "store_mode_objects", "store_meta", "meta", "graph_meta", "catalogue_changes",
        "sqlite_schema", "sqlite_sequence", "alembic_version",
    )),
    ("work queues and their receipts", (
        "store_projection_queue", "store_derivation_queue", "graph_dependency_pass", "graph_name_mention_pass",
        "graph_name_mention_pass_entities", "store_unit_anchor_requests", "sensitivity_work", "sensitivity_owed",
    )),
    ("the history of earlier writes", ("store_audit",)),
    ("held outside edits, which a rollback exports or refuses over", ("store_held",)),
    ("exported by the rollback and not restored by the re-migration; only retired ids are checked against it", (
        "store_relationship_history",
    )),
    ("exported by the rollback and not restored by the re-migration; the run does not check the export", (
        "store_canonicity",
    )),
    ("the reviews of detached links, which the rollback does not export, so a re-migration loses them", (
        "store_unit_referrer_reviews",
    )),
    ("Records tables, which neither the rollback nor the migration writes", (
        "items", "item_versions", "item_rows", "item_sources", "item_references", "item_reference_state",
        "projection_state", "held_candidates", "collection_manifests", "collection_types",
        "collection_type_versions", "collections", "audit_effects", "txns", "import_jobs", "import_members",
        "import_rejections", "query_cursor_state", "query_projection_mappings", "rollup_buckets",
        "rollup_definitions", "rollup_members", "field_spans", "field_span_state", "timeline_points",
        "typed_encoding_mappings", "typed_field_epochs", "typed_value_formats", "version_effective",
        "version_identity", "version_source_bindings", "item_dates", "item_date_state",
    )),
)
UNCOMPARED_TABLES = tuple(table for _, tables in UNCOMPARED for table in tables)

#: The migrate verification again, on the live store: whole-table diff against what the files
#: derive, SQLite's own integrity check, and the store's size. A projection writes a file after the
#: commit that stored its page, so the file's modification time is never the stored one. The derived
#: copy takes the stored time first and the run counts the pages where the two differ.
#: A store-mode projection appends a managed relationships block to a page's file, and every import
#: strips it, so the store never holds it, and the store's graph holds the stored relationships as
#: edges of their own. The derivation reads the files as they are, so a page with a block differs in
#: every row derived from its bytes. The child excuses only the differences that the explained-difference
#: rule of `remigrated_store_verdict` names, counts them in `explained`, and lists every other one.
#: Limit: the excuse covers every derived row of a page with a block, so a derivation defect on such a
#: page passes this check, and the run reports only how many rows it excused (`explained`). The sound
#: check derives from the stripped bytes, which needs a second vault: a copy doubles the vault on disk,
#: and a hard link changes the original file's ctime, which the service's file signature reads. A copy
#: of the block pages alone does not do: a page's graph edges resolve against every page's catalogue
#: rows, and its inbound rows come from the pages that link to it.
#:
#: The tables that hold the files themselves (`FILE_TABLES`) have no derivation to compare with, so the
#: child reads the files again, as the migration does, and lists each row that differs from them.
_VERIFY_CHILD = """
import hashlib, json, os, sqlite3, sys, tempfile
from pathlib import Path
from evermatter import layout
from evermatter.collection_store import connection
from evermatter.governance import membership, page_admission, policy
from evermatter.vault_store import migrate, ownership, path_keys, relationship_files, verify
from evermatter.vault_store.write import frontmatter_json
verify.KEYS_REPORTED = 1_000_000  # every differing key, not the first five
vault = Path(sys.argv[1])
layout.bind(vault)
store = connection.store_path(vault)

def block_pages(vault):
    found = {}
    for folder, _dirs, files in os.walk(vault):
        for name in files:
            if name.lower().endswith(".md"):
                source = Path(folder) / name
                raw = source.read_bytes()
                body = relationship_files.strip_block(raw)
                if body != raw:
                    found[source.relative_to(vault).as_posix()] = body
    return found

def page_of(conn, table, key):
    for schema in ("main", "expected"):
        columns = [row[1] for row in conn.execute(f'PRAGMA {schema}.table_info("{table}")')]
        if not columns:
            continue
        for column in ("path", "source_path"):
            if column in columns and column != columns[0]:
                row = conn.execute(
                    f'SELECT "{column}" FROM {schema}."{table}" WHERE "{columns[0]}" = ?', (key,)
                ).fetchone()
                if row is not None:
                    return row[0]
    return key

def file_rows_wrong(conn, vault):
    pages, binaries, manifest = {}, {}, {}
    for owned, fact, body in migrate.snapshot(vault):
        if owned.ownership is ownership.Ownership.RELATIONS:
            manifest[owned.rel] = (fact.sha256, fact.size, None)
        elif body is None:
            binaries[owned.rel] = (fact.sha256, fact.size)
        else:
            held = relationship_files.strip_block(body) if ownership.is_markdown(owned.rel) else body
            digest = hashlib.sha256(held).hexdigest()
            pages[owned.rel] = (held, digest, len(held), frontmatter_json(held))
            manifest[owned.rel] = (fact.sha256, fact.size, None if digest == fact.sha256 else digest)
    keys = {path: (path_keys.key(path), path_keys.name_key(path)) for path in pages}
    keys.update({path: (path_keys.key(path), None) for path in binaries})
    expected = {
        "store_pages": ("body, sha256, size, frontmatter_json", pages),
        "store_binaries": ("sha256, size", binaries),
        "store_manifest": ("sha256, size, canonical_sha256", manifest),
        "store_path_keys": ("path_key, name_key", keys),
    }
    wrong = {}
    for table, (columns, rows) in expected.items():
        stored = {}
        for path, *values in conn.execute(f"SELECT path, {columns} FROM {table}"):
            if table == "store_pages" and isinstance(values[0], str):
                values[0] = values[0].encode()
            stored[path] = tuple(values)
        if differs := sorted(path for path in stored.keys() | rows.keys() if stored.get(path) != rows.get(path)):
            wrong[table] = differs
    return wrong

def queued_below(conn, key, parents):
    if not conn.execute("SELECT 1 FROM main.scope_set_queue WHERE path = ?", (key,)).fetchone():
        return False
    return any(
        row[0] in parents
        for schema in ("main", "expected")
        for row in conn.execute(f"SELECT inherit_path FROM {schema}.page_scope_set WHERE path = ?", (key,))
    )

def only_stored(conn, table, key):
    present = [
        conn.execute(f'SELECT 1 FROM {schema}."{table}" WHERE edge_key = ?', (key,)).fetchone() is not None
        for schema in ("main", "expected")
    ]
    return present == [True, False]

with tempfile.TemporaryDirectory() as scratch:
    expected = Path(scratch) / "expected.sqlite"
    verify.derive_expected(vault, expected)
    blocked = block_pages(vault)
    # The product's reader registers the SQL functions that a collection's expression indexes call,
    # so the integrity check can evaluate them. It is the unguarded one: the comparison attaches the derivation.
    conn = connection.open_reader(store, governed=False)
    drift = 0
    try:
        stored = dict(conn.execute("SELECT path, mtime_ns FROM pages"))
        derived = sqlite3.connect(expected)
        for path, mtime in derived.execute("SELECT path, mtime_ns FROM pages").fetchall():
            if path in stored and stored[path] != mtime:
                drift += 1
                derived.execute(
                    "UPDATE pages SET mtime_ns = ? WHERE path = ?", (stored[path], path)
                )
        derived.commit()
        derived.close()
        comparison = verify.compare_tables(conn, expected)
        body_differs = []
        for path, body in blocked.items():
            row = conn.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
            held = None if row is None else (row[0] if isinstance(row[0], bytes) else row[0].encode())
            if held != body:
                body_differs.append(path)
        explained = {"block_pages": 0, "stored_relationship_edges": 0, "queued_inheriting_rows": 0}
        class_policy = bool(policy.load(vault).class_scope_ids)
        differences = []
        conn.execute("ATTACH DATABASE ? AS expected", (str(expected),))
        try:
            for found in comparison.differences:
                left = []
                for composite in found.keys:
                    key = composite.split("|", 1)[0]
                    if found.table == "graph_edges" and key.startswith("stored:") and only_stored(conn, found.table, key):
                        explained["stored_relationship_edges"] += 1
                        continue
                    if found.table == "scope_set_queue" and conn.execute(
                        "SELECT 1 FROM main.scope_set_queue WHERE path = ?", (composite,)
                    ).fetchone():
                        continue  # work for the next service: the queue is judged on its own
                    page = page_of(conn, found.table, key)
                    if page in blocked and page not in body_differs:
                        explained["block_pages"] += 1
                        continue
                    # With no class scope the migration queues a page that inherits from a page with a
                    # block, and leaves its row to the service: judged after serving, as every queued row is.
                    if (found.table == "page_scope_set" and not class_policy
                            and queued_below(conn, key, blocked.keys() - set(body_differs))):
                        explained["queued_inheriting_rows"] += 1
                        continue
                    left.append(composite)
                if left:
                    differences.append({"table": found.table, "keys": left})
        finally:
            conn.execute("DETACH DATABASE expected")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        pages = conn.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0]
        queued = sorted(path for (path,) in conn.execute("SELECT path FROM scope_set_queue"))
        # The pages whose scope row can depend on what the migration rebuilt after it staged the rows:
        # those that hold a class in the rebuilt lineage, and those that inherit from a page whose row
        # the staging derived again without its relationships block. Read from the tables, never from
        # the queue. Under no class scope, two cases that a copy in good order does not have are left out
        # and show as queued and not expected: a blocked policy queues such a page itself, and a page below
        # an inheriting folder of such a page that had no row.
        owed = {path for (path,) in conn.execute(
            "SELECT p.path FROM store_pages p JOIN sensitivity_items i ON i.key = p.path "
            "WHERE EXISTS (SELECT 1 FROM sensitivity_support s WHERE s.item_id = i.item_id)"
        )}
        for path in blocked:
            owed.update(child for (child,) in conn.execute(
                "SELECT s.path FROM page_scope_set s JOIN store_pages p ON p.path = s.path WHERE s.inherit_path = ?",
                (path,),
            ))
        # File mode cannot load a policy with a class scope, so the migration derives no scope row under one. It
        # queues each page whose relationships block it strips, to derive that page's row in service, and with a
        # plain one the pages in its inheriting folders, none of which holds a row yet.
        for path in blocked if class_policy else ():
            if conn.execute("SELECT 1 FROM store_pages WHERE path = ?", (path,)).fetchone() is None:
                continue
            owed.add(path)
            facts = conn.execute("SELECT simple FROM page_admission WHERE path = ? AND facts_version = ?",
                                 (path, page_admission.FACTS_VERSION)).fetchone()
            if facts is None or facts[0]:
                for folder in membership.inheriting_folders(path):
                    # "/" sorts immediately before "0": the range is the pages below the folder.
                    owed.update(child for (child,) in conn.execute(
                        "SELECT path FROM store_pages WHERE path >= ? AND path < ?", (folder + "/", folder + "0")))
        scope_rows_held = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("page_scope_set", "scope_set")
        }
        file_tables_wrong = file_rows_wrong(conn, vault)
    finally:
        conn.close()
size = sum(
    os.path.getsize(f"{store}{suffix}")
    for suffix in ("", "-wal") if os.path.exists(f"{store}{suffix}")
)
print(json.dumps({
    "tables": len(comparison.tables), "compared_tables": list(comparison.tables), "differences": differences,
    "explained": explained, "file_tables_wrong": file_tables_wrong,
    "pages_with_a_relationships_block": len(blocked), "block_page_bodies_differ": body_differs,
    "integrity": integrity, "pages": pages, "store_bytes": size, "mtime_differs_on": drift,
    "scope_rows_queued": queued, "scope_rows_expected": sorted(owed),
    "class_policy": class_policy, "scope_rows_held": scope_rows_held,
}))
"""

#: Whether the service's scope pass has nothing left to derive for the current epoch (`finished`), and whether
#: no derivation is owed at all (`settled`). The lineage pass counts in both: a page whose classes it still
#: owes is unresolved in its stored row and in a fresh resolution alike.
_SCOPE_PASS_CHILD = """
import json, sys
from pathlib import Path
from evermatter import layout
root = Path(sys.argv[1])
layout.bind(root)
from evermatter.collection_store import connection
from evermatter.governance import scope_sets
from evermatter.vault_store import rederive, scope_pass, sensitivity_lineage
basis = scope_sets.current_basis(root)
conn = connection.open_reader(connection.store_path(root), governed=False)
try:
    record = scope_pass._load(conn)
    queued = conn.execute("SELECT COUNT(*) FROM scope_set_queue").fetchone()[0]
    lineage = sensitivity_lineage.pending(conn, root)
finally:
    conn.close()
done = basis is not None and record.epoch == basis.epoch and record.phase == scope_pass.DONE
settled = not queued and lineage != rederive.READY
print(json.dumps({"finished": done and settled, "settled": settled,
                  "pass_done_for_this_epoch": done, "queued": queued, "lineage": lineage}))
"""

#: The fresh side of both sensitivity comparisons: the product's own `rebuild`, then every Markdown file that the
#: store's index lists and the store does not own, from its bytes on disk. The registry pass derives these files too,
#: and in some builds `rebuild` alone leaves them out. A file whose item the store lost is derived like the others.
#: `_page_domain` is the earlier name of `page_domain`.
_FRESH_LINEAGE = """
from evermatter.vault_store import ownership, read, rederive, sensitivity_lineage

def rebuild_with_outside_files(conn, root, *, temp, rebuild=sensitivity_lineage.rebuild):
    rebuild(conn, root, temp=temp)
    listed = getattr(rederive, "page_domain", None) or rederive._page_domain
    outside = [path for (path,) in conn.execute(
        f"SELECT path FROM ({listed(conn)}) WHERE path NOT IN (SELECT key FROM temp.sensitivity_items) ORDER BY path"
    ) if ownership.classify(path) is not ownership.Ownership.PAGE]

    def file_bytes(path):
        found = read.page_source(conn, root, path)
        return None if found is None else found[0]

    for start in range(0, len(outside), sensitivity_lineage.TICK_ITEMS):
        sensitivity_lineage.derive_pages(conn, root, outside[start:start + sensitivity_lineage.TICK_ITEMS], file_bytes)

sensitivity_lineage.rebuild = rebuild_with_outside_files
"""

#: What became of the pages that the migration queued, read after the last serve. Each one is
#: resolved again from its stored bytes into a scratch database, with the product's own derivation,
#: which writes only there; its stored scope set must equal that one. No row in both is the answer
#: for a page that the product places by no row, and an unresolved row in both is an equal one, counted: with a
#: sensitivity label that cannot be read it stays withheld by design, as does a part or a frame whose parent
#: page is missing, else its cause is unknown. Under a class
#: policy no table diff covers these rows, so every stored page is compared. Before serving, `null` in place of the
#: paths compares only the pages that hold a row, and `open` names those whose row places the page where a
#: fresh resolution does not: only such a row could show a page that it should not.
#: The resolution reads the classes from the store's own lineage tables, so a lost class would show on both
#: sides. The product's doctor comparison derives every class again (`_FRESH_LINEAGE`), which is the other side.
_SCOPE_QUEUE_CHILD = """
import json, sqlite3, sys
from pathlib import Path
from evermatter import layout
layout.bind(Path(sys.argv[1]))
from evermatter.collection_store import connection
from evermatter import sensitivity_classes
from evermatter.governance import page_admission, scope_sets
""" + _FRESH_LINEAGE + """
root = Path(sys.argv[1])
paths = json.load(sys.stdin)
ROW = (
    "SELECT s.sha256, s.state, t.scope_ids FROM page_scope_set s "
    "LEFT JOIN scope_set t ON t.scope_set_id = s.scope_set_id WHERE s.path = ?"
)
conn = connection.open_reader(connection.store_path(root), governed=False)
fresh = sqlite3.connect(":memory:")

def body(path):
    row = conn.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
    if row is not None:
        return row[0] if isinstance(row[0], bytes) else row[0].encode()
    return (root / path).read_bytes() if (root / path).is_file() else None

differs, opened, unchecked, unresolved, by_label, parent_missing = [], [], [], [], [], []
try:
    page_admission.create_schema(fresh)
    scope_sets.create_schema(fresh)
    basis = scope_sets.current_basis(root)
    queue = {path for (path,) in conn.execute("SELECT path FROM scope_set_queue")}
    held_only, paths = paths is None, paths or []
    compared = set(paths)
    class_policy = basis is not None and bool(basis.policy.class_scope_ids)
    if held_only:
        # A queued page that holds a row is compared too: the row is there until the service derives it again.
        compared, queue = {path for (path,) in conn.execute("SELECT path FROM page_scope_set")}, set()
    elif class_policy:
        compared |= {path for (path,) in conn.execute("SELECT path FROM store_pages")}
    compared = sorted(compared - queue)
    # The classes are read from the store's lineage in one batch, as the service's own pass reads them.
    with sensitivity_lineage.reading(conn, compared if class_policy else None):
        for path in compared:
            stored = conn.execute(ROW, (path,)).fetchone()
            if conn.execute("SELECT 1 FROM store_pages WHERE path = ?", (path,)).fetchone() is None:
                if stored is not None:
                    differs.append(path)
                    opened.append(path)
                continue
            if basis is None or basis.blocked:
                unchecked.append(path)
                continue
            raw = body(path)
            page = scope_sets.parsed_page(root, path, raw)
            orphan = False
            for parent in page_admission.scope_parents(path, raw, page) or ():
                if (held := body(parent)) is not None:
                    page_admission.replace_row(fresh, parent, held, scope_sets.parsed_page(root, parent, held))
                else:
                    orphan = True
            scope_sets.refresh_row(fresh, root, path, raw, page, basis)
            if stored != fresh.execute(ROW, (path,)).fetchone():
                differs.append(path)
                if stored is not None and stored[1] == "resolved":
                    opened.append(path)
            elif stored is not None and stored[1] != "resolved":
                label = conn.execute(
                    "SELECT 1 FROM sensitivity_items i JOIN sensitivity_support s ON s.item_id = i.item_id "
                    "WHERE i.key = ? AND s.class = ?", (path, sensitivity_classes.UNKNOWN)).fetchone()
                if label is not None:
                    by_label.append(path)
                else:
                    (parent_missing if orphan else unresolved).append(path)
finally:
    conn.close()
    fresh.close()
print(json.dumps({"queued_before": len(paths), "left": sorted(queue & set(paths)),
                  "queued_by_later_saves": len(queue - set(paths)), "compared": len(compared),
                  "differs": differs, "open": opened, "unchecked": unchecked, "unresolved": unresolved,
                  "withheld_by_label": by_label, "parent_missing": parent_missing,
                  "classes": None if held_only else sensitivity_lineage.compare_with_fresh(root)}))
"""

#: Merges each folder spelled two ways that differ only by case into its canonical spelling, with
#: the product's own merge; prints the counts.
_PATH_VARIANTS_CHILD = """
import json, sys
from pathlib import Path
from evermatter import path_variants
root = Path(sys.argv[1])
preview = path_variants.preview(root)
merged = {"outcome": "unchanged"}
if preview.get("apply"):
    merged = path_variants.apply(
        root, plan_id=preview["plan_id"], why="merge case-variant folders on a rehearsal copy")
left = path_variants.preview(root)
print(json.dumps({key: merged.get(key) for key in ("outcome", "moved_count", "skipped_count")}
                 | {"splits_before": preview["split_count"], "splits_left": left["split_count"]}))
"""


#: Every stored page and the hash of its stored bytes, to compare with the files after rollback.
_PAGES_CHILD = """
import json, sqlite3, sys
from pathlib import Path
from evermatter.collection_store import connection
store = connection.store_path(Path(sys.argv[1]))
conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
try:
    rows = conn.execute("SELECT path, sha256 FROM store_pages ORDER BY path").fetchall()
finally:
    conn.close()
print(json.dumps(rows))
"""


# --- Answer cases ---------------------------------------------------------------------------

#: Fields that a rerun on the same bytes changes by design: a file's modification time and a
#: request's identity. A closed set of the product's own output fields, not a word list.
_VOLATILE = frozenset({"mtime", "request_id"})


def stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items() if k not in _VOLATILE}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(stable(value), sort_keys=True, default=str).encode()
    ).hexdigest()


async def run_canary(client: Any, cases: Sequence[Any]) -> list[dict[str, Any]]:
    """Each canary case through the served door: the canary's verdict and a digest of the answer."""
    from evermatter import recall_canary

    rows = []
    for case in cases:
        measured = await recall_canary.measure_call(client, case, REQUEST_TIMEOUT)
        answer = await call(client, case.tool, case.arguments)
        rows.append(
            {
                "case": case.id,
                "tool": case.tool,
                "outcome": measured.outcome,
                "failure": measured.failure,
                "ms": round(measured.elapsed_ms),
                "answer_sha256": digest(answer),
                "answer": stable(answer),
            }
        )
    return rows


#: How long a phase may wait for its lanes to finish warming. A lane that is still warming then is
#: recorded in the report rather than waited on: a lane that never settles must not hold the run.
LANES_WARM_SECONDS = 900.0


async def await_lanes_warm(client: Any, cases: Sequence[Any], bound: float) -> dict[str, Any]:
    """Repeat the search cases until no reply reports a lane still warming, within ``bound`` seconds.

    Some lanes fill their index only while searches run (the dataset-value lane builds a few datasets
    per request), so a phase measured on a fresh start answers from a partial index. Each phase is
    measured warm, so that two phases differ only by mode.
    """
    searches = [case for case in cases if case.tool == "search_memory"]
    started, passes = time.monotonic(), 0
    while searches:
        passes += 1
        warming = []
        for case in searches:
            # A caller that asks for timings keeps the reply's own `warming` block, which names each lane.
            # The tool takes the flag only inside `options`, beside the case's own options (its mode).
            options = {**(case.arguments.get("options") or {}), "include_timings": True}
            data = await call(client, case.tool, {**case.arguments, "options": options})
            if not isinstance(data, dict) or refusal_code(data) or not isinstance(data.get("hits"), list):
                raise RuntimeError(f"Search warm-up did not return results for {case.id}.")
            lanes = (data.get("warming") or {}).get("components")
            if lanes:
                warming.append({"case": case.id, "lanes": sorted(lanes)})
        if not warming:
            break
        if time.monotonic() - started > bound:
            return {"passes": passes, "seconds": round(time.monotonic() - started, 1), "still_warming": warming}
        await asyncio.sleep(1.0)
    return {"passes": passes, "seconds": round(time.monotonic() - started, 1), "still_warming": []}


#: The version of what a start waits for before its first timed call. Raise it with every change to those waits,
#: so that `--resume-from` cannot mix starts that were timed under two rules.
#: 1: recall answers and no lane reports itself warming. 2: the service has also logged the end of its warm-up.
#: 3: the three waits share one `--warm-bound`; before, each had its own.
TIMING_RULE = 3


def warm_seconds(start: Mapping[str, Any]) -> float:
    """What a start waited before it was timed. A run from before the third wait has no figure for it."""
    warm = start["warm"]
    return warm["recall_seconds"] + warm["lanes_seconds"] + warm.get("warm_up_seconds", 0.0)


def served_log(logs: Path) -> Path:
    """The server log under the name that the served release gave it: the old one while it exists."""
    old = logs / "exomem.log"
    return old if old.exists() or Path(f"{old}.1").exists() else logs / "evermatter.log"


async def await_warm_up_end(logs: Path, since: float, bound: float) -> float:
    """Wait until the process started at ``since`` logged the end of its warm-up; return the wait.

    The last steps of a warm-up degrade no lane, so no reply names them, but they compute beside a request
    and end in a full collection that stops it. A phase timed across them measures the warm-up.
    """
    started = time.monotonic()
    while True:
        # Newest first; the log may roll over between the start and the end of one warm-up.
        live = served_log(logs)
        for log in (live, Path(f"{live}.1")):
            for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else ()):
                if WARM_UP_ENDED not in line:
                    continue
                if datetime.fromisoformat(json.loads(line)["ts"]).timestamp() >= since:
                    return round(time.monotonic() - started, 1)
                break
        if time.monotonic() - started > bound:
            raise TimeoutError("The service did not finish its warm-up before the measurement")
        await asyncio.sleep(0.5)


def field_diff(first: Any, second: Any, path: str = "") -> list[dict[str, str]]:
    """The fields at which two answers differ, with short values."""
    found: list[dict[str, str]] = []
    if isinstance(first, dict) and isinstance(second, dict):
        for key in sorted(set(first) | set(second)):
            found += field_diff(first.get(key), second.get(key), f"{path}.{key}".lstrip("."))
    elif isinstance(first, list) and isinstance(second, list) and len(first) == len(second):
        for index, (one, two) in enumerate(zip(first, second, strict=True)):
            found += field_diff(one, two, f"{path}[{index}]")
    elif isinstance(first, str) and isinstance(second, str):
        if first != second:
            at = next(
                (i for i, (a, b) in enumerate(zip(first, second, strict=False)) if a != b),
                min(len(first), len(second)),
            )
            found.append(
                {
                    "field": path,
                    "first_differs_at": at,
                    "lengths": [len(first), len(second)],
                    "first": first[max(0, at - 30) : at + 50],
                    "second": second[max(0, at - 30) : at + 50],
                }
            )
    elif first != second:
        found.append({"field": path, "first": str(first)[:120], "second": str(second)[:120]})
    return found


def slim(answers: dict[str, Any]) -> dict[str, Any]:
    """The answers without the kept bodies: the report holds digests; the comparison, fields."""
    return {
        **answers,
        **{
            name: [{k: v for k, v in row.items() if k != "answer"} for row in answers[name]]
            for name in ("canary", "canary_settled")
        },
    }


def compare_canary(first: Sequence[dict[str, Any]], second: Sequence[dict[str, Any]]) -> list[dict]:
    """Every case whose verdict or answer differs between two runs, with every field that differs.

    The reply's `notice` (results that may be incomplete) comes first: sorted keys put it after the
    hits, and the report keeps no answer bodies to read it from later.
    """
    found = []
    for a, b in zip(first, second, strict=True):
        if {k: v for k, v in a.items() if k != "ms"} == {k: v for k, v in b.items() if k != "ms"}:
            continue
        fields = field_diff(a["answer"], b["answer"])
        fields.sort(key=lambda field: field["field"] != "notice")
        found.append({
            "case": a["case"],
            "first_outcome": a["outcome"],
            "second_outcome": b["outcome"],
            "differing_fields": len(fields),
            "fields": fields,
        })
    return found


def compare_queries(
    first: Sequence[dict[str, Any]], second: Sequence[dict[str, Any]]
) -> list[dict]:
    """Every query whose top hits, their order or their signals differ between two runs."""
    found = []
    for a, b in zip(first, second, strict=True):
        if a == b:
            continue
        one, two = a.get("hits") or [], b.get("hits") or []
        paths = ([h["path"] for h in one], [h["path"] for h in two])
        if "error" in a or "error" in b:
            kind = "error"
        elif paths[0] != paths[1]:
            kind = "hits or order"
        else:
            kind = "signals"
        found.append(
            {
                "query": a["query"],
                "graph": a["graph"],
                "kind": kind,
                "first_paths": paths[0][:10],
                "second_paths": paths[1][:10],
                "first_error": a.get("error"),
                "second_error": b.get("error"),
            }
        )
    return found


# --- The write stream -------------------------------------------------------------------------


@dataclasses.dataclass
class Page:
    """A page that the stream made: where it is, which revision it holds, where its trash is."""

    path: str
    slug: str
    revision: int = 0
    trash: str | None = None


def first_paragraph(text: str) -> str:
    """The text of the first top-level paragraph of a page, read by the product's own parsers."""
    from markdown_it import MarkdownIt

    from evermatter.vault import parse_frontmatter

    _, body, _ = parse_frontmatter(text)
    tokens = MarkdownIt("commonmark").parse(body)
    for index, token in enumerate(tokens):
        if token.type == "paragraph_open" and token.level == 0:
            return " ".join(tokens[index + 1].content.split())
    return ""


class Stream:
    """A seeded write stream through governed commands, with a model of what it acknowledged."""

    #: How often each kind of write comes up when the pages allow it. These are the driver's own
    #: operation kinds, not a vocabulary of the vault.
    WEIGHTS = (("create", 3), ("edit", 4), ("move", 1), ("trash", 2), ("recover", 2))

    def __init__(self, vault: Path, seed: int) -> None:
        self.vault = vault
        self.seed = seed
        self.planned = 0
        self.rng = random.Random(seed)
        knowledge = vault / "Knowledge Base"
        # Pages of the copy are the source of bodies and link targets; `_` folders
        # hold the product's own state.
        self.samples = sorted(
            str(path.relative_to(vault))
            for path in knowledge.rglob("*.md")
            if not any(part.startswith("_") for part in path.relative_to(knowledge).parts)
        )[:5000]
        self.pages: list[Page] = []
        self.made = 0

    def _sample(self) -> tuple[str, str]:
        """A paragraph and a link target taken from a page of the copy."""
        rel = self.rng.choice(self.samples)
        text = (self.vault / rel).read_text(encoding="utf-8", errors="replace")
        return first_paragraph(text)[:400], Path(rel).stem

    def plan(self) -> dict[str, Any]:
        live = [page for page in self.pages if page.trash is None]
        trashed = [page for page in self.pages if page.trash is not None]
        feasible = [
            (kind, weight)
            for kind, weight in self.WEIGHTS
            if kind == "create" or (kind == "recover" and trashed) or (kind != "recover" and live)
        ]
        kinds, weights = zip(*feasible, strict=True)
        kind = self.rng.choices(kinds, weights)[0]
        self.planned += 1
        op: dict[str, Any] = {
            "kind": kind,
            "page": None,
            "key": f"rehearsal-{self.seed}-{self.planned}",
        }
        if kind == "create":
            self.made += 1
            slug = f"rehearsal-{self.made:05d}"
            prose, stem = self._sample()
            content = (
                f"# Rehearsal page {self.made:05d}\n\n{prose}\n\n## Claim\n\n"
                f"Revision 0 of {slug}.\n\n## Related\n\n- see [[{stem}]]\n"
            )
            op["page"] = Page(path="", slug=slug)
            op["tool"], op["arguments"] = (
                "create_note",
                {
                    "title": f"Rehearsal page {self.made:05d}",
                    "content": content,
                    "unlinked_reason": "a page of the rehearsal stream",
                    "detail": "full",
                },
            )
        elif kind == "edit":
            page = self.rng.choice(live)
            op["page"] = page
            op["tool"], op["arguments"] = (
                "edit_note",
                {
                    "note": page.path,
                    "why": "rehearsal edit",
                    "action": "replace_text",
                    "old_text": f"Revision {page.revision} of {page.slug}.",
                    "new_text": f"Revision {page.revision + 1} of {page.slug}.",
                    "detail": "full",
                },
            )
        elif kind == "move":
            page = self.rng.choice(live)
            op["page"] = page
            # A compiled note keeps its valid destination when the stream renames it.
            op["new_path"] = str(Path(page.path).with_name(f"{page.slug}-moved-{self.planned}.md"))
            op["tool"], op["arguments"] = (
                "manage_memory",
                {
                    "operation": "files.move",
                    "detail": "full",
                    "arguments": {"old_path": page.path, "new_path": op["new_path"]},
                },
            )
        elif kind == "trash":
            page = self.rng.choice(live)
            op["page"] = page
            op["tool"], op["arguments"] = (
                "manage_memory",
                {
                    "operation": "files.delete",
                    "detail": "full",
                    "arguments": {"path": page.path, "confirm": True},
                },
            )
        else:
            page = self.rng.choice(trashed)
            op["page"] = page
            op["tool"], op["arguments"] = (
                "manage_memory",
                {
                    "operation": "files.recover",
                    "detail": "full",
                    "arguments": {"trash_path": page.trash},
                },
            )
        return op

    def settle(self, op: dict[str, Any], data: Any) -> str:
        """Record an answer in the model; return the outcome: committed, refused:CODE or unclear."""
        code = refusal_code(data)
        if code is not None:
            return f"refused:{code}"
        if not is_committed(data):
            return "unclear"
        diagnostics = data.get("diagnostics") or {}
        page: Page = op["page"]
        if op["kind"] == "create":
            page.path = str(diagnostics.get("path") or data.get("path") or "")
            self.pages.append(page)
        elif op["kind"] == "edit":
            page.revision += 1
        elif op["kind"] == "move":
            page.path = op["new_path"]
        elif op["kind"] == "trash":
            page.trash = diagnostics.get("trash_path")
        else:
            page.trash = None
        return "committed"

    def check(self, in_flight: dict[str, Any] | None) -> list[str]:
        """Compare the files with the model; the one write that the kill cut may sit either side.

        It adopts the observed state of that page, so the next trial starts from what is true.
        """
        cut = in_flight["page"] if in_flight else None
        wrong = []
        for page in list(self.pages):
            on_disk = (self.vault / page.path).is_file()
            text = (self.vault / page.path).read_text(encoding="utf-8") if on_disk else ""
            if page is cut:
                self._adopt(in_flight, on_disk, text)
                continue
            if page.trash is not None:
                if on_disk:
                    wrong.append(f"{page.path}: trashed page is still a file")
                elif not (self.vault / page.trash).is_file():
                    wrong.append(f"{page.trash}: trashed page is not in the trash")
            elif not on_disk:
                wrong.append(f"{page.path}: acknowledged page is missing")
            elif f"Revision {page.revision} of {page.slug}." not in text:
                wrong.append(
                    f"{page.path}: acknowledged revision {page.revision} is not in the file"
                )
        return wrong

    def _adopt(self, op: dict[str, Any] | None, on_disk: bool, text: str) -> None:
        page: Page = op["page"]
        if op["kind"] == "edit" and f"Revision {page.revision + 1} of {page.slug}." in text:
            page.revision += 1
        elif op["kind"] == "move" and (self.vault / op["new_path"]).is_file():
            page.path = op["new_path"]
        elif op["kind"] == "trash" and not on_disk:
            # The trash path of a cut delete is unknown; stop tracking the page.
            self.pages.remove(page)
        elif op["kind"] == "recover" and on_disk:
            page.trash = None


# --- The rehearsal ----------------------------------------------------------------------------

#: The refusal that the design records for the owner's recursive folder delete through the served
#: door in store mode. The run records it as a named expected skip and does not work around it.
EXPECTED_SKIP_CODE = "AUDIENCE_RESTRICTED"
#: The served log line for the start of a canonical commit (`log_active_mutation_phase`).
COMMIT_STARTED = b"phase=canonical_commit_started"
#: The log line that ends a warm-up (`warmup.run`).
WARM_UP_ENDED = '"message": "warm complete: '
#: A commit-triggered kill lands this many seconds at most after that line.
COMMIT_OFFSET_WINDOW = 1.5


class Abort(Exception):
    """A step that the rest depends on failed; the remaining steps would mean nothing."""


def count_of(value: Any) -> int:
    """A count from a field that is a number, a list, or a mapping that holds a ``count``."""
    if isinstance(value, dict):
        return int(value.get("count") or 0)
    if isinstance(value, list):
        return len(value)
    return int(value or 0)


def vault_stats(vault: Path) -> dict[str, int]:
    files = size = 0
    for directory, _folders, names in os.walk(vault):
        for name in names:
            files += 1
            size += os.lstat(Path(directory, name)).st_size
    return {"files": files, "bytes": size}


def reap_served() -> int:
    """Kill any served process of this run that a failed start left behind."""
    killed = 0
    for pid in descendants(os.getpid()):
        with contextlib.suppress(OSError):
            if b"--transport" in Path(f"/proc/{pid}/cmdline").read_bytes():
                os.kill(pid, signal.SIGKILL)
                killed += 1
    return killed


def enrol_store(rig: Rig) -> Any:
    """Enrol the vault's collection store with the journey's own manifest; return its status."""
    manifest = rig.layout.work / "store-enrolment.md"
    manifest.write_text(loop._STORE_ENROLMENT_MANIFEST, encoding="utf-8")
    done = rig.cli_json(
        "collections create",
        "collections",
        "create",
        "--manifest-path",
        loop._STORE_ENROLMENT_PATH,
        "--manifest-file",
        str(manifest),
        "--why",
        "enrol the collection store for a rehearsal",
        "--vault",
        str(rig.layout.vault),
        operator=True,
        wait_for_lease=True,
    )
    return done.get("status")


def adopt_local(rig: Rig) -> dict[str, Any]:
    """Adopt the vault's collection store under the run's coordinator, the owner's offline step."""
    why = ("--why", "adopt the vault copy's collection store replica for a rehearsal")
    vault = ("--vault", str(rig.layout.vault))
    preview = rig.cli_json(
        "collections adopt-local --dry-run",
        "collections",
        "adopt-local",
        "--dry-run",
        *why,
        *vault,
        operator=True,
    )
    done = rig.cli_json(
        "collections adopt-local",
        "collections",
        "adopt-local",
        "--preview-id",
        preview["preview_id"],
        *why,
        *vault,
        operator=True,
        wait_for_lease=True,
    )
    return {"preview": preview.get("step"), "status": done.get("status")}


class Rehearsal:
    def __init__(self, args: argparse.Namespace, rig: Rig, isolation: dict[str, Any]) -> None:
        from evermatter import recall_canary

        self.args = args
        self.rig = rig
        self.layout = rig.layout
        self.cases = recall_canary.load_cases(Path(args.canary_cases).read_bytes())
        self.queries = [
            line
            for line in Path(args.query_cases).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.stream = Stream(self.layout.vault, args.seed)
        self.kill_rng = random.Random(args.seed + 1)
        self.steps: list[dict[str, Any]] = []
        self.report: dict[str, Any] = {
            "isolation": isolation,
            "options": {
                "kills": args.kills,
                "ops": args.ops,
                "seed": args.seed,
                "kill_window_seconds": args.kill_window,
                "drain_seconds": args.drain_seconds,
                "file_watcher": not args.no_file_watcher,
                "enrol": not args.skip_enrol and not args.adopt_replica,
                "adopt_replica": args.adopt_replica,
                "merge_path_variants": args.merge_path_variants,
                "canary_cases": len(self.cases),
                "queries": len(self.queries),
            },
            "steps": self.steps,
        }

    def rollback(self) -> dict[str, Any]:
        """`store-mode rollback --apply --export-to`; every stored page must equal its file after it."""
        layout = self.layout
        stored = self.rig.child(_PAGES_CHILD, None, self.args.long_step_seconds)
        applied = self.rig.store_json(
            "rollback",
            "--apply",
            "--export-to",
            str(layout.export),
            # An owner's vault can hold edits that wait for a person. The rollback exports them and
            # projects the store's version, so every file must still equal its stored page.
            "--export-held",
            "--why",
            "derive the file-mode baseline of a vault copy",
            operator=True,
            wait_for_lease=True,
            timeout=self.args.long_step_seconds,
        )
        if applied.get("_exit") != 0:
            raise RuntimeError(f"rollback refused: {applied}")
        differing = [
            path
            for path, sha in stored
            if not (layout.vault / path).is_file()
            or hashlib.sha256((layout.vault / path).read_bytes()).hexdigest() != sha
        ]
        exported = layout.export / "relationships"
        return {
            "applied": applied,
            "stored_pages": len(stored),
            "files_differing": differing,
            "relations_files_exported": sum(1 for p in exported.rglob("*") if p.is_file())
            if exported.is_dir()
            else 0,
            "relationship_history_rows": sum(
                1 for _ in (layout.export / "relationship-history.jsonl").open("rb")
            )
            if (layout.export / "relationship-history.jsonl").is_file()
            else 0,
        }

    @contextlib.contextmanager
    def step(self, name: str, *, fatal: bool = False) -> Iterator[dict[str, Any]]:
        entry: dict[str, Any] = {"step": name, "ok": None, "seconds": None}
        self.steps.append(entry)
        started = time.monotonic()
        try:
            yield entry
        except Exception as error:  # noqa: BLE001 - a failed step is a result; the run goes on
            entry["ok"] = False
            entry["error"] = f"{type(error).__name__}: {str(error)[:600]}"
            print(f"FAILED {name}: {entry['error']}", flush=True)
            if fatal:
                raise Abort(name) from error
        else:
            entry["ok"] = entry["ok"] if entry["ok"] is not None else True
        finally:
            entry["seconds"] = round(time.monotonic() - started, 1)
            print(f"step {name}: {entry['ok']} in {entry['seconds']} s", flush=True)
            # A run stopped mid-way keeps the steps it finished; only the finished run adds its totals.
            try:
                write_report(
                    self.layout.out, {**self.report, "partial": "the run had not finished"}
                )
            except OSError as error:  # the end of the run writes the report again
                print(f"report not saved after step {name}: {error}", flush=True)

    async def answers(self, label: str) -> dict[str, Any]:
        """The canary cases through a served process, then the query cases (graph on and off)."""
        async with Served(self.rig, label) as served:
            warm = await await_warm(served.client)
            lanes = await await_lanes_warm(served.client, self.cases, LANES_WARM_SECONDS)
            canary = await run_canary(served.client, self.cases)
            # The same cases again after a pause: an answer that differs only on the first pass
            # after a start belongs to a service that is not yet settled, not to the mode.
            await asyncio.sleep(self.args.settle_seconds)
            settled = await run_canary(served.client, self.cases)
            stop = await served.stop()
        started = time.monotonic()
        queries = await asyncio.to_thread(
            self.rig.child,
            _QUERY_CHILD,
            {"queries": self.queries, "limit": 10},
            self.args.long_step_seconds,
        )
        queries_seconds = round(time.monotonic() - started, 1)
        return {
            "start_seconds": served.start_seconds,
            "warm_seconds": warm,
            "lanes_warm": lanes,
            "served_listening_ports": served.listening,
            "stop": stop,
            "canary": canary,
            "canary_settled": settled,
            "queries": queries,
            "queries_seconds": queries_seconds,
        }

    def wait_drained(self) -> dict[str, Any]:
        """Poll the offline status until no projection is queued, within the stated bound."""
        started = time.monotonic()
        while True:
            status = self.rig.store_json("status")
            queued = status.get("queued_projections")
            elapsed = round(time.monotonic() - started, 1)
            if queued == 0:
                return {"drained": True, "seconds": elapsed, "status": status}
            if time.monotonic() - started > self.args.drain_seconds:
                return {"drained": False, "seconds": elapsed, "status": status}
            time.sleep(2.0)

    def wait_registry(self) -> dict[str, Any]:
        """Poll the offline status until the registry has applied every revision it targets."""
        started = time.monotonic()
        while True:
            status = self.rig.store_json("status")
            applied, target = (
                status.get("registry_revision"),
                status.get("registry_target_revision"),
            )
            elapsed = round(time.monotonic() - started, 1)
            settled = applied is not None and applied == target
            if settled or time.monotonic() - started > self.args.drain_seconds:
                return {
                    "settled": settled,
                    "seconds": elapsed,
                    "registry": status.get("registry"),
                    "applied_revision": applied,
                    "target_revision": target,
                }
            time.sleep(2.0)

    async def folder_trash(self, client: Any) -> dict[str, Any]:
        """Trash a folder of two pages through the door, and recover it if the door lets it."""
        folder = "Knowledge Base/Scratch/Rehearsal Folder"

        async def door(name: str, arguments: dict[str, Any]) -> Any:
            op = {
                "tool": "manage_memory",
                "key": f"rehearsal-folder-{name}",
                "arguments": {"detail": "full", **arguments},
            }
            return (await call_write(client, op))[0]

        for name in ("one", "two"):
            made = await door(
                f"create-{name}",
                {
                    "operation": "files.create",
                    "arguments": {
                        "path": f"{folder}/{name}.md",
                        "content": f"# {name}\n\nA page.\n",
                    },
                },
            )
            if not is_committed(made):
                return {"outcome": "setup failed", "code": refusal_code(made)}
        answer = await door(
            "delete",
            {
                "operation": "files.delete",
                "arguments": {"path": folder, "confirm": True, "recursive": True},
            },
        )
        code = refusal_code(answer)
        if code is not None:
            return {
                "outcome": "expected skip" if code == EXPECTED_SKIP_CODE else "refused",
                "code": code,
            }
        trash = (answer.get("diagnostics") or {}).get("trash_path")
        recovered = await door(
            "recover",
            {
                "operation": "files.recover",
                "arguments": {"trash_path": trash},
            },
        )
        return {"outcome": "trashed", "recovered": is_committed(recovered)}

    async def write_stream(self) -> dict[str, Any]:
        """The seeded stream through one served process, and a clean stop."""
        outcomes: dict[str, int] = {}
        ops = []
        async with Served(self.rig, "stream") as served:
            await await_warm(served.client)
            folder = await self.folder_trash(served.client)
            for number in range(1, self.args.ops + 1):
                op = self.stream.plan()
                started = time.monotonic()
                data, repeats = await call_write(served.client, op)
                outcome = self.stream.settle(op, data)
                outcomes[outcome] = outcomes.get(outcome, 0) + 1
                ops.append(
                    {
                        "n": number,
                        "kind": op["kind"],
                        "outcome": outcome,
                        "repeats": repeats,
                        "seconds": round(time.monotonic() - started, 2),
                        "message": refusal_message(data),
                    }
                )
            stop = await served.stop()
        # The next start drains what a stop leaves queued, so this is read once and never waited
        # for. The files are compared with the model only when nothing is queued; otherwise the
        # first kill trial does it, after its restart has drained the queue.
        after = self.rig.store_json("status")
        queued = after.get("queued_projections")
        return {
            "ops": ops,
            "outcomes": outcomes,
            "folder_trash": folder,
            "stop": stop,
            "queued_after_clean_stop": queued,
            "oldest_projection_age_seconds": after.get("oldest_projection_age_seconds"),
            "registry_after_stream": {
                key: after.get(key)
                for key in ("registry", "registry_revision", "registry_target_revision")
            },
            "model_mismatches": (
                self.stream.check(None) if queued == 0 else "deferred: queue not empty"
            ),
        }

    def kill_window(self) -> float:
        """The span for a kill moment: the option, or one and a half median writes of the stream."""
        if self.args.kill_window is not None:
            return float(self.args.kill_window)
        seconds = sorted(op["seconds"] for op in self.report.get("stream", {}).get("ops", []))
        return max(3.0, 1.5 * seconds[len(seconds) // 2]) if seconds else 12.0

    async def _commit_started(self, mark: int, bound: float) -> bool:
        """Wait until a canonical commit starts in the served log after byte ``mark``."""
        deadline = time.monotonic() + bound
        while time.monotonic() < deadline:
            log = served_log(self.layout.logs)
            if log.exists() and log.stat().st_size > mark:
                with log.open("rb") as handle:
                    handle.seek(mark)
                    # The product's own log token for the start of a canonical commit; a fixed
                    # protocol token, not a reading of anyone's words.
                    if COMMIT_STARTED in handle.read():
                        return True
            await asyncio.sleep(0.05)
        return False

    async def kill_trial(self, number: int, held_before: int) -> dict[str, Any]:
        """Write, SIGKILL the served process mid-stream, restart, drain, stop, then check."""
        window = self.kill_window()
        delay = self.kill_rng.uniform(1.0, max(1.5, window))
        offset = self.kill_rng.uniform(0.0, COMMIT_OFFSET_WINDOW)
        by_commit = number % 2 == 0
        trial: dict[str, Any] = {
            "trial": number,
            "trigger": "after a commit starts" if by_commit else "timer",
            "kill_after_seconds": round(offset if by_commit else delay, 2),
            "ops": [],
        }
        in_flight: dict[str, Any] | None = None
        served = await Served(self.rig, f"kill{number:02d}-write").__aenter__()
        timer: asyncio.Task[None] | None = None
        fired = False

        async def kill_later(mark: int) -> None:
            nonlocal fired
            if by_commit:
                trial["commit_seen"] = await self._commit_started(mark, 2 * window + 60)
                if not trial["commit_seen"]:
                    return
            await asyncio.sleep(offset if by_commit else delay)
            served.kill()
            fired = True

        try:
            await await_warm(served.client)
            for _ in range(self.args.max_ops_per_kill):
                op = self.stream.plan()
                try:
                    data, repeats = await call_write(served.client, op)
                except Exception:  # noqa: BLE001 - the process died under the call
                    in_flight = op
                    trial["in_flight"] = op["kind"]
                    break
                outcome = self.stream.settle(op, data)
                trial["ops"].append(
                    {
                        "kind": op["kind"],
                        "outcome": outcome,
                        "repeats": repeats,
                        "message": refusal_message(data),
                    }
                )
                if timer is not None and timer.done():
                    break
                # Recall can answer while the writer is warming. Arm after a committed write.
                if timer is None and outcome == "committed":
                    log = served_log(self.layout.logs)
                    mark = log.stat().st_size if log.exists() else 0
                    timer = asyncio.create_task(kill_later(mark))
        finally:
            try:
                if timer is not None:
                    timer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await timer
            finally:
                served.kill()
                await served.discard()
        trial["trigger_fired"] = fired
        trial["acknowledged_before_kill"] = len(trial["ops"])
        recovered = await Served(self.rig, f"kill{number:02d}-recover").__aenter__()
        try:
            trial["restart_seconds"] = recovered.start_seconds
            trial["warm_seconds"] = await await_warm(recovered.client)
            trial["drain"] = await asyncio.to_thread(self.wait_drained)
        finally:
            trial["stop"] = await recovered.stop()
        status = self.rig.store_json("status")
        dry_run = self.rig.store_json("rollback", "--dry-run")
        verified = await asyncio.to_thread(
            self.rig.child, _VERIFY_CHILD, None, self.args.long_step_seconds
        )
        trial["status"] = {
            key: status.get(key)
            for key in (
                "mode",
                "pages",
                "revision",
                "queued_projections",
                "held",
                "held_by_kind",
                "unreadable",
                "registry",
                "registry_revision",
                "registry_target_revision",
                "registry_waiting_on_paths",
            )
        }
        trial["rollback_dry_run"] = {
            key: dry_run.get(key)
            for key in (
                "queued_projections",
                "held",
                "edited_on_disk",
                "deleted_on_disk",
                "refusal",
                "needs_export_held",
                "_exit",
                "unparsed",
            )
        }
        trial["verify"] = verified
        work_left = []
        if not trial["drain"]["drained"]:
            work_left.append("the projection queue did not drain within the bound")
        if count_of(status.get("held")) > held_before:
            work_left.append("the kill created a held page")
        if status.get("unreadable"):
            work_left.append("unreadable rows")
        if status.get("registry_waiting_on_paths"):
            work_left.append("the registry waits on paths")
        if dry_run.get("needs_export_held"):
            work_left.append("a rollback would need an export of held pages")
        wrong = describe(verified["differences"])
        if verified["integrity"] != "ok":
            wrong.append(f"integrity check: {verified['integrity']}")
        if verified["block_page_bodies_differ"]:
            wrong.append("a stored body differs from its file without the relationships block")
        if count_of(dry_run.get("edited_on_disk")) or count_of(dry_run.get("deleted_on_disk")):
            wrong.append("a projection differs from the store's bytes")
        wrong += self.stream.check(in_flight)
        trial["left_work_for_a_person"] = work_left
        trial["wrong_after_recovery"] = wrong
        trial["held_after"] = count_of(status.get("held"))
        return trial

    async def run(self) -> None:
        args, rig, layout = self.args, self.rig, self.layout
        with self.step("the run's lease coordinator starts", fatal=True):
            rig.start_coordinator()
        if args.adopt_replica:
            # The release runs first: adopting a replica whose claim names another root refuses
            # with VAULT_STORE_ELSEWHERE, and the release is the remedy that refusal names.
            if args.release_claim:
                # A copy of a vault in store mode names the holder's claim, and that holder is not
                # this run; the product's own remedy releases it as the offline owner.
                with self.step("release the copy's standing store claim", fatal=True) as entry:
                    named = rig.store_json("release", "--dry-run", operator=True)
                    claim = named.get("diagnostics", {}).get("claim")
                    if named.get("code") == "VAULT_STORE_RELEASE_NOTHING_HELD":
                        # A copy of a file-mode vault, or of a released one, holds no claim.
                        entry["detail"] = {"claim": None, "status": "nothing held"}
                    else:
                        if named["_exit"] != 0 or not claim:
                            raise RuntimeError(f"the release dry run named no claim: {named}")
                        released = rig.store_json(
                            "release",
                            "--apply",
                            "--claim",
                            claim,
                            "--why",
                            "release a vault copy's store claim for a rehearsal",
                            operator=True,
                            wait_for_lease=True,
                        )
                        if released["_exit"] != 0:
                            raise RuntimeError(f"the release refused: {released}")
                        entry["detail"] = {"claim": claim, "status": released.get("status")}
            # A copy of an enrolled vault carries its store's replica; a new host adopts it.
            with self.step("adopt the collection store replica", fatal=True) as entry:
                entry["detail"] = adopt_local(rig)
        elif not args.skip_enrol:
            with self.step("enrol the collection store", fatal=True) as entry:
                entry["detail"] = enrol_store(rig)
        if args.merge_path_variants:
            # The migration refuses a vault with folders spelled two ways (CASE_COLLISION), and
            # names this merge as the remedy; a copy of such a vault cannot rehearse without it.
            with self.step("merge case-variant folders: path-variants", fatal=True) as entry:
                # Each move commits on its own, so a vault with thousands of files in its variant
                # spellings needs the long-step bound, not the helper's default.
                merged = await asyncio.to_thread(
                    rig.child, _PATH_VARIANTS_CHILD, None, args.long_step_seconds
                )
                entry["detail"] = merged
                # An emptied spelling the merge could not remove is no split. Any split left fails
                # this step, though the migration refuses only the pairs that differ by case alone.
                if merged["splits_left"]:
                    raise RuntimeError(f"the merge left case splits it could not merge: {merged}")
        with self.step("build the sidecars: exomem maintain --reconcile", fatal=True):
            rig.cli_json(
                "maintain --reconcile",
                "maintain",
                "--reconcile",
                "--json",
                timeout=self.args.long_step_seconds,
            )
        self.report["vault"] = vault_stats(layout.vault)
        with self.step("store-mode status before the switch", fatal=True) as entry:
            status = rig.store_json("status")
            entry["detail"] = {k: status.get(k) for k in ("mode", "pages", "binaries")}
        with self.step("file mode: serve, run the answer cases, stop", fatal=True) as entry:
            baseline = await self.answers("file-baseline")
            self.report["file_baseline"] = slim(baseline)
            entry["detail"] = {
                "canary": len(baseline["canary"]),
                "queries": len(baseline["queries"]),
            }
        with self.step("store-mode migrate --dry-run", fatal=True) as entry:
            dry = rig.store_json("migrate", "--dry-run")
            entry["detail"] = dry
            self.report["pages_before"] = dry.get("pages")
            if dry.get("_exit") != 0:
                raise RuntimeError(f"the dry run refused: {dry}")
        with self.step("store-mode migrate --apply", fatal=True) as entry:
            applied = rig.store_json(
                "migrate",
                "--apply",
                "--why",
                "rehearse the switch on a vault copy",
                operator=True,
                wait_for_lease=True,
                timeout=self.args.long_step_seconds,
            )
            entry["detail"] = applied
            if applied.get("status") != "migrated":
                raise RuntimeError(f"migrate did not report migrated: {applied}")
        with self.step(
            "store mode: the whole-table diff and the store's size", fatal=True
        ) as entry:
            checked = self.report["after_migrate"] = await asyncio.to_thread(
                rig.child, _VERIFY_CHILD, None, self.args.long_step_seconds
            )
            entry["detail"] = checked
            entry["ok"] = (
                not checked["differences"]
                and not checked["block_page_bodies_differ"]
                and checked["integrity"] == "ok"
            )
        with self.step("store mode: serve, run the answer cases, stop", fatal=True) as entry:
            migrated = await self.answers("store-after-migrate")
            self.report["store_after_migrate"] = slim(migrated)
            self.report["file_vs_store"] = {
                "canary": compare_canary(baseline["canary"], migrated["canary"]),
                "canary_settled": compare_canary(
                    baseline["canary_settled"], migrated["canary_settled"]
                ),
                "queries": compare_queries(baseline["queries"], migrated["queries"]),
            }
            entry["detail"] = {k: len(v) for k, v in self.report["file_vs_store"].items()}
        with self.step(f"write stream of {args.ops} operations through the served door") as entry:
            self.report["stream"] = await self.write_stream()
            entry["detail"] = self.report["stream"]["outcomes"]
        trials: list[dict[str, Any]] = []
        self.report["kills"] = {"requested": args.kills, "trials": trials}
        held = count_of(rig.store_json("status").get("held"))
        for number in range(1, args.kills + 1):
            trial = None
            with self.step(f"kill {number} of {args.kills}") as entry:
                trial = await self.kill_trial(number, held)
                trials.append(trial)
                held = trial["held_after"]
                entry["detail"] = {
                    "left_work": len(trial["left_work_for_a_person"]),
                    "wrong": len(trial["wrong_after_recovery"]),
                }
                if not trial["trigger_fired"]:
                    entry["error"] = f"the {trial['trigger']} trigger did not fire"
                entry["ok"] = trial["trigger_fired"] and not (
                    trial["left_work_for_a_person"] or trial["wrong_after_recovery"]
                )
            if trial is not None and entry["ok"] is False:
                for line in kill_failure_lines(trial, entry.get("error")):
                    print(line, flush=True)
            reap_served()
        with self.step("the registry catches up while a service runs") as entry:
            async with Served(rig, "registry") as served:
                await await_warm(served.client)
                self.report["registry"] = entry["detail"] = await asyncio.to_thread(
                    self.wait_registry
                )
                await served.stop()
            reap_served()
        with self.step("store mode after the stream: serve, run the answer cases, stop") as entry:
            after = await self.answers("store-after-stream")
            self.report["store_after_stream"] = slim(after)
            entry["detail"] = {"canary": len(after["canary"]), "queries": len(after["queries"])}
        with self.step("rollback --dry-run") as entry:
            self.report["rollback_dry_run"] = entry["detail"] = rig.store_json(
                "rollback", "--dry-run"
            )
        with self.step("rollback --apply --export-to", fatal=True) as entry:
            rolled = await asyncio.to_thread(self.rollback)
            entry["detail"] = self.report["rollback_apply"] = rolled["applied"]
            self.report["rollback_pages"] = {
                "stored": rolled["stored_pages"],
                "files_differing": len(rolled["files_differing"]),
            }
            entry["ok"] = not rolled["files_differing"]
        with self.step("file mode again: serve, run the answer cases, stop") as entry:
            again = await self.answers("file-after-rollback")
            self.report["file_after_rollback"] = slim(again)
            self.report["store_vs_file_again"] = {
                "canary": compare_canary(after["canary"], again["canary"]),
                "canary_settled": compare_canary(after["canary_settled"], again["canary_settled"]),
                "queries": compare_queries(after["queries"], again["queries"]),
            }
            entry["detail"] = {k: len(v) for k, v in self.report["store_vs_file_again"].items()}

    def coverage(self) -> dict[str, int]:
        """How much the answer comparison covered, so that a comparison of nothing shows."""
        baseline = self.report.get("file_baseline", {})
        canary, queries = baseline.get("canary", []), baseline.get("queries", [])
        return {
            "canary_cases": len(canary),
            "canary_cases_meeting_their_expectation_in_file_mode": sum(
                row["failure"] is None for row in canary
            ),
            "query_runs": len(queries),
            "queries_with_hits": sum(bool(row.get("hits")) for row in queries),
            "queries_that_errored": sum("error" in row for row in queries),
        }

    def conclude(self) -> dict[str, Any]:
        """Totals for the summary, computed from the report and never typed in."""
        trials = self.report.get("kills", {}).get("trials", [])
        differences = [
            len(self.report.get(name, {}).get(kind, []))
            for name in ("file_vs_store", "store_vs_file_again")
            for kind in ("canary", "canary_settled", "queries")
        ]
        failed = [s["step"] for s in self.steps if s["ok"] is False]
        # A phase measured while a search lane was still warming can differ by warmth, not by mode.
        # Read from the report itself, so a phase added later cannot be left out of the verdict.
        warming = [
            name
            for name, value in self.report.items()
            if isinstance(value, dict) and (value.get("lanes_warm") or {}).get("still_warming")
        ]
        totals = {
            "steps": len(self.steps),
            "steps_failed": len(failed),
            "failed_steps": failed,
            "kills_requested": self.args.kills,
            "kills_run": len(trials),
            "kills_that_left_work": sum(bool(t["left_work_for_a_person"]) for t in trials),
            "kills_with_a_wrong_state": sum(bool(t["wrong_after_recovery"]) for t in trials),
            "answer_differences": sum(differences),
            "phases_still_warming": warming,
            **self.coverage(),
            "registry_settled": self.report.get("registry", {}).get("settled"),
        }
        totals["verdict"] = (
            "clean"
            if not failed
            and not totals["kills_that_left_work"]
            and not totals["kills_with_a_wrong_state"]
            and not totals["answer_differences"]
            and not warming
            and totals["queries_with_hits"]  # equal empty answers prove nothing
            and totals["registry_settled"]
            and totals["kills_run"] == self.args.kills
            else "findings"
        )
        return totals


# --- The acceptance run -----------------------------------------------------------------------
#
# OpenSpec make-vault-store-canonical, tasks 7.6 and 5.7, in one run on a copy of a vault
# that is already in store mode. The copy's state comes from the product backup's state stage,
# never from a live state root: in store mode the store is canonical and the Markdown lags it.
#
# 1. Install the stage into the run's state root and write its manifest (see `_INSTALL_STATE_CHILD`).
# 2. Record the stored relationships; plant some through the door when the copy holds none.
# 3. With `--embeddings`, serve until the vector drain has caught up: the stage holds no vectors.
# 4. The reads of task 7.6: a second copy of this snapshot, rolled back to file mode with these
#    vectors, and alternating pairs of cold starts of the two copies (the read rule, design D19).
# 5. `store-mode rollback --apply --export-to`: the file-mode baseline and 5.7's rollback.
# 6. File mode: the rolled-back copy serves, then a governed recovery window (task 7.6).
# 7. `store-mode migrate --apply`: 5.7's re-migration; relationships compared with step 2.
# 8. Store mode: a governed recovery window (task 7.6).

_BOUND_COPY = """
import sys
from pathlib import Path
from evermatter import layout
layout.bind(Path(sys.argv[1]))
"""

#: Every lineage table after serving, compared with a fresh derivation from the stored bytes, set up as the
#: product's `sensitivity_lineage.compare_with_fresh` does: a read-only connection, private temp copies of the
#: tables that a derivation writes, and the retired names copied from the store. Items are matched by their
#: key, never by their id. An item that waits for a derivation is counted as behind and its rows are left out.
#: A row that only the fresh derivation holds is lost. A row that only the store holds is wrong, unless work
#: waits (pending) or the fresh derivation cannot know it: a removed page, a Records history, a name that an
#: item held before, and the class that a citer holds through such a name. An owned page without its stored
#: bytes is wrong: `_FRESH_LINEAGE` reads only files outside the store from disk. The claims that an earlier
#: release's naming rule wrote get no excuse, because the migration of the build under test wrote these tables.
_LINEAGE_CHILD = _BOUND_COPY + _FRESH_LINEAGE + """
import json, sqlite3
from evermatter.collection_store import connection
lineage = sensitivity_lineage

root = Path(sys.argv[1])
store = connection.store_path(root)
conn = sqlite3.connect(f"{store.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)

def dump(schema):
    by_id, items = {}, {}
    for item_id, key, content, retired, label in conn.execute(
        f"SELECT item_id, key, content, retired, label FROM {schema}.sensitivity_items"
    ):
        by_id[item_id] = key
        # A Records row's content names its version before the first colon; the rest is the derivation's own.
        if key.startswith(lineage.ROW_KEY) and content:
            content = content.split(":", 1)[0]
        items[key] = (content, retired, label)

    def of(item_id):
        return by_id.get(item_id, f"/no item/{item_id}")

    support = {}
    for item_id, cls, basis in conn.execute(f"SELECT item_id, class, basis FROM {schema}.sensitivity_support"):
        entry = (of(item_id), cls)
        # A cited row beside the item's own label depends on the order of derivation.
        support[entry] = lineage.OWN if lineage.OWN in (basis, support.get(entry)) else basis
    rows = {
        "sensitivity_support": {(*entry, basis) for entry, basis in support.items()},
        "sensitivity_names": {
            (of(item_id), lookup, prior) for item_id, lookup, prior in conn.execute(
                f"SELECT item_id, lookup_key, prior FROM {schema}.sensitivity_names")
        },
        "sensitivity_claims": {
            (of(stater), lookup, reverse, target) for stater, lookup, reverse, target in conn.execute(
                f"SELECT stater, lookup_key, reverse, target FROM {schema}.sensitivity_claims")
        },
        "sensitivity_edges": {
            (of(citer), of(target), of(stater), lookup) for citer, target, stater, lookup in conn.execute(
                f"SELECT citer, target, stater, lookup_key FROM {schema}.sensitivity_edges")
        },
    }
    return items, rows

# The columns of each table that name an item, and so leave a row out with the item.
ITEM_COLUMNS = {"sensitivity_support": (0,), "sensitivity_names": (0,), "sensitivity_claims": (0,),
                "sensitivity_edges": (0, 1, 2)}

def compare():
    if not lineage.owner_tables_present(conn):
        return {"state": "absent"}
    figures = lineage.figures(conn)
    waiting = conn.execute(
        "SELECT (SELECT COUNT(*) FROM store_derivation_queue) + "
        f"(SELECT COUNT(*) FROM {lineage.OWED}) + (SELECT COUNT(*) FROM sensitivity_work) + "
        f"(SELECT COUNT(*) FROM {lineage.RETIRED} WHERE pending = 1) + "
        f"(SELECT COUNT(*) FROM {lineage.REMOVALS} WHERE inputs IS NOT NULL)"
    ).fetchone()[0]
    lineage.create_outside_tables(conn, temp=True)
    lineage.create_schema(conn, temp=True)
    conn.execute("CREATE TEMP TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TEMP TABLE scope_set_queue(path TEXT PRIMARY KEY)")
    conn.execute(
        f"INSERT INTO temp.{lineage.RETIRED}(lookup_key, class, reverse, name_id) "
        f"SELECT lookup_key, class, reverse, name_id FROM main.{lineage.RETIRED}"
    )
    lineage.rebuild(conn, root, temp=True)
    while rows := lineage.row_debt(conn, lineage.TICK_ITEMS):
        lineage.derive_rows(conn, root, rows)
    (stored_items, stored_rows), (fresh_items, fresh_rows) = dump("main"), dump("temp")
    owed = {row[0] for row in conn.execute(f"SELECT key FROM main.{lineage.OWED}")}
    lost, wrong, pending, excused, skip = {}, {}, {}, {}, set()
    behind = 0

    def note(into, table, row):
        into.setdefault(table, []).append(row)

    def excuse(kind):
        excused[kind] = excused.get(kind, 0) + 1

    for key in sorted(stored_items.keys() | fresh_items.keys()):
        stored, fresh = stored_items.get(key), fresh_items.get(key)
        if stored == fresh and key not in owed:
            continue
        skip.add(key)
        if key in owed or (waiting and fresh is not None and (stored is None or stored[0] != fresh[0])):
            behind += 1
        elif stored is None:
            note(lost, "sensitivity_items", [key])
        elif fresh is None and stored[1]:
            excuse("removed pages")
        elif fresh is None and lineage.HISTORY_KEY in key:
            excuse("record histories")
        else:
            note(pending if waiting else wrong, "sensitivity_items", [key])

    prior_names = {(key, lookup) for key, lookup, prior in stored_rows["sensitivity_names"] if prior}
    held = {(key, cls) for key, cls, _basis in stored_rows["sensitivity_support"]}
    through_prior = {}
    for citer, target, _stater, lookup in stored_rows["sensitivity_edges"]:
        if (target, lookup) in prior_names:
            through_prior.setdefault(citer, set()).add(target)

    def earlier_name(table, row):
        if table == "sensitivity_names":
            return bool(row[2])
        if table == "sensitivity_edges":
            return (row[1], row[3]) in prior_names
        if table == "sensitivity_support":
            key, cls, basis = row
            return basis == lineage.CITED and any((t, cls) in held for t in through_prior.get(key, ()))
        return False

    for table, columns in ITEM_COLUMNS.items():
        stored, fresh = stored_rows[table], fresh_rows[table]
        for side, only in (("fresh", fresh - stored), ("stored", stored - fresh)):
            for row in sorted(only, key=repr):
                if any(row[index] in skip for index in columns):
                    continue
                if side == "fresh":
                    note(lost, table, [str(value) for value in row])
                elif earlier_name(table, row):
                    excuse("earlier names")
                else:
                    note(pending if waiting else wrong, table, [str(value) for value in row])

    def counted(found):
        return {table: {"count": len(rows), "rows": rows[:20]} for table, rows in found.items()}

    return {
        "state": figures["state"], "waiting": waiting, "behind": behind,
        "compared": len(fresh_items) - behind, "lost": counted(lost), "wrong": counted(wrong),
        "pending": counted(pending), "excused": excused,
    }

conn.execute("BEGIN")  # one snapshot of the store for the derivation and the comparison
try:
    found = compare()
finally:
    conn.execute("ROLLBACK")
    conn.close()
print(json.dumps(found))
"""

#: The rows that the store keeps of removed pages and its unit aliases, in the columns that a re-migration
#: must keep. No page file holds them, so the run reads them before the rollback and again after it.
_KEPT_ROWS_CHILD = _BOUND_COPY + """
import json, sqlite3
from evermatter.collection_store import connection

store = connection.store_path(Path(sys.argv[1]))
conn = sqlite3.connect(f"{store.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
present = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
kept = {}
conn.execute("BEGIN")
for table, columns in json.load(sys.stdin).items():
    names = ", ".join(columns)
    kept[table] = None if table not in present else [
        list(row) for row in conn.execute(f"SELECT {names} FROM {table} ORDER BY {names}")
    ]
conn.close()
print(json.dumps(kept))
"""

#: The product backup's state stage holds no state manifest: the manifest belongs to one state
#: root, and the stage is copied to another. The run writes it with the product's offline adoption
#: (`maintain --migrate-state --offline --adopt-state external`), then records the optional
#: compatibility ids that the staged store needs, through the seams that enrolment and migrate call.
#: Without `vault-store-v1` a store in store mode reads as file mode. The run is the only writer of
#: its scratch state root and no service runs, which is the stop window those seams require.
_INSTALL_STATE_CHILD = _BOUND_COPY + """
import json, sqlite3, sys
from contextlib import closing
from pathlib import Path
from evermatter import state_migration
from evermatter.collection_store import connection
vault = Path(sys.argv[1])
store = connection.store_path(vault)
with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
    version = int(conn.execute("SELECT value FROM store_meta WHERE key = 'schema_version'").fetchone()[0])
    row = conn.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
allow = lambda: True
state_migration.record_collection_store_compatibility(vault, authority_check=allow)
state_migration.record_collection_store_schema(vault, authority_check=allow, version=version)
if row is not None and row[0] == "store":
    state_migration.record_vault_store_compatibility(vault, authority_check=allow, active=True)
print(json.dumps({"schema_version": version, "stored_mode": None if row is None else row[0]}))
"""

#: The owner's offline adoption, as `collections adopt-local` runs it. In store mode that command
#: refuses and names the door, and the door refuses while the store it would adopt cannot open.
_ADOPT_LOCAL_CHILD = _BOUND_COPY + """
import json, sys
from pathlib import Path
from evermatter.collection_store import admission
from evermatter.governance.principal import library_scope
vault = Path(sys.argv[1])
why = json.loads(sys.stdin.read())["why"]
with library_scope():
    preview = admission.adopt_local_route(vault, why=why)
    applied = admission.adopt_local_route(vault, why=why, preview_id=preview["preview_id"])
print(json.dumps({"step": preview.get("step"), "status": applied.get("status")}, default=str))
"""

#: The product backup's own staging of the state families it keeps, for a vault this run made.
_STAGE_CHILD = _BOUND_COPY + """
import json, sys
from pathlib import Path
from evermatter import vault_backup
count, findings = vault_backup.stage_state(Path(sys.argv[1]), Path(json.loads(sys.stdin.read())["stage"]))
print(json.dumps({"files": count, "findings": findings}))
"""

#: A backup stages the state before it reads the files, so the receipt anchor can lag the receipt files.
#: Every answer that needs a disclosure receipt then refuses until the owner's reconcile moves the anchor.
_RECEIPTS_CHILD = _BOUND_COPY + """
import json, sys
from pathlib import Path
from evermatter.governance import receipts
from evermatter.governance.principal import library_scope
root = Path(sys.argv[1])
with library_scope():
    before = [issue["code"] for issue in receipts.verify_chain(root)["issues"]]
    if before:
        receipts.reconcile(root)
    after = [issue["code"] for issue in receipts.verify_chain(root)["issues"]]
print(json.dumps({"before": before, "after": after}))
"""

#: Pages that recall reaches, with a title to search for: the read cases and the recovery page.
_SAMPLE_CHILD = _BOUND_COPY + """
import json, random, sqlite3, sys
from contextlib import closing
from pathlib import Path
from evermatter import memory_refs
from evermatter.collection_store import connection
from evermatter.vault_store import vectors
vault = Path(sys.argv[1])
payload = json.loads(sys.stdin.read())
with closing(sqlite3.connect(f"file:{connection.store_path(vault)}?mode=ro", uri=True)) as conn:
    rows = conn.execute("SELECT path, frontmatter_json, size FROM store_pages ORDER BY path").fetchall()
eligible = []
for path, front, size in rows:
    if not vectors.embeddable(path) or not payload["min_bytes"] <= size <= payload["max_bytes"]:
        continue
    try:
        fields = (json.loads(front) or {}) if front else {}
    except ValueError:
        fields = {}
    title = fields.get("title") if isinstance(fields, dict) else None
    query = title.strip() if isinstance(title, str) and title.strip() else Path(path).stem
    # A search hit names its page by ref and title, not by path, unless asked for full detail.
    identity = memory_refs.read_identity(fields).id if isinstance(fields, dict) else None
    eligible.append({"path": path, "query": query, "bytes": size, "id": identity})
chosen = random.Random(payload["seed"]).sample(eligible, min(payload["count"], len(eligible)))
print(json.dumps({"pages": len(rows), "eligible": len(eligible), "chosen": chosen}))
"""

#: The store's live relationships, its unit ids, and the unresolved targets that the product's own
#: audit reports (`RELATIONSHIP_ORPHAN`), as task 5.7 compares them across a rollback.
_RELATIONSHIPS_CHILD = _BOUND_COPY + """
import json, sqlite3, sys
from contextlib import closing
from pathlib import Path
from evermatter import audit
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope
vault = Path(sys.argv[1])
with closing(sqlite3.connect(f"file:{connection.store_path(vault)}?mode=ro", uri=True)) as conn:
    live = conn.execute(
        "SELECT id, source_unit_id, relation_type, target_unit_id, target_page_path, target_page_ref "
        "FROM store_relationships WHERE retired_revision IS NULL ORDER BY id").fetchall()
    retired = [row[0] for row in conn.execute(
        "SELECT id FROM store_relationships WHERE retired_revision IS NOT NULL ORDER BY id")]
    units = conn.execute("SELECT id, parent_path, parent_ref, anchor FROM store_unit_ids ORDER BY id").fetchall()
with library_scope():
    endpoints = list(audit._check_relationship_orphans(vault, stored_only=True))
# Missing sources alone cannot witness survival of an unresolved target.
unit_targets = {row[3] for row in live if row[3] is not None}
page_targets = {(row[4], row[5]) for row in live if row[4] is not None}
orphans = set()
for entry in endpoints:
    meta = entry.meta or {}
    if meta.get("unit_id") in unit_targets:
        orphans.add((entry.path, meta["unit_id"], meta["anchor"]))
    elif "page_ref" in meta and (entry.path, meta["page_ref"]) in page_targets:
        orphans.add((entry.path, None, meta["page_ref"]))
orphans = sorted(orphans, key=repr)
print(json.dumps({"relationships": live, "retired": retired, "units": units, "orphans": orphans}))
"""

#: How far the store-mode vector drain has come, read-only beside a running service: its cursor
#: against the store's audit head, its stamps, and the stamp of one page against the stored bytes.
_PROBE_PATHS = _BOUND_COPY + """
import json
from evermatter import index_paths, relation_review
from evermatter.collection_store import connection
vault = Path(sys.argv[1])
identity = json.load(sys.stdin)
prepared = relation_review.lifecycle_prepared_path(vault, identity).relative_to(vault).as_posix() if identity else None
print(json.dumps([[str(connection.store_path(vault)), str(index_paths.sidecar_path(vault, nonblocking=True))], prepared]))
"""

#: Fill the copy's vectors with the product's own drain, before anything serves the copy. A backup
#: holds no vectors, and a serving process would embed a large vault one text at a time.
_SEED_VECTORS_CHILD = _BOUND_COPY + """
import contextlib, json, shutil, sqlite3
from evermatter import index_paths
from evermatter.embedding_index import STORE_CURSOR_REVISION, STORE_CURSOR_SEQ
from evermatter.vault_store import vectors
vault, turns, embedded = Path(sys.argv[1]), 0, 0
saved, sidecar = json.load(sys.stdin), index_paths.sidecar_path(vault, nonblocking=True)
if saved and not sidecar.exists():
    shutil.copyfile(saved, sidecar)
    # Its cursor counts the audit rows of the copy it came from. Without one, the drain compares every page.
    with contextlib.closing(sqlite3.connect(sidecar)) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key IN (?, ?)", (STORE_CURSOR_REVISION, STORE_CURSOR_SEQ))
while True:
    report = vectors.drain(vault, pages=256)
    if report.blocked is not None:
        raise RuntimeError(f"the vector backend is blocked: {report.blocked}")
    turns, embedded = turns + 1, embedded + int(report.embedded)
    if not report.more:
        break
print(json.dumps({"turns": turns, "embedded": embedded}))
"""

_VECTORS_CHILD = _BOUND_COPY + """
import json, sqlite3
from contextlib import closing
from evermatter import index_paths
from evermatter.collection_store import connection
from evermatter.embedding_index import PARKED_ATTEMPTS, StoreRecord
from evermatter.vault_store import vectors
vault = Path(sys.argv[1])
def ro(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30))
with ro(connection.store_path(vault)) as store:
    head = store.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]
    pages = sum(vectors.embeddable(path) for (path,) in store.execute("SELECT path FROM store_pages"))
found = {"audit_head": head, "embeddable_pages": pages, "cursor_seq": None, "stamps": None, "owed": None}
sidecar = index_paths.sidecar_path(vault, nonblocking=True)
if sidecar.exists():
    with ro(sidecar) as side:
        tables = {name for (name,) in side.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "meta" in tables:
            cursor = vectors.current_cursor(StoreRecord(side))
            found["cursor_seq"] = None if cursor is None else cursor[1]
        if "store_page_vectors" in tables:
            found["stamps"], found["owed"] = side.execute(
                "SELECT COUNT(*), COALESCE(SUM(owed AND attempts < ?), 0) FROM store_page_vectors",
                (PARKED_ATTEMPTS,)).fetchone()
            # A page over the preparation budget stays parked until it changes, so nothing waits for it.
            found["parked"] = side.execute(
                "SELECT COUNT(*) FROM store_page_vectors WHERE owed AND attempts >= ?", (PARKED_ATTEMPTS,)).fetchone()[0]
found["caught_up"] = found["cursor_seq"] == head and found["owed"] == 0
print(json.dumps(found))
"""

#: The paths that a copy's serving sidecar holds vectors for, those of files that the store does not
#: own, and the sidecar files beside it.
_VECTOR_PATHS_CHILD = _BOUND_COPY + """
import json, sqlite3
from contextlib import closing
from evermatter import index_paths
from evermatter.vault_store import vectors
sidecar = index_paths.sidecar_path(Path(sys.argv[1]), nonblocking=True)
held = {"chunks": {}, "units": {}}
if sidecar.exists():
    with closing(sqlite3.connect(sidecar.as_uri() + "?mode=ro", uri=True, timeout=30)) as side:
        tables = {name for (name,) in side.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for kind, table, column in (
            ("chunks", "chunks", "file_path"), ("units", "semantic_unit_vectors", "parent_path"),
        ):
            if table in tables:
                held[kind] = {path: [rows, mtime] for path, rows, mtime in side.execute(
                    f"SELECT {column}, COUNT(*), MAX(file_mtime) FROM {table} GROUP BY 1")}
names = sorted(p.name for p in sidecar.parent.iterdir()
               if p.name == index_paths.EMBEDDINGS_SIDECAR or index_paths.SPACE_SIDECAR_RE.fullmatch(p.name))
outside = sorted(path for path in {*held["chunks"], *held["units"]} if not vectors.owned(path))
print(json.dumps({"serving": sidecar.name, "sidecars": names, "outside": outside, **held}))
"""

#: Serve as ``python -m evermatter`` does, and keep the recall job's own answer when it ends. The job
#: runs on a thread of the served process, and no door reports its state.
_SERVE_KEEPING_THE_JOB = """
import json, sys
from pathlib import Path
from evermatter import recall_migration
from evermatter.__main__ import main
answer, job = Path(sys.argv.pop(1)), recall_migration.run
def run(vault_root, stop):
    ended = "failed"
    try:
        ended = job(vault_root, stop)
    finally:
        part = answer.with_suffix(".part")
        part.write_text(json.dumps({"ended": ended, "status": recall_migration.status(vault_root)}))
        part.replace(answer)
    return ended
recall_migration.run = run
sys.exit(main())
"""

#: How often the start that runs the recall job asks whether the job and the drain are done.
JOB_POLL_SECONDS = 5.0
#: How often the run asks whether the service's scope pass has finished.
SCOPE_PASS_POLL_SECONDS = 5.0


#: Which of the candidate pages a policy restricts, judged by the product's own rule for a
#: governed lifecycle write (`lifecycle._restricting_scope_ids`), from the files of a file-mode vault.
_RESTRICTED_CHILD = _BOUND_COPY + """
import hashlib, json, sys
from pathlib import Path
from evermatter import find_corpus
from evermatter.governance import lifecycle, membership, policy
vault = Path(sys.argv[1])
loaded = policy.load(vault)
found = {"policy": "empty" if loaded.empty else "blocked" if loaded.blocked else "in force", "restricted": []}
if not loaded.empty and not loaded.blocked:
    restricting = lifecycle._restricting_scope_ids(loaded)
    for rel in json.loads(sys.stdin.read()):
        source = vault / rel
        raw = source.read_bytes()
        page = find_corpus.parse_page(source, source.stat().st_mtime, vault, content=raw)
        if page is not None and restricting & membership.evaluate_snapshot(
                page, loaded, content_hash=hashlib.sha256(raw).hexdigest()):
            found["restricted"].append(rel)
print(json.dumps(found))
"""

@dataclasses.dataclass(frozen=True)
class WarmCase:
    """The one search that warms a phase's lanes; the measured pages stay unread until measured."""

    id: str = "warm-up"
    tool: str = "search_memory"
    arguments: dict[str, Any] = dataclasses.field(
        default_factory=lambda: {"query": "warm", "limit": 1}
    )


#: A policy pair that restricts one page from an external audience, as the lifecycle suites write
#: it. The ids are the fixtures' own; the run writes it only on a copy that has no restricted page.
_PLANTED_SCOPE = "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths: [{path}]\n"
_PLANTED_RULE = (
    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
    'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 4\n'
)
_PLANTED_NAME = "acceptance-run.yaml"
# Choose from the installed wheel and the copy's overlays. A fixture needs an ordinary compiled
# page, an unscoped observation and an explicit relation with no special endpoint requirements.
_FIXTURE_CHILD = _BOUND_COPY + """
import json
from evermatter import kbdir, note_types, relation_registry, semantic_language_registry
from evermatter.vocabulary import registry
vault = Path(sys.argv[1])
types = registry.load(note_types.SPEC, vault).typed.types
note = next(t for t in types.values() if t.status == "active" and t.role == "compiled"
            and t.folder and t.claim_sections and t.statuses and not t.required_fields
            and not t.profile and t.partition == "none")
language = semantic_language_registry.load_registry(vault)
category = next(c.key for c in (*language.core_categories.values(), *language.categories.values())
                if c.status == "active" and not c.projects and not c.page_types
                and language.resolve_category(c.key, page_type=note.key).definition == c)
relations = relation_registry.load_registry(vault)
relation = next(d.key for d in (*relations.core.values(), *relations.extensions.values())
                if d.status == "active" and relations.is_specific(d.key)
                and not (d.projects or d.source_kinds or d.target_kinds or relations.endpoints_of(d.key))
                and relations.resolve(d.key, page_type=note.key, origin="semantic_relation").status in ("core", "extension"))
print(json.dumps({"folder": kbdir.managed_join(layout.area_folder(note, layout.of(vault))),
                  "type": note.key, "status": note.statuses[0], "category": category, "relation": relation}))
"""


def managed_root(vault: Path) -> Path:
    from evermatter import kbdir, layout

    return kbdir.managed_root(vault, layout=layout.of(vault))


def governance_folder(vault: Path) -> Path:
    from evermatter.governance import policy

    return managed_root(vault) / policy.GOVERNANCE_DIRNAME


def markers(vault: Path) -> Path:
    from evermatter.governance import lifecycle

    return governance_folder(vault) / lifecycle.TOMBSTONE_DIR


#: How often the recovery window asks the door, and the vector drain, whether the page is back.
POLL_SECONDS = 1.0
OBSERVATION_SECONDS = 0.05
#: In a measured write, from a probe of recall that did not give the page to the next one: this pause
#: sets how wide the served intervals are.
SERVED_POLL_SECONDS = 0.2
CONTROL_SAVES = 3  # An independent median keeps a single delayed save from hiding slow recovery.
#: A recovery served later than the ordinary saves by more than this, in seconds, fails.
RECOVERY_LATE_SECONDS = 2.0
#: The code of a read or search that has no answer yet and asks for the same call again.
RETRY_THE_READ = "RETRIEVAL_INDEX_WARMING"


def not_complete(state: Mapping[str, Any]) -> bool:
    """Whether recall has not answered yet: it asks for the same call again, or its search says it is partial."""
    codes = (state["read_code"], state["search_code"])
    return RETRY_THE_READ in codes or not (state["search_ready"] or state["search_code"])


#: Where the recovery window waits for a complete answer before it goes on, by the key in its record.
RECOVERY_WAITS = {"before": "before the trash", "after_trash": "after the trash"}
#: How long a door reconcile and its preview may run as a job before the run stops waiting.
RECONCILE_SECONDS = 1800.0


def spread(values: Sequence[float]) -> dict[str, Any]:
    """The median and inclusive deciles in the sample's own unit."""
    deciles = statistics.quantiles(values, n=10, method="inclusive") if len(values) > 1 else values
    return {
        "n": len(values),
        "median": statistics.median(values) if values else None,
        "p10": deciles[0] if deciles else None,
        "p90": deciles[-1] if deciles else None,
        "min": min(values, default=None),
        "max": max(values, default=None),
    }


#: The read cells task 7.6 compares: the first request after the warm-up, the first search and
#: page read of each sampled page, and the later ones.
READ_CELLS = ("first_request", "first_search", "first_read", "later_search", "later_read")


def call_cells(start: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Each read cell's calls in one start."""
    calls = start["calls"]

    def of(tool: str, later: bool) -> list[dict[str, Any]]:
        return [c for c in calls if c["tool"] == tool and (c["repeat"] > 0) == later]

    return {
        "first_request": calls[:1],
        "first_search": of("search_memory", False),
        "first_read": of("read_page", False),
        "later_search": of("search_memory", True),
        "later_read": of("read_page", True),
    }


def timing_cells(starts: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each read cell's spread over the usable calls of every start of one mode, in milliseconds."""
    held = [call_cells(start) for start in starts]
    return {
        cell: spread([call["ms"] for cells in held for call in cells[cell] if call["usable"]])
        for cell in READ_CELLS
    }


# --- The read rule (design D19) --------------------------------------------------------------
#
# Two copies of one snapshot serve the reads, one in each mode. Their cold starts run in pairs.
# Every start gives one value of each cell, the median of its calls. A cell is judged on the differences
# within the pairs: their Student's t interval against its margin. A page is also judged on its own
# differences, calls over a second by a sign test, and each start's mean catches what these leave out.

MODES = ("store", "file")
#: The pairs of the run, and the pairs that one extension adds for an open cell.
FIRST_PAIRS = 24
EXTRA_PAIRS = 24
#: The later rounds of every page in one start, after its first.
LATER_ROUNDS = 1
#: The pages of a run, at least this many and an odd number: see `unjudged_pages`.
MIN_READ_PAGES = 9
#: How much slower store mode may be in each cell, in milliseconds. We chose these numbers; they are
#: not measured limits of what a person notices.
MARGINS_MS = {
    "first_request": 100.0, "first_search": 100.0, "first_read": 25.0, "later_search": 100.0, "later_read": 25.0,
}
#: The cold starts of the file copy that measure the start noise before the first pair. A cell's limit on
#: their standard deviation is its own margin: what decides a cell is the spread in milliseconds against it.
NOISE_STARTS = 6
#: A call that takes longer than this is a stall, and a page that is proven slower in store mode and takes
#: longer than this there fails.
SLOW_PAGE_MS = 1000.0
#: The one-sided level of the sign test on stalls, for each cell.
STALL_LEVEL = 0.0125
#: The cells that have a value per page. The first request is one call of one page in each start.
PAGE_CELLS = ("first_search", "first_read", "later_search", "later_read")
#: The two-sided confidence of the interval, at both looks.
CONFIDENCE = 0.975


def unjudged_pages(count: int) -> bool:
    """Whether a run over ``count`` pages can never pass.

    With an even number, the page order shifts with the pair number in step with the mode that
    starts, so a page's place in a start would be tied to the mode order.
    """
    return count < MIN_READ_PAGES or count % 2 == 0


def t_within(t: float, df: int) -> float:
    """P(|T| <= t) for Student's t with ``df`` whole degrees of freedom, by its finite series."""
    theta = math.atan(t / math.sqrt(df))
    cos2 = math.cos(theta) ** 2
    odd = df % 2
    term = math.cos(theta) if odd else 1.0
    total = 0.0
    for k in range(df // 2):
        total += term
        term *= cos2 * ((2 * k + 2) / (2 * k + 3) if odd else (2 * k + 1) / (2 * k + 2))
    inner = math.sin(theta) * total
    return (2 / math.pi) * (theta + inner) if odd else inner


def t_critical(confidence: float, df: int) -> float:
    """The value that Student's t stays within, on both sides, with probability ``confidence``."""
    low, high = 0.0, 1.0
    while t_within(high, df) < confidence:
        high *= 2
    for _ in range(100):
        middle = (low + high) / 2
        if t_within(middle, df) < confidence:
            low = middle
        else:
            high = middle
    return high


def pair_plan(number: int, pages: Sequence[Any]) -> tuple[tuple[str, str], list[Any]]:
    """Pair ``number``, from 1: the order of its two starts, and the page order both of them read."""
    order = MODES if number % 2 else MODES[::-1]
    shift = (number - 1) % len(pages)
    return order, [*pages[shift:], *pages[:shift]]


def pair_starts(pairs: Sequence[Mapping[str, Any]], mode: str) -> list[dict[str, Any]]:
    return [start for pair in pairs for start in pair["starts"] if start["mode"] == mode]


def pair_values(pairs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What each finished pair measured in each mode: all that the read verdict is made from.

    One start gives one value of each cell, the median of its usable calls of that cell (the first
    request is one call); None when it has none. ``calls`` keeps them all for the pages.
    """
    values = []
    for pair in pairs:
        found: dict[str, Any] = {"pair": pair["pair"], "pages": len(pair["pages"])}
        for start in pair["starts"]:
            found[start["mode"]] = {
                **{cell: spread_of["median"] for cell, spread_of in timing_cells([start]).items()},
                "calls": call_cells(start),
                "unusable": sum(not call["usable"] for call in start["calls"]),
            }
        values.append(found)
    return values


def start_noise(starts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """How far the cold starts of one copy scatter in each cell, against the margin that the cell is judged by.

    One start gives one value of a cell, as in a pair (`pair_values`). The spread is the sample standard
    deviation over the starts. A cell that a start gave no value has an unknown spread and is above its limit.
    """
    held = [{cell: found["median"] for cell, found in timing_cells([start]).items()} for start in starts]
    cells = {}
    for cell in READ_CELLS:
        values = [row[cell] for row in held]
        known = len(values) == NOISE_STARTS and None not in values
        cells[cell] = {
            "sd_ms": statistics.stdev(values) if known else None, "limit_ms": MARGINS_MS[cell], "values_ms": values,
        }
    return {
        "cells": cells,
        "above": [cell for cell, found in cells.items()
                  if found["sd_ms"] is None or found["sd_ms"] > found["limit_ms"]],
        "load_average": [start["load_average"] for start in starts],
    }


def noise_text(attempt: Mapping[str, Any]) -> str:
    """One start-noise check in words: the five figures and their limits, or why it has none."""
    if "failed" in attempt:
        return f"not measured: {attempt['failed']}"
    figures = ", ".join(
        f"{cell} {'unmeasured' if found['sd_ms'] is None else format(found['sd_ms'], '.1f')} "
        f"of {found['limit_ms']:.0f} ms"
        for cell, found in attempt["cells"].items()
    )
    verdict = f"above the limit in {', '.join(attempt['above'])}" if attempt["above"] else "within the limits"
    return f"{verdict}; standard deviation over {NOISE_STARTS} file-mode starts against the limit: {figures}"


def cell_verdict(low: float, high: float, margin: float, *, extended: bool) -> str:
    """What a cell's interval says: at the first pairs, or after the extension."""
    if low > margin:
        return "fail"
    # A proven slowdown inside the margin is decided at once; one that may pass it needs more pairs.
    if low > 0 and (extended or high <= margin):
        return "slower"
    return "pass" if high <= margin else "open"


def t_interval(differences: Sequence[float], confidence: float) -> tuple[float, float]:
    """The two-sided interval of the mean of ``differences``, from Student's t."""
    mean = statistics.fmean(differences)
    half = t_critical(confidence, len(differences) - 1) * statistics.stdev(differences) / math.sqrt(len(differences))
    return mean - half, mean + half


def slower_pages(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The pages that are proven slower in store mode.

    For each page cell and each page, one paired interval of that page's store minus file differences,
    at `CONFIDENCE` corrected for the number of pages (Bonferroni), so that identical modes are rarely
    named. A page whose interval is above zero fails when its store median is over `SLOW_PAGE_MS`, and
    is ``slower`` otherwise. A pair without a usable call of the page in both modes has no difference.
    """
    found = []
    for cell in PAGE_CELLS:
        taken = []
        for row in rows:
            by_mode = {}
            for mode in MODES:
                times: dict[str, list[float]] = {}
                for call in row[mode]["calls"][cell]:
                    if call["usable"]:
                        times.setdefault(call["path"], []).append(call["ms"])
                by_mode[mode] = {path: statistics.median(ms) for path, ms in times.items()}
            taken.append(by_mode)
        paths = sorted({path for by_mode in taken for mode in MODES for path in by_mode[mode]})
        for path in paths:
            both = [
                (by_mode["store"][path], by_mode["file"][path])
                for by_mode in taken if path in by_mode["store"] and path in by_mode["file"]
            ]
            if len(both) < 2:
                continue
            differences = [store - files for store, files in both]
            low, high = t_interval(differences, 1 - (1 - CONFIDENCE) / len(paths))
            if low > 0:
                store = statistics.median(store for store, _ in both)
                found.append({
                    "cell": cell, "path": path, "pairs": len(both), "store_median_ms": store,
                    "file_median_ms": statistics.median(files for _, files in both),
                    "interval_ms": [low, high], "verdict": "fail" if store > SLOW_PAGE_MS else "slower",
                })
    return found


def stalled_cells(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The cells where store mode stalls in proven more pairs than file mode.

    In each pair, each mode's calls over `SLOW_PAGE_MS` are counted, usable or not. An exact one-sided
    sign test over the pairs whose two counts differ, at `STALL_LEVEL`, decides for each cell.
    """
    found = []
    for cell in READ_CELLS:
        counts = [
            {mode: sum(call["ms"] > SLOW_PAGE_MS for call in row[mode]["calls"][cell]) for mode in MODES}
            for row in rows
        ]
        differ = [count for count in counts if count["store"] != count["file"]]
        more = sum(count["store"] > count["file"] for count in differ)
        chance = sum(math.comb(len(differ), k) for k in range(more, len(differ) + 1)) / 2 ** len(differ)
        if chance <= STALL_LEVEL:
            found.append({
                "cell": cell, "store_calls": sum(count["store"] for count in counts),
                "file_calls": sum(count["file"] for count in counts),
                "pairs_more_in_store": more, "pairs_that_differ": len(differ), "chance": chance,
            })
    return found


def slower_on_average(rows: Sequence[Mapping[str, Any]], named: set[str]) -> list[dict[str, Any]]:
    """The cells outside ``named`` whose starts are proven slower on average in store mode.

    A median does not move for slow calls that are fewer than half of a start's, so each cell also gets
    one interval, at `CONFIDENCE`, of the pair differences of each start's mean over its usable calls.
    """
    found = []
    for cell in READ_CELLS:
        if cell in named:
            continue
        differences = []
        for row in rows:
            times = {mode: [call["ms"] for call in row[mode]["calls"][cell] if call["usable"]] for mode in MODES}
            if all(times.values()):
                differences.append(statistics.fmean(times["store"]) - statistics.fmean(times["file"]))
        if len(differences) < 2 or len(differences) < len(rows):
            continue  # no pair is dropped: a missing value leaves the mean unmeasured
        low, high = t_interval(differences, CONFIDENCE)
        if low > 0:
            found.append({
                "cell": cell, "pairs": len(rows), "mean_ms": statistics.fmean(differences),
                "interval_ms": [low, high],
            })
    return found


def call_extremes(values: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """For each mode and cell the slowest call and the calls over `SLOW_PAGE_MS`, usable or not."""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for mode in MODES:
        found[mode] = {}
        for cell in READ_CELLS:
            taken = [call["ms"] for row in values for call in row[mode]["calls"][cell]]
            found[mode][cell] = {
                "slowest_ms": max(taken, default=None), "over_1000_ms": sum(ms > SLOW_PAGE_MS for ms in taken),
            }
    return found


def start_name(failed: Mapping[str, Any]) -> str:
    """Which start failed, without the error's own text, which can name a path."""
    pair = "the settle start" if failed["pair"] is None else f"pair {failed['pair']}"
    return f"{pair} in {failed['mode']} mode ({failed['error']})"


def compare_reads(
    values: Sequence[Mapping[str, Any]],
    trial: int | None = None,
    failed_starts: Sequence[Mapping[str, Any]] = (),
    cut_short: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The read verdict: every branch of the read rule is in this function.

    It judges from the pair values. Of the ``cut_short`` pairs it counts the unusable reads alone.
    Returns ``cells``, the pairs that the run ``owed``, the ``first_look`` at the first pairs (None
    until they are in, and in a trial), the ``slower_pages``, the ``stalls``, the ``slower_means``, the
    ``calls`` extremes and the ``row``. A trial judges no cell and no page.
    """

    def judge(rows: Sequence[Mapping[str, Any]], cell: str, extended: bool = False) -> dict[str, Any]:
        # Store minus file within each pair. No pair is dropped: a missing value leaves it unmeasured.
        differences = [
            None if row["store"][cell] is None or row["file"][cell] is None else row["store"][cell] - row["file"][cell]
            for row in rows
        ]
        margin = MARGINS_MS[cell]
        found = {
            "pairs": len(rows), "margin_ms": margin, "differences_ms": differences,
            "mean_ms": None, "interval_ms": None, "verdict": "unmeasured",
        }
        if len(differences) < 2 or None in differences:
            return found
        low, high = t_interval(differences, CONFIDENCE)
        verdict = cell_verdict(low, high, margin, extended=extended)
        return {**found, "mean_ms": statistics.fmean(differences), "interval_ms": [low, high], "verdict": verdict}

    complete = not trial and len(values) >= FIRST_PAIRS
    first_look = {cell: judge(values[:FIRST_PAIRS], cell) for cell in READ_CELLS} if complete else None
    owed = trial or FIRST_PAIRS
    if first_look and any(found["verdict"] == "open" for found in first_look.values()):
        owed = FIRST_PAIRS + EXTRA_PAIRS

    # The second look: a run that owes the extension judges every cell and page on all of its pairs.
    second = owed == FIRST_PAIRS + EXTRA_PAIRS and len(values) >= owed
    judged = values[: owed if second else FIRST_PAIRS]
    cells: dict[str, dict[str, Any]] = {}
    for cell in READ_CELLS:
        if first_look is None:
            cells[cell] = {**judge(values, cell), "verdict": "unmeasured"}
        elif second:
            cells[cell] = judge(judged, cell, extended=True)
        else:
            cells[cell] = first_look[cell]
    pages = slower_pages(judged) if complete else []
    stalls = stalled_cells(judged) if complete else []

    def cells_with(*verdicts: str) -> list[str]:
        return [cell for cell in READ_CELLS if cells[cell]["verdict"] in verdicts]

    # The mean speaks only where no other finding does; an open cell names no slowdown.
    named = {*cells_with("slower", "fail"), *(found["cell"] for found in [*pages, *stalls])}
    means = slower_on_average(judged, named) if complete else []

    def interval_of(cell: str) -> str:
        found = cells[cell]
        low, high = found["interval_ms"]
        return (
            f"{cell} is {found['verdict']} after {found['pairs']} pairs, interval {low:.1f} to {high:.1f} ms "
            f"with a margin of {found['margin_ms']:.0f} ms"
        )

    def pages_judged(verdict: str) -> tuple[int, str]:
        found = [page for page in pages if page["verdict"] == verdict]
        where = ", ".join(cell for cell in PAGE_CELLS if any(page["cell"] == cell for page in found))
        return len({page["path"] for page in found}), where

    failed = []
    if over := cells_with("fail"):
        failed.append(f"store mode is slower beyond the margin in {', '.join(over)}")
    count, where = pages_judged("fail")
    if count:
        failed.append(
            f"{count} pages are proven slower in store mode and take over {SLOW_PAGE_MS:,.0f} ms there, in {where}"
        )
    # Every proven slowdown that does not fail: the row names it beside a fail too.
    slower = [interval_of(cell) for cell in cells_with("slower")]
    count, where = pages_judged("slower")
    if count:
        slower.append(f"{count} pages are proven slower in store mode, in {where}")
    slower += [
        f"{found['cell']} has {found['store_calls']} calls over {SLOW_PAGE_MS:,.0f} ms in store mode and "
        f"{found['file_calls']} in file mode, more in store mode in {found['pairs_more_in_store']} of the "
        f"{found['pairs_that_differ']} pairs that differ"
        for found in stalls
    ]
    slower += [
        f"{found['cell']} is slower on average after {found['pairs']} pairs, interval {found['interval_ms'][0]:.1f} "
        f"to {found['interval_ms'][1]:.1f} ms"
        for found in means
    ]
    waiting = []
    if not values:
        waiting.append("the read comparison did not run")
    unusable = {mode: unusable_reads(cut_short, mode) + sum(row[mode]["unusable"] for row in values) for mode in MODES}
    if any(unusable.values()):
        counts = ", ".join(f"{count} in {mode} mode" for mode, count in unusable.items())
        waiting.append(f"unusable reads: {counts}")
    if failed_starts:
        waiting.append(f"failed starts: {', '.join(map(start_name, failed_starts))}")
    if values:
        if trial:
            waiting.append(f"a trial of {trial} pairs never passes")
        else:
            if len(values) < owed:
                waiting.append(f"{len(values)} of the {owed} pairs that the run owes are finished")
            if unmeasured := cells_with("unmeasured"):
                waiting.append(f"unmeasured read cells: {', '.join(unmeasured)}")
            if few := sorted({row["pages"] for row in values if unjudged_pages(row["pages"])}):
                waiting.append(f"pairs read {few} pages; the rule needs an odd number, at least {MIN_READ_PAGES}")
    undecided = [interval_of(cell) for cell in cells_with("open")] if complete else []
    owner = ["the owner decides"] if slower or undecided else []
    if failed:
        row = ("fail", "; ".join([*failed, *slower]))
    elif waiting or owner:
        row = ("incomplete", "; ".join([*waiting, *slower, *undecided, *owner]))
    else:
        row = ("pass", "every read cell meets the read rule and nothing is proven slower")
    return {
        "cells": cells, "owed": owed, "first_look": first_look, "slower_pages": pages, "stalls": stalls,
        "slower_means": means, "calls": call_extremes(values), "row": row,
    }


def pairs_owed(record: Mapping[str, Any]) -> int:
    """How many pairs the run of ``record`` owes."""
    return compare_reads(pair_values(record["pairs"]), record["trial_pairs"])["owed"]


def cut_short_pairs(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The pairs that were stopped half done, the one that a stopped run still holds open among them."""
    return [*(record.get("unfinished") or []), *([record["open"]] if record.get("open") else [])]


def unusable_reads(pairs: Sequence[Mapping[str, Any]], mode: str) -> int:
    """The calls of ``mode``'s starts in ``pairs`` that gave no usable answer."""
    return sum(not call["usable"] for start in pair_starts(pairs, mode) for call in start["calls"])


def mode_reads(
    pairs: Sequence[Mapping[str, Any]], mode: str, cut_short: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """One mode's counts over every finished pair, and its unusable replies in the ``cut_short`` pairs too."""
    starts = pair_starts(pairs, mode)
    calls = [call for start in starts for call in start["calls"]]
    return {
        "starts": len(starts),
        "warm_seconds": [
            round(warm_seconds(start), 1) for start in starts
        ],
        "refused": sum(call["code"] is not None for call in calls),
        "unusable": unusable_reads([*pairs, *cut_short], mode),
        "searches_that_found_their_page": sum(bool(call["found"]) for call in calls),
        "searches": sum(call["tool"] == "search_memory" for call in calls),
    }


async def noted_start(
    record: dict[str, Any], save: Callable[[], None], pair: int | None, mode: str, start: Any
) -> dict[str, Any]:
    """Await one cold start. A start that fails or never warms is recorded before the error leaves.

    The record stays in the report, so a resumed run that serves the pair again still holds it. An
    interrupt is not a failure of the start.
    """
    try:
        return await start
    except Exception as error:
        record.setdefault("failed_starts", []).append(
            {"pair": pair, "mode": mode, "error": type(error).__name__, "reason": str(error)[:500]}
        )
        save()
        raise


async def run_pairs(
    record: dict[str, Any],
    pages: Sequence[dict[str, Any]],
    serve: Callable[[str, int, list[dict[str, Any]], int], Any],
    save: Callable[[], None],
) -> None:
    """Serve the pairs that ``record`` still owes, in the sequence that the pair number fixes.

    ``serve(mode, number, pages, repeats)`` makes one cold start. ``save`` runs after every start
    and every finished pair, so a stopped run keeps both. A pair that a stop left half done moves
    to ``unfinished`` and is served again under its own number.
    """
    if half := record.pop("open", None):
        record["unfinished"].append(half)
    while (number := len(record["pairs"]) + 1) <= pairs_owed(record):
        order, ordered = pair_plan(number, pages)
        pair = record["open"] = {
            "pair": number, "order": list(order), "pages": [page["path"] for page in ordered], "starts": [],
        }
        for mode in order:
            start = await noted_start(record, save, number, mode, serve(mode, number, ordered, LATER_ROUNDS))
            pair["starts"].append({"mode": mode, **start})
            save()
        record["pairs"].append(record.pop("open"))
        save()
        blind = [start["mode"] for start in pair["starts"] if not any(call["found"] for call in start["calls"])]
        if blind:
            raise RuntimeError(f"pair {number}: no search found its page in {' and '.join(blind)} mode")


def incomplete_vectors(
    store: Mapping[str, Any], files: Mapping[str, Any], held: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    """Why a copy lacks complete vectors; empty when neither does.

    ``store`` is `_VECTORS_CHILD`'s answer on the store-mode copy, ``files`` is what
    ``exomem index --dry-run`` answers on the file-mode copy, and ``held`` is
    `_VECTOR_PATHS_CHILD`'s answer on each. Neither mode's own count sees a file that only the
    other one embedded, so the two sidecars are compared path by path.
    """
    why = []
    if not store.get("caught_up"):
        why.append("the store-mode drain has not caught up")
    if store.get("parked"):
        why.append(f"{store['parked']} pages of the store-mode copy are parked without vectors")
    owed = {key: files.get(key) for key in ("files_to_embed", "unit_parents_to_embed")}
    if any(count != 0 for count in owed.values()):
        why.append(f"the file-mode copy still has to embed: {owed}")
    if not files.get("scanned"):
        why.append("the file-mode index walked no page")
    for kind, what in (("chunks", "chunks"), ("units", "unit vectors")):
        for mode, other in (MODES, MODES[::-1]):
            if only := sorted(set(held[mode][kind]) - set(held[other][kind])):
                why.append(
                    f"{len(only)} paths hold {what} in the {mode}-mode copy alone, such as {', '.join(only[:5])}"
                )
    return why


def encoded_by_job(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The files outside the store whose vectors appeared or changed between two readings.

    The drain writes no row of such a file, so during one start these rows are the recall job's.
    """
    return [
        path for path in after["outside"]
        if any(after[kind].get(path) != before[kind].get(path) for kind in ("chunks", "units"))
    ]


def refuse_outward_links(vault: Path) -> None:
    """Refuse a copied vault with a link that leaves it: a write through it would reach elsewhere."""
    root = vault.resolve()
    for directory, folders, names in os.walk(vault):
        for name in (*folders, *names):
            path = Path(directory, name)
            if path.is_symlink() and not path.resolve().is_relative_to(root):
                raise Refusal(f"the vault holds a link that leaves it: {path.relative_to(vault).as_posix()}")


def copy_vectors(source: Rig, target: Rig) -> None:
    """Give ``target``'s copy the whole vector sidecar of ``source``'s; neither is serving."""
    (_, sidecar), _ = source.child(_PROBE_PATHS)
    (_, own), _ = target.child(_PROBE_PATHS)
    with contextlib.closing(sqlite3.connect(Path(sidecar).as_uri() + "?mode=ro", uri=True)) as read:
        with contextlib.closing(sqlite3.connect(own)) as write:
            read.backup(write)


def earlier_reads(path: Path) -> dict[str, Any]:
    """The read pairs of an earlier run's report, which `--resume-from` continues."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))["reads_paired"]
        numbers = [pair["pair"] for pair in record["pairs"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refusal(f"--resume-from is not a report with read pairs ({type(error).__name__}).") from None
    if numbers != list(range(1, len(numbers) + 1)):
        raise Refusal("--resume-from holds read pairs out of sequence.")
    return record


#: The history actions that record what retired a relationship: the closed set that the
#: `store_relationship_history.action` CHECK constraint fixes, less `add`.
RETIRING_ACTIONS = frozenset({"retire", "supersede"})


def exported_relationship_ids(history: Path) -> list[Any] | None:
    """The ids that a rollback's history export records as retired or superseded, or None without an export."""
    if not history.is_file():
        return None
    with history.open(encoding="utf-8") as rows:
        return sorted({
            row["relationship_id"]
            for row in map(json.loads, filter(str.strip, rows))
            if row.get("action") in RETIRING_ACTIONS
        })


#: The lists of `compare_relationships` that name a lost, added, changed or revived id, endpoint,
#: unit id or unresolved target. Any entry in one fails task 5.7 (D19).
RELATIONSHIP_CHANGES = (
    "relationships_lost",
    "relationships_new",
    "relationships_changed",
    "relationships_revived",
    "retired_lost",
    "retired_new",
    "unit_ids_lost",
    "unit_ids_new",
    "unit_ids_changed",
    "unresolved_lost",
    "unresolved_new",
)


def compare_relationships(
    before: dict[str, Any], after: dict[str, Any], *, exported: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """What a rollback and re-migration changed in the stored relationships, by id.

    Re-migration restores live relationships only. A retired one survives when it is still stored
    retired, or when the rollback's history export (``exported``) holds its retire or supersede row.
    """
    rows = [{row[0]: row for row in side["relationships"]} for side in (before, after)]
    units = [{row[0]: row for row in side["units"]} for side in (before, after)]
    orphans = [{tuple(item) for item in side["orphans"]} for side in (before, after)]
    retired = [set(side["retired"]) for side in (before, after)]
    kept = retired[1] | set(exported or ())
    return {
        "relationships": len(rows[0]),
        "retired_relationships": len(retired[0]),
        "retired_lost": sorted(retired[0] - kept),
        "retired_new": sorted(retired[1] - retired[0]),
        "unresolved_targets": len(orphans[0]),
        "unit_ids": len(units[0]),
        "relationships_lost": sorted(rows[0].keys() - rows[1].keys()),
        "relationships_new": sorted(rows[1].keys() - rows[0].keys()),
        "relationships_changed": sorted(k for k in rows[0].keys() & rows[1].keys() if rows[0][k] != rows[1][k]),
        "relationships_revived": sorted(retired[0] & rows[1].keys()),
        "unit_ids_lost": sorted(units[0].keys() - units[1].keys()),
        "unit_ids_new": sorted(units[1].keys() - units[0].keys()),
        "unit_ids_changed": sorted(k for k in units[0].keys() & units[1].keys() if units[0][k] != units[1][k]),
        "unresolved_lost": sorted(orphans[0] - orphans[1], key=repr),
        "unresolved_new": sorted(orphans[1] - orphans[0], key=repr),
    }


def find_key(answer: Any, key: str) -> Any:
    """The first value under ``key`` in a door answer, searched breadth first."""
    queue = [answer]
    while queue:
        item = queue.pop(0)
        if isinstance(item, dict):
            if item.get(key) is not None:
                return item[key]
            queue.extend(item.values())
        elif isinstance(item, list):
            queue.extend(item)
    return None


def search_arguments(page: dict[str, Any], limit: int) -> dict[str, Any]:
    # Two pages can share a title. Ask for paths and lane readiness on both sides.
    return {"query": page["query"], "limit": limit, "detail": "full", "options": {"include_timings": True}}


def read_returns(answer: Any, page: dict[str, Any]) -> bool:
    return (
        isinstance(answer, dict) and refusal_code(answer) is None
        and answer.get("path") == page["path"] and isinstance(answer.get("body"), str)
        and bool(answer["body"].strip())
    )


def search_ready(answer: Any) -> bool:
    from evermatter.commands import _search_notice

    return (
        isinstance(answer, dict) and isinstance(answer.get("hits"), list)
        and not refusal_code(answer) and not answer.get("notice") and not answer.get("lag")
        and not _search_notice(answer)
    )


def has_hit(answer: Any, page: dict[str, Any]) -> bool:
    """A hit in a partial response still disproves absence."""
    if not isinstance(answer, dict):
        return False
    return any(
        isinstance(hit, dict) and (
            hit.get("path") == page["path"]
            or (page.get("id") and str(hit.get("ref") or "").endswith(f"memory/{page['id']}"))
        )
        for hit in answer.get("hits") or []
    )


def search_finds(answer: Any, page: dict[str, Any]) -> bool:
    return search_ready(answer) and has_hit(answer, page)


_RECOVERY_PROOF_CHILD = _BOUND_COPY + """
import json, sys
from pathlib import Path
from evermatter.governance import lifecycle, receipts
from evermatter.governance.principal import library_scope

marker = json.load(sys.stdin)
with library_scope():
    records = receipts.event_records(Path(sys.argv[1]))


def proves(intent, kind, outcome):
    if not intent or intent.get("phase") != "intent":
        return False
    events = [r for r in records if r.get("causation_id") == intent["event_id"]]
    return (
        any(r["event_type"] == kind and r.get("manifest_digest") == intent["prepared"]
            and r.get("exact_state_digest") == intent["target"]
            and [r["event_id"]] == intent["affected_ids"] for r in events)
        and any(r["event_type"] == "critical" and r["phase"] == "committed"
                and r.get("outcome") == outcome for r in events)
    )


def verified():
    if not lifecycle._marker_shape_valid(marker, frozenset({"deletion"}), records):
        return False
    deleted = next(r for r in records if r["event_id"] == marker["event_id"])
    if not proves(deleted, "deletion", "deleted"):
        return False
    # Recovery has its own manifest. The placements bind both operations to the same bytes and paths.
    items = tuple(lifecycle.ManifestItem(**item) for item in marker["manifest"])
    prior, target = (lifecycle._digest(lifecycle._placement_descriptor(items, "recovery_" + phase))
                     for phase in ("prior", "target"))
    return any(
        r.get("operation") == "governed_recovery" and r["instance_id"] == deleted["instance_id"]
        and r["seq"] > deleted["seq"] and r.get("prior") == prior and r.get("target") == target
        and proves(r, "recovery", "recovered") for r in records
    )


print(json.dumps(verified()))
"""


def deletion_marker(vault: Path, source: str, trash: str) -> dict[str, Any] | None:
    for marker in markers(vault).glob("*.json"):
        data = json.loads(marker.read_text(encoding="utf-8"))
        if (
            data.get("operation") == "deletion" and data.get("state") == "committed"
            and data.get("source_root") == source and data.get("trash_root") == trash
            and any(item.get("source_path") == source and item.get("trash_path") == trash
                    for item in data.get("manifest", []))
        ):
            return data
    return None


def tombstone_states(vault: Path, path: str | None = None) -> dict[str, int]:
    """How many lifecycle markers the governance folder holds, by operation and state; with
    ``path``, only the markers of that page, so a copy's own earlier markers do not count."""
    counts: dict[str, int] = {}
    for marker in sorted(markers(vault).rglob("*.json")):
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(marker.read_text(encoding="utf-8"))
            if path is not None and data.get("source_root") != path:
                continue
            key = f"{data.get('operation')}:{data.get('state')}"
            counts[key] = counts.get(key, 0) + 1
    return counts


def plant_policy(vault: Path, rel: str) -> list[str]:
    """Restrict ``rel`` from an external audience; return the policy files written."""
    governance = governance_folder(vault)
    relative = (vault / rel).relative_to(managed_root(vault)).as_posix()
    written = []
    for folder, text in (
        ("scopes", _PLANTED_SCOPE.format(path=json.dumps(relative))),
        ("rules", _PLANTED_RULE),
    ):
        target = governance / folder / _PLANTED_NAME
        if target.exists():
            raise Refusal(f"the copy already holds {target}; the run plants its policy only once.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target.relative_to(vault).as_posix())
    return written


async def call_for(client: Any, name: str, arguments: dict[str, Any], seconds: float) -> Any:
    """One tool call with its own bound, for a job read or a reconcile that outlasts a request."""
    result = await asyncio.wait_for(
        client.call_tool(name, arguments, raise_on_error=False, timeout=seconds), seconds + 30
    )
    return body(result)


def elapsed_bounds(commit: tuple[float, float], last_negative: float, first_positive: float) -> tuple[float, float]:
    """The commit and completion can each fall anywhere inside their observation interval."""
    return max(0.0, last_negative - commit[1]), first_positive - commit[0]


#: The two moments that the time to a served page is counted from.
CLOCKS = ("commit", "request")


def served_bounds(row: Mapping[str, Any]) -> dict[str, tuple[float, float | None]] | None:
    """The bounds of the time until recall gave a write's page, from its commit and from its request.

    None without a bracket of the commit. The upper bound is None for a page that was never given. No page is given
    before its commit, so that is the least time from the request.
    """
    commit = row.get("commit_interval")
    if not commit:
        return None
    low, high = row.get("served_interval") or (row.get("unavailable_for", 0.0), None)
    return {
        "commit": (low, high),
        "request": (low + commit[1] if low else commit[0], None if high is None else high + commit[0]),
    }


def recovery_comparison(store: Mapping[str, Any]) -> tuple[str, str]:
    """D7b's rule: the recovery against three independent ordinary saves, all measured the same way.

    A write's served interval bounds the time until a page read and a complete search give its page, once from its
    commit and once from its request. On each clock [cl, ch] are the medians of the saves' bounds and [rl, rh] the
    recovery's. Pass when rh <= cl on both, on a policy-planted fixture whose restored page has its own vectors.
    Fail when rl - ch is above `RECOVERY_LATE_SECONDS` on one, also for a page that was never served. Otherwise
    incomplete: between the two, the owner decides whether the difference may stay.

    D19 holds each wait of the window for a complete answer (`RECOVERY_WAITS`) to the same two lines from the
    commit, and fails a write whose page recall never gave within the bound after an answer that was not complete.
    Such an answer in an ordinary save raises the medians, so then the row never passes by itself.
    """
    if not store.get("matched_fixture"):
        return "incomplete", "the recovered page is not a policy-planted fixture: run with --plant-policy"
    if not store.get("measured_from_commit"):
        return "incomplete", "the run measured no recovery from its commit: run with --embeddings"
    controls = store.get("ordinary_saves") or []
    writes = {**{f"ordinary save {n}": row for n, row in enumerate(controls, 1)}, "the recovery": store}
    for write, row in writes.items():
        if row.get("to_the_bound"):
            return "fail", (
                f"recall gave {row['not_complete']} answers that were not complete and did not give the page of "
                f"{write} within --recovery-bound"
            )
    samples = [bounds for row in controls if row.get("served_interval") and (bounds := served_bounds(row))]
    if len(controls) != CONTROL_SAVES or len(samples) != CONTROL_SAVES:
        return "incomplete", f"{len(samples)} of {CONTROL_SAVES} ordinary saves gave a served interval"
    medians = {
        clock: tuple(statistics.median(values) for values in zip(*(row[clock] for row in samples), strict=True))
        for clock in CLOCKS
    }

    def shown(bounds: Mapping[str, tuple[float, float]]) -> str:
        return " and ".join("{:.2f} to {:.2f} s after its {}".format(*bounds[clock], clock) for clock in CLOCKS)

    saves = f"ordinary saves (median) {shown(medians)}"
    cl, ch = medians["commit"]
    waits = {when: (store.get(step) or {}).get("unanswered_interval") for step, when in RECOVERY_WAITS.items()}
    if unmeasured := [when for when, wait in waits.items() if not wait]:
        return "incomplete", f"the run did not measure how long recall gave no complete answer {', '.join(unmeasured)}"
    for when, (low, high) in waits.items():
        if low - ch > RECOVERY_LATE_SECONDS:
            return "fail", (
                f"recall gave no complete answer until more than {RECOVERY_LATE_SECONDS:.1f} s after the ordinary "
                f"saves: {low:.2f} to {high:.2f} s {when}, {saves}"
            )
    recovery = served_bounds(store)
    if recovery and "observation_error" not in store:
        for clock in CLOCKS:
            low, high = recovery[clock]
            if low - medians[clock][1] > RECOVERY_LATE_SECONDS:
                span = f"not served at {low:.2f} s" if high is None else f"{low:.2f} to {high:.2f} s"
                return "fail", (
                    f"the recovery was not served until more than {RECOVERY_LATE_SECONDS:.1f} s after the ordinary "
                    f"saves: recovery {span} after its {clock}, {saves}"
                )
    if "observation_error" in store:
        return "incomplete", "an observation error ended the measurement (recovery_store.observation_error)"
    if not store.get("vector_interval"):
        return "incomplete", "the restored page's own vectors were not observed"
    if not recovery or not store.get("served_interval"):
        return "incomplete", "the page was not served within --recovery-bound"
    late = "".join(
        f", no complete answer for {low:.2f} to {high:.2f} s {when}" for when, (low, high) in waits.items() if high > cl
    )
    waited = sum(bool(row.get("not_complete")) for row in controls)
    raised = f", {waited} of {CONTROL_SAVES} ordinary saves waited for a complete answer" if waited else ""
    spans = f"recovery served {shown(recovery)}{late}, {saves}{raised}"
    if all(recovery[clock][1] <= medians[clock][0] for clock in CLOCKS) and not late and not waited:
        return "pass", f"{spans}: not later"
    return "incomplete", f"{spans}: the owner decides whether the difference may stay"


def file_recovery_served(window: dict[str, Any]) -> bool | None:
    """Whether file mode served the recovered page, within its window or after the owner's reconcile.

    File mode is the reference: a page back only after reconcile is its window as it stands. None when the
    window never ran to the recovery.
    """
    if "served_after_seconds" not in window:
        return None
    after = window.get("after_reconcile") or {}
    return window["served_after_seconds"] is not None or bool(after.get("read") and after.get("search"))


def guard_present(vault: Path, marker: dict[str, Any]) -> bool:
    """Read the deletion guard by id. Check the staging directory only once the guard leaves."""
    from evermatter.governance import lifecycle

    root = markers(vault)
    try:
        lifecycle._guard_path(root, marker["event_id"], "deletion").stat()
        return True
    except FileNotFoundError:
        pass
    try:
        staged = os.scandir(root / lifecycle.RECOVERY_DIR)
    except FileNotFoundError:
        return False
    with staged:
        for entry in staged:
            if entry.name.endswith(".json"):
                try:
                    pending = json.loads(Path(entry.path).read_text(encoding="utf-8"))
                except FileNotFoundError:
                    continue
                if pending["source_root"] == marker["source_root"]:
                    return True
    return False


@dataclasses.dataclass
class DrainProbe:
    """Sample committed data without entering the service or holding a snapshot between polls."""

    store: sqlite3.Connection
    side: sqlite3.Connection
    page: str
    head: int
    absent: float
    prepared: str | None = None
    commit: tuple[float, float] | None = None
    seq: int | None = None
    meta: Any = None
    pending: float = 0.0

    def audit_head(self) -> int:
        return self.store.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]

    def poll(self, sample: dict[str, Any]) -> bool:
        from evermatter.embedding_index import StoreRecord
        from evermatter.vault_store import read, vectors

        if self.commit is None:
            start = time.monotonic()
            # The door can first commit this page's review intent. Only the placement starts the lag clock.
            # A move audits both paths. A create can update navigation in that same commit.
            self.seq, revision, latest, digest = self.store.execute(
                "SELECT MAX(seq), MIN(revision), MAX(revision), MAX(sha256) FILTER (WHERE path = ?) "
                "FROM store_audit WHERE seq > ? AND NOT (operation = 'write' AND path IS ?)",
                (self.page, self.head, self.prepared),
            ).fetchone()
            if self.seq is None:
                self.absent = start
                return False
            if revision != latest or not digest:
                raise ValueError("the measured write did not commit the target in one revision")
            self.commit = self.absent, time.monotonic()
            self.meta = read.StoreSnapshot(revision, self.store).page_meta(self.page)
            if not self.meta or self.meta.sha256 != digest:
                raise ValueError("the measured write does not match the stored page")
        start = time.monotonic()
        with self.side:
            self.side.execute("BEGIN")
            record = StoreRecord(self.side)
            cursor = vectors.current_cursor(record)
            stamp = record.stamps([self.page]).get(self.page)
            if cursor is None:
                raise ValueError("the vector cursor became unavailable")
            if cursor[1] < self.seq or not vectors.proves_page(stamp, self.meta):
                self.pending = start
                return False
            # Excluded content also gets a current stamp, with no vectors behind it.
            if not self.side.execute("SELECT 1 FROM chunks WHERE file_path = ? LIMIT 1", (self.page,)).fetchone():
                raise ValueError("the indexed page has no chunks")
        sample.setdefault("vector_interval", elapsed_bounds(self.commit, self.pending, time.monotonic()))
        return True


# --- Verdicts (design D19) --------------------------------------------------------------------
#
# One function per criterion of the acceptance run. Each reads the report and returns its verdict,
# `pass`, `fail` or `incomplete`, with the reason. A missing, unusable or contradictory input is
# `incomplete`, never `pass`. `Acceptance.conclude` is the only caller and the only judge.

#: A task combines its criteria in this order: any `fail` fails it, then any `incomplete`.
VERDICT_ORDER = ("fail", "incomplete", "pass")

#: The door's code for a request key that the run reused with other arguments: the run's own
#: defect, which proves nothing about the recovery.
RETRY_CHANGED_ARGUMENTS = "IDEMPOTENCY_KEY_REUSED"


def combine(verdicts: Iterable[str]) -> str:
    found = set(verdicts)
    return next((verdict for verdict in VERDICT_ORDER if verdict in found), "incomplete")


def build_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """The children import the installed release candidate, never a source checkout or another build."""
    build = ((report.get("isolation") or {}).get("interpreter") or {}).get("build")
    candidate = (report.get("options") or {}).get("release_candidate")
    if not build:
        return "incomplete", "the run recorded no build origin"
    if build.get("distribution") is None:
        return "incomplete", "no installed distribution owns the imported module: a source checkout"
    if build.get("editable") is None:
        return "incomplete", "the distribution's direct_url.json is unreadable: an unrecorded origin"
    if build["editable"]:
        return "incomplete", "the distribution is an editable install"
    if not build.get("listed"):
        return "incomplete", "the distribution's RECORD does not list the imported module: a shadowed install"
    if not candidate:
        return "incomplete", "the run names no release candidate: pass --release-candidate"
    if build.get("version") != candidate:
        return "incomplete", f"the installed version {build.get('version')} is not the release candidate {candidate}"
    return "pass", f"the installed release candidate {candidate}"


def reads_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """The reads row, judged by `compare_reads` from the report's raw pairs."""
    record = report.get("reads_paired") or {}
    return compare_reads(
        pair_values(record.get("pairs") or []), record.get("trial_pairs"), record.get("failed_starts") or (),
        cut_short_pairs(record),
    )["row"]


def store_recovery_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """A governed recovery in store mode serves its page within D7b's bound (`recovery_comparison`).

    A refused recovery fails: it commits nothing, so the window never closes. So does a wait for a complete answer
    that reaches its bound, which opens no window. File mode never decides
    this criterion: it is the mode being retired and has no store commit to bracket.
    """
    window = report.get("recovery_store")
    if not window:
        return "incomplete", "the store-mode recovery window did not run"
    for step, when in RECOVERY_WAITS.items():
        if (window.get(step) or {}).get("to_the_bound"):
            return "fail", f"recall gave no complete answer {when} within --warm-bound"
    if "recover" not in window:
        return "incomplete", window.get("not_opened") or "no recovery request ran"
    code = window["recover"].get("code")
    if code == RETRY_CHANGED_ARGUMENTS:
        return "incomplete", f"the run's retry of the recovery request named changed arguments ({code})"
    if code:
        return "fail", f"the recovery request was refused ({code})"
    if window.get("governed") is False:
        return "fail", "the receipt proof shows an ungoverned recovery"
    verdict, reason = recovery_comparison(window)
    if verdict == "pass" and window.get("governed") is not True:
        return "incomplete", "no receipt proof that the recovery was governed"
    return verdict, reason


def rollback_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """After the rollback, every file equals the page that the store held."""
    rollback = report.get("rollback")
    if not rollback or rollback.get("files_differing") is None:
        return "incomplete", "no rollback ran"
    if differing := rollback["files_differing"]:
        return "fail", f"{len(differing)} files differ from their stored pages"
    if not rollback.get("stored_pages"):
        return "incomplete", "the store held no page to compare"
    return "pass", f"all {rollback['stored_pages']} files equal their stored pages"


#: The tables that the files cannot give under a class policy, and that they fill under every other.
SCOPE_ROW_TABLES = ("page_scope_set", "scope_set")


def queue_mismatch(checked: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The pages queued and not expected, and those expected and not queued, after a re-migration."""
    queued, expected = set(checked["scope_rows_queued"]), set(checked["scope_rows_expected"])
    return sorted(queued - expected), sorted(expected - queued)


def lineage_tables_verdict(found: Mapping[str, Any] | None) -> tuple[str, str]:
    """Every lineage table after serving equals a fresh derivation from the stored bytes (`_LINEAGE_CHILD`)."""
    if found is None:
        return "incomplete", "the lineage tables were not compared after serving"
    if found["state"] == "absent":
        return "fail", "the store holds no lineage tables"

    def rows(kind: str) -> int:
        return sum(table["count"] for table in found[kind].values())

    if rows("lost") or rows("wrong"):
        tables = ", ".join(sorted({*found["lost"], *found["wrong"]}))
        return "fail", (
            f"against a fresh derivation, {rows('lost')} lineage rows are lost and {rows('wrong')} are wrong, "
            f"in {tables}"
        )
    if found["state"] != "settled" or found["behind"] or rows("pending"):
        return "incomplete", (
            f"the lineage tables were not all compared: {found['behind']} items wait for a derivation and "
            f"{rows('pending')} rows for a recheck"
        )
    excused = "".join(f", {count} excused for {kind}" for kind, count in sorted(found["excused"].items()))
    return "pass", f"{found['compared']} lineage items and their rows equal a fresh derivation{excused}"


def kept_rows_verdict(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> tuple[str, str]:
    """The rows that the store keeps of removed pages (`KEPT_COLUMNS`) are the same after the re-migration."""
    if before is None or after is None:
        return "incomplete", (
            "the rows kept of removed pages were not read both before the rollback and after the re-migration"
        )
    found, held = [], 0
    for table in KEPT_COLUMNS:
        earlier, later = ({json.dumps(row) for row in side.get(table) or ()} for side in (before, after))
        held += len(earlier)
        lost, added = len(earlier - later), len(later - earlier)
        if lost or added:
            found.append(f"{table}: {lost} rows lost or changed, {added} added or changed")
    if found:
        return "fail", "; ".join(found)
    return "pass", f"{held} rows kept of removed pages are unchanged"


def unit_aliases_verdict(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> tuple[str, str]:
    """Every unit alias from before the rollback is back, with its unit, after the re-migration.

    The re-migration names the rollback's `unit-aliases.jsonl` (`--aliases-from`), the recovery route that a
    person is told to use. An alias that only the re-migrated store holds is no loss. A copy without an alias
    proves nothing about them, and the reason says so.
    """
    if any(side is None or "store_unit_aliases" not in side for side in (before, after)):
        return "incomplete", "the unit aliases were not read both before the rollback and after the re-migration"
    # None is a store without the alias table, which holds no alias.
    earlier, later = ({tuple(row) for row in side["store_unit_aliases"] or ()} for side in (before, after))
    if lost := len(earlier - later):
        return "fail", f"{lost} unit aliases are lost or changed by the re-migration"
    if not earlier:
        return "pass", "no unit alias to restore"
    return "pass", f"{len(earlier)} unit aliases are restored from the rollback's export"


def remigrated_store_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """Every store table equals what it is derived or kept from, apart from explained differences.

    Which side each comparison reads: the files, for the derived rows and the rows that hold the files
    (`DERIVED_TABLES`, `FILE_TABLES`); a fresh derivation from the stored bytes, with the retired names
    copied from the store, for the lineage tables (`lineage_tables_verdict`); a snapshot taken before the
    rollback, for the rows kept of removed pages (`kept_rows_verdict`) and the unit aliases
    (`unit_aliases_verdict`). The stored relationships and unit ids have a row of their own
    (`relationships_verdict`). `UNCOMPARED` names the other tables.

    The explained-difference rule: a store-mode projection appends a managed relationships block to a
    page's file, and the store never holds that block, so every row derived from that file differs from
    the store. Such a difference is explained only when the page's stored body equals its file without
    the managed block. A graph edge of a stored relationship is explained only when the store alone
    holds it. With no class scope, the queued `page_scope_set` row of a page that inherits from a page
    with a block is explained too: the service derives it, and it is judged as a queued row. Every other
    difference fails, and so does a page with a block whose stored body is not
    its file without the managed block. The rule excuses every derived row of such a page, so the reason
    names how many rows it excused, on a pass too. The integrity check must also be ok.

    The migration queues each page whose scope row can depend on what it rebuilt, for the service to
    derive that row again. A queued page is work and no derived row, so the queue is judged apart. It
    must hold exactly the pages that the rebuilt tables call for. After the last serve it must hold none
    of them, and each one's stored scope set must equal a fresh resolution of the page. A page that
    cannot be resolved again makes the row incomplete. The reason names counts, never a path.

    A page that stays unresolved for a label that cannot be read, or because it is a part or a frame whose
    parent page is missing, is counted in the reason. Under every policy the stored sensitivity classes
    must all have been compared with the pages' bytes, else the row is incomplete.

    A policy with a class scope is the exception. File mode cannot load one, so the files give no scope row to
    compare with, and `page_scope_set` and `scope_set` are left out of the table diff. The migration itself
    derives the pages of stored relationships when it ends, so some rows can be there before serving. Such a row
    may be missing or stricter than its final value; one that places a page where a fresh resolution does not
    fails. After serving, the service's scope pass must have finished for the current epoch, and then
    every stored page's scope set must equal a fresh resolution, so a row the pass left out or got wrong
    fails on a page that the migration did not queue too.
    """
    checked = report.get("after_migrate")
    if checked is None:
        skipped = (report.get("options") or {}).get("table_diff") is False
        return "incomplete", "the whole-table diff was skipped" if skipped else "the whole-table diff did not finish"
    fields = (
        "differences", "block_page_bodies_differ", "integrity", "explained", "scope_rows_queued",
        "scope_rows_expected", "class_policy", "scope_rows_held", "compared_tables", "file_tables_wrong",
    )
    if missing := [field for field in fields if field not in checked]:
        return "incomplete", f"the whole-table diff lacks {', '.join(missing)}"
    excused = f"{sum(checked['explained'].values())} rows excused by the explained-difference rule"
    class_policy = checked["class_policy"]
    differences = [
        difference for difference in checked["differences"]
        if not (class_policy and difference["table"] in SCOPE_ROW_TABLES)
    ]
    found = []
    if differences:
        rows = sum(len(difference["keys"]) for difference in differences)
        found.append(f"{rows} unexplained rows in {len(differences)} tables")
    if wrong := checked["file_tables_wrong"]:
        rows = sum(len(paths) for paths in wrong.values())
        found.append(f"{rows} rows of {', '.join(sorted(wrong))} differ from the files")
    early = report.get("scope_rows_before_serving") if class_policy else None
    if early is not None and early["open"]:
        found.append(
            f"before serving, {len(early['open'])} scope rows place a page where a fresh resolution does not"
        )
    if checked["block_page_bodies_differ"]:
        found.append(
            f"{len(checked['block_page_bodies_differ'])} pages store a body other than their file "
            "without the managed block"
        )
    if checked["integrity"] != "ok":
        found.append("the integrity check failed")
    unexpected, unqueued = queue_mismatch(checked)
    if unexpected:
        found.append(f"{len(unexpected)} pages are queued that the rebuilt tables do not call for")
    if unqueued:
        found.append(f"{len(unqueued)} pages that need a new scope row are not queued")
    settled = report.get("scope_queue_after_serving")
    swept = report.get("scope_pass_after_serving") if class_policy else None
    if swept is not None and not swept["finished"]:
        found.append("the scope pass did not finish for the current epoch within the bound")
    if settled is not None and settled["left"]:
        found.append(f"after serving, {len(settled['left'])} pages still wait for a scope row")
    if settled is not None and settled["differs"]:
        found.append(
            f"after serving, {len(settled['differs'])} {'' if class_policy else 'queued '}pages hold a scope set "
            "other than a fresh resolution"
        )
    classes = settled["classes"] if settled is not None else {}
    if classes.get("missing_count"):
        found.append(f"after serving, {classes['missing_count']} items lack a sensitivity class that their bytes give")
    if classes.get("extra_count") and not classes["changes_waiting"]:
        found.append(f"after serving, {classes['extra_count']} items hold a sensitivity class that nothing gives them")
    others = (
        lineage_tables_verdict(report.get("lineage_after_serving")),
        kept_rows_verdict(report.get("kept_rows_before"), report.get("kept_rows_after")),
        unit_aliases_verdict(report.get("kept_rows_before"), report.get("kept_rows_after")),
    )
    found.extend(reason for verdict, reason in others if verdict == "fail")
    if found:
        return "fail", "; ".join([*found, excused])
    if not_compared := sorted(set(DERIVED_TABLES) - set(checked["compared_tables"])):
        return "incomplete", f"the whole-table diff did not compare {', '.join(not_compared)}"
    if class_policy and (early is None or early["unchecked"]):
        return "incomplete", "the scope rows held before serving were not all checked"
    if class_policy and (swept is None or settled is None):
        return "incomplete", "the scope rows were not checked after serving"
    if checked["scope_rows_queued"] and settled is None:
        return "incomplete", "the scope rows queued by the migration were not checked after serving"
    if settled is not None and settled["unchecked"]:
        return "incomplete", (
            f"{len(settled['unchecked'])} {'' if class_policy else 'queued '}pages could not be resolved again "
            "to check their scope sets"
        )
    if settled is not None and settled["unresolved"]:
        return "incomplete", (
            f"{len(settled['unresolved'])} pages stay withheld from a restricted caller, and no label explains it"
        )
    if class_policy and settled["queued_by_later_saves"]:
        return "incomplete", f"{settled['queued_by_later_saves']} pages were queued again and not compared"
    if settled is not None and (
        classes.get("state") != "settled" or classes["behind"] or classes["changes_waiting"]
    ):
        return "incomplete", "the stored sensitivity classes were not all compared with the pages' bytes"
    if waiting := [reason for verdict, reason in others if verdict == "incomplete"]:
        return "incomplete", "; ".join(waiting)
    kept = "; ".join(reason for _, reason in others)
    withheld = {
        "for a label that cannot be read": len(settled["withheld_by_label"]) if settled is not None else 0,
        "because their parent page is missing": len(settled["parent_missing"]) if settled is not None else 0,
    }
    if class_policy:
        return "pass", (
            f"{excused}; {early['compared']} pages held a scope row before serving, none of them too open; "
            f"the scope pass finished and all {settled['compared']} "
            "pages hold the scope set of a fresh resolution, "
            + ", ".join(f"{count} of them withheld {why}" for why, count in withheld.items())
            + f"; all {classes['compared']} items hold the sensitivity classes that their bytes give; {kept}"
        )
    named = "".join(f", {count} of them withheld {why}" for why, count in withheld.items() if count)
    held = "" if settled is None else f"; all {classes['compared']} items hold the classes that their bytes give"
    return "pass", (
        f"{excused}; {len(checked['scope_rows_queued'])} queued scope rows settled in service, "
        f"each as a fresh resolution gives it{named}{held}; {kept}"
    )


#: The fields of a `_RELATIONSHIPS_CHILD` snapshot that the comparison reads.
SNAPSHOT_FIELDS = ("relationships", "retired", "units", "orphans")


def relationships_verdict(report: Mapping[str, Any]) -> tuple[str, str]:
    """Re-migration keeps every live relationship id, endpoint, unit id and unresolved target.

    Each retired id stays stored retired or has its retire or supersede row in the rollback's
    `relationship-history.jsonl`, as the canonical store's contract has a rollback export it.
    """
    for label in ("before", "after"):
        side = report.get(f"relationships_{label}")
        if not isinstance(side, Mapping):
            return "incomplete", f"no snapshot of the stored relationships {label} the round trip"
        if missing := [field for field in SNAPSHOT_FIELDS if field not in side]:
            return "incomplete", f"the snapshot {label} the round trip lacks {', '.join(missing)}"
    before, after = report["relationships_before"], report["relationships_after"]
    if not before["relationships"]:
        return "incomplete", "the copy holds no live stored relationship"
    exported = report.get("relationship_retirements_exported")
    found = compare_relationships(before, after, exported=exported)
    # Without a readable export a retired id that is no longer stored is unjudged, not lost (D19: missing input).
    unjudged = found["retired_lost"] if exported is None else []
    if changed := [
        f"{len(found[key])} {key.replace('_', ' ')}" for key in RELATIONSHIP_CHANGES
        if found[key] and not (key == "retired_lost" and unjudged)
    ]:
        return "fail", ", ".join(changed)
    if unjudged:
        return "incomplete", (
            f"{len(unjudged)} retired relationships are no longer stored and the rollback left no readable "
            "relationship-history.jsonl to show their retire or supersede rows"
        )
    if not found["unresolved_targets"]:
        return "incomplete", "the copy holds no unresolved target"
    return "pass", (
        f"{found['relationships']} live and {found['retired_relationships']} retired relationships "
        f"and {found['unresolved_targets']} unresolved targets survived"
    )


#: D19's table: each task's criteria, in the summary's order.
ACCEPTANCE_CRITERIA: dict[str, tuple[tuple[str, Callable[[Mapping[str, Any]], tuple[str, str]]], ...]] = {
    "7.6": (("build", build_verdict), ("reads", reads_verdict), ("store recovery", store_recovery_verdict)),
    "5.7": (
        ("build", build_verdict),
        ("rollback", rollback_verdict),
        ("re-migrated store", remigrated_store_verdict),
        ("relationships", relationships_verdict),
    ),
}


class Acceptance(Rehearsal):
    """The acceptance run of tasks 7.6 and 5.7 on a copy of a vault in store mode."""

    def __init__(
        self,
        args: argparse.Namespace,
        rig: Rig,
        isolation: dict[str, Any],
        earlier: dict[str, Any] | None = None,
    ) -> None:
        self.args = args
        self.rig = rig
        self.layout = rig.layout
        self.steps: list[dict[str, Any]] = []
        self.read_cases: list[dict[str, Any]] = []
        self.recovery_page: dict[str, Any] | None = None
        self.fixture_anchor: str | None = None
        #: This run's own start-noise check; the report's list also holds those of the runs it resumes.
        self.noise_attempt: dict[str, Any] | None = None
        self.report: dict[str, Any] = {
            "isolation": isolation,
            "options": {
                "embeddings": bool(args.embeddings),
                "cpu_threads": args.cpu_threads,
                "embed_model": args.embed_model or "the product's default",
                "pages_read": args.pages,
                "trial_pairs": args.trial_pairs,
                "noise_only": args.noise_only,
                "recovery_bound_seconds": args.recovery_bound,
                "embed_bound_seconds": args.embed_bound,
                "plant_policy": args.plant_policy,
                "plant_relationships": args.plant_relationships,
                "table_diff": not args.no_table_diff,
                "release_candidate": args.release_candidate,
                "seed": args.seed,
                "file_watcher": not args.no_file_watcher,
            },
            "steps": self.steps,
        }
        self.report["reads_paired"] = earlier or {
            "trial_pairs": args.trial_pairs, "identity": None, "pairs": [], "unfinished": [],
        }
        if earlier:
            # In the report from its first write, so this run can lose none of them.
            self.judge_reads()

    async def warm(self, client: Any, service: tuple[Path, float] | None = None) -> dict[str, Any]:
        """Wait until recall answers and no lane reports itself warming, as each phase starts.

        A timed phase names its ``service`` by its log folder and its start, and also waits until that service
        logged the end of its warm-up. All waits of one start share one ``--warm-bound``.
        """
        deadline = time.monotonic() + self.args.warm_bound
        recall = await await_warm(client, self.args.warm_bound)
        lanes = await await_lanes_warm(client, [WarmCase()], deadline - time.monotonic())
        if lanes["still_warming"]:
            raise TimeoutError("Search lanes did not finish warming before the measurement")
        found = {"recall_seconds": recall, "lanes_seconds": lanes["seconds"], **lanes}
        if service is not None:
            found["warm_up_seconds"] = await await_warm_up_end(*service, deadline - time.monotonic())
        return found

    # -- The starting point ----------------------------------------------------------------------

    def install_stage(self) -> dict[str, Any]:
        """Copy the backup's state stage into the run's state root and make it the vault's state."""
        stage = _resolved(self.args.state_from)
        target = Path(self.report["isolation"]["interpreter"]["vault_state_dir"])
        if target.exists() and any(target.iterdir()):
            raise RuntimeError(f"the run's vault state directory is not empty: {target}")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        started = time.monotonic()
        # A copy, never a link or a move: the stage stays as restored, and the run writes only here.
        shutil.copytree(stage, target, symlinks=True, dirs_exist_ok=True)
        copied = time.monotonic() - started
        files = [path for path in target.rglob("*") if path.is_file()]
        adopted = self.rig.cli(
            "maintain",
            "--migrate-state",
            "--offline",
            "--adopt-state",
            "external",
            "--vault",
            str(self.layout.vault),
        )
        if adopted.returncode != 0:
            raise RuntimeError(f"the state adoption refused: {adopted.stderr[-800:]}")
        recorded = self.rig.child(_INSTALL_STATE_CHILD)
        return {
            "files": len(files),
            "bytes": sum(path.stat().st_size for path in files),
            "copy_seconds": round(copied, 1),
            **recorded,
        }

    async def adopt_store(self) -> dict[str, Any]:
        """Adopt the staged store under the run's coordinator by the first route that takes it.

        The supported routes come first: the owner's command line, then the door operation that
        the command line names in store mode. When both refuse, the run calls the product's own
        offline route, the one the command line runs in file mode, and the report says so.
        """
        found: dict[str, Any] = {}
        try:
            found["command_line"] = adopt_local(self.rig)
            found["route"] = "command line"
            return found
        except RuntimeError as refused:
            found["command_line"] = {"refused": str(refused)[-600:]}
        try:
            found["door"] = await self.door_adopt_local()
            found["route"] = "door"
            return found
        except RuntimeError as refused:
            found["door"] = {"refused": str(refused)[-600:]}
        # The door's served process leaves its writer lease to expire, and the offline route refuses
        # with the owner command line's code until then; wait as `loop._owner_cli` does.
        term = float(self.rig.env.get("EVERMATTER_WRITER_LEASE_TTL") or loop._LEASE_TTL)
        deadline = time.monotonic() + term * 3 + 10
        waits = 0
        found["route"] = "offline route, called directly"
        while True:
            try:
                found["offline_route"] = self.rig.child(
                    _ADOPT_LOCAL_CHILD,
                    {"why": "adopt a vault copy's store under a new coordinator"},
                    self.args.long_step_seconds,
                    operator=True,
                )
                break
            except RuntimeError as refused:
                if "COLLECTION_STORE_SERVICE_ACTIVE" not in str(refused) or time.monotonic() > deadline:
                    raise
                waits += 1
                time.sleep(1.0)
        found["lease_waits"] = waits
        return found

    async def door_adopt_local(self) -> dict[str, Any]:
        """`maintenance.adopt_local` through the door: its preview, then its plan applied."""
        operation = "maintenance.adopt_local"
        async with Served(self.rig, "adopt-local") as served:
            client = served.client
            preview = await call(client, "inspect_memory", {"operation": operation, "arguments": {}})
            plan_id = find_key(preview, "plan_id")
            if refusal_code(preview) or plan_id is None:
                raise RuntimeError(f"the adoption preview refused: {slim_answer(preview)}")
            applied = await self.door(
                client,
                "adopt-local",
                operation,
                {"apply": True, "plan_id": plan_id, "why": "adopt a vault copy's store under a new coordinator"},
            )
            if refusal_code(applied):
                raise RuntimeError(f"the adoption refused: {slim_answer(applied)}")
            stop = await served.stop()
        return {"status": find_key(applied, "status"), "stop": stop}

    # -- Relationships (task 5.7) ----------------------------------------------------------------

    async def door(self, client: Any, key: str, operation: str, arguments: dict[str, Any]) -> Any:
        """One `manage_memory` write through the door, repeated under its key while it asks."""
        op = {
            "tool": "manage_memory",
            "key": f"acceptance-{key}",
            "arguments": {"detail": "full", "operation": operation, "arguments": arguments},
        }
        return (await call_write(client, op))[0]

    async def plant_relationships(self) -> dict[str, Any]:
        """Store relationships through the door: one to a kept page, one whose target is replaced.

        Governed writes keep targets resolved: the store follows a trashed page into the trash,
        removing a linked unit retires its relationships, and the door refuses a new identity at
        a page's path. A page replaced at its path by one of another identity leaves a relationship
        to the old page unresolved, as the product's audit reports it, so the run makes that one
        as `test_vault_store_migration` does, through the file and the owner's reconcile.
        """
        fixture = self.rig.child(_FIXTURE_CHILD)
        # Created in this order: the gone page links to the kept page in prose.
        ids = {name: str(uuid.uuid4()) for name in ("kept", "gone", "source")}
        pages = {name: f"{fixture['folder']}/Acceptance {name}.md" for name in ids}
        outcome: dict[str, Any] = {"pages": pages}

        def content(name: str, identity: str) -> str:
            text = (
                f"---\ntitle: Acceptance {name}\ntype: {fixture['type']}\nstatus: {fixture['status']}\n"
                f"exomem_id: {identity}\n---\n\n# Acceptance {name}\n\n"
                f"## Observations\n\n- [{fixture['category']}] The {name} page keeps "
                "its retries bounded.\n"
            )
            # The gone page links in prose, so a later write to it asks for no reason why it
            # stands alone; the other two get their links as stored relationships.
            return text + "\nIt follows [[Acceptance kept]].\n" if name == "gone" else text

        async with Served(self.rig, "plant-relationships") as served:
            await self.warm(served.client)
            for name, path in pages.items():
                arguments: dict[str, Any] = {"path": path, "content": content(name, ids[name])}
                if name != "gone":
                    arguments["relation_disposition"] = "reviewed_none"
                    arguments["relation_review_reason"] = "The acceptance run links it by observation next."
                made = await self.door(served.client, f"create-{name}", "files.create", arguments)
                if not is_committed(made):
                    raise RuntimeError(f"creating {name} refused: {refusal_message(made) or made}")
            for target in ("kept", "gone"):
                op = {
                    "tool": "add_observation",
                    "key": f"acceptance-observe-{target}",
                    "arguments": {
                        "note": pages["source"],
                        "category": fixture["category"],
                        "text": f"This finding links to the {target} page.",
                        "links": [
                            {"relation": fixture["relation"], "page": f"exomem://memory/{ids[target]}"}
                        ],
                    },
                }
                observed, _ = await call_write(served.client, op)
                # The public tool answers compactly: a saved observation names its unit. An unknown
                # tool answers in text, which carries no error code, so a refusal code is not enough.
                if refusal_code(observed) or not isinstance(observed, dict) or not observed.get("unit_ref"):
                    raise RuntimeError(
                        f"the observation to {target} refused: {refusal_message(observed) or observed}"
                    )
            outcome["stop"] = await served.stop()
        # The door refuses a write that changes a page's identity (`STABLE_ID_BYPASS`), so the
        # target is replaced as an owner's editor would: in the file, then settled by the reconcile.
        gone = self.layout.vault / pages["gone"]
        gone.write_bytes(gone.read_bytes().replace(ids["gone"].encode(), str(uuid.uuid4()).encode()))
        async with Served(self.rig, "plant-reconcile") as served:
            await self.warm(served.client)
            outcome["target_replaced"] = await self.door_reconcile(served.client)
            outcome["reconcile_stop"] = await served.stop()
        return outcome

    def fixture_page(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Give each ordinary save and the governed recovery the same page shape."""
        identity = str(uuid.uuid4())
        fixture = self.rig.child(_FIXTURE_CHILD)
        title = f"Acceptance recovery {identity[:8]}"
        path = f"{fixture['folder']}/{title}.md"
        text = (
            f"---\ntitle: {title}\ntype: {fixture['type']}\nstatus: {fixture['status']}\nexomem_id: {identity}\n---\n\n"
            f"# {title}\n\n## Observations\n\n"
            f"- [{fixture['category']}] A trashed page comes back whole when it is recovered.\n"
            f"- [{fixture['category']}] A restricted page stays out of external answers.\n"
        )
        arguments = {"path": path}
        if self.fixture_anchor:
            # A stand-alone review can expire while the page is in the trash. Keep a real link across recovery.
            text += f"\nThis example follows [[{self.fixture_anchor}]].\n"
        else:
            arguments.update(
                relation_disposition="reviewed_none",
                relation_review_reason="The recovery fixtures will link to this example.",
            )
        arguments["content"] = text
        return {"path": path, "query": title, "bytes": len(text.encode()), "id": identity}, arguments

    async def plant_recovery_page(self) -> dict[str, Any]:
        anchor, arguments = self.fixture_page()
        async with Served(self.rig, "plant-recovery-page") as served:
            await self.warm(served.client)
            saved = await self.door(served.client, "create-anchor", "files.create", arguments)
            if not is_committed(saved):
                raise RuntimeError(f"creating the recovery link target refused: {refusal_message(saved) or saved}")
            self.fixture_anchor = anchor["query"]
            page, arguments = self.fixture_page()
            made = await self.door(served.client, "create-recovery-page", "files.create", arguments)
            await served.stop()
        if not is_committed(made):
            raise RuntimeError(f"creating the recovery page refused: {refusal_message(made) or made}")
        return page

    def vectors_now(self) -> dict[str, Any]:
        return self.rig.child(_VECTORS_CHILD, timeout=300)

    async def measured_write(
        self, client: Any, page: dict[str, Any], key: str, operation: str, arguments: dict[str, Any],
        sample: dict[str, Any], marker: dict[str, Any] | None = None,
    ) -> Any:
        """Observe one write's commit, its vector stamp and when recall serves its page.

        One path for an ordinary save and for a recovery (``marker``), with the same polling and the
        same rule for the reply: recall is asked only after the reply, and for a recovery only after its
        lifecycle guard left. ``served_interval`` runs from the commit until a page read and a complete
        search give the page; ``vector_interval`` is read from the sidecar, without the service.

        An answer that is not complete has not given the page, so recall is asked again and the wait is part of
        ``served_interval``. ``not_complete`` counts those answers, and ``to_the_bound`` says that the page was not
        given within the bound after one of them.
        """
        from evermatter.embedding_index import StoreRecord
        from evermatter.vault_store import vectors

        paths, prepared = await asyncio.to_thread(self.rig.child, _PROBE_PATHS, page.get("id") if marker else None)
        bound = self.args.recovery_bound
        with contextlib.ExitStack() as stack:
            store, side = [
                stack.enter_context(contextlib.closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)))
                for path in paths
            ]
            probe = DrainProbe(store, side, page["path"], 0, time.monotonic(), prepared)
            deadline = time.monotonic() + bound
            while True:
                probe.head = probe.audit_head()
                cursor = vectors.current_cursor(StoreRecord(side))
                if cursor and cursor[1] == probe.head:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("no caught-up vector cursor before the measured write")
                await asyncio.sleep(POLL_SECONDS)
            if store.execute("SELECT 1 FROM store_pages WHERE path = ?", (probe.page,)).fetchone():
                raise RuntimeError("the measured page already exists")
            started = probe.absent = time.monotonic()
            deadline = started + bound
            unavailable = 0.0
            sample["not_complete"] = 0

            async def submit():
                answer = await self.door(client, key, operation, arguments)
                sample["request_seconds"] = time.monotonic() - started
                return answer

            task = asyncio.create_task(submit())
            try:
                while time.monotonic() < deadline:
                    await asyncio.sleep(OBSERVATION_SECONDS)
                    if time.monotonic() >= deadline or (task.done() and refusal_code(task.result())):
                        break
                    proven = probe.poll(sample)
                    if probe.commit and "served_interval" not in sample:
                        observed = time.monotonic()
                        if marker is not None and guard_present(self.layout.vault, marker):
                            unavailable = observed
                            continue
                        if not task.done():
                            continue
                        state = await self.serves(client, page)
                        refusals = {state["read_code"], state["search_code"]} - {None}
                        sample["not_complete"] += not_complete(state)
                        if state["read"] and state["search"]:
                            if time.monotonic() <= deadline:
                                sample["served_interval"] = elapsed_bounds(probe.commit, unavailable, time.monotonic())
                        elif state["read_code"] != "NOT_FOUND" and refusals - {RETRY_THE_READ}:
                            raise ValueError("a refused read or search could not prove the page served")
                        else:
                            # Not given yet, also when a partial search holds a hit: the interval ends at
                            # the first read and complete search that both give the page.
                            unavailable = observed
                            # The loop's own observation pause makes up the rest.
                            await asyncio.sleep(SERVED_POLL_SECONDS - OBSERVATION_SECONDS)
                    if proven and "served_interval" in sample:
                        break
                sample["to_the_bound"] = sample["not_complete"] > 0 and "served_interval" not in sample
            except (OSError, sqlite3.Error, ValueError, KeyError) as error:
                sample["observation_error"] = str(error)
            finally:
                answer = await task
            if probe.commit:
                sample["commit_interval"] = [t - started for t in probe.commit]
                sample["unavailable_for"] = max(0.0, unavailable - probe.commit[1])
            if probe.seq is None or probe.audit_head() != probe.seq:
                sample["observation_error"] = "missing target commit or concurrent store changes"
            if "observation_error" in sample or "request_seconds" not in sample:
                sample.pop("vector_interval", None)
                sample.pop("served_interval", None)
            return answer

    def wait_vectors(self, bound: float) -> dict[str, Any]:
        """Poll the vector drain beside a running service until it has caught up, within ``bound``."""
        started = time.monotonic()
        samples = []
        while True:
            now = self.vectors_now()
            elapsed = time.monotonic() - started
            samples.append({"seconds": elapsed, "stamps": now["stamps"], "owed": now["owed"]})
            if now["caught_up"] or elapsed > bound:
                return {
                    "caught_up": now["caught_up"] and elapsed <= bound,
                    "seconds": elapsed,
                    "embeddable_pages": now["embeddable_pages"],
                    "stamps_at_start": samples[0]["stamps"],
                    "stamps": now["stamps"],
                    "owed": now["owed"],
                    "samples": samples[-200:],
                }
            time.sleep(30.0)

    def wait_scope_pass(self, bound: float, until: str = "finished") -> dict[str, Any]:
        """Poll beside a running service until `_SCOPE_PASS_CHILD` says ``until``, within ``bound``."""
        started = time.monotonic()
        while True:
            state = self.rig.child(_SCOPE_PASS_CHILD, None, bound)
            elapsed = time.monotonic() - started
            if state[until] or elapsed >= bound:
                return {**state, "seconds": round(elapsed, 1)}
            time.sleep(SCOPE_PASS_POLL_SECONDS)

    async def finish_scope_pass(self, label: str, until: str = "finished") -> dict[str, Any]:
        """Serve store mode until its scope pass has finished for the current epoch, or with ``until`` as
        "settled" until no derivation is owed, within the long-step bound."""
        async with Served(self.rig, label) as served:
            await self.warm(served.client)
            waited = await asyncio.to_thread(self.wait_scope_pass, self.args.long_step_seconds, until)
            waited["stop"] = await served.stop()
        return waited

    async def catch_up_vectors(self, label: str) -> dict[str, Any]:
        """Serve store mode until its vector drain has embedded every page; measure what it cost.

        The cost runs from the served start: the drain embeds while the warm-up waits on its
        vector lane, so the poll after the warm-up sees only the last stamps land.
        """
        before = await asyncio.to_thread(self.vectors_now)
        async with Served(self.rig, label) as served:
            started = time.monotonic()
            warm = await self.warm(served.client)
            caught = await asyncio.to_thread(self.wait_vectors, self.args.embed_bound)
            caught["served_seconds"] = round(time.monotonic() - started, 1)
            caught["peak_rss_mb"] = served.peak_rss_mb()
            caught["warm_seconds"] = warm
            caught["stop"] = await served.stop()
        caught["stamps_before_serving"] = before["stamps"]
        caught["pages_per_second"] = None
        if before["stamps"] is not None and caught["stamps"] is not None and caught["served_seconds"]:
            delta = caught["stamps"] - before["stamps"]
            caught["pages_per_second"] = round(delta / caught["served_seconds"], 2)
        return caught

    def vector_paths(self, rig: Rig) -> dict[str, Any]:
        return rig.child(_VECTOR_PATHS_CHILD, timeout=self.args.long_step_seconds)

    async def embed_outside_store(self, label: str) -> dict[str, Any]:
        """Give the store-mode copy the vectors of its files outside the store, as the product makes them.

        The drain embeds only the pages that the store owns; the recall job embeds the rest. This is one
        served start with that job on, ended when the job reports `current` and the drain has caught up.
        """
        answer = self.layout.work / f"{label}-job.json"
        answer.unlink(missing_ok=True)
        before = await asyncio.to_thread(self.vector_paths, self.rig)
        env = {name: value for name, value in self.rig.env.items() if name != REEMBED_ENV}
        program = ("-c", _SERVE_KEEPING_THE_JOB, str(answer))
        async with Served(self.rig, label, env=env, program=program) as served:
            started = time.monotonic()
            await self.warm(served.client)
            while True:
                job = json.loads(answer.read_text(encoding="utf-8")) if answer.is_file() else None
                if job and job["ended"] != "current":
                    raise RuntimeError(f"the recall job ended {job['ended']}, not current")
                # The job's report first: asking the drain costs a process, beside an encoding job.
                if job and (await asyncio.to_thread(self.vectors_now))["caught_up"]:
                    break
                if not served.alive():
                    raise RuntimeError("the served process left before the recall job was done")
                if time.monotonic() - started > self.args.embed_bound:
                    late = "the vector drain did not catch up" if job else "the recall job did not end"
                    raise RuntimeError(f"{late} within --embed-bound")
                await asyncio.sleep(JOB_POLL_SECONDS)
            seconds = round(time.monotonic() - started, 1)
            stop = await served.stop()
        after = await asyncio.to_thread(self.vector_paths, self.rig)
        if second := sorted({*after["sidecars"]} - {*before["sidecars"], before["serving"]}):
            raise RuntimeError(f"the recall job built a second vector sidecar: {', '.join(second)}")
        return {
            "job": job,
            "files_encoded": len(encoded_by_job(before, after)),
            "sidecars_before": before["sidecars"],
            "sidecars_after": after["sidecars"],
            "seconds": seconds,
            "stop": stop,
        }

    # -- Reads (task 7.6) ------------------------------------------------------------------------

    async def read_start(
        self, rig: Rig, label: str, pages: Sequence[dict[str, Any]], repeats: int
    ) -> dict[str, Any]:
        """One cold start of one copy: each page searched for and read after the warm-up, then repeated.

        One instrument for both modes: the client's own clock around each call through the stdio
        door. Pass 0 is the first request of each page; passes 1 to `repeats` are the later ones.
        """
        load = [round(value, 2) for value in os.getloadavg()]
        async with Served(rig, label) as served:
            client = served.client
            warm = await self.warm(client, (rig.layout.logs, served.started_at))
            calls = []
            for repeat in range(repeats + 1):
                for case in pages:
                    for tool, arguments in (
                        ("search_memory", search_arguments(case, 10)),
                        ("read_page", {"page": case["path"]}),
                    ):
                        started = time.perf_counter()
                        data = await call(client, tool, arguments)
                        ms = (time.perf_counter() - started) * 1000
                        found = search_finds(data, case) if tool == "search_memory" else None
                        usable = found if tool == "search_memory" else read_returns(data, case)
                        calls.append(
                            {
                                "repeat": repeat,
                                "tool": tool,
                                "path": case["path"],
                                "ms": ms,
                                "code": refusal_code(data),
                                "found": found,
                                "usable": usable,
                            }
                        )
            stop = await served.stop()
        return {
            "load_average": load,
            "start_seconds": served.start_seconds,
            "warm": warm,
            "calls": calls,
            "stop": stop,
        }

    def reads_identity(self) -> dict[str, Any]:
        """What two runs must share for their pairs to belong to one sequence."""
        args = self.args
        build = (self.report["isolation"].get("interpreter") or {}).get("build") or {}
        return {
            "pages": [{key: case[key] for key in ("path", "query", "bytes")} for case in self.read_cases],
            "seed": args.seed,
            "snapshot": self.report.get("snapshot"),
            "build_version": build.get("version"),
            "build_files": build.get("files_sha256"),
            "embed_model": args.embed_model,
            "cpu_threads": args.cpu_threads,
            "file_watcher": not args.no_file_watcher,
            "trial_pairs": args.trial_pairs,
            "timing_rule": TIMING_RULE,
        }

    def same_sequence(self) -> None:
        """Refuse to add pairs to a sequence that measured something else."""
        record, identity = self.report["reads_paired"], self.reads_identity()
        earlier = record.get("identity")
        if earlier is not None and (differs := [key for key in identity if identity[key] != earlier.get(key)]):
            raise RuntimeError(f"--resume-from measured something else; these differ: {', '.join(differs)}")
        record.update(identity=identity, trial_pairs=self.args.trial_pairs)

    def judge_reads(self) -> None:
        """The read rule on the pairs so far, so that every written report holds its own verdict."""
        record = self.report["reads_paired"]
        cut_short = cut_short_pairs(record)
        judged = compare_reads(
            pair_values(record["pairs"]), record["trial_pairs"], record.get("failed_starts") or (), cut_short
        )
        record["target_pairs"], record["first_look"] = judged["owed"], judged["first_look"]
        self.report["reads_compared"] = judged["cells"]
        self.report["reads_slower_pages"], self.report["reads_stalls"] = judged["slower_pages"], judged["stalls"]
        self.report["reads_slower_means"], self.report["reads_calls"] = judged["slower_means"], judged["calls"]
        for mode in MODES:
            self.report[f"reads_{mode}"] = mode_reads(record["pairs"], mode, cut_short)

    def save_reads(self) -> None:
        self.judge_reads()
        try:
            write_report(self.layout.out, {**self.report, "partial": "the run had not finished"})
        except OSError as error:  # the next start writes it again
            print(f"report not saved during the read pairs: {error}", flush=True)

    async def file_copy(self) -> Acceptance:
        """A second copy of this snapshot in file mode, with its own vault, state and coordinator.

        It is prepared as the first copy was (the product's state stage, its install and the
        adoption of the store), rolled back to files, and given the first copy's vectors, which the
        file-mode index then completes. The caller closes its rig.
        """
        args, layout = self.args, self.layout
        root = layout.scratch / "file-copy"
        stage, vault = root / "stage", root / "vault"
        root.mkdir(mode=0o700)
        staged = self.rig.child(_STAGE_CHILD, {"stage": str(stage)}, args.long_step_seconds)
        if staged["findings"]:
            raise RuntimeError(f"the state stage of the first copy is incomplete: {staged['findings'][:5]}")
        shutil.copytree(layout.vault, vault, symlinks=True)
        refuse_outward_links(vault)
        own = Layout(vault=vault, scratch=root / "run", out=root / "out")
        first_state = Path(self.report["isolation"]["interpreter"]["vault_state_dir"])
        settings = Settings(free_port(), secrets.token_hex(16), secrets.token_hex(16))
        vectors = Vectors(_resolved(args.model_cache), args.cpu_threads, args.embed_model)
        # The first copy and its state are paths this copy must never touch.
        never = [*map(Path, args.never), layout.vault, first_state]
        isolation = preflight(own, never, settings, python=self.rig.python, vectors=vectors)
        rig = Rig(
            own, settings, python=self.rig.python, file_watcher=not args.no_file_watcher, vectors=vectors
        )
        copy = Acceptance(argparse.Namespace(**{**vars(args), "state_from": stage}), rig, isolation)
        try:
            rig.start_coordinator()
            installed = copy.install_stage()
            shutil.rmtree(stage)
            adopted = await copy.adopt_store()
            rolled = copy.rollback()
            if rolled["files_differing"]:
                raise RuntimeError(f"{len(rolled['files_differing'])} files differ from their stored pages")
            copy_vectors(self.rig, rig)
            indexed = rig.cli_json("index", "index", "--vault", str(vault), timeout=args.embed_bound)
        except BaseException:
            rig.close()
            raise
        copy.report["prepared"] = {
            "install": installed,
            "adoption_route": adopted["route"],
            "rollback": {key: value for key, value in rolled.items() if key != "files_differing"},
            "indexed": indexed,
        }
        return copy

    def require_complete_vectors(self, files: Rig, into: dict[str, Any]) -> None:
        """Record both copies' vector state ``into`` the report; refuse when either lacks vectors."""
        found = into["vectors"] = {
            "store": self.vectors_now(),
            "file": files.cli_json(
                "index --dry-run", "index", "--vault", str(files.layout.vault), "--dry-run",
                timeout=self.args.long_step_seconds,
            ),
        }
        held = {"store": self.vector_paths(self.rig), "file": self.vector_paths(files)}
        found["paths_with_vectors"] = {
            mode: {kind: len(held[mode][kind]) for kind in ("chunks", "units")} for mode in MODES
        }
        if why := incomplete_vectors(found["store"], found["file"], held):
            raise RuntimeError(f"the read pairs need complete vectors in both copies: {'; '.join(why)}")

    async def check_start_noise(self, files: Rig) -> None:
        """Before the first pair: `NOISE_STARTS` cold starts of the file copy, each measured as a pair's file
        side. File mode alone, so the check can say nothing about the comparison. Every start reads the pages
        in one order, so page order adds nothing to the spread, as it adds nothing within a pair.

        None of them enters the pairs or the failed starts. The report keeps each check, passed or not.
        """
        record, starts = self.report["reads_paired"], []
        attempts = record.setdefault("noise_attempts", [])
        for number in range(1, NOISE_STARTS + 1):
            try:
                starts.append(await self.read_start(files, f"noise-{number:02d}-file", self.read_cases, LATER_ROUNDS))
            except Exception as error:
                self.noise_attempt = {"failed": f"start {number} ({type(error).__name__}): {str(error)[:500]}"}
                attempts.append(self.noise_attempt)
                self.save_reads()
                raise
        self.noise_attempt = start_noise(starts)
        attempts.append(self.noise_attempt)
        self.save_reads()
        print(f"start noise {noise_text(self.noise_attempt)}", flush=True)
        if self.noise_attempt["above"]:
            raise RuntimeError(
                f"the start noise is {noise_text(self.noise_attempt)}. No pair started; "
                "find the load and start again"
            )

    async def paired_reads(self) -> None:
        """Task 7.6's reads: two copies of this snapshot, served in alternating pairs of cold starts."""
        if not self.args.embeddings:
            raise RuntimeError("the read rule compares two copies with complete vectors: add --embeddings")
        record = self.report["reads_paired"]
        # Pages written since the drain last caught up, such as planted ones, are embedded now.
        caught = await self.catch_up_vectors("pairs-store-vectors")
        if not caught["caught_up"]:
            raise RuntimeError("the vector drain did not catch up within --embed-bound")
        preparation = record["preparation"] = {
            "store_catch_up": {key: value for key, value in caught.items() if key != "samples"}
        }
        if not self.args.noise_only and len(record["pairs"]) >= pairs_owed(record):
            return  # the earlier run finished its pairs
        files = await self.file_copy()
        try:
            rigs = {"store": self.rig, "file": files.rig}
            preparation["file_copy"] = files.report["prepared"]
            # One uncounted start of each copy, so that neither builds anything inside a pair.
            for mode, rig in rigs.items():
                preparation[f"{mode}_settle"] = await noted_start(
                    record, self.save_reads, None, mode, self.read_start(rig, f"settle-{mode}", self.read_cases, 0)
                )
            self.require_complete_vectors(files.rig, preparation)
            first_state, second_state = (
                Path(run.report["isolation"]["interpreter"]["vault_state_dir"]) for run in (self, files)
            )
            record["disk_bytes"] = {
                "first_vault": vault_stats(self.layout.vault)["bytes"],
                "first_state": vault_stats(first_state)["bytes"],
                "second_vault": vault_stats(files.layout.vault)["bytes"],
                "second_state": vault_stats(second_state)["bytes"],
                "second_total": vault_stats(files.layout.vault.parent)["bytes"],
            }

            # A resume that already has pairs keeps the check of the run that started them.
            if self.args.noise_only or not record["pairs"]:
                await self.check_start_noise(files.rig)
                if self.args.noise_only:
                    return

            async def serve(mode: str, number: int, pages: list[dict[str, Any]], repeats: int) -> dict[str, Any]:
                return await self.read_start(rigs[mode], f"pair-{number:02d}-{mode}", pages, repeats)

            await run_pairs(record, self.read_cases, serve, self.save_reads)
        finally:
            files.rig.close()

    # -- The governed recovery window (task 7.6) -------------------------------------------------

    async def serves(self, client: Any, page: dict[str, Any]) -> dict[str, Any]:
        """Whether recall serves the page: a page read gives it back and a search finds it."""
        read = await call(client, "read_page", {"page": page["path"]})
        search = await call(client, "search_memory", search_arguments(page, 20))
        return {
            "read": read_returns(read, page),
            "read_code": refusal_code(read),
            "search": search_finds(search, page),
            "search_code": refusal_code(search),
            "hit": has_hit(search, page),
            "search_ready": search_ready(search),
        }

    async def recovery_baseline(self, client: Any, page: dict[str, Any], *, trashed: bool) -> dict[str, Any]:
        """Wait for a complete search before timing. A partial hit after deletion already disproves absence.

        `store_recovery_verdict` judges the wait: ``unanswered_interval`` runs from here to the last answer that was
        not complete and to the first one that was, ``not_complete`` counts the former, and ``to_the_bound`` says
        that none was complete within ``--warm-bound``.
        """
        started = time.monotonic()
        waited, unanswered = (0.0, 0.0), 0
        while True:
            state = await self.serves(client, page)
            elapsed = time.monotonic() - started
            waiting = not_complete(state)
            unanswered += waiting
            if waiting:
                waited = (elapsed, elapsed)
            elif waited[1]:
                waited = (waited[0], elapsed)
            to_the_bound = waiting and elapsed >= self.args.warm_bound
            if not waiting or to_the_bound or (trashed and (state["read"] or state["hit"])):
                return {**state, "unanswered_interval": waited, "not_complete": unanswered, "to_the_bound": to_the_bound}
            await asyncio.sleep(POLL_SECONDS)

    async def job(self, client: Any, door: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """A maintenance job through the door: start it, then read it until it ends."""
        handle = await call_for(
            client, door, {"operation": "maintenance.reconcile", "arguments": arguments}, REQUEST_TIMEOUT
        )
        run_id = handle.get("run_id") if isinstance(handle, dict) else None
        if run_id is None:
            return {"handle": handle}
        deadline = time.monotonic() + RECONCILE_SECONDS
        while True:
            status = await call_for(
                client,
                "inspect_memory",
                {"operation": "maintenance.job", "arguments": {"run_id": run_id}},
                REQUEST_TIMEOUT,
            )
            state = status.get("state") if isinstance(status, dict) else None
            if state not in (None, "running") or time.monotonic() > deadline:
                return status if isinstance(status, dict) else {"status": status}
            await asyncio.sleep(2.0)

    async def door_reconcile(self, client: Any) -> dict[str, Any]:
        """The owner's reconcile through the door: the preview job, then its plan applied as a job."""
        started = time.monotonic()
        preview = await self.job(client, "inspect_memory", {"dry_run": True})
        plan_id = ((preview.get("receipt") or {}).get("result") or {}).get("plan_id")
        if plan_id is None:
            return {"applied": False, "preview": slim_answer(preview)}
        applied = await self.job(
            client,
            "manage_memory",
            {"dry_run": False, "plan_id": plan_id, "why": "settle a recovered page on a vault copy"},
        )
        return {
            "applied": applied.get("state") == "completed",
            "state": applied.get("state"),
            "seconds": round(time.monotonic() - started, 1),
            "error": applied.get("error"),
        }

    def trashed_at(self, path: str) -> str | None:
        """The newest trash entry of ``path``, read from the trash sidecars that `files.recover`
        itself reads. Only a file-mode delete answers without the path, and there the trash is
        files; the door serves no trash listing to look it up by."""
        newest = None
        for meta in sorted((managed_root(self.layout.vault) / "_trash").glob("*/*.meta.json")):
            with contextlib.suppress(OSError, ValueError):
                if json.loads(meta.read_text(encoding="utf-8")).get("original_path") == path:
                    newest = meta  # sorted by day folder, then by the time that prefixes the name
        if newest is None:
            return None
        return newest.relative_to(self.layout.vault).as_posix().removesuffix(".meta.json")

    async def recovery_window(self, label: str, store_mode: bool) -> dict[str, Any]:
        """Trash the restricted page through the door, recover it, and time until recall serves it.

        A deletion still pending after the trash is settled first with the owner's reconcile. The
        window ends when a page read gives the page back, a search finds it and no lifecycle
        marker is left pending or staged. In store mode the run compares the post-commit window
        with that of independent ordinary writes, measured the same way. A page that is not
        back within the bound gets the owner's reconcile through the door, timed on its own.
        """
        page = self.recovery_page
        assert page is not None
        vault = self.layout.vault
        found: dict[str, Any] = {"page_bytes": page["bytes"]}
        async with Served(self.rig, label) as served:
            client = served.client
            found["warm"] = await self.warm(client, (self.layout.logs, served.started_at))
            found["before"] = await self.recovery_baseline(client, page, trashed=False)
            trash = await self.door(
                client,
                f"{label}-trash",
                "files.delete",
                {"path": page["path"], "confirm": True, "force_orphan": True},
            )
            found["trash"] = {
                "code": refusal_code(trash),
                "message": refusal_message(trash),
                "warnings": (trash or {}).get("warnings") if isinstance(trash, dict) else None,
            }
            # A compact delete answer, as file mode gives for a governed page, names no trash path;
            # the trash sidecar does.
            trash_path = find_key(trash, "trash_path")
            if trash_path is None and refusal_code(trash) is None:
                trash_path = self.trashed_at(page["path"])
            found["trash"]["trash_path"] = trash_path
            if refusal_code(trash) or not trash_path:
                found["trash"]["answer"] = slim_answer(trash)
                found["not_opened"] = (
                    f"the trash was refused ({refusal_code(trash)})" if refusal_code(trash)
                    else "the trash named no trash path"
                )
                found["stop"] = await served.stop()
                return found
            found["after_trash"] = await self.recovery_baseline(client, page, trashed=True)
            found["markers_after_trash"] = tombstone_states(vault, page["path"])
            if any(state.endswith(":pending") for state in found["markers_after_trash"]):
                # Both windows start at a settled deletion, as for a page trashed some time ago.
                found["settle"] = await self.door_reconcile(client)
                found["markers_after_settle"] = tombstone_states(vault, page["path"])
            marker = deletion_marker(vault, page["path"], trash_path)
            before, after = found["before"], found["after_trash"]
            # No window opens without a settled governed deletion of a page that was served before it.
            not_opened = (
                "the trash left no committed deletion marker" if not marker
                else "the page was still served after the trash" if after["read"] or after["hit"]
                else "the page was not served before the trash" if not (before["read"] and before["search"])
                else "the read after the trash did not answer NOT_FOUND" if after["read_code"] != "NOT_FOUND"
                else "the search after the trash was incomplete" if not after["search_ready"]
                else None
            )
            if not_opened:
                found["not_opened"] = not_opened
                found["stop"] = await served.stop()
                return found
            measured = found["measured_from_commit"] = store_mode and self.args.embeddings
            found["matched_fixture"] = self.report["restriction"].get("fixture", False)
            if measured and found["matched_fixture"]:
                controls = found["ordinary_saves"] = []
                for i in range(CONTROL_SAVES):
                    control, arguments = self.fixture_page()
                    sample: dict[str, Any] = {"page_bytes": control["bytes"]}
                    controls.append(sample)
                    answer = await self.measured_write(
                        client, control, f"{label}-ordinary-{i}", "files.create", arguments, sample,
                    )
                    if not is_committed(answer):
                        sample["code"] = refusal_code(answer)
                        sample.pop("vector_interval", None)
                        sample.pop("served_interval", None)
                    if "served_interval" not in sample:
                        break  # the next save starts only after this one is served
            started = time.monotonic()
            recover = (f"{label}-recover", "files.recover", {"trash_path": trash_path})
            served_after = None
            if measured:
                recovered = await self.measured_write(client, page, *recover, found, marker)
                if "served_interval" in found:
                    served_after = found["served_interval"][1]
            else:
                recovered = await self.door(client, *recover)
                found["request_seconds"] = time.monotonic() - started
                found["not_complete"] = 0
                while time.monotonic() - started < self.args.recovery_bound:
                    if not guard_present(vault, marker):
                        state = await self.serves(client, page)
                        found["not_complete"] += not_complete(state)
                        if state["read"] and state["search"]:
                            elapsed = time.monotonic() - started
                            if elapsed <= self.args.recovery_bound:
                                served_after = elapsed
                            break
                    await asyncio.sleep(POLL_SECONDS)
                found["to_the_bound"] = found["not_complete"] > 0 and served_after is None
            found["recover"] = {
                "seconds": found["request_seconds"],
                "code": refusal_code(recovered),
                "message": refusal_message(recovered),
                "warnings": (recovered or {}).get("warnings") if isinstance(recovered, dict) else None,
            }
            found["served_after_seconds"] = served_after
            found["markers_at_bound"] = tombstone_states(vault, page["path"])
            if served_after is None:
                found["reconcile"] = await self.door_reconcile(client)
                found["after_reconcile"] = await self.serves(client, page)
                found["markers_after_reconcile"] = tombstone_states(vault, page["path"])
            # Only the receipt proof sets `governed`; its absence means the run has no proof.
            if not refusal_code(recovered) and (served_after is not None or not store_mode):
                found["governed"] = await asyncio.to_thread(
                    self.rig.child, _RECOVERY_PROOF_CHILD, marker, self.args.long_step_seconds
                )
            found["stop"] = await served.stop()
        return found

    # -- The run ---------------------------------------------------------------------------------

    def migrate(self) -> dict[str, Any]:
        dry = self.rig.store_json("migrate", "--dry-run")
        if dry.get("_exit") != 0:
            raise RuntimeError(f"the migrate dry run refused: {dry}")
        # The recovery route that a person is told to use: name the rollback's own alias export. A store
        # without the alias table writes none, and `unit_aliases_verdict` fails an alias that did not return.
        export = self.layout.export / "unit-aliases.jsonl"
        aliases = ("--aliases-from", str(export)) if export.is_file() else ()
        started = time.monotonic()
        applied = self.rig.store_json(
            "migrate",
            "--apply",
            *aliases,
            "--why",
            "re-migrate a vault copy after its rollback",
            operator=True,
            wait_for_lease=True,
            timeout=self.args.long_step_seconds,
        )
        if applied.get("status") != "migrated":
            raise RuntimeError(f"migrate did not report migrated: {applied}")
        return {"dry_run": dry, "applied": applied, "seconds": round(time.monotonic() - started, 1)}

    async def run(self) -> None:
        args, rig = self.args, self.rig
        with self.step("the run's lease coordinator starts", fatal=True):
            rig.start_coordinator()
        with self.step("install the backup's state stage", fatal=True) as entry:
            self.report["install"] = entry["detail"] = self.install_stage()
        # The stage's store was enrolled under the owner's coordinator, which this run replaces.
        with self.step("adopt the collection store under the run's coordinator", fatal=True) as entry:
            self.report["adoption"] = entry["detail"] = await self.adopt_store()
        with self.step("store-mode status after the install", fatal=True) as entry:
            status = rig.store_json("status")
            entry["detail"] = {k: status.get(k) for k in ("mode", "pages", "binaries", "revision", "held")}
            if status.get("mode") != "store":
                raise RuntimeError(f"the installed state is not in store mode: {status}")
            self.report["snapshot"] = {key: status.get(key) for key in ("revision", "pages")}
        self.report["vault"] = vault_stats(self.layout.vault)
        with self.step("sample the pages that the reads and the recovery use", fatal=True) as entry:
            sample = rig.child(
                _SAMPLE_CHILD,
                {"count": args.pages + 1, "seed": args.seed, "min_bytes": 200, "max_bytes": 64_000},
                args.long_step_seconds,
            )
            if len(sample["chosen"]) < args.pages + 1:
                raise RuntimeError(f"only {len(sample['chosen'])} pages fit the sample")
            self.read_cases, self.recovery_page = sample["chosen"][:-1], sample["chosen"][-1]
            self.report["sample"] = sample
            self.same_sequence()
            # What a vector drain would embed from nothing: the cost basis of a run with vectors on.
            self.report["vectors_at_start"] = self.vectors_now()
            entry["detail"] = {
                "pages": sample["pages"],
                "eligible": sample["eligible"],
                "embeddable_pages": self.report["vectors_at_start"]["embeddable_pages"],
            }
        with self.step("reconcile the receipts that the backup left behind", fatal=True) as entry:
            entry["detail"] = self.report["receipts"] = rig.child(_RECEIPTS_CHILD)
            if entry["detail"]["after"]:
                raise RuntimeError("the receipt chain still has issues after the reconcile")
        with self.step("the copy owes no rebuild of its derived rows", fatal=True) as entry:
            # A store of an older parser or owner schema is re-derived for hours. Every search then says
            # that it may be incomplete and a rollback refuses, so the run could time nothing.
            status = rig.store_json("status")
            entry["detail"] = {key: status.get(key) for key in (
                "registry", "registry_revision", "registry_target_revision", "parser_version", "required_parser_version")}
            if status.get("registry") != "current":
                raise RuntimeError("the copy still owes a rebuild: restore a backup that this release wrote")
        if args.embeddings:
            if args.embed_model:
                with self.step("fill the vectors offline", fatal=True) as entry:
                    entry["detail"] = rig.child(
                        _SEED_VECTORS_CHILD, args.vectors_from and str(args.vectors_from), timeout=args.embed_bound)
            # First of all served sessions: any earlier one would embed pages in the background,
            # and this step would time only what it left over.
            with self.step("store mode: the vector drain catches up", fatal=True) as entry:
                caught = self.report["store_vectors"] = await self.catch_up_vectors("store-vectors")
                entry["detail"] = {k: v for k, v in caught.items() if k != "samples"}
                if not caught["caught_up"]:
                    raise RuntimeError("the vector drain did not catch up within --embed-bound")
            # Ahead of every other served session too: a door reconcile embeds these files itself,
            # and the count of the files that the job encoded would then say nothing.
            with self.step("store mode: the recall job embeds the files outside the store", fatal=True) as entry:
                entry["detail"] = self.report["store_job"] = await self.embed_outside_store("store-job")
        if args.noise_only:
            with self.step("paired reads: the start noise alone"):
                await self.paired_reads()
            return
        with self.step("stored relationships before the rollback", fatal=True) as entry:
            before = rig.child(_RELATIONSHIPS_CHILD, None, args.long_step_seconds)
            if args.plant_relationships and not (before["relationships"] and before["orphans"]):
                self.report["planted_relationships"] = await self.plant_relationships()
                before = rig.child(_RELATIONSHIPS_CHILD, None, args.long_step_seconds)
            self.report["relationships_before"] = before
            entry["detail"] = {
                "relationships": len(before["relationships"]),
                "unresolved_targets": len(before["orphans"]),
                "planted": "planted_relationships" in self.report,
            }
            if not before["relationships"]:
                raise RuntimeError("the store holds no stored relationship")
        # Not fatal: the reads decide their own row, and the rows below do not depend on them.
        with self.step("paired reads: both modes in alternating cold starts") as entry:
            await self.paired_reads()
            record = self.report["reads_paired"]
            entry["detail"] = {
                "pairs": len(record["pairs"]),
                "target_pairs": record.get("target_pairs"),
                "cells": {cell: found["verdict"] for cell, found in (self.report.get("reads_compared") or {}).items()},
            }
        if self.noise_attempt and self.noise_attempt.get("above"):
            raise Abort(f"the start noise, {noise_text(self.noise_attempt)}. Find the load and start again")
        with self.step("rollback --dry-run") as entry:
            entry["detail"] = rig.store_json("rollback", "--dry-run")
        with self.step("the rows kept of removed pages and the unit aliases, before the rollback") as entry:
            kept = self.report["kept_rows_before"] = rig.child(
                _KEPT_ROWS_CHILD, SNAPSHOT_COLUMNS, args.long_step_seconds
            )
            entry["detail"] = {table: None if rows is None else len(rows) for table, rows in kept.items()}
        with self.step("rollback --apply --export-to", fatal=True) as entry:
            rolled = self.report["rollback"] = self.rollback()
            entry["detail"] = {k: v for k, v in rolled.items() if k != "files_differing"}
        with self.step("file mode: the rolled-back copy serves before the recovery", fatal=True) as entry:
            # Two starts of ten passes over the sampled pages, so that the recovery window finds the
            # copy with as much of its derived work done as when these starts were its read timings.
            served = [await self.read_start(self.rig, f"file-served-{n}", self.read_cases, 9) for n in (1, 2)]
            entry["detail"] = {"unusable": sum(not call["usable"] for start in served for call in start["calls"])}
        with self.step("a page that a policy restricts", fatal=True) as entry:
            assert self.recovery_page is not None
            if args.plant_policy:
                self.recovery_page = await self.plant_recovery_page()
            rel = self.recovery_page["path"]
            restricted = rig.child(_RESTRICTED_CHILD, [rel])
            self.report["restriction"] = {
                "policy_before": restricted["policy"], "planted": False, "fixture": args.plant_policy,
            }
            if not restricted["restricted"]:
                if not args.plant_policy:
                    raise RuntimeError("the sampled page is unrestricted. Use --plant-policy for a matched fixture")
                self.report["restriction"]["planted"] = True
                self.report["restriction"]["page"] = rel
                self.report["restriction"]["files"] = plant_policy(self.layout.vault, rel)
                restricted = rig.child(_RESTRICTED_CHILD, [rel])
            if not restricted["restricted"]:
                raise RuntimeError(f"the policy does not restrict the recovery page: {restricted}")
            entry["detail"] = self.report["restriction"]
        with self.step("file mode: governed recovery window") as entry:
            # Reported evidence only: file mode never decides task 7.6 (D19).
            self.report["recovery_file"] = entry["detail"] = await self.recovery_window("file-recovery", False)
        with self.step("store-mode migrate after the rollback", fatal=True) as entry:
            self.report["migrate"] = entry["detail"] = self.migrate()
        with self.step("the rows kept of removed pages and the unit aliases, after the re-migration") as entry:
            kept = self.report["kept_rows_after"] = rig.child(
                _KEPT_ROWS_CHILD, SNAPSHOT_COLUMNS, args.long_step_seconds
            )
            entry["detail"] = {table: None if rows is None else len(rows) for table, rows in kept.items()}
        with self.step("stored relationships after the re-migration") as entry:
            after = rig.child(_RELATIONSHIPS_CHILD, None, args.long_step_seconds)
            self.report["relationships_after"] = after
            try:
                exported = exported_relationship_ids(self.layout.export / "relationship-history.jsonl")
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                exported = None  # the verdict reads None as an unusable export
                self.report["relationship_history_error"] = f"{type(error).__name__}: {error}"
            self.report["relationship_retirements_exported"] = exported
            self.report["relationships_compared"] = entry["detail"] = compare_relationships(
                self.report["relationships_before"], after, exported=exported
            )
        if not args.no_table_diff:
            with self.step("store mode: the whole-table diff after the re-migration") as entry:
                self.report["after_migrate"] = entry["detail"] = await asyncio.to_thread(
                    rig.child, _VERIFY_CHILD, None, args.long_step_seconds
                )
            if (self.report.get("after_migrate") or {}).get("class_policy"):
                with self.step("store mode: the scope rows held before serving") as entry:
                    self.report["scope_rows_before_serving"] = entry["detail"] = await asyncio.to_thread(
                        rig.child, _SCOPE_QUEUE_CHILD, None, args.long_step_seconds
                    )
        if args.embeddings:
            with self.step("store mode after the re-migration: the vector drain catches up") as entry:
                caught = self.report["store_vectors_again"] = await self.catch_up_vectors(
                    "store-vectors-again"
                )
                entry["detail"] = {k: v for k, v in caught.items() if k != "samples"}
        with self.step("store mode: governed recovery window") as entry:
            self.report["recovery_store"] = entry["detail"] = await self.recovery_window("store-recovery", True)
        if self.report.get("after_migrate"):
            if self.report["after_migrate"].get("class_policy"):
                with self.step("store mode: serve until the scope pass has finished") as entry:
                    self.report["scope_pass_after_serving"] = entry["detail"] = await self.finish_scope_pass(
                        "store-scope-pass"
                    )
            else:
                with self.step("store mode: serve until no derivation is owed") as entry:
                    self.report["derivations_after_serving"] = entry["detail"] = await self.finish_scope_pass(
                        "store-derivations", "settled"
                    )
            with self.step("the lineage tables after serving equal a fresh derivation") as entry:
                found = self.report["lineage_after_serving"] = rig.child(
                    _LINEAGE_CHILD, None, args.long_step_seconds
                )
                entry["detail"] = {key: value for key, value in found.items() if key not in ("lost", "wrong", "pending")}
            with self.step("the scope rows that the re-migration queued are settled") as entry:
                self.report["scope_queue_after_serving"] = entry["detail"] = rig.child(
                    _SCOPE_QUEUE_CHILD, self.report["after_migrate"]["scope_rows_queued"], args.long_step_seconds
                )

    def conclude(self) -> dict[str, Any]:
        """The only judge: each D19 criterion's verdict and reason, and each task's verdict from them.

        A step's `ok` says only that it ran without error. The other totals are reported evidence.
        """
        report = self.report
        criteria = {
            task: {name: dict(zip(("verdict", "reason"), judge(report), strict=True)) for name, judge in judges}
            for task, judges in ACCEPTANCE_CRITERIA.items()
        }
        failed = [s["step"] for s in self.steps if s["ok"] is False]
        store, files = report.get("recovery_store") or {}, report.get("recovery_file") or {}
        relationships = report.get("relationships_compared") or {}
        differences = (report.get("rollback") or {}).get("files_differing")
        explained = (report.get("after_migrate") or {}).get("explained")
        queued = (report.get("after_migrate") or {}).get("scope_rows_queued")
        return {
            "verdict": {task: combine(c["verdict"] for c in found.values()) for task, found in criteria.items()},
            "criteria": criteria,
            "steps": len(self.steps),
            "steps_failed": len(failed),
            "failed_steps": failed,
            "restriction_planted": (report.get("restriction") or {}).get("planted"),
            "store_window_seconds": store.get("served_after_seconds"),
            "store_window_origin": "commit (upper bound)" if store.get("measured_from_commit") else "request start",
            "store_vector_interval": store.get("vector_interval"),
            "ordinary_vector_intervals": [row.get("vector_interval") for row in store.get("ordinary_saves", [])],
            "ordinary_served_intervals": [row.get("served_interval") for row in store.get("ordinary_saves", [])],
            "ordinary_served_from_request": [
                (served_bounds(row) or {}).get("request") for row in store.get("ordinary_saves", [])
            ],
            "ordinary_not_complete": [row.get("not_complete") for row in store.get("ordinary_saves", [])],
            "store_served_interval": store.get("served_interval"),
            "store_served_from_request": (served_bounds(store) or {}).get("request"),
            "store_window_needed_reconcile": "reconcile" in store if "served_after_seconds" in store else None,
            "file_window_seconds": files.get("served_after_seconds"),
            "file_window_origin": "request start",
            "file_window_needed_reconcile": "reconcile" in files if "served_after_seconds" in files else None,
            "file_recovery_served": file_recovery_served(files),
            "relationships": relationships.get("relationships"),
            "unresolved_targets": relationships.get("unresolved_targets"),
            "rollback_files_differing": len(differences) if differences is not None else None,
            "rows_excused": sum(explained.values()) if explained is not None else None,
            "pages_queued": None if queued is None else len(queued),
        }


def slim_answer(answer: Any) -> str:
    """A door answer cut to a size the report can hold."""
    return json.dumps(answer, default=str)[:2000]


def reads_summary(report: Mapping[str, Any]) -> list[str]:
    """The read cells, the slowest calls, the pairs and the load at each start, for the private summary."""

    def ms(value: float | None) -> str:
        return "unmeasured" if value is None else f"{value:.1f}"

    compared = report.get("reads_compared") or {}
    record = report.get("reads_paired") or {}
    pairs = record.get("pairs") or []
    first_look = record.get("first_look") or {}

    def interval(found: Mapping[str, Any] | None) -> str:
        ends = (found or {}).get("interval_ms")
        return "unmeasured" if ends is None else " to ".join(map(ms, ends))

    trial = f" (a trial of {record['trial_pairs']})" if record.get("trial_pairs") else ""
    lines = [f"- Read pairs finished — {len(pairs)} of {record.get('target_pairs', FIRST_PAIRS)}{trial}"]
    for failed in record.get("failed_starts") or []:
        lines.append(f"- Failed start — {start_name(failed)}: {failed['reason']}")
    for number, attempt in enumerate(record.get("noise_attempts") or [], 1):
        lines.append(f"- Start noise, check {number} — {noise_text(attempt)}")
    if record.get("disk_bytes"):
        lines.append(f"- Disk bytes of the two copies — {record['disk_bytes']}")
    preparation = record.get("preparation") or {}
    if again := [half["pair"] for half in record.get("unfinished") or []]:
        lines.append(f"- Pairs cut short and served again whole — {again}")
    if job := report.get("store_job"):
        encoded = (job["job"].get("status") or {}).get("chunks_encoded")
        lines.append(
            f"- Recall job on the store-mode copy — ended {job['job']['ended']}, encoded {job['files_encoded']} "
            f"files outside the store ({encoded if encoded is not None else 'an unknown number of'} chunks in all); "
            f"vector sidecars {job['sidecars_before']} before and "
            f"{job['sidecars_after']} after"
        )
    if held := (preparation.get("vectors") or {}).get("paths_with_vectors"):
        lines.append(f"- Paths with vectors — {held}")
    lines += [
        "",
        *_table(
            (
                "cell", "pairs", "mean store minus file ms", f"{CONFIDENCE:.1%} interval ms",
                f"interval at {FIRST_PAIRS} pairs ms", "margin ms", "verdict",
            ),
            [
                (cell, c["pairs"], ms(c["mean_ms"]), interval(c), interval(first_look.get(cell)),
                 c["margin_ms"], c["verdict"])
                for cell, c in compared.items()
            ],
        ),
        "",
        *_table(
            ("mode", "cell", "slowest call ms", f"calls over {SLOW_PAGE_MS:,.0f} ms"),
            [
                (mode, cell, ms(found["slowest_ms"]), found["over_1000_ms"])
                for mode, cells in (report.get("reads_calls") or {}).items()
                for cell, found in cells.items()
            ],
        ),
        "",
    ]
    if pages := report.get("reads_slower_pages"):
        lines += [
            f"Pages proven slower in store mode. Each interval is the {CONFIDENCE:.1%} one, corrected for the "
            "number of pages.",
            "",
            *_table(
                ("page", "cell", "pairs", "store median ms", "file median ms", "interval ms", "verdict"),
                [
                    (p["path"], p["cell"], p["pairs"], ms(p["store_median_ms"]), ms(p["file_median_ms"]),
                     interval(p), p["verdict"])
                    for p in pages
                ],
            ),
            "",
        ]
    if stalls := report.get("reads_stalls"):
        lines += [
            f"Cells where store mode has calls over {SLOW_PAGE_MS:,.0f} ms in proven more pairs.",
            "",
            *_table(
                (
                    "cell", "store calls over", "file calls over", "pairs with more in store mode",
                    "pairs that differ", "one-sided p", "verdict",
                ),
                [
                    (s["cell"], s["store_calls"], s["file_calls"], s["pairs_more_in_store"], s["pairs_that_differ"],
                     f"{s['chance']:.4f}", "slower")
                    for s in stalls
                ],
            ),
            "",
        ]
    if means := report.get("reads_slower_means"):
        lines += [
            f"Cells that nothing else names, proven slower on each start's mean ({CONFIDENCE:.1%} interval).",
            "",
            *_table(
                ("cell", "pairs", "mean store minus file ms", "interval ms", "verdict"),
                [(m["cell"], m["pairs"], ms(m["mean_ms"]), interval(m), "slower on average") for m in means],
            ),
            "",
        ]
    if pairs:
        def middle(mode: str, of: Callable[[Mapping[str, Any]], float | None]) -> str:
            values = [of(start) for start in pair_starts(pairs, mode)]
            return "unmeasured" if None in values else f"{statistics.median(values):.1f}"

        times = {
            "start seconds": lambda start: start["start_seconds"],
            "warm-up seconds": warm_seconds,
            "of these, until the log named the warm-up's end": lambda start: start["warm"].get("warm_up_seconds"),
        }
        lines += [
            *_table(
                ("median of the starts, not judged", *MODES),
                [(name, *[middle(mode, of) for mode in MODES]) for name, of in times.items()],
            ),
            "",
        ]
    lines += [
        "Name a pair here if another heavy job ran during it. It counts either way.",
        "",
        *_table(
            ("pair", "first", "store load average", "file load average"),
            [
                (pair["pair"], pair["order"][0],
                 *[next(s["load_average"] for s in pair["starts"] if s["mode"] == mode) for mode in MODES])
                for pair in pairs
            ],
        ),
    ]
    return lines


def queue_summary(report: Mapping[str, Any]) -> list[str]:
    """Up to three pages of each way the re-migration's queue was wrong, for the private summary."""
    checked, settled = report.get("after_migrate") or {}, report.get("scope_queue_after_serving") or {}
    found = {}
    if "scope_rows_expected" in checked:
        found["queued and not called for"], found["called for and not queued"] = queue_mismatch(checked)
    found["another scope set than a fresh resolution"] = settled.get("differs")
    found["not resolved again"] = settled.get("unchecked")
    found["withheld without a known cause"] = settled.get("unresolved")
    found["withheld for a label that cannot be read"] = settled.get("withheld_by_label")
    found["withheld because the parent page is missing"] = settled.get("parent_missing")
    classes = settled.get("classes") or {}
    found["a sensitivity class missing"] = classes.get("missing")
    found["a sensitivity class too many"] = classes.get("extra")
    return [f"- Re-migration queue, {what} — {len(paths)}, such as {paths[:3]}" for what, paths in found.items() if paths]


def accept_summary_markdown(report: dict[str, Any], totals: dict[str, Any]) -> str:
    """The summary: counts and verdicts first, then the measured cells, which stay private."""
    verdict = totals["verdict"]

    def shown(value: Any, suffix: str = "") -> str:
        return "unmeasured" if value is None else f"{value}{suffix}"

    lines = ["# Store-mode acceptance run", ""]
    if report["options"].get("noise_only"):
        lines += ["The start-noise check alone ran (--noise-only): the verdicts below judge nothing.", ""]
    lines += ["## Verdicts and counts", ""]
    for task, title in (("7.6", "reads and recovery"), ("5.7", "relationships after rollback and re-migration")):
        lines.append(f"- {task} {title} — {verdict[task]}")
        for name, found in totals["criteria"][task].items():
            reason = "" if found["verdict"] == "pass" else f": {found['reason']}"
            lines.append(f"  - {name} — {found['verdict']}{reason}")
    lines += [
        f"- {totals['steps_failed']} steps ended in an error out of {totals['steps']}",
        f"- Relationships compared — {shown(totals['relationships'])}",
        f"- Unresolved targets — {shown(totals['unresolved_targets'])}",
        f"- Files differing after rollback — {shown(totals['rollback_files_differing'])}",
        f"- Rows excused by the explained-difference rule — {shown(totals['rows_excused'])}",
        f"- Pages that the re-migration queued for a scope row — {shown(totals['pages_queued'])}",
        f"- Restricted page added by the run — {shown(totals['restriction_planted'])}",
        f"- Vectors enabled — {report['options']['embeddings']}",
        "",
        "## Store tables that the run does not compare",
        "",
        *(f"- {reason}: {', '.join(tables)}" for reason, tables in UNCOMPARED),
        "",
        "## Measurements (private evidence)",
        "",
        *reads_summary(report),
        "",
        *queue_summary(report),
        f"- Ordinary save served intervals from commit (s) — {shown(totals['ordinary_served_intervals'])}",
        f"- Ordinary save served intervals from request (s) — {shown(totals['ordinary_served_from_request'])}",
        f"- Ordinary save answers that were not complete — {shown(totals['ordinary_not_complete'])}",
        f"- Ordinary save vector intervals from commit (s) — {shown(totals['ordinary_vector_intervals'])}",
        f"- Recovery vector interval from commit (s) — {shown(totals['store_vector_interval'])}",
        f"- Recovery served interval from commit (s) — {shown(totals['store_served_interval'])}",
        f"- Recovery served interval from request (s) — {shown(totals['store_served_from_request'])}",
    ]
    for mode in ("store", "file"):
        reads = report.get(f"reads_{mode}") or {}
        lines.extend([
            f"- {mode.title()} mode warm-up per start in seconds (no cell judges it) — "
            f"{shown(reads.get('warm_seconds'))}",
            f"- {mode.title()} mode unusable replies — {shown(reads.get('unusable'))}",
            f"- {mode.title()} mode refusals — {shown(reads.get('refused'))}",
            f"- {mode.title()} mode recovery from {totals[f'{mode}_window_origin']} — "
            f"{shown(totals[f'{mode}_window_seconds'], ' s')}",
            f"- {mode.title()} mode needed reconcile — {shown(totals[f'{mode}_window_needed_reconcile'])}",
        ])
        window = report.get(f"recovery_{mode}") or {}
        to_the_bound = ", and the page was not given within --recovery-bound" if window.get("to_the_bound") else ""
        lines.append(
            f"- {mode.title()} mode recovery answers that were not complete — "
            f"{shown(window.get('not_complete'))}{to_the_bound}"
        )
        for step, when in RECOVERY_WAITS.items():
            waited = window.get(step) or {}
            lines.append(
                f"- {mode.title()} mode without a complete answer {when} (s) — "
                f"{shown(waited.get('unanswered_interval'))}; answers that were not complete — "
                f"{shown(waited.get('not_complete'))}"
            )
        after = window.get("after_reconcile")
        if after is not None:
            lines.append(f"- {mode.title()} mode after reconcile — {after}")
    lines.append(f"- File mode served the recovered page (reported only) — {shown(totals['file_recovery_served'])}")
    for name in ("store_vectors", "store_vectors_again"):
        caught = report.get(name)
        if caught:
            lines.append(
                f"- {name}: caught up {caught['caught_up']} in {caught['served_seconds']} s served over "
                f"{caught['embeddable_pages']} pages ({caught['pages_per_second']} pages/s, peak "
                f"{caught['peak_rss_mb']} MB)"
            )
    lines += [
        "",
        "## Steps",
        "",
        *_table(("step", "ok", "seconds"), [(s["step"], s["ok"], s["seconds"]) for s in report["steps"]]),
        "",
    ]
    for entry in report["steps"]:
        if entry["ok"] is False and "error" in entry:
            lines.append(f"- step ended in an error, {entry['step']}: {entry['error']}")
    return "\n".join(lines) + "\n"


# --- Report -----------------------------------------------------------------------------------


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def _median(values: Sequence[float]) -> float | None:
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else None


def summary_markdown(report: dict[str, Any], totals: dict[str, Any]) -> str:
    """The summary. Its opening section holds counts only, so it is safe to quote."""
    migrate = next((s for s in report["steps"] if s["step"] == "store-mode migrate --apply"), {})
    lines = [
        "# Store-mode rehearsal",
        "",
        "## Counts (safe to quote)",
        "",
        f"- Verdict: {totals['verdict']}",
        f"- Pages in the vault copy before the switch: {report.get('pages_before')}",
        f"- Steps run: {totals['steps']}; failed: {totals['steps_failed']}",
        f"- Kills: {totals['kills_run']} run of {totals['kills_requested']} requested",
        f"- Kills that left work for a person: {totals['kills_that_left_work']}",
        f"- Kills that left a state that is still wrong: {totals['kills_with_a_wrong_state']}",
        f"- Answer differences between modes on the same bytes: {totals['answer_differences']}",
        f"- Phases measured while a search lane was still warming: {len(totals['phases_still_warming'])}",
        f"- Answers compared: {totals['canary_cases']} canary cases (read twice; "
        f"{totals['canary_cases_meeting_their_expectation_in_file_mode']} meet their own "
        f"expectation in file mode) and {totals['query_runs']} query runs "
        f"({totals['queries_with_hits']} with hits, {totals['queries_that_errored']} refused)",
        f"- Writes in the first stream: {len(report.get('stream', {}).get('ops', []))}; "
        f"outcomes {report.get('stream', {}).get('outcomes')}; median seconds per write "
        f"{_median([o['seconds'] for o in report.get('stream', {}).get('ops', [])])}",
        f"- Projections queued after the stream's clean stop: "
        f"{report.get('stream', {}).get('queued_after_clean_stop')}",
        f"- Registry applied every targeted revision while a service ran: "
        f"{report.get('registry', {}).get('settled')} "
        f"(applied {report.get('registry', {}).get('applied_revision')} of "
        f"{report.get('registry', {}).get('target_revision')}, "
        f"{report.get('registry', {}).get('seconds')} s)",
        f"- Vault copy: {report.get('vault', {}).get('files')} files, "
        f"{report.get('vault', {}).get('bytes')} bytes",
        f"- Store after migration: {report.get('after_migrate', {}).get('store_bytes')} bytes",
        f"- `migrate --apply`: {migrate.get('seconds')} s",
        "",
        "## Steps",
        "",
        *_table(
            ("step", "ok", "seconds"),
            [(s["step"], s["ok"], s["seconds"]) for s in report["steps"]],
        ),
        "",
        "## Kills",
        "",
        *_table(
            (
                "kill",
                "trigger",
                "trigger fired",
                "after (s)",
                "acknowledged",
                "cut write",
                "restart (s)",
                "drain (s)",
                "left work",
                "wrong",
            ),
            [
                (
                    t["trial"],
                    t["trigger"],
                    t["trigger_fired"],
                    t["kill_after_seconds"],
                    t["acknowledged_before_kill"],
                    t.get("in_flight", "none"),
                    t.get("restart_seconds"),
                    t.get("drain", {}).get("seconds"),
                    len(t["left_work_for_a_person"]),
                    len(t["wrong_after_recovery"]),
                )
                for t in report.get("kills", {}).get("trials", [])
            ],
        ),
        "",
        "## What the run found (may hold page paths of the vault copy)",
        "",
    ]
    found = False
    for name in ("file_vs_store", "store_vs_file_again"):
        for kind, rows in report.get(name, {}).items():
            for row in rows:
                found = True
                lines.append(f"- {name} {kind}: {json.dumps(row)[:400]}")
    for t in report.get("kills", {}).get("trials", []):
        for item in (*t["left_work_for_a_person"], *t["wrong_after_recovery"]):
            found = True
            lines.append(f"- kill {t['trial']}: {item}")
    for entry in report["steps"]:
        if entry["ok"] is False and "error" in entry:
            found = True
            lines.append(f"- step failed, {entry['step']}: {entry['error']}")
    folder = report.get("stream", {}).get("folder_trash")
    if folder:
        lines.append(f"- folder trash through the door: {json.dumps(folder)}")
    if not found:
        lines.append("- nothing")
    return "\n".join(lines) + "\n"


# --- Synthetic vault --------------------------------------------------------------------------


def _words(rng: random.Random, count: int) -> list[str]:
    consonants, vowels = "bcdfghjklmnprstvz", "aeiou"
    return [
        "".join(rng.choice(consonants) + rng.choice(vowels) for _ in range(3)) for _ in range(count)
    ]


#: The note of a generated vault that sits in a dot-folder of the Knowledge Base.
DOT_NOTE = "Knowledge Base/.drafts/Trial draft.md"


def synthesise(args: argparse.Namespace) -> int:
    """Write a vault of invented pages and the two case files that fit it."""
    layout = Layout(
        vault=_resolved(args.vault), scratch=_resolved(args.scratch), out=_resolved(args.out)
    )
    never = [Path(p) for p in args.never]
    refuse_overlaps(layout.writes(), never)
    layout.vault.mkdir(parents=True, exist_ok=True)
    settings = Settings(free_port(), secrets.token_hex(16), secrets.token_hex(16))
    preflight(layout, never, settings, python=args.python)
    layout.out.mkdir(parents=True, exist_ok=True)
    rig = Rig(layout, settings, python=args.python)
    adopt_isolation(rig)
    from markdown_it import MarkdownIt

    from evermatter import memory_refs
    from evermatter.vault import parse_frontmatter

    # The pages go under `Knowledge Base/`, the nested layout's managed root; a new vault's default
    # layout is `root`, where the store enrolment's manifest path falls outside `Records/`.
    made = rig.cli("init", "--vault", str(layout.vault), "--layout", "nested")
    if made.returncode != 0:
        raise Refusal(f"`exomem init` failed: {made.stderr[-500:]}")
    rng = random.Random(args.seed)
    topics = [_words(rng, 30) for _ in range(25)]
    shared = _words(rng, 200)
    rels = synth_vault.gen_dense_vault(
        layout.vault,
        args.pages,
        links_per_note=5,
        seed=args.seed,
        sources=4,
        relations=True,
        ids=True,
    )
    facts = []
    for index, rel in enumerate(rels):
        path = layout.vault / rel
        words = rng.sample(topics[index % len(topics)], 14) + rng.sample(shared, 6)
        rng.shuffle(words)
        text = path.read_text(encoding="utf-8")
        front, body, _ = parse_frontmatter(text)
        # The generator's one top-level paragraph is the filler that the topic words replace.
        paragraph = next(
            token
            for token in MarkdownIt("commonmark").parse(body)
            if token.type == "paragraph_open" and token.level == 0
        )
        start, end = paragraph.map
        body_lines = body.splitlines()
        body_lines[start:end] = [" ".join(words) + "."]
        path.write_text(
            text[: len(text) - len(body)] + "\n".join(body_lines) + "\n", encoding="utf-8"
        )
        facts.append((rel, front["title"], memory_refs.read_identity(front).id))
    # A file that the store does not own, as an owner's vault holds, so that a trial covers the recall
    # job that embeds it. `prepare`'s enrolment adds the other kind: a collection's manifest.
    draft = layout.vault / DOT_NOTE
    draft.parent.mkdir()
    draft.write_text(
        f"---\ntitle: Trial draft\n---\n# Trial draft\n\n{' '.join(rng.sample(shared, 12))}.\n", encoding="utf-8"
    )
    cases = []
    for number, (rel, title, ident) in enumerate(rng.sample(facts, 8), start=1):
        cases.append(
            {
                "id": f"search-{number}",
                "tool": "search_memory",
                "arguments": {"query": title, "limit": 5, "options": {"mode": "keyword"}},
                "expected": {
                    "state_path": ["hits", 0, "title"],
                    "state": title,
                    "outcome": "ok",
                    "references": [
                        {"path": ["hits", 0, "ref"], "value": f"exomem://memory/{ident}"}
                    ],
                    "material_paths": [["hits", 0, "excerpt"]],
                },
            }
        )
        cases.append(
            {
                "id": f"read-{number}",
                "tool": "read_page",
                "arguments": {"page": rel},
                "expected": {
                    "state_path": ["frontmatter", "title"],
                    "state": title,
                    "outcome": "ok",
                    "references": [{"path": ["path"], "value": rel}],
                    "material_paths": [["body"]],
                },
            }
        )
    queries = [" ".join(rng.sample(rng.choice(topics), rng.choice((2, 3)))) for _ in range(40)]
    queries += [
        " ".join((*rng.sample(topics[a], 1), *rng.sample(topics[b], 1)))
        for a, b in (rng.sample(range(len(topics)), 2) for _ in range(10))
    ]
    write_output(layout.out / "canary-cases.json", json.dumps(cases, indent=1))
    write_output(layout.out / "queries.txt", "\n".join(queries) + "\n")
    print(f"wrote {len(rels)} pages, {len(cases)} canary cases, {len(queries)} queries")
    return 0


# --- Command line -----------------------------------------------------------------------------


def adopt_isolation(rig: Rig) -> None:
    """Give this process the children's environment, before it imports any product code.

    What it imports then resolves nothing outside the scratch root, and writes no bytecode into
    the interpreter's own install (the children get ``PYTHONDONTWRITEBYTECODE`` the same way).
    """
    os.environ.clear()
    os.environ.update(rig.env)
    sys.dont_write_bytecode = True


def run_command(args: argparse.Namespace) -> int:
    if args.release_claim and not args.adopt_replica:
        raise SystemExit(
            "--release-claim releases the claim in an adopted replica: add --adopt-replica"
        )
    layout = Layout(
        vault=_resolved(args.vault), scratch=_resolved(args.scratch), out=_resolved(args.out)
    )
    never = [Path(p) for p in args.never]
    refuse_overlaps(
        {
            **layout.writes(),
            "canary cases": Path(args.canary_cases),
            "query cases": Path(args.query_cases),
        },
        never,
    )
    settings = Settings(
        args.coordinator_port or free_port(), secrets.token_hex(16), secrets.token_hex(16)
    )
    isolation = preflight(layout, never, settings, python=args.python)
    layout.out.mkdir(parents=True, exist_ok=True)
    rig = Rig(layout, settings, python=args.python, file_watcher=not args.no_file_watcher)
    adopt_isolation(rig)
    rehearsal = Rehearsal(args, rig, isolation)
    try:
        asyncio.run(rehearsal.run())
    except Abort as stopped:
        print(f"stopped at: {stopped}", flush=True)
    finally:
        reap_served()
        rig.close()
        totals = rehearsal.conclude()
        rehearsal.report["totals"] = totals
        write_report(layout.out, rehearsal.report)
        write_output(layout.out / "summary.md", summary_markdown(rehearsal.report, totals))
    print(json.dumps(totals))
    return 0 if totals["verdict"] == "clean" else 1


def accept_command(args: argparse.Namespace) -> int:
    """The acceptance run of tasks 7.6 and 5.7; exit 0 only when both tasks pass (`Acceptance.conclude`)."""
    if args.embeddings and not args.model_cache:
        raise SystemExit("--embeddings serves the model from a cache: add --model-cache")
    layout = Layout(
        vault=_resolved(args.vault), scratch=_resolved(args.scratch), out=_resolved(args.out)
    )
    never = [Path(p) for p in args.never]
    read = {"state stage": _resolved(args.state_from)}
    if args.model_cache:
        read["model cache"] = _resolved(args.model_cache)
    refuse_overlaps({**layout.writes(), **read}, never)
    # Copying the backup into one of its own descendants would recurse until the disk fills.
    refuse_overlaps(layout.writes(), list(read.values()))
    if not read["state stage"].is_dir():
        raise Refusal("--state-from is not a directory: pass the product backup's state stage.")
    for directory, folders, names in os.walk(read["state stage"]):
        if any(Path(directory, name).is_symlink() for name in (*folders, *names)):
            raise Refusal("The restored state stage contains a link. Use a self-contained backup.")
    if unjudged_pages(args.pages) and not args.trial_pairs:
        raise Refusal(
            f"--pages {args.pages} can never pass the read rule: pass an odd number, at least {MIN_READ_PAGES}, "
            "or --trial-pairs for a trial."
        )
    if args.trial_pairs and args.trial_pairs >= FIRST_PAIRS:
        raise Refusal(f"--trial-pairs lowers the pairs of a trial: pass fewer than {FIRST_PAIRS}.")
    if args.noise_only and not args.embeddings:
        raise Refusal("--noise-only measures the file side of the read pairs, which needs --embeddings.")
    resume = _resolved(args.resume_from) if args.resume_from else None
    if resume is not None:
        refuse_overlaps({"--resume-from": resume}, never)
    earlier = None if resume is None else earlier_reads(resume)
    kept = layout.out / "report.json"
    # The check alone writes none of a report's other parts, so it may not take the place of one with pairs.
    if kept.is_file() and (resume != kept or args.noise_only):
        try:
            record = json.loads(kept.read_text(encoding="utf-8"))["reads_paired"]
            finished, failed = len(record["pairs"]), len(record.get("failed_starts") or [])
            checks = len(record.get("noise_attempts") or [])
        except (OSError, ValueError, KeyError, TypeError):
            finished = failed = checks = 0
        if args.noise_only and finished:
            raise Refusal(
                f"--out holds a report with {finished} finished read pairs, which --noise-only would overwrite: "
                "pass another --out."
            )
        if resume != kept and (finished or failed or checks):
            noise = f" and {checks} start-noise checks" if checks else ""
            raise Refusal(
                f"--out holds a report with {finished} finished read pairs and {failed} failed starts{noise}, "
                "which this run would overwrite: pass --resume-from that report, or another --out."
            )
    vectors = Vectors(read["model cache"], args.cpu_threads, args.embed_model) if args.embeddings else None
    settings = Settings(
        args.coordinator_port or free_port(), secrets.token_hex(16), secrets.token_hex(16)
    )
    isolation = preflight(layout, never, settings, python=args.python, vectors=vectors)
    layout.out.mkdir(parents=True, exist_ok=True)
    rig = Rig(
        layout, settings, python=args.python, file_watcher=not args.no_file_watcher, vectors=vectors
    )
    adopt_isolation(rig)
    run = Acceptance(args, rig, isolation, earlier)
    try:
        asyncio.run(run.run())
    except Abort as stopped:
        print(f"stopped at: {stopped}", flush=True)
    finally:
        reap_served()
        rig.close()
        totals = run.conclude()
        run.report["totals"] = totals
        write_report(layout.out, run.report)
        write_output(layout.out / "summary.md", accept_summary_markdown(run.report, totals))
    if args.noise_only:  # the check alone gives no verdict; its exit says whether the pairs could start
        found = run.noise_attempt
        print(json.dumps({"start_noise": found, "failed_steps": totals["failed_steps"]}))
        return 0 if found and found.get("above") == [] else 1
    print(json.dumps({"verdict": totals["verdict"], "failed_steps": totals["failed_steps"]}))
    return 0 if set(totals["verdict"].values()) == {"pass"} else 1


def prepare_command(args: argparse.Namespace) -> int:
    """Put a generated vault in store mode and stage its state as the product backup does.

    The acceptance run then starts from that stage on a copy of the vault, as it starts on an
    owner's vault from a backup snapshot.
    """
    layout = Layout(
        vault=_resolved(args.vault), scratch=_resolved(args.scratch), out=_resolved(args.out)
    )
    never = [Path(p) for p in args.never]
    stage = _resolved(args.stage_to)
    refuse_overlaps({**layout.writes(), "state stage": stage}, never)
    # Staging replaces its destination before it reads the source the run writes.
    refuse_overlaps({"--stage-to": stage}, list(layout.writes().values()), guarded_as="run's own path")
    if stage.exists() and any(stage.iterdir()):
        raise Refusal("--stage-to is not empty.")
    settings = Settings(free_port(), secrets.token_hex(16), secrets.token_hex(16))
    preflight(layout, never, settings, python=args.python)
    layout.out.mkdir(parents=True, exist_ok=True)
    rig = Rig(layout, settings, python=args.python, file_watcher=False)
    adopt_isolation(rig)
    try:
        rig.start_coordinator()
        enrol_store(rig)
        rig.cli_json(
            "maintain --reconcile", "maintain", "--reconcile", "--json", timeout=LONG_STEP_SECONDS
        )
        migrated = rig.store_json(
            "migrate",
            "--apply",
            "--why",
            "put a generated vault in store mode",
            operator=True,
            wait_for_lease=True,
            timeout=LONG_STEP_SECONDS,
        )
        if migrated.get("status") != "migrated":
            raise Refusal(f"migrate did not report migrated: {migrated}")
        stage.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged = rig.child(_STAGE_CHILD, {"stage": str(stage)})
    finally:
        rig.close()
    print(json.dumps({"stage": str(stage), **staged}))
    return 0 if not staged["findings"] else 1


#: `synth` samples eight pages for its answer cases, so fewer pages cannot make them.
MIN_PAGES = 8


def at_least(floor: int) -> Callable[[str], int]:
    """An argument type: a whole number of at least ``floor``, else a refusal that says so."""

    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if value < floor:
            raise argparse.ArgumentTypeError(f"{value} is below the least allowed, {floor}")
        return value

    return parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--vault", required=True, help="the vault copy (never the original)")
        command.add_argument("--scratch", required=True, help="a new or empty directory")
        command.add_argument("--out", required=True, help="where the report goes")
        command.add_argument(
            "--never",
            action="append",
            default=[],
            metavar="PATH",
            help="a path the run must never touch; repeatable; at least one is required",
        )
        command.add_argument(
            "--python", default=sys.executable, help="interpreter that holds exomem"
        )

    run = sub.add_parser("run", help="rehearse the switch on the vault copy")
    common(run)
    run.add_argument("--canary-cases", required=True, help="a recall canary --cases file")
    run.add_argument("--query-cases", required=True, help="one query per line")
    run.add_argument(
        "--kills", type=at_least(1), default=20, help="SIGKILL trials, at least 1 (default 20)"
    )
    run.add_argument("--ops", type=int, default=40, help="writes in the first stream (default 40)")
    run.add_argument("--seed", type=int, default=7, help="seeds the stream and the kill moments")
    run.add_argument(
        "--long-step-seconds",
        type=at_least(60),
        default=LONG_STEP_SECONDS,
        metavar="SECONDS",
        help="the bound on a step that reads or rebuilds the whole vault (default "
        f"{LONG_STEP_SECONDS:.0f})",
    )
    run.add_argument(
        "--kill-window",
        type=float,
        default=None,
        metavar="SECONDS",
        help="a timer kill lands within this many seconds (default: one and a half "
        "median writes of the stream, at least 3)",
    )
    run.add_argument(
        "--settle-seconds",
        type=float,
        default=20.0,
        help="pause before the second pass of the canary cases (default 20)",
    )
    run.add_argument("--max-ops-per-kill", type=int, default=60)
    run.add_argument(
        "--drain-seconds",
        type=float,
        default=120.0,
        help="how long a restart may take to drain the projection queue (default 120)",
    )
    run.add_argument("--coordinator-port", type=int, default=0, help="default: a free port")
    run.add_argument(
        "--no-file-watcher",
        action="store_true",
        help="serve with the file watcher off, as the installed-wheel journey does",
    )
    run.add_argument(
        "--skip-enrol",
        action="store_true",
        help="the run's state root already holds the vault's collection store",
    )
    run.add_argument(
        "--adopt-replica",
        action="store_true",
        help="the copy is of a vault whose collection store lives outside it; adopt the replica "
        "the copy carries, as a new host does, instead of enrolling a new store",
    )
    run.add_argument(
        "--release-claim",
        action="store_true",
        help="with --adopt-replica: the copy's replica names a store-mode claim whose holder is "
        "not this run (a copy of a vault in store mode, or an earlier run that stopped after "
        "its migrate); release it with `store-mode release` before the file-mode baseline",
    )
    run.add_argument(
        "--merge-path-variants",
        action="store_true",
        help="before the sidecars, merge each folder spelled two ways that differ only by case, as "
        "the migration's CASE_COLLISION refusal asks; a copy of such a vault refuses to migrate",
    )
    run.set_defaults(handler=run_command)

    accept = sub.add_parser(
        "accept",
        help="the acceptance run of a vault copy in store mode: reads, recovery, relationships",
    )
    common(accept)
    accept.add_argument(
        "--state-from",
        required=True,
        metavar="STAGE",
        help="the product backup's state stage of the vault, restored from a snapshot",
    )
    accept.add_argument(
        "--embeddings",
        action="store_true",
        help="serve with vectors. The read pairs need it; recovery also needs --plant-policy for matched saves",
    )
    accept.add_argument(
        "--release-candidate",
        metavar="VERSION",
        help="the release candidate's version, which the installed build must match for any task to pass",
    )
    accept.add_argument("--model-cache", metavar="DIR", help="HF_HOME that holds the served model")
    accept.add_argument("--cpu-threads", type=at_least(1), default=None, help="the model's threads")
    accept.add_argument(
        "--vectors-from",
        type=Path,
        metavar="FILE",
        help="with --embed-model: start from this vector sidecar of the same copy, saved by an earlier run",
    )
    accept.add_argument(
        "--embed-model",
        metavar="NAME",
        help="embed with this cached model through torch instead of the product's default",
    )
    accept.add_argument(
        "--pages", type=at_least(1), default=MIN_READ_PAGES,
        help=f"pages read (default {MIN_READ_PAGES}; an odd number, at least that, except with --trial-pairs)",
    )
    accept.add_argument(
        "--trial-pairs",
        type=at_least(1),
        metavar="N",
        help=f"a trial: run N pairs of starts, fewer than {FIRST_PAIRS}; the reads never pass",
    )
    accept.add_argument(
        "--noise-only",
        action="store_true",
        help=f"make the start-noise check of the read pairs and stop: {NOISE_STARTS} cold starts of the file copy, "
        "each cell's standard deviation against its margin. It gives no verdict. Needs --embeddings",
    )
    accept.add_argument(
        "--resume-from",
        type=Path,
        metavar="REPORT",
        help="continue the read pairs of an earlier run's report.json; the run is otherwise fresh",
    )
    accept.add_argument(
        "--recovery-bound",
        type=float,
        default=600.0,
        metavar="SECONDS",
        help="how long a recovered page may take to come back (default 600)",
    )
    accept.add_argument(
        "--embed-bound",
        type=float,
        default=4 * LONG_STEP_SECONDS,
        metavar="SECONDS",
        help="how long the vector drain may take to embed the vault",
    )
    accept.add_argument(
        "--warm-bound",
        type=float,
        default=LONG_STEP_SECONDS,
        metavar="SECONDS",
        help="how long a start may take to warm up, and recall to give a complete answer before a measurement",
    )
    accept.add_argument(
        "--plant-policy",
        action="store_true",
        help="use a matched recovery fixture and ordinary saves on the copy. Add a policy if needed",
    )
    accept.add_argument(
        "--plant-relationships",
        action="store_true",
        help="store relationships through the door when the copy holds none with an unresolved target",
    )
    accept.add_argument(
        "--no-table-diff",
        action="store_true",
        help="skip the whole-table diff after the re-migration",
    )
    accept.add_argument("--seed", type=int, default=7, help="seeds the page sample")
    accept.add_argument(
        "--long-step-seconds", type=at_least(60), default=LONG_STEP_SECONDS, metavar="SECONDS"
    )
    accept.add_argument("--coordinator-port", type=int, default=0, help="default: a free port")
    accept.add_argument("--no-file-watcher", action="store_true", help="serve with the watcher off")
    accept.set_defaults(handler=accept_command)

    prepare = sub.add_parser(
        "prepare", help="put a generated vault in store mode and stage its state as a backup does"
    )
    common(prepare)
    prepare.add_argument("--stage-to", required=True, metavar="DIR", help="a new or empty directory")
    prepare.set_defaults(handler=prepare_command)

    synth = sub.add_parser("synth", help="write a vault of invented pages and case files")
    common(synth)
    synth.add_argument(
        "--pages", type=at_least(MIN_PAGES), default=1000, help=f"at least {MIN_PAGES}"
    )
    synth.add_argument("--seed", type=int, default=7)
    synth.set_defaults(handler=synthesise)
    return parser


def require_linux() -> None:
    """The driver finds, counts and stops its processes through /proc, which only Linux has."""
    if sys.platform != "linux":
        raise Refusal(
            f"the driver reads /proc to find and stop its processes, so it runs on Linux only "
            f"(this platform is {sys.platform}). Run it on Linux against a copy of the vault."
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        require_linux()
        # Every directory the run and its children create holds a state root or tokens, and the
        # product refuses a group- or world-writable runtime state root, so a caller's umask of
        # 0002 made the sidecar build fail with GRAPH_SYNC_REBUILD_LOCK_UNAVAILABLE.
        os.umask(0o077)
        return int(args.handler(args))
    except Refusal as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
