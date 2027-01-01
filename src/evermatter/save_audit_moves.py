"""Whether a page that a save took to another place went where its request says, with every byte (design D12).

A move changes the page itself, the pages that link to it or name its path, and nothing else. Python's own functions make each
of these texts again, from the text that the journal kept, so a lost byte, a page too many and a link that was left behind
are differences. The names of two pages can end alike: a link that has only such a name follows the page where no other page had
the name, and what the trail does not say of that is named, never guessed.

The rows of the page at its new path are judged with those of every page that a save wrote (`save_audit_child.Again`): its units,
its relations, its due items and its access classes. Here stand the rows that a move must take along, and that would stay at
a path where no page is any more.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from . import context_refs, kbdir, memory_refs, page_lineage, path_mentions, semantic_writes, vault
from .save_audit_names import (
    OTHER_FOLDER,
    OTHER_NAME,
    OTHER_TARGET,
    PLACE,
    TAKEN_NAME,
    TO_SEVERAL,
    Names,
    with_reasons,
)
from .save_audit_others import OTHER_PAGE, OTHER_PAGES, SECOND_PAGE, OtherPages
from .save_audit_pages import EARLIER_UNSAID, Unsettled, Wrong
from .save_audit_saves import Save
from .vault_store import canonicity, derivation

#: A save that took no page to another place, or more than the one that its caller named.
NOT_MOVED = "moved:not_one_page"
#: The page has another text than its request and its earlier text make.
MOVED_TEXT = "moved:text"
#: A row of the page stands at the path that it left.
ROWS_LEFT = "moved:rows_left"
#: A page goes on leading to the path that the page left, though the request says that links follow.
LINK_LEFT = "other_pages:link_left"
#: Why a text cannot be judged: a link in it spells the path in another letter case, or its earlier bytes have no witness beside
#: the journal of the save. The path that the page left has another page since.
LINK_CASE, NO_WITNESS, PATH_USED = "link_in_another_case", "earlier_text_unproved", "path_used_since"

#: The rows that a move takes along by the identity of the page (`relationships.move_page`), and those that the store derives
#: from the page at a path.
_KEPT_ROWS = (
    "SELECT 1 FROM store_unit_ids WHERE parent_path = ?1 AND parent_ref IS ?2",
    "SELECT 1 FROM store_relationships WHERE target_page_path = ?1 AND (target_page_ref IS NULL OR target_page_ref = ?2) "
    "AND retired_revision IS NULL",
)
_DERIVED_ROWS = (
    "SELECT 1 FROM pages WHERE path = ?", "SELECT 1 FROM semantic_units WHERE parent_path = ?",
    "SELECT 1 FROM inbound_links WHERE source_path = ?", "SELECT 1 FROM graph_edges WHERE source_path = ?",
    "SELECT 1 FROM page_scope_set WHERE path = ?",
)


class Moves:
    """Judges the saves that take a page from one path to another. A page that goes to the bin and back takes the same way
    (`save_audit_bin`)."""

    def __init__(
        self, conn: sqlite3.Connection, names: Names, others: OtherPages, left: Callable[..., str | None],
        proves: Callable[[str, str, int], bool], stood: Callable[[str, str, int], bool],
    ) -> None:
        self._conn, self._names, self._others, self._left, self.proves, self.stood = conn, names, others, left, proves, stood

    def move(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        old, new = self.moved(save, earlier, revision)
        text = earlier[old]
        yield from with_reasons([self.target(asked(args, "old_path"), old, text, revision)], left)
        yield from with_reasons([place(asked(args, "new_path"), new)], left)
        yield from self.taken(new, revision)
        follows = args.get("update_wikilinks") is not False
        yield from self._other_pages(save, earlier, revision, _Ends(old, new) if follows else None, left)
        yield from self.rows_left(old, text, revision, left)
        if (now := self._left(new, revision, text)) is None:
            raise Unsettled("changed_since")
        followed = _Ends(old, new).links(text) if follows else text
        try:
            made = page_lineage.append_entry(followed, old)
        except page_lineage.LineageError as error:
            raise Unsettled("header_form") from error  # Python refuses to move such a page
        if now != made:
            yield from with_reasons([LINK_CASE if follows and _Ends(old, new).is_spelled_otherwise(text) else MOVED_TEXT], left)

    # --- the page -----------------------------------------------------------------------------

    def moved(self, save: Save, earlier: Mapping[str, str], revision: int | None) -> tuple[str, str]:
        """The path that the one page of ``save`` left, and the one that it took. The trail keeps the hash of the text that
        the page had then beside the path that it left, also in a store that took over a vault of files."""
        if len(save.moved) != 1:
            raise Wrong(NOT_MOVED)
        (old, new), = save.moved
        if revision is None:
            raise Unsettled("changed_since")
        if old not in earlier:
            raise Wrong(EARLIER_UNSAID)
        if not self.stood(earlier[old], old, revision):
            raise Unsettled(NO_WITNESS)
        return old, new

    def target(self, wanted: str, path: str, text: str, revision: int) -> str | None:
        """What sets the page at ``path`` apart from the one that the request names, which Python's file tools find by a path alone."""
        if path not in (wanted, kbdir.managed_join(wanted)):
            return OTHER_TARGET
        return self._names.target(wanted, path, text, revision)

    def taken(self, path: str, revision: int) -> Iterator[str]:
        """What is wrong where a page came to a ``path`` that another one had."""
        if self._names.stood(path, revision):
            yield TAKEN_NAME

    def rows_left(self, path: str, text: str, revision: int, left: list[str]) -> Iterator[str]:
        """What is wrong where a row says that the page is still at the ``path`` that it left with the commit of ``revision``."""
        if self._conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (path, revision)).fetchone():
            left.append(PATH_USED)
            return
        identity = memory_refs.identity_from_markdown(text)
        ref = None if identity is None else context_refs.stored(memory_refs.memory_ref(identity))
        stands = any(self._conn.execute(rows, (path, ref)).fetchone() for rows in _KEPT_ROWS)
        stands = stands or any(parent == path for _path, parent, *_ in canonicity.derivations(self._conn))
        if derivation.pending_paths(self._conn, [path]):
            left.append("not_derived_yet")
        elif not stands:
            stands = any(self._conn.execute(rows, (path,)).fetchone() for rows in _DERIVED_ROWS)
        if stands:
            yield ROWS_LEFT

    # --- the other pages ----------------------------------------------------------------------

    def _other_pages(
        self, save: Save, earlier: Mapping[str, str], revision: int, ends: _Ends | None, left: list[str],
    ) -> Iterator[str]:
        """What sets the other pages apart from what the move makes of them. ``ends`` is None where no link follows."""
        others = self._others.of(save, revision)
        if save.beside is not None:
            yield SECOND_PAGE  # a file came or went beside the page, which only the bin has
        for path in others:
            if path not in earlier:
                yield SECOND_PAGE  # the journal has the text of each page that was there
            elif ends is None:
                yield OTHER_PAGE
            elif (now := self._left(path, revision, earlier[path])) is None:
                left.append(OTHER_PAGES)
            else:
                yield from with_reasons([self._followed(path, earlier[path], now, ends, revision)], left)
                if not self.stood(earlier[path], path, save.replaced[path][0]):
                    left.append(NO_WITNESS)
        if ends is not None:
            yield from with_reasons(self._links_left(ends, revision), left)

    def _followed(self, path: str, before: str, now: str, ends: _Ends, revision: int) -> str | None:
        """What sets the text ``now`` of the page at ``path`` apart from the one that the move makes of the text ``before``."""
        made = ends.links_and_mentions(path, before)
        if now != made:
            return LINK_CASE if ends.is_spelled_otherwise(before) else OTHER_PAGE
        if made == before:
            return OTHER_PAGE  # it was written, and nothing in it leads to the page
        if ends.is_led_by_path(path, before) or ends.may_be_found(before):
            return None
        return {True: None, False: OTHER_PAGE, None: TO_SEVERAL}[self.is_alone(ends.old, revision)]

    def _links_left(self, ends: _Ends, revision: int) -> Iterator[str | None]:
        """What each page says that nobody wrote since the save, and that still leads to the path that the page left."""
        for path, body, is_searched in self._conn.execute(
            "SELECT s.path, s.body, p.in_kb = 1 AND p.is_nav = 0 FROM store_pages AS s JOIN pages AS p USING (path) "
            "WHERE p.in_vault = 1 AND s.revision < ? AND s.path != ? AND instr(s.body, CAST(? AS BLOB)) > 0",
            (revision, ends.new, ends.stem),
        ):
            if self._others.is_history(path):
                continue
            text = body.decode("utf-8")
            if ends.is_linked_by_path(text) or is_searched and ends.is_mentioned(path, text):
                yield LINK_LEFT
            elif ends.links(text) != text:
                yield {True: LINK_LEFT, False: None, None: TO_SEVERAL}[self.is_alone(ends.old, revision)]

    @functools.cache  # noqa: B019 - it lives as long as one audit
    def is_alone(self, path: str, revision: int) -> bool | None:
        """Whether no other page had the file name of ``path`` just before ``revision``: such a name leads to one page."""
        others = self._names.namesakes(path, revision)
        return False if True in others else None if None in others else True


class _Ends:
    """The two paths of a move, and what Python makes of a text that leads to the first one."""

    def __init__(self, old: str, new: str) -> None:
        self.old, self.new = old, new
        folder, _, name = old.rpartition("/")
        self.stem = name.removesuffix(".md")
        #: A path that no page has, with the same file name: only a link by its path would follow the page there.
        self._apart = f"{folder}/~/{name}".removeprefix("/")

    def links(self, text: str) -> str:
        """``text`` with each link to the page led to its new path."""
        return semantic_writes.rewrite_wikilinks_for_move(text, self.old, self.new)[0]

    def links_and_mentions(self, path: str, text: str) -> str:
        """The ``text`` of the page at ``path`` with each link to the page, and each place that names its path, as Python leaves
        them. A captured page keeps the words that it was captured with."""
        return self._mentions(path, self.links(text), self.new)

    def is_linked_by_path(self, text: str) -> bool:
        return semantic_writes.rewrite_wikilinks_for_move(text, self.old, self._apart)[1] > 0

    def is_mentioned(self, path: str, text: str) -> bool:
        """Whether the page at ``path`` names the old path, and Python would have changed that."""
        return self._mentions(path, text, self._apart) != text

    def is_led_by_path(self, path: str, text: str) -> bool:
        return self.is_linked_by_path(text) or self.is_mentioned(path, text)

    def may_be_found(self, text: str) -> bool:
        """Whether Python's search for the path finds the page, after which each link in it follows
        (`path_mentions.find_pages`)."""
        return kbdir.managed_relative(self.old).lower() in text.lower()

    def is_spelled_otherwise(self, text: str) -> bool:
        """Whether a link gives the path in another letter case. Which page such a link means, only the vault says."""
        return any(vault.differs_in_case_only(key, path) for key in vault.link_keys(text) for path in vault._case_paths(self.old))

    def _mentions(self, path: str, text: str, new: str) -> str:
        is_captured = vault.in_append_only_tree(path) is not None and path.rpartition("/")[2] != "index.md"
        # The core moves no page beside which another file has a longer name that starts with the page's.
        return path_mentions.rewrite(text, (path_mentions.Rename(self.old, new),), apply=not is_captured)[0]


def asked(args: Mapping[str, Any], name: str) -> str:
    """The path that the request has as ``name``, without the spaces around it."""
    if not isinstance(value := args.get(name), str) or not value.strip():
        raise Unsettled("request_form")
    return value.strip()


def place(wanted: str, path: str) -> str | None:
    """What sets the ``path`` that a page took apart from the ``wanted`` one."""
    if path in (wanted, kbdir.managed_join(wanted)):
        return None
    if vault.vault_name_key(path) in (vault.vault_name_key(wanted), vault.vault_name_key(kbdir.managed_join(wanted))):
        return PLACE  # Python gives a folder the spelling that it has in the vault
    return OTHER_FOLDER if path.rpartition("/")[2] == wanted.rpartition("/")[2] else OTHER_NAME
