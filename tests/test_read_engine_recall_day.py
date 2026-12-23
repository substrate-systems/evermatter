"""The rules that the worker sends the read engine for the dated and counted parts of a recall."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_upkeep_activation_carrier import (
    MINUTE,
    _carry,
    _clean,  # noqa: F401
    _ready,
    clock,  # noqa: F401
    serving,  # noqa: F401
)

from evermatter import collection_claims, read_engine_recall_day


def test_a_recall_that_would_carry_an_upkeep_item_is_left_to_python(tmp_path: Path, clock, serving) -> None:  # noqa: F811
    """Catches a waiting item that no recall ever shows, because the engine served the start of each session."""
    vault = _ready(tmp_path)
    seen = set()
    for minutes, session in ((0, "a"), (20, "a"), (29, "a"), (1, "b"), (1, "b"), (31, "a"), (0, "c")):
        clock.advance(minutes * MINUTE)
        due = read_engine_recall_day._upkeep(vault, {"session": session})["due"]
        seen.add((due, "upkeep" in _carry(vault, session=session)))
    assert seen == {(True, True), (False, False)}


@pytest.mark.parametrize("one, many", [
    ("loan", "loans"), ("cache", "caches"), ("box", "boxes"), ("berry", "berries"), ("pass", "passes"),
    ("bus", "buses"), ("coach", "coaches"), ("lens", "lenses"), ("series", "series"),
])
def test_the_engine_gets_each_spelling_by_which_a_claim_matches_the_turn(tmp_path: Path, one: str, many: str) -> None:
    """Catches a ledger whose sums no turn gets, because its claim is the plural of the turn's word or the reverse."""
    for asked, claimed in ((one, many), (many, one)):
        words = read_engine_recall_day._subject_records(tmp_path, {"turn": f"What about the {asked}?"})["words"]
        terms = collection_claims.normalize_terms([asked])
        assert (claimed in words) == bool(collection_claims.normalize_terms([claimed]) & terms)
        assert asked in words
