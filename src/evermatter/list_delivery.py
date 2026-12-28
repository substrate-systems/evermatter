"""`record_memory(action="deliver_list")`: hand a tracklist to a connected destination and return its import link.

The destination's row (`connected-sources`) names the address, the request fields, the item keys and limit, and the
answer fields that hold the link and its expiry. A personal server sends the list itself; a Cloud cell hands it to the
platform's broker (`cloud_list_transport`), and one reply is built from either answer. The call writes nothing to the vault: the calling skill records the
link on its own row. It never learns which tracks the destination matched; the person sees that on the import page.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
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
#: The most names a list-valued track key carries, such as a track's artists.
MAX_NAMES = 50
#: A link's host and optional port, as DNS spells them. `urlsplit` keeps a backslash, `%2f` or U+2028 inside the host,
#: and a browser opens the part before it, so the shape is checked before the host is compared.
_NETLOC = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?")  # nosemgrep: ep-word-search -- a DNS host format


def _refuse(code: str, message: str, remediation: str, **details: Any) -> OpError:
    return OpError(code, message, remediation, details={"committed": False, **details})


def _text(value: Any, name: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if type(value) is not str or not value.strip() or len(value) > MAX_TEXT_CHARS:
        raise _refuse("INVALID_ARGUMENT", f"{name} is text of up to {MAX_TEXT_CHARS} characters",
                      f"Send {name} as text of 1 to {MAX_TEXT_CHARS} characters.")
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
        # The title is the one key the destination schema requires, and the check above holds it to text.
        items.append({name: _value(value, f"track {index} {name}", index, names=name != "title")
                      for name, value in track.items() if value is not None})
    return items


def _value(value: Any, field: str, index: int, *, names: bool) -> str | list[str]:
    """A track value: text, or for a key that `names` allows, a list of names; never a number or a mapping."""
    parts = value if names and type(value) is list else [value]
    if any(type(part) is not str for part in parts):
        shape = "text, or a list of names that are each text" if names else "text"
        raise _refuse("INVALID_ARGUMENT", f"{field} is {shape}", f"Send {field} as {shape}.", index=index)
    if len(parts) > MAX_NAMES:
        raise _refuse("INVALID_ARGUMENT", f"{field} lists {len(parts)} names; the most is {MAX_NAMES}",
                      f"Keep at most {MAX_NAMES} names in {field}.", index=index)
    if any(len(part) > MAX_TEXT_CHARS for part in parts):
        raise _refuse("INVALID_ARGUMENT", f"{field} holds text longer than {MAX_TEXT_CHARS} characters",
                      f"Shorten {field} to at most {MAX_TEXT_CHARS} characters"
                      f"{' per name' if parts is value else ''}.", index=index)
    return value


def usable_link(link: Any, row: connected_sources.Provider) -> bool:
    """Whether `link` is one the person can open: HTTPS on the destination's own host, with nothing hidden in it."""
    if type(link) is not str or len(link) > MAX_LINK_CHARS or any(ord(char) <= 0x20 or ord(char) == 0x7F
                                                                    for char in link):
        return False
    parsed = urllib.parse.urlsplit(link)
    host = parsed.hostname or ""
    # The netloc shape also refuses user information, which needs an `@`.
    return (parsed.scheme == "https" and _NETLOC.fullmatch(parsed.netloc) is not None
            and (host == row.host or host.endswith("." + row.host)))


def request_body(row: connected_sources.Provider, connection: Mapping[str, Any], title: Any, rows: Any) -> dict[str, Any]:
    """The provider's request, built from the row's own field names; a personal server and the platform's broker share it."""
    request = row.request
    body = {request["title"]: _text(title, "title", required=True), request["items"]: _items(row, rows)}
    for name in ("destination", "description"):
        if (value := _text(connection.get(name), name, required=False)) is not None:
            body[request[name]] = value
    return body


def _span(seconds: int) -> str:
    """A wait as a person says it."""
    if seconds < 120:
        return f"{seconds} seconds"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} minutes" if minutes < 120 else f"{math.ceil(minutes / 60)} hours"


def _by_broker(row: connected_sources.Provider, connection: Mapping[str, Any], title: Any, rows: Any,
               diagnostics: Mapping[str, Any]) -> provider_request.Answer | dict[str, Any]:
    """The provider's answer through the platform's broker, or the reply when the platform sent nothing."""
    from . import cloud_list_transport as transport

    try:
        return transport.send(row.key, connection, title, rows)
    except transport.SwitchedOff:
        raise connected_sources.off(row) from None
    except transport.TooLarge:
        raise _refuse("CONNECTED_SOURCE_TOO_LARGE", "The texts of this list are together too long to send at once.",
                      "Split the list into two or more smaller lists and deliver each one.",
                      limit_bytes=transport.MAX_LIST_BYTES) from None
    except UnicodeEncodeError:
        raise _refuse("INVALID_ARGUMENT", "a text of the list holds a character that is no valid Unicode",
                      "Remove the broken character from the title, the description or the track, and send the list "
                      "again.") from None
    except transport.Limited as limit:
        wait = limit.wait_seconds
        cause = (f"You have sent as many lists to {row.label} as this service allows for now"
                 if limit.scope == "cell" else f"Many lists are on their way to {row.label} just now")
        return {"outcome": RETRY_LATER, "message": f"{cause}, so nothing was sent. Wait {_span(wait)}, then send this "
                "list again.", "retry_after_seconds": wait, "diagnostics": {**diagnostics, "limit": limit.scope}}
    except transport.NotAccepted:
        return {"outcome": FAILED, "message": "This service could not confirm the list, so nothing was delivered; send "
                "it once more.", "diagnostics": {**diagnostics, "cause": "not_accepted", "status": None}}


def deliver(vault_root: Any, connection: Any, title: Any, rows: Any) -> dict[str, Any]:
    """Send one list to the destination; see the module docstring."""
    row = _row(connection)
    connected_sources.available(row)
    connected_sources.require_owner(vault_root, row)
    # Checked here on Cloud too, so a caller hears what to change before the list goes to the broker.
    body = request_body(row, connection, title, rows)
    diagnostics: dict[str, Any] = {"provider": row.key, "tracks": len(body[row.request["items"]])}
    try:
        if connected_sources.through_broker():
            answer = _by_broker(row, connection, title, rows, diagnostics)
            if isinstance(answer, dict):
                return answer
        else:
            answer = provider_request.send(row.url, host=row.host, port=row.port, max_bytes=row.max_bytes,
                                           json_body=body, wait_header=row.wait_header)
    except artifacts.SafeFetchError as error:
        failure = {**diagnostics, "cause": error.cause, "status": error.status}
        if getattr(error, "request_sent", False):
            # The list went out; only the answer failed, so the destination may hold it.
            return {"outcome": FAILED, "message": f"No import link came back from {row.label}, though it may have "
                    "received the list. Try again in a minute.", "diagnostics": {**failure, "request_sent": True}}
        away = "This service could not send the list" if connected_sources.through_broker() else (
            f"{row.label} could not be reached")
        return {"outcome": FAILED, "message": f"{away}, so nothing was delivered; try again in a minute.",
                "diagnostics": failure}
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
        if not usable_link(link, row) or not isinstance(expires, (int, float)) or isinstance(expires, bool):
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
