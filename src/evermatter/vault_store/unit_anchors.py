"""Owner state for deferred unit anchors and replaced unit references."""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from enum import Enum
from itertools import islice
from pathlib import Path
from sqlite3 import Connection, OperationalError
from sqlite3 import Error as SQLiteError
from threading import Lock
from typing import TYPE_CHECKING

from .. import context_refs, metrics, semantic_units
from ..cli_ops import OpError
from ..governance import background_principal, principal, trusted_views
from ..governance.principal import RequestPrincipal
from . import mode, relationships

if TYPE_CHECKING:
    from .. import held_fs, vault
    from ..collection_store.writer import CollectionWriter
    from ..vault import PlannedWrite
    from . import write

# This mailbox size is the bounded hand-off in the anchor request contract.
HANDOFF_LIMIT = 256
BATCH_LIMIT = 32
DROPPED_COUNTER = "evermatter_unit_anchor_handoffs_dropped_total"
_TERMINAL_COUNTER_PREFIX = "store.unit-anchor-requests."


@dataclass(frozen=True, slots=True)
class AnchorRequest:
    unit_ref: str
    principal: RequestPrincipal
    requested_at: float
    expires_at: float | None


class AnchorInbox:
    """The store thread's bounded mailbox. Keep a batch here until it commits."""

    def __init__(self) -> None:
        self._requests: deque[AnchorRequest] = deque()
        self._lock = Lock()
        self._closed = False

    def offer(self, requests: tuple[AnchorRequest, ...]) -> int:
        with self._lock:
            if self._closed:
                return len(requests)
            room = HANDOFF_LIMIT - len(self._requests)
            self._requests.extend(requests[:room])
            return max(0, len(requests) - room)

    def pending(self) -> bool:
        with self._lock:
            return bool(self._requests)

    def batch(self, limit: int) -> tuple[AnchorRequest, ...]:
        with self._lock:
            return tuple(islice(self._requests, limit))

    def committed(self, count: int) -> None:
        with self._lock:
            for _ in range(count):
                self._requests.popleft()

    def close(self) -> int:
        with self._lock:
            self._closed = True
            dropped = len(self._requests)
            self._requests.clear()
            return dropped


def _metric_labels(root: Path) -> dict[str, str]:
    return {"vault": hashlib.sha256(os.fsencode(root.absolute())).hexdigest()}


def record_dropped(root: Path, count: int) -> None:
    try:
        metrics.inc_counter(DROPPED_COUNTER, labels=_metric_labels(root), value=count)
    except OSError:
        pass  # A counter never changes the outcome of a reference save or store shutdown.


def hand_off(
    root: Path, references: Iterable[str], principal: RequestPrincipal, *, expires_after: float | None = None,
) -> None:
    """Offer saved fingerprint references without starting a worker or waiting for the store."""
    refs: tuple[str, ...] = ()
    try:
        refs = tuple(dict.fromkeys(
            ref for ref in references if isinstance(ref, str) and semantic_units.fingerprint_bound_parent(ref)
        ))
        if not refs or not mode.store_mode_for_reads(root):
            return
        from ..collection_store import runtime

        now = time.time()
        expires = now + expires_after if expires_after is not None else None
        requests = tuple(AnchorRequest(ref, principal, now, expires) for ref in refs)
        dropped = runtime.offer_unit_anchors(root, requests)
    except Exception:  # noqa: BLE001 - the saved reference is valid even when an anchor cannot be queued
        dropped = len(refs)
    if dropped:
        record_dropped(root, dropped)


def note_written_pages(root: Path, pages: Iterable[tuple[str, PlannedWrite]]) -> None:
    """Offer durable references from a committed, governed Markdown save."""
    from .. import compiled_history, markdown_regions
    from . import ownership

    found: set[str] = set()
    try:
        for rel, planned in pages:
            text = planned.content
            if (not ownership.is_markdown(rel) or not isinstance(text, str)
                    or "#unit-" not in text or "://" not in text
                    or rel.startswith(compiled_history.history_root() + "/")):
                continue
            regions = markdown_regions.scan_markdown(text)
            for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text):
                token = match.group()
                if token.startswith("[["):
                    token = token[2:-2].split("|", 1)[0].strip()
                # Sentence punctuation can follow a bare reference. A fingerprint
                # ends in hex and contains none of these delimiters.
                ref = token.rstrip(".,;:?!")
                if (context_refs.parse_ref(ref) is not None and semantic_units.fingerprint_bound_parent(ref)
                    and markdown_regions.outside(text, match.start(), regions.code_spans)
                    and markdown_regions.outside(text, match.start(), regions.comment_spans)):
                    found.add(ref)
    except Exception:  # noqa: BLE001 - this is a best-effort hand-off after the page already committed
        if found:
            record_dropped(root, len(found))
        return
    hand_off(root, found, principal.effective_principal())


def persist(inbox: AnchorInbox, writer) -> bool:
    """Retain one mailbox snapshot without splitting an accepted hand-off."""
    if not (requests := inbox.batch(HANDOFF_LIMIT)):
        return False
    if not writer.connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_anchor_requests'",
    ).fetchone():
        return False
    rows = []
    for request in requests:
        bound = background_principal.record(request.principal)
        bound["resolved"] = request.principal.resolved
        bound["local_ingress"] = request.principal.administrative_ingress
        bound["unverified_session"] = (
            request.principal.authorization_session_id is not None and bound["session"] is None
        )
        principal_json = json.dumps(bound, sort_keys=True, separators=(",", ":"))
        principal_key = hashlib.sha256(principal_json.encode()).hexdigest()
        # The request table is keyed by the stored spelling of the unit reference.
        rows.append((context_refs.stored(request.unit_ref), principal_key, principal_json,
                     request.requested_at, request.requested_at, request.expires_at))
    with writer.handle.transaction(collection_free=True) as tx:
        tx.executemany("""
            INSERT INTO store_unit_anchor_requests (
                unit_ref, principal_key, principal_json, requested_at, next_attempt_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(unit_ref, principal_key) DO UPDATE SET expires_at =
                CASE WHEN expires_at IS NULL OR excluded.expires_at IS NULL THEN NULL
                ELSE max(expires_at, excluded.expires_at) END
        """, rows)
    inbox.committed(len(requests))
    return True


@dataclass(frozen=True, slots=True)
class AnchorLanding:
    old_ref: str
    identity: relationships.UnitIdentity
    require_projected: bool = True
    previous: relationships.UnitIdentity | None = None
    legacy_ref: str | None = None

    def __post_init__(self) -> None:
        # Both references become alias keys, which hold the stored spelling.
        object.__setattr__(self, "old_ref", context_refs.stored(self.old_ref))
        object.__setattr__(self, "legacy_ref", context_refs.stored(self.legacy_ref))

    @classmethod
    def proposed(
        cls, reference: str, path: str, anchor: str, parent: str | None, *, require_projected: bool,
        semantic_fingerprint: str | None = None,
    ) -> AnchorLanding:
        prior_parent = semantic_units.fingerprint_bound_parent(reference)
        legacy = f"{prior_parent}#unit-{semantic_fingerprint}" if prior_parent and semantic_fingerprint else None
        return cls(reference, relationships.UnitIdentity(uuid.uuid4().hex, path, anchor, parent),
                   require_projected, legacy_ref=legacy)


@dataclass(frozen=True, slots=True)
class AliasRebinding:
    """The exact alias change that a duplicate fold or its compensation sealed."""

    reference: str
    before: str | None
    after: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reference", context_refs.stored(self.reference))


def rebind(tx: Connection, bindings: tuple[AliasRebinding, ...]) -> None:
    wanted = json.dumps([binding.reference for binding in bindings])
    current = dict(tx.execute(
        "SELECT alias.old_ref, alias.unit_id FROM json_each(?) AS wanted "
        "CROSS JOIN store_unit_aliases AS alias ON alias.old_ref = wanted.value", (wanted,),
    ))
    if any(current.get(binding.reference) != binding.before for binding in bindings):
        raise OpError("UNIT_ALIAS_CHANGED", "a folded unit reference changed before the write")
    tx.executemany(
        "DELETE FROM store_unit_aliases WHERE old_ref = ?",
        ((binding.reference,) for binding in bindings if binding.after is None),
    )
    tx.executemany(
        "INSERT INTO store_unit_aliases (old_ref, unit_id) VALUES (?, ?) "
        "ON CONFLICT(old_ref) DO UPDATE SET unit_id = excluded.unit_id",
        ((binding.reference, binding.after) for binding in bindings if binding.after is not None),
    )


@dataclass(frozen=True, slots=True)
class PendingAnchor:
    unit_ref: str
    principal_key: str
    principal_json: str
    attempts: int
    expires_at: float | None

    @property
    def key(self) -> tuple[str, str]:
        return self.unit_ref, self.principal_key


class Outcome(Enum):
    ENDED = "ended"
    EXPIRED = "expired"
    INVALID_ENCODING = "invalid_encoding"
    RETRY = "retry"


def _hidden(root: Path, rel: str) -> Outcome | None:
    """None when the page is visible; ENDED when it is withheld; RETRY when its visibility could not be checked.

    A check that could not read its store decided nothing, so ending the anchor then would drop it for good.
    """
    from ..governance import egress

    answer = egress.page_visibility(root, rel)
    if answer is egress.PageVisibility.VISIBLE:
        return None
    return Outcome.RETRY if answer is egress.PageVisibility.UNAVAILABLE else Outcome.ENDED


def pending(tx: Connection, now: float) -> tuple[PendingAnchor, ...]:
    """Take the earliest due attempts, with request age breaking ties."""
    return tuple(PendingAnchor(*row) for row in tx.execute("""
        SELECT unit_ref, principal_key, principal_json, attempts, expires_at
        FROM store_unit_anchor_requests
        WHERE next_attempt_at <= ?
        ORDER BY next_attempt_at, requested_at, unit_ref, principal_key
        LIMIT ?
    """, (now, BATCH_LIMIT)))


def origin_authority(request: PendingAnchor) -> RequestPrincipal | Outcome:
    """Recheck the original ingress away from the store thread and all mutating resources."""
    from .. import auth_sessions, cloud_cell

    try:
        bound = json.loads(request.principal_json)
        if not bound["resolved"] or bound["unverified_session"]:
            return Outcome.ENDED
        who = background_principal.restore(bound)
    except (KeyError, TypeError, ValueError):
        return Outcome.ENDED
    if who.origin_session is None:
        # Local in-process ingress has no renewable login. Owner-labelled remote keys do.
        local = principal.owner_principal(surface=who.surface)
        if (bound["local_ingress"] and local.administrative_ingress
                and local.audience_id == who.audience_id and local.issuer_family == who.issuer_family
                and who.client_binding is None and not who.remote_owner and not who.local_owner):
            return who
        return Outcome.ENDED
    check_owner = (who.audience_id == principal.OWNER_AUDIENCE
                   and not cloud_cell.is_cloud_issuer_family(who.issuer_family))
    state = auth_sessions.origin_login_state_sync(who, require_owner=check_owner)
    if state is auth_sessions.OriginLogin.VALID:
        return who
    return Outcome.RETRY if state is auth_sessions.OriginLogin.UNREADABLE else Outcome.ENDED


def _session_failure(root: Path, who: RequestPrincipal, now: int) -> Outcome | None:
    """Recheck this cell's verified session as close to the page commit as possible."""
    from ..governance import authorization_custody as custody
    from ..governance import authorization_session_lifecycle as lifecycle
    from ..governance import store

    context = who.verified_authorization_session
    if context is None:
        return None
    if context.principal_id != who.audience_id or context.issuer_family != who.issuer_family:
        return Outcome.ENDED
    try:
        loaded = custody.load_authorization_custody(root, now=now, require_readable_membership=True)
        with closing(store.open_active_governance_read_connection(root, deadline=time.monotonic() + 0.05)) as conn:
            conn.execute("BEGIN")
            lifecycle.status_verified_session(conn, custody=loaded, context=context, now=now)
    except (custody.AuthorizationCustodyUnreadable, lifecycle.AuthorizationSessionUnreadable, OSError, SQLiteError):
        return Outcome.RETRY
    except (custody.AuthorizationCustodyUnavailable, lifecycle.AuthorizationSessionUnavailable,
            store.UnsupportedGovernanceSchema):
        return Outcome.ENDED
    return None


@dataclass(frozen=True, slots=True)
class PreparedAnchor:
    who: RequestPrincipal
    primary: PlannedWrite
    version: held_fs.FileVersion
    expect: write.Expect
    writes: tuple[PlannedWrite, ...]
    guards: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...]
    validate_bindings: Callable[[], None] | None
    landings: tuple[AnchorLanding, ...]
    # Publication rechecks what preparation read beside the page: the saver's requests and the page ID.
    unanchored: tuple[str, ...]
    eligible: frozenset[str]
    identity: str | None


def run(writer: CollectionWriter, request: PendingAnchor, prepared: PreparedAnchor | Outcome) -> frozenset[str] | None:
    """Settle one due attempt and return refs landed by its commit."""
    from ..collection_store.edit_back import SETTLE_SECONDS
    from . import projector

    current = writer.connection.execute(
        "SELECT expires_at FROM store_unit_anchor_requests WHERE unit_ref = ? AND principal_key = ?", request.key,
    ).fetchone()
    if current is None:
        return  # A different saver could have landed this same anchor.
    now = time.time()
    (expires_at,) = current
    outcome: Outcome | tuple[AnchorLanding, ...]
    if expires_at is not None and expires_at <= now:
        outcome = Outcome.EXPIRED
    elif prepared is Outcome.EXPIRED:
        return  # A durable save renewed the previously expired request while it waited.
    elif isinstance(prepared, Outcome):
        outcome = prepared
    else:
        outcome = _publish(writer, request, prepared, expires_at)
    if isinstance(outcome, tuple):
        return frozenset(
            reference for landing in outcome for reference in (landing.old_ref, landing.legacy_ref)
            if reference is not None
        )
    with (projector._holding_boundary(writer.root, "settle-unit-anchor"),
          writer.handle.transaction(collection_free=True) as tx):
        if outcome is Outcome.RETRY:
            delay = min(300, SETTLE_SECONDS * 2 ** min(request.attempts, 8))
            tx.execute(
                "UPDATE store_unit_anchor_requests SET attempts = attempts + 1, next_attempt_at = ? "
                "WHERE unit_ref = ? AND principal_key = ?", (now + delay, *request.key),
            )
        else:
            ended = tx.execute(
                "DELETE FROM store_unit_anchor_requests WHERE unit_ref = ? AND principal_key = ?", request.key,
            ).rowcount
            if ended:
                # Store-owned metadata keys share the existing key/value table.
                tx.execute("""
                    INSERT INTO store_meta (key, value) VALUES (?, '1')
                    ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1
                """, (_TERMINAL_COUNTER_PREFIX + outcome.value,))
    return None


def prepare(root: Path, request: PendingAnchor, who: RequestPrincipal, now: float) -> PreparedAnchor | Outcome:
    """Prepare one exact page and its governed history on a detached reader."""
    from .. import (
        held_fs,
        memory_refs,
        relation_review,
        request_budget,
        semantic_writes,
        vault,
    )
    from ..collection_store.edit_back import SETTLE_SECONDS
    from ..governance import policy
    from . import ownership, projector, read, write

    unit_ref = request.unit_ref
    parent = semantic_units.fingerprint_bound_parent(unit_ref)
    if parent is None:
        return Outcome.ENDED
    try:
        with (principal.request_scope(who), read.request_snapshot(root, holder="unit-anchor"),
              read.snapshot(root) as view, policy.request_policy_snapshot()):
            if view.connection.execute("SELECT 1 FROM store_unit_aliases WHERE old_ref = ?", (unit_ref,)).fetchone():
                return Outcome.ENDED
            try:
                rel = memory_refs.resolve_identifier_read_only(root, parent)
                vault._safe_guard_target(rel)
            except (memory_refs.ReferenceError, vault.PathGuardError):
                return Outcome.ENDED
            if ownership.classify(rel) is not ownership.Ownership.PAGE or vault.in_append_only_tree(rel) is not None:
                return Outcome.ENDED
            page = view.page(rel)
            if page is None:
                return Outcome.ENDED
            manifest = view.connection.execute(
                "SELECT sha256, size FROM store_manifest WHERE path = ?", (rel,),
            ).fetchone()
            if manifest is None or not write._projected(view.connection, rel, page.meta.revision, page.meta.sha256):
                return Outcome.RETRY
            # Commit from canonical bytes. A projected relationship block is a separate file image.
            with held_fs.acquire(projector.anchor(root)).require() as filesystem:
                version = projector.witness(filesystem, rel)
                if (version is None or version.size != manifest[1]
                        or max(version.mtime_ns, version.change_time_ns) > (now - SETTLE_SECONDS) * 1e9):
                    return Outcome.RETRY
                disk = projector.observe(filesystem, rel)
                if disk is None or disk.version != version or disk.sha256 != manifest[0]:
                    return Outcome.RETRY
            if (hidden := _hidden(root, rel)) is not None:
                return hidden
            try:
                before = page.body.decode("utf-8")
            except UnicodeDecodeError:
                return Outcome.INVALID_ENCODING
            anchors = _prepare(root, view.connection, rel, request, before, page.meta.revision, now)
            if anchors is None:
                return Outcome.ENDED
            text, landings, unanchored, eligible = anchors
            primary = vault.PlannedWrite(root / rel, text, guard=vault.PathGuard.of_stored(rel, page.meta.sha256))
            with relation_review.stored_history_allowance():
                writes, guards, validate = semantic_writes.plan_anchor_lifecycle(
                    root, rel, before, text, primary_guard=primary.guard,
                )
            expect = write.Expect(revision=page.meta.revision, sha256=page.meta.sha256, projected=True)
            identity = memory_refs.identity_from_markdown(before)
            return PreparedAnchor(
                who, primary, version, expect, writes, guards, validate, landings, unanchored, eligible, identity,
            )
    except (held_fs.HeldFsError, OSError, vault.PathGuardError, request_budget.ReadBudgetExhausted,
            semantic_writes.SemanticWriteError):
        # A pending or stale lifecycle transition leaves the anchor queued for a fresh read.
        return Outcome.RETRY
    except ValueError as error:
        return _refused_or_retried(error)
    except OpError as error:
        if error.code != "DUPLICATE_SEMANTIC_ANCHOR":
            raise
        return Outcome.ENDED


def _publish(writer: CollectionWriter, request: PendingAnchor, prepared: PreparedAnchor, expires_at: float | None):
    from .. import held_fs, request_budget, vault, vocabulary_auxiliaries
    from ..governance import policy
    from . import batch, projector, write

    root = writer.root
    rel = prepared.primary.path.relative_to(root).as_posix()
    try:
        with (held_fs.acquire(projector.anchor(root)).require() as filesystem, principal.request_scope(prepared.who),
              projector._holding_boundary(root, "unit-anchor"), policy.request_policy_snapshot()):
            now = time.time()
            if expires_at is not None and expires_at <= now:
                return Outcome.EXPIRED
            if failure := _session_failure(root, prepared.who, int(now)):
                return failure
            if projector.witness(filesystem, rel) != prepared.version:
                return Outcome.RETRY
            if writer.connection.execute(
                "SELECT 1 FROM store_unit_aliases WHERE old_ref = ?", (request.unit_ref,),
            ).fetchone():
                return Outcome.ENDED
            if (hidden := _hidden(root, rel)) is not None:
                return hidden
            # A reference queued since preparation would turn stale when these anchors change the page.
            if _eligible_refs(writer.connection, request, prepared.unanchored, now) != prepared.eligible:
                return Outcome.RETRY
            if prepared.identity is not None and not _sole_owner(writer.connection, root, rel, prepared.identity):
                return Outcome.RETRY
            auxiliaries = vocabulary_auxiliaries.seal(
                root, primary=prepared.primary, derived=(("lifecycle-review", item) for item in prepared.writes),
            ) if prepared.writes else None
            batch.commit_batch(
                writer, [*prepared.writes, prepared.primary], vault_root=root,
                required_guards=prepared.guards,
                vocabulary_auxiliaries=auxiliaries, validate_prepared_bindings=prepared.validate_bindings,
                lifecycle=batch.Lifecycle(expect={rel: prepared.expect}), anchor_landings=prepared.landings,
                post_commit_fanout=False, commit_point=False,
            )
    except (held_fs.HeldFsError, OSError, projector.BoundaryBusy, write.StoreConflict,
            vault.PathGuardError, request_budget.ReadBudgetExhausted):
        return Outcome.RETRY
    except ValueError as error:
        return _refused_or_retried(error)
    except OpError as error:
        if error.code != "DUPLICATE_SEMANTIC_ANCHOR":
            raise
        return Outcome.ENDED
    return prepared.landings


def _refused_or_retried(error: ValueError) -> Outcome:
    """Admission's refusal of the saver or the page ends a request; any other failure retries."""
    from .held import WRITE_REFUSED

    # Admission refuses with this protocol code, the one a held resolve also reads.
    return Outcome.ENDED if str(error).partition(":")[0] == WRITE_REFUSED else Outcome.RETRY


def _eligible_refs(tx: Connection, request: PendingAnchor, unanchored: Iterable[str], now: float) -> frozenset[str]:
    """The due request and the same saver's live requests for the page image's unanchored units."""
    # An anchor changes the page image. Land other retained refs that the same
    # authority saved from this image before any of their addresses become stale.
    siblings = tx.execute("""
        SELECT pending.unit_ref FROM json_each(?) AS wanted
        CROSS JOIN store_unit_anchor_requests AS pending
            ON pending.unit_ref = wanted.value AND pending.principal_key = ?
        LEFT JOIN store_unit_aliases AS alias ON alias.old_ref = pending.unit_ref
        WHERE pending.unit_ref != ? AND alias.old_ref IS NULL
          AND (pending.expires_at IS NULL OR pending.expires_at > ?)
        ORDER BY pending.next_attempt_at, pending.requested_at, pending.unit_ref
        LIMIT ?
    """, (json.dumps(list(unanchored)), request.principal_key, request.unit_ref, now, HANDOFF_LIMIT - 1))
    return frozenset({request.unit_ref, *(ref for (ref,) in siblings)})


def _sole_owner(tx: Connection, root: Path, rel: str, identity: str) -> bool:
    """Whether ``rel`` alone holds ``identity``; a page ID that two pages claim cannot carry history forward."""
    from .. import memory_refs
    from .read import DERIVED_BEHIND

    try:
        claimants = memory_refs._pending_claimants(tx, root, [identity])  # noqa: SLF001 - the resolver's bounded census
        return memory_refs._owners_at(tx, root, [identity], claimants).get(identity) == (rel,)  # noqa: SLF001
    except OpError as error:
        if error.code != DERIVED_BEHIND:
            raise
        return False  # Too many pages wait for derivation to tell yet.


def _prepare(
    root: Path, tx: Connection, rel: str, request: PendingAnchor, text: str,
    revision: int, now: float,
) -> tuple[str, tuple[AnchorLanding, ...], tuple[str, ...], frozenset[str]] | None:
    from .. import observe_memory, semantic_index

    state = semantic_index.selected_parent_index_state(root, rel, source=text)
    # A queued request may use only a reference issued from these exact bytes.
    # The legacy resolver can still read a fingerprint, which may have renumbered.
    # Pending requests are keyed by the stored spelling of each unit reference.
    unanchored = {
        context_refs.stored(unit.unit_ref): unit for unit in state.document.units
        if unit.unit_ref and unit.anchor is None
    }
    if request.unit_ref not in unanchored:
        return None
    refs = _eligible_refs(tx, request, unanchored, now)
    selected = tuple((ref, unit) for ref, unit in unanchored.items() if ref in refs)
    names = NameReservations(revision, lambda proposed: reserved_names(tx, state.document.parent_ref, proposed))
    page = observe_memory._RelationshipPage(text, state, historical_names=names)
    # Existing orphan identities still own their anchor names.
    page.reserve_names(relationships.anchor_names(tx, (rel,)).get(rel, set()))
    try:
        anchors = page.anchor_many(tuple(unit for _, unit in selected))
    except OpError as error:
        if len(selected) == 1 or error.code != "DUPLICATE_SEMANTIC_ANCHOR":
            raise
        # Allocation has not staged any edits. Let the due request try its own name.
        selected = ((request.unit_ref, unanchored[request.unit_ref]),)
        anchors = page.anchor_many((unanchored[request.unit_ref],))
    landings = tuple(
        AnchorLanding.proposed(ref, rel, anchor, state.parent_ref, require_projected=True,
                               semantic_fingerprint=unit.fingerprint)
        for (ref, unit), anchor in zip(selected, anchors, strict=True)
    )
    return observe_memory._splice_relationship_anchors(page), landings, tuple(unanchored), refs


def land(tx: Connection, landings: tuple[AnchorLanding, ...]) -> None:
    """Install or move the identity and settle old references in the page transaction."""
    from .read import DERIVED_BEHIND

    if not tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_aliases'").fetchone():
        raise OpError(DERIVED_BEHIND, "the store is preparing unit aliases", "Retry after the owner upgrade finishes.")
    for landing in landings:
        if landing.previous is not None:
            relationships.move_unit(tx, landing.previous, landing.identity)
    located = relationships.identities_at(tx, {landing.identity.locator for landing in landings})
    added = []
    for landing in landings:
        if landing.identity.locator not in located:
            located[landing.identity.locator] = landing.identity
            added.append(landing.identity)
    relationships.register_identities(tx, tuple(added))
    aliases = tuple(
        (reference, located[landing.identity.locator].id)
        for landing in landings
        for reference in (landing.old_ref, landing.legacy_ref)
        if reference is not None
    )
    tx.executemany(
        "INSERT INTO store_unit_aliases (old_ref, unit_id) VALUES (?, ?) ON CONFLICT(old_ref) DO NOTHING",
        aliases,
    )
    tx.executemany(
        "DELETE FROM store_unit_anchor_requests WHERE unit_ref = ?",
        ((reference,) for reference, _ in aliases),
    )


def lookup_many(
    tx: Connection, references: Iterable[str], *, governed: bool = False,
) -> dict[str, relationships.UnitIdentity]:
    """Resolve this batch's alias keys through the two identity indexes.

    The result is keyed by the caller's references, whichever scheme they use. A `governed` lookup, for a
    restricted caller on a connection that holds its bound views, reaches only the units of released pages.
    """
    keys = {reference: context_refs.stored(reference) for reference in references}
    if not keys:
        return {}
    units = "released_units" if governed else trusted_views.source(tx, "store_unit_ids")
    try:
        found = {row[0]: relationships.UnitIdentity(*row[1:]) for row in tx.execute(f"""
            SELECT alias.old_ref, unit.id, unit.parent_path, unit.anchor, unit.parent_ref
            FROM json_each(?) AS wanted
            CROSS JOIN store_unit_aliases AS alias ON alias.old_ref = wanted.value
            CROSS JOIN {units} AS unit ON unit.id = alias.unit_id
        """, (json.dumps(tuple(dict.fromkeys(keys.values()))),))}
        return {reference: found[key] for reference, key in keys.items() if key in found}
    except OperationalError:
        if tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_aliases'").fetchone():
            raise
        return {}  # The reader can reach a stage-2 store before its owner migration has run.


def shadowed_refs(tx: Connection, pages: Mapping[str, set[str]]) -> dict[str, frozenset[str]]:
    """Find exact addresses that belong to an earlier occupant of a page."""
    aliases = lookup_many(tx, (ref for refs in pages.values() for ref in refs))
    return {
        path: frozenset(
            ref for ref in refs if (identity := aliases.get(ref)) is not None
            and (identity.parent_path != path or context_refs.stored(ref) != context_refs.stored(
                semantic_units._anchored_unit_ref(identity_parent(identity), identity.anchor)))
        )
        for path, refs in pages.items()
    }


def reserved_names(tx: Connection, parent: str | None, names: Iterable[str]) -> set[str]:
    """Test only the proposed names against their exact historical keys."""
    if parent is None:
        return set()
    candidates = {semantic_units._anchored_unit_ref(parent, name): name for name in names}
    return {candidates[reference] for reference in lookup_many(tx, candidates)}


@dataclass(frozen=True, slots=True)
class NameReservations:
    revision: int
    lookup: Callable[[Iterable[str]], set[str]]

    def contains(self, name: str) -> bool:
        return bool(self.lookup((name,)))

    def allocate(self, bases: Iterable[str], used: Collection[str | None]) -> list[str]:
        """Try the ordinary names and one batch of revision-specific replacements."""
        taken = set(used)
        proposed = []
        for base in bases:
            name = semantic_units.available_name(base, taken)
            proposed.append(name)
            taken.add(name)
        if not proposed:
            return []
        reserved = self.lookup(proposed)
        replacements = []
        for index, name in enumerate(proposed):
            if name not in reserved:
                continue
            replacement = semantic_units.available_name(revision_name(name, self.revision), taken)
            proposed[index] = replacement
            taken.add(replacement)
            replacements.append(replacement)
        if replacements and self.lookup(replacements):
            raise OpError(
                "DUPLICATE_SEMANTIC_ANCHOR", "an earlier unit already owns the proposed block name",
                "Choose a different block name on this page.",
            )
        return proposed


def revision_name(name: str, revision: int) -> str:
    """Give a proposed generated name a stable namespace for a committed page version."""
    digest = hashlib.sha256(f"{name}\0{revision}".encode()).hexdigest()[:12]
    return f"{name}-{digest}"


def name_reservations(root: Path, parent: str | None, revision: int) -> NameReservations:
    from . import read

    def lookup(names: Iterable[str]) -> set[str]:
        with read.snapshot(root) as snapshot:
            return reserved_names(snapshot.connection, parent, names)

    return NameReservations(revision, lookup)


def lookup(root: Path, reference: str) -> relationships.UnitIdentity | None:
    if "#" not in reference or not mode.store_mode_for_reads(root):
        return None
    from . import read

    with read.snapshot(root) as view:
        return lookup_many(view.connection, (reference,)).get(reference)


def former_refs(root: Path, path: str) -> tuple[tuple[str, str], ...]:
    """Each reference that a unit of the page `path` had before it got its anchor, with that anchor."""
    if not mode.store_mode_for_reads(root):
        return ()
    from . import read

    with read.snapshot(root) as view:
        if not view.connection.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_aliases'").fetchone():
            return ()  # as `lookup_many`: the owner migration has not run yet
        units = trusted_views.source(view.connection, "store_unit_ids")
        return tuple(view.connection.execute(f"""
            SELECT alias.old_ref, unit.anchor FROM {units} AS unit
            CROSS JOIN store_unit_aliases AS alias ON alias.unit_id = unit.id WHERE unit.parent_path = ?
        """, (path,)))


def resolve(
    document: semantic_units.SemanticUnitDocument, reference: str, identity: relationships.UnitIdentity,
    *, expected_fingerprint: str | None = None,
) -> semantic_units.SemanticUnitResolution:
    """Resolve an alias only against its current anchored unit and never against its old text."""
    parent = identity_parent(identity)
    if document.parent_ref is None or context_refs.stored(parent) != context_refs.stored(document.parent_ref):
        return semantic_units.SemanticUnitResolution(status="stale", unit_ref=reference)
    result = document.resolve_unit(
        semantic_units._anchored_unit_ref(document.parent_ref, identity.anchor),
        expected_fingerprint=expected_fingerprint,
    )
    return replace(result, unit_ref=reference, status="stale" if result.status == "missing" else result.status)


def identity_parent(identity: relationships.UnitIdentity) -> str:
    """Stage 2 keeps a null stored parent ref for pages without a stable memory id."""
    return identity.parent_ref or context_refs.vault_ref(identity.parent_path)


def hidden(reference: str) -> semantic_units.SemanticUnitResolution:
    """Answer a hidden alias with the same miss shape as an unavailable reference."""
    parent = semantic_units.fingerprint_bound_parent(reference)
    return semantic_units.SemanticUnitDocument(units=(), parent_ref=parent).resolve_unit(reference)


def _drop_figures(root: Path) -> dict[str, float | int | str]:
    """Use the current process counter or its persisted service snapshot."""
    from ..writer_lease import LeaseConfig

    now = time.time()
    source = "process"
    labels = _metric_labels(root)

    def dropped(data) -> int | None:
        if not isinstance(data, dict) or not isinstance(data.get("counters"), list):
            return None
        for item in data["counters"]:
            if (isinstance(item, dict) and item.get("name") == DROPPED_COUNTER
                    and item.get("labels") == labels and type(item.get("value")) is int):
                return item["value"]
        return None

    count = dropped(metrics.snapshot())
    if count is None:
        try:
            path = metrics.snapshot_path(LeaseConfig.from_env().state_dir)
            with path.open("r", encoding="utf-8") as snapshot:
                now = os.fstat(snapshot.fileno()).st_mtime
                count = dropped(json.load(snapshot))
            source = "service_snapshot"
        except (OSError, ValueError):
            pass
    if count is None:
        return {"dropped": "unknown"}
    return {"dropped": count, "dropped_source": source, "dropped_as_of": now}


def figures(root: Path, tx: Connection) -> dict:
    from .. import memory_refs
    from ..governance import egress

    count, oldest = tx.execute(
        "SELECT COUNT(*), min(requested_at) FROM store_unit_anchor_requests",
    ).fetchone()
    age: float | str | None = None
    if oldest is not None:
        elapsed = time.time() - oldest
        age = round(elapsed, 3) if elapsed >= 0 else "unknown"
    terminal_keys = tuple(outcome.value for outcome in Outcome if outcome is not Outcome.RETRY)
    terminal = dict(tx.execute(
        "SELECT key, CAST(value AS INTEGER) FROM store_meta "
        "WHERE key IN (SELECT value FROM json_each(?))",
        (json.dumps([_TERMINAL_COUNTER_PREFIX + name for name in terminal_keys]),),
    ))
    report = {
        "pending": count, "oldest_age_seconds": age,
        **{name: terminal.get(_TERMINAL_COUNTER_PREFIX + name, 0) for name in terminal_keys},
        **_drop_figures(root),
    }
    who = principal.effective_principal()
    if who.resolved and who.audience_id == principal.OWNER_AUDIENCE and not egress.caller_restricted(root):
        refs = dict.fromkeys(
            ref for row in tx.execute("""
                SELECT unit_ref FROM store_unit_anchor_requests
                ORDER BY next_attempt_at, requested_at, unit_ref, principal_key LIMIT 50
            """) if (ref := semantic_units.fingerprint_bound_parent(row[0]))
        )
        resolve_path = memory_refs.identifier_resolver_read_only(root, refs)
        pages = []
        for ref in refs:
            try:
                path = resolve_path(ref)
            except memory_refs.ReferenceError:
                path = None
            pages.append({"ref": ref, "path": path})
        report["pages"] = pages
    return report


def create_schema(conn: Connection) -> None:
    """Create the state in store mode without changing the collection schema."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_unit_anchor_requests (
            unit_ref TEXT NOT NULL,
            principal_key TEXT NOT NULL,
            principal_json TEXT NOT NULL,
            requested_at REAL NOT NULL,
            next_attempt_at REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            expires_at REAL,
            PRIMARY KEY (unit_ref, principal_key)
        ) STRICT
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS store_unit_anchor_requests_due
        ON store_unit_anchor_requests(next_attempt_at, requested_at, unit_ref, principal_key)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_unit_aliases (
            old_ref TEXT PRIMARY KEY NOT NULL,
            unit_id TEXT NOT NULL REFERENCES store_unit_ids(id) DEFERRABLE INITIALLY DEFERRED
        ) STRICT
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS store_unit_aliases_by_unit
        ON store_unit_aliases(unit_id)
    """)
