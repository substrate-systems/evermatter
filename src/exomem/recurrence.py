"""The `recurring_outcomes` family: rows that record the same failure again.

A Records manifest may declare one `recurrence` binding. The binding names a
link field whose values resolve to group pages (a diagnosis, a goal), the page
predicates a link target must satisfy to form a group, the date and outcome
fields, the outcome values that settle a row, and one of two settle modes. Rows
that link the same qualifying page form a group; a group with at least
`threshold` open rows is a `recurring_outcomes` finding.

Everything here is deterministic and agent-led: no clock other than the rows'
own `occurred` values, no randomness, no model call, and the runtime never edits
a row or links a page. The vocabulary rule (C4) holds because every group,
outcome and settled value comes from the manifest; code branches only on the
closed `settle` value and on which binding keys are present.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from . import collection_claims

FAMILY = "recurring_outcomes"

#: How many open row references one finding carries. The total is always exact;
#: the list is a sample, for the same reason `_UNREFLECTED_REF_LIMIT` caps.
REF_LIMIT = 8

#: The authored default for `threshold`, applied when the binding omits it.
DEFAULT_THRESHOLD = 3

#: `settle` values the binding may declare. Closed: a mode names the ordering
#: rule open rows follow, and only these two exist (design D3).
SETTLE_MODES = ("row", "streak")

#: Field types `occurred` may name (closed schema field types, not vocabulary).
_OCCURRED_TYPES = ("date", "datetime")


@dataclass(frozen=True)
class Binding:
    """One validated `recurrence` declaration, resolved against the schema."""

    #: The top-level link field rows group by (a link or array-of-link field).
    field: str
    #: Folded `target` predicates: every key must intersect the page's facets.
    target: Mapping[str, frozenset[str]]
    #: The declared `target` mapping, for reporting.
    target_declared: Mapping[str, Any]
    #: The declared link declaration, used to read a row's link values.
    link: Any
    occurred: str
    outcome: str
    settled: frozenset[str]
    settle: str
    threshold: int = DEFAULT_THRESHOLD


@dataclass(frozen=True)
class RowFacts:
    """What the family needs from one row, and nothing more.

    `groups` are the vault-relative paths of the resolved, qualifying pages the
    row links (sorted, deduplicated); a row that links none carries `()`.
    `occurred` is the ISO date string the row carries, or None; `outcome` the
    outcome field's value as a string, or None.
    """

    path: str
    key: str
    occurred: str | None
    outcome: str | None
    groups: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "key": self.key,
            "occurred": self.occurred,
            "outcome": self.outcome,
            "groups": list(self.groups),
        }

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]) -> RowFacts:
        return cls(
            path=str(row.get("path") or ""),
            key=str(row.get("key") or ""),
            occurred=(str(row["occurred"]) if row.get("occurred") is not None else None),
            outcome=(str(row["outcome"]) if row.get("outcome") is not None else None),
            groups=tuple(str(path) for path in row.get("groups") or ()),
        )


def _unevaluated(collection: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {"collection": collection, "reason": reason, **extra}


def _target_value(value: object) -> bool:
    """One declared `target` value: a non-empty string, or a list of scalars.

    Anything else (a bare number, a bool, a nested mapping, an empty list) is
    malformed and must be refused BEFORE `normalize_match`, which iterates
    whatever it is given and would raise or silently misfold.
    """
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return bool(value) and all(
            type(item) in {str, int, float, bool} for item in value
        )
    return False


def parse_binding(manifest: Any) -> Binding | dict[str, Any] | None:
    """The manifest's `recurrence` binding, or why it cannot be evaluated.

    Returns None when the manifest declares no binding. An invalid declaration
    returns an unevaluated row naming the collection, the reason and the
    offending name or value -- reported, never guessed (spec: a binding that
    cannot be checked produces no finding and is never silence).
    """
    raw = getattr(manifest, "recurrence", None)
    if raw is None:
        return None
    collection = str(getattr(manifest, "path", "") or "")
    if str(getattr(manifest, "semantic_profile", "") or "") != "records":
        return _unevaluated(collection, "unsupported_profile")
    if not isinstance(raw, Mapping):
        return _unevaluated(collection, "invalid_binding", value=raw)
    group = raw.get("group")
    if not isinstance(group, Mapping):
        return _unevaluated(collection, "invalid_group", value=group)
    schema = manifest.schema
    field = group.get("field")
    if not isinstance(field, str) or field not in schema.fields:
        return _unevaluated(collection, "undeclared_field", field=field)
    link = next(
        (decl for decl in _declared_links(schema) if decl.dotted == field), None
    )
    if link is None:
        return _unevaluated(collection, "wrong_field_type", field=field)
    target_raw = group.get("target")
    if not isinstance(target_raw, Mapping) or not target_raw:
        return _unevaluated(collection, "invalid_target", value=target_raw)
    unknown = sorted(str(key) for key in target_raw if key not in collection_claims.MATCH_KEYS)
    if unknown:
        return _unevaluated(collection, "invalid_target", field=unknown[0])
    for name, value in target_raw.items():
        if not _target_value(value):
            return _unevaluated(collection, "invalid_target", field=name, value=value)
    target = collection_claims.normalize_match(target_raw)
    if not target or len(target) != len(target_raw):
        return _unevaluated(collection, "invalid_target", value=target_raw)
    occurred = raw.get("occurred")
    if not isinstance(occurred, str) or occurred not in schema.fields:
        return _unevaluated(collection, "undeclared_field", field=occurred)
    if schema.fields[occurred].type not in _OCCURRED_TYPES:
        return _unevaluated(collection, "wrong_field_type", field=occurred)
    outcome = raw.get("outcome")
    if not isinstance(outcome, str) or outcome not in schema.fields:
        return _unevaluated(collection, "undeclared_field", field=outcome)
    outcome_spec = schema.fields[outcome]
    if outcome_spec.type != "enum":
        return _unevaluated(collection, "wrong_field_type", field=outcome)
    settled_raw = raw.get("settled")
    if not isinstance(settled_raw, (list, tuple)):
        return _unevaluated(collection, "invalid_settled", value=settled_raw)
    declared = {str(value) for value in outcome_spec.enum}
    settled = {str(value) for value in settled_raw}
    outside = sorted(settled - declared)
    if outside:
        return _unevaluated(collection, "undeclared_settled_value", value=outside[0])
    settle = raw.get("settle")
    if settle not in SETTLE_MODES:
        return _unevaluated(collection, "unsupported_settle", value=settle)
    threshold = raw.get("threshold", DEFAULT_THRESHOLD)
    if type(threshold) is not int or threshold < 2:
        return _unevaluated(collection, "invalid_threshold", value=threshold)
    return Binding(
        field=field,
        target=target,
        target_declared=dict(target_raw),
        link=link,
        occurred=occurred,
        outcome=outcome,
        settled=frozenset(settled),
        settle=str(settle),
        threshold=threshold,
    )


def _declared_links(schema: Any) -> Any:
    from . import structured_collections

    return structured_collections.declared_links(schema)


def page_facets(frontmatter: Mapping[str, Any]) -> dict[str, frozenset[str]]:
    """The folded facets a `target` predicate tests, from frontmatter alone.

    `project` reads both `project` and `projects`, as every other claims.match
    consumer does. Group membership is a frontmatter question by design: the
    audit reads only the frontmatter of linked pages, never their bodies.
    """
    projects = frontmatter.get("projects")
    return collection_claims.normalize_match(
        {
            "type": frontmatter.get("type"),
            "category": frontmatter.get("category"),
            "project": (
                [frontmatter.get("project"), *projects]
                if isinstance(projects, list)
                else frontmatter.get("project")
            ),
            "tags": frontmatter.get("tags"),
        }
    )


def target_holds(target: Mapping[str, frozenset[str]], facets: Mapping[str, frozenset[str]]) -> bool:
    """Whether every declared predicate key intersects the page's facets."""
    return bool(target) and all(
        facets.get(key, frozenset()) & allowed for key, allowed in target.items()
    )


def _occurred(binding: Binding, values: Mapping[str, Any]) -> str | None:
    raw = values.get(binding.occurred)
    if raw is None:
        return None
    if isinstance(raw, dt.datetime):
        return raw.date().isoformat()
    if isinstance(raw, dt.date):
        return raw.isoformat()
    text = str(raw).strip()
    return text[:10] or None


def _outcome(binding: Binding, values: Mapping[str, Any]) -> str | None:
    raw = values.get(binding.outcome)
    if raw is None:
        return None
    return str(raw)


def row_facts(
    binding: Binding,
    *,
    path: str,
    key: str,
    values: Mapping[str, Any],
    resolve: Callable[[str], tuple[str, Mapping[str, Any]] | None],
) -> RowFacts:
    """One row's facts: its date, outcome and resolved qualifying groups.

    `resolve(link_value) -> (page_path, frontmatter) | None` is the caller's
    link resolver and page reader; a link that does not resolve contributes no
    group (its row counts as unlinked when nothing else qualifies).
    """
    groups: list[str] = []
    for value in binding.link.values(values):
        found = resolve(value)
        if found is None:
            continue
        page_path, frontmatter = found
        if target_holds(binding.target, page_facets(frontmatter)):
            groups.append(page_path)
    return RowFacts(
        path=path,
        key=key,
        occurred=_occurred(binding, values),
        outcome=_outcome(binding, values),
        groups=tuple(sorted(set(groups))),
    )


def order_key(binding: Binding, row: RowFacts) -> tuple[str, int, str]:
    """THE one row order, used by every mode and every consumer.

    By `occurred`, with a missing date first; on the same date, unsettled rows
    before settled ones; the natural key breaks remaining ties. A same-day
    settled row therefore closes the day's failures in `streak` mode.
    """
    settled = 1 if row.outcome is not None and row.outcome in binding.settled else 0
    return (row.occurred or "", settled, row.key)


def ordered(binding: Binding, rows: Iterable[RowFacts]) -> list[RowFacts]:
    return sorted(rows, key=lambda row: order_key(binding, row))


def is_settled(binding: Binding, row: RowFacts) -> bool:
    return row.outcome is not None and row.outcome in binding.settled


def open_rows(binding: Binding, rows: Iterable[RowFacts]) -> list[RowFacts]:
    """The group's open rows in canonical order, under the declared mode.

    `row`: every row whose outcome is not settled is open.
    `streak`: the rows after the latest settled row, or every row when none is.
    """
    ordered_rows = ordered(binding, rows)
    if binding.settle == "streak":
        last = max(
            (index for index, row in enumerate(ordered_rows) if is_settled(binding, row)),
            default=-1,
        )
        return ordered_rows[last + 1 :]
    return [row for row in ordered_rows if not is_settled(binding, row)]


def group_rows(rows: Iterable[RowFacts]) -> dict[str, list[RowFacts]]:
    """Group path -> its rows. A row that links two group pages counts in both."""
    groups: dict[str, list[RowFacts]] = {}
    for row in rows:
        for path in row.groups:
            groups.setdefault(path, []).append(row)
    return groups


def _date_text(value: str | None) -> str:
    """`2026-09-27` -> `27 Sep`; an unparseable or missing value reads as itself."""
    if not value:
        return "no date"
    try:
        parsed = dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{parsed.day} {parsed.strftime('%b')}"


def group_order(group: Mapping[str, Any]) -> tuple:
    """THE one group order, shared by the write advisory and the recall block.

    Open count descending, then the last open date descending with a missing
    date last, then the group path. Consumers sort the served group summaries
    (`{"open_count", "last_open", "path", ...}`), never their own shape.
    """
    last = str(group.get("last_open") or "")
    return (
        -int(group.get("open_count") or 0),
        (not last, tuple(-ord(char) for char in last)),
        str(group.get("path") or ""),
    )


def pointer_line(group: Mapping[str, Any]) -> str:
    """The repeatable outcome line one recall pointer leads with.

    A reader can repeat it to the user as is; the dates read as `27 Sep`,
    the style the finding's own detail uses. A regressed group ends with the
    settled date it failed again after.
    """
    title = str(group.get("title") or "") or str(group.get("path") or "")
    count = int(group.get("open_count") or 0)
    first = _date_text(group.get("first_open"))
    last = _date_text(group.get("last_open"))
    span = f"on {first}" if first == last else f"from {first} to {last}"
    line = (
        f"{title!r} has {count} open row{'s' if count != 1 else ''} "
        f"{span}; read them before you start again."
    )
    if group.get("regressed"):
        settled = _date_text(group.get("latest_settled"))
        line = f"{line[:-1]}; it failed again after it was settled on {settled}."
    return line


def component_for(
    manifest: Any,
    binding: Binding,
    group_path: str,
    *,
    group_title: str,
    group_ref: str | None,
) -> dict[str, Any]:
    """The primitives one finding needs, minus its rows (JSON-serialisable).

    Stored beside the group's row facts in the due-state projection, so a serve
    under a narrower audience rebuilds the finding through
    `recurrence_component` -- the family's own composer -- instead of forming a
    second opinion. `item_key` and `records_collection` deliberately reuse the
    outcome family's entry identity: two collections may share a group page, so
    an entry key is (group path, records collection), as `_entry_binding` keys.
    """
    return {
        "family": FAMILY,
        "records_title": str(getattr(manifest, "title", "") or ""),
        "records_collection": str(getattr(manifest, "path", "") or ""),
        "records_collection_id": str(getattr(manifest, "collection_id", "") or ""),
        "item_key": group_path,
        "group_path": group_path,
        "group_title": group_title,
        "group_ref": group_ref,
        "settle": binding.settle,
        "settled": sorted(binding.settled),
        "threshold": binding.threshold,
        "binding": {
            "field": binding.field,
            "target": dict(binding.target_declared),
            "occurred": binding.occurred,
            "outcome": binding.outcome,
            "settled": sorted(binding.settled),
            "settle": binding.settle,
            "threshold": binding.threshold,
        },
    }


def _facts(rows: Iterable[Any]) -> list[RowFacts]:
    return [
        row if isinstance(row, RowFacts) else RowFacts.from_dict(row)
        for row in rows
    ]


def recurrence_component(component: Mapping[str, Any], rows: Iterable[Any]) -> Any | None:
    """One finding, composed from a component and the group's rows in scope.

    THE composer for this family: the full audit, the write delta and the serve
    filter all call it, so a filtered recompose equals a fresh pass under the
    same view. `rows` accepts `RowFacts` or their serialized dicts; an open
    count below `threshold` is not a finding.
    """
    from . import audit as audit_module  # noqa: PLC0415 -- finding type only
    from . import structured_collections as collections_module

    facts = _facts(rows)
    settle = str(component.get("settle") or "row")
    settled = frozenset(str(value) for value in component.get("settled") or ())
    binding = _ComponentBinding(settle, settled)
    ordered_rows = ordered(binding, facts)
    open_set = open_rows(binding, facts)
    threshold = int(component.get("threshold") or DEFAULT_THRESHOLD)
    if len(open_set) < threshold:
        return None
    settled_rows = [row for row in ordered_rows if is_settled(binding, row)]
    open_keys = sorted(row.key for row in open_set)
    open_paths = sorted({row.path for row in open_set})
    group_path = str(component.get("group_path") or "")
    group_title = str(component.get("group_title") or group_path)
    records_title = str(component.get("records_title") or "")
    collection_id = str(component.get("records_collection_id") or "")
    records_collection = str(component.get("records_collection") or "")
    first, last = open_set[0].occurred, open_set[-1].occurred
    latest_settled = settled_rows[-1].occurred if settled_rows else None
    span = (
        _date_text(first)
        if first == last
        else f"{_date_text(first)} to {_date_text(last)}"
    )
    settled_text = (
        f"{len(settled_rows)} settled, last on {_date_text(latest_settled)}"
        if settled_rows
        else "none settled"
    )
    # A regression is a streak whose open rows follow a settled row.
    regressed = settle == "streak" and bool(settled_rows)
    meta: dict[str, Any] = {
        # The group identity plus the sorted open row keys: a new open row
        # resurfaces a dismissed finding under the material-change rule, and a
        # settled row's removal from the open set does too.
        "signal_version": hashlib.sha256(
            json.dumps([group_path, open_keys], separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16],
        # One review item per (collection, group): two collections may report
        # the same page, and a dismissal belongs to exactly one of them.
        "review_partition": f"{records_collection}:{group_path}",
        # Never resolved by time: the sentinel every dateless due-state
        # category publishes, so serving sorts it after real overdue work.
        "due_since": dt.date.min.isoformat(),
        "group": str(component.get("group_ref") or "") or group_path,
        "group_title": group_title,
        "group_path": group_path,
        "records_collection": records_collection,
        "open_count": len(open_set),
        "first_open": first,
        "last_open": last,
        "open_rows": [
            collections_module.record_ref(collection_id, row.key)
            for row in open_set[:REF_LIMIT]
        ],
        # The two LATEST open rows of the full set, not a slice of the first
        # eight: the recall pointer names what happened most recently.
        "latest_open_rows": [
            collections_module.record_ref(collection_id, row.key)
            for row in open_set[-2:]
        ],
        "open_total": len(open_set),
        "settled_count": len(settled_rows),
        "latest_settled": latest_settled,
        **({"regressed": True} if regressed else {}),
        "binding": dict(component.get("binding") or {}),
    }
    return audit_module.AuditFinding(
        category=FAMILY,
        severity="info",
        path=group_path,
        detail=(
            f"{len(open_set)} open row(s) in {records_title!r} link the page "
            f"{group_title!r} ({span}); {settled_text}."
        ),
        proposed_fix=(
            "Surfaced for REVIEW only -- nothing is judged, written, or "
            "relinked. Read the open rows and, where one settles, settle it "
            "through the collection's existing record writer; where a row "
            "names the wrong page, relink the row yourself. Remove the "
            "manifest binding if these rows are not about this group."
        ),
        paths=open_paths[:REF_LIMIT],
        meta=meta,
        component={
            **dict(component),
            "rows": [row.to_dict() for row in ordered_rows],
        },
    )


class _ComponentBinding:
    """The ordering view of a serialized component: settle, settled, nothing else."""

    __slots__ = ("settle", "settled")

    def __init__(self, settle: str, settled: frozenset[str]) -> None:
        self.settle = settle
        self.settled = settled
