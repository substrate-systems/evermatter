"""What a Python read writes, read back from where Python writes it: the case's write intents.

The recorder watches a few roots. After each case it reports, per sink, the rows that case added to
a JSONL file or inserted into and deleted from a SQLite table, and a digest line for any other file
that changed. Nothing is mocked: the rows are the ones Python wrote into the temporary state.

A derived sidecar (an index, a graph, a catalogue) is rebuilt on first use and is not a write
intent, so `DERIVED` names each one with its reason. A changed file that no rule names is reported
as `unclassified`: a sink that appears here is visible, never dropped.

The collection store is reported by its rows like any other database. No read writes there, so a row that
appears is a defect of the read or work that the store thread still owed when the case began.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Files the product defines and rebuilds from the pages. A prefix names a family of them. Each carries
# its reason because the next reader would otherwise add or drop one without knowing what it holds.
DERIVED: Mapping[str, str] = {
    ".lexical.sqlite": "the derived search index, built on first use",
    ".graph-rebuild-": "the graph rebuild's working database and its journal",
    ".graph-sync": "the derived graph's sync marker and floor",
    ".graph-commit-receipts": "the graph rebuild's commit receipts, written by writes, never by a read",
    ".context-catalogue.sqlite": "the derived context catalogue, warmed on first use",
    ".deferred-index.sqlite": "the derived queue of deferred index work",
    ".refs.sqlite": "the derived reference table",
    ".working-set.sqlite": "the derived working-set index, built on the first recall",
    ".write-intake.sqlite": "the write path's intake journal, never a read's",
    ".state-migration": "the state manifest and its lock, written at start-up",
}
_SQLITE_SIDES = ("-wal", "-shm", "-journal")
_MAX_DUMPED_BYTES = 256 << 20
# The collection store of a real vault holds the whole vault, whose rows would fill the memory: above this size its
# file's digest stands for it, which moves only when SQLite folds the log into the file.
_MAX_STORE_BYTES = 32 << 20


def _derived(name: str) -> bool:
    return any(name.startswith(prefix) for prefix in DERIVED)


@dataclass(frozen=True)
class Signature:
    """A file's identity for change detection: its size and mtime, plus a sqlite file's WAL and journal."""

    parts: tuple[tuple[int, int] | None, ...]

    @staticmethod
    def of(path: Path | str, *, logged: bool = True) -> Signature:
        """``logged``: whether a log may lie beside the file. Who has listed the folder knows it without a look at each."""
        parts = []
        for suffix in ("", "-wal", "-journal"):  # a reader alone moves the shared-memory file
            try:
                info = os.stat(f"{path}{suffix}") if logged or not suffix else None
                parts.append(info and (info.st_size, info.st_mtime_ns))
            except OSError:
                parts.append(None)
        return Signature(tuple(parts))


def _plain(value: Any) -> Any:
    return f"blob:{value.hex()}" if isinstance(value, bytes) else value


def _dump(path: Path) -> dict[str, list[str]]:
    """Every table's rows as sorted JSON lines, read through a read-only connection.

    SQLite's own tables are left out: `sqlite_sequence` restates the last row number of a table whose rows are here,
    and its row for a table appears with the first of those, so only the first write to a table would show it.
    """
    tables: dict[str, list[str]] = {}
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'")]
        for name in sorted(names):
            cursor = connection.execute(f'SELECT * FROM "{name}"')
            columns = [column[0] for column in cursor.description]
            rows = (json.dumps(dict(zip(columns, map(_plain, row), strict=True)), sort_keys=True) for row in cursor)
            tables[name] = sorted(rows)
    finally:
        connection.close()
    return tables


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Recorder:
    """Reports what changed under the watched roots since the last call."""

    def __init__(self, roots: Mapping[str, Path], collapse: Mapping[str, str] | None = None) -> None:
        self._roots = dict(roots)
        self._collapse = dict(collapse or {})
        self._seen: dict[str, Signature] = {}
        self._offsets: dict[str, int] = {}
        self._tables: dict[str, dict[str, list[str]]] = {}
        self._digests: dict[str, str] = {}
        self.delta()  # the baseline: whatever exists now is not the next case's

    def _files(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for label, root in self._roots.items():
            for directory, _, names in os.walk(root):
                for name in names:
                    path = Path(directory) / name
                    relative = path.relative_to(root).as_posix()
                    first, _, rest = relative.partition("/")
                    if rest and first in self._collapse:
                        relative = f"{self._collapse[first]}/{rest}"
                    found[f"{label}:{relative}"] = path
        return found

    def delta(self) -> dict[str, list[Any]]:
        """The rows each sink gained since the last call, by sink name, in a stable order."""
        changes: dict[str, list[Any]] = {}
        files = self._files()
        for sink in sorted(self._seen.keys() - files.keys()):
            changes[sink] = [{"file": "deleted"}]
            del self._seen[sink]
        for sink, path in sorted(files.items()):
            name = path.name
            if _derived(name) or any(name.endswith(side) for side in _SQLITE_SIDES) or _derived(path.parent.name):
                continue
            signature = Signature.of(path)
            if self._seen.get(sink) == signature:
                continue
            created = sink not in self._seen
            self._seen[sink] = signature
            rows = self._rows(sink, path, created)
            if rows:
                changes[sink] = rows
        return changes

    def _rows(self, sink: str, path: Path, created: bool) -> list[Any]:
        if path.suffix == ".jsonl":
            data = path.read_bytes()
            start = self._offsets.get(sink, 0)
            self._offsets[sink] = len(data)
            return [json.loads(line) for line in data[start:].decode("utf-8").splitlines() if line.strip()]
        most = _MAX_STORE_BYTES if path.name == "collections.sqlite" else _MAX_DUMPED_BYTES
        if path.suffix == ".sqlite" and path.stat().st_size <= most:
            before = self._tables.get(sink, {})
            after = self._tables[sink] = _dump(path)
            rows: list[Any] = []
            for table in sorted(after.keys() | before.keys()):
                old, new = Counter(before.get(table, [])), Counter(after.get(table, []))
                rows += [{"table": table, "delete": json.loads(row)} for row in sorted((old - new).elements())]
                rows += [{"table": table, "insert": json.loads(row)} for row in sorted((new - old).elements())]
            return rows
        digest = _digest(path)
        if self._digests.get(sink) == digest:
            return []
        self._digests[sink] = digest
        return [{"file": "created" if created else "changed", "kind": "unclassified", "sha256": digest}]
