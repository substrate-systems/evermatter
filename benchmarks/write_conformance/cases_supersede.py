"""The cases of `supersede_note`: a new note that takes the place of an older one, which stays and names it."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .cases import (
    _ALONE,
    _LONG,
    _PYTHONS,
    _REFUSED,
    _ROSTER,
    _TIDE,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _observe,
    _page,
    _read,
    _reply,
    _search,
)

_UNITS = "\n\n## Observations\n- [finding] {} #harbor"


def _supersede(
    note: str | Callable[[Replies], str], title: str, content: str, expect: str = SAVED, *, why: str | None = "An invented change.",
    finding: str = "One bell is enough", linked: bool = False, meanwhile: Sequence[Edit] = (), **more: Any,
) -> Step:
    given = {"title": title, "content": content + _UNITS.format(finding), "why": why,
             "unlinked_reason": None if linked else _ALONE, **more}
    return Step("supersede_note", lambda replies: {
        "note": note(replies) if callable(note) else note, **{name: value for name, value in given.items() if value is not None},
    }, expect, meanwhile=meanwhile)


_TYPED = {"status": "active", "created": "2026-03-01T08:00:00Z", "updated": "2026-03-01T08:00:00Z", "sources": "[]", "tags": "[]"}


def _older(bell: str, **more: Any) -> Step:
    """The older page of a case. The cases of a run share one vault, so each one names a bell of its own."""
    return _create(f"{bell} rope method", f"Tie the {bell.lower()} twice.\n\n## Observations\n- [finding] Two knots hold #harbor", **more)


def _naming(bell: str, missing: str) -> Step:
    """The older page of a case with a link to a page that is not there."""
    return _create(f"{bell} rope method", f"Hangs at the [[{missing}]].\n\n## Observations\n- [finding] Two knots hold #harbor")


def _other_hand(bell: str, number: int, *lines: str, without: str = "") -> Step:
    """The older page of a case as another writer leaves it: an editor, or an older version of the product.

    The index pages do not count it, so the next new note is Python's, whatever the older page holds. A case that asks
    the engine about the older page makes a note in between.
    """
    held = [f"{field}: {value}" for field, value in _TYPED.items() if field != without]
    front = "\n".join([*held, *lines]) + "\n"
    return _observe(_ROSTER, f"The rota of the {bell.lower()} was agreed", meanwhile=(
        _page(f"{bell} rope method", number, front=front),))


def _replaced(bell: str, expect: str = SAVED, **more: Any) -> Step:
    """The note that takes the place of the older page of the case."""
    given = {"note": f"{bell} rope method", "title": f"{bell} chain method", "content": f"Hang the {bell.lower()} on a chain.", **more}
    return _supersede(given.pop("note"), given.pop("title"), given.pop("content"), expect, **given)


def _old(bell: str) -> Step:
    return _read(f"{bell} rope method")


def _new(bell: str) -> Step:
    return _read(f"{bell} chain method")


def _letter_of(bell: str, called: str = "letter") -> Step:
    # A text of its own: the service answers a letter that it holds already with the first one.
    return Step("save_source", {"title": f"{bell} {called}", "source_kind": "letter", "content": f"The {called} of the {bell.lower()} is cast.\n"},
                SAVED)


CASES: tuple[Case, ...] = (
    Case("supersede_note/plain", (_older("Bell"), _replaced("Bell"), _old("Bell"), _new("Bell"), _search("bell chain"))),
    Case("supersede_note/no_reason", (_older("Hollow bell"), _replaced("Hollow bell", "MISSING_ARGUMENT", why=None), _old("Hollow bell"))),
    Case("supersede_note/blank_reason", (_older("Quiet bell"), _replaced("Quiet bell", why=" "), _new("Quiet bell"))),
    Case("supersede_note/names_a_missing_page", (  # the older page names another one
        _naming("Jetty bell", "Unmade jetty"), _replaced("Jetty bell", content="Hangs at the [[Unbuilt mole]].", project="harbor"),
        _new("Jetty bell"),
    )),
    Case("supersede_note/names_the_same_missing_page", (  # Python asks about the name as about a new one
        _naming("Mole bell", "Unlit mole"), _replaced("Mole bell", content="Hangs between the [[Unlit mole]] and the [[Unlit quay]]."),
        _new("Mole bell"),
    )),
    Case("supersede_note/same_title", (_older("Twin bell"), _replaced("Twin bell", title="Twin bell rope method"), _old("Twin bell"))),
    Case("supersede_note/same_title_in_other_case", (
        _older("Loud bell"), _replaced("Loud bell", title="Loud Bell Rope Method"), _read("Loud Bell Rope Method"),
    )),
    Case("supersede_note/reason_of_some_lines", (
        _older("Storm bell"), _replaced("Storm bell", why="  The knot slips.\n\nA chain holds `well` \u2014 \u6e2f\u53e3.\n"), _new("Storm bell"),
    )),
    Case("supersede_note/cited", (
        _letter_of("Cast bell"), _older("Cast bell", sources=["[[Cast bell letter]]"], tags=["rope"], project="harbor"),
        _replaced("Cast bell", sources=["[[Cast bell letter]]"], tags=["tides", "chain"], projects=["harbor"]),
        _old("Cast bell"), _new("Cast bell"), _read("Cast bell letter"),
    )),
    Case("supersede_note/several_sources", (
        _letter_of("Twice bell"), _letter_of("Twice bell", "answer"), _older("Twice bell", sources=["[[Twice bell letter]]"]),
        _replaced("Twice bell", sources=["[[Twice bell letter]]", "[[Twice bell answer|the answer]]"]),
        _new("Twice bell"), _read("Twice bell letter"), _read("Twice bell answer"),
    )),
    Case("supersede_note/typed", (
        _older("Cracked bell", tags=["rope"]),
        _replaced("Cracked bell", type="failure", fields={"severity": "serious", "topics": ["travel"]}),
        _old("Cracked bell"), _new("Cracked bell"),
    )),
    # The new note keeps the topics of the older page, unless the call sends its own.
    Case("supersede_note/keeps_topics", (
        _older("Choir bell", fields={"topics": ["travel", "food"]}), _replaced("Choir bell"), _old("Choir bell"), _new("Choir bell"),
    )),
    Case("supersede_note/other_topics", (
        _older("Tower bell", fields={"topics": ["travel"]}), _replaced("Tower bell", fields={"topics": "food"}), _new("Tower bell"),
    )),
    Case("supersede_note/clears_topics", (
        _older("Bow bell", fields={"topics": ["travel"]}), _replaced("Bow bell", fields={"topics": []}), _new("Bow bell"),
    )),
    # The new note is filed by its domain under the month of the work.
    Case("supersede_note/filed", (
        _older("Split bell"),
        _replaced("Split bell", type="experiment", tags=["rope"], fields={
            "started": "2026-02-03", "duration": "nine days", "domain": "equipment"}),
        _old("Split bell"), _new("Split bell"),
    )),
    Case("supersede_note/names_an_entity", (
        _older("Hall bell"), _replaced("Hall bell", content="The [[Marlowe Tide Cooperative]] hangs it on a chain."), _new("Hall bell"),
    )),
    Case("supersede_note/another_type", (_older("Fog bell"), _replaced("Fog bell", type="pattern"), _new("Fog bell"))),
    Case("supersede_note/successor", (  # the page in the middle names one page on each side
        _older("Third bell"), _replaced("Third bell"),
        _replaced("Third bell", note="Third bell chain method", title="Third bell wire method", finding="A wire is enough"),
        _old("Third bell"), _new("Third bell"), _read("Third bell wire method"), _search("third bell wire"),
    )),
    Case("supersede_note/without_status", (
        _other_hand("Bare bell", 0xE8, without="status"), _older("Bare gong"), _replaced("Bare bell"), _old("Bare bell"), _new("Bare bell"),
    )),
    Case("supersede_note/without_updated", (
        _other_hand("Old bell", 0xE9, without="updated"), _older("Old gong"), _replaced("Old bell"), _old("Old bell"),
    )),
    Case("supersede_note/beside_an_uncounted_page", (  # the older page is sound, and the index pages miss another one
        _older("Moor bell"), _other_hand("Stray bell", 0xEF), _replaced("Moor bell"), _old("Moor bell"), _new("Moor bell"),
    )),
    Case("supersede_note/by_id", (_older("Pier bell"), _old("Pier bell"), _replaced("Pier bell", note=_reply(1, "id")), _old("Pier bell"))),
    Case("supersede_note/by_old_id", (  # Python takes the id of an older version, and replaces the page as it is now
        _older("Late bell"), _old("Late bell"), _observe("Late bell rope method", "One knot slipped"),
        _replaced("Late bell", note=_reply(1, "id")), _old("Late bell"),
    )),
    Case("supersede_note/linked_page", (  # other pages link to the older one, and the answers about them follow
        _supersede(_TIDE, "Harbor tide table", f"Compares it with [[{_ROSTER}]].", linked=True),
        _read(_TIDE), _read("Harbor tide table"), _read(_ROSTER), _observe(_ROSTER, "The table came late"),
        _observe("Harbor tide table", "The table hangs in the shed"),
    )),
    # What the engine has to leave to Python, whatever its transaction can write. A type takes the fields that it has.
    Case("supersede_note/preview", (_older("Glass bell"), _replaced("Glass bell", READ, preview=True), _old("Glass bell"))),
    Case("supersede_note/fields", (_older("Dock bell"), _replaced("Dock bell", fields={"severity": "low"}), _new("Dock bell"))),
    Case("supersede_note/vocabulary_decision", (
        _older("Green bell"), _replaced("Green bell", vocabulary_decision={"evidence_fingerprint": "0" * 64, "outcome": "defer"}), _old("Green bell"),
    )),
    Case("supersede_note/blank_title", (_older("Blank bell"), _replaced("Blank bell", "MISSING_ARGUMENT", title=" "), _old("Blank bell"))),
    Case("supersede_note/taken_title", (_older("Taken bell"), _replaced("Taken bell", title=_LONG), _old("Taken bell"))),
    Case("supersede_note/absent_page", (_replaced("Lost bell", "OLD_NOT_FOUND"),), python=_REFUSED),
    Case("supersede_note/replaced_already", (
        _older("Spent bell"), _replaced("Spent bell"), _replaced("Spent bell", "ALREADY_SUPERSEDED", title="Spent bell wire method"),
        _old("Spent bell"),
    )),
    Case("supersede_note/names_a_successor", (
        _other_hand("Named bell", 0xEA, 'superseded_by: ["[[Dockside memo]]"]'), _replaced("Named bell"), _old("Named bell"),
    )),
    Case("supersede_note/of_a_class", (
        _other_hand("Sick bell", 0xEB, "sensitivity: health"), _replaced("Sick bell"), _old("Sick bell"), _new("Sick bell"),
    )),
    Case("supersede_note/entity", (_replaced("Guild bell", note="Marlowe Tide Cooperative"), _new("Guild bell")), python=_PYTHONS),
    Case("supersede_note/source", (_letter_of("Maker bell"), _replaced("Maker bell", "INVALID_REPLACE", note=_reply(0, "path"))), python=_REFUSED),
    Case("supersede_note/withheld", (
        _replaced("Outside bell", "WRITE_REFUSED", note="Dockside mooring checklist")._replace(external=True),
        _read("Dockside mooring checklist"),
    ), GOVERNED, python=_REFUSED),
    # Another writer commits between the core's plan and its turn.
    Case("supersede_note/meanwhile_older_page", (
        _older("Ice bell"), _replaced("Ice bell", meanwhile=(Edit("Ice bell rope method", "twice.", "three times."),)),
        _old("Ice bell"), _new("Ice bell"),
    )),
    Case("supersede_note/meanwhile_same_title", (
        _older("Frost bell"), _replaced("Frost bell", meanwhile=(_page("Frost bell chain method", 0xEC),)),
        _old("Frost bell"), _search("frost bell chain"),
    )),
)
