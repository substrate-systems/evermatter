"""`record_memory(action="deliver_list")`: hand a tracklist to a connected destination and return its import link.

The destination's row (`connected-sources`) names the address, the request fields, the item keys and limit, and the
answer fields that hold the link and its expiry. The call writes nothing to the vault: the calling skill records the
link on its own row. It never learns which tracks the destination matched; the person sees that on the import page.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse
from collections.abc import Mapping
from typing import Any

from . import client_artifacts as artifacts
from . import connected_sources, provider_request
from .cli_ops import OpError

DELIVERED, RETRY_LATER, FAILED = "delivered", "retry_later", "failed"
#: The longest text a request field may carry.
MAX_TEXT_CHARS = 2000
#: The longest import link reported as delivered; a usable link is far shorter.
MAX_LINK_CHARS = 2048


def _refuse(code: str, message: str, remediation: str, **details: Any) -> OpError:
    return OpError(code, message, remediation, details={"committed": False, **details})


def _text(value: Any, name: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if type(value) is not str or not value.strip() or len(value) > MAX_TEXT_CHARS:
        raise _refuse("INVALID_ARGUMENT", f"{name} is text of up to {MAX_TEXT_CHARS} characters",
                      f"Send {name} as plain text.")
    return value.strip()


def _row(connection: Any) -> connected_sources.Provider:
    if not isinstance(connection, Mapping) or "provider" not in connection or set(connection) - {
            "provider", "destination", "description"}:
        raise _refuse("INVALID_ARGUMENT", "connection is {provider, destination?, description?} for deliver_list",
                      "Send connection with the destination provider's name.")
    row = connected_sources.provider(connection["provider"], "destination")
    if row is None:
        names = ", ".join(connected_sources.keys("destination")) or "none"
        raise _refuse("CONNECTED_SOURCE_UNKNOWN", "Evermatter cannot deliver a list to that provider.",
                      f"Name one of these providers: {names}.", providers=connected_sources.keys("destination"))
    return row


def _items(row: connected_sources.Provider, rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or not rows:
        raise _refuse("INVALID_ARGUMENT", "rows lists the tracks, one object per track",
                      "Send rows as a list of tracks such as {\"title\": ..., \"artists\": [...]}.")
    if len(rows) > row.max_items:
        raise _refuse("CONNECTED_SOURCE_TOO_MANY", f"{row.label} takes at most {row.max_items} tracks in one list.",
                      f"Split the list into lists of at most {row.max_items} tracks and deliver each one.",
                      given=len(rows), limit=row.max_items)
    items = []
    for index, track in enumerate(rows):
        if not isinstance(track, Mapping) or set(track) - set(row.item_keys) or not isinstance(track.get("title"), str) \
                or not track["title"].strip():
            raise _refuse("INVALID_ARGUMENT", f"track {index} needs a title and only these keys: "
                          f"{', '.join(row.item_keys)}", "Give every track its title; drop any other key.",
                          index=index)
        items.append({name: _value(value, name, index) for name, value in track.items() if value is not None})
    return items


def _value(value: Any, name: str, index: int) -> str | list[str]:
    # Every track key is text, except a list of names: what a destination can match, never a number or a mapping.
    if type(value) is str and len(value) <= MAX_TEXT_CHARS:
        return value
    if type(value) is list and len(value) <= 50 and all(type(part) is str and len(part) <= MAX_TEXT_CHARS
                                                        for part in value):
        return value
    raise _refuse("INVALID_ARGUMENT", f"track {index} {name} is text of up to {MAX_TEXT_CHARS} characters, or a list "
                  "of up to 50 such names", f"Send {name} as plain text.", index=index)


def _usable(link: Any, row: connected_sources.Provider) -> bool:
    """Whether `link` is one the person can open: HTTPS on the destination's own host, with nothing hidden in it."""
    if type(link) is not str or len(link) > MAX_LINK_CHARS or any(ord(char) <= 0x20 or ord(char) == 0x7F
                                                                    for char in link):
        return False
    parsed = urllib.parse.urlsplit(link)
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and parsed.username is None and parsed.password is None
            and (host == row.host or host.endswith("." + row.host)))


def deliver(vault_root: Any, connection: Any, title: Any, rows: Any) -> dict[str, Any]:
    """Send one list to the destination; see the module docstring."""
    row = _row(connection)
    connected_sources.available(row)
    connected_sources.require_owner(vault_root, row)
    request = row.request
    body = {request["title"]: _text(title, "title", required=True), request["items"]: _items(row, rows)}
    for name in ("destination", "description"):
        if (value := _text(connection.get(name), name, required=False)) is not None:
            body[request[name]] = value
    diagnostics: dict[str, Any] = {"provider": row.key, "tracks": len(body[request["items"]])}
    try:
        answer = provider_request.send(row.url, host=row.host, port=row.port, max_bytes=row.max_bytes, json_body=body,
                                       wait_header=row.wait_header)
    except artifacts.SafeFetchError as error:
        failure = {**diagnostics, "cause": error.cause, "status": error.status}
        if getattr(error, "request_sent", False):
            # The list went out; only the answer failed, so the destination may hold it.
            return {"outcome": FAILED, "message": f"No import link came back from {row.label}, though it may have "
                    "received the list. Try again in a minute.", "diagnostics": {**failure, "request_sent": True}}
        return {"outcome": FAILED, "message": f"{row.label} could not be reached, so nothing was delivered; try again "
                "in a minute.", "diagnostics": failure}
    diagnostics["status"] = answer.status
    if answer.status == 429:
        wait = answer.wait_seconds or 60
        return {"outcome": RETRY_LATER, "message": f"{row.label} asked to wait {wait} seconds before the next list.",
                "retry_after_seconds": wait, "diagnostics": diagnostics}
    if answer.status == 400:
        raise _refuse("CONNECTED_SOURCE_REFUSED", f"{row.label} did not accept the list.",
                      "Check the destination name, or leave it out so the person chooses in the import page; "
                      "check that every track has a title.", **diagnostics, provider_message=_message(answer.body))
    if answer.status != 200:
        return {"outcome": FAILED, "message": f"{row.label} could not take the list just now; try again in a minute.",
                "diagnostics": diagnostics}
    try:
        document = json.loads(answer.body)
        link = document[row.answer["link"]]
        expires = document[row.answer["expires_at"]]
        if not _usable(link, row) or not isinstance(expires, (int, float)) or isinstance(expires, bool):
            raise ValueError
        expires_at = dt.datetime.fromtimestamp(expires / row.answer_per_second, dt.UTC)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return {"outcome": FAILED, "message": f"{row.label} took the list but sent back no link Evermatter can "
                "give you; try again in a minute.",
                "diagnostics": diagnostics}
    if expires_at <= dt.datetime.now(dt.UTC):
        # A link that has already lapsed cannot import anything, so nothing usable was delivered.
        return {"outcome": FAILED, "message": f"{row.label} returned a link that has already expired, so it cannot "
                "import anything. Try again in a minute.", "diagnostics": {**diagnostics, "expired": True}}
    expires_text = expires_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "outcome": DELIVERED,
        "message": f"Open this link to import the list through {row.label}; it works until {expires_text}.",
        "link": link, "expires_at": expires_text, "diagnostics": diagnostics,
    }


def _message(body: bytes) -> str | None:
    try:
        message = json.loads(body).get("message")
    except (ValueError, AttributeError):
        return None
    return message[:300] if isinstance(message, str) else None


def contract() -> dict[str, Any]:
    """What `read_instructions(topic="records.deliver_list")` adds: the destinations, the outcomes and the limits."""
    return {
        **connected_sources.contract("destination"),
        "connection": "{provider, destination?, description?}; title names the list and rows holds its items",
        "outcomes": {
            DELIVERED: "link opens the import page until expires_at; give the person the link",
            RETRY_LATER: "the destination is busy: wait retry_after_seconds, then send the same call",
            FAILED: "no usable link came back; the message says whether the destination may still hold the list",
        },
        "never": [
            "writes to the vault: record the link yourself where it belongs",
            "learns which items the destination matched: the person sees that on the import page",
        ],
    }
