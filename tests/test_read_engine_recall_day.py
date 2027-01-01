"""The rules that the worker sends the read engine for the dated and counted parts of a recall."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from test_upkeep_activation_carrier import (
    MINUTE,
    _carry,
    _clean,  # noqa: F401
    _ready,
    clock,  # noqa: F401
    serving,  # noqa: F401
)

from evermatter import (
    capture_sweep,
    collection_claims,
    command_surface,
    episode_nudge,
    measurement_units,
    read_engine_recall_day,
)


def test_a_recall_that_would_carry_an_upkeep_item_is_left_to_python(tmp_path: Path, clock, serving) -> None:  # noqa: F811
    """Catches a waiting item that no recall ever shows, because the engine served the start of each session."""
    vault = _ready(tmp_path)
    seen = set()
    for minutes, session in ((0, "a"), (20, "a"), (29, "a"), (1, "b"), (1, "b"), (31, "a"), (0, "c")):
        clock.advance(minutes * MINUTE)
        due = read_engine_recall_day._upkeep(vault, {"session": session})["due"]
        seen.add((due, "upkeep" in _carry(vault, session=session)))
    assert seen == {(True, True), (False, False)}


def test_the_recall_that_brings_the_advice_to_save_a_recap_is_left_to_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a conversation that is never asked for a recap, because the engine served the recall that was due to ask,
    or because a look at the count moved it.
    """
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "principal:abc")
    monkeypatch.setattr(command_surface, "mcp_caller_identity", lambda: {
        "client_name": "chatgpt", "client_version": "1", "transport": "http", "session_id": None})
    episode_nudge.reset_state()
    due = [(read_engine_recall_day._episode_due(tmp_path, {})["due"],
            read_engine_recall_day._episode_due(tmp_path, {})["due"],
            episode_nudge.on_activation(tmp_path) is not None)
           for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS + 1)]
    episode_nudge.reset_state()
    assert set(due) == {(False, False, False), (True, True, True)}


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


def test_the_engine_gets_the_symbol_of_a_unit_that_the_vault_retired(tmp_path: Path) -> None:
    """Catches a recall by the engine that calls the unit of an old row unknown, where Python still shows its symbol."""
    path = measurement_units.registry_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump({"schema_version": 1, "entries": {"stone": {
        "label": "Stone", "status": "deprecated",
        "attributes": {"symbol": "st", "quantity": "mass", "factor": "635029318/100000000", "offset": "0"},
    }}}), encoding="utf-8")
    shown = measurement_units.shown(tmp_path, {"weight": "stone"})["units"]["weight"]
    ledger = read_engine_recall_day._digest(tmp_path, False)
    subject = read_engine_recall_day._subject_records(tmp_path, {"turn": "What about the loan?"})
    assert ledger["units"]["stone"] == subject["units"]["stone"] == shown == "st"
