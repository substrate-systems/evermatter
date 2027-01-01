"""A turn that names many subjects loses none of them in silence.

Every phrase is searched on its own, so a subject with one page keeps its chance beside subjects with many.
Every page a turn names apart is carried, the pages that are found and not carried are listed, and a list
that had to stop says so. All names here are invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_working_set_carry import _write, seed_ordinary_notes

from evermatter import lexstore, working_set, working_set_index, working_set_runtime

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
