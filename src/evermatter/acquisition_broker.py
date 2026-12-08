"""The Cloud broker's link fetch (`link-acquisition`): one `acquire` grant, one fetch, and no copy kept.

A cell asks the broker to fetch a link under a gateway-signed `acquire` grant. The broker checks the grant, takes a pool
slot, reads the site policy of the first and the final origin, fetches the item with the shared fetcher
(`acquisition_fetch`), and streams the staged bytes back with the origin's status and allow-listed headers. It keeps the
bytes only until the response ends. Used grants live in a table of their own, so a burst of link fetches cannot crowd
out the file grants of `artifact_broker`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import jwt

from . import acquisition_fetch, link_providers
from . import acquisition_policy as policy
from . import client_artifacts as artifacts
from .cloud_artifact_transport import (
    ACQUIRE_MAX_BYTES,
    ACQUIRE_OPERATION,
    ACQUIRE_WINDOW_SECONDS,
    CAUSE_KEY,
    GRANT_AUDIENCE,
    ORIGIN_HEADER_PREFIX,
    ORIGIN_STATUS_HEADER,
    ORIGIN_URL_HEADER,
    artifact_head_headers,
    url_digest,
)

if TYPE_CHECKING:
    from .artifact_broker import ArtifactBroker

SMALL_SLOTS_ENV = "EVERMATTER_ARTIFACT_BROKER_ACQUIRE_SMALL_SLOTS"
LARGE_SLOTS_ENV = "EVERMATTER_ARTIFACT_BROKER_ACQUIRE_LARGE_SLOTS"
USED_GRANTS_ENV = "EVERMATTER_ARTIFACT_BROKER_ACQUIRE_USED_GRANTS"
PER_CELL_ENV = "EVERMATTER_ARTIFACT_BROKER_ACQUIRE_SLOTS_PER_CELL"
#: Starting sizes, from the design: 12 slots at about one start per slot per second over the 15-minute window, rounded up.
DEFAULT_SMALL_SLOTS = 8
DEFAULT_LARGE_SLOTS = 4
DEFAULT_USED_GRANTS = 16_384
#: A cell's own lanes already bound its in-flight fetches to two; this cap is only the backstop, so
#: one vault can never hold the fleet's slots.
DEFAULT_PER_CELL = 2
#: The reservation action this deployment implements. The broker reads the pack for the columns that
#: declare it, but never keys on their names: a Cloud column may be added without a broker change.
BROKER_RESERVATION_ACTION = "link-only"
#: Requests that may wait for a slot of one pool; the rest end as busy at once.
DEFAULT_BACKLOG = 64
#: The broker fetches from the public web's HTTPS port only, as file fetches do; a test points it at a local origin.
ORIGIN_PORTS = frozenset({443})
_ACQUIRE_CLAIMS = {"v", "aud", "jti", "op", "sub", "url_sha256", "max_bytes", "issued_ms", "exp"}
_SEND_SECONDS = 60.0
_POOLS = ("small", "large")
#: The HTTP status of each closed cause the broker names; a fetch failure that names none is a bad gateway.
_STATUS_OF_CAUSE = {"busy": 503, "restarted": 409}


def refusal() -> artifacts.SafeFetchError:
    return artifacts.SafeFetchError("SAFE_FETCH_FAILED", "artifact broker request refused")


def _setting(name: str, default: int) -> int:
    """A positive-integer pool setting; a bad value refuses to start, naming the variable, rather than silently defaulting."""
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    if not value.isascii() or not value.isdigit() or int(value) <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return int(value)


class UsedGrants:
    """The `jti` of each used `acquire` grant until its expiry, apart from the file grants' table.

    Kept apart so neither kind can crowd out the other: an acquire grant lives 15 minutes, a file grant 60 seconds.
    """

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._expiry: dict[str, int] = {}
        self.full_at: float | None = None

    def __len__(self) -> int:
        return len(self._expiry)

    def claim(self, jti: str, expiry: int, now: int) -> None:
        """Record `jti` as used. A replay is refused; a full table ends the fetch as busy."""
        if self._expiry.get(jti, 0) > now:
            raise refusal()
        if len(self._expiry) >= self.capacity:
            self._expiry = {key: value for key, value in self._expiry.items() if value > now}
        if len(self._expiry) >= self.capacity:
            self.full_at = time.monotonic()
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "used grant table is full", cause="busy")
        self._expiry[jti] = expiry


class Pools:
    """The small and the large acquisition pools: slots apart from attachment fetches, and their saturation.

    All state belongs to the broker's event loop. A fetch that ends because no slot freed in time, or because the used-grant
    table was full, marks its pool saturated for one grant window, so a scrape sees it however briefly it lasted.
    """

    def __init__(self, small: int, large: int, backlog: int = DEFAULT_BACKLOG) -> None:
        self.backlog = backlog
        self.slots = {"small": small, "large": large}
        self._free = {name: asyncio.Semaphore(count) for name, count in self.slots.items()}
        self.in_use = dict.fromkeys(_POOLS, 0)
        self.waiting = dict.fromkeys(_POOLS, 0)
        self.cell_use: dict[str, int] = {}
        self.busy_at: dict[str, float] = {}

    async def take(self, name: str, *, timeout: float, sub: str = "", per_cell: int = 0) -> bool:
        """Wait for a slot until `timeout`; False when none freed, too many wait, or the cell is at its cap.

        `per_cell` is a backstop to the cell's own in-flight bound: a cell over its cap answers busy at
        once rather than queueing behind its own fetches. It does not mark the pool saturated — the pool
        itself still has room.
        """
        if self.waiting[name] >= self.backlog:
            # Each waiter holds one connection; a bound keeps a burst from exhausting the server's connection limit.
            self.busy_at[name] = time.monotonic()
            return False
        if sub and 0 < per_cell <= self.cell_use.get(sub, 0):
            return False
        self.waiting[name] += 1
        try:
            async with asyncio.timeout(timeout):
                await self._free[name].acquire()
        except TimeoutError:
            self.busy_at[name] = time.monotonic()
            return False
        finally:
            self.waiting[name] -= 1
        self.in_use[name] += 1
        if sub:
            self.cell_use[sub] = self.cell_use.get(sub, 0) + 1
        return True

    def give(self, name: str, sub: str = "") -> None:
        self.in_use[name] -= 1
        if sub:
            left = self.cell_use.get(sub, 0) - 1
            if left > 0:
                self.cell_use[sub] = left
            else:
                self.cell_use.pop(sub, None)
        self._free[name].release()

    def saturated(self, name: str) -> bool:
        busy = self.busy_at.get(name)
        recently = busy is not None and time.monotonic() - busy < ACQUIRE_WINDOW_SECONDS
        return recently or (self.in_use[name] >= self.slots[name] and self.waiting[name] > 0)


@dataclass
class _Slot:
    """The pool slot one fetch holds; empty while a promote waits, then `large` when the response proves too big."""

    pool: str = "small"
    #: The grant's `sub`, carried so the pool can release the cell's share once the fetch ends.
    cell: str = ""


@dataclass(frozen=True)
class _Admission:
    url: str
    max_bytes: int
    expiry: int
    #: The cell's link-acquisition setting, sent in the body, so a row the cell will not keep reads no body.
    setting: policy.Setting
    #: The grant's `sub`: the cell's name, which the per-cell slot cap keys on.
    cell: str


class AcquisitionBroker:
    """The `acquire` half of the artifact broker."""

    def __init__(self, broker: ArtifactBroker) -> None:
        self.broker = broker
        small = _setting(SMALL_SLOTS_ENV, DEFAULT_SMALL_SLOTS)
        large = _setting(LARGE_SLOTS_ENV, DEFAULT_LARGE_SLOTS)
        self.pools = Pools(small, large)
        self.grants = UsedGrants(_setting(USED_GRANTS_ENV, DEFAULT_USED_GRANTS))
        self.per_cell = _setting(PER_CELL_ENV, DEFAULT_PER_CELL)
        # One worker for each slot: a fetch holds a slot for as long as its worker thread runs.
        self.executor = ThreadPoolExecutor(max_workers=small + large, thread_name_prefix="acquire-fetch")

    # ----- admission

    def admit(self, grant: str, body: Mapping[str, object]) -> _Admission:
        """Validate the grant against the body, then record it as used. Raises a refusal, or busy, or restarted."""
        if not isinstance(grant, str) or not grant:
            raise refusal()
        try:
            claims = self.broker._verify_grant(grant, _ACQUIRE_CLAIMS)
            now_ms = int(time.time() * 1000)
            issued, expiry = claims["issued_ms"], claims["exp"]
            url, cell, cap = body["url"], body["cell"], body["max_bytes"]
            setting = policy.setting_from(body.get("setting"))
            if (
                set(claims) != _ACQUIRE_CLAIMS
                or set(body) - {"url", "cell", "max_bytes", "setting"}
                or type(claims["v"]) is not int
                or claims["v"] != 1
                or claims["aud"] != GRANT_AUDIENCE
                or claims["op"] != ACQUIRE_OPERATION
                or type(issued) is not int
                or type(expiry) is not int
                or issued > now_ms + 1000
                # The window is checked here, when the fetch starts, and never while it runs.
                or not now_ms // 1000 < expiry <= issued // 1000 + ACQUIRE_WINDOW_SECONDS
                or type(claims["max_bytes"]) is not int
                or claims["max_bytes"] != ACQUIRE_MAX_BYTES
                or not isinstance(cell, str)
                or not cell
                or len(cell) > 256
                or cell != claims["sub"]
                or not isinstance(url, str)
                or not isinstance(claims["url_sha256"], str)
                or re.fullmatch(r"[0-9a-f]{64}", claims["url_sha256"]) is None
                or url_digest(url) != claims["url_sha256"]
                or type(cap) is not int
                or cap < 1
                or str(uuid.UUID(claims["jti"])) != claims["jti"]
            ):
                raise refusal()
            jti = claims["jti"]
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, KeyError, AttributeError, UnicodeError) as error:
            raise refusal() from error
        if issued < self.broker.started_ms:
            # A grant signed before this broker started: the job waited in its cell across a restart.
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the broker restarted", cause="restarted")
        # No await between validation and admission: all state belongs to this ASGI event loop.
        self.grants.claim(jti, expiry, now_ms // 1000)
        return _Admission(_without_fragment(url), min(cap, claims["max_bytes"]), expiry, setting, cell)

    # ----- the request

    async def serve(self, scope, receive, send) -> None:
        loop = asyncio.get_running_loop()
        cancelled = threading.Event()
        slot: _Slot | None = None
        worker = None
        disconnected = None
        scratch: Path | None = None
        admitted = False
        started = False
        fetch: _Fetch | None = None
        try:
            body = await self.broker._body(scope, receive)
            authorization = [value for key, value in scope.get("headers", []) if key.lower() == b"authorization"]
            if len(authorization) != 1 or not authorization[0].startswith(b"Bearer "):
                raise refusal()
            admission = self.admit(authorization[0][7:].decode("ascii"), body)
            admitted = True
            disconnected = asyncio.create_task(self.broker._disconnected(receive))
            taking = asyncio.create_task(self.pools.take(
                "small", timeout=admission.expiry - time.time(), sub=admission.cell, per_cell=self.per_cell))
            await asyncio.wait({taking, disconnected}, return_when=asyncio.FIRST_COMPLETED)
            if not taking.done():
                taking.cancel()
                return
            if not taking.result():
                raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "no pool slot freed in time", cause="busy")
            slot = _Slot(cell=admission.cell)
            if disconnected.done():
                return
            scratch = Path(tempfile.mkdtemp(prefix="acquire-"))
            fetch = _Fetch(admission, scratch, cancelled, slot)
            worker = loop.run_in_executor(self.executor, fetch.run)
            await asyncio.wait({worker, disconnected}, return_when=asyncio.FIRST_COMPLETED)
            if disconnected.done():
                return
            try:
                staged = worker.result()
            except _NeedsLarge:
                # The head is read and nothing streams. The small slot frees at once, and the wait for a
                # large one runs here on the event loop — no executor worker, or a queue of large fetches
                # would exhaust the workers every page fetch needs.
                self.pools.give("small", admission.cell)
                slot.pool = ""
                waiting_large = asyncio.create_task(self.pools.take(
                    "large", timeout=max(0.0, admission.expiry - time.time()),
                    sub=admission.cell, per_cell=self.per_cell))
                await asyncio.wait({waiting_large, disconnected}, return_when=asyncio.FIRST_COMPLETED)
                if not waiting_large.done():
                    waiting_large.cancel()
                    return
                if not waiting_large.result():
                    raise artifacts.SafeFetchError(
                        "SAFE_FETCH_FAILED", "no large pool slot freed in time", cause="busy") from None
                slot.pool = "large"
                if disconnected.done():
                    return
                worker = loop.run_in_executor(self.executor, fetch.run)
                await asyncio.wait({worker, disconnected}, return_when=asyncio.FIRST_COMPLETED)
                if disconnected.done():
                    return
                staged = worker.result()
            headers = [
                *artifact_head_headers(staged),
                *_origin_headers(fetch.status, fetch.headers),
                (ORIGIN_URL_HEADER.encode(), fetch.final_url.encode("utf-8")[:2048]),
            ]
            # The cell may wait for its large lane once it has the head: the send may take as long as the grant's
            # window, plus the transfer of the staged bytes at the floor rate.
            async with asyncio.timeout(
                max(_SEND_SECONDS, admission.expiry - time.time()) + staged.size / artifacts.MIN_BYTES_PER_SECOND):
                started = True
                await send({"type": "http.response.start", "status": 200, "headers": headers})
                with staged.path.open("rb") as source:
                    while True:
                        if disconnected.done():
                            return
                        block = source.read(artifacts._CHUNK_SIZE)
                        await send({"type": "http.response.body", "body": block, "more_body": bool(block)})
                        if not block:
                            break
        except artifacts.SafeFetchError as error:
            if not started:
                await self._answer(send, error, admitted=admitted, fetch=fetch)
        except (OSError, ValueError, UnicodeError, TimeoutError):
            if not started:
                await self._answer(
                    send, artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the broker could not fetch the link"),
                    admitted=admitted, fetch=fetch)
        finally:
            cancelled.set()
            if disconnected is not None:
                disconnected.cancel()
            self._finish(worker, slot, scratch)

    def _finish(self, worker, slot: _Slot | None, scratch: Path | None) -> None:
        """Free the slot and the scratch directory once the worker thread has exited: it may still be writing into both."""

        def release(_future=None) -> None:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
            if slot is not None and slot.pool:
                self.pools.give(slot.pool, slot.cell)

        if worker is not None and not worker.done():
            worker.add_done_callback(release)
            worker.add_done_callback(lambda future: future.cancelled() or future.exception())
        else:
            if worker is not None and not worker.cancelled():
                worker.exception()
            release()

    async def _answer(self, send, error: artifacts.SafeFetchError, *, admitted: bool, fetch: _Fetch | None = None) -> None:
        """A refusal that names nothing before admission; after it, the cause, the origin's status and its allow-listed headers."""
        if not admitted and error.cause is None:
            await self.broker._error(send)
            return
        # An abort mid-stream holds no response of its own; the gate kept the origin's status and headers.
        status = error.status if error.status is not None else (fetch.status if fetch is not None else None)
        signals = error.headers or (fetch.headers if fetch is not None else {})
        payload = json.dumps({"code": error.code, CAUSE_KEY: error.cause}, separators=(",", ":")).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            *_origin_headers(status, signals),
        ]
        async with asyncio.timeout(_SEND_SECONDS):
            await send({"type": "http.response.start", "status": _STATUS_OF_CAUSE.get(error.cause, 502), "headers": headers})
            await send({"type": "http.response.body", "body": payload})

    # ----- metrics

    def metrics(self) -> bytes:
        """Prometheus text for the pools and the used-grant table, read by cellctl's saturation alert."""
        lines = []
        for metric, kind, values in (
            ("acquire_pool_slots", "gauge", {name: self.pools.slots[name] for name in _POOLS}),
            ("acquire_pool_in_use", "gauge", dict(self.pools.in_use)),
            ("acquire_pool_waiting", "gauge", dict(self.pools.waiting)),
        ):
            lines.append(f"# TYPE exomem_artifact_broker_{metric} {kind}")
            lines.extend(f'exomem_artifact_broker_{metric}{{pool="{name}"}} {value}' for name, value in values.items())
        grants_recent = self.grants.full_at is not None and time.monotonic() - self.grants.full_at < ACQUIRE_WINDOW_SECONDS
        saturated = {name: self.pools.saturated(name) for name in _POOLS} | {"grants": grants_recent}
        lines.append("# TYPE exomem_artifact_broker_acquire_saturated gauge")
        lines.extend(
            f'exomem_artifact_broker_acquire_saturated{{pool="{name}"}} {int(value)}' for name, value in saturated.items()
        )
        lines += [
            "# TYPE exomem_artifact_broker_acquire_grants_used gauge",
            f"exomem_artifact_broker_acquire_grants_used {len(self.grants)}",
            "# TYPE exomem_artifact_broker_acquire_grants_capacity gauge",
            f"exomem_artifact_broker_acquire_grants_capacity {self.grants.capacity}",
        ]
        return ("\n".join(lines) + "\n").encode()


def _without_fragment(url: str) -> str:
    """The address to fetch: the digest matched the exact string the gateway signed, and a fragment is never sent to an origin."""
    return urlsplit(url.strip())._replace(fragment="").geturl()


def _origin_headers(status: int | None, headers: Mapping[str, str]) -> list[tuple[bytes, bytes]]:
    """The origin status and each allow-listed origin header, as response headers a cell reads back."""
    found = []
    if status is not None:
        found.append((ORIGIN_STATUS_HEADER.encode(), str(status).encode("ascii")))
    for name in artifacts.SIGNAL_HEADERS:
        value = headers.get(name)
        if value is not None:
            # A header value never carries a control character into the response head.
            clean = "".join(char for char in value if char >= " " and char != "\x7f")[:512]
            found.append(((ORIGIN_HEADER_PREFIX + name).encode(), clean.encode("latin-1", errors="replace")))
    return found


class _EndedAtHop(Exception):
    """A redirect's target carried a row the cell will not keep: the fetch ends with the hop's head, unfetched."""

    def __init__(self, response: artifacts.FetchResponse) -> None:
        super().__init__(response.url)
        self.url = response.url
        self.status = response.status
        self.headers = dict(response.headers)


class _NeedsLarge(Exception):
    """The response's head names a large body: this pass ends here, and the wait for a large slot runs on the event loop."""


class _Fetch:
    """One fetch, run on a worker thread: the site policy, the item and the gates that check each response."""

    def __init__(
        self, admission: _Admission, scratch: Path, cancelled: threading.Event, slot: _Slot,
    ) -> None:
        self.admission = admission
        self.scratch = scratch
        self.cancelled = cancelled
        self.slot = slot
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.final_url = admission.url
        self.reservation: policy.Reservation | None = None
        self._site_policies: dict[str, policy.Reservation | None] = {}
        self._final_policies: dict[tuple[str, str], policy.Reservation | None] = {}

    def run(self) -> artifacts.StagedArtifact:
        url = self.admission.url
        if url not in self._site_policies:
            # A large or size-unknown body is fetched twice in one job: the first pass ends at the head so the
            # large-slot wait holds neither the origin connection nor a broker worker, and this pass reuses its policy reads.
            self._site_policies[url] = acquisition_fetch.site_policy(
                url, self.scratch, stop=self.cancelled, allowed_ports=ORIGIN_PORTS)
        self._check_reservation(self._site_policies[url])
        try:
            staged = acquisition_fetch.fetch_item(
                url, self.scratch, max_bytes=self.admission.max_bytes, stop=self.cancelled, gate=self._gate,
                hop_gate=self._hop, allowed_ports=ORIGIN_PORTS)
        except _EndedAtHop as ended:
            # The head the cell sees is the hop's: its gate picks the same row and verdict from it.
            self.final_url, self.status, self.headers = ended.url, ended.status, ended.headers
            fd, path = tempfile.mkstemp(prefix="acquire-empty-", dir=self.scratch)
            os.close(fd)
            staged = artifacts.StagedArtifact(
                "link", Path(path), 0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                "application/octet-stream", "empty")
        if self.reservation is not None:
            # A `record` column's cell reads the reservation from the head's own allow-listed signals.
            self.headers.setdefault("tdm-reservation", "1")
            if self.reservation.policy:
                self.headers.setdefault("tdm-policy", self.reservation.policy)
        return staged

    def _check_reservation(self, reservation: policy.Reservation | None) -> None:
        """Apply the reservation action the broker implements; the cell's setting never steers this.

        A reservation's cost lands on the deployment that runs the broker. The pack, not a column
        name in this code, proves that action is one a Cloud column declares.
        """
        if reservation is None:
            return
        if not link_providers.reservation_columns(BROKER_RESERVATION_ACTION):
            raise RuntimeError("link-providers.yaml declares no link-only deployment column")
        if BROKER_RESERVATION_ACTION == "link-only":
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", policy.REASON_TDM, cause="tdm_reserved")
        self.reservation = self.reservation or reservation

    def _hop(self, response: artifacts.FetchResponse) -> None:
        """End the fetch on a hop whose host's row or override the cell does not fetch."""
        host = acquisition_fetch._origin(response.url)[0]
        if policy.host_row(host) is None and policy.host_override(host, self.admission.setting) is None:
            return  # the fallback's link-only state is about unmatched content, not this host
        if policy.verdict(policy.row_for(host, None), host, self.admission.setting).state != "on":
            raise _EndedAtHop(response)

    def _gate(self, response: artifacts.FetchResponse) -> int | None:
        self._check_reservation(policy.tdm_header(response.headers))
        host = acquisition_fetch._origin(response.url)[0]
        row = policy.row_for(host, response.headers.get("content-type"))
        declared = response.headers.get("content-length", "")
        size = int(declared) if declared.isascii() and declared.isdigit() else None
        self.status, self.headers, self.final_url = response.status, dict(response.headers), response.url
        verdict = policy.verdict(row, host, self.admission.setting)
        # A row the cell will not keep is a cap of zero: the fetcher stages an empty artifact and reads no body.
        # The verdict runs before the site-policy read so a kept-link final host costs no policy fetch.
        if verdict.state != "on":
            return 0
        key = (self.admission.url, response.url)
        if key not in self._final_policies:
            self._final_policies[key] = acquisition_fetch.final_site_policy(
                self.admission.url, response.url, self.scratch, stop=self.cancelled, allowed_ports=ORIGIN_PORTS)
        self._check_reservation(self._final_policies[key])
        # The request's cap is the largest a candidate row allows; the row this response picked narrows it.
        bound = min(row.max_bytes, self.admission.max_bytes)
        if (size or bound) > policy.SMALL_LANE_BYTES:
            if self.slot.pool == "small":
                # The pass ends at the head: the wait for a large slot runs on the event loop and holds
                # neither this worker nor the small slot, or a queue of large fetches would stall every
                # page fetch fleet-wide. The body is fetched again once the slot is held.
                raise _NeedsLarge()
            return bound
        # A small slot's scratch share is sized for the small lane: a body that outgrows its Content-Length stops there.
        return min(bound, policy.SMALL_LANE_BYTES)

