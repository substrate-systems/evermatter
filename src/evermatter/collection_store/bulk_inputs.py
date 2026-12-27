"""Detach bounded bulk candidates through the existing Records validators."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import ChainMap
from copy import deepcopy
from dataclasses import dataclass, field

from .. import context_refs, origin_bindings, provenance, records
from .. import structured_collections as collections
from ..governance import connector_boundary, egress
from ..kbdir import managed_join
from . import (
    link_values,
    record_inputs,
    related_pages,
    summary,
    timeline,
    tokens,
    typed_storage,
    version_sources,
    views,
)


@dataclass
class PreparedBulk:
    manifest: object
    before_hash: str
    batch_id: str
    candidates: list
    occupied: dict
    store_identity: dict
    request_hash: str
    arguments: dict
    result: dict | None = None
    plans: list | None = None
    source_inputs: list | None = None
    origins: list | None = None
    source_guards: dict | None = None
    link_notes: dict = field(default_factory=dict)
    related: related_pages.RelatedPages | None = None
    #: Each written row's effective time, by key.
    timeline: dict = field(default_factory=dict)


def validate(rows, why, source, on_reject):
    from .writer import BULK_UPSERT_MAX_ROWS

    records._validate_why(why)
    if on_reject not in {"abort", "skip"} or not isinstance(rows, list | tuple):
        raise collections.CollectionError("INVALID_BULK_ROWS", "rows must be a list and on_reject abort or skip")
    if (size := records.bulk_size_refusal(rows, BULK_UPSERT_MAX_ROWS)) is not None:
        raise size
    if source is not None and type(source) is not str:
        raise collections.CollectionError("INVALID_BULK_ROWS", "source must be a string")


def detach(writer, collection, arguments):
    """Read the candidate basis without starting publication or acquiring original bytes."""
    public = {name: arguments[name] for name in ("rows", "why", "expected_container_hash", "source", "on_reject")}
    public.update(record_inputs.when_given(effective_at=arguments.get("effective_at")))
    with writer.read_snapshot(mutation=True):
        _identity, _digest, replay, row, manifest, _ = writer._identified_collection(
            "bulk_upsert", collection, public, arguments["request_id"], facade_profile="records")
        if replay is not None:
            return None, replay
        arguments = {**arguments, **deepcopy(public)}
        writer._rows_writable(manifest, "bulk_upsert", timeline_given=timeline.given(public))
        now = dt.datetime.now(dt.UTC)
        # A malformed or late batch time refuses the call; a row's own time refuses only that row.
        batch = timeline.effective_of(arguments.get("effective_at"), now=now)
        before = writer._container(row)
        records._expect_hash(arguments["expected_container_hash"], before, "container")
        occupied = (dict(writer.handle.release_cache.state(manifest.collection_id).occupied_path_keys)
                    if manifest.item_filename and manifest.storage.strategy != "markdown-log"
                    and manifest.view_mode != summary.SUMMARY else {})
        links = link_values.for_write(writer, manifest)
        candidates = prepare(writer, manifest, arguments["rows"], arguments["source"], arguments["_import"], links,
                             batch=batch, now=now)
        _refuse_late(writer, candidates)
        identity = views.store_identity(writer.connection)
        # An import job reports itself, not each batch, so only a direct bulk upsert has a reply to list pages in.
        related = None if arguments["_import"] is not None else related_pages.for_write(
            writer, manifest, [(c.key, c.values) for c in candidates if c.error is None and c.before is None])
    return PreparedBulk(manifest, before, uuid.uuid4().hex[:12], candidates, occupied, identity,
                        _digest, arguments, link_notes=links.notes() if links is not None else {},
                        related=related), None


def _refuse_late(writer, candidates):
    """Reject each row that would change a field at a time before that field's latest point (D3).

    Every row is checked, also when several name one stored row, so a later duplicate never hides an earlier one.
    """
    # Only a stated time can lie before a field's latest point; a row that states none takes its write time.
    checked = [candidate for candidate in candidates
               if candidate.error is None and candidate.effective[1]
               and (candidate.before or candidate.retracted) is not None]
    late = timeline.late_fields(writer.connection, [((candidate.before or candidate.retracted)["row_id"],
                                                     candidate.values, candidate.effective[0]) for candidate in checked])
    for position, fields in late.items():
        candidate, error = checked[position], timeline.before_current(fields)
        candidate.error = records._bulk_reject(candidate.index, error.code, str(error), **error.details, **candidate.base)


def acquire(root, prepared, *, why, on_reject, lifetime):
    """Finalize ordered outcomes outside SQL; failed inputs never claim a key or filename."""
    manifest = prepared.manifest
    seen, source_guards = {}, {}
    outcomes, plans, source_inputs, origins = [], [], [], []
    occupied = ChainMap({}, prepared.occupied)
    is_log = manifest.storage.strategy == "markdown-log"
    has_sources = records._bulk_sources_field(manifest)
    for candidate in prepared.candidates:
        index = candidate.index
        if candidate.error is not None:
            outcomes.append(candidate.error)
            continue
        values, body, resolved = candidate.values, candidate.body, candidate.source
        key, base, before = candidate.key, candidate.base, candidate.before
        if candidate.derived and key in seen:
            outcomes.append(records._bulk_reject(index, "DUPLICATE_ROW_KEY",
                "an earlier row in this request already holds this natural key", duplicate_of=seen[key], **base))
            continue
        if candidate.conflict:
            outcomes.append(records._bulk_reject(index, "RECORD_NATURAL_KEY_CONFLICT",
                "an existing item already holds this natural key under another identity",
                item_keys=candidate.conflict, **base))
            continue
        effective = body if body is not None else before["body"] if before else ""
        try:
            effective, _ = records._normalize_item_origin(root, manifest, key=key, values=values, body=effective,
                prior_body=before["body"] if before else None, item_path=lambda: None, render=lambda value: value,
                prepare_inputs=False, _canonical_owner=True)
            origin = origin_bindings.acquire_origin_inputs(root, effective,
                before_source=before["body"] if before else None, lifetime=lifetime)
        except (collections.CollectionError, provenance.OriginError) as error:
            if isinstance(error, provenance.OriginError):
                error = collections.CollectionError(error.code, error.reason)
            outcomes.append(records._bulk_error_row(index, error))
            continue
        if before and before["payload_hash"] == tokens.payload_hash(manifest.schema.version, key, values, effective):
            if candidate.derived:
                seen[key] = index
            outcomes.append({"index": index, **base, "outcome": "unchanged"})
            continue
        rationale = f"{why} | bulk {prepared.batch_id} {index + 1}/{len(prepared.candidates)}" + (
            "" if has_sources else f" src {resolved.path}")
        if len(rationale.encode()) > records._MAX_WHY_BYTES or "\n" in rationale:
            outcomes.append(records._bulk_reject(index, "AUDIT_RATIONALE_TOO_LONG",
                "the audit rationale for this row exceeds its bound", **base))
            continue
        if candidate.derived:
            seen[key] = index
        if before:
            path = before["view_path"]
        elif is_log:
            path = f"{manifest.storage.source}#{key}"
        elif manifest.view_mode == summary.SUMMARY:
            path = None
        else:
            path = (collections.render_item_path(manifest, values, key, occupied_path_keys=occupied)
                    if manifest.item_filename else f"{manifest.storage.source}/{key}.md")
        if path is not None:
            occupied[collections._portable_path_key(path)] = 1
        source_guards[resolved.path] = resolved.guard
        write = prepared.timeline[key] = timeline.Write(*candidate.effective, values)
        write.place(timeline.changed(values, candidate.prior))
        # A retracted row is the predecessor of its revival: the write names its version, never its content.
        predecessor = before or candidate.retracted
        plans.append((key, values, effective, path, predecessor, resolved.path))
        source_inputs.append(version_sources.effect_input(key,
            tokens.payload_hash(manifest.schema.version, key, values, effective), effective,
            predecessor, explicit=[resolved], prepared=origin))
        if origin is not None:
            origins.append(origin)
        outcomes.append({"index": index, **base, "outcome": "updated" if before else "inserted"})
    # nosemgrep: ep-word-search -- The bulk receipt protocol fixes these outcome names; row fields stay declared data.
    counts = {name: sum(outcome["outcome"] == name for outcome in outcomes)
              for name in ("inserted", "updated", "unchanged", "rejected")}
    prepared.result = dict(operation="bulk_upsert", collection_id=manifest.collection_id, batch_id=prepared.batch_id,
        committed=False, on_reject=on_reject, rows=outcomes, counts=counts,
        before_container_hash=prepared.before_hash, after_container_hash=prepared.before_hash)
    prepared.plans, prepared.source_inputs = plans, source_inputs
    prepared.origins, prepared.source_guards = origins, source_guards
    return prepared


@dataclass
class Candidate:
    index: int
    error: dict | None = None
    values: dict | None = None
    body: str | None = None
    source: records.ResolvedSource | None = None
    key: str | None = None
    natural_key: str | None = None
    derived: bool = False
    before: dict | None = None
    retracted: dict | None = None
    prior: dict | None = None  # the values of the version the row last held, current or retracted
    conflict: list[str] | None = None
    effective: tuple | None = None  # (Effective, stated)

    @property
    def base(self):
        return {"item_key": self.key, "identity": "natural-key" if self.derived else "generated",
                "source": self.source.path}


def prepare(writer, manifest, rows, source, settlement=None, links=None, *, batch=None, now=None) -> list[Candidate]:
    """Resolve row values once, then fetch touched identities together under the caller's snapshot."""
    from .writer import _natural_key, _refuse_view_stamp

    candidates, cache = [], {}
    is_log = manifest.storage.strategy == "markdown-log"
    unnamed = settlement.unnamed(manifest) if settlement is not None else frozenset()
    for index, raw in enumerate(rows):
        candidate = Candidate(index)
        candidates.append(candidate)
        shape = records.bulk_row_shape_refusal(
            index, raw, records._BULK_ROW_KEYS if settlement else records._BULK_STORE_ROW_KEYS)
        if shape is not None:
            candidate.error = shape
            continue
        body = raw.get("body")
        reference = records.bulk_row_reference(raw, source)
        try:
            candidate.effective = (batch if raw.get("effective_at") is None
                                   else (timeline.stated(raw["effective_at"], now=now), True))
            records._refuse_excluded_authored_names(raw["item"])
            _refuse_view_stamp(manifest, raw["item"])
            if body is not None:
                records._validate_body(body)
                if body and is_log:
                    raise collections.CollectionError("UNREPRESENTABLE_RECORD_BODY",
                                                      "markdown-log storage cannot represent item bodies")
            if reference is None:
                candidate.error = records.bulk_source_required(index)
                continue
            resolved = (settlement.source if settlement is not None else
                        records._resolve_bulk_source(writer.root, reference, writer._operation.allows_file, cache))
            if resolved is None:
                candidate.error = records._bulk_reject(index, "SOURCE_NOT_FOUND",
                    "source is not a preserved Sources or Evidence page; give that page's vault path, such as "
                    f"{managed_join('Sources/<folder>/<name>.md')}, not its title or a link", source=reference)
                continue
            if settlement is None:
                # An import's settlement cites its job's own Source, which the job's start and batches check.
                writer._operation.require_identified_sources((resolved,))
            values = (settlement.prepared_row(index, manifest, reference, resolved, raw["item"])
                      if settlement is not None else None)
            if values is None:
                values = records._bulk_row_values(manifest, raw["item"], resolved.path, root=writer.root,
                                                  kept=unnamed)
        except collections.CollectionError as error:
            candidate.error = records._bulk_error_row(index, error)
            continue
        derived = collections.derived_item_key(manifest, values)
        candidate.key = records._validate_item_key(derived or str(uuid.uuid4()))
        candidate.natural_key = _natural_key(manifest, values)
        candidate.values, candidate.body, candidate.source = (
            values if links is None else links.apply(values)), body, resolved
        candidate.derived = derived is not None
    _current(writer, manifest.collection_id, candidates)
    if settlement is None:  # An import's file decides what its rows hold, and a refusal could stop its refresh.
        for candidate in candidates:
            if (candidate.error is None and not candidate.conflict and candidate.derived and candidate.before is not None
                    and candidate.before["natural_key"] not in (None, candidate.natural_key)):
                candidate.error = records._bulk_reject(candidate.index, "RECORD_NATURAL_KEY_CONFLICT",
                                                       records.KEY_MOVED_ON, **candidate.base)
    else:
        _keep_unnamed(writer.root, manifest, candidates, unnamed, links)
        _refuse_hidden_names(writer.root, manifest, candidates)
    _keep_hidden_references(writer.root, candidates)
    return candidates


def _refuse_hidden_names(root, manifest, candidates):
    """Reject each new row of an import whose page would be named after text that the job's caller does not read in full.

    The rows of an import are the text of a stored file. The rows of a direct bulk write are the caller's own words.
    """
    if manifest.storage.strategy == "markdown-log" or manifest.view_mode == summary.SUMMARY:
        return  # Its rows have no page of their own.
    hides_part_of = egress.title_hider(root)
    for candidate in candidates:
        if (candidate.error is None and candidate.before is None
                and collections.names_hidden_text(manifest, candidate.values, hides_part_of)):
            candidate.error = records._bulk_reject(
                candidate.index, collections.HIDDEN_NAME, collections.HIDDEN_NAME_REASON)


def _keep_hidden_references(root, candidates):
    """Reject each row whose replacement puts the marker over a reference that the writer cannot open."""
    if not egress.caller_restricted(root):
        return  # The owner's bulk write collects no row text.
    replaced = [candidate for candidate in candidates if candidate.error is None and candidate.before is not None]
    overwritten = connector_boundary.overwrites_hidden_references(root, [
        (egress.reference_text(candidate.prior, candidate.before["body"]),
         egress.reference_text(candidate.values, candidate.before["body"] if candidate.body is None else candidate.body))
        for candidate in replaced])
    for candidate, refused in zip(replaced, overwritten, strict=True):
        if refused:
            candidate.error = records._bulk_reject(
                candidate.index, "WRITE_REFUSED",
                f"{connector_boundary.HIDDEN_REFERENCE_REFUSAL} {connector_boundary.HIDDEN_REFERENCE_REMEDY}")


def _keep_unnamed(root, manifest, candidates, unnamed, links):
    """An import changes only the fields its mapping names (OpenSpec keep-fields-an-import-does-not-name).

    A current row keeps each field in ``unnamed``, and a named field the file row lacks stays cleared. When that
    changes the row, its ``sources`` links gain the file's; a file that states what the row holds writes nothing.
    Preparation let a required field in ``unnamed`` be absent, so the merged row takes that check, and a row that
    matches no current row must supply it as any new row does. A retracted row has no ``before``, so its revival takes
    the file's row alone. The merge follows the import's own preparation, so an export member's log still hashes the
    file's row. A direct bulk upsert passes no settlement, and it and a derived collection replace rows wholesale.
    """
    if manifest.derived:
        return
    fields = manifest.schema.fields
    has_sources = records._bulk_sources_field(manifest)
    # Preparation left these out where the file does not state them, so a new row still owes them.
    owed = [name for name in unnamed if name not in fields or fields[name].required]
    # An instant and its offset state one time: an offset kept under a new instant would put the row on a wrong day.
    offsets = [(name, spec.offset) for name, spec in fields.items() if name not in unnamed and spec.offset in unnamed]
    for candidate in candidates:
        if candidate.error is not None:
            continue
        stored, supplied = candidate.prior, candidate.values
        try:
            if candidate.before is None:
                if any(name not in supplied for name in owed):
                    candidate.values = records._validate_values(manifest, supplied)
                continue
            merged = {name: value for name, value in stored.items() if name in unnamed}
            merged.update(supplied)
            for instant, offset in offsets:
                if not _same_instant(merged.get(instant), stored.get(instant)):
                    merged.pop(offset, None)
            if has_sources and isinstance(stored.get("sources"), list):
                [own] = links.apply({"sources": [records._bulk_source_link(candidate.source.path)]})["sources"]
                # A link that an earlier build kept in the other scheme is one already kept.
                kept = context_refs.stored_values(stored["sources"])
                new = [link for link in supplied.get("sources") or () if context_refs.stored_values(link) not in kept]
                merged["sources"] = stored["sources"]
                if merged != stored or any(link != own for link in new):  # a mapping may state links of its own
                    merged["sources"] = [*stored["sources"], *new]
            if merged == supplied or merged == stored:
                candidate.values = merged
                continue
            # The file's fields take the full check; a kept field is checked as it was stored.
            checked = records._validate_values(manifest, merged, written=frozenset(supplied))
            candidate.values = dict(records._registered_classes(root, manifest, checked, stored))
        except collections.CollectionError as error:
            candidate.error = records._bulk_error_row(candidate.index, error)


def _same_instant(new, old) -> bool:
    """Whether two stored datetime values name one moment, however each is written."""
    if new == old or not (isinstance(new, str) and isinstance(old, str)):
        return new == old
    try:
        return dt.datetime.fromisoformat(new) == dt.datetime.fromisoformat(old)
    except ValueError:  # an earlier release may have stored a value that is no datetime
        return False


def _current(writer, cid, candidates):
    requested = [(candidate.key, candidate.natural_key) for candidate in candidates if candidate.error is None]
    if not requested:
        return
    # Keep bounded request rows outside indexed lookups; SQLite can otherwise choose a whole-collection scan.
    # The rows come from item_rows so a retracted row under a requested key is found; it holds no natural key,
    # so the natural-key branch can only meet current rows.
    cursor = writer.connection.execute(
        "WITH requested AS (SELECT json_extract(value,'$[0]') AS item_key,"
        "json_extract(value,'$[1]') AS natural_key FROM json_each(?)), touched AS ("
        "SELECT i.row_id FROM requested r CROSS JOIN item_rows i ON i.collection_id=? AND i.item_key=r.item_key UNION "
        "SELECT i.row_id FROM requested r CROSS JOIN item_rows i ON i.collection_id=? AND i.natural_key=r.natural_key "
        "WHERE r.natural_key IS NOT NULL) "
        "SELECT i.* FROM touched t JOIN item_rows i ON i.row_id=t.row_id", (json.dumps(requested), cid, cid))
    try:
        columns = [column[0] for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    finally:
        cursor.close()
    # A retracted row has no current payload to hydrate, and its content never carries into a revival.
    gone = {row["item_key"]: row for row in rows if row["retracted_txn"] is not None}
    current = typed_storage.hydrate(writer.connection, [row for row in rows if row["retracted_txn"] is None])
    by_key = {row["item_key"]: row for row in current}
    holders = {}
    for row in current:
        if row["natural_key"] is not None:
            holders.setdefault(row["natural_key"], []).append(row["item_key"])
    # A revival compares its values with the retracted version's, read for every revived row at once.
    retracted = {row["row_id"]: row["row_version"] for row in gone.values()}
    held = {row_id: next(version.values for version in versions if version.row_version == retracted[row_id])
            for row_id, (versions, _) in timeline.histories(writer.connection, retracted).items()}
    for candidate in candidates:
        if candidate.error is not None:
            continue
        candidate.before = by_key.get(candidate.key)
        candidate.retracted = gone.get(candidate.key)
        candidate.prior = (json.loads(candidate.before["values_json"]) if candidate.before is not None
                           else held.get(candidate.retracted["row_id"]) if candidate.retracted is not None else None)
        candidate.conflict = sorted(holder for holder in holders.get(candidate.natural_key, ()) if holder != candidate.key)
