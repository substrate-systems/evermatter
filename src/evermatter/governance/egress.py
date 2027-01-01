"""The release plane: disclosure ladder, per-level projector, decision annotation.

This module is the *only* path from a retrieval candidate (hit, page, pack
element, semantic unit) to a wire dict. Design decisions D2/D3/D4.

Three states, checked in this order at every entry point — the contract the
kernel's `decide_paths` documents and this module must mirror at each call
site, because `membership.evaluate` + `decisions.decide` are invoked directly
here (the `decide_paths` facade takes no grants parameter and cannot carry the
per-request decision memo):

1. `policy.empty` — no `_Governance/` configured. The open fast path: hand the
   candidates back untouched, parse nothing, open no sidecar. This is what
   keeps the latency gate flat for ungoverned vaults.
2. `policy.blocked` — a cold-start compile refusal (a conflicted-copy sibling,
   or a compile error) with no prior good policy to fall back on. The
   fail-closed floor: EVERYTHING withholdable is withheld at `DISCLOSURE_MIN`,
   which is L0 and therefore silent. Never, ever fall through to (1): a
   refused compile is not "no governance at all".
3. Otherwise, decide per item normally.

An unresolved-but-expected principal (`RequestPrincipal.resolved is False`) is
treated exactly like (2) for the same reason: identity that should have
resolved and did not must not reach the open path.
"""

from __future__ import annotations

import ast
import bisect
import codecs
import copy
import enum
import functools
import hashlib
import html
import inspect
import json
import logging
import mimetypes
import operator
import os
import posixpath
import re
import sqlite3
import textwrap
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload
from urllib.parse import parse_qs, unquote, urlsplit

from .. import (
    access,
    activation_result,
    call_spans,
    capture_metadata,
    context_refs,
    find_corpus,
    held_fs,
    item_keys,
    media_types,
    memory_refs,
    obsidian_links,
    originals,
    read_door,
    recall_delivery,
    request_budget,
    reserved_paths,
    state_paths,
    vault,
)
from ..collection_store.preview import (
    Batch,
    bound_writer,
    canonical_read,
    note_checked_hash,
    owner_notice_paths,
    projection_decision,
    unserved_notice_path,
)
from ..find_types import Hit, SemanticUnitHit
from ..kbdir import managed_form, managed_join, managed_root_rel, managed_split, stays_in_vault
from ..plan_row_release import PagesWithPlanRows, PlanRowRelease
from ..published_admission import (
    Admission,
    AdmittedPredicate,
    admission_of,
    announce,
    deciding,
    request_decisions,
)
from . import (
    admission_memo,
    artifact_census,
    authorization_custody,
    authorization_session_authority,
    authorization_session_lifecycle,
    bridges,
    connector_boundary,
    kept_secrets,
    lifecycle,
    raw_protection,
    receipts,
    scrubber,
    store,
    tokens,
)
from . import membership as membership_module
from . import policy as policy_module
from .decisions import Decision, decide
from .decisions import _meet_decisions as _meet_decisions
from .policy import DISCLOSURE_MAX, DISCLOSURE_MIN, Policy
from .principal import (
    OWNER_AUDIENCE,
    RequestPrincipal,
    current_principal,
    effective_principal,
    invocation_served,
    request_scope,
)

if TYPE_CHECKING:
    from ..working_set import IntentResolution

log = logging.getLogger(__name__)
_PROFILE_FIT_SOURCE = object()


@dataclass
class _ProfileFitRelease:
    purpose: str | None
    deliveries: list[Callable[[dict[str, Any]], None]] = field(default_factory=list)
    observe: Callable[[Any, BaseException | None], None] | None = None


def _profile_fit_release(vault_root: Path) -> _ProfileFitRelease | None:
    invocation = invocation_served()
    return invocation.get((_PROFILE_FIT_SOURCE, vault_root)) if invocation is not None else None


def profile_fit_deliveries(vault_root: Path) -> list[Callable[[dict[str, Any]], None]] | None:
    """Once-only notices wait when dispatch still has to authorize the fitted reply."""
    release = _profile_fit_release(vault_root)
    return release.deliveries if release is not None else None


def defer_activation_observation(
    vault_root: Path, observe: Callable[[Any, BaseException | None], None],
) -> bool:
    if (queue := recall_delivery.holding()) is not None:
        queue.observe(observe)
        return True
    release = _profile_fit_release(vault_root)
    if release is None:
        return False
    release.observe = observe
    return True


class SelectorCoverageError(RuntimeError):
    """An invocation selector has no release/tombstone adapter.

    The direct classifier keeps raising this hard coverage failure. Dispatch
    seams may recognize the type only to acquire mutation authority first and
    then translate it into a content-free refusal before the leaf executes.
    """


class ReceiptUnavailableError(RuntimeError):
    """Publicly safe failure when a governed representation lacks evidence."""

    def __init__(self) -> None:
        super().__init__("GOVERNANCE_RECEIPT_UNAVAILABLE: retry the request")


class AuthorizationSessionDecisionUnavailable(RuntimeError):
    """Content-free refusal when verified session state cannot be rechecked."""

    def __init__(self) -> None:
        super().__init__("AUTHORIZATION_SESSION_UNAVAILABLE")


@dataclass
class DisclosureOutcome:
    """A content-free decision made while shaping one boundary response."""

    value: dict[str, Any]


@dataclass
class _DisclosureBatch:
    """One invocation's receipt dimensions and ordered canonical row hashes.

    This is evidence for decisions already made, never an authorization cache.
    Only canonical inspection produces batches; direct text releases stay scalar.
    """

    value: dict[str, Any]
    content_hashes: list[str]


@dataclass
class DisclosureCollector:
    vault_root: Path
    boundary_id: str
    command_name: str
    outcomes: list[DisclosureOutcome | _DisclosureBatch] = field(default_factory=list)
    path_outcomes: set[tuple[str, str, int | None]] = field(default_factory=set)
    credential_redactions: int = 0
    credential_principal: str | None = None
    credential_purpose: str | None = None
    #: A collector that nothing emits (`disclosure_boundary(sink=True)`): a decision made inside it records no outcome.
    sink: bool = False
    #: Whether each decided principal is restricted (`caller_restricted`), asked once per boundary; a failed ask is True.
    restricted_by_principal: dict[RequestPrincipal, bool] = field(default_factory=dict)
    #: Whether the deployment sends candidate pages to an API model (`_api_placement`), read once per boundary.
    api_placement: bool | None = None
    #: The ref of the page that was asked for, by its path. The read door sets it, because its filter meets that page as
    #: one path among others. `annotate_page` gives the ref to the worker's receipt.
    refs: dict[str, str] = field(default_factory=dict)

    def discard_release_outcomes(self) -> None:
        """Keep withheld outcomes and credential redactions for a rejected whole reply."""
        released = ("released", "release_authorized")  # Closed decisions from the disclosure receipt protocol.
        self.outcomes[:] = [outcome for outcome in self.outcomes if outcome.value.get("decision") not in released]
        self.path_outcomes = {outcome for outcome in self.path_outcomes if outcome[1] not in released}

    def adopt(self, earlier: DisclosureCollector) -> None:
        """Take the decisions of an earlier boundary of this command that nothing emitted, before this one decides any.

        For a command that decides in two steps with other work between them, which must stay out of its receipt: a
        save's reading before the save runs, and its reply after.
        """
        if earlier.vault_root != self.vault_root or earlier.command_name != self.command_name or earlier.sink:
            raise RuntimeError("a disclosure boundary can adopt only an unemitted boundary of its own vault and command")
        self.outcomes[:0] = earlier.outcomes
        self.path_outcomes |= earlier.path_outcomes
        self.credential_redactions += earlier.credential_redactions
        self.credential_principal = self.credential_principal or earlier.credential_principal
        self.credential_purpose = self.credential_purpose or earlier.credential_purpose


def _published_paths(entries: Any, field_name: str) -> set[str] | None:
    if not isinstance(entries, list):
        return None
    paths: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            return None
        path = entry.get(field_name)
        if not isinstance(path, str) or not path:
            return None
        # A canonical item reference needs its producer's row identity, not a file path.
        if context_refs.parse_ref(path) is not None:
            return None
        paths.add(path)
    return paths


def _packet_publications(packet: Any) -> set[str] | None:
    """Read selected subjects from the fixed working-set response fields."""
    if not isinstance(packet, Mapping) or "abstained" not in packet:
        return None
    # Pointers do not carry their producer's authored-page/canonical-item basis.
    if packet.get("pointers"):
        return None
    # A map block lists catalogue entries without a per-page basis: the count stays unknown, never zero.
    if "map" in packet:
        return None
    paths: set[str] = set()
    # These are packet schema blocks, not customer-defined roles or meanings.
    for block in ("anchors", "related", "recent_context", "current_state", "units"):
        entries = packet.get(block, [])
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if not isinstance(entry, Mapping):
                return None
            if block == "units":
                provenance = entry.get("provenance")
                if not isinstance(provenance, Mapping):
                    return None
                # `planning` is this producer's fixed class, not a customer role.
                if provenance.get("source") == "planning":
                    if entry.get("ref") == provenance.get("path"):
                        return None  # A filing-home fallback loses the individual item basis.
                    key = "ref"
                else:
                    entry = provenance
                    key = "path"
            else:
                # `plan` is the catalogue producer's fixed item class; path is its filing home.
                key = "ref" if block != "current_state" and entry.get("kind") == "plan" else "path"
                if key == "ref" and entry.get("ref") == entry.get("path"):
                    return None  # A filing-home fallback loses the individual item basis.
            selected = _published_paths([entry], key)
            if selected is None:
                return None
            paths.update(selected)
    return paths


def released_item_count(collector: DisclosureCollector, result: Any) -> int | None:
    """Count terminal publication, never admission probes or receipt decisions.

    Unsupported representations keep their count unknown. Canonical store rows
    can share a file path, and these projections do not retain their identity.
    """
    # These command names and response fields belong to the fixed public tool schema.
    if collector.command_name not in {"ask_memory", "activate_context", "read_memory"}:
        return None
    from ..collection_store import authority
    from ..collection_store.preview import bound_writer

    if bound_writer(collector.vault_root) is not None:
        return None
    try:
        authority.marker_path(collector.vault_root).stat()
    except FileNotFoundError:
        pass
    except OSError:
        return None
    else:
        # A mixed store may publish rows whose identity the packet index already discarded.
        return None
    if collector.command_name == "activate_context":
        paths = _packet_publications(result)
    elif collector.command_name == "read_memory":
        paths = _published_paths([result], "path")
    else:
        if isinstance(result, Mapping):
            # Rich packs publish additional subjects without a complete retained basis.
            if result.get("pack") or result.get("working_set"):
                return None
            result = result.get("hits")
        if not isinstance(result, list):
            return None
        paths = set()
        for hit in result:
            if not isinstance(hit, Mapping):
                return None
            key = "parent_path" if hit.get("result_type") == "semantic_unit" else "path"
            selected = _published_paths([hit], key)
            if selected is None:
                return None
            paths.update(selected)
    return None if paths is None else len(paths)


_DISCLOSURE_COLLECTOR: ContextVar[DisclosureCollector | None] = ContextVar(
    "exomem_disclosure_collector", default=None
)
_CHECKING_CANDIDATES: ContextVar[DisclosureCollector | None] = ContextVar("checking_candidates", default=None)
_DECIDED_SLOTS: ContextVar[tuple[tuple[tuple[str | int, ...], str], ...]] = ContextVar("decided_slots", default=())
_DISCLOSURE_BOUNDARY_OWNERS: ContextVar[tuple[bool, ...]] = ContextVar(
    "exomem_disclosure_boundary_owners", default=()
)


@dataclass
class _DisclosureRetry:
    vault_root: Path
    parent: DisclosureCollector | None
    boundary_id: str
    credential_committed: bool = False

    def mark_credential_committed(self) -> None:
        self.credential_committed = True


_DISCLOSURE_RETRY: ContextVar[_DisclosureRetry | None] = ContextVar("disclosure_retry", default=None)


@contextmanager
def disclosure_retry_scope(vault_root: Path) -> Iterator[None]:
    """Retain one boundary identity and committed audit across internal rereads."""
    token = _DISCLOSURE_RETRY.set(_DisclosureRetry(vault_root, _collector(), uuid.uuid4().hex))
    try:
        yield
    finally:
        _DISCLOSURE_RETRY.reset(token)


@contextmanager
def disclosure_boundary(
    vault_root: Path, command_name: str, *, join_existing: bool = False, sink: bool = False,
):
    """Collect one command's decisions and emit only on its success.

    Nested commands own separate receipts unless their caller explicitly opts
    into the active command's same-vault collector. A `sink` boundary is one
    whose collector no caller emits: it only keeps its decisions out of the
    enclosing command's receipt, so it records none and hashes no page.
    """
    existing = _collector()
    root = Path(vault_root)
    if join_existing and existing is not None and existing.vault_root != root:
        raise RuntimeError("nested disclosure boundary cannot use a different vault")
    owns_collector = not (join_existing and existing is not None)
    collector = existing
    if owns_collector:
        retry = _DISCLOSURE_RETRY.get()
        boundary_id = (
            retry.boundary_id if retry is not None and retry.vault_root == root and retry.parent is existing and not sink
            else uuid.uuid4().hex
        )
        collector = DisclosureCollector(root, boundary_id, command_name, sink=sink)
    token = _DISCLOSURE_COLLECTOR.set(collector) if owns_collector else None
    owners = _DISCLOSURE_BOUNDARY_OWNERS.set((*_DISCLOSURE_BOUNDARY_OWNERS.get(), owns_collector))
    try:
        yield collector
    finally:
        _DISCLOSURE_BOUNDARY_OWNERS.reset(owners)
        if token is not None:
            _DISCLOSURE_COLLECTOR.reset(token)


def _collector() -> DisclosureCollector | None:
    return _DISCLOSURE_COLLECTOR.get()


@contextmanager
def checking_candidates() -> Iterator[None]:
    """Keep refusals now and let the packet guard record releases in this boundary."""
    token = _CHECKING_CANDIDATES.set(_collector())
    try:
        yield
    finally:
        _CHECKING_CANDIDATES.reset(token)


@contextmanager
def decided_slots(slots: Iterable[tuple[tuple[str | int, ...], str]]) -> Iterator[None]:
    """Filter a reply whose caller already decided the path in each of these members, named by their location.

    For the read door: a store reply that another process built carries no canonical evidence of these members, which
    the worker's own reply does (`metadata_references`). The same path in any other member is decided as always."""
    token = _DECIDED_SLOTS.set(tuple(slots))
    try:
        yield
    finally:
        _DECIDED_SLOTS.reset(token)


@contextmanager
def decide_without_receipt(vault_root: Path) -> Iterator[None]:
    """Decide as the request would, but record no outcome and claim no path outcome.

    For a lookup that releases nothing, such as resolving a title to a page. A receipt row claims its
    path once, so a lookup's row would be the one kept and would hide the page's own, later release row
    with its hash, size and ref. A nested canonical read joins the same sink.
    """
    with disclosure_boundary(vault_root, "decision_only", sink=True):
        yield


def _record_outcome(value: Mapping[str, Any]) -> None:
    collector = _collector()
    if collector is None or collector.sink:
        return
    collector.outcomes.append(DisclosureOutcome(dict(value)))


def _claim_path_outcome(
    collector: DisclosureCollector, identity: str, outcome: str, level: int | None,
) -> bool:
    if collector.sink:
        return False
    key = (identity, outcome, level)
    if key in collector.path_outcomes:
        return False
    collector.path_outcomes.add(key)
    return True


def record_direct_text_release(
    text: str,
    *,
    stable_ref: str,
    representation: str,
    principal: RequestPrincipal | None = None,
    authorization: Mapping[str, Any] | None = None,
) -> None:
    """Record the exact bounded text that crossed a direct-read boundary."""
    if representation not in {"page_body", "semantic_unit_span"}:
        raise ValueError("invalid direct text representation")
    who = principal if principal is not None else effective_principal()
    raw = text.encode("utf-8")
    value = {
        key: item
        for key, item in (authorization or {}).items()
        if key
        in {
            "level",
            "purpose",
            "policy_fingerprint",
            "confirmation",
            "scope_ids",
            "scope_label_digests",
            "release_grant_id",
            "release_dependency_digest",
        }
    }
    collector = _collector()
    if collector is not None:
        value["command"] = collector.command_name
    value.update(
        {
            "decision": "released",
            "ref": stable_ref,
            "content_hash": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "representation": representation,
            "principal": who.audience_id,
            "audience": who.audience_id,
        }
    )
    _record_outcome(value)


def _record_credential_block(count: int = 1) -> None:
    collector = _collector()
    if collector is not None:
        collector.credential_redactions += count
        principal = effective_principal().audience_id
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", principal):
            collector.credential_principal = principal
        purpose = effective_principal().purpose
        if purpose and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", purpose):
            collector.credential_purpose = purpose


def _record_blocked_outcome(audience: str) -> None:
    value: dict[str, Any] = {"decision": "blocked"}
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", audience):
        value["audience"] = audience
        value["principal"] = audience
    collector = _collector()
    if collector is not None:
        value["command"] = collector.command_name
    purpose = effective_principal().purpose
    if purpose and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", purpose):
        value["purpose"] = purpose
    _record_outcome(value)


def _decision_receipt_dimensions(
    vault_root: Path,
    *,
    decision: Decision | None,
    policy: Policy,
    audience: str,
    outcome: str,
    purpose: str | None = None,
    purpose_is_bound: bool = False,
) -> dict[str, Any]:
    """Project current decision dimensions without carrying a path or title."""
    value: dict[str, Any] = {"decision": outcome}
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", audience):
        value["audience"] = audience
        value["principal"] = audience
    collector = _collector()
    if collector is not None:
        value["command"] = collector.command_name
    declared_purpose = (
        purpose if purpose_is_bound else _declared_purpose(vault_root, effective_principal(), purpose)
    )
    if declared_purpose and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", declared_purpose):
        value["purpose"] = declared_purpose
    if decision is not None:
        value["level"] = decision.level
        if re.fullmatch(r"[0-9a-f]{64}", policy.fingerprint):
            value["policy_fingerprint"] = policy.fingerprint
        if decision.scope_ids:
            value["scope_ids"] = list(decision.scope_ids)
            labels = [
                policy.scopes[scope_id].name
                for scope_id in decision.scope_ids
                if scope_id in policy.scopes and policy.scopes[scope_id].name
            ]
            if labels:
                value["scope_label_digests"] = [
                    receipts.label_digest(vault_root, label) for label in labels
                ]
        value["confirmation"] = "none"
        if decision.release_grant_id is not None:
            value["release_grant_id"] = decision.release_grant_id
        if decision.release_dependency_digest is not None:
            value["release_dependency_digest"] = decision.release_dependency_digest
    return value


def _receipt_ordinary_path(vault_root: Path, rel_path: str) -> bool:
    """Whether no per-path rule treats this path specially: the tests a receipt and a published verdict share.

    It reads the path and the process state alone, never a cache, the store or the page's bytes.
    """
    from .. import document_containers
    from ..collection_store import ownership

    # `ownership.relevant`, not `owned`: a layer page can become store-owned with no byte change, and `owned`
    # needs a store read. Do not merge this with the `owned` test of `release_level_for` (design D2).
    return not (raw_protection.floored(rel_path) or document_containers.in_payload_tree(rel_path)
                or ownership.relevant(rel_path) or bound_writer(vault_root) is not None)


def _api_placement(vault_root: Path) -> bool:
    """Whether a context-fit or method-fit configuration places its judgment on an API model.

    It reads each configuration through `context_fit.configured`, the loader the judgment itself uses. A
    configuration that cannot be read counts as an API placement.
    """
    from .. import context_fit

    try:
        return any(
            config is not None and config.placement == "api"
            for config in (context_fit.configured(vault_root, env) for env in context_fit.JUDGMENT_ENVS)
        )
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - recording a receipt never raises
        return True


def _unrestricted_full_release(
    vault_root: Path, rel_path: str, *, decision: Decision | None, policy: Policy, outcome: str,
    principal: RequestPrincipal | None, collector: DisclosureCollector,
) -> bool:
    """Whether this is a full release of an ordinary path, under an empty policy and no API placement, to a principal
    nothing restricts.

    No rule could need its receipt row. The principal is the one decided for, which is not always the request's
    caller (a context provider inside an owner's request); `None` is restricted, never `current_principal()`.
    """
    # Only a full release skips: a withheld row records a content-floor refusal that no empty policy makes moot.
    if (outcome != "released" or decision is None or decision.level != DISCLOSURE_MAX or not policy.empty
            or not _receipt_ordinary_path(vault_root, rel_path) or principal is None):
        return False
    if collector.api_placement is None:
        collector.api_placement = _api_placement(vault_root)
    # Under an API placement the provider's ordinary candidates pass `content_ok` and record nothing under an empty
    # policy, so the owner's row may be the only record of a page sent to the external model.
    if collector.api_placement:
        return False
    memo = collector.restricted_by_principal
    try:
        restricted = memo.get(principal)
        if restricted is None:
            restricted = caller_restricted(vault_root, principal=principal)
            memo[principal] = restricted
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - recording a receipt never raises
        # A failed ask is restricted for the rest of the boundary, so a spent budget or a broken session read is
        # not retried for every later path; the row records as it always did.
        memo[principal] = True
        return False
    return not restricted


def _receipt_row_skipped(
    vault_root: Path, rel_path: str, *, decision: Decision | None, policy: Policy, outcome: str,
    principal: RequestPrincipal | None, collector: DisclosureCollector,
) -> bool:
    """Whether `_outcome_for_decision` writes no row for this decision.

    The per-path full-release rule first, because it reads no ownership; then the whole-vault skip, unchanged.
    """
    if outcome == "released" and _CHECKING_CANDIDATES.get() is collector:
        return True
    if _unrestricted_full_release(
        vault_root, rel_path, decision=decision, policy=policy, outcome=outcome, principal=principal,
        collector=collector,
    ):
        return True
    return (decision is not None and _file_policy_empty(vault_root, policy)
            and not raw_protection.floored(rel_path))


def _outcome_for_decision(
    vault_root: Path,
    rel_path: str,
    *,
    decision: Decision | None,
    policy: Policy,
    audience: str,
    outcome: str,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    content_hash: str | None = None,
    size: int | None = None,
    ref: str | None = None,
    purpose_is_bound: bool = False,
) -> None:
    """Project a decision into the receipt union without carrying a path/title.

    Only inside a disclosure boundary, and once per path, outcome and level:
    the claim comes before the page is hashed, so a path decided again (by the
    compiler, then by the guard) is neither hashed nor recorded twice.
    """
    collector = _collector()
    # Outside a disclosure boundary, or in a sink, whose outcomes nothing emits, nothing is recorded, so the
    # whole-vault gate below is not worth its proof and claiming a path would only hash the page for nobody.
    if collector is None or collector.sink:
        return
    # `principal` is the one decided for; a call site that omits it keeps its row, never loses one.
    if _receipt_row_skipped(
        vault_root, rel_path, decision=decision, policy=policy, outcome=outcome, principal=principal,
        collector=collector,
    ):
        return
    if not _claim_path_outcome(
        collector, rel_path, outcome, decision.level if decision is not None else None,
    ):
        return
    value = _decision_receipt_dimensions(
        vault_root, decision=decision, policy=policy, audience=audience,
        outcome=outcome, purpose=purpose, purpose_is_bound=purpose_is_bound,
    )
    if content_hash is not None:
        value["content_hash"] = content_hash
        if size is not None:
            value["size"] = size
        if ref is not None:
            value["ref"] = ref
    else:
        held = _held_fast_evidence(vault_root, rel_path)
        if held is not None:
            value["content_hash"] = held.sha256
            value["size"] = held.size
        else:
            raw = _receipt_bytes(vault_root, rel_path)
            if raw is not None:
                value["content_hash"] = hashlib.sha256(raw).hexdigest()
                value["size"] = len(raw)
        if rel_path in collector.refs:
            value["ref"] = collector.refs[rel_path]
    _record_outcome(value)


def _receipt_bytes(vault_root: Path, rel_path: str) -> bytes | None:
    """The bytes that a decision receipt hashes, or None when there are none to read.

    A page that the store serves is read from the store: its file is a projection that may lag.
    """
    from ..vault_store import read

    try:
        stored = read.owned_bytes(vault_root, rel_path)
    except OSError:  # the store serves this path but holds no page for it
        return None
    if stored is not None:
        return stored
    # Defence in depth: `rel_path` is expected to already be a decided,
    # vault-relative candidate, but this hash is the last thing that
    # touches the filesystem before the receipt is written. Confining it
    # here too means an unconfined candidate that reaches this far still
    # cannot make the receipt read (and hash the size of) an arbitrary
    # server file — it just loses its content hash.
    try:
        target = Path(vault_root) / rel_path
        resolved = target.resolve()
        resolved.relative_to(Path(vault_root).resolve())
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    try:
        return resolved.read_bytes()
    except OSError:
        return None


def emit_boundary_receipt(
    collector: DisclosureCollector, *, admit: Callable[[], AbstractContextManager[None]] | None = None,
    admit_connection: Callable[[sqlite3.Connection], None] | None = None,
    on_disclosure_commit: Callable[[], None] | None = None,
    bounded_evidence: bool = False,
    write: Callable[..., Any] | None = None,
) -> bool:
    """Synchronously append evidence. Report whether the disclosure receipt committed.

    ``write`` takes the place of ``receipts.append_event``: a read that never leaves only notes what its receipts say.
    """
    owners = _DISCLOSURE_BOUNDARY_OWNERS.get()
    if collector.sink or not owners or not owners[-1]:
        return False

    committed = False

    def committed_disclosure() -> None:
        nonlocal committed
        committed = True
        if on_disclosure_commit is not None:
            on_disclosure_commit()

    def append(**event):
        with ExitStack() as commit:
            # Credential audits keep the receipt deadline. Only page disclosure
            # runs the page's source proof and chooses its cutoff.
            if event["event_type"] == "disclosure":
                if admit is not None:
                    event["admit"] = lambda: commit.enter_context(admit())
                if admit_connection is not None:
                    event["admit_connection"] = admit_connection
            if bounded_evidence:
                event["bounded_evidence"] = True
            (write or receipts.append_event)(collector.vault_root, **event)
            read_door.left_to_record("receipt", event=event["event_type"], payload=event["payload"])

    retry = _DISCLOSURE_RETRY.get()
    if retry is not None and retry.boundary_id != collector.boundary_id:
        retry = None
    try:
        if collector.credential_redactions and not (retry is not None and retry.credential_committed):
            append(
                event_type="credential_block",
                **({"on_commit": retry.mark_credential_committed} if retry is not None else {}),
                event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"credential:{collector.boundary_id}").hex,
                payload={
                    "count": collector.credential_redactions,
                    "redaction_count": collector.credential_redactions,
                    "command": collector.command_name,
                    **(
                        {
                            "principal": collector.credential_principal,
                            "audience": collector.credential_principal,
                        }
                        if collector.credential_principal
                        else {}
                    ),
                    **(
                        {"purpose": collector.credential_purpose}
                        if collector.credential_purpose
                        else {}
                    ),
                },
            )
        # A restricted caller's boundary that touched nothing still takes a
        # receipt, so a broken store refuses its probe of a missing item as it
        # refuses a probe of a withheld one. Nothing can be withheld from any
        # other caller, so it keeps the receipt-free path.
        if collector.outcomes or caller_restricted(collector.vault_root):
            append(
                event_type="disclosure",
                event_id=collector.boundary_id,
                payload={"outcomes": _bounded_outcomes(collector.outcomes)},
                **({"on_commit": committed_disclosure} if on_disclosure_commit is not None else {}),
            )
            return True
    except (receipts.ReceiptError, OSError, sqlite3.Error) as exc:
        if committed:
            # The sidecar already recorded this disclosure. Cleanup cannot refuse its page.
            log.warning("Records disclosure cleanup failed after commit", exc_info=True)
            return True
        raise ReceiptUnavailableError() from exc
    return False


def _bounded_outcomes(
    outcomes: Sequence[DisclosureOutcome | _DisclosureBatch],
) -> list[dict[str, Any]]:
    """Keep receipt schemas bounded without making a large reduction fail closed."""
    count = sum(len(outcome.content_hashes) if isinstance(outcome, _DisclosureBatch) else 1
                for outcome in outcomes)
    if count <= receipts.MAX_OUTCOMES:
        values = [value for outcome in outcomes for value in (
            [{**outcome.value, "content_hash": value} for value in outcome.content_hashes]
            if isinstance(outcome, _DisclosureBatch) else [outcome.value]
        )]
        raw_size = len(
            json.dumps(
                {"outcomes": values},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        if raw_size <= receipts.MAX_RECORD_BYTES // 2:
            return values

    # At most 4 decisions x 7 disclosure levels (including a missing level).
    # Higher-cardinality typed identities become deterministic set/manifest
    # digests inside those audit-useful buckets instead of one row per
    # principal/scope/purpose, which could itself exceed MAX_OUTCOMES.
    buckets: dict[str, list[DisclosureOutcome | _DisclosureBatch]] = {}
    bucket_keys: dict[tuple[str, int | None], str] = {}
    for outcome in outcomes:
        if isinstance(outcome, _DisclosureBatch) and not outcome.content_hashes:
            continue
        value = outcome.value
        decision, level = value.get("decision"), value.get("level")
        scalar_bucket = type(decision) is str and (type(level) is int or "level" not in value)
        lookup = (decision, level)
        key = bucket_keys.get(lookup) if scalar_bucket else None
        if key is None:
            typed = {key: value[key] for key in ("decision", "level") if key in value}
            key = json.dumps(typed, sort_keys=True, separators=(",", ":"))
            # Only the bounded receipt bucket, never a content/grant decision.
            # Other JSON types retain their exact canonical grouping semantics.
            if scalar_bucket and len(bucket_keys) < 28:
                bucket_keys[lookup] = key
        buckets.setdefault(key, []).append(outcome)

    def _text_dimensions(item: Any) -> bool:
        # Recognize only shallow receipt dimensions, not arbitrary JSON trees.
        # Numbers do not share JSON identity under Python equality; deeply
        # nested values retain the encoder's own acceptance and recursion limit.
        if item is None or type(item) is str:
            return True
        if type(item) is dict:
            if not all(type(key) is str for key in item):
                return False
            values = item.values()
        elif type(item) is list:
            values = item
        else:
            values = (item,)
        return all(
            value is None or type(value) is str or (
                type(value) is list and all(part is None or type(part) is str for part in value)
            ) for value in values
        )

    dimension_encoder = json.JSONEncoder(
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )

    def _digest(
        items: Sequence[Any], *, unique: bool = False, counts: Sequence[int] | None = None,
    ) -> str:
        if items and _text_dimensions(items[0]) and all(
            _text_dimensions(item) and item == items[0] for item in items[1:]
        ):
            # Uniform audience/policy/scope dimensions are common in large
            # inspections. Encode once, keeping the exact sorted multiset.
            value = json.dumps(items[0], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            repetitions = 1 if unique else sum(counts) if counts is not None else len(items)
            # The outer manifest contains JSON strings, with its existing ASCII
            # escaping. Encode that string once rather than escaping every copy.
            encoded = json.dumps(value, separators=(",", ":")).encode()
            digest = hashlib.sha256(b"[")
            if repetitions > 0:
                digest.update(encoded)
                if repetitions > 1:
                    digest.update((b"," + encoded) * (repetitions - 1))
            digest.update(b"]")
            return digest.hexdigest()
        encoded = []
        seen_scalars: set[str | None] = set()
        for index, item in enumerate(items):
            # Exact strings/null have the same identity before and after JSON
            # encoding. Other types still deduplicate by their encoded value.
            if unique and (type(item) is str or item is None):
                if item in seen_scalars:
                    continue
                seen_scalars.add(item)
            value = dimension_encoder.encode(item)
            if unique or counts is None:
                encoded.append(value)
            else:
                encoded.extend([value] * counts[index])
        manifest = sorted(set(encoded) if unique else encoded)
        return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()

    identity_keys = (
        "command",
        "principal",
        "audience",
        "purpose",
        "policy_fingerprint",
        "confirmation",
        "scope_ids",
        "scope_label_digests",
        "release_grant_id",
        "release_dependency_digest",
    )
    set_dimensions = {
        "principal_set_digest": "principal",
        "audience_set_digest": "audience",
        "purpose_set_digest": "purpose",
        "policy_set_digest": "policy_fingerprint",
        "confirmation_set_digest": "confirmation",
        "boundary_set_digest": "command",
    }
    dimension_fields = {source: target for target, source in set_dimensions.items()}
    result: list[dict[str, Any]] = []
    optional_identity: list[tuple[int, str, Any]] = []
    for key, bucket in sorted(buckets.items()):
        members = [outcome.value for outcome in bucket]
        counts = [len(outcome.content_hashes) if isinstance(outcome, _DisclosureBatch) else 1
                  for outcome in bucket]
        summary = json.loads(key)
        identities = [
            {identity_key: member.get(identity_key) for identity_key in identity_keys}
            for member in members
        ]
        summary.update(
            {
                "count": sum(counts),
                "membership_digest": _digest(
                    [value for outcome in bucket for value in (
                        outcome.content_hashes if isinstance(outcome, _DisclosureBatch)
                        else [outcome.value.get("content_hash") or outcome.value.get("ref") or ""]
                    )]
                ),
                "identity_manifest_digest": _digest(identities, counts=counts),
                "scope_set_digest": _digest(
                    [
                        {
                            "scope_ids": member.get("scope_ids"),
                            "scope_label_digests": member.get("scope_label_digests"),
                        }
                        for member in members
                    ],
                    unique=True,
                ),
                **{
                    digest_field: _digest(
                        [member.get(source_field) for member in members], unique=True
                    )
                    for digest_field, source_field in set_dimensions.items()
                },
            }
        )
        result.append(summary)
        # Preserve compact singleton dimensions when the complete aggregate
        # still fits a conservative fraction of the receipt record window.
        # The set/manifest digests above remain the truthful representation
        # when a 128-element scope identity would make raw retention unsafe.
        result_index = len(result) - 1
        for identity_key in identity_keys:
            present = [member[identity_key] for member in members if identity_key in member]
            if (
                present
                and len(present) == len(members)
                and (
                    summary[dimension_fields[identity_key]]
                    if identity_key in dimension_fields else _digest(present, unique=True)
                ) == _digest([present[0]], unique=True)
            ):
                optional_identity.append((result_index, identity_key, present[0]))
    if len(result) > receipts.MAX_OUTCOMES:  # defensive if decision schema expands
        raise ReceiptUnavailableError()
    optional_budget = receipts.MAX_RECORD_BYTES // 2
    for result_index, identity_key, identity_value in optional_identity:
        result[result_index][identity_key] = identity_value
        encoded_size = len(
            json.dumps(
                {"outcomes": result},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        if encoded_size > optional_budget:
            result[result_index].pop(identity_key)
    return result


# ---------------------------------------------------------------------------
# The disclosure ladder
# ---------------------------------------------------------------------------

LEVEL_NONE = 0  # L0 nothing — the item is omitted, silently
LEVEL_NOTICE = 1  # L1 rule id + scope label
LEVEL_CONSTRAINT = 2  # L2 + the constraint string
LEVEL_ABSTRACT = 3  # L3 + an approved abstraction
LEVEL_EXCERPT_REDACTED = 4  # L4 — exact approved bridge abstraction only
LEVEL_EXCERPT = 5  # L5 bounded excerpt + ranking signals
LEVEL_FULL = 6  # L6 full disclosure

#: The lowest level at which an item may carry a path, title, or excerpt.
#: Below it the item is represented only by a notice (or nothing at all).
RELEASE_FLOOR = LEVEL_EXCERPT

assert LEVEL_NONE == DISCLOSURE_MIN and LEVEL_FULL == DISCLOSURE_MAX

# ---------------------------------------------------------------------------
# Per-level field allow-lists (D3)
# ---------------------------------------------------------------------------

#: Characters of page text a compact hit excerpt keeps; a cut adds the " …" marker after them.
#: The page builders already cut near 220 characters (`find_results`), so this clips only an
#: outlier and bounds the compact payload at a few hundred bytes per hit.
COMPACT_HIT_EXCERPT_MAX = 240

# A find hit is inherently an excerpt shape, so L5 and L6 share a field set;
# the ladder distinction between them bites on `get`/`read_memory`, where L5 is
# a bounded excerpt of a body L6 returns whole (see `annotate_page`).
#
# This is an ALLOW-list, applied over whatever the underlying serializer
# produced: a field added to `Hit.as_dict` later and not enumerated here is
# dropped at every level rather than silently released. That fail-closed
# direction is the entire point of routing every surface through `project`.
_HIT_FIELDS: frozenset[str] = frozenset(
    {
        "path",
        "type",
        "scope",
        "title",
        "updated",
        "order_indeterminate",
        "excerpt",
        "graph",
        "relation_match",
        "media_type",
        "media_file",
        "capture_date_source",
        "label",
        "pictures",
        "pictures_truncated",
        "clip_match_at",
        "scene_frame",
        "scene_match_at",
        "matched_part",
        "passage",
        "transcript_match_at",
        "outside_kb",
        "status",
        "superseded_by",
        "match",
        "matched_units",
        "matched_units_truncated",
        "result_type",
        "mixed_units_truncated",
        "signals",
    }
)

_UNIT_FIELDS: frozenset[str] = frozenset(
    {
        "result_type",
        "unit_ref",
        "form",
        "category_raw",
        "category_key",
        "category",
        # Every category of a unit with several. It is released at the level that releases `category`.
        "categories",
        "kind",
        "content",
        "excerpt",
        "tags",
        "context",
        "verdict",
        "check_by",
        "as_of",
        "as_of_precision",
        "until",
        "until_precision",
        "relations",
        "source_anchor",
        "source_span",
        "source_hash",
        "parent_path",
        "parent_ref",
        "parent_title",
        "parent_type",
        "parent_status",
        "parent_updated",
        "parent_superseded_by",
        "relation_match",
        "mixed_units_truncated",
        "signals",
        "dimension",
        "display",
    }
)

# Fields whose value may name one or more vault paths, and how to read them.
_PATH_LIST_FIELDS = ("superseded_by", "parent_superseded_by")
_PATH_DICT_LIST_FIELDS = ("matched_units", "pictures")


# ---------------------------------------------------------------------------
# Projector registry
# ---------------------------------------------------------------------------

#: `annotate_page` renders a whole page rather than a hit; these are the fields
#: it may emit at L5-L6. A non-empty entry here is load-bearing:
#: `registered_kinds()` filters empty sets, so the previous `frozenset()`
#: placeholder made the coverage check permanently unsatisfiable — the
#: subset test could never be True, so the assertion could never pass and was
#: therefore never wired in.
_PAGE_FIELDS: frozenset[str] = frozenset(
    {
        "path",
        "frontmatter",
        "body",
        "body_truncated",
        "body_chars",
        "content",
        "content_hash",
        "mtime",
        "has_frontmatter",
        "history",
        "links",
        "ref",
        "release_level",
    }
)

_PROJECTORS: dict[str, frozenset[str]] = {
    "hit": _HIT_FIELDS,
    "semantic_unit": _UNIT_FIELDS,
    #  renders a whole page rather than a hit; these are the
    # fields it may emit at L5-L6. A non-empty entry is load-bearing:
    # `registered_kinds()` filters empty sets, so `frozenset()` here made the
    # coverage check permanently unsatisfiable.
    "page": _PAGE_FIELDS,
}
_PROJECTOR_VALIDATORS: dict[str, Callable[[Mapping[str, Any]], dict[str, Any] | None]] = {}
_PROJECTOR_VALIDATOR_UNSET = object()

_FULL_ONLY_PROJECTORS: frozenset[str] = frozenset(
    {
        "record_query",
        "record_inspection",
        "record_manifest",
        "record_template",
        "record_mutation",
        "record_history",
        "record_timeline",
        "planning_query",
        "planning_inspection",
        "planning_mutation",
    }
)


def _kind_for(payload: Any) -> str | None:
    if isinstance(payload, Hit):
        return "hit"
    if isinstance(payload, SemanticUnitHit):
        return "semantic_unit"
    return None


def _serialize(payload: Any, *, compact: bool) -> dict[str, Any]:
    if compact and hasattr(payload, "as_compact_dict"):
        return dict(payload.as_compact_dict())
    return dict(payload.as_dict())


# ---------------------------------------------------------------------------
# Withheld-path recognition (M14)
# ---------------------------------------------------------------------------
#
# A raw string comparison made this check trivially bypassable: the SAME page
# is written four different ways across the structured fields this module
# filters — `path.md`, `path.md#Heading`, `[[stem]]`, and
# `exomem://source/path` — so a withheld page survived in a released payload
# under any form but the one the decision produced. A permitted page then
# stands as an existence oracle for its withheld neighbour, which is exactly
# the disclosure the ceiling was set to prevent.
#
# Scope is deliberately narrow: STRUCTURED FIELDS ONLY (pointer fields, refs,
# link lists). Scanning released page bodies for mentions is a different
# problem and explicitly out of scope here.

_WIKILINK_ANYWHERE = re.compile(r"\[\[([^\[\]]+)\]\]")
MAX_DIRECT_TEXT_REFERENCES = 64


def without_wikilinks(text: str) -> str:
    """`text` with every wikilink removed whole, target and alias, as this guard reads one.

    A derived description or title is served without its links, so whether a linked page
    exists, or is withheld, changes no byte of it. The grammar is the guard's own, so nothing
    is left that the guard would read as a link. Removing an inner link can close an outer
    pair (`[[a [[b]] c]]`), so it repeats until no link is left.
    """
    while True:
        unlinked = _WIKILINK_ANYWHERE.sub("", text)
        if unlinked == text:
            return text
        text = unlinked


def _unwrap_reference(raw: str, *, is_wikilink_target: bool = False) -> tuple[str, bool]:
    """`(path-ish text, explicitly-a-reference)` for one reference string.

    Shared by the withheld-key comparison and by the reference COLLECTION in
    `annotate_page`, so both read a wikilink, an `exomem://` ref and a plain
    path exactly the same way.

    `is_wikilink_target` marks `raw` as content `_WIKILINK_ANYWHERE` already
    extracted from inside a `[[...]]` pair — the regex's capture group
    excludes the brackets themselves (`[^\\[\\]]+`), so a target pulled from
    running prose NEVER starts with `[[`, and the `text.startswith("[[")`
    detection below cannot recognise it as wikilink syntax by inspecting the
    text alone. Passing this flag applies the SAME display-alias
    (`target|label`) / heading-anchor (`target#Section`) split the bracketed
    branch applies, without requiring brackets this text will never carry.
    Every caller that iterates `_WIKILINK_ANYWHERE.findall(...)` and unwraps
    each match must pass it. The bracket-gated split below has looked like
    this since round 1 (moved there to fix the decode-order bug for
    `exomem://` refs), and an extracted, bracket-less target has ALWAYS
    fallen to the `else` branch, never that one — round 1's own tests still
    passed because the `else` branch's own `_strip_trailing_marker`
    (deleted by this round's R3 rewrite) split on the first `|`/`#` for any
    text with no `.md` found before it, which correctly recovered a bare
    stem's alias/heading as a side effect, by coincidence rather than
    design. Deleting it with no direct replacement for a wikilink target is
    what actually broke this — a round-3 regression, found while
    investigating reviewer follow-up (i), not a round-1 one: omitting this
    flag stopped stripping the alias/heading off an extracted wikilink
    target, so `[[withheld-page|Read more]]` inside otherwise permitted
    prose stopped being recognised as naming `withheld-page`.

    An `exomem://` reference's path component is percent-encoded by
    `context_refs._encode`, which leaves `.`/`/` unescaped but DOES encode a
    literal `#` or `|` (`%23`/`%7C`) — a real filename may contain either. The
    structural fragment delimiter the pipeline appends (`#unit-<hash>`,
    `#current`) is always the one UNENCODED `#` in the raw text. Splitting
    only ever happens on that raw, still-encoded text, BEFORE decoding: an
    encoded `%23`/`%7C` inside the path is inert to a split that has already
    happened, so it survives decoding as the literal character it names
    instead of truncating the path or being mistaken for an alias separator.

    A PLAIN string is never percent-encoded, so a `#`/`|` in it cannot be
    told apart from a genuine trailing marker (`#current`, `path.md#Heading`)
    by inspecting the string alone: `notes.md#draft.md` is exactly as
    consistent with "the file named notes.md#draft.md" as with "notes.md,
    fragment draft.md" — picking one by a positional guess (a former version
    of this function cut at the first `.md`) decided a DIFFERENT, wrong file
    than the one a governed packet's content actually came from. This
    function therefore does not guess for a plain string: it keeps the text
    exactly as given, and a caller with the vault available to check for
    itself — `_working_set_paths`'s candidate/interpretation-set handling —
    resolves the ambiguity by deciding every reading that exists rather than
    picking one. The wikilink form is unencoded too, but IS split as
    written: a wikilink target is a page TITLE, which this module has never
    had to reconcile against a `.md` filename the way a plain path or a
    decoded URI does.
    """
    text = raw.strip()
    if not text:
        return "", False
    explicit = False
    if is_wikilink_target or (text.startswith("[[") and text.endswith("]]")):
        if not is_wikilink_target:
            text = text[2:-2].strip()
        explicit = True
        # Wikilink display alias (`[[target|label]]`) and heading anchor
        # (`[[target#Section]]`) are presentation, not identity. Unencoded
        # text, so splitting after the fact is exact.
        text = text.split("|", 1)[0]
        text = text.split("#", 1)[0]
    else:
        encoded = context_refs.encoded_path(text)
        if encoded is not None:
            text = unquote(encoded.split("#", 1)[0])
            explicit = True
        # A plain path or an unrecognised scheme: kept exactly as given,
        # never percent-decoded and never split on '#'/'|' -- see the
        # docstring above.
    text = text.replace("\\", "/").strip().strip("/")
    return text, explicit


# What the direct-text gate decided: released, refused for good, or refused only
# because the name lookup was stale (a retry after the stamped build can lift it).
TEXT_RELEASED = "released"
TEXT_REFUSED = "refused"
TEXT_LOOKUP_STALE = "lookup_stale"


def direct_text_references_verdict(
    vault_root: Path,
    text: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    resolved_here: Callable[[str], tuple[str, ...]] | None = None,
    local_page: str | None = None,
) -> str:
    """Prove every wikilink in returned direct-read text remains releasable.

    A governed body can name a page by title or alias, neither of which is a
    filesystem path.  The maintained working-set catalogue is the only bounded
    authority for that mapping.  Target checks never record a disclosure of
    content this direct read does not return.

    Answers `TEXT_LOOKUP_STALE` when only a stale name lookup refused the text,
    so a caller can tell a refusal a retry may lift from a permanent one.

    `resolved_here` answers, for a name as the text wrote it that the index does not
    resolve, the paths the caller proved it names (a page the index no longer lists).
    Such a path is still decided like any other, so it must name a page that exists.
    `local_page` binds fragment-only links in an admitted page image to their parent.
    """
    root = Path(vault_root)
    policy = policy_module.load(root)
    who = principal if principal is not None else effective_principal()
    targets = []
    for reference in _WIKILINK_ANYWHERE.findall(text):
        target, _ = _unwrap_reference(reference, is_wikilink_target=True)
        if not target and local_page is not None:
            page, fragment = vault.split_wikilink_target(reference)
            if not page and len(fragment) > 1:
                target = local_page
        if (not _named_as_absent(root, target, who, policy)
                and not content_permits(root, target, who)):
            return TEXT_REFUSED
        targets.append(target)
    if _file_policy_empty(root, policy, principal=who):
        return TEXT_RELEASED
    if policy.blocked or not who.resolved:
        _record_blocked_outcome(who.audience_id)
        return TEXT_REFUSED

    paths: set[str] = set()
    names: set[str] = set()
    for target in targets:
        if not target:
            return TEXT_REFUSED
        if target.endswith(".md"):
            paths.add(target)
        else:
            names.add(target)
    if len(paths) + len(names) > MAX_DIRECT_TEXT_REFERENCES:
        return TEXT_REFUSED

    checkpoint = None
    if names:
        from .. import working_set_runtime

        lookup = working_set_runtime.name_lookup(root)
        if lookup.state != working_set_runtime.LOOKUP_CURRENT:
            # A refusal on staleness owes the stamped build that ends it; this only schedules one.
            working_set_runtime.request_lookup_refresh(root, lookup)
            if lookup.state == working_set_runtime.LOOKUP_STALE:
                return TEXT_LOOKUP_STALE
            # With no live registry or index, as in every stored vault, no build can help, so that refusal is
            # permanent. A name that nothing can place withholds nothing from an owner whom no rule names.
            if (caller_restricted(root, principal=who)
                    or any(rule.audience == OWNER_AUDIENCE for rule in policy.rules)):
                return TEXT_REFUSED
            names.clear()
    if names:
        checkpoint = lookup.checkpoint
        try:
            resolved = _resolved_prose_names(root, names)
        except WorkingSetResolutionUnavailable:
            return TEXT_REFUSED
        if resolved_here is not None:
            for name in names:
                if name not in resolved and (paths_here := resolved_here(name)):
                    resolved[name] = paths_here
        # An excluded page counts as an absent one, so a name that a visible page has too counts for that page.
        resolved = {name: seen for name, found in resolved.items()
                    if (seen := tuple(path for path in found if not _access_withholds(root, path, who)))}
        if any(name not in resolved for name in names):
            return TEXT_REFUSED
        resolved_paths = {path for name in names for path in resolved[name]}
        if not resolved_paths or len(paths) + len(resolved_paths) > MAX_DIRECT_TEXT_REFERENCES:
            return TEXT_REFUSED
        paths |= resolved_paths

    grants_hash = _grants_hash(policy)
    declared_purpose = _declared_purpose(root, who, purpose)
    for path in paths:
        if lifecycle.is_tombstoned(root, path):
            return TEXT_REFUSED
        decision = _decide_path(
            root,
            path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
        )
        if decision is None or decision.level < RELEASE_FLOOR:
            return TEXT_REFUSED
    if checkpoint is not None:
        from .. import freshness

        if not freshness.recall_checkpoint_is_current(root, "kb", checkpoint):
            return TEXT_LOOKUP_STALE
    return TEXT_RELEASED


def _is_plain_reference(raw: str, *, is_wikilink_target: bool) -> bool:
    """True when `raw` is a PLAIN reference whose `#`/`|` is genuinely
    ambiguous (R3) — not a bracket-wrapped wikilink form, not an
    `exomem://vault|source/`-scheme'd URI, and not already known to be an
    (unbracketed) wikilink target via `is_wikilink_target`. Both of those
    other forms are unambiguous once unwrapped, by construction. Shared by
    `_interpretations_for` and `_canonical_references` so the same
    classification is never restated.
    """
    if is_wikilink_target:
        return False
    text = raw.strip()
    if text.startswith("[[") and text.endswith("]]"):
        return False
    return context_refs.encoded_path(text) is None


def _plain_reference_readings(text: str) -> tuple[str, ...]:
    """Every positional reading a PLAIN reference's UNWRAPPED text could
    denote (R3): the literal text itself, and every prefix ending exactly
    where a `#`/`|` immediately follows a markdown suffix
    (`_is_markdown_path`, case-insensitive — the SAME predicate
    `_decide_path` uses). Shared by `_interpretations_for` (which filters
    these to safety-valid vault paths before deciding any of them) and
    `_canonical_references` (which turns each into a comparison key,
    matching if ANY of them names a withheld page).
    """
    readings = [text]
    for index, char in enumerate(text):
        if char in ("#", "|") and _is_markdown_path(text[:index]):
            readings.append(text[:index])
    return tuple(readings)


def _canonical_references(
    raw: str, *, is_wikilink_target: bool = False
) -> tuple[tuple[str, bool], ...]:
    """Every `(canonical key, compare-against-stems)` reading `raw` could
    denote (R3's ambiguity, applied to the withheld-key comparison rather
    than to a release decision).

    The second element of each pair marks a reference that carries no
    directory of its own (a wikilink target, a lone `foo.md`) but IS
    unambiguously a reference — wikilink-wrapped, `exomem://`-prefixed, or
    `.md`-suffixed. Only those may be compared against filename stems. Two
    exclusions keep the normalization from degenerating into a blocklist:

    - a reference that carries a directory is compared against FULL paths
      only, so a permitted `Sources/index.md` is not stripped because some
      withheld `Patterns/index.md` shares a filename;
    - a bare word that is not marked as a reference is not compared at all,
      so an ordinary title (`Overview`) is not stripped because a withheld
      page happens to be named `overview.md`.

    A wikilink target, an `exomem://` URI, and a call that already knows
    `raw` is a wikilink target (`is_wikilink_target=True`) are all
    unambiguous once unwrapped and return exactly one reading, same as
    always. A PLAIN string containing `#`/`|` is ambiguous the same way a
    path-bearing field's candidate is (`_interpretations_for`): every
    reading `_plain_reference_readings` can produce is returned, so a
    caller matching against a KNOWN withheld set
    (`_string_names_withheld`) can match on ANY one of them — the opposite
    of a decision's unanimous-admission requirement, and the correct
    direction here: recognising that a value names a withheld page needs
    only one TRUE reading, not every syntactically possible one to agree.
    """
    text, explicit = _unwrap_reference(raw, is_wikilink_target=is_wikilink_target)
    if not text:
        return ()
    readings = (
        _plain_reference_readings(text)
        if _is_plain_reference(raw, is_wikilink_target=is_wikilink_target)
        else (text,)
    )
    out: list[tuple[str, bool]] = []
    for reading in readings:
        key = reading.casefold()
        reading_explicit = explicit
        if key.endswith(".md"):
            key = key[: -len(".md")]
            reading_explicit = True
        out.append((key, reading_explicit and "/" not in key))
    return tuple(out)


def _canonical_reference(
    raw: str, *, is_wikilink_target: bool = False
) -> tuple[str, bool] | None:
    """`(canonical key, compare-against-stems)` for `raw`'s single reading.

    A convenience wrapper over `_canonical_references` for the callers that
    only ever compare an UNAMBIGUOUS reference — `_withheld_keys`, over an
    already-decided real vault path, which by construction carries no
    `#`/`|` marker still left to resolve. `_string_names_withheld` is the
    one caller comparing a possibly-ambiguous CANDIDATE value, and calls
    `_canonical_references` directly to check every reading.

    `is_wikilink_target` forwards to `_unwrap_reference` — see its docstring;
    a caller comparing an already-bracket-stripped wikilink capture must pass
    it so the alias/heading split still applies.
    """
    readings = _canonical_references(raw, is_wikilink_target=is_wikilink_target)
    return readings[0] if readings else None


def _kb_stripped(key: str) -> str:
    """The same key without a leading Knowledge-Base directory component."""
    below = managed_split(key, key=str.casefold)
    return key if below is None else below


def _shipped_keys() -> frozenset[str]:
    from .shipped_references import shipped_references

    return _reference_keys(shipped_references())


@functools.lru_cache(maxsize=8)
def _reference_keys(references: frozenset[str]) -> frozenset[str]:
    """The canonical key of each reference, as written and below the managed root."""
    keys = {named[0] for reference in references if (named := _canonical_reference(reference)) is not None}
    return frozenset(keys | {_kb_stripped(key) for key in keys})


@functools.lru_cache(maxsize=256)
def _withheld_keys(withheld_paths: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    """`(full-path keys, filename-stem keys)` for a withheld set.

    Cached on the frozenset because this runs per projected item on a
    governed vault; an ungoverned vault never reaches here at all.
    """
    full: set[str] = set()
    stems: set[str] = set()
    for path in withheld_paths:
        canonical = _canonical_reference(path)
        if canonical is None:
            continue
        key = canonical[0]
        full.add(key)
        full.add(_kb_stripped(key))
        stems.add(key.rsplit("/", 1)[-1])
    return frozenset(full), frozenset(stems)


def _string_names_withheld(
    value: str,
    withheld_paths: frozenset[str],
    *,
    reference_field: bool = False,
    exempt_stems: frozenset[str] = frozenset(),
) -> bool:
    full, stems = _withheld_keys(withheld_paths)
    if exempt_stems:
        stems = stems - exempt_stems

    def _hit(candidate: str, *, is_wikilink_target: bool = False) -> bool:
        # `_canonical_references` (plural): a PLAIN candidate containing
        # `#`/`|` is ambiguous (R3), and matching against a KNOWN withheld
        # set only needs ONE reading to be true -- unlike a release
        # decision, which needs every EXISTING reading admitted to serve.
        for key, compare_stems in _canonical_references(
            candidate, is_wikilink_target=is_wikilink_target
        ):
            # Inside a reference field a bare name needs no `[[…]]` or `.md`
            # to count as a reference -- that is what the field means.
            if compare_stems or (reference_field and "/" not in key):
                if key in stems:
                    return True
            elif key in full or _kb_stripped(key) in full:
                return True
        return False

    if _hit(value):
        return True
    # A wikilink is an unambiguous reference wherever it appears, so a
    # structured field carrying one inside a longer label still names its
    # target. `_WIKILINK_ANYWHERE`'s capture already excludes the brackets
    # (`is_wikilink_target=True`), so a `[[withheld|Read more]]` alias or
    # `[[withheld#Section]]` heading anchor still canonicalises to the
    # withheld stem instead of the literal, never-matching `withheld|read
    # more`.
    return any(
        _hit(target, is_wikilink_target=True) for target in _WIKILINK_ANYWHERE.findall(value)
    )


def _names_withheld(
    value: Any,
    withheld_paths: frozenset[str],
    *,
    reference_field: bool = False,
    exempt_stems: frozenset[str] = frozenset(),
) -> bool:
    """True when `value` mentions any withheld path, in any reference form,
    at any nesting depth.

    `reference_field` marks a container whose entries are DEFINITIONALLY
    references — `links.outbound`, `relations`, `sources`. The bare-word
    asymmetry that protects prose (a plain title is not a reference) is
    exactly wrong there: a wikilink field stores bare stems, so `outbound:
    ["kill-switch-for-risky-releases"]` named a withheld page in the clear.
    Inside such a field a bare stem IS a reference and is compared as one.
    """
    if not withheld_paths:
        return False
    if isinstance(value, str):
        return _string_names_withheld(
            value, withheld_paths, reference_field=reference_field, exempt_stems=exempt_stems
        )
    if isinstance(value, Mapping):
        return any(
            _names_withheld(
                v, withheld_paths, reference_field=reference_field, exempt_stems=exempt_stems
            )
            for v in value.values()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(
            _names_withheld(
                v, withheld_paths, reference_field=reference_field, exempt_stems=exempt_stems
            )
            for v in value
        )
    return False


def _strip_withheld_provenance(
    out: dict[str, Any], withheld_paths: frozenset[str]
) -> dict[str, Any]:
    """Remove every annotation that names a sub-notice item (D3).

    List-shaped pointers are filtered entry-by-entry and dropped when the
    filter empties them; scalar/dict-shaped ones are removed outright.
    """
    if not withheld_paths:
        return out
    for name in _PATH_LIST_FIELDS:
        values = out.get(name)
        if isinstance(values, list):
            kept = [v for v in values if not _names_withheld(v, withheld_paths)]
            if kept:
                out[name] = kept
            else:
                out.pop(name, None)
    for name in _PATH_DICT_LIST_FIELDS:
        values = out.get(name)
        if isinstance(values, list):
            kept = [v for v in values if not _names_withheld(v, withheld_paths)]
            if kept:
                out[name] = kept
            else:
                out.pop(name, None)
                out.pop(f"{name}_truncated", None)
    for name in ("graph", "relation_match", "match", "parent_ref", "relations"):
        if name in out and _names_withheld(out[name], withheld_paths):
            out.pop(name, None)
    return out


def _fail_closed_notice(reason: str) -> dict[str, Any]:
    """The shape a surface gets when no projector claims its payload.

    No path, no title, no excerpt — a missed surface degrades to silence
    rather than to a leak, and the `reason` marker makes it loud for the
    startup assertion and its test.
    """
    return {"withheld": True, "reason": reason}


def _notice(
    level: int,
    *,
    rule_ids: Sequence[str] = (),
    scope_label: str | None = None,
    options: Mapping[str, Any] | None = None,
    bridge_abstraction: str | None = None,
) -> dict[str, Any]:
    """L1–L4 rendering: low-level notices or one approved L4 abstraction.

    Deliberately carries no path, title, excerpt, score, or provenance at any
    of these levels — see the `release-gate` spec's "Low levels strip metadata
    oracles" scenario.
    """
    options = options or {}
    if level == LEVEL_EXCERPT_REDACTED and bridge_abstraction:
        return {
            "withheld": True,
            "level": LEVEL_EXCERPT_REDACTED,
            "bridge": bridge_abstraction,
        }
    out: dict[str, Any] = {"withheld": True, "level": level}
    if level == LEVEL_CONSTRAINT and options.get("constraint_source") == "scope":
        constraint = options.get("constraint")
        if constraint:
            out["constraint"] = str(constraint)
        return out
    if rule_ids:
        out["rule_ids"] = sorted(rule_ids)
    if scope_label:
        out["scope_label"] = scope_label
    if level >= LEVEL_CONSTRAINT:
        constraint = options.get("constraint")
        if constraint:
            out["constraint"] = str(constraint)
    if level >= LEVEL_ABSTRACT:
        abstract = options.get("abstract")
        if abstract:
            out["abstract"] = str(abstract)
    notice_text = options.get("notice")
    if notice_text:
        out["notice"] = str(notice_text)
    return out


def project(
    payload: Any,
    level: int,
    *,
    kind: str | None = None,
    decision: Decision | None = None,
    rule_ids: Sequence[str] = (),
    scope_label: str | None = None,
    options: Mapping[str, Any] | None = None,
    withheld_paths: frozenset[str] = frozenset(),
    compact: bool = False,
    query_norm: str | None = None,
) -> dict[str, Any] | None:
    """The single serializer: render `payload` at `level`, or `None` for L0.

    `decision` supplies `rule_ids`/`options` when present; the explicit
    keywords exist so the projector can be exercised without constructing a
    whole `Decision`. `query_norm` lets the compact cut leave half a link out; None, for a caller
    with restrictions, keeps the cut as it is (`find_results.whole_links_for_caller`).
    """
    if decision is not None:
        rule_ids = rule_ids or decision.rule_ids
        options = options if options is not None else decision.options
    bridge_abstraction = decision.bridge_abstraction if decision is not None else None

    if level <= LEVEL_NONE:
        return None
    if level == LEVEL_EXCERPT_REDACTED and not bridge_abstraction:
        # L4 without exact approved bridge content lowers to L3 rather than
        # borrowing any source text or reviving the retired redaction lane.
        level = LEVEL_ABSTRACT
    if level < RELEASE_FLOOR:
        return _notice(
            level,
            rule_ids=rule_ids,
            scope_label=scope_label,
            options=options,
            bridge_abstraction=bridge_abstraction,
        )

    resolved_kind = kind or _kind_for(payload)
    if resolved_kind in _FULL_ONLY_PROJECTORS and level < LEVEL_FULL:
        return _fail_closed_notice("records_requires_full_release")
    allowed = _PROJECTORS.get(resolved_kind or "")
    if not allowed:
        log.warning(
            "governance.egress: no projector registered for payload kind %r; failing closed",
            resolved_kind or type(payload).__name__,
        )
        return _fail_closed_notice("no_projector")

    try:
        raw = _serialize(payload, compact=compact)
    except AttributeError:
        log.warning(
            "governance.egress: payload kind %r has no serializer; failing closed",
            resolved_kind,
        )
        return _fail_closed_notice("no_projector")

    validator = _PROJECTOR_VALIDATORS.get(resolved_kind or "")
    if validator is not None:
        try:
            validated = validator(raw)
        except Exception:  # noqa: BLE001 - a projector is an untrusted extension boundary.
            label = (
                resolved_kind
                if type(resolved_kind) is str and len(resolved_kind) <= 128
                else type(resolved_kind).__name__
            )
            log.warning("governance.egress: projector validator failed for kind %s", label)
            return _fail_closed_notice("invalid_projector_payload")
        if validated is None:
            return _fail_closed_notice("invalid_projector_payload")
        raw = validated

    # Only L5–L6 reach this line: every lower level returned a notice above,
    # which is how "scores, graph seeds, relation matches, matched units,
    # supersession pointers, and parent refs appear only at L5–L6" (D3) is
    # enforced — by those levels never touching a serializer at all, not by
    # subtracting fields afterwards.
    out = {key: value for key, value in raw.items() if key in allowed}
    out = _strip_withheld_provenance(out, withheld_paths)
    if decision is not None and decision.release_strip:
        out = bridges.strip_provenance(out, decision.release_strip)
    if compact and resolved_kind == "hit" and "excerpt" in out:
        # Make the compact cut from the excerpt full mode releases, after every strip above.
        # Cutting first could end inside an identity the strip removes whole, and leave half of it.
        from ..find_results import compact_excerpt

        excerpt = compact_excerpt(str(out["excerpt"]), COMPACT_HIT_EXCERPT_MAX, query_norm)
        if excerpt:
            out["excerpt"] = excerpt
        else:
            del out["excerpt"]
    return out


def project_hits(
    hits: Sequence[Any],
    *,
    compact: bool = False,
    query_norm: str | None = None,
    withheld_paths: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Serialize a released candidate list — the only path out of `op_find`.

    An unannotated candidate (`decision is None`) came off the empty-policy
    fast path and renders at L6; anything the release plane touched renders at
    its own decision's level.
    """
    out: list[dict[str, Any]] = []
    for hit in hits:
        decision = getattr(hit, "decision", None)
        level = decision.level if decision is not None else LEVEL_FULL
        projected = project(
            hit,
            level,
            decision=decision,
            compact=compact,
            query_norm=query_norm,
            withheld_paths=withheld_paths,
        )
        if projected is not None:
            out.append(projected)
    return out


def _strip_bridge_pack_page(
    pack: dict[str, Any], path: str, identities: tuple[bridges.StripIdentity, ...]
) -> None:
    """Remove the source trail of one released bridge page from the pack sections that hold it.

    A released bridge page carries its claim, never its source trail. The terminal backstop only
    recognises a pack's `parent` blocks (they carry a path and ref), so the claim text, unit text,
    unit relations and block metadata of such a page are stripped here, where the page's own decision
    is known. Each unit and block is stripped on its own: as a list entry, one that names a stripped
    source anywhere would be dropped with its claim. The assembler withheld every value it would have
    cut, so an excerpt is stripped line by line instead of dropped.
    """

    def strip(value: Any) -> Any:
        return bridges.strip_provenance(value, identities, whole_excerpts=True)

    claims = pack.get("claims")
    if isinstance(claims, dict) and path in claims:
        claims[path] = strip(claims[path])
    units = pack.get("semantic_units")
    if isinstance(units, dict) and isinstance(units.get(path), dict):
        units[path] = {
            **units[path],
            "parent": strip(units[path].get("parent")),
            "units": [strip(unit) for unit in units[path].get("units") or []],
        }
    blocks = pack.get("semantic_blocks")
    if isinstance(blocks, dict) and isinstance(blocks.get(path), list):
        blocks[path] = [strip(block) for block in blocks[path]]


def annotate_pack(
    pack: dict[str, Any] | None,
    release: AnnotatedHits,
    *,
    strip_for: Callable[[str], tuple[bridges.StripIdentity, ...]],
) -> dict[str, Any] | None:
    """Carry governance context in the pack header, never sub-notice content.

    `assemble_pack` already runs over released hits only, so `packed_paths`
    is clean by construction. What still needs scrubbing is everything the
    pack derives from the graph — neighbours, contradictions, claims — since
    those walk edges out of permitted pages and can land on a withheld one.
    A page released under a bridge approval also loses its source trail here,
    decided from that page's own release decision (`strip_for`, the request's
    `release_strip_resolver`, shared with `assemble_pack`), whether a hit, a
    correction counterpart or a neighbour brought it into the pack.
    """
    if pack is None:
        return None
    keyed_by_path = (pack.get("claims"), pack.get("semantic_units"), pack.get("semantic_blocks"))
    for path in sorted({key for section in keyed_by_path if isinstance(section, dict) for key in section}):
        if identities := strip_for(path):
            _strip_bridge_pack_page(pack, path, identities)
    neighborhood = pack.get("neighborhood")
    if isinstance(neighborhood, list):
        for index, entry in enumerate(neighborhood):
            if isinstance(entry, dict) and (identities := strip_for(str(entry.get("path") or ""))):
                neighborhood[index] = bridges.strip_provenance(entry, identities)
    withheld = release.withheld_paths
    if withheld:
        for section in (
            "packed_paths",
            "claims",
            "neighborhood",
            "contradictions",
            "semantic_units",
            "semantic_blocks",
        ):
            values = pack.get(section)
            if isinstance(values, list):
                pack[section] = [v for v in values if not _names_withheld(v, withheld)]
    # Emit NOTHING when nothing was withheld. A `governance` block on every
    # governed-vault pack tells any audience that governance is active, and
    # the policy fingerprint is a SHA-256 over the policy bytes — poll it and
    # you learn exactly when the owner retuned their rules. Same reasoning
    # that keeps `release_level` off a fully-disclosed page.
    # N4: key on NOTICES, never on the withheld set. At L0 the item is dropped
    # silently and no notice is emitted (D4) — so a `governance` block whose
    # notices list is empty communicates exactly one fact, "something was
    # hidden from you", which is the existence oracle the silent L0 path was
    # designed to prevent. An empty block is a louder oracle than a notice.
    if not release.notices:
        return pack
    governance: dict[str, Any] = {"notices": list(release.notices)}
    # The fingerprint is an owner-facing diagnostic, never a third-party one.
    if release.audience_is_owner:
        governance["fingerprint"] = release.fingerprint
    pack["governance"] = governance
    return pack


def register_projector(
    kind: str,
    allowed_fields: Iterable[str],
    *,
    validator: Callable[[Mapping[str, Any]], dict[str, Any] | None]
    | None
    | object = _PROJECTOR_VALIDATOR_UNSET,
) -> None:
    """Register the wire allow-list for one payload kind."""
    _PROJECTORS[kind] = frozenset(allowed_fields)
    if validator is _PROJECTOR_VALIDATOR_UNSET:
        return
    if validator is None:
        _PROJECTOR_VALIDATORS.pop(kind, None)
    else:
        _PROJECTOR_VALIDATORS[kind] = validator  # type: ignore[assignment]


def registered_kinds() -> frozenset[str]:
    return frozenset(k for k, v in _PROJECTORS.items() if v)


# ---------------------------------------------------------------------------
# Per-request decision memo (D2)
# ---------------------------------------------------------------------------

#: Room for one request's own decisions when no scan has asked for more.
_DECISION_MEMO_FLOOR = 4096
#: Hard ceiling on retained decisions, whatever a scan asks for. A memory bound: a decision
#: and its key held about 1 KB at 8,000 notes, so the ceiling holds about 32 MB, and the
#: membership memos sized with it hold less each.
_DECISION_MEMO_CEILING = 32_768
_DECISION_MEMO_MAX = _DECISION_MEMO_FLOOR
_DECISION_MEMO: OrderedDict[tuple[Any, ...], Decision] = OrderedDict()


def reserve_decision_memo(entries: int) -> None:
    """Keep a scan of `entries` decisions, plus a request's own, until the next scan reuses them.

    A least-recently-used memo smaller than a sequential scan evicts each decision before
    the next scan reaches it, so every read of a restricted view re-decides every entry and
    re-parses its page. The page memberships the decisions read are sized with them. The
    bound only grows, because a smaller vault's scan must not evict a larger one's.
    """
    global _DECISION_MEMO_MAX
    _DECISION_MEMO_MAX = min(_DECISION_MEMO_CEILING, max(_DECISION_MEMO_MAX, entries + _DECISION_MEMO_FLOOR))
    membership_module.reserve_memo(_DECISION_MEMO_MAX)


def forget_decisions() -> None:
    """Drop every kept decision. The names of the vault's files stay: a request without a published census checks the
    stamp of each folder, and reads again those that changed."""
    _DECISION_MEMO.clear()


def clear_decision_memo() -> None:
    forget_decisions()
    artifact_census.clear()


def decision_memo_size() -> int:
    return len(_DECISION_MEMO)


def _grants_hash(policy: Policy) -> str:
    """Stable digest of the grants participating in this decision.

    Its own key component (not folded into the policy fingerprint) because a
    later change narrows `active_grants` to a live session — at which point
    this value moves per request while the fingerprint does not.
    """
    digest = hashlib.sha256()
    for grant in policy.grants:
        digest.update(f"{grant.id}\0{grant.audience}\0{grant.ceiling}\0".encode())
        digest.update("\0".join(grant.scope_ids).encode())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def _declared_purpose(
    vault_root: Path,
    who: RequestPrincipal,
    explicit: str | None,
) -> str | None:
    if explicit is not None:
        return explicit
    if who.purpose is not None:
        return who.purpose
    context = who.verified_authorization_session
    if isinstance(context, authorization_session_lifecycle.AuthorizationSessionContext):
        connection: sqlite3.Connection | None = None
        try:
            connection = store.open_authorization_session_read_connection(vault_root)
            return authorization_session_authority.active_session_purpose(
                connection,
                context=context,
                audience=who.audience_id,
                now=int(__import__("time").time()),
            )
        except (
            authorization_session_lifecycle.AuthorizationSessionUnavailable,
            FileNotFoundError,
            OSError,
            sqlite3.Error,
            store.UnsupportedGovernanceSchema,
        ):
            raise AuthorizationSessionDecisionUnavailable from None
        finally:
            if connection is not None:
                connection.close()
    return store.active_session_purpose(
        vault_root,
        audience=who.audience_id,
        authorization_session=who.authorization_session_id,
    )


def _resolve_l4_bridge(
    vault_root: Path,
    decision: Decision,
    *,
    policy: Policy,
    audience: str,
) -> Decision:
    """Bind an L4 decision to live approved content, never to its opaque id.

    The pure policy meet deliberately carries only a release-grant id.  Bridge
    bytes and dependency state are mutable inputs, so this resolution happens
    after (and outside) the decision memo on every request.  A missing or stale
    approval lowers to the already-authorized L3 abstract without borrowing
    source text.
    """
    if decision.level != LEVEL_EXCERPT_REDACTED:
        return decision
    bridge_id = decision.bridge
    projection = (
        bridges.resolve_approved_abstraction(
            vault_root,
            bridge_id,
            policy=policy,
            audience=audience,
        )
        if bridge_id
        else None
    )
    if projection is None or not projection.allowed:
        return replace(
            decision,
            level=LEVEL_ABSTRACT,
            options={key: value for key, value in decision.options.items() if key != "bridge"},
            bridge=None,
            bridge_abstraction=None,
            release_reason=(
                projection.reason if projection is not None else bridges.RELEASE_UNAPPROVED
            ),
            release_grant_id=None,
            release_strip=(),
            release_dependency_digest=None,
        )
    return replace(
        decision,
        bridge_abstraction=projection.abstraction,
        release_grant_id=projection.grant.id if projection.grant else None,
        release_strip=projection.strip_identities,
        release_dependency_digest=projection.dependency_digest,
    )


def _applicable_org_ceiling(policy: Policy, decision: Decision) -> int:
    participating = set(decision.rule_ids)
    return min(
        (
            rule.ceiling
            for rule in policy.rules
            if rule.kind == "org_cap" and rule.id in participating
        ),
        default=DISCLOSURE_MAX,
    )


def _mint_escalation_quietly(
    vault_root: Path,
    *,
    rel_path: str,
    who: RequestPrincipal,
    purpose: str | None,
    decision: Decision,
    requested_level: int,
    org_ceiling: int,
    expected_content_hash: str | None = None,
) -> str | None:
    context = who.verified_authorization_session
    if not isinstance(
        context,
        authorization_session_lifecycle.AuthorizationSessionContext,
    ):
        return tokens.mint_quietly(
            vault_root,
            paths=[rel_path],
            audience=who.audience_id,
            max_level=requested_level,
            authorization_session=who.authorization_session_id,
            purpose=purpose,
            org_ceiling=org_ceiling,
        )
    connection: sqlite3.Connection | None = None
    try:
        now = int(__import__("time").time())
        custody = authorization_custody.load_authorization_custody(vault_root, now=now)
        if (
            custody.keyring.cell_id != context.cell_id
            or custody.keyring.logical_vault_id != context.logical_vault_id
            or custody.keyring.keyring_id != context.keyring_id
        ):
            return None
        connection = store.open_authorization_session_connection(vault_root)
        if expected_content_hash is None:
            fingerprint = hashlib.sha256(_page_bytes(vault_root, rel_path)).hexdigest()
        elif re.fullmatch(r"[0-9a-f]{64}", expected_content_hash):
            fingerprint = expected_content_hash
        else:
            return None
        expires_at = min(
            context.expires_at,
            now + tokens.DEFAULT_TTL_SECONDS,
        )
        if expires_at <= now:
            return None
        return authorization_session_authority.mint_escalation_token(
            connection=connection,
            context=context,
            signing_key=custody.keyring.active_key.key,
            audience=who.audience_id,
            purpose=purpose,
            max_level=requested_level,
            org_ceiling=org_ceiling,
            paths=(rel_path,),
            fingerprints=(fingerprint,),
            scope_ids=tuple(sorted(decision.scope_ids)),
            now=now,
            expires_at=expires_at,
        )
    except (
        authorization_custody.AuthorizationCustodyUnavailable,
        authorization_session_lifecycle.AuthorizationSessionUnavailable,
        FileNotFoundError,
        OSError,
        sqlite3.Error,
        store.UnsupportedGovernanceSchema,
    ):
        return None
    finally:
        if connection is not None:
            connection.close()


def _active_grants_for_snapshot(
    vault_root: Path,
    *,
    policy: Policy,
    audience: str,
    purpose: str | None,
    rel_path: str,
    content_hash: str | None,
    scope_ids: Iterable[str],
    authorization_context: authorization_session_lifecycle.AuthorizationSessionContext | None,
    grant_index: authorization_session_authority.SessionGrantIndex | None = None,
) -> tuple[list[policy_module.StandingGrant], str]:
    """Resolve request-local grants against one exact content/membership snapshot."""

    active_grants = list(policy.grants)
    session_identity = (
        "v3-session-grants-unscoped" if authorization_context is None else "no-session-grants"
    )
    if authorization_context is None or content_hash is None:
        return active_grants, session_identity

    now = int(time.time())
    if grant_index is not None:
        session_grants, session_identity = grant_index.exact(
            rel_path, content_hash, tuple(sorted(scope_ids)), context=authorization_context,
            audience=audience, purpose=purpose, policy_fingerprint=policy.fingerprint, now=now,
        )
    else:
        connection: sqlite3.Connection | None = None
        try:
            connection = store.open_authorization_session_read_connection(vault_root)
            session_grants, session_identity = authorization_session_authority.active_session_grants(
                connection=connection,
                context=authorization_context,
                audience=audience,
                purpose=purpose,
                path=rel_path,
                fingerprint=content_hash,
                scope_ids=tuple(sorted(scope_ids)),
                policy_fingerprint=policy.fingerprint,
                now=now,
            )
        except (
            authorization_session_lifecycle.AuthorizationSessionUnavailable,
            FileNotFoundError,
            OSError,
            sqlite3.Error,
            store.UnsupportedGovernanceSchema,
        ):
            session_grants = ()
            session_identity = "session-authority-unavailable"
        finally:
            if connection is not None:
                connection.close()
    active_grants.extend(
        policy_module.StandingGrant(
            id=grant.grant_id,
            source="authorization-session",
            scope_ids=grant.scope_ids,
            audience=grant.audience,
            ceiling=grant.ceiling,
        )
        for grant in session_grants
    )
    return active_grants, session_identity


def canonical_subject_notices(
    vault_root: Path, entries: Iterable[tuple[str, Any, str, Decision]], *,
    policy: Policy, principal: RequestPrincipal, purpose: str | None,
    resolve_fingerprint: Callable[[Any], str] | None = None,
) -> list[dict[str, Any]]:
    """Finalize a committed canonical inspection after its read snapshots close."""
    from ..collection_store.preview import bound_writer

    writer = bound_writer(vault_root)
    verified = isinstance(principal.verified_authorization_session,
                          authorization_session_lifecycle.AuthorizationSessionContext)
    collector = _collector()
    # Pure receipt metadata is shared only inside this call. Unknown JSON types
    # bypass the memo so Python equality cannot collapse distinct JSON identities.
    profiles: dict[tuple[Any, ...], dict[str, Any]] = {}
    notices = []
    for identity, fingerprint, payload_hash, decision in entries:
        outcome = "release_authorized" if decision.level >= LEVEL_FULL else "withheld"
        if collector is not None:
            if _claim_path_outcome(collector, identity, outcome, decision.level):
                reusable = (type(decision.level) is int and type(decision.scope_ids) is tuple
                            and all(type(value) is str for value in decision.scope_ids)
                            and all(value is None or type(value) is str for value in
                                    (decision.release_grant_id, decision.release_dependency_digest)))
                key = (decision.level, decision.scope_ids, decision.release_grant_id,
                       decision.release_dependency_digest) if reusable else None
                template = profiles.get(key) if reusable else None
                if template is None:
                    template = _decision_receipt_dimensions(
                        vault_root, decision=decision, policy=policy,
                        audience=principal.audience_id, outcome=outcome,
                        purpose=purpose, purpose_is_bound=True,
                    )
                    if reusable and len(profiles) < 128:
                        profiles[key] = template
                last = collector.outcomes[-1] if collector.outcomes else None
                if isinstance(last, _DisclosureBatch) and last.value is template:
                    last.content_hashes.append(payload_hash)
                else:
                    collector.outcomes.append(_DisclosureBatch(template, [payload_hash]))
        if not 0 < decision.level < LEVEL_FULL:
            continue
        notice = _notice(decision.level, rule_ids=decision.rule_ids,
                         scope_label=_scope_label(policy, decision), options=decision.options,
                         bridge_abstraction=None)
        if verified and writer is not None and not writer.connection.in_transaction:
            token = _mint_escalation_quietly(
                vault_root, rel_path=identity, who=principal, purpose=purpose, decision=decision,
                requested_level=LEVEL_FULL, org_ceiling=_applicable_org_ceiling(policy, decision),
                expected_content_hash=(resolve_fingerprint(fingerprint) if resolve_fingerprint is not None
                                       else fingerprint() if callable(fingerprint) else fingerprint),
            )
            if token is not None:
                notice["escalation_token"] = token
        notices.append(notice)
    return notices


def _is_markdown_path(rel_path: str) -> bool:
    """The ONE markdown-suffix predicate, case-insensitive.

    Every other place in this release plane that needs to know whether a
    path names a markdown page reuses this — `_decide_path` itself, and the
    packet-reference candidate/interpretation logic below — so the test is
    never restated (and never case-sensitively, which `Secret.MD` needed).
    """
    return rel_path.lower().endswith(".md")


def unrestricted_content_access(vault_root: Path, who: RequestPrincipal) -> bool:
    """Whole-corpus access requires both current RAW authority and the connector ceiling."""
    return (raw_protection.has_unrestricted_access(vault_root, who)
            and connector_boundary.unrestricted(vault_root, who))


def unrestricted_source_access(
    vault_root: Path, *, purpose: str | None, principal: RequestPrincipal | None = None,
) -> bool:
    """Whether the caller may use the raw source fast path."""
    policy = policy_module.load(Path(vault_root))
    who = (principal if principal is not None else effective_principal()).with_purpose(purpose)
    return policy_empty_without_writer(vault_root, policy) and unrestricted_content_access(vault_root, who)


def _current_unrestricted_source_access(
    vault_root: Path, *, purpose: str | None, principal: RequestPrincipal | None = None,
) -> bool:
    with state_paths.outside_resolution_scope(), policy_module.outside_request_policy_snapshot():
        return unrestricted_source_access(vault_root, purpose=purpose, principal=principal)


_PROMOTION_UNAVAILABLE_PATHS = object()


@contextmanager
def _candidate_file_proof(
    vault_root: Path, path: str, on_unavailable: Callable[[], None] | None = None,
) -> Iterator[Callable[[], None] | None]:
    """Keep a temporary file refusal local to one candidate in a pinned promotion read."""
    from ..cli_ops import OpError
    from ..vault_store import read as store_read

    memo = store_read.request_memo(vault_root)
    if memo is None or reserved_paths.identity_projection_wait(vault_root) <= 0:
        yield on_unavailable
        return

    def unavailable() -> None:
        memo.setdefault(_PROMOTION_UNAVAILABLE_PATHS, set()).add(path)
        if on_unavailable is not None:
            on_unavailable()

    try:
        with reserved_paths.without_identity_catalogue_wait():
            yield unavailable
    except OpError as error:
        if not reserved_paths.is_identity_warming(error):
            raise
        unavailable()


def _access_withholds(vault_root: Path, path: str, who: RequestPrincipal) -> bool:
    """Whether `_access.yaml` withholds `path` from `who`, a restricted caller.

    `content_permits` asks this, so every decision about one path has it. The store's governed views
    ask the same of the pages that they cut (`admitted_view.AdmittedView.excludes`). An unrestricted
    owner's answers ask neither.
    """
    indexable = access.request_indexable_filter(vault_root)[1]
    if indexable is None or indexable(path):
        return False
    state_paths.note_live_read()  # the caller's rights can come from the live authorization session
    return caller_restricted(vault_root, principal=who)


def excluded_parents(vault_root: Path, who: RequestPrincipal) -> AbstractContextManager[None]:
    """Read scopes for `who`: a parent that `_access.yaml` withholds counts as a missing one."""
    if access.request_indexable_filter(vault_root)[1] is None:
        return nullcontext()
    return membership_module.parents_withheld_by(lambda parent: _access_withholds(vault_root, parent, who))


def _access_withholds_filter(vault_root: Path, who: RequestPrincipal) -> Callable[[str], bool]:
    """`_access_withholds` for each path of one walk.

    Inside a request scope the file's answer is pinned, so the walk reads it once; outside that
    scope each path reads the live file, as `connector_boundary.permits_filter` reads the live
    configuration.
    """
    scope = state_paths.request_memo_scope()
    indexable = None if scope is None else access.request_indexable_filter(vault_root)[1]

    def withholds(path: str) -> bool:
        if scope is None or state_paths.request_memo_scope() is not scope:
            return _access_withholds(vault_root, path, who)
        return (indexable is not None and not indexable(path)
                and _access_withholds(vault_root, path, who))

    return withholds


def _access_identity(vault_root: Path, who: RequestPrincipal) -> tuple:
    """What the key of a kept verdict names for a caller that something can be withheld from; nothing for another.

    That caller shares no kept verdict with one that nothing can be withheld from: `_access.yaml`, which the key
    names while it hides a page, and the page beside a captured file decide for the first alone.
    """
    if not caller_restricted(vault_root, principal=who):
        return ()
    fingerprint, indexable = access.request_indexable_filter(vault_root)
    return ("restricted",) if indexable is None else ("restricted", ("access", fingerprint))


def _named_as_absent(vault_root: Path, path: str, who: RequestPrincipal, policy: Policy) -> bool:
    """Whether a text keeps its reference to `path`, an excluded page of a vault without rules.

    No answer of such a vault marks or drops a reference to an absent page. Doing so for an excluded
    page would tell that the page exists.
    """
    return (_access_withholds(vault_root, path, who)
            and _file_policy_empty(vault_root, policy, principal=who))


def _independent_content_permits(vault_root: Path, path: str, who: RequestPrincipal, *,
                                 snapshot: bytes | None = None, derived: bool = False, artifact_copy: reserved_paths.GenericFileCopy | None = None) -> bool:
    """Independent content floors cannot be widened by owner status or grants."""
    return (connector_boundary.permits(vault_root, path, who, content=snapshot, artifact_copy=artifact_copy)
            and raw_protection.permits(vault_root, path, who, snapshot=snapshot, derived=derived, artifact_copy=artifact_copy))


def _container_parents_permit(vault_root: Path, path: str, who: RequestPrincipal, *,
                              snapshot: bytes | None = None, artifact_copy: reserved_paths.GenericFileCopy | None = None,
                              on_unavailable: Callable[[], None] | None = None) -> bool:
    """A container member's current parents meet every content floor before the member does."""
    from .. import document_containers

    try:
        dependency = document_containers.parent_for_path(vault_root, path, content=snapshot, artifact_copy=artifact_copy)
    except ValueError:
        return False
    except (OSError, reserved_paths.ReservedPathLeafError):
        if on_unavailable is not None:
            on_unavailable()
        return False
    return dependency is None or all(
        content_permits(vault_root, parent, who, on_unavailable=on_unavailable) for parent in dependency
    )


def _registry_bytes_permitted(vault_root: Path, path: str, who: RequestPrincipal) -> bool:
    """Whether `who` may read a cross-registry table's raw bytes at `path`; a read request decides each table once."""
    if not path.casefold().endswith(".yaml"):
        return True
    state_paths.note_live_read()  # the registry binding is read from the vault, which no request scope pins
    from ..vocabulary import instances

    spec = instances.cross_registry_storage(Path(vault_root), path)
    if spec is None:
        return True
    from ..vocabulary.contract import raw_registry_refusal

    return raw_registry_refusal(Path(vault_root), spec, principal=who) is None


@dataclass(slots=True)
class _GuardPass:
    """The pages whose content floors one terminal guard call has passed, for the callers it passed them for."""

    vault_root: Path
    pins: tuple[object, ...]
    live: list[int]
    passed: set[tuple[str, RequestPrincipal]]


_GUARD_PASS: ContextVar[_GuardPass | None] = ContextVar("exomem_guard_pass", default=None)


def _request_pins(vault_root: Path) -> tuple[object, ...] | None:
    """The two scopes that pin the state a content floor reads (the store snapshot, the host state), or None unless both are open."""
    from ..vault_store import read as store_read

    pins = (store_read.request_memo(vault_root), state_paths.request_memo_scope())
    return None if any(pin is None for pin in pins) else pins


@contextmanager
def one_guard_pass(vault_root: Path) -> Iterator[None]:
    """Within one terminal guard call, a content floor that a page passed for a caller is not asked again for that page.

    `content_permits` is asked twice per page there (the floor check, then the page's own decision), and the repeat
    costs as much as the first answer. The pass belongs to this call alone: it ends with the call, and nothing else
    reads it (not the listing, not another request). The guard still decides every page itself.

    A kept answer is the page's path and the whole principal (the key) with these inputs: the stored page and its
    claim metadata (the request's store snapshot) and the connector ceiling (the host-state scope). Both scopes pin
    their state for the request, so a repeat reads what the first answer read; the pass applies only while both are
    the scopes it opened under. A floor that reads anything else (the live authorization session, a RAW page's
    binding, the policy a restricted caller meets, a container parent on disk, held report evidence, a registry
    file, a connector read outside the host-state scope) calls `state_paths.note_live_read`. The pass keeps an
    answer only when it was `True` and no floor made such a read while it was decided, so an unavailable read
    (also a mark) and a refusal are asked again and a retry can lift them. Correctness rests on those marks, not
    on a list of pages.
    """
    root = Path(vault_root)
    pins = _request_pins(root)
    if pins is None:
        yield
        return
    with state_paths.counting_live_reads() as live:
        token = _GUARD_PASS.set(_GuardPass(root, pins, live, set()))
        try:
            yield
        finally:
            _GUARD_PASS.reset(token)


def _guard_pass_for(vault_root: Path) -> _GuardPass | None:
    """This guard call's pass, while the request scopes it opened under are still the ones in force."""
    current = _GUARD_PASS.get()
    if current is None or current.vault_root != Path(vault_root):
        return None
    pins = _request_pins(current.vault_root)
    if pins is None or any(now is not then for now, then in zip(pins, current.pins, strict=True)):
        return None
    return current


def stored_spelling(path: str) -> bool:
    """Whether `path` is written as the vault stores a path. A folder may end in one slash."""
    parts = PurePosixPath(path)
    return (not parts.is_absolute() and ".." not in parts.parts and "\\" not in path
            and path in (parts.as_posix(), f"{parts.as_posix()}/"))


def _held_as_page(vault_root: Path, path: str, who: RequestPrincipal,
                  artifact_copy: reserved_paths.GenericFileCopy | None) -> bool:
    """Whether a held copy is a file that this restricted caller could also ask for as a page.

    Such a file has two decisions, as an original and as a page, and the narrower one is the answer.
    """
    if artifact_copy is None or not _is_markdown_path(path) or not caller_restricted(vault_root, principal=who):
        return False
    from ..collection_store.connection import CollectionStoreError

    try:
        return not _file_policy_empty(vault_root, policy_module.load(vault_root), rel_path=path)
    except CollectionStoreError:
        return True  # The file cannot be placed, so nothing exempts it.


def _held_bytes(artifact_copy: reserved_paths.GenericFileCopy, length: int) -> bytes:
    """The first `length` bytes of a held copy."""
    if artifact_copy.private_path is None:
        return reserved_paths.read_held(artifact_copy, 0, length)
    with artifact_copy.private_path.open("rb") as copied:
        return copied.read(length)


def _held_page_text(artifact_copy: reserved_paths.GenericFileCopy) -> bytes | None:
    """The whole held file for the decision on it as a page. None when it is too long to decide or cannot be read."""
    if artifact_copy.size > _MAX_DECIDED_TEXT:
        return None
    try:
        return _held_bytes(artifact_copy, artifact_copy.size)
    except (OSError, reserved_paths.ReservedPathLeafError):
        return None


def content_permits(vault_root: Path, path: str, who: RequestPrincipal, *,
                    snapshot: bytes | None = None, derived: bool = False,
                    artifact_copy: reserved_paths.GenericFileCopy | None = None,
                    on_unavailable: Callable[[], None] | None = None,
                    _registry_projection: bool = False) -> bool:
    """Apply `_access.yaml`, current container dependencies and content floors to a real path.

    A held Markdown file is judged as an original and as the page that it also is; both must pass.
    Rules name an item by its stored path, so a restricted caller gets no answer for another spelling of it.
    """
    if not stored_spelling(path) and caller_restricted(vault_root, principal=who):
        return False
    if _held_as_page(vault_root, path, who, artifact_copy):
        text = _held_page_text(artifact_copy)
        if text is None or not _content_permits(vault_root, path, who, snapshot=text, on_unavailable=on_unavailable):
            return False
    current = None if snapshot is not None or derived or artifact_copy is not None or _registry_projection else _guard_pass_for(vault_root)
    if current is None:
        return _content_permits(vault_root, path, who, snapshot=snapshot, derived=derived, artifact_copy=artifact_copy,
                                on_unavailable=on_unavailable, _registry_projection=_registry_projection)
    # Inputs of a floor answer: page path, whole principal (this key), stored page + claim (store snapshot), connector ceiling (host scope).
    key = (path, who)
    if key in current.passed:
        return True

    def note_unavailable() -> None:
        state_paths.note_live_read()
        if on_unavailable is not None:
            on_unavailable()

    before = current.live[0]
    permitted = _content_permits(vault_root, path, who, on_unavailable=note_unavailable)
    if permitted and current.live[0] == before:
        current.passed.add(key)
    return permitted


def _content_permits(vault_root: Path, path: str, who: RequestPrincipal, *,
                     snapshot: bytes | None = None, derived: bool = False,
                     artifact_copy: reserved_paths.GenericFileCopy | None = None,
                     on_unavailable: Callable[[], None] | None = None,
                     _registry_projection: bool = False) -> bool:
    if _access_withholds(vault_root, path, who):
        return False
    if not _registry_projection and not _registry_bytes_permitted(vault_root, path, who):
        return False
    with _candidate_file_proof(vault_root, path, on_unavailable) as unavailable:
        if snapshot is None and artifact_copy is None and not derived:
            held = _held_fast_evidence(vault_root, path)
            if held is not None:
                from .. import document_containers

                # Held scopes replay against the live ceiling so a connector change still narrows the row,
                # and a container member's current parents meet every content floor first.
                parents = document_containers.parent_paths(held.parent) or ()
                return (all(content_permits(vault_root, parent, who, on_unavailable=unavailable)
                            for parent in parents)
                        and connector_boundary.permits_scope_sets(vault_root, path, who, tuple(held.scopes))
                        and raw_protection.permits(vault_root, path, who))
        return (_container_parents_permit(vault_root, path, who, snapshot=snapshot, artifact_copy=artifact_copy,
                                          on_unavailable=unavailable)
                and _independent_content_permits(vault_root, path, who, snapshot=snapshot, derived=derived, artifact_copy=artifact_copy))
    return False


def content_permits_filter(
    vault_root: Path, who: RequestPrincipal, *,
    read_page: Callable[[str], bytes] | None = None, on_unavailable: Callable[[], None] | None = None,
) -> Callable[[str], bool]:
    """`content_permits` for each path of one walk.

    Inside a request scope the connector snapshot and `_access.yaml` are read once for the walk;
    see `connector_boundary.permits_filter`. In that scope the filter also
    keeps each path's container verdict: a maps activation asks one caller
    view about every catalogue page twice, once for the map and once for the
    turn slice's ranking, and the container check was most of each decision.
    The member's own connector and RAW checks stay live; its parents' floors
    are part of the kept verdict. Outside the scope nothing is kept.
    """
    boundary = connector_boundary.permits_filter(vault_root, who)
    access_withholds = _access_withholds_filter(vault_root, who)
    scope = state_paths.request_memo_scope()
    containers: dict[str, bool] = {}

    def containers_permit(path: str, unavailable: Callable[[], None] | None) -> bool:
        if read_page is not None:
            return _container_parents_permit(vault_root, path, who, snapshot=read_page(path),
                                             on_unavailable=unavailable)
        if scope is None or state_paths.request_memo_scope() is not scope:
            return _container_parents_permit(vault_root, path, who, on_unavailable=unavailable)
        verdict = containers.get(path)
        if verdict is None:
            verdict = _container_parents_permit(vault_root, path, who, on_unavailable=unavailable)
            if verdict:
                containers[path] = True
        return verdict

    def permits(path: str) -> bool:
        if access_withholds(path) or not _registry_bytes_permitted(vault_root, path, who):
            return False
        with _candidate_file_proof(vault_root, path, on_unavailable) as unavailable:
            return containers_permit(path, unavailable) and boundary(path) and raw_protection.permits(vault_root, path, who)
        return False

    return permits


def _page_local_path(
    vault_root: Path, rel_path: str, *, withheld: bool, who: RequestPrincipal | None = None,
) -> bool:
    """Whether a verdict for this path can depend on the page's own bytes alone.

    Markdown only: a binary is classified from companions, which are other pages.
    So is a captured Markdown file that has a page beside it, except for a caller `who`
    that nothing can be withheld from: that page says nothing about its answer, and
    the key of a kept verdict names such a caller apart (`_access_identity`).
    A RAW-marked path reads a live authorization session and its companion. A
    bound collection writer decides from its own operation. A path in a
    collection's placement layer is decided from the store's database while a
    store owns it and is withheld outright while the store is down, and a file
    page there can become store-owned without one byte changing, so no verdict
    there is the page's own; `ownership.relevant` reads the path alone. A scene
    frame or a further part of a Source also takes the scopes of its video or
    its Source, which can change while its own bytes stay. A
    withheld verdict also needs a readable page: the content floors refuse a
    read error the same way they refuse a restricted page, and a refusal that a
    retry could lift must not outlast the retry.
    """
    if (not _is_markdown_path(rel_path) or not _receipt_ordinary_path(vault_root, rel_path)
            or membership_module.may_inherit(rel_path)):
        return False
    if (membership_module.is_captured_text(rel_path)
            and (who is None or caller_restricted(vault_root, principal=who))
            and membership_module.has_page_beside(vault_root, rel_path)):
        return False
    if withheld:
        from ..vault_store import read

        memo = read.request_memo(vault_root)
        if memo is not None and rel_path in memo.get(_PROMOTION_UNAVAILABLE_PATHS, ()):
            return False
        try:
            if read.owned_meta(vault_root, rel_path) is None:
                with open(Path(vault_root) / rel_path, "rb"):
                    pass
        except OSError:
            return False
    return True


def _readable_pages(vault_root: Path, rel_paths: Iterable[str]) -> set[str]:
    """The paths of `rel_paths` that `_page_local_path(..., withheld=True)` accepts, decided together.

    The caller has already passed each path through `_page_local_path(..., withheld=False)`, the path-only
    tests. What remains of the withheld branch is two conditions, kept here in its order:
    a path that this request's pinned promotion read marked unavailable is refused; and a page
    must be readable, which is the store holding a row for a path that it serves (`read.owned_meta`:
    no row refuses), or the file opening for any other path. The store's pages are proved from one
    batched metadata read in the request's snapshot, where the unbatched proof asks once per page.
    A store that cannot be reached refuses its pages: a wrong refusal costs one unit decided live, a
    wrong acceptance would be a held verdict that outlives a refusal. `tests/test_held_verdict_readability.py`
    keeps this equal to `_page_local_path` page by page.
    """
    from ..vault_store import read

    root = Path(vault_root)
    memo = read.request_memo(root)
    refused = () if memo is None else memo.get(_PROMOTION_UNAVAILABLE_PATHS, ())
    wanted = [path for path in dict.fromkeys(rel_paths) if path not in refused]
    served = read.serves_many(root, wanted)
    readable: set[str] = set()
    stored = [path for path in wanted if served[path]]
    if stored:
        try:
            with read.snapshot(root) as view:
                readable.update(view.page_metas(stored))
        except OSError:
            pass
    for path in wanted:
        if served[path]:
            continue
        # A page outside the store has only its file to prove it readable, and only an open does: the open stays.
        try:
            with open(root / path, "rb"):
                pass
        except OSError:
            continue
        readable.add(path)
    return readable


def _decision_is_page_local(decision: Decision) -> bool:
    """Whether a decision read nothing beyond the page's scope membership, the policy and the caller.

    A bridge is approved against the pages it summarises, so a decision that
    carries bridge state also depends on other pages. Every other level comes
    from the page's scope membership and the standing rules alone. The membership
    can read a parent page too: `_page_local_path` refuses those paths, so a kept
    verdict needs both tests.
    """
    return (decision.level != LEVEL_EXCERPT_REDACTED and decision.bridge is None
            and decision.release_reason is None and decision.release_grant_id is None
            and decision.release_dependency_digest is None and not decision.release_strip)


def content_admission(vault_root: Path, who: RequestPrincipal) -> AdmittedPredicate:
    """`content_permits` for one caller, offered to the catalogue for publication.

    The verdict of a markdown page that is not RAW-marked is a function of the
    policy, the connector boundary, the page, under a class policy the
    classes the page inherits, and `_access.yaml` where it withholds a page
    from the caller, so `Admission` names exactly those and the catalogue
    reuses it until one of them changes.
    """
    root = Path(vault_root)
    compiled = policy_module.load(root)

    def identity() -> tuple | None:
        if compiled.blocked or compiled.conflicted or bound_writer(root) is not None:
            return None
        try:
            boundary = connector_boundary.admission_identity(root, who)
        except connector_boundary.BoundaryUnavailable:
            return None
        if (lineage := _lineage_identity(root, compiled)) is None:
            return None
        return ("content-floor", str(root), compiled.fingerprint, boundary, *lineage,
                *_access_identity(root, who))

    def decide(rel_path: str, publish: bool) -> tuple[bool, bool]:
        allowed = content_permits(root, rel_path, who)
        return allowed, publish and _page_local_path(root, rel_path, withheld=not allowed, who=who)

    return AdmittedPredicate(Admission(identity, decide, lambda paths, publish: _stored_admission_many(
        root, paths, publish, policy=compiled, who=who, identity=identity, scalar=decide, content_only=True,
    )))


def name_lookup_required(vault_root: Path) -> bool:
    """Whether `direct_text_references_verdict` resolves prose names through the lookup index."""
    root = Path(vault_root)
    return not _file_policy_empty(root, policy_module.load(root))


def _file_policy_empty(
    vault_root: Path,
    policy: Policy,
    *,
    rel_path: str | None = None,
    principal: RequestPrincipal | None = None,
) -> bool:
    from ..collection_store import ownership

    if rel_path is not None:
        return policy.empty and ownership.owned(vault_root, rel_path) is None
    if not policy.empty:
        return False
    # The AND of the per-path answers above, which a bound writer does not change: a store that routes no path
    # leaves each one the empty-policy answer. Under a bound writer a caller that RAW or a connector ceiling
    # restricts keeps the gate, as it always has, so only an unrestricted caller's answers change. `principal` is
    # the caller being decided, which can differ from the request's own, as for a context provider. A caller that
    # no surface bound resolves to the most restrictive one here: `caller_restricted(None)` would read it as
    # unrestricted wherever no connector boundary is armed. When this fires wrongly, an owner-local path that
    # forgot to bind gets an empty result under a bound writer: the owner sees a missing answer, never a leak.
    if bound_writer(vault_root) is not None and caller_restricted(
        vault_root, principal=principal if principal is not None else effective_principal()
    ):
        return False
    return ownership.routes_no_path(vault_root)



def whole_vault_policy_empty(vault_root: Path, policy: Policy, *, principal: RequestPrincipal | None = None) -> bool:
    """Whether no rule can withhold any page of the vault from `principal`: the whole-vault release gate is open.

    The same answer the release guards in this module use, for a caller outside it.
    """
    return _file_policy_empty(vault_root, policy, principal=principal)

#: How a command's store-owned pages share one store request (`collection_store.preview.Batch`). A call that
#: leaves `tombstones` out means the set the command read once, not the live set at that call.
_PINNED_TOMBSTONES = {"tombstones": lambda vault_root: lifecycle.tombstoned_paths(vault_root)}
#: `expected_content_hash` is checked against the page's own bytes, and a page copy belongs to the one page it copies.
_DECIDE_PATH_BATCH = Batch(
    pinned=_PINNED_TOMBSTONES,
    expects_hash="expected_content_hash",
    alone=lambda kwargs: kwargs.get("artifact_copy") is not None or kwargs.get("page_snapshot") is not None,
    effects=frozenset({"on_unavailable"}),
)


def container_parent_allows(
    vault_root: Path, rel_path: str, *, policy: Policy, principal: RequestPrincipal,
    purpose: str | None, content: bytes | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None, binding: originals.BinaryBinding | None = None,
) -> bool:
    """Meet current parent authority before any cached child disclosure or model scoring.

    A stored Markdown original has the page that describes it for a parent: a limited caller reads it with that page.
    ``binding`` is a container member's parent that release already validated from held evidence,
    so the member's own bytes need no second read; it is still rechecked below.
    """
    from .. import document_containers

    try:
        parent = binding if binding is not None else document_containers.parent_binding_for_path(
            vault_root, rel_path, content=content, artifact_copy=artifact_copy)
        if parent is None:
            return artifact_copy is not None or captured_page_permits(vault_root, rel_path, principal, purpose=purpose)
        # Recheck the validated binding before using its fingerprint without a local inode.
        parent = document_containers._require_identity(vault_root, parent.path, parent.sha256, parent.size)
    except (ValueError, OSError, reserved_paths.ReservedPathLeafError):
        return False
    if _release_level_for_path_only_snapshot(
        vault_root, parent.path, policy=policy, principal=principal, purpose=purpose,
        content_fingerprint=parent.sha256,
    ) < LEVEL_FULL:
        return False  # A parent's excerpt cannot authorize an intact payload or its complete extracted text.
    decision = _decide_path(
        vault_root, originals.sidecar_path(Path(parent.path)).as_posix(),
        policy=policy, audience=principal.audience_id, purpose=purpose,
        grants_hash=_grants_hash(policy), authorization_session=principal.authorization_session_id,
        authorization_context=principal.verified_authorization_session, principal=principal,
    )
    return decision is not None and decision.level >= LEVEL_FULL


def _page_bytes(vault_root: Path, rel_path: str) -> bytes:
    """The bytes of the page at ``rel_path``: the store's page when the store serves it, else the
    file's.

    A page that the store serves but lacks raises ``FileNotFoundError``, as a missing file does.
    """
    from ..vault_store import read

    stored = read.owned_bytes(vault_root, rel_path)
    if stored is None and not _is_markdown_path(rel_path):
        from .. import media_store, reserved_paths

        try:
            return media_store.read_original_bytes(vault_root, rel_path).data
        except reserved_paths.ReservedPathLeafError as error:
            raise OSError("original bytes are unavailable") from error
    return (vault_root / rel_path).read_bytes() if stored is None else stored


def _markdown_scopes(
    vault_root: Path, rel_path: str, policy: Policy, *, raw: bytes | None, content_hash: str, mtime: float,
    unproven: frozenset[str] | None = None,
) -> frozenset[str] | None:
    """The scopes of the Markdown page whose current bytes are ``raw``; None when they do not decode.

    Raises ``membership.MembershipUnresolved`` when its membership cannot be decided. `unproven` is as in
    ``membership.evaluate``.
    """
    full_path = vault_root / rel_path
    scope_ids = membership_module.cached_snapshot_membership(
        vault_root, find_corpus.page_relative_path(full_path, vault_root), policy, content_hash=content_hash,
        unproven=unproven,
    )
    if scope_ids is None:
        page = find_corpus._parse_page_after_checkpoint(full_path, mtime, vault_root, content=raw)
        if page is None:
            return None
        scope_ids = membership_module.evaluate_snapshot(page, policy, content_hash=content_hash, unproven=unproven)
    return scope_ids


def _item_page_bytes(vault_root: Path, rel_path: str) -> tuple[bytes, str]:
    """The bytes and sha256 of a Records item page, read as the item adapter reads it.

    One bounded read through `record_item_cache`, which the adapter's own read of the same item then
    hits, so the verdict is made from the bytes the adapter serves and a settled item is read once. An
    item that read refuses (over the adapter's limit, or a guard error) falls back to the whole-page
    read, which keeps the verdict that read gives.
    """
    from .. import record_formats, record_item_cache

    try:
        raw, digest, _guard = record_item_cache.read_item(
            vault_root, rel_path, limit=record_formats._MAX_ITEM_BYTES
        )
    except (vault.PathGuardError, OSError):
        raw = _page_bytes(vault_root, rel_path)
        digest = hashlib.sha256(raw).hexdigest()
    return raw, digest


def page_scopes(
    vault_root: Path, rel_path: str, policy: Policy, *, item: bool = False, unproven: frozenset[str] | None = None,
) -> tuple[frozenset[str], str] | None:
    """The scopes of the Markdown page at ``rel_path`` and the sha256 of the bytes they were read from.

    A read classifies a page from its own bytes, so a scope that selects by tag, project or type
    places it here exactly as it does for the read. None when ``rel_path`` names no Markdown page or
    its bytes cannot be read or decoded; raises ``membership.MembershipUnresolved`` when its
    membership cannot be decided. `item` reads the page as a Records item reader does (`_item_page_bytes`), and
    `unproven` is as in ``membership.evaluate``.
    """
    if not _is_markdown_path(rel_path):
        return None
    full_path = vault_root / rel_path
    try:
        st = find_corpus.page_stat(full_path, vault_root)
        if item:
            raw, digest = _item_page_bytes(vault_root, rel_path)
        else:
            raw = _page_bytes(vault_root, rel_path)
            digest = hashlib.sha256(raw).hexdigest()
    except OSError:
        return None
    scope_ids = _markdown_scopes(vault_root, rel_path, policy, raw=raw, content_hash=digest, mtime=st.st_mtime,
                                 unproven=unproven)
    return None if scope_ids is None else (scope_ids, digest)


def _refused_by_its_reader(vault_root: Path, rel_path: str) -> bool:
    """Whether the Records item reader refuses the page's own bytes: they cannot be read, fail its decode,
    or fail its strict frontmatter parse. It asks the reader's own functions, so the two cannot drift."""
    from .. import record_formats, record_item_cache
    from .. import structured_collections as collections

    try:
        # Not `_item_page_bytes`: its whole-page fallback would read an item that the reader refuses (over
        # its byte cap, or reached through a link) and so clear it; the guard error is the reader's refusal.
        raw, digest, _guard = record_item_cache.read_item(
            vault_root, rel_path, limit=record_formats._MAX_ITEM_BYTES
        )
        record_item_cache.parsed_frontmatter(digest, record_formats._decode_item_bytes(raw))
    except (vault.PathGuardError, OSError, collections.CollectionError, vault.FrontmatterError):
        return True
    return False


def _page_present(vault_root: Path, rel_path: str) -> bool:
    """Whether `rel_path` names a page that exists; a path that cannot be checked counts as present, so its bytes decide."""
    try:
        vault.resolve_under_vault(vault_root, rel_path, must_exist=True, must_be_file=True)
    except vault.VaultPathError as error:
        return error.code != "NOT_FOUND"
    return True


def file_scopes(
    vault_root: Path, rel_path: str, policy: Policy, *, item: bool = False, unproven: frozenset[str] | None = None,
) -> tuple[frozenset[str], str | None]:
    """The scopes of the file at `rel_path`, and the sha256 of the bytes that placed it; None when its path did.

    A Markdown page's tags, type, identity and container claim are in its bytes, so under a policy with
    scopes its bytes decide, exactly as a page read does. Other files, and a deleted page whose history
    only its path can place, keep the path placement. Raises `membership.MembershipUnresolved` when the
    file cannot be placed. `item` places a page for a Records item reader (`page_scopes`), and `unproven` is as in
    `membership.evaluate`.
    """
    if (_is_markdown_path(rel_path) and not policy.empty and bool(policy.scopes)
            and _page_present(vault_root, rel_path)):
        found = page_scopes(vault_root, rel_path, policy, item=item, unproven=unproven)
        if found is None:
            raise membership_module.MembershipUnresolved("the page's bytes cannot be read or decoded")
        return found
    return membership_module.evaluate_path_only(
        vault_root, rel_path, policy, unproven=unproven).require_classified(), None


def _decision_from_scopes(
    scope_ids: Iterable[str], *, policy: Policy, audience: str, purpose: str | None,
    active_grants: Iterable[policy_module.StandingGrant],
) -> Decision:
    """The shared release kernel after scalar or stored-fact membership is established."""
    return decide(scope_ids, audience=audience, purpose=purpose, policy=policy, active_grants=active_grants)


#: Whether `_stored_admission_many` may take a page's scopes from its stored row (`scope_sets.placed_pages`). Only
#: `edge_view` sets it: a graph read decides every page that its edges reach, and the rows spare it one computation of
#: each page's scopes. Every other reader, the filter of a finished answer included, computes the scopes from the page's
#: own facts, so it stays an independent check of the rows.
_SCOPES_FROM_ROWS: ContextVar[bool] = ContextVar("egress_scopes_from_rows", default=False)


def _stored_admission_many(
    root: Path, paths: list[str], publish: bool, *, policy: Policy, who: RequestPrincipal,
    identity: Callable[[], object], scalar: Callable[[str, bool], tuple[bool, bool]],
    purpose: str | None = None, tombstones: frozenset[str] = frozenset(), content_only: bool = False,
    record_outcomes: bool = False, within_request: Callable[[], object] | None = None,
    minimum_level: int = RELEASE_FLOOR,
) -> dict[str, tuple[bool, bool]]:
    """Decide each ordinary scope class once; unknown facts and caller views remain scalar.

    `within_request` names the classes of a caller that `identity` cannot publish for (a bound writer, an
    empty policy). Its classes live in this request's memo alone and its verdicts are never published.
    """
    from ..vault_store import read as store_read
    from . import page_admission
    from . import scope_sets as stored_sets

    memo = store_read.request_memo(root)
    if memo is None:
        return {path: scalar(path, publish) for path in paths}
    named = identity()
    if named is None and within_request is not None:
        named, publish = within_request(), False
    collector = _collector()
    recording = record_outcomes and collector is not None and not collector.sink
    # The name of a floored page decides who may know of it, and no scope says so: the scalar chain asks it.
    ordinary = [path for path in paths if not raw_protection.floored(path)]
    # A verdict that outlives the request is never taken from a row. A row holds a page's own scopes, so a captured
    # file that it places is weighed with the page beside it below, as one with computed scopes is.
    placed = (
        stored_sets.placed_pages(root, ordinary, policy)
        if named is not None and not publish and _SCOPES_FROM_ROWS.get() else {}
    )
    scope_sets = {} if named is None else {
        **{path: page.scope_ids for path, page in placed.items()},
        **page_admission.scopes_many(root, [path for path in ordinary if path not in placed], policy, described=True),
    }
    classes = memo.setdefault(("scope-admission", named, content_only, minimum_level), {})
    bound = connector_boundary.admission_identity(root, who, policy)[0] if scope_sets else connector_boundary.Ceiling()
    check_tombstones = bool(tombstones) and not content_only
    access_withholds = _access_withholds_filter(root, who)
    answers = {}
    # A restricted caller gets a captured file only with the page beside it. A page that is released whole takes
    # nothing from the file, so the file's own class answers; any other page is weighed by the scalar chain.
    beside = page_admission.pages_beside(root, scope_sets) if caller_restricted(root, principal=who) else {}
    pages = dict.fromkeys(page for found in beside.values() for page in found)
    whole = set()
    if pages and not content_only:
        page_sets = page_admission.scopes_many(root, list(pages), policy)
        wholly = {
            scopes: connector_boundary.permits_scopes(bound, scopes) and _decision_from_scopes(
                scopes, policy=policy, audience=who.audience_id, purpose=purpose, active_grants=policy.grants,
            ).level >= LEVEL_FULL for scopes in set(page_sets.values())
        }
        whole = {page for page, scopes in page_sets.items() if wholly[scopes] and not access_withholds(page)
                 and not lifecycle.is_tombstoned_in(tombstones, page)}
    for path in paths:
        scopes = scope_sets.get(path)
        if scopes is None:
            answers[path] = scalar(path, publish)
            continue
        if scopes not in classes:
            permitted = connector_boundary.permits_scopes(bound, scopes)
            decision = None
            if permitted and not content_only:
                decision = _decision_from_scopes(
                    scopes, policy=policy, audience=who.audience_id, purpose=purpose,
                    active_grants=policy.grants,
                )
                # A simple page has no bridge that could change this decision.
                permitted = decision.level >= minimum_level
            classes[scopes] = (permitted, decision)
        permitted, decision = classes[scopes]
        if permitted and not whole.issuperset(beside.get(path, ())):
            answers[path] = scalar(path, publish)
            continue
        # A deletion and `_access.yaml` decide by the path, before the scopes of the page.
        floored = access_withholds(path) or (
            check_tombstones and lifecycle.is_tombstoned_in(tombstones, path))
        allowed = permitted and not floored
        # A governed vault records here. Under an empty policy no request reaches this recorder (the receipt tests
        # show it), so it keeps its evidence read, and `_outcome_for_decision` still drops an ordinary full release.
        if record_outcomes and not floored and decision is not None and recording:
            page = placed.get(path)
            content_hash, size = page_admission.evidence(root, path) if page is None else (page.sha256, page.size)
            _outcome_for_decision(
                root, path, decision=_resolve_l4_bridge(root, decision, policy=policy, audience=who.audience_id),
                policy=policy, audience=who.audience_id, outcome="released" if allowed else "withheld",
                principal=who, purpose=purpose, content_hash=content_hash, size=size,
            )
        answers[path] = (allowed, publish and path not in beside)
    return answers


def _withhold_warming_path(decide_path):
    @functools.wraps(decide_path)
    def guarded(vault_root: Path, rel_path: str, **kwargs):
        on_unavailable = kwargs.get("on_unavailable")
        with _candidate_file_proof(vault_root, rel_path, on_unavailable) as unavailable:
            if unavailable is not on_unavailable:
                kwargs["on_unavailable"] = unavailable
            return decide_path(vault_root, rel_path, **kwargs)
        return None

    return guarded


@canonical_read(projection=True, unavailable=lambda: Decision(DISCLOSURE_MIN), batch=_DECIDE_PATH_BATCH)
@_withhold_warming_path
def _decide_path(
    vault_root: Path,
    rel_path: str,
    *,
    policy: Policy,
    audience: str,
    purpose: str | None,
    grants_hash: str,
    authorization_session: str | None = None,
    authorization_context: authorization_session_lifecycle.AuthorizationSessionContext
    | None = None,
    expected_content_hash: str | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    tombstones: frozenset[str] | None = None,
    principal: RequestPrincipal | None = None,
    page_snapshot: bytes | None = None,
    on_unavailable: Callable[[], None] | None = None,
    grant_index: authorization_session_authority.SessionGrantIndex | None = None,
) -> Decision | None:
    """Decide one path, memoized per request identity AND page identity.

    The key must close over BOTH ends of the decision:

    - **Page identity** (`st_mtime_ns`, `st_size`). Without it, retagging a
      note into a restricted scope is a no-op for any principal already
      served: the policy fingerprint has not moved (the policy did not
      change — the *page* did), so a stale permissive decision is replayed
      for the process lifetime and revocation never takes effect. The
      kernel's own `membership._MEMO` already keys on `mtime_ns` for exactly
      this reason; this matches that precedent.
    - **`vault_root`**. `policy._content_fingerprint` hashes only each
      document's relative path and bytes, so two vaults sharing a
      `_Governance/` tree produce the SAME fingerprint. Without the root in
      the key, whichever vault is decided first wins, and vault A's
      restricted page is served at vault B's permissive level (or the
      reverse).

    The `stat()` is taken BEFORE the memo lookup — it is the cache-validity
    probe, not an afterthought — and a stat failure fails closed with `None`
    rather than falling through to a decision.
    """
    if (lifecycle.is_tombstoned(vault_root, rel_path) if tombstones is None
            else lifecycle.is_tombstoned_in(tombstones, rel_path)):
        return None
    who = principal if principal is not None else effective_principal()
    if who.audience_id != audience:
        who = RequestPrincipal(audience_id=audience)
    if not content_permits(vault_root, rel_path, who, snapshot=page_snapshot, artifact_copy=artifact_copy,
                           on_unavailable=on_unavailable):
        return Decision(DISCLOSURE_MIN)
    from ..collection_store.connection import CollectionStoreError

    try:
        empty = _file_policy_empty(vault_root, policy, rel_path=rel_path)
    except CollectionStoreError:
        # An unplaceable path or an un-upgraded marker cannot be decided: withhold.
        return Decision(DISCLOSURE_MIN)
    if empty:
        return Decision(DISCLOSURE_MAX)
    full_path = vault_root / rel_path
    try:
        st = find_corpus.page_stat(full_path, vault_root)
    except OSError:
        return None

    raw: bytes | None = None
    held = _held_fast_evidence(vault_root, rel_path) if page_snapshot is None else None
    live_content_hash: str | None = artifact_copy.sha256 if artifact_copy is not None else None
    if _is_markdown_path(rel_path) and artifact_copy is None:
        if held is not None:
            live_content_hash = held.sha256
        else:
            try:
                raw = _page_bytes(vault_root, rel_path) if page_snapshot is None else page_snapshot
            except OSError:
                return None
            live_content_hash = hashlib.sha256(raw).hexdigest()
        note_checked_hash(rel_path, live_content_hash)
        if expected_content_hash is not None and expected_content_hash != live_content_hash:
            return None
    if (held is None or held.parent is not None) and not container_parent_allows(
            vault_root, rel_path, policy=policy, principal=who,
            purpose=purpose, content=raw, artifact_copy=artifact_copy,
            binding=held.parent if held is not None else None):
        return Decision(DISCLOSURE_MIN)
    # The check of a parent asks this too. Held evidence without a parent skips that check.
    if held is not None and held.parent is None and not captured_page_permits(vault_root, rel_path, who, purpose=purpose):
        return Decision(DISCLOSURE_MIN)
    canonical = projection_decision(
        vault_root, rel_path, policy=policy, audience=audience, purpose=purpose,
        authorization_context=authorization_context, content=raw if raw is not None else b"",
    )
    if canonical is not None:
        return _resolve_l4_bridge(vault_root, canonical, policy=policy, audience=audience)
    mtime = st.st_mtime
    if not _is_markdown_path(rel_path) or artifact_copy is not None:
        # NON-MARKDOWN. Never hand a binary to the markdown parser: it cannot
        # decode one, and its failure used to arrive here as `None` — a value
        # meaning BOTH "unreadable" and "not permitted". That single
        # conflation broke both directions at once (withheld media stayed
        # enumerated in the walk; permitted media stopped downloading for
        # everyone, owner included) and logged a `utf-8 codec` warning per
        # decision on the way. Path/ref selectors decide a binary with no
        # parse at all; semantic selectors remain explicitly unresolved until
        # companion descriptors are implemented.
        found = deciding_scopes(vault_root, who, policy, lambda unproven: membership_module.evaluate_path_only(
            vault_root, rel_path, policy, artifact_copy=artifact_copy, unproven=unproven,
            undecided_page_names_all=not caller_restricted(vault_root, principal=who),
        ).require_classified())
        if found is None:
            return None
        scope_ids = found
    else:
        from ..foreground_activity import checkpoint

        # A memo hit still yields before reading current registry authority.
        checkpoint(vault_root)
        if held is not None:
            scope_ids = held.scopes[0]
        else:
            found = deciding_scopes(vault_root, who, policy, lambda unproven: _markdown_scopes(
                vault_root, rel_path, policy, raw=raw, content_hash=live_content_hash or "", mtime=mtime,
                unproven=unproven,
            ))
            if found is None:
                # Undecodable Markdown retains the ordinary read refusal. An unresolved membership is the
                # same fail-closed signal as the stat failure above: no decision,
                # so every consumer withholds. Reached on a TOCTOU race — the page
                # was stattable one line ago and is not now — which is exactly
                # when guessing is least defensible.
                return None
            scope_ids = found
    if live_content_hash is None and authorization_context is not None:
        try:
            grant_bytes = page_snapshot if page_snapshot is not None else _page_bytes(vault_root, rel_path)
            live_content_hash = hashlib.sha256(grant_bytes).hexdigest()
        except OSError:
            return None

    active_grants, session_identity = _active_grants_for_snapshot(
        vault_root,
        policy=policy,
        audience=audience,
        purpose=purpose,
        rel_path=rel_path,
        content_hash=live_content_hash,
        scope_ids=scope_ids,
        authorization_context=authorization_context,
        grant_index=grant_index,
    )

    key = (
        str(vault_root),
        policy.fingerprint,
        rel_path,
        audience,
        purpose,
        grants_hash,
        session_identity,
        st.st_mtime_ns,
        st.st_size,
        live_content_hash,
        # A held download uses artifact policy and cannot prove Markdown admission.
        artifact_copy is not None,
        scope_ids,
    )
    cached = _DECISION_MEMO.get(key)
    if cached is not None:
        _DECISION_MEMO.move_to_end(key)
        return _resolve_l4_bridge(
            vault_root,
            cached,
            policy=policy,
            audience=audience,
        )
    decision = _decision_from_scopes(
        scope_ids,
        audience=audience,
        purpose=purpose,
        policy=policy,
        active_grants=active_grants,
    )
    admission = bridges.admit(vault_root, rel_path, raw, policy=policy, audience=audience) if raw is not None else None
    if admission is not None and admission.is_bridge:
        if not admission.allowed:
            decision = replace(
                decision,
                level=LEVEL_NONE,
                options={},
                notice=None,
                bridge=None,
                release_reason=admission.reason,
            )
        else:
            decision = replace(
                decision,
                release_grant_id=admission.grant.id if admission.grant else None,
                release_strip=admission.strip_identities,
                release_dependency_digest=admission.dependency_digest,
            )
    else:
        # A bridge depends on source state beyond this page's content hash.
        _DECISION_MEMO[key] = decision
        _DECISION_MEMO.move_to_end(key)
        while len(_DECISION_MEMO) > _DECISION_MEMO_MAX:
            _DECISION_MEMO.popitem(last=False)
    return _resolve_l4_bridge(
        vault_root,
        decision,
        policy=policy,
        audience=audience,
    )


def resolve_visible_identifier(
    vault_root: Path,
    value: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    serve_stale: bool = False,
) -> str:
    """Resolve a memory ref after removing candidates invisible to the caller.

    Raw reference resolution decides ambiguity from every matching page. That
    leaks both the presence and count of L0 pages and lets one hidden duplicate
    shadow an otherwise unique visible page. A governed content route must
    instead behave as if those candidates were physically absent.

    `serve_stale` is for a read: it lets the owner lookup answer from the
    identity projection while the watcher publishes an outside edit. The release
    decision over the candidates stays live either way.
    """

    vault_root = Path(vault_root)
    raw = str(value or "").strip()
    memory_id = memory_refs.parse_memory_ref(raw)
    if not memory_refs.has_ref_prefix(raw):
        return memory_refs.resolve_identifier(vault_root, raw)
    if memory_id is None:
        raise memory_refs.ReferenceError(
            "INVALID_REFERENCE", f"invalid memory reference: {raw!r}"
        )

    visible = _visible_candidates(
        vault_root,
        memory_refs.paths_for_ids_read_only(
            vault_root, (memory_id,),
            admit_pending_paths=functools.partial(
                pending_identity_candidates, vault_root, principal=principal, purpose=purpose,
            ),
            serve_stale=serve_stale,
        ).get(memory_id, ()),
        principal=principal,
        purpose=purpose,
    )
    if serve_stale and any(
        memory_refs.read_reference_owner(vault_root, vault_root / path) != memory_id
        for path in visible
    ):
        # An outside edit moved the id off a page and the projection lags it.
        # Every page checked is one this caller may see, so the strict lookup
        # that follows runs for a fact the caller can already observe, never
        # for a hidden page.
        return resolve_visible_identifier(
            vault_root, value, principal=principal, purpose=purpose
        )
    if len(visible) > 1:
        raise memory_refs.ReferenceError(
            "AMBIGUOUS_REFERENCE",
            f"memory id {memory_id} appears in {len(visible)} pages",
        )
    if not visible:
        raise memory_refs.ReferenceError(
            "REFERENCE_NOT_FOUND", f"memory id not found: {memory_id}"
        )
    return visible[0]


def _identity_path_accessible(vault_root: Path, path: str) -> bool:
    # Excluded owners cannot affect visible uniqueness or pending uncertainty.
    try:
        resolution = vault.resolve_under_vault(vault_root, path, return_details=True)
    except vault.VaultPathError:
        return False
    assert isinstance(resolution, vault.VaultPathResolution)
    return not (
        access.refuse_if_excluded(vault_root, resolution.relative)
        or access.refuse_if_excluded(vault_root, resolution.resolved_relative)
    )


def _visible_candidates(
    vault_root: Path,
    paths: Iterable[str],
    *,
    principal: RequestPrincipal | None,
    purpose: str | None,
    grant_index: authorization_session_authority.SessionGrantIndex | None = None,
) -> tuple[str, ...]:
    """The pages holding one id that the caller may see, as if the rest were absent."""
    candidates = tuple(
        rel_path
        for rel_path in paths
        if not reserved_paths.classify_logical(rel_path).blocked
        if not lifecycle.is_tombstoned(vault_root, rel_path)
        if _identity_path_accessible(vault_root, rel_path)
    )
    policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    if _file_policy_empty(vault_root, policy, principal=who):
        return tuple(path for path in candidates if content_permits(vault_root, path, who))
    if policy.blocked or not who.resolved:
        return ()
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    grants_hash = _grants_hash(policy)
    return tuple(
        rel_path
        for rel_path in candidates
        if (
            decision := _decide_path(
                vault_root,
                rel_path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
                grant_index=grant_index,
            )
        )
        is not None
        and decision.level > LEVEL_NONE
    )


def reply_reference_index(vault_root: Path, *, purpose: str | None = None) -> memory_refs.ReferenceIndex:
    """Create a reference lookup for caller-facing page and recall replies.

    Proven scope facts decide ordinary duplicates. Read the session's named paths once,
    then run the exact per-path check for those paths and any with unproven membership.
    """

    if not caller_restricted(vault_root):
        return memory_refs.ReferenceIndex(vault_root)

    basis: ReleaseBasis | None = None
    grant_index: authorization_session_authority.SessionGrantIndex | None = None
    raw_authority: raw_protection.ReferenceAuthority | None = None
    levels: dict[frozenset[str], int] = {}

    def admit_owners(paths: Iterable[str]) -> Iterable[str]:
        from .. import runtime_resources
        from ..vault_store import mode as store_mode
        from ..vault_store import read as store_read
        from . import page_admission

        nonlocal basis, grant_index, raw_authority
        with release_decision_context(vault_root):
            if basis is None:
                basis = release_basis(vault_root, purpose=purpose)
                # The admitted view also gives no extra access when grant authority is unavailable.
                grant_index = _session_grant_index(vault_root, basis)
                raw_authority = raw_protection.ReferenceAuthority(Path(vault_root), basis.who)
            if basis.withheld:
                return ()
            assert raw_authority is not None
            wanted = [
                path for path in paths
                if not reserved_paths.classify_logical(path).blocked
                and not lifecycle.is_tombstoned_in(basis.tombstones, path)
            ]
            if not wanted:
                return ()
            # Past the catalog bound, one path-restricted read decides this batch; it is complete for these paths.
            batch_index = grant_index if grant_index is not None else _session_grant_index(
                vault_root, basis, paths=wanted,
            )
            assert batch_index is not None
            ordinary = [path for path in wanted if path not in batch_index.by_path and not raw_protection.floored(path)]
            scopes = page_admission.scopes_many(vault_root, ordinary, basis.policy)
            visible = []
            exceptional = []
            for path in wanted:
                memberships = scopes.get(path)
                if memberships is None:
                    exceptional.append(path)
                else:
                    if memberships not in levels:
                        levels[memberships] = scope_set_level(basis, memberships)
                    if levels[memberships] > LEVEL_NONE and _identity_path_accessible(vault_root, path):
                        visible.append(path)
            if exceptional:
                with store_read.request_snapshot(vault_root), ExitStack() as reads, deciding(exceptional), raw_authority.batch():
                    if store_mode.store_mode_for_reads(vault_root):
                        snapshot = reads.enter_context(store_read.snapshot(vault_root))
                        reads.enter_context(snapshot.prefetch(
                            exceptional, max_bytes=runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES,
                        ))
                    visible.extend(_visible_candidates(
                        vault_root, exceptional, principal=basis.who, purpose=basis.purpose, grant_index=batch_index,
                    ))
            return visible

    return memory_refs.ReferenceIndex(vault_root, admit_settled_owners=admit_owners)


def pending_identity_candidates(
    vault_root: Path,
    paths: Iterable[str],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    minimum_level: int = LEVEL_NONE + 1,
) -> tuple[str, ...]:
    """Keep pending identities unless the caller can prove their pages hidden.

    The footprint never reads page bodies. Unknown membership or a potentially
    widening byte-bound approval still permits a duplicate and stays uncertain.
    """
    root = Path(vault_root)
    tombstones = lifecycle.tombstoned_paths(root)
    candidates = tuple(
        path
        for path in paths
        if not reserved_paths.classify_logical(path).blocked
        if not lifecycle.is_tombstoned_in(tombstones, path)
        if _identity_path_accessible(root, path)
    )
    policy = policy_module.load(root)
    who = principal if principal is not None else effective_principal()
    candidates = tuple(
        path
        for path in candidates
        if raw_protection.permits(root, path, who, resolve_bytes=False) is not False
    )
    if policy.blocked or not who.resolved or bound_writer(root) is not None:
        # File membership cannot prove a canonical projection hidden.
        return candidates
    declared_purpose = _declared_purpose(root, who, purpose)
    bound: connector_boundary.Ceiling | None
    try:
        bound = connector_boundary.ceiling(root, who, policy)
    except connector_boundary.BoundaryUnavailable:
        bound = None
    # File release approvals cannot raise the policy ceiling; session grants can.
    possible_grants: set[str] = set()
    if who.verified_authorization_session is not None:
        connection = None

        def unresolved(path):
            possible_grants.add(path)
            return None

        try:
            connection = store.open_authorization_session_read_connection(root)
            # The authority validates session, purpose and policy before asking
            # for reviewed paths. None activates no grant and reads no bytes.
            authorization_session_authority.active_session_grants_for_projection_resolver(
                connection,
                context=who.verified_authorization_session,
                audience=who.audience_id,
                purpose=declared_purpose,
                resolve=unresolved,
                policy_fingerprint=policy.fingerprint,
                now=int(time.time()),
            )
        except (
            authorization_custody.AuthorizationCustodyUnavailable,
            authorization_session_lifecycle.AuthorizationSessionUnavailable,
            OSError,
            sqlite3.Error,
            store.UnsupportedGovernanceSchema,
            ValueError,
            TypeError,
        ):
            possible_grants.update(candidates)
        finally:
            if connection is not None:
                connection.close()
    retained: list[str] = []
    for path in candidates:
        try:
            scope_ids = membership_module.evaluate_path_only(
                root, path, policy, resolve_bytes=False
            ).require_classified()
        except membership_module.MembershipUnresolved:
            retained.append(path)
            continue
        # Connector ceilings are independent of every possible widening grant.
        if bound is not None and not bound.admits(scope_ids):
            continue
        if (
            path in possible_grants
            or decide(
                scope_ids,
                audience=who.audience_id,
                purpose=declared_purpose,
                policy=policy,
            ).level
            >= minimum_level
        ):
            retained.append(path)
    return tuple(retained)


def visible_memory_refs(
    vault_root: Path,
    values: Iterable[str],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> frozenset[str]:
    """The memory refs among `values` that name exactly one page the caller may see.

    `resolve_visible_identifier` for a batch: one corpus scan for all of them,
    never one per ref, and the scan runs whatever the refs are, so the work
    says nothing about which of them exist. An unknown, withheld or ambiguous
    ref is simply absent from the answer, and the three are indistinguishable.
    """
    return frozenset(
        visible_memory_ref_paths(vault_root, values, principal=principal, purpose=purpose)
    )


@overload
def visible_memory_ref_paths(
    vault_root: Path, values: Iterable[str], *,
    principal: RequestPrincipal | None = None, purpose: str | None = None,
    _optional: Literal[False] = False,
    _prepared_owners: memory_refs._ReferenceOwners | None = None,
) -> dict[str, str]: ...


@overload
def visible_memory_ref_paths(
    vault_root: Path, values: Iterable[str], *,
    principal: RequestPrincipal | None = None, purpose: str | None = None,
    _optional: bool,
    _prepared_owners: memory_refs._ReferenceOwners | None = None,
) -> dict[str, str] | None: ...


def visible_memory_ref_paths(
    vault_root: Path,
    values: Iterable[str],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    _optional: bool = False,
    _prepared_owners: memory_refs._ReferenceOwners | None = None,
) -> dict[str, str] | None:
    """`visible_memory_refs` with the one visible page each ref names, from the
    same single scan: `{ref: vault-relative path}`.

    Optional packet origins may receive None for incomplete caller-visible
    identity coverage. Every exact caller retains strict resolution by default.

    A caller supplying private prepared owners must hold its commit guard and
    validate its preparation seal before and after this fresh admission.
    This helper checks root and identifier coverage, not preparation freshness.
    """
    wanted = {
        value: memory_id
        for value in dict.fromkeys(str(item or "").strip() for item in values)
        if (memory_id := memory_refs.parse_memory_ref(value)) is not None
    }
    if not wanted and not _optional and _prepared_owners is None:
        return {}
    admit_pending_paths = functools.partial(
        pending_identity_candidates, Path(vault_root), principal=principal, purpose=purpose,
    )
    if _prepared_owners is None:
        found = memory_refs.paths_for_ids_read_only(
            Path(vault_root), wanted.values(),
            admit_pending_paths=admit_pending_paths, _optional=_optional,
        )
    else:
        # Only raw owners cross preparation; custody and policy stay current here.
        view = memory_refs._reference_owner_view_read_only(
            Path(vault_root), wanted.values(),
            admit_pending_paths=admit_pending_paths, _optional=_optional,
            _prepared_owners=_prepared_owners,
        )
        found = (
            view.optional_current_paths(Path(vault_root)) if _optional
            else view.current_paths(Path(vault_root))
        )
    if found is None:
        return None
    from ..vault_store import mode as store_mode
    from ..vault_store import read as store_read

    paths = tuple(dict.fromkeys(path for memory_id in wanted.values() for path in found.get(memory_id, ())))
    with store_read.request_snapshot(vault_root), ExitStack() as reads, deciding(paths):
        if store_mode.store_mode_for_reads(vault_root):
            snapshot = reads.enter_context(store_read.snapshot(vault_root))
            # Identity owners share one metadata/body batch before their individual visibility checks.
            reads.enter_context(snapshot.prefetch(paths))
        out: dict[str, str] = {}
        for value, memory_id in wanted.items():
            visible = _visible_candidates(
                Path(vault_root),
                found.get(memory_id, ()),
                principal=principal,
                purpose=purpose,
            )
            if len(visible) == 1:
                out[value] = visible[0]
        return out


# nosemgrep: ep-word-set -- The governed unit metadata schema fixes these two holder prose fields.
HOLDER_PROVENANCE_FIELDS = ("asserted_by", "credence_holder")


def project_holder(holder: str | None, *, restricted: bool) -> str | None:
    """Keep holder prose without links for a restricted caller, independent of their targets."""
    if not restricted or holder is None:
        return holder
    value = without_wikilinks(holder)
    return value if value.strip() else None


def project_holder_provenance(provenance: Mapping[str, Any], *, restricted: bool) -> dict[str, Any]:
    """Project only the schema's holder prose, leaving every other metadata value intact."""
    out = dict(provenance)
    for key in HOLDER_PROVENANCE_FIELDS:
        value = out.get(key)
        if isinstance(value, str):
            value = project_holder(value, restricted=restricted)
            if value is None:
                out.pop(key, None)
            else:
                out[key] = value
    return out


def project_display_metadata(
    display: Mapping[str, Any] | None, *, restricted: bool,
    reference: Callable[[str], str | None] | None = None,
) -> dict[str, Any] | None:
    """Project only the dimension display wire schema, without changing its unit."""
    if not display:
        return None
    out = copy.deepcopy(dict(display))
    if not restricted:
        return out
    # These fields and their different roles are fixed by the dimension display wire schema.
    origin = out.get("origin")
    if isinstance(origin, Mapping):
        origin = dict(origin)
        holder = origin.get("by")
        if isinstance(holder, str):
            holder = project_holder(holder, restricted=True)
            if holder is not None:
                origin["by"] = holder
            else:
                origin.pop("by", None)
        elif "by" in origin:
            origin.pop("by")
        sources = origin.get("from")
        if isinstance(sources, (list, tuple)):
            kept = [value if reference is None else reference(value)
                    for value in sources if isinstance(value, str)]
            kept = [value for value in kept if value is not None]
            if kept:
                origin["from"] = kept
            else:
                origin.pop("from", None)
        elif "from" in origin:
            origin.pop("from")
        # A displayed prefix cannot prove how much of the unseen tail is still admitted.
        origin.pop("more", None)
        if origin:
            out["origin"] = origin
        else:
            out.pop("origin", None)
    replaced = out.get("replaced")
    if isinstance(replaced, Mapping) and reference is not None:
        successor = replaced.get("by")
        allowed = reference(successor) if isinstance(successor, str) else None
        if allowed is None:
            out.pop("replaced", None)
        else:
            out["replaced"] = {**replaced, "by": allowed}
    return out or None


def release_display_metadata(
    vault_root: Path, displays: Sequence[Mapping[str, Any] | None], *,
    purpose: str | None = None, references_admitted: bool = False,
) -> list[dict[str, Any] | None]:
    """Release a batch of optional display annotations; units and ordinary prose stay intact."""
    root = Path(vault_root)
    who = effective_principal()
    restricted = caller_restricted(root, principal=who)
    references: set[str] = set()

    def collect(value: str) -> str:
        references.add(value)
        return value

    prepared = [project_display_metadata(value, restricted=restricted, reference=collect)
                for value in displays]
    # Producers pass the caller-admitted graph's evidence; terminal consumers recheck one batch.
    if not restricted or references_admitted or not references:
        return prepared
    from ..vault_store import mode as store_mode
    from ..vault_store import read as store_read

    with store_read.request_snapshot(root), ExitStack() as reads:
        parents = {value: value.split("#", 1)[0] for value in references
                   if memory_refs.parse_memory_ref(value.split("#", 1)[0]) is not None}
        visible = (visible_memory_ref_paths(root, parents.values(), principal=who, purpose=purpose, _optional=True) or {}
                   if parents else {})
        readings = {value: _interpretations_for(value) for value in references if value not in parents}
        paths = {path for values in readings.values() for path in values} | set(visible.values())
        if store_mode.store_mode_for_reads(root):
            snapshot = reads.enter_context(store_read.snapshot(root))
            held = snapshot.held_pages(paths)
            # The admission loop reads each target's metadata and bytes through this snapshot.
            reads.enter_context(snapshot.prefetch(paths))
            existing = {path for path in paths if path in held or
                        not store_read.serves(root, path) and (root / path).is_file()}
        else:
            existing = {path for path in paths if (root / path).is_file()}
        policy, gate = gate_state(root)
        # Announced targets share the existing container and release-decision batches.
        with deciding(paths):
            ctx = _packet_release(
                root, {"pointers": [{"ref": path} for path in paths]}, AnnotatedHits(hits=[]),
                policy=policy, release_gate_active=gate, who=who, purpose=purpose, record="all",
            )

        def admitted(value: str) -> str | None:
            candidates = {visible[parents[value]]} if value in parents and parents[value] in visible else (
                set() if value in parents else set(readings[value]) & existing
            )
            if not candidates or ctx is not None and any(
                path in ctx.withheld or path in ctx.invalid_refs for path in candidates
            ):
                return None
            return value

        return [project_display_metadata(value, restricted=True, reference=admitted) for value in prepared]


def project_grouped_displays(
    vault_root: Path, hits: Sequence[Any], groups: Sequence[dict[str, Any]], *, purpose: str | None = None,
) -> None:
    """Project full and duplicate group marks before a pack or serializer consumes them."""
    slots = [(hit, None) for hit in hits if getattr(hit, "display", None)]
    slots.extend((entry, "display") for group in groups for entry in group.get("units", ())
                 if isinstance(entry, dict) and entry.get("display"))
    projected = release_display_metadata(
        vault_root, [slot.display if key is None else slot[key] for slot, key in slots],
        purpose=purpose, references_admitted=True,
    )
    for (slot, key), display in zip(slots, projected, strict=True):
        if key is None:
            slot.display = display
        elif display:
            slot[key] = display
        else:
            slot.pop(key, None)


def _display_result_items(result: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """The display-bearing items in the fixed response envelopes, never arbitrary nested data."""
    for section in ("units", "hits"):
        yield from (item for item in result.get(section, ()) if isinstance(item, dict))
    yield from (item for item in result.get("items", ())
                if isinstance(item, dict) and item.get("kind") == "units")
    for group in result.get("dimension_groups") or ():
        yield from (item for item in group.get("units", ()) if isinstance(item, dict))
    pack = result.get("pack")
    if isinstance(pack, Mapping):
        for page in pack.get("semantic_units", {}).values():
            yield from (item for item in page.get("units", ()) if isinstance(item, dict))


def _project_result_displays(vault_root: Path, result: Mapping[str, Any], purpose: str | None) -> dict[str, Any]:
    """Release display slots of the fixed activation, search, profile and pack envelopes."""
    if not caller_restricted(vault_root):
        return result
    if not any(item.get("display") or isinstance(item.get("provenance"), Mapping) and any(
        key in item["provenance"] for key in HOLDER_PROVENANCE_FIELDS
    ) for item in _display_result_items(result)):
        return result
    from .. import dimension_display, lifecycle_statuses, working_set, working_set_conversation

    out = copy.deepcopy(result)
    items = list(_display_result_items(out))
    slots = [item for item in items if item.get("display")]
    groups = out.get("dimension_groups") or ()
    before = sum(working_set.served_chars("units", item) for item in out.get("units", ()))
    displays = release_display_metadata(vault_root, [item["display"] for item in slots], purpose=purpose)
    for item, display in zip(slots, displays, strict=True):
        if display:
            item["display"] = display
        else:
            item.pop("display", None)
    for item in items:
        provenance = item.get("provenance")
        if isinstance(provenance, Mapping):
            item["provenance"] = project_holder_provenance(provenance, restricted=True)
    if isinstance(out.get("budget"), Mapping):
        if isinstance(out, working_set_conversation.InferredPacket):
            out["budget"]["used_chars"] = sum(_recent_entry_chars(item) for item in out.get("recent_context", ())) + (
                working_set_conversation.subject_chars(out, status_basis=lifecycle_statuses.Basis(vault_root))
            )
        elif isinstance(out["budget"].get("used_chars"), int):
            after = sum(working_set.served_chars("units", item) for item in out.get("units", ()))
            out["budget"]["used_chars"] -= before - after
    hits = {hit["unit_ref"]: hit for hit in out.get("hits", ()) if isinstance(hit, Mapping) and hit.get("unit_ref")}
    for group in groups:
        group.update(dimension_display.mark_counts(group, hits))
    return out


def _scope_label(policy: Policy, decision: Decision) -> str | None:
    labels = [policy.scopes[sid].name or sid for sid in decision.scope_ids if sid in policy.scopes]
    return ", ".join(sorted(labels)) if labels else None


# ---------------------------------------------------------------------------
# Decision annotation (D2 / D4)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AnnotatedHits:
    """Released candidates, their notices, and the paths that were withheld."""

    hits: list[Any]
    notices: list[dict[str, Any]] = field(default_factory=list)
    withheld_paths: frozenset[str] = frozenset()
    active: bool = False
    blocked: bool = False
    fingerprint: str = "missing"
    #: Whether the deciding audience is the vault owner. Gates owner-facing
    #: diagnostics (the policy fingerprint) out of third-party responses.
    audience_is_owner: bool = False


def annotate_projected_hits(
    vault_root: Path,
    hits: list[Any],
    *,
    policy: Policy,
    principal: RequestPrincipal,
    purpose: str | None,
    withheld_paths: frozenset[str],
) -> AnnotatedHits:
    """Finalize already-selected projection hits without reopening source bytes."""

    released: list[Any] = []
    notices: list[dict[str, Any]] = []
    for hit in hits:
        decision = getattr(hit, "decision", None)
        content_hash = getattr(hit, "snapshot_hash", None)
        if not isinstance(decision, Decision) or not (
            isinstance(content_hash, str) and re.fullmatch(r"[0-9a-f]{64}", content_hash)
        ):
            raise ValueError("projected release snapshot is invalid")
        rel_path = _hit_path(hit)
        if not rel_path:
            raise ValueError("projected release snapshot is invalid")
        if not container_parent_allows(vault_root, rel_path, policy=policy, principal=principal, purpose=purpose):
            withheld_paths = withheld_paths | frozenset((rel_path,))
            continue
        if decision.level >= RELEASE_FLOOR:
            released.append(hit)
            _outcome_for_decision(
                vault_root,
                rel_path,
                decision=decision,
                policy=policy,
                audience=principal.audience_id, principal=principal,
                outcome="released",
                purpose=purpose,
                content_hash=content_hash,
                purpose_is_bound=True,
            )
            continue
        notice = _notice(
            decision.level,
            rule_ids=decision.rule_ids,
            scope_label=_scope_label(policy, decision),
            options=decision.options,
            bridge_abstraction=decision.bridge_abstraction,
        )
        requested_level = (
            RELEASE_FLOOR
            if (
                principal.verified_authorization_session is not None
                or principal.authorization_session_id is not None
            )
            else decision.level
        )
        token = (
            _mint_escalation_quietly(
                Path(vault_root),
                rel_path=rel_path,
                who=principal,
                purpose=purpose,
                decision=decision,
                requested_level=requested_level,
                org_ceiling=_applicable_org_ceiling(policy, decision),
                expected_content_hash=content_hash,
            )
            if isinstance(
                principal.verified_authorization_session,
                authorization_session_lifecycle.AuthorizationSessionContext,
            )
            else None
        )
        if isinstance(token, str):
            notice["escalation_token"] = token
        notices.append(notice)
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=principal.audience_id, principal=principal,
            outcome="withheld",
            purpose=purpose,
            content_hash=content_hash,
            purpose_is_bound=True,
        )
    if withheld_paths:
        _record_outcome({"decision": "withheld", "count": len(withheld_paths)})
    return AnnotatedHits(
        hits=released,
        notices=notices,
        withheld_paths=withheld_paths,
        active=True,
        fingerprint=policy.fingerprint,
        audience_is_owner=(principal.resolved and principal.audience_id == OWNER_AUDIENCE),
    )


#: Pre-committed over-fetch: the pool size is a function of the REQUEST alone
#: (D4), so the shown count can be backfilled without revealing how many
#: candidates were withheld. Never applied on the empty-policy fast path.
_OVERFETCH_CAP = 30


def pool_limit(limit: int) -> int:
    """The over-fetch pool size for a request asking for `limit` items."""
    return limit + min(max(limit, 1), _OVERFETCH_CAP)


def gate_state(vault_root: Path, *, principal: RequestPrincipal | None = None) -> tuple[Policy, bool]:
    """`(policy, needs_overfetch)` — the cheap pre-`find()` probe.

    On an ungoverned vault this performs only a bounded set of policy-marker,
    sidecar, and lifecycle probes, independent of corpus size, keeping the
    empty-policy fast path genuinely fast.
    """
    policy = policy_module.load(Path(vault_root))
    return policy, (not _file_policy_empty(vault_root, policy, principal=principal)
                    or bool(lifecycle.tombstoned_paths(vault_root)))


def _hit_path(hit: Any) -> str:
    return str(getattr(hit, "path", None) or getattr(hit, "parent_path", "") or "")


def _borrowed_of(hit: Any) -> dict[str, str | None]:
    """The pages other than its own that a hit's producer named as supplying its content, with their pins."""
    return hit.borrowed_pages() if isinstance(hit, Hit) else {}


def _withhold_borrowed(
    hits: Sequence[Any], releasable: Callable[[str, str | None], bool]
) -> frozenset[str]:
    """Clear from each hit what a page that `releasable` refuses lent it, and name those pages.

    A hit's own decision covers its own page only; a frame or a part that supplied its excerpt is a
    page of its own, and the policy may withhold it from this caller. The hit stays where it ranks
    and keeps what it has of its own. One verdict per page and pin, however many hits borrowed from it.
    """
    verdicts: dict[tuple[str, str | None], bool] = {}
    refused: set[str] = set()
    for hit in hits:
        pages = _borrowed_of(hit)
        for path, pin in pages.items():
            if (path, pin) not in verdicts:
                verdicts[path, pin] = releasable(path, pin)
        lost = [path for path, pin in pages.items() if not verdicts[path, pin]]
        if lost:
            hit.drop_borrowed(lost)
            refused.update(lost)
    return frozenset(refused)


def _refused_successors(
    vault_root: Path, hits: Sequence[Any], who: RequestPrincipal, may_name: Callable[[str], bool]
) -> frozenset[str]:
    """The successors that `hits` name and `may_name` refuses, so that the provenance strip knows them.

    A successor comes from the superseded page's own frontmatter. It need not be a candidate, so no
    other step has judged it. As on a page read, only a link that carries a folder names a page.
    """
    named = {
        target
        for hit in hits
        for name in _PATH_LIST_FIELDS
        for target in _iter_reference_targets(getattr(hit, name, None))
    }
    if not named or not caller_restricted(vault_root, principal=who):
        return frozenset()
    successors = _resolve_reference_targets(vault_root, filter(stays_in_vault, named))
    announce(successors)
    return frozenset(path for path in successors if not may_name(path))


def _lends(decision: Decision | None) -> bool:
    """Whether a page decided so may supply content to another page's hit.

    A page released only with some identities stripped cannot lend its text: a borrowed excerpt is not stripped.
    """
    return decision is not None and decision.level >= RELEASE_FLOOR and not decision.release_strip


def releases_body(decision: Decision | None) -> bool:
    """Whether a hit released so shows its reader the whole body; no decision means no policy applies."""
    return decision is None or (decision.level >= LEVEL_FULL and not decision.release_strip)


def pointer_release(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> Callable[[str, str | None], bool]:
    """Whether this caller may receive, on another page's hit, a pointer that names a page and shows its label and file.

    The verdict is the one `annotate_hits` gives a page that lent a hit its content, and it is
    decided for each pointer on its own: a refused pointer is dropped and nothing else on the hit
    changes. The second argument pins the page's snapshot, as a lent page's pin does. Policy,
    caller and tombstones are read once.
    """
    vault_root = Path(vault_root)
    policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    tombstones = lifecycle.tombstoned_paths(vault_root)

    def floored(path: str) -> bool:
        return lifecycle.is_tombstoned_in(tombstones, path) or not content_permits(vault_root, path, who)

    if _file_policy_empty(vault_root, policy, principal=who):
        return lambda path, _pin: not floored(path)
    if policy.blocked or not who.resolved:
        return lambda _path, _pin: False
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    grants_hash = _grants_hash(policy)

    def releasable(path: str, pin: str | None) -> bool:
        # `_decide_path` applies the tombstone and content floors itself.
        return _lends(
            _decide_path(
                vault_root,
                path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
                expected_content_hash=pin,
                tombstones=tombstones,
            )
        )

    return releasable


def annotate_hits(
    vault_root: Path,
    hits: list[Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    limit: int | None = None,
) -> AnnotatedHits:
    """Attach release decisions to `hits` and drop what may not be released.

    Runs strictly AFTER `find()` returns (`commands.py:901→902`) and before
    `assemble_pack`/serialize, so nothing principal-dependent can reach the
    shared `_FIND_CACHE`.
    """
    vault_root = Path(vault_root)
    with call_spans.span("release.policy"):
        policy = policy_module.load(vault_root)
        who = principal if principal is not None else effective_principal()
        declared_purpose = _declared_purpose(vault_root, who, purpose)
    effective_limit = len(hits) if limit is None else limit
    # Read once for every hit, as `policy` is: proving the set current stats
    # every tombstone and event file, and the plane does not move during one pass.
    with call_spans.span("release.floor"):
        tombstones = lifecycle.tombstoned_paths(vault_root)

        def floored(path: str) -> bool:
            return lifecycle.is_tombstoned_in(tombstones, path) or not content_permits(vault_root, path, who)

        tombstoned = frozenset(path for hit in hits if (path := _hit_path(hit)) and floored(path))
        if tombstoned:
            hits = [hit for hit in hits if _hit_path(hit) not in tombstoned]
        # The pool is decided below and again by the terminal filter: the store decides its pages together.
        # The pages that hits borrowed from are named with them, so one store request decides both.
        announce(path for hit in hits for path in (_hit_path(hit), *_borrowed_of(hit)) if path)

    # (1) Open fast path — no governance configured. The pool can still hold
    #     more than `limit` (a restricted caller, a tombstone): cut it here.
    if _file_policy_empty(vault_root, policy, principal=who):
        released = hits[:effective_limit]
        # No rule withholds a page here, so only a floor or a tombstone can refuse one.
        lost = _withhold_borrowed(released, lambda path, _pin: not floored(path))

        def nameable(path: str) -> bool:
            # `withheld_paths` takes a name out of the other hits, and here a name of an absent page
            # stays.
            return not lifecycle.is_tombstoned_in(tombstones, path) and (
                _named_as_absent(vault_root, path, who, policy)
                or content_permits(vault_root, path, who))

        refused = frozenset(path for path in tombstoned | lost if not nameable(path))
        refused |= _refused_successors(vault_root, released, who, nameable)
        return AnnotatedHits(
            hits=released,
            withheld_paths=refused,
            active=bool(refused),
            fingerprint=policy.fingerprint,
        )

    # (2) Fail-closed floor — a refused cold-start compile, or an identity that
    #     should have resolved and did not. Both are DISCLOSURE_MIN for every
    #     item, and L0 is silent: no notices, no count, no marker.
    if policy.blocked or not who.resolved:
        for _hit in hits:
            _record_blocked_outcome(who.audience_id)
        return AnnotatedHits(
            hits=[],
            notices=[],
            withheld_paths=frozenset(_hit_path(h) for h in hits if _hit_path(h)),
            active=True,
            blocked=True,
            fingerprint=policy.fingerprint,
            audience_is_owner=(who.resolved and who.audience_id == OWNER_AUDIENCE),
        )

    # (3) Normal per-item decision, in two passes: every candidate is decided
    #     first, so the graph guard in pass 2 can see the COMPLETE withheld
    #     set — a neighbour may be seeded from a page decided later in rank
    #     order, and a one-pass loop would let it through.
    grants_hash = _grants_hash(policy)
    permitted: list[Any] = []
    pending_notices: list[tuple[str, Decision, dict[str, Any]]] = []
    withheld: set[str] = set()

    def decide(rel_path: str, expected_content_hash: str | None) -> Decision | None:
        # One decision for a hit and for a page that a hit borrowed from.
        return _decide_path(
            vault_root,
            rel_path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
            expected_content_hash=expected_content_hash,
            tombstones=tombstones,
        )

    for hit in hits:
        rel_path = _hit_path(hit)
        if not rel_path:
            permitted.append(hit)
            continue
        decision = decide(rel_path, getattr(hit, "snapshot_hash", None))
        if decision is None:
            # The page vanished or would not parse: it cannot be shown to
            # have been permitted, so it is withheld rather than released.
            withheld.add(rel_path)
            continue
        if getattr(hit, "dataset_value", False) and decision.level < LEVEL_FULL:
            # A dataset value is raw content, read by `query_dataset` only at the full level.
            # Below it the hit is dropped, never an excerpt and never a notice: a notice would
            # tell a reader who may not read the rows that a value matched.
            withheld.add(rel_path)
            continue
        if decision.level >= RELEASE_FLOOR:
            hit.decision = decision
            permitted.append(hit)
            continue
        withheld.add(rel_path)
        if decision.level >= LEVEL_NOTICE:
            # Built now, but NOT minted yet — see the truncation below.
            pending_notices.append(
                (
                    rel_path,
                    decision,
                    _notice(
                        decision.level,
                        rule_ids=decision.rule_ids,
                        scope_label=_scope_label(policy, decision),
                        options=decision.options,
                    ),
                )
            )

    frozen_withheld = frozenset(withheld)
    permitted = [h for h in permitted if not _seeded_only_by_withheld(h, frozen_withheld)]
    released = permitted[:effective_limit]

    def releasable(path: str, pin: str | None) -> bool:
        return _lends(decide(path, pin))

    def nameable(path: str) -> bool:
        decision = decide(path, None)
        return decision is not None and decision.level >= RELEASE_FLOOR

    refused = _withhold_borrowed(released, releasable) | _refused_successors(vault_root, released, who, nameable)
    # D4: notices occupy a slot only once the over-fetch pool is exhausted —
    # until then the withheld slot is backfilled by the next permitted
    # candidate, so the count does not reveal that anything was withheld.
    spare = max(0, effective_limit - len(released))
    notices: list[dict[str, Any]] = []
    for rel_path, decision, notice in pending_notices[:spare]:
        # Mint only for notices that are actually returned.  Session-aware
        # clients get an approval capability for the requested releasable
        # representation, capped by the applicable organization ceiling;
        # legacy clients retain their historical non-escalating notice token.
        requested_level = (
            RELEASE_FLOOR
            if (
                who.verified_authorization_session is not None
                or who.authorization_session_id is not None
            )
            else decision.level
        )
        org_ceiling = _applicable_org_ceiling(policy, decision)
        token = _mint_escalation_quietly(
            vault_root,
            rel_path=rel_path,
            who=who,
            purpose=declared_purpose,
            decision=decision,
            requested_level=requested_level,
            org_ceiling=org_ceiling,
        )
        if token is not None:
            notice["escalation_token"] = token
        notices.append(notice)
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="withheld",
            purpose=declared_purpose,
        )
    for hit in released:
        rel_path = _hit_path(hit)
        decision = getattr(hit, "decision", None)
        if rel_path and decision is not None:
            _outcome_for_decision(
                vault_root,
                rel_path,
                decision=decision,
                policy=policy,
                audience=who.audience_id, principal=who,
                outcome="released",
                purpose=declared_purpose,
            )
    hidden_count = len(withheld) - len(notices)
    if hidden_count:
        _record_outcome({"decision": "withheld", "count": hidden_count})
    return AnnotatedHits(
        hits=released,
        notices=notices,
        withheld_paths=frozen_withheld | refused,
        active=True,
        blocked=False,
        fingerprint=policy.fingerprint,
        audience_is_owner=(who.resolved and who.audience_id == OWNER_AUDIENCE),
    )


# ---------------------------------------------------------------------------
# Graph lane (D4) — a withheld seed must not smuggle its neighbours out
# ---------------------------------------------------------------------------

#: Lanes a hit can match on its own. A graph-expanded hit with none of these
#: entered results *only* by hopping from its seed.
_OWN_LANE_FIELDS = (
    "bm25_rank",
    "vector_rank",
    "vector_score",
    "keyword_rank",
    "clip_rank",
    "clip_score",
    "rerank_input_rank",
)


def _seeded_only_by_withheld(hit: Any, withheld_paths: frozenset[str]) -> bool:
    """True when this hit's ONLY provenance is expansion from a withheld seed."""
    if not withheld_paths:
        return False
    provenance = getattr(hit, "graph_provenance", None)
    if provenance is None or provenance.seed not in withheld_paths:
        return False
    return not any(getattr(hit, name, None) is not None for name in _OWN_LANE_FIELDS)


def guard_seed(payload: dict[str, Any], withheld_paths: frozenset[str]) -> dict[str, Any]:
    """Drop graph seeds, nodes, and edge endpoints that name a sub-notice item.

    Pure over an already-built `graph_context` payload: an edge survives only
    when BOTH endpoints survived, so a withheld node cannot leave a dangling
    reference behind as an existence oracle.
    """
    if not withheld_paths:
        return payload
    # A page's own node key, so an edge to a withheld page that was not
    # returned as a node (a capped neighbour, a placeholder) is dropped too.
    dropped_keys: set[str] = {f"file:{path}" for path in withheld_paths}
    nodes = payload.get("nodes")
    if isinstance(nodes, list):
        kept_nodes = []
        for node in nodes:
            if isinstance(node, Mapping) and str(node.get("path") or "") in withheld_paths:
                dropped_keys.add(str(node.get("node_key") or ""))
                continue
            kept_nodes.append(node)
        payload["nodes"] = kept_nodes
    seeds = payload.get("seeds")
    if isinstance(seeds, list):
        payload["seeds"] = [
            seed
            for seed in seeds
            if not (
                isinstance(seed, Mapping)
                and (
                    str(seed.get("path") or "") in withheld_paths
                    or str(seed.get("node_key") or "") in dropped_keys
                )
            )
            and not _names_withheld(seed, withheld_paths)
        ]
    edges = payload.get("edges")
    if isinstance(edges, list):
        payload["edges"] = [
            edge
            for edge in edges
            if not (
                isinstance(edge, Mapping)
                and (
                    str(edge.get("src_key") or "") in dropped_keys
                    or str(edge.get("dst_key") or "") in dropped_keys
                )
            )
            and not _names_withheld(edge, withheld_paths)
        ]
    return payload


def guard_graph_context(
    vault_root: Path,
    payload: dict[str, Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> dict[str, Any]:
    """Apply the release decision to a `graph_context` result.

    Same three-state contract as `annotate_hits`: empty -> untouched; blocked
    (or an unresolved-but-expected principal) -> an empty, available-shaped
    neighborhood, since L0 must not even reveal that a neighborhood exists.
    """
    from ..vault_store import read as store_read

    vault_root = Path(vault_root)
    policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    tombstoned = frozenset(
        str(node.get("path") or "")
        for section in ("nodes", "seeds")
        for node in (payload.get(section) or [])
        if isinstance(node, Mapping)
        and node.get("path")
        and (lifecycle.is_tombstoned(vault_root, str(node.get("path")))
             or not content_permits(vault_root, str(node.get("path")), who))
    )
    if tombstoned:
        payload = guard_seed(payload, tombstoned)
    if _file_policy_empty(vault_root, policy, principal=who):
        return payload
    if policy.blocked or not who.resolved:
        _record_blocked_outcome(who.audience_id)
        payload["seeds"] = []
        payload["nodes"] = []
        payload["edges"] = []
        return payload

    grants_hash = _grants_hash(policy)
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    candidate_paths = {
        str(node.get("path") or "")
        for section in ("nodes", "seeds")
        for node in (payload.get(section) or [])
        if isinstance(node, Mapping) and node.get("path")
    }
    if not (who.resolved and who.audience_id == OWNER_AUDIENCE):
        # An edge may name a page that was not returned as a node: a capped
        # neighbour, or a target the node list never carried. Decide the page
        # behind every `file:` endpoint that exists, so the edge cannot outlive
        # the node it points at. A key that names no file is a placeholder for
        # an unresolved link, not a page, and is left to the link's own text.
        for edge in payload.get("edges") or []:
            if not isinstance(edge, Mapping):
                continue
            for field_name in ("src_key", "dst_key"):
                key = str(edge.get(field_name) or "")
                if key.startswith("file:") and store_read.holds_file(vault_root, key[5:]):
                    candidate_paths.add(key[5:])
    withheld = {
        rel_path
        for rel_path in candidate_paths
        if (
            decision := _decide_path(
                vault_root,
                rel_path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
            )
        )
        is None
        or decision.level < RELEASE_FLOOR
    }
    for rel_path in candidate_paths:
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=_decide_path(
                vault_root,
                rel_path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
            ),
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="withheld" if rel_path in withheld else "released",
            purpose=declared_purpose,
        )
    payload = guard_seed(payload, frozenset(withheld))
    for rel_path in sorted(candidate_paths):
        decision = _decide_path(
            vault_root,
            rel_path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
        )
        if decision is not None and decision.release_strip:
            payload = bridges.strip_provenance(payload, decision.release_strip)
    return payload


def guard_referents(
    vault_root: Path,
    payload: dict[str, Any],
    release: AnnotatedHits,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> dict[str, Any] | None:
    """Apply release decisions to entity candidates and their evidence paths."""
    if release.blocked:
        return None
    vault_root = Path(vault_root)
    guarded = copy.deepcopy(payload)
    who = principal if principal is not None else effective_principal()
    policy, release_gate_active = gate_state(vault_root, principal=who)
    if policy.blocked or (not policy.empty and not who.resolved):
        _record_blocked_outcome(who.audience_id)
        return None
    # Both are counted over the whole entity registry before admission.
    if release_gate_active or caller_restricted(vault_root, principal=principal, purpose=purpose):
        guarded.pop("reasons", None)
        guarded.pop("omitted_candidate_count", None)

    tombstoned: set[str] = set()
    for section in ("resolved", "candidates"):
        for item in guarded.get(section, []):
            if not isinstance(item, Mapping):
                continue
            path = str(item.get("path") or "")
            if path and (lifecycle.is_tombstoned(vault_root, path)
                         or not content_permits(vault_root, path, who)):
                tombstoned.add(path)
            for evidence in item.get("evidence") or []:
                if not isinstance(evidence, Mapping):
                    continue
                for field_name in ("seed", "anchor", "path"):
                    evidence_path = evidence.get(field_name)
                    if isinstance(evidence_path, str) and (
                        lifecycle.is_tombstoned(vault_root, evidence_path)
                        or not content_permits(vault_root, evidence_path, who)
                    ):
                        tombstoned.add(evidence_path)

    withheld = set(release.withheld_paths) | tombstoned
    decisions: dict[str, Decision | None] = {}
    if not _file_policy_empty(vault_root, policy, principal=who):
        grants_hash = _grants_hash(policy)
        declared_purpose = _declared_purpose(vault_root, who, purpose)
        candidate_paths = {
            str(item.get("path") or "")
            for section in ("resolved", "candidates")
            for item in guarded.get(section, [])
            if isinstance(item, Mapping) and item.get("path")
        }
        for rel_path in sorted(candidate_paths):
            decision = _decide_path(
                vault_root,
                rel_path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
            )
            decisions[rel_path] = decision
            if decision is None or decision.level < RELEASE_FLOOR:
                withheld.add(rel_path)
            _outcome_for_decision(
                vault_root,
                rel_path,
                decision=decision,
                policy=policy,
                audience=who.audience_id, principal=who,
                outcome="withheld" if rel_path in withheld else "released",
                purpose=declared_purpose,
            )

    frozen_withheld = frozenset(withheld)
    for section in ("resolved", "candidates"):
        kept: list[dict[str, Any]] = []
        for raw_item in guarded.get(section, []):
            if not isinstance(raw_item, Mapping):
                continue
            item = dict(raw_item)
            if _names_withheld(item.get("path"), frozen_withheld):
                continue
            evidence = item.get("evidence")
            if isinstance(evidence, list):
                item["evidence"] = [
                    value
                    for value in evidence
                    if not _names_withheld(value, frozen_withheld, reference_field=True)
                ]
            decision = decisions.get(str(item.get("path") or ""))
            if decision is not None and decision.release_strip:
                protected = {
                    key: item[key] for key in ("path", "title", "entity_type") if key in item
                }
                detail = {key: value for key, value in item.items() if key not in protected}
                stripped = bridges.strip_provenance(detail, decision.release_strip)
                item = dict(protected)
                if isinstance(stripped, Mapping):
                    item.update(stripped)
            kept.append(item)
        guarded[section] = kept

    expected = guarded.get("expected_count")
    resolved_count = len(guarded.get("resolved") or [])
    if isinstance(expected, int):
        if resolved_count > expected:
            guarded["status"] = "ambiguous"
            guarded.pop("unresolved_count", None)
        elif resolved_count == expected:
            guarded["status"] = "resolved"
            guarded.pop("unresolved_count", None)
        else:
            guarded["status"] = "partial" if resolved_count else "unresolved"
            guarded["unresolved_count"] = expected - resolved_count
    else:
        guarded["status"] = "resolved" if resolved_count else "unresolved"
        guarded.pop("unresolved_count", None)
    return guarded


class PageVisibility(enum.Enum):
    """`page_visibility`'s answer. `UNAVAILABLE` means a store read the check needed was refused or failed."""

    VISIBLE = "visible"
    HIDDEN = "hidden"
    UNAVAILABLE = "unavailable"


_VISIBILITY_UNAVAILABLE_LOGGED = "page_visibility_unavailable_logged"
#: Outside a store request (a background walk), an outage is logged at most once per this many seconds, with the
#: count withheld since, so a walk over many pages logs one line, not one per page.
_UNAVAILABLE_LOG_INTERVAL_SECONDS = 60.0
_unavailable_log_lock = threading.Lock()
_unavailable_unlogged = 0
_unavailable_logged_at: float | None = None


def _log_unavailable(vault_root: Path) -> None:
    """Log a withheld page whose visibility could not be checked: once per store request, else once per interval.

    Without it an outage reads as pages that are simply absent.
    """
    global _unavailable_unlogged, _unavailable_logged_at
    from ..vault_store import read as store_read

    memo = store_read.request_memo(vault_root)
    if memo is not None:
        if not memo.get(_VISIBILITY_UNAVAILABLE_LOGGED):
            memo[_VISIBILITY_UNAVAILABLE_LOGGED] = True
            log.warning("event=page_visibility outcome=unavailable action=withheld")
        return
    with _unavailable_log_lock:
        _unavailable_unlogged += 1
        now = time.monotonic()
        if _unavailable_logged_at is not None and now - _unavailable_logged_at < _UNAVAILABLE_LOG_INTERVAL_SECONDS:
            return
        withheld, _unavailable_unlogged, _unavailable_logged_at = _unavailable_unlogged, 0, now
    log.warning("event=page_visibility outcome=unavailable action=withheld pages=%d", withheld)


def quick_page_visible(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> bool:
    """`page_visibility` for a caller whose answer cannot say "could not check": only `VISIBLE` is True.

    An unavailable check withholds the page; `page_visibility` logs it.
    """
    return page_visibility(vault_root, rel_path, principal=principal, purpose=purpose) is PageVisibility.VISIBLE


def page_visibility(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> PageVisibility:
    """Is `rel_path` visible to the CURRENT principal, decided on the release
    plane alone — no packet, no compile.

    For an activation `anchor` naming a page rather than an index row
    (design close-memory-loop, agent-picked page), the expensive part —
    `_carried_packet`'s full unit lane, current-state lookup and budget
    assembly — buys NOTHING when the answer was always going to be the
    refusal a withheld page gets: measured at 80 ms against 15 ms for an
    unknown ref, because the compile ran to completion before the release
    plane was ever consulted. This is that consultation, moved first.

    Reuses `_decide_path` — the SAME per-path decision `guard_working_set`
    makes after compiling, memoized per request identity AND page identity —
    so calling it again from `guard_working_set` for the identical path is
    the memo hit, never a second stat or a second parse.

    Errs towards compiling on anything this function does not itself fully
    resolve: an ungoverned vault (`policy.empty`) is visible outright, and a
    principal or policy state this function cannot decide returns `True` and
    leaves the actual call to `guard_working_set`, which already owns it and
    runs regardless. This can only ever produce an EARLY refusal matching
    what the guard would decide anyway, or a no-op that falls through to the
    unchanged compile-then-guard path — never a decision the guard would not
    also have made.

    A content floor that could not read its store answers `UNAVAILABLE`, never
    `HIDDEN`: every caller withholds the page, and a caller whose result can
    say "could not check" says so instead of reporting the page absent.
    """
    if lifecycle.is_tombstoned(vault_root, rel_path):
        return PageVisibility.HIDDEN
    who = principal if principal is not None else effective_principal()
    unavailable = False

    def note_unavailable() -> None:
        nonlocal unavailable
        unavailable = True

    if not content_permits(vault_root, rel_path, who, on_unavailable=note_unavailable):
        # A floor that could not read its store decided nothing about this page.
        if not unavailable:
            return PageVisibility.HIDDEN
        _log_unavailable(vault_root)
        return PageVisibility.UNAVAILABLE
    policy, _release_gate_active = gate_state(vault_root, principal=who)
    if _file_policy_empty(vault_root, policy, principal=who):
        return PageVisibility.VISIBLE
    if policy.blocked:
        return PageVisibility.HIDDEN
    who = principal if principal is not None else effective_principal()
    if not who.resolved:
        return PageVisibility.HIDDEN
    grants_hash = _grants_hash(policy)
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    decision = _decide_path(
        vault_root,
        rel_path,
        policy=policy,
        principal=who, audience=who.audience_id,
        purpose=declared_purpose,
        grants_hash=grants_hash,
        authorization_session=who.authorization_session_id,
        authorization_context=who.verified_authorization_session,
    )
    if decision is None:
        # Undecidable is not admissible: `guard_working_set` withholds an
        # existing-but-undecided path the same way. The caller has already
        # proven the path exists (`_eligible_agent_page`), so `None` here
        # means genuinely undecidable, never merely absent.
        return PageVisibility.HIDDEN
    return PageVisibility.VISIBLE if decision.level >= RELEASE_FLOOR else PageVisibility.HIDDEN


def _bound_operation_decides_as(root: Path, policy: Policy, who: RequestPrincipal, purpose: str | None) -> bool:
    """Whether the bound writer's operation is this caller's, under this policy.

    `_decide_path` under a bound writer refuses another principal or purpose and withholds under another
    policy, whatever the page. A set decided by class would skip that check, so such a set stays per page.
    """
    writer = bound_writer(root)
    if writer is None:
        return True
    operation = writer._operation
    return (operation is not None and operation.who == who and operation.purpose == purpose
            and operation.policy.fingerprint == policy.fingerprint)


def _release_admission_identity(
    root: Path, policy: Policy, who: RequestPrincipal, purpose: str | None,
    grants_hash: str, tombstones: frozenset[str], *, within_request: bool = False,
    lineage: tuple | None = None,
) -> tuple | None:
    """Name every non-page dependency of a publishable release verdict.

    `within_request` names the classes of one set that a request decides for itself and publishes nowhere,
    so a bound writer and an empty policy, whose live collection state a publication cannot name, may have
    them: a page that the class route serves is not collection-relevant (`page_admission.simple_page`).
    `lineage` is what the caller knows of the inherited classes; without it they are read here.
    """
    # Sessions read time; writers and empty policies can read live collection ownership.
    if (policy.blocked or not who.resolved
            or who.authorization_session_id is not None
            or who.verified_authorization_session is not None):
        return None
    if within_request:
        if not _bound_operation_decides_as(root, policy, who, purpose):
            return None
    elif policy.empty or bound_writer(root) is not None:
        return None
    try:
        boundary = connector_boundary.admission_identity(root, who)
    except connector_boundary.BoundaryUnavailable:
        return None
    if lineage is None and (lineage := _lineage_identity(root, policy)) is None:
        return None
    return ("release", str(root), policy.fingerprint, grants_hash, who.audience_id,
            purpose, boundary, tombstones, *lineage, *_access_identity(root, who))


def _lineage_identity(root: Path, policy: Policy) -> tuple | None:
    """What a published page verdict under `policy` read of inherited classes, for its identity.

    A verdict under a class policy names the pages stamp because classes can spread without a page edit.
    Until affected pending changes settle, decide paths at the current snapshot before keeping another verdict.
    """
    if not policy.class_scope_ids:
        return ()
    from ..vault_store import sensitivity_lineage

    stamp = sensitivity_lineage.pages_stamp(root)
    if stamp is None:
        return None
    overlay = sensitivity_lineage.request_gate(root).overlay
    if overlay.unsettled is not None or overlay.withheld or overlay.linked:
        return None
    return (stamp,)


class HeldVerdicts:
    """Kept, page-local release verdicts of served units, reused from one request to the next.

    Only `classify_units` with `held` reads or writes it. An entry exists for a unit that was KEPT, whose
    decision read nothing beyond its page, the policy and the caller (`_decision_is_page_local`,
    `_page_local_path`), and whose text links no other page. A refusal is never held: each one is
    decided, and receipted, live. An entry is reused only while every input of the verdict is the one
    it was decided under: the release identity (`_release_admission_identity` and the caller's
    restriction), the membership inputs, the exact unit, the page's stat and the version that the
    caller vouches for, and the page is still readable. A changed input leaves its entry unmatched, so
    that unit is decided live and the entry is replaced. `span` names the two spans that report the units reused and the units
    decided, and the owner of the stage chooses it.
    """

    __slots__ = ("_entries", "_lock", "_max", "span")

    def __init__(self, capacity: int, span: str) -> None:
        self._entries: OrderedDict[tuple[str, str], tuple] = OrderedDict()
        self._lock = threading.Lock()
        self._max = capacity
        self.span = span

    def reuses(self, slot: tuple[str, str], inputs: tuple) -> bool:
        with self._lock:
            if self._entries.get(slot) != inputs:
                return False
            self._entries.move_to_end(slot)
            return True

    def keep(self, slot: tuple[str, str], inputs: tuple) -> None:
        with self._lock:
            self._entries[slot] = inputs
            self._entries.move_to_end(slot)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class HeldUnits(NamedTuple):
    """The opt-in of one `classify_units` call: the holder, and for each unit the version of its page that
    the caller vouches for (a catalogue's source signature), so a unit with a changed version is decided live."""

    verdicts: HeldVerdicts
    versions: Sequence[str]


def _unit_page_path(unit: Mapping[str, Any]) -> str:
    """The page path a served unit's provenance names, or an empty string."""
    provenance = unit.get("provenance")
    return str(provenance.get("path") or "") if isinstance(provenance, Mapping) else ""


class _HeldRead:
    """One `classify_units` call's use of its holder: the inputs every unit shares and each unit's own probe."""

    def __init__(self, root: Path, units: Sequence[Mapping[str, Any]], held: HeldUnits, identity: str, subject: tuple):
        self.root, self.units, self.held = root, units, held
        self.identity, self.subject = identity, subject
        #: Unit index to `(page path, holder slot, the inputs it is held under)`, read before any decision.
        self.probes: dict[int, tuple[str, tuple[str, str], tuple]] = {}

    @classmethod
    def open(
        cls, root: Path, policy: Policy, who: RequestPrincipal, purpose: str | None,
        units: Sequence[Mapping[str, Any]], held: HeldUnits,
    ) -> _HeldRead | None:
        """The read for this request, or None when it cannot name every input of a verdict: an empty policy,
        an authorization session, a blocked policy, an unresolved caller or a bound writer (what
        `_release_admission_identity` refuses; the first two are checked here so their purpose is not read)."""
        if policy.empty or who.authorization_session_id is not None or who.verified_authorization_session is not None:
            return None
        identity = _release_admission_identity(
            root, policy, who, _declared_purpose(root, who, purpose), _grants_hash(policy), lifecycle.tombstoned_paths(root),
        )
        if identity is None:
            return None
        # The restriction of the caller changes the unit that is decided (`_unit_verdict`).
        named = f"{_frozen_release_identity(identity)}\0{int(caller_restricted(root, principal=who))}"
        return cls(root, units, held, hashlib.sha256(named.encode()).hexdigest(), membership_module.subject_inputs(root, policy))

    def reusable(self) -> set[int]:
        """The units whose held verdict is current. Each unit's probe is taken here, before its decision, so a page
        that changes meanwhile is held under the older stat and found changed by the next request."""
        from ..vault_store import read

        named = [(index, _unit_page_path(unit)) for index, unit in enumerate(self.units) if self.held.versions[index]]
        named = [(index, path) for index, path in named if path]
        # One batched read of the store's page metadata, so no later live decision's stat asks the store a query of its own.
        read.prime_page_metadata(self.root, [path for _, path in named] + [
            place for _, path in named if membership_module.is_captured_text(path)
            for place in membership_module.page_places(path)])
        ordinary = [(index, path) for index, path in named if _page_local_path(self.root, path, withheld=False)]
        # One batched stat for the units about to be probed; a page with no stat is decided live, as one whose stat raised was.
        stats = find_corpus.page_stats([self.root / path for _, path in ordinary], self.root)
        reusable = []
        for index, path in ordinary:
            stat = stats.get(self.root / path)
            if stat is None:
                continue
            unit_key = hashlib.sha256(json.dumps(self.units[index], sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
            inputs = (self.subject, unit_key, stat.st_mtime_ns, stat.st_size, self.held.versions[index])
            self.probes[index] = (path, (self.identity, path), inputs)
            if self.held.verdicts.reuses(self.probes[index][1], inputs):
                reusable.append(index)
        # The readable-page proof a refusal uses (`_page_local_path(withheld=True)`): an unreadable page moves neither
        # its stat nor its signature, and a held kept verdict would outlive the live refusal that `guard_block` then
        # reaches. It runs once, for the units about to be reused; a cold listing proves nothing here.
        # A wrong refusal of the proof costs one unit decided live: latency, never a different verdict.
        readable = _readable_pages(self.root, [self.probes[index][0] for index in reusable])
        return {index for index in reusable if self.probes[index][0] in readable}

    def remember(self, decided: Sequence[int], verdicts: Sequence[str], ctx: _PacketRelease | None) -> None:
        """Hold each unit of `decided` that was kept on a decision that read its page alone. A unit that names
        another page (a link in its text, a second reading of its reference) is decided against that page too."""
        if ctx is None:
            return
        for index, verdict in zip(decided, verdicts, strict=True):
            probe = self.probes.get(index)
            if probe is None or verdict != UNIT_KEPT:
                continue
            path, slot, inputs = probe
            decision = ctx.decisions.get(path)
            named, names, _readings, unresolvable = _working_set_paths({"units": [self.units[index]]})
            if decision is not None and _decision_is_page_local(decision) and named == {path} and not names and not unresolvable:
                self.held.verdicts.keep(slot, inputs)


def _freeze_identity_value(value: Any) -> Any:
    if isinstance(value, connector_boundary.Ceiling):
        # Without a view this is the sorted denied scopes, the form that held reports already stored.
        return _freeze_identity_value(value.key())
    if isinstance(value, (frozenset, set)):
        return sorted(_freeze_identity_value(item) for item in value)
    if isinstance(value, (tuple, list)):
        return [_freeze_identity_value(item) for item in value]
    return value


def _frozen_release_identity(identity: tuple | None) -> str | None:
    """Canonical serialization of a release-admission identity, for equality across time."""
    if identity is None:
        return None
    # Earlier held reports classified pages with a different bridge check. Read their pages again.
    return json.dumps(
        _freeze_identity_value((*identity, 2)), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )


def rules_limit_caller(vault_root: Path) -> bool:
    """Whether the policy may withhold a page from the request's caller: a rule names it, or the policy does not compile.

    An owner whom a rule names passes `caller_restricted`, which asks about the connection and marked originals only.
    """
    who = effective_principal()
    policy, _release_gate_active = gate_state(Path(vault_root), principal=who)
    return policy.blocked or any(rule.audience == who.audience_id for rule in policy.rules)


def counted_pages(vault_root: Path, pages: Callable[[], Iterable[str]]) -> frozenset[str] | None:
    """The pages of `pages` whose text a count may cover for the request's caller, or None when it may cover them all.

    For a count or a list of names that no later check of a hit corrects, where the reader has no released set. The
    policy answers first: while it compiles, no rule of it withholds a page from an unrestricted owner whom no rule
    names. The store's own answer is no proof, because it releases every page to the owner under any policy. Another
    caller, or an owner whom a rule names, gets a decision for each page; the loop stops early only where the read
    has a checkpoint of its own (`request_budget.checking`). A page withheld for its own state, such as a bridge note without an approved release, is not seen here.
    """
    root = Path(vault_root)
    who = effective_principal()
    gone = lifecycle.tombstoned_paths(root)
    if (not caller_restricted(root, principal=who) and not rules_limit_caller(root)
            and (not gone or not any(lifecycle.is_tombstoned_in(gone, path) for path in pages()))):
        return None
    wanted = tuple(pages())
    keep = page_release_filter(root, principal=who, pages=wanted)
    if keep is None:
        return None
    counted = set()
    for path in wanted:
        request_budget.checkpoint()
        if keep(path):
            counted.add(path)
    return frozenset(counted)


def page_release_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    pages: Iterable[str] | None = None,
) -> Callable[[str], bool] | None:
    """`quick_page_visible` for many pages in one request, or `None` when
    every page is released: an ungoverned vault with no tombstone, where none
    of `pages` (every page the caller will ask about) has an intrinsic floor
    (`raw_protection.floored`).
    Without `pages` a callable is always returned, since a marked original
    can be withheld even under an empty policy.

    The policy, the tombstones, the principal, the grants hash and the
    declared purpose are resolved once, and each page costs only its own
    memoized decision (`_decide_path`). Answers exactly what
    `quick_page_visible` answers per page, so the per-page policy reload that
    re-signs the governance tree on every call is paid once, not per page."""
    root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    policy, _release_gate_active = gate_state(root, principal=who)
    memo: dict[tuple, Decision | None] = {}
    if _file_policy_empty(root, policy, principal=who):
        tombstones = lifecycle.tombstoned_paths(root)
        if (not tombstones and pages is not None and not any(map(raw_protection.floored, pages))
                and connector_boundary.unrestricted(root, who)):
            return None
        if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones:
            return lambda _rel_path: False
        return lambda rel_path: (
            lifecycle._normalize_rel(rel_path) not in tombstones
            and content_permits(root, rel_path, who)
        )
    if policy.blocked or not who.resolved:
        return lambda _rel_path: False
    grants_hash = _grants_hash(policy)
    declared_purpose = _declared_purpose(root, who, purpose)
    tombstones = lifecycle.tombstoned_paths(root)

    def released(rel_path: str, publish: bool) -> tuple[bool, bool]:
        if not content_permits(root, rel_path, who):
            return False, publish and _page_local_path(root, rel_path, withheld=True, who=who)
        boundary_key = connector_boundary.cache_identity(root, who)
        key = (rel_path, boundary_key)
        if key not in memo:
            decision = None
            if not lifecycle.is_tombstoned(root, rel_path):
                decision = _decide_path(
                    root,
                    rel_path,
                    policy=policy,
                    principal=who, audience=who.audience_id,
                    purpose=declared_purpose,
                    grants_hash=grants_hash,
                    authorization_session=who.authorization_session_id,
                    authorization_context=who.verified_authorization_session,
                )
            memo[key] = decision
        decision = memo[key]
        allowed = decision is not None and decision.level >= RELEASE_FLOOR
        return allowed, (publish and decision is not None and _decision_is_page_local(decision)
                         and _page_local_path(root, rel_path, withheld=not allowed, who=who))

    return AdmittedPredicate(Admission(
        lambda: _release_admission_identity(
            root, policy, who, declared_purpose, grants_hash, tombstones,
        ),
        released,
        lambda paths, publish: _stored_admission_many(
            root, paths, publish, policy=policy, who=who, purpose=declared_purpose,
            tombstones=tombstones, identity=lambda: _release_admission_identity(
                root, policy, who, declared_purpose, grants_hash, tombstones,
            ), scalar=released,
        ),
    ))


#: What `classify_units` says about one would-be packet unit.
UNIT_KEPT = "kept"
#: Removed without a marker (L0): the caller may not learn it existed.
UNIT_WITHHELD_SILENTLY = "withheld_silently"
#: Removed with a `missing[] {role, reason: "withheld"}` marker (a notice level).
UNIT_WITHHELD_NOTICED = "withheld_noticed"


@dataclass
class _PacketRelease:
    """Every path one packet names, decided once for one caller.

    `decide` decides a further path (a relisted carried link) on the same
    terms. `record` says which outcomes reach the disclosure receipt: `all`
    for the packet the caller is served, `withheld` while compiling, when only
    a refusal is certain to belong to this request.
    """

    vault_root: Path
    policy: Policy
    who: RequestPrincipal
    record: str
    policy_decides: bool
    tombstoned: set[str]
    withheld: set[str]
    prose_resolved: dict[str, tuple[str, ...]]
    decisions: dict[str, Decision | None] = field(default_factory=dict)
    invalid_refs: frozenset[str] = frozenset()
    frozen: frozenset[str] = frozenset()
    declared_purpose: str | None = None
    grants_hash: str | None = None

    def decide(self, rel_path: str, *, tombstones: frozenset[str] | None = None) -> None:
        """Decide `rel_path` for this caller, record the outcome, and add it to
        `withheld` when it may not be released. Only with a file policy."""
        from ..vault_store import read as store_read

        vault_root = self.vault_root
        decision = _decide_path(
            vault_root,
            rel_path,
            policy=self.policy,
            principal=self.who,
            audience=self.who.audience_id,
            purpose=self.declared_purpose,
            grants_hash=self.grants_hash,
            tombstones=tombstones,
            authorization_session=self.who.authorization_session_id,
            authorization_context=self.who.verified_authorization_session,
        )
        self.decisions[rel_path] = decision
        if decision is not None:
            if decision.level < RELEASE_FLOOR:
                self.withheld.add(rel_path)
        elif rel_path in self.tombstoned or store_read.page_exists(vault_root, rel_path):
            # `_decide_path` returns `None` for BOTH a genuinely
            # tombstoned/unreadable/unclassifiable EXISTING path and a
            # path that simply does not exist. The latter is expected
            # for a PHANTOM interpretation reading (R3): `named_paths`
            # is the union of every candidate's readings
            # (`_interpretations_for`), and an ambiguous candidate's
            # non-real readings are validated as safe relative paths
            # (`_is_safe_relative_path`) but never claimed to exist.
            # Adding a phantom reading to `withheld` corrupts
            # `frozen`'s canonical-key comparisons (`_names_withheld`)
            # against every OTHER field in the packet -- and a phantom
            # reading is frequently IDENTICAL to the candidate's own
            # original text (`path.md#current`'s literal-reading IS
            # `ref` itself), so it falsely matched its own item, as
            # though a real withheld page shared that exact spelling --
            # dropping a unit under a policy scoped to an entirely
            # different folder. Only an existing-but-undecidable path is
            # withheld here; the invalid_refs computation below makes
            # the identical existence check for the phantom-vs-denied
            # distinction, against `decisions`/`tombstoned`/the
            # filesystem.
            self.withheld.add(rel_path)
        outcome = "withheld" if rel_path in self.withheld else "released"
        if self.record == "all" or outcome == "withheld":
            _outcome_for_decision(
                vault_root,
                rel_path,
                decision=decision,
                policy=self.policy,
                audience=self.who.audience_id, principal=self.who,
                outcome=outcome,
                purpose=self.declared_purpose,
            )

    def noticed(self, rel_path: str) -> bool:
        """Was `rel_path` withheld at a notice level, which the caller may know of?"""
        decision = self.decisions.get(rel_path)
        return rel_path in self.withheld and decision is not None and decision.level > LEVEL_NONE


def _floor_withholds(
    vault_root: Path, rel_path: str, who: RequestPrincipal, tombstones: frozenset[str] | None = None,
) -> bool:
    """Apply the tombstone and the content floors before any file-policy decision."""
    if tombstones is None:
        tombstones = lifecycle.tombstoned_paths(vault_root)
    return lifecycle.is_tombstoned_in(tombstones, rel_path) or not content_permits(
        vault_root, rel_path, who
    )


def _without_prose(value: Any) -> Any:
    """`value` without the text fields whose links `_working_set_paths` reads."""
    if isinstance(value, Mapping):
        return {key: _without_prose(item) for key, item in value.items() if key not in _WORKING_SET_PROSE_FIELDS}
    return [_without_prose(item) for item in value] if isinstance(value, (list, tuple)) else value


def _packet_release(
    vault_root: Path,
    packet: Mapping[str, Any],
    release: AnnotatedHits,
    *,
    policy: Policy,
    release_gate_active: bool,
    who: RequestPrincipal,
    purpose: str | None,
    record: str,
) -> _PacketRelease | None:
    """Decide every path `packet` names for `who`, or `None` when there is
    nothing to decide: no governance, no gate and nothing withheld."""
    from ..vault_store import read as store_read

    named_paths, prose_names, interpretations, unresolvable = _working_set_paths(packet)

    # An excluded page that only a text names counts as an absent one. The terminal guard shows both alike in the text,
    # and an item that went for it would tell that the page exists. A page that a path field names still decides, by its
    # path: a name never leads to an excluded page, whatever another item's field holds.
    excludes = access.request_indexable_filter(vault_root)[1] is not None
    in_fields = _working_set_paths(_without_prose(packet))[0] if excludes else set()

    def as_absent(path: str) -> bool:
        return excludes and bool(path) and path not in in_fields and _access_withholds(vault_root, path, who)

    named_paths = {path for path in named_paths if not as_absent(path)}
    # One lifecycle snapshot per pass. The terminal guard takes its own after compilation.
    tombstones = lifecycle.tombstoned_paths(vault_root) if named_paths or prose_names else frozenset()

    def refused(path: str) -> bool:
        # A packet's units come from indexed pages, so an excluded page is only named here.
        return _floor_withholds(vault_root, path, who, tombstones) and (
            lifecycle.is_tombstoned_in(tombstones, path)
            or not _named_as_absent(vault_root, path, who, policy))

    tombstoned = {path for path in named_paths if path and refused(path)}
    withheld = {path for path in release.withheld_paths if not as_absent(path)} | tombstoned
    if not release_gate_active and policy.empty and not withheld:
        # Nothing to decide, so nothing to resolve. A vault that has opted into no
        # governance must not depend on a DERIVED index for its reads: resolving
        # above this line made a sidecar hiccup abstain a request that had no
        # release decision to take. Governed vaults fall through and keep failing
        # closed.
        #
        # `unresolvable`/`interpretations` are deliberately NOT part of this
        # condition: an ungoverned vault has no release decision to withhold
        # from in the first place, so an ambiguous or malformed reference
        # here changes nothing.
        return None

    # Prose resolution happens only now, when the decision loop below (or the
    # already-withheld set) will actually use it.
    prose_resolved = {
        name: tuple(path for path in paths if not (excludes and path and _access_withholds(vault_root, path, who)))
        for name, paths in _resolved_prose_names(vault_root, prose_names).items()
    }
    resolved_paths = {path for paths in prose_resolved.values() for path in paths}
    named_paths |= resolved_paths
    withheld |= {path for path in resolved_paths if path and refused(path)}

    ctx = _PacketRelease(
        vault_root=vault_root,
        policy=policy,
        who=who,
        record=record,
        policy_decides=not _file_policy_empty(vault_root, policy, principal=who),
        tombstoned=tombstoned,
        withheld=withheld,
        prose_resolved=prose_resolved,
    )
    if ctx.policy_decides:
        ctx.grants_hash = _grants_hash(policy)
        ctx.declared_purpose = _declared_purpose(vault_root, who, purpose)
        named = sorted(path for path in named_paths if path)
        # Announced, the store decides every named page on one request instead of one per page.
        with deciding(named):
            for rel_path in named:
                ctx.decide(rel_path, tombstones=tombstones)

    # A candidate the guard could not resolve to a single real page has
    # a SET of interpretations instead (R3): a plain string containing `#`
    # or `|` is genuinely ambiguous between "a filename with that
    # character" and "a path plus a fragment/alias", so every reading is a
    # hypothesis, not a guess to make. `invalid_refs` starts from
    # `unresolvable` -- a candidate with no safety-valid interpretation at
    # all, a pure syntax fact independent of policy -- and, only when an
    # actual policy exists to decide against, ALSO gains any candidate
    # whose readings are not every-one-admitted: none of them existed, or
    # at least one that did was not released. An interpretation the decide
    # loop above already decided is read from `decisions`; one it never
    # reached (unresolved names, or simply undecided under an empty
    # policy) is checked for existence directly -- never `stat()` on one
    # that failed `_is_safe_relative_path`, since `interpretations` never
    # contains one. Withheld by exact text match on the ORIGINAL candidate
    # (`_value_names_an_invalid_reference`, applied per item below), not
    # through `frozen`/`_names_withheld`: that matcher compares CANONICAL
    # keys, and `_canonical_reference` returns `None` for a candidate that
    # unwraps to an empty string, which can never equal any canonical key,
    # including its own.
    invalid_refs: set[str] = set(unresolvable)
    if ctx.policy_decides:
        for candidate, readings in interpretations.items():
            existing_decisions: list[Decision | None] = []
            for reading in readings:
                decision = ctx.decisions.get(reading)
                if decision is not None:
                    existing_decisions.append(decision)
                elif reading in tombstoned or store_read.page_exists(vault_root, reading):
                    existing_decisions.append(None)
            if not existing_decisions or any(
                d is None or d.level < RELEASE_FLOOR for d in existing_decisions
            ):
                invalid_refs.add(candidate)
    ctx.invalid_refs = frozenset(invalid_refs)

    # The match set is wider than the withheld PATH set on purpose. `_withheld_keys`
    # derives its comparison keys from filenames, so a prose link spelled as the
    # page's TITLE — `[[Kill switch for risky releases]]` — canonicalises to
    # something that is no filename stem and matched nothing, even though the path
    # it resolves to was decided and withheld. Every name that resolved to a
    # withheld path is therefore added as its own match key, in BOTH the spelling
    # the prose contained and its normalised form: the matcher casefolds without
    # normalising, so a normalised key alone misses an NBSP or full-width spelling.
    #
    # Deliberately local to this guard. The same gap exists in the shared
    # `_withheld_keys` that `guard_referents` and hit projection use, and fixing it
    # there changes what every consumer strips; that root cause gets its own change.
    ctx.frozen = frozenset(
        withheld
        | {
            name
            for name, paths in prose_resolved.items()
            if any(path in withheld for path in paths)
        }
    )
    return ctx


def _unit_verdict(
    unit: Mapping[str, Any], ctx: _PacketRelease
) -> tuple[dict[str, Any] | None, str]:
    """The unit as the caller may be served it, or `None`, and the verdict.

    A removed unit is `UNIT_WITHHELD_NOTICED` when a path it names was withheld
    at a notice level, so its removal may be reported; otherwise silently.
    """
    provenance = unit.get("provenance")
    if isinstance(provenance, Mapping):
        unit = {**unit, "provenance": project_holder_provenance(
            provenance, restricted=caller_restricted(ctx.vault_root, principal=ctx.who),
        )}
    kept = _guarded_unit(unit, ctx.frozen, ctx.decisions, ctx.invalid_refs)
    if kept is not None:
        return kept, UNIT_KEPT
    # Only what removes a unit can report its removal. Of its provenance, that
    # is `path` and `anchor`: `_guarded_unit` strips any other withheld field,
    # such as a `superseded_by` target, and keeps the unit.
    provenance = unit.get("provenance")
    removing = {
        **unit,
        "provenance": {
            key: provenance[key] for key in ("path", "anchor") if key in provenance
        } if isinstance(provenance, Mapping) else provenance,
    }
    named_paths, prose_names, _interpretations, _unresolvable = _working_set_paths(
        {"units": [removing]}
    )
    named_paths |= {
        path for name in prose_names for path in ctx.prose_resolved.get(name, ())
    }
    if any(ctx.noticed(path) for path in named_paths):
        return None, UNIT_WITHHELD_NOTICED
    return None, UNIT_WITHHELD_SILENTLY


def classify_units(
    vault_root: Path,
    units: Sequence[Mapping[str, Any]],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    held: HeldUnits | None = None,
    whole_pages: bool = False,
) -> list[str]:
    """What the working-set guard would do with each would-be packet unit,
    decided in one pass by the rule `guard_working_set` applies to `units`.

    `whole_pages` also refuses every unit of a page that the caller may read only with its sources' names stripped.
    A block that serves lines out of their page asks for it: no field it serves can then name such a source.

    The compiler asks this while it chooses lenses, slots, pointers and
    abstention (`ReaderView`). Each path refused to the caller is receipted
    here, because a unit removed now never reaches the guard; a released path
    is receipted only if the served packet names it.

    `held` lets a caller whose units read no turn data reuse a kept verdict while every input of it is
    unchanged (`HeldVerdicts`); the rest are decided together in one pass, and the verdicts are returned
    in the order of `units`. Terminal egress never passes it: the guard decides the served units afresh.
    """
    root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    policy, release_gate_active = gate_state(root, principal=who)
    if policy.blocked or (not policy.empty and not who.resolved):
        return [UNIT_WITHHELD_SILENTLY] * len(units)
    if held is None or whole_pages:  # a held verdict was decided without `whole_pages`
        verdicts, ctx = _decide_units(root, units, policy, release_gate_active, who, purpose)
        if not whole_pages or ctx is None:
            return verdicts
        return [
            UNIT_WITHHELD_SILENTLY if verdict == UNIT_KEPT and _is_stripped(unit, ctx) else verdict
            for unit, verdict in zip(units, verdicts, strict=True)
        ]
    with call_spans.span(f"{held.verdicts.span}_held", {"units": 0}) as held_fields:
        reading = _HeldRead.open(root, policy, who, purpose, units, held)
        reused = set() if reading is None else reading.reusable()
        held_fields["units"] = len(reused)
    live = [index for index in range(len(units)) if index not in reused]
    with call_spans.span(f"{held.verdicts.span}_live", {"units": len(live)}):
        decided, ctx = _decide_units(
            root, [units[index] for index in live], policy, release_gate_active, who, purpose,
        ) if live else ([], None)
        if reading is not None:
            reading.remember(live, decided, ctx)
    verdicts = [UNIT_KEPT] * len(units)
    for index, verdict in zip(live, decided, strict=True):
        verdicts[index] = verdict
    return verdicts


def _is_stripped(unit: Mapping[str, Any], ctx: _PacketRelease) -> bool:
    """Whether the unit's page is released to the caller only with its sources' names stripped."""
    decision = ctx.decisions.get(str((unit.get("provenance") or {}).get("path") or ""))
    return decision is not None and bool(decision.release_strip)


def _decide_units(
    root: Path, units: Sequence[Mapping[str, Any]], policy: Policy, release_gate_active: bool,
    who: RequestPrincipal, purpose: str | None,
) -> tuple[list[str], _PacketRelease | None]:
    """The verdict of each of `units` in one pass, with the pass's decisions (None when nothing was decided)."""
    ctx = _packet_release(
        root,
        {"units": list(units)},
        AnnotatedHits(hits=[]),
        policy=policy,
        release_gate_active=release_gate_active,
        who=who,
        purpose=purpose,
        record="withheld",
    )
    if ctx is None:
        return [UNIT_KEPT] * len(units), None
    return [_unit_verdict(unit, ctx)[1] for unit in units], ctx


def page_text_bounds(
    vault_root: Path,
    paths: Iterable[str],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> dict[str, int | None]:
    """The most of each page's text the caller may be served (`page_text_bound`), by path.

    Each page is decided on the terms `classify_units` decides a unit's page, and, as there, only a refusal is
    receipted: a page is released only when the served packet names it.
    """
    root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    policy, _release_gate_active = gate_state(root, principal=who)
    wanted = sorted(set(paths))
    if policy.blocked or (not policy.empty and not who.resolved):
        return dict.fromkeys(wanted, page_text_bound(LEVEL_NONE))
    if _file_policy_empty(root, policy, principal=who):
        return dict.fromkeys(wanted, page_text_bound(LEVEL_FULL))
    ctx = _PacketRelease(
        vault_root=root, policy=policy, who=who, record="withheld", policy_decides=True,
        tombstoned=set(), withheld=set(), prose_resolved={},
        declared_purpose=_declared_purpose(root, who, purpose), grants_hash=_grants_hash(policy),
    )
    with deciding(wanted):
        for rel_path in wanted:
            ctx.decide(rel_path)
    return {
        rel_path: page_text_bound(None if ctx.decisions[rel_path] is None else ctx.decisions[rel_path].level)
        for rel_path in wanted
    }


def guard_session_profile(vault_root: Path, compiled: Any, caller: Any, *, purpose: str | None = None) -> dict[str, Any]:
    """Release a compiled session profile whole, or answer that it could not be read.

    Every served line and every named page is decided again, on the policy as it is now and not as the compile read it.
    The reply carries counts over all of its lines, so one lost release withholds the whole of it.
    """
    from .. import context_views, domain_profiles

    if compiled.reply["state"] != domain_profiles.SESSION_READY:
        return compiled.reply  # it names nothing of the vault
    root = Path(vault_root)
    with state_paths.outside_resolution_scope(), policy_module.outside_request_policy_snapshot():
        now = context_views.CallerView.current(root, purpose=purpose)
        released = (
            (now.binding, now.domains_admitted, now.projects_admitted)
            == (caller.binding, caller.domains_admitted, caller.projects_admitted)
            and (not compiled.full_source or unrestricted_source_access(root, purpose=now.purpose))
            and all(map(domain_profiles.session_pages(root, now), compiled.paths))
            and all(verdict == UNIT_KEPT for verdict in classify_units(
                root, copy.deepcopy(list(compiled.units)), purpose=now.purpose, whole_pages=True,
            ))
        )
    return compiled.reply if released else domain_profiles.session_reply(domain_profiles.SESSION_UNAVAILABLE)


def guard_working_set(
    vault_root: Path,
    packet: dict[str, Any],
    release: AnnotatedHits,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    intent_resolution: IntentResolution | None = None,
) -> dict[str, Any] | None:
    """Apply release decisions to a working-memory packet (design D7).

    Sits beside `guard_referents` and takes the SAME release object hit
    projection gets, because the packet is assembled from the same pages and
    walks further: a typed neighbourhood, a Records collection's newest item, a
    supersession pointer. Each of those is a way for a permitted page to
    enumerate a withheld one, which is the disclosure the release ceiling exists
    to prevent.

    Three states, the same three every other consumer has: `empty` policy and no
    tombstones -> untouched; `blocked` or an unresolved-but-expected principal ->
    no packet at all; otherwise every named path is decided and every field that
    names a withheld one is dropped.

    `neighbourhood` is removed from every anchor unconditionally. It is private
    resolution state that exists so the compiler can bound its lanes and detect
    ambiguity; publishing it would hand an audience a page list it never asked
    for, and filtering it entry-by-entry would still disclose its SIZE.

    Units are decided by `_unit_verdict`, the rule `classify_units` gives the
    compiler, so a unit the compiler kept is one this guard keeps.
    """
    if release.blocked:
        return None
    vault_root = Path(vault_root)
    guarded = copy.deepcopy(packet)
    who = principal if principal is not None else effective_principal()
    policy, release_gate_active = gate_state(vault_root, principal=who)
    if policy.blocked or (not policy.empty and not who.resolved):
        _record_blocked_outcome(who.audience_id)
        return None

    from .. import working_set

    if "map" not in guarded:
        # A slice is restored only beside the map it was compiled with, so one without a map is never served.
        guarded.pop("turn_slice", None)
        guarded.pop("task_context", None)
    profile_order_requires_full_source = False
    if "map" in guarded:
        from .. import context_views

        caller = context_views.CallerView.current(vault_root, purpose=purpose, principal=principal)
        map_block = context_views.pinned_map_block(vault_root, guarded, caller)
        if map_block is None:
            # No map that this request compiled for this packet: no block field reaches the wire.
            guarded = context_views.unavailable_map_packet(guarded)
            if intent_resolution is not None:
                intent_resolution.invalidate()
        else:
            guarded["map"] = map_block
            map_block["items"] = _guard_view_items(
                vault_root, map_block, caller=caller, policy=policy, release_gate_active=release_gate_active,
                who=who, purpose=purpose,
            )
            # The record holds the compiled display; release filtering only removes fields, text or items, so the cap holds.
            slice_block = None
            if "turn_slice" in guarded:
                # The slice stands beside the map: one with no record is replaced by a stub and leaves the map as it is.
                slice_block = context_views.pinned_slice_block(vault_root, guarded, caller)
                if slice_block is None:
                    slice_block = context_views.unavailable_turn_slice()
                else:
                    slice_block["items"] = _guard_view_items(
                        vault_root, {**slice_block, "ref": context_views.SLICE_REF}, caller=caller, policy=policy,
                        release_gate_active=release_gate_active, who=who, purpose=purpose,
                    )
                guarded["turn_slice"] = slice_block
            if "task_context" in guarded:
                from .. import context_task

                guarded["task_context"] = context_task.guarded(
                    vault_root, caller, guarded["task_context"], limit=guarded["budget"]["limit_chars"],
                )
            if "stance" in guarded:
                from .. import stance

                guarded["stance"] = stance.guard_block(vault_root, caller, guarded["stance"])
            if "skills" in guarded:
                from .. import skills_context

                guarded["skills"] = skills_context.guard_block(vault_root, caller, guarded["skills"])
            if "domain_profiles" in guarded:
                from .. import domain_profiles

                guarded["domain_profiles"], profile_order_requires_full_source = domain_profiles.guard_block(
                    vault_root, caller, guarded["domain_profiles"],
                )
            if "positions" in guarded:
                from .. import positions

                guarded["positions"] = positions.guard_block(vault_root, caller, guarded["positions"])
            if "standing_rules" in guarded:
                from .. import standing_rules

                guarded["standing_rules"] = standing_rules.guard_block(vault_root, caller, guarded["standing_rules"])
            guarded["budget"]["used_chars"] = context_views.packet_chars(
                map_block, slice_block, guarded.get("task_context"), guarded.get("next_action"),
            )

    task_block = guarded.get("task_context") or {}
    # A cited recording's passage is served only to a caller with full source access, as task links are.
    task_connections = any(
        item.get("links") or item.get("links_omitted") or item.get("links_truncated") or item.get("recording_passage")
        for item in (*task_block.get("candidates", ()), *(task_block.get("methods") or {}).get("items", ()))
    )
    if profile_order_requires_full_source or task_connections or working_set.packet_has_graph_quotes(guarded):
        # Direct-first profiles, task links and graph quotes require unrestricted source access. If it narrowed
        # during compilation, refuse the stale packet rather than releasing old material.
        if not _current_unrestricted_source_access(vault_root, purpose=purpose, principal=who):
            return None
    if profile_order_requires_full_source and (invocation := invocation_served()) is not None:
        invocation[_PROFILE_FIT_SOURCE, vault_root] = _ProfileFitRelease(purpose)

    ctx = _packet_release(
        vault_root,
        guarded,
        release,
        policy=policy,
        release_gate_active=release_gate_active,
        who=who,
        purpose=purpose,
        record="all",
    )
    if intent_resolution is not None and intent_resolution.witnesses:
        from ..vault_store import read as store_read

        # The slice checks lexical refusals. The final map guard must still catch later withdrawals.
        witness = {"anchors": intent_resolution.witnesses}
        # Checking a page for the status does not serve the page.
        intent_ctx = _packet_release(
            vault_root, witness, release, policy=policy,
            release_gate_active=release_gate_active, who=who, purpose=purpose,
            record="withheld",
        )
        _paths, _names, interpretations, invalid = _working_set_paths(witness)
        # A saved page stands in the store before its file is written.
        held = store_read.held_lookup(vault_root, frozenset().union(*interpretations.values()))
        if invalid or not all(
            any((vault_root / reading).is_file() if (stored := held(reading)) is None else stored for reading in readings)
            for readings in interpretations.values()
        ) or (intent_ctx is not None and any(
            _guarded_anchor(item, intent_ctx.frozen, intent_ctx.decisions,
                            intent_ctx.invalid_refs) is None
            for item in intent_resolution.witnesses
        )):
            intent_resolution.invalidate()
    if ctx is None:
        return guarded
    decisions, withheld = ctx.decisions, ctx.withheld
    frozen, invalid_refs = ctx.frozen, ctx.invalid_refs
    #: Sections whose removals are reported. `ambiguity` and `missing` are
    #: excluded: the first is a diagnostic about resolution rather than material,
    #: and the second is where the markers themselves live.
    removed: dict[str, int] = {}

    def _note_removal(section: str, before: int, after: int) -> None:
        if after < before:
            removed[section] = before - after

    original_anchors = [
        item for item in guarded.get("anchors") or () if isinstance(item, Mapping)
    ]
    guarded["anchors"] = [
        anchor
        for anchor in (
            _guarded_anchor(item, frozen, decisions, invalid_refs)
            for item in original_anchors
        )
        if anchor is not None
    ]
    _note_removal("anchors", len(original_anchors), len(guarded["anchors"]))

    # Related pages are anchor-shaped and listed for the owner alone, so a
    # restricted reader's packet has none; this guard is the second line, for a
    # packet that reaches one anyway.
    original_related = [
        item for item in guarded.get("related") or () if isinstance(item, Mapping)
    ]
    if original_related:
        guarded["related"] = [
            entry
            for entry in (
                _guarded_anchor(item, frozen, decisions, invalid_refs) for item in original_related
            )
            if entry is not None
        ]
        _note_removal("related", len(original_related), len(guarded["related"]))

    original_recent = [
        item for item in guarded.get("recent_context") or () if isinstance(item, Mapping)
    ]
    guarded["recent_context"] = [
        entry
        for entry in (
            _guarded_recent(item, frozen, invalid_refs) for item in original_recent
        )
        if entry is not None
    ]
    _note_removal("recent_context", len(original_recent), len(guarded["recent_context"]))
    # `used_chars` is the caller's account of what it was charged for, and the
    # compiler budgeted these entries before this guard saw them. What was
    # removed is subtracted — a subtraction, never a recount: every other
    # block's characters are in that number too and are not this guard's to
    # re-derive.
    _charge_back_removed_recent(
        guarded, original_recent, guarded["recent_context"]
    )

    original_units = [
        item for item in guarded.get("units") or () if isinstance(item, Mapping)
    ]
    guarded["units"] = []
    lost_unit_pages: set[str] = set()
    for item in original_units:
        unit, _verdict = _unit_verdict(item, ctx)
        if unit is None:
            lost_unit_pages.add(str((item.get("provenance") or {}).get("path") or ""))
        else:
            guarded["units"].append(unit)
    _note_removal("units", len(original_units), len(guarded["units"]))
    _charge_back_removed(guarded, "units", original_units, guarded["units"])
    # The anchors a carried page's units name (`carried_link`) were listed from
    # the units the compiler served. When a unit goes here, the listing is
    # rebuilt from the units that stay, by the compiler's own rule: dropping
    # only the rows the removed unit named would leave its slots empty, and
    # dropping every row of that page would hide a person a surviving unit
    # names. Either tells the caller the page lost a unit; the rebuilt listing
    # is the one a vault without the removed material produces.
    if lost_unit_pages and any(
        "carried_link" in (anchor.get("evidence") or ()) for anchor in guarded["anchors"]
    ):
        from .. import working_set

        relisted = working_set.relist_carried_links(
            vault_root, guarded["anchors"], guarded["units"], purpose=purpose
        )
        # A relisted row may be one this packet never named, so nothing above
        # decided it. It is decided here for this caller, like every named path,
        # rather than trusted to the compiler's own view of the reader.
        relisted_paths = [str(entry.get("path") or "") for entry in relisted]
        with deciding(path for path in relisted_paths if path and path not in decisions and path not in withheld):
            for rel_path in relisted_paths:
                if not rel_path or rel_path in decisions or rel_path in withheld:
                    continue
                if _floor_withholds(vault_root, rel_path, who):
                    withheld.add(rel_path)
                elif ctx.policy_decides:
                    ctx.decide(rel_path)
        guarded["anchors"] = [
            anchor
            for anchor in guarded["anchors"]
            if "carried_link" not in (anchor.get("evidence") or ())
        ] + [
            anchor
            for anchor in (
                _guarded_anchor(entry, frozen, decisions, invalid_refs)
                for entry in relisted
                if str(entry.get("path") or "") not in withheld
            )
            if anchor is not None
        ]

    # The path guard exempts memory IDs; origin IDs still require a visible page.
    pointer_origins = {
        item["anchor"] for item in guarded.get("pointers") or ()
        if isinstance(item, Mapping) and memory_refs.parse_memory_ref(item.get("anchor"))
    }
    origin_paths = visible_memory_ref_paths(
        vault_root, pointer_origins, principal=who, purpose=purpose,
        _optional=not bool(guarded.get("abstained")),
    )
    hidden_pointer_origins = pointer_origins - (origin_paths or {}).keys()
    for section in ("pointers", "ambiguity", "current_state", "missing"):
        values = guarded.get(section)
        if isinstance(values, list):
            kept = [
                dict(item)
                for item in values
                if not _names_withheld(item, frozen, reference_field=True)
                and not _value_names_an_invalid_reference(item, invalid_refs)
                and not (section == "pointers" and item.get("anchor") in hidden_pointer_origins)
            ]
            if section in ("pointers", "current_state"):
                _note_removal(section, len(values), len(kept))
                _charge_back_removed(guarded, section, values, kept)
            guarded[section] = kept

    if origin_paths is None and not guarded.get("abstained"):
        # This protocol reason reports batch coverage, never pointer membership.
        # Check empty origin batches too so hidden pointers cannot toggle it.
        marker = {"role": "pointers", "reason": "identity_incomplete"}
        missing = guarded.setdefault("missing", [])
        if marker not in missing:
            missing.append(marker)

    # Appended AFTER the `missing` filter runs, never before: `missing[]` entries
    # are compared as reference fields, so a bare word matches a withheld page's
    # filename stem, and a vault holding `anchors.md` would otherwise delete the
    # very marker explaining why its anchors vanished.
    #
    # Fail-closed is right here — a title a withheld page also bears cannot be told
    # apart at this layer — but a silent removal reads exactly like a vault with
    # nothing to say, which is what `lane_truncated` and `budget` already refuse to
    # do. The marker names no path and no name: it says a section lost something,
    # which is what the caller needs to know and the most it may be told.
    #
    # Only for material released above L0. An L0 item is omitted silently
    # (`LEVEL_NONE`): a marker saying a section lost something would tell the
    # caller that something it may not know of exists, which is the answer a
    # vault without that item never gives. The markers name no path, so they
    # are kept whenever any removed material was released at a notice level.
    noticed = any(
        (decision := decisions.get(path)) is not None and decision.level > LEVEL_NONE
        for path in withheld
    )
    if removed and noticed and isinstance(guarded.get("missing"), list):
        guarded["missing"].extend(
            {"role": section, "reason": "withheld"} for section in sorted(removed)
        )
    # A packet whose every anchor was withheld is not a resolved packet with a
    # short answer — it is an abstention. Serving it with `abstained: false` and
    # empty blocks would state that the turn resolved and the vault had nothing,
    # which is a different and false claim. Everything downstream of an anchor
    # goes with it, since a unit's only warrant was the anchor it hung from.
    if packet.get("anchors") and not guarded["anchors"] and not guarded.get("abstained"):
        guarded["abstained"] = True
        # At L0 the turn resolved nothing the caller may know of, which is
        # what `unresolved` says; `withheld` is for material released at a
        # notice level, which the caller may know exists.
        guarded["abstention"] = {
            "reason": activation_result.WITHHELD if noticed else activation_result.UNRESOLVED
        }
        for section in ("units", "pointers", "current_state", "roles"):
            guarded[section] = []
        # `missing` is deliberately NOT cleared: its markers are the only thing
        # left saying the packet is empty because the guard emptied it, rather
        # than because the compiler found nothing. `recent_context` is not
        # cleared either: it hangs from no anchor — it is what the vault has
        # been working on, decided on its own paths above — and it is precisely
        # what a turn with no anchors left still has to say.
        budget = guarded.get("budget")
        if isinstance(budget, Mapping):
            guarded["budget"] = {
                **dict(budget),
                "used_chars": sum(
                    _recent_entry_chars(entry)
                    for entry in guarded.get("recent_context") or ()
                    if isinstance(entry, Mapping)
                ),
            }
    from .. import lifecycle_statuses, working_set_conversation

    if isinstance(guarded, working_set_conversation.InferredPacket):
        guarded["budget"]["used_chars"] = (
            sum(_recent_entry_chars(entry) for entry in guarded.get("recent_context", ()))
            + working_set_conversation.subject_chars(
                guarded, status_basis=lifecycle_statuses.Basis(vault_root)
            )
        )
    return guarded


#: TYPED PAGE FIELDS (correction round 4, T1): `path` and `anchor`, wherever
#: they appear (on the item itself, or under its `provenance`). Every
#: non-empty value here IS a page reference regardless of shape -- decided
#: under every existing reading, and withholding its item if none exists.
#: `_is_page_shaped` plays no part here; that classifier is for `ref` alone,
#: and only on an item that ALSO carries one of these (T2).
_WORKING_SET_STRICT_PATH_FIELDS = ("path", "anchor", "via", "corrects")  # nosemgrep: ep-word-set -- Fixed packet path fields.
#: Packet fields carrying authored PROSE that may name a page in wikilink syntax.
#: Harvested so a page mentioned only inside a sentence still gets a release
#: decision: `release.withheld_paths` carries what hit projection happened to
#: touch, and a unit's text can name a page recall never surfaced.
_WORKING_SET_PROSE_FIELDS = ("text", "statement", "why", "title")
#: List-shaped fields whose entries are vault paths. Reuses `_PATH_LIST_FIELDS`
#: (`superseded_by`/`parent_superseded_by`, hit projection's own path-list
#: fields) and adds an anchor's own neighbourhood fields -- private
#: resolution state `_guarded_anchor` already promises to strip
#: (`neighbourhood`) or that shares its shape (`anchor_neighbourhood`).
#: Correction round 3's BLOCKER: `neighbourhood` is a LIST, not a Mapping, so
#: nothing in `_collect` reached it once the round-2 rewrite scoped candidate
#: collection to named fields -- a withheld page named ONLY there was never
#: decided, so `_guarded_anchor`'s own `_names_withheld(neighbourhood, ...)`
#: check silently never fired and a corroboration claim that leaned on a
#: withheld neighbour survived. (Checked, per the reviewer's request: as of
#: this commit neither key is actually serialized into a real compiled
#: packet's anchor dict -- `ResolvedAnchor.as_dict()`,
#: `working_set_resolve.py:194-201`, emits neither, confirmed against both a
#: hand-seeded vault and the standard fixture vault's real
#: `graph_corroboration` turn. Collected anyway: `_guarded_anchor` already
#: commits to stripping `neighbourhood` regardless, and a silently-ungoverned
#: field reaching a FUTURE anchor shape is exactly the failure mode
#: field-name scoping risks.)
_WORKING_SET_PATH_LIST_FIELDS = (*_PATH_LIST_FIELDS, "neighbourhood", "anchor_neighbourhood")


def _is_safe_relative_path(path: str) -> bool:
    """True when `path` is a genuine vault-relative path.

    Applied to every interpretation `_interpretations_for` can produce, so
    nothing that fails this is ever handed to `_decide_path` — and
    therefore never `stat()`'d. A percent-encoded traversal or absolute
    path reaching here from a scheme'd reference is already neutralised by
    `_unwrap_reference`'s decode step and its own trailing `strip("/")`,
    which turns a leading `/` into a relative segment before this function
    ever sees it — the `PurePosixPath(...).is_absolute()` check below is
    kept as defence in depth against a future change to that stripping, not
    as this function's actual protection against that specific shape. What
    this function alone catches is a Windows-style drive-letter path (a
    single letter, a colon, then a separator) and a `.`/`..` segment.
    """
    if not path or "\0" in path or "://" in path:
        return False
    if len(path) >= 2 and path[0].isalpha() and path[1] == ":":
        return False
    if PurePosixPath(path).is_absolute():
        return False
    return not any(part in {"", ".", ".."} for part in PurePosixPath(path).parts)


def _matches_project_anchor_shape(text: str) -> bool:
    """`project:<key>` — `working_set_index.py`'s project-anchor `anchor_id`
    (`f"project:{key}"`, line ~1108, used verbatim as `ref` with `path=""`).

    A real project key never contains a path separator or ends in a
    markdown suffix, so `project:` followed by something that DOES look
    like a path is a near miss, not this shape, and falls through to
    ordinary candidate handling instead of being exempted.
    """
    prefix = "project:"
    if not text.startswith(prefix):
        return False
    key = text[len(prefix) :]
    return bool(key) and "/" not in key and not _is_markdown_path(key)


def _matches_plan_anchor_shape(text: str) -> bool:
    """`plan:<manifest-path>#<item key>` — `working_set_index.plan_anchor_id`. In practice `anchor_ref()`
    (`working_set_resolve.py`) prefers a plan candidate's always-truthy
    `path` over this id, so it should never actually reach a packet's `ref`
    field — kept as an explicit shape anyway, in case that fallback chain
    ever changes. A real plan anchor id always has a `#` separating the
    manifest path from the key; `plan:` followed by anything else is a
    near miss and falls through to ordinary candidate handling.
    """
    prefix = "plan:"
    if not text.startswith(prefix):
        return False
    remainder = text[len(prefix) :]
    return "#" in remainder and bool(remainder.split("#", 1)[0])


def _matches_explicit_non_page_shape(text: str) -> bool:
    """True for a reference shape the compiler's own lanes and index
    (`working_set.py`, `working_set_index.py`) can legitimately produce
    that is NOT a page reference at all — exhaustively enumerated, never
    guessed at by how the string looks: a memory-id reference, the
    synthetic project-anchor id, the synthetic plan-anchor id, a map or
    topic-profile ref (`exomem://map...`, `exomem://profile/topic/...`). An
    anchor-profile ref is not exempt: it names its anchor, which
    `_working_set_paths` decides instead (`_anchor_profile_subject`). R1's
    default is that every OTHER non-empty path-bearing-field string is a
    candidate that must be decided or withheld — nothing else is exempted.
    """
    fragment_stripped = text.split("#", 1)[0]
    if memory_refs.parse_memory_ref(fragment_stripped) is not None:
        return True
    if _matches_project_anchor_shape(text):
        return True
    from .. import context_views

    target = context_views.parse_view_ref(fragment_stripped)
    return _matches_plan_anchor_shape(text) or (
        target is not None and target.kind != context_views.PROFILE_ANCHOR
    )


def _anchor_profile_subject(text: str) -> str | None:
    """The anchor ref an anchor-profile ref names, or None for any other string."""
    from .. import context_views

    target = context_views.parse_view_ref(text.split("#", 1)[0])
    if target is None or target.kind != context_views.PROFILE_ANCHOR:
        return None
    return target.key


def _is_page_shaped(text: str) -> bool:
    """True when `text` looks like it is meant to name a page AT ALL: a
    markdown suffix after fragment-stripping, an `exomem://vault|source/`
    scheme, a wikilink bracket pair, or a path separator. Correction round
    3's LANDMINE fix: an opaque, hand-authored id (`unit-open`) has none of
    these -- it names no page and is not a "reference" for the item
    invariant `guard_working_set` enforces (see there) to count at all: it
    is neither decided nor invalid, so it can never make an otherwise-fine
    item's OTHER references insufficient, and it never by itself supplies
    the "at least one admitted page reference" half of that invariant
    either. Every real vault path the compiler emits carries a directory
    (`<managed root>/...`), so this only ever excludes a genuinely opaque
    string, never a real page reference.

    Correction round 4, T2: this classifier now gates exactly ONE thing --
    a `ref` on an item that ALSO carries its own `path`/`anchor` (a unit, an
    ordinary anchor), where a non-page-shaped value really is just an
    opaque id and must be ignored. A TYPED page field (`path`/`anchor`
    themselves, a path-list entry, or `ref` on an item with no `path`/
    `anchor` of its own) is never checked against this at all: `secret` and
    `secret.markdown` are not page-shaped either, but in a typed field they
    ARE the page reference, bare or oddly-suffixed or not -- the round-4
    BLOCKER this round closed was exactly `_add` applying this gate to
    every field alike.
    """
    stripped = text.strip()
    if not stripped:
        return False
    if "/" in stripped:
        return True
    if stripped.startswith("[[") and stripped.endswith("]]"):
        return True
    if context_refs.encoded_path(stripped) is not None:
        return True
    return any(_is_markdown_path(reading) for reading in _plain_reference_readings(stripped))


def _interpretations_for(candidate: str) -> frozenset[str]:
    """Every distinct real-path interpretation `candidate` could denote,
    filtered to the ones that are at least a safe in-vault relative path
    (`_is_safe_relative_path`) — nothing unsafe is ever returned, so a
    caller that only ever decides what this returns never `stat()`s a `..`
    segment or an absolute path.

    A scheme'd `exomem://vault/`/`exomem://source/` reference has exactly
    one interpretation: `_unwrap_reference`'s raw-split-then-decode already
    resolves it unambiguously (`context_refs._encode` percent-escapes a
    literal `#`/`|` inside the real filename, so the one UNENCODED `#` in
    the raw text is unambiguously the pipeline's own fragment delimiter).

    A PLAIN string containing `#` or `|` is genuinely ambiguous: nothing in
    an unencoded string says whether it is "a filename containing that
    character" or "a path plus a fragment/alias" — there is no encoding
    here to supply the signal the scheme'd form has. Guessing one reading
    by position (a former version of this function cut at the first `.md`)
    decided a DIFFERENT, wrong file than the one a governed packet's
    content actually came from. This returns every plausible reading
    instead: the literal string itself, and every prefix that ends exactly
    where a `#`/`|` immediately follows a markdown suffix (`_is_markdown_path`,
    case-insensitive — the SAME predicate `_decide_path` uses). The caller
    decides each reading that exists rather than picking one.
    """
    text = candidate.strip()
    if not text:
        return frozenset()
    if text.startswith("[[") and text.endswith("]]"):
        # Wikilink form: unencoded, unambiguously split as written by
        # `_unwrap_reference` — out of THIS function's scope (a wikilink
        # target is a page TITLE, not a filename with a fragment to guess
        # at). See PROGRESS.md for what this does and does not cover.
        unwrapped, _explicit = _unwrap_reference(text)
        if unwrapped and _is_safe_relative_path(unwrapped):
            return frozenset({unwrapped})
        return frozenset()

    encoded = context_refs.encoded_path(text)
    if encoded is not None:
        unwrapped = unquote(encoded.split("#", 1)[0])
        unwrapped = unwrapped.replace("\\", "/").strip().strip("/")
        if unwrapped and _is_safe_relative_path(unwrapped):
            return frozenset({unwrapped})
        return frozenset()

    # A plain path, or an unrecognised scheme kept literal (never decoded):
    # both are handled identically, on the text exactly as written.
    # `_plain_reference_readings` is the SAME reading generation
    # `_canonical_references` uses for the withheld-key comparison, shared
    # rather than restated.
    normalized = text.replace("\\", "/").strip().strip("/")
    if not normalized:
        return frozenset()
    readings = _plain_reference_readings(normalized)
    return frozenset(reading for reading in readings if _is_safe_relative_path(reading))


def _item_has_own_page_field(item: Mapping[str, Any]) -> bool:
    """True when `item` carries a non-empty `path` or `anchor` of its own —
    at the item's own top level (an anchor, a current_state entry), or
    under its `provenance` (a unit) — correction round 4's T1 test for
    whether this item's `ref` is a TYPED page field (T1, no item has one of
    these AND lacks its own path/anchor) or merely a TOLERATED one (T2,
    page-shape-gated, alongside a real `path`/`anchor`).

    An ambiguity entry carries neither field (`working_set_resolve.py::_ambiguity`).
    A pointer's anchor names its origin, so its target ref remains typed
    regardless of this check. A unit's `provenance.path`/`.anchor` are
    unconditional for every real lane (`working_set.py::_provenance`, line
    ~307), so a unit's `ref` is usually merely tolerated -- except the one
    packet shape the test suite carries forward from an earlier round
    (`_ref_only_packet`, `guard_working_set`'s own docstring: "the
    compiler walks further" than hit projection), where a unit is named
    ONLY through its `ref`; this function reports that unit as having no
    page field of its own too, so its `ref` is typed there as well,
    exactly like a pointer's. An ordinary anchor's own `path` is real, so
    its `ref` is tolerated too (and in practice always equals `path`, so
    this changes nothing for one); a project/plan anchor's `path` is empty
    by construction (`path=""`), so THIS function alone would call its
    `ref` typed — but its `ref` is `project:<key>`/`plan:<rel>#<title>`, an
    explicit non-page shape (`_matches_explicit_non_page_shape`) that
    `_add` exempts from candidate-hood before strict/tolerant is even
    consulted, and the item invariant exempts it again at
    `_guarded_anchor`'s own call site (it legitimately has no page of its
    own at all, typed or not).
    """
    for key in _WORKING_SET_STRICT_PATH_FIELDS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return True
    provenance = item.get("provenance")
    if isinstance(provenance, Mapping):
        for key in _WORKING_SET_STRICT_PATH_FIELDS:
            value = provenance.get(key)
            if isinstance(value, str) and value.strip():
                return True
    return False


def _working_set_paths(
    packet: Mapping[str, Any],
) -> tuple[set[str], set[str], dict[str, frozenset[str]], set[str]]:
    """`(vault paths, wikilink names, interpretation sets, unresolvable
    candidates)` the packet names.

    A path field holds a vault-relative reference the release plane can
    decide directly; a wikilink inside authored prose holds a NAME, and a
    name is not a path — the caller resolves names to paths first (via the
    activation index), and only real paths are ever decided.

    R1: the default for a non-empty string in a PATH-BEARING field is never
    to skip it — only an explicit non-page shape does
    (`_matches_explicit_non_page_shape`). Everything else is a candidate:
    `interpretations` maps it to every safety-valid reading
    (`_interpretations_for`, R3) whose union populates `paths` — the flat
    set the decide loop below actually decides — or, when NO reading is
    even safety-valid, it goes straight into `unresolvable` instead
    (nothing here is ever handed to `_decide_path`, so nothing here ever
    reaches the filesystem). The caller (`guard_working_set`) decides every
    reading that exists on disk and withholds the item carrying a
    candidate whose readings are not every-one-admitted.

    "Path-bearing field" is scoped by FIELD NAME, never by string shape: the
    TYPED page fields (`_WORKING_SET_STRICT_PATH_FIELDS` — `path`/`anchor`,
    T1), authored prose's wikilinks (`_WORKING_SET_PROSE_FIELDS`), a known
    reference-LIST field's entries (`_PATH_LIST_FIELDS` — `superseded_by`
    and its like, the same fields hit projection's
    `_strip_withheld_provenance` treats as path lists — also typed, T1), and
    `ref`, which is typed (T1) on an item that carries no `path`/`anchor` of
    its own (a pointer, an ambiguity entry) and merely TOLERATED (T2,
    `_is_page_shaped`-gated) on one that does (a unit, an ordinary anchor) —
    see correction round 4's item invariant below. An ordinary scalar or
    list value under any OTHER key — `kind`, `status`, `role`, `reason`,
    `lifecycle`, `updated`, `as_of`, an `evidence` tag list, `category`,
    `source` — is never a candidate. A blanket catch-all that treated EVERY
    string reachable anywhere in the packet as a candidate turned those
    ordinary tag values into bogus "unresolvable" entries, which then
    wrongly withheld a sibling pointer/anchor/current_state item whose OWN
    field happened to share that exact word
    (`_value_names_an_invalid_reference` compares a whole item's every field
    against `invalid_refs`) — an over-restriction bug, caught by the very
    first end-to-end test run of this rewrite, not a defect a reviewer
    reported.

    Correction round 4's T1/T2 split, after the reviewer found `_is_page_shaped`
    gating EVERY field the same way left a bare or oddly-suffixed value
    (`secret`, `secret.markdown`) simply invisible in a TYPED field: not
    decided, not invalid, so a unit whose real source was named only that
    way was served in full once ANY other admitted reference (its own
    tolerated `ref`) satisfied the item invariant's (b) half, and a
    pointer/current_state/ambiguity entry whose ONLY reference was such a
    value was never checked against the withheld/invalid sets at all.
    `_is_page_shaped` now gates only the one place T2 needs it — a `ref`
    beside a real `path`/`anchor`, where an opaque legacy id
    (`unit-open`) must still be ignored rather than decided.
    """
    paths: set[str] = set()
    names: set[str] = set()
    interpretations: dict[str, frozenset[str]] = {}
    unresolvable: set[str] = set()

    def _add(candidate: str, *, strict: bool) -> None:
        text = candidate.strip()
        # An anchor-profile ref is decided as the anchor it names, under the
        # original string, so a withheld anchor withholds the item that carries it.
        subject = _anchor_profile_subject(text)
        decided = candidate if subject is None else subject
        text = decided.strip()
        if not text or _matches_explicit_non_page_shape(text):
            return
        if not strict and not _is_page_shaped(text):
            # T2: a `ref` beside a real `path`/`anchor` names no page at all
            # when it is not even page-shaped (the LANDMINE fix) -- an
            # opaque, hand-authored id (`unit-open`) is neither decided nor
            # invalid, so it can never make an item's OTHER, genuine page
            # references insufficient. `strict` fields (T1) never take this
            # branch: EVERY non-empty, non-exempt value in one is a
            # candidate, page-shaped or not.
            return
        readings = _interpretations_for(decided)
        if not readings:
            unresolvable.add(candidate)
            return
        interpretations[candidate] = readings
        paths.update(readings)

    def _collect(value: Any, *, ref_strict: bool) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key == "ref" and isinstance(item, str):
                    # T1/T2: typed (strict) when this item carries no
                    # `path`/`anchor` of its own; merely tolerated
                    # (page-shape-gated) when it does. `ref_strict` is
                    # computed once per ITEM, below, from that item's own
                    # (and its `provenance`'s) fields.
                    _add(item, strict=ref_strict)
                elif key in _WORKING_SET_STRICT_PATH_FIELDS and isinstance(item, str):
                    # T1: `path`/`anchor` are typed page fields wherever
                    # they appear -- on the item itself, or (a unit) under
                    # its `provenance` -- never gated by shape.
                    _add(item, strict=True)
                elif key in _WORKING_SET_PROSE_FIELDS and isinstance(item, str):
                    for raw_target in _WIKILINK_ANYWHERE.findall(item):
                        # `_unwrap_reference` is the SAME helper the matcher uses,
                        # deliberately: a display alias (`[[x|label]]`) and a
                        # heading anchor (`[[x#Section]]`) are presentation, not
                        # identity, and two independent unwrappings would drift.
                        # `is_wikilink_target=True` because the regex capture is
                        # already bracket-stripped -- omitting it left `x|label`
                        # unsplit (never resolving to `x`), so a page mentioned
                        # only via an aliased or heading-anchored wikilink was
                        # never decided, and if withheld, never matched either.
                        target, _explicit = _unwrap_reference(
                            str(raw_target), is_wikilink_target=True
                        )
                        if not target:
                            continue
                        if _is_markdown_path(target):
                            _add(target, strict=True)
                        else:
                            names.add(target)
                elif key in _WORKING_SET_PATH_LIST_FIELDS and isinstance(item, list):
                    # A list-shaped reference field -- `superseded_by` and its
                    # like, the SAME fields `_strip_withheld_provenance` treats
                    # as path lists for hit projection, PLUS an anchor's own
                    # `neighbourhood`/`anchor_neighbourhood` (the BLOCKER: a
                    # LIST is not a Mapping, so nothing else in `_collect`
                    # ever reached it). T1: typed like `path`/`anchor`, never
                    # gated by shape -- not a restated `.endswith(".md")`
                    # pre-filter that would miss a bare-stem or scheme'd
                    # reference here.
                    for entry in item:
                        if isinstance(entry, str):
                            _add(entry, strict=True)
                elif isinstance(item, Mapping):
                    # Only a nested MAPPING (`provenance`, ...) can hold
                    # another path/prose/path-list field of its own. An
                    # ordinary scalar or list value under any OTHER key --
                    # `kind`, `status`, `role`, `reason`, `lifecycle`,
                    # `updated`, `as_of`, an `evidence` tag list, `category`,
                    # `source` -- is not a reference and must never become a
                    # path candidate: a sibling item's every field is checked
                    # against `invalid_refs` by EXACT TEXT
                    # (`_value_names_an_invalid_reference`), so a stray
                    # "resources"/"budget"/"hub" value turning into an
                    # unresolvable candidate here wrongly dropped every
                    # unrelated pointer/anchor/current_state entry that
                    # happened to share that word in some field of its own --
                    # an over-restriction a blanket catch-all here
                    # reintroduced; scoping by FIELD NAME instead of by
                    # string shape is what the round-2 baseline's
                    # `.endswith(".md")` filter was accidentally also doing.
                    # `ref_strict` carries over unchanged: `ref` never
                    # appears inside a nested mapping like `provenance` in
                    # any packet shape the compiler emits, but the flag is
                    # this ITEM's own regardless of nesting depth.
                    _collect(item, ref_strict=ref_strict)
        elif isinstance(value, (list, tuple)):
            for item in value:
                _collect(item, ref_strict=ref_strict)

    for view_block in (packet.get("map"), packet.get("turn_slice")):
        if isinstance(view_block, Mapping):
            for item in view_block.get("items") or ():
                if isinstance(item, Mapping):
                    _collect(item, ref_strict=not _item_has_own_page_field(item))

    for section in (
        "recent_context",
        "anchors",
        "related",
        "units",
        "pointers",
        "current_state",
        "ambiguity",
        "missing",
    ):
        for item in packet.get(section) or ():
            if isinstance(item, Mapping):
                # A pointer's anchor identifies its origin, not its target page.
                _collect(item, ref_strict=section == "pointers" or not _item_has_own_page_field(item))
    return paths, names, interpretations, unresolvable


def _value_names_an_invalid_reference(value: Any, invalid_refs: frozenset[str]) -> bool:
    """True when `value` (a field, a list of them, or a whole item) contains
    one of `_working_set_paths`'s `invalid` candidates, by EXACT text match.

    `_names_withheld` cannot stand in for this: it compares CANONICAL keys,
    and `_canonical_reference` returns `None` for a candidate that unwraps to
    an empty string (`exomem://vault/` alone, with nothing after it) — which
    can never equal any canonical key, including its own. `invalid_refs`
    holds the exact candidate text `_working_set_paths` classified, so
    matching it exactly, the same way it was found, is the reliable
    comparison, not a re-derived key that a degenerate candidate cannot
    produce.
    """
    if not invalid_refs:
        return False
    if isinstance(value, str):
        return value in invalid_refs
    if isinstance(value, Mapping):
        return any(_value_names_an_invalid_reference(v, invalid_refs) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_value_names_an_invalid_reference(v, invalid_refs) for v in value)
    return False


class WorkingSetResolutionUnavailable(RuntimeError):
    """The prose-name resolver could not answer.

    Deliberately NOT an empty result. "This name matches no page" and "I could
    not look up this name" are different facts, and a guard that returns the
    first when it means the second removes its own filter at the moment that is
    least safe. The caller abstains on this; it never serves.
    """


def _resolved_prose_names(vault_root: Path, names: set[str]) -> dict[str, tuple[str, ...]]:
    """Resolve wikilink names to every vault path bearing them, via the index.

    The index already performs exactly this resolution at build time to turn a
    page's wikilinks into typed edges (`working_set_index._resolve_links`), over a
    name map covering every walked knowledge-base page — the vault's page set, not
    only its anchors. Persisting that map means the guard answers a stem with one
    indexed lookup: no corpus walk, no per-stem filesystem work, and no dependency
    on a warm semantic snapshot it could not guarantee.

    Returns the mapping, not a flattened path set, because the NAMES matter after
    the decision: a page withheld by its path is matched in prose through
    `_withheld_keys`, which derives comparison keys from filenames only — so
    `[[Kill switch for risky releases]]` found no match and was served. The names
    that resolved to a withheld path are added as extra match keys for this
    guard's own comparisons.

    Every resolved path is keyed under BOTH the spelling the prose contained and
    its normalised form. The resolver normalises NFKC + casefold; the matcher
    casefolds only. Keying on the normalised form alone therefore missed a title
    carrying a non-breaking space or a full-width letter — resolved, decided,
    withheld, and still matched nothing. The match has to be available on the text
    that is actually written, not only on a canonical form of it.

    An unknown name is absent from the result and decides nothing. A resolver that
    cannot run raises: the packet reaching this guard was COMPILED from that index,
    so an index that is now unavailable is a contradiction about the release plane,
    not a vault with nothing in it.
    """
    if not names:
        return {}
    from .. import working_set_index

    index = working_set_index.WorkingSetIndex(vault_root)
    if not index.available():
        raise WorkingSetResolutionUnavailable(
            "the activation index is unavailable while guarding a packet built from it"
        )
    try:
        resolved = index.resolve_names(names)
    except working_set_index.WorkingSetIndexUnavailable as error:
        raise WorkingSetResolutionUnavailable(str(error)) from error
    except sqlite3.Error as error:
        raise WorkingSetResolutionUnavailable(
            "the activation index could not resolve prose references"
        ) from error
    out: dict[str, tuple[str, ...]] = {}
    for raw in names:
        key = working_set_index.normalize(raw)
        paths = resolved.get(key)
        if not paths:
            continue
        out[raw] = paths
        out[key] = paths
    return out


def _is_admitted_typed_reference(value: str, invalid_refs: frozenset[str]) -> bool:
    """True when `value` is a TYPED page field's value that was decided and
    ADMITTED -- the item invariant's (b) half: "at least one page
    reference it carries was decided and admitted" (correction round 3's
    LANDMINE fix, replacing the per-field shape reasoning R1-R3 were
    reaching for; correction round 4's T1/T3 restricts (b) to TYPED page
    fields only -- `path`/`anchor`, or a `ref` acting as one on an item
    with no `path`/`anchor` of its own -- since a merely TOLERATED `ref`
    beside a real `path`/`anchor` (T2) never satisfies (b) at all, even
    when it happens to be page-shaped and admitted: T3 is explicit that
    (b) is never satisfied by `ref` ALONE on an item that already has a
    typed field).

    No `_is_page_shaped` gate here (round 4's fix): `_working_set_paths`
    decided this value WITHOUT one, since it came from a typed field
    (`strict=True`) -- `secret`/`secret.markdown` are exactly as candidate
    as `<managed root>/Notes/real-page.md` there. Re-applying the gate here
    would incorrectly call a genuinely decided-and-admitted bare-word
    candidate "not admitted" merely for not looking like a path.

    An explicit non-page shape (memory-id ref, `project:<key>`,
    `plan:...`) is excluded FIRST, unconditionally: it was never a
    candidate at all (`_matches_explicit_non_page_shape`,
    `_working_set_paths`'s `_add`), so it must never satisfy (b) on its
    own even though its own raw text can look path-shaped by coincidence
    (a memory ref's `exomem://memory/<uuid>` scheme contains a `/`). Such a
    reference names no page, so it is neither for (b) nor against it; the
    item it belongs to must be carried by another field instead (a unit by
    its `path`/`anchor`, which the compiler guarantees --
    `working_set.py::_provenance` -- or an anchor whose `ref` IS the
    explicit non-page shape is exempted from (b) altogether at its own
    call site, since a project/plan anchor legitimately has no page of
    its own).

    A candidate that is NOT in `invalid_refs` was, by construction,
    decided (`_working_set_paths` tracks every typed-field string) and
    every existing reading it produced was admitted (R3) -- genuinely
    "decided and admitted," not merely "never checked."
    """
    if not value or _matches_explicit_non_page_shape(value):
        return False
    return value not in invalid_refs


def _guarded_anchor(
    anchor: Mapping[str, Any],
    withheld: frozenset[str],
    decisions: Mapping[str, Decision | None],
    invalid_refs: frozenset[str] = frozenset(),
    *,
    check_title: bool = True,
) -> dict[str, Any] | None:
    if (
        _names_withheld(anchor.get("path"), withheld)
        or _names_withheld(anchor.get("ref"), withheld, reference_field=True)
        # `title` is authored prose: a hub called "Open hub (supersedes
        # [[kill-switch-for-risky-releases]])" names the withheld page as plainly
        # as a path field would. A derived-view title is the catalogue's own,
        # served without links (`check_title=False`, `guard_view_response`).
        or (check_title and _names_withheld(anchor.get("title"), withheld, reference_field=True))
        # An un-unwrappable candidate never joins `withheld` -- see
        # `guard_working_set` -- so it is checked by exact match here instead.
        or anchor.get("path") in invalid_refs
        or anchor.get("ref") in invalid_refs
        # An anchor listed through a carried page (`via`) was reached only
        # through that page: it goes wherever the page goes.
        or _names_withheld(anchor.get("via"), withheld)
        or anchor.get("via") in invalid_refs
    ):
        return None
    anchor_ref = str(anchor.get("ref") or "")
    anchor_path = str(anchor.get("path") or "")
    if not _matches_explicit_non_page_shape(anchor_ref):
        # Item invariant (b), correction round 4's T1/T3: satisfied ONLY by
        # this anchor's own TYPED page field -- `path` when it carries one
        # (an ordinary anchor), or `ref` itself when it does not (a
        # project/plan anchor's exemption is the branch above; a
        # hypothetical future anchor kind with no `path` falls here
        # instead, matching `_working_set_paths`'s own `ref_strict`
        # computation for it exactly). `ref` is NEVER checked when `path`
        # is real (T3): an ordinary anchor's `ref` always equals its
        # `path` in practice, so this changes nothing for one.
        typed_value = anchor_path or anchor_ref
        if not _is_admitted_typed_reference(typed_value, invalid_refs):
            return None
    out = dict(anchor)
    # Private resolution state: never published, at any release level.
    neighbourhood = out.pop("neighbourhood", None)
    # `anchor_neighbourhood` is the same private resolution shape (the
    # ambiguity-disjointness neighbourhood, `working_set_resolve.py`), popped
    # defensively for symmetry even though nothing currently serializes it
    # into a packet either.
    out.pop("anchor_neighbourhood", None)
    if neighbourhood is not None and (
        _names_withheld(neighbourhood, withheld, reference_field=True)
        # An un-unwrappable neighbour never joins `withheld` -- checked by
        # exact match here instead, the same asymmetry every other
        # invalid-reference check in this module already has.
        or _value_names_an_invalid_reference(neighbourhood, invalid_refs)
    ):
        # Corroboration that leaned on a withheld or invalid neighbour is not
        # evidence this audience may be shown to have.
        out["evidence"] = [
            kind for kind in out.get("evidence") or () if kind != "graph_corroboration"
        ]
    decision = decisions.get(str(out.get("path") or ""))
    if decision is not None and decision.release_strip:
        protected = {key: out[key] for key in ("ref", "path", "title", "kind") if key in out}
        detail = {key: value for key, value in out.items() if key not in protected}
        stripped = bridges.strip_provenance(detail, decision.release_strip)
        out = dict(protected)
        if isinstance(stripped, Mapping):
            out.update(stripped)
    return out


def _guarded_view_item(item: Mapping[str, Any], ctx: _PacketRelease) -> dict[str, Any] | None:
    """One derived-view item as the caller may be served it, or `None`.

    An item is anchor-shaped, so its typed page fields pass the anchor rules. Its title and
    description are the catalogue's own, served without links (`guard_view_response`), so no
    rule reads them: a rule that did could drop an item only when the page it names exists. A
    `state` is an optional addition, decided by the page it was read from: when that page is
    withheld or invalid, the state is removed and the item stays. Its statement is served
    without links (`context_views._served_state`), so no rule resolves the pages it mentions.
    """
    from .. import context_views

    kept = _guarded_anchor(item, ctx.frozen, ctx.decisions, ctx.invalid_refs, check_title=False)
    if kept is None:
        return None
    if any(
        _names_withheld(kept.get(field), ctx.frozen, reference_field=True)
        for field in _WORKING_SET_PROSE_FIELDS
        if field not in context_views.DISPLAY_FIELDS
    ):
        return None
    state = kept.get("state")
    if isinstance(state, Mapping) and (
        _names_withheld(state.get("path"), ctx.frozen)
        or _value_names_an_invalid_reference(state.get("path"), ctx.invalid_refs)
    ):
        kept.pop("state", None)  # a withheld state reads like no state: the item omits the key either way
    return kept


def _guard_view_items(
    vault_root: Path, response: Mapping[str, Any], *, caller: Any, policy: Policy,
    release_gate_active: bool, who: RequestPrincipal, purpose: str | None,
) -> list[dict[str, Any]]:
    """Restore the compiled items, then apply the current release decisions for every view consumer."""
    from .. import context_views

    items = context_views.pinned_items(vault_root, response, caller)
    # An anchor's pinned profile ref encodes its own ref; the anchor's release decision covers both.
    ctx = _packet_release(
        vault_root, {"anchors": items}, AnnotatedHits(hits=[]), policy=policy,
        release_gate_active=release_gate_active, who=who, purpose=purpose, record="all",
    )
    if ctx is None:
        return items
    return [kept for kept in (_guarded_view_item(item, ctx) for item in items) if kept is not None]


def guard_view_response(
    vault_root: Path,
    response: Mapping[str, Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> Mapping[str, Any]:
    """Apply release decisions to a derived-view response (`context_views.read_view`).

    The view is computed over the caller's own view, so this is the second line. No item is taken
    from the response: the items are the ones this request's compile served this caller for the
    response's ref, generation and page (`context_views.pinned_items`), and a response that no
    compile in this request served gets none. So every pass serves the text the generation was
    computed from. Then every path the items name is decided under the authorization that stands
    now, and an item that names a withheld or invalid one is dropped. The same three states as every other consumer: no
    governance and nothing withheld -> no decision; `blocked` or an unresolved-but-expected
    principal -> no items and no continuation; otherwise each item is decided. `purpose` is the
    one the request declared.
    """
    items = response.get("items")
    if not isinstance(items, list):
        return response
    from .. import context_views

    vault_root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    policy, release_gate_active = gate_state(vault_root, principal=who)
    target = context_views.parse_view_ref(str(response.get("ref") or ""))
    brief = target is not None and target.kind == context_views.VIEW_BRIEF
    if policy.blocked or (not policy.empty and not who.resolved):
        _record_blocked_outcome(who.audience_id)
        if brief:
            from .. import topic_brief

            return topic_brief.unavailable(response)
        return {**response, "items": [], "continuation": None}
    guarded = copy.deepcopy(dict(response))
    # The caller's view the compile built: the same principal argument, so the same binding.
    caller = context_views.CallerView.current(vault_root, purpose=purpose, principal=principal)
    if brief:
        from .. import topic_brief

        return topic_brief.guard_response(vault_root, caller, guarded)
    if target is not None and target.profile:
        guarded["items"] = context_views.pinned_items(vault_root, guarded, caller)
        packet = {
            section: [item for item in guarded["items"] if item.get("kind") == section]
            for section in context_views.PROFILE_SECTIONS
        }
        packet["missing"] = context_views.pinned_missing(vault_root, guarded, caller)
        kept = guard_working_set(vault_root, packet, AnnotatedHits(hits=[]), principal=who, purpose=purpose)
        guarded["items"] = [
            item for section in context_views.PROFILE_SECTIONS for item in (kept or {}).get(section, ())
        ]
        if "missing" in guarded or (kept or {}).get("missing"):
            guarded["missing"] = context_views.profile_markers(vault_root, (kept or {}).get("missing", ()))
        if kept is None:
            guarded["continuation"] = None
        return guarded
    guarded["items"] = _guard_view_items(
        vault_root, guarded, caller=caller, policy=policy, release_gate_active=release_gate_active,
        who=who, purpose=purpose,
    )
    return guarded


def _recent_entry_chars(entry: Mapping[str, Any]) -> int:
    """What one recent entry cost the packet's budget.

    The same arithmetic `working_set._budgeted_recent` charged for it — title
    plus statement — spelled once so the guard's refund cannot drift from the
    compiler's charge.
    """
    return len(str(entry.get("title") or "")) + len(str(entry.get("statement") or ""))


def _charge_back_removed_recent(
    guarded: dict[str, Any],
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
) -> None:
    """Subtract the removed recent entries' characters from `used_chars`."""
    removed = sum(map(_recent_entry_chars, before)) - sum(map(_recent_entry_chars, after))
    if removed <= 0:
        return
    budget = guarded.get("budget")
    if isinstance(budget, Mapping):
        used = budget.get("used_chars")
        if isinstance(used, int):
            guarded["budget"] = {**dict(budget), "used_chars": max(0, used - removed)}


def _charge_back_removed(
    guarded: dict[str, Any],
    section: str,
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
) -> None:
    """Subtract what the removed `section` entries were charged from `used_chars`.

    The compiler charged each served unit, pointer and state entry against the
    budget (`working_set.served_chars`), so leaving the charge in place after
    removing one would tell the caller how long the withheld entry was. A
    conversation-inferred packet recounts its whole budget at the end instead.
    """
    from .. import working_set

    removed = sum(working_set.served_chars(section, entry) for entry in before) - sum(
        working_set.served_chars(section, entry) for entry in after
    )
    if removed <= 0:
        return
    budget = guarded.get("budget")
    if isinstance(budget, Mapping):
        used = budget.get("used_chars")
        if isinstance(used, int):
            guarded["budget"] = {**dict(budget), "used_chars": max(0, used - removed)}


def _guarded_recent(
    entry: Mapping[str, Any],
    withheld: frozenset[str],
    invalid_refs: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """One `recent_context` entry, decided exactly like a unit.

    The block leads the packet and is served on turns that resolved nothing, so
    it is the one place where "what has this vault been working on" could
    become an existence oracle for a page the audience may not have. It gets
    the same three checks a unit gets, for the same reasons:

    * its typed page fields (`path`, and `ref` when it stands in for one) must
      not name a withheld page, and must not be an un-unwrappable candidate
      (which never joins `withheld` and so is matched by exact text);
    * its authored prose (`title`, `statement`, `why`) must not name one
      either — an entry reading "status: superseded by [[…]]" names the page as
      plainly as a path field would, and a statement cannot be edited
      surgically without the server authoring a claim;
    * and the item invariant (b): at least one TYPED page reference it carries
      was decided and ADMITTED. A compiled entry always has a real `path`
      (`working_set._recent_context`), so `path` is the typed field and `ref`
      is merely tolerated beside it.
    """
    path = str(entry.get("path") or "")
    ref = str(entry.get("ref") or "")
    if path in invalid_refs or ref in invalid_refs:
        return None
    if _names_withheld(path, withheld) or _names_withheld(ref, withheld, reference_field=True):
        return None
    if any(
        _names_withheld(entry.get(field), withheld, reference_field=True)
        for field in _WORKING_SET_PROSE_FIELDS
    ):
        return None
    if _value_names_an_invalid_reference(entry, invalid_refs):
        return None
    if not _is_admitted_typed_reference(path or ref, invalid_refs):
        return None
    return dict(entry)


def _guarded_unit(
    unit: Mapping[str, Any],
    withheld: frozenset[str],
    decisions: Mapping[str, Decision | None],
    invalid_refs: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    provenance = unit.get("provenance")
    path = str(provenance.get("path") or "") if isinstance(provenance, Mapping) else ""
    anchor = str(provenance.get("anchor") or "") if isinstance(provenance, Mapping) else ""
    # An un-unwrappable candidate never joins `withheld` -- see
    # `guard_working_set` -- so it is checked by exact match here instead.
    if unit.get("ref") in invalid_refs:
        return None
    if _names_withheld(unit.get("ref"), withheld, reference_field=True):
        return None
    if path and (path in invalid_refs or _names_withheld(path, withheld)):
        return None
    # The unit's own PROSE. A wikilink inside authored text is an unambiguous
    # reference wherever it appears, so a permitted unit that quotes a withheld
    # page's link names it just as plainly as a provenance field would — and
    # truncating the sentence around it would leave a claim nobody can audit.
    #
    # `reference_field=True` because a wikilink TARGET is a bare stem by
    # construction (`[[kill-switch-for-risky-releases]]`), and the stem
    # comparison is what recognises it. On a prose string the bare-word branch
    # can only fire when the whole text IS the stem, which is itself a reference.
    #
    # The asymmetry below is deliberate. A withheld target in
    # `provenance.superseded_by` STRIPS that field and keeps the unit, because a
    # provenance field is a list of references and removing one entry leaves the
    # rest meaning what it meant. The same target in a prose field drops the
    # WHOLE unit, because prose cannot be edited surgically: cutting the link
    # out of a sentence leaves a claim whose warrant nobody can check, and
    # rewriting the sentence would be the server authoring text.
    #
    # Correction round 4's follow-up: checked over EVERY prose field
    # `_working_set_paths`'s own collector scans (`_WORKING_SET_PROSE_FIELDS`
    # — `text`, `statement`, `why`, `title`), not just `text` alone. A unit
    # carries only `text` today, so this changes nothing a real packet emits
    # yet — but hardcoding one field name here, while the collector that
    # DECIDES a wikilink's target is driven by the shared list, is the same
    # kind of drift the BLOCKER already punished once: the field that
    # withholds an item silently falling behind the field that decided what
    # it names.
    if any(
        _names_withheld(unit.get(field), withheld, reference_field=True)
        for field in _WORKING_SET_PROSE_FIELDS
    ):
        return None
    # A unit whose ANCHOR is withheld is dropped rather than kept with the anchor
    # filtered out of its provenance: an unattributable claim in working memory is
    # worse than a missing one, and the audience cannot see the anchor anyway.
    if anchor and (anchor in invalid_refs or _names_withheld(anchor, withheld, reference_field=True)):
        return None
    # Item invariant (b): at least one page reference this unit carries
    # must have been decided and admitted (correction round 3's LANDMINE
    # fix). Correction round 4's T3: satisfied ONLY by a TYPED page field,
    # never by `ref` ALONE on an item that already has one -- `path`/
    # `anchor` are almost always real for a unit
    # (`working_set.py::_provenance`, `{"path": item.path, ..., "anchor":
    # item.anchor}`, unconditional for every real lane), so `ref` is
    # merely TOLERATED there (T2) and never checked for (b) once either
    # one is present. A unit named ONLY through its own `ref` -- no
    # `path`/`anchor` at all, the shape a packet carries when the compiler
    # walks past hit projection (`_ref_only_packet` in the test suite) --
    # has no typed field to fall back to but its own `ref`, and
    # `_working_set_paths` decided it strictly for exactly this reason
    # (`_item_has_own_page_field` returns False, so `ref_strict=True`);
    # checking it here too keeps that shape servable.
    unit_ref = str(unit.get("ref") or "")
    if path or anchor:
        satisfied_b = _is_admitted_typed_reference(
            path, invalid_refs
        ) or _is_admitted_typed_reference(anchor, invalid_refs)
    else:
        satisfied_b = _is_admitted_typed_reference(unit_ref, invalid_refs)
    if not satisfied_b:
        return None
    out = dict(unit)
    if isinstance(provenance, Mapping):
        # `superseded_by` (and any other list-shaped provenance field) gets
        # the SAME treatment an invalid top-level ref gets, at list-entry
        # granularity: an un-unwrappable target strips that key exactly as a
        # withheld one does (`_value_names_an_invalid_reference` walks it the
        # same way `_names_withheld` already does), never `_decide_path`'d.
        # This stripping (and the `path`/`anchor` checks above it) trusts
        # `path`/`anchor` to already name the unit's OWN source page rather
        # than re-deriving it from `superseded_by` or any other provenance
        # field: the compiler guarantees that pairing itself, in
        # `working_set.py::_provenance` (`{"path": item.path, ...,
        # "anchor": item.anchor}`, merged with the lane's own provenance
        # dict), for every lane this guard's field walk understands.
        out["provenance"] = {
            key: value
            for key, value in provenance.items()
            # Sanitized holder prose is not a typed reference, even when it equals a filename.
            if key in HOLDER_PROVENANCE_FIELDS or (
                not _names_withheld(value, withheld, reference_field=True)
                and not _value_names_an_invalid_reference(value, invalid_refs)
            )
        }
    decision = decisions.get(path)
    if decision is not None and decision.release_strip:
        # The approval releases the page's claims, never the sources they came from. Prose that the strip would
        # change names such a source and cannot be edited (see above), so the whole unit goes. A shortened text may hold
        # half a name, which the strip cannot see, so `uncut` carries the text it was cut from. A unit's ref ends in
        # its authored anchor, which may be a name too.
        prose = {field: unit[field] for field in _WORKING_SET_PROSE_FIELDS if field in unit}
        prose["anchor"] = str(unit.get("ref") or "").partition("#")[2]
        prose["uncut"] = unit.get("uncut") or ""
        if bridges.strip_provenance(prose, decision.release_strip) != prose:
            return None
        stripped = bridges.strip_provenance(out.get("provenance") or {}, decision.release_strip)
        if isinstance(stripped, Mapping):
            out["provenance"] = dict(stripped)
    return out


# ---------------------------------------------------------------------------
# Direct reads (get / read_memory) — D3 applied to a whole page
# ---------------------------------------------------------------------------

#: Page fields whose values may name other vault items. Scanned so a permitted
#: page cannot act as an existence oracle for a withheld one.
_PAGE_PROVENANCE_FIELDS = ("links", "history", "relations", "sources", "neighborhood")
#: Provenance runs in BOTH directions. `sources` records what a compiled item
#: cited; `ingested_into` records every compiled item that cited a source —
#: `note.py` appends the new note's wikilink to each cited source on every
#: compile. A source released to an audience that cannot see those notes
#: therefore enumerated them, which is the forward leak running backwards.
_FRONTMATTER_PROVENANCE_FIELDS = (
    "superseded_by",
    "supersedes",
    "duplicate_of",
    "sources",
    "source",
    "evidence",
    "parent_media",
    "ingested_into",
)


def _frontmatter_reference_fields() -> tuple[str, ...]:
    """The frontmatter fields whose values name other pages: the fixed provenance fields, and every field
    that the shipped `page-fields` pack says carries page links. The shipped pack alone decides, so a vault
    overlay that retires such a field never makes a link to a withheld page readable."""
    from .. import page_fields

    linked = page_fields.fields_carrying(None, page_fields.CARRIES_PAGE_LINK)
    return _FRONTMATTER_PROVENANCE_FIELDS + tuple(name for name in linked if name not in _FRONTMATTER_PROVENANCE_FIELDS)


def _iter_path_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        if value.endswith(".md"):
            yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _iter_path_strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _iter_path_strings(item)


#: Characters of page text an excerpt-level (L5) read returns; `read_page` cuts a longer body to them.
PAGE_EXCERPT_MAX = 600


def page_text_bound(level: int | None) -> int | None:
    """The most of a page's text a reader at `level` is served: all of it (`None`) at full release, an excerpt of
    `PAGE_EXCERPT_MAX` characters at the excerpt level, and none below it or when the level is undecided."""
    if level == LEVEL_FULL:
        return None
    return PAGE_EXCERPT_MAX if level == LEVEL_EXCERPT else 0


def what_a_level_opens(level: int) -> str:
    """What a reader at `level` gets of a page, said for the person who decides on it."""
    bound = page_text_bound(level)
    if bound is None:
        return "whole pages"
    if bound:
        return f"titles and excerpts of up to {bound} characters a page"
    closed = "no title and no text of a page"
    if level == LEVEL_NONE:
        return closed
    summary = ", or a summary that the owner approved" if level > LEVEL_ABSTRACT else ""
    return f"{closed}, at most a notice with the scope's name and what its owner wrote for it{summary}"


def _excerpt_of(body: str, limit: int = PAGE_EXCERPT_MAX) -> str:
    """The L5 rendering of a body: a bounded, whole-word excerpt."""
    text = " ".join(body.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def _attach_raw_content(
    page: Mapping[str, Any], snapshot_content: str | bytes | None
) -> dict[str, Any]:
    """Attach exact raw text only when the terminal parser finds no secret."""
    if snapshot_content is None:
        raise ValueError("SECRET_BLOCKED: raw content is unavailable")
    try:
        raw_text = (
            snapshot_content
            if isinstance(snapshot_content, str)
            else bytes(snapshot_content).decode("utf-8")
        )
    except UnicodeDecodeError as error:
        raise ValueError("SECRET_BLOCKED: raw content is unavailable") from error
    if kept_secrets.marked_text(str(page.get("path") or ""), raw_text):
        raise ValueError(
            "SECRET_BLOCKED: this page keeps a text that the person asked to keep whole; read it without include_raw"
        )
    _cleaned, blocked = scrubber.scrub_text(raw_text)
    if blocked:
        _record_credential_block()
        read_door.left_to_record(read_door.WITHHELD, path=page.get("path"))
        raise ValueError("SECRET_BLOCKED: raw content contains protected material")
    out = dict(page)
    out["content"] = raw_text
    return out


def projects_origin(vault_root: Path, policy: Policy, principal: RequestPrincipal) -> bool:
    """Whether a read withholds origin carriers from `principal`.

    With no configured audience nothing is projected, and nothing is ever
    withheld from the owner, so the owner reads every page as written.
    """
    return not _file_policy_empty(vault_root, policy, principal=principal) and not (
        principal.resolved and principal.audience_id == OWNER_AUDIENCE
    )


def prose_for_caller(
    vault_root: Path,
    text: str,
    *,
    owner_path: str,
    principal: RequestPrincipal | None = None,
) -> str:
    """Page prose for the current caller; an origin carrier is never prose.

    The one helper every door that serves page prose to one caller uses. The
    owner, and every caller of a vault with no configured audience, keeps the
    code exemption, so a fenced carrier example stays literal. Every other
    caller gets `provenance.withheld_prose`: each reserved opener is withheld
    wherever it sits, code and escapes included. Prose every audience shares is
    computed once, before any caller is known, and uses `withheld_prose`
    directly (search fields, units, packs, graph fields).
    """
    from .. import provenance

    if projects_origin_for_caller(vault_root, principal):
        return provenance.withheld_prose(text, owner_path=owner_path)
    return provenance.origin_prose(text, owner_path=owner_path)


def carrier_spans_for_caller(
    vault_root: Path,
    text: str,
    *,
    owner_path: str,
    principal: RequestPrincipal | None = None,
) -> tuple[tuple[int, int], ...]:
    """The carrier spans this caller is never shown: `prose_for_caller`'s rule as spans.

    For units, which keep their offsets: a projected reader loses every reserved
    span (`provenance.withheld_spans`), and the owner loses only the page's own
    carrier, so a carrier example in a unit's code stays literal for them.
    """
    from .. import provenance

    if projects_origin_for_caller(vault_root, principal):
        return provenance.withheld_spans(text, owner_path=owner_path)
    return provenance.parse_owned_origin(text, owner_path=owner_path).spans


def projects_origin_for_caller(
    vault_root: Path, principal: RequestPrincipal | None = None
) -> bool:
    """Whether this caller reads origin projected (`projects_origin`). A cache
    of anything `prose_for_caller` or `carrier_spans_for_caller` shaped keys on it."""
    who = principal if principal is not None else effective_principal()
    if raw_protection.is_owner(who):
        # Nothing is withheld from the owner (`projects_origin`), so skip the policy read.
        return False
    return projects_origin(vault_root, policy_module.load(vault_root), who)


def _project_page_origin(
    vault_root: Path,
    page: dict[str, Any],
    *,
    policy: Policy,
    principal: RequestPrincipal,
    purpose: str | None,
    snapshot_content: str | bytes | None,
) -> tuple[dict[str, Any], bool]:
    if not projects_origin(vault_root, policy, principal):
        return page, False
    text = snapshot_content if snapshot_content is not None else page.get("body")
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            return page, False  # Existing raw-content and snapshot owners refuse these bytes.
    if not isinstance(text, str) or "<!--" not in text or "exomem-origin" not in text.lower():
        return page, False
    from .. import origin_bindings, source_closure

    if source_closure._eligible_path(str(page.get("path") or "")):  # noqa: SLF001
        return page, False  # Captured evidence is not managed attribution.
    with request_scope(principal.with_purpose(_declared_purpose(vault_root, principal, purpose))):
        projected = origin_bindings.project_origin_text(vault_root, text)
    if projected == text:
        return page, False
    out = dict(page)
    if snapshot_content is not None:
        frontmatter, body, _ = vault.parse_frontmatter(projected)
        if "frontmatter" in out:
            out["frontmatter"] = frontmatter
        if "body" in out:
            out["body"] = body
    elif "body" in out:
        out["body"] = projected
    out.pop("content", None)  # A redacted projection is never an exact raw read.
    return out, True


def _decide_markdown_snapshot(
    vault_root: Path, rel_path: str, raw: bytes, parsed: Any, *,
    policy: Policy, principal: RequestPrincipal, purpose: str | None, content_hash: str,
) -> Decision | None:
    """Decide exact held Markdown without assuming that it is the current file."""
    if not container_parent_allows(vault_root, rel_path, policy=policy, principal=principal,
                                   purpose=purpose, content=raw):
        return Decision(DISCLOSURE_MIN)
    decision = projection_decision(
        vault_root, rel_path, policy=policy, audience=principal.audience_id,
        purpose=purpose, authorization_context=principal.verified_authorization_session,
        content=raw,
    )
    if decision is None:
        scope_ids = deciding_scopes(vault_root, principal, policy, lambda unproven: membership_module.evaluate_snapshot(
            parsed, policy, content_hash=content_hash, unproven=unproven,
        ))
        if scope_ids is None:
            _record_blocked_outcome(principal.audience_id)
            return None
        active_grants, _session_identity = _active_grants_for_snapshot(
            vault_root,
            policy=policy,
            audience=principal.audience_id,
            purpose=purpose,
            rel_path=rel_path,
            content_hash=content_hash,
            scope_ids=scope_ids,
            authorization_context=principal.verified_authorization_session,
        )
        decision = decide(
            scope_ids,
            audience=principal.audience_id,
            purpose=purpose,
            policy=policy,
            active_grants=active_grants,
        )
    return decision


@canonical_read(projection=True, unavailable=lambda: DISCLOSURE_MIN)
def _release_level_for_markdown_snapshot(
    vault_root: Path, rel_path: str, raw: bytes, *,
    principal: RequestPrincipal, purpose: str | None, policy: Policy,
) -> int:
    """Authorize a retained Markdown image under the current release policy."""
    if lifecycle.is_tombstoned(vault_root, rel_path):
        return DISCLOSURE_MIN
    if not content_permits(vault_root, rel_path, principal, snapshot=raw):
        return DISCLOSURE_MIN
    if not captured_page_permits(vault_root, rel_path, principal, purpose=purpose):
        return DISCLOSURE_MIN
    if _file_policy_empty(vault_root, policy, rel_path=rel_path):
        return DISCLOSURE_MAX
    if policy.blocked or not principal.resolved:
        return DISCLOSURE_MIN
    parsed = find_corpus.parse_page(vault_root / rel_path, 0, vault_root, content=raw)
    if parsed is None or parsed.rel_path != rel_path:
        return DISCLOSURE_MIN
    decision = _decide_markdown_snapshot(
        vault_root, rel_path, raw, parsed, policy=policy, principal=principal,
        purpose=_declared_purpose(vault_root, principal, purpose),
        content_hash=hashlib.sha256(raw).hexdigest(),
    )
    if decision is None:
        return DISCLOSURE_MIN
    from .. import note_types

    metadata, error = bridges.parse_bridge_frontmatter(
        parsed.frontmatter, note_types.Basis(vault_root, owner_local=True),
    )
    # Bridge approvals retain their current path and dependency custody checks.
    if metadata is not None or error is not None:
        admission = bridges.admit(
            vault_root, rel_path, raw, policy=policy, audience=principal.audience_id,
        )
        if not admission.allowed:
            return DISCLOSURE_MIN
    decision = _resolve_l4_bridge(vault_root, decision, policy=policy, audience=principal.audience_id)
    return decision.level


def annotate_page(
    vault_root: Path,
    page: dict[str, Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    snapshot_content: str | bytes | None = None,
    stable_ref: str | None = None,
    include_raw: bool = False,
) -> dict[str, Any] | None:
    """Render one page at its release decision's level, or `None` below notice.

    `None` is the caller's signal to answer byte-identically to a missing
    path — an item released below notice must be indistinguishable from one
    that never existed. Raw text is assembled only after an L6 decision and
    only when the terminal secret parser accepts the exact snapshot.

    A media sidecar's recorded position is withheld here, after the release decision has validated
    the page, from every caller who may not download the original it describes. So is a saved SQL
    view's statement, from every caller who could not run it.
    """
    from ..query_engine import sql_views

    released = _annotate_page(
        vault_root,
        page,
        principal=principal,
        purpose=purpose,
        snapshot_content=snapshot_content,
        stable_ref=stable_ref,
        include_raw=include_raw,
    )
    if released is None:
        return None
    released = withhold_position(vault_root, released, principal=principal, purpose=purpose)
    return sql_views.released_page(
        vault_root, released, principal if principal is not None else effective_principal()
    )


def page_withheld_entirely(
    vault_root: Path,
    page: dict[str, Any],
    *,
    snapshot_content: str | bytes | None,
    stable_ref: str | None = None,
) -> bool:
    """Whether `annotate_page` answers this page with `None`.

    The decision, and the withheld receipt it leaves, are `annotate_page`'s
    own, taken on the same page and snapshot. It stops at the decision, so an
    ordinary page is not rendered; a collection's generated summary page is,
    because one step renders it and decides its release. A page it would
    serve, a notice included, records nothing here: the later `annotate_page`
    call decides, renders and receipts it as before.
    """
    return (
        _annotate_page(
            vault_root,
            page,
            snapshot_content=snapshot_content,
            stable_ref=stable_ref,
            decide_only=True,
        )
        is None
    )


@canonical_read(projection=True)
def _annotate_page(
    vault_root: Path,
    page: dict[str, Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    snapshot_content: str | bytes | None = None,
    stable_ref: str | None = None,
    include_raw: bool = False,
    decide_only: bool = False,
) -> dict[str, Any] | None:
    """`annotate_page`'s body. `decide_only` returns right after the withheld
    decision and its receipt; see `page_withheld_entirely`."""
    vault_root = Path(vault_root)
    rel_path = str(page.get("path") or stable_ref or "")
    if rel_path and lifecycle.is_tombstoned(vault_root, rel_path):
        return None
    policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    held = snapshot_content.encode("utf-8") if isinstance(snapshot_content, str) else snapshot_content
    if not content_permits(vault_root, rel_path, who, snapshot=held):
        return None

    from ..collection_store.preview import released_summary

    is_summary, summary = released_summary(vault_root, rel_path, who, include_raw=include_raw)
    if is_summary:
        return summary

    if _file_policy_empty(vault_root, policy, rel_path=rel_path):
        # No configured audience: the owner reads origin metadata as written.
        return _attach_raw_content(page, snapshot_content) if include_raw else page
    if policy.blocked or not who.resolved:
        _record_blocked_outcome(who.audience_id)
        return None

    rel_path = str(page.get("path") or "")
    if not rel_path:
        return None
    grants_hash = _grants_hash(policy)
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    snapshot_hash: str | None = None
    snapshot_size: int | None = None
    if snapshot_content is not None:
        raw = (
            snapshot_content.encode("utf-8")
            if isinstance(snapshot_content, str)
            else bytes(snapshot_content)
        )
        snapshot_hash = hashlib.sha256(raw).hexdigest()
        snapshot_size = len(raw)
        expected_hash = page.get("content_hash")
        if expected_hash is not None and expected_hash != snapshot_hash:
            _record_blocked_outcome(who.audience_id)
            return None
        try:
            # This is a swap detector, not the source of authorization.  The
            # immutable ``raw`` bytes remain the sole representation decided,
            # hashed, receipted, and returned below. `rel_path` is the sole
            # decision key throughout -- `resolve_physical_relative` only
            # changes which on-disk spelling the re-read opens (a macOS-origin
            # NFD name on a byte-exact filesystem is a different name from
            # `rel_path`'s NFKC form), never what is decided or on which
            # string, and still refuses outright rather than guess if two
            # physical spellings of `rel_path` collide.
            physical_relative = reserved_paths.resolve_physical_relative(
                vault_root, rel_path
            )
            # A rewrite that replaces the name mid-read is read again, as the floors read; a page whose
            # bytes then differ from `raw` is still withheld by the comparison below.
            current = reserved_paths.read_generic_bytes(
                vault_root, physical_relative, physical=True,
                retries=reserved_paths.FLOOR_READ_RETRIES,
            )
            if current.data != raw:
                _record_blocked_outcome(who.audience_id)
                return None
        except (OSError, reserved_paths.ReservedPathLeafError):
            _record_blocked_outcome(who.audience_id)
            return None
        parsed = find_corpus.parse_page(
            vault_root / rel_path,
            float(page.get("mtime") or 0.0),
            vault_root,
            content=raw,
        )
        if parsed is None or parsed.rel_path != rel_path:
            _record_blocked_outcome(who.audience_id)
            return None
        # A caller cannot bind arbitrary returned fields to unrelated bytes.
        # Body may already be intentionally truncated, but frontmatter is the
        # complete membership-bearing projection and must match exactly.
        if (
            isinstance(page.get("frontmatter"), Mapping)
            and dict(page["frontmatter"]) != parsed.frontmatter
        ):
            _record_blocked_outcome(who.audience_id)
            return None
        if "body" in page and page.get("body") != parsed.body:
            _record_blocked_outcome(who.audience_id)
            return None
        if "content" in page and page.get("content") != raw.decode("utf-8"):
            _record_blocked_outcome(who.audience_id)
            return None
        decision = _decide_markdown_snapshot(
            vault_root, rel_path, raw, parsed, policy=policy, principal=who,
            purpose=declared_purpose, content_hash=snapshot_hash,
        )
        if decision is None:
            return None
        admission = bridges.admit(
            vault_root,
            rel_path,
            raw,
            policy=policy,
            audience=who.audience_id,
        )
        if admission.is_bridge:
            if not admission.allowed:
                decision = replace(
                    decision,
                    level=LEVEL_NONE,
                    options={},
                    notice=None,
                    bridge=None,
                    release_reason=admission.reason,
                )
            else:
                decision = replace(
                    decision,
                    release_grant_id=admission.grant.id if admission.grant else None,
                    release_strip=admission.strip_identities,
                    release_dependency_digest=admission.dependency_digest,
                )
        decision = _resolve_l4_bridge(
            vault_root,
            decision,
            policy=policy,
            audience=who.audience_id,
        )
    else:
        # Compatibility for internal/synthetic callers. Production direct-read
        # leaves always supply ``snapshot_content``.
        decision = _decide_path(
            vault_root,
            rel_path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
        )
    if decision is None or decision.level <= LEVEL_NONE:
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="withheld",
            purpose=declared_purpose,
            content_hash=snapshot_hash,
            size=snapshot_size,
            ref=stable_ref,
        )
        return None
    if decide_only:
        return page

    _outcome_for_decision(
        vault_root,
        rel_path,
        decision=decision,
        policy=policy,
        audience=who.audience_id, principal=who,
        outcome="released" if decision.level >= RELEASE_FLOOR else "withheld",
        purpose=declared_purpose,
        content_hash=snapshot_hash,
        size=snapshot_size,
        ref=stable_ref,
    )

    level = decision.level
    if level == LEVEL_EXCERPT_REDACTED and not decision.bridge_abstraction:
        level = LEVEL_ABSTRACT
    if level < RELEASE_FLOOR:
        # No path on a sub-floor notice. `op_get`/`op_read_memory` accept a
        # fuzzy identifier and `_resolve_memory_identifier` canonicalizes it
        # BEFORE this point, so echoing the path back would confirm the exact
        # vault location of an item the caller may only have guessed at — the
        # same oracle the L1 allow-list exists to close.
        return _notice(
            level,
            rule_ids=decision.rule_ids,
            scope_label=_scope_label(policy, decision),
            options=decision.options,
            bridge_abstraction=decision.bridge_abstraction,
        )

    page, origin_redacted = _project_page_origin(
        vault_root,
        page,
        policy=policy,
        principal=who,
        purpose=declared_purpose,
        snapshot_content=snapshot_content,
    )
    # L5/L6: the page is released. Its own provenance must still not name a
    # sub-notice item (D3 applies the strip at EVERY level, not just below
    # full), so decide the items this page points at before answering.
    # A restricted caller's gate decides them instead, by what the caller may see.
    view = _view_gate(vault_root, principal=who, purpose=purpose)
    referenced: set[str] = set()
    frontmatter = page.get("frontmatter")
    if isinstance(frontmatter, Mapping):
        targets: set[str] = set()
        for name in _frontmatter_reference_fields():
            value = frontmatter.get(name)
            referenced.update(_iter_path_strings(value))
            # These fields are reference containers by definition, exactly
            # like `_PAGE_PROVENANCE_FIELDS`, and the vault writes them as
            # wikilinks — so collecting only `.md`-suffixed strings decided
            # nothing for the form the vault actually stores.
            targets.update(_iter_reference_targets(value))
        if targets:
            referenced.update(_resolve_reference_targets(vault_root, targets))
    # A bare link (`links.outbound` stores the stems the body links) is not
    # resolved here: the strip below never removes one, so there is nothing
    # to decide for it. See `_strip_page_provenance`.
    for name in _PAGE_PROVENANCE_FIELDS:
        referenced.update(_iter_path_strings(page.get(name)))

    # A page of a folder that the access file closes is no page for any caller, the owner too.
    opened = access.request_indexable_filter(vault_root)[1]

    def _below_floor(rel: str) -> bool:
        if opened is not None and not opened(rel):
            return True
        ref_decision = _decide_path(
            vault_root,
            rel,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
        )
        if ref_decision is not None:
            return ref_decision.level < RELEASE_FLOOR
        # No file has this spelling. An entry that leads nowhere withholds nothing: without it the owner would read a
        # shorter list, and lose the entry by writing that list back.
        return _leads_to_hidden(
            view, rel, posixpath.dirname(rel_path),
            lambda named: (opened is not None and not opened(named)) or not view._permits(named),
        )

    withheld = (
        frozenset() if view.judges_view()
        else frozenset(rel for rel in referenced if rel != rel_path and _below_floor(rel))
    )
    listing = _released_listing_page(vault_root, rel_path, page, snapshot_content, who, purpose)
    if listing is not None:
        # The caller reads a generated listing as its own text, with a hash of that text (task 6.2).
        listing_body, snapshot_content, listing_hash = listing
        page = {**page, "body": listing_body, "frontmatter": {}, "content_hash": listing_hash}
    bound = page_text_bound(level)
    if bound is not None:
        body = (
            parsed.body if snapshot_content is not None and listing is None else str(page.get("body") or "")
        )
        from .. import provenance

        # An excerpt is prose: no origin carrier, released or not, starts it,
        # and none pushed into code reaches this restricted reader either.
        body = provenance.withheld_prose(body, owner_path=rel_path)
        body = redact_withheld_references(
            vault_root,
            body,
            principal=who,
            purpose=declared_purpose,
            by_view=True,
        )
        shown = _excerpt_of(body, bound)
        excerpt = {
            "path": rel_path,
            "body": shown,
            # `_excerpt_of` collapses whitespace and, only when it cuts, adds a marker.
            "body_truncated": shown != " ".join(body.split()),
            "release_level": level,
        }
        if decision.release_strip:
            excerpt = bridges.strip_provenance(
                excerpt,
                decision.release_strip,
                direct_page=True,
            )
        return excerpt

    out = dict(page)
    if view.judges_view():
        if decision.release_strip:
            # The strip finds the source of an approved page by its name, so it reads the text before a marker does.
            out = bridges.strip_provenance(out, decision.release_strip, direct_page=True)
        out = _strip_unanswered_provenance(out, view)
    else:
        out = _strip_page_provenance(out, withheld)
    if decision.release_strip:
        out = bridges.strip_provenance(
            out,
            decision.release_strip,
            direct_page=True,
        )
    if origin_redacted or any(out.get(part) != page.get(part) for part in ("frontmatter", "body")):
        # The raw text is the whole file, so it still names what this read withheld from the page's
        # frontmatter or body: a read that withheld anything there is never an exact raw read.
        out.pop("content", None)
        return out
    return _attach_raw_content(out, snapshot_content) if include_raw else out


def _released_listing_page(
    vault_root: Path,
    rel_path: str,
    page: Mapping[str, Any],
    snapshot_content: str | bytes | None,
    who: RequestPrincipal,
    purpose: str | None,
) -> tuple[str, str | None, str] | None:
    """A generated listing's body, raw text and the hash of that text as `who` may read them; None for any other page
    and for a caller who reads every page (`release_generated_listing`)."""
    from .. import indexes

    if indexes.generated_listing_kind(Path(vault_root), rel_path) is None:
        return None
    raw = bytes(snapshot_content).decode("utf-8") if isinstance(snapshot_content, (bytes, bytearray)) else snapshot_content
    body = str(page.get("body") or "") if raw is None else vault.parse_frontmatter(raw)[1]
    released = release_generated_listing(vault_root, rel_path, body, principal=who, purpose=purpose)
    if released is None:
        return None
    # The stored frontmatter is the owner's text, which no released entry decides: a built listing has none, as the
    # scaffold page it is built from has none.
    return released, None if raw is None else released, hashlib.sha256(released.encode("utf-8")).hexdigest()


def _iter_reference_targets(value: Any) -> Iterable[str]:
    """Directory-carrying reference tokens inside a reference container.

    Frontmatter provenance stores WIKILINKS (`[[<managed root>/Notes/x]]`,
    `[[Notes/x]]`), which carry no `.md` suffix, so `_iter_path_strings`
    yielded nothing for them and the item they name was never decided —
    leaving `_strip_page_provenance` with an empty withheld set and the
    reference in the clear.
    """
    if isinstance(value, str):
        token, _ = _unwrap_reference(value)
        if token and "/" in token:
            yield token
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _iter_reference_targets(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _iter_reference_targets(item)


def _iter_texts(value: Any) -> Iterable[str]:
    """Every text that a reply holds, in no order."""
    pending = [value]
    while pending:
        value = pending.pop()
        if isinstance(value, Mapping):
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)
        elif isinstance(value, str):
            yield value


def _resolve_reference_targets(vault_root: Path, targets: Iterable[str]) -> set[str]:
    """Map directory-carrying references onto the vault paths they name.

    A wikilink is written either vault-relative or Knowledge-Base-relative, so
    both are tried — two lookups per reference, versus the whole-vault walk a
    stem lookup would cost on every page carrying provenance. The store answers
    for a page that it holds, whether or not its file is written yet. An unresolvable reference is kept verbatim, so
    that `_annotate_page` still decides where it leads.
    """
    from ..vault_store import read as store_read

    candidates = {token if token.lower().endswith(".md") else f"{token}.md" for token in targets}
    prefixed = {candidate: managed_form(candidate) for candidate in candidates}
    stored = store_read.held_lookup(vault_root, (*candidates, *prefixed.values()))

    def exists(rel: str) -> bool:
        held = stored(rel)
        return store_read.holds_file(vault_root, rel) if held is None else held

    return {
        prefixed[candidate] if not exists(candidate) and exists(prefixed[candidate]) else candidate
        for candidate in candidates
    }


#: What an entry can hold a path between: the marks of a link or a quotation, and then also spaces.
_ENTRY_MARKS = re.compile(r"[\[\]()<>|\"'`]+")
_ENTRY_CUTS = re.compile(r"[\s\[\]()<>|\"'`]+")


def _leads_to_hidden(
    view: _ArtifactReferenceGate, entry: str, folder: str, hidden: Callable[[str], bool],
) -> bool:
    """Whether an entry of a reference field, which spells no file, leads to a page that is `hidden` from the caller of `view`.

    A reader follows it as written, from the `folder` of the page that holds it, or by its end, as a link. A path inside a
    longer text counts too. A bare name does not: the page is listed under it as an unresolved link.
    """
    entry = entry.removesuffix(".md")  # `_resolve_reference_targets` adds it to each target, and a link needs none.
    view._ensure_index()
    # A name with a space in it, in the middle of a sentence, is one that the vault knows.
    spans = artifact_census.literal_alias_spans(entry, (*view.census.literals, view.tombstone_literals))
    pieces = (*_ENTRY_MARKS.split(entry), *_ENTRY_CUTS.split(entry), *(entry[start:end] for start, end in spans))
    # A sentence or an emphasis puts its own marks next to a path.
    for part in dict.fromkeys((entry, *(piece.lstrip("*_~ ").rstrip("*_~ .,;:!?") for piece in pieces))):
        path = unquote(part.split("#", 1)[0]).replace("\\", "/").strip()
        if "/" not in path:
            continue
        names = posixpath.normpath(f"/{path}").strip("/").split("/")
        links = (posixpath.normpath(f"{folder}/{path}"), *("/".join(names[at:]) for at in range(len(names) - 1)))
        for named in map(view.resolve, (part, *(f"[[{link}]]" for link in links))):
            if named is None or any(map(hidden, named)):
                return True
    return False


def _strip_page_provenance(
    page: dict[str, Any],
    withheld_paths: frozenset[str],
) -> dict[str, Any]:
    if not withheld_paths:
        return page
    # A bare link names no page by itself: it is listed exactly as the reader
    # would see an unresolved one in a vault without the withheld page, and
    # the page body already shows it. A path, or a link carrying a folder,
    # names a location and is removed when that location is withheld.
    names = functools.partial(_names_withheld, exempt_stems=_withheld_keys(withheld_paths)[1])

    frontmatter = page.get("frontmatter")
    if isinstance(frontmatter, Mapping):
        clean_fm = dict(frontmatter)
        for name in _frontmatter_reference_fields():
            value = clean_fm.get(name)
            if isinstance(value, list):
                kept = [v for v in value if not names(v, withheld_paths)]
                # An empty list names nothing, so it stays as written.
                if kept or not value:
                    clean_fm[name] = kept
                else:
                    clean_fm.pop(name, None)
            elif value is not None and names(value, withheld_paths):
                clean_fm.pop(name, None)
        page["frontmatter"] = clean_fm
    for name in _PAGE_PROVENANCE_FIELDS:
        value = page.get(name)
        if value is None:
            continue
        # Every one of these fields is a reference list, so a bare stem in it
        # is a reference — see `_names_withheld(reference_field=...)`.
        ref = True
        if isinstance(value, list):
            kept = [v for v in value if not names(v, withheld_paths, reference_field=ref)]
            page[name] = kept
        elif isinstance(value, Mapping):
            page[name] = {
                key: (
                    [v for v in item if not names(v, withheld_paths, reference_field=ref)]
                    if isinstance(item, list)
                    else item
                )
                for key, item in value.items()
                if not (
                    not isinstance(item, list)
                    and names(item, withheld_paths, reference_field=ref)
                )
            }
        elif names(value, withheld_paths, reference_field=ref):
            page.pop(name, None)
    return page


def _strip_unanswered_provenance(page: dict[str, Any], gate: _ArtifactReferenceGate) -> dict[str, Any]:
    """`_strip_page_provenance` for a restricted caller, which cannot tell a withheld page from an absent one.

    Each reference in the page that no page the caller may see answers is marked, and goes from the lists that the read
    derives. A path in a reference field is a reference wherever it starts.
    """
    # The whole page, so that the later passes over it probe nothing more.
    gate.prepare_text(_artifact_texts(page, True))

    gone = gate.names_unanswered
    if "frontmatter" in page:
        page["frontmatter"] = _marked_page_fields(page["frontmatter"], gate)
    # Marked here, before the cross-check drops an entry for the withheld page that it names and keeps an absent one's.
    for part in ("frontmatter", "body"):
        if part in page:
            page[part] = gate.gate_stored(page[part], frontmatter=part == "frontmatter")
    for name in _PAGE_PROVENANCE_FIELDS:
        value = page.get(name)
        if isinstance(value, list):
            page[name] = [item for item in value if not gone(item)]
        elif isinstance(value, Mapping):
            page[name] = {key: [entry for entry in item if not gone(entry)] if isinstance(item, list) else item
                          for key, item in value.items() if isinstance(item, list) or not gone(item)}
        elif value is not None and gone(value):
            del page[name]
    return page


# ---------------------------------------------------------------------------
# Terminal postfilter (D1 / D7)
# ---------------------------------------------------------------------------


def _name_lists(value: Any) -> Iterator[list[Any]]:
    """Each list of an answer that a read derived from a page's links, without their brackets."""
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name == "frontmatter":
                continue  # A page's own words, marked where they name nothing the caller may see.
            if (name == "outbound" or name == "sources") and isinstance(item, list):
                yield item
            yield from _name_lists(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _name_lists(item)


#: The fields of a relation fact (`semantic_contract.RelationFact`, `relation_review.RelationCandidate`) that repeat
#: words of the authored link: the link itself, a side of the relation that resolved to no page, and the link's parts.
# nosemgrep: ep-word-set -- the closed field names of our own answers, a protocol and no vocabulary.
_LINK_SIDES = ("logical_source_path", "logical_target_path")
# nosemgrep: ep-word-set -- the closed field names of our own answers, a protocol and no vocabulary.
_LINK_PARTS = ("target_anchor", "target_alias")


def _is_relation_fact(value: Mapping[str, Any]) -> bool:
    return "target_status" in value and isinstance(value.get("raw_target"), str)


def _as_link(target: str) -> str:
    """`target` as the link that a page holds. A fact can hold it without brackets, or cut before the last ones."""
    return f"[[{target.strip().removeprefix('[[').removesuffix(']]')}]]"


def _fact_links(value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        if _is_relation_fact(value):
            yield from (_as_link(text) for name in ("raw_target", *_LINK_SIDES) if isinstance(text := value.get(name), str))
        for item in value.values():
            yield from _fact_links(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _fact_links(item)


def _marked_fact(fact: Mapping[str, Any], gate: _ArtifactReferenceGate) -> dict[str, Any]:
    """`fact` with the marker in each field that repeats a link the caller may not follow, as a read of its page shows
    that link. A side of a resolved relation is a path, which the path rules have decided."""

    def hidden(name: str) -> bool:
        text = fact.get(name)
        return isinstance(text, str) and bool(text) and (
            UNAVAILABLE_REFERENCE in text or UNAVAILABLE_REFERENCE in gate.gate_text(_as_link(text)))

    names = {name for name in _LINK_SIDES if fact["target_status"] != "resolved" and hidden(name)}
    if hidden("raw_target"):
        names.update(name for name in ("raw_target", *_LINK_PARTS) if fact.get(name))
    return {name: UNAVAILABLE_REFERENCE if name in names else item for name, item in fact.items()}


def _marked_fields(value: Any, gate: _ArtifactReferenceGate) -> Any:
    """`value` with the marker in each reference field that repeats an entry of a page's own, with or without the
    link's brackets, where the caller may not follow it. `_name_lists` covers the fields whose entries go instead."""
    if isinstance(value, Mapping):
        fields = _frontmatter_reference_fields()
        if "line_number" in value and isinstance(value.get("context"), str):
            value = {**value, "context": gate.page_line(value.get("path"), value["context"])}
        if _is_relation_fact(value):
            value = _marked_fact(value, gate)
        return {name: _marked_page_fields(item, gate) if name == "frontmatter"
                else _marked_names(item, gate) if _repeats_field(name, fields) else _marked_fields(item, gate)
                for name, item in value.items()}
    return [_marked_fields(item, gate) for item in value] if isinstance(value, list) else value


def _repeats_field(name: Any, fields: Sequence[str]) -> bool:
    """Whether an answer's field `name` repeats a reference field of a page or of a unit's parent page."""
    return isinstance(name, str) and name != "sources" and name.removeprefix("parent_") in fields


def _marked_page_fields(frontmatter: Any, gate: _ArtifactReferenceGate, gone: list[Any] | None = None) -> Any:
    if not isinstance(frontmatter, Mapping):
        return frontmatter
    fields = _frontmatter_reference_fields()
    return {name: gate.reference_field(value, gone) if name in fields else value for name, value in frontmatter.items()}


def _marked_names(value: Any, gate: _ArtifactReferenceGate) -> Any:
    if isinstance(value, str):
        if value.startswith("["):  # Metadata that holds texts only gives a list as its JSON text.
            with suppress(ValueError):
                if isinstance(names := json.loads(value), list) and (marked := _marked_names(names, gate)) != names:
                    return json.dumps(marked, ensure_ascii=False)
        return UNAVAILABLE_REFERENCE if gate.hides_link(value) else value
    if isinstance(value, list):
        return [_marked_names(item, gate) for item in value]
    return _marked_fields(value, gate)


def _unpaged_mentions(value: Any) -> Iterator[list[Any]]:
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name == "unpaged_mentions" and isinstance(item, list):
                yield item
            yield from _unpaged_mentions(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _unpaged_mentions(item)


def _strings(value: Any, *, keys: bool = False) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if keys:
                yield from _strings(key)
            yield from _strings(item, keys=keys)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, keys=keys)


#: The shortest text that can have been cut from a page with nothing in it to show that. A listing's titles and paths
#: are shorter, so a listing reads no page.
_MIN_PRINTED_TEXT = 60
#: What shows in a shorter text that it was cut, or that it holds a link or a part of one.
_PRINTED_MARKS = ("\u2026", "...", "[[", "]]", "](")


def _names_page(text: str) -> bool:
    return "\n" not in text and (text.lower().endswith(obsidian_links.MARKDOWN_SUFFIX)
                                 or memory_refs.names_reference(text))


def _answer_pages(value: Any) -> Iterator[str]:
    """The pages whose text an answer prints a part of: each page that an entry names beside or above such a text, by
    its path or by its reference."""
    found: list[str] = []
    linked = _frontmatter_reference_fields()

    def prints(item: Any, above: bool) -> bool:
        """Whether `item` prints page text. Adds the pages of each entry that does, or that lies in one."""
        if isinstance(item, str):
            return len(item) >= _MIN_PRINTED_TEXT or any(mark in item for mark in _PRINTED_MARKS)
        if isinstance(item, (list, tuple)):
            return any([prints(entry, False) for entry in item])
        if not isinstance(item, Mapping):
            return False
        paths = [text for part in item.values() for text in (part if isinstance(part, (list, tuple)) else (part,))
                 if isinstance(text, str) and _names_page(text)]
        here = above or bool(item.keys() & {"excerpt", "outbound", "sources"}) or any(map(item.get, linked)) or any(
            prints(part, False) for part in item.values() if isinstance(part, str) and part not in paths)
        inside = [prints(part, here) for part in item.values() if not isinstance(part, str)]
        if here or any(inside):
            found.extend(paths)
        return here or any(inside)

    prints(value, False)
    return iter(found)


def _answer_parts(value: Any) -> Iterator[tuple[str, int]]:
    """Each part page that an answer prints a part of: an entry names its Source, and which part matched."""
    if isinstance(value, Mapping):
        number = value.get("matched_part")
        if type(number) is int:
            for text in value.values():
                if isinstance(text, str) and _names_page(text):
                    yield text, number
        for item in value.values():
            yield from _answer_parts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _answer_parts(item)


def _part_key(path: str, number: int) -> str:
    return f"{path}#{number}"


def _gate_whole_answer(
    command_name: str, vault_root: Path, result: Any, *, purpose: str | None,
    request_kwargs: Mapping[str, Any] | None = None, operation_text: bool = False,
) -> Any:
    """A restricted caller's answer with every reference in it judged by the caller's view.

    The readers, indexes and caches under a command are shared by every caller, so this is the first place that holds
    both a page's text and who reads it. Each page that the answer names is decided over its whole stored text, and
    every part of it that the answer prints takes that decision, however the command cut it.

    `links.outbound` and a derived `sources` hold the bare names that a page links, which free text never reads as
    references, so each is decided as the link it was written as and left out when the caller may not follow it.

    """
    from ..collection_store import governance as canonical_governance

    # The collection store proved for this caller each path that it sealed, and the seal is checked again below.
    evidence = canonical_governance._metadata_evidence(result)
    sealed = (frozenset() if evidence is None
              else _reference_keys(frozenset(path for _location, path in evidence.references)))
    if command_name in {"record_memory", "plan_memory"} and isinstance(result, Mapping):
        # The cross-check decided each notice of a collection that no service serves. The gate would ask its store.
        sealed |= _reference_keys(frozenset(
            path for entry in result.get("unreadable_manifests") or () if (path := unserved_notice_path(entry))))
    gate = _view_gate(vault_root, principal=None, purpose=purpose, exempt=sealed, operation_text=operation_text)
    if hasattr(result, "content") and hasattr(result, "structured_content"):
        return _gate_tool_result(result, gate)
    gate.name_owners(result)
    links = [f"[[{name}]]" for names in _name_lists(result) for name in names if isinstance(name, str)]
    # One probe for every text of the answer, so its parts cost one store batch together.
    gate.prepare_text([*_artifact_texts(result, True), *links, *_fact_links(result), *_entry_paths(result)])
    gate.read_pages(path for path in gate.named_paths(_answer_pages(result))
                    if sealed.isdisjoint(_reference_keys(frozenset({path}))))
    gate.read_parts((path, number) for name, number in _answer_parts(result)
                    for path in gate.named_paths((name,)))
    sent = _caller_supplied_references(command_name, request_kwargs)
    echoes = frozenset((role.argument,) for role in reserved_paths.path_roles_for_command(command_name))
    if command_name == "transfer_artifact":  # Its download pages are no path role, so no other rule reads them.
        sent |= _reference_keys(frozenset(_strings((request_kwargs or {}).get("artifacts"))))
        echoes |= {("artifacts", "page")}

    def gated_rows(rows: Any) -> Any:
        # The text rules alone, and no page beside the rows: a row reads the same whatever else the answer holds, and
        # whatever path the caller sent.
        pages, gate._pages = gate._pages, {}
        try:
            shown = gate_artifact_references(vault_root, rows, purpose=purpose, scan_all=True, gate=gate)
        finally:
            gate._pages = pages
        return _with_own_paths(rows, shown, gate)

    result = _without_unanswered_entries(_with_rows_held(result, own_rows=command_name in _ROW_COMMANDS), gate)
    gated = gate_artifact_references(vault_root, result, purpose=purpose, scan_all=True, gate=gate)
    gated = _with_own_paths(result, gated, gate, sent, frozenset(_strings(request_kwargs or {})), echoes)
    gated = _without_changed_raw(result, gated, lambda text: any(gate.unavailable_references(page_reference_text(text))))
    gated = _marked_fields(gated, gate)
    for names in _name_lists(gated):
        names[:] = [name for name in names if not isinstance(name, str) or not gate.hides_link(name)]
    for names in _unpaged_mentions(gated):
        # A write answer lists every link of the page that no page answers. The caller knows the ones that it sent.
        names[:] = [name for name in names if any(str(name) in text for text in _strings(request_kwargs or {}))]
    return _with_rows_shown(_without_unseen_edges(gated, gate), gated_rows)


#: Where the preview of a relocation says where each page goes.
_PLANNED_MOVE = ("summary", "moves", "shown", "to")  # nosemgrep: ep-word-set -- keys of the relocation preview


def _answers_from_stored_plan(command_name: str, request_kwargs: Mapping[str, Any] | None) -> bool:
    """Whether an answer tells of a stored plan. A plan that the caller sends holds the caller's own words."""
    sent = request_kwargs or {}
    return command_name == "maintain_memory" and sent.get("mode") == "curation" and sent.get("curation_action") != "propose"


def _planned_name_tag(answer: Mapping[str, Any]) -> str | None:
    """The tail that a view gives the file name of the page that this draft would create."""
    from . import read_view

    return read_view.name_tag(draft) if isinstance(draft := answer.get("draft_id"), str) else None


#: Why an operation makes no file name from a title that the caller does not read in full. It repeats no word of it.
TITLE_NOT_READABLE = (
    "you may not read every part of the title, and a file name made from it would show the rest; "
    "a caller who reads the whole title can do this"
)


def title_hider(vault_root: Path, *, policy: policy_module.Policy | None = None) -> Callable[[str | None], bool]:
    """Tells of a stored title whether this caller reads the marker in it, as a page property or as a heading.

    A file name is plain text that every answer about the page repeats. A name made from such a title would show what
    the marker hides, in the plan and as the page's own name afterwards.
    """
    by_view = stored_values_by_view(vault_root, policy=policy)
    if by_view is None:
        return lambda _title: False
    return lambda title: bool(title) and (by_view.frontmatter("title", title) != title or by_view([title]) != [title])


def hides_planned_names(vault_root: Path) -> bool:
    """Whether this caller gets the marker for the file name that a rename would give a page.

    The name repeats the page's title. A title can hold a link to a hidden page, and in a file name nothing marks it.
    """
    return _view_gate(vault_root, principal=None, purpose=None).judges_view()


def _with_own_paths(original: Any, gated: Any, gate: _ArtifactReferenceGate, sent: frozenset[str] = frozenset(),
                    words: frozenset[str] | None = None, echoes: frozenset[tuple[str, ...]] = frozenset(),
                    location: tuple[Any, ...] = ()) -> Any:
    """`gated` with each path that the operation itself made in place of its marker. None of them names a page.

    They are a path that the caller sent, in the answer's own field that repeats the argument (a place in `echoes`, its
    names from the top) or names an item, a listed folder, whose `name` stands beside it, the page that belongs to a
    file the caller may see, and where a new page goes: in the answer's own fields by a name in `words`, with the tail
    that a view gives it.
    """
    if isinstance(original, Mapping) and isinstance(gated, dict):
        for key in gated.keys() & original.keys():
            value, here = original[key], (*location, key)
            if not isinstance(value, str):
                gated[key] = _with_own_paths(value, gated[key], gate, sent, None, echoes, here)
            elif gated[key] == UNAVAILABLE_REFERENCE != value:
                name = value.rsplit("/", 1)[-1]
                named = _canonical_reference(value)
                file = name.removesuffix(obsidian_links.MARKDOWN_SUFFIX)
                if (named is not None and named[0] in sent
                        and (_names_own_item(here) or tuple(name for name in here if isinstance(name, str)) in echoes)
                        or original.get("type") == "directory" and original.get("name") == name
                        or file != name and _has_file_suffix(file) and gate._visible_path(value.removesuffix(".md"))
                        or words is not None and (key == "destination" or key == "path" and (
                            file in words or (tag := _planned_name_tag(original)) is not None and file.removesuffix(tag) in words))):
                    gated[key] = value
        if words is not None and sent and gated.get("outcome") != original.get("outcome"):
            # The line that the agent repeats names the paths of the request, as an error does.
            line = _view_gate(gate.vault_root, principal=None, purpose=gate.purpose, exempt=sent)
            line._pages = gate._pages
            gated["outcome"] = line.gate_payload(original["outcome"], scan_strings=True)
    elif isinstance(original, (list, tuple)) and isinstance(gated, list) and len(original) == len(gated):
        return [_with_own_paths(before, after, gate, sent, None, echoes, (*location, index))
                for index, (before, after) in enumerate(zip(original, gated, strict=True))]
    return gated


#: The commands that answer with the rows of a collection or a dataset.
_ROW_COMMANDS = ("record_memory", "plan_memory", "query_data", "query_dataset")
#: The parts of such an answer that hold the values of its rows.
# nosemgrep: ep-word-set -- the closed field names of our own answers, a protocol and no vocabulary.
_ROW_PARTS = ("rows", "aggregate", "groups", "revisions", "spans", "matches")
#: Where row values sit in any answer: the row of a retired item page, and the rows in a context's two blocks. A new
#: answer that prints a row needs its place here, and a case in `test_every_answer_prints_a_row_as_its_reader_left_it`.
_ROW_PLACES = (("store_row",), ("newest",), ("records", "entries", "rows"))


def _holds_rows(location: tuple[Any, ...], *, own_rows: bool) -> bool:
    """Whether the part at `location`, its names and list indexes from the top, holds the values of rows; `own_rows`
    says that the answer is one of `_ROW_COMMANDS`."""
    names = tuple(name for name in location if isinstance(name, str))
    return (any(names[-len(place):] == place for place in _ROW_PLACES)
            or own_rows and len(location) == 1 and location[0] in _ROW_PARTS)


def _read_by_view(location: tuple[Any, ...], *, own_rows: bool) -> bool:
    """Whether the part at `location` holds the values of a page or of rows. Their reader decides them by the caller's
    view and puts the marker over an entry, so no later pass may leave one out: a caller that writes back what it read
    would erase it unseen."""
    return location[-1] == "frontmatter" or _holds_rows(location, own_rows=own_rows)


def _unseen_places(answer: Any, gate: _ArtifactReferenceGate) -> list[str]:
    """The paths by which an answer names its own items, less those that a file answers which the caller may see. The
    longest comes first, because one can hold another."""
    found: set[str] = set()

    def walk(value: Any, place: tuple[Any, ...]) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                walk(item, (*place, key))
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, (*place, index))
        elif isinstance(value, str) and value not in found and _names_own_item(place) and gate.hides_whole_path(value, place=True):
            found.add(value)

    walk(answer, ())
    return sorted(found, key=len, reverse=True)


def _without_places(value: Any, places: Sequence[str], gate: _ArtifactReferenceGate) -> Any:
    """`value` with the marker over each of `places`, wherever a text repeats one. The path of a file that the caller
    may see can hold such a path as its end, so it stays."""
    if not places:
        return value
    if isinstance(value, str):
        if _names_a_file(value, place=True) is not None and not gate.hides_whole_path(value, place=True):
            return value
        for path in places:
            value = re.sub(rf"(?<![\w/]){re.escape(path)}", UNAVAILABLE_REFERENCE, value)
        return value
    if isinstance(value, Mapping):
        return {_without_places(key, places, gate): _without_places(item, places, gate) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_places(item, places, gate) for item in value]
    return value


def whole_page_test(vault_root: Path) -> Callable[[str], bool] | None:
    """Whether this caller may read the page or the manifest at exactly this path whole, or None for a caller who may
    see every page. Another page with the same name does not count. A path that holds no page is judged by its place."""
    if not caller_restricted(vault_root):
        return None

    from ..vault_store import read as store_read

    def test(path: str) -> bool:
        if store_read.holds_file(vault_root, path):
            return path in full_release_among(vault_root, [path], require_unstripped=True)
        return release_level_for_path_only(vault_root, path) >= LEVEL_FULL

    return test


def _with_plan_places_marked(
    vault_root: Path, answer: Any, gate: _ArtifactReferenceGate, request: Mapping[str, Any]
) -> Any:
    """The answer about a stored plan with the marker over each path that no file answers which the caller may see.

    A `path` there can name a page that the plan has not made yet, and a title or a reason can repeat one. The paths
    come from the plan too, because the cross-check before this leaves out the parts that name a withheld page.
    """
    from ..collection_store import governance as canonical_governance

    if not gate.judges_view():
        return answer
    planned = _unseen_plan_places(vault_root, request, gate)

    def change(value: Any, proven: frozenset[tuple[Any, ...]]) -> Any:
        kept = {found for place in proven if isinstance(found := functools.reduce(
            lambda part, name: part[name], place, value), str)}
        places = {*planned, *_unseen_places(value, gate)} - kept
        return _without_places(value, sorted(places, key=len, reverse=True), gate)

    return canonical_governance.with_unproven_changed(answer, change)


def _unseen_plan_places(vault_root: Path, request: Mapping[str, Any], gate: _ArtifactReferenceGate) -> list[str]:
    """The paths of a stored plan, and of the undo that the request names, that no file answers which the caller may
    see. A refusal of a step can repeat one."""
    from .. import curation

    run_id, held = request.get("run_id"), []
    for undo in (False, True):
        try:
            plans = curation.CompensationStore(vault_root, run_id, request.get("plan_id")) if undo else (
                curation.CurationStore(vault_root))
            plan = plans.load_plan(run_id)
        except (curation.CurationError, OSError, ValueError, TypeError):  # No such plan, or no undo.
            continue
        held.append([plan["binding_manifest"], [{"paths": [
            value for name, value in step["args"].items() if name.endswith("path")]} for step in plan["steps"]]])
    return _unseen_places(held, gate)


def _with_unseen_paths_marked(
    result: Any, gate: _ArtifactReferenceGate, *, own_rows: bool = False, plans_moves: bool = False,
) -> Any:
    """A restricted caller's answer with the marker over each text and key that is nothing but the path of a page or an
    attachment outside the managed root, where no file that the caller may see answers it.

    The cross-check after this refuses such a path only where a withheld file has it. An answer prints what a writer put
    into a page or a row in many places, so a writer that reads its own guess back would learn whether the file is there.
    This pass reads a withheld and an absent file alike, wherever the answer prints the path, and leaves the cross-check
    nothing to refuse. That includes a path that the caller sent: `_with_sent_echoed` puts it back in the field that
    repeats the argument. The rows that their reader decided stay, and so do `path` and `paths`, in which an answer names
    its own items, such as the files of a skill by their place in its folder; a key of that name that a writer chose is
    no such field. A producer that fills one of these from stored text reads that text by the caller's view first. The
    place where a relocation would put a page is always the marker (`plans_moves`): a title can hold a link to a hidden
    page, a number says that a page holds the name, and another caller's plan can name a hidden folder.

    The store proved the paths of a sealed answer that its evidence lists, and nothing else in it, so the rest is read
    here as in any other answer.
    """
    from ..collection_store import governance as canonical_governance

    if not isinstance(result, (Mapping, list, tuple)) or not gate.judges_view():
        return result

    def hides(text: Any) -> bool:
        if not isinstance(text, str) or (path := _names_a_file(text)) is None or _kb_stripped(path) != path:
            return False
        return gate.hides_whole_path(text)

    def walked(value: Any, place: tuple[Any, ...], proven: frozenset[tuple[Any, ...]]) -> Any:
        request_budget.checkpoint()
        # A path in a collection's history is the store's own too; the check of the seal decides an event it did not prove.
        if place in proven or place[:2] == ("agent_history", "events") and place[-1] == "canonical_path":
            return value
        if plans_moves and place[-1:] == ("to",) and tuple(name for name in place if isinstance(name, str)) == _PLANNED_MOVE:
            return UNAVAILABLE_REFERENCE if isinstance(value, str) else value
        if isinstance(value, str):
            return UNAVAILABLE_REFERENCE if hides(value) else value
        if isinstance(value, Mapping):
            shown = {}
            for key, item in value.items():
                here = (*place, key)
                if key == "frontmatter":  # Not every answer took it from the reader of the page.
                    item = gate.without_whole_paths(item)
                elif not _holds_rows(here, own_rows=own_rows) and (not _names_own_item(here) or isinstance(item, Mapping)):
                    item = walked(item, here, proven)
                shown[UNAVAILABLE_REFERENCE if hides(key) else key] = item
            same = len(shown) == len(value) and all(key in shown and shown[key] is item for key, item in value.items())
            return value if same else shown
        if isinstance(value, (list, tuple)):
            shown_items = [walked(item, (*place, index), proven) for index, item in enumerate(value)]
            if all(new is old for new, old in zip(shown_items, value, strict=True)):
                return value
            return shown_items if isinstance(value, list) else getattr(type(value), "_make", tuple)(shown_items)
        return value

    decided = frozenset(location for location, _path in _DECIDED_SLOTS.get())
    return canonical_governance.with_unproven_changed(result, lambda answer, proven: walked(answer, (), proven | decided))


def _with_sent_echoed(
    answer: Any, checked: Any, command_name: str, request_kwargs: Mapping[str, Any] | None,
) -> Any:
    """`checked` with a path that the caller sent back in the answer's own field that repeats the argument.

    The marker stood there while the cross-check ran, so the field reads the same whether a withheld file has the path or
    none does. Anywhere else the path keeps its marker: there it is what a writer stored, and a caller that sends a guess
    would learn which hidden path stands in that place.
    """
    if not isinstance(answer, Mapping) or type(checked) is not dict:
        return checked
    echoed = {role.argument: value for role in reserved_paths.path_roles_for_command(command_name)
              if isinstance(value := (request_kwargs or {}).get(role.argument), str)
              and answer.get(role.argument) == value and checked.get(role.argument) == UNAVAILABLE_REFERENCE}
    return {**checked, **echoed} if echoed else checked


class _HeldRows:
    """Row values inside an answer while the later passes run. A pass walks containers and texts, so it finds none here
    and can neither drop nor change what the rows' reader decided."""

    def __init__(self, value: Any) -> None:
        self.value = value


def _with_rows_held(value: Any, location: tuple[Any, ...] = (), *, own_rows: bool) -> Any:
    if isinstance(value, Mapping):  # A sealed answer too: its evidence is read before this and sealed on again after.
        return {key: _HeldRows(item) if _holds_rows(place := (*location, key), own_rows=own_rows)
                else _with_rows_held(item, place, own_rows=own_rows) for key, item in value.items()}
    return [_with_rows_held(item, location, own_rows=own_rows) for item in value] if isinstance(value, list) else value


def _with_rows_shown(value: Any, shown: Callable[[Any], Any]) -> Any:
    if isinstance(value, _HeldRows):
        return shown(value.value)
    if isinstance(value, dict):
        return {key: _with_rows_shown(item, shown) for key, item in value.items()}
    return [_with_rows_shown(item, shown) for item in value] if isinstance(value, list) else value


def _without_unanswered_entries(value: Any, gate: _ArtifactReferenceGate, directory: str | None = None) -> Any:
    """`value` without each list entry that is itself a vault path that no page the caller may see answers.

    The cross-check before this drops the entry only when a withheld page answers it. Neither judges a page's own
    `frontmatter`, whose reader put the marker over such an entry.
    """
    def unanswered(entry: Any) -> bool:
        return (isinstance(entry, str) and not ("[[" in entry and gate.gate_text(entry) == entry)
                and any(gate.gate_text(path) == UNAVAILABLE_REFERENCE for path in _folded_paths(entry, directory)))

    if type(value) is dict:
        here = _listed_directory(value, directory)
        return {key: item if key == "frontmatter" else _without_unanswered_entries(item, gate, here)
                for key, item in value.items()}
    if type(value) is list:
        return [_without_unanswered_entries(entry, gate, directory) for entry in value if not unanswered(entry)]
    return value


def _listed_directory(row: Mapping[str, Any], directory: str | None) -> str | None:
    """The folder that the bare names in `row` stand in: the row's own path, unless that path is a file's."""
    here = _directory_of(row)
    return directory if here is None or _has_file_suffix(here) else here


def _entry_paths(value: Any, directory: str | None = None) -> Iterator[str]:
    """Each path that `_without_unanswered_entries` and `_without_unseen_edges` judge, so that one probe serves all."""
    if type(value) is dict:
        here = _listed_directory(value, directory)
        for key, item in value.items():
            if key in ("src_key", "dst_key") and isinstance(item, str):
                yield item.removeprefix(_FILE_NODE_PREFIX)
            yield from _entry_paths(item, None if key == "frontmatter" else here)
    elif type(value) is list:
        for entry in value:
            yield from (_folded_paths(entry, directory) if isinstance(entry, str) else _entry_paths(entry, directory))


def _folded_paths(entry: str, directory: str | None) -> Iterator[str]:
    """The paths that the cross-check resolves a list entry to, with their `.` and `..` steps taken."""
    for path in _entry_candidate_paths(entry, directory):
        parts: list[str] = []
        for part in path.split("/"):
            if part == ".." and parts:
                parts.pop()
            elif part not in ("", ".", ".."):
                parts.append(part)
        yield "/".join(parts)


def _without_unseen_edges(value: Any, gate: _ArtifactReferenceGate) -> Any:
    """`value` without each graph edge to a page the caller may not see. The key of a page's node is its path."""
    def seen(item: Any) -> bool:
        ends = [item.get(name) for name in ("src_key", "dst_key")] if isinstance(item, Mapping) else []
        return all(gate._answered(end[len(_FILE_NODE_PREFIX):], False)
                   for end in ends if isinstance(end, str) and end.startswith(_FILE_NODE_PREFIX))

    if isinstance(value, dict):
        return {key: _without_unseen_edges(item, gate) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_unseen_edges(item, gate) for item in value if seen(item)]
    return value


def _gate_tool_result(result: Any, gate: _ArtifactReferenceGate) -> Any:
    """A `ToolResult` with its text blocks and structured content gated. An image block holds no reference."""
    for block in result.content or ():
        if getattr(block, "type", None) != "text":
            continue
        try:
            value = json.loads(block.text)
        except ValueError:
            block.text = gate.gate_payload(block.text, scan_strings=True)
            continue
        if (gated := gate.gate_payload(value, scan_strings=True)) != value:
            block.text = json.dumps(gated, ensure_ascii=False)
    if result.structured_content is not None:
        result.structured_content = gate.gate_payload(result.structured_content, scan_strings=True)
    return result


def _without_changed_raw(original: Any, gated: Any, hides: Callable[[str], bool]) -> Any:
    """`gated` without a raw `content` that the gate changed: raw text that is not the file's is not raw. One that
    `hides` a reference in its parsed page goes too: its YAML can spell the reference so that the gate finds none.

    A page's raw `content` travels beside `content_hash`, the hash of those bytes; a unit's `content` is released prose
    with no such hash, so it stays and carries the marker.
    """
    if isinstance(original, Mapping) and isinstance(gated, dict):
        for key in list(gated):
            if (key == "content" and "content_hash" in original and isinstance(original.get(key), str)
                    and (gated[key] != original[key] or hides(original[key]))):
                del gated[key]
            elif key in original:
                gated[key] = _without_changed_raw(original[key], gated[key], hides)
        return gated
    if isinstance(original, (list, tuple)) and isinstance(gated, list) and len(original) == len(gated):
        return [_without_changed_raw(before, after, hides) for before, after in zip(original, gated, strict=True)]
    return gated


@dataclass
class _ArtifactScanDemand:
    required: bool = False
    complete: bool = False


def _artifact_text_key(key: Any) -> bool:
    return isinstance(key, str) and any(
        marker in key.casefold() for marker in ("handoff", "prompt", "resource")
    )


_EXACT_REPORT_PATHS: ContextVar[frozenset[str]] = ContextVar("exact_report_paths", default=frozenset())


@contextmanager
def exact_report_paths(paths: frozenset[str]) -> Iterator[None]:
    """Mark canonical paths already proved by a complete retained report."""
    token = _EXACT_REPORT_PATHS.set(paths)
    try:
        yield
    finally:
        _EXACT_REPORT_PATHS.reset(token)


class _HeldEvidenceScope:
    """One request's held release proofs plus its lazily computed release identity."""

    __slots__ = ("evidence", "identity", "identity_ready", "parents", "proven")

    def __init__(self, evidence: Mapping[str, Any]) -> None:
        self.evidence = evidence
        self.identity: str | None = None
        self.identity_ready = False
        self.parents = membership_module.ParentSubjects()
        # Reuse container binding checks. Part and frame proofs share parent subjects instead.
        self.proven: dict[str, Any] = {}


_HELD_REPORT_EVIDENCE: ContextVar[_HeldEvidenceScope | None] = ContextVar(
    "held_report_evidence", default=None,
)


@contextmanager
def held_report_evidence(evidence: Mapping[str, Any]) -> Iterator[None]:
    """The release proofs a completed preview job held privately for its report rows."""
    token = _HELD_REPORT_EVIDENCE.set(_HeldEvidenceScope(evidence))
    try:
        yield
    finally:
        _HELD_REPORT_EVIDENCE.reset(token)


def _held_fast_evidence(vault_root: Path, rel_path: str) -> Any | None:
    """The held release proof for ``rel_path`` while every terminal dependency still matches.

    Held evidence is accepted only for an exact report row whose file is byte-identical to the one
    the job proved: not on native Windows, not tombstoned now, the same stat witness as the job
    read, and a release-admission identity recomputed under the current policy, principal, purpose
    and tombstones that equals the one held. A row that inherits scopes gets them again from its
    parent, never from its own bytes, and a container member's parent binding is validated again.
    Anything else — and any error — means None, which sends the row down the ordinary full-proof path.
    """
    try:
        scope = _HELD_REPORT_EVIDENCE.get()
        if scope is None or rel_path not in _EXACT_REPORT_PATHS.get():
            return None
        state_paths.note_live_read()  # the held proof is replayed against the file's stat, the tombstones and the live policy
        held = scope.evidence.get(rel_path)
        if held is None or receipts._is_windows() or len(held.scopes) != 1:
            return None
        if lifecycle.is_tombstoned(vault_root, rel_path):
            return None
        if held_fs.stat_witness(os.stat(Path(vault_root) / rel_path)) != tuple(held.witness):
            return None
        if not scope.identity_ready:
            scope.identity_ready = True
            compiled = policy_module.load(Path(vault_root))
            who = effective_principal()
            scope.identity = _frozen_release_identity(_release_admission_identity(
                Path(vault_root), compiled, who,
                _declared_purpose(vault_root, who, None),
                _grants_hash(compiled), lifecycle.tombstoned_paths(Path(vault_root)),
            ))
        if scope.identity is None or scope.identity != held.identity:
            return None
        if held.inherits is None:
            return held
        if rel_path in scope.proven:
            membership_module.require_current_held_payload(Path(vault_root), held.inherits)
            return scope.proven[rel_path]
        with excluded_parents(Path(vault_root), effective_principal()):
            inherited, parent = membership_module.live_inherited_scopes(
                Path(vault_root), rel_path, held.inherits, policy_module.load(Path(vault_root)),
                parents=scope.parents,
            )
        proof = replace(held, scopes=(held.scopes[0] | inherited,), parent=parent)
        if parent is not None:
            scope.proven[rel_path] = proof
        return proof
    except Exception:  # noqa: BLE001 - any unprovable dependency takes the full path
        return None


#: What a relocation preview says when the caller cannot read a page the move or embed changes in full. It names
#: no list of changes that commit without a token: the gates live in semantic_writes, and a list here drifts.
RELOCATION_WITHHELD_NEXT_ACTION = (
    "This preview shows no lines and gives no `transition_token`, because you cannot read in full every page this "
    "change rewrites. Tell the owner that this move or embed can't be previewed here. You can send it without a token; "
    "if that send is refused because the change needs a preview or a review, tell the owner that it needs a client "
    "that can read every page it changes in full."
)


class RelocationPreview(dict):
    """A move or embed preview with the exact source and destination held off the wire."""

    def __init__(self, value: dict, primary_paths: tuple[str, str]) -> None:
        super().__init__(value)
        self.primary_paths = primary_paths


def filter_assembled(
    vault_root: Path, assembled: Any, *, principal: RequestPrincipal | None = None, purpose: str | None = None,
    explicit_reference_markup: bool = False,
) -> Any:
    """`filter_withheld_entries` for a part of an answer that prints stored text, before the dispatcher sees it.

    A restricted caller's hidden paths are marked first, as `_postfilter` does over a whole answer, so that this check
    does not tell a withheld file from an absent one either.
    """
    gate = _view_gate(vault_root, principal=principal, purpose=purpose) if caller_restricted(vault_root, principal=principal) else None
    return filter_withheld_entries(
        vault_root, assembled if gate is None else _with_unseen_paths_marked(assembled, gate), principal=principal, purpose=purpose,
        explicit_reference_markup=explicit_reference_markup, _own_texts=True,
        mark_links=(lambda text: gate.gate_payload(text, scan_strings=True)) if gate is not None and explicit_reference_markup else None,
    )


def _withheld_cross_check(
    command_name: str,
    vault_root: Path,
    result: Any,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    _artifact_scan_demand: _ArtifactScanDemand | None = None,
    _current_parent_binding: tuple[str, str] | None = None,
    _item_receipt: bool = False,
) -> Any:
    """Second, independent check that nothing sub-notice survived to the wire.

    The per-leaf gates (`annotate_hits`, `annotate_page`, `guard_seed`) are
    the primary enforcement; this is the dispatcher backstop, and it is the
    reason a surface nobody remembered to gate still cannot emit a withheld
    path. `writer_lease.invoke_command` is the ONE dispatcher shared by MCP,
    REST, hosted and CLI, so implementing the active-policy case here covers
    every structure/review surface at once — directory listings, review
    queues, inbound-link reports, overview buckets — rather than requiring
    eight bespoke edits that a ninth surface would silently miss.

    Same three-state contract: `empty` -> untouched (the fast path, one
    `is_dir()`); `blocked` or an unresolved principal -> every path-bearing
    entry dropped; otherwise decide each named path.
    """
    page_version_id = None
    if command_name == "read_memory" and isinstance(result, Mapping) and "id" in result:
        from .. import page_names

        # The read producer's version token contains a dot but names no file.
        page_version_id = page_names.id_of_read(result)
    return filter_withheld_entries(vault_root, result, principal=principal, purpose=purpose,
                                   _artifact_scan_demand=_artifact_scan_demand,
                                   _current_parent_binding=_current_parent_binding,
                                   _item_receipt=_item_receipt, _page_version_id=page_version_id,
                                   _collection_notices=command_name in {"record_memory", "plan_memory"},
                                   _own_rows=command_name in _ROW_COMMANDS, _own_texts=True)


def _scrub_tool_result(result: Any, vault_root: Path) -> tuple[Any, bool]:
    """Scan a FastMCP `ToolResult`'s TEXT blocks only.

    `op_get_video_frames` returns JPEG bytes in image blocks beside its text
    block. Entropy-scanning base64 image data would both blow the latency
    budget and false-positive on every frame, so image content is passed
    through untouched and never inspected (design D1).
    """
    blocked = False
    for block in getattr(result, "content", ()) or ():
        if getattr(block, "type", None) != "text":
            continue
        cleaned, hit = scrubber.scrub_json_text(getattr(block, "text", "") or "")
        if hit:
            blocked = True
            try:
                block.text = cleaned
            except (AttributeError, ValueError):  # pragma: no cover - frozen model
                object.__setattr__(block, "text", cleaned)
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        cleaned_structured, hit = scrubber.scrub_value(structured)
        if hit:
            blocked = True
            try:
                result.structured_content = cleaned_structured
            except (AttributeError, ValueError):  # pragma: no cover
                object.__setattr__(result, "structured_content", cleaned_structured)
    return result, blocked


def is_vault_root(value: Any) -> bool:
    """True when `value` is a filesystem path.

    Every real surface injects the vault root as a command's first positional
    argument (`commands._SPEC`), so this is a structural check on that
    contract, not a defensive shrug: a non-path first argument means the call
    is not vault-scoped and has no content to filter.
    """
    return isinstance(value, (str, os.PathLike))


def _bind_current_parent(
    vault_root: Path, *, path: str, content_hash: str | None, expected_ref: str | None = None,
    any_bytes: bool = False,
) -> tuple[str, str] | None:
    """Bind a current stable parent ref only after its exact guarded bytes prove it.

    With `any_bytes`, any current bytes that carry `expected_ref` prove it, and `content_hash` is None.
    """
    if not isinstance(path, str) or not (
            isinstance(content_hash, str) or any_bytes and content_hash is None and isinstance(expected_ref, str)):
        return None
    try:
        source, guard = vault.read_guarded_text(vault_root, vault_root / path)
        reference = memory_refs.ref_from_markdown(source)
        if (reference is None or expected_ref is not None and reference != expected_ref
                or content_hash is not None and vault.content_hash(source) != content_hash):
            return None
        guard.recheck(vault_root)
    except (OSError, ValueError):
        return None
    return reference, path


def _at_release_boundary(function: Callable[..., Any]) -> Callable[..., Any]:
    """Read host configuration afresh for each terminal filter.

    Reset the body's memo before opening one for this pass. Reuse placement and
    connector configuration within the pass, without inheriting an earlier
    release decision. Live evidence checks remain outside the resolution memo.
    """

    @functools.wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with state_paths.outside_resolution_scope(), state_paths.resolution_scope():
            return function(*args, **kwargs)

    return wrapped



def _access_config_absent(root: Path) -> bool:
    """Only an absent directory entry proves no access configuration."""
    try:
        access.access_config_path(root).lstat()
    except FileNotFoundError:
        return True
    return False


def _name_committed_file_item(
    root: Path, result: dict[str, Any], path: str, version: str,
) -> dict[str, Any]:
    """Use the exact ordinary file image when the vault has no access configuration."""
    from .. import document_containers, record_formats, runtime_resources

    # Leave the delivery reserve alone. The held file open and guard recheck do not retry.
    budget = request_budget.current()
    delay = min(0.1, budget.remaining() - request_budget.DELIVERY_RESERVE_SECONDS) if budget else 0.1
    check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=delay))
    try:
        with request_budget.checking(check):
            check()
            if (not _access_config_absent(root)
                    or reserved_paths.classify_logical(path).disposition != reserved_paths.PathDisposition.ORDINARY
                    or raw_protection.marked(path) or document_containers.in_payload_tree(path)):
                return result
            raw, guard = vault._read_bounded_guarded_snapshot(root, path, record_formats._MAX_ITEM_BYTES)
            if guard.expected_content_hash != version:
                return result
            with runtime_resources.parser_preparation(
                len(raw), limit_bytes=record_formats._MAX_ITEM_BYTES, check=check,
            ) as preparation:
                # Charge the same logical Markdown header that the page parser will see.
                preparation.hold(raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
                page = find_corpus._parse_page_after_checkpoint(
                    root / path, 0, root, content=raw, resolved_relative=path,
                )
            if page is None or not page.frontmatter_valid or "container_member" in page.frontmatter:
                return result
            if any(bridges.parse_bridge_frontmatter(page.frontmatter)):
                return result
            named = _name_receipt_title(result, path, page.title)
            guard.recheck(root)
            check()
            return named if _access_config_absent(root) else result
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - optional prose cannot refuse a commit
        return result


def _name_receipt_title(result: dict[str, Any], path: str, title: str | None) -> dict[str, Any]:
    """Replace the one subject of the summary and preserve the receipt fields."""
    if path and isinstance(title, str) and title.strip():
        return _rename_receipt_subject(result, [path], f" -> {title}")
    return result


def _rename_receipt_subject(result: dict[str, Any], paths: Sequence[str], subject: str) -> dict[str, Any]:
    """Put `subject` where the summary names `paths`, keeping the verb before it and the store name after it."""
    from ..mutation_terminal import _lead

    summary = result.get("user_summary")
    if isinstance(summary, str) and paths:
        head, separator, tail = summary.partition(_lead("", paths))
        if separator:
            return {**result, "user_summary": f"{head}{subject}{tail}"}
    return result


def _name_committed_store_row(writer: Any, payload: Mapping[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Name a store-backed Records write by its row and its collection, the way a person recognises them.

    The summary was built from the pages the write touched, which for a summary collection are the
    collection page and its rendered views. The receipt keeps those in `paths`. The row's label and the
    collection's title come from the caller's own governed read; where either cannot be read or proved,
    the sentence says "a row" and leaves out the collection rather than state what was not released.
    A collection the store does not hold keeps its summary, so a file collection is named by its file.
    """
    from ..collection_store import receipt_names

    paths, collection, key = payload.get("paths"), result.get("collection_id"), result.get("item_key")
    if (not isinstance(result.get("user_summary"), str) or not isinstance(paths, list) or not paths
            or not all(isinstance(path, str) for path in paths)
            or not isinstance(collection, str) or not isinstance(key, str)):
        return result
    version = result.get("after_item_hash")
    owned, title, label = False, None, None
    try:
        owned = receipt_names.owns(writer, collection)
        if owned:
            title, label = receipt_names.receipt_names(
                writer, collection, key, version if isinstance(version, str) else None)
    except Exception as error:  # noqa: BLE001 - optional prose cannot refuse a commit
        log.warning("receipt names unreadable for collection %s: %s", collection, type(error).__name__)
    if not owned:
        return result
    return _rename_receipt_subject(result, paths, f" {label or 'a row'}" + (f" in {title}" if title else ""))


@_at_release_boundary
def postfilter(
    command_name: str,
    result: Any,
    vault_root: Path,
    *,
    request_kwargs: Mapping[str, Any] | None = None,
    checkpoint: request_budget.ReadCheckpoint | None = None,
    reprove_aggregate: bool = False,
) -> Any:
    """Release a whole result under an optional request-owned allowance."""
    with request_budget.checking(checkpoint), (
        policy_module.outside_request_policy_snapshot() if reprove_aggregate else nullcontext()
    ):
        request_budget.checkpoint()
        value = _postfilter(command_name, result, vault_root, request_kwargs=request_kwargs)
        read_door.left_filtered(result, value)
        if command_name == "record_memory":
            from ..record_governance import finish_query_fragment

            value = finish_query_fragment(value)
            from ..source_refresh import attach_coverage

            # A connected collection's coverage joins the reply only now, after its sealed bytes were released.
            value = attach_coverage(value)
        if command_name in {"record_memory", "plan_memory"}:
            from ..save_rebuild import with_notice

            value = with_notice(vault_root, command_name, (request_kwargs or {}).get("action"), value)
        request_budget.checkpoint()
        if reprove_aggregate:
            # Filtering cannot remove a withheld page's contribution from aggregate counts.
            with state_paths.outside_resolution_scope(), state_paths.resolution_scope():
                refusal = owner_only_aggregate(vault_root, checkpoint=checkpoint)
            request_budget.checkpoint()
            if refusal is not None:
                return refusal
        return value


def _record_served_activation(
    vault_root: Path, packet: dict[str, Any], request_kwargs: Mapping[str, Any] | None,
) -> None:
    from .. import context_views, served_context

    with call_spans.span("working_set.served_context"):
        served_context.finalize(
            vault_root, packet, session=(request_kwargs or {}).get("session"),
            purpose=(request_kwargs or {}).get("purpose"),
        )
    if "map" in packet and isinstance(packet.get("budget"), dict):
        packet["budget"]["serialized_chars"] = context_views.serialized_chars(packet)


def finish_profile_activation(
    vault_root: Path, packet: Any, *,
    request_kwargs: Mapping[str, Any] | None = None, failure: BaseException | None = None,
) -> Any:
    """Finish a fitted activation after the dispatcher re-proves ownership."""
    vault_root = Path(vault_root)
    invocation = invocation_served()
    release = invocation.pop((_PROFILE_FIT_SOURCE, vault_root), None) if invocation is not None else None
    if release is None:
        return packet
    queue = recall_delivery.holding()
    if queue is not None and failure is not None:
        queue.drop(failure)
        return packet
    try:
        if failure is not None or not isinstance(packet, dict) or packet.get("abstained"):
            if queue is not None:
                queue.withhold()
            return packet
        if not _current_unrestricted_source_access(vault_root, purpose=release.purpose):
            from .. import activation_result, working_set

            if queue is not None:
                queue.withhold()
            packet = working_set.abstained_packet(
                reason=activation_result.WITHHELD, max_chars=packet["budget"]["limit_chars"], generation={},
            )
            return packet
        for deliver in release.deliveries:
            deliver(packet)
        _record_served_activation(vault_root, packet, request_kwargs)
        return packet
    except BaseException as error:
        failure = error
        raise
    finally:
        if release.observe is not None:
            release.observe(packet if failure is None else None, failure)


def _postfilter(
    command_name: str,
    result: Any,
    vault_root: Path,
    *,
    request_kwargs: Mapping[str, Any] | None = None,
) -> Any:
    """The terminal egress filter: always-on scrubber + withheld cross-check.

    Called from `writer_lease.invoke_command` — the ONE dispatcher shared by
    MCP, REST, hosted, and CLI, which is why `bind_vault` (MCP-only) is not
    the site: the `EVERMATTER_RETRIEVE_INJECT` hook reaches memory over
    REST-then-CLI, both of which skip `bind_vault`.

    `request_kwargs` are the arguments the command was called with. A derived
    view is decided under the `purpose` they declare, the one its compile used.

    Idempotent: running it twice over the same result is a no-op, because a
    replaced credential is already `NOTICE` text and matches nothing.
    """
    if result is None:
        return None
    inventory_projection = result if command_name == "inspect_captured_sources" and isinstance(result, dict) else None
    preview_pages = result["pages"] if isinstance(result, RelocationPreview) else None
    capture_attempt = command_name in {"reserve_source_capture", "settle_source_capture", "erase_captured_source"} or (command_name == "capture_source" and (request_kwargs or {}).get("capture_reservation") is not None)
    if inventory_projection is not None or capture_attempt or command_name == "inspect_capture_erasure_policy":
        from ..source_capture import require_authority

        # Reuse whole-namespace authority at release; revocation cannot become a partial identity leak.
        require_authority(Path(vault_root))
    evidence_projection = (
        result if isinstance(result, dict) and "evidence_version" in result else None
    )
    # This operation and response marker are fixed by the episode wire contract.
    material_projection = (
        result if command_name == "episode_memory" and isinstance(result, dict)
        and result.get("operation") == "episode_material"
        and (request_kwargs or {}).get("action") == "material" else None
    )
    issuance_context = scrubber._issuance_projection_context(result)
    if issuance_context is not None:
        # `rotate` has already invalidated the request's prior credential by
        # the time terminal filtering runs. Re-entering the ordinary artifact
        # gate would revalidate that stale context and swallow the one-time
        # replacement. The sealed issuance projection was created only after
        # exact lifecycle-shape validation and still runs the non-disableable
        # terminal scrubber over every non-bearer field here.
        cleaned, blocked = scrubber._scrub_issuance_projection(
            result,
            issuance_context,
        )
        if blocked:
            _record_credential_block()
        return cleaned
    vault_root = Path(vault_root)
    parent_binding = None
    # The guarded read returns a page's revision history as `read_memory` does, under the same binding.
    if (command_name in {"read_memory", "read_guarded_note"} and isinstance(result, Mapping)
            and ("unit_ref" in result or "revision_history" in result)):
        parent = result if "path" in result else result.get("parent")
        if isinstance(parent, Mapping) and memory_refs.parse_memory_ref(parent.get("ref")) is not None:
            parent_binding = _bind_current_parent(
                vault_root, path=parent.get("path"), content_hash=parent.get("content_hash"),
                expected_ref=parent["ref"],
            )
        if parent_binding is None and "revision_history" in result:
            result = dict(result)
            result.pop("revision_history")
    # A write reply names the unit it added or removed together with the page `path` and that page's
    # `after_hash`. The binding holds only when the page's current bytes match that hash, so no
    # other field of the reply is a precondition.
    if (parent_binding is None and isinstance(result, Mapping)
            and ("unit_ref" in result or "removed_unit_ref" in result)):
        parent_binding = _bind_current_parent(
            vault_root, path=result.get("path"), content_hash=result.get("after_hash"),
        )
    # A supersede reply names its predecessor by `old_path` and by `old_ref`. Read as a path, the ref names
    # no file, which a read view or a connector ceiling refuses, so it is decided as the page it is bound to.
    if parent_binding is None and isinstance(result, Mapping) and isinstance(result.get("old_ref"), str):
        parent_binding = _bind_current_parent(
            vault_root, path=result.get("old_path"), content_hash=None, expected_ref=result["old_ref"],
            any_bytes=True,
        )
    view_purpose = None
    if command_name == "read_memory" and isinstance(result, Mapping):
        from .. import context_views

        if isinstance(result.get("ref"), str) and context_views.parse_view_ref(result["ref"]) is not None:
            view_purpose = (request_kwargs or {}).get("purpose")
            result = guard_view_response(vault_root, result, purpose=view_purpose)
    # nosemgrep: ep-word-set -- These dispatcher operations have fixed display-bearing response envelopes.
    if command_name in {"activate_context", "find", "ask_memory", "read_memory"} and isinstance(result, Mapping):
        result = _project_result_displays(vault_root, result, (request_kwargs or {}).get("purpose"))
    from ..capabilities import current_active_surface

    surface = current_active_surface()
    mcp = surface is not None and surface.surface == "mcp"
    collection_command = command_name in {"record_memory", "plan_memory"}
    artifact_scan_demand = _ArtifactScanDemand()
    answer = result
    view = None
    if caller_restricted(vault_root, purpose=(request_kwargs or {}).get("purpose")):
        view = _view_gate(vault_root, principal=None, purpose=(request_kwargs or {}).get("purpose"))
        result = _with_unseen_paths_marked(
            result, view, own_rows=command_name in _ROW_COMMANDS, plans_moves=command_name == "maintain_memory")
    # Fixed phase labels, timing only: the cross-check, the artifact gate (its
    # own `egress.artifact_gate`) and the scrub.
    with call_spans.span("egress.cross_check"):
        result = _withheld_cross_check(
            command_name, vault_root, result, purpose=view_purpose,
            _artifact_scan_demand=artifact_scan_demand,
            _current_parent_binding=parent_binding, _item_receipt=mcp and collection_command,
        )
    if view is not None and _answers_from_stored_plan(command_name, request_kwargs):
        result = _with_plan_places_marked(vault_root, result, view, request_kwargs or {})
    result = _with_sent_echoed(answer, result, command_name, request_kwargs)
    from ..collection_store import governance as canonical_governance

    metadata_evidence = canonical_governance._metadata_evidence(result)
    title_projection = result if getattr(metadata_evidence, "title_lookup", None) is not None else None
    # Free text and nested resource/prompt strings have no structural entry
    # for the cross-check to drop. Resolve those only after structural paths
    # have been removed. A restricted caller's answer is read whole, whatever the
    # command: it names no page withheld from the caller, and a link to one reads
    # as a link to no page does. The owner reads it as the page decision released it.
    scan_all = command_name in {"continue_adoption", "adoption_run", "adoption_runs", "adoption_studio"}
    if caller_restricted(vault_root, purpose=(request_kwargs or {}).get("purpose")):
        result = _gate_whole_answer(
            command_name, vault_root, result, purpose=(request_kwargs or {}).get("purpose"), request_kwargs=request_kwargs,
            operation_text=scan_all)
    elif (scan_all or isinstance(result, str) or not artifact_scan_demand.complete
            or artifact_scan_demand.required):
        result = gate_artifact_references(vault_root, result, scan_all=scan_all)
    if hasattr(result, "content") and hasattr(result, "structured_content"):
        with call_spans.span("egress.scrub"):
            cleaned, blocked = _scrub_tool_result(result, vault_root)
        if blocked:
            _record_credential_block()
        return cleaned
    if mcp and command_name == "episode_memory" and isinstance(result, dict):
        # Episodes reuse the already released Source.
        source = result.get("source")
        if isinstance(source, Mapping) and isinstance(source.get("path"), str):
            result = _name_receipt_title(result, source["path"], source.get("title"))
    with call_spans.span("egress.scrub"):
        cleaned, blocked = scrubber.scrub_value(result)
    if blocked:
        _record_credential_block()
    if isinstance(cleaned, dict) and "relevant_due_refs" in cleaned:
        from .. import due_state

        # Filtering may remove a source while leaving its general anchor intact.
        cleaned = due_state.filter_relevant_refs(cleaned)
    # A material version requires an unchanged requested page or exact unit.
    # Later filtering can turn that response into a projection; keep its
    # canonical hash, but withdraw the binding without scanning unreturned text.
    if (
        evidence_projection is not None
        and isinstance(cleaned, dict)
        and cleaned != evidence_projection
    ):
        cleaned.pop("evidence_version", None)
    if command_name == "activate_context" and isinstance(cleaned, dict):
        if "agenda" in cleaned:
            # Moved first here so that the moves below leave it third: the day's commitments are read right after the
            # person's own positions and the rules in force, ahead of every other block.
            cleaned = {"agenda": cleaned.pop("agenda"), **cleaned}
        if "standing_rules" in cleaned:
            # Read before the leads, as `positions` is, and right after it: a rule that settles the turn must be read
            # before the leads that would reopen it.
            cleaned = {"standing_rules": cleaned.pop("standing_rules"), **cleaned}
        if "positions" in cleaned:
            # The block leads the response. Real-model replays of two incident conversations, on a leading yes/no
            # question that presupposes a default cause: mid-packet, the block was passed over, and last it opened
            # the first answer in 1 of 8 replays. First, every first answer opened with the person's position
            # (4 of 4), with no "Yes" before it. Do not move it back to the end or the middle.
            cleaned = {"positions": cleaned.pop("positions"), **cleaned}
        if _profile_fit_release(vault_root) is None:
            _record_served_activation(vault_root, cleaned, request_kwargs)
    if material_projection is not None and isinstance(cleaned, dict):
        from ..episode_recovery import EpisodeInputOwner

        cleaned = EpisodeInputOwner(vault_root).release_material(material_projection, cleaned)
    if inventory_projection is not None and isinstance(cleaned, dict) and cleaned != inventory_projection:
        cleaned = {**cleaned, "state": "partial", "complete": False, "next_cursor": None,
                   "summary": "Captured Source inventory is incomplete after release filtering."}
    from .. import origin_bindings

    cleaned = origin_bindings.release_origin_response(vault_root, cleaned)
    # Terminal release can remove a diff row or scrub a line after the preview has counted its pages.
    if (preview_pages is not None and isinstance(cleaned, dict)
            and cleaned.get("pages_complete") is True and cleaned.get("pages") != preview_pages):
        cleaned["pages_complete"] = False
    if title_projection is not None:
        from ..collection_store import title_lookup

        if cleaned != title_projection or title_lookup.release_expired():
            return title_lookup.unavailable("QUERY_RELEASE_CHANGED")
    cleaned = _with_kept_text(command_name, vault_root, cleaned, request_kwargs or {})
    # Status added below is not release-filtered content, so it comes after the title projection comparison.
    cleaned = _release_pending_write_refs(command_name, vault_root, cleaned, request_kwargs or {})
    if command_name == "activate_context":
        from ..write_intake import with_unsettled_writes

        # A recall reply names the caller's saves that are not confirmed, as a save reply does.
        cleaned = with_unsettled_writes(vault_root, cleaned, recall=True)
    return (canonical_governance._seal_metadata_projection(cleaned, metadata_evidence)
            if metadata_evidence is not None else cleaned)


def _with_kept_text(command: str, vault_root: Path, result: Any, arguments: Mapping[str, Any]) -> Any:
    """A page read's reply about a page that keeps a text on request (`kept_secrets`).

    Every reader gives such a page an empty body, so the reply that comes here holds no text. It is put in here, after
    the scrubber, for one command and one caller: `read_memory` of the page itself, by a caller without any
    restriction that is not ChatGPT. That caller's other reads of the page say where the text is. A restricted caller
    and ChatGPT get the page's title and reference. A read that another command makes inside itself passes no `path`,
    so it gets no text.
    """
    # nosemgrep: ep-word-set -- fixed tool names: the two commands whose reply is a page read.
    if command not in {"read_memory", "get"} or not isinstance(result, dict):
        return result
    path, frontmatter = result.get("path"), result.get("frontmatter")
    if not isinstance(path, str) or not kept_secrets.marked(path, frontmatter):
        return result
    if caller_restricted(vault_root) or kept_secrets.chatgpt_calls():
        return kept_secrets.title_only(result)
    if "body" not in result:
        return result
    if command == "read_memory" and "path" in arguments and "content_hash" in result:
        try:
            data = reserved_paths.read_generic_bytes(
                vault_root, reserved_paths.resolve_physical_relative(vault_root, path), physical=True,
                retries=reserved_paths.FLOOR_READ_RETRIES,
            ).data
        except (OSError, reserved_paths.ReservedPathLeafError):
            data = None
        # A page that was rewritten since the read is not the page that the reply describes.
        if data is not None and hashlib.sha256(data).hexdigest() == result["content_hash"]:
            return kept_secrets.with_text(result, data.decode("utf-8"))
        return {**result, "body": "", "note": "The page changed during this read. Read it again."}
    return {**result, "note": kept_secrets.WITHHELD_NOTE}


def _release_pending_write_refs(command, vault_root, result, arguments):
    """Append scoped status at release without adding proposed content to the read."""
    # nosemgrep: ep-word-set -- fixed tool names in the read protocol.
    if command not in {"ask_memory", "activate_context", "read_memory"} or not isinstance(result, dict):
        return result
    refs = arguments.get("pending_write_refs")
    direct = False
    if command == "read_memory":
        from ..write_intake import NAMESPACE

        path = arguments.get("path")
        if context_refs.parse_ref(path, NAMESPACE) is not None:
            refs, direct = [path], True
    if refs is None:
        return result
    from ..write_intake import MODE, pending_refs

    pending = pending_refs(vault_root, refs, principal=effective_principal())
    result = {**result, "pending_write_refs": pending}
    if direct:
        from .. import capabilities

        # The read reports only waiting saves, so every summary names the receipt route that gives the outcome.
        # Each summary is the same for every ref in its state, so the reply differs only where the status does.
        route = capabilities.active_call_text("review_memory", {"mode": MODE})
        if pending is None:
            summary = (f"Evermatter could not read whether this save is still waiting. "
                       f"Check it with {route} and this ref.")
        elif pending:
            summary = f"Evermatter accepted this save and it is still waiting. Check its outcome with {route} and this ref."
        else:
            # Not waiting is not landed: a settled save also leaves the list, so this read cannot confirm either way.
            summary = (f"No save of yours is waiting under this ref, so this read cannot confirm whether it landed. "
                       f"Check it with {route} and this ref.")
        result["user_summary"] = summary
    return result


#: An error's human-readable payload, wherever the codebase parks it —
#: `OpError.message`/`.remediation`, `memory_refs.ReferenceError.reason`.
#: `code` is deliberately absent: a stable error code is the contract a client
#: branches on, and it names no vault item.
_ERROR_TEXT_ATTRIBUTES = ("message", "reason", "remediation")


#: A writer can cut a long name in its refusal. So many characters of a name still tell it from the text around it.
_CUT_NAME_CHARS = 48


def _rewrite_error_attribute(error: BaseException, name: str, value: Any) -> None:
    """Rewrite in place so the exception keeps its type, code and traceback.

    Rebuilding an arbitrary exception is not possible in general — signatures
    differ, and `memory_refs.ReferenceError` is a frozen dataclass — so the
    payload is replaced on the object that is already travelling.
    """
    try:
        setattr(error, name, value)
    except (AttributeError, TypeError, ValueError):
        try:  # frozen dataclass exceptions
            object.__setattr__(error, name, value)
        except (AttributeError, TypeError, ValueError):  # pragma: no cover
            pass


def name_marker(names: Collection[str], kept: Collection[str] = ()) -> Callable[[Any], Any]:
    """Puts the marker over each of `names` in every text of a value, and gives back the same object when it holds none.

    `names` are link targets that this caller reads as the marker. A whole link goes, its label too, as in a page. A
    bare name goes where a text spells it alike, or cuts it short, and where a value is nothing but it or its label.
    Keys stay, and so does a name inside one of `kept`, the paths of a plan's own pages: the release boundary judges
    a path.
    """
    forms: set[str] = set()
    labels: set[str] = set()
    for name in names:
        inner = name.strip().removeprefix("!").removeprefix("[[").removesuffix("]]")
        target, _, label = inner.partition("|")
        labels.add(label.strip().casefold())
        for form in (inner, target, target.split("#", 1)[0]):
            form = form.rstrip("\\ ").strip().removesuffix(obsidian_links.MARKDOWN_SUFFIX)
            forms |= {form, repr(form)[1:-1], json.dumps(form)[1:-1]} if form else set()
    if not forms:
        return lambda value: value
    alone = (labels | {form.casefold() for form in forms}) - {""}
    longest_first = sorted(forms, key=lambda form: (-len(form), form))
    # A link that a text cuts before its end goes up to the end of the line.
    link = rf"(?i:!?\[\[\s*(?:{'|'.join(map(re.escape, longest_first))})(?:\.md)?\s*(?:[|#\\][^\n]*?)?(?:\]\]|$))"
    own = "|".join(re.escape(path.removesuffix(obsidian_links.MARKDOWN_SUFFIX)) for path in kept if path) or r"(?!)"
    whole = [rf"(?<!\w){re.escape(form)}(?:\.md)?(?!\w)" for form in longest_first]
    cut = [rf"(?<!\w){re.escape(form[:_CUT_NAME_CHARS])}[^\n]*?(?:…|\.\.\.)"
           for form in longest_first if len(form) > _CUT_NAME_CHARS]
    pattern = re.compile("|".join((link, f"(?P<own>{own})", *whole, *cut)), re.MULTILINE)

    def marked(value: Any) -> Any:
        if isinstance(value, str):
            if value.strip().casefold() in alone:
                return UNAVAILABLE_REFERENCE
            return pattern.sub(lambda found: found["own"] or UNAVAILABLE_REFERENCE, value)
        if isinstance(value, Mapping):
            shown = {key: marked(item) for key, item in value.items()}
        elif type(value) in (list, tuple, set, frozenset):
            shown = type(value)(map(marked, value))
        elif is_dataclass(value) and not isinstance(value, (type, BaseException)):
            shown = copy.copy(value)
            for item in fields(value):
                object.__setattr__(shown, item.name, marked(getattr(value, item.name)))
        else:
            return value
        return value if shown == value else shown

    return marked


def mark_names_in_error(error: BaseException, marked: Callable[[Any], Any]) -> None:
    """Change every text of `error` and of each error below it as a `name_marker` does, in place. Codes stay."""
    below, seen = [error], set()
    while below:
        link = below.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        below += [link.__cause__, link.__context__]
        slots = {name for kind in type(link).__mro__ for name in vars(kind).get("__slots__", ())}
        code = getattr(link, "code", None)
        for name in {"args", *vars(link), *slots} - {"code"}:
            value = getattr(link, name, None)
            shown = tuple(arg if arg == code else marked(arg) for arg in value) if name == "args" else marked(value)
            if shown is not value and shown != value:
                _rewrite_error_attribute(link, name, shown)


def _answered_errors(error: BaseException) -> Iterator[BaseException]:
    """`error`, and each error below it that `cli_ops.semantic_validation_error_dict` can answer with, or whose
    findings `agent_refusal` can."""
    yield error
    seen = {id(error)}
    while (error := error.__cause__ or error.__context__) is not None and id(error) not in seen:
        seen.add(id(error))
        if callable(getattr(error, "as_semantic_validation_error", None)) or getattr(error, "validation_findings", None):
            yield error


def _caller_supplied_references(
    command_name: str, kwargs: Mapping[str, Any] | None
) -> frozenset[str]:
    """Canonical keys for every reference the CALLER put in the request.

    See `postfilter_error` for why these must survive filtering verbatim. Only
    the paths and refs inside the arguments that the dispatched command declares
    as path roles (`reserved_paths.path_roles_for_command`) seed the set, never
    every kwarg and never a free-text field of a declared argument.

    Walking all kwargs looks harmless — each value is caller-supplied, which is
    the whole safety argument — but it hands the caller a de-anonymisation
    channel: put a known path in any free-text field (`why`, `intent`, `title`,
    `query`) and a redacted collision list stops rendering it as `[unavailable]`,
    revealing WHICH slot that path occupies. A list-shaped field turns that from
    one probe per candidate into one probe per thousand. Seeding from the
    command's own reference arguments keeps the justification ("the caller named
    this AS a reference") and removes the channel.
    """
    if not kwargs:
        return frozenset()
    out: set[str] = set()
    for role in reserved_paths.path_roles_for_command(command_name):
        if role.argument not in kwargs:
            continue
        for value in reserved_paths.reference_values(role, kwargs[role.argument]):
            canonical = _canonical_reference(value)
            if canonical is not None:
                out.add(canonical[0])
                # Mirror `_withheld_keys`: a supplied `Notes/x.md` and a
                # volunteered `<managed root>/Notes/x.md` are the same item.
                stripped = _kb_stripped(canonical[0])
                if stripped:
                    out.add(stripped)
    return frozenset(out)


@_at_release_boundary
def postfilter_error(
    command_name: str,
    error: BaseException,
    vault_root: Path,
    *,
    request_kwargs: Mapping[str, Any] | None = None,
    released: Iterable[str] = (),
) -> BaseException:
    """The terminal egress filter applied to a RAISED payload.

    `postfilter` guards the value a command returns; this guards the value it
    raises. Both leave through `writer_lease.invoke_command`, the ONE
    dispatcher shared by MCP, REST, hosted and CLI, and an error that names a
    withheld item is exactly the disclosure a result naming one would be —
    `AMBIGUOUS_REFERENCE` embedding the colliding vault paths proved the class
    reachable rather than theoretical.

    THE CALLER'S OWN REFERENCES ARE EXEMPT, and that exemption is what makes
    this filter safe rather than actively harmful. Redaction here works by
    SUBSTITUTION — a withheld reference becomes `[unavailable]`. That is correct
    for a result payload, where the marker sits inside content the caller was
    already entitled to receive. It is catastrophic for an error whose entire
    payload IS a path the caller just sent, because then the substitution is
    itself the answer: `NOT_FOUND: ... [unavailable]` means "exists, restricted"
    while `NOT_FOUND: ... <your path>` means "does not exist". That is a clean
    binary existence oracle over the whole vault, probeable with a guessed
    slug, and it is strictly worse than emitting the path — which the caller
    supplied and therefore already knows.

    So: a reference the caller put in the request is echoed back untouched, and
    everything else is redacted. The invariant is that an error's text stays a
    pure function of the caller's own input. Anything else is a distinguishable
    state, and a distinguishable state is a disclosure.

    An error carries free text and nothing structural for the entry filter to
    drop, so the artifact gate scans every string (the `scan_all` shape) and
    the always-on scrubber runs exactly as it does for results. The gate's own
    empty-policy short circuit keeps an ungoverned vault's text byte-identical.

    `released` holds paths whose release the caller has just proven and recorded
    itself. The gate cannot find the files of a collection that is still being
    created.

    A surface answers with the semantic refusal that the error was raised from,
    so each such refusal below it is filtered too.

    Mutates in place and returns the same object, so the caller re-raises with
    its original type, error code and traceback intact.
    """
    # Only a fixed internal type contains no content that needs reference scanning. The class must declare
    # it itself, so a subclass that adds content to a fixed terminal is scanned unless it declares it too.
    answered = [link for link in _answered_errors(error) if vars(type(link)).get("fixed_terminal") is not True]
    if not answered:
        return error
    vault_root = Path(vault_root)
    # A file name in any argument is the caller's own word. The error shows it whether or not a file has it.
    own_words = frozenset(
        name for text in _strings(request_kwargs or {}) for name in _BARE_FILE_NAME.findall(text)
    ) if caller_restricted(vault_root) else frozenset()
    gate = _ArtifactReferenceGate(
        vault_root,
        principal=None,
        purpose=None,
        exempt=_caller_supplied_references(command_name, request_kwargs) | _reference_keys(frozenset(released) | own_words),
        # A restricted caller cannot tell a page that is withheld from one that is absent here either.
        by_view=True,
        operation_text=True,
    )
    if gate.judges_view():
        named = [text for text in _strings(request_kwargs or {})
                 if text.lower().endswith(obsidian_links.MARKDOWN_SUFFIX) and "\n" not in text]
        with decide_without_receipt(vault_root):  # The command recorded its own decision on the page that it refused.
            named = [path for path in named if gate._seen((path,))]
        gate.read_pages(named)
    planned = _unseen_plan_places(vault_root, request_kwargs or {}, gate) if (
        gate.judges_view() and _answers_from_stored_plan(command_name, request_kwargs)) else []
    blocked = False

    def _clean(value: Any) -> Any:
        nonlocal blocked
        value = _without_places(value, planned, gate)
        # The same fixed labels as `postfilter`, aggregated across values.
        with call_spans.span("egress.artifact_gate"):
            cleaned = gate.gate_payload(value, scan_strings=True)
        with call_spans.span("egress.scrub"):
            cleaned, hit = scrubber.scrub_value(cleaned)
        blocked = blocked or hit
        return cleaned

    for link in answered:
        code = getattr(link, "code", None)
        args = tuple(link.args or ())
        if args:
            rewritten = tuple(arg if arg == code else _clean(arg) for arg in args)
            if rewritten != args:
                _rewrite_error_attribute(link, "args", rewritten)
        for name in (*_ERROR_TEXT_ATTRIBUTES, "details"):
            value = getattr(link, name, None)
            if value is None or value == code:
                continue
            cleaned = _clean(value)
            if cleaned != value:
                _rewrite_error_attribute(link, name, cleaned)
        if findings := getattr(link, "validation_findings", None):
            shown = tuple(replace(item, detail=_clean(item.detail), remediation=_clean(item.remediation))
                          for item in findings)
            if shown != findings:
                _rewrite_error_attribute(link, "validation_findings", shown)
    if blocked:
        _record_credential_block()
    return error


# ---------------------------------------------------------------------------
# Startup assertion (D3 risk mitigation)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Structural projector coverage (H7)
# ---------------------------------------------------------------------------
#
# DEFAULT-DENY, DERIVED FROM THE REGISTRY. Every command is assumed to return
# vault content — and therefore to require a registered projector — unless it
# appears on the small opt-out below. A hand-maintained "these are the content
# commands" list is what let `fetch` and eight structure surfaces ship
# ungated: nobody remembers to add a new command to a list they did not know
# existed. Inverting the default makes a new command fail this check ON THE
# DAY IT IS ADDED, which is the only version of this backstop that works.
#
# To opt a command out, it must be genuinely metadata-only: it may report
# counts, health, capability, or scheduling state, but it must never name a
# vault path, title, excerpt, or body.
_METADATA_ONLY_COMMANDS: frozenset[str] = frozenset(
    {
        # Server/lease/health state — no vault items named.
        "coordination_status",
        "configure_memory",
        "memory_settings",
        "bootstrap",
        # Reads a public video site and its own disposable captions, never a vault page.
        "search_public_transcripts",
        # Reads one public page and its own disposable replies, never a vault page.
        "read_public_page",
        "connect_memory",
        # Governance inspection returns policy ids/counts only; authoring
        # returns receipt-backed mutation metadata, never vault content.
        "govern_memory",
        # Pure mutations: they act on a path the CALLER already supplied, so
        # they disclose nothing the caller did not already hold.
        "add",
        "note",
        "edit",
        "replace",
        "delete",
        "link",
        "move_file",
        "create_file",
        "append_to_file",
        "create_directory",
        "delete_directory",
        "delete_file",
        "recover_from_trash",
        "reconcile",
        "audit_fix",
        "preserve",
        "remember",
        # The guarded note writes run the note leaves on the path and draft the caller supplied.
        "create_guarded_note",
        "supersede_guarded_note",
        "set_guarded_note_status",
        "capture_source",
        # Attempt receipts require whole-namespace authority at lookup and release.
        "reserve_source_capture",
        "settle_source_capture",
        # Host policy metadata contains no Source content; namespace authority still gates lookup and release.
        "inspect_capture_erasure_policy",
        # Erasure names its target reference and needs whole-namespace authority at lookup and release.
        "erase_captured_source",
        "preserve_evidence",
        "preserve_artifacts",
        "compile_source",
        "observe_memory",
        "replace_memory",
        "edit_memory",
        "manage_memory_file",
        # Owner-only mutation of one ref the caller supplied; a result shows the
        # change to that page only at FULL release.
        "approve_procedure",
        # Owner-only face operations: the leaf refuses every caller without unrestricted
        # content authority before it reads anything, so no path it names is withheld from its caller.
        "manage_faces",
        # Owner-only answers about a recurring voice: the leaf refuses every caller without unrestricted content
        # authority before it changes anything, and its reply names no page.
        "manage_voice_prints",
        # Owner-only pack operations: the leaf refuses every caller without unrestricted content authority before it reads anything.
        "manage_packs",
        "process_media",
        "transfer_artifact",
        "adopt_vault",
        "adoption_studio",
        "triage_memory",
        "dismiss_saves",
        "query_dataset",
        "read_media",
        "list_trash",
        # Control-plane commands: the cell reads no vault for them and only ever
        # answers CLOUD_GATEWAY_REQUIRED, so there is no vault content to project.
        "observe_transfer",
        "transfer_memory",
    }
)


#: Which projector kind each content-returning command serializes through.
#: PER COMMAND, not a global "is the registry intact" check: a command absent
#: from this map is unprojected by definition, so adding a surface without
#: declaring how it renders fails the boot assertion immediately.
#:
#: `structure` covers the listing/review/report surfaces. They emit entries
#: naming vault items rather than item bodies, and their gate is the
#: dispatcher-level `filter_withheld_entries` cross-check.
_COMMAND_PROJECTOR_KIND: dict[str, str] = {
    # Retrieval -> hit / semantic_unit projectors, gated in `op_find`.
    "find": "hit",
    "search": "hit",
    "suggest_links": "hit",
    "suggest_relations": "hit",
    # Direct reads -> page projector, gated by `annotate_page`.
    "get": "page",
    "fetch": "page",
    "review_item_context": "page",
    # Graph -> guarded by `guard_graph_context`.
    "graph_context": "structure",
    "viewer_map": "structure",
    # Media frames -> gated by `release_allows_frames`; the ToolResult walker
    # scans text blocks only and never the image bytes.
    "get_video_frames": "structure",
    # Structure / review / report surfaces -> dispatcher cross-check.
    "attention": "structure",
    "audit": "structure",
    "overview": "structure",
    "inspect_captured_sources": "structure",
    "inspect_name_drift": "structure",
    "inspect_saved_days": "structure",
    "inspect_source_url": "structure",
    "list_directory": "structure",
    "list_inbound_links": "structure",
    "evolution": "structure",
    "propose_compilation": "structure",
    "provenance_report": "structure",
    "query_data": "structure",
    "adopt": "structure",
    "schema_memory": "structure",
    # The action dispatcher routes all content through the typed Records
    # inspection/query/mutation projectors before it returns.
    "record_memory": "structure",
    "plan_memory": "structure",
    # The agenda census serves rows of the owner's collections, as the Records queries do.
    "read_agenda": "structure",
    "session_profile": "structure",
    # The context packet has its own guard (`guard_working_set`, design D7) and
    # the dispatcher cross-check behind it. It is declared `structure` because
    # what it emits is refs and short provenance-bearing excerpts naming vault
    # items, which is exactly what the structure backstop filters.
    "activate_context": "structure",
    "served_context": "structure",
    # `inspect` names the caller's own recap by ref; `record` names the page
    # the caller just wrote. Both go through the dispatcher cross-check.
    "episode_memory": "structure",
}

# Receipt adapters follow the same default-deny registry as serializers.  A
# new mode cannot inherit a command's name and silently skip evidence: it must
# name the reduction that contributes its content-free outcome.
_COMMAND_OUTCOME_ADAPTER: dict[str, str] = {
    **{name: "hits" for name in ("find", "search", "suggest_links", "suggest_relations")},
    **{name: "page" for name in ("get", "fetch", "review_item_context")},
    "graph_context": "graph",
    "viewer_map": "graph",
    "get_video_frames": "frames",
    **{
        name: "structure"
        for name in (
            "attention",
            "audit",
            "overview",
            "list_directory",
            "list_inbound_links",
            "evolution",
            "propose_compilation",
            "provenance_report",
            "query_data",
            "adopt",
        )
    },
    "record_memory": "structure",
    "plan_memory": "structure",
    "read_agenda": "structure",
    "session_profile": "structure",
    "inspect_captured_sources": "structure",
    "inspect_name_drift": "structure",
    "inspect_saved_days": "structure",
    "inspect_source_url": "structure",
    "schema_memory": "structure",
    "activate_context": "structure",
    "served_context": "structure",
    "episode_memory": "structure",
}

# Every content selector declares both evidence collection and tombstone
# suppression.  The values name the concrete gate used by that representation;
# mutation selectors explicitly declare that no content is returned.
_COMMAND_TOMBSTONE_ADAPTER: dict[str, str] = {
    name: adapter for name, adapter in _COMMAND_OUTCOME_ADAPTER.items()
}

_DATA_REPRESENTATION_ADAPTER: dict[str, str] = {
    "rows": "dataset",
    "aggregate": "dataset",
    "profile": "dataset",
}

_SELECTOR_ADAPTERS: dict[tuple[str, str], dict[str, str]] = {
    ("review_memory", "mode"): {
        **dict.fromkeys(
            (
                "attention", "activation", "item", "audit", "dispositions",
                "provenance", "evolution", "compilation", "stale", "contradiction",
                "unprocessed-sources", "relation-debt", "relation-queue", "adoption",
                "upkeep", "plan-progress", "write-advisory-result", "queued-write",
                "procedure_approvals", "held",
            ),
            "structure",
        ),
        "vocabulary": "question-conditional",
    },
    ("approve_procedure", "action"): {
        "approve": "mutation",
        "revoke": "mutation",
        "quarantine": "mutation",
    },
    ("manage_faces", "action"): {
        "status": "structure",
        "set": "mutation",
        "name": "mutation",
        "delete": "mutation",
    },
    ("manage_voice_prints", "action"): {
        "answer": "mutation",
    },
    ("manage_packs", "action"): {
        "list": "structure",
        "preview": "structure",
        "install": "mutation",
        "upgrade": "mutation",
        "disable": "mutation",
        "enable": "mutation",
        "export": "mutation",
    },
    ("configure_memory", "action"): {
        "inspect": "structure",
        "set": "mutation",
        "clear": "mutation",
    },
    ("connect_memory", "operation"): {
        "suggest-links": "structure",
        "suggest-relations": "structure",
        "context": "structure",
        "graph-context": "structure",
        "inbound-links": "structure",
        "resolve-entity": "structure",
        "create-entity": "mutation",
        "accept-relation": "mutation",
        "resolve-relation": "structure",
    },
    ("adopt_vault", "mode"): {
        "scan-only": "structure",
        "save-manifest": "mutation",
        "copy-as-sources": "mutation",
        "compile-selected": "mutation",
    },
    ("adoption_studio", "action"): {
        "start": "mutation",
        "status": "structure",
        "select": "mutation",
        "plan": "mutation",
        "apply": "mutation",
        "file": "mutation",
        "cancel": "mutation",
        "finish": "mutation",
        "work-item": "structure",
        "propose": "mutation",
        "apply-proposal": "mutation",
        "acknowledge": "mutation",
    },
    ("transfer_artifact", "operation"): {
        # An upload prepares a held or saving send of new bytes: a write.
        "upload": "mutation",
        # A download changes no page: it holds the stored original open and returns a handoff whose bytes
        # `release_allows_download` gates, the same gate as the explicit `download` tombstone route.
        "download": "binary",
        # A cancellation releases this session's held uploads; `invocation_writes_outside_writer` keeps it off the lease.
        "cancel": "mutation",
        # A status read returns only the bound session's own record fields.
        "status": "structure",
    },
    ("process_media", "operation"): {
        "process": "mutation",
        "status": "structure",
        "retry": "mutation",
        "reprocess": "mutation",
        "replicate": "mutation",
        "attach-speech": "mutation",
        "rename-speakers": "mutation",
        "attach-readings": "mutation",
    },
    ("observe_memory", "operation"): {
        "add": "mutation",
        "insert": "mutation",
        "update": "mutation",
        # A removal, a claim correction or a relocation with `validate_only` is its preview, which writes nothing.
        "remove": "validation",
        "embed": "validation",
        "move": "validation",
        # "structure-preview": a read that only validates a write; a read-only vault refuses it as it refuses the write.
        "validate": "structure-preview",
        "supersede": "validation",
        "assess": "validation",
    },
    ("maintain_memory", "mode"): {
        "audit": "structure",
        "fix": "dry-run-default",
        "reconcile": "dry-run-opt-in",
        "backfill-ids": "dry-run-default",
        "rewrite-identity": "dry-run-default",
        "rollback-identity": "dry-run-default",
        "capture-metadata": "dry-run-default",
        "convert-originals": "dry-run-default",
        "markdown-originals": "dry-run-default",
        "maintenance-job": "structure",
        "maintenance-job-cancel": "mutation",
        "held-resolve": "mutation",
        "unit-reference-resolve": "mutation",
        "structured-files": "apply-conditional",
        "curation": "mutation",
        "tag-variants": "apply-conditional",
        "path-variants": "dry-run-default",
        "collections-store": "dry-run-default",
        "collections-store-adopt-local": "apply-conditional",
        "collections-store-export": "apply-conditional",
        "collections-cutover": "structure",
    },
    ("manage_memory_file", "operation"): {
        "list": "structure",
        "create": "validation",
        "append": "validation",
        # A move with `validate_only` is its preview, which writes nothing.
        "move": "validation",
        "delete": "mutation",
        "trash-list": "structure",
        "recover": "mutation",
        "reclassify": "mutation",
        "propose-reclassification": "structure",
        "revert-reclassification": "mutation",
        # A classify with `validate_only` is its preview, which writes nothing.
        "classify": "validation",
    },
    ("schema_memory", "operation"): {
        "infer": "save-conditional",
        "validate": "structure",
        "diff": "structure",
        "inventory": "structure",
        "inspect": "structure",
        "resolve": "structure",
        "preview": "structure-preview",
        "save": "mutation",
        "refresh": "mutation",
        "save-entity-types": "mutation",
        "resolve-entity-type": "structure",
        "propose-relation": "structure",
        "save-relations": "mutation",
        "census": "structure",
        # The vocabulary registry contract's read-only proposal.
        "propose": "structure",
        "save-roles": "mutation",
        "save-conventions": "mutation",
        "history": "structure",
        "restore": "mutation",
        # A binding edits one list of the project registry; its preview writes nothing.
        "bind-project": "mutation",
        "unbind-project": "mutation",
        "preview-binding": "structure",
    },
    ("record_memory", "action"): {
        "describe": "structure",
        "validate": "structure-preview",
        "inspect": "structure",
        "create": "mutation",
        "query": "structure",
        "find_title": "structure",
        "append": "mutation",
        "bulk_upsert": "mutation",
        "update": "mutation",
        "retract": "mutation",
        "revise": "mutation",
        "rebaseline": "mutation",
        "discard": "mutation",
        # `import_request.mode` decides: preview and status read, while start
        # and cancel write (import_modes.READ_ONLY_MODES).
        "import": "import-conditional",
        "history": "structure",
        # A refresh writes through its own keyed calls; a delivery writes to the provider, not the vault.
        "refresh_source": "mutation",
        "deliver_list": "mutation",
        # A saved SQL view is written through the ordinary revise.
        "save_view": "mutation",
    },
    ("episode_memory", "action"): {
        "record": "mutation",
        "input": "mutation",
        "material": "structure",
        "inspect": "structure",
        # Typed candidate operations (close-memory-loop 3.3). `candidates`
        # projects identities and outcomes of the caller's own ledger.
        "candidates": "structure",
        # The final coverage pass (4.2): the caller's own receipts and input
        # ref, each release-checked; it writes nothing.
        "coverage": "structure",
        "prepare": "mutation",
        "disposition": "mutation",
        "resume": "mutation",
    },
    ("plan_memory", "action"): {
        "inspect": "structure",
        "validate": "structure-preview",
        "create": "mutation",
        "query": "structure",
        "add": "mutation",
        "update": "mutation",
        "triage": "mutation",
        "revise": "mutation",
        "rebaseline": "mutation",
        "history": "structure",
    },
}

_SELECTOR_TOMBSTONE_ADAPTERS: dict[tuple[str, str], dict[str, str]] = {
    key: {
        value: "not-applicable" if adapter == "mutation" else adapter
        for value, adapter in values.items()
    }
    for key, values in _SELECTOR_ADAPTERS.items()
}

_EXPLICIT_TOMBSTONE_ROUTES: dict[str, str] = {
    "direct-read": "page",
    "download": "binary",
    "frame": "binary",
    "prompt": "artifact-reference",
    "resource": "artifact-reference",
}


def selector_registry() -> dict[tuple[str, str], dict[str, str]]:
    """The one finite selector registry used by lease and egress coverage."""
    return {key: dict(values) for key, values in _SELECTOR_ADAPTERS.items()}


def selector_capability_registry() -> dict[tuple[str, str], dict[str, dict[str, str]]]:
    """Selector-level evidence and tombstone capabilities, default-deny."""
    return {
        key: {
            value: {
                "outcome": adapter,
                "tombstone": _SELECTOR_TOMBSTONE_ADAPTERS.get(key, {}).get(value, ""),
            }
            for value, adapter in values.items()
        }
        for key, values in _SELECTOR_ADAPTERS.items()
    }


def assert_tombstone_coverage() -> None:
    missing: list[str] = []
    for command in _COMMAND_OUTCOME_ADAPTER:
        if not _COMMAND_TOMBSTONE_ADAPTER.get(command):
            missing.append(command)
    for (command, selector), values in _SELECTOR_ADAPTERS.items():
        declared = _SELECTOR_TOMBSTONE_ADAPTERS.get((command, selector), {})
        missing.extend(
            f"{command}.{selector}={value}" for value in values if not declared.get(value)
        )
    missing.extend(
        f"explicit:{route}" for route, adapter in _EXPLICIT_TOMBSTONE_ROUTES.items() if not adapter
    )
    if missing:
        raise RuntimeError(
            "TOMBSTONE_GATE_MISSING: content selectors without tombstone suppression: "
            + ", ".join(sorted(missing))
        )


def selector_for_command(command: str) -> str | None:
    selectors = [selector for name, selector in _SELECTOR_ADAPTERS if name == command]
    if len(selectors) > 1:
        raise RuntimeError(f"RECEIPT_OUTCOME_MISSING: ambiguous selectors for {command}")
    return selectors[0] if selectors else None


def assert_selector_covered(command: str, selector: str, value: str) -> str:
    adapter = _SELECTOR_ADAPTERS.get((command, selector), {}).get(value)
    tombstone_adapter = _SELECTOR_TOMBSTONE_ADAPTERS.get((command, selector), {}).get(value)
    if adapter is None or tombstone_adapter is None:
        raise SelectorCoverageError(
            "RECEIPT_OUTCOME_MISSING: command selector without evidence/tombstone adapters: "
            f"{command}.{selector}={value}"
        )
    return adapter


def data_representation_adapter(representation: str) -> str | None:
    return _DATA_REPRESENTATION_ADAPTER.get(representation)


def assert_data_representation_covered(representation: str) -> None:
    if data_representation_adapter(representation) is None:
        raise RuntimeError(
            "RECEIPT_OUTCOME_MISSING: query_data representation without a receipt adapter: "
            f"{representation}"
        )


def unrecorded_commands(registry: Mapping[str, Any]) -> tuple[str, ...]:
    if not isinstance(registry, Mapping):
        raise TypeError("unrecorded_commands expects a {name: command} mapping")
    return tuple(
        sorted(
            name
            for name in content_returning_commands(registry)
            if name not in _COMMAND_OUTCOME_ADAPTER
        )
    )


def assert_outcomes_registered(registry: Mapping[str, Any]) -> None:
    missing = unrecorded_commands(registry)
    if missing:
        raise RuntimeError(
            "RECEIPT_OUTCOME_MISSING: content-returning commands without a "
            f"receipt outcome adapter: {', '.join(missing)}"
        )


def content_returning_commands(registry: Mapping[str, Any]) -> tuple[str, ...]:
    """Registry-derived: every command that is not explicitly metadata-only."""
    return tuple(sorted(set(registry) - _METADATA_ONLY_COMMANDS))


#: Retained as the opt-out's inverse for callers/tests that want the positive
#: set. Derived, never hand-edited.
_CONTENT_RETURNING_COMMANDS: frozenset[str] = frozenset()


def unprojected_commands(registry: Mapping[str, Any]) -> tuple[str, ...]:
    """Content-returning commands with no usable projector.

    Raises on a non-mapping argument rather than silently intersecting to
    nothing — the previous signature declared a mapping but the test handed it
    a tuple of `Command` objects, so the check passed vacuously for months.
    """
    if not isinstance(registry, Mapping):
        raise TypeError(
            "unprojected_commands expects a {name: command} mapping; got "
            f"{type(registry).__name__}. Passing a sequence of Command objects "
            "silently intersects to nothing and makes this check vacuous."
        )
    kinds = registered_kinds() | {"structure"}
    missing = [
        name
        for name in content_returning_commands(registry)
        if _COMMAND_PROJECTOR_KIND.get(name) not in kinds
    ]
    return tuple(sorted(missing))


def assert_projectors_registered(registry: Mapping[str, Any]) -> None:
    """Boot refusal: the process must not start with incomplete coverage.

    Called from `commands` at import time, so a surface added without a
    projector fails the build rather than shipping a leak.
    """
    missing = unprojected_commands(registry)
    if missing:
        raise RuntimeError(
            "PROJECTOR_MISSING: content-returning commands with no registered "
            f"release projector: {', '.join(missing)}"
        )


# ---------------------------------------------------------------------------
# Alias-layer coverage (P1)
# ---------------------------------------------------------------------------
#
# `assert_projectors_registered` runs over the LEAF registry, and the leaf
# registry is not what a client calls. `browse_memory`, `review_memory` and
# `maintain_memory` are product-facing tool names that appear in
# `PRODUCT_COMMANDS` and NOWHERE in `COMMANDS` — so the leaf check is
# structurally blind to them. Any alias layer that dispatches to leaves is a
# second registry, and a second registry with no coverage guarantee is exactly
# the "someone adds a surface and forgets the gate" hole the leaf check was
# built to close.
#
# The alias rule is the same default-deny, one level up: an alias is covered
# only when it can be shown to reach gated code.


def _leaf_is_covered(name: str) -> bool:
    """A leaf name that the release plane already accounts for."""
    if name in _METADATA_ONLY_COMMANDS:
        return True
    kinds = registered_kinds() | {"structure"}
    return _COMMAND_PROJECTOR_KIND.get(name) in kinds


@functools.lru_cache(maxsize=256)
def _derived_routes_from_source(source: str) -> frozenset[str]:
    tree = ast.parse(textwrap.dedent(source))
    return frozenset(
        node.func.id[len("op_") :]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id.startswith("op_")
    )


def derived_routes(leaf: Any) -> frozenset[str]:
    """Which `op_*` leaves this callable ACTUALLY calls, read from its source.

    N8: alias coverage used to believe a hand-written `routes` tuple, and
    three of those declarations name a leaf the alias never calls —
    `adoption_studio` -> `adopt` most consequentially, because it claimed
    coverage through the very leaf that N1 showed leaking while reaching its
    content by an entirely different path. An annotation cannot be evidence
    of what code does; the code is.

    Deliberately one level deep and syntactic. It answers "does this alias
    demonstrably reach a gated leaf", and anything it cannot see falls back to
    the explicit opt-out rather than to silent coverage — the safe direction.
    """
    try:
        source = inspect.getsource(leaf)
    except (OSError, TypeError):
        return frozenset()
    return _derived_routes_from_source(source)


def unprojected_aliases(
    alias_registry: Mapping[str, Any], leaf_registry: Mapping[str, Any]
) -> tuple[str, ...]:
    """Product-facing aliases that reach no gated leaf.

    An alias is covered when EITHER:

    1. it declares routes and *every* route resolves to a leaf that is itself
       covered (projector-registered, or on the metadata-only opt-out) — the
       strong rule, because it proves the dispatch target is gated; or
    2. the alias name is on the explicit, commented metadata-only opt-out —
       the escape hatch for a product name with no leaf routes of its own
       (`process_media`) or one whose route is a helper rather than a leaf
       (`transfer_artifact` -> `transfer_token`).

    Partial route coverage is NOT coverage: one ungated route is one ungated
    dispatch path. Both arguments must be mappings for the same reason the
    leaf check demands one — a sequence of `Command` objects intersects to
    nothing and makes the whole check vacuous.
    """
    for label, registry in (("alias_registry", alias_registry), ("leaf_registry", leaf_registry)):
        if not isinstance(registry, Mapping):
            raise TypeError(
                f"unprojected_aliases expects a {{name: command}} mapping for {label}; "
                f"got {type(registry).__name__}. Passing a sequence of Command objects "
                "silently intersects to nothing and makes this check vacuous."
            )
    missing: list[str] = []
    for name, alias in alias_registry.items():
        leaf = getattr(alias, "leaf", None)
        if leaf is not None:
            # N8: what the leaf CALLS, never what its annotation claims. An
            # alias that IS a leaf (`review_item_context`) routes to itself.
            # Intersect with the leaf registry: a leaf's recursive self-call
            # (`op_read_memory` re-enters itself to layer `purpose`) is not a
            # route to anything, and an `op_*` name that is not a registered
            # leaf cannot grant coverage either.
            routes = set(derived_routes(leaf)) & set(leaf_registry)
            if name in leaf_registry:
                routes.add(name)
        else:
            routes = set(getattr(alias, "routes", ()) or ())
        if routes and all(route in leaf_registry and _leaf_is_covered(route) for route in routes):
            continue
        if name in _METADATA_ONLY_COMMANDS:
            continue
        missing.append(name)
    return tuple(sorted(missing))


def assert_alias_projectors_registered(
    alias_registry: Mapping[str, Any], leaf_registry: Mapping[str, Any]
) -> None:
    """Boot refusal for the alias layer, called from `commands` at import.

    Separate error code from `PROJECTOR_MISSING` so the failure names which
    registry is incomplete — the fix differs (register a projector for the
    leaf vs. route the alias at a gated leaf).
    """
    missing = unprojected_aliases(alias_registry, leaf_registry)
    if missing:
        raise RuntimeError(
            "ALIAS_PROJECTOR_MISSING: product-facing aliases that reach no "
            f"projector-registered leaf: {', '.join(missing)}"
        )


# ---------------------------------------------------------------------------
# Structured datasets
# ---------------------------------------------------------------------------


def annotate_dataset(
    vault_root: Path,
    payload: Mapping[str, Any],
    *,
    representation: str,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> dict[str, Any] | None:
    """Authorize final CSV/TSV/JSON rows before they cross the boundary."""
    assert_data_representation_covered(representation)
    vault_root = Path(vault_root)
    rel_path = str(payload.get("path") or "")
    if rel_path and lifecycle.is_tombstoned(vault_root, rel_path):
        return None
    who = principal if principal is not None else effective_principal()
    if not content_permits(vault_root, rel_path, who):
        return None
    policy = policy_module.load(vault_root)
    if _file_policy_empty(vault_root, policy, principal=who):
        return dict(payload)
    who = principal if principal is not None else effective_principal()
    rel_path = str(payload.get("path") or "")
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    if policy.blocked or not who.resolved or not rel_path:
        _record_blocked_outcome(who.audience_id)
        return None
    decision = _decide_path(
        vault_root,
        rel_path,
        policy=policy,
        principal=who, audience=who.audience_id,
        purpose=declared_purpose,
        grants_hash=_grants_hash(policy),
        authorization_session=who.authorization_session_id,
        authorization_context=who.verified_authorization_session,
    )
    if decision is None or decision.level < RELEASE_FLOOR:
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="withheld",
            purpose=declared_purpose,
        )
        return None
    _outcome_for_decision(
        vault_root,
        rel_path,
        decision=decision,
        policy=policy,
        audience=who.audience_id, principal=who,
        outcome="released",
        purpose=declared_purpose,
    )
    return dict(payload)


# ---------------------------------------------------------------------------
# Binary egress: transfer downloads and media frames (D1 residual surfaces)
# ---------------------------------------------------------------------------


def release_level_for(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    receipt_decision: str | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    record: bool = True,
    policy: Policy | None = None,
    tombstones: frozenset[str] | None = None,
    page_snapshot: bytes | None = None,
    require_unstripped: bool = False,
) -> int | None:
    """The disclosure ceiling for one item, or `None` when it cannot be decided.

    Same three-state contract as every other consumer: `empty` -> the open
    fast path (`DISCLOSURE_MAX`), `blocked` or an unresolved-but-expected
    principal -> `DISCLOSURE_MIN`, otherwise decide. `None` means the item
    could not be read or parsed, which callers must treat as "not permitted"
    rather than "no rule applies".

    `record=False` decides without leaving a release receipt, for a caller that only asks what it
    may show and hands nothing from the item itself to anyone.

    Whole-document consumers can require an unstripped decision on the very bytes they retained.

    An item in an `excluded` folder of `_access.yaml` is `None` for every caller, the owner too, and leaves no
    receipt, as an erased one. The rules are read at each call, so no verdict outlives a change of them.
    """
    vault_root = Path(vault_root)
    if (lifecycle.is_tombstoned(vault_root, rel_path) if tombstones is None
            else lifecycle.is_tombstoned_in(tombstones, rel_path)) or access.refuse_if_excluded(vault_root, rel_path):
        return None
    who = principal if principal is not None else effective_principal()
    if not content_permits(vault_root, rel_path, who, snapshot=page_snapshot, artifact_copy=artifact_copy):
        return DISCLOSURE_MIN
    if policy is None:
        policy = policy_module.load(vault_root)
    from ..collection_store.connection import CollectionStoreError

    try:
        empty = _file_policy_empty(vault_root, policy, rel_path=rel_path)
    except CollectionStoreError:
        # An unplaceable path or an un-upgraded marker cannot be decided: withhold.
        return DISCLOSURE_MIN
    if empty:
        return DISCLOSURE_MAX
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    if policy.blocked or not who.resolved:
        if record:
            _record_blocked_outcome(who.audience_id)
        return DISCLOSURE_MIN
    decide = functools.partial(
        _decide_path,
        vault_root,
        rel_path,
        policy=policy,
        principal=who, audience=who.audience_id,
        purpose=declared_purpose,
        grants_hash=_grants_hash(policy),
        authorization_session=who.authorization_session_id,
        authorization_context=who.verified_authorization_session,
        tombstones=tombstones,
    )
    decision = decide(artifact_copy=artifact_copy, page_snapshot=page_snapshot)
    if decision is not None and _held_as_page(vault_root, rel_path, who, artifact_copy):
        text = _held_page_text(artifact_copy)
        page = None if text is None else decide(page_snapshot=text)
        if page is not None and page.release_strip:
            page = replace(page, level=DISCLOSURE_MIN)  # The file cannot leave without what the page strips.
        if page is None or page.level < decision.level:
            decision = page
    level = None if decision is None else decision.level
    if require_unstripped and decision is not None and decision.release_strip:
        level = DISCLOSURE_MIN
    if not record:
        return level
    _outcome_for_decision(
        vault_root,
        rel_path,
        decision=decision,
        policy=policy,
        audience=who.audience_id, principal=who,
        outcome=(
            receipt_decision
            if level is not None and level >= RELEASE_FLOOR and receipt_decision is not None
            else "released"
            if level is not None and level >= RELEASE_FLOOR
            else "withheld"
        ),
        purpose=declared_purpose,
        content_hash=artifact_copy.sha256 if artifact_copy is not None else None,
        size=artifact_copy.size if artifact_copy is not None else None,
    )
    return level


def full_release_among(
    vault_root: Path, paths: Iterable[str], *, require_unstripped: bool = False,
) -> frozenset[str]:
    """Admit unit endpoints through the existing release decision without emitting receipts."""
    return release_among(vault_root, paths, level=LEVEL_FULL, require_unstripped=require_unstripped)


def release_among(
    vault_root: Path, paths: Iterable[str], *, level: int, require_unstripped: bool = False,
) -> frozenset[str]:
    """The pages among ``paths`` that the caller may read at ``level`` or above, decided together, without a receipt."""
    # The scope-class route below asks no `release_level_for`, so the folder rules are asked here.
    indexable = access.indexable_filter(vault_root)[1]
    wanted = [path for path in dict.fromkeys(paths) if indexable is None or indexable(path)]
    if not wanted:
        return frozenset()
    policy = policy_module.load(vault_root)
    who = effective_principal()
    tombstones = lifecycle.tombstoned_paths(vault_root)
    purpose = _declared_purpose(vault_root, who, None)
    grants_hash = _grants_hash(policy)
    # The scope-class route proves the page has no bridge or carrier that can strip a full release.
    # For other pages, use the same scalar release and strip decisions as the ordinary reader.
    strip_for = release_strip_resolver(vault_root) if require_unstripped else None

    def identity() -> tuple | None:
        return _release_admission_identity(
            vault_root, policy, who, purpose, grants_hash, tombstones, within_request=True,
        )

    def scalar(path: str, _publish: bool) -> tuple[bool, bool]:
        released = release_level_for(
            vault_root, path, principal=who, policy=policy, tombstones=tombstones, record=False,
        )
        return (released is not None and released >= level and not (strip_for and strip_for(path)), False)

    return frozenset(path for path, (allowed, _) in _stored_admission_many(
        vault_root, wanted, False, policy=policy, who=who, purpose=purpose,
        tombstones=tombstones, identity=identity, scalar=scalar, minimum_level=level,
    ).items() if allowed)


def release_identity(vault_root: Path) -> tuple | None:
    """What decides `release_among` for this caller besides the snapshot, or None when it cannot be named.

    An answer of `release_among` may stay under it in the memo of the snapshot that it was read from. That
    snapshot fixes the pages and the classes they inherit, so neither is named. Without an identity, as in an
    authorization session, whose rights can end at any moment, the caller asks again.
    """
    policy = policy_module.load(vault_root)
    who = effective_principal()
    return _release_admission_identity(
        vault_root, policy, who, _declared_purpose(vault_root, who, None), _grants_hash(policy),
        lifecycle.tombstoned_paths(vault_root), within_request=True, lineage=(),
    )


def release_strip_resolver(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> Callable[[str], tuple[bridges.StripIdentity, ...]]:
    """A caller's view of which source identities each page's own release decision strips.

    The returned function answers, for one vault path, the identities of the sources that a bridge
    approval holds back from this caller, or `()` when the page is released whole. It reads the same
    decision as every other release gate, so a builder that cuts text and the gate that strips it
    agree on which pages are bridges without sharing a list of paths.

    It answers `()` for a page that cannot be decided and for every page of a blocked policy or an
    unresolved caller, because none of those is released, and for every page of an open vault, which
    has nothing to strip. Policy and caller are read once; each path is decided once.
    One request builds one resolver and hands it to every pack stage, so they cannot disagree.
    """
    vault_root = Path(vault_root)
    policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    # An open vault has no release plane to strip under, and a pack asks this for every page it holds.
    if policy.blocked or not who.resolved or _file_policy_empty(vault_root, policy, principal=who):
        return lambda _rel_path: ()
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    grants_hash = _grants_hash(policy)
    decided: dict[str, tuple[bridges.StripIdentity, ...]] = {}

    def strip_for(rel_path: str) -> tuple[bridges.StripIdentity, ...]:
        if rel_path not in decided:
            decision = _decide_path(
                vault_root,
                rel_path,
                policy=policy,
                principal=who, audience=who.audience_id,
                purpose=declared_purpose,
                grants_hash=grants_hash,
                authorization_session=who.authorization_session_id,
                authorization_context=who.verified_authorization_session,
            )
            decided[rel_path] = () if decision is None else decision.release_strip
        return decided[rel_path]

    return strip_for


def unit_seed_parent_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> Callable[[str], bool]:
    """Admit each unit parent before graph meaning, drift, or candidate caps.

    Explicit sub-floor decisions exclude owners too. Only an owner with
    unrestricted content authority keeps an undecidable ordinary path for
    stale diagnostics; restricted callers treat it as absent.
    """
    vault_root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    diagnostic_owner = (
        who.resolved and who.audience_id == OWNER_AUDIENCE
        and unrestricted_content_access(vault_root, who)
    )

    def keep(rel_path: str) -> bool:
        level = release_level_for(vault_root, rel_path, principal=who, purpose=purpose)
        return diagnostic_owner if level is None else level >= RELEASE_FLOOR

    return keep


#: The default of `content_fingerprint`: hash the file as it is now.
_CURRENT_PATH_FINGERPRINT = object()


def release_level_for_path_only(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    receipt_decision: str | None = None,
    policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
    content_fingerprint: str | None | object = _CURRENT_PATH_FINGERPRINT,
    _registry_projection: bool = False,
) -> int:
    """Decide an opaque candidate without parsing its bytes.

    A structured Record must be authorized before parsing. Scopes that need
    the candidate's frontmatter therefore withhold it conservatively. A caller
    that may classify a page from its bytes, as a read does, asks
    `release_level_for_file`; the Records adapter still never opens an item
    before that verdict.

    `policy` lets a caller that classifies MANY paths under one pass load the
    policy once and hand it in, exactly as `release_walk_filter` already does
    for a walk. The plane does not move while one pass runs, and re-probing the
    authoring guard per path cost 8.9 s of a 33 s structured write — the guard
    probe stats the governance root on every `policy_module.load`. Omitting it
    keeps the original per-call load, so every existing caller is unchanged.

    `tombstones` is the same idea for the tombstone set: `is_tombstoned` stats
    every tombstone, recovery marker and event file to prove its cached answer
    is still true, once per path. A pass over N paths hands in the set it read
    once (`lifecycle.tombstoned_paths`), for the same reason `policy` is handed
    in: the plane does not move while one pass runs.

    The shared implementation owns the canonical read boundary for both entrypoints.
    """
    return _release_level_for_path_only_snapshot(
        vault_root, rel_path, principal=principal, purpose=purpose,
        receipt_decision=receipt_decision, policy=policy, tombstones=tombstones,
        content_fingerprint=content_fingerprint, _registry_projection=_registry_projection,
    )


def release_level_for_mention(
    vault_root: Path, rel_path: str, *, policy: Any | None = None, tombstones: frozenset[str] | None = None,
) -> int:
    """`release_level_for_path_only` for a reply that says only that something was saved there and shows none of its bytes.

    A page whose bytes are gone, and a file that carries no labels, leave a scope about labels undecided. Such a scope
    restricts a caller that no limit binds only through a rule that names the caller's own audience, so for that caller
    only such a rule withholds the mention. Every other caller gets the verdict of `release_level_for_path_only`.
    """
    return _release_level_for_path_only_snapshot(
        vault_root, rel_path, policy=policy, tombstones=tombstones, mention=True,
    )


def _scopes_of_mention(vault_root: Path, rel_path: str, policy: Policy, audience: str) -> frozenset[str] | None:
    """The scopes that decide an unproven path for the unrestricted caller of `audience`, or None to withhold it.

    They are the scopes that its path proves, and each undecided one that a rule for this audience names, whatever the
    purpose of the rule.
    """
    from . import companions

    if companions.scene_video(rel_path) is not None:
        return None  # What restricts a picture of a scene is its video, which its own path does not prove.
    try:
        outcome = membership_module.evaluate_path_only(
            vault_root, rel_path, policy, resolve_bytes=False, include_possible_scopes=True,
        )
    except membership_module.MembershipUnresolved:
        return None
    if outcome.state == "classified":
        return outcome.scope_ids
    if outcome.possible_scope_ids is None:
        return None
    ruled = {scope_id for rule in policy.rules
             if rule.audience == audience and rule.options.get("suspended") is not True for scope_id in rule.scope_ids}
    return outcome.scope_ids | outcome.possible_scope_ids & ruled


def release_level_for_file(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    receipt_decision: str | None = None,
    policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
    keep_unreadable_for_owner: bool = False,
) -> int:
    """Decide a file as a read of it would: an existing Markdown page by its own bytes.

    The parameters are those of `release_level_for_path_only`, which places a page by its path alone
    and so releases a page that an identity or tag scope withholds, or withholds every page under a
    tag scope. Other files and a deleted page keep the path placement.

    `keep_unreadable_for_owner` is only for a Records item reader: an owner with unrestricted content
    access then keeps a page whose own bytes that reader refuses, so it reports the page's error
    instead of a silent gap. Every other caller withholds such a page, as a page read does.
    """
    return _release_level_for_path_only_snapshot(
        vault_root, rel_path, principal=principal, purpose=purpose,
        receipt_decision=receipt_decision, policy=policy, tombstones=tombstones, place_by_bytes=True,
        keep_unreadable_for_owner=keep_unreadable_for_owner,
    )


def _is_folder(vault_root: Path, rel_path: str) -> bool:
    """Whether `rel_path` names a folder of the vault; asked only once path-only membership cannot place it."""
    try:
        return (Path(vault_root) / rel_path).is_dir()
    except OSError:
        return False


def _unplaced(
    vault_root: Path, rel_path: str, *, who: RequestPrincipal, policy: Any, purpose: str | None,
    receipt_decision: str | None, keep_unreadable_for_owner: bool,
) -> int:
    """The level of a file that nothing can place: withheld, except where a Records item reader keeps it.

    For a Records item reader only (`keep_unreadable_for_owner`): an owner with unrestricted content
    authority keeps a page whose own bytes that reader refuses, so it reports the page's error instead of
    a silent gap and releases nothing. Links, walks and every other caller withhold it, as a page read
    does. The bytes are read only here, never on the store route, which must not touch a page file.
    """
    if (keep_unreadable_for_owner
            and who.audience_id == OWNER_AUDIENCE and unrestricted_content_access(vault_root, who)
            and _is_markdown_path(rel_path) and _page_present(vault_root, rel_path)
            and _refused_by_its_reader(vault_root, rel_path)):
        if receipt_decision is not None:
            _outcome_for_decision(
                vault_root, rel_path, decision=None, policy=policy, audience=who.audience_id, principal=who,
                outcome=receipt_decision, purpose=purpose,
            )
        return DISCLOSURE_MAX
    if receipt_decision is not None:
        _outcome_for_decision(
            vault_root, rel_path, decision=None, policy=policy, audience=who.audience_id, principal=who,
            outcome="withheld", purpose=purpose,
        )
    return DISCLOSURE_MIN


def _path_only_stands_alone(kwargs: Mapping[str, Any]) -> bool:
    """A receipt records its effect when the read runs, and a captured fingerprint is one page's."""
    return (kwargs.get("receipt_decision") is not None
            or kwargs.get("content_fingerprint", _CURRENT_PATH_FINGERPRINT) is not _CURRENT_PATH_FINGERPRINT
            or kwargs.get("resolve_bytes") is False)


@canonical_read(
    projection=True, unavailable=lambda: DISCLOSURE_MIN,
    batch=Batch(pinned=_PINNED_TOMBSTONES, alone=_path_only_stands_alone),
)
def _release_level_for_path_only_snapshot(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    receipt_decision: str | None = None,
    policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
    content_fingerprint: str | None | object = _CURRENT_PATH_FINGERPRINT,
    resolve_bytes: bool = True,
    place_by_bytes: bool = False,
    keep_unreadable_for_owner: bool = False,
    mention: bool = False,
    _registry_projection: bool = False,
) -> int:
    """Continue internal publication admission against its verified raw preimage.

    Ordinary callers always hash the current file. Only an operation-local
    registry witness supplies a captured fingerprint; canonical refusal wins.
    `place_by_bytes` places an existing Markdown page by its bytes (`file_scopes`) and reuses the
    digest of the bytes it read as the page's content hash.
    `mention` is `release_level_for_mention`: it changes the verdict of a caller without limits only.
    """
    vault_root = Path(vault_root)
    if tombstones is None:
        if lifecycle.is_tombstoned(vault_root, rel_path):
            return DISCLOSURE_MIN
    elif lifecycle.is_tombstoned_in(tombstones, rel_path):
        return DISCLOSURE_MIN
    if policy is None:
        policy = policy_module.load(vault_root)
    who = principal if principal is not None else effective_principal()
    if resolve_bytes:
        if not content_permits(vault_root, rel_path, who, _registry_projection=_registry_projection):
            return DISCLOSURE_MIN
    else:
        from .. import document_containers

        if (_access_withholds(vault_root, rel_path, who)
                or document_containers.in_payload_tree(rel_path)
                or raw_protection.permits(vault_root, rel_path, who, resolve_bytes=False) is not True
                or not connector_boundary.permits(vault_root, rel_path, who, resolve_bytes=False)):
            return DISCLOSURE_MIN
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    if not container_parent_allows(vault_root, rel_path, policy=policy, principal=who, purpose=declared_purpose):
        return DISCLOSURE_MIN
    canonical = projection_decision(
        vault_root, rel_path, policy=policy, audience=who.audience_id,
        purpose=declared_purpose, authorization_context=who.verified_authorization_session,
    )
    if canonical is not None:
        if receipt_decision is not None:
            _outcome_for_decision(
                vault_root, rel_path, decision=canonical, policy=policy,
                audience=who.audience_id, principal=who, purpose=declared_purpose,
                outcome=receipt_decision if canonical.level >= LEVEL_FULL else "withheld",
            )
        return canonical.level
    if policy.empty:
        return DISCLOSURE_MAX
    if policy.blocked or not who.resolved:
        return DISCLOSURE_MIN
    mention = mention and not caller_restricted(vault_root, principal=who)
    placed_digest: str | None = None

    def place(unproven: frozenset[str] | None) -> frozenset[str]:
        nonlocal placed_digest
        if place_by_bytes and resolve_bytes:
            scopes, placed_digest = file_scopes(
                vault_root, rel_path, policy, item=keep_unreadable_for_owner, unproven=unproven,
            )
            return scopes
        return membership_module.evaluate_path_only(
            vault_root, rel_path, policy, resolve_bytes=resolve_bytes, unproven=unproven,
            undecided_page_names_all=not caller_restricted(vault_root, principal=who),
        ).require_classified()

    try:
        with excluded_parents(vault_root, who):
            scope_ids = place(None)
    except membership_module.MembershipUnresolved as unresolved:
        # A folder has no classes to prove: its path alone places it.
        folder = (place_by_bytes and not isinstance(unresolved, membership_module.PlaceUnproven)
                  and _is_folder(vault_root, rel_path))
        scope_ids = None if folder else _unproven_scopes(vault_root, who, policy, unresolved, place)
        if folder:
            # A folder holds no metadata that a semantic selector could match, so its path alone places it
            # (a Records collection's item folder, under a tag scope, would otherwise hide from its owner).
            # Any folder is placed this way, not only the item folder (the collection's own check is no item
            # read): Records reads no folder content, and the content checks above have already run.
            try:
                scope_ids = membership_module.evaluate_path_selectors(vault_root, rel_path, policy)
            except membership_module.MembershipUnresolved:
                pass  # a registry binding that is unavailable leaves the folder unplaced, like any other path
        if scope_ids is None and mention:
            scope_ids = _scopes_of_mention(vault_root, rel_path, policy, who.audience_id)
        if scope_ids is None:
            return _unplaced(
                vault_root, rel_path, who=who, policy=policy, purpose=purpose,
                receipt_decision=receipt_decision,
                keep_unreadable_for_owner=keep_unreadable_for_owner and place_by_bytes,
            )
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    content_hash: str | None = None
    # A session grant names bytes, and a mention shows none.
    if resolve_bytes and not mention and who.verified_authorization_session is not None:
        try:
            content_hash = (
                (placed_digest if placed_digest is not None
                 else hashlib.sha256(_page_bytes(vault_root, rel_path)).hexdigest())
                if content_fingerprint is _CURRENT_PATH_FINGERPRINT else content_fingerprint
            )
        except OSError:
            if receipt_decision is not None:
                _outcome_for_decision(
                    vault_root,
                    rel_path,
                    decision=None,
                    policy=policy,
                    audience=who.audience_id, principal=who,
                    outcome="withheld",
                    purpose=declared_purpose,
                )
            return DISCLOSURE_MIN
    active_grants, _session_identity = _active_grants_for_snapshot(
        vault_root,
        policy=policy,
        audience=who.audience_id,
        purpose=declared_purpose,
        rel_path=rel_path,
        content_hash=content_hash,
        scope_ids=scope_ids,
        authorization_context=who.verified_authorization_session,
    )
    decision = decide(
        scope_ids,
        audience=who.audience_id,
        purpose=declared_purpose,
        policy=policy,
        active_grants=active_grants,
    )
    if receipt_decision is not None:
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome=receipt_decision if decision.level >= LEVEL_FULL else "withheld",
            purpose=declared_purpose,
        )
    return decision.level


def captured_page_permits(vault_root: Path, rel_path: str, who: RequestPrincipal, *, purpose: str | None) -> bool:
    """`_page_beside_permits` for a read of a page. Only the folders of captured material hold a Markdown original."""
    return not membership_module.is_captured_text(rel_path) or _page_beside_permits(
        vault_root, rel_path, who, minimum_level=LEVEL_FULL, purpose=purpose, proven=True)


def _page_beside_permits(
    vault_root: Path, rel_path: str, who: RequestPrincipal, *, minimum_level: int, purpose: str | None,
    proven: bool = False,
) -> bool:
    """Whether each page that describes a stored Markdown original lets this caller have its complete bytes.

    By path, such a file is decided as the page that it also is. A held copy is decided as an original, with its page.
    """
    if not _is_markdown_path(rel_path) or not caller_restricted(vault_root, principal=who):
        return True
    try:
        pages = membership_module.describing_pages(vault_root, rel_path, proven=proven)
    except membership_module.MembershipUnresolved:
        return False
    levels = (release_level_for(vault_root, page.rel_path, principal=who, purpose=purpose, record=False,
                                require_unstripped=True) for page in pages)
    return all(level is not None and level >= minimum_level for level in levels)


def _binary_boundary(
    vault_root: Path,
    rel_path: str,
    *,
    boundary_name: str,
    minimum_level: int,
    principal: RequestPrincipal | None,
    purpose: str | None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    refused: bool = False,
) -> bool:
    """Own direct download/frame authorization when no command dispatcher does. `refused` withholds what the level
    alone would release."""
    refused = refused or (artifact_copy is None and not _page_beside_permits(
        vault_root, rel_path, principal if principal is not None else effective_principal(),
        minimum_level=minimum_level, purpose=purpose))
    decision = "withheld" if refused else "release_authorized"
    if _collector() is not None:
        level = release_level_for(
            vault_root,
            rel_path,
            principal=principal,
            purpose=purpose,
            receipt_decision=decision,
            artifact_copy=artifact_copy,
            require_unstripped=True,
        )
        return level is not None and level >= minimum_level and not refused
    with disclosure_boundary(vault_root, boundary_name) as collector:
        level = release_level_for(
            vault_root,
            rel_path,
            principal=principal,
            purpose=purpose,
            receipt_decision=decision,
            artifact_copy=artifact_copy,
            require_unstripped=True,
        )
        allowed = level is not None and level >= minimum_level and not refused
        emit_boundary_receipt(collector)
        return allowed


#: What replaces a reference inside free text that the caller may not follow. Fixed, like the
#: scrubber's notice: a per-item description would itself carry information. It is true of a
#: withheld page and of an absent one, because a restricted read marks both.
UNAVAILABLE_REFERENCE = "[unavailable]"

#: A run of path characters, percent signs included, because a link destination can be encoded.
_PATH_TEXT = re.compile(r"[\w./%-]+")
#: What separates two folders in text, as written or encoded.
_FOLDER_END = re.compile(r"/|%2F", re.IGNORECASE)
#: What a path in prose can end or break at: a folder, a line, and a file ending that no further letter follows. The
#: group is the ending.
_PATH_STEP = re.compile(r"/|%2F|\n|\.([A-Za-z][A-Za-z0-9]{1,4})(?![/%_.-]{0,2}[A-Za-z0-9])", re.IGNORECASE)
#: Where a part of a path can end that a visible page or folder answers: before a space or a mark that no run of path
#: characters holds, and before the full stops that end a run.
_STRETCH_END = re.compile(r"(?<=\S)(?=[^\w./%-])|(?<=[\w%/-])(?=\.+(?:[^\w./%-]|$))|(?<=\S)$")
#: The marks that enclose a path: the pairs, and those that close as they open.
_PAIRED_MARKS = ("()", "[]", "{}", "<>", "\u201c\u201d", "\u2018\u2019", "\u00ab\u00bb")
_EVEN_MARKS = "\"'*`"
#: What follows a folder's own closing slash when the path ends there.
_FOLDER_ONLY = re.compile(r"[\s,;:.)\]}`]|$")
#: The most characters that a file system lets one folder or file name hold.
_LONGEST_NAME = 255
#: A character written in percent or HTML form, or with Markdown's backslash before it.
# nosemgrep: ep-regex-over-markup -- It finds single encoded characters, which `html.unescape` reads, never tags.
_ENCODED = re.compile(
    r"\\[!-/:-@\[-`{-~]|%[0-7][0-9A-F]|(?:%[89A-F][0-9A-F])+|&(?:#[0-9]{1,7}|#x[0-9A-F]{1,6}|[A-Z][A-Z0-9]{1,31});", re.IGNORECASE)
#: A word that can be a file name, with no folder before it.
_BARE_FILE_NAME = re.compile(r"(?<![\w./%-])[\w%-][\w.%-]*\.[A-Za-z0-9]{1,8}(?![\w/%-])")
#: The file types that Python itself knows, beside the product's own. The host's tables are left out, so that every
#: host reads a text alike. A Python version can lack a common type, such as `.md` or `.docx`.
_FILE_TYPES = mimetypes.MimeTypes()
#: A raw-protected name in text, from the prefix that marks it to the end of its run.
_PROTECTED_NAME = re.compile(rf"{re.escape(raw_protection.PREFIX)}[\w./%-]*", re.IGNORECASE)
#: An address with a scheme. No part of it is a vault path; `ARTIFACT_REFERENCE_TOKEN` reads the product's own.
_ADDRESS = re.compile(r"(?<![\w+.-])(?!file:|obsidian:)[A-Za-z][\w+.-]*://\S*", re.IGNORECASE)
#: A wikilink whose label holds brackets, which `ARTIFACT_REFERENCE_TOKEN` does not read.
_BRACKETED_LABEL = re.compile(r"\[\[([^\[\]|\n]+)\|[^\n]{0,2000}?\]\]")
#: Where Markdown and HTML write a destination: a link or an image, a reference definition, an attribute. Each
#: alternative has one group, the destination as written. A cut text can end before the mark that closes it.
_DESTINATION = re.compile(
    r"\]\(\s*(?:<([^<>\n]*)(?:>|$)|((?:[^()\n]|\([^()\n]*\))*))"
    r"|^ {0,3}\[[^\]\n^][^\]\n]*\]:[ \t]*(?:<([^<>\n]*)(?:>|$)|([^\s<]\S*))(?=[ \t]*(?:[\"'(][^\n]*)?$)"
    r"|\b(?:href|src)\s*=\s*(?:\"([^\"\n]*)(?:\"|$)|'([^'\n]*)(?:'|$)|([^\s\"'<>]+))",
    re.IGNORECASE | re.MULTILINE,
)
#: An editor's own address of a page. It names the page in a parameter.
_EDITOR_ADDRESS = re.compile(r"obsidian://[^\s\"'<>)\]]+", re.IGNORECASE)
#: A scheme before a destination. `file:` holds a path, so it is not one of them.
_SCHEME = re.compile(r"(?!file:)[A-Za-z][\w+.-]+:", re.IGNORECASE)
#: What a cut text shows in place of the part that is gone.
_ELLIPSIS = ("\u2026", "...")
#: A wikilink's opening and the page after it, up to a character that no page name holds.
_OPENED_LINK = re.compile(r"\[\[([^\[\]|#\n]*)")
_WRITTEN = re.compile(r"\S")
#: A run of the characters that a file name without spaces or signs is made of.
_NAME_RUN = re.compile(r"[\w.%-]+")
_NAME_GOES_ON = re.compile(r"[\w/%-]")
_BRACKET_OR_CUT = re.compile(r"[\[\]\n\u2026]|\.\.\.")
#: A character that every reference outside an ordered item key holds, whatever form it is written in.
_REFERENCE_MARK = re.compile(rf"[\[\]/\\=]|{_ENCODED.pattern}", re.IGNORECASE)
#: The start of a memory id, which a cut memory reference ends in.
_CUT_MEMORY_ID = re.compile(r"[0-9a-f][0-9a-f-]{3,35}", re.IGNORECASE)
#: What stands before a path without changing the page it names.
_PATH_LEAD = re.compile(r"(?:~?/|\.{1,2}/)+")
#: Words that can still belong to a file name without a suffix: up to the punctuation or the line end after it.
_NAME_REST = re.compile(r"[^\n\"'`|\[\]<>;:,.!?()]*")
#: The rest of a file name that holds spaces, up to its suffix.
_SPACED_NAME_REST = re.compile(r" [^\n\"`|\[\]<>;:]{0,200}?\.[A-Za-z][A-Za-z0-9]{1,4}(?=\.*(?![\w./%-]))")


def _closing_mark(text: str, opened: int, limit: int) -> int:
    """Where the first bracket or quote closes that the line opened before the path at `opened`, else `limit`.

    A name can hold a pair of its own, and an apostrophe in a word opens nothing.
    """
    lead = text[max(0, opened - _LONGEST_NAME):opened]
    lead = lead[lead.rfind("\n") + 1:]
    line = text.find("\n", opened, limit)
    limit = limit if line == -1 else line
    near = min(limit, opened + _LONGEST_NAME)  # No name goes on past this, and a line can hold many paths.
    for mark in filter(lead.__contains__, _EVEN_MARKS):
        if len(re.findall(rf"(?<!\w){re.escape(mark)}+(?=\S|$)|(?<=\S){re.escape(mark)}+(?!\w)", lead)) % 2:
            closing = re.compile(rf"(?<=\S){re.escape(mark)}+(?!\w)").search(text, opened, near)
            if closing:
                limit = near = closing.start()
    for begins, ends in _PAIRED_MARKS:
        if lead.count(begins) > lead.count(ends):
            depth = 0
            for match in re.compile(f"[{re.escape(begins + ends)}]").finditer(text, opened, near):
                depth += 1 if match.group() == begins else -1
                if depth < 0:
                    limit = near = match.start()
                    break
    return limit


def _is_file_name(name: str) -> bool:
    """Whether a bare word of a text is a file's name: `plan.md`, and never a field such as `query.limit`."""
    from ..adopt import _TEXT_IMPORT_SUFFIXES

    return (media_types.media_type_for(name) is not None or Path(name).suffix.lower() in _TEXT_IMPORT_SUFFIXES
            or _FILE_TYPES.guess_type(name)[0] is not None)


def _has_file_suffix(path: str) -> bool:
    return path.lower().endswith(obsidian_links.MARKDOWN_SUFFIX) or obsidian_links.names_attachment(path)


def _without_link_title(written: str) -> str:
    """What a Markdown link writes between its parentheses, without the title and the spaces that follow the destination.

    A title is a last part in double quotes, single quotes or parentheses that holds no such mark itself and has a
    space before it. A pattern for this tries each space of a long run as the start, so the end is read first.
    """
    written = written.rstrip()
    closing = written[-1:]
    opening = "(" if closing == ")" else closing
    if closing and closing in "\"')":
        start = written.rfind(opening, 0, -1)
        if start > 0 and written[start - 1].isspace() and written.find(closing, start + 1) == len(written) - 1:
            return written[:start].rstrip()
    return written


def _decoded(text: str, addresses: Iterable[tuple[int, int]]) -> tuple[str, list[tuple[int, int, int, int]]]:
    """`text` with each encoded character outside `addresses` decoded once, and the decoded and written span of each."""
    skipped = iter(sorted(addresses))
    address = next(skipped, None)
    parts: list[str] = []
    places: list[tuple[int, int, int, int]] = []
    cursor = length = 0
    for match in _ENCODED.finditer(text):
        while address is not None and address[1] <= match.start():
            address = next(skipped, None)
        written = match.group()
        shown = (written[1:] if written.startswith("\\") else
                 html.unescape(written) if written.startswith("&") else unquote(written))
        if shown == written or not shown.isprintable() or (address is not None and address[0] <= match.start()):
            continue
        length += match.start() - cursor
        places.append((length, length + len(shown), *match.span()))
        length += len(shown)
        parts += (text[cursor:match.start()], shown)
        cursor = match.end()
    return "".join((*parts, text[cursor:])), places


def _written_span(places: Sequence[tuple[int, int, int, int]], start: int, end: int) -> tuple[int, int]:
    """The written span that `start` to `end` of a decoded text comes from."""
    first = bisect.bisect_right(places, start, key=lambda place: place[0]) - 1
    if first >= 0:
        _, stop, written, after = places[first]
        start = written if start < stop else after + start - stop
    last = bisect.bisect_left(places, end, key=lambda place: place[0]) - 1
    if last >= 0:
        _, stop, _, after = places[last]
        end = after + max(0, end - stop)
    return start, end


def _literal_path(token: str) -> str:
    return token.replace("\\", "/").strip().strip("/")


def _context_path(token: str) -> str:
    encoded = context_refs.encoded_path(token)
    return token if encoded is None else unquote(encoded)


def _markdown_path(path: str) -> str:
    suffix = obsidian_links.MARKDOWN_SUFFIX
    return path if path.lower().endswith(suffix) else path + suffix


def _marked(text: str, blocked: Sequence[tuple[int, int]]) -> str:
    """`text` with the marker over each of the disjoint, ordered spans `blocked`."""
    output: list[str] = []
    cursor = 0
    for start, end in blocked:
        output.extend((text[cursor:start], UNAVAILABLE_REFERENCE))
        cursor = end
    return "".join((*output, text[cursor:]))


def _name_spans(text: str, names: Collection[str]) -> Iterator[tuple[int, int]]:
    """Each place where `text` writes one of `names` that is no part of a longer name or path."""
    # A name can only start where a run of these characters starts, so one walk finds each name that starts with one.
    heads: dict[str, set[int]] = {}
    plain, others = set(), []
    for name in names:
        head = _NAME_RUN.match(name)
        if head is None:
            others.append(name)
        elif head.end() == len(name):
            plain.add(len(name))
        else:
            heads.setdefault(head.group(), set()).add(len(name))
    lengths = sorted(plain)
    ends: dict[str, int] = {}
    for run in _NAME_RUN.finditer(text) if lengths or heads else ():
        start, end = run.span()
        if start and text[start - 1] == "/":
            continue
        for length in lengths:
            stop = start + length
            if stop > end or stop == end and text.startswith("/", end):
                break
            if (stop == end or text[stop] == ".") and text[start:stop] in names:
                yield start, stop
        for length in heads.get(run.group(), ()):
            stop = start + length
            name = text[start:stop]
            # Two places of one name do not overlap, as in a search for it.
            if (stop <= len(text) and name in names and start >= ends.get(name, 0)
                    and _NAME_GOES_ON.match(text, stop) is None):
                ends[name] = stop
                yield start, stop
    for name in others:
        for match in re.finditer(rf"(?<![\w./%-]){re.escape(name)}(?![\w/%-])", text):
            yield match.span()


class _ArtifactReferenceGate:
    """Resolve and gate references against the vault's actual artifact set.

    File existence is the type registry: Markdown, datasets, Office, PDF,
    image/audio/video, extensionless files, and future artifact kinds all take
    the same path.  No suffix allowlist can quietly become incomplete.

    With `by_view`, a restricted caller's text is judged by that caller's view:
    a reference is blocked when no artifact the caller may see answers it. A
    withheld page and an absent one then read the same, so the marker answers no
    guess (`_unanswered_spans`). Without it, a reference that no artifact answers
    is kept. `operation_text` says that the operation wrote the text itself, as it
    does an error, so a bare file name in it is a reference too.
    """

    def __init__(
        self,
        vault_root: Path,
        *,
        principal: RequestPrincipal | None,
        purpose: str | None,
        exempt: frozenset[str] = frozenset(),
        release: Callable[[str], bool] | None = None,
        by_view: bool = False,
        operation_text: bool = False,
        policy: policy_module.Policy | None = None,
    ) -> None:
        self.vault_root = Path(vault_root)
        # The caller's release filter, when one decides each path in `_decide_path`'s place (`cut_release_filter`).
        self.release = release
        self.policy = policy_module.load(self.vault_root) if policy is None else policy
        self.who = principal if principal is not None else effective_principal()
        # Canonical keys the caller themselves supplied. Substituting a marker
        # for one of these would answer a question the caller already knew the
        # input to, and the answer is "does this exist?" — see `postfilter_error`.
        self.exempt = exempt
        self.fail_closed = self.policy.blocked or not self.who.resolved
        self.grants_hash = "" if self.fail_closed else _grants_hash(self.policy)
        self.purpose = _declared_purpose(self.vault_root, self.who, purpose)
        self.verdicts: dict[str, bool] = {}
        self.census = artifact_census.CensusView.empty()
        self.filings = self.census.filings
        self.tombstone_paths: Mapping[str, tuple[str, ...]] = {}
        self.tombstone_literals = artifact_census.LiteralAliases()
        # Cache each group of exact filesystem candidates for this response.
        self._directly: dict[tuple[str, bool], artifact_census.DiskMatches | None] = {}
        self._stored: bool | None = None
        self._confirmed_retired: frozenset[str] = frozenset()
        self._wikilinks: dict[tuple[str, str | None], tuple[str, ...] | None] = {}
        self._wikilink_verdicts: dict[str, tuple[bool, str]] = {}
        # Originals that the census lists no file for, each judged once on what its page binds; see `_filing`.
        self._filed: dict[str, tuple[str, ...] | None] = {}
        # One gate pass shares one lifecycle view, as the release walk does.
        with call_spans.span("egress.artifact_gate.tombstones"):
            self.tombstones = lifecycle.tombstoned_paths(self.vault_root)
        self._ungoverned: bool | None = None
        self._indexed = False
        self._index_entered = False
        self._by_view = by_view and caller_restricted(self.vault_root, principal=principal)
        self._answers: dict[tuple[str, bool], bool] = {}
        self._folders: dict[str, bool] = {}
        self._tree: tuple[list[tuple[str, list[str]]], ...] = ()
        self._spaced_tops: dict[str, set[str]] | None = None
        self._titles: Any = None
        self._titles_read = False
        self._page_paths: Collection[str] | None = None
        # Texts whose store-owned candidates are not named to the store yet, and the candidates while they are found.
        self._operation_text = operation_text
        self._unasked: list[str] = []
        #: The pages of each memory id that the view asked for, and the ids of the prepared texts still to be read.
        self._identities: dict[str, tuple[str, ...] | None] = {}
        self._unread_identities: set[str] = set()
        #: Whether each link names a row that the caller may read by the path of the file it had before its collection
        #: moved to the store, and the links of the prepared texts still to be asked.
        self._rows_named: dict[str, bool] = {}
        self._unread_rows: set[str] = set()
        self._asking: dict[str, None] | None = None
        self._checked_retired: set[str] = set()
        # The pages that the answer under the gate was taken from; None for one that hides nothing.
        self._pages: dict[str, _PageView | None] = {}
        self._page_texts: dict[str, str] = {}
        self._flat_pages: dict[str, str] = {}
        self._excerpt: str | None = None  # The text of the answer that is being gated.
        self._quoted: bool | None = None  # What `_quotes_a_page` found for it.
        self._whole_text = False  # Whether the text being decided is a whole stored one, in which no mark is a cut.
        # The path that the answer prints beside each memory reference (`name_owners`).
        self._owners: dict[str, set[str]] = {}

    def judges_view(self) -> bool:
        """Whether this gate blocks each reference that no visible artifact answers. An ungoverned vault never does."""
        return self._by_view and not self._policy_empty()

    def _policy_empty(self) -> bool:
        # One request decides under one policy and one bound writer.
        if self._ungoverned is None:
            self._ungoverned = _file_policy_empty(self.vault_root, self.policy, principal=self.who)
        return self._ungoverned

    def _ensure_index(self) -> None:
        # Structured results need no artifact census unless they carry free text.
        request_budget.checkpoint()
        if self._indexed:
            return
        if not self._policy_empty() or self.tombstones:
            # The span counts failures too. Only completed gates count as published or walked.
            fields: dict[str, int] = {}
            with call_spans.span("egress.artifact_gate.index", fields):
                self._index()
                fields["published_census"] = int(self.census.published)
                fields["walked_census"] = int(not self.census.published)
        # Set only once the index is whole: a gate reused after a refused index indexes again and refuses again,
        # where an early flag would let it run on the empty census and release every reference.
        self._indexed = True

    def _index(self) -> None:
        self._index_entered = True
        if self.release is None and self.judges_view():
            self.release = cut_release_filter(self.vault_root, release_walk_filter(
                self.vault_root, principal=self.who, purpose=self.purpose,
            ))
        self.census = artifact_census.request_census(self.vault_root)
        self.filings = self.census.filings
        self.link_root = managed_join("") if vault.obsidian_uses_kb_root(self.vault_root) else ""
        disk_root = (
            artifact_census.directory_spelling(self.vault_root, self.link_root.rstrip("/"))
            if self.link_root else None
        )
        self.link_disk_root = f"{disk_root}/" if disk_root is not None else self.link_root

        def link_group(paths: tuple[str, ...]) -> tuple[str, ...]:
            if not self.link_root:
                return paths
            return tuple(page for path in paths if (page := self._editor_path(path)) is not None)

        self._link_pages = obsidian_links.IndexResolver(
            lambda key: link_group(self.census.link_group(key, markdown=True)), root_prefix=self.link_root,
        )
        self._link_files = obsidian_links.IndexResolver(
            lambda key: link_group(self.census.link_group(key, markdown=False)), root_prefix=self.link_root,
        )
        self._link_filings = obsidian_links.IndexResolver(
            lambda key: link_group(self.filings.link_group(key, markdown=False)), root_prefix=self.link_root,
        )
        self.tombstone_paths, self.tombstone_literals = artifact_census.tombstone_aliases(
            self.tombstones, managed_root_rel()
        )

    def _paths_for(self, alias: str) -> tuple[str, ...] | None:
        key = held_fs.vault_name_key(alias)
        found = (*self.census.paths(key), *self.tombstone_paths.get(key, ()))
        return self._with_filings(found, self.filings.paths(key))

    def _editor_spellings(self, key: str) -> Iterable[str]:
        return (path for path in self.census.paths(key) if self._editor_path(path) is not None)

    def _directly_named(self, token: str, *, editor: bool = False) -> artifact_census.DiskMatches | None:
        key = token, editor
        if key not in self._directly:
            if editor:
                # Probe only the physical editor path and census spellings in that same namespace.
                candidates = (self.link_disk_root + token.removeprefix(self.link_root),)
                indexed = self._editor_spellings
            else:
                candidates = tuple(dict.fromkeys((token, managed_join(token))))
                indexed = self.census.paths
            self._directly[key] = artifact_census.direct_paths(self.vault_root, candidates, indexed)
        return self._directly[key]

    def _store_mode(self) -> bool:
        from ..vault_store import mode

        if self._stored is None:
            self._stored = mode.store_mode_for_reads(self.vault_root)
        return self._stored

    def prepare_text(self, texts: Iterable[str]) -> None:
        """Collect disk retirements and check canonical ownership once for this response."""
        from ..vault_store import read

        texts = list(texts)
        if self._by_view:
            self._unasked += filter(self._may_name, texts)
            self._unread_identities.update(
                memory_id for text in texts if f"/{memory_refs.NAMESPACE}" in text
                for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text)
                if (memory_id := memory_refs.parse_memory_ref(self._unwrap(match.group())[0])) is not None)
            self._unread_rows.update(
                self._unwrap(match.group())[0] for text in texts if "[[" in text
                for match in _WIKILINK_ANYWHERE.finditer(text))
        if read.request_memo(self.vault_root) is None:
            return  # Only the release request's own snapshot can establish store absence.
        tokens: set[str] = set()
        for text in texts:
            if "[[" not in text:
                continue  # The wikilink grammar fixes this opening delimiter.
            self._ensure_index()
            if not self._index_entered:
                return
            for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text):
                page, wikilink = self._unwrap(match.group())
                if not wikilink:
                    continue
                authored = _context_path(page)
                tokens.update((_literal_path(authored), _literal_path(unquote(authored))))
                request_budget.checkpoint()
        tokens.discard("")
        if self.census.published:
            for token in tokens:
                for path in (f"{self.link_root}{token}", self._legacy_spelling(token)):
                    if path is None:
                        continue
                    names = (_markdown_path(path), path) if obsidian_links.names_attachment(token) else (_markdown_path(path),)
                    for name in names:
                        if self._exact_paths(self.census.paths(held_fs.vault_name_key(name)), name):
                            self._directly_named(name, editor=True)
        retired = {path for disk in self._directly.values() if disk is not None for path in disk.retired}
        # A gate that a request shares checks each spelling once: the request reads one store revision.
        retired -= self._checked_retired
        if retired:
            canonical = {path: self._editor_path(path) or path for path in retired}
            owned = artifact_census.stored_paths(self.vault_root, retired.union(canonical.values()))
            self._confirmed_retired |= frozenset(
                path for path, managed in canonical.items() if path not in owned and managed not in owned
            )
            self._checked_retired |= retired
            self._wikilinks.clear()
            self._wikilink_verdicts.clear()
            self._answers.clear()
        if tokens:
            self._prepare_listed_filings(tokens)

    def _prepare_listed_filings(self, tokens: Iterable[str]) -> None:
        """Read the stored companions of the response's attachment links together."""
        proposed: dict[str, None] = {}
        for token in tokens:
            request_budget.checkpoint()
            if not obsidian_links.names_attachment(token):
                continue
            rooted = f"{self.link_root}{token}"
            legacy = self._legacy_spelling(token)
            # Exact files win before any suffix filing is consulted.
            if self._exact_file_paths(rooted) != set():
                continue
            proposed.update(dict.fromkeys(self._exact_filing_paths(rooted)))
            proposed.update(dict.fromkeys(self._link_filings.resolve(token).paths))
            if legacy is not None and legacy != rooted:
                proposed.update(dict.fromkeys(self._exact_filing_paths(legacy)))
                if self.link_root:
                    proposed.update(dict.fromkeys(self._link_filings.resolve(legacy.removeprefix(self.link_root)).paths))
        unread = [logical for logical in proposed if logical not in self._filed]
        with self._filing_batch(unread):
            for logical in unread:
                request_budget.checkpoint()
                self._filing(logical)

    def _retired(self, disk: artifact_census.DiskMatches) -> frozenset[str]:
        if not disk.retired or not self._store_mode():
            return disk.retired
        # A spelling that the batch did not check may still name an unprojected canonical page.
        return disk.retired & self._confirmed_retired

    def _editor_path(self, path: str) -> str | None:
        """Return the store spelling of an editor path, using only the verified wrapper alias."""
        if path.startswith(self.link_root):
            return path
        if path.startswith(self.link_disk_root):
            return self.link_root + path[len(self.link_disk_root):]
        return None

    def _exact_paths(self, paths: Iterable[str], token: str) -> set[str]:
        key = held_fs.vault_name_key(token)
        return {page for path in paths if (page := self._editor_path(path)) is not None
                and held_fs.vault_name_key(page) == key}

    def _exact_file_paths(self, token: str) -> set[str] | None:
        key = held_fs.vault_name_key(token)
        indexed = self.census.paths(key)
        found = self._exact_paths(indexed, token)
        # A published census can predate the literal spelling even when it knows a normalised equivalent.
        if self.census.published:
            directly_named = self._directly_named(token, editor=True)
            if directly_named is None:
                return None
            if retired := self._retired(directly_named):
                found = self._exact_paths((path for path in indexed if path not in retired), token)
            found.update(self._exact_paths(directly_named.paths, token))
        found.update(self._exact_paths(self.tombstone_paths.get(key, ()), token))
        return found

    def _exact_link_path(self, token: str) -> tuple[str, ...] | None:
        found = self._exact_file_paths(token)
        if found is None:
            return None
        if found:
            return tuple(sorted(found))
        return self._with_filings((), self._exact_filing_paths(token))

    def _exact_filing_paths(self, token: str) -> tuple[str, ...]:
        return tuple(sorted(self._exact_paths(self.filings.paths(held_fs.vault_name_key(token)), token)))

    def _legacy_spelling(self, token: str) -> str | None:
        if self.link_root:
            return self._editor_path(token)
        return managed_form(token)

    def _link_candidates(self, token: str, sibling: str | None) -> tuple[str, ...] | None:
        """The artifacts a wikilink can open, using its literal page spelling."""
        rooted = f"{self.link_root}{token}"
        names = (rooted, sibling)
        legacy = self._legacy_spelling(token)
        if not self.link_root:
            # Below the wrapper this spelling is a trailing match, alongside any other trailing matches.
            return self._editor_candidates(token, names, extra_suffix=legacy if legacy not in names else None)
        if (found := self._editor_candidates(token, names)) != ():
            return found
        # Try stored wrapper spellings only after the actual editor namespace has no match.
        if legacy is None:
            return ()
        return self._editor_candidates(legacy.removeprefix(self.link_root), (legacy,))

    def _including_suffix(self, paths: tuple[str, ...] | None, extra: str | None) -> tuple[str, ...] | None:
        if paths is None or extra is None:
            return paths
        exact = self._exact_link_path(extra)
        if exact is None:
            return None
        disk = self._directly.get((extra, True))
        if disk is not None:
            retired = self._retired(disk)
            if retired:
                canonical = {self._editor_path(path) for path in retired}
                paths = tuple(path for path in paths if path not in canonical)
        return tuple(dict.fromkeys((*paths, *exact))) if exact else paths

    def _editor_candidates(
        self, lookup: str, names: tuple[str | None, ...], *, extra_suffix: str | None = None,
    ) -> tuple[str, ...] | None:
        spellings = tuple(dict.fromkeys(page for path in names if path is not None
                                        and (page := self._editor_path(path)) is not None))
        if obsidian_links.names_attachment(lookup):
            for path in spellings:
                if obsidian_links.visible_attachment(path) and (exact := self._exact_link_path(path)) != ():
                    return exact
            originals = self._with_filings(
                self._link_files.resolve(lookup).paths, self._link_filings.resolve(lookup).paths,
            )
            extra_attachment = extra_suffix if extra_suffix and obsidian_links.visible_attachment(extra_suffix) else None
            originals = self._including_suffix(originals, extra_attachment)
            if originals != ():
                return originals
        for path in spellings:
            markdown = _markdown_path(path)
            if obsidian_links.visible(markdown) and (exact := self._exact_link_path(markdown)) != ():
                return exact
        extra_page = None
        if extra_suffix is not None:
            markdown = _markdown_path(extra_suffix)
            if obsidian_links.visible(markdown):
                extra_page = markdown
        return self._including_suffix(self._link_pages.resolve(lookup).paths, extra_page)

    def _filing(self, logical: str) -> tuple[str, ...] | None:
        """The path that a reference to the original at `logical`, a path the census lists no file at, is judged on.

        The page `<logical>.md` proposed it. A pooled filing keeps no file at its path, and that path is decided as
        an ordinary file's is, from the shared object's held metadata, as its download is. An original that the page
        binds but whose bytes are elsewhere, such as an evicted one, is judged on the page. A page that binds no
        original, such as a note with a dot in its name, gives no path, and an unreadable page gives `None`.
        """
        if logical not in self._filed:
            companion = f"{logical}.md"
            try:
                bound = originals.bound_companion(self.vault_root, logical)
                if bound is None or bound[0] != companion:
                    self._filed[logical] = ()
                else:
                    pooled = originals.pooled(self.vault_root, logical) is not None
                    self._filed[logical] = (logical if pooled else companion,)
            except (OSError, ValueError, reserved_paths.ReservedPathLeafError):
                self._filed[logical] = None  # An unreadable page cannot prove it binds nothing; withhold the mention.
        return self._filed[logical]

    def _with_filings(self, found: Iterable[str], proposed: tuple[str, ...]) -> tuple[str, ...] | None:
        """`found`, and the originals among the census's `proposed` filings that their pages bind.

        A proposed original that an ordinary file holds is in `found` already. `None` means one page was unreadable.
        """
        judged = set(found)
        unread = [logical for logical in proposed if logical not in judged and logical not in self._filed]
        with self._filing_batch(unread):
            for logical in proposed:
                request_budget.checkpoint()
                if logical not in judged:
                    filed = self._filing(logical)
                    if filed is None:
                        return None
                    judged.update(filed)
        return tuple(sorted(judged))

    def _filing_batch(self, unread: Sequence[str]) -> AbstractContextManager[None]:
        if len(unread) < 2 or not self._store_mode():
            return nullcontext()
        companions = (path for logical in unread for path in originals.companion_paths(logical))
        return reserved_paths.prefetch_generic_pages(self.vault_root, companions, max_bytes=8 * 1024 * 1024)

    @staticmethod
    def _unwrap(value: str) -> tuple[str, bool]:
        token = value.strip()
        wikilink = token.startswith("[[") and token.endswith("]]")
        if wikilink:
            page, _anchor = vault.split_wikilink_target(token)
            return page, True
        # A sentence can put punctuation next to a path. Inside a wikilink it belongs to the page name.
        token = token.split("#", 1)[0].strip().strip("\"'").rstrip(".,;:!?")
        return token, False

    def _identity_paths(self, memory_id: str) -> tuple[str, ...] | None:
        """The pages that hold `memory_id`, or None when a pending page can hold it.

        Without a current projection a lookup can walk the vault, so a view asks for all ids of its texts at once.
        """
        self._ensure_index()
        if self._by_view:
            if memory_id not in self._identities:
                self._identities.update(self._paths_of_identities({memory_id, *self._unread_identities} - self._identities.keys()))
                self._unread_identities.clear()
            return self._identities.get(memory_id, ())
        return self._paths_of_identities((memory_id,)).get(memory_id, ())

    def _paths_of_identities(self, memory_ids: Iterable[str]) -> dict[str, tuple[str, ...] | None]:
        # Redaction keeps raw hidden-owner evidence after pending withdrawal.
        # Potentially visible uncertainty omits the token, not admitted material.
        memory_ids = tuple(memory_ids)
        owners = memory_refs.paths_for_optional_references_read_only(
            self.vault_root, memory_ids,
            admit_pending_paths=lambda paths: pending_identity_candidates(
                self.vault_root, paths, principal=self.who, purpose=self.purpose,
            ),
            serve_stale=self._by_view,
        )
        for memory_id, path in self._stored_collections(memory_ids):
            if (paths := owners.get(memory_id, ())) is not None and path not in paths:
                owners[memory_id] = tuple(sorted((*paths, path)))
        return owners

    def _stored_collections(self, memory_ids: tuple[str, ...]) -> list[tuple[str, str]]:
        """The identity and the manifest's path of each collection of the store among `memory_ids`.

        A collection that was created in the store has no page row, so only its own row says whose identity it is. The
        owner's gate does not ask: it keeps a reference that it cannot place.
        """
        from ..vault_store import read

        if not memory_ids or not self._by_view or not self._store_mode():
            return []
        with read.snapshot(self.vault_root) as view:
            return view.connection.execute(
                "SELECT collection_id, manifest_path FROM collections WHERE collection_id IN (SELECT value FROM json_each(?))",
                (json.dumps(memory_ids),),
            ).fetchall()

    def resolve(
        self, value: str, *, directory: str | None = None, legacy_wikilink: bool = False,
    ) -> tuple[str, ...] | None:
        self._ensure_index()
        token, wikilink = self._unwrap(value)
        if lifecycle.is_tombstoned_in(self.tombstones, token):
            return (token,)
        lowered = token.casefold()
        if memory_refs.has_ref_prefix(lowered):
            memory_id = memory_refs.parse_memory_ref(token)
            if memory_id is None:
                return ()
            paths = self._identity_paths(memory_id)
            if paths is None:
                return None
            if len(paths) != 1:
                return ()
            token = paths[0]
        else:
            token = _context_path(token)
        authored = token
        if not wikilink or legacy_wikilink:
            token = unquote(token)
        decoded_link = wikilink and token != authored
        token = _literal_path(token)
        if not token:
            return ()
        sibling = f"{directory.rstrip('/')}/{token}" if directory and "/" not in token else None
        if wikilink and (not legacy_wikilink or decoded_link):
            key = token, sibling
            if key not in self._wikilinks:
                self._wikilinks[key] = self._link_candidates(token, sibling)
            candidates = self._wikilinks[key]
            if candidates != () or not legacy_wikilink:
                return candidates
        # Each lookup also takes the originals that a pooled archive keeps no file for, so that a reference to one
        # resolves to the same paths as a reference to an ordinary file would. `None` withholds the reference.
        if (direct := self._paths_for(token)) != ():
            return direct
        if sibling is not None and (direct := self._paths_for(sibling)) != ():
            return direct
        if "/" not in token:
            key = held_fs.vault_name_key(token)
            if (named := self._with_filings(self.census.names(key), self.filings.names(key))) != ():
                return named
            if wikilink or "." not in token:
                key = held_fs.vault_name_key(Path(token).stem)
                if (stemmed := self._with_filings(self.census.stems(key), self.filings.stems(key))) != ():
                    return stemmed
        if self.census.published:
            # A published census lists no directory, so a file created a moment
            # ago may be missing from it. A token with the shape of a vault path
            # names its file exactly, so one check on disk settles it.
            for shaped in (token, sibling):
                if shaped is not None and "/" in shaped:
                    named = self._directly_named(shaped)
                    if named is None:
                        return None
                    if named.paths:
                        return tuple(sorted(named.paths))
        if "/" in token and (rooted := managed_form(token)) != token:
            return self._paths_for(rooted)
        return ()

    def _permits(self, rel_path: str) -> bool:
        if lifecycle.is_tombstoned_in(self.tombstones, rel_path):
            self.verdicts[rel_path] = False
            return False
        if _access_withholds(self.vault_root, rel_path, self.who):
            # Like a reference to an absent page, which stays as written in a vault without rules
            # (`_named_as_absent`).
            return self._policy_empty()
        if not content_permits(self.vault_root, rel_path, self.who):
            return False
        cached = self.verdicts.get(rel_path)
        if cached is not None:
            return cached
        from ..collection_store import ownership

        if self._asking is not None or self._unasked:
            if ownership.relevant(rel_path):
                if self._asking is not None:
                    self._asking[rel_path] = None
                    return False
                self._announce_candidates()
        if self.fail_closed:
            _record_blocked_outcome(self.who.audience_id)
            allowed = False
        elif self.judges_view() and ownership.relevant(rel_path):
            # A read of a collection's file is refused until the store has written it again. Its name depends on the
            # stored page alone, and the name is what a reference gives out.
            allowed = _release_level_for_path_only_snapshot(
                self.vault_root, rel_path, principal=self.who, purpose=self.purpose, policy=self.policy,
                tombstones=self.tombstones, place_by_bytes=True,
            ) >= RELEASE_FLOOR
        elif self.release is not None and _held_fast_evidence(self.vault_root, rel_path) is None:
            allowed = self.release(rel_path)  # It reads the page, which the held proof of a report row makes needless.
        else:
            decision = _decide_path(
                self.vault_root,
                rel_path,
                policy=self.policy,
                principal=self.who, audience=self.who.audience_id,
                purpose=self.purpose,
                grants_hash=self.grants_hash,
                authorization_session=self.who.authorization_session_id,
                authorization_context=self.who.verified_authorization_session,
                tombstones=self.tombstones,
            )
            allowed = decision is not None and decision.level >= RELEASE_FLOOR
            _outcome_for_decision(
                self.vault_root,
                rel_path,
                decision=decision,
                policy=self.policy,
                audience=self.who.audience_id, principal=self.who,
                outcome="released" if allowed else "withheld",
                purpose=self.purpose,
            )
        self.verdicts[rel_path] = allowed
        return allowed

    def _announce_candidates(self) -> None:
        """Name every page of a collection store that the texts under the gate can lead to, so that the store decides
        them in one request. A page that counts as unseen while they are found leads to each later candidate too."""
        texts, self._unasked = self._unasked, []
        self._asking = {}
        try:
            for text in texts:
                self._unanswered_spans(text)
            announce(self._asking)
        finally:
            self._asking = None

    def _protected_lines(self, text: str) -> tuple[str, list[str]]:
        """`text` with each raw-protected line it may not read replaced by the marker, and those lines."""
        if (raw_protection.PREFIX in text.casefold()
                and not unrestricted_content_access(self.vault_root, self.who)):
            # The token is recognizable even in an orphan/bare-name citation.
            # Full path strings can prove an exact release without a corpus census.
            if not raw_protection.marked(text) or not content_permits(self.vault_root, text, self.who):
                lines = text.split("\n")
                hidden = [line for line in lines
                          if raw_protection.PREFIX in line.casefold() and not self._releases_protected(line)]
                return "\n".join(UNAVAILABLE_REFERENCE if line in hidden else line for line in lines), hidden
        return text, []

    def _releases_protected(self, line: str) -> bool:
        """Whether each raw-protected name in `line` is the file name of an artifact released to this caller."""
        if not self.judges_view():
            return False
        self._ensure_index()
        names = [name.rstrip(".") for name in _PROTECTED_NAME.findall(line)]
        # A spelling that only case folding shows is not found above, so its line stays hidden.
        return (len(names) == line.casefold().count(raw_protection.PREFIX)
                and all(self._visible_name(name) for name in names))

    def _seen(self, candidates: Iterable[str] | None) -> bool:
        """Whether the caller may see one of `candidates`. A spelling that the file has left counts as its new one."""
        for path in candidates or ():
            if path in self._confirmed_retired:
                disk = self._directly_named(path)
                if disk is not None and any(self._permits(live) for live in disk.paths if live != path):
                    return True
            elif self._permits(path):
                return True
        return False

    def _answered(self, page: str, wikilink: bool) -> bool:
        """Whether an artifact the caller may see answers a reference, or the reference names no artifact at all.

        The answer follows from the text and the visible artifacts alone, so a withheld page cannot change it. `resolve`
        stops at the first tier that names any artifact, which a withheld one can be; every later tier is therefore
        asked too.
        """
        if not page.strip("."):
            return True  # An anchor of the page that holds the link, or the `[[...]]` of a syntax example.
        if self.exempt and (canonical := _canonical_reference(page)) is not None and (
                canonical[0] in self.exempt or _kb_stripped(canonical[0]) in self.exempt):
            return True  # The caller sent this path, so its echo tells nothing.
        key = page, wikilink
        if self._asking is not None and key not in self._answers:
            return self._find_answer(page, wikilink)
        if key not in self._answers:
            self._answers[key] = self._find_answer(page, wikilink) or self._shipped(page)
        return self._answers[key]

    @staticmethod
    def _shipped(page: str) -> bool:
        """Whether the product's own contracts and examples write this reference, whatever the vault holds."""
        named = _canonical_reference(page.rstrip("/"))
        return named is not None and not _shipped_keys().isdisjoint((named[0], _kb_stripped(named[0])))

    def _find_answer(self, page: str, wikilink: bool) -> bool:
        self._ensure_index()
        page = page.replace("\\", "/")
        if (lead := _PATH_LEAD.match(page)) is not None:
            page = page[lead.end():]
        if (root := next(self._root_spellings(page), None)) is not None and page.startswith("/", root.start() - 1):
            page = page[root.start():]  # An absolute path of a file in the vault.
        if memory_refs.has_ref_prefix(page):
            memory_id = memory_refs.parse_memory_ref(page)
            # A page that the caller may see answers, although a withheld page holds the same identity.
            if memory_id is None:
                return _CUT_MEMORY_ID.fullmatch(page.rsplit("/", 1)[-1].rstrip("\u2026")) is None
            paths = self._identity_paths(memory_id)
            return self._holds_identity(memory_id) if paths is None else self._seen(paths)
        if "://" in page and context_refs.encoded_path(page) is None:
            return True  # An address, or a product reference in a namespace that names no artifact.
        name = _context_path(page)
        if name.endswith("/"):
            return self._visible_folder(name)
        if self._visible_path(name) or self._seen(self.resolve(page)):
            return True
        if "://" in page and self._visible_folder(name):
            return True
        if not wikilink:
            return False
        link = f"[[{page}]]"
        return (self._seen(self.resolve(link)) or self._seen(self.resolve(link, legacy_wikilink=True))
                or self._visible_name(name) or self._visible_title(name) or self._names_readable_row(page))

    def _names_readable_row(self, page: str) -> bool:
        """Whether a link writes the file path that a row had before its collection moved to the store, and the caller
        may read that row. A withheld row, a path that no row had and a store that cannot answer all say no.

        The rows of all links in the prepared texts are decided together, one release decision for each collection.
        """
        from .. import structured_collections as collections
        from ..cli_ops import OpError
        from ..collection_store import aliases
        from ..collection_store.connection import STORE_BUSY

        if page not in self._rows_named:
            asked = {page, *self._unread_rows} - self._rows_named.keys()
            keys = {text: vault.wikilink_page_key(_context_path(text)) for text in asked}
            try:
                named = aliases.stored_link_targets(
                    self.vault_root, {key for key in keys.values() if key}, reader=(self.who, self.purpose))
            except (ValueError, RuntimeError, OpError) as error:
                # Only a path that a collection owns asks the store, so an error would say that the row exists.
                if getattr(error, "code", None) not in {collections.STORE_UNAVAILABLE, STORE_BUSY}:
                    raise
                named = {}
            self._rows_named.update((text, key in named) for text, key in keys.items())
            self._unread_rows.clear()
        return self._rows_named[page]

    def name_owners(self, value: Any) -> None:
        """Keep each path that an entry of the answer prints beside a memory reference, for `_holds_identity`."""
        if isinstance(value, Mapping):
            path = value.get("path")
            for item in value.values():
                if isinstance(item, str) and isinstance(path, str) and memory_refs.names_reference(item):
                    memory_id = memory_refs.parse_memory_ref(item.split("#", 1)[0])
                    if memory_id is not None and path not in (owners := self._owners.setdefault(memory_id, set())):
                        owners.add(path)
                        self._answers = {key: seen for key, seen in self._answers.items()
                                         if seen or memory_refs.parse_memory_ref(key[0]) != memory_id}
                self.name_owners(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.name_owners(item)

    def _holds_identity(self, memory_id: str) -> bool:
        """Whether a page that the answer names beside `memory_id` holds it, while a pending page can hold it too.

        That page's own text settles its identity. No other owner is known then, so any other reference stays unanswered.
        """
        for path in self._owners.get(memory_id, ()):
            page = find_corpus.CACHE.get(self.vault_root / path, self.vault_root) if self._seen((path,)) else None
            if page is not None and memory_refs.read_identity(page.frontmatter).id == memory_id:
                return True
        return False

    def _visible_path(self, path: str) -> bool:
        """Whether `path` is a visible artifact's own path, with or without the managed root, its suffix and encoding."""
        for spelling in dict.fromkeys((path, unquote(path))):
            token = _literal_path(spelling)
            for form in dict.fromkeys((token, managed_form(token))) if token else ():
                found = self._paths_for(form)
                if self._seen((_markdown_path(form),) if found == () and self._store_holds(form) else found):
                    return True
        return False

    def _store_holds(self, form: str) -> bool:
        """Whether the store holds a page at `form`. The census misses a stored page whose file is gone from disk."""
        return _markdown_path(form).removesuffix(obsidian_links.MARKDOWN_SUFFIX) in self._stored_pages()

    def _stored_pages(self) -> Collection[str]:
        """The path of each page that the store holds, without its suffix. Nothing here reads or builds from the disk."""
        from .. import semantic_contract
        from ..vault_store import read

        if self._page_paths is None:
            if not self._store_mode():
                self._page_paths = frozenset()
            elif (resident := semantic_contract.current_store_writer_resolver(self.vault_root)) is not None:
                self._page_paths = resident.full_paths
            else:
                with read.snapshot(self.vault_root) as view:
                    self._page_paths = frozenset(
                        path.removesuffix(obsidian_links.MARKDOWN_SUFFIX) for path in view.page_paths())
        return self._page_paths

    def _visible_name(self, page: str) -> bool:
        """Whether a visible artifact's path ends with `page` at a folder boundary, with or without its suffix."""
        self._ensure_index()
        for spelling in dict.fromkeys((page, unquote(page))):
            token = _literal_path(spelling)
            if not token:
                continue
            tail = "/" + held_fs.vault_name_key(token)
            name = token.rsplit("/", 1)[-1]
            for aliases, filed in ((self.census, False), (self.filings, True)):
                key = held_fs.vault_name_key(name)
                found = [path for path in dict.fromkeys((*aliases.names(key), *aliases.stems(key)))
                         if any(f"/{held_fs.vault_name_key(form)}".endswith(tail)
                                for form in (path, path[:-len(PurePosixPath(path).suffix) or None]))]
                if "/" not in token:
                    found.extend(aliases.stems(held_fs.vault_name_key(Path(token).stem)))
                if any(self._seen(self._filing(path) if filed else (path,)) for path in found):
                    return True
        return False

    def _visible_title(self, page: str) -> bool:
        """Whether a visible page holds `page` as its title or left it as a former path.

        The title index can be cold. The link then counts as unanswered, as a link that no page answers does.
        """
        titles = self._title_index()
        return titles is not None and self._seen(vault.wikilink_candidate_paths(page, self.vault_root, titles))

    def _title_index(self) -> vault.WikilinkResolver | None:
        from .. import find, page_names

        if not self._titles_read:
            try:
                self._titles = page_names._default_resolver(self.vault_root)
            except find.RetrievalIndexWarming:
                self._titles = None
            self._titles_read = True
        return self._titles

    def _visible_folder(self, path: str) -> bool:
        """Whether a folder holds an artifact the caller may see. A folder of withheld pages alone reads as absent."""
        self._ensure_index()
        key = held_fs.vault_name_key(_literal_path(unquote(path)))
        if self._asking is not None:
            return self._folders.get(key, True)  # A folder can lead to any number of pages, so it names none.
        if key not in self._folders:
            self._folders[key] = bool(key) and any(
                self._seen(self._below(form)) for form in dict.fromkeys((key, managed_form(key))))
        return self._folders[key]

    def _folder_tree(self) -> tuple[list[tuple[str, list[str]]], ...]:
        """The files of the vault, by folder and alone, then the pages of the store, each sorted by name key.

        The census lists files, and a stored page's can be gone. The lists are built once, so that a folder that does
        not exist costs a search and no walk.
        """
        if not self._tree:
            census = self.census
            added = () if census.overlay is None else (rel for rels in census.overlay.by_path.values() for rel in rels)
            listed = [(f"{held_fs.vault_name_key(directory)}/", [f"{directory}/{name}" for name in listing.files])
                      for directory, listing in census.base.listings.items() if directory]
            loose = [(held_fs.vault_name_key(rel), [rel]) for rels in (census.base.unprojected, added) for rel in rels]
            stored = [(held_fs.vault_name_key(path), [f"{path}{obsidian_links.MARKDOWN_SUFFIX}"])
                      for path in self._stored_pages()]
            self._tree = tuple(sorted(entries, key=operator.itemgetter(0)) for entries in (listed, loose, stored))
        return self._tree

    def _below(self, folder: str) -> Iterator[str]:
        """The files and stored pages below `folder`."""
        prefix = f"{held_fs.vault_name_key(folder)}/"
        for entries in self._folder_tree():
            for index in range(bisect.bisect_left(entries, prefix, key=operator.itemgetter(0)), len(entries)):
                if not entries[index][0].startswith(prefix):
                    break
                yield from entries[index][1]

    def _names_vault_path(self, run: str, cut: bool) -> bool:
        """Whether a run of path characters is written as a path from the vault's or the managed root's top.

        Prose joins words with slashes and cites files of other trees, so the run must start at a folder the caller may
        see and go below it, to a file name with a suffix, at least two folders down, or to an ellipsis (`cut`).
        """
        first, _, rest = unquote(run).partition("/")
        if not rest:
            return False
        if held_fs.vault_name_key(first) == held_fs.vault_name_key(managed_root_rel()):
            return True
        return (cut or "/" in rest or _has_file_suffix(rest)) and self._visible_folder(first)

    def _unanswered_destinations(self, text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        """The Markdown and HTML destinations of `text` that name no visible artifact, and every other one.

        A destination names a file whatever its suffix, so it is judged where prose of the same words is not.
        """
        blocked: list[tuple[int, int]] = []
        kept: list[tuple[int, int]] = []
        code: str | None = None
        # nosemgrep: ep-lexical-intent -- The pattern reads the fixed syntax of Markdown and HTML, not what a person meant.
        for match in _DESTINATION.finditer(text):
            request_budget.checkpoint()
            start, end = match.span(match.lastindex or 0)
            written = text[start:end]
            if match.lastindex == 2:
                if text.startswith(")", end):
                    written = _without_link_title(written)
                else:
                    # A text that ends inside the link has no closing parenthesis. A file name can hold spaces, so
                    # nothing shows where it ends unless its first word already names something.
                    word = re.split(r"\s", written, maxsplit=1)[0]
                    if "/" not in written or self._answered(word, True) or self._visible_folder(word):
                        written = word
            end = start + len(written)
            page = re.split(r"[#?]", written, maxsplit=1)[0].strip()
            if not page or _SCHEME.match(page):
                continue
            if "/" not in page and not _has_file_suffix(page):
                if match.lastindex == 2 and " " in page:
                    continue  # Markdown reads no link here.
                # A subscript and a call in code read as a link; a bare word there names no file.
                code = vault._mask_code_spans(text) if code is None else code
                if code[match.start()] != text[match.start()]:
                    continue
            answered = self._answered(page, True) or self._visible_folder(page)
            (kept if answered else blocked).append((start, end))
        for match in _EDITOR_ADDRESS.finditer(text):
            address = urlsplit(match.group())
            named = parse_qs(address.query)
            pages = [page for values in named.values() for page in values if "/" in page or _has_file_suffix(page)]
            pages += named.get("file", [])
            # `obsidian://vault/<name>/<page>` and `obsidian:///<absolute path>` name the page in the path.
            pages.append(unquote(address.path).lstrip("/").partition("/")[2] if address.netloc else unquote(address.path))
            (kept if all(self._answered(page, True) for page in pages if page) else blocked).append(match.span())
        return blocked, kept

    def _unanswered_paths(self, text: str, skipped: Sequence[tuple[int, int]],
                          named: list[tuple[int, int]]) -> list[tuple[int, int]]:
        """The spans of `text` outside `skipped` that are written as a vault path and name no visible artifact.

        `named` takes the whole of each path that only the end of is in the result.

        A folder or a file name can hold any character, so only a file ending shows where a path ends. A path from the
        managed root or from a visible top folder goes on to the next one in its line. It stays where a visible file
        answers it, and it ends before a later path that a visible file answers, and at the mark that closes a bracket,
        a quote or a code span around it. Else the visible page or folder that it starts with stays
        (`_visible_start`), and the marker covers the rest. So the marker can cover other words too, whether or not a
        page is hidden. A path without a file ending ends as `_named_end` says, or at the cut of an excerpt whose page
        is not known.
        A bare file name is ordinary prose and is kept: marking one only where a page answers it would confirm the name.
        """
        text = text.replace("\\", "/")  # Either slash separates folders. The length stays, so the spans hold.
        runs = {run.start(): run.end() for run in _PATH_TEXT.finditer(text) if _FOLDER_END.search(run.group())}
        rooted = set()
        for root in self._root_spellings(text):
            run = _PATH_TEXT.match(text, root.end())
            runs[root.start()] = root.end() if run is None else run.end()
            rooted.add(root.start())
        if not runs:
            return []
        starts = sorted(runs)
        endings = _PathEndings(text)
        longest = self._longest_path()
        visible_at: dict[int, list[int]] = {}
        blocked: list[tuple[int, int]] = []
        resume = 0
        covers = sorted(skipped)
        for at, start in enumerate(starts):
            request_budget.checkpoint()
            if start < resume:
                continue
            end = start + len(text[start:runs[start]].rstrip("."))
            later_cover = bisect.bisect_right(covers, start, key=operator.itemgetter(0))
            if any(end <= cover[1] for cover in covers[max(0, later_cover - 1):later_cover]):
                continue
            # A link or an address that starts later is no part of the path.
            limit = covers[later_cover][0] if later_cover < len(covers) else len(text)
            opened = start + len(text[start:end]) - len(text[start:end].lstrip("./"))
            top = opened if start in rooted else self._top_folder(text, opened, end)
            shown = end
            if top is not None:
                opened = max(top, resume)
                if opened and text[opened - 1] == "`" and (close := text.find("`", opened, limit)) != -1:
                    limit = close
                    if "\n" not in text[opened:close]:
                        shown = max(end, close)  # A code span shows where a path without a file ending ends.
                limit = _closing_mark(text, opened, limit)
                stop = None
                if text[end - 1:end] != "/" or _FOLDER_ONLY.match(text, end) is None and not text.startswith(_ELLIPSIS, end):
                    stop = endings.after(opened, limit)
                    if stop is None and (cut := endings.cut(opened, limit)) is not None and not self._quotes_a_page():
                        limit = stop = cut
                if stop is not None:
                    if stop not in visible_at:
                        visible_at[stop] = [
                            begin for begin in starts[at + 1:bisect.bisect_left(starts, stop)]
                            if stop - begin <= longest and self._visible_path(text[begin:stop])]
                    limit = next((begin for begin in visible_at[stop] if begin > opened), limit)
                    if limit >= stop:
                        line = text.find("\n", stop, limit)
                        furthest = min(limit if line == -1 else line, max(stop, opened + longest))
                        inside = slice(bisect.bisect_right(endings.files, opened), bisect.bisect_right(endings.files, furthest))
                        # An address that stands later in the line would answer for the whole stretch.
                        answered = next((found for found in reversed(endings.files[inside])
                                         if "://" not in text[opened:found] and self._answered(text[opened:found], False)), None)
                        if answered is None:
                            whole = opened + len(text[opened:stop].rstrip())
                            kept, closed = self._visible_start(text, opened, whole)
                            if closed:
                                answered = kept
                            elif kept > opened:
                                blocked.append((kept + len(text[kept:whole]) - len(text[kept:whole].lstrip()), whole))
                                named.append((opened, whole))
                            else:
                                blocked.append((opened, whole))
                        resume = stop if answered is None else answered
                        continue
            if start not in rooted and not self._names_vault_path(text[opened:shown], text.startswith(_ELLIPSIS, end)):
                continue
            answered = self._answered_end(text, opened, end)
            resume = answered if answered is not None else max(end, min(limit, self._named_end(text, opened, end)))
            if answered is None:
                blocked.append((opened, opened + len(text[opened:resume].rstrip())))
        return blocked

    def _top_folder(self, text: str, opened: int, end: int) -> int | None:
        """Where the visible top folder starts that the path of the run `text[opened:end]` is written from, or None.

        The words of the folder's name before its last space stand before the run.
        """
        first = _FOLDER_END.split(text[opened:end], maxsplit=1)[0]
        bare = first.lstrip("_%-")  # Emphasis and a list's dash stand right before a path.
        for name in dict.fromkeys((first, bare)):
            if name and self._visible_folder(name):
                return opened + len(first) - len(name)
        slash = opened + len(first)
        for name in self._tops_with_spaces().get(held_fs.vault_name_key(bare), ()):
            begin = slash - len(name)
            if (begin >= 0 and held_fs.vault_name_key(text[begin:slash]) == name
                    and not text[begin - 1:begin].isalnum() and self._visible_folder(name)):
                return begin
        return None

    def _visible_start(self, text: str, opened: int, stop: int) -> tuple[int, bool]:
        """Where the longest visible page or folder ends that the path `text[opened:stop]` starts with, `opened` for
        none, and whether the text itself ends the path there.

        A folder's own slash ends it. A comma or a full stop does not: a name can hold either before a space, and the
        rest would show what the marker hides.
        """
        first = _FOLDER_END.search(text, opened, stop)
        if first is None:
            return opened, False
        ends = [end.start() for end in _STRETCH_END.finditer(text, first.end() + 1, min(stop, opened + self._longest_path()))]
        for end in reversed(ends):
            # A slash that a name follows is not the end of the path.
            if (text[end - 1] != "/" or _FOLDER_ONLY.match(text, end)) and self._visible_path_or_folder(text[opened:end]):
                return end, end == stop or text[end - 1] == "/"
        return opened, False

    def _visible_path_or_folder(self, path: str) -> bool:
        return self._visible_path(path) or self._visible_folder(path)

    def _tops_with_spaces(self) -> Mapping[str, set[str]]:
        """The name key of each top folder whose name is more than one run of path characters, by its last run."""
        if self._spaced_tops is None:
            self._spaced_tops = {}
            root = held_fs.vault_name_key(managed_join(""))
            for entries in self._folder_tree():
                for path, _ in entries:
                    for below in dict.fromkeys((path, path.removeprefix(root))):
                        name, slash, _ = below.partition("/")
                        if slash and _PATH_TEXT.fullmatch(name) is None:
                            self._spaced_tops.setdefault(re.split(r"[^\w.%-]", name)[-1], set()).add(name)
        return self._spaced_tops

    @staticmethod
    def _root_spellings(text: str) -> Iterator[re.Match[str]]:
        """Each place where `text` writes the managed root, its spaces as they are, encoded or escaped."""
        root = managed_join("").rstrip("/")
        if not root:
            return iter(())
        words = r"(?:[ ]|%20|/[ ])".join(re.escape(word) for word in root.split(" "))
        return re.finditer(rf"{words}(?:/|%2F)+", text, re.IGNORECASE)

    def _answered_end(self, text: str, start: int, end: int) -> int | None:
        """Where the longest visible artifact or folder named at `start` ends, at or after `end`, or None for none."""
        if self._answered(text[start:end], False) or self._visible_folder(text[start:end]):
            found = end
        else:
            found = None
        line = text.find("\n", start)
        longest = self._longest_path()
        limit = min(len(text) if line == -1 else line, start + longest)
        stops = {run.start() + len(run.group().rstrip(".")) for run in _PATH_TEXT.finditer(text, end, max(end, limit))}
        if (close := text.find("`", end, limit)) != -1:
            stops.add(close)
        for stop in sorted(stops, reverse=True):
            if stop > end and self._visible_path(text[start:stop]):
                return stop
        return found

    @staticmethod
    def _named_end(text: str, start: int, end: int) -> int:
        """Where a path at `start` that names nothing visible ends. A file name can hold spaces, which end a run."""
        line = text.find("\n", start)
        if start and text[start - 1] == "`":
            close = text.find("`", end, len(text) if line == -1 else line)
            if close != -1:
                return close
        if _has_file_suffix(text[start:end]):
            return end
        rest = _SPACED_NAME_REST.match(text, end)
        if rest is None:
            # Nothing says where the name ends, and its words are what the marker is there to hide.
            rest = _NAME_REST.match(text, end)
        return end + len(rest.group().rstrip())

    def _may_name(self, text: str) -> bool:
        """Whether `text` holds a mark that a form of reference needs. Most stored values are short and hold none."""
        return (self._operation_text or _REFERENCE_MARK.search(text) is not None
                or item_keys.SPELLED.search(text) is not None)

    def _unanswered_spans(self, text: str) -> list[tuple[int, int]]:
        """The spans of `text` that name no artifact the caller may see (`_answered`).

        Only a text with a possible reference needs the index, so an answer without one costs no census walk.
        """
        if not self._may_name(text):
            return []
        blocked = self._written_spans(text)
        if _ENCODED.search(text) is not None:
            addresses = [match.span() for mark in (_ADDRESS, _EDITOR_ADDRESS) for match in mark.finditer(text)]
            decoded, places = _decoded(text, addresses)
            if places:
                blocked += [_written_span(places, start, end) for start, end in self._written_spans(decoded)]
        return blocked

    def _written_spans(self, text: str) -> list[tuple[int, int]]:
        """`_unanswered_spans` of a text as it stands, with nothing decoded."""
        blocked: list[tuple[int, int]] = []
        skipped = [address.span() for address in _ADDRESS.finditer(text)]
        labelled = [match.span() for match in _BRACKETED_LABEL.finditer(text)]
        whole = list(labelled)
        links = []  # A link ends at its brackets, so no path in one goes on after them.
        code: str | None = None
        for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text):
            token = match.group()
            page, wikilink = self._unwrap(token)
            if wikilink:
                whole.append(match.span())
            if self._answered(page, wikilink):
                start = token.find(page, 2) if wikilink and page else -1
                if start != -1:
                    skipped.append((match.start() + start, match.start() + start + len(page)))
                continue
            if wikilink and token[2].isspace() and token[-3].isspace():
                # A shell test in code has a link's brackets, with the spaces that the shell requires.
                if code is None:
                    code = vault._mask_code_spans(text)
                if code[match.start()] != "[":
                    continue
            (links if wikilink else blocked).append(match.span())
        links += [(start, end) for start, end in labelled
                  if not self._answered(self._unwrap(text[start:end])[0], True)]
        blocked += links
        blocked += [match.span() for match in item_keys.SPELLED.finditer(text)
                    if (spelled := item_keys.spelled_text(match.group())) is None
                    or spelled and self._unanswered_spans(spelled)]
        blocked += self._cut_links(text, sorted(whole))
        destinations, kept = self._unanswered_destinations(text)
        blocked += destinations
        named: list[tuple[int, int]] = []
        blocked += self._unanswered_paths(text, [*skipped, *links, *destinations, *kept], named)
        return [*blocked, *self._unanswered_names(text, [*blocked, *named], skipped)]

    def _cut_links(self, text: str, whole: Sequence[tuple[int, int]]) -> Iterator[tuple[int, int]]:
        """The wikilinks that `text` opens and does not close, and the ends of those that it closes and did not open.

        The name in one can be a part of a longer name, so it is marked although a visible page has it. A link whose
        page a `|` or a `#` ends is whole, and is judged. The rest of the line goes too, because nothing shows where the
        name ends. A `[[` that a single `]` closes before other text, or that is right before a backtick, is no link.
        """
        starts = [start for start, _end in whole]

        def inside(at: int) -> bool:
            index = bisect.bisect_right(starts, at) - 1
            return index >= 0 and at < whole[index][1]

        code: str | None = None
        # What the links of one line share is found once, so that a line of many cut links is not read again for each.
        line = stop = last = passage = marked = 0
        in_path = False
        for match in _OPENED_LINK.finditer(text):
            page, start, end = match.group(1), match.start(), match.end()
            if not page.strip() or page.startswith("`") or inside(start):
                continue
            if start >= stop:
                line = text.rfind("\n", 0, start) + 1
                stop = len(text) if (found := text.find("\n", end)) == -1 else found
                last = line + len(text[line:stop].rstrip())
            if start >= passage:
                # A code span, or the whole line. A folder's own name can hold a link's brackets.
                before = text.rfind("`", line, start) + 1 or line
                passage = stop if (found := text.find("`", start, stop)) == -1 else found
                in_path = self._is_visible_path(text[before:passage].strip())
            if in_path:
                continue
            after = text[end:end + 1]
            if after in ("|", "#"):
                if self._answered(page.strip(), True):
                    continue
            elif after == "]":
                if last > end + 1 and not text.startswith(_ELLIPSIS, end + 1):
                    continue
            elif after == "[":
                if not page[-1].isspace() and not text.startswith("[[", end):
                    continue
            if page[0].isspace():
                code = vault._mask_code_spans(text) if code is None else code
                if code[start] != "[":
                    continue  # A shell test that goes on in the next line.
            if after == "[":
                yield start, start + len(text[start:end].rstrip())
            elif last != marked:  # A later link of the line ends where this one ends, and names nothing else.
                marked = last
                yield start, last

        # Only the start of the text and an ellipsis can hide the brackets that open a link, both or the first of them.
        opened: int | None = 0
        cut, half, depth = 0, None, 0
        written = _WRITTEN.search(text)  # The first character after `cut` that is no space.
        for match in _BRACKET_OR_CUT.finditer(text):
            letter = match.group()
            if letter == "\n":
                opened, cut, half, depth = None, -1, None, 0
            elif letter == "[":
                if (cut != -1 and written is not None and written.start() >= match.start()
                        and not text.startswith("[", match.end())):
                    half = match.start()
                else:
                    depth += 1
            elif letter != "]":
                if not inside(match.start()):
                    if (half is not None and text[half + 1:match.start()].strip()
                            and not text.startswith("]", match.end())):
                        yield half, match.start()
                    opened, cut, half, depth = match.end() if opened is None else opened, match.end(), None, 0
                    written = _WRITTEN.search(text, cut)
            elif half is not None and not depth and not text.startswith("]]", match.start()):
                half = None
            elif depth:
                depth -= 1
            elif opened is not None and text.startswith("]]", match.start()):
                lead = text[opened:match.start()]
                if lead.strip():
                    yield opened + len(lead) - len(lead.lstrip()), match.end() + 1
                opened, cut, half = None, -1, None
        if half is not None and text[half + 1:].strip():
            yield half, len(text)

    def _is_visible_path(self, written: str) -> bool:
        """Whether `written` is the path of a visible artifact."""
        return "/" in written and len(written) <= self._longest_path() and self._visible_path(written)

    def _longest_path(self) -> int:
        """The length of the longest path of the vault with each character encoded, so that a long line is not looked
        up whole."""
        self._ensure_index()
        return 3 * max((literals.longest for literals in self.census.literals), default=0)

    def _unanswered_names(self, text: str, blocked: list[tuple[int, int]],
                          skipped: list[tuple[int, int]]) -> Iterator[tuple[int, int]]:
        """The bare file names of `text` that the caller may not read: each that `blocked` writes with its folder, and,
        in a text that the operation wrote itself, each that no visible artifact has."""
        hidden = {unquote(name) for start, end in blocked
                  if "/" in (path := text[start:end].replace("\\", "/").strip("[]<>`"))
                  and _is_file_name(name := path.rsplit("/", 1)[-1])}
        yield from _name_spans(text, hidden)
        if not self._operation_text:
            return
        from .shipped_references import shipped_file_names

        for match in _BARE_FILE_NAME.finditer(text):
            (start, end), name = match.span(), match.group()
            if not _is_file_name(name) or name.lower() in shipped_file_names():
                continue
            if any(low <= start and end <= high for low, high in skipped):
                continue
            if not self._answered(name, False) and not self._visible_name(name):
                yield start, end

    def _blocked_spans(self, text: str) -> list[tuple[int, int]]:
        """The disjoint, ordered spans of `text` that the marker replaces for the caller."""
        if not text or (self._policy_empty() and not self.tombstones):
            return []
        return self._merged(text, self._unanswered_spans(text) if self.judges_view() else self._withheld_spans(text))

    @contextmanager
    def _whole(self) -> Iterator[None]:
        """A block that decides whole stored texts."""
        self._whole_text = True
        try:
            yield
        finally:
            self._whole_text = False

    def _stored_spans(self, text: str) -> list[tuple[int, int]]:
        """`_blocked_spans` of a whole stored text."""
        with self._whole():
            return self._blocked_spans(text)

    def _withheld_spans(self, text: str) -> list[tuple[int, int]]:
        """The spans of `text` that name an artifact withheld from the caller."""
        self._ensure_index()

        def _decision(token: str) -> tuple[bool, str]:
            if self.exempt:
                canonical = _canonical_reference(token)
                # Compare both forms: the caller may have supplied either the
                # KB-relative or the vault-absolute spelling of the same item.
                if canonical is not None and (
                    canonical[0] in self.exempt or _kb_stripped(canonical[0]) in self.exempt
                ):
                    # The caller sent this. Echoing it back tells them nothing;
                    # replacing it tells them the item exists.
                    return False, ""
            wikilink = token.startswith("[[") and token.endswith("]]")
            target = vault.split_wikilink_target(token)[0] if wikilink else ""
            if target in self._wikilink_verdicts:
                return self._wikilink_verdicts[target]
            candidates = self.resolve(token)
            page = target if candidates else ""
            if candidates == () and wikilink:
                # Legacy aliases can redact an unresolved link, but cannot supply a listing destination.
                candidates = self.resolve(token, legacy_wikilink=True)
            withheld = candidates is None or not all(self._permits(rel) for rel in candidates)
            result = (True, "") if withheld else (False, page)
            if target:
                self._wikilink_verdicts[target] = result
            return result

        blocked: list[tuple[int, int]] = []
        admitted_pages: list[tuple[int, int]] = []
        for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text):
            token = match.group()
            withheld, page = _decision(token)
            if page:
                start = match.start() + token.index(page, 2)
                admitted_pages.append((start, start + len(page)))
            if withheld:
                blocked.append(match.span())

        # Scan the original text so a filename can span a token that happens to look like a wikilink.
        spans = artifact_census.literal_alias_spans(text, (*self.census.literals, self.tombstone_literals))
        if self.census.published:
            spans = artifact_census.with_path_spans(text, spans)
        pages = iter(admitted_pages)
        admitted = next(pages, None)
        for start, end in spans:
            while admitted is not None and admitted[1] <= start:
                admitted = next(pages, None)
            if admitted is not None and admitted[0] <= start and end <= admitted[1]:
                continue  # The link decision covers its page alone. Aliases, anchors and larger filenames still count.
            if _decision(text[start:end])[0]:
                blocked.append((start, end))
        return blocked

    @staticmethod
    def _merged(text: str, blocked: list[tuple[int, int]]) -> list[tuple[int, int]]:
        # An embed's `!` belongs to the link it marks, so the marker replaces both.
        blocked = [(start - 1, end) if start and text.startswith("![[", start - 1) else (start, end)
                   for start, end in blocked]
        merged: list[tuple[int, int]] = []
        for start, end in sorted(blocked):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    def unavailable_references(self, text: str) -> list[str]:
        """Each passage of `text` that `gate_text` would replace with the marker, in order. Of a `StoredText`, each key,
        entry and passage that a read of its page or row replaces."""
        request_budget.checkpoint()
        if isinstance(text, StoredText):
            gone: list[str] = []
            values = _marked_page_fields(text.values, self, gone) if text.page else text.values
            values = self.without_whole_paths(values, gone)
            return [*gone, *self.unavailable_references("\n".join([*_artifact_texts(values, True), text.body or ""]))]
        text, hidden = self._protected_lines(text)
        return [*hidden, *(text[start:end] for start, end in self._stored_spans(text))]

    def named_paths(self, names: Iterable[str]) -> Iterator[str]:
        """The path of each page that `names` holds, as a path or as a reference of the product."""
        if not self.judges_view():
            return
        held: dict[str, None] = {}
        for name in names:
            encoded = context_refs.encoded_path(name)
            if encoded is not None:
                yield _markdown_path(unquote(encoded.split("#", 1)[0]))
            elif not memory_refs.names_reference(name):
                yield name
            elif (memory_id := memory_refs.parse_memory_ref(name.split("#", 1)[0])) is not None:
                held[memory_id] = None
        for memory_id in held:
            yield from self._identity_paths(memory_id) or ()

    def read_pages(self, paths: Iterable[str]) -> None:
        """Decide the references of each visible page of `paths` over its whole stored text, for `gate_payload`."""
        paths = [path for path in dict.fromkeys(paths) if path not in self._pages]
        if not paths or not self.judges_view():
            return
        self._ensure_index()
        from ..collection_store import ownership

        texts: dict[str, StoredText] = {}
        entries: dict[str, list[Any]] = {}
        announce(path for path in paths if ownership.relevant(path))
        for path in paths:
            self._pages[path] = None
            if self._paths_for(_literal_path(path)) == () and not self._store_holds(path):
                continue  # A text that ends as a file name does names no page.
            page = find_corpus.CACHE.get(self.vault_root / path, self.vault_root) if self._seen((path,)) else None
            if page is not None:
                texts[path] = reference_text(page.frontmatter, page.body, page=True)
                entries[path] = [
                    entry for name in _frontmatter_reference_fields() if (held := page.frontmatter.get(name))
                    for entry in (held if isinstance(held, list) else [held])]
        self.prepare_text(texts.values())
        self._page_texts.update(texts)
        for path, text in texts.items():
            blocked = self.hidden_spans(text)
            # A link that lost its quotes is the one entry of its field, and that entry alone reads as a plain list.
            hidden = [entry for entry in entries[path]
                      if self.names_unanswered(entry) or isinstance(entry, list) and self.names_unanswered([entry])]
            self.without_whole_paths(text.values, hidden)
            if blocked or hidden:
                self._pages[path] = _PageView(text, blocked, hidden)

    def read_parts(self, parts: Iterable[tuple[str, int]]) -> None:
        """`read_pages` for the hidden part pages that hold the rest of a long Source's text, each as its Source's path
        and its number. The Source decides who reads a part."""
        parts = [part for part in dict.fromkeys(parts) if _part_key(*part) not in self._pages]
        if not parts or not self.judges_view():
            return
        self._ensure_index()
        from .. import extraction_parts, preserve

        texts: dict[str, str] = {}
        for path, number in parts:
            self._pages[_part_key(path, number)] = None
            page = find_corpus.CACHE.get(self.vault_root / path, self.vault_root) if self._seen((path,)) else None
            if page is not None and 1 <= number <= (count := extraction_parts.count_of(page.frontmatter)) != 1:
                texts[_part_key(path, number)] = extraction_parts.part_between(
                    self.vault_root, self.vault_root / path, preserve.extracted_text(page.body), number, count)[0]
        self.prepare_text(texts.values())
        self._page_texts.update(texts)
        for key, text in texts.items():
            if blocked := self.hidden_spans(text):
                self._pages[key] = _PageView(text, blocked)

    def hidden_spans(self, text: str) -> list[tuple[int, int]]:
        """The disjoint, ordered spans of a stored `text` that `gate_text` would replace with the marker."""
        lines, _ = self._protected_lines(text)
        blocked = self._stored_spans(text)
        if lines != text:
            at = 0
            for line, shown in zip(text.split("\n"), lines.split("\n"), strict=True):
                if line != shown:
                    blocked = self._merged(text, [*blocked, (at, at + len(line))])
                at += len(line) + 1
        return blocked

    def _without_page_references(self, text: str) -> str:
        """`text` with the marker over each part of a reference that the page it was taken from hides."""
        views = [view for view in self._pages.values() if view is not None]
        if not views:
            return text
        blocked: list[tuple[int, int]] = []
        for match in _CUT_PIECE.finditer(text):
            piece, kept = _flat(match.group())
            lead = len(piece) - len(piece.lstrip())
            piece = piece.strip()
            if len(piece) < _MIN_CUT_PIECE:
                continue
            cut = match.start() > 0 or match.end() < len(text)
            for view in views:
                blocked += [(match.start() + kept[lead + start], match.start() + kept[lead + end - 1] + 1)
                            for start, end in view.hidden(piece, cut)]
        return _marked(text, self._merged(text, blocked))

    def _quotes_a_page(self) -> bool:
        """Whether the text being decided is a stored one, or an excerpt whose every piece stands in a page of the
        answer. That page's whole text has then decided the paths that the cut ends."""
        if self._whole_text or self._excerpt is None:
            return self._whole_text
        if self._quoted is None:
            self._quoted = all(map(self._in_a_page, _CUT_PIECE.finditer(self._excerpt)))
        return self._quoted

    def _in_a_page(self, match: re.Match[str]) -> bool:
        """Whether one page holds each part of a cut piece that stands between the marks of an earlier pass."""
        parts = [_flat(part)[0].strip() for part in match.group().split(UNAVAILABLE_REFERENCE)]
        if any(0 < len(part) < _MIN_CUT_PIECE for part in (parts[0], parts[-1])):
            return False
        return any(all(part in self._flat_page(path) for part in parts) for path in self._page_texts)

    def _flat_page(self, path: str) -> str:
        if path not in self._flat_pages:
            self._flat_pages[path] = _flat(self._page_texts[path])[0]
        return self._flat_pages[path]

    def hides_link(self, name: str) -> bool:
        """Whether a page of the answer links `name` and the caller may not follow the link."""
        if any(view is not None and name in view.printed for view in self._pages.values()):
            return True
        link = re.compile(r"\[\[\s*" + re.escape(_flat(name)[0].strip()) + r"(?=\s*[\]|#]|\.md\b)")
        return (any(view is not None and link.search(view.flat) for view in self._pages.values())
                and not self._answered(self._unwrap(f"[[{name}]]")[0], True))

    def page_line(self, path: Any, line: str) -> str:
        """A line of the page `path` with the marker over each hidden path of a reference field. The line alone does
        not show that the path is a reference."""
        view = self._pages.get(path) if isinstance(path, str) else None
        return line if view is None or view.entries is None else view.entries.sub(UNAVAILABLE_REFERENCE, line)

    def gate_text(self, text: str) -> str:
        request_budget.checkpoint()
        text, _ = self._protected_lines(text)
        return _marked(text, self._blocked_spans(text))

    def reads_as_stored(self, value: Any) -> bool:
        """Whether no text in `value` holds a mark that this gate reads, so that the value needs no walk that copies it."""
        if isinstance(value, str):
            return not self._may_name(value) and raw_protection.PREFIX not in value.casefold()
        if isinstance(value, Mapping):
            return all(map(self.reads_as_stored, value)) and all(map(self.reads_as_stored, value.values()))
        if isinstance(value, (list, tuple, set, frozenset)):
            return _unquoted_link(value) is None and all(map(self.reads_as_stored, value))
        return True

    def all_read_as_stored(self, rows: Iterable[Any]) -> bool:
        """Whether `reads_as_stored` holds for each of `rows`, with one search over the texts of all of them.

        No mark can hold a line break, so a break between two texts neither makes a mark nor hides one, and it
        bounds a spelled key as the end of a text does.
        """
        texts: dict[str, None] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                if not self.reads_as_stored(row):
                    return False
                continue
            for held in (row, row.values()):
                for value in held:
                    if isinstance(value, str):
                        texts[value] = None
                    elif not self.reads_as_stored(value):
                        return False
        return self.reads_as_stored("\n".join(texts))

    def gate_payload(self, value: Any, *, scan_strings: bool = False) -> Any:
        self.prepare_text(_artifact_texts(value, scan_strings))
        return self._gate_payload(value, scan_strings=scan_strings)

    def names_unanswered(self, value: Any) -> bool:
        """Whether an entry of a reference field names, as a path or a link with a folder, no page that the caller may
        see. A path in such an entry is a reference wherever it starts."""
        if not self.judges_view():
            return False
        if isinstance(value, str):
            if _WIKILINK_ANYWHERE.search(value) and not _WIKILINK_ANYWHERE.fullmatch(value.strip()):
                # `gate_text` decides each link where it stands, so only the words beside them are left to judge.
                return self.names_unanswered(_WIKILINK_ANYWHERE.sub(" ", value))
            if value.lstrip().startswith("[["):
                token, _ = _unwrap_reference(value)
                return "/" in token and not self._answered(token, True)
            paths = _entry_page_paths(value)
            return bool(paths) and not any(self._answered(path, True) for path in paths)
        if isinstance(value, Mapping):
            return any(self.names_unanswered(item) for pair in value.items() for item in pair)
        if (link := _unquoted_link(value)) is not None:
            return bool(self.unavailable_references(link))
        return isinstance(value, (list, tuple)) and any(self.names_unanswered(item) for item in value)

    def reference_field(self, value: Any, gone: list[Any] | None = None) -> Any:
        """The value of a frontmatter reference field with the marker in place of each entry that `names_unanswered`.

        The marker stands for the entry, so a caller that writes the field back does not erase one unseen. `gone` takes
        each entry that the marker replaces.
        """
        def shown(entry: Any) -> Any:
            if not self.names_unanswered(entry):
                return entry
            if gone is not None:
                gone.append(entry if isinstance(entry, str) else str(entry))
            return UNAVAILABLE_REFERENCE

        if isinstance(value, Mapping):
            return {shown(key): self.reference_field(item, gone) for key, item in value.items()}
        if _unquoted_link(value) is not None:
            return value if (entry := shown(value)) is value else [entry]
        if isinstance(value, list):
            return [shown(item) for item in value]
        return shown(value) if isinstance(value, str) else value

    def hides_whole_path(self, text: Any, *, place: bool = False) -> bool:
        """Whether `text` is nothing but the path of a page or an attachment, and no file that the caller may see
        answers it (`_names_a_file`)."""
        if not isinstance(text, str) or (path := _names_a_file(text, place=place)) is None:
            return False
        # An anchor or a label may follow a page's path, or belong to the file's name.
        return not any(self._answered(end, True) for end in (path, *_entry_page_paths(path)))

    def without_whole_paths(self, value: Any, gone: list[Any] | None = None) -> Any:
        """The value of a page property or a row field with the marker in place of each key and text that is wholly the
        path of a page or an attachment (`_names_a_file`), where no file that the caller may see answers it. Such a path
        is a reference wherever it starts. `gone` takes each text that the marker replaces."""
        def shown(text: Any) -> Any:
            if not self.hides_whole_path(text):
                return text
            if gone is not None:
                gone.append(text)
            return UNAVAILABLE_REFERENCE

        def walked(item: Any) -> Any:
            if isinstance(item, Mapping):
                return {shown(key): walked(held) for key, held in item.items()}
            return [walked(held) for held in item] if isinstance(item, list) else shown(item)

        return walked(value) if self.judges_view() else value

    def gate_stored(self, value: Any, *, frontmatter: bool = False) -> Any:
        """`gate_payload` of a page's whole body or, with `frontmatter`, of its frontmatter or a value in it."""
        if frontmatter:
            value = self.without_whole_paths(value)
        with self._whole():
            self.prepare_text(_artifact_texts(value, True))
            return self._gate_payload(value, scan_strings=True, frontmatter=frontmatter)

    def _gate_payload(self, value: Any, *, scan_strings: bool, frontmatter: bool = False) -> Any:
        request_budget.checkpoint()
        if isinstance(value, str):
            if not scan_strings:
                return value
            self._excerpt, self._quoted = value, None
            try:
                return self.gate_text(self._without_page_references(value))
            finally:
                self._excerpt = None
        if isinstance(value, Mapping):
            gated: dict[Any, Any] = {}
            for key, item in value.items():
                if isinstance(key, str) and scan_strings:
                    gated_key = self.gate_text(key)
                    if gated_key != key and frontmatter:
                        # The marker stands for the entry, so that a write of what was read does not erase it unseen.
                        gated[gated_key] = self._gate_payload(item, scan_strings=True, frontmatter=True)
                        continue
                    if gated_key != key:
                        # Replacing a key can collide with another withheld
                        # key. Omission is the same fail-closed shape used by
                        # the structural map-key filter.
                        continue
                key_marks_free_text = _artifact_text_key(key)
                gated[key] = self._gate_payload(
                    item, scan_strings=scan_strings or key_marks_free_text,
                    frontmatter=frontmatter or key == "frontmatter",
                )
            return gated
        if isinstance(value, (list, tuple, set, frozenset)):
            if frontmatter and scan_strings and (link := _unquoted_link(value)) is not None:
                return [UNAVAILABLE_REFERENCE] if self.unavailable_references(link) else value
            items = [self._gate_payload(item, scan_strings=scan_strings, frontmatter=frontmatter) for item in value]
            if isinstance(value, tuple):
                rebuild = getattr(type(value), "_make", None)
                return rebuild(items) if rebuild is not None else type(value)(items)
            if isinstance(value, (set, frozenset)):
                return type(value)(items)
            return items
        return value


def _unquoted_link(value: Any) -> str | None:
    """The wikilink that YAML read as nested lists, for `key: [[a page]]` written without quotes, else None."""
    if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], list) or not value[0]:
        return None
    words = []
    for item in value[0]:
        if isinstance(item, Mapping) and len(item) == 1:
            item = ": ".join(str(part) for part in next(iter(item.items())))
        if isinstance(item, (list, Mapping)):
            return None
        words.append(str(item))
    return f"[[{', '.join(words)}]]"


def _flat(text: str) -> tuple[str, list[int]]:
    """`text` with each run of white space as one space, as an excerpt prints it, and where each character stood."""
    kept = [index for index, letter in enumerate(text)
            if not letter.isspace() or index and not text[index - 1].isspace()]
    return "".join(" " if text[index].isspace() else text[index] for index in kept), kept


#: The pieces that a cut text holds between its ellipses.
_CUT_PIECE = re.compile(r"(?:(?!…|\.\.\.)[\s\S])+")
#: Where an excerpt was cut. Three full stops inside a line are prose.
_CUT_MARK = re.compile(r"\u2026|\.\.\.(?=[^\S\n]*(?:\n|$))")
#: The shortest piece that is looked up in its page: a shorter one stands anywhere.
_MIN_CUT_PIECE = 4


class _PathEndings:
    """Where a path that is written in `text` can end, found in one pass over it.

    A page's ending goes before another file's, because a page's name can hold one: `Node.js upgrade.md`.
    """

    def __init__(self, text: str) -> None:
        self._pages: list[int] = []
        self.files: list[int] = []
        self._breaks: list[int] = []  # No path goes on past a line's end or past the longest name.
        self._cuts = [mark.start() for mark in _CUT_MARK.finditer(text)]
        named: dict[str, bool] = {}
        folder = 0
        for step in _PATH_STEP.finditer(text):
            suffix = step.group(1)
            if suffix is None:
                if step.start() - folder > _LONGEST_NAME:
                    self._breaks.append(folder + _LONGEST_NAME)
                if step.group() == "\n":
                    self._breaks.append(step.start())
                folder = step.end()
            elif named.setdefault(suffix, _is_file_name(f"name.{suffix}")):
                self.files.append(step.end())
                if suffix.lower() == obsidian_links.MARKDOWN_SUFFIX[1:]:
                    self._pages.append(step.end())
        self._breaks.append(folder + _LONGEST_NAME)

    def after(self, start: int, limit: int) -> int | None:
        """Where a path that starts at `start` and names its file ends, at `limit` or before, or None."""
        at = bisect.bisect_right(self._breaks, start)
        limit = min(limit, *self._breaks[at:at + 1])
        for endings in (self._pages, self.files):
            at = bisect.bisect_right(endings, start)
            if at < len(endings) and endings[at] <= limit:
                return endings[at]
        return None

    def cut(self, start: int, limit: int) -> int | None:
        """Where the cut stands that ends a path from `start` before its file ending, at `limit` or before, or None."""
        broken = bisect.bisect_right(self._breaks, start)
        at = bisect.bisect_right(self._cuts, start)
        if at < len(self._cuts) and self._cuts[at] <= min(limit, *self._breaks[broken:broken + 1]):
            return self._cuts[at]
        return None


class _PageView:
    """One stored page with the references in it that the caller may not follow, decided over its whole text.

    An answer prints parts of a page: an excerpt, a unit, a matching line, a claim. A part can be cut inside a
    reference or lose the words that make it one, so each part is looked up here and takes the decision of the whole.
    """

    def __init__(self, text: str, blocked: Sequence[tuple[int, int]], entries: Sequence[Any] = ()) -> None:
        """`entries` are the hidden entries of the page's reference fields, and its properties that are a hidden path."""
        self.printed = frozenset(map(str, entries))  # An answer can print an entry that is no text as one.
        paths = {text for text in _strings(entries, keys=True) if "[[" not in text and (_entry_page_paths(text) or _names_a_file(text))}
        spellings = {spelling for entry in paths for spelling in (entry, *_entry_page_paths(entry))}
        named = "|".join(re.escape(spelling) for spelling in sorted(spellings, key=len, reverse=True))
        self.entries = re.compile(rf"(?<![\w/])(?:{named})(?![\w/])") if spellings else None
        self.flat, kept = _flat(text)
        self.spans = [(bisect.bisect_left(kept, start), bisect.bisect_left(kept, end)) for start, end in blocked]

    def hidden(self, piece: str, cut: bool) -> list[tuple[int, int]]:
        """The spans of `piece` that a hidden reference of this page covers, wherever the page holds that piece."""
        found: list[tuple[int, int]] = []
        at = self.flat.find(piece)
        while at != -1:
            request_budget.checkpoint()
            end = at + len(piece)
            first = bisect.bisect_right(self.spans, at, key=lambda span: span[1])
            for start, stop in self.spans[first:bisect.bisect_left(self.spans, end, key=lambda span: span[0])]:
                # A whole word that also stands inside a reference is no part of that reference.
                if cut or start > at or stop < end or (start, stop) == (at, end) and "/" in piece:
                    found.append((max(start, at) - at, min(stop, end) - at))
            at = self.flat.find(piece, at + 1)
        return found


def _artifact_texts(value: Any, scan_strings: bool) -> Iterator[str]:
    """Read the strings that the payload gate can redact."""
    request_budget.checkpoint()
    if isinstance(value, str) and scan_strings:
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and scan_strings:
                yield key
            yield from _artifact_texts(item, scan_strings or _artifact_text_key(key))
    elif scan_strings and (link := _unquoted_link(value)) is not None:
        yield link
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _artifact_texts(item, scan_strings)


def _view_gate(vault_root: Path, *, principal: RequestPrincipal | None, purpose: str | None,
               exempt: frozenset[str] = frozenset(), operation_text: bool = False,
               policy: policy_module.Policy | None = None) -> _ArtifactReferenceGate:
    """The `by_view` gate of one request. The passes that build one answer share its probes and verdicts, so the store
    is asked once. Outside a pinned store request each call builds its own, under the `policy` that its operation reads.
    """
    from ..vault_store import read

    root = Path(vault_root)
    memo = read.request_memo(root)
    if memo is None:
        return _ArtifactReferenceGate(root, principal=principal, purpose=purpose, exempt=exempt, by_view=True,
                                      operation_text=operation_text, policy=policy)
    who = principal if principal is not None else effective_principal()
    key = (_view_gate, _declared_purpose(root, who, purpose), exempt, operation_text)
    held = memo.setdefault(key, [])
    for holder, gate in held:
        if holder == who:
            return gate
    gate = _ArtifactReferenceGate(root, principal=principal, purpose=purpose, exempt=exempt, by_view=True,
                                  operation_text=operation_text, policy=policy)
    held.append((who, gate))
    return gate


def page_lines_by_view(vault_root: Path, path: str, lines: list[str]) -> list[str]:
    """Lines of the stored page `path` as a restricted caller reads them in the page.

    The release boundary reads a list entry that ends in a file name as a path, and drops one only where the file
    exists. So these lines take the caller's view before they leave the operation.
    """
    if not lines or not caller_restricted(vault_root):
        return lines
    gate = _view_gate(vault_root, principal=None, purpose=None)
    gate.read_pages([path])
    return gate.gate_payload(lines, scan_strings=True)


def link_targets_by_view(vault_root: Path, path: str, targets: list[str]) -> list[str]:
    """Targets of links in `path`, each with the marker in its place where a restricted caller reads the marker there."""
    lines = page_lines_by_view(vault_root, path, [_as_link(target) for target in targets])
    return [UNAVAILABLE_REFERENCE if UNAVAILABLE_REFERENCE in line else target
            for target, line in zip(targets, lines, strict=True)]


#: Small enough that one row with a reference sends few others to be read alone.
_ROWS_PER_SEARCH = 32


class StoredValuesByView:
    """How one restricted caller reads stored values: a batch of them goes in, and each comes back with its unanswered
    references marked. The store is asked once for the whole batch. With `rows`, the values are fields of rows."""

    def __init__(self, gate: _ArtifactReferenceGate, *, rows: bool = False) -> None:
        self._gate = gate
        self._rows = rows

    def __call__(self, values: list[Any]) -> list[Any]:
        request_budget.checkpoint()
        # Most rows hold no reference, and a query reads each row of a collection.
        if not self._gate._pages and all(map(self._gate.reads_as_stored, values)):
            return list(values)
        if self._rows:
            values = self._gate.without_whole_paths(values)
        self._gate.prepare_text(_artifact_texts(values, True))
        # As in a page's frontmatter, the marker takes the place of a key, so that a row written back loses none unseen.
        return self._gate._gate_payload(values, scan_strings=True, frontmatter=self._rows)

    def each(self, rows: list[Any]) -> list[Any]:
        """Each of `rows` as a call with that row alone gives it. Most rows hold no reference, so one search clears
        a batch of them, and only a batch with a mark is read row by row."""
        marked: list[Any] = []
        for start in range(0, len(rows), _ROWS_PER_SEARCH):
            batch = rows[start:start + _ROWS_PER_SEARCH]
            if not self._gate._pages and self._gate.all_read_as_stored(batch):
                request_budget.checkpoint()
                marked += batch
            else:
                marked += (self([row])[0] for row in batch)
        return marked

    @property
    def policy(self) -> policy_module.Policy:
        return self._gate.policy

    def ready(self) -> None:
        """Index what the marking reads, for a caller whose own time starts after this."""
        self._gate._ensure_index()

    def frontmatter(self, field: str, value: Any) -> Any:
        """The value at or below the frontmatter `field` as a read of its page shows it."""
        if field in _frontmatter_reference_fields():
            value = self._gate.reference_field(value)
        return (value if not self._gate._pages and self._gate.reads_as_stored(value)
                else self._gate.gate_stored(value, frontmatter=True))


def stored_values_by_view(
    vault_root: Path, *, policy: policy_module.Policy | None = None, rows: bool = False,
) -> StoredValuesByView | None:
    """How a restricted caller reads stored values, for a reader that computes over them before it answers.

    None means that the caller reads stored values as they are. A reader that decides its rows under one `policy`
    passes it, so that the texts in the rows are decided under the same one.
    """
    if not caller_restricted(vault_root):
        return None
    gate = _view_gate(vault_root, principal=None, purpose=None, policy=policy)
    return StoredValuesByView(gate, rows=rows) if gate.judges_view() else None


def text_by_view(vault_root: Path, text: str) -> str:
    """A stored `text` as the caller reads it, for a reader that then lets the caller cut or search it."""
    by_view = stored_values_by_view(vault_root)
    return text if by_view is None else by_view([text])[0]


def hidden_spans_by_view(vault_root: Path) -> Callable[[str], list[tuple[int, int]]] | None:
    """The spans of a stored text that a restricted caller reads as the marker, for a reader that then cuts a window.

    None means that the caller reads stored text as it is.
    """
    if not caller_restricted(vault_root):
        return None
    gate = _view_gate(vault_root, principal=None, purpose=None)
    if not gate.judges_view():
        return None

    def spans(text: str) -> list[tuple[int, int]]:
        gate.prepare_text((text,))
        return gate.hidden_spans(text)

    return spans


def redact_withheld_references(
    vault_root: Path,
    text: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    by_view: bool = False,
    whole: bool = False,
) -> str:
    """Replace any actual vault-artifact reference withheld from the caller.

    `by_view` is for text that is shown to a restricted caller: it replaces an absent page's reference too.
    `whole` says that `text` is a stored page's body, in which no line end is a cut.
    """
    gate = (_view_gate(vault_root, principal=principal, purpose=purpose) if by_view
            else _ArtifactReferenceGate(Path(vault_root), principal=principal, purpose=purpose))
    if whole:
        return gate.gate_stored(text)
    gate.prepare_text((text,))
    return gate.gate_text(text)


class StoredText(str):
    """The text of one stored page or row, with the values that it was made of. A read decides those value by value, so
    a check that counts what the read hides asks the values and not the text."""

    values: Any
    body: str | None
    page: bool


def reference_text(values: Any, body: str | None, *, page: bool = False) -> StoredText:
    """The strings of a row's `values`, or with `page` of a page's frontmatter, one a line, then its body: the text whose
    references a read gates. A page's path in a reference field is written as the link that it is."""
    fields = _frontmatter_reference_fields() if page else ()
    linked = {name: _as_links(value) if name in fields else value for name, value in values.items()} if page else values
    text = StoredText("\n".join([*_artifact_texts(linked, True), body or ""]))
    text.values, text.body, text.page = values, body, page
    return text


def page_reference_text(text: str) -> str:
    """`reference_text` of a page. YAML may fold, quote or escape a link, so its raw text can hide one that the read
    gates in the parsed value. Frontmatter that does not parse is taken as raw text."""
    try:
        frontmatter, body, _ = vault.parse_frontmatter(text, reject_invalid_values=True)
    except vault.FrontmatterError:
        return text
    return reference_text(frontmatter, body, page=True)


#: The ending of a page's path in an entry of a reference field.
_PAGE_ENDING = re.compile(re.escape(obsidian_links.MARKDOWN_SUFFIX) + r"(?=[#|]|$)", re.IGNORECASE)


def _as_links(value: Any) -> Any:
    """The value of a reference field, each page's path in it as the link that it is."""
    if isinstance(value, Mapping):
        return {key: _as_links(item) for key, item in value.items()}
    if isinstance(value, list) and _unquoted_link(value) is None:
        return [_as_links(item) for item in value]
    return f"[[{value}]]" if isinstance(value, str) and "[[" not in value and _entry_page_paths(value) else value


def _entry_page_paths(value: str) -> tuple[str, ...]:
    """The page paths that an entry of a reference field, written without brackets, can stand for. A `#` or a `|` after
    the ending starts an anchor or a label, or belongs to the file's name, so both readings count."""
    token, _ = _unwrap_reference(value)
    if "://" in token:
        return ()
    ends = [end.start() + len(obsidian_links.MARKDOWN_SUFFIX) for end in _PAGE_ENDING.finditer(token)]
    return tuple(token[:end] for end in ends)


def unavailable_references(
    vault_root: Path,
    texts: Sequence[str],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> list[list[str]]:
    """For each text, its passages that the caller reads as the marker, in order."""
    # A write asks, and what it wrote may be newer than a gate that a read of the same request built.
    gate = _ArtifactReferenceGate(Path(vault_root), principal=principal, purpose=purpose, by_view=True)
    gate.prepare_text(texts)
    return [gate.unavailable_references(text) for text in texts]


def release_generated_listing(
    vault_root: Path,
    rel_path: str,
    text: str,
    *,
    principal: RequestPrincipal,
    purpose: str | None,
) -> str | None:
    """A generated listing's body as `principal` may read it (`indexes.released_listing`), or None when `rel_path` is
    no generated listing or the caller reads every page.

    An entry is withheld when the artifact gate would replace a reference in it, which for a restricted caller is any
    reference that no page it may see answers. The gate and the folder counts decide
    each page that the store holds from the caller's `released_pages` cut where one applies (D9).
    """
    from .. import indexes

    # Most reads are of other pages: they build no release filter and no cut here.
    if indexes.generated_listing_kind(Path(vault_root), rel_path) is None:
        return None
    keep = release_walk_filter(vault_root, principal=principal, purpose=purpose)
    if keep is None:
        return None
    # A caller that the store releases every page to, such as the owner under a policy, reads the listing as it is
    # stored: a rewrite would drop its entries for moved pages, zero its unregistered headings, and change the hash
    # that guards its own edit of the listing.
    if _request_caller_unfiltered(vault_root, keep, purpose):
        return None
    keep = cut_release_filter(vault_root, keep)
    gate = _view_gate(vault_root, principal=principal, purpose=purpose)
    if not gate.judges_view():
        gate = _ArtifactReferenceGate(Path(vault_root), principal=principal, purpose=purpose, release=keep)
    gate.prepare_text((text,))

    def released_path(forms: tuple[str, ...]) -> str | None:
        # The page that a listing's name answers to, when the caller may read every page it could mean. A listing keeps
        # the name of a page after it moved or went; with no page to decide, the name is withheld (None).
        # `None` withholds the name at the first spelling that returns it; only `()` (no page) tries the next one.
        for form in forms:
            found = gate.resolve(form)
            if found == ():
                continue
            # A listing needs one wikilink destination even when the reader may read every candidate.
            if found is None or (form.startswith("[[") and len(found) != 1):
                return None
            return min(found) if all(gate._permits(path) for path in found) else None
        return None

    return indexes.released_listing(
        Path(vault_root), rel_path, text, keep=keep,
        withholds=lambda entry: gate.gate_text(entry) != entry, released_path=released_path,
        # A bound store gives every caller a filter, the owner's too (`restricted_release_filter`), so the filter's
        # existence does not say that the caller is restricted.
        unrestricted=not caller_restricted(vault_root, principal=principal),
    )


def gate_artifact_references(
    vault_root: Path,
    payload: Any,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    scan_all: bool = False,
    by_view: bool = False,
    gate: _ArtifactReferenceGate | None = None,
) -> Any:
    """Recursively gate nested prompt/resource payloads with one verdict cache.

    `by_view` judges the references of a restricted caller's answer by that caller's view. A `gate` that this
    function's caller already holds judges the payload with the pages it has read.
    """
    started = cpu_started = None
    if call_spans.MCP_CALL_TOKEN.get() is not None:
        try:
            started = time.perf_counter()
            cpu_started = time.thread_time_ns()
        except Exception:  # noqa: BLE001 - observation cannot refuse disclosure
            pass
    try:
        if gate is None:
            gate = (_view_gate(vault_root, principal=principal, purpose=purpose) if by_view
                    else _ArtifactReferenceGate(Path(vault_root), principal=principal, purpose=purpose))
        return gate.gate_payload(payload, scan_strings=scan_all or isinstance(payload, str))
    finally:
        if started is not None:
            # These fields measure the fixed artifact-gate API, never returned text or authority.
            fields = {"index_calls": int(gate is not None and gate._index_entered), "thread_cpu_calls": 0}
            if cpu_started is not None:
                try:
                    fields["thread_cpu_us"] = (time.thread_time_ns() - cpu_started) // 1000
                    fields["thread_cpu_calls"] = 1
                except Exception:  # noqa: BLE001 - an unavailable clock remains unmeasured
                    pass
            try:
                call_spans.record_span(
                    "egress.artifact_gate", (time.perf_counter() - started) * 1000.0, fields, covers=True
                )
            except Exception:  # noqa: BLE001 - observation must preserve the original outcome
                pass


def _trash_record_filter(vault_root: Path, shown: Callable[[str], bool]) -> Callable[[str], bool]:
    """Whether a listing may name a file, when that file can be the record of a deletion.

    The name of the record holds the path of what was deleted. So the record of a file shows with the file's copy,
    and the record of a folder when the folder holds a file that shows. A record without its copy does not show.
    """
    from ..trash_metadata import METADATA_SUFFIX, TRASH_SUBPATH

    @functools.cache
    def kinds(folder: str, recursive: bool) -> dict[str, str]:
        try:
            entries = reserved_paths.list_generic_tree(vault_root, folder, recursive=recursive)
        except (OSError, reserved_paths.ReservedPathLeafError):
            return {}
        return {entry.relative_path: entry.kind for entry in entries}

    def named(rel_path: str) -> bool:
        if not rel_path.endswith(METADATA_SUFFIX) or (managed_split(rel_path) or "").split("/")[0] != TRASH_SUBPATH:
            return True
        copy = rel_path.removesuffix(METADATA_SUFFIX)
        folder, _, name = copy.rpartition("/")
        beside = kinds(folder, False)
        if beside.get(name) == "directory":
            return any(kind == "file" and shown(f"{copy}/{below}") for below, kind in kinds(copy, True).items())
        # The bytes of a deleted original can have left the trash: its page then stands for it.
        return any(f"{name}{end}" in beside and shown(f"{copy}{end}") for end in ("", ".md"))

    return named


def stored_row_filter(
    vault_root: Path, *, principal: RequestPrincipal | None = None, purpose: str | None = None,
) -> Callable[[str], bool] | None:
    """`release_walk_filter` for rows that were collected earlier, without the pages of an `excluded` folder.

    A walk skips such a folder, so its own filter need not say so. A row can be older than the closing of the folder.
    """
    return access.outside_excluded(vault_root, release_walk_filter(vault_root, principal=principal, purpose=purpose))


def release_walk_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    tombstones: frozenset[str] | None = None,
    read_page: Callable[[str], bytes] | None = None,
    on_unavailable: Callable[[], None] | None = None,
    on_path_unavailable: Callable[[str], None] | None = None,
) -> Any:
    """A per-file `keep(rel_path) -> bool` predicate for a leaf that WALKS.

    Returns `None` on the empty-policy fast path, so an ungoverned vault pays
    a single `policy.load()` and the walk is byte-for-byte what it was.

    Why this exists at all (N1c). The dispatcher's entry filter can drop a row
    that names a withheld item, but it cannot repair a NUMBER that a walk
    already derived from that item. `files_direct: 1` beside `sample_names: []`
    is a strictly stronger oracle than the sample list was — it states exactly
    how many things are being hidden. Counts, coverage percentages, `largest`,
    `oldest_unmodified` and junk lists are all reductions over the walk, so the
    only place they can be made honest is the walk itself. This mirrors the
    shape PR #321 used to prune access-tier–excluded subtrees from both the
    `os.walk` and the totals; the dispatcher filter stays as the backstop.

    Covers MEDIA as well as pages. It used to exempt every non-markdown file,
    which made withheld media visible to a restricted audience in `largest`,
    `oldest_unmodified`, `sample_names`, `files_direct`, `binary` and
    `totals` — and, because those files kept the folder non-empty, stopped the
    folder from collapsing, so the scoped-probe refusal only ever fired for a
    markdown-ONLY folder. `_decide_path` now decides a binary from its path
    without parsing it.
    """
    policy = policy_module.load(Path(vault_root))
    # A filter over supplied bytes or a handed-in tombstone set decides otherwise than its caller's own release.
    whole_release = read_page is None and tombstones is None
    if tombstones is None:
        tombstones = lifecycle.tombstoned_paths(vault_root)
    if _file_policy_empty(vault_root, policy, principal=principal) and not tombstones:
        who = principal if principal is not None else effective_principal()
        if unrestricted_content_access(vault_root, who):
            return None
        return content_permits_filter(vault_root, who, read_page=read_page, on_unavailable=on_unavailable)

    vault_root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    fail_closed = policy.blocked or not who.resolved
    # The paths whose decision met an input it could not read; their withhold is not kept (`judge_kept`).
    unavailable: set[str] = set()
    # Only grows, so a path whose decision added one sees a longer list even if another thread adds too.
    failures: list[None] = []

    def note_unavailable() -> None:
        failures.append(None)
        if on_unavailable is not None:
            on_unavailable()

    content_ok = content_permits_filter(vault_root, who, on_unavailable=note_unavailable)
    grants_hash = "" if fail_closed else _grants_hash(policy)
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    verdicts: dict[tuple, tuple[bool, bool]] = {}
    named = (_trash_record_filter(vault_root, lambda path: verdict(path)[0])
             if caller_restricted(vault_root, principal=who) else None)

    def verdict(rel_path: str) -> tuple[bool, bool]:
        """`(allowed, decided from the page, the policy and the caller alone)`."""
        if named is not None and not named(rel_path):
            return False, False
        before = len(failures)
        decided = _verdict(rel_path)
        if len(failures) != before:
            unavailable.add(rel_path)
            if on_path_unavailable is not None:
                on_path_unavailable(rel_path)
        return decided

    def _verdict(rel_path: str) -> tuple[bool, bool]:
        # The set read above, like `policy`: the plane does not move while one
        # walk runs, and re-proving it per path stats every tombstone and event file.
        if lifecycle.is_tombstoned_in(tombstones, rel_path):
            return False, True
        if fail_closed:
            _record_blocked_outcome(who.audience_id)
            return False, False
        raw = read_page(rel_path) if read_page is not None else None
        if raw is None and not content_ok(rel_path):
            return False, True
        boundary_key = connector_boundary.cache_identity(vault_root, who)
        cached = verdicts.get((rel_path, boundary_key))
        if cached is not None:
            return cached
        decision = _decide_path(
            vault_root,
            rel_path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
            tombstones=tombstones,
            on_unavailable=note_unavailable,
            **({"page_snapshot": raw} if raw is not None else {}),
        )
        if decision is None:
            note_unavailable()
        allowed = decision is not None and decision.level >= RELEASE_FLOOR
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="released" if allowed else "withheld",
            purpose=declared_purpose,
        )
        decided = (allowed, decision is not None and _decision_is_page_local(decision))
        verdicts[(rel_path, boundary_key)] = decided
        return decided

    def judge(rel_path: str, publish: bool) -> tuple[bool, bool]:
        """`(allowed, page_local)`, as `published_admission.Admission.decide`."""
        allowed, local = verdict(rel_path)
        # The path proof opens a withheld page, so only a walk that publishes pays it.
        return allowed, publish and local and _page_local_path(
            vault_root, rel_path, withheld=not allowed, who=who
        )

    def identity() -> tuple | None:
        return _release_admission_identity(
            vault_root, policy, who, declared_purpose, grants_hash, tombstones,
        )

    def request_identity() -> tuple | None:
        return _release_admission_identity(
            vault_root, policy, who, declared_purpose, grants_hash, tombstones, within_request=True,
        )

    def judge_many(paths: list[str], publish: bool) -> dict[str, tuple[bool, bool]]:
        with release_decision_context(vault_root):
            return _stored_admission_many(
                vault_root, paths, publish, policy=policy, who=who, purpose=declared_purpose,
                tombstones=tombstones, identity=identity, scalar=judge, record_outcomes=True,
                within_request=request_identity,
            )

    def judge_kept(paths: list[str]) -> dict[str, bool]:
        from .. import document_containers

        def decide_paths(wanted: list[str]) -> dict[str, bool]:
            return {path: verdict[0] for path, verdict in judge_many(wanted, False).items()}

        def decide_for_memo(wanted: list[str]) -> tuple[dict[str, bool], frozenset[str]]:
            decided = decide_paths(wanted)
            return decided, frozenset(unavailable.intersection(wanted))

        # Only the bound writer's request pins the snapshot whose hashes prove a kept verdict current.
        # Staged container pages and supplied bytes are read in place of stored ones, which no kept hash names.
        if (not paths or bound_writer(vault_root) is None or document_containers._OVERLAY.get()
                or read_page is not None):
            return decide_paths(paths)
        with release_decision_context(vault_root):
            named = request_identity()
            collector = _collector()
            # A kept verdict records no outcome, so only a request that emits no receipt may use one.
            if named is None or (collector is not None and not collector.sink):
                return decide_paths(paths)
            key = (named, who, policy.conflicted, membership_module.subject_inputs(vault_root, policy))
            return admission_memo.decide(vault_root, key, paths, decide_for_memo, who)

    admission = Admission(identity, judge, judge_many, judge_kept)
    keep = CallerRelease(admission, who, declared_purpose) if whole_release else AdmittedPredicate(admission)

    owned = None if tombstones or fail_closed else _marker_owned_paths(vault_root, policy)
    if owned is not None:
        # Disjoint files keep the empty-policy answer. Collection paths join the
        # enclosing consumer's canonical ownership proof before their per-path decision.
        if unrestricted_content_access(vault_root, who):
            return lambda rel_path: keep(rel_path) if owned(rel_path) else True
        return lambda rel_path: (
            keep(rel_path) if owned(rel_path) else content_ok(rel_path)
        )
    return keep


class CallerRelease(AdmittedPredicate):
    """One caller's whole release decision from `release_walk_filter`, naming the caller and the declared purpose
    that it decides for.

    A request hands its caller's decision on to the readers after it. The names let `reader_view` prove that the
    decision is the request caller's own, so the caller's page cut may decide the pages that the store holds (D9).
    """

    __slots__ = ("principal", "purpose")

    def __init__(self, admission: Admission, principal: RequestPrincipal, purpose: str | None) -> None:
        super().__init__(admission)
        self.principal = principal
        self.purpose = purpose


def _release_decides_for(
    vault_root: Path, keep: Callable[[str], bool], who: RequestPrincipal, purpose: str | None,
) -> bool:
    """Whether `keep` is `who`'s own whole release under the purpose that `purpose` declares for it: the decision
    that `reader_view` would build itself. A purpose that cannot be read proves nothing."""
    if isinstance(keep, PagesWithPlanRows):
        # A caller view's page predicate, which also carries its Planning rows (`anchor_visible` decides those).
        keep = keep.pages
    if not isinstance(keep, CallerRelease) or keep.principal != who:
        return False
    try:
        return keep.purpose == _declared_purpose(vault_root, who, purpose)
    except AuthorizationSessionDecisionUnavailable:
        return False


def request_caller_cut(vault_root: Path, keep: Callable[[str], bool], purpose: str | None) -> Any:
    """The request caller's `released_pages` cut as a reader of a sidecar applies it (`read.SidecarCut`), when `keep`
    provably decides pages as that caller under `purpose`; None otherwise, and when no cut is available.

    `keep` is a `ReaderView` that decides as the request caller, or a `CallerRelease` for the bound principal whose
    declared purpose is the one that `purpose` declares. The cut then decides each page that the store holds in
    `keep`'s place (D9). Any other `keep`, a request with no store snapshot and admission rows that are behind leave
    the reader on `keep` for every path.
    """
    from ..vault_store import read as store_read

    if isinstance(keep, ReaderView):
        if not keep.decides_as_request_caller():
            return None
        purpose = keep.purpose
    else:
        who = effective_principal()
        if not _release_decides_for(vault_root, keep, who, purpose):
            return None
        # The bound principal's own purpose is the cut's default; naming it again would open a second caller view.
        purpose = None if purpose == who.purpose else purpose
    return store_read.sidecar_cut(vault_root, "released_pages", purpose=purpose)


def _request_caller_unfiltered(vault_root: Path, keep: Callable[[str], bool], purpose: str | None) -> bool:
    """Whether `keep` is the request caller's own release and the store releases that caller every page it holds."""
    from ..vault_store import read as store_read

    who = effective_principal()
    if isinstance(keep, ReaderView) or not _release_decides_for(vault_root, keep, who, purpose):
        return False
    return store_read.caller_unfiltered(vault_root, purpose=None if purpose == who.purpose else purpose)


class CutRelease:
    """A reader's release filter: the request caller's page cut decides each page that the store holds, and the
    reader's own `keep` decides any other path (D9).

    It is the one wrapper every cut reader uses: it carries what a consumer reads off `keep` beside the path decision,
    the Planning-row release (`plan_rows`, which `working_set_resolve.anchor_visible` reads) and the declared purpose,
    so a plan anchor whose row the store withholds stays withheld behind a cut.
    """

    __slots__ = ("cut", "keep")

    def __init__(self, cut: Any, keep: Callable[[str], bool]) -> None:
        self.cut = cut
        self.keep = keep

    def __call__(self, path: str) -> bool:
        return self.cut.admits(path, self.keep)

    @property
    def plan_rows(self) -> Any:
        return getattr(self.keep, "plan_rows", None)

    @property
    def purpose(self) -> str | None:
        return getattr(self.keep, "purpose", None)


def cut_release_filter(vault_root: Path, keep: Callable[[str], bool] | None) -> Callable[[str], bool] | None:
    """`keep` for a listing that serves page names, deciding each stored page from the caller's released pages (D9).

    A listing then pays a set lookup, not a release decision, for each page that the store holds. It keeps `keep`
    where no cut applies (`request_caller_cut`): outside a request snapshot, while admission rows are behind, for a
    view that withholds every page, and for a `keep` that is not the request caller's own release.
    """
    if keep is None:
        return None
    cut = request_caller_cut(vault_root, keep, None)
    return keep if cut is None else CutRelease(cut, keep)


def policy_empty_without_writer(vault_root: Path, policy: Policy) -> bool:
    """An empty policy and no bound writer: ordinary files keep the empty-policy answer.

    A page the collection store owns still gets its own per-path decision, through `_marker_owned_paths`
    in `release_walk_filter` and through `quick_page_visible`, so an enrolled store alone does not change
    what the owner may read. Under an empty policy the store gives the owner level 0 or full release for its
    page, so a raw reader that admits the page reads the same bytes as the canonical read.
    """
    return policy.empty and bound_writer(vault_root) is None


def _marker_owned_paths(vault_root: Path, policy: Policy) -> Callable[[str], bool] | None:
    """Join canonical ownership for each candidate in the enclosing consumer scope."""
    from ..collection_store import ownership

    if not policy_empty_without_writer(vault_root, policy):
        return None
    # Each candidate joins the consumer's complete proof; no marker predicate escapes its capture.
    return lambda rel_path: ownership.owned(vault_root, rel_path) is not None


def due_list_filter(
    vault_root: Path, *, principal: RequestPrincipal | None = None, purpose: str | None = None,
) -> Any:
    """`stored_row_filter` for a due list: never a page of an `excluded` folder, also one closed after the row was made.

    It keeps the strict walk where a rule, a tombstone or a blocked policy withholds a page even from the owner.
    An owner without limits then also sees listed what only a check of each page finds: a bridge note whose release is
    not valid, a page or a page's original that can no longer be read or does not match, a record page that does not
    match its stored rows, a page whose scopes cannot be resolved, and a page of a collection whose store is away.
    Those are faults of a page, not limits of the reader. The pages that it keeps for such an owner are not recorded as
    released one by one. Every other reader gets the strict walk."""
    from ..vault_store import read

    who = principal if principal is not None else effective_principal()
    policy = policy_module.load(vault_root)
    if (policy.blocked or any(rule.audience == OWNER_AUDIENCE for rule in policy.rules)
            or lifecycle.tombstoned_paths(vault_root)):
        return stored_row_filter(vault_root, principal=who, purpose=purpose)
    keep = restricted_release_filter(vault_root, principal=who, purpose=purpose)
    if keep is None and not policy.empty:
        # The governed walk also drops missing dependencies of findings that span several pages.
        keep = lambda path: read.page_exists(vault_root, path)  # noqa: E731
    return access.outside_excluded(vault_root, keep)


def restricted_release_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    on_path_unavailable: Callable[[str], None] | None = None,
) -> Any:
    """Filter bound projections, or a file-mode caller other than the owner.

    A derived structure (a relation proposal, a context pack, a timeline, a
    listing) decides its candidates before it counts, ranks or emits them, so
    what it returns reads as if the withheld pages were absent. In file mode,
    the owner keeps the existing answer and cost. A bound preview decides its
    projections for every caller before the walk.
    """
    if bound_writer(vault_root) is not None:
        return release_walk_filter(vault_root, principal=principal, purpose=purpose, on_path_unavailable=on_path_unavailable)
    who = file_mode_restricted_caller(vault_root, principal)
    if who is None:
        return None
    return release_walk_filter(vault_root, principal=who, purpose=purpose, on_path_unavailable=on_path_unavailable)


@dataclass(frozen=True, slots=True)
class ReleaseBasis:
    """What a request's release levels are decided from, read once for the admitted view (OpenSpec
    join-page-visibility-in-the-store, D5).

    `filtering` is whether `restricted_release_filter` gives the caller a filter. `withheld` is the blocked
    state: the policy is blocked, the principal is unresolved, the connector boundary cannot be read, the
    caller's session purpose cannot be read, or a bound writer's operation is another caller's. A withheld
    filtering caller gets no page at any level.
    """

    filtering: bool
    withheld: bool
    policy: Policy
    who: RequestPrincipal
    purpose: str | None
    ceiling: connector_boundary.Ceiling
    tombstones: frozenset[str]
    grants_hash: str


def hidden_parents(vault_root: Path) -> Callable[[str], bool] | None:
    """Whether a page's parent counts as absent, because the caller may not see it. None for a caller without limits.

    A search reports a scene or a part as its parent, and filters it by the parent's fields. With a hidden parent the
    page stands on its own, as it does when the parent is missing, so no answer tells that the parent exists.
    """
    released = restricted_release_filter(vault_root) if caller_restricted(vault_root) else None
    return None if released is None else functools.cache(lambda path: not released(path))


def release_basis(vault_root: Path, *, purpose: str | None = None, reads_pages: bool = True) -> ReleaseBasis:
    """The basis for the caller bound to this context: the inputs `release_walk_filter` reads for it.

    With `reads_pages` as False the bound writer's operation does not count, for a question to the rules about a path.
    """
    root = Path(vault_root)
    who = effective_principal()
    compiled = policy_module.load(root)
    tombstones = lifecycle.tombstoned_paths(root)
    filtering = restricted_release_filter(root, purpose=purpose) is not None
    withheld = compiled.blocked or not who.resolved
    declared_purpose: str | None = None
    bound = connector_boundary.Ceiling()
    if not withheld:
        try:
            declared_purpose = _declared_purpose(root, who, purpose)
            bound = connector_boundary.admission_identity(root, who, compiled)[0]
        except (AuthorizationSessionDecisionUnavailable, connector_boundary.BoundaryUnavailable):
            withheld = True
    # `_decide_path` under a bound writer refuses another caller's operation, which a class decision would skip.
    withheld = withheld or (reads_pages and not _bound_operation_decides_as(root, compiled, who, declared_purpose))
    return ReleaseBasis(
        filtering, withheld, compiled, who, declared_purpose, bound, tombstones,
        "" if withheld else _grants_hash(compiled),
    )


#: Stands for any file of a folder, in a question to the rules alone.
_NO_FILE_HAS_THIS_NAME = "6f1d0c5e-any-file"


def browse_path_concealment(vault_root: Path, *, undecided: bool = False) -> Callable[[str, bool], bool]:
    """Whether path evidence alone proves a folder or an unaddressable file is withheld.

    `undecided` is the answer where the rules cannot be read, and for a folder whose scopes cannot be read. A listing
    keeps False, because it judges each file too. A caller that shows something for the folder alone passes True.
    """
    basis: ReleaseBasis | None = None

    def concealed(path: str, directory: bool) -> bool:
        nonlocal basis
        if basis is None:
            basis = release_basis(vault_root, reads_pages=False)
        if raw_protection.owner_only(path):
            return caller_restricted(vault_root, principal=basis.who)
        if _access_withholds(vault_root, path, basis.who):
            return True
        if basis.withheld:
            return undecided
        if basis.policy.empty:
            return False
        try:
            if directory:
                # A rule for all that lies in the folder hides the folder too, when it is empty.
                scopes = frozenset().union(*(
                    membership_module.evaluate_path_selectors(vault_root, at, basis.policy, known_directory=True)
                    for at in (path, f"{path}/{_NO_FILE_HAS_THIS_NAME}")
                ))
            else:
                # Only a proven scope can conceal a folder through an unreadable child.
                scopes = membership_module.evaluate_path_only(
                    vault_root, path, basis.policy, resolve_bytes=False,
                ).scope_ids
        except membership_module.MembershipUnresolved:
            return undecided and directory
        return not basis.ceiling.admits(scopes) or decide(
            scopes, audience=basis.who.audience_id, purpose=basis.purpose, policy=basis.policy,
        ).level < RELEASE_FLOOR

    return concealed


def browse_omission_visibility(vault_root: Path) -> Callable[[str], tuple[bool, bool]]:
    """For an observed read failure, decide whether to report it and whether to name it."""
    from .. import document_containers
    from ..collection_store import ownership

    basis: ReleaseBasis | None = None

    def visibility(path: str) -> tuple[bool, bool]:
        nonlocal basis
        if basis is None:
            basis = release_basis(vault_root)
        if (basis.withheld or caller_restricted(vault_root, principal=basis.who)
                or lifecycle.is_tombstoned_in(basis.tombstones, path)
                or document_containers.in_payload_tree(path)
                or not _registry_bytes_permitted(vault_root, path, basis.who)):
            return False, False
        canonical = projection_decision(
            vault_root, path, policy=basis.policy, audience=basis.who.audience_id,
            purpose=basis.purpose, authorization_context=basis.who.verified_authorization_session,
        )
        if canonical is not None:
            return canonical.level >= RELEASE_FLOOR, False
        if ownership.relevant(path) and not ownership.file_only(vault_root):
            return False, False  # The ordinary path policy cannot prove a store projection's visibility.
        if policy_empty_without_writer(vault_root, basis.policy):
            return True, True
        try:
            membership = membership_module.evaluate_path_only(
                vault_root, path, basis.policy, resolve_bytes=False, include_possible_scopes=True,
            )
        except membership_module.MembershipUnresolved:
            return False, False
        # A failed read cannot establish its parent binding or earn a content grant. An anonymous
        # notice needs permission under every possible scope when the page metadata is unavailable.
        scopes = membership.scope_ids if membership.state == "classified" else membership.possible_scope_ids
        if scopes is None:
            return False, False
        decision = decide(scopes, audience=basis.who.audience_id, purpose=basis.purpose,
                          policy=basis.policy, active_grants=())
        return decision.level >= RELEASE_FLOOR, False

    return visibility


def session_grant_paths(vault_root: Path, basis: ReleaseBasis) -> frozenset[str] | None:
    """The paths that an active session grant of the basis's caller names, or None when its grants cannot be read.

    A session grant raises a page it names past the level of its scope set, so the per-path chain decides those
    pages. A caller with no verified session has none. Grants that cannot be read leave any page possibly
    named, as `_visible_candidates` treats them.
    """
    named: set[str] = set()
    try:
        with _read_session_grants(vault_root, basis) as authority:
            if authority is not None:
                connection, context, now = authority
                authorization_session_authority.active_session_grants_for_projection_resolver(
                    connection, context=context, audience=basis.who.audience_id, purpose=basis.purpose,
                    resolve=named.add, policy_fingerprint=basis.policy.fingerprint, now=now,
                )
    except _UNREADABLE_SESSION_GRANTS:
        return None
    return frozenset(named)


@contextmanager
def _read_session_grants(vault_root: Path, basis: ReleaseBasis):
    context = basis.who.verified_authorization_session
    if context is None or basis.withheld:
        yield None
        return
    connection = store.open_authorization_session_read_connection(vault_root)
    try:
        yield connection, context, int(time.time())
    finally:
        connection.close()


_UNREADABLE_SESSION_GRANTS = (
    authorization_custody.AuthorizationCustodyUnavailable,
    authorization_session_lifecycle.AuthorizationSessionUnavailable,
    OSError,
    sqlite3.Error,
    store.UnsupportedGovernanceSchema,
    ValueError,
    TypeError,
)


def _session_grant_index(
    vault_root: Path, basis: ReleaseBasis, *, paths: Iterable[str] | None = None,
) -> authorization_session_authority.SessionGrantIndex | None:
    """Index the caller's grants; None only when an unrestricted index passes the catalog bound."""
    try:
        with _read_session_grants(vault_root, basis) as authority:
            if authority is not None:
                connection, context, now = authority
                return authorization_session_authority.read_session_grant_index(
                    connection, context=context, audience=basis.who.audience_id, purpose=basis.purpose,
                    policy_fingerprint=basis.policy.fingerprint, now=now, paths=paths,
                )
    except _UNREADABLE_SESSION_GRANTS:
        pass
    return authorization_session_authority.SessionGrantIndex({})


def scope_set_level(basis: ReleaseBasis, scopes: frozenset[str]) -> int:
    """The release level of a plain page whose scope set is `scopes`, decided as `_stored_admission_many` decides a class."""
    if not connector_boundary.permits_scopes(basis.ceiling, scopes):
        return DISCLOSURE_MIN
    return _decision_from_scopes(
        scopes, policy=basis.policy, audience=basis.who.audience_id, purpose=basis.purpose,
        active_grants=basis.policy.grants,
    ).level


def _unproven_scopes(
    vault_root: Path, who: RequestPrincipal, policy: Policy, unresolved: membership_module.MembershipUnresolved,
    evaluate: Callable[[frozenset[str]], frozenset[str] | None],
) -> frozenset[str] | None:
    """The scopes that decide an item whose membership is `unresolved`, or None to withhold it.

    A caller from whom anything can be withheld gets no decision, so every consumer withholds the item. For any other
    caller without a rule of its own, an item with unproven classes is in no scope. With such a rule, `evaluate` places
    the item again, and it counts under the class scopes that this passes. An item at a former place of the vault is in
    no scope for that caller, as in file mode.
    """
    if not isinstance(unresolved, membership_module.ClassesUnproven) or caller_restricted(vault_root, principal=who):
        return None
    counted = membership_module.unproven_class_scopes(policy, who.audience_id)
    if counted is None or isinstance(unresolved, membership_module.PlaceUnproven):
        return frozenset()
    try:
        return evaluate(counted)
    except membership_module.MembershipUnresolved:
        return None


def deciding_scopes(
    vault_root: Path, who: RequestPrincipal, policy: Policy,
    evaluate: Callable[[frozenset[str] | None], frozenset[str] | None],
) -> frozenset[str] | None:
    """The scopes that decide an item for `who`, or None to withhold it (`_unproven_scopes`).

    A parent that `_access.yaml` withholds from `who` lends none, like a missing one."""
    try:
        with excluded_parents(vault_root, who):
            return evaluate(None)
    except membership_module.MembershipUnresolved as unresolved:
        return _unproven_scopes(vault_root, who, policy, unresolved, evaluate)


def path_levels(vault_root: Path, basis: ReleaseBasis, rel_paths: Iterable[str]) -> dict[str, int]:
    """The per-path chain's release level of each page for the basis's caller, as `release_walk_filter` decides it.

    A path that the chain withholds or cannot decide gets level 0. It records no receipt and no outcome:
    it decides a view, and releases nothing.
    """
    root = Path(vault_root)
    levels: dict[str, int] = {}
    paths = list(rel_paths)
    with release_decision_context(root):
        # One lineage read for the set; each page's decision then finds its classes in the request memo.
        membership_module.prefetch_classes(root, paths, basis.policy)
        for rel_path in paths:
            decision = _decide_path(
                root, rel_path, policy=basis.policy, principal=basis.who, audience=basis.who.audience_id,
                purpose=basis.purpose, grants_hash=basis.grants_hash,
                authorization_session=basis.who.authorization_session_id,
                authorization_context=basis.who.verified_authorization_session, tombstones=basis.tombstones,
            )
            levels[rel_path] = DISCLOSURE_MIN if decision is None else decision.level
    return levels


@contextmanager
def release_decision_context(vault_root: Path) -> Iterator[None]:
    """Hold one store snapshot, authorization and path placement while a set of pages is decided.

    Under a bound writer, each page's decision otherwise opens its own snapshot and builds its own
    authorization, which loads the policy again: the inputs that every page of the set shares, read
    once per page. A decision nested in the held snapshot joins it
    (`CollectionWriter.read_snapshot`). Each decision also opened a pooled snapshot of the vault
    store to read the page's container; the set holds one (`request_snapshot`), as a move's
    post-commit filter does, and a request that already holds one keeps it. The store
    thread serves a write without a resolution scope, so each decision also resolved the vault and
    its state folder again; the set shares one resolution, as a move's preflight does. Each decision
    of a store-owned page also proved the collection store's ownership binding and proved it again
    when it finished; the set shares one proof, which it proves again when the set ends, as a
    whole-vault aggregate does (`owner_only_aggregate`). A binding that changed meanwhile fails the
    whole set, as it failed the decision that met it. The scope
    ends with the set, so the write still finds the placement live, and reads the store's new
    revision, after it waits for the mutation boundary or commits. Without a bound writer a
    decision opens no writer snapshot, so this holds nothing.
    """
    writer = bound_writer(vault_root)
    if writer is None:
        yield
        return
    from ..collection_store import ownership
    from ..vault_store import read as store_read

    with (
        state_paths.resolution_scope(),
        writer.read_snapshot(),
        store_read.request_snapshot(vault_root),
        ownership.read_scope(vault_root, finalize=True),
    ):
        yield


def admitted(keep: Callable[[str], bool], paths: Iterable[str], *, kept: bool = False) -> frozenset[str]:
    """The paths that the release filter `keep` admits, decided as one set.

    A filter that offers its `Admission` decides the set through `decide_many`; any other filter is
    asked once per path. Each path gets the verdict that `keep(path)` gives it. With `kept`, the
    filter may answer from verdicts it keeps from one request to the next (`Admission.decide_kept`).
    """
    wanted = list(dict.fromkeys(paths))
    offered = admission_of(keep)
    if offered is None:
        return frozenset(path for path in wanted if keep(path))
    if kept:
        return frozenset(path for path, allowed in offered.decide_kept(wanted).items() if allowed)
    return frozenset(path for path, verdict in offered.decide_many(wanted).items() if verdict[0])


def file_mode_restricted_caller(
    vault_root: Path, principal: RequestPrincipal | None
) -> RequestPrincipal | None:
    """The file-mode caller that something could be withheld from, or `None`.

    The principal, its RAW authority and the connector ceiling decide it; the
    policy cannot, because `release_walk_filter` returns a filter for every
    caller that this names.
    """
    who = principal if principal is not None else current_principal()
    if who is None:
        who = effective_principal()
        if connector_boundary.unrestricted(vault_root, who):
            return None
    if raw_protection.is_owner(who) and unrestricted_content_access(vault_root, who):
        return None
    return who


def caller_restricted(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> bool:
    """Could anything, RAW included, be withheld from this caller?

    The one answer to "is this caller restricted": every count, cut, refusal
    or diagnostic that only the owner may receive asks it. Policy state
    (`gate_state`) is a different question: RAW withholds a protected page
    from a guest on an ungoverned vault too.

    The principal, its RAW authority and the connector ceiling decide it, in
    file mode and in a bound store alike. Whether a release filter exists is
    not this answer: a bound store filters every caller's walk, the owner's
    too, so a site that applies a filter asks `restricted_release_filter` and
    a site that decides restriction asks this. It loads no policy and reads no
    collection ownership, so a receipt can ask it after the read scope has
    finished.
    """
    del purpose  # every purpose gets a filter or none alike
    return file_mode_restricted_caller(vault_root, principal) is not None


#: The reason a whole-vault aggregate gives an audience it is not served to;
#: the same value the relation census uses.
AUDIENCE_RESTRICTED = "audience_restricted"


@canonical_read
def owner_only_aggregate(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    raw_admitted: bool = False,
    checkpoint: request_budget.ReadCheckpoint | None = None,
) -> dict[str, Any] | None:
    """Refuse a whole-vault aggregate without unrestricted content authority.

    An audit, a schema inferred from the corpus, or a coverage block reduces
    every page, so no filter applied to its result can remove what a page the
    caller may not see contributed. It is therefore served to the owner only,
    as the relation census is; every other bound audience receives
    `available: false` with `reason: "audience_restricted"`, decided from the
    principal and the policy before anything is read. With no file policy RAW
    is the only floor, and it still withholds a protected capture from every
    caller but the owner: an aggregate whose producer admits each page through
    RAW before reducing (`raw_admitted`) is served there, and any other is
    refused as under a policy. For the owner and for a call no surface bound,
    this is `None` and the aggregate is served as before. A bound preview must
    prove every owned artifact current and fully released before aggregating.
    A maintenance job's committing leaf runs beside the store thread, with no
    writer bound: it asks that thread for the same proof.

    What it prevents: counts, findings and denominators that move with pages
    the caller may not see. When it fires wrongly a restricted caller,
    including an owner with a connector ceiling, loses the aggregate.
    """
    if checkpoint is not None:
        checkpoint()
    who = principal if principal is not None else current_principal()
    writer = bound_writer(vault_root)
    if writer is None:
        from .. import maintenance_jobs

        beside = maintenance_jobs.leaf_beside_store_thread(vault_root)
        if beside is not None:
            # Only the store thread's bound writer proves the views below: the check visits that thread as one request.
            return maintenance_jobs.on_store_thread(beside, lambda: owner_only_aggregate(
                vault_root, principal=principal, raw_admitted=raw_admitted, checkpoint=checkpoint))
    if writer is not None and (who is None or (raw_protection.is_owner(who) and unrestricted_content_access(vault_root, who))):
        from ..collection_store import authority, ownership

        operation = writer._operation
        try:
            # The disk's census: a collection projects files, and a stored page is no collection's.
            # A collection projects only inside its placement layers, so no view lives outside them:
            # open a file only inside a layer and enter a folder only when a layer lies in or below it.
            def in_a_layer(path, kind):
                # `relevant` folds case and Unicode form like the ownership lookup; the knowledge base is
                # spelled as that lookup spells it, so a recased folder is judged as the folder it is.
                spelled = authority._knowledge_base_spelling(vault_root, path)
                return ownership.relevant(spelled, ancestors=kind == "directory")

            with reserved_paths.open_generic_tree(
                vault_root, ".", checkpoint=checkpoint,
                descend=lambda folder: in_a_layer(folder, "directory"),
                select=lambda listed: [path for path, kind in listed if in_a_layer(path, kind)],
            ) as walked:
                entries = tuple(walked)
            for entry in entries:
                if checkpoint is not None:
                    checkpoint()
                path = authority._knowledge_base_spelling(vault_root, entry.relative_path)
                # A collection projects only into the knowledge base; the marker refuses any path outside it as invalid.
                if entry.kind != "file" or managed_split(path) is None:
                    continue
                if not operation.projection_present(path):
                    continue
                decision = _decide_path(
                    vault_root, path, policy=operation.policy,
                    principal=operation.who, audience=operation.who.audience_id, purpose=operation.purpose,
                    grants_hash=_grants_hash(operation.policy),
                    authorization_context=operation.context,
                )
                if decision is None or decision.level < LEVEL_FULL:
                    return {"available": False, "reason": AUDIENCE_RESTRICTED}
        except (OSError, reserved_paths.ReservedPathLeafError):
            return {"available": False, "reason": AUDIENCE_RESTRICTED}
    if who is None:
        who = effective_principal()
        if connector_boundary.unrestricted(vault_root, who):
            return None
    if raw_protection.is_owner(who) and unrestricted_content_access(vault_root, who):
        return None
    if connector_boundary.unrestricted(vault_root, who) and raw_admitted and _file_policy_empty(
        vault_root, policy_module.load(Path(vault_root)), principal=who
    ):
        return None
    return {"available": False, "reason": AUDIENCE_RESTRICTED}


def write_target_withheld(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> bool:
    """True when a write door must answer as if an existing file were absent.

    A write door (edit, observe, replace, append, move, delete, reclassify)
    decides its target before resolving or mutating it. For a caller other
    than the owner, a file it may not see is answered exactly as a file that
    does not exist, and is never touched. What this prevents: a restricted
    writer learning a withheld page exists, or changing it, by naming it. When
    it fires wrongly the writer cannot edit a page it could not read either;
    that writer pays, and the owner never does (`False` for the owner and on
    an ungoverned vault), with one exception: a page in an `excluded` folder
    of `_access.yaml` is absent for every caller, as it is for every read.

    The file is judged where it lies: `a//b`, `a/../b` and a link that leads
    to it name the same file.
    """
    from .. import access

    root = Path(vault_root)
    rel = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    rel = posixpath.normpath(rel) if rel else ""
    indexable = access.indexable_filter(root)[1]
    if rel and indexable is not None and not all(map(indexable, _names_of(root, rel))):
        from ..vault_store import read as store_read

        try:
            return store_read.holds_file(root, rel)
        except OSError:
            return True
    # A bound store filters the owner's walk too (it leaves out the trash, for one); that view
    # withholds nothing from the owner.
    if not caller_restricted(vault_root, principal=principal, purpose=purpose):
        return False
    keep = restricted_release_filter(vault_root, principal=principal, purpose=purpose)
    if keep is None:
        return False
    from ..vault_store import read as store_read

    try:
        # A stored page exists while the store holds it, whatever its projection shows.
        exists = bool(rel) and store_read.holds_file(root, rel)
    except OSError:
        return False
    return exists and not all(map(keep, _names_of(root, rel)))


def _names_of(root: Path, rel: str) -> tuple[str, ...]:
    """The path itself, and the path of the file that it leads to when a folder or the name is a link."""
    try:
        lies = (root / rel).resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError, RuntimeError):
        return (rel,)
    return (rel,) if lies == rel else (rel, lies)


class _ProvenWithheld:
    """The pages one request has proved withheld, made by `proven_withheld_scope`."""

    __slots__ = ("paths",)

    def __init__(self) -> None:
        self.paths: frozenset[str] | None = frozenset()


_PROVEN_WITHHELD: ContextVar[_ProvenWithheld | None] = ContextVar(
    "exomem_proven_withheld", default=None
)


@contextmanager
def proven_withheld_scope(*, reuse: bool = False) -> Iterator[None]:
    """Hold, for one request, the pages that its reader views reject although they left the vault.

    A request served a lexical catalogue older than itself reads pages that have since left the
    vault, which the caller's own verdict withheld while they were pages
    (`working_set_runtime.pin_lexical_checkpoint`, `view_lag.withheld_lag`). A deleted file reads
    as visible, so each reader view built inside the scope rejects them (`page_filter_over`), with
    no reader passing the set on.

    The set belongs to this scope alone. A scope starts empty, also under another, and ends with
    the request: nothing persists across requests, threads or the next request on this thread.
    A thread that copies no context starts with none, as it starts without the request's principal.
    With `reuse`, a nested consumer keeps the open request's holder and its exclusions.
    """
    current = _PROVEN_WITHHELD.get()
    if reuse and current is not None and current.paths is not None:
        yield
        return
    held = _ProvenWithheld()
    token = _PROVEN_WITHHELD.set(held)
    try:
        yield
    finally:
        # Copied contexts share this holder, so resetting this context's token alone cannot expire it.
        held.paths = None
        _PROVEN_WITHHELD.reset(token)


def pin_proven_withheld(paths: frozenset[str]) -> bool:
    """Add `paths` to the open request's set; False when no scope is open to hold a non-empty set."""
    held = _PROVEN_WITHHELD.get()
    if held is None or held.paths is None:
        return not paths
    held.paths = held.paths | paths
    return True


def _proven_withheld() -> frozenset[str]:
    held = _PROVEN_WITHHELD.get()
    return frozenset() if held is None or held.paths is None else held.paths


def visible_page_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    withheld: frozenset[str] | None = None,
) -> Callable[[str], bool] | None:
    """`restricted_release_filter` for references that may name no page.

    A derived candidate can point at a target that does not exist (an
    unresolved link, a placeholder). That is not a page, so nothing can be
    withheld and the reference is kept, exactly as in a vault without the
    withheld pages. A reference to an existing or erased page is decided.

    `withheld` names pages that have left the vault but that a structure
    published before they left still holds, and that this caller's own verdict
    held back while they were pages (`view_lag.withheld_lag`). Left out, it is
    the set the request holds (`proven_withheld_scope`).
    """
    keep = restricted_release_filter(vault_root, principal=principal, purpose=purpose)
    if keep is None:
        return None
    visible = page_filter_over(vault_root, keep, withheld=withheld)
    # A restricted caller's release decision asks `_access.yaml` itself. A bound store gives the owner one that does not.
    return visible if caller_restricted(vault_root, principal=principal) else access.outside_excluded(vault_root, visible)


def page_filter_over(
    vault_root: Path, keep: Callable[[str], bool], *, withheld: frozenset[str] | None = None
) -> Callable[[str], bool]:
    """`visible_page_filter` over a release decision `keep` that the caller already built."""
    from ..vault_store import read as store_read

    root = Path(vault_root)
    offered = admission_of(keep)
    # Read as the filter is built: the pin's own filter is built before the set exists, and decides what it holds.
    held = _proven_withheld() if withheld is None else withheld
    # Read once with the filter, like `held`: a ranking decides every admitted page, and `is_tombstoned`
    # stats the tombstone files again for each one.
    tombstones = lifecycle.tombstoned_paths(root)

    def decide(rel_path: str, publish: bool = False) -> tuple[bool, bool]:
        rel = str(rel_path or "").strip()
        if not rel:
            return True, False
        # A page that left is no page to the check below, which would keep it.
        if rel in held:
            return False, False
        tombstoned = lifecycle.is_tombstoned_in(tombstones, rel)
        if offered is None:
            # A path `keep` admits is kept whether or not it is a file, so only a refused, live path
            # needs the stat that tells a non-page reference (kept) from a page; a ranking decides
            # every catalogue page, and that stat was most of its cost. A stat error therefore no
            # longer withholds a page `keep` admits: `keep` is this branch's whole release decision.
            if keep(rel):
                return True, False
            if tombstoned:
                return False, False
            try:
                return not store_read.holds_file(root, rel), False
            except OSError:
                return False, False
        if not tombstoned:
            try:
                if not store_read.holds_file(root, rel):
                    return True, False
            except OSError:
                return False, False
        return offered.decide(rel, publish)

    if offered is None:
        return lambda rel_path: decide(rel_path)[0]
    # A non-page reference is kept whatever the page verdicts say, so the
    # catalogue publishes only the pages `decide` hands on to the release verdict.
    def decide_many(paths: list[str], publish: bool) -> dict[str, tuple[bool, bool]]:
        if not paths:
            return {}
        # The context first: under a bound writer it is what opens the request that the set route reads.
        with release_decision_context(root):
            if store_read.request_memo(root) is None:
                return {path: decide(path, publish) for path in paths}
            held_page = store_read.held_lookup(root, paths)
            ordinary = [path for path in paths if path not in held and held_page(path)]
            answers = offered.decide_many(ordinary, publish)
            answers.update({path: decide(path, publish) for path in paths if path not in answers})
            return answers

    return AdmittedPredicate(Admission(offered.identity, decide, decide_many))


def edge_view(
    vault_root: Path, admission: Callable[[str], bool] | None
) -> Callable[[str], bool] | None:
    """The pages whose edges count for this caller, or None when nothing is withheld from it.

    A page counts when the request's content `admission` (None when it has none) admits it and the
    release plane shows it to the caller (`visible_page_filter`, the rule every derived structure
    reads through). A reader of graph edges passes this view as its `keep`, so an edge never
    reveals a page that the caller's own hits cannot show, and a vault with the withheld page
    answers as a vault without it.
    """
    visible = visible_page_filter(vault_root)
    if visible is None or admission is None:
        return admission if visible is None else visible
    content, release = admission_of(admission), admission_of(visible)
    if content is None or release is None:
        return lambda path: admission(path) and visible(path)

    def identity():
        left, right = content.identity(), release.identity()
        return None if left is None or right is None else ("edge-view", left, right)

    def decide(path, publish=False):
        allowed, local = content.decide(path, publish)
        if not allowed:
            return False, local
        released, release_local = release.decide(path, publish)
        return released, local and release_local

    def decide_many(paths: list[str], publish: bool) -> dict[str, tuple[bool, bool]]:
        token = _SCOPES_FROM_ROWS.set(True)
        try:
            answers = content.decide_many(paths, publish)
            releases = release.decide_many([path for path in paths if answers[path][0]], publish)
        finally:
            _SCOPES_FROM_ROWS.reset(token)
        return {
            path: (releases[path][0], local and releases[path][1]) if allowed else (False, local)
            for path, (allowed, local) in answers.items()
        }

    return AdmittedPredicate(Admission(identity, decide, decide_many))


class ReaderViewUnavailable(RuntimeError):
    """`ReaderView.units` could not decide a unit for this reader.

    The compiler lets it through every lane's own soft failure: a release
    plane that cannot decide abstains the whole packet `unavailable`, exactly
    as `guard_working_set` failing does, rather than reporting a lane failed.
    """


class ReaderView:
    """A restricted caller's view of the vault, for the working-set compiler.

    Called with a path, it answers `visible_page_filter`. `verdicts` answers,
    for would-be packet units, what `classify_units` says the guard would do
    with each. The compiler asks both before it chooses lenses, slots, pointers
    or abstention, so a unit the guard would remove silently (L0) is absent
    from the compile, as in a vault without it. A unit whose removal the guard
    reports (a notice level) stays in the compile, and the guard removes and
    marks it in the served packet. Verdicts are kept for the request, so a unit
    two lanes read is decided once. Page verdicts are kept too: the request's
    admission decides every catalogue page, and the lanes after it ask again.
    """

    def __init__(
        self,
        vault_root: Path,
        pages: Callable[[str], bool],
        *,
        principal: RequestPrincipal | None,
        purpose: str | None,
        unit_identity_only: bool = False,
        requests_own: bool = False,
    ) -> None:
        self._root = Path(vault_root)
        self._pages = pages
        self._principal = principal
        self._purpose = purpose
        # Set only by `reader_view` for a view over the request's bound principal and its own release decision.
        self._requests_own = requests_own
        # Profiles admit a unit by its own source and ref; mentions cannot change their view.
        self._unit_identity_only = unit_identity_only
        self._verdicts: dict[str, str] = {}
        # Pinned for the request, like the held set and tombstones its filter reads once.
        self._page_verdicts: dict[str, bool] = {}
        # Decides the Planning rows that the collection store holds, for `anchor_visible`.
        self.plan_rows = PlanRowRelease(self._root, principal)

    def __call__(self, rel_path: str) -> bool:
        verdict = self._page_verdicts.get(rel_path)
        if verdict is None:
            verdict = self._page_verdicts[rel_path] = bool(self._pages(rel_path))
        return verdict

    @property
    def purpose(self) -> str | None:
        """The purpose that this view's page decisions were built for."""
        return self._purpose

    def decides_as_request_caller(self) -> bool:
        """Whether this view decides pages exactly as the request's bound caller does, so that caller's page cut
        (`vault_store.read.page_cut`) may decide the pages the store owns in its place.

        True for a view that `reader_view` built over the principal bound at that time, with its own release decision
        or a handed-in one that is that caller's own release under the view's purpose, and no explicit withheld set,
        while that principal is still the one bound. A view for another caller, one over any other handed-in decision
        (`keep`), or one with its own withheld set decides differently.
        """
        return self._requests_own and self._principal == effective_principal()

    @property
    def admission(self) -> Admission | None:
        """The page predicate's `Admission`, for the catalogue to publish."""
        return admission_of(self._pages)

    def fresh(self, *, withheld: frozenset[str] | None = None) -> ReaderView | None:
        """Rebuild this caller's authority outside the request's cached policy."""
        with policy_module.outside_request_policy_snapshot():
            return reader_view(
                self._root, principal=self._principal, purpose=self._purpose,
                unit_identity_only=self._unit_identity_only, withheld=withheld,
            )

    def project_pack(self, bundle: Mapping[str, Any]) -> dict[str, Any]:
        """Project one actual clipped bundle before it spends a compiler slot."""
        try:
            return filter_assembled(self._root, bundle, principal=self._principal, purpose=self._purpose,
                                    explicit_reference_markup=True)
        except Exception as error:  # noqa: BLE001 - retain whole-request unavailability
            raise ReaderViewUnavailable("the release plane could not project a pack unit") from error

    def verdicts(self, units: Sequence[Mapping[str, Any]]) -> list[str]:
        """`classify_units` for each unit, by everything but its `role`."""
        if self._unit_identity_only:
            units = [
                {"ref": unit.get("ref"), "provenance": {"path": (unit.get("provenance") or {}).get("path")}}
                for unit in units
            ]
        keys = [
            json.dumps({k: v for k, v in unit.items() if k != "role"}, sort_keys=True, default=str)
            for unit in units
        ]
        new = list(dict.fromkeys(key for key in keys if key not in self._verdicts))
        if new:
            first = {key: unit for key, unit in zip(keys, units, strict=True)}
            try:
                found = classify_units(
                    self._root,
                    [first[key] for key in new],
                    principal=self._principal,
                    purpose=self._purpose,
                )
            except Exception as error:  # noqa: BLE001 - the compiler abstains on it
                raise ReaderViewUnavailable("the release plane could not decide a unit") from error
            self._verdicts.update(zip(new, found, strict=True))
        return [self._verdicts[key] for key in keys]


def in_reader_view(
    visible: Callable[[str], bool] | None, units: Sequence[Mapping[str, Any]]
) -> list[bool]:
    """For each would-be packet unit, whether the compiler may use it: False
    only when `visible` is a `ReaderView` whose guard removes it silently."""
    if not isinstance(visible, ReaderView):
        return [True] * len(units)
    return [verdict != UNIT_WITHHELD_SILENTLY for verdict in visible.verdicts(units)]


def reader_view(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    unit_identity_only: bool = False,
    withheld: frozenset[str] | None = None,
    keep: Callable[[str], bool] | None = None,
) -> ReaderView | None:
    """The caller's `ReaderView`, or `None` when nothing is withheld from it
    (`visible_page_filter`: the owner, or no bound caller). `withheld` is its
    argument of the same name. `keep` is a restricted caller's release
    decision that the request already built (`page_filter_over`), so its
    verdicts are reused. A `keep` that is the bound caller's own release under
    `purpose` (a `CallerRelease`) decides as that caller, as the view's own
    filter would."""
    who = principal if principal is not None else current_principal()
    pages = (
        visible_page_filter(vault_root, principal=who, purpose=purpose, withheld=withheld)
        if keep is None
        else page_filter_over(vault_root, keep, withheld=withheld)
    )
    if pages is None:
        return None
    viewer = who if who is not None else effective_principal()
    return ReaderView(
        vault_root, pages, principal=viewer,
        purpose=purpose, unit_identity_only=unit_identity_only,
        requests_own=principal is None and withheld is None and (
            keep is None or _release_decides_for(vault_root, keep, viewer, purpose)
        ),
    )


def preview_may_materialize(vault_root: Path, path: str, who: RequestPrincipal) -> bool:
    """Stop a known preview denial using only the selected path and current policy."""
    if (not who.resolved or reserved_paths.classify_logical(path).blocked
            or not _identity_path_accessible(vault_root, path)
            or raw_protection.permits(vault_root, path, who, derived=True, resolve_bytes=False) is False):
        return False
    policy = policy_module.load(vault_root)
    if policy.blocked:
        return False
    try:
        bound = connector_boundary.ceiling(vault_root, who, policy)
    except connector_boundary.BoundaryUnavailable:
        return False
    if policy.empty or bound_writer(vault_root) is not None:
        return True
    try:
        # Unresolved scopes can only narrow the result. Known scopes still supply their applicable ceilings.
        scopes = membership_module.evaluate_path_only(vault_root, path, policy, resolve_bytes=False).scope_ids
    except membership_module.MembershipUnresolved:
        return False
    if not bound.admits(scopes):
        return False
    decision = decide(
        scopes, audience=who.audience_id, purpose=_declared_purpose(vault_root, who, None), policy=policy,
    )
    if decision.level >= LEVEL_FULL:
        return True
    # A byte-bound grant can raise the standing floor. Organization caps still apply to it.
    return who.verified_authorization_session is not None and all(
        scope.organization_cap >= LEVEL_FULL for scope in decision.scope_contributions
    )


def release_allows_download(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    snapshot: bytes | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
) -> bool:
    """True only at FULL disclosure — a download hands over the complete bytes.

    Nothing below L6 can authorize one. An excerpt-level ceiling permits a
    bounded excerpt, not the file that excerpt was cut from; handing over the
    original would let any ceiling be escaped by asking for the artifact
    instead of the text.

    A call that gives the bytes, as `snapshot` or `artifact_copy`, also decides the references in a text file. A read
    can mark a reference, and a download cannot, so a file with one that the caller's view does not answer is refused,
    whether a withheld page answers it or no page does. A call without the bytes decides the level alone; each route
    that hands out bytes makes a call that gives them.
    """
    if snapshot is not None:
        # `release_level_for` runs `content_permits` itself; a snapshot is the one argument that call cannot see,
        # so only it earns a second check.
        who = principal if principal is not None else effective_principal()
        if not content_permits(vault_root, rel_path, who, snapshot=snapshot, artifact_copy=artifact_copy):
            return False
    return _binary_boundary(
        vault_root,
        rel_path,
        boundary_name="download",
        minimum_level=LEVEL_FULL,
        principal=principal,
        purpose=purpose,
        artifact_copy=artifact_copy,
        refused=_download_text_refusal(vault_root, rel_path, snapshot, artifact_copy, principal, purpose) is not None,
    )


def download_refusal(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    snapshot: bytes | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
) -> str | None:
    """Why `release_allows_download` refused these bytes, for a caller who may have the file but for its text.

    None means that the level refuses the file too, so a route answers as for a missing file. The reason is the same
    whether a hidden page answers the link or no page does.
    """
    reason = _download_text_refusal(vault_root, rel_path, snapshot, artifact_copy, principal, purpose)
    if reason is None:
        return None
    who = principal if principal is not None else effective_principal()
    if snapshot is not None and not content_permits(vault_root, rel_path, who, snapshot=snapshot, artifact_copy=artifact_copy):
        return None
    level = release_level_for(vault_root, rel_path, principal=principal, purpose=purpose, receipt_decision="withheld",
                              artifact_copy=artifact_copy)
    return reason if level is not None and level >= LEVEL_FULL else None


#: The most text that a download decides. A longer text is refused to a restricted caller: undecided, it could name a
#: hidden page.
_MAX_DECIDED_TEXT = 8 * 1024 * 1024
#: The part of a file that tells whether it holds text, so that a large picture or archive is not read whole.
_TEXT_HEAD = 64 * 1024


_HOLDS_LINK = "this file holds a link that you cannot open; read the page instead"
_TOO_LONG_TO_DECIDE = "this file is too long to check for links that you cannot open; read the page instead"
_KEPT_ON_REQUEST = "this page keeps a text that the person asked to keep whole; only read_page shows it"


def _download_text_refusal(
    vault_root: Path, rel_path: str, snapshot: bytes | None, artifact_copy: reserved_paths.GenericFileCopy | None,
    principal: RequestPrincipal | None, purpose: str | None,
) -> str | None:
    """Why the text of a download refuses it: a reference that no artifact the caller may see answers.

    A picture, a sound, a PDF or an archive holds no text that this can read, so its level alone decides it.
    The Markdown file of a page that keeps a text on request is refused to every caller (`kept_secrets`).
    """
    if snapshot is None and artifact_copy is None:
        return None
    if rel_path.lower().endswith(".md"):
        page = snapshot if snapshot is not None else _held_bytes(artifact_copy, artifact_copy.size)
        if kept_secrets.marked_text(rel_path, page.decode("utf-8", errors="replace")):
            return _KEPT_ON_REQUEST
    if not caller_restricted(vault_root, principal=principal):
        return None
    try:
        gate = _view_gate(vault_root, principal=principal, purpose=purpose)
    except AuthorizationSessionDecisionUnavailable:
        return _HOLDS_LINK  # Undecided is refused. The level cannot be decided either, so a route answers "missing".
    if not gate.judges_view():
        return None
    size = len(snapshot) if snapshot is not None else artifact_copy.size

    def read(length: int) -> bytes:
        return snapshot[:length] if snapshot is not None else _held_bytes(artifact_copy, length)

    from ..adopt import _TEXT_IMPORT_SUFFIXES

    named_text = (Path(rel_path).suffix.lower() in _TEXT_IMPORT_SUFFIXES
                  or (_FILE_TYPES.guess_type(rel_path)[0] or "").startswith("text/"))
    head = read(min(size, _TEXT_HEAD))
    wide = head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    if not named_text and not wide:
        try:
            codecs.getincrementaldecoder("utf-8")().decode(head, final=size <= _TEXT_HEAD)
        except UnicodeDecodeError:
            return None
        if b"\0" in head:
            return None
    if size > _MAX_DECIDED_TEXT:
        return _TOO_LONG_TO_DECIDE
    data = read(size)
    try:
        text = data.decode("utf-16" if wide else "utf-8")
    except UnicodeDecodeError:
        if not named_text:
            return None
        text = data.decode("latin-1")  # Every byte decodes, and a name in an older encoding keeps its ASCII letters.
    text = text.replace("\0", "")
    # The file as it stands, and its parsed page: YAML can spell a reference so that the raw text shows none.
    texts = list(dict.fromkeys((text, page_reference_text(text))))
    gate.prepare_text(texts)
    return _HOLDS_LINK if any(gate.unavailable_references(form) for form in texts) else None


def original_download_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> Callable[[str | None], bool] | None:
    """`allowed(original)` for a caller from whom a recorded position may be withheld, else `None`.

    A media sidecar records where its original was captured. That position is as sensitive as the
    original, so it reaches a caller only when `release_allows_download` would hand that caller the
    original. `None` means the caller is unrestricted (the owner), so nothing is decided per page.

    This is the same decision as `release_allows_download`, taken quietly: it asks what the caller may
    see, hands over no bytes, so it leaves no download receipt and hashes nothing. An original that a
    page does not name (`None`) licenses no position, so the position stays withheld. Each original is
    decided once per filter; build one per request, because the plane does not move while one runs.
    """
    vault_root = Path(vault_root)
    who = file_mode_restricted_caller(vault_root, principal)
    if who is None:
        return None
    decided: dict[str, bool] = {}

    def allowed(original: str | None) -> bool:
        if original is None:
            return False
        verdict = decided.get(original)
        if verdict is None:
            # `release_level_for` runs the same `content_permits` itself, so no second check is run here.
            level = release_level_for(
                vault_root, original, principal=who, purpose=purpose, record=False, require_unstripped=True,
            )
            verdict = decided[original] = level is not None and level >= LEVEL_FULL and _page_beside_permits(
                vault_root, original, who, minimum_level=LEVEL_FULL, purpose=purpose)
        return verdict

    return allowed


def release_download_filter(
    vault_root: Path,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    policy: Policy | None = None,
    tombstones: frozenset[str] | None = None,
) -> Callable[..., bool]:
    """`allowed(path)` deciding a download consult for every caller, quietly and once per path.

    This is the same decision as `release_allows_download`, taken the way `original_download_filter` takes it
    but without that filter's owner shortcut: an `audience: owner` rule still decides an owner. `snapshot`
    stands in for the file's content in the content floors, as it does for a download. The consult asks what
    the caller may see, hands over no bytes, so it leaves no receipt.

    The policy and the tombstone set are read once for the whole pass — a caller that has them hands them in,
    exactly as `release_level_for` already takes them, because the plane does not move while one pass runs.
    """
    vault_root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    if policy is None:
        policy = policy_module.load(vault_root)
    if tombstones is None:
        tombstones = lifecycle.tombstoned_paths(vault_root)
    decided: dict[tuple[str, bytes | None], bool] = {}

    def allowed(path: str, *, snapshot: bytes | None = None) -> bool:
        key = (path, snapshot)
        verdict = decided.get(key)
        if verdict is None:
            level = (
                release_level_for(
                    vault_root, path, principal=who, purpose=purpose, record=False,
                    policy=policy, tombstones=tombstones, require_unstripped=True,
                )
                # `release_level_for` runs `content_permits` itself; a snapshot is the one argument it cannot see.
                if snapshot is None or content_permits(vault_root, path, who, snapshot=snapshot)
                else None
            )
            verdict = decided[key] = level is not None and level >= LEVEL_FULL and _page_beside_permits(
                vault_root, path, who, minimum_level=LEVEL_FULL, purpose=purpose)
        return verdict

    return allowed


def withhold_position(
    vault_root: Path,
    page: dict[str, Any],
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
) -> dict[str, Any]:
    """`page` as a caller who may not download its original reads it: with no recorded position.

    The position is dropped from the frontmatter and from the raw text, after the page's own release
    decision has validated them, so every surface that renders a released page shows the same page. A raw
    text that cannot be shown without its position, because its frontmatter does not parse or spells the
    field in a way the removal misses, is withheld whole: this control fails closed.
    """
    from .. import preserve

    frontmatter = page.get("frontmatter")
    raw = page.get("content")
    fields = frontmatter if isinstance(frontmatter, dict) else (
        vault.parse_frontmatter(raw)[0] if isinstance(raw, str) else {}
    )
    if not capture_metadata.carries_position(fields) and not (isinstance(raw, str) and preserve.states_position(raw)):
        return page
    allowed = original_download_filter(vault_root, principal=principal, purpose=purpose)
    if allowed is None or allowed(originals.bound_path(fields)):
        return page
    out = dict(page)
    if isinstance(frontmatter, Mapping):
        out["frontmatter"] = capture_metadata.without_position(frontmatter)
    if isinstance(raw, str):
        shown = preserve.without_position_fields(raw)
        if shown is None:
            del out["content"]
        else:
            out["content"] = shown
    return out


def released_frontmatter_matches(released: Mapping[str, Any], frontmatter: Mapping[str, Any]) -> bool:
    """Whether `released` shows `frontmatter` whole, bar a position `withhold_position` drops.

    A release-integrity check compares what a caller was shown with what is stored. A position a
    caller may not see is withheld on purpose, so its absence is no sign that the release changed.
    """
    shown = released.get("frontmatter")
    return shown == frontmatter or shown == capture_metadata.without_position(frontmatter)


def release_allows_frames(
    vault_root: Path,
    rel_path: str,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
) -> bool:
    """True only at full disclosure.

    Frames are a structured direct representation of the source video, not the
    registered bounded Markdown excerpt projector. Until a typed image
    projector exists, every level below L6 must refuse rather than decode or
    return partial pixels.
    """
    who = principal if principal is not None else effective_principal()
    if not content_permits(vault_root, rel_path, who, derived=True, artifact_copy=artifact_copy):
        return False
    return _binary_boundary(
        vault_root,
        rel_path,
        boundary_name="video_frame",
        minimum_level=LEVEL_FULL,
        principal=principal,
        purpose=purpose,
        artifact_copy=artifact_copy,
    )


# ---------------------------------------------------------------------------
# Structure / review surfaces (C4) — an entry IS an existence oracle
# ---------------------------------------------------------------------------

#: Entry fields that name a vault item. A directory listing, a review queue, or
#: an inbound-link report leaks the same `id` that `fetch` turns into a body —
#: plus filename, size, mtime and frontmatter type — so the gate has to reach
#: these surfaces even though none of them returns "content" in the narrow
#: sense. Same class the excluded-tier change fixed for browse/overview at the
#: access-tier layer; this is the release-plane equivalent.
#:
#: ENUMERATED, not inferred. `_path_like` already requires a `.md` suffix and a
#: directory separator, so a non-path value in one of these fields simply never
#: matches — which is why widening the list is cheap. What it is NOT is a
#: recursive "drop any dict containing a withheld string anywhere": that would
#: erase whole response envelopes over one field, so the containment rule stays
#: keyed on names we have actually seen carry a vault path in a result.
#:
#: The second group is the mutation/adoption vocabulary — where a page WENT.
#: `manage_memory_file`, the trash/restore paths and `adoption_run`'s outcomes
#: all report a destination, and a destination names a page just as surely as
#: `path` does.
_ENTRY_PATH_FIELDS = (
    "path",
    "rel_path",
    "file",
    "target",
    "parent_path",
    "id",
    # Mutation / adoption results: where an item came from and went to.
    "target_path",
    "source_path",
    "original_path",
    "old_path",
    "new_path",
    "destination",
    "trash_path",
    "trash_meta_path",
    "result_path",
    "predecessor_path",
    "resolved_target_path",
    "logical_target_path",
    "logical_source_path",
    "sidecar_path",
    "ordering_path",
    "resource",
    "resource_path",
    # Derived graph and review structures: relation endpoints, pair members,
    # timeline anchors, and graph node keys (`file:<path>`). A proposed
    # relation names its target in `to`, a tension pair in `a`/`b`, and a
    # graph edge in `src_key`/`dst_key`, each as surely as `path` does.
    "to",
    "from",
    "a",
    "b",
    "topic_anchor",
    "chain_id",
    "src_key",
    "dst_key",
)

#: An unlisted key whose NAME says it carries an identifier is decided as if it
#: were listed. The enumeration above is what we have seen; this is the rule
#: for what we have not, so a new derived field such as `shared_source` or
#: `seed_key` fails closed on arrival instead of waiting to be noticed. A
#: non-path value in such a field is never decided, so the rule costs nothing
#: where it does not apply.
_IDENTIFIER_KEY_SUFFIXES = ("_path", "_key", "_anchor", "_source", "_target", "_ref")

#: Free-text fields whose wikilinks name pages, such as a proposed relation
#: bullet. An entry whose text links a withheld page is dropped whole: the
#: text is the proposal, and rewriting it would propose something else.
_ENTRY_TEXT_FIELDS = ("bullet",)

#: The prefix that wraps a vault path in a graph node key.
_FILE_NODE_PREFIX = "file:"


def _is_identifier_key(key: Any) -> bool:
    """True when a mapping key names a field that carries a vault identifier."""
    if not isinstance(key, str):
        return False
    return key in _ENTRY_PATH_FIELDS or key.endswith(_IDENTIFIER_KEY_SUFFIXES)


def _strip_identifier_prefix(value: str) -> str:
    """The path inside a `file:` node key or an `exomem://vault/` URI."""
    stripped = value.strip()
    if stripped.casefold().startswith(_FILE_NODE_PREFIX):
        return unquote(stripped[len(_FILE_NODE_PREFIX) :])
    encoded = context_refs.encoded_path(stripped)
    return value if encoded is None else unquote(encoded)


def _decode_pathish(value: str) -> str | None:
    """Percent-decode and fold a path-shaped string into one comparable form.

    Ordered AHEAD of every shape test, which is the fix for a real gap:
    `_path_like` used to require a literal `/` in the RAW string, so
    `<managed root>%2FNotes%2F….md` failed the shape test and never reached
    the resolver that would have unquoted it. A decoder that runs after the
    test it is supposed to inform is not a decoder.

    Decoding repeats to a fixed point, bounded at three rounds, so
    `%2520` -> `%20` -> ` ` lands on the same string a plain path would. A
    reference encoded four or more times therefore resolves to nothing and is
    KEPT rather than decided — acceptable because it is not a reachable leak:
    a client would have to decode four times to turn that string back into a
    file, no producer in this system emits that shape, and the bound is what
    stops a crafted string from driving unbounded work here. Trailing dots and whitespace
    go too: `foo.md.` names `foo.md` on the filesystems where it resolves at
    all, and leaving it un-normalized is one more spelling of the same file.
    """
    candidate = value.strip().replace("\\", "/")
    for _ in range(3):
        decoded = unquote(candidate)
        if decoded == candidate:
            break
        candidate = decoded.replace("\\", "/")
    candidate = candidate.strip().rstrip(". \t")
    return candidate or None


def _normalize_pathish(value: Any) -> str | None:
    """Canonical vault-relative form of a `.md`-shaped string, or `None`.

    N7: the shape test used to be `endswith(".md")` on the raw string with a
    literal forward-slash requirement, so a backslash-separated variant and an
    uppercase-extension variant both sailed past it while naming the same file
    on the filesystems where that matters. This repo already shipped 481278a
    for exactly that class, so the shape test routes through the same
    normalization `_canonical_reference` performs: separators folded,
    extension matched case-insensitively.

    (Spelled out in prose rather than shown as a literal example on purpose —
    a backslash-separated path in source reads as a Windows absolute path to
    `public_artifact_privacy`'s local-path rule, which then reports a leak.
    `scrubber._CREDENTIAL_PATTERN` carries a note about the same trap.)
    """
    if not isinstance(value, str):
        return None
    candidate = _decode_pathish(value)
    if candidate is None or "/" not in candidate and "." not in candidate:
        return None
    return candidate


def _path_like(value: Any) -> str | None:
    """The vault-relative artifact path `value` names, if it names one."""
    candidate = _normalize_pathish(value)
    if candidate is None or "/" not in candidate:
        return None
    return candidate


#: The endings of the attachments that a vault keeps: media, PDF and office files.
_ATTACHMENT_ENDINGS = tuple(sorted({
    *media_types.AUDIO_EXTS, *media_types.VIDEO_EXTS, *media_types.IMAGE_EXTS, *media_types.PDF_EXTS, *media_types.DOC_EXTS}))


def _names_a_file(text: str, *, place: bool = False) -> str | None:
    """The path that a stored `text` is, when it is nothing but the path of a page or an attachment, else None.

    A sentence can hold a slash and end in a file name too, so a space in the first folder's name makes a text of it,
    unless the caller knows that the text is a `place`. A place can also stand at the top, with no folder.
    """
    if "\n" in text or "[[" in text or "://" in text:
        return None
    if (path := _path_like(text) or (_bare_name(text) if place else None)) is None:
        return None
    if not place and re.search(r"\s", path.split("/", 1)[0]) and _kb_stripped(path) == path:
        return None
    name = path.split("#", 1)[0].split("|", 1)[0].rstrip().lower()
    endings = (obsidian_links.MARKDOWN_SUFFIX, *_ATTACHMENT_ENDINGS)
    return path if path.lower().endswith(endings) or name.endswith(endings) else None


def _bare_name(value: Any) -> str | None:
    """A bare artifact filename — meaningful only against a sibling directory."""
    candidate = _normalize_pathish(value)
    if candidate is None or "/" in candidate:
        return None
    return candidate


def _directory_of(node: Mapping[str, Any]) -> str | None:
    """The directory an entry's bare filenames are relative to.

    `browse_memory` and `overview` report folder rows as
    `{"path": "<dir>", "sample_names": ["foo.md", ...]}` — the names carry no
    directory of their own, so filtering them requires reading the sibling
    `path`. Without this, a withheld page leaks by filename from the very
    surface whose job is to enumerate the tree.

    N1(b): the SUBTREE-ROOT node carries `path: ""`, and returning `None` for
    it silently disabled the bare-name filter at the one node that matters —
    the root of the very subtree the caller asked about. `""` is a real
    directory (the scan root), so it is returned as `""` and only a
    non-string is `None`.
    """
    raw = node.get("path")
    if not isinstance(raw, str):
        return None
    return raw.strip().replace("\\", "/").rstrip("/")


#: The fields in which an answer names its own items, not what a writer stored. No marking pass reads them, so the
#: cross-check decides every path in them.
# nosemgrep: ep-word-set -- the closed field names of our own answers, a protocol and no vocabulary.
_OWN_ITEM_FIELDS = ("path", "paths")
#: The mappings of an answer whose keys a writer chose: the metadata of a unit, a block or a graph node, the tags of a
#: provenance comment, the fields and views of a collection, the filters of a saved query, the key of a reference to a
#: row and the plan titles of the agenda. A `path` directly in one of them is the writer's text and no item of the answer.
# nosemgrep: ep-word-set -- the closed field names of our own answers, a protocol and no vocabulary.
_WRITER_KEYED_FIELDS = ("metadata", "tags", "fields", "views", "filters", "key", "plans", "owner_not_declared")


def _names_own_item(location: tuple[Any, ...]) -> bool:
    """Whether the value at `location` is a path by which the answer names an item of its own."""
    while location and isinstance(location[-1], int):
        location = location[:-1]  # An entry of a list under the field.
    return bool(location) and location[-1] in _OWN_ITEM_FIELDS and not (
        len(location) > 1 and location[-2] in _WRITER_KEYED_FIELDS)


def _in_writer_keyed(location: tuple[Any, ...]) -> bool:
    """Whether the value at `location` stands directly under a key that a writer chose."""
    while location and isinstance(location[-1], int):
        location = location[:-1]
    return len(location) > 1 and location[-2] in _WRITER_KEYED_FIELDS


def _as_key(key: str) -> dict[str, str]:
    """A key of a mapping as an entry that the cross-check can decide. A writer can choose a key, such as the name of a
    collection's field, so it is judged as a writer's text, except directly under `path` or `paths`, which hold no
    mapping that a writer keys."""
    return {"key_path": key}


def _pages_before_fragment(address: str) -> Iterable[str]:
    """Each part of `address` that a fragment can follow, the longest first, because a name can hold a `#` too."""
    while "#" in address:
        address = address.rpartition("#")[0]
        yield address


def _entry_candidate_paths(
    entry: Any, directory: str | None = None, *,
    reference_markup: Callable[[str, str | None], list[str]] | None = None,
    _current_parent_binding: tuple[str, str] | None = None, own_fields: bool = False, location: tuple[Any, ...] = (),
    is_itself: Callable[[str, bool], bool] | None = None,
) -> list[str]:
    """Every vault path this entry names, whether as a field or bare string. With `own_fields`, the entry can hold text
    of a writer's own, so a path outside the managed root counts only where `_names_a_file` reads it as one, or where
    the entry's `location` in the answer shows that it names an item of the answer.

    `is_itself(path, own_item)` says that a path without `.md` names a file or, for an item of the answer, a folder that
    exists. It then stands for no page beside it: a withheld `photo.jpg.md` takes no visible `photo.jpg` out of a list.

    N1(a): `_bare_name` used to be consulted only for a list element that WAS
    a bare string, never for a bare filename sitting in a `path` field inside
    a dict — which is exactly the shape `largest[]` and `oldest_unmodified[]`
    use (`{"path": "note.md", "bytes": …}` relative to the scan root). Those
    entries therefore had no candidates at all and were kept unconditionally.
    With `directory` in hand a bare name resolves against it.
    """
    request_budget.checkpoint()
    found: list[str] = []

    def _add(value: Any, own_text: bool = own_fields, place: tuple[Any, ...] = location) -> None:
        if own_text and _in_writer_keyed(place):
            return  # Refusing it would leave out the mapping only for a withheld page. Later passes treat both cases alike.
        if isinstance(value, str):
            if reference_markup is not None:
                found.extend(reference_markup(value, directory))
            # A reference to an identity names no path that a writer could guess, so it needs its proof here too.
            own_text = own_text and not memory_refs.has_ref_prefix(value.strip().casefold())
            value = _strip_identifier_prefix(value)
            if _current_parent_binding is not None:
                parent_ref, path = _current_parent_binding
                reference, marker, fragment = value.partition("#")
                if reference == parent_ref:
                    from .. import semantic_units

                    if not marker or semantic_units.is_unit_anchor_shaped(unquote(fragment)):
                        value = path
        full = _path_like(value)
        if full is not None:
            if own_text and _kb_stripped(full) == full and _names_a_file(full) is None:
                return
            found.append(full)
            # Also carry the RAW spelling when decoding changed it. A file
            # literally named `a%20b.md` is only findable under its own name,
            # and `_path_like` has already decoded that away — so without this
            # a reference to the withheld percent-literal file is decided
            # against its permitted decoded twin. Both forms must clear.
            if isinstance(value, str):
                raw = value.strip().replace("\\", "/").strip("/")
                if raw and raw != full and raw.lower().endswith(".md"):
                    found.append(raw)
            # A reference field names a page the way a wikilink does: without
            # its extension, and possibly with a heading or alias. Decide the
            # page it names, not only the literal (which names no file).
            if not full.lower().endswith(".md") and not (is_itself is not None and is_itself(full, _names_own_item(place))):
                target = full.split("#", 1)[0].split("|", 1)[0].rstrip()
                # An address names no file, and a target that already has the ending needs no second one. The name of a
                # page can hold the sign of a fragment, and then the part before it names no page of this entry.
                if (target and context_refs.parse_ref(target) is None and not target.lower().endswith(".md")
                        and not (is_itself is not None and any(
                            page.lower().endswith(".md") and is_itself(page, False) for page in _pages_before_fragment(full)))):
                    found.append(f"{target}.md")
            return
        bare = _bare_name(value)
        if bare is None:
            return
        # `directory` may legitimately be `""` (the scan root), which is not
        # the same as "no directory known" — hence the `is not None` test.
        if directory is not None:
            found.append(f"{directory}/{bare}" if directory else bare)

    _add(entry)
    if isinstance(entry, Mapping):
        for name, value in entry.items():
            if _is_identifier_key(name):
                _add(value, own_fields and not _names_own_item((*location, name)), (*location, name))
            elif name in _ENTRY_TEXT_FIELDS and isinstance(value, str):
                for target in _WIKILINK_ANYWHERE.findall(value):
                    _add(target)
    return found


def _bridge_review_audience(entry: Any) -> str | None:
    """Return the approval audience carried only by a bridge-review reason."""
    if not isinstance(entry, Mapping):
        return None
    if "bridge_review" not in entry.get("categories", ()):
        return None
    for reason in entry.get("reasons", ()):
        if not isinstance(reason, Mapping) or reason.get("category") != "bridge_review":
            continue
        value = (reason.get("meta") or {}).get("bridge_audience")
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", value):
            return value
    return None


def _strip_bridge_review_audience(node: Mapping[Any, Any]) -> dict[Any, Any]:
    """Keep the routing hint internal to the terminal filter."""
    if node.get("category") != "bridge_review" or not isinstance(node.get("meta"), Mapping):
        return dict(node)
    meta = dict(node["meta"])
    meta.pop("bridge_audience", None)
    out = dict(node)
    out["meta"] = meta
    return out


def _reconcile_attention_counts(payload: Any) -> Any:
    """Do not leave filtered review entries reflected in public queue totals."""
    if (
        not isinstance(payload, Mapping)
        or not {"items", "summary", "shown", "total", "truncated", "note"}.issubset(payload)
        or not isinstance(payload.get("items"), list)
    ):
        return payload
    items = payload["items"]
    if not all(isinstance(item, Mapping) for item in items):
        return payload
    summary: dict[str, int] = {}
    # Every state the surface reports keeps its key, so the summary's shape
    # does not change with what was filtered.
    previous_states = payload.get("state_summary")
    states: dict[str, int] = (
        dict.fromkeys(previous_states, 0) if isinstance(previous_states, Mapping) else {}
    )
    for item in items:
        for reason in item.get("reasons", ()):
            if isinstance(reason, Mapping) and isinstance(reason.get("category"), str):
                category = reason["category"]
                summary[category] = summary.get(category, 0) + 1
        state = item.get("state")
        if isinstance(state, str):
            states[state] = states.get(state, 0) + 1
    out = dict(payload)
    if payload["total"] is None:
        # A filtered partial queue still has unseen candidates. Keep its missing totals and its coverage note.
        out["shown"] = len(items)
        out["summary"] = {key: count for key, count in summary.items() if key in (payload.get("summary") or {})}
        return out
    out.update(
        {
            "summary": summary,
            "shown": len(items),
            "total": len(items),
            "truncated": 0,
            "note": None,
        }
    )
    if "all_total" in out:
        out["all_total"] = len(items)
        out["state_summary"] = states
    return out


def store_notice_filter(vault_root, who, authorize_path=None, *, policy=None, purpose=None, tombstones=None):
    """Apply the same disclosure limits to a missing-store notice at discovery, refusal and release."""
    root = Path(vault_root)
    owner = raw_protection.has_unrestricted_access(root, who)
    if not who.resolved or (not owner and authorize_path is None):
        return lambda _path: False

    @functools.cache
    def basis():
        return (
            policy if policy is not None else policy_module.load(root),
            tombstones if tombstones is not None else lifecycle.tombstoned_paths(root),
            access.indexable_filter(root)[1],
            _declared_purpose(root, who, purpose),
        )

    def permits(path):
        rules, deleted, visible, use = basis()
        if rules.blocked:
            return False
        if path is None:
            return owner and connector_boundary.unrestricted(root, who)
        if (visible is not None and not visible(path)) or lifecycle.is_tombstoned_in(deleted, path):
            return False
        if not connector_boundary.permits(root, path, who, resolve_bytes=False):
            return False
        if not owner:
            return authorize_path(path)
        # A marker proves the path alone. It cannot prove a grant bound to the missing manifest's bytes.
        try:
            scopes = membership_module.evaluate_path_only(
                root, path, rules, resolve_bytes=False,
            ).require_classified()
        except membership_module.MembershipUnresolved:
            return False
        return decide(
            scopes, policy=rules, audience=who.audience_id, purpose=use, active_grants=(),
        ).level >= RELEASE_FLOOR

    return permits


@canonical_read
def filter_withheld_entries(
    vault_root: Path,
    payload: Any,
    *,
    principal: RequestPrincipal | None = None,
    purpose: str | None = None,
    _artifact_scan_demand: _ArtifactScanDemand | None = None,
    explicit_reference_markup: bool = False,
    mark_links: Callable[[str], str] | None = None,
    _current_parent_binding: tuple[str, str] | None = None,
    _item_receipt: bool = False,
    _page_version_id: str | None = None,
    _collection_notices: bool = False,
    _own_rows: bool = False,
    _own_texts: bool = False,
    on_path_unavailable: Callable[[str], None] | None = None,
) -> Any:
    """Drop list entries naming an item released below the floor.

    Generic over the payload shape on purpose: these eight surfaces return
    eight different envelopes (`entries`, `inbound`, `items`, `results`,
    per-type buckets), and enumerating each one is how a ninth surface ships
    ungated. Walking any JSON-shaped result and filtering on the paths it
    names covers them all, including shapes added later.

    Same three-state contract as every other consumer: `empty` -> untouched;
    `blocked` or an unresolved-but-expected principal -> every path-bearing
    entry dropped; otherwise decide each named path.

    The compiler can opt into explicit links in scalar metadata. Bare labels
    stay literal; the default projection keeps its existing reference rules.
    With `mark_links`, a text that links a withheld page stays with its links
    marked, as the same text stays where it links no page. A release strip
    comes first, so it still takes the source trail.
    """
    request_budget.checkpoint()
    vault_root = Path(vault_root)
    writer = bound_writer(vault_root)
    operation = writer._operation if writer is not None else None
    from ..collection_store import governance as canonical_governance

    metadata_evidence = canonical_governance._metadata_evidence(payload)
    coverage = type(metadata_evidence) is canonical_governance._CanonicalCoverageEvidence
    inspection_evidence = None if coverage else metadata_evidence
    if coverage:
        if operation is None:
            from ..collection_store import runtime as store_runtime

            if (metadata_evidence.root != vault_root.resolve()
                    or metadata_evidence.principal != (principal if principal is not None else effective_principal())
                    or not metadata_evidence.contributors):
                canonical_governance.OperationAuthorization.refuse()
            server = store_runtime.projection_route(vault_root, metadata_evidence.contributors[0][2])
            if server is None:
                canonical_governance.OperationAuthorization.refuse()
            # A pass outside the store thread gets fresh canonical authority, without waking publication work. It keeps
            # its allowance in the form that never holds the store thread waiting for a slot or a lock.
            with request_budget.checking(request_budget.checkpoint_for_queue()):
                return server.call(lambda: filter_withheld_entries(
                    vault_root, payload, principal=principal, purpose=purpose,
                    _artifact_scan_demand=_artifact_scan_demand,
                    explicit_reference_markup=explicit_reference_markup, mark_links=mark_links,
                    _current_parent_binding=_current_parent_binding, _own_rows=_own_rows, _own_texts=_own_texts), read_only=True, wake_maintenance=False)
        metadata_evidence = operation.validate_coverage_projection(payload, writer)
    title_read = getattr(inspection_evidence, "title_lookup", None)
    if title_read is not None:
        from ..collection_store import title_lookup

        if (inspection_evidence.root != vault_root.resolve()
                or inspection_evidence.principal != (principal if principal is not None else effective_principal())
                or not title_lookup.same_projection(payload, inspection_evidence)):
            return title_lookup.unavailable("QUERY_RELEASE_CHANGED")
        if title_read.verified:
            return payload  # The dispatcher already repeated canonical scope and field admission.
        if writer is None:
            return title_lookup.unavailable("QUERY_RELEASE_CHANGED")
        metadata_evidence = title_lookup.revalidate(writer, payload, inspection_evidence)
        if metadata_evidence is None:
            return title_lookup.unavailable("QUERY_RELEASE_CHANGED")
    elif inspection_evidence is not None:
        if operation is None:
            from ..collection_store import runtime as store_runtime

            if (inspection_evidence.root != vault_root.resolve()
                    or inspection_evidence.principal != (principal if principal is not None else effective_principal())):
                canonical_governance.OperationAuthorization.refuse()
            query_state = inspection_evidence.query_sources or inspection_evidence.history
            if query_state is not None:
                def recheck_query():
                    return filter_withheld_entries(
                        vault_root, payload, principal=principal, purpose=purpose,
                        _artifact_scan_demand=_artifact_scan_demand,
                        explicit_reference_markup=explicit_reference_markup, mark_links=mark_links,
                        _current_parent_binding=_current_parent_binding, _own_rows=_own_rows, _own_texts=_own_texts)

                if writer is not None:
                    with writer.read_collection(query_state.collection_id):
                        return recheck_query()
                server = store_runtime.projection_route(vault_root, query_state.manifest_path)
                if server is None:
                    canonical_governance.OperationAuthorization.refuse()
                with request_budget.checking(request_budget.checkpoint_for_queue()):
                    return server.call(recheck_query, read_only=True, wake_maintenance=False)
            if not store_runtime.served(vault_root):
                canonical_governance.OperationAuthorization.refuse()
            # Only a store writer in this process seals an inspection, and the serving store
            # thread admitted it in the dispatcher's pass. A caller's later pass, such as the
            # MCP layer's, has no bound operation to repeat that admission with.
            return payload
        inspection_evidence = operation.validate_inspection_projection(payload, writer.handle, writer=writer)
        metadata_evidence = inspection_evidence
    metadata_references = dict(
        _DECIDED_SLOTS.get() if metadata_evidence is None else metadata_evidence.references)
    primary_paths = payload.primary_paths if isinstance(payload, RelocationPreview) else ()
    policy = operation.policy if operation is not None else policy_module.load(vault_root)
    tombstones = operation.tombstones if operation is not None else None
    who = principal if principal is not None else effective_principal()
    fail_closed = policy.blocked or (not policy.empty and not who.resolved)

    @functools.cache
    def _view_judged() -> bool:
        """Whether the reference gate judges the whole answer by this caller's view after this check."""
        return (not fail_closed and caller_restricted(vault_root, principal=who)
                and not _file_policy_empty(vault_root, policy, principal=who))

    grants_hash = "" if fail_closed else _grants_hash(policy)
    declared_purpose = _declared_purpose(vault_root, who, purpose)
    verdicts: dict[str, bool] = {}
    decisions_by_path: dict[str, Decision | None] = {}

    def _tombstone_set() -> frozenset[str]:
        # File mode reads the live set once per pass, on first use: a later
        # response still sees a new deletion, and a pass no longer rescans the
        # tombstone tree twice per path.
        nonlocal tombstones
        if tombstones is None:
            tombstones = lifecycle.tombstoned_paths(vault_root)
        return tombstones

    def _tombstoned(rel_path: str) -> bool:
        return lifecycle.is_tombstoned_in(_tombstone_set(), rel_path)

    def _permitted(rel_path: str) -> bool:
        """True when this vault item may be named. Non-vault paths are NOT
        decided here — see `_is_vault_item`."""
        # A payload names the same page in many fields; decide it once per
        # call. Every stored verdict already reflects the tombstone check.
        request_budget.checkpoint()
        cached = verdicts.get(rel_path)
        if cached is not None:
            return cached
        if _tombstoned(rel_path):
            verdicts[rel_path] = False
            return False
        if fail_closed:
            return False
        decision = _decide_path(
            vault_root,
            rel_path,
            policy=policy,
            principal=who, audience=who.audience_id,
            purpose=declared_purpose,
            grants_hash=grants_hash,
            authorization_session=who.authorization_session_id,
            authorization_context=who.verified_authorization_session,
            tombstones=_tombstone_set(),
            on_unavailable=None if on_path_unavailable is None else lambda: on_path_unavailable(rel_path),
        )
        if decision is None and on_path_unavailable is not None:
            on_path_unavailable(rel_path)
        allowed = decision is not None and decision.level >= RELEASE_FLOOR
        decisions_by_path[rel_path] = decision
        _outcome_for_decision(
            vault_root,
            rel_path,
            decision=decision,
            policy=policy,
            audience=who.audience_id, principal=who,
            outcome="released" if allowed else "withheld",
            purpose=declared_purpose,
        )
        verdicts[rel_path] = allowed
        return allowed

    def _full_text(rel_path: str) -> bool:
        return _permitted(rel_path) and releases_body(decisions_by_path[rel_path])

    resolved_items: dict[str, tuple[str, ...]] = {}
    # One listing per directory per call: each entry by exact name. A directory's names grouped
    # by case-folded key are built only when an exact spelling names no file.
    listings: dict[Path, dict[str, os.DirEntry[str]] | None] = {}
    folded_listings: dict[Path, dict[str, list[str]]] = {}
    def _markup_targets(text: str) -> list[str]:
        targets = []
        for raw in _WIKILINK_ANYWHERE.findall(text):
            target, _explicit = _unwrap_reference(raw, is_wikilink_target=True)
            # Markdown's optional extension is identity syntax, not a literal tag.
            if "/" not in target and _is_markdown_path(target):
                target = target[:-3]
            if target:
                targets.append(target)
        return targets

    # Resolve the clipped bundle's explicit names once, through the existing index.
    resolved_markup: dict[str, tuple[str, ...]] = {}
    if explicit_reference_markup:
        resolved_markup = _resolved_prose_names(vault_root, {
            target for text in _iter_texts(payload) for target in _markup_targets(text) if _path_like(target) is None})

    def _reference_markup(text: str, directory: str | None) -> list[str]:
        found = []
        for target in _markup_targets(text):
            if _path_like(target) is not None:
                found.extend(_entry_candidate_paths(target, directory))
            else:
                found.extend(resolved_markup.get(target, ()))
        return list(dict.fromkeys(found))

    def _resolve_vault_item(rel_path: str) -> tuple[str, ...]:
        """The real vault-relative paths this reference names, or none.

        N6 established that a reference resolving to nothing under this vault
        is not the release plane's business. NEW-4 is the other half: the
        resolution itself has to be as forgiving as the SHAPE test already is.
        `_normalize_pathish` accepts `.MD` and folds separators, but this used
        to resolve with a bare `is_file()` — case-sensitive on Linux, no
        percent-decoding — so `.MD` and `%20` variants resolved to nothing and,
        under skip-not-deny, sailed through. That is platform-dependent
        disclosure: the same payload leaks on Linux and is filtered on macOS.
        Same class as shipped fix 481278a.

        Resolution walks components case-insensitively via `scandir` rather
        than indexing the whole vault, so the cost is O(depth) directory reads
        on a miss instead of a full walk per result. A spelling that several
        items share once case is folded names them all, and the caller
        releases the entry only when it may release each one.
        """
        request_budget.checkpoint()
        cached = resolved_items.get(rel_path)
        if cached is not None:
            return cached
        # What is only named as an absent page is no item of this vault here either
        # (`_named_as_absent`).
        result = tuple(path for path in _resolve_uncached(rel_path)
                       if _tombstoned(path) or not _named_as_absent(vault_root, path, who, policy))
        resolved_items[rel_path] = result
        return result

    def _walk_to_real_spelling(parts: list[str]) -> tuple[str, ...]:
        """Each vault item that ``parts`` names, spelled the way the vault spells it.

        Prefers an exact match so a page literally called `a%20b.md` still
        resolves to itself, then falls back to a case-insensitive one. The
        cheap `is_file()` probes this replaced were not sound on a
        case-insensitive filesystem: NTFS and APFS answer yes for `NOTE.MD`
        when the page on disk is `note.md`, so the resolver handed back the
        *requested* spelling and the release decision was made against a path
        the policy does not name. Because that decision is fail-closed, the
        observed effect was a permitted page dropped on Windows and macOS
        while the identical payload was released on Linux, where the spelling
        names nothing and the walk below finds the real one. Same payload,
        different answer per platform -- which is the whole thing this
        resolver exists to remove.

        Without an exact match, every item whose path matches once case is
        folded is named: `secret/Ledger.md` and `Secret/Ledger.md` are two
        pages under two policies, and the order of a listing must not pick one.

        In store mode a stored page may have no file, so the store's pages
        answer first, by the same rule. The disk answers for every path that
        the store does not serve, and a file at a path that it serves without a
        page is still named, so it can only withhold.
        """
        from ..vault_store import mode as store_mode
        from ..vault_store import read as store_read

        store = store_mode.store_mode_for_reads(vault_root)
        if store:
            exact = _stored_spellings(parts, folded=False)
            if exact is None:
                store = False  # the records stopped saying store mode: the disk answers
            elif exact:
                return exact
        exact = _disk_spellings(parts, folded=False)
        if exact and not (store and store_read.serves(vault_root, exact[0])):
            return exact
        matches = set(_disk_spellings(parts, folded=True))
        if store:
            matches.update(_stored_spellings(parts, folded=True) or ())
        return tuple(sorted(matches))

    def _disk_spellings(parts: list[str], *, folded: bool) -> tuple[str, ...]:
        """The regular files at ``parts``: its exact spelling, or each spelling that matches it
        once case is folded."""
        from ..vault_store import read as store_read

        branches: list[tuple[Path, list[str], os.DirEntry[str] | None]] = [(vault_root, [], None)]
        for part in parts:
            following: list[tuple[Path, list[str], os.DirEntry[str] | None]] = []
            for current, real, _entry in branches:
                # A store-owned page is a leaf even when its projection is absent or is a directory.
                if real:
                    parent = "/".join(real)
                    if store_read.serves(vault_root, parent) and (
                        store_read.page_exists(vault_root, parent)
                        or not store_read.holds_folder(vault_root, parent)
                    ):
                        continue
                if current not in listings:
                    try:
                        with os.scandir(current) as scanned:
                            listings[current] = {item.name: item for item in scanned}
                    except OSError:
                        listings[current] = None
                listing = listings[current]
                if listing is None:
                    continue
                if folded:
                    groups = folded_listings.get(current)
                    if groups is None:
                        groups = folded_listings[current] = {}
                        for name in listing:
                            groups.setdefault(name.casefold(), []).append(name)
                    names: Sequence[str] = groups.get(part.casefold(), ())
                else:
                    names = (part,) if part in listing else ()
                following.extend((current / name, [*real, name], listing[name]) for name in names)
            branches = following
        found = []
        for _current, real, entry in branches:
            try:
                # The entry's own file type proves a regular file without a stat; a symlink
                # leaf is followed exactly as `Path.is_file` followed it.
                if entry is not None and entry.is_file():
                    found.append("/".join(real))
            except OSError:
                continue
        return tuple(found)

    # A folder's stored children grouped by case-folded name, read once per call in one statement.
    stored_folded: dict[str, dict[str, list[tuple[str, bool]]]] = {}

    def _stored_spellings(parts: list[str], *, folded: bool) -> tuple[str, ...] | None:
        """The stored pages at ``parts``, by the disk walk's rule, or None when the store no
        longer answers."""
        from ..collection_store import connection as store_connection
        from ..vault_store import directory as store_directory
        from ..vault_store import read as store_read

        try:
            if not folded:
                rel = "/".join(parts)
                with store_read.snapshot(vault_root) as view:
                    held = view.page_meta(rel) is not None
                return (rel,) if held and store_read.serves(vault_root, rel) else ()
            branches: list[list[str]] = [[]]
            for index, part in enumerate(parts):
                leaf = index == len(parts) - 1
                following: list[list[str]] = []
                for real in branches:
                    folder = "/".join(real)
                    groups = stored_folded.get(folder)
                    if groups is None:
                        # No index serves a case-folded name, so this reads the folder's names.
                        groups = stored_folded[folder] = {}
                        for name, child in store_directory.stored_children(vault_root, folder).items():
                            groups.setdefault(name.casefold(), []).append((name, child.meta is not None))
                    following.extend(
                        [*real, name] for name, page in groups.get(part.casefold(), ()) if page == leaf
                    )
                branches = following
        except store_connection.CollectionStoreError as error:
            if error.code != store_read.NOT_ACTIVE:
                raise
            return None
        return tuple(
            rel for rel in ("/".join(real) for real in branches) if store_read.serves(vault_root, rel)
        )

    def _resolve_uncached(rel_path: str) -> tuple[str, ...]:
        if _tombstoned(rel_path):
            normalized = _normalize_pathish(rel_path)
            return () if normalized is None else (normalized,)
        if rel_path in _EXACT_REPORT_PATHS.get():
            try:
                reserved_paths.inspect_generic_file(vault_root, rel_path, physical=True)
            except (OSError, reserved_paths.ReservedPathLeafError):
                verdicts[rel_path] = False
            return (rel_path,)
        if rel_path.startswith(("http://", "https://")) or context_refs.parse_ref(rel_path) is not None:
            return ()
        # RAW spelling first. `_decode_pathish` is otherwise unconditional,
        # which meant a file literally named `a%20b.md` could never resolve to
        # itself — the decode turned it into `a b.md`, so a reference to the
        # withheld percent-literal file landed on its permitted decoded twin
        # and was kept. Exotic, but the file's own name is the most specific
        # evidence available, and `_walk_to_real_spelling` prefers an exact
        # match, so the literal wins wherever it exists.
        raw = rel_path.strip().replace("\\", "/").strip("/")
        if raw and ".." not in raw.split("/"):
            resolved = _walk_to_real_spelling(raw.split("/"))
            if resolved:
                return resolved
        candidate = _decode_pathish(rel_path)
        if candidate is None:
            return ()
        candidate = candidate.strip("/")
        # FOLD `..` rather than rejecting it. Rejecting outright returned
        # `None`, and under the skip-not-deny contract `None` means KEEP — so
        # `…/Insights/../Patterns/withheld.md` survived, where the previous
        # `.resolve()` correctly dropped it. `[x](../Patterns/foo.md)` is the
        # standard relative markdown link, so this shape is ordinary
        # authoring, not an attack. Only a fold that ESCAPES the root is
        # rejected, and then as "not a vault item" rather than as a denial.
        parts: list[str] = []
        for part in candidate.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if not parts:
                    return ()  # escapes the vault root
                parts.pop()
                continue
            parts.append(part)
        if not parts:
            return ()
        # One walk, not a fast `is_file()` probe followed by a slow fallback.
        # The probe was unsound wherever the filesystem folds case: it answered
        # yes for a spelling the page does not have, and the release decision
        # was then made against a path the policy never names.
        return _walk_to_real_spelling(parts)

    def _candidate_paths(entry, directory, location):
        # Only exact producer-bound metadata slots avoid physical-byte proof.
        # A sibling body or another occurrence of the same path remains ordinary.
        request_budget.checkpoint()
        if location == ("id",) and _page_version_id is not None and entry == _page_version_id:
            return []
        if metadata_references:
            if isinstance(entry, Mapping):
                entry = {key: value for key, value in entry.items()
                         if metadata_references.get((*location, key)) != value}
            elif metadata_references.get(location) == entry:
                return []
        return _named_paths(entry, directory, location)

    def _named_paths(entry, directory, location=()):
        if (_current_parent_binding is not None and location[:2] == ("revision_history", "revisions")
                and len(location) == 3 and isinstance(entry, Mapping) and "path" in entry):
            # A kept revision names the path that the bound page had then. The history admitted it at that path,
            # and after a move no file has it, so here it is decided as the page it belongs to.
            entry = {**entry, "path": _current_parent_binding[1]}
        return _entry_candidate_paths(
            entry, directory,
            reference_markup=_reference_markup if explicit_reference_markup else None,
            _current_parent_binding=_current_parent_binding,
            # An answer prints what a writer stored, which may be a guess. The paths of files are marked before this,
            # withheld or absent alike, and the reference gate judges the other texts, so this check refuses none.
            own_fields=_own_texts and _view_judged() and not _names_own_item(location), location=location,
            is_itself=_is_itself,
        )

    @functools.cache
    def _is_itself(path: str, own_item: bool) -> bool:
        from ..vault_store import directory as store_directory

        if _resolve_vault_item(path):
            return True
        named = _normalize_pathish(path) if own_item else None
        return named is not None and store_directory.is_dir(vault_root, named)

    @functools.cache
    def _notice_paths() -> frozenset[str]:
        hears = store_notice_filter(
            vault_root, who, policy=policy, purpose=declared_purpose, tombstones=_tombstone_set(),
        )
        return owner_notice_paths(vault_root, hears)

    def _kept_paths(entry: Any, directory: str | None = None, location=()) -> list[str] | None:
        kept = _decided_paths(entry, directory, location)
        return [] if kept is None and _links_visible_pages(entry) else kept

    addressed: dict[str, bool] = {}
    #: A reply that names the statement it read or wrote proves it by the hash of its page, and by nothing else.
    proven_by_hash = isinstance(payload, Mapping) and not {"unit_ref", "removed_unit_ref"}.isdisjoint(payload)

    @functools.cache
    def _id_owners() -> Mapping[str, tuple[str, ...]]:
        """The pages that hold each id which this reply names, by one lookup, because a lookup can read every page."""
        named = {
            memory_refs.parse_memory_ref(token.strip("[]").split("|", 1)[0].split("#", 1)[0])
            for text in _iter_texts(payload) for token in context_refs.ARTIFACT_REFERENCE_TOKEN.findall(text)
        }
        return memory_refs.paths_for_ids_read_only(vault_root, named - {None})

    def _statement_page(value: str) -> tuple[str, ...]:
        """The page of a statement whose address is a path and a fragment.

        A name can hold the sign that starts the fragment, so the longest part that names a file is the page.
        """
        return next(filter(None, map(_resolve_vault_item, _pages_before_fragment(value))), ())

    def _permits_address(value: str) -> bool:
        """Whether `value` is the memory address of a page, or of a statement on it, that this caller may see.

        A view or a connector ceiling holds files. It holds no address, so the page behind the address decides. One
        page that the caller may see is enough: a refusal would tell them that a withheld page holds the same id.
        A file whose own name has the sign of a fragment is no statement of another page, so its own text decides.
        """
        if proven_by_hash or _resolve_vault_item(value):
            return False
        memory_id = memory_refs.parse_memory_ref(value.split("#", 1)[0])
        address = memory_id or value
        if address not in addressed:
            # A page with no id has its path for an address.
            pages = _id_owners().get(memory_id, ()) if memory_id else _statement_page(value)
            addressed[address] = any(
                _independent_content_permits(vault_root, path, who) and _permitted(path) for path in pages)
        return addressed[address]

    def _decided_paths(entry: Any, directory: str | None, location) -> list[str] | None:
        raw_diff = primary_paths and len(location) == 2 and location[0] == "pages"
        candidates = _candidate_paths(entry, directory, location)
        if not candidates:
            return None if raw_diff else candidates
        review_audience = _bridge_review_audience(entry)
        found_path = False
        for rel_path in candidates:
            if not _independent_content_permits(vault_root, rel_path, who):
                if fail_closed or not _permits_address(rel_path):
                    return None
                found_path = True
                continue
            if fail_closed:
                _record_blocked_outcome(who.audience_id)
                return None
            # Decide the REAL path the reference resolves to, not the spelling
            # it happened to use — otherwise a `.MD` or percent-encoded variant
            # is decided against a path that does not exist.
            resolved = _resolve_vault_item(rel_path)
            if not resolved:
                continue  # not a vault item -> not the release plane's business
            found_path = True
            if review_audience is not None and who.audience_id == OWNER_AUDIENCE:
                # A bridge-review finding is owner work derived from an exact
                # release approval. It remains actionable when that approval
                # is stale; hiding it then would strand the required reapproval.
                if not all(content_permits(vault_root, path, who) for path in resolved):
                    return None
                continue
            # A spelling that several items share is released only when each of them is.
            permits = _full_text if raw_diff else _permitted
            if not all(permits(path) for path in resolved):
                return None
        return None if raw_diff and not found_path else candidates

    def _links_visible_pages(entry: Any) -> bool:
        """Whether a page that a restricted caller may see answers each link of a text, by the rule of the reference
        gate. A withheld page of the same name then drops no link, so the caller does not learn of it."""
        if fail_closed or not isinstance(entry, str) or not caller_restricted(vault_root, principal=who):
            return False
        targets = _markup_targets(entry)

        def pages(target: str) -> Iterator[str]:
            if _path_like(target) is None:
                yield from resolved_markup.get(target) or _resolved_prose_names(vault_root, {target}).get(target, ())
                return
            page = target + obsidian_links.MARKDOWN_SUFFIX  # A link may leave out the ending and the managed root.
            for spelling in (target, page, managed_join(target), managed_join(page)):
                yield from _resolve_vault_item(spelling)

        return bool(targets) and all(
            any(_permitted(path) and _independent_content_permits(vault_root, path, who) for path in pages(target))
            for target in targets)

    def _marked_text(value: Any, directory: str | None, location) -> str | None:
        """A text that `_kept_paths` refused, with its links marked, or None where it still names a withheld page."""
        if mark_links is None or fail_closed or not isinstance(value, str) or not _WIKILINK_ANYWHERE.search(value):
            return None
        marked = mark_links(value)
        return None if _kept_paths(marked, directory, location) is None else marked

    def _is_admitted_source_versions(node: Any) -> bool:
        fields = {"path", "hash"}
        if type(node) is not list or any(_artifact_text_key(key) for key in fields):
            return False
        return all(
            type(entry) is dict
            and all(type(key) is str and type(value) is str for key, value in entry.items())
            and entry.keys() == fields
            and metadata_references.get(("source_versions", index, "path")) == entry["path"]
            for index, entry in enumerate(node)
        )

    def _walk(node: Any, *, directory: str | None = None, location=(), candidates=None) -> Any:
        request_budget.checkpoint()
        if isinstance(node, Mapping) and any(
            not _independent_content_permits(vault_root, path, who) and not _permits_address(path)
            for path in _named_paths(node, directory, location)
        ):
            return None
        if (location == ("source_versions",) and inspection_evidence is not None
                and _is_admitted_source_versions(node)):
            # Exact admitted metadata has no ordinary references or nested text.
            # The always-on credential scrubber still visits every string later.
            return node
        if isinstance(node, Mapping):
            node = _strip_bridge_review_audience(node)
            # A terminal surface may assemble a released bridge without using
            # the find/page serializers (review context and structure views do
            # this).  Anchor stripping to the bridge entry itself; never rely
            # on a restricted dependency also appearing in the result pool.
            if candidates is None:
                candidates = _candidate_paths(node, directory, location)
            for resolved in (path for candidate in candidates for path in _resolve_vault_item(candidate)):
                if not _permitted(resolved):
                    continue
                decision = decisions_by_path.get(resolved)
                if decision is not None and decision.release_strip:
                    node = bridges.strip_provenance(
                        node,
                        decision.release_strip,
                        direct_page="body" in node or "frontmatter" in node,
                    )
            here = _directory_of(node)
            if here is None:
                here = directory
            kept_pairs: dict[Any, Any] = {}
            for key, value in node.items():
                child_location = (*location, key)
                if _read_by_view(child_location, own_rows=_own_rows) and _view_judged():
                    # The reader of a page or a row has judged its values, and alike for a withheld and an absent page.
                    # This check refuses a name only when a withheld page has it, so a writer could test guesses here.
                    if _artifact_scan_demand is not None:
                        _artifact_scan_demand.required = True
                    kept_pairs[key] = value
                    continue
                # A map keyed BY vault path (`outcomes[source] = {...}`) leaks
                # through its KEYS, which no amount of value filtering reaches.
                if _path_like(key) is not None and _kept_paths(_as_key(key), here, location) is None:
                    continue
                # …and a map VALUE that is itself an entry gets the same
                # predicate a list entry gets. Without this, the whole check
                # was list-shaped: `{"outcomes": {src: {"target_path": X}}}`
                # sailed through because nothing in it was a list.
                child_candidates = None
                if _is_identifier_key(key) or isinstance(value, Mapping):
                    child_candidates = _kept_paths(value, here, child_location)
                    if child_candidates is None:
                        continue
                elif explicit_reference_markup and isinstance(value, str) and _WIKILINK_ANYWHERE.search(value):
                    # Explicit link syntax is a reference; an unmarked tag/status stays literal.
                    if _kept_paths(value, here, child_location) is None:
                        if (marked := _marked_text(value, here, child_location)) is None:
                            continue
                        value = marked
                if _artifact_scan_demand is not None and _artifact_text_key(key):
                    _artifact_scan_demand.required = True
                kept_pairs[key] = _walk(value, directory=here, location=child_location,
                                        candidates=child_candidates)
            return kept_pairs
        # N5: tuples, sets and frozensets are ordinary JSON-shaped containers
        # here, and returning them by identity made every one of them an
        # unfiltered channel — `adopt` alone returns 18 tuple-valued fields.
        if isinstance(node, (list, tuple, set, frozenset)):
            kept = []
            for index, entry in enumerate(node):
                child_location = (*location, index)
                if _collection_notices and location == ("unreadable_manifests",):
                    path = unserved_notice_path(entry)
                    if path is not None:
                        if path in _notice_paths():
                            if _artifact_scan_demand is not None:
                                _artifact_scan_demand.required = True
                            kept.append(dict(entry))
                        continue
                child_candidates = _kept_paths(entry, directory, child_location)
                if child_candidates is not None:
                    kept.append(_walk(entry, directory=directory, location=child_location,
                                      candidates=child_candidates))
                elif (marked := _marked_text(entry, directory, child_location)) is not None:
                    kept.append(marked)
            if isinstance(node, (set, frozenset)):
                # Rebuilt from the filtered members; a set of dicts is not a
                # real shape, so only hashable members survive this path.
                return type(node)(kept)
            if isinstance(node, tuple):
                rebuild = getattr(type(node), "_make", None)
                return rebuild(kept) if rebuild is not None else type(node)(kept)
            return kept
        return node

    def _pages_named(node, directory=None, location=()):
        """The candidates the walk below asks about, found the way it finds them.

        A page this misses is decided on a request of its own, and one it adds is decided for nothing:
        a drift between the two costs requests and never a verdict.
        """
        request_budget.checkpoint()
        if isinstance(node, Mapping):
            here = _directory_of(node)
            here = directory if here is None else here
            for key, value in node.items():
                child_location = (*location, key)
                if _read_by_view(child_location, own_rows=_own_rows) and _view_judged():
                    continue
                if _path_like(key) is not None:
                    yield from _candidate_paths(_as_key(key), here, location)
                if _is_identifier_key(key) or isinstance(value, Mapping):
                    yield from _candidate_paths(value, here, child_location)
                yield from _pages_named(value, here, child_location)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for index, entry in enumerate(node):
                child_location = (*location, index)
                yield from _candidate_paths(entry, directory, child_location)
                yield from _pages_named(entry, directory, child_location)

    from ..collection_store import ownership

    if (request_decisions() is not None and operation is None and not fail_closed
            and not ownership.file_only(vault_root)):
        # The store decides the pages of one pass together; a vault with no store has none to announce.
        root_candidates = _candidate_paths(payload, None, ()) if isinstance(payload, Mapping) else ()
        resolved_paths = (
            resolved for candidate in (*root_candidates, *_pages_named(payload))
            for resolved in _resolve_vault_item(candidate)
        )
        announce((*primary_paths, *resolved_paths) if primary_paths else resolved_paths)
    if primary_paths and not all(_full_text(path) for path in primary_paths):
        # A primary page can supply lines to another page, and the token names the page it binds.
        # The step is the same whatever the page holds, so it reveals nothing the caller cannot read.
        payload = {
            "operation": payload["operation"], "path": payload["path"], "mutated": False,
            "pages": [], "pages_complete": False, "next_action": RELOCATION_WITHHELD_NEXT_ACTION,
        }
    filtered = _walk(payload)
    if title_read is not None and filtered != payload:
        return title_lookup.unavailable("QUERY_RELEASE_CHANGED")
    if _item_receipt and writer is not None and isinstance(filtered, dict) and isinstance(payload, Mapping):
        filtered = _name_committed_store_row(writer, payload, filtered)
    if _item_receipt and policy.empty and who.resolved and writer is None and isinstance(filtered, dict):
        paths, version = filtered.get("paths"), filtered.get("after_item_hash")
        if (isinstance(paths, list) and len(paths) == 1 and isinstance(paths[0], str)
                and isinstance(version, str) and _is_markdown_path(paths[0])
                and isinstance(filtered.get("user_summary"), str)
                and isinstance(filtered.get("item_key", filtered.get("plan_id")), str)):
            path = paths[0]
            decision = decisions_by_path.get(path)
            if (resolved_items.get(path) == (path,) and decision is not None
                    and decision.level == LEVEL_FULL and not decision.release_strip):
                # The ordinary path decision is already complete. The receipt binds the exact title bytes,
                # so a replay needs no current manifest recipe and a SQLite row token cannot pass.
                filtered = _name_committed_file_item(vault_root, filtered, path, version)
    if (
        isinstance(payload, Mapping)
        and {"items", "summary", "shown", "total", "truncated", "note"}.issubset(payload)
        and isinstance(payload.get("items"), list)
        and isinstance(filtered, Mapping)
        and len(filtered.get("items", ())) != len(payload["items"])
    ):
        return _reconcile_attention_counts(filtered)
    if metadata_evidence is not None:
        filtered = canonical_governance._seal_metadata_projection(filtered, metadata_evidence)
    if _artifact_scan_demand is not None:
        _artifact_scan_demand.complete = True
    return filtered
