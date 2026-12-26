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
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .. import automatic_collection, lifecycle_statuses, vault
from .. import structured_collections as collections
from . import import_time, importer, typed_storage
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
                if isinstance(header, str) and isinstance(text, str) and text != "":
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

    def _json(self, value: Mapping[str, Any], prefix: str) -> None:
        for key, member in value.items():
            if not isinstance(key, str) or not key or "." in key:
                continue  # a dotted mapping path cannot name it
            path = f"{prefix}{key}"
            if len(path.encode()) > PATH_BYTES:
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
    for char in unicodedata.normalize("NFKC", text):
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


def _draft_fields(table: _Table, named: Mapping[str, Any], key: _Column | None, key_name: str | None, *,
                  declared: Mapping[str, Any] = {}) -> _Fields:
    """The table's fields, keeping every field the mapping names, then the key, then each other path in row order."""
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
    rest = [path for path in table.columns if path not in named_paths]
    names = _names(rest, set(out.types) | ({name for name in declared} if declared else set()))
    plain = _names(rest, set(out.types))
    for path in rest:
        column = table.columns[path]
        if not column.kinds:
            out.empty.append(path)
            continue
        field_type = _field_type(table, column)
        if field_type is None:
            out.mixed.append(path)
            continue
        if declared and plain[path] in declared:
            out.declared.append(path)  # two files often use one name for different things
            continue
        if len(out.types) >= importer.MAX_MAPPED_FIELDS:
            out.beyond.append(path)
            continue
        name = names[path]
        out.types[name], out.mapping[name], out.paths[name] = field_type, _source(table, column, field_type), path
    return out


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
        source, _sha256, size = importer.resolve_source(root, writer._operation, request.source_ref)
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
    reply.update({
        "fields": {path: sorted(kinds) for path, kinds in sample.paths.items()},
        "nested": sample.nested,
        "time": {"fields": {path: sorted(kinds) for path, kinds in sample.time_fields.items()}},
        "errors": sample.errors,
        "collections": found.get("collections", {"listed": [], "more": 0, "partial": False}),
    })
    asked = request.draft == "create"
    # A collection leads only when its matched rows agree on a field that identifies a row, since the ids alone may be
    # chance, and it offers a call to send.
    lead = next((entry for entry in reply["collections"]["listed"]
                 if entry["agreement"]["agreeing"] and (entry["refresh"] or entry.get("extension"))), None)
    if lead is not None and not asked:
        # The collection holds these rows, and a create would split them in two; an agent with a reason asks for it.
        reply["draft"] = _found(lead, raw)
        return reply
    if reply["collections"]["partial"] and not asked:
        # A collection that the search did not reach may hold these rows, and a create would split them in two.
        reply["draft"] = {
            "none": "the search for collections that already hold these ids did not finish, so no collection is "
                    "drafted: send the same preview again. If it does not finish again and these rows need a "
                    "collection of their own, send own_collection: it drafts the create.",
            "retry": _route({"action": "import", "import_request": dict(raw)}),
            "own_collection": _route({"action": "import", "import_request": {**raw, "draft": "create"}}),
        }
        return reply
    reply["draft"] = _create_draft(root, writer, request, table, reply["rows"]["from"], rows, tables, fmt, source.ref,
                                   mapping, found.get("inventory"),
                                   None if request.title else _original_name(root, source))
    return reply


def _found(entry: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """The reply's draft where a listed collection holds the table's rows: its call leads, and no create is drafted."""
    title, refresh, extension = entry["title"], (entry["refresh"] or [None])[0], entry.get("extension")
    if refresh is not None and extension is not None:
        lead = (f"Send the refresh preview of {title}, through its saved import {refresh['saved_import']}, when this "
                f"file is a newer export of the same kind; else send its extension preview, which adds the "
                f"{len(extension['new_paths'])} paths that no saved import maps.")
    elif refresh is not None:
        lead = f"Send the refresh preview of {title}, through its saved import {refresh['saved_import']}."
    else:
        lead = f"Send the extension preview of {title}, which drafts the revise that adds this file's fields to it."
    return {
        "none": f"{entry['text']}, so no new collection is drafted",
        "next": f"{lead} If these rows need a collection of their own, send own_collection instead: it drafts the create.",
        **({"refresh": refresh["preview"]} if refresh is not None else {}),
        **({"extension": extension["preview"]} if extension is not None else {}),
        "own_collection": _route({"action": "import", "import_request": {**raw, "draft": "create"}}),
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
        listed = []
        keyed_by_id = {keyed.collection_id: keyed for keyed in inventory.keyed}
        ranked = sorted(best.items(), key=lambda item: -item[1][1])
        for cid, match in ranked[:COMPARED_COLLECTIONS]:
            if listed and time.monotonic() >= deadline:
                partial = True  # a collection left uncompared may hold these rows, so no create is drafted
                break
            row, manifest, _declared = writer._collection(cid, facade_profile="records")
            text = writer.connection.execute(
                "SELECT manifest_text FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                (cid, row["manifest_version"])).fetchone()[0]
            stored = _Stored(cid, manifest.title, manifest, vault.parse_frontmatter(text, strict=True)[0])
            matched = _matched(writer, keyed_by_id[cid], table, match[0])
            listed.append(_listed(stored, table, match, source_ref, fmt, rows, matched, statuses))
    listed.sort(key=lambda entry: (-entry["agreement"]["agreeing"], -entry["matching"]))
    return {"collections": {"listed": listed[:LISTED_COLLECTIONS], "more": max(0, len(ranked) - LISTED_COLLECTIONS),
                            "partial": partial},
            "inventory": inventory}


def _listed(stored: _Stored, table: _Table, best, source_ref: str, fmt: str, rows: _Rows | None,
            matched, statuses: lifecycle_statuses.Basis) -> dict[str, Any]:
    column, count, looked = best
    paths = set(table.columns)
    [key_name] = stored.manifest.schema.natural_key
    agreement = _agreement(stored, table, column, matched)
    lifecycle = stored.manifest.lifecycle
    text = f"{stored.title} holds {count} of {looked} ids"
    bare = {"collection_id": stored.collection_id, "title": stored.title, "lifecycle": lifecycle, "matching": count,
            "looked_up": looked, "agreement": agreement, "refresh": []}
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
    refreshes, covered = [], set()
    for name, spec in importer.saved_imports(stored.manifest, stored.front).items():
        mapping = spec.get("mapping") if isinstance(spec.get("mapping"), Mapping) else {}
        mapped = _mapped_paths(mapping)
        same_rows = (mapping.get("rows") == (rows.text if rows is not None else None))
        if spec.get("format") != fmt or not same_rows or mapped.get(key_name) != column.path:
            continue
        absent = sorted(path for path in mapped.values() if path not in paths)
        covered.update(mapped.values())
        # A refresh rewrites every field its mapping names, so a row that lacks the path clears the stored value.
        clears = {target: cleared for target, path in mapped.items()
                  if (cleared := sum(row.get(path) is None and values.get(target) is not None
                                     for row, values in matched))}
        request = {"mode": "preview", "source_ref": source_ref, "mapping": name}
        refreshes.append({
            "saved_import": name, "absent": absent, "clears": clears, "checked": len(matched),
            "text": (f"A refresh clears {', '.join(f'{target} on {count}' for target, count in clears.items())} of "
                     f"the {len(matched)} matched rows checked." if clears
                     else f"A refresh clears no field on the {len(matched)} matched rows checked."),
            "preview": _route({"action": "import", "collection": stored.collection_id, "import_request": request})})
    refreshes.sort(key=lambda entry: len(entry["absent"]))
    new = sorted(path for path in paths if path not in covered and table.columns[path].kinds)
    entry: dict[str, Any] = {**bare, "text": text, "refresh": refreshes}
    if new or not refreshes:
        mapping = {"rows": rows.text} if rows is not None else {}
        mapping["fields"] = {key_name: _source(table, column, stored.manifest.schema.fields[key_name].type)}
        entry["extension"] = {"new_paths": new, "preview": _route({
            "action": "import", "collection": stored.collection_id, "import_request": {
                "mode": "preview", "source_ref": source_ref, "format": fmt, "mapping": mapping, "draft": "revise"}})}
    return entry


def _create_draft(root: Path, writer, request, table: _Table, read_from: str, rows: _Rows | None, tables: tuple,
                  fmt: str, source_ref: str, mapping: Mapping[str, Any],
                  found_inventory: _Inventory | None = None, original: str | None = None) -> dict[str, Any]:
    named = mapping.get("fields") if isinstance(mapping.get("fields"), Mapping) else {}
    key, others, reason = _key_choice(table, request.natural_key)
    if key is None:
        return {"none": reason, "candidates": [column.path for column in others]}
    key_name = named_key = next((target for target, spec in named.items()
                                 if (spec.get("from") if isinstance(spec, Mapping) else spec) == key.path), None)
    key_name = named_key or _name(key.path.split(".")[-1])
    fields = _draft_fields(table, named, key, key_name)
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
    capture = _capture(f"{check}To keep this table, send the create call, then the start call.")
    return {
        "operation": "create",
        "from": read_from,
        "title": title, "title_numbered": renamed,
        "key": {"field": key_name, "path": key.path, "other_candidates": [column.path for column in others],
                "note": "A collection's key can never change. To use another candidate, preview again with natural_key."},
        "fields": {name: {"path": fields.paths.get(name), "type": spec,
                          "sample": table.columns[fields.paths[name]].sample if fields.paths.get(name) in table.columns else None}
                   for name, spec in fields.types.items()},
        "left_out": {"mixed_types": fields.mixed, "always_empty": fields.empty, "beyond_64": fields.beyond,
                     "nested_tables": sorted(table.nested)},
        **capture,
        # Only silent capture starts a collection unasked; under the others the person asked or confirmed the create.
        "create": _route({"action": "create", "manifest_path": path, "manifest_text": text,
                          "why": f"Records from the saved file {Path(source_ref).name}",
                          **({"automatic": True} if automatic_collection.allows_automatic(
                              capture["proactive_capture"]) else {})}),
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
                                                     lambda table, until: None, lookup_seconds=LOOKUP_SECONDS)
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
    fields = _draft_fields(table, named, key, key_name, declared=manifest.schema.fields)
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
        "left_out": {"declared_names": fields.declared, "mixed_types": fields.mixed, "always_empty": fields.empty,
                     "beyond_64": fields.beyond, "nested_tables": sorted(table.nested)},
        **({"saved_imports_full": f"the collection holds {importer.MAX_SAVED_IMPORTS} saved imports, so the start "
                                  "call carries the whole mapping"} if full else {}),
        **_capture(f"{inserts}To add these fields, send the revise call, then the start call."),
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
