"""A turn that names many subjects loses none of them in silence.

Every phrase is searched on its own, so a subject with one page keeps its chance beside subjects with many.
Every page a turn names apart is carried, the pages that are found and not carried are listed, and a list
that had to stop says so. All names here are invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_governance_egress import OPEN_PATH, RESTRICTED_PATH, _external, write_rule, write_scope
from test_working_set_carry import _write, seed_ordinary_notes
from test_working_set_egress import _packet, _release

from evermatter import (
    context_views,
    lexstore,
    recall_summary,
    working_set,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import egress
from evermatter.governance.principal import request_scope

NOTES = "Knowledge Base/Notes/Research"
#: Each subject is two words that no other page says, so each is a phrase of its own.
SUBJECTS = (
    "kelvane throughput",
    "quillon vantry",
    "tarnmoor lattice",
    "brasken ferrule",
    "ostrel plinth",
    "wexlow gantry",
    "moorhen spindle",
    "caldrin trellis",
)


def _slug(name: str) -> str:
    return name.replace(" ", "-")


def _page(vault: Path, subject: str, *, copy: int = 0, padding: int = 0, repeats: int = 1) -> str:
    """A note about one subject. `padding` is unrelated prose, which lowers the page's rank."""
    suffix = f"-{copy}" if copy else ""
    path = f"{NOTES}/{_slug(subject)}{suffix}.md"
    prose = " ".join(f"The {subject} changed in week {week}." for week in range(1, repeats + 1))
    filler = " ".join(["This note records an ordinary week of work."] * padding)
    _write(
        vault / path,
        "---\ntype: research-note\nstatus: active\nupdated: 2026-09-10\n---\n\n"
        f"# Working paper {_slug(subject)[:3]}{copy}\n\n## Summary\n\n"
        f"- [decision] {prose} ^s-{copy}\n\n{filler}\n",
    )
    return path


def _ready(vault: Path) -> None:
    lexstore.ensure_fresh(vault)
    working_set_runtime.reset_caches_for_tests()
    working_set_index.WorkingSetIndex(vault).rebuild()


def _turn(subjects) -> str:
    return " ".join(f"What did we decide about the {subject}?" for subject in subjects)


@pytest.fixture
def subjects_vault(vault: Path) -> Path:
    seed_ordinary_notes(vault)
    return vault


def _single_page_groups(vault: Path, turn: str) -> set[str]:
    groups, state = working_set_runtime.carry_named_groups(vault, turn)
    assert state == "available"
    return {group[0][0] for group in groups if len(group) == 1}


def test_a_subject_with_one_page_keeps_its_place_beside_subjects_with_many(subjects_vault: Path) -> None:
    """Six subjects shared one window of ranked pages, and the strong pages of five of them filled it."""
    *crowded, alone = SUBJECTS[:6]
    for subject in crowded:
        for copy in (1, 2, 3):
            _page(subjects_vault, subject, copy=copy, repeats=12)
    lone = _page(subjects_vault, alone, padding=120)
    _ready(subjects_vault)

    assert _single_page_groups(subjects_vault, _turn((*crowded, alone))) == {lone}


def test_every_named_subject_is_searched_when_their_words_outnumber_the_query_budget(
    subjects_vault: Path,
) -> None:
    """Eight subjects of two words each ask for more words than one query keeps, so the last pages were not ranked."""
    pages = {_page(subjects_vault, subject) for subject in SUBJECTS}
    _ready(subjects_vault)

    assert _single_page_groups(subjects_vault, _turn(SUBJECTS)) == pages


def test_subjects_in_one_list_are_searched_apart(subjects_vault: Path) -> None:
    """The names of a list stand as close together as the words of one name, so the whole list was one phrase."""
    pages = {_page(subjects_vault, subject) for subject in SUBJECTS[:5]}
    _ready(subjects_vault)

    turn = "Compare the " + ", the ".join(SUBJECTS[:4]) + f" and the {SUBJECTS[4]}."

    assert _single_page_groups(subjects_vault, turn) == pages


def test_a_phrase_that_no_page_holds_asks_no_query(
    subjects_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long message full of names the vault never saw must not pay one search for each of them."""
    page = _page(subjects_vault, SUBJECTS[0])
    _ready(subjects_vault)
    asked: list[object] = []
    real = lexstore.search_bm25_result

    def spy(*args, **kwargs):
        asked.append(kwargs.get("corroboration_groups"))
        return real(*args, **kwargs)

    monkeypatch.setattr(lexstore, "search_bm25_result", spy)
    assert _single_page_groups(subjects_vault, _turn(SUBJECTS)) == {page}
    assert len(asked) == 1


def test_past_the_runaway_bound_the_last_phrases_share_one_search(
    subjects_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound stops a runaway number of searches; the phrases past it are still looked up, together."""
    pages = {_page(subjects_vault, subject) for subject in SUBJECTS}
    _ready(subjects_vault)
    monkeypatch.setattr(working_set, "RETRIEVAL_CARRY_MAX_PHRASES", 3)

    groups, state = working_set_runtime.carry_named_groups(subjects_vault, _turn(SUBJECTS))

    assert state == "available"
    assert [len(group) for group in groups] == [1, 1, 6]
    assert {path for group in groups for path, _score in group} == pages


# --------------------------------------------------------------------------- #
# Reach: what a turn names is carried, or listed, or said to be left out
# --------------------------------------------------------------------------- #

UNLISTED = {"role": "anchors", "reason": "not_listed"}


def _compiled(vault: Path, turn: str) -> dict:
    return working_set.compile_packet(vault, turn=turn, max_chars=20_000)


def _by_status(packet: dict, status: str) -> list[str]:
    return [anchor["path"] for anchor in packet["anchors"] if anchor["status"] == status]


def test_every_page_that_a_turn_names_apart_is_carried(subjects_vault: Path) -> None:
    """A packet held three named pages, so the fourth subject of a message vanished without a word."""
    pages = {_page(subjects_vault, subject) for subject in SUBJECTS[:5]}
    _ready(subjects_vault)

    packet = _compiled(subjects_vault, _turn(SUBJECTS[:5]))

    assert set(_by_status(packet, "retrieval_carried")) == pages
    # One lens serves three statements. The pages past them stand as pointers, which say how to read them.
    told = {unit["provenance"]["path"] for unit in packet["units"]} | {
        pointer["anchor"] for pointer in packet["pointers"] if pointer["reason"] == "role_cap"
    }
    assert told == pages
    assert UNLISTED not in packet["missing"]


def test_a_subject_with_two_pages_is_listed_beside_the_page_that_is_carried(subjects_vault: Path) -> None:
    """Nothing chooses between two pages, but both were found, and the reply was silent about them."""
    carried = _page(subjects_vault, SUBJECTS[0])
    question = {_page(subjects_vault, SUBJECTS[1], copy=copy) for copy in (1, 2)}
    _ready(subjects_vault)

    packet = _compiled(subjects_vault, _turn(SUBJECTS[:2]))

    assert _by_status(packet, "retrieval_carried") == [carried]
    assert set(_by_status(packet, "retrieval_named")) == question
    assert {unit["provenance"]["path"] for unit in packet["units"]} == {carried}


def test_a_cut_list_holds_a_page_of_every_subject_and_says_that_it_was_cut(
    subjects_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subject whose pages rank low still gets a place, and the reply says that more pages were found."""
    strong = SUBJECTS[0]
    for copy in (1, 2, 3):
        _page(subjects_vault, strong, copy=copy, repeats=12)
    weak = [
        {_page(subjects_vault, subject, copy=copy, padding=120) for copy in (1, 2)} for subject in SUBJECTS[1:3]
    ]
    _ready(subjects_vault)
    monkeypatch.setattr(working_set, "RETRIEVAL_NAMED_MAX", 3)

    packet = _compiled(subjects_vault, _turn(SUBJECTS[:3]))
    listed = _by_status(packet, "retrieval_named")

    assert packet["abstained"] is True
    assert len(listed) == 3
    assert all(pages & set(listed) for pages in weak)
    assert UNLISTED in packet["missing"]
    recall_summary.attach(packet)
    assert recall_summary._LIMIT_MORE_NAMED in packet["limits"]


def test_every_title_that_a_turn_says_is_listed(subjects_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Five pages named by their titles in ordinary words: two of them went missing."""
    pages = [_page(subjects_vault, subject) for subject in SUBJECTS[:5]]
    _ready(subjects_vault)
    hits = tuple((path, 5.0 - rank) for rank, path in enumerate(pages))
    monkeypatch.setattr(
        working_set_runtime, "title_listing",
        lambda *_args, **_kwargs: working_set_runtime.TitleListing(hits, hits, "available"),
    )

    packet = _compiled(subjects_vault, "how did the meeting and the review go this week")
    assert _by_status(packet, "retrieval_named") == pages
    assert UNLISTED not in packet["missing"]

    monkeypatch.setattr(working_set, "RETRIEVAL_NAMED_MAX", 4)
    packet = _compiled(subjects_vault, "how did the meeting and the review go this week")
    assert _by_status(packet, "retrieval_named") == pages[:4]
    assert UNLISTED in packet["missing"]


def test_people_that_carried_pages_name_keep_places_beside_many_pages() -> None:
    """Six carried pages used up every place, so the people whom the pages name would no longer be listed."""
    assert [working_set._links_room(carried) for carried in (1, 3, 6, 12)] == [5, 3, 3, 3]


def test_a_page_that_is_only_listed_does_not_stand_for_the_withheld_material(vault: Path) -> None:
    """With its carried page withheld, a packet must abstain, and no count may hint at the withheld page."""
    write_scope(vault)
    write_rule(vault, ceiling=0)
    packet = _packet()
    packet["anchors"] = [
        {**packet["anchors"][0], "kind": "page", "status": "retrieval_carried", "evidence": ["retrieval"]},
        {**packet["anchors"][1], "kind": "page", "status": "retrieval_named", "evidence": ["retrieval"]},
    ]

    with request_scope(_external()):
        guarded = egress.guard_working_set(vault, packet, _release())

    assert guarded is not None
    assert guarded["abstained"] is True
    assert guarded["units"] == [] and guarded["current_state"] == []
    assert _by_status(guarded, "retrieval_named") == [OPEN_PATH]
    assert RESTRICTED_PATH not in str(guarded)
    assert guarded["missing"] == []


def test_the_turn_slice_says_that_more_pages_are_named() -> None:
    """The slice lists leads alone, so the gap of its compile had no way into the reply."""
    lead = {"ref": "a.md", "path": "a.md", "status": "retrieval_named", "evidence": ["retrieval"]}
    packet = {"abstained": True, "abstention": {"reason": "unresolved"}, "anchors": [lead], "missing": []}

    assert context_views.turn_leads(packet).cut is False
    assert context_views.turn_leads({**packet, "missing": [UNLISTED]}).cut is True

    reply = {"map": {"items": []}, "turn_slice": {"state": "ready", "items": [lead], "more_named": True}}
    recall_summary.attach(reply)
    assert reply["limits"] == [recall_summary._LIMIT_MORE_NAMED]
