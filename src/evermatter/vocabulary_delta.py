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

A client over stateless HTTP may name no conversation at all. Its continuity token then holds the
same value in place of the ledger (`attest`), as it does for the capture policy. A forged value only
withholds the notice from its own holder.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import due_state, request_budget
from .vocabulary.bootstrap import one_line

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
    """A block that is owed to the caller and not yet handed over, or None for a change that has nothing to say."""

    block: dict[str, Any] | None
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


def _history_kept(directory: Path) -> bool:
    """Whether the history path might contain saved versions.

    Only absence skips the governed checks. Other errors still go through them.
    """
    try:
        directory.lstat()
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
) -> list[tuple[str, str, Any]]:
    """`(stamp, registry, entry)` of the admitted additions newer than `after`, newest first.

    Read per call and never kept between calls: whether a caller may read a registry's history
    follows its audience, declared purpose, authorization session and the policy, so rows read for
    one caller are not another's.
    """
    from . import registry_history
    from .vocabulary import bootstrap, contract

    if not admitted:
        return []
    request_budget.checkpoint()
    history = registry_history.history_dir(root, "")
    # One fresh miss covers every registry. Present history still needs per-registry admission.
    if not _history_kept(history):
        return []
    policy, tombstones = plane
    since = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=bootstrap.NEW_WINDOW_DAYS)
    found: dict[tuple[str, str], tuple[str, Any]] = {}
    for spec, snapshot in admitted:
        request_budget.checkpoint()
        if not _history_kept(history / spec.stem):
            continue
        if contract.history_refusal(root, spec, policy=policy, tombstones=tombstones) is not None:
            continue
        try:
            rows = bootstrap.added_entries(root, spec, snapshot, since=since, after=after)
        except registry_history.HistoryAdmissionRefused:
            continue
        for stamp, key in rows:
            held = found.get((spec.name, key))
            if held is None or stamp > held[0]:
                found[(spec.name, key)] = (stamp, snapshot.entries[key])
    ordered = [(stamp, name, entry) for (name, _key), (stamp, entry) in sorted(found.items())]
    # A stable reverse sort keeps the registry and key order of saves with one stamp.
    ordered.sort(key=lambda row: row[0], reverse=True)
    return ordered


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


#: The longest value that a token may bring back: a digest, `@` and a save stamp.
_TOLD_CHARS = 160


def told(vault_root: Path, *, session: str | None = None, continuity: str | None = None) -> str | None:
    """What this caller's conversation was last told, from the ledger, or from its token when it names no conversation."""
    if not due_state.unnamed_conversation(session):
        return due_state.acknowledged(SCOPE, vault_root=Path(vault_root), session=session)
    from . import working_set_runtime

    value = (working_set_runtime.decode_continuity(continuity) or {}).get(SCOPE)
    sound = isinstance(value, str) and value.isascii() and value.isprintable() and "@" in value
    return value if sound and len(value) <= _TOLD_CHARS else None


def reachable(session: str | None = None) -> bool:
    """Whether anything can remember what this caller was told: a conversation's name, or the token of an MCP call."""
    return due_state.conversation_session(session) is not None or due_state.unnamed_conversation(session)


def claim(value: str, *, previous: str | None, vault_root: Path, session: str | None = None) -> bool:
    """Record that this conversation is told `value`. The token of a caller without a name records it by itself."""
    return due_state.unnamed_conversation(session) or due_state.claim(
        SCOPE, value, previous=previous, vault_root=Path(vault_root), session=session)


def attest(
    packet: dict[str, Any], value: str | None, *, session: str | None = None, continuity: str | None = None,
) -> None:
    """Let the packet's token say what its holder was told: `value`, or what the request's token said before.

    Only for a caller that names no conversation. Runs after the token is minted. A reply that then leaves the block
    out takes the field back (`working_set_runtime.without_attestations`). Never raises.
    """
    try:
        token = packet.get("continuity")
        if not isinstance(token, str) or not token or not due_state.unnamed_conversation(session):
            return
        from . import working_set_runtime

        value = value or told(Path(), session=session, continuity=continuity)
        if value:
            packet["continuity"] = working_set_runtime.with_capture_policy(token, value, SCOPE)
    except Exception:  # noqa: BLE001 - optional guidance never breaks an activation
        log.debug("vocabulary delta unavailable (non-fatal)", exc_info=True)


def pending(
    vault_root: Path, *, session: str | None = None, limit: int = MAX_CHARS, continuity: str | None = None,
) -> Pending | None:
    """What this caller's conversation is owed, or None.

    Nothing is recorded for a block: `deliver` records it once a response carries it. The one thing
    recorded here is a digest change that owes nothing, so the next call is a compare, not a read.
    """
    root = Path(vault_root)
    if not reachable(session):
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
    previous = told(root, session=session, continuity=continuity)
    held_digest, _, through = (previous or "").partition("@")
    if held_digest == digest:
        return None
    rows = _additions(root, admitted, after=through, plane=plane or _plane(root))
    value = f"{digest}@{rows[0][0] if rows else through}"
    block = _fit(rows, min(limit, MAX_CHARS)) if rows else None
    if block is not None:
        return Pending(block, value, previous)
    if not rows or limit >= MAX_CHARS:
        # Nothing to say, or an entry no block could ever hold: record the digest so the next call is a compare.
        request_budget.checkpoint()
        if claim(value, previous=previous, vault_root=root, session=session):
            return Pending(None, value, previous)
    return None


def deliver(owed: Pending, vault_root: Path, *, session: str | None = None) -> dict[str, Any] | None:
    """The block, only for the call that records its delivery."""
    recorded = claim(owed.claim, previous=owed.previous, vault_root=vault_root, session=session)
    return owed.block if recorded else None


def _suggestions_off() -> bool:
    from . import envelope

    return envelope.active().get("structural_suggestions") == "off"


#: The deliveries of a reply that may still leave the block out, or None when the release fixes the reply.
_HELD: ContextVar[list[Callable[[dict[str, Any]], None]] | None] = ContextVar("evermatter_vocabulary_held", default=None)


@contextmanager
def held(active: bool = True) -> Iterator[list[Callable[[dict[str, Any]], None]]]:
    """Hold this call's deliveries: the caller runs each on the packet that its reply delivers, or drops them."""
    deliveries: list[Callable[[dict[str, Any]], None]] = []
    token = _HELD.set(deliveries if active else None)
    try:
        yield deliveries
    finally:
        _HELD.reset(token)


def holding() -> list[Callable[[dict[str, Any]], None]] | None:
    """The deliveries that this call holds (``held``), or None when nothing runs after the release."""
    return _HELD.get()


def delivery(record: Callable[[], bool], charge: int) -> Callable[[dict[str, Any]], None]:
    """What a caller runs on the packet that its reply delivers: `record` the block when the packet still holds it, and
    take out one that the packet lost or that could not be recorded."""
    from . import context_views, working_set_runtime

    def finish(released: dict[str, Any]) -> None:
        if released.get("vocabulary_delta") and record():
            return
        released.pop("vocabulary_delta", None)
        context_views.count_attached(released, -charge)
        if isinstance(released.get("continuity"), str):
            released["continuity"] = working_set_runtime.without_attestations(released["continuity"], [SCOPE])

    return finish


def for_packet(
    vault_root: Path, packet: dict[str, Any], *, session: str | None = None,
    after_release: list[Callable[[dict[str, Any]], None]] | None = None, continuity: str | None = None,
) -> str | None:
    """Attach the owed block to an activation packet, counted inside its `limit_chars`. Never raises.

    Returns what the conversation has then been told, for `attest`, or None when nothing changed.
    """
    if (seam := holding()) is not None:
        # The seam's fit comes after the release, so it decides last whether the reply holds the block.
        after_release = seam
    try:
        if (packet.get("abstention") or {}).get("reason") == "disabled" or _suggestions_off():
            return None
        budget = packet.get("budget") or {}
        used = int(budget.get("used_chars") or 0)
        room = int(budget.get("limit_chars") or 0) - used
        if room <= 0:
            return None
        owed = None
        # Held back, not only a start threshold: this read runs after the compile releases its holds, so
        # nothing else keeps time for delivery.
        with request_budget.optional_read(
            STAGE, reserve=request_budget.ACTIVATION_STAGE_RESERVE_SECONDS,
        ) as run:
            if run:
                candidate = pending(vault_root, session=session, limit=room, continuity=continuity)
                request_budget.checkpoint()
                owed = candidate
        if owed is None or owed.block is None:
            return owed and owed.claim
        if after_release is None and deliver(owed, vault_root, session=session) is None:
            return None
        from . import context_views

        charge = size(owed.block)
        packet["vocabulary_delta"] = owed.block
        context_views.count_attached(packet, charge)
        if after_release is not None:
            after_release.append(
                delivery(lambda: deliver(owed, vault_root, session=session) is not None, charge))
        return owed.claim
    except Exception:  # noqa: BLE001 - optional guidance never breaks an activation
        log.debug("vocabulary delta unavailable (non-fatal)", exc_info=True)
        packet.pop("vocabulary_delta", None)
        return None
