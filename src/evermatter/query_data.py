"""The `query_data` MCP tool: structured queries over vault data files (CSV/JSON).

Read-only. `find` discovers a dataset (via its markdown "dataset card");
`query_data` pulls exact rows / aggregates from the raw CSV/JSON the card points
at — filter by column / value / date-range, project columns, sort, paginate, or
aggregate (count / min / max / sum / avg / latest / distinct). KB datasets are
small, so the file is read into memory per call — no index, no new infra
(consistent with the "no vector DB needed at this scale" ethos).

Supports:
- CSV / TSV (header row → columns).
- JSON: a top-level array of objects, OR a nested array located via
  `record_path` (dotted, e.g. "sections.work_incapacity") or common-key
  auto-detect ("result"/"results"/"data"/"rows"/"items"/"entries").
- Dotted column names for nested JSON fields (e.g. "performer.name",
  "id.extension") everywhere a column is named — filters, columns, sort,
  aggregate.

Numeric comparisons coerce tolerantly (Estonian decimal comma "," → ".";
leading lab operators like "<0.4"/">75" are stripped for the comparison).
Date filters (`date_from`/`date_to`) compare ISO date strings lexicographically.
Deeply irregular JSON may still want a one-time flatten-to-CSV first; flat
tables are the sweet spot.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import io
import itertools
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import access, data_search, held_fs, media_store, media_types, originals, reserved_paths
from .query_compat import (
    DATE_LIKE as _DATE_LIKE,
)
from .query_compat import (
    DEFAULT_DATE_COLUMN,
    DEFAULT_OP,
    MISSING,
    QueryDataError,
    distinct_key,
    find_field,
    group_key,
    latest_aggregate,
    numeric_aggregate,
    profile_kind,
    sort_key,
)
from .query_compat import (
    OPS as _OPS,
)
from .query_compat import (
    coerce_num as _coerce_num,
)
from .query_compat import (
    get_field as _get_field,
)
from .query_compat import (
    match as _match,
)
from .vault import VaultPathError, VaultPathResolution, missing_path_reason, resolve_under_vault

log = logging.getLogger(__name__)

ALLOWED_SUFFIXES = (".csv", ".tsv", ".json")
MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB guard — KB datasets are small
HARD_ROW_CAP = 1000
DEFAULT_LIMIT = 100
PROFILE_MAX_DISTINCT = 20  # categorical/text columns expose up to this many distinct values
MAX_RESPONSE_BYTES = 64 * 1024
MAX_PARSED_ROWS = 10_000
_COMMON_RECORD_KEYS = ("result", "results", "data", "rows", "items", "entries")


@dataclass
class QueryDataResult:
    """Bounded answer with optional evidence from the exact parsed byte snapshot.

    Row indices name zero-based data records (CSV excludes its header); index
    zero for json_object names the root object, not an array. Aggregates carry
    the source descriptor only. Adapter rows without raw bytes omit provenance.
    """

    path: str
    format: str
    total_rows: int  # rows in the dataset
    total_matched: int  # rows matching the filters (before limit/offset)
    returned: int
    columns: list[str]
    rows: list[dict]
    aggregate: Any = None
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)
    provenance: dict[str, Any] | None = None
    #: The outcome in one sentence that the agent can repeat to the person, for a look at a page's data or a search.
    summary: str | None = None
    #: Members that a search matched; `total_matched` counts the entries that they form.
    matched_members: int | None = None

    def as_dict(self) -> dict:
        result = {
            "path": self.path,
            "format": self.format,
            "total_rows": self.total_rows,
            "total_matched": self.total_matched,
            "returned": self.returned,
            "columns": self.columns,
            "rows": self.rows,
            "aggregate": self.aggregate,
            "truncated": self.truncated,
            "warnings": self.warnings,
        }
        if self.provenance is not None:
            result["provenance"] = self.provenance
        if self.matched_members is not None:
            result["matched_members"] = self.matched_members
        if self.summary is not None:
            result = {"summary": self.summary, **result}
        return result


def _bounded_limit(value: int | None) -> int:
    """Keep every row response within the documented positive hard cap."""
    if value is None:
        return DEFAULT_LIMIT
    try:
        limit = int(value)
    except (TypeError, ValueError) as error:
        raise QueryDataError("BAD_LIMIT", "limit must be an integer") from error
    return min(limit, HARD_ROW_CAP) if limit > 0 else DEFAULT_LIMIT


def _bounded_response_rows(
    rows: list[dict], *, overhead: int = 0, row_indices: list[int] | None = None,
) -> tuple[list[dict], bool]:
    """Keep serialized query data within a modest, explicit response budget."""
    size = 2 + overhead  # JSON list brackets plus optional provenance
    bounded: list[dict] = []
    for index, row in enumerate(rows):
        row_size = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        separator = 1 if bounded else 0
        if row_indices is not None:
            row_size += len(str(row_indices[index])) + separator
        if size + separator + row_size > MAX_RESPONSE_BYTES:
            return bounded, True
        bounded.append(row)
        size += separator + row_size
    return bounded, False


def _bounded_aggregate(value: Any, *, overhead: int = 0) -> tuple[Any, bool]:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) + overhead <= MAX_RESPONSE_BYTES:
        return value, False
    return {"truncated": True, "reason": "aggregate exceeds response size cap"}, True


def _locate_array(
    data: Any, record_path: str | None, warnings: list[str],
) -> tuple[list, str, str | None]:
    if record_path:
        located = _get_field(data, record_path) if isinstance(data, (dict, list)) else None
        if not isinstance(located, list):
            raise QueryDataError(
                "BAD_RECORD_PATH",
                f"record_path {record_path!r} did not resolve to a JSON array",
            )
        return located, "json_array", record_path
    if isinstance(data, list):
        return data, "json_array", None
    if isinstance(data, dict):
        for k in _COMMON_RECORD_KEYS:
            if isinstance(data.get(k), list):
                warnings.append(f"auto-detected record array at top-level key {k!r}")
                return data[k], "json_array", k
        warnings.append("JSON root is an object with no obvious array; treated as a single row")
        return [data], "json_object", None
    raise QueryDataError("BAD_JSON", "JSON root is neither an array nor an object")


#: Rows whose keys name a dataset's columns when a query names none.
INFERENCE_ROWS = 500


def prime_rows(
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]], rows: Iterable[Mapping[str, Any]],
) -> None:
    """Let a projector that resolves what many rows name at once see `rows` before any of them is projected.

    Such a projector has a `prime` method (`record_governance._LinkProjector`); a timed wrapper keeps it as
    `__wrapped__`. Every site that projects many rows primes them here first: a row projected unprimed looks
    up the rows its links name by itself."""
    prime = getattr(inspect.unwrap(project_values), "prime", None)
    if prime is not None:
        prime(rows)


def project_rows(
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]], rows: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """`project_values` over `rows`, after `prime_rows`."""
    prime_rows(project_values, rows)
    return [project_values(row) for row in rows]


def _infer_columns(
    rows: list[dict],
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> list[str]:
    cols: list[str] = []
    seen: set[str] = set()
    leading = [r for r in rows[:INFERENCE_ROWS] if isinstance(r, dict)]
    primed_to, batch = 0, 1
    for index, r in enumerate(leading):
        candidates = r
        if project_values is not None:
            if index == primed_to:
                # Prime the next rows' unseen keys in batches that double. The first rows usually show every
                # column, so priming every leading row up front decided the links of a whole collection for
                # one page; a single batch per row would decide a column that no row shows one row at a time.
                prime_rows(project_values, [{k: v for k, v in row.items() if k not in seen}
                                            for row in leading[primed_to:primed_to + batch]])
                primed_to, batch = primed_to + batch, batch * 2
            # A key that projection withholds is never seen, so each later row that holds it is projected again.
            candidates = {k: v for k, v in r.items() if k not in seen}
            if not candidates:
                continue
            candidates = project_values(candidates)
        for k in candidates:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols


def load_generic_rows(
    vault_root: Path,
    relative_path: str,
    suffix: str,
    record_path: str | None = None,
    *,
    provenance: dict[str, Any] | None = None,
) -> tuple[str, list[dict], list[str], list[str]]:
    """Read an authorized logical dataset through its retained original before parsing."""

    return load_rows_bytes(read_original(vault_root, relative_path).data, suffix, record_path, provenance=provenance)


def read_original(vault_root: Path, relative_path: str) -> reserved_paths.GenericFileSnapshot:
    """The bytes of an authorized logical original, within the byte limit.

    A page's HTML may be stored away, and reading restores it as any read of an original does. When its store
    cannot be reached, the answer says so and does not say that the file is missing.
    """
    try:
        return media_store.read_original_bytes(vault_root, relative_path, max_bytes=MAX_FILE_BYTES)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "TOO_LARGE":
            raise QueryDataError("TOO_LARGE", "dataset exceeds the byte limit") from None
        if error.code in {
            "CAPABILITY_UNAVAILABLE",
            "IDENTITY_CHANGED",
            "MISSING",
            "RESERVED_PATH",
            "UNSAFE_PATH",
        }:
            raise QueryDataError("NOT_FOUND", "dataset could not be read") from None
        raise QueryDataError("UNREADABLE", "dataset could not be read safely") from None
    except (media_store.MediaStoreError, held_fs.HeldFsError):
        raise QueryDataError(
            "ORIGINAL_UNAVAILABLE",
            "the original is stored away and its store cannot be reached now; it is not missing, so try again later",
        ) from None


def load_rows_bytes(
    data: bytes, suffix: str, record_path: str | None = None,
    *, provenance: dict[str, Any] | None = None, document: list | None = None,
) -> tuple[str, list[dict], list[str], list[str]]:
    """Parse one already-read canonical dataset snapshot without a second file read.

    `document` receives a JSON file's parsed document before its rows are located and bounded.
    """
    suffix = suffix.lower()
    if len(data) > MAX_FILE_BYTES:
        raise QueryDataError("TOO_LARGE", "dataset exceeds the byte limit")
    warnings: list[str] = []
    if suffix in (".csv", ".tsv"):
        delimiter = "\t" if suffix == ".tsv" else ","
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise QueryDataError("INVALID_DATASET_ENCODING", "dataset is not UTF-8") from error
        with io.StringIO(text, newline="") as f:
            reader = csv.DictReader(f, delimiter=delimiter)
            rows = [dict(r) for r in itertools.islice(reader, MAX_PARSED_ROWS + 1)]
            cols = list(reader.fieldnames or [])
        if len(rows) > MAX_PARSED_ROWS:
            raise QueryDataError("TOO_MANY_ROWS", "dataset exceeds the parsed row limit")
        fmt = "tsv" if suffix == ".tsv" else "csv"
        record_kind, resolved_path = "csv_records", None
    elif suffix == ".json":
        payload = _loads(data)
        if document is not None:
            document.append(payload)
        rows, cols, record_kind, resolved_path = _json_rows(payload, record_path, warnings)
        fmt = "json"
    else:
        raise QueryDataError(
            "UNSUPPORTED_FORMAT", f"only {list(ALLOWED_SUFFIXES)} supported, got {suffix!r}"
        )
    if provenance is not None:
        provenance.update(
            sha256=hashlib.sha256(data).hexdigest(), size=len(data),
            record_kind=record_kind, record_path=resolved_path,
        )
    return fmt, rows, cols, warnings


def _loads(data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise QueryDataError("BAD_JSON", f"could not parse JSON: {e}") from None


def _json_rows(
    payload: Any, record_path: str | None, warnings: list[str],
) -> tuple[list[dict], list[str], str, str | None]:
    """The rows of a parsed JSON document: its array, located within the row limit. Also the page document's."""
    arr, record_kind, resolved_path = _locate_array(payload, record_path, warnings)
    if len(arr) > MAX_PARSED_ROWS:
        raise QueryDataError("TOO_MANY_ROWS", "dataset exceeds the parsed row limit")
    rows = [r if isinstance(r, dict) else {"value": r} for r in arr]
    return rows, _infer_columns(rows), record_kind, resolved_path


def _member_row(
    payload: Any, record_path: str | None, refusal: QueryDataError,
) -> tuple[list[dict], list[str], str, str | None]:
    """The one row of a path to an object or a single value; `refusal` stands where the path does not exist.

    `dataset.query` adds this. The loader that Records and episodes share keeps refusing such a path, because a
    row there must come from a list. A member whose value is null exists and gives a row, unlike a missing one.
    """
    found = find_field(payload, record_path) if record_path else MISSING
    if refusal.code != "BAD_RECORD_PATH" or found is MISSING:
        raise refusal
    rows = [found if isinstance(found, dict) else {"value": found}]
    return rows, _infer_columns(rows), "json_object" if isinstance(found, dict) else "json_value", record_path


def _aggregate(matched: list[dict], spec: str, date_col: str | None) -> dict:
    spec = spec.strip()
    if spec == "count":
        return {"count": len(matched)}
    if ":" not in spec:
        raise QueryDataError(
            "BAD_AGGREGATE",
            "aggregate must be 'count' or 'func:column' (func in min,max,sum,avg,latest,distinct)",
        )
    func, col = (p.strip() for p in spec.split(":", 1))
    if func == "distinct":
        out: list[Any] = []
        seen: set[str] = set()
        total = 0
        for r in matched:
            v = _get_field(r, col)
            key = distinct_key(v)
            if key not in seen:
                seen.add(key)
                total += 1
                if len(out) < PROFILE_MAX_DISTINCT:
                    out.append(v)
        return {"distinct": out, "n": total, "truncated": total > len(out)}
    if func == "group":
        counts: dict[str, tuple[Any, int]] = {}
        for row in matched:
            value = _get_field(row, col)
            key = group_key(value)
            prior = counts.get(key)
            counts[key] = (value, 1 if prior is None else prior[1] + 1)
        ordered = sorted(counts.values(), key=lambda pair: json.dumps(pair[0], ensure_ascii=False))
        groups = [
            {"value": value, "count": count} for value, count in ordered[:PROFILE_MAX_DISTINCT]
        ]
        return {"groups": groups, "n": len(counts), "truncated": len(counts) > len(groups)}
    if func == "latest":
        return latest_aggregate(matched, date_col or col)
    if func in ("min", "max", "sum", "avg"):
        return numeric_aggregate(matched, func, col)
    raise QueryDataError("BAD_AGGREGATE", f"unknown aggregate func {func!r}")


# ---------------- profile (the dataset-card "what it holds" engine) ----------------


@dataclass
class ColumnProfile:
    """Deterministic per-column summary — the searchable signal of a dataset.

    Pure "measure": numeric → range/sum/avg; date → earliest/latest; otherwise a
    capped list of distinct values (vendors, item names…). No LLM — Claude writes
    the prose "what this holds" line; this only stats the raw rows.
    """

    name: str
    kind: str  # numeric | date | categorical | text
    non_null: int
    distinct: int
    min: float | None = None
    max: float | None = None
    sum: float | None = None
    avg: float | None = None
    earliest: str | None = None
    latest: str | None = None
    top_values: list[Any] | None = None
    distinct_truncated: bool = False

    def as_dict(self) -> dict:
        d: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "non_null": self.non_null,
            "distinct": self.distinct,
        }
        for k in ("min", "max", "sum", "avg", "earliest", "latest", "top_values"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.distinct_truncated:
            d["distinct_truncated"] = True
        return d


def _profile_column(
    name: str, values: list[Any], *, max_distinct: int = PROFILE_MAX_DISTINCT
) -> ColumnProfile:
    non_null = [v for v in values if v not in (None, "")]
    n = len(non_null)
    seen: list[Any] = []
    seen_keys: set[str] = set()
    for v in non_null:
        k = str(v)
        if k not in seen_keys:
            seen_keys.add(k)
            if len(seen) < max_distinct:
                seen.append(v)
    distinct = len(seen_keys)
    distinct_truncated = distinct > len(seen)

    nums = [x for v in non_null if (x := _coerce_num(v)) is not None]
    date_like = sum(1 for v in non_null if _DATE_LIKE.search(str(v)))
    kind = profile_kind(name, n, len(nums), date_like, distinct, max_distinct)

    # Date when the name says so or values look date-shaped — but never when the
    # column is predominantly plain numbers (guards a numeric col named "...date").
    if kind == "date":
        svals = [str(v) for v in non_null]
        return ColumnProfile(
            name,
            "date",
            n,
            distinct,
            earliest=min(svals),
            latest=max(svals),
            distinct_truncated=distinct_truncated,
        )
    if kind == "numeric":
        return ColumnProfile(
            name,
            "numeric",
            n,
            distinct,
            min=min(nums),
            max=max(nums),
            sum=sum(nums),
            avg=sum(nums) / len(nums),
            distinct_truncated=distinct_truncated,
        )
    return ColumnProfile(
        name,
        kind,
        n,
        distinct,
        top_values=seen,
        distinct_truncated=distinct_truncated,
    )


def profile_data(
    vault_root: Path,
    *,
    path: str,
    record_path: str | None = None,
    max_distinct: int = PROFILE_MAX_DISTINCT,
) -> dict:
    """Deterministic content profile of a CSV/JSON file — feeds a dataset card.

    Returns `{path, format, total_rows, columns: [ColumnProfile.as_dict()...],
    warnings}`. The half of the tabular-search pattern that captures *what a
    dataset holds* without embedding raw rows: a markdown dataset card renders
    this (vendors, item names, totals, date ranges) and is embedded; the rows
    stay queryable only via `query_data`.
    """
    try:
        abs_path, rel = originals.resolve_original_path(vault_root, path)
    except VaultPathError as e:
        raise QueryDataError(e.code, e.reason) from None
    if abs_path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise QueryDataError("UNSUPPORTED_FORMAT", f"only {list(ALLOWED_SUFFIXES)} supported")
    fmt, rows, cols, warnings = load_generic_rows(
        vault_root, rel, abs_path.suffix, record_path
    )
    profiles = [
        _profile_column(c, [_get_field(r, c) for r in rows], max_distinct=max_distinct).as_dict()
        for c in cols
    ]
    return {
        "path": rel,
        "format": fmt,
        "total_rows": len(rows),
        "columns": profiles,
        "warnings": warnings,
    }


def _render_column_line(c: dict) -> str:
    name, kind = c["name"], c["kind"]
    if kind == "numeric":
        return (
            f"- **{name}** (numeric): min {c.get('min')}, max {c.get('max')}, "
            f"sum {c.get('sum')}, avg {round(c['avg'], 2) if c.get('avg') is not None else None}"
        )
    if kind == "date":
        return f"- **{name}** (date): {c.get('earliest')} → {c.get('latest')}"
    vals = ", ".join(str(v) for v in (c.get("top_values") or []))
    label = "categorical" if kind == "categorical" else "text"
    suffix = "" if kind == "categorical" else " (sample)"
    return f"- **{name}** ({label}, {c['distinct']} distinct){suffix}: {vals}"


def build_dataset_card(profile: dict, *, title: str | None = None) -> str:
    """Render a `profile_data` result into a markdown dataset card.

    The card is the embedded, `find`-able surface for a data file: a `dataset`
    page whose body carries the salient content (vendors, items, ranges) plus a
    prose placeholder for Claude's "what this holds" summary and a `data_file:`
    pointer the reader follows into `query_data`. Raw rows are never embedded.
    """
    data_file = profile["path"]
    title = title or Path(data_file).stem
    cols = profile["columns"]
    lines = [
        "---",
        "type: dataset",
        f"title: {title}",
        f"data_file: {data_file}",
        f"format: {profile['format']}",
        f"rows: {profile['total_rows']}",
        "---",
        "",
        f"# {title}",
        "",
        "## What this holds",
        "",
        "<!-- TODO: one-line prose summary of what this dataset contains (Claude fills this in) -->",
        "",
        "## Profile",
        "",
        f"_Auto-generated from {data_file} ({profile['total_rows']} rows) — regenerate when the data changes._",
        "",
        "Columns: " + ", ".join(c["name"] for c in cols),
        "",
    ]
    lines.extend(_render_column_line(c) for c in cols)
    return "\n".join(lines) + "\n"


def _profile_payload(rows: list[dict], cols: list[str], fmt: str, rel: str) -> dict:
    """Profile already-loaded rows and render a card — the `aggregate="profile"` result."""
    profile = {
        "path": rel,
        "format": fmt,
        "total_rows": len(rows),
        "columns": [_profile_column(c, [_get_field(r, c) for r in rows]).as_dict() for c in cols],
    }
    return {"profile": profile, "dataset_card": build_dataset_card(profile)}


def query_data(
    vault_root: Path,
    *,
    path: str,
    record_path: str | None = None,
    filters: list[dict] | None = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool = False,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    aggregate: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_column: str | None = None,
    search: str | None = None,
    authorize_path: Callable[[str], bool] | None = None,
) -> QueryDataResult:
    """Query a CSV/JSON data file under the vault, or the data blocks of a saved HTML page. See module docstring."""
    try:
        resolution = resolve_under_vault(vault_root, path, return_details=True)
    except VaultPathError as e:
        raise QueryDataError(e.code, e.reason) from None
    assert isinstance(resolution, VaultPathResolution)
    spellings = tuple(dict.fromkeys((resolution.relative, resolution.resolved_relative)))
    absent = QueryDataError("NOT_FOUND", missing_path_reason(path))
    # Authorization comes first and covers the caller's spelling and the resolved
    # one (`//`, `/./` and aliases name the same file). Existence, exclusion, type
    # and suffix are checked after it, so a path the caller may not see refuses
    # with the absent text before any of them can answer differently.
    if authorize_path is not None and not all(authorize_path(spelling) for spelling in spellings):
        raise absent
    # `excluded` paths (_access.yaml) refuse identically to a missing path, for the
    # same reason, and before the type and suffix checks that would tell them apart.
    if any(access.refuse_if_excluded(vault_root, spelling) for spelling in spellings):
        raise absent
    try:
        abs_path, rel = originals.resolve_original_path(vault_root, path)
    except VaultPathError as e:
        raise QueryDataError(e.code, e.reason) from None
    suffix = abs_path.suffix.lower()
    # A saved page is read through its original's suffix, and `.html` stays out of ALLOWED_SUFFIXES: that tuple
    # also decides which uploads are stored as datasets and get a card.
    page = suffix not in ALLOWED_SUFFIXES and media_types.media_type_for(abs_path) == "html"
    if not page and suffix not in ALLOWED_SUFFIXES:
        raise QueryDataError("UNSUPPORTED_FORMAT", f"only {list(ALLOWED_SUFFIXES)} supported")
    record_path = record_path or None
    _refuse_mixed_arguments(
        page=page, suffix=suffix, search=search, record_path=record_path,
        other=[name for name, given in (
            ("filters", filters), ("columns", columns), ("sort_by", sort_by), ("descending", descending),
            ("aggregate", aggregate), ("date_from", date_from), ("date_to", date_to), ("date_column", date_column),
        ) if given],
        paged=[name for name, given in (("limit", limit != DEFAULT_LIMIT), ("offset", bool(offset))) if given],
    )

    snapshot = read_original(vault_root, rel)
    warnings: list[str] = []
    provenance: dict[str, Any] = {}
    if page:
        from . import page_data

        data = page_data.read(snapshot.data)
        if not data.blocks:
            raise QueryDataError(
                "NO_DATA_BLOCK",
                "this saved page holds no JSON data block, so there is no data to query; its text is in the Source",
            )
        document: Any = data.document
        warnings = [f"{block.name} is not readable: {block.problem}" for block in data.blocks if block.problem]
        if search is None and record_path is None:
            return _look(rel, data, warnings)
    elif search is not None:
        document = _json_document(snapshot.data)
    if search is not None:
        return _search(rel, "html_data" if page else "json", document, search, record_path, limit, offset, page, warnings)

    if page:
        try:
            rows, cols, record_kind, resolved_path = _json_rows(document, record_path, warnings)
        except QueryDataError as error:
            rows, cols, record_kind, resolved_path = _member_row(document, record_path, error)
        fmt = "html_data"
        provenance.update(
            sha256=hashlib.sha256(snapshot.data).hexdigest(), size=len(snapshot.data),
            record_kind=record_kind, record_path=resolved_path,
        )
    else:
        whole: list = []
        try:
            fmt, rows, cols, warnings = load_rows_bytes(
                snapshot.data, suffix, record_path, provenance=provenance, document=whole,
            )
        except QueryDataError as error:
            rows, cols, record_kind, resolved_path = _member_row(whole[0] if whole else None, record_path, error)
            fmt = "json"
            provenance.update(
                sha256=hashlib.sha256(snapshot.data).hexdigest(), size=len(snapshot.data),
                record_kind=record_kind, record_path=resolved_path,
            )
    return evaluate_rows(
        rows,
        path=rel,
        format=fmt,
        columns_available=cols,
        warnings=warnings,
        filters=filters,
        columns=columns,
        sort_by=sort_by,
        descending=descending,
        limit=limit,
        offset=offset,
        aggregate=aggregate,
        date_from=date_from,
        date_to=date_to,
        date_column=date_column,
        provenance=provenance,
    )


#: What a look or a search reply keeps free for its summary and warnings, within `MAX_RESPONSE_BYTES`.
_REPLY_ROOM = 2048


def _refuse_mixed_arguments(
    *, page: bool, suffix: str, search: str | None, record_path: str | None, other: list[str], paged: list[str],
) -> None:
    """Refuse a call that mixes arguments a search or a look does not take, naming them.

    `other` are the arguments given that go with neither, `paged` the limit and offset that differ from their
    defaults: a search takes those two, and counts entries with them. A default value counts as no argument.
    """
    if search is not None:
        if not search.strip():
            raise QueryDataError("BAD_SEARCH", "search needs a text to look for")
        if suffix in (".csv", ".tsv"):
            raise QueryDataError(
                "BAD_SEARCH",
                "search is for JSON files and saved pages; on a CSV or TSV file use filters with the icontains op",
            )
        if other:
            raise QueryDataError(
                "BAD_SEARCH",
                f"search cannot be combined with {' and '.join(other)}; it goes only with record_path, limit and offset",
            )
    elif page and record_path is None and (other or paged):
        raise QueryDataError(
            "BAD_PAGE_CALL",
            f"a saved page's path alone lists the names in its data and takes no other argument; remove "
            f"{' and '.join(other + paged)}, or add record_path to read part of the data, or search to find a figure",
        )


def _json_document(data: bytes) -> Any:
    """A JSON file's parsed document for a search, within the depth limit that a saved page's blocks keep."""
    from . import source_inspection  # source_inspection imports this module

    if source_inspection.json_too_deep(data):
        raise QueryDataError("BAD_JSON", f"JSON is nested deeper than {source_inspection.MAX_JSON_DEPTH} levels")
    return _loads(data)


def _look(rel: str, data: Any, warnings: list[str]) -> QueryDataResult:
    """The names in a saved page's data: each block with its size, tables and member names."""
    from . import page_data

    rows, left_out = page_data.look(data, MAX_RESPONSE_BYTES - _REPLY_ROOM)
    unreadable = sum(1 for block in data.blocks if block.problem)
    summary = (
        f"This saved page holds {len(data.blocks)} data block(s)" + (f", {unreadable} not readable" if unreadable else "")
        + ". Each row gives a block's size, tables and member names. Call again with search to find a figure by a"
        + " word in its path or value, or with record_path to read part of the data."
        + (f" {left_out} names are left out of the list; search finds them." if left_out else "")
    )
    return QueryDataResult(
        path=rel, format="html_data", total_rows=len(rows), total_matched=len(rows), returned=len(rows),
        columns=list(dict.fromkeys(key for row in rows for key in row)),
        rows=rows, truncated=bool(left_out), warnings=warnings, summary=summary,
    )


def _search(
    rel: str, fmt: str, document: Any, text: str, record_path: str | None, limit: int, offset: int, page: bool,
    warnings: list[str],
) -> QueryDataResult:
    """The members of a JSON document, or of a saved page's data, whose path or value holds `text`."""
    part, steps = document, 0
    if record_path:
        part, steps = find_field(document, record_path), len(record_path.split("."))
        if part is MISSING:
            raise QueryDataError("BAD_RECORD_PATH", f"record_path {record_path!r} did not resolve to a JSON value")
    found = data_search.search(part, text, prefix=record_path or "", steps=steps)
    limit, offset = _bounded_limit(limit), max(0, int(offset))
    window = found.entries[offset : offset + limit]
    shown, cut = _bounded_response_rows(window, overhead=_REPLY_ROOM)
    if cut:
        warnings = [*warnings, "response size cap truncated returned rows"]
    subject = "this saved page's data" if page else "this file"
    if not found.entries:
        summary = (
            f"No member of {subject} holds {text!r} in its path or value. The data may use another word."
            + (" Call with only the page's path to list the names in its data." if page else "")
        )
    elif not window:
        summary = f"Offset {offset} is past the {len(found.entries):,} entries that match {text!r}; offset counts entries."
    else:
        unspelled = " An entry with a null path has a name that a path cannot spell." if any(
            entry["path"] is None for entry in shown
        ) else ""
        summary = (
            f"{found.matched:,} of {found.searched:,} members hold {text!r} in their path or value. They form "
            f"{len(found.entries):,} entries, fewest path steps first; this reply holds entries {offset + 1} to "
            f"{offset + len(shown)}. Each exact path works as record_path.{unspelled}"
        )
    return QueryDataResult(
        path=rel, format=fmt, total_rows=found.searched, total_matched=len(found.entries), returned=len(shown),
        columns=["pattern", "members", "path", "value"], rows=shown,
        truncated=offset + len(shown) < len(found.entries), warnings=warnings, summary=summary,
        matched_members=found.matched,
    )


def evaluate_rows(
    rows: list[dict],
    *,
    path: str,
    format: str,
    columns_available: list[str] | None = None,
    warnings: list[str] | None = None,
    filters: list[dict] | None = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool = False,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
    aggregate: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_column: str | None = None,
    provenance: dict[str, Any] | None = None,
    string_columns: frozenset[str] = frozenset(),
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    bound_response: bool = True,
) -> QueryDataResult:
    """Apply the dataset query contract to already-loaded adapter rows.

    `string_columns` names the columns a manifest declares strings; their filters compare as strings.
    `project_values` is a trusted field-independent projector. Its caller proves selection is invariant.
    `bound_response` is False only for a caller that bounds the page itself, by the bytes of its final reply.
    """
    cols = list(columns_available or _infer_columns(rows, project_values))
    warnings = list(warnings or ())
    total_rows = len(rows)

    flt: list[dict] = []
    for f0 in filters or []:
        if not isinstance(f0, dict) or not f0.get("column"):
            raise QueryDataError("BAD_FILTER", f"each filter needs a 'column': {f0!r}")
        if f0.get("op", DEFAULT_OP) not in _OPS:
            raise QueryDataError("BAD_OP", f"unknown op {f0.get('op')!r}; allowed: {sorted(_OPS)}")
        flt.append(f0)

    date_col = date_column or (DEFAULT_DATE_COLUMN if DEFAULT_DATE_COLUMN in cols else None)
    if (date_from or date_to) and not date_col:
        warnings.append("date_from/date_to ignored: no date column found (pass date_column=)")
    if date_col and date_from:
        flt.append({"column": date_col, "op": "gte", "value": date_from})
    if date_col and date_to:
        flt.append({"column": date_col, "op": "lte", "value": date_to})

    matched = [(i, r) for i, r in enumerate(rows)
               if all(_match(r, f, as_string=f["column"] in string_columns) for f in flt)]
    total_matched = len(matched)
    provenance = dict(provenance) if provenance else None
    if provenance is not None and not aggregate:
        provenance["row_indices"] = []
    overhead = (
        len(json.dumps({"provenance": provenance, "aggregate" if aggregate else "rows": []}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) - 2
        if provenance is not None else 0
    )
    provenance_truncated = overhead + 2 > MAX_RESPONSE_BYTES
    if provenance_truncated:
        provenance, overhead = None, 0
        warnings.append("provenance unavailable: source descriptor exceeds response size cap")

    if aggregate:
        matched_rows = [r for _, r in matched]
        if aggregate.strip() == "profile":
            agg: Any = _profile_payload(matched_rows, cols, format, path)
        else:
            agg = _aggregate(matched_rows, aggregate, date_col)
            if project_values is not None and isinstance(agg.get("row"), dict):
                agg = {**agg, "row": project_values(agg["row"])}  # a `latest` answer returns its row
        return present_aggregate(
            agg, path=path, format=format, total_rows=total_rows, total_matched=total_matched,
            columns=cols, warnings=warnings, provenance=provenance, overhead=overhead,
            provenance_truncated=provenance_truncated,
        )

    if sort_by:
        matched.sort(key=lambda pair: sort_key(_get_field(pair[1], sort_by)), reverse=descending)

    limit = _bounded_limit(limit)
    offset = max(0, int(offset))
    return present_rows(
        matched[offset : offset + limit], path=path, format=format, total_rows=total_rows,
        total_matched=total_matched, offset=offset, columns=columns, available=cols, warnings=warnings,
        provenance=provenance, overhead=overhead, provenance_truncated=provenance_truncated,
        project_values=project_values, bound_response=bound_response,
    )


def present_aggregate(
    agg: Any,
    *,
    path: str,
    format: str,
    total_rows: int,
    total_matched: int,
    columns: list[str],
    warnings: list[str],
    provenance: dict[str, Any] | None = None,
    overhead: int = 0,
    provenance_truncated: bool = False,
) -> QueryDataResult:
    """The bounded result of an aggregate, however its rows were selected."""
    bounded_agg, aggregate_truncated = _bounded_aggregate(agg, overhead=overhead)
    if overhead + len(json.dumps(bounded_agg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_RESPONSE_BYTES:
        provenance, provenance_truncated = None, True
        warnings.append("provenance unavailable: source descriptor exceeds response size cap")
        bounded_agg, aggregate_truncated = _bounded_aggregate(agg)
    if aggregate_truncated:
        warnings.append("response size cap truncated aggregate")
    return QueryDataResult(
        path=path,
        format=format,
        total_rows=total_rows,
        total_matched=total_matched,
        returned=0,
        columns=columns,
        rows=[],
        aggregate=bounded_agg,
        truncated=aggregate_truncated or provenance_truncated,
        warnings=warnings,
        provenance=provenance,
    )


def present_rows(
    window: list[tuple[int, dict]],
    *,
    path: str,
    format: str,
    total_rows: int,
    total_matched: int,
    offset: int,
    columns: list[str] | None,
    available: list[str],
    warnings: list[str],
    provenance: dict[str, Any] | None = None,
    overhead: int = 0,
    provenance_truncated: bool = False,
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    bound_response: bool = True,
) -> QueryDataResult:
    """The bounded result of one page: ``window`` holds its ``(row index, row)`` pairs in answer order.

    `bound_response` is False only for a caller that bounds the page itself, by the bytes of its final reply.
    """
    truncated = (offset + len(window)) < total_matched

    if columns:
        if project_values is not None:
            # The projector is field-independent, so the columns' own fields project as they would in the whole row.
            roots = {str(c).split(".", 1)[0] for c in columns}
            window = list(zip((i for i, _ in window), project_rows(
                project_values, [{k: v for k, v in r.items() if k in roots} for _, r in window]), strict=True))
        out_rows = [{c: _get_field(r, c) for c in columns} for _, r in window]
        out_cols = list(columns)
    else:
        if project_values is not None:
            window = list(zip((i for i, _ in window), project_rows(project_values, [r for _, r in window]),
                              strict=True))
        out_rows = [r for _, r in window]
        out_cols = available
    row_indices = [i for i, _ in window] if provenance is not None else None
    response_truncated = False
    if bound_response:
        out_rows, response_truncated = _bounded_response_rows(
            out_rows, overhead=overhead, row_indices=row_indices,
        )
    if provenance is not None:
        provenance["row_indices"] = row_indices[:len(out_rows)]
    if response_truncated:
        warnings.append("response size cap truncated returned rows")
    truncated = truncated or response_truncated or provenance_truncated

    return QueryDataResult(
        path=path,
        format=format,
        total_rows=total_rows,
        total_matched=total_matched,
        returned=len(out_rows),
        columns=out_cols,
        rows=out_rows,
        aggregate=None,
        truncated=truncated,
        warnings=warnings,
        provenance=provenance,
    )
