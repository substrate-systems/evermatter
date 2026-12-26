"""The engine saves notes whose text states a relation that the vault adds, as Python does, or gives the call back.

Python's reading of the registry is the measure, in the way of `test_note_own_categories.py`: here with invented relations
of each kind, and with the case of `write_conformance/cases_own_relations.py`. A link that a call gives beside its text and
that names such a relation is Python's.

Run it as `test_note_plans.py`, with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names for the service.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import test_note_plans as plans
from test_note_own_categories import compared, served_alike
from test_note_plans import (
    ADD,
    COOP,
    CREATE,
    EDIT,
    FOG,
    TIDE,
    UNIT,
    Step,
    add,
    binary,
    change,
    corrected,
    note,
    page,
    reworded,
    shown,
)
from write_conformance import cli, served
from write_conformance.cases import Case
from write_conformance.cases_own_relations import CASES, CLASSED, OTHERS, registered

__all__ = ["binary"]  # a fixture of that module

pytestmark = pytest.mark.timeout(1500)


def own() -> list[Step]:
    return [(tool, arguments, None) for tool, arguments in registered(0)]


def related(*lines: str) -> str:
    return UNIT + " ^bell\n\n## Relations\n" + "\n".join(f"- {line}" for line in lines)


def one(label: str) -> str:
    """The rest of a note that says by one relation alone how it is connected."""
    return related(f"{label} [[{TIDE}]]")


def pier(label: str) -> str:
    """The title of the page that is about this relation."""
    return f"Pier that {label.partition('.')[2].replace('_', ' ') or label.replace('_', ' ')}"


def in_project(label: str) -> Step:
    tool, arguments, back = note(pier(label), "Seen from the pier.", one(label))
    return tool, {**arguments, "project": "harbor"}, back


#: A page that states its own relations in each way that its section for relations can.
EACH = related(f"harbor.leans_on [[{TIDE}]]", f"rests_upon [[{TIDE}|again]]", f"supports [[{FOG}]]",
               "harbor.drawn_after [[No such page]]", "harbor.leans_on [[Leaning pier]]")
KNOWN = ("harbor.leans_on", "rests_upon", "harbor.drawn_after", "harbor.lies_near", "harbor.seen_beside")
#: It takes an Entity at its other end, and no note.
OF_ENTITY = "harbor.speaks_of"

#: What the engine makes of each call, by the tool: an equal plan, or the reason that it gives.
CALLS: dict[str, dict[str, list[Step]]] = {
    ADD: {
        "known": [
            *own(), note("Leaning pier", "Seen from the pier.", EACH),
            add("Leaning pier", "It leans still"),
            add("Leaning pier", "The tide bears it out", relation=("supports", TIDE)),
            # The page at the other end of such a relation.
            add(FOG, "Seen from the leaning pier"),
            add(FOG, "Beside [[Leaning pier]]"),
            note("Near pier", "Seen from the pier.", one("harbor.lies_near")),
            add("Near pier", "Nothing else connects it"),
        ],
        # Python stores the relation of the first call, and then judges each later save of its page. It refuses a note
        # with one of the other relations here.
        "given_back": [
            note("Linked pier", "Seen from the pier."),
            add("Linked pier", "It leans", "args_unported", relation=("harbor.leans_on", TIDE)),
            add("Linked pier", "It leans still", "page_unported"),
            *(step for word in ("harbor.of_harbor", "harbor.of_insight") for step in (
                in_project(word), add(pier(word), "One mark", "page_unported"))),
        ],
    },
    CREATE: {
        "known": [
            *own(), page("Leaning pier", units=EACH), page("Told pier", units=EACH, detail="full"),
            *(page(pier(word), units=one(word), detail="full") for word in KNOWN),
            *(page(f"{pier(word)} the coop", units=related(f"{word} [[{COOP}]]")) for word in (*KNOWN, OF_ENTITY)),
            page("In its prose", f"Seen.\n\n- rests upon: [[{TIDE}]], and [[Leaning pier]]\n- harbor.leans_on [[{FOG}]]"),
            page("In a unit", units=f"\n\n## Decision\n- category: decision\n- relations: rests_upon: [[{TIDE}]], "
                                    "harbor.leans_on: [[Leaning pier#bell|the bell]]\n\nKeep the quay lit"),
            page("Without a reason", units=one("rests_upon"), why=None),
        ],
        "given_back": [
            *(page(pier(word), units=one(word), back="page_unported") for word in OTHERS),
            page(pier(OF_ENTITY), units=one(OF_ENTITY), back="args_unported"),
        ],
    },
    EDIT: {
        "known": [
            *own(), note("Leaning pier", "Seen from the pier.", EACH),
            reworded("Leaning pier", "Seen", "Heard"),
            reworded("Leaning pier", "- supports", "- harbor.drawn_after"),
            reworded("Leaning pier", "- rests_upon", "- refines"),
            change("Leaning pier", "set_tags", tags=["quay"]),
            reworded("Leaning pier", f"[[{FOG}]]", "[[Dockside memo]]", detail="full"),
            ("read_page", {"page": "Leaning pier", "part": "units"}, None),
            corrected("Leaning pier", shown(8, "named_unit_ref_0"), "Two bells"),
            note("Plain pier", "Seen from the pier.", one("supports")),
            reworded("Plain pier", "- supports", "- harbor.lies_near", detail="full"),
            reworded("Plain pier", "- harbor.lies_near", "- supports", detail="full"),
        ],
        "given_back": [step for word in OTHERS for step in (
            note(pier(word), "Seen from the pier.", one("supports")),
            reworded(pier(word), "- supports", f"- {word}", "page_unported"))],
    },
}


@pytest.mark.parametrize("tool", CALLS)
@pytest.mark.parametrize("layout", plans.LAYOUTS)
def test_the_calls_are_planned_as_python_plans_them_or_given_back(
    binary: str, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, layout: str, tool: str,
) -> None:
    """Catches a relation of the vault that the answer calls unknown or takes for a shipped one, a note that the engine
    calls connected where Python does not, and a call that comes back under another name."""
    compared(monkeypatch, lambda: plans.recorded(binary, tmp_path_factory, layout, tool), CALLS, layout, tool)


@pytest.mark.parametrize("layout", plans.LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_the_case_as_python_does(
    layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong row of a relation of the vault, which no plan shows, and a save that the engine leaves to Python
    although it knows each relation of the page."""
    served_alike(CASES, layout, tmp_path, capsys)


@pytest.mark.parametrize("case", CLASSED, ids=lambda case: case.id.partition("/")[2])
@pytest.mark.parametrize("layout", plans.LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_a_class_that_a_relation_brings_comes_and_goes_as_in_python(layout: str, case: Case, tmp_path: Path) -> None:
    """Catches a page that takes no class by a relation of the vault, or keeps or loses it another way than in Python once
    its line says another relation or names another page. It names each step that differs, what of it, and both values."""
    found = cli.run_fixture(case.fixture, layout, [case.id], cli.SERVED, tmp_path)
    steps = [f"{step.name} {step.tool}, made by {'Python: ' + step.python_made if step.python_made else 'the engine'}"
             for step in found.steps]
    told = [f"{name}: {diff.cls}: {diff.example}" for name, step in zip(steps, found.steps, strict=True) for diff in step.diffs]
    assert (found.broken, told) == ([], []), "\n".join([*found.broken, *told, "ALL STEPS", *steps])
    print("\n".join(steps))
