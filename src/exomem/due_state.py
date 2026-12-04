"""The maintained due-state projection — what is due, per audience, right now.

Four audit categories detect time-bound obligations: `prediction_window` and
`unfinished_experiments` (shipped in PR #555 under their own changes, consumed here
unchanged) plus `question_aging` and `supersession_integrity`. Detection was never the
problem. Delivery was: those queues run only when someone explicitly asks for them, and
every hookless client — hosted agents, claude.ai, ChatGPT — never asks.

This module is the layer that makes an answer cheap enough to ride on ordinary responses.

**Why maintained rather than computed or cached.** A per-call computation cannot ride on a
mutating response, because the write that would carry it is the write that invalidates it.
And "cache the attention summary" is a cache of something that is rebuilt on every call —
there is nothing there to cache. So the projection is persisted beside the review state and
kept honest four ways: an incremental delta on write for the categories a written page can
participate in; a day-boundary re-bucket that is a date comparison rather than a rescan;
reconcile as the healer after out-of-band edits; and one background recomputation as the
recovery path when the persisted state is missing or unreadable.

**Why every entry carries a date.** A `check_by` passes at midnight with nothing happening,
and no generation token, mtime or content hash can see that. The projection therefore stores
the candidates that are NOT yet due alongside the items that are, each with the date it
becomes due, so promotion at a day boundary needs no parse and no audit — only a comparison
against dates already on disk.

**Why the scan runs against a far-future date.** The stored set is "every obligation this
vault will EVER owe", produced by running the shipped predicates with `today` set past every
authored date. That is deliberately not a horizon: a horizon would be one more invented
number, and the alternative — a second, forward-looking copy of each predicate — would be
two definitions of "due" that drift. Running the real predicate once and bucketing by the
authored date it already reports keeps exactly one definition. It is safe because every
finding's `signal_version` is derived from authored state and never from today, so the
review identity and fingerprint a far-future scan produces are the ones the real surface
produces.

**Why the write path never recomputes.** Cost, not locking. A full recompute is roughly
thirty times a delta and, unlike the delta, scales with the corpus — so putting one on the
write path would make write latency a function of vault size, which is the failure this
projection exists to avoid. (The seam it hangs on is the one #538 built for
`structure_suggestion`. Whether that seam is inside the mutation critical section depends
on the command: `writer_lease._NARROW_BOUNDARY_COMMANDS` release their guards before
`_commit_existing` returns, so for those it is post-lock, and it is inside only for
wide-boundary commands or under `EXOMEM_WIDE_MUTATION_BOUNDARY`. The bound has to hold
either way, which is why it is argued from cost rather than from the lock.) So a write
applies a bounded delta and nothing else; when there is no persisted state to delta, the
write stays silent and the next read surface schedules recovery outside any lock. The
advisory remains silent until recovery is ready. A quiet first write and first read are
the correct trade.

**A read surface may schedule a write.** Recovery persists: `served_entries` on a vault
with no projection starts one daemon worker which recomputes and saves `.due-state.json`
into the KB directory. The caller gets no advisory until that work is ready; a derived
counter must never turn an interactive read into a vault-sized audit. Where persistence is
refused the projection is kept in process instead (see `_remember_unpersisted`) so an
unpersistable vault recomputes once per process rather than once per read.

**Concurrency, and what is deliberately not solved.** The lock here is a `threading.Lock`,
so it orders deltas within one process and not across processes. Two sessions in two
processes can lose one delta (last `os.replace` wins), and a `reconcile` triggered from a
read can overwrite a concurrent delta with a slightly older snapshot. That is accepted
rather than overlooked: every delta is re-derivable from authored state, `reconcile` is the
named healer for exactly this class of drift, and the failure mode is a count that is
briefly stale — never a wrong write to the vault, and never a disclosure. A file lock on the
projection would add a cross-process serialization point to the write path to protect an
advisory counter, which is a worse trade.

**Egress before counting, always.** A count is an aggregate, and the governance plane's
silence rule extends to aggregates. The persisted projection is server-internal and is never
served raw: item paths are filtered through the release plane for the requesting audience
and only then counted, ordered and truncated. A withheld item contributes nothing to any
count, reference list or ordering, and the served view is byte-identical to the same vault
with the item absent.

Nothing here judges, ranks, or writes to the vault. The only file it writes is its own
projection state.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass, fields, is_dataclass
from itertools import chain, islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import call_spans, owner_relation_review, page_ids, published_admission
from . import promotions as promotions_module
from . import review_state as review_state_module
from .collection_store.preview import (
    bound_writer,
    canonical_read,
    selected_projection_writer,
    selected_writer,
)
from .kbdir import managed_form, managed_join, managed_respell
from .planning_values import PlanningValues

if TYPE_CHECKING:
    from .record_formats import AdapterSnapshot
    from .structured_collections import CollectionManifest

log = logging.getLogger(__name__)

# 3 adds `SOURCE_BACKLOG`: a stored projection without it would read as "no Source is
# outstanding" until the next reconcile, so the version change forces the rebuild.
# 4 moves `SIDE_FAMILY` to its own file. v3 code would read a v4 main file as
# "no candidates", so the bump makes a rolled-back runtime rebuild instead.
# 5 adds `EPISODE_BACKLOG`, for the same reason as 3.
# 6 adds `note_cohesion`, for the same reason as 3.
# 7 adds `ownership_review`, for the same reason as 3.
# 8 adds `name_drift`, for the same reason as 3.
# 9 adds `owner_relation_missing`, for the same reason as 3.
SCHEMA_VERSION = 9
STATE_FILENAME = ".due-state.json"

#: The family persisted beside the projection rather than in it. Only `reconcile`
#: changes it, and it was 97% of a large vault's projection, so every write delta
#: that saved the projection rewrote and fsynced tens of megabytes it never
#: touched. In memory the payload keeps one shape; only `save` and `load` split it.
SIDE_FAMILY = "collection_candidate"
SIDE_FILENAME = ".due-state-candidates.json"
#: Set in the main file by `save`, so `load` can tell a missing side file (unknown:
#: rebuild) from a projection that never had the family (a hand-written fixture).
_SIDE_KEY = "side_files"

#: The one backlog family: captured Sources that no live note compiles, due from their capture
#: date. A write settles it through the Sources the written page cites, not through the page
#: itself, and it sorts after every dated obligation, so a large import cannot fill the
#: five-slot `top` that a due prediction needs.
SOURCE_BACKLOG = "unprocessed_source"

#: The episode backlog family: a conversation recap whose live revision holds a Decided line
#: that no recap cited by a live page holds. It is a sibling of `SOURCE_BACKLOG`, not part of
#: it, because recaps are skipped there, and it ships `off` (`review_state.DEFAULT_DISPOSITIONS`).
EPISODE_BACKLOG = review_state_module.EPISODE_BACKLOG

#: The vault-wide name-drift family: one row while any page's file name differs from its title's
#: name.
#: It is recompute-only. A page write does not settle it: the whole drifted set is the row, so the
#: write path would need a vault scan. `reconcile` rebuilds it, and so does a curation run that
#: renamed pages, when it ends (`schedule_name_drift_refresh`). After the ownership and cohesion
#: questions, because a stale name is housekeeping and a page's home is not.
NAME_DRIFT = "name_drift"

#: The person pages that name their relationship to the owner and hold no relation to the owner's page.
#: It is recompute-only like `NAME_DRIFT`: a write cannot settle it, because the answer is a graph read
#: that the page's own save has not reached yet. `reconcile` rebuilds it, and the review listing audits
#: the family live. It follows name drift: a missing link is housekeeping, as a stale name is.
OWNER_RELATION_MISSING = owner_relation_review.CATEGORY

#: The families served to the owner only, because each count or row moves with a page that a restricted
#: caller may not see. Such a caller gets the item from its own audit, which reads the page as absent.
OWNER_QUEUES: tuple[str, ...] = (EPISODE_BACKLOG, NAME_DRIFT, OWNER_RELATION_MISSING)

#: The four due-state categories, in the tiebreak preference the attention surface
#: already uses. `prediction_window` leads because it fires on a date a human wrote
#: down; `supersession_integrity` follows because it is the only defect among them;
#: the last two report candidates against thresholds nobody authored.
PROJECTION_CATEGORIES: tuple[str, ...] = (
    "prediction_window",
    "supersession_integrity",
    "unfinished_experiments",
    "question_aging",
    # Last for the reason it is last in the attention union: it reports an
    # authored binding rather than an authored date, and it is the newest.
    "unreflected_outcomes",
    "unreflected_observations",
    "recurring_outcomes",
    "collection_candidate",
    "artifact_role_promotion",
    "transient_state_review",
    # Last: backlogs rather than obligations (see `BACKLOG_CATEGORIES`).
    "ownership_review",
    "note_cohesion",
    NAME_DRIFT,
    OWNER_RELATION_MISSING,
    SOURCE_BACKLOG,
    EPISODE_BACKLOG,
)

#: The backlog families, in served order after every dated obligation; a write's own
#: due-state block leaves them out. `ownership_review` and `note_cohesion` report a question
#: this system chose to ask, not an authored date. Each leads because a page that may sit in
#: the wrong home, or that outgrew its subject, is nearer to work than a capture or a recap
#: nobody compiled; ownership leads cohesion because a page's home decides what its size
#: means. The Source backlog leads the episode backlog. Counts are exact; nothing here is
#: capped.
BACKLOG_CATEGORIES: tuple[str, ...] = (
    "ownership_review",
    "note_cohesion",
    NAME_DRIFT,
    OWNER_RELATION_MISSING,
    SOURCE_BACKLOG,
    EPISODE_BACKLOG,
)

#: The categories a single write can soundly settle in full on its own.
DELTA_CATEGORIES: tuple[str, ...] = (
    "prediction_window",
    "unfinished_experiments",
    "question_aging",
    "unreflected_outcomes",
    "unreflected_observations",
    "recurring_outcomes",
    "artifact_role_promotion",
    "transient_state_review",
    "ownership_review",
    "note_cohesion",
)

#: The subset a PAGE write settles. `unreflected_outcomes` is not one of them:
#: it is a property of a bound COLLECTION PAIR, so an ordinary page write can
#: neither produce it nor prove its absence. Clearing it from the written path
#: would silently drop a finding that only the structured delta below owns —
#: the same reasoning `DELTA_DEFECTS` applies within a split category, applied
#: across two different write shapes.
PAGE_DELTA_CATEGORIES: tuple[str, ...] = (
    "prediction_window",
    "unfinished_experiments",
    "question_aging",
    "artifact_role_promotion",
    "transient_state_review",
    "ownership_review",
    "note_cohesion",
)

#: The remainder: what a STRUCTURED write settles, keyed by plan-item path rather
#: than by the path the write touched. Derived from the two above rather than
#: restated, so `DELTA_CATEGORIES` stays the single answer to "what can one write
#: settle" and the two shapes partition it instead of drifting apart.
STRUCTURED_DELTA_CATEGORIES: tuple[str, ...] = tuple(
    category for category in DELTA_CATEGORIES if category not in PAGE_DELTA_CATEGORIES
)

#: Categories a write can settle only PARTLY, listed with the defects it may touch.
#:
#: `supersession_integrity` reports two defects with different scopes.
#: `dangling_pointer` is page-local: whether THIS page's `superseded_by` resolves
#: is decided by this page and the link target, so a write that repairs a rotted
#: pointer must clear the finding immediately — it is the only `warn` category
#: here and the one a user acts on at once, so nagging after the fix is the worst
#: possible behaviour. `multi_headed_chain` is a property of a CHAIN: whether
#: writing page B forks a chain depends on what other pages point at B's
#: predecessor, and answering that needs a reverse scan the write path cannot
#: afford. A delta that recomputed the whole category from one page would DELETE
#: a fork the full pass found, so the multi-head half is left to `reconcile` —
#: the healer D5 names for cross-page truth — while the page-local half updates
#: on the write. Stored entries carry their `defect` so the two can be told apart.
DELTA_DEFECTS: dict[str, tuple[str, ...]] = {
    "supersession_integrity": ("dangling_pointer",),
}

#: How many item references the wire block may carry. Small on purpose: the block
#: is an invitation to consult the review surface, not a replacement for it.
TOP_LIMIT = 5

#: Set on a served row that review state has dismissed or snoozed. The row stays in
#: the served result so `outstanding` can count it; `block` and `served_entries`
#: leave it out. Server-internal, never on the wire.
TRIAGED = "triaged"

# PROVISIONAL: tune from observed behavior, never from preference.
OBSERVATION_GRACE_HOURS = 24
OBSERVATION_LOOKBACK_DAYS = 90
#: The grouped `unreflected_observations` entry that stands for every existing
#: page a Records collection's claims newly cover. Recompute-only.
BACKFILL_KIND = "backfill"

#: Past every date a human could plausibly author, so one pass over the shipped
#: predicates yields every obligation the vault will ever owe. See the module
#: docstring for why this is a sentinel and not a tuning horizon.
_FAR_FUTURE = dt.date(9999, 12, 31)

#: What `supersession_integrity` publishes when the page it flagged carries no
#: authored date at all (`audit` floors it at `dt.date.min`). It is a "due since
#: forever" placeholder, not a real date, so serving sorts it LAST rather than
#: letting it take every slot in a five-item `top` ahead of real overdue work.
_NO_DATE = dt.date.min.isoformat()

_LOCK = threading.Lock()

#: Emission governance state, keyed by (session, audience, vault). In memory by
#: design: it is per-conversation presentation state, not a durable fact about the
#: vault, and persisting it would make a server restart change what an agent is
#: told. The vault is in the key because one process can serve several.
_EMISSION: dict[tuple[str, str, str, str], str] = {}
_EMISSION_CAP = 512

#: Projections for vaults whose state file could not be written (a read-only KB
#: directory, a mount that refuses the replace). Without this, every read surface
#: on such a vault pays a full four-category audit instead of reusing one.
_UNPERSISTED: dict[str, dict[str, Any]] = {}
_UNPERSISTED_CAP = 8

#: Vaults whose missing or unreadable projection is currently being rebuilt. A
#: set is enough: callers never wait for the result, and the completed projection
#: itself becomes the durable readiness signal. Entries exist only for the life
#: of one worker, so the registry cannot grow with the number of vaults served.
_WARMING: set[str] = set()
#: The (vault, job) pairs running in a background worker (`_in_background`): the ownership
#: rotation and the name-drift refresh. One worker per job and vault at a time.
_BACKGROUND: set[tuple[str, str]] = set()
_BACKGROUND_LOCK = threading.Lock()

#: The fallback session key for stdio and CLI, where the transport supplies no
#: session identity. One key per process lifetime, which is exactly the scope of
#: a stdio conversation.
_PROCESS_SESSION_KEY = f"process:{uuid.uuid4().hex}"


# --------------------------------------------------------------------------
# persistence
# --------------------------------------------------------------------------


def state_path(vault_root: Path) -> Path:
    """Beside the review state, and for the same reason: this is derived bookkeeping."""
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / STATE_FILENAME


def side_path(vault_root: Path) -> Path:
    """Where `SIDE_FAMILY` is persisted, beside the projection."""
    return state_path(vault_root).with_name(SIDE_FILENAME)


def _projection_token(vault_root: Path) -> tuple[Any, Any] | None:
    """Identity of the projection's bytes across both files, or None when it is absent."""
    main = _file_token(state_path(vault_root))
    if main is None:
        return None
    return (main, _file_token(side_path(vault_root)))


def _read_json(path: Path) -> Any:
    from . import vault

    return json.loads(vault.read_bytes_without_pinning(path).decode("utf-8"))


@call_spans.timed("due_state.load")
def load(vault_root: Path) -> dict[str, Any] | None:
    """Return the persisted projection, or None when it is missing or unusable.

    Never raises. A projection is derived state: an unreadable one is a reason to
    recompute, never a reason to fail a caller who asked about something else.
    """
    path = state_path(vault_root)
    if not path.exists():
        return None
    try:
        payload = _read_json(path)
        if not isinstance(payload, dict) or payload.get("version") != SCHEMA_VERSION:
            return None
        categories = payload.get("categories")
        if not isinstance(categories, dict):
            return None
        if SIDE_FAMILY in (payload.pop(_SIDE_KEY, None) or ()):
            side = _read_json(side_path(vault_root))
            if (
                not isinstance(side, dict)
                or side.get("version") != SCHEMA_VERSION
                or not isinstance(side.get("entries"), dict)
            ):
                return None
            categories[SIDE_FAMILY] = side["entries"]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        log.debug("due-state projection unreadable at %s; recomputing", path)
        return None
    return payload


#: The last parsed projection per vault, beside the file token it was read under.
_SHARED: dict[str, tuple[tuple[Any, Any], dict[str, Any]]] = {}
_SHARED_LOCK = threading.Lock()
_SHARED_CAP = 8


def _load_shared(vault_root: Path) -> dict[str, Any] | None:
    """`load` for the read paths: parsed once per projection file, then shared.

    The projection reaches about 20 MB on a large vault, and decoding it cost
    0.3 s on every activation. `save` only ever replaces the file, so its token
    names its bytes. The token is taken before the read, so a file replaced in
    between is parsed again on the next call, never served stale. Callers never
    change the result; a writer copies the branches its delta changes.
    """
    token = _projection_token(vault_root)
    if token is None:
        return None
    key = str(vault_root)
    with _SHARED_LOCK:
        hit = _SHARED.get(key)
    if hit is not None and hit[0] == token:
        return hit[1]
    payload = load(vault_root)
    if payload is not None:
        with _SHARED_LOCK:
            _SHARED.pop(key, None)
            if len(_SHARED) >= _SHARED_CAP:
                _SHARED.pop(next(iter(_SHARED)), None)
            _SHARED[key] = (token, payload)
    return payload


def projected(
    vault_root: Path, pairs: Iterable[tuple[str, str]]
) -> frozenset[tuple[str, str]] | None:
    """The `(category, path)` pairs for which the stored projection holds an entry.

    One read of the projection for the whole set. None when the projection cannot be read: a
    caller must not read that as "resolved".
    """
    payload = _load_shared(vault_root)
    if payload is None:
        return None
    categories = payload.get("categories") or {}
    return frozenset(
        (category, path)
        for category, path in pairs
        if isinstance(categories.get(category), dict)
        and _unbucket(categories[category].get(path))
    )


def _remember_written(
    vault_root: Path,
    written: tuple[Any, Any],
    on_disk: tuple[Any, Any] | None,
    payload: dict[str, Any],
) -> None:
    key = str(vault_root)
    with _SHARED_LOCK:
        _SHARED.pop(key, None)
        if on_disk != written:
            return
        if len(_SHARED) >= _SHARED_CAP:
            _SHARED.pop(next(iter(_SHARED)), None)
        _SHARED[key] = (written, payload)


def _replace_json(path: Path, payload: Any) -> tuple[tuple[int, int, int], int]:
    """Atomically replace `path` with `payload`; return the written token and size."""
    from . import vault

    handle_fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8", newline="\n") as handle:
            # Compact separators, sorted keys: the main file is rewritten and
            # fsynced on every governed write that changes it, so its size is
            # a per-write cost.
            # Indentation cost ~2.5x for a machine-read file nobody diffs;
            # `sort_keys` stays for determinism.
            # Stream the payload to avoid allocating another full-size string.
            json.dump(
                payload,
                handle,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            info = os.fstat(handle.fileno())
        vault.replace_tolerating_transient_sharing(lambda: os.replace(temp_name, path))
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return (info.st_ino, info.st_mtime_ns, info.st_size), info.st_size


@call_spans.timed("due_state.save")
def save(vault_root: Path, payload: dict[str, Any]) -> None:
    """Atomically replace the projection state. Best effort; never raises.

    The saved payload becomes the shared parse-cache entry every reader gets,
    so a caller never edits it, or anything `reconcile` or a delta returns,
    after this call.

    `SIDE_FAMILY` goes to its own file, first, and only when it is not the
    branch the shared entry already holds for that file: a write delta copies
    `categories` shallowly and carries the branch by reference, so the identity
    check is exact. A reader in another process may pair a new side file with
    the old main file for one rename. Two writers can also leave a torn pair: a
    delta's whole save landing between `reconcile`'s side and main writes keeps
    the old candidates beside the new main file until the next reconcile, since
    `reconcile` does not hold `_LOCK`. Each half is the last-replace-wins lost
    update the projection already accepts, and the families are independent.
    """
    call_spans.measure(call_spans.PROJECTION_SAVE_ATTEMPTS)
    path = state_path(vault_root)
    key = str(vault_root)
    try:
        from . import state_paths

        state_paths.ensure_vault_state_dir(vault_root)
        categories = payload.get("categories") or {}
        main = dict(payload)
        side_written: tuple[int, int, int] | None = None
        saved_bytes = 0
        if SIDE_FAMILY in categories:
            main["categories"] = {
                name: entries for name, entries in categories.items() if name != SIDE_FAMILY
            }
            main[_SIDE_KEY] = [SIDE_FAMILY]
            with _SHARED_LOCK:
                hit = _SHARED.get(key)
            on_disk_side = _file_token(side_path(vault_root))
            if (
                hit is not None
                and on_disk_side is not None
                and hit[0][1] == on_disk_side
                and (hit[1].get("categories") or {}).get(SIDE_FAMILY)
                is categories[SIDE_FAMILY]
            ):
                side_written = on_disk_side
            else:
                side_written, size = _replace_json(
                    side_path(vault_root),
                    {"version": SCHEMA_VERSION, "entries": categories[SIDE_FAMILY]},
                )
                saved_bytes += size
        main_written, size = _replace_json(path, main)
        saved_bytes += size
        call_spans.measure(call_spans.PROJECTION_SAVES)
        call_spans.measure(call_spans.PROJECTION_SAVED_BYTES, saved_bytes)
        # Write-through: the next read would otherwise re-parse the files this
        # call just serialised. Bind the entry to the written identities and keep
        # it only if the destinations still show them; a concurrent replace
        # between the two leaves a different token, so the entry is dropped and
        # the next read parses the disk.
        _remember_written(
            vault_root, (main_written, side_written), _projection_token(vault_root), payload
        )
    except Exception:  # noqa: BLE001 — a projection write never breaks a caller
        with _SHARED_LOCK:
            _SHARED.pop(key, None)
        log.debug("could not persist the due-state projection", exc_info=True)


#: The emission ledger lives beside the projection, not inside it. It changes
#: on every delivered advisory; the projection changes on every governed
#: write that changes state. Keeping them in one file made each delivery rewrite the whole
#: projection (20 MB, ~600 ms on the personal vault) and, worse, made every
#: read look like a state change to anything keyed on the projection file.
EMISSION_FILENAME = ".due-state-emission.json"

#: The projection's only bookkeeping key: a copy of the sidecar ledger above.
_BOOKKEEPING_KEY = "emission"


def emission_path(vault_root: Path) -> Path:
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / EMISSION_FILENAME


def _read_emission_file(vault_root: Path) -> dict[str, Any] | None:
    """The sidecar ledger, or None when it is absent or unreadable."""
    path = emission_path(vault_root)
    if not path.exists():
        return None
    try:
        from . import vault

        raw = json.loads(vault.read_bytes_without_pinning(path).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        log.debug("due-state emission ledger unreadable at %s", path)
        return None
    return raw if isinstance(raw, dict) else None


def _write_emission_file(vault_root: Path, section: dict[str, Any]) -> bool:
    """Atomically replace the sidecar ledger. Best effort: False when it could not be written."""
    path = emission_path(vault_root)
    try:
        from . import state_paths, vault

        state_paths.ensure_vault_state_dir(vault_root)
        handle_fd, temp_name = tempfile.mkstemp(
            prefix=f".{EMISSION_FILENAME}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(handle_fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(section, handle, sort_keys=True, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            vault.replace_tolerating_transient_sharing(lambda: os.replace(temp_name, path))
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except Exception:  # noqa: BLE001 — a ledger write never breaks a caller
        log.debug("could not persist the due-state emission ledger", exc_info=True)
        return False
    return True


def _ledger_section(vault_root: Path, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """The current ledger: the sidecar when it exists, else the section a projection carries.

    A projection written before the sidecar existed is the ledger's seed; the
    first bump copies it out. `payload` spares a second load when the caller
    already holds the projection.
    """
    section = _read_emission_file(vault_root)
    if section is not None:
        return _emission_section({"emission": section})
    if payload is None:
        payload = _load_shared(vault_root) or _UNPERSISTED.get(str(vault_root))
    return _emission_section(payload)


#: Read-modify-write on the sidecar is serialised within a process; two
#: deliveries or a delivery racing a governed write must not lose a count.
_LEDGER_LOCK = threading.Lock()
_LEDGER_WRITE_FAILED: set[str] = set()


def _bump_ledger(
    vault_root: Path,
    payload: dict[str, Any] | None,
    *,
    writes: int = 0,
    emissions: int = 0,
    last_digest: str | None = None,
    due_total: int | None = None,
) -> dict[str, Any]:
    """Apply a delta to the ledger, persist the sidecar, and return what the sidecar now holds.

    The sidecar is the ledger of record and the projection carries a copy of
    it, so the copy must never run ahead: when the sidecar cannot be written
    the bump is lost -- exactly what a failed projection save lost before --
    and the caller gets the unbumped section to copy. A copy that was ahead
    would be silently outvoted by the stale sidecar on every later read, and
    nothing would heal it.
    """
    with _LEDGER_LOCK:
        before = _ledger_section(vault_root, payload)
        section = _emission_delta(
            {"emission": before},
            writes=writes,
            emissions=emissions,
            last_digest=last_digest,
            due_total=due_total,
        )
        if _write_emission_file(vault_root, section):
            return section
    key = str(vault_root)
    if key not in _LEDGER_WRITE_FAILED:
        _LEDGER_WRITE_FAILED.add(key)
        log.warning(
            "due-state emission ledger could not be written at %s; counts from "
            "this process are lost until it can be",
            emission_path(vault_root),
        )
    return before


# --------------------------------------------------------------------------
# computation
# --------------------------------------------------------------------------


def _due_since(finding: Any) -> str | None:
    """The date this finding's obligation came (or comes) due, from authored state.

    Derived from each category's own already-published `meta` rather than
    recomputed, so the two #555 categories are consumed exactly as they ship and
    this module never carries a second opinion about when a prediction is due.
    """
    meta = finding.meta or {}
    category = finding.category
    if category == "prediction_window":
        return str(meta.get("check_by") or "") or None
    if category == "unfinished_experiments":
        started = str(meta.get("started") or "")
        duration = meta.get("duration_days")
        if not started or not isinstance(duration, int):
            return None
        try:
            # The window is exceeded, not merely reached, on the day after it
            # closes — `_check_unfinished_experiments` treats the edge as inside.
            return (dt.date.fromisoformat(started) + dt.timedelta(days=duration + 1)).isoformat()
        except ValueError:
            return None
    value = str(meta.get("due_since") or "")
    return value or None


def observation_due_at(observed_at: Any) -> str | None:
    """The exact instant an observation leaves its grace window."""
    moment = _datetime(observed_at)
    if moment is None:
        return None
    return (moment + dt.timedelta(hours=OBSERVATION_GRACE_HOURS)).isoformat()


def _entry(vault_root: Path, finding: Any, refs: dict[str, str]) -> dict[str, Any] | None:
    """Compose one stored entry: review identity, fingerprint, path and due date."""
    from . import attention as attention_module

    due = _due_since(finding)
    if due is None:
        return None
    target_ref = str((finding.meta or {}).get("observation_ref") or "") or refs.get(
        finding.path
    )
    if not target_ref:
        return None
    partition = str((finding.meta or {}).get("review_partition") or "")
    identity = f"{target_ref}:{partition}" if partition else target_ref
    review_id = review_state_module.item_id(identity)
    reason = attention_module._reason(finding.category, 1, finding)
    related_paths = sorted(
        {path for path in (finding.paths or []) if path != finding.path}
    )
    related_refs = [refs[path] for path in related_paths if path in refs]
    return {
        "ref": review_state_module.review_ref(review_id),
        "item_id": review_id,
        # The ONE shared composer -- see review_state.component_fingerprint for why
        # composing this by hand here silently broke dismissal for every carrier.
        "fingerprint": review_state_module.component_fingerprint(
            target_ref=target_ref,
            reason=reason,
            related_refs=related_refs,
        ),
        # Server-internal: the served view filters on these and never emits them.
        "path": finding.path,
        "due": due,
        # Present only where a category reports more than one kind of defect;
        # `DELTA_DEFECTS` uses it to update one half of a category on a write.
        **(
            {"defect": str((finding.meta or {}).get("defect"))}
            if (finding.meta or {}).get("defect")
            else {}
        ),
        # Server-internal, for a family whose finding depends on OTHER pages:
        # the primitives plus the joined `(path, key)` pairs, so serving under a
        # narrower audience can drop the withheld ones and rebuild the finding
        # through the family's own composer. Without it the stored count is the
        # WRITER's count, and an audience that may not see a joined record still
        # reads it in the total.
        **({"component": finding.component} if finding.component else {}),
        # The candidate serve order reads the stored meta, and the review listing rebuilds the
        # name-drift item from it (`name_drift_reading`) instead of scanning the vault per request.
        **(
            {"meta": dict(finding.meta or {})}
            if finding.category in ("collection_candidate", NAME_DRIFT)
            else {}
        ),
    }


def entry_for(vault_root: Path, finding: Any) -> dict[str, Any] | None:
    """The stored entry one finding yields, for a carrier that must share the projection's identity.

    A write-time carrier asks "has this been triaged?" of the review-state store. It
    composes the answer's key here so the item id and fingerprint it reads are the ones
    the projection stored and the triage surface records.
    """
    return _entry(
        vault_root, finding, review_state_module.refs_for_paths(vault_root, [finding.path])
    )


def observation_facets_component(
    facets: Mapping[str, Iterable[str]] | None,
) -> dict[str, Any]:
    """The stored, folded page facets an observation component carries, if any."""
    from . import collection_claims

    folded = collection_claims.normalize_match(facets)
    return {"facets": {key: sorted(values) for key, values in folded.items()}} if folded else {}


def _entries_from_findings(
    vault_root: Path, findings: list[Any]
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Group findings into the persisted `{category: {path: {open, pending}}}` shape."""
    paths = sorted({finding.path for finding in findings} | {
        path for finding in findings for path in (finding.paths or [])
    })
    refs = {
        finding.path: finding.component["origin_ref"]
        for finding in findings if finding.component and finding.component.get("origin_ref")
    }
    missing = [path for path in paths if path not in refs]
    if missing:
        refs.update(review_state_module.refs_for_paths(vault_root, missing))
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for finding in findings:
        entry = _entry(vault_root, finding, refs)
        if entry is None:
            continue
        out.setdefault(finding.category, {}).setdefault(finding.path, []).append(entry)
    return out


def _refs_resolver(
    vault_root: Path, payload: dict[str, Any], keep: Any = None
) -> Callable[[list[str]], dict[str, str]]:
    """Resolve review refs for a whole serve with one sidecar lookup, not one per entry.

    Every path a recomposed entry can name is already in the projection: the
    entry's own path, the pages of its units, its joined records. So the first
    call resolves that universe in one batch and later calls answer from it; a
    path outside it (there should be none) falls through to a direct lookup.
    Measured on the personal vault, the per-entry lookups were 590 sidecar
    connections and 5 s of a 25 s recall.

    The universe is filtered by `keep` first: a path this audience may not see
    never reaches the sidecar, exactly as before, when only survivors were
    looked up. That matters beyond disclosure -- a lookup for a path the refs
    sidecar has not indexed heals it, so an unfiltered batch would also widen
    the write trigger and the cold-sidecar worst case of the call it speeds up.
    """
    cache: dict[str, str] | None = None

    def universe() -> list[str]:
        paths: set[str] = set()

        def add(value: Any) -> None:
            if type(value) is str and value and (keep is None or keep(value)):
                paths.add(value)

        categories = payload.get("categories")
        if not isinstance(categories, Mapping):
            return []
        for pages in categories.values():
            if not isinstance(pages, Mapping):
                continue
            for page_path, entries in pages.items():
                add(page_path)
                if not isinstance(entries, Mapping):
                    continue
                for bucket in entries.values():
                    for entry in bucket if isinstance(bucket, list) else ():
                        if not isinstance(entry, Mapping):
                            continue
                        add(entry.get("path"))
                        for item in entry.get("paths") or ():
                            add(item)
                        component = entry.get("component")
                        if not isinstance(component, Mapping):
                            continue
                        add(component.get("path"))
                        add(component.get("page_path"))
                        add(component.get("collection"))
                        for row in component.get("units") or ():
                            if isinstance(row, Mapping):
                                add(row.get("page"))
                        for record in component.get("reflecting_records") or ():
                            if isinstance(record, Mapping):
                                add(record.get("path"))
                        for pair in component.get("joined") or ():
                            if isinstance(pair, (list, tuple)) and pair:
                                add(pair[0])
        return sorted(paths)

    def resolve(paths: list[str]) -> dict[str, str]:
        nonlocal cache
        if cache is None:
            known = universe()
            cache = dict(review_state_module.refs_for_paths(vault_root, known)) if known else {}
        missing = [path for path in paths if path not in cache]
        if missing:
            cache.update(review_state_module.refs_for_paths(vault_root, missing))
        return {path: cache[path] for path in paths if path in cache}

    return resolve


def _survivors_only(
    vault_root: Path,
    entry: dict[str, Any],
    keep: Any,
    routing: _ProjectionRouting,
    refs: Callable[[list[str]], dict[str, str]] | None = None,
    *,
    claims: Mapping[str, Any] | None = None,
    check_observation_version: bool = True,
) -> dict[str, Any] | None:
    """Re-derive one entry from the joined pages THIS audience may see.

    The projection is shared across audiences and is built once, by whoever
    wrote last. Filtering only the entry's own `path` was therefore not enough
    for a family whose finding is a statement about OTHER pages: an item whose
    joined records are all withheld still contributed a row, a count and a
    review reference to an audience that may not know the records exist.

    So the entry carries the joined `(path, key)` pairs, and the ones this
    audience may not see are dropped HERE, at serve. No survivor is no finding.
    Fewer survivors is a DIFFERENT finding, and it is recomposed through
    `audit.unreflected_component` -- the family's own composer, the same one the
    audit pass calls -- so the fingerprint this audience is offered is the one a
    fresh audit under that audience would produce, and a dismissal taken here
    still matches. Composing it any other way is how dismissal silently breaks.

    Entries with no component (every other category) are returned unchanged.

    `refs` resolves review refs for the recomposed finding's paths; a serve
    passes one `_refs_resolver` so every entry shares a single sidecar lookup.
    """
    component = entry.get("component")
    if not isinstance(component, dict):
        return entry
    if refs is None:
        direct = review_state_module.refs_for_paths

        def refs(paths: list[str]) -> dict[str, str]:
            return direct(vault_root, paths)
    if component.get("family") in {"artifact_role_promotion", "transient_state_review"}:
        return entry
    if component.get("family") == "collection_candidate":
        from . import audit as audit_module
        from . import collection_candidate

        visible_rows = [
            dict(row)
            for row in component.get("units") or ()
            if isinstance(row, Mapping)
            and type(row.get("page")) is str
            and keep(str(row["page"]))
        ]
        covered = {
            term
            for target in routing()
            for term in target.claims
        }
        projects = component.get("project_terms") or ()
        common = component.get("common_terms") or ()
        # Only this entry's own term is recomposed: a term's candidacy depends
        # on nothing but the units that carry it, so restricting the detector
        # is exact, and it is what turns O(terms x units) per entry into O(units).
        # The distinctiveness verdict is the full table's, stored with the entry.
        candidates = collection_candidate.detect(
            visible_rows,
            covered_terms=covered,
            project_terms=projects,
            terms=(str(component.get("term") or ""),),
            common_terms=common,
        )
        candidate = next(
            (item for item in candidates if item.term == component.get("term")), None
        )
        if candidate is None:
            return None
        finding = audit_module._collection_candidate_finding(
            candidate,
            visible_rows,
            project_terms=projects,
            common_terms=common,
        )
        if finding is None:
            return None
        paths = sorted({finding.path, *(finding.paths or [])})
        return _entry(
            vault_root, finding, refs(paths)
        )
    if component.get("family") == "unreflected_observations":
        collection = str(component.get("collection") or "")
        if component.get("kind") == BACKFILL_KIND:
            from . import audit as audit_module

            if not collection or not keep(collection):
                return None
            finding = audit_module.backfill_component(component, keep)
            if finding is None:
                return None
            return _entry(vault_root, finding, refs([finding.path]))
        neutral = component.get("kind") == _UNROUTED_OBSERVATION
        page_path = str(component.get("page_path") or "")
        if not page_path or not keep(page_path):
            return None
        if not neutral and (not collection or not keep(collection)):
            return None
        if check_observation_version and not _current_observation_source(
            vault_root, page_path, component,
        ):
            return None
        from . import audit as audit_module
        from . import collection_claims

        terms = component.get("terms") or ()
        facets = component.get("facets") or None
        advisory = (
            routing.recovered_route(terms, facets)
            if neutral else collection_claims.route(terms, routing(), facets=facets)
        )
        if not advisory:
            return None
        if neutral:
            if routing.collections is not None and advisory.get("collection") not in routing.collections:
                return None
            component = _bind_observation_route(component, advisory, claims)
            if component is None:
                return None
            collection = str(component["collection"])
        elif advisory.get("collection") != collection:
            return None
        matched = {str(term) for term in advisory.get("matched_terms") or ()}
        previous = {str(term) for term in component.get("matched_terms") or ()}
        writer = None if neutral else selected_writer(vault_root, collection)
        if neutral:
            if routing.recovered_reflection(component, matched) is not False:
                return None
        for record in (() if neutral else component.get("reflecting_records") or ()):
            if (
                not isinstance(record, Mapping)
                or type(record.get("path")) is not str
                or not (
                    (writer._allows_item(collection, str(record.get("key") or ""))
                     if writer is not None else keep(record["path"]))
                    and _page_exists(vault_root, record["path"])
                )
            ):
                continue
            support = record.get("support")
            if support == "link":
                return None
            if support == "natural_key" and matched.intersection(
                str(term) for term in record.get("terms") or ()
            ):
                return None
            if support is None and matched == previous:
                return None
        finding = audit_module.unreflected_observation_component(
            component,
            advisory.get("matched_terms") or (),
            advisory.get("matched_predicates") or (),
        )
        if finding is None:
            return None
        paths = sorted({finding.path, *(finding.paths or [])})
        rebuilt = _entry(
            vault_root, finding, refs(paths)
        )
        return rebuilt
    if component.get("family") == _RECURRENCE_FAMILY:
        # A withheld group page is not served at all; withheld rows are dropped
        # and the finding recomposed from the survivors, so a count this
        # audience cannot see never leaks and the fingerprint is the one a fresh
        # audit under this audience would produce.
        group_path = str(component.get("group_path") or "")
        if not group_path or not keep(group_path):
            return None
        from . import audit as audit_module

        stored_rows = [
            dict(row)
            for row in component.get("rows") or ()
            if isinstance(row, Mapping) and type(row.get("path")) is str
        ]
        collection_id = str(component.get("records_collection_id") or "")
        writer = selected_writer(vault_root, collection_id)
        survivors = [
            row
            for row in stored_rows
            if (
                writer._allows_item(collection_id, str(row.get("key") or ""))
                if writer is not None and collection_id
                else keep(row["path"])
            )
        ]
        if len(survivors) == len(stored_rows):
            return entry
        if not survivors:
            return None
        finding = audit_module.recurrence_component(component, survivors)
        if finding is None:
            return None
        paths = sorted({finding.path, *(finding.paths or [])})
        rebuilt = _entry(vault_root, finding, refs(paths))
        if rebuilt is None:
            return None
        return {
            **entry,
            "ref": rebuilt["ref"],
            "item_id": rebuilt["item_id"],
            "fingerprint": rebuilt["fingerprint"],
            "component": rebuilt.get("component"),
        }
    stored = [
        (str(pair[0]), str(pair[1]))
        for pair in component.get("joined") or []
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    ]
    if not stored:
        return entry
    writer = selected_writer(vault_root, str(component.get("records_collection_id") or ""))
    survivors = [pair for pair in stored if (
        writer._allows_item(str(component.get("records_collection_id") or ""), pair[1])
        if writer is not None and component.get("records_collection_id")
        else keep(pair[0])
    )]
    if len(survivors) == len(stored):
        return entry
    if not survivors:
        return None
    from . import audit as audit_module

    finding = audit_module.unreflected_component(component, survivors)
    if finding is None:
        return None
    paths = sorted({finding.path, *(finding.paths or [])})
    rebuilt = _entry(
        vault_root, finding, refs(paths)
    )
    if rebuilt is None:
        return None
    return {
        **entry,
        "ref": rebuilt["ref"],
        "item_id": rebuilt["item_id"],
        "fingerprint": rebuilt["fingerprint"],
        "component": rebuilt.get("component"),
    }


def _bucket(
    entries: list[dict[str, Any]], today: dt.date, *, now: dt.datetime | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Split one page's entries into what is due and what is merely coming."""
    open_rows: list[dict[str, Any]] = []
    pending_rows: list[dict[str, Any]] = []
    effective_now = now or dt.datetime.now(dt.UTC)
    for entry in entries:
        row = dict(entry)
        due = row.pop("due")
        due_at = _datetime(due)
        due_day = _date(due)
        if due_at is not None and "T" in str(due) and due_at > effective_now:
            pending_rows.append(
                {**row, "due_on": due_at.date().isoformat(), "due_at": due_at.isoformat()}
            )
        elif due_day is not None and due_day > today:
            pending_rows.append({**row, "due_on": due})
        else:
            open_rows.append(
                {
                    **row,
                    "due_since": due_at.date().isoformat() if due_at is not None else due,
                    **({"due_at": due_at.isoformat()} if due_at is not None and "T" in str(due) else {}),
                }
            )
    open_rows.sort(key=lambda row: (row["due_since"], row["path"], row["ref"]))
    pending_rows.sort(key=lambda row: (row["due_on"], row["path"], row["ref"]))
    return {"open": open_rows, "pending": pending_rows}


def _has_entries(payload: Any) -> bool:
    """Whether a stored projection holds any entry at all, in any category."""
    categories = (payload or {}).get("categories") or {}
    if not isinstance(categories, dict):
        return False
    for pages in categories.values():
        if not isinstance(pages, dict):
            continue
        for entries in pages.values():
            if isinstance(entries, dict) and (
                entries.get("open") or entries.get("pending")
            ):
                return True
    return False


def _page_exists(vault_root: Path, rel_path: str) -> bool | None:
    """Whether a stored entry's page exists. None keeps an unreadable page's status unknown.

    Named rather than inlined so the drop it guards is a mechanism a test can
    remove: patching `Path.exists` wholesale also breaks reading the projection,
    which would make the removal test pass for the wrong reason.
    """
    from .structured_collections import CollectionError

    try:
        writer = selected_projection_writer(vault_root, rel_path)
    except CollectionError as error:
        if error.code != "COLLECTION_NOT_FOUND":
            raise
        return None
    if writer is not None:
        with writer.read_snapshot():
            if writer._projection_path_exists(rel_path):
                return True
            for manifest_path, source_path, layout in writer.connection.execute(
                "SELECT manifest_path,source_path,layout FROM collections"
            ):
                if rel_path == manifest_path or rel_path == source_path or (
                    layout == "markdown-items" and rel_path.startswith(source_path + "/")
                ):
                    return False
    from .vault_store import read

    return read.page_exists(vault_root, rel_path)


def _unbucket(bucket: Any) -> list[dict[str, Any]]:
    """Turn a stored `{open, pending}` bucket back into plain dated entries.

    THE definition -- there was briefly a second one further down the file, and
    because a use sits between the two bindings ruff's F811 never fired while the
    lower one silently won for the page-write path the upper one was written for.
    The two bodies disagreed about exactly the two things a projection must not
    get wrong: a malformed bucket, and a missing date.

    Both answers are kept, and both are deliberate. A bucket that is not a dict
    degrades to `[]`: the projection is derived state and a corrupt one is a
    reason to recompute, never a reason to throw inside a caller's write (the
    blanket `except Exception` above this would have turned it into a page write
    that silently lost all four of its category updates and its `writes` bump).
    A row with no stored date reads as `_NO_DATE` rather than `None`, because
    `_bucket` sorts on that value and `None` would `TypeError` on the way back in.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(bucket, dict):
        return out
    for key, date_key in (("open", "due_since"), ("pending", "due_on")):
        for row in bucket.get(key) or []:
            if not isinstance(row, dict):
                continue
            entry = dict(row)
            entry["due"] = entry.pop("due_at", entry.pop(date_key, _NO_DATE))
            out.append(entry)
    return out


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _datetime(value: Any) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _owner_local(producer: Callable[..., Any]) -> Callable[..., Any]:
    """Compute what the projection stores as the owner-local producer.

    The stored projection is shared by every audience, and each serve filters it
    for its own caller, so nothing it computes returns to a caller except through
    a per-caller serve.
    """

    @functools.wraps(producer)
    def run(vault_root: Path, *args: Any, **kwargs: Any) -> Any:
        from .governance.principal import owner_local_producer

        with owner_local_producer(vault_root, "due_state_projection"):
            return producer(vault_root, *args, **kwargs)

    return run


@_owner_local
def recompute(
    vault_root: Path,
    *,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
    serve_claims: bool = False,
) -> dict[str, Any]:
    """Rebuild the whole projection from canonical state. Read-only over the vault.

    Runs the four shipped predicates once with a far-future `today` so the result
    is every obligation the vault will ever owe, then buckets each entry against
    the real `today`. Callers must be outside the mutation critical section.
    """
    from . import audit as audit_module
    from .collection_store import runtime

    if now is not None and now.tzinfo is None:
        now = now.replace(tzinfo=dt.UTC)
    now = now.astimezone(dt.UTC) if now is not None else dt.datetime.now(dt.UTC)
    today = today or now.date()
    report = audit_module.audit(
        Path(vault_root),
        categories=sorted(PROJECTION_CATEGORIES),
        today=_FAR_FUTURE,
        now=now,
        retain_reflected_observations=True,
        serve_observation_records=serve_claims,
        # The projection stores no excerpt, so the rebuild does not build one.
        source_context=False,
    )
    from . import artifact_role_review, artifact_role_state
    role_marker = (
        artifact_role_state.persist(Path(vault_root), report.role_state)
        if report.role_state else None
    )
    grouped = _entries_from_findings(
        vault_root,
        [f for f in report.findings if f.category not in artifact_role_review.FAMILIES],
    )
    categories: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = {}
    for category in PROJECTION_CATEGORIES:
        pages = grouped.get(category) or {}
        categories[category] = {
            path: _bucket(entries, today, now=now)
            for path, entries in sorted(pages.items())
        }
    if report.observation_signals:
        categories[_UNROUTED_OBSERVATIONS] = {
            path: _bucket([signal], today, now=now)
            for path, signal in report.observation_signals.items()
        }
    root = Path(vault_root)
    reflection_proof = runtime.worker_writes_enabled() or bool(report.observation_signals)
    claims = (
        runtime.read_served(root, lambda: _recompute_claims(root, reflection_proof=reflection_proof))
        if serve_claims else _recompute_claims(root, reflection_proof=reflection_proof)
    )
    return {
        "version": SCHEMA_VERSION,
        "computed_on": today.isoformat(),
        "categories": categories,
        # The write path may not walk the vault to learn what is bound to what
        # (4.7): a full pass already resolved every binding, so it publishes the
        # answer here for the deltas to consult. Maintained, never authoritative
        # -- a delta that resolves a binding this index does not have yet adds
        # it, and the next reconcile rebuilds the whole thing.
        "bindings": audit_module.outcome_binding_index(Path(vault_root)),
        "claims": claims,
        # The row/group index the structured delta maintains between reconciles:
        # a write may not re-read Records (see `apply_record_write_delta`), so the full
        # pass persists what the delta needs to recompute only the groups its
        # row leaves and joins.
        "recurrence": audit_module.recurrence_index(Path(vault_root)),
        "role_state": role_marker,
        # Where each collection's bounded backfill scan resumes, keyed by its
        # collection id and claims signal. Carried by deltas, rebuilt only here.
        "backfill_cursors": dict(report.backfill_cursors or {}),
    }


def _claim_values(manifest: Any, values: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only values needed to recompose claims for a later audience."""
    selected: dict[str, Any] = {}
    for name, spec in manifest.schema.fields.items():
        eligible = spec.type in {"enum", "string"} or (
            name == "tags"
            and spec.type == "array"
            and spec.items is not None
            and spec.items.type == "string"
        )
        if name not in values or (not eligible and name not in manifest.schema.natural_key):
            continue
        value = values[name]
        if type(value) in {str, int, float, bool}:
            selected[name] = value
        elif (
            isinstance(value, list)
            and len(value) <= 256
            and all(type(item) in {str, int, float, bool} for item in value)
        ):
            selected[name] = list(value)
    return selected


def _claim_projection_row(manifest: Any, snapshot: Any | None, *, record_head: str | None = None) -> dict[str, Any]:
    from . import audit as audit_module

    items = []
    if snapshot is not None:
        items = [
            {
                "path": str(record.source.path),
                "key": str(record.identity.key),
                "values": _claim_values(manifest, record.values),
            }
            for record in snapshot.records
            if not record.ambiguous
        ]
    row = {
        "collection_id": str(manifest.collection_id),
        "title": str(manifest.title),
        "manifest_hash": str(manifest.manifest_version.hash),
        "manifest_stable_hash": str(manifest.manifest_stable_hash),
        "complete": bool(snapshot is not None and not snapshot.diagnostics),
        "items": items,
    }
    if record_head is not None and row["complete"] and len(items) == len(snapshot.records):
        # A cold claims census already reads these rows. Keep exact candidates at its canonical point.
        links: dict[str, dict[str, list[list[str]]]] = {}
        keys: dict[str, dict[str, list[list[str]]]] = {}
        link_fields = tuple(audit_module._observation_link_fields(manifest))
        for record in snapshot.records:
            pair = [str(record.identity.key), str(record.source.path)]
            for name in link_fields:
                for alias in set(audit_module._observation_link_keys(record.values.get(name))):
                    links.setdefault(alias, {}).setdefault(name, []).append(pair)
            for name in manifest.schema.natural_key:
                if term := audit_module._observation_key_term(record.values.get(name)):
                    keys.setdefault(term, {}).setdefault(name, []).append(pair)
        row["reflection"] = {"head": record_head, "links": links, "keys": keys}
    return row


def apply_manifest_write_delta(
    vault_root: Path, manifest: Any, *, snapshot: Any = None,
) -> None:
    """Refresh one committed manifest's claims without discovering other collections."""
    if manifest.semantic_profile != "records":
        return
    with _LOCK:
        current = _load_shared(vault_root)
        if current is None:
            return
        claims = dict(current.get("claims") or {})
        row = _claim_projection_row(manifest, snapshot)
        retained = claims.get(str(manifest.path))
        if snapshot is None and isinstance(retained, Mapping):
            row["items"] = retained.get("items", [])
            row["complete"] = retained.get("complete") is True
        claims[str(manifest.path)] = row
        save(vault_root, {**current, "claims": claims})
        _track_batch_path(vault_root, str(manifest.path))


@canonical_read
def _recompute_claims(
    vault_root: Path, *, authorize_path: Any = None, reflection_proof: bool = False,
) -> dict[str, dict[str, Any]]:
    """Rebuild a claims census, filtering supports before an audience-scoped read."""
    from . import record_formats
    from . import structured_collections as collections_module
    from .governance.egress import unrestricted_content_access

    claims: dict[str, dict[str, Any]] = {}
    discovered, _unreadable = collections_module.discover_collections_with_errors(
        vault_root, authorize_path=authorize_path
    )
    for manifest in discovered:
        if (
            manifest.semantic_profile != "records"
            or (authorize_path is not None and not authorize_path(manifest.path))
            or (selected_writer(vault_root, manifest) is None and authorize_path is not None
                and not authorize_path(manifest.storage.source))
        ):
            continue
        record_head = None
        try:
            writer = selected_writer(vault_root, manifest) if reflection_proof else None
            operation = writer._operation if writer is not None else None
            undecided = operation.undecided if operation is not None else None
            snapshot = record_formats.load_adapter(
                vault_root, manifest, authorize_path=authorize_path
            ).read()
            if (operation is not None and not manifest.derived and not operation.failed
                    and operation.undecided == undecided and unrestricted_content_access(vault_root, operation.who)):
                record_head = _collection_record_head(writer, manifest.collection_id)
        except (collections_module.CollectionError, OSError, ValueError):
            snapshot = None
        claims[str(manifest.path)] = _claim_projection_row(manifest, snapshot, record_head=record_head)
    return claims


def _collection_record_head(writer, collection_id: str) -> str | None:
    row = writer.connection.execute(
        "SELECT audit_head FROM collections WHERE collection_id=?", (collection_id,),
    ).fetchone()
    return row[0] if row is not None else None


def _observed_claim_counts(
    manifest: Any, items: list[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    from . import collection_claims, request_budget

    counts: dict[str, dict[str, int]] = {}
    for item in items:
        request_budget.checkpoint()
        values = item.get("values")
        if not isinstance(values, Mapping):
            continue
        for name, spec in manifest.schema.fields.items():
            raw = values.get(name)
            candidates: list[Any]
            if (
                name == "tags"
                and spec.type == "array"
                and spec.items is not None
                and spec.items.type == "string"
                and isinstance(raw, list)
            ):
                candidates = raw
            elif spec.type in {"enum", "string"}:
                candidates = [raw]
            else:
                continue
            field_counts = counts.setdefault(name, {})
            seen: set[tuple[str, ...]] = set()
            for value in candidates:
                if type(value) not in {str, int, float, bool}:
                    continue
                text = str(value).strip()
                normalized = tuple(sorted(collection_claims.normalize_terms([text])))
                if normalized and normalized not in seen:
                    seen.add(normalized)
                    canonical = " ".join(normalized)
                    field_counts[canonical] = field_counts.get(canonical, 0) + 1
    return counts


def routing_visibility(
    vault_root: Path,
    *,
    authorize_path: Any = None,
    principal: Any = None,
    purpose: str | None = None,
) -> Any:
    """The `keep(path) -> bool` predicate that decides which pages a routed write may name to its caller.

    A write bound to a store decides by that store's own authorization; any other by `authorize_path` or
    the release plane. Whatever a route names beside the collection, such as its capture method, takes this
    one predicate, so no page is shown by one rule and withheld by another.
    """
    from .governance import egress as egress_module

    root = Path(vault_root)
    writer = bound_writer(root)
    keep = (
        writer._operation.allows_file
        if writer is not None
        else authorize_path or egress_module.release_walk_filter(root, principal=principal, purpose=purpose)
    )
    return keep if keep is not None else (lambda _path: True)


@canonical_read
def routing_targets(
    vault_root: Path,
    *,
    payload: dict[str, Any] | None = None,
    authorize_path: Any = None,
    principal: Any = None,
    purpose: str | None = None,
    projected: bool = False,
    require_visible_claims: bool = False,
    collection: str | None = None,
    evidence: dict[str, Any] | None = None,
) -> list[Any]:
    """Recompose routing targets after filtering every supporting item.

    A read bound to a store rebuilds the claims from the canonical rows, so an inspection never trails
    the projection. `projected` reads the maintained projection there instead, for the advisory route
    of a save: its deltas keep each collection's row, where a rebuild rereads every collection on every
    save. A store vault with no claims projection yet still gets the rebuild, so it never gets no route.
    """
    from . import request_budget
    from . import structured_collections as collections_module
    from .collection_store import ownership

    root = Path(vault_root)
    bound = bound_writer(root) is not None
    state = None if bound and not projected else payload or _load_shared(root)
    if collection is None and bound and not isinstance((state or {}).get("claims"), Mapping):
        state = {"claims": _recompute_claims(root)}
    rows = (state or {}).get("claims")
    if not isinstance(rows, Mapping):
        return []
    if collection is not None:
        from .query_engine.runtime import PROFILES

        row = rows.get(collection)
        items = row.get("items") if isinstance(row, Mapping) else None
        if not isinstance(items, list) or len(items) > PROFILES["records"]["max_row_visits"]:
            return []
        rows = {collection: row}
    try:
        keep = routing_visibility(root, authorize_path=authorize_path, principal=principal, purpose=purpose)
    except Exception:  # noqa: BLE001 -- disclosure failure costs the advisory
        if require_visible_claims:
            raise
        return []
    manifests: dict[str, Any] = {}
    for manifest_path, row in rows.items():
        request_budget.checkpoint()
        if type(manifest_path) is not str or not isinstance(row, Mapping):
            continue
        try:
            manifests[manifest_path] = collections_module.load_manifest(root, root / manifest_path)
        except Exception:  # noqa: BLE001 -- stale projections heal on reconcile
            if require_visible_claims and keep(manifest_path):
                raise
            continue
    # Naming the pages lets the store decide every store-owned one in one request, not one per page.
    # Only a page under a collection placement can be store-owned, and routing each other page costs time.
    named: list[str] = []
    if not ownership.file_only(root):
        for manifest_path, manifest in manifests.items():
            named.extend(
                path for path in (manifest_path, manifest.storage.source)
                if ownership.relevant(path)
            )
            for item in _routing_items(rows[manifest_path]):
                path = item["path"]
                if ownership.relevant(path):
                    named.append(path)
    with published_admission.deciding(named):
        return _routing_targets(root, rows, manifests, keep, evidence=evidence, exact_rows=collection is not None)


def _routing_items(row: Mapping[str, Any]) -> Iterable[Mapping]:
    from . import request_budget

    items = row.get("items")
    if isinstance(items, list):
        for item in items:
            request_budget.checkpoint()
            if isinstance(item, Mapping) and type(item.get("path")) is str:
                yield item


def _routing_targets(
    root: Path, rows: Mapping[str, Any], manifests: Mapping[str, Any], keep: Any,
    *, evidence: dict[str, Any] | None = None, exact_rows: bool = False,
) -> list[Any]:
    from . import collection_claims, record_governance, request_budget

    targets: list[collection_claims.RoutingTarget] = []
    for manifest_path, row in sorted(rows.items()):
        request_budget.checkpoint()
        if type(manifest_path) is not str or not isinstance(row, Mapping) or not keep(manifest_path):
            continue
        manifest = manifests.get(manifest_path)
        if manifest is None:
            continue
        writer = selected_writer(root, manifest)
        if (
            manifest.semantic_profile != "records"
            or manifest.manifest_version.hash != row.get("manifest_hash")
            or (writer is None and not keep(manifest.storage.source))
        ):
            continue
        stored_items = row.get("items")
        if not isinstance(stored_items, list):
            continue
        uniform = (evidence is not None and writer is not None
                   and writer._operation.permits_records_snapshot())
        if writer is not None:
            if evidence is not None and not writer._operation.holds_every_field(manifest):
                # The maintained claims rows carry full values, so a field projection cannot use them.
                continue
            items = list(_routing_items(row))
            if exact_rows and not uniform:
                items = _current_routing_items(writer, manifest, items)
            else:
                allowed = writer._allowed_item_keys(
                    manifest.collection_id, [str(item.get("key") or "") for item in items]
                )
                items = [item for item in items if str(item.get("key") or "") in allowed]
        elif exact_rows:
            from . import record_formats

            snapshot = record_formats.load_adapter(root, manifest, authorize_path=keep).read()
            if snapshot.diagnostics:
                continue
            row = _claim_projection_row(manifest, snapshot)
            items = row["items"]
        else:
            items = [item for item in _routing_items(row) if keep(item["path"])]
        visible = [dict(item) for item in items]
        claims = record_governance.effective_claims(
            manifest,
            _observed_claim_counts(manifest, visible) if row.get("complete") is True else None,
        )
        if not record_governance.is_routing_target(manifest, claims):
            continue
        if evidence is not None and uniform:
            evidence[manifest_path] = ("point", None)
        elif evidence is not None:
            current = writer._collection_row(manifest) if writer is not None else None
            native = _routing_collection_point(current) if current is not None else None
            evidence[manifest_path] = (
                "native" if native is not None else "file",
                (manifest.manifest_version.hash, row.get("complete"), native, visible),
            )
        natural_values = set()
        for item in visible:
            request_budget.checkpoint()
            values = item.get("values")
            if isinstance(values, Mapping):
                natural_values.update(
                    str(values[name])
                    for name in manifest.schema.natural_key
                    if type(values.get(name)) in {str, int, float, bool}
                )
        targets.append(
            collection_claims.RoutingTarget(
                collection=manifest.path,
                title=manifest.title,
                claims=claims,
                natural_key=manifest.schema.natural_key,
                natural_key_types=tuple(
                    manifest.schema.fields[name].type for name in manifest.schema.natural_key
                ),
                natural_key_values=frozenset(natural_values),
                match=collection_claims.normalize_match(manifest.claim_match),
                capture_method=manifest.capture_method,
            )
        )
    return targets


def _current_routing_items(writer, manifest, projected) -> list[dict[str, Any]]:
    """Use projected keys to select current, released claim values in bounded batches."""
    from . import request_budget
    from .collection_store import governance, typed_storage
    from .collection_store.reader import shared_row_source
    from .governance import raw_protection
    from .governance.egress import LEVEL_FULL
    from .query_engine.runtime import PROFILES, Deadline

    cid = manifest.collection_id
    operation = writer._operation
    shared = shared_row_source(manifest)
    limits = PROFILES["records"]
    visits = Deadline(limits["timeout_ms"]), limits["max_row_visits"]
    sources = {(str(row["key"]), row["path"]) for row in projected if row.get("key")}
    if shared is None:
        released = operation.released_item_views(manifest, sources, record_visits=visits)
        if released is None:
            raise request_budget.ReadBudgetExhausted()
        admitted = dict(released)
    else:
        if not raw_protection.permits(writer.root, shared, operation.who):
            return []
        admitted = {
            subject.basis.identity.rsplit("/", 1)[-1]: shared
            for subject in governance.iter_subjects(
                writer.connection, cid, operation.logical_vault_id,
                item_keys={key for key, _path in sources}, record_visits=visits,
            )
            if operation.decision(subject).level >= LEVEL_FULL
        }
    visits[0].charge_record_visits(len(admitted), visits[1])
    keys = list(admitted)
    current = []
    for offset in range(0, len(keys), 32):
        request_budget.checkpoint()
        if visits[0].expired() is not None:
            raise request_budget.ReadBudgetExhausted()
        # Retain only claim fields before fetching the next bounded batch of admitted rows.
        for key, values in typed_storage.keyed_values(writer.connection, cid, keys[offset:offset + 32]):
            current.append({"path": admitted[key], "key": key, "values": _claim_values(manifest, values)})
    return current


def _routing_collection_point(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(row[key] for key in ("collection_id", "manifest_version", "generation", "audit_head"))


def records_routing_is_uniform(vault_root: Path, collection: str) -> bool:
    """Whether the selected native collection still releases every Record to this caller."""
    writer = selected_writer(vault_root, collection)
    if writer is None:
        return False
    with writer.read_snapshot():
        return writer._operation.permits_records_snapshot()


@canonical_read
def visible_claim_items(vault_root: Path, manifest_path: str) -> list[dict[str, Any]]:
    """One collection's projected items this audience may read. No collection read.

    The claims projection already holds each item's key and its routing-relevant
    values, so a write can compare an observation against existing items
    without re-reading the collection. Empty on any doubt.
    """
    from .governance import egress as egress_module

    root = Path(vault_root)
    if selected_writer(root, manifest_path) is not None:
        return _recompute_claims(root).get(manifest_path, {}).get("items", [])
    row = ((_load_shared(root) or {}).get("claims") or {}).get(manifest_path)
    if not isinstance(row, Mapping) or not isinstance(row.get("items"), list):
        return []
    try:
        keep = egress_module.release_walk_filter(root)
    except Exception:  # noqa: BLE001 -- disclosure failure costs the comparison
        return []
    if keep is not None and not keep(manifest_path):
        return []
    return [
        copy.deepcopy(dict(item))
        for item in row["items"]
        if isinstance(item, Mapping)
        and type(item.get("path")) is str
        and (keep is None or keep(str(item["path"])))
    ]


# The match keys on its visible inputs. The reader still proves release and source version.
_ROUTE_MEMO_LOCK = threading.Lock()
_ROUTE_MEMO: dict[tuple[Any, ...], dict[str, Any] | None] = {}
_ROUTE_MEMO_LIMIT = 32768
_RECOVERY_TARGETS: dict[tuple[Any, ...], tuple[Mapping, list[Any], bytes]] = {}
_RECOVERY_TARGETS_LIMIT = 16
# These are optional reads shared across all observations and collections in one answer.
_REFLECTION_ROW_LIMIT = 128
_NativeReflectionSources = Callable[[int, tuple[Any, int]], tuple[tuple[str, str], ...] | None]


def _target_signature(targets: list[Any]) -> bytes:
    from . import request_budget

    digest = hashlib.sha256()
    encoder = json.JSONEncoder(default=sorted, sort_keys=True, separators=(",", ":"))
    for target in targets:
        row = tuple(getattr(target, field.name) for field in fields(target))
        for part in encoder.iterencode(row):
            request_budget.checkpoint()
            digest.update(part.encode())
    return digest.digest()


class _ProjectionRouting:
    """Routing and reflection admission shared within one view and its audience."""

    def __init__(self, root: Path, payload: dict[str, Any], keep: Callable[[str], bool],
                 file_snapshot: tuple[CollectionManifest, AdapterSnapshot] | None,
                 collections: frozenset[str] | None,
                 native_sources: _NativeReflectionSources | None) -> None:
        self.root = root
        self.payload = payload
        self.keep = keep
        self.targets: list[Any] | None = None
        self.admissions: dict[str, _ReflectionBasis | None] = {}
        self.reflection_rows: dict[str, tuple[tuple[dict[str, Any], ...], bool]] = {}
        self.reflection_visits = None
        self.unverified_links: dict[str, set[str]] = {}
        self.file_snapshot = file_snapshot
        self.collections = collections
        self.native_sources = native_sources
        self.recovery_targets: tuple[list[Any], tuple[bytes, ...]] | None = None

    def __call__(self) -> list[Any]:
        if self.targets is None:
            self.targets = routing_targets(
                self.root, payload=self.payload, authorize_path=self.keep,
            )
        return self.targets

    def _projected_targets(self, claims: Mapping, *, complete: bool = False) -> list[Any]:
        return routing_targets(
            self.root, payload={"claims": claims}, authorize_path=self.keep, projected=True,
            require_visible_claims=complete,
        )

    def _recovery_view(self) -> tuple[list[Any], tuple[bytes, ...]]:
        from .collection_store import chain as store_chain

        claims = self.payload.get("claims")
        # A missing claims projection is a background rebuild, never an inline census.
        if not isinstance(claims, Mapping):
            return [], ()
        writer = bound_writer(self.root)
        if writer is not None:
            with writer.read_snapshot():
                operation = writer._operation
                stamp = (
                    None if operation.mutation else operation._kept_projection_key("", None)
                )
                if stamp is not None:
                    return self._canonical_recovery_view(
                        claims, operation, (stamp, store_chain.recorded_head(writer.connection)),
                    )
        targets = self._projected_targets(claims)
        return targets, (_target_signature(targets),)

    def _canonical_recovery_view(self, claims, operation, stamp):
        from . import request_budget
        from .structured_collections import CollectionError

        proof = operation.projection_ownership()
        owned, files = {}, {}
        undecided = operation.undecided
        for path, row in claims.items():
            request_budget.checkpoint()
            owner = proof.owner(self.root, path)
            if owner is None or owner["manifest_path"] != path:
                files[path] = row
            elif owner["collection_id"] in proof.admitted and operation.allows_file(path):
                owned[path] = row
        # Recheck each manifest. A store-chain head and the operation's full
        # release inputs bind its current rows. Local file claims stay live.
        key = (self.root, id(claims), stamp, tuple(sorted(owned)))
        with _ROUTE_MEMO_LOCK:
            hit = _RECOVERY_TARGETS.get(key) if operation.undecided == undecided else None
        if hit is None:
            try:
                targets = self._projected_targets(owned, complete=True)
            except (CollectionError, OSError, ValueError):
                targets = self._projected_targets(claims)
                return targets, (_target_signature(targets),)
            hit = (claims, targets, _target_signature(targets))
            if operation.undecided == undecided:
                with _ROUTE_MEMO_LOCK:
                    if len(_RECOVERY_TARGETS) >= _RECOVERY_TARGETS_LIMIT:
                        _RECOVERY_TARGETS.pop(next(iter(_RECOVERY_TARGETS)))
                    # The cache holds the claim mapping so its identity cannot be recycled.
                    _RECOVERY_TARGETS[key] = hit
        _, targets, basis = hit
        if not files:
            return targets, (basis,)
        live = self._projected_targets(files)
        return [*targets, *live], (basis, _target_signature(live))

    def recovered_route(self, terms, facets):
        from . import collection_claims

        if self.recovery_targets is None:
            self.recovery_targets = self._recovery_view()
        targets, basis = self.recovery_targets
        key = (basis, tuple(terms), tuple(sorted(
            (name, tuple(values)) for name, values in (facets or {}).items()
        )))
        with _ROUTE_MEMO_LOCK:
            if key in _ROUTE_MEMO:
                return _ROUTE_MEMO[key]
        found = collection_claims.route(terms, targets, facets=facets)
        with _ROUTE_MEMO_LOCK:
            if len(_ROUTE_MEMO) >= _ROUTE_MEMO_LIMIT:
                _ROUTE_MEMO.pop(next(iter(_ROUTE_MEMO)))
            _ROUTE_MEMO[key] = found
        return found

    def recovered_reflection(self, component, matched) -> bool | None:
        """Whether the reader's current Records evidence settles this observation."""
        from .collection_store.connection import CollectionStoreError
        from .query_engine.runtime import RecordVisitLimit
        from .structured_collections import CollectionError

        collection = component["collection"]
        try:
            if collection not in self.admissions:
                self.admissions[collection] = self._reflection_basis(component)
            if (basis := self.admissions[collection]) is not None:
                if basis.writer is None:
                    reflected = self._file_reflection(basis, component, matched)
                else:
                    with basis.writer.read_snapshot():
                        reflected = self._canonical_reflection(basis, component, matched)
                if reflected is not None:
                    return reflected
        except (CollectionError, CollectionStoreError, RecordVisitLimit, sqlite3.Error):
            pass
        self.unverified_links.setdefault(collection, set()).add(component["page_path"])
        return None

    def _record_visits(self):
        from .query_engine.runtime import PROFILES, Deadline

        if self.reflection_visits is None:
            self.reflection_visits = Deadline(PROFILES["records"]["timeout_ms"])
        return self.reflection_visits

    def _reflection_basis(self, component):
        from . import request_budget
        from .collection_store.governance import subject_factory
        from .collection_store.reader import shared_row_source
        from .governance import raw_protection

        collection = component["collection"]
        writer = selected_writer(self.root, collection)
        if writer is None:
            if self.file_snapshot is not None and self.file_snapshot[0].path == collection:
                manifest, _ = self.file_snapshot
                if manifest.collection_id == component["collection_id"]:
                    return _ReflectionBasis(manifest)
            return None
        with writer.read_snapshot():
            operation = writer._operation
            manifest = operation.field_manifest(component["collection_id"])
            if manifest.path != collection or manifest.derived or operation.failed:
                return None
            plan = operation.field_plan(manifest)
            fields = None if plan.holds_every_field(manifest) else plan.whole_fields
            shared = shared_row_source(manifest)
            if shared is None:
                # Individual item views never release a fraction of their fields.
                readable = fields is None
            elif manifest.storage.strategy == "markdown-log":
                # Release each row of a log even when a sibling withholds the shared file.
                owner = operation.projection_ownership().owner(self.root, shared)
                readable = (owner is not None and owner["collection_id"] == manifest.collection_id
                            and raw_protection.permits(self.root, shared, operation.who))
            else:
                readable = self.keep(shared)
            uniform = operation.permits_records_snapshot()
            if not uniform and manifest.view_mode == "summary":
                cid = manifest.collection_id
                uniform = operation.admits_all_native_summary_rows(
                    manifest, subject_factory(writer.connection, cid, operation.logical_vault_id),
                    check=request_budget.checkpoint, row_metadata=cid in operation.collections_declaring_row_metadata((cid,)),
                )
            proof = ((self.payload.get("claims") or {}).get(collection) or {}).get("reflection") if uniform else None
            if (not isinstance(proof, Mapping) or not isinstance(proof.get("head"), str)
                    or proof["head"] != _collection_record_head(writer, manifest.collection_id)):
                proof = None
            return _ReflectionBasis(manifest, writer, shared, fields, readable, uniform, proof)

    def _canonical_reflection(self, basis, component, matched):
        from . import audit as audit_module
        from .collection_store import reference_index
        from .structured_collections import declared_links

        if not basis.readable:
            return False
        visits = self._record_visits()
        if visits.expired() is not None:
            return None
        limit = visits.remaining_record_visits(_REFLECTION_ROW_LIMIT) // 3
        if not basis.uniform:
            return self._scoped_reflection(basis, component, matched, limit)
        if basis.proof is not None:
            candidates = (
                pair for kind, terms in (
                    ("links", set(audit_module._observation_link_keys(component["observation_aliases"], targets=True))),
                    ("keys", {audit_module._observation_key_term(term) for term in matched}),
                )
                for term in sorted(terms)
                for name, pairs in (basis.proof[kind].get(term) or {}).items()
                if basis.fields is None or name in basis.fields
                for pair in pairs
            )
            rows = list(islice(candidates, limit + 1))
            allowed = self._released_reflectors(basis, rows[:limit])
            if allowed:
                return True
            return False if allowed is not None and len(rows) <= limit else None

        collection = basis.manifest.path
        cached = self.reflection_rows.get(collection)
        if cached is not None and cached[1]:
            return self._matches_reflection(basis.manifest, cached[0], component, matched)
        if limit and component.get("reflecting_records"):
            rows = [(record["key"], record["path"]) for record in component["reflecting_records"][:limit]]
            values, _ = self._current_reflectors(basis, rows)
            if self._matches_reflection(basis.manifest, values, component, matched):
                return True
            limit = visits.remaining_record_visits(_REFLECTION_ROW_LIMIT) // 3
        if limit:
            link_fields = set(audit_module._observation_link_fields(basis.manifest))
            indexed = [declaration.dotted for declaration in declared_links(basis.manifest.schema)
                       if declaration.dotted in link_fields
                       and (basis.fields is None or declaration.dotted in basis.fields)]
            if indexed:
                rows = reference_index.page_link_sources(
                    basis.writer.connection, basis.manifest.collection_id, indexed,
                    component["observation_ref"], limit,
                )
                values, _ = self._current_reflectors(basis, rows)
                if self._matches_reflection(basis.manifest, values, component, matched):
                    return True
        if collection not in self.reflection_rows:
            # Exact link lookups also spend the request's allowance before the legacy census.
            limit = visits.remaining_record_visits(_REFLECTION_ROW_LIMIT) // 3
            if not limit:
                return None
            rows = basis.writer.connection.execute(
                "SELECT item_key,view_path FROM items WHERE collection_id=? ORDER BY row_id LIMIT ?",
                (basis.manifest.collection_id, limit + 1),
            ).fetchall()
            values, verified = self._current_reflectors(basis, rows[:limit])
            self.reflection_rows[collection] = values, verified and len(rows) <= limit
        values, complete = self.reflection_rows[collection]
        reflected = self._matches_reflection(basis.manifest, values, component, matched)
        return reflected if reflected or complete else None

    def _scoped_reflection(self, basis, component, matched, limit):
        collection = basis.manifest.path
        if collection not in self.reflection_rows:
            if self.native_sources is None or self.collections != frozenset((collection,)):
                return None
            rows = self.native_sources(limit + 1, (self._record_visits(), _REFLECTION_ROW_LIMIT))
            if rows is None:
                return None
            values, verified = self._reflector_values(basis, set(rows[:limit]))
            self.reflection_rows[collection] = values, verified and len(rows) <= limit
        values, complete = self.reflection_rows[collection]
        reflected = self._matches_reflection(basis.manifest, values, component, matched)
        return reflected if reflected or complete else None

    def _released_reflectors(self, basis, rows):
        if not rows:
            return set()
        writer = basis.writer
        operation = writer._operation
        undecided = operation.undecided
        sources = {(key, basis.shared or path) for key, path in rows if basis.shared or path}
        visits = self._record_visits()
        visits.charge_record_visits(len(rows), _REFLECTION_ROW_LIMIT)
        if basis.shared is None:
            released = operation.released_item_views(
                basis.manifest, sources, record_visits=(visits, _REFLECTION_ROW_LIMIT),
            )
        else:
            visits.charge_record_visits(len(sources), _REFLECTION_ROW_LIMIT)
            keys = {key for key, _ in sources}
            released = {(key, basis.shared) for key in writer._allowed_item_keys(basis.manifest.path, keys, point=True)}
        return released if not operation.failed and operation.undecided == undecided else None

    def _current_reflectors(self, basis, rows):
        released = self._released_reflectors(basis, rows)
        return self._reflector_values(basis, released) if released is not None else ((), False)

    def _reflector_values(self, basis, released):
        from .collection_store import typed_storage

        if not released:
            return (), True
        self._record_visits().charge_record_visits(len(released), _REFLECTION_ROW_LIMIT)
        values = typed_storage.keyed_values(
            basis.writer.connection, basis.manifest.collection_id, {key for key, _ in released},
        )
        visible = tuple(row if basis.fields is None else {name: row[name] for name in basis.fields if name in row}
                        for _, row in values)
        return visible, len(values) == len(released)

    def _file_reflection(self, basis, component, matched):
        # The file inspector already holds this caller's view, including ambiguous items.
        collection = basis.manifest.path
        if collection not in self.reflection_rows:
            _, snapshot = self.file_snapshot
            visits = self._record_visits()
            limit = visits.remaining_record_visits(_REFLECTION_ROW_LIMIT)
            rows = snapshot.records[:limit]
            visits.charge_record_visits(len(rows), _REFLECTION_ROW_LIMIT)
            values = tuple(row.values for row in rows if not row.ambiguous)
            self.reflection_rows[collection] = values, len(snapshot.records) == len(values)
        values, complete = self.reflection_rows[collection]
        reflected = self._matches_reflection(basis.manifest, values, component, matched)
        return reflected if reflected or complete else None

    def _matches_reflection(self, manifest, values, component, matched):
        from . import audit as audit_module
        from . import request_budget

        for row in values:
            request_budget.checkpoint()
            if self._record_visits().expired() is not None:
                return None
            if audit_module._record_observation_support(
                manifest, row, page_path=component["page_path"], observation_ref=component["observation_ref"],
                matched_terms=matched, observation_aliases=component["observation_aliases"],
            ) is not None:
                return True
        return False


@dataclass(frozen=True)
class _ReflectionBasis:
    manifest: Any
    writer: Any = None
    shared: str | None = None
    fields: frozenset[str] | None = None
    readable: bool = True
    uniform: bool = False
    proof: Mapping | None = None


def _routing_snapshot(
    vault_root: Path, payload: dict[str, Any], keep: Any, *,
    file_snapshot: tuple[CollectionManifest, AdapterSnapshot] | None = None,
    collections: frozenset[str] | None = None,
    native_sources: _NativeReflectionSources | None = None,
) -> _ProjectionRouting:
    return _ProjectionRouting(vault_root, payload, keep, file_snapshot, collections, native_sources)


def collection_observation_coverage(
    vault_root: Path,
    manifest_path: str,
    *,
    authorize_path: Any,
    now: dt.datetime | None = None,
    file_snapshot: tuple[CollectionManifest, AdapterSnapshot] | None = None,
    native_sources: _NativeReflectionSources | None = None,
) -> dict[str, Any]:
    """Count and name claimed observations after audience recomposition."""
    return _collection_observation_coverages(
        vault_root, (manifest_path,), authorize_path=authorize_path, now=now,
        manifests={manifest_path: file_snapshot[0]} if file_snapshot is not None else None,
        file_snapshot=file_snapshot,
        native_sources=native_sources,
    )[manifest_path]


@canonical_read
def _collection_observation_coverages(
    vault_root: Path,
    manifest_paths: Iterable[str],
    *,
    authorize_path: Any,
    now: dt.datetime | None = None,
    manifests: Mapping[str, CollectionManifest] | None = None,
    file_snapshot: tuple[CollectionManifest, AdapterSnapshot] | None = None,
    native_sources: _NativeReflectionSources | None = None,
    unverified_file_links: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Share immutable projection data and lazy routing within one canonical read operation.

    ``manifests`` are the caller's already loaded manifests by path, read under this same
    scope; the version hash of each is compared with its claim instead of loading it again.
    """
    paths = tuple(manifest_paths)
    if not paths:
        return {}
    effective_now = now or dt.datetime.now(dt.UTC)
    if effective_now.tzinfo is None:
        effective_now = effective_now.replace(tzinfo=dt.UTC)
    effective_now = effective_now.astimezone(dt.UTC)
    payload = _load_shared(vault_root)
    if payload is None:
        _schedule_reconcile(vault_root, today=effective_now.date(), inline=False)
        return {path: {"complete": False, "unreflected": [], "pending": []} for path in paths}
    current = _observation_repairs_current(Path(vault_root), payload, authorize_path=authorize_path)
    routing = _routing_snapshot(
        vault_root, payload, authorize_path, file_snapshot=file_snapshot, collections=frozenset(paths),
        native_sources=native_sources,
    )
    neutral_entries: dict[str, dict[str, Any] | None] = {}
    coverage = {
        path: _observation_coverage(
            vault_root, path, payload, authorize_path, routing, effective_now, manifests,
            neutral_entries, current,
        )
        for path in paths
    }
    if unverified_file_links is not None:
        unverified_file_links.update(routing.unverified_links)
    return coverage


def _observation_coverage(
    vault_root, manifest_path, payload, authorize_path, routing, effective_now, manifests,
    neutral_entries, current,
):
    """Compose one collection using the batch's current operation and decoded projection."""
    if not authorize_path(manifest_path):
        return {"complete": False, "unreflected": [], "pending": []}
    categories = payload.get("categories")
    claims = payload.get("claims")
    manifest = (
        _load_manifest(Path(vault_root), manifest_path)
        if manifests is None
        else manifests[manifest_path]
    )
    claim_row = claims.get(manifest_path) if isinstance(claims, Mapping) else None
    pages = (
        categories.get(_OBSERVATION_FAMILY) or {}
        if isinstance(categories, Mapping)
        else {}
    )
    if (
        not isinstance(categories, Mapping)
        or _OBSERVATION_FAMILY not in categories
        or not isinstance(claims, Mapping)
        or not isinstance(claim_row, Mapping)
        or manifest is None
        or claim_row.get("manifest_hash") != manifest.manifest_version.hash
        or not isinstance(pages, Mapping)
    ):
        return {"complete": False, "unreflected": [], "pending": []}
    open_refs: set[str] = set()
    pending_refs: set[str] = set()
    unrouted = categories.get(_UNROUTED_OBSERVATIONS) or {}
    for path, bucket in chain(pages.items(), unrouted.items()):
        for entry in _unbucket(bucket):
            component = entry.get("component")
            if (
                not isinstance(component, Mapping)
                or component.get("family") != _OBSERVATION_FAMILY
                or (
                    component.get("kind") != _UNROUTED_OBSERVATION
                    and component.get("collection") != manifest_path
                )
            ):
                continue
            neutral = component.get("kind") == _UNROUTED_OBSERVATION
            if neutral and path in neutral_entries:
                rebuilt = neutral_entries[path]
            else:
                rebuilt = _survivors_only(
                    Path(vault_root), entry, authorize_path, routing, claims=claims,
                )
                if neutral:
                    neutral_entries[path] = rebuilt
            if rebuilt is None:
                continue
            component = rebuilt.get("component") or {}
            if component.get("collection") != manifest_path:
                continue
            if component.get("kind") == BACKFILL_KIND:
                open_refs.update(
                    str(row["ref"])
                    for row in component.get("pages") or ()
                    if isinstance(row, Mapping) and _page_exists(Path(vault_root), str(row["path"]))
                )
                continue
            page_path = str(component.get("page_path") or "")
            if not page_path or not _page_exists(Path(vault_root), page_path):
                continue
            reference = str(component.get("observation_ref") or "")
            if not reference:
                continue
            due_at = _datetime(rebuilt.get("due"))
            if due_at is not None and due_at > effective_now:
                pending_refs.add(reference)
            else:
                open_refs.add(reference)
    return {
        # A partial claims census degrades derived claims, not the observations
        # the projection already tracks: `complete` flags it, the lists answer.
        "complete": current and claim_row.get("complete") is True and manifest_path not in routing.unverified_links,
        "unreflected": sorted(open_refs),
        "pending": sorted(pending_refs),
    }


def reconcile(
    vault_root: Path,
    *,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
    missing_only: bool = False,
    repair_basis: list[str | int] | None = None,
) -> dict[str, Any]:
    """Full recompute plus persist — the healer after out-of-band edits.

    The returned payload is the shared cache entry `save` stored; callers read it
    and never edit it.
    """
    from .collection_store import runtime

    existing = load(vault_root) or _UNPERSISTED.get(str(vault_root))
    recovery = runtime.worker_writes_enabled()
    revision = _cold_store_revision(vault_root) if missing_only or recovery else None
    # Before the recompute, so the rebuilt projection already holds today's ownership items.
    _rotate_ownership(vault_root, today=today or dt.date.today(), deltas=False)
    if repair_basis is not None and revision is None:
        return {}
    payload = recompute(vault_root, today=today, now=now, serve_claims=missing_only or repair_basis is not None)
    # The projection is derived and rebuilt from authored state; the emission
    # ledger is a MEASUREMENT of what this vault has told its callers, and a
    # heal is not a reason to forget it.
    #
    # `due_total` is deliberately NOT written here. It has exactly one
    # definition — the size of the block a caller was actually handed — and a
    # heal hands nobody anything. An earlier version recorded reconcile's own
    # unfiltered count under the same name, which gave the field two meanings
    # and let an anti-vacuity gate read a pre-dismissal number as evidence that
    # a later batch had something to say. One writer, one meaning.
    overtaken = False
    with _LOCK:
        if missing_only and (published := _load_shared(vault_root)) is not None:
            return published
        if repair_basis is not None and (_load_shared(vault_root) or {}).get(_OBSERVATION_AUDIT_POINT) != repair_basis:
            return {}
        if revision is not None:
            if _cold_store_revision(vault_root) == revision:
                if recovery:
                    payload[_OBSERVATION_AUDIT_POINT] = revision[0]
            elif repair_basis is not None:
                # A repair rebuilds from one basis; a basis that moved must not publish.
                return {}
            else:
                previous = _load_shared(vault_root) or existing or {}
                payload.update((key, previous[key]) for key in _OBSERVATION_RECOVERY_KEYS if key in previous)
                if missing_only:
                    # A write that found the projection missing could not apply its delta, and commits
                    # that keep landing would discard every missing-only build. Publish it at the point
                    # it began from, so reads report the commits that overtook it as unreflected until
                    # one ordinary reconcile (or the observation repair) reflects them.
                    overtaken = True
                    if recovery:
                        payload[_OBSERVATION_AUDIT_POINT] = revision[0]
        payload["emission"] = _ledger_section(vault_root, existing)
        save(vault_root, payload)
    _remember_unpersisted(vault_root, payload)
    if overtaken:
        _schedule_catch_up(vault_root, today=today, now=now)
    return payload


def _cold_store_revision(root: Path) -> tuple[list[str | int], int] | None:
    from .vault_store import mode, read

    if not mode.store_mode_for_reads(root):
        return None
    with read.snapshot(root, join_request=False, holder="due-state-warm") as view:
        record_point = view.connection.execute(
            "SELECT COALESCE(MAX(txn_id), 0) FROM txns"
        ).fetchone()[0]
        return _observation_checkpoint(view), record_point


_OBSERVATION_AUDIT_POINT = "observation_audit_point"
_OBSERVATION_NO_MATCH = "observation_no_match"
_OBSERVATION_MOVES = "observation_move_evidence"
_OBSERVATION_RECOVERY_KEYS = (_OBSERVATION_AUDIT_POINT, _OBSERVATION_NO_MATCH, _OBSERVATION_MOVES)


def _observation_checkpoint(view, through: int | None = None) -> list[str | int]:
    """The audit position and its witness, even if a restored store reused the sequence."""
    point = view.audit_point() if through is None else through
    store_id = view.connection.execute("SELECT value FROM store_meta WHERE key='store_id'").fetchone()[0]
    row = view.connection.execute(
        "SELECT revision, path, operation, sha256, at, from_path FROM store_audit WHERE seq=?", (point,),
    ).fetchone()
    witness = hashlib.sha256(json.dumps(row).encode()).hexdigest() if row is not None else ""
    return [store_id, point, witness]


def _read_observation_checkpoint(payload: Mapping[str, Any]) -> list[str | int] | None:
    value = payload.get(_OBSERVATION_AUDIT_POINT)
    if (isinstance(value, list) and len(value) == 3 and type(value[1]) is int
            and isinstance(value[0], str) and isinstance(value[2], str)):
        return value
    return None


def _observation_path(path: str) -> bool:
    return path.startswith((managed_join("Notes/"), managed_join("Evidence/")))


def seed_observation_repair(root: Path) -> None:
    """Anchor an existing projection before an upgraded worker can take a save."""
    try:
        with _LOCK:
            current = _load_shared(root)
            if current is None or _read_observation_checkpoint(current) is not None:
                return
            revision = _cold_store_revision(root)
            if revision is not None:
                save(root, {**current, _OBSERVATION_AUDIT_POINT: revision[0]})
    except Exception:  # noqa: BLE001 - a derived projection cannot keep the store from opening
        log.warning("could not anchor observation recovery", exc_info=True)


def _observation_repairs_current(
    root: Path, payload: Mapping[str, Any], *, authorize_path=None, paths=None, principal=None,
) -> bool:
    """Ask the existing background worker to replay a missed page delta."""
    from .collection_store import runtime
    from .governance.egress import unrestricted_content_access
    from .governance.principal import effective_principal
    from .vault_store import derivation, mode, read

    point = _read_observation_checkpoint(payload)
    if point is None or not runtime.worker_writes_enabled() or not mode.store_mode_for_reads(root):
        return True
    affected = None
    try:
        with read.snapshot(root, holder="observation-repair-check") as view:
            head = _observation_checkpoint(view)
            if head == point:
                return True
            if authorize_path is not None and head[0] == point[0]:
                changes = view.audit_page_window(point[1], limit=derivation.BATCH_PAGES)
                changed_paths = {
                    path for row in changes for path in (row.path, row.from_path)
                    if path and _observation_path(path) and (paths is None or path in paths)
                }
                versions = view.page_metas(changed_paths)
                visible = any(
                    not _observation_version_settled(payload, path, _page_version(versions.get(path)))
                    and authorize_path(path) for path in changed_paths
                )
                if visible or (changes and changes[-1].seq == head[1] and all(row.path for row in changes)):
                    affected = visible
    except Exception:  # noqa: BLE001 - serve the verified projection; the next read retries repair
        pass
    else:
        _in_background(root, "observation-repair", lambda: _repair_observations(root))
    # A global lag cannot establish that a restricted or path-scoped read missed a visible page.
    if affected is None:
        return paths is not None or not unrestricted_content_access(root, principal or effective_principal())
    return not affected


def _repair_observations(root: Path) -> None:
    """Recover a bounded window without borrowing a store-thread turn."""
    from . import audit as audit_module
    from . import (
        find_corpus,
        lifecycle_statuses,
        memory_refs,
        relation_registry,
        semantic_language_registry,
    )
    from .vault_store import derivation, read

    try:
        payload = _load_shared(root)
        point = _read_observation_checkpoint(payload or {})
        if point is None:
            return
        with read.snapshot(root, join_request=False, holder="observation-repair") as view:
            head = _observation_checkpoint(view)
            window = derivation.BATCH_PAGES
            changes = view.audit_page_window(point[1], limit=window + 1)
            if len(changes) > window:
                boundary, following = changes[-2:]
                # The canonical commit appends a move's source immediately before its destination.
                if not following.from_path or following.from_path != boundary.path or following.revision != boundary.revision:
                    changes = changes[:window]
            diverged = head[1] < point[1] or _observation_checkpoint(view, point[1]) != point
            end = _observation_checkpoint(view, changes[-1].seq) if changes else head
            stamps = {
                name: (row.revision, row.at, row.operation) for row in changes for name in (row.path, row.from_path)
                if name and _observation_path(name)
            }
            meta = view.page_metas(stamps)
            bodies = view.bodies(path for path, version in meta.items() if version.revision == stamps[path][0])
        if diverged or any(row.path is None for row in changes):
            # A migration or a replaced store cannot be repaired from the previous audit lineage.
            reconcile(root, repair_basis=point)
            return
        if not changes:
            return
        language = semantic_language_registry.load_registry(root)
        relations = relation_registry.load_registry(root)
        statuses = lifecycle_statuses.Basis(root)
        repairs = {}
        for path, body in bodies.items():
            page = find_corpus.parse_page(root / path, meta[path].mtime, root, content=body)
            if page is None:
                return
            if not statuses.classify(
                page.frontmatter.get("status"), path=path, frontmatter=page.frontmatter,
            ).live:
                continue
            identity = memory_refs.read_identity(page.frontmatter).id
            at = audit_module._observation_moment(page) or _datetime(stamps[path][1])
            if not identity or at is None:
                continue
            terms, facets = audit_module._observation_page_signal(page, language=language, relations=relations)
            ref = memory_refs.memory_ref(identity)
            companion = page.frontmatter.get("governance_companion")
            alias = companion.get("artifact_path") if isinstance(companion, Mapping) else None
            aliases = (alias, path) if isinstance(alias, str) else (path,)
            version = meta[path].revision, meta[path].sha256
            repairs[path] = (_observation_signal(path, ref, aliases, facets, version, at), terms, at)
        eligible = {path for path, (revision, _at, _operation) in stamps.items()
                    if path not in meta or meta[path].revision == revision}
        moves = [(row.path, row.from_path) for row in changes if row.path and row.from_path]
        deleted = {path for path, (_revision, _at, operation) in stamps.items() if operation == "delete"}
        _publish_observation_repairs(root, point, end, eligible, meta, repairs, moves, deleted)
    except Exception:  # noqa: BLE001 - later reads can retry a missed advisory delta
        log.warning("could not repair observations from committed pages", exc_info=True)


def _publish_observation_repairs(root: Path, point: list, end: list, paths, planned, repairs, moves, deleted) -> None:
    from .vault_store import read

    with _LOCK:
        latest = _load_shared(root)
        if latest is None or latest.get(_OBSERVATION_AUDIT_POINT) != point:
            return
        with read.snapshot(root, join_request=False, holder="observation-repair-publish") as view:
            if _observation_checkpoint(view, end[1]) != end:
                return
            current_versions = view.page_metas(paths)
        categories = dict(latest.get("categories") or {})
        routed = dict(categories.get(_OBSERVATION_FAMILY) or {})
        unrouted = dict(categories.get(_UNROUTED_OBSERVATIONS) or {})
        no_match = dict(latest.get(_OBSERVATION_NO_MATCH) or {})
        move_evidence = dict(latest.get(_OBSERVATION_MOVES) or {})
        for destination, source in moves:
            previous = move_evidence.pop(source, None)
            bucket = routed.get(source) or unrouted.get(source) or previous
            if bucket and _observation_path(destination):
                move_evidence[destination] = bucket
        for path in paths:
            version, present = planned.get(path), current_versions.get(path)
            stamp = _page_version(version)
            if stamp != _page_version(present):
                # A later audit row names the version this window did not see.
                continue
            prior_no_match = no_match.pop(path, None)
            prior = routed.get(path) or unrouted.get(path)
            from_move = move_evidence.get(path)
            if stamp is not None or path in deleted:
                move_evidence.pop(path, None)
            moved_reflectors = ()
            if from_move and path in repairs:
                moved_reflectors = tuple(_moved_reflectors(from_move, repairs[path][0]))
            if _observation_version_settled(latest, path, stamp) and (
                not moved_reflectors or prior_no_match == list(stamp or ())
            ):
                continue
            routed.pop(path, None)
            unrouted.pop(path, None)
            if path in repairs:
                signal, terms, at = repairs[path]
                reflectors = {
                    (row["collection"], row["path"], row["key"]): row
                    for row in chain(moved_reflectors, _observation_reflectors(prior, signal["observation_ref"]))
                }
                row = _unrouted_observation(signal, terms, reflectors.values())
                unrouted[path] = _bucket([row], at.date(), now=at)
        categories[_OBSERVATION_FAMILY] = routed
        if unrouted:
            categories[_UNROUTED_OBSERVATIONS] = unrouted
        else:
            categories.pop(_UNROUTED_OBSERVATIONS, None)
        save(root, {**latest, "categories": categories, _OBSERVATION_AUDIT_POINT: end,
                    _OBSERVATION_NO_MATCH: no_match, _OBSERVATION_MOVES: move_evidence})


def _page_version(meta) -> tuple[int, str] | None:
    return (meta.revision, meta.sha256) if meta is not None else None


def _observation_version_settled(payload: Mapping[str, Any], path: str, version: tuple[int, str] | None) -> bool:
    categories = payload.get("categories") or {}
    buckets = [(categories.get(family) or {}).get(path) for family in (_OBSERVATION_FAMILY, _UNROUTED_OBSERVATIONS)]
    if version is None:
        return not any(buckets)
    if (payload.get(_OBSERVATION_NO_MATCH) or {}).get(path) == list(version):
        return True
    return any(_observation_source_version(entry.get("component")) == version
               for bucket in buckets for entry in _unbucket(bucket))


def _observation_write_point(root: Path, payload: Mapping[str, Any], path: str, version) -> list[str | int] | None:
    """Settle a last write, including a no-match, when no earlier observation is owed."""
    from .vault_store import read

    point = _read_observation_checkpoint(payload)
    if point is None or version is None:
        return None
    try:
        with read.snapshot(root, holder="observation-delta") as view:
            head = _observation_checkpoint(view)
            changes = view.pages_changed_since(point[1]) if _observation_checkpoint(view, point[1]) == point else None
            if changes is None:
                return None
            _, changed = changes
            if any(name != path and _observation_path(name) for name in changed):
                return None
            return head if _page_version(view.page_meta(path)) == version else None
    except Exception:  # noqa: BLE001 - a later bounded read can replay the audit trail
        return None


def _sync_due_state_warm() -> bool:
    """Whether the suite asked for due-state background work to run inline."""
    return os.environ.get("EXOMEM_SYNC_DUE_STATE_WARM", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


_WARMING_LOCK = threading.Lock()


def _schedule_reconcile(
    vault_root: Path, *, today: dt.date, inline: bool = True,
) -> dict[str, Any] | None:
    """Start one fail-soft projection rebuild without delaying the caller."""
    if inline and _sync_due_state_warm():
        # The pytest suite creates hundreds of disposable vaults and then tears
        # them down immediately. Let those tests preserve deterministic carrier
        # assertions without leaving daemon workers racing tmpdir cleanup; the
        # focused warm-up tests remove this seam and exercise the production path.
        return reconcile(vault_root, today=today, missing_only=True)
    vault_root = Path(vault_root)
    key = str(vault_root)

    with _WARMING_LOCK:
        if key in _WARMING or key in _UNPERSISTED:
            return
        # A second caller can have observed the old missing state just before the
        # first worker persisted its result. Recheck while schedulers are ordered
        # so that stale observation cannot launch a second vault-wide audit.
        if load(vault_root) is not None:
            return
        _WARMING.add(key)

    def _run() -> None:
        try:
            from .foreground_activity import background_scope
            from .governance.principal import library_scope

            # An owner-local worker: a request's principal does not cross into this thread.
            with background_scope(vault_root), library_scope():
                reconcile(vault_root, today=today, missing_only=True)
        except Exception:  # noqa: BLE001
            # Due state is advisory. Its recovery may be retried by a later read,
            # but it must never fail the read that happened to notice the gap.
            log.warning(
                "background due-state projection rebuild failed for %s",
                vault_root,
                exc_info=True,
            )
        finally:
            with _WARMING_LOCK:
                _WARMING.discard(key)

    try:
        threading.Thread(
            target=_run,
            name="exomem-due-state-warm",
            daemon=True,
        ).start()
    except RuntimeError:
        with _WARMING_LOCK:
            _WARMING.discard(key)
        log.warning(
            "could not start background due-state projection rebuild for %s",
            vault_root,
            exc_info=True,
        )


def _schedule_catch_up(vault_root: Path, *, today: dt.date | None, now: dt.datetime | None) -> None:
    """Start the one ordinary reconcile that follows a missing-projection build that commits overtook.

    It is not `missing_only`, so no later commit discards it. It never runs inside the build that
    schedules it, whose own run has ended by then.
    """

    def catch_up() -> None:
        try:
            reconcile(vault_root, today=today, now=now)
        except Exception:  # noqa: BLE001 -- advisory; a later reconcile reflects the same commits
            log.warning("due-state catch-up reconcile failed for %s", vault_root, exc_info=True)

    _in_background(Path(vault_root), "due-state-catch-up", catch_up, inline=False)


@_owner_local
def _rotate_ownership(vault_root: Path, *, today: dt.date, deltas: bool = True) -> None:
    """Run today's ownership rotation once, and open the items it asked about.

    Fail-soft: the rotation is advisory, and a failure here must not fail the read or the
    rebuild that happened to trigger it. `deltas` is False inside a rebuild, whose own
    recompute reads the asked ledger.
    """
    from . import audit as audit_module
    from . import ownership_rotation
    from .vault import kb_root

    root = Path(vault_root)
    if not ownership_rotation.is_due(root, today):
        return
    try:
        pages = audit_module._parse_all(kb_root(root), root)
        newly = ownership_rotation.rotate(root, pages, today=today)
        if deltas and newly:
            asked = set(newly)
            opened = [
                page
                for page in pages
                if ownership_rotation.page_key(page.rel_path, page.frontmatter) in asked
            ]
            apply_ownership_delta(root, opened, today=today)
    except Exception:  # noqa: BLE001 - advisory work; a later read retries it
        log.warning("ownership rotation failed for %s", root, exc_info=True)


def _schedule_ownership_rotation(vault_root: Path, *, today: dt.date) -> None:
    """Start today's ownership rotation without delaying the caller, once a day per process."""
    from . import ownership_rotation

    root = Path(vault_root)
    if not ownership_rotation.is_due(root, today):
        return
    _in_background(root, "ownership-rotation", lambda: _rotate_ownership(root, today=today))


def _in_background(root: Path, job: str, work: Callable[[], None], *, inline: bool = True) -> None:
    """Run owner-local advisory `work` without delaying the caller, one worker per job and vault.

    A job already running for this vault is not started twice: the running one reads the state
    that the caller's change left. `work` reports its own faults. `inline=False` starts the
    worker even where the suite asks for inline work, as `_schedule_reconcile` does for a cold read.
    """
    if inline and _sync_due_state_warm():
        # The suite asks for background work inline (see `_schedule_reconcile`).
        work()
        return
    key = (str(root), job)
    with _BACKGROUND_LOCK:
        if key in _BACKGROUND:
            return
        _BACKGROUND.add(key)

    def _run() -> None:
        try:
            from .foreground_activity import background_scope
            from .governance.principal import library_scope

            # An owner-local worker: a request's principal does not cross into this thread.
            with background_scope(root), library_scope():
                work()
        finally:
            with _BACKGROUND_LOCK:
                _BACKGROUND.discard(key)

    try:
        threading.Thread(target=_run, name=f"exomem-{job}", daemon=True).start()
    except RuntimeError:
        with _BACKGROUND_LOCK:
            _BACKGROUND.discard(key)
        log.warning("could not start %s for %s", job, root, exc_info=True)


def apply_ownership_delta(
    vault_root: Path, pages: list[Any], *, today: dt.date | None = None
) -> None:
    """Replace the `ownership_review` rows of these pages, and nothing else.

    The narrow sibling of `apply_write_deltas`: the rotation asked about these pages, so
    only this family's rows for them can differ. It bumps no emission counter, because
    no governed write happened, and it runs no Source half.
    """
    from . import audit as audit_module

    today = today or dt.date.today()
    if not pages or _load_shared(vault_root) is None:
        return
    root = Path(vault_root)
    grouped = _entries_from_findings(root, audit_module._check_ownership_review(root, pages))
    rows = grouped.get("ownership_review") or {}
    with _LOCK:
        current = _load_shared(root)
        if current is None:
            return
        categories = dict(current.get("categories") or {})
        pages_map = dict(categories.get("ownership_review") or {})
        for page in pages:
            entries = rows.get(page.rel_path)
            if entries:
                pages_map[page.rel_path] = _bucket(entries, today)
            else:
                pages_map.pop(page.rel_path, None)
        categories["ownership_review"] = pages_map
        _persist_delta(root, current, categories, today, count_write=False)


def schedule_name_drift_refresh(vault_root: Path) -> None:
    """Rebuild the `name_drift` row off the caller's path, after a run renamed pages.

    A rename changes the drifted set that the row counts, and a page write cannot settle a
    vault-wide row, so the curation run that renamed pages asks for this when it ends.
    """
    root = Path(vault_root)
    _in_background(root, "name-drift-refresh", lambda: _refresh_name_drift(root))


def _refresh_name_drift(root: Path) -> None:
    try:
        refresh_name_drift(root)
    except Exception:  # noqa: BLE001 - advisory work; the next reconcile rebuilds the row
        log.warning("name-drift refresh failed for %s", root, exc_info=True)


def name_drift_reading(vault_root: Path) -> dict[str, Any] | None:
    """The stored name-drift row's meta: `{}` when the row holds no drift, None when none is stored.

    No audit. A projection written before the row kept its meta also answers None, so the caller
    scans as before until the next rebuild.
    """
    payload = _load_shared(Path(vault_root))
    rows = ((payload or {}).get("categories") or {}).get(NAME_DRIFT)
    if not isinstance(rows, dict):
        return None
    for bucket in rows.values():
        for entry in _unbucket(bucket):
            meta = entry.get("meta")
            return dict(meta) if isinstance(meta, Mapping) else None
    return {}


def refresh_name_drift(vault_root: Path, *, today: dt.date | None = None) -> None:
    """Replace the `name_drift` row from one pass over the corpus, and nothing else.

    It bumps no emission counter, because no governed write happened.
    """
    from . import audit as audit_module
    from .vault import kb_root

    today = today or dt.date.today()
    root = Path(vault_root)
    if _load_shared(root) is None:
        return
    pages = audit_module._parse_all(kb_root(root), root)  # noqa: SLF001 -- the audit's own corpus read
    findings = audit_module._check_name_drift(root, pages)
    rows = _entries_from_findings(root, findings).get(NAME_DRIFT) or {}
    with _LOCK:
        current = _load_shared(root)
        if current is None:
            return
        categories = dict(current.get("categories") or {})
        categories[NAME_DRIFT] = {
            path: _bucket(entries, today) for path, entries in sorted(rows.items())
        }
        _persist_delta(root, current, categories, today, count_write=False)


def _remember_unpersisted(vault_root: Path, payload: dict[str, Any]) -> None:
    """Keep an in-process copy of a projection that could not be written down.

    A KB directory that is read-only (or a vault on a mount that refuses the
    replace) makes `save` a silent no-op — it is best-effort by design. Without
    this, EVERY `ask_memory` and every bootstrap re-ran a four-category audit,
    which on a 600-page vault is ~169 ms against ~5 ms for a delta. Recomputing
    once per process and serving the copy is the honest recovery; the log line
    fires once so an operator can see why a vault is not persisting.
    """
    if state_path(vault_root).exists():
        return
    key = str(vault_root)
    with _LOCK:
        first = key not in _UNPERSISTED
        if len(_UNPERSISTED) >= _UNPERSISTED_CAP:
            _UNPERSISTED.pop(next(iter(_UNPERSISTED)), None)
        _UNPERSISTED[key] = payload
    if first:
        log.warning(
            "due-state projection could not be persisted at %s; serving an "
            "in-process copy and recomputing once per process",
            state_path(vault_root),
        )


@dataclass(frozen=True, slots=True)
class PageWrite:
    """One committed page write, as a projection delta reads it.

    `prior_markdown` is the page as it stood before an edit or delete, and
    `related_pages` are other pages the same operation changed. Both only widen
    which cited Sources are refreshed.
    """

    path: str
    prior_markdown: str | None = None
    related_pages: tuple[str, ...] = ()


def _cited_source_paths(
    vault_root: Path,
    write: PageWrite,
    page: Any,
    *,
    type_basis: Any,
    resolver: Callable[[], Any],
) -> set[str]:
    """The Sources whose coverage `write` can change.

    Every Source the page cites after the write, every Source it cited before
    (`prior_markdown`), every Source a page it changed in the same operation cites
    (`related_pages`, such as a superseded predecessor), and the page itself when it
    is a captured Source. The claims resolve to paths only: this reads no Source.
    `resolver` returns the one wikilink snapshot of this delta.
    """
    from . import find as find_module
    from . import note_types, source_closure

    claims: list[str] = []
    if page is not None:
        claims.extend(source_closure.claims_in(page.frontmatter, type_basis))
    if write.prior_markdown:
        claims.extend(source_closure.source_claims(write.prior_markdown, type_basis))
    for related in write.related_pages:
        other = find_module._CACHE.get(vault_root / str(related), vault_root)
        if other is not None:
            claims.extend(source_closure.claims_in(other.frontmatter, type_basis))
    paths: set[str] = set()
    if claims:
        snapshot = resolver()
        paths.update(
            path
            for path in (
                source_closure.resolve_reference(vault_root, claim, resolver=snapshot)
                for claim in dict.fromkeys(claims)
            )
            if path is not None
        )
    # A deleted page may have been a Source: its row has to go too.
    if page is None or type_basis.selects(page.page_type, note_types.captured_source):
        paths.add(write.path)
    return paths


def _source_findings(
    vault_root: Path, source_paths: list[str], episode_paths: list[str], *, resolver: Callable[[], Any]
) -> list[Any]:
    """The backlog findings of these Sources and recap revisions; a compiled one has none."""
    from . import audit as audit_module
    from . import find as find_module

    def lookup(path: str) -> Any:
        return find_module._CACHE.get(vault_root / path, vault_root)

    pages = [page for page in map(lookup, source_paths) if page is not None]
    revisions = [page for page in map(lookup, episode_paths) if page is not None]
    # The projection stores no excerpt, so the delta does not build one.
    return [
        *(
            audit_module._check_unprocessed_sources(
                vault_root, pages, today=_FAR_FUTURE, lookup=lookup, resolver=resolver,
                source_context=False,
            )
            if pages
            else ()
        ),
        *(
            audit_module._check_uncompiled_episodes(
                vault_root, revisions, lookup=lookup, resolver=resolver
            )
            if revisions
            else ()
        ),
    ]


@_owner_local
def apply_write_delta(
    vault_root: Path,
    rel_path: str,
    *,
    today: dt.date | None = None,
    prior_markdown: str | None = None,
    related_pages: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Recompute one written page's entries and re-aggregate. Bounded, no audit pass.

    Returns the updated projection, or None when there is nothing to delta against
    — a missing or unreadable projection is recovered by a read surface, never by
    turning this write into a vault-wide scan it would then have to pay for.
    `prior_markdown` and `related_pages` are as `PageWrite` describes them.
    """
    return apply_write_deltas(
        vault_root,
        [PageWrite(str(rel_path), prior_markdown, tuple(related_pages))],
        today=today,
    )


def refresh_after_writes(vault_root: Path, writes: Iterable[PageWrite]) -> None:
    """Apply the projection delta of writes that have committed, best effort.

    A fault here costs the projection a refresh that the next reconcile performs,
    never the write that already committed.
    """
    writes = list(writes)
    if not writes:
        return
    try:
        apply_write_deltas(vault_root, writes)
    except Exception:  # noqa: BLE001 - a projection delta never breaks a committed write
        log.debug("due-state delta failed for %d written page(s)", len(writes), exc_info=True)


class _ResolverUnavailable(Exception):
    """The Source half needs the vault resolver and only a walk of the vault can supply it."""


def _source_half(
    vault_root: Path,
    writes: list[PageWrite],
    page_of: Mapping[str, Any],
    *,
    resolver: Callable[[], Any],
) -> tuple[list[str], list[str], list[Any]]:
    """The Sources and the recap revisions these writes can change, and the backlog findings of each.

    This is the only part of a write's delta that needs the wikilink resolver: a
    claim in `sources:` resolves to a path through it.
    """
    from . import episode_coverage, note_types

    type_basis = note_types.Basis(vault_root)
    source_paths = sorted(
        set().union(
            *(
                _cited_source_paths(
                    vault_root, write, page_of[write.path], type_basis=type_basis,
                    resolver=resolver,
                )
                for write in writes
            )
        )
    )
    # A citation of one recap changes the coverage of its episode's live revision.
    episode_paths = sorted(episode_coverage.revision_paths(vault_root, source_paths))
    return source_paths, episode_paths, _source_findings(
        vault_root, source_paths, episode_paths, resolver=resolver
    )


def _backlog_rows(
    categories: Mapping[str, Any],
    source_paths: list[str],
    episode_paths: list[str],
    grouped: Mapping[str, Mapping[str, list[dict[str, Any]]]],
    today: dt.date,
) -> dict[str, Any]:
    """Both backlogs' rows after these Sources and recap revisions take their recomputed entries.

    Rows of the Sources a write's pages cite, not of the pages: a live note
    compiles a Source, a draft or a retired note does not.
    """
    rows: dict[str, Any] = {}
    for family, paths in ((SOURCE_BACKLOG, source_paths), (EPISODE_BACKLOG, episode_paths)):
        backlog = dict(categories.get(family) or {})
        entries = grouped.get(family) or {}
        for path in paths:
            if path in entries:
                backlog[path] = _bucket(entries[path], today)
            else:
                backlog.pop(path, None)
        rows[family] = backlog
    return rows


@dataclass(slots=True)
class _DeferredSource:
    """The writes queued for one vault's background Source half, and the day to bucket by."""

    writes: list[PageWrite]
    today: dt.date


#: Source halves waiting for a worker, by vault. The key's presence means one worker is
#: queued or running for that vault and drains this entry, so a burst of writes shares
#: one resolver build. Guarded by `_LOCK`; a key lives only as long as its worker.
_DEFERRED_SOURCE: dict[str, _DeferredSource] = {}


@_owner_local
def _apply_source_half(
    vault_root: Path, writes: list[PageWrite], *, today: dt.date
) -> None:
    """Refresh the `SOURCE_BACKLOG` rows of `writes`, building the resolver from disk.

    The resolver comes first and the pages are read after it, so the walk's duration
    never ages the page state the rows are computed from. Only the Source rows are
    merged, so nothing a later write stored for these pages is overwritten.
    """
    from . import find as find_module

    snapshot = find_module.writer_resolver_snapshot(vault_root)
    page_of = {
        write.path: find_module._CACHE.get(vault_root / write.path, vault_root)
        for write in writes
    }
    source_paths, episode_paths, findings = _source_half(
        vault_root, writes, page_of, resolver=lambda: snapshot
    )
    grouped = _entries_from_findings(vault_root, findings)
    with _LOCK:
        current = _load_shared(vault_root)
        if current is None:
            return
        categories = dict(current.get("categories") or {})
        categories.update(_backlog_rows(categories, source_paths, episode_paths, grouped, today))
        _save_unless_unchanged(vault_root, current, {**current, "categories": categories})


def _defer_source_half(vault_root: Path, writes: list[PageWrite], *, today: dt.date) -> None:
    """Hand a Source half that needs a disk-built resolver to a background worker.

    The worker is not a daemon thread. Nothing retries a Source half that is lost
    (`reconcile` rebuilds a missing projection, not a stale row), and a one-shot
    process such as the command line would otherwise exit and kill the worker first.
    """
    vault_root = Path(vault_root)
    key = str(vault_root)
    with _LOCK:
        queued = _DEFERRED_SOURCE.get(key)
        if queued is not None:
            # The worker already queued or running for this vault takes these writes too.
            queued.writes.extend(writes)
            queued.today = today
            return
        _DEFERRED_SOURCE[key] = _DeferredSource(list(writes), today)

    def _next() -> _DeferredSource | None:
        with _LOCK:
            queued = _DEFERRED_SOURCE.get(key)
            if queued is None or not queued.writes:
                # Emptied and removed in one step, so a write arriving now starts a worker.
                _DEFERRED_SOURCE.pop(key, None)
                return None
            taken = _DeferredSource(queued.writes, queued.today)
            queued.writes = []
            return taken

    def _run() -> None:
        drained = False
        try:
            from .foreground_activity import background_scope
            from .governance.principal import library_scope

            # An owner-local worker: a request's principal does not cross into this thread.
            # It takes no mutation boundary: it merges its rows under `_LOCK` alone.
            with background_scope(vault_root), library_scope():
                while (batch := _next()) is not None:
                    try:
                        _apply_source_half(vault_root, batch.writes, today=batch.today)
                    except Exception:  # noqa: BLE001
                        # Advisory: the next reconcile repairs a batch that did not land.
                        log.warning(
                            "background Source backlog refresh failed for %s",
                            vault_root,
                            exc_info=True,
                        )
            drained = True
        except Exception:  # noqa: BLE001
            log.warning(
                "background Source backlog worker failed for %s", vault_root, exc_info=True
            )
        finally:
            if not drained:
                _drop_deferred_source(vault_root, key)

    try:
        threading.Thread(target=_run, name="exomem-due-state-source-backlog").start()
    except RuntimeError:
        log.warning(
            "could not start the background Source backlog refresh for %s",
            vault_root,
            exc_info=True,
        )
        _drop_deferred_source(vault_root, key)


def _drop_deferred_source(vault_root: Path, key: str) -> None:
    """Forget a vault's queued Source halves when no worker will run them, and say so."""
    with _LOCK:
        dropped = _DEFERRED_SOURCE.pop(key, None)
    if dropped is not None and dropped.writes:
        log.warning(
            "dropped %d queued write(s) of the Source backlog refresh for %s; "
            "the next reconcile repairs the rows",
            len(dropped.writes),
            vault_root,
        )


@_owner_local
def apply_write_deltas(
    vault_root: Path,
    writes: Iterable[PageWrite],
    *,
    today: dt.date | None = None,
) -> dict[str, Any] | None:
    """Recompute the entries of a batch of written pages with one load and one save.

    The same bounded delta as `apply_write_delta`, per page, and None for the same
    reason: a missing projection is recovered by a read surface. One batch shares one
    wikilink snapshot, one review-ref lookup and one save of the projection, so a
    bulk import pays for the projection once per batch rather than once per page.

    The page-local half always runs here and the returned projection carries it. The
    Source half, which resolves the pages' `sources:` claims, needs the wikilink
    resolver. This thread never walks the vault to build one: a walk costs seconds on a
    large vault, and this runs inside the write's mutation boundary. When neither the
    warm cache nor the corpus context supplies one, only the Source half is handed to
    a background worker (`_defer_source_half`) and its rows are refreshed later.
    """
    from . import audit as audit_module
    from . import find as find_module

    today = today or dt.date.today()
    payload = _load_shared(vault_root)
    if payload is None:
        # A cold builder can be publishing the projection while this write commits.
        with _LOCK:
            payload = _load_shared(vault_root)
        if payload is None:
            return None

    vault_root = Path(vault_root)
    writes = [
        PageWrite(
            str(write.path).replace("\\", "/").lstrip("/"),
            write.prior_markdown,
            tuple(write.related_pages),
        )
        for write in writes
    ]
    page_of: dict[str, Any] = {}
    for write in writes:
        _track_batch_path(vault_root, write.path)
        page_of[write.path] = find_module._CACHE.get(vault_root / write.path, vault_root)
    pages = [page for page in page_of.values() if page is not None]

    # The suite asks for background work inline, so there the walk may happen here.
    allow_disk = _sync_due_state_warm()

    @functools.lru_cache(maxsize=1)
    def resolver() -> Any:
        # One snapshot for the whole delta, built on first use. Building it walks the
        # vault, so the two steps of the Source half share it instead of each paying for one.
        snapshot = find_module.writer_resolver_snapshot(vault_root, allow_disk=allow_disk)
        if snapshot is None:
            raise _ResolverUnavailable
        return snapshot

    findings: list[Any] = []
    source_paths: list[str] = []
    episode_paths: list[str] = []
    source_deferred = False
    try:
        source_paths, episode_paths, source_findings = _source_half(
            vault_root, writes, page_of, resolver=resolver
        )
        findings.extend(source_findings)
    except _ResolverUnavailable:
        source_deferred = True
    if pages:
        findings.extend(
            audit_module._check_prediction_window(vault_root, pages, today=_FAR_FUTURE)
        )
        findings.extend(
            audit_module._check_unfinished_experiments(
                vault_root, pages, today=_FAR_FUTURE
            )
        )
        findings.extend(
            audit_module._check_question_aging(vault_root, pages, today=_FAR_FUTURE)
        )
        findings.extend(audit_module._check_ownership_review(vault_root, pages))
        findings.extend(audit_module._check_note_cohesion(vault_root, pages))
        # Page-local half of a split category: these pages' own pointers only.
        findings.extend(_page_local_supersession(vault_root, pages))
    # One grouping, so the Source rows and the page rows share one review-ref lookup.
    grouped = _entries_from_findings(vault_root, findings)

    with _LOCK:
        current = _load_shared(vault_root) or payload
        categories = dict(current.get("categories") or {})
        role_index = current.get("role_state")
        if isinstance(role_index, dict):
            from . import artifact_role_review, artifact_role_state, note_types
            enabled = set(PAGE_DELTA_CATEGORIES) & set(artifact_role_review.FAMILIES)
            if enabled:
                trial_basis = note_types.Basis(vault_root, owner_local=True)
                for rel, page in page_of.items():
                    try:
                        artifact_role_state.apply_delta(vault_root, rel, page, families=enabled)
                        if page is not None and trial_basis.selects(
                            page.page_type, note_types.trial
                        ):
                            role_index = {**role_index, "has_origins": True}
                    except Exception:  # noqa: BLE001 - committed mutation retains its receipt
                        log.debug("artifact role delta unavailable", exc_info=True)
        for category in PAGE_DELTA_CATEGORIES:
            if category in {"artifact_role_promotion", "transient_state_review"}:
                continue
            pages_map = dict(categories.get(category) or {})
            for rel in page_of:
                entries = (grouped.get(category) or {}).get(rel)
                if entries:
                    pages_map[rel] = _bucket(entries, today)
                else:
                    pages_map.pop(rel, None)
            categories[category] = pages_map
        for category, settleable in DELTA_DEFECTS.items():
            pages_map = dict(categories.get(category) or {})
            for rel in page_of:
                # Keep every stored defect this write cannot decide (the chain-scoped
                # half), replace only the page-local ones it just recomputed.
                preserved = [
                    entry
                    for entry in _unbucket(pages_map.get(rel))
                    if str(entry.get("defect") or "") not in settleable
                ]
                entries = preserved + list((grouped.get(category) or {}).get(rel) or [])
                if entries:
                    pages_map[rel] = _bucket(entries, today)
                else:
                    pages_map.pop(rel, None)
            categories[category] = pages_map
        categories.update(_backlog_rows(categories, source_paths, episode_paths, grouped, today))
        updated = {
            "version": SCHEMA_VERSION,
            "computed_on": today.isoformat(),
            "categories": categories,
            # One governed page write, one tick. This is the denominator the
            # "more automatic" claim is measured against, and it has to be
            # persisted because the emission governor above it is per-process
            # memory no projector can read.
            "emission": _bump_ledger(vault_root, current, writes=len(writes)),
            # Carried, not rebuilt. A page write learns nothing about bindings
            # and must not drop the index the structured deltas depend on --
            # losing it here would silently send every later plan write back to
            # doing nothing at all until the next reconcile.
            **(
                {"bindings": current["bindings"]}
                if isinstance(current.get("bindings"), dict)
                else {}
            ),
            "claims": current.get("claims") or {},
            # Carried for the same reason `bindings` is: a page write learns
            # nothing about row groups and must not drop their index.
            "recurrence": current.get("recurrence") or {},
            "role_state": role_index,
            **_carried_projection_cursors(current),
        }
        _save_unless_unchanged(vault_root, current, updated)
    if source_deferred:
        _defer_source_half(vault_root, writes, today=today)
    return updated


#: The one family whose entries a STRUCTURED write maintains. Named, not derived,
#: because the two deltas below edit entries field by field and only this
#: family's stored `component` makes that possible; a second structured family
#: would need its own edit rules, and silently reusing these would corrupt it.
#: Whether it is maintained AT ALL is still `STRUCTURED_DELTA_CATEGORIES`'
#: decision -- see `_settles_at_write_time`.
_OUTCOME_FAMILY = "unreflected_outcomes"
_OBSERVATION_FAMILY = "unreflected_observations"
_RECURRENCE_FAMILY = "recurring_outcomes"
_UNROUTED_OBSERVATION = "unrouted"
# Private projection inputs. The reader renders them as the existing observation family.
_UNROUTED_OBSERVATIONS = "unrouted_observations"


@dataclass(eq=False)
class PendingObservation:
    """The committed input while its request worker is still preparing advice."""

    path: str
    entries: dict[str, Any] | None
    superseded: bool = False
    previous: PendingObservation | None = None


_PENDING_OBSERVATION_LOCK = threading.Lock()
_PENDING_OBSERVATIONS: dict[Path, weakref.WeakSet[PendingObservation]] = {}


def stage_observation(
    root: Path,
    path: str,
    *,
    ref: str,
    terms: Iterable[str],
    aliases: Iterable[str],
    facets: Mapping[str, Iterable[str]] | None,
    source_version: tuple[int, str] | None,
) -> PendingObservation:
    """Let a Record that commits next reflect this page before its advice lands."""
    now = dt.datetime.now(dt.UTC)
    signal = _observation_signal(path, ref, aliases, facets, source_version, now)
    entries = None
    if ref:
        entries = _bucket([_unrouted_observation(signal, terms, [])], now.date(), now=now)
    pending = PendingObservation(path, entries)
    # This runs on the store thread. It never waits on the projection's file I/O lock.
    with _PENDING_OBSERVATION_LOCK:
        active = _PENDING_OBSERVATIONS.setdefault(root, weakref.WeakSet())
        for earlier in active:
            if earlier.path == path and not earlier.superseded:
                earlier.superseded = True
                pending.previous = earlier
        active.add(pending)
    return pending


def _pending_observation_buckets(pending: PendingObservation | None) -> Iterable[Any]:
    # Each newer leaf points at the previous in-flight leaf for this path. The stable ref
    # and the currently matched terms decide which of that leaf's evidence still applies.
    buckets = []
    while pending is not None:
        buckets.append(pending.entries)
        pending = pending.previous
    return reversed(buckets)


def _observation_signal(
    path: str,
    ref: str,
    aliases: Iterable[str],
    facets: Mapping[str, Iterable[str]] | None,
    source_version: tuple[int, str] | None,
    now: dt.datetime,
) -> dict[str, Any]:
    return {
        "page_path": path,
        "observation_ref": ref,
        "observation_aliases": sorted({
            text for raw in (path, ref, *aliases) if (text := str(raw or "").strip())
        })[:3],
        "observed_at": now.isoformat(),
        **({"source_version": list(source_version)} if source_version is not None else {}),
        **observation_facets_component(facets),
    }


def _unrouted_observation(
    signal: dict[str, Any], terms: Iterable[str], reflectors: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "path": signal["page_path"],
        "ref": "",
        "due": observation_due_at(signal["observed_at"]),
        "component": {
            **signal,
            "family": _OBSERVATION_FAMILY,
            "kind": _UNROUTED_OBSERVATION,
            # The matcher also uses the whole title and natural key. Keep authored terms.
            "terms": list(terms),
            "reflecting_records": list(reflectors),
        },
    }


def _settles_at_write_time() -> bool:
    """Whether one structured write may settle this family, per the declaration.

    `DELTA_CATEGORIES` is the single answer to "what can one write settle", and
    the two subsets partition it. Reading it here rather than assuming it keeps
    the declaration load-bearing: take the family out of `DELTA_CATEGORIES` (or
    hand it to the page loop) and the write path stops maintaining it, which is
    exactly the mechanism-removal probe.
    """
    return _OUTCOME_FAMILY in STRUCTURED_DELTA_CATEGORIES


def _observations_at_write_time() -> bool:
    """Whether structured deltas maintain the observation family."""
    return _OBSERVATION_FAMILY in STRUCTURED_DELTA_CATEGORIES


def _recurrence_at_write_time() -> bool:
    """Whether structured deltas maintain the recurrence family."""
    return _RECURRENCE_FAMILY in STRUCTURED_DELTA_CATEGORIES


def _observation_reflectors(bucket: Any, observation_ref: str) -> Iterable[dict[str, Any]]:
    for previous in _unbucket(bucket):
        prior = previous.get("component")
        if not isinstance(prior, Mapping) or prior.get("observation_ref") != observation_ref:
            continue
        for record in prior.get("reflecting_records") or ():
            if not isinstance(record, Mapping) or not record.get("path") or not record.get("key"):
                continue
            collection = record.get("collection") or prior.get("collection")
            if collection:
                yield {
                    **record,
                    "collection": collection,
                    "basis_terms": record.get("basis_terms", prior.get("matched_terms") or ()),
                }


def _moved_reflectors(bucket: Any, signal: Mapping[str, Any]) -> Iterable[dict[str, Any]]:
    aliases = set(signal["observation_aliases"])
    for record in _observation_reflectors(bucket, signal["observation_ref"]):
        path_fields = record.pop("path_link_fields", None)
        if path_fields is not None:
            fields = set(record.pop("stable_link_fields", ()))
            for alias in aliases:
                fields.update(path_fields.get(alias, ()))
            record["link_fields"] = sorted(fields)
            if not fields:
                if not record.get("key_fields"):
                    continue
                record["support"] = "natural_key"
        elif record.get("support") == "link":
            # Older projections recorded the supporting row without the link's target.
            record["recheck_moved_link"] = True
        yield record


def _matched_reflection(record: Mapping[str, Any], matched: set[str]) -> dict[str, Any] | None:
    support = record.get("support")
    saved = {
        key: value for key, value in record.items() if key not in {"collection", "basis_terms"}
    }
    if support == "link":
        return saved
    if support == "natural_key":
        terms = sorted(matched.intersection(record.get("terms") or ()))
        return {**saved, "terms": terms} if terms else None
    return saved if matched == set(record.get("basis_terms") or ()) else None


def _bind_observation_route(
    signal: Mapping[str, Any], route: Mapping[str, Any], claims: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    collection = str(route.get("collection") or "")
    claim = claims.get(collection) if isinstance(claims, Mapping) else None
    if not isinstance(claim, Mapping) or not claim.get("collection_id"):
        return None
    matched = set(route.get("matched_terms") or ())
    return {
        **{key: value for key, value in signal.items() if key != "kind"},
        "collection": collection,
        "collection_id": claim["collection_id"],
        "collection_title": route.get("title"),
        "matched_terms": sorted(matched),
        "reflecting_records": [
            support for record in signal.get("reflecting_records") or ()
            if isinstance(record, Mapping) and record.get("collection") == collection
            and (support := _matched_reflection(record, matched)) is not None
        ],
    }


def _current_observation_source(root: Path, path: str, component: Mapping[str, Any]) -> bool:
    version = _observation_source_version(component)
    if version is None:
        return True
    from .collection_store.connection import CollectionStoreError
    from .vault_store import mode, read

    try:
        meta = read.owned_meta(root, path)
        if meta is not None:
            return (meta.revision, meta.sha256) == version
        if not mode.store_mode_for_reads(root):
            from . import vault

            content = vault.read_bytes_without_pinning(root / path, root)
            return hashlib.sha256(content).hexdigest() == version[1]
    except (OSError, CollectionStoreError):
        return False
    return False


def _observation_source_version(component: Any) -> tuple[int, str] | None:
    version = component.get("source_version") if isinstance(component, Mapping) else None
    if (
        isinstance(version, list) and len(version) == 2
        and type(version[0]) is int and isinstance(version[1], str)
    ):
        return version[0], version[1]
    return None


def apply_observation_write_delta(
    vault_root: Path,
    *,
    path: str,
    observation_ref: str,
    terms: list[str] | tuple[str, ...],
    routing: Mapping[str, Any] | None,
    observed_at: dt.datetime | None = None,
    observation_aliases: Iterable[str] = (),
    facets: Mapping[str, Iterable[str]] | None = None,
    routing_available: bool = True,
    source_version: tuple[int, str] | None = None,
    pending: PendingObservation | None = None,
) -> dict[str, Any] | None:
    """Fold one committed observation into its own structured family.

    `facets` are the page's type, category, project and tags; they are stored
    so a serve under a narrower audience re-applies `claims.match` exactly as
    the write did. Return None when the bucket is unchanged or state is unavailable.
    If routing was unavailable, keep the page signal for the read's own routing decision.
    """
    from . import collection_claims

    if not _observations_at_write_time():
        return None
    now = observed_at or dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.UTC)
    now = now.astimezone(dt.UTC)
    with _LOCK:
        if pending is not None and pending.superseded:
            return None
        current = _load_shared(vault_root)
        if current is None:
            return None
        categories = dict(current.get("categories") or {})
        pages = dict(categories.get(_OBSERVATION_FAMILY) or {})
        unrouted = dict(categories.get(_UNROUTED_OBSERVATIONS) or {})
        previous_bucket = pages.get(path) or unrouted.get(path)
        previous = _unbucket(previous_bucket)
        if source_version is not None and any(
            (version := _observation_source_version(entry.get("component"))) is not None
            and version[0] > source_version[0]
            for entry in previous
        ):
            return None
        signal = _observation_signal(
            path, observation_ref, observation_aliases, facets, source_version, now,
        )
        reflectors = {
            (record["collection"], record["path"], record["key"]): record
            for bucket in chain((previous_bucket,), _pending_observation_buckets(pending))
            for record in _observation_reflectors(bucket, observation_ref)
        }
        # A newer write can inherit reflection evidence from a worker whose route
        # has not landed. Keep that evidence for the reader's row and field checks.
        neutral = not routing_available or any(
            "link_fields" in record or "key_fields" in record for record in reflectors.values()
        )
        collection = str(routing.get("collection") or "") if isinstance(routing, Mapping) else ""
        manifest = _load_manifest(Path(vault_root), collection) if not neutral and collection else None
        if isinstance(routing, Mapping) and (manifest is None or manifest.semantic_profile != "records"):
            # A selected route that cannot be confirmed is different from a definite no-match.
            neutral = True
        replacement: dict[str, Any] | None = None
        if neutral:
            replacement = _unrouted_observation(signal, terms, reflectors.values())
        elif isinstance(routing, Mapping):
            if manifest is not None and manifest.semantic_profile == "records":
                from . import audit as audit_module

                component = {
                    **signal,
                    "collection": collection,
                    "collection_id": str(manifest.collection_id),
                    "collection_title": str(manifest.title),
                    "terms": sorted(collection_claims.normalize_terms(terms)),
                }
                finding = audit_module.unreflected_observation_component(
                    component,
                    routing.get("matched_terms") or (),
                    routing.get("matched_predicates") or (),
                )
                if finding is not None:
                    refs = review_state_module.refs_for_paths(
                        Path(vault_root), sorted({finding.path, *(finding.paths or [])})
                    )
                    replacement = _entry(Path(vault_root), finding, refs)
                    if replacement is not None:
                        matched = set(
                            str(term)
                            for term in (finding.component or {}).get("matched_terms") or ()
                        )
                        retained: dict[tuple[str, str], dict[str, Any]] = {}
                        for record in reflectors.values():
                            if record["collection"] != collection:
                                continue
                            record_path, record_key = record["path"], record["key"]
                            if _page_exists(Path(vault_root), record_path) is False:
                                continue
                            support = _matched_reflection(record, matched)
                            if support is not None:
                                retained[(record_path, record_key)] = support
                        replacement["component"] = {
                            **dict(replacement.get("component") or {}),
                            "reflecting_records": [
                                retained[key] for key in sorted(retained)
                            ],
                        }
        target = unrouted if neutral else pages
        other = pages if neutral else unrouted
        bucket = _bucket([replacement], now.date(), now=now) if replacement is not None else None
        _track_batch_path(vault_root, str(path))
        point = _observation_write_point(Path(vault_root), current, path, source_version)
        prior_no_match = current.get(_OBSERVATION_NO_MATCH) or {}
        no_match = dict(prior_no_match)
        if (source_version is not None and point is None and not neutral and bucket is None
                and _read_observation_checkpoint(current) is not None):
            # An earlier unfinished write can hold the cursor. Preserve this write's definite absence.
            no_match[path] = list(source_version)
        else:
            no_match.pop(path, None)
        point_moved = point is not None and point != current.get(_OBSERVATION_AUDIT_POINT)
        no_match_changed = no_match != prior_no_match
        if bucket == target.get(path) and path not in other and not point_moved and not no_match_changed:
            return None
        other.pop(path, None)
        if bucket is None:
            target.pop(path, None)
        else:
            target[path] = bucket
        categories[_OBSERVATION_FAMILY] = pages
        if unrouted:
            categories[_UNROUTED_OBSERVATIONS] = unrouted
        else:
            categories.pop(_UNROUTED_OBSERVATIONS, None)
        return _persist_delta(
            Path(vault_root), current, categories, now.date(), count_write=False, observation_point=point,
            observation_no_match=no_match if no_match_changed else None,
        )


def _observation_move_targets(root: Path, moves, manifest, values) -> dict[str, tuple[str, ...]]:
    """Find the current aliases of parked identities in one canonical snapshot."""
    from . import audit as audit_module
    from . import memory_refs, request_budget
    from .collection_store.connection import CollectionStoreError, CollectionStoreUnavailable
    from .vault_store import read

    links = set(audit_module._observation_path_links(manifest, values))
    if not links:
        return {}
    wanted = {
        identity: ref for bucket in moves.values() for entry in _unbucket(bucket)
        if (ref := (entry.get("component") or {}).get("observation_ref"))
        if (identity := memory_refs.parse_memory_ref(ref)) is not None
    }
    explicit = set()
    for raw in links:
        path = managed_form(managed_respell(raw.strip().replace("\\", "/")))
        if _observation_path(path):
            explicit.add(path if path.lower().endswith(".md") else f"{path}.md")
    allowance = request_budget.ReadCheckpoint(
        request_budget.current() or request_budget.RequestBudget(seconds=request_budget.ACTIVATION_DOOR_BUDGET_SECONDS),
        bound_store_reads=True,
        parent=request_budget.current_checkpoint(),
    )
    try:
        with request_budget.checking(allowance), read.snapshot(
            root, join_request=False, holder="observation-move-targets",
        ) as view:
            # The index may lag a move. Check both its candidates and the Record's own literal paths.
            indexed = memory_refs.store_identity_candidates_at(view.connection, list(wanted))
            metadata = view.page_metas(explicit | {path for _, path in indexed if _observation_path(path)})
    except (CollectionStoreError, CollectionStoreUnavailable, OSError, sqlite3.Error,
            request_budget.ReadBudgetExhausted):
        log.debug("stored observation aliases unavailable", exc_info=True)
        return {}
    targets: dict[str, set[str]] = {}
    for path, meta in metadata.items():
        frontmatter = json.loads(meta.frontmatter_json or "{}")
        if (ref := wanted.get(memory_refs.read_identity(frontmatter).id)) is None:
            continue
        companion = frontmatter.get("governance_companion")
        alias = companion.get("artifact_path") if isinstance(companion, Mapping) else None
        aliases = targets.setdefault(ref, set())
        aliases.add(path)
        if isinstance(alias, str):
            aliases.add(alias)
    return {ref: tuple(sorted(paths)) for ref, paths in targets.items()}


def _settle_observations_for_record(
    pages: dict[str, Any],
    manifest: Any,
    path: str,
    key: str,
    values: Mapping[str, Any],
    today: dt.date,
    affected_paths: set[str] | None = None,
    *,
    move_targets: Mapping[str, tuple[str, ...]] | None = None,
) -> None:
    """Refresh one record's reflection support without rescanning Records."""
    from . import audit as audit_module

    parked = move_targets is not None
    for page_path in list(pages):
        retained: list[dict[str, Any]] = []
        changed = False
        for entry in _unbucket(pages.get(page_path)):
            component = entry.get("component")
            if not isinstance(component, Mapping) or component.get("family") != _OBSERVATION_FAMILY:
                retained.append(entry)
                continue
            kind = component.get("kind")
            neutral = kind == _UNROUTED_OBSERVATION
            collection = str(manifest.path)
            if kind == BACKFILL_KIND or (not neutral and component.get("collection") != collection):
                # A grouped backfill is recompute-only: reconcile re-derives
                # which of its pages a record now reflects.
                retained.append(entry)
                continue
            reflectors = [
                dict(record)
                for record in component.get("reflecting_records") or ()
                if isinstance(record, Mapping)
                and not (
                    str(record.get("path") or "") == str(path)
                    and str(record.get("key") or "") == str(key)
                    and (not neutral or record.get("collection") == collection)
                )
            ]
            observation_ref = str(component.get("observation_ref") or "")
            authored_terms = (component.get("terms") or ()) if (parked or neutral) else None
            targets = move_targets.get(observation_ref, ()) if move_targets is not None else ()
            support = audit_module._record_observation_support(
                manifest,
                values,
                page_path="" if parked else str(component.get("page_path") or ""),
                observation_ref=observation_ref,
                matched_terms=component.get("matched_terms") or (),
                observation_aliases=targets if parked else component.get("observation_aliases") or (),
                authored_terms=authored_terms,
            )
            if support is not None:
                reflector = {"path": str(path), "key": str(key), **support}
                if parked and support.get("link_fields"):
                    link_fields = support["link_fields"]
                    reflector["path_link_fields"] = {
                        target: [name for name in link_fields if audit_module._link_targets_observation(
                            values.get(name), page_path=target, observation_ref="",
                        )] for target in targets
                    }
                    reflector["stable_link_fields"] = [
                        name for name in link_fields if audit_module._link_targets_observation(
                            values.get(name), page_path="", observation_ref=observation_ref,
                        )
                    ]
                if neutral:
                    reflector["collection"] = collection
                reflectors.append(reflector)
            retained.append(
                {
                    **entry,
                    "component": {
                        **dict(component),
                        "reflecting_records": sorted(
                            reflectors,
                            key=lambda record: (
                                str(record.get("path") or ""),
                                str(record.get("key") or ""),
                            ),
                        ),
                    },
                }
            )
            changed = True
        if not changed:
            continue
        replacement = _bucket(retained, today) if retained else None
        if affected_paths is not None and replacement != pages.get(page_path):
            affected_paths.add(page_path)
        if retained:
            pages[page_path] = replacement
        else:
            pages.pop(page_path, None)


def _settle_pending_observations(root: Path, manifest: Any, path: str, key: str,
                                 values: Mapping[str, Any], today: dt.date) -> None:
    # The caller holds the projection lock. Registration only holds the short in-memory lock.
    with _PENDING_OBSERVATION_LOCK:
        pending = tuple(_PENDING_OBSERVATIONS.get(root, ()))
    for observation in pending:
        if observation.entries is None:
            continue
        pages = {observation.path: observation.entries}
        _settle_observations_for_record(pages, manifest, path, key, values, today)
        observation.entries = pages[observation.path]


def _bindings_index(payload: Any) -> dict[str, list[dict[str, Any]]]:
    """The persisted binding index, or an empty one. Never authoritative."""
    rows = (payload or {}).get("bindings")
    return rows if isinstance(rows, dict) else {}


def _entry_item_key(entry: Any) -> str:
    component = (entry or {}).get("component")
    return str((component or {}).get("item_key") or "") if isinstance(component, dict) else ""


def _entry_records(entry: Any) -> str:
    """Which Records collection's binding this entry is about."""
    component = (entry or {}).get("component")
    if not isinstance(component, dict):
        return ""
    return str(component.get("records_collection") or "")


def _entry_binding(entry: Any) -> tuple[str, str]:
    """The stored entry's identity WITHIN a page: the item, and the binding.

    Not the item alone. Two Records collections joined to one Planning collection
    is an ordinary shape -- two sources logging deliveries against one plan -- and
    the audit reports it as two findings, one per binding, each with its own
    joined records and therefore its own fingerprint. A projection keyed by the
    item collapsed them into one entry whose fingerprint was composed over the
    union, which is a value no audit produces: the block reported one finding
    where two were owed, and a dismissal taken against it bound to nothing.
    """
    return (_entry_item_key(entry), _entry_records(entry))


def _stored_joined(entry: Any) -> list[tuple[str, str]]:
    component = (entry or {}).get("component")
    if not isinstance(component, dict):
        return []
    return [
        (str(pair[0]), str(pair[1]))
        for pair in component.get("joined") or []
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    ]


def _find_outcome_entry(
    pages: dict[str, Any], item_path: str, item_key: str, records_path: str
) -> dict[str, Any] | None:
    for entry in _unbucket(pages.get(item_path)):
        if _entry_binding(entry) == (item_key, records_path):
            return entry
    return None


def _item_entries(pages: dict[str, Any], item_path: str, item_key: str) -> list[dict[str, Any]]:
    """Every binding's entry for ONE plan item, in stored order."""
    return [row for row in _unbucket(pages.get(item_path)) if _entry_item_key(row) == item_key]


def _replace_page_rows(
    pages: dict[str, Any], item_path: str, rows: list[dict[str, Any]], today: dt.date
) -> None:
    if rows:
        pages[item_path] = _bucket(rows, today)
    else:
        pages.pop(item_path, None)


def _put_outcome_entry(
    pages: dict[str, Any],
    item_path: str,
    item_key: str,
    records_path: str,
    entry: dict[str, Any] | None,
    today: dt.date,
) -> None:
    """Replace (or drop) exactly ONE binding's entry for one item. Nothing else moves.

    A Markdown-log Planning collection keeps every item in one file, so a page can
    hold several entries; and one item can be bound to several Records
    collections, so an item can hold several entries too. The unit of replacement
    is therefore the `(item, binding)` pair -- the audit's own unit. Replacing the
    page wholesale deletes other items' findings; replacing the item wholesale
    deletes the other bindings' findings, which is what H1 was.
    """
    rows = [
        row
        for row in _unbucket(pages.get(item_path))
        if _entry_binding(row) != (item_key, records_path)
    ]
    if entry is not None:
        rows.append(entry)
    _replace_page_rows(pages, item_path, rows, today)


def _drop_item_entries(
    pages: dict[str, Any], item_path: str, item_key: str, today: dt.date
) -> None:
    """Drop EVERY binding's entry for one item -- the item left the open state.

    A closed item is not a finding whatever joins to it, so this is the one place
    that is right to work item-wide rather than per binding.
    """
    rows = [row for row in _unbucket(pages.get(item_path)) if _entry_item_key(row) != item_key]
    _replace_page_rows(pages, item_path, rows, today)


def _compose_outcome_entry(
    vault_root: Path, component: Mapping[str, Any], joined: list[tuple[str, str]]
) -> dict[str, Any] | None:
    """One entry, through the family's own composer. No vault read beyond refs."""
    from . import audit as audit_module

    finding = audit_module.unreflected_component(component, joined)
    if finding is None:
        return None
    paths = sorted({finding.path, *(finding.paths or [])})
    return _entry(
        vault_root, finding, review_state_module.refs_for_paths(vault_root, paths)
    )


def _compose_recurrence_entry(
    vault_root: Path, component: Mapping[str, Any], rows: list[Any]
) -> dict[str, Any] | None:
    """One recurrence entry, through the family's own composer. No vault read beyond refs."""
    from . import audit as audit_module

    finding = audit_module.recurrence_component(component, rows)
    if finding is None:
        return None
    paths = sorted({finding.path, *(finding.paths or [])})
    return _entry(
        vault_root, finding, review_state_module.refs_for_paths(vault_root, paths)
    )


def _recurrence_index(payload: Any) -> dict[str, Any]:
    """The persisted recurrence index, or an empty one. Maintained, never authoritative."""
    rows = (payload or {}).get("recurrence")
    return rows if isinstance(rows, dict) else {}


@canonical_read
def _apply_recurrence_delta(
    vault_root: Path,
    current: dict[str, Any],
    categories: dict[str, Any],
    manifest: Any,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
    today: dt.date,
    affected_paths: set[str] | None,
) -> dict[str, Any] | None:
    """Fold the written row's group membership into the projection.

    Re-evaluates exactly the groups the row belonged to before and after the
    write, from the persisted index: it never re-reads the collection. A missing
    index row or a manifest hash the index predates leaves the whole family
    untouched -- stale until reconcile, the same answer the claims census gives.
    """
    from . import audit as audit_module
    from . import recurrence as recurrence_module

    index = {
        name: (dict(row) if isinstance(row, Mapping) else row)
        for name, row in _recurrence_index(current).items()
    }
    index_row = index.get(str(manifest.path))
    if (
        not isinstance(index_row, dict)
        or index_row.get("manifest_stable_hash") != str(manifest.manifest_stable_hash)
    ):
        return None
    binding = recurrence_module.parse_binding(manifest)
    if not isinstance(binding, recurrence_module.Binding):
        return None
    rows = [
        dict(row)
        for row in index_row.get("rows") or []
        if isinstance(row, Mapping)
        and not (
            str(row.get("path") or "") == str(path) and str(row.get("key") or "") == str(key)
        )
    ]
    old = next(
        (
            row
            for row in index_row.get("rows") or []
            if isinstance(row, Mapping)
            and str(row.get("path") or "") == str(path)
            and str(row.get("key") or "") == str(key)
        ),
        None,
    )
    # The write path borrows the resident resolver and never builds one (the
    # projection's no-read rule). A link value only a resolver can decide is
    # therefore undecidable here: leave the family untouched -- stale until
    # reconcile -- rather than count the row unlinked.
    link_values = [str(value) for value in binding.link.values(values)]
    if link_values and any(
        audit_module._link_needs_resolver(vault_root, value) for value in link_values
    ):
        from . import find as find_module

        if find_module.borrow_query_resolver(vault_root, schedule_rebuild=False) is None:
            return None
    resolve = audit_module._linked_page_reader(vault_root)
    new_facts = recurrence_module.row_facts(
        binding, path=str(path), key=str(key), values=values, resolve=resolve
    )
    rows.append(new_facts.to_dict())
    index_row["rows"] = rows
    index_row.pop("unlinked", None)
    old_groups = set(str(group) for group in (old or {}).get("groups") or ())
    group_info = dict(index_row.get("groups") or {})
    for group in sorted(set(new_facts.groups) - old_groups):
        if group not in group_info:
            frontmatter = audit_module._page_frontmatter(vault_root, group)
            group_info[group] = {
                "title": str((frontmatter or {}).get("title") or "") or Path(group).stem,
                "ref": audit_module._page_ref(frontmatter),
            }
    referenced = {
        str(group)
        for row in rows
        if isinstance(row, Mapping)
        for group in (row.get("groups") or ())
    }
    index_row["groups"] = {
        group: info for group, info in group_info.items() if group in referenced
    }
    pages = dict(categories.get(_RECURRENCE_FAMILY) or {})
    for group in sorted(old_groups | set(new_facts.groups)):
        members = [row for row in rows if group in (row.get("groups") or ())]
        info = group_info.get(group) or {}
        component = recurrence_module.component_for(
            manifest,
            binding,
            group,
            group_title=str(info.get("title") or "") or Path(group).stem,
            group_ref=info.get("ref"),
        )
        entry = _compose_recurrence_entry(Path(vault_root), component, members)
        _put_outcome_entry(pages, group, group, str(manifest.path), entry, today)
        if affected_paths is not None:
            affected_paths.add(group)
    categories[_RECURRENCE_FAMILY] = pages
    return index


def _unfiltered_snapshot(vault_root: Path, manifest: Any) -> Any | None:
    """An adapter snapshot with NO release filter, for the write path only.

    Deliberate, and the reason it is safe: the projection is server-internal
    truth, and disclosure is decided once at serve, where `_survivors_only`
    drops what the reading audience may not see. Filtering here as well cost a
    policy decision per item file -- 55% of a 33 s write -- to reach an answer
    the serve boundary reaches anyway, and it made the stored projection depend
    on whoever happened to write last. The audit pass keeps its filter: that one
    IS a read surface.
    """
    from . import record_formats
    from . import structured_collections as collections_module

    try:
        writer = selected_writer(vault_root, manifest)
        if writer is not None:
            return writer._projection_snapshot(manifest)
        return record_formats.load_adapter(vault_root, manifest).read()
    except (collections_module.CollectionError, OSError, ValueError):
        return None


def _load_manifest(vault_root: Path, path: str) -> Any | None:
    from . import structured_collections as collections_module

    try:
        return collections_module.load_manifest(vault_root, Path(vault_root) / path)
    except Exception:  # noqa: BLE001 -- a binding whose end vanished heals at reconcile
        return None


def _load_projection_manifest(vault_root: Path, path: str) -> Any | None:
    writer = selected_writer(vault_root, path)
    if writer is None:
        return _load_manifest(vault_root, path)
    try:
        return writer._projection_manifest(path)
    except Exception:  # noqa: BLE001 -- stale internal bindings heal at reconcile
        return None


def _save_unless_unchanged(
    vault_root: Path, current: Mapping[str, Any], updated: dict[str, Any]
) -> None:
    """Save `updated` unless only its emission copy differs from `current`.

    A governed write that leaves every page-local category as it was still
    ticks the emission ledger, and the projection carries a copy of that tick.
    Rewriting and fsyncing ~20 MB to refresh a copy the sidecar already holds
    is the cost this skips. `updated` shares its untouched per-page entries
    with `current`, so the comparison costs one identity check per page and a
    deep compare only of the entries the delta replaced.
    """
    if _without_bookkeeping(updated) == _without_bookkeeping(current):
        call_spans.measure(call_spans.PROJECTION_UNCHANGED)
        return
    save(vault_root, updated)


def _without_bookkeeping(payload: Mapping[str, Any]) -> dict[str, Any]:
    # Every key but the ledger copy is state, so a key added later persists by default.
    return {key: value for key, value in payload.items() if key != _BOOKKEEPING_KEY}


def _persist_delta(
    vault_root: Path,
    current: dict[str, Any],
    categories: dict[str, Any],
    today: dt.date,
    *,
    bindings: dict[str, list[dict[str, Any]]] | None = None,
    claims: dict[str, Any] | None = None,
    recurrence: dict[str, Any] | None = None,
    count_write: bool = True,
    observation_point: list[str | int] | None = None,
    observation_no_match: dict | None = None,
    observation_moves: dict | None = None,
) -> dict[str, Any]:
    updated = {
        "version": SCHEMA_VERSION,
        "computed_on": today.isoformat(),
        "categories": categories,
        # Bumped once per governed write, including one into a collection nobody
        # bound. Observation maintenance shares the page-write carrier's tick, so
        # its preceding family delta explicitly leaves this counter unchanged.
        "emission": _bump_ledger(vault_root, current, writes=1 if count_write else 0),
        **(
            {"bindings": bindings}
            if bindings is not None
            else (
                {"bindings": current["bindings"]}
                if isinstance(current.get("bindings"), dict)
                else {}
            )
        ),
        "claims": claims if claims is not None else current.get("claims") or {},
        "recurrence": recurrence if recurrence is not None else current.get("recurrence") or {},
        "role_state": current.get("role_state"),
        **_carried_projection_cursors(current),
    }
    if observation_point is not None:
        updated[_OBSERVATION_AUDIT_POINT] = observation_point
    if observation_no_match is not None:
        updated[_OBSERVATION_NO_MATCH] = observation_no_match
    if observation_moves is not None:
        updated[_OBSERVATION_MOVES] = observation_moves
    _save_unless_unchanged(vault_root, current, updated)
    return updated


def _carried_projection_cursors(current: Mapping[str, Any]) -> dict[str, Any]:
    """Other deltas preserve the observation audit and backfill progress."""
    cursors = current.get("backfill_cursors")
    return {
        **({"backfill_cursors": dict(cursors)} if isinstance(cursors, dict) else {}),
        **{key: current[key] for key in _OBSERVATION_RECOVERY_KEYS if key in current},
    }


def _prune_missing_joined(
    vault_root: Path, pages: dict[str, Any], today: dt.date,
    affected_paths: set[str] | None = None,
) -> None:
    """Drop joined records whose file is gone, and any entry that empties.

    The mirror of the `_page_exists` check the serve loop already runs on an
    entry's own page, applied to the pages the finding is ABOUT. A record deleted
    out of band leaves an entry claiming events that no longer exist, and the
    bounded delta cannot see that deletion from the write it was handed -- but a
    `stat` per stored pair can, and the cost is bounded by the projection, not
    by the vault. `reconcile` still owns the general out-of-band heal; this is
    the one case a counter must not get wrong, because it inflates a count.
    """
    for item_path in list(pages):
        rows = _unbucket(pages.get(item_path))
        rebuilt: list[dict[str, Any]] = []
        changed = False
        for row in rows:
            stored = _stored_joined(row)
            if not stored:
                rebuilt.append(row)
                continue
            survivors = [pair for pair in stored if _page_exists(vault_root, pair[0]) is not False]
            if len(survivors) == len(stored):
                rebuilt.append(row)
                continue
            changed = True
            if not survivors:
                continue
            replacement = _compose_outcome_entry(
                vault_root, row.get("component") or {}, sorted(survivors)
            )
            if replacement is not None:
                rebuilt.append(replacement)
        if not changed:
            continue
        if affected_paths is not None:
            affected_paths.add(item_path)
        if rebuilt:
            pages[item_path] = _bucket(rebuilt, today)
        else:
            pages.pop(item_path, None)


@canonical_read
def apply_record_write_delta(
    vault_root: Path,
    manifest: Any,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
    previous: Mapping[str, Any] | None = None,
    today: dt.date | None = None,
    affected_paths: set[str] | None = None,
) -> dict[str, Any] | None:
    """Fold ONE committed record into the projection. Never reads Records.

    The written record is the caller's own committed write, so its join value is
    already in hand; what the delta does not know is which open plan items that
    value lands on. It therefore reads exactly one thing -- the bound Planning
    snapshot -- and edits only the entries for the items whose join key matches
    the record's new value, or (on an update) its previous one.

    What it deliberately does NOT do: discover collections, re-read the Records
    collection to recount, or ask the release plane about anything. Those three
    were 33 s of a 100-item append between them, and none of them is needed to
    know what one record just did.
    """
    from . import audit as audit_module

    today = today or dt.date.today()
    with _LOCK:
        current = _load_shared(vault_root)
        if current is None:
            return None
        claims = dict(current.get("claims") or {})
        claim_row = claims.get(str(manifest.path))
        if (
            not isinstance(claim_row, Mapping)
            or claim_row.get("manifest_stable_hash")
            != str(manifest.manifest_stable_hash)
        ):
            claim_row = _claim_projection_row(manifest, None)
        else:
            claim_row = dict(claim_row)
            claim_row["manifest_hash"] = str(manifest.manifest_version.hash)
        items = [
            dict(item)
            for item in claim_row.get("items") or []
            if isinstance(item, Mapping)
            and not (
                str(item.get("path") or "") == str(path)
                and str(item.get("key") or "") == str(key)
            )
        ]
        items.append(
            {
                "path": str(path),
                "key": str(key),
                "values": _claim_values(manifest, values),
            }
        )
        claim_row["items"] = items
        claims[str(manifest.path)] = claim_row
        categories = dict(current.get("categories") or {})
        observation_moves = None
        if _observations_at_write_time():
            for family in (_OBSERVATION_FAMILY, _UNROUTED_OBSERVATIONS):
                if family in categories:
                    observation_pages = dict(categories[family])
                    _settle_observations_for_record(
                        observation_pages, manifest, path, key, values, today, affected_paths
                    )
                    categories[family] = observation_pages
            if pending_moves := current.get(_OBSERVATION_MOVES):
                observation_moves = dict(pending_moves)
                targets = _observation_move_targets(Path(vault_root), observation_moves, manifest, values)
                _settle_observations_for_record(
                    observation_moves, manifest, path, key, values, today, move_targets=targets,
                )
            _settle_pending_observations(Path(vault_root), manifest, path, key, values, today)
        recurrence = None
        if _recurrence_at_write_time():
            recurrence = _apply_recurrence_delta(
                Path(vault_root),
                current,
                categories,
                manifest,
                path=path,
                key=key,
                values=values,
                today=today,
                affected_paths=affected_paths,
            )
        if not _settles_at_write_time():
            return _persist_delta(
                Path(vault_root),
                current,
                categories,
                today,
                claims=claims,
                recurrence=recurrence,
                observation_moves=observation_moves,
            )
        index = _bindings_index(current)
        # A summary collection declares no planning join (its manifest refuses
        # one), so an index row naming it is stale until the next full pass.
        summary = getattr(manifest, "view_mode", "items") == "summary"
        rows = [
            row
            for row in index.get(str(manifest.path), [])
            if isinstance(row, dict) and row.get("records") == str(manifest.path) and not summary
        ]
        registered = None
        if not rows and not summary:
            # Not in the index: either nothing is bound (the common case, and it
            # costs one attribute read of the manifest already in hand) or this
            # collection was bound since the last full pass. Resolving it here
            # and registering it is what lets the PLAN side stay walk-free too.
            declared = audit_module.declared_bindings(Path(vault_root), manifest)
            rows = [{"records": str(manifest.path), **row} for row in declared]
            if rows:
                registered = {key_: list(value) for key_, value in index.items()}
                for row in rows:
                    for slot in (row["records"], row["planning"]):
                        bucket = registered.setdefault(slot, [])
                        if row not in bucket:
                            bucket.append(row)
        pages = dict(categories.get(_OUTCOME_FAMILY) or {})
        for row in rows:
            planning = _load_projection_manifest(Path(vault_root), str(row.get("planning") or ""))
            if planning is None:
                continue
            join = dict(row.get("join") or {})
            record_fields = list(join)
            plan_fields = [join[name] for name in record_fields]
            new_key = audit_module.join_key(record_fields, values)
            old_key = (
                audit_module.join_key(record_fields, previous) if previous is not None else None
            )
            if new_key is None and old_key is None:
                continue
            snapshot = _unfiltered_snapshot(Path(vault_root), planning)
            if snapshot is None:
                continue
            # Classified like the unfiltered snapshot: server-side, never by the writer's access.
            planning_values = PlanningValues(Path(vault_root), server_side=True)
            for item in snapshot.records:
                if not audit_module.open_plan_item(item.values, planning_values):
                    continue
                item_key = audit_module.join_key(plan_fields, item.values)
                if item_key is None:
                    continue
                if item_key != new_key and item_key != old_key:
                    continue
                component = audit_module.outcome_component(manifest, planning, join, item)
                # Keyed by the WRITTEN Records collection: this write can only
                # speak for its own binding, and another collection bound to the
                # same item owns an entry of its own.
                records_path = str(manifest.path)
                existing = _find_outcome_entry(
                    pages, item.source.path, item.identity.key, records_path
                )
                joined = set(_stored_joined(existing))
                if item_key == new_key:
                    joined.add((str(path), str(key)))
                else:
                    joined.discard((str(path), str(key)))
                _put_outcome_entry(
                    pages,
                    item.source.path,
                    item.identity.key,
                    records_path,
                    _compose_outcome_entry(Path(vault_root), component, sorted(joined)),
                    today,
                )
                if affected_paths is not None:
                    affected_paths.add(item.source.path)
        _prune_missing_joined(Path(vault_root), pages, today, affected_paths)
        categories[_OUTCOME_FAMILY] = pages
        return _persist_delta(
            Path(vault_root),
            current,
            categories,
            today,
            bindings=registered,
            claims=claims,
            recurrence=recurrence,
            observation_moves=observation_moves,
        )


@canonical_read
def apply_plan_write_delta(
    vault_root: Path,
    manifest: Any,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
    previous: Mapping[str, Any] | None = None,
    today: dt.date | None = None,
    affected_paths: set[str] | None = None,
) -> dict[str, Any] | None:
    """Fold ONE committed plan write into the projection. Usually reads nothing.

    Three cases, and only the third costs a read:

    * the item left the open state -- its entry goes, and nothing else can have
      changed, because a closed item is not a finding whatever joins to it;
    * the item is still open and no join-side value moved -- the joined records
      it already had are still the joined records it has, so the entry is
      recomposed in place from the stored pairs with the item's current title
      and status (a status change moves the finding's own text, and a stale one
      would serve a fingerprint no fresh pass would produce);
    * the item is new, or a join-side value moved -- only then is the bound
      Records snapshot read, and only to rebuild THIS item's entry.
    """
    from . import audit as audit_module

    today = today or dt.date.today()
    with _LOCK:
        current = _load_shared(vault_root)
        if current is None:
            return None
        if not _settles_at_write_time():
            return _persist_delta(
                Path(vault_root), current, dict(current.get("categories") or {}), today
            )
        rows = [
            row
            for row in _bindings_index(current).get(str(manifest.path), [])
            if isinstance(row, dict) and row.get("planning") == str(manifest.path)
        ]
        categories = dict(current.get("categories") or {})
        pages = dict(categories.get(_OUTCOME_FAMILY) or {})
        if not rows:
            return _persist_delta(Path(vault_root), current, categories, today)
        if not audit_module.open_plan_item(
            values, PlanningValues(Path(vault_root), server_side=True)
        ):
            # Item-wide, and the only case that is: a closed item is not a
            # finding under ANY binding.
            _drop_item_entries(pages, str(path), str(key), today)
            _prune_missing_joined(Path(vault_root), pages, today, affected_paths)
            categories[_OUTCOME_FAMILY] = pages
            return _persist_delta(Path(vault_root), current, categories, today)
        plan_fields = {str(name) for row in rows for name in dict(row.get("join") or {}).values()}
        moved = previous is None or any(
            audit_module.join_key([name], previous) != audit_module.join_key([name], values)
            for name in sorted(plan_fields)
        )
        if not moved:
            # Each binding's stored entry keeps its OWN joined records; only the
            # item's title and status could have moved, and they move in all of
            # them.
            for existing in _item_entries(pages, str(path), str(key)):
                component = {
                    **(existing.get("component") or {}),
                    "item_path": str(path),
                    "item_key": str(key),
                    "item_title": str(values.get("title") or key),
                    "item_status": str(values.get("status") or "open"),
                }
                _put_outcome_entry(
                    pages,
                    str(path),
                    str(key),
                    _entry_records(existing),
                    _compose_outcome_entry(
                        Path(vault_root), component, sorted(_stored_joined(existing))
                    ),
                    today,
                )
            _prune_missing_joined(Path(vault_root), pages, today, affected_paths)
            categories[_OUTCOME_FAMILY] = pages
            return _persist_delta(Path(vault_root), current, categories, today)
        planning = _load_projection_manifest(Path(vault_root), str(manifest.path)) or manifest
        item = _SyntheticItem(str(path), str(key), dict(values))
        for row in rows:
            # One binding at a time, and each one writes only its own entry --
            # including writing None, which is how a join move that leaves ONE
            # source behind retracts that source's finding without touching the
            # other's.
            records_path = str(row.get("records") or "")
            records = _load_projection_manifest(Path(vault_root), records_path)
            if records is None or records.view_mode == "summary":
                # A stale binding to a summary collection, which declares no join:
                # never load all of its rows to look for partners.
                continue
            join = dict(row.get("join") or {})
            record_fields = list(join)
            plan_side = [join[name] for name in record_fields]
            wanted = audit_module.join_key(plan_side, values)
            snapshot = (
                _unfiltered_snapshot(Path(vault_root), records) if wanted is not None else None
            )
            matched = (
                [
                    record
                    for record in snapshot.records
                    if audit_module.join_key(record_fields, record.values) == wanted
                ]
                if snapshot is not None
                else []
            )
            joined = {(record.source.path, record.identity.key) for record in matched}
            entry = (
                _compose_outcome_entry(
                    Path(vault_root),
                    audit_module.outcome_component(records, planning, join, item),
                    sorted(joined),
                )
                if joined
                else None
            )
            _put_outcome_entry(pages, str(path), str(key), records_path, entry, today)
        _prune_missing_joined(Path(vault_root), pages, today, affected_paths)
        categories[_OUTCOME_FAMILY] = pages
        return _persist_delta(Path(vault_root), current, categories, today)


@dataclass(frozen=True)
class _SyntheticIdentity:
    key: str


@dataclass(frozen=True)
class _SyntheticSource:
    path: str


class _SyntheticItem:
    """The written item in the shape `outcome_component` reads, without a re-read.

    The caller just committed these bytes, so re-loading the collection to hand
    the composer an adapter record would be reading back its own write.
    """

    def __init__(self, path: str, key: str, values: dict[str, Any]) -> None:
        self.source = _SyntheticSource(path)
        self.identity = _SyntheticIdentity(key)
        self.values = values


def block_for_structured_write(
    vault_root: Path,
    manifest: Any,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
    previous: Mapping[str, Any] | None = None,
    today: dt.date | None = None,
) -> dict[str, Any] | None:
    """The block a structured mutation response may carry, or None.

    Produces only. Emission is decided at the mutation terminal, exactly as it is
    for a page write: the producer cannot know whether the response will actually
    carry the block, and recording delivery here would burn the session's one
    emission on a response that never showed it.
    """
    # Check before opening the authorization snapshot. On a miss, wait for
    # any cold publication that may have checked its revision before the commit.
    if not state_path(vault_root).exists():
        with _LOCK:
            if not state_path(vault_root).exists():
                return None
    profile = str(getattr(manifest, "semantic_profile", "") or "")
    delta = apply_plan_write_delta if profile == "planning" else apply_record_write_delta
    affected_paths = {path}
    payload = delta(
        vault_root,
        manifest,
        path=path,
        key=key,
        values=values,
        previous=previous,
        today=today,
        affected_paths=affected_paths,
    )
    if payload is None:
        return None
    for affected_path in affected_paths:
        _track_batch_path(vault_root, affected_path)
    from .governance import egress as egress_module

    with egress_module.disclosure_boundary(Path(vault_root), "due_state_advisory"):
        return _affected_block(vault_root, frozenset(affected_paths), today=today, payload=payload)


def _recurrence_binding_for_write(
    vault_root: Path, manifest: Any, payload: Any
) -> tuple[Any, dict[str, Any]] | None:
    """The manifest's valid binding and its index row, when the projection can speak for it."""
    from . import recurrence as recurrence_module

    index_row = _recurrence_index(payload).get(str(manifest.path))
    if (
        not isinstance(index_row, Mapping)
        or index_row.get("manifest_stable_hash") != str(manifest.manifest_stable_hash)
    ):
        return None
    binding = recurrence_module.parse_binding(manifest)
    if not isinstance(binding, recurrence_module.Binding):
        return None
    return binding, dict(index_row)


def recurrence_advisory(
    vault_root: Path,
    manifest: Any,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
) -> dict[str, Any] | None:
    """At most one recurrence advisory for a just-committed structured write.

    Runs after the write's delta, so the projection already holds the row's new
    facts; this reads the index and the category entries, never the collection.
    Two cases (design D6): the row is an open row in a group that has a finding,
    or it links no group page and the advisory names the largest open groups.
    """
    from . import recurrence as recurrence_module
    from . import structured_collections as collections_module

    payload = _load_shared(vault_root)
    if payload is None:
        return None
    found = _recurrence_binding_for_write(vault_root, manifest, payload)
    if found is None:
        return None
    binding, index_row = found
    try:
        review_payload = review_state_module.ReviewStateStore(vault_root).load()
    except ValueError:
        return None
    # A quiet or off family leaves the write advisories, the same disposition
    # the due-state carrier's served rows answer to.
    if _RECURRENCE_FAMILY in _excluded_families(review_payload):
        return None
    rows = [
        recurrence_module.RowFacts.from_dict(row)
        for row in index_row.get("rows") or ()
        if isinstance(row, Mapping)
    ]
    mine = next(
        (row for row in rows if row.path == str(path) and row.key == str(key)), None
    )
    if mine is None:
        return None
    # The advisory may speak only for state this write's delta applied. When
    # the delta skipped (a stale index, an invalid binding, a title or stem
    # link no resident resolver could decide), the index row holds PRE-write
    # facts, and repeating them would name the row's old group. Verify the
    # stored facts against the values this write committed; a mismatch means
    # the delta did not apply and there is no advisory.
    from . import audit as audit_module
    from . import find as find_module

    # A link only a resolver can decide is also undecidable for this check:
    # the borrowing reader resolves it to nothing, an empty expected set would
    # match the stale index row, and the no-group advisory would claim the row
    # links no page -- which is false. Same rule as the delta's own.
    link_values = [str(value) for value in binding.link.values(values)]
    if (
        any(
            audit_module._link_needs_resolver(vault_root, value)  # noqa: SLF001
            for value in link_values
        )
        and find_module.borrow_query_resolver(vault_root, schedule_rebuild=False) is None
    ):
        return None
    resolve = audit_module._linked_page_reader(vault_root)  # noqa: SLF001
    expected = recurrence_module.row_facts(
        binding, path=str(path), key=str(key), values=values, resolve=resolve
    )
    if (
        mine.occurred != expected.occurred
        or mine.outcome != expected.outcome
        or tuple(mine.groups) != tuple(expected.groups)
    ):
        return None
    group_info = index_row.get("groups") or {}
    pages = dict(
        (payload.get("categories") or {}).get(_RECURRENCE_FAMILY) or {}
    )
    from .governance import egress as egress_module

    # Every page the advisory names is the writer's own view: a group page this
    # principal may not read is neither named nor ranked, and a joined group it
    # cannot read produces no advisory at all. The release filter the write
    # carrier's served rows already answer to.
    keep = egress_module.release_walk_filter(Path(vault_root)) or (lambda _path: True)
    if mine.groups:
        joined = next(
            (
                group
                for group in mine.groups
                if any(
                    _entry_records(entry) == str(manifest.path)
                    for entry in _unbucket(pages.get(group))
                )
            ),
            None,
        )
        if joined is not None and not keep(joined):
            return None
        if joined is None:
            return None
        open_set = recurrence_module.open_rows(
            binding, [row for row in rows if joined in row.groups]
        )
        positions = {row.key: index for index, row in enumerate(open_set)}
        if str(key) not in positions:
            return None
        position = positions[str(key)] + 1
        previous = open_set[position - 2] if position > 1 else None
        info = group_info.get(joined) or {}
        title = str(info.get("title") or "") or Path(joined).stem
        previous_ref = (
            collections_module.record_ref(str(manifest.collection_id), previous.key)
            if previous is not None
            else None
        )
        detail = f"This is open row {position} in {title!r}"
        detail += (
            f"; the previous open row is {previous_ref}." if previous_ref else "."
        )
        return {
            "kind": "joined_group",
            "detail": detail,
            "group": info.get("ref") or joined,
            "group_path": joined,
            "group_title": title,
            "position": position,
            "previous": previous_ref,
        }
    target = ", ".join(
        f"{name}: {', '.join(str(item) for item in values_)}"
        for name, values_ in sorted(binding.target_declared.items())
    )
    # The one group order: open count, latest open date, then path.
    ranked = []
    for group in sorted(group_info):
        if not keep(group):
            continue
        open_set = recurrence_module.open_rows(
            binding, [row for row in rows if group in row.groups]
        )
        if not open_set:
            continue
        ranked.append(
            {
                "open_count": len(open_set),
                "last_open": open_set[-1].occurred,
                "path": group,
            }
        )
    largest = [row["path"] for row in sorted(ranked, key=recurrence_module.group_order)][:3]
    names = [
        str((group_info.get(group) or {}).get("title") or "") or Path(group).stem
        for group in largest
    ]
    collection_title = str(getattr(manifest, "title", "") or manifest.path)
    detail = f"This row links no page matching {target}; "
    if names:
        detail += (
            f"the largest open groups in {collection_title!r} are "
            + ", ".join(repr(name) for name in names)
            + "."
        )
    else:
        detail += f"{collection_title!r} has no open groups."
    return {
        "kind": "no_group",
        "detail": detail,
        "target": dict(binding.target_declared),
        "largest_groups": [
            {"path": group, "ref": (group_info.get(group) or {}).get("ref"), "title": name}
            for group, name in zip(largest, names, strict=True)
        ],
    }


def recurrence_view(
    vault_root: Path, sees: Any = None
) -> list[dict[str, Any]]:
    """Every recurrence group's served summary, for the recall packet.

    Reads the projection only. `sees(path)` filters rows and group pages under
    the caller's disclosure exactly as `_survivors_only` does: a withheld row
    contributes nothing, and a recomposed group below its threshold is absent.
    """
    from . import audit as audit_module

    keep = sees or (lambda _path: True)
    payload = _load_shared(vault_root)
    if payload is None:
        return []
    out: list[dict[str, Any]] = []
    groups = (payload.get("categories") or {}).get(_RECURRENCE_FAMILY) or {}
    # One lookup per collection per call: a vault with many groups pays them once.
    writers: dict[str, Any] = {}
    manifests: dict[str, Any] = {}
    for group_path in sorted(groups):
        if not keep(group_path):
            continue
        for entry in _unbucket(groups[group_path]):
            component = entry.get("component")
            if not isinstance(component, Mapping) or component.get("family") != _RECURRENCE_FAMILY:
                continue
            collection_id = str(component.get("records_collection_id") or "")
            if collection_id not in writers:
                writers[collection_id] = selected_writer(Path(vault_root), collection_id)
            writer = writers[collection_id]
            survivors = [
                row
                for row in component.get("rows") or ()
                if isinstance(row, Mapping)
                and type(row.get("path")) is str
                and (
                    writer._allows_item(collection_id, str(row.get("key") or ""))
                    if writer is not None and collection_id
                    else keep(str(row["path"]))
                )
            ]
            finding = audit_module.recurrence_component(component, survivors)
            if finding is None:
                continue
            meta = finding.meta or {}
            match_project: tuple[str, ...] = ()
            collection = str(component.get("records_collection") or "")
            if collection not in manifests:
                manifests[collection] = _load_projection_manifest(
                    Path(vault_root), collection
                ) or _load_manifest(Path(vault_root), collection)
            manifest = manifests[collection]
            if manifest is not None:
                match_project = tuple(
                    str(value)
                    for value in (manifest.claim_match or {}).get("project") or ()
                )
            open_rows = list(meta.get("latest_open_rows") or meta.get("open_rows") or ())
            out.append(
                {
                    "path": group_path,
                    "ref": str(meta.get("group") or "") or group_path,
                    "title": str(meta.get("group_title") or ""),
                    "open_count": int(meta.get("open_count") or 0),
                    "first_open": meta.get("first_open"),
                    "last_open": meta.get("last_open"),
                    "latest_rows": open_rows[-2:],
                    "latest_settled": meta.get("latest_settled"),
                    **({"regressed": True} if meta.get("regressed") else {}),
                    "collection": collection,
                    "match_project": match_project,
                }
            )
    return out


# --------------------------------------------------------------------------
# the emission ledger
# --------------------------------------------------------------------------


def _emission_section(payload: dict[str, Any] | None) -> dict[str, Any]:
    section = (payload or {}).get("emission")
    if not isinstance(section, dict):
        return {"writes": 0, "emissions": 0, "last_digest": None, "due_total": 0}
    return {
        "writes": int(section.get("writes") or 0),
        "emissions": int(section.get("emissions") or 0),
        "last_digest": section.get("last_digest"),
        # The size of the last block a caller was actually HANDED — written by
        # `_record_emission` and by nothing else. Without a denominator
        # "0 emissions for 12 writes" is unreadable: it is the behaviour the
        # governance is supposed to produce AND the behaviour of a vault that
        # owed nothing, and a metric that cannot tell those apart cannot be
        # used to claim either one. A vault that delivered nothing therefore
        # reports 0 here, which is the honest answer and the one that makes a
        # counter assertion report `unsupported` rather than pass vacuously.
        "due_total": int(section.get("due_total") or 0),
    }


def _emission_delta(
    payload: dict[str, Any] | None,
    *,
    writes: int = 0,
    emissions: int = 0,
    last_digest: str | None = None,
    due_total: int | None = None,
) -> dict[str, Any]:
    section = _emission_section(payload)
    section["writes"] += writes
    section["emissions"] += emissions
    if last_digest is not None:
        section["last_digest"] = last_digest
    if due_total is not None:
        section["due_total"] = int(due_total)
    return section


def _record_emission(
    vault_root: Path | None, digest: str, *, due_total: int | None = None
) -> None:
    """Persist that a block was DELIVERED, and how big it was. Best effort.

    Called from `mark_emitted`, which the terminal reaches once per response
    that actually carried a block — so this is one small JSON replace per
    delivered advisory, and never inside a mutation critical section.

    `due_total` rides along rather than getting its own write because it is a
    property OF the delivery: the number of items in the block that was handed
    over. Recording it anywhere else would give the field a second definition.
    """
    if not vault_root:
        return
    try:
        section = _bump_ledger(
            vault_root, None, emissions=1, last_digest=digest, due_total=due_total
        )
        if not emission_path(vault_root).exists():
            # A state dir that refuses the write: keep the in-process copy
            # honest, exactly as the projection itself is kept.
            payload = _UNPERSISTED.get(str(vault_root))
            if payload is not None:
                _remember_unpersisted(vault_root, {**payload, "emission": section})
    except Exception:  # noqa: BLE001 — a ledger write never breaks a response
        log.debug("could not record the due-state emission", exc_info=True)


def emission_ledger(vault_root: Path) -> dict[str, Any]:
    """The persisted `{writes, emissions, last_digest, due_total}` a projector reads.

    `writes` counts governed page or structured projection deltas applied here,
    not every filesystem mutation and not terminal deliveries. A qualifying
    carrier that authors no projected category can therefore add one emission
    while leaving `writes` unchanged.
    """
    return _ledger_section(vault_root)


# --------------------------------------------------------------------------
# batch scope
# --------------------------------------------------------------------------

#: The vaults this request's open batch scopes cover, innermost last. A stack
#: rather than a flag because a batch leaf can call another one, and the inner
#: exit must not un-silence the outer batch. Bound to the context the scope was
#: entered in: a user write that runs beside a batch on another thread is its
#: own invocation and keeps its own advisories.
_IN_BATCH: ContextVar[tuple[str, ...]] = ContextVar("exomem_due_state_in_batch", default=())
# Retained until the post-batch carrier consumes it; each outer scope starts a fresh set.
_BATCH_PATHS: ContextVar[dict[str, set[str]] | None] = ContextVar(
    "exomem_due_state_batch_paths", default=None,
)


# The names this batch's pages newly link with no page behind them, keyed by vault and then by
# name identity (`capture_sweep.undeclared_referents`). Fresh per outermost scope like
# `_BATCH_PATHS`, so a name two pages of one batch link is held once.
_BATCH_REFERENTS: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar(
    "exomem_due_state_batch_referents", default=None,
)


def _track_batch_path(vault_root: Path, path: str) -> None:
    tracked = _BATCH_PATHS.get()
    if tracked is not None:
        tracked.setdefault(str(vault_root), set()).add(path)


def note_batch_referent(vault_root: Path, identity: str, entry: dict[str, Any], *, limit: int) -> None:
    """Hold the first `limit` distinct names a batch's pages link, for the post-batch carrier."""
    held = _BATCH_REFERENTS.get()
    if held is None:
        return
    names = held.setdefault(str(vault_root), {})
    if identity not in names and len(names) < limit:
        names[identity] = entry


def take_batch_referents(vault_root: Path) -> list[dict[str, Any]]:
    """The names a finished batch's pages linked, once; the batch holds none afterwards."""
    held = _BATCH_REFERENTS.get()
    return list(held.pop(str(vault_root), {}).values()) if held is not None else []


@contextmanager
def batch_scope(vault_root: Path | None) -> Iterator[None]:
    """Suppress emission for the duration of one multi-write command.

    A product command that commits twelve governed writes must not deliver
    twelve counters blocks: the user asked for one batch and would receive
    twelve notifications, which is nagging by another name. Inside the scope the
    per-write projection deltas still apply — the counts stay true — and the
    governor simply refuses to emit. The command's terminal runs after the scope
    has exited and decides once, under the unchanged change-only rule.

    Separate invocations are separate batches by definition: N calls that each
    change the counts legitimately emit N changed lines, which is the cadence
    the design asks for.
    """
    if not _IN_BATCH.get():
        _BATCH_PATHS.set({})
        _BATCH_REFERENTS.set({})
    depth = _IN_BATCH.set((*_IN_BATCH.get(), str(vault_root or "")))
    try:
        yield
    finally:
        _IN_BATCH.reset(depth)


def batch_active(vault_root: Path | None) -> bool:
    """Whether this request is inside a batch scope for this vault."""
    return str(vault_root or "") in _IN_BATCH.get()


def in_batch_scope() -> bool:
    """Whether this request is inside a batch scope for any vault.

    The heat projection asks whether a governed commit is part of a bulk
    command; a user's own write beside a maintenance pass on another thread is
    not.
    """
    return bool(_IN_BATCH.get())


# --------------------------------------------------------------------------
# serving — egress before counting
# --------------------------------------------------------------------------


def _resolved_leads(packet: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The released ``(path, ref)`` of each resolved anchor; a project anchor has no page path."""
    if packet.get("abstained"):
        return []
    # A maps packet's turn slice lists what the turn resolved beside its map: a `resolved` match is a resolved anchor.
    slice_block = packet.get("turn_slice")
    slice_items = slice_block.get("items") if isinstance(slice_block, Mapping) else None
    return [
        (str(anchor.get("path") or ""), str(anchor["ref"]))
        for anchor in (*(packet.get("anchors") or ()), *(slice_items or ()))
        if isinstance(anchor, Mapping) and "resolved" in (anchor.get("status"), anchor.get("match"))
        and anchor.get("ref")
    ]


def relevant_material(packet: Mapping[str, Any]) -> dict[str, str]:
    """Exact released current page paths and their already served parent identities."""
    from . import context_refs, retained_inputs
    from .governance import egress

    leads = _resolved_leads(packet)
    if not leads:
        return {}
    material = {path: ref for path, ref in leads if path}
    for unit in packet.get("units") or ():
        if not isinstance(unit, Mapping) or unit.get("history") is True:
            continue
        provenance = unit.get("provenance") or {}
        if not isinstance(provenance, Mapping) or not provenance.get("path"):
            continue
        path = str(provenance["path"])
        reference = str(unit.get("ref") or "")
        try:
            parent, _ = retained_inputs.parse_reference(reference)
        except retained_inputs.RetainedInputError:
            parsed, explicit = egress._unwrap_reference(reference)
            if parsed != path:
                continue
            parent = context_refs.vault_ref(path) if explicit else reference
        material.setdefault(path, parent)
    for state in packet.get("current_state") or ():
        if isinstance(state, Mapping) and state.get("path") and state.get("statement"):
            # A current-state source releases its path, not its own canonical ref.
            path = str(state["path"])
            material.setdefault(path, path)
    return material


def _lead_neighbourhoods(vault_root: Path, leads: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Each page a resolved anchor's index row is typed-linked to, mapped to that anchor's ref.

    Due work sits on member pages (evidence, notes, sources), not on the anchor
    page itself, so the association reads the anchor's own index neighbourhood.
    The rows are the activation index's cached rows; a missing index adds nothing.
    """
    from . import working_set_index

    index = working_set_index.WorkingSetIndex(vault_root)
    try:
        rows = index.anchors()
    finally:
        index.close()
    by_ref = {row.ref: row for row in rows if row.ref}
    by_path = {row.path: row for row in rows if row.path}
    associated: dict[str, str] = {}
    for path, ref in leads:
        row = by_ref.get(ref) or by_path.get(path)
        if row is None:
            continue
        for neighbour in sorted(row.neighbourhood):
            associated.setdefault(neighbour, ref)
    return associated


def for_activation(
    vault_root: Path, packet: dict[str, Any], *, purpose: str | None = None,
) -> None:
    """Associate one existing due finding with current material, without recovery.

    The finding may sit on released material or on a page a resolved anchor links;
    the candidate names that anchor, and a finding on released material comes first.
    """
    leads = _resolved_leads(packet)
    if not leads:
        return
    from . import request_budget, working_set

    # Optional advice must not start source IO without the activation stage reserve.
    if working_set.budget_exhausted("working_set.relevant_due"):
        return
    budget = request_budget.current()
    direct = relevant_material(packet)
    with call_spans.span("working_set.relevant_due", {}) as fields:
        try:
            linked = _lead_neighbourhoods(vault_root, leads)
            associated = {**linked, **direct}
            fields["paths"] = len(associated)
            rows = served_entries(vault_root, paths=frozenset(associated), recover=False, purpose=purpose)
        except Exception:  # noqa: BLE001 - missing advice never prevents current context
            log.debug("relevant due advice unavailable", exc_info=True)
            return
    # A started read cannot be interrupted; late advice is truncated, never skipped.
    if budget is not None and budget.remaining() <= 0:
        budget.note_truncated("working_set.relevant_due")
        return
    for material in (direct, associated):
        for row in rows:
            anchor = material.get(str(row.get("path") or ""))
            if anchor:
                # review_ids reaches the public tool table; keep this import local.
                from . import review_ids

                packet["relevant_due_refs"] = [{
                    "ref": row["ref"], "fingerprint": row["fingerprint"],
                    "id": review_ids.item_id(row),
                    "category": row["category"], "due_since": row["due_since"], "anchor": anchor,
                }]
                return


def filter_relevant_refs(packet: dict[str, Any]) -> dict[str, Any]:
    """Withdraw advice whose exact released material disappeared at final egress."""
    if "relevant_due_refs" not in packet:
        return packet
    # A candidate names a released anchor or an already served parent.
    material = frozenset(relevant_material(packet).values()) | {ref for _, ref in _resolved_leads(packet)}
    kept = [
        item for item in packet["relevant_due_refs"]
        if isinstance(item, Mapping) and item.get("anchor") in material
    ][:1]
    if kept:
        packet["relevant_due_refs"] = kept
    else:
        packet.pop("relevant_due_refs", None)
    return packet


@canonical_read
def served_entries(
    vault_root: Path,
    *,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
    principal: Any = None,
    purpose: str | None = None,
    paths: frozenset[str] | None = None,
    recover: bool = True,
    payload: dict[str, Any] | None = None,
    include_triaged: bool = False,
    _unverified_observations: list[bool] | None = None,
) -> list[dict[str, Any]]:
    """Every open item this audience may see, most-overdue first.

    What review state has not dismissed or snoozed: every counter, ranking and
    delivery stamp reads this view. `include_triaged` keeps the triaged rows,
    flagged with `TRIAGED`, for the one reader that counts them (`served`).
    """
    rows = _served_rows(
        vault_root, today=today, now=now, principal=principal, purpose=purpose,
        paths=paths, recover=recover, payload=payload, unverified_observations=_unverified_observations,
    )
    return rows if include_triaged else [row for row in rows if not row.get(TRIAGED)]


def _served_rows(
    vault_root: Path,
    *,
    today: dt.date | None = None,
    now: dt.datetime | None = None,
    principal: Any = None,
    purpose: str | None = None,
    paths: frozenset[str] | None = None,
    recover: bool = True,
    payload: dict[str, Any] | None = None,
    unverified_observations: list[bool] | None = None,
) -> list[dict[str, Any]]:
    """Every item this audience may see, triaged ones flagged, most-overdue first -- memoised.

    A row that review state has dismissed or snoozed stays in the result with
    `TRIAGED` set: `served_entries` drops it unless asked, and `outstanding` counts it. The
    other rows are the open items.

    `paths` selects stored page buckets before recomposition and bypasses this
    full-view cache. `recover=False` omits a missing or unreadable projection.
    JSON decoding still reads the whole projection file.

    Rebuilding the rows on every recall was the whole cost of a read on the
    personal vault -- 25 s before PR #1279 and still 0.6 s idle to 4 s under
    host load after it, on every call, when nothing had changed; the cost is
    the recomposition of every collection candidate under the audience's
    filter. So one build is kept per (vault, audience, session, purpose, day)
    and reused while the projection and review inputs are unchanged, the clock
    has not reached the earliest future
    `due_at` the build skipped, and the build is younger than
    `_SERVE_CACHE_TTL_SECONDS`. A build older than that, but younger than
    `_SERVE_CACHE_STALE_SECONDS`, is still served after the same live
    re-checks, and one background rebuild per key replaces it
    (`_schedule_served_refresh`), so a reader that returns within that age does
    not pay the build.

    A request whose key matches no build is answered the same way from the
    newest build of its slot (`_serve_slot`: vault, audience, resolution,
    purpose), a build another conversation or an earlier projection made, and
    the refresh is scheduled for the new key. A new conversation, a write that
    changes the projection, a dismissal and the day rolling over therefore do
    not rebuild inline. The older build's rows are cut to what the current
    projection and review state still hold (`_rows_still_due`), so a finished,
    changed or dismissed item leaves at once; an item the older build never
    saw appears when the refresh lands. The build never crosses audiences.

    What the build reads live, a hit re-checks live, at the cost the profile
    showed to be milliseconds against the build's seconds: the release plane
    is asked again for every verdict the build asked for, and one changed
    answer rebuilds, so a revocation stays immediate; the artifact-role
    findings are served again and compared, so advice whose source changed
    out of band is omitted until reconcile exactly as before; a page deleted
    out of band is dropped from the hit the way the build drops it. A write
    that changes the projection beyond its emission ledger rebuilds once on the
    next read (`_served_content_token`). Review delivery stamps do not affect
    decisions or dispositions, so they do not rebuild the served view.
    A projection that could not be persisted is never cached,
    because a write then updates it in memory with no file to notice.
    """
    from .collection_store import ownership
    from .governance import egress as egress_module
    from .governance import principal as principal_module

    if now is not None:
        if now.tzinfo is None:
            now = now.replace(tzinfo=dt.UTC)
        now = now.astimezone(dt.UTC)
    effective_now = now or dt.datetime.now(dt.UTC)
    today = today or effective_now.date()

    def check_repair() -> None:
        if payload is None:
            return
        release = None

        def permits(path):
            nonlocal release
            if release is None:
                writer = bound_writer(vault_root)
                release = writer._operation.allows_file if writer is not None else (
                    egress_module.release_walk_filter(vault_root, principal=principal, purpose=purpose)
                    or (lambda _path: True)
                )
            return release(path)

        if not _observation_repairs_current(vault_root, payload, authorize_path=permits, paths=paths,
                                            principal=principal) and unverified_observations is not None:
            unverified_observations.append(True)

    if paths is not None or not recover:
        # A partial audience view never populates or reuses the full served cache.
        payload = payload if payload is not None else _load_shared(vault_root)
        check_repair()
        rows, *_ = _served_entries_uncached(
            vault_root, today=today, now=effective_now, principal=principal,
            purpose=purpose, paths=paths, recover=recover, payload=payload,
            include_unrouted=False,
        )
        return _with_unrouted_observations(
            vault_root, rows, payload, today=today, now=effective_now,
            principal=principal, purpose=purpose, paths=paths, unverified_observations=unverified_observations,
        )
    writer = bound_writer(vault_root)
    if writer is not None:
        payload = _load_shared(vault_root)
        check_repair()
        return _served_entries_uncached(
            vault_root, today=today, now=effective_now, principal=principal, purpose=purpose, payload=payload,
            unverified_observations=unverified_observations,
        )[0]
    with call_spans.span("recall.due_state.identity", {}):
        projection_token, payload, review_token = _served_identity(vault_root)
    check_repair()
    if projection_token is None or review_token is None:
        rows, *_ = _served_entries_uncached(
            vault_root, today=today, now=effective_now, principal=principal, purpose=purpose,
            include_unrouted=False,
        )
        return _with_unrouted_observations(
            vault_root, rows, payload if payload is not None else _load_shared(vault_root),
            today=today, now=effective_now,
            principal=principal, purpose=purpose, unverified_observations=unverified_observations,
        )
    # The bound principal, or None for a call no surface bound, exactly as the uncached build
    # above receives it. Resolving an unbound call to the floor principal here made an owner-only
    # family (`owner_only_aggregate`) appear in a first, uncached answer and vanish from the next.
    who = principal if principal is not None else principal_module.current_principal()
    key = (
        str(vault_root),
        getattr(who, "audience_id", None),
        getattr(who, "authorization_session_id", None),
        bool(getattr(who, "resolved", True)),
        purpose,
        today.isoformat(),
        projection_token,
        review_token,
    )
    monotonic = time.monotonic()
    # The suite's inline seam runs a refresh inside the call that scheduled it,
    # so a stale answer there would only hide a write from the read after it.
    reuse_stale = not _sync_due_state_warm()
    with _SERVE_LOCK:
        hit = _SERVE_CACHE.get(key)
        borrowed = hit is None and reuse_stale
        if borrowed:
            hit = _newest_served_build(key)
            borrowed = hit is not None
    age = monotonic - hit["built"] if hit is not None else None
    horizon_passed = (
        hit is not None and hit["horizon"] is not None and effective_now >= hit["horizon"]
    )
    role_state = None
    if (
        hit is not None
        and age < _SERVE_CACHE_STALE_SECONDS
        and (not horizon_passed or reuse_stale)
    ):
        with call_spans.span("recall.due_state.verdicts", {"paths": len(hit["asked"])}):
            try:
                keep = egress_module.release_walk_filter(
                    Path(vault_root), principal=who, purpose=purpose
                )
            except Exception:  # noqa: BLE001
                # The build's rule: a release plane that cannot decide serves
                # nothing -- never a memo built while it could.
                log.debug("release filter unavailable; serving no due state", exc_info=True)
                return []
            if keep is None:

                def keep(_path: str) -> bool:
                    return True

            # Naming the pages lets the store decide every store-owned one in one request, not one per page.
            # Only a page under a collection placement can be store-owned, and routing each other page costs time.
            with published_admission.deciding(path for path in hit["asked"] if ownership.relevant(path)):
                unchanged = all(keep(path) == verdict for path, verdict in hit["asked"].items())
        if unchanged and hit["role_token"] is not None:
            with call_spans.span("recall.due_state.role", {}):
                role_state = _read_role_state(vault_root, keep)
                unchanged = role_state.token == hit["role_token"]
        if unchanged:
            held = hit["rows"]
            if borrowed:
                with call_spans.span("recall.due_state.reuse", {"rows": len(held)}):
                    held = _rows_still_due(vault_root, hit, payload, today=today)
                if held is None:
                    # The build's rule: unreadable review state serves nothing.
                    return []
            with call_spans.span("recall.due_state.exists", {"rows": len(held)}):
                from .vault_store import read

                read.prime_page_metadata(vault_root, (row["path"] for row in held if row.get("path")))
                rows = [
                    dict(row)
                    for row in held
                    if not row.get("path") or _page_exists(vault_root, row["path"])
                ]
            if borrowed or horizon_passed or age >= _SERVE_CACHE_TTL_SECONDS:
                _schedule_served_refresh(
                    vault_root, key, today=today, now=now, principal=who, purpose=purpose
                )
            return _with_unrouted_observations(
                vault_root, rows, payload, today=today, now=effective_now,
                principal=who, purpose=purpose, unverified_observations=unverified_observations,
            )
    rows, _stored = _build_served(
        vault_root, key, today=today, now=effective_now, principal=who,
        purpose=purpose, payload=payload, built=monotonic, role_state=role_state,
    )
    return _with_unrouted_observations(
        vault_root, rows, payload, today=today, now=effective_now, principal=who, purpose=purpose,
        unverified_observations=unverified_observations,
    )


def _with_unrouted_observations(
    vault_root: Path,
    rows: list[dict[str, Any]],
    payload: dict[str, Any] | None,
    *,
    today: dt.date,
    now: dt.datetime,
    principal: Any,
    purpose: str | None,
    paths: frozenset[str] | None = None,
    unverified_observations: list[bool] | None = None,
) -> list[dict[str, Any]]:
    # The memo holds routed entries. These have to prove current source bytes and route anew.
    unrouted = ((payload or {}).get("categories") or {}).get(_UNROUTED_OBSERVATIONS) or {}
    if paths is not None:
        unrouted = {path: unrouted[path] for path in paths if path in unrouted}
    if not unrouted:
        return rows
    from . import request_budget
    from .cli_ops import OpError
    from .collection_store import runtime
    from .collection_store.connection import CollectionStoreError
    from .governance.egress import release_walk_filter
    from .governance.principal import current_principal, declared_purpose_scope

    pending = {
        "categories": {_UNROUTED_OBSERVATIONS: unrouted},
        "claims": (payload or {}).get("claims"),
    }

    def resolve():
        writer = bound_writer(vault_root)
        unverified: list[bool] = []
        with writer.read_snapshot() if writer is not None else nullcontext():
            entries = _served_entries_uncached(
                vault_root, today=today, now=now, principal=principal, purpose=purpose,
                payload=pending, recover=False, unverified_observations=unverified,
            )[0]
        return entries, bool(unverified)

    caller = current_principal()
    if caller is not None and (principal is None or principal == caller):
        allowance = request_budget.ReadCheckpoint(
            request_budget.current() or request_budget.RequestBudget(
                seconds=request_budget.ACTIVATION_DOOR_BUDGET_SECONDS,
            ),
            bound_store_reads=True,
            parent=request_budget.current_checkpoint(),
        )
        try:
            with declared_purpose_scope(purpose), request_budget.checking(allowance):
                resolved, unverified = runtime.read_served(vault_root, resolve)
                allowance.result_ready()
        except (OpError, CollectionStoreError, request_budget.ReadBudgetExhausted) as error:
            # A background store read must not queue behind a write.
            log.debug("optional observation read unavailable (%s)", type(error).__name__)
            resolved, unverified = [], False
            if unverified_observations is not None:
                try:
                    keep = release_walk_filter(vault_root, principal=principal, purpose=purpose)
                    unverified = any(
                        any((due := _datetime(entry.get("due"))) is not None and due <= now
                            for entry in _unbucket(bucket)) and (keep is None or keep(path))
                        for path, bucket in unrouted.items()
                    )
                except Exception:  # noqa: BLE001 - a coverage marker also requires release
                    pass
    else:
        resolved, unverified = resolve()
    if unverified and unverified_observations is not None:
        unverified_observations.append(True)
    return sorted([*rows, *resolved], key=_served_row_order) if resolved else rows


def _serve_slot(key: tuple[Any, ...]) -> tuple[Any, ...]:
    """What a served build may be reused for: vault, audience, resolution and purpose.

    The authorization session, the day and the two content tokens are left out.
    A build reused under another session is safe because a reuse re-asks the
    release plane every verdict the build asked, as the requesting principal.
    """
    return key[0], key[1], key[3], key[4]


def _newest_served_build(key: tuple[Any, ...]) -> dict[str, Any] | None:
    """The most recent build that shares `key`'s slot. The caller holds `_SERVE_LOCK`."""
    slot = _serve_slot(key)
    newest = None
    for other, entry in _SERVE_CACHE.items():
        if _serve_slot(other) == slot and (newest is None or entry["built"] > newest["built"]):
            newest = entry
    return newest


def _rows_still_due(
    vault_root: Path, build: dict[str, Any], payload: dict[str, Any] | None, *, today: dt.date
) -> list[dict[str, Any]] | None:
    """The rows of an older build that the current projection and review state still hold.

    A row stays only while every stored item behind it is still in the current
    projection under the same fingerprint and its family is not quiet. A finished
    or changed item therefore leaves at once; an item the older build never saw
    waits for the refresh. The current review state decides whether a kept row
    is open or triaged, so a dismissal moves a row out of the visible counts and
    leaves it outstanding. None when the review state cannot be read.
    """
    store = review_state_module.ReviewStateStore(vault_root)
    try:
        state_payload = store.load()
    except ValueError:
        return None
    excluded = _excluded_families(state_payload)
    categories = (payload or {}).get("categories") or {}

    def held(category: str, page_key: str, item_id: str, fingerprint: str) -> bool:
        entries = (categories.get(category) or {}).get(page_key)
        return isinstance(entries, dict) and any(
            isinstance(entry, dict)
            and str(entry.get("item_id") or "") == item_id
            and str(entry.get("fingerprint") or "") == fingerprint
            for bucket in ("open", "pending")
            for entry in entries.get(bucket) or ()
        )

    kept = []
    for row in build["rows"]:
        category = row["category"]
        origins = build["sources"].get((category, row["ref"], row["fingerprint"]))
        if category in excluded or origins is None:
            continue
        if not all(
            held(category, page_key, stored_id, stored_fingerprint)
            for page_key, stored_id, stored_fingerprint, served_id in origins
        ):
            continue
        open_now = all(
            store.effective_state(
                served_id, row["fingerprint"], today=today, payload=state_payload
            )[0] == "open"
            for _page_key, _stored_id, _stored_fingerprint, served_id in origins
        )
        flagged = {key: value for key, value in row.items() if key != TRIAGED}
        kept.append(flagged if open_now else {**flagged, TRIAGED: True})
    return kept


def _served_identity(
    vault_root: Path,
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """The projection token, its payload and the review token a served key binds."""
    projection_token = _served_content_token(vault_root)
    payload = _load_shared(vault_root) if projection_token is not None else None
    review_token = (
        _review_content_token(vault_root)
        if payload is not None and not _owes_nothing(payload) else None
    )
    return projection_token, payload, review_token


def _build_served(
    vault_root: Path,
    key: tuple[Any, ...],
    *,
    today: dt.date,
    now: dt.datetime,
    principal: Any,
    purpose: str | None,
    payload: dict[str, Any] | None,
    built: float,
    role_state: _ServedRoleState | None = None,
) -> tuple[list[dict[str, Any]], tuple[Any, ...] | None]:
    """Build the served rows for `key` and memoise them; the key they were stored under."""
    with call_spans.span("recall.due_state.build", {}):
        try:
            review_payload = review_state_module.ReviewStateStore(vault_root).load_shared()
        except ValueError:
            return [], None
        # Bind the memo to the review snapshot the build consumes, including a
        # replacement between the initial identity lookup and this read.
        key = (*key[:-1], _payload_content_token(review_payload, "surfaced"))
        sources: dict[tuple[str, str, str], list[tuple[str, str, str, str]]] = {}
        rows, horizon, asked, role_token = _served_entries_uncached(
            vault_root,
            today=today,
            now=now,
            principal=principal,
            purpose=purpose,
            payload=payload,
            review_payload=review_payload,
            sources=sources,
            role_state=role_state,
        )
    with _SERVE_LOCK:
        if len(_SERVE_CACHE) >= _SERVE_CACHE_CAP:
            _SERVE_CACHE.pop(next(iter(_SERVE_CACHE)), None)
        _SERVE_CACHE[key] = {
            "rows": [dict(row) for row in rows],
            "horizon": horizon,
            "built": built,
            "asked": asked,
            "role_token": role_token,
            "sources": sources,
        }
    return rows, key


def _schedule_served_refresh(
    vault_root: Path,
    key: tuple[Any, ...],
    *,
    today: dt.date,
    now: dt.datetime | None,
    principal: Any,
    purpose: str | None,
) -> None:
    """Rebuild one expired served build off the request thread, once per key."""
    from .governance import principal as principal_module

    # The worker reads under the request's own binding, never an owner scope:
    # a build under any other principal would memoise rows for this key that
    # this audience was not asked about.
    bound = principal_module.current_principal()
    with _SERVE_LOCK:
        if key in _SERVE_REFRESHING:
            return
        _SERVE_REFRESHING.add(key)

    def _run(wait: bool) -> None:
        try:
            from . import foreground_activity

            if wait:
                # Build after the call that noticed the expiry, not beside it:
                # the build's CPU would contend with that call for the GIL.
                deadline = time.monotonic() + _SERVE_REFRESH_WAIT_SECONDS
                while (
                    foreground_activity.foreground_active(vault_root)
                    and time.monotonic() < deadline
                ):
                    time.sleep(_SERVE_REFRESH_POLL_SECONDS)
            with (
                principal_module.request_scope(bound) if bound is not None
                else nullcontext()
            ), foreground_activity.background_scope(vault_root):
                _refresh_served(
                    vault_root, key, today=today, now=now, principal=principal, purpose=purpose
                )
        except Exception:  # noqa: BLE001
            # Dropping the expired build sends the next read to an inline build,
            # which is the behaviour this refresh replaced.
            with _SERVE_LOCK:
                _SERVE_CACHE.pop(key, None)
            log.warning("background due-state serve refresh failed for %s", vault_root, exc_info=True)
        finally:
            with _SERVE_LOCK:
                _SERVE_REFRESHING.discard(key)

    if _sync_due_state_warm():
        _run(wait=False)
        return
    try:
        threading.Thread(
            target=_run, args=(True,), name="exomem-due-state-serve-refresh", daemon=True
        ).start()
    except RuntimeError:
        with _SERVE_LOCK:
            _SERVE_REFRESHING.discard(key)
        log.warning("could not start the due-state serve refresh for %s", vault_root, exc_info=True)


@canonical_read
def _refresh_served(
    vault_root: Path,
    key: tuple[Any, ...],
    *,
    today: dt.date,
    now: dt.datetime | None,
    principal: Any,
    purpose: str | None,
) -> None:
    """Replace one expired served build, or drop it when its inputs changed.

    `@canonical_read`, as `served_entries` is: the build resolves collection
    ownership once for the whole result instead of once per path.
    """
    projection_token, payload, review_token = _served_identity(vault_root)
    stored = None
    current = (*key[:-2], projection_token, review_token)
    with _SERVE_LOCK:
        known = _SERVE_CACHE.get(current)
    if (
        known is not None
        and time.monotonic() - known["built"] < _SERVE_CACHE_TTL_SECONDS
        and (known["horizon"] is None or (now or dt.datetime.now(dt.UTC)) < known["horizon"])
    ):
        # An earlier refresh already built these inputs; a burst of writes
        # schedules one refresh per key, and they all land on the same build.
        return
    if projection_token is not None and review_token is not None:
        _rows, stored = _build_served(
            vault_root, (*key[:-2], projection_token, review_token),
            today=today, now=now or dt.datetime.now(dt.UTC),
            principal=principal, purpose=purpose, payload=payload,
            built=time.monotonic(),
        )
    if stored != key:
        with _SERVE_LOCK:
            _SERVE_CACHE.pop(key, None)


def _served_content_token(vault_root: Path) -> str | None:
    """Identity of the projection without its emission ledger, or None when absent.

    A governed write that saves the projection also refreshes its copy of the
    emission ledger, which no served build reads, so keying the served cache on
    the file would rebuild the served list -- a release decision per due item --
    on every such write. Everything else is hashed, so a key a build starts
    reading invalidates by default.
    """
    return _content_token(
        str(state_path(vault_root)),
        lambda: _projection_token(vault_root),
        lambda: _load_shared(vault_root),
        _BOOKKEEPING_KEY,
    )


def _review_content_token(vault_root: Path) -> str | None:
    try:
        path = review_state_module.state_path(vault_root)
        return _content_token(
            str(path),
            lambda: _file_token(path),
            lambda: review_state_module.ReviewStateStore(vault_root).load(),
            "surfaced",
        )
    except ValueError:
        return None


def _payload_content_token(payload: dict[str, Any], omitted: str) -> str:
    # Only the declared bookkeeping field is excluded; new state fields still
    # invalidate the memo until their consumers establish otherwise.
    return hashlib.sha256(
        json.dumps(
            {key: value for key, value in payload.items() if key != omitted},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _content_token(
    name: str,
    token_of: Callable[[], Any],
    load_payload: Callable[[], dict[str, Any] | None],
    omitted: str,
) -> str | None:
    token = token_of()
    key = (name, token) if token is not None else None
    if key is not None:
        with _SERVE_LOCK:
            known = _CONTENT_TOKENS.get(key)
        if known is not None:
            return known
    payload = load_payload()
    if payload is None:
        return None
    digest = _payload_content_token(payload, omitted)
    if key is not None and token_of() == token:
        with _SERVE_LOCK:
            if len(_CONTENT_TOKENS) >= _SERVE_CACHE_CAP:
                _CONTENT_TOKENS.pop(next(iter(_CONTENT_TOKENS)), None)
            _CONTENT_TOKENS[key] = digest
    return digest


#: One served build per (vault, audience, session, purpose, day, projection
#: file, review-state file); see `served_entries`.
_SERVE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
#: Served-content identity per projection or review file version.
_CONTENT_TOKENS: dict[tuple[str, Any], str] = {}
_SERVE_LOCK = threading.Lock()
_SERVE_CACHE_CAP = 64
_SERVE_CACHE_TTL_SECONDS = 300.0
#: An expired build is served, after its live re-checks, until this age while a
#: background rebuild replaces it. The TTL bounds the inputs no key covers
#: (collection manifests, the review-ref sidecar); serving stale lets those lag
#: by up to this age instead of the TTL. Past it, a read rebuilds inline.
_SERVE_CACHE_STALE_SECONDS = 2 * _SERVE_CACHE_TTL_SECONDS
#: Keys whose expired build a background refresh is rebuilding.
_SERVE_REFRESHING: set[tuple[Any, ...]] = set()
#: How long a refresh waits for the call that started it to finish.
_SERVE_REFRESH_WAIT_SECONDS = 30.0
_SERVE_REFRESH_POLL_SECONDS = 0.05


def reset_serve_cache() -> None:
    """Drop every memoised served build: tests, and anything editing state files by hand."""
    with _SERVE_LOCK:
        _SERVE_CACHE.clear()
        _CONTENT_TOKENS.clear()
        _SERVE_REFRESHING.clear()
    with _FINGERPRINTS_LOCK:
        _FINGERPRINTS.clear()
    with _SHARED_LOCK:
        _SHARED.clear()
    with _ROUTE_MEMO_LOCK:
        _RECOVERY_TARGETS.clear()
        _ROUTE_MEMO.clear()
    _LEDGER_WRITE_FAILED.clear()


def _owes_nothing(payload: Mapping[str, Any]) -> bool:
    """A projection with no entry and no origin: the served view is empty under any filter."""
    return not _has_entries(payload) and not (payload.get("role_state") or {}).get("has_origins")


@dataclass
class _ServedRoleState:
    """One role read and its authorization decisions, held only through an inline rebuild."""

    findings: list[Any] | None
    token: str
    keep: Callable[[str], bool]
    asked: dict[str, bool]


def _read_role_state(vault_root: Path, decide: Callable[[str], bool]) -> _ServedRoleState:
    """Keep dependency verdicts with findings so a rebuild uses the same release walk."""
    from . import artifact_role_state

    asked: dict[str, bool] = {}

    def keep(path: str) -> bool:
        if path not in asked:
            asked[path] = bool(decide(path))
        return asked[path]

    try:
        findings, _ = artifact_role_state.served(vault_root, keep)
        token = _findings_token(findings)
    except Exception:  # noqa: BLE001 - the build omits advice whose evidence is unavailable
        findings, token = None, "unavailable"
    return _ServedRoleState(findings, token, keep, asked)


def _findings_token(findings: list[Any]) -> str:
    """One comparable value for a list of findings, whatever their concrete type."""
    parts = [asdict(f) if is_dataclass(f) else repr(f) for f in findings]
    encoded = json.dumps(parts, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _file_token(path: Path) -> tuple[int, int, int] | None:
    """Identity of a file's current bytes for a cache key, or None when it is absent.

    Inode, mtime and size together: every writer here replaces the file
    (mkstemp + rename), so a rewrite always changes the inode even when it
    lands inside the same coarse-clock tick with the same byte count.
    """
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_ino, info.st_mtime_ns, info.st_size)


def _served_entries_uncached(
    vault_root: Path,
    *,
    today: dt.date,
    now: dt.datetime,
    principal: Any = None,
    purpose: str | None = None,
    payload: dict[str, Any] | None = None,
    review_payload: dict[str, Any] | None = None,
    paths: frozenset[str] | None = None,
    recover: bool = True,
    sources: dict[tuple[str, str, str], list[tuple[str, str, str, str]]] | None = None,
    role_state: _ServedRoleState | None = None,
    include_unrouted: bool = True,
    unverified_observations: list[bool] | None = None,
) -> tuple[list[dict[str, Any]], dt.datetime | None, dict[str, bool], str | None]:
    """The build behind `served_entries`, and what a memo of it must re-check.

    Returns the rows, the earliest future `due_at` it skipped, every release
    verdict it asked for (path -> allowed), and a fingerprint of the artifact
    role findings it served (None when the projection has no role index,
    "unavailable" when their evidence could not be read).

    `sources`, when given, receives where each row came from, keyed by the
    row's `(category, ref, fingerprint)`: one `(page, stored item id, stored
    fingerprint, served item id)` per stored item behind it, and none for an
    artifact-role finding, which no stored item backs. A memo of the build
    uses it to drop a row whose item a newer projection no longer holds.

    The order of operations is the contract, not an implementation detail:
    re-bucket against today, drop what this audience may not see, flag what the
    reader has already triaged, and only then count and order. Filtering after
    ordering, or counting before filtering, would let a withheld item shape the
    result it is supposed to be absent from. A triaged row is flagged, never
    dropped, only after the audience filter: `outstanding` counts what the
    audience may see, before review state.
    """
    from . import request_budget
    from .governance import egress as egress_module

    horizon: dt.datetime | None = None
    if payload is None:
        payload = _load_shared(vault_root)
    if payload is None and not recover:
        # Activation omits unavailable advice rather than starting a vault scan.
        return [], None, {}, None
    if payload is None:
        # An unpersistable vault recomputes ONCE per process, not once per read.
        payload = _UNPERSISTED.get(str(vault_root))
    if payload is None:
        payload = _schedule_reconcile(vault_root, today=today)
        if payload is None:
            return [], None, {}, None

    if paths is not None:
        payload = {
            **payload,
            "categories": {
                category: {path: pages[path] for path in sorted(paths) if path in pages}
                for category, pages in (payload.get("categories") or {}).items()
                if isinstance(pages, dict)
            },
        }

    if _owes_nothing(payload):
        # Nothing stored, so nothing to filter, count or order — and no disclosure
        # decision to make, because the answer is the empty list either way. This
        # is not an optimisation of the egress rule; it is the case where the rule
        # has no input. It matters because building the release filter is
        # governance-proportional work, and a vault that owes nothing is the
        # common case on every recall and every bootstrap.
        return [], None, {}, None

    keep = None
    try:
        writer = bound_writer(vault_root)
        keep = (role_state.keep if role_state is not None else
                writer._operation.allows_file if writer is not None else
                egress_module.release_walk_filter(
                    Path(vault_root), principal=principal, purpose=purpose
                ))
    except Exception:  # noqa: BLE001
        # A release plane that cannot decide must not be read as "release
        # everything". Fail closed: serve nothing rather than count something
        # this audience may not be allowed to know exists.
        log.debug("release filter unavailable; serving no due state", exc_info=True)
        return [], None, {}, None
    # Every verdict this build relies on, recorded so a memo of the build can
    # ask the plane the same questions again. An empty policy is recorded too:
    # its answers are the ones a policy arriving later must be checked against.
    # An inline rebuild keeps the role read's positive and negative dependency verdicts.
    asked: dict[str, bool] = role_state.asked if role_state is not None else {}
    decide = keep

    def keep(path: str) -> bool:
        verdict = asked.get(path)
        if verdict is None:
            verdict = asked[path] = True if decide is None else bool(decide(path))
        return verdict

    role_token: str | None = None
    store = review_state_module.ReviewStateStore(vault_root)
    try:
        state_payload = store.load_shared() if review_payload is None else review_payload
    except ValueError:
        # Fail closed, exactly as the decision read does — but the carrier's
        # safe direction is SILENCE, not a raise. Every row below is filtered
        # by a triage decision and a family disposition read out of this store;
        # substituting an empty state would serve every dismissed item as due,
        # which is the nag this slice exists to stop, arriving because a file
        # is corrupt. Serving nothing costs the caller an advisory they can get
        # from `review_memory`; serving everything costs them the trust that
        # dismissing works. The write itself is untouched: this is the advisory
        # attached to the response, not the mutation.
        log.debug("review state unreadable; serving no due state", exc_info=True)
        return [], None, {}, None
    excluded = _excluded_families(state_payload)

    routing = _routing_snapshot(vault_root, payload, keep)
    refs = _refs_resolver(vault_root, payload, keep)

    rows: list[dict[str, Any]] = []
    categories = dict(payload.get("categories") or {})
    unrouted = categories.get(_UNROUTED_OBSERVATIONS)
    if include_unrouted and sources is None and unrouted:
        categories[_OBSERVATION_FAMILY] = {
            **(categories.get(_OBSERVATION_FAMILY) or {}), **unrouted,
        }
    role_index = payload.get("role_state")
    role_families: frozenset[str] = frozenset()
    if isinstance(role_index, dict):
        from . import artifact_role_review, artifact_role_state

        role_families = frozenset(artifact_role_review.FAMILIES)
        try:
            if role_state is None:
                findings, _ = (
                    artifact_role_state.served(vault_root, keep, paths=paths)
                    if paths is not None else artifact_role_state.served(vault_root, keep)
                )
                role_token = _findings_token(findings)
            else:
                findings, role_token = role_state.findings, role_state.token
            role_grouped = _entries_from_findings(vault_root, findings or [])
            for family in artifact_role_review.FAMILIES:
                categories[family] = {
                    path: _bucket(entries, today)
                    for path, entries in (role_grouped.get(family) or {}).items()
                }
        except Exception:  # noqa: BLE001 - omit advice when its evidence is unavailable
            role_token = "unavailable"
            for family in artifact_role_review.FAMILIES:
                categories[family] = {}
    candidate_rows: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    from .vault_store import read

    read.prime_page_metadata(vault_root, (
        str(entry["path"])
        for pages in categories.values() if isinstance(pages, dict)
        for bucket in pages.values()
        for entry in _unbucket(bucket)
        if entry.get("path")
    ))
    # The episode backlog is the owner's compiler queue: its stored rows count lines against the
    # owner's view of the citing pages, so a count served to a restricted caller would move with a
    # page withheld from it. That caller gets the family from its own audit, which reads the page as absent.
    owner_queue = (
        not any(categories.get(family) for family in OWNER_QUEUES)
        or egress_module.owner_only_aggregate(vault_root, principal=principal) is None
    )
    for category in PROJECTION_CATEGORIES:
        # Name drift counts every page of the vault, so a count served to a restricted caller would
        # move with a page withheld from it. That caller gets the item from its own audit instead.
        # The owner-relation family names the owner's page, which that caller may not see.
        if category in OWNER_QUEUES and not owner_queue:
            continue
        if category in excluded:
            # A count of things the user asked not to hear about is a nag by
            # another route, so a quiet family contributes nothing to `total`,
            # to `categories`, or to `top` — exactly as a withheld item does.
            # Unlike egress, the absence is explained: `review_memory(
            # mode="dispositions")` says which families are quiet and why.
            continue
        pages = categories.get(category) or {}
        if not isinstance(pages, dict):
            continue
        for page_key, entries in pages.items():
            if not isinstance(entries, dict):
                continue
            for bucket_key, date_key in (("open", "due_since"), ("pending", "due_on")):
                for entry in entries.get(bucket_key) or []:
                    request_budget.checkpoint()
                    if not isinstance(entry, dict):
                        continue
                    due = _date(entry.get(date_key))
                    due_at = _datetime(entry.get("due_at"))
                    if due_at is not None and due_at > now:
                        if horizon is None or due_at < horizon:
                            horizon = due_at
                        continue
                    if due is None or due > today:
                        continue  # not yet due — the day-boundary re-bucket
                    path = str(entry.get("path") or "")
                    component = entry.get("component")
                    candidate_component = isinstance(component, Mapping) and component.get(
                        "family"
                    ) == "collection_candidate"
                    if keep is not None and path and not candidate_component and not keep(path):
                        continue  # withheld: contributes to nothing, anywhere
                    stored = entry
                    if keep is not None:
                        entry = _survivors_only(
                            vault_root, entry, keep, routing, refs, claims=payload.get("claims")
                        )
                        if entry is None:
                            # Every page this finding was ABOUT is withheld from
                            # this audience, so under that audience there is no
                            # finding -- not a finding with a smaller count.
                            continue
                        path = str(entry.get("path") or "")
                    if path and not _page_exists(vault_root, path):
                        # Deleted out of band. The projection is maintained, not
                        # authoritative, and reconcile heals it — but until then a
                        # counter must not report an obligation on a page that is
                        # gone. Cheap enough to pay per served row.
                        continue
                    effective, _decision = store.effective_state(
                        str(entry.get("item_id") or ""),
                        str(entry.get("fingerprint") or ""),
                        today=today,
                        payload=state_payload,
                    )
                    triaged = effective != "open"
                    if triaged and candidate_component:
                        # A dismissed suggestion is not outstanding work, and it
                        # must not take one of the candidate noise budget's slots.
                        continue
                    row = {
                        "category": category,
                        "ref": str(entry.get("ref") or ""),
                        "due_since": due.isoformat(),
                        "fingerprint": str(entry.get("fingerprint") or ""),
                        "path": path,
                        # Flagged, not dropped: the visible counts leave it out and
                        # `outstanding` keeps it, so a counter never re-raises it.
                        **({TRIAGED: True} if triaged else {}),
                    }
                    neutral_observation = (
                        isinstance(component, Mapping)
                        and component.get("kind") == _UNROUTED_OBSERVATION
                    )
                    if sources is not None and not neutral_observation:
                        origins = sources.setdefault(
                            (category, row["ref"], row["fingerprint"]), []
                        )
                        if category not in role_families:
                            origins.append((
                                str(page_key),
                                str(stored.get("item_id") or ""),
                                str(stored.get("fingerprint") or ""),
                                str(entry.get("item_id") or ""),
                            ))
                    if category == "collection_candidate":
                        candidate_rows.append((_candidate_rank(entry, row), row))
                        continue
                    rows.append(row)
    # The noise budget: at most `MAX_SERVED_CANDIDATES` collection candidates in
    # one response, strongest and widest first. Counted after the audience
    # filter and triage above, so a withheld or dismissed candidate never takes
    # a slot and the next one surfaces in its place.
    from . import collection_candidate

    rows.extend(
        row
        for _rank, row in sorted(candidate_rows, key=lambda pair: pair[0])[
            : collection_candidate.MAX_SERVED_CANDIDATES
        ]
    )
    # Dated first, oldest first; dateless last. A defect a human authored no date
    # for is reported with a floor date internally, and left to sort naively it
    # would outrank every genuinely overdue prediction in a five-slot `top`.
    # The backlogs sort after every obligation for the same reason: an import of
    # thousands of old captures, or a vault of long notes, must not push a due
    # prediction out. The backlogs keep the order of `BACKLOG_CATEGORIES`.
    rows.sort(key=_served_row_order)
    if routing.unverified_links and unverified_observations is not None:
        unverified_observations.append(True)
    return rows, horizon, asked, role_token


def _served_row_order(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        _backlog_rank(row["category"]),
        row["due_since"] == _NO_DATE,
        row["due_since"],
        _SERVED_CATEGORY_ORDER[row["category"]],
        row["ref"],
    )


_SERVED_CATEGORY_ORDER = {category: rank for rank, category in enumerate(PROJECTION_CATEGORIES)}


def _backlog_rank(category: str) -> int:
    """0 for an obligation, then the category's place in `BACKLOG_CATEGORIES`."""
    return BACKLOG_CATEGORIES.index(category) + 1 if category in BACKLOG_CATEGORIES else 0


def _candidate_rank(entry: Mapping[str, Any], row: Mapping[str, Any]) -> tuple[Any, ...]:
    """Strength, then page spread, then reference: the candidate serve order."""
    component = entry.get("component") if isinstance(entry.get("component"), Mapping) else {}
    meta = entry.get("meta") if isinstance(entry.get("meta"), Mapping) else {}
    pages = {
        str(unit.get("page"))
        for unit in component.get("units") or ()
        if isinstance(unit, Mapping)
    }
    return (meta.get("strength") != "strong", -len(pages), str(row.get("ref") or ""))


def _excluded_families(state_payload: dict[str, Any]) -> frozenset[str]:
    """Projection categories a family disposition removes from every carrier.

    Named and separate so it is a mechanism a test can remove. There is no
    second filter in `block_for_write`: that path serves through `served_entries`
    and therefore through this one, and a duplicate would be a second opinion
    about what "quiet" means on the write carrier specifically.
    """
    return frozenset(review_state_module.disposition_map(state_payload))


def _record_delivered(vault_root: Path | None, block: dict[str, Any] | None) -> None:
    """Stamp the references a DELIVERED block actually put on the wire.

    Called from `mark_emitted` and from nowhere else, because producing a block
    is not surfacing it. Four things between production and delivery can drop
    it — a batch scope, the change-only governor, a `legacy` detail level, and
    terminal validation — and each of them means the caller was shown nothing.
    Stamping at production time recorded a first surfacing for references that
    reached no one, which is a false measurement in the one ledger whose whole
    purpose is to say what reached a person.

    The block's own `top` is the wire content, so it is exactly the right set:
    a row that only contributed to `total` was never shown. Everything in it is
    already past egress, the triage filter and the disposition filter, because
    that is where `served_entries` put it.

    The delivered rows carry their own category and fingerprint. Reading a newer
    projection here would stamp an identity the caller never received.
    """
    if not vault_root or not block:
        return
    rows = [row for row in (block.get("top") or []) if isinstance(row, dict)]
    if not rows:
        return
    # A promotion notice is spent once an interactive conversation other than its
    # creator's has been shown it; `settle_delivered` decides who counts.
    promotions_module.settle_delivered(vault_root, rows)
    try:
        entries = []
        for row in rows:
            ref = str(row.get("ref") or "")
            fingerprint = row.get("fingerprint")
            category = row.get("category")
            if ref and isinstance(fingerprint, str) and fingerprint and isinstance(category, str) and category:
                entries.append((_ref_id(ref), fingerprint, category))
        if not entries:
            return
        review_state_module.record_surfaced(vault_root, entries, surface="carrier")
    except Exception:  # noqa: BLE001 — a ledger write never breaks a carrier
        log.debug("first-surfaced ledger not recorded for the carrier", exc_info=True)


#: `ref -> (fingerprint, category, path)` per vault, valid for one projection file identity.
_FINGERPRINTS: dict[str, tuple[Any, dict[str, tuple[str, str, str]]]] = {}
_FINGERPRINTS_LOCK = threading.Lock()
_FINGERPRINTS_CAP = 8


def _fingerprints_for(vault_root: Path) -> dict[str, tuple[str, str, str]]:
    """`_fingerprints_by_ref` over the current projection, computed once per projection file.

    Loading the projection to stamp a delivery cost as much as the recall it
    followed (240 ms on the personal vault) and happened on every response
    that carried a block. The index only changes when the projection file
    does, so it is kept beside the file's identity.
    """
    token = _projection_token(vault_root)
    key = str(vault_root)
    if token is not None:
        with _FINGERPRINTS_LOCK:
            hit = _FINGERPRINTS.get(key)
        if hit is not None and hit[0] == token:
            return hit[1]
    projection = _load_shared(vault_root) or _UNPERSISTED.get(key)
    if projection is None:
        return {}
    fingerprints = _fingerprints_by_ref(projection)
    if token is not None:
        with _FINGERPRINTS_LOCK:
            if len(_FINGERPRINTS) >= _FINGERPRINTS_CAP:
                _FINGERPRINTS.pop(next(iter(_FINGERPRINTS)), None)
            _FINGERPRINTS[key] = (token, fingerprints)
    return fingerprints


def _fingerprints_by_ref(payload: dict[str, Any]) -> dict[str, tuple[str, str, str]]:
    """``ref -> (fingerprint, category, path)`` over the projection. One pass, no ordering.

    **The coupling this depends on.** A `ref` is a page-level identity and a
    fingerprint is a per-finding one, so the map is only well defined while at
    most one projection row per ref carries a fingerprint. That holds today
    because every category except `unfinished_experiments` stamps a
    `review_partition` into its ref, which makes the ref per-finding too. It is
    a property of how the projection composes refs, not an invariant anything
    else enforces — so a new category that omits the partition would silently
    make this map ambiguous and stamp the wrong identity on the ledger.

    Rather than take first-category-wins on a collision, a conflicting ref is
    DROPPED and logged: an unstamped row is a measurement gap, a wrongly
    stamped one is a false record of what a person was shown.
    """
    out: dict[str, tuple[str, str, str]] = {}
    conflicted: set[str] = set()
    for category, pages in (payload.get("categories") or {}).items():
        if not isinstance(pages, dict):
            continue
        for page, entries in pages.items():
            for entry in _unbucket(entries):
                ref = str(entry.get("ref") or "")
                finger = str(entry.get("fingerprint") or "")
                if not ref or not finger:
                    continue
                seen = out.get(ref)
                if seen is None:
                    out[ref] = (finger, str(category), str(entry.get("path") or page))
                elif seen[:2] != (finger, str(category)):
                    conflicted.add(ref)
    for ref in conflicted:
        log.debug(
            "projection ref %s carries more than one fingerprint; "
            "not stamping the first-surfaced ledger for it",
            ref,
        )
        out.pop(ref, None)
    return out


def stored_identity(vault_root: Path, review_id: str) -> tuple[str, str, str] | None:
    """``(fingerprint, category, path)`` of one stored entry, or None. No audit.

    Read from the per-projection-file index the carrier already keeps, so a
    review of one delivered ref costs a dictionary lookup once it is warm.
    """
    return _fingerprints_for(vault_root).get(review_state_module.review_ref(review_id))


#: `short-id head -> refs` per vault, valid for the one `_fingerprints_for` index it was built from.
_HEADS: dict[str, tuple[dict[str, tuple[str, str, str]], dict[str, list[str]]]] = {}


def stored_by_head(vault_root: Path, head: str) -> list[tuple[str, str]]:
    """``(ref, fingerprint)`` of every stored entry whose short id starts with `head`. No audit.

    A short id cannot be decoded, so a decision that names one needs this index to find the entry
    without rebuilding a review queue. Two refs share a head only by hash collision; the caller
    picks the one whose whole id matches.
    """
    fingerprints = _fingerprints_for(vault_root)
    key = str(vault_root)
    with _FINGERPRINTS_LOCK:
        hit = _HEADS.get(key)
    if hit is None or hit[0] is not fingerprints:
        heads: dict[str, list[str]] = {}
        for ref in fingerprints:
            heads.setdefault(page_ids.part_head(ref), []).append(ref)
        with _FINGERPRINTS_LOCK:
            if len(_HEADS) >= _FINGERPRINTS_CAP:
                _HEADS.pop(next(iter(_HEADS)), None)
            _HEADS[key] = (fingerprints, heads)
    else:
        heads = hit[1]
    return [(ref, fingerprints[ref][0]) for ref in heads.get(head, ())]


def _page_local_supersession(vault_root: Path, pages: list[Any], **_dates: Any) -> list[Any]:
    """The page-local half of `supersession_integrity` (`DELTA_DEFECTS`) on `pages`."""
    from . import audit as audit_module

    return [
        finding
        for finding in audit_module._check_supersession_integrity(vault_root, pages)
        if str((finding.meta or {}).get("defect") or "") in DELTA_DEFECTS["supersession_integrity"]
    ]


def _page_rechecks() -> dict[str, Callable[..., list[Any]]]:
    """The categories whose stored entry one page re-check reproduces.

    Keyed by audit check, a closed set this module implements. Each is
    page-local and partitions its review id per finding, so the page's own check
    yields the item the whole-vault union would. `unfinished_experiments` has no
    partition and shares its id with other page-level queues, so it is not here.
    A grouped observation backfill entry spans many pages: one page never
    reproduces it, and its lookup takes the whole-vault path.

    Not derived from `apply_write_delta`'s checks, which differ on purpose: the
    delta stores every finding up to `_FAR_FUTURE` and owns
    `unfinished_experiments`, while this reproduces today's item and only where
    one page partitions it. They share the split category's page-local half.
    """
    from . import audit as audit_module

    return {
        "prediction_window": lambda root, pages, *, today, now: (
            audit_module._check_prediction_window(root, pages, today=today)
        ),
        "question_aging": lambda root, pages, *, today, now: (
            audit_module._check_question_aging(root, pages, today=today)
        ),
        "ownership_review": lambda root, pages, *, today, now: (
            audit_module._check_ownership_review(root, pages)
        ),
        "note_cohesion": lambda root, pages, *, today, now: (
            audit_module._check_note_cohesion(root, pages)
        ),
        "supersession_integrity": _page_local_supersession,
        "unreflected_observations": lambda root, pages, *, today, now: (
            audit_module._check_unreflected_observations(root, pages, now=now)
        ),
    }


def recheck_page(
    vault_root: Path, category: str, rel_path: str, *, today: dt.date, now: dt.datetime
) -> list[Any] | None:
    """One stored entry's category, re-checked on its own page at today's date.

    None when the category cannot be settled from one page, so the caller must
    take its whole-vault path; an empty list when the page no longer exists.
    """
    from . import find as find_module

    check = _page_rechecks().get(category)
    if check is None:
        return None
    page = find_module._CACHE.get(Path(vault_root) / rel_path, Path(vault_root))
    if page is None:
        return []
    return list(check(Path(vault_root), [page], today=today, now=now))


def _ref_id(ref: str) -> str:
    return str(ref or "").rsplit("/", 1)[-1]


def _counted(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Rows per category, in projection order."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    return {
        category: counts[category]
        for category in (*PROJECTION_CATEGORIES, promotions_module.FAMILY)
        if category in counts
    }


def block(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The bounded wire block of the visible rows, or None when there is nothing to report.

    Absent rather than empty: an advisory that arrives saying nothing is still a
    thing the reader has to read. A row that review state triaged is not visible.
    """
    rows = [row for row in rows if not row.get(TRIAGED)]
    if not rows:
        return None
    return {
        "total": len(rows),
        "categories": _counted(rows),
        # The fingerprint is the row's own signal identity: round-tripped as
        # `expected_fingerprint`, it addresses this due signal alone, and the
        # resolver can answer from the stored entry without a whole-vault audit.
        "top": [
            {
                "category": row["category"],
                "ref": row["ref"],
                "fingerprint": row["fingerprint"],
                "due_since": row["due_since"],
                **({"new_family": True} if row.get("new_family") else {}),
            }
            for row in rows[:TOP_LIMIT]
        ],
    }


def served(
    vault_root: Path,
    *,
    today: dt.date | None = None,
    principal: Any = None,
    purpose: str | None = None,
) -> dict[str, Any] | None:
    """The wire block for the requesting audience, or None when nothing is outstanding.

    `total` and `categories` count what review state leaves visible.
    `outstanding_total` and `outstanding` count the same rows before dismissal
    and snoozing, under the same disclosure rule, so a dismissal never reads as
    progress: only finishing the work lowers them. When every outstanding row is
    dismissed or snoozed the block still arrives, with `total` 0 and no
    categories, because the work is still there.

    `ownership_never_asked` reports how many eligible pages the ownership rotation has not
    asked about yet, with the day it counted them. It is the rotation's own count, taken
    once a day, and it appears only once the rotation has run.
    """
    _schedule_ownership_rotation(vault_root, today=today or dt.date.today())
    unverified: list[bool] = []
    rows = served_entries(
        vault_root, today=today, principal=principal, purpose=purpose, include_triaged=True,
        _unverified_observations=unverified,
    )
    with call_spans.span("recall.due_state.promotions", {}):
        promoted = promotions_module.served_rows(
            vault_root, principal=principal, purpose=purpose, today=today
        )
    # Reserve one bounded display slot for promotion delivery; backlog cannot starve it.
    leading = [row for row in promoted if row.get("new_family")]
    trailing = [row for row in promoted if not row.get("new_family")]
    authored = [row for row in rows if not _backlog_rank(row["category"])]
    backlog = [row for row in rows if _backlog_rank(row["category"])]
    before_notice = max(0, TOP_LIMIT - len(leading) - bool(trailing))
    rows = [*leading, *authored[:before_notice], *trailing, *authored[before_notice:], *backlog]
    if not rows and not unverified:
        return None
    result = block(rows) or {"total": 0, "categories": {}, "top": []}
    from . import ownership_rotation

    # The count is vault-wide, so no filter can remove what a withheld page contributed to it:
    # only a caller with whole-vault authority receives it, as with any whole-vault aggregate.
    from .governance import egress

    never_asked = (
        ownership_rotation.never_asked_report(Path(vault_root))
        if egress.owner_only_aggregate(Path(vault_root)) is None
        else None
    )
    return {
        **result,
        "outstanding_total": len(rows),
        "outstanding": _counted(rows),
        **({"observation_coverage": "incomplete"} if unverified else {}),
        **({"ownership_never_asked": never_asked} if never_asked is not None else {}),
    }


def block_for_write(
    vault_root: Path,
    rel_path: str,
    *,
    today: dt.date | None = None,
    prior_markdown: str | None = None,
    related_pages: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Apply the per-write delta and return the block this response may carry.

    Called from the post-commit seam, so this does bounded work only: one page
    parse, four page-local predicates, one small JSON replace. It never recomputes.

    The serve runs inside its OWN disclosure boundary. Counting is an egress
    decision per page, and on a governed vault `release_walk_filter` records one
    outcome per due item — joining the mutation's collector would hand the caller
    a governance receipt for a write listing N pages the write never touched.
    Those decisions are real and are collected; they just belong to this advisory
    rather than to the mutation.
    """
    payload = apply_write_delta(
        vault_root,
        rel_path,
        today=today,
        prior_markdown=prior_markdown,
        related_pages=related_pages,
    )
    if payload is None:
        return None
    return affected_block_for_write(vault_root, rel_path, payload=payload, today=today)


def affected_block_for_write(
    vault_root: Path,
    rel_path: str,
    *,
    payload: dict[str, Any],
    today: dt.date | None = None,
) -> dict[str, Any] | None:
    """The serve half of `block_for_write`, over the projection its `apply_write_delta` returned.

    A store-mode save runs the delta on its request worker and this serve in the served snapshot
    bound as the writer, because counting is an egress decision
    (``keep-saves-off-the-store-thread``).
    """
    from .governance import egress as egress_module

    with egress_module.disclosure_boundary(Path(vault_root), "due_state_advisory"):
        return _affected_block(vault_root, frozenset({rel_path}), today=today, payload=payload)


def _affected_block(
    vault_root: Path,
    paths: frozenset[str],
    *,
    today: dt.date | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Count only affected page buckets, with the ordinary disclosure and triage rules."""
    from .mutation_terminal import DUE_STATE_AFFECTED_PATHS

    if not paths:
        return None
    paths = frozenset(path.replace("\\", "/").lstrip("/") for path in paths)
    # A write's own advice leaves the backlogs out. A Source or a recap is outstanding
    # from the moment it is created, so every import would answer with advice about
    # itself; a page at a size step has its own carrier, the `note_cohesion` question in
    # the same response. The backlogs reach the agent through the global block and
    # `review_memory`.
    result = block([
        row
        for row in served_entries(
            vault_root, today=today, paths=paths, recover=False, payload=payload,
        )
        if not _backlog_rank(row["category"])
    ])
    return {**result, "scope": DUE_STATE_AFFECTED_PATHS} if result else None


def block_for_batch(
    vault_root: Path, *, today: dt.date | None = None
) -> dict[str, Any] | None:
    """The block a completed multi-write batch may carry, or None.

    The same serve as `block_for_write`, inside the same `due_state_advisory`
    disclosure boundary and with the same produce-only posture — emission is
    decided at the mutation terminal, after the batch scope has exited. It
    differs in one way only: it applies no delta of its own, because a batch's
    per-write deltas have already been applied (the operation leaves call
    `_apply_batch_deltas`, and `reconcile` full-recomputes) by the time the
    invocation reaches its terminal. Serving here therefore reports the
    POST-batch projection; re-deltaing one arbitrary path of the batch would
    report a number that belongs to no moment in particular.
    """
    from .governance import egress as egress_module

    tracked = _BATCH_PATHS.get()
    paths = frozenset(tracked.pop(str(vault_root), ()) if tracked is not None else ())
    with egress_module.disclosure_boundary(Path(vault_root), "due_state_advisory"):
        return _affected_block(vault_root, paths, today=today)


# --------------------------------------------------------------------------
# emission governance
# --------------------------------------------------------------------------


def conversation_session(session: str | None = None) -> str | None:
    """The session an MCP call belongs to, or the caller's own id outside one; None when neither exists.

    The transport's session wins: a client that also sends its own `session` string
    (the hook door does) must not become two conversations on one ledger. Outside
    an MCP call (the REST and CLI doors) a valid caller `session` stands in, hashed
    so the raw id is never kept.
    """
    try:
        from .command_surface import mcp_caller_identity

        value = mcp_caller_identity().get("session_id")
        if value:
            return f"session:{value}"
    except Exception:  # noqa: BLE001 — outside an MCP call there is simply no session
        pass
    from .query_log import SESSION_MAX_CHARS

    if isinstance(session, str) and 0 < len(session) <= SESSION_MAX_CHARS:
        return "caller:" + hashlib.sha256(session.encode("utf-8", "surrogatepass")).hexdigest()[:24]
    return None


def emission_key(vault_root: Path | None = None, *, session: str | None = None) -> tuple[str, str, str]:
    """(session, audience, vault) — the scope one "already told them" fact belongs to.

    Session identity is `command_surface.mcp_session_id()` (read through
    `mcp_caller_identity`): the HTTP session, or one id per stdio connection. A CLI
    or hook process outside an MCP call has no session, so its process lifetime IS
    the conversation and a per-process key is the honest equivalent rather than a
    degraded one. A caller that names its own conversation (`session`, the hook
    door) is keyed by it when the transport supplies none (`conversation_session`).

    The vault is part of the key because one process can serve more than one of
    them: without it, telling a principal about vault A's four overdue items would
    silence vault B's identical-looking four, which is a wrong answer rather than
    a quiet one.
    """
    conversation = conversation_session(session) or _PROCESS_SESSION_KEY
    audience = "unknown"
    try:
        from .governance.principal import effective_principal

        audience = str(effective_principal().audience_id or "unknown")
    except Exception:  # noqa: BLE001
        pass
    return conversation, audience, str(vault_root or "")


def _digest(payload: dict[str, Any]) -> str:
    return json.dumps(
        {
            "total": payload.get("total"), "categories": payload.get("categories"),
            **({"top": payload.get("top")} if payload.get("scope") else {}),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _remember_emission(key: tuple[str, str, str, str], digest: str) -> bool:
    """Record `digest` for `key` under `_LOCK`; False when it already held it."""
    if _EMISSION.get(key) == digest:
        return False
    if len(_EMISSION) >= _EMISSION_CAP:
        # Bounded rather than unbounded: a long-lived server must not
        # accumulate one entry per session it has ever seen. Evicting the
        # oldest costs at worst one extra emission for a stale session.
        _EMISSION.pop(next(iter(_EMISSION)), None)
    _EMISSION[key] = digest
    return True


def acknowledged(scope: str, *, vault_root: Path, session: str | None = None) -> str | None:
    """What this (session, audience, vault) was last told under `scope`, or None.

    For a carrier that is not a due-state block but is acknowledged on the same
    ledger: the value is the carrier's own, and `scope` keeps it apart from the
    due-state digests.
    """
    with _LOCK:
        return _EMISSION.get((*emission_key(vault_root, session=session), scope))


def claim(
    scope: str, value: str, *, previous: str | None, vault_root: Path, session: str | None = None,
) -> bool:
    """Replace the carrier's value only while the ledger still holds what it read.

    A late delivery cannot overwrite a claim another reply recorded after its
    preparation. A claim changes only the in-process ledger.
    """
    key = (*emission_key(vault_root, session=session), scope)
    with _LOCK:
        if _EMISSION.get(key) != previous:
            return False
        return _remember_emission(key, value)


def would_emit(payload: dict[str, Any] | None, *, vault_root: Path | None = None) -> bool:
    """Whether this block is new to this (session, audience, vault). Records nothing.

    Emit on the first qualifying response of a session, or when the totals change.
    Identical consecutive totals go quiet, because the top product risk of this
    whole programme is the anti-nagging machinery becoming the nag. Deterministic
    and agent-free: the decision is a digest comparison.
    """
    if not payload:
        return False
    if batch_active(vault_root):
        # Inside a batch the answer is always "not now": the leaf's terminal
        # decides once, after the scope exits.
        return False
    with _LOCK:
        key = (*emission_key(vault_root), str(payload.get("scope") or ""))
        return _EMISSION.get(key) != _digest(payload)


def mark_emitted(payload: dict[str, Any] | None, *, vault_root: Path | None = None) -> None:
    """Record that this block was actually DELIVERED to the caller.

    Deliberately separate from `would_emit`, and deliberately called at the point
    of delivery rather than the point of production. Recording at production burnt
    the session's one emission on responses that never carried the block at all --
    a `legacy` detail strips it, and terminal validation can drop it -- so the next
    response with the same totals went quiet about something the caller was never
    told. Produce freely; record only what was handed over.
    """
    if not payload:
        return
    if batch_active(vault_root):
        return
    key = (*emission_key(vault_root), str(payload.get("scope") or ""))
    digest = _digest(payload)
    with _LOCK:
        if not _remember_emission(key, digest):
            return
    # Outside the lock: the ledger write reads and replaces the projection file,
    # and `_remember_unpersisted` takes this same non-reentrant lock.
    _record_emission(vault_root, digest, due_total=int(payload.get("total") or 0))
    # This is the moment the block became something a person was shown, so it is
    # the moment the first-surfaced ledger may record its refs. See
    # `_record_delivered`.
    _record_delivered(vault_root, payload)


def should_emit(payload: dict[str, Any] | None, *, vault_root: Path | None = None) -> bool:
    """Decide and record in one step. Only for carriers that deliver immediately.

    Recall attaches the block to the object it is about to return, so for it
    production and delivery are the same moment. Pass `vault_root`: the key's third
    component is the vault, and a carrier that omits it both silences a second vault
    and misses what the mutating path recorded.

    The other two carriers do not use this. The mutating path produces before it
    knows whether the response will carry anything, so it must use `would_emit` /
    `mark_emitted` separately. Bootstrap attaches unconditionally rather than
    deciding, so it calls `mark_emitted` alone.
    """
    if not would_emit(payload, vault_root=vault_root):
        return False
    mark_emitted(payload, vault_root=vault_root)
    return True


def reset_emission_state() -> None:
    """Forget what has been emitted. For tests and for a deliberate session reset."""
    with _LOCK:
        _EMISSION.clear()
        _UNPERSISTED.clear()
    _BATCH_PATHS.set(None)
    _BATCH_REFERENTS.set(None)
