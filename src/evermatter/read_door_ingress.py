"""The ingress's side of the read door: offer it a request, and take its reply only when it says it served one.

A command in shadow is not offered. Its request goes to the worker as if no door existed, and the door gets a copy
(``Copy``): the request at once, and the worker's reply once that is whole. The caller never waits for any of it. When
the replies differ and something changed between the two reads, the ingress asks both once more, with a second copy.
"""

from __future__ import annotations

import asyncio
import functools
import json
import secrets
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from . import read_door

#: How many copies the door may hold at a time. A copy lasts as long as the worker takes to answer its request.
COPIES = 8
#: What a door does after so many deadlines in a row, or under memory pressure: it rests, and then it tries again.
DEADLINES = 3
REST_SECONDS = 600.0
#: The pass of a read that came during a rest. No door was asked.
RESTING = "resting"
_DEADLINE_REASONS = (  # nosemgrep: ep-word-set -- the door's own reasons
    "budget", "deadline", "engine_timeout", "late", "door_silent")
#: Ends of a read that no engine had to answer. One between two deadlines is no sign that the machine keeps up: a door
#: does not even ask an engine again right after it ran out of time.
_UNASKED_REASONS = (  # nosemgrep: ep-word-set -- the door's own reasons
    "engine_unavailable", "slots", "surface", "not_owner", "not_dispatched", "not_a_read", "saves_pending",
    "door_unreachable", "caller_left")


async def held_body(
    receive: Callable[[], Awaitable[dict[str, Any]]],
) -> tuple[bytes | None, Callable[[], Awaitable[dict[str, Any]]]]:
    """The request's whole body, or None for one that is too large or was cut short. The returned ``receive`` then
    gives back every message read here, so the request streams on as if nothing had read it."""
    read: list[dict[str, Any]] = []
    size = 0
    while size <= read_door.BODY_BYTES and (not read or read[-1]["type"] != "http.disconnect"):
        message = await receive()
        read.append(message)
        size += len(message.get("body", b""))
        if size <= read_door.BODY_BYTES and message["type"] == "http.request" and not message.get("more_body", False):
            return b"".join(part.get("body", b"") for part in read), receive

    async def again() -> dict[str, Any]:
        return read.pop(0) if read else await receive()

    return None, again


class Rest:
    """Whether a door is left alone for now. ``DEADLINES`` reads in a row that ran out of time, or one that found memory
    short, begin a rest of ``REST_SECONDS``. After it one more such read begins the next rest, and any other answer ends
    it."""

    def __init__(self) -> None:
        #: Why the door rests, until a read after the rest's time says that it need not.
        self.reason: str | None = None
        self._until = 0.0
        self._late = 0
        self._trying = False

    def lasts(self) -> bool:
        return self.reason is not None and time.monotonic() < self._until

    def lets_in(self) -> bool:
        """Whether a read whose caller waits goes to the door. After a rest that is one read only, until its end is
        known. ``ended`` takes the end of every read that this lets in."""
        if self.reason is None:
            return True
        if self._trying or self.lasts():
            return False
        self._trying = True
        return True

    def ended(self, reason: str | None) -> None:
        """Take the end of a read that the door got: why it passed, or None when it answered."""
        self._trying = False
        if reason in _DEADLINE_REASONS:
            self._late += 1
        elif reason in _UNASKED_REASONS or self.lasts() and reason != "memory":
            return  # An answer that began before the rest does not shorten it.
        else:
            self._late = 0
        if reason == "memory" or self._late >= DEADLINES:
            self.reason, self._until = "memory" if reason == "memory" else "deadlines", time.monotonic() + REST_SECONDS
        else:
            self.reason = None

    def as_json(self) -> dict[str, str]:
        ends = datetime.fromtimestamp(time.time() + self._until - time.monotonic(), UTC)
        return {"reason": self.reason, "until": ends.isoformat(timespec="seconds")}


@dataclass(frozen=True)
class DoorReply:
    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes


class Copy:
    """One request that the worker answers beside the door or in its place: its body, then what the worker answered.
    ``unseen`` says why the door gets no copy, or why it passed; ``missed`` then takes the request once the worker's
    answer is known. ``first`` is the id of the copy whose two reads this one repeats: the door has counted that read."""

    def __init__(self, body: bytes, command: str, unseen: str | None, missed: Callable[[Copy, str], None],
                 first: str | None = None) -> None:
        self.id, self.first = secrets.token_hex(8), first
        self.body, self.command, self.unseen, self._missed = body, command, unseen, missed
        self.canary = read_door.is_canary(body)
        self.ended = asyncio.Event()
        #: The worker's status, once it answered at all, and whether its reply came whole.
        self.status: int | None = None
        self.whole = False
        self._parts: list[bytes] = []
        self._size = 0
        self._started = time.monotonic()
        self._ended: float | None = None

    @property
    def headers(self) -> list[tuple[bytes, bytes]]:
        """Asks the worker to keep what its own read leaves to record, for the door to ask about."""
        value = self.id if self.first is None else f"{self.id} again"
        return [] if self.unseen is not None else [(read_door.SHADOW_HEADER, value.encode("ascii"))]

    def part(self, chunk: bytes) -> None:
        if self.unseen is not None:
            return
        self._size += len(chunk)
        if self._size <= read_door.REPLY_BYTES:
            self._parts.append(chunk)
        else:
            self._parts.clear()

    @property
    def ms(self) -> float:
        """How long the worker took, once the copy ended."""
        return (self._ended - self._started) * 1000

    def end(self) -> None:
        self._ended = time.monotonic()
        self.ended.set()
        if self.unseen is not None:
            self._missed(self, self.unseen)

    def answer(self, unasked: Counter[tuple[str, str]]) -> bytes:
        """What follows the request's own body: a line about the worker's reply and the reads the door never saw, and
        then that reply."""
        return json.dumps({
            "status": self.status, "whole": self.whole, "size": self._size,
            # One machine's clock, so the door knows when the ingress stopped waiting for it.
            "ms": self.ms, "ended": self._ended,
            "unasked": [[*name, count] for name, count in unasked.items()],
        }).encode("ascii") + b"\n" + b"".join(self._parts)


def _let_in(copy: Copy) -> bool:
    """Whether the worker let in a caller whose read counts: a probe's is no use."""
    return not copy.canary and copy.status is not None and copy.status not in read_door.NOT_LET_IN


class DoorUpstream:
    """The door's socket, the routes it asks for now, and what became of the requests offered to it."""

    def __init__(self, socket_path: Path) -> None:
        #: None while no door is ready; the supervisor sets it from each probe.
        self.routes: read_door.Routes | None = None
        self._client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket_path), retries=0),
            base_url="http://localhost", trust_env=False, follow_redirects=False, timeout=None,
        )
        self._served = 0
        self._passes: Counter[str] = Counter()
        #: The reads that the running release's door passed, by command and reason: how many, how many of them the
        #: worker answered whole, and its time for those.
        self._handed_back: dict[tuple[str, str], list[float]] = {}
        self._release: str | None = None
        #: The rest of each command that is on. A command whose reads are quick says nothing about a slow one's.
        self._rests: defaultdict[str, Rest] = defaultdict(Rest)
        #: The requests a door last asked copies of. They count while no door is ready, too.
        self._shadowed = read_door.Routes()
        self._shadows = False
        self._copies: set[asyncio.Task[None]] = set()
        #: The shadowed reads that no door saw, by command and reason, until the next copy tells the door.
        self._unasked: Counter[tuple[str, str]] = Counter()
        #: The shadow's own rest. Its copies go to no caller, so after it any number of them may try.
        self._rest = Rest()

    def advertise(
        self, routes: read_door.Routes | None, shadowed: read_door.Routes | None = None, release: str | None = None,
    ) -> None:
        if release is not None and release != self._release:
            self._release = release
            self._handed_back.clear()
            self._rests.clear()
        self.routes, self._shadows = routes, shadowed is not None
        if shadowed is not None:
            self._shadowed = shadowed

    def may_want(self, scope: dict[str, Any]) -> bool:
        """Whether the request's body is worth holding."""
        return self._shadowed.may_take(scope) or self.routes is not None and self.routes.may_take(scope)

    def wants(self, scope: dict[str, Any], body: bytes) -> bool:
        """Whether the door asks to answer this request."""
        return self.routes is not None and self.routes.command(scope, body) is not None

    async def offer(
        self, scope: dict[str, Any], target: bytes, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> DoorReply | tuple[tuple[bytes, bytes], Copy]:
        """The door's whole reply, or the header that tells the worker why there is none, and the copy that times the
        worker's answer. The caller ends that copy in any case.

        A door that is gone or silent past its budget loses its routes until it answers a probe again. A reply that
        comes later goes nowhere. A command that rests is not asked, so nobody waits for it.
        """
        started, command = time.monotonic(), self.routes.command(scope, body)
        rest, reason = self._rests[command], RESTING
        if rest.lets_in():
            reason = "caller_left"
            try:
                reason, reply = await self._ask(httpx.Request(
                    scope["method"], self._client.base_url.copy_with(raw_path=target), headers=headers, content=body))
            finally:
                rest.ended(reason)
            if reply is not None:
                self._served += 1
                return reply
        self._passes[reason] += 1
        header = read_door.pass_header(reason, (time.monotonic() - started) * 1000)
        return header, Copy(body, command, reason, self._count_handed_back)

    async def _ask(self, request: httpx.Request) -> tuple[None, DoorReply] | tuple[str, None]:
        """The door's reply within its budget, or why there is none."""
        try:
            async with asyncio.timeout((read_door.BUDGET_MS + read_door.SILENCE_MS) / 1000):
                response = await self._client.send(request, stream=True)
                try:
                    content = b"".join([chunk async for chunk in response.aiter_raw()])
                finally:
                    await response.aclose()
        except TimeoutError:
            self.routes = None
            return "door_silent", None
        except httpx.HTTPError:
            self.routes = None
            return "door_unreachable", None
        outcome = b"".join(value for name, value in response.headers.raw if name.lower() == read_door.OUTCOME_HEADER)
        if outcome != read_door.SERVED:
            return read_door.pass_reason(outcome) or "door_protocol", None
        kept = [pair for pair in response.headers.raw if pair[0].lower() != read_door.OUTCOME_HEADER]
        return None, DoorReply(response.status_code, kept, content)

    def _count_handed_back(self, copy: Copy, reason: str) -> None:
        """Count a read that the door passed, with the worker's time for it, once the worker let its caller in."""
        if reason in read_door.OUTSIDE or not _let_in(copy):
            return
        line = self._handed_back.setdefault((copy.command, reason), [0, 0, 0.0])
        line[0] += 1
        if copy.whole:
            line[1] += 1
            line[2] += copy.ms

    def handed_back(self) -> list[dict[str, Any]]:
        """The reads of the commands that are on which the door passed, as ``Shadow.handed_back`` lists those in shadow."""
        return [
            {"command": command, "reason": reason, "switch": "on", "count": count, "timed": timed,
             "mean_worker_ms": round(ms / timed, 1) if timed else None}
            for (command, reason), (count, timed, ms) in self._handed_back.items()]

    # -- the shadow -------------------------------------------------------------------------------------------------

    def copy(
        self, scope: dict[str, Any], target: bytes, headers: list[tuple[bytes, bytes]], body: bytes,
        ask_worker: Callable[[Copy], Awaitable[None]],
    ) -> Copy | None:
        """Send the door a copy of a shadowed request, beside the worker's own, or note why the door does not get to see
        it. None for any other request. The caller says what the worker answered and ends the copy in any case.
        ``ask_worker`` sends the worker the same request once more, for the copy it is given."""
        command = self._shadowed.command(scope, body)
        if command is None:
            return None
        copy = Copy(body, command, self._unseen(), self._missed)
        if copy.unseen is not None:
            return copy
        kept = [pair for pair in headers if pair[0].lower() != b"content-length"]
        request = functools.partial(httpx.Request, scope["method"], self._client.base_url.copy_with(raw_path=target))
        task = asyncio.create_task(self._compare(copy, request, kept, ask_worker))
        self._copies.add(task)
        task.add_done_callback(self._copies.discard)
        return copy

    def _missed(self, copy: Copy, reason: str) -> None:
        """Count a read that the door knows nothing of, once the worker let its caller in."""
        if copy.first is None and _let_in(copy):
            self._unasked[copy.command, reason] += 1

    def _unseen(self) -> str | None:
        """Why the door gets no copy now."""
        if self._rest.lasts():
            return RESTING
        if not self._shadows:
            return "door_not_ready"
        return "slots" if len(self._copies) >= COPIES else None

    async def _compare(
        self, copy: Copy, request: Callable[..., httpx.Request], headers: list[tuple[bytes, bytes]],
        ask_worker: Callable[[Copy], Awaitable[None]],
    ) -> None:
        if await self._carry(copy, request, headers) != read_door.AGAIN:
            return
        again = Copy(copy.body, copy.command, None, self._missed, first=copy.id)

        async def worker() -> None:
            try:
                await ask_worker(again)
            finally:
                again.end()

        await asyncio.gather(self._carry(again, request, headers), worker(), return_exceptions=True)

    async def _carry(
        self, copy: Copy, request: Callable[..., httpx.Request], headers: list[tuple[bytes, bytes]],
    ) -> str | None:
        """Give the door one copy. Why it did not answer, or None when it did."""
        marked = " ".join([copy.id, str(len(copy.body)), *([] if copy.first is None else [copy.first])])
        told: Counter[tuple[str, str]] = Counter()

        async def content() -> AsyncIterator[bytes]:
            yield copy.body
            await copy.ended.wait()
            told.update(self._unasked)
            self._unasked.clear()
            yield copy.answer(told)

        sending = asyncio.create_task(self._client.send(request(
            headers=[*headers, (read_door.SHADOW_HEADER, marked.encode("ascii"))], content=content())))
        try:
            await copy.ended.wait()
            async with asyncio.timeout(read_door.SETTLE_SECONDS):
                response = await sending
            outcome = b"".join(value for name, value in response.headers.raw if name.lower() == read_door.OUTCOME_HEADER)
            reason = None if outcome == read_door.SERVED else read_door.pass_reason(outcome) or "door_protocol"
            unkept = response.status_code != 200 or reason == "door_protocol"
        except TimeoutError:
            reason, unkept = "door_silent", True
        except httpx.HTTPError:
            reason, unkept = "door_unreachable", True
        finally:
            sending.cancel()
        if unkept:
            # The door kept nothing of this read, nor of the ones it was told about.
            self._unasked.update(told)
            self._missed(copy, reason)
        self._rest.ended(reason)
        return reason

    def status(self) -> dict[str, Any]:
        return {
            "advertised": None if self.routes is None else self.routes.as_json(),
            "served": self._served,
            "passes": dict(sorted(self._passes.items())),
            # The worker answers these commands at once. The first read after ``until`` tries the door again.
            "resting": {command: rest.as_json() for command, rest in sorted(self._rests.items()) if rest.reason is not None},
            "shadow": self._shadow_status(),
        }

    def _shadow_status(self) -> dict[str, Any]:
        return {
            "advertised": self._shadowed.as_json() if self._shadows else None,
            "resting": self._rest.as_json() if self._rest.lasts() else None,
            "not_yet_counted": [
                {"command": command, "reason": reason, "count": count}
                for (command, reason), count in sorted(self._unasked.items())],
        }

    async def aclose(self) -> None:
        self.routes, self._shadows = None, False
        copies = list(self._copies)
        for copy in copies:
            copy.cancel()
        await asyncio.gather(*copies, return_exceptions=True)
        await self._client.aclose()
