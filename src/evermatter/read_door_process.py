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
import contextlib
import dataclasses
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__, read_door
from .read_engine_supervisor import STOP_SECONDS

if TYPE_CHECKING:
    from .read_door_shadow import Shadow

log = logging.getLogger(__name__)

#: How long the door waits between two tries while the worker, the engine or the first lease is not there yet.
WAIT_SECONDS = 0.25
#: A door that no read reached for this long rehearses once more (``read_door_serve.rehearse_again``).
IDLE_SECONDS = 60.0
#: How many reads of each command and end the times in the status come from.
_SAMPLES = 128
#: The end of a read whose reply left.
_LEFT = read_door.SERVED.decode("ascii")
#: The pass of a read whose command this door leaves to the worker.
WITHDRAWN = "withdrawn"
#: The pass of every read that an ingress offers which compares no served reply (``read_door.COMPARES_HEADER``), and what
#: the status says of each command that is on then.
UNCOMPARED = "launcher_compares_nothing"
REFRESH = ("the launcher is older than this door and compares no served reply, so the worker answers every read: refresh the"
           " launcher")
#: What a door waits for that cannot read which commands those are. It serves none of them meanwhile.
UNREADABLE = "withdrawals_unreadable"
#: How long the reads that run may go on once the door is told to end. The ingress waits no longer for one with the
#: ordinary budget. A search, a recall or a read with a longer limit, while the worker is slow, is cut off after that, as
#: by a door that died, and the worker answers it: the manager does not wait for their whole budget.
FINISH_SECONDS = (read_door.BUDGET_MS + read_door.SILENCE_MS) / 1000
#: How long the whole end may take, which is less than the manager waits before it kills the door.
LEAVE_SECONDS = STOP_SECONDS - 0.3
#: What the end keeps of that time for the receipt lock.
LOCK_SECONDS = 0.2
#: How long a door that ends because its worker is busy waits for the worker to take the records of its replies. Nobody
#: waits for that end, and no door serves beside such a worker.
BUSY_SECONDS = 30.0


#: What a reply says somewhere when it is an error. Text of a page holds these quotes only behind a backslash.
_ERROR = re.compile(rb'"isError"\s*:\s*true|"error"\s*:')  # nosemgrep: ep-word-regex -- the protocol's own member names
#: How many replies wait for the worker's second answer at most: the copies of recalls and those of the other commands
#: that the ingress sends at a time, and one sample.
HELD_REPLIES = 17
#: How long a copy waits before it is read, and again before it is compared, for a moment in which the door serves no
#: caller. Both take the interpreter that a caller's read needs at each step, and nobody waits for them.
QUIET_SECONDS = 1.0
#: What the status counts of the comparisons and of the times stands for this many times as long as the count took of a
#: processor. While a thread counts, no read in this process goes on. The manager asks once a second, so a count that would
#: stand for less than that is made anew for every status.
COUNTED_FOR = 50


@dataclass(frozen=True)
class Served:
    """A reply of this door's, kept until the worker has answered the same request."""

    attempt: read_door.Attempt
    reply: list[dict[str, Any]]
    #: What the store's files were just before the read, and how long the door took.
    before: tuple[Any, ...]
    took: float
    #: Whether the worker's first answer told of failed saves differently.
    notice: bool = False


class Door:
    """What this process knows about itself: whether it is ready, and what it did with each request."""

    def __init__(self) -> None:
        self.link: Any = None
        self.routes: read_door.Routes | None = None
        #: The requests this door wants copies of. None without a command in the shadow.
        self.shadowed: read_door.Routes | None = None
        #: Where it keeps what became of each comparison. None until the door is warm.
        self.shadow: Shadow | None = None
        #: The replies that wait for their comparison, by the id of their copy: a served one until the worker was asked, and
        #: one that the worker answered from an earlier map until it was asked without that map.
        self._held: OrderedDict[str, Served] = OrderedDict()
        #: The commands that this release's door leaves to the worker: where a served reply was wrong, and since when.
        #: The shadow's store keeps them for the next door, once it is there and takes them. One that an earlier
        #: ``release`` left to the worker runs in the shadow here, although its switch says on (``_held_over``).
        self.withdrawn: dict[str, dict[str, Any]] = {}
        self._unkept: set[str] = set()
        #: Held while one of them is written or taken out, so that both places say the same.
        self._deciding = threading.Lock()
        #: Whether the ingress said with its last offer that it compares served replies (``read_door.COMPARES_HEADER``).
        self._compares = True
        self.waiting: str | None = "starting"
        #: The vault whose reads this process serves, once it may serve any.
        self.vault: Path | None = None
        self._ending = False
        self._running = 0
        #: When the last read or rehearsal in this door ended.
        self._used = self._started = time.monotonic()
        self._ready_after: float | None = None
        #: What became of the engine's listing of the vault's folders at the start (``read_door_serve.prime``), or since
        #: then (``rehearse_again``).
        self.listing: str | None = None
        self._lock = threading.Lock()
        self._ended = threading.Condition(self._lock)
        self._windows: list[float] = []
        self._passes: Counter[str] = Counter()
        self._served = 0
        #: The last count for the status: of which store, how long it stands, and what it found (``_count``).
        self._counted: tuple[Shadow | None, float, dict[str, Any]] | None = None
        #: How long the parts of the last reads took, by command and end: ``served``, or why the door passed.
        self._spent: dict[tuple[str, str], deque[dict[str, float]]] = {}

    # -- readiness ----------------------------------------------------------------------------------------------

    def warm(self) -> None:
        """Serve one read that names no page, through the engine and the filter, before asking for any request."""
        from . import read_door_serve

        while True:
            try:
                listing = read_door_serve.prime()
                from . import read_door_shadow, vault

                shadow = None
                try:
                    shadow = read_door_shadow.Shadow(vault.resolve_vault())
                    on = read_door.commands_in("on")
                    # The switch of any other command keeps the engine from its callers already.
                    withdrawn = {command: gone for command, gone in shadow.withdrawn().items()
                                 if command in on or "release" not in gone}
                except Exception as error:
                    if shadow is not None:  # each try opens it anew
                        shadow.close()
                    if self.waiting != UNREADABLE:
                        log.warning("the read door cannot read what it gave back to the worker: %s", error)
                    raise read_door_serve.Pass(UNREADABLE) from error
                held_over = _held_over(withdrawn)
                routes = read_door_serve.routes(held_over)
                shadowed = read_door_serve.shadowed(held_over) if held_over or read_door.commands_in("shadow") else None
                unproven = {command: why for command, why in _unproven(shadow).items() if command not in held_over}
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
            self.withdrawn, self.listing = withdrawn, listing
            self._ready_after = time.monotonic() - self._started
        if withdrawn:
            log.warning("event=read_door_still_withdrawn commands=%s", json.dumps(withdrawn))
        if unproven:
            log.warning("event=read_door_on_unproven commands=%s", json.dumps(unproven))
        log.info("event=read_door_ready seconds=%.2f", self._ready_after)

    def stay_warm(self) -> None:
        """Rehearse whenever no read came for a while, until this door ends."""
        from . import read_door_serve

        while not self._ending:
            time.sleep(max(WAIT_SECONDS, self._used + IDLE_SECONDS - time.monotonic()))
            if self._ending or time.monotonic() - self._used < IDLE_SECONDS:
                continue
            try:
                read_door_serve.rehearse_again()
            except Exception:  # noqa: BLE001 - only a warm-up; the next one comes in a minute
                log.warning("the read door could not rehearse", exc_info=True)
            self._used = time.monotonic()

    # -- the reads that run -----------------------------------------------------------------------------------------

    def takes(self, attempt: read_door.Attempt, scope: Any, body: bytes | None, *, compares: bool) -> bool:
        """Whether this door answers the request. One that it takes runs until ``finished``. ``compares`` says whether the
        ingress that offers it compares served replies: only then can this door learn that it serves a wrong one."""
        with self._lock:
            command = None if body is None or self.routes is None else self.routes.command(scope, body)
            self._compares = compares
            reason = UNCOMPARED if not compares else WITHDRAWN if command in self.withdrawn else None
            taken = command is not None and reason is None
            self._running += taken
        if command is not None and reason is not None:
            attempt.reason = reason
        return taken

    def withdraw(self, command: str, classes: list[str]) -> bool:
        """Leave every read of the command to the worker for the rest of this release, or until ``serve_again``. The next
        release begins with it in the shadow. A door starts again without anybody's doing, so its end changes nothing
        here. No read tries whether the engine is right again: what it says about one page says nothing about the others.
        The result says whether the next door will know it: this one stops at once either way."""
        since = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock:
            held_over = command in _held_over(self.withdrawn)
            new = held_over or command not in self.withdrawn
            if new:
                self.withdrawn[command] = {"classes": classes, "since": since}
                self._unkept.add(command)
            if held_over:
                self._route()
        if new:
            log.warning("event=read_door_withdrew command=%s classes=%s since=%s", command, json.dumps(classes), since)
        try:
            self._keep_withdrawn()
        except Exception:  # noqa: BLE001 - this door knows it all the same, and each status tries to keep it again
            log.warning("the read door could not keep that it gave %s back", command, exc_info=True)
        return command not in self._unkept

    def _route(self) -> None:
        """Ask for the requests anew, once a command is held over no longer. The caller holds the lock."""
        from . import read_door_serve

        if self.routes is not None:
            held_over = _held_over(self.withdrawn)
            self.routes, self.shadowed = read_door_serve.routes(held_over), read_door_serve.shadowed(held_over)

    def _prove(self) -> None:
        """Serve a command that an earlier release gave back, once this release's own comparisons let it return. Its reads
        run in the shadow until then."""
        with self._lock:
            held_over = _held_over(self.withdrawn)
        for command in held_over:
            if not self.shadow.against_return(command):
                self.serve_again(command, because="its_own_comparisons")

    def _keep_withdrawn(self) -> None:
        """Write what the store does not have yet, for the next door."""
        with self._deciding:
            with self._lock:
                unkept = {command: self.withdrawn[command] for command in self._unkept}
            for command, gone in unkept.items():
                self.shadow.withdraw(command, gone["since"], gone["classes"])
                self._unkept.discard(command)

    def decide(self, asked: list[str]) -> int:
        """What the service's owner posts, at once and without a restart: ``withdraw <command>`` leaves a command that is
        on to the worker, and its name alone has a withdrawn one served again. The HTTP status for it, as for
        ``serve_again``: 503 asks for the same call again."""
        match asked:
            case ["withdraw", command]:
                if self.shadow is None:
                    return 503  # it serves nothing yet, and would forget this once it reads the store
                if command not in read_door.commands_in("on"):
                    return 404
                return 200 if self.withdraw(command, [read_door.OWNER]) else 503
            case [command]:
                return self.serve_again(command)
        return 404

    def serve_again(self, command: str, because: str = read_door.OWNER) -> int:
        """Serve a withdrawn command again, as its owner asks, or as ``_prove`` found for one of an earlier release. The
        HTTP status for that: 404 when it is not withdrawn, and 503 when nothing changed, because the store is not open
        yet or does not take it."""
        if self.shadow is None:
            return 503
        with self._deciding:
            gone = self.withdrawn.get(command)
            if gone is None or because != read_door.OWNER and "release" not in gone:
                return 404
            try:
                self.shadow.serve_again(command)
            except Exception:  # noqa: BLE001 - the next door would leave it to the worker, so this one does too
                if because == read_door.OWNER:  # each status tries the other, so the log would never end
                    log.warning("the read door could not take back that it gave %s back", command, exc_info=True)
                return 503
            with self._lock:
                if self.withdrawn.get(command) is not gone:
                    return 503  # given back anew meanwhile, which the store hears of next
                self._unkept.discard(command)
                del self.withdrawn[command]
                if "release" in gone:
                    self._route()
        log.warning("event=read_door_serves_again command=%s because=%s", command, because)
        return 200

    def close(self) -> None:
        """Take no request from now on."""
        with self._lock:
            self._ending, self.routes, self.shadowed, self.waiting = True, None, None, "ending"

    def idle(self) -> bool:
        with self._lock:
            return self._running == 0

    def quiet(self) -> float:
        """Wait until the door serves no caller, or for ``QUIET_SECONDS``. How long that took, in seconds."""
        began = time.monotonic()
        with self._ended:
            self._ended.wait_for(lambda: self._running == 0, QUIET_SECONDS)
        return time.monotonic() - began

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
            self._used = time.monotonic()

    def hold(self, copy: str, served: Served) -> None:
        """Keep a reply for its comparison. One that nobody asks for makes room for the later ones."""
        with self._lock:
            self._held[copy] = served
            while len(self._held) > HELD_REPLIES:
                self._held.popitem(last=False)

    def held(self, copy: str) -> Served | None:
        """The reply that is kept under this id, which leaves this door with it."""
        with self._lock:
            return self._held.pop(copy, None)

    def finished(self, attempt: read_door.Attempt, *, taken: bool) -> None:
        with self._lock:
            self._running -= taken
            self._ended.notify_all()
            if attempt.served:
                self._served += 1
            else:
                self._passes[attempt.reason] += 1
            if attempt.command is not None:
                end = _LEFT if attempt.served else attempt.reason
                self._spent.setdefault((attempt.command, end), deque(maxlen=_SAMPLES)).append(
                    {**attempt.timings, "wall": sum(attempt.timings.values())})

    def _count(self) -> dict[str, Any]:
        """What the status says of the comparisons and of the times: counted now, or a while ago (``COUNTED_FOR``)."""
        shadow, now = self.shadow, time.monotonic()
        if self._counted is not None:
            of, until, found = self._counted
            if of is shadow and now < until:
                return found
        began = time.thread_time()
        if shadow is not None:
            self._prove()
        with self._lock:
            spent = {ended: list(reads) for ended, reads in sorted(self._spent.items())}
        found = {
            "shadow": {} if shadow is None else shadow.summary(),
            "handed_back": [] if shadow is None else shadow.handed_back(),
            "unproven": {} if shadow is None else _unproven(shadow),
            "returning": {} if shadow is None else {
                command: shadow.against_return(command) for command in read_door.commands_in("on")},
            # Of the replies that left, whatever their command, and then of every end of each command.
            "timings_ms": _parts([read for (_, end), reads in spent.items() if end == _LEFT for read in reads]),
            "spent_ms": [{"command": command, "end": end, "reads": len(reads), "parts": _parts(reads)}
                         for (command, end), reads in spent.items()],
        }
        stands = COUNTED_FOR * (time.thread_time() - began)
        self._counted = shadow, now + (stands if stands >= 1 else 0.0), found
        return found

    def status(self) -> dict[str, Any]:
        if self._unkept:
            with contextlib.suppress(Exception):  # the log has the first failure
                self._keep_withdrawn()
        counted = self._count()
        returning, unproven = counted["returning"], counted["unproven"]
        with self._lock:
            # The reasons of a command that runs in the shadow until they are gone stand beside what gave it back.
            withdrawn = {command: {**gone, "blocks_a_switch": returning.get(command, [])} if "release" in gone else gone
                         for command, gone in self.withdrawn.items()}
            unproven = {command: why for command, why in unproven.items() if "release" not in self.withdrawn.get(command, ())}
            if not self._compares:
                # Under the one name that an older launcher prints in the service's status, too.
                unproven = {command: [REFRESH, *unproven.get(command, ())] for command in read_door.commands_in("on")}
            return {
                "release": __version__,
                "waiting": self.waiting,
                "routes": None if self.routes is None else self.routes.as_json(),
                "shadowed": None if self.shadowed is None else self.shadowed.as_json(),
                "shadow": counted["shadow"],
                "handed_back": counted["handed_back"],
                "on_unproven": unproven,
                # The ingress of a newer launcher offers nothing to a door that does not say this.
                "keeps_samples": True,
                # None while the store has not said it yet: no command is served then either.
                "withdrawn": None if self.shadow is None else withdrawn,
                # Those of them that the store has not taken: a door that starts again would serve them.
                "withdrawn_unkept": sorted(self._unkept),
                "ready_after_seconds": None if self._ready_after is None else round(self._ready_after, 2),
                "listing": self.listing,
                "served": self._served,
                "passes": dict(sorted(self._passes.items())),
                "records_dropped": 0 if self.link is None else self.link.dropped,
                "timings_ms": counted["timings_ms"],
                "spent_ms": counted["spent_ms"],
            }


def _held_over(withdrawn: dict[str, dict[str, Any]]) -> list[str]:
    """Those that an earlier release gave back to the worker."""
    return [command for command, gone in withdrawn.items() if "release" in gone]


def _unproven(shadow: Shadow) -> dict[str, list[str]]:
    """The commands that are on although the comparisons in this release name something against that, and what."""
    against = {command: shadow.against(command) for command in read_door.commands_in("on")}
    return {command: reasons for command, reasons in against.items() if reasons}


def _parts(reads: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    """How long each part of these reads took. A part that a read did not have took it no time, so the means of the parts
    add up to the mean of the ``wall``. Their medians do not."""
    found = {}
    for part in dict.fromkeys(part for read in reads for part in read):
        values = [read.get(part, 0.0) for read in reads]
        found[part] = {"p50": _share(values, 0.5), "p95": _share(values, 0.95), "max": round(max(values), 2),
                       "mean": round(sum(values) / len(values), 2)}
    return found


def _share(values: list[float], share: float) -> float:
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
            asked = await _body(receive) or b"" if scope["method"] == "POST" else None
            done = 200 if asked is None else await asyncio.to_thread(DOOR.decide, asked.decode("ascii", "replace").split())
            found = await asyncio.to_thread(DOOR.status)
            await _reply(send, done, [(b"content-type", b"application/json")], json.dumps(found).encode())
            return
        copy = read_door.header(scope, read_door.SHADOW_HEADER)
        if copy is not None:
            await self._shadow(scope, receive, send, *copy.decode("ascii").split())
            return
        sample = read_door.header(scope, read_door.SAMPLE_HEADER)
        attempt = read_door.Attempt(sampled=sample is not None, until=read_door.waits_until(scope))
        reply: list[dict[str, Any]] = []
        body = await _body(receive)
        # Only a request the routes name reaches the application, so no write and no other route ever runs here.
        taken = DOOR.takes(
            attempt, scope, body, compares=read_door.header(scope, read_door.COMPARES_HEADER) is not None)
        try:
            before = self._moment(DOOR.routes.command(scope, body)) if taken and attempt.sampled else ()
            if taken:
                reply = await self._attempt(attempt, scope, body, receive)
            if not attempt.served:
                await _reply(send, 200, [read_door.pass_header(attempt.reason, attempt.elapsed_ms())])
                return
            start = reply[0]
            start["headers"] = [*start.get("headers", ()), (read_door.OUTCOME_HEADER, read_door.SERVED)]
            if sample is not None:
                start["headers"].append((read_door.SAMPLE_HEADER, self._hold(sample, attempt, reply, before)))
            for message in reply:
                await send(message)
            if DOOR.link is not None:
                # A sampled read also noted its receipt, which it has written itself. An end waits ``FINISH_SECONDS`` for
                # this read, so it finds these in the queue. A search or a recall that sends its reply just after that
                # loses them, and its receipt stands.
                DOOR.link.record([
                    *(intent for intent in attempt.intents if intent["kind"] != "receipt"),
                    *([] if attempt.transit is None else [{"kind": "transit", "credential": attempt.transit}])])
        finally:
            attempt.lap("send")
            DOOR.finished(attempt, taken=taken)

    @staticmethod
    def _moment(command: str) -> tuple[Any, ...]:
        """What decides a reply to this command now. A recall is also answered from the index and the catalogue, which
        follow a save later."""
        from . import read_door_recall, read_door_shadow, vault

        root = vault.resolve_vault()
        recall = read_door.command_of(command) == read_door.RECALL
        return (*read_door_shadow.moment(root), *(read_door_recall.rows(root) if recall else ()))

    @staticmethod
    def _hold(sample: bytes, attempt: read_door.Attempt, reply: list[dict[str, Any]], before: tuple[Any, ...]) -> bytes:
        """Keep a served reply for its comparison, unless this machine is short of memory. What the ingress then hears."""
        from . import media_brakes

        if media_brakes.short_of_memory():
            return b"memory"
        DOOR.hold(sample.decode("ascii"), Served(attempt, reply, before, attempt.elapsed_ms()))
        if attempt.vocabulary is None:
            return sample
        return sample + b" " + json.dumps(attempt.vocabulary, separators=(",", ":")).encode("ascii")

    async def _attempt(
        self, attempt: read_door.Attempt, scope: Any, body: bytes, receive: Any,
    ) -> list[dict[str, Any]]:
        reply: list[dict[str, Any]] = []
        if attempt.late():
            # This process stood still, and the worker has the request by now.
            attempt.reason = "late"
            return reply
        pending = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> dict[str, Any]:
            return pending.pop() if pending else await receive()

        async def collect(message: dict[str, Any]) -> None:
            reply.append(message)

        attempt.lap("arrive")
        token = read_door.ATTEMPT.set(attempt)
        try:
            await self.app(scope, replay, collect)
        except Exception:  # noqa: BLE001 - the worker answers whatever failed here
            log.warning("the read door failed on a request", exc_info=True)
            attempt.served, attempt.reason = False, "error"
        finally:
            read_door.ATTEMPT.reset(token)
        answered = attempt.served
        if attempt.served and (not reply or reply[0].get("status") != 200
                               or self._refusal(self._body(reply), rest=scope["path"] != "/mcp")):
            attempt.served, attempt.reason = False, "reply_failed"
        if attempt.served and sum(len(message.get("body", b"")) for message in reply) > read_door.REPLY_BYTES:
            # Close to the limit only, so with a receipt that over-reports: `read_door_serve` passes before it writes one.
            attempt.served, attempt.reason = False, "reply_too_large"
        if attempt.served and attempt.late(read_door.SEND_MS):
            # The ingress stopped waiting and the worker answers; the receipt over-reports, which is safe.
            attempt.served, attempt.reason = False, "late"
        if not attempt.served:
            attempt.take_back()
        attempt.lap("reply" if answered else "pass")
        return reply

    async def _shadow(self, scope: Any, receive: Any, send: Any, copy: str, length: str, *more: str) -> None:
        """Answer one copy as if this door served it, compare the reply with the worker's, and keep the result. For a
        reply that this door has ``served`` it takes that one, and answers nothing again.

        A difference beside a change that may explain it is kept as not compared, and the ingress asks both once more.
        That copy names the ``first`` one. A new answer can confirm a fault but cannot earn the first a match. Only
        a served read is repeated, so never a write.

        A served reply that was wrong is asked about once more, too. If the two differ again while nothing moved, this
        release's door serves the command no longer. If not, the first result stands: the caller got that reply. The row
        of the first copy says that it was wrong, so a door that has started again since knows it as well. A
        commit excuses no reply that shows what the caller may not see, so one of those confirms a first wrong reply at
        any store. In a recall that is a page which this door's own release step did not let go. One that it let go may be
        newer than the worker's earlier map, and there a commit leaves the pair not compared. Or it went before the worker
        read. Then the first row stays, and only a second read at a store that stood still confirms it.

        A login may end between the two reads of a served reply. When both sides refuse it in the second read, the first
        one counts as not compared (``read_door_shadow.LOGIN_ENDED``). A door that lets it in again was wrong. A login that
        the worker lets in first and refuses only in the second read ended in between, so that read says nothing of any
        reply: the first result stands, and it confirms nothing.

        A recall that the worker answered from an earlier map is no wrong reply yet. The worker answers that one again,
        without the map, and the engine's first reply is judged by it: an engine that has caught up meanwhile cannot
        stand in for the one that answered. The notice of failed saves is judged apart. When the first two differed in
        it, the engine answers once more for that alone, so that both were asked twice. Only a commit since then, or a new
        build of the index or the catalogue, puts a new reply of the engine's in the place of the first. The ingress makes
        such a second read wait for its turn (``read_door_ingress.MAP_PAUSE``), and the first reply waits here. When one of
        them came meanwhile, or this process never had that reply, two equal ones say nothing of it: an engine that was
        wrong may be right by now. Such a read counts as not compared (``read_door_shadow.FIRST_REPLY_GONE``). Two that
        differ still count.
        """
        from . import media_brakes, read_door_serve, read_door_shadow, reply_judge

        sampled = read_door_shadow.SAMPLED in more
        first = next((word for word in more if word != read_door_shadow.SAMPLED), None)
        attempt = read_door.Attempt(shadow=True, confirms=sampled and first is not None)
        body, rest = await read_door_shadow.received(receive, int(length))
        routes = DOOR.routes if sampled else DOOR.shadowed
        command = None if routes is None else routes.command(scope, body)
        held = DOOR.held(first) if first is not None else DOOR.held(copy) if sampled else None
        if command is None or DOOR.shadow is None or sampled and first is None and held is None:
            await _reply(send, 503, [read_door.pass_header("door_not_ready", attempt.elapsed_ms())])
            return
        arguments = read_door_shadow.asked(scope, body)
        before, later, newer = self._moment(command), attempt, []
        rechecking = first is not None and held is not None
        if rechecking and held.before != before:
            held = None
        recall = read_door.command_of(command) == read_door.RECALL
        worker = await rest() if recall else None
        left = None
        if recall and worker is not None and DOOR.link is not None:
            left = await asyncio.to_thread(DOOR.link.marks, copy)
            attempt.vocabulary = read_door.vocabulary_basis(left or ())
            attempt.upkeep_due = read_door.mark({"kind": "upkeep_due"}) in (left or ())
            attempt.episode_due = read_door.mark({"kind": "episode_due"}) in (left or ())
            # The worker has already answered its caller. The comparison still measures only engine work.
            attempt.started = time.monotonic()
        if held is None or rechecking and held.notice:
            if media_brakes.short_of_memory():
                later.reason = "memory"
            elif scope["path"] != "/mcp" and command not in read_door.REST_COMMANDS:
                later.reason = read_door_serve.unserved_surface(command, arguments)
            else:
                if not DOOR.idle():
                    later.started += await asyncio.to_thread(DOOR.quiet)
                # The application may listen for the caller's end while it answers. A copy has no caller.
                newer = await self._attempt(later, scope, body, asyncio.Event().wait)
        reply, took = newer, later.elapsed_ms()
        if held is not None:
            attempt, reply, before, took = held.attempt, held.reply, held.before, held.took
        if not recall:
            worker = await rest()
        # What decides a release may move as well as the store does.
        moved = read_door_shadow.moved(before, self._moment(command), worker) or attempt.reason.endswith("_moved")

        def settle() -> bool:
            """Keep the result. True when both are to read once more."""
            DOOR.quiet()
            compared, marks, canary, behind, uneven = None, None, read_door.is_canary(body), False, False
            refused = worker is not None and worker.status in read_door.NOT_LET_IN
            let_in = worker is not None and worker.status is not None and not refused
            reads: list[read_door_shadow.Read] = []
            tallies = [read_door_shadow.Tally(told, why, count)
                       for told, why, count in (() if worker is None else worker.unasked)]
            if attempt.served or attempt.release_faults or attempt.kept_back and (let_in or attempt.release_paths):
                compared, marks = self._compare(
                    attempt, reply, worker, copy, took, rest=scope["path"] != "/mcp", left=left, recall=recall)
                if compared is not None:
                    behind = compared.verdict == read_door_shadow.WORKER_BEHIND
                    uneven, again = compared.notice is not None, first is not None
                    if uneven and first is not None and held is not None:
                        # The kept reply's own notice is older than the worker's.
                        again = held.notice
                        if again:
                            compared = dataclasses.replace(compared, notice=read_door_shadow.told_of_saves(
                                worker.body, self._body(newer) if later.served else None, rest=scope["path"] != "/mcp"))
                    # Nobody got this reply, so a second read may decide whether a change explains a page too many.
                    at_once = sampled or first is not None or not let_in
                    compared = read_door_shadow.settled(
                        compared, moved=moved, marked=marks is not None, again=again, at_once=at_once)
            wrong = [] if compared is None or not sampled else read_door_shadow.forbidding(
                compared.verdict, compared.classes)
            login = f"$.status.{worker.status}:value" if refused else None
            earlier = DOOR.shadow.compared(first) if refused and first is not None else None
            # Python may name another status each time that it lets a caller in nowhere.
            never_let_in = earlier is not None and any(
                f"$.status.{status}:value" in earlier.classes for status in read_door.NOT_LET_IN)
            ended_since = refused and first is not None and not never_let_in
            confirmed = first is not None and attempt.served and bool(wrong) and not moved and not ended_since
            if confirmed:  # before anything that can fail here, but for the first row, which may excuse a refusal
                DOOR.withdraw(command, wrong)
            if first is not None and not refused:
                earlier = DOOR.shadow.compared(first)
            doubted = sampled and earlier is not None and bool(
                read_door_shadow.forbidding(earlier.verdict, earlier.classes))
            if (doubted and not confirmed and not ended_since and attempt.served
                    and reply_judge.GOVERNANCE in wrong and not compared.let_go):
                confirmed = True
                DOOR.withdraw(command, wrong)
            gone = (earlier is not None and held is None and compared is not None and compared.verdict == "same"
                    and read_door_shadow.WORKER_BEHIND in (earlier.verdict, *earlier.classes))
            ended = (refused and never_let_in
                     and bool(newer) and newer[0].get("status") in read_door.NOT_LET_IN)
            # Without a decision the first row stands: that the read was not compared, or that the served reply was wrong.
            decision = None
            if ended:
                decision = read_door_shadow.Compared(read_door_shadow.LOGIN_ENDED, (login,))
            elif gone:
                decision = read_door_shadow.Compared(read_door_shadow.FIRST_REPLY_GONE, earlier.classes)
            elif earlier is not None and compared is not None and not ended_since and (confirmed or not doubted):
                # A first reply that was wrong stands as it is, unless the second one confirms it.
                if compared.verdict in ("differs", read_door_shadow.ONLY_THE_DOOR):
                    # Preserve a first blocking class even when the second reply fails differently.
                    prior = read_door_shadow.forbidding(earlier.verdict, earlier.classes)
                    decision = dataclasses.replace(compared, classes=tuple(dict.fromkeys([*prior, *compared.classes])))
                elif (held is not None and earlier.verdict == read_door_shadow.TITLES_UNKNOWN and not moved
                      and compared.verdict == "same" and marks is not None
                      and read_door.mark({"kind": read_door.COLD_TITLES}) not in marks[0]):
                    # Only a warm Python answer at the same store can vouch for the original titles and pictures.
                    decision = read_door_shadow.Compared(read_door.COLD_TITLES, earlier.classes)
                elif (held is not None and earlier.verdict in (
                    read_door_shadow.WORKER_BEHIND, read_door_shadow.WORKER_CUT,
                    read_door_shadow.WORKER_WARMING, read_door_shadow.TOLD_APART,
                ) and compared.verdict == "same" and not moved):
                    # The complete worker reply has verified the original engine packet.
                    decision = compared
            if first is not None or attempt.served or attempt.owners and (let_in or worker is None):
                asked_for, digest = read_door_shadow.named(command, arguments)
                answered = read_door_shadow.SAMPLED if sampled else None
                reads.append(read_door_shadow.Read(
                    command, copy=copy, reason=answered if attempt.served else attempt.reason, compared=compared,
                    canary=canary, moved=moved,
                    request=asked_for if compared is not None and read_door_shadow.worth_repeating(compared) else None,
                    input=digest,
                    worker_ms=None if worker is None else worker.ms, door_ms=took, timings=attempt.timings or None))
            elif let_in:
                # Without the worker's word for that, this may be the request of a caller with no login at all.
                tallies.append(read_door_shadow.Tally(command, attempt.reason, canary=canary))
            if worker is not None and time.monotonic() - worker.ended > read_door.SETTLE_SECONDS:
                raise TimeoutError("the ingress counted this read as one the door did not answer")
            DOOR.shadow.keep(reads, tallies, retry_of=first, decision=decision)
            if wrong and not doubted and not ended_since:
                # The caller has this reply already. The class names where it differs, and never what it says.
                log.warning("event=read_door_served_another_reply command=%s classes=%s", command, json.dumps(wrong))
            if first is not None:
                return False
            if behind or compared is not None and not moved and compared.verdict in (
                read_door_shadow.TITLES_UNKNOWN, read_door_shadow.WORKER_CUT,
                read_door_shadow.WORKER_WARMING, read_door_shadow.TOLD_APART,
            ):
                DOOR.hold(copy, Served(attempt, reply, before, took, uneven))
            return bool(wrong) or compared is not None and (
                read_door_shadow.asks_again(compared) or moved and reply_judge.GOVERNANCE in compared.classes)

        try:
            repeat = await asyncio.to_thread(settle)
        except Exception:  # noqa: BLE001 - the ingress counts what was not kept
            log.warning("the read door kept no result of a shadowed read", exc_info=True)
            await _reply(send, 500, [read_door.pass_header("error", took)])
            return
        await _reply(send, 200, [
            *([(read_door.SAMPLE_HEADER, json.dumps(attempt.vocabulary, separators=(",", ":")).encode("ascii"))]
              if repeat and attempt.vocabulary is not None else ()),
            *((read_door.WAITED_HEADER, mark.removeprefix(read_door.WAITED).encode("ascii"))
              for mark in left or () if mark.startswith(read_door.WAITED)),
            read_door.pass_header(read_door.AGAIN, took) if repeat
            else (read_door.OUTCOME_HEADER, read_door.SERVED) if attempt.served
            else read_door.pass_header(attempt.reason, took)])

    @staticmethod
    def _refusal(body: bytes, *, rest: bool = False) -> bool:
        """Whether the reply says an error, which MCP sends with the status 200. The flow never releases one, so something
        failed after the release: the tool's own wrapper, or the server that puts the reply into its frame."""
        if not _ERROR.search(body):
            return False
        from .read_door_shadow import Answer

        try:
            return Answer.read(body, rest=rest).refused is not None
        except ValueError:
            return True

    @staticmethod
    def _body(reply: list[dict[str, Any]]) -> bytes:
        return b"".join(message.get("body", b"") for message in reply if message["type"] == "http.response.body")

    @staticmethod
    def _compare(attempt: read_door.Attempt, reply: list[dict[str, Any]], worker: Any, copy: str, took: float, *,
                 rest: bool = False, left: list[str] | None = None, recall: bool = False) -> tuple[Any, Any]:
        """The judge's verdict on this door's reply, or on what it kept back when it handed the read back; or why there
        was nothing to compare with. And the marks of what both reads leave to record."""
        from . import read_door_shadow, reply_judge
        from .read_door_shadow import Answer, Compared, compare, handed_back

        if attempt.release_faults:
            return Compared(read_door_shadow.ONLY_THE_DOOR, (reply_judge.GOVERNANCE, *attempt.release_faults),
                            independent_release=True), None
        # A failed oracle cannot erase the door's own evidence on search and recall.
        if attempt.kept_back and attempt.release_paths and (
            worker is None or not worker.whole or worker.size > read_door.REPLY_BYTES or worker.status != 200
        ):
            return Compared(read_door_shadow.ONLY_THE_DOOR,
                            (reply_judge.GOVERNANCE, *dict.fromkeys(attempt.kept_back.values())),
                            independent_release=True), None
        if worker is None or not worker.whole:
            return Compared("worker_unfinished"), None
        if worker.size > read_door.REPLY_BYTES:
            return Compared("worker_reply_too_large"), None
        if worker.status in read_door.NOT_LET_IN:
            # The door released a read to a caller whom the worker refused.
            return Compared("differs", (reply_judge.GOVERNANCE, f"$.status.{worker.status}:value")), None
        if worker.status != 200:
            # Over REST a refusal has a status of its own, and says its code in the envelope.
            try:
                refused = Answer.read(worker.body, rest=True).refused if rest else None
            except ValueError:
                refused = None
            if refused is None:
                return Compared("worker_failed"), None
        if not recall and DOOR.link is not None:
            left = DOOR.link.marks(copy)
        ours = [mark for intent in (attempt.intents if attempt.noted is None else attempt.noted) if intent["kind"] != "call"
                for mark in read_door.log_marks(
                    {name: value for name, value in intent.items() if name not in ("request_id", "client")})]
        ours.extend(attempt.fit_marks)
        if attempt.cut_short:
            ours.append(read_door.mark({"kind": read_door.CUT_SEARCH}))
        marks = None if left is None else (left, ours)
        try:
            if not attempt.served:
                return handed_back(worker.body, left, attempt.kept_back, rest=rest,
                                   independent=read_door.command_of(attempt.command) in ("ask_memory", read_door.RECALL)), marks
            body = Gate._body(reply)
            receipt_issues = []
            if recall:
                from . import served_context, vault

                root = vault.resolve_vault()
                for side, raw, expected in (("engine", body, attempt), ("worker", worker.body, None)):
                    packet = Answer.read(raw, rest=rest).result
                    if (isinstance(packet, dict) and "served_context_id" in packet
                            and (expected is not None or left is not None and read_door.RECEIPT_UNWRITTEN not in left)
                            and not served_context.comparison_receipt(
                                root, packet["served_context_id"], left or [], attempt=expected)):
                        receipt_issues.append(f"$.reply.served_context_id:{side}_unverified")
            # All three processes share a monotonic clock. For a held reply use its original duration.
            epoch = time.time() - time.monotonic()
            end, start = epoch + worker.ended, epoch + attempt.started
            return compare(worker.body, body, marks, attempt.kept_back,
                           observed=((end - worker.ms / 1000, end), (start, start + took / 1000)),
                           recall=read_door.command_of(attempt.command) == read_door.RECALL, rest=rest,
                           release_paths=attempt.release_paths if read_door.command_of(attempt.command)
                           in ("ask_memory", read_door.RECALL) else None,
                           receipt_issues=tuple(receipt_issues),
                           lets_go=attempt.lets_go), marks
        except ValueError:
            return Compared("unreadable"), marks


def _exit_with_the_manager() -> None:
    """The manager holds the other end of stdin, so this process never outlives it."""
    while os.read(0, 4096):
        pass
    _end()


_ENDING = threading.Lock()
#: Set once somebody waits for the end of this process: its manager, or a worker that is gone.
_AWAITED = threading.Event()


def _end(status: int = 0) -> None:
    """End this process: the manager or the worker is gone, or a signal said so. Never returns.

    ``status`` is what the manager reads: ``read_door.WORKER_SLOW`` for a worker that is only busy.

    A process that ends inside an append leaves a receipt that is written and not counted, and every later receipt of
    the vault is refused. So nothing else ends a door that serves. The callers of the replies that have left were
    answered, so the worker gets their records first.
    """
    if status != read_door.WORKER_SLOW:
        _AWAITED.set()
    with _ENDING:  # The first caller ends the process while any other waits.
        started = time.monotonic()
        DOOR.close()
        while not DOOR.idle() and time.monotonic() - started < FINISH_SECONDS:
            time.sleep(0.01)
        if status == read_door.WORKER_SLOW:
            _hand_over(started + BUSY_SECONDS, unless=_AWAITED.is_set)
            started = time.monotonic() - FINISH_SECONDS
        _hand_over(started + LEAVE_SECONDS - LOCK_SECONDS)
        _leave(started + LEAVE_SECONDS, status)


def _hand_over(until: float, *, unless: Callable[[], bool] = lambda: False) -> None:
    """Wait until the worker has the record of each reply that left."""
    while DOOR.link is not None and not DOOR.link.handed_over() and time.monotonic() < until and not unless():
        time.sleep(0.01)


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
    from . import folder_settings
    from .fastmcp_env import server_import

    folder_settings.serve_http()
    with server_import():  # it loads fastmcp, which reads its settings once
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
    threading.Thread(target=lambda: (DOOR.warm(), DOOR.stay_warm()), name="read-door-warm", daemon=True).start()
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
