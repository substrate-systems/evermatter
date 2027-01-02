"""Whether a page that a save put into the bin, or took out of it, is the one that its request names (design D12).

A page goes both ways with every byte that it had, and no other page changes. The way back of a deleted page is the file beside
it, which says where it was. Its bytes stand on the disk alone, so the audit reads them there, and only where they are the ones
that the store has recorded. Right after the save, a file that has other bytes or is gone is the save's own fault, unless it
still waits for its name or the store knows of a later change. Hours later anybody can have changed it, so the daily audit only
says that it could not read it. A page that came back stands where its deletion took it from, as the trail says.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import delete_file, kbdir, save_state_lifecycle, trash_metadata, vault
from .save_audit_moves import MOVED_TEXT, Moves, asked, place
from .save_audit_names import PLACE_NUMBER, TO_SEVERAL, Names, with_reasons
from .save_audit_others import OTHER_PAGES
from .save_audit_pages import Clock, Unsettled
from .save_audit_saves import Save
from .vault_store import derivation

#: The caller did not confirm the deletion, has a page with a successor whose deletion they did not allow, or has links that
#: break though they allowed that neither for all links nor for the page of this one.
NOT_CONFIRMED, NOT_ALLOWED, LINK_BROKEN = "request:not_confirmed", "successor:not_allowed", "link_broken:not_allowed"
#: The page stands elsewhere in the bin than its path and the moment say.
BIN_PLACE = "place.bin:not_as_named"
#: The file beside a page in the bin does not say where the page was, or says something else of it or of the links to it. The
#: reply counts other links than that file.
SIDE_FILE, SIDE_LINKS, SAID_LINKS = "side_file:value", "side_file:links", "reply.links:value"
#: Right after the save, the file that it recorded beside the page is not on the disk, or has other bytes there.
SIDE_LOST = "side_file:not_there"
#: Why a save cannot be judged: the file beside the page is gone or has other bytes since, no trail says where the page was
#: before its deletion, or somebody changed its text in the bin.
SIDE_UNREAD, HOME_UNKNOWN, CHANGED_IN_BIN = "side_file_unread", "earlier_place_unknown", "changed_in_the_bin"


class Bin:
    """Judges the saves that delete a page and those that bring one back."""

    def __init__(
        self, conn: sqlite3.Connection, root: Path | None, names: Names, moves: Moves,
        committed: Callable[[str | None, int | None], float | None], is_check: bool = False,
    ) -> None:
        """``is_check``: the saves are judged right after their commit."""
        self._conn, self._root, self._names, self._moves, self._committed = conn, root, names, moves, committed
        self._is_check = is_check

    # --- into the bin -------------------------------------------------------------------------

    def delete(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        old, new = self._moves.moved(save, earlier, revision)
        text = earlier[old]
        yield from with_reasons([self._moves.target(asked(args, "path"), old, text, revision)], left)
        if args.get("confirm") is not True:
            yield NOT_CONFIRMED
        fields = _header(text)
        if fields.get("superseded_by") and args.get("force_superseded") is not True:
            yield NOT_ALLOWED
        yield from self._ends(old, new, text, revision, left)
        yield from with_reasons([self._place(old, new, revision, left)], left)
        yield from self._side(save, old, new, fields, args, revision, left)

    def _place(self, old: str, new: str, revision: int, left: list[str]) -> str | None:
        """What sets the place of the page in the bin apart from the one that Python gives it (`delete_file.free_trash_path`)."""
        if (at := _moment(new)) is None:
            return BIN_PLACE
        # A day that nobody had at that moment is no moment of this save.
        day = at.date().isoformat()
        if Clock(self._committed(new, revision), left).right_day(day) != day:
            return BIN_PLACE
        planned = delete_file.planned_trash_path(Path("/"), old, at)
        if new == planned:
            return None
        stem, number = planned.removesuffix(".md"), new.removesuffix(".md").rpartition("-")[2]
        if not number.isdecimal() or new != f"{stem}-{int(number)}.md" or int(number) < 2:
            return BIN_PLACE
        before = planned if int(number) == 2 else f"{stem}-{int(number) - 1}.md"
        return None if self._names.stood(before, revision) else PLACE_NUMBER  # a file alone can have it too

    def _side(
        self, save: Save, old: str, new: str, fields: Mapping[str, Any], args: Mapping[str, Any], revision: int, left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the file beside the page in the bin, and with the links that the deletion broke."""
        allowed = args.get("force_orphan") is True
        stands = save_state_lifecycle._expected(args.get("expected_dead_inbound"))  # noqa: SLF001
        rows = self._links(old, revision, left)
        if save.beside != new + trash_metadata.METADATA_SUFFIX:
            yield SIDE_FILE
            return
        if (raw := self._read(save.beside, revision)) is None:
            if self._is_lost(save.beside, new, revision):
                yield SIDE_LOST
            else:
                left.append(SIDE_UNREAD)
            if not allowed and any(path not in stands for path, _line in rows):
                yield LINK_BROKEN
            return
        try:
            stated = json.loads(raw)
            ignored, remaining = ([vault.InboundLink(**link) for link in stated[name]]
                                  for name in ("inbound_ignored_at_trash", "inbound_remaining_at_trash"))
            made = delete_file._trash_metadata_bytes(  # noqa: SLF001
                old, at := dt.datetime.fromisoformat(stated["trashed_at"]), [*ignored, *remaining], ignored, remaining, fm=dict(fields),
                force_orphan=allowed, force_superseded=args.get("force_superseded") is True, allow_curated=False)
        except (ValueError, TypeError, KeyError):
            yield SIDE_FILE
            return
        if made != raw or at.replace(microsecond=0) != _moment(new):
            yield SIDE_FILE
        yield from self._broken(old, ignored, remaining, stands, rows, revision, left)
        if remaining and not allowed:
            yield LINK_BROKEN
        if (save.leaf.get("inbound_link_count"), save.leaf.get("inbound_ignored_count")) != (len(remaining), len(ignored)):
            yield SAID_LINKS

    def _broken(
        self, old: str, ignored: list[vault.InboundLink], remaining: list[vault.InboundLink], stands: set[str],
        rows: set[tuple[str, int]], revision: int, left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the links that the file beside the page names: one that the caller did not expect stands with those
        that they did, or one is missing or was never there."""
        stated = [*ignored, *remaining]
        if any(link.path not in stands for link in ignored) or any(link.path in stands for link in remaining) \
                or rows - {(link.path, link.line_number) for link in stated}:
            yield SIDE_LINKS
            return
        yield from {found for link in stated if (found := self._stated(old, link, revision, left))}

    def _stated(self, old: str, link: vault.InboundLink, revision: int, left: list[str]) -> str | None:
        """What is wrong with a ``link`` that the file beside the page names, by the text of its page where nobody wrote it since."""
        page = self._conn.execute("SELECT body FROM store_pages WHERE path = ? AND revision < ?", (link.path, revision)).fetchone()
        if page is None:
            left.append(OTHER_PAGES)
            return None
        key = vault._inbound_bucket_key(link.raw_target)  # noqa: SLF001
        full, below, name = vault.page_link_names(old)
        if (link.line_number, link.context, link.raw_target, key) not in vault.inbound_rows(link.path, page[0].decode("utf-8"))[1]:
            return SIDE_LINKS
        if key in (full, below) or any(vault.differs_in_case_only(key, path) for path in (full, below)):
            return None  # which page a name in another letter case means, only the vault says
        if key != name or (is_alone := self._moves.is_alone(old, revision)) is False:
            return SIDE_LINKS
        if is_alone is None:
            left.append(TO_SEVERAL)
        return None

    def _links(self, path: str, revision: int, left: list[str]) -> set[tuple[str, int]]:
        """Where a link leads to the ``path`` that a page left, by its page and its line, on each page that nobody wrote since."""
        full, below, name = vault.page_link_names(path)
        found = self._conn.execute(
            "SELECT i.source_path, i.line, i.bucket_key FROM inbound_links AS i JOIN store_pages AS s ON s.path = i.source_path "
            "WHERE s.revision < ? AND i.bucket_key IN (?, ?, ?)", (revision, full, below, name)).fetchall()
        by_name = {(page, line) for page, line, key in found if key not in (full, below)}
        links = {(page, line) for page, line, key in found if key in (full, below)}
        if by_name and (is_alone := self._moves.is_alone(path, revision)) is not False:
            if is_alone:
                links |= by_name
            else:
                left.append(TO_SEVERAL)
        pages = {page for page, _line in links}
        # No caller has a link in an excluded folder counted, and the rows of a page can trail its text.
        silent = derivation.pending_paths(self._conn, [*pages])
        silent |= {page for page in pages - silent if self._root is not None and vault.excluded_path(self._root, page)}
        return {link for link in links if link[0] not in silent}

    def _read(self, path: str, revision: int) -> bytes | None:
        """The bytes of the file at ``path`` that the commit of ``revision`` recorded, or None where the disk has them no more."""
        if self._root is None:
            return None
        try:
            raw = (self._root / path).read_bytes()
        except OSError:
            return None
        return raw if self._conn.execute(
            "SELECT 1 FROM store_audit WHERE path = ? AND revision = ? AND sha256 = ?", (path, revision, _sha256(raw))).fetchone() else None

    def _is_lost(self, path: str, page: str, revision: int) -> bool:
        """Whether the file at ``path`` has no reason to be away: nothing waits to give it its name, the store knows of no
        change after the commit of ``revision``, and the ``page`` that it stands beside is not away too, as in a bin that
        somebody emptied. Only right after that commit is it the save's own doing."""
        if not self._is_check or self._root is None:
            return False
        is_told, is_page_due = self._conn.execute(
            "SELECT EXISTS (SELECT 1 FROM store_projection_queue WHERE path = ?1) OR EXISTS (SELECT 1 FROM store_held WHERE path = ?1) "
            "OR EXISTS (SELECT 1 FROM store_audit WHERE path = ?1 AND revision > ?2), "
            "EXISTS (SELECT 1 FROM store_projection_queue WHERE path = ?3)", (path, revision, page)).fetchone()
        return not is_told and (is_page_due or (self._root / page).exists())

    # --- out of the bin -----------------------------------------------------------------------

    def recover(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        old, new = self._moves.moved(save, earlier, revision)
        text = earlier[old]
        entry = "trash_path" if args.get("trash_path") else "path"  # as Python reads the two
        yield from with_reasons([self._moves.target(asked(args, entry), old, text, revision)], left)
        if not trash_metadata.is_trash_path(old) or save.beside != old + trash_metadata.METADATA_SUFFIX:
            yield SIDE_FILE
        yield from self._ends(old, new, text, revision, left)
        home, sha256 = self._deleted(old, revision)
        if home is None or sha256 != _sha256(text.encode()):
            left.append(HOME_UNKNOWN if home is None else CHANGED_IN_BIN)
        if str(args.get("restore_path") or "").strip():
            yield from with_reasons([place(asked(args, "restore_path"), new)], left)
        elif home is not None:
            yield from with_reasons([place(home, new)], left)

    def _deleted(self, path: str, revision: int) -> tuple[str | None, str | None]:
        """Where the page at ``path`` in the bin stood before it came there, and the hash that it had, by the last deletion before
        ``revision``. The name of its place says that too, so another move, such as one of the whole vault, is no deletion."""
        home, sha256 = self._conn.execute(
            "SELECT from_path, sha256 FROM store_audit WHERE path = ? AND revision < ? AND from_path IS NOT NULL "
            "ORDER BY revision DESC, seq DESC LIMIT 1", (path, revision)).fetchone() or (None, None)
        at = _moment(path)
        if home is None or at is None or not path.startswith(
                delete_file.planned_trash_path(Path("/"), home, at).removesuffix(".md")):
            return None, None
        return home, sha256

    # --- both ways ----------------------------------------------------------------------------

    def _ends(self, old: str, new: str, text: str, revision: int, left: list[str]) -> Iterator[str]:
        """What is wrong at the two paths of a page that keeps its ``text``."""
        if not self._moves.proves(text, new, revision):
            yield MOVED_TEXT
        yield from self._moves.taken(new, revision)
        yield from self._moves.rows_left(old, text, revision, left)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _header(text: str) -> dict[str, Any]:
    try:
        return dict(vault.parse_frontmatter(text)[0])
    except ValueError as error:
        raise Unsettled("header_form") from error


def _moment(path: str) -> dt.datetime | None:
    """The moment to the second at which a page took its ``path`` in the bin, or None for a path that names none."""
    folder, _, name = path.rpartition("/")
    if folder.rpartition("/")[0] != kbdir.managed_join(trash_metadata.TRASH_SUBPATH):
        return None
    try:
        return dt.datetime.strptime(f"{folder.rpartition('/')[2]} {name[:7]}", "%Y-%m-%d %H%M%S-")  # noqa: DTZ007 - the machine's own time
    except ValueError:
        return None
