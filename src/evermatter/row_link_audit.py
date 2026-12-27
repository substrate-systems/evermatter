"""Read-only reach checks for the declared fields of stored collections."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import access, context_refs, record_formats, request_budget
from . import structured_collections as collections
from .audit import ROW_LINK_REACH, AuditFinding, _release_filter
from .cli_ops import OpError
from .collection_store import aliases, connection, ownership
from .collection_store.preview import bound_writer, production_bound
from .collection_store.types import reference_fields
from .query_engine import reference_report, reference_resolution, runtime
from .query_engine.errors import QueryError
from .record_governance import _LinkProjector

_EXAMPLES = 20
_RETRY_PAUSE = 1.0
_STAGE = f"audit.{ROW_LINK_REACH}"
_EXTERNAL = "external link"
_INDEX = "page index not ready"
_AMBIGUOUS = "several pages match"
_LIST = "point to a list that is gone or not open to you"
_FILE_LIST = "point to a list kept in files, which this check does not read"
_TARGET = "target unavailable"
_SOURCE = "source collection or field unreadable"
_CHANGED = "collection changed during the check"
_ACCESS = "access rules cannot be read"
_TIMED_OUT = "timed out"
_BUSY = "busy"
_TOO_LARGE = "too large"
_EXCLUSIONS = (
    "Out of scope are external links, Planning parent and area, file and derived collections with link fields, "
    "and text fields that declare no target."
)


def _reason(error):
    if isinstance(error, request_budget.ReadBudgetExhausted):
        return _TIMED_OUT
    # These are the query and collection-reader refusal codes, not schema vocabulary.
    code = getattr(error, "code", None)
    if code in ("QUERY_BUSY", "COLLECTION_STORE_BUSY"):  # nosemgrep: ep-word-membership -- refusal codes
        return _BUSY
    if code in ("QUERY_TIMEOUT", "QUERY_CANCELLED"):  # nosemgrep: ep-word-membership -- refusal codes
        return _TIMED_OUT
    if code in ("QUERY_COST_LIMIT", "QUERY_RESULT_TOO_LARGE", "COLLECTION_DISCOVERY_LIMIT"):  # nosemgrep: ep-word-membership -- refusal codes
        return _TOO_LARGE
    return _SOURCE


def _external(raw, kind):
    """Whether a link names something outside the vault: by its declared kind, or as a URI of another scheme.

    A URI continues right after its colon, so "Recipe: Soup" is a title. The rest may hold white space: a vault read
    proves no web address dead, however it is written."""
    if not record_formats.is_vault_link_kind(kind):
        return True
    try:
        scheme = urlsplit(raw).scheme
    except ValueError:
        return False
    rest = raw[len(scheme) + 1:]
    return bool(scheme) and scheme not in context_refs.SCHEMES and bool(rest) and not rest[0].isspace()


def _source_fields(manifest):
    hierarchy = reference_fields(manifest)
    references = {ref.dotted: ref for ref in collections.declared_references(manifest.schema)
                  if ref.path[0] not in hierarchy}
    # Each entry names the stored field to read and how to find the links in it.
    links = {name: (name, spec) for name, spec in manifest.schema.fields.items()
             if name not in hierarchy and _LinkProjector.carries_links(spec)}
    for table in manifest.child_tables:
        parent = manifest.schema.fields.get(table.field)
        members = parent.items.properties if parent is not None and parent.items is not None else {}
        for column in table.columns:
            # A read resolves a column that only the display declares as a link, so the check does too.
            if column.type == "link" and (column.field not in members
                                          or not _LinkProjector.carries_links(members[column.field])):
                link = collections.FieldSpec("link", link_kind=column.link_kind)
                links[f"{table.field}.{column.field}"] = table.field, collections.FieldSpec(
                    "array", items=collections.FieldSpec("object", properties={column.field: link}))
    return references, links, sorted(hierarchy)


def _check_link(session, manifest, field, spec, file_lists):
    def values(decoded):
        return tuple((raw, kind) for raw, kind in _LinkProjector._link_values(decoded.get(field), spec) if raw)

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
            and _LinkProjector._names_row(raw, ref)}
    label = reference_resolution.row_labeller(session, batch=True)
    label.prime(refs.values(), other_visits=len(raw_values) - len(refs))
    operation = session._authorization
    projector = _LinkProjector.create(
        session._root, manifest, policy=operation.policy, cold_index="never",
        authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
        row_label=label, link_text=session.link_text,
    )
    projector.retired_links = aliases.LinkTargets(session._root, report_refusals=True)
    projector.prime_links(raw_values)
    missing, unopened, shared, reasons = set(), set(), set(), set()
    for raw in raw_values:
        session.check()
        row = refs.get(raw)
        if row is not None and label.unavailable(row):
            if row[1] in file_lists:
                reasons.add(_FILE_LIST)
            else:
                unopened.add(raw)
        elif row is not None and label.unreadable_keys(row):
            reasons.add(_TARGET)
        else:
            try:
                result = projector.resolve(raw, with_label=False)
            except (OpError, connection.CollectionStoreError, collections.CollectionError, OSError) as error:
                reason = _reason(error)
                if reason == _TIMED_OUT or reason == _BUSY:
                    raise
                reasons.add(_TARGET)
                continue
            if projector.withheld_unchecked(raw) or projector.identity_unread(raw):
                reasons.add(_INDEX)
            elif result.kind == "ambiguous":
                shared.add(raw)
            elif result.kind == "none":
                missing.add(raw)

    def report(needles):
        ids, examples = reference_report._failing_rows(
            manifest, reference_report._field_rows(*args, with_row_id=True) if needles else (),
            lambda row: [value[0] for value in row if value[0] in needles and value in internal], _EXAMPLES,
        )
        return {"rows_with_values": filled, "row_ids": ids, "rows": examples}

    # The rows behind each gap that the owner can act on, by its reason.
    behind = {reason: report(needles) for reason, needles in ((_LIST, unopened), (_AMBIGUOUS, shared)) if needles}
    return report(missing), behind, sorted(reasons | behind.keys()), internal != distinct


def _check_reference(session, manifest, declaration, file_lists):
    collection_id = manifest.collection_id
    try:
        bound = reference_resolution.bind(session, collection_id, declaration.dotted)
    except QueryError as error:
        if error.code not in reference_report._UNAVAILABLE:
            raise
        rows = reference_report._field_rows(session, collection_id, declaration.sources,
                                           declaration.values, with_row_id=True)
        ids, examples = reference_report._failing_rows(manifest, rows, lambda values: values, _EXAMPLES)
        if not ids:
            # No row holds a value, so whatever became of the target, no link is left unchecked.
            return {"rows_with_values": 0, "row_ids": ids, "rows": []}, None, [], False
        if error.code != "COLLECTION_NOT_FOUND":
            return None, None, [_TARGET], False
        if declaration.collection in file_lists:
            return None, None, [_FILE_LIST], False
        return None, {_LIST: {"row_ids": ids, "rows": examples}}, [_LIST], False
    result = reference_report._check_reference(session, manifest, declaration, bound, sample_rows=_EXAMPLES)
    return result, None, [], False


def _read_collection(root, store_path, handle, manifest, references, links, finished, file_lists):
    """Keep complete fields as they arrive. A moved pin invalidates this attempt's observations."""
    collection_id = manifest.collection_id
    limits = runtime.QueryLimits(profile="row_link_audit")
    results = {}
    stopped = None
    try:
        with reference_report._session(root, store_path, handle, collection_id, limits=limits) as session:
            admitted = session.admit_lookup(collection_id, visit_rows=False)
            if admitted.plan.item_key_withheld:
                return results, _SOURCE
            if admitted.manifest.manifest_stable_hash != manifest.manifest_stable_hash:
                return results, _CHANGED
            for field in (*references, *links):
                if field in finished:
                    continue
                declaration = references.get(field)
                readable = (admitted.plan.admits_reference(declaration) if declaration is not None
                            else links[field][0] in admitted.plan.whole_fields)
                try:
                    try:
                        if not readable:
                            result = (None, None, [_SOURCE], False)
                        elif declaration is not None:
                            result = _check_reference(session, manifest, declaration, file_lists)
                        else:
                            result = _check_link(session, manifest, *links[field], file_lists)
                    except sqlite3.Error as error:
                        session.check()
                        raise runtime._sqlite_refusal(error) from error
                except (QueryError, collections.CollectionError, OpError,
                        connection.CollectionStoreError, request_budget.ReadBudgetExhausted) as error:
                    reason = _reason(error)
                    if reason == _TIMED_OUT or reason == _BUSY:
                        stopped = reason
                        break
                    result = (None, None, [reason], False)
                results[field] = result
    except connection.CommitMoved:
        return {}, _BUSY
    except (QueryError, collections.CollectionError, OpError,
            connection.CollectionStoreError, request_budget.ReadBudgetExhausted) as error:
        return results, _reason(error)
    return results, stopped


def _entry(manifest, reason, field=None):
    name = {"collection": manifest.title, "path": manifest.path, "reason": reason}
    return name if field is None else {**name, "field": field}


def _finding(manifest, field, result):
    count = len(result["row_ids"])
    rows = "row" if count == 1 else "rows"
    verb = "has" if count == 1 else "have"
    return AuditFinding(
        category=ROW_LINK_REACH, severity="warn", path=manifest.path,
        detail=f"{count} {rows} in {manifest.title} {verb} a link that leads nowhere in {field}.",
        proposed_fix="Open the listed rows and correct their links.",
        meta={"collection": manifest.title, "field": field, "rows_filled": result["rows_with_values"],
              "rows_not_reaching": count, "rows": result["rows"], "total": count},
    )


def _scan(root, manifests, unreadable, proof, store_path, handle, budget):
    unchecked = [{"path": entry.path, "reason": _reason(entry)} for entry in unreadable]
    outside, findings, retry = [], [], []
    checked = failed_rows = unopened_rows = 0
    # The caller may read these lists, but a row link into one resolves only in the store.
    file_lists = {manifest.collection_id for manifest in manifests if manifest.collection_id not in proof}

    def collect(manifest, references, links, done, *, again=False):
        nonlocal checked, failed_rows, unopened_rows
        if budget.remaining() <= 0:
            reason = _TIMED_OUT
        else:
            results, reason = _read_collection(root, store_path, handle, manifest, references, links, done,
                                               file_lists)
            done.update(results)
            if reason == _BUSY and not again:
                retry.append((manifest, references, links, done))
                return
        if reason == _TIMED_OUT:
            budget.note_truncated(_STAGE)

        failures, unopened = set(), set()
        for field in dict.fromkeys((*references, *links)):
            result, behind, reasons, external = done.get(field, (None, None, [reason or _SOURCE], False))
            if external:
                outside.append(_entry(manifest, _EXTERNAL, field))
            checked += not reasons
            for gap in reasons:
                entry = _entry(manifest, gap, field)
                if behind and gap in behind:
                    entry.update(total=len(behind[gap]["row_ids"]), rows=behind[gap]["rows"])
                    if gap == _LIST:
                        unopened.update(behind[gap]["row_ids"])
                unchecked.append(entry)
            if result and result["row_ids"]:
                failures.update(result["row_ids"])
                findings.append(_finding(manifest, field, result))
        failed_rows += len(failures)
        unopened_rows += len(unopened)

    for manifest in manifests:
        references, links, hierarchy = _source_fields(manifest)
        outside.extend(_entry(manifest, "collection hierarchy", field) for field in hierarchy)
        if manifest.derived or manifest.collection_id not in proof:
            reason = "derived collection" if manifest.derived else "file collection"
            outside.extend(_entry(manifest, reason, field) for field in dict.fromkeys((*references, *links)))
        elif references or links:
            collect(manifest, references, links, {})

    if retry and (pause := min(_RETRY_PAUSE, budget.remaining() / 2)) > 0:
        time.sleep(pause)
    for manifest, references, links, done in retry:
        collect(manifest, references, links, done, again=True)

    report = {"unchecked": unchecked, "out_of_scope": outside, "status": "partial" if unchecked else "complete"}
    if checked or not unchecked:
        report["fields_checked"] = checked
    if findings or checked or not unchecked:
        report.update(rows_not_reaching=failed_rows, fields_with_failures=len(findings))
    if any(entry["reason"] == _LIST for entry in unchecked):
        report["rows_pointing_to_unavailable_lists"] = unopened_rows
    return findings, report


def check(root: Path):
    """Discover outside the store borrow and reserve time to report every known gap."""
    # Every list is hidden while no rules are known, and an empty catalogue would read as nothing to check.
    if access._policy_state(root)[2]:  # noqa: SLF001
        return [], unchecked_inventory(_ACCESS)
    with request_budget.bound_to(None), request_budget.leaving(request_budget.ACTIVATION_STAGE_RESERVE_SECONDS):
        budget = request_budget.current()
        with request_budget.checking_budget(budget):
            try:
                request_budget.checkpoint()
                manifests, unreadable = collections.discover_served(root, authorize_path=_release_filter(root))
                writer = bound_writer(root)
                proof = ownership.current(root, conn=None if writer is None else writer.connection,
                                          private=writer is not None and not production_bound(root))
                stored = {entry["collection_id"] for entry in proof.entries}
                handle = None if writer is None else writer.handle
                store_path = connection.store_path(root) if handle is None else handle.path
            except (collections.CollectionError, request_budget.ReadBudgetExhausted) as error:
                reason = _reason(error)
                if reason == _TIMED_OUT:
                    budget.note_truncated(_STAGE)
                return [], unchecked_inventory(reason)
            return _scan(root, manifests, unreadable, stored, store_path, handle, budget)


def unchecked_inventory(reason=_TIMED_OUT):
    return {"status": "partial", "unchecked": [{"scope": "collection catalogue", "reason": reason}],
            "out_of_scope": []}


def summary(report):
    rows = report.get("rows_not_reaching")
    partial = report["status"] == "partial"
    unopened = report.get("rows_pointing_to_unavailable_lists")
    if rows:
        fields = report["fields_with_failures"]
        row_text = f"{rows} {'row' if rows == 1 else 'rows'}"
        field_text = f"{fields} {'field' if fields == 1 else 'fields'}"
        outcome = f"{row_text} in {field_text} {'leads' if rows == 1 else 'lead'} nowhere"
    else:
        outcome = ""
    if unopened is not None:
        points = f"{unopened} {'row points' if unopened == 1 else 'rows point'} to a list that is gone or not open to you"
        outcome = f"{outcome}, and {points}" if outcome else points
    if partial:
        first = f"The row link check is incomplete, and {outcome}." if outcome else "The row link check is incomplete."
    elif rows:
        first = outcome + "."
    else:
        first = "All checked links reach their targets." if report["fields_checked"] else "There are no row link fields to check."
    checked = report.get("fields_checked")
    skipped = len({(entry["path"], entry["field"]) for entry in report["unchecked"] if "field" in entry})
    coverage = f" {checked} {'field' if checked == 1 else 'fields'} checked, {skipped} not checked." if checked is not None else ""
    if any("field" not in entry for entry in report["unchecked"]):
        coverage += " Some collections were not checked."
    return f"{first}{coverage} {_EXCLUSIONS}"
