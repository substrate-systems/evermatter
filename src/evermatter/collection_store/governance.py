"""Canonical collection subjects and request-local authorization.

Only persisted identity metadata participates in a current-state decision.
Payloads and projected views are never an authorization source.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import sys
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from itertools import chain, islice, product, zip_longest
from pathlib import Path
from typing import Any

from .. import (
    access,
    call_spans,
    capabilities,
    context_refs,
    find_corpus,
    sensitivity_classes,
    state_paths,
    vault,
)
from .. import structured_collections as collections
from ..find_types import ParsedPage
from ..governance import authorization_session_authority as authority
from ..governance import (
    authorization_session_lifecycle,
    connector_boundary,
    egress,
    lifecycle,
    membership,
    policy,
    raw_protection,
    store,
)
from ..governance.decisions import Decision, decide
from ..governance.principal import RequestPrincipal, effective_principal
from ..planning_values import PlanningValues
from ..vocabulary import registry
from . import connection, tokens, types
from .summary import SUMMARY

logger = logging.getLogger(__name__)

#: Row decisions one summary release may stream when policy varies by row; past it, a typed refusal.
MAX_SUMMARY_ROW_DECISIONS = 100_000
#: The distinct row metadata values that one `RowFilter` decides, a decision each; a collection whose
#: rows carry more is decided row by row instead, so a filter's cost stays within one read's budget.
MAX_FILTER_METADATA = 1_000
RELEASE_LIMIT = "COLLECTION_RELEASE_LIMIT"
#: The optional key of a subject's governance metadata that holds its sensitivity classes. It is the item field
#: and manifest key of the same name, and no membership selector reads it.
SENSITIVITY = sensitivity_classes.FIELD
#: The owner's refusal on a connection whose write the host's connector boundary limits. Its words
#: depend only on the collection's manifest, so they show the connection no hidden row.
CONNECTOR_LIMITED = "COLLECTION_CONNECTOR_LIMITED"
#: Where the boundary does not limit an owner's write, so an inspect there returns lifecycle guards
#: that a write accepts (`visible_snapshot`).
UNLIMITED_WRITE_ROUTES = ("from the owner's CLI or a stdio connection, or from a client whose entry in the host's "
                          "connector boundary configuration denies it no scope")
_PROJECTION_RELEASE_ERRORS = (
    collections.CollectionError, membership.MembershipUnresolved, ValueError, TypeError, KeyError, sqlite3.Error,
)


#: `json.dumps` with these options builds an encoder for each call, and a whole read encodes every row.
_json = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode


def _project_keys(frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(sorted({value.lower() for value in find_corpus.all_projects(frontmatter)}))


def manifest_metadata(
    text: str, *, vault_root: Path | None = None, carried: Iterable[object] = ()
) -> str:
    """The manifest's governance metadata. A `vault_root` also checks the declared `sensitivity` floor against
    the registry; stored manifests are read without it, because the registry may have retired a class since.
    `carried` is the floor of the version a revision replaces: it keeps a retired class of it and adds none."""
    data, _, _ = vault.parse_frontmatter(text, strict=True)
    if not isinstance(data, dict):
        raise ValueError("canonical manifest metadata is invalid")
    for name in ("tags", "classes", SENSITIVITY):
        if name in data and data[name] is not None and not isinstance(data[name], list):
            raise ValueError("canonical manifest metadata is invalid")
    page = ParsedPage(Path("_collection.md"), "_collection.md", data, "", "", 0)
    metadata: dict[str, list[str]] = {
        "projects": list(_project_keys(data)),
        "tags": sorted(set(page.tags)),
        "classes": sorted({str(value).lower() for value in (data.get("classes") or [])}),
    }
    if vault_root is not None:
        try:
            sensitivity_classes.require_owner_removal(
                vault_root, carried, data.get(SENSITIVITY) or (), item="the collection's class floor")
            if data.get(SENSITIVITY):
                sensitivity_classes.validated(vault_root, data[SENSITIVITY], carried)
        except sensitivity_classes.SensitivityError as error:
            raise collections.CollectionError(error.code, error.reason) from error
    return _json(_with_sensitivity(metadata, data.get(SENSITIVITY) or []))


def row_metadata(schema: collections.ItemSchema, values: Mapping[str, Any], metadata: str) -> str:
    projects = _metadata(metadata)["projects"]
    selected = {}
    for name in ("tags", "classes"):
        if name in schema.fields and name in values:
            collections.validate_field_value(name, values[name], schema.fields[name])
            selected[name] = values[name]
    page = ParsedPage(Path("item.md"), "item.md", selected, "", "", 0)
    classes = selected.get("classes") or []
    if not isinstance(classes, list):
        raise ValueError("canonical row classes must be a list")
    sensitivity = [*floor_of(metadata), *_own_classes(schema, values)]
    return _json(_with_sensitivity({"projects": projects, "tags": sorted(set(page.tags)),
                                    "classes": sorted({str(value).lower() for value in classes})}, sensitivity))


def require_registered(
    vault_root: Path, schema: collections.ItemSchema, values: Mapping[str, Any],
    before: Mapping[str, Any] | None = None,
) -> None:
    """Refuse a row that names a `sensitivity` class the registry does not hold. A revision does not call this:
    a stored row keeps a class that the registry has since retired. An update passes the stored row as `before`,
    so it keeps a deprecated class the row already carries and cannot add one, and under a class policy only the
    owner drops one (`sensitivity_classes.require_owner_removal`)."""
    own = _own_classes(schema, values)
    carried = _own_classes(schema, before) if before is not None else []
    try:
        sensitivity_classes.require_owner_removal(vault_root, carried, own, item="this record")
        if own:
            sensitivity_classes.validated(vault_root, own, carried)
    except sensitivity_classes.SensitivityError as error:
        raise collections.CollectionError(error.code, error.reason) from error


def classification(
    row_json: str, schema: collections.ItemSchema, values: Mapping[str, Any]
) -> sensitivity_classes.Classification:
    """The classes a stored row carries and where they came from: its own field, else its collection's floor."""
    classes = tuple(_metadata(row_json).get(SENSITIVITY, ()))
    own = bool(_own_classes(schema, values))
    if not classes:
        return sensitivity_classes.Classification()
    return sensitivity_classes.Classification(
        classes, sensitivity_classes.BASIS_DECLARED if own else sensitivity_classes.BASIS_COLLECTION_FLOOR
    )


def held_metadata(schema: collections.ItemSchema, candidate: Mapping[str, Any], metadata: str,
                  before: Mapping[str, Any] | None = None) -> str:
    attempted = candidate.get("item", {})
    if candidate.get("action") == "update":
        if before is None:
            raise ValueError("held target is unavailable")
        attempted = dict(before)
        attempted.update(candidate.get("changes", {}))
        for name in candidate.get("delete_fields", ()):
            attempted.pop(name, None)
    return row_metadata(schema, attempted, metadata)


def reprojected(captured: str, metadata: str) -> str:
    """``captured`` metadata under a revised manifest: its own tags and classes, the manifest's projects.

    A revise gives this to material it does not validate again, so its release follows the new projects. It
    keeps the sensitivity classes it holds and adds the revised manifest's floor.
    """
    preserved = _metadata(captured)
    preserved["projects"] = _metadata(metadata)["projects"]
    return _json(_with_sensitivity(preserved, [*preserved.pop(SENSITIVITY, ()), *floor_of(metadata)]))


def floor_of(metadata: str) -> tuple[str, ...]:
    """The sensitivity classes that a manifest's governance metadata sets as every row's floor."""
    return tuple(_metadata(metadata).get(SENSITIVITY, ()))


def inherited_changed(before: str, after: str) -> bool:
    """Whether two manifest metadata values differ in what every row inherits: its projects or its sensitivity floor."""
    old, new = _metadata(before), _metadata(after)
    return old["projects"] != new["projects"] or old.get(SENSITIVITY, []) != new.get(SENSITIVITY, [])


def _own_classes(schema: collections.ItemSchema, values: Mapping[str, Any]) -> list[str]:
    """The classes a row names in its `sensitivity` field."""
    spec = schema.fields.get(SENSITIVITY)
    if not sensitivity_classes.takes_list(spec) or values.get(SENSITIVITY) is None:
        return []
    collections.validate_field_value(SENSITIVITY, values[SENSITIVITY], spec)
    return list(values[SENSITIVITY])


def _with_sensitivity(metadata: dict[str, list[str]], classes: Iterable[object]) -> dict[str, list[str]]:
    """``metadata`` with its `sensitivity` classes as registry keys, sorted. A subject without any keeps no key, so
    metadata written before the field existed keeps its exact bytes. The key form is the registry's token form,
    so `Tax ID` and `TAX_ID` store as the `tax-id` that a policy selecting the class names."""
    normalized = sorted({registry.token(str(value)) for value in classes} - {""})
    return {**metadata, SENSITIVITY: normalized} if normalized else metadata


def _pass_release_limit(error: collections.CollectionError) -> None:
    """Re-raise the typed summary release limit, which a generic not-found refusal would hide."""
    if error.code == RELEASE_LIMIT:
        raise error


def _metadata(raw: str) -> dict[str, list[str]]:
    if not isinstance(raw, str):
        # A row stored without metadata, such as a held row written outside the store's own path.
        raise ValueError("canonical subject metadata is missing or invalid")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) - {SENSITIVITY} != {"projects", "tags", "classes"}:
        raise ValueError("canonical subject metadata is missing or invalid")
    for values in data.values():
        if not isinstance(values, list) or any(not isinstance(value, str) or value != value.lower()
                                               for value in values):
            raise ValueError("canonical subject metadata is invalid")
        if values != sorted(set(values)):
            raise ValueError("canonical subject metadata is not normalized")
    return data


@dataclass(frozen=True, slots=True)
class CanonicalGrantBasis:
    logical_vault_id: str
    store_id: str
    identity: str
    version: int
    payload_hash: str
    subject: membership.MetadataSubject
    default_audience: str
    manifest_version: int
    manifest_hash: str
    type_name: str
    type_version: int
    declaration_hash: str
    domain: str
    quarantined: bool = False

    @property
    def fingerprint(self) -> str:
        from dataclasses import asdict

        payload = asdict(self)
        # A session binds sensitivity through scope membership. Keep the v1 digest for existing grants.
        del payload["subject"]["sensitivity"]
        if not self.quarantined:
            del payload["quarantined"]  # Existing non-quarantined grants retain their original fingerprints.
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        return hashlib.sha256(
            f"exomem.collection-grant.{self.domain}.v1\0".encode() + _json(payload).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class CanonicalSubject:
    collection_id: str
    row_id: int | str | None
    basis: CanonicalGrantBasis
    #: The projection shows earlier versions, which need the history companion's proof as well.
    history: bool = False


def content_available(path, identity, access_rules, access_blocked, tombstones):
    """Share the current content floor across canonical subjects and generated history."""
    return (not access_blocked
            and not lifecycle.is_tombstoned_in(tombstones, path)
            and not (identity and lifecycle.is_tombstoned_in(tombstones, identity))
            and not access._matches(access_rules["excluded"], access._kb_relative(path)))


def write_withheld(access_rules, path):
    """The write floor: a read-only access rule or an append-only top folder refuses a change at ``path``."""
    relative = access._kb_relative(path)
    return access._matches(access_rules["readonly"], relative) or access.in_append_only_area(relative)


@dataclass(frozen=True, slots=True)
class PathInputs:
    """The inputs of a row's decision that its policy path decides; ``decide`` and the rest read none of it."""
    shown: bool  # The content floor: no access exclusion or tombstone covers the path.
    write_withheld: bool  # The write floor.
    scopes: tuple[str, ...]
    capture: frozenset[str] | None  # The membership a connector capture folder holds a write to, if one covers it.


def path_inputs(operation, subject, path, *, mutation) -> PathInputs:
    """``PathInputs`` for ``subject`` placed at the policy path ``path``.

    Only a write reads the capture membership. Raises one of ``connector_boundary.UNDECIDED`` when it
    cannot be read.
    """
    basis = subject.basis
    if path != basis.subject.path:
        subject = replace(subject, basis=replace(basis, subject=replace(basis.subject, path=path)))
    return PathInputs(
        content_available(path, basis.identity, operation.access, operation.access_blocked, operation.tombstones),
        write_withheld(operation.access, path),
        operation.cache.scopes(subject, operation.policy),
        connector_boundary.capture_membership(operation.root, path, operation.policy) if mutation else None)


def policy_path_changes(operation, cid, path) -> tuple[str, ...]:
    """What moving every row of ``cid`` to the policy path ``path`` would change, by name; empty when nothing.

    A row's decision reads its policy path only through ``path_inputs``, so equal inputs give an equal
    decision for every audience and purpose. Each input that differs is named. A changed membership
    counts even when no standing rule names the scope, because an authorization session admits rows
    by scope.
    """
    if operation.failed or operation.policy.blocked or operation.access_blocked:
        raise collections.CollectionError(
            "COLLECTION_CONVERSION_DISCLOSURE_UNKNOWN",
            "the governance policy cannot be read, so the rows' disclosure cannot be compared")
    changes = set()
    for subject in operation.iter_subjects(cid, include_held=False):
        current = subject.basis.subject.path
        if subject.row_id is None or current == path:
            continue
        try:
            before, after = (path_inputs(operation, subject, current, mutation=True),
                             path_inputs(operation, subject, path, mutation=True))
        except connector_boundary.UNDECIDED as error:
            raise collections.CollectionError(
                "COLLECTION_CONVERSION_DISCLOSURE_UNKNOWN",
                f"the connector capture folders cannot be read, so the rows' disclosure cannot be compared: {error}",
            ) from error
        changes.update(f"scope {scope}" for scope in set(before.scopes) ^ set(after.scopes))
        if before.shown != after.shown:
            changes.add(f"the access exclusion or tombstone that covers {current}")
        if before.write_withheld != after.write_withheld:
            changes.add(f"the read-only access rule that covers {current}")
        if before.capture != after.capture:
            changes.add(f"the connector capture folder that covers {current}")
    return tuple(sorted(changes))


def subject_policy(basis, scope_ids, effective):
    """Apply the registry's default audience before using the shared decision kernel."""
    if basis.default_audience == "owner":
        scopes = {key: replace(scope, default_deny=True) for key, scope in effective.scopes.items()}
        if not scope_ids:
            default = f"collection-type-default:{basis.type_name}:{basis.type_version}"
            scopes[default] = policy.Scope(id=default, source="collection-type", default_deny=True)
            scope_ids = (default,)
        effective = replace(effective, scopes=scopes)
    return scope_ids, effective


@dataclass(frozen=True, slots=True)
class RowFilter:
    """Which rows of one collection a read releases, in a form that one statement tests for each row.

    A row is released when ``released`` holds its id, or when ``named`` does not hold its id and
    ``metadata`` holds its ``governance_json``. ``decisions`` counts the decisions that built it.
    """

    released: frozenset[int]
    named: frozenset[int]
    metadata: frozenset[str]
    decisions: int


@dataclass(frozen=True, slots=True)
class SummaryRelease:
    """A summary collection's release for one operation, decided without holding its row subjects.

    ``row_ids`` holds the released rows of a release that varies by row, and is None for one that
    releases every row or none.
    """

    manifest: CanonicalSubject
    decision: Decision
    row_prefix: str
    rows: int
    released: int
    held: tuple[tuple[CanonicalSubject, Decision], ...]
    snapshot: str
    row_ids: frozenset[int] | None = None

    @property
    def complete(self) -> bool:
        return self.released == self.rows and all(decision.level >= 6 for _subject, decision in self.held)


@dataclass(frozen=True, slots=True)
class _SummaryPolicyRelease:
    """One operation's policy decisions, before a reporting caller counts rows."""

    manifest: CanonicalSubject
    decision: Decision
    row_prefix: str
    held: tuple[tuple[CanonicalSubject, Decision], ...]
    container: str
    uniform_rows_complete: bool | None
    derived_rows: int | None


@dataclass(frozen=True, slots=True)
class _ReleaseSelection:
    """Inspection inputs belonging only to this operation's read snapshot."""

    catalog: tuple[CanonicalSubject, ...]
    released: tuple[CanonicalSubject, ...]
    manifest: CanonicalSubject
    inspection_basis: tuple | None
    grant_decisions: dict[str, Decision]
    snapshot: str
    contributors: tuple[CanonicalSubject, ...]
    notice_decisions: tuple[Decision, ...] | None


_METADATA_SEAL = object()


class _StaleQueryHistoryProjection(collections.CollectionError):
    """Authentic query metadata needs a fresh read; direct callers keep the existing refusal."""


class RowRefusal(collections.CollectionError):
    """A restricted write's collection is refused only by row lineage, for a cause that the writer may name.

    It keeps the content-free refusal for every caller that reads it as one, such as the projection sweep; a write's
    caller gets `outcome()` instead (design D4). The manifest passed its release check first, so the cause names
    nothing that the caller could not already read.
    """

    def __init__(self) -> None:
        super().__init__("COLLECTION_NOT_FOUND", "collection was not found")

    def outcome(self) -> Exception:
        """The error that a write's caller gets in place of this refusal; each cause defines its own."""
        raise NotImplementedError


class RowsUnproven(RowRefusal):
    """Rows whose sensitivity lineage the store has yet to prove: the row tick proves them, so the write retries."""

    def __init__(self, waits_on: str) -> None:
        super().__init__()
        self.waits_on = waits_on

    def outcome(self) -> Exception:
        return connection.busy(
            f"the store is still deciding which rows of this collection inherit a sensitivity class ({self.waits_on}); "
            "send the same write again in a moment"
        )


class RowsUnassessed(RowRefusal):
    """Rows whose proven classes are unknown: no tick changes them, so a retry never helps."""

    CODE = "ROW_SOURCES_UNKNOWN"
    REASON = ("rows in this collection come from sources whose sensitivity the store cannot assess, so their classes "
              "are unknown and a caller with sensitivity limits cannot write here")
    REPAIR = ("ask the owner to run this write, or to fix or retract the unreadable items, or to assess the names "
              "of removed ones, that memory settings lists under sensitivity_lineage")

    def outcome(self) -> Exception:
        return collections.CollectionError(
            self.CODE, f"{self.REASON}; {self.REPAIR}", {"at": "collection", "repair": self.REPAIR, "retryable": False},
        )


class RowsExceedProof(RowRefusal):
    """A write that owes a lineage proof for more rows than one write may prove, so its debt never outlives it."""

    def outcome(self) -> Exception:
        return collections.CollectionError(
            "RESTRICTED_WRITE_TOO_LARGE",
            "this change touches more rows than a caller with sensitivity limits can prove in one write, and a retry "
            "would fail the same way; the owner can run it",
            {"at": "collection", "repair": "ask the owner to run this write", "retryable": False},
        )


@contextmanager
def row_refusal_outcomes() -> Iterator[None]:
    """Give a write's caller the outcome of a refusal that only row lineage causes.

    A write path wraps its own release check in this. `require_collection` keeps the refusal, because the projection
    sweep reads it as one collection's to skip.
    """
    try:
        yield
    except RowRefusal as error:
        raise error.outcome() from None


@dataclass(frozen=True, slots=True)
class _InspectionState:
    manifest: CanonicalSubject
    contributors: tuple[CanonicalSubject, ...]
    # None carries an inventory's unknown counts, never a numeric row claim.
    snapshot: str | None


@dataclass(frozen=True, slots=True)
class _QueryHistoryState:
    collection_id: str
    manifest_path: str
    profile: str
    snapshot: str
    history_hash: str
    owners: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _QuerySourceState:
    collection_id: str
    manifest_path: str
    profile: str
    snapshot: str
    manifest: CanonicalSubject
    sources: tuple[tuple[str, str], ...]
    contributors: tuple[tuple[str, str, str], ...]
    summary_release_basis: tuple | None


@dataclass(frozen=True, slots=True)
class _CanonicalInspectionEvidence:
    """Producer provenance with an opaque handle identity, never a resource."""

    root: Path
    handle: object
    store_identity: tuple[tuple[str, str], ...]
    principal: RequestPrincipal
    purpose: str | None
    selections: tuple[_InspectionState, ...]
    references: tuple[tuple[tuple[str | int, ...], str], ...]
    payload_hash: str
    _seal: object
    inventory: bool = False
    history: _QueryHistoryState | None = None
    query_sources: _QuerySourceState | None = None
    title_lookup: object | None = None

    def __reduce__(self) -> object:
        raise TypeError("canonical inspection evidence is process-local")


@dataclass(frozen=True, slots=True)
class _CanonicalCoverageEvidence:
    """Current contributors and stable receipt owners for one episode coverage result."""

    root: Path
    handle: object
    store_identity: tuple[tuple[str, str], ...]
    principal: RequestPrincipal
    purpose: str | None
    contributors: tuple[tuple[str, str, str, CanonicalSubject], ...]
    references: tuple[tuple[tuple[str | int, ...], str], ...]
    payload_hash: str
    _seal: object

    def __reduce__(self) -> object:
        raise TypeError("canonical coverage evidence is process-local")


class _CanonicalMetadataProjection(dict[str, Any]):
    """JSON-compatible output with private canonical metadata provenance."""

    def __init__(self, value, evidence) -> None:
        super().__init__(value)
        self._canonical_metadata_evidence = evidence

    def __reduce__(self) -> object:
        raise TypeError("canonical metadata projection is process-local")

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        # Ordinary consumers may copy the public data, never its provenance.
        from copy import deepcopy

        return deepcopy(dict(self), memo)


def _metadata_evidence(value: Any) -> _CanonicalInspectionEvidence | _CanonicalCoverageEvidence | None:
    if type(value) is not _CanonicalMetadataProjection:
        return None
    evidence = getattr(value, "_canonical_metadata_evidence", None)
    if (type(evidence) not in (_CanonicalInspectionEvidence, _CanonicalCoverageEvidence)
            or evidence._seal is not _METADATA_SEAL):
        OperationAuthorization.refuse()
    return evidence


def _inspection_evidence(value: Any) -> _CanonicalInspectionEvidence | None:
    evidence = _metadata_evidence(value)
    return evidence if type(evidence) is _CanonicalInspectionEvidence else None


def records_query_release_proof(value: Any) -> _CanonicalInspectionEvidence | None:
    """Keep the authenticated contributors when public rendering drops its proof."""
    evidence = _inspection_evidence(value)
    return evidence if evidence is not None and evidence.query_sources is not None else None


def recheck_records_query_release(
    root: Path, handle, evidence: _CanonicalInspectionEvidence,
) -> str:
    """Set the source cutoff and prove the complete page in one read transaction."""
    try:
        with (state_paths.outside_resolution_scope(), state_paths.resolution_scope(),
              policy.bounded_empty_release_policy(root) as qualified, connection.store_reader(handle.path) as reader):
            if not qualified:
                OperationAuthorization.refuse(_StaleQueryHistoryProjection)
            access_state = access.bounded_policy_state(root)
            if access_state is None or access_state[1]["excluded"]:
                OperationAuthorization.refuse(_StaleQueryHistoryProjection)
            reader.execute("BEGIN")
            with (access.bind_bounded_policy(root, access_state),
                  closing(OperationAuthorization(root, reader, mutation=False, tombstones=frozenset(),
                                                 access_state=access_state)) as operation):
                operation._validate_evidence_binding(handle, evidence)
                state = evidence.query_sources
                if (state is None or state.summary_release_basis is None
                        or not connection.records_snapshot_eligible(reader, state.collection_id)
                        or not operation.permits_records_snapshot()
                        or operation._release_dependency() != state.summary_release_basis
                        or operation.uniform_summary_snapshot(state.collection_id) is None):
                    operation.refuse(_StaleQueryHistoryProjection)
                operation._require_query_sources(state, owner_only=True)
            return access_state[0]
    except _StaleQueryHistoryProjection:
        raise
    except (collections.CollectionError, connector_boundary.BoundaryUnavailable):
        OperationAuthorization.refuse(_StaleQueryHistoryProjection)
    except sqlite3.Error as error:
        connection.refuse_locked_release(error)
        raise


def _inspection_reference(value, location):
    try:
        for key in location:
            value = value[key]
        return value
    except (KeyError, IndexError, TypeError):
        return None


def _seal_inspection_projection(value, evidence):
    return _seal_metadata_projection(value, evidence)


def _coverage_receipts(value):
    """Validate the fixed receipt fields and readback tokens emitted by episode_workflow.coverage."""
    if (not isinstance(value, Mapping) or value.get("action") != "coverage"
            or type(value.get("receipts")) is not list
            or value.get("coverage_current") not in ("verified", "changed")):
        OperationAuthorization.refuse()
    identities = set()
    for receipt in value["receipts"]:
        if (type(receipt) is not dict or receipt.keys() != {
                "candidate_key", "leaf_id", "operation_id", "receipt_digest", "path", "readback"}
                or any(type(receipt[name]) is not str or not receipt[name]
                       for name in ("candidate_key", "leaf_id", "operation_id", "receipt_digest"))
                # nosemgrep: ep-word-membership -- episode_workflow.coverage fixes these wire readback tokens.
                or receipt["readback"] not in ("verified", "changed", "unavailable")
                or (receipt["path"] is None) != (receipt["readback"] == "unavailable")
                or receipt["path"] is not None and type(receipt["path"]) is not str):
            OperationAuthorization.refuse()
        identity = receipt["leaf_id"], receipt["operation_id"]
        if identity in identities:
            OperationAuthorization.refuse()
        identities.add(identity)
    return value["receipts"]


def _coverage_references(value, contributors):
    owners = {(leaf, operation, path) for leaf, operation, path, _subject in contributors}
    return tuple((("receipts", index, "path"), receipt["path"])
                 for index, receipt in enumerate(_coverage_receipts(value))
                 if (receipt["leaf_id"], receipt["operation_id"], receipt["path"]) in owners)


def _history_references(value, state):
    from .. import record_governance

    history = value.get("agent_history")
    if history is None or not record_governance._valid_agent_history(history, semantic_profile=state.profile):
        OperationAuthorization.refuse()
    identities = [event["transition_id"] for event in history["events"]]
    if len(set(identities)) != len(identities):
        OperationAuthorization.refuse()
    return tuple((("agent_history", "events", index, "canonical_path"), event["canonical_path"])
                 for index, event in enumerate(history["events"])
                 if (event["transition_id"], event["canonical_path"]) in state.owners)


def _query_source_references(value, state, *, initial=False):
    versions = value["source_versions"]
    paths = [entry["path"] for entry in versions]
    # Duplicate paths cannot identify one producer-owned metadata slot.
    if len(set(paths)) != len(paths):
        OperationAuthorization.refuse()
    if initial and tuple((entry["path"], entry["hash"]) for entry in versions) != state.sources:
        OperationAuthorization.refuse()
    owners = {path for path, _version in state.sources}
    return tuple((("source_versions", index, "path"), path)
                 for index, path in enumerate(paths) if path in owners)


def _seal_metadata_projection(value, evidence):
    """Only the producer and trusted terminal transformations call this."""
    if type(evidence) is _CanonicalCoverageEvidence:
        # File receipt removal can shift indexes; only the original sealed owners receive new slots.
        references = _coverage_references(value, evidence.contributors)
    elif evidence.query_sources is not None or evidence.history is not None:
        # Independent source and history owners survive trusted filtering that shifts indexes.
        references = (() if evidence.query_sources is None else _query_source_references(
            value, evidence.query_sources, initial=not evidence.payload_hash))
        if evidence.history is not None:
            references += _history_references(value, evidence.history)
    elif evidence.inventory:
        # Filtering file entries can shift canonical rows; identity, not position, owns each slot.
        owners = {(state.manifest.collection_id, state.manifest.basis.subject.path)
                  for state in evidence.selections}
        references = tuple((("collections", index, "manifest_path"), row["manifest_path"])
                           for index, row in enumerate(value["collections"])
                           if (row.get("collection_id"), row.get("manifest_path")) in owners)
    else:
        references = tuple((location, path) for location, path in evidence.references
                           if _inspection_reference(value, location) == path)
    evidence = replace(evidence, references=references,
                       payload_hash=hashlib.sha256(_json(value).encode()).hexdigest())
    return _CanonicalMetadataProjection(value, evidence)


def with_unproven_changed(value, change):
    """A sealed answer after `change(value, proven)`, a pass that may replace text and never moves a part.

    `proven` holds the places that the seal vouches for, which the pass must leave alone. The seal is checked before the
    change, so an answer that anything else altered is refused here as it is at its release.
    """
    evidence = _metadata_evidence(value)
    if evidence is None:
        return change(value, frozenset())
    if evidence.payload_hash != hashlib.sha256(_json(value).encode()).hexdigest():
        OperationAuthorization.refuse()
    changed = change(value, frozenset(location for location, _path in evidence.references))
    return value if changed is value else _seal_metadata_projection(changed, evidence)


def subjects(conn: sqlite3.Connection, cid: str, logical_vault_id: str, *, identity=None,
             view_path=None, include_sensitivity=False) -> tuple[CanonicalSubject, ...]:
    return tuple(iter_subjects(conn, cid, logical_vault_id, identity=identity, view_path=view_path,
                               include_sensitivity=include_sensitivity))


#: The ``items`` columns that a row's subject is built from (`_row_subject`), in its order, before its classes.
_ROW_COLUMNS = "row_id,item_key,row_version,payload_hash,view_path,governance_json"


def _row_columns(conn: sqlite3.Connection, *, include_sensitivity: bool, history: bool = False) -> str:
    """Keep the subject shape while only a class policy reads effective sensitivity."""
    if not include_sensitivity:
        return f"{_ROW_COLUMNS},NULL"
    from ..vault_store import sensitivity_lineage

    if not sensitivity_lineage.owner_tables_present(conn):
        return f"{_ROW_COLUMNS},NULL"
    return f"{_ROW_COLUMNS},{sensitivity_lineage.row_classes_sql('row_id', 'row_version', history=history)}"

#: The held subject includes the quarantine of corrections to a summary view.
_HELD_SUBJECT_COLUMNS = (
    "held_id,view_path,governance_json,governance_hash,quarantined OR "
    "(kind='view-correction' AND EXISTS (SELECT 1 FROM projection_state p "
    "WHERE p.collection_id=h.collection_id AND p.kind='summary' AND p.path="
    "json_extract(CASE WHEN json_valid(h.diagnostics_json) THEN h.diagnostics_json END,'$[0].path')))"
)


def _row_subject(cid: str, contract, row, *, history: bool = False) -> CanonicalSubject:
    """The subject of one row, from its collection's `subject_factory` ``contract`` and its `_ROW_COLUMNS`."""
    from ..vault_store import sensitivity_lineage

    manifest_meta, declared, make = contract[4:7]
    row_id, key, row_version, payload, view_path, raw_metadata, classes = row
    # Check the stored evidence before applying today's reading of the manifest.
    if _metadata(raw_metadata)["projects"] != manifest_meta["projects"]:
        raise ValueError("canonical row project differs from its manifest")
    return make(row_prefix(declared.item_type, cid) + key, row_id, _row_policy_path(contract, view_path),
                declared.item_type, raw_metadata, row_version, payload, "row",
                classes=None if classes is None else sensitivity_lineage.decoded(classes), history=history)


def _row_policy_path(contract, view_path: str) -> str:
    """The path that places a row in policy: its manifest's for a summary, its log's, or its own view's."""
    shared = shared_row_path(contract)
    return view_path if shared is None else shared


def shared_row_path(contract) -> str | None:
    """The one page that shows, and places in policy, every row of a summary or a log: its manifest's for a summary,
    its log's for a log. None for an items-mode collection, whose rows each have a view of their own.

    `contract` starts with the collection's manifest path, source path, layout and view mode."""
    path, source_path, _layout, view_mode = contract[:4]
    if _items_folder(contract) is not None:
        return None
    return path if view_mode == "summary" else source_path


def _items_folder(contract) -> str | None:
    """The folder that holds an items-mode collection's view files, one a row, ending with ``/``;
    None for a summary or a log, whose rows share one policy path."""
    _path, source_path, layout, view_mode = contract[:4]
    return None if view_mode == "summary" or layout == "markdown-log" else source_path.rstrip("/") + "/"


def _row_rest(ref: str, prefix: str) -> str | None:
    """The rest of ``ref`` below an emitted row ``prefix``, when ``ref`` spells that prefix in either scheme.

    Only the scheme matches in any case: the item type and collection id keep their exact bytes, so a
    grant for one collection never matches another whose id differs only in case."""
    namespace, rest = context_refs.parse_ref(prefix), context_refs.parse_ref(ref)
    if namespace is None or rest is None or not rest.startswith(namespace):
        return None
    return rest[len(namespace):]


def row_prefix(item_type: str, cid: str) -> str:
    """The grant identity of a row of collection ``cid`` without its item key, in the stored spelling.

    A grant's basis, its fingerprint and every session grant and escalation token keep this text, so it
    never follows the emitted scheme: a grant reviewed under one scheme redeems under the other.
    """
    return f"{context_refs.STORED_SCHEME}://{item_type}/{cid}/"


def row_ref_lists(policy) -> dict[str, tuple[int, ...]]:
    """Index each stored reference by the scope lists that name it."""
    lists = (refs for scope in policy.scopes.values() for refs in (scope.refs, scope.exclude_refs))
    memberships: dict[str, list[int]] = {}
    for index, refs in enumerate(lists):
        for ref in refs:
            memberships.setdefault(context_refs.stored(ref), []).append(index)
    return {ref: tuple(indices) for ref, indices in memberships.items()}


def row_mentions(ref, lists, tombstones):
    """The lists and tombstone that name this row, or None when no identity test distinguishes it."""
    named = lists.get(ref)  # row_prefix already uses the stored scheme
    buried = bool(tombstones) and lifecycle.is_tombstoned_in(tombstones, ref)
    return (named, buried) if named or buried else None


def held_identity(cid: str, held_id: str) -> str:
    """The grant identity of held candidate ``held_id`` of collection ``cid``, in the stored spelling."""
    return f"{context_refs.STORED_SCHEME}://collection-held/{cid}/{held_id}"


def _below(folder: str, path: str | None) -> bool:
    """Whether ``path`` is a Markdown file below ``folder``, as `membership.path_selector_below` and its peers read it.

    A name that ends with ``.md`` keeps the folder as its prefix under every path normalization.
    `_BELOW_SQL` is the same test, for a statement.
    """
    return path is not None and path.startswith(folder) and path.endswith(".md")


#: `_below` over a row's ``view_path``, given the folder's length and then the folder.
_BELOW_SQL = "coalesce(substr(view_path,1,?)=? AND substr(view_path,-3)='.md',0)"


_SUBJECT_COLUMNS = (
    "c.manifest_path,c.source_path,c.layout,c.manifest_version,m.manifest_hash,m.governance_json,"
    "c.type_name,c.type_version,t.declaration_hash,t.declaration_json,ct.builtin,c.view_mode"
)
_SUBJECT_TABLES = (
    "FROM collections c JOIN collection_manifests m "
    "ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version "
    "JOIN collection_type_versions t ON t.name=c.type_name AND t.version=c.type_version "
    "JOIN collection_types ct ON ct.name=c.type_name"
)
_SUBJECT_TEXT = "CASE WHEN length(CAST(m.manifest_text AS BLOB)) <= ? THEN m.manifest_text END"


def subject_factory(conn: sqlite3.Connection, cid: str, logical_vault_id: str):
    """Load one canonical contract for streamed or selected subject construction."""
    row, store_id, projects = _subject_inputs(conn, cid)
    return _subject_contract(cid, logical_vault_id, store_id, row, projects)


def _subject_inputs(conn: sqlite3.Connection, cid: str):
    entry = conn.execute(
        f"SELECT {_SUBJECT_TEXT},(SELECT value FROM store_meta WHERE key='store_id'),"
        f"{_SUBJECT_COLUMNS} "
        f"{_SUBJECT_TABLES} WHERE c.collection_id=?", (collections._MAX_MANIFEST_BYTES, cid),
    ).fetchone()
    if entry is None or not entry[1]:
        raise ValueError("canonical subject is unavailable")
    text, store_id, *row = entry
    return row, store_id, _effective_manifest_projects(text, row[4])


#: The effective project keys of a manifest by its content hash, for the whole process. The text behind a hash never
#: changes, so an entry cannot go stale; a read snapshot, a write and a history read all meet the same entry. The
#: bound keeps a vault with many collections from growing it without limit.
_MANIFEST_PROJECTS: OrderedDict[str, tuple[str, ...]] = OrderedDict()
_MANIFEST_PROJECTS_LIMIT = 256
_MANIFEST_PROJECTS_LOCK = threading.Lock()


def _effective_manifest_projects(text: str, digest: str) -> tuple[str, ...]:
    """The project keys of the manifest text, which must be the bytes behind ``digest``.

    The text is checked against the stored digest on every call, so a memoised entry is only used for bytes
    that hash to its key.
    """
    if not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != digest:
        raise ValueError("canonical manifest bytes are unavailable")
    with _MANIFEST_PROJECTS_LOCK:
        known = _MANIFEST_PROJECTS.get(digest)
        if known is not None:
            _MANIFEST_PROJECTS.move_to_end(digest)
            return known
    projects = _parse_manifest_projects(text)
    with _MANIFEST_PROJECTS_LOCK:
        _MANIFEST_PROJECTS[digest] = projects
        _MANIFEST_PROJECTS.move_to_end(digest)
        while len(_MANIFEST_PROJECTS) > _MANIFEST_PROJECTS_LIMIT:
            _MANIFEST_PROJECTS.popitem(last=False)
    return projects


def _parse_manifest_projects(text: str) -> tuple[str, ...]:
    frontmatter, _, marker = vault.parse_frontmatter(text, strict=True)
    if marker is None:
        raise ValueError("canonical manifest metadata is unavailable")
    return _project_keys(frontmatter)


def _subject_contract(cid, logical_vault_id, store_id, row, projects):
    (path, source_path, layout, version, content_hash, metadata, name, type_version, declaration_hash,
     declaration, builtin, view_mode) = row
    declared = types.parse_declaration(json.loads(declaration), builtin=bool(builtin))
    if (declared.name, declared.version) != (name, type_version):
        raise ValueError("canonical type identity differs")
    manifest_meta = _metadata(metadata)
    # Summary rows have no view file; ordinary declared row policy still governs them.
    audience = declared.default_audience

    def make(ref, row_id, policy_path, item_type, raw_metadata, row_version, payload, domain, quarantined=False,
             classes=None, *, history=False):
        meta = _metadata(raw_metadata)
        if domain in ("manifest", "held"):
            # A manifest cites nothing, so its own floor is all it holds. A held candidate is no lineage item: its
            # own classes bound it, and `held_targets` meets it with the lineage of the row it would change. A row's
            # classes come from stored lineage (`classes`); None leaves them unproven, which a class policy withholds.
            classes = tuple(meta.get(SENSITIVITY, ()))
        subject = membership.MetadataSubject(
            policy_path, (ref,), projects, tuple(meta["tags"]),
            (item_type.lower(),), tuple(meta["classes"]), sensitivity=classes,
        )
        basis = CanonicalGrantBasis(logical_vault_id, store_id, ref, row_version, payload,
                                    subject, audience, version, content_hash,
                                    name, type_version, declaration_hash, domain, bool(quarantined))
        return CanonicalSubject(cid, row_id, basis, history=history)

    return path, source_path, layout, view_mode, manifest_meta, declared, make, metadata, version, content_hash


def manifest_catalogue(operation, collection_ids, *, store_id, check, text_limit=None):
    """Read the manifest subjects and exact declaration bytes in one bounded catalogue batch."""
    rows = operation.conn.execute(
        f"SELECT c.collection_id,{_SUBJECT_TEXT},c.item_key_scheme,{_SUBJECT_COLUMNS} "
        f"{_SUBJECT_TABLES} "
        "WHERE c.collection_id IN (SELECT value FROM json_each(?)) ORDER BY c.collection_id",
        (collections._MAX_MANIFEST_BYTES, _json(collection_ids)),
    )
    remaining = set(collection_ids)
    logical_vault_id = operation.logical_vault_id
    for cid, text, key_scheme, *row in rows:
        check()
        remaining.remove(cid)
        try:
            contract = operation.subject_contract(
                cid, logical_vault_id, loaded=(row, store_id, text),
            )
        except ValueError:
            operation.refuse()
        path, _, _, _, _, _, make, metadata, version, content_hash = contract
        subject = make(path, None, path, "collection", metadata, version, content_hash, "manifest")
        release_text = text if text_limit is None or len(text.encode()) <= text_limit else None
        yield subject, contract, release_text, key_scheme
    if remaining:
        operation.refuse()


def _subject_batches(cursor, batch_size, record_visits):
    if record_visits is None:
        yield from iter(partial(cursor.fetchmany, batch_size), [])
        return
    from .. import request_budget

    deadline, limit = record_visits
    while True:
        request_budget.checkpoint()
        count = min(batch_size, deadline.remaining_record_visits(limit) + 1)
        if not (batch := cursor.fetchmany(count)):
            return
        deadline.charge_record_visits(len(batch), limit)
        yield batch


def iter_subjects(conn: sqlite3.Connection, cid: str, logical_vault_id: str, *, identity=None,
                  view_path=None, row_key=None, row_ids=None, item_keys=None, held_ids=None, include_held=True,
                  batch_size=128, query_order=False, retained=False, record_visits=None,
                  include_sensitivity=False, contract=None) -> Iterator[CanonicalSubject]:
    """Stream canonical metadata; a row key, a set of row ids or a set of item keys selects no manifest or held candidate.

    ``row_ids`` and ``item_keys`` select the rows of a set from one statement, so a reader that decides
    many known rows reads their subjects once instead of once a row.
    ``held_ids`` selects only the named held candidates.
    ``retained`` also yields a retracted row, which only a reader that judges that row's history or holds
    may ask for; every other caller sees the current rows of the ``items`` view. A class policy asks for
    ``include_sensitivity``, which includes past classes for reads of retained rows.
    """
    if type(batch_size) is not int or not 1 <= batch_size <= 128:
        raise ValueError("canonical subject batches must contain 1 to 128 rows")
    if sum(selector is not None for selector in (identity, view_path, row_key, row_ids, item_keys, held_ids)) > 1:
        raise ValueError("canonical subject lookup must have one selector")

    if contract is None:
        contract = subject_factory(conn, cid, logical_vault_id)
    (path, source_path, layout, view_mode, manifest_meta, declared, make,
     metadata, version, content_hash) = contract
    if identity in (None, path) and row_key is None and row_ids is None and item_keys is None and held_ids is None:
        yield make(path, None, path, "collection", metadata, version, content_hash, "manifest")
    item_key = (identity.rsplit("/", 1)[-1] if identity and _row_rest(
        identity, row_prefix(declared.item_type, cid)) is not None else None)
    held_key = (identity.rsplit("/", 1)[-1] if identity and _row_rest(
        identity, held_identity(cid, "")) is not None else None)
    item_filter, held_filter, item_args, held_args = "", "", (), ()
    if identity:
        item_filter, held_filter = " AND item_key=?", " AND held_id=?"
        item_args, held_args = (item_key,), (held_key,)
    elif view_path is not None:
        item_filter = held_filter = " AND view_path=?"
        item_args = held_args = (view_path,)
    elif row_key is not None:
        item_filter, item_args = " AND item_key=?", (row_key,)
    elif row_ids is not None:
        item_filter, item_args = " AND row_id IN (SELECT value FROM json_each(?))", (json.dumps(list(row_ids)),)
    elif item_keys is not None:
        item_filter, item_args = " AND item_key IN (SELECT value FROM json_each(?))", (json.dumps(list(item_keys)),)
    if held_ids is not None:
        held_filter, held_args = " AND held_id IN (SELECT value FROM json_each(?))", (json.dumps(held_ids),)
    else:
        # Admission needs no result ordering; item keys follow the existing index
        # without a sorter whose spill files escape the private TEMP-table quota.
        item_order = "item_key" if query_order else "row_id"
        columns = _row_columns(conn, include_sensitivity=include_sensitivity, history=retained)
        with closing(conn.execute(
            f"SELECT {columns} " + ("FROM item_rows" if retained else "FROM items")
            + " WHERE collection_id=?" + item_filter + " ORDER BY " + item_order,
            (cid, *item_args),
        )) as cursor:
            for batch in _subject_batches(cursor, batch_size, record_visits):
                for row in batch:
                    yield _row_subject(cid, contract, row, history=retained)
    if not include_held or row_key is not None or row_ids is not None or item_keys is not None:
        return
    # Legacy summary corrections have no persisted floor; canonical source ownership supplies the same held basis.
    with closing(conn.execute(
        f"SELECT {_HELD_SUBJECT_COLUMNS} FROM held_candidates h "
        "WHERE collection_id=?" + held_filter + " ORDER BY held_id",
        (cid, *held_args),
    )) as cursor:
        for batch in _subject_batches(cursor, batch_size, record_visits):
            for held_id, path, raw_metadata, payload, quarantined in batch:
                yield make(held_identity(cid, held_id), held_id, path,
                           "held-record", raw_metadata, 1, payload, "held", quarantined)


def held_release_current(original, fresh, collection_ids, held_ids) -> bool:
    """Compare held decisions and inspection metadata through the collection and held-id indexes."""
    from .. import request_budget
    from ..query_engine.runtime import PROFILES

    remaining = PROFILES["records"]["max_row_visits"]
    for column, ids in (("collection_id", sorted(collection_ids)), ("held_id", sorted(held_ids))):
        if not ids:
            continue
        # candidate_json decides which retained rows bound the hold, even when its governance hash is unchanged.
        statement = (  # noqa: S608 - fixed columns and bound keys
            f"SELECT {_HELD_SUBJECT_COLUMNS},collection_id,candidate_json,diagnostics_json,kind,code,updated_at,"
            "dependency_json FROM held_candidates h "
            f"WHERE {column} IN (SELECT value FROM json_each(?)) ORDER BY {column},held_id LIMIT ?"
        )
        args = (_json(ids), remaining + 1)
        request_budget.checkpoint()
        with closing(original.execute(statement, args)) as before, closing(fresh.execute(statement, args)) as after:
            for index, (old, new) in enumerate(zip_longest(before, after)):
                if index % 128 == 0:
                    request_budget.checkpoint()
                if old != new or remaining == 0:
                    return False
                remaining -= 1
    return True


def _queued_held_subjects(conn, cid, logical_vault_id, record_visits, *, contract):
    from .. import request_budget

    deadline, limit = record_visits
    # `held_candidates_by_collection` leads with the collection: the census reads only this collection's held rows,
    # one more than the allowance leaves so that an overrun is charged and refused.
    ids = [held_id for (held_id,) in conn.execute(
        "SELECT held_id FROM held_candidates WHERE collection_id=? ORDER BY held_id LIMIT ?",
        (cid, deadline.remaining_record_visits(limit) + 1),
    )]
    deadline.charge_record_visits(len(ids), limit)  # the census rows
    deadline.charge_record_visits(len(ids), limit)  # and the subjects read from them
    for offset in range(0, len(ids), 128):
        request_budget.checkpoint()
        yield from iter_subjects(
            conn, cid, logical_vault_id, held_ids=ids[offset:offset + 128], contract=contract,
        )


def _queued_record_visits():
    from ..query_engine import runtime

    if (deadline := runtime.records_deadline()) is not None:
        return deadline, runtime.PROFILES["records"]["max_row_visits"]
    return None


def held_item_key(candidate_json: str) -> str | None:
    """The item key a held candidate names, or None for a new item; ValueError when it is unreadable.

    A refused write and a view correction both record the item they would change here.
    """
    if not isinstance(candidate_json, str):
        raise ValueError("held candidate is unreadable")
    candidate = json.loads(candidate_json)
    key = candidate.get("item_key") if isinstance(candidate, dict) else ()
    if key is not None and not isinstance(key, str):
        raise ValueError("held candidate is unreadable")
    return key


def held_shows_every_row(candidate_json: str) -> bool:
    """Whether a held candidate is a whole log view, which shows every row of its collection."""
    candidate = json.loads(candidate_json) if isinstance(candidate_json, str) else None
    return isinstance(candidate, dict) and candidate.get("view") == "log"


def _held_target_input(candidate_json: str) -> tuple[str | None, bool] | None:
    try:
        return held_item_key(candidate_json), held_shows_every_row(candidate_json)
    except ValueError:
        return None


def _queued_retained_targets(
    conn, cid, keys, whole_log, record_visits, *, include_sensitivity, contract,
):
    """Load retained target rows once and keep a malformed row local to its key."""
    if not keys and not whole_log:
        return {}, ()
    batch_size = 128
    ordered = sorted(keys) if not whole_log else ()
    batches = ((),) if whole_log else (ordered[offset:offset + batch_size]
                                      for offset in range(0, len(ordered), batch_size))
    by_key = {}
    whole = []
    complete = True
    columns = _row_columns(conn, include_sensitivity=include_sensitivity, history=True)
    for batch in batches:
        condition = " AND item_key IN (" + ",".join("?" for _ in batch) + ")" if batch else ""
        with closing(conn.execute(
            f"SELECT {columns} FROM item_rows WHERE collection_id=?" + condition,
            (cid, *batch),
        )) as cursor:
            for rows in _subject_batches(cursor, batch_size, record_visits):
                for row in rows:
                    key = row[1]
                    try:
                        subject = _row_subject(cid, contract, row, history=True)
                    except ValueError:
                        subject = None
                        complete = False
                    if key in keys:
                        by_key[key] = (subject,) if subject is not None else None
                    if whole_log and subject is not None:
                        whole.append(subject)
    return by_key, tuple(whole) if complete else None


def held_targets(conn: sqlite3.Connection, hold: CanonicalSubject, *, include_sensitivity,
                 contract) -> tuple[CanonicalSubject, ...]:
    """The items a hold would change or show: its one item, every row for a whole log view,
    or none when it proposes a new item.

    A retracted row stays a target: the held values were written against it, so its release still bounds them.
    """
    record_visits = _queued_record_visits()
    if record_visits is not None:
        deadline, limit = record_visits
        deadline.charge_record_visits(1, limit)
    row = conn.execute("SELECT candidate_json FROM held_candidates WHERE collection_id=? AND held_id=?",
                       (hold.collection_id, hold.row_id)).fetchone()
    key = None if row is None else held_item_key(row[0])
    if key is not None:
        targets = iter_subjects(
            conn, hold.collection_id, hold.basis.logical_vault_id, row_key=key, retained=True,
            record_visits=record_visits, include_sensitivity=include_sensitivity, contract=contract,
        )
        return tuple(islice(targets, 1))
    if row is not None and held_shows_every_row(row[0]):
        return tuple(subject for subject in iter_subjects(conn, hold.collection_id, hold.basis.logical_vault_id,
                                                          include_held=False, retained=True,
                                                          record_visits=record_visits,
                                                          include_sensitivity=include_sensitivity,
                                                          contract=contract)
                     if subject.basis.domain == "row")
    return ()


def _bound(subject: CanonicalSubject, logical_vault_id: str) -> CanonicalSubject:
    if subject.basis.logical_vault_id == logical_vault_id:
        return subject
    return replace(subject, basis=replace(subject.basis, logical_vault_id=logical_vault_id))


#: Row subjects the writer's release cache keeps across collections before shedding them.
_MAX_CACHED_SUBJECTS = 65536
#: The tenure-wide map lives as long as the service, unlike a request's release cache, so it keeps far
#: fewer entries: enough for every manifest and skill a request classifies. The bound counts entries,
#: not bytes: each key holds its request's inputs, whose ownership binding grows with the collections.
_MAX_SHARED_DECISIONS = 8192
#: Collections whose history proof the readers of one writer tenure share: as many as one handle keeps.
_MAX_SHARED_EVENT_PROOFS = 128
#: Collection states kept at once: as many as one discovery sweep can reach. A smaller cap evicts
#: each state before a scan in path order returns to it, so every pass reloaded every collection.
_MAX_CACHED_STATES = collections._MAX_DISCOVERY_CANDIDATES


@dataclass(slots=True)
class _CollectionState:
    epoch: tuple
    subjects: dict[str, CanonicalSubject]
    summaries: OrderedDict
    occupied_path_keys: Counter[str]
    #: False once eviction shed the row subjects; the manifest subject, the
    #: per-dependency release summaries and the item path keys stay current.
    complete: bool = True


#: What a drop of every kept projection decision names in place of the written collections.
_EVERY = object()


def _store_stamp(conn, *, include_sensitivity):
    """Which store a snapshot reads and at which recorded commit, comparable across connections.

    ``PRAGMA data_version`` is not: it counts another connection's commits as each connection saw them.
    """
    from . import core_witness
    from .schema import META_INSTANCE_ID, META_LINEAGE, META_SCHEMA_VERSION, META_STORE_ID

    # A commit of the save core can move view rows and leave the transaction head as it was. The number of its
    # last commit that was not collection-free moves then, and only then.
    pattern = "key IN (?, ?, ?, ?, ?)"
    keys = (META_STORE_ID, META_INSTANCE_ID, META_LINEAGE, META_SCHEMA_VERSION, core_witness.MIXED)
    if include_sensitivity:
        from ..vault_store import rederive, sensitivity_lineage

        # Classes can spread to items that the transaction head leaves unchanged.
        # A class scope can go live during a page batch and make history depend on its pending lineage.
        rows_stamps = sensitivity_lineage.ROWS_STAMP
        pattern += " OR key IN (?, ?) OR (key > ? AND key < ?)"
        keys += (rederive.BATCH_REVISION, sensitivity_lineage.PAGES_STAMP,
                 rows_stamps, rows_stamps[:-1] + chr(ord(rows_stamps[-1]) + 1))
    meta = conn.execute(
        f"SELECT key, value FROM store_meta WHERE {pattern} ORDER BY key", keys,
    ).fetchall()
    # The header's schema cookie moves with any DDL, an unrecorded one included, which the recorded version misses.
    cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
    head = conn.execute("SELECT txn_id, store_head_hash FROM txns ORDER BY txn_id DESC LIMIT 1").fetchone()
    return (tuple(meta), cookie), (0, None) if head is None else tuple(head)


class KeptProjections:
    """Projection decisions that every reader of one writer tenure may serve again (design decision 16).

    A read beside the store thread decides through a handle and release cache of its own (`SnapshotHandle`),
    so what it keeps there ends with the request. This map keeps those decisions for the next request, on
    any reader. A decision's key holds every input it reads outside the store (`_kept_projection_key`).
    For the store, the store thread's release cache drops entries by the rule that drops its own
    (`ReleaseCache.finish`, `check`), and a reader serves one only at the store state that it was decided at
    (`KeptView`). The map holds no connection, so any thread may use it under its lock.
    """

    def __init__(self, path):
        self.path = path
        self.identity = connection._file_identity(path)
        self._lock = threading.Lock()
        #: key -> (decision, owning collection or None, the clock of the view it was decided under, store stamp)
        self._entries = OrderedDict()
        self._clock = 0
        #: The clock of the last drop of every entry, of each owner's entries and of the unowned ones.
        self._every = self._unowned = 0
        self._owners = {}
        #: Commits between `ReleaseCache.committing` and `finish`, whose rows a new snapshot may already read.
        self._writing = 0
        #: collection -> (its prefix proof, the store prefix it was made in), and the newest such store prefix. A
        #: store prefix is (commit_seq, head hash, schema version). Triggers keep each event and version immutable,
        #: and removing one moves the schema version, so a proof outlives the commits that drop the decisions above.
        self._events, self._events_store, self._events_dropped = OrderedDict(), None, 0
        self.closed = False

    def clock(self, conn):
        """The clock for a reader whose snapshot has not begun, or None where it may share nothing."""
        if conn.in_transaction:
            return None  # A snapshot that began before this read may predate the clock.
        try:
            identity = connection._file_identity(self.path)
        except OSError:
            return None
        with self._lock:
            # A replaced or restored store file reads other rows under the same path.
            if self.closed or self._writing or identity != self.identity:
                return None
            return self._clock

    def writing(self):
        with self._lock:
            self._writing += 1

    def written(self, dropped):
        with self._lock:
            self._writing -= 1
            if dropped is not None:
                self._drop(dropped)

    def drop(self, dropped):
        """Drop every entry (`_EVERY`), or the entries of the collections ``dropped`` names and the unowned ones."""
        with self._lock:
            self._drop(dropped)

    def _drop(self, dropped):
        self._clock += 1
        if dropped is _EVERY:
            self._every = self._clock
            self._owners.clear()
            self._entries.clear()
            return
        for cid in dropped:
            self._owners[cid] = self._clock
        # A written collection may start to own an unowned path (`ReleaseCache._drop_views`).
        self._unowned = self._clock

    def events(self, cid, clock):
        """The kept prefix proof of ``cid`` with its store prefix, and the newest store prefix; each may be None."""
        with self._lock:
            if self.closed or self._events_dropped > clock:
                return None, None
            if (kept := self._events.get(cid)) is not None:
                self._events.move_to_end(cid)
            return kept, self._events_store

    def proved(self, cid):
        """Whether a reader can take a proof of ``cid``'s history from here."""
        with self._lock:
            return cid in self._events

    def keep_events(self, cid, proof, store, clock=None):
        """Keep a whole pass over committed events; the store thread, which alone drops them, names no clock."""
        with self._lock:
            if self.closed or (clock is not None and self._events_dropped > clock):
                return
            if (kept := self._events.get(cid)) is None or kept[1][0] <= store[0]:
                ReleaseCache._remember(self._events, cid, (proof, store), _MAX_SHARED_EVENT_PROOFS)
            if self._events_store is None or self._events_store[0] < store[0]:
                self._events_store = store

    def drop_events(self):
        """Drop every kept proof: the store moved in a way that the store thread's own proofs do not survive."""
        with self._lock:
            self._clock += 1
            self._events_dropped = self._clock
            self._events.clear()
            self._events_store = None

    def _dropped_at(self, owner):
        return max(self._every, self._unowned if owner is None else self._owners.get(owner, 0))

    def get(self, key, clock):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or self.closed or self._writing:
                return None
            dropped = self._dropped_at(entry[1])
            if dropped > entry[2]:
                del self._entries[key]
                return None
            # A reader whose view predates a drop of this entry's collection may read either side of that commit.
            if dropped > clock:
                return None
            self._entries.move_to_end(key)
            return entry

    def keep(self, key, decision, owner, clock, stamp):
        with self._lock:
            # A drop since the deciding reader's view, or a commit in flight, may have moved what it read.
            if self.closed or self._writing or self._dropped_at(owner) > clock:
                return
            ReleaseCache._remember(self._entries, key, (decision, owner, clock, stamp), _MAX_SHARED_DECISIONS)

    def close(self):
        with self._lock:
            self.closed = True
            self._entries.clear()
            self._events.clear()


class KeptView:
    """One reader release cache's use of its tenure's kept decisions, at the clock read before its snapshot began."""

    def __init__(self, kept, conn, clock):
        self.kept, self.conn, self.clock = kept, conn, clock
        self.reset()

    def reset(self):
        """Forget what was read of the store: the release cache saw this connection move (`ReleaseCache.check`)."""
        self._stamps = {}
        self._history, self._moved = {}, {}

    def _current(self, include_sensitivity):
        # Outside a read transaction each statement reads its own commit, so no decision names one.
        if not self.conn.in_transaction:
            return None
        if include_sensitivity not in self._stamps:
            self._stamps[include_sensitivity] = _store_stamp(self.conn, include_sensitivity=include_sensitivity)
        return self._stamps[include_sensitivity]

    def get(self, key, *, include_sensitivity):
        if (stamp := self._current(include_sensitivity)) is None:
            return None
        entry = self.kept.get(key, self.clock)
        if entry is None or not self._reads(stamp, entry[3], entry[1]):
            return None
        return entry[0], entry[1]

    def keep(self, key, decision, owner, *, include_sensitivity):
        if (stamp := self._current(include_sensitivity)) is not None:
            self.kept.keep(key, decision, owner, self.clock, stamp)

    def adopt_events(self, cid, proofs):
        """Give ``proofs`` what an earlier request proved of this snapshot's own events.

        The store head hash binds every event before it, so a snapshot that holds a proof's store head under the
        same schema holds the events that the proof is about. An older snapshot, or another history, does not.
        """
        if cid in proofs.collections or not self.conn.in_transaction:
            return
        kept, newest = self.kept.events(cid, self.clock)
        proof, made_in = kept or (None, None)
        for made in (newest, made_in):
            if made is not None and made[0] > proofs.store[0] and self._holds(made):
                proofs.store = made[:2]
                break
        if proof is not None and self._holds(made_in):
            proofs.remember(cid, proof)

    def keep_events(self, cid, proofs):
        if self.conn.in_transaction:
            self.kept.keep_events(cid, proofs.collections[cid], (*proofs.store, self._schema()), self.clock)

    def _schema(self):
        return self.conn.execute("PRAGMA schema_version").fetchone()[0]

    def _holds(self, made):
        sequence, head, schema_version = made
        row = self.conn.execute("SELECT store_head_hash FROM txns WHERE commit_seq=?", (sequence,)).fetchone()
        return row is not None and row[0] == head and self._schema() == schema_version

    def _reads(self, current, stamp, owner):
        """Whether this snapshot reads the store state, as ``owner``'s decision reads it, that ``stamp`` names."""
        if current[0] != stamp[0]:
            return False
        if current[1] == stamp[1]:
            return True
        # Another connection's recorded commit moves the head with no drop of the store thread's. Only a commit
        # to the owner moves an owned decision, and only over the same recorded history up to the decision's.
        if owner is None:
            return False
        pinned, head_hash = stamp[1]
        same = self._history.get(stamp[1])
        if same is None:
            row = self.conn.execute("SELECT store_head_hash FROM txns WHERE txn_id = ?", (pinned,)).fetchone()
            same = self._history[stamp[1]] = (row is None and pinned == 0) or (row is not None and row[0] == head_hash)
        if not same:
            return False
        moved = self._moved.get((pinned, owner))
        if moved is None:
            moved = self._moved[pinned, owner] = connection.collections_moved(self.conn, pinned, (owner,))
        return not moved


@dataclass(frozen=True, slots=True)
class _HistoryCheckpoint:
    store: tuple
    collections: OrderedDict
    windows: OrderedDict
    sweep: object
    versions: tuple[int, int]


def _is_about_one_history(error):
    """Whether the check of one history raised ``error`` for what that history holds, and not for the whole database."""
    if not isinstance(error, sqlite3.Error):
        return not isinstance(error, MemoryError)
    code = getattr(error, "sqlite_errorcode", None)
    if code is None:
        # Python's own module raised it: an OperationalError for a stored text that is not UTF-8, and a
        # ProgrammingError for a closed database.
        return isinstance(error, sqlite3.OperationalError)
    return code & 0xff in (sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_TOOBIG)


class ReleaseCache:
    """Handle-owned pure state; proposed identities belong to the transaction."""

    def __init__(self, conn, *, kept=None, shared=None):
        from .history import PrefixProofs
        from .inspection import InspectionCache

        self.conn = conn
        #: The store thread's cache drops the tenure's shared decisions (`KeptProjections`) with its own; a
        #: reader's serves and keeps them through its view (`KeptView`). Either is None for any other cache.
        self.kept, self.shared = kept, shared
        self.announced = False
        self.inspections = InspectionCache()
        self.history = PrefixProofs()
        #: The collections whose history failed its check in `prove_histories`, until the proofs are dropped.
        self.unproven = set()
        #: How far `recheck_histories` came: the last collection that it finished, and its own proofs.
        self.rechecked, self.recheck_proofs = "", PrefixProofs()
        self.history_windows = OrderedDict()
        self.history_sweep = None
        self.history_before = None
        self.history_sweep_next = None
        self.history_sweep_staged = False
        self.history_queue_next = {}
        self.inspections.reserve(sys.getsizeof(self.history_windows))
        self.states = OrderedDict()
        self.contracts = OrderedDict()
        self.memberships = OrderedDict()
        self.decisions = OrderedDict()
        #: (view path, sha256 of its bytes) -> (store stamp, release inputs) at which those bytes were proven
        #: equal to the render of the committed rows. A render is a function of the store, and a history
        #: page's also of its release's file-held inputs (`history.release_inputs`; None for other kinds), so
        #: the proof holds only at that exact pair: this connection's writes, another connection's commit, a
        #: schema change and a changed policy, access file or tombstone each move it.
        self.render_proofs = OrderedDict()
        #: (path, sha256 of its bytes or None, the operation's release inputs) -> (projection decision,
        #: the collection that owns the path or None). A decision reads the store, those bytes and those
        #: inputs alone, and the store rows it reads are its owner's. So it holds until the store may have
        #: changed: a write of this connection except a collection-free one (`begin`) drops them all, but
        #: for a commit that recorded every change and named the collections it wrote (`touch`,
        #: `wrote_views`), which drops only those collections' decisions and the unowned ones (`finish`).
        #: A commit of another connection drops them too, unless the save core's own mark says that it was
        #: collection-free (`_followed`). The map holds only what was decided at `observed`.
        self.projections = OrderedDict()
        #: What the corpus admission logs (`semantic_contract`): views decided afresh, kept ones served,
        #: why the kept decisions were last dropped, and a digest of the key inputs they were kept under
        #: (equal inputs give equal digests within one process only).
        self.view_decisions = self.view_hits = 0
        self.last_drop = self.last_whole_drop = self.kept_key_digest = None
        #: `last_drop` is one slot that a later drop of a single collection's views overwrites; this one keeps the
        #: reason of the last drop that cleared every kept decision, which the admission log shows beside it.
        #: The code that opened the transaction in progress (`begin`), which `last_drop` names for a write that
        #: nothing accounted, so the log shows which job left it.
        self.owner = None
        self.pending = None
        #: The collections whose projection state rows (in-place hold marks included) the open transaction
        #: wrote, which no collection state, row decision or membership reads; `wrote_views` fills it, `begin`
        #: empties it. Hold records are collection state and take `touch`.
        self.views_written = set()
        self.replacements = {}
        self.observed = self._stamp()
        #: The save core's mark (`core_witness`) when another connection last moved the store, or None while
        #: none was read. Only the store thread's cache reads it, and only once another connection commits,
        #: so an install without a core never does.
        self.witness = self.prepared_witness = None
        #: What the open transaction added to these maps, which its rollback takes back out (`finish`).
        self.added = []
        self.accounted = conn.total_changes
        self.unmanaged = False
        self.free = False
        #: The changes of the open transaction that `lineage_step` counted.
        self.lineage_changes = 0

    def _stamp(self):
        return (self.conn.total_changes, self.conn.execute("PRAGMA data_version").fetchone()[0],
                self.conn.execute("PRAGMA schema_version").fetchone()[0])

    def check(self):
        if self.pending is not None:
            if self.free and not self.pending:
                # Every change of a collection-free transaction so far is taken as the vault store's own
                # (`begin`), so `finish`'s accounting guard trips only on a change made after `prepare`.
                self.accounted = self.conn.total_changes
            stamp = self._stamp()
            if stamp[0] != self.accounted or stamp[1:] != self.observed[1:] or self.unmanaged:
                self.unmanaged = True
                self.last_drop = self.last_whole_drop = self._moved(stamp, f"in {self.owner or 'an unnamed transaction'}")
                self.clear(events=not self._events_unmoved(stamp))
        else:
            stamp = self._stamp()
            changed = stamp != self.observed
            free, core = self._followed(stamp) if changed else (False, False)
            if free:
                self.observed, changed = stamp, False
            if changed or self.unmanaged:
                # total_changes does not rewind on ROLLBACK. An unknown transaction
                # stays non-reusable until its owner leaves that transaction. What another
                # connection committed stays, so that alone leaves this transaction as it was.
                self.unmanaged = self.conn.in_transaction and (
                    self.unmanaged or (stamp[0], stamp[2]) != (self.observed[0], self.observed[2]))
                self.last_drop = self.last_whole_drop = self._moved(self._stamp(), "outside a managed transaction")
                self.clear(events=not core)
                if core:
                    self.observed = stamp  # a commit since then may be of another process, so the next check sees it

    def _followed(self, stamp):
        """Whether only collection-free commits of the save core moved the store to ``stamp``, and whether only its
        commits of any kind did.

        A collection-free commit writes no row that a collection's release reads, as `begin` says of this process's
        own, so everything held here stays true. Any other commit of the core adds events and versions as this
        process's own writes do, and changes none, so the proofs of the events before it stay true, those of its own
        collection too. The mark is read after ``stamp``: a commit that lands between the two moves the stamp again
        without moving the mark, so the next check drops.
        """
        if self.kept is None or stamp[1] == self.observed[1]:
            return False, False
        from . import core_witness

        before, self.witness = self.witness, core_witness.read(self.conn)
        if (stamp[0] != self.observed[0] or stamp[2] != self.observed[2] or self.unmanaged
                or before is None or self.witness is None):
            return False, False
        return self.witness.free_since(before), self.witness.alone_since(before)

    def _moved(self, stamp, where):
        """What moved the database stamp, as the corpus admission log names it; ``where`` says which write."""
        return ("other connection" if stamp[1] != self.observed[1] else
                "schema change" if stamp[2] != self.observed[2] else f"unrecorded write {where}")

    def _events_unmoved(self, stamp):
        """Whether the open transaction is accounted for but for its lineage steps, so each proven event holds."""
        return (stamp[0] == self.accounted + self.lineage_changes
                and self.history_before is not None and stamp[1:] == self.history_before.versions)

    @contextmanager
    def lineage_step(self):
        """Count the writes inside as changes of class lineage alone, never of a collection, a row or an event.

        They stay unaccounted for every kept decision, state and window: classes may reach rows of any collection. But
        the events that are proven already stay proven, so a save does not verify its collection's whole history again.
        The names are trusted as those of `account` are.
        """
        before = self.conn.total_changes
        yield
        self.lineage_changes += self.conn.total_changes - before

    def clear(self, *, events=True):
        """Drop everything kept; without ``events``, everything but the proofs of the committed events."""
        self.discard_history()
        self.inspections.clear()
        if events:
            self._forget_events()
        self.states.clear()
        self.contracts.clear()
        self.memberships.clear()
        self.decisions.clear()
        self.render_proofs.clear()
        self.projections.clear()
        if self.kept is not None:
            self.kept.drop(_EVERY)
        if self.shared is not None:
            self.shared.reset()
        self.replacements.clear()
        self.added.clear()
        self.observed = self._stamp()

    def verify_events(self, cid, *, check=None, pause=None):
        """Verify a collection's history from what this handle, or an earlier reader of its tenure, already proved."""
        from . import history

        if self.shared is not None:
            self.shared.adopt_events(cid, self.history)
        through = history.verify(self.conn, cid, proofs=self.history, check=check, pause=pause)
        if self.shared is not None:
            self.shared.keep_events(cid, self.history)
        elif self.pending is None:
            self._share_events(cid, self.observed[2])
        return through

    def prove_histories(self, *, pause):
        """Prove the history of each collection that the readers hold no proof of, so that no request has to.

        Raises `history.Paused` where ``pause`` answers true; the next call goes on from there. A history that fails
        its check is left to the request that reads it, which reports it. The next call passes over it, so that it
        does not use up each call's time and keep the others from theirs. An error of the whole database ends the call.
        """
        self._check_ahead()
        for (cid,) in self.conn.execute("SELECT collection_id FROM collections ORDER BY collection_id LIMIT ?",
                                        (_MAX_SHARED_EVENT_PROOFS,)).fetchall():
            if cid not in self.unproven and not self.kept.proved(cid):
                if not self._holds_history(cid, partial(self.verify_events, cid, pause=pause)):
                    self.unproven.add(cid)

    def recheck_histories(self, *, pause):
        """Check each history from its first event again, whatever proofs are held, and drop them where one fails.

        A proof says what the stored rows held when it was made. A row that the disk, or a program that went around
        SQLite, changed since then shows only here. The request that then reads the history reports it. Raises
        `history.Paused` as `prove_histories` does; the next call goes on from there.
        """
        from . import history

        self._check_ahead()
        while (found := self.conn.execute("SELECT collection_id FROM collections WHERE collection_id>? "
                                          "ORDER BY collection_id LIMIT 1", (self.rechecked,)).fetchone()) is not None:
            cid = found[0]
            if self._holds_history(cid, partial(history.verify, self.conn, cid, proofs=self.recheck_proofs, pause=pause)):
                self.unproven.discard(cid)
            else:
                if cid in self.history.collections or self.kept.proved(cid):
                    self._forget_events()
                self.unproven.add(cid)
            self.rechecked = cid
        self.rechecked = ""
        self.recheck_proofs.clear()

    def _check_ahead(self):
        """`check`, and the save core's mark from the same snapshot, so that its next commit can keep the proofs."""
        self.check()
        if self.witness is None and self.conn.in_transaction:
            from . import core_witness

            self.witness = core_witness.read(self.conn)

    def _holds_history(self, cid, verify):
        """Whether ``verify`` ends for the history of ``cid``, logged by its identifier and the kind of error if not.

        The message of an error can hold stored text, so the log has neither it nor the traceback.
        """
        from . import history

        try:
            verify()
        except history.Paused:
            raise
        except Exception as error:  # noqa: BLE001 - one unreadable history leaves the others to be checked
            if not _is_about_one_history(error):
                raise
            logger.warning("the history of collection %s did not pass its check (%s)", cid, type(error).__name__)
            return False
        return True

    def _share_events(self, cid, schema_version):
        """Hand the store thread's proof of ``cid``'s committed events to the readers beside it.

        ``schema_version`` is the one that the pass began with: a change of the schema since then voids the proof.
        """
        if self.kept is not None and (proof := self.history.collections.get(cid)) is not None:
            self.kept.keep_events(cid, proof, (*self.history.store, schema_version))

    def _forget_events(self):
        self.history.clear()
        self._forget_shared_events()

    def _forget_shared_events(self):
        """Drop the proofs that the readers hold, and with them what the background checks know."""
        self.unproven.clear()
        self.recheck_proofs.clear()
        if self.kept is not None:
            self.kept.drop_events()

    def discard_history(self, cid=None, *, new_row=False):
        changed = False
        for key, window in tuple(self.history_windows.items()):
            if (cid is None or key[0] == cid) and (not new_row or window.unresolved):
                del self.history_windows[key]
                changed = True
        unresolved = (self.history_sweep is not None and self.history_sweep.unresolved
                      and (cid is None or self.history_sweep.key[0] == cid))
        unresolved |= (self.history_sweep_staged and self.history_sweep_next is not None
                       and self.history_sweep_next.unresolved and (cid is None or self.history_sweep_next.key[0] == cid))
        changed |= unresolved
        if not new_row or changed:
            if self.history_sweep is not None and (cid is None or self.history_sweep.key[0] == cid):
                self.history_sweep = None
            if self.history_sweep_staged and (self.history_sweep_next is None or cid is None
                                             or self.history_sweep_next.key[0] == cid):
                self.history_sweep_next, self.history_sweep_staged = None, False
            self.history_queue_next = {key: value for key, value in self.history_queue_next.items()
                                       if cid is not None and key[0] != cid}
        self._charge_history()
        return changed

    def _charge_history(self):
        from .inspection import _size

        # Count windows shared by the transaction and its rollback snapshot only once.
        before = self.history_before
        size = _size((self.history_windows, self.history_sweep, self.history_sweep_next, self.history_queue_next,
                      (before.windows, before.sweep) if before else ()))
        self.inspections.reserve(size)
        return size

    def remember_history(self, key, window):
        from .history import MAX_READER_WINDOWS

        self._add(self.history_windows, key)
        self.history_windows[key] = window
        self.history_windows.move_to_end(key)
        # One handle keeps at most sixteen reader windows within its existing inspection byte budget.
        while self.history_windows:
            self._charge_history()
            if len(self.history_windows) <= MAX_READER_WINDOWS and self.inspections._bytes <= self.inspections.maximum_bytes:
                return
            evicted, _ = self.history_windows.popitem(last=False)
            self._forget_history_coverage(evicted[0])
        self._charge_history()

    def _forget_history_coverage(self, cid):
        for key, window in tuple(self.history_windows.items()):
            if key[0] == cid and window.queued is not None:
                self.history_windows[key] = replace(window, queued=None)
        self.history_queue_next = {key: value for key, value in self.history_queue_next.items() if key[0] != cid}

    def stage_history_queue(self, key, checkpoint):
        if key in self.history_windows:
            self.history_queue_next[key] = checkpoint
        self._charge_history()

    def stage_history_sweep(self, sweep):
        self.history_sweep_next, self.history_sweep_staged = sweep, True
        self._charge_history()
        if self.inspections._bytes > self.inspections.maximum_bytes:
            self.inspections.clear()
        while self.history_sweep_next is not None and self.history_sweep_next.counts \
                and self.inspections._bytes > self.inspections.maximum_bytes:
            self.history_sweep_next = replace(self.history_sweep_next, counts=self.history_sweep_next.counts[:-1],
                                              excess_domains=True)
            self._charge_history()
        while self.history_windows and self.inspections._bytes > self.inspections.maximum_bytes:
            evicted, _ = self.history_windows.popitem(last=False)
            self._forget_history_coverage(evicted[0])
            self._charge_history()

    def queued_history_sweep(self):
        return self.history_sweep_next if self.history_sweep_staged else self.history_sweep

    def begin(self, *, collection_free=False, lineage_only=False, owner=None):
        """Open a transaction's accounting; ``collection_free`` explains each change it makes.

        A collection-free transaction writes only the vault store's own tables (its pages, manifest,
        queues and holds), never a row that a collection's release reads. So the cached releases and
        kept projection decisions hold across it, and a collection read inside it may use them. The
        flag is trusted: `check` and `prepare` take every change of such a transaction as explained, so
        a raw write to a collection table inside one goes unseen. Only a writer statement (`account`)
        or mutation (`touch`) restores the ordinary accounting and drops the kept decisions at `finish`.
        ``owner`` names the code that opened the transaction, for `last_drop`.
        """
        self.check()
        self.pending = {}
        self.views_written = set()
        self.added.clear()
        self.unmanaged = False
        self.free = collection_free
        self.owner = owner
        self.replacements = {}
        self.accounted = self.conn.total_changes
        self.lineage_changes = 0
        self.prepared = {}
        # Proofs, windows and the sweep are immutable values. Copy only their bounded indexes, before
        # a write can replace a prefix, withdraw a row or advance discovery past an uncommitted event.
        self.history_before = _HistoryCheckpoint(self.history.store, self.history.collections.copy(),
                                                 self.history_windows.copy(), self.history_sweep, self.observed[1:])
        self.lineage_only = lineage_only
        self.history_sweep_next, self.history_sweep_staged = None, False
        self.history_queue_next = {}

    def account(self, changes):
        if self.pending is not None:
            if changes and self.free:
                # A writer statement changed a collection table: what came before it was the vault store's
                # own (`begin`), and from here the ordinary accounting holds, so `finish` drops the kept
                # decisions even when the statement's caller skipped `touch`.
                self.accounted = self.conn.total_changes - changes
                self.free = False
            self.accounted += changes

    def touch(self, cid, identity=None):
        """Name a written row, or the whole collection, and drop the state proposed before it.

        The next check, file name or commit then reads the rows as they are written. A proposed
        state exists only once the transaction moved the collection's epoch or its kept state was
        shed, so a write of many rows under an unmoved manifest drops nothing.
        """
        if self.pending is not None:
            self.pending.setdefault(cid, set()).add(identity)
            for include_sensitivity in (False, True):
                self.replacements.pop((cid, include_sensitivity), None)

    def wrote_views(self, cid):
        """Name a collection whose projection state rows (in-place hold marks included) this transaction may write.

        It is `touch` for the kept view decisions alone. A projection state write moves no collection state,
        row decision or membership, so naming it with `touch` would also rebuild that collection's state at
        `finish`. Hold records (`held_candidates`) are collection state: they take `touch`. The cache trusts
        the names and checks none: a superset of the written collections is safe; a missing one keeps a
        stale decision, which can release bytes that a fresh decision withholds.
        """
        if self.pending is not None:
            self.views_written.add(cid)

    def prepare(self):
        self.check()
        if not self.unmanaged and self.conn.total_changes == self.accounted:
            # Only a cached state takes committed deltas; an uncached collection needs none.
            for cid, identities in self.pending.items():
                if None in identities:
                    continue
                contract = None
                for include_sensitivity in (False, True):
                    key = (cid, include_sensitivity)
                    if key not in self.replacements and key not in self.states:
                        continue
                    if contract is None:
                        contract = subject_factory(self.conn, cid, "unbound")
                    self.prepared[key] = {
                        identity: next(iter_subjects(
                            self.conn, cid, "unbound", identity=identity,
                            include_sensitivity=include_sensitivity, contract=contract,
                        ), None)
                        for identity in identities
                    }
        self.prepared_stamp = self._stamp()
        if self.witness is not None:
            # This commit moves the revision or the transaction head that the next core commit is counted from.
            from . import core_witness

            self.prepared_witness = core_witness.read(self.conn)

    def committing(self):
        """Just before COMMIT: from then on a reader's snapshot may show the commit before `finish` drops anything.

        A commit that drops no kept decision, such as a collection-free one, announces nothing, so the reads
        beside it keep sharing them. Only the COMMIT runs between this and `finish`, so `finish` drops what
        this announced for.
        """
        if self.kept is not None and not self.announced and self._dropped(True) is not None:
            self.kept.writing()
            self.announced = True

    def _undone(self, committed):
        """Whether the transaction rolled back and wrote no collection's row, so what it met still stands.

        A derivation that yields its turn to a writer of another process ends so, and it may end so for each
        save. Its own rows are gone with it, and `begin` trusts the flag that no other row was written.
        """
        return (not committed and self.free and not self.pending and not self.views_written
                and not self.unmanaged)

    def _dropped(self, committed):
        """The kept projection decisions that `finish` drops: None, the collections it names, or `_EVERY`."""
        changed = self.conn.total_changes != self.observed[0]
        free = self._undone(committed) or (
            committed and self.free and not self.pending and not self.views_written
            and not self.unmanaged and self.conn.total_changes == self.accounted)
        if not (changed or self.unmanaged) or free:
            return None
        recorded = committed and not self.unmanaged and self.conn.total_changes == self.accounted
        named = set(self.pending or ()) | self.views_written
        return named if recorded and named else _EVERY

    def finish(self, committed):
        changed = self.conn.total_changes != self.observed[0]
        recorded = committed and not self.unmanaged and self.conn.total_changes == self.accounted
        dropped = self._dropped(committed)
        if dropped is _EVERY:
            self.projections.clear()
            reason = ("rollback" if not committed else "unrecorded write" if not recorded
                      else "write that names no collection")
            self.last_drop = self.last_whole_drop = f"{reason} in {self.owner or 'an unnamed transaction'}"
        elif dropped is not None:
            self._drop_views(dropped, "collection write" if self.pending else "view write")
        # The shared decisions drop by this one rule. Ahead of the bookkeeping below: a `finish` that raises
        # after the COMMIT is run again as a rollback, which drops them all.
        if self.announced:
            self.announced = False
            self.kept.written(dropped)
        elif self.kept is not None and dropped is not None:
            self.kept.drop(dropped)
        events_moved = False
        if recorded:
            for key in product(self.pending, (False, True)):
                cid = key[0]
                state = self.replacements.get(key) or self.states.get(key)
                if state is None:
                    continue
                if None in self.pending[cid]:
                    self.inspections.discard(cid)
                    self.states.pop(key, None)
                    if key in self.replacements:
                        self._remember_state(key, state)
                else:
                    for identity, current in self.prepared.get(key, {}).items():
                        if state.complete:
                            previous = state.subjects.get(identity)
                            if previous is not None and isinstance(previous.row_id, int):
                                path_key = collections._portable_path_key(previous.basis.subject.path)
                                state.occupied_path_keys[path_key] -= 1
                                if not state.occupied_path_keys[path_key]:
                                    del state.occupied_path_keys[path_key]
                            if current is not None:
                                state.subjects[identity] = current
                                if isinstance(current.row_id, int):
                                    state.occupied_path_keys[collections._portable_path_key(current.basis.subject.path)] += 1
                            else:
                                state.subjects.pop(identity, None)
                        elif current is not None and isinstance(current.row_id, int):
                            # Items are never deleted and keep their view path, so a
                            # shed state only needs each new row's path key.
                            path_key = collections._portable_path_key(current.basis.subject.path)
                            state.occupied_path_keys[path_key] = state.occupied_path_keys[path_key] or 1
                        for _denied, dirty in state.summaries.values():
                            dirty[identity] = current
            self._evict()
            if self.history_sweep_staged:
                self.history_sweep = self.history_sweep_next
            for key, checkpoint in self.history_queue_next.items():
                if key in self.history_windows:
                    self.history_windows[key] = replace(self.history_windows[key], queued=checkpoint)
        elif self._undone(committed):
            # Its classes and page rows were read inside and are gone, and a later commit can stamp others alike.
            for held, key in self.added:
                held.pop(key, None)
        elif changed or self.unmanaged:
            self.discard_history()
            self.inspections.clear()
            if not (committed and self._events_unmoved(self.prepared_stamp)):
                self.history.clear()
                events_moved = committed
            self.states.clear()
            self.contracts.clear()
            self.memberships.clear()
            self.decisions.clear()
        # A real rollback undid every change since begin. A lineage batch left the chain and the
        # rows alone. PageContext rechecks the class stamp, pending rows and release inputs on reuse.
        restore = not committed or (self.lineage_only and not self.pending and not self.views_written)
        before = self.history_before
        if restore and before is not None and before.versions == self.observed[1:]:
            self.history.store, self.history.collections = before.store, before.collections
            self.history_windows, self.history_sweep = before.windows, before.sweep
        elif not committed:
            self.history.clear()
            self.discard_history()
            events_moved = True
        # A rollback that restored this handle's proofs leaves the readers theirs: no reader saw the undone events.
        if events_moved:
            self._forget_shared_events()
        if committed and recorded:
            for cid in self.pending:
                self._share_events(cid, self.prepared_stamp[2])
        self.history_before = None
        self.history_sweep_next, self.history_sweep_staged = None, False
        self.history_queue_next = {}
        self._charge_history()
        self.pending = None
        self.owner = None
        self.views_written = set()
        self.replacements = {}
        self.prepared = {}
        self.added.clear()
        if committed and self.witness is not None:
            self.witness = self.prepared_witness
        # A rollback keeps the observed data and schema versions: a commit of another connection in the
        # window since the ROLLBACK is then seen by the next `check`, not folded in by a fresh stamp.
        self.observed = self.prepared_stamp if committed else (self.conn.total_changes, *self.observed[1:])
        self.unmanaged = False
        self.free = False

    def _drop_views(self, written, reason):
        """Drop the kept view decisions that a commit of the collections ``written`` can move.

        A recorded commit names every collection it wrote (`touch`, or `wrote_views` for view rows alone), and
        a view's decision reads its own collection's rows alone (relationship labels, which read others, are
        never kept). The decisions of the collections that it did not write stay, and so does each withhold
        of a stale, edited or retired view among them.
        A decision with no owning collection is dropped, since a written collection may start to own its path.
        """
        for key, (_decision, owner) in tuple(self.projections.items()):
            if owner is None or owner in written:
                del self.projections[key]
        self.last_drop = f"{reason} " + ",".join(sorted(cid[:8] for cid in written))

    def forget_projections(self):
        """Drop every kept projection decision, this handle's and the ones its writer tenure shares."""
        self.projections.clear()
        kept = self.kept if self.shared is None else self.shared.kept
        if kept is not None:
            kept.drop(_EVERY)

    def shared_decision(self, key, *, include_sensitivity):
        """A decision that another request of this writer tenure kept at this reader's store state, else None."""
        if self.shared is None:
            return None
        return self.shared.get(key, include_sensitivity=include_sensitivity)

    def _add(self, held, key):
        """Note that the open transaction adds ``key`` to ``held``, for its rollback."""
        if self.pending is not None and self.free:
            self.added.append((held, key))

    def remember(self, held, key, value, maximum):
        """Keep ``value`` in ``held``, one of this cache's maps, among at most ``maximum`` entries."""
        self._add(held, key)
        return self._remember(held, key, value, maximum)

    @staticmethod
    def _remember(cache, key, value, maximum):
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > maximum:
            cache.popitem(last=False)
        return value

    def _remember_state(self, key, state):
        self._add(self.states, key)
        self.states[key] = state
        self.states.move_to_end(key)
        self._evict(keep=key)

    def _evict(self, keep=None):
        """Shed least-recent row subjects before whole states, never a state's release summaries.

        A write past the cap keeps the manifest subject and complete-release
        summary it needs next, so it re-evaluates only its changed subjects.
        The caller still holding ``keep`` sees it whole until the next boundary.
        """
        total = sum(len(state.subjects) for state in self.states.values())
        for key, state in self.states.items():
            if total <= _MAX_CACHED_SUBJECTS:
                break
            if key == keep or not state.complete:
                continue
            total -= len(state.subjects) - 1
            state.subjects = {state.epoch[0]: state.subjects[state.epoch[0]]}
            state.complete = False
            self.inspections.discard(key[0])
        while len(self.states) > _MAX_CACHED_STATES:
            evicted, _ = self.states.popitem(last=False)
            self.inspections.discard(evicted[0])

    def epoch(self, cid):
        row = self.conn.execute(
            "SELECT c.manifest_path,c.source_path,c.layout,c.manifest_version,c.type_name,c.type_version,"
            "m.manifest_hash,m.governance_json,t.declaration_hash,t.declaration_json,ct.builtin,c.view_mode "
            "FROM collections c JOIN collection_manifests m ON m.collection_id=c.collection_id "
            "AND m.manifest_version=c.manifest_version JOIN collection_type_versions t "
            "ON t.name=c.type_name AND t.version=c.type_version JOIN collection_types ct ON ct.name=c.type_name "
            "WHERE c.collection_id=?", (cid,),
        ).fetchone()
        if row is None:
            raise ValueError("canonical subject is unavailable")
        return row

    def state(self, cid, *, full=False, record_visits=None, include_sensitivity=False,
              contract_for=None):
        """The collection's release state; ``full`` callers also need every row subject."""
        self.check()
        epoch = self.epoch(cid)
        key = (cid, include_sensitivity)
        if include_sensitivity:
            from ..vault_store import sensitivity_lineage

            epoch += (sensitivity_lineage.stamp(self.conn, sensitivity_lineage.ROWS_STAMP + cid),)
        current = self.replacements.get(key) or self.states.get(key)
        if full and current is not None and not current.complete:
            # Streaming recomputation of shed subjects replaces the shed state.
            self.states.pop(key, None)
            current = None
        unexplained = self.pending is not None and self.unmanaged
        if current is None or current.epoch != epoch or unexplained:
            self.inspections.discard(cid)
            contract = (subject_factory(self.conn, cid, "unbound") if contract_for is None
                        else contract_for(cid, "unbound"))
            rows = iter_subjects(
                self.conn, cid, "unbound", include_held=record_visits is None,
                record_visits=record_visits, include_sensitivity=include_sensitivity,
                contract=contract,
            )
            if record_visits is None:
                stream = rows
            else:
                held = _queued_held_subjects(
                    self.conn, cid, "unbound", record_visits, contract=contract,
                )
                stream = chain(rows, held)
            entries = {s.basis.identity: s for s in stream}
            occupied = Counter(collections._portable_path_key(subject.basis.subject.path)
                               for subject in entries.values() if isinstance(subject.row_id, int))
            current = _CollectionState(epoch, entries, OrderedDict(), occupied)
            if epoch[11] == "summary":
                # Summary release never needs row subjects; a residual caller's state is not retained.
                return current
            if self.pending is not None and (self.pending or self.unmanaged
                                            or self.conn.total_changes != self.observed[0]):
                self.replacements[key] = current
            else:
                self._remember_state(key, current)
        elif record_visits is not None:
            deadline, limit = record_visits
            deadline.charge_record_visits(len(current.subjects) - 1, limit)  # Exclude the manifest.
        return current

    def overlay(self, cid, *, include_sensitivity, contract_for=None):
        if self.pending is None or (cid, include_sensitivity) in self.replacements:
            return {}
        identities = self.pending.get(cid)
        if not identities:
            return {}
        contract = (subject_factory(self.conn, cid, "unbound") if contract_for is None
                    else contract_for(cid, "unbound"))
        return {
            identity: next(iter_subjects(
                self.conn, cid, "unbound", identity=identity,
                include_sensitivity=include_sensitivity, contract=contract,
            ), None)
            for identity in identities if identity is not None
        }

    def point(self, identity, *, include_sensitivity=False, contract_for=None):
        if (rest := context_refs.parse_ref(identity)) is not None:
            pieces = rest.split("/")
            if len(pieces) != 3:
                return None
            cid = pieces[1]
            found = self.conn.execute("SELECT collection_id FROM collections WHERE collection_id=?", (cid,)).fetchone()
        else:
            found = self.conn.execute("SELECT collection_id FROM collections WHERE manifest_path=?", (identity,)).fetchone()
        if found is None:
            return None
        # Resolve current identity, including proposed content, never a previous grant basis.
        contract = None if contract_for is None else contract_for(found[0], "unbound")
        return next(iter_subjects(self.conn, found[0], "unbound", identity=identity,
                                  include_sensitivity=include_sensitivity, contract=contract), None)

    def scopes(self, subject, candidate):
        key = (candidate.fingerprint, _bound(subject, "unbound").basis)
        if key not in self.memberships:
            self.remember(self.memberships, key, tuple(sorted(membership.evaluate_metadata(subject.basis.subject, candidate))), 65536)
        return self.memberships[key]


class OperationAuthorization:
    """One policy/time/access/authority snapshot, with grants grouped by subject."""

    def __init__(self, root: Path, conn: sqlite3.Connection, *, mutation: bool, cache=None,
                 ownership_proof=None, tombstones: frozenset[str] | None = None,
                 access_state: tuple[str, dict[str, list[str]], bool] | None = None) -> None:
        self.root, self.conn, self.mutation = root, conn, mutation
        self.cache = cache or ReleaseCache(conn)
        self.policy = policy.load(root)
        self.who = effective_principal()
        self.now = int(time.time())
        self.tombstones = lifecycle.tombstoned_paths(root) if tombstones is None else tombstones
        self.bounded_access = access_state is not None
        self.access_fingerprint, self.access, self.access_blocked = access_state or access._policy_state(root)
        self.context = self.who.verified_authorization_session
        self.purpose = self.who.purpose
        #: The lineage gate of this operation's snapshot, read at its first row decision under a class policy.
        self._lineage = None
        self.authority = None
        self.grants = {}
        self.catalogs = {}
        self.file_decisions = {}
        # The lattice's answer per scope set for a file that no session grant names: policy, caller and purpose are
        # fixed for the snapshot, so many files in the same scopes evaluate it once.
        self.scope_decisions: dict[frozenset[str], Decision] = {}
        self._presentation_wikilinks = None
        # A relationship value's resolved target, by value (`views.presentation_identity`).
        self._presentation_identities: dict[str, str] = {}
        # A verified base proof excludes unpublished file imports in a migration snapshot.
        self._ownership_proof = ownership_proof
        self.points = {}
        self.manifest_subjects = {}
        # TEMP writes in the query evaluator do not advance its pinned main database snapshot.
        self._snapshot_subjects = conn.in_transaction and not mutation
        self._manifest_evidence = {}
        self._subject_contracts = {}
        self.summary_memo = {}
        self._scope_ref_lists: dict[str, tuple[int, ...]] | None = None
        self._folder_tests: dict[str, tuple[Callable[[str], bool], ...]] = {}
        # The release inputs of this snapshot that a kept projection decision is keyed on, read once.
        self._kept_inputs = None
        # How many decisions an unreadable connector input withheld; the release cache keeps none of them.
        self.undecided = 0
        self.grants_loaded = False
        self.failed = self.context is not None and not isinstance(
            self.context, authorization_session_lifecycle.AuthorizationSessionContext
        )
        if isinstance(self.context, authorization_session_lifecycle.AuthorizationSessionContext):
            try:
                # A read waits for the store's lock only within its deadline, never past it as the write opener's
                # busy timeout would. With a deadline, that opener has begun the read transaction itself.
                self.authority = (store.open_authorization_session_connection(root) if mutation
                                  else store.open_authorization_session_read_connection(root))
                if not self.authority.in_transaction:
                    self.authority.execute("BEGIN")
                if self.purpose is None:
                    self.purpose = authority.active_session_purpose(
                        self.authority, context=self.context, audience=self.who.audience_id, now=self.now,
                    )
                # On the transaction that the grant reads below use, so the release compares what this decided with.
                policy.note_session_decision(self.authority, self.context, self.who.audience_id, self.now)
            except (authorization_session_lifecycle.AuthorizationSessionUnavailable,
                    FileNotFoundError, OSError, sqlite3.Error, store.UnsupportedGovernanceSchema):
                self.failed = True
        elif not self.policy.empty:
            self.purpose = egress._declared_purpose(root, self.who, self.purpose)

    def close(self) -> None:
        if self.authority is not None:
            if self.authority.in_transaction:
                self.authority.rollback()
            self.authority.close()
            self.authority = None

    @property
    def include_sensitivity(self) -> bool:
        return bool(self.policy.class_scope_ids)

    @property
    def withholds_unproven_classes(self) -> bool:
        """Whether a row whose classes the store cannot prove is withheld from this caller, as `_subject_decision`
        decides: under a class policy, a caller from whom anything is withheld."""
        return self.include_sensitivity and egress.caller_restricted(self.root, principal=self.who)

    def require_identified_sources(self, sources: Iterable[Any]) -> None:
        """Refuse a write whose rows would cite a Source with no memory identity, when this caller may not hold them.

        Such a row's source facts are incomplete, so its classes are unknown and the write would end as the
        content-free "collection was not found". The caller already holds the file, so this refusal discloses nothing.
        """
        from .. import record_source_custody

        if all(record_source_custody.facts(explicit=source).complete for source in sources):
            return
        if not self.withholds_unproven_classes:
            return
        raise collections.CollectionError(
            "SOURCE_IDENTITY_REQUIRED",
            "the source file has no memory identity, so its rows cannot be checked against this caller's "
            "sensitivity limits; the owner can run this write, or the file can be saved as a Source first",
            {"at": "source", "repair": "ask the owner to run this write, or save the file as a Source first",
             "retryable": False},
        )

    def subject_contract(self, cid, logical_vault_id, *, loaded=None):
        """Share one current declaration across point reads and batches of this operation."""
        key = (cid, logical_vault_id)
        if key in self._subject_contracts:
            return self._subject_contracts[key]
        evidence = self._manifest_evidence.get(cid)
        if evidence is None:
            if loaded is None:
                evidence = _subject_inputs(self.conn, cid)
            else:
                row, store_id, text = loaded
                evidence = row, store_id, _effective_manifest_projects(text, row[4])
        row, store_id, projects = evidence
        contract = _subject_contract(cid, logical_vault_id, store_id, row, projects)
        if self._snapshot_subjects:
            self._manifest_evidence[cid] = evidence
            self._subject_contracts[key] = contract
        return contract

    def iter_subjects(self, cid, **selection) -> Iterator[CanonicalSubject]:
        return iter_subjects(
            self.conn, cid, self.logical_vault_id, include_sensitivity=self.include_sensitivity,
            contract=self.subject_contract(cid, self.logical_vault_id), **selection,
        )

    def field_plan(self, manifest):
        from .field_admission import resolve

        return resolve(self, manifest)

    def field_manifest(self, cid):
        connection.track_release_collection(self.conn, cid)
        row = self.conn.execute(
            "SELECT c.manifest_path,m.manifest_text,m.manifest_hash FROM collections c "
            "JOIN collection_manifests m ON c.collection_id=m.collection_id "
            "AND c.manifest_version=m.manifest_version WHERE c.collection_id=?", (cid,)).fetchone()
        if row is None:
            self.refuse()
        path, text, digest = row
        # Build authorization inputs without re-entering it; field_plan still decides disclosure.
        manifest = collections.parse_manifest_bytes(
            self.root, path, text.encode(), planning_values=PlanningValues(self.root, server_side=True)
        )
        if manifest.collection_id != cid or manifest.manifest_version.hash != digest:
            self.refuse()
        return manifest

    def field_rows(self, cid, rows, snapshot, *, check=lambda: None):
        """Read only admitted columns; public versions describe their released values.

        ``check`` runs between batches of rows and raises to stop the read.
        """
        from io import BytesIO

        from ..query_engine.selected_values import read_selected_tree
        from . import typed_storage

        plan = self.field_plan(self.field_manifest(cid))
        if plan.owner:
            return typed_storage.hydrate(self.conn, rows, check=check), snapshot
        layout = (typed_storage.require_layout(self.conn, cid)
                  if typed_storage.collection_encoding(self.conn, cid) != typed_storage.JSON_V1 else None)
        typed = {} if layout is None else typed_storage.selected_current_rows(
            self.conn, layout, [row["row_id"] for row in rows], plan.fields, max_bytes=256 * 1024, check=check)
        head = _json(cid)
        for index, row in enumerate(rows):
            if index % 256 == 0:
                check()  # a clock read per row would cost more than the decode it bounds
            if layout is None:
                values = read_selected_tree(BytesIO(row["values_json"].encode()), plan.fields,
                                            max_bytes=256 * 1024, check=lambda: None)
            else:
                values = typed.pop(row["row_id"])
            encoded = row["values_json"] = _json(values)
            row["body"] = ""
            # The bytes of `_json([cid, item_key, values])`, without encoding the values a second time.
            row["public_version"] = hashlib.sha256(
                f"[{head},{_json(row['item_key'])},{encoded}]".encode()).hexdigest()
        visible = hashlib.sha256(_json(sorted((row["item_key"], row["public_version"]) for row in rows)).encode()).hexdigest()
        return rows, visible

    @property
    def logical_vault_id(self) -> str:
        return self.context.logical_vault_id if isinstance(
            self.context, authorization_session_lifecycle.AuthorizationSessionContext
        ) else "unbound"

    def catalog(self, cid: str, *, refresh=False) -> tuple[CanonicalSubject, ...]:
        try:
            if refresh or cid not in self.catalogs:
                self.catalogs[cid] = tuple(_bound(subject, self.logical_vault_id)
                                           for subject in self.canonical_subjects(cid))
            catalog = self.catalogs[cid]
            self._load_grants()
            return catalog
        except (ValueError, TypeError, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()

    def canonical_subjects(self, cid: str) -> tuple[CanonicalSubject, ...]:
        """Immutable unbound bases; only named grants need a session binding."""
        state = self.cache.state(cid, full=True, include_sensitivity=self.include_sensitivity,
                                 contract_for=self.subject_contract)
        overlay = self.cache.overlay(
            cid, include_sensitivity=self.include_sensitivity, contract_for=self.subject_contract,
        )
        current = state.subjects
        if overlay:
            current = dict(current)
            for identity, subject in overlay.items():
                if subject is None:
                    current.pop(identity, None)
                else:
                    current[identity] = subject
        self._load_grants()
        return tuple(current.values())

    def _resolve(self, identity):
        if identity in self.points:
            subject = self.points[identity]
        else:
            subject = self.cache.point(identity, include_sensitivity=self.include_sensitivity,
                                       contract_for=self.subject_contract)
            subject = _bound(subject, self.logical_vault_id) if subject else None
            if getattr(self.cache, "retain_points", True):
                self.points[identity] = subject
        return self.membership(subject) if subject else None

    def released_manifests(self, collection_ids, *, store_id, limit: int):
        """Bound the selected declaration bytes and apply their release checks in this operation's snapshot."""
        from .. import request_budget

        found = {}
        self._load_grants()
        for subject, _, text, _ in manifest_catalogue(
            self, collection_ids, store_id=store_id, check=request_budget.checkpoint, text_limit=limit,
        ):
            cid = subject.collection_id
            connection.track_release_collection(self.conn, cid)
            decision = self.decision(subject, mutation=False)
            if decision.level < egress.LEVEL_FULL or decision.release_strip:
                self.refuse()
            if text is None:
                raise collections.CollectionError(collections.MANIFEST_READ_REFUSED, "the manifest exceeds the requested byte limit")
            manifest = collections.parse_manifest_bytes(
                self.root, subject.basis.identity, text.encode(), planning_values=PlanningValues(self.root, server_side=True),
            )
            declared = types.type_for_manifest(manifest)
            if (manifest.collection_id != cid or manifest.manifest_version.hash != subject.basis.manifest_hash
                    or (declared.name, declared.version) != (subject.basis.type_name, subject.basis.type_version)
                    or not self.holds_every_field(manifest)):
                self.refuse()
            found[cid] = manifest, text
        return found

    def _load_grants(self):
        if self.grants_loaded:
            return
        self.grants_loaded = True
        if self.authority is not None and not self.failed:
            try:
                matched = authority.active_session_grants_for_projection_resolver(
                    self.authority, context=self.context, audience=self.who.audience_id,
                    purpose=self.purpose, resolve=self._resolve,
                    policy_fingerprint=self.policy.fingerprint, now=self.now,
                )
                for identity, grant in matched:
                    self.grants.setdefault(identity, []).append(grant)
            except (ValueError, TypeError, sqlite3.Error,
                    authorization_session_lifecycle.AuthorizationSessionUnavailable):
                self.failed = True
        if self.failed:
            self.refuse()

    def membership(self, subject: CanonicalSubject) -> authority.SessionMembership:
        return authority.SessionMembership(subject.basis.identity, subject.basis.fingerprint,
                                           self.cache.scopes(subject, self.policy))

    def _decision_key(self, subject: CanonicalSubject, *, connector_identity: tuple | None = None):
        # No `mutation`: the write floor and the capture ceiling decide before the cache is read
        # (`_subject_decision`), and the cached `decide` result reads neither.
        return (_bound(subject, "unbound").basis, self.policy.fingerprint,
                self.who.audience_id, self.purpose,
                connector_boundary.cache_identity(self.root, self.who, self.policy)
                if connector_identity is None else connector_identity)

    def decision(self, subject: CanonicalSubject, *, session=True, mutation: bool | None = None) -> Decision:
        """Decide one subject; a hold is released no further than the existing item it would change (A8).

        Without the item's decision, a hold would show a withheld item's values to an audience
        that every selector of the item withholds it from. ``mutation`` decides for a read or a
        write instead of this operation's own kind.
        """
        decision = self._base_decision(subject, session=session, mutation=mutation)
        if decision.level == 0 or subject.basis.domain != "held":
            return decision
        try:
            contract = self.subject_contract(subject.collection_id, subject.basis.logical_vault_id)
            targets = held_targets(
                self.conn, subject, include_sensitivity=self.include_sensitivity,
                contract=contract,
            )
        except ValueError:
            targets = None
        return self._finish_held_decision(decision, targets, session=session, mutation=mutation)

    def _base_decision(self, subject, *, session=True, mutation=None, lineage=True):
        if subject.basis.domain == "held" and isinstance(subject.row_id, str):
            connection.track_release_held(self.conn, subject.collection_id, subject.row_id)
        if subject.basis.quarantined and not (raw_protection.is_owner(self.who)
                                               and raw_protection.has_unrestricted_access(self.root, self.who)):
            return Decision(0)
        return self._subject_decision(subject, session=session, mutation=mutation, lineage=lineage)

    def _finish_held_decision(self, decision, targets, *, session=True, mutation=None, check=None):
        if targets is None:
            # A hold whose item cannot be read could follow any item, so only the owner sees it.
            owner = raw_protection.is_owner(self.who) and raw_protection.has_unrestricted_access(self.root, self.who)
            return decision if owner else Decision(0)
        if not targets:
            return decision
        # A held whole log view is released as the log view is: only when every row it shows is.
        decisions = [decision]
        for index, target in enumerate(targets):
            if check is not None and index % 128 == 0:
                check()
            decisions.append(self._subject_decision(target, session=session, mutation=mutation))
        result = egress._meet_decisions(decisions)
        if check is not None:
            check()
        return result

    def _queued_held_decisions(self, cid, holds, *, session=True, record_visits, candidates=None):
        """Batch only holds with a nonzero base decision. Keep their independent proof states."""
        from .. import request_budget

        deadline, limit = record_visits
        decisions = {}
        visible = []
        for index, subject in enumerate(holds):
            if index % 128 == 0:
                request_budget.checkpoint()
            before = self.undecided
            base = self._base_decision(subject, session=session)
            decisions[subject.basis.identity] = base, before == self.undecided
            if base.level:
                visible.append(subject)
        candidates = {} if candidates is None else candidates
        missing = (subject for subject in visible if subject.row_id not in candidates)
        loaded = {held_id: _held_target_input(candidate)
                  for held_id, candidate in self._held_refresh_rows(cid, missing, record_visits)}
        loaded.update(candidates)
        keys = set()
        whole_log = False
        for subject in visible:
            view = loaded.get(subject.row_id)
            if view is None:
                continue
            key, shows_log = view
            if key is not None:
                keys.add(key)
            else:
                whole_log |= shows_log
        try:
            by_key, whole = _queued_retained_targets(
                self.conn, cid, keys, whole_log, record_visits,
                include_sensitivity=self.include_sensitivity,
                contract=self.subject_contract(cid, self.logical_vault_id),
            )
        except ValueError:
            by_key, whole = dict.fromkeys(keys), None
        whole_checked = False
        for subject in visible:
            view = loaded.get(subject.row_id, (None, False))
            if view is None:
                targets = None
            else:
                key, shows_log = view
                targets = by_key.get(key, ()) if key is not None else (whole if shows_log else ())
                if key is None and shows_log and whole:
                    # Reusing the scan still visits every retained row for another hold's decision.
                    if whole_checked:
                        deadline.charge_record_visits(len(whole), limit)
                    whole_checked = True
            identity = subject.basis.identity
            base, proved = decisions[identity]
            before = self.undecided
            decision = self._finish_held_decision(base, targets, session=session, check=request_budget.checkpoint)
            decisions[identity] = decision, proved and before == self.undecided
        return decisions

    def _subject_decision(self, subject: CanonicalSubject, *, session=True, mutation: bool | None = None,
                          lineage=True) -> Decision:
        basis = subject.basis
        path = basis.subject.path
        mutation = self.mutation if mutation is None else mutation
        if self.failed or self.policy.blocked or (not self.who.resolved and not self.policy.empty) or self.access_blocked:
            return Decision(0)
        active = self.grants.get(basis.identity, ()) if session else ()
        if lineage and basis.domain == "row" and self.include_sensitivity and not self._lineage_serves(subject):
            return Decision(0)
        try:
            inputs = path_inputs(self, subject, path, mutation=mutation)
            if not inputs.shown or (mutation and inputs.write_withheld):
                return Decision(0)
            granted = None
            if active:
                bound = _bound(subject, self.logical_vault_id).basis
                member = authority.SessionMembership(bound.identity, bound.fingerprint, inputs.scopes)
                granted = [policy.StandingGrant(grant.grant_id, "authorization-session", grant.scope_ids,
                                                grant.audience, grant.ceiling)
                           for grant in active if member in grant.membership]
            return self._scopes_decision(basis, inputs.scopes, mutation=mutation, capture=inputs.capture,
                                         key=lambda: self._decision_key(subject), granted=granted)
        except membership.ClassesUnproven:
            # Before UNDECIDED, which holds its base class.
            if basis.subject.sensitivity != () and not egress.caller_restricted(self.root, principal=self.who):
                # Nothing is withheld from this caller, so classes that the store cannot prove decide nothing: the
                # owner reads and writes a row whose lineage is pending or unreadable as before. A rule for the owner
                # still meets the classes that the row is known to hold beside an unknown one.
                known = () if membership.unproven_class_scopes(self.policy, self.who.audience_id) is None else tuple(
                    key for key in basis.subject.sensitivity or () if key != sensitivity_classes.UNKNOWN)
                proven = replace(basis.subject, sensitivity=known)
                return self._subject_decision(replace(subject, basis=replace(basis, subject=proven)),
                                              session=session, mutation=mutation)
            # Withheld for this operation only, as UNDECIDED: the row tick proves the classes soon.
            self.undecided += 1
            return Decision(0)
        except connector_boundary.UNDECIDED:
            # Withheld for this operation only: the input may read again on the next one.
            self.undecided += 1
            return Decision(0)

    def _lineage_serves(self, subject: CanonicalSubject) -> bool:
        """Whether stored lineage decides the row for this operation: not while a pending change may grow it.

        A filtering read refuses with the retry outcome while the vault's lineage is unsettled; a write withholds.
        """
        gate = self._lineage_gate()
        if self.mutation and gate.overlay.unsettled is not None:
            return not gate.filtering
        return gate.serves_row(subject.row_id, history=subject.history)

    def _lineage_gate(self):
        from ..vault_store import sensitivity_lineage

        if self._lineage is None:
            self._lineage = sensitivity_lineage.gate(self.conn, self.root)
        return self._lineage

    def _refuse_rows(self, cid, state, overlay, refused) -> None:
        """Refuse a write that rows of `cid` refuse. When row lineage alone refuses each of them, the refusal names
        that cause: `RowsUnassessed` when a row's classes are unknown, since no retry helps then, else `RowsUnproven`.
        Any other refusal is content-free.

        A store without lineage tables waits like one whose lineage is unsettled: a class policy compiles only in
        store mode, where the owner pass creates them, and a filtering read retries there too.
        """
        if not (refused and self.mutation and self.include_sensitivity):
            self.refuse()
        causes = set()
        for identity in refused:
            cause = self._lineage_cause(self._subject(cid, state, overlay, identity))
            if cause is None:
                self.refuse()
            causes.add(cause)
        if RowsUnassessed in causes:
            raise RowsUnassessed()
        raise RowsUnproven(self._lineage_gate().overlay.unsettled or "its rows wait for their lineage proof")

    def _lineage_cause(self, subject) -> type[RowRefusal] | None:
        """Why only row lineage refuses the row, or None when the classes it holds now would withhold it anyway.

        `RowsUnassessed`: its proven classes are unknown, and no recheck changes that. `RowsUnproven`: the store has
        yet to prove its classes, or a pending change may grow them. The proven classes stay the floor while a change
        is pending, since only a recheck shrinks them: a row that a proven class withholds refuses with the
        content-free outcome inside an unsettled window as outside it.
        """
        if subject is None or subject.basis.domain != "row":
            return None
        proven = subject.basis.subject.sensitivity
        if proven is not None and sensitivity_classes.UNKNOWN in proven:
            cause, held = RowsUnassessed, tuple(name for name in proven if name != sensitivity_classes.UNKNOWN)
        elif proven is not None and self._lineage_serves(subject):
            return None
        else:
            cause, held = RowsUnproven, proven or ()
        floor = replace(subject.basis.subject, sensitivity=held)
        subject = replace(subject, basis=replace(subject.basis, subject=floor))
        return cause if self._base_decision(subject, session=False, lineage=False).level >= 6 else None

    def _scopes_decision(self, basis, scope_ids, *, mutation=False, capture=None, key=None,
                         granted=None) -> Decision:
        """The decision for a subject with ``basis`` that lies in exactly ``scope_ids``, once its path inputs allow it.

        Every subject and every proof about many subjects is decided here: the connector's ceiling over the
        scopes, then the policy kernel under the subject's default audience with the standing grants.
        ``granted`` lists the session grants that name the subject, or is None when no session grant names
        it; only then is the decision kept under ``key()``, which is always read. Raises one of
        ``connector_boundary.UNDECIDED``.
        """
        ceiling = connector_boundary.decide_scopes(self.root, self.who, scope_ids, compiled=self.policy,
                                                   mutation=mutation, capture=capture, strict=True)
        if ceiling.level == 0:
            return ceiling
        memo = key() if key is not None else None
        if granted is None and memo is not None and memo in self.cache.decisions:
            return self.cache.decisions[memo]
        scope_ids, effective = subject_policy(basis, scope_ids, self.policy)
        decision = decide(scope_ids, audience=self.who.audience_id, purpose=self.purpose, policy=effective,
                          active_grants=[*self.policy.grants, *(granted or ())])
        if granted is None and memo is not None:
            self.cache.remember(self.cache.decisions, memo, decision, 65536)
        return decision

    def _release_dependency(self):
        from .. import layout  # a local name here is a collection layout in most of this module

        # A `root` vault reads a governance path selector through its registered areas, which no policy file holds.
        policy_identity = layout.fold_selector_identity(self.policy.fingerprint)
        lineage = self._lineage_gate() if self.include_sensitivity else None
        return (policy_identity, self.who.audience_id, self.who.resolved, self.purpose,
                self.access_fingerprint, self.access_blocked, tuple(sorted(self.tombstones)), self.mutation,
                connector_boundary.cache_identity(self.root, self.who, self.policy), lineage)

    def uniform_release(self) -> bool:
        """No row-varying policy, grant, exclusion, tombstone or session: one decision per path and audience."""
        return (self.policy.empty and not self.policy.scopes and not self.policy.rules
                and not self.policy.grants and not self.tombstones and not self.access["excluded"]
                and not (self.mutation and self.access["readonly"])
                and self.context is None and not self.failed)

    def permits_records_snapshot(self) -> bool:
        """Only an unrestricted owner can use this bounded uniform read."""
        return (not self.access_blocked and self.uniform_release()
                and (self.bounded_access
                     or access.publication_policy_exclusions(self.root) == (self.access_fingerprint, False))
                and egress.unrestricted_content_access(self.root, self.who))

    def summary_release(self, cid: str, *, check=None) -> SummaryRelease | None:
        """Decide a summary collection without a row-subject state; None for an items collection.

        Summary rows share the manifest's path, projects and declared
        audience. Unless a scope selects by identity, tag or class, a session
        grant names a row or a tombstone names one, a single row's decision is
        every row's, so time and memory stay independent of the row count.
        Otherwise one scan decides each set of rows decided alike, and refuses
        past ``MAX_SUMMARY_ROW_DECISIONS`` instead of answering partially.
        Held candidates keep their own view paths and are decided one by one.
        """
        memo = (cid, self.conn.total_changes)
        if memo in self.summary_memo:
            return self.summary_memo[memo]
        head = self.summary_manifest(cid)
        if head is None:
            return None
        return self._materialize_summary_release(cid, self._summary_policy_release(cid, head), memo, check=check)

    def summary_uniform(self, cid: str) -> bool:
        """Whether one decision releases every row of a summary collection whole, proven without visiting its rows.

        False for an items collection and wherever a policy can vary by row: the caller then decides
        each row it reads, which costs what it reads instead of the collection's row count.
        """
        return self.uniform_summary_snapshot(cid) is not None

    def uniform_summary_snapshot(self, cid: str) -> str | None:
        """Return the complete summary's snapshot if its release needs no row census."""
        selection = self._uniform_summary_release(cid)
        return selection.container if selection is not None else None

    def _uniform_summary_release(self, cid: str) -> _SummaryPolicyRelease | None:
        head = self.summary_manifest(cid)
        if head is not None:
            selection = self._summary_policy_release(cid, head)
            if selection.uniform_rows_complete and all(decision.level >= 6 for _s, decision in selection.held):
                return selection
        return None

    def _summary_held_subjects(self, cid, record_visits):
        contract = self.subject_contract(cid, self.logical_vault_id)
        if record_visits is not None:
            yield from _queued_held_subjects(
                self.conn, cid, self.logical_vault_id, record_visits, contract=contract,
            )
            return
        for (held_id,) in self.conn.execute(
                "SELECT held_id FROM held_candidates WHERE collection_id=? ORDER BY held_id", (cid,)).fetchall():
            yield from iter_subjects(self.conn, cid, self.logical_vault_id,
                                     identity=held_identity(cid, held_id), contract=contract)

    def admits_all_native_summary_rows(self, manifest, contract, *, check, row_metadata: bool) -> bool:
        """Prove a native summary's committed row admission without reading any of its rows or holds.

        It runs the reporting proof (`_summary_row_variation`, `_every_placement_released`) on a
        synthetic row in place of the first committed one, so an empty collection proves alike.
        ``row_metadata`` is this collection's answer from `collections_declaring_row_metadata`.
        """
        if (manifest.view_mode != "summary" or manifest.derived or manifest.storage.strategy != collections.SQLITE_STORAGE
                or self.context is not None or self.failed or self.policy.blocked or self.mutation
                or self.include_sensitivity):
            return False  # A write checks capture membership, and a class policy needs each row's lineage.
        path, _source, _layout, mode, metadata, declaration, make = contract[:7]
        if mode != "summary" or path != manifest.path:
            return False
        cid = manifest.collection_id
        prefix = row_prefix(declaration.item_type, cid)
        # Rows carry tags and classes only from declared fields; `_summary_row_variation` treats any
        # such selector as varying when some manifest version declared one, so the sample omits them.
        sample = make(prefix, 0, path, declaration.item_type,
                      _json({"projects": metadata["projects"], "tags": [], "classes": []}), 1, "", "row")
        if self.decision(sample, session=False, mutation=False).level < egress.LEVEL_FULL:
            return False
        check()
        varying, named = self._summary_row_variation(cid, prefix, row_metadata=row_metadata)
        return not named and (not varying or self._every_placement_released(sample, varying))

    def collections_declaring_row_metadata(self, cids: Iterable[str]) -> frozenset[str]:
        """Those of ``cids`` where some manifest version declared a ``tags`` or ``classes`` field.

        Only such rows can carry tags or classes (``row_metadata``). One statement answers every
        collection, and none runs while no scope selects by tag or class.
        """
        if not any(scope.tags or scope.classes or scope.exclude_tags or scope.exclude_classes
                   for scope in self.policy.scopes.values()):
            return frozenset()
        return frozenset(cid for (cid,) in self.conn.execute(
            "SELECT DISTINCT collection_id FROM collection_manifests WHERE collection_id IN "
            "(SELECT value FROM json_each(?)) AND (json_type(schema_json,'$.fields.tags') IS NOT NULL "
            "OR json_type(schema_json,'$.fields.classes') IS NOT NULL)", (_json(sorted(set(cids))),)))

    def _summary_row_variation(self, cid: str, prefix: str, *, row_metadata: bool | None = None,
                               ) -> tuple[tuple[str, ...], bool]:
        """Every decision input that can tell one summary row from another.

        The varying scopes, and whether a grant or tombstone names rows of this collection. Reporting
        and title lookup both read row admission from this one list.
        """
        named = (any(_row_rest(identity, prefix) is not None for identity in self.grants)
                 or any(cid in tombstone.casefold() for tombstone in self.tombstones))
        return self._summary_varying_scopes(cid, prefix, row_metadata=row_metadata), named

    def _summary_policy_release(self, cid, head):
        """Share row variation, held decisions and representative admission with reporting."""
        manifest, decision = head
        if decision.level < 6:
            self.refuse()
        generation, audit_head, declaration, builtin = self.conn.execute(
            "SELECT c.generation,c.audit_head,t.declaration_json,ct.builtin FROM collections c "
            "JOIN collection_type_versions t ON t.name=c.type_name AND t.version=c.type_version "
            "JOIN collection_types ct ON ct.name=c.type_name WHERE c.collection_id=?", (cid,),
        ).fetchone()
        item_type = types.parse_declaration(json.loads(declaration), builtin=bool(builtin)).item_type
        record_visits = _queued_record_visits()
        try:
            held_subjects = self._summary_held_subjects(cid, record_visits)
            if record_visits is None:
                held = tuple((subject, self.decision(subject)) for subject in held_subjects)
            else:
                held_subjects = tuple(held_subjects)
                decisions = self._queued_held_decisions(
                    cid, held_subjects, record_visits=record_visits)
                held = tuple((subject, decisions[subject.basis.identity][0])
                             for subject in held_subjects)
        except collections.CollectionError:
            raise  # a refusal or a stale release, which is a ValueError too
        except ValueError:
            # A held row whose stored metadata cannot be read is refused, as `catalog` refuses one.
            self.refuse()
        container = tokens.container_hash(cid, generation, audit_head)
        prefix = row_prefix(item_type, cid)
        varying, named = self._summary_row_variation(cid, prefix)
        varies = bool(varying) or named
        derived = self.conn.execute("SELECT derived FROM collections WHERE collection_id=?", (cid,)).fetchone()[0]
        derived_rows = None
        uniform_rows_complete = None
        if derived:
            # A derived collection's rows are outside the store and carry no row metadata, so its
            # release is collection-uniform: one representative row decides every logged row.
            if varies:
                raise collections.CollectionError(
                    RELEASE_LIMIT, "a derived collection's rows are released whole or not at all",
                    {"max_row_decisions": 0})
            derived_rows = self.conn.execute("SELECT COALESCE(MAX(row_count_after),0) FROM import_members "
                                             "WHERE collection_id=? AND seq=(SELECT MAX(seq) FROM import_members "
                                             "WHERE collection_id=?)", (cid, cid)).fetchone()[0]
            row = replace(manifest.basis, identity=prefix + "derived", version=1, payload_hash="", domain="row",
                          subject=replace(manifest.basis.subject, refs=(prefix + "derived",), tags=(),
                                          types=(item_type.lower(),), classes=()))
            admitted = self.decision(replace(manifest, row_id=0, basis=row)).level >= 6
            uniform_rows_complete = admitted or derived_rows == 0
        elif not varies:
            first = self.conn.execute("SELECT item_key FROM items WHERE collection_id=? ORDER BY row_id LIMIT 1",
                                      (cid,)).fetchone()
            uniform_rows_complete = first is None
            if first is not None:
                sample = next(self.iter_subjects(cid, identity=prefix + first[0]))
                uniform_rows_complete = self.decision(sample).level >= 6
        elif not named and self._released_in_any_scopes(cid, prefix, varying):
            uniform_rows_complete = True
        connection.track_release_held(self.conn, cid)
        return _SummaryPolicyRelease(manifest, decision, prefix, held, container,
                                     uniform_rows_complete, derived_rows)

    def _materialize_summary_release(self, cid, selection, memo, *, check=None):
        from ..query_engine import runtime

        # A summary counts every row it visits, including on the ordinary snapshot route. A release that varies by row
        # visits each row again for its decision. That pass, and the read that returns the rows, reuse the count, so
        # the read pays one visit for each row (design D11).
        query = runtime.records_deadline()
        if selection.derived_rows is not None:
            rows = selection.derived_rows
        elif query is None:
            rows = self.conn.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (cid,)).fetchone()[0]
        else:
            limit = runtime.PROFILES["records"]["max_row_visits"]
            rows = self.conn.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)",
                (cid, query.remaining_record_visits(limit) + 1),
            ).fetchone()[0]
            query.charge_record_visits(rows, limit)
            query.summary_rows[cid] = rows
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        visible = hashlib.sha256(b"exomem.collection-summary-visible.v1\0" + selection.manifest.basis.fingerprint.encode())
        row_ids = None
        if selection.uniform_rows_complete is not None:
            released = rows if selection.uniform_rows_complete else 0
        else:
            admitted = self.released_versions(cid, visit=self._bounded_visits(check))
            released = len(admitted)
            row_ids = frozenset(row_id for row_id, _version in admitted)
            visible.update("".join(f"{row_id}:{version}\n" for row_id, version in admitted).encode())
        if released == rows:
            visible.update(selection.container.encode())
        release = SummaryRelease(selection.manifest, selection.decision, selection.row_prefix,
                                 rows, released, selection.held, "", row_ids)
        release = replace(release, snapshot=selection.container if release.complete else visible.hexdigest())
        self.summary_memo = {memo: release}
        return release

    def _summary_complete(self, cid, head):
        """Admission needs complete access, not a count of every unchanged row."""
        memo = (cid, self.conn.total_changes)
        if memo in self.summary_memo:
            return self.summary_memo[memo].complete
        selection = self._summary_policy_release(cid, head)
        held_released = all(decision.level >= 6 for _subject, decision in selection.held)
        if selection.uniform_rows_complete is not None:
            return selection.uniform_rows_complete and held_released
        # The first withheld row answers. The store's own passes ask this again after each commit, so a count of
        # every row here would hold the store thread for the whole collection each time.
        complete = held_released and all(
            released for _row, released in self._decided_rows(cid, visit=self._bounded_visits()))
        if not complete and self.conn.execute(
            "SELECT 1 FROM items WHERE collection_id=? LIMIT 1 OFFSET ?", (cid, MAX_SUMMARY_ROW_DECISIONS),
        ).fetchone() is not None:
            raise self._summary_past_bound()  # Its caller must not read a bounded refusal as a missing collection.
        return complete

    @staticmethod
    def _summary_past_bound() -> collections.CollectionError:
        return collections.CollectionError(
            RELEASE_LIMIT, "summary rows vary by row-level policy past the bound",
            {"max_row_decisions": MAX_SUMMARY_ROW_DECISIONS})

    @classmethod
    def _bounded_visits(cls, check: Callable[[], None] | None = None) -> Callable[[], None]:
        """A visit of one row whose policy can vary by row: SQLite's progress handler cannot bound these visits."""
        visited = 0

        def visit():
            nonlocal visited
            if check is not None:
                check()
            visited += 1
            if visited > MAX_SUMMARY_ROW_DECISIONS:
                raise cls._summary_past_bound()

        return visit

    def _summary_varying_scopes(self, cid: str, prefix: str, *, row_metadata: bool | None = None) -> tuple[str, ...]:
        """The configured scopes that can select some summary rows and not others.

        Rows share the manifest's path, projects and type. They differ only by
        their own ref, and by tags or classes taken from a declared ``tags`` or
        ``classes`` field (``row_metadata``), so a tag or class selector varies
        only where some manifest version of this collection declared one. A caller that read that
        for many collections at once passes it as ``row_metadata``.
        """
        scopes = self.policy.scopes
        varying = {scope_id for scope_id, scope in scopes.items()
                   if any(_row_rest(ref, prefix) is not None for ref in (*scope.refs, *scope.exclude_refs))}
        selecting = {scope_id for scope_id, scope in scopes.items()
                     if scope.tags or scope.classes or scope.exclude_tags or scope.exclude_classes}
        if selecting - varying and (cid in self.collections_declaring_row_metadata((cid,))
                                    if row_metadata is None else row_metadata):
            varying |= selecting
        # A stored row inherits classes through its links and sources, which no declared field shows. A derived
        # collection's rows cite nothing and hold the manifest's floor, so its class scopes place every row alike.
        if self.policy.class_scope_ids and not self.conn.execute(
                "SELECT derived FROM collections WHERE collection_id=?", (cid,)).fetchone()[0]:
            varying |= self.policy.class_scope_ids
        return tuple(sorted(varying))

    def _released_in_any_scopes(self, cid: str, prefix: str, varying: tuple[str, ...]) -> bool:
        """Whether this reader may read every summary row however the ``varying`` scopes place it.

        A row's decision reads its scopes only through the meet of each scope's own decision and the
        connector's denial of any of them; every other input is the same for every row. A meet of
        released decisions is released unless their options differ, which lowers it, so a scope whose
        own decision carries an option makes this proof fail. A row lies in the first row's scopes that
        no row varies, in varying ones, or in the residual scope alone. So when the first row is
        released, and each of those scopes alone and a row in no scope are released with no option,
        every row is. A rule that names a row for another audience then costs this reader no row
        decision. A write ceiling or a capture folder reads a row's scopes as a whole, so a write is
        decided this way only where neither applies.
        """
        if self.include_sensitivity and egress.caller_restricted(self.root, principal=self.who):
            # A class policy withholds a row with unproven classes from a restricted reader, whatever its scopes.
            return False
        first = self.conn.execute("SELECT item_key FROM items WHERE collection_id=? ORDER BY row_id LIMIT 1",
                                  (cid,)).fetchone()
        if first is None:
            return True
        sample = next(self.iter_subjects(cid, identity=prefix + first[0]))
        if self.mutation and not connector_boundary.write_follows_read(
                self.root, self.who, sample.basis.subject.path, self.policy):
            return False
        if self.include_sensitivity:
            # Every class scope is a varying one, which the placements try, so the row's own classes prove nothing more.
            sample = replace(sample, basis=replace(
                sample.basis, subject=replace(sample.basis.subject, sensitivity=())))
        return self.decision(sample).level >= 6 and self._every_placement_released(sample, varying)

    def _every_placement_released(self, sample, varying: tuple[str, ...]) -> bool:
        """Whether a row decided like ``sample`` is released in each scope placement that ``varying`` allows.

        Callers decide only reads, and writes that are decided as reads are (`connector_boundary.write_follows_read`).
        """
        residual = self.policy.residual_scope_id
        try:
            placed = self.cache.scopes(sample, self.policy)
        except membership.MembershipUnresolved:
            return False  # an unproven sample proves nothing about the rows; each is decided by itself
        alone = sorted({*placed, *varying, *((residual,) if residual else ())})
        return all(self._scopes_released(sample.basis, scope_ids)
                   for scope_ids in ((), *((scope_id,) for scope_id in alone)))

    def _scopes_released(self, basis, scope_ids: tuple[str, ...]) -> bool:
        """Whether a read of a subject with ``basis`` in exactly ``scope_ids`` is released with no option to meet."""
        try:
            decision = self._scopes_decision(basis, scope_ids)
        except connector_boundary.UNDECIDED:
            return False
        return decision.level >= 6 and not decision.option_values and not decision.option_ambiguities

    def released_rows(self, cid: str, row_ids: Iterable[int]) -> set[int]:
        """The rows of ``row_ids`` that this operation releases, with one decision for each set of rows decided alike.

        A decision reads a row through its subject: its policy path, its projects, tags and classes, and
        its ref. A scope reads the ref only as a member of its ``refs`` or ``exclude_refs``, and a tombstone
        only as an exact value. A read reads an items-mode row's own view file only through the tests that
        `_path_tests` keeps, so view files equal in those are one input. Rows equal in those inputs are
        decided alike, so the first of them decides the rest; a row whose subject cannot be built is
        withheld, and so is each row equal to it. A session grant binds a row's own version, so a row that
        one names is decided alone.
        """
        return {row[0] for row, released in self._decided_rows(cid, row_ids=row_ids, withhold_unreadable=True)
                if released}

    def released_versions(self, cid: str, *, visit: Callable[[], None]) -> list[tuple[int, int]]:
        """Every current row of ``cid`` that this operation releases, as its id and version, in row order.

        It decides as `released_rows` does, but a row whose subject cannot be built raises: a reader of the
        whole collection refuses it rather than answer without that row. ``visit`` runs once for each row
        and raises to stop the read.
        """
        return sorted((row[0], row[2]) for row, released in self._decided_rows(cid, visit=visit) if released)

    def _decided_rows(self, cid: str, *, row_ids: Iterable[int] | None = None, visit: Callable[[], None] = lambda: None,
                      withhold_unreadable: bool = False) -> Iterator[tuple[tuple, bool]]:
        """The `_row_columns` of each current row of ``cid``, or of ``row_ids``, and whether it is released.

        `released_rows` says which inputs decide a row; the first row with some inputs decides the rest.
        """
        from ..vault_store.sensitivity_lineage import row_key

        self._load_grants()
        contract = self.subject_contract(cid, self.logical_vault_id)
        prefix = row_prefix(contract[5].item_type, cid)
        lists = self._ref_lists()
        # Only a tombstone that holds the collection's id can name one of its rows.
        tombstones = self.tombstones if any(cid in t for t in self.tombstones) else ()
        # A write also reads the path's write floor and capture folder, so it keeps each file apart.
        folder = None if self.mutation else _items_folder(contract)
        tests = () if folder is None else self._path_tests(folder)
        columns = _row_columns(self.conn, include_sensitivity=self.include_sensitivity)
        withheld = frozenset()
        if self.include_sensitivity:
            gate = self._lineage_gate()
            if gate.filtering:
                withheld = gate.overlay.withheld
        chosen, args = "", (cid,)
        if row_ids is not None:
            chosen, args = " AND row_id IN (SELECT value FROM json_each(?))", (cid, json.dumps(sorted(set(row_ids))))
        decided: dict[tuple, bool] = {}
        shared = shared_row_path(contract)
        with closing(self.conn.execute(
                f"SELECT {columns} FROM items WHERE collection_id=?{chosen}", args)) as cursor:
            for row in cursor:
                visit()
                ref = prefix + row[1]
                path = row[4] if shared is None else shared
                place = tuple(test(path) for test in tests) if folder is not None and _below(folder, path) else path
                # PageContext._shows keeps named rows apart. Here equal memberships can share a decision.
                named = row_mentions(ref, lists, tombstones)
                # The row's proven classes (`row[6]`) are an input too: rows equal in metadata may inherit apart.
                # The overlay can withhold one row while its peers still hold the same stored classes.
                pending = bool(withheld) and row_key(row[0]) in withheld
                inputs = (place, row[5], row[6], pending, named,
                          row[0] if ref in self.grants else None)
                if inputs not in decided:
                    try:
                        decided[inputs] = self.decision(_row_subject(cid, contract, row)).level >= 6
                    except (ValueError, TypeError):
                        if not withhold_unreadable:
                            raise
                        decided[inputs] = False
                yield row, decided[inputs]

    def row_filter(self, cid: str) -> RowFilter | None:
        """The rows of a collection that this read releases, decided once per kind of row, or None.

        A summary's or a log's rows share their policy path, and so do an items-mode collection's view
        files when no test of `_path_tests` can tell them apart, so a row's decision reads only its
        ``governance_json`` and its ref (`released_rows`). A row that no scope list names is decided as
        every such row with equal metadata is, and the rows that a list names are decided in their own
        groups. A collection whose rows a grant or a tombstone names, whose view files a test tells apart
        or lie outside its folder, or whose rows carry more than MAX_FILTER_METADATA metadata values,
        answers None, and so does a write.
        """
        if self.mutation or self.policy.class_scope_ids:
            # A class scope reads a row's inherited classes, which rows equal in `governance_json` need not share.
            return None
        self._load_grants()
        contract = self.subject_contract(cid, self.logical_vault_id)
        folder = _items_folder(contract)
        if folder is not None and self._path_tests(folder):
            return None  # a selector tells the view files apart, so `released_rows` groups each row by them
        prefix = row_prefix(contract[5].item_type, cid)
        if (any(_row_rest(identity, prefix) is not None for identity in self.grants)
                or any(cid in tombstone for tombstone in self.tombstones)):
            return None
        keys = sorted({rest for ref in self._ref_lists()
                       if (rest := _row_rest(ref, prefix)) is not None})
        named = [row_id for (row_id,) in self.conn.execute(
            "SELECT row_id FROM items WHERE collection_id=? AND item_key IN (SELECT value FROM json_each(?))",
            (cid, json.dumps(keys)))]
        # The representative of a metadata value decides every row with it only when each one's view
        # file lies below the folder, which the same scan proves.
        outside, below = ("0", ()) if folder is None else (f"max(NOT {_BELOW_SQL})", (len(folder), folder))
        kinds = self.conn.execute(
            f"SELECT governance_json, min(row_id), {outside} FROM items WHERE collection_id=? "
            "AND row_id NOT IN (SELECT value FROM json_each(?)) GROUP BY governance_json LIMIT ?",
            (*below, cid, json.dumps(named), MAX_FILTER_METADATA + 1)).fetchall()
        if len(kinds) > MAX_FILTER_METADATA or any(stray for *_, stray in kinds):
            return None
        released = self.released_rows(cid, [*named, *(row_id for _, row_id, _ in kinds)])
        return RowFilter(frozenset(released.intersection(named)), frozenset(named),
                         frozenset(raw for raw, row_id, _ in kinds if row_id in released), len(named) + len(kinds))

    def _path_tests(self, folder: str) -> tuple[Callable[[str], bool], ...]:
        """The tests of a path that a read of a file below ``folder`` reads and that two such files may answer apart.

        A read reads a file's path through its content floor (a tombstone or an access exclusion) and
        through each scope's path selectors and path-form refs. One that holds for every file below the
        folder, or for none, answers each alike, so only the rest need a test. With no test, every file
        below the folder is placed in policy alike (`_below`).
        """
        if folder not in self._folder_tests:
            tests: list[Callable[[str], bool]] = []
            if (lifecycle.tombstoned_below(self.tombstones, folder) is None
                    or access.matches_below(self.access["excluded"], folder) is None):
                tests.append(lambda path: content_available(path, None, self.access, self.access_blocked,
                                                            self.tombstones))
            for scope in self.policy.scopes.values():
                for patterns in (scope.paths, scope.exclude_paths):
                    if patterns and membership.path_selector_below(patterns, folder) is None:
                        tests.append(partial(membership.path_selector_matches, patterns))
                for values in (scope.refs, scope.exclude_refs):
                    if values and membership.ref_selector_below(values, folder) is None:
                        tests.append(partial(membership.ref_selector_matches, values))
            self._folder_tests[folder] = tuple(tests)
        return self._folder_tests[folder]

    def _ref_lists(self) -> dict[str, tuple[int, ...]]:
        if self._scope_ref_lists is None:
            self._scope_ref_lists = row_ref_lists(self.policy)
        return self._scope_ref_lists

    def _manifest_memo_key(self, cid: str) -> tuple[str, int]:
        # A non-mutation operation can still run on a connection that writes.
        return cid, self.conn.total_changes

    def prime_manifest_subjects(self, ids: tuple[str, ...], *, store_id: str, check) -> None:
        """Fill the read snapshot's memo for one page. Each caller still decides each subject."""
        if self.mutation:
            return
        try:
            self._load_grants()
            with closing(manifest_catalogue(self, ids, store_id=store_id, check=check)) as subjects:
                for subject, _contract, _text, _scheme in subjects:
                    self.manifest_subjects[self._manifest_memo_key(subject.collection_id)] = subject
        except (collections.CollectionError, sqlite3.Error, TypeError, ValueError,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            # A damaged declaration or an ended session must not replace the refusal each point read decides.
            return

    def manifest_subject(self, cid: str) -> CanonicalSubject:
        """The collection's manifest subject, from one point read per read operation.

        A read operation is one SQLite snapshot, so the subject cannot change under it. A mutation
        can edit the manifest, so it reads the subject each time.
        """
        connection.track_release_collection(self.conn, cid)
        memo = self._manifest_memo_key(cid)
        if memo in self.manifest_subjects:
            return self.manifest_subjects[memo]
        try:
            contract = self.subject_contract(cid, self.logical_vault_id)
            path, _, _, _, _, _, make, metadata, version, digest = contract
            subject = make(path, None, path, "collection", metadata, version, digest, "manifest")
            self._load_grants()
        except (ValueError, TypeError, StopIteration, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()
        if not self.mutation:
            self.manifest_subjects[memo] = subject
        return subject

    def summary_manifest(self, cid: str) -> tuple[CanonicalSubject, Decision] | None:
        """A summary collection's manifest subject and decision from one point read; None for items."""
        if self.conn.execute(
                "SELECT 1 FROM collections WHERE collection_id=? AND view_mode='summary'", (cid,)).fetchone() is None:
            return None
        manifest = self.manifest_subject(cid)
        return manifest, self.decision(manifest)

    def _held_refresh_rows(self, cid, subjects, record_visits):
        from .. import request_budget

        if record_visits is None:
            yield from self.conn.execute(
                "SELECT held_id,candidate_json FROM held_candidates WHERE collection_id=?", (cid,),
            )
            return
        deadline, limit = record_visits
        ids = [subject.row_id for subject in subjects if isinstance(subject.row_id, str)]
        deadline.charge_record_visits(len(ids), limit)
        for offset in range(0, len(ids), 128):
            request_budget.checkpoint()
            batch = ids[offset:offset + 128]
            placeholders = ",".join("?" for _ in batch)
            yield from self.conn.execute(
                f"SELECT held_id,candidate_json FROM held_candidates "  # noqa: S608 - bound keys and fixed schema
                f"WHERE collection_id=? AND held_id IN ({placeholders})", (cid, *batch),
            )

    def _release_selection(self, cid: str, *, full=False, record_visits=None):
        """Reuse base policy work, then overlay this operation's fresh grants."""
        if record_visits is None:
            record_visits = _queued_record_visits()
        state = self.cache.state(cid, full=full, record_visits=record_visits,
                                 include_sensitivity=self.include_sensitivity,
                                 contract_for=self.subject_contract)
        self._load_grants()
        dependency = self._release_dependency()
        if dependency not in state.summaries and not state.complete:
            state = self.cache.state(cid, full=True, record_visits=record_visits,
                                     include_sensitivity=self.include_sensitivity)
        manifest = _bound(state.subjects[state.epoch[0]], self.logical_vault_id)
        manifest_decision = self.decision(manifest)
        if manifest_decision.level < 6:
            self.refuse_manifest(manifest)
        summary = state.summaries.get(dependency)
        if summary is None:
            undecided = self.undecided
            held = (self._queued_held_decisions(
                cid, (subject for subject in state.subjects.values() if subject.basis.domain == "held"),
                session=False, record_visits=record_visits,
            ) if record_visits is not None else {})
            denied = {identity for identity, subject in state.subjects.items()
                      if subject.row_id is not None and (held[identity][0] if identity in held
                                                         else self.decision(subject, session=False)).level < 6}
            summary = denied, {}
            # A denial that an unreadable connector input decided would outlive the input's repair.
            if self.undecided == undecided:
                self.cache.remember(state.summaries, dependency, summary, 16)
        denied, dirty = summary
        changed = {identity.rsplit("/", 1)[-1] for identity, subject in dirty.items()
                   if subject is not None and isinstance(subject.row_id, int)}
        candidates = {}
        if changed:
            # An item changes without its holds, whose decisions follow it, so they are decided again.
            for held_id, candidate in self._held_refresh_rows(cid, state.subjects.values(), record_visits):
                target = _held_target_input(candidate)
                if record_visits is not None:
                    candidates[held_id] = target
                if target is None:
                    continue  # An unreadable hold follows no item; its decision cannot change with one.
                key, shows_log = target
                identity = held_identity(cid, held_id)
                if (key in changed or shows_log) and identity in state.subjects:
                    dirty.setdefault(identity, state.subjects[identity])
        held = (self._queued_held_decisions(
            cid, (subject for subject in dirty.values() if subject is not None and subject.basis.domain == "held"),
            session=False, record_visits=record_visits, candidates=candidates,
        ) if record_visits is not None else {})
        for identity, subject in list(dirty.items()):
            undecided = self.undecided
            if identity in held:
                decision, proved = held[identity]
            else:
                decision = self.decision(subject, session=False) if subject is not None else None
                proved = self.undecided == undecided
            if decision is not None and decision.level < 6:
                denied.add(identity)
            else:
                denied.discard(identity)
            if proved:  # Else it stays dirty, so the next selection decides it again.
                del dirty[identity]
        connection.track_release_held(self.conn, cid)
        overlay = self.cache.overlay(
            cid, include_sensitivity=self.include_sensitivity, contract_for=self.subject_contract,
        )
        return state, denied, overlay, manifest, manifest_decision

    def _subject(self, cid, state, overlay, identity):
        """A grant-named subject of this collection, from the overlay, the state or the store."""
        if identity in overlay or identity in state.subjects or state.complete:
            return overlay.get(identity, state.subjects.get(identity))
        subject = self.cache.point(identity, include_sensitivity=self.include_sensitivity,
                                   contract_for=self.subject_contract)
        return subject if subject is not None and subject.collection_id == cid else None

    def holds_every_field(self, manifest) -> bool:
        """Whether this caller's field plan admits every field of ``manifest``, the full stored manifest."""
        return self.field_plan(manifest).holds_every_field(manifest)

    def reads_whole_row(self, cid: str, subject: CanonicalSubject | None) -> bool:
        """Whether this caller reads the row ``subject`` of ``cid`` whole: at full disclosure, every field.

        A row's body, its history and its file view can carry what any field holds, so only such a
        reader gets them; a reader of some fields gets the query's released projection instead.
        """
        return subject is not None and subject.row_id in self.whole_rows(cid, (subject,))

    def whole_rows(self, cid: str, subjects: Iterable[CanonicalSubject]) -> set[int | str | None]:
        """The row ids among ``subjects`` that this caller reads whole (`reads_whole_row`), with the fields decided
        once for all of them."""
        full = {subject.row_id for subject in subjects if self.decision(subject).level >= egress.LEVEL_FULL}
        return full if full and self.holds_every_field(self.field_manifest(cid)) else set()

    def require_complete_fields(self, cid: str) -> None:
        # Partial field readers cannot guard full-state writes; a false refusal costs them a retry by the owner.
        if not self.holds_every_field(self.field_manifest(cid)):
            self.refuse()

    def require_collection(self, cid: str, *, complete: bool = True, refresh=False) -> tuple[CanonicalSubject, ...]:
        if refresh:
            self._lineage = None  # The publication may have derived rows since the operation's first proof.
        if complete and self.mutation:
            self.require_complete_fields(cid)
        try:
            head = self.summary_manifest(cid)
            if head is not None and head[1].level >= 6:
                if complete and not self._summary_complete(cid, head):
                    self.refuse()
                return ()
        except collections.CollectionError as error:
            _pass_release_limit(error)
            self.refuse()
        except (ValueError, TypeError, StopIteration, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()
        if head is not None:  # Its manifest is withheld from this caller.
            self.refuse_manifest(head[0])
        if not complete:
            from ..query_engine.runtime import records_deadline

            if records_deadline() is not None:
                # Admit the manifest by point read. The adapter pays for the catalog when it reads rows,
                # under the Records row-visit allowance (design D11).
                manifest = self.manifest_subject(cid)
                if self.decision(manifest).level < 6:
                    self.refuse()
                return (manifest,)
        if complete:
            try:
                state, denied, overlay, _manifest, _decision = self._release_selection(cid)
                count = len(denied)
                refused = set(denied)  # the rows that `count` counts, for the cause of a refusal
                for identity, subject in overlay.items():
                    count -= identity in denied
                    refused.discard(identity)
                    if subject is not None and self.decision(subject, session=False).level < 6:
                        count += 1
                        refused.add(identity)
                # Session authority is fresh and can alter only its named subjects.
                for identity in self.grants:
                    subject = self._subject(cid, state, overlay, identity)
                    if subject is None or subject.row_id is None:
                        continue
                    subject = _bound(subject, self.logical_vault_id)
                    granted, base = self.decision(subject).level < 6, self.decision(subject, session=False).level < 6
                    count += granted - base
                    if granted and not base:
                        refused.add(identity)
                    elif base and not granted:
                        refused.discard(identity)
                if count:
                    # The refusal names no row and no class. Only one whose rows all wait for their lineage proof says
                    # that much, so the writer can give the retry outcome (design D4).
                    self._refuse_rows(cid, state, overlay, refused)
                return ()
            except RowRefusal:
                raise
            except collections.CollectionError as error:
                if error.code == CONNECTOR_LIMITED:  # The manifest, which `_release_selection` withholds.
                    raise
                self.refuse()
            except (ValueError, TypeError, sqlite3.Error,
                    authorization_session_lifecycle.AuthorizationSessionUnavailable):
                self.refuse()
        catalog = self.catalog(cid, refresh=refresh)
        required = catalog if complete else catalog[:1]
        if any(self.decision(subject).level < 6 for subject in required):
            self.refuse()
        return catalog

    def released_subjects(self, cid: str, *, record_visits=None) -> tuple[CanonicalSubject, ...]:
        """Current released identities, without loading payloads or rebinding every row."""
        try:
            state, denied, overlay, _manifest, _decision = self._release_selection(
                cid, full=True, record_visits=record_visits,
            )
            return self._released_subjects(state, denied, overlay)[1]
        except (ValueError, TypeError, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()

    def _released_subjects(self, state, base_denied, overlay, grant_decisions=None):
        denied = base_denied
        if overlay or self.grants:
            denied = set(base_denied)
            for identity, subject in overlay.items():
                if subject is not None and self.decision(subject, session=False).level < 6:
                    denied.add(identity)
                else:
                    denied.discard(identity)
            for identity in self.grants:
                subject = overlay.get(identity, state.subjects.get(identity))
                if subject is not None and subject.row_id is not None:
                    decision = self.decision(subject)
                    if grant_decisions is not None:
                        grant_decisions[identity] = decision
                    if decision.level < 6:
                        denied.add(identity)
                    else:
                        denied.discard(identity)
        current = state.subjects
        if overlay:
            current = dict(current)
            for identity, subject in overlay.items():
                if subject is None:
                    current.pop(identity, None)
                else:
                    current[identity] = subject
        return current, tuple(subject for identity, subject in current.items()
                              if subject.row_id is not None and identity not in denied)

    def inspection_basis(self, cid: str):
        """Pure base-profile inputs, never this operation's grant overlay."""
        state, _denied, overlay, _manifest, _decision = self._release_selection(cid)
        # Inspection reuse is deliberately disabled while proposed SQL is live.
        if overlay or self.cache.pending is not None or self.cache.unmanaged:
            return None
        return state.epoch, self._release_dependency()

    def inspection_selection(self, cid: str, *, notices=False) -> _ReleaseSelection:
        try:
            release = self.summary_release(cid)
            if release is not None:
                catalog = (release.manifest, *(subject for subject, _decision in release.held))
                released = tuple(subject for subject, decision in release.held if decision.level >= 6)
                return _ReleaseSelection(
                    catalog, released, release.manifest, None, {}, release.snapshot, released,
                    (release.decision, *(decision for _subject, decision in release.held)) if notices else None,
                )
            state, denied, overlay, manifest, manifest_decision = self._release_selection(cid, full=True)
            grant_decisions = {}
            current, released = self._released_subjects(state, denied, overlay, grant_decisions)
            catalog = tuple(current.values())
            reusable = not overlay and self.cache.pending is None and not self.cache.unmanaged
            basis = (state.epoch, self._release_dependency()) if reusable else None
            notice_decisions = None
            if notices:
                decisions = []
                connector_identity = None
                for subject in catalog:
                    identity = subject.basis.identity
                    if subject.row_id is None:
                        decision = manifest_decision
                    elif identity in grant_decisions:
                        decision = grant_decisions[identity]
                    elif not reusable:
                        decision = self.decision(subject)
                    elif identity in denied:
                        # Pure policy results do not include L0 access/tombstone gates.
                        decision = self.decision(subject, session=False)
                    else:
                        # Only this notice assembly shares the input; terminal admission still obtains fresh authority.
                        if connector_identity is None:
                            connector_identity = connector_boundary.cache_identity(self.root, self.who, self.policy)
                        decision = self.cache.decisions.get(self._decision_key(
                            subject, connector_identity=connector_identity))
                        if decision is None:
                            decision = self.decision(subject, session=False)
                    decisions.append(decision)
                notice_decisions = tuple(decisions)
            return _ReleaseSelection(
                catalog, released, manifest, basis, grant_decisions,
                self.visible_snapshot(cid, released), released, notice_decisions,
            )
        except collections.CollectionError as error:
            _pass_release_limit(error)
            self.refuse()
        except (ValueError, TypeError, StopIteration, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()

    def inspection_evidence(self, payload, handle, selection: _ReleaseSelection) -> _CanonicalInspectionEvidence:
        """Bind all released contributors, not merely the public capped list."""
        locations = [("contract", "path"), ("contract", "storage", "source")]
        locations.extend(("source_versions", index, "path")
                         for index in range(len(payload["source_versions"])))
        references = tuple((location, value) for location in locations
                           if isinstance(value := _inspection_reference(payload, location), str))
        state = _InspectionState(selection.manifest, selection.contributors, selection.snapshot)
        return self._inspection_proof(handle, (state,), references)

    def inventory_selection(self, cid: str):
        """Count admitted metadata and retain its release proof in the same snapshot."""
        try:
            release = self.summary_release(cid)
        except collections.CollectionError as error:
            if error.code != RELEASE_LIMIT:
                raise
            return (None, None), self._unknown_inventory_state(cid)
        selection = self.inspection_selection(cid)
        if release is not None:
            committed = release.released
            held = sum(decision.level >= 6 for _subject, decision in release.held)
        else:
            committed = sum(isinstance(subject.row_id, int) for subject in selection.released)
            held = sum(isinstance(subject.row_id, str) for subject in selection.released)
        return (committed, held), _InspectionState(
            selection.manifest, selection.contributors, selection.snapshot)

    def _unknown_inventory_state(self, cid):
        manifest, decision = self.summary_manifest(cid)
        if decision.level < 6:
            self.refuse()
        return _InspectionState(manifest, (), None)

    def inventory_evidence(self, payload, handle, selections):
        """Certify canonical manifest slots; file entries retain ordinary byte validation."""
        evidence = self._inspection_proof(handle, tuple(selections), (), inventory=True)
        return _seal_metadata_projection(payload, evidence)

    def query_metadata_evidence(self, payload, writer, manifest, result, *, contributors=()):
        """Certify the final query's sources and optional history, without physical presentation proof."""
        from ..record_formats import profile_for

        if "source_versions" not in payload:
            return payload
        identity_field = profile_for(manifest.semantic_profile).item_id_property
        owners = {(row[identity_field], row["item_version"]) for row in result.rows}
        owners.update(contributors)
        detached = getattr(writer.handle, "query_snapshot", None) is not None
        summary_release_basis = None
        if detached:
            if self.uniform_summary_snapshot(manifest.collection_id) is None:
                raise connection.RecordsSnapshotIneligible("uniform_release_unproved", beside=True)
            # Preserve the release conditions of the pinned page. A concurrent append can leave them intact.
            summary_release_basis = self._release_dependency()
        current_manifest, current = self._query_source_metadata(manifest, owners, owner_only=detached)
        sources = tuple((entry["path"], entry["hash"]) for entry in payload["source_versions"])
        expected = {(manifest.path, manifest.manifest_version.hash)}
        if manifest.storage.strategy == "markdown-log":
            # A shared log version names the producer snapshot, never every row's physical bytes.
            expected.add((manifest.storage.source, payload["snapshot"]))
        else:
            expected.update((path, version) for _key, path, version in current if path != manifest.path)
        if any(source not in expected for source in sources):
            self.refuse()
        paths = {path for path, _version in sources}
        state = _QuerySourceState(
            manifest.collection_id, manifest.path, manifest.semantic_profile, payload["snapshot"],
            current_manifest, sources, tuple(owner for owner in current if owner[1] in paths), summary_release_basis,
        )
        history = payload.get("agent_history")
        history_state = None if history is None else _QueryHistoryState(
            manifest.collection_id, manifest.path, manifest.semantic_profile, payload["snapshot"],
            hashlib.sha256(_json(history).encode()).hexdigest(),
            tuple((event["transition_id"], event["canonical_path"]) for event in history["events"]),
        )
        evidence = self._inspection_proof(writer.handle, (), (), history=history_state, query_sources=state)
        return _seal_metadata_projection(payload, evidence)

    def _query_source_metadata(self, manifest, owners, *, owner_only=False):
        from .reader import row_source

        self._load_grants()
        current_manifest = next(iter_subjects(
            self.conn, manifest.collection_id, self.logical_vault_id,
            identity=manifest.path, include_held=False), None)
        if current_manifest is None or self.decision(current_manifest).level < 6:
            self.refuse(_StaleQueryHistoryProjection)
        if owner_only:
            owner = raw_protection.is_owner(self.who) and raw_protection.has_unrestricted_access(self.root, self.who)
            if not owner:
                self.refuse(_StaleQueryHistoryProjection)
        else:
            owner = self.field_plan(manifest).owner
        owners = sorted(owners)
        if not owners:
            return current_manifest, ()
        fields = "row_id,collection_id,item_key,row_version,payload_hash,view_path"
        if not owner:
            fields += ",values_json"
        keys = {key for key, _version in owners}
        with closing(self.conn.execute(
            f"SELECT {fields} FROM items WHERE collection_id=? AND item_key IN (SELECT value FROM json_each(?))",
            (manifest.collection_id, json.dumps(sorted(keys))),
        )) as cursor:
            names = tuple(column[0] for column in cursor.description)
            by_key = {row[2]: dict(zip(names, row, strict=True)) for row in cursor}
        if by_key.keys() != keys:
            self.refuse(_StaleQueryHistoryProjection)
        row_ids = {row["row_id"] for row in by_key.values()}
        if self.released_rows(manifest.collection_id, row_ids) != row_ids:
            self.refuse(_StaleQueryHistoryProjection)
        rows = [by_key[key] for key, _version in owners]
        if not owner:
            rows, _snapshot = self.field_rows(manifest.collection_id, rows, "")
        current = []
        for (key, version), row in zip(owners, rows, strict=True):
            public_version = (tokens.item_version(manifest.collection_id, key, row["row_version"], row["payload_hash"])
                              if owner else row["public_version"])
            if public_version != version:
                self.refuse(_StaleQueryHistoryProjection)
            current.append((key, row_source(manifest, row), public_version))
        return current_manifest, tuple(current)

    def _inspection_proof(self, handle, selections, references, *, inventory=False, history=None, query_sources=None,
                          title_lookup=None):
        from . import views

        return _CanonicalInspectionEvidence(
            self.root.resolve(), handle._inspection_identity, tuple(sorted(views.store_identity(self.conn).items())),
            self.who, self.purpose, selections, references, "", _METADATA_SEAL, inventory, history, query_sources,
            title_lookup,
        )

    def validate_inspection_projection(self, payload, handle, *, writer=None):
        """Fresh canonical admission; physical views cannot change this metadata."""
        evidence = _inspection_evidence(payload)
        if evidence is None:
            return None
        try:
            self._validate_metadata_binding(payload, handle, evidence)
            if evidence.query_sources is not None:
                state = evidence.query_sources
                if (payload.get("collection_id") != state.collection_id
                        or payload.get("snapshot") != state.snapshot):
                    self.refuse()
                from .preview import selected_writer

                try:
                    admitted = selected_writer(self.root, state.collection_id)
                except collections.CollectionError:
                    self.refuse(_StaleQueryHistoryProjection)
                if admitted is None or admitted.handle._inspection_identity is not handle._inspection_identity:
                    self.refuse(_StaleQueryHistoryProjection)
                self._require_query_sources(state, owner_only=state.summary_release_basis is not None)
            if evidence.history is not None:
                from .history import agent_history

                state = evidence.history
                manifest = writer._collection(state.collection_id, facade_profile=state.profile)[1]
                if (manifest.path != state.manifest_path or payload.get("collection_id") != state.collection_id
                        or payload.get("snapshot") != state.snapshot):
                    self.refuse()
                _history_references(payload, state)
                if hashlib.sha256(_json(agent_history(writer, manifest)).encode()).hexdigest() != state.history_hash:
                    self.refuse(_StaleQueryHistoryProjection)
            current = []
            for state in evidence.selections:
                cid = state.manifest.collection_id
                if state.snapshot is None:
                    if self._unknown_inventory_state(cid).manifest != state.manifest:
                        self.refuse()
                    current.append(state)
                    continue
                try:
                    selection = self.inspection_selection(cid)
                except collections.CollectionError as error:
                    if not evidence.inventory or error.code != RELEASE_LIMIT:
                        raise
                    # A newly bounded census remains an inventory with unknown counts.
                    limited = self._unknown_inventory_state(cid)
                    if limited.manifest != state.manifest:
                        self.refuse()
                    for row in payload["collections"]:
                        if row["collection_id"] == cid:
                            row["committed"] = row["held"] = None
                    current.append(limited)
                    continue
                contributors_match = (
                    selection.contributors == state.contributors
                    or frozenset(selection.contributors) == frozenset(state.contributors)
                )
                if (selection.manifest != state.manifest or not contributors_match
                        or selection.snapshot != state.snapshot):
                    self.refuse()
                current.append(state)
            evidence = replace(evidence, selections=tuple(current))
            return evidence
        except _StaleQueryHistoryProjection:
            raise
        except (ValueError, TypeError, KeyError, sqlite3.Error) as error:
            if isinstance(handle, connection.SnapshotHandle) and handle.query_deadline is not None:
                connection.refuse_locked_release(error)
            self.refuse()

    def _require_query_sources(self, state: _QuerySourceState, *, owner_only: bool = False) -> None:
        # The manifest and selected row metadata suffice; a catalogue would load unreturned owners.
        try:
            manifest = self.field_manifest(state.collection_id)
            current_manifest, contributors = self._query_source_metadata(
                manifest, ((key, version) for key, _path, version in state.contributors), owner_only=owner_only)
            if (manifest.path != state.manifest_path or manifest.semantic_profile != state.profile
                    or current_manifest != state.manifest or contributors != state.contributors):
                self.refuse(_StaleQueryHistoryProjection)
        except collections.CollectionError:
            self.refuse(_StaleQueryHistoryProjection)

    def _validate_metadata_binding(self, payload, handle, evidence):
        if evidence.payload_hash != hashlib.sha256(_json(payload).encode()).hexdigest():
            self.refuse()
        self._validate_evidence_binding(handle, evidence)

    def _validate_evidence_binding(self, handle, evidence):
        from . import views

        if (evidence.root != self.root.resolve()
                or evidence.principal != self.who or evidence.purpose != self.purpose
                or evidence.store_identity != tuple(sorted(views.store_identity(self.conn).items()))):
            self.refuse()
        # Coverage evidence names the writer, so a pass on the store thread accepts what a snapshot beside it sealed.
        identity = handle.writer_identity if type(evidence) is _CanonicalCoverageEvidence else handle._inspection_identity
        if evidence.handle is not identity:
            # Only authentic query evidence may retry across a retired handle.
            error = (_StaleQueryHistoryProjection
                     if type(evidence) is _CanonicalInspectionEvidence and evidence.query_sources is not None
                     else collections.CollectionError)
            self.refuse(error)

    def coverage_evidence(self, payload, handle, contributors):
        """Seal only authenticated coverage receipt paths; retain every current contributor."""
        from . import views

        contributors = tuple(contributors)
        references = _coverage_references(payload, contributors)
        if len(references) != len(contributors):
            self.refuse()
        return _CanonicalCoverageEvidence(
            self.root.resolve(), handle.writer_identity,
            tuple(sorted(views.store_identity(self.conn).items())),
            self.who, self.purpose, contributors, references, "", _METADATA_SEAL,
        )

    def validate_coverage_projection(self, payload, writer):
        """Recheck current contributor authority, including receipts removed by earlier filtering."""
        evidence = _metadata_evidence(payload)
        if type(evidence) is not _CanonicalCoverageEvidence:
            self.refuse()
        try:
            self._validate_metadata_binding(payload, writer.handle, evidence)
            _coverage_receipts(payload)
            for _leaf, _operation, path, subject in evidence.contributors:
                row = self.conn.execute(
                    "SELECT item_key FROM items WHERE row_id=? AND collection_id=?",
                    (subject.row_id, subject.collection_id),
                ).fetchone()
                if (row is None
                        or writer.admitted_item_metadata(subject.collection_id, row[0], path) != subject):
                    self.refuse()
            return evidence
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            self.refuse()

    def visible_snapshot(self, cid: str, allowed: tuple[CanonicalSubject, ...]) -> str:
        state = self.cache.state(cid, full=True, include_sensitivity=self.include_sensitivity)
        manifest = _bound(state.subjects[state.epoch[0]], self.logical_vault_id)
        if not connector_boundary.unrestricted(self.root, self.who):
            # Hidden SQL allocations and store history cannot change a limited
            # snapshot; canonical admitted identities own this projection.
            # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
            return hashlib.sha256(b"exomem.collection-visible.v2\0" + _json([
                cid, manifest.basis.subject.path, manifest.basis.version,
                manifest.basis.payload_hash, manifest.basis.declaration_hash,
                sorted((tuple(map(context_refs.stored, subject.basis.subject.refs)), subject.basis.subject.path,
                        subject.basis.version, subject.basis.payload_hash)
                       for subject in allowed if subject.row_id is not None),
            ]).encode()).hexdigest()
        current_count = len(state.subjects) - 1
        for identity, subject in self.cache.overlay(cid, include_sensitivity=self.include_sensitivity).items():
            current_count += (subject is not None) - (identity in state.subjects)
        # The writer compares this one hash, so an owner who reads every item gets it beside any policy. Another caller
        # does not: a hidden item that is added later would change what they hold.
        if (self.policy.empty or raw_protection.is_owner(self.who)) and len(allowed) == current_count:
            generation, audit_head = self.conn.execute(
                "SELECT generation,audit_head FROM collections WHERE collection_id=?", (cid,),
            ).fetchone()
            return tokens.container_hash(cid, generation, audit_head)
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        return hashlib.sha256(b"exomem.collection-visible.v1\0" + _json([
            manifest.basis.fingerprint,
            [(subject.row_id, subject.basis.version) for subject in allowed if isinstance(subject.row_id, int)],
        ]).encode()).hexdigest()

    def projection_ownership(self):
        """Use the caller's verified base namespace when rendering unpublished staging."""
        from . import ownership
        from .preview import production_bound

        return self._ownership_proof if self._ownership_proof is not None else ownership.current(
            self.root, conn=self.conn, private=not production_bound(self.root)
        )

    def projection_subjects(self, path: str, *, name_only=False) -> tuple[CanonicalSubject, ...] | None:
        """None is an ordinary file; an empty tuple is an unbound owned path."""
        proof = self.projection_ownership()
        entry = proof.owner(self.root, path)
        if entry is None:
            return None
        cid = entry["collection_id"]
        if cid not in proof.admitted:
            return ()
        owners = {cid}
        projection = self.conn.execute(
            "SELECT collection_id,row_id,kind FROM projection_state WHERE path=?", (path,),
        ).fetchone()
        if projection is not None and projection[0] != cid:
            return ()
        # nosemgrep: ep-word-membership -- The projection_state.kind CHECK fixes these kinds.
        if projection is not None and projection[2] not in {"manifest", "item", "held", "log", "summary", "history"}:
            return ()
        if len(owners) != 1:
            return ()
        cid = next(iter(owners))
        manifest_path, source_path, layout = self.conn.execute(
            "SELECT manifest_path,source_path,layout FROM collections WHERE collection_id=?", (cid,),
        ).fetchone()
        self._load_grants()
        if projection is not None and projection[2] == "history":
            return (self.manifest_subject(cid),)
        if projection is not None and projection[2] == "summary":
            if name_only:
                from ..query_engine import runtime as query_runtime

                # Resolving a link's candidate needs the owner subject, not the summary's row count.
                if (query_runtime.records_deadline() is not None and self.permits_records_snapshot()
                        and (summary := self._uniform_summary_release(cid)) is not None):
                    return (summary.manifest,)
            release = self.summary_release(cid)
            return (release.manifest,) if release is not None else ()
        if path == manifest_path:
            if projection is not None and projection[2] != "manifest":
                return ()
            return (self.manifest_subject(cid),)
        if path == source_path and layout == "markdown-log":
            if projection is not None and projection[2] != "log":
                return ()
            return tuple(subject for subject in self.catalog(cid) if subject.row_id is None
                         or isinstance(subject.row_id, int))
        catalog = tuple(self.iter_subjects(cid, view_path=path))
        row_ids = {subject.row_id for subject in catalog if subject.row_id is not None}
        if not row_ids:
            return ()
        if projection is not None and (
            projection[2] not in {"item", "held"}
            or (projection[2] == "item" and projection[1] not in row_ids)
            or (projection[2] == "held" and not any(isinstance(key, str) for key in row_ids))
        ):
            return ()
        return catalog

    def projection_present(self, path: str) -> bool:
        """Which paths need the full projection release check, including unresolved paths."""
        try:
            return self.projection_subjects(path) is not None
        except _PROJECTION_RELEASE_ERRORS:
            return True

    def projection_decision(self, path: str, *, content: bytes | None = None,
                            manifest_for=None) -> Decision | None:
        """Authorize canonical subjects, then prove any bytes are their current render.

        The decision is kept on the release cache under the path, the bytes' digest and this
        operation's release inputs (`_kept_projection_key`), which with the store are all it reads.
        The cache drops it when the store may have changed (`ReleaseCache.finish`), so a save that
        writes only vault pages, or only another collection, decides no view of this one again.
        A read beside the store thread also serves and keeps it for the writer tenure's other readers
        (`KeptProjections`), so the next request on any reader does not decide it again.
        """
        from . import ownership

        reference = collections._reference_key(self.root, path)
        if not ownership.relevant(reference or path):
            return None  # The placement rule proves this path is outside every collection layer.
        digest = None if content is None else hashlib.sha256(content)
        key = self._kept_projection_key(path, digest)
        cache = self.cache
        # Another connection's commit, or a write of this one that nothing accounted, drops every kept decision.
        cache.check()
        # A write transaction that changed a collection has not dropped the kept decisions yet (`finish`).
        served = cache.pending is None or (cache.free and not cache.pending)
        if (key is not None and served and (kept := cache.projections.get(key)) is not None
                and cache._stamp()[1:] == cache.observed[1:]):
            cache.projections.move_to_end(key)
            cache.view_hits += 1
            call_spans.measure(call_spans.VIEWS_KEPT)
            return kept[0]
        if key is not None and served and (
            shared := cache.shared_decision(key, include_sensitivity=self.include_sensitivity)
        ) is not None:
            cache.remember(cache.projections, key, shared, _MAX_CACHED_SUBJECTS)
            cache.view_hits += 1
            call_spans.measure(call_spans.VIEWS_KEPT)
            return shared[0]
        cache.view_decisions += 1
        call_spans.measure(call_spans.VIEWS_DECIDED)
        # Read before deciding, so a write that lands meanwhile leaves this decision unkept.
        stamp, undecided = cache._stamp(), self.undecided
        try:
            decision, keepable = self._projection_decision(path, content, digest, manifest_for)
        except _PROJECTION_RELEASE_ERRORS:
            return Decision(0)
        # None is kept mid-write, from an unreadable input, or unless the decision began at the checked
        # stamp and the store, this connection's or another's, stayed there throughout.
        if (key is not None and keepable and self.undecided == undecided and cache.pending is None
                and not cache.unmanaged and stamp == cache.observed == cache._stamp()):
            from ..cli_ops import OpError

            try:
                owner = self.projection_ownership().owner(self.root, path)
            except (*_PROJECTION_RELEASE_ERRORS, OpError):
                # An owner that cannot be read leaves the decision unkept; the decision itself stands.
                return decision
            value = (decision, None if owner is None else owner["collection_id"])
            cache.remember(cache.projections, key, value, _MAX_CACHED_SUBJECTS)
            if cache.shared is not None:
                # Every reader of the tenure is handed this one object, on its own thread: nothing may write
                # to it, its `options` and `option_values` dicts included.
                cache.shared.keep(key, decision, value[1], include_sensitivity=self.include_sensitivity)
        return decision

    def _kept_projection_key(self, path, digest):
        """The key that a kept projection decision holds under, or None where none is kept.

        A session reads time and its own grants, and a failed snapshot decides nothing, so neither
        keeps one; nor does an operation on a caller's own ownership proof. The inputs are this
        operation's own snapshot: the caller, the policy, the access file, the tombstones, the
        purpose, the connector ceiling, the registry assignment and the caller's unrestricted access.
        Two more live outside the store: the Planning values that a manifest parse reads
        (`field_manifest`), and the ownership binding and admitted collections, which the enrollment
        and the coordinator's fence decide.
        """
        if (self.context is not None or self.failed or self.authority is not None
                or self._ownership_proof is not None):
            return None
        if self._kept_inputs is None:
            from ..cli_ops import OpError

            try:
                proof = self.projection_ownership()
                inputs = (self.who, self._release_dependency(), membership.subject_inputs(self.root, self.policy),
                          PlanningValues(self.root, server_side=True).admitted_dependency(),
                          proof.binding, proof.admitted,
                          # A quarantined hold, or one whose item is unreadable, is the unrestricted owner's.
                          raw_protection.has_unrestricted_access(self.root, self.who))
                self.cache.kept_key_digest = f"{hash(inputs) & 0xffffffff:08x}"
            except (connector_boundary.BoundaryUnavailable, OpError, TypeError):
                # The decision itself meets the same input and refuses as before; only keeping stops here.
                return None
            self._kept_inputs = inputs
        # The writer can spread classes on the same connection in a collection-free transaction.
        local_revision = self.conn.total_changes if self.include_sensitivity and self.cache.shared is None else None
        return path, None if digest is None else digest.digest(), self._kept_inputs, local_revision

    def _projection_decision(self, path, content, digest, manifest_for):
        """`(decision, keepable)`: keepable when the decision read only the store and its key's inputs."""
        from .. import request_budget

        targets = self.projection_subjects(path, name_only=content is None)
        if targets is None:
            return None, True
        if not targets:
            return Decision(0), True
        manifest = self.field_manifest(targets[0].collection_id)
        plan = self.field_plan(manifest)
        projection_kind = self.conn.execute("SELECT kind FROM projection_state WHERE path=?", (path,)).fetchone()
        if not plan.owner and projection_kind == ("summary",):
            # The stored page carries private stamps; direct reads use the canonical released overview instead.
            return Decision(0), True
        if not self.holds_every_field(manifest):
            # File views and audit rationale carry complete-field authority; recipients use admitted record projections.
            return Decision(0), True
        decided = []
        for index, subject in enumerate(targets):
            # A whole log view names every row it shows.
            if index % 128 == 0:
                request_budget.checkpoint()
            decided.append(self.decision(subject))
        decisions = tuple(decided)
        if path != targets[0].basis.identity:
            if decisions[0].level < 6:
                return Decision(0), True
            decisions = decisions[1:]
        decision = egress._meet_decisions(decisions)
        if decision.level == 0:
            return decision, True
        history_page = None
        keepable = True
        if projection_kind == ("history",):
            from . import history

            if not self._allows_path_metadata(path, metadata=history.page_subject(path)):
                return Decision(0), True
            # Read before the context reads the store, so a commit that lands meanwhile can only make a later
            # proof lookup miss.
            stamp = self.cache._stamp()
            context = history.PageContext(
                self.conn, self.root, manifest, cache=self.cache,
                contract=self.subject_contract(manifest.collection_id, "unbound"),
                check=request_budget.checkpoint,
            )
            # The page renders from the context's own read of the file-held inputs: a decision is kept only
            # where that read is this operation's, which its key names.
            keepable = context.inputs == self._history_inputs()
            if not context.exists(path):
                # A retired page must not disclose a raw-history boundary through an empty matching header.
                return Decision(0), keepable
            history_page = context, stamp
        if content is not None:
            cursor = self.conn.execute("SELECT * FROM projection_state WHERE path=?", (path,))
            row = cursor.fetchone()
            if row is None:
                return Decision(0), keepable
            projection = dict(zip((column[0] for column in cursor.description), row, strict=True))
            # nosemgrep: ep-word-membership -- The projection_state.kind CHECK fixes these kinds.
            if projection["kind"] not in {"manifest", "item", "held", "summary", "log", "history"}:
                return Decision(0), keepable
            if projection["kind"] == "item" and not any(
                subject.row_id == projection["row_id"] for subject in targets[1:]
            ):
                return Decision(0), keepable
            manifest = manifest_for(projection["collection_id"])
            # A relationship label reads vault files, which no key here names.
            presentation = manifest.item_presentation
            keepable = keepable and (presentation is None or not presentation.relationships)
            if not self._bytes_are_current_render(projection, manifest, content, digest.digest(),
                                                  history_page=history_page):
                return Decision(0), keepable
            parsed = find_corpus.parse_page(self.root / path, 0, self.root, content=content)
            if parsed is None:
                return Decision(0), keepable
            extra = set(membership.evaluate_snapshot(
                parsed, self.policy, content_hash=digest.hexdigest(),
            )) - set(decision.scope_ids)
            if extra:
                try:
                    ceiling = connector_boundary.decide_scopes(self.root, self.who, extra, compiled=self.policy,
                                                               strict=True)
                except connector_boundary.UNDECIDED:
                    # Withheld for this operation only, as the unstrict call answers; nothing keeps it.
                    self.undecided += 1
                    ceiling = Decision(policy.DISCLOSURE_MIN)
                decision = egress._meet_decisions((decision, ceiling,
                    decide(extra, audience=self.who.audience_id, purpose=self.purpose,
                           policy=self.policy, active_grants=self.policy.grants)))
        return decision, keepable

    def _history_inputs(self):
        """The `history.release_inputs` digest of this operation's own policy, access file and tombstones."""
        from . import history

        return history.inputs_of(self.policy, self.tombstones, self.access_fingerprint, self.access,
                                 self.access_blocked).digest

    def _bytes_are_current_render(self, projection, manifest, content: bytes, digest: bytes, *,
                                  history_page=None) -> bool:
        """Whether ``content`` is the current render of ``projection``, or a migrated original.

        An adoption or a takeover starts a new store instance and rewrites no view, so the current
        render may name an earlier instance of the store's lineage: the one whose stamp ``content``
        carries. Every other byte, the version and the hash included, must still match exactly.

        This proof is a function of the store and the bytes, never of the caller, so a repeat at the
        same store stamp keeps it. A history page also renders from its release's file-held inputs
        (the policy, the access file and the tombstones), so its proof names their digest as well. The
        verdict built on a proof is decided again each time.

        ``history_page`` is the decision's own ``(PageContext, stamp)`` for a history page: the render
        reuses that context, and the stamp read before it.
        """
        from .. import request_budget
        from . import edit_back, legacy_originals, views

        cache, key = self.cache, (projection["path"], digest)
        context = None
        if history_page is not None and projection["kind"] == "history":
            context, stamp = history_page
            # A context reads only these two from its manifest; a page they no longer name renders afresh.
            if (context.manifest.collection_id, context.manifest.path) != (manifest.collection_id, manifest.path):
                context = None
        if context is None:
            # Read before the render, so a commit that lands in between can only make a later lookup miss.
            stamp = cache._stamp()
        # A history render depends on the context's own policy and pending lineage.
        proof = (stamp, None if context is None else (context.inputs, context.lineage_epoch))
        # A relationship label reads vault files through this operation, and a history page rendered
        # without its decision's context names no release inputs. Neither is kept. Nor is any proof made
        # mid-write or past an unseen write of this connection.
        presentation = manifest.item_presentation
        keepable = ((projection["kind"] != "history" or context is not None)
                    and (presentation is None or not presentation.relationships)
                    and cache.pending is None and not cache.unmanaged
                    and stamp[0] == cache.observed[0])
        if keepable and cache.render_proofs.get(key) == proof:
            cache.render_proofs.move_to_end(key)
            return True
        if context is not None:
            rendered = context.render_many((projection["path"],))[projection["path"]][1]
        else:
            _version, rendered = views.render_view(
                self.conn, views.store_identity(self.conn), projection, manifest,
                root=self.root, cache=cache, operation=self, check=request_budget.checkpoint,
            )
            # Only a kind that renders the store identity can name an earlier instance; a history page renders none.
            if content != rendered.encode("utf-8"):
                earlier = edit_back.earlier_identity(self.conn, projection, manifest, content)
                if earlier is not None:
                    _version, rendered = views.render_view(
                        self.conn, earlier, projection, manifest, root=self.root, cache=cache, operation=self,
                        check=request_budget.checkpoint,
                    )
        if content == rendered.encode("utf-8"):
            if keepable:
                cache.remember(cache.render_proofs, key, proof, _MAX_CACHED_SUBJECTS)
            return True
        # Migration preserves initial source bytes before asynchronous stamping.
        return legacy_originals.current_view_matches(
            self.conn, projection, content, root=self.root)

    def allows_file(
        self, path: str, *, content_sha256: str | Callable[[], str] | None = None
    ) -> bool:
        """Gate ancillary reads without reopening policy or session authority.

        ``content_sha256`` is a caller-proved digest of the file's current bytes
        (a guarded import source); session grants then bind to it without
        rereading a large file. A callable proves it only when an active session
        grant names the path, or when a Markdown page is placed from its own
        bytes, which the proof must then name; otherwise a file nothing else
        releases is refused unread.
        """
        from ..governance import raw_protection

        if not raw_protection.permits(self.root, path, self.who):
            return False
        projection = self.projection_decision(path)
        if projection is not None:
            return projection.level >= 6
        return self._allows_path_metadata(path, content_sha256)

    def allows_files(self, paths: Iterable[str]) -> dict[str, bool]:
        """`allows_file` for each of `paths`, deciding together the simple pages that stored facts prove (store D13).

        Such a page takes its scopes from one keyed read for every `KEYS_PER_QUERY` pages, and the policy decides each
        scope set once. Every other path takes `allows_file`, and so does every path under an authorization session or
        outside a store request. Each answer is the one `allows_file` gives in this operation.
        """
        from ..query_engine import runtime

        wanted = list(dict.fromkeys(paths))
        found = self._allows_simple_pages(wanted)
        deadline = runtime.current_deadline()
        answers: dict[str, bool] = {}
        for path in wanted:
            if path not in found:
                # Each page decided alone spends the read's budget, as a batch of simple pages does.
                if deadline is not None and (expired := deadline.expired()) is not None:
                    raise runtime.records_refusal(expired, deadline)
                found[path] = self.allows_file(path)
            answers[path] = found[path]
        return answers

    def _allows_simple_pages(self, paths: list[str]) -> dict[str, bool]:
        # Debt: `egress._stored_admission_many` batches the same facts without the access-exclusion floor or this
        # operation's `file_decisions`; one decider should serve both (record-value-timeline D8).
        """`allows_file`'s answer for each of `paths` that the request's stored facts prove a simple page."""
        from ..cli_ops import OpError
        from ..governance import page_admission
        from ..query_engine import runtime
        from ..vault_store import read as store_read
        from . import ownership

        # A session grant binds to each page's bytes, and the facts describe only a store request's pinned snapshot.
        if self.authority is not None or store_read.request_memo(self.root) is None:
            return {}
        try:
            # `allows_file` reads the ownership proof for every path, so its failure is every path's.
            self.projection_ownership()
        except (*_PROJECTION_RELEASE_ERRORS, OpError):
            return {}
        admit = connector_boundary.scopes_filter(self.root, self.who)
        # A floor or a collection's placement decides more than a page's scopes, so `allows_file` decides those.
        plain = [path for path in paths if not raw_protection.floored(path) and not ownership.relevant(path)]
        # Only a restricted caller needs the page beside a captured file, which `allows_file` asks.
        whole = not egress.caller_restricted(self.root, principal=self.who)
        deadline = runtime.current_deadline()
        answers: dict[str, bool] = {}
        for start in range(0, len(plain), store_read.KEYS_PER_QUERY):
            if deadline is not None and (expired := deadline.expired()) is not None:
                raise runtime.records_refusal(expired, deadline)
            chunk = plain[start:start + store_read.KEYS_PER_QUERY]
            for path, scopes in page_admission.scopes_many(self.root, chunk, self.policy, described=whole).items():
                if not admit(path, scopes):
                    answers[path] = False
                    continue
                decision = self.file_decisions.get(path)
                if decision is None:
                    decision = self.file_decisions[path] = (
                        self._scope_decision(scopes) if self._floors_admit(path) else Decision(0))
                answers[path] = decision.level >= 6
        return answers

    def _floors_admit(self, path: str) -> bool:
        """The read floors of a file that no collection places: a readable snapshot, policy, access file and caller,
        and no access exclusion or tombstone over `path`."""
        return not (self.failed or self.policy.blocked or self.access_blocked
                    or (not self.who.resolved and not self.policy.empty)
                    or not content_available(path, None, self.access, self.access_blocked, self.tombstones))

    def _scope_decision(self, scopes: frozenset[str]) -> Decision:
        """The lattice's answer for a file in `scopes` that no session grant names, decided once per scope set."""
        decision = self.scope_decisions.get(scopes)
        if decision is None:
            decision = self.scope_decisions[scopes] = decide(
                scopes, audience=self.who.audience_id, purpose=self.purpose, policy=self.policy,
                active_grants=list(self.policy.grants))
        return decision

    def allows_history_path(self, path: str) -> bool:
        """Gate audit topology, not file bytes, including deleted legacy paths."""
        from ..governance import raw_protection

        if not raw_protection.permits(self.root, path, self.who):
            return False
        try:
            targets = self.projection_subjects(path)
        except collections.CollectionError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            return False
        if targets:
            return all(self.decision(subject).level >= 6 for subject in targets)
        # A historical path can be a source directory or a moved view without a
        # current projection. Check that path's own permissions.
        return self._allows_path_metadata(path)

    def _allows_path_metadata(
        self, path: str, content_sha256: str | Callable[[], str] | None = None, *, metadata=None,
    ) -> bool:
        if not connector_boundary.permits(self.root, path, self.who):
            return False
        # A digest proved on demand belongs to one call, so that decision is not cached.
        key = (
            path
            if content_sha256 is None
            else (path, content_sha256) if isinstance(content_sha256, str) else None
        )
        if metadata is not None:
            key = (key, metadata)
        if key in self.file_decisions:
            return self.file_decisions[key].level >= 6
        decision = Decision(0)
        try:
            if not self._floors_admit(path):
                return False
            if metadata is None and not egress.captured_page_permits(self.root, path, self.who, purpose=self.purpose):
                return False
            # A renderer supplies canonical metadata; otherwise the path places the file when it can.
            if metadata is not None:
                scope_ids = membership.evaluate_metadata(metadata, self.policy)
            else:
                # A caller's proof must name the bytes classified here, or the caller would use other bytes.
                placed = None

                def place(unproven):
                    nonlocal placed
                    scopes, placed = egress.file_scopes(self.root, path, self.policy, unproven=unproven)
                    return scopes

                # As `egress` decides it, so the owner binds a Source whose lineage is pending or unknown unless a
                # rule for the owner holds it.
                scope_ids = egress.deciding_scopes(self.root, self.who, self.policy, place)
                if scope_ids is None:
                    return False
                if placed is not None:
                    proved = content_sha256() if callable(content_sha256) else content_sha256
                    if proved is not None and proved != placed:
                        return False
                    content_sha256 = placed
            grants = list(self.policy.grants)
            if self.authority is not None and not self.policy.empty:
                fingerprint = content_sha256
                if fingerprint is None:
                    page, relative = vault.resolve_under_vault(
                        self.root, path, must_exist=True, must_be_file=True
                    )
                    if relative != path:
                        return False
                    fingerprint = hashlib.sha256(
                        vault.read_bytes_without_pinning(page, vault_root=self.root)
                    ).hexdigest()
                scopes = tuple(sorted(scope_ids))
                current: list[authority.SessionMembership] = []

                def resolve(identity: str) -> authority.SessionMembership | None:
                    # Called only for paths an active grant names.
                    if identity != path:
                        return None
                    if not current:
                        digest = fingerprint() if callable(fingerprint) else fingerprint
                        current.append(authority.SessionMembership(path, digest, scopes))
                    return current[0]

                matched = authority.active_session_grants_for_projection_resolver(
                    self.authority, context=self.context, audience=self.who.audience_id,
                    purpose=self.purpose, resolve=resolve, policy_fingerprint=self.policy.fingerprint,
                    now=self.now,
                )
                grants.extend(policy.StandingGrant(grant.grant_id, "authorization-session", grant.scope_ids,
                                                  grant.audience, grant.ceiling)
                              for identity, grant in matched if identity == path and current[0] in grant.membership)
            if len(grants) == len(self.policy.grants):
                decision = self._scope_decision(frozenset(scope_ids))
            else:
                decision = decide(scope_ids, audience=self.who.audience_id, purpose=self.purpose,
                                  policy=self.policy, active_grants=grants)
        except (membership.MembershipUnresolved, vault.VaultPathError, OSError, ValueError,
                sqlite3.Error, authorization_session_lifecycle.AuthorizationSessionUnavailable):
            pass
        finally:
            if key is not None:
                self.file_decisions[key] = decision
        return decision.level >= 6

    @staticmethod
    def refuse(error_type=collections.CollectionError) -> None:
        # Internal freshness signals retain the same content-free public refusal.
        raise error_type("COLLECTION_NOT_FOUND", "collection was not found")

    def connector_limited_owner(self) -> bool:
        """Whether the caller is the owner on a connection that the host's connector boundary limits.

        Only the owner may learn why it cannot have a collection whole, as `preview.store_notice`
        decides; anyone else hears that the collection is absent.
        """
        return (raw_protection.has_unrestricted_access(self.root, self.who)
                and not connector_boundary.unrestricted(self.root, self.who))

    def refuse_manifest(self, manifest: CanonicalSubject) -> None:
        """Refuse an operation on the collection whose manifest subject ``manifest`` withholds from it.

        The owner on a limited connection hears why and what to change when this connection may read
        the manifest and only the boundary's write ceiling refuses a write to it. Those words depend
        on the manifest alone, so they show the connection nothing it may not read. Every other
        caller and cause, and every read, hears `refuse`.
        """
        if self.mutation and self.connector_limited_owner() and self._only_the_write_ceiling_refuses(manifest):
            raise collections.CollectionError(
                CONNECTOR_LIMITED,
                "this connection may not write this collection, because the host's connector boundary "
                "limits what it can write",
                {"remediation": f"Make this write {UNLIMITED_WRITE_ROUTES}."},
            )
        self.refuse()

    def _only_the_write_ceiling_refuses(self, subject: CanonicalSubject) -> bool:
        """Whether this connection reads ``subject`` and only the connector boundary's write ceiling refuses a write to it.

        A subject that reads has passed the read floors, the policy and the connector's denied scopes,
        so a write to it differs only by the write floor, the capture rule and the write ceiling.
        """
        try:
            if self.decision(subject, mutation=False).level < 6:
                return False
            inputs = path_inputs(self, subject, subject.basis.subject.path, mutation=True)
            return (not inputs.write_withheld
                    and not connector_boundary.capture_refuses(inputs.scopes, inputs.capture, compiled=self.policy)
                    and connector_boundary.ceiling_refuses(self.root, self.who, inputs.scopes))
        except (*connector_boundary.UNDECIDED, ValueError, TypeError, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            return False  # An input that cannot be read leaves the content-free refusal.

    def _release_or_refuse(self, cid: str) -> SummaryRelease | None:
        """``summary_release``, or the content-free refusal for any failure, so no row reader is an existence oracle."""
        try:
            return self.summary_release(cid)
        except collections.CollectionError as error:
            _pass_release_limit(error)
            self.refuse()
        except (ValueError, TypeError, StopIteration, sqlite3.Error,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            self.refuse()

    def authorized_rows(self, cid: str) -> tuple[list[dict[str, Any]], str, set[str]]:
        """Decode only released rows; the manifest is an independent L6 gate."""
        from ..query_engine import runtime

        release = self._release_or_refuse(cid)
        if release is not None:
            return self._summary_rows(cid, release)
        record_visits = None
        if (deadline := runtime.records_deadline()) is not None:
            record_visits = deadline, runtime.PROFILES["records"]["max_row_visits"]
        allowed = self.released_subjects(cid, record_visits=record_visits)
        rows = []
        row_ids = [subject.row_id for subject in allowed if isinstance(subject.row_id, int)]
        runtime.charge_queued_record_visits(len(row_ids))
        for offset in range(0, len(row_ids), 512):
            batch = row_ids[offset:offset + 512]
            cursor = self.conn.execute(f"SELECT * FROM items WHERE row_id IN ({','.join('?' for _ in batch)})", batch)
            names = [column[0] for column in cursor.description]
            rows.extend(dict(zip(names, row, strict=True)) for row in cursor)
        if record_visits is not None:
            from . import typed_storage

            runtime.charge_queued_record_visits(sum(row["encoding"] != typed_storage.JSON_V1 for row in rows))
        rows, snapshot = self.field_rows(cid, rows, self.visible_snapshot(cid, allowed))
        rows.sort(key=_view_order)
        return rows, snapshot, {
            subject.row_id for subject in allowed if isinstance(subject.row_id, str)
        }


    def row_release(self, cid: str) -> tuple[Callable[[int, str], bool], str]:
        """This caller's read decision on one row, and the snapshot ``authorized_rows`` would return.

        It decodes no row and refuses as ``authorized_rows`` does, so a caller that cannot read
        the collection learns nothing from it and a withheld row decides as an absent one.
        """
        release = self._release_or_refuse(cid)
        if release is not None:
            if release.row_ids is not None:
                return (lambda row_id, _key: row_id in release.row_ids), release.snapshot
            return (lambda _row_id, _key: release.released > 0), release.snapshot
        allowed = self.released_subjects(cid)
        row_ids = {subject.row_id for subject in allowed if isinstance(subject.row_id, int)}
        return (lambda row_id, _key: row_id in row_ids), self.visible_snapshot(cid, allowed)

    def _summary_rows(self, cid: str, release: SummaryRelease) -> tuple[list[dict[str, Any]], str, set[str]]:
        """A whole summary snapshot only within the interactive visit and deadline bounds.

        Larger reads page through a collection query with its continuation;
        this never returns some of the rows as if they were all of them.
        """
        from ..query_engine.runtime import (
            Deadline,
            QueryLimits,
            charge_queued_record_visits,
            current_deadline,
            records_deadline,
            records_refusal,
        )
        limits = QueryLimits()
        if release.released > limits.max_row_visits:
            raise collections.CollectionError(
                "QUERY_COST_LIMIT", "summary rows exceed one bounded read; page them with a collection query",
                {"released_rows": release.released, "max_row_visits": limits.max_row_visits})
        # A Records query's deadline bounds its whole read, decode included, and refuses as its routed
        # read does. Any other whole read keeps one interactive read's bound on its fetch alone.
        query = current_deadline()
        deadline = query or Deadline(limits.timeout_ms)

        def check():
            if (expired := deadline.expired()) is None:
                return
            if query is not None:
                raise records_refusal(expired, query)
            raise collections.CollectionError(
                "QUERY_TIMEOUT", f"summary rows exceed one bounded read ({expired.message}); "
                "page them with a collection query", {"timeout_ms": deadline.cpu_ms, "wall_ms": deadline.wall_ms})

        # A release that varies by row charged each of the collection's rows to this Records read once, as its
        # decisions visited them. The payload pass and the typed values add nothing more (design D11).
        records = records_deadline()
        paid = release.row_ids is not None and records is not None and records.summary_rows.pop(cid, None) is not None
        rows = []
        if release.released and self.conn.execute("SELECT derived FROM collections WHERE collection_id=?",
                                                  (cid,)).fetchone()[0]:
            from .derived_rows import refused

            # The store holds none of a derived collection's rows, so this read would answer none of them.
            raise refused("a whole-collection row read", repair="read its rows with a collection query: "
                          + capabilities.active_call_text("record_memory", {"action": "query", "query": {"version": 1}}))
        if release.released:
            if not paid:
                charge_queued_record_visits(release.rows)
            with closing(self.conn.execute("SELECT * FROM items WHERE collection_id=? ORDER BY row_id", (cid,))) as cursor:
                names = [column[0] for column in cursor.description]
                row_id = names.index("row_id")
                while batch := cursor.fetchmany(512):
                    check()
                    rows.extend(dict(zip(names, row, strict=True)) for row in batch
                                if release.row_ids is None or row[row_id] in release.row_ids)
        rows.sort(key=_key_order)
        held = {subject.row_id for subject, decision in release.held if decision.level >= 6}
        if records is not None and not paid:
            from . import typed_storage

            charge_queued_record_visits(sum(row["encoding"] != typed_storage.JSON_V1 for row in rows))
        rows, snapshot = self.field_rows(cid, rows, release.snapshot, check=check if query else lambda: None)
        return rows, snapshot, held


def input_order(manifest: collections.CollectionManifest) -> Callable[[Mapping[str, Any]], tuple]:
    """The key of the order a collection's rows reach every legacy reader, over ``items`` columns.

    A markdown log keeps its declared insertion order. Summary rows go by item key: a converted
    row keeps its old item file path, which need not follow it. Other rows go by view path, then
    item key.
    """
    if manifest.storage.strategy == "markdown-log":
        sign = -1 if manifest.storage.descriptor.get("insertion") == "newest-first" else 1
        return lambda row: (sign * row["created_txn"], sign * row["row_id"])
    return _key_order if manifest.view_mode == SUMMARY else _view_order


def input_order_sql(manifest: collections.CollectionManifest) -> str:
    """`input_order` as an ORDER BY over an ``items`` relation named ``i``; SQLite orders text by code point too."""
    if manifest.storage.strategy == "markdown-log":
        direction = "DESC" if manifest.storage.descriptor.get("insertion") == "newest-first" else "ASC"
        return f"i.created_txn {direction}, i.row_id {direction}"
    return "i.item_key" if manifest.view_mode == SUMMARY else "coalesce(i.view_path,''), i.item_key"


def _view_order(row: Mapping[str, Any]) -> tuple[str, str]:
    return row["view_path"] or "", row["item_key"]


def _key_order(row: Mapping[str, Any]) -> tuple[str]:
    return (row["item_key"],)


def resolve_bound_membership(root: Path, identity: str, candidate: policy.Policy,
                             logical_vault_id: str) -> authority.SessionMembership | None:
    """Resolve dark-store grant subjects through the explicit trusted binding."""
    from .preview import bound_writer

    writer = bound_writer(root)
    if writer is not None:
        writer._require_operation_context()
        cache = writer.handle.release_cache
        cache.check()
        subject = cache.point(identity, include_sensitivity=bool(candidate.class_scope_ids))
        if subject is not None:
            subject = _bound(subject, logical_vault_id)
            return authority.SessionMembership(identity, subject.basis.fingerprint,
                                                cache.scopes(subject, candidate))
    if context_refs.parse_ref(identity) is not None:
        raise authorization_session_lifecycle.AuthorizationSessionUnavailable
    return None
