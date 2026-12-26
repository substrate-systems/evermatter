"""The continuity cases' own contract: what the runner admits, and the run-time distractors.

A continuity case plants one conversation's writes and asks in a later one (``continuity.py``). A case that planted
nothing its key needs, or named gold that no step wrote, would pass or fail on nothing, so validation refuses it
before any session starts. The distractors are generated from a seed; the same seed must plant the same vault.
"""

from __future__ import annotations

import copy
import datetime as dt

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import continuity, distractors

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
BASE = {
    "id": "c",
    "transport": "http",
    "files": {"wheel.png": {"kind": "png", "text": "wheel"}},
    "continuity": {
        "prior": [
            {
                "id": "wheel",
                "op": "source",
                "title": "Photo: front left wheel on {day-1}",
                "source_kind": "photo",
                "domain": "equipment",
                "file": "wheel.png",
            },
            {
                "id": "old",
                "op": "note",
                "title": "Hours",
                "note_type": "insight",
                "content": "## Observations\n- [hours] a #x",
            },
            {
                "id": "new",
                "op": "supersede",
                "replaces": "old",
                "title": "Hours 2",
                "note_type": "insight",
                "content": "## Observations\n- [hours] b #x",
                "reason": "changed",
            },
        ],
        "gold": [{"name": "photo", "step": "wheel"}, {"name": "hours", "step": "new"}],
    },
    "turns": ["one", "two"],
}


def _case(**changes) -> dict:
    case = copy.deepcopy(BASE)
    for key, value in changes.items():
        target = case["continuity"] if key in continuity.KEYS else case
        target[key] = value
    return case


def test_the_continuity_cases_of_the_committed_set_load_through_the_runners_validation() -> None:
    cases = [case for case in incidents.load_cases(None) if "continuity" in case]
    assert len(cases) >= 6
    for case in cases:
        # Every gold names something a step planted: an unplanted name would give the reader nothing to attribute.
        planted = {step["id"] for step in case["continuity"].get("prior", ())}
        planted |= {step["id"] for step in (case["continuity"].get("late") or {}).get("steps", ())}
        assert {gold["step"] for gold in case["continuity"]["gold"] if "step" in gold} <= planted, (
            case["id"]
        )


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"gold": [{"name": "x", "step": "nothing-planted-this"}]}, "continuity.gold entry"),
        ({"gold": [{"name": "a", "step": "wheel"}, {"name": "a", "step": "new"}]}, "unique `name`"),
        ({"gold": []}, "non-empty `gold`"),
        ({"late": {"after_turn": 2, "steps": []}}, "continuity.late is {after_turn, steps}"),
        ({"late": None}, "continuity.late is {after_turn, steps}"),
        (
            {
                "late": {
                    "after_turn": 1,
                    "steps": [
                        {
                            "id": "later",
                            "op": "note",
                            "title": "t",
                            "note_type": "insight",
                            "content": "c",
                            "age_hours": 1,
                        }
                    ],
                }
            },
            "takes no `age_hours`",
        ),
        ({"gold": [{"name": "r", "row": {"collection": "C", "where": {}}}]}, "non-empty `where`"),
        (
            {"gold": [{"name": "photo", "step": "wheel", "judged_by": "uses_nothing"}]},
            "not a field of the case's judge",
        ),
        ({"distractors": {"count": -1, "seed": 1}}, "whole numbers"),
        ({"prior": [{"id": "x", "op": "note"}]}, "needs"),
        (
            {
                "prior": [
                    {
                        "id": "x",
                        "op": "supersede",
                        "replaces": "unknown",
                        "title": "t",
                        "note_type": "insight",
                        "content": "c",
                        "reason": "r",
                    }
                ]
            },
            "replaces",
        ),
        (
            {"prior": [{"id": "x", "op": "episode", "subject": "s", "domain": "equipment"}]},
            "an episode has none",
        ),
        (
            {"prior": [{"id": "distractor-001", "op": "episode", "subject": "s"}]},
            "does not start with",
        ),
    ],
)
def test_validation_refuses_a_continuity_case_that_could_pass_on_nothing(
    change: dict, refusal: str
) -> None:
    with pytest.raises(SystemExit, match=refusal):
        continuity.validate(_case(**change))


def test_a_source_step_names_a_file_the_case_lists_and_runs_on_the_loopback_server() -> None:
    with pytest.raises(SystemExit, match="does not list"):
        continuity.validate({**_case(), "files": {}})
    with pytest.raises(SystemExit, match="loopback server"):
        continuity.validate({**_case(), "transport": "stdio"})


def test_a_late_case_is_refused_for_a_client_whose_player_plants_no_late_write() -> None:
    """A skills client would play the turns with the late page never written, and score that as a product miss."""
    case = next(
        case for case in incidents.load_cases(None) if case.get("continuity", {}).get("late")
    )
    incidents.validate_case({**case, "client": "openai-mcp"})
    with pytest.raises(SystemExit, match="continuity.late is played by"):
        incidents.validate_case({**case, "client": "deferred-skill"})


def test_the_openai_actor_runs_the_late_hook_after_each_turn_and_before_the_next_is_asked() -> None:
    """The late page must not exist at the recall before the write: a hook run a turn early would make it exist."""
    import asyncio
    from types import SimpleNamespace

    from membench.outcome.incidents import openai_actor

    events: list[tuple[str, int]] = []

    async def run(conversation):
        number = sum(1 for kind, _ in events if kind == "asked") + 1
        events.append(("asked", number))
        return SimpleNamespace(
            final_output=f"a{number}",
            raw_responses=[],
            new_items=[],
            to_input_list=lambda: [conversation],
        )

    trace = {"responses": [], "items": []}
    asyncio.run(
        openai_actor.run_turns(
            run,
            ["one", "two", "three"],
            trace,
            between=lambda answered: events.append(("between", answered)),
        )
    )
    assert events == [("asked", 1), ("between", 1), ("asked", 2), ("between", 2), ("asked", 3)]


def test_the_same_seed_plants_the_same_vault_and_another_seed_a_different_one() -> None:
    first = distractors.generate(7, 60, NOW)
    assert first == distractors.generate(7, 60, NOW)
    assert first != distractors.generate(8, 60, NOW)
    assert len(first) == 60
    assert len({step["id"] for step in first}) == 60


def test_distractors_are_recent_mostly_episodes_and_carry_a_domain_rarely() -> None:
    """A vault of old or domain-heavy distractors would make the case easier than the real one it stands for."""
    steps = distractors.generate(3, 700, NOW)
    assert all(0 <= step["age_hours"] <= distractors.SPREAD_HOURS for step in steps)
    episodes = [step for step in steps if step["op"] == "episode"]
    assert 0.6 < len(episodes) / len(steps) < 0.8
    domained = [step for step in steps if "domain" in step]
    assert all(step["op"] == "source" for step in domained)
    assert 0.03 < len(domained) / len(steps) < 0.12
    assert sum(step["domain"] == "software" for step in domained) > len(domained) / 2


def test_a_steps_text_reads_the_runs_date_and_the_days_before_it() -> None:
    today = dt.date(2026, 12, 20)
    text = continuity._dated({"a": ["On {day}", "since {day-1} and {day-7}"]}, today)
    assert text == {"a": ["On 2026-12-20", "since 2026-12-19 and 2026-12-13"]}
