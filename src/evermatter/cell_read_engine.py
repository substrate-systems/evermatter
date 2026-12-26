"""One optional, offline read engine inside the serving cell's HTTP lifespan."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from . import __version__, cloud_cell, read_door, read_engine_client, read_engine_supervisor

log = logging.getLogger(__name__)
# Page and row reads need the request reserve, but no encoder or vector cache.
MEMORY_BYTES = 256 << 20


class CellEngine(read_engine_supervisor.ReadEngineSupervisor):
    """Keep probes independent of the worker's request pool and the cached readiness proof."""

    answering = False

    def _probe(self) -> dict[str, Any]:
        try:
            return read_engine_client.probe(self.socket_path, timeout=0.5, release=__version__)
        except read_engine_client.EngineFailure:
            self.answering = False
            raise

    def _answered(self, found: dict[str, Any]) -> None:
        self.answering = found.get("pid") == self.pid

    def ready(self) -> bool:
        return self.state == "healthy" and self.answering and self.pid is not None


_running: CellEngine | None = None


def status() -> str:
    """The child is optional. Its failure must not take the worker's reads and saves out of service."""
    engine = _running
    if engine is None:
        return "absent" if not os.access(read_engine_client.engine_binary(), os.X_OK) else "inactive"
    if engine.state == "healthy" and not engine.ready():
        return "unavailable"
    return engine.state


def lifespan(inner, vault_root: Path):
    """Only the cell's HTTP worker supervises a child. Jobs and file vaults need none."""
    from .vault_store import mode

    binary = read_engine_client.engine_binary()
    if (not cloud_cell.read_engine_enabled() or not sys.platform.startswith("linux")
            or not os.access(binary, os.X_OK) or not mode.store_mode_active(vault_root)):
        return inner

    @asynccontextmanager
    async def serving(server):
        global _running
        from . import writer_lease

        async with inner(server) as state:
            # TMPDIR points at the volume in a cell. Keep the socket and the gate off the volume.
            with tempfile.TemporaryDirectory(prefix="reads-", dir="/tmp") as directory:
                path = Path(directory) / read_engine_client.SOCKET_NAME
                engine = CellEngine(path, binary=lambda: binary if os.access(binary, os.X_OK) else None,
                                    memory_bytes=MEMORY_BYTES, probe_seconds=0.5)
                read_engine_client.cell_client = read_engine_client.ReadEngineClient(
                    path, release=__version__, hard_bound_ms=read_door.ENGINE_LATE_MS, idle_limit=0)
                _running = engine
                try:
                    writer_lease.get_manager().publish_cell_gate()
                    engine.start()
                    yield state
                finally:
                    try:
                        await engine.stop()
                    finally:
                        _running = None
                        read_engine_client.cell_client = None

    return serving


def offer(command: Any, vault_root: Path, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Offer one authenticated, read-only MCP call. None resumes ordinary Python dispatch."""
    engine = _running
    if engine is None or not engine.ready():
        return None
    if command.name != "read_memory" and not (
        command.name == "record_memory" and arguments.get("action") == "query"
    ):
        return None
    if read_door.switch(command.name) != "on":
        return None

    from . import call_ledger, cloud_origin, read_door_control, read_door_serve, request_budget, reserved_paths
    from .governance import principal

    origin = cloud_origin.current()
    if origin is None or not cloud_origin.matches(principal.effective_principal()):
        return None
    if reserved_paths.reserved_preflight(command, arguments) is not None:
        return None
    attempt = read_door.Attempt(command=command.name)
    budget = request_budget.current()
    if budget is not None:
        attempt.until = time.monotonic() + budget.remaining()
    try:
        result = read_door_serve.serve_cell(attempt, command, Path(vault_root), arguments, origin)
    except read_door_serve.Pass as passed:
        log.debug("cell read returned to Python: %s", passed.reason)
    except request_budget.ReadBudgetExhausted:
        log.debug("cell read exhausted its budget")
    except Exception as error:  # noqa: BLE001 - a failed read has no mutation to retry
        log.warning("cell read returned to Python: %s", type(error).__name__)
    else:
        call_ledger.note_implementation("core")
        read_door_control.record_cell_read(vault_root, attempt.intents)
        return result
    call_ledger.note_implementation("fallback")
    return None
