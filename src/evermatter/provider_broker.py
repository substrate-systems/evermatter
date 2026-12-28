"""The Cloud broker's provider route (`connected-sources`): one grant, one list, one request to a shipped address.

A cell sends a provider's key and the fields of a list. The broker takes the address, the method and the field names from
its own shipped row and never from the cell. It checks the grant that the gateway signed for exactly this list, the
platform's switch for the cell and the row's limits before it sends anything. It keeps no list, no answer and no link:
its counters hold only the provider's key, the outcome and a count, and it writes no log line for a request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import uuid
from collections import Counter, deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import jwt

from . import acquisition_policy, connected_sources, link_providers, list_delivery, provider_request
from . import client_artifacts as artifacts
from .acquisition_broker import UsedGrants, refusal
from .cli_ops import OpError
from .cloud_artifact_transport import GRANT_AUDIENCE, MAX_GRANT_CHARS
from .cloud_list_transport import (
    LIST_FIELDS,
    LIST_OPERATION,
    LIST_WINDOW_SECONDS,
    MAX_LIST_BYTES,
    list_digest,
)

if TYPE_CHECKING:
    from .artifact_broker import ArtifactBroker

#: The platform's switch, one JSON object: `providers` maps a provider's key to `{cellIds, allCells}`, `column` is the
#: deployment column of every cell and `cellColumns` the column of each cell that has its own.
SWITCH_ENV = "EVERMATTER_ARTIFACT_BROKER_PROVIDERS"
#: Requests to providers at one time. `provider_request` has workers of its own, so none of them holds up a file.
SLOTS = 8
#: Used grants kept until they expire. A grant lives one minute, so this is far above what the paces let through.
USED_GRANTS = 4096
MINUTE, DAY = 60.0, 86_400.0
_SEND_SECONDS = 5.0
#: How long the pace holds after a provider says that it is busy and names no time.
_BUSY_SECONDS = 60
#: Beyond this an expiry is no time at all, and no reader accepts it.
_MAX_EXPIRY = 1e15
_CLAIMS = {"v", "aud", "sub", "op", "jti", "issued_ms", "exp", "list_sha256"}
_BODY_FIELDS = {"cell", *LIST_FIELDS}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Switch:
    """For which cells each provider is on: the platform's own setting, which no cell can change."""

    cells: Mapping[str, frozenset[str]] = field(default_factory=dict)
    all_cells: frozenset[str] = frozenset()
    column: str = ""
    cell_columns: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls) -> Switch:
        """The switch from the environment; unset turns every provider off, and a malformed value refuses to start."""
        raw = os.environ.get(SWITCH_ENV, "").strip()
        if not raw:
            return cls()
        try:
            document = json.loads(raw)
            providers, column, own = document["providers"], document["column"], document["cellColumns"]
            for listed in providers.values():
                if set(listed) != {"cellIds", "allCells"} or type(listed["allCells"]) is not bool \
                        or type(listed["cellIds"]) is not list or any(type(cell) is not str for cell in listed["cellIds"]):
                    raise ValueError
            column = column or acquisition_policy.default_column(cloud=True)
            if set(document) != {"providers", "column", "cellColumns"} \
                    or any(name not in link_providers.COLUMNS for name in (column, *own.values())):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise ValueError(f"{SWITCH_ENV} must be the JSON object that the platform chart renders") from error
        if unknown := sorted(set(providers) - {row.key for row in connected_sources.rows()}):
            # A chart newer than this image may name one. It stays off; file and link fetches keep working.
            logger.warning("%s names providers that this broker cannot reach: %s", SWITCH_ENV, ", ".join(unknown))
        return cls(
            {key: frozenset(listed["cellIds"]) for key, listed in providers.items()},
            frozenset(key for key, listed in providers.items() if listed["allCells"]), column, dict(own))

    def on(self, row: connected_sources.Provider, cell: str) -> bool:
        """Whether the platform turned the row on for `cell` and the row is on in that cell's own column."""
        if row.key not in self.all_cells and cell not in self.cells.get(row.key, frozenset()):
            return False
        return connected_sources.on_for_cloud(row, self.cell_columns.get(cell, self.column))

    def anywhere(self, row: connected_sources.Provider) -> bool:
        """Whether the platform turned the row on for any cell."""
        return row.key in self.all_cells or bool(self.cells.get(row.key))


def _wait(sent: deque[float], limit: int, window: float, now: float) -> float:
    """The seconds until one more request keeps at most `limit` in any `window`; zero or less when it does now."""
    return sent[-limit] + window - now if len(sent) >= limit else 0.0


class Pace:
    """One provider's requests: all cells together in a minute, and each cell in a minute and in a day."""

    def __init__(self, limits: connected_sources.CloudLimits) -> None:
        self.limits = limits
        self.sent: deque[float] = deque(maxlen=limits.per_minute)
        self.cells: dict[str, deque[float]] = {}
        self.held_until = 0.0

    def take(self, cell: str, now: float) -> tuple[str, int] | None:
        """Count one request of `cell`, or return what limits it and the seconds to wait, counting nothing."""
        own = self.cells.get(cell) or deque(maxlen=self.limits.cell_per_day)
        for scope, wait in (
            ("cell", max(_wait(own, self.limits.cell_per_day, DAY, now),
                         _wait(own, self.limits.cell_per_minute, MINUTE, now))),
            ("provider", max(_wait(self.sent, self.limits.per_minute, MINUTE, now), self.held_until - now)),
        ):
            if wait > 0:
                return scope, math.ceil(wait)
        self.cells = {name: times for name, times in self.cells.items() if times and times[-1] + DAY > now}
        own.append(now)
        self.cells[cell] = own
        self.sent.append(now)
        return None

    def give_back(self, cell: str, taken: float) -> None:
        """Uncount a request that never reached the provider."""
        for times in (self.sent, self.cells.get(cell, ())):
            if taken in times:
                times.remove(taken)

    def hold(self, until: float) -> None:
        """Send nothing more for any cell until the time that the provider asked for."""
        self.held_until = max(self.held_until, until)


class ProviderBroker:
    """The provider half of the artifact broker. All state belongs to the broker's event loop."""

    def __init__(self, broker: ArtifactBroker) -> None:
        self.broker = broker
        self.switch = Switch.load()
        #: Apart from the grants for files and links, so no kind can crowd out another.
        self.grants = UsedGrants(USED_GRANTS)
        self.paces: dict[str, Pace] = {}
        self.active = 0
        self.counts: Counter[tuple[str, str]] = Counter()
        self.executor = ThreadPoolExecutor(max_workers=SLOTS, thread_name_prefix="provider-send")

    # ----- admission

    def _claims(self, scope: Mapping[str, Any]) -> dict[str, Any]:
        """The claims of the request's grant, read before its body so that nobody without a grant sends a long one."""
        found = [value for key, value in scope.get("headers", []) if key.lower() == b"authorization"]
        if len(found) != 1 or not found[0].startswith(b"Bearer ") or len(found[0]) > MAX_GRANT_CHARS + 7:
            raise refusal()
        try:
            claims = self.broker._verify_grant(found[0][7:].decode("ascii"), _CLAIMS)  # noqa: SLF001
            now_ms = int(time.time() * 1000)
            issued, expiry = claims["issued_ms"], claims["exp"]
            if (
                set(claims) != _CLAIMS
                or type(claims["v"]) is not int
                or claims["v"] != 1
                or claims["aud"] != GRANT_AUDIENCE
                or claims["op"] != LIST_OPERATION
                or type(issued) is not int
                or type(expiry) is not int
                # A restart forgets which grants were used, so it takes none from before it.
                or issued < self.broker.started_ms
                or issued > now_ms + 1000
                or not now_ms // 1000 < expiry <= issued // 1000 + LIST_WINDOW_SECONDS
                or type(claims["sub"]) is not str
                or not 0 < len(claims["sub"]) <= 256
                or type(claims["list_sha256"]) is not str
                or re.fullmatch(r"[0-9a-f]{64}", claims["list_sha256"]) is None
                or str(uuid.UUID(claims["jti"])) != claims["jti"]
            ):
                raise refusal()
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, KeyError, AttributeError) as error:
            raise refusal() from error
        return claims

    def _admit(self, claims: Mapping[str, Any], body: Mapping[str, Any]) -> connected_sources.Provider:
        """Match the list against its grant, then record the grant as used, so it is taken once whatever follows."""
        if set(body) != _BODY_FIELDS or type(body["cell"]) is not str or body["cell"] != claims["sub"]:
            raise refusal()
        # Over the values as they arrived, before anything trims them.
        if list_digest({name: body[name] for name in LIST_FIELDS}) != claims["list_sha256"]:
            raise refusal()
        now = int(time.time())
        if claims["exp"] <= now:  # it lapsed while the body arrived
            raise refusal()
        self.grants.claim(claims["jti"], claims["exp"], now)
        row = connected_sources.provider(body["provider"], "destination")
        if row is None:
            raise refusal()
        return row

    # ----- the request

    async def serve(self, scope, receive, send) -> None:
        key = "none"
        try:
            claims = self._claims(scope)
            body = await self.broker._body(scope, receive, MAX_LIST_BYTES)  # noqa: SLF001
            # No await from here until the request is on its worker: the grant, the switch and the limits hold together.
            row = self._admit(claims, body)
            key = row.key
            started = self._start(row, claims["sub"], body)
        except (artifacts.SafeFetchError, OpError, OSError, ValueError, TimeoutError) as error:
            self.counts[key, "refused"] += 1
            if getattr(error, "cause", None) == "busy":  # the used-grant table is full
                await _answer(send, _limited("provider", LIST_WINDOW_SECONDS))
            else:
                await self.broker._error(send)  # noqa: SLF001
            return
        if isinstance(started, dict):
            self.counts[key, started["result"]] += 1
            await _answer(send, started)
            return
        # A cell that hangs up does not stop the request: the provider may have the list already.
        await _answer(send, await asyncio.shield(started))

    def _start(self, row: connected_sources.Provider, cell: str,
               body: Mapping[str, Any]) -> dict[str, Any] | asyncio.Future[dict[str, Any]]:
        """Start the one request on a worker, or say why nothing is sent."""
        if row.cloud_limits is None or not self.switch.on(row, cell):
            return {"result": "off"}
        # The same validators as a direct delivery, which also trim the texts and drop every absent value.
        request = list_delivery.request_body(row, body, body["title"], body["tracks"])
        if self.active >= SLOTS:
            return _limited("provider", math.ceil(provider_request.TIMEOUT_SECONDS))
        pace = self.paces.setdefault(row.key, Pace(row.cloud_limits))
        now = time.monotonic()
        if (limit := pace.take(cell, now)) is not None:
            return _limited(*limit)
        self.active += 1
        future = asyncio.get_running_loop().run_in_executor(self.executor, _deliver, row, request)

        def finished(done: asyncio.Future[dict[str, Any]]) -> None:
            self.active -= 1
            if done.cancelled():
                return
            result = done.result()
            self.counts[row.key, result["result"]] += 1
            if result["result"] == "failed" and not result["request_sent"]:
                pace.give_back(cell, now)
            elif result.get("status") == 429:
                pace.hold(time.monotonic() + (result.get("wait_seconds") or _BUSY_SECONDS))

        future.add_done_callback(finished)
        return future

    # ----- metrics

    def metrics(self) -> bytes:
        """Prometheus text: how many requests ended in each way, by the provider's key."""
        name = "evermatter_artifact_broker_provider_requests_total"
        lines = [f"# TYPE {name} counter"]
        lines += [f'{name}{{provider="{key}",outcome="{outcome}"}} {count}'
                  for (key, outcome), count in sorted(self.counts.items())]
        return ("\n".join(lines) + "\n").encode()


def _limited(scope: str, wait_seconds: int) -> dict[str, Any]:
    return {"result": "limited", "scope": scope, "wait_seconds": max(1, wait_seconds)}


def _deliver(row: connected_sources.Provider, request: Mapping[str, Any]) -> dict[str, Any]:
    """Send the list to the row's own address; runs on a worker thread and never raises.

    An unexpected error may carry a part of the list in its text, so nothing of it leaves this function.
    """
    try:
        answer = provider_request.send(row.url, host=row.host, port=row.port, max_bytes=row.max_bytes, json_body=request,
                                       wait_header=row.wait_header)
        return {"result": "answered", "status": answer.status, "wait_seconds": answer.wait_seconds,
                "answer": _named(row, answer)}
    except artifacts.SafeFetchError as error:
        return {"result": "failed", "cause": error.cause, "status": error.status,
                "request_sent": bool(getattr(error, "request_sent", False))}
    except Exception:  # noqa: BLE001 - see the docstring; the cell hears that the list may have gone out
        return {"result": "failed", "cause": None, "status": None, "request_sent": True}


def _named(row: connected_sources.Provider, answer: provider_request.Answer) -> dict[str, Any]:
    """Only the answer fields that the row names, and a link only on the provider's own host."""
    if answer.status != 200:
        return {}  # an error can repeat the list
    try:
        document = json.loads(answer.body)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(document, dict):
        return {}
    link, expires = document.get(row.answer["link"]), document.get(row.answer["expires_at"])
    found: dict[str, Any] = {}
    if list_delivery.usable_link(link, row):
        found[row.answer["link"]] = link
    if type(expires) in (int, float) and -_MAX_EXPIRY < expires < _MAX_EXPIRY:
        found[row.answer["expires_at"]] = expires
    return found


async def _answer(send, result: Mapping[str, Any]) -> None:
    payload = json.dumps(result, separators=(",", ":")).encode("ascii")
    async with asyncio.timeout(_SEND_SECONDS):
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]})
        await send({"type": "http.response.body", "body": payload})
