"""The read door's contract: what the service manager, the ingress, the worker and the door itself share.

``evermatter-door`` is a process of its own beside the worker (design D12). It answers an owner's page reads and
records queries through the Rust read engine. The ingress offers it a matching request first. The door either serves
the request whole or *passes*: it writes nothing, and the ingress sends the same request to the worker, which answers
it as if no door existed. So a door that is off, warming, busy or gone costs the caller time at most, never an answer.

This module imports nothing heavy: the manager and the ingress load it too. The process is ``read_door_process``, the
served flow ``read_door_serve`` and the link to the worker ``read_door_control``.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

#: The commands a door can serve, each with its own switch (``switch``).
COMMANDS = ("read_memory", "record_memory")  # nosemgrep: ep-word-set -- the commands this protocol ports
_SWITCH_PREFIX = "EVERMATTER_READ_DOOR_"
_SWITCH_MODES = frozenset({"off", "shadow", "on"})  # nosemgrep: ep-word-set -- the setting's own closed set of values
#: Where the worker listens for its door. Only the service manager sets it, and only while it supervises a door.
CONTROL_ENV = "EVERMATTER_READ_DOOR_CONTROL"
SOCKET_NAME = "read-door.sock"
CONTROL_SOCKET_NAME = "door-control.sock"
#: The door's own route on its private socket: its readiness, its routes and its counters.
STATUS_PATH = "/internal/read-door"

#: What the door says about a request it was offered: ``served``, or ``pass <reason> <ms>``. The ingress puts the
#: second form on the request it then sends to the worker, whose ledger row records it.
OUTCOME_HEADER = b"x-evermatter-internal-door"
SERVED = b"served"

#: What a request may take in the door. Past it, and ``SILENCE_MS`` more, the ingress stops waiting.
BUDGET_MS = 1000
SILENCE_MS = 200
#: How long past its own part of the budget the engine may answer before the door gives it up.
ENGINE_LATE_MS = 100
#: The largest request body the ingress holds back for a door; a larger one goes straight to the worker.
BODY_BYTES = 64 * 1024
#: How many requests the door serves at a time: its share of the store's readers.
SLOTS = 2


def switch(command: str) -> str:
    """``off`` (default), ``shadow`` or ``on`` for one command. Any other value is off."""
    value = os.environ.get(f"{_SWITCH_PREFIX}{command.upper()}", "").strip().lower() or "off"
    return value if value in _SWITCH_MODES else "off"


def served_commands() -> tuple[str, ...]:
    """The commands a door answers. ``shadow`` compares and never answers, and no comparison runs yet."""
    return tuple(command for command in COMMANDS if switch(command) == "on")


@dataclass(frozen=True)
class Routes:
    """The requests a ready door asks for: MCP tools by their public name, and REST paths."""

    tools: frozenset[str]
    paths: frozenset[str]

    def may_take(self, scope: dict[str, Any]) -> bool:
        """Whether the body is worth reading: decided on the method and the path alone."""
        path = scope.get("path")
        return scope.get("method") == "POST" and (path in self.paths or path == "/mcp" and bool(self.tools))

    def takes(self, scope: dict[str, Any], body: bytes) -> bool:
        if not self.may_take(scope):
            return False
        if scope["path"] in self.paths:
            return True
        try:
            call = json.loads(body)
        except ValueError:
            return False
        params = call.get("params") if isinstance(call, dict) and call.get("method") == "tools/call" else None
        name = params.get("name") if isinstance(params, dict) else None
        return isinstance(name, str) and name in self.tools

    def as_json(self) -> dict[str, list[str]]:
        return {"tools": sorted(self.tools), "paths": sorted(self.paths)}

    @classmethod
    def from_json(cls, value: Any) -> Routes:
        found = value if isinstance(value, dict) else {}
        return cls(*(frozenset(str(name) for name in found.get(key) or ()) for key in ("tools", "paths")))


@dataclass
class Attempt:
    """One request in the door, from its first byte to its outcome."""

    started: float = field(default_factory=time.monotonic)
    #: True once the reply may leave: every check passed and the receipt, if one was due, is committed.
    served: bool = False
    reason: str = "not_dispatched"
    #: What the worker records for this request, handed over only after its reply left.
    intents: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    def elapsed_ms(self) -> float:
        return (time.monotonic() - self.started) * 1000

    def remaining_ms(self) -> float:
        return BUDGET_MS - self.elapsed_ms()


#: The request this context serves in the door process; None in every other process.
ATTEMPT: ContextVar[Attempt | None] = ContextVar("evermatter_read_door_attempt", default=None)

#: Why the door passed the request this context serves in the worker, as the span its ledger row carries.
PASSED: ContextVar[dict[str, Any] | None] = ContextVar("evermatter_read_door_passed", default=None)
_PASS = re.compile(rb"pass ([a-z_]{1,40}) ([0-9]{1,6}(?:\.[0-9])?)")  # nosemgrep: ep-word-regex -- the header's own form


def pass_header(reason: str, ms: float) -> tuple[bytes, bytes]:
    return OUTCOME_HEADER, f"pass {reason} {ms:.1f}".encode("ascii")


def pass_reason(value: bytes) -> str | None:
    found = _PASS.fullmatch(value)
    return None if found is None else found[1].decode("ascii")


class PassNoted:
    """The worker's outermost ASGI layer while it has a door: it keeps why the door passed a request."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        values = [value for name, value in scope.get("headers") or () if name == OUTCOME_HEADER]
        found = _PASS.fullmatch(values[0]) if len(values) == 1 else None
        if found is None:
            await self.app(scope, receive, send)
            return
        # The door's time ended before this worker's clock started, so the row's total does not hold it.
        token = PASSED.set({"name": f"door.pass.{found[1].decode()}", "ms": float(found[2])})
        try:
            await self.app(scope, receive, send)
        finally:
            PASSED.reset(token)


_dispatcher: Callable[..., Any] | None = None


def enter(dispatch: Callable[..., Any]) -> None:
    """Declare this process the door. Every command it is asked for goes to ``dispatch``, never to a leaf."""
    global _dispatcher
    _dispatcher = dispatch


def in_door() -> bool:
    return _dispatcher is not None


def command_dispatcher() -> Callable[..., Any]:
    """What the MCP and REST surfaces dispatch a command through: the door's own dispatcher inside the door, else
    the worker's, read from its module on every call."""
    if _dispatcher is not None:
        return _dispatcher
    from . import writer_lease

    return writer_lease.invoke_command
