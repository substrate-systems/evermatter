"""A Cloud cell hands a list to a connected destination through the platform's broker (`connected-sources`).

A cell has no way out to the internet. It sends the provider's key and the list, exactly as the person's client sent
them, with the grant that the gateway signed for that list. The broker builds the provider request itself, from its own
shipped row, so nothing here names an address, a method or a header. This module also holds what both ends share: the
path, the size limit and the digest that the grant binds.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from collections.abc import Mapping
from functools import partial
from typing import Any

from . import client_artifacts as artifacts
from . import cloud_artifact_transport as transport
from . import provider_request, wire_headers

PROVIDER_PATH = "/internal/providers/v1"
#: The grant for a list. It is no tool name and no artifact lane, so no grant for a file or a link is valid here.
LIST_OPERATION = "deliver_list"
#: How long that grant lives after the gateway issued it.
LIST_WINDOW_SECONDS = 60
#: The largest request body for one list, counted in UTF-8 as sent. Only `PROVIDER_PATH` takes this much.
MAX_LIST_BYTES = 256 * 1024
# nosemgrep: ep-word-set -- the closed wire fields of a list delivery, in the order that the digest fixes.
LIST_FIELDS = ("provider", "title", "destination", "description", "tracks")
# nosemgrep: ep-word-set -- the closed wire fields of one track, in the order that the digest fixes.
TRACK_FIELDS = ("title", "artists", "album", "isrc")
#: What limited a delivery: the pace of the provider for all cells, or this cell's own share.
LIMIT_SCOPES = ("provider", "cell")
#: The longest wait that the broker names: a cell's daily limit frees within a day.
MAX_LIMIT_SECONDS = 24 * 60 * 60
#: The largest answer of the broker; it holds one link and its expiry.
_MAX_ANSWER_BYTES = 32 * 1024
#: The broker's own time: to read the list, to ask the provider and to answer.
_BROKER_SECONDS = provider_request.TIMEOUT_SECONDS + 15.0


class SwitchedOff(Exception):
    """The platform does not deliver lists to this provider for this cell; nothing was sent."""


class NotAccepted(Exception):
    """The broker refused the grant or the list; nothing was sent."""


class Limited(Exception):
    """A limit was reached; nothing was sent."""

    def __init__(self, scope: str, wait_seconds: int) -> None:
        super().__init__(scope)
        self.scope = scope
        self.wait_seconds = wait_seconds


class TooLarge(Exception):
    """The list is larger than one request may be; nothing was sent."""


def list_digest(fields: Mapping[str, Any]) -> str:
    """The digest that a grant binds: every value as the client sent it, in one fixed order.

    `infra/contracts/cloud-list-delivery-grant-v1.json` holds the shared vectors. A field that the digest does not
    cover, a value of another type and a text that is no valid Unicode raise ValueError.
    """
    if set(fields) != set(LIST_FIELDS) or type(fields["tracks"]) is not list or not fields["tracks"]:
        raise ValueError("a list delivery has exactly its own fields")
    provider, title, destination, description, tracks = (fields[name] for name in LIST_FIELDS)
    if type(provider) is not str or type(title) is not str or any(
            value is not None and type(value) is not str for value in (destination, description)):
        raise ValueError("a list delivery names its provider and its texts as text")
    ordered = []
    for track in tracks:
        if type(track) is not dict or set(track) - set(TRACK_FIELDS) or type(track.get("title")) is not str:
            raise ValueError("a track has a title and only its own fields")
        for name in TRACK_FIELDS[1:]:
            value = track.get(name)
            if value is not None and type(value) is not str and not (
                    type(value) is list and all(type(part) is str for part in value)):
                raise ValueError("a track value is text or a list of texts")
        ordered.append([track.get(name) for name in TRACK_FIELDS])
    text = json.dumps([provider, title, destination, description, ordered], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _grant(cell: str) -> str | None:
    """The grant that arrived with this call, or None. The broker verifies it; the cell only passes it on."""
    from fastmcp.server import dependencies

    if not transport._is_this_cell(cell):  # noqa: SLF001 - the one check of the gateway's own token
        return None
    grant = wire_headers.read(dependencies.get_http_headers().get, transport.GRANT_HEADER)
    return grant if isinstance(grant, str) and 0 < len(grant) <= transport.MAX_GRANT_CHARS else None


def _lost(cause: str | None, *, sent: bool) -> artifacts.SafeFetchError:
    failure = artifacts.SafeFetchError("SAFE_FETCH_FAILED", "no answer came from the platform", cause=cause)
    failure.request_sent = sent
    return failure


def send(provider: str, connection: Mapping[str, Any], title: str, rows: list[Any]) -> provider_request.Answer:
    """Hand one list to the broker once, and return the provider's answer as a direct request would.

    Raises `SwitchedOff`, `NotAccepted`, `Limited` or `TooLarge` when nothing was sent, and a `SafeFetchError` whose
    `request_sent` says whether the list may have gone out. It never sends a list a second time.
    """
    address = os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "")
    cell = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")
    if not address:
        raise SwitchedOff
    # The texts go out untouched: the grant binds them as the client wrote them, and the broker trims after its check.
    body = json.dumps(
        {"cell": cell, "provider": provider, "title": title, "destination": connection.get("destination"),
         "description": connection.get("description"), "tracks": rows},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_LIST_BYTES:
        raise TooLarge
    grant = _grant(cell)
    if grant is None:
        # A gateway that signs no grant for a list does not deliver one: the platform has this turned off.
        raise SwitchedOff
    status, raw = exchange(address, PROVIDER_PATH, body, headers={"Authorization": f"Bearer {grant}"},
                           seconds=_BROKER_SECONDS, most=_MAX_ANSWER_BYTES)
    if status == 404:  # a broker from before this route
        raise SwitchedOff
    if status == 403:
        raise NotAccepted
    if status == 503:  # the server refuses a connection over its limit before it reads the request
        raise _lost("busy", sent=False)
    if status != 200:
        raise _lost(None, sent=True)
    return _read(raw)


def exchange(address: str, path: str, body: bytes, *, headers: Mapping[str, str], seconds: float,
             most: int) -> tuple[int, bytes]:
    """Post one JSON body to the broker, and return its status and its answer of at most `most` bytes within `seconds`.

    A `SafeFetchError` says in `request_sent` whether the broker may have received the body.
    """
    deadline = artifacts._monotonic() + seconds  # noqa: SLF001 - the fetcher's own clock
    connection = transport._PrivateConnection(  # noqa: SLF001 - the shared connection to the literal broker address
        *transport.broker_endpoint(address), timeout=seconds)  # not the fetcher's shorter limit; `bounded` holds it
    cancel = partial(artifacts._cancel_connection, connection)  # noqa: SLF001 - the fetcher's own interrupt

    def bounded(operation: Any) -> Any:
        return artifacts._bounded_retrieval_call(  # noqa: SLF001
            operation, deadline=deadline, cancel=cancel, slots=provider_request.WORKERS, longest=seconds)

    started = False
    try:
        # Connect first, so a broker that cannot be reached is known to have received nothing.
        bounded(connection.connect)
        started = True
        bounded(partial(connection.request, "POST", path, body=body, headers={
            **headers, "Content-Type": "application/json", "Accept-Encoding": "identity"}))
        response = bounded(connection.getresponse)
        raw = bounded(partial(response.read, most + 1))
        if len(raw) > most:
            raise _lost("too_large", sent=True)
        return response.status, raw
    except artifacts.SafeFetchError as error:
        error.request_sent = started
        raise
    except (OSError, http.client.HTTPException) as error:
        raise _lost(artifacts._cause_of(error), sent=started) from error  # noqa: SLF001
    finally:
        connection.close()


def _read(raw: bytes) -> provider_request.Answer:
    """The provider's answer out of the broker's, or the exception that the broker's result stands for."""
    try:
        document = json.loads(raw)
        result = document["result"]
        if result == "off":
            raise SwitchedOff
        if result == "limited":
            scope, wait = document["scope"], document["wait_seconds"]
            if scope not in LIMIT_SCOPES or type(wait) is not int:
                raise ValueError
            raise Limited(scope, max(1, min(MAX_LIMIT_SECONDS, wait)))
        if result == "failed":
            cause, status = document["cause"], document["status"]
            failure = _lost(cause if cause in artifacts.CAUSES else None, sent=document["request_sent"] is not False)
            failure.status = status if type(status) is int else None
            raise failure
        status, wait, answer = document["status"], document["wait_seconds"], document["answer"]
        if result != "answered" or type(status) is not int or not isinstance(answer, dict) \
                or (wait is not None and type(wait) is not int):
            raise ValueError
    except (ValueError, KeyError, TypeError) as error:
        raise _lost(None, sent=True) from error
    return provider_request.Answer(status, json.dumps(answer).encode("ascii"), wait)
