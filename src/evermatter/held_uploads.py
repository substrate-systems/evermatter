"""Held uploads: a verified session's bytes, waiting for a command to commit them.

`preserve-attachment-originals`. A same-machine client holds an attachment as a
local file, and no tool argument may name a local path. It sends the bytes to
the local listener's `/upload` with `hold=1` instead, and gets back a file
handle of the same four-field shape a chat client's attachment has. Its
`download_url` is an opaque `evermatter-held:<secret>` reference, which
`preserve_artifacts` or `capture_source` redeems without a network request.

A hold is private machine-local state, never vault content. It is bound to the
client login that sent it and to one lane, redeemable once, and gone
after `HOLD_TTL_SECONDS`. A renewed access token is the same login
(`login_binding`). A service job that stages bytes for the caller who
asked binds its hold to the job's own identity instead (`job_binding`): a stdio
or cell principal carries no verified client session at all. Every reason a
handle cannot be redeemed by the
caller presenting it -- unknown, malformed, another session's, expired, spent
-- gets one answer, so a handle leaks nothing about holds its presenter does
not own. Checks run before the claim, so a refused redemption consumes nothing,
and a command that claims a hold but stores nothing puts it back with `restore`.
Each login may keep at most `HOLD_MAX_COUNT` holds at once, holding
together no more bytes than the largest single hold accepts, so one hold of that
size always fits. A hold that would not fit in free disk is refused before a
byte is copied.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from . import media_capacity, private_state
from .governance import principal

#: The `download_url` scheme of a held handle. Never fetched.
HELD_SCHEME = "evermatter-held:"
#: Handles are one-hour state, so a hold made before the rename may still be redeemed under the old
#: scheme. The server emits only `HELD_SCHEME`.
PREVIOUS_HELD_SCHEME = "exomem-held:"
#: How long a hold waits for its command.
HOLD_TTL_SECONDS = 3600
#: The lane of an archive that `imports.file` unpacks into a stage; no bearer-token route offers it.
IMPORT_LANE = "import"
#: Lanes a hold can be committed through, and the command that commits each.
LANE_COMMANDS = {
    "evidence": "preserve_artifacts", "source": "capture_source", IMPORT_LANE: "manage_memory imports.file",
}
STORE_DIRNAME = "held-uploads"
#: Live holds one login may keep: two full file-handle batches.
HOLD_MAX_COUNT = 16
#: The files one `upload_files` call takes tickets for.
UPLOAD_BATCH_MAX = 8
#: The one list of the fields a save's `upload` call refuses as sent, beside the file inputs it replaces. The public
#: tools refuse them in `options` and the save commands as their own arguments.
UPLOAD_EXCLUDED_FIELDS = ("passages", "adoption", "archive", "transcriptions", "capture_reservation")  # nosemgrep: ep-word-set -- closed save argument names.

_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_CHUNK = 1024 * 1024
UNAVAILABLE_REASON = "no redeemable held upload for this handle"
_now = time.time
# This suffix is the closed private-store protocol for committed cancellation.
_CANCELLING_SUFFIX = ".cancelling.json"
#: A hold's marker that a queued save keeps its file: `<key>.kept` holds the save's ref, the hold's binding and the
#: id of the pinned copy. It outlives the hold, as the pin does, and it is no `.json`, so it counts as no hold and
#: no cancellation. The sweep drops one a month old, and a refusal drops one whose pin is gone.
_KEPT_SUFFIX = ".kept"
_KEPT_MARKER_SECONDS = 30 * 24 * 3600
#: The field that names the login beside a record's `binding`, which names one access session. A record of an earlier
#: version has none and answers only its access session.
LOGIN_FIELD = "login_binding"


class HeldUploadError(Exception):
    """A stable, content-free refusal to hold or redeem."""

    def __init__(self, code: str, reason: str, *, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        #: Response headers that go with the refusal over HTTP, such as the `Retry-After` of a refusal for room.
        self.headers = dict(headers or {})


@dataclass(frozen=True)
class Redeemed:
    """Held bytes claimed by one redemption; the caller owns and removes `path`."""

    path: Path
    size: int
    sha256: str
    content_type: str | None
    filename: str
    key: str = ""
    record: dict | None = None
    batch: bool = False


def is_held_reference(value: object) -> bool:
    return isinstance(value, str) and value.startswith((HELD_SCHEME, PREVIOUS_HELD_SCHEME))


def _reference_secret(reference: str) -> str:
    """The secret after the scheme; the caller has already checked `is_held_reference`."""
    scheme = HELD_SCHEME if reference.startswith(HELD_SCHEME) else PREVIOUS_HELD_SCHEME
    return reference[len(scheme):]


def principal_binding(who: principal.RequestPrincipal) -> str | None:
    """Bind an upload to a client, login generation and verified authorization context."""
    if (not who.resolved or not who.issuer_family
            or who.client_binding is None or who.origin_session is None):
        return None
    values = asdict(who)
    # These fields define authority across MCP and its delegated byte transport.
    fields = ("audience_id", "issuer_family", "client_binding", "origin_session",
              "session_id", "authorization_session_id", "verified_authorization_session")
    return "mcp-session:" + _digest({field: values[field] for field in fields})


def _digest(values: dict) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def login_binding(who: principal.RequestPrincipal) -> str | None:
    """Bind an upload to the login that outlives its access tokens, or None when no request proves one.

    Every refresh gives the login a new access session, so `principal_binding` changes with it. This value puts the
    refresh family of the token that verified this very request in place of the access session and keeps every other
    field. A principal rebuilt from a record proves no login: that work carries the value of its record instead.
    """
    if principal_binding(who) is None:
        return None
    # Imported only for a caller that can own an upload: auth_sessions loads the sign-in stack.
    from . import auth_sessions

    if (family := auth_sessions.current_receipt_family(who)) is None:
        return None
    values = asdict(who)
    origin = values["origin_session"]
    fields = ("audience_id", "issuer_family", "client_binding",
              "session_id", "authorization_session_id", "verified_authorization_session")
    return "mcp-login:" + _digest({
        **{field: values[field] for field in fields},
        "generation": origin["generation"], "audience": origin["audience"], "family": family,
    })


def caller_fields(who: principal.RequestPrincipal) -> dict[str, str]:
    """The ownership fields of an upload record that `who` makes now; empty when `who` can own none."""
    return owner_fields({"binding": principal_binding(who), LOGIN_FIELD: login_binding(who)})


def caller_bindings(who: principal.RequestPrincipal) -> tuple[str, ...]:
    """What `who` owns uploads by: its access session, then its login when this request proves it."""
    return owners(caller_fields(who))


def owner_fields(record: Mapping) -> dict[str, str]:
    """The ownership fields of one upload record, for the next record that the same upload writes."""
    return {field: record[field] for field in ("binding", LOGIN_FIELD) if isinstance(record.get(field), str)}


def names_login(record: Mapping) -> bool:
    """Whether an upload record names the login that owns it, and so rests on more than one access token."""
    return LOGIN_FIELD in owner_fields(record)


def owners(record: Mapping) -> tuple[str, ...]:
    """The values that own one upload record, to count or match the other records of the same owner."""
    return tuple(owner_fields(record).values())


def owned_by(record: object, bindings: Iterable[str]) -> bool:
    """Whether a stored upload record belongs to one of `bindings`, by its access session or by its login.

    The two kinds of value never equal each other, so one record field cannot stand in for the other.
    """
    if not isinstance(record, Mapping):
        return False
    return any(hmac.compare_digest(owner.encode("utf-8"), binding.encode("utf-8"))
               for binding in bindings for owner in owners(record))


_JOB_BINDING: ContextVar[str | None] = ContextVar("exomem_held_uploads_job", default=None)


@contextmanager
def job_binding(identity: str) -> Iterator[None]:
    """Bind holds to a service job's own identity rather than a client session.

    A background job that stages bytes for the caller who asked -- a link acquisition filing its
    fetched original -- runs under a principal that on some surfaces has no verified client session
    at all (the stdio owner, a cell). The identity binds the job's holds to the job alone, and the
    job redeems them inside the same scope.
    """
    token = _JOB_BINDING.set(identity)
    try:
        yield
    finally:
        _JOB_BINDING.reset(token)


def _local_bindings() -> tuple[str, ...]:
    """What a local client's own grant owns holds by: its access session alone, because no local session is ever renewed.

    The local `/upload` binds no principal, so the grant names it. Its own prefix keeps these holds apart from the
    ones that the same client's tickets make, as the quota always counted them.
    """
    # Imported here: the tool schema reads this module's limits, and CLI prompt hooks must not load the MCP stack.
    from . import local_ingress

    grant = local_ingress.current_grant()
    return () if grant is None or not grant.session_id else (f"mcp-local:{grant.session_id}",)


def _bindings() -> tuple[str, ...]:
    """A service job's own binding when one is scoped, then the verified caller's, then its local grant's."""
    job = _JOB_BINDING.get()
    return (*((job,) if job is not None else ()),
            *caller_bindings(principal.effective_principal()), *_local_bindings())


def _new_owner(login: str | None) -> dict[str, str]:
    """The ownership fields of a hold that the caller makes now; empty when nothing verified the caller.

    `login` is the value that the upload's own ticket recorded, for an arrival with no live token. A job's hold
    belongs to the job alone, so it takes no login of its own accord.
    """
    job = _JOB_BINDING.get()
    bound = (job,) if job is not None else caller_bindings(principal.effective_principal()) or _local_bindings()
    if not bound:
        return {}
    login = login or (bound[1] if len(bound) > 1 else None)
    return {"binding": bound[0], **({LOGIN_FIELD: login} if login is not None else {})}


def _store(vault_root: Path) -> Path:
    return private_state.store(vault_root, STORE_DIRNAME)


def _key(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _unavailable() -> HeldUploadError:
    return HeldUploadError("HELD_UPLOAD_UNAVAILABLE", UNAVAILABLE_REASON)


def note_kept(vault_root: Path, reference: str, *, owner: Mapping[str, str], pin: str, ref: str) -> None:
    """Record that the queued save `ref` keeps the file of the hold `reference` names, as the pinned copy `pin`.

    `owner` holds the hold's own `owner_fields`.

    A later redeem of the handle, after the hold has expired, then names that save. It only improves a refusal's
    words, so a store that cannot take the marker leaves the save as it is.
    """
    if not is_held_reference(reference):
        return
    try:
        store = _store(vault_root)
        key = _key(_reference_secret(reference))
        with FileLock(store / ".lock"), private_state.stage_record(
            store, key, {**owner, "pin": pin, "kept_as": ref}, temp_suffix=".part",
        ) as marker:
            os.replace(marker, store / f"{key}{_KEPT_SUFFIX}")
    except (OSError, ValueError):
        pass


def _kept_refusal(vault_root: Path, store: Path, key: str, bindings: tuple[str, ...]) -> HeldUploadError | None:
    """The refusal that names the queued save that keeps this hold's file, for the login that held it; else None."""
    from . import write_intake_pins

    marker = store / f"{key}{_KEPT_SUFFIX}"
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
        pin, ref = str(record["pin"]), str(record["kept_as"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not write_intake_pins.keeps(vault_root, pin):
        _remove(marker)  # the save landed or was dismissed: nothing keeps the file any more
        return None
    if not owned_by(record, bindings):
        return None
    return HeldUploadError(
        "HELD_UPLOAD_KEPT",
        f"a queued save already holds this file as {ref}; read that save with read_page before you send anything again",
    )


_remove = private_state.remove


def _finish_cancellation(store: Path, key: str, marker: Path) -> None:
    """Keep the cleanup owner and quota charge until payload removal is durable."""
    if (store / f"{key}.json").exists():
        raise OSError("conflicting upload ownership")
    private_state.sync_directory(store)
    (store / f"{key}.bin").unlink(missing_ok=True)
    private_state.sync_directory(store)
    marker.unlink()
    private_state.sync_directory(store)


def marker_key(marker: Path) -> str | None:
    """The storage key a cancellation marker names, or None for a file this store never wrote."""
    key = marker.name.removesuffix(_CANCELLING_SUFFIX)
    # Storage keys have the closed SHA-256 hex filename format; malformed state owns no other path.
    if len(key) == 64 and all(character in "0123456789abcdef" for character in key):
        return key
    return None


def _sweep(store: Path, now: float) -> None:
    """Drop expired holds and anything a crashed hold or claim left behind."""
    for meta_path in store.glob("*.json"):
        if meta_path.name.endswith(_CANCELLING_SUFFIX):
            key = marker_key(meta_path)
            if key is not None:
                try:
                    _finish_cancellation(store, key, meta_path)
                except OSError:
                    pass  # Its surviving marker retains the quota charge, including after expiry.
            continue
        try:
            expires = float(json.loads(meta_path.read_text(encoding="utf-8"))["expires"])
        except (OSError, ValueError, KeyError, TypeError):
            expires = 0.0
        if expires <= now:
            _remove(meta_path, meta_path.with_suffix(".bin"))
    for marker in store.glob(f"*{_KEPT_SUFFIX}"):
        try:
            stale = marker.stat().st_mtime + _KEPT_MARKER_SECONDS <= now
        except OSError:
            continue
        if stale:
            _remove(marker)
    for leftover in (*store.glob("*.part"), *store.glob("*.claimed-*")):
        try:
            stale = leftover.stat().st_mtime + 2 * HOLD_TTL_SECONDS <= now
        except OSError:
            continue
        if stale:
            _remove(leftover)


def _usage_state(store: Path, bindings: tuple[str, ...]) -> tuple[int, int, bool]:
    """Live holds and held bytes of one owner after a sweep, and whether one came in parts.

    `bindings` are the values of one owner, and a hold that matches several of them counts once.
    """
    count = 0
    size = 0
    part_sent = False
    for meta_path in store.glob("*.json"):
        try:
            record = json.loads(meta_path.read_text(encoding="utf-8"))
            if not owned_by(record, bindings):
                continue
            size += int(record.get("size") or 0)
            part_sent = part_sent or record.get("part_sent") is True
        except (OSError, ValueError, KeyError, TypeError):
            continue
        count += 1
    return count, size, part_sent


def _usage(store: Path, bindings: tuple[str, ...]) -> tuple[int, int]:
    """Live holds and held bytes of one owner, after a sweep."""
    count, size, _part_sent = _usage_state(store, bindings)
    return count, size


def _pending_state(store: Path, bindings: tuple[str, ...]) -> tuple[int, int, bool]:
    with FileLock(store / ".lock"):
        _sweep(store, _now())
        return _usage_state(store, bindings)


def pending_count(store: Path, bindings: tuple[str, ...]) -> tuple[int, int]:
    """One owner's live holds and held bytes, swept under the store lock.

    The count every reader should take: `_usage` alone reports expired holds as
    waiting until the next writer sweeps them, and reads can race a mid-write
    record — so this takes the FileLock and sweeps first, as `hold`/`redeem` do.
    """
    count, size, _part_sent = _pending_state(store, bindings)
    return count, size


def hold_limit(*, session: bool, ticket_max_bytes: int | None = None) -> int:
    """The per-file limit that a hold applies.

    A one-shot ticket's send holds one file under the ticket's own ``ticket_max_bytes``. A held resumable session
    holds its file under the session maximum. The cap on the binding's held total is not always this per-file limit:
    `quota_refusal` and `_hold` derive it from whether a part-sent file is involved, so issue and send use one rule.
    """
    if session:
        from . import upload_sessions

        return upload_sessions.max_bytes_from_env()
    if ticket_max_bytes is None:
        raise ValueError("a one-shot ticket's hold needs the ticket's own limit")
    return ticket_max_bytes


def _quota_cap(limit: int, part_sent: bool) -> int:
    """The held-bytes cap: the session cap once a part-sent file is involved, otherwise the ticket's own."""
    if part_sent:
        from . import upload_sessions

        return upload_sessions.max_bytes_from_env()
    return limit


def _quota_refusal(
    held_count: int, held_bytes: int, held_part_sent: bool,
    size: int, limit: int, *, count: int = 1, part_sent: bool = False,
) -> HeldUploadError | None:
    cap = _quota_cap(limit, part_sent or held_part_sent)
    if held_count + count > HOLD_MAX_COUNT or held_bytes + size > cap:
        return _quota(count=count, size=size, limit=cap, held_count=held_count, held_bytes=held_bytes)
    return None


def quota_refusal(
    vault_root: Path, bindings: tuple[str, ...], size: int, limit: int, *, count: int = 1, part_sent: bool = False,
) -> HeldUploadError | None:
    """The refusal that `hold` would give ``count`` files of ``size`` bytes together, or None when they fit.

    ``bindings`` are the owner's: the issuing caller's at issue, and the ticket's own ones when its file arrives.

    A ticket checks it at issue and before its claim, so that a send the hold would refuse leaves the ticket usable.
    ``limit`` is the `hold_limit` of the ticket's kind. Once the binding holds or is issued a part-sent file, the
    held bytes share the session cap; otherwise they share that ticket limit. Files held together meet the cap as a whole.
    """
    held_count, held_bytes, held_part_sent = _pending_state(_store(vault_root), bindings)
    return _quota_refusal(
        held_count, held_bytes, held_part_sent, size, limit, count=count, part_sent=part_sent)


def _quota(*, count: int, size: int, limit: int, held_count: int, held_bytes: int) -> HeldUploadError:
    """The refusal for a login at its hold quota, naming whether the count or the bytes are the cause."""
    if held_count + count > HOLD_MAX_COUNT:
        if count == 1:
            reason = (f"this login already holds {held_count} files; one more would pass its hold quota of at most "
                      f"{HOLD_MAX_COUNT} files. Redeem or let some expire first")
        else:
            reason = (f"these {count} files would bring this login past its hold quota of at most {HOLD_MAX_COUNT} "
                      f"files; it already holds {held_count}. Redeem or let held uploads expire, or ask for fewer files")
    elif count == 1:
        reason = (f"this login already holds {held_bytes:,} bytes; this file's {size:,} bytes would pass its hold "
                  f"quota of at most {limit:,} bytes in all. Redeem or let held uploads expire, or ask for fewer files")
    else:
        reason = (f"this login already holds {held_bytes:,} bytes; these {count} files, {size:,} bytes together, "
                  f"would pass its hold quota of at most {limit:,} bytes in all. Redeem or let held uploads expire, "
                  "or ask for fewer files")
    return HeldUploadError("HELD_UPLOAD_QUOTA", reason)


def _write_record(store: Path, key: str, record: dict) -> None:
    # The record is what makes a hold redeemable, so it lands last; `_sweep` owns its `.part` temp.
    private_state.write_record(store, key, record, temp_suffix=".part")


@contextmanager
def _refusals_as_held_errors():
    """Hand a typed refusal to the caller as a held-upload error that keeps its HTTP headers.

    It is the outermost lock context of `hold`, so a refusal for room is explained, and reads its recorded
    figures, only after the store lock and the allocation lock are released.
    """
    from .cli_ops import OpError
    from .disk_report import explain_refusal, retry_headers

    try:
        yield
    except OpError as error:
        explain_refusal(error)
        raise HeldUploadError(error.code, error.message, headers=retry_headers(error)) from error


def upload_filename(filename: str) -> str:
    """The file name a multipart hold records: empty for a name of dots alone, which names a folder and no file."""
    from . import media_types

    name = Path(filename.replace("\\", "/")).name.strip()
    if not name.strip("."):
        return ""
    return name if len(name) <= 255 else media_types.cut_name(name)


def picked_filename(filename: str) -> str:
    """The name of a file that a person picked on the page of a link: `upload_filename` of its visible characters.

    The holder of a link may be anyone. A character that turns the writing direction or shows nothing makes a name
    read as another one than it is.
    """
    return upload_filename("".join(
        character for character in filename
        if (kind := unicodedata.category(character))[0] != "C" and kind not in ("Zl", "Zp")))


def hold(
    vault_root: Path,
    stream: BinaryIO,
    *,
    lane: str,
    filename: str,
    content_type: str | None,
    max_bytes: int,
    expected_sha256: str | None = None,
    secret: str | None = None,
    import_key: str | None = None,
    status: str | None = None,
    part_sent: bool = False,
    login: str | None = None,
) -> dict:
    """Hold one upload for the verified session and return its file handle.

    ``max_bytes`` is the hold's limit and the cap on the session's held total: a ticket's or a session's `hold_limit`.
    A caller that can name the hold again without the reply passes its own `secret`; otherwise one is drawn.
    `status` names the upload status record of the ticket that sent the bytes, which a kept save
    updates, and `login` is the login that the ticket recorded: the send itself proves none.
    """
    return _hold(vault_root, stream, None, lane=lane, filename=filename, content_type=content_type,
                 max_bytes=max_bytes, expected_sha256=expected_sha256, secret=secret, import_key=import_key,
                 status=status, part_sent=part_sent, login=login)


def hold_verified_file(
    vault_root: Path,
    path: Path,
    *,
    sha256: str,
    lane: str,
    filename: str,
    content_type: str | None,
    max_bytes: int,
    secret: str,
    import_key: str | None = None,
    status: str | None = None,
    part_sent: bool = False,
    login: str | None = None,
) -> dict:
    """Hold a file that the caller verified against `sha256` and writes no more, without a second copy.

    The store links the file under its own name, so the hold and the caller's name share one copy, and
    redeeming the hold hashes the bytes again. Where the store cannot link it, on another volume or one
    without links, the hold copies the file and first checks the room for that copy, as `hold` does.
    No handle to the file is open while it is linked and renamed: Windows refuses to rename an open file.
    """
    return _hold(vault_root, None, path, lane=lane, filename=filename, content_type=content_type,
                 max_bytes=max_bytes, expected_sha256=sha256, secret=secret, import_key=import_key,
                 status=status, part_sent=part_sent, login=login)


def _linked(source: Path, target: Path) -> bool:
    """Give `source` the new name `target`; False where the volume cannot, so the caller copies instead."""
    try:
        os.link(source, target)
    except OSError:
        return False
    return True


def _hold(
    vault_root: Path,
    stream: BinaryIO | None,
    verified: Path | None,
    *,
    lane: str,
    filename: str,
    content_type: str | None,
    max_bytes: int,
    expected_sha256: str | None,
    secret: str | None,
    import_key: str | None,
    status: str | None,
    part_sent: bool,
    login: str | None,
) -> dict:
    owner = _new_owner(login)
    if not owner:
        raise HeldUploadError(
            "HELD_UPLOAD_LOCAL_ONLY", "uploads need a verified client session"
        )
    if lane not in LANE_COMMANDS:
        raise HeldUploadError("INVALID_UPLOAD", f"lane must be one of {sorted(LANE_COMMANDS)}")
    name = upload_filename(str(filename or ""))
    kind = (content_type or "").split(";", 1)[0].strip()[:255] or None

    store = _store(vault_root)
    with (_refusals_as_held_errors(), FileLock(store / ".lock"),
          media_capacity.upload_room(vault_root, device=store.stat().st_dev) as room):
        now = _now()
        _sweep(store, now)
        held_count, held_bytes, held_part_sent = _usage_state(store, owners(owner))
        if verified is not None:
            length = verified.stat().st_size
        else:
            # The route spools the body before it runs, so its length is known before a byte is copied.
            start = stream.tell()
            length = stream.seek(0, os.SEEK_END) - start
            stream.seek(start)
        if length > max_bytes:
            raise HeldUploadError("TOO_LARGE", "upload exceeds the configured limit")
        cap = _quota_cap(max_bytes, part_sent or held_part_sent)
        if (refusal := _quota_refusal(
                held_count, held_bytes, held_part_sent, length, max_bytes, part_sent=part_sent)) is not None:
            raise refusal
        secret = secret if secret is not None else secrets.token_urlsafe(32)
        if _SECRET.fullmatch(secret) is None:
            raise HeldUploadError("INVALID_UPLOAD", "a hold secret is 43 URL-safe characters")
        key = _key(secret)
        if (store / f"{key}{_CANCELLING_SUFFIX}").exists():
            raise _unavailable()  # A committed cancellation still owns this payload identity.
        if any(store.glob(f"{key}.claimed-batch-*")):
            raise _unavailable()  # A batch may still clean up this identity.
        part = store / f"{key}.{secrets.token_hex(8)}.part"
        try:
            if verified is not None and _linked(verified, part):
                if length > max_bytes:
                    raise HeldUploadError("TOO_LARGE", "upload exceeds the configured limit")
                if held_bytes + length > cap:
                    raise _quota(count=1, size=length, limit=cap, held_count=held_count, held_bytes=held_bytes)
                size, sha256 = length, expected_sha256
            else:
                if room is not None:
                    room.require(length)
                if length > shutil.disk_usage(store).free:
                    raise HeldUploadError("HELD_UPLOAD_NO_SPACE", "not enough free disk space to hold this upload")
                digest = hashlib.sha256()
                size = 0
                # A verified file is opened only to copy it, after the link has failed.
                with verified.open("rb") if verified is not None else nullcontext(stream) as reader:
                    fd, raw = tempfile.mkstemp(prefix=f"{key}.", suffix=".part", dir=store)
                    part = Path(raw)
                    with os.fdopen(fd, "wb") as sink:
                        while chunk := reader.read(_CHUNK):
                            size += len(chunk)
                            if size > max_bytes:
                                raise HeldUploadError("TOO_LARGE", "upload exceeds the configured limit")
                            if held_bytes + size > cap:
                                raise _quota(count=1, size=size, limit=cap, held_count=held_count, held_bytes=held_bytes)
                            digest.update(chunk)
                            sink.write(chunk)
                sha256 = digest.hexdigest()
                if expected_sha256 is not None and not hmac.compare_digest(sha256, expected_sha256):
                    raise HeldUploadError("SOURCE_HASH_MISMATCH", "upload bytes do not match expected_sha256")
            os.replace(part, store / f"{key}.bin")
            record = {
                **owner,
                "lane": lane,
                "sha256": sha256,
                "size": size,
                "content_type": kind,
                "filename": name,
                "expires": now + HOLD_TTL_SECONDS,
                **({"import_key": import_key} if import_key is not None else {}),
                **({"status": status} if status is not None else {}),
                **({"part_sent": True} if part_sent else {}),
            }
            _write_record(store, key, record)
        except BaseException:
            _remove(part, store / f"{key}.bin")
            raise
    return _handle(record, secret, key)


def _handle(record: dict, secret: str, key: str) -> dict:
    """The file handle that names a live hold; its `download_url` is the secret that redeems it."""
    expires_at = dt.datetime.fromtimestamp(record["expires"], tz=dt.UTC)
    return {
        "state": "held",
        "lane": record["lane"],
        "redeem_with": LANE_COMMANDS[record["lane"]],
        "expires_at": expires_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "size": record["size"],
        "hash": record["sha256"],
        "hash_algorithm": "sha256",
        "content_type": record["content_type"],
        "file": {
            "download_url": HELD_SCHEME + secret,
            # Echoed into results and receipts, so it names the hold without
            # carrying the secret that redeems it.
            "file_id": f"held-{key[:16]}",
            "mime_type": record["content_type"] or "application/octet-stream",
            "file_name": record["filename"] or f"held-{key[:16]}",
        },
    }


def link_arrival(vault_root: Path, secret: str, part: Path) -> bool:
    """The caller holds the session and allocation locks through publication."""
    payload = _store(vault_root) / f"{_key(secret)}.bin"
    linked = _linked(payload, part)
    if not linked:
        with payload.open("rb") as source, part.open("xb") as target:
            shutil.copyfileobj(source, target, _CHUNK)
    with part.open("r+b") as durable:
        os.fsync(durable.fileno())
    private_state.sync_directory(part.parent)
    return linked


def release_arrival(vault_root: Path, secret: str) -> None:
    """Drop the session's private hold even if its issuing login has since ended."""
    store, key = _store(vault_root), _key(secret)
    with FileLock(store / ".lock"):
        (store / f"{key}.bin").unlink(missing_ok=True)
        (store / f"{key}.json").unlink(missing_ok=True)


def _require_available(store: Path, record: dict) -> None:
    from . import upload_sessions

    if name := record.get("status"):
        sid = upload_sessions.arrival_id(name)
        owner = store.parent / upload_sessions.SOURCE_STORE_DIRNAME / f"{sid}.json"
        if media_capacity.held_commit_credit() != sid and owner.exists():
            raise _unavailable()


def session_secret(session_id: str) -> str:
    """The secret of the hold that one upload session becomes, derived so a repeated commit names the same hold."""
    digest = hashlib.sha256(f"exomem-session-hold:{session_id}".encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def existing(vault_root: Path, secret: str) -> dict | None:
    """The handle of the live hold that `secret` names for the calling session, or None.

    A commit that a stop interrupted runs again, and its hold must not count against the session's quota twice.
    """
    bindings = _bindings()
    store = _store(vault_root)
    key = _key(secret)
    with FileLock(store / ".lock"):
        _sweep(store, _now())
        try:
            record = json.loads((store / f"{key}.json").read_text(encoding="utf-8"))
            if (not owned_by(record, bindings) or float(record["expires"]) <= _now()
                    or not (store / f"{key}.bin").is_file()):
                return None
            return _handle(record, secret, key)
        except (OSError, ValueError, KeyError, TypeError):
            return None


def live(vault_root: Path, reference: object) -> dict | None:
    """The handle of the calling session's hold that `reference` names, while it lasts; it writes nothing.

    A status read checks the hold this way, so a read never sweeps, claims or extends a hold.
    """
    found = _live(vault_root, reference)
    try:
        return None if found is None else _handle(found.record, _reference_secret(reference), found.key)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def peek(vault_root: Path, reference: object, *, lane: str) -> Redeemed | None:
    """What `redeem` would claim of a live hold for ``lane``. Nothing is claimed, and the bytes are not checked."""
    found = _live(vault_root, reference)
    return found if found is not None and found.record.get("lane") == lane else None


def _live(vault_root: Path, reference: object) -> Redeemed | None:
    secret = reference[len(HELD_SCHEME):] if is_held_reference(reference) else ""
    bindings = _bindings()
    if not bindings or _SECRET.fullmatch(secret) is None:
        return None
    store = _store(vault_root)
    key = _key(secret)
    try:
        record = json.loads((store / f"{key}.json").read_text(encoding="utf-8"))
        payload = store / f"{key}.bin"
        if not owned_by(record, bindings) or float(record["expires"]) <= _now() or not payload.is_file():
            return None
        return _redeemed(payload, record, key, int(record["size"]), str(record["sha256"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pin_source(vault_root: Path, reference: str, *, strict: bool = False) -> Redeemed | None:
    """Find a caller-owned hold that a kept save could pin without claiming it."""
    bindings = _bindings()
    secret = _reference_secret(reference) if is_held_reference(reference) else ""
    if not bindings or _SECRET.fullmatch(secret) is None:
        return None
    try:
        store, key = _store(vault_root), _key(secret)
        record = json.loads((store / f"{key}.json").read_text(encoding="utf-8"))
        size = record["size"]
        if (not owned_by(record, bindings)
                or not (_now() < float(record["expires"]) < math.inf) or type(size) is not int or size < 0):
            return None
        _require_available(store, record)
        payload = store / f"{key}.bin"
        if not stat.S_ISREG(payload.lstat().st_mode):
            return None
        return Redeemed(payload, size, record["sha256"], record["content_type"],
                        record["filename"], key, record)
    except (HeldUploadError, FileNotFoundError):
        return None
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        if strict:
            raise
        return None


def link_pin(vault_root: Path, reference: str, payload: Path, *, size: int, sha256: str, deadline: float) -> None:
    """Link the hold under its claim lock, so redeem or cancel cannot change the path we take."""
    store = _store(vault_root)
    with FileLock(store / ".lock", timeout=max(0.0, deadline - time.monotonic())):
        held = pin_source(vault_root, reference)
        if held is None or held.size != size or held.sha256 != sha256:
            raise OSError("the held file can no longer be pinned")
        os.link(held.path, payload)


def is_cancellable_reference(value: object) -> bool:
    """Whether a value has the held-upload handle form; it proves no ownership."""
    return (is_held_reference(value) and _SECRET.fullmatch(_reference_secret(value)) is not None
            or isinstance(value, str) and re.fullmatch(r"upload-[0-9a-f]{16}", value) is not None)


def cancel(vault_root: Path, reference: str) -> int:
    """Cancel owned waiting bytes only after the launcher has settled older workers.

    The format activates only once this session's ownership is proven, so unknown,
    foreign and malformed handles never add a downgrade step.
    """
    from . import artifact_lifecycle, state_migration

    bindings = _bindings()
    if not bindings or not is_cancellable_reference(reference):
        raise _unavailable()
    if not is_held_reference(reference):
        from . import upload_sessions

        return upload_sessions.cancel_arrival(vault_root, reference, bindings)
    key = _key(_reference_secret(reference))
    try:
        # A lock-free read: `_cancel` proves ownership again under the claim boundary.
        _owned(_store(vault_root), key, bindings)
    except OSError:
        raise _unavailable() from None
    try:
        artifact_lifecycle.activate_cancellation(vault_root)
    except TimeoutError:
        raise HeldUploadError("HELD_UPLOAD_BUSY", "upload ownership is busy; retry this handle") from None
    except state_migration.StateMigrationOfflineRequired:
        raise HeldUploadError(
            "HELD_UPLOAD_LIFECYCLE_REQUIRED",
            "update the managed launcher offline before cancelling held uploads",
        ) from None
    except OSError:
        raise HeldUploadError(
            "HELD_UPLOAD_CANCELLATION_INCOMPLETE", "upload cleanup could not be made durable; retry this handle",
        ) from None
    return _cancel(vault_root, reference)


def _owned(store: Path, key: str, bindings: tuple[str, ...]) -> tuple[Path, Path, int]:
    """Return the owning metadata, its marker path and charge, or raise unavailable.

    A surviving marker is owned work to finish; an active record must be unexpired with its payload.
    """
    active = store / f"{key}.json"
    marker = store / f"{key}{_CANCELLING_SUFFIX}"
    metadata = marker if marker.exists() else active
    try:
        record = json.loads(metadata.read_text(encoding="utf-8"))
        size = record["size"]
        expires = float(record["expires"])
    except (OSError, ValueError, KeyError, TypeError):
        raise _unavailable() from None
    if not owned_by(record, bindings):
        raise _unavailable()
    if type(size) is not int or size < 0 or not math.isfinite(expires) or expires <= 0:
        raise _unavailable()
    if metadata is active and (expires <= _now() or not (store / f"{key}.bin").is_file()):
        raise _unavailable()
    _require_available(store, record)
    return metadata, marker, size


def _cancel(vault_root: Path, reference: str) -> int:
    """Cancel one owned unclaimed hold; the lifecycle-admitted leaf owns exposure.

    Return only its confirmed quota charge. Never inspect unrelated uploads or
    wait for the claim lock. Unavailable and failed operations claim no release.
    """
    bindings = _bindings()
    if not bindings or not is_cancellable_reference(reference):
        raise _unavailable()
    key = _key(_reference_secret(reference))
    try:
        store = _store(vault_root)
        with FileLock(store / ".lock", timeout=0):
            metadata, marker, size = _owned(store, key, bindings)
            if metadata != marker:
                # Windows requires a writable handle to flush the record; its contents stay unchanged.
                with metadata.open("r+b") as source:
                    os.fsync(source.fileno())
                os.rename(metadata, marker)
            _finish_cancellation(store, key, marker)
            return size
    except FileLockTimeout:
        raise HeldUploadError("HELD_UPLOAD_BUSY", "the upload claim is busy; retry shortly") from None
    except OSError:
        raise HeldUploadError(
            "HELD_UPLOAD_CANCELLATION_INCOMPLETE",
            "upload cancellation could not confirm cleanup; retry this handle",
        ) from None


def redeem(
    vault_root: Path,
    reference: str,
    *,
    lane: str | None,
    admit: Callable[[int], None] | None = None,
    batch_part: str | None = None,
) -> Redeemed:
    """Claim one hold for the verified session through a command of `lane`.

    `admit` sees the held size before the claim, so a caller's byte budget can
    refuse a hold without spending it.
    """
    secret = _reference_secret(reference) if is_held_reference(reference) else ""
    bindings = _bindings()
    if not bindings or _SECRET.fullmatch(secret) is None or lane is None:
        raise _unavailable()
    store = _store(vault_root)
    key = _key(secret)
    meta_path = store / f"{key}.json"
    payload = store / f"{key}.bin"
    batch_path = None if batch_part is None else _batch_path(store, key, batch_part)
    with FileLock(store / ".lock"):
        _sweep(store, _now())
        if batch_path is not None and batch_path.is_file():
            payload = batch_path
        try:
            record = json.loads(meta_path.read_text(encoding="utf-8"))
            expires = float(record["expires"])
        except (OSError, ValueError, KeyError, TypeError):
            raise (_kept_refusal(vault_root, store, key, bindings) or _unavailable()) from None
        if not owned_by(record, bindings):
            raise _unavailable()
        if expires <= _now():
            _remove(meta_path, payload)
            raise _unavailable()
        _require_available(store, record)
        if record.get("lane") != lane:
            # Only the holding session gets here, so naming the lane discloses
            # nothing it does not already know.
            raise HeldUploadError(
                "HELD_UPLOAD_LANE",
                f"this upload is held for {LANE_COMMANDS.get(str(record.get('lane')), 'another lane')}",
            )
        if admit is not None:
            admit(int(record.get("size") or 0))
    # A large hold takes long to read, so it is hashed without the store's lock, which every hold and redemption takes.
    digest = hashlib.sha256()
    size = 0
    try:
        with payload.open("rb") as source:
            hashed = os.fstat(source.fileno())
            while chunk := source.read(_CHUNK):
                size += len(chunk)
                digest.update(chunk)
    except OSError:
        raise _unavailable() from None
    changed = size != record.get("size") or digest.hexdigest() != record.get("sha256")
    with FileLock(store / ".lock"):
        try:
            # The hold is claimed only if no other redemption or cancellation touched it since the read.
            current = os.stat(payload)
            unchanged = (json.loads(meta_path.read_text(encoding="utf-8")) == record
                         and (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
                         == (hashed.st_dev, hashed.st_ino, hashed.st_size, hashed.st_mtime_ns))
        except (OSError, ValueError):
            unchanged = False
        if not unchanged or float(record["expires"]) <= _now():
            raise _unavailable()
        if changed:
            _remove(meta_path, payload)
            raise HeldUploadError(
                "HELD_UPLOAD_CHANGED", "the held bytes no longer match what was held"
            )
        claimed = batch_path or store / f"{key}.claimed-{secrets.token_hex(8)}"
        try:
            if payload != claimed:
                os.rename(payload, claimed)  # exactly one redemption wins
        except OSError:
            raise _unavailable() from None
        if batch_path is None:
            _remove(meta_path)
        else:
            private_state.sync_directory(store)
        return _redeemed(claimed, record, key, size, digest.hexdigest(), batch=batch_path is not None)


def _redeemed(path: Path, record: dict, key: str, size: int, sha256: str, *, batch: bool = False) -> Redeemed:
    return Redeemed(path=path, size=size, sha256=sha256, content_type=record.get("content_type") or None,
                    filename=str(record.get("filename") or ""), key=key, record=record, batch=batch)


def _batch_path(store: Path, key: str, batch_part: str) -> Path:
    return store / f"{key}.claimed-batch-{hashlib.sha256(batch_part.encode()).hexdigest()}"


def of_batch(
    vault_root: Path, reference: str, *, batch_part: str, size: int, sha256: str, content_type: str | None, filename: str,
) -> Redeemed:
    """The hold of a file that an earlier attempt of the batch stored. Its bytes and its record may be gone already."""
    store, key = _store(vault_root), _key(_reference_secret(reference))
    return Redeemed(_batch_path(store, key, batch_part), size, sha256, content_type, filename, key, batch=True)


def restore(vault_root: Path, redeemed: Redeemed) -> bool:
    """Put claimed bytes back as the same hold when their command stored nothing.

    The handle, lane, binding and expiry are unchanged, so the holding session
    can retry until the hold expires. Bytes that cannot be put back are removed.
    Returns whether the hold is back.
    """
    record = redeemed.record
    if not redeemed.key or record is None:
        _remove(redeemed.path)
        return False
    try:
        store = _store(vault_root)
        with FileLock(store / ".lock"):
            if float(record["expires"]) <= _now():
                raise OSError("hold expired")
            payload = store / f"{redeemed.key}.bin"
            os.rename(redeemed.path, payload)
            if redeemed.batch:
                private_state.sync_directory(store)
                return True
            try:
                _write_record(store, redeemed.key, record)
            except BaseException:
                _remove(payload)
                raise
    except (OSError, ValueError, KeyError, TypeError):
        _remove(redeemed.path)
        return False
    return True


def restore_batch(vault_root: Path, batch_parts: Iterable[str]) -> None:
    """Put the holds of these files of a dead batch back, so that their session can send them again.

    A hold's record stayed while its batch had it, so the lane, binding and expiry are unchanged. An expired hold has
    no record any more, and its bytes go with the next clean-up.
    """
    store = _store(vault_root)
    with FileLock(store / ".lock"):
        for part in batch_parts:
            for claimed in store.glob(_batch_path(store, "*", part).name):
                key = claimed.name.partition(".")[0]
                if (store / f"{key}.json").is_file():
                    os.rename(claimed, store / f"{key}.bin")
        private_state.sync_directory(store)


def spend_batch(redeemed: Redeemed) -> None:
    """Spend the hold of a stored file of a batch. A retry answers such a file from the store (`of_batch`)."""
    store = redeemed.path.parent
    with FileLock(store / ".lock"):
        if redeemed.path.exists():
            _remove(store / f"{redeemed.key}.json", redeemed.path)
            private_state.sync_directory(store)
