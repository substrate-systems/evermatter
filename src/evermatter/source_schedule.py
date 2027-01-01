"""Scheduled refreshes of connected sources (OpenSpec `connected-sources`, design D1 and D2).

A person turns a schedule on with `records.refresh_source` and `schedule: {every}`. This module keeps each schedule
in host-local state (`source_runs`), beside the connection's run state, and runs a worker that sends the same
`records.refresh_source` call a person sends, under the owner who turned the schedule on.

The worker ticks every minute and runs at most one refresh per tick. A due run waits a bounded time for a quiet
moment, then runs as background bulk work, so requests keep the writer. An overdue schedule runs once after a
restart, never once per missed slot.
"""

from __future__ import annotations

import contextvars
import dataclasses
import datetime as dt
import hashlib
import logging
import math
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import cloud_address, foreground_priority, source_runs
from .cli_ops import OpError

log = logging.getLogger(__name__)

SCHEDULE_INVALID = "CONNECTED_SOURCE_SCHEDULE_INVALID"
OWNER_CHANGED = "owner_changed"
#: Why a schedule on Cloud stopped until the person connects the account in Home again.
CONNECTION_ENDED, ACCOUNT_UNKNOWN = "connection_ended", "account_unknown"
DEFAULT_ENV = "EVERMATTER_SOURCE_SCHEDULE_DEFAULT_SECONDS"
DISABLE_ENV = "EVERMATTER_DISABLE_SOURCE_SCHEDULE"
DEFAULT_SECONDS = 3600
#: The shortest cadence a schedule takes: a refresh per quarter hour is far inside any documented rate limit.
LEAST_SECONDS = 15 * 60
#: The longest cadence; beyond a year a schedule is a typo, and the next run's time would leave the calendar.
MOST_SECONDS = 366 * 86_400
TICK_SECONDS = 60.0
#: The longest a due run waits for a moment with no request in flight before it runs anyway.
QUIET_WAIT_SECONDS = 600.0
#: Consecutive failed runs double the wait up to this many cadences.
MAX_BACKOFF_CADENCES = 6
KIND = "schedule"
#: On Cloud, the wait after a run that ended for its own time limit with pages saved, so more pages wait.
CONTINUE_SECONDS = 60
#: On Cloud, the wait after a run that found the store or another refresh busy; the cadence there is hours long.
BUSY_SECONDS = 600

_DURATION = re.compile(r"(\d{1,7})([smhd])")  # nosemgrep: ep-word-search -- the format of a duration, closed units
#: The duration units of `every`, a closed format of this call, not a vocabulary.
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86_400}  # nosemgrep: ep-word-dict -- closed duration units


class _Off:
    """`schedule: off`."""


OFF = _Off()


def disabled() -> bool:
    """True when the operator stopped scheduled refreshes; saved schedules stay and run again once it is unset."""
    return bool(os.environ.get(DISABLE_ENV))


def default_seconds() -> int:
    """The service's default cadence, from its setting, held to the least and the most a schedule takes."""
    try:
        value = int(float(os.environ.get(DEFAULT_ENV) or DEFAULT_SECONDS))
    except (ValueError, OverflowError):
        return DEFAULT_SECONDS
    return value if LEAST_SECONDS <= value <= MOST_SECONDS else DEFAULT_SECONDS


def cadences(row: Any) -> tuple[int, int]:
    """The default and the shortest cadence of a source here: the row's own on Cloud, else the service's."""
    from . import connected_sources

    if row is not None and row.cloud_cadence is not None and connected_sources.through_broker():
        return row.cloud_cadence.default, row.cloud_cadence.least
    return default_seconds(), LEAST_SECONDS


def _default_for(provider: str) -> int:
    from . import connected_sources

    return cadences(connected_sources.provider(provider, "source"))[0]


def spelled(seconds: int) -> str:
    """A cadence in the largest whole unit: `1h`, `90m`, `2d`."""
    for unit, size in sorted(_UNIT_SECONDS.items(), key=lambda entry: -entry[1]):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _invalid(detail: str, least_seconds: int) -> OpError:
    least = spelled(least_seconds)
    example = "1h" if least_seconds <= 3600 else least
    return OpError(SCHEDULE_INVALID, f"schedule is {{every: <duration>}} or off; {detail}",
                   f"Send schedule as {{\"every\": \"{example}\"}}, at least {least} and at most "
                   f"{spelled(MOST_SECONDS)}, a number with s, m, h or d; or send schedule: \"off\".",
                   details={"committed": False, "least": least, "most": spelled(MOST_SECONDS)})


def parse(raw: Any, row: Any = None) -> int | _Off:
    """The cadence in seconds that `raw` asks for of the source `row`, or OFF; refused with SCHEDULE_INVALID before
    anything runs."""
    default, least = cadences(row)
    if raw == "off":
        return OFF
    if not isinstance(raw, Mapping) or any(name != "every" for name in raw):
        raise _invalid("it takes only every", least)
    every = raw.get("every")
    if every is None:
        return default
    match = _DURATION.fullmatch(every) if isinstance(every, str) else None
    if match is None:
        raise _invalid("every is a number and a unit, such as 1h", least)
    seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    if seconds < least:
        raise _invalid(f"the least cadence is {spelled(least)}", least)
    if seconds > MOST_SECONDS:
        raise _invalid(f"the most cadence is {spelled(MOST_SECONDS)}", least)
    return seconds


def owner_digest() -> str:
    """A digest of the owner identity this service binds: the remote owner binding's subject, or that none is armed.

    Never shown: status, coverage and diagnostics carry the schedule's state, not this digest.
    """
    from .governance.principal import remote_owner_binding

    binding = remote_owner_binding()
    subject = "no-binding" if binding is None else f"{binding.provider}:{binding.user_id}"
    return hashlib.sha256(f"evermatter-source-schedule-owner\0{subject}".encode()).hexdigest()


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Turning a schedule on and off ----------------------------------------------------------------------------------


def turn_on(vault_root: Path, provider: str, every: int, principal: Mapping[str, Any],
            surface: Mapping[str, Any] | None, connection: str | None = None) -> dict[str, Any]:
    """Save the schedule under the owner who sent it: the first run is one cadence after the refresh that turned it on.

    On Cloud `connection` is the identifier of the person's connection, which each run sends. No refresh precedes that
    schedule, so its first run is due now. The identifier stays in this host-local record: no reply or export has it.
    """
    record = {
        "version": source_runs.STATE_VERSION, "state": "on", "reason": None, "every_seconds": every,
        "principal": dict(principal), "surface": dict(surface) if surface is not None else None,
        "owner": owner_digest(), "next_due": time.time() + (every if connection is None else 0), "failures": 0, "running": None,
        "turned_on_at": source_runs.now(), **({"connection": connection} if connection is not None else {}),
    }

    def replace(saved: dict[str, Any]) -> None:
        saved.clear()
        saved.update(record)

    # Under the run-state lock: a worker's `_change` reads, edits and writes the record, and would write back the
    # schedule this call replaces.
    source_runs.update(Path(vault_root), provider, KIND, replace)
    return status(vault_root, provider)


def renew(vault_root: Path, provider: str, connection: str) -> None:
    """Take a live connection into a saved schedule, and start a schedule again that stopped for the older one.

    The identifier can be the same: a connection that ran out is live again once the person extends it in Home.
    """

    def change(record: dict[str, Any]) -> bool | None:
        same = record.get("connection") == connection
        stopped = record.get("state") == "paused" and (
            record.get("reason") == CONNECTION_ENDED or (record.get("reason") == ACCOUNT_UNKNOWN and not same))
        if record.get("state") is None or (same and not stopped):
            return False
        record["connection"] = connection
        if stopped:
            record.update(state="on", reason=None, failures=0, next_due=time.time())
        return None

    source_runs.update(Path(vault_root), provider, KIND, change)


def turn_off(vault_root: Path, provider: str) -> None:
    source_runs.remove(Path(vault_root), provider, KIND)


def status(vault_root: Path, provider: str) -> dict[str, Any]:
    """The schedule's state for a reply or coverage: on with its cadence and next run, paused with why, or off."""
    record = source_runs.read(Path(vault_root), provider, KIND)
    if record is None:
        return {"state": "off"}
    if record.get("state") == "paused":
        reason = record.get("reason") or "unknown"
        return {"state": "paused", "reason": reason,
                **({"connect_at": cloud_address.HOME_URL} if reason in (CONNECTION_ENDED, ACCOUNT_UNKNOWN) else {})}
    every = int(record.get("every_seconds") or default_seconds())
    shown: dict[str, Any] = {"state": "on", "every": spelled(every), "every_seconds": every}
    if disabled():
        shown.update(next_run="unknown", held="scheduled refreshes are turned off on this service")
    else:
        due, now = record.get("next_due"), time.time()
        if not isinstance(due, (int, float)):
            shown["next_run"] = "unknown"
        # A running mark a whole cadence old is a run that died with its process, not one under way.
        elif ((record.get("running") is None or now - float(due) > every)
              and now - float(due) > TICK_SECONDS + QUIET_WAIT_SECONDS):
            # No worker took the run: the schedule names when it fell due instead of claiming one runs now.
            shown.update(next_run=_iso(float(due)), overdue=True)
        else:
            shown["next_run"] = _iso(max(float(due), now))
    return shown


def is_moving(vault_root: Path, provider: str) -> bool:
    """Whether a scheduled run is due or under way. `status` then gives the time of its own call as the next run."""
    record = source_runs.read(Path(vault_root), provider, KIND) or {}
    due = record.get("next_due")
    return (record.get("state") == "on" and not disabled()
            and (record.get("running") is not None or isinstance(due, (int, float)) and due <= time.time()))


def running_here(vault_root: Path) -> bool:
    """Whether this process runs the vault's schedule worker; only the serving HTTP runtime starts one."""
    with _WORKERS_LOCK:
        worker = _WORKERS.get(Path(vault_root).resolve())
    return worker is not None and worker.thread is not None and worker.thread.is_alive()


def cadence_seconds(vault_root: Path, provider: str) -> int:
    """The cadence that staleness is measured against: the schedule's, else the service default."""
    record = source_runs.read(Path(vault_root), provider, KIND) or {}
    every = record.get("every_seconds")
    return int(every) if isinstance(every, int) and every > 0 else _default_for(provider)


# --- Running ---------------------------------------------------------------------------------------------------------


def _due(vault_root: Path, now: float) -> list[dict[str, Any]]:
    found = [record for record in source_runs.records(vault_root, KIND)
             if record.get("state") == "on" and isinstance(record.get("next_due"), (int, float))
             and record["next_due"] <= now]
    return sorted(found, key=lambda record: record["next_due"])


#: The connection that the run in this context fetches for, "" for a schedule that holds none; unset outside a run.
_RUN_CONNECTION: contextvars.ContextVar[str | None] = contextvars.ContextVar("source_schedule_connection", default=None)


def run_connection() -> str | None:
    """Inside a scheduled run, the identifier of its schedule's connection or ""; None in every other call."""
    return _RUN_CONNECTION.get()


def _change(vault_root: Path, seen: Mapping[str, Any], **values: Any) -> None:
    """Write `values` into the schedule that this worker read as `seen`."""

    def change(record: dict[str, Any]) -> bool | None:
        if record.get("state") is None:
            return False  # turned off meanwhile: nothing to update
        if record.get("connection") != seen.get("connection"):
            return False  # connected again meanwhile: what came of the older connection says nothing about this one
        record.update(values)
        return None

    source_runs.update(vault_root, seen["provider"], KIND, change)


def _quiet(stop: threading.Event | None) -> None:
    """Wait for a moment with no request in flight, at most QUIET_WAIT_SECONDS."""
    deadline = time.monotonic() + QUIET_WAIT_SECONDS
    while foreground_priority.in_flight() > 0 and time.monotonic() < deadline:
        if stop is not None and stop.wait(min(1.0, max(0.0, deadline - time.monotonic()))):
            return
        if stop is None:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _dispatch(vault_root: Path, record: Mapping[str, Any], due: float,
              stop: threading.Event | None) -> Any:
    """Send `records.refresh_source` for the schedule's provider, as the owner who turned it on."""
    from . import schema as schema_module
    from . import write_intake, writer_lease

    command = write_intake.command_named("record_memory")
    # Restoring the origin session and client binding brings back the sign-out failure: the run's import pauses once the enabling client signs out.
    principal = dataclasses.replace(write_intake.restore_principal(record["principal"]),
                                    origin_session=None, client_binding=None)
    descriptor = write_intake.restore_surface(record.get("surface"), command.name)
    injected: tuple[Any, ...] = (
        (vault_root, schema_module.load_source_schema(vault_root)) if command.needs_schema else (vault_root,))
    provider = record["provider"]
    # Bulk work off the request path: each request keeps the writer, and the boundary wait is no interactive writer's.
    # The bulk scope also gives the duplicate sweep its full budget; a refresh someone waits on marks only briefly.
    token = _RUN_CONNECTION.set(record.get("connection") or "")
    try:
        with (foreground_priority.background_job(), foreground_priority.bulk(stop=stop),
              writer_lease.as_background_work()):
            return write_intake.invoke_in_background(
                principal, descriptor, command, *injected,
                # The due time names the run, so a run sent again after a restart is the same request.
                idempotency_key=f"source-schedule:{provider}:{int(due)}",
                idempotency_principal_scope=principal.audience_id,
                action="refresh_source", connection={"provider": provider})
    finally:
        _RUN_CONNECTION.reset(token)


def _refused_code(error: BaseException | None) -> str | None:
    """The code that decides the next run: a check that refused the reply of a finished run names its own inside."""
    return (getattr(error, "details", None) or {}).get("post_leaf_refusal") or getattr(error, "code", None)


def _next_on_cloud(record: Mapping[str, Any], started: float, reply: Any,
                   error: BaseException | None) -> dict[str, Any] | None:
    """`_next` for the outcomes that only a source behind the platform's broker has, or None for every other one.

    The cadence there is hours long, so a run that was held back or cut short goes on after the wait it was given, not a
    cadence later, and nothing that the person or the platform must change first counts as a failure.
    """
    from . import source_refresh, write_intake

    failures = int(record.get("failures") or 0)
    code = _refused_code(error)
    if code in source_refresh.STOPS_SCHEDULE:
        return {"state": "paused", "reason": source_refresh.STOPS_SCHEDULE[code], "failures": 0}
    if code in source_refresh.WAITS_FOR_CHANGE:
        return {"next_due": started + int(record.get("every_seconds") or DEFAULT_SECONDS), "failures": failures}
    if code in write_intake.ACCEPTED_REFUSALS:
        return {"next_due": time.time() + BUSY_SECONDS, "failures": failures}
    if not isinstance(reply, Mapping):
        return None
    if source_refresh.busy(reply):
        return {"next_due": time.time() + BUSY_SECONDS, "failures": failures}
    diagnostics = reply.get("diagnostics") if isinstance(reply.get("diagnostics"), Mapping) else {}
    succeeded = reply.get("outcome") in source_refresh.SUCCEEDED
    failures = 0 if succeeded else failures
    if reply.get("outcome") == source_refresh.IMPORT_FAILED:
        return None  # a failure, however much the run fetched and whatever ended its fetch
    if diagnostics.get("stopped") == source_refresh.HELD:
        return {"next_due": time.time() + int(reply["retry_after_seconds"]), "failures": failures}
    if succeeded and diagnostics.get("stopped") in (source_refresh.ENDED, "time", "cap") and diagnostics.get("pages"):
        return {"next_due": time.time() + CONTINUE_SECONDS, "failures": failures}
    return None


def _next(record: Mapping[str, Any], started: float, reply: Any, error: BaseException | None) -> dict[str, Any]:
    """When the schedule runs next, and its failure count, from what the run answered."""
    from . import connected_sources, source_refresh, write_intake

    every = int(record.get("every_seconds") or default_seconds())
    failures = int(record.get("failures") or 0)
    step = every
    if connected_sources.through_broker():
        if (settled := _next_on_cloud(record, started, reply, error)) is not None:
            return settled
        # A cadence of hours doubled after one failure would leave the person without new items for most of a day.
        step = min(every, cadences(connected_sources.provider(record["provider"], "source"))[1])
    if error is not None:
        code = _refused_code(error)
        if code in write_intake.ACCEPTED_REFUSALS:
            return {"next_due": started + every, "failures": failures}  # a busy store is no failure
        failures += 1
        return {"next_due": started + min(step * 2 ** failures, MAX_BACKOFF_CADENCES * every), "failures": failures}
    outcome = reply.get("outcome") if isinstance(reply, Mapping) else None
    wait = reply.get("retry_after_seconds") if isinstance(reply, Mapping) else None
    asked = wait if isinstance(wait, (int, float)) and math.isfinite(wait) and wait > 0 else 0
    if outcome in source_refresh.SUCCEEDED:
        return {"next_due": started + max(every, asked), "failures": 0}
    if outcome == source_refresh.RETRY_LATER and source_refresh.busy(reply):
        return {"next_due": started + every, "failures": failures}
    if outcome == source_refresh.RETRY_LATER and source_refresh.provider_waits(reply):
        # The provider asked to wait: no sooner than that, and no failure.
        return {"next_due": started + max(every, asked), "failures": failures}
    failures += 1
    backoff = min(step * 2 ** failures, MAX_BACKOFF_CADENCES * every)
    return {"next_due": started + max(backoff, asked), "failures": failures}


def tick(vault_root: Path, *, stop: threading.Event | None = None) -> str | None:
    """Run the most overdue schedule of this vault, if one is due; return its provider, or None when none ran."""
    from . import connected_sources, serving_vault

    vault_root = Path(vault_root)
    if disabled() or serving_vault.read_only(vault_root):
        return None
    now = time.time()
    for record in _due(vault_root, now):
        provider = record["provider"]
        every = int(record.get("every_seconds") or default_seconds())
        row = connected_sources.provider(provider, "source")
        if row is None or not connected_sources.on_here(row):
            # Off on this deployment: nothing runs, and the schedule looks again a cadence later.
            _change(vault_root, record, next_due=now + every)
            continue
        if record.get("owner") != owner_digest():
            # Another owner identity is bound now: no run, until the owner sends the schedule again.
            _change(vault_root, record, state="paused", reason=OWNER_CHANGED, running=None)
            continue
        if not isinstance(record.get("principal"), Mapping):
            _change(vault_root, record, state="paused", reason="unknown", running=None)
            continue
        _quiet(stop)
        if stop is not None and stop.is_set():
            return None
        due = float(record["next_due"])
        _change(vault_root, record, running=due)
        started = time.time()
        reply, error = None, None
        try:
            reply = _dispatch(vault_root, record, due, stop)
        except foreground_priority.BulkCancelled:
            raise
        except Exception as caught:  # noqa: BLE001 - each outcome of a run is recorded and the schedule continues
            error = caught
            if not isinstance(caught, OpError):
                log.warning("scheduled refresh of %s failed; the schedule backs off", provider, exc_info=True)
        _change(vault_root, record, running=None, last_run_at=source_runs.now(), **_next(record, started, reply, error))
        return provider
    return None


class _Worker:
    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        self.stop_event = foreground_priority.StopEvent()
        self.thread: threading.Thread | None = None

    def loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                tick(self.vault_root, stop=self.stop_event)
            except foreground_priority.BulkCancelled:
                return
            except Exception:  # noqa: BLE001 - a failed tick must not end the schedule
                log.warning("source schedule tick failed; it runs again at the next tick", exc_info=True)
            self.stop_event.wait(TICK_SECONDS)


_WORKERS: dict[Path, _Worker] = {}  # nosemgrep: ep-word-dict -- one worker per vault, keyed by the vault path.
_WORKERS_LOCK = threading.Lock()


def start(vault_root: Path) -> threading.Thread | None:
    """Start this vault's schedule worker; None when the operator turned scheduled refreshes off."""
    from .governance.principal import owner_local_thread

    if disabled():
        log.info("scheduled source refreshes disabled by %s", DISABLE_ENV)
        return None
    key = Path(vault_root).resolve()
    with _WORKERS_LOCK:
        worker = _WORKERS.get(key)
        if worker is not None and worker.thread is not None and worker.thread.is_alive():
            return worker.thread
        worker = _WORKERS[key] = _Worker(key)
        worker.thread = threading.Thread(target=owner_local_thread(worker.loop), name="exomem-source-schedule",
                                         daemon=True)
        worker.thread.start()
        return worker.thread


def stop(vault_root: Path, *, timeout: float = 10.0) -> None:
    """Stop this vault's worker; a run in flight stops at its next yield and runs again after the restart."""
    with _WORKERS_LOCK:
        worker = _WORKERS.pop(Path(vault_root).resolve(), None)
    if worker is None:
        return
    worker.stop_event.set()
    if worker.thread is not None and worker.thread is not threading.current_thread():
        worker.thread.join(timeout=timeout)
