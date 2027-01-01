"""One optional, offline read engine inside the serving cell's HTTP lifespan."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from . import (
    __version__,
    cell_read_compare,
    cloud_cell,
    log_events,
    media_brakes,
    read_door,
    read_engine_client,
    read_engine_supervisor,
)

log = logging.getLogger(__name__)
#: What the child may hold, which each probe checks. Page and row reads need the engine's own reserve for requests, which is
#: 128 MiB, and no encoder or vector cache. The other half is room for the replies under way.
MEMORY_BYTES = 256 << 20
#: What the child may ask the kernel for. The pod's kernel ends every process of the container when its memory runs out, so
#: this limit ends the child alone before that, also between two probes. It is twice what the child may hold, because the
#: kernel counts memory that is only reserved: 2 MiB of stack for each of up to 64 connections, and what the allocator keeps.
DATA_BYTES = 2 * MEMORY_BYTES
#: The commands that a cell may read natively. Search and recall stay on Python.
COMMANDS = ("read_memory", "record_memory")  # nosemgrep: ep-word-set -- the commands this protocol ports

#: What Rust prints of a panic before its message, which can quote a page. The engine aborts at its first panic.
_PANIC = re.compile(rb"thread .* panicked at ([\w./@+-]+\.rs:\d+:\d+):\n")


class CellEngine(read_engine_supervisor.ReadEngineSupervisor):
    """Keep probes independent of the worker's request pool and the cached readiness proof."""

    answering = False
    #: Why the last probe failed, for instance an engine of another release.
    refused: str | None = None
    #: The cell's log goes to the platform, and its filter sees only what Python logs.
    STDERR = subprocess.PIPE

    def _started(self, process: subprocess.Popen) -> None:
        """Limit the child before it gets any work, and read its stderr to its end. The log gets nothing of that but the
        place of a panic. A child that cannot be limited ends, because it could take the whole container with it."""
        with suppress(ProcessLookupError):  # It has ended already.
            media_brakes.cap_data_segment(DATA_BYTES, process.pid)

        def read() -> None:
            place = None
            with process.stderr as said:
                while line := said.readline(4096):
                    if place is None and (found := _PANIC.fullmatch(line)):
                        place = found[1].decode("ascii", "replace")
                        log_events.log_event(log, logging.ERROR, "read_engine_panicked", fields={"place": place})

        threading.Thread(target=read, name="read-engine-stderr", daemon=True).start()

    def _probe(self) -> dict[str, Any]:
        try:
            return read_engine_client.probe(self.socket_path, timeout=0.5, release=__version__)
        except read_engine_client.EngineFailure as failure:
            self.answering, self.refused = False, failure.reason
            raise

    def _answered(self, found: dict[str, Any]) -> None:
        self.answering, self.refused = found.get("pid") == self.pid, None

    def ready(self) -> bool:
        return self.state == "healthy" and self.answering and self.pid is not None


#: What the readiness reply says of the child itself.
# nosemgrep: ep-word-set -- the supervisor's own fields
_OF_THE_CHILD = ("state", "reason", "memory_grant_bytes", "rss_bytes", "restarts", "restarts_by_reason", "last_exit")

_running: CellEngine | None = None
_comparer: cell_read_compare.Comparer | None = None
#: Why this worker supervises no child.
_not_started = "switched_off"


def asked_for() -> bool:
    """Whether any of the three settings asks for something, also one whose value nobody knows."""
    settings = (os.environ.get(cloud_cell.READ_ENGINE_ENV, ""), *map(read_door.setting, COMMANDS))
    return any(value.strip().lower() not in ("", "off") for value in settings)


def status() -> dict[str, Any]:
    """What the settings do in this worker, for the readiness reply. It never decides readiness: Python answers every read."""
    engine, comparer = _running, _comparer
    if engine is None:
        attached, reason = False, _not_started
    elif not engine.ready():
        attached, reason = False, engine.reason or engine.refused or engine.state
    elif comparer is None or comparer.shadow is None:  # Nobody knows yet which commands this release gave back to Python.
        attached, reason = False, "comparison_store"
    else:
        attached, reason = True, None
    found = {"attached": attached, "reason": reason, "commands": {name: read_door.switch(name) for name in COMMANDS}}
    if engine is not None:
        said = engine.status()
        found["engine"] = {**{name: said[name] for name in _OF_THE_CHILD}, "data_limit_bytes": DATA_BYTES}
    return found if comparer is None else {**found, "comparison": comparer.status()}


def _why_not(binary: Path, vault_root: Path) -> str | None:
    """Why no child may run here, or None when one may."""
    from .vault_store import mode

    if not cloud_cell.read_engine_enabled():
        return "switched_off"
    if not sys.platform.startswith("linux"):
        return "platform"
    if not os.access(binary, os.X_OK):
        return "no_binary"
    return None if mode.store_mode_active(vault_root) else "no_store"


def _forgetting(inner, vault_root: Path):
    """A worker that compares nothing also deletes the rows of an earlier one that did."""
    @asynccontextmanager
    async def serving(server):
        async with inner(server) as state:
            try:
                threading.Thread(
                    target=cell_read_compare.forget, args=(vault_root,), name="cell-read-forget", daemon=True).start()
            except Exception as error:  # noqa: BLE001 - the next start tries again, and this one serves
                _say_failed("forget", error)
            yield state

    return serving


def _say_failed(part: str, error: Exception) -> None:
    log_events.log_event(log, logging.WARNING, "cell_read_start_failed", fields={"part": part, "error": type(error).__name__})


def _start(ending: AsyncExitStack, binary: Path, vault_root: Path) -> None:
    """Start the child and the comparison. ``ending`` takes what undoes each step that was done."""
    global _running, _comparer
    from . import writer_lease

    # TMPDIR points at the volume in a cell. Keep the socket and the gate off the volume.
    path = Path(ending.enter_context(tempfile.TemporaryDirectory(
        prefix="reads-", dir="/tmp", ignore_cleanup_errors=True))) / read_engine_client.SOCKET_NAME
    engine = CellEngine(path, binary=lambda: binary if os.access(binary, os.X_OK) else None,
                        memory_bytes=MEMORY_BYTES, probe_seconds=0.5)
    comparer = cell_read_compare.Comparer(vault_root, COMMANDS)
    ending.push_async_callback(_stop, engine, comparer)
    read_engine_client.cell_client = read_engine_client.ReadEngineClient(
        path, release=__version__, hard_bound_ms=read_door.ENGINE_LATE_MS, idle_limit=0)
    _running, _comparer = engine, comparer
    writer_lease.get_manager().publish_cell_gate()
    comparer.start()
    engine.start()


async def _stop(engine: CellEngine, comparer: cell_read_compare.Comparer) -> None:
    global _running, _comparer
    comparer.end()  # Before the engine ends, so that its end is never taken for an answer.
    ended = asyncio.ensure_future(asyncio.to_thread(comparer.join))
    try:
        await engine.stop()
    finally:
        try:
            await ended
        finally:
            _running = _comparer = None
            read_engine_client.cell_client = None


def lifespan(inner, vault_root: Path):
    """Only the cell's HTTP worker supervises a child. Jobs and file vaults need none. Python answers every read without it, so
    no fault of it stops the worker's start: the status then says ``start_failed``."""
    global _not_started
    try:
        binary = read_engine_client.engine_binary()
        _not_started = _why_not(binary, vault_root) or "stopped"
    except Exception as error:  # noqa: BLE001 - see above
        _not_started = "start_failed"
        _say_failed("conditions", error)
    if _not_started != "stopped":
        return _forgetting(inner, vault_root) if cell_read_compare.kept_here(vault_root) else inner

    @asynccontextmanager
    async def serving(server):
        global _not_started
        async with inner(server) as state, AsyncExitStack() as ending:
            try:
                _start(ending, binary, vault_root)
            except Exception as error:  # noqa: BLE001 - see above
                _not_started = "start_failed"
                _say_failed("engine", error)
                with suppress(Exception):  # Each step is undone, also after one that fails.
                    await ending.aclose()
            yield state

    return serving


def ask(attempt: read_door.Attempt, command: Any, root: Path, arguments: dict[str, Any], origin: Any) -> dict[str, Any] | None:
    """What the engine answers to this read, or None when it hands the read back. ``attempt`` says which, and why."""
    from . import read_door_serve, request_budget

    engine = _running
    if engine is None or not engine.ready():
        attempt.reason = "engine_unavailable"
        return None
    try:
        result = read_door_serve.serve_cell(attempt, command, root, arguments, origin)
    except read_door_serve.Pass as passed:
        attempt.reason = passed.reason
    except request_budget.ReadBudgetExhausted:
        attempt.reason = "deadline"
    except Exception as error:  # noqa: BLE001 - a failed read has no mutation to retry
        attempt.reason = read_door_serve.fault(error)
        log.warning("cell read returned to Python: %s", type(error).__name__)
    else:
        attempt.served = True
        return result
    return None


def offer(command: Any, vault_root: Path, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Offer one authenticated, read-only MCP call. None resumes ordinary Python dispatch, and while the command is in
    shadow the engine is asked too once that reply has left."""
    engine, comparer = _running, _comparer
    if engine is None or comparer is None or command.name not in COMMANDS:
        return None
    if command.name == "record_memory" and arguments.get("action") != "query":
        return None
    mode = comparer.mode(command.name)
    if mode == "off" or mode == "on" and not engine.ready():
        return None

    from . import (
        call_ledger,
        cloud_origin,
        read_door_control,
        read_door_shadow,
        request_budget,
        reserved_paths,
    )
    from .governance import principal
    from .read_door_ingress import RESTING

    origin, who, root = cloud_origin.current(), principal.effective_principal(), Path(vault_root)
    if origin is None or not cloud_origin.matches(who):
        return None
    if reserved_paths.reserved_preflight(command, arguments) is not None:
        return None
    if mode == "shadow":
        comparer.python_answers(command, root, arguments, origin, who)
        return None
    attempt = read_door.Attempt(command=command.name)
    if not comparer.lets_in(command.name):  # This caller does not wait for an engine that was late again and again.
        attempt.reason = RESTING
        return _by_python(attempt, 0.0)
    try:
        pair = comparer.sample(command, root, arguments, origin, who)
        before = () if pair is None else read_door_shadow.moment(root)
        attempt = read_door.Attempt(command=command.name, sampled=pair is not None)
        budget = request_budget.current()
        if budget is not None:
            attempt.until = time.monotonic() + budget.remaining()
        result = ask(attempt, command, root, arguments, origin)
    finally:
        comparer.ended(command.name, None if attempt.served else attempt.reason)
    took = attempt.elapsed_ms()
    if pair is not None:
        comparer.served(pair, cell_read_compare.Engine(attempt, result, before, took) if attempt.served else None)
    if not attempt.served:
        return _by_python(attempt, took)
    call_ledger.note_implementation("core")
    # Copies, because the comparison reads what a sampled read left. It has written its receipt itself.
    read_door_control.record_cell_read(root, [dict(intent) for intent in attempt.intents if intent["kind"] != "receipt"])
    _span(attempt, "cell.core", took)
    return result


def _by_python(attempt: read_door.Attempt, took: float) -> None:
    from . import call_ledger

    _span(attempt, f"cell.pass.{attempt.reason}", took)
    call_ledger.note_implementation("fallback")


def _span(attempt: read_door.Attempt, name: str, took: float) -> None:
    from . import call_spans

    call_spans.record_span(name, took, {f"{part}_ms": ms for part, ms in attempt.timings.items()}, covers=True)
