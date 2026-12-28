"""What a Cloud cell and the platform's broker share to fetch from a connected source (`connected-sources`).

A cell sends the identifier of the person's connection, what it asks and the seconds that its refresh has left. It names
no account, no cell and no address: the broker takes the first two from Substrate's answer about the identifier, and
the third from its own shipped row. `infra/contracts/cloud-source-connection-v1.json` fixes the identifier and the header
that the gateway passes it in. The first half of this module is what both ends share; the second half is the cell's.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from . import client_artifacts as artifacts
from . import cloud_artifact_transport as transport
from . import cloud_list_transport, provider_request, wire_headers

#: Apart from the route for lists, so a broker from before sources answers 404 and nothing is taken for a list.
SOURCE_PATH = "/internal/sources/v1"
#: 256 random bits as base64url without padding. The identifier is the only credential of a fetch.
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{43}")
# nosemgrep: ep-word-set -- the closed wire fields of a source request.
REQUEST_FIELDS = frozenset({"provider", "connection", "ask", "after", "seconds"})
#: What a request asks: what the broker knows of the connection, the account's item count, or one page.
ASK_CONNECTION, ASK_COUNT, ASK_PAGE = "connection", "count", "page"
ASKS = (ASK_CONNECTION, ASK_COUNT, ASK_PAGE)
MAX_REQUEST_BYTES = 4 * 1024
#: The most seconds that a cell may say its refresh has left, so also the longest that a request waits for its turn.
MAX_SECONDS = 60
#: The largest lower bound of a page, in the cursor's own unit.
MAX_AFTER = 10**15
#: The longest wait that the broker names.
MAX_WAIT_SECONDS = 60 * 60
#: Ends the JSON line that starts an answer. The bytes after it are the provider's own answer, unchanged.
HEAD_END = b"\n"


# --- The cell -------------------------------------------------------------------------------------------------------

#: The gateway's word about the person's connection, sent for `records.refresh_source` only.
CONNECTION_HEADER = "x-exomem-source-connection"
_NO_CONNECTION, _LIVE_PREFIX = "none", "v1."
#: Why a request waits: the provider's pace for all cells, or a connection that nobody could check just now.
WAIT_TURN, WAIT_CHECK = "turn", "check"
#: The wait when the broker gives no usable answer, so a broker that is away is never called a fault of the provider.
AWAY_SECONDS = 60
#: The wait while a live connection names another cell: as long as the broker keeps an answer from before a move.
MOVING_SECONDS = 5 * 60
#: What the broker's answer may take beyond the seconds that its request names.
GRACE_SECONDS = 5.0
_HEAD_BYTES = 4 * 1024


class NotLive(Exception):
    """The connection ended, ran out, was replaced or never was; nothing was fetched."""


class SwitchedOff(Exception):
    """The platform does not fetch from this source for this cell; nothing was fetched."""


class Waits(Exception):
    """Nothing was fetched, and the caller may ask again after `wait_seconds`."""

    def __init__(self, cause: str, wait_seconds: int) -> None:
        super().__init__(cause)
        self.cause = cause
        self.wait_seconds = max(1, min(MAX_WAIT_SECONDS, wait_seconds))


@dataclass(frozen=True, slots=True)
class Live:
    """What the broker says about a live connection. No `repr` shows the account."""

    account: str = field(repr=False)
    #: The account's name before the person confirmed the new one in Home, or None.
    earlier_account: str | None = field(repr=False)
    expires_at: str


def arrived() -> str | None:
    """The identifier that the gateway passed with this call, or None when it says that no connection is live.

    Every other case raises `Waits`: a missing header and a failed lookup mean that nobody could check.
    """
    from fastmcp.server import dependencies

    value = None
    if transport._is_this_cell(os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")):  # noqa: SLF001 - the gateway's token
        value = wire_headers.read(dependencies.get_http_headers().get, CONNECTION_HEADER)
    if value == _NO_CONNECTION:
        return None
    if isinstance(value, str) and value.startswith(_LIVE_PREFIX) and IDENTIFIER.fullmatch(value[len(_LIVE_PREFIX):]):
        return value[len(_LIVE_PREFIX):]
    raise Waits(WAIT_CHECK, AWAY_SECONDS)


def look_up(provider: str, connection: str, *, seconds: float) -> Live:
    """Ask the broker for the connection: its account and its end. A connection that names another cell waits.

    A person's move is behind that: the broker's kept answer, or Substrate's own, still names the cell that served them
    before. Calling it ended would stop the schedule for good while Home shows the connection as live.
    """
    try:
        head, _body = _ask(provider, connection, ASK_CONNECTION, None,
                           named=max(1, min(MAX_SECONDS, int(seconds - GRACE_SECONDS))), most=0)
        if head["result"] != "live":
            raise ValueError
        account, earlier, cell, expires_at = (head[name] for name in ("account", "earlier_account", "cell", "expires_at"))
        if any(type(value) is not str for value in (account, cell, expires_at)) or type(earlier) not in (str, type(None)):
            raise ValueError
    except (artifacts.SafeFetchError, KeyError, ValueError):
        raise Waits(WAIT_CHECK, AWAY_SECONDS) from None
    if cell != os.environ.get("EVERMATTER_CLOUD_CELL_ID", ""):
        raise Waits(WAIT_CHECK, MOVING_SECONDS)
    return Live(account, earlier, expires_at)


def fetch(provider: str, connection: str, ask: str, after: int | None, *, seconds: float,
          most: int) -> provider_request.Answer:
    """The provider's own answer to one count or page, as a direct request returns it.

    Raises `NotLive`, `SwitchedOff` or `Waits` when nothing was fetched, and a `SafeFetchError` when the request to the
    provider failed or timed out.
    """
    # The way there and back takes its part of the caller's time, so the broker is given the rest.
    named = min(MAX_SECONDS, int(seconds - GRACE_SECONDS))
    if named < 1:  # the caller's own time is over, which is no wait at the source
        raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "no time is left for this request", cause="timeout")
    try:
        head, body = _ask(provider, connection, ask, after, named=named, most=most)
    except artifacts.SafeFetchError:  # the broker is away or hangs: it ends each request in the time that this names
        raise Waits(WAIT_CHECK, AWAY_SECONDS) from None
    try:
        if head["result"] == "failed":
            cause, status = head["cause"], head["status"]
            failure = artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the source gave no answer",
                                               cause=cause if cause in artifacts.CAUSES else None)
            failure.status = status if type(status) is int else None
            raise failure
        status, wait = head["status"], head["wait_seconds"]
        if head["result"] != "answered" or type(status) is not int or type(wait) not in (int, type(None)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Waits(WAIT_CHECK, AWAY_SECONDS) from None
    return provider_request.Answer(status, body, wait)


def _ask(provider: str, connection: str, ask: str, after: int | None, *, named: int,
         most: int) -> tuple[Mapping[str, Any], bytes]:
    """One request to the broker: the head and the body of its answer, or the exception that its result stands for."""
    address = os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "")
    if not address:
        raise SwitchedOff
    body = json.dumps({"provider": provider, "connection": connection, "ask": ask, "after": after, "seconds": named},
                      separators=(",", ":")).encode("ascii")
    status, raw = cloud_list_transport.exchange(address, SOURCE_PATH, body, headers={}, seconds=named + GRACE_SECONDS,
                                                most=_HEAD_BYTES + most)
    if status == 404:  # a broker from before this route
        raise SwitchedOff
    if status != 200:
        raise Waits(WAIT_CHECK, AWAY_SECONDS)
    line, _end, rest = raw.partition(HEAD_END)
    try:
        head = json.loads(line)
        result = head["result"]
        if result == "off":
            raise SwitchedOff
        if result == "not_live":
            raise NotLive
        if result in ("limited", "unknown"):
            wait = head["wait_seconds"]
            raise Waits(WAIT_TURN if result == "limited" else WAIT_CHECK, wait if type(wait) is int else AWAY_SECONDS)
    except (KeyError, TypeError, ValueError):
        raise Waits(WAIT_CHECK, AWAY_SECONDS) from None
    return head, rest
