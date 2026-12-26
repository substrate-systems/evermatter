"""Read-only reach checks for the declared fields of stored collections."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from . import planning, record_formats, request_budget
from . import structured_collections as collections
from .audit import ROW_LINK_REACH, AuditFinding
from .collection_store import connection, ownership
from .collection_store import runtime as store_runtime
from .collection_store.preview import bound_writer, production_bound
from .query_engine import reference_report, reference_resolution, runtime
from .query_engine.errors import QueryError
from .record_governance import _LinkProjector

_EXAMPLES = 20
_STAGE = f"audit.{ROW_LINK_REACH}"
_EXTERNAL = "external, not checked"
_INDEX = "page index not ready"
_UNAVAILABLE = "target unavailable"
_TIMED_OUT = "timed out"
_BUSY = "busy"
_TOO_LARGE = "too large"
_EXCLUSIONS = "Text fields that declare no target are not checked."


def _reason(error):
    if isinstance(error, request_budget.ReadBudgetExhausted):
        return _TIMED_OUT
    # These are the query and collection-reader refusal codes, not schema vocabulary.
    code = getattr(error, "code", None)
    if code in ("QUERY_BUSY", "COLLECTION_STORE_BUSY"):  # nosemgrep: ep-word-membership
        return _BUSY
    if code in ("QUERY_TIMEOUT", "QUERY_CANCELLED"):  # nosemgrep: ep-word-membership
        return _TIMED_OUT
    if code in ("QUERY_COST_LIMIT", "QUERY_RESULT_TOO_LARGE", "COLLECTION_DISCOVERY_LIMIT"):  # nosemgrep: ep-word-membership
        return _TOO_LARGE
    return _UNAVAILABLE


def _excluded_fields(manifest):
    excluded = {table.field for table in manifest.child_tables}
    if manifest.semantic_profile == "planning":
        excluded.update(planning.HIERARCHY_FIELDS)
    return excluded


def _external(raw, kind):
    if not record_formats.is_vault_link_kind(kind):
        return True
    try:
        url = urlsplit(raw)
    except ValueError:
        return False
    return url.scheme in ("http", "https") and bool(url.netloc)  # nosemgrep: ep-word-membership -- URL schemes


def _check_link(session, manifest, field, spec, projector, label):
    def values(decoded):
        return tuple((raw, kind) for raw, kind in projector._link_values(decoded.get(field), spec) if raw)

    args = session, manifest.collection_id, (field,), values
    distinct: set[tuple[str, str | None]] = set()
    filled = state_bytes = 0
    for _, _, row in reference_report._field_rows(*args):
        filled += bool(row)
        for value in row:
            if value not in distinct:
                state_bytes += sum(len(part.encode("utf-8")) for part in value if part is not None) + 64
                if state_bytes > session.limits.max_state_bytes:
                    raise QueryError("QUERY_COST_LIMIT")
                distinct.add(value)

    internal = {value for value in distinct if not _external(*value)}
    raw_values = {raw for raw, _ in internal}
    refs = {raw: ref for raw in raw_values if (ref := collections.parse_row_ref(raw)) is not None
            and projector._names_row(raw, ref)}
    label.prime(refs.values())
    projector.prime_links(raw_values)
    missing: set[str] = set()
    reason = _EXTERNAL if internal != distinct else None
    for raw in raw_values:
        session.check()
        if raw in refs and label.unavailable(refs[raw]):
            reason = _UNAVAILABLE
            continue
        try:
            reached = projector.resolve(raw, with_label=False).kind in ("page", "row")  # nosemgrep: ep-word-membership
        except connection.RecordsSnapshotIneligible:
            # A pinned row read cannot borrow the newer page index.
            if reason != _UNAVAILABLE:
                reason = _INDEX
            continue
        if reached:
            continue
        if projector.withheld_unchecked(raw):
            if reason != _UNAVAILABLE:
                reason = _INDEX
        else:
            missing.add(raw)
    ids, examples = reference_report._failing_rows(
        manifest, reference_report._field_rows(*args, with_row_id=True) if missing else (),
        lambda row: [value[0] for value in row if value[0] in missing and value in internal], _EXAMPLES,
    )
    return {"rows_with_values": filled, "unresolved_rows": len(ids), "row_ids": ids, "rows": examples}, reason


def _inventory(root):
    writer = bound_writer(root)
    proof = ownership.current(root, conn=None if writer is None else writer.connection,
                              private=writer is not None and not production_bound(root))
    manifests, unreadable = collections.discover_collections_with_errors(root, ownership_proof=proof)
    stored = {entry["collection_id"] for entry in proof.entries}
    return manifests, unreadable, stored, None if writer is None else writer.handle.path


def _unchecked(manifest, reason, field=None):
    name = {"collection": manifest.title, "path": manifest.path, "reason": reason}
    return name if field is None else {**name, "field": field}


def _read_collection(root, store_path, handle, manifest, links, finished):
    """Keep complete fields as they arrive. A moved pin invalidates this attempt's observations."""
    collection_id = manifest.collection_id
    limits = runtime.QueryLimits(profile="census")
    results = {}
    try:
        with reference_report._session(root, store_path, handle, collection_id, limits=limits) as session:
            admitted = session.admit_lookup(collection_id)
            if admitted.plan.item_key_withheld:
                return results, _UNAVAILABLE
            excluded = _excluded_fields(manifest)
            skip = set(finished) | {
                ref.dotted for ref in collections.declared_references(admitted.manifest.schema)
                if ref.path[0] in excluded
            }
            for entry in reference_report._check_collection(session, collection_id, sample_rows=_EXAMPLES,
                                                             skip=skip):
                results[entry["reference"]] = (entry, None) if entry["state"] == "available" else (None, _UNAVAILABLE)
            label = reference_resolution.row_labeller(session, batch=True)
            operation = session._authorization
            projector = _LinkProjector.create(
                root, manifest, policy=operation.policy, cold_index="never",
                authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
                row_label=label, link_text=session.link_text,
            )
            for field, spec in links.items():
                if field in finished:
                    continue
                results[field] = (_check_link(session, manifest, field, spec, projector, label)
                                  if field in admitted.plan.whole_fields else (None, _UNAVAILABLE))
    except connection.CommitMoved:
        return {}, _BUSY
    except (QueryError, collections.CollectionError, request_budget.ReadBudgetExhausted) as error:
        return results, _reason(error)
    return results, None


def _finding(manifest, field, result):
    count = result["unresolved_rows"]
    return AuditFinding(
        category=ROW_LINK_REACH, severity="warn", path=manifest.path,
        detail=f"{count} {'row' if count == 1 else 'rows'} in {manifest.title} have a link that leads nowhere in {field}.",
        proposed_fix="Open the listed rows and correct their links.",
        meta={"collection": manifest.title, "field": field, "rows_filled": result["rows_with_values"],
              "rows_not_reaching": count, "rows": result["rows"], "total": count},
    )


def _scan(root, manifests, unreadable, stored, store_path, budget):
    writer = bound_writer(root)
    handle = None if writer is None else writer.handle
    unchecked = [{"path": entry.path, "reason": _reason(entry)} for entry in unreadable]
    findings = []
    checked = failed_rows = 0
    retry = []

    def collect(manifest, fields, links, done, *, again=False):
        nonlocal checked, failed_rows
        if budget.remaining() <= 0:
            budget.note_truncated(_STAGE)
            reason = _TIMED_OUT
        elif store_path is None:
            reason = _UNAVAILABLE
        else:
            results, reason = _read_collection(root, store_path, handle, manifest, links, done)
            done.update(results)
            if reason == _BUSY and not again:
                retry.append((manifest, fields, links, done))
                return

        row_ids: set[int] = set()
        for field in fields:
            result, skipped = done.get(field, (None, reason or _UNAVAILABLE))
            if skipped is None:
                checked += 1
            else:
                unchecked.append(_unchecked(manifest, skipped, field))
            if result and result["unresolved_rows"]:
                row_ids.update(result["row_ids"])
                findings.append(_finding(manifest, field, result))
        failed_rows += len(row_ids)

    for manifest in manifests:
        excluded = _excluded_fields(manifest)
        links = {name: spec for name, spec in manifest.schema.fields.items()
                 if name not in excluded and _LinkProjector.carries_links(spec)}
        references = (ref.dotted for ref in collections.declared_references(manifest.schema)
                      if ref.path[0] not in excluded)
        fields = (*references, *links)
        if manifest.collection_id not in stored or manifest.derived:
            reason = "derived collection" if manifest.derived else "file collection"
            unchecked.extend(_unchecked(manifest, reason, field) for field in fields or (None,))
        elif fields:
            collect(manifest, fields, links, {})

    for manifest, fields, links, done in retry:
        collect(manifest, fields, links, done, again=True)

    report = {"unchecked": unchecked, "status": "partial" if unchecked else "complete"}
    if checked or not unchecked:
        report["fields_checked"] = checked
    if findings or checked or not unchecked:
        report.update(rows_not_reaching=failed_rows, fields_with_failures=len(findings))
    return findings, report


def check(root: Path):
    """Reserve time to name every known field that could not be reached."""
    with request_budget.bound_to(None), request_budget.leaving(request_budget.ACTIVATION_STAGE_RESERVE_SECONDS):
        budget = request_budget.current()
        with request_budget.checking_budget(budget):
            try:
                request_budget.checkpoint()
                try:
                    inventory = store_runtime.read_slice(root, lambda: _inventory(root))
                except collections.CollectionError as error:
                    if error.code != collections.STORE_UNAVAILABLE:
                        raise
                    inventory = _inventory(root)
            except (collections.CollectionError, request_budget.ReadBudgetExhausted) as error:
                return [], unchecked_inventory(_reason(error))
            return _scan(root, *inventory, budget)


def unchecked_inventory(reason=_TIMED_OUT):
    return {"status": "partial", "unchecked": [{"scope": "collection catalogue", "reason": reason}]}


def summary(report):
    rows = report.get("rows_not_reaching")
    if rows:
        fields = report["fields_with_failures"]
        row_text = f"{rows} {'row' if rows == 1 else 'rows'}"
        field_text = f"{fields} {'field' if fields == 1 else 'fields'}"
        first = f"{row_text} in {field_text} {'leads' if rows == 1 else 'lead'} nowhere."
    elif report["status"] == "complete":
        first = "All checked links reach their targets." if report["fields_checked"] else "There are no row link fields to check."
    elif "fields_checked" in report:
        first = "No links were found to lead nowhere in the fields checked."
    else:
        first = "The row link check did not finish any field."
    checked = report.get("fields_checked")
    skipped = sum("field" in entry for entry in report["unchecked"])
    coverage = f" {checked} fields checked, {skipped} not checked." if checked is not None else ""
    if any("field" not in entry for entry in report["unchecked"]):
        coverage += " Some collections were not checked."
    return f"{first}{coverage} {_EXCLUSIONS}"
