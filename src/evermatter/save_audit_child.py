"""The save audit's process: judge what the save core wrote, on a private copy of the store.

The service copies the store and starts this process with a scratch state root that holds only that copy, so nothing
here can reach the live store. It reads one JSON order from standard input and writes one JSON object per line:

- `saves`: the core's saves of the window by command.
- `chain`: whether each receipt of the records since the last audit derives from the one before it.
- `text`: whether a page's stored bytes are the ones that its save committed.
- `due`: how many pages of each command stand as it wrote them, so that the service can count those that a stopped
  audit did not reach.
- `rows`: how a page's stored rows differ from the ones that Python derives now from the same bytes. Each page is
  derived in a transaction of its own that rolls back, so it is judged alone. For a save of a collection's row, which
  writes no page: whether Python's own verifier proves the whole history of its collection, whether the reply names the
  version that is stored, and whether the current row and its dates are the ones that Python makes of its newest version.
- `end`: the audit reached its end.

A page that could not be judged says why, and never counts as equal. No line carries text of a page.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain as joined
from itertools import islice, zip_longest
from pathlib import Path
from typing import Any

from . import layout, media_brakes, runtime_resources, save_settle, stored_rows
from . import structured_collections as collections
from .collection_store import chain, connection, date_index, history, tokens, typed_storage
from .governance.principal import library_scope
from .planning_values import PlanningValues
from .save_audit import MEMORY_BYTES, PYTHON, Order
from .stored_rows import DECLARED, STORE, Address, Columns, Declared, Field, Twin, Verdict
from .vault_store import derivation, derive, read


@dataclass(frozen=True)
class Save:
    """One save that the core committed, from its outcome in the store and its private journal."""

    token: str
    command: str
    reply: dict[str, Any]
    #: The pages that it says it wrote.
    wrote: frozenset[str]
    #: The revision and the hash of each page that it replaced, as the journal kept them.
    replaced: dict[str, tuple[int, str]]


# --- which pages ------------------------------------------------------------------------------


def _saves(conn: sqlite3.Connection, order: Order) -> tuple[list[Save], Counter[str], set[str]]:
    """The core's saves in the window, how many of them left no journal that can be read, by reason, and the pages of all."""
    found, unread, pages = [], Counter[str](), set[str]()
    outcomes = dict(conn.execute(
        "SELECT substr(key, ?), value FROM store_meta WHERE key GLOB ?",
        (len(save_settle.OUTCOME) + 1, f"{save_settle.OUTCOME}*"),
    ))
    for token, value in conn.execute(
        "SELECT substr(key, ?), value FROM store_meta WHERE key GLOB ? ORDER BY key",
        (len(save_settle.RESULT) + 1, f"{save_settle.RESULT}*"),
    ).fetchall():
        if not order.since_ms <= int(token[:12], 16) < order.until_ms or outcomes.get(token) != save_settle.SAVED:
            continue
        result = json.loads(value)
        reply = result.get("terminal", result)
        wrote = {path for intent in result.get("intents", ()) for path in intent.get("wrote", ())} or {reply.get("path")} - {None}
        pages |= wrote
        try:
            lines = [json.loads(line) for line in (Path(order.journals) / f"{token}.jsonl").read_text("utf-8").splitlines()]
            # An attempt that saved nothing may have left its lines before those of the one that saved.
            begun = max(number for number, line in enumerate(lines) if "command" in line)
        except FileNotFoundError:
            unread["journal_missing"] += 1
            continue
        except (OSError, ValueError):
            unread["journal_unreadable"] += 1
            continue
        found.append(Save(token, str(lines[begun]["command"]), reply, frozenset(wrote), {
            line["path"]: (line["revision"], hashlib.sha256(line["body"].encode()).hexdigest()) for line in lines[begun + 1:]
        }))
    return found, unread, pages


def _revision(conn: sqlite3.Connection, save: Save) -> int | None:
    """The revision of ``save``, or None when its pages do not agree on one.

    Each page that it replaced has its next audit row there. A page that it created has there its first row since it
    was last deleted before the save began, if it ever was.
    """
    began = int(save.token[:12], 16) // 1000
    after = set()
    for path in save.wrote | save.replaced.keys():
        if path in save.replaced:
            earlier = save.replaced[path][0]
        else:
            (earlier,) = conn.execute(
                "SELECT coalesce(max(revision), 0) FROM store_audit "
                "WHERE path = ? AND sha256 IS NULL AND unixepoch(at) <= ?", (path, began)).fetchone()
        after.add(conn.execute(
            "SELECT min(revision) FROM store_audit WHERE path = ? AND revision > ?", (path, earlier)).fetchone()[0])
    return after.pop() if len(after) == 1 else None


def _own_pages(conn: sqlite3.Connection, order: Order, besides: Iterable[str]) -> list[str]:
    """The newest pages of the window that only Python wrote and that stand as it wrote them."""
    return [path for (path,) in conn.execute(
        "SELECT a.path FROM store_audit AS a JOIN store_pages AS p ON p.path = a.path AND p.revision = a.revision "
        "WHERE unixepoch(a.at) * 1000 BETWEEN ? AND ? AND a.path NOT IN (SELECT value FROM json_each(?)) "
        "ORDER BY a.seq DESC LIMIT ?",
        (order.since_ms, order.until_ms, json.dumps(sorted(besides)), order.own_pages),
    )]


def _spread(due: Mapping[str, list[tuple[str, str]]]) -> Iterator[tuple[str, str, str]]:
    """Every page that is due, one command after the other, and the pages of a command in an order that no save sets."""
    def scattered(page: tuple[str, str]) -> bytes:
        return hashlib.sha256("\0".join(page).encode()).digest()

    ordered = [[(command, *page) for page in sorted(pages, key=scattered)] for command, pages in sorted(due.items())]
    return (page for page in joined.from_iterable(zip_longest(*ordered)) if page is not None)


# --- the text ---------------------------------------------------------------------------------


def _hashes(value: Any) -> Iterator[str]:
    """Each `after_hash` that a reply states."""
    if isinstance(value, dict):
        yield from (each for key, each in value.items() if key == "after_hash" and isinstance(each, str))
    if isinstance(value, (dict, list)):
        for each in value.values() if isinstance(value, dict) else value:
            yield from _hashes(each)


def _text(
    conn: sqlite3.Connection, save: Save, revision: int, bodies: Mapping[tuple[str, int], str],
) -> Iterator[dict[str, Any]]:
    """Whether each page of ``save`` holds what the save committed, which its audit rows and its reply both state."""
    audited = dict(conn.execute("SELECT path, sha256 FROM store_audit WHERE revision = ?", (revision,)))
    for path in sorted(save.wrote - audited.keys()):
        yield {"page": path, "classes": [stored_rows.UNPROVED]}
    for path, sha256 in sorted(audited.items()):
        said = _hashes(save.reply) if path == save.reply.get("path") else ()
        classes = [stored_rows.UNPROVED] if any(each != sha256 for each in said) else []
        rows, columns = stored_rows.read(conn, STORE, {
            "store_pages": [(path,)],
            "store_audit": conn.execute("SELECT seq FROM store_audit WHERE path = ? AND revision = ?", (path, revision)).fetchall(),
        })
        twin = Twin(columns, rows, dict.fromkeys(rows))
        page = Address(STORE, "store_pages", (path,))
        if twin.named(page, rows.get(page)).get("revision") == revision:
            yield {"page": path, "classes": classes + [diff.cls for diff in stored_rows.unproved(twin, save.reply, claims=False)],
                   "stands": True}
        elif (later := bodies.get((path, revision))) is not None:
            # The next save of the core on this page kept the bytes that this one had written.
            yield {"page": path, "classes": classes if later == sha256 else [stored_rows.UNPROVED], "stands": False}
        elif conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
            yield {"page": path, "unchecked": "changed_since", "stands": False}
        else:
            # The page is gone or shows another text, and no commit says that it did that.
            yield {"page": path, "classes": [*classes, stored_rows.UNPROVED]}


# --- the rows ---------------------------------------------------------------------------------

#: What deriving an unchanged page again moves by itself, beside the values that two saves of one request may differ in.
AGAIN: dict[Field, Declared] = {
    **DECLARED,
    Field(STORE, "graph_meta", "generation", "value"): Declared("counts how often graph rows were written", True),
    Field(STORE, "graph_meta", "unit_links_generation", "value"): Declared("a copy of graph_meta.generation", True),
}


class Again:
    """Derives stored pages again, each in a transaction that rolls back, and compares the rows that this writes."""

    def __init__(self, conn: sqlite3.Connection, root: Path) -> None:
        self._conn, self._root = conn, root
        self._touched: defaultdict[str, set[tuple[Any, ...]]] = defaultdict(set)
        conn.create_function(stored_rows.REPORT, -1, lambda table, *key: self._touched[table].add(key))
        for statement in list(stored_rows.trigger_statements(conn)):
            conn.execute(statement)
        (revision,) = conn.execute("SELECT revision FROM store_mode").fetchone()
        self._before = read.vault_triple(conn, revision)
        # The names of every page, read once: no page's own derivation is kept, so they stand for all.
        self._names = self._derive([])[0]

    def _derive(self, pages: list[str]) -> tuple[Any, Any]:
        names = getattr(self, "_names", None)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            delta = derive.rederive_pages(self._conn, self._root, pages, before=self._before, catalogue=names)
            return delta.catalogue, stored_rows.read(self._conn, STORE, self._touched)
        finally:
            self._conn.execute("ROLLBACK")

    def page(self, path: str) -> Verdict:
        """How the stored rows (the candidate's) differ from the ones that Python derives now."""
        self._touched.clear()
        _names, (derived, columns) = self._derive([path])
        stored, _columns = stored_rows.read(self._conn, STORE, self._touched)
        self._keep_time_of_save(path, derived, stored, columns)
        ours, theirs = (Twin(columns, rows, dict.fromkeys(rows), AGAIN) for rows in (derived, stored))
        verdict = Verdict()
        for address in dict.fromkeys((*derived, *stored)):
            stored_rows.row_diffs(ours, theirs, address, verdict)
        return verdict

    def _keep_time_of_save(self, path: str, derived: stored_rows.Rows, stored: stored_rows.Rows, columns: Columns) -> None:
        """Give the derived page the stored one's time, where the projector has overwritten the time of the save.

        The page's row keeps the time that its commit gave it. Once the projector has written the file, it puts the file's
        own time into the stored page, and nothing says the first one any more. So the row is only asked to be no later
        than the file; `benchmarks/write_conformance` compares the time itself, on a clock that both writers share.
        """
        address = Address(STORE, "pages", (path,))
        if address not in derived or address not in stored:
            return  # a file of the review state, for one, has no such row
        at = columns[STORE, "pages"].index("mtime_ns")
        # A file with a block of relationships has a hash of its own, and may be a later export than the one that gave the time.
        file = self._conn.execute(
            "SELECT p.mtime_ns FROM store_manifest AS m JOIN store_pages AS p USING (path, revision) "
            "WHERE path = ? AND coalesce(m.canonical_sha256, m.sha256) = p.sha256 AND m.mtime_ns >= p.mtime_ns", (path,)).fetchone()
        if file and stored[address][at] < file[0]:
            derived[address] = (*derived[address][:at], stored[address][at], *derived[address][at + 1:])


class Rows:
    """Judges the saves of collection rows, which write no page."""

    def __init__(self, conn: sqlite3.Connection, root: Path) -> None:
        self._conn, self._root, self._proofs = conn, root, history.PrefixProofs()
        self._proved = functools.cache(self._collection)

    def _collection(self, collection_id: str) -> bool:
        try:
            history.verify(self._conn, collection_id, proofs=self._proofs)
        except chain.StoreChainError:
            return False
        return True

    def save(self, save: Save) -> list[str]:
        """How the stored history, version and row differ from the receipt and the reply of ``save``."""
        leaf = save.reply.get("leaf_result") or {}
        stored = self._conn.execute(
            "SELECT e.row_id, t.collection_id, e.item_key, e.version_before, e.hash_before, e.version_after, e.hash_after "
            "FROM txns AS t JOIN audit_effects AS e USING (txn_id) WHERE t.transition_id = ?", (leaf.get("audit_correlation"),)).fetchone()
        if stored is None or not self._proved(stored[1]):
            return [stored_rows.UNPROVED]
        row, *named, before, hash_before, after, hash_after = stored
        # A row that was taken back has no version after the save, and the reply names the one that it ended.
        said, version = ("before", (before, hash_before)) if after is None else ("after", (after, hash_after))
        is_told = leaf.get(f"{said}_item_hash") == tokens.item_version(*named, *version)
        return self._standing(row) if is_told else [stored_rows.UNPROVED]

    def _standing(self, row: int) -> list[str]:
        """The tables whose entry for the row is not the one that Python makes of its newest version.

        The counts of a cursor are not judged: nothing in the store says how many writes they counted.
        """
        newest = self._conn.execute(
            "SELECT i.retracted_txn, i.collection_id, i.row_version, c.manifest_path, m.manifest_text FROM item_rows AS i "
            "JOIN collections AS c USING (collection_id) JOIN collection_manifests AS m USING (collection_id, manifest_version) "
            "WHERE i.row_id = ?", (row,)).fetchone()
        if newest is None:
            return ["items"]
        retracted, collection_id, version, path, text = newest
        if retracted is not None:
            tables = {"items": typed_storage.require_layout(self._conn, collection_id).current_relation, "item_dates": "item_dates"}
            present = {name for name, table in tables.items() if self._conn.execute(  # noqa: S608 - the layout names its own table
                f"SELECT 1 FROM {table} WHERE row_id = ?", (row,)).fetchone()}
            # A row that was taken back has its own entry in the history. One that only reads so is lost to its owner.
            if self._conn.execute("SELECT 1 FROM audit_effects WHERE row_id = ? AND txn_id = ? AND effect = 'retract'",
                                  (row, retracted)).fetchone() is None:
                present.add("items")
            return [name for name in tables if name in present]
        manifest = collections.parse_manifest_bytes(
            self._root, path, text.encode(), planning_values=PlanningValues(self._root, server_side=True))
        values = typed_storage.version_values(self._conn, row, version)[0]
        try:
            current = typed_storage.canonical_json(typed_storage.item_values(self._conn, row))
        except typed_storage.TypedStorageError:
            current = None

        def dates() -> list[tuple[Any, ...]]:
            return [tuple(entry) for entry in self._conn.execute("SELECT * FROM item_dates WHERE row_id = ?", (row,))]

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            held = dates()
            date_index.maintain(self._conn, manifest, row, values)
            made = dates()
        finally:
            self._conn.execute("ROLLBACK")
        return [*(["items"] if current != typed_storage.canonical_json(values) else []), *(["item_dates"] if held != made else [])]


# --- the audit --------------------------------------------------------------------------------


def _chain(conn: sqlite3.Connection, order: Order) -> dict[str, Any]:
    """Prove the receipts since the last audit's head. A store without that head was put back or rewritten since."""
    kept = conn.execute("SELECT 1 FROM txns WHERE commit_seq = ? AND store_head_hash = ?",
                        (order.base_seq, order.base_head)).fetchone()
    known = order.base_seq == 0 or kept is not None
    try:
        seq, head = chain.verify_store_chain_range(conn, *((order.base_seq, order.base_head) if known else (0, None)))
    except chain.StoreChainError as error:
        return {"chain": "broken", "at": error.commit_seq}
    return {"chain": "proved" if known else "rewritten", "seq": seq, "head": head}


def audit(order: Order, *, clock: Any = time.monotonic) -> Iterator[dict[str, Any]]:
    """Judge the window on the copy of the store, which stands at this state root's own store path."""
    ends = clock() + order.seconds
    with connection.staging_store(Path(order.store)) as conn:
        saves, unread, pages = _saves(conn, order)
        yield {"saves": Counter(save.command for save in saves), "unread": unread}
        yield _chain(conn, order)
        bodies = {(path, revision): sha256 for save in saves for path, (revision, sha256) in save.replaced.items()}
        due: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        rows = Rows(conn, Path(order.vault))
        for save in saves:
            if not save.wrote and not save.replaced:
                yield {"rows": save.command, "token": save.token, "page": None, "classes": rows.save(save)}
                continue
            revision = _revision(conn, save)
            if revision is None:
                # The journal says which pages the save was about to replace, and the store has no one save that did.
                yield {"text": save.command, "token": save.token, "page": None, "classes": [stored_rows.UNPROVED]}
                continue
            for line in _text(conn, save, revision, bodies):
                stands = line.pop("stands", None)
                yield {"text": save.command, "token": save.token, **line}
                if stands:
                    due[save.command].append((save.token, line["page"]))
                elif stands is False:
                    # The rows of a page follow its present bytes, which a later save wrote.
                    yield {"rows": save.command, "token": save.token, "page": line["page"], "unchecked": "changed_since"}
        due[PYTHON] = [("", path) for path in _own_pages(conn, order, pages)]
        yield {"due": {command: len(pages) for command, pages in due.items()}}
        waiting = derivation.pending_paths(conn, [page for pages in due.values() for _token, page in pages])
        again = None
        for command, token, page in islice(_spread(due), order.pages):
            line = {"rows": command, "token": token, "page": page}
            if clock() >= ends:
                break
            if page in waiting:
                yield {**line, "unchecked": "not_derived_yet"}
                continue
            again = again or Again(conn, Path(order.vault))
            yield {**line, "classes": [diff.cls for diff in again.page(page).diffs]}
    yield {"end": True}


def main() -> int:
    order = Order(**json.loads(sys.stdin.readline()))
    # Best effort, Linux only: the kernel then ends this process before the service, whose memory it must never cost.
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000", encoding="ascii")
    runtime_resources.lower_background_priority()
    if os.name == "posix":
        media_brakes.cap_data_segment(MEMORY_BYTES)
    if connection.store_path(Path(order.vault)) != Path(order.store):
        raise RuntimeError("the state root of this process does not hold the copy that it is asked to audit")
    layout.bind(Path(order.vault))  # else each page would be derived as one of a vault with a knowledge folder
    try:
        # The owner's own process: without a principal, a derivation would read as the most restricted caller does.
        with library_scope():
            for line in audit(order):
                print(json.dumps(line), flush=True)
    except MemoryError:
        print(json.dumps({"stopped": "memory"}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
