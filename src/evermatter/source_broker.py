"""The Cloud broker's source route (`connected-sources`): one page for one live connection, in turn.

A cell has no proof of its own that a person owns an account, and its schedule asks when nobody calls. So it sends the
identifier of a connection, and the broker asks Substrate, at an address from the platform's own setting, whether that
connection is live, for which account and for which cell. A yes is kept for five minutes at most. The switch and the
queue apply to the cell in that answer. All cells share one queue for each provider, at the pace of its row, and a cell
has one request in it at a time. The broker keeps no page, writes no log line for a request, and its counters hold only
the provider's key, the outcome and a count.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import __version__, connected_sources, provider_request
from . import client_artifacts as artifacts
from .acquisition_broker import refusal
from .cloud_origin import https_origin
from .cloud_source_transport import (
    ASK_CONNECTION,
    ASK_COUNT,
    ASK_PAGE,
    ASKS,
    HEAD_END,
    IDENTIFIER,
    MAX_AFTER,
    MAX_REQUEST_BYTES,
    MAX_SECONDS,
    MAX_WAIT_SECONDS,
    REQUEST_FIELDS,
)
from .collection_store.importer import connection_name_valid

if TYPE_CHECKING:
    from .artifact_broker import ArtifactBroker
    from .provider_broker import Switch

#: Substrate's public HTTPS origin. Unset turns every source off for every cell.
ORIGIN_ENV = "EVERMATTER_ARTIFACT_BROKER_CONNECTION_ORIGIN"
LOOKUP_PATH = "/api/exomem/cloud/source-connections/lookup"
#: How long a yes counts, from the moment that the question went out.
KEEP_SECONDS = 300.0
#: Yeses kept at one time; beyond it the oldest goes and is asked again.
MAX_KEPT = 16_384
LOOKUP_SECONDS = 5.0
_LOOKUP_BYTES = 4 * 1024
#: Questions to Substrate at one time, and those that may wait behind them.
LOOKUP_SLOTS, LOOKUP_BACKLOG = 4, 32
#: The seconds to wait when Substrate gave no answer.
UNKNOWN_WAIT_SECONDS = 60
#: Requests to sources at one time. A slot is held until the cell has its answer, so it also bounds the pages in memory.
SLOTS = 8
#: Source requests that the broker holds at one time, with those that wait for their turn. The turns of one queue
#: already end at `MAX_SECONDS`, so this is the limit for lookups and slow clients.
BACKLOG = 128
#: Of those, the most from one network address. The cell is unknown until Substrate answers, and the cluster's network
#: rules rest on the same address, so a cell that sends unknown identifiers holds up only itself.
PEER_BACKLOG = 4
#: A request that would have less time than this for its answer does not go out.
LEAST_SEND_SECONDS = 1.0
#: The requests of an ordinary refresh, which space the times that the broker names to the cells it turns away.
_REFRESH_REQUESTS = 2
_BUSY_SECONDS = 60
_SEND_SECONDS = 15.0
#: An answer goes out in blocks of this size. The server holds back a block while the reader does not read, so a slow
#: reader keeps its slot and no whole page waits in memory after the slot is free.
_BLOCK_BYTES = 64 * 1024
#: The provider asks each client for its name, its version and a contact.
USER_AGENT = f"Evermatter/{__version__} (+https://evermatter.ai; founder@substratesystems.io)"
#: Workers of their own, for sources and for questions to Substrate: neither holds up a list, a file or the other.
_WORKERS, _LOOKUPS = threading.BoundedSemaphore(SLOTS), threading.BoundedSemaphore(SLOTS)
_ASK_WORKERS, _ASK_LOOKUPS = threading.BoundedSemaphore(LOOKUP_SLOTS), threading.BoundedSemaphore(LOOKUP_SLOTS)


class _Unknown(Exception):
    """Substrate gave no answer that says whether the connection is live."""


@dataclass(frozen=True, slots=True)
class Ask:
    row: connected_sources.Provider
    connection: str = field(repr=False)
    kind: str = ASK_CONNECTION
    after: int | None = None
    seconds: int = MAX_SECONDS

    @classmethod
    def read(cls, body: Mapping[str, Any]) -> Ask:
        """The request, or a refusal: a field that it does not know, such as an account or a cell, is never ignored."""
        if set(body) != REQUEST_FIELDS:
            raise refusal()
        row = connected_sources.provider(body["provider"], "source")
        connection, kind, after, seconds = body["connection"], body["ask"], body["after"], body["seconds"]
        if (
            row is None
            or type(connection) is not str or IDENTIFIER.fullmatch(connection) is None
            or type(kind) is not str or kind not in ASKS
            or type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS
            or (after is not None and (kind != ASK_PAGE or type(after) is not int or not 0 <= after <= MAX_AFTER))
            or (kind == ASK_COUNT and not row.count_url)
        ):
            raise refusal()
        return cls(row, connection, kind, after, seconds)


@dataclass(frozen=True, slots=True)
class Live:
    """What Substrate says of a live connection. Its texts name a person's account, so its repr shows none."""

    provider: str
    account: str = field(repr=False)
    earlier_account: str | None = field(repr=False)
    cell: str = field(repr=False)
    expires_at: str
    #: `expires_at` on the wall clock, and the end of this answer on the broker's own clock.
    ends: float
    until: float

    @classmethod
    def read(cls, answer: provider_request.Answer, asked: float) -> Live | None:
        """The live connection, None when it is not live, or `_Unknown` for every other answer."""
        try:
            document = json.loads(answer.body) if answer.status == 200 else None
        except (ValueError, RecursionError):
            document = None
        if isinstance(document, dict) and document.get("live") is False and set(document) == {"live"}:
            return None
        if not isinstance(document, dict) or document.get("live") is not True or set(document) != {
                "live", "provider", "account", "earlier_account", "cell", "expires_at"}:
            raise _Unknown
        earlier, cell, expires_at = document["earlier_account"], document["cell"], document["expires_at"]
        if not connection_name_valid(document["provider"]) or not connection_name_valid(document["account"]) \
                or not (earlier is None or connection_name_valid(earlier)) or not connection_name_valid(cell) \
                or type(expires_at) is not str:
            raise _Unknown
        try:
            ends = dt.datetime.fromisoformat(expires_at)
        except ValueError as error:
            raise _Unknown from error
        if ends.tzinfo is None:
            raise _Unknown
        return cls(document["provider"], document["account"], earlier, cell, expires_at, ends.timestamp(),
                   asked + KEEP_SECONDS)


class Turns:
    """One provider's queue: one start in each interval for all cells, and one request at a time for each cell."""

    def __init__(self, interval_ms: int) -> None:
        self.interval = interval_ms / 1000
        #: The time of the next free turn, and of the last request that went out.
        self.free = 0.0
        self.started = -math.inf
        self.held_until = 0.0
        #: The cells with a request that waits or runs, and how many wait.
        self.cells: set[str] = set()
        self.waiting = 0
        #: When each cell that was turned away may come back, spread so that they do not all come at once.
        self.promised: dict[str, float] = {}

    def take(self, cell: str, now: float, seconds: float) -> float | dict[str, Any]:
        """The time of the cell's turn, or what limits it. Turns go in the order of asking."""
        if cell in self.cells:
            # One request each is what makes cells take turns: ten pages of one cell never stand in line together.
            return _limited("cell", self.free - now)
        turn = max(now, self.free, self.held_until)
        if turn + LEAST_SEND_SECONDS > now + seconds:
            return _limited("provider", self._promise(cell, now, turn) - now)
        self.promised.pop(cell, None)
        self.free = turn + self.interval
        self.cells.add(cell)
        self.waiting += 1
        return turn

    def _promise(self, cell: str, now: float, turn: float) -> float:
        self.promised = {name: at for name, at in self.promised.items() if at > now}
        if cell not in self.promised:
            last = max(self.promised.values(), default=0.0)
            self.promised[cell] = min(max(turn, last + _REFRESH_REQUESTS * self.interval), now + MAX_WAIT_SECONDS)
        return self.promised[cell]

    def hold(self, until: float) -> None:
        self.held_until = max(self.held_until, until)


class SourceBroker:
    """The source half of the artifact broker. All state belongs to the broker's event loop."""

    def __init__(self, broker: ArtifactBroker, switch: Switch, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self.broker = broker
        self.switch = switch
        self.clock, self.sleep = clock, sleep
        raw = os.environ.get(ORIGIN_ENV, "").strip()
        self.origin = https_origin(raw) if raw else None
        if raw and self.origin is None:
            raise ValueError(f"{ORIGIN_ENV} must be an https origin without a path")
        self.kept: dict[str, Live] = {}
        self.asking: dict[str, asyncio.Task[Live | None]] = {}
        self.turns: dict[str, Turns] = {}
        self.held: Counter[str] = Counter()
        self.active = 0
        self.counts: Counter[tuple[str, str]] = Counter()
        self.executor = ThreadPoolExecutor(max_workers=SLOTS, thread_name_prefix="provider-send")
        self.lookups = ThreadPoolExecutor(max_workers=LOOKUP_SLOTS, thread_name_prefix="connection-lookup")

    async def serve(self, scope, receive, send) -> None:
        try:
            ask = Ask.read(await self.broker._body(scope, receive, MAX_REQUEST_BYTES))  # noqa: SLF001
        except (artifacts.SafeFetchError, OSError, ValueError, TimeoutError):
            self.counts["none", "refused"] += 1
            await self.broker._error(send)  # noqa: SLF001
            return
        peer = str((scope.get("client") or ("",))[0])
        if self.held[peer] >= PEER_BACKLOG or self.held.total() >= BACKLOG:
            await self._answer(send, ask, _limited("cell" if self.held[peer] >= PEER_BACKLOG else "provider", _BUSY_SECONDS))
            return
        self.held[peer] += 1
        try:
            await self._serve(ask, send)
        finally:
            self.held[peer] -= 1
            self.held += Counter()  # drops the addresses that hold nothing

    async def _serve(self, ask: Ask, send) -> None:
        asked = self.clock()
        row = ask.row
        if self.origin is None or row.ownership != "home_connection" or not self.switch.anywhere(row):
            await self._answer(send, ask, {"result": "off"})
            return
        try:
            live = await self._live(ask)
        except _Unknown:
            await self._answer(send, ask, {"result": "unknown", "wait_seconds": UNKNOWN_WAIT_SECONDS})
            return
        if live is None or live.provider != row.key or live.ends <= time.time():
            await self._answer(send, ask, {"result": "not_live"})
            return
        if not self.switch.on(row, live.cell):
            await self._answer(send, ask, {"result": "off"})
            return
        if ask.kind == ASK_CONNECTION:
            await self._answer(send, ask, {
                "result": "live", "account": live.account, "earlier_account": live.earlier_account, "cell": live.cell,
                "expires_at": live.expires_at})
            return
        try:
            url = row.address(live.account, row.count_url) if ask.kind == ASK_COUNT \
                else row.page_url(live.account, ask.after)
        except ValueError:  # an account that Substrate names but that would leave the row's path
            await self._answer(send, ask, _failed("not_expected", None, sent=False))
            return
        turns = self.turns.setdefault(row.key, Turns(row.interval_ms))
        ends = asked + ask.seconds
        turn = turns.take(live.cell, self.clock(), ends - self.clock())
        if isinstance(turn, dict):
            await self._answer(send, ask, turn)
            return
        try:
            limit = await self._wait(turns, turn, live, ends)
            if limit is not None:
                await self._answer(send, ask, limit)
                return
            self.active += 1
            try:
                head, body = await asyncio.get_running_loop().run_in_executor(
                    self.executor, _fetch, row, url, ends - self.clock())
                if head.get("status") == 429:
                    turns.hold(self.clock() + (head["wait_seconds"] or _BUSY_SECONDS))
                await self._answer(send, ask, head, body)
            finally:
                self.active -= 1
        finally:
            turns.cells.discard(live.cell)

    async def _wait(self, turns: Turns, turn: float, live: Live, ends: float) -> dict[str, Any] | None:
        """Wait for the turn; then None to go out now, or what stops the request. Nothing awaits after the last check."""
        try:
            # A sleep may end late, so the pace also counts from the request that really went out last.
            while (left := max(turn, turns.started + turns.interval) - self.clock()) > 0:
                await self.sleep(left)
        finally:
            turns.waiting -= 1
        now = self.clock()
        if turns.held_until > now:  # the provider said that it is busy while this request waited
            return _limited("provider", turns.held_until - now)
        if live.until <= now or live.ends <= time.time():
            return {"result": "unknown", "wait_seconds": 1}  # asked again with the next request, never sent on an old yes
        if self.active >= SLOTS or ends - now < LEAST_SEND_SECONDS:
            return _limited("provider", provider_request.TIMEOUT_SECONDS)
        turns.started = now
        return None

    # ----- the connection

    async def _live(self, ask: Ask) -> Live | None:
        """The connection as Substrate last told it, asked again when a yes would end before the request goes out."""
        now = self.clock()
        kept = self.kept.get(ask.connection)
        if kept is not None and (kept.until <= now or kept.ends <= time.time()):
            # Past its end the kept answer is no longer known to be true: Home can have extended the connection.
            self._forget(ask.connection, kept)
            kept = None
        if kept is not None and kept.until > now + ask.seconds:
            return kept
        try:
            task = self.asking.get(ask.connection)
            if task is None:
                if len(self.asking) >= LOOKUP_BACKLOG:
                    raise _Unknown
                task = asyncio.create_task(self._ask(ask.connection))
                self.asking[ask.connection] = task
                task.add_done_callback(lambda done: self._asked(ask.connection, done))
            async with asyncio.timeout(min(ask.seconds, 2 * LOOKUP_SECONDS)):
                return await asyncio.shield(task)
        except (_Unknown, TimeoutError) as error:
            if kept is not None and kept.until > self.clock():
                return kept
            raise _Unknown from error

    def _asked(self, connection: str, done: asyncio.Task[Live | None]) -> None:
        self.asking.pop(connection, None)
        if not done.cancelled():
            done.exception()  # read here too, for the case that every request gave up on the answer

    async def _ask(self, connection: str) -> Live | None:
        asked = self.clock()
        answer = await asyncio.get_running_loop().run_in_executor(self.lookups, _lookup, self.origin, connection)
        live = Live.read(answer, asked) if answer is not None else _raise_unknown()
        self.kept.pop(connection, None)
        if live is None:
            return None
        while len(self.kept) >= MAX_KEPT:
            del self.kept[next(iter(self.kept))]
        self.kept[connection] = live
        # The answer really goes after five minutes, also when nobody asks again.
        asyncio.get_running_loop().call_later(max(0.0, live.until - self.clock()), self._forget, connection, live)
        return live

    def _forget(self, connection: str, live: Live) -> None:
        if self.kept.get(connection) is live:
            del self.kept[connection]

    # ----- the answer and the metrics

    async def _answer(self, send, ask: Ask, head: Mapping[str, Any], body: bytes = b"") -> None:
        outcome = head["result"]
        line = json.dumps(head, separators=(",", ":")).encode("ascii") + HEAD_END
        try:
            async with asyncio.timeout(_SEND_SECONDS):
                await send({"type": "http.response.start", "status": 200, "headers": [
                    (b"content-type", b"application/octet-stream"),
                    (b"content-length", str(len(line) + len(body)).encode())]})
                await send({"type": "http.response.body", "body": line, "more_body": bool(body)})
                for start in range(0, len(body), _BLOCK_BYTES):
                    more = start + _BLOCK_BYTES < len(body)
                    await send({"type": "http.response.body", "body": body[start:start + _BLOCK_BYTES], "more_body": more})
        except TimeoutError:  # the reader stopped reading; the server closes an answer that is cut short
            outcome = "unread"
        self.counts[ask.row.key, outcome] += 1

    def metrics(self) -> bytes:
        """Prometheus text: how requests ended, how many wait for a turn, and the longest wait that a cell was told."""
        prefix = "evermatter_artifact_broker_source"
        lines = [f"# TYPE {prefix}_requests_total counter"]
        lines += [f'{prefix}_requests_total{{provider="{key}",outcome="{outcome}"}} {count}'
                  for (key, outcome), count in sorted(self.counts.items())]
        now = self.clock()
        lines += [f"# TYPE {prefix}_queue_length gauge"]
        lines += [f'{prefix}_queue_length{{provider="{key}"}} {turns.waiting}' for key, turns in sorted(self.turns.items())]
        lines += [f"# TYPE {prefix}_longest_wait_seconds gauge"]
        lines += [f'{prefix}_longest_wait_seconds{{provider="{key}"}} '
                  f'{math.ceil(max((at - now for at in turns.promised.values() if at > now), default=0))}'
                  for key, turns in sorted(self.turns.items())]
        return ("\n".join(lines) + "\n").encode()


def _raise_unknown() -> Live | None:
    raise _Unknown


def _limited(scope: str, wait_seconds: float) -> dict[str, Any]:
    return {"result": "limited", "scope": scope, "wait_seconds": max(1, min(MAX_WAIT_SECONDS, math.ceil(wait_seconds)))}


def _failed(cause: str | None, status: int | None, *, sent: bool) -> dict[str, Any]:
    return {"result": "failed", "cause": cause, "status": status, "request_sent": sent}


def _lookup(origin: str, connection: str) -> provider_request.Answer | None:
    """Ask Substrate about one connection; runs on a worker thread, and None is every failure.

    An error may carry the identifier, so nothing of it leaves this function.
    """
    try:
        url = artifacts.validate_download_url(origin + LOOKUP_PATH)
        return provider_request.send(
            url.geturl(), host=url.hostname, port=url.port or 443, max_bytes=_LOOKUP_BYTES,
            json_body={"connection": connection}, timeout=LOOKUP_SECONDS, user_agent=USER_AGENT, workers=_ASK_WORKERS,
            lookups=_ASK_LOOKUPS)
    except Exception:  # noqa: BLE001 - see the docstring
        return None


def _fetch(row: connected_sources.Provider, url: str, seconds: float) -> tuple[dict[str, Any], bytes]:
    """One request to the row's own address; runs on a worker thread and never raises.

    An unexpected error may carry the account in its text, so nothing of it leaves this function.
    """
    try:
        answer = provider_request.send(
            url, host=row.host, port=row.port, max_bytes=row.max_bytes, wait_header=row.wait_header,
            deadline=artifacts._monotonic() + seconds,  # noqa: SLF001 - the clock provider_request reads
            user_agent=USER_AGENT, workers=_WORKERS, lookups=_LOOKUPS)
        head = {"result": "answered", "status": answer.status, "wait_seconds": answer.wait_seconds}
        return head, answer.body if answer.status == 200 else b""  # an error can repeat the account
    except artifacts.SafeFetchError as error:
        return _failed(error.cause, error.status, sent=bool(getattr(error, "request_sent", False))), b""
    except Exception:  # noqa: BLE001 - see the docstring
        return _failed(None, None, sent=True), b""
