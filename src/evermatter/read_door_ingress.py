"""The ingress's side of the read door: offer it a request, and take its reply only when it says it served one."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from . import read_door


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


@dataclass(frozen=True)
class DoorReply:
    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes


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

    def advertise(self, routes: read_door.Routes | None) -> None:
        self.routes = routes

    def wants(self, scope: dict[str, Any], body: bytes | None = None) -> bool:
        """Whether the door asks for this request. Without its body, whether the body is worth holding."""
        routes = self.routes
        if routes is None:
            return False
        return routes.may_take(scope) if body is None else routes.takes(scope, body)

    async def offer(
        self, scope: dict[str, Any], target: bytes, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> DoorReply | tuple[bytes, bytes]:
        """The door's whole reply, or the header that tells the worker why there is none.

        A door that is gone or silent past its budget loses its routes until it answers a probe again. A reply that
        comes later goes nowhere.
        """
        started = time.monotonic()
        request = httpx.Request(
            scope["method"], self._client.base_url.copy_with(raw_path=target), headers=headers, content=body)
        try:
            async with asyncio.timeout((read_door.BUDGET_MS + read_door.SILENCE_MS) / 1000):
                response = await self._client.send(request, stream=True)
                try:
                    content = b"".join([chunk async for chunk in response.aiter_raw()])
                finally:
                    await response.aclose()
        except TimeoutError:
            self.routes, reason = None, "door_silent"
        except httpx.HTTPError:
            self.routes, reason = None, "door_unreachable"
        else:
            outcome = b"".join(value for name, value in response.headers.raw if name.lower() == read_door.OUTCOME_HEADER)
            if outcome == read_door.SERVED:
                self._served += 1
                kept = [pair for pair in response.headers.raw if pair[0].lower() != read_door.OUTCOME_HEADER]
                return DoorReply(response.status_code, kept, content)
            reason = read_door.pass_reason(outcome) or "door_protocol"
        self._passes[reason] += 1
        return read_door.pass_header(reason, (time.monotonic() - started) * 1000)

    def status(self) -> dict[str, Any]:
        return {
            "advertised": None if self.routes is None else self.routes.as_json(),
            "served": self._served,
            "passes": dict(sorted(self._passes.items())),
        }

    async def aclose(self) -> None:
        self.routes = None
        await self._client.aclose()
