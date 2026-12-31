"""Passive single-record candidates shared by preparation and publication."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field

from .. import context_refs, origin_bindings, planning, provenance, record_formats, records
from .. import structured_collections as collections
from ..governance import connector_boundary, egress
from . import connection, edit_back, link_values, related_pages, row_binding, timeline, views


@dataclass
class PreparedRecord:
    name: str
    collection: str
    arguments: dict
    manifest: object
    store_identity: dict
    container_hash: str
    key: str
    values: dict
    body: str
    before: dict | None
    resumed: dict | None
    held_basis: dict | None
    hold_candidate: dict
    changes: dict | None = None
    delete_fields: tuple = ()
    prior_values: dict | None = None
    supplied_body: str | None = None
    # The names of the values that an add sent, before a type's defaults join them, and whether it sent a body.
    sent: tuple = ()
    body_sent: bool = False
    error: collections.CollectionError | None = None
    origin: object = None
    adoption: object = None
    guards: list = field(default_factory=list)
    request_hash: str | None = None
    recheck_in_leaf: bool = False
    link_notes: dict = field(default_factory=dict)
    related_notes: dict = field(default_factory=dict)
    timeline: timeline.Write | None = None
    # The older version that the caller named for this update (`named_row`), for the receipt.
    named_version: str | None = None
    # Each exact type conversion that the write's own values took, for its reply.
    coerced: list = field(default_factory=list)


def when_given(**arguments):
    """The timeline arguments a caller gave, for a request's identity."""
    return {name: value for name, value in arguments.items() if value is not None}


@dataclass(frozen=True)
class DetachedResume:
    path: str | None = None
    raw: bytes | None = None
    guard: object = None
    native: object = None
    error: Exception | None = None


def bind_arguments(signature, *args, **kwargs):
    """Bind the writer's own defaults and validate its arguments before reading a candidate."""
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    arguments = dict(bound.arguments)
    arguments.pop("self", None)
    collection = arguments.pop("collection")
    records._validate_why(arguments["why"])
    records._validate_hold(arguments["hold"])
    return collection, arguments


def from_snapshot(writer, name, collection, arguments):
    """Read a candidate in the controller's passive snapshot; return no live resource."""
    action = "append" if name == "append_record" else arguments["operation"]
    # These private controls do not belong to the canonical request identity.
    public = {key: value for key, value in arguments.items()
              if key not in ("request_id", "_prepare", "_validate_inputs")
              # The timeline arguments join the identity only when given, so a request without them hashes as before.
              and not (key in timeline.ARGUMENTS and value is None)}
    _identity, _digest, replay, row, manifest, declared = writer._identified_collection(
        action, collection, public, arguments["request_id"])
    if replay is not None:
        return None, replay
    if (declaring_now := declaration(manifest)) is not None:
        declaring_now.require_current(manifest, writer._container(row))
    manifest = as_declared(manifest)
    writer._rows_writable(manifest, action, timeline_given=timeline.given(public))
    prepare = append if name == "append_record" else update
    candidate = prepare(writer, row, manifest, declared, {**arguments, **deepcopy(public)})
    candidate.collection = collection
    candidate.request_hash = _digest
    return candidate, None


def observe(writer, candidate):
    if candidate.adoption is not None:
        candidate.adoption = writer._observe_detached_resume(candidate.manifest, candidate.resumed,
                                                            admitted=candidate.adoption)


def acquire(root, candidate, *, lifetime):
    if candidate.error is not None:
        return
    try:
        candidate.origin = origin_bindings.acquire_origin_inputs(root, candidate.body,
            before_source=candidate.before["body"] if candidate.name == "update_record" else None,
            lifetime=lifetime)
    except provenance.OriginError as error:
        refused = collections.CollectionError(error.code, error.reason)
        if candidate.name != "append_record":
            raise refused from error
        candidate.error = refused


def requires_acquisition(candidate):
    """Use the authoring protocol parser before retaining direct mutation authority."""
    try:
        return origin_bindings._authored_origin(candidate.body,
            candidate.before["body"] if candidate.name == "update_record" else None) is not None
    except provenance.OriginError:
        return True  # Acquisition preserves the leaf's existing origin-error disposition.


def legacy_origin(root, candidate):
    """Keep existing staging-preview callers on their original synchronous origin contract."""
    try:
        return origin_bindings.prepare_origin_inputs(root, candidate.body,
            before_source=candidate.before["body"] if candidate.name == "update_record" else None)
    except provenance.OriginError as error:
        raise collections.CollectionError(error.code, error.reason) from error


# Set while a request's guards were read for it from an `item_id`, which binds them again on every attempt.
_GUARDS_REBOUND = ContextVar("record_guards_rebound", default=False)


@contextmanager
def guards_rebound():
    """Mark the guards of the writes in this block as read for the caller, not pinned by it."""
    token = _GUARDS_REBOUND.set(True)
    try:
        yield
    finally:
        _GUARDS_REBOUND.reset(token)


# The key and the id of the row that a request's update names by `item_id`, which can be stale.
_NAMED_ROW: ContextVar[tuple[str, str] | None] = ContextVar("record_named_row", default=None)


@contextmanager
def named_row(key: str, item_id: str):
    """Mark the update of the row `key` in this block as named by `item_id`, at the version that the id carries.

    `update` then holds the whole merged edit to that version (`row_binding.named_version`), so the save, a resumed
    candidate and a busy check decide a stale id alike. The id is no argument of the leaf: it would change the
    request's identity.
    """
    token = _NAMED_ROW.set((key, item_id))
    try:
        yield
    finally:
        _NAMED_ROW.reset(token)


@dataclass(frozen=True)
class Declaration:
    """The manifest that a row save's new fields make, and the `revise` arguments that store it.

    A check of the row carries no `revision`: it reads a refusal and stores nothing.
    """

    manifest: collections.CollectionManifest
    revision: Mapping[str, str] | None = None

    def require_current(self, manifest, container_hash):
        """Refuse as retryable when another save moved the collection after the draft."""
        if self.revision is not None and (
                manifest.manifest_version.hash != self.revision["expected_manifest_hash"]
                or container_hash != self.revision["expected_container_hash"]):
            raise connection.basis_moved("the collection changed after its new fields were drafted")


# The declaration that row saves are prepared under, and that a save commits (`declaring`).
_DECLARING: ContextVar[Declaration | None] = ContextVar("record_declaring", default=None)


@contextmanager
def declaring(manifest: collections.CollectionManifest, revision: Mapping[str, str] | None = None):
    """Prepare each row save of its collection in this block under `manifest`, not stored yet.

    A save that declares fields (`new_fields`) checks its row under the manifest that its fields
    make, parsed in memory. With `revision`, the save's own transaction stores that manifest before
    the row (`CollectionWriter._declare_fields`), so a refused row leaves the stored one as it was.
    """
    token = _DECLARING.set(Declaration(manifest, revision))
    try:
        yield
    finally:
        _DECLARING.reset(token)


def declaration(manifest) -> Declaration | None:
    """The declaration that a row save of `manifest`'s collection carries, or None."""
    found = _DECLARING.get()
    if found is None or found.manifest.collection_id != manifest.collection_id:
        return None
    return found


def as_declared(manifest):
    """The manifest that a row save is prepared under: the one it declares, else `manifest`."""
    found = declaration(manifest)
    return manifest if found is None else found.manifest


def recheck_snapshot(writer, candidate):
    """Reauthorize and compare canonical data in the controller's fresh final snapshot."""
    row, manifest, declared = writer._collection(candidate.collection)
    recheck_selected(writer, candidate, row, as_declared(manifest), declared)


def recheck_selected(writer, candidate, row, manifest, declared):
    """Recheck against the leaf's already authorized selection, without another snapshot."""
    writer._rows_writable(manifest, "append" if candidate.name == "append_record" else candidate.arguments["operation"])
    if views.store_identity(writer.connection) != candidate.store_identity:
        raise connection.CollectionStoreError("COLLECTION_STORE_INPUT_CHANGED", "record store instance changed")
    current = writer._item(manifest.collection_id, candidate.key)
    if not _GUARDS_REBOUND.get():
        # A guard the caller pinned keeps its own refusal: a replay would only fail that guard again.
        if candidate.arguments.get("expected_container_hash") is not None:
            records._expect_hash(candidate.arguments["expected_container_hash"], writer._container(row), "container")
        if candidate.name == "update_record":
            records._expect_hash(candidate.arguments["expected_item_version"],
                                 None if current is None else writer._version(current), "item")
    if (writer._container(row) != candidate.container_hash
            or manifest.manifest_version != candidate.manifest.manifest_version
            or current != candidate.before
            or writer._held(manifest.collection_id, candidate.arguments["held"], corrections=True) != candidate.held_basis):
        raise connection.basis_moved("record candidate basis changed")
    if candidate.error is None:
        # Graph and policy reads can change without this collection's container changing.
        append = candidate.name == "append_record"
        fresh = writer._validate(manifest, declared, candidate.key, candidate.values,
            before=candidate.prior_values,
            operation="append" if append else candidate.arguments["operation"],
            written=None if append else candidate.changes)
        if fresh != candidate.values:
            raise connection.basis_moved("record candidate values changed")


def recheck_native(writer, candidate):
    for guard in candidate.guards:
        guard.recheck(writer.root)
    if candidate.adoption is not None and candidate.adoption.native is not None:
        observed = candidate.adoption
        fresh = edit_back.dependency_inputs(writer.root, [{"path": observed.path, "kind": "item"}],
            limit=1, byte_limit=record_formats._MAX_ITEM_BYTES)
        if fresh != observed.native:
            raise connection.basis_moved("detached source changed after observation")


def _canonical_links(links, candidate, *, written=None):
    """Store each written link value as its page's stable ref; the request keeps what the caller supplied."""
    if links is not None:
        candidate.values = links.apply(candidate.values, written=written)
        candidate.link_notes = links.notes()


def append(writer, row, manifest, declared, arguments):
    # A malformed or late time refuses the request before anything is held.
    effective, stated = timeline.effective_of(arguments.get("effective_at"), now=dt.datetime.now(dt.UTC))
    item, item_key, body = arguments["item"], arguments["item_key"], arguments["body"]
    held_basis = resumed = writer._held(manifest.collection_id, arguments["held"], corrections=True)
    if (resumed and resumed["kind"] == "view-correction" and manifest.storage.strategy == "markdown-log"
            and resumed["candidate"].get("action") == "view-edit"):
        resumed = {**resumed, "candidate": edit_back.resumed_append(writer, resumed, manifest)}
    if (item is None and resumed is None) or (item is not None and not isinstance(item, Mapping)):
        raise collections.CollectionError("INVALID_ITEM", "item must be an object")
    values = (records._held_item(writer.root, manifest, resumed["candidate"].get("item", {}), item or {})
              if resumed else item)
    if resumed and resumed["candidate"]["action"] != "append":
        raise records._held_not_found()
    if resumed and resumed["kind"] == "view-correction" and resumed["code"] != edit_back.UNBOUND:
        raise records._held_not_found()
    if item_key is None and resumed and resumed["kind"] == "view-correction":
        item_key = resumed["candidate"].get("item_key")
    if body is None and resumed:
        body = resumed["candidate"].get("body")
    body_sent = body is not None
    if body is None:
        body = ""
    records._validate_body(body)
    records._refuse_excluded_authored_names(values)
    coerce = planning.coerce_supplied if declared.kind == "intended" else records.coerce_supplied
    values, coerced = coerce(manifest, values)
    if manifest.storage.strategy == "markdown-log" and body:
        raise collections.CollectionError("UNREPRESENTABLE_RECORD_BODY", "markdown-log storage cannot represent item bodies")
    sent = tuple(values)
    if declared.kind == "intended":
        values = planning.normalize_item(values, vault_root=writer.root,
            validate_motivation=planning.motivation_is_governed(manifest))
    key = (records._validate_item_key(item_key, manifest=manifest, candidate=values) if item_key
           else collections.derived_item_key(manifest, values) or str(uuid.uuid4()))
    candidate = PreparedRecord("append_record", manifest.collection_id, arguments, manifest,
        views.store_identity(writer.connection), writer._container(row), key, values, body,
        writer._item(manifest.collection_id, key), resumed, held_basis, {}, sent=sent, body_sent=body_sent)
    candidate.timeline = timeline.Write(effective, stated, {})
    candidate.coerced = coerced
    try:
        candidate.values = writer._validate(manifest, declared, key, values)
        _canonical_links(link_values.for_write(writer, manifest), candidate)
        candidate.body, _ = records._normalize_item_origin(writer.root, manifest, key=key, values=candidate.values,
            body=body, prior_body=None, item_path=lambda: None, render=lambda value: value,
            prepare_inputs=False, _canonical_owner=True)
        candidate.adoption = writer._admit_detached_resume(manifest, resumed)
    except collections.CollectionError as error:
        candidate.error = error
    if candidate.error is None and candidate.before is None:
        # A new row only: a replay of an existing row, and every update, create nothing to look up.
        found = related_pages.for_write(writer, manifest, [(key, candidate.values)])
        candidate.related_notes = found.notes() if found is not None else {}
    candidate.hold_candidate = {"action": "append", "item": dict(candidate.values), "item_key": item_key,
        "body": candidate.body, "guards": {"expected_container_hash": arguments["expected_container_hash"]}}
    return candidate


def update(writer, row, manifest, declared, arguments):
    from .writer import _natural_key

    effective, stated = timeline.effective_of(arguments.get("effective_at"), now=dt.datetime.now(dt.UTC))
    corrects = arguments.get("corrects")
    key = records._validate_item_key(arguments["item_key"], manifest=manifest, candidate=arguments["changes"], for_edit=True)
    before = writer._item(manifest.collection_id, key)
    if before is None:
        raise collections.CollectionError("RECORD_NOT_FOUND", "record key does not exist")
    resumed = writer._held(manifest.collection_id, arguments["held"], corrections=True)
    changes, delete_fields, body = arguments["changes"], arguments["delete_fields"], arguments["body"]
    if declared.kind != "intended":  # Planning clears a field by a null value, and checks that name itself.
        records.require_declared_deletions(manifest, delete_fields)
    operation, refresh = arguments["operation"], arguments["refresh_presentation"]
    if resumed:
        value = resumed["candidate"]
        if resumed["kind"] == "view-correction":
            value = edit_back.resumed_update(writer, resumed, manifest, before)
        if value["action"] != "update" or value["item_key"] != key:
            raise records._held_not_found()
        if changes is not None and not isinstance(changes, Mapping):
            raise collections.CollectionError("INVALID_RECORD_CHANGES", "changes must be a non-empty object")
        changes, delete_fields = records.resumed_update_fields(
            value.get("changes", {}), value.get("delete_fields", ()), {} if changes is None else changes, delete_fields)
        body = value.get("body") if body is None else body
    if body and manifest.storage.strategy == "markdown-log":
        raise collections.CollectionError("UNREPRESENTABLE_RECORD_BODY", "markdown-log storage cannot represent item bodies")
    if changes is None and corrects is not None:
        changes = {}  # A correction may only re-date the point it corrects.
    if not isinstance(changes, Mapping) or (not changes and not delete_fields and body is None and not refresh
                                            and corrects is None):
        raise collections.CollectionError("INVALID_RECORD_CHANGES", "changes must be a non-empty object")
    if refresh and manifest.record_presentation is None and manifest.item_presentation is None:
        raise collections.CollectionError("INVALID_RECORD_PRESENTATION", "collection has no presentation recipe")
    named = _NAMED_ROW.get()
    named_version = row_binding.named_version(
        writer, before, named[1], written=(*changes, *delete_fields), body_given=body is not None, corrects=corrects,
    ) if named is not None and named[0] == key else None
    records._refuse_excluded_authored_names(changes)
    coerce = planning.coerce_supplied if declared.kind == "intended" else records.coerce_supplied
    changes, coerced = coerce(manifest, changes)
    old_values = json.loads(before["values_json"])
    final = dict(old_values)
    if declared.kind == "intended":
        if operation == "triage":
            # Planning fixes the triage fields and nullable relation fields in its public protocol.
            if (not changes or set(changes) - planning.TRIAGE_FIELDS
                    or any(value is None and name not in {"area", "parent"} for name, value in changes.items())):
                raise collections.CollectionError("INVALID_PLAN_ARGUMENTS", "triage transition is invalid")
            if not planning.triage_eligible(old_values):
                raise collections.CollectionError("INVALID_PLAN", "triage requires an active deliverable plan")
        changes, deleted = planning._normalize_changes(manifest, changes)
        delete_fields = tuple(set(delete_fields) | set(deleted))
    for name in delete_fields:
        final.pop(name, None)
    final.update(changes)
    # The no-change guard compares what would be stored: a title that names the page a stored ref names is no change.
    links = link_values.for_write(writer, manifest)
    if links is not None:
        final = links.apply(final, written=changes)
    final_body = before["body"] if body is None else body
    records._validate_body(final_body)
    change = (egress.reference_text(old_values, before["body"]),
              egress.reference_text(final, final_body))
    if any(connector_boundary.overwrites_hidden_references(writer.root, [change])):
        raise records.hidden_reference_refused()
    # A ref that an earlier release stored in the other scheme is no change either.
    unchanged = context_refs.stored_values(final) == context_refs.stored_values(old_values)
    if declared.kind == "intended" and unchanged and final_body == before["body"]:
        raise collections.CollectionError("INVALID_PLAN", "Planning update does not change authored state")
    records._expect_hash(arguments["expected_container_hash"], writer._container(row), "container")
    records._expect_hash(arguments["expected_item_version"], writer._version(before), "item")
    candidate = PreparedRecord("update_record", manifest.collection_id, arguments, manifest,
        views.store_identity(writer.connection), writer._container(row), key, final, final_body, before,
        resumed, resumed, {}, changes=dict(changes), delete_fields=tuple(delete_fields), prior_values=old_values,
        supplied_body=body, named_version=named_version)
    candidate.coerced = coerced
    try:
        candidate.values = writer._validate(manifest, declared, key, final, before=old_values, operation=operation,
                                            written=changes)
    except collections.CollectionError as error:
        if resumed and resumed["kind"] == "view-correction":
            raise
        candidate.error = error
    else:
        if refresh and not changes and not delete_fields and body is None:
            projection = writer.connection.execute(
                "SELECT COALESCE(pending_sha256,published_sha256) FROM projection_state WHERE path=?",
                (before["view_path"],)).fetchone()
            with views.presentation_resolver(writer.connection, writer.root, manifest, operation=writer._operation,
                    observe_read=candidate.guards.append) as resolver:
                rendered = record_formats.render_markdown_item(manifest, candidate.values, key, final_body,
                    resolve_relationship=resolver, view_stamp=views.stamp(candidate.store_identity,
                        before["row_version"], before["payload_hash"]))
            if projection and projection[0] == hashlib.sha256(rendered.encode()).hexdigest():
                raise collections.CollectionError("NOOP_RECORD_PRESENTATION", "managed presentation is already current")
        _canonical_links(links, candidate, written=changes)
        candidate.timeline = timeline.place_update(writer.connection, before["row_id"], current=old_values,
            values=candidate.values, named=(*changes, *delete_fields), effective=effective, stated_time=stated,
            corrects=corrects)
        # A past point leaves the current value as it is, so the version and its recheck keep that value.
        kept = {name for name, placement in candidate.timeline.placements.items() if placement == timeline.PAST}
        candidate.values = candidate.timeline.values
        candidate.changes = {name: value for name, value in candidate.changes.items() if name not in kept}
        candidate.delete_fields = tuple(name for name in candidate.delete_fields if name not in kept)
        writer._twins(manifest.collection_id, key, _natural_key(manifest, candidate.values))
        candidate.body, _ = records._normalize_item_origin(writer.root, manifest, key=key, values=candidate.values,
            body=final_body, prior_body=before["body"], item_path=lambda: None, render=lambda value: value,
            prepare_inputs=False, _canonical_owner=True)
    candidate.hold_candidate = {"action": "update", "item_key": key, "changes": dict(changes),
        "delete_fields": list(delete_fields), "body": body,
        "guards": {"expected_container_hash": arguments["expected_container_hash"],
                   "expected_item_version": arguments["expected_item_version"]}}
    return candidate
