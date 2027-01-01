"""The page that Python's own writers make of a request, header and body, for the audit of the save core (`save_audit_asked`).

Each function here calls the writer's own functions, so no rule of a writer stands here a second time. A writer takes its
values from three places: the request, the earlier page, and the vault at that moment (the clock, a new identity, the page
that a link names, a word that only the vault's own registry knows). The first two are given. A value of the third kind is
taken from the page that the save left, once its form is right, and ``left`` names it when nothing here can settle it.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, NamedTuple

from . import (
    add,
    edit,
    episode_capture,
    episode_memory,
    markdown_regions,
    memory_refs,
    note,
    note_types,
    observe_memory,
    page_ids,
    public_tools,
    record_formats,
    replace,
    semantic_kinds,
    semantic_labels,
    semantic_language_registry,
    semantic_units,
    sensitivity_classes,
    source_taxonomy,
    vault,
)
from .episode_model import EpisodeError
from .governance.principal import OWNER_AUDIENCE
from .vocabulary import registry

#: What a save did other than it was asked, in the text of the page.
EARLIER_TEXT, ASKED_TEXT, REPLACED_TEXT, REPLACED_NOTE = (
    "body.earlier:changed", "body.asked:missing", "body:not_as_asked", "replaced_note.body:changed")
#: More lines than the request has; a unit in another form; every line there, but not in its place; or other blank lines.
UNASKED_TEXT, ASKED_FORM, ELSEWHERE, BLANK_LINES = (
    "body.unasked:added", "body.asked:form", "body.asked:elsewhere", "body.blank_lines:changed")
#: A link that leads to another page than Python's writer names, to none, or by a name that Python writes in full.
LINK_ELSEWHERE = "body.link:elsewhere"
#: A unit under a name that another line of the page already has.
NAME_TAKEN = "body.name:taken"
#: In its header: a key of the earlier page that the save does not write; one that it writes; a key that nobody asked for;
#: and the same lines in another order. No class names the key, which can be a word of the owner's.
EARLIER_HEADER, HEADER_LINE, UNASKED_LINE, HEADER_MOVED = (
    "header.earlier:changed", "header:not_as_asked", "header.unasked:added", "header:moved")
#: The marks around the header are not the ones that Python writes, so no reader or another one finds the header.
HEADER_FORM = "header:form"
REPLACED_HEADER = "replaced_note.header:changed"
#: The core saved what Python's writer refuses.
PYTHON_REFUSES = "request:python_refuses"

_ANY_LINK = re.compile(r"\[\[[^\]]*\]\]")
#: The heading over the observations of one line, which the first of them brings along.
SECTION = "## Observations"
#: The name of a unit, at the end of its line or in its row.
UNIT_NAME = re.compile(r"(?:^- id:|.\s\^)\s*([0-9A-Za-z-]+)$")
#: What follows the name that a unit's words give when the page has or had that name (`unit_anchors.allocate`).
NAME_AGAIN = r"(?:-\d+)?(?:-[0-9a-f]{12}(?:-\d+)?)?"
#: The lists of a recap, in the order in which its body shows them.
_RECAP_LISTS = ("worked_on", "decided", "open", "said")
#: The start of an entry of a header: a key at the start of its line.
_KEY = re.compile(r"""("[^"]*"|'[^']*'|[^\s#\-"'\[{][^:]*):(?=\s|$)""")
#: Values that no page has, in place of one that a page lacks or states in a wrong form. The entry then counts as wrong.
_NO_TIME, _NO_IDENTITY, _NO_EPISODE = "0001-01-01T00:00:00Z", "00000000-0000-4000-8000-000000000000", f"ep-{'0' * 31}1"

#: How far the moment that a page states may lie from its commit: the core commits no save whose token is older or newer.
FRESH_SECONDS = 3600.0
#: How much older than its commit a moment must be before it can be one that the save should have renewed.
RENEWED_SECONDS = 60.0
#: How far the day of a zone can be behind and ahead of the day in UTC.
_ZONES = (-12 * 3600.0, 14 * 3600.0)

#: What sets the saved target of a link apart from the one that Python writes for the asked one: nothing, `LINK_ELSEWHERE`,
#: or the reason why that cannot be told.
JudgeLink = Callable[[str, str], str | None]


class Unsettled(Exception):
    """No rule can settle this save, for the reason that it states."""


#: What the journal of a save has of a page that the save replaced: no text at all, or one that the page did not have. The
#: core puts that text on the disk before it commits, so neither is a save that cannot be judged.
EARLIER_UNSAID, EARLIER_MISSTATED = "journal.earlier:missing", "journal.earlier:value"


class Wrong(Exception):
    """The save did what no right one does: the class that it states."""


@dataclass(frozen=True, slots=True)
class Page:
    """A page: its header or None, every character below it, and the marks that set the header off, as they are written."""

    header: str | None
    below: str
    opened: str = "---\n"
    closed: str = "\n---\n"

    @classmethod
    def of(cls, text: str) -> Page:
        if (match := vault.frontmatter_match(text)) is None:
            return cls(None, text)
        return cls(match[1], match[2], text[:match.start(1)], text[match.end(1):match.start(2)])

    @classmethod
    def before(cls, text: str) -> Page:
        """The page that a save found. Where its header has no end, no rule says what a right save makes of it."""
        page = cls.of(text)
        if page.header is None and text.lstrip("\ufeff").startswith("---"):
            raise Unsettled("header_form")
        return page

    @classmethod
    def after(cls, text: str, before: Page | None = None) -> Page:
        """The page that a save left: a new one, or the one that was ``before``."""
        page = cls.of(text)
        if page.header is None and (before is None or before.header is not None):
            raise Wrong(HEADER_FORM)
        return page

    @property
    def marks(self) -> tuple[str, str] | None:
        return None if self.header is None else (self.opened, self.closed)

    @property
    def values(self) -> dict[str, Any]:
        return vault.parse_frontmatter(self.whole)[0]

    @property
    def body(self) -> str:
        """The text as the parser gives it: without the blank line that may stand below the header."""
        return self.below.removeprefix("\n")

    @property
    def whole(self) -> str:
        return self.below if self.header is None else f"{self.opened}{self.header}{self.closed}{self.below}"


class Clock:
    """Which moments the page of a save may state, by the one at which the store dates its commit.

    A writer takes the moment from its own clock before the commit, so the audit can only judge how far apart they are.
    ``at`` is None where the store does not say when the commit was.
    """

    def __init__(self, at: float | None, left: list[str]) -> None:
        self.at, self._left = at, left

    def stamp(self, page: Page, key: str, before: Page | None = None) -> str:
        """The moment to the second that ``page`` states at ``key``, or one that no page has when it cannot be right."""
        if (stated := _stated(page, key, dt.datetime)) is None:
            return _NO_TIME
        if self.at is None:
            self._left.append("moment")
            return stated
        age = self.at - dt.datetime.fromisoformat(stated).timestamp()
        if abs(age) > FRESH_SECONDS + 1:
            return _NO_TIME
        if age > RENEWED_SECONDS and before is not None and stated == _stated(before, key, dt.datetime):
            self._left.append("moment")  # the one that the page had, unless two saves had one second
        return stated

    def day(self, page: Page, key: str) -> str:
        """The day that ``page`` states at ``key``, in the zone of the machine."""
        return self.right_day(_stated(page, key, dt.date) or "")

    def right_day(self, stated: str) -> str:
        """The day ``stated``, or one that no page has when no zone had it at that moment."""
        if not _is_day(stated):  # a file name can have anything there, and as a text it can stand between two days
            return _NO_TIME
        if self.at is not None and stated in self.days():
            return stated
        if self.at is not None and not _day(self.at - FRESH_SECONDS + _ZONES[0]) <= stated <= _day(
                self.at + FRESH_SECONDS + _ZONES[1]):
            return _NO_TIME
        self._left.append("moment")  # it is the day of another zone, which the machine may have had
        return stated

    def days(self) -> set[str]:
        """The days on which the writer's clock may have stood, by the zone that the machine has now."""
        return set() if self.at is None else {
            dt.datetime.fromtimestamp(self.at + off).date().isoformat() for off in (-FRESH_SECONDS, 0, FRESH_SECONDS)}


def _is_day(text: str) -> bool:
    try:
        return dt.date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def _day(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.UTC).date().isoformat()


def _stated(page: Page, key: str, form: type[dt.date]) -> str | None:
    """The moment at ``key`` in the one spelling that the writers have for a day or for a second, or None."""
    day = r"\d{4}(?:-\d{2}){2}"
    spelled = rf"{day}T\d{{2}}(?::\d{{2}}){{2}}Z" if form is dt.datetime else day
    if (found := re.search(rf'^{key}: "?({spelled})"?$', page.header or "", re.MULTILINE)) is None:
        return None
    try:
        form.fromisoformat(found[1])
    except ValueError:  # a month 13
        return None
    return found[1]


def difference(asked: str, now: str, *, missing: str = ASKED_TEXT, owned: Collection[str] | None = None) -> Iterator[str]:
    """What sets the page ``now`` apart from the one that was ``asked`` for.

    ``missing`` names a line of the text that is not there. ``owned`` are the keys of the header that the save writes, or
    None when it writes them all.
    """
    wanted, found = Page.of(asked), Page.of(now)
    if wanted.marks != found.marks:
        yield HEADER_FORM
    yield from _header_difference(entries(wanted.header), entries(found.header), owned)
    yield from _text_difference(wanted.below, found.below, missing)


def entries(header: str | None) -> list[tuple[str, str]]:
    """The keys of a header in their order, each with its lines as they are written."""
    found: list[tuple[str, str]] = []
    for line in header.split("\n") if header else ():
        if (key := _KEY.match(line)) or not found:
            found.append((key[1] if key else "", line))
        else:
            found[-1] = (found[-1][0], f"{found[-1][1]}\n{line}")
    return found


def _header_difference(
    asked: list[tuple[str, str]], now: list[tuple[str, str]], owned: Collection[str] | None,
) -> Iterator[str]:
    if asked == now:
        return
    lost = {HEADER_LINE if owned is None or key in owned else EARLIER_HEADER for key, _ in Counter(asked) - Counter(now)}
    more = Counter(key for key, _ in now) - Counter(key for key, _ in asked)
    yield from sorted(lost)
    if more:
        yield UNASKED_LINE
    elif not lost:
        yield HEADER_MOVED


def _text_difference(asked: str, now: str, missing: str) -> Iterator[str]:
    if asked == now:
        return
    wanted, found = filled(asked), filled(now)
    gone = Counter(wanted) - Counter(found)
    if gone and not (missing == ASKED_FORM and gone.keys() == {SECTION}):  # a unit without its section is out of its place
        yield missing
    elif Counter(found) - Counter(wanted):
        yield UNASKED_TEXT
    elif wanted != found:
        yield ELSEWHERE
    else:
        yield BLANK_LINES


def filled(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip()]


# --- links ------------------------------------------------------------------------------------


def linked(asked: str, now: str, judge: JudgeLink) -> tuple[str, list[str]]:
    """``asked`` with each link that a writer may rewrite as it stands in ``now``, where that is the same link rewritten.

    A writer gives a link the path of its page. The words beside the target, its anchor, and a link in code stay. Beside the
    text: what ``judge`` says of the targets that it does not find right.
    """
    said: list[str] = []
    rest = [now[start:end] for start, end in vault.rewritable_link_ranges(now)]
    parts, at = [], 0
    for start, end in vault.rewritable_link_ranges(asked):
        link = asked[start:end]
        parts.append(asked[at:start])
        at = end
        found = next((number for number, each in enumerate(rest) if _rewrites(link, each)), None)
        if found is not None:
            if (verdict := judge(link_target(link), link_target(rest[found]))) is not None:
                said.append(verdict)
            link = rest[found]
            del rest[:found + 1]
        parts.append(link)
    return "".join((*parts, asked[at:])), said


def _rewrites(asked: str, now: str) -> bool:
    if asked == now:
        return True
    target, _, words = asked[2:-2].partition("|")
    other, bar, other_words = now[2:-2].partition("|")
    return (bool(other.partition("#")[0].strip()) and target.partition("#")[2].strip() == other.partition("#")[2]
            and (words.strip() == other_words if words.strip() else not bar))


def link_target(link: str) -> str:
    """The page that a citation or a link names, as the writers read it."""
    link = link.strip()
    return (link[2:-2] if link.startswith("[[") and link.endswith("]]") else link).split("|", 1)[0].strip()


def names_path(target: str, path: str) -> bool:
    """Whether a link to ``target`` can name the page at ``path``: the end of its path, as each layout writes it."""
    target = target.removesuffix(".md")
    return bool(target) and f"/{path.removesuffix('.md')}".endswith(f"/{target}")


# --- a new observation ------------------------------------------------------------------------


def with_observation(
    before: Page, now: Page, args: Mapping[str, Any], text: str, added: list[str], clock: Clock,
) -> Iterator[tuple[str, list[str]]]:
    """The pages that Python's writer makes of ``before`` and the request, each with what no rule reads of it.

    The writer's own functions render and place the unit. The words that only the vault's registry knows come from the
    lines that the save ``added``.
    """
    try:
        for body, unread in _placed(before.body, args, text, added):
            yield with_body(before, now, body, clock), unread
    except observe_memory.ObserveMemoryError:
        raise Wrong(PYTHON_REFUSES) from None


def with_body(before: Page, now: Page, body: str, clock: Clock) -> str:
    """The page ``before`` with ``body``, as Python writes it after a change of a unit: with the day of the save."""
    day = SimpleNamespace(isoformat=lambda: clock.day(now, "updated"))
    return observe_memory._rebuild_source(before.whole, before.header, body, today=day)


def _placed(before: str, args: Mapping[str, Any], text: str, added: list[str]) -> Iterator[tuple[str, list[str]]]:
    unread: list[str] = []
    rows = {key: value for key, _, value in (
        line[2:].partition(": ") for line in reversed(added) if line.startswith("- "))}  # the unit's own rows come first
    category = observe_memory._canonical_category(args.get("category"))
    tags = observe_memory._canonical_tags(args.get("tags") or [])
    context = observe_memory._canonical_context(args.get("context"))
    days = {name: observe_memory._canonical_date(value, name)
            for name in ("check_by", "as_of", "until") if str(value := args.get(name) or "").strip()}
    verdict = stated_verdict(str(args.get("verdict") or ""), rows.get("verdict"), unread, "unit_verdict")
    kind = args.get("kind")
    is_dated = kind is None and bool(days.keys() & {"as_of", "until"}) and verdict is None and "check_by" not in days
    if is_dated:
        kind = next(key for key, known in semantic_kinds.pack().items() if "dated_default" in known.traits)
    elif not observe_memory.names_a_rich_kind(kind):
        kind = semantic_kinds.compact_kind()
    elif (kind := semantic_kinds.heading_aliases().get(
            named := semantic_language_registry.normalize_label(kind), named)) not in semantic_kinds.pack():
        unread.append("unit_kind")  # the registry knows it, and says too whether it is only the label of a line
        heading = next((line for line in added if line.startswith(("## ", "### ")) and line != SECTION), None)
        if heading is not None:
            kind, is_dated = semantic_language_registry.normalize_label(heading.lstrip("# ")), heading.startswith("###")
        elif not (days or verdict):
            kind = semantic_kinds.compact_kind()
    if kind == semantic_kinds.compact_kind() and (days or verdict):
        raise Wrong(PYTHON_REFUSES)  # a line has no place for them
    # The name comes from the words as the page has them.
    base = observe_memory._generated_anchor_base(kind, category, text, tags, context, (), None)
    name = _unit_name(before, args.get("anchor"), base, added, unread, is_certain="unit_kind" not in unread)

    def rendered(level: int) -> str:
        return observe_memory._render_unit(
            kind=kind, category=category, content=text, tags=tags, context=context, relations=(), anchor=name,
            verdict=verdict, heading_level=level, **days)

    if kind == semantic_kinds.compact_kind():
        yield observe_memory._add_compact(before, rendered(2)), unread
        return
    if is_dated and (nested := observe_memory._place_dated_block(before, rendered(3))) is not None:
        yield nested, unread
        # A vault can give the heading of the section to a kind of its own. The unit then stands at the end.
        unread = [*unread, "unit_place"]
    yield observe_memory._append_rich(before, rendered(2)), unread


def _unit_name(before: str, given: Any, base: str, added: list[str], unread: list[str], *, is_certain: bool) -> str:
    """The name of the new unit: the ``given`` one, or what Python's writer makes of ``base`` on the page ``before``."""
    taken = {unit.anchor for unit in semantic_units.parse_semantic_units(before).units if unit.anchor}
    if "^" in before:
        taken |= {marker.name for marker in markdown_regions.obsidian_blocks(before).names}
    if given is not None:
        if (name := str(given).strip()) in taken:
            raise Wrong(NAME_TAKEN)
        return name
    names = [found[1] for line in added if (found := UNIT_NAME.search(line))]
    if (name := semantic_units.available_name(base, taken)) in names:
        return name
    again = next((each for each in names if re.fullmatch(re.escape(base) + NAME_AGAIN, each)), None)
    if again in taken:
        raise Wrong(NAME_TAKEN)
    if again is None and (is_certain or not names):
        return name
    unread.append("unit_name")  # a unit that is gone had the name, or the name comes from a word of the vault's registry
    return again or names[0]


def cited_sources(page: Page) -> list[str]:
    """The targets of the links in the header's list of sources."""
    return [link_target(str(each)) for each in _listed(page.values.get("sources"))]


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def with_sources_of(page: Page, now: Page, more: int) -> Page | None:
    """``page`` as Python's writer cites the sources of ``now`` in it, when those are its own and at most ``more`` others."""
    own, sources = cited_sources(page), cited_sources(now)
    if not sources or not len(own) <= len(sources) <= len(own) + more or sources[:len(own)] != own:
        return None
    if len(own) == len(sources):
        return page  # it cited them already
    listed = [*_listed(page.values.get("sources")), *(f"[[{target}]]" for target in sources[len(own):])]
    return dataclasses.replace(
        page, header=record_formats.splice_frontmatter_fields(f"{page.header}\n", {"sources": listed}).removesuffix("\n"))


def stated_verdict(asked: str, stored: str | None, left: list[str], reason: str) -> str | None:
    """The key that ``asked`` spells, which the vault's registry alone knows when the shipped one does not."""
    if not asked.strip():
        return None
    key = semantic_language_registry.core_registry().resolve_label(semantic_labels.VERDICTS, asked)
    if key is None and stored:
        left.append(reason)
        return stored.strip()
    return key or asked


# --- an edit that replaces text ---------------------------------------------------------------


def with_text_replaced(
    before: Page, now: Page, edits: Sequence[tuple[str, str, bool]], clock: Clock, judge: JudgeLink,
) -> tuple[Page, list[str]]:
    """The page ``before`` after ``edits``: the old words, the new ones, and whether each occurrence is meant.

    Beside it: what ``judge`` says of the links in the new words, as `linked` gives it.
    """
    text = before.below
    refuse_marks(text, *(new for _old, new, _is_all in edits))
    for old, new, is_all in edits:
        text = _replaced(text, old, new, is_all=is_all)
    return with_text(before, now, text.rstrip() + "\n", clock, judge)


def with_text(before: Page, now: Page, text: str, clock: Clock, judge: JudgeLink) -> tuple[Page, list[str]]:
    """The page ``before`` with ``text``, in which `marked` words are new, and what ``judge`` says of the links in them."""
    text, said = _with_new_links(text, now.below, judge)
    header = None if before.header is None else edit._set_or_append(
        before.header, "updated", clock.stamp(now, "updated", before))
    return dataclasses.replace(before, header=header, below=text), said


#: Stands before each link of the new words that a writer may rewrite, until the page is whole. No page has this character.
_NEW_LINK = "\0"


def _with_new_links(asked: str, now: str, judge: JudgeLink) -> tuple[str, list[str]]:
    """``asked`` with each new link as it stands at its place in ``now``, where that is the same link rewritten."""
    said: list[str] = []
    links, asked_links = ([*vault.iter_wikilinks(_ANY_LINK, text)] for text in (now, asked))
    if len(asked_links) != len(links):
        return asked.replace(_NEW_LINK, ""), said
    parts, position = [], 0
    for match, stands in zip(asked_links, links, strict=True):
        link, there, before = match[0], stands[0], asked[position:match.start()]
        position = match.end()
        if before.endswith(_NEW_LINK):
            before = before.removesuffix(_NEW_LINK)
            if _rewrites(link, there):
                if (verdict := judge(link_target(link), link_target(there))) is not None:
                    said.append(verdict)
                link = there
        parts += before, link
    return "".join((*parts, asked[position:])), said


def _replaced(body: str, old: str, new: str, *, is_all: bool) -> str:
    """``body`` with ``new`` for ``old``, where the caller and the store cannot have read the body otherwise."""
    links = [match.span() for match in vault.iter_wikilinks(_ANY_LINK, body)]
    if "[[" in old or (is_all and links):
        raise Unsettled("linked_text")
    count = body.count(old) if old else 0
    at = body.find(old)
    # A caller reads a link by the title of its page, so old words that touch one may have stood elsewhere for it.
    if count == 0 or (count > 1 and not is_all) or any(start < at + len(old) and at < end for start, end in links):
        raise Unsettled("matched_by_title")
    return body.replace(old, marked(new))


def refuse_marks(*texts: str) -> None:
    """Leave a save open whose own words have the character that `marked` puts before a link."""
    if any(_NEW_LINK in text for text in texts):
        raise Unsettled("linked_text")


def marked(new: str) -> str:
    """The new words of a page with a mark before each link that a writer may rewrite, for `with_text`."""
    for start, _end in reversed(vault.rewritable_link_ranges(new)):
        new = f"{new[:start]}{_NEW_LINK}{new[start:]}"
    return new


# --- a new note, and the one that it replaces -------------------------------------------------


class Naming(NamedTuple):
    """What the names in the vault, as they were at one save, say of the pages that its request names."""

    judge: JudgeLink
    #: The one page that a name certainly led to, or None.
    page: Callable[[str], str | None]
    certain_pages: Callable[[Iterable[str]], int]
    #: Whether Python's writer names the page at a path by a text: `Names.is_name_of`.
    is_name: Callable[[str, str], bool]

    def written(self, link: Any, path: str) -> str:
        """The target of the stored ``link`` when Python names the page at ``path`` so, and else the path."""
        target = link_target(str(link or ""))
        return target if self.is_name(target, path) else path.removesuffix(".md")


class NewNote:
    """What Python's writer makes of a request for a note, beside the page ``now`` that the save left."""

    def __init__(
        self, now: Page, args: Mapping[str, Any], older: tuple[str, Page] | None, naming: Naming,
        type_of: Callable[[str], note_types.NoteType | None], left: list[str], clock: Clock,
    ) -> None:
        self._now, self._args, self._older, self._naming, self._type_of = now, args, older, naming, type_of
        self._left, self._stored, self._clock = left, now.values, clock
        self._fields = args["fields"] if isinstance(args.get("fields"), Mapping) else {}

    def text(self, title: str, content: str) -> str:
        asked = str(self._args.get("type") or note_types.DEFAULT_TYPE).strip()
        known = self.definition = self._type_of(asked)
        typed = {name: self._fields[name] for name in note_types.WRITER_FIELDS if name in self._fields}
        typed["outcome"] = stated_verdict(str(typed.get("outcome") or ""), self._stored.get("outcome"), self._left, "header")
        definition = known or SimpleNamespace(project_field=None, partition="none", statuses=("",), fields=())
        kind = str(self._stored.get("type") or "")
        if kind != asked and (kind.casefold() != asked.casefold() if known is None else kind != known.key):
            kind = asked  # the type of a page is spelled as the request spells it, or as the registry does
        project, projects = self._args.get("project"), list(dict.fromkeys(self._args.get("projects") or ()))  # each key once
        if (one := note._the_one_project(definition, project, projects)) is not None:
            project, projects = one, None
        text = note._render_note(
            definition=definition, note_type=kind, title=title, project=project, projects=projects or ([project] if project else None),
            status=self._fields.get("status") or definition.statuses[0], date_iso=self._clock.stamp(self._now, "created"),
            sources=self._sources(), tags=note._clean_tags(self._args.get("tags")), content=content, **typed,
            domain=self._domain(), medium=self._fields.get("medium"),
            exomem_id=memory_refs.read_identity(self._stored).id or _NO_IDENTITY,
            summary=note.folded_summary(self._fields.get("summary")), topics=self._topics(), sensitivity=self._sensitivity())
        if self._older is not None:
            text = replace._inject_supersedes(text, self._naming.written(self._stored.get("supersedes"), self._older[0]))
        unknown = {*self._fields} - {*note_types.WRITER_FIELDS, "status", "medium", "domain", "summary", "topics"}
        if known is None or unknown:
            self._left.append("header")
            text = self._with_stored(text, unknown | (self._of_an_unknown_type() if known is None else set()))
        return text

    def _of_an_unknown_type(self) -> set[str]:
        """The entries that only a type tells: where it files a page, what it asks for, its first status, and what its fields
        say when nobody gives them a value, such as ``n: 1``."""
        asked = {"status"} if not self._fields.get("status") else set()
        if self._args.get("project") or self._args.get("projects"):
            asked |= {"project", "projects"}
        unasked = {key for key, line in entries(self._now.header) if key in note._FIELD_LINES and line == note._FIELD_LINES[key](None)}
        return asked | unasked | {"domain", "medium"} | {*note_types.WRITER_FIELDS} & {*self._fields}

    def _with_stored(self, text: str, unread: Collection[str]) -> str:
        """``text`` with the ``unread`` entries as they are stored."""
        page = Page.of(text)
        asked, now = dict(entries(page.header)), entries(self._now.header)
        header = [line if key in unread else asked.pop(key, None) for key, line in now]
        rest = [line for key, line in asked.items() if key not in unread]
        return Page("\n".join(line for line in (*header, *rest) if line is not None), page.below).whole

    def _domain(self) -> str | None:
        asked = self._fields.get("domain", self._args.get("domain"))
        stored = self._stored.get("domain")
        if asked and stored and asked != stored and not _knows_domain(asked):
            self._left.append("header")
            return stored
        return asked

    def _topics(self) -> list[str] | None:
        asked = public_tools._topics_with_domain(dict(self._args))
        if asked is None:
            held = self._older[1].values.get("topics") if self._older is not None else None
            held = [held] if isinstance(held, str) else held if isinstance(held, list) else []
            return [topic for topic in held if isinstance(topic, str) and topic.strip()] or None
        asked = list(dict.fromkeys(map(str, [asked] if isinstance(asked, str) else asked)))
        stored = self._stored.get("topics")
        if isinstance(stored, list) and 0 < len(stored) <= len(asked) and stored != asked and set(stored) >= set(
                filter(_knows_domain, asked)) and not all(map(_knows_domain, asked)):
            self._left.append("header")
            return stored
        return asked

    def _sensitivity(self) -> tuple[str, ...]:
        if self._older is None:
            asked = self._args.get("sensitivity")
            return tuple(dict.fromkeys(map(registry.token, asked))) if isinstance(asked, list | tuple) else ()
        # The new note has the classes of the older one, but for those that the vault's registry no longer holds.
        stored = sensitivity_classes.classes_of(self._stored)
        shipped = sensitivity_classes.held_keys(None)
        held = dict.fromkeys(map(registry.token, sensitivity_classes.classes_of(self._older[1].values)))
        if any(key not in shipped and key not in stored for key in held):
            self._left.append("header")
        return tuple(key for key in held if key in shipped or key in stored)

    def _sources(self) -> list[str]:
        asked = [target for each in self._args.get("sources") or () if (target := link_target(str(each or "")))]
        named: dict[str, str] = {}
        for target in asked:  # Python cites a page once, by the first of its names
            named.setdefault(self._naming.page(target) or target, target)
        asked = [*named.values()]
        stored = self._stored.get("sources")
        stored = [link_target(each) for each in stored if isinstance(each, str) and each.startswith("[[")] if isinstance(
            stored, list) else []
        if not asked or not stored or not self._naming.certain_pages(asked) <= len(stored) <= len(asked):
            return asked
        if len(stored) != len(asked):  # two of them name one page
            self._left.append("header")
            return stored
        said = [self._naming.judge(*pair) for pair in zip(asked, stored, strict=True)]
        if any(verdict not in (None, LINK_ELSEWHERE) for verdict in said):
            self._left.append("header")
        # Python writes the path of the page that it finds, and else the name as it was asked.
        return [(self._naming.page(target) or target).removesuffix(".md") if verdict == LINK_ELSEWHERE else saved
                for target, saved, verdict in zip(asked, stored, said, strict=True)]


def _knows_domain(topic: str) -> bool:
    found = source_taxonomy.core_taxonomy().resolve_domain(topic)
    return found.status == "builtin" and found.key == topic


def marked_replaced(before: Page, now: Page, path: str, clock: Clock, naming: Naming) -> str:
    """The page ``before`` once the note at ``path`` replaced it."""
    links = now.values.get("superseded_by")
    link = links[-1] if isinstance(links, list) and links else links
    try:
        marked = replace._mark_superseded(before.whole, naming.written(link, path), clock.stamp(now, "updated", before))
    except replace.ReplaceError as error:
        raise Wrong(PYTHON_REFUSES) from error
    if marked == before.whole:
        raise Wrong(PYTHON_REFUSES)
    return marked


# --- a recap ----------------------------------------------------------------------------------


def are_the_pages(asked: Any, settled: Sequence[str]) -> bool:
    """Whether the references ``settled`` are those of the pages that a recap is ``asked`` to be about: each page once, in the
    first spelling of it. Python leaves out what is neither a reference nor a short id."""
    found: dict[str, str] = {}
    for name in (str(each).strip() for each in _listed(asked)):
        if (identity := memory_refs.canonical_id(name)) is not None:
            found.setdefault(identity, name)
        elif page_ids.is_page_id(name):
            identity = next((each for each in map(memory_refs.canonical_id, settled)
                             if each is not None and page_ids.id_head(each, "") == name.partition(".")[0]), None)
            if identity is None:
                return False
            found.setdefault(identity, memory_refs.memory_ref(identity))
    return list(found.values()) == list(settled)


def recap_page(before: Page | None, now: Page, args: Mapping[str, Any], left: list[str], clock: Clock) -> str:
    """The recap of the request as a new page, or in the place of the one that ``before`` holds."""
    recap = recap_of(before, now, args, left)
    if before is not None:
        when = dt.datetime.fromisoformat(clock.stamp(now, "updated", before))
        return episode_memory._revised_text(before.whole, before.values, before.body, recap, when)
    classes = args.get("sensitivity")
    kind = source_taxonomy.EPISODE_KIND
    return add._render_source(
        title=recap.subject, source_type=kind, date_iso=clock.stamp(now, "captured"), url=None, tags=[], why_captured=None,
        content=recap.body, exomem_id=memory_refs.read_identity(now.values).id or _NO_IDENTITY,
        extra_lines=add._episode_frontmatter_lines(kind, recap.frontmatter, ()) or (),
        sensitivity=tuple(dict.fromkeys(map(registry.token, classes))) if isinstance(classes, Sequence) else ())


def recap_of(before: Page | None, now: Page, args: Mapping[str, Any], left: list[str]) -> episode_capture.Recap:
    """What Python makes of the request for a recap, under the key of the request or of its page."""
    key = args.get("episode") or (now if before is None else before).values.get("episode")
    if not isinstance(key, str) or episode_capture.EPISODE_KEY_RE.match(key) is None:
        key = _NO_EPISODE
    try:  # the clock names the page and stands in no line of it
        recap = episode_capture.prepare(
            episode=key, when=dt.datetime.now(dt.UTC), audience=OWNER_AUDIENCE,
            **{name: args.get(name) for name in ("subject", "summary", "about", "client", *_RECAP_LISTS)})
    except EpisodeError:
        raise Wrong(PYTHON_REFUSES) from None
    stored = now.values.get("episode_digest")
    if (any(page_ids.is_page_id(str(each).strip()) for each in _listed(args.get("about")))
            and isinstance(stored, str) and re.fullmatch(r"[0-9a-f]{64}", stored) and stored != recap.digest):
        # The digest covers the pages that the short ids named at that moment.
        left.append("header")
        return dataclasses.replace(recap, digest=stored, frontmatter={**recap.frontmatter, "episode_digest": stored})
    return recap
