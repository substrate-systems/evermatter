"""What the audit looks at again each night: the store's age, and every page, file and row of a kept save of the core.

A page that was sound on the night after its save can be lost or spoiled later, and a store that an older copy replaced
is sound in itself. It runs in the audit's own process, on the private copy, and reads the store's own trail
(`store_audit`, `audit_effects`), so a later change by Python, by a person or by a removal counts as what it is.

The store keeps the hash of a file and not its bytes, and the audit opens no file of the vault. So a file that is
damaged on the disk looks sound here, and one that the disk lost looks removed (`save_audit.NOT_COMPARED`).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterator
from typing import Any

from .originals import bound_path
from .save_audit import AGE_FIRST, AGE_FOLLOWS, AGE_OTHER, AGE_PUT_BACK, Order
from .save_audit_saves import Save, command_of
from .vault_store.write import BEGINS_A_LIFE, ENDS_A_LIFE, RESETS_EVERY_LIFE

#: How often a page that was moved is followed to its next path.
_MOVES = 50

# --- the store's age ----------------------------------------------------------------------------


def _mark(conn: sqlite3.Connection, seq: int | None = None) -> list[Any] | None:
    """The number and the digest of one row of the store's trail, by default its newest. The trail only ever grows."""
    row = conn.execute(
        "SELECT seq, revision, path, operation, origin, sha256, reason, at FROM store_audit "
        "WHERE seq = coalesce(?, (SELECT max(seq) FROM store_audit))", (seq,)).fetchone()
    return None if row is None else [row[0], hashlib.sha256(json.dumps(row).encode()).hexdigest()]


def age(conn: sqlite3.Connection, order: Order) -> dict[str, Any]:
    """Whether the store is the one that the last audit saw, or grew from it. This needs no journal.

    The revision alone misses an older copy that has since grown past it, so the newest row of the trail that the last
    audit saw must still stand too.
    """
    revision = (conn.execute("SELECT revision FROM store_mode").fetchone() or (0,))[0]
    (store_id,) = conn.execute("SELECT value FROM store_meta WHERE key = 'store_id'").fetchone()
    why = []
    if order.base_store is None:
        word = AGE_FIRST
    elif order.base_store != store_id:
        word = AGE_OTHER
    else:
        if revision < order.base_revision:
            why.append("revision_fell")
        if order.base_mark is not None and _mark(conn, order.base_mark[0]) != list(order.base_mark):
            why.append("trail_replaced")
        word = AGE_PUT_BACK if why else AGE_FOLLOWS
    return {"store": word, "why": why, "revision": revision, "seen_revision": order.base_revision, "id": store_id,
            "mark": _mark(conn)}


# --- the pages ----------------------------------------------------------------------------------


def _page(conn: sqlite3.Connection, path: str, table: str = "store_pages") -> tuple[list[str], str | None]:
    """How the page at ``path`` differs from its newest history, or why it cannot be judged. The store keeps no body of a
    file, whose row stands in ``store_binaries``."""
    columns = "revision, sha256, size, body" if table == "store_pages" else "revision, sha256"
    for _move in range(_MOVES):
        newest = conn.execute(
            f"SELECT seq, revision, sha256, operation, {BEGINS_A_LIFE} FROM store_audit "  # noqa: S608 - closed rules
            f"WHERE path = ? AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE}) ORDER BY revision DESC, seq DESC LIMIT 1", (path,)).fetchone()
        if newest is None:
            return ["store_audit:missing"], None
        seq, revision, sha256, operation, is_there = newest
        page = conn.execute(f"SELECT {columns} FROM {table} WHERE path = ?", (path,)).fetchone()  # noqa: S608 - closed names
        if is_there:
            break
        if page is not None:
            return [f"{table}:extra"], None
        # Both rows of a move stand side by side, and the second one names the path that the first one left.
        moved = operation == "move" and conn.execute(
            "SELECT path FROM store_audit WHERE seq = ? AND from_path = ?", (seq + 1, path)).fetchone()
        if not moved:
            return [], None
        path = moved[0]
    else:
        return [], "moved_too_often"
    if page is None:
        return [f"{table}:missing"], None
    classes = []
    if page[0] != revision:
        classes.append(f"{table}.revision:value")
    if page[1] != sha256:
        classes.append(f"{table}.sha256:value")
    if table == "store_pages" and (hashlib.sha256(page[3]).hexdigest() != sha256 or len(page[3]) != page[2]):
        classes.append("store_pages.body:value")
    (times,) = conn.execute(
        f"SELECT count(*) FROM store_audit WHERE path = ? AND revision = ? AND {BEGINS_A_LIFE}",  # noqa: S608
        (path, revision)).fetchone()
    if times > 1:
        classes.append("store_audit:extra")
    return classes, None


def _file(conn: sqlite3.Connection, path: str) -> tuple[list[str], str | None]:
    """How the record of the file at ``path`` differs from its newest history."""
    newest = conn.execute(
        f"SELECT revision, sha256, {BEGINS_A_LIFE} FROM store_audit "  # noqa: S608 - closed rules
        f"WHERE path = ? AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE}) ORDER BY revision DESC, seq DESC LIMIT 1", (path,)).fetchone()
    if newest is None:
        return ["store_audit:missing"], None
    revision, sha256, is_there = newest
    held = conn.execute("SELECT revision, sha256 FROM store_binaries WHERE path = ?", (path,)).fetchone()
    if not is_there:
        return ["store_binaries:extra"] if held else [], None
    if held is None:
        return ["store_binaries:missing"], None
    names = ("store_binaries.revision:value", "store_binaries.sha256:value")
    return [name for name, one, other in zip(names, held, (revision, sha256), strict=True) if one != other], None


def unnamed(conn: sqlite3.Connection, order: Order, saves: list[Save]) -> Iterator[dict[str, Any]]:
    """Each page that a save of the core changed and did not name. The service follows a save by the pages that it names.

    A commit has a revision of its own, so a page or a row of the trail at a core save's revision is that save's.
    A save that places a file names the page beside it, which has the file's name and ``.md``.
    """
    named: defaultdict[int, set[str]] = defaultdict(set)
    tokens: dict[int, Save] = {}
    for save in saves:
        # A save of a row or of a file alone does not move the revision, so another commit has the one that it states.
        if save.revision is not None and save.has_pages:
            named[save.revision] |= save.named
            tokens[save.revision] = save
    if not tokens:
        return
    found: set[tuple[int, str]] = set()
    for source in ("SELECT revision, path FROM store_audit WHERE path IS NOT NULL", "SELECT revision, path FROM store_pages"):
        found.update((revision, path) for revision, path in conn.execute(source)
                     if revision in tokens and named[revision].isdisjoint({path, f"{path}.md"}))
    for revision, path in sorted(found):
        save = tokens[revision]
        yield {"text": command_of(order, save.token), "token": save.token, "page": path, "classes": ["unnamed"]}


def _files(conn: sqlite3.Connection, saves: list[Save]) -> dict[str, set[str]]:
    """The files that each save placed, by its token. Its result names only the page beside a file, so the trail and the
    stored files say which they are. Where both have lost a file, the page that the save made for it still names it."""
    # An exported pack states the revision that the save before it made, and is none of that save's files.
    by_revision = {save.revision: save for save in saves if save.revision is not None and save.has_pages}
    files: defaultdict[str, set[str]] = defaultdict(set)
    if by_revision:
        for revision, path in conn.execute(
                "SELECT revision, path FROM store_audit WHERE path IS NOT NULL UNION SELECT revision, path FROM store_binaries"):
            save = by_revision.get(revision)
            if save is not None and path not in save.wrote and f"{path}.md" in save.wrote:
                files[save.token].add(path)
    for save in by_revision.values():
        for page in save.created:
            beside = page.removesuffix(".md")
            held = conn.execute("SELECT CAST(frontmatter_json AS BLOB) FROM store_pages WHERE path = ?", (page,)).fetchone()
            if beside not in save.wrote and held is not None and held[0]:
                try:
                    header = json.loads(held[0])
                except (ValueError, RecursionError):
                    continue  # a spoiled header names no file, and its own page is judged by its bytes
                if isinstance(header, dict) and bound_path(header) == beside:
                    files[save.token].add(beside)
    return files


def again(
    conn: sqlite3.Connection, order: Order, saves: list[Save], judged: set[str], row: Callable[[Save], dict[str, Any]],
    late: Callable[[], bool],
) -> Iterator[dict[str, Any]]:
    """Judge what each kept save names by its newest history, whoever wrote that. ``judged`` are the saves of rows that this
    audit judges anyway. The newest saves come first, after those that the last audit did not reach."""
    files = _files(conn, saves)
    paths = {save.token: save.named | files.get(save.token, set()) for save in saves}
    newest: dict[str, str] = {path: save.token for save in saves for path in paths[save.token]}
    items = [(save, path) for save in reversed(saves) for path in sorted(paths[save.token]) or [None]
             if path is not None or save.is_row and save.token not in judged]
    if order.kept_from:
        items.sort(key=lambda item: item[0].token > order.kept_from)
    (reset,) = conn.execute(
        f"SELECT coalesce(max(revision), 0) FROM store_audit WHERE {RESETS_EVERY_LIFE}").fetchone()  # noqa: S608
    yield {"kept_due": len(items)}
    for save, path in items:
        if late():
            return
        line = {"kept": "rows" if path is None else "pages", "token": save.token, "page": path}
        if path is None:
            yield {**line, **row(save)}
            continue
        if save.revision is not None and save.revision < reset:
            yield {**line, "unchecked": "migrated_since"}  # the vault was in file mode since, where the store kept no page
            continue
        table = "store_binaries" if path in files.get(save.token, ()) else "store_pages"
        classes, reason = ([], None) if newest[path] != save.token else \
            _file(conn, path) if path == save.beside else _page(conn, path, table)
        if save.revision is not None and conn.execute(
                "SELECT 1 FROM store_audit WHERE path = ? AND revision = ?", (path, save.revision)).fetchone() is None:
            classes = sorted({*classes, "store_audit:missing"})
        yield {**line, "unchecked": reason} if reason and not classes else {**line, "classes": classes}
