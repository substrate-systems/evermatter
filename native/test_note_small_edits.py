"""The engine makes three small edits of a stored note as Python does: a relation for a line, a unit removed, and a row
filled in.

The first part serves the write oracle's cases (`write_conformance.cases_small_edits`) in both layouts and compares every
row, file and reply. The second compares the engine's plan with Python's for more calls, as `test_note_plans.py` does,
and names the reason of every call that the engine gives back.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_small_edits.py``.
"""

from __future__ import annotations

import copy
import fcntl
import functools
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import test_note_plans as plans
from test_note_plans import EDIT, LAYOUTS, TIDE, UNIT, Step, add, change, looked_at, note, shown
from write_conformance import cli, served  # noqa: E402 - the import above finds the folder
from write_conformance.cases import SAVED  # noqa: E402
from write_conformance.cases_small_edits import CASES as SERVED  # noqa: E402

from evermatter import save_audit  # noqa: E402

ROSTER, CAFE = "Lighthouse keeper roster", "Naïve café — 港口 notes"


def linked(page: str, unit: Any, target: str, back: str | None = None, *, relation: str = "supports", **more: Any) -> Step:
    """A relation for a claim that stands already."""
    return change(page, "link_observation", back, unit=unit, links=[{"relation": relation, "page": target}], **more)


def claim(page: str, text: str, anchor: str, **more: Any) -> Step:
    """A claim with a heading and a name of its own."""
    return add(page, text, kind="hypothesis", anchor=anchor, **more)


def removed(page: str, unit: Any, back: str | None = None, **more: Any) -> Step:
    """One unit taken away."""
    return change(page, "remove_observation", back, observation=unit, **more)


def filled(page: str, row: str, take: str, back: str | None = None, **more: Any) -> Step:
    """An open row of a list that gets its value."""
    return change(page, "fill_row", back, row=row, take=take, **more)


def listed(page: str) -> Step:
    """A look at the units, which names each one for a later step."""
    return "read_page", {"page": page, "part": "units"}, None


#: Three lines, of which one has no name, and one with a tag and a context beyond ASCII.
LINES = """

## Observations
- [finding] One bell #harbor ^one
- [finding] Hemp rots — 港口 #quay (am späten Abend) ^two
- [decision] No name for the ferry #quay"""

#: Rows to fill in, of which one has a value, one stands in code and two begin alike.
ROWS = """

- Slow tide — 港口 (1999) [take: ]
- Slow boat [take:]
- *Old* lamp [take: dim]
  * Deep   Quay – café [take: ] and [take: ]
- Same words [take: ]
- Same words [take: ]

```
- In a fence [take: ]
```

No row [take: ]"""

#: Calls that the oracle's cases do not make. A step with a reason is one that the engine gives back.
CALLS: dict[str, list[Step]] = {
    "linked": [
        note("Moored pier", f"Seen from [[{TIDE}]].", LINES),
        linked("Moored pier", "two", TIDE, kind="hypothesis"),
        linked("Moored pier", "one", ROSTER, relation="refines", kind="hypothesis", unlinked_reason=None),
        listed("Moored pier"),
        linked("Moored pier", shown(3, "unnamed_id"), CAFE, kind="decision"),
        add("Moored pier", "A line after the relations"),
        change("Moored pier", "link_observation", span="after the relations", kind="hypothesis", links=[
            {"relation": "supports", "page": TIDE}, {"relation": "contradicts", "page": ROSTER}]),
        # A claim with a heading keeps the page as it is.
        linked("Moored pier", "one", CAFE, kind="hypothesis"),
        linked("Moored pier", "one", CAFE, "args_unported"),  # it has the relation already
        linked("Moored pier", "one", TIDE, relation="contradicts"),
        linked("Moored pier", "one", ROSTER, "args_unported", kind="decision"),
    ],
    "linked_back": [
        ("read_page", {"page": TIDE}, None),
        note("Lone pier", "Seen from the pier.", LINES),
        note("Hooked pier", "Seen from the pier.", UNIT + " ^one\n- [finding] Two bells ^two\n- [finding] 3. Three bells ^three"
             "\n- [finding] Four bells ^four"),
        note("Barred pier", "Seen from the pier.", UNIT + " ^one\n\nA rule stands below.\n\n---\n\nThe end."),
        linked("Lone pier", "none", TIDE, "name_unresolved", kind="hypothesis"),
        linked("Lone pier", "one", "No such page", "name_unresolved", kind="hypothesis"),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", relation="no_such_relation"),
        linked("Lone pier", "one", TIDE, "args_unported", kind="no_such_kind"),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", preview=True),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", expected_revision=1),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", span="One bell"),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", verdict="held"),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis", review="seen"),
        linked("Lone pier", "one", "Lone pier", "args_unported", kind="hypothesis"),
        change("Lone pier", "link_observation", "args_unported", unit="two", kind="hypothesis", links=[]),
        linked("Barred pier", "one", TIDE, kind="hypothesis"),
        change("Hooked pier", "link_observation", "args_unported", unit="one", kind="hypothesis", links=[
            {"relation": "supports", "page": TIDE}, {"relation": "supports", "page": TIDE}]),
        change("Hooked pier", "link_observation", "args_unported", unit="two", kind="hypothesis", links=[
            {"relation": "supports", "page": TIDE}, {"relation": "supports", "page": shown(0, "ref")}]),
        linked("Hooked pier", "four", shown(0), "name_unresolved", kind="hypothesis"),
        linked("Hooked pier", "three", TIDE, "page_unported", kind="hypothesis"),  # its words would open a list
        linked("Hooked pier", "four", shown(0, "ref"), kind="hypothesis"),
        linked("Hooked pier", "one", TIDE, "args_unported", kind="hypothesis", relation="supersedes"),
        change("Lone pier", "set_fields", "args_unported", fields={"status": "archived"}),
        linked("Lone pier", "one", TIDE, "args_unported", kind="hypothesis"),  # such a page takes no reason and no relation
        # Without a kind the line stays a line, with its relation in the store.
        note("Lashed pier", "Seen from the pier.", LINES),
        linked("Lashed pier", "one", TIDE),
        linked("Lashed pier", "one", TIDE, "args_unported"),  # it has the relation already
        linked("Lashed pier", "one", CAFE),
        linked("Lashed pier", "one", ROSTER, kind="hypothesis"),  # it gets a heading and keeps both
    ],
    "removed": [
        note("Bared pier", f"Seen from [[{TIDE}]].", LINES),
        claim("Bared pier", "Tar keeps the rope — 港口", "kept", relation=("supports", TIDE)),
        claim("Bared pier", "Rope needs a dry loft", "loft", relation=("refines", ROSTER)),
        listed("Bared pier"),
        removed("Bared pier", shown(3, "unnamed_id")),
        listed("Bared pier"),
        removed("Bared pier", shown(5, "named_unit_ref_1")),
        removed("Bared pier", shown(5, "named_id_2")),  # its relation goes with it
        removed("Bared pier", shown(5, "named_id_2"), "name_unresolved"),
        removed("Bared pier", shown(5, "named_id_0")),  # the section keeps its heading
        removed("Bared pier", shown(5, "named_id_3"), "page_unported"),  # no note is without a unit
        add("Bared pier", "A line in the empty section"),
        removed("Bared pier", shown(5, "named_id_3")),
    ],
    # The note stood alone before it had the relation, and the reason for that does not come back with the claim gone.
    "removed_last_relation": [
        note("Bound pier", "Seen from the pier.", LINES),
        claim("Bound pier", "Tar keeps the rope", "kept", relation=("supports", TIDE)),
        listed("Bound pier"),
        removed("Bound pier", shown(2, "named_id_2"), "page_unported", unlinked_reason=None),
        claim("Bound pier", "Pitch keeps the rope", "pitch", relation=("supports", TIDE)),
        listed("Bound pier"),
        removed("Bound pier", shown(5, "named_id_2")),
        removed("Bound pier", shown(5, "named_id_1"), unlinked_reason=None),
    ],
    # Lines of the same words, with a name and without one.
    "removed_equal": [
        note("Paired pier", "Seen from the pier.", UNIT + " ^one" + UNIT[17:] * 3 + "\n- [decision] The last one ^last"),
        listed("Paired pier"),
        removed("Paired pier", shown(1, "unnamed_id"), "page_unported"),  # the others without a name get other numbers
        removed("Paired pier", shown(1, "named_id_0")),  # no number counts the line with a name
    ],
    "removed_back": [
        note("Cited pier", "Seen from the pier.", LINES),
        note("Citing pier", "As the [[Cited pier#^one]] says."),
        note("Plain pier", "Seen from the pier.", LINES + "\n\n#### Hypothesis: A deep claim ^deep\n\nIt stands deep."),
        note("Seeing pier", "As the [[Plain pier]] says."),
        listed("Cited pier"),
        listed("Plain pier"),
        removed("Cited pier", shown(4, "named_id_0"), "page_unported"),
        removed("Cited pier", shown(4, "named_id_1"), "page_unported"),  # Python looks for its links alone
        removed("Plain pier", shown(5, "named_id_0"), "args_unported", expected_revision=1),
        removed("Plain pier", shown(5, "named_id_0"), "args_unported", preview=True),
        removed("Plain pier", shown(5, "named_id_0"), "args_unported", text="Another text"),
        removed("Plain pier", shown(5, "named_id_0"), "args_unported", review="seen"),
        removed("Plain pier", shown(4, "named_id_0"), "name_unresolved"),
        removed("Plain pier", "one", "name_unresolved"),
        removed("No such pier", shown(5, "named_id_0"), "name_unresolved"),
        removed("Plain pier", shown(5, "named_id_0")),  # a link to the page alone names no unit
    ],
    # An edit names the lines that it may drop: some that nobody cites, one that stays, and one that no page has.
    "retired": [
        note("Shed pier", "Seen from the pier.", LINES),
        note("Shedding pier", "As the [[Shed pier]] says."),
        listed("Shed pier"),
        looked_at("Shed pier"),
        change(shown(3), "replace_body", body=f"Seen again.{LINES}\n- [finding] Three bells",
               retire_units=[shown(2, "named_unit_ref_0"), "*"]),
        looked_at("Shed pier"),
        change(shown(5), "replace_body", body="Seen again.\n\n## Observations\n- [finding] Four bells",
               retire_units=[shown(2, "named_unit_ref_0"), shown(2, "named_unit_ref_1")]),
        change("Shed pier", "replace_section", heading="Observations", new_text="- [finding] A gong", retire_units=[]),
        change("Shed pier", "replace_text", edits=[{"old_text": "Four", "new_text": "Five"}], retire_units=["*"]),
    ],
    # Python says whose links then lead nowhere, also the page's own, and what becomes of a relation.
    "retired_back": [
        note("Torn pier", "Seen from the pier.", LINES),
        note("Tearing pier", "As the [[Torn pier#^one]] says."),
        claim("Torn pier", "Tar keeps the rope", "kept", relation=("supports", TIDE)),
        listed("Torn pier"),
        change("Torn pier", "replace_text", "args_unported", old_text="Seen", new_text="Heard", retire_units=[""]),
        change("Torn pier", "set_tags", "args_unported", tags=["quay"], retire_units=["*"]),
        change("Torn pier", "replace_text", "page_unported", old_text="Hemp rots — 港口 #quay (am späten Abend) ^two",
               new_text="It was [[Torn pier#^two]]", retire_units=[shown(3, "named_unit_ref_1")]),
        looked_at("Torn pier"),
        change(shown(7), "replace_body", "page_unported", body="Seen.\n\n## Observations\n- [finding] One bell #harbor ^one",
               retire_units=[shown(3, "named_unit_ref_2")]),
        change("Torn pier", "replace_text", "page_unported", old_text="One bell #harbor ^one", new_text="Two bells #harbor",
               retire_units=[shown(3, "named_unit_ref_0")]),
    ],
    "filled": [
        note("Rated pier", f"Seen from [[{TIDE}]]." + ROWS),
        note("Rating pier", "As the [[Rated pier]] and the [[Rated pier#^one]] say."),
        filled("Rated pier", "slow  TIDE - 港口", "  Calm — 静か "),
        filled("Rated pier", "Slow", "Loud"),  # the other row has a value now
        filled("Rated pier", "deep quay - CAFÉ", f"As in [[{ROSTER.lower()}]] and [[No such page]]"),
        filled("Rated pier", "old* lamp", "bright", overwrite=True, unlinked_reason=None),
        filled("Rated pier", "slow boat", "Quiet", overwrite=True),
        looked_at("Rated pier"),
        filled("Rated pier", "slow boat", "Quiet", "args_unported"),
        filled("Rated pier", "slow boat", "Quiet", "args_unported", overwrite=True),  # it reads so already
    ],
    "filled_back": [
        note("Rowed pier", "Seen from the pier." + ROWS),
        filled("Rowed pier", "slow", "Calm", "args_unported"),
        filled("Rowed pier", "same words", "Calm", "args_unported"),
        filled("Rowed pier", "in a fence", "Calm", "args_unported"),
        filled("Rowed pier", "no row", "Calm", "args_unported"),
        filled("Rowed pier", "old* lamp", "Calm", "args_unported"),
        filled("Rowed pier", " ", "Calm", "args_unported"),
        filled("Rowed pier", "slow boat", " ", "args_unported"),
        filled("Rowed pier", "slow tide", "Two\nlines", "args_unported"),
        filled("Rowed pier", "slow boat", "Calm", "args_unported", preview=True),
        filled("Rowed pier", "slow boat", "Calm", "args_unported", old_text="Slow"),
        filled("Rowed pier", "slow boat", "Calm", "args_unported", review="seen"),
        filled("No such pier", "slow boat", "Calm", "name_unresolved"),
        looked_at("Rowed pier"),
        filled("Rowed pier", "slow boat", "Calm"),
        filled(shown(13), "deep quay", "Calm", "name_unresolved"),  # the page moved on
        change("Rowed pier", "set_fields", "args_unported", fields={"status": "archived"}),
        filled("Rowed pier", "deep quay", "Calm", "args_unported"),
    ],
}
STEPS = {case: {at: back for at, (used, _, back) in enumerate(steps) if used == EDIT}
         for case, steps in CALLS.items()}
EVERY = [(layout, case, step) for layout in LAYOUTS for case, steps in STEPS.items() for step in steps]
PLANNED = [(layout, case, step) for layout, case, step in EVERY if STEPS[case][step] is None]

pytestmark = pytest.mark.timeout(900)
binary = plans.binary


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_engine_stores_and_answers_what_python_does(layout, tmp_path, capsys):
    """Catches a wrong row, file or field of the answer, and a case that the engine leaves to Python unseen."""
    chosen = [part for case in SERVED for part in ("--case", case.id)]
    done = cli.main(["--candidate", "served", *chosen, "--layout", layout, "--out", str(tmp_path)])
    assert done == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    assert {audit["state"] in save_audit.SOUND for audit in board["audits"].values()} == {True}
    made = board["layouts"][layout]["commits"]
    # Python makes each edit that drops a line of a page while a page links to a line of it, and the page after another
    # writer's. So it does a new method, and each edit that gives a method's page new tags, another title or a relation, or
    # that finds a relation there.
    assert made.pop("core") == sum(step.expect == SAVED for case in SERVED for step in case.steps) - 20 > 0
    assert made == {f"Python: {EDIT} args_unported": 5, f"Python: {EDIT} name_unresolved": 2,
                    f"Python: {EDIT} page_unported": 17, "Python: create_note vault_layout": 1,
                    "Python: create_note args_unported": 2}


@pytest.fixture(scope="module", autouse=True)
def _calls() -> Iterator[None]:
    """The harness reads these steps in the place of its own."""
    with mock.patch.multiple(plans, STEPS={EDIT: STEPS}):
        yield


class Calls(dict):
    """The calls by case and step. A test that changes one changes a copy of its own."""

    def __getitem__(self, at: tuple[str, int]) -> dict[str, Any]:
        return copy.deepcopy(super().__getitem__(at))


@pytest.fixture(scope="module")
def captures(binary, tmp_path_factory) -> Callable[[str, str], Any]:
    """The calls of one layout, recorded when a test first asks for them, once for all workers of the run."""
    shared = tmp_path_factory.getbasetemp()
    shared = shared.parent if "PYTEST_XDIST_WORKER" in os.environ else shared

    @functools.cache
    def recorded(layout: str) -> dict[tuple[str, int], dict[str, Any]]:
        place = shared / f"small-edits-{layout}"
        place.mkdir(exist_ok=True)
        with (place / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (place / "done").exists():
                build(place, layout)
                record(place, layout)
                decide(binary, place)
                (place / "done").touch()
        return Calls(calls(place))

    return lambda layout, _tool: recorded(layout)


def environment(**more: str) -> dict[str, str]:
    return {**os.environ, "PYTHONHASHSEED": "0", "NOTE_CAPTURED_TOOL": EDIT, **more}


def build(place: Path, layout: str) -> None:
    child = [sys.executable, "-m", "write_conformance", "child", "--work", str(place / "twin"), "--build", "open"]
    (place / "twin").mkdir()
    subprocess.run([*child, "--layout", layout], check=True, env=environment())  # noqa: S603


def record(place: Path, layout: str) -> None:
    """What Python makes of the calls of every case, with the store as each call finds it."""
    held, given = place / "captures", place / "calls.jsonl"
    held.mkdir()
    given.write_text("".join(json.dumps({"id": f"{EDIT}/{name}", "steps": [
        {"tool": used, "arguments": plans.placed(layout, arguments)} for used, arguments, _ in steps
    ]}) + "\n" for name, steps in CALLS.items()), encoding="utf-8")
    script = [sys.executable, str(plans.HERE / "note_captures.py"), "--work", str(place / "twin")]
    served = [*script, "--out", str(place / "twin.pickle"), "--saves", str(given)]
    subprocess.run(served, check=True, env=environment(NOTE_CAPTURES=str(held)))  # noqa: S603


def decide(binary: str, place: Path) -> None:
    """What the engine makes of the same calls."""
    asked = [binary, "--exact", plans.DRIVER, "--ignored", "--nocapture"]
    held = str(place / "captures")
    subprocess.run(asked, check=True, env=environment(EVERMATTER_NOTE_CAPTURES=held))  # noqa: S603


def calls(place: Path) -> dict[tuple[str, int], dict[str, Any]]:
    found = {}
    for path in sorted((place / "captures").glob("*.json")):
        call = json.loads(path.read_text(encoding="utf-8"))
        call["made"] = json.loads(path.with_suffix(".made").read_text(encoding="utf-8"))
        case, step = call["at"]
        found[case.removeprefix(f"{EDIT}/"), step] = call
    return found


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_call_is_compared(captures, layout):
    """Catches a call that the recording no longer serves."""
    plans.test_every_call_of_the_cases_is_compared(captures, layout, EDIT)


@pytest.mark.parametrize(("layout", "case", "step"), EVERY)
def test_a_call_is_planned_as_python_plans_it_or_given_back(captures, layout, case, step):
    """Catches a wrong byte, row or id, and a call that the engine would save although Python refuses it."""
    plans.test_a_call_is_planned_as_python_plans_it_or_given_back(captures, layout, EDIT, case, step)


@pytest.mark.parametrize(("layout", "case", "step"), PLANNED)
def test_the_stored_result_is_pythons_apart_from_its_advice(captures, layout, case, step):
    """Catches a field of the answer that the engine words otherwise."""
    plans.test_the_stored_result_is_pythons_apart_from_its_advice(captures, layout, EDIT, case, step)
