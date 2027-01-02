"""The page link's token, limits and answers, read from the contract that the gateway's page is built from too.

`infra/contracts/upload-page-v1.json` holds every sentence, state and time of the page that lets a person send one
file. This module reads the package's byte copy, so neither half writes a sentence of its own. An answer to a page
token carries only the contract's fields: the holder of a link may be anyone, so no refusal text, title, path, digest
or rule of the server is passed on.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

#: The package's byte copy of infra/contracts/upload-page-v1.json; tests/test_upload_page.py keeps it equal.
CONTRACT_FILE = Path(__file__).parent / "_contracts" / "upload-page-v1.json"
CONTRACT: Mapping[str, Any] = json.loads(CONTRACT_FILE.read_text(encoding="utf-8"))

TOKEN_PREFIX: str = CONTRACT["token"]["prefix"]
PASS_HEADER: str = CONTRACT["pass_header"]
PAGE_PATH: str = CONTRACT["routes"]["page"]["path"]
SEND_PATH: str = CONTRACT["routes"]["send"]["path"]
STATUS_PATH: str = CONTRACT["routes"]["status"]["path"]
STATUS_PURPOSE: str = CONTRACT["routes"]["status"]["proof_purpose"]
SENTENCES: Mapping[str, str] = CONTRACT["page_sentences"]
#: How long a link takes a file, and how long its status read answers after that.
SEND_SECONDS: int = CONTRACT["times_seconds"]["send"]
READ_AFTER_SECONDS: int = CONTRACT["times_seconds"]["read_after_send_end"]
#: The longest that one send may take: an older `arriving` says nothing about its file any more.
LONGEST_SEND_SECONDS: int = CONTRACT["times_seconds"]["longest_send"]
#: A send that brings no byte for this long is ended, so a lost connection does not hold the upload.
SILENT_SECONDS: int = CONTRACT["times_seconds"]["send_without_a_byte"]
OPEN_LINKS_MAX: int = CONTRACT["open_links_per_login"]
#: The status of a send that broke off. Never 408: a browser sends the same request again by itself after it.
BROKEN_OFF_HTTP: int = CONTRACT["send_http"]["send_broken_off"]

#: The code of a send whose connection ended before its last byte. Its upload takes another send.
UPLOAD_BROKEN_OFF = "UPLOAD_BROKEN_OFF"
#: The code of a page send whose file holds no byte.
UPLOAD_EMPTY = "UPLOAD_EMPTY"
#: The code of a page send while the server is starting or takes no writes.
UPLOAD_BUSY = "UPLOAD_BUSY"

_SECRET = re.compile(r"[0-9a-f]{64}")
_PASS = re.compile(r"[a-z0-9]{1,320}")

#: The refusal codes that the contract's closed list of reasons tells apart; every other code reads `other`.
_REASONS = {  # nosemgrep: ep-word-set -- this server's own refusal codes, mapped to the contract's reason keys
    UPLOAD_BROKEN_OFF: "send_broken_off",
    "SOURCE_HASH_MISMATCH": "other_file",
    UPLOAD_EMPTY: "empty",
    "HELD_UPLOAD_NO_SPACE": "no_room",
    "HELD_UPLOAD_QUOTA": "no_room",
    "MEDIA_SPACE_BUSY": "no_room",
    "MEDIA_ALLOWANCE_EXCEEDED": "no_room",
}


@dataclass(frozen=True)
class Answer:
    """One answer to a page token: what the page shows, and the HTTP status that carries it."""

    state: str
    http: int
    text: str
    again: bool
    max_bytes: int | None = None
    retry_after: int | None = None

    def body(self) -> dict[str, Any]:
        """The contract's fields and nothing else."""
        return {"state": self.state, "text": self.text, "again": self.again,
                **({"max_bytes": self.max_bytes} if self.max_bytes is not None else {})}

    def headers(self) -> dict[str, str]:
        """Nothing caches an answer that the next read may change."""
        return {"Cache-Control": "no-store",
                **({"Retry-After": str(self.retry_after)} if self.retry_after is not None else {})}


def page_token(secret: str, page_pass: str | None = None) -> str:
    """The token that a link carries: with the gateway's pass on Cloud, and the secret alone on a personal server."""
    return TOKEN_PREFIX + (f"{page_pass}." if page_pass is not None else "") + secret


def parse_token(value: object) -> str | None:
    """The secret of the page token that reaches the server, which never holds a pass; None for any other shape."""
    if not isinstance(value, str) or not value.startswith(TOKEN_PREFIX):
        return None
    secret = value[len(TOKEN_PREFIX):]
    return secret if _SECRET.fullmatch(secret) else None


def is_page_token(value: object) -> bool:
    """Whether a credential claims to be a page token, in a good shape or not: the page's answers are for both."""
    return isinstance(value, str) and value.startswith(TOKEN_PREFIX)


def valid_pass(value: object) -> str | None:
    """The gateway's pass as it came, or None when it does not have the contract's form."""
    return value if isinstance(value, str) and _PASS.fullmatch(value) else None


def digest(secret: str) -> str:
    """The only form in which the server stores a page secret."""
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def limit_text(max_bytes: int) -> str:
    """A limit as a person reads it, rounded down, so that a file of the named size is always taken."""
    for unit, size in (("MB", 1_000_000), ("KB", 1_000)):
        if max_bytes >= size:
            return f"{max_bytes // size:,} {unit}"
    return f"{max_bytes} bytes"


def reason_key(code: object) -> str:
    """The contract's reason for a refusal code."""
    return _REASONS.get(code, "other") if isinstance(code, str) else "other"


def answer(
    state: str, *, on: str, again: bool | None = None, code: object = None, max_bytes: int | None = None,
    http: int | None = None, retry_after: int | None = None,
) -> Answer:
    """The contract's row for one state, filled in.

    `on` is `send` or `read`. `again` chooses between the two rows of `not_saved`, `code` is the refusal whose reason
    that state names, and `http` is the refusal's own status. `max_bytes` is the link's limit: it fills the text that
    names the limit, and it goes out with each state whose row has that field.
    """
    (row,) = (row for row in CONTRACT["states"][state] if again is None or row["again"] is again)
    if on not in row["on"]:
        raise ValueError(f"the page contract has no {state} answer to a {on}")
    if on == "read":
        status = CONTRACT["read_http"].get(state, CONTRACT["read_http"]["every_other_state"])
    else:
        status = row["http"] if isinstance(row["http"], int) else http
        if status is None:
            raise ValueError(f"a {state} answer to a send needs the refusal's own status")
    text = row["text"].replace("{reason}", CONTRACT["reasons"][reason_key(code)])
    if "{limit}" in text:
        if max_bytes is None:
            raise ValueError(f"a {state} answer names the limit")
        text = text.replace("{limit}", limit_text(max_bytes))
    return Answer(
        state=state, http=status, text=text, again=row["again"],
        max_bytes=max_bytes if "max_bytes" in row.get("fields", ()) else None,
        retry_after=(retry_after or 60) if row.get("header") == "Retry-After" else None)


def no_answer() -> Answer:
    """The answer to a read that found nothing out: `unknown`, with a status that tells the page so.

    An `unknown` with status 200 speaks of a file that was sent. This one does not, so a page that has sent nothing
    says that Evermatter cannot be reached.
    """
    return replace(answer("unknown", on="read"), http=CONTRACT["read_http"]["unknown_without_an_answer"])


def is_busy(code: object, http: int) -> bool:
    """Whether a refusal says only that the server cannot save now: nothing about the file, and a later send may pass."""
    return http == 503 and reason_key(code) == "other"


def refusal_answer(
    code: object, http: int, *, again: bool, max_bytes: int, retry_after: int | None = None,
) -> Answer:
    """The answer to a send that kept nothing, by its refusal. `again` says that the link takes another send."""
    if again and is_busy(code, http):
        return answer("busy", on="send", retry_after=retry_after)
    if again and code == "TOO_LARGE":
        return answer("too_large", on="send", max_bytes=max_bytes)
    return answer("not_saved", on="send", again=again, code=code, http=http, max_bytes=max_bytes)


def stored_answer(status: Mapping[str, Any], *, on: str, now: float, max_bytes: int) -> Answer:
    """The answer for an upload's stored state.

    `status` is the upload's status as it reads now, with the private fields `arrived`, which says that every byte
    has come, and `arriving_since`. A state that this function does not know reads `unknown`, so a file is never
    denied by mistake.
    """
    state = status.get("state")
    # A used link does not take a second file, so a send hears that, where a read hears what became of the file.
    if on == "send" and state == "saved":
        return answer("used", on=on)
    if state == "not_received":
        if status.get("last_refusal") is not None:
            return answer("not_saved", on=on, again=True, code=status["last_refusal"], http=409, max_bytes=max_bytes)
        # A send that could not claim an upload which has nothing raced another one that gave it back.
        return answer("busy", on=on) if on == "send" else answer("ready", on=on, max_bytes=max_bytes)
    if state == "arriving" and not status.get("arrived"):
        since = status.get("arriving_since")
        if not isinstance(since, (int, float)) or now - since > LONGEST_SEND_SECONDS:
            return answer("unknown", on=on)
        return answer("arriving", on=on)
    if state == "arriving" or state == "redeeming":
        return answer("saving", on=on)
    if state == "saved":
        return answer("saved", on=on)
    if state == "failed" or state == "refused":
        return answer("not_saved", on=on, again=False, code=status.get("code"), http=409)
    if state == "held" or state == "waiting" or state == "kept":
        return answer("held", on=on)
    if state == "expired" or state == "not_found":
        return answer("ended", on=on)
    return answer("unknown", on=on)
