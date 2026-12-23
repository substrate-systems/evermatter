"""``evermatter-door``: the read door's process (design D10).

It runs the worker's own HTTP stack and authentication on a private socket, as a standby that is never promoted, so
it owns no state, warms no model and runs no background work. ``Gate`` is its outermost layer: nothing leaves this
process unless the served flow (``read_door_serve``) finished, and everything else, a refusal included, is a pass that
the worker answers.

The door lives as long as one worker. It waits for the worker's control socket before it builds anything, and it
exits when that link ends; the service manager then starts the next one, with the next worker's settings. However it
is told to end, it takes no new request, lets the reads that run finish, and leaves between two receipts (``_leave``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__, read_door
from .read_engine_supervisor import STOP_SECONDS

if TYPE_CHECKING:
    from .read_door_shadow import Shadow

log = logging.getLogger(__name__)

#: How long the door waits between two tries while the worker, the engine or the first lease is not there yet.
WAIT_SECONDS = 0.25
_SAMPLES = 256
#: How long the reads that run may go on once the door is told to end: the ingress waits no longer for any of them.
FINISH_SECONDS = (read_door.BUDGET_MS + read_door.SILENCE_MS) / 1000
#: How long the whole end may take, which is less than the manager waits before it kills the door.
LEAVE_SECONDS = STOP_SECONDS - 0.3


class Door:
    """What this process knows about itself: whether it is ready, and what it did with each request."""

    def __init__(self) -> None:
        self.link: Any = None
        self.routes: read_door.Routes | None = None
        #: The requests this door wants copies of, and where it keeps what became of them. None without a shadow.
        self.shadowed: read_door.Routes | None = None
        self.shadow: Shadow | None = None
        #: The commands that are on although their shadow forbids it, each with the reasons.
        self.on_unproven: dict[str, list[str]] = {}
        self.waiting: str | None = "starting"
        #: The vault whose reads this process serves, once it may serve any.
        self.vault: Path | None = None
        self._ending = False
        self._running = 0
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
                from . import read_door_shadow, vault

                routes, shadowed = read_door_serve.routes(), None
                shadow: Shadow | None = read_door_shadow.Shadow(vault.resolve_vault())
                against = {command: shadow.against(command) for command in read_door.commands_in("on")}
                if read_door.commands_in("shadow"):
                    shadowed = read_door_serve.shadowed()
                else:
                    shadow.close()
                    shadow = None
                break
            except read_door_serve.Pass as reason:
                self.waiting = reason.reason
            except Exception as error:  # noqa: BLE001 - a door that cannot warm advertises nothing; status names it
                fault = read_door_serve.fault(error)
                if self.waiting != fault:  # the log names a fault once, the status for as long as it lasts
                    log.warning("the read door did not warm: %s", fault, exc_info=True)
                self.waiting = fault
            time.sleep(WAIT_SECONDS)
        with self._lock:
            if self._ending:
                return
            self.routes, self.shadowed, self.shadow, self.waiting = routes, shadowed, shadow, None
            self.on_unproven = {command: reasons for command, reasons in against.items() if reasons}
            self._ready_after = time.monotonic() - self._started
        if self.on_unproven:
            log.warning("event=read_door_on_unproven commands=%s", json.dumps(self.on_unproven))
        log.info("event=read_door_ready seconds=%.2f", self._ready_after)

    # -- the reads that run -----------------------------------------------------------------------------------------

    def takes(self, scope: Any, body: bytes | None) -> bool:
        """Whether this door answers the request. One that it takes runs until ``finished``."""
        with self._lock:
            taken = body is not None and self.routes is not None and self.routes.command(scope, body) is not None
            self._running += taken
        return taken

    def close(self) -> None:
        """Take no request from now on."""
        with self._lock:
            self._ending, self.routes, self.shadowed, self.waiting = True, None, None, "ending"

    def idle(self) -> bool:
        with self._lock:
            return self._running == 0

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

    def finished(self, attempt: read_door.Attempt, *, taken: bool) -> None:
        with self._lock:
            self._running -= taken
            if attempt.served:
                self._served += 1
                for phase, ms in {**attempt.timings, "wall": attempt.elapsed_ms()}.items():
                    self._timings.setdefault(phase, deque(maxlen=_SAMPLES)).append(ms)
            else:
                self._passes[attempt.reason] += 1

    def status(self) -> dict[str, Any]:
        counted = {} if self.shadow is None else self.shadow.summary()
        with self._lock:
            return {
                "release": __version__,
                "waiting": self.waiting,
                "routes": None if self.routes is None else self.routes.as_json(),
                "shadowed": None if self.shadowed is None else self.shadowed.as_json(),
                "shadow": counted,
                "on_unproven": self.on_unproven,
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
            found = await asyncio.to_thread(DOOR.status)
            await _reply(send, 200, [(b"content-type", b"application/json")], json.dumps(found).encode())
            return
        copy = read_door.header(scope, read_door.SHADOW_HEADER)
        if copy is not None:
            await self._shadow(scope, receive, send, *copy.decode("ascii").split())
            return
        attempt = read_door.Attempt()
        reply: list[dict[str, Any]] = []
        body = await _body(receive)
        # Only a request the routes name reaches the application, so no write and no other route ever runs here.
        taken = DOOR.takes(scope, body)
        try:
            if taken:
                reply = await self._attempt(attempt, scope, body, receive)
            if not attempt.served:
                await _reply(send, 200, [read_door.pass_header(attempt.reason, attempt.elapsed_ms())])
                return
            start = reply[0]
            start["headers"] = [*start.get("headers", ()), (read_door.OUTCOME_HEADER, read_door.SERVED)]
            for message in reply:
                await send(message)
        finally:
            DOOR.finished(attempt, taken=taken)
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
        if attempt.served and (not reply or reply[0].get("status") != 200):
            attempt.served, attempt.reason = False, "reply_failed"
        if attempt.served and sum(len(message.get("body", b"")) for message in reply) > read_door.REPLY_BYTES:
            # Close to the limit only, so with a receipt that over-reports: `read_door_serve` passes before it writes one.
            attempt.served, attempt.reason = False, "reply_too_large"
        if attempt.served and attempt.remaining_ms() < -read_door.SILENCE_MS:
            # The ingress stopped waiting and the worker answers; the receipt over-reports, which is safe.
            attempt.served, attempt.reason = False, "late"
        return reply

    async def _shadow(self, scope: Any, receive: Any, send: Any, copy: str, length: str, first: str | None = None) -> None:
        """Answer one copy as if this door served it, compare the reply with the worker's, and keep the result.

        A difference beside a change that may explain it is kept as not compared, and the ingress asks both once more.
        That copy names the ``first`` one, whose result it replaces if the two replies could be compared this time. Only
        a served read is repeated, so never a write.
        """
        from . import media_brakes, read_door_serve, read_door_shadow, vault

        attempt = read_door.Attempt(shadow=True)
        body, rest = await read_door_shadow.received(receive, int(length))
        command = None if DOOR.shadowed is None else DOOR.shadowed.command(scope, body)
        if command is None or DOOR.shadow is None:
            await _reply(send, 503, [read_door.pass_header("door_not_ready", attempt.elapsed_ms())])
            return
        root = vault.resolve_vault()
        arguments, before, reply = read_door_shadow.asked(scope, body), read_door_shadow.moment(root), []
        if media_brakes.short_of_memory():
            attempt.reason = "memory"
        elif scope["path"] != "/mcp":
            attempt.reason = read_door_serve.unserved_surface(command, arguments)
        else:
            # The application may listen for the caller's end while it answers. A copy has no caller.
            reply = await self._attempt(attempt, scope, body, asyncio.Event().wait)
        took = attempt.elapsed_ms()
        worker = await rest()
        # What decides a release may move as well as the store does.
        moved = read_door_shadow.moved(before, read_door_shadow.moment(root), worker) or attempt.reason.endswith("_moved")

        def settle() -> bool:
            """Keep the result. True when both are to read once more."""
            compared, marks, canary = None, None, read_door.is_canary(body)
            let_in = worker is not None and worker.status is not None and worker.status not in read_door.NOT_LET_IN
            reads: list[read_door_shadow.Read] = []
            tallies = [read_door_shadow.Tally(told, why, count)
                       for told, why, count in (() if worker is None else worker.unasked)]
            if attempt.served or attempt.kept_back and let_in:
                compared, marks = self._compare(attempt, reply, worker, copy)
                if compared is not None:
                    compared = read_door_shadow.settled(
                        compared, moved=moved, marked=marks is not None, again=first is not None)
            # Then the first copy's row stands. It says that the read was not compared.
            stands = first is not None and (compared is None or compared.verdict not in read_door_shadow.JUDGED)
            if stands:
                pass
            elif attempt.served or attempt.owners and (let_in or worker is None):
                asked_for, digest = read_door_shadow.named(command, arguments)
                reads.append(read_door_shadow.Read(
                    command, copy=copy, reason=None if attempt.served else attempt.reason, compared=compared,
                    canary=canary, moved=moved,
                    request=asked_for if compared is not None and compared.classes else None, input=digest,
                    worker_ms=None if worker is None else worker.ms, door_ms=took, timings=attempt.timings or None))
            elif let_in:
                # Without the worker's word for that, this may be the request of a caller with no login at all.
                tallies.append(read_door_shadow.Tally(command, attempt.reason, canary=canary))
            if worker is not None and time.monotonic() - worker.ended > read_door.SETTLE_SECONDS:
                raise TimeoutError("the ingress counted this read as one the door did not answer")
            DOOR.shadow.keep(reads, tallies, instead_of=None if stands else first)
            return first is None and compared is not None and read_door_shadow.asks_again(compared)

        try:
            repeat = await asyncio.to_thread(settle)
        except Exception:  # noqa: BLE001 - the ingress counts what was not kept
            log.warning("the read door kept no result of a shadowed read", exc_info=True)
            await _reply(send, 500, [read_door.pass_header("error", took)])
            return
        await _reply(send, 200, [
            read_door.pass_header(read_door.AGAIN, took) if repeat
            else (read_door.OUTCOME_HEADER, read_door.SERVED) if attempt.served
            else read_door.pass_header(attempt.reason, took)])

    @staticmethod
    def _compare(attempt: read_door.Attempt, reply: list[dict[str, Any]], worker: Any, copy: str) -> tuple[Any, Any]:
        """The judge's verdict on this door's reply, or on what it kept back when it handed the read back; or why there
        was nothing to compare with. And the marks of what both reads leave to record."""
        from . import reply_judge
        from .read_door_shadow import Compared, compare, handed_back

        if worker is None or not worker.whole:
            return Compared("worker_unfinished"), None
        if worker.size > read_door.REPLY_BYTES:
            return Compared("worker_reply_too_large"), None
        if worker.status in read_door.NOT_LET_IN:
            # The door released a read to a caller whom the worker refused.
            return Compared("differs", (reply_judge.GOVERNANCE, f"$.status.{worker.status}:value")), None
        if worker.status != 200:
            return Compared("worker_failed"), None
        left = None if DOOR.link is None else DOOR.link.marks(copy)
        ours = [read_door.mark({name: value for name, value in intent.items() if name not in ("request_id", "client")})
                for intent in attempt.intents if intent["kind"] != "call"]
        marks = None if left is None else (left, ours)
        body = b"".join(message.get("body", b"") for message in reply if message["type"] == "http.response.body")
        try:
            if not attempt.served:
                return handed_back(worker.body, left, attempt.kept_back), marks
            return compare(worker.body, body, marks, attempt.kept_back), marks
        except ValueError:
            return Compared("unreadable"), marks


def _exit_with_the_manager() -> None:
    """The manager holds the other end of stdin, so this process never outlives it."""
    while os.read(0, 4096):
        pass
    _end()


_ENDING = threading.Lock()


def _end(status: int = 0) -> None:
    """End this process: the manager or the worker is gone, or a signal said so. Never returns.

    ``status`` is what the manager reads: ``read_door.WORKER_SLOW`` for a worker that is only busy.

    A process that ends inside an append leaves a receipt that is written and not counted, and every later receipt of
    the vault is refused. So nothing else ends a door that serves.
    """
    with _ENDING:  # The first caller ends the process while any other waits.
        started = time.monotonic()
        DOOR.close()
        while not DOOR.idle() and time.monotonic() - started < FINISH_SECONDS:
            time.sleep(0.01)
        _leave(started + LEAVE_SECONDS, status)


def _leave(deadline: float, status: int) -> None:
    """Exit under the receipt lock, so that no append of this process is half done, and tell the worker so. Without the
    lock by ``deadline`` it exits as a killed door does, and the worker checks the receipts."""
    if DOOR.vault is not None:
        from .governance import receipts

        try:
            with receipts.exclusive_sequence(DOOR.vault, deadline=deadline):
                _exit(status)
        except Exception:  # noqa: BLE001 - the manager kills what does not leave in time
            log.warning("the read door left without its receipt lock", exc_info=True)
    _exit(status, goodbye=DOOR.vault is None)


def _exit(status: int, *, goodbye: bool = True) -> None:
    if goodbye and DOOR.link is not None:
        DOOR.link.goodbye()
    os._exit(status)


def _end_on_a_signal(*_: Any) -> None:
    # Another thread: this one may hold the receipt lock, which it could then take again in the middle of an append.
    threading.Thread(target=_end, name="read-door-end").start()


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


class _Child(subprocess.Popen):
    """A child of the door. Only the door's own records read asks who holds the lease, so no child gets the settings
    for that, whether its starter names an environment or not."""

    def __init__(self, *args: Any, env: Mapping[str, str] | None = None, **settings: Any) -> None:
        from .writer_lease import without_lease_authority

        super().__init__(*args, env=without_lease_authority(os.environ if env is None else env), **settings)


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
    subprocess.Popen = _Child  # type: ignore[misc] -- `run` and asyncio start their children through this name too
    # Uvicorn takes both while it runs, stops the server, and then raises the signal here.
    for sent in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sent, _end_on_a_signal)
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
    from . import read_door_serve

    read_door.enter(read_door_serve.dispatch)  # before anything that could call the lease coordinator
    from . import runtime_state, server, vault

    runtime_state.join(args.runtime_dir)
    DOOR.vault = vault.resolve_vault()
    threading.Thread(target=DOOR.warm, name="read-door-warm", daemon=True).start()
    try:
        server.run(
            transport="streamable-http", host=args.host, port=args.port, worker_socket=args.socket, standby=True,
        )
    except Exception:  # noqa: BLE001 - its end is the same as any other, and only this names the cause
        log.exception("the read door's server failed")
    finally:
        _end()
    return 0


if __name__ == "__main__":
    # The served flow imports this module by name; it must find this process's `DOOR`, not a second copy.
    from evermatter.read_door_process import main as run

    sys.exit(run())
