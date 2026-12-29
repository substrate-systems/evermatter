"""The other pages that a save changed, beside the page of its own (design D12).

A new note adds a link to itself to each source that it cites. Nothing else that a request asks for changes the text of
another page, except the mark of a replaced note, which `save_audit_pages.marked_replaced` judges, and the links to a page that
moves (`save_audit_moves`). So another page is as the
request makes it, or a difference, or it is named: the index pages, the log, its archive and the records that the service keeps have
their names in `save_audit.NOT_COMPARED`, and `OTHER_PAGES` stands for a page that a name in the request may mean.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import compiled_history, kbdir, relation_review, save_state_notes, vault
from .save_audit_names import Names
from .save_audit_pages import Page, link_target
from .save_audit_saves import Save
from .vault_store.write import SUPERSEDED_ORIGIN_REASON

OTHER_PAGE, SECOND_PAGE, LINK_LOST = "other_pages:text", "other_pages:created", "other_pages:link_lost"
#: A page that the request may explain, or whose text at the save is gone.
OTHER_PAGES = "other_pages"
#: The list in the header of a source that names the notes made from it.
_NOTES = "ingested_into"


class OtherPages:
    """Judges what a save did to other pages than its own."""

    def __init__(
        self, conn: sqlite3.Connection, root: Path | None, names: Names, left: Callable[[str, int | None, str | None], str | None],
        proves: Callable[[str, str, int], bool], trail: Mapping[int, Iterable[str]],
    ) -> None:
        self._conn, self._root, self._names, self._left, self._proves, self._trail = conn, root, names, left, proves, trail

    def judge(
        self, save: Save, args: Mapping[str, Any], earlier: Mapping[str, str], revision: int | None, left: list[str],
    ) -> Iterator[str]:
        """What sets the other pages of ``save`` apart from what its request makes of them."""
        others = self.of(save, revision)
        cited = self._cited(args, revision, save.path) if save.command in ("create_note", "supersede_note") else {}
        for path in others:
            if path not in earlier:
                yield SECOND_PAGE  # the journal has the text of each page that was there
            elif path in cited.values():
                if (now := self._left(path, revision, earlier[path])) is None or not self._proves(
                        earlier[path], path, save.replaced[path][0]):
                    left.append(OTHER_PAGES)
                elif now != self._with_link(earlier[path], now, str(save.path), revision):
                    yield OTHER_PAGE
            elif None in cited.values() or any(path.startswith(page.removesuffix(".md")) for page in cited.values() if page):
                left.append(OTHER_PAGES)  # a file that was kept is cited by the page beside it, which has its name and more
            else:
                yield OTHER_PAGE
        for path in sorted({page for page in cited.values() if page is not None} - {*others, save.leaf.get("old_path")}):
            held = self._conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (path,)).fetchone()
            if held is None or revision is None or held[0] >= revision:
                left.append(OTHER_PAGES)
            elif (text := held[1].decode("utf-8")) != self._with_link(text, text, str(save.path), revision):
                yield LINK_LOST

    def of(self, save: Save, revision: int | None) -> list[str]:
        """The pages that ``save`` changed beside its own one. A page that it moved is its own at both paths, and so is the file
        beside that page in the bin."""
        own = {save.path, save.leaf.get("old_path"), save.beside, *(path for move in save.moved for path in move)}
        others = {*save.wrote, *save.replaced, *self._unsaid(save, revision)} - own
        return sorted(path for path in others if not self._is_kept_by_the_service(path))

    def _unsaid(self, save: Save, revision: int | None) -> set[str]:
        """The pages that the commit of ``revision`` wrote and the reply of ``save`` does not name. A save of a row or an exported
        pack does not move the revision, so its result states that of another commit, whose pages are not its own
        (`asked.pages_beside_a_row`)."""
        if not save.has_pages:
            return set()
        rows = {*self._trail.get(revision or 0, ())} - save.wrote - save.originals.keys()
        return {path for path in rows if self._conn.execute(
            "SELECT 1 FROM store_audit WHERE path = ? AND revision = ? AND reason IS NOT ?",
            (path, revision, SUPERSEDED_ORIGIN_REASON)).fetchone()}

    def _cited(self, args: Mapping[str, Any], revision: int | None, own: str | None) -> dict[str, str | None]:
        """The page of each source that the request cites, or None for one that no rule finds for certain."""
        return {target: self._names.page(target, revision, own)
                for each in args.get("sources") or () if (target := link_target(str(each or "")))}

    def _with_link(self, text: str, now: str, own: str, revision: int | None) -> str:
        """``text`` with the link to the note at ``own`` that Python's writer adds to a source, spelled as in ``now``."""
        found = Page.of(vault.markdown_lf(now)).values.get(_NOTES)
        link = link_target(str(found[-1])) if isinstance(found, list) and found else ""
        name = link if revision is not None and self._names.is_name_of(link, own, revision, own) else own.removesuffix(".md")
        return vault.append_frontmatter_list_item(text, _NOTES, f"[[{name}]]")

    def _is_kept_by_the_service(self, path: str) -> bool:
        """Whether the service writes the page at ``path`` with any save: its index pages, its log and its own records."""
        return path in self._listed or self.is_history(path)

    def is_history(self, path: str) -> bool:
        """Whether the page at ``path`` is the service's record of what happened. It names each page by the path of that time."""
        return path == kbdir.managed_join("log.md") or path.startswith(self._folders)

    @functools.cached_property
    def _listed(self) -> set[str]:
        return set(save_state_notes.index_pages(self._root).values()) if self._root else set()

    @functools.cached_property
    def _folders(self) -> tuple[str, ...]:
        return (kbdir.managed_join("_archive/logs/log-"), f"{compiled_history.history_root()}/",
                f"{kbdir.managed_join('/'.join(relation_review.REVIEW_FOLDER))}/")
