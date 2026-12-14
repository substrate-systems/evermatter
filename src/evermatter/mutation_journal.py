"""`logs/mutations.jsonl` — one record per mutation attempt.

Written at the terminal/interrupted/replayed seam in `writer_lease.invoke()`,
and for a refusal that reaches a caller without passing it
(`writer_lease.record_caller_refusal`). Best-effort: a journal write failure
must never break a mutation — it is swallowed and counted in
`evermatter_log_write_errors_total` instead.

`targets` is content-classified: a hosted cell (`content_private_logging_enabled()`)
records only `target_count`, never the target identifiers themselves.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_JOURNAL_FILENAME = "mutations.jsonl"
_DEFAULT_MAX_MB = 64.0
_STAT_RESYNC_EVERY = 100
_size_cache: dict[str, int] = {}
_append_counts: dict[str, int] = {}


_CLAIMED_ATTR = "_exomem_refusal_claimed"


def _causes(error: BaseException):
    """`error` and the explicit causes it was re-raised from, each once."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__


def claim_refusal(error: BaseException) -> bool:
    """Claim the one row and count a refusal gets, once: `False` if it, or a cause, was claimed.

    A refusal passes several seams on its way to a caller (the dispatcher, the
    store queue, an upload session's commit). The first seam to claim it records
    it. The mark lives on the exception instance, never in `OpError.details`,
    which is the public payload.
    """
    if any(getattr(cause, _CLAIMED_ATTR, False) for cause in _causes(error)):
        return False
    try:
        setattr(error, _CLAIMED_ATTR, True)
    except Exception:  # noqa: BLE001 - an exception that refuses attributes is recorded again, not broken
        pass
    return True


# The code of the park an upload session's retry is repeating, while that retry runs.
_PARKED_CODE: ContextVar[str | None] = ContextVar("exomem_parked_refusal_code", default=None)


@contextmanager
def retrying_park(code: str | None) -> Iterator[None]:
    """Mark the refusals with this code, made while it runs, as repeats of a park already recorded."""
    token = _PARKED_CODE.set(code)
    try:
        yield
    finally:
        _PARKED_CODE.reset(token)


def repeats_parked_refusal(code: str | None) -> bool:
    """Whether a refusal with this code only repeats the park that a retry started from."""
    return code is not None and _PARKED_CODE.get() == code


def boundary_wait_ms(error: BaseException) -> float | None:
    """The boundary wait a `MUTATION_BUSY` carries on itself or on its cause.

    A `MUTATION_BUSY` that waited out contention first carries `waited_ms`, its caller's whole
    wait, in place of one attempt's `wait_ms`. Other errors' `waited_ms` (a namespace lock's
    wait) is not a boundary wait.
    """
    for cause in _causes(error):
        details = getattr(cause, "details", None)
        if not isinstance(details, dict):
            continue
        wait = details.get("wait_ms")
        if getattr(cause, "code", None) == "MUTATION_BUSY":
            wait = details.get("waited_ms", wait)
        if isinstance(wait, (int, float)) and not isinstance(wait, bool):
            return float(wait)
    return None


def journal_path() -> Path:
    from .logging_config import resolve_log_dir

    return resolve_log_dir() / _JOURNAL_FILENAME


def _max_bytes() -> int:
    raw = os.environ.get("EVERMATTER_JSONL_MAX_MB", "").strip()
    try:
        mb = float(raw) if raw else _DEFAULT_MAX_MB
    except ValueError:
        mb = _DEFAULT_MAX_MB
    return max(1, int(mb * 1024 * 1024))


def _rotate_if_needed(path: Path) -> None:
    key = str(path)
    count = _append_counts.get(key, 0) + 1
    _append_counts[key] = count
    if key not in _size_cache or count % _STAT_RESYNC_EVERY == 0:
        try:
            _size_cache[key] = path.stat().st_size
        except OSError:
            _size_cache[key] = 0
    if _size_cache[key] < _max_bytes():
        return
    try:
        os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass
    _size_cache[key] = 0


#: Characters kept of each holder label. The labels are fixed names (a lock operation, a store call site),
#: so the bound only cuts a label that something other than a name reached.
_HOLDER_LABEL_CHARS = 96


def _holder_label(value: object) -> str | None:
    return value[:_HOLDER_LABEL_CHARS] if isinstance(value, str) and value else None


def _holder_number(value: object, *, scale: float = 1.0) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return round(value * scale, 1)


def _holder_count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _holder_in(code: object, details: Mapping[str, Any]) -> tuple[dict[str, Any], bool] | None:
    """The holder that one refusal's details carry, and whether they name one; None for another refusal."""
    thread = details.get("store_thread")
    if isinstance(thread, Mapping):
        named = isinstance(thread.get("occupant"), Mapping)
        occupant = thread["occupant"] if named else {}
        holder = {
            "source": "store_thread",
            "holder_kind": _holder_label(occupant.get("execution")),
            "operation": _holder_label(occupant.get("site")),
            # The command that sent the turn: a closed registry name, which tells apart the saves that share a site.
            "command": _holder_label(occupant.get("command")),
            "held_ms": _holder_number(occupant.get("held_ms")),
            "queued_requests": _holder_count(thread.get("queued_requests")),
        }
        if wait := _holder_label(thread.get("wait")):
            holder["wait"] = wait
        return holder, named
    if code == "MUTATION_BUSY":
        named = isinstance(details.get("holder"), Mapping)
        lock = details["holder"] if named else {}
        holder = {
            "source": "mutation_lock",
            "holder_kind": _holder_label(lock.get("holder_kind")),
            "operation": _holder_label(lock.get("operation")),
            # An unverified holder is a placeholder for another process's hold: its age was never measured.
            "held_ms": (
                None if lock.get("verified") is False
                else _holder_number(lock.get("age_seconds"), scale=1000.0)
            ),
        }
        # A refusal that the lock's own state did not cause (a spent budget, a moved plan) names no holder, and
        # without its cause it would read as an idle lock.
        if cause := _holder_label(details.get("cause")):
            holder["cause"] = cause
        return holder, named
    return None


def refusal_holder(error: BaseException | None, public: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """What held the store when a busy refusal fired, as closed labels and numbers, or None for another refusal.

    The one reader of a busy refusal's holder: the journal row, the ledger row and the agent's diagnostics
    all take it from here. It walks the whole cause chain of `error`, then `public` (the refusal as the
    caller saw it), and prefers the first refusal that names a holder: a wrapper that kept none, such as the
    maintenance job's, passes on the store thread occupant that it was raised from.

    The store thread's occupant (`source: store_thread`: its kind of turn, call site and command, and the
    `wait` that ended) or the mutation lock's current holder (`source: mutation_lock`, with the busy `cause`
    when something other than the lock refused). `held_ms` is None when the age is unknown. `holder_kind` is
    None when nothing held it at the probe. Nothing here reads a stack frame, a path, a page title or an
    argument: the row is persisted, and its fields are the ones that a refusal's public details already carry.
    """
    sources = [
        (getattr(cause, "code", None), getattr(cause, "details", None))
        for cause in (_causes(error) if error is not None else ())
    ]
    if public is not None:
        sources.append((public.get("code"), public))
    first = None
    for code, details in sources:
        found = _holder_in(code, details) if isinstance(details, Mapping) else None
        if found is None:
            continue
        if found[1]:
            return found[0]
        first = first or found[0]
    return first


def record_mutation(
    *,
    request_id: str,
    tool: str,
    command: str,
    receipt_id: str | None,
    outcome: str,
    error_code: str | None,
    duration_ms: float | None,
    boundary_wait_ms: float | None = None,
    boundary_hold_ms: float | None = None,
    lease_role: str | None = None,
    fencing_token: int | None = None,
    replica_id: str | None = None,
    scope: str | None = None,
    targets: list[str] | None = None,
    refusal_holder: Mapping[str, Any] | None = None,
) -> None:
    """Append one mutation-journal record. Never raises, never blocks the
    mutation it describes on a slow or failing disk."""
    try:
        from .privacy_log import content_private_logging_enabled

        hosted = content_private_logging_enabled()
        path = journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_if_needed(path)
        target_list = list(targets or [])
        record: dict[str, Any] = {
            "ts_utc": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds"),
            "request_id": request_id,
            "tool": tool,
            "command": command,
            "receipt_id": receipt_id,
            "outcome": outcome,
            "error_code": error_code,
            "duration_ms": duration_ms,
            "boundary_wait_ms": boundary_wait_ms,
            "boundary_hold_ms": boundary_hold_ms,
            "lease_role": lease_role,
            "fencing_token": fencing_token,
            "replica_id": replica_id,
            "scope": scope,
            "target_count": len(target_list),
        }
        if refusal_holder:
            record["refusal_holder"] = dict(refusal_holder)
        if not hosted:
            record["targets"] = target_list
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(line)
        _size_cache[str(path)] = _size_cache.get(str(path), 0) + len(line.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - a journal write must never break a mutation
        try:
            from . import metrics

            metrics.inc_counter("evermatter_log_write_errors_total", {"where": "mutation_journal"})
        except Exception:  # noqa: BLE001
            pass
        log.debug("mutation_journal record failed: %s", exc)
