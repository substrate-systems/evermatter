"""The engine saves notes under the categories that a vault adds, as Python does, or gives the call back.

Python's reading of the registry is the measure. The calls below run in a vault with invented categories of each kind, and
the engine plans and answers each one as Python does, or gives it back by its name, in the way of `test_note_plans.py`.
The service then stores and answers the case of `write_conformance/cases_own_categories.py` as Python does, in every table.

Run it as `test_note_plans.py`, with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names for the service.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import test_note_plans as plans
from test_note_plans import (
    ADD,
    CREATE,
    EDIT,
    Step,
    add,
    assessed,
    binary,
    change,
    claimed,
    corrected,
    note,
    page,
    reworded,
    shown,
)
from write_conformance import cli, served
from write_conformance.cases import Case
from write_conformance.cases_own_categories import CASES, OTHERS, registered

__all__ = ["binary"]  # a fixture of that module

pytestmark = pytest.mark.timeout(1500)
UNITS = "\n\n## Observations\n"
#: A page whose lines all stand under categories that the engine knows, and a heading with the word of one of them.
GAUGE = (f"{UNITS}- [low_water] Two feet #harbor ^gauge\n- [ebb_mark] Three marks ^marks\n- [slack_water] An hour ^hour"
         "\n\n## Proof\n\nThe chart is wet.")
#: Each spelling of a category that only Python judges.
LEFT = [*OTHERS, "flood"]


def own() -> list[Step]:
    return [(tool, arguments, None) for tool, arguments in registered(0)]


#: What the engine makes of each call, by the tool: an equal plan, or the reason that it gives.
CALLS: dict[str, dict[str, list[Step]]] = {
    ADD: {
        "known": [
            *own(), note("Gauge pier", "Seen from the pier."),
            add("Gauge pier", "It stood at two feet", category="low_water"),
            add("Gauge pier", "Slack for an hour", category=["Slack Water", "finding"], tags=["harbor"]),
            add("Gauge pier", "The ebb left marks", category=["finding", "ebb mark", "barnacle"], as_of="2026-02-01"),
            add("Gauge pier", "The chart is wet", category="proof", kind="hypothesis", verdict="Confirmed"),
            add("Gauge pier", "A line of a shipped category"),
        ],
        # Python takes the first call. The page then holds the unit, so each later save of it is Python's too.
        "given_back": [step for word in LEFT for step in (
            note(f"Pier of {word}", "Seen from the pier."),
            add(f"Pier of {word}", "One mark", "page_unported", category=word),
            add(f"Pier of {word}", "Another mark", "page_unported"))],
    },
    CREATE: {
        "known": [
            *own(), page("Gauge pier", units=GAUGE),
            page("Slack pier", units=f"{UNITS}- [Slack Water, finding, barnacle] An hour"),
        ],
        "given_back": [page(f"Pier of {word}", units=f"{UNITS}- [{word}] One mark", back="page_unported") for word in LEFT],
    },
    EDIT: {
        "known": [
            *own(), note("Gauge pier", "Seen from the pier.", GAUGE),
            reworded("Gauge pier", "Seen", "Heard"),
            reworded("Gauge pier", "[ebb_mark] Three", "[slack water] Two"),
            change("Gauge pier", "set_tags", tags=["quay"]),
            # A correction takes the reference that a read gives, and no name alone.
            ("read_page", {"page": "Gauge pier", "part": "units"}, None),
            corrected("Gauge pier", shown(6, "named_unit_ref_0"), "Three feet"),
            corrected("Gauge pier", shown(6, "named_unit_ref_1"), "Four marks", category="ebb_mark"),
            claimed("Gauge pier", "hour", "Two hours", category="low_water"),
            assessed("Gauge pier", span="Four marks", check_by="2026-02-03", kind="hypothesis"),
        ],
        "given_back": [step for word in LEFT for step in (
            note(f"Pier of {word}", "Seen from the pier."),
            reworded(f"Pier of {word}", "[finding]", f"[{word}]", "page_unported"))],
    },
}


def compared(
    monkeypatch: pytest.MonkeyPatch, made: Callable[[], dict[tuple[str, int], dict[str, Any]]],
    calls: dict[str, dict[str, list[Step]]], layout: str, tool: str,
) -> None:
    """Compare each of these calls of a tool with Python's: its plan and its stored answer, or the reason that it gives.

    One test for all of a tool's calls, since one recording serves them."""
    steps = {name: {case: {at: back for at, (used, _, back) in enumerate(given) if used == name} for case, given in cases.items()}
             for name, cases in calls.items()}
    monkeypatch.setattr(plans, "CALLS", calls)
    monkeypatch.setattr(plans, "STEPS", steps)
    held = made()

    def captures(_layout: str, _tool: str) -> dict[tuple[str, int], dict[str, Any]]:
        return held

    plans.test_every_call_of_the_cases_is_compared(captures, layout, tool)
    faults = []
    for (case, step), call in held.items():
        proofs = [plans.test_a_call_is_planned_as_python_plans_it_or_given_back]
        if steps[tool][case][step] is None:
            if "plan" not in call:
                faults.append(f"Python itself saves nothing in {case} {step}: {call['error']} {call['reply']}")
                continue
            proofs.append(plans.test_the_stored_result_is_pythons_apart_from_its_advice)
        for proof in proofs:
            try:
                proof(captures, layout, tool, case, step)
            except (AssertionError, KeyError) as fault:
                faults.append(f"{case} {step} {call['args']}: {fault!r}")
                break
    assert not faults, "\n\n".join(faults)


def served_alike(cases: tuple[Case, ...], layout: str, out: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Store and answer these cases as Python does, and leave none of their saves of a note to Python."""
    asked = [part for case in cases for part in ("--case", case.id)]
    cli.main(["--candidate", "served", *asked, "--layout", layout, "--out", str(out)])
    board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, []), "\n".join(capsys.readouterr())
    made, tools = board["layouts"][layout]["commits"], (ADD, CREATE, EDIT)
    saves = [step for case in cases for step in case.steps if step.tool in tools]
    assert made.pop("core") >= len(saves), made  # the save of the vault's own words may be the engine's too
    assert not [reason for reason in made if any(tool in reason for tool in tools)]


@pytest.mark.parametrize("tool", CALLS)
@pytest.mark.parametrize("layout", plans.LAYOUTS)
def test_the_calls_are_planned_as_python_plans_them_or_given_back(
    binary: str, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, layout: str, tool: str,
) -> None:
    """Catches a category of the vault that the answer calls unknown, a unit that Python files elsewhere or warns of, and
    a call that comes back under another name."""
    compared(monkeypatch, lambda: plans.recorded(binary, tmp_path_factory, layout, tool), CALLS, layout, tool)


@pytest.mark.parametrize("layout", plans.LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_the_case_as_python_does(
    layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong row of a unit under a category of the vault, which no plan shows, and a save that the engine
    leaves to Python although it knows each category of the page."""
    served_alike(CASES, layout, tmp_path, capsys)
