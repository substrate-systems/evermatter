"""An import preview that drafts the calls which keep a table as Records (OpenSpec start-records-from-saved-files).

A preview without a collection lists the tables of a saved file, describes one table's rows, names the collections that
already hold some of its ids, and drafts the `records.create` call for it. A preview of a store collection with a
mapping that is not saved drafts the `records.revise` call that extends the collection. Every draft is a call that the
agent sends unchanged; this module writes nothing.

Only structure decides: a field's type comes from its values, a key from uniqueness, a match from stored keys. No key
name or value is read as a word.
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .. import automatic_collection, lifecycle_statuses, unicode_forms, vault
from .. import structured_collections as collections
from . import import_time, importer, schema, typed_storage
from .importer import (
    _ABSENT,
    _VALUE,
    PATH_BYTES,
    PREVIEW_HOLD_SECONDS,
    PREVIEW_ROWS,
    Row,
    _Context,
    _Rows,
)

#: Rows read before the search for matching collections, and the values of each key candidate it looks up.
SEARCH_ROWS = 500
#: Key candidates whose values the search looks up.
SEARCH_CANDIDATES = 5
#: Most collections that a preview lists, those whose rows agree most first.
LISTED_COLLECTIONS = 5
#: Collections, holding the most of the looked-up ids, whose rows a preview compares before it keeps the listed ones.
#: Many collections number their rows from 1, so the one that holds these rows need not hold the most ids; each compare
#: reads a manifest and the matched rows, so the share stays within the lookup's time.
COMPARED_COLLECTIONS = 12
#: The lookup's own share of a preview's time: reading the rows it looks up, then searching the stored keys. It counts
#: from the start of that read, so a slow source resolution cannot use it up; the call's limit still bounds the rest.
LOOKUP_SECONDS = 0.5
#: The list of a draft's `left_out` that names the columns beyond what a collection holds.
BEYOND = f"beyond_{importer.MAX_MAPPED_FIELDS}"
#: Characters shown of a column name that no mapping path can name.
UNNAMEABLE_CHARS = 80
#: Most of those names that a draft lists: an object keyed by addresses can hold one per row.
UNNAMEABLE_LISTED = 200
#: Most names in each list of columns that a draft leaves out: a file whose rows are keyed by ids has a column per id.
COLUMNS_LISTED = 200
#: Collections that one file's columns may fill before a draft stops offering the next: more columns than that are ids, not fields.
OFFERED_COLLECTIONS = 8
#: Largest JSON file whose tables a preview lists without a row path: it parses the file whole.
TABLE_WALK_BYTES = 8 << 20
#: Formats whose rows a preview drafts from, by the saved file's extension.
_FORMATS = {".json": "json-document", ".csv": "csv", ".ndjson": "ndjson", ".jsonl": "ndjson"}
#: Item field types that a JSON value of each kind drafts, and that a key of that kind takes.
_JSON_FIELD = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean"}
#: CSV column types in the order a column tries them, each when every filled cell parses as it.
# nosemgrep: ep-word-set -- Item field types that the manifest schema fixes and the importer's coercion implements.
_CSV_TYPES = ("integer", "number", "boolean", "date")


def _invalid(at: str, reason: str, **details: Any):
    importer._invalid(at, reason, **details)


# --- the rows of one table ------------------------------------------------------------------------------------------


@dataclass
class _Column:
    """What the rows read hold at one path: kinds, how many rows fill it, and its values while it may be the key."""

    path: str
    kinds: set[str] = field(default_factory=set)
    filled: int = 0
    sample: Any = None
    #: CSV only: the types that every filled cell parsed as so far.
    parses: set[str] = field(default_factory=lambda: set(_CSV_TYPES))
    #: The distinct values while every value differs, in order; None once one repeats or cannot be a key.
    values: list | None = field(default_factory=list)
    seen: set = field(default_factory=set)
    spaced: bool = False

    def take(self, value: Any, kind: str, *, keyable: bool) -> None:
        self.kinds.add(kind)
        self.filled += 1
        if self.sample is None:
            self.sample = value
        if self.values is None:
            return
        if not keyable or value in self.seen:
            self.values, self.seen = None, set()
            return
        self.seen.add(value)
        self.values.append(value)
        self.spaced = self.spaced or (isinstance(value, str) and any(char.isspace() for char in value))


class _Table:
    """The rows read from one table, held as per-path facts, and the first `SEARCH_ROWS` rows' scalar values, which the
    search compares with the stored rows that their ids match."""

    def __init__(self, fmt: str) -> None:
        self.fmt = fmt
        self.rows = 0
        self.columns: dict[str, _Column] = {}
        self.nested: set[str] = set()
        #: The names that no mapping path can name, each cut to its first characters.
        self.unnameable: set[str] = set()
        self.unnameable_more = False
        self.head: list[dict[str, Any]] = []
        self._into: dict[str, Any] | None = None

    def column(self, path: str) -> _Column:
        found = self.columns.get(path)
        if found is None:
            found = self.columns[path] = _Column(path)
        return found

    def add(self, value: Any) -> None:
        self.rows += 1
        self._into = {} if self.rows <= SEARCH_ROWS else None
        if self.fmt == "csv":
            for header, text in (value or {}).items():
                if isinstance(header, str) and len(header.encode()) > PATH_BYTES:
                    self._cannot_name(header)
                elif isinstance(header, str) and isinstance(text, str) and text != "":
                    self._csv_cell(header, text)
        elif isinstance(value, Mapping):
            self._json(value, "")
        elif value is not None:
            self._json_value(_VALUE, value)
        if self._into is not None:
            self.head.append(self._into)

    def _csv_cell(self, header: str, text: str) -> None:
        column = self.column(header)
        column.parses = {kind for kind in column.parses if importer._coerce(text, kind) is not _ABSENT}
        integer = "integer" in column.parses
        # A cell is a key value as an integer while the column parses as one, else as its text.
        timeish = importer._time_kind(text) is not None
        column.take(text, "string", keyable=not timeish and (integer or "number" not in column.parses))
        if self._into is not None:
            self._into[header] = text

    def _cannot_name(self, name: str) -> None:
        if len(self.unnameable) < UNNAMEABLE_LISTED:
            self.unnameable.add(name[:UNNAMEABLE_CHARS])
        else:
            self.unnameable_more = self.unnameable_more or name[:UNNAMEABLE_CHARS] not in self.unnameable

    def unnamed(self) -> dict[str, Any]:
        """A draft's `left_out` entry for the columns that no mapping path can name, where the file has such columns."""
        if not self.unnameable:
            return {}
        return {"unnameable": sorted(self.unnameable), **({"unnameable_more": True} if self.unnameable_more else {}),
                "unnameable_says": (f"No import can read a column whose name {'' if self.fmt == 'csv' else 'holds a dot or '}"
                                    f"is longer than {PATH_BYTES} bytes. To keep one, rename it in a copy of the file.")}

    def _json(self, value: Mapping[str, Any], prefix: str) -> None:
        for key, member in value.items():
            path = f"{prefix}{key}"
            if not isinstance(key, str) or not key or "." in key or len(path.encode()) > PATH_BYTES:
                self._cannot_name(path)  # a dotted mapping path cannot name it
                continue
            if isinstance(member, Mapping):
                self._json(member, f"{path}.")
            else:
                self._json_value(path, member)

    def _json_value(self, path: str, value: Any) -> None:
        if value is None:
            self.column(path)  # a path that only ever holds null is listed as empty, never drafted
            return
        if isinstance(value, list):
            if not value:
                self.column(path)
                return
            if self._into is not None:
                self._into[path] = value  # present, so a refresh does not clear the field that it fills
            inner = {importer._json_type(item) for item in value}
            if inner & {"object", "array", "null"}:
                self.nested.add(path)  # a nested table, which its own row path imports
                return
            kinds = {"number" if kind == "integer" else kind for kind in inner}
            self.column(path).take(None, f"array<{kinds.pop()}>" if len(kinds) == 1 else "array<mixed>", keyable=False)
            return
        kind = importer._json_type(value)
        timeish = kind == "string" and importer._time_kind(value) is not None
        self.column(path).take(value, kind, keyable=kind in ("integer", "string") and not timeish)
        if self._into is not None:
            self._into[path] = value

    def candidates(self) -> list[_Column]:
        """The key candidates in path order: every row read holds a different integer or text value there."""
        found = []
        for column in self.columns.values():
            if column.values is None or column.filled != self.rows or not self.rows:
                continue
            if self.fmt == "csv":
                if "integer" in column.parses or not column.parses & {"number", "boolean", "date"}:
                    found.append(column)
            elif column.kinds in ({"integer"}, {"string"}):
                found.append(column)
        return found


def _key_type(table: _Table, column: _Column) -> str:
    if table.fmt == "csv":
        return "integer" if "integer" in column.parses else "string"
    return "integer" if column.kinds == {"integer"} else "string"


def _typed(table: _Table, column: _Column, value: Any) -> Any:
    """A key value as the collection stores it: an integer column's text is its number."""
    return int(value) if table.fmt == "csv" and _key_type(table, column) == "integer" else value


def _field_type(table: _Table, column: _Column) -> str | dict | None:
    """The drafted type of one column, or None when its values have mixed types."""
    if table.fmt == "csv":
        found = next((kind for kind in _CSV_TYPES if kind in column.parses), "string")
        return "number" if found == "integer" else found
    if len(column.kinds) != 1 and column.kinds != {"integer", "number"}:
        return None
    kind = next(iter(column.kinds)) if len(column.kinds) == 1 else "number"
    if kind.startswith("array<"):
        inner = kind[len("array<"):-1]
        return None if inner == "mixed" else {"type": "array", "items": {"type": _JSON_FIELD[inner]}}
    return _JSON_FIELD[kind]


def _source(table: _Table, column: _Column, field_type: Any) -> Any:
    """The mapping entry that reads one column into a field of `field_type`: CSV text converts, JSON is typed."""
    if table.fmt == "csv" and field_type != "string":
        return {"from": column.path, "type": field_type}
    return column.path


# --- reading a source ----------------------------------------------------------------------------------------------


def derived_format(source: importer.Source, sniff: bytes) -> str | None:
    """The importer format of a saved file, from its extension; a fenced page's original by its first byte."""
    found = _FORMATS.get(Path(source.ref).suffix.lower())
    if found is not None:
        return found
    if isinstance(source.guard, importer._FencedGuard):
        first = sniff.lstrip()[:1]
        return "json-document" if first in (b"{", b"[") else "csv" if first else None
    return None


def _head(root: Path, source: importer.Source, size: int) -> bytes:
    with importer._open_source(root, source) as stream:
        return stream.read(min(size, 64))


def _whole(root: Path, source: importer.Source) -> bytes:
    with importer._open_source(root, source) as stream:
        return stream.read(TABLE_WALK_BYTES + 1)


def _rows_read(root: Path, source, size: int, fmt: str, rows: _Rows | None, deadline: float,
               sample: importer._Sample, on_search, *,
               lookup_seconds: float = 0.0) -> tuple[_Table, bool, int, Row | None]:
    """Read the table until it ends or the deadline passes; the first rows also feed today's sample.

    `on_search(table, until)` runs once, after `SEARCH_ROWS` rows or at the end, so a long file cannot use the time it
    needs. Until it has run, the read and then the search have until `until`: the deadline, or `lookup_seconds` from the
    start of the read when that is later. Returns the table, whether every row was read, how many rows the reader
    rejected, and the row that stopped the read because it does not parse.
    """
    until = max(deadline, time.monotonic() + lookup_seconds)
    table = _Table(fmt)
    complete, searched, rejected, stopped = False, False, 0, None
    with importer._row_reader(root, source, (), size, fmt, rows) as reader:
        while True:
            parsed: Row | None = reader.next()
            if parsed is None:
                complete = True
                break
            if sample.rows < PREVIEW_ROWS:
                sample.add(parsed, None)
            if parsed.error is not None:
                rejected += 1
                if parsed.fatal:
                    stopped = parsed
                    break
            else:
                table.add(parsed.value.row if type(parsed.value) is _Context else parsed.value)
            if not searched and table.rows >= SEARCH_ROWS:
                on_search(table, until)
                searched = True
            if time.monotonic() >= (deadline if searched else until):
                break
    if not searched:
        on_search(table, until)
    return table, complete, rejected, stopped


def _read_from(table: _Table, complete: bool, stopped: Row | None) -> str:
    """The rows a draft was made from, with what stopped the read before the end."""
    if complete:
        return "every row"
    if stopped is not None:
        return f"the first {table.rows} rows: the next row does not parse ({stopped.error[0]})"
    return f"the first {table.rows} rows, within the time limit"


# --- matching collections ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Stored:
    collection_id: str
    title: str
    manifest: collections.CollectionManifest
    front: Mapping[str, Any]


@dataclass(frozen=True)
class _Keyed:
    """A Records collection whose natural key is one field: what its rows' stored natural keys are made from."""

    collection_id: str
    key: str
    key_type: str
    schema_version: int


@dataclass(frozen=True)
class _Inventory:
    keyed: tuple[_Keyed, ...]
    titles: frozenset[str]
    paths: frozenset[str]


def _inventory(writer) -> _Inventory:
    """Every collection's title, manifest path and single-field key, from its manifest's frontmatter, in one read.

    Only the frontmatter is parsed: a whole manifest per collection would spend the preview's budget in a large store.
    """
    rows = writer.connection.execute(
        "SELECT c.collection_id,c.manifest_path,m.manifest_text FROM collections c JOIN collection_manifests m "
        "ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version").fetchall()
    keyed, titles, paths = [], set(), set()
    for cid, path, text in rows:
        paths.add(path)
        try:
            front = vault.parse_frontmatter(text, strict=True)[0]
        except (vault.FrontmatterError, ValueError):
            continue
        if isinstance(front.get("title"), str):
            titles.add(front["title"])
        schema = front.get("item_schema") if isinstance(front.get("item_schema"), Mapping) else {}
        key = schema.get("natural_key")
        fields = schema.get("fields") if isinstance(schema.get("fields"), Mapping) else {}
        if (front.get("semantic_profile") != "records" or front.get("derived") is True
                or not (isinstance(key, list) and len(key) == 1 and isinstance(key[0], str))):
            continue
        spec = fields.get(key[0])
        key_type = spec.get("type") if isinstance(spec, Mapping) else None
        version = front.get("schema_version")
        if isinstance(key_type, str) and type(version) is int:
            keyed.append(_Keyed(cid, key[0], key_type, version))
    return _Inventory(tuple(keyed), frozenset(titles), frozenset(paths))


def _serialized(keyed: _Keyed, values: list) -> list[str]:
    """The stored natural keys that `values` would have in a collection keyed like `keyed`."""
    found = []
    for value in values:
        try:
            found.append(collections.natural_key_serialization(
                keyed.schema_version, [keyed.key], {keyed.key: value}, field_types={keyed.key: keyed.key_type}))
        except ValueError:
            continue
    return found


def _counts(writer, collection_ids: list[str], keys: list[str]) -> dict[str, int]:
    """How many of `keys` each collection holds as a current row, through its natural-key index, in one query."""
    if not keys or not collection_ids:
        return {}
    marks = ",".join("?" * len(collection_ids)), ",".join("?" * len(keys))
    return dict(writer.connection.execute(
        f"SELECT collection_id,COUNT(*) FROM items WHERE collection_id IN ({marks[0]}) AND natural_key IN ({marks[1]}) "
        "GROUP BY collection_id", (*collection_ids, *keys)).fetchall())


def _same(table: _Table, value: Any, stored: Any, field_type: Any) -> bool:
    """Whether a file's value equals a stored one: CSV text is read as the field's type, and a boolean is not a number."""
    # nosemgrep: ep-word-membership -- Item field types that the manifest schema fixes, which CSV text converts to.
    if table.fmt == "csv" and field_type in ("integer", "number", "boolean"):
        value = importer._coerce(value, "number" if field_type == "integer" else field_type)
    return isinstance(value, bool) == isinstance(stored, bool) and value == stored


def _matched(writer, keyed: _Keyed, table: _Table, column: _Column) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """`(file row, stored values)` of each of the first rows whose id the collection holds, read through its index."""
    by_key: dict[str, dict[str, Any]] = {}
    for row in table.head:
        if row.get(column.path) is not None:
            for serialized in _serialized(keyed, [_typed(table, column, row[column.path])]):
                by_key.setdefault(serialized, row)
    if not by_key:
        return []
    marks = ",".join("?" * len(by_key))
    found = dict(writer.connection.execute(
        f"SELECT item_key,natural_key FROM items WHERE collection_id=? AND natural_key IN ({marks})",
        (keyed.collection_id, *by_key)).fetchall())
    return [(by_key[found[item]], values)
            for item, values in typed_storage.keyed_values(writer.connection, keyed.collection_id, found)]


def _agreement(stored: _Stored, table: _Table, column: _Column, matched) -> dict[str, Any]:
    """How many matched rows hold the stored row's value in a field that identifies a row, beside the key.

    Ids that number rows from 1 match any other list numbered so; the values of a field that both name alike tell such a
    list apart from a file about the same rows. Only a field whose values are all different in the file identifies a
    row: a flag or a category agrees by chance. A row counts as compared when both sides fill one such field.
    """
    [key_name] = stored.manifest.schema.natural_key
    fields = stored.manifest.schema.fields
    shared = {name: path for path, name in _names(list(table.columns), set()).items()
              if name in fields and name != key_name and path != column.path and table.columns[path].values is not None}
    compared, agreeing, agreeing_on = 0, 0, set()
    for row, values in matched:
        pairs = [(name, row[path], values[name]) for name, path in shared.items()
                 if row.get(path) is not None and values.get(name) is not None]
        same = {name for name, value, held in pairs if _same(table, value, held, fields[name].type)}
        compared += bool(pairs)
        agreeing += bool(same)
        agreeing_on |= same
    return {"compared_on": sorted(shared), "agreeing_on": sorted(agreeing_on), "compared": compared,
            "agreeing": agreeing}


def _key_fits(declared: str, key_type: str) -> bool:
    # `new_collection` types every JSON number as number, and both types store a whole number alike.
    return declared == key_type or (key_type == "integer" and declared == "number")


def _mapped_paths(spec: Mapping[str, Any]) -> dict[str, str]:
    """A saved mapping's fields as `{target: source path}`, leaving out constants and the row's own forms."""
    paths = {}
    for target, entry in (spec.get("fields") or {}).items():
        path = entry.get("from") if isinstance(entry, Mapping) else entry
        if isinstance(path, str) and not path.startswith("$"):
            paths[target] = path
    return paths


# --- the draft -----------------------------------------------------------------------------------------------------


def _name(text: str) -> str:
    """A field or import name from one path segment: lower-case letters and digits joined by `_`."""
    out, gap = [], False
    for char in unicode_forms.normalize("NFKC", text):
        if char.isalnum():
            if gap and out:
                out.append("_")
            out.append(char.lower())
            gap = False
        else:
            gap = True
    name = "".join(out)[:64]
    return name if name and not name[0].isdigit() else f"field_{name}"


def _names(paths: list[str], taken: set[str]) -> dict[str, str]:
    """One field name per path from its last segment; paths that would share one take their parents' names in front."""
    depth = dict.fromkeys(paths, 1)
    while True:
        names = {path: _name("_".join(path.split(".")[-depth[path]:])) for path in paths}
        groups: dict[str, list[str]] = {}
        for path, name in names.items():
            groups.setdefault(name, []).append(path)
        clashes = [path for name, group in groups.items() if len(group) > 1 or name in taken for path in group]
        grown = [path for path in clashes if depth[path] < len(path.split("."))]
        if not grown:
            break
        for path in grown:
            depth[path] += 1
    used = set(taken)
    final = {}
    for path, name in names.items():
        unique, number = name, 2
        while unique in used:
            unique, number = f"{name}_{number}", number + 1
        used.add(unique)
        final[path] = unique
    return final


@dataclass
class _Fields:
    """The drafted fields: `{name: type}`, the mapping entry of each, and what was left out and why."""

    types: dict[str, Any] = field(default_factory=dict)
    mapping: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    mixed: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)
    declared: list[str] = field(default_factory=list)
    beyond: list[str] = field(default_factory=list)
    #: Columns that another collection of the same rows keeps.
    elsewhere: list[str] = field(default_factory=list)


def _draft_fields(table: _Table, named: Mapping[str, Any], key: _Column | None, key_name: str | None, *,
                  declared: Mapping[str, Any] = {}, time_raw: Any = None, after: str | None = None,
                  elsewhere: Collection[str] = ()) -> _Fields:
    """The table's fields, keeping every field the mapping names, then the key, then each other path in row order.

    The draft takes what the collection can hold beside the fields that it declares and the targets of `time_raw`.
    With `after`, the other paths start behind that one: the draft of a further collection for the rest of the columns.
    A path of `elsewhere` is taken only when the mapping names it.
    """
    out = _Fields()
    named_paths = {}
    for target, spec in named.items():
        path = spec.get("from") if isinstance(spec, Mapping) else spec
        if isinstance(path, str):
            named_paths[path] = target
        column = table.columns.get(path) if isinstance(path, str) else None
        explicit = spec.get("type") if isinstance(spec, Mapping) else None
        found = explicit or (declared[target].type if target in declared else None) or (
            _field_type(table, column) if column is not None and column.kinds else "string")
        # A CSV column named without a type reads as text, so it gets the conversion its field needs.
        typed = isinstance(spec, str) and column is not None and isinstance(found, str)
        out.types[target], out.mapping[target] = found, _source(table, column, found) if typed else spec
        if isinstance(path, str):
            out.paths[target] = path
    if key is not None and key.path not in named_paths:
        key_type = declared[key_name].type if key_name in declared else _key_type(table, key)
        out.types[key_name] = key_type
        out.mapping[key_name] = (
            {"from": key.path, "type": key_type} if table.fmt == "csv" and key_type != "string" else key.path)
        out.paths[key_name] = key.path
        named_paths[key.path] = key_name
    order = list(table.columns)
    if after is not None:
        if after not in table.columns:
            _invalid("import_request.after", "after names no column that the draft reads from the file")
        order = order[order.index(after) + 1:]
    rest = [path for path in order if path not in named_paths]
    names = _names(rest, set(out.types) | ({name for name in declared} if declared else set()))
    plain = _names(rest, set(out.types))
    times = {time_raw.get(target) for target in import_time.TIME_TARGETS} if isinstance(time_raw, Mapping) else set()
    held = {name for name in times if isinstance(name, str)} | set(declared)
    for path in rest:
        column = table.columns[path]
        if not column.kinds:
            out.empty.append(path)
            continue
        if path in elsewhere:
            out.elsewhere.append(path)
            continue
        field_type = _field_type(table, column)
        if field_type is None:
            out.mixed.append(path)
            continue
        if declared and plain[path] in declared:
            out.declared.append(path)  # two files often use one name for different things
            continue
        if (len(out.types) >= importer.MAX_MAPPED_FIELDS
                or len(held | set(out.types)) >= importer.MAX_MAPPED_FIELDS):
            out.beyond.append(path)
            continue
        name = names[path]
        out.types[name], out.mapping[name], out.paths[name] = field_type, _source(table, column, field_type), path
    return out


def _left_out(table: _Table, fields: _Fields, kept: Mapping[str, str], request, fmt: str, source_ref: str,
              rows: _Rows | None, key: _Column, key_source: tuple[str, Any] | None, title: str | None,
              sampled: Collection[str], **lists: list[str]) -> dict[str, Any]:
    """A draft's `left_out`: each kind of column that it does not take, why, and how to keep or read the rest.

    The collection that `keep_the_rest` drafts has the same key, so a row's parts keep one identity.
    """
    lists = {**lists, "mixed_types": fields.mixed, "always_empty": fields.empty, BEYOND: fields.beyond,
             "nested_tables": sorted(table.nested), **({"kept_elsewhere": fields.elsewhere} if fields.elsewhere else {})}
    left: dict[str, Any] = {}
    for name, paths in lists.items():
        left[name] = paths[:COLUMNS_LISTED]
        if len(paths) > COLUMNS_LISTED:
            left[f"{name}_count"] = len(paths)
    mapping: dict[str, Any] = {"rows": rows.text} if rows is not None else {}
    base = {"mode": "preview", "source_ref": source_ref, "format": fmt}
    if any(len(paths) > COLUMNS_LISTED for paths in lists.values()):
        # Only the sampled rows' paths can be paged, so the page starts behind the last listed column when they hold it.
        last = left[BEYOND][-1] if len(fields.beyond) > COLUMNS_LISTED else None
        left["lists_say"] = (f"Each list names its first {COLUMNS_LISTED} columns, with the count of all. Send "
                             f"more_columns to read the paths of the file's first {PREVIEW_ROWS} rows from "
                             f"{'there' if last in sampled else 'the start'} on.")
        left["more_columns"] = _route({"action": "import", "import_request": {
            **base, **({"mapping": mapping} if mapping else {}), **({"after": last} if last in sampled else {})}})
    left.update(table.unnamed())
    if fields.elsewhere:
        titles = sorted({kept[path] for path in fields.elsewhere})
        left["kept_elsewhere_says"] = (f"{', '.join(titles)} {'keeps' if len(titles) == 1 else 'keep'} these columns of the "
                                       "same rows already. To add one here too, name it in mapping.fields.")
    if not fields.beyond:
        return left
    order, count = list(table.columns), len(fields.beyond)
    start = order.index(fields.beyond[0])
    says = (f"A collection holds {importer.MAX_MAPPED_FIELDS} fields, so {count} "
            f"{'column is' if count == 1 else 'columns are'} not in this draft.")
    if count > (OFFERED_COLLECTIONS - 1) * (importer.MAX_MAPPED_FIELDS - 1):
        left["beyond_says"] = (f"{says} They would fill more than {OFFERED_COLLECTIONS} collections, so no further one is "
                               "offered: a file with so many columns mostly has an id, a date or a name of each thing as "
                               "a column name. Make a copy with one row per thing and that name as a value, and import "
                               "the copy instead of sending these calls. If they are real columns, preview again with "
                               f"draft set to create and after set to {order[max(start, 1) - 1]!r} to draft the next "
                               "collection.")
        return left
    left["beyond_says"] = (f"{says} To keep {'it' if count == 1 else 'them'}, send keep_the_rest after these calls: it "
                           f"drafts a further collection with the same key {key.path}.")
    mapping = {**mapping, **({"fields": dict([key_source])} if key_source is not None else {})}
    left["keep_the_rest"] = _route({"action": "import", "import_request": {
        **base, "natural_key": key.path, "draft": "create", **({"mapping": mapping} if mapping else {}),
        **({"title": title} if title else {}), **({"after": order[start - 1]} if start else {})}})
    return left


def _then_the_rest(left: Mapping[str, Any]) -> str:
    """The clause of a draft's `next` for the columns that one collection does not hold; empty when it takes them all."""
    if "keep_the_rest" in left:
        return " This draft does not hold every column of the file: then send left_out.keep_the_rest, which keeps the others."
    if "beyond_says" in left:
        return " Before you send them, read left_out.beyond_says: the file has so many columns that it may need another shape."
    return ""


def _at_the_daily_limit(fields: _Fields, further: bool) -> str:
    """The clause of a wide file's draft for a create that the day's limit on automatic collections refuses."""
    missing = 1 + -(-len(fields.beyond) // (importer.MAX_MAPPED_FIELDS - 1))
    if missing == 1 and not further or missing > OFFERED_COLLECTIONS:  # the draft advises against so many
        return ""
    return (f" If the daily limit on automatic collections refuses the create, the file is not whole yet: "
            f"{missing} {'collection is' if missing == 1 else 'collections are'} still missing, this one included. Tell the "
            "user so. Send the create without automatic after their yes, or this preview again the next day.")


def _with_time(fields: _Fields, time_raw: Any) -> None:
    """Declare each field that a `time` mapping names, typed as the target it receives."""
    if not isinstance(time_raw, Mapping):
        return
    for target in import_time.TIME_TARGETS:
        name = time_raw.get(target)
        if isinstance(name, str) and name not in fields.types:
            fields.types[name] = import_time.TIME_TARGET_TYPES[target]


def _key_choice(table: _Table, natural_key: Any) -> tuple[_Column | None, list[_Column], str | None]:
    """The key column, the other candidates, and the reason when there is none."""
    candidates = table.candidates()
    if natural_key is not None:
        chosen = next((column for column in candidates if natural_key in (column.path, _name(column.path.split(".")[-1]))),
                      None)
        if chosen is None:
            return None, candidates, f"{natural_key!r} is not a key candidate: some row lacks it or repeats its value"
        return chosen, [column for column in candidates if column is not chosen], None
    if not candidates:
        return None, [], "no field can be the key: every field repeats a value or is empty in some row"
    # Column order, because in a short table a later field is often unique by accident. A text with spaces, such as a
    # title or a name, is passed over while another candidate exists; an id with spaces looks the same, so the draft's
    # `next` asks the agent to check the key in the file whenever there is another candidate.
    chosen = ([column for column in candidates if not column.spaced] or candidates)[0]
    return chosen, [column for column in candidates if column is not chosen], None


def _original_name(root: Path, source: importer.Source) -> str | None:
    """The name the saved file had when it was handed over, from the page that describes it, or None.

    A save keeps a Source's file under a dated slug and records the name it came with as `original_filename` on the page
    beside the file. Adoption files a data file as a page that fences it and records the path it came from as
    `imported_from`, whose last part is the name.
    """
    try:
        if isinstance(source.guard, importer._FencedGuard):
            # This source reads as the original that the page fences, so the page's own front matter is read here.
            header = vault.read_guarded_bytes(root, root / source.ref)[0]
        elif source.ref.endswith(".md"):
            with importer._open_source(root, source) as stream:
                header = vault.read_frontmatter_header(stream, 64 * 1024)
        else:
            header = vault.read_guarded_bytes(root, root / f"{source.ref}.md")[0]
        front = vault.parse_frontmatter(header.decode("utf-8"), strict=True)[0]
    except (OSError, UnicodeDecodeError, ValueError, vault.FrontmatterError):
        return None  # no page, or one that does not read: the draft is titled from the stored name instead
    name = front.get("original_filename")
    if not (isinstance(name, str) and name.strip()):
        imported = front.get("imported_from")
        name = PurePosixPath(imported).name if isinstance(imported, str) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _title(source_ref: str, rows: _Rows | None, tables: tuple, requested: Any, original: str | None = None) -> str:
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    stem = Path(original or source_ref).stem
    if rows is None or len(tables) < 2:
        return stem
    names = [part.rstrip("[]") for part in rows.text.split(".") if part.rstrip("[]")]
    others = [[part.rstrip("[]") for part in table.rows_path.split(".") if part.rstrip("[]")]
              for table in tables if table.rows_path != rows.text]
    for count in range(1, len(names) + 1):
        tail = names[-count:]
        if all(other[-count:] != tail for other in others):
            return f"{stem} {' '.join(tail)}"
    return f"{stem} {' '.join(names)}"


def _unused_title(inventory: _Inventory, title: str) -> tuple[str, bool]:
    """`title`, or `title` with a number when a collection has that title or would have its folder."""
    candidate, number = title, 2
    while (candidate in inventory.titles
           or automatic_collection.manifest_path(vault.sanitize_title_filename(candidate)) in inventory.paths):
        candidate, number = f"{title} {number}", number + 1
    return candidate, candidate != title


def _route(arguments: Mapping[str, Any]) -> dict[str, Any]:
    from .. import capabilities

    return capabilities.active_call_route("record_memory", dict(arguments))


def _capture(action: str) -> dict[str, str]:
    """The effective `proactive_capture`, and a draft's `next`: the save reply's rule for it, then `action`."""
    from .. import envelope
    from ..table_calls import keep_rule

    return {"proactive_capture": envelope.active()["proactive_capture"], "next": f"{keep_rule()} {action}"}


def _saved_name(source_ref: str, taken: Mapping[str, Any]) -> str:
    base = _name(Path(source_ref).stem)
    name, number = base, 2
    while name in taken:
        name, number = f"{base}_{number}", number + 1
    return name


# --- the replies ---------------------------------------------------------------------------------------------------


def preview(root: Path, writer, request, raw: Mapping[str, Any]) -> dict[str, Any]:
    """A preview without a collection: the file's tables, one table's rows and collections, and the create draft.

    `raw` is the import request as sent, which a preview whose search did not finish gives back to send again.
    """
    from ..governance import raw_protection

    deadline = time.monotonic() + PREVIEW_HOLD_SECONDS
    mapping = request.mapping if isinstance(request.mapping, Mapping) else {}
    if request.mapping is not None and not isinstance(request.mapping, Mapping):
        _invalid("import_request.mapping", "a preview without a collection takes a mapping object, not a saved name",
                 expected="object")
    with writer.read_snapshot():
        # Owner-only, as a preview with a collection is: a caller who may not preview learns nothing new.
        if not raw_protection.has_unrestricted_access(root, writer._operation.who):
            importer._source_not_found()
        source, sha256, size = importer.resolve_source(root, writer._operation, request.source_ref)
    fmt = request.format or derived_format(source, _head(root, source, size))
    if fmt is None:
        _invalid("import_request.format", "the file's format cannot be told from its name", allowed=list(_FORMATS.values()))
    if fmt == "markdown-table":
        _invalid("import_request.format", "a preview without a collection drafts from json, ndjson and csv files",
                 allowed=sorted(set(_FORMATS.values())))
    reply: dict[str, Any] = {"mode": "preview", "format": fmt, "source": {"ref": source.ref, "bytes": size}}
    rows_raw = mapping.get("rows")
    tables: tuple = ()
    if fmt == "json-document" and rows_raw is None:
        if size > TABLE_WALK_BYTES:
            reply["tables"] = None
            reply["outcome"] = ("The file is too large to list its tables here. Name the table's row path in "
                                "mapping.rows and preview again.")
            return reply
        from ..source_inspection import json_tables
        from ..table_calls import listing

        try:
            tables = json_tables(json.load(io.BytesIO(_whole(root, source))))
        except (ValueError, RecursionError):
            _invalid("import_request.source_ref", "the file is not a JSON document")
        reply["tables"] = listing(tables, source_ref=source.ref)
        if not tables:
            reply["outcome"] = "The file holds no table: no array of two or more objects."
            return reply
        if len(tables) > 1:
            reply["outcome"] = (f"The file holds {len(tables)} tables. Send the preview of the one to keep; "
                                "each drafts its own collection.")
            return reply
        rows_raw = tables[0].rows_path
    elif fmt == "json-document":
        from ..source_inspection import json_tables

        if size <= TABLE_WALK_BYTES:
            try:
                tables = json_tables(json.load(io.BytesIO(_whole(root, source))))
            except (ValueError, RecursionError):
                tables = ()
    rows = importer._row_path(rows_raw) if fmt == "json-document" else None
    if rows is not None:
        reply["rows_path"] = rows.text
    sample = importer._Sample(None, None)
    found: dict[str, Any] = {}
    statuses = lifecycle_statuses.Basis(root)

    def search(table: _Table, until: float) -> None:
        found.update(_search(writer, table, source.ref, fmt, rows, until, statuses))

    table, complete, rejected, stopped = _rows_read(root, source, size, fmt, rows, deadline, sample, search,
                                                    lookup_seconds=LOOKUP_SECONDS)
    reply["rows"] = {"read": table.rows, "rejected": rejected, "complete": complete,
                     "total": table.rows if complete else None, "from": _read_from(table, complete, stopped)}
    asked = request.draft == "create"
    shown = sample.page(request.after, drafting=asked)
    reply.update({
        "fields": shown["fields"],
        "nested": shown["nested"],
        "truncated": shown["truncated"],
        **({"paths_left": shown["paths_left"]} if "paths_left" in shown else {}),
        "time": {"fields": shown["time_fields"]},
        "errors": sample.errors,
        "collections": found.get("collections", {"listed": [], "more": 0, "partial": False}),
    })
    if request.after is not None and not asked:
        return reply  # the preview that this one goes on from gave the draft
    if found.get("lead") is not None and not asked:
        # The collection holds these rows, and a create would split them in two; an agent with a reason asks for it.
        reply["draft"] = _found(found["lead"], reply["collections"], raw)
        return reply
    if reply["collections"]["partial"] and not asked:
        # A collection that the search did not reach may hold these rows, and a create would split them in two.
        reply["draft"] = {
            "none": "the search for collections that already hold these ids did not finish, so no collection is "
                    "drafted: send the same preview again. If it does not finish again and these rows need a "
                    "collection of their own, send own_collection: it drafts the create.",
            "retry": _route({"action": "import", "import_request": dict(raw)}),
            "own_collection": _own_collection(raw),
        }
        return reply
    reply["draft"] = _create_draft(root, writer, request, table, reply["rows"]["from"], rows, tables, fmt, source.ref,
                                   sha256, mapping, sample.paths, found.get("inventory"),
                                   None if request.title else _original_name(root, source))
    return reply


def _own_collection(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The preview that drafts a create of every column, wherever the listing of this reply started."""
    return _route({"action": "import", "import_request": {
        **{name: value for name, value in raw.items() if name != "after"}, "draft": "create"}})


@dataclass(frozen=True)
class _Lead:
    """The listed collection that holds a table's rows, with the calls that reach all the parts of its file."""

    entry: Mapping[str, Any]
    #: The titles of the lead and its siblings.
    parts: tuple[str, ...]
    #: `{title, saved_import, preview}` of each refresh that the file needs: the lead's own, then its siblings'.
    refreshes: tuple[Mapping[str, Any], ...]
    #: The file's paths that neither the lead nor a sibling maps.
    new: int
    #: The other paths that no part maps: their values have mixed types, so no field can take them.
    mixed: tuple[str, ...]
    #: `(title, extension preview)` of the part that takes those paths, or None when no part has room.
    offer: tuple[str, Mapping[str, Any]] | None
    #: The preview that drafts one more collection for them, where no part has room.
    further: Mapping[str, Any] | None
    #: The titles of each other list that holds such rows: one collection, or all the parts of a wide file.
    separate: tuple[tuple[str, ...], ...]
    #: Collections that hold some of the ids and that the search did not compare.
    uncompared: int


def _found(lead: _Lead, collections_: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """The reply's draft where a listed collection holds the table's rows: its calls lead, and no create is drafted.

    A wide file fills several collections under one key, and a newer export of it must refresh each of them.
    """
    title, refreshes = lead.entry["title"], lead.refreshes
    it, paths = ("it", "1 path") if lead.new == 1 else ("them", f"{lead.new} paths")
    unsure = collections_["partial"] or lead.uncompared > 0
    offered = not unsure and (bool(lead.new) or not refreshes)
    steps = []
    if refreshes:
        named = ", then of ".join(f"{one['title']}, through its saved import {one['saved_import']}" for one in refreshes)
        steps.append(f"When this file is a newer export of the same kind, send the refresh preview of {named}."
                     if lead.new else f"Send the refresh preview of {named}.")
        if len(refreshes) > 1:
            steps.append("Each keeps its own columns of the same rows: refresh holds the first call, and "
                         "further_refreshes the others in this order.")
    for *others, last in lead.separate:
        held, whose = ((f"{', '.join(others)} and {last} hold such rows too, as one list of its own in "
                        f"{len(others) + 1} parts", "each of its parts") if others else
                       (f"{last} holds such rows too, as a list of its own", "it"))
        steps.append(f"{held}. If the file belongs to that list and not to {title}, send the calls that "
                     f"collections.listed gives for {whose} instead.")
    if lead.mixed:
        named = ", ".join(lead.mixed[:5]) + (f" and {len(lead.mixed) - 5} more" if len(lead.mixed) > 5 else "")
        steps.append(f"No field can take {named}, because the values have mixed types, so these columns are kept in "
                     "the saved file alone. Tell the user so.")
    if offered and lead.further is not None:
        full = "the collection of these rows is" if len(lead.parts) == 1 else "the collections of these rows are"
        steps.append(f"No saved import maps {paths} of this file, and {full} full: to keep {it} too, send "
                     f"further_collection{' after the refresh' if refreshes else ''}, which drafts one more collection "
                     "with the same key.")
    elif offered and refreshes:
        steps.append(f"No saved import maps {paths} of this file: to keep {it} too, send the extension preview of "
                     f"{lead.offer[0]}.")
    elif offered:
        steps.append(f"Send the extension preview of {lead.offer[0]}, which drafts the revise that adds this file's "
                     "fields to it.")
    elif unsure and (lead.new or not refreshes):
        left = ("The search for collections of these rows did not finish" if collections_["partial"] else
                f"{lead.uncompared} more {'collection holds' if lead.uncompared == 1 else 'collections hold'} some of "
                f"these ids and {'was' if lead.uncompared == 1 else 'were'} not compared")
        again = "send the same preview again. If that does not finish either, " if collections_["partial"] else ""
        steps.append(f"No saved import of {title} maps {paths} of this file. {left}, so another collection may keep "
                     f"{it} already, and no extension is offered: {again}check the other collections, and if none keeps "
                     f"{it}, use the extension of {title} in collections.listed.")
    elif collections_["partial"]:
        steps.append("The search for other collections of these rows did not finish: send the same preview again to look "
                     "for them, and go on if it does not finish then either.")
    steps.append("If these rows need a collection of their own, send own_collection instead: it drafts the create.")
    return {
        "none": f"{lead.entry['text']}, so no new collection is drafted",
        "next": " ".join(steps),
        **({"refresh": refreshes[0]["preview"]} if refreshes else {}),
        **({"further_refreshes": list(refreshes[1:])} if len(refreshes) > 1 else {}),
        **({"further_collection": lead.further} if offered and lead.further is not None else {}),
        **({"extension": lead.offer[1]} if offered and lead.offer is not None else {}),
        "own_collection": _own_collection(raw),
    }


def _search(writer, table: _Table, source_ref: str, fmt: str, rows: _Rows | None, deadline: float,
            statuses: lifecycle_statuses.Basis) -> dict[str, Any]:
    """The collections whose stored keys match the first values of the table's key candidates.

    Collections whose keys serialize alike share one indexed query per candidate, so the cost grows with the
    kinds of key in the store, not with the number of collections.
    """
    candidates = table.candidates()[:SEARCH_CANDIDATES]
    if not candidates:
        return {"collections": {"listed": [], "more": 0, "partial": False}}
    partial = False
    best: dict[str, tuple[_Column, int, int]] = {}
    with writer.read_snapshot():
        inventory = _inventory(writer)
        groups: dict[tuple[int, str, str], list[_Keyed]] = {}
        for keyed in inventory.keyed:
            groups.setdefault((keyed.schema_version, keyed.key, keyed.key_type), []).append(keyed)
        for (_version, _key, key_type), members in groups.items():
            for column in candidates:
                if time.monotonic() >= deadline:
                    partial = True
                    break
                if not _key_fits(key_type, _key_type(table, column)):
                    continue
                values = [_typed(table, column, value) for value in column.values[:SEARCH_ROWS]]
                found = _counts(writer, [keyed.collection_id for keyed in members], _serialized(members[0], values))
                for cid, count in found.items():
                    if count and (cid not in best or count > best[cid][1]):
                        best[cid] = (column, count, len(values))
        listed: list[dict[str, Any]] = []
        keyed_by_id = {keyed.collection_id: keyed for keyed in inventory.keyed}
        ranked = sorted(best.items(), key=lambda item: -item[1][1])
        stopped = False
        for cid, match in ranked[:COMPARED_COLLECTIONS]:
            if listed and time.monotonic() >= deadline:
                stopped = True
                break
            stored = _stored(writer, cid)
            matched = _matched(writer, keyed_by_id[cid], table, match[0])
            listed.append(_listed(stored, table, match, source_ref, fmt, rows, matched, statuses))
        listed.sort(key=lambda entry: (-entry["agreement"]["agreeing"], -entry["matching"]))
        # A collection leads only when its matched rows agree on a field that identifies a row, since the ids alone may
        # be chance, and it offers a call to send.
        first = next((entry for entry in listed
                      if entry["agreement"]["agreeing"] and (entry["refresh"] or "extension" in entry)), None)
        parts: list[_Stored] = []
        if first is not None:
            jobs = _ImportJobs(writer, keyed_by_id, statuses)
            parts = [jobs.stored(cid) for cid in (first["collection_id"], *jobs.siblings(first["collection_id"]))]
        ids = {part.collection_id for part in parts}
        # Another list of such rows can be a wide file of its own, so its parts are listed with it.
        separate: list[list[dict[str, Any]]] = []
        named = set(ids)
        for entry in listed[:LISTED_COLLECTIONS] if first is not None else ():
            if (entry["collection_id"] in named or not entry["agreement"]["agreeing"]
                    or not (entry["refresh"] or "extension" in entry)):
                continue
            group = [entry]
            for cid in jobs.siblings(entry["collection_id"]):
                if cid in named:
                    continue
                part = next((one for one in listed if one["collection_id"] == cid), None)
                if part is None:
                    match = best.get(cid, (table.columns[entry["key_path"]], 0, entry["looked_up"]))
                    part = _listed(jobs.stored(cid), table, match, source_ref, fmt, rows,
                                   _matched(writer, keyed_by_id[cid], table, match[0]), statuses)
                group.append(part)
            separate.append(group)
            named.update(one["collection_id"] for one in group)
        listed += [one for group in separate for one in group if one not in listed]
        # The jobs already say what a sibling keeps, so only another collection that was not compared leaves a doubt.
        known = ids | {entry["collection_id"] for entry in listed}
        uncompared = sum(cid not in known for cid, _match in ranked)
        # One that the time left out may hold these rows, so no create is drafted.
        partial = partial or stopped and uncompared > 0
        # A part of the file is listed whatever its place.
        shown = [entry for place, entry in enumerate(listed)
                 if place < LISTED_COLLECTIONS or entry["collection_id"] in named]
        for entry in shown:
            if "extension" in entry and entry["agreement"]["agreeing"]:
                others = parts if entry["collection_id"] in ids else [
                    jobs.stored(cid) for cid in jobs.siblings(entry["collection_id"])]
                _leave_to_siblings(entry, _mapped_by(
                    [one for one in others if one.collection_id != entry["collection_id"]], keyed_by_id, fmt, rows,
                    entry["key_path"]))
        lead = None if first is None else _lead(
            first, parts, tuple(tuple(one["title"] for one in group) for group in separate), keyed_by_id, table,
            source_ref, fmt, rows, uncompared)
    for entry in shown:
        if "extension" in entry:
            new = entry["extension"]["new_paths"]
            entry["extension"].update(new_count=len(new), new_paths=new[:COLUMNS_LISTED])
    places = {entry["collection_id"] for entry in shown}
    return {"collections": {"listed": shown, "more": sum(cid not in places for cid, _match in ranked), "partial": partial},
            "inventory": inventory, "lead": lead}


def _lead(first: dict[str, Any], parts: list[_Stored], separate: tuple[tuple[str, ...], ...],
          keyed: Mapping[str, _Keyed], table: _Table, source_ref: str, fmt: str, rows: _Rows | None, uncompared: int) -> _Lead:
    """The calls that bring a file's rows and columns into `parts`: the collection that leads, then its siblings."""
    key = table.columns[first["key_path"]]
    refreshes: list[dict[str, Any]] = []
    reached: set[str] = set()
    for part in parts:
        for place, call in enumerate(_refreshes(part, table, source_ref, fmt, rows, keyed[part.collection_id].key,
                                                key.path)):
            # A revise saves an import of its own for the columns that it added, so one collection can need several.
            if not refreshes or (call["maps"] - reached and (place == 0 or not call["absent"])):
                reached |= call["maps"]
                refreshes.append({"title": part.title, "saved_import": call["saved_import"], "preview": call["preview"],
                                  **({"absent": call["absent"]} if call["absent"] and part is not parts[0] else {})})
    new = set(first["extension"]["new_paths"]) if "extension" in first else set()
    offer = further = None
    if "extension" in first:
        rooms = [(_room(part), part) for part in parts]
        room, into = next((one for one in rooms if one[0] >= len(new)), max(rooms, key=lambda one: one[0]))
        if room > 0 or not new:
            offer = (into.title, _extension_call(into, table, key, source_ref, fmt, rows, keyed[into.collection_id].key))
        else:
            further = _further_call(parts[0], table, key, new, source_ref, fmt, rows, keyed[parts[0].collection_id].key)
    kept = {path for part in parts for _name, _mapping, mapped in _saved_for(
        part, fmt, rows, keyed[part.collection_id].key, key.path) for path in mapped.values()}
    mixed = tuple(path for path, column in table.columns.items()
                  if column.kinds and path not in kept and _field_type(table, column) is None)
    return _Lead(first, tuple(part.title for part in parts), tuple(refreshes), len(new), mixed, offer, further, separate,
                 uncompared)


def _leave_to_siblings(entry: dict[str, Any], kept: Mapping[str, str]) -> None:
    """Take out of one collection's extension the paths that a sibling maps, and the offer with the last one."""
    new = [path for path in entry["extension"]["new_paths"] if path not in kept]
    if new:
        entry["extension"]["new_paths"] = new
    elif kept:
        del entry["extension"]


def _room(stored: _Stored) -> int:
    return importer.MAX_MAPPED_FIELDS - len(stored.manifest.schema.fields)


def _key_mapping(stored: _Stored, table: _Table, key: _Column, rows: _Rows | None, key_name: str) -> dict[str, Any]:
    """The mapping object of a preview that goes on from `stored`: the rows, and its key under its own field name."""
    return {**({"rows": rows.text} if rows is not None else {}),
            "fields": {key_name: _source(table, key, stored.manifest.schema.fields[key_name].type)}}


def _extension_call(stored: _Stored, table: _Table, key: _Column, source_ref: str, fmt: str, rows: _Rows | None,
                    key_name: str) -> dict[str, Any]:
    return _route({"action": "import", "collection": stored.collection_id, "import_request": {
        "mode": "preview", "source_ref": source_ref, "format": fmt,
        "mapping": _key_mapping(stored, table, key, rows, key_name), "draft": "revise"}})


def _further_call(stored: _Stored, table: _Table, key: _Column, new: Collection[str], source_ref: str, fmt: str,
                  rows: _Rows | None, key_name: str) -> dict[str, Any]:
    """The preview that drafts one more collection for the paths `new`, beside full ones that keep the others.

    It goes on behind the column before the first new one, and leaves out what the refreshed collections keep.
    """
    order = list(table.columns)
    mapping = _key_mapping(stored, table, key, rows, key_name)
    start = min(order.index(path) for path in new)
    if start == 0:
        # No column stands before it, so the draft takes it by name.
        column = table.columns[order[0]]
        field_type = _field_type(table, column)
        if field_type is not None:
            [name] = _names([column.path], {key_name}).values()
            mapping["fields"][name] = _source(table, column, field_type)
    return _route({"action": "import", "import_request": {
        "mode": "preview", "source_ref": source_ref, "format": fmt, "natural_key": key.path, "draft": "create",
        "mapping": mapping, "title": stored.title, "after": order[max(start, 1) - 1]}})


# --- the collections of one file ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Reading:
    """What one import job read: whose job, from which file's bytes, which rows by which key, into which columns."""

    collection_id: str
    file: str
    rows: tuple[str, str | None, str]
    columns: frozenset[str]


#: The file that a job read, by its hash. The store's indexes of import jobs hold the same expression.
_JOB_FILE = schema.IMPORT_JOB_FILE
#: A job that took rows, or that is about to: one that runs may not have written its first batch.
_JOB_TOOK = "(state='running' OR json_extract(progress_json,'$.imported')>0)"
#: The jobs of one collection that the search for its siblings reads: so many of its oldest, and so many of its newest.
#: The parts of a file begin with it and are refreshed together, so a file that two of them read is among these.
JOBS_READ = 1_000
#: The jobs that read those files: a guard against one file that was imported again and again.
FILE_JOBS_READ = 20_000
#: The shared files of two collections that are looked into: the first decides, unless no job of it took a row.
SHARED_FILES_READ = 4
#: How many jobs of one file and one collection are read at once until one is found that took rows.
JOBS_AT_ONCE = 8


class _ImportJobs:
    """Which collections hold parts of one file, from the import jobs: no row is compared, and no number cuts the parts.

    A job's record stays for good. It names its collection by id and the file by its hash, and it holds the mapping as
    it was at the start, so a move, a new title or an edit of the saved import leaves it true. Two collections whose jobs
    never read one same file are separate lists, however alike their rows are.
    """

    def __init__(self, writer, keyed: Mapping[str, _Keyed], statuses: lifecycle_statuses.Basis) -> None:
        self._writer, self._keyed, self._statuses = writer, keyed, statuses
        self._stored: dict[str, _Stored] = {}
        self._siblings: dict[str, list[str]] = {}

    def stored(self, cid: str) -> _Stored:
        if cid not in self._stored:
            self._stored[cid] = _stored(self._writer, cid)
        return self._stored[cid]

    def _live(self, cid: str) -> bool:
        return self._statuses.classify(self.stored(cid).manifest.lifecycle).lifecycle_class == "live"

    def _readings(self, jobs: Collection[list[str]]) -> list[_Reading]:
        """What the first job of each list read that took rows, in the order in which they started.

        Each list holds one collection's jobs of one file, oldest first. An import that was cancelled before its first
        row, or that found none, says nothing of what the collection keeps.
        """
        found: list[tuple[tuple, _Reading]] = []
        left = [list(one) for one in jobs]
        while left := [one for one in left if one]:
            read = self._read_jobs([job for one in left for job in one[:JOBS_AT_ONCE]])
            found += [entry for one in left for job in one[:JOBS_AT_ONCE] if (entry := read.get(job)) is not None]
            left = [one[JOBS_AT_ONCE:] for one in left if not any(job in read for job in one[:JOBS_AT_ONCE])]
        return [reading for _started, reading in sorted(found, key=lambda entry: entry[0])]

    def _read_jobs(self, jobs: list[str]) -> dict[str, tuple[tuple, _Reading]]:
        found = {}
        for job, started, cid, file, fmt, declared in self._writer.connection.execute(
                f"SELECT job_id,created_at,collection_id,{_JOB_FILE},json_extract(binding_json,'$.mapping.format'),"  # noqa: S608
                "json_extract(binding_json,'$.mapping.declared') FROM import_jobs "
                f"WHERE job_id IN (SELECT value FROM json_each(?)) AND {_JOB_TOOK}", (json.dumps(jobs),)):
            mapping = json.loads(declared)
            mapped = _mapped_paths(mapping)
            key = mapped.get(self._keyed[cid].key) if cid in self._keyed else None
            if key is not None:
                found[job] = ((started, job), _Reading(
                    cid, file, (fmt, mapping.get("rows"), key), frozenset(mapped.values()) - {key}))
        return found

    def _files_of(self, cid: str) -> list[str]:
        """The files that a collection's oldest and newest jobs read, in the order in which it read them."""
        jobs: dict[tuple[str, str], str] = {}
        for order in ("created_at,job_id", "created_at DESC,job_id DESC"):
            jobs.update({(at, job): file for at, job, file in self._writer.connection.execute(
                f"SELECT created_at,job_id,{_JOB_FILE} FROM import_jobs WHERE collection_id=? ORDER BY {order} LIMIT ?",  # noqa: S608
                (cid, JOBS_READ))})
        return list(dict.fromkeys(jobs[one] for one in sorted(jobs)))

    def _jobs_of(self, files: list[str]) -> dict[str, dict[str, list[str]]]:
        """`{file: {collection: its jobs}}` of every job that read one of these files, each in the order of the start."""
        found: dict[str, dict[str, list[str]]] = {file: {} for file in files}
        for place, cid, job in self._writer.connection.execute(
                f"SELECT f.key,collection_id,job_id FROM json_each(?) f CROSS JOIN import_jobs ON {_JOB_FILE}=f.value "  # noqa: S608
                "ORDER BY f.key,created_at,job_id LIMIT ?", (json.dumps(files), FILE_JOBS_READ)):
            found[files[place]].setdefault(cid, []).append(job)
        return found

    def _sets(self, readings: Collection[_Reading], file: str, rows: tuple) -> list[list[str]]:
        """The collections that divide one file's columns among them, one list for each time that the file was kept.

        A file can be kept twice, when somebody asks for a collection of their own. A collection that repeats half or
        more of another's columns begins the second set; fewer are columns that an agent named for both. One that goes
        with several sets belongs to the newest of its time, since a draft goes on from that one (`continued`).
        """
        columns: dict[str, frozenset[str]] = {}
        for one in readings:
            if (one.file, one.rows) == (file, rows) and one.collection_id not in columns and self._live(one.collection_id):
                columns[one.collection_id] = one.columns
        sets: list[list[str]] = []
        for cid, own in columns.items():
            fits = [one for one in sets if all(
                2 * len(own & columns[other]) < min(len(own), len(columns[other])) for other in one)]
            if fits:
                fits[-1].append(cid)
            else:
                sets.append([cid])
        return sets

    def siblings(self, cid: str) -> list[str]:
        """The live collections that hold other columns of the file that `cid` holds a part of.

        The first file that two collections both read decides, so parts that were later refreshed from different exports
        stay siblings.
        """
        if cid not in self._siblings:
            self._siblings[cid] = self._siblings_of(cid)
        return self._siblings[cid]

    def _siblings_of(self, cid: str) -> list[str]:
        jobs = self._jobs_of(self._files_of(cid))
        shared: dict[str, list[str]] = {}
        for file, by_collection in jobs.items():
            for other in by_collection:
                if other != cid and len(shared.setdefault(other, [])) < SHARED_FILES_READ:
                    shared[other].append(file)
        files = {file for some in shared.values() for file in some}
        readings = self._readings([some for file in files for some in jobs[file].values()])
        decided = {cid}
        found = []
        for file, rows in dict.fromkeys((one.file, one.rows) for one in readings if one.collection_id == cid):
            for one in self._sets(readings, file, rows):
                found += [other for other in one if cid in one and other not in decided]
                decided.update(one)
        return found

    def continued(self, file: str, rows: tuple) -> list[str]:
        """The collections that a further collection of this file goes on from: the newest set, with its siblings."""
        readings = self._readings(list(self._jobs_of([file])[file].values()))
        newest = next(reversed(self._sets(readings, file, rows)), [])
        return list(dict.fromkeys([*newest, *(other for cid in newest for other in self.siblings(cid))]))


def _mapped_by(stored: Collection[_Stored], keyed: Mapping[str, _Keyed], fmt: str, rows: _Rows | None,
               key_path: str) -> dict[str, str]:
    """`{column path: collection title}` of what the saved imports of `stored` map, apart from the key."""
    kept: dict[str, str] = {}
    for one in stored:
        for _saved, _mapping, mapped in _saved_for(one, fmt, rows, keyed[one.collection_id].key, key_path):
            for path in mapped.values():
                kept.setdefault(path, one.title)
    kept.pop(key_path, None)
    return kept


def _kept_elsewhere(root: Path, writer, fmt: str, rows: _Rows | None, key_path: str, *, beside: str | None = None,
                    file: str | None = None) -> dict[str, str]:
    """What a draft leaves to other collections: to the siblings of `beside`, or to those that `file` was kept in so far."""
    with writer.read_snapshot():
        keyed = {one.collection_id: one for one in _inventory(writer).keyed}
        jobs = _ImportJobs(writer, keyed, lifecycle_statuses.Basis(root))
        cids = (jobs.siblings(beside) if beside is not None else
                jobs.continued(file, (fmt, rows.text if rows is not None else None, key_path)))
        return _mapped_by([jobs.stored(cid) for cid in cids], keyed, fmt, rows, key_path)


def _stored(writer, cid: str) -> _Stored:
    row, manifest, _declared = writer._collection(cid, facade_profile="records")
    text = writer.connection.execute(
        "SELECT manifest_text FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
        (cid, row["manifest_version"])).fetchone()[0]
    return _Stored(cid, manifest.title, manifest, vault.parse_frontmatter(text, strict=True)[0])


def _saved_for(stored: _Stored, fmt: str, rows: _Rows | None, key_name: str, key_path: str):
    """`(name, mapping, {target: path})` of each saved import that reads such rows and takes the key from `key_path`."""
    for name, spec in importer.saved_imports(stored.manifest, stored.front).items():
        mapping = spec.get("mapping") if isinstance(spec.get("mapping"), Mapping) else {}
        mapped = _mapped_paths(mapping)
        same_rows = mapping.get("rows") == (rows.text if rows is not None else None)
        if spec.get("format") == fmt and same_rows and mapped.get(key_name) == key_path:
            yield name, mapping, mapped


def _listed(stored: _Stored, table: _Table, best, source_ref: str, fmt: str, rows: _Rows | None,
            matched, statuses: lifecycle_statuses.Basis) -> dict[str, Any]:
    """One collection's entry with its calls."""
    column, count, looked = best
    paths = set(table.columns)
    [key_name] = stored.manifest.schema.natural_key
    agreement = _agreement(stored, table, column, matched)
    lifecycle = stored.manifest.lifecycle
    text = f"{stored.title} holds {count} of {looked} ids"
    bare = {"collection_id": stored.collection_id, "title": stored.title, "lifecycle": lifecycle, "matching": count,
            "looked_up": looked, "key_path": column.path, "agreement": agreement, "refresh": []}
    # The statuses registry gives a lifecycle its class: only a live collection takes new rows, and one retired or
    # otherwise set aside does not.
    lifecycle_class = statuses.classify(lifecycle).lifecycle_class
    if lifecycle_class != "live":
        return {**bare, "text": (f"{text}, but it is {lifecycle}, so no call is offered" if lifecycle_class is not None
                                 else f"{text}, but the status of its lifecycle {lifecycle} cannot be read, so no call "
                                      "is offered")}
    if agreement["compared"] and not agreement["agreeing"]:
        # No matched row holds a stored value in a shared field: other rows that share the ids, so no call is offered.
        return {**bare, "text": f"{text}, but no matched row agrees on {', '.join(agreement['compared_on'])}: these "
                                "look like other rows with the same ids, so no call is offered"}
    if agreement["agreeing"]:
        text += (f"; {agreement['agreeing']} of {agreement['compared']} matched rows agree on "
                 f"{', '.join(agreement['agreeing_on'])}")
    else:
        text += (", but no field beside the key that identifies a row is in both, so the ids alone do not show that "
                 "these are its rows: its calls are listed and the create is drafted")
    refreshes = []
    covered: set[str] = set()
    for call in _refreshes(stored, table, source_ref, fmt, rows, key_name, column.path):
        mapped = call["mapped"]
        covered.update(mapped.values())
        # A refresh rewrites every field its mapping names, so a row that lacks the path clears the stored value.
        clears = {target: cleared for target, path in mapped.items()
                  if (cleared := sum(row.get(path) is None and values.get(target) is not None
                                     for row, values in matched))}
        refreshes.append({
            "saved_import": call["saved_import"], "absent": call["absent"], "clears": clears, "checked": len(matched),
            "text": (f"A refresh clears {', '.join(f'{target} on {count}' for target, count in clears.items())} of "
                     f"the {len(matched)} matched rows checked." if clears
                     else f"A refresh clears no field on the {len(matched)} matched rows checked."),
            "preview": call["preview"]})
    # A column of mixed types fits no field, so no draft can take it.
    new = sorted(path for path in paths if path not in covered and table.columns[path].kinds
                 and _field_type(table, table.columns[path]) is not None)
    entry: dict[str, Any] = {**bare, "text": text, "refresh": refreshes}
    if new or not refreshes:
        entry["extension"] = {"new_paths": new, "room": _room(stored),
                              "preview": _extension_call(stored, table, column, source_ref, fmt, rows, key_name)}
    return entry


def _refreshes(stored: _Stored, table: _Table, source_ref: str, fmt: str, rows: _Rows | None, key_name: str,
               key_path: str) -> list[dict[str, Any]]:
    """Each saved import that reads such rows, with its preview of this file; the one that misses fewest paths first."""
    found = []
    for name, _mapping, mapped in _saved_for(stored, fmt, rows, key_name, key_path):
        paths = set(mapped.values())
        found.append({
            "saved_import": name, "mapped": mapped, "maps": {path for path in paths if path in table.columns},
            "absent": sorted(path for path in mapped.values() if path not in table.columns),
            "preview": _route({"action": "import", "collection": stored.collection_id, "import_request": {
                "mode": "preview", "source_ref": source_ref, "mapping": name}})})
    return sorted(found, key=lambda entry: len(entry["absent"]))


def _create_draft(root: Path, writer, request, table: _Table, read_from: str, rows: _Rows | None, tables: tuple,
                  fmt: str, source_ref: str, sha256: str, mapping: Mapping[str, Any], sampled: Collection[str],
                  found_inventory: _Inventory | None = None, original: str | None = None) -> dict[str, Any]:
    from .. import envelope

    named = mapping.get("fields") if isinstance(mapping.get("fields"), Mapping) else {}
    key, others, reason = _key_choice(table, request.natural_key)
    if key is None:
        return {"none": reason, "candidates": [column.path for column in others]}
    key_name = named_key = next((target for target, spec in named.items()
                                 if (spec.get("from") if isinstance(spec, Mapping) else spec) == key.path), None)
    key_name = named_key or _name(key.path.split(".")[-1])
    # A draft that starts behind a column goes on from the collections that this file already filled.
    kept = _kept_elsewhere(root, writer, fmt, rows, key.path, file=sha256) if request.after is not None else {}
    fields = _draft_fields(table, named, key, key_name, time_raw=mapping.get("time"), after=request.after, elsewhere=kept)
    # A named key keeps the agent's type unless it is the integer the rows give.
    if named_key is None:
        fields.types[key_name] = _key_type(table, key)
    _with_time(fields, mapping.get("time"))
    inventory = found_inventory
    if inventory is None:
        with writer.read_snapshot():
            inventory = _inventory(writer)
    title, renamed = _unused_title(inventory, _title(source_ref, rows, tables, request.title, original))
    if not automatic_collection.usable_title(title):
        return {"none": f"{title!r} cannot title a collection: it gives no folder name or breaks a line. Preview "
                        "again with a title in plain words.", "candidates": []}
    saved = _saved_name(source_ref, {})
    import_mapping: dict[str, Any] = {**({"rows": rows.text} if rows is not None else {}), "fields": fields.mapping,
                                      **({"time": mapping["time"]} if "time" in mapping else {}), "on_invalid": "skip"}
    cid = automatic_collection.memory_refs.new_id()
    front = automatic_collection._minimal_front(
        title, cid, automatic_collection.create_storage(root), [key_name], fields.types,
        imports={saved: {"format": fmt, "mapping": import_mapping}})
    text = automatic_collection.manifest_text(front)
    path = automatic_collection.manifest_path(vault.sanitize_title_filename(title))
    try:
        manifest = collections.parse_manifest_bytes(root, root / path, text.encode("utf-8"))
        importer.saved_imports(manifest, front)
    except collections.CollectionError as error:
        return {"none": f"the drafted manifest is not valid: {error.reason}", "candidates": []}
    start = {"mode": "start", "source_ref": source_ref, "mapping": saved}
    # Only the values' shape chose the key, and it can never change: the agent checks it in the file it can read.
    check = (f"Check the key in the file first, because it can never change: it is {key.path}, and "
             f"{', '.join(column.path for column in others)} could also be. If one of those identifies a row instead, "
             "preview again with natural_key. ") if others and request.natural_key is None else ""
    left = _left_out(table, fields, kept, request, fmt, source_ref, rows, key,
                     None if named_key is None else (named_key, named[named_key]), request.title, sampled)
    disposition = envelope.active()["proactive_capture"]
    automatic = automatic_collection.allows_automatic(disposition)
    capture = _capture(f"{check}To keep this table, send the create call, then the start call.{_then_the_rest(left)}"
                       f"{_at_the_daily_limit(fields, request.after is not None) if automatic else ''}")
    return {
        "operation": "create",
        "from": read_from,
        "title": title, "title_numbered": renamed,
        "key": {"field": key_name, "path": key.path, "other_candidates": [column.path for column in others],
                "note": "A collection's key can never change. To use another candidate, preview again with natural_key."},
        "fields": {name: {"path": fields.paths.get(name), "type": spec,
                          "sample": table.columns[fields.paths[name]].sample if fields.paths.get(name) in table.columns else None}
                   for name, spec in fields.types.items()},
        "left_out": left,
        **capture,
        # Only silent capture starts a collection unasked; under the others the person asked or confirmed the create.
        "create": _route({"action": "create", "manifest_path": path, "manifest_text": text,
                          "why": f"Records from the saved file {Path(source_ref).name}",
                          **({"automatic": True} if automatic else {})}),
        "start": _route({"action": "import", "collection": cid, "import_request": start}),
    }


def extension(root: Path, writer, row: Mapping[str, Any], manifest, manifest_text_: str, request, source,
              size: int, deadline: float) -> dict[str, Any]:
    """The `records.revise` draft that extends a store collection with a table's fields and its saved import."""
    from ..governance.principal import effective_principal
    from ..query_engine import sql_views

    mapping = request.mapping if isinstance(request.mapping, Mapping) else {}
    cid = row["collection_id"]
    if manifest.derived:
        return {"none": "the collection is derived: its rows come from export members"}
    if len(manifest.schema.natural_key) != 1:
        return {"none": "the collection's key has several fields"}
    held = _held_job(writer, cid)
    if held is not None:
        return held
    rows = importer._row_path(mapping["rows"]) if request.format == "json-document" and "rows" in mapping else None
    if request.format == "json-document" and rows is None:
        return {"none": "name the table's row path in mapping.rows"}
    sample = importer._Sample(None, None)
    # The survey reads first; the draft's own read keeps the lookup's time, as a preview without a collection does.
    table, complete, _rejected, stopped = _rows_read(root, source, size, request.format, rows, deadline, sample,
                                                     lambda _table, _until: None, lookup_seconds=LOOKUP_SECONDS)
    [key_name] = manifest.schema.natural_key
    named = dict(mapping.get("fields") or {}) if isinstance(mapping.get("fields"), Mapping) else {}
    stored = _Stored(cid, manifest.title, manifest, vault.parse_frontmatter(manifest_text_, strict=True)[0])
    key = None
    if key_name in named:
        path = named[key_name].get("from") if isinstance(named[key_name], Mapping) else named[key_name]
        key = table.columns.get(path) if isinstance(path, str) else None
    else:
        best = 0
        keyed = _Keyed(cid, key_name, manifest.schema.fields[key_name].type, manifest.schema.version)
        with writer.read_snapshot():
            for column in table.candidates()[:SEARCH_CANDIDATES]:
                if _key_fits(keyed.key_type, _key_type(table, column)):
                    values = [_typed(table, column, value) for value in column.values[:SEARCH_ROWS]]
                    count = _counts(writer, [cid], _serialized(keyed, values)).get(cid, 0)
                    if count > best:
                        key, best = column, count
    if key is None or key.values is None and key_name not in named:
        return {"none": "no field of the file matches a stored key; name the key's path in mapping.fields"}
    kept = _kept_elsewhere(root, writer, request.format, rows, key.path, beside=cid)
    fields = _draft_fields(table, named, key, key_name, declared=manifest.schema.fields, time_raw=mapping.get("time"),
                           elsewhere=kept)
    left = _left_out(table, fields, kept, request, request.format, source.ref, rows, key,
                     (key_name, named[key_name]) if key_name in named else None, None, sample.paths,
                     declared_names=fields.declared)
    _with_time(fields, mapping.get("time"))
    added = {name: spec for name, spec in fields.types.items() if name not in manifest.schema.fields}
    imports = stored.front.get(automatic_collection.IMPORTS_KEY) or {}
    import_mapping = {**({"rows": rows.text} if rows is not None else {}), "fields": fields.mapping,
                      **({"time": mapping["time"]} if "time" in mapping else {}), "on_invalid": "skip"}
    full = len(imports) >= importer.MAX_SAVED_IMPORTS
    saved = None if full else _saved_name(source.ref, imports)
    try:
        revised = automatic_collection.with_added_fields(manifest_text_, added) if added else manifest_text_
        if saved is not None:
            revised = automatic_collection.with_saved_import(
                revised, saved, {"format": request.format, "mapping": import_mapping})
        # The revise itself validates every stored row under the writer's lock. The draft only proves that the
        # manifest parses with its saved imports, so a large collection's preview stays within its budget.
        proposed = collections.parse_manifest_bytes(root, root / manifest.path, revised.encode("utf-8"))
        importer.saved_imports(proposed, vault.parse_frontmatter(revised, strict=True)[0])
        guards = {"expected_manifest_hash": manifest.manifest_version.hash,
                  "expected_container_hash": writer._container(row)}
        # The reply hands the revise to the caller, so a saved SQL view shows as a page read shows it to that caller.
        revised = sql_views.released_text(root, revised, effective_principal())
    except collections.CollectionError as error:
        return {"none": f"the collection's manifest cannot be edited in place: {error.reason}"}
    keyed = _Keyed(cid, key_name, manifest.schema.fields[key_name].type, manifest.schema.version)
    values = [_typed(table, key, value) for value in (key.values or [])]
    matching, checked = None, 0
    if key.values is not None:
        matching = 0
        with writer.read_snapshot():
            # Counted in indexed chunks until the budget ends; a count that it stopped says "at least".
            while checked < len(values) and (not checked or time.monotonic() < deadline):
                part = _serialized(keyed, values[checked:checked + 500])
                matching += _counts(writer, [cid], part).get(cid, 0)
                checked += len(values[checked:checked + 500])
    # Exact only when every row of the file was read and checked; else what was checked is a lower bound.
    counted = matching is not None and complete and checked == table.rows
    if counted:
        inserts = (f"An import inserts the {table.rows - matching} rows that match no stored row. "
                   if table.rows > matching else "")
    elif matching is None:
        inserts = ("An import also inserts every row that matches no stored row, which this preview cannot count: "
                   "the file's values at the key's path repeat or are not ids. ")
    else:
        inserts = (f"An import also inserts every row that matches no stored row, and this preview read "
                   f"{_read_from(table, complete, stopped)} and checked {checked}, so it did not count them all. ")
    start = {"mode": "start", "source_ref": source.ref,
             **({"mapping": saved} if saved is not None else {"format": request.format, "mapping": import_mapping})}
    return {
        "operation": "revise",
        "from": _read_from(table, complete, stopped),
        "key": {"field": key_name, "path": key.path},
        "rows": {"read": table.rows, "checked": checked, "match_stored": matching if counted else None,
                 "match_stored_at_least": None if counted else matching,
                 "would_insert": table.rows - matching if counted else None,
                 "would_insert_at_least": None if counted or matching is None else checked - matching},
        "added_fields": {name: {"path": fields.paths.get(name), "type": added[name]} for name in added},
        "left_out": left,
        **({"saved_imports_full": f"the collection holds {importer.MAX_SAVED_IMPORTS} saved imports, so the start "
                                  "call carries the whole mapping"} if full else {}),
        **_capture(f"{inserts}To add these fields, send the revise call, then the start call.{_then_the_rest(left)}"),
        "revise": _route({"action": "revise", "collection": cid, "manifest_text": revised, **guards,
                          "why": f"Add the fields of the saved file {Path(source.ref).name}"}),
        "start": _route({"action": "import", "collection": cid, "import_request": start}),
    }


def _held_job(writer, cid: str) -> dict[str, Any] | None:
    """The status call of an import that a revise would strand: running, or paused and still bound to this manifest."""
    with writer.read_snapshot():
        current = importer._lineage(writer.connection, cid)
        rows = writer.connection.execute(
            "SELECT job_id,state,reason,binding_json FROM import_jobs WHERE collection_id=? AND state IN ('running','partial')",
            (cid,)).fetchall()
    for job_id, state, reason, binding in rows:
        if state == "partial" and (reason == "cancelled" or not importer._holds(json.loads(binding)["target"], current)):
            continue  # cancelled, or stranded by an earlier revise: it can never continue
        word = "running" if state == "running" else "paused"
        return {"none": f"an import into this collection is {word}; a revise now would strand it",
                "status": _route({"action": "import", "collection": cid,
                                  "import_request": {"mode": "status", "continuation": f"import-job:{job_id}"}})}
    return None
