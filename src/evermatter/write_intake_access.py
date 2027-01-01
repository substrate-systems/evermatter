"""Receipt ownership and bounded lookups for the durable write intake."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import anyio

from . import auth_sessions, cloud_cell, request_budget
from .governance.principal import LOCAL_INGRESS_ISSUER_FAMILY, OWNER_AUDIENCE, RequestPrincipal
from .log_events import log_event
from .mutation_terminal import COMMITTED_FAILURE_CODE

_log = logging.getLogger(__name__)

# These paths belong to the intake's stored principal record, not user vocabulary.
_BINDING_FIELDS = (
    "audience_id", "issuer_family", "client_binding.issuer", "client_binding.client_id",
    "origin_session.generation", "origin_session.audience",
)
_SIGNED_FIELDS = (*_BINDING_FIELDS, "origin_session.session_id")
_LEGACY_SCOPE = ""
_INVALID_SCOPE = "invalid"
_FAMILY_PREFIX = "family:"
Scopes = tuple[str, ...] | None
_BACKFILL_ROWS = 256
# Most origins only have one receipt. Check a short arrival suffix before seeking by expiry.
_RECENT_RETRY_ROWS = 16
# An expiry range can still contain many older live duplicates. Keep its proof bounded.
_RETRY_EXPIRY_ROWS = 256
UNKNOWN_EFFECT = "MUTATION_OUTCOME_UNKNOWN"
# Private terminal code recorded only after the requested batch confirms its commit.
CONFIRMED_CLEANUP = "BATCH_CLEANUP_COMMIT_CONFIRMED"
RETRY_ORIGIN_INDEX = "intake_retry_origin"
RETRY_DEADLINE_INDEX = "intake_retry_deadline"
_SCOPED_EXPIRY_INDEX = "intake_receipt_origin_expiry"
_UNRESOLVED_ORIGIN_INDEX = "intake_unresolved_receipt_origin"
_UNRESOLVED_ORIGIN_PREDICATE = "origin IS NOT NULL AND expires_at = 1e999"
# Use a small pool for authoritative checks, separate from the service's request workers.
_ISSUER_RELEASE_SECONDS = 0.25
# A check can first wait this long for an earlier check from the same login or client.
_ISSUER_SLOT_WAIT_SECONDS = 0.25
# A save's login check gets longer for each step: the save waits on the store anyway, and a busy host
# made the status-read allowance refuse valid logins' saves. One issuer check of an exact receipt read gets
# this long too: a busy host must not leave a sender unable to read the receipt of a save that it made. So does each
# check of a list read, the one route to the name of an older failed save, and the final check of a
# committed save's reply. A read of the counts alone and every other check keep
# `_ISSUER_RELEASE_SECONDS`.
_ISSUER_ADMISSION_SECONDS = 2.0
_ISSUER_RELEASE_CAPACITY = 4
_ISSUER_RELEASE_CLIENT_CAPACITY = 2
_ISSUER_ADMISSION_CAPACITY = 2
# The checks of a reply's save notice have a pool of their own, so an exact receipt lookup that holds its slot for a
# full lookup round cannot starve them and make a named failure fall back to the count. The pool has the release pool's
# shape: two checks for one client, so a client's reads in flight together keep their names, and four in all, so
# one client cannot hold it.
_ISSUER_NOTICE_CAPACITY = 4
_ISSUER_RELEASE_CONDITION = threading.Condition()
_ACTIVE_RELEASE_LOGINS: dict[tuple[tuple[str, ...], bool], _IssuerReleaseSlot] = {}
_ACTIVE_ADMISSION_LOGINS: dict[tuple[tuple[str, ...], bool], _IssuerReleaseSlot] = {}
_ACTIVE_NOTICE_LOGINS: dict[tuple[tuple[str, ...], bool], _IssuerReleaseSlot] = {}
_REFERENCE_TASKS: set[asyncio.Task[Any]] = set()
# One exact lookup runs this many issuer checks: before its store read, after it, and the transport's final check.
_EXACT_LOOKUP_ISSUER_CHECKS = 3
# The rest of one exact lookup: two snapshots, the reply and the host check.
_EXACT_LOOKUP_WORK_SECONDS = 0.2
# Every round of an exact lookup lasts this long for every reference: each issuer check at `_ISSUER_ADMISSION_SECONDS`,
# plus the lookup's work. A slower round ends unverified, and the next round starts the lookup again.
_REFERENCE_RESPONSE_SECONDS = _EXACT_LOOKUP_ISSUER_CHECKS * _ISSUER_ADMISSION_SECONDS + _EXACT_LOOKUP_WORK_SECONDS
# A lookup repeats its rounds for this long at most, and never past the request budget less its delivery reserve.
_REFERENCE_REPEAT_SECONDS = 20.0
_REFERENCE_SLOT_POLL_SECONDS = 0.01


class _IssuerReleaseSlot:
    """Limit each login to one check for each kind of issuer work."""

    def __init__(self, login: tuple[str, ...], *, admission: bool = False, exact: bool = False,
                 notice: bool = False) -> None:
        self.login = login
        self.key = (login, exact)
        self.admission = admission
        self.exact = exact
        self.notice = notice
        # Admission and notice checks each draw on a small pool of their own.
        self.active = (_ACTIVE_ADMISSION_LOGINS if admission
                       else _ACTIVE_NOTICE_LOGINS if notice else _ACTIVE_RELEASE_LOGINS)
        self.capacity = (_ISSUER_ADMISSION_CAPACITY if admission
                         else _ISSUER_NOTICE_CAPACITY if notice else _ISSUER_RELEASE_CAPACITY)
        self.client_capacity = 1 if admission else _ISSUER_RELEASE_CLIENT_CAPACITY

    def acquire(self, *, timeout: float) -> bool:
        def available():
            client_slots = [slot for slot in self.active.values() if slot.login[:2] == self.login[:2]]
            if (self.key in self.active or len(self.active) >= self.capacity
                    or len(client_slots) >= self.client_capacity):
                return False
            # Keep one slot free from non-exact work at both limits.
            return (self.exact or self.admission or self.notice
                    or (sum(not slot.exact for slot in self.active.values()) < self.capacity - 1
                        and sum(not slot.exact for slot in client_slots) < self.client_capacity - 1))

        with _ISSUER_RELEASE_CONDITION:
            if not _ISSUER_RELEASE_CONDITION.wait_for(available, timeout=max(0, timeout)):
                return False
            self.active[self.key] = self
            return True

    def release(self) -> None:
        with _ISSUER_RELEASE_CONDITION:
            del self.active[self.key]
            _ISSUER_RELEASE_CONDITION.notify_all()


class _ReferenceIssuerReservation:
    """Keep exact lookup and issuer work under one slot through release or refusal.

    `patient` gives each of its checks `_ISSUER_ADMISSION_SECONDS`.
    """

    def __init__(self, slot: _IssuerReleaseSlot, *, patient: bool = False) -> None:
        self.slot = slot
        self.patient = patient or slot.exact
        self._lock = threading.Lock()
        self._checking = self._closed = False

    def acquire(self, *, timeout: float) -> bool:
        if timeout != 0:
            raise ValueError("an issuer check never waits for an exact lookup")
        with self._lock:
            if self._checking or self._closed:
                return False
            self._checking = True
            return True

    def release(self) -> None:
        with self._lock:
            self._checking = False
            if self._closed:
                self.slot.release()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if not self._checking:
                self.slot.release()


_REFERENCE_ISSUER: contextvars.ContextVar[_ReferenceIssuerReservation | None] = contextvars.ContextVar(
    "exomem_reference_issuer", default=None,
)


def _path_value(record: Mapping[str, Any], path: str) -> Any:
    value: Any = record
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


def _scope_key(record: Mapping[str, Any], login: str | None) -> str:
    return json.dumps([*(_path_value(record, field) for field in _BINDING_FIELDS), login],
                      ensure_ascii=False, separators=(",", ":"))


def recorded_scope(record: Mapping[str, Any]) -> str:
    """The scope of a stored receipt, including rows from before the scope index."""
    if record.get("audience_id") != OWNER_AUDIENCE or not isinstance(record.get("surface"), str) or not record["surface"]:
        return _INVALID_SCOPE
    if "client_binding" not in record or "origin_session" not in record:
        return _INVALID_SCOPE
    if record.get("client_binding") is None and record.get("origin_session") is None:
        return _LEGACY_SCOPE
    family = record.get("receipt_family")
    if (any(not isinstance(value := _path_value(record, path), str) or not value for path in _SIGNED_FIELDS)
            or family is not None and (not isinstance(family, str) or not family)):
        return _INVALID_SCOPE
    login = _FAMILY_PREFIX + family if isinstance(family, str) else _path_value(record, "origin_session.session_id")
    return _scope_key(record, login)


def scopes(record: Mapping[str, Any]) -> tuple[str, ...]:
    """Seek the current login and the earlier format's current access identifier."""
    stable = recorded_scope(record)
    if stable == _INVALID_SCOPE:
        return ()
    if record.get("receipt_family") is None:
        return (stable,)
    return stable, _scope_key(record, _path_value(record, "origin_session.session_id"))


def _release_login(principal: RequestPrincipal) -> tuple[str, ...] | None:
    client, origin = principal.client_binding, principal.origin_session
    if client is None or origin is None:
        return None
    family = auth_sessions.current_receipt_family(principal)
    login = (("family", family) if family is not None else ("access", origin.session_id, origin.generation))
    return client.issuer, client.client_id, *login


class StatusUnavailable(Exception):
    """The service could not check the login or the store in time, so the outcome is unknown."""


def save_release_deadline() -> float:
    """When the final login checks of a committed save's reply must have ended, all together.

    The time is one check's: `_ISSUER_ADMISSION_SECONDS` for its slot and the same for its work.
    """
    return time.monotonic() + 2 * _ISSUER_ADMISSION_SECONDS


def release_state(principal: RequestPrincipal, *, exact: bool = False, notice: bool = False,
                  save_deadline: float | None = None) -> auth_sessions.OriginLogin:
    """Recheck a signed login without accepting stale personal connector evidence.

    `notice` draws the check from the pool of a reply's save notice, which no exact receipt lookup holds.
    `save_deadline` (`save_release_deadline`) gives the check and its wait for a slot
    `_ISSUER_ADMISSION_SECONDS` each, but never past that moment.
    """
    return _issuer_state(principal, admission=False, exact=exact, notice=notice,
                         save_deadline=save_deadline)


def can_release(principal: RequestPrincipal, *, exact: bool = False) -> bool:
    return release_state(principal, exact=exact) is auth_sessions.OriginLogin.VALID


def admission_authority(principal: RequestPrincipal) -> auth_sessions.OriginLogin:
    return _issuer_state(principal, admission=True)


def _issuer_state(principal: RequestPrincipal, *, admission: bool, exact: bool = False,
                  notice: bool = False,
                  save_deadline: float | None = None) -> auth_sessions.OriginLogin:
    if cloud_cell.is_cloud_issuer_family(principal.issuer_family):
        # The cell relies on the gateway's request proof. Personal issuer checks cannot verify it.
        return auth_sessions.OriginLogin.VALID
    login = _release_login(principal)
    if login is None:
        return (auth_sessions.OriginLogin.VALID if principal.client_binding is None and principal.origin_session is None
                else auth_sessions.OriginLogin.NOT_VALID)
    reservation = None if admission else _REFERENCE_ISSUER.get()
    if reservation is not None and reservation.slot.login != login:
        return auth_sessions.OriginLogin.NOT_VALID
    slot = (reservation if reservation is not None
            else _IssuerReleaseSlot(login, admission=admission, exact=exact, notice=notice))
    # A save's check waits as long for its slot as the check may take.
    save = admission or save_deadline is not None
    # A read that names saves, exact or a list, gets `_ISSUER_ADMISSION_SECONDS` for each of its checks.
    named_read = exact or reservation is not None and reservation.patient
    check = _ISSUER_ADMISSION_SECONDS if save or named_read else _ISSUER_RELEASE_SECONDS
    # A reservation already belongs to this request, so only a check without one waits for a slot.
    wait = (0.0 if reservation is not None
            else _ISSUER_ADMISSION_SECONDS if save else _ISSUER_SLOT_WAIT_SECONDS)
    seconds = wait + check
    if (budget := request_budget.current()) is not None:
        seconds = min(seconds, budget.remaining())
    started = time.monotonic()
    if save_deadline is not None:
        seconds = min(seconds, save_deadline - started)
    deadline = started + seconds
    unavailable_at = "issuer"
    try:
        state = request_budget.bounded_blocking_call(
            lambda: auth_sessions.origin_login_state_sync(principal, require_owner=True),
            remaining=lambda: deadline - time.monotonic(), slots=slot, wait_for_slot=wait > 0, slot_seconds=wait,
        )
    except request_budget.BlockingCallTimeout as error:
        state = auth_sessions.OriginLogin.UNREADABLE
        unavailable_at = error.phase
    except TimeoutError:
        state = auth_sessions.OriginLogin.UNREADABLE
    if state is auth_sessions.OriginLogin.UNREADABLE:
        from .command_surface import canonical_request_id, peek_request_id

        log_event(_log, logging.INFO, "receipt_issuer_unavailable", fields={
            "request_id": canonical_request_id(peek_request_id()),
            "admission": admission,
            "notice": notice,
            "exact": exact or reservation is not None,
            "phase": unavailable_at,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        })
    return state


def reserve_receipt_reader(
    principal: RequestPrincipal, *, patient: bool = False,
) -> _ReferenceIssuerReservation | None:
    """Claim one slot for all proofs on an authenticated receipt read."""
    login = _release_login(principal)
    slot = _IssuerReleaseSlot(login) if login is not None else None
    seconds = _ISSUER_SLOT_WAIT_SECONDS
    if (budget := request_budget.current()) is not None:
        seconds = min(seconds, budget.remaining())
    if slot is None or not slot.acquire(timeout=seconds):
        return None
    return _ReferenceIssuerReservation(slot, patient=patient)


@contextmanager
def receipt_issuer_binding(reservation: _ReferenceIssuerReservation | None) -> Iterator[None]:
    token = _REFERENCE_ISSUER.set(reservation)
    try:
        yield
    finally:
        _REFERENCE_ISSUER.reset(token)


async def bounded_reference_response(
    principal: RequestPrincipal, prepare: Callable[[], Awaitable[Any]], *, entered: float | None = None,
) -> Any:
    """Release a prepared exact receipt, repeating the lookup while its login or store cannot be verified.

    Return None to refuse the receipt as missing. Raise `StatusUnavailable` when no round could verify the
    login and the store before the total ends: `_REFERENCE_REPEAT_SECONDS` from `entered`, or the request
    budget less its delivery reserve when that is shorter. Every round runs the whole lookup again and lasts
    the same time for every reference (`_REFERENCE_RESPONSE_SECONDS`, which fits each issuer check at its
    allowance), so a foreign, a missing and an unverifiable reference stay alike.
    """
    began = time.monotonic() if entered is None else entered
    budget_end = request_budget.budget_seconds() - request_budget.DELIVERY_RESERVE_SECONDS
    last_end = began + max(0.0, min(_REFERENCE_REPEAT_SECONDS, budget_end))
    round_entered = entered
    while True:
        try:
            # A round is as long as the request budget leaves room for, the same for every reference.
            return await _reference_round(
                principal, prepare, entered=round_entered, budget_left=began + max(0.0, budget_end) - time.monotonic(),
            )
        except StatusUnavailable as unchecked:
            if time.monotonic() + _REFERENCE_RESPONSE_SECONDS > last_end:
                if unchecked.__cause__ is not None:
                    # The class only: its message could carry a reference or a path.
                    _log.warning("exact receipt lookup could not verify, last error %s", type(unchecked.__cause__).__name__)
                raise
        round_entered = None


async def _reference_round(
    principal: RequestPrincipal, prepare: Callable[[], Awaitable[Any]], *, entered: float | None, budget_left: float,
) -> Any:
    """One round of an exact lookup: release its receipt, or hold every refusal to the same cutoff.

    The cutoff is `_REFERENCE_RESPONSE_SECONDS` from the round's start, shortened only when the request budget
    (`budget_left` seconds, less its delivery reserve) leaves less room; the budget never depends on the reference.

    `prepare` returns None for a typed refusal. Any error it raises, and a round that ends before it
    answers, leave the outcome unknown: the round raises `StatusUnavailable`, never a missing receipt.
    """
    from .governance.projection_timing import surface_refusal_floor

    loop = asyncio.get_running_loop()
    elapsed = 0.0 if entered is None else max(0.0, time.monotonic() - entered)
    deadline = loop.time() + min(_REFERENCE_RESPONSE_SECONDS - elapsed, max(0.0, budget_left))
    login = _release_login(principal)
    slot = _IssuerReleaseSlot(login, exact=True) if login is not None else None
    # A partially bound login can never release a receipt. Any other login can retry.
    acquired, unchecked = False, slot is not None
    failure: BaseException | None = None
    # An earlier lookup from the same login can hold the slot. Wait for it within this cutoff.
    while slot is not None and loop.time() < deadline:
        if acquired := slot.acquire(timeout=0):
            break
        await asyncio.sleep(min(_REFERENCE_SLOT_POLL_SECONDS, deadline - loop.time()))
    if acquired:
        reservation = _ReferenceIssuerReservation(slot)
        # The cutoff cancels a lookup that has not answered.
        scope = anyio.CancelScope(deadline=deadline)

        async def prepare_before_cutoff():
            binding = _REFERENCE_ISSUER.set(reservation)
            try:
                # Absorb the ordinary padding request. The common cutoff floors these replies.
                async with surface_refusal_floor(wait=False):
                    with scope:
                        return await prepare()
                return None
            finally:
                _REFERENCE_ISSUER.reset(binding)

        try:
            task = asyncio.create_task(prepare_before_cutoff())
            _REFERENCE_TASKS.add(task)
        except BaseException:
            slot.release()
            raise

        def finish(done: asyncio.Task) -> None:
            # A refusal holds capacity until both the cutoff and the worker's exit.
            _REFERENCE_TASKS.discard(done)
            if loop.time() >= deadline:
                reservation.close()
            else:
                loop.call_at(deadline, reservation.close)
            if not done.cancelled():
                # The transport observes the refusal without running logging sinks on this response path.
                done.exception()

        task.add_done_callback(finish)
        try:
            done, _ = await asyncio.wait({task}, timeout=max(0, deadline - loop.time()))
        except BaseException:
            scope.cancel()
            raise
        if done and not task.cancelled():
            failure = task.exception()
            if failure is None and (response := task.result()) is not None:
                reservation.close()
                return response
            # A lookup that the cutoff cancelled ends without an answer: unknown, not missing.
            unchecked = failure is not None or scope.cancelled_caught
        else:
            # No answer by the cutoff: the outcome is unknown, never a missing receipt.
            # Every reference kind reaches here the same way.
            scope.cancel()
            unchecked = True
    await asyncio.sleep(max(0, deadline - loop.time()))
    if unchecked:
        # StatusUnavailable from `prepare` is its own retryable answer, and it needs no log line.
        raise StatusUnavailable from (None if isinstance(failure, StatusUnavailable) else failure)
    return None


def needs_authoritative_release(principal: RequestPrincipal) -> bool:
    return principal.origin_session is not None and not cloud_cell.is_cloud_issuer_family(principal.issuer_family)


def complete_coverage(conn: sqlite3.Connection, allowed: Scopes) -> bool:
    """Whether the scope index lists every receipt that this login can check by reference.

    A refreshed login's receipts under an older access identifier stay outside the index. Seek only this
    client binding's legacy aliases that are unresolved or resolved to the current login.
    """
    if allowed is None or len(allowed) < 2:
        return True
    family, access = allowed
    first, after = _binding_range(access)
    return conn.execute(
        "SELECT 1 FROM intake_legacy_aliases WHERE access_scope >= ? AND access_scope < ? AND access_scope != ? "
        "AND (done = 0 OR family_scope = ?) LIMIT 1", (first, after, access, family),
    ).fetchone() is None


def older_failed_counts(conn: sqlite3.Connection, allowed: Scopes) -> tuple[dict[str, int], int]:
    """Failed saves under this client binding's older access identifiers: (by scope, those verified as this login; unresolved).

    The same aliases that make `complete_coverage` partial: an alias the issuer resolved to this login's
    family is this login's own, and an unresolved one may belong to this login or another.
    """
    if allowed is None or len(allowed) < 2:
        return {}, 0
    family, access = allowed
    first, after = _binding_range(access)
    own: dict[str, int] = {}
    unresolved = 0
    for scope, done, n in conn.execute(
        "SELECT alias.access_scope, alias.done, counts.n FROM intake_legacy_aliases AS alias "
        "JOIN intake_receipt_counts AS counts ON counts.scope = alias.access_scope AND counts.state = 'failed' "
        "WHERE alias.access_scope >= ? AND alias.access_scope < ? AND alias.access_scope != ? "
        "AND (alias.done = 0 OR alias.family_scope = ?)", (first, after, access, family),
    ):
        if done:
            own[scope] = own.get(scope, 0) + n
        else:
            unresolved += n
    return own, unresolved


def _binding_range(access: str) -> tuple[str, str]:
    """The key range that holds every access scope of this access scope's client binding."""
    return _prefix_range(json.loads(access)[:-1])


def _prefix_range(parts: list[Any]) -> tuple[str, str]:
    """The key range of every scope whose list starts with `parts`."""
    prefix = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    # Such a scope starts with the prefix list and a comma. "-" follows "," in byte order.
    return prefix[:-1] + ",", prefix[:-1] + "-"


#: The scope list's leading parts that name one client registration: the binding fields before the first
#: origin-session field (the audience, the issuer family, the client's issuer and its client id). Later parts are
#: the generation, the session audience and the login.
_REGISTRATION_PARTS = next(i for i, field in enumerate(_BINDING_FIELDS) if field.startswith("origin_session."))


def registration_range(scope: str) -> tuple[str, str] | None:
    """The key range of every scope of the client registration that `scope` belongs to.

    None for a scope that names no client, such as the local owner's.
    """
    try:
        parts = json.loads(scope)
    except ValueError:
        return None
    if not isinstance(parts, list) or len(parts) <= _REGISTRATION_PARTS:
        return None
    return _prefix_range(parts[:_REGISTRATION_PARTS])


def _binding_record(row: sqlite3.Row) -> Mapping[str, Any] | None:
    try:
        record = json.loads(row["principal"])
    except (KeyError, TypeError, ValueError):
        return None
    return record if isinstance(record, Mapping) else None


def row_matches(row: sqlite3.Row, allowed: Scopes, *, prior_login=None) -> bool:
    if allowed is None:
        return True
    record = _binding_record(row)
    return record is not None and (
        (scope := recorded_scope(record)) != _INVALID_SCOPE
        and (scope in allowed or (prior_login is not None and prior_login(record)))
    )


def in_range(row: sqlite3.Row | None, span: tuple[str, str] | None) -> bool:
    """Whether the stored receipt `row` belongs to a scope in the key range `span` (`registration_range`)."""
    if row is None or span is None:
        return False
    record = _binding_record(row)
    return record is not None and (scope := recorded_scope(record)) != _INVALID_SCOPE and span[0] <= scope < span[1]


def same_legacy_family(
    conn: sqlite3.Connection, current: Mapping[str, Any], stored: Mapping[str, Any],
) -> bool:
    """Compare an issuer-derived alias with the currently verified family."""
    scope = _legacy_scope(current, stored)
    if scope is None or not _scope_schema_exists(conn):
        return False
    proof = conn.execute("SELECT family_scope FROM intake_legacy_aliases WHERE access_scope = ? AND done = 1",
                         (scope,)).fetchone()
    return proof is not None and proof[0] == recorded_scope(current)


def _legacy_scope(current: Mapping[str, Any], stored: Mapping[str, Any]) -> str | None:
    if (not isinstance(current.get("receipt_family"), str) or stored.get("receipt_family") is not None
            or not isinstance(_path_value(stored, "origin_session.session_id"), str)
            or not all(_path_value(current, field) == _path_value(stored, field) for field in _BINDING_FIELDS)):
        return None
    return recorded_scope(stored)


def latest_scoped_retry_sequence(
    conn: sqlite3.Connection, current: Mapping[str, Any], origin: str, now: float,
) -> int | None:
    """Seek a live receipt under the current login or one of its verified older aliases."""
    if not indexed(conn):
        return None
    allowed = scopes(current)
    family = allowed[0] if len(allowed) == 2 else None
    newest = max((_live_retry_sequence(conn, origin, scope, now) for scope in allowed), default=0)
    if family is not None:
        newest = max(newest, _live_retry_sequence(conn, origin, family, now, alias=True))
        _check_newer_unresolved_aliases(conn, origin, now, newest, family)
    return newest or None


def _check_newer_unresolved_aliases(
    conn: sqlite3.Connection, origin: str, now: float, newest: int, family: str,
) -> None:
    """An unresolved newer login may supersede the newest verified receipt."""
    live = conn.execute(f"""
        WITH terminal AS MATERIALIZED (
            SELECT seq FROM intake_scoped_receipts INDEXED BY {_SCOPED_EXPIRY_INDEX}
            WHERE origin = ? AND expires_at > ? LIMIT ?
        ), candidates AS (
            SELECT seq FROM terminal UNION ALL
            SELECT seq FROM intake INDEXED BY intake_open_origin
            WHERE origin = ? AND state IN ('queued', 'applying')
        )
        SELECT candidates.seq, alias.access_scope, alias.family_scope
        FROM candidates JOIN intake_scoped_receipts AS receipt USING (seq)
        LEFT JOIN intake_legacy_aliases AS alias ON alias.access_scope = receipt.receipt_scope
            AND alias.done = 0 AND candidates.seq > ?
    """, (origin, now, _RETRY_EXPIRY_ROWS + 1, origin, newest)).fetchall()  # noqa: S608 - fixed schema and expiry expression
    fields = json.loads(family)[:-1]
    if len(live) > _RETRY_EXPIRY_ROWS or any(
        scope is not None and (mapped == family or (mapped is None and json.loads(scope)[:-1] == fields))
        for _, scope, mapped in live
    ):
        raise TimeoutError("an unresolved login may have a newer retained receipt")


def _live_retry_sequence(
    conn: sqlite3.Connection, origin: str, scope: str, now: float, *, alias: bool = False,
) -> int:
    column = "alias_scope" if alias else "receipt_scope"
    expiry_index = "intake_alias_retry_expiry" if alias else "intake_receipt_retry_scope"
    sequence_index = "intake_alias_retry_sequence" if alias else "intake_receipt_retry_sequence"
    condition = f"origin = ? AND {column} = ?"
    sequence = _recent_retry_sequence(conn, sequence_index, condition, (origin, scope), now)
    if sequence is not None:
        return sequence
    # A later receipt can expire first. Skip the expired range before finding the latest live one.
    return _bounded_expiry_sequence(conn, f"""
        SELECT seq FROM intake_scoped_receipts INDEXED BY {expiry_index}
        WHERE {condition} AND expires_at > ? LIMIT ?
    """, (origin, scope, now)) or 0  # noqa: S608 - closed local schema names and predicates


def failure_commit_status(refusal: Mapping[str, Any] | None) -> bool | None:
    """Read the commit disposition from an operation refusal or a batch terminal."""
    if refusal is None:
        return None
    if refusal.get("code") == COMMITTED_FAILURE_CODE:
        outcome = refusal.get("outcome")
        committed = outcome.get("committed") if isinstance(outcome, Mapping) else None
    else:
        committed = refusal.get("committed")
    return committed if isinstance(committed, bool) else None


def unresolved_effect_sql(row: str = "") -> str:
    """Read commit confirmation from receipt metadata before loading any stored details."""
    prefix = f"{row}." if row else ""
    return (f"({prefix}state = 'failed' AND ({prefix}error_code IS '{UNKNOWN_EFFECT}' OR "
            f"({prefix}commit_reached AND {prefix}error_code IS NOT '{CONFIRMED_CLEANUP}')))")


def queues_again_sql(row: str = "") -> str:
    """A failed save that gave up with no effect, which a matching resend queues again under its reference.

    A partly stored Source batch that gave up qualifies too: its receipt names each file that it stored, and
    the fresh attempt replays only the rest. Such a give-up keeps its retry binding until it is dismissed by an unbounded `origin_ttl`. The mark is
    receipt metadata, so the lookup reads no stored details, and `retry_deadline_sql` and the projection
    triggers that older stores already hold follow it unchanged.
    """
    prefix = f"{row}." if row else ""
    return f"({prefix}state = 'failed' AND NOT {prefix}commit_reached AND {prefix}origin_ttl = 1e999)"


def retry_deadline_sql(row: str = "") -> str:
    """Keep unresolved effects eligible; settled outcomes use the normal retry window."""
    prefix = f"{row}." if row else ""
    return (f"CASE WHEN {unresolved_effect_sql(row)} THEN 1e999 "
            f"ELSE {prefix}finished_at + {prefix}origin_ttl END")


def latest_retained_retry_sequence(conn: sqlite3.Connection, origin: str, now: float) -> int | None:
    """Seek the latest live terminal for an origin before applying caller scope."""
    if indexed(conn):
        sequence = _recent_retry_sequence(conn, "intake_receipt_origin_sequence", "origin = ?", (origin,), now)
        if sequence is not None:
            return sequence
        return _bounded_expiry_sequence(
            conn, f"SELECT seq FROM intake_scoped_receipts INDEXED BY {_SCOPED_EXPIRY_INDEX} "
            "WHERE origin = ? AND expires_at > ? LIMIT ?", (origin, now),  # noqa: S608 - fixed schema
        )
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = ?", (RETRY_ORIGIN_INDEX,)).fetchone() is None:
        raise TimeoutError("the retained receipt expiry index is still warming")
    # An older store can match an unresolved effect even after its ordinary expiry.
    # Seek only the caller's origin and never infer absence from an incomplete scan.
    count, newest = conn.execute(f"""
        WITH retained AS MATERIALIZED (
            SELECT seq, {retry_deadline_sql()} AS expires_at FROM intake INDEXED BY {RETRY_ORIGIN_INDEX}
            WHERE origin = ? LIMIT ?
        )
        SELECT COUNT(*), MAX(CASE WHEN expires_at > ? THEN seq END) FROM retained
    """, (origin, _RETRY_EXPIRY_ROWS + 1, now)).fetchone()  # noqa: S608 - fixed schema
    if count > _RETRY_EXPIRY_ROWS:
        raise TimeoutError("the older receipt history for this save is still warming")
    return newest


def _bounded_expiry_sequence(conn: sqlite3.Connection, seek: str, parameters: tuple) -> int | None:
    count, newest = conn.execute(f"SELECT COUNT(*), MAX(seq) FROM ({seek})",  # noqa: S608 - closed local seeks
                                 (*parameters, _RETRY_EXPIRY_ROWS + 1)).fetchone()
    if count > _RETRY_EXPIRY_ROWS:
        raise TimeoutError("too many live receipts to verify the latest retry")
    return newest


def _recent_retry_sequence(
    conn: sqlite3.Connection, index: str, condition: str, parameters: tuple[str, ...], now: float,
) -> int | None:
    return conn.execute(f"""
        SELECT MAX(seq) FROM (
            SELECT seq, expires_at FROM intake_scoped_receipts INDEXED BY {index}
            WHERE {condition} ORDER BY seq DESC LIMIT ?
        ) WHERE expires_at > ?
    """, (*parameters, _RECENT_RETRY_ROWS, now)).fetchone()[0]  # noqa: S608 - closed local schema and predicates


def exact_lookup_matches(
    conn: sqlite3.Connection | None, row: sqlite3.Row | None, current: Mapping[str, Any] | None,
    allowed: Scopes,
) -> bool:
    """Match the current binding or a previously verified issuer alias."""
    if conn is None or row is None:
        return False
    prior_login = None if current is None else lambda stored: same_legacy_family(conn, current, stored)
    return row_matches(row, allowed, prior_login=prior_login)


def exact_lookup_matches_many(
    conn: sqlite3.Connection, rows: Mapping[str, sqlite3.Row], current: Mapping[str, Any] | None, allowed: Scopes,
) -> set[str]:
    """Apply exact lookup authority to bounded named rows with one lookup of their legacy proofs."""
    if allowed is None:
        return set(rows)
    matched = set()
    pending: dict[str, str] = {}
    for key, row in rows.items():
        stored = _binding_record(row)
        if stored is None or (scope := recorded_scope(stored)) == _INVALID_SCOPE:
            continue
        if scope in allowed:
            matched.add(key)
        elif current is not None and (legacy := _legacy_scope(current, stored)) is not None:
            pending[key] = legacy
    if current is None or not pending or not _scope_schema_exists(conn):
        return matched
    proven = {row[0] for row in conn.execute(
        "SELECT access_scope FROM intake_legacy_aliases WHERE family_scope = ? AND done = 1 "
        "AND access_scope IN (SELECT value FROM json_each(?))",
        (recorded_scope(current), json.dumps(sorted(set(pending.values())))),
    )}
    return matched | {key for key, scope in pending.items() if scope in proven}


def indexed(conn: sqlite3.Connection) -> bool:
    return _scope_schema_exists(conn) and bool(conn.execute("SELECT ready FROM intake_scope_progress").fetchone()[0])


def recent_unresolved(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Read only unresolved origins from the completed receipt projection."""
    return conn.execute(f"""
        WITH uncertain AS MATERIALIZED (
            SELECT seq, origin FROM intake_scoped_receipts INDEXED BY {_UNRESOLVED_ORIGIN_INDEX}
            WHERE {_UNRESOLVED_ORIGIN_PREDICATE}
            ORDER BY seq DESC LIMIT ?
        )
        SELECT uncertain.origin, intake.id, 1 AS unresolved
        FROM uncertain JOIN intake USING (seq) ORDER BY uncertain.seq DESC
    """, (limit,)).fetchall()  # noqa: S608 - fixed SQLite schema


def _scope_schema_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'intake_scope_progress'").fetchone() is not None


def receipt_scope_sql(row: str) -> str:
    """The SQL of `recorded_scope` over `row`'s stored principal: the scope a receipt projects."""
    principal = f"{row}.principal"
    fields = ", ".join(f"json_extract({principal}, '$.{field}')" for field in _BINDING_FIELDS)
    signed = " AND ".join(f"json_type({principal}, '$.{field}') IS 'text' "
                         f"AND json_extract({principal}, '$.{field}') != ''" for field in _SIGNED_FIELDS)
    scope = f"""CASE WHEN NOT json_valid({principal}) THEN '{_INVALID_SCOPE}'
        WHEN json_type({principal}) IS NOT 'object'
         OR json_extract({principal}, '$.audience_id') IS NOT '{OWNER_AUDIENCE}'
         OR json_type({principal}, '$.surface') IS NOT 'text'
         OR json_extract({principal}, '$.surface') = ''
         OR json_type({principal}, '$.client_binding') IS NULL
         OR json_type({principal}, '$.origin_session') IS NULL THEN '{_INVALID_SCOPE}'
        WHEN json_extract({principal}, '$.client_binding') IS NULL
         AND json_extract({principal}, '$.origin_session') IS NULL THEN '{_LEGACY_SCOPE}'
        WHEN {signed} AND (json_extract({principal}, '$.receipt_family') IS NULL
                           OR (json_type({principal}, '$.receipt_family') IS 'text'
                               AND json_extract({principal}, '$.receipt_family') != ''))
        THEN json_array({fields}, COALESCE('{_FAMILY_PREFIX}' || json_extract({principal}, '$.receipt_family'),
                                         json_extract({principal}, '$.origin_session.session_id')))
        ELSE '{_INVALID_SCOPE}' END"""
    return scope


def _project(row: str) -> str:
    scope = receipt_scope_sql(row)
    alias = f"(SELECT family_scope FROM intake_legacy_aliases WHERE access_scope = ({scope}))"
    return (f"{row}.seq, {scope}, {alias}, {row}.origin, {row}.state, {row}.named_at, {row}.accepted_at, {row}.finished_at, "
            f"{retry_deadline_sql(row)}")


def _alias_eligible(principal: str) -> str:
    cloud = cloud_cell.ISSUER_FAMILY_PREFIX
    # Cloud uses a stable gateway binding. The local launcher issues no refresh token.
    return (f"CASE WHEN json_valid({principal}) THEN "
            f"json_type({principal}, '$.origin_session.session_id') = 'text' "
            f"AND json_type({principal}, '$.client_binding.issuer') = 'text' "
            f"AND COALESCE(json_extract({principal}, '$.issuer_family'), '') NOT GLOB '{cloud}*' "
            f"AND COALESCE(json_extract({principal}, '$.issuer_family'), '') != '{LOCAL_INGRESS_ISSUER_FAMILY}' "
            f"AND json_extract({principal}, '$.receipt_family') IS NULL ELSE 0 END")


def may_need_alias(record: Mapping[str, Any]) -> bool:
    """Wake personal alias repair only for an old binding that may have rotated."""
    issuer = record.get("issuer_family")
    return (record.get("receipt_family") is None
            and isinstance(_path_value(record, "client_binding.issuer"), str)
            and isinstance(_path_value(record, "origin_session.session_id"), str)
            and issuer != LOCAL_INGRESS_ISSUER_FAMILY
            and not cloud_cell.is_cloud_issuer_family(issuer))


def _install_scope_schema(conn: sqlite3.Connection) -> None:
    if "named_at" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN named_at REAL")
    conn.execute("CREATE TABLE intake_scope_progress (cursor INTEGER NOT NULL, ready INTEGER NOT NULL)")
    conn.execute("INSERT INTO intake_scope_progress VALUES (0, 0)")
    conn.execute("CREATE TABLE intake_scoped_receipts (seq INTEGER PRIMARY KEY, receipt_scope TEXT, alias_scope TEXT, "
                 "origin TEXT, state TEXT NOT NULL, named_at REAL, accepted_at REAL NOT NULL, finished_at REAL, expires_at REAL)")
    conn.execute("CREATE INDEX intake_receipt_scope ON intake_scoped_receipts(receipt_scope, state, seq)")
    conn.execute("CREATE INDEX intake_receipt_scope_sequence ON intake_scoped_receipts(receipt_scope, seq)")
    conn.execute("CREATE INDEX intake_receipt_open_age ON intake_scoped_receipts(receipt_scope, accepted_at) "
                 "WHERE state IN ('queued', 'applying')")
    conn.execute("CREATE INDEX intake_receipt_retry_scope "
                 "ON intake_scoped_receipts(origin, receipt_scope, expires_at DESC, seq DESC)")
    conn.execute("CREATE INDEX intake_receipt_retry_sequence ON intake_scoped_receipts(origin, receipt_scope, seq DESC)")
    conn.execute("CREATE INDEX intake_receipt_origin_sequence ON intake_scoped_receipts(origin, seq DESC)")
    conn.execute(f"CREATE INDEX {_SCOPED_EXPIRY_INDEX} ON intake_scoped_receipts(origin, expires_at DESC, seq DESC)")
    conn.execute(f"CREATE INDEX {_UNRESOLVED_ORIGIN_INDEX} ON intake_scoped_receipts(seq DESC) "
                 f"WHERE {_UNRESOLVED_ORIGIN_PREDICATE}")
    conn.execute("CREATE INDEX intake_alias_retry_expiry ON intake_scoped_receipts(origin, alias_scope, expires_at DESC, "
                 "seq DESC) WHERE alias_scope IS NOT NULL")
    conn.execute("CREATE INDEX intake_alias_retry_sequence ON intake_scoped_receipts(origin, alias_scope, seq DESC) "
                 "WHERE alias_scope IS NOT NULL")
    # No reader here uses it now; the previous release queries INDEXED BY it, so a rollback still opens this store.
    conn.execute("CREATE INDEX intake_receipt_notice ON intake_scoped_receipts(receipt_scope) "
                 "WHERE state = 'failed' AND named_at IS NULL")
    conn.execute("CREATE INDEX intake_applied_retention ON intake_scoped_receipts(finished_at, seq) WHERE state = 'applied'")
    conn.execute("CREATE TABLE intake_legacy_aliases (access_scope TEXT PRIMARY KEY, principal TEXT NOT NULL, "
                 "family_scope TEXT, done INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0, "
                 "projection_cursor INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE INDEX intake_legacy_alias_retry ON intake_legacy_aliases(retry_at) WHERE done = 0")
    conn.execute("CREATE INDEX intake_legacy_alias_pending_family ON intake_legacy_aliases(family_scope) "
                 "WHERE family_scope IS NOT NULL AND done = 0")
    conn.execute("CREATE TABLE intake_receipt_counts (scope TEXT, state TEXT, n INTEGER, PRIMARY KEY(scope, state))")
    add = ("INSERT INTO intake_receipt_counts VALUES (NEW.receipt_scope, NEW.state, 1) "
           "ON CONFLICT(scope, state) DO UPDATE SET n = n + 1;")
    remove = ("UPDATE intake_receipt_counts SET n = n - 1 WHERE scope = OLD.receipt_scope AND state = OLD.state; "
              "DELETE FROM intake_receipt_counts WHERE scope = OLD.receipt_scope AND state = OLD.state AND n = 0;")
    conn.execute(f"CREATE TRIGGER intake_receipt_count_add AFTER INSERT ON intake_scoped_receipts BEGIN {add} END")
    conn.execute(f"CREATE TRIGGER intake_receipt_count_remove AFTER DELETE ON intake_scoped_receipts BEGIN {remove} END")
    conn.execute(f"CREATE TRIGGER intake_receipt_count_change AFTER UPDATE ON intake_scoped_receipts "
                 f"WHEN NEW.state != OLD.state OR NEW.receipt_scope != OLD.receipt_scope BEGIN {remove} {add} END")
    projection = f"INSERT INTO intake_scoped_receipts VALUES ({_project('NEW')})"
    alias = ("INSERT OR IGNORE INTO intake_legacy_aliases (access_scope, principal) "
             "SELECT receipt_scope, NEW.principal FROM intake_scoped_receipts WHERE seq = NEW.seq "
             f"AND receipt_scope != '{_INVALID_SCOPE}' AND {_alias_eligible('NEW.principal')}")
    conn.execute(f"CREATE TRIGGER intake_project_insert AFTER INSERT ON intake BEGIN {projection}; {alias}; END")
    conn.execute("CREATE TRIGGER intake_project_delete AFTER DELETE ON intake BEGIN "
                 "DELETE FROM intake_legacy_aliases WHERE access_scope = "
                 "(SELECT receipt_scope FROM intake_scoped_receipts WHERE seq = OLD.seq) AND NOT EXISTS "
                 "(SELECT 1 FROM intake_scoped_receipts WHERE receipt_scope = intake_legacy_aliases.access_scope "
                 "AND seq != OLD.seq); DELETE FROM intake_scoped_receipts WHERE seq = OLD.seq; END")
    conn.execute(f"CREATE TRIGGER intake_project_update AFTER UPDATE OF state, named_at, principal, origin, "
                 f"accepted_at, finished_at, origin_ttl, error_code, commit_reached ON intake "
                 f"BEGIN {_upsert_projection()}; END")
    follow_sequence_moves(conn)


def _upsert_projection() -> str:
    return (f"INSERT INTO intake_scoped_receipts VALUES ({_project('NEW')}) ON CONFLICT(seq) DO UPDATE SET "
            "receipt_scope=excluded.receipt_scope, origin=excluded.origin, state=excluded.state, "
            "alias_scope=excluded.alias_scope, named_at=excluded.named_at, finished_at=excluded.finished_at, "
            "accepted_at=excluded.accepted_at, expires_at=excluded.expires_at")


def follow_sequence_moves(conn: sqlite3.Connection) -> None:
    """Move a save's projected row with its seq; a store projected before this trigger gains it here."""
    if _scope_schema_exists(conn):
        conn.execute("CREATE TRIGGER IF NOT EXISTS intake_project_sequence AFTER UPDATE OF seq ON intake "
                     "WHEN NEW.seq IS NOT OLD.seq BEGIN DELETE FROM intake_scoped_receipts WHERE seq = OLD.seq; "
                     f"{_upsert_projection()}; END")


def ensure_index(conn: sqlite3.Connection) -> bool:
    """Publish one batch of current scope data with its progress cursor."""
    if not _scope_schema_exists(conn):
        _install_scope_schema(conn)
    cursor, ready = conn.execute("SELECT cursor, ready FROM intake_scope_progress").fetchone()
    if ready:
        return True
    keys = conn.execute("SELECT seq FROM intake WHERE seq > ? ORDER BY seq LIMIT ?", (cursor, _BACKFILL_ROWS)).fetchall()
    if keys:
        end = keys[-1][0]
        conn.execute(f"INSERT OR IGNORE INTO intake_scoped_receipts SELECT {_project('intake')} "
                     "FROM intake WHERE seq > ? AND seq <= ? ORDER BY seq", (cursor, end))
        conn.execute("INSERT OR IGNORE INTO intake_legacy_aliases (access_scope, principal) "
                     "SELECT receipt_scope, intake.principal FROM intake JOIN intake_scoped_receipts USING (seq) "
                     f"WHERE intake.seq > ? AND intake.seq <= ? AND receipt_scope != '{_INVALID_SCOPE}' "
                     f"AND {_alias_eligible('intake.principal')}", (cursor, end))
        conn.execute("UPDATE intake_scope_progress SET cursor = ?", (end,))
        return False
    conn.execute("UPDATE intake_scope_progress SET ready = 1")
    return True


def next_legacy_alias(conn: sqlite3.Connection) -> sqlite3.Row | None:
    if not _scope_schema_exists(conn):
        return None
    fields = "SELECT access_scope, principal, retry_at, family_scope FROM intake_legacy_aliases WHERE done = 0"
    # Finish publishing the current alias before accumulating more unfinished mappings.
    active = conn.execute(f"{fields} AND family_scope IS NOT NULL LIMIT 1").fetchone()
    return active if active is not None else conn.execute(f"{fields} ORDER BY retry_at LIMIT 1").fetchone()


def settle_legacy_alias(
    conn: sqlite3.Connection, record: Mapping[str, Any], family: str | None, *, retry_at: float | None,
) -> None:
    scope = recorded_scope(record)
    if retry_at is None:
        family_scope = _scope_key(record, _FAMILY_PREFIX + family) if family is not None else None
        conn.execute("UPDATE intake_legacy_aliases SET family_scope = ?, done = ?, retry_at = 0 "
                     "WHERE access_scope = ? AND done = 0 AND family_scope IS NULL",
                     (family_scope, family_scope is None, scope))
    else:
        conn.execute("UPDATE intake_legacy_aliases SET retry_at = ? WHERE access_scope = ? AND done = 0",
                     (retry_at, scope))


def advance_legacy_alias(conn: sqlite3.Connection, scope: str) -> None:
    """Publish one batch of an issuer-confirmed alias under its effective retry scope."""
    pending = conn.execute("SELECT family_scope, projection_cursor FROM intake_legacy_aliases "
                           "WHERE access_scope = ? AND done = 0 AND family_scope IS NOT NULL", (scope,)).fetchone()
    if pending is None:
        return
    family, cursor = pending
    keys = conn.execute("SELECT seq FROM intake_scoped_receipts WHERE receipt_scope = ? AND seq > ? "
                        "ORDER BY seq LIMIT ?", (scope, cursor, _BACKFILL_ROWS)).fetchall()
    end = keys[-1][0] if keys else cursor
    conn.execute("UPDATE intake_scoped_receipts SET alias_scope = ? WHERE receipt_scope = ? AND seq > ? AND seq <= ?",
                 (family, scope, cursor, end))
    conn.execute("UPDATE intake_legacy_aliases SET projection_cursor = ?, done = ? WHERE access_scope = ?",
                 (end, len(keys) < _BACKFILL_ROWS, scope))
