"""Whether a save of the save core did what its request asked (OpenSpec change `move-the-evermatter-core-to-rust`, D12).

The other checks of the audit ask whether the store follows from the bytes that a save committed. This one asks whether
those bytes, or the values of the row, follow from the request. It has a rule only where the request alone settles the
answer, and each rule holds for every right save, whichever program made it:

- Every other page that the save wrote gained the link that its request explains, and nothing else (`save_audit_others`).
- The page that an observation, an edit or a replacement changed is the one that Python finds by the name in the request, and
  a row stands in the collection, and is the row, that its request names (`save_audit_row`).
- An observation, an edit that replaces text, a new note, a note that replaces another, a recap: the page, header and body,
  is the one that Python's own writer makes of the request and the earlier page (`save_audit_pages`), and a new page stands
  where that writer files it (`save_audit_names`). A replaced note has the mark of that and is otherwise as it was. The
  relations of an observation stand in the store, and no other one; a page of which they alone changed has every byte that it
  had. A recap is about the pages of its request.
- A new Entity: the page is the one that Python's own writer makes of the request and of the type, it stands where that writer
  files it, and no other active Entity had its name, unless the request says that it is another thing (`save_audit_entities`).
- An accepted suggestion: the page gained the one relation line that the suggestion stands for (`save_audit_accepts`).
- A source and evidence: the page is the one that Python's own writer makes of the request and of the file that the journal
  names, the file has the hash that the request asks for, both stand where that writer files them, and the vault had
  neither the file nor the text before (`save_audit_files`).
- A move of a page: the page that the request names stands at the path that it names, with the text that Python's own writer
  makes of the earlier one, and each page that led to it does so again (`save_audit_moves`).
- A deletion: the page that the request names stands in the bin with every byte, and the file beside it says where it was and
  which links broke, all of them with the caller's leave. A page that comes back has the bytes that it was deleted with, and
  stands where it was or where the request puts it (`save_audit_bin`).
- The classes of a page: it has those that the request names, or the text from before the change that the request takes back,
  and no other byte changed. The record beside the store takes this change back too (`save_audit_classes`).
- A registry of the vault and the folders of a project: the text is the one that Python makes of the earlier one and the request,
  and the version that the save replaced is kept beside it (`save_audit_registries`).
- An exported pack: its zip has the parts that the request chose, as Python makes them of the pages of that moment, and nothing
  else. The reply told the caller every name, address and mark in it, and the caller had accepted each (`save_audit_packs`).
- A row and a plan item: each value of the request is the stored one, from the date that the request gives, and every other
  value is one of Python's defaults in a new row, and the earlier one in a row that was there.

Which arguments of a request have a rule stands in one table (`save_audit.JUDGED`). A save with an argument that the table does
not have is not judged, and the core never gets one (`save_route.not_ready`).

What a rule cannot settle is counted by reason: an unknown thing is never called a difference, because the owner would then
switch a sound command off, and never called equal. The target of a link is such a thing where the trail of the store does
not say which pages had that name at that moment, or where the name is a title; the words around it, those that it shows, its
anchor and its place are judged. So is a word that only the vault's own registry knows.

The request and the earlier text come from the save's journal. The text that the save left stands in the store, in the
journal of the core's next save of the page, or in the entry that the next change of the page left in its history. The hash
in the trail of the store proves each of them.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import (
    compiled_history,
    kbdir,
    memory_refs,
    page_ids,
    pointer_write,
    public_tools,
    relation_registry,
    unit_edges,
    vault,
)
from .collection_store import timeline
from .save_audit import (
    ANOTHER_RELEASE,
    JUDGE_FAILED,
    JUDGED,
    NO_JOURNAL,
    Order,
    edit_operation,
    raised_at,
)
from .save_audit_accepts import of_suggestion, with_accepted
from .save_audit_bin import Bin
from .save_audit_classes import Classes
from .save_audit_edits import with_field_set, with_section_changed, with_tags_set
from .save_audit_entities import NEW_ENTITY, entity_page
from .save_audit_files import FILE_UNASKED, NO_ARGUMENT_RULE, UNPACKED, KeptFiles
from .save_audit_moves import Moves
from .save_audit_names import (
    LINK_ELSEWHERE,
    OTHER_EPISODE,
    OTHER_VERSION,
    TAKEN_NAME,
    Names,
    Places,
    with_reasons,
)
from .save_audit_others import OtherPages
from .save_audit_packs import Packs
from .save_audit_pages import (
    ASKED_FORM,
    ASKED_TEXT,
    EARLIER_MISSTATED,
    EARLIER_TEXT,
    EARLIER_UNSAID,
    PYTHON_REFUSES,
    REPLACED_HEADER,
    REPLACED_NOTE,
    REPLACED_TEXT,
    SECTION,
    Clock,
    JudgeLink,
    Naming,
    NewNote,
    Page,
    Unsettled,
    Wrong,
    are_the_pages,
    cited_sources,
    difference,
    filled,
    linked,
    marked_replaced,
    names_path,
    recap_of,
    recap_page,
    with_observation,
    with_sources_of,
    with_text_replaced,
)
from .save_audit_registries import Registries
from .save_audit_row import PAST_VALUE, StoredRow, StoredRows, same, wanted
from .save_audit_saves import Save, made_ms, request_of
from .save_audit_units import (
    NamedUnits,
    Replacement,
    with_unit_changed,
    with_unit_linked,
    with_unit_replaced,
)
from .save_state_accept import OPERATION as ACCEPTED
from .semantic_language_registry import normalize_label
from .structured_collections import parse_row_ref

#: What a save did with the relations of its request, and with the values of its row.
LINKS_LOST = "links:not_as_asked"
#: The pages that a recap is about, which the service keeps with its page.
OTHER_ABOUT = "about:not_as_asked"
VALUE_LOST, VALUE_CHANGED, UNASKED_VALUE, OTHER_VALUE, ROW_BODY = (
    "row.value:missing", "row.value:changed", "row.value:not_asked", "row.other_value:changed", "row.body:changed")
#: A value that took effect at another time than its request says, or at one that it does not say.
ROW_TIME = "row.effective_at:not_as_asked"
#: Why a link in a value of a row cannot be judged: the vault can have led its name to the page that the row names.
LINKED_VALUE = "linked_value"
#: The move of a page. Its own rule judges the pages that led there, whose text it changes.
_MOVE = "files.move"
#: The export of a pack. The file that it leaves is the pack, and no page stands beside that.
_EXPORT = "pack.export"
#: The operations whose own rule judges every page that the save changed.
_WHOLE = frozenset(  # nosemgrep: ep-word-set -- the operations of the write door, which the registry declares
    {_MOVE, "schema.save", "schema.restore", "schema.bind_project", "schema.unbind_project"})


class Asked:
    """Judges the saves of one audit by what each was asked for."""

    def __init__(
        self, conn: sqlite3.Connection, order: Order, saves: Iterable[Save], manifest: Callable[[str, str], Any],
        trail: Mapping[int, Iterable[str]] | None = None,
    ) -> None:
        """``trail``: the pages that the store's trail has at the revision of each save."""
        self._conn, self._order = conn, order
        root, records = (None, None) if order is None else (
            Path(order.vault), Path(order.journals).with_name(pointer_write.STORE))
        self._names = Names(conn, root)
        self._places = Places(conn, root, self._names)
        self._rows = StoredRows(conn, self._names, manifest)
        self._others = OtherPages(conn, root, self._names, self._left, self._stood, trail or {})
        self._files = KeptFiles(conn, self._names, self._places, self._left, self._proves, self._committed)
        self._moves = Moves(conn, self._names, self._others, self._left, self._proves, self._stood)
        self._bin = Bin(conn, root, self._names, self._moves, self._committed, order is not None and order.is_check)
        self._classes = Classes(root, records, self._moves, self._left, self._committed)
        self._packs = Packs(conn, order, self._names, self._left, manifest)
        registries = Registries(conn, root, self._others, self._left, self._stood)
        #: The save of the core that replaced a page, by the page and the revision that it replaced.
        self._next = {(path, revision): save.token for save in saves for path, (revision, _sha256) in save.replaced.items()}
        self._rules: dict[str, Callable[..., Iterator[str]]] = {  # nosemgrep: ep-word-dict -- the commands and operations that have a rule
            "add_observation": self._observation,
            "edit_note": self._edit,
            "create_note": self._note,
            "supersede_note": self._note,
            "save_episode": self._recap,
            "add_record": self._row,
            "edit_record": self._row,
            "add_plan_item": self._row,
            "edit_plan_item": self._row,
            "save_source": self._files.source,
            "save_evidence": self._files.evidence,
            _MOVE: self._moves.move,
            "files.delete": self._bin.delete,
            "files.recover": self._bin.recover,
            "files.classify": self._classes.classify,
            _EXPORT: self._packs.export,
            NEW_ENTITY: self._entity,
            ACCEPTED: self._accepted,
            "schema.save": registries.save,
            "schema.restore": registries.restore,
            "schema.bind_project": registries.bind,
            "schema.unbind_project": registries.unbind,
        }

    def save(self, save: Save, revision: int | None) -> dict[str, Any]:
        """The classes of ``save``, committed at ``revision``, and what of it no rule settles; or why it was not judged."""
        if save.command == NO_JOURNAL:
            return {"unchecked": "no_request"}
        command, request, earlier = self._request(save)
        rule = self._rules.get(command)
        if rule is None:
            return {"unchecked": "no_rule"}
        if made_ms(save.token) < self._order.release_ms:
            return {"unchecked": ANOTHER_RELEASE}
        file = None if command == _EXPORT else self._files.file_of(save, revision)
        if file is not None:  # the reply names the file, and a rule reads the page beside it
            if file.is_unpacked:
                return {"unchecked": UNPACKED}
            save = replace(save, path=file.page, wrote=save.wrote - {file.path})
        left: list[str] = []
        # The journal names each file that the save placed, also one that no page names. The reply says which one is asked for.
        placed = {file.path} if file is not None else {save.path} if command == _EXPORT else set()
        unasked = save.originals.keys() - placed if save.path is not None else ()
        classes = [FILE_UNASKED] if unasked else []
        try:
            if command not in _WHOLE:
                classes.extend(self._others.judge(save, request, earlier, revision, left))
            if (why := _without_a_rule(command, request)) is not None:
                raise Unsettled(why)
            for name in rule(save, request, left, earlier, revision):
                classes.append(name)
        except Unsettled as why:
            if not classes:
                return {"unchecked": str(why)}
            left.append(str(why))  # what was found before that stands
        except Wrong as why:
            classes.append(str(why))
        except MemoryError:
            raise
        except Exception as error:  # noqa: BLE001 - what was found before the error is a difference all the same
            if not classes:
                raise
            left.append(JUDGE_FAILED)
            return {"classes": list(dict.fromkeys(classes)), "unjudged": sorted(set(left)), "error": raised_at(error)}
        return {"classes": list(dict.fromkeys(classes)), "unjudged": sorted(set(left))}

    def _request(self, save: Save) -> tuple[str, dict[str, Any], dict[str, str]]:
        """What the caller of ``save`` called and asked for, and the text of each page that it replaced. The write door has one
        command for several operations, each with arguments of its own, so there the operation is what was called."""
        args, earlier = request_of(self._order, save.token)
        if isinstance(args.get("operation"), str) and isinstance(args.get("arguments"), dict):
            return args["operation"], args["arguments"], earlier
        return save.command, args, earlier

    def _target(self, args: Mapping[str, Any], path: str, text: str, revision: int | None, left: list[str]) -> Iterator[str]:
        """Whether the page at ``path``, which had ``text``, is the one that the request names to be changed or replaced."""
        yield from with_reasons([self._names.target(_text(args, "note"), path, text, revision)], left)

    # --- the text of a page -------------------------------------------------------------------

    def _observation(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        text = _text(args, "text").strip()
        before, now = self._sides(save, earlier, revision, left)
        yield from self._target(args, save.path, earlier[save.path], revision, left)
        if before.header is None:
            raise Unsettled("header_form")
        if (added := _added(before.below, now.below)) is None:
            yield EARLIER_TEXT
            return
        text, said = linked(text, "\n".join(added), self._judge(revision))
        yield from with_reasons(said, left)
        rest = iter(added)
        if not all(any(line.strip() in more for more in rest) for line in filled(text)):
            yield ASKED_TEXT
            return
        asked = _links(args)
        found = self._relations_of(revision)
        if asked:
            is_line = sum(line != SECTION for line in added) == 1
            if is_line and not found and self._only_cites(asked, now, revision) and (
                    citing := with_sources_of(before, now, len(asked))) is not None:
                before = citing  # a unit of one line that only cites sources adds them to those of its page
                left.append("header")
            else:
                yield from self._relations(asked, found, left, revision)
        elif found:
            yield LINKS_LOST  # a link in the text of a unit makes none
        pages = list(with_observation(before, now, args, text, added, self._clock(save, revision, left)))
        # The unit can have one of two places, where only the vault's registry says which.
        page, unread = next((each for each in pages if Page.of(each[0]).below == now.below), pages[0])
        left.extend(unread)
        yield from difference(page, now.whole, missing=ASKED_FORM, owned=("updated",))

    def _relations(
        self, asked: set[tuple[str, str]], found: list[tuple[str, str, str]], left: list[str], revision: int | None,
    ) -> Iterator[str]:
        """Whether the relations that a save ``found`` room for in the store are the ones that it was ``asked`` for.

        A relation follows its page or its unit to another place. `Names.page` settles no name of a page that moved, and
        a unit that moved since can have left the page that was asked for.
        """
        shipped = relation_registry.core_registry()
        labels, others = {label for label, _ in asked}, {label for label, *_ in found}
        is_known = all(shipped.resolve(label).canonical == label for label in labels | others)
        if not 0 < len(found) <= len(asked) or (is_known and labels != others):
            yield LINKS_LOST
            return
        wanted = {(label, self._names.page(page, revision), page.partition("#")[2]) for label, page in asked}
        certain, others = {page for _, page, _ in wanted if page is not None}, {page for _, page, _ in found}
        # A file that was kept is cited by the page beside it, which has its name and more.
        lost = [page for page in certain - others if not any(other.startswith(page.removesuffix(".md")) for other in others)]
        if all(page is not None for _, page, _ in wanted):
            lost += others - certain if certain <= others else ()
            if is_known and certain == others:
                lost += {each[:2] for each in wanted} ^ {each[:2] for each in found}
        if lost and not self._units_moved(revision):
            yield LINKS_LOST
        elif wanted != set(found):  # a title, a name that several pages have, or a word of the vault's own registry
            left.append("links")

    def _only_cites(self, asked: set[tuple[str, str]], now: Page, revision: int | None) -> bool:
        """Whether each relation can cite a source, and ``now`` cites those that name one page for certain."""
        shipped = relation_registry.core_registry()
        return (all(shipped.resolve(label).definition is None or shipped.has_label(label, "sources") for label, _ in asked)
                and all(any(names_path(source, page) or source.startswith(page) for source in cited_sources(now))
                        for page in self._certain_pages((page for _, page in asked), revision)))

    def _relations_of(self, revision: int | None) -> list[tuple[str, str, str]]:
        """The kind, the page and the unit of each relation that the commit of ``revision`` added."""
        return self._conn.execute(
            "SELECT r.relation_type, coalesce(u.parent_path, r.target_page_path), coalesce(u.anchor, '') "
            "FROM store_relationship_history AS h JOIN store_relationships AS r ON r.id = h.relationship_id "
            "LEFT JOIN store_unit_ids AS u ON u.id = r.target_unit_id WHERE h.revision = ? AND h.action = 'add'", (revision,),
        ).fetchall()

    def _units_moved(self, revision: int | None) -> bool:
        """Whether a unit that a relation of ``revision`` leads to can have another place since: it then has an older
        reference, and its page was written again."""
        return self._conn.execute(
            "SELECT 1 FROM store_relationship_history AS h JOIN store_relationships AS r ON r.id = h.relationship_id "
            "JOIN store_unit_ids AS u ON u.id = r.target_unit_id JOIN store_unit_aliases AS a ON a.unit_id = u.id "
            "JOIN store_audit AS t ON t.path = u.parent_path AND t.revision > h.revision WHERE h.revision = ? LIMIT 1",
            (revision,)).fetchone() is not None

    def _edit(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        before, now = self._sides(save, earlier, revision, left)
        yield from self._target(args, save.path, earlier[save.path], revision, left)
        if page_ids.is_page_id(name := args["note"].strip()) and not page_ids.guard_matches(name, _sha256(earlier[save.path])):
            yield OTHER_VERSION  # a short id says which text its caller read, and Python refuses an edit of another one
        clock = self._clock(save, revision, left)
        if args["action"] in ("set_tags", "set_fields"):
            asked, key = (with_tags_set(before, now, args, clock) if args["action"] == "set_tags" else
                          with_field_set(before, now, args, clock, Path(self._order.vault), left))
            yield from difference(asked, now.whole, missing=EARLIER_TEXT, owned=("updated", key))
            return
        if args["action"] in ("edit_observation", "supersede_observation", "link_observation"):
            yield from self._unit_edit(save, args, left, before, now, revision, clock)
            return
        if args["action"] == "replace_section":
            asked, said = with_section_changed(
                before, now, args, _text(args, "heading"), _text(args, "new_text"), clock, self._judge(revision))
        else:
            asked, said = with_text_replaced(before, now, [
                (_text(edit, "old_text"), _text(edit, "new_text"), bool(edit.get("replace_all")))
                for edit in args.get("edits") or [args]], clock, self._judge(revision))
        yield from with_reasons(said, left)
        if asked.below != now.below:
            yield REPLACED_TEXT
        yield from difference(replace(asked, below=now.below).whole, now.whole, owned=("updated",))

    def _accepted(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        before, now = self._sides(save, earlier, revision, left)
        clock = self._clock(save, revision, left)
        page, said, line = with_accepted(before, now, clock, self._judge(revision))
        yield from with_reasons(said, left)
        registry, is_sure = self._places.relations(revision, clock.at)
        yield from of_suggestion(
            args, save.path, earlier[save.path], line, self._names, registry, revision, left, is_sure=is_sure)
        if page.below != now.below:
            yield REPLACED_TEXT
        yield from difference(replace(page, below=now.below).whole, now.whole, owned=("updated",))

    def _unit_edit(
        self, save: Save, args: Mapping[str, Any], left: list[str], before: Page, now: Page, revision: int | None, clock: Clock,
    ) -> Iterator[str]:
        """An edit that names one observation of the page."""
        held = self._held_at(save)
        if args.get("expected_revision") not in (None, held[0]):
            yield OTHER_VERSION
        units = NamedUnits(before, now, save.path, *held)
        if args["action"] == "link_observation":
            page, name, is_line = with_unit_linked(units, args, clock)
            asked = _links(args)
            if is_line and not self._relations_of(revision) and self._only_cites(asked, now, revision):
                raise Unsettled("unit_links")  # Python adds the sources of a line to those of its page
            yield from self._has_links(save, name, asked, left, revision, is_all=False)
            left.extend(units.unread)
            yield from self._one_of([page], now, left)
            return
        if args["action"] == "supersede_observation":
            replaced = with_unit_replaced(units, args, _text(args, "text"), clock, self._judge(revision))
            yield from with_reasons(replaced.said, left)
            yield from self._replaces(units, replaced, _links(args), left, revision)
            left.extend(units.unread)
            yield from self._one_of([replaced.page], now, left)
            return
        pages, said = with_unit_changed(units, args, _text(args, "text"), clock, self._judge(revision))
        yield from with_reasons(said, left)
        if args.get("links") is not None:
            unit = units.unit(args["observation"], by_name=False)
            edited = units.after(unit and unit.anchor)
            yield from self._has_links(save, edited and edited.anchor, _links(args), left, revision, is_all=True)
        elif self._conn.execute("SELECT 1 FROM store_relationship_history WHERE revision = ?", (revision,)).fetchone():
            yield LINKS_LOST  # an edit that names no link changes none
        left.extend(units.unread)
        yield from self._one_of(pages, now, left)

    def _has_links(
        self, save: Save, name: str | None, asked: set[tuple[str, str]], left: list[str], revision: int | None, *, is_all: bool,
    ) -> Iterator[str]:
        """Whether the unit ``name`` has the links that it was ``asked`` to have, since the commit of ``revision``: these and no
        other one where the request names them all (``is_all``), and else these beside the ones that it had."""
        changed = self._conn.execute(
            "SELECT s.parent_path, s.anchor, h.action, r.relation_type "
            "FROM store_relationship_history AS h JOIN store_relationships AS r ON r.id = h.relationship_id "
            "JOIN store_unit_ids AS s ON s.id = r.source_unit_id WHERE h.revision = ?", (revision,)).fetchall()
        is_changed = self._conn.execute(
            "SELECT 1 FROM store_audit WHERE path = ? AND revision > ?", (save.path, revision)).fetchone() is not None
        if name is None or is_changed and any((path, anchor) != (save.path, name) for path, anchor, *_ in changed):
            left.append("links")  # the unit has another place or name since
            return
        shipped = relation_registry.core_registry()
        replacing, _ = unit_edges.supersession_edge(shipped, name)
        if any((path, anchor) != (save.path, name) or action != "add" and (not is_all or relation == replacing)
               for path, anchor, action, relation in changed):
            yield LINKS_LOST  # another unit lost or got one, or this one lost what the request leaves alone
            return
        found, earlier = self._held_by(save.path, name, revision)
        if is_all:
            if any(shipped.resolve(label).definition is None for label, *_ in earlier):
                left.append("links")  # only the vault's registry knows whether an edit leaves it, or what the request calls it
                return
            found += [each for each in earlier if each[0] != replacing]  # an edit leaves what the unit replaced
        else:
            named = {(label, self._names.page(page, revision), page.partition("#")[2]) for label, page in asked}
            if earlier and any(page is None or shipped.resolve(label).canonical != label for label, page, _ in named):
                left.append("links")  # it can have had the one that is not among the new ones
                return
            found += [each for each in earlier if each in named]
        if asked:
            yield from self._relations(asked, found, left, revision)
        elif found:
            yield LINKS_LOST

    def _held_by(
        self, path: str | None, name: str, revision: int | None,
    ) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
        """The kind, the page and the unit of each relation that the unit ``name`` of ``path`` had after the commit of
        ``revision``: those that this commit added, and the others."""
        held = self._conn.execute(
            "SELECT r.relation_type, coalesce(u.parent_path, r.target_page_path), coalesce(u.anchor, ''), r.created_revision "
            "FROM store_unit_ids AS s JOIN store_relationships AS r ON r.source_unit_id = s.id "
            "LEFT JOIN store_unit_ids AS u ON u.id = r.target_unit_id WHERE s.parent_path = ? AND s.anchor = ? "
            "AND r.created_revision <= ? AND (r.retired_revision IS NULL OR r.retired_revision > ?)",
            (path, name, revision, revision)).fetchall()
        return [each[:3] for each in held if each[3] == revision], [each[:3] for each in held if each[3] != revision]

    def _replaces(
        self, units: NamedUnits, made: Replacement, asked: set[tuple[str, str]], left: list[str], revision: int | None,
    ) -> Iterator[str]:
        """Whether the store says that the new claim replaces the older one, once, and has the links that were ``asked`` for."""
        relation, _ = unit_edges.supersession_edge(relation_registry.core_registry(), made.older)
        edges = self._conn.execute(
            "SELECT s.anchor, t.anchor, s.parent_path = t.parent_path, t.parent_path, t.id, "
            # A unit with an older reference can have another name or place since its page was written again.
            "EXISTS (SELECT 1 FROM store_unit_aliases AS a WHERE a.unit_id IN (s.id, t.id)) "
            "AND EXISTS (SELECT 1 FROM store_audit AS w WHERE w.path IN (s.parent_path, t.parent_path) AND w.revision > h.revision) "
            "FROM store_relationship_history AS h JOIN store_relationships AS r ON r.id = h.relationship_id "
            "JOIN store_unit_ids AS s ON s.id = r.source_unit_id JOIN store_unit_ids AS t ON t.id = r.target_unit_id "
            "WHERE h.revision = ? AND h.action = 'add' AND r.relation_type = ?", (revision, relation)).fetchall()
        edge = next((each for each in edges if each[:3] == (made.newer, made.older, 1)), None)
        if edge is None:
            if any(each[5] for each in edges):
                left.append("links")
            else:
                yield LINKS_LOST
            return
        *_, path, target, _ = edge
        before = self._conn.execute(
            "SELECT s.anchor FROM store_relationships AS r JOIN store_unit_ids AS s ON s.id = r.source_unit_id "
            "WHERE r.target_unit_id = ? AND r.relation_type = ? AND s.parent_path = ? AND r.created_revision < ? "
            "AND (r.retired_revision IS NULL OR r.retired_revision >= ?)", (target, relation, path, revision, revision)).fetchall()
        if any(name in units.taken for name, in before):
            yield PYTHON_REFUSES  # another claim of the page had replaced it
        found = self._relations_of(revision)
        if (own := (relation, path, made.older)) not in found:
            yield LINKS_LOST
            return
        found.remove(own)
        if asked and not found and any(label == relation for label, _ in asked):
            left.append("links")  # the caller can have named the same relation
        elif asked:
            yield from self._relations(asked, found, left, revision)
        elif found:
            yield LINKS_LOST

    @staticmethod
    def _one_of(pages: list[str], now: Page, left: list[str]) -> Iterator[str]:
        """What sets the page ``now`` apart from one of the ``pages`` that Python can have made. Where the vault's registry
        says which one it is, a later one is the right one only for some registries."""
        asked = next((each for each in map(Page.of, pages) if each.below == now.below), Page.of(pages[0]))
        if len(pages) > 1 and asked.below != Page.of(pages[0]).below:
            left.append("unit_place")
        if asked.below != now.below:
            yield REPLACED_TEXT
        yield from difference(replace(asked, below=now.below).whole, now.whole, owned=("updated",))

    def _note(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        now = self._now(save, left, revision)
        older = None
        if save.command == "supersede_note":
            if (path := save.leaf.get("old_path")) not in earlier:
                raise Wrong(EARLIER_UNSAID)  # it replaced no note, or did not keep the text of the one that it replaced
            self._stood(earlier[path], path, save.replaced[path][0])
            yield from self._target(args, path, earlier[path], revision, left)
            older = path, Page.before(_with_line_feeds(earlier[path], left))
        title = _text(args, "title")
        content, said = linked(_text(args, "content"), now.below, self._judge(revision, save.path))
        yield from with_reasons(said, left)
        clock, own = self._clock(save, revision, left), str(save.path)
        naming = Naming(
            self._judge_source(revision, own), lambda target: self._names.page(target, revision, own),
            lambda targets: len(self._certain_pages(targets, revision)),
            lambda written, path: revision is not None and self._names.is_name_of(written, path, revision, own))
        note = NewNote(
            now, args, older, naming,
            lambda name: self._places.type_of(name, revision, clock.at), left, clock)
        yield from difference(note.text(title, content), now.whole)
        yield from self._places.of_note(
            save.path, revision, title, note.definition, now.values, None if older is None else older[0], clock, left,
            is_replaced=save.path in save.replaced)
        if older is None:
            return
        path, before = older
        if (text := self._left(path, revision, earlier[path])) is None:
            left.append("replaced_note_changed_since")
            return
        after = Page.of(_with_line_feeds(text, left))
        marked = Page.of(marked_replaced(before, after, own, clock, naming))
        if (marked.header, marked.marks) != (after.header, after.marks):
            yield REPLACED_HEADER
        if marked.below != after.below:
            yield REPLACED_NOTE

    def _entity(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        path = str(save.path)
        if path in earlier:
            yield TAKEN_NAME
            return
        now, clock = self._now(save, left, revision), self._clock(save, revision, left)
        definition = self._places.entity_type(_text(args, "entity_type"), revision, clock.at)
        if definition is None:
            raise Unsettled("entity_type")
        page, said = entity_page(
            now, args, definition, clock, self._judge(revision, path), lambda target: self._names.page(target, revision, path))
        yield from with_reasons(said, left)
        yield from difference(page, now.whole)
        yield from self._places.of_entity(path, revision, args, definition, clock, left)

    def _recap(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        _text(args, "subject")  # Python refuses a recap without it, and here its request was not kept in this form
        if save.about is not None:
            if not are_the_pages(args.get("about"), save.about):
                yield OTHER_ABOUT
            args = {**args, "about": list(save.about)}  # the digest in the header covers them
        if save.path in earlier:
            before, now = self._sides(save, earlier, revision, left)
            if not args.get("episode"):
                yield OTHER_EPISODE  # a conversation that has no key yet has no page either
        else:
            before, now = None, self._now(save, left, revision)
        clock = self._clock(save, revision, left)
        yield from difference(recap_page(before, now, args, left, clock), now.whole)
        if before is None:
            yield from self._places.of_recap(
                save.path, revision, recap_of(None, now, args, left), clock, left, is_own=not args.get("episode"))

    def _now(self, save: Save, left: list[str], revision: int | None) -> Page:
        """The new page of ``save``."""
        if (text := self._left(save.path, revision)) is None:
            raise Unsettled("changed_since")
        return Page.after(_with_line_feeds(text, left))

    def _sides(self, save: Save, earlier: Mapping[str, str], revision: int | None, left: list[str]) -> tuple[Page, Page]:
        """The page that ``save`` changed, before and after it."""
        if save.path not in earlier:
            raise Wrong(EARLIER_UNSAID)  # it made a page instead, or did not keep the text of the one that it changed
        before = earlier[save.path]
        if not self._stood(before, save.path, self._held_at(save)[0]):
            raise Unsettled("earlier_text_unproved")
        if save.path in save.kept:
            # The save says that the page kept its bytes, and `save_audit_child` holds the store against that.
            page = Page.before(_with_line_feeds(before, left))
            return page, page
        if (after := self._left(save.path, revision, before)) is None:
            raise Unsettled("changed_since")
        found = Page.before(_with_line_feeds(before, left))
        return found, Page.after(_with_line_feeds(after, left), found)

    @staticmethod
    def _held_at(save: Save) -> tuple[int, str]:
        """The revision and the hash of the page that ``save`` changed, as its journal has them."""
        held = save.replaced.get(str(save.path)) or save.kept.get(str(save.path))
        if held is None:
            raise Wrong(EARLIER_UNSAID)
        return held

    def _clock(self, save: Save, revision: int | None, left: list[str]) -> Clock:
        """The clock that ``save`` can have had, from the moment at which the store dates its commit."""
        return Clock(self._committed(save.path, revision), left)

    def _committed(self, path: str | None, revision: int | None) -> float | None:
        """When the commit of ``revision`` wrote the page at ``path``, in seconds since the epoch."""
        found = self._conn.execute(
            "SELECT unixepoch(at) FROM store_audit WHERE path = ? AND revision = ?", (path, revision)).fetchone()
        return found and found[0]

    def _judge(self, revision: int | None, own: str | None = None) -> JudgeLink:
        """Judges the links of the save of ``revision``, which made the page ``own`` new."""
        return lambda asked, saved: self._names.judge(asked, saved, revision, own)

    def _judge_source(self, revision: int | None, own: str | None) -> JudgeLink:
        def judged(asked: str, saved: str) -> str | None:
            verdict, page = self._names.judge(asked, saved, revision, own), self._names.page(asked, revision, own)
            # A file that was kept is cited by the page beside it, which has its name and more.
            is_beside = verdict == LINK_ELSEWHERE and page and any(
                each.startswith(page.removesuffix(".md")) for each in (saved, kbdir.managed_join(saved)))
            return "header" if is_beside else verdict

        return judged

    def _certain_pages(self, targets: Iterable[str], revision: int | None) -> list[str]:
        """The different pages that ``targets`` name for certain."""
        named = {page.removesuffix(".md") for target in targets if (page := self._names.page(target, revision)) is not None}
        # A file that was kept is cited by the page beside it, which has its name and more.
        return [each for each in named if not any(each != other and each.startswith(other) for other in named)]

    def _left(self, path: str | None, revision: int | None, earlier: str | None = None) -> str | None:
        """The text that the commit of ``revision`` left at ``path``, from wherever it still stands."""
        if path is None or revision is None:
            return None
        return next((text for text in self._kept(path, revision, earlier) if self._proves(text, path, revision)), None)

    def _proves(self, text: str, path: str, revision: int) -> bool:
        """Whether the trail of the store has the hash of ``text`` for the page at ``revision``."""
        return self._conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision = ? AND sha256 = ?",
                                  (path, revision, _sha256(text))).fetchone() is not None

    def _stood(self, text: str, path: str, revision: int) -> bool:
        """Whether the trail proves that the page had ``text`` at ``revision``, as the journal of a save says. A store that took
        over a vault of files has no entry of the pages that it found. An entry with another hash shows a wrong journal."""
        if self._proves(text, path, revision):
            return True
        if self._conn.execute("SELECT 1 FROM store_audit WHERE path = ? AND revision = ?", (path, revision)).fetchone():
            raise Wrong(EARLIER_MISSTATED)
        return False

    def _kept(self, path: str, revision: int, earlier: str | None) -> Iterator[str]:
        """The texts of the page that may be the one that the commit of ``revision`` left."""
        now = self._conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (path,)).fetchone()
        if now is not None and now[0] == revision:
            yield now[1].decode("utf-8")
            return
        if (token := self._next.get((path, revision))) is not None:
            yield request_of(self._order, token)[1][path]
            return
        # The history of a page stands under its identity, which no save changes.
        known = earlier if earlier is not None else now and now[1].decode("utf-8")
        if known and (identity := memory_refs.ref_from_markdown(known)):
            folder = compiled_history.history_dir(identity)
            for (entry,) in self._conn.execute(
                "SELECT body FROM store_pages WHERE path > ? AND path < ? AND revision > ? ORDER BY revision",
                (f"{folder}/", f"{folder}0", revision),
            ):
                source = (json.loads(entry.decode("utf-8")).get("prior") or {}).get("source")
                if isinstance(source, str):
                    yield source

    # --- the values of a row ------------------------------------------------------------------

    def _row(
        self, save: Save, args: Mapping[str, Any], left: list[str], _earlier: Mapping[str, str], _revision: int | None,
    ) -> Iterator[str]:
        row = self._stored_row(save)
        yield from with_reasons([*self._rows.target(args, row), self._rows.fields_given(args, row)], left)
        is_new = save.command in ("add_record", "add_plan_item")
        named = wanted(args, row.manifest, is_new)
        past = self._rows.past(row, args.get("effective_at"), named)
        yield from with_reasons(
            (self._value(name, value, row.values.get(name), row, save) for name, value in named.items() if name not in past), left)
        yield from with_reasons(self._time(save, args, row, named, past), left)
        if not all(same(row.values.get(name), row.before.get(name)) for name in {*row.before, *row.values} - named.keys()):
            yield UNASKED_VALUE if is_new else OTHER_VALUE
        body = args.get("body")  # an empty one clears the text of a row
        if row.body != (row.body_before if body is None else body):
            yield ROW_BODY

    def _value(self, name: str, asked: Any, saved: Any, row: StoredRow, save: Save) -> str | None:
        """What sets the value that was ``saved`` for the field ``name`` apart from the one ``asked`` for."""
        if same(saved, asked):
            return None
        if saved is None:
            return VALUE_LOST
        schema = row.manifest.schema
        # Python makes the row's identity of a link in the natural key, as written.
        if (name in schema.fields and _is_link(schema.fields[name]) and name not in schema.natural_key
                and (verdict := self._link_value(asked, saved, save)) != LINK_ELSEWHERE):
            return verdict
        return VALUE_CHANGED

    def _time(
        self, save: Save, args: Mapping[str, Any], row: StoredRow, named: Mapping[str, Any], past: Mapping[str, Any],
    ) -> Iterator[str | None]:
        """What sets the time of the values apart from the one that the request states. A value of the ``past`` stands in the
        history of its field, unless the field had it then, and a time that dates nothing is not kept."""
        asked = args.get("effective_at") and timeline.parse(args["effective_at"]).text
        stated, points = self._rows.times(row)
        held = self._rows.retracted(row) if row.earlier is None else row.before
        is_dated = bool(points) or any(not same(row.values.get(name), held.get(name)) for name in {*held, *row.values})
        for name, then in past.items():
            point = points.pop(name, None)
            if named[name] is None:
                yield PAST_VALUE  # whether the field was empty then, or had no value, is one here and two things to Python
            elif not same(row.values.get(name), held.get(name)):
                yield ROW_TIME  # the row took a value of the past
            elif point is None:
                yield self._value(name, named[name], then, row, save) and VALUE_LOST
            elif point[:2] != (timeline.PAST, asked) or same(named[name], then):
                yield ROW_TIME
            else:
                yield self._value(name, named[name], point[2], row, save)
        if points:
            yield ROW_TIME
        if stated != (asked if is_dated else None):
            # Python dates two changes that look like none here: an empty value for no value, and a reference in its new spelling.
            is_unseen = not is_dated and stated == asked and (None in named.values() or row.values != held)
            yield PAST_VALUE if is_unseen else ROW_TIME

    def _link_value(self, asked: Any, saved: Any, save: Save) -> str | None:
        """What sets the ``saved`` value of a link field apart from the one that Python's writer makes of the ``asked`` one.

        It writes the reference of the one page that a name leads to, and leaves every other value as it is
        (`collection_store.link_values`). None where nothing does, `LINK_ELSEWHERE`, or the reason why that cannot be told.
        """
        if same(saved, asked):
            return None
        if isinstance(asked, list) and isinstance(saved, list) and len(asked) == len(saved):
            said = {self._link_value(*pair, save) for pair in zip(asked, saved, strict=True)}
            return next((verdict for verdict in (LINK_ELSEWHERE, LINKED_VALUE) if verdict in said), None)
        if (not isinstance(asked, str) or (identity := memory_refs.canonical_id(saved)) is None or vault.split_wikilink_target(asked)[1]
                or memory_refs.parse_memory_ref(asked) is not None or parse_row_ref(asked.strip()) is not None):
            return LINK_ELSEWHERE
        if (page := self._names.by_identity.get(identity)) is None:
            return LINKED_VALUE
        revisions = self._revisions_at(save)
        if all(self._names.judge(asked, page, revision) is None for revision in revisions):
            return None
        # Python looks for the name among the pages that its caller may read. Which these were is not known here.
        return LINK_ELSEWHERE if all(self._names.cannot_mean(asked, page, revision) for revision in revisions) else LINKED_VALUE

    def _revisions_at(self, save: Save) -> set[int]:
        """The revisions that the pages can have been at when the row of ``save`` was committed, which has none of its own."""
        return {1 + self._conn.execute(
            f"SELECT coalesce(max(a.revision), 0) FROM store_audit AS a, txns AS t WHERE t.transition_id = ? "  # noqa: S608
            f"AND unixepoch(a.at) {until} unixepoch(t.committed_at)", (save.leaf.get("audit_correlation"),)).fetchone()[0]
            for until in ("<", "<=")}

    def _stored_row(self, save: Save) -> StoredRow:
        """The row that ``save`` left."""
        return self._rows.read(save.leaf.get("audit_correlation"))


def _without_a_rule(command: str, args: Mapping[str, Any]) -> str | None:
    """Why no rule judges a save with this request, if none does. The core gets no such save (`save_route.not_ready`)."""
    rule, unread = JUDGED[command], set()
    if command == "edit_note":
        _text(args, "action")
        if (operation := edit_operation(args)) not in rule.operations:
            return f"no_rule_for_{operation}"
        # The rule of one action does not read what only another one takes.
        unread = {name for name, value in args.items() if value is not None} - public_tools.edit_arguments((args["action"],))
    return NO_ARGUMENT_RULE if unread or rule.without_a_rule(args) else None


def _links(args: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The relations that a request names: the kind and the page of each."""
    return {(normalize_label(str(link.get("relation"))), str(link.get("page")).strip()) for link in args.get("links") or ()}


def _text(args: Mapping[str, Any], name: str) -> str:
    """The text of the request at ``name``, with the line ends that the writers give it."""
    if not isinstance(args, Mapping) or not isinstance(text := args.get(name), str):
        raise Unsettled("request_form")
    return vault.markdown_lf(text)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _with_line_feeds(text: str, left: list[str]) -> str:
    """``text`` as the writers edit it, with each of the three line ends that a page can have as one."""
    if "\r" in text:
        left.append("line_ends")
    return vault.markdown_lf(text)


def _added(before: str, after: str) -> list[str] | None:
    """The lines with text that ``after`` has beside those of ``before``, or None when it lacks one, or has it elsewhere."""
    earlier, now = filled(before), filled(after)
    rest = iter(now)
    if not all(line in rest for line in earlier):
        return None
    known, added = Counter(earlier), []
    for line in now:
        if known[line]:
            known[line] -= 1
        else:
            added.append(line)
    return added


def _is_link(spec: Any) -> bool:
    return spec.type == "link" or spec.items is not None and _is_link(spec.items)
