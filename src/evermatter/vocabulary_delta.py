"""One bounded broadcast of the vocabulary a session has not been told about.

A session that did not make a promotion learns of it from the bootstrap `new`
marker, which many sessions never read. This block tells such a session once,
where it works: in the activation packet. It lists at most `MAX_ENTRIES` entries inside
`MAX_CHARS`, each as registry, key, label, a one-line description and the parent where one exists.

Disclosure comes first. The producer takes the registries and instances the
caller is admitted to through the bootstrap's own admission path
(`contract.admission_refusal`, then `contract.history_refusal`) before it hashes,
reads or counts anything. An instance the caller cannot admit therefore changes
neither the digest, the entries, their order nor the `more` count, and a
withheld promotion is indistinguishable from none.

Delivery is recorded on the due-state emission ledger, keyed by session,
audience and vault. The ledger holds `<admitted digest>@<newest save stamp>`:
the next block lists only saves newer than the stamp, and nothing is owed while
the digest is unchanged. Nothing is recorded until a response carries the block.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import due_state, request_budget
from .vocabulary.bootstrap import one_line

if TYPE_CHECKING:
    from . import registry_history

log = logging.getLogger(__name__)

#: The ledger scope that keeps this carrier's value apart from the due-state digests.
SCOPE = "vocabulary_delta"
STAGE = f"activation.{SCOPE}"
MAX_ENTRIES = 5
MAX_CHARS = 700
_LABEL_CHARS = 48
_DESCRIPTION_CHARS = 100
#: Vaults whose last owner pass is kept; one process serves one vault, or a few in tests.
_KEPT_PASSES_MAX = 8


@dataclass(frozen=True)
class Pending:
    """A block that is owed to the caller and not yet handed over."""

    block: dict[str, Any]
    claim: str
    previous: str | None


def size(block: Mapping[str, Any]) -> int:
    """The characters a block costs, as it travels."""
    return len(json.dumps(block, ensure_ascii=False, separators=(",", ":")))


def _scopes(root: Path) -> list[str | None]:
    from .vocabulary import instances

    try:
        document = instances.configuration(root)
    except instances.AssignmentRequired:
        document = None
    return [None] if document is None else [None, *sorted(document["private"])]


def _plane(root: Path) -> tuple[Any, frozenset[str]]:
    """The compiled governance policy and the tombstone set, read once for one pass over many paths.

    Each admission check would otherwise read both again, and a read of the policy walks the
    governance tree. The plane does not move while one request runs.
    """
    from .governance import lifecycle, policy

    return policy.load(root), lifecycle.tombstoned_paths(root)


def _admitted(root: Path, plane: tuple[Any, frozenset[str]]) -> list[tuple[Any, Any]]:
    """`(spec, snapshot)` of every registry instance this caller is admitted to."""
    from .vocabulary import contract, instances, registry, registry_specs

    policy, tombstones = plane
    admitted = []
    scopes = _scopes(root)
    for base in registry_specs().values():
        if base.cross_registry:
            continue
        for scope in scopes:
            request_budget.checkpoint()
            try:
                spec = instances.select(root, base, scope)
                # Admission precedes every read: a refused instance contributes nothing.
                refusal = contract.admission_refusal(
                    root, spec, policy=policy, tombstones=tombstones
                )
                if refusal is None:
                    admitted.append((spec, registry.load(spec, root)))
            except registry.RegistryError:
                continue
    return admitted


def _digest(admitted: list[tuple[Any, Any]]) -> str:
    rows = sorted((spec.name, spec.instance_id, snapshot.effective_digest) for spec, snapshot in admitted)
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class _Pass:
    """One admission pass: the inputs it was read from (`key`), what it admitted and its digest."""

    key: tuple[Any, ...]
    admitted: list[tuple[Any, Any]]
    digest: str


_KEPT_PASSES: dict[str, _Pass] = {}
_KEPT_PASSES_LOCK = threading.Lock()


def _owner_pass_key(root: Path) -> tuple[Any, ...] | None:
    """Every input of the owner's admission pass, or None when the pass must run in full.

    It applies only where admission reads nothing but the caller: an owner with unrestricted content
    access, in a vault that assigns no registry instances. There `contract.admission_refusal` admits
    every public instance before it reads the policy, the tombstones or any page, so the pass reads
    only each registry's overlay. The key holds each overlay's identity from
    `registry.overlay_identities`, which reads it as `registry.load` trusts it. Read before the
    pass, so a write during the pass leaves a key that the next call no longer matches.
    """
    from .collection_store.connection import CollectionStoreError
    from .governance.egress import unrestricted_content_access
    from .governance.principal import effective_principal
    from .governance.raw_protection import is_owner
    from .vault import PathGuardError
    from .vocabulary import instances, registry, registry_specs

    who = effective_principal()
    if not (is_owner(who) and unrestricted_content_access(root, who)):
        return None
    try:
        if instances.configuration(root) is not None:
            return None
    except instances.AssignmentRequired:
        return None
    try:
        identities = registry.overlay_identities(
            root, (base for base in registry_specs().values() if not base.cross_registry)
        )
    except (OSError, PathGuardError, CollectionStoreError):
        # An input that cannot be read keeps the full pass, which reports it as it always has.
        return None
    return (os.path.abspath(root), identities)


def _owner_pass(root: Path, key: tuple[Any, ...] | None) -> _Pass | None:
    if key is None:
        return None
    with _KEPT_PASSES_LOCK:
        kept = _KEPT_PASSES.get(key[0])
    return kept if kept is not None and kept.key == key else None


def _keep_pass(kept: _Pass) -> None:
    with _KEPT_PASSES_LOCK:
        _KEPT_PASSES.pop(kept.key[0], None)
        while len(_KEPT_PASSES) >= _KEPT_PASSES_MAX:
            _KEPT_PASSES.pop(next(iter(_KEPT_PASSES)))
        _KEPT_PASSES[kept.key[0]] = kept


def _history_kept(root: Path, spec: Any) -> bool:
    """False when the registry has no history directory: nothing was ever kept, so nothing is owed.

    One stat spares a registry that was never saved the governed check, which walks the path twice.
    It only withholds rows: a directory that exists still passes `history_refusal` for the caller.
    """
    from . import registry_history

    try:
        registry_history.history_dir(root, spec.stem).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _additions(
    root: Path,
    admitted: list[tuple[Any, Any]],
    *,
    after: str,
    plane: tuple[Any, frozenset[str]],
    since: dt.date | None = None,
) -> list[tuple[str, str, Any]]:
    """`(stamp, registry, entry)` of the admitted additions newer than `after`, newest first."""
    from .registry_history import HistoryAdmissionRefused
    from .vocabulary import bootstrap, contract

    policy, tombstones = plane
    if since is None:
        since = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=bootstrap.NEW_WINDOW_DAYS)
    found: dict[tuple[str, str], tuple[str, Any]] = {}
    for spec, snapshot in admitted:
        request_budget.checkpoint()
        if not _history_kept(root, spec):
            continue
        if contract.history_refusal(root, spec, policy=policy, tombstones=tombstones) is not None:
            continue
        try:
            rows = bootstrap.added_entries(root, spec, snapshot, since=since, after=after)
        except HistoryAdmissionRefused:
            continue
        for stamp, key in rows:
            held = found.get((spec.name, key))
            if held is None or stamp > held[0]:
                found[(spec.name, key)] = (stamp, snapshot.entries[key])
    ordered = [(stamp, name, entry) for (name, _key), (stamp, entry) in sorted(found.items())]
    # A stable reverse sort keeps the registry and key order of saves with one stamp.
    ordered.sort(key=lambda row: row[0], reverse=True)
    return ordered


@dataclass(frozen=True)
class _KeptAdditions:
    key: tuple[Any, ...]
    histories: tuple[tuple[str, registry_history.FileVersions], ...]
    rows: tuple[tuple[str, str, Any], ...]


@dataclass
class _HistoryCache:
    kept: _KeptAdditions | None = None
    hits: int = 0
    misses: int = 0
    fallbacks: Counter[str] = field(default_factory=Counter)
    drops: Counter[str] = field(default_factory=Counter)


_HISTORY_CACHE: OrderedDict[str, _HistoryCache] = OrderedDict()
_HISTORY_LOCK = threading.Lock()


def _cache(root: Path) -> _HistoryCache:
    """The caller holds `_HISTORY_LOCK`. Bound entries and counters together."""
    key = os.path.abspath(root)
    slot = _HISTORY_CACHE.get(key)
    if slot is None:
        slot = _HISTORY_CACHE[key] = _HistoryCache()
        if len(_HISTORY_CACHE) > _KEPT_PASSES_MAX:
            _HISTORY_CACHE.popitem(last=False)
    else:
        _HISTORY_CACHE.move_to_end(key)
    return slot


def status(vault_root: Path | None = None) -> dict[str, Any]:
    """Counts for the requested vault or all of the process's retained cache slots."""
    with _HISTORY_LOCK:
        if vault_root is None:
            slots = tuple(_HISTORY_CACHE.values())
        else:
            kept = _HISTORY_CACHE.get(os.path.abspath(vault_root))
            slots = () if kept is None else (kept,)
        falls: Counter[str] = Counter()
        drops: Counter[str] = Counter()
        for slot in slots:
            falls.update(slot.fallbacks)
            drops.update(slot.drops)
        return {
            "hits": sum(slot.hits for slot in slots),
            "misses": sum(slot.misses for slot in slots),
            "fallbacks": dict(falls),
            "drops": dict(drops),
        }


def _additions_key(
    root: Path, owner_pass: tuple[Any, ...] | None, plane: tuple[Any, frozenset[str]],
    since: dt.date, digest: str,
) -> tuple[Any, ...] | None:
    from . import catalogue_read_model, find_corpus, vault
    from .governance import egress
    from .governance.principal import effective_principal

    policy, tombstones = plane
    # The unassigned owner pass proved registry admission. Only an unrestricted, empty-policy
    # read of ordinary file history can reuse its release without reopening every snapshot.
    if (owner_pass is None or policy.blocked or policy.conflicted or not vault.STAT_GENERATION_TRUSTED
            or not egress.policy_empty_without_writer(root, policy) or not find_corpus.store_serves(root)):
        return None
    who = effective_principal()
    if who.authorization_session_id is not None or who.verified_authorization_session is not None:
        return None
    floor = catalogue_read_model.component(egress.content_admission(root, who))
    if floor is None:
        return None
    return (who.audience_id, who.purpose, who.surface, who.issuer_family, floor,
            policy.fingerprint, tombstones, owner_pass, since, digest)


def _history_inputs(root: Path, admitted: list[tuple[Any, Any]]) -> tuple[tuple[str, registry_history.FileVersions], ...] | None:
    from . import document_containers, registry_history, reserved_paths
    from .collection_store import ownership
    from .governance import raw_protection
    from .vault_store import read

    if document_containers._OVERLAY.get():
        return None
    histories = registry_history.kept_file_versions(root, sorted({spec.stem for spec, _ in admitted}))
    if histories is None:
        return None
    companions = []
    for stem, versions in histories:
        if not versions:
            continue
        directory = registry_history.history_dir(root, stem).relative_to(root).as_posix()
        # A collection or container can make an unchanged file read a live dependency.
        if (ownership.relevant(directory, ancestors=True) or document_containers.in_payload_tree(directory)
                or raw_protection.marked(directory) or reserved_paths.open_spelling(directory) != directory
                or any(reserved_paths.open_spelling(name) != name for name, _ in versions)):
            return None
        companions.append(document_containers.claim_page_path(directory))
        companions.extend(document_containers.claim_page_path(f"{directory}/{name}") for name, _ in versions)
    if companions:
        owned = read.owned_as_pages(root, companions)
        canonically_held = [path for path in companions if owned[path]]
        if canonically_held:
            with read.snapshot(root) as view:
                if view.page_metas(canonically_held):
                    return None
        for path in companions:
            if owned[path]:
                continue
            try:
                reserved_paths.inspect_generic_path(root, path)
            except reserved_paths.ReservedPathLeafError as error:
                if error.code == "MISSING":
                    continue
            return None
    return histories


def _rows_for_request(
    root: Path, admitted: list[tuple[Any, Any]], digest: str, *, after: str,
    owner_pass: tuple[Any, ...] | None, plane: tuple[Any, frozenset[str]],
) -> list[tuple[str, str, Any]]:
    import sqlite3

    from . import catalogue_read_model, held_fs, registry_history, vault
    from .collection_store.connection import CollectionStoreError
    from .vocabulary.bootstrap import NEW_WINDOW_DAYS

    mode = catalogue_read_model.mode()
    if mode == catalogue_read_model.OFF:
        return _additions(root, admitted, after=after, plane=plane)
    since = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=NEW_WINDOW_DAYS)
    try:
        key = _additions_key(root, owner_pass, plane, since, digest)
        histories = _history_inputs(root, admitted) if key is not None else None
    except (OSError, sqlite3.Error, held_fs.HeldFsError, CollectionStoreError, vault.PathGuardError):
        key, histories = None, None
    if key is None or histories is None:
        with _HISTORY_LOCK:
            _cache(root).fallbacks["unkeyed" if key is None else "unproved_history"] += 1
        return _additions(root, admitted, after=after, plane=plane, since=since)
    with _HISTORY_LOCK:
        slot = _cache(root)
        kept = slot.kept
        if kept is not None and (kept.key != key or kept.histories != histories):
            slot.drops["key_changed" if kept.key != key else "history_changed"] += 1
            kept = slot.kept = None
        if kept is None:
            slot.misses += 1
        else:
            slot.hits += 1
    if kept is None:
        with registry_history.observing_version_reads() as observed:
            rows = _additions(root, admitted, after="", plane=plane, since=since)
        kept = _KeptAdditions(key, histories, tuple(rows))
        counts = Counter(spec.stem for spec, _ in admitted)
        complete = all(
            observed.get((root, stem), []) == [versions] * counts[stem] if versions
            else not any(observed.get((root, stem), ()))
            for stem, versions in histories
        )
        with _HISTORY_LOCK:
            slot = _cache(root)
            if complete:
                slot.kept = kept
            else:
                slot.fallbacks["unproved_read"] += 1
    served = [row for row in kept.rows if row[0] > after]
    if mode == catalogue_read_model.PARITY:
        today = _additions(root, admitted, after=after, plane=plane, since=since)
        if served != today:
            catalogue_read_model.record_difference(root, SCOPE, [(len(served), len(today))])
        return today
    return served


def _wire(name: str, entry: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"registry": name, "key": entry.key, "label": one_line(entry.label or entry.key, _LABEL_CHARS)}
    description = one_line(entry.description or entry.guidance, _DESCRIPTION_CHARS)
    if description:
        out["description"] = description
    if entry.parent:
        out["parent"] = entry.parent
    return out


def _fit(rows: list[tuple[str, str, Any]], limit: int) -> dict[str, Any] | None:
    """The newest whole entries that fit `limit`, with a count of the admitted rest."""
    block: dict[str, Any] | None = None
    entries: list[dict[str, Any]] = []
    for _stamp, name, entry in rows[:MAX_ENTRIES]:
        entries = [*entries, _wire(name, entry)]
        trial: dict[str, Any] = {"entries": entries}
        if len(rows) > len(entries):
            trial["more"] = len(rows) - len(entries)
        if size(trial) > limit:
            break
        block = trial
    return block


def pending(vault_root: Path, *, session: str | None = None, limit: int = MAX_CHARS) -> Pending | None:
    """What this caller's conversation is owed, or None.

    Nothing is recorded for a block: `deliver` records it once a response carries it. The one thing
    recorded here is a digest change that owes nothing, so the next call is a compare, not a read.
    """
    root = Path(vault_root)
    if due_state.conversation_session(session) is None:
        return None
    key = _owner_pass_key(root)
    kept = _owner_pass(root, key)
    plane = None
    if kept is None:
        plane = _plane(root)
        admitted = _admitted(root, plane)
        kept = _Pass(key or (), admitted, _digest(admitted))
        if key is not None:
            _keep_pass(kept)
    admitted, digest = kept.admitted, kept.digest
    previous = due_state.acknowledged(SCOPE, vault_root=root, session=session)
    held_digest, _, through = (previous or "").partition("@")
    if held_digest == digest:
        return None
    rows = _rows_for_request(root, admitted, digest, after=through, owner_pass=key, plane=plane or _plane(root))
    claim = f"{digest}@{rows[0][0] if rows else through}"
    block = _fit(rows, min(limit, MAX_CHARS)) if rows else None
    if block is not None:
        return Pending(block, claim, previous)
    if not rows or limit >= MAX_CHARS:
        # Nothing to say, or an entry no block could ever hold: record the digest so the next call is a compare.
        request_budget.checkpoint()
        due_state.claim(SCOPE, claim, previous=previous, vault_root=root, session=session)
    return None


def deliver(owed: Pending, vault_root: Path, *, session: str | None = None) -> dict[str, Any] | None:
    """The block, only for the call that records its delivery."""
    recorded = due_state.claim(SCOPE, owed.claim, previous=owed.previous, vault_root=Path(vault_root), session=session)
    return owed.block if recorded else None


def _suggestions_off() -> bool:
    from . import envelope

    return envelope.active().get("structural_suggestions") == "off"


def for_packet(
    vault_root: Path, packet: dict[str, Any], *, session: str | None = None,
    after_release: list[Callable[[dict[str, Any]], None]] | None = None,
) -> None:
    """Attach the owed block to an activation packet, counted inside its `limit_chars`. Never raises."""
    try:
        if (packet.get("abstention") or {}).get("reason") == "disabled" or _suggestions_off():
            return
        budget = packet.get("budget") or {}
        used = int(budget.get("used_chars") or 0)
        room = int(budget.get("limit_chars") or 0) - used
        if room <= 0:
            return
        owed = None
        # Held back, not only a start threshold: this read runs after the compile releases its holds, so
        # nothing else keeps time for delivery.
        with request_budget.optional_read(
            STAGE, reserve=request_budget.ACTIVATION_STAGE_RESERVE_SECONDS,
        ) as run:
            if run:
                candidate = pending(vault_root, session=session, limit=room)
                request_budget.checkpoint()
                owed = candidate
        if owed is None or (after_release is None and deliver(owed, vault_root, session=session) is None):
            return
        from . import context_views

        charge = size(owed.block)
        packet["vocabulary_delta"] = owed.block
        context_views.count_attached(packet, charge)
        if after_release is not None:
            def finish(released: dict[str, Any]) -> None:
                if released.get("vocabulary_delta") and deliver(owed, vault_root, session=session) is not None:
                    return
                released.pop("vocabulary_delta", None)
                context_views.count_attached(released, -charge)

            after_release.append(finish)
    except Exception:  # noqa: BLE001 - optional guidance never breaks an activation
        log.debug("vocabulary delta unavailable (non-fatal)", exc_info=True)
        packet.pop("vocabulary_delta", None)
