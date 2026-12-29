"""The ingress's side of the read door: offer it a request, and take its reply only when it says it served one.

A command in shadow is not offered. Its request goes to the worker as if no door existed, and the door gets a copy
(``Copy``): the request at once, and the worker's reply once that is whole. The caller never waits for any of it. When
the replies differ and something changed between the two reads, the ingress asks both once more, with a second copy.

Of the replies that the door serves, a sample is compared in the same way (``compare_served``): once the caller has the
reply, the worker answers the same request for nobody, and the door compares the two.
"""

from __future__ import annotations

import asyncio
import functools
import json
import secrets
import time
from collections import Counter, defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx

from . import read_door

#: How many copies of recalls the door may hold at a time, and how many of all other reads. A copy lasts as long as the
#: worker takes to answer its request, and a recall may wait for its turn after that.
COPIES = 8
#: How many times longer than the last one took the next read waits that the worker answers only for a comparison: a
#: served one of its command, or a shadowed recall, for which it may build a whole map. So the first take at most a
#: fiftieth of one worker thread, and the second a tenth of it. What the second waited for the table of titles is no work.
SAMPLE_PAUSE, MAP_PAUSE = 50, 10
#: The answers of the worker that say how long a command may take in the door (``DoorUpstream.limit_ms``): the last so many,
#: none of them older than half an hour, because the load of this machine changes, and fewer than three say nothing.
WORKER_TIMES, WORKER_TIMES_SECONDS, ENOUGH_WORKER_TIMES = 20, 1800.0, 3
#: What a door does after so many deadlines in a row, or under memory pressure: it rests, and then it tries again.
DEADLINES = 3
#: The names that rest after fewer. The hook of a coding agent stops asking for a while after two fetches in a row that
#: took too long, so one late door is enough.
_DEADLINES_OF = {read_door.RECALL_REST: 1}
REST_SECONDS = 600.0
#: The rest after too little memory, which only comparisons take. It is several times the window of the kernel's `avg10`,
#: which begins it, so the next read finds a stall that lasts. A longer rest would lose the comparisons of many reads to
#: one short stall.
MEMORY_REST_SECONDS = 60.0
#: The names whose rest is shorter unless the read that tries the door after it is late too. One late read in many begins
#: a rest of theirs, so the long one would leave most of their reads to the worker although the door keeps up.
_FIRST_REST_SECONDS_OF = {read_door.RECALL_REST: 60.0}
#: The pass of a read that came during a rest. No door was asked.
RESTING = "resting"
_DEADLINE_REASONS = (  # nosemgrep: ep-word-set -- the door's own reasons
    "budget", "deadline", "engine_timeout", "late", "door_silent")
#: Ends of a read that no engine had to answer, or that one can refuse
#: before its work. One between two deadlines is no sign that the machine keeps up: a door
#: does not even ask an engine again right after it ran out of time.
_UNASKED_REASONS = (  # nosemgrep: ep-word-set -- the door's own reasons
    "engine_unavailable", "engine_off", "no_lease", "gate_closed", "slots", "surface", "not_owner", "not_dispatched",
    "not_a_read", "saves_pending", "saves_unknown", "full_list",
    "graph_enrich_unported", "projects_unported", "reranker", "recall_state_behind", "door_unreachable", "level_alone",
    "authorization_session", "search_more_unported", "search_rest_args_unported", "unit_search_unported",
    "people_store", "people_unported")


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
    """Whether a door is left alone for now. ``deadlines`` reads in a row that ran out of time begin a rest of
    ``REST_SECONDS``, or of ``first_seconds`` for the first one, and one read that found memory short begins a rest of
    ``MEMORY_REST_SECONDS``. After it one more such read begins the next rest, and any other answer ends it."""

    def __init__(self, deadlines: int = DEADLINES, first_seconds: float = REST_SECONDS) -> None:
        self._deadlines = deadlines
        self._first_seconds = first_seconds
        #: Why the door rests, until a read after the rest's time says that it need not.
        self.reason: str | None = None
        self.until = 0.0
        self._late = 0
        #: Which row of late reads this is. A read that ends such a row begins the next one.
        self._row = 0
        self._trying = False

    def lasts(self) -> bool:
        return self.reason is not None and time.monotonic() < self.until

    def lets_in(self) -> bool:
        """Whether a read whose caller waits goes to the door. After a rest that is one read only, until its end is
        known. ``ended`` takes the end of every read that this lets in."""
        if self.reason is None:
            return True
        if self._trying or self.lasts():
            return False
        self._trying = True
        return True

    def ended(self, reason: str | None) -> int | None:
        """Take the end of a read that the door got: why it passed, or None when it answered. Returns the row of late
        reads that it counts in, so that ``not_let_in`` may take it back, and None when it is in none."""
        self._trying = False
        if reason in _UNASKED_REASONS or self.lasts() and reason != "memory":
            return None  # A read that began before the rest neither shortens it nor counts as the one that tries the door.
        is_late = reason in _DEADLINE_REASONS
        self._late, self._row = (self._late + 1, self._row) if is_late else (0, self._row + 1)
        if reason == "memory":
            self.reason, self.until = "memory", time.monotonic() + MEMORY_REST_SECONDS
        elif self._late >= self._deadlines:
            seconds = self._first_seconds if self._late == self._deadlines else REST_SECONDS
            self.reason, self.until = "deadlines", time.monotonic() + seconds
        else:
            self.reason = None
        return self._row if is_late else None

    def not_let_in(self, row: int) -> None:
        """Take back one read of ``row`` that ran out of time: the worker refused its caller, so the time went into a
        login and not into an engine. Until that answer comes the read counts. A row that has ended meanwhile holds it
        no more, and the late reads of others since then stay counted."""
        if row != self._row:
            return
        self._late = max(0, self._late - 1)
        if self.reason == "deadlines":
            # This read is one of those that began the rest: one that ends during a rest is not counted.
            self.reason, self.until = None if self._late < self._deadlines else self.reason, 0.0

    def as_json(self) -> dict[str, str]:
        ends = datetime.fromtimestamp(time.time() + self.until - time.monotonic(), UTC)
        return {"reason": self.reason, "until": ends.isoformat(timespec="seconds")}


def rests_after(command: str) -> int:
    """How many reads of a command in a row may run out of time before its callers are spared the door."""
    return _DEADLINES_OF.get(command, DEADLINES)


class _Rests(defaultdict[str, Rest]):
    """The rest of each command that is on."""

    def __missing__(self, command: str) -> Rest:
        self[command] = rest = Rest(rests_after(command), _FIRST_REST_SECONDS_OF.get(command, REST_SECONDS))
        return rest


@dataclass(frozen=True)
class DoorReply:
    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes
    #: What the door says of the comparison that it was asked for (``read_door.SAMPLE_HEADER``).
    kept: bytes = b""
    #: The vocabulary basis that it says after that, for the second read of a recall to start from.
    vocabulary: bytes = b""
    #: The copy to compare this reply with, for ``DoorUpstream.compare_served`` once the caller has the reply.
    sample: Copy | None = None


class Copy:
    """One request that the worker answers beside the door or in its place: its body, then what the worker answered.
    ``unseen`` says why the door gets no copy, or why it passed; ``missed`` then takes the request once the worker's
    answer is known. ``first`` is the id of the copy whose two reads this one repeats: the door has counted that read.
    ``sampled`` marks a request that the door has served, so no caller waits for the worker's answer."""

    def __init__(self, body: bytes, command: str, unseen: str | None, missed: Callable[[Copy, str], None],
                 first: str | None = None, sampled: bool = False) -> None:
        self.id, self.first, self.sampled = secrets.token_hex(8), first, sampled
        self.vocabulary: bytes = b""
        #: How many of its milliseconds the worker only waited, as the door says.
        self.waited = 0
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
        """Asks the worker to keep what its own read leaves to record, for the door to ask about. Only a recall is asked
        ``anew``: a worker of before that word keeps nothing for it, and a page has no map to be read without."""
        value = self.id
        if self.first is not None and read_door.command_of(self.command) == read_door.RECALL:
            value += " anew"
        elif self.first is not None or self.sampled:
            value += " again"
        if self.unseen is not None:
            return []
        return [(read_door.SHADOW_HEADER, value.encode("ascii")),
                *([(read_door.VOCABULARY_HEADER, self.vocabulary)] if self.vocabulary else ())]

    def begin(self) -> None:
        """The worker is asked now."""
        self._started = time.monotonic()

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


def _said(response: httpx.Response, header: bytes) -> bytes:
    """What the door says in one of its own headers. Empty when it does not send it."""
    return b"".join(value for name, value in response.headers.raw if name.lower() == header)


class DoorUpstream:
    """The door's socket, the routes it asks for now, and what became of the requests offered to it."""

    def __init__(self, socket_path: Path) -> None:
        #: None while no door is ready; the supervisor sets it from each probe.
        self.routes: read_door.Routes | None = None
        self._client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket_path), retries=0),
            base_url="http://localhost", trust_env=False, follow_redirects=False, timeout=None,
        )
        #: The replies that are read, and whose connection is on its way back to the pool.
        self._closing: set[asyncio.Task[None]] = set()
        self._served = 0
        self._passes: Counter[str] = Counter()
        #: The reads that the running release's door passed, by command and reason: how many, how many of them the
        #: worker answered whole, and its time for those.
        self._handed_back: dict[tuple[str, str], list[float]] = {}
        #: When the worker last answered each command whole, and how long it took.
        self._worker_times: defaultdict[str, deque[tuple[float, float]]] = defaultdict(
            lambda: deque(maxlen=WORKER_TIMES))
        self._release: str | None = None
        #: The rest of each command that is on. A command whose reads are quick says nothing about a slow one's.
        self._rests = _Rests()
        #: The requests a door last asked copies of. They count while no door is ready, too.
        self._shadowed = read_door.Routes()
        self._shadows = False
        #: The copies that are under way, each with its command.
        self._copies: dict[asyncio.Task[None], str] = {}
        #: The shadowed reads that no door saw, by command and reason, until the next copy tells the door.
        self._unasked: Counter[tuple[str, str]] = Counter()
        #: The shadow's own rest of each command. Its copies go to no caller, so after it any number of them may try.
        self._shadow_rests: defaultdict[str, Rest] = defaultdict(Rest)
        #: Whether a comparison of a served reply runs or waits for that reply, when each command may have its next one,
        #: and what became of them: ``kept`` by the door, or why not.
        self._sampling = False
        self._next_sample: defaultdict[str, float] = defaultdict(float)
        self._samples: Counter[str] = Counter()
        #: Held by the one second read that runs. The worker may build a map for it.
        self._repeating = asyncio.Lock()
        #: Held by the shadowed recall whose second read is the next one, and from when on the worker may be asked for it.
        self._recalling, self._next_recall = asyncio.Lock(), 0.0

    def advertise(
        self, routes: read_door.Routes | None, shadowed: read_door.Routes | None = None, release: str | None = None,
    ) -> None:
        if release is not None and release != self._release:
            self._release = release
            self._handed_back.clear()
            self._worker_times.clear()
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

        A door that is gone or silent past its budget loses its routes until it answers a probe again (but see ``_ask``).
        A reply that comes later goes nowhere. A command that rests is not asked, so nobody waits for it. Nor is the door
        asked for a hook's saved level alone, which it never answers.
        """
        started, command = time.monotonic(), self.routes.command(scope, body)
        rest, reason, late = self._rests[command], RESTING, None
        if read_door.asks_level_alone(command, headers, body):
            reason = read_door.LEVEL_ALONE
        elif rest.lets_in():
            reason, reply, sample = "door_unreachable", None, self._sample(command, body)
            asked = [(read_door.COMPARES_HEADER, read_door.SERVED)]
            if sample is not None:
                asked.append((read_door.SAMPLE_HEADER, sample.id.encode("ascii")))
            try:
                reason, reply = await self._ask(command, httpx.Request(
                    scope["method"], self._client.base_url.copy_with(raw_path=target), headers=[*headers, *asked], content=body))
            finally:
                late = rest.ended(reason)
                if sample is not None and (reply is None or reply.kept != sample.id.encode("ascii")):
                    if reply is not None:
                        self._missed(sample, "memory" if reply.kept == b"memory" else "door_not_ready")
                    sample, self._sampling = None, False
            if reply is not None:
                self._served += 1
                # nosemgrep: ep-lexical-intent -- a tag that the door sets itself, no text of a person
                if reply.kept == b"memory":
                    self._shadow_ended(command, "memory")
                if sample is not None:
                    sample.vocabulary = reply.vocabulary
                return replace(reply, sample=sample)
        self._passes[reason] += 1
        header = read_door.pass_header(reason, (time.monotonic() - started) * 1000)

        def missed(copy: Copy, reason: str) -> None:
            if late is not None and copy.status in read_door.NOT_LET_IN:
                rest.not_let_in(late)
            self._count_handed_back(copy, reason)

        return header, Copy(body, command, reason, missed)

    async def _ask(self, command: str, request: httpx.Request) -> tuple[None, DoorReply] | tuple[str, None]:
        """The door's reply within its limit, or why there is none. The door learns when this stops waiting.

        A process that stood still finds that wait over before it has read what came by then, and the door has written that
        reply down. So it looks once more, for as long as a reply may take to come. A large one that the door has begun to
        send by then gets as long again as a silence may last to come whole.

        A door that is silent past a time of the command's own is late for that command alone, which then rests."""
        seconds = (self.limit_ms(command) + read_door.silence_ms(command)) / 1000
        request.headers[read_door.UNTIL_HEADER.decode("ascii")] = f"{time.monotonic() + seconds:.4f}"
        begun: list[httpx.Response] = []

        def waits() -> Iterator[float]:
            yield seconds
            yield read_door.SEND_MS / 1000
            if begun and _said(begun[0], read_door.OUTCOME_HEADER) == read_door.SERVED:
                yield read_door.silence_ms(command) / 1000

        asking = asyncio.create_task(self._whole(request, begun))
        try:
            for wait in waits():
                if (await asyncio.wait({asking}, timeout=wait))[0]:
                    break
            else:
                if command not in read_door.SILENCES_MS:
                    self.routes = None
                return "door_silent", None
            content, response = asking.result(), begun[0]
        except httpx.HTTPError:
            self.routes = None
            return "door_unreachable", None
        finally:
            asking.cancel()
        outcome = _said(response, read_door.OUTCOME_HEADER)
        if outcome != read_door.SERVED:
            return read_door.pass_reason(outcome) or "door_protocol", None
        ours = (read_door.OUTCOME_HEADER, read_door.SAMPLE_HEADER)
        kept, _, vocabulary = _said(response, read_door.SAMPLE_HEADER).partition(b" ")
        return None, DoorReply(
            response.status_code, [pair for pair in response.headers.raw if pair[0].lower() not in ours], content, kept, vocabulary)

    async def _whole(self, request: httpx.Request, begun: list[httpx.Response]) -> bytes:
        """The whole body of the reply. ``begun`` gets the response once its headers came. The connection is given back in
        a task of its own that nobody cancels: when that stops half-way, the pool keeps a place for it and never uses it."""
        begun.append(response := await self._client.send(request, stream=True))
        try:
            # ``aiter_raw`` ends only after it gave the connection back.
            return b"".join([chunk async for chunk in cast(httpx.AsyncByteStream, response.stream)])
        finally:
            closing = asyncio.create_task(response.aclose())
            self._closing.add(closing)
            closing.add_done_callback(self._closing.discard)

    def limit_ms(self, command: str) -> float:
        """How long the door may take for a read of this command now.

        A read that runs out of time costs its caller this limit and the worker's whole answer. So the limit is about what
        the worker's answer costs, by the mean of its last ones: then no caller waits much longer than twice as long as
        without a door, and none gives up on the door while the worker would need far longer. It is never below the
        command's own budget and never above ``MOST_MS``. A caller over REST has a limit of its own, which no time of the
        worker's moves."""
        least, now = read_door.budget_ms(command), time.monotonic()
        recent = [ms for at, ms in self._worker_times[command] if now - at < WORKER_TIMES_SECONDS]
        if command in read_door.REST_COMMANDS or len(recent) < ENOUGH_WORKER_TIMES:
            return least
        return max(least, sum(recent) / len(recent))

    def _worker_took(self, copy: Copy) -> None:
        """Note the worker's time for one whole answer, without what it only waited because nobody waits for a comparison.
        One that hung counts as the longest limit and no more."""
        self._worker_times[copy.command].append((time.monotonic(), min(copy.ms - copy.waited, read_door.MOST_MS)))

    def _count_handed_back(self, copy: Copy, reason: str) -> None:
        """Count a read that the door passed, with the worker's time for it, once the worker let its caller in."""
        if reason in read_door.OUTSIDE or not _let_in(copy):
            return
        line = self._handed_back.setdefault((copy.command, reason), [0, 0, 0.0])
        line[0] += 1
        if copy.whole:
            line[1] += 1
            line[2] += copy.ms
            self._worker_took(copy)

    def handed_back(self) -> list[dict[str, Any]]:
        """The reads of the commands that are on which the door passed, as ``Shadow.handed_back`` lists those in shadow."""
        return [
            {"command": command, "reason": reason, "switch": "on", "count": count, "timed": timed,
             "mean_worker_ms": round(ms / timed, 1) if timed else None}
            for (command, reason), (count, timed, ms) in self._handed_back.items()]

    # -- a sample of what the door served ---------------------------------------------------------------------------

    def _sample(self, command: str, body: bytes) -> Copy | None:
        """The copy to compare this read with, if the door serves it. Decided before anybody knows the reply, and only
        while no other comparison runs or has just run, and the shadow does not rest."""
        if (self._sampling or self._shadow_rests[command].lasts() or time.monotonic() < self._next_sample[command]
                or read_door.is_canary(body)):
            return None
        self._sampling = True
        return Copy(body, command, None, self._missed, sampled=True)

    def compare_served(
        self, sample: Copy, scope: dict[str, Any], target: bytes, headers: list[tuple[bytes, bytes]],
        ask_worker: Callable[[Copy], Awaitable[None]],
    ) -> None:
        """Have the worker answer a request whose served reply has left, and the door compare the two. Nobody waits."""
        sample.begin()
        began = time.monotonic()

        def ended(_task: asyncio.Task[None]) -> None:
            now = time.monotonic()
            self._sampling, self._next_sample[sample.command] = False, now + SAMPLE_PAUSE * (now - began)
            if sample.whole:
                self._worker_took(sample)

        self._start(sample, scope, target, headers, ask_worker).add_done_callback(ended)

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
        copy = Copy(body, command, self._unseen(command), self._missed)
        if copy.unseen is None:
            self._start(copy, scope, target, headers, ask_worker)
        return copy

    def _start(
        self, copy: Copy, scope: dict[str, Any], target: bytes, headers: list[tuple[bytes, bytes]],
        ask_worker: Callable[[Copy], Awaitable[None]],
    ) -> asyncio.Task[None]:
        kept = [pair for pair in headers if pair[0].lower() != b"content-length"]
        request = functools.partial(httpx.Request, scope["method"], self._client.base_url.copy_with(raw_path=target))
        task = asyncio.create_task(self._compare(copy, request, kept, ask_worker))
        self._copies[task] = copy.command
        task.add_done_callback(lambda ended: self._copies.pop(ended, None))
        return task

    def _missed(self, copy: Copy, reason: str) -> None:
        """Count a read that the door knows nothing of, once the worker let its caller in. A served one was no read of
        the worker's, so its lost comparison counts apart."""
        if copy.first is not None:
            return
        if copy.sampled:
            self._samples[reason] += 1
            self._unasked[copy.command, read_door.MISSED_SAMPLE + reason] += 1
        elif _let_in(copy):
            self._unasked[copy.command, reason] += 1

    def _unseen(self, command: str) -> str | None:
        """Why the door gets no copy of this command now."""
        if self._shadow_rests[command].lasts():
            return RESTING
        if not self._shadows:
            return "door_not_ready"
        recall = read_door.command_of(command) == read_door.RECALL
        held = sum((read_door.command_of(other) == read_door.RECALL) is recall for other in self._copies.values())
        return "slots" if held >= COPIES else None

    async def _compare(
        self, copy: Copy, request: Callable[..., httpx.Request], headers: list[tuple[bytes, bytes]],
        ask_worker: Callable[[Copy], Awaitable[None]],
    ) -> None:
        async def with_the_worker(copy: Copy) -> str | None:
            """Give the door a copy of what the worker now answers to nobody."""
            async def worker() -> None:
                try:
                    async with asyncio.timeout(read_door.SETTLE_SECONDS if copy.sampled else None):
                        await ask_worker(copy)
                finally:
                    copy.end()

            said, _ = await asyncio.gather(self._carry(copy, request, headers), worker(), return_exceptions=True)
            return said

        async def once_more() -> Copy:
            async with self._repeating:
                repeat = Copy(copy.body, copy.command, None, self._missed, first=copy.id, sampled=copy.sampled)
                repeat.vocabulary = copy.vocabulary
                await with_the_worker(repeat)
                return repeat

        said = await (with_the_worker(copy) if copy.sampled else self._carry(copy, request, headers))
        if said != read_door.AGAIN:
            return
        if copy.sampled or read_door.command_of(copy.command) != read_door.RECALL:
            await once_more()
            return
        async with self._recalling:
            await asyncio.sleep(self._next_recall - time.monotonic())
            if self._shadows and not self._shadow_rests[copy.command].lasts():
                repeat = await once_more()
                self._next_recall = time.monotonic() + MAP_PAUSE * max(0.0, repeat.ms - repeat.waited) / 1000

    async def _carry(
        self, copy: Copy, request: Callable[..., httpx.Request], headers: list[tuple[bytes, bytes]],
    ) -> str | None:
        """Give the door one copy. Why it did not answer, or None when it did."""
        marked = " ".join([copy.id, str(len(copy.body)), *([read_door.SERVED.decode("ascii")] if copy.sampled else []),
                           *([] if copy.first is None else [copy.first])])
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
            if reason == read_door.AGAIN:
                copy.vocabulary = _said(response, read_door.SAMPLE_HEADER)
            copy.waited = int(_said(response, read_door.WAITED_HEADER) or 0)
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
        elif copy.sampled and copy.first is None:
            self._samples["kept"] += 1
        if reason not in _DEADLINE_REASONS or copy.status not in read_door.NOT_LET_IN:
            self._shadow_ended(copy.command, reason)
        return reason

    def _shadow_ended(self, command: str, reason: str | None) -> None:
        """Take the end of a copy. Too little memory is no command's own doing, so every command then rests. One that is
        slow by itself does not end the others' evidence."""
        for name in read_door.COMMANDS if reason == "memory" else (command,):
            self._shadow_rests[name].ended(reason)

    def status(self) -> dict[str, Any]:
        return {
            "advertised": None if self.routes is None else self.routes.as_json(),
            "served": self._served,
            "passes": dict(sorted(self._passes.items())),
            # How long the door may take now for each command that was offered to it.
            "limit_ms": {command: round(self.limit_ms(command)) for command in sorted(self._worker_times)},
            # The worker answers these commands at once. The first read after ``until`` tries the door again.
            "resting": {command: rest.as_json() for command, rest in sorted(self._rests.items()) if rest.reason is not None},
            # The served replies that were to be compared with the worker's, by what became of that. The results stand in
            # the door's own counts. They rest with the shadow.
            "samples": dict(sorted(self._samples.items())),
            "shadow": self._shadow_status(),
        }

    def _shadow_status(self) -> dict[str, Any]:
        rests = {command: rest for command, rest in self._shadow_rests.items() if rest.lasts()}
        longest = max(rests.values(), key=lambda rest: rest.until, default=None)
        return {
            "advertised": self._shadowed.as_json() if self._shadows else None,
            "resting": None if longest is None else {**longest.as_json(), "commands": sorted(rests)},
            "not_yet_counted": [
                {"command": command, "reason": reason, "count": count}
                for (command, reason), count in sorted(self._unasked.items())],
        }

    async def aclose(self) -> None:
        self.routes, self._shadows = None, False
        copies = list(self._copies)
        for copy in copies:
            copy.cancel()
        await asyncio.gather(*copies, *self._closing, return_exceptions=True)
        await self._client.aclose()
