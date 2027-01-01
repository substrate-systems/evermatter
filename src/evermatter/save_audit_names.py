"""Which page a name led to when the save core made a save, and where Python's writer files a new page (D12).

The name stands in a link, or in a request for the page that it changes. Both answers depend on the vault at that moment. The
trail of the store says which pages stood just before a commit, so most of it can still be told: a path, a file name that one
page or several have, a name that no page has. A page's title, an earlier name of it and a file that the store does not hold
are known only as they are now. Where they decide, a reason says so.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import (
    entity_types,
    episode_capture,
    homes,
    kbdir,
    layout,
    lexstore,
    memory_refs,
    note,
    note_types,
    page_ids,
    page_names,
    recap_folder,
    relation_registry,
    relation_review,
    save_state_notes,
    vault,
)
from .save_audit_pages import FRESH_SECONDS, LINK_ELSEWHERE, Clock, names_path
from .vault_store import derivation
from .vault_store.write import BEGINS_A_LIFE, ENDS_A_LIFE, RESETS_EVERY_LIFE, Origin

#: A new page in another folder, under another file name, or under one that another page of the folder has.
OTHER_FOLDER, OTHER_NAME, TAKEN_NAME = "place.folder:not_as_asked", "place.name:not_as_asked", "place.name:taken"
#: A recap under the key of another conversation.
OTHER_EPISODE = "episode:not_its_own"

#: A page or a row that the name in a request does not lead to, and why that cannot be told.
OTHER_TARGET, TARGET = "target:not_as_asked", "target"
#: A change of a text or a row that its caller had not read as it was.
OTHER_VERSION = "target:another_version"

#: Why a link cannot be judged: no page has its name as a file name, or it is not known whether one or several have it.
UNNAMED, TO_SEVERAL = "linked_text", "linked_to_several"
#: Why a place cannot be judged: the vault's settings changed after the save, or something in it that only the vault knows.
SETTINGS_CHANGED, PLACE, PLACE_NUMBER, EPISODE_PAGES = (
    "settings_changed_since", "place", "place_number", "episode_pages")

_NUMBER = re.compile(r"(?:-(\d+)| \((\d+)\))$")


def _name_of(target: str) -> str:
    """The page part of a link's target, as the writers look it up."""
    return vault.wikilink_page_key(vault.split_wikilink_target(target)[0])


def _is_named_otherwise(name: str) -> bool:
    """Whether ``name`` may stand for a page in a way that no path shows: an identity, or a file that a page describes."""
    return "://" in name or page_ids.is_page_id(name) or "." in name.rpartition("/")[2]


class Names:
    """The pages that the names of links led to, just before a commit of the store."""

    def __init__(self, conn: sqlite3.Connection, root: Path | None) -> None:
        self._conn, self.root = conn, root

    # --- what the store says ------------------------------------------------------------------

    @functools.cached_property
    def _by_stem(self) -> dict[str, list[str]]:
        """Every page that the trail or the store names, and every other file that a link may name, by its file name."""
        rows = self._conn.execute("SELECT path FROM store_audit WHERE path IS NOT NULL UNION SELECT path FROM store_pages")
        found: dict[str, list[str]] = {}
        for path in {path for path, in rows if path.endswith(".md")} | {*(self.loose or ())}:
            found.setdefault(_stem_key(path), []).append(path)
        return found

    @functools.cached_property
    def loose(self) -> dict[str, str | None] | None:
        """The files that a name may mean and that the store does not hold, each with its title, as they are now. None when
        they cannot be read."""
        if self.root is None:
            return {}
        try:
            return {path: title for path, (title, _holds) in save_state_notes.loose(self.root, self._conn).items()}
        except (OSError, ValueError, sqlite3.Error):
            return None

    @functools.cached_property
    def by_identity(self) -> dict[str, str | None]:
        """The page of the store that has an identity, or None where several have it."""
        found: dict[str, str | None] = {}
        for path, fields in self._conn.execute(
                "SELECT path, frontmatter_json FROM store_pages WHERE frontmatter_json IS NOT NULL AND path LIKE '%.md'"):
            if (identity := memory_refs.read_identity(json.loads(fields)).id) is not None:
                found[identity] = None if identity in found else path
        return found

    @functools.cached_property
    def _moves(self) -> tuple[frozenset[str], frozenset[str]]:
        """The paths that a page left for another one, and the pages that did."""
        rows = self._conn.execute("SELECT from_path, path FROM store_audit WHERE from_path IS NOT NULL").fetchall()
        if self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'prior_paths'").fetchone():
            rows += self._conn.execute("SELECT prior_path, path FROM prior_paths").fetchall()
        return tuple(frozenset(f"{path.removesuffix('.md')}.md" for path in side) for side in zip(*rows, strict=True)) or (
            frozenset(), frozenset())

    @functools.cache  # noqa: B019 - it lives as long as one audit
    def stood(self, path: str, revision: int) -> bool | None:
        """Whether the store had a page at ``path`` just before the commit of ``revision``. None where its trail does not say."""
        (reset,) = self._conn.execute(
            f"SELECT coalesce(max(revision), 0) FROM store_audit WHERE {RESETS_EVERY_LIFE} AND revision < ?",  # noqa: S608
            (revision,)).fetchone()
        before = self._conn.execute(
            f"SELECT {ENDS_A_LIFE} FROM store_audit WHERE path = ? AND revision < ? AND revision >= ? "  # noqa: S608
            f"AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE}) ORDER BY revision DESC, seq DESC LIMIT 1", (path, revision, reset)).fetchone()
        if before == (0,):
            return True
        later = self._conn.execute(
            f"SELECT {ENDS_A_LIFE}, origin FROM store_audit WHERE path = ? AND revision >= ? "  # noqa: S608
            f"AND ({BEGINS_A_LIFE} OR {ENDS_A_LIFE}) ORDER BY revision, seq LIMIT 1", (path, revision)).fetchone()
        if later is not None and later[0]:
            return True  # what a later commit took away was there
        if later is not None and later[1] == Origin.OUTSIDE_EDITOR:
            return None  # the file of a person may have stood there before the store took it
        if before is not None or not reset:
            return False
        # A store that took over a vault of files has no row for each of them.
        return None if later is not None else self._conn.execute(
            "SELECT 1 FROM store_pages WHERE path = ?", (path,)).fetchone() is not None

    # --- the page that a request names --------------------------------------------------------

    def target(self, asked: str, path: str, text: str, revision: int | None) -> str | None:
        """What sets the page at ``path``, which had ``text`` before the save of ``revision``, apart from the one that Python's
        writer changes for the name ``asked``.

        None where nothing does, `OTHER_TARGET`, or `TARGET` where that cannot be told. The steps are those of
        `page_names.resolve_page`: a reference, a path, a short id, a title, a file name, an identity without its scheme.
        """
        raw, identity = asked.strip(), memory_refs.identity_from_markdown(text)
        if revision is None or not raw or self.loose is None:
            return TARGET
        if memory_refs.names_reference(raw):
            wanted = memory_refs.parse_memory_ref(raw)
            return TARGET if wanted is None else self._alone(identity) if wanted == identity else OTHER_TARGET
        spellings = page_names.path_spellings(raw)
        for spelled in spellings:
            if spelled == path:
                return None
            if (stands := self._stood_somewhere(spelled, revision)) is not False:
                return OTHER_TARGET if stands else TARGET
        head = page_ids.id_head(identity, path)
        if page_ids.is_page_id(raw) and raw.partition(".")[0] == head:
            return self._alone(identity)
        key, titled = vault.title_key(raw), [*self.titled(raw, revision, path).values()]
        title = vault.display_title_from_bytes(text.encode(), path)
        if title and vault.title_key(title) == key:
            return TARGET if titled else None
        if titled:  # a page with the title comes before one with the file name
            return OTHER_TARGET if True in titled else TARGET
        name = vault.wikilink_page_key(raw)
        if name == _stem(path):
            return TARGET if self.namesakes(path, revision) - {False} else None
        if raw == head or identity is not None and memory_refs.normalize_id(raw) == identity:
            return self._alone(identity)
        # A vault can stand on a disk that takes two spellings of a path for one. The core takes no name with such a mark.
        is_alike = vault.vault_name_key(path) in {vault.vault_name_key(spelled) for spelled in spellings}
        return TARGET if is_alike or {*raw} & {*"[]|#\\"} else OTHER_TARGET

    def namesakes(self, path: str, revision: int) -> set[bool | None]:
        """For each other page that ever had the file name of ``path``: whether it stood just before ``revision``."""
        if self.loose is None:
            return {None}
        name = _stem(path)
        return {self._stood_somewhere(each, revision) for each in self._like(name, None)
                if each != path and _stem(each) == name and lexstore.page_membership(each)[1]}

    def _stood_somewhere(self, path: str, revision: int) -> bool | None:
        """`stood`, but None for a file outside the store too: nothing says since when that one stands."""
        return None if path in self.loose else self.stood(path, revision)

    def _alone(self, identity: str | None) -> str | None:
        """What is open where a request names a page by the ``identity`` that it has: whether a copy of it has the same."""
        return TARGET if identity is not None and self.by_identity.get(identity, "") is None else None

    def titled(self, title: str, revision: int, but: str) -> dict[str, bool | None]:
        """For each page but one that has ``title`` now: whether it certainly stood with it just before ``revision``."""
        key = vault.title_key(title)
        rows = self._conn.execute(
            "SELECT path, s.revision FROM wikilink_keys JOIN pages AS p USING (path) LEFT JOIN store_pages AS s USING (path) "
            "WHERE title_key = ? AND p.in_vault = 1 AND path != ?", (key, but)).fetchall()
        # A page that waits for its rows may have lost the title that they still give it.
        waiting = derivation.pending_paths(self._conn, [path for path, _held in rows])
        found = {path: (path not in waiting and stands and held is not None and held < revision) or None
                 for path, held in rows if (stands := self.stood(path, revision)) is not False}
        return found | {path: None for path, held in (self.loose or {}).items()
                        if path != but and held and vault.title_key(held) == key}

    # --- links --------------------------------------------------------------------------------

    def page(self, target: str, revision: int | None, own: str | None = None) -> str | None:
        """The one page that ``target`` certainly led to for Python's writer, or None.

        ``own`` is the page that the save of ``revision`` made new, which its links can already name.
        """
        pages, is_certain = self._named(_name_of(target), revision, own)
        return pages[0] if is_certain and len(pages) == 1 else None

    def judge(self, asked: str, saved: str, revision: int | None, own: str | None = None) -> str | None:
        """What sets the ``saved`` target of a link apart from the one that Python writes for the ``asked`` one.

        None where nothing does, `LINK_ELSEWHERE`, or the reason why that cannot be told.
        """
        name, written = _name_of(asked), _name_of(saved)
        if revision is None or not name or _is_named_otherwise(name) or vault.split_wikilink_target(asked)[0].endswith("/"):
            return UNNAMED
        pages, is_certain = self._named(name, revision, own)
        if not pages:
            return LINK_ELSEWHERE if written != name and self._cannot_be(name, written, revision, own) else UNNAMED
        if not is_certain:
            return TO_SEVERAL
        # Python leaves the name that several pages have as it is, and writes the path of the one that it finds.
        is_right = self.is_name_of(written, pages[0], revision, own) if len(pages) == 1 else written == name
        return None if is_right else LINK_ELSEWHERE

    def is_name_of(self, written: str, path: str, revision: int, own: str | None) -> bool:
        """Whether Python's writer names the page at ``path`` by ``written``: in a root vault, by a text that leads to no other."""
        return _names(written, path) and (written == path.removesuffix(".md") or bool(kbdir.managed_join("")) or not any(
            other == own or self.stood(other, revision) for other in self._like(written, own)
            if other != path and names_path(written, other) and lexstore.page_membership(other)[1]))

    def _named(self, name: str, revision: int | None, own: str | None) -> tuple[tuple[str, ...], bool]:
        """The pages that have ``name`` as their path or file name, and whether Python's writer found just these."""
        if revision is None or not name or _is_named_otherwise(name) or self.loose is None:
            return (), False
        for path in dict.fromkeys((f"{name}.md", f"{kbdir.managed_join(name)}.md")):
            stands = path in self.loose or path == own or self.stood(path, revision)
            if stands is not False:
                return (path,), bool(stands) and self._is_plain(path)
        if "/" in name:
            return (), False
        found = {path: path == own or self.stood(path, revision) for path in self._like(name, own)
                 if _stem(path) == name and lexstore.page_membership(path)[1]}
        pages = tuple(sorted(path for path, stands in found.items() if stands is not False or path in self.loose))
        return pages, all(found[path] and self._is_plain(path) for path in pages)

    def _is_plain(self, path: str) -> bool:
        """Whether a link to ``path`` leads there, and not to a page that left it, and the store knows since when it stood."""
        return path not in self.loose and path not in self._moves[0] and lexstore.page_membership(path)[1]

    def _like(self, name: str, own: str | None) -> set[str]:
        """The pages whose file name is the one of ``name``, in some spelling."""
        return {*self._by_stem.get(_stem_key(name), ()), *((own,) if own and _stem_key(own) == _stem_key(name) else ())}

    def _cannot_be(self, name: str, written: str, revision: int, own: str | None) -> bool:
        """Whether ``written`` leads to a page that never had ``name``, which no page has as its path or file name.

        A target that no page of the store has can be a file that is gone since.
        """
        if "/" in name or self.loose is None:
            return False
        pages = [path for path in self._like(written, own) if _names(written, path)]
        standing = [path for path in pages if path == own or self.stood(path, revision) is not False]
        return bool(standing) and self.loose.keys().isdisjoint(pages) and all(self._never_had(name, path, revision) for path in standing)

    def cannot_mean(self, asked: str, path: str, revision: int) -> bool:
        """Whether nothing by which a page is known led from ``asked`` to the page at ``path``, just before ``revision``."""
        name = _name_of(asked)
        return bool(name) and not _is_named_otherwise(name) and self._never_had(name, path, revision - 1)

    def _never_had(self, name: str, path: str, revision: int) -> bool:
        """Whether the page at ``path`` had ``name`` neither as its title nor, in any spelling, as a file name."""
        stored = self._conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (path,)).fetchone()
        if stored is None or stored[0] > revision or path in self._moves[1] or _stem_key(path) == _stem_key(name):
            return False
        title = vault.display_title_from_bytes(bytes(stored[1]), path)
        return not title or vault.title_key(title) != vault.title_key(name)

    # --- file names ---------------------------------------------------------------------------

    def in_the_way(self, folder: str, stem: str, revision: int, own: str) -> bool | None:
        """Whether a page of ``folder`` had the file name ``stem`` in some spelling before ``revision`` made ``own``.

        None where that is not known.
        """
        found = {self.stood(path, revision) for path in {*self._by_stem.get(vault.vault_name_key(stem), ())} - {own}
                 if vault.vault_name_key(path.rpartition("/")[0]) == vault.vault_name_key(folder)}
        if True in found or self.stood(own, revision) and _stem_key(own) == vault.vault_name_key(stem):
            return True
        return None if None in found or f"{folder}/{stem}.md" in self._moves[0] else False

    def of_episode(self, group: str, revision: int, *, own: str) -> list[str]:
        """The pages of the recaps of ``group`` that the store ever had before ``revision``."""
        return [path for path, in self._conn.execute(
            "SELECT DISTINCT path FROM store_audit WHERE path GLOB ? AND revision < ? AND path != ?",
            (f"*-ep{group}-*", revision, own))]


def name_in(style: str, title: str, prefix: str = "") -> str:
    """The name that ``title`` gives a page in a vault or a service of that ``style``, without the ``prefix`` that is a date."""
    fitted = vault.title_filename(title, prefix) if style == "title" else None
    return vault.slugify_with_truncation_check(title)[0] if fitted is None else fitted[0].removeprefix(prefix)


def _stem(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".md")


def _stem_key(path: str) -> str:
    return vault.vault_name_key(_stem(path))


def _names(written: str, path: str) -> bool:
    """Whether Python's writer names the page at ``path`` by ``written``: by its path, or in a root vault by the end of it."""
    if not kbdir.managed_join(""):
        return names_path(written, path)
    path = path.removesuffix(".md")
    return written in (path, kbdir.managed_relative(path))


class Places:
    """Where Python's writer files a new page, by the settings of the vault."""

    def __init__(self, conn: sqlite3.Connection, root: Path | None, names: Names) -> None:
        self._conn, self._root, self._names = conn, root, names

    def _is_as_it_was(self, revision: int | None, at: float | None, *, records: str | None = None) -> bool:
        """Whether no file of the vault's settings changed after the save of ``revision``, committed ``at`` that moment.
        ``records`` is a folder among them that holds no setting."""
        if self._root is None or revision is None or at is None:
            return False
        folder = kbdir.managed_join("_Schema")

        def is_setting(path: str) -> bool:
            return records is None or not path.startswith(f"{records}/")

        if any(is_setting(path) for (path,) in self._conn.execute(
                "SELECT path FROM store_audit WHERE path > ? AND path < ? AND revision > ?", (f"{folder}/", f"{folder}0", revision))):
            return False
        try:  # a change by hand that the store has not taken yet
            return all(path.stat().st_mtime <= at for path in (self._root / folder).rglob("*")
                       if path.is_file() and is_setting(path.relative_to(self._root).as_posix()))
        except OSError:
            return False

    def type_of(self, name: str, revision: int | None, at: float | None) -> note_types.NoteType | None:
        """The type of a note: a shipped one, or one of the vault's own that is still what it was at the save."""
        if (shipped := note_types.shipped_registry().types.get(name.strip().casefold())) is not None:
            return shipped
        if not self._is_as_it_was(revision, at):
            return None
        return note_types.Basis(self._root, owner_local=True).resolve(name).note_type

    def entity_type(self, name: str, revision: int | None, at: float | None) -> entity_types.EntityTypeDefinition | None:
        """The type of an Entity by the vault's registry where that is still what it was at the save, and else a shipped one."""
        is_sure = self._is_as_it_was(revision, at)
        return (entity_types.load_entity_types(self._root) if is_sure else entity_types.core_registry()).resolve(name)

    def relations(self, revision: int | None, at: float | None) -> tuple[relation_registry.RelationRegistry, bool]:
        """The vault's relations where they are still what they were at the save, and else the shipped ones; and which it is."""
        # An accepted suggestion leaves its own review among the settings, a moment after the commit.
        is_sure = self._is_as_it_was(revision, at, records=kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER)))
        return (relation_registry.load_registry(self._root) if is_sure else relation_registry.core_registry()), is_sure

    def of_entity(
        self, path: str, revision: int, args: Mapping[str, Any], definition: entity_types.EntityTypeDefinition, clock: Clock,
        left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the place of the page at ``path`` of the new Entity that ``args`` ask for, and whether another
        active Entity had its name, which Python makes no second page for unless the request says that it is another thing."""
        folder, title = kbdir.managed_join(entity_types.ENTITIES_FOLDER), str(args.get("name") or "").strip()
        if args.get("identity_decision") is None:
            holders = [stands and self._was_active(other, revision)
                       for other, stands in self._names.titled(title, revision, path).items()
                       if stands is not False and other.startswith(f"{folder}/")]
            if True in holders:
                yield TAKEN_NAME
                return
            left.extend([PLACE] * (None in holders))
        slug = args.get("slug")
        if slug is None and self._root is None:
            left.append(PLACE)
            return
        styles = (None,) if slug is not None else dict.fromkeys((vault.derived_filename_style(self._root)[0], *vault.FILENAME_STYLES))
        by_style = {style: [(name_in(style, title) if style else str(slug), "")] for style in styles}
        yield from self._of_place(path, f"{folder}/{definition.folder}", by_style, revision, clock, left)

    def _was_active(self, path: str, revision: int) -> bool | None:
        """Whether the Entity at ``path`` was active just before ``revision``. None where its page changed since."""
        row = self._conn.execute("SELECT frontmatter_json, revision FROM store_pages WHERE path = ?", (path,)).fetchone()
        if row is None or row[1] >= revision:
            return None
        # The one status under which an Entity answers to its name (`entity_candidates.resolve_entity_candidate`).
        return str(json.loads(row[0] or "{}").get("status") or "").casefold() == "active"

    def _of_place(
        self, path: str, folder: str, by_style: Mapping[str | None, Iterable[tuple[str, str]]], revision: int, clock: Clock,
        left: list[str], *, is_word: bool = False,
    ) -> Iterator[str]:
        """What is wrong with the ``folder`` and the file name of a new page at ``path``. ``by_style`` has the names that the
        writer can give it, those of the style that the service has now first. ``is_word``: the folder is one of the registry."""
        stands, _, name = path.rpartition("/")
        wrong = []
        if vault.vault_name_key(stands) != vault.vault_name_key(folder):
            if is_word:
                left.append(PLACE)
            else:
                wrong.append(OTHER_FOLDER)
        elif stands != folder:
            left.append(PLACE)  # a folder of the vault can have another spelling
        verdicts = [self.of_a_name(stands, name.removesuffix(".md"), each, revision, path, style=style)
                    for style, each in by_style.items()]
        if TAKEN_NAME in verdicts:
            yield TAKEN_NAME
        elif (verdict := verdicts[0]) == OTHER_NAME and all(each == OTHER_NAME for each in verdicts):
            wrong.append(verdict)
        elif verdict is not None:  # a number, or a name in the style that the service was not set to
            left.append(PLACE if verdict == OTHER_NAME else verdict)
        if wrong and not self._is_as_it_was(revision, clock.at):
            left.append(SETTINGS_CHANGED)
        else:
            yield from wrong

    def of_note(
        self, path: str, revision: int, title: str, definition: note_types.NoteType | None, stored: Mapping[str, Any],
        older: str | None, clock: Clock, left: list[str], *, is_replaced: bool = False,
    ) -> Iterator[str]:
        """What is wrong with the place of the new note at ``path``, whose header has the values ``stored``.

        ``is_replaced``: the journal of the save holds an earlier text of ``path``. A store that took over a vault of files
        has no row for a page that it found there, so its trail alone does not tell that a new note was written over one.
        """
        if is_replaced:
            yield TAKEN_NAME
            return
        try:
            if self._root is None or definition is None:
                raise ValueError("only the vault knows the type")
            today = vault.derived_filename_style(self._root)[0]
            by_style = {style: self._places_of(title, style, definition, stored, older, clock)
                        for style in dict.fromkeys((today, *vault.FILENAME_STYLES))}
            places = by_style[today]
        except (AssertionError, LookupError, OSError, TypeError, ValueError):  # what the writer needs is not there any more
            places = []
        if not places:
            left.append(PLACE)
            return
        is_word = definition.partition == "domain" and layout.of(self._root) is not layout.Layout.ROOT
        names = {style: [place[1:] for place in each] for style, each in by_style.items()}
        yield from self._of_place(path, places[0][0], names, revision, clock, left, is_word=is_word)

    def of_a_name(
        self, folder: str, stem: str, plains: Iterable[tuple[str, str]], revision: int, own: str, *, style: str | None = None,
    ) -> str | None:
        """What is wrong with the file name ``stem`` of the page ``own``, or why that cannot be told. ``plains`` are the names
        that the writer can have given it, each with the date that it begins with, before it looked for another page with that
        name. ``style``: the one of a source's name, which is not always the one of the vault's notes."""
        plains = list(plains)
        if stem in {plain for plain, _ in plains}:
            taken = self._names.in_the_way(folder, stem, revision, own)
            return TAKEN_NAME if taken else PLACE_NUMBER if taken is None else None
        if (number := _NUMBER.search(stem)) is None:
            return OTHER_NAME
        last = int(number[1] or number[2])
        plains = [each for each in plains if stem == self._numbered(*each, last, style)]
        if any(all(self._names.in_the_way(folder, self._numbered(*each, before, style), revision, own)
                   for before in range(1, last)) for each in plains):
            return None
        return PLACE_NUMBER if plains else OTHER_NAME  # another page, a title or a page that moved holds the name

    def _places_of(
        self, title: str, style: str, definition: note_types.NoteType, stored: Mapping[str, Any], older: str | None, clock: Clock,
    ) -> list[tuple[str, str, str]]:
        """What `_place` gives for each day that the save can have had, with the name that ``title`` gives in ``style``."""
        return [self._place(title, style, definition, stored, older, day) for day in sorted(clock.days())]

    def _place(
        self, title: str, style: str, definition: note_types.NoteType, stored: Mapping[str, Any], older: str | None, day: str,
    ) -> tuple[str, str, str]:
        """The folder and the file name of a note that Python's writer makes on ``day``, and how a dated name begins."""
        started = str(stored["started"]) if stored.get("started") else None
        prefix = note._stem_prefix(definition, started=started, date_iso=day)
        topics = stored.get("topics")
        placed = note._place(
            vault_root=self._root, definition=definition, project=stored.get("project"), domain=stored.get("domain"),
            slug=name_in(style, title, prefix),
            medium=stored.get("medium"), started=started, date_iso=day, project_registry=note._load_keys(self._root),
            home_set=homes.load(self._root), topics=topics if isinstance(topics, list) else (), predecessor=older)
        return vault.relative_posix(placed.folder, self._root), placed.stem, prefix

    def _numbered(self, plain: str, prefix: str, number: int, style: str | None) -> str:
        if number < 2:
            return plain
        style = style or vault.derived_filename_style(self._root)[0]
        if layout.of(self._root) is layout.Layout.ROOT and style == "title":
            fitted = vault.fit_filename(plain.removeprefix(prefix), date_prefix=prefix, number=number)
            if fitted is not None:
                return fitted[0]
        return vault.numbered_stem(plain, number)

    def of_recap(
        self, path: str, revision: int, recap: episode_capture.Recap, clock: Clock, left: list[str], *, is_own: bool,
    ) -> Iterator[str]:
        """What is wrong with the place of the new page of ``recap`` at ``path``. ``is_own``: the request named no episode."""
        folder, _, name = path.rpartition("/")
        if folder != recap_folder.shared_folder():
            yield OTHER_FOLDER
        others = self._names.of_episode(recap.group, revision, own=path)
        if others and is_own:
            yield OTHER_EPISODE  # a new conversation gets a key that no other one has
        elif any(self._names.stood(other, revision) for other in others):
            left.append(EPISODE_PAGES)  # its page was replaced, or else this recap belongs in it
        if (parts := episode_capture.filename_parts(name)) is None:
            yield OTHER_NAME
            return
        try:
            made = dt.datetime.strptime(parts[1], "%Y%m%dt%H%M%S%f").replace(tzinfo=dt.UTC).timestamp()
        except ValueError:
            yield OTHER_NAME
            return
        is_near = clock.at is None or abs(clock.at - made) <= FRESH_SECONDS + 1
        plain = f"{clock.right_day(name[:10])}-{recap.slug_at(parts[1])}"
        stem = name.removesuffix(".md")
        if stem != plain and stem.startswith(f"{plain}-") and stem.removeprefix(f"{plain}-").isdecimal():
            left.append(PLACE_NUMBER)
        elif stem != plain or not (is_near or others):  # the order of a recap comes after that of the one before it
            yield OTHER_NAME


def with_reasons(verdicts: Iterable[str | None], left: list[str]) -> list[str]:
    """The classes among ``verdicts`` of `Names`. Its reasons go to ``left``."""
    found = [verdict for verdict in verdicts if verdict is not None]
    left.extend(verdict for verdict in found if ":" not in verdict)
    return [verdict for verdict in found if ":" in verdict]
