"""Cores with a known fault, one on each of a few cases. A comparison that passes one of them proves nothing.

Each fault is made in a live store that Python has just saved to, and leaves the rest of that save as it was. The
fault keeps what it can consistent (a changed page gets its new hash and audit row), because a real core that loses
bytes would do so with every hash in order.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from read_conformance.serve import Outcome

from evermatter.reply_judge import Diff
from evermatter.stored_rows import STORE, Address, Rows

from .candidate import At, Candidate
from .cases import CASES, KEPT_ORIGINAL, Case, Step
from .compare import LOST, TWICE, UNPROVED
from .score import Run

PAGES = "store_pages"
_LOG = "log.md"
_HISTORY = "/history/"


class Tampered(NamedTuple):
    """The twin that a fault works on: its store, its vault, and what stood in both before the step."""

    conn: sqlite3.Connection
    vault: Path
    before: Rows
    columns: Mapping[tuple[str, str], tuple[str, ...]]
    # The files to change once the store has committed.
    files: dict[Path, bytes | None]

    def replace(self, path: str, content: bytes, table: str) -> None:
        """Have the vault hold these bytes at the path, and every record of the file agree with them.

        The product takes a file that differs from its records for a hand edit, and holds it back.
        """
        sha256 = hashlib.sha256(content).hexdigest()
        with _unguarded(self.conn, table, "store_audit", "store_manifest"):
            for holder in (table, "store_manifest"):
                self.conn.execute(f'UPDATE "{holder}" SET sha256 = ?, size = ? WHERE path = ?', (sha256, len(content), path))
            self.conn.execute(
                "UPDATE store_audit SET sha256 = ? WHERE seq = (SELECT max(seq) FROM store_audit WHERE path = ?)", (sha256, path))
        self.files[self.vault / path] = content

    def pages(self) -> list[str]:
        """The pages that the step wrote, by path."""
        was = {address.key[0]: self._column(PAGES, row, "sha256")
               for address, row in self.before.items() if (address.sink, address.table) == (STORE, PAGES)}
        now = self.conn.execute(f"SELECT path, sha256 FROM {PAGES} ORDER BY path")
        return [path for path, sha256 in now if was.get(path) != sha256]

    def subject(self) -> str:
        """The one note that the save was about, without the log, the history entry and the review state beside it."""
        [path] = [path for path in self.pages() if path.startswith("Insights/")]
        return path

    def _column(self, table: str, row: tuple[Any, ...], name: str) -> Any:
        return row[self.columns[STORE, table].index(name)]


def _lose_history(twin: Tampered) -> None:
    [entry] = [path for path in twin.pages() if _HISTORY in path and Address(STORE, PAGES, (path,)) not in twin.before]
    with _unguarded(twin.conn, "store_audit", PAGES):
        for (table,) in twin.conn.execute(
            "SELECT m.name FROM sqlite_master m JOIN pragma_table_info(m.name) c "
            "WHERE m.type = 'table' AND c.name = 'path' AND m.sql NOT LIKE 'CREATE VIRTUAL%'"
        ).fetchall():
            twin.conn.execute(f'DELETE FROM "{table}" WHERE path = ?', (entry,))
    twin.files[twin.vault / entry] = None


def _change_original(twin: Tampered) -> None:
    [path] = [address.key[0] for address in twin.before if address.sink == "vault" and address.key[0].endswith(KEPT_ORIGINAL)]
    kept = (twin.vault / path).read_bytes()
    twin.replace(path, kept[:-1] + bytes([kept[-1] ^ 1]), "store_binaries")


def _lose_log_entry(twin: Tampered) -> None:
    [path] = [path for path in twin.pages() if path.endswith(_LOG)]
    body = twin.conn.execute(f"SELECT body FROM {PAGES} WHERE path = ?", (path,)).fetchone()[0]
    shorter = body[:body.rindex(b"\n## [") + 1]  # the newest entry is on top, so this drops the first one ever made
    with _unguarded(twin.conn, PAGES):
        twin.conn.execute(f"UPDATE {PAGES} SET body = ? WHERE path = ?", (shorter, path))
    twin.replace(path, shorter, PAGES)


def _keep_stale(twin: Tampered) -> None:
    path = twin.subject()
    columns = twin.columns[STORE, "pages"]
    chosen = ", ".join(f'"{name}" = ?' for name in columns)
    with _unguarded(twin.conn, "pages"):
        twin.conn.execute(f"UPDATE pages SET {chosen} WHERE path = ?", (*twin.before[Address(STORE, "pages", (path,))], path))


def _skip_audit(twin: Tampered) -> None:
    with _unguarded(twin.conn, "store_audit"):
        twin.conn.execute("DELETE FROM store_audit WHERE seq = (SELECT max(seq) FROM store_audit WHERE path = ?)", (twin.subject(),))


class Fault(NamedTuple):
    """One fault, the step that it is made in, and how the report has to name it: a class and words of its example."""

    name: str
    at: At
    cls: str
    words: str
    # The change to the store, or None for a fault in the answer, which `Doctored.call` makes.
    tamper: Callable[[Tampered], None] | None


UNSAVED = Fault("a save reported done that is not in the store", At("add_observation/long_page", 0), UNPROVED,
                "the reply says saved", None)
TWO_SAVES = Fault("a save stored twice", At("save_episode/unicode", 0), TWICE, "is stored 2 times", None)
FAULTS = (
    Fault("a lost history entry", At("edit_note/replace_text", 0), LOST, 'the text "---\\n', _lose_history),
    Fault("one changed byte in a kept original", At("save_evidence/original", 1), LOST, 'the text "watch,bells', _change_original),
    Fault("a log that lost an entry", At("add_observation/unicode", 0), LOST, 'the line "## [', _lose_log_entry),
    Fault("a derived row left stale", At("edit_note/set_tags", 0), "pages.tags_json:value", "", _keep_stale),
    Fault("a missing store_audit row", At("add_observation/plain", 0), UNPROVED, "no store_audit row", _skip_audit),
    UNSAVED,
    TWO_SAVES,
)
_AT = {fault.at: fault for fault in FAULTS}


class Doctored:
    """Python with the faults. ``reference`` is what Python's own twin recorded of the same steps."""

    def __init__(self, python: Any, camera: Any, vault: Path, reference: Mapping[str, Any]) -> None:
        self._python: Candidate = python
        self._store: Path = python.store
        self._camera, self._vault = camera, vault
        self._recorded = {At(*step["at"]): step for step in reference["steps"]}

    async def call(self, at: At, step: Step, arguments: Mapping[str, Any]) -> Outcome:
        if at == UNSAVED.at:
            told = self._recorded[at]
            return Outcome(told["error"], told["reply"])
        outcome = await self._python.call(at, step, arguments)
        if at == TWO_SAVES.at:
            await self._python.call(at, step, arguments)
        return outcome

    def settled(self, at: At, before: Rows) -> bool:
        fault = _AT.get(at)
        if fault is None or fault.tamper is None:
            return False
        files: dict[Path, bytes | None] = {}
        with closing(sqlite3.connect(self._store, timeout=30, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            fault.tamper(Tampered(conn, self._vault, before, self._camera.columns, files))
            conn.execute("COMMIT")
        for path, content in files.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                _replace(path, content)
        return True


@contextmanager
def _unguarded(conn: sqlite3.Connection, *tables: str) -> Iterator[None]:
    """Take the triggers off these tables, which refuse exactly what a faulty core would do, and put them back."""
    marks = ", ".join("?" * len(tables))
    triggers = conn.execute(
        f"SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN ({marks})", tables).fetchall()
    for name, _ in triggers:
        conn.execute(f'DROP TRIGGER "{name}"')
    yield
    for _, sql in triggers:
        conn.execute(sql)


def _replace(path: Path, content: bytes) -> None:
    """Put a new file there with the old one's time, which the store has on record."""
    was = path.stat()
    draft = path.with_name(f".{path.name}.doctored")
    draft.write_bytes(content)
    os.utime(draft, ns=(was.st_atime_ns, was.st_mtime_ns))
    os.replace(draft, path)


def cases() -> list[Case]:
    """The cases that the faults are made in, in the order of `CASES`."""
    chosen = {fault.at.case for fault in FAULTS}
    return [case for case in CASES if case.id in chosen]


def caught(runs: Sequence[Run]) -> list[tuple[Fault, Diff | None]]:
    """For each fault the difference that names it, or None when the run let it pass."""
    diffs = {scored.at: scored.diffs for run in runs for scored in run.steps}
    return [
        (fault, next((diff for diff in diffs.get(fault.at, []) if diff.cls == fault.cls and fault.words in diff.example), None))
        for fault in FAULTS
    ]

