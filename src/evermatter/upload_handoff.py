"""Single-use byte-upload tickets delegated by a verified MCP session."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import math
import os
import secrets
import shlex
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from filelock import FileLock

from . import (
    artifact_recovery,
    auth_sessions,
    cloud_cell,
    cloud_origin,
    held_uploads,
    private_state,
    upload_sessions,
    upload_tokens,
)
from .governance import principal, raw_protection

TOKEN_PREFIX = "exomem-upload:"
RESUMABLE_PREFIX = "exomem-upload-resumable:"
#: A save call's own credential on a personal server: it carries no send right, only the right to be
#: measured and exchanged for a ticket through `prepare_upload`, once.
CLAIM_PREFIX = "exomem-upload-claim:"
#: The route a claim's served line posts its claim and the file's measured size to.
CLAIM_PATH = "/upload/exchange"
#: The exchange answers in response headers, which the served line reads with `curl -D`; a refusal's
#: `outcome` field leads its JSON body. The header names match the planned Cloud exchange contract
#: (infra contract cloud-upload-sessions-v1, not yet on main).
EXCHANGE_TOKEN_HEADER = "Exomem-Upload-Token"
EXCHANGE_KIND_HEADER = "Exomem-Upload-Kind"
EXCHANGE_TARGET_HEADER = "Location"
#: The header values the exchange answers: the ticket's shape and the route the send posts to.
EXCHANGE_SEND_KIND = "upload"
EXCHANGE_SESSION_KIND = "upload-resumable"
#: Lanes a ticket may name. The import lane is a ticket's alone: bearer tokens and `exomem attach` stay on the two lanes.
HANDOFF_LANES = (*upload_tokens.UPLOAD_LANES, held_uploads.IMPORT_LANE)
_TICKET_BYTES = 32
STORE_DIRNAME = "upload-handoffs"
# A downgraded worker can only look up a nonce in the legacy store.
_SOURCE_TICKET_STORE = "source-upload-handoffs"
UNAVAILABLE_REASON = "no usable upload handoff"
#: The upload route's content-free refusal for a ticket it cannot use: a new upload is always a valid way on.
TICKET_UNUSABLE_REASON = f"{UNAVAILABLE_REASON}; request a new one with upload_files"
#: Every refused `/upload` claim's reason: neutral, because a save-bound send cannot use `upload_files`.
REFUSED_CLAIM_REASON = f"{UNAVAILABLE_REASON}. Request a new handoff before trying again"
#: A one-shot ticket's sends: a send that keeps nothing leaves the ticket usable, up to this many sends in all.
MAX_SENDS = 5
#: A claimed ticket is spent when its send may have kept bytes, so such a refusal says so.
SPENT_REMEDY = "This upload is used now; a retry needs a new one from upload_files."
#: The spent remedy of a bound send's refusal: its upload came from the save call, never `upload_files`.
BOUND_SPENT_REMEDY = "This upload is used now; call the save again for a new one."
#: What a refusal says when its send kept nothing and the ticket was put back.
RETRY_REMEDY = "Nothing was kept and this upload still works: fix the cause and send the file again."
#: The private store of per-ticket status records. It is never the ticket store: `claim_upload`
#: deletes a ticket record to spend it, while its status lives on to the record's `expires`.
STATUS_STORE_DIRNAME = "upload-status"
_now = time.time


class SourceOriginBusy(ValueError):
    """The issuing login could not be checked. Retry without replacing the ticket."""

    def __init__(self) -> None:
        super().__init__("UPLOAD_ORIGIN_BUSY: the issuing login cannot be checked yet")


class SourceTicketSpent(ValueError):
    """The service removed a ticket but could not confirm durable consumption."""


def _unavailable() -> ValueError:
    return ValueError("UPLOAD_HANDOFF_UNAVAILABLE: " + UNAVAILABLE_REASON)


def parse_ticket(value: object, *, resumable: bool = False, claim: bool = False) -> str | None:
    """Return the canonical nonce from an upload ticket or claim, or None for any other shape."""
    prefix = CLAIM_PREFIX if claim else (RESUMABLE_PREFIX if resumable else TOKEN_PREFIX)
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    nonce = value[len(prefix):]
    # The wire format fixes 256 bits as 64 lowercase hexadecimal characters.
    try:
        if len(nonce) == 2 * _TICKET_BYTES and bytes.fromhex(nonce).hex() == nonce:
            return nonce
    except ValueError:
        pass
    return None


def settle_consumption(vault_root: Path) -> None:
    """Flush deletions by excluded older workers before cancellation format activation."""
    store = private_state.store(vault_root, STORE_DIRNAME)
    with FileLock(store / ".lock", timeout=0):
        private_state.sync_directory(store)


def parse_handoff_token(value: object) -> str | None:
    """Return a handoff's upload token in either published form, or None.

    A personal cell issues its ticket directly. A Cloud cell wraps the same
    ticket in the gateway's routing envelope. Recognition grants no authority:
    the receiving endpoint verifies whichever form arrives.
    """
    if (parse_ticket(value) is not None or parse_ticket(value, resumable=True) is not None
            or cloud_origin.envelope_nonce(value) is not None):
        return value  # type: ignore[return-value]
    return None


def ticket_nonce(value: object) -> str | None:
    """The nonce of an upload token in any published form, or None; it names the upload without proving it."""
    return parse_ticket(value) or parse_ticket(value, resumable=True) or cloud_origin.envelope_nonce(value)


def hold_secret(nonce: str) -> str:
    """The secret of the hold that a ticket's upload becomes, derived so `imports.file` can name it from the token alone."""
    digest = hashlib.sha256(f"exomem-import-hold:{nonce}".encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def upload_endpoint(value: str) -> str:
    """Accept only the fixed upload path over HTTPS or literal loopback HTTP."""
    import ipaddress

    # Delimiters also reject an empty query or fragment, which urlsplit omits.
    if (not isinstance(value, str) or "?" in value or "#" in value
            or any(character.isspace() for character in value)):
        raise ValueError("INVALID_UPLOAD_HANDOFF: upload_url must name a secure /upload endpoint")
    try:
        parsed = urlsplit(value)
        loopback = parsed.hostname is not None and ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        loopback = False
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https" or (parsed.scheme == "http" and loopback)
        ) and bool(parsed.hostname) and parsed.path == "/upload" and not (
            parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        )
        if not valid or (parsed.port is not None and not 0 < parsed.port < 65536):
            raise ValueError
    except ValueError:
        raise ValueError("INVALID_UPLOAD_HANDOFF: upload_url must name a secure /upload endpoint") from None
    return value


def status_name(ticket_key: str) -> str:
    """The bearer-free name of a ticket's status record: the ticket digest's first 16 hex."""
    return "upload-" + ticket_key[:16]


_STATUS_LOCK_SECONDS = 5
#: The states of an upload in parts that has kept nothing yet; only these settle when its session ends.
_UNSETTLED = ("arriving", "waiting")
#: The states that end a destination status; a write of one waits for the status lock until it lands.
_FINAL_STATES = frozenset({"saved", "kept", "held", "failed", "refused", "unknown"})  # nosemgrep: ep-word-set -- this module's own closed status states, listed in the spec.
#: What a waiting save adds to a status record; any later state replaces them.
_WAITING_FIELDS = ("code", "reason", "retry")  # nosemgrep: ep-word-set -- the status-record fields this module writes for a waiting save.


def _write_status(vault_root: Path, name: str, record: dict) -> None:
    """Write one status record whole, removing expired ones first. A store write never stops an upload or its send.

    The sweep keeps the store bounded by live tickets, as the ticket store's own sweep does.
    """
    try:
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        now = _now()
        for path in store.glob("*.json"):
            try:
                if float(json.loads(path.read_text(encoding="utf-8"))["expires"]) <= now:
                    private_state.remove(path)
            except (OSError, ValueError, KeyError, TypeError):
                private_state.remove(path)
        private_state.write_record(store, name, record, temp_suffix=".part")
    except OSError:
        pass


def _change_status(vault_root: Path, name: str, change: Callable[[dict], dict | None], *, terminal: bool = False) -> None:
    """Rewrite one status record with `change(record)` under the status store's lock; `None` keeps it.

    The lock keeps a part's expiry extension from writing back a record that a commit has since
    settled. A missing record or a store failure skips the write: it never stops an upload.
    """
    try:
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        # A terminal write waits for the lock until it lands; a non-terminal write may skip after the short wait.
        # The lock covers one small read and write, so the wait is short; a stuck holder would pin this thread.
        with FileLock(store / ".lock", timeout=-1 if terminal else _STATUS_LOCK_SECONDS):
            record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
            if isinstance(record, dict) and (changed := change(record)) is not None:
                private_state.write_record(store, name, changed, temp_suffix=".part")
    except (OSError, ValueError, TypeError):
        pass


def status_name_of(record: Mapping, ticket_key: str | None) -> str | None:
    """The status record's name: the name a claim passed to its minted ticket, else the ticket digest's.

    A session record keeps it under `source_handoff.status`, a ticket record at `status`; either wins
    over the name derived from `ticket_key` (None when the record names no ticket).
    """
    stored = record.get("status")
    if not isinstance(stored, str):
        handoff = record.get("source_handoff")
        stored = handoff.get("status") if isinstance(handoff, Mapping) else None
    if isinstance(stored, str):
        return stored
    return status_name(ticket_key) if isinstance(ticket_key, str) else None


def bound_to_save(record: Mapping) -> bool:
    """Whether a ticket or claim carries a save to run on arrival (`destination` or `save`)."""
    return "destination" in record or "save" in record


def update_status(vault_root: Path, name: str, **fields: object) -> None:
    """Merge fields into the status record `name`, when one exists.

    Only a bound ticket or a claim records a status, so the claim, refusal and receipt
    writes all no-op on every other ticket shape.
    """
    if fields.get("state") == "held":
        # A held file lasts one hold TTL from its arrival, not from the ticket's issue.
        fields = {**fields, "hold_expires": _now() + held_uploads.HOLD_TTL_SECONDS}

    def merged(record: dict) -> dict | None:
        # A claim moves only a ticket that has received nothing; a settled upload never reads as arriving again.
        if fields.get("state") == "arriving" and record.get("state") != "not_received":
            return None
        if record.get("state") == "waiting" and "state" in fields:
            # A save that waited and then settled no longer reports why it waited.
            record = {key: value for key, value in record.items() if key not in _WAITING_FIELDS}
        return {**record, **fields}

    _change_status(vault_root, name, merged,
                   terminal=fields.get("state") in _FINAL_STATES)


def extend_status(vault_root: Path, name: str, until: float) -> None:
    """Keep a ticket's status record to at least `until`: an upload in parts can outlast the ticket's window."""
    _change_status(vault_root, name,
                   lambda record: {**record, "expires": until} if float(record.get("expires", 0)) < until else None)


def end_arrival(vault_root: Path, name: str, *, state: str, code: str, reason: str) -> None:
    """Settle a status that still reads arriving or waiting when its upload in parts ends with nothing kept.

    A status that already names an outcome keeps it, so a late cancellation never hides a saved file.
    """
    def settled(record: dict) -> dict | None:
        if record.get("state") not in _UNSETTLED:
            return None
        kept = {key: value for key, value in record.items() if key not in _WAITING_FIELDS}
        return {**kept, "state": state, "code": code, "reason": reason}

    _change_status(vault_root, name, settled, terminal=True)


def wait_for_save(vault_root: Path, name: str, *, code: str, reason: str) -> None:
    """Say on a status that every byte of its upload in parts arrived and the save waits, with why and what retries it.

    The retry wording follows the session's own: a read of the session retries a parked save, and the server
    also retries one that waits only for a busy or warming vault.
    """
    retry = ("The server keeps every byte until the upload expires; running the `check` step retries the save, "
             "including after a restart." if upload_sessions.retries_itself(code) else
             "Run the `check` step to retry the save once its reason is resolved; the server keeps every byte "
             "until the upload expires.")
    _change_status(vault_root, name, lambda record: (
        {**record, "state": "waiting", "code": code, "reason": reason, "retry": retry}
        if record.get("state") in _UNSETTLED else None))


def mark_kept(vault_root: Path, name: str, ref: str) -> None:
    """Say on a status record that its file is kept with the save `ref`: no hold expiry ends it."""
    _change_status(vault_root, name, lambda record: {
        **{key: value for key, value in record.items() if key not in ("hold_expires", "file")},
        "state": "kept", "kept_as": ref,
    })


def read_status(vault_root: Path, name: object) -> dict:
    """The bound session's view of one upload ticket's state, or the one shared not-found answer.

    Unknown, expired and other sessions' records answer identically, so a foreign session learns
    nothing; a record never carries the ticket secret or another session's held handle.
    """
    answer = {"status": "", "state": "not_found"}
    try:
        # The name is a store stem, so it must keep the issued shape exactly.
        if (not isinstance(name, str) or len(name) != len("upload-") + 16
                or not name.startswith("upload-")
                or any(character not in "0123456789abcdef" for character in name[7:])):
            return answer
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
        if float(record.get("expires", 0)) <= _now():
            private_state.remove(store / f"{name}.json")
            return answer
        if record.get("binding") and record["binding"] == held_uploads.principal_binding(
            principal.effective_principal()
        ):
            # An unused ticket past its expiry can no longer be sent: say so, not "not yet".
            if record.get("state") == "not_received" and float(record.get("ticket_expires", 0)) <= _now():
                return {"status": name, "state": "expired"}
            hidden = ("binding", "expires", "ticket_expires", "hold_expires")
            answer = {"status": name, **{key: value for key, value in record.items() if key not in hidden}}
            if record.get("state") == "held" and "hold_expires" in record:
                # The store cannot see a later save of the hold, so it shows the hold's window, not a guess.
                answer["hold_until"] = datetime.fromtimestamp(
                    float(record["hold_expires"]), UTC).isoformat(timespec="seconds")
            return answer
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return answer


def _send_step(endpoint: str, lane: str, what: str, placeholder: str, *, filename: str | None = None) -> dict:
    """The one send line of every ticket lane, with the token and the file left for the agent to fill in.

    The token stays out of the line: an egress scrubber rewrites a bearer value in reply text, and a
    rewritten header cannot pass the upload route. Double quotes let a shell variable stand for it.
    """
    literal = "" if filename is None else f" --form-string {shlex.quote('filename=' + filename)}"
    return {
        "step": "send",
        "text": (f"Send {what} once, as multipart form fields. Replace <token> with this reply's `token` "
                 f"and {placeholder} with its path. A send that keeps nothing leaves this upload usable for up to "
                 f"{MAX_SENDS} sends; a send that fails after the file arrives uses it up."),
        "shell": (f'curl -sS -H "Authorization: Bearer <token>" -F lane={lane} -F hold=1 '
                  f"-F 'file=@{placeholder}'{literal} {shlex.quote(endpoint)}"),
    }


#: The sentences a served send line prints; the first one a failure leads with.
_SENT_FILE = "Not sent: the file was not found or could not be read. Nothing was kept."
_SENT_NETWORK = "Not sent: this sandbox could not reach Evermatter. Nothing was kept."
_SENT_PART = "Not sent: a part of the file could not be sent. The file is not kept yet."
_SENT_UNKNOWN = "Whether it was saved is not known yet."
_SENT_OPEN = "Not sent: the upload could not be opened. Nothing was kept."
_SENT_EXCHANGE = "Not sent: the claim could not be exchanged. Nothing was kept."
_SENT_REFUSED = "Not sent: Evermatter refused the file. Nothing was kept."
_SENT_SIZE = "Not sent: the file is not the size this save expected. Nothing was kept."
#: The size refusal's diagnostics name the save's correction, as every refusal names what to change.
_SENT_SIZE_FIX = "call the save again without size_bytes, or with the file's exact size"
_SENT_NO_DIGEST = ("Not sent: this sandbox has no sha256sum or shasum, which a large file needs. "
                   "Nothing was kept.")
#: A rerun whose credential was spent: the line says the upload may have been saved; the status read
#: that answers it sits on the `diagnostics:` line, where mechanics belong.
SENT_SPENT = "This upload was already used or has expired; it may have been saved."


def outcome_sentence(text: object) -> str:
    """Every outcome a served line may print: one line with no `"` or `\\`, so its sed read is exact."""
    return " ".join(str(text).split()).replace('"', "'").replace("\\", "/")


def _header_read(name: str, source: str = '"$D/h"') -> str:
    """One header's value from a `curl -D` dump, for the served line's `$(...)`."""
    return f'awk \'tolower($1)=="{name}:"{{sub(/[[:space:]]+$/,"",$2);print $2}}\' {source}'


def _body_outcome(body: str, fallback: str) -> str:
    """Print a refusal body's `outcome` or the fixed sentence, then keep the body in diagnostics.

    POSIX sh has no JSON parser and the Cloud gateway relays only JSON bodies, so the line takes the
    server's own top-level `outcome` field with a sed cut; `outcome_sentence` keeps `"` and `\\` out of it.
    """
    return (f'm=$(sed -n \'s/^{{"outcome":"//p\' {body} | cut -d\'"\' -f1 | head -n1); '
            f'[ -n "$m" ] || m={shlex.quote(fallback)}; printf \'%s\\n\' "$m"; '
            f'echo "diagnostics: $(cat {body} 2>/dev/null)"')


def _status_diagnostics(status: str) -> str:
    """The diagnostics line naming the status record and the read that answers it."""
    return (f'echo \'diagnostics: status={status}; '
            'read it with inspect_memory operation="uploads.status"\'')


def _outcome_or_spent(body: str, status: str) -> str:
    """Print a 401 body's own `outcome`, else the spent sentence, with the status read in diagnostics."""
    return (f'm=$(sed -n \'s/^{{"outcome":"//p\' {body} | cut -d\'"\' -f1 | head -n1); '
            f'if [ -n "$m" ]; then printf \'%s\\n\' "$m"; else echo {shlex.quote(SENT_SPENT)}; fi; '
            f'{_status_diagnostics(status)}; echo "diagnostics: $(cat {body} 2>/dev/null)"')


def _curl_failed(status: str, *, part: bool = False, file_bytes: bool = False) -> str:
    """The exit path of a curl that returned no HTTP status (the served line's `||` branch).

    Connect-class errors (6, 7, 35) mean no byte moved; 56 is counted with them only where the
    request carries no file bytes. On a send it may have failed after bytes moved, so only the
    write-out's `size_upload` of exactly 0 still prints the could-not-reach sentence.
    """
    network = "6|7|35" if file_bytes else "6|7|35|56"
    last = f'[ "$((p + {upload_sessions.PART_BYTES}))" -ge "$s" ]'
    unknown = f"echo '{_SENT_UNKNOWN}'; {_status_diagnostics(status)}"
    if part:
        unknown = f"if {last}; then {unknown}; else echo '{_SENT_PART}'; fi"
    cases = network + ') echo ' + shlex.quote(_SENT_NETWORK) + ';; '
    if file_bytes:
        # The send's -w captured `http_code size_upload`; a 56 with 0 uploaded proves nothing moved.
        cases += ('56) case "${c##* }" in 0) echo ' + shlex.quote(_SENT_NETWORK)
                  + ';; *) ' + unknown + ';; esac;; ')
    cases += '26) echo ' + shlex.quote(_SENT_FILE) + ';; *) ' + unknown + ';; esac; exit 1; }'
    return '{ e=$?; case "$e" in ' + cases


def _bound_line(
    lane: str, endpoint: str, filename: str, status: str, kind: str, cap: int, *,
    credential: str, exchange: bool, cloud: bool, declared: int | None = None,
) -> str:
    """The one shell line a bound upload reply serves: measure, exchange when asked, send, print the reply.

    `kind` is `send` or `session` for a ticket, and `claim` for the claim a sizeless call leaves on a
    personal server: its line measures the file, exchanges claim plus size for the ticket, then sends.
    Every network call has a timeout and runs silent (a curl error prints nothing of its own, so the
    plain sentence it falls back to always leads), and the line prints no progress meter.
    """
    over = (f"Not sent: the file is $s bytes; Evermatter Cloud keeps one file of at most {cap:,} bytes in a "
            "call, so it cannot be kept on Cloud yet. Nothing was kept." if cloud else
            f"Not sent: the file is $s bytes and this upload holds at most {cap:,} bytes. Nothing was kept.")
    blocks = [
        # The file must be there before anything moves; then its measured size and digest.
        f'f=\'<file>\'; [ -f "$f" ] && [ -r "$f" ] || {{ echo \'{_SENT_FILE}\'; exit 1; }}; '
        's=$(wc -c <"$f" 2>/dev/null | tr -d \'[:space:]\'); '
        f'[ -n "$s" ] || {{ echo \'{_SENT_FILE}\'; exit 1; }}; '
        'h=$(sha256sum "$f" 2>/dev/null | cut -d\' \' -f1); '
        '[ -n "$h" ] || h=$(shasum -a 256 "$f" 2>/dev/null | cut -d\' \' -f1); '
        f'[ "$s" -le {cap} ] || {{ echo "{over}"; exit 1; }}; '
        # curl's -F parses `;` and `,` as parameter separators; a quoted filename takes them
        # literally, with `"` and `\` escaped inside the quotes.
        'e=$(printf %s "$f" | sed \'s/[\\\\"]/\\\\&/g\')',
        # The private state folder: the exchanged ticket and a cut session's resume point.
        f'D="${{TMPDIR:-/tmp}}/exomem-upload-{status}"; mkdir -m 0700 -p "$D" || '
        f'{{ echo \'{_SENT_FILE}\'; exit 1; }}',
    ]
    if declared is not None:
        # The save bound a size: a file of another size can never satisfy it, so refuse before any
        # byte moves and clear the state folder, as on every failure the send cannot resume.
        blocks.append(
            f'[ "$s" -eq {declared} ] || {{ echo {shlex.quote(_SENT_SIZE)}; '
            f'echo "diagnostics: {_SENT_SIZE_FIX}"; rm -rf "$D"; exit 1; }}')
    # Once bytes moved, the send's only certain answers are 2xx and a 4xx whose body leads with the
    # server's own `outcome`; every other answer — a 5xx, a gateway's own body, an empty one — is
    # unknown, with the status read. A 4xx answered before any byte moved keeps the refused fallback,
    # and a spent ticket's 401 reports the upload's status name rather than claiming nothing was kept.
    send = (
        f'c=$(curl -s -m 600 -D "$D/h" -o "$D/r" -w \'%{{http_code}} %{{size_upload}}\' '
        f'-H @"$D/a" -F lane={shlex.quote(lane)} -F hold=1 '
        f'--form-string {shlex.quote("filename=" + filename)} '
        f'-F "sha256=$h" -F "file=@\\"$e\\"" "$u") || ' + _curl_failed(status, file_bytes=True)
        # The exit signal is the response's state header, not a word in its body: a committed save
        # answers `Exomem-Upload-State: saved`, which survives an outcome the gateway rewrites.
        + '; case "${c%% *}" in 2*) cat "$D/r"; '
        f'st=$({_header_read(upload_sessions.STATE_HEADER.lower())}); '
        f'rm -rf "$D"; [ "$st" = {upload_sessions.STATE_SAVED} ];; '
        f'401) {{ {_outcome_or_spent(chr(34) + "$D/r" + chr(34), status)}; '
        'rm -rf "$D"; exit 1; };; '
        '4*) { m=$(sed -n \'s/^{"outcome":"//p\' "$D/r" | cut -d\'"\' -f1 | head -n1); '
        'if [ -n "$m" ]; then printf \'%s\\n\' "$m"; '
        f'elif [ "${{c##* }}" != 0 ]; then echo \'{_SENT_UNKNOWN}\'; '
        f'{_status_diagnostics(status)}; else echo {shlex.quote(_SENT_REFUSED)}; fi; '
        'echo "diagnostics: $(cat "$D/r" 2>/dev/null)"; exit 1; };; '
        f'*) {{ {_unknown_send(status)}; '
        'echo "diagnostics: $(cat "$D/r" 2>/dev/null)"; exit 1; };; esac'
    )
    base = endpoint.removesuffix("/upload")
    if exchange:
        blocks.append(
            # The claim spends once; a rerun uses the exchanged ticket kept in $D/x instead of
            # exchanging again, so a cut send can resume or retry.
            'if [ -f "$D/x" ]; then T=$(sed -n 1p "$D/x"); k=$(sed -n 2p "$D/x"); '
            'u=$(sed -n 3p "$D/x"); else '
            # The claim reaches curl from a file, so it never sits in a process list.
            f'printf \'%s\' {shlex.quote(credential)} > "$D/cl"; chmod 600 "$D/cl"; '
            f'c=$(curl -s -m 60 -D "$D/h" -o "$D/r" -w \'%{{http_code}}\' -F "claim=<$D/cl" '
            f'--form-string "size_bytes=$s" {shlex.quote(base + CLAIM_PATH)}) || ' + _curl_failed(status)
            + '; case "$c" in '
            f'2*) T=$({_header_read(EXCHANGE_TOKEN_HEADER.lower())}); '
            f'k=$({_header_read(EXCHANGE_KIND_HEADER.lower())}); '
            f'u=$({_header_read("location")}); '
            f'case "$u" in /*) u={shlex.quote(base)}"$u";; esac; '
            '[ -n "$T" ] && [ -n "$k" ] && [ -n "$u" ] || { '
            f'{_body_outcome(chr(34) + "$D/r" + chr(34), _SENT_EXCHANGE)}; exit 1; }}; '
            'printf \'%s\\n%s\\n%s\\n\' "$T" "$k" "$u" > "$D/x"; chmod 600 "$D/x";; '
            # A 401 here is a spent or expired claim: terminal, so the state folder goes.
            f'401) {{ {_outcome_or_spent(chr(34) + "$D/r" + chr(34), status)}; '
            'rm -rf "$D"; exit 1; };; '
            f'*) {_body_outcome(chr(34) + "$D/r" + chr(34), _SENT_REFUSED)}; exit 1;; '
            # The ticket reaches curl through a header file, so it never sits in a process list.
            'esac; fi; printf \'Authorization: Bearer %s\\n\' "$T" > "$D/a"; chmod 600 "$D/a"'
        )
        blocks.append(f'if [ "$k" = {EXCHANGE_SESSION_KIND} ]; then '
                      + _parts_send(base, filename, status) + '; else ' + send + '; fi')
    else:
        target = base + upload_sessions.SESSIONS_PATH if kind == "session" else endpoint
        blocks.append(f'T={shlex.quote(credential)}; u={shlex.quote(target)}; '
                      'printf \'Authorization: Bearer %s\\n\' "$T" > "$D/a"; chmod 600 "$D/a"')
        blocks.append(_parts_send(base, filename, status) if kind == "session" else send)
    return "; ".join(blocks)


def _parts_send(base: str, filename: str, status: str) -> str:
    """Resume-or-open the session, send the file in parts, then read the server's outcome.

    The state file under a private `${TMPDIR:-/tmp}` folder is named after the upload's status name; it
    lets the same line resume after a cut, holds the measured size and digest across runs, and is
    deleted once the upload commits.
    """
    tus = upload_sessions.TUS_VERSION
    secret_header = upload_sessions.SECRET_HEADER
    state_header = upload_sessions.STATE_HEADER.lower()
    saved, failed = upload_sessions.STATE_SAVED, upload_sessions.STATE_FAILED
    committed, retryable = upload_sessions.COMMITTED, upload_sessions.RETRYABLE
    offset = 'awk -F\': *\' \'tolower($1)=="upload-offset"{print $2+0}\''
    last = f'[ "$((p + {upload_sessions.PART_BYTES}))" -ge "$s" ]'
    # A part that fails before the last keeps nothing yet; the last part may have committed before a cut.
    refused = (f'{{ if {last}; then echo \'{_SENT_UNKNOWN}\'; {_status_diagnostics(status)}; else '
               f'{_body_outcome(chr(34) + "$D/p" + chr(34), _SENT_PART)}; fi; '
               'echo "diagnostics: part_offset=$p"; exit 1; }')
    return (
        'if [ -f "$D/state" ]; then loc=$(sed -n 1p "$D/state"); sec=$(sed -n 2p "$D/state"); '
        's=$(sed -n 3p "$D/state"); h=$(sed -n 4p "$D/state"); else '
        # A parts send must name the file's digest at open; a sandbox without a digest tool
        # gets its own sentence instead of the server's "could not be opened".
        f'[ -n "$h" ] || {{ echo {shlex.quote(_SENT_NO_DIGEST)}; exit 1; }}; '
        f'c=$(curl -s -m 60 -D "$D/o" -o "$D/c" -w \'%{{http_code}}\' -X POST -H @"$D/a" '
        f'-H \'Tus-Resumable: {tus}\' -H "Upload-Length: $s" '
        f'-H "Upload-Metadata: filename $(printf %s {shlex.quote(filename)} | base64 | tr -d \'[:space:]\'),'
        f'sha256 $(printf %s "$h" | base64 | tr -d \'[:space:]\')" "$u") || ' + _curl_failed(status)
        # A 401 at open is a spent or expired ticket: terminal, so the state folder goes. The
        # bound line leads with the spent sentence; the server's own outcome names upload_files.
        + f'; case "$c" in 2*) ;; 401) {{ echo {shlex.quote(SENT_SPENT)}; '
        f'{_status_diagnostics(status)}; rm -rf "$D"; exit 1; }};; '
        f'*) {_body_outcome(chr(34) + "$D/c" + chr(34), _SENT_OPEN)}; exit 1;; esac; '
        f'loc=$({_header_read("location", chr(34) + "$D/o" + chr(34))}); '
        f'case "$loc" in /*) loc={shlex.quote(base)}"$loc";; esac; '
        f'sec=$({_header_read(secret_header.lower(), chr(34) + "$D/o" + chr(34))}); '
        f'[ -n "$loc" ] && [ -n "$sec" ] || {{ echo \'{_SENT_OPEN}\'; '
        'echo "diagnostics: $(cat "$D/c" 2>/dev/null)"; exit 1; }; '
        'printf \'%s\\n%s\\n%s\\n%s\\n\' "$loc" "$sec" "$s" "$h" > "$D/state"; chmod 600 "$D/state"; fi; '
        # The session secret reaches curl through a header file, so it never sits in a process list.
        f'printf \'%s: %s\\n\' {shlex.quote(secret_header)} "$sec" > "$D/sh"; chmod 600 "$D/sh"; '
        f'c=$(curl -s -m 30 -I -D "$D/y" -o /dev/null -w \'%{{http_code}}\' '
        f'-H \'Tus-Resumable: {tus}\' -H @"$D/sh" "$loc") || ' + _curl_failed(status)
        + f'; case "$c" in 2*) ;; *) {_unknown(status)};; esac; '
        f'o=$({offset} "$D/y"); [ -n "$o" ] || {_unknown(status)}; '
        f'while [ "$o" -lt "$s" ]; do p=$o; '
        f'tail -c +$((o+1)) "$f" | head -c {upload_sessions.PART_BYTES} | '
        f'curl -s -m 600 -D "$D/y" -o "$D/p" -X PATCH -H \'Tus-Resumable: {tus}\' -H @"$D/sh" '
        '-H "Upload-Offset: $o" -H \'Content-Type: application/offset+octet-stream\' --data-binary @- "$loc" '
        f'|| {_curl_failed(status, part=True, file_bytes=True)}; '
        f'o=$({offset} "$D/y"); '
        f'[ "${{o:-$p}}" -gt "$p" ] || {refused}; done; '
        f'[ "$o" -eq "$s" ] || {refused}; '
        'st=""; i=0; while [ "$i" -lt 60 ]; do '
        f'c=$(curl -s -m 30 -D "$D/v" -o "$D/g" -w \'%{{http_code}}\' -H \'Tus-Resumable: {tus}\' '
        f'-H @"$D/sh" "$loc") || ' + _curl_failed(status)
        + f'; case "$c" in 2*) ;; *) {_body_outcome(chr(34) + "$D/g" + chr(34), _SENT_UNKNOWN)}; exit 1;; esac; '
        f'st=$({_header_read(state_header, chr(34) + "$D/v" + chr(34))}); '
        f'case "$st" in {saved}|{committed}|{failed}|{retryable}) break;; esac; '
        'sleep 2; i=$((i+1)); done; '
        f'case "$st" in {saved}|{committed}|{failed}|{retryable}) printf \'%s\\n\' "$(cat "$D/g" 2>/dev/null)";; '
        f'*) echo \'{_SENT_UNKNOWN}\'; {_status_diagnostics(status)}; '
        'echo "diagnostics: $(cat "$D/g" 2>/dev/null)";; esac; '
        # The header is the exit signal: a committed arrival save reads `saved`; a refused or
        # unknown one keeps its own state and the line exits non-zero.
        f'case "$st" in {saved}|{committed}|{failed}) rm -rf "$D";; esac; [ "$st" = {saved} ]'
    )


def _unknown(status: str) -> str:
    """The served line's 'was it saved is not known' exit, with the status read the agent can check."""
    return f"{{ echo '{_SENT_UNKNOWN}'; {_status_diagnostics(status)}; exit 1; }}"


def _unknown_send(status: str) -> str:
    """The after-bytes unknown sentence and its status read, unbraced for the send's own exits."""
    return f"echo '{_SENT_UNKNOWN}'; {_status_diagnostics(status)}"


def _bound_reply(
    lane: str, endpoint: str, filename: str, status: str, kind: str, cap: int, ttl: int, *,
    credential: str, exchange: bool, cloud: bool, declared: int | None = None,
) -> dict:
    """A bound upload's reply: the plain outcome first, the run instruction and line in `send`, the rest in diagnostics."""
    line = _bound_line(lane, endpoint, filename, status, kind, cap,
                       credential=credential, exchange=exchange, cloud=cloud, declared=declared)
    run = ("Run this one line in a POSIX shell (sh, bash or zsh), replacing <file> with the file's path in "
           "single quotes — write a single quote in the path as '\\'' so a path like it's.bin goes in as "
           "f='it'\\''s.bin'. If the line is cut, rerun the same line; it resumes where it stopped. Allow it "
           "a long timeout.")
    return {
        "outcome": outcome_sentence("The file is not kept yet."),
        "send": {"run": run, "shell": line},
        "diagnostics": {
            "claim" if exchange else "token": credential, "status": status, "lane": lane,
            "upload_url": endpoint, "ttl_seconds": ttl, "max_bytes": cap,
            "filename": filename, "hold": True, "committed": False,
            "handoff_status": "handoff_prepared", "if_transfer_fails": TRANSFER_FAILURE,
            **({"kind": kind, "target": endpoint.removesuffix("/upload") + upload_sessions.SESSIONS_PATH
                if kind == "session" else endpoint} if not exchange else
               {"exchange": endpoint.removesuffix("/upload") + CLAIM_PATH}),
        },
    }


def _attachment_step(saved_to: dict | None) -> dict:
    """The first step of every ticket reply: an agent holding a file handle needs no ticket."""
    if saved_to is not None:
        text = (f"Holding the file as an attachment? Skip this ticket: pass it in `files` of "
                f"save_evidence with scope {saved_to['scope']} and category {saved_to['category']}.")
    else:
        text = ("Holding the file as an attachment? Skip this ticket: pass it in `files` of "
                "save_source with a title, or save_evidence with scope and category.")
    return {"step": "attachments", "text": text}


#: How an agent reads a failed transfer, in every upload and download reply and the tool guide's copy.
TRANSFER_FAILURE = (
    "Evermatter answered this call, so it is up. A transfer from your sandbox that fails before any HTTP "
    "status, such as a failed name lookup or a refused connection, is the sandbox's network, not an "
    "Evermatter outage. After a timeout the outcome is unknown: report it as unknown."
)


def _outcome(lane: str, saved_to: dict | None, resumable: bool, resumable_hold: bool = False) -> str:
    """One line the agent can repeat to the person: the file is not kept yet, and what keeps it."""
    if lane == held_uploads.IMPORT_LANE:
        return "The archive is not kept yet; it is imported once it is sent."
    if saved_to is not None:
        return "The file is not kept yet; it is saved as proof as soon as it arrives."
    if resumable_hold:
        return "The file is not kept yet; it is held once its upload finishes, and kept when it is saved."
    if resumable:
        return "The file is not kept yet; it is kept once its upload finishes."
    return "The file is not kept yet; it is kept once it is sent and saved."


#: What a destination upload's terminal and waiting states mean, repeated where the reply names them.
_STATUS_ENDINGS = (
    "`saved` means the file is kept; cite it. `held` means the bytes are held until `hold_until`; run the redeem "
    "step that `next` names. `waiting` means the server retries the save; run `check` again. `unknown` means the "
    "save may have landed; check whether the file is already kept before resending."
)


def _status_step(name: str) -> dict:
    """The read that reports a page ticket's state; its name cannot redeem the ticket."""
    return {"step": "status", "tool": "inspect_memory",
            "arguments": {"operation": "uploads.status", "arguments": {"status": name}},
            "text": ("Read this upload's state at any time, for example after the person opens the link. "
                     + _STATUS_ENDINGS)}


def _import_steps(token: str, endpoint: str, *, filename: str | None = None) -> list[dict]:
    """The two steps after an import ticket: send the archive, then repeat `imports.file` with the token."""
    return [
        _send_step(endpoint, held_uploads.IMPORT_LANE, "the tar or zip", "<archive>", filename=filename),
        {"step": "import", "tool": "manage_memory",
         "arguments": {"operation": "imports.file", "arguments": {"upload": token}},
         "text": "Repeat this call until `filing` is `done`; a call that is cut short resumes where it stopped."},
    ]


def _destination_steps(endpoint: str, page_url: str | None, *, filename: str | None = None) -> list[dict]:
    """The steps after an evidence ticket that names its destination: the send saves the file, so nothing follows it."""
    steps = [{**_send_step(endpoint, "evidence", "the file", "<file>", filename=filename),
              "text": "From a shell, send the file once; the server saves it as Evidence on arrival and returns "
                      "its stored_path, hash and `cite` wikilink. Replace <token> with this reply's `token` and <file> with "
                      "its path. A send that keeps nothing leaves this upload usable for up to "
                      f"{MAX_SENDS} sends; a send that fails after the file arrives uses it up."}]
    if page_url is not None:
        steps.append({"step": "page", "url": page_url,
                      "text": "With no shell or no network, give the person this link. They open it on the device that holds the "
                              "file, pick the file, and the server saves it as Evidence. The link works once, "
                              "for this upload's lifetime."})
    return steps


def _file_steps(endpoint: str, lane: str, *, filename: str | None = None) -> list[dict]:
    """The two steps after a source or evidence ticket: send the file once, then save the held handle."""
    from . import operation_entries

    # The public tool that carries the command which commits this lane's hold; it raises when none does.
    tool, _ = operation_entries.spell_call(held_uploads.LANE_COMMANDS[lane], {}, "public")
    return [
        _send_step(endpoint, lane, "the file", "<file>", filename=filename),
        {"step": "save", "tool": tool,
         "text": "Pass the `file` that the send returns in `files`. Check each saved row's `hash` against "
                 "expected_sha256 before you tell the person it is saved."},
    ]


def _session_steps(
    endpoint: str, *, lane: str, size: int, digest: str, filename: str | None, last: str, arrival: str,
    end_states: str = "",
) -> list[dict]:
    """The curl steps that send a file in parts through an upload session, for a client with only a shell.

    As in `_send_step`, the token, the session's location and its secret stay out of the lines: the agent
    fills them in. Run again, the send step asks the server where it stopped and resumes there. `last` says
    what the committed state's `receipt` is, and `arrival` what the server does when the last part arrives.
    """
    base = endpoint.removesuffix("/upload")
    tus = f"-H 'Tus-Resumable: {upload_sessions.TUS_VERSION}'"
    secret = f'-H "{upload_sessions.SECRET_HEADER}: <secret>"'
    # The agent fills in <location> inside the double quotes; the configured base stays single-quoted.
    url = shlex.quote(base) + '"<location>"'

    def encoded(word: str) -> str:
        # The shell encodes each value: the reply's egress scrubber takes a long base64 run for a credential.
        return f"$(printf %s {word} | base64 | tr -d '\\n')"

    name = encoded(shlex.quote(filename) if filename is not None else "\"$(basename '<file>')\"")
    offset = "awk -F': *' 'tolower($1)==\"upload-offset\"{print $2+0}'"
    # A part that does not move the offset was refused: show the server's answer and stop with an error.
    stop = "{ printf '%s\\n' \"$r\" >&2; exit 1; }"
    arrival = f" {arrival}" if arrival else ""
    end_states = f" {end_states}" if end_states else ""
    fill = "Replace <token> with this reply's `token`" + (" and <file> with the file's path" if filename is None else "")
    if lane in upload_tokens.UPLOAD_LANES:
        # The lanes that `evermatter attach` sends; it refuses an import ticket.
        instead = (" With the evermatter command on this machine, "
                   "`evermatter attach <file> --handoff-file <this reply as JSON>` runs every step instead.")
    elif lane == held_uploads.IMPORT_LANE:
        instead = " On the server's own machine, `evermatter import <folder>` copies a folder in instead."
    else:
        instead = ""
    return [
        {"step": "open",
         "text": (f"From a POSIX shell, open the upload once. {fill}. Keep the `Location` path and the "
                  f"`{upload_sessions.SECRET_HEADER}` value that it prints: the next steps need them. "
                  "A refusal with `handoff_spent` used up this upload, so ask upload_files again; any other "
                  f"refusal leaves it unspent, so fix what its `reason` names and open again.{arrival}{instead}"),
         "shell": (f'curl -sS -D - -X POST -H "Authorization: Bearer <token>" {tus} -H \'Upload-Length: {size}\' '
                   f'-H "Upload-Metadata: filename {name},sha256 {encoded(digest)}" '
                   f"{shlex.quote(base + upload_sessions.SESSIONS_PATH)}")},
        {"step": "send",
         "text": (f"Send the file in parts of {upload_sessions.PART_BYTES:,} bytes. Replace <file> with its path, and "
                  "<location> and <secret> with what the open printed. After an interruption, run the same line "
                  "again: it asks where the upload stopped and goes on from there. When the server refuses a part, "
                  "the line prints its HTTP status and answer and exits with an error."),
         "shell": (f"(r=$(curl -sS -I {tus} {secret} {url}); o=$(printf %s \"$r\" | {offset}); "
                   f'while [ -n "$o" ] && [ "$o" -lt {size} ]; do p=$o; '
                   f"r=$(tail -c +$((o + 1)) '<file>' | head -c {upload_sessions.PART_BYTES} | curl -sS -D - "
                   f'-X PATCH {tus} {secret} -H "Upload-Offset: $o" -H \'Content-Type: application/offset+octet-stream\' '
                   f"--data-binary @- {url}); o=$(printf %s \"$r\" | {offset}); "
                   f'[ "${{o:-$p}}" -gt "$p" ] || {stop}; done; '
                   f'[ "${{o:-0}}" -eq {size} ] || {stop}; echo "sent $o of {size} bytes")')},
        {"step": "check",
         "text": ("Read the upload's state, with <location> and <secret> filled in. Repeat it every few seconds until "
                  f"`state` is `committed`; then its `receipt` {last}. A `failed` state names why in `code` and "
                  f"`reason`. A `receiving` state whose `offset` stays below `length` is still waiting for parts: run "
                  f"the send line again, which prints why the server refuses a part.{end_states}"),
         "shell": f"curl -sS {tus} {secret} {url}"},
    ]


def over_ticket(maximum: int, who: principal.RequestPrincipal) -> str:
    """Why a send was larger than its ticket, and how to send that file instead."""
    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        return f"the upload exceeds this ticket's {maximum:,} bytes"
    return (f"the upload exceeds this ticket's {maximum:,} bytes. Ask upload_files again with the file's size_bytes "
            "and filename, and a larger file is sent in parts")


async def _active(root: Path, who: principal.RequestPrincipal) -> bool:
    # Audience alone identifies the owner across clients; it cannot identify a session.
    if (not who.resolved or who.surface != "mcp" or not who.issuer_family
            or who.client_binding is None or who.origin_session is None):
        return False
    if not raw_protection._authority(root, who)[0]:
        return False
    return await auth_sessions.origin_session_active(who)


def _require_source_login(state: auth_sessions.OriginLogin) -> None:
    if state is auth_sessions.OriginLogin.UNREADABLE:
        raise SourceOriginBusy
    if state is not auth_sessions.OriginLogin.VALID:
        raise _unavailable()


def _require_source_governance(root: Path, who: principal.RequestPrincipal) -> None:
    try:
        if who.surface == "mcp" and raw_protection.has_unrestricted_access(root, who, report_unreadable=True):
            return
    except raw_protection.AuthorityUnreadable:
        raise SourceOriginBusy from None
    raise _unavailable()


async def _check_source_authority(root: Path, who: principal.RequestPrincipal) -> None:
    _require_source_governance(root, who)
    _require_source_login(await auth_sessions.origin_login_state(who, require_owner=True))


def prepare_upload(
    vault_root: Path, *, lane: str, expected_sha256: str | None,
    base_url: str | None = None, max_bytes: int | None = None, import_identity: str | None = None,
    size_bytes: int | None = None, filename: str | None = None, held_only: bool = False,
    destination: Mapping[str, str | None] | None = None, description: str | None = None,
    others: tuple[int, ...] = (), others_charged: int = 0, batch_in_parts: bool = False,
    save: Mapping[str, Any] | None = None, status: str | None = None,
) -> dict:
    """Issue one upload handoff; the caller's current session owns its result.

    A ticket without a `destination` stores no `description`; the reply says where it goes. ``others`` holds the
    sizes of the other files of one batch, so that the disk floor and the hold quota admit the batch whole;
    ``others_charged`` is the part of them that the media allowance charges.

    A `destination` (`scope`, `category` and an optional `description`) makes an evidence ticket save on
    arrival: the send stores the file there and returns its receipt, so no second call redeems a hold. Such
    a ticket may omit `expected_sha256`, because a person who picks the file on a page has no digest to give.

    A `save` (`{"command", "arguments"}`, the validated arguments of one save call) binds the ticket to that
    save: the arrival runs the same command the caller ran, under the ticket's principal. A bound call with
    no `size_bytes` on a personal server issues no ticket but a claim, which its served line exchanges for
    one; on a Cloud cell the one-request ticket is issued at once, capped at the cell's cap. `status` is the
    status record's name, passed by the exchange so the claim's status name survives onto the minted ticket.
    """
    async def prepare():
        from . import source_imports
        from .source_capture import validate_sha256

        saved_to, destination_warnings = _destination(lane, destination)
        bound_save = None
        if save is not None:
            if saved_to is not None:
                raise ValueError("INVALID_UPLOAD_HANDOFF: a handoff carries destination or save, not both")
            command = save.get("command") if isinstance(save, Mapping) else None
            arguments = save.get("arguments") if isinstance(save, Mapping) else None
            if not isinstance(command, str) or not command or not isinstance(arguments, Mapping):
                raise ValueError("INVALID_UPLOAD_HANDOFF: a bound save needs a `command` and its `arguments`")
            bound_save = {"command": command, "arguments": dict(arguments)}
        if description is not None and saved_to is None:
            destination_warnings = [*destination_warnings, description_note(lane)]
        bound = saved_to is not None or bound_save is not None
        expected = None if expected_sha256 is None and bound else validate_sha256(expected_sha256)
        import_key = None
        if import_identity is not None:
            if lane != "source":
                raise ValueError("INVALID_IMPORT_IDENTITY: use a held Source upload")
            import_key = source_imports.issuer_key(import_identity)
        if lane not in HANDOFF_LANES:
            raise ValueError(f"INVALID_MODE: upload lane must be one of {HANDOFF_LANES}")
        who = replace(principal.effective_principal(), administrative_ingress=False)
        cloud = cloud_cell.is_cloud_issuer_family(who.issuer_family)
        if cloud and lane == held_uploads.IMPORT_LANE:
            # A Cloud cell takes an import as an encrypted archive from `exomem cloud import`; this unpacker is not on that path.
            raise ValueError(
                "UPLOAD_LANE_UNAVAILABLE: lane import is for a personal server. "
                "A folder reaches Evermatter Cloud with `evermatter cloud import <folder>` on the person's computer")
        if who.client_binding is None or who.origin_session is None:
            if cloud:
                raise ValueError("UPLOAD_HANDOFF_UNAVAILABLE: this Evermatter Cloud request has no verified gateway origin")
            raise ValueError("UPLOAD_HANDOFF_UNAVAILABLE: this transport has no verified HTTP session; use a personal HTTP MCP connection")
        limit = ticket_limit(max_bytes)
        if limit <= 0:
            raise _unavailable()
        if size_bytes is not None and (type(size_bytes) is not int or size_bytes < 0):
            raise ValueError("INVALID_UPLOAD_HANDOFF: size_bytes must be a nonnegative file size")
        # The literal name must fit one shell command when the handoff names it. A bound call names it
        # without size_bytes: the served line measures the file itself, or its claim exchange declares it.
        if filename is not None and ((size_bytes is None and bound_save is None)
                                     or not filename
                                     or filename != held_uploads.upload_filename(filename)
                                     or filename.splitlines() != [filename] or "\0" in filename):
            raise ValueError("INVALID_UPLOAD_HANDOFF: give a single-line filename without folders or "
                             "surrounding spaces, or omit both fields")
        if bound_save is not None and filename is None:
            raise ValueError("INVALID_UPLOAD_HANDOFF: an upload call needs the file's `filename`")
        if lane == held_uploads.IMPORT_LANE and size_bytes is not None:
            from .import_upload import too_large_to_import

            if (refusal := too_large_to_import(size_bytes)) is not None:
                raise ValueError(refusal)
        # A file larger than one request goes in parts through a session, on every lane of a personal server.
        # A Cloud cell has only the gateway's one byte route, and a caller's own `max_bytes` stays a ceiling.
        resumable = size_bytes is not None and size_bytes > limit and not cloud and max_bytes is None
        # A held session ends as a held handle that the lane's save redeems, as a one-shot send does. Only a
        # Source without a hold or an import identity commits itself, with the fields its session names.
        resumable_hold = resumable and (held_only or lane != "source" or import_key is not None
                                        or bound_save is not None)
        # A bound call with no declared size on a personal server issues a claim, which the served line
        # exchanges for the ticket its measured size needs; a Cloud cell mints the capped ticket at once.
        claim = bound_save is not None and size_bytes is None and not cloud
        if resumable:
            try:
                await _check_source_authority(vault_root, who)
            except SourceOriginBusy:
                raise
            except ValueError:
                raise ValueError(
                    f"UPLOAD_HANDOFF_UNAVAILABLE: this login cannot open an upload in parts, which a file above "
                    f"{limit:,} bytes needs. The owner's own login can, or send a file of at most {limit:,} bytes"
                ) from None
        elif not await _active(vault_root, who):
            raise _unavailable()
        if size_bytes is not None and size_bytes > limit:
            if cloud:
                raise ValueError(f"TOO_LARGE: Evermatter Cloud takes a file of at most {limit:,} bytes in one upload, "
                                 f"and this file is {size_bytes:,} bytes. It cannot be kept on Cloud yet.")
            if not resumable:
                raise ValueError(f"TOO_LARGE: this handoff holds at most {limit:,} bytes")
            if size_bytes > upload_sessions.max_bytes_from_env():
                raise ValueError(upload_sessions.too_large(size_bytes))
            if expected is None and bound_save is None:
                raise ValueError(
                    f"INVALID_UPLOAD_HANDOFF: the send page takes a file of at most {limit:,} bytes. A larger file is "
                    "sent in parts, which needs its expected_sha256: send it from a sandbox with expected_sha256, or "
                    "the person runs `evermatter attach <file> --scope <scope> --category <category>` on the server")
            limit = size_bytes
        # The name decides whether a one-shot upload charges the allowance; a resumable session names its file
        # at creation, where the allowance is checked again before any byte.
        if size_bytes is not None and filename is None and not resumable:
            raise ValueError("INVALID_UPLOAD_HANDOFF: give the filename with size_bytes")
        route = None
        if cloud:
            # The gateway's capsule names its own fixed endpoint and bounds the ticket's life.
            request_origin = cloud_origin.current()
            route = request_origin.route if request_origin is not None else None
            if route is None:
                raise _unavailable()
            endpoint = upload_endpoint(route.upload_url)
        else:
            base = (base_url if base_url is not None else os.environ.get("EVERMATTER_BASE_URL", "")).rstrip("/")
            if not base:
                raise ValueError("UPLOAD_HANDOFF_UNAVAILABLE: this MCP session has no HTTP upload listener")
            endpoint = upload_endpoint(base + "/upload")
        binding = held_uploads.principal_binding(who)
        if binding is None:
            raise _unavailable()
        if size_bytes is not None:
            from . import media_allowance, media_store

            refusal = await asyncio.to_thread(
                media_store.upload_refusal, vault_root, size_bytes, filename, lane, before_body=True,
                together=others_charged)
            if isinstance(refusal, media_store.UploadBusy):
                from .cli_ops import OpError

                raise OpError(media_store.STORE_BUSY_CODE, "The media allowance is still being counted.",
                              f"Ask for the upload again in {refusal.retry_after} seconds.",
                              details={"retry_after_ms": refusal.retry_after * 1000})
            if refusal is not None:
                raise ValueError(f"{media_allowance.MEDIA_ALLOWANCE_EXCEEDED}: {refusal}")
        # A ticket the send would be refused for gets no ticket: the disk floor, then the hold quota.
        await asyncio.to_thread(
            _admit_issue, vault_root, binding, size_bytes, limit, others,
            held=resumable_hold or not resumable, session=resumable_hold, saves_on_arrival=saved_to is not None,
            part_sent=resumable or batch_in_parts)
        # Lowercase hex survives the terminal scrubber without reducing the ticket's 256-bit entropy.
        secret = secrets.token_hex(_TICKET_BYTES)
        key = hashlib.sha256(secret.encode("ascii")).hexdigest()
        name = ((status or status_name(key)) if bound_save is not None
                else (status_name(key) if saved_to is not None and route is None else None))
        if claim:
            token = CLAIM_PREFIX + secret
        elif route is not None:
            token = cloud_origin.handoff_token(route, secret)
        else:
            token = (RESUMABLE_PREFIX if resumable else TOKEN_PREFIX) + secret
        # Name the next step before writing a ticket.
        if bound_save is not None:
            # A bound reply carries its own outcome and one served line; the claim's kind resolves at exchange.
            steps = []
        elif resumable:
            # A file above one request is kept by a background commit as its last part arrives. Only a hold that a
            # later call names keeps it waiting: imports.file, or a save that takes fields this ticket does not carry.
            arrival = ""
            if saved_to is not None:
                last = "carries the save's receipt; the `status` step says which ending it reached"
                arrival = ("The server saves the file as its last part arrives: read the `status` step until it says "
                           "`saved`, with the stored file's hash; a `waiting` status's `reason` says why the save waits. "
                           + _STATUS_ENDINGS)
            elif lane == held_uploads.IMPORT_LANE:
                last = "says the archive is held for the import step"
            elif resumable_hold:
                last = "holds the `file` handle for the save step"
                arrival = ("The save step after it copies and checks the whole file, so it can take a while: wait "
                           "for its receipt." + (" Ask upload_files with `scope` and `category` instead, and the "
                                                 "file is saved as its last part arrives." if lane == "evidence" else ""))
            else:
                last = "names the kept Source"
                arrival = "The server keeps the Source as its last part arrives."
            steps = _session_steps(endpoint, lane=lane, size=size_bytes, digest=expected, filename=filename, last=last,
                                   arrival=arrival, end_states=_STATUS_ENDINGS if saved_to is not None else "")
            if lane == held_uploads.IMPORT_LANE:
                steps.append(_import_steps(token, endpoint)[1])
            elif resumable_hold and saved_to is None:
                steps.append({**_file_steps(endpoint, lane)[1],
                              "text": "Pass the committed receipt's `file` in `files`. The save copies and checks the "
                                      "whole file and can take a while: wait for its receipt. Check each saved row's "
                                      "`hash` against expected_sha256 before you tell the person it is saved."})
        elif saved_to is not None:
            # A Cloud cell's byte route sits behind the gateway, which serves no page, so only a personal server offers one.
            page_url = None if route is not None else page_endpoint(endpoint) + "#" + token
            steps = _destination_steps(endpoint, page_url, filename=filename)
        elif lane == held_uploads.IMPORT_LANE:
            steps = _import_steps(token, endpoint, filename=filename)
        else:
            steps = _file_steps(endpoint, lane, filename=filename)
        store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
        with FileLock(store / ".lock"):
            now = _now()
            count = 0
            for path in store.glob("*.json"):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if float(record["expires"]) <= now:
                        private_state.remove(path)
                    elif record.get("binding") == binding:
                        # A claim holds a seat like a ticket: both count against the login's live handoffs.
                        count += 1
                except (OSError, ValueError, KeyError, TypeError):
                    private_state.remove(path)
            if count >= held_uploads.HOLD_MAX_COUNT:
                raise ValueError("UPLOAD_HANDOFF_QUOTA: redeem or let previous handoffs expire")
            ttl = upload_tokens.DEFAULT_TTL
            if route is not None:
                ttl = min(ttl, math.floor(route.expires - now))
                if ttl < 1:
                    raise _unavailable()
            expires = now + ttl
            private_state.write_record(store, key, {
                **({"claim": True} if claim else {}),
                "principal": asdict(who), "binding": binding,
                "deployment": artifact_recovery.deployment(vault_root),
                "expires": expires, "lane": lane,
                "expected_sha256": expected, "max_bytes": limit,
                **({"import_key": import_key} if import_key is not None else {}),
                **({"size_bytes": size_bytes} if resumable else {}),
                **({"hold": True} if resumable_hold else {}),
                **({"filename": filename} if bound else {}),
                **({"part_sent": True} if resumable or batch_in_parts else {}),
                **({"declared_file": {"size_bytes": size_bytes, "filename": filename}}
                   if size_bytes is not None and not resumable else {}),
                **({"destination": saved_to} if saved_to is not None else {}),
                **({"save": bound_save} if bound_save is not None else {}),
                **({"status": name} if name is not None else {}),
            }, temp_suffix=".part")
        # A bound ticket or claim records a status wherever it was issued; the exchange writes the minted
        # ticket's expiry under the claim's name, so the status read survives the exchange.
        if name is not None:
            _write_status(vault_root, name, {
                "binding": binding, "expires": expires + held_uploads.HOLD_TTL_SECONDS,
                "ticket_expires": expires, "state": "not_received",
            })
        if bound_save is not None:
            kind = "session" if resumable else "send"
            cap = upload_sessions.max_bytes_from_env() if claim else limit
            reply = _bound_reply(lane, endpoint, filename, name, kind, cap, ttl,
                                 credential=token, exchange=claim, cloud=cloud, declared=size_bytes)
            reply["diagnostics"]["expected_sha256"] = expected
            if destination_warnings:
                reply["warnings"] = destination_warnings
            return reply
        return {
            "token": token, "upload_url": endpoint,
            "ttl_seconds": ttl, "hold": resumable_hold or not resumable, "lane": lane,
            "expected_sha256": expected, "max_bytes": limit,
            **({"filename": filename} if filename is not None and not resumable else {}),
            "handoff_status": "handoff_prepared", "committed": False,
            "outcome": _outcome(lane, saved_to, resumable, resumable_hold),
            "if_transfer_fails": TRANSFER_FAILURE,
            # An import archive is filed by imports.file, never by the file-handle saves, so it has no attachment route.
            "next": steps if lane == held_uploads.IMPORT_LANE else [
                _attachment_step(saved_to), *steps, *([_status_step(name)] if name is not None else [])],
            **({"status": name} if name is not None else {}),
            **({"saves_to": saved_to} if saved_to is not None else {}),
            **({"warnings": destination_warnings} if destination_warnings else {}),
            **({"size_bytes": size_bytes,
                "resumable": upload_sessions.handoff(endpoint.removesuffix("/upload"), lane=lane, ticket=True)}
               if resumable else {}),
        }

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(prepare())
    # Synchronous command leaves can run on the ASGI loop; retain their verified request context.
    context = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, lambda: asyncio.run(prepare())).result()


#: What a batch item may name; the same fields as one ticket call, without the lane, hold, scope and category it shares.
_BATCH_ITEM_FIELDS = ("filename", "size_bytes", "expected_sha256", "description")
#: The parts of a ticket reply that a batch says once for all its files.
_SHARED_REPLY_PARTS = ("next", "outcome", "if_transfer_fails")


def prepare_batch(
    vault_root: Path, items: Sequence[Mapping[str, object]], *, lane: str, scope: str | None = None,
    category: str | None = None, held_only: bool = False, base_url: str | None = None, max_bytes: int | None = None,
) -> dict:
    """Issue one ticket per file of a batch, or none: the floor and the quota admit the files together.

    Each item names its file (`filename` and `size_bytes`, which every ticket of a batch declares) and may
    give `expected_sha256` and `description`. The lane, hold, scope and category are shared. A ticket that fails
    after earlier ones were issued takes them back, so the reply either lists every ticket or says why none exists.
    """
    from .cli_ops import OpError

    if lane not in HANDOFF_LANES or lane == held_uploads.IMPORT_LANE:
        raise ValueError("INVALID_MODE: `uploads` takes lane source or evidence")
    if not isinstance(items, (list, tuple)) or not 1 <= len(items) <= held_uploads.UPLOAD_BATCH_MAX:
        raise ValueError(f"INVALID_MODE: `uploads` takes 1 to {held_uploads.UPLOAD_BATCH_MAX} files")
    destination = {"scope": scope, "category": category} if scope is not None and category is not None else None
    limit = ticket_limit(max_bytes)
    who = replace(principal.effective_principal(), administrative_ingress=False)
    cloud = cloud_cell.is_cloud_issuer_family(who.issuer_family)
    cap = upload_sessions.max_bytes_from_env()
    for index, item in enumerate(items):
        name = f"uploads[{index}]"
        if not isinstance(item, Mapping) or set(item) - set(_BATCH_ITEM_FIELDS):
            raise ValueError(f"INVALID_MODE: {name} takes only {', '.join(_BATCH_ITEM_FIELDS)}")
        if not isinstance(item.get("filename"), str) or type(item.get("size_bytes")) is not int:
            raise ValueError(f"INVALID_MODE: {name} needs `filename` and `size_bytes`; give both for every file")
        size = item["size_bytes"]
        # The lane's own one-request limit comes first, as in a single call: a Cloud user cannot change the cap.
        if size > limit and (cloud or max_bytes is not None):
            if cloud:
                raise ValueError(
                    f"TOO_LARGE: {name} is {size:,} bytes and Evermatter Cloud takes a file of at most {limit:,} "
                    f"bytes in one upload. Send a file of at most {limit:,} bytes; no ticket was issued")
            raise ValueError(
                f"TOO_LARGE: {name} is {size:,} bytes and this handoff holds at most {limit:,} bytes with "
                "max_bytes set. Send it with its own upload_files call without max_bytes, which sends it in parts; "
                "no ticket was issued")
        if size > cap:
            refusal = upload_sessions.too_large(size, name)
            raise ValueError(f"{refusal}; no ticket was issued")
    sizes = [item["size_bytes"] for item in items]
    from . import media_store

    charged = media_store.allowance_charges(vault_root, lane, [(item["filename"], item["size_bytes"]) for item in items])
    batch_in_parts = any(item["size_bytes"] > limit and not cloud and max_bytes is None for item in items)
    issued: list[dict] = []
    try:
        for index, item in enumerate(items):
            issued.append(prepare_upload(
                vault_root, lane=lane, expected_sha256=item.get("expected_sha256"), base_url=base_url,
                max_bytes=max_bytes, size_bytes=item["size_bytes"], filename=item["filename"], held_only=held_only,
                destination=None if destination is None else {**destination, "description": item.get("description")},
                description=None if destination is not None else item.get("description"),
                others=tuple(sizes[:index] + sizes[index + 1:]),
                others_charged=sum(charged) - charged[index], batch_in_parts=batch_in_parts))
    except BaseException as error:
        for reply in issued:
            revoke_ticket(vault_root, reply["token"])
        if isinstance(error, ValueError):
            code, _, reason = str(error).partition(": ")
            raise ValueError(f"{code}: no ticket was issued for these {len(items)} files; uploads[{len(issued)}] "
                             f"({items[len(issued)]['filename']}) was refused: {reason}") from error
        if isinstance(error, OpError):
            error.remediation = f"No ticket was issued for these {len(items)} files. {error.remediation or ''}".strip()
        raise
    return _batch_reply(issued, lane)


def _batch_reply(issued: list[dict], lane: str) -> dict:
    """One reply for a batch: each ticket as its own handoff descriptor, then the steps that send them all."""
    first = issued[0]
    # Each reply's steps are the closed set this module builds (send, page, save), each at most once,
    # so they are indexed by their own step token.
    by_step = [{step["step"]: step for step in reply["next"]} for reply in issued]
    in_parts = any("resumable" in reply for reply in issued)  # nosemgrep: ep-lexical-intent -- a reply dict key test, not text.
    tickets = []
    for reply, steps_of in zip(issued, by_step, strict=True):
        shared = ("outcome", "if_transfer_fails") if in_parts else _SHARED_REPLY_PARTS
        ticket = {key: value for key, value in reply.items() if key not in shared}
        page = steps_of.get("page")
        tickets.append({**ticket, **({"page": page["url"]} if page is not None else {})})
    sends = [steps_of["send"] for steps_of in by_step]
    count = len(issued)
    cli = "evermatter attach " + " ".join(f"<file {number}>" for number in range(1, count + 1)) \
        + " --handoff-file handoff.json --root <dir>"
    if in_parts:
        steps = [
            first["next"][0],
            {"step": "send",
             "text": (f"Send each file with the steps of its ticket in `tickets`, in the order of `uploads`. "
                      "A ticket with `resumable` sends its file in parts through its `open`, `send` and `check` "
                      "lines; any other ticket sends once with its own `send` line. With the CLI, save this reply "
                      "as handoff.json and run `cli` with the files in the same order. Each upload works on its "
                      f"own: a send that keeps nothing leaves its upload usable for up to {MAX_SENDS} sends; "
                      "a send that fails after its file arrives uses up only that upload."),
             "cli": cli},
        ]
    else:
        shell = " ; ".join(
            send["shell"].replace("<token>", f"<token {number}>").replace("<file>", f"<file {number}>")
            for number, send in enumerate(sends, start=1))
        steps = [
            first["next"][0],
            {"step": "send",
             "text": (f"Send the {count} files once each, in the order of `uploads`. In `shell`, replace <token N> with "
                      f"the `token` of uploads[N-1] and <file N> with that file's path. With the CLI, save this reply as "
                      f"handoff.json and run `cli` with the files in the same order. Each upload works on its own: "
                      f"a send that keeps nothing leaves its upload usable for up to {MAX_SENDS} sends; a send that "
                      "fails after its file arrives uses up only that upload."),
             "shell": shell, "cli": cli},
            *([by_step[0]["save"]] if "save" in by_step[0] else []),
        ]
    saved = "saves_to" in first
    return {
        "outcome": (f"These {count} files are not kept yet; "
                    + ("each is saved as proof as soon as it arrives." if saved
                       else "each is kept once it is sent and saved.")),
        "handoff_status": "handoff_prepared", "committed": False, "lane": lane, "hold": first["hold"],
        "upload_url": first["upload_url"], "tickets": tickets, "next": steps,
        "if_transfer_fails": TRANSFER_FAILURE,
    }


def revoke_ticket(vault_root: Path, token: str) -> None:
    """Delete an unsent ticket and its status record; a failed batch takes back the tickets it issued."""
    resumable = parse_ticket(token, resumable=True) is not None
    nonce = ticket_nonce(token)
    if nonce is None:
        return
    key = hashlib.sha256(nonce.encode("ascii")).hexdigest()
    # An unrevoked ticket was never shown to the caller and expires on its own, so a failed removal is not an error.
    with contextlib.suppress(OSError):
        store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
        with FileLock(store / ".lock"):
            private_state.remove(store / f"{key}.json")
        private_state.remove(private_state.store(vault_root, STATUS_STORE_DIRNAME) / f"{status_name(key)}.json")


def ticket_limit(max_bytes: int | None = None) -> int:
    """The most bytes one request of a ticket may carry: listener and edge caps, the client budget, and the caller's own cap.

    A file above this limit goes in parts on a personal server, so this is the routing limit, not the largest file
    the server keeps. `upload_sessions` owns both request settings and the per-file cap.
    """
    from .client_artifacts import fetch_budget

    limit = min(upload_sessions.ticket_request_max_bytes(), fetch_budget().max_file_bytes)
    if max_bytes is not None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("INVALID_UPLOAD_HANDOFF: max_bytes must be positive")
        limit = min(limit, max_bytes)
    return limit


def _admit_issue(
    vault_root: Path, binding: str, size_bytes: int | None, limit: int, others: tuple[int, ...] = (), *,
    held: bool, session: bool = False, saves_on_arrival: bool = False, part_sent: bool = False,
) -> None:
    """Refuse at issue a ticket whose send the disk floor or the hold quota would refuse.

    The floor applies with or without a declared size; the quota needs the size and only a send that ends as a
    held file meets it. The refusals are the ones the send would meet, so the agent hears them before any byte moves.
    ``limit`` is the ticket's own limit; a held resumable ``session`` holds under the session limit instead, as its
    commit does. ``part_sent`` says that this ticket or another ticket of its batch sends a file in parts, so the
    held bytes share the session cap. ``others`` are the other files of the same batch. The floor holds them together with this one, because every
    original stays on the volume. The quota does so only for files that stay held together: a ticket that saves on
    arrival releases its hold with a save that succeeds, so its send meets the quota alone.
    """
    from . import media_capacity

    media_capacity.require_room(vault_root, size_bytes, more=others if size_bytes is not None else ())
    if held and size_bytes is not None:
        held_together = () if saves_on_arrival else others
        refusal = held_uploads.quota_refusal(
            vault_root, binding, size_bytes + sum(held_together),
            held_uploads.hold_limit(session=session, ticket_max_bytes=limit),
            count=1 + len(held_together), part_sent=part_sent)
        if refusal is not None:
            raise ValueError(f"{refusal.code}: {refusal.reason}")


def description_note(lane: str) -> str:
    """The reply line for a `description` that a ticket does not store: the save and the field that take it.

    A save with a `description` field takes it there. Otherwise the line says so and names the field that keeps free
    text about why the file is kept, spelled the way the caller's tool spells it.
    """
    from . import operation_entries

    if lane not in held_uploads.LANE_COMMANDS or lane == held_uploads.IMPORT_LANE:
        return "`description` is not stored: an import upload takes none."
    command = held_uploads.LANE_COMMANDS[lane]
    tool, arguments = operation_entries.spell_call(command, {"description": "x"}, "public")
    if "description" in arguments:
        return f"`description` is not stored with this upload: give it to {tool} as `description` when you save the file."
    _, spelled = operation_entries.spell_call(command, {"why_captured": "x"}, "public")
    free_text = next((name for name in spelled if name != "options"), None)
    return (f"`description` is not stored with this upload, and {tool} has no `description` field."
            + (f" Put what you would say about the file in its `{free_text}`, which keeps why the file is worth keeping."
               if free_text else ""))


def _destination(
    lane: str, destination: Mapping[str, str | None] | None,
) -> tuple[dict[str, str | None] | None, list[str]]:
    """The checked Evidence destination a ticket saves to on arrival, and any redaction warning for its caption."""
    if destination is None:
        return None, []
    from . import preserve

    if lane != "evidence":
        raise ValueError("INVALID_UPLOAD_HANDOFF: scope and category save an evidence upload on arrival; use lane evidence")
    for field in ("scope", "category"):
        reason = preserve.destination_segment_refusal(destination.get(field), field=field)
        if reason is not None:
            raise ValueError(f"INVALID_PRESERVE: {reason}")
    _content, caption, _text, warnings = preserve.redact_capture_text(description=destination.get("description"))
    return {"scope": destination["scope"], "category": destination["category"], "description": caption}, warnings


def page_endpoint(upload_url: str) -> str:
    """The page a person opens to send one file with a ticket, beside the upload route it posts to."""
    return upload_url.rstrip("/") + "/send"


async def claim_upload(
    vault_root: Path, token: str, *, resumable: bool = False, size_bytes: int | None = None, sha256: str | None = None,
    admit: Callable[[principal.RequestPrincipal, dict], Awaitable[None]] | None = None,
    admit_ticket: Callable[[dict], Awaitable[None]] | None = None,
) -> dict:
    """Consume the ticket before byte receipt, after delegated admission if supplied.

    `admit_ticket` is a plain ticket's admission, called with the whole ticket record under the ticket's
    principal after its checks and before the ticket is spent, so that what it raises leaves the ticket
    usable. It raises no `ValueError`, which the routes answer as an unusable ticket. The claimed ticket
    carries that record as `issued`, which `restore_ticket` puts back when the send keeps nothing.
    """
    secret = parse_ticket(token, resumable=resumable)
    if secret is None:
        raise _unavailable()
    store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
    key = hashlib.sha256(secret.encode("ascii")).hexdigest()
    path = store / f"{key}.json"
    with FileLock(store / ".lock"):
        try:
            from .source_capture import validate_sha256

            record = json.loads(path.read_text(encoding="utf-8"))
            who = upload_tokens._principal_from_values(dict(record["principal"]))
            # Only a ticket that saves on arrival may go without a digest: a person picks its file on a page,
            # or the send's own `sha256` field or `Upload-Metadata` carries it.
            if record["expected_sha256"] is not None or not bound_to_save(record):
                validate_sha256(record["expected_sha256"])
            bound_size = record["max_bytes"]
            if resumable:
                if (record["size_bytes"] != bound_size or size_bytes != bound_size
                        or (record["expected_sha256"] is not None and sha256 != record["expected_sha256"])
                        or not raw_protection.is_owner(who)):
                    raise _unavailable()
            elif "size_bytes" in record:
                raise _unavailable()
            if (not math.isfinite(float(record["expires"])) or float(record["expires"]) <= _now()
                    or record["deployment"] != artifact_recovery.deployment(vault_root)
                    or record["binding"] != held_uploads.principal_binding(who)
                    or record["lane"] not in HANDOFF_LANES
                    or record.get("claim") is True
                    or type(bound_size) is not int
                    or not 0 < bound_size <= upload_sessions.max_bytes_from_env()):
                raise _unavailable()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise _unavailable() from None
    if resumable:
        await _check_source_authority(vault_root, who)
        if admit is not None:
            await admit(who, record)
    elif not await _active(vault_root, who):
        raise _unavailable()
    elif admit_ticket is not None:
        # The ticket's refusals are the ticket holder's own: a refusal for room says no more than that holder may hear.
        with principal.request_scope(who):
            await admit_ticket(record)
    with FileLock(store / ".lock"):
        try:
            if json.loads(path.read_text(encoding="utf-8")) != record or float(record["expires"]) <= _now():
                raise _unavailable()
            path.unlink()
        except (OSError, ValueError, KeyError, TypeError):
            raise _unavailable() from None
        try:
            # Refuse before accepting bytes if consumption cannot survive a crash;
            # otherwise replay can recreate a cancelled import's upload identity.
            private_state.sync_directory(store)
        except OSError:
            if resumable:
                raise SourceTicketSpent(TICKET_UNUSABLE_REASON) from None
            raise _unavailable() from None
    # The ticket is spent; its bound status record, when one exists, moves to arriving.
    update_status(vault_root, status_name_of(record, key), state="arriving")
    return {**record, "principal": who, "nonce": secret, "issued": record,
            **({"source_handoff": {"principal": record["principal"], "binding": record["binding"],
                                  "deployment": record["deployment"], "ticket_sha256": key,
                                  "status": status_name_of(record, key)}} if resumable else {})}


def restore_ticket(vault_root: Path, ticket: dict, *, resumable: bool = False) -> bool:
    """Put a spent ticket's send back, up to `MAX_SENDS`, when its send kept nothing and the record still holds.

    A send that kept nothing leaves the ticket usable, so `issued` (the stored record) goes back with a send
    count that bounds how many refusals one ticket absorbs. A live record of the same key — a fresh claim
    exchange wrote one — stops the restore.
    """
    issued = ticket.get("issued")
    nonce = ticket.get("nonce")
    if not isinstance(issued, dict) or not isinstance(nonce, str):
        return False
    store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
    key = hashlib.sha256(nonce.encode("ascii")).hexdigest()
    try:
        with FileLock(store / ".lock"):
            sends = int(issued.get("sends", 0)) + 1
            if (sends >= MAX_SENDS or not math.isfinite(float(issued["expires"]))
                    or float(issued["expires"]) <= _now() or (store / f"{key}.json").exists()):
                return False
            private_state.write_record(store, key, {**issued, "sends": sends}, temp_suffix=".part")
            private_state.sync_directory(store)
            return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def say_ticket(reason: str, *, usable: bool, bound: bool = False) -> str:
    """The refused send's plain next step: send again when nothing was kept, else ask for a new upload.

    `bound` marks a ticket a one-step save call minted: its new upload comes from calling the save
    again, so the remedy never points at `upload_files`.
    """
    remedy = RETRY_REMEDY if usable else BOUND_SPENT_REMEDY if bound else SPENT_REMEDY
    return reason.rstrip() + (" " if reason.rstrip().endswith(".") else ". ") + remedy


def claim_is_live(vault_root: Path, token: object) -> bool:
    """Whether a claim's record is back and still exchangeable — true only when a refused issue restored it."""
    secret = parse_ticket(token, claim=True)
    if secret is None:
        return False
    store = private_state.store(vault_root, STORE_DIRNAME)
    key = hashlib.sha256(secret.encode("ascii")).hexdigest()
    try:
        record = json.loads((store / f"{key}.json").read_text(encoding="utf-8"))
        who = upload_tokens._principal_from_values(dict(record["principal"]))
        return (record.get("claim") is True and math.isfinite(float(record["expires"]))
                and float(record["expires"]) > _now()
                and record["deployment"] == artifact_recovery.deployment(vault_root)
                and record["binding"] == held_uploads.principal_binding(who))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def exchange_claim(vault_root: Path, token: object, *, size_bytes: int) -> dict:
    """Consume a save-bound claim for the send its measured size needs; restore the claim when issue is refused.

    The claim spends under the ticket store's lock before `prepare_upload` runs, as `claim_upload` spends a
    ticket, so two exchanges of one claim cannot both mint. A refused issue writes the claim back.
    """
    secret = parse_ticket(token, claim=True)
    if secret is None or type(size_bytes) is not int or size_bytes < 0:
        raise _unavailable()
    store = private_state.store(vault_root, STORE_DIRNAME)
    key = hashlib.sha256(secret.encode("ascii")).hexdigest()
    path = store / f"{key}.json"
    with FileLock(store / ".lock"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            who = upload_tokens._principal_from_values(dict(record["principal"]))
            if (record.get("claim") is not True or record["lane"] not in HANDOFF_LANES
                    or not math.isfinite(float(record["expires"])) or float(record["expires"]) <= _now()
                    or record["deployment"] != artifact_recovery.deployment(vault_root)
                    or record["binding"] != held_uploads.principal_binding(who)):
                raise _unavailable()
            path.unlink()
            private_state.sync_directory(store)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise _unavailable() from None
    try:
        with principal.request_scope(who):
            reply = prepare_upload(
                vault_root, lane=record["lane"], expected_sha256=record.get("expected_sha256"),
                size_bytes=size_bytes, filename=record.get("filename"),
                save=record.get("save"), status=record.get("status"),
            )
    except BaseException:
        with FileLock(store / ".lock"):
            private_state.write_record(store, key, record, temp_suffix=".part")
            private_state.sync_directory(store)
        raise
    diagnostics = reply.get("diagnostics") or {}
    session = diagnostics.get("kind") == "session"
    return {
        "token": diagnostics.get("token"), "status": diagnostics.get("status"),
        "kind": EXCHANGE_SESSION_KIND if session else EXCHANGE_SEND_KIND,
        "target": upload_sessions.SESSIONS_PATH if session else "/upload",
    }


def source_principal(vault_root: Path, record: dict) -> principal.RequestPrincipal:
    """Reconstruct a personal Source session's authority from its private, issued record."""
    try:
        from .source_capture import validate_sha256

        authority = record["source_handoff"]
        who = upload_tokens._principal_from_values(dict(authority["principal"]))
        validate_sha256(authority["ticket_sha256"])
        if (authority["deployment"] != artifact_recovery.deployment(vault_root)
                or not authority["binding"] or authority["binding"] != record["binding"]
                or authority["binding"] != held_uploads.principal_binding(who)):
            raise _unavailable()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise _unavailable() from None
    _require_source_governance(vault_root, who)
    _require_source_login(auth_sessions.origin_login_state_sync(who, require_owner=True))
    return who
