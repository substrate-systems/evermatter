"""Where the pages of a save with a finding are now (OpenSpec change `move-the-evermatter-core-to-rust`, D12).

The path of a page does not say that. The page can have moved to a closed folder while another one took its place, and whoever goes
by the path then reads out the text of the first one, or sends somebody to correct the second one. So each page is followed along the
store's trail from its save on. Where the trail does not tell, because a person's own editor or a deletion came in between, the page's id
tells, if exactly one page has it. Where neither tells, the page has no place.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from . import compiled_history, memory_refs, trash_metadata
from .vault_store import mode
from .vault_store import read as store_read
from .vault_store.write import BEGINS_A_LIFE, ENDS_A_LIFE, RESETS_EVERY_LIFE

if TYPE_CHECKING:
    from .save_audit_saves import Save

log = logging.getLogger(__name__)

#: How many moves of one page are followed.
_MOVES = 50


class Now(NamedTuple):
    """What the store says now of one save."""

    token: str
    #: The save as its result has it, None where the store does not say it any more, and the collections whose rows it saved.
    save: Save | None = None
    collections: frozenset[str] = frozenset()
    #: The present path of each page by the path that the save, its findings or its journal name, None where that cannot be told. An
    #: old path that the save itself gave up is there only if the page moved again.
    where: dict[str, str | None] = {}

    @property
    def gone(self) -> set[str]:
        """The pages that nobody corrects where they were: they lie in the bin since, or nothing says where they are."""
        return {page for page, place in self.where.items() if place is None or place != page and trash_metadata.is_trash_path(place)}

    @property
    def renamed(self) -> dict[str, str]:
        return {page: place for page, place in self.where.items() if place not in (None, page) and page not in self.gone}

    def name(self, page: str) -> str:
        """What to call ``page`` for somebody who opens it now."""
        return self.renamed.get(page, page)

    def named(self, findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """``findings`` with the present names of their pages, to be read. What closes a finding takes its first names."""
        return [each | {"page": self.name(each["page"]), "beside": [*map(self.name, each.get("beside", ()))]} for each in findings]

    def texts(self, earlier: dict[str, str]) -> dict[str, str]:
        """The earlier texts under the present names of their pages, or under the first ones if two of them would share one."""
        texts = {self.name(page): text for page, text in earlier.items()}
        return texts if len(texts) == len(earlier) else earlier


def is_page(path: str) -> bool:
    """Whether ``path`` is one of a page, and not of a row, of another file or of a page's history, which the page's id names."""
    from .structured_collections import parse_row_ref

    return path.endswith(".md") and not path.startswith(f"{compiled_history.history_root()}/") and parse_row_ref(path) is None


def look(vault: Path, token: str, findings: list[dict[str, Any]], earlier: dict[str, str]) -> Now:
    """Where the pages of a save are now, all from one state of the store. A vault without a store has no trail, so nothing is said of
    them there."""
    pages = {page for each in findings for page in (each["page"], *each.get("beside", ())) if page} | {*earlier}
    try:
        if not mode.store_mode_for_reads(vault):
            return Now(token)
        root = vault.resolve()
        with store_read.snapshot(root, join_request=False) as view:
            save, collections = _stored(view.connection, token)
            ids = {page: memory_refs.identity_from_markdown(text) for page, text in earlier.items()}
            moved: dict[str, str] = {}
            if save is not None:
                pages |= save.named | save.created | {save.path} - {None}
                ids.setdefault(save.path or "", memory_refs.parse_memory_ref(save.leaf.get("ref")))
                moved = dict(save.moved)
                ids |= {new: ids.get(old) for old, new in save.moved}
            where = {}
            for page in filter(is_page, pages):
                start = moved.get(page, page)
                place = _on_trail(view.connection, start, save and save.revision) or _by_id(view.connection, root, ids.get(page))
                if start == page or place != start:
                    where[page] = place
            return Now(token, save, collections, where)
    except Exception as error:  # noqa: BLE001 - what cannot be looked up has no place, and a reason would tell of the save
        log.info("the pages of a save could not be told (%s)", type(error).__name__)
        return Now(token, where=dict.fromkeys(filter(is_page, pages)))


def stayed(vault: Path, page: str, since: int | None, *, is_unchanged: bool) -> bool:
    """Whether the page at ``page`` lay there at the revision ``since`` too, and with ``is_unchanged`` has had its text since then."""
    with store_read.snapshot(vault.resolve(), join_request=False) as view:
        return _on_trail(view.connection, page, since) == page and not (is_unchanged and view.connection.execute(
            "SELECT 1 FROM store_audit WHERE path = ? AND revision > ? LIMIT 1", (page, since or 0)).fetchone())


def _stored(conn: sqlite3.Connection, token: str) -> tuple[Save | None, frozenset[str]]:
    """The save as the store keeps its result, and the collections whose rows it saved, by their ids where the result has them."""
    from . import save_audit_saves, save_settle

    kept = conn.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.RESULT + token,)).fetchone()
    if kept is None:
        return None, frozenset()
    raw = kept[0].encode() if isinstance(kept[0], str) else bytes(kept[0])
    try:
        if (save := save_audit_saves._read_result(token, raw)) is None:  # noqa: SLF001
            return None, frozenset()  # Python finished this save
        rows = {intent["row_saved"] for intent in json.loads(raw).get("intents", ()) if "row_saved" in intent}
    except save_audit_saves._DAMAGED:  # noqa: SLF001
        return None, frozenset()
    identity = save.leaf.get("collection_id")
    return save, frozenset({identity} if rows and isinstance(identity, str) else rows)


def _on_trail(conn: sqlite3.Connection, page: str, since: int | None) -> str | None:
    """The present path of what lay at ``page`` at the revision ``since``, None where the trail does not tell. Without ``since`` it
    tells only of a path that has had one page ever."""
    is_dated = since is not None
    if since is None:
        (since,), = conn.execute("SELECT coalesce(min(revision), 0) FROM store_audit WHERE path = ?", (page,)).fetchall()
    before = conn.execute(
        f"SELECT {ENDS_A_LIFE} FROM store_audit WHERE path = ? AND revision <= ? AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE}) "  # noqa: S608
        "ORDER BY revision DESC, seq DESC LIMIT 1", (page, since)).fetchone()
    if before is None or before[0]:
        # The store did not have the page, which a finding can be about. Only another one can lie there since.
        return None if conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ? LIMIT 1", (page, since)).fetchone() else page
    if conn.execute(f"SELECT 1 FROM store_audit WHERE {RESETS_EVERY_LIFE} AND revision > ? LIMIT 1", (since,)).fetchone():  # noqa: S608
        return None
    at = (since, sys.maxsize)
    for _move in range(_MOVES):
        end = conn.execute(
            f"SELECT revision, seq, operation FROM store_audit WHERE path = ? AND (revision, seq) > (?, ?) AND {ENDS_A_LIFE} "  # noqa: S608
            "ORDER BY revision, seq LIMIT 1", (page, *at)).fetchone()
        # What came from outside can be another page that was written over this one.
        if conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND (revision, seq) > (?, ?) AND (revision, seq) < (?, ?) "
                        "AND operation = 'import' LIMIT 1", (page, *at, *(end[:2] if end else (sys.maxsize, 0)))).fetchone():
            return None
        if end is None:
            return page
        # Both rows of a move stand side by side, and the second one names the path that the first one left.
        moved = is_dated and end[2] == "move" and conn.execute(
            "SELECT path FROM store_audit WHERE seq = ? AND from_path = ?", (end[1] + 1, page)).fetchone()
        if not moved:
            return None
        page, at = moved[0], (end[0], end[1] + 1)
    return None


def _by_id(conn: sqlite3.Connection, root: Path, identity: str | None) -> str | None:
    """The only page that has ``identity`` now."""
    if identity is None:
        return None
    claimants = memory_refs._pending_claimants(conn, root, [identity])  # noqa: SLF001
    owners = memory_refs._owners_at(conn, root, [identity], claimants)[identity]  # noqa: SLF001
    return owners[0] if len(owners) == 1 else None


def names_of(pages: Iterable[str], earlier: dict[str, str]) -> set[str]:
    """The titles and file names, as keys, by which a request can have meant one of these pages before its save."""
    from .vault import title_key, title_key_from_bytes

    titles = (title_key_from_bytes(text.encode(), page) for page, text in earlier.items())
    return {*map(title_key, (PurePosixPath(page).stem for page in pages if is_page(page))), *filter(None, titles)}
