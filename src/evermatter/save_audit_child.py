"""The save audit's process: judge what the save core wrote, on a private copy of the store.

The service copies the store and starts this process with a scratch state root that holds only that copy, so nothing
here can reach the live store. For the check of saves right after their commit (`check`) the state root has a link to the
live store instead, and this process then opens no database for writing (`_refuse_writers`). It reads one JSON order from
standard input and writes one JSON object per line:

- `store`: whether the store is the one that the last audit saw, or grew from it, and how many journals beside it have no
  outcome in it (`save_audit_kept.age`, `save_audit_saves.unanswered`). `lost_save` names some of them.
- `waits`: the saves that this audit takes on, and `read`: one of them that it has judged.
- `saves`: these saves by command. `unread_save`: one that cannot be read, or whose journal cannot, and why.
  `saves_by_python`: how many Python made after the core had been asked for them. Their pages are Python's own.
- `chain`: whether each receipt of the records since the last audit derives from the one before it.
- `text`: whether a page's stored bytes are the ones that its save committed, and whether the history has the text that the
  save replaced.
- `asked`: how the text or the row that a save left differs from what its request asked for, by the rules that are exact, and
  which part of the request no rule settles (`save_audit_asked`).
- `kept`: whether a page or a row that a save of the last week names still matches its newest history.
- `due`: how many pages of each command stand as it wrote them, so that the service can count those that a stopped
  audit did not reach.
- `scope_basis`: why no page's scope set can be judged (`save_audit_scopes`), or null.
- `limit`: the pages had used the time that they may take, so the others wait.
- `rows`: how a page's stored rows differ from the ones that Python derives now from the same bytes, and which of their
  columns this could not judge. `save_audit.NOT_COMPARED` names the ones that no audit can. Each page is derived in a
  transaction of its own that rolls back, so it is judged alone. For a save of a collection's row, which
  writes no page: whether the entry that it made follows from the one before it, by Python's own rules, whether the reply
  names the version that is stored, and whether the current row, its dates, its natural key and its access marks are the
  ones that Python makes of its newest version. A save after a damaged entry is not judged (`history_damaged_before`).
- `damaged_at`: the place in the store's chain of an entry that does not hold and that no judged save made. It is damage of
  the store, and no command is blamed for it.
- `stopped`: the time ran out, or the memory. `end`: the audit reached its end.

A check says only `waits`, `read`, `unread_save`, `text`, `rows`, `asked`, `at`, `unmade`, `failed`, `stopped` and `end`. Its
`rows` of a page speak of the scope set alone. `unmade` names the save of a `page` whose scope set has yet to be made, and a check
says nothing of a page while the policy cannot be read. `at` names the save of the page
that it looks at next, so that the service knows at which one this process ended. `failed` names a save at which a rule raised, and
has one of the other lines on that save in `line`. Such a save has no `read`. The `error` of a line is the kind and the place of
what the rule raised, for the log. `operation` names what the save counts for (`save_audit.operation_of`), on each line about a
request or a difference.

A page that could not be judged says why, and never counts as equal. No line carries text of a page.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing
from itertools import chain as joined
from itertools import islice, zip_longest
from pathlib import Path
from typing import Any

from . import (
    compiled_history,
    kbdir,
    layout,
    media_brakes,
    registry_history,
    runtime_resources,
    save_audit_asked,
    save_audit_kept,
    save_audit_places,
    save_audit_saves,
    save_audit_scopes,
    stored_rows,
)
from . import structured_collections as collections
from .collection_store import (
    chain,
    connection,
    date_index,
    governance,
    history,
    tokens,
    typed_storage,
)
from .governance.principal import library_scope
from .planning_values import PlanningValues
from .reply_judge import Diff
from .save_audit import (
    AGE_PUT_BACK,
    ANOTHER_RELEASE,
    JUDGE_FAILED,
    LOST_NAMED,
    MEMORY_BYTES,
    NO_JOURNAL,
    PYTHON,
    Order,
    raised_at,
)
from .save_audit_saves import Save
from .stored_rows import DECLARED, STORE, Address, Declared, Field, Twin, Verdict
from .vault_store import canonicity, derivation, derive, path_keys, read, sensitivity_lineage, write
from .vault_store.write import BEGINS_A_LIFE, ENDS_A_LIFE

#: How long after its first look a check looks again at a save that seemed wrong. A save in between has ended by then.
LOOK_AGAIN_SECONDS = 2.0
#: Why a save of a row is not judged: the history of its collection, or the store's chain, was damaged before it.
DAMAGED_BEFORE = "history_damaged_before"
#: How many other pages of a wrong save a check names.
BESIDE_NAMED = 20

# --- which pages ------------------------------------------------------------------------------


def _revision(conn: sqlite3.Connection, save: Save) -> int | None:
    """The revision of ``save``, or None when its pages do not agree on one.

    Each page that it replaced has its next audit row there, and that is the revision that its result states. Where the
    result states none, a page that it created has there its first row since its path was last left before the save began.
    """
    if save.revision is not None:
        # The row of a flipped original is no change of its page (`write.SUPERSEDED_ORIGIN_REASON`).
        follows = all(conn.execute(
            f"SELECT min(revision) FROM store_audit WHERE path = ? AND revision > ? AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE})",  # noqa: S608
            (path, earlier)).fetchone()[0] == save.revision for path, (earlier, _sha256) in save.replaced.items())
        return save.revision if follows else None
    began = int(save.token[:12], 16) // 1000
    after = set()
    for path in save.wrote | save.replaced.keys():
        if path in save.replaced:
            earlier = save.replaced[path][0]
        else:
            (earlier,) = conn.execute(
                f"SELECT coalesce(max(revision), 0) FROM store_audit WHERE path = ? AND {ENDS_A_LIFE} AND unixepoch(at) <= ?",  # noqa: S608
                (path, began)).fetchone()
        after.add(conn.execute(
            "SELECT min(revision) FROM store_audit WHERE path = ? AND revision > ?", (path, earlier)).fetchone()[0])
    return after.pop() if len(after) == 1 else None


def _is_from(save: Save, page: str, stands: int, revision: int | None) -> bool:
    """Whether a page that ``stands`` at a revision is as ``save`` left it, whose commit had ``revision``. A page of which it
    changed the relations alone keeps the revision that it had."""
    return stands == revision or page in save.kept and revision is not None and stands < revision


def _own_pages(conn: sqlite3.Connection, order: Order, saves: Iterable[Save]) -> list[str]:
    """The newest pages of the window that only Python wrote and that stand as it wrote them.

    A page at the revision of a core save is the core's, also when that save did not name it: it must not vouch for the core.
    """
    pages = sorted({path for save in saves for path in save.named | save.replaced.keys() | save.kept.keys()})
    revisions = sorted({save.revision for save in saves if save.revision is not None and save.has_pages})
    return [path for (path,) in conn.execute(
        "SELECT a.path FROM store_audit AS a JOIN store_pages AS p ON p.path = a.path AND p.revision = a.revision "
        "WHERE unixepoch(a.at) * 1000 BETWEEN ? AND ? AND a.path NOT IN (SELECT value FROM json_each(?)) "
        "AND a.revision NOT IN (SELECT value FROM json_each(?)) "
        "ORDER BY a.seq DESC LIMIT ?",
        (order.since_ms, order.until_ms, json.dumps(pages), json.dumps(revisions), order.own_pages),
    )]


def _spread(due: Mapping[str, list[tuple[str, str]]]) -> Iterator[tuple[str, str, str]]:
    """Every page that is due, one command after the other, and the pages of a command in an order that no save sets."""
    def scattered(page: tuple[str, str]) -> bytes:
        return hashlib.sha256("\0".join(page).encode()).digest()

    ordered = [[(command, *page) for page in sorted(pages, key=scattered)] for command, pages in sorted(due.items())]
    return (page for page in joined.from_iterable(zip_longest(*ordered)) if page is not None)


# --- the text ---------------------------------------------------------------------------------


#: The hash of each page in the trail of the store, by revision. No index leads from a revision to its rows, so the rows of
#: all the window's saves are read in one pass.
Trail = dict[int, dict[str, str]]


def _trail(conn: sqlite3.Connection, saves: Iterable[Save]) -> Trail:
    trail: Trail = {save.revision: {} for save in saves if save.revision is not None}
    if trail:
        for revision, path, sha256 in conn.execute("SELECT revision, path, sha256 FROM store_audit WHERE path IS NOT NULL"):
            if revision in trail:
                trail[revision][path] = sha256
    return trail


def _text(
    conn: sqlite3.Connection, save: Save, revision: int, bodies: Mapping[tuple[str, int], str], trail: Trail,
) -> Iterator[dict[str, Any]]:
    """Whether each page of ``save`` holds what the save committed, which its audit rows and its reply both state."""
    audited = dict(trail[revision] if revision in trail else
                   conn.execute("SELECT path, sha256 FROM store_audit WHERE revision = ?", (revision,)))
    originals = save.originals
    if save.command == NO_JOURNAL:
        # Only the journal names the files of a save. Without it the page beside a file does, and the store's hash is judged.
        originals = {path: sha256 for path, sha256 in audited.items() if path not in save.wrote and f"{path}.md" in save.wrote}
    for path in sorted((save.named | originals.keys()) - audited.keys()):
        yield {"page": path, "classes": [stored_rows.UNPROVED]}
    for path, held in sorted(save.kept.items()):
        yield _unwritten(conn, revision, path, held) if path not in audited else {"page": path, "classes": [stored_rows.UNPROVED]}
    came = {new: old for old, new in save.moved}
    for path in sorted(originals.keys() & audited.keys()):
        # A file has no page row and no derived ones. The store keeps its hash, which the save's audit row states too.
        sha256 = originals[path]
        stored = conn.execute("SELECT sha256, revision FROM store_binaries WHERE path = ?", (path,)).fetchone()
        if stored is not None and stored[1] == revision:
            yield {"page": path, "classes": [] if (stored[0], audited[path]) == (sha256, sha256) else [stored_rows.UNPROVED]}
        else:
            yield {"page": path, "unchecked": "changed_since"}
        del audited[path]
    for path, sha256 in sorted(audited.items()):
        if path == save.beside or path in dict(save.moved):
            yield _left(conn, save, revision, path, sha256)
            continue
        said = save.said if path == save.path else ()
        classes = [stored_rows.UNPROVED] if any(each != sha256 for each in said) else []
        rows, columns = stored_rows.read(conn, STORE, {
            "store_pages": [(path,)],
            "store_audit": conn.execute("SELECT seq FROM store_audit WHERE path = ? AND revision = ?", (path, revision)).fetchall(),
        })
        twin = Twin(columns, rows, dict.fromkeys(rows))
        entries = [twin.named(address, row) for address, row in rows.items() if address.table == "store_audit"]
        right = ("move" if path in came else "write", write.Origin.GOVERNED, came.get(path))
        if any((entry["operation"], entry["origin"], entry["from_path"]) != right for entry in entries):
            classes.append("store_audit.origin:value")
        page = Address(STORE, "store_pages", (path,))
        if twin.named(page, rows.get(page)).get("revision") == revision:
            yield {"page": path, "classes": classes + [diff.cls for diff in stored_rows.unproved(twin, {}, claims=False)],
                   "stands": True}
            if (changed := _unkept(conn, save, path)) is not None:
                yield {"page": changed, "classes": [save_audit_saves.EARLIER_UNKEPT]}
        elif (later := bodies.get((path, revision))) is not None:
            # The next save of the core on this page kept the bytes that this one had written.
            yield {"page": path, "classes": classes if later == sha256 else [stored_rows.UNPROVED], "stands": False}
        elif conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
            yield {"page": path, "unchecked": "changed_since", "stands": False}
        else:
            # The page is gone or shows another text, and no commit says that it did that.
            yield {"page": path, "classes": [*classes, stored_rows.UNPROVED]}


def _unwritten(conn: sqlite3.Connection, revision: int, path: str, held: tuple[int, str] | None) -> dict[str, Any]:
    """Whether the page at ``path``, of which the save of ``revision`` changed the relations alone, stands as it was ``held``
    before. Its rows follow the relations, so they are derived again like those of a page that was written."""
    if held is None:
        return {"page": path, "unchecked": "no_request"}
    if conn.execute("SELECT revision, sha256 FROM store_pages WHERE path = ?", (path,)).fetchone() == held:
        return {"page": path, "classes": [], "stands": True}
    if conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
        return {"page": path, "unchecked": "changed_since", "stands": False}
    return {"page": path, "classes": [stored_rows.UNPROVED]}


def _unkept(conn: sqlite3.Connection, save: Save, path: str) -> str | None:
    """The page whose earlier text is missing in the entry of the history that ``save`` made at ``path``: an entry of a page, or
    the earlier version of a registry. None where the entry is right, or is none, or no journal says what the save replaced.

    The journal names each text that the save replaced, and the trail of the store has its hash.
    """
    of = next((page for page in save.replaced if page.endswith(".yaml")), None)
    is_version = of is not None and path.startswith(kbdir.managed_join("_Schema/history/"))
    if save.command == NO_JOURNAL or not (is_version or path.startswith(f"{compiled_history.history_root()}/")):
        return None
    (body,) = conn.execute("SELECT CAST(body AS BLOB) FROM store_pages WHERE path = ?", (path,)).fetchone()
    try:
        if is_version:
            kept = {hashlib.sha256(registry_history._split(body.decode("utf-8"))[1].encode()).hexdigest()}
        else:
            entry = json.loads(body)
            of, kept = str(entry["path"]), {entry["before_hash"], hashlib.sha256(entry["prior"]["source"].encode()).hexdigest()}
        revision, replaced = save.replaced[of]
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return of if of in save.replaced else save.path
    trail = conn.execute("SELECT sha256 FROM store_audit WHERE path = ? AND revision = ? ORDER BY seq DESC", (of, revision)).fetchone()
    return None if kept == {trail[0] if trail else replaced} else of


def _left(conn: sqlite3.Connection, save: Save, revision: int, path: str, sha256: str) -> dict[str, Any]:
    """Whether the path that a moved page left is free, and whether the file beside a page in the bin is recorded, or gone
    with the page that came back."""
    is_file = path == save.beside
    comes = is_file and save.binned
    trail = conn.execute("SELECT operation, origin FROM store_audit WHERE path = ? AND revision = ?", (path, revision)).fetchall()
    right = ("delete" if is_file and not comes else "move", write.Origin.GOVERNED)
    classes = ["store_audit.origin:value"] if any(entry != right for entry in trail) else []
    if conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
        return {"page": path, "classes": classes} if classes else {"page": path, "unchecked": "changed_since"}
    held = [row for table in ("store_pages", "store_binaries")
            for row in conn.execute(f"SELECT '{table}', revision, sha256 FROM {table} WHERE path = ?", (path,))]  # noqa: S608
    if held != ([("store_binaries", revision, sha256)] if comes else []):
        classes.append(stored_rows.UNPROVED)
    return {"page": path, "classes": classes}


# --- the rows ---------------------------------------------------------------------------------

#: The time of a page. After a save the projector puts the time of the page's file on the stored page, which is later than
#: the save when it wrote the file, and earlier when the save repeated the file's bytes. The row that was derived in the save
#: keeps the time of the save, and nothing in the store says that one any more. Python's own pages differ in it too, so the
#: audit counts it and judges it for no writer. `benchmarks/write_conformance` compares it, on a clock that both writers share.
TIME = Field(STORE, "pages", "*", "mtime_ns")

#: What deriving an unchanged page again moves by itself, beside the values that two saves of one request may differ in.
AGAIN: dict[Field, Declared] = {
    **DECLARED,
    Field(STORE, "graph_meta", "generation", "value"): Declared("counts how often graph rows were written", True),
    Field(STORE, "graph_meta", "unit_links_generation", "value"): Declared("a copy of graph_meta.generation", True),
    TIME: Declared("the projector puts the time of the file on the stored page after the save", False),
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

    def _derive(self, pages: list[str]) -> tuple[Any, Any, list[str]]:
        names = getattr(self, "_names", None)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            owed = set(self._owed())
            unjudged = [column for path in pages for column in self._store(path)]
            older = {path: places for path in pages if (places := save_audit_places.older(self._conn, path))}
            delta = derive.rederive_pages(
                self._conn, self._root, pages, before=self._before, catalogue=names, include_lineage=not older)
            for path, places in older.items():
                save_audit_places.derive_claims(self._conn, self._root, path, places)
            # The links of a page are written anew, so each file that it links owes its classes again. After a save the
            # store thread settles that. What was owed before is owed in the stored rows too, and stays.
            sensitivity_lineage._derive_binaries(self._conn, [path for path in self._owed() if path not in owed])
            return delta.catalogue, stored_rows.read(self._conn, STORE, self._touched), unjudged
        finally:
            self._conn.execute("ROLLBACK")

    def _store(self, path: str) -> Iterator[str]:
        """Write what the commit of a page stored beside its bytes again, as `write._put_page` does.

        It yields the columns for which neither the bytes nor the trail of the store give a value. They keep the stored one.
        """
        conn = self._conn
        body, revision = conn.execute("SELECT body, revision FROM store_pages WHERE path = ?", (path,)).fetchone()
        sha256 = hashlib.sha256(body).hexdigest()
        conn.execute("UPDATE store_pages SET sha256 = ?, size = ?, frontmatter_json = ? WHERE path = ?",
                     (sha256, len(body), write.frontmatter_json(body), path))
        path_keys.record(conn, pages=[path], binaries=(), removed=[path])
        if not canonicity.present(conn):
            yield canonicity.TABLE
            return
        stored, superseded = conn.execute(
            f"SELECT origin, superseded_revision FROM {canonicity.TABLE} WHERE path = ?", (path,)).fetchone()  # noqa: S608
        # A store that opens fills in a row that a commit left out, as of an unknown origin. The trail knows the origin.
        said = conn.execute(
            "SELECT origin FROM store_audit WHERE path = ? AND revision = ? AND sha256 = ? AND operation IN ('write', 'import') "
            "AND reason IS NOT ? ORDER BY seq DESC LIMIT 1", (path, revision, sha256, write.SUPERSEDED_ORIGIN_REASON)).fetchone()
        if said is None:  # a migration or a move brought the page here
            yield f"{canonicity.TABLE}.origin"
        origin = stored if said is None else said[0]
        # A page that turned out to be a copy of another took the revision of the commit that found it.
        canonicity.record_page(conn, path, sha256, len(body), max(revision, superseded or 0), origin=origin)
        says = canonicity.custody_for_page(conn, path, default_origin=origin).derivation
        if conn.execute(f"SELECT derivation FROM {canonicity.TABLE} WHERE path = ?", (path,)).fetchone() != (says,):  # noqa: S608
            yield f"{canonicity.TABLE}.derivation"  # what the page is a copy of, which its text does not say

    def _file(self, path: str, verdict: Verdict) -> Iterator[str]:
        """Judge the row that says which text the file of the page holds. It yields the columns that it cannot judge."""
        (waits,) = self._conn.execute(
            "SELECT EXISTS (SELECT 1 FROM store_projection_queue WHERE path = ?) OR EXISTS (SELECT 1 FROM store_held WHERE path = ?)",
            (path, path)).fetchone()
        if waits:
            yield "store_manifest"
            return
        row = self._conn.execute(
            "SELECT p.sha256, p.size, p.revision, coalesce(m.canonical_sha256, m.sha256), m.size, m.revision, m.canonical_sha256 "
            "FROM store_pages AS p LEFT JOIN store_manifest AS m USING (path) WHERE p.path = ?", (path,)).fetchone()
        if row[5] is None:
            verdict.diffs.append(Diff("store_manifest:missing", "no change of the page waits, and nothing says what its file holds"))
            return
        if row[6] is not None:  # the file shows the relations of the page too, so its own bytes are others
            yield "store_manifest.sha256"
            yield "store_manifest.size"
        verdict.diffs.extend(
            Diff(f"store_manifest.{column}:value", f"the page has {stored_rows.show(page)}, and its file {stored_rows.show(file)}")
            for column, page, file in zip(("sha256", "size", "revision"), row[:3], row[3:6], strict=True)
            if page != file and (column != "size" or row[6] is None))

    def _owed(self) -> list[str]:
        return sensitivity_lineage._binary_debt(self._conn, -1)  # no limit

    def _as_deleted(self, path: str, derived: stored_rows.Rows, stored: stored_rows.Rows, columns: stored_rows.Columns) -> list[str]:
        """Give each derived name that only the placement in the bin tells the `prior` that is stored for it."""
        table = "sensitivity_names"
        names = save_audit_places.deletion_names(self._conn, self._root, path)
        same = [address for address in derived.keys() & stored.keys() if address.table == table and address.key[0] in names]
        for address in same:
            at = columns[STORE, table].index("prior")
            derived[address] = (*derived[address][:at], stored[address][at], *derived[address][at + 1:])
        return [f"{table}.prior"] if same else []

    def page(self, path: str) -> tuple[Verdict, list[str]]:
        """How the stored rows (the candidate's) differ from the ones that Python makes now, and which columns that leaves out."""
        self._touched.clear()
        _names, (derived, columns), unjudged = self._derive([path])
        stored, _columns = stored_rows.read(self._conn, STORE, self._touched)
        unjudged += self._as_deleted(path, derived, stored, columns)
        # The mark of a page in the bin whose earlier name nobody can read. Without it in the store, the save still read the file
        # beside the page, which somebody lost or changed since.
        untold = Address(STORE, "store_meta", (sensitivity_lineage.UNTOLD + path,))
        if untold in derived and untold not in stored:
            del derived[untold]
            unjudged.append("store_meta.untold_name")
        ours, theirs = (Twin(columns, rows, dict.fromkeys(rows), AGAIN) for rows in (derived, stored))
        verdict = Verdict()
        for address in dict.fromkeys((*derived, *stored)):
            stored_rows.row_diffs(ours, theirs, address, verdict)
        if verdict.declared[TIME]:
            unjudged.append(f"{TIME.table}.{TIME.column}")
        return verdict, [*unjudged, *self._file(path, verdict)]


class Rows:
    """Judges the saves of collection rows, which write no page."""

    def __init__(self, conn: sqlite3.Connection, root: Path) -> None:
        self._conn, self._root = conn, root
        self.manifest = functools.cache(self._parsed)
        #: The collections of the judged saves, and the entries of the store's chain that a judged save is blamed for.
        self._collections: dict[str, None] = {}
        self._blamed: set[int] = set()

    def _history(self, txn: dict[str, Any]) -> dict[str, Any] | None:
        """What is wrong with the entry ``txn`` that a save made, or None. An entry that does not follow from the one before it
        is the save's own fault only where every older entry holds."""
        try:
            history.verify_link(self._conn, txn)
        except chain.StoreChainError:
            try:
                history.verify_before(self._conn, txn)
            except chain.StoreChainError as older:
                return {"unchecked": DAMAGED_BEFORE, "damaged_at": older.commit_seq}
            self._blamed.add(txn["commit_seq"])
            return {"classes": [stored_rows.UNPROVED]}
        return None

    def damaged(self) -> Iterator[dict[str, Any]]:
        """The collections of the judged saves whose history does not hold as a whole, at an entry that no judged save made."""
        proofs = history.PrefixProofs()
        for collection_id in self._collections:
            try:
                history.verify(self._conn, collection_id, proofs=proofs)
            except chain.StoreChainError as error:
                if error.commit_seq not in self._blamed:
                    yield {"damaged_at": error.commit_seq}

    def _parsed(self, path: str, text: str) -> Any:
        return collections.parse_manifest_bytes(
            self._root, path, text.encode(), planning_values=PlanningValues(self._root, server_side=True))

    def save(self, save: Save) -> dict[str, Any]:
        """How the entry, the version and the row that ``save`` made differ from its receipt and its reply, and what of the
        row is not judged."""
        leaf = save.leaf
        entry = self._conn.execute("SELECT * FROM txns WHERE transition_id = ?", (leaf.get("audit_correlation"),))
        txn = next((dict(zip((column[0] for column in entry.description), row, strict=True)) for row in entry), None)
        stored = None if txn is None else self._conn.execute(
            "SELECT row_id, ?, item_key, version_before, hash_before, version_after, hash_after FROM audit_effects WHERE txn_id = ?",
            (txn["collection_id"], txn["txn_id"])).fetchone()
        if stored is None:
            return {"classes": [stored_rows.UNPROVED]}
        self._collections[txn["collection_id"]] = None
        if (wrong := self._history(txn)) is not None:
            return wrong
        row, *named, before, hash_before, after, hash_after = stored
        # A row that was taken back has no version after the save, and the reply names the one that it ended.
        said, version = ("before", (before, hash_before)) if after is None else ("after", (after, hash_after))
        is_told = leaf.get(f"{said}_item_hash") == tokens.item_version(*named, *version)
        return self._standing(row) if is_told else {"classes": [stored_rows.UNPROVED]}

    def _standing(self, row: int) -> dict[str, list[str]]:
        """The tables, and the columns of the row, whose entry is not the one that Python makes of its newest version.

        The counts of a cursor are not judged: nothing in the store says how many writes they counted.
        """
        newest = self._conn.execute(
            "SELECT i.retracted_txn, i.collection_id, i.row_version, i.natural_key, i.governance_json, c.manifest_path, "
            "m.manifest_text, m.governance_json FROM item_rows AS i "
            "JOIN collections AS c USING (collection_id) JOIN collection_manifests AS m USING (collection_id, manifest_version) "
            "WHERE i.row_id = ?", (row,)).fetchone()
        if newest is None:
            return {"classes": ["items"]}
        retracted, collection_id, version, natural_key, marks, path, text, inherited = newest
        if retracted is not None:
            tables = {"items": typed_storage.require_layout(self._conn, collection_id).current_relation, "item_dates": "item_dates"}
            present = {name for name, table in tables.items() if self._conn.execute(  # noqa: S608 - the layout names its own table
                f"SELECT 1 FROM {table} WHERE row_id = ?", (row,)).fetchone()}
            # A row that was taken back has its own entry in the history. One that only reads so is lost to its owner.
            if self._conn.execute("SELECT 1 FROM audit_effects WHERE row_id = ? AND txn_id = ? AND effect = 'retract'",
                                  (row, retracted)).fetchone() is None:
                present.add("items")
            # A revision gives such a row only the marks of the collection, and does not make those of its own values anew.
            return {"classes": [*(name for name in tables if name in present),
                                *(["item_rows.natural_key"] if natural_key is not None else [])],
                    "unjudged": ["item_rows.governance_json"]}
        # An older version that stands again would be sound in itself: the newest entry of the history names the right one.
        last, written, was_inherited = self._conn.execute(
            "SELECT e.version_after, m.manifest_text, m.governance_json FROM audit_effects AS e JOIN txns AS t USING (txn_id) "
            "LEFT JOIN collection_manifests AS m ON m.collection_id = t.collection_id AND m.manifest_version = t.manifest_version_after "
            "WHERE e.row_id = ? AND e.version_after IS NOT NULL "
            "ORDER BY e.txn_id DESC, e.ordinal DESC LIMIT 1", (row,)).fetchone() or (None, None, None)
        if last != version:
            return {"classes": ["items"]}
        manifest = self.manifest(path, text)
        try:
            values = typed_storage.version_values(self._conn, row, version)[0]
        except typed_storage.TypedStorageError:
            return {"classes": ["items"]}
        try:
            current = typed_storage.canonical_json(typed_storage.item_values(self._conn, row))
        except typed_storage.TypedStorageError:
            current = None

        def dates(schema: str) -> list[tuple[Any, ...]]:
            return [tuple(entry) for entry in self._conn.execute(
                f"SELECT * FROM {schema}.item_dates WHERE row_id = ?", (row,))]  # noqa: S608 - one of two fixed names

        # Python makes the dates in a temporary table, which hides the stored one. So this works on a store that is only read.
        self._conn.execute("CREATE TEMP TABLE item_dates AS SELECT * FROM main.item_dates WHERE row_id = ?", (row,))
        try:
            date_index.maintain(self._conn, manifest, row, values)
            held, made = dates("main"), dates("temp")
        finally:
            self._conn.execute("DROP TABLE temp.item_dates")
        is_right = {
            "items": current == typed_storage.canonical_json(values), "item_dates": held == made,
            # The key by which Python finds the row again. No revision changes it.
            "item_rows.natural_key": natural_key == collections.complete_natural_key(self.manifest(path, written or text), values),
            # Another floor or project of the collection makes the marks anew, and then they are no work of the save.
            "item_rows.governance_json": None if was_inherited != inherited else marks == governance.row_metadata(
                manifest.schema, values, inherited)}
        return {"classes": [name for name, is_sound in is_right.items() if is_sound is False],
                "unjudged": [name for name, is_sound in is_right.items() if is_sound is None]}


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


def _guarded(line: dict[str, Any], judge: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """``line`` with what ``judge`` found. One thing that cannot be judged must not end the audit of the others."""
    try:
        return {**line, **judge()}
    except MemoryError:
        raise
    except Exception as error:  # noqa: BLE001 - counted under its own reason
        return {**line, "unchecked": JUDGE_FAILED, "error": raised_at(error)}


def _has_failed(line: dict[str, Any]) -> bool:
    """Whether a rule raised over what ``line`` is about."""
    return JUDGE_FAILED in (line.get("unchecked"), *line.get("unjudged", ()))


def _save(
    conn: sqlite3.Connection, save: Save, rows: Rows, bodies: Mapping[tuple[str, int], str], trail: Trail,
) -> Iterator[dict[str, Any]]:
    """The lines on one save of the window: its text, or its row."""
    if save.is_row:
        yield _guarded({"rows": save.command, "token": save.token, "page": None}, lambda: rows.save(save))
        return
    if not save.has_pages and save.path is not None:
        return
    line = {"text": save.command, "token": save.token}
    if save.revision is None and save.command == NO_JOURNAL:
        yield {**line, "page": None, "unchecked": "revision_unknown"}
        return
    revision = _revision(conn, save)
    if revision is None:
        # The journal says which pages the save was about to replace, and the store has no one save that did.
        yield {**line, "page": None, "classes": [stored_rows.UNPROVED]}
        return
    for found in _text(conn, save, revision, bodies, trail):
        stands = found.get("stands")
        yield {**line, **found}
        if stands is False:
            # The rows of a page follow its present bytes, which a later save wrote.
            yield {"rows": save.command, "token": save.token, "page": found["page"], "unchecked": "changed_since"}


def _judged(
    conn: sqlite3.Connection, order: Order, window: list[Save], due: Iterable[str], rows: Rows, late: Callable[[], bool],
) -> Iterator[tuple[Save, list[dict[str, Any]]]]:
    """Each save of the ``window`` whose token is ``due``, in that order, with the lines on its text or its row and on its
    request. The others of the window say what a due one had left before they replaced it."""
    bodies = {(path, revision): sha256 for save in window for path, (revision, sha256) in save.replaced.items()}
    trail = _trail(conn, window)
    asked = save_audit_asked.Asked(conn, order, window, rows.manifest, trail)
    saves = {save.token: save for save in window}
    for save in (saves[token] for token in due if token in saves):
        if late():
            return
        lines: list[dict[str, Any]] = []
        try:
            for line in _save(conn, save, rows, bodies, trail):
                lines.append(line)
        except MemoryError:
            raise
        except Exception as error:  # noqa: BLE001 - a check keeps the lines before it, and the daily audit ends as failed
            if not order.is_check:
                raise
            lines.append({"text": save.command, "token": save.token, "page": None, "unchecked": JUDGE_FAILED,
                          "error": raised_at(error)})
        yield save, [*lines, _guarded(
            {"asked": save.command, "token": save.token, "page": save.path},
            lambda save=save: asked.save(save, _revision(conn, save)))]


def _row_of(save: Save) -> str | None:
    """The reference of the collection's row that ``save`` names, by which its owner finds it."""
    collection, plan, key = (save.leaf.get(name) for name in ("collection_id", "plan_id", "item_key"))
    if not isinstance(collection, str) or not isinstance(plan or key, str):
        return None
    return collections.plan_ref(collection, plan) if plan else collections.record_ref(collection, key)


def _with_operations(judge: Callable[..., Iterator[dict[str, Any]]]) -> Callable[..., Iterator[dict[str, Any]]]:
    """``judge``, whose lines on a request and on a difference also name the operation that the save counts for."""
    @functools.wraps(judge)
    def named(order: Order, **options: Any) -> Iterator[dict[str, Any]]:
        operation = functools.lru_cache(maxsize=1024)(functools.partial(save_audit_saves.operation, order))
        with closing(judge(order, **options)) as lines:
            for line in lines:
                said = line.get("line", line)  # a line on a save at which a rule raised stands inside another one
                # Python's own pages have no token, and a kept row is compared with its history and not with a request.
                if said.get("token") and ("asked" in said or said.get("classes") and "kept" not in said):
                    said["operation"] = operation(said["token"])
                yield line
    return named


@_with_operations
def check(order: Order, *, clock: Any = time.monotonic) -> Iterator[dict[str, Any]]:
    """Judge the saves of `Order.first_saves` on the live store, right after their commit.

    One read transaction shows the store as it stands at one moment. What the rules read beside it, such as a file of the
    vault, can be newer, and a save that follows can change it just then. So a save that looks wrong is looked at once more a
    moment later, before any other save and in a new transaction, and only what that finds counts. The scope sets of the saved
    pages come last, with those of `Order.first_pages`: they decide who may read a page, and one can still wait for the store.

    A rule that raises is an error of the check at that save. The lines on it say so (`failed`), and the others are judged.
    """
    ends = clock() + order.seconds

    def late() -> bool:
        return clock() >= ends

    left, suspect, pages = [*order.first_saves], None, [*order.first_pages]
    failed: set[str] = set()
    with closing(connection.open_reader(Path(order.store), governed=False)) as conn:
        conn.execute("PRAGMA query_only=OFF")  # for the temporary tables of the rules. The store itself is open for reading only
        yield {"waits": [*left]}  # before any save is read, so that the service knows at which one this process ended
        while True:
            conn.execute("BEGIN")
            found = save_audit_saves.read(conn, order)
            whole = {save.token for save in found.window}
            for token in [token for token in left if token not in whole]:  # Python made it, or its outcome cannot be read
                yield from _unread(found, token)
                # A core that spoils its own outcome can spoil every save, and no rule could then judge one.
                yield from ({"text": save_audit_saves.command_of(order, token), "token": token, "page": None, "classes": [reason]}
                            for reason, unsettled in found.unsettled if unsettled == token)
                yield {"read": token}
                left.remove(token)
            again = None
            with closing(_looked_at(conn, order, found, left, late)) as looked_at:
                for save, lines in looked_at:
                    if save.token != suspect and any(line.get("classes") for line in lines):
                        again = save.token
                        break
                    said = [*lines, *_unread(found, save.token)]
                    if any(map(_has_failed, lines)):
                        failed.add(save.token)
                        yield from ({"failed": save.token, "line": line} for line in said)
                    else:
                        yield from said
                        yield {"read": save.token}
                    left.remove(save.token)
                    pages += [(save.command, save.token, line["page"]) for line in lines if line.get("stands")]
            conn.execute("ROLLBACK")
            if again is None:
                break
            suspect = again
            left = [again, *(token for token in left if token != again)]
            time.sleep(LOOK_AGAIN_SECONDS)
        saves = {save.token: save for save in found.window}
        for command, token, page in pages:
            if late():
                break
            yield {"at": token}
            line = {"rows": command, "token": token, "page": page}
            said = _guarded(line, lambda token=token, page=page: _scope_set(conn, order, saves.get(token), page))
            if said.get("classes"):
                time.sleep(LOOK_AGAIN_SECONDS)
                said = _guarded(line, lambda token=token, page=page: _scope_set(conn, order, saves.get(token), page))
            if said.get("is_unmade"):
                yield {"unmade": token, "page": page}
            elif "classes" in said or "unchecked" in said:
                yield {"failed": token, "line": said} if token in failed or _has_failed(said) else said
    yield {"stopped": "time"} if late() else {"end": True}


def _unread(found: save_audit_saves.Found, token: str) -> Iterator[dict[str, Any]]:
    """Why the save, or its journal, could not be read. It is said once, when the check is done with the save."""
    return ({"unread_save": reason, "token": token} for reason, unread in found.unread if unread == token)


def _scope_set(conn: sqlite3.Connection, order: Order, save: Save | None, page: str) -> dict[str, Any]:
    """How the scope set of a page that ``save`` wrote differs, in a transaction of its own. ``is_unmade`` while it has yet to be
    made, and nothing while the policy that it follows cannot be read."""
    conn.execute("BEGIN")
    try:
        stands = conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (page,)).fetchone()
        if stands is None or save is not None and not _is_from(save, page, stands[0], _revision(conn, save)):
            return {"unchecked": "changed_since"}
        is_last = save is None or save_audit_saves.made_ms(save.token) <= order.let_go_ms
        scopes = save_audit_scopes.Scopes(conn, Path(order.vault), Path(order.store))
        with scopes.deriving():
            classes, reason = scopes.page(page, stands[1], is_last=is_last)
        if reason:
            return {"is_unmade": True} if reason == save_audit_scopes.WAITS else {}
        # The store drops the result of a save after a week, and then nothing says whether the page is still that save's.
        return {"classes": classes} if save is not None else {"unchecked": "carried_expired"}
    finally:
        conn.execute("ROLLBACK")


def _looked_at(
    conn: sqlite3.Connection, order: Order, found: save_audit_saves.Found, due: Iterable[str], late: Callable[[], bool],
) -> Iterator[tuple[Save, list[dict[str, Any]]]]:
    """Each save that is ``due``, with every line that the check says of it."""
    due = [*due]
    unnamed: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in save_audit_kept.unnamed(conn, order, [save for save in found.window if save.token in due]):
        unnamed[line["token"]].append(line)
    for save, lines in _judged(conn, order, found.window, due, Rows(conn, Path(order.vault)), late):
        lines += unnamed[save.token]
        if save_audit_saves.made_ms(save.token) < order.release_ms:
            # Python of this release may make the tables of a row otherwise. The daily audit has pages of Python's to tell by.
            # And a request that a rule of this release cannot read is no fault of the save either.
            lines = [{"rows" if "rows" in line else "asked": save.command, "token": save.token, "page": None,
                      "unchecked": ANOTHER_RELEASE} if "rows" in line or "asked" in line and _has_failed(line) else line
                     for line in lines]
        for line in lines:
            if save.is_row:
                line["row"] = _row_of(save)
            elif "asked" in line and line.get("classes"):  # the fault can stand in any page of the save
                line["beside"] = sorted(save.wrote - {save.path})[:BESIDE_NAMED]
        yield save, lines


@_with_operations
def audit(order: Order, *, clock: Any = time.monotonic) -> Iterator[dict[str, Any]]:
    """Judge the window on the copy of the store, which stands at this state root's own store path."""
    ends = clock() + order.seconds

    def late() -> bool:
        return clock() >= ends

    with connection.staging_store(Path(order.store)) as conn:
        found = save_audit_saves.read(conn, order)
        age = save_audit_kept.age(conn, order)
        lost, silent, is_ahead = save_audit_saves.unanswered(order, found, age["revision"])
        if is_ahead:
            age |= {"store": AGE_PUT_BACK, "why": [*age["why"], "journal_ahead"]}
        yield {**age, "lost": len(lost)}
        # The window's saves stand first in line, so that the service knows them when this process is ended.
        yield {"waits": [save.token for save in found.window]}
        for reason, token in (*found.unsettled, *found.unread, *(("result_missing", token) for token in silent)):
            yield {"unread_save": reason, "token": token}
        for token in lost[:LOST_NAMED]:
            yield {"lost_save": token}
        yield {"saves": Counter(save.command for save in found.window if save.command != NO_JOURNAL),
               "saves_by_python": found.by_python}
        yield _chain(conn, order)
        rows = Rows(conn, Path(order.vault))
        carried = {(token, page): command for command, token, page in order.first_pages}
        due: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        for save, lines in _judged(conn, order, found.window, [save.token for save in found.window], rows, late):
            for line in lines:
                if line.get("stands") and (save.token, line["page"]) not in carried:
                    due[save.command].append((save.token, line["page"]))
                yield line
            yield {"read": save.token}

        # Every page and row that the kept saves name, by its newest history.
        yield from save_audit_kept.unnamed(conn, order, found.kept)
        judged = {save.token for save in found.window if save.is_row}

        def row(save: Save) -> dict[str, Any]:
            return _guarded({}, lambda: rows.save(save))

        yield from save_audit_kept.again(conn, order, found.kept, judged, row, late)
        if not late():
            yield from rows.damaged()

        # The pages that an earlier audit did not reach stand first, with Python's own beside them.
        first: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        by_token = {save.token: save for save in found.kept}
        for (token, page), command in carried.items():
            stands = conn.execute("SELECT revision FROM store_pages WHERE path = ?", (page,)).fetchone()
            if (carrier := by_token.get(token)) is None:
                yield {"rows": command, "token": token, "page": page, "unchecked": "carried_expired"}
            elif stands is None or not _is_from(carrier, page, stands[0], carrier.revision):
                yield {"rows": command, "token": token, "page": page, "unchecked": "changed_since"}
            else:
                first[command].append((token, page))
        first[PYTHON] = [("", path) for path in _own_pages(conn, order, found.kept)]
        counts = Counter({command: len(pages) for command, pages in first.items()})
        counts.update({command: len(pages) for command, pages in due.items()})
        yield {"due": counts}
        waiting = derivation.pending_paths(conn, [page for pages in (*first.values(), *due.values()) for _token, page in pages])
        scopes = save_audit_scopes.Scopes(conn, Path(order.vault), Path(order.store))
        with scopes.deriving():
            yield {"scope_basis": scopes.reason}
            derive_ends = clock() + order.derive_seconds
            again = None
            for command, token, page in islice(joined(_spread(first), _spread(due)), order.pages):
                line = {"rows": command, "token": token, "page": page, "is_due": True}
                if late():
                    break
                if clock() >= derive_ends:
                    yield {"limit": "over_time"}
                    break
                if page in waiting:
                    yield {**line, "unchecked": "not_derived_yet", "stays": True}
                    continue
                again = again or Again(conn, Path(order.vault))

                def derived(again: Again = again, page: str = page) -> dict[str, Any]:
                    verdict, unjudged = again.page(page)
                    classes, reason = scopes.split(page, (diff.cls for diff in verdict.diffs))
                    if reason is not None and not classes:
                        # The other rows are sound, and that is not enough to call the page equal.
                        return {"unchecked": reason, "stays": True}
                    # A page stays in line until its scope set is judged, also when its other rows differ.
                    return {"classes": classes, "unjudged": [*unjudged, *filter(None, [reason])], "stays": reason is not None}

                yield _guarded(line, derived)
    yield {"stopped": "time"} if late() else {"end": True}


def _refuse_writers(event: str, arguments: tuple[Any, ...]) -> None:
    """Let this process open a database only for reading: what it judges can be the live store."""
    if event != "sqlite3.connect":
        return
    name = str(arguments[0])
    if name not in ("", ":memory:") and name.rpartition("?")[2] not in ("mode=ro", "immutable=1"):
        raise PermissionError("the check of a save opens no database for writing")


def _tell_no_text(_kind: type[BaseException], error: BaseException, _trace: Any) -> None:
    """Say where this process failed. The service logs what it says, and the text of an error may quote a page."""
    print(raised_at(error), file=sys.stderr)


class _NoText(logging.Formatter):
    """The place of a warning alone. Its words, or the error that it names, may quote a page too."""

    def format(self, record: logging.LogRecord) -> str:
        error = record.exc_info[1] if record.exc_info else None
        return f"{record.levelname} {record.name}:{record.lineno}" + (f", {raised_at(error)}" if error else "")


def _log_no_text() -> None:
    told = logging.StreamHandler()
    told.setFormatter(_NoText())
    logging.basicConfig(level=logging.WARNING, handlers=[told], force=True)


def main() -> int:
    sys.excepthook = _tell_no_text
    _log_no_text()
    order = Order(**json.loads(sys.stdin.readline()))
    if order.is_check:
        sys.addaudithook(_refuse_writers)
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
            for line in (check if order.is_check else audit)(order):
                print(json.dumps(line), flush=True)
    except MemoryError:
        print(json.dumps({"stopped": "memory"}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
