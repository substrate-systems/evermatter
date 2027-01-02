"""The engine puts a stored note back as it stood before one of its changes, as Python does.

The first part serves the write oracle's cases (`write_conformance.cases_revert`) in both layouts and compares every
row, file and reply. The second compares the engine's plan with Python's for more calls, as `test_note_plans.py` does, and
names the reason of every call that the engine gives back.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_revert.py``.
"""

from __future__ import annotations

import fcntl
import functools
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import test_note_plans as plans
import test_note_small_edits as small
from test_note_plans import (
    EDIT,
    LAYOUTS,
    TIDE,
    Step,
    add,
    change,
    claimed,
    looked_at,
    note,
    reworded,
    shown,
)
from test_note_small_edits import listed
from write_conformance import (  # noqa: E402 - the import above finds the folder
    candidate,
    cli,
    served,
)
from write_conformance.cases import SAVED  # noqa: E402
from write_conformance.cases_revert import CASES as SERVED  # noqa: E402

from evermatter import save_audit  # noqa: E402

LINES = """

## Observations
- [finding] One bell #harbor ^one
- [finding] Hemp rots — 港口 #quay (am späten Abend) ^two
- [decision] No name for the ferry #quay"""
#: A name of an entry that no history has.
UNKNOWN = "20260310T090021250000Z-0a1b2c3d"


def pier(title: str, text: str = "Seen from the pier.", **more: Any) -> Step:
    tool, arguments, _ = note(title, text, LINES)
    return tool, {**arguments, **more}, None


def revisions(page: str) -> Step:
    """A look at the history, which names each earlier text for a later step."""
    return "read_page", {"page": page, "part": "history"}, None


def back_to(page: Any, step: int, number: int = 0, back: str | None = None, **more: Any) -> Step:
    """Back to before a change, which is `number` changes before the last one that this step read."""
    return change(page, "revert", back, **{"revision": shown(step, f"revision_{number}"), **more})


#: Calls that the oracle's cases do not make. A step with a reason is one that the engine gives back.
CALLS: dict[str, list[Step]] = {
    "reverted": [
        pier("Mended pier"),
        reworded("Mended pier", "Seen", "Heard"),
        add("Mended pier", "A line that goes again", tags=["harbor"], context="Stone pier"),
        change("Mended pier", "set_tags", tags=["quay", "old-bell"]),
        revisions("Mended pier"),
        back_to("Mended pier", 4),
        back_to("Mended pier", 4, 1),
        back_to("Mended pier", 4, 2, unlinked_reason=None),
        revisions("Mended pier"),
        back_to("Mended pier", 8),
        looked_at("Mended pier"),
        back_to(shown(10), 8, 1),
    ],
    "reverted_fields": [
        pier("Priced pier"),
        change("Priced pier", "set_fields", fields={"lamp_oil": "whale — 鯨"}),
        change("Priced pier", "set_fields", fields={"lamp_oil": "seal"}),
        revisions("Priced pier"),
        back_to("Priced pier", 3),
        back_to("Priced pier", 3, 1),
    ],
    "reverted_unicode": [
        pier("Köge Kai — 港口", "Der Kai ist naß.\u00a0\n\n\n"),
        reworded("Köge Kai — 港口", "naß", "trocken\u2003"),
        revisions("Köge Kai — 港口"),
        back_to("Köge Kai — 港口", 2),
    ],
    # The text may lose a link or a relation by it, but it may not have one: Python does not show such a revision.
    "reverted_links": [
        pier("Linked quay"),
        reworded("Linked quay", "pier", f"pier near [[{TIDE}]]"),
        revisions("Linked quay"),
        back_to("Linked quay", 2, 0, "args_unported", unlinked_reason=None),  # it takes the last link, for no reason given
        reworded("Linked quay", "pier", f"pier near [[{TIDE}]]"),
        revisions("Linked quay"),
        back_to("Linked quay", 5),
        revisions("Linked quay"),
        back_to("Linked quay", 7, 0, "args_unported"),
        pier("Slashed quay", "Seen from the pier and/or the quay."),
        reworded("Slashed quay", "Seen", "Heard"),
        revisions("Slashed quay"),
        back_to("Slashed quay", 11, 0, "args_unported"),
    ],
    # The preview shows what the call that follows it saves.
    "reverted_review": [
        pier("Shown pier"),
        reworded("Shown pier", "Seen", "Heard"),
        revisions("Shown pier"),
        back_to("Shown pier", 2, 0, "args_unported", preview=True),
        back_to("Shown pier", 2, review=shown(3, "review_token")),
    ],
    # A unit that was removed comes back under the name that it had.
    "reverted_units": [
        pier("Named pier"),
        listed("Named pier"),
        change("Named pier", "remove_observation", observation=shown(1, "named_id_0")),
        revisions("Named pier"),
        back_to("Named pier", 3),
    ],
    "reverted_back": [
        pier("Barred quay"),
        reworded("Barred quay", "Seen", "Heard"),
        revisions("Barred quay"),
        back_to("Barred quay", 2, 0, "args_unported", revision=UNKNOWN),
        back_to("Barred quay", 2, 0, "args_unported", revision="no revision"),
        back_to("Barred quay", 2, 0, "args_unported", revision=f"../{UNKNOWN}"),
        back_to("Barred quay", 2, 0, "args_unported", expected_revision=1),
        back_to("Barred quay", 2, 0, "args_unported", text="Another text"),
        back_to("Barred quay", 2, 0, "args_unported", why=" "),
        back_to("No such quay", 2, 0, "name_unresolved"),
        back_to("Barred quay", 2, 0),
        back_to("Barred quay", 2, 0, "args_unported"),  # it reads so already
        looked_at("Barred quay"),
        change("Barred quay", "set_fields", "args_unported", fields={"status": "archived"}),
        back_to(shown(12), 2, 0, "name_unresolved"),  # the page moved on
        revisions("Barred quay"),
        back_to("Barred quay", 15, 0, "args_unported"),  # it changes the status back
    ],
    # The log would hold these words in another form.
    "reverted_why": [
        pier("Told quay"),
        reworded("Told quay", "Seen", "Heard"),
        revisions("Told quay"),
        back_to("Told quay", 2, 0, "args_unported", why="As [[Told quay]] says."),
        reworded("Told quay", "Seen", "Heard"),
        back_to("Told quay", 2, 0, "args_unported", why="Two\nlines."),
    ],
    # A claim that a link or a relation names stays.
    "reverted_cited": [
        pier("Cited quay"),
        add("Cited quay", "Three bells", anchor="three"),
        note("Citing quay", "As the [[Cited quay#^three]] says."),
        revisions("Cited quay"),
        back_to("Cited quay", 3, 0, "args_unported"),
        pier("Replaced quay"),
        claimed("Replaced quay", "two", "Hemp holds"),
        revisions("Replaced quay"),
        back_to("Replaced quay", 7, 0, "args_unported"),
        listed("Cited quay"),
        back_to("Cited quay", 3, 0, "args_unported", retire_units=[shown(9, "named_unit_ref_2")]),  # Python names the citing page
    ],
    # The graph has no row for a link in code, and Python counts it.
    "reverted_cited_in_code": [
        pier("Marked quay"),
        add("Marked quay", "Three bells", anchor="three"),
        note("Marking quay", "It is written `[[Marked quay#^three]]`."),
        listed("Marked quay"),
        revisions("Marked quay"),
        back_to("Marked quay", 4, 0, "args_unported", retire_units=[shown(3, "named_unit_ref_2")]),
    ],
    "reverted_retired": [
        pier("Shed quay"),
        add("Shed quay", "Three bells", anchor="three"),
        listed("Shed quay"),
        revisions("Shed quay"),
        back_to("Shed quay", 3, retire_units=[shown(2, "named_unit_ref_2"), "*"]),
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
    """Catches a wrong row, file or field of the answer, and a read of the page that the door does not log."""
    chosen = [part for case in SERVED for part in ("--case", case.id)]
    done = cli.main(["--candidate", "served", *chosen, "--layout", layout, "--out", str(tmp_path)])
    assert done == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    assert {audit["state"] in save_audit.SOUND for audit in board["audits"].values()} == {True}
    made = board["layouts"][layout]["commits"]
    # Python words the refusal of one revert, and makes one of the saves. No preview asks the engine.
    assert made.pop("core") == sum(step.expect == SAVED for case in SERVED for step in case.steps) - 1 > 0
    assert made == {f"Python: {EDIT} args_unported": 2}


@pytest.fixture(scope="module", autouse=True)
def _calls() -> Iterator[None]:
    """The harness reads these steps in the place of its own."""
    with mock.patch.multiple(plans, STEPS={EDIT: STEPS}), mock.patch.object(small, "CALLS", CALLS):
        yield


@pytest.fixture(scope="module")
def captures(binary, tmp_path_factory) -> Callable[[str, str], Any]:
    """The calls of one layout, recorded when a test first asks for them, once for all workers of the run."""
    shared = tmp_path_factory.getbasetemp()
    shared = shared.parent if "PYTEST_XDIST_WORKER" in os.environ else shared

    @functools.cache
    def recorded(layout: str) -> dict[tuple[str, int], dict[str, Any]]:
        place = shared / f"reverts-{layout}"
        place.mkdir(exist_ok=True)
        with (place / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (place / "done").exists():
                small.build(place, layout)
                record(place, layout)
                small.decide(binary, place)
                (place / "done").touch()
        return small.Calls(small.calls(place))

    return lambda layout, _tool: recorded(layout)


def record(place: Path, layout: str) -> None:
    """What Python makes of the calls (`test_note_small_edits.record`), by this file's own script."""
    with mock.patch.object(plans, "HERE", Script()):
        small.record(place, layout)


class Script:
    """This file, in the place of `note_captures.py`."""

    def __truediv__(self, _name: str) -> Path:
        return Path(__file__)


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


def main() -> int:
    """Record as `note_captures.py` does. A later step names each revision that a reply shows by its place."""
    import note_captures

    call = candidate.Python.call

    async def named(self: Any, at: candidate.At, step: Any, arguments: Any) -> Any:
        outcome = await call(self, at, step, arguments)
        if isinstance(outcome.reply, dict) and "revision_history" in outcome.reply:
            kept = outcome.reply["revision_history"]["revisions"]
            outcome.reply.update({f"revision_{number}": revision["version"] for number, revision in enumerate(kept)})
        semantic = outcome.reply.get("semantic") if isinstance(outcome.reply, dict) else None
        if isinstance(semantic, dict) and "transition_token" in semantic:
            outcome.reply["review_token"] = semantic["transition_token"]
        return outcome

    with mock.patch.object(candidate.Python, "call", named):
        return note_captures.main()


if __name__ == "__main__":
    raise SystemExit(main())
