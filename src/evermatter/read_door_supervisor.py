"""Run the read door beside the worker, and advertise its routes to the ingress while it answers.

The door is supervised as the engine is (``read_engine_supervisor``): spawned from the serving release, probed,
restarted with a growing back-off, replaced when the serving release changes. It exits by itself when its worker
does, so each worker gets its own door. Without a door, or while it warms, the ingress sends every request to the
worker.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import os
import socket
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import read_door, read_engine_client
from .read_engine_supervisor import ReadEngineSupervisor

log = logging.getLogger(__name__)

PROBE_SECONDS = 1.0
MODULE = "evermatter.read_door_process"


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.fspath(self._path))


class ReadDoorSupervisor(ReadEngineSupervisor):
    NAME = "door"

    def __init__(
        self,
        runtime_dir: Path,
        *,
        python: Callable[[], str | None],
        command: Callable[[str], list[str]],
        environment: Callable[[], dict[str, str]],
        advertise: Callable[..., None],
        memory_bytes: int,
        **options: Any,
    ):
        """``command`` gives the door module's command line under one interpreter, and ``environment`` the worker's
        environment. ``advertise`` hands the ingress the requests that the door asks for and those that it asks copies
        of, or None for each while no door is ready."""
        # The door waits for its worker as long as that takes, and only a door that answered can fail a probe.
        super().__init__(
            runtime_dir / read_door.SOCKET_NAME, binary=lambda: _path(python()), memory_bytes=memory_bytes,
            **{"probe_seconds": PROBE_SECONDS, "ready_seconds": math.inf, **options},
        )
        self.runtime_dir = runtime_dir
        self._entrypoint, self._child_environment, self._advertise = command, environment, advertise

    def _command(self, binary: Path) -> list[str]:
        return [
            *self._entrypoint(os.fspath(binary)),
            "--socket", os.fspath(self.socket_path), "--runtime-dir", os.fspath(self.runtime_dir),
        ]

    def _environment(self) -> dict[str, str]:
        return read_door.environment(self._child_environment())

    def _probe(self) -> dict[str, Any]:
        connection = _UnixConnection(self.socket_path, 1.0)
        try:
            connection.request("GET", read_door.STATUS_PATH)
            answer = connection.getresponse()
            found = json.loads(answer.read())
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise read_engine_client.EngineFailure("door_unreachable") from error
        finally:
            connection.close()
        if answer.status != 200 or not isinstance(found, dict):
            raise read_engine_client.EngineFailure("door_protocol")
        return found

    async def _watch(self, process: subprocess.Popen, *args: Any) -> str:
        try:
            outcome = await super()._watch(process, *args)
        finally:
            self._advertise(None)
        # A busy machine can bring this end about repeatedly, so the status counts it by its own name.
        return "worker_slow" if outcome == "exited" and process.returncode == read_door.WORKER_SLOW else outcome

    def _answered(self, found: dict[str, Any]) -> None:
        self.reason = found.get("waiting")
        routes, shadowed = (read_door.Routes.from_json(found.get(asked)) for asked in ("routes", "shadowed"))
        if routes is not None and (routes.tools or routes.paths) and not found.get("keeps_samples"):
            # A door of an earlier release, after the worker went back to one: nothing would compare what it serves.
            routes, self.reason = None, "door_keeps_no_samples"
        self._advertise(routes, shadowed, found.get("release"))


def _path(python: str | None) -> Path | None:
    return None if python is None else Path(python)


def attach(manager: Any, directory: Path, *, host: str, port: int) -> None:
    """Give the service manager a door, when a command's switch is on and an engine runs beside it.

    The manager decides once, when it starts, as for the engine: a setting changed later waits for the next start. The
    door runs only while the serving release has an engine, since without one it could answer nothing.
    """
    from . import runtime_resources
    from .read_door_ingress import DoorUpstream

    runtime = manager.runtime
    # An engine may run, so its supervisor already read this policy.
    memory = None if manager.read_engine is None else runtime_resources.resolve_policy().read_door_memory_bytes
    if memory is None or not read_door.commands_in("on", "shadow"):
        return
    manager.ingress.door = upstream = DoorUpstream(directory / read_door.SOCKET_NAME)
    manager.read_door = ReadDoorSupervisor(
        directory,
        python=lambda: manager.serving_python() if manager.read_engine.installed() else None,
        absence=lambda: "no_read_engine",
        # Not `_child_entrypoint`: during a release change that starts a release without a stop protocol by the worker's
        # own bootstrap, and no such release has a door.
        command=lambda python: [python, "-I", "-m", MODULE, "--host", host, "--port", str(port)],
        environment=lambda: runtime._owned_child_environment(None),  # noqa: SLF001 - the worker's own environment
        advertise=upstream.advertise,
        memory_bytes=memory,
    )
    runtime.read_door_control = directory / read_door.CONTROL_SOCKET_NAME
    runtime.outside_worker.register(manager.read_door)


def status(manager: Any) -> dict[str, Any]:
    from .read_door_ingress import rests_after

    if manager.read_door is not None:
        found = manager.read_door.status()
        door = {**(found["door"] or {})}
        for command, reasons in (door.get("on_unproven") or {}).items():
            found["summary"] += f"; {command} is on, and its comparisons in this release name against that: {'; '.join(reasons)}"
            if command not in (door.get("withdrawn") or {}):
                found["summary"] += ". This is a warning: the door serves the command without that evidence"
        for command, gone in (door.get("withdrawn") or {}).items():
            if gone["classes"] == [read_door.STOPPED]:
                found["summary"] += (f"; the comparison of {command} is stopped since {gone['since']}, because its owner asked"
                                     " for that: it runs again once the owner posts the name, and in the next release")
                continue
            why = "its owner asked for that" if gone["classes"] == [read_door.OWNER] else (
                f"a served reply was wrong and a second read confirmed it ({'; '.join(gone['classes'])})")
            until = "the door serves it again once the owner clears it, and the next release begins with it in the shadow"
            if "release" in gone:
                why += f", in release {gone['release']}"
                until = ("this release runs it in the shadow, although its switch says on, until the owner clears it or its own"
                         f" comparisons no longer forbid that ({'; '.join(gone['blocks_a_switch'])})")
            if command in (door.get("withdrawn_unkept") or ()):
                until = "the store did not take that, so a door that starts again serves it"
            found["summary"] += f"; the worker answers {command} since {gone['since']}, because {why}: {until}"
        ingress = manager.ingress.door.status()
        for command, rest in (ingress.get("resting") or {}).items():
            often = "repeated " if rests_after(command) > 1 else ""
            found["summary"] += (
                f"; {command} rests after {often}{rest['reason']}: the worker answers it at once, and the first read after"
                f" {rest['until']} tries the door again")
        # The door keeps what it handed back in shadow, and the ingress what it handed back of the commands that are on.
        handed_back = read_door.most_costly_first([*door.pop("handed_back", ()), *manager.ingress.door.handed_back()])
        return {
            **found, "door": door or None, "handed_back": handed_back, "ingress": ingress,
        }
    if not read_door.commands_in("on", "shadow"):
        reason = "switch"
    elif manager.read_engine is None:
        reason = "no_read_engine"
    else:
        reason = "no_memory_grant"
    return {"state": "off", "reason": reason, "summary": f"door off: {reason}"}
