"""``evermatter-door``: the read door's process (design D12).

It runs the worker's own HTTP stack and authentication on a private socket, as a standby that is never promoted, so
it owns no state, warms no model and runs no background work. ``Gate`` is its outermost layer: nothing leaves this
process unless the served flow (``read_door_serve``) finished, and everything else, a refusal included, is a pass that
the worker answers.

The door lives as long as one worker. It waits for the worker's control socket before it builds anything, and it
exits when that link ends; the service manager then starts the next one, with the next worker's settings.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

from . import __version__, read_door

log = logging.getLogger(__name__)

#: How long the door waits between two tries while the worker, the engine or the first lease is not there yet.
WAIT_SECONDS = 0.25
_SAMPLES = 256


class Door:
    """What this process knows about itself: whether it is ready, and what it did with each request."""

    def __init__(self) -> None:
        self.link: Any = None
        self.routes: read_door.Routes | None = None
        self.waiting: str | None = "starting"
        self._started = time.monotonic()
        self._ready_after: float | None = None
        self._lock = threading.Lock()
        self._windows: list[float] = []
        self._passes: Counter[str] = Counter()
        self._served = 0
        self._timings: dict[str, deque[float]] = {}

    # -- readiness ----------------------------------------------------------------------------------------------

    def warm(self) -> None:
        """Serve one read that names no page, through the engine and the filter, before asking for any request."""
        from . import read_door_serve

        while True:
            try:
                read_door_serve.prime()
                routes = read_door_serve.routes()
                break
            except read_door_serve.Pass as reason:
                self.waiting = reason.reason
            except Exception:  # noqa: BLE001 - a door that cannot warm advertises nothing; status names it
                log.warning("the read door did not warm", exc_info=True)
                self.waiting = "error"
            time.sleep(WAIT_SECONDS)
        with self._lock:
            self.routes, self.waiting = routes, None
            self._ready_after = time.monotonic() - self._started
        log.info("event=read_door_ready seconds=%.2f", self._ready_after)

    # -- what the served flow and the gate report -----------------------------------------------------------------

    def oldest_window(self) -> float | None:
        with self._lock:
            return min(self._windows, default=None)

    def window_opened(self, at: float) -> None:
        with self._lock:
            self._windows.append(at)

    def window_closed(self, at: float) -> None:
        with self._lock:
            self._windows.remove(at)

    def finished(self, attempt: read_door.Attempt) -> None:
        with self._lock:
            if attempt.served:
                self._served += 1
                for phase, ms in {**attempt.timings, "wall": attempt.elapsed_ms()}.items():
                    self._timings.setdefault(phase, deque(maxlen=_SAMPLES)).append(ms)
            else:
                self._passes[attempt.reason] += 1

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "release": __version__,
                "waiting": self.waiting,
                "routes": None if self.routes is None else self.routes.as_json(),
                "ready_after_seconds": None if self._ready_after is None else round(self._ready_after, 2),
                "served": self._served,
                "passes": dict(sorted(self._passes.items())),
                "records_dropped": 0 if self.link is None else self.link.dropped,
                "timings_ms": {
                    phase: {"p50": _share(values, 0.5), "p95": _share(values, 0.95), "max": round(max(values), 2)}
                    for phase, values in sorted(self._timings.items())
                },
            }


def _share(values: deque[float], share: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * share))], 2)


#: This process's door. Its counters exist before it serves, and in every other process nobody reads them.
DOOR = Door()


async def _reply(send: Any, status: int, headers: list[tuple[bytes, bytes]], body: bytes = b"") -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-length", str(len(body)).encode("ascii")), *headers]})
    await send({"type": "http.response.body", "body": body})


async def _body(receive: Any) -> bytes | None:
    """The request's whole body, or None when it is larger than the ingress ever holds back."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body.extend(message.get("body", b""))
        if len(body) > read_door.BODY_BYTES:
            return None
        if not message.get("more_body", False):
            return bytes(body)


class Gate:
    """The door's outermost ASGI layer: a served reply leaves whole, and anything else leaves as a pass."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] == read_door.STATUS_PATH:
            await _reply(send, 200, [(b"content-type", b"application/json")], json.dumps(DOOR.status()).encode())
            return
        attempt = read_door.Attempt()
        reply: list[dict[str, Any]] = []
        body = await _body(receive)
        # Only a request the routes name reaches the application, so no write and no other route ever runs here.
        if body is not None and DOOR.routes is not None and DOOR.routes.takes(scope, body):
            reply = await self._attempt(attempt, scope, body, receive)
        if attempt.served and (not reply or reply[0].get("status") != 200):
            attempt.served, attempt.reason = False, "reply_failed"
        if attempt.served and attempt.remaining_ms() < -read_door.SILENCE_MS:
            # The ingress stopped waiting and the worker answers; the receipt over-reports, which is safe.
            attempt.served, attempt.reason = False, "late"
        if not attempt.served:
            DOOR.finished(attempt)
            await _reply(send, 200, [read_door.pass_header(attempt.reason, attempt.elapsed_ms())])
            return
        start = reply[0]
        start["headers"] = [*start.get("headers", ()), (read_door.OUTCOME_HEADER, read_door.SERVED)]
        for message in reply:
            await send(message)
        DOOR.finished(attempt)
        if DOOR.link is not None:
            DOOR.link.record(attempt.intents)

    async def _attempt(
        self, attempt: read_door.Attempt, scope: Any, body: bytes, receive: Any,
    ) -> list[dict[str, Any]]:
        reply: list[dict[str, Any]] = []
        pending = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> dict[str, Any]:
            return pending.pop() if pending else await receive()

        async def collect(message: dict[str, Any]) -> None:
            reply.append(message)

        token = read_door.ATTEMPT.set(attempt)
        try:
            await self.app(scope, replay, collect)
        except Exception:  # noqa: BLE001 - the worker answers whatever failed here
            log.warning("the read door failed on a request", exc_info=True)
            attempt.served, attempt.reason = False, "error"
        finally:
            read_door.ATTEMPT.reset(token)
        return reply


def _exit_with_the_manager() -> None:
    """The manager holds the other end of stdin, so this process never outlives it."""
    while os.read(0, 4096):
        pass
    os._exit(0)


def _end() -> None:
    """The worker's link ended: finish what runs within uvicorn's grace, then exit."""
    os.kill(os.getpid(), signal.SIGTERM)


def _connect(control: Path) -> Any:
    """Wait for the worker of this release, or return None when another release's worker answers."""
    from .read_door_control import Link

    while True:
        try:
            return Link(control, oldest_window=DOOR.oldest_window)
        except OSError:
            time.sleep(WAIT_SECONDS)
        except RuntimeError as error:
            log.warning("the read door does not serve: %s", error)
            return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evermatter-door")
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    from . import local_ingress

    # First, before anything can spawn a child that would inherit it.
    local_ingress.claim_proof_key()
    threading.Thread(target=_exit_with_the_manager, name="read-door-stdin", daemon=True).start()
    control = os.environ.pop(read_door.CONTROL_ENV, None)
    DOOR.waiting = "worker"
    DOOR.link = link = _connect(Path(control)) if control else None
    if link is None:
        return 3
    link.start(_end)
    # The worker grants a lease once it serves the vault's store. Until then nothing here may be served, and a door
    # beside a vault with no store waits here for good, before it loads the server.
    DOOR.waiting = "lease"
    while link.lease is None:
        time.sleep(WAIT_SECONDS)

    from .runtime_resources import (
        bootstrap,
        configure_gil_switch_interval,
        preload_local_dotenv_policy,
    )

    preload_local_dotenv_policy()
    bootstrap()
    configure_gil_switch_interval()
    from . import read_door_serve, runtime_state, server

    runtime_state.join(args.runtime_dir)
    read_door.enter(read_door_serve.dispatch)
    threading.Thread(target=DOOR.warm, name="read-door-warm", daemon=True).start()
    server.run(
        transport="streamable-http", host=args.host, port=args.port, worker_socket=args.socket, standby=True,
    )
    return 0


if __name__ == "__main__":
    # The served flow imports this module by name; it must find this process's `DOOR`, not a second copy.
    from evermatter.read_door_process import main as run

    sys.exit(run())
