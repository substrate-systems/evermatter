"""Runtime seam for the context compiler: readiness, single-flight, caching.

Two jobs, both about not doing expensive work on a request thread.

**Index readiness.** A managed runtime never builds the activation index inline:
it schedules one single-flight background build and abstains with
`index_warming` for that request only, exactly as the entity registry warms for
the referents stage. An unmanaged runtime (a local CLI, a desk-side server) has
no background worker to wait for, so it builds inline within the request budget —
the honest trade for a single-user install.

**Packet caching.** Keyed on the recall freshness key, the index generation and
the role-registry hash, so a governed write that adds an alias invalidates the
packet that missed it. The cache holds the UNGUARDED packet and every request
re-runs the egress guard against its own principal: caching a guarded packet
would serve one audience's release decisions to the next, which is the mistake
design D2 exists to prevent on the recall path.

`purpose` is deliberately absent from the key. It may widen or narrow what an
audience sees, so a purpose-keyed cache would be a second, weaker copy of the
release plane.

**Continuity.** The token is this module's third job, and it is deliberately not
state: base64 of a compact JSON naming the sidecar's own identity, the
role-registry hash, the index generation, the served anchor refs and the roles.
The server trusts nothing in it beyond matching its own identity and roles hash,
re-validates every ref against the current index, and only ever QUALIFIES an
anchor the current turn already reached. It is minted from the packet as served —
after the egress guard — so it can never carry a ref that guard removed. It also
names the caller's thread (`CONTINUITY_THREAD_BYTES`), a random value echoed
back by a caller that supplies no session key, whose salted derivation is that
caller's session tier; the thread itself is never stored. The thread and its
times are the one part the server signs (`working_set_heat.thread_mac`): they
decide how long a conversation lives, and nothing else re-checks them.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date
from functools import partial, wraps
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from . import (
    activation_conventions,
    build_record,
    call_spans,
    context_roles,
    foreground_priority,
    freshness,
    lifecycle_statuses,
    procedure_approval,
    request_budget,
    source_corrections,
    turn_pieces,
    view_lag,
    working_set,
    working_set_conversation,
    working_set_heat,
    working_set_index,
    working_set_kinship,
    working_set_resolve,
)
from .activation_result import DISABLED, UNAVAILABLE
from .activation_result import INDEX_WARMING as WARMING
from .governance import principal

log = logging.getLogger(__name__)

CACHE_SIZE = 16

_PACKET_WARNING_EMITTED = False
_SLICE_WARNING_EMITTED = False
_RELEASED_CORPUS_TASKS_WARNING_EMITTED = False
_COALESCE_WARNING_EMITTED = False

#: The least time between the end of one background build of a job and the start of its next (`_schedule_build`).
#: 30 s is longer than the gap between builds that a burst of saves starts, so a burst folds into one build
#: per gap, and shorter than the usual quiet gap between bursts, so a lone save waits for nothing.
WARM_COALESCE_SECONDS = 30.0
WARM_COALESCE_ENV = "EVERMATTER_WARM_COALESCE_SECONDS"
#: The setting's ceiling, ten default gaps: a gap is lag that every save pays, so a mistyped hour must not hold the maps
#: behind. When it fires wrongly, an operator who wanted a longer gap gets 300 s and one warning; only CPU pays.
WARM_COALESCE_MAX_SECONDS = 300.0
#: How long after it became ready a build may still end early for one that a request waits for (`giving_way`). A map
#: trails a save by a gap anyway, so giving way costs its owner at most one more, and requests that never stop meet a
#: build that keeps the slot at most once per gap. Not the configured gap: 0 there would mean that no build gives way.
GIVE_WAY_SECONDS = WARM_COALESCE_SECONDS


def warm_coalesce_seconds() -> float:
    """The coalescing gap in seconds: `EVERMATTER_WARM_COALESCE_SECONDS`, read at each call.

    Unset means `WARM_COALESCE_SECONDS`; a value that is not a finite number of seconds, 0 or more, means it too.
    A value above `WARM_COALESCE_MAX_SECONDS` means that ceiling. 0 starts every build at once, as before
    coalescing. It takes `_CACHE_LOCK` to warn once, so call it outside that lock.
    """
    global _COALESCE_WARNING_EMITTED
    raw = os.environ.get(WARM_COALESCE_ENV)
    if raw is None:
        return WARM_COALESCE_SECONDS
    try:
        seconds = float(raw)
    except ValueError:
        seconds = math.nan
    if math.isfinite(seconds) and 0.0 <= seconds <= WARM_COALESCE_MAX_SECONDS:
        return seconds
    used = WARM_COALESCE_MAX_SECONDS if math.isfinite(seconds) and seconds > 0.0 else WARM_COALESCE_SECONDS
    with _CACHE_LOCK:
        if not _COALESCE_WARNING_EMITTED:
            log.warning("invalid %s; using %s", WARM_COALESCE_ENV, used)
            _COALESCE_WARNING_EMITTED = True
    return used


def activation_packet_mode() -> str:
    """The two packet modes fixed by the activation specification; `maps` is the default, `anchors` the rollback."""
    global _PACKET_WARNING_EMITTED
    mode = os.environ.get("EVERMATTER_ACTIVATION_PACKET", "maps")
    # nosemgrep: ep-word-set -- The activation specification fixes both packet modes.
    if mode in ("anchors", "maps"):
        return mode
    with _CACHE_LOCK:
        if not _PACKET_WARNING_EMITTED:
            log.warning("invalid EVERMATTER_ACTIVATION_PACKET; using maps")
            _PACKET_WARNING_EMITTED = True
    return "maps"


def activation_turn_slice() -> bool:
    """Whether the maps packet carries a turn slice; `on` is the default, `off` the rollback.

    The slice lists what the turn's own words reached next to the map. Any value but `off` serves it.
    """
    global _SLICE_WARNING_EMITTED
    value = os.environ.get("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    # nosemgrep: ep-word-set -- The activation specification fixes both values of the setting.
    if value in ("on", "off"):
        return value == "on"
    with _CACHE_LOCK:
        if not _SLICE_WARNING_EMITTED:
            log.warning("invalid EVERMATTER_ACTIVATION_TURN_SLICE; using on")
            _SLICE_WARNING_EMITTED = True
    return True


def activation_released_corpus_tasks() -> bool:
    """Whether task discovery may prepare the caller's complete released corpus; `off` is the default.

    Discovery takes that path whenever the raw fast path is unavailable: for a restricted caller, and for every
    caller on a vault with a file release policy or a bound writer. It prepares the
    whole corpus on each request, which does not yet meet the activation latency ceiling at scale, so such a
    request gets an unavailable task context unless the setting is `on`.
    """
    global _RELEASED_CORPUS_TASKS_WARNING_EMITTED
    value = os.environ.get("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "off")
    # nosemgrep: ep-word-set -- The activation specification fixes both values of the setting.
    if value in ("on", "off"):
        return value == "on"
    with _CACHE_LOCK:
        if not _RELEASED_CORPUS_TASKS_WARNING_EMITTED:
            log.warning("invalid EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS; using off")
            _RELEASED_CORPUS_TASKS_WARNING_EMITTED = True
    return False


#: The activation index builds a request holds back (`defer_index_refreshes`): each vault's first freshness key,
#: whether any of its triggers was cold, that key's time, and whether one asked for a `live` build.
_DEFERRED_BUILDS: ContextVar[dict[Path, tuple[str, bool, float, bool]] | None] = ContextVar(
    "activation_deferred_index_builds", default=None
)
#: The vaults whose catalogue fold follows the index build that the same request holds back (`fold_after_held_index`).
_DEFERRED_FOLDS: ContextVar[set[Path] | None] = ContextVar("activation_deferred_catalogue_folds", default=None)


#: The vectors this activation encoded, by the text each one encodes, held by `turn_vector_scope` so a later stage
#: reads a vector and never encodes the turn a second time. The key `(turn,)` holds all those of a long turn. A box
#: shared by reference, so a stage that runs in a copy of the request's context still writes where the request reads.
_TURN_VECTOR: ContextVar[dict[Any, Any] | None] = ContextVar("activation_turn_vector", default=None)


@contextmanager
def turn_vector_scope() -> Iterator[None]:
    """Hold the activation's encoded vectors for the stages that run inside this scope."""
    token = _TURN_VECTOR.set({})
    try:
        yield
    finally:
        _TURN_VECTOR.reset(token)


def remember_turn_vector(text: str, vector: Any) -> None:
    """Record the vector the activation encoded for `text`; a no-op outside `turn_vector_scope`.

    Two stages encode the same turn (the signature lane and the task-context dense lane) with the same
    encoder, so the first vector stands.
    """
    box = _TURN_VECTOR.get()
    if box is not None and vector is not None:
        box.setdefault(text, vector)


def remembered_turn_vector(turn: str) -> Any:
    """The vector the activation encoded for exactly `turn`, or None when no stage encoded it.

    A long message is read in pieces, and this is the vector of its last piece; `remembered_turn_readings` has all.
    """
    box = _TURN_VECTOR.get()
    return None if box is None else box.get(turn)


def remember_turn_readings(turn: str, pieces: Sequence[str], vectors: Sequence[Any]) -> None:
    """Record the vectors of the read `pieces` of a long message, the most telling first. The fullest record stands."""
    box = _TURN_VECTOR.get()
    if box is None or not vectors:
        return
    for piece, vector in zip(pieces, vectors, strict=False):
        box.setdefault(piece, vector)
    box.setdefault(turn, vectors[0])
    box[(turn,)] = max(box.get((turn,), ()), tuple(vectors), key=len)


def remembered_turn_readings(turn: str, focus: str = "") -> tuple[Any, ...]:
    """Every vector the activation made for `turn`, the most telling first: one for a short message, one for each
    piece read of a long one (its end, its start, then backwards), none when nothing was encoded. The client's
    `focus`, when given and encoded, comes second.

    A caller scores each vector on its own and lets each keep its best finds, the first vector's first. The plain best
    score over all of them lets a pasted log take every place.
    """
    box = _TURN_VECTOR.get()
    if box is None:
        return ()
    vector, own = box.get(turn), box.get(focus)
    first, *others = box.get((turn,)) or (() if vector is None else (vector,)) or (None,)
    return tuple(reading for reading in (first, own, *others) if reading is not None)


def turn_partly_read(turn: str, focus: str = "") -> bool:
    """Did this activation read some of a long `turn` by meaning, and not all of it?"""
    pieces = turn_pieces.of_message(turn, focus)
    read = len((_TURN_VECTOR.get() or {}).get((turn,), ()))
    return read > 0 and not (pieces.whole and read >= len(pieces.texts))


#: The vaults whose lexical catalogue a pinned request asked to repair (`pin_lexical_checkpoint`).
_DEFERRED_LEXICAL_REPAIRS: ContextVar[set[Path] | None] = ContextVar(
    "activation_deferred_lexical_repairs", default=None
)


def _defer_lexical_repair(vault_root: Path) -> None:
    """Request the lag-only repair of the lexical catalogue once the activation ends."""
    pending = _DEFERRED_LEXICAL_REPAIRS.get()
    if pending is not None:
        pending.add(Path(vault_root))
        return
    from . import lexstore

    lexstore.request_lag_repair(vault_root)


def fold_after_held_index(vault_root: Path) -> bool:
    """Ask for the catalogue fold right after the index build that this request holds back; False when it holds none.

    For a request that needs both and has nothing to serve meanwhile. A fold that started before that build would
    mirror the older index, and the fold that then follows the build would wait out its job's gap.
    """
    root = Path(vault_root).absolute()
    folds = _DEFERRED_FOLDS.get()
    if folds is None or root not in (_DEFERRED_BUILDS.get() or {}):
        return False
    folds.add(root)
    return True


@contextmanager
def defer_index_refreshes() -> Iterator[None]:
    """Dispatch this activation's refreshes after its live evidence guards.

    A request must not invalidate its own catalogue evidence. Independent
    publishers still meet the unchanged token guards; no worker waits here.
    The lexical catalogue's lag-only repair is such a refresh. A catalogue fold
    that follows the index (`fold_after_held_index`) is dispatched after it.
    """
    if _DEFERRED_BUILDS.get() is not None:
        yield
        return
    pending: dict[Path, tuple[str, bool, float, bool]] = {}
    repairs: set[Path] = set()
    folds: set[Path] = set()
    fold_token = _DEFERRED_FOLDS.set(folds)
    token = _DEFERRED_BUILDS.set(pending)
    repair_token = _DEFERRED_LEXICAL_REPAIRS.set(repairs)
    try:
        yield
    finally:
        _DEFERRED_BUILDS.reset(token)
        _DEFERRED_FOLDS.reset(fold_token)
        _DEFERRED_LEXICAL_REPAIRS.reset(repair_token)
        for root, (stamp, cold, at, live) in pending.items():
            try:
                _schedule_build(root, freshness_stamp=stamp, cold=cold, triggered_at=at, live=live)
            except Exception:  # noqa: BLE001 - optional dispatch cannot replace the earned result
                log.warning("deferred activation refresh could not start", exc_info=True)
        for root in folds:
            from . import context_catalogue

            try:
                context_catalogue.follow_index_build(root, cold=True)
            except Exception:  # noqa: BLE001 - optional dispatch cannot replace the earned result
                log.warning("deferred catalogue fold could not start", exc_info=True)
        if repairs:
            from . import lexstore

            for root in repairs:
                try:
                    lexstore.request_lag_repair(root)
                except Exception:  # noqa: BLE001 - optional dispatch cannot replace the earned result
                    log.warning("deferred lexical repair could not start", exc_info=True)

#: The token's wire version. A payload of any other version is not decoded at
#: all: a token is a hint, and guessing at an unknown shape is worse than
#: starting the sequence again.
CONTINUITY_VERSION = 1

#: What `generation.continuity` reports. `absent` is the ordinary first state of
#: every session, not a failure.
CONTINUITY_APPLIED = "applied"
CONTINUITY_STALE = "stale"
CONTINUITY_ABSENT = "absent"

#: Ceilings on an inbound token, all three of them cheap refusals rather than
#: expensive parses. The token is a string a CALLER chose: it is not evidence
#: that this server ever minted one, so every dimension it can grow in has to be
#: bounded before any work is spent on it. The length bound matches the hook's
#: own (`_ACTIVATION_TOKEN_MAX_CHARS`) and is checked before the base64 decode,
#: so a megabytes-long argument costs a comparison instead of a megabytes-long
#: allocation on the request thread. Minting observes these same bounds.
CONTINUITY_MAX_CHARS = 8192
CONTINUITY_MAX_REFS = 32
CONTINUITY_MAX_ROLES = 32
#: The profile generations a token holds (the most recently served), and the longest domain key or generation it
#: accepts. The register generations have their own sixteen slots under the same field bound. Sixteen of each at
#: these bounds stay under `CONTINUITY_MAX_CHARS` with room to spare, so only the method versions ever shrink to fit
#: it. An older held profile or register is sent again when a later turn touches its domain.
CONTINUITY_MAX_PROFILES = 16
#: The entry of the profile generations that says the caller was given the names of the profiles it was not sent. No
#: domain key is spelled so.
NAMES_HELD = "*"
CONTINUITY_MAX_REGISTERS = 16
CONTINUITY_PROFILE_FIELD_MAX_CHARS = 64

#: The token's THREAD: an opaque random value naming one keyless caller's
#: conversation, echoed back on every turn so a caller that supplies no
#: session key (a remote connector over stateless HTTP) still has a session
#: tier. It is never stored: the heat projection keeps only its salted,
#: audience-scoped derivation (`working_set_heat.derive_key`), exactly as it
#: keeps a supplied session key. Its lifetime is bounded twice: it lapses
#: after `CONTINUITY_THREAD_IDLE_NS` without a served packet (the heat
#: projection's own session gap), and `CONTINUITY_THREAD_MAX_NS` after it
#: began whatever happened since. A lapsed thread is reported `stale` and the
#: caller is answered as a keyless one, with a fresh thread in the new token.
CONTINUITY_THREAD_BYTES = 16
CONTINUITY_THREAD_MAX_CHARS = 64
CONTINUITY_THREAD_IDLE_NS = working_set_heat.SESSION_GAP_NS
CONTINUITY_THREAD_MAX_NS = 7 * 24 * 3600 * 1_000_000_000

READY = "ready"

#: The longest a recall waits for a fresh process's in-memory warm-up (the identity inventory, the
#: recall seed) before it answers warming. A small vault warms within it; a mature one keeps warming in
#: the background and the turn abstains as before.
FIRST_TURN_WARM_WAIT_SECONDS = 10.0


def first_turn_warm_wait_seconds() -> float:
    """How long this recall may wait for the warm-up, all waits together.

    None without a request budget: the boot warm, background passes and the CLI never wait. With one,
    the cap, at most a quarter of the budget, so a short door budget keeps most of its time, and at
    most half of what remains, so the recall the wait makes possible still has time to run.
    """
    from . import request_budget

    budget = request_budget.current()
    if budget is None:
        return 0.0
    return max(0.0, min(FIRST_TURN_WARM_WAIT_SECONDS, budget.seconds / 4, budget.remaining() / 2))


_START_WAITERS_LOCK = threading.Lock()
_start_waiters = 0
_START_POLL_SECONDS = 0.05


def _start_waiter_cap() -> int:
    """How many requests may park in `wait_out_start` at once: half of what parked saves may hold.

    Each parked request holds one of the process's sync workers, and saves that wait already hold up to half of
    them (`writer_lease._capture_waiter_cap`). Reads count on their own, so a waiting read never takes the place of
    a save, and both together leave a quarter of the workers for calls that need no warm-up. With fewer than four
    workers no read waits.
    """
    from . import writer_lease

    return writer_lease._capture_waiter_cap() // 2  # noqa: SLF001 - the two caps share one pool


def wait_out_start(
    over: Callable[[], bool], seconds: float, *, begin: Callable[[], None] | None = None,
) -> float | None:
    """Park this read until `over()`, at most `seconds`, and return the seconds it waited.

    None means that it may not park and has to answer with what there is: it has no time to wait, it holds a
    boundary that other requests need, or `_start_waiter_cap()` reads already wait. `begin` runs once, after the
    read has its place and before it waits.
    """
    global _start_waiters
    if seconds <= 0 or foreground_priority._holds_a_boundary():  # noqa: SLF001 - a writer may queue on it
        return None
    cap = _start_waiter_cap()
    with _START_WAITERS_LOCK:
        if _start_waiters >= cap:
            return None
        _start_waiters += 1
    started = time.monotonic()
    try:
        if begin is not None:
            begin()
        # What this read waits for is its own work, so that work does not yield to it.
        with foreground_priority.outside_foreground():
            while not over():
                left = started + seconds - time.monotonic()
                if left <= 0:
                    break
                # Polled, not one long wait: a start can end without the event that a single wait would watch.
                time.sleep(min(left, _START_POLL_SECONDS))
    finally:
        with _START_WAITERS_LOCK:
            _start_waiters -= 1
    return time.monotonic() - started


def background_build_state(vault_root: Path) -> dict[str, object]:
    """The state of the build in a vault's background slot, for a warming diagnostic."""
    return _BUILD_RECORD.state(Path(vault_root).absolute(), ready=False)


_CACHE_LOCK = threading.Lock()
_PACKET_CACHE: OrderedDict[tuple, tuple[dict[str, Any], tuple[str, str]]] = OrderedDict()
#: Each vault's one background slot: the thread that runs its pending jobs (`_run_slot`), one at a time.
_BUILDS: dict[Path, threading.Thread] = {}


@dataclass(slots=True)
class _Pending:
    """A job's one pending build: what its newest trigger asked for (`_schedule_build`)."""

    #: The newest trigger's job; None runs the activation index pass.
    job: Callable[[], None] | None
    #: The newest non-empty freshness key a trigger brought; the index pass records it.
    stamp: str
    #: When the trigger that brought `stamp` came, by `time.monotonic()`: a deferred trigger keeps its own time.
    stamp_at: float
    #: When the entry was made, by `time.monotonic()`.
    since: float
    #: When the first cold trigger came, or None while no trigger was cold.
    cold_since: float | None
    #: Whether a trigger was a committed write's (`schedule_after_write`), or came for a change that moves no key: the
    #: build records the key it reads at start.
    live: bool = False


#: The jobs each vault's slot still owes, by label: at most one each, replaced by every trigger.
_PENDING: dict[Path, dict[str, _Pending]] = {}
#: When each job's last build in a vault's slot ended, by label: its next build waits out its gap from there.
_JOB_ENDS: dict[Path, dict[str, float]] = {}
#: When the key of each job's last build taken from the slot arrived, by label: a trigger held back to its request's
#: end that brings an older key than that build's is already covered by it.
_TAKEN_STAMPS: dict[Path, dict[str, float]] = {}


@dataclass(frozen=True, slots=True)
class _Running:
    """The build in a vault's slot, as a trigger that comes while it runs sees it."""

    label: str
    #: Until when it gives way (`giving_way`), by `time.monotonic()`.
    gives_way_until: float
    #: Set once a request waits for a build of another job.
    awaited: foreground_priority.StopEvent


_RUNNING: dict[Path, _Running] = {}
#: Wakes a slot thread that waits out a gap: a trigger or a stop may change what it runs next.
_SLOT_WAKE = threading.Condition(_CACHE_LOCK)
#: When the build in a vault's slot started, which job it runs, and how the last ones failed.
_BUILD_RECORD = build_record.BuildRecord()
_BUILD_SHUTDOWNS: dict[Path, threading.Event] = {}


@dataclass(slots=True)
class _IndexBuild:
    """A vault's running index build, or its last one that landed: a trigger for the key it records needs no other."""

    stamp: str
    #: When it landed, by `time.monotonic()`; until then it covers each trigger that comes.
    landed: float = math.inf
    #: The triggers it covers while it runs: a build that fails gives them back.
    covered: list[Callable[[], None]] = field(default_factory=list)


_INDEX_BUILDS: dict[Path, _IndexBuild] = {}
#: One inline-build lock per vault root. The managed path single-flights through
#: `_BUILDS` and a background thread; the unmanaged path has no thread to join,
#: so two concurrent cold reads would otherwise both walk the vault and the
#: loser's write would find the rows already there.
_INLINE_LOCKS: dict[Path, threading.Lock] = {}


def _inline_lock(root: Path) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _INLINE_LOCKS.get(root)
        if lock is None:
            lock = threading.Lock()
            _INLINE_LOCKS[root] = lock
        return lock


def retrieval_digest(retrieval_paths: frozenset[str] | set[str] | None) -> str:
    """A stable digest of the retrieval refs the release plane admitted."""
    if not retrieval_paths:
        return "none"
    joined = "\n".join(sorted(str(path) for path in retrieval_paths))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def continuity_digest(token: str | None) -> str:
    """A stable digest of a continuity token, for the packet cache key."""
    text = str(token or "").strip()
    if not text:
        return "none"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def cache_key(
    *,
    freshness_key: Any,
    index_generation: int,
    roles_hash: str,
    conventions_hash: str,
    turn: str,
    max_chars: int,
    retrieval_paths: frozenset[str] | set[str] | None = None,
    continuity: str | None = None,
    anchor: str | None = None,
    continuity_refs: frozenset[str] | set[str] = frozenset(),
    heat_digest: str = "",

    conventions_turn_hash: str = "",
    kinship_digest: str = "none",
    day: str = "",

) -> tuple:
    """The packet identity.

    `retrieval_paths` is part of it because `retrieval` is a CONTACT evidence
    kind — it can resolve an anchor on its own half of the two-kinds rule — and
    the release plane filters those refs per audience. Keying without them served
    one audience's compiled packet to another, which is the same class of defect
    the recall cache avoids by computing decisions after `find()` returns.

    `continuity` and `anchor` are part of it for the same reason one step on
    (design D8): both change which anchors resolve and at what status, so a
    request carrying either must never be handed a packet compiled without it,
    and two different overrides of one turn must not collide. The token enters as
    a digest rather than whole, so a long-lived session cannot grow the key.
    `continuity_refs` are the token's refs THIS audience may see
    (`visible_continuity_refs`), for the reason `retrieval_paths` is here: one
    token read by two audiences is two packets.

    `conventions_hash` joins `roles_hash` for the same reason (`make-
    activation-conventions-vault-owned`): a conventions edit changes anchor
    membership, state fields, stopwords and the rarity threshold, so a packet
    compiled under the previous conventions must never be served after it.

    `purpose` is deliberately not a parameter: it may widen or narrow what an
    audience sees, so a purpose-keyed cache would be a second, weaker copy of
    the release plane (design D7).

    `heat_digest` is the digest of the heat projection's output as THIS caller
    ranks it (`working_set_heat.view_digest`): a read, a pick or a work edit
    that reaches the referent or the recent-context block moves it, so a
    read-only shift is never served from the cache, and a batch or an
    external burst, which record nothing, costs no cache hits. It carries the
    caller's own session and workspace tiers (ruling S5-1), so two parallel
    sessions asking "continue" are two packets.


    `conventions_turn_hash` is the digest of the vault's referential
    vocabulary (close-memory-loop step 5). A learned cue changes how a turn is
    analysed and nothing the index holds, so it moves this key and neither the
    index generation nor `conventions_hash`, which the continuity token
    carries: a learned cue strands no conversation.

    `kinship_digest` is the identity of the relationship roles the owner's role
    phrases ("my mother") read (`working_set_kinship.digest`), and `none` for
    anyone else. An overlay edit changes it and no index, so it joins the key.

    """
    return (
        # Currency and weak-state ages change at midnight without a vault write, on the server and where the owner is.
        date.today().isoformat(),
        day,
        tuple(freshness_key) if isinstance(freshness_key, (list, tuple)) else str(freshness_key),
        int(index_generation),
        str(roles_hash),
        str(conventions_hash),
        str(turn),
        int(max_chars),
        retrieval_digest(retrieval_paths),
        continuity_digest(continuity),
        tuple(sorted(str(ref) for ref in continuity_refs)),
        str(anchor or ""),
        bool(os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")),
        str(heat_digest),

        str(conventions_turn_hash),
        str(kinship_digest),

    )


# --------------------------------------------------------------------------- #
# Continuity: index identity, the codec, minting and validation
# --------------------------------------------------------------------------- #


def index_identity_from_token(token: Any) -> str:
    """`(epoch, generation, instance)` -> the sidecar's identity, or `""`.

    The generation is deliberately left out: it moves on every vault write, and
    an identity that changed on every capture would discard continuity before it
    was ever used. `instance` is the random value stamped once when the sidecar's
    meta table was created, so it differs per vault and per rebuilt sidecar and
    survives a process restart because it lives in sqlite.

    `instance == 0` is a legacy sidecar with no stamp — a value every such vault
    would share. An identity that cannot tell two vaults apart must not be used
    to accept a token from either, so it reports no identity at all and every
    token then reads as stale. Fail-closed is right here: this is an identity
    check, not an eventually-consistent lookup.
    """
    try:
        epoch, _generation, instance = (int(part) for part in token)
    except (TypeError, ValueError):
        return ""
    if not instance:
        return ""
    return f"{epoch}:{instance}"


def index_identity(index: working_set_index.WorkingSetIndex) -> str:
    """The identity of an already-open index."""
    try:
        return index_identity_from_token(index.token())
    except Exception:  # noqa: BLE001 - no identity means no continuity, never a failure
        log.debug("activation index identity unavailable", exc_info=True)
        return ""


def identity_for(vault_root: Path) -> str:
    """The identity of a vault's activation sidecar, read without preparing it.

    Deliberately not `WorkingSetIndex(root).token()`: that opens the index and
    runs the schema preparation, and the caller that mints a token has already
    paid for that once this request. This is one read-only query against a file
    that must already exist.
    """
    token = working_set_index.read_token(Path(vault_root))
    return "" if token is None else index_identity_from_token(token)


def held_session_generation(block: Mapping[str, Any] | None) -> str | None:
    """The generation a caller holds once it has been served a session block (stance or skills).

    A `ready` or `unchanged` block names what the caller now holds; an empty or unavailable block is owed again.
    """
    if isinstance(block, Mapping) and block.get("state") in ("ready", "unchanged"):
        return block.get("generation")
    return None


def held_profile_generations(
    block: Mapping[str, Any] | None, held: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The profiles a caller holds after a domain profiles block: those it was just served, then those it held before.

    A `ready` or `unchanged` entry names what the caller now holds. A held profile this turn did not touch is
    kept, so a later turn on its domain repeats nothing. At most `CONTINUITY_MAX_PROFILES` are kept, the most
    recently served first, and the oldest are dropped.
    """
    return _held_generations(block, "profiles", held, CONTINUITY_MAX_PROFILES)


def held_register_generations(
    block: Mapping[str, Any] | None, held: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The registers a caller holds after a domain registers block, by the rules of `held_profile_generations`.

    At most `CONTINUITY_MAX_REGISTERS` are kept, a bound of their own beside the profile slots.
    """
    return _held_generations(block, "registers", held, CONTINUITY_MAX_REGISTERS)


def _held_generations(
    block: Mapping[str, Any] | None, entries: str, held: Mapping[str, str] | None, limit: int,
) -> dict[str, str]:
    served = {}
    if isinstance(block, Mapping):
        served = {
            entry["domain"]: entry["generation"]
            for entry in block.get(entries) or ()
            if isinstance(entry, Mapping) and entry.get("state") in ("ready", "unchanged")
            and isinstance(entry.get("domain"), str) and isinstance(entry.get("generation"), str)
        }
        if block.get("others"):
            served = {NAMES_HELD: "named", **served}
    kept = {**served, **{domain: generation for domain, generation in (held or {}).items() if domain not in served}}
    return dict(list(kept.items())[:limit])


def _domain_generations(value: object, limit: int) -> dict[str, str]:
    """The valid entries of a profile- or register-generations map, at most `limit`. Never raises."""
    if not isinstance(value, Mapping):
        return {}
    bound = CONTINUITY_PROFILE_FIELD_MAX_CHARS
    valid = {
        domain: generation for domain, generation in value.items()
        if isinstance(domain, str) and isinstance(generation, str)
        and 0 < len(domain) <= bound and 0 < len(generation) <= bound
    }
    return dict(list(valid.items())[:limit])


def encode_continuity(
    *,
    identity: str,
    roles_hash: str,
    conventions_hash: str,
    generation: int,
    refs: Iterable[str],
    roles: Iterable[str],
    minted_ns: int | None = None,
    thread: str = "",
    thread_ns: int | None = None,
    salt: str = "",
    map_generation: str | None = None,
    method_versions: Sequence[Mapping[str, str]] = (),
    skills_generation: str | None = None,
    stance_generation: str | None = None,
    profile_generations: Mapping[str, str] | None = None,
    register_generations: Mapping[str, str] | None = None,
) -> str:
    """Base64 of the compact JSON payload. No secret, and the refs unsigned.

    The refs need no signature: each is re-checked against the serving
    state, and a forged token can at most name refs the current turn already
    reached by a contact kind — or, on a turn that only points back, refs the
    vault still holds as anchors, which is what the turn asked for.

    `minted_ns` is when the packet was served, wall clock. It is what lets a
    later referential turn tell a token that is still the latest thing that
    happened from one the user has since moved on from (`working_set.
    hot_profile`). Omitted, the token reads as it did before the field
    existed, and its refs lead the profile unconditionally.

    `thread` and `thread_ns` are the caller's conversation and when it began
    (`CONTINUITY_THREAD_BYTES`). The session key is derived from the thread
    with the sidecar's salt and the caller's audience, so a forged thread
    names at most a session of the forger's own. Its lifetime is another
    matter: nothing on the server remembers when a thread began or was last
    served, so those times are signed with `salt` (`mac`), and a token whose
    thread, times or audience no longer match reads `stale`. Without a salt
    the thread is carried unsigned and never continues.
    """
    payload = {
        "v": CONTINUITY_VERSION,
        "identity": str(identity),
        "roles_hash": str(roles_hash),
        "conventions_hash": str(conventions_hash),
        "generation": int(generation),
        "refs": sorted({str(ref) for ref in refs if str(ref)}),
        # RESERVED. The delta requires the selected roles in the token and they
        # are carried and validated, but nothing reads them back yet: continuity
        # qualifies anchors, and the roles a turn fills are re-selected from that
        # turn's own cues every time. They are here so a later tier can ask what
        # the previous turn actually looked at without a token format change —
        # deliberately kept, not dead weight to be tidied away.
        "roles": [str(role) for role in roles if str(role)],
    }
    if map_generation is not None:
        payload["map_generation"] = str(map_generation)
    if method_versions:
        payload["method_versions"] = [dict(item) for item in method_versions]
    if skills_generation:
        payload["skills_generation"] = str(skills_generation)
    if stance_generation:
        payload["stance_generation"] = str(stance_generation)
    if profile_generations:
        payload["profile_generations"] = _domain_generations(profile_generations, CONTINUITY_MAX_PROFILES)
    if register_generations:
        payload["register_generations"] = _domain_generations(register_generations, CONTINUITY_MAX_REGISTERS)
    if minted_ns is not None:
        payload["minted_ns"] = int(minted_ns)
    if thread:
        payload["thread"] = str(thread)
        if thread_ns is not None:
            payload["thread_ns"] = int(thread_ns)
        mac = working_set_heat.thread_mac(
            salt,
            identity=str(identity),
            thread=str(thread),
            thread_ns=thread_ns,
            minted_ns=minted_ns,
        )
        if mac:
            payload["mac"] = mac
    return _pack(payload)


def _pack(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    # `surrogatepass`, symmetrically with `decode_continuity`. A vault path reaches
    # Python through filesystem decoding, so a filename with invalid UTF-8 arrives
    # as a lone surrogate and strict encoding raises on it — turning one awkward
    # filename in the packet into a failed mint. The hooks' own digests already
    # take this posture. Encoding with it and decoding without would be worse than
    # either: tokens minted and then called stale, continuity lost undiagnosed.
    return (
        base64.urlsafe_b64encode(raw.encode("utf-8", "surrogatepass")).decode("ascii").rstrip("=")
    )


#: The carried blocks whose digest a token names: the capture policy and the owner's lowered domains. Each
#: is delivered once per change, under the one rule in `capture_carrier.owed`.
CARRIED_DIGESTS = ("capture_policy", "capture_scopes")


def with_capture_policy(token: str | None, digest: str, key: str = "capture_policy") -> str:
    """`token` with the digest of the carried block its holder was last handed (`key`, one of `CARRIED_DIGESTS`).

    The caller echoes the token on every call, on any transport, so the digest travels with the
    conversation and the server keeps no state for it. The digest is unsigned on purpose: a forged
    digest only withholds advice from its own holder and grants no authority. The signed thread fields are untouched. A
    token this server did not write, or one the digest would push past `CONTINUITY_MAX_CHARS`,
    comes back unchanged, and its holder is then owed the block again.
    """
    text = str(token or "").strip()
    if decode_continuity(text) is None:
        return text
    if key not in CARRIED_DIGESTS:
        raise ValueError(f"a token carries a digest for {', '.join(CARRIED_DIGESTS)}, not {key!r}")
    payload = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8", "surrogatepass"))
    payload[key] = str(digest)
    stamped = _pack(payload)
    return stamped if len(stamped) <= CONTINUITY_MAX_CHARS else text


#: The token field that attests each block: its holder is not sent that block again while the field still matches.
ATTESTED_BY_BLOCK = {  # nosemgrep: ep-word-dict -- closed wire fields of the activation reply and its token.
    "map": "map_generation", "skills": "skills_generation", "stance": "stance_generation",
    "domain_profiles": "profile_generations", "domain_registers": "register_generations",
    "task_context": "method_versions", "capture_policy": "capture_policy", "capture_scopes": "capture_scopes",
}


def without_attestations(token: str | None, blocks: Iterable[str]) -> str | None:
    """`token` without the fields that attest `blocks`, so that a later call serves those blocks again.

    For a reply that delivered a block in part or not at all. The signed thread fields are untouched. A token that
    this server did not write comes back unchanged: it attests nothing.
    """
    text = str(token or "").strip()
    fields = {ATTESTED_BY_BLOCK[name] for name in blocks if name in ATTESTED_BY_BLOCK}
    if not fields or decode_continuity(text) is None:
        return token
    payload = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8", "surrogatepass"))
    return _pack({key: value for key, value in payload.items() if key not in fields})


def decode_continuity(token: str | None) -> dict[str, Any] | None:
    """The token's fields, or `None` when it is not a token this server wrote.

    Every refusal is `None`, which the caller reports as `stale`. Nothing in here
    may raise, because the argument is attacker-chosen and the delta says an
    undecodable token is IGNORED — a token that could fail the operation instead
    would hand a stranger a switch for turning activation off.

    The exception list is wider than it looks like it needs to be, and each entry
    is a shape that got through the obvious one:

    * `ArithmeticError` — `"generation": 1e400` parses as `inf`, and `int(inf)`
      raises OverflowError, which is not a ValueError.
    * `RecursionError` — JSON nested past the interpreter's stack limit raises it
      out of `json.loads`, and it is a RuntimeError, not a ValueError.
    """
    text = str(token or "").strip()
    if not text or len(text) > CONTINUITY_MAX_CHARS:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        payload = json.loads(raw.decode("utf-8", "surrogatepass"))
    except (
        ValueError,
        binascii.Error,
        UnicodeDecodeError,
        ArithmeticError,
        RecursionError,
    ):
        return None
    if not isinstance(payload, dict) or payload.get("v") != CONTINUITY_VERSION:
        return None
    identity = payload.get("identity")
    roles_hash = payload.get("roles_hash")
    conventions_hash = payload.get("conventions_hash")
    refs = payload.get("refs")
    roles = payload.get("roles")
    if not isinstance(identity, str) or not isinstance(roles_hash, str):
        return None
    if not isinstance(conventions_hash, str):
        return None
    if not isinstance(refs, list) or not isinstance(roles, list):
        return None
    if len(refs) > CONTINUITY_MAX_REFS or len(roles) > CONTINUITY_MAX_ROLES:
        return None
    try:
        generation = int(payload.get("generation") or 0)
    except (TypeError, ValueError, ArithmeticError):
        return None
    # Optional, and never a reason to refuse: a token minted before the field
    # existed has none, and a malformed one is read as absent, which is the
    # older token's behaviour rather than a stale token's.
    minted = payload.get("minted_ns")
    minted_ns = minted if isinstance(minted, int) and not isinstance(minted, bool) and minted > 0 else None
    # The thread is optional in the same way: a token minted before it existed,
    # or carrying one of the wrong shape, simply names no thread.
    thread = payload.get("thread")
    if not isinstance(thread, str) or len(thread) > CONTINUITY_THREAD_MAX_CHARS:
        thread = ""
    started = payload.get("thread_ns")
    thread_ns = (
        started if isinstance(started, int) and not isinstance(started, bool) and started > 0 else None
    )
    mac = payload.get("mac")
    decoded = {
        "identity": identity,
        "roles_hash": roles_hash,
        "conventions_hash": conventions_hash,
        "generation": generation,
        "refs": [ref for ref in refs if isinstance(ref, str) and ref],
        "roles": [role for role in roles if isinstance(role, str) and role],
        "minted_ns": minted_ns,
        "thread": thread,
        "thread_ns": thread_ns if thread else None,
        "mac": mac if thread and isinstance(mac, str) else "",
    }
    if isinstance(payload.get("map_generation"), str):
        decoded["map_generation"] = payload["map_generation"]
    # Optional: a token minted before the skills block rode the packet holds none, and its holder is sent the catalogue.
    if isinstance(payload.get("skills_generation"), str):
        decoded["skills_generation"] = payload["skills_generation"]
    # Optional: a token minted before the stance was generation-gated holds none, and its holder is sent the stance.
    if isinstance(payload.get("stance_generation"), str):
        decoded["stance_generation"] = payload["stance_generation"]
    # Optional: a token minted before domain profiles holds none, and its holder is sent each profile it touches.
    decoded["profile_generations"] = _domain_generations(payload.get("profile_generations"), CONTINUITY_MAX_PROFILES)
    # Optional in the same way: a token minted before domain registers holds none.
    decoded["register_generations"] = _domain_generations(payload.get("register_generations"), CONTINUITY_MAX_REGISTERS)
    # Optional: a token minted before a carried block rode the packet names none.
    for carried in CARRIED_DIGESTS:
        if isinstance(payload.get(carried), str):
            decoded[carried] = payload[carried]
    methods = payload.get("method_versions")
    decoded["method_versions"] = []
    if isinstance(methods, list) and len(methods) + len(refs) <= CONTINUITY_MAX_REFS:
        # These fixed field names define read hints, never semantic vocabulary or anchor evidence.
        for item in methods:
            if isinstance(item, dict) and all(
                isinstance(item.get(key), str) and item[key] and len(item[key]) <= CONTINUITY_MAX_CHARS
                for key in ("ref", "source_ref", "source_version")
            ):
                hint = {key: item[key] for key in ("ref", "source_ref", "source_version")}
                # Only `approved` and `stale` ride a hint. A token from before approvals, or one naming a value this
                # server never writes, carries none, and the absence reads unapproved.
                held = item.get("approval")
                if held in (procedure_approval.APPROVED, procedure_approval.STALE):
                    hint["approval"] = held
                decoded["method_versions"].append(hint)
    return decoded


def continuity_minted_ns(token: str | None) -> int | None:
    """When the packet behind `token` was served, or `None` when the token
    does not say (minted before the field existed) or cannot be read. Never
    raises: the argument is a caller's string."""
    try:
        payload = decode_continuity(token)
    except Exception:  # noqa: BLE001 - a caller's string must not fail the request
        return None
    return payload.get("minted_ns") if payload else None


def read_continuity(
    token: str | None, *, identity: str, roles_hash: str, conventions_hash: str
) -> tuple[frozenset[str], str]:
    """`(refs to qualify, reported state)` for one inbound token.

    Every generation of the same index is accepted: the generation moves on every
    vault write, so a token that died on each capture would never be used. The
    refs are re-validated later, by matching against the candidates this turn
    actually produced — a ref the vault has since retired matches nothing and is
    dropped without a word.

    `conventions_hash` is checked exactly like `roles_hash`: a token minted
    under other conventions reports `stale` (`make-activation-conventions-
    vault-owned`).
    """
    if not str(token or "").strip():
        return frozenset(), CONTINUITY_ABSENT
    try:
        payload = decode_continuity(token)
    except Exception:  # noqa: BLE001 - a caller's string must not fail the request
        # Belt to the codec's braces. `decode_continuity` enumerates the shapes
        # that are known to escape a ValueError guard; this catches the next one
        # nobody has thought of yet, because the cost of getting it wrong is a
        # 500 on an argument a stranger controls, and the correct answer to any
        # unreadable token is the same single word.
        log.debug("continuity token could not be read; ignoring", exc_info=True)
        return frozenset(), CONTINUITY_STALE
    if payload is None:
        return frozenset(), CONTINUITY_STALE
    if not identity or payload["identity"] != identity:
        return frozenset(), CONTINUITY_STALE
    if payload["roles_hash"] != str(roles_hash):
        return frozenset(), CONTINUITY_STALE
    if payload["conventions_hash"] != str(conventions_hash):
        return frozenset(), CONTINUITY_STALE
    if not payload["refs"]:
        # A token that carries only its thread: the packet behind it resolved
        # nothing, so for the anchor refs it is exactly no token. Before the
        # thread existed such a packet minted no token at all.
        return frozenset(), CONTINUITY_ABSENT
    return frozenset(payload["refs"]), CONTINUITY_APPLIED


def new_thread() -> tuple[str, int]:
    """A fresh thread and when it began."""
    return secrets.token_urlsafe(CONTINUITY_THREAD_BYTES), time.time_ns()


def read_continuity_thread(
    token: str | None, *, identity: str, salt: str, now_ns: int | None = None
) -> tuple[str, int | None, str]:
    """`(thread, thread_ns, state)` for one inbound token's conversation.

    `applied` for a thread this vault's index minted for this audience that
    has not lapsed; `stale` for a token that cannot be read, was minted by
    another index, carries no valid `mac` under `salt` (unsigned, rewritten,
    or minted for another audience), or whose thread has lapsed
    (`CONTINUITY_THREAD_IDLE_NS` since the packet that carried it,
    `CONTINUITY_THREAD_MAX_NS` since it began); `absent`
    for no token, or one minted before threads existed. Only the identity is
    checked, not the registry hashes: a conventions edit changes how turns
    are read, not who is asking, so it strands no conversation. Never raises,
    and never refuses: every other answer is served as a keyless caller.
    """
    if not str(token or "").strip():
        return "", None, CONTINUITY_ABSENT
    try:
        payload = decode_continuity(token)
    except Exception:  # noqa: BLE001 - a caller's string must not fail the request
        log.debug("continuity thread could not be read; ignoring", exc_info=True)
        return "", None, CONTINUITY_STALE
    if payload is None or not identity or payload["identity"] != identity:
        return "", None, CONTINUITY_STALE
    thread = payload["thread"]
    if not thread:
        return "", None, CONTINUITY_ABSENT
    # Before the times are read at all: they are the caller's claim until the
    # MAC says the server made it.
    expected = working_set_heat.thread_mac(
        salt,
        identity=payload["identity"],
        thread=thread,
        thread_ns=payload["thread_ns"],
        minted_ns=payload["minted_ns"],
    )
    if not expected or not hmac.compare_digest(
        expected.encode("ascii"), payload["mac"].encode("utf-8", "surrogatepass")
    ):
        return "", None, CONTINUITY_STALE
    now = time.time_ns() if now_ns is None else int(now_ns)
    served = payload["minted_ns"]
    started = payload["thread_ns"] or served
    if served is None or now - served > CONTINUITY_THREAD_IDLE_NS:
        return "", None, CONTINUITY_STALE
    if started is None or now - started > CONTINUITY_THREAD_MAX_NS:
        return "", None, CONTINUITY_STALE
    return thread, started, CONTINUITY_APPLIED


#: The anchor statuses a token carries forward: what the packet served.
MINTED_STATUSES = frozenset({"resolved", working_set_resolve.RETRIEVAL_CARRIED_STATUS})
_MINTED_STATUSES = MINTED_STATUSES


def _conversation_only(item: Mapping[str, Any]) -> bool:
    """An anchor that resolved only because the earlier conversation named it.

    The token never encodes one, or a carried anchor: a conversation that
    dropped its signal then degrades to today's behaviour, and nothing is
    laundered into durable client state. An anchor that also resolves without
    `conversation` is the turn's own and is minted as ever.
    """
    if item.get("origin") == "conversation":
        return True
    evidence = frozenset(str(kind) for kind in item.get("evidence") or ())
    if "conversation" not in evidence:
        return False
    return working_set_resolve._status_for_evidence(evidence - {"conversation"}) != "resolved"


def mint_continuity(
    packet: Mapping[str, Any],
    *,
    identity: str,
    thread: str = "",
    thread_ns: int | None = None,
    salt: str = "",
) -> str:
    """The token for a packet AS SERVED, or `""` when there is nothing to carry.

    With a `thread`, every packet carries one — an abstention too, with no
    refs — so a caller that supplies no session key keeps its conversation
    across a turn that resolved nothing. The refs follow the rules below
    whatever the thread: an abstained packet names none.

    The caller passes the packet the guard returned, which is the whole point:
    an anchor the guard removed is not in `anchors[]`, so it cannot reach the
    token, and the next turn cannot be handed back a ref this audience may not
    see as if the server had found it.

    Only `resolved` anchors, never `partial` ones. `anchors[]` also lists a
    turn's `partial` candidates, purely so the agent can see them; a candidate
    merely LISTED is not evidence this conversation is about it, and carrying
    its ref forward would let a later turn's `continuity` qualifier alone
    promote a candidate no turn ever resolved -- exactly the widening the
    resolver's soundness rule exists to stop.

    A carried page (`retrieval_carried`) is minted too: it is the one page
    the packet served, not a listed candidate, and "continue" after it can
    only resume it if the token names it. Its ref is its path, which is what
    the hot profile resumes as a page referent; a later turn's `continuity` still
    only qualifies an anchor that turn reached.

    `salt` signs the thread and its times (`encode_continuity`).
    """
    if not identity:
        return ""
    anchors = [
        item
        for item in (() if packet.get("abstained") else packet.get("anchors") or ())
        if isinstance(item, Mapping)
        and item.get("status") in _MINTED_STATUSES
        and not _conversation_only(item)
    ]
    refs = [str(item.get("ref") or "") for item in anchors]
    refs = [ref for ref in refs if ref]
    if not refs and not thread:
        return ""
    generation = packet.get("generation")
    generation = generation if isinstance(generation, Mapping) else {}
    roles = [
        str(role.get("id") or "") for role in packet.get("roles") or () if isinstance(role, Mapping)
    ]
    # The mint cannot raise. It runs at the very end of a read that has already
    # succeeded and crossed the egress guard, so anything that fails here must
    # cost the turn its token and nothing else: a packet the caller has earned
    # must not be lost to the encoding of a ref.
    try:
        token = encode_continuity(
            identity=identity,
            roles_hash=str(generation.get("roles_hash") or ""),
            conventions_hash=str(generation.get("conventions_hash") or ""),
            # A token naming no ref names no generation either: nothing is
            # re-validated against it, and an abstention's packet is not one
            # the guard decided.
            generation=int(generation.get("index_generation") or 0) if refs else 0,
            refs=refs,
            roles=[role for role in roles if role] if refs else [],
            minted_ns=time.time_ns(),
            thread=thread,
            thread_ns=thread_ns,
            salt=salt,
        )
        return token if decode_continuity(token) is not None else ""
    except Exception:  # noqa: BLE001 - a token is an optimisation, never a promise
        log.debug("continuity token could not be minted; serving without", exc_info=True)
        return ""


def visible_continuity_refs(
    vault_root: Path,
    rows: Sequence[Any],
    refs: frozenset[str],
    *,
    purpose: str | None = None,
) -> frozenset[str]:
    """The refs of a valid token that name something the CURRENT principal
    may see: an index row, by its reported ref or its path, or an eligible
    compiled page (`working_set._eligible_agent_page`), whose page the
    release plane releases to this audience (`egress.quick_page_visible`).

    Every other ref is dropped here — one naming nothing, one naming raw
    material or a retired page, and one naming a page this audience may not
    see — before the cache key and the compile are derived from them, so a
    withheld ref and a missing one reach everything downstream as the same
    nothing. Decided before the compile rather than inside it because the
    packet cache is not keyed on the principal: a visibility decision made
    inside a compiled packet would be served to the next audience that
    passes the same token. The token itself is still passed, and still
    leads the hot profile when every ref went (`continuity_passed`), exactly
    as a token naming nothing does.

    Bounded by the token's own refs (at most `CONTINUITY_MAX_REFS`), each
    checked against the rows the request already holds and, failing that,
    one cached page read; the release decision is the one the guard reuses.
    """
    if not refs:
        return frozenset()
    from .governance import egress

    kept: set[str] = set()
    for ref in refs:
        named = frozenset({ref})
        paths = [
            str(row.path)
            for row in rows
            if getattr(row, "path", "") and working_set_resolve.names_row(named, row)
        ]
        if not paths:
            page = working_set._eligible_agent_page(vault_root, ref)
            paths = [page] if page is not None else []
        if paths and all(
            egress.quick_page_visible(vault_root, path, purpose=purpose) for path in paths
        ):
            kept.add(ref)
    return frozenset(kept)


#: How many of the workspace's other released threads a request considers.
#: The persisted session table bounds the candidates; each candidate's release
#: decisions are bounded separately by `CONTINUITY_MAX_REFS`.
VISIBLE_WORKSPACE_MARKS = 8



#: `visible_marks` was handed no release decision and takes its own.
_UNDECIDED = object()


def _heat_release_filter(
    vault_root: Path, profile: working_set_heat.HeatProfile, *, purpose: str | None = None
) -> Callable[[str], bool] | None:
    """The request's one release decision for heat, or `None` when every page
    `profile` ranks or marks is released (a vault that withholds nothing)."""
    from .governance import egress

    pages = [*profile.all_rows, *(path for mark in profile.sessions.values() for path in mark.paths)]
    try:
        return egress.page_release_filter(vault_root, purpose=purpose, pages=pages)
    except Exception:  # noqa: BLE001 - undecidable is not released
        log.warning("heat release decision unavailable; releasing nothing", exc_info=True)
        return lambda _path: False



def visible_marks(
    vault_root: Path,
    profile: working_set_heat.HeatProfile,
    attribution: working_set_heat.Attribution | None,
    *,
    purpose: str | None = None,

    released: Callable[[str], bool] | None | object = _UNDECIDED,

) -> dict[str, working_set_heat.SessionMark]:
    """The served threads this caller's tiers may rank, each page of them one
    this audience may see (ruling S5-1).

    Decided before the cache key and the compile, for the reason
    `visible_continuity_refs` is: the packet cache is not keyed on the
    principal, so a visibility decision made inside a compiled packet would be
    served to the next audience. A withheld page and a missing one reach the
    ranking as the same nothing. Only the caller's own session and the

    workspace's newest `VISIBLE_WORKSPACE_MARKS` sessions with released pages
    enter ranking, with at most `CONTINUITY_MAX_REFS` pages checked per
    candidate; a caller with no keys ranks
    no thread at all. `released` is the request's one release decision
    (`egress.page_release_filter`, `None` when every page is released): the
    policy is loaded once for every page, never once per page (review F7).

    """
    who = attribution or working_set_heat.Attribution()
    if not who.session and not who.workspace:
        return {}
    wanted = [profile.sessions[who.session]] if who.session in profile.sessions else []
    if who.workspace:
        wanted += sorted(
            (
                mark
                for key, mark in profile.sessions.items()
                if key != who.session and mark.workspace == who.workspace and mark.paths
            ),
            key=lambda mark: (-mark.seen_ns, mark.session),
        )

    if released is _UNDECIDED:
        from .governance import egress

        released = egress.page_release_filter(
            vault_root, purpose=purpose, pages=[path for mark in wanted for path in mark.paths]
        ) if wanted else None

    out: dict[str, working_set_heat.SessionMark] = {}
    workspace_marks = 0
    for mark in wanted:
        if mark.session != who.session and workspace_marks >= VISIBLE_WORKSPACE_MARKS:
            break
        kept = tuple(
            path

            for path in mark.paths[:CONTINUITY_MAX_REFS]
            if released is None or released(path)  # type: ignore[operator]

        )
        if mark.session != who.session:
            if released is not None and not kept:
                continue
            workspace_marks += 1
        out[mark.session] = mark._replace(paths=kept)
    return out


def reset_caches_for_tests(*, packets_only: bool = False) -> None:
    """Drop the packet cache, any in-flight build marker, and the manifests the
    index published for request threads, or only packets for warm measurements."""
    with _CACHE_LOCK:
        _PACKET_CACHE.clear()
        if packets_only:
            return
        _BUILDS.clear()
        _BUILD_SHUTDOWNS.clear()
        _PENDING.clear()
        _RUNNING.clear()
        _JOB_ENDS.clear()
        _TAKEN_STAMPS.clear()
        _INDEX_BUILDS.clear()
        _REEMBED_SCHEDULED.clear()
        _INLINE_LOCKS.clear()
        _STAMP_CHECKPOINTS.clear()
    working_set_index.reset_collection_manifests_for_tests()


def ensure_index(
    vault_root: Path,
    *,
    freshness_stamp: str = "",
    recall_checkpoint: freshness.RecallFreshnessCheckpoint | None = None,
    visible: Callable[[str], bool] | None = None,
    registry_visible: bool = True,
    warm_wait: Callable[[], float] | None = None,
    abstains_on_lag: bool = False,
) -> tuple[str, working_set_index.WorkingSetIndex | None, bool]:
    """Return a usable, current index — or say why there is not one yet.

    `warm_wait` gives the seconds a cold process may wait for its identity inventory before it
    answers warming. Only the recall turn passes one. A pinned store request can use the
    index during promotion, with the regular freshness and disclosure checks still in force.

    The third element is `index_stale`: True when the catalogue is behind the
    request's freshness key and this runtime could not bring it forward inside
    the request. The packet then SAYS so rather than implying it was built from
    the current vault state.

    `recall_checkpoint` is the registry checkpoint `freshness_stamp` was derived
    from. For a reader other than the owner (`visible` given), a catalogue that
    is behind only by pages that reader may not see is not stale for it. A
    project-registry edit is no page, so it stays a lag for every such reader
    unless its view omits what the registry defines (`registry_visible=False`).
    `abstains_on_lag` says that reader answers warming while it lags, so the
    background build it schedules for that lag starts without waiting out its gap.
    """
    if working_set_index.disabled():
        return DISABLED, None, False
    root = Path(vault_root)
    if recall_checkpoint is not None and freshness_stamp:
        _remember_stamp(root, freshness_stamp, recall_checkpoint)
    index = working_set_index.WorkingSetIndex(root)
    if not index.available():
        return DISABLED, None, False
    if _managed():
        from . import reserved_paths
        from .vault_store import read as store_read

        with call_spans.span("working_set.readiness.identity"):
            if not reserved_paths.identity_catalogue_ready(root):
                reserved_paths.schedule_identity_catalogue_warm(root)
                store_serves = (reserved_paths.identity_projection_wait(root) > 0
                                and store_read.request_memo(root) is not None)
                if not store_serves and (
                    warm_wait is None or not reserved_paths.await_identity_catalogue_warm(root, warm_wait())
                ):
                    build_record.note_warming(
                        build_record.WAITING_ON_IDENTITY_INVENTORY, reserved_paths.identity_catalogue_warm_state(root)
                    )
                    return WARMING, None, False
    with call_spans.span("working_set.readiness.anchors"):
        readable = index.readable()
        anchored = readable and bool(index.anchors())
    if not readable:
        return UNAVAILABLE, None, False
    if not anchored and _managed():
        with call_spans.span("working_set.readiness.first_build"):
            anchored = build_and_wait(
                root, partial(_schedule_build, root, freshness_stamp=freshness_stamp, cold=True),
                lambda: bool(index.anchors()), warm_wait() if warm_wait is not None else 0.0,
            )
        if not anchored:
            build_record.note_warming(build_record.WAITING_ON_ACTIVATION_INDEX, background_build_state(root))
            return WARMING, None, False
    if not anchored:
        with _inline_lock(root.absolute()):
            # Re-check under the lock: the thread that held it may have built the
            # catalogue while this one waited, and rebuilding on top of that would
            # pay for the walk twice and bump the generation for nothing.
            if not index.anchors():
                try:
                    index.rebuild(freshness_stamp=freshness_stamp)
                except Exception:  # noqa: BLE001 - a failed build abstains, never breaks a read
                    log.warning("activation index inline build failed", exc_info=True)
                    return UNAVAILABLE, None, False
        return READY, index, False
    from . import project_keys

    with call_spans.span("working_set.readiness.registry"):
        registry_changed = (
            index.project_registry_hash() != project_keys.load_project_registry(root).content_hash
        )
        # The slot's own jobs follow a build, and a plan that it could not read whole stays behind. If they asked for the
        # next build, or waited for it, the slot would build without end and no map would be made. A recall asks.
        plans = frozenset() if _in_slot(root) else _plans_behind(index)
        # None of these moves the freshness key, so a build that records this request's key can have missed them.
        beyond_key = (
            registry_changed
            or _store_readable_again(root, index)
            # A build that could not read the store's collections is asked for again only once it can.
            or bool(plans and not index.store_unread())
        )
        moved = beyond_key or (freshness_stamp and index.freshness_stamp() != freshness_stamp)
        # Plans that could not be compared are told as behind: nothing says that they stand as the index has them.
        plans_lag = plans is None or (
            bool(plans) and (visible is None or not view_lag.plans_only_withheld(root, index, plans, visible)))
    if moved:
        built_at, entry = index.built_at()
        # A managed refresh never lands inside the request, so its reader's lag is decided before it is scheduled:
        # a reader that answers warming on the lag has nothing to serve until that build lands.
        lags = None
        if visible is not None and _managed():
            lags = plans_lag or _view_lags(
                root, built_at, entry, freshness_stamp, registry_changed and registry_visible, visible)
        with call_spans.span("working_set.readiness.refresh"):
            refreshed = refresh_index(
                index, freshness_stamp=freshness_stamp, cold=abstains_on_lag and bool(lags), live=beyond_key)
        if not refreshed and visible is not None:
            if lags is None:
                lags = plans_lag or _view_lags(
                    root, built_at, entry, freshness_stamp, registry_changed and registry_visible, visible)
            return READY, index, lags
        return READY, index, not refreshed or plans is None
    if _managed():
        _schedule_reembed(root, index, freshness_stamp=freshness_stamp)
    return READY, index, plans_lag


def _in_slot(root: Path) -> bool:
    """Whether this thread is the one that runs the vault's background builds."""
    with _CACHE_LOCK:
        return _BUILDS.get(root.absolute()) is threading.current_thread()


def _plans_behind(index: working_set_index.WorkingSetIndex) -> frozenset[str] | None:
    """The Planning collections whose items the catalogue has not followed yet (`WorkingSetIndex.plans_behind`).

    None when they could not be compared. That is no lag that a pass repairs, so it asks for none.
    """
    try:
        return index.plans_behind()
    except Exception:  # noqa: BLE001 - the reply then says that it may be behind, and names no item it cannot compare
        log.warning("the Planning collections could not be compared with the activation index", exc_info=True)
        return None


def _store_readable_again(root: Path, index: working_set_index.WorkingSetIndex) -> bool:
    """Whether the catalogue missed store collections that this process can now read.

    The build that missed them recorded its freshness stamp all the same, so the first request after a writer
    is admitted builds once more; a host that never gets a writer never rebuilds for it.
    """
    if not index.store_unread():
        return False
    from .collection_store import runtime as store_runtime

    return store_runtime.writer_admitted(root)


#: The registry checkpoint each freshness stamp was derived from, oldest first.
#: The catalogue records only the stamp it was built at, a digest, so the paths
#: changed since that build cannot be read from it. The request that computed
#: a stamp knows its checkpoint, and a build records a stamp that a request
#: computed. A stamp that is not here (after a restart, or evicted) leaves the
#: lag unknown, and an unknown lag is reported.
_STAMP_CHECKPOINTS: OrderedDict[tuple[str, str], freshness.RecallFreshnessCheckpoint] = OrderedDict()
#: PROVISIONAL: the stamps a build can still hold while requests move on. A
#: busy vault computes a new stamp per write, and a build outlives a few.
STAMP_CHECKPOINT_LIMIT = 64


def _remember_stamp(
    root: Path, stamp: str, checkpoint: freshness.RecallFreshnessCheckpoint
) -> None:
    key = (str(root.absolute()), stamp)
    with _CACHE_LOCK:
        _STAMP_CHECKPOINTS[key] = checkpoint
        _STAMP_CHECKPOINTS.move_to_end(key)
        while len(_STAMP_CHECKPOINTS) > STAMP_CHECKPOINT_LIMIT:
            _STAMP_CHECKPOINTS.popitem(last=False)


def _view_lags(
    root: Path, built_at: str, entry: str, freshness_stamp: str, registry_lag: bool, visible: Callable[[str], bool]
) -> bool:
    """Whether a restricted reader sees an index built at `built_at` as behind `freshness_stamp`.

    The anchors packet serves the path-less project anchors to every reader (`anchor_visible`), so only a
    caller that omits them may ignore a project-registry edit: `registry_lag` says whether this one may not.
    """
    pages_moved = bool(freshness_stamp) and built_at != freshness_stamp
    return registry_lag or (pages_moved and not lag_is_withheld(root, built_at, visible, entry=entry))


def lag_is_withheld(
    root: Path, built_at: str, visible: Callable[[str], bool], *, entry: str | None = None
) -> bool:
    """Whether a catalogue built at `built_at` is behind only by pages `visible` rejects.

    An unknown stamp leaves the lag unknown, and an unknown lag is reported. A store's own change log names the pages
    since any state that a build recorded, with the log's `entry` beside it (None for a state that this request read).
    """
    from .vault_store import read as store_read

    if store_read.recorded_revision(built_at) is not None:
        return view_lag.store_lag_only_withheld(root, built_at, entry, visible)
    with _CACHE_LOCK:
        built = _STAMP_CHECKPOINTS.get((str(root.absolute()), built_at))
    return view_lag.recall_lag_only_withheld(root, "kb", built, visible)


#: (vault, fingerprint) pairs a re-embed was already scheduled for in this process.
_REEMBED_SCHEDULED: set[tuple[str, str]] = set()


def _schedule_reembed(
    root: Path, index: working_set_index.WorkingSetIndex, *, freshness_stamp: str = ""
) -> None:
    """Schedule one background build when the resident activation encoder has
    no vectors in the index: it changed, or its first build found it cold.

    The vault may not change for days, and an inline pass never re-embeds
    under a new encoder, so without this the semantic evidence would read
    `absent` until the next write. Once per vault and fingerprint per process:
    a build that cannot embed is not retried on every request.
    """
    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        return
    try:
        from . import embeddings

        resident = embeddings.activation_fingerprint()
        if resident is None or index.vector_fingerprint() == resident:
            return
    except Exception:  # noqa: BLE001 - the vector lane is optional by contract
        log.debug("activation encoder state unavailable", exc_info=True)
        return
    key = (str(root.absolute()), resident)
    with _CACHE_LOCK:
        if key in _REEMBED_SCHEDULED:
            return
        _REEMBED_SCHEDULED.add(key)
    _schedule_build(root, freshness_stamp=freshness_stamp, live=True)


#: The most query units (a spaced word, or an unspaced run) the lexical
#: stage asks the catalogue about, rarest first. PROVISIONAL: a long turn's
#: head of distinctive words is what names a page, and the whole turn made
#: the stage cost 3.2-4.3 s on long live turns. Re-measure, don't hand-tune.
ACTIVATION_LEXICAL_MAX_TERMS = 12
#: The most stems those units carry into the MATCH: the dense side's own size
#: of one reading (`turn_pieces.PIECE_TOKENS`). Only unspaced runs come near
#: it; a spaced word is one stem.
ACTIVATION_LEXICAL_MAX_STEMS = 40
#: On a turn with more units than `ACTIVATION_LEXICAL_MAX_TERMS`, a unit on
#: more than this share of the knowledge base's pages is a near-stopword for
#: this corpus and is not asked about. PROVISIONAL.
ACTIVATION_LEXICAL_COMMON_FRACTION = 0.1
#: The smallest catalogue that share is believed on; below it every unit
#: competes on rarity alone. PROVISIONAL, and the carry's own floor
#: (`working_set.RETRIEVAL_CARRY_MIN_PAGES`) for the same reason.
ACTIVATION_LEXICAL_COMMON_MIN_PAGES = 100


def lexical_term_budget(turn: str = ""):
    """The activation lexical stage's `lexstore.QueryTermBudget`.

    `turn` is the message whose content words are asked for. One that is read in pieces keeps a share of the
    units for its last and its first piece; for a shorter one the budget is the same without it.
    """
    from . import lexstore

    return lexstore.QueryTermBudget(
        max_units=ACTIVATION_LEXICAL_MAX_TERMS,
        max_stems=ACTIVATION_LEXICAL_MAX_STEMS,
        common_fraction=ACTIVATION_LEXICAL_COMMON_FRACTION,
        common_min_pages=ACTIVATION_LEXICAL_COMMON_MIN_PAGES,
        ends=_end_units(turn),
    )


def _end_units(turn: str) -> tuple[int, int]:
    """How many query units the first and the last piece of `turn` hold, `(0, 0)` for a message of one piece."""
    from . import bm25

    texts = turn_pieces.split(turn).texts
    if len(texts) < 2:
        return 0, 0
    last, first = (len(bm25.token_units(content_words(text), query=True)) for text in texts[:2])
    return first, last


def material_term_budget(turn: str = ""):
    """Bound relevant-claim lookup independently of anchor resolution.

    A long turn may discuss several admitted contexts. The resolver's small
    query is not enough to retain their useful claims; the same tokenizer and
    ranker can consume a larger finite query without widening admission or the
    packet. Extra stems leave room for unspaced runs beside spaced topics.
    """
    budget = lexical_term_budget(turn)
    return replace(budget, max_units=96, max_stems=128, common_after_units=budget.max_units)


def pin_lexical_checkpoint(
    vault_root: Path, snapshot, visible: Callable[[str], bool] | None
) -> freshness.RecallFreshnessCheckpoint:
    """Decide, once for the request, the checkpoint every lexical read of it uses.

    The request's recall checkpoint, except for a restricted reader (`visible`
    given) whose catalogue trails it only by pages that reader may not see
    (`view_lag`): that catalogue holds every page the reader may see as it is
    now, so the reader is served at the checkpoint the catalogue published. The
    lexical lane, its dependence check and the role lanes then read one
    checkpoint, with no second readiness call to race a repair. The owner
    (`visible` None), a catalogue at the request's checkpoint and any other
    lag keep the request's checkpoint and its readiness gate.

    A deleted page that the catalogue still holds is withheld from this
    reader only where its own earlier verdict proves it (`view_lag.withheld_lag`).
    The request's `egress.proven_withheld_scope` records those pages, so every
    reader view built after this rejects them: no lane may rank a row on text
    the reader was never shown. A request with no scope to hold a non-empty set
    keeps its own checkpoint.

    The repair of the lag is requested when the request ends
    (`defer_index_refreshes`), because a catalogue that converged mid-request
    would leave later lanes reading a checkpoint that is no longer current.
    The release decision on each hit stays per request, on the live file.

    Inside `request_catalogue_view` the decided checkpoint also binds the
    request's read view, and a view the request already holds is the
    catalogue state the decision compares against.
    """
    request = snapshot.recall_checkpoint("kb")
    from . import lexstore

    # A store-mode vault's rows are current at the request's snapshot: no published lag to bridge.
    if lexstore.store_rows_serve(vault_root):
        return request
    decided = _decide_lexical_checkpoint(vault_root, snapshot, visible, request)
    if _retains_lexical_catalogue(vault_root):
        lexstore.retain_request_view(vault_root, decided)
    return decided


def _decide_lexical_checkpoint(
    vault_root: Path, snapshot, visible: Callable[[str], bool] | None,
    request: freshness.RecallFreshnessCheckpoint,
) -> freshness.RecallFreshnessCheckpoint:
    """`pin_lexical_checkpoint`'s decision for a vault whose catalogue is file-built."""
    from . import lexstore

    if visible is None:
        return request
    from .governance import egress

    try:
        published = lexstore.request_view_checkpoint(vault_root)
        if published is None:
            published = lexstore.get_store(vault_root).published_recall_checkpoint("kb")
        # The catalogue's own comparison of what a checkpoint serves: corpus and admission policy.
        if published is None or (
            lexstore.checkpoint_state(published) == lexstore.checkpoint_state(request)
        ):
            return request
        held = view_lag.recall_withheld_lag(vault_root, "kb", published, visible)
    except Exception:  # noqa: BLE001 - a lag that cannot be decided counts as visible, as in `only_withheld`
        log.debug("lexical lag undecidable; serving the request checkpoint", exc_info=True)
        return request
    if held is None or not egress.pin_proven_withheld(held):
        return request
    snapshot.pin_lexical_checkpoint("kb", published)
    _defer_lexical_repair(vault_root)
    return published


def _retains_lexical_catalogue(vault_root: Path) -> bool:
    """Whether this request's lexical reads retain the file-built catalogue's SQL snapshot.

    A managed reader with event indexes on and the SQL backend does. The `python` backend reads no catalogue,
    and a store-mode vault's snapshot is the request's selection already.
    """
    from . import lexstore

    return (
        _managed() and freshness.event_indexes_enabled() and lexstore.backend() != "python"
        and not lexstore.store_rows_serve(vault_root)
    )


@contextmanager
def request_catalogue_view(vault_root: Path, snapshot) -> Iterator[None]:
    """Let the request's exact catalogue reads read one snapshot at its lexical checkpoint.

    Another write can publish to the catalogue while the request runs. A read at the request's checkpoint
    would then find the catalogue past it and answer stale, so a lane would lose what it holds. The view binds
    only at the request's checkpoint (`lexstore.retain_request_view`); `pin_lexical_checkpoint` binds it at the
    pinned one when this first bind found another state. A lag the view showed is repaired after it closes.
    """
    from . import lexstore

    with lexstore.request_catalog_view(vault_root, lag_dispatch=_defer_lexical_repair):
        if snapshot is not None and _retains_lexical_catalogue(vault_root):
            lexstore.retain_request_view(vault_root, snapshot.lexical_checkpoint("kb"))
        yield


@contextmanager
def lexical_selection_scope(
    vault_root: Path, recall_checkpoint: freshness.RecallFreshnessCheckpoint | None,
    *, restricted: bool = False, purpose: str | None = None,
) -> Iterator[freshness.RecallFreshnessCheckpoint | None]:
    """Retain lexical reads, bridging only changes withheld from the current caller."""
    from . import lexstore

    if recall_checkpoint is None or not _retains_lexical_catalogue(vault_root):
        yield recall_checkpoint
        return
    with (
        lexstore.admitted_catalog_scope(vault_root),
        lexstore.catalog_selection_scope(
            vault_root, lag_dispatch=_defer_lexical_repair, borrow_request_view=True,
        ) as selection,
    ):
        captured = None if selection is None else selection.checkpoints.get("kb")
        if not restricted or captured is None or (
            captured.instance_id == recall_checkpoint.instance_id
            and captured.generation <= recall_checkpoint.generation
        ):
            # Equal or older catalogues keep their existing readiness and partial-lane outcomes.
            yield recall_checkpoint
            return
        from . import find as find_module
        from .governance import egress, policy

        def prove() -> None:
            # Re-prove both views on live authority; earlier verdicts cannot authorize a rebase.
            with policy.outside_request_policy_snapshot():
                visible = egress.visible_page_filter(
                    vault_root, purpose=purpose, withheld=frozenset(),
                )
                request_held = captured_held = None
                if visible is not None:
                    request_held = view_lag.recall_withheld_lag(
                        vault_root, "kb", recall_checkpoint, visible,
                    )
                    captured_held = view_lag.recall_withheld_lag(
                        vault_root, "kb", captured, visible,
                    )
                if (request_held is None or captured_held is None
                        or not egress.pin_proven_withheld(request_held | captured_held)):
                    raise find_module.RetrievalIndexWarming(site="catalog_outcome")

        prove()
        yield captured
        prove()


def lexical_evidence(
    vault_root: Path,
    turn: str,
    rows,
    *,
    limit: int,
    freshness=None,
    recall_checkpoint=None,
    selection: dict | None = None,
    query_context=None,
):
    """Rank only anchor pages in the maintained full-page text index.

    This is own-page retrieval evidence, not a second vote for title overlap.
    Unavailable FTS never falls back to a corpus walk or foreground repair.

    The state is the catalogue's readiness at `recall_checkpoint`. A catalogue
    that trails it serves no hits and reads as it is. A restricted reader's
    request names the checkpoint it can be served (`pin_lexical_checkpoint`).

    Bounded on any turn: at most `ACTIVATION_LEXICAL_MAX_TERMS` of the
    turn's units, the rarest in the knowledge base, carrying at most
    `ACTIVATION_LEXICAL_MAX_STEMS` stems, reach the MATCH (see
    `lexical_term_budget`); ranking and corroboration then read every row
    they match. `selection`, when given, receives how many units were kept
    and dropped — counts only, never the turn's words.

    `query_context` (`request_admission`), when given, chooses the units and
    ranks on the pages it admits, so a page it withholds moves no statistic.
    Without it the catalogue's own statistics apply.
    """
    from . import find_types

    by_path = {row.path: row for row in rows if row.path}
    if not by_path:
        return [], "available"
    turn = working_set_index.subject_text(turn)
    try:
        with lexical_selection_scope(vault_root, recall_checkpoint):
            result = _lexical_query(
                vault_root,
                turn,
                set(by_path),
                limit=limit,
                freshness=freshness,
                recall_checkpoint=recall_checkpoint,
                selection=selection,
                query_context=query_context,
            )
        if not result.readiness.complete:
            return [], result.readiness.status
        hits = [
            find_types.Hit(
                path=path,
                type=None,
                scope=None,
                title=by_path[path].title,
                updated="",
                excerpt="",
                bm25_rank=rank,
            )
            for rank, (path, _score) in enumerate(result.value or (), 1)
            if path in by_path
        ]
        return hits, "available"
    except Exception:  # noqa: BLE001 - one optional evidence lane
        log.debug("activation lexical evidence unavailable", exc_info=True)
        return [], "unavailable"


def _lexical_query(
    vault_root: Path,
    words: str,
    paths: set[str],
    *,
    limit: int,
    freshness=None,
    recall_checkpoint=None,
    selection: dict | None = None,
    excluded_corroboration_stems: frozenset[str] | None = None,
    query_context=None,
):
    """The activation lexical query: `paths` ranked by the content words of
    `words`, each hit matching at least two distinct content units.
    Units containing `excluded_corroboration_stems` cannot corroborate.
    `query_context` admits and ranks as in `lexical_evidence`."""
    from . import lexstore

    # A full-page match on the same single name word is not a second fact.
    # Require two distinct content units (words or unspaced runs); exact
    # aliases still resolve alone.
    return lexstore.search_bm25_result(
        vault_root,
        content_words(words),
        min(limit, len(paths)),
        scope="kb",
        freshness=freshness,
        allowed_paths=paths,
        allow_delta=False,
        min_matched_terms=2,
        recall_checkpoint=recall_checkpoint,
        term_budget=lexical_term_budget(words),
        term_selection=selection,
        excluded_corroboration_stems=excluded_corroboration_stems,
        query_context=query_context,
    )


def lexical_hits_without(
    vault_root: Path,
    turn: str,
    pages: frozenset[str],
    left_out: frozenset[str],
    *,
    freshness=None,
    recall_checkpoint=None,
    query_context=None,
) -> frozenset[str]:
    """Which of `pages` the activation lexical query still reaches for `turn`
    when the stems of the `left_out` words are not counted
    (`working_set_resolve.candidates_for`'s dependence check).
    `query_context` is the first pass's (`lexical_evidence`).

    Stems, not spellings: the lane matches by stem, so "hedging" and "hedged"
    bring "hedge" back unless its stem is what is left out. The query keeps
    the first pass's budget and unit grouping: a word or unspaced run counts
    once, and a run needs a strict majority of its content stems. A unit
    containing a left-out stem cannot corroborate.
    Empty when the catalogue cannot answer: the anchors then stay leads, as
    they do when nothing is asked.
    """
    from . import bm25 as bm25_module

    turn = working_set_index.subject_text(turn)
    dropped = frozenset(bm25_module.tokenize(" ".join(left_out), query=True))
    if not pages:
        return frozenset()
    try:
        result = _lexical_query(
            vault_root,
            turn,
            set(pages),
            limit=len(pages),
            freshness=freshness,
            recall_checkpoint=recall_checkpoint,
            excluded_corroboration_stems=dropped,
            query_context=query_context,
        )
    except Exception:  # noqa: BLE001 - one optional evidence lane
        log.debug("activation lexical dependence check unavailable", exc_info=True)
        return frozenset()
    if not result.readiness.complete:
        return frozenset()
    return frozenset(path for path, _score in result.value or ()) & pages


#: The floor on how many scored hits the carry recall asks for. The real
#: number is `working_set.carry_fetch_size(pages)`, which grows with the
#: corpus so the window stays wider than the rarity gate can admit; this
#: name is the default for a caller that has no page count in hand.
RETRIEVAL_CARRY_LIMIT = working_set.RETRIEVAL_CARRY_FETCH
#: Knowledge-base folders holding raw captured material rather than compiled
#: conclusions. Read off `working_set_index` rather than restated here: that
#: module already refuses to make an anchor of anything inside them, for the
#: same reason this refuses to carry one, and two spellings of "raw material"
#: would be one spelling too many.
CARRY_EXCLUDED_FOLDERS: frozenset[str] = working_set_index._RAW_MATERIAL_FOLDERS


def _is_raw_material(path: str) -> bool:
    """Is `path` a captured source or a preserved piece of evidence?

    A carried packet serves compiled conclusions. A source is what a
    conclusion was drawn FROM and evidence is what one is checked AGAINST;
    serving either as though it were durable memory is exactly the step the
    compile stage exists to stand between.

    Matched the SAME way `working_set_index` matches it — the first segment
    under the knowledge-base folder — so an ordinary note folder someone
    happened to name `Sources` is not caught by it and the two modules cannot
    disagree about what raw material is. Backslashes are folded first, so a
    row written on Windows is recognised too.
    """
    from .kbdir import managed_relative

    inside = managed_relative(str(path).replace("\\", "/"))
    return inside.split("/", 1)[0] in CARRY_EXCLUDED_FOLDERS


def _is_navigation_page(path: str) -> bool:
    """Is `path` an `index.md` or `log.md`, at any directory level?

    The same predicate the recent-context block and the find corpus use
    (`find_corpus.NAVIGATION_BASENAMES`), so the modules cannot disagree
    about what navigation is. A navigation page lists the titles of the
    pages it navigates to, so it matches any turn that names one of them by
    its title — it is never itself the page a turn named.
    """
    from . import find_corpus

    name = str(path).replace("\\", "/").rsplit("/", 1)[-1]
    return name.casefold() in find_corpus.NAVIGATION_BASENAMES


def content_words(turn: str) -> str:
    """The turn's own content WORDS, unstemmed, stopwords dropped.

    What the ranking query is given. `search_bm25_result` tokenises and
    stems whatever it receives, so it must receive words: handing it stems
    stems them a SECOND time, and Snowball does not settle in one pass —
    237 of 6,225 words in this repository change again ("collapse" ->
    "collaps" -> "collap"), and the MATCH is then issued for terms no page
    contains.
    """
    return " ".join(
        token
        for token in working_set_index.tokens_of(working_set_index.normalize(turn))
        if token not in working_set_index.STOPWORDS
    )


def content_stems(turn: str) -> tuple[str, ...]:
    """The turn's own content stems, in order, deduplicated.

    The SAME normalisation, stopword filter and stemmer the catalogue
    indexed its pages with, so a frequency measured here and a page ranked
    there are talking about the same word. Used for the rarity lookup and
    the corroboration list, which compare against the catalogue's STORED
    stems directly; never for the ranking query, which stems what it is
    given (see `content_words`). Query side: an accented word is its surface
    form only, so rarity is read on what the turn wrote, not on the folded
    variant the index also stores.
    """
    from . import bm25 as bm25_module

    return tuple(dict.fromkeys(bm25_module.tokenize(content_words(turn), query=True)))


def pairable_stems(turn: str) -> tuple[str, ...]:
    """`content_stems` without the stems of unspaced runs, which never pair
    (see `adjacent_rare_pairs`), so the carry never pays a rarity lookup for
    them."""
    from . import bm25 as bm25_module

    return tuple(
        dict.fromkeys(
            stem
            for unit in bm25_module.token_units(content_words(turn), query=True)
            if not unit.run
            for stem in unit.stems
        )
    )


#: What ends a proximity window. Sentence-ending punctuation and a line
#: break; a comma deliberately does not, being punctuation inside a phrase
#: rather than between two of them. The split reads the raw turn, so each
#: script's own sentence end is named: the Devanagari danda and double
#: danda, the Greek question mark, the Arabic question mark and full stop,
#: the Armenian full stop, the Ethiopic full stop, the CJK full stop, the
#: halfwidth ideographic full stop, and the fullwidth full stop, semicolon,
#: ! and ?.
_SENTENCE_BREAK = re.compile(
    "[.!?;\n\r।॥;؟۔։።。｡．；！？]+"
)
#: The joiners `working_set_index.tokens_of` admits inside a term. The parts
#: they join are separate words of one compound.
_TOKEN_JOINERS = re.compile(r"['\-]+")


def _positioned_units(turn: str):
    """Full token units at raw token positions, kept apart by sentence."""
    from . import bm25 as bm25_module

    sentences = []
    for sentence in _SENTENCE_BREAK.split(str(turn)):
        words = []
        for index, token in enumerate(
            working_set_index.tokens_of(working_set_index.normalize(sentence))
        ):
            for part in _TOKEN_JOINERS.split(token):
                for unit in bm25_module.token_units(part, query=True):
                    words.append((index, unit))
        sentences.append(tuple(words))
    return tuple(sentences)


def _positioned_words(turn: str) -> tuple[tuple[tuple[int, tuple[str, ...]], ...], ...]:
    """Carry units keep raw positions but mask unspaced runs from pairing."""
    return tuple(
        tuple((index, () if unit.run else tuple(dict.fromkeys(unit.stems))) for index, unit in words)
        for words in _positioned_units(turn)
    )


def _pair_occurrences(
    sentences: Sequence[Sequence[tuple[int, tuple[str, ...]]]],
    rare_terms: Sequence[str],
    *,
    window: int | None = None,
    partners: Sequence[str] = (),
) -> Iterable[tuple[int, int, int, tuple[str, str]]]:
    """Admissible pairs with their sentence and distinct word-unit positions."""
    span = working_set.RETRIEVAL_CARRY_RARE_WINDOW if window is None else int(window)
    distinctive = {str(term) for term in rare_terms}
    wanted = distinctive | {str(term) for term in partners}
    if len(wanted) < 2 or not distinctive:
        return
    for sentence_id, words in enumerate(sentences):
        placed = [
            (index, unit_id, stem)
            for unit_id, (index, stems) in enumerate(words)
            for stem in stems
            if stem in wanted
        ]
        for position, (left_at, left_unit, left) in enumerate(placed):
            for right_at, right_unit, right in placed[position + 1 :]:
                if right_at - left_at > span:
                    break
                if (
                    left != right
                    and left_unit != right_unit
                    and (left in distinctive or right in distinctive)
                ):
                    first, second = sorted((left, right))
                    yield sentence_id, left_unit, right_unit, (first, second)


def adjacent_rare_pairs(
    turn: str,
    rare_terms: Sequence[str],
    *,
    window: int | None = None,
    partners: Sequence[str] = (),
) -> tuple[tuple[str, str], ...]:
    """Pairs of distinctive stems the turn said close enough together to be
    reading as one name, measured on the turn's OWN token positions.

    Distance is counted over the raw normalised tokens — stopwords included
    — because that is the distance a reader sees: "the lisbon harbour
    window" is a phrase and "flying to lisbon ... around the harbour" is
    not, and dropping the function words in between would make them look
    alike.

    A SENTENCE BOUNDARY ends the window however few tokens straddle it.
    "I am flying out to lisbon next week. The harbour was shut" puts the
    two words three tokens apart and they are still two sentences about two
    things; measured, that pairing carried a harbour ledger at 18.78. A
    comma is not a boundary — "the girvan, slot question" is one phrase
    with punctuation in it. The window measures token distance within a
    sentence; it does not measure intent, and nothing here reads meaning.

    One raw token may carry several stems ("girvan-slot", "o'brien"), and
    all of them are placed at that token's position: a compound is the
    phrase said as tightly as a phrase can be said. But a pair needs two
    WORDS: the stems of one word ("jätka" and its folded variant) are one
    thing said once, never a phrase with itself. The raw token is split on
    its joiners first, so the parts of a joined compound still pair at
    distance zero.

    An UNSPACED RUN (Han, kana, Hangul, Thai and the other bigram-indexed
    scripts) contributes nothing: the carry stays off for those scripts.
    A run's bigrams sit at one token position, and two runs side by side
    share particles and endings (日は, です, 니다) with every page in their
    script, so pairing them named pages the turn never mentioned —
    "明日は、散歩です" carried a weather note — and cost |A|x|B| pair
    groups, a minute of activation for a long Japanese turn.

    Each pair is returned once, sorted, so the caller's query sees a stable
    set.

    `partners` widens a pair to one distinctive stem and any of these other
    stems said beside it; a pair of two partners is never returned. It exists
    for `carry_title_groups`, where the page's own TITLE, checked by the
    caller, is what makes an ordinary word part of a name.
    """
    return tuple(
        sorted(
            {
                pair
                for _sentence, _left, _right, pair in _pair_occurrences(
                    _positioned_words(turn), rare_terms, window=window, partners=partners
                )
            }
        )
    )


def request_admission(
    vault_root: Path,
    visible: Callable[[str], bool] | None,
    status_basis: lifecycle_statuses.Basis,
    query_context=None,
):
    """The request's carry admission: `query_context` when the caller already
    holds one, else a new `lexstore.RequestQueryContext` for `visible`.

    The ranking mode comes from configuration, never from which pages exist.
    A caller with its own predicate (a restricted reader's view) always ranks
    on what it admits. Otherwise the walk owner decides: its `None` means no
    governance policy, collection-store marker, bound writer or lifecycle
    marker exists and the owner's access is unrestricted, so nothing can be
    withheld and the catalogue's statistics apply. Any of those configured,
    an owner rule or not, ranks on admission: under a governance policy the
    owner's walk also withholds by page content (an unapproved bridge, an
    unresolved scope membership).
    """
    if query_context is not None:
        return query_context
    from . import lexstore
    from .governance import egress

    admitted = visible if visible is not None else egress.release_walk_filter(vault_root)
    # The walk filter and a view that decides as the request's caller are that caller's own release, which its page
    # cut decides for the store's pages. Any other view keeps its own decision for every page.
    own_view = isinstance(visible, egress.ReaderView) and visible.decides_as_request_caller()
    return lexstore.RequestQueryContext(
        vault_root,
        admitted if admitted is not None else (lambda _path: True),
        status_basis,
        catalogue_ranking=admitted is None,
        caller_release=own_view or (visible is None and admitted is not None),
        release_purpose=visible.purpose if own_view else None,
    )


def rare_turn_terms(
    vault_root: Path,
    stems: Sequence[str],
    *,
    freshness=None,
    recall_checkpoint=None,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    query_context=None,
    held: set[str] | None = None,
    cap: Callable[[int], int] = working_set.rare_document_cap,
) -> tuple[tuple[str, ...], int, str]:
    """Distinctive stems and corpus size over this request's admitted pages.

    A stem no admitted page holds is distinctive too (frequency 0), so a word the vault has never seen is
    counted. `held`, when given, receives the distinctive stems that at least one admitted page does hold. `cap` gives
    the most pages that may hold a distinctive stem, from the number of admitted pages.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    from . import lexstore

    query_context = request_admission(vault_root, visible, status_basis, query_context)
    result = lexstore.carry_term_statistics(
        vault_root,
        stems,
        visible=query_context.visible,
        status_basis=status_basis,
        path_limit=lambda pages: cap(pages) + working_set.RETRIEVAL_CARRY_FETCH,
        freshness=freshness,
        recall_checkpoint=recall_checkpoint,
        query_context=query_context,
    )
    if not result.readiness.complete:
        return (), 0, result.readiness.status
    frequencies, corpus_pages, paths, _admitted = result.value
    most = cap(corpus_pages)
    frequencies = working_set.discount_superseded_pages(
        vault_root,
        frequencies,
        lambda near, limit: {stem: paths[stem][:limit] for stem in near},
        cap=most,
        status_basis=status_basis,
    )
    rare = tuple(stem for stem in stems if int(frequencies.get(stem, 0)) <= most)
    if held is not None:
        held.update(stem for stem in rare if int(frequencies.get(stem, 0)) > 0)
    return rare, int(corpus_pages), "available"


def phrase_components(
    pairs: Sequence[tuple[str, str]],
) -> tuple[tuple[tuple[str, str], ...], ...]:
    """The pairs of distinctive stems, grouped into the phrases they name.

    Two pairs sharing a stem are one phrase said with three words ("kelvane
    throughput", "throughput ceiling"); pairs sharing nothing are two
    phrases, each naming its own thing. Order follows first appearance, so
    the grouping is stable for one set of pairs.
    """
    groups: list[tuple[set[str], list[tuple[str, str]]]] = []
    for pair in pairs:
        merged_stems = set(pair)
        merged_pairs = [pair]
        rest: list[tuple[set[str], list[tuple[str, str]]]] = []
        for stems, members in groups:
            if stems & merged_stems:
                merged_stems |= stems
                merged_pairs = members + merged_pairs
            else:
                rest.append((stems, members))
        groups = [*rest, (merged_stems, merged_pairs)]
    return tuple(tuple(sorted(set(members))) for _stems, members in groups)


def carry_pair_occurrences(
    turn: str, rare: Sequence[str],
) -> tuple[tuple[int, int, tuple[str, str]], ...]:
    """Keep carry pair occurrences in the resolver's raw token coordinates."""
    sentences = _positioned_words(turn)
    return _carry_occurrence_positions(turn, sentences, _pair_occurrences(sentences, rare))


def _carry_occurrence_positions(turn, sentences, occurrences):
    offsets = []
    offset = 0
    for sentence in _SENTENCE_BREAK.split(str(turn)):
        offsets.append(offset)
        offset += len(working_set_index.tokens_of(working_set_index.normalize(sentence)))
    return tuple(
        (offsets[sentence] + sentences[sentence][left][0],
         offsets[sentence] + sentences[sentence][right][0], pair)
        for sentence, left, right, pair in occurrences
    )


def _carry_components(
    turn: str,
    pairs: Sequence[tuple[str, str]],
    occurrences: Sequence[tuple[int, int, tuple[str, str]]],
):
    analysis = working_set_resolve.analyze_turn(turn)
    scopes = working_set_resolve.possessive_scopes(analysis)
    if not scopes:
        return phrase_components(pairs)
    groups = {}
    for left, right, pair in occurrences:
        scope = next((scope for scope in scopes if scope[0] <= right and left < scope[2]), None)
        groups.setdefault(scope, []).append(pair)
    # Keep ordinary grouping outside the recognized request. Shared stems in
    # another occurrence cannot merge that route back into the property.
    return tuple(component for members in groups.values() for component in phrase_components(members))


def _stem_has_letter(stem: str) -> bool:
    return any(character.isalpha() for character in stem)


def _pair_has_letter(pair: tuple[str, str]) -> bool:
    # Unicode shape preserves model names; numeric-only support needs a complete title.
    return any(character.isalpha() for term in pair for character in term)


def _stopping_at_budget(function):
    """Run a carry entry point with its catalogue queries stopped at the request budget (`lexstore.stopping_at_budget`).

    A stopped query answers nothing, which the carry's own code reads as "no page" or "unavailable"; the
    stop is read here instead, so the carry never returns a partial answer as the turn's.
    """
    @wraps(function)
    def bounded(*args, **kwargs):
        from . import lexstore

        with lexstore.stopping_at_budget() as stop:
            result = function(*args, **kwargs)
        if stop.hit:
            _carry_stopped()
        return result
    return bounded


def _carry_stopped() -> NoReturn:
    """Leave the carry because the request budget is spent.

    The carry has started, so it is recorded as truncated, not skipped. `BudgetExhausted` reaches the
    compile's own handler, which abstains `unavailable` with the budget's report, as for any stage; a carry
    that returned nothing would read as "the turn names nothing".
    """
    working_set.note_stopped(working_set.CARRY_STAGE)
    raise working_set.BudgetExhausted(working_set.CARRY_STAGE)


def _carry_search(*args, timings=None, **kwargs):
    """`lexstore.search_bm25_result` for the carry, which does not start past the deadline.

    A query already running is stopped by `_stopping_at_budget`; this also spares the statistics
    work that precedes it. A turn that is still inside its budget never meets either stop. The query's
    own time is the `working_set.carry_query` child span of the carry stage.
    """
    from . import find_types, lexstore, request_budget

    budget = request_budget.current()
    if budget is not None and budget.remaining() <= 0:
        _carry_stopped()
    with find_types.timing_span(timings, "working_set.carry_query"):
        return lexstore.search_bm25_result(*args, **kwargs)


def _carry_admission(timings, *args):
    """`request_admission` as the `working_set.carry_admission` child span of the carry stage."""
    from . import find_types

    with find_types.timing_span(timings, "working_set.carry_admission"):
        return request_admission(*args)


@_stopping_at_budget
def carry_named_groups(
    vault_root: Path,
    turn: str,
    *,
    limit: int | None = None,
    freshness=None,
    recall_checkpoint=None,
    skip_terms: str = "",
    contacts: dict[str, set[tuple[int, int]]] | None = None,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    query_context=None,
    timings=None,
) -> tuple[tuple[tuple[tuple[str, float], ...], ...], str]:
    """The pages this turn NAMED, one group per phrase that named them.
    Returns `(groups, readiness status)`.

    Each group is the current pages ONE phrase of the turn (a set of
    distinctive stems that pair with one another) is said of. A group of one
    page is a domain the turn named; a group of several is a phrase two pages
    answer to, which the caller treats as a question. A turn that names one
    thing has one group, and its pages are exactly what `carry_candidates`
    always returned.

    `skip_terms` is text whose words are already accounted for (the names a
    resolved anchor consumed): a pair made only of its stems is not a phrase
    about anything new, and a turn with no other pair asks no query at all.

    Everything else is `carry_candidates`' contract, unchanged: the
    maintained catalogue only, no foreground delta, an incomplete catalogue
    reported rather than repaired, raw material, navigation and retired
    pages dropped before anyone counts. Rarity is counted over the request's
    admitted pages (`request_admission`), and each ranking query decides on
    its own snapshot whether that admission lets it rank on the catalogue.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    from . import find, find_types

    # The resolver's own reading of the turn (`analyze_turn`): pair positions
    # are kept in its token coordinates, so both must read the same text.
    turn = working_set_index.subject_text(turn)
    try:
        # Inside the try: a failed admission abstains like every other carry fault.
        query_context = _carry_admission(timings, vault_root, visible, status_basis, query_context)
        stems = pairable_stems(turn)
        skipped = frozenset(pairable_stems(skip_terms)) if skip_terms else frozenset()
        stems = tuple(stem for stem in stems if stem not in skipped) if skipped else stems
        if len(stems) < working_set.RETRIEVAL_CARRY_MIN_RARE_TERMS:
            return (), "available"
        # The first catalogue read of the carry opens it: any lock wait and the readiness check land here.
        held: set[str] = set()
        with find_types.timing_span(timings, "working_set.carry_readiness"):
            rare, corpus_pages, state = rare_turn_terms(
                vault_root,
                stems,
                freshness=freshness,
                recall_checkpoint=recall_checkpoint,
                status_basis=status_basis,
                visible=visible,
                query_context=query_context,
                held=held,
            )
        if state != "available":
            return (), state
        if corpus_pages < working_set.RETRIEVAL_CARRY_MIN_PAGES:
            return (), "available"
        if not rare:
            return (), "available"
        pairs = (
            adjacent_rare_pairs(turn, rare)
            if len(rare) >= working_set.RETRIEVAL_CARRY_MIN_RARE_TERMS
            else ()
        )
        occurrences = carry_pair_occurrences(turn, rare) if pairs else ()
        components = _carry_components(turn, pairs, occurrences) if pairs else ()
        if len(components) > working_set.RETRIEVAL_CARRY_MAX_PHRASES:
            # A turn saying that many separate things names a list, not a
            # set of domains: one query over every pair, one group.
            components = (tuple(pairs),)
        groups: list[tuple[tuple[str, float], ...]] = []
        sentences = _positioned_words(turn)
        for component in components:
            fetch = working_set.carry_fetch_size(corpus_pages) if limit is None else limit
            result = _carry_search(
                vault_root,
                content_words(turn),
                fetch,
                scope="kb",
                freshness=freshness,
                allow_delta=False,
                corroboration_tokens=list(rare),
                corroboration_groups=[list(pair) for pair in component],
                recall_checkpoint=recall_checkpoint,
                # The first lexical pass's budget (main): the rarest units only.
                term_budget=lexical_term_budget(turn),
                exclude_navigation=True,
                exclude_raw_material=True,
                query_context=query_context,
                timings=timings,
            )
            if not result.readiness.complete:
                return (), result.readiness.status
            hits = tuple(
                (str(path), float(score))
                for path, score in (result.value or ())
                if not _is_raw_material(path)
                and not _is_navigation_page(path)
                and working_set._is_current_page(vault_root, str(path), status_basis=status_basis)
            )
            letter_pairs = tuple(
                pair for pair in component if _pair_has_letter(pair)
            )
            numeric_pairs = set(component) - set(letter_pairs)
            body_hits = []
            titles = []
            for path, score in hits:
                page = find._CACHE.get(Path(vault_root) / path, Path(vault_root))
                if page is not None:
                    titles.append((path, score, page.title))
                found = (
                    frozenset(content_stems(page.title + " " + page.search_body))
                    if page else frozenset()
                )
                supported = tuple(pair for pair in letter_pairs if set(pair) <= found)
                if not numeric_pairs or supported:
                    body_hits.append((path, score))
                    if contacts is not None:
                        contacts.setdefault(path, set()).update(
                            (left, right) for left, right, pair in occurrences if pair in supported
                        )
            if body_hits:
                groups.append(tuple(body_hits))
            # Numeric body coincidences need complete-title proof, not partial title contact.
            if numeric_pairs and len(result.value or ()) < fetch:
                groups.extend(_qualified_carry_title_groups(
                    turn, stems=stems, titles=titles,
                    occurrences=tuple(
                        occurrence for occurrence in _pair_occurrences(sentences, rare)
                        if occurrence[3] in numeric_pairs
                    ),
                    contacts=contacts, partial=False,
                ))
        if not groups:
            groups = _carry_title_groups(
                vault_root,
                turn,
                rare=rare,
                held=held,
                stems=stems,
                pairs=pairs,
                corpus_pages=corpus_pages,
                limit=limit,
                freshness=freshness,
                recall_checkpoint=recall_checkpoint,
                contacts=contacts,
                status_basis=status_basis,
                query_context=query_context,
                timings=timings,
            )
        return tuple(groups), "available"
    except lifecycle_statuses.ClassificationUnavailable as error:
        from .governance import egress

        raise egress.ReaderViewUnavailable("status classification is unavailable") from error
    except working_set.BudgetExhausted:
        raise
    except Exception:  # noqa: BLE001 - the carry is additive; it abstains, never raises
        log.debug("activation carry recall unavailable", exc_info=True)
        return (), "unavailable"


def _carry_title_groups(
    vault_root: Path,
    turn: str,
    *,
    rare: Sequence[str],
    held: frozenset[str] | set[str] = frozenset(),
    stems: Sequence[str],
    pairs: Sequence[tuple[str, str]],
    corpus_pages: int,
    limit: int | None,
    freshness,
    recall_checkpoint,
    contacts: dict[str, set[tuple[int, int]]] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    query_context=None,
    timings=None,
) -> list[tuple[tuple[str, float], ...]]:
    """Pages a turn names by TITLE, or by its one distinctive word beside another
    turn word on the page, when no two distinctive words name them.

    A page called "Support rota current" is named by "the support rota" even
    though "support" is an ordinary word: one distinctive word (`rota`) beside
    an ordinary one, and the page's own title carries both. The ordinary word
    is a name word only because the title says so, so the title is checked
    here, on the pages the ranked query admits. A turn whose distinctive word
    and neighbour do not both sit in some current page's title names no page
    by title; a title made only of ordinary words never qualifies, because at
    least one word of the pair is distinctive. A complete title qualifies its
    own occurrence; equal namesakes and titles containing that whole phrase
    still compete. Runs only when the strict phrase rule found no page.

    The one other way into this rung is the only distinctive word that some
    page holds (`held`; a word no page holds, such as a typo or a slang
    abbreviation, does not count, and neither does a number) said beside
    another turn word: it names the pages that say the two in one sentence of
    their own text (`_loose_body_group`). That group exists only when nothing
    else in the turn found a page (no phrase of two distinctive words and no
    stated title) and no more than half of the turn's words are on no page.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)

    sentences = _positioned_words(turn)
    strict = set(pairs)
    occurrences = tuple(
        occurrence
        for occurrence in _pair_occurrences(sentences, rare, partners=stems)
        if occurrence[3] not in strict
    )
    loose = tuple(sorted({pair for _sentence, _left, _right, pair in occurrences}))
    if not loose:
        return []
    fetch = working_set.carry_fetch_size(corpus_pages) if limit is None else limit
    result = _carry_search(
        vault_root,
        content_words(turn),
        fetch,
        scope="kb",
        freshness=freshness,
        allow_delta=False,
        corroboration_tokens=list(rare),
        corroboration_groups=[list(pair) for pair in loose],
        recall_checkpoint=recall_checkpoint,
        exclude_navigation=True,
        exclude_raw_material=True,
        query_context=query_context,
        timings=timings,
    )
    if not result.readiness.complete or len(result.value or ()) >= fetch:
        # A bounded prefix cannot prove that a namesake was not cut off.
        return []
    current = []
    titles = []
    for path, score in result.value or ():
        path = str(path)
        if (
            _is_raw_material(path)
            or _is_navigation_page(path)
            or not working_set._is_current_page(vault_root, path, status_basis=status_basis)
        ):
            continue
        current.append((path, float(score)))
        title = working_set._page_title(vault_root, path)
        if title:
            titles.append((path, float(score), title))
    groups = _qualified_carry_title_groups(
        turn, stems=stems, titles=titles, occurrences=occurrences, contacts=contacts,
    )
    # One distinctive word alone floods with every page that mentions it; beside a turn word the page says too,
    # it names that page. Last in the chain (a title, or two distinctive words, is better evidence). The gate
    # counts the words a page holds: an unseen word (a typo, "tmrw") is "rare" by frequency and must not cancel it,
    # and a number never names a page, so it must not cancel it either. A turn whose words are mostly on no page is
    # about something the vault does not hold, so its one held rare word is a coincidence (a function word of a
    # language few pages use reads as rare). A share, not a count: a new name beside a typo is still a question
    # about what the vault holds.
    lone = [stem for stem in rare if stem in held and _stem_has_letter(stem)]
    unseen = {stem for stem in rare if stem not in held and _stem_has_letter(stem)}
    words = {stem for stem in stems if _stem_has_letter(stem)}
    if not groups and len(lone) == 1 and 2 * len(unseen) <= len(words):
        groups = _loose_body_group(vault_root, turn, lone[0], current, occurrences, contacts)
    return groups


def _loose_body_group(
    vault_root: Path,
    turn: str,
    lone: str,
    current: Sequence[tuple[str, float]],
    occurrences: Sequence[tuple[int, int, int, tuple[str, str]]],
    contacts: dict[str, set[tuple[int, int]]] | None,
) -> list[tuple[tuple[str, float], ...]]:
    """The one group of current pages whose own text says the only distinctive word
    that a page holds (`lone`) in one sentence with another word the turn said
    close beside it.

    `current` is the ranked window of `_carry_title_groups`, which the catalogue
    already cut to pages holding both stems of some loose pair, anywhere on the
    page. That is not yet a name: each page's title and body are read with the
    turn's own pairing (`_pair_occurrences`), but over the whole sentence
    (`_SENTENCE_BREAK`, which also splits lines), so a page that holds the two
    words on unrelated lines is dropped. The turn keeps its tight window: a
    speaker says a name as a phrase, while a note writes the same two words
    anywhere in one sentence ("Keen buyer: a rowing club member who asked twice
    after the quillet"). A phrase that a note hard-wraps across two lines is two
    sentences, so that page does not lead; that is the known limit. A pair with
    a numeric stem never counts: a number in a body is a coincidence unless a
    complete title states it, which is the numeric rule of `carry_named_groups`.
    The pairs share the distinctive stem, so they are one phrase and one group:
    one page is a domain, several are a question, as for every other group.
    """
    from . import find

    words = tuple(
        occurrence for occurrence in occurrences
        if lone in occurrence[3] and all(_stem_has_letter(stem) for stem in occurrence[3])
    )
    if not words:
        return []
    partners = {stem for _sentence, _left, _right, pair in words for stem in pair} - {lone}
    sentences = _positioned_words(turn)
    kept = []
    for path, score in current:
        page = find._CACHE.get(Path(vault_root) / path, Path(vault_root))
        if page is None:
            continue
        text = _positioned_words(page.title + "\n" + page.search_body)
        # The window is the whole sentence: no two words of one sit further apart than the longest sentence's last token.
        reach = max((index for sentence in text for index, _stems in sentence), default=0)
        beside = {
            pair for _sentence, _left, _right, pair in _pair_occurrences(
                text, (lone,), window=reach, partners=sorted(partners)
            )
        }
        supported = tuple(occurrence for occurrence in words if occurrence[3] in beside)
        if not supported:
            continue
        kept.append((path, score))
        if contacts is not None:
            contacts.setdefault(path, set()).update(
                (left, right) for left, right, _pair in _carry_occurrence_positions(turn, sentences, supported)
            )
    return [tuple(kept)] if kept else []


def _qualified_carry_title_groups(
    turn: str,
    *,
    stems: Sequence[str],
    titles: Sequence[tuple[str, float, str]],
    occurrences: Sequence[tuple[int, int, int, tuple[str, str]]],
    contacts: dict[str, set[tuple[int, int]]] | None = None,
    partial: bool = True,
) -> list[tuple[tuple[str, float], ...]]:
    """Qualify title occurrences within one complete, already ranked window."""
    sentences = _positioned_words(turn)
    candidates = []
    for path, score, title in titles:
        title_stems = frozenset(pairable_stems(title))
        title_sentences = tuple(
            tuple(word_stems for _position, word_stems in words)
            for words in _positioned_words(title)
            if words
        )
        candidates.append((path, score, title_stems, title_sentences))

    turn_words = [tuple(word_stems for _position, word_stems in words) for words in sentences]
    matches = set()
    eligible = set(stems)
    for _path, _score, title_stems, title_sentences in candidates:
        if len(title_sentences) != 1 or not title_stems <= eligible:
            continue
        title_words = title_sentences[0]
        if not all(title_words):
            continue
        for sentence_id, words in enumerate(turn_words):
            for start in range(len(words) - len(title_words) + 1):
                end = start + len(title_words)
                if words[start:end] == title_words and any(
                    sentence == sentence_id and start <= left < right < end
                    for sentence, left, right, _pair in occurrences
                ):
                    matches.add((sentence_id, start, end))
    # A longer stated title consumes its nested matches at this occurrence.
    matches = sorted(
        match
        for match in matches
        if not any(
            outer != match
            and outer[0] == match[0]
            and outer[1] <= match[1]
            and match[2] <= outer[2]
            for outer in matches
        )
    )
    qualified = []
    for sentence_id, start, end in matches:
        phrase = turn_words[sentence_id][start:end]
        supporting = {
            path
            for path, _score, _title_stems, title_sentences in candidates
            if any(
                title_words[at : at + len(phrase)] == phrase
                for title_words in title_sentences
                for at in range(len(title_words) - len(phrase) + 1)
            )
        }
        spans = [(sentence_id, start, end)]
        rest = []
        for other_spans, paths in qualified:
            if any(
                sentence == sentence_id and left < end and start < right
                for sentence, left, right in other_spans
            ):
                spans.extend(other_spans)
                supporting.update(paths)
            else:
                rest.append((other_spans, paths))
        qualified = [*rest, (spans, supporting)]
    groups = [
        tuple((path, score) for path, score, _stems, _words in candidates if path in supporting)
        for _spans, supporting in qualified
    ]
    remaining_occurrences = tuple(
        occurrence for occurrence in occurrences
        if partial and _pair_has_letter(occurrence[3])
        and not any(
            sentence == occurrence[0] and (start <= occurrence[1] < end
                                          or start <= occurrence[2] < end)
            for sentence, start, end in matches
        )
    )
    remaining = tuple(sorted({pair for _sentence, _left, _right, pair in remaining_occurrences}))
    components = _carry_components(
        turn, remaining, _carry_occurrence_positions(turn, sentences, remaining_occurrences)
    )
    by_component: list[list[tuple[str, float]]] = [[] for _ in components]
    for path, score, title_stems, _title_words in candidates:
        for index, component in enumerate(components):
            if any(set(pair) <= title_stems for pair in component):
                by_component[index].append((path, score))
    if contacts is not None:
        for path, _score, title_stems, _title_words in candidates:
            admitted = (
                occurrence for occurrence in occurrences
                if set(occurrence[3]) <= title_stems and (
                    occurrence in remaining_occurrences or any(
                        path in supporting and any(
                            sentence == occurrence[0] and start <= occurrence[1] < occurrence[2] < end
                            for sentence, start, end in spans
                        ) for spans, supporting in qualified
                    )
                )
            )
            contacts.setdefault(path, set()).update(
                (left, right) for left, right, _pair
                in _carry_occurrence_positions(turn, sentences, admitted)
            )
    return groups + [tuple(group) for group in by_component if group]


def carry_candidates(
    vault_root: Path,
    turn: str,
    *,
    limit: int | None = None,
    freshness=None,
    recall_checkpoint=None,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    timings=None,
) -> tuple[tuple[tuple[str, float], ...], str]:
    """Pages this turn NAMED, for a turn that resolved no anchor at all.
    Returns `(hits, readiness status)`.

    Three deliberate differences from `lexical_evidence`, which is otherwise
    the same sqlite query:

    * **No `allowed_paths`.** Anchor-restricted recall is what makes a
      decision living in an ordinary research note unreachable — it is not an
      anchor, so it is not in the catalogue the query is confined to, so the
      turn abstains however plainly its own words name the page.
    * **Corroboration is counted over DISTINCTIVE stems only, and where
      they sit matters.** Counting it over all of them asks "did several of
      the turn's words occur here", which is co-occurrence: a two-line stub
      titled "Meeting notes" sharing "meeting", "pending" and "decision"
      with an ordinary turn passed that test and was served as durable
      memory. Narrowing to the stems that are rare in THIS corpus is most
      of the answer, but not all of it — two genuinely distinctive words
      nine tokens apart are still two things a speaker mentioned, not a
      name. The ranking query admits a page on a PHRASE and on nothing else
      (the title and one-word rungs run only when it found none): both stems
      of some pair the turn said within `RETRIEVAL_CARRY_RARE_WINDOW`
      tokens. The ranking still sees the whole turn; only the gate narrows.
    * **The score is kept.** `lexical_evidence` discards it because evidence
      there is categorical. Carrying needs to compare two survivors, which a
      rank cannot express.

    Fewer than `RETRIEVAL_CARRY_MIN_RARE_TERMS` distinctive stems means no
    hit could qualify, so the ranking query is not made at all — the
    cheapest refusal is the one that never asks. A corpus smaller than
    `RETRIEVAL_CARRY_MIN_PAGES` refuses for the same reason one step back:
    rarity measured against a vault that holds no ordinary prose says only
    that the vault is small.

    What comes back IS the set of pages this turn named, which is why the
    caller can decide on the COUNT rather than on a score. Raw-material
    hits and retired pages are dropped before the caller ever sees them: a
    captured source or a preserved piece of evidence is not a candidate,
    and a superseded note answers to the same phrase as the note that
    superseded it, so leaving it in would read as two named pages.

    Everything else is the existing bounded contract: the maintained
    catalogue only, no foreground delta (`allow_delta=False`), no corpus
    walk, no directory enumeration, and an incomplete catalogue reported
    rather than repaired. Callers that need to know WHICH phrase named which
    page use `carry_named_groups`, which this flattens.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    groups, state = carry_named_groups(
        vault_root,
        turn,
        limit=limit,
        freshness=freshness,
        recall_checkpoint=recall_checkpoint,
        status_basis=status_basis,
        visible=visible,
        timings=timings,
    )
    if len(groups) == 1:
        return groups[0], state
    merged: dict[str, float] = {}
    for group in groups:
        for path, score in group:
            merged[path] = max(score, merged.get(path, score))
    return tuple(sorted(merged.items(), key=lambda item: (-item[1], item[0]))), state


class TitleListing(NamedTuple):
    """What one bounded title query answered: `window`, its ranked rows with
    raw material and navigation already excluded, and `named`, the current
    pages among them whose title the turn names. `state` is the readiness
    status; `window` and `named` are empty unless it is `available`."""

    window: tuple[tuple[str, float], ...]
    named: tuple[tuple[str, float], ...]
    state: str


def title_named_pages(
    vault_root: Path,
    turn: str,
    *,
    freshness=None,
    recall_checkpoint=None,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    query_context=None,
) -> tuple[tuple[tuple[str, float], ...], str]:
    """`title_listing`'s named pages and its readiness status."""
    listing = title_listing(
        vault_root,
        turn,
        freshness=freshness,
        recall_checkpoint=recall_checkpoint,
        visible=visible,
        status_basis=status_basis,
        query_context=query_context,
    )
    return listing.named, listing.state


@_stopping_at_budget
def title_listing(
    vault_root: Path,
    turn: str,
    *,
    freshness=None,
    recall_checkpoint=None,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    query_context=None,
    timings=None,
) -> TitleListing:
    """Current pages whose TITLE the turn names in ordinary words, in rank
    order, with the ranked rows of the query they were read from.

    For a turn the carry named nothing in: "the smooth chain cleaning" names
    the page titled "Smooth chain cleaning", although none of those words is
    distinctive and the carry rightly refuses to serve it. A page qualifies
    when two distinct normalized title units contact distinct turn units within
    `RETRIEVAL_CARRY_RARE_WINDOW` tokens of each other in one sentence of the
    turn, and it is among the ranked rows of the bounded full-subject query.
    No rarity is asked for, because these pages are only listed for the
    agent to pick (`RETRIEVAL_NAMED_STATUS`) and never served: the bar is
    that the turn names the page, not that its words single it out. A
    one-unit title is never named.

    The query uses the maintained catalogue only, no foreground
    delta, raw material and navigation excluded before the row limit,
    `carry_fetch_size` rows. `visible` is the caller's reader view, `None`
    for the owner. Rows are scored on the catalogue only when the request's
    admission withholds no page; otherwise over the pages it admits, so a
    withheld page neither takes a row nor moves another page's rank, for the
    owner and a restricted reader alike. The corpus-size floor does not
    apply: it exists because rarity cannot be measured in a small vault, and
    nothing here measures rarity.

    `window` is those rows as ranked, before the naming and lifecycle tests:
    a caller that lists a page from it checks that the page is current.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    from .governance import egress

    # The resolver's reading of the turn, as the carry reads it.
    turn = working_set_index.subject_text(turn)
    try:
        # Inside the try: a failed admission lists nothing like every other listing fault.
        query_context = _carry_admission(timings, vault_root, visible, status_basis, query_context)
        from . import bm25 as bm25_module

        sentences = _positioned_units(turn)
        units = bm25_module.token_units(turn, query=True)
        if len({unit for unit in units}) < 2:
            return TitleListing((), (), "available")
        result = _carry_search(
            vault_root,
            turn,
            # Sized on the pages the request admits, counted in the ranking's own snapshot.
            working_set.carry_fetch_size,
            scope="kb",
            freshness=freshness,
            allow_delta=False,
            # Not a tuning value: the catalogue indexes a page's title with its
            # body, so title contact needs two distinct query units. The filter
            # uses the maintained strict-majority rule for each unspaced run.
            min_matched_terms=2,
            recall_checkpoint=recall_checkpoint,
            term_budget=lexical_term_budget(turn),
            exclude_navigation=True,
            exclude_raw_material=True,
            query_context=query_context,
            timings=timings,
        )
        if not result.readiness.complete:
            return TitleListing((), (), result.readiness.status)
        window = tuple(
            (str(path), float(score))
            for path, score in (result.value or ())
            if not _is_raw_material(str(path)) and not _is_navigation_page(str(path))
        )
        return TitleListing(
            window,
            tuple(
                (path, score)
                for path, score in window
                # Naming first: each test reads the page, and most rows are
                # not named, so the lifecycle read is paid only by those that are.
                if _names_title(sentences, working_set._page_title(vault_root, path))
                and working_set._is_current_page(vault_root, path, status_basis=status_basis)
            ),
            "available",
        )
    except lifecycle_statuses.ClassificationUnavailable as error:
        raise egress.ReaderViewUnavailable("status classification is unavailable") from error
    except working_set.BudgetExhausted:
        raise
    except Exception:  # noqa: BLE001 - a listing is additive; it lists nothing, never raises
        log.debug("activation title listing unavailable", exc_info=True)
        return TitleListing((), (), "unavailable")


def prefer_named_task_notes(
    root: Path, turn: str, candidates: list[dict[str, Any]], routed: set[str], current: set[str],
    turn_terms: Set[str],
) -> None:
    """Use released titles to move current named notes ahead of incidental leads.

    `turn_terms` are the stems the turn's keyword reading kept (`working_set.task_candidates`). Only
    they can name a title, so none is named when that reading did not complete.
    """
    from . import note_types

    sentences = _positioned_units(working_set_index.subject_text(turn))
    basis = note_types.Basis(root)

    def precedence(item: dict[str, Any]) -> int:
        if item["source_ref"] in routed:
            return 0
        if (item["source_ref"] in current and basis.selects(item.get("carrier"), note_types.compiled)
                and _names_title(sentences, item.get("title", ""), counted=turn_terms)):
            return 1
        return 2

    candidates.sort(key=precedence)


def _title_units(title: str):
    """The different units of a title. Of the parts that apostrophes join, only the longest counts.

    An apostrophe joins an ending or an article to a word ("Sam's", "l'histoire"). Counted as a word of its own, it
    would let one word of the turn name a title by itself. Hyphens join separate words, as in the turn.
    """
    from . import bm25 as bm25_module

    if "'" not in working_set_index.normalize(title):
        return tuple(dict.fromkeys(bm25_module.token_units(title, query=True)))
    # Of two parts of one length the later one counts, as in `record_words`.
    words = (
        max(reversed(word.split("'")), key=len)
        for token in working_set_index.tokens_of(title) for word in token.split("-")
    )
    return tuple(dict.fromkeys(unit for word in words if word for unit in bm25_module.token_units(word, query=True)))


def _names_title(
    sentences,
    title: str,
    *,
    counted: Set[str] | None = None,
) -> bool:
    """Two distinct title units contact distinct turn units in one window.

    With `counted`, a turn unit contacts a title only through those stems; without it, every stem counts.
    """
    from . import lexstore

    title_units = _title_units(title)
    if len(title_units) < 2:
        return False
    # The catalogue's unit compiler owns strict-majority run matching.
    title_terms = [lexstore._term_units([unit]) for unit in title_units]
    title_stems = [frozenset(row[0] for row in terms) for terms in title_terms]
    for words in sentences:
        placed = []
        for index, unit in words:
            terms = lexstore._term_units([unit])
            if not terms:
                continue
            stems = frozenset(row[0] for row in terms)
            if counted is not None:
                # A common word says nothing about which page the turn means: only the reading's kept words name one.
                stems &= counted
            matches = {
                title_id for title_id, own in enumerate(title_stems)
                if title_terms[title_id] and len(stems & own) >= title_terms[title_id][0][2]
                and len(stems & own) >= terms[0][2]
            }
            if matches:
                placed.append((index, unit, matches))
        for position, (left_at, left, left_matches) in enumerate(placed):
            for right_at, right, right_matches in placed[position + 1:]:
                if right_at - left_at > working_set.RETRIEVAL_CARRY_RARE_WINDOW:
                    break
                if left != right and any(a != b for a in left_matches for b in right_matches):
                    return True
    return False


def refresh_index(
    index: working_set_index.WorkingSetIndex, *, freshness_stamp: str = "", cold: bool = False, live: bool = False,
) -> bool:
    """Bring a stale index up to the current vault state; False when it could not.

    A managed runtime hands the walk to the background thread, so the request
    thread reports `index_stale` rather than paying for work it did not budget
    for; `cold` starts that walk without its gap, and `live` says that it is
    needed for more than the key (`_schedule_build`). An unmanaged runtime has
    no background worker to wait for and does the update inline — the honest
    trade for a single-user install.
    """
    if _managed():
        _schedule_build(index.vault_root, freshness_stamp=freshness_stamp, cold=cold, live=live)
        return False
    try:
        result = index.update(freshness_stamp=freshness_stamp or None)
    except Exception:  # noqa: BLE001 - staleness is reported, never raised
        log.debug("activation index refresh failed", exc_info=True)
        return False
    return not (result.get("unavailable") or result.get("disabled"))


def _managed() -> bool:
    try:
        from . import readiness

        return bool(readiness.runtime_managed())
    except Exception:  # noqa: BLE001 - an unknown runtime is treated as unmanaged
        return False


def bind_shutdown(vault_root: Path, stop: threading.Event) -> None:
    """Bind managed refresh producers to their activation's lifetime."""
    with _CACHE_LOCK:
        _BUILD_SHUTDOWNS[Path(vault_root).absolute()] = stop


def stop_builds(vault_root: Path) -> None:
    """Close managed scheduling before joining the last owned refresh."""
    with _CACHE_LOCK:
        stop = _BUILD_SHUTDOWNS.get(Path(vault_root).absolute())
        if stop is not None:
            stop.set()
            _SLOT_WAKE.notify_all()  # a slot waiting out a gap drops its pending builds now


def join_builds(vault_root: Path) -> None:
    """Wait for the owned refresh to leave native code and finish."""
    with _CACHE_LOCK:
        thread = _BUILDS.get(Path(vault_root).absolute())
    if thread is not None and thread is not threading.current_thread():
        thread.join()


def schedule_after_write(vault_root: Path) -> None:
    """Bring the activation index, then the context catalogue and the owner map, to a write that committed.

    Without it only a recall that finds them behind asks for that build, and that recall is answered from the
    state before the write. The build keeps its gap, so a burst of writes folds into one build per gap. Inside
    a mutation it is scheduled once the terminal is durable, as the skill fold is. An unmanaged runtime has no
    background slot: its next request updates inline. Never fails the write.
    """
    if not _managed() or working_set_index.disabled():
        return
    from . import writer_lease

    root = Path(vault_root)

    def schedule() -> None:
        try:
            _schedule_build(root, live=True)
        except Exception:  # noqa: BLE001 - the write is already committed; a request schedules the build instead
            log.warning("activation index build after a write could not be scheduled", exc_info=True)

    if not writer_lease.defer_housekeeping_until_terminal_persisted(schedule):
        schedule()


def follow_lag(vault_root: Path, state: str) -> None:
    """Ask for the builds after a write once more, because a recall was answered from the older `state`.

    The read door answers in a process of its own and can schedule nothing. The write asked already, so mostly a
    build runs or waits, and this leaves it. With none, the sidecars tell: while one still records that state, its
    build failed or this process started after the write. The new build keeps its gap, so one that keeps failing
    runs once in a gap at most, and only while recalls come.
    """
    if not _managed() or working_set_index.disabled():
        return
    from . import context_catalogue

    root = Path(vault_root).absolute()
    with _CACHE_LOCK:
        if root in _BUILDS:
            return
    with (
        closing(working_set_index.WorkingSetIndex(root)) as index,
        closing(context_catalogue.ContextCatalogue(root)) as catalogue,
    ):
        stands = state in (index.freshness_stamp(), catalogue.freshness_stamp())
    if stands:
        schedule_after_write(root)


def _live_stamp(root: Path) -> str:
    """The freshness key a recall reads now, as `name_lookup` reads it; "" when no key can be read without a walk."""
    from . import find_corpus, lexstore
    from .vault_store import read as store_read

    try:
        if lexstore.store_rows_serve(root):
            checkpoint = store_read.recall_checkpoint(root, "kb")
        elif find_corpus.store_serves(root):
            return ""  # this vault's recall walks for its key, so the build keeps the key its triggers brought
        else:
            checkpoint = freshness.live_recall_checkpoint(root, "kb")
            if checkpoint is None:
                return ""
        stamp = name_lookup_stamp(checkpoint)
    except Exception:  # noqa: BLE001 - the build then records the key its triggers brought
        log.debug("activation index build could not read the live freshness key", exc_info=True)
        return ""
    _remember_stamp(root, stamp, checkpoint)
    return stamp


def _follow_index_build(root: Path) -> None:
    """Schedule what mirrors the index once its build lands: the catalogue fold and the owner maps."""
    if not _managed():
        return
    try:
        # Imported here: both modules import this one, and only their own jobs know what they mirror.
        from . import context_views

        context_views.follow_index_build(root)
    except Exception:  # noqa: BLE001 - a request schedules them instead when it finds them behind
        log.warning("context builds after the activation index could not be scheduled", exc_info=True)


def _warm_index(root: Path, freshness_stamp: str, stop: threading.Event | None) -> bool:
    """The default background pass: bring the activation index up to the vault; False when it could not be written."""
    from . import runtime_resources

    # The one pass that may load a cold activation encoder: it runs off
    # the request thread, which never loads a model.
    with runtime_resources.model_work("bulk", cancel_event=stop):
        result = working_set_index.WorkingSetIndex(root).update(
            freshness_stamp=freshness_stamp or None, load_encoder=True
        )
    return not result.get("unavailable")


#: The slot's default build, whose generation the owner map's key includes.
_INDEX_LABEL = "activation index"


def _ready_at(entry: _Pending, ended: float | None, gap: float) -> float:
    """When a pending build may start: a gap after its own job's last build ended, and at once when cold."""
    ready = entry.since if ended is None else max(entry.since, ended + gap)
    return ready if entry.cold_since is None else min(ready, entry.cold_since)


@contextmanager
def giving_way(vault_root: Path) -> Iterator[None]:
    """Let the slot's build end inside this block, at its next check, once a request waits for a build of another job.

    For work that its reader can do without for a while: an owner who holds a map is served it meanwhile, but a
    restricted caller is refused until the index and the catalogue are built. The slot schedules the ended build
    again, behind the builds that requests wait for; what it did not finish, the build must still owe. A build that
    has been ready for `GIVE_WAY_SECONDS` keeps the slot, and off the slot this changes nothing.
    """
    root = Path(vault_root).absolute()
    with _CACHE_LOCK:
        running = _RUNNING.get(root) if _BUILDS.get(root) is threading.current_thread() else None
    if running is None or time.monotonic() >= running.gives_way_until:
        yield
        return
    with foreground_priority.giving_way(running.awaited):
        yield


def _schedule_build(
    vault_root: Path,
    *,
    freshness_stamp: str = "",
    job: Callable[[], None] | None = None,
    label: str = _INDEX_LABEL,
    cold: bool = False,
    triggered_at: float | None = None,
    live: bool = False,
) -> None:
    """Run a cold or stale build away from the request thread, in the vault's one background slot.

    The build records the freshness key it was scheduled for, exactly as the
    unmanaged inline update does. Without it the catalogue never stops reading
    as stale: every request reports `index_stale` and, with no build in flight,
    schedules another whole-vault walk.

    Each job, by `label`, has at most one pending build. A trigger replaces it
    with its own job and the newest freshness key a trigger brought, so the
    build that runs records that key. The walk starts after every trigger it
    folds read its key, so what it writes is at least as new as the key it
    records. A trigger while the job's build runs leaves one pending rerun, so
    a save that the running walk missed is folded by the next one.

    The slot's one thread runs one pending build at a time. Of those that are
    ready the index goes first, then the `cold` ones, then the others, each in the
    order they became ready; one that has been ready for `GIVE_WAY_SECONDS` goes
    before them all. A build is ready at once when it is `cold`, because its
    requests have nothing to serve or abstain until it lands: an index without
    anchors, a catalogue never built, a map never published, or a restricted
    caller that would answer warming. Any other build is ready once
    `warm_coalesce_seconds()` has passed since its own job's last build ended,
    so a burst of saves folds into one build per gap. The cost is freshness,
    not answers: requests keep serving what is stored and mark it stale. A
    save therefore reaches what a job serves within the rest of that job's
    running build, its gap, the build holding the slot when the gap ends, one
    build of each other job and its own build. A cold trigger waits only for
    the build holding the slot, which ends early where it can (`giving_way`),
    and one build of each other job that goes before it. A stop drops every
    pending build and wakes the slot.

    `job` replaces the activation index pass with a sibling sidecar's own; the
    context catalogue passes its fold here so both share one slot per vault, one
    shutdown binding and one thread name, and the fold reads cancellation through
    `foreground_priority.check_cancelled`.
    Inside `defer_index_refreshes`, an activation index trigger is held until
    the request ends, and keeps the time it came (`triggered_at`): a request
    that ends late must not replace a newer key that another request brought. A custom job writes its own sidecar, not the evidence that
    the request holds back, so it is dispatched at once. `label` names the job
    in the log and in `background_build_state`.

    `live` is a committed write's trigger (`schedule_after_write`), which reads
    no key on the writer's thread: the index build reads the live key when it
    starts and records it, which is at least as new as any key a trigger brought.
    So is a trigger for a change that moves no key. Any other index trigger that
    came while the index was built for the key it brings is covered by that
    build and starts none.
    """
    root = Path(vault_root).absolute()
    deferred = _DEFERRED_BUILDS.get()
    if deferred is not None and job is None:
        # Before the slot: a build that would start now could rewrite the evidence this request still reads.
        # A request keeps the first key it read, as main's single-flight owner did, and that key's time.
        held, was_cold, held_at, was_live = deferred.get(root, ("", False, 0.0, False))
        if held or not freshness_stamp:
            deferred[root] = (held, was_cold or cold, held_at, was_live or live)
        else:
            deferred[root] = (freshness_stamp, was_cold or cold, time.monotonic(), was_live or live)
        return
    gap = warm_coalesce_seconds()  # outside the lock: its warning takes it
    with _CACHE_LOCK:
        stop = _BUILD_SHUTDOWNS.get(root)
        if stop is not None and stop.is_set():
            return
        now = time.monotonic()
        jobs = _PENDING.setdefault(root, {})
        prior = jobs.get(label)
        at = now if triggered_at is None else triggered_at
        if prior is None and freshness_stamp and at < _TAKEN_STAMPS.get(root, {}).get(label, 0.0):
            return  # the build taken last, or running now, was asked for a newer key than this late trigger
        build = _INDEX_BUILDS.get(root) if label == _INDEX_LABEL and freshness_stamp and not live else None
        if build is not None and freshness_stamp == build.stamp and at <= build.landed:
            if build.landed == math.inf:
                build.covered.append(partial(
                    _schedule_build, root, freshness_stamp=freshness_stamp, cold=cold, triggered_at=at))
            return
        newer = bool(freshness_stamp) and (prior is None or at >= prior.stamp_at)
        jobs[label] = entry = _Pending(
            job=job,
            stamp=freshness_stamp if newer else (prior.stamp if prior is not None else ""),
            stamp_at=at if newer else (prior.stamp_at if prior is not None else 0.0),
            since=prior.since if prior is not None else now,
            cold_since=prior.cold_since if prior is not None and prior.cold_since is not None else (now if cold else None),
            live=live or (prior is not None and prior.live),
        )
        running = _RUNNING.get(root)
        if cold and running is not None and running.label != label:
            running.awaited.set()
        if root in _BUILDS:
            _SLOT_WAKE.notify_all()  # a slot waiting out a gap may now have a build that is ready sooner
            return
        thread = threading.Thread(target=_run_slot, args=(root,), name="exomem-working-set-warm", daemon=True)
        # Registered and started in the hold that adds the entry, so shutdown cannot join an unstarted thread
        # and the trigger cannot find the slot taken by a thread that already found nothing pending.
        _BUILDS[root] = thread
        # Recorded when the slot is taken, so a reader never sees a scheduled build as not started.
        if _ready_at(entry, _JOB_ENDS.get(root, {}).get(label), gap) <= now:
            _BUILD_RECORD.started(root, job=label)
        else:
            _BUILD_RECORD.waiting(root, job=label)
        try:
            thread.start()
        except Exception as error:  # noqa: BLE001 - a thread-start failure cannot fail a read
            _BUILD_RECORD.failed(root, error, job=label)
            _BUILDS.pop(root, None)
            _PENDING.pop(root, None)  # nothing else was pending: a slot with no thread has no entries
            log.warning("%s background build could not start", label, exc_info=True)


def build_and_wait(root: Path, schedule: Callable[[], None], ready: Callable[[], bool], seconds: float) -> bool:
    """Schedule the build of a sidecar that holds nothing yet and wait up to `seconds` for it; True when `ready`.

    A request holds its index refreshes back so that no build rewrites what it reads. An empty sidecar gives it
    nothing to read, and a build held back would leave its first recall with no answer, so a request that waits
    dispatches this one at once. A request that may not wait (`wait_out_start`) only schedules the build.
    """

    def dispatch() -> None:
        held = _DEFERRED_BUILDS.set(None)
        try:
            schedule()
        finally:
            _DEFERRED_BUILDS.reset(held)

    def over() -> bool:
        if ready():
            return True
        with _CACHE_LOCK:
            return Path(root).absolute() not in _BUILDS  # the build ended, landed or not

    if wait_out_start(over, seconds, begin=dispatch) is None:
        schedule()
        return False
    return ready()


def _build_index(root: Path, stamp: str, stop: threading.Event | None) -> None:
    """Run the slot's index build for this key; the triggers it covered ask again when it does not land."""
    build, landed = _IndexBuild(stamp), False
    with _CACHE_LOCK:
        _INDEX_BUILDS[root] = build
    try:
        landed = _warm_index(root, stamp, stop) is not False
    finally:
        with _CACHE_LOCK:
            covered, build.covered = build.covered, []
            if landed:
                build.landed = time.monotonic()
            else:
                _INDEX_BUILDS.pop(root, None)
        if not landed:
            for trigger in covered:
                trigger()


def _run_slot(root: Path) -> None:
    """A vault's slot thread: run each pending build once it is ready, until none is pending."""
    try:
        while True:
            gap = warm_coalesce_seconds()  # outside the lock: its warning takes it
            with _CACHE_LOCK:
                shown: str | None = None
                while True:
                    stop = _BUILD_SHUTDOWNS.get(root)
                    jobs = _PENDING.get(root)
                    if not jobs or (stop is not None and stop.is_set()):
                        # In the hold that finds nothing pending, so every trigger either finds the slot
                        # taken and leaves its entry to this thread, or finds it free and starts the next.
                        _PENDING.pop(root, None)
                        _BUILDS.pop(root, None)
                        _BUILD_RECORD.ended(root)  # a wait the trigger or this thread recorded ends with it
                        return
                    ends = _JOB_ENDS.get(root, {})
                    now = time.monotonic()
                    # Of the builds ready now the index goes first: the owner map's key includes the index
                    # generation, so a map built before the index is built again after it, twice per key move.
                    # The cold ones go next, so a map that gave way to one does not start before it. Both rules
                    # end for a build that waited too long: requests that never stop asking would keep it out.
                    ready = {name: _ready_at(waiting, ends.get(name), gap) for name, waiting in jobs.items()}
                    label = min(
                        jobs,
                        key=lambda name: (
                            max(ready[name], now), ready[name] + GIVE_WAY_SECONDS > now, name != _INDEX_LABEL,
                            jobs[name].cold_since is None, ready[name],
                        ),
                    )
                    entry, remaining = jobs[label], ready[label] - now
                    if remaining <= 0.0:
                        del jobs[label]
                        taken = now
                        _RUNNING[root] = running = _Running(
                            label, ready[label] + GIVE_WAY_SECONDS, foreground_priority.StopEvent())
                        if any(waiting.cold_since is not None for waiting in jobs.values()):
                            running.awaited.set()
                        if entry.stamp:
                            _TAKEN_STAMPS.setdefault(root, {})[label] = entry.stamp_at
                        _BUILD_RECORD.started(root, job=label)
                        break
                    if shown != label:
                        _BUILD_RECORD.waiting(root, job=label)
                        shown = label
                    _SLOT_WAKE.wait(remaining)  # a trigger or `stop_builds` wakes it sooner
            outcome = "failed"
            try:
                # A bulk pass: its walks yield to a request in flight, never under a lock one waits on.
                with foreground_priority.bulk(stop=stop):
                    if entry.job is None:
                        stamp = entry.stamp
                        if entry.live:
                            # Read here, before the walk, so what the walk writes is at least as new as the key.
                            stamp = _live_stamp(root) or stamp
                            if stamp != entry.stamp:
                                with _CACHE_LOCK:
                                    # A trigger held back with a key read before this build was taken is covered.
                                    _TAKEN_STAMPS.setdefault(root, {})[label] = taken
                        _build_index(root, stamp, stop)
                    else:
                        entry.job()
                _BUILD_RECORD.succeeded(root, job=label)
                outcome = "done"
                if entry.job is None:
                    _follow_index_build(root)
            except foreground_priority.BulkCancelled as ended_early:
                _BUILD_RECORD.ended(root)
                outcome = "gave way" if isinstance(ended_early, foreground_priority.GaveWay) else "cancelled"
            except Exception as error:  # noqa: BLE001 - the optional stage stays soft-failing
                _BUILD_RECORD.failed(root, error, job=label)
                log.warning("%s background build failed", label, exc_info=True)
            ended = time.monotonic()
            with _CACHE_LOCK:
                _RUNNING.pop(root, None)
                if outcome == "gave way":
                    # Ready again at once, and as old as it was: its last build is still the one before this. What
                    # made it cold was built, since only work that no request waits for gives way.
                    jobs = _PENDING.setdefault(root, {})
                    newer = jobs.get(label)
                    jobs[label] = replace(
                        newer or entry, since=entry.since, cold_since=None if newer is None else newer.cold_since)
                else:
                    _JOB_ENDS.setdefault(root, {})[label] = ended
            # What a save waits for before a recall reads it from this job. The gap bounds the number of lines.
            log.info(
                "background build of the %s: waited %.2f s, ran %.2f s, %s",
                label, taken - entry.since, ended - taken, outcome,
            )
    except BaseException:
        # While this thread is registered no trigger starts another, so the slot is still its own to free.
        with _CACHE_LOCK:
            _BUILDS.pop(root, None)
            _PENDING.pop(root, None)
            _RUNNING.pop(root, None)
            _BUILD_RECORD.ended(root)
        raise


@principal.invocation_scope()
def serve(
    vault_root: Path,
    *,
    turn: str,
    max_chars: int,
    purpose: str | None = None,
    timings: Any = None,
    retrieval_paths: frozenset[str] = frozenset(),
    freshness_key: Any = "",
    index_stale: bool = False,
    continuity: str | None = None,
    anchor: str | None = None,
    lexical_state: str = "not_requested",
    evidence_token: tuple[int, int, int] | None = None,
    evidence_stamp: str | None = None,
    freshness_snapshot: Any = None,
    lexical_seconds: float = 0.0,
    attribution: working_set_heat.Attribution | None = None,
    conversation: working_set_conversation.Conversation | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    trigger: str = "user_turn",
    intent_resolution: working_set.IntentResolution | None = None,
    lexical_admission=None,
    reader=None,
    leads_only: bool = False,
) -> dict[str, Any]:
    """Compile (or reuse) one unguarded packet. Never raises: it abstains instead.

    `conversation` is the caller's bounded conversation (request-scoped). A
    request carrying one is compiled afresh and its packet is never stored:
    keying the cache on it would keep a digest of the text in process memory
    and almost never hit. Refs the audience may not see are dropped here, before
    the compile, exactly as an unknown ref is.

    `lexical_seconds` is what this request's own lexical pass measured,
    passed through to the carry so it can ask the budget for a reserve its
    stage can actually be paid for out of.

    The heat projection is folded and read ONCE here, before the key: the
    key carries the digest of what this caller ranks from, and the same
    profile is handed to the compile, so a packet is always compiled against
    the profile it was keyed on. `attribution` is the caller's derived keys
    (ruling S5-1).

    `lexical_admission` is the request's lexical pass's `query_context`
    (`lexical_evidence`), handed to the compile's dependence check and carry.
    `reader` is a restricted caller's `egress.ReaderView` that the request
    already built after its checkpoint pin; without it the reader's view is
    built here. `leads_only` compiles a turn slice's packet
    (`working_set.compile_packet`), which is cached apart from a full one.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    # The public leaf clamps requests; internal budgets may already reserve carrier prose.
    limit = working_set.clamp_budget(max_chars, minimum=0)
    registry = context_roles.load_roles(root)
    conventions_registry = activation_conventions.load_conventions(root)
    stamp = _key_text(freshness_key)
    from . import find_corpus
    from .governance import egress

    # `None` for the owner, whose flags stay vault-wide; a restricted reader's
    # flags count only the lag in pages it may see (`view_lag`).
    view = reader if reader is not None else egress.visible_page_filter(root, purpose=purpose)
    with working_set._span(timings, "working_set.index"):
        state, index, stale = ensure_index(
            root,
            freshness_stamp=stamp,
            recall_checkpoint=(
                freshness_snapshot.recall_checkpoint("kb") if freshness_snapshot is not None else None
            ),
            visible=view,
        )
    index_stale = index_stale or stale
    if state == READY and index is not None:
        try:
            if index_stale or find_corpus.store_serves(root):
                # A restricted reader is not told of a lag in pages that are gone, so theirs are compared too.
                current = not index_stale and (view is None or index.freshness_stamp() == stamp)
                index.follow_the_vault(view, collections=current)
        except Exception as error:  # noqa: BLE001 - abstains, never raises: unchecked anchors may name pages that are gone
            log.warning("the anchors could not be checked against the vault (%s); abstaining", type(error).__name__)
            state = UNAVAILABLE
    if state != READY or index is None:
        return working_set.abstained_packet(
            reason=state,
            max_chars=limit,
            generation={
                "freshness_key": _key_text(freshness_key),
                "index_generation": 0,
                "continuity": unevaluated_continuity(continuity),
                **registry.generation_block(),
                **conventions_registry.generation_block(),
            },
        )

    def evidence_changed() -> dict | None:
        if evidence_token is None or index.token() == evidence_token:
            return None
        if (
            view is not None
            and evidence_stamp is not None
            and index.freshness_stamp() != evidence_stamp
            and lag_is_withheld(root, evidence_stamp, view)
        ):
            # The catalogue moved only by pages this reader may not see, so the
            # evidence it read and the rows it compiles agree for it.
            return None
        if intent_resolution is not None:
            intent_resolution.invalidate()
        return working_set.abstained_packet(
            reason=UNAVAILABLE,
            max_chars=limit,
            generation={
                "freshness_key": stamp,
                "index_generation": index.generation(),
                "index_stale": True,
                "lexical_evidence": "stale",
                "continuity": unevaluated_continuity(continuity),
                **registry.generation_block(),
                **conventions_registry.generation_block(),
            },
        )

    changed = evidence_changed()
    if changed is not None:
        return changed

    # Outside the try that wraps `compile_packet`, so it gets an abstain-never-raise
    # shape of its own: `serve` promises never to raise, and everything the token
    # touches — the identity read, the codec — is either sqlite or a caller's
    # string. An unreadable token degrades to `stale`, which is what the delta
    # says it must do.
    try:
        continuity_refs, continuity_state = read_continuity(
            continuity,
            identity=index_identity(index),
            roles_hash=registry.roles_hash,
            conventions_hash=conventions_registry.conventions_hash,
        )
    except Exception:  # noqa: BLE001 - the whole operation is additive and abstains
        log.warning("continuity evaluation failed; ignoring the token", exc_info=True)
        continuity_refs, continuity_state = frozenset(), CONTINUITY_STALE
    continuity_passed = continuity_state == CONTINUITY_APPLIED
    try:
        continuity_refs = visible_continuity_refs(
            root, index.anchors(), continuity_refs, purpose=purpose
        )
    except Exception:  # noqa: BLE001 - a ref that cannot be decided is not disclosed
        log.warning("continuity visibility check failed; dropping the refs", exc_info=True)
        continuity_refs = frozenset()

    def _abstain_unavailable() -> dict[str, Any]:
        if intent_resolution is not None:
            intent_resolution.invalidate()
        return working_set.abstained_packet(
            reason=UNAVAILABLE,
            max_chars=limit,
            generation={
                "freshness_key": _key_text(freshness_key),
                "index_generation": index.generation(),
                # The token WAS evaluated on this path, so its real state is
                # reported rather than the pre-index placeholder.
                "continuity": continuity_state,
                **registry.generation_block(),
                **conventions_registry.generation_block(),
            },
        )

    def _abstain_for_budget() -> dict[str, Any]:
        from . import request_budget

        packet = _abstain_unavailable()
        active_budget = request_budget.current()
        block = active_budget.as_response_block() if active_budget is not None else None
        if block is not None:
            packet["request_budget"] = block
        return packet

    # A boundary only: the projection fold is never interrupted, so what it caches is always a complete build.
    if working_set.budget_exhausted("working_set.heat"):
        return _abstain_for_budget()
    with working_set._span(timings, "working_set.heat"):
        with working_set._span(timings, "working_set.heat_profile"):
            heat_profile = working_set_heat.profile(root)
            owner = working_set_heat._owner_request()
        keyed = attribution is not None and bool(attribution.session or attribution.workspace)
        with working_set._span(timings, "working_set.heat_release"):
            released = (
                _heat_release_filter(root, heat_profile, purpose=purpose)
                if keyed or not owner else None
            )
            restricted_view = released is not None and not owner
            if restricted_view:
                # Withheld equals absent for heat (review F2): a caller other than
                # the owner ranks only the pages released to it.
                try:
                    heat_profile = working_set_heat.released_view(heat_profile, released)
                except Exception:  # noqa: BLE001 - an undecidable view ranks nothing
                    log.warning("heat release view failed; ranking none", exc_info=True)
                    heat_profile = working_set_heat.build_profile((), state="empty")
        try:
            with working_set._span(timings, "working_set.heat_marks"):
                marks = visible_marks(
                    root, heat_profile, attribution, purpose=purpose, released=released
                )
        except Exception:  # noqa: BLE001 - a thread that cannot be decided is not ranked
            log.warning("session thread visibility check failed; ranking none", exc_info=True)
            marks = {}
        released_paths = frozenset(heat_profile.all_rows) if restricted_view else None
        heat_digest = working_set_heat.view_digest(
            heat_profile,
            attribution,
            marks=marks,
            continuity_passed=continuity_passed,
            released_paths=released_paths,
        )
        # A caller with no key of its own, or only a token's thread, is never
        # given the vault tier's referent (`working_set_heat.leading`'s
        # `for_referent`), so on a turn that points back its packet differs
        # from a keyed caller's even where both have nothing of their own and
        # share the vault's digest. Only on such a turn: on any other both are
        # compiled alike and still share one entry.
        who = attribution or working_set_heat.Attribution()
        stranger = not (who.workspace or (who.session and not who.thread_only))
        if stranger and working_set_resolve.analyze_turn(
            turn, vocabulary=conventions_registry.conventions.referential
        ).referential:
            heat_digest = hashlib.sha256(f"{heat_digest}:stranger".encode()).hexdigest()[:16]

    if conversation is not None and conversation.present and conversation.refs:
        try:
            seen = visible_continuity_refs(
                root, index.anchors(), frozenset(conversation.refs), purpose=purpose
            )
        except Exception:  # noqa: BLE001 - a ref that cannot be decided is not disclosed
            log.warning("conversation ref visibility check failed; dropping the refs", exc_info=True)
            seen = frozenset()
        conversation = replace(
            conversation, refs=tuple(ref for ref in conversation.refs if ref in seen)
        )
    with_conversation = conversation is not None and conversation.present

    key = cache_key(
        freshness_key=freshness_key,
        index_generation=index.generation(),
        roles_hash=registry.roles_hash,
        conventions_hash=conventions_registry.conventions_hash,
        turn=turn,
        max_chars=limit,
        retrieval_paths=retrieval_paths,
        continuity=continuity,
        anchor=anchor,
        continuity_refs=continuity_refs,
        heat_digest=heat_digest,
        conventions_turn_hash=conventions_registry.turn_hash,
        kinship_digest=working_set_kinship.digest(root),
        day=status_basis.today().isoformat(),
    )
    # A reader other than the owner resolves anchors over its own view
    # (`working_set_resolve.audience_view`), so its packet is neither served
    # from nor stored in this cache: keying it by audience and purpose would be
    # a second copy of the release plane, and purpose never enters a cache key.
    # The owner's identity and hits are exactly what they were.
    cacheable = (
        view is None
        and not with_conversation
        and not index_stale
        and trigger == "user_turn"
    )
    # The band depends on audience. Graph quotes depend on unrestricted source access,
    # which can change while the same owner's anchor index and freshness key stay fixed.
    quote_access = cacheable and working_set.graph_quote_access(root, purpose=purpose)
    cache_identity = (
        str(root.absolute()),
        key,
        lexical_state,
        index.token(),
        working_set.band_audience_allowed(root),
        quote_access,
        leads_only,
        # A correction can land without a change that any part above counts.
        source_corrections.silence(root),
    )
    with _CACHE_LOCK:
        cached = _PACKET_CACHE.get(cache_identity) if cacheable else None
        if cached is not None:
            _PACKET_CACHE.move_to_end(cache_identity)
    if cached is not None and status_basis.matches(cached[1]):
        return copy.deepcopy(cached[0])

    try:
        packet = working_set.compile_packet(
            root,
            turn=turn,
            max_chars=limit,
            purpose=purpose,
            timings=timings,
            retrieval_paths=retrieval_paths,
            index=index,
            freshness_key=_key_text(freshness_key),
            freshness_snapshot=freshness_snapshot,
            continuity_refs=continuity_refs,
            continuity_minted_ns=continuity_minted_ns(continuity) if continuity_passed else None,
            continuity_passed=continuity_passed,
            anchor=anchor,
            lexical_seconds=lexical_seconds,
            heat_profile=heat_profile,
            attribution=attribution,
            marks=marks,
            conversation=conversation if with_conversation else None,
            status_basis=status_basis,
            trigger=trigger,
            _intent_resolution=intent_resolution,
            lexical_admission=lexical_admission,
            reader=reader,
            leads_only=leads_only,
        )
    except (working_set.BudgetExhausted, working_set_index.ManifestReadBudgetExhausted) as exc:
        # A deliberate budget skip, not a bug: `log.info`, no traceback. The
        # broad handler below is for genuine compilation failures and would
        # otherwise log this expected, request-shaped outcome as a WARNING
        # with a full stack trace every time a client's clock simply ran out.
        log.info("activation skipped %s for the request budget", exc)
        return _abstain_for_budget()
    except Exception:  # noqa: BLE001 - the whole operation is additive and abstains
        log.warning("activation compilation failed; abstaining", exc_info=True)
        return _abstain_unavailable()
    # `compile_packet` reports whether a visible ref of a valid token qualified
    # anything; a token that qualified nothing contributed nothing, and
    # `applied` would claim it had.
    if continuity_state == CONTINUITY_APPLIED:
        continuity_state = packet["generation"].get("continuity") or CONTINUITY_STALE
    packet["generation"]["continuity"] = continuity_state
    packet["generation"]["lexical_evidence"] = lexical_state
    changed = evidence_changed()
    if changed is not None:
        return changed
    if packet.get("abstained") and packet.get("abstention", {}).get("reason") == UNAVAILABLE:
        # Resident evidence can recover without changing this packet's cache key.
        return packet
    if index_stale:
        # Transient, so never cached: the scheduled build may leave the vault's
        # rows and the sidecar token exactly as they were, and a cached copy
        # would go on saying `index_stale` after the catalogue caught up.
        packet["generation"]["index_stale"] = True
        return packet
    # A chunk writer can publish without changing the anchor or lexical tokens.
    # Recheck every related attempt instead of caching its publication-dependent result.
    if "related_evidence" in packet["generation"]:
        return packet
    if packet["generation"].get("semantic_evidence") in {
        "warming",
        "busy",
        "unavailable",
    } or lexical_state not in {"available", "not_requested", "agent_choice"}:
        return packet
    # A lane can recover without changing the vault or its catalogue token.
    # Retain this request's coverage, but never cache a transient lookup failure.
    if any(entry.get("reason") in {"lane_failed", "task_lookup_unavailable", "task_lookup_budget"}
           for entry in packet.get("missing", ())):
        return packet
    # A stage the request budget skipped or cut left this packet reduced by this call's clock, not by the vault: a later
    # call has its own. The budget records every such cut, so one rule covers the soft skips that carry no marker; the
    # named marker stays as the packet's own statement of the same cut.
    cut_by_budget = request_budget.current()
    if working_set.ANCHORS_BUDGET_GAP in packet.get("missing", ()) or (
        cut_by_budget is not None and cut_by_budget.yielded()
    ):
        return packet
    from . import reserved_paths

    if not cacheable or reserved_paths.identity_wait_refused():
        return packet  # A packet without a file that the path check had not cleared is not the answer after the check.
    with _CACHE_LOCK:
        _PACKET_CACHE[cache_identity] = (copy.deepcopy(packet), status_basis.dependency)
        _PACKET_CACHE.move_to_end(cache_identity)
        while len(_PACKET_CACHE) > CACHE_SIZE:
            _PACKET_CACHE.popitem(last=False)
    return packet


def _key_text(freshness_key: Any) -> str:
    if isinstance(freshness_key, (list, tuple)):
        return ":".join(str(part) for part in freshness_key)
    return str(freshness_key or "")


LOOKUP_CURRENT = "current"
LOOKUP_STALE = "stale"
LOOKUP_UNAVAILABLE = "unavailable"


class NameLookup(NamedTuple):
    """Whether prose names can be resolved against current lookup evidence."""

    state: str
    checkpoint: Any
    # The live key a stamped build records; empty without a live checkpoint.
    stamp: str
    index_stamp: str

    @property
    def needs_build(self) -> bool:
        return self.state == LOOKUP_STALE and self.index_stamp != self.stamp


def name_lookup(vault_root: Path) -> NameLookup:
    """Read lookup currency in O(1): the live KB checkpoint against the index stamp.

    Only a stamped build advances the stamp, and only a request or a reader
    that refused on staleness asks for one, so any KB write leaves the lookup
    `stale` until then. A checkpoint still settling an external change is
    `stale` too, though no build can help it. `unavailable` means no build can:
    the recall registry is not live or the index is off.
    """
    from . import find_corpus, freshness

    root = Path(vault_root)
    if find_corpus.store_serves(root):
        # The stamp is a file registry checkpoint, which names no store revision, and a store-mode
        # watcher seeds no registry, so no build can make the lookup current (D9).
        return NameLookup(LOOKUP_UNAVAILABLE, None, "", "")
    checkpoint = freshness.live_recall_checkpoint(root, "kb")
    if checkpoint is None:
        return NameLookup(LOOKUP_UNAVAILABLE, None, "", "")
    stamp = name_lookup_stamp(checkpoint)
    index = working_set_index.WorkingSetIndex(root)
    if not index.available():
        return NameLookup(LOOKUP_UNAVAILABLE, checkpoint, stamp, "")
    index_stamp = index.freshness_stamp()
    current = index_stamp == stamp and freshness.recall_checkpoint_is_current(root, "kb", checkpoint)
    return NameLookup(LOOKUP_CURRENT if current else LOOKUP_STALE, checkpoint, stamp, index_stamp)


def name_lookup_stamp(checkpoint: freshness.RecallFreshnessCheckpoint) -> str:
    """The freshness key shared by the name-map publisher and its readers."""
    return _key_text((checkpoint.triple, checkpoint.policy_version, checkpoint.access_policy_fingerprint))


def has_build_owner() -> bool:
    """Whether this runtime schedules the stamped build that `request_lookup_refresh` asks for."""
    return _managed()


def lookup_settled(scan_start: NameLookup, scan_end: NameLookup) -> bool:
    """Whether two readings that bracket a check found the lookup current throughout.

    The name gate refuses on any checkpoint change, so the readings must agree on
    the whole checkpoint, not only the stamp.
    """
    return (
        scan_start.state == scan_end.state == LOOKUP_CURRENT
        and scan_start.checkpoint == scan_end.checkpoint
    )


def request_lookup_refresh(vault_root: Path, lookup: NameLookup) -> None:
    """Schedule the stamped build a stale lookup needs; never on the caller's thread.

    Without it a refused reader stays refused until the next recall. Only a
    managed runtime has a background owner, and a bounded read must not walk
    the vault itself.
    """
    if lookup.needs_build and _managed():
        # Cold: every caller is refused until this build lands, so the gap would only lengthen the refusal.
        _schedule_build(vault_root, freshness_stamp=lookup.stamp, cold=True)


def unevaluated_continuity(continuity: str | None) -> str:
    """The state for a packet that abstained before the token could be checked.

    A token passed to a request that never reached an index was ignored, and
    `stale` is what the contract calls an ignored token. Claiming `applied` would
    be a lie and claiming `absent` would hide that the caller sent one.
    """
    return CONTINUITY_ABSENT if not str(continuity or "").strip() else CONTINUITY_STALE


def maps_continuity_state(continuity: str | None, *, roles_hash: str, conventions_hash: str) -> str:
    """The state a served maps packet reports for the token it was given.

    A token that carries a map generation and was minted under the serving role registry and conventions is
    `applied`: activation compared that generation with the served map's, and `map.unchanged` says whether
    they matched. Any other token (undecodable, an anchors token with no map generation, or one minted under
    other registries, as `read_continuity` rules) is `stale`, and no token is `absent`.
    """
    if not str(continuity or "").strip():
        return CONTINUITY_ABSENT
    held = decode_continuity(continuity)
    if held is None or "map_generation" not in held:
        return CONTINUITY_STALE
    if held["roles_hash"] != str(roles_hash) or held["conventions_hash"] != str(conventions_hash):
        return CONTINUITY_STALE
    return CONTINUITY_APPLIED
