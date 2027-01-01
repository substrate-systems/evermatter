"""The room above the size that leads are chosen for keeps what was chosen, and brings no page that only looks alike."""

from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page

from evermatter import lexstore, working_set

#: Long names, so that the leads of one turn fill the room that they are chosen for.
CARS = ("saab", "volvo")
JOBS = ("front brakes", "rear axle", "cooling pump", "exhaust mounts", "gearbox oil", "door seals")
ENDING = "checked on the ramp behind the old harbour workshop with the long list of parts and their fitted places"


@pytest.fixture(autouse=True)
def maps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")


def _garage(vault: Path) -> dict[str, set[str]]:
    """Six service notes of each car, by car."""
    notes = {
        car: {_page(vault, f"{car} service of the {job} {ENDING}", body=f"The {car} had its service.\n") for job in JOBS}
        for car in CARS
    }
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return notes


def _leads(vault: Path, turn: str, chars: int | None) -> list[str]:
    packet = _activate(vault, turn=turn, **({} if chars is None else {"max_chars": chars}))
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]
    return [lead["source_ref"] for lead in packet["task_context"]["candidates"]]


def test_pages_that_share_only_a_word_do_not_fill_a_larger_reply(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _garage(vault)
    turn = "Where did I leave the ramp?"
    chosen = _leads(vault, turn, working_set.CHOICE_BUDGET_CHARS)
    assert chosen
    assert _leads(vault, turn, working_set.MAX_BUDGET_CHARS) == chosen
    unnamed = _leads(vault, turn, None)
    assert unnamed == chosen[:len(unnamed)] == _leads(vault, turn, working_set.LISTS_BUDGET_CHARS)
    # Chosen for the whole size that the reply may have, more of them would come.
    monkeypatch.setattr(working_set, "choice_size", working_set.clamp_budget)
    assert len(_leads(vault, turn, None)) > len(unnamed)


def test_every_page_that_the_turn_names_is_kept_where_the_reply_has_room(vault: Path) -> None:
    """The second car stands far from the word that the titles share with the turn."""
    notes = _garage(vault)
    turn = "When was the last service of the Saab and of the Volvo?"

    def told(chars: int | None) -> tuple[list[str], set[str], list[str]]:
        packet = _activate(vault, turn=turn, **({} if chars is None else {"max_chars": chars}))
        sliced = {item["title"] for item in packet["turn_slice"]["items"]}
        leads = packet["task_context"]["candidates"]
        gaps = [gap["reason"] for gap in packet["task_context"]["missing"]]
        return [lead["title"] for lead in leads], sliced | {lead["title"] for lead in leads}, gaps

    titles = {Path(path).stem for paths in notes.values() for path in paths}
    chosen, before, gaps = told(working_set.LISTS_BUDGET_CHARS)
    assert titles - before and "budget" in gaps, "the smaller size must leave a named page out"
    leads, served, gaps = told(None)
    assert titles <= served and "budget" not in gaps
    # What the smaller size chose stands in the same order.
    assert [lead for lead in leads if lead in chosen] == chosen
