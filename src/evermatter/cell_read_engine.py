"""One optional, offline read engine inside the serving cell's HTTP lifespan."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from . import __version__, cloud_cell, read_door, read_engine_client, read_engine_supervisor

log = logging.getLogger(__name__)
# Page and row reads need the request reserve, but no encoder or vector cache.
MEMORY_BYTES = 256 << 20
#: The commands that a cell may read natively. Search and recall stay on Python.
COMMANDS = ("read_memory", "record_memory")  # nosemgrep: ep-word-set -- the commands this protocol ports


class CellEngine(read_engine_supervisor.ReadEngineSupervisor):
    """Keep probes independent of the worker's request pool and the cached readiness proof."""

    answering = False
    #: Why the last probe failed, for instance an engine of another release.
    refused: str | None = None

    def _environment(self) -> dict[str, str]:
        """A cell's TMPDIR lies on the volume. What the child sorts outside its memory is the person's text, and stays off it."""
        return {**super()._environment(), "TMPDIR": "/tmp"}

    def _probe(self) -> dict[str, Any]:
        try:
            return read_engine_client.probe(self.socket_path, timeout=0.5, release=__version__)
        except read_engine_client.EngineFailure as failure:
            self.answering, self.refused = False, failure.reason
            raise

    def _answered(self, found: dict[str, Any]) -> None:
        self.answering = found.get("pid") == self.pid

    def ready(self) -> bool:
        return self.state == "healthy" and self.answering and self.pid is not None


_running: CellEngine | None = None
#: Why this worker supervises no child.
_not_started = "switched_off"


def asked_for() -> bool:
    """Whether any of the three settings asks for something, also one whose value nobody knows."""
    settings = (os.environ.get(cloud_cell.READ_ENGINE_ENV, ""), *map(read_door.setting, COMMANDS))
    return any(value.strip().lower() not in ("", "off") for value in settings)


def status() -> dict[str, Any]:
    """What the settings do in this worker, for the readiness reply. It never decides readiness: Python answers every read."""
    from . import cell_read_comparison

    engine = _running
    if engine is None:
        attached, reason = False, _not_started
    elif engine.ready():
        attached, reason = True, None
    else:
        attached, reason = False, engine.reason or engine.refused or engine.state
    return {"attached": attached, "reason": reason, "comparison": cell_read_comparison.state,
            "commands": {name: read_door.switch(name) for name in COMMANDS}}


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


def lifespan(inner, vault_root: Path):
    """Only the cell's HTTP worker supervises a child. Jobs and file vaults need none."""
    global _not_started
    binary = read_engine_client.engine_binary()
    _not_started = _why_not(binary, vault_root) or "stopped"
    if _not_started != "stopped":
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

