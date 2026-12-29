"""Long histories: some two hundred saves in a row on one vault, drawn from a seed, which both twins run like any case.

A history is a function of its seed alone. It is made save by save, so a shorter one is the beginning of a longer one, and
a red run can be repeated with fewer saves. `_Vault` keeps what the saves so far left behind, as far as the next ones
need it: which page has which name, which claims it holds, which id a row has. So each save has one right answer.

The kinds of saves come from a deck (`_DECK`), which is shuffled anew each time that it is spent: each round of it holds
them all, and only their order and their targets are random. A second writer commits between the core's plan and its
commit (`Step.meanwhile`), and as often between two saves (a step of the tool `ANOTHER`).

Everything here is invented.
"""

from __future__ import annotations

import random
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import cases
from .cases import ANOTHER, READ, SAVED, Case, Edit, Replies, Row, Step
from .cases_pack_export import UNCHECKED

#: How many saves lie between two comparisons.
WINDOW = 10
#: A second writer comes inside one save in so many, and between two saves as often.
_OTHER_EVERY = 8

_FIRST = ("Copper", "Amber", "Birch", "Cedar", "Coral", "Dusty", "Early", "Faded", "Granite", "Hollow", "Ivory", "Juniper",
          "Linen", "Maple", "Narrow", "Oaken", "Pewter", "Quiet", "Russet", "Silver", "Tarred", "Umber", "Velvet", "Willow")
_SECOND = ("winch", "pulley", "anchor", "barrel", "beacon", "capstan", "cradle", "ferry", "gantry", "hawser", "jetty",
           "keel", "lantern", "mast", "oar", "paddle", "rudder", "sail", "slipway", "tiller")
_THIRD = ("ledger", "notes", "survey", "round", "report", "inventory", "schedule", "review")
_DONE = ("measured", "oiled", "painted", "repaired", "counted", "moved", "weighed", "cleaned")
#: One has a tab, for which Python puts a text of a header in quotes.
_TAGS = ("harbor", "ropes", "tides", "timber", "lamps", "winter", "low\ttide")
_HEADING = "\n## Observations\n"

#: How many saves of each kind a deck has. One page collects ten remarks from each deck. A command that is newly ported gets
#: one more entry here, with the method of `_Writer` that draws the kind. Each entry changes what every seed draws.
_DECK: dict[str, int] = {
    "crowd": 10, "remark": 1, "linked_remark": 2, "repeat": 1,
    "recap": 2, "later_recap": 5,
    "note": 1, "linked_note": 1, "cited_note": 2, "taken_note": 1, "freed_note": 1, "replaced_page": 2,
    "replace_text": 1, "tags_or_section": 1, "claim": 1, "replaced_claim": 1, "removed_claim": 1, "revert": 1,
    "appended_text": 1,
    "row": 2, "corrected_row": 1, "row_again": 1, "retracted_row": 1,
    "plan": 1, "replan": 1,
    "registry_entry": 1, "pack_export": 1, "entity": 1,
    "source": 2, "evidence": 1, "removal_or_move": 1,
    "refusal": 2,
}
#: The command that a kind counts for where its call goes through the write door. Every other kind counts for the tool it calls.
_AT_THE_DOOR = {
    "retracted_row": "change_records", "appended_text": "manage_memory_file", "registry_entry": "schema_memory",
    "pack_export": "manage_packs", "entity": "connect_memory",
}
#: What the second writer does inside a save, and between two.
_INSIDE = ("same_page", "other_page", "linked_page", "same_name", "rename", "removal", "row")
_BETWEEN = ("same_page", "other_page", "new_page", "rename", "removal", "row")
#: Few saves have a link or a new name. So once a second writer is due, a save of these kinds comes next for it.
_MEETS = {"linked_page": ("linked_remark", "linked_note"), "same_name": ("recap", "note")}
_LISTED = f'ingested_into:\n  - "[[{cases._TIDE}]]"\n'
#: What a person's editor leaves in the header of a source before a note cites it: the words there, and what stands in their
#: place. Python reads a time with a blank before its offset, adds the note above an empty last line, and leaves a header
#: with a tab as it is.
_BY_HAND = {
    "empty end": ("ingested_into: []\n---\n", f"{_LISTED}\n---\n"),
    "time with a blank": ("type: source\n", "type: source\nupdated: 2026-10-24 09:30:05 +0200\n"),
    "two empty lines": ("ingested_into: []\n---\n", f"{_LISTED}# so far\n\n\n---\n"),
    "tab": ("type: source\n", "type: source\nkeeper: two\twords\n"),
    "time without seconds": ("type: source\n", "type: source\nupdated: 2026-10-24 09:30 +02:00\n"),
}


@dataclass(eq=False)
class _Page:
    """A page as the history left it. ``made`` is the step whose reply names its path, or None for a page of the fixture or
    of the second writer."""

    title: str
    #: Its file name, or None for one that the product numbers: `` (2)`` beside a page of another folder, ``-2`` in its own.
    file: str | None
    made: int | None = None
    fixed: bool = False  # a page of the fixture, which stays
    type: str = "insight"  # which names its folder
    text: str | None = None  # a sentence that stands in it once
    claims: list[str] = field(default_factory=list)  # observations that stand in it once, without a link
    versions: list[int] = field(default_factory=list)  # the steps whose replies name a version of it by id
    said: list[str] = field(default_factory=list)  # the claims that a remark brought
    #: The claims with an anchor of their own, which a remark and an edit give them. The others are named by their place, so
    #: that Python refuses the name once another hand has changed or renamed the page.
    anchored: set[str] = field(default_factory=set)
    links: bool = False  # it names another page
    named: list[tuple[_Page, str | None]] = field(default_factory=list)  # the pages it names, each with its file name then
    cites: bool = False  # it names a source, which names it back
    replaced: bool = False  # another page took its place, so Python refuses to change it
    #: The text and the claims before the last save, while nothing but that save has changed the page since.
    before: tuple[str | None, list[str]] | None = None

    def path(self) -> Callable[[Replies], str]:
        """The path that the page has now, also once the model has given it another file name."""
        made, file = self.made, self.file

        def found(replies: Replies) -> str:
            reply = replies[made]
            path = reply["path"] if "path" in reply else reply["paths"][-1]  # a page that replaced another one comes second
            return f"{path.rpartition('/')[0]}/{file}.md" if file else path

        return found

    def like(self) -> str:
        """The page's file name as an `Edit` finds it."""
        return self.file or f"{self.title}_%2%"


@dataclass
class _Recap:
    title: str
    first: int
    summary: str


@dataclass(eq=False)
class _Row:
    item: str
    date: str
    #: The step whose reply names the row's version, or None when the second writer wrote it last.
    version: int | None


@dataclass
class _Plan:
    version: int
    states: list[str] = field(default_factory=lambda: ["active", "completed"])


class Save(NamedTuple):
    """One save of a history: its number from 1, the step that makes it, its kind, the public command that it counts for, and
    what the second writer did inside it."""

    number: int
    step: int
    kind: str
    command: str
    other: str = ""


@dataclass
class History:
    """A history as the case that both twins run, with what its steps are."""

    seed: int
    case: Case
    saves: list[Save]
    #: The last step of each window: what both vaults hold is compared after it.
    checks: list[int]
    #: The second writer's commits between two saves, by step.
    between: dict[int, str]

    def window(self, step: int) -> int:
        """The number of the comparison, from 0, that judges what this step did."""
        return next((number for number, last in enumerate(self.checks) if step <= last), len(self.checks))

    def saves_in(self, window: int) -> list[Save]:
        return [save for save in self.saves if self.window(save.step) == window]

    def shortest(self, step: int) -> int:
        """The fewest saves with which a history still has this step."""
        there = self.saves_in(self.window(step))
        return next((save.number for save in there if save.step >= step), there[-1].number)


def _filled(value: Any, replies: Replies) -> Any:
    """The value with each function in it answered from the earlier replies."""
    if callable(value):
        return value(replies)
    if isinstance(value, dict):
        return {name: _filled(item, replies) for name, item in value.items()}
    return value


def _unit_of(step: int, text: str) -> Callable[[Replies], str]:
    def found(replies: Replies) -> str:
        for unit in replies[step]["units"]:
            if unit["text"] == text:
                return unit["unit_ref"]
        raise KeyError(text)

    return found


def _row_of(step: int, item: str) -> Callable[[Replies], str]:
    def found(replies: Replies) -> str:
        for row in replies[step]["rows"]:
            if row["item"] == item:
                return row["id"]
        raise KeyError(item)

    return found


def _hash_of(step: int) -> Callable[[Replies], str]:
    """The hash of the registry that ``step`` saved."""
    return lambda replies: replies[step]["diagnostics"]["leaf_result"]["saved"]["content_hash"]


class _Vault:
    """The model: what the history's saves and the second writer left behind."""

    def __init__(self, draw: random.Random) -> None:
        self.draw = draw
        self.pages = [_Page(title, title, fixed=True) for title in (
            cases._TIDE, cases._ROSTER, cases._UNICODE, cases._CHECKLIST, cases._LONG)]
        self.pages[1].links = True
        self.crowded = draw.choice(self.pages[:4])
        self.recaps: list[_Recap] = []
        self.rows: list[_Row] = []
        self.plans: list[_Plan] = []
        #: Sources that a note cites, and those that none does yet.
        self.sources: list[str] = []
        self.uncited: list[str] = []
        #: Titles of pages that are gone, and that no page has now.
        self.freed: list[str] = []
        #: Claims that an edit changed and that no save has replaced yet.
        self.changed: list[tuple[_Page, str]] = []
        self._named: set[str] = set()
        self._number = 1000

    def number(self) -> int:
        """A number of four digits that nothing else in the history has, so no text of it is a part of another."""
        self._number += 1
        return self._number

    def title(self) -> str:
        while True:
            title = f"{self.draw.choice(_FIRST)} {self.draw.choice(_SECOND)} {self.draw.choice(_THIRD)}"
            if title not in self._named:
                self._named.add(title)
                return title

    def item(self) -> str:
        return self.title().rpartition(" ")[0].lower() + f" {self.number()}"

    def sentence(self) -> str:
        return f"The {self.draw.choice(_SECOND)} was {self.draw.choice(_DONE)} on watch {self.number()}"

    def twins(self, title: str) -> int:
        """How many pages have this title, recaps among them."""
        return sum(each.title == title for each in (*self.pages, *self.recaps))

    def name(self, page: _Page) -> Any:
        """How a call names the page: by its title, or by its path when another page has that title too."""
        return page.title if self.twins(page.title) == 1 else page.path()

    def current(self) -> list[_Page]:
        """The pages that no other one replaced. Only the second writer still touches the others, whose titles stay taken."""
        return [page for page in self.pages if not page.replaced]

    def named(self) -> list[_Page]:
        """The pages that a call can name."""
        return [page for page in self.current() if page.made is not None or self.twins(page.title) == 1]

    def own(self) -> list[_Page]:
        """The pages that this history made."""
        return [page for page in self.current() if page.made is not None]

    def is_connected(self, page: _Page) -> bool:
        """Whether one of the pages that it names still stands, and no other page has its title. When none does, Python wants a
        reason with the next save, for which an append has no place."""
        return not page.named or any(
            each in self.pages and each.file == file and self.twins(each.title) == 1 for each, file in page.named)

    def replace(self, page: _Page) -> None:
        page.replaced, page.before = True, None
        self._forget_changes(page)

    def _forget_changes(self, page: _Page) -> None:
        self.changed = [(owner, claim) for owner, claim in self.changed if owner is not page]

    def drop(self, page: _Page) -> None:
        self.pages.remove(page)
        self._forget_changes(page)
        if not self.twins(page.title):
            self.freed.append(page.title)

    def keep(self, page: _Page) -> None:
        """Note the page as it is now, before a save changes it."""
        page.before = page.text, [*page.claims]


class _Writer:
    """Draws one save after the other. A method of a kind in `_DECK` returns False when the vault has nothing for it yet."""

    def __init__(self, seed: int) -> None:
        self.draw = random.Random(seed)  # noqa: S311
        self.vault = _Vault(self.draw)
        self.steps: list[Step] = []
        self.saves: list[Save] = []
        self.checks: list[int] = []
        self.between: dict[int, str] = {}
        self._deck: list[str] = []
        self._others: dict[Sequence[str], list[str]] = {_INSIDE: [], _BETWEEN: []}
        self._refusals: list[str] = []
        #: How many saves of the second writer are due inside a save, and what the last one of them was.
        self._inside_due, self._other_kind = 0, ""
        self._turns: dict[str, int] = {}
        self._corrected: _Row | None = None
        #: The step that saved the registry last, and the entry that it has from this history.
        self._registry: tuple[int, str] | None = None
        #: The name of the pack that was exported last.
        self._pack: str | None = None

    # -- the course of a history

    def go_on(self) -> None:
        """Add the next save, with the reads that it needs before it and the commit of the second writer before those."""
        number = len(self.saves) + 1
        if number % _OTHER_EVERY == 1:
            self._inside_at, self._beside_at = (number + self.draw.randrange(_OTHER_EVERY) for _ in range(2))
        if number == self._beside_at:
            self._beside()
        self._inside_due += number == self._inside_at
        if len(self._deck) < WINDOW:
            fresh = [kind for kind, count in _DECK.items() for _ in range(count)]
            self.draw.shuffle(fresh)
            self._deck += fresh
        if self._inside_due:
            wanted = next((_MEETS[kind] for kind in self._left(_INSIDE) if kind in _MEETS), ())
            self._deck.sort(key=lambda kind: kind not in wanted)
        for at, kind in enumerate(self._deck):
            self._other_kind = ""
            if getattr(self, f"_{kind}")():
                del self._deck[at]
                break
        command = _AT_THE_DOOR.get(kind, self.steps[-1].tool)
        self.saves.append(Save(number, len(self.steps) - 1, kind, command, self._other_kind))
        if number % WINDOW == 0:
            self._look()
            self.checks.append(len(self.steps) - 1)

    def _call(self, tool: str, expect: str = SAVED, meanwhile: Sequence[Edit | Row] = (), **arguments: Any) -> int:
        self.steps.append(Step(tool, lambda replies: _filled(arguments, replies), expect, meanwhile=meanwhile))
        return len(self.steps) - 1

    def _turn(self, name: str, kinds: Sequence[Any]) -> Any:
        """The next one of these kinds, one after the other."""
        turn = self._turns.get(name, 0)
        self._turns[name] = turn + 1
        return kinds[turn % len(kinds)]

    def _look(self) -> None:
        """The reads and searches that end a window."""
        vault, draw = self.vault, self.draw
        page, other = vault.crowded, draw.choice(vault.named())
        self._call("read_page", READ, page=vault.name(page))
        self._call("read_page", READ, page=vault.name(other), part=draw.choice(("units", "history")))
        self._call("search_memory", READ, query=draw.choice([claim for page in vault.pages for claim in page.claims] or [page.title]))
        self._call("search_memory", READ, query=draw.choice(vault.recaps).title if vault.recaps else other.title)
        tool, collection = draw.choice((("query_records", cases._DELIVERIES), ("query_plan_items", cases._DREDGING)))
        self._call(tool, READ, collection=collection)

    # -- the second writer

    def _next_other(self, kinds: Sequence[str], able: Callable[[str], bool]) -> str | None:
        """One of these kinds that is possible here. Each comes once before any comes again, as far as that goes."""
        left = self._left(kinds)
        possible = sorted((kind for kind in left if able(kind)), key=lambda kind: kind not in _MEETS)
        if not possible:
            return None
        left.remove(possible[0])
        return possible[0]

    def _left(self, kinds: Sequence[str]) -> list[str]:
        """What the second writer has still to do before it begins again, and after that the next round."""
        left = self._others[kinds]
        if len(left) < len(kinds):
            fresh = [*kinds]
            self.draw.shuffle(fresh)
            left += fresh
        return left

    def _movable(self, *without: _Page | None) -> list[_Page]:
        """The pages that may go: not one of the fixture's, nor one that this save names."""
        return [page for page in self.vault.pages if not page.fixed and page is not self.vault.crowded
                and all(page is not each for each in without)]

    def _line(self, page: _Page) -> Edit:
        claim = self.vault.sentence()
        page.claims.append(claim)
        page.before = None
        return Edit(page.like(), _HEADING, f"{_HEADING}- [finding] {claim} #harbor\n")

    def _page_of_another(self, title: str) -> Edit:
        claim = self.vault.sentence()
        self.vault.pages.append(_Page(title, title, claims=[claim]))
        return Edit(title, None, f"---\ntype: insight\ntitle: {title}\n"
                                 f"evermatter_id: 00000000-0000-4000-8000-{0xA00000 + self.vault.number():012x}\n---\n"
                                 f"# {title}\n\nAnother hand wrote this page.\n{_HEADING}- [finding] {claim} #harbor\n")

    def _renamed(self, page: _Page) -> Edit:
        was, page.file, page.before = page.like(), self.vault.title(), None
        return Edit(was, "", "", page.file)

    def _gone(self, page: _Page) -> Edit:
        self.vault.drop(page)
        return Edit(page.like())

    def _other_row(self, row: _Row | None = None) -> Row:
        """A new row, or a new quantity in ``row``."""
        quantity = {"quantity": self.vault.number()}
        if row is None:
            row = _Row(self.vault.item(), "2026-02-20", None)
            self.vault.rows.append(row)
            return Row(cases._DELIVERIES, {"item": row.item, "date": row.date, **quantity})
        row.version = None
        return Row(cases._DELIVERIES, quantity, of=row.item)

    def _inside(
        self, page: _Page | None = None, link: _Page | None = None, title: str | None = None, *, may_go: bool = False,
        by_path: bool = False,
    ) -> tuple[Edit | Row, ...]:
        """What the second writer commits inside the save that is drawn now: nothing, unless a commit is due.

        ``page`` is the page that the save changes, ``link`` one that it links to, and ``title`` a new page's.
        ``by_path`` says that the call names the page by its path, as an append does. Then the pages that this one names stay.
        The model takes the commit as made before the save, as it is in Python's twin.
        """
        if not self._inside_due:
            return ()
        vault = self.vault
        # A save that names its page by path would no longer mean this page once it has another file name.
        by_title = page is not None and not page.fixed and not by_path and vault.twins(page.title) == 1
        others = self._movable(page, link, *(each for each, _file in (page.named if page and by_path else ())))

        def able(kind: str) -> bool:
            return {
                "same_page": page is not None, "linked_page": link is not None, "other_page": True, "row": True,
                "same_name": title is not None and not vault.twins(title),
                "rename": by_title or bool(others), "removal": bool(others),
            }[kind]

        if (kind := self._next_other(_INSIDE, able)) is None:
            return ()
        self._inside_due -= 1
        self._other_kind = kind
        if kind in ("same_page", "linked_page"):
            return (self._line(page if kind == "same_page" else link),)  # type: ignore[arg-type]
        if kind == "other_page":
            return (self._line(self.draw.choice([each for each in vault.pages if each is not page and each is not link])),)
        if kind == "same_name":
            return (self._page_of_another(title),)  # type: ignore[arg-type]
        if kind == "row":
            return (self._other_row(self.draw.choice([None, *vault.rows])),)
        if kind == "rename":
            return (self._renamed(page if by_title and (not others or self.draw.random() < 0.5) else self.draw.choice(others)),)  # type: ignore[arg-type]
        if may_go and by_title and page in self._movable() and self.draw.random() < 0.5:
            others = [page]  # type: ignore[list-item]
        return (self._gone(self.draw.choice(others)),)

    def _beside(self) -> None:
        """The second writer's commit between two saves."""
        vault = self.vault
        kind = self._next_other(_BETWEEN, lambda kind: kind not in ("rename", "removal") or bool(self._movable()))
        edit: Edit | Row
        if kind in ("rename", "removal"):
            page = self.draw.choice(self._movable())
            edit = self._renamed(page) if kind == "rename" else self._gone(page)
        elif kind == "row":
            edit = self._other_row(self.draw.choice([None, *vault.rows]))
        elif kind == "new_page":
            edit = self._page_of_another(vault.title())
        else:
            edit = self._line(vault.crowded if kind == "same_page" else self.draw.choice(vault.pages))
        self.steps.append(Step(ANOTHER, {}, READ, meanwhile=(edit,)))
        self.between[len(self.steps) - 1] = str(kind)

    # -- remarks

    def _observe(self, page: _Page, text: str, *, link: _Page | None = None) -> bool:
        vault, name = self.vault, self.vault.name(page)
        meanwhile = self._inside(page, link, may_go=link is None)
        gone = page not in vault.pages
        vault.keep(page)
        step = self._call("add_observation", "NOT_FOUND" if gone else SAVED, meanwhile, note=name,
                          category=self.draw.choice(("finding", "finding", "decision")), text=text, unlinked_reason=cases._ALONE)
        if not gone:
            page.versions.append(step)
            if link:
                page.links = True
                page.named.append((link, link.file))
                return True
            if text in page.claims:
                page.claims.remove(text)  # it stands there twice now, so no edit can name it by its words
                vault.changed = [each for each in vault.changed if each != (page, text)]
            else:
                page.claims.append(text)
                page.said.append(text)
                page.anchored.add(text)
        return True

    def _crowd(self) -> bool:
        return self._observe(self.vault.crowded, self.vault.sentence())

    def _remark(self) -> bool:
        return self._observe(self.draw.choice(self.vault.named()), self.vault.sentence())

    def _linked_remark(self) -> bool:
        vault = self.vault
        targets = [page for page in vault.current() if vault.twins(page.title) == 1 and not page.fixed]
        if not targets:
            return False
        link = self.draw.choice(targets)
        page = self.draw.choice([page for page in vault.named() if page is not link])
        return self._observe(page, f"{vault.sentence()}, as [[{link.title}]] says", link=link)

    def _repeat(self) -> bool:
        """A remark that the page has already, word for word."""
        there = [(page, claim) for page in self.vault.named() for claim in page.claims if claim in page.said]
        return bool(there) and self._observe(*self.draw.choice(there))

    # -- recaps

    def _save_recap(self, subject: str, meanwhile: Sequence[Edit | Row] = (), **more: Any) -> tuple[int, str]:
        vault = self.vault
        summary = vault.sentence()
        lists = {name: [vault.sentence() for _ in range(self.draw.randrange(1, 4))]
                 for name in ("worked_on", *self.draw.sample(("decided", "open", "said"), self.draw.randrange(3)))}
        # The second name is no label, so Python leaves it out.
        client = self._turn("client", ({"client": "harbor-desk"}, {"client": "Harbor desk"}, {}))
        return self._call("save_episode", SAVED, meanwhile, subject=subject, summary=summary, **lists, **client, **more), summary

    def _recap(self) -> bool:
        subject = self.vault.title()
        step, summary = self._save_recap(subject, self._inside(title=subject))
        self.vault.recaps.append(_Recap(subject, step, summary))
        return True

    def _later_recap(self) -> bool:
        if not self.vault.recaps:
            return False
        recap = self.draw.choice(self.vault.recaps)
        meanwhile: tuple[Edit | Row, ...]
        if self._inside_due and "same_page" in self._others[_INSIDE] and self.draw.random() < 0.5:
            self._others[_INSIDE].remove("same_page")
            self._inside_due -= 1
            self._other_kind = "same_page"
            meanwhile = (Edit(f"%-{recap.title.lower().replace(' ', '-')}-ep%", recap.summary, self.vault.sentence()),)
        else:
            meanwhile = self._inside()
        _, recap.summary = self._save_recap(recap.title, meanwhile, episode=cases._reply(recap.first, "episode"))
        return True

    # -- new notes

    def _create(self, title: str, *, link: _Page | None = None, **more: Any) -> bool:
        vault = self.vault
        there = [page for page in vault.pages if page.file == title]
        meanwhile = self._inside(link=link, title=title)
        text, claim = vault.sentence(), vault.sentence()
        told = f"{text}, as [[{link.title}]] says." if link else f"{text}."
        kind = self.draw.choice(("insight", "insight", "pattern"))
        # The other writer freed the file name within the save. The file itself still stands there until its turn comes,
        # and Python writes over no file.
        occupied = any(page.type == kind and (page not in vault.pages or page.file != title) for page in there)
        step = self._call(
            "create_note", "DRAFT_DESTINATION_OCCUPIED" if occupied else SAVED, meanwhile, title=title, type=kind,
            content=f"{told}\n{_HEADING}- [finding] {claim} #harbor", tags=self.draw.sample(_TAGS, 2),
            **({} if link else {"unlinked_reason": cases._ALONE}), **more)
        if occupied:
            return True
        taken = vault.twins(title)
        page = _Page(title, None if taken else title, step, type=kind, text=text, claims=[claim],
                     links=link is not None or bool(more), named=[(link, link.file)] if link else [], cites="sources" in more)
        vault.freed = [each for each in vault.freed if each != title]
        vault.pages.append(page)
        return True

    def _note(self) -> bool:
        cited = {"sources": [f"[[{self.draw.choice(self.vault.sources)}]]"]} if self.vault.sources and self.draw.random() < 0.5 else {}
        return self._create(self.vault.title(), **cited)

    def _cited_note(self) -> bool:
        """A note about a source whose header a person has edited before."""
        vault = self.vault
        if not vault.uncited:
            return False
        source, kind = vault.uncited.pop(0), self._turn("cited_note", tuple(_BY_HAND))
        vault.sources.append(source)
        edit = Edit(f"%{source.lower().replace(' ', '-')}%", *_BY_HAND[kind])
        self.steps.append(Step(ANOTHER, {}, READ, meanwhile=(edit,)))
        self.between[len(self.steps) - 1] = kind
        return self._create(vault.title(), sources=[f"[[{source}]]"])

    def _linked_note(self) -> bool:
        vault = self.vault
        link = self.draw.choice([page for page in vault.current() if vault.twins(page.title) == 1])
        return self._create(vault.title(), link=link)

    def _taken_note(self) -> bool:
        """A title that one page has. Its file name is taken too, unless a rename has freed it."""
        vault = self.vault
        taken = [page.title for page in vault.own() if vault.twins(page.title) == 1 and page.file == page.title]
        return bool(taken) and self._create(self.draw.choice(taken))

    def _freed_note(self) -> bool:
        return bool(self.vault.freed) and self._create(self.draw.choice(self.vault.freed))

    def _replaced_page(self) -> bool:
        """A new note in the place of a page. In every second save the page names no other one, if there is such a page: the
        core leaves most others to Python."""
        vault = self.vault
        pages = vault.own()
        if not pages:
            return False
        if self._turn("replaced_page", ("alone", "any")) == "alone":
            pages = [page for page in pages if not page.links] or pages
        page, title = self.draw.choice(pages), vault.title()
        name, meanwhile = vault.name(page), self._inside(page, title=title)
        text, claim, kind = vault.sentence(), vault.sentence(), self.draw.choice(("insight", "insight", "pattern"))
        step = self._call("supersede_note", SAVED, meanwhile, note=name, title=title, type=kind, why="An invented change.",
                          content=f"{text}.\n{_HEADING}- [finding] {claim} #harbor", unlinked_reason=cases._ALONE)
        vault.replace(page)
        vault.pages.append(_Page(title, None if vault.twins(title) else title, step, type=kind, text=text, claims=[claim], links=True,
                                 named=[(page, page.file)]))
        return True

    # -- edits

    def _edit(self, page: _Page, action: str, name: Any, meanwhile: Sequence[Edit | Row] = (), expect: str = SAVED, **more: Any) -> None:
        """An edit of the page as the model has it. The caller has let the second writer in and changes the model."""
        step = self._call("edit_note", expect, meanwhile, note=name, action=action, why="An invented correction.",
                          unlinked_reason=cases._ALONE, **more)
        if expect == SAVED:
            page.versions.append(step)

    def _replace_text(self) -> bool:
        vault = self.vault
        pages = [page for page in vault.own() if page.text]
        if not pages:
            return False
        page = self.draw.choice(pages)
        name, meanwhile = vault.name(page), self._inside(page)
        vault.keep(page)
        was, page.text = page.text, vault.sentence()
        self._edit(page, "replace_text", name, meanwhile, old_text=was, new_text=page.text)
        return True

    def _tags_or_section(self) -> bool:
        vault = self.vault
        page = self.draw.choice(vault.named())
        name, meanwhile = vault.name(page), self._inside(page)
        vault.keep(page)
        if self._turn("tags_or_section", ("tags", "section")) == "tags":
            self._edit(page, "set_tags", name, meanwhile, tags=self.draw.sample(_TAGS, 2))
        else:
            self._edit(page, "replace_section", name, meanwhile, heading="Handover", new_text=f"{vault.sentence()}.", create_missing=True)
        return True

    def _claimed(self) -> tuple[_Page, str, int] | None:
        """A page, one of its claims, and the read that names the claim's unit. No page may lose its last claim."""
        pages = [page for page in self.vault.named() if len(page.claims) > 1]
        if not pages:
            return None
        page = self.draw.choice(pages)
        claim = self.draw.choice(page.claims)
        return page, claim, self._call("read_page", READ, page=self.vault.name(page), part="units")

    def _stale(self, page: _Page, claim: str, file: str | None) -> bool:
        """Whether the second writer took away, inside the save, the name under which the read before it gave the claim."""
        return claim not in page.anchored and (self._other_kind == "same_page" or page.file != file)

    def _claim(self) -> bool:
        if (found := self._claimed()) is None:
            return False
        page, claim, read = found
        name, file, meanwhile = self.vault.name(page), page.file, self._inside(page)
        new, stale = self.vault.sentence(), self._stale(page, claim, file)
        self._edit(page, "edit_observation", name, meanwhile, "STALE_UNIT_REFERENCE" if stale else SAVED,
                   observation=_unit_of(read, claim), text=new)
        if stale:
            return True
        self.vault.keep(page)
        page.claims[page.claims.index(claim)] = new
        page.anchored.add(new)
        self.vault.changed.append((page, new))
        return True

    def _replaced_claim(self) -> bool:
        vault = self.vault
        if not vault.changed:
            return False
        page, claim = vault.changed.pop(0)
        name, meanwhile = vault.name(page), self._inside(page)
        vault.keep(page)
        new = vault.sentence()
        self._edit(page, "supersede_observation", name, meanwhile, span=claim, text=new)
        page.claims.remove(claim)  # it stays as a claim that another one replaced, which no later save names
        page.before = None  # and Python refuses a revert that would drop the one that replaced it
        return True

    def _removed_claim(self) -> bool:
        if (found := self._claimed()) is None:
            return False
        page, claim, read = found
        name, file, meanwhile = self.vault.name(page), page.file, self._inside(page)
        stale = self._stale(page, claim, file)
        self._edit(page, "remove_observation", name, meanwhile, "STALE_UNIT_REFERENCE" if stale else SAVED,
                   observation=_unit_of(read, claim))
        if stale:
            return True
        self.vault.keep(page)
        page.claims.remove(claim)
        self.vault.changed = [each for each in self.vault.changed if each != (page, claim)]
        return True

    def _revert(self) -> bool:
        """Undo the last save of a page. A page that names another one keeps versions that a read shows only once a list of
        names is built, which it asks for itself, so whether they are there is a matter of timing."""
        vault = self.vault
        pages = [page for page in vault.named() if page.before and not page.links]
        if not pages:
            return False
        page = self.draw.choice(pages)
        read = self._call("read_page", READ, page=vault.name(page), part="history")
        self._edit(page, "revert", vault.name(page),
                   revision=lambda replies: replies[read]["revision_history"]["revisions"][0]["version"])
        page.text, page.claims = page.before  # type: ignore[misc]
        page.before = None
        vault.changed = [each for each in vault.changed if each[0] is not page or each[1] in page.claims]
        page.versions.clear()  # an id may name the page as it is again
        return True

    def _appended_text(self) -> bool:
        """A claim at the end of a page, under a heading of its own, so that no later save of another section takes it away."""
        vault = self.vault
        pages = [page for page in vault.own() if vault.is_connected(page)]
        if not pages:
            return False
        page = self.draw.choice(pages)
        meanwhile = self._inside(page, by_path=True)
        vault.keep(page)
        claim = vault.sentence()
        self._call("manage_memory", SAVED, meanwhile, operation="files.append", arguments={
            "path": page.path(), "content": f"\n## Watch {vault.number()}\n\n- [finding] {claim} #harbor\n"})
        page.claims.append(claim)
        return True

    # -- rows and plan items

    def _add_row(self, row: _Row, expect: str = SAVED, meanwhile: Sequence[Edit | Row] = (), **more: Any) -> int:
        item = {"item": row.item, "date": row.date, "quantity": self.vault.number(), **more}
        return self._call("add_record", expect, meanwhile, collection=cases._DELIVERIES, item=item, why="An invented delivery.")

    def _row(self) -> bool:
        row = _Row(self.vault.item(), f"2026-03-{self.draw.randrange(1, 29):02}", None)
        row.version = self._add_row(row, meanwhile=self._inside())
        self.vault.rows.append(row)
        return True

    def _version(self, row: _Row) -> Callable[[Replies], str]:
        """The id that a save names the row by. After this only a second writer inside that save makes ``row.version`` None."""
        if row.version is None:
            version = _row_of(self._call("query_records", READ, collection=cases._DELIVERIES), row.item)
        else:
            version = cases._reply(row.version, "id")
        row.version = 0  # any step
        return version

    def _correct(self, row: _Row) -> bool:
        vault, version, meanwhile = self.vault, self._version(row), self._inside()
        stale = row.version is None
        step = self._call("edit_record", "STALE_ITEM" if stale else SAVED, meanwhile, collection=cases._DELIVERIES, record=version,
                          changes={"quantity": vault.number()}, why="An invented miscount.")
        row.version = None if stale else step
        return True

    def _corrected_row(self) -> bool:
        if not self.vault.rows:
            return False
        row = self.draw.choice(self.vault.rows)
        self.vault.rows.remove(row)
        self.vault.rows.append(row)  # the last one is the one that `_row_again` corrects
        self._corrected = row
        return self._correct(row)

    def _row_again(self) -> bool:
        """The row that the last correction changed, corrected once more."""
        row, self._corrected = self._corrected, None
        return row is not None and self._correct(row)

    def _retracted_row(self) -> bool:
        """A row taken back, which leaves its collection."""
        if not self.vault.rows:
            return False
        row = self.draw.choice(self.vault.rows)
        version, meanwhile = self._version(row), self._inside()
        stale = row.version is None
        self._call("manage_memory", "STALE_ITEM" if stale else SAVED, meanwhile, operation="records.retract", arguments={
            "collection": cases._DELIVERIES, "item_id": version, "why": "An invented second look."})
        if not stale:
            self.vault.rows.remove(row)
            self._corrected = None if self._corrected is row else self._corrected
        return True

    def _plan(self) -> bool:
        step = self._call("add_plan_item", SAVED, self._inside(), collection=cases._DREDGING, why="An invented aim.",
                          item={"title": self.vault.title(), "kind": "outcome", **cases._AGREED})
        self.vault.plans.append(_Plan(step))
        return True

    def _replan(self) -> bool:
        if not self.vault.plans:
            return False
        plan = self.draw.choice(self.vault.plans)
        change: dict[str, Any] = {"changes": {"due": f"2026-{self.draw.randrange(4, 10):02}-{self.draw.randrange(1, 29):02}"}}
        if plan.states and self.draw.random() < 0.6:
            change = {"status": plan.states.pop(0)}
        plan.version = self._call("edit_plan_item", SAVED, self._inside(), collection=cases._DREDGING,
                                  plan_item=cases._reply(plan.version, "id"), why="An invented turn of the weather.", **change)
        return True

    # -- a registry

    def _registry_entry(self) -> bool:
        """A new form of document, or one more name for the newest one."""
        turn, word = self._turn("registry_entry", ("upsert", "alias")), self.vault.item()
        if turn == "upsert" or self._registry is None:
            key = word.replace(" ", "-")
            proposal: dict[str, Any] = {"upsert": {key: {"label": word.capitalize(), "description": f"{self.vault.sentence()}."}}}
        else:
            key = self._registry[1]
            proposal = {"alias": {key: [word]}}
        after = _hash_of(self._registry[0]) if self._registry else "none"
        # The reply names neither a row nor a page, which `SAVED` asks for. A refusal still ends the history.
        step = self._call("manage_memory", READ, operation="schema.save", detail="full", arguments={
            "subject": "document-forms", "why": "An invented form.", "proposal": proposal, "expected_hash": after})
        self._registry = step, key
        return True

    def _pack_export(self) -> bool:
        """A pack of the newest form of document. Every other one takes the place of the zip before it."""
        if self._registry is None:
            return False
        turn, key = self._turn("pack_export", ("new", "again")), self._registry[1]
        self._pack = key if turn == "new" or self._pack is None else self._pack
        # The reply names neither a row nor a page here either.
        self._call("manage_memory", READ, operation="pack.export", arguments={
            "pack": self._pack, "accept": [*UNCHECKED], "selection": {
                "version": f"1.0.{self.vault.number()}", "title": key.replace("-", " ").capitalize(),
                "description": f"{self.vault.sentence()}.", "vocabulary": {"document-forms": [key]}}})
        return True

    def _entity(self) -> bool:
        self._call("manage_memory", SAVED, self._inside(), operation="connections.create_entity", arguments={
            "entity_type": "concept", "name": self.vault.title(), "summary": f"{self.vault.sentence()}."})
        return True

    # -- sources and evidence

    def _source(self) -> bool:
        title = f"{self.vault.title()} letter"
        self._call("save_source", title=title, source_kind="correspondence", content=f"Dear harbor,\n\n{self.vault.sentence()}.\n")
        self.vault.uncited.append(title)
        return True

    def _evidence(self) -> bool:
        more = {"description": f"{self.vault.sentence()}."} if self.draw.random() < 0.5 else {}
        self._call("save_evidence", scope=self.draw.choice(("Harbor watch", "Pier office")), category="Lamp logs",
                   name=f"{self.draw.choice(_SECOND)}-{self.vault.number()}.txt", text=f"{self.vault.sentence()}\n", **more)
        return True

    # -- saves that only Python makes

    def _removal_or_move(self) -> bool:
        vault = self.vault
        pages = [page for page in vault.own() if page is not vault.crowded]
        if not pages:
            return False
        page = self.draw.choice(pages)
        was, operation = page.path(), self._turn("removal_or_move", ("files.delete", "files.move"))
        if operation == "files.delete":
            arguments: dict[str, Any] = {"path": was, "confirm": True, "force_orphan": True}
            vault.drop(page)
        else:
            page.file, page.before = vault.title(), None
            arguments = {"old_path": was, "new_path": page.path()}
            if page.cites:  # the move changes the source too, which Python does only for who has seen the preview
                preview = self._call("inspect_memory", READ, operation=operation, arguments={**arguments})
                arguments["preview_digest"] = cases._reply(preview, "preview_digest")
        self._call("manage_memory", operation=operation, arguments=arguments)
        return True

    # -- saves that Python refuses

    def _refusal(self) -> bool:
        if len(self._refusals) < len(_REFUSALS):
            fresh = [*_REFUSALS]
            self.draw.shuffle(fresh)
            self._refusals += fresh
        for kind in self._refusals:
            if getattr(self, f"_refused_{kind}")():
                self._refusals.remove(kind)
                break
        return True

    def _refused_absent_page(self) -> bool:
        gone = self.draw.choice([*self.vault.freed, self.vault.title()])
        self._call("add_observation", "NOT_FOUND", note=gone, category="finding", text=self.vault.sentence(),
                   unlinked_reason=cases._ALONE)
        return True

    def _refused_category(self) -> bool:
        self._call("add_observation", "INVALID_SEMANTIC_CATEGORY", note=self.vault.name(self.vault.crowded), category="???",
                   text=self.vault.sentence(), unlinked_reason=cases._ALONE)
        return True

    def _refused_words(self) -> bool:
        page = self.draw.choice(self.vault.named())
        self._edit(page, "replace_text", self.vault.name(page), expect="STRING_NOT_FOUND", old_text=self.vault.sentence(),
                   new_text=self.vault.sentence())
        return True

    def _refused_old_version(self) -> bool:
        pages = [page for page in self.vault.own() if page.text and len(page.versions) > 1]
        if not pages:
            return False
        page = self.draw.choice(pages)
        self._edit(page, "replace_text", cases._reply(page.versions[-2], "id"), expect="STALE_EDIT", old_text=page.text,
                   new_text=self.vault.sentence())
        return True

    def _refused_recap(self) -> bool:
        self._call("save_episode", "EPISODE_INVALID", subject=self.vault.title(), summary=" ")
        return True

    def _refused_title(self) -> bool:
        self._call("create_note", "MISSING_ARGUMENT", title=" ", type="insight", content=f"{self.vault.sentence()}.",
                   unlinked_reason=cases._ALONE)
        return True

    def _refused_key(self) -> bool:
        if not self.vault.rows:
            return False
        self._add_row(self.draw.choice(self.vault.rows), "RECORD_ID_CONFLICT")
        return True

    def _refused_column(self) -> bool:
        self._add_row(_Row(self.vault.item(), "2026-03-01", None), "SCHEMA_UNKNOWN_FIELD", colour="white")
        return True

    def _refused_status(self) -> bool:
        self._call("add_plan_item", "INVALID_PLAN", collection=cases._DREDGING, why="An invented aim.",
                   item={"title": self.vault.title(), "status": "halfway"})
        return True


_REFUSALS = ("absent_page", "category", "words", "old_version", "recap", "title", "key", "column", "status")


def history(seed: int, steps: int) -> History:
    """The first ``steps`` saves of this seed's history."""
    if steps < 1:
        raise cases.CaseError("a history has at least one save")
    writer = _Writer(seed)
    while len(writer.saves) < steps:
        writer.go_on()
    checks = writer.checks if steps % WINDOW == 0 else [*writer.checks, len(writer.steps) - 1]
    return History(seed, Case(f"history/{seed}", tuple(writer.steps)), writer.saves, checks, writer.between)


def kinds(made: History) -> Counter[str]:
    """What the history holds: its saves by kind, and the second writer's commits inside a save and between two."""
    return Counter([*(save.kind for save in made.saves), *(f"inside {save.other}" for save in made.saves if save.other),
                    *(f"between {kind}" for kind in made.between.values())])


# -- cores with one known fault, which a run of histories has to name (`--candidate doctored`)

#: The save from which on the first fault shows.
LATE = 100
#: The tools whose saves write the rows of a note's claims.
_NOTED = ("add_observation", "edit_note", "create_note", "supersede_note")


def _lose_index_row(twin: Any, _step: Step) -> None:
    """Leave the last claim of the page that the save wrote out of the index of claims."""
    from .doctored import _unguarded

    held = "SELECT max(rowid) FROM semantic_units WHERE parent_path = ?"
    rows = [row for path in twin.pages() for (row,) in twin.conn.execute(held, (path,)) if row]
    with _unguarded(twin.conn, "semantic_units"):
        twin.conn.execute("DELETE FROM semantic_units WHERE rowid = ?", (rows[0],))


def _lose_the_other_writer(twin: Any, step: Step) -> None:
    """Put the page back without the line that the second writer added while the save was under way."""
    from .doctored import PAGES, _unguarded

    [edit] = step.meanwhile
    line = edit.new.removeprefix(_HEADING).encode()  # type: ignore[union-attr]
    for path in twin.pages():
        (body,) = twin.conn.execute(f"SELECT body FROM {PAGES} WHERE path = ?", (path,)).fetchone()
        if line in body and not path.endswith(".json"):
            shorter = body.replace(line, b"", 1)
            with _unguarded(twin.conn, PAGES):
                twin.conn.execute(f"UPDATE {PAGES} SET body = ? WHERE path = ?", (shorter, path))
            twin.replace(path, shorter, PAGES)


class Fault(NamedTuple):
    """One fault: whether it is made in a save, and the change to the store."""

    name: str
    at: Callable[[Save, Step], bool]
    tamper: Callable[[Any, Step], None]

    def saves(self, made: History) -> list[Save]:
        return [save for save in made.saves if made.case.steps[save.step].expect == SAVED
                and self.at(save, made.case.steps[save.step])]


FAULTS = {
    "late_index": Fault(f"a row of an index left out from save {LATE} on",
                        lambda save, step: save.number >= LATE and step.tool in _NOTED, _lose_index_row),
    "second_writer": Fault("the second writer's change lost",
                           lambda save, _step: save.other in ("other_page", "linked_page"), _lose_the_other_writer),
}


class Doctored:
    """Python with one of the `FAULTS`, made in the live store once a save's own rows are there."""

    def __init__(self, python: Any, camera: Any, vault: Path, made: History, fault: str) -> None:
        self._python, self._camera, self._vault, self._made = python, camera, vault, made
        self._fault = FAULTS[fault]
        self._at = {save.step for save in self._fault.saves(made)}

    async def call(self, at: Any, step: Step, arguments: Any) -> Any:
        return await self._python.call(at, step, arguments)

    def settled(self, at: Any, before: Any) -> bool:
        from .doctored import Tampered, _replace

        if at.step not in self._at:
            return False
        files: dict[Path, bytes | None] = {}
        with closing(sqlite3.connect(self._python.store, timeout=30, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._fault.tamper(Tampered(conn, self._vault, before, self._camera.columns, files), self._made.case.steps[at.step])
            conn.execute("COMMIT")
        for path, content in files.items():
            _replace(path, content)  # type: ignore[arg-type]
        return True
