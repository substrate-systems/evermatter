"""Prove the drawer of the audit of what recurs: the requests that it gives, and that both sides answer them alike."""

from __future__ import annotations

import asyncio
import itertools
import json
import random
import sys
from collections import Counter
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from read_conformance import drawn_audit_recurring  # noqa: E402
from test_audit_recurring_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    entity,
    method,
    pending,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    shelf,
    side,  # noqa: F401
    telling,
    told,
    tried,
)
from test_search_parity import serving  # noqa: E402

from evermatter import audit, read_engine_audit_recurring_state  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest, as `test_review_parity` says.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

CATEGORIES = read_engine_audit_recurring_state.CATEGORIES
COMPARED = 40


def drawn(seed: int, count: int | None = None) -> list[dict]:
    nowhere = Path("/nowhere")
    return list(itertools.islice(drawn_audit_recurring.draw(random.Random(seed), nowhere, nowhere / "none.sqlite"), count))


def test_a_seed_gives_the_same_requests_again_and_each_choice_once():
    asked = drawn(7)
    assert asked == drawn(7) != drawn(8)
    assert len({json.dumps(args, sort_keys=True) for args in asked}) == len(asked) >= 1000
    assert {tuple(args["categories"]) for args in asked} == {
        chosen for size in range(1, 5) for chosen in itertools.combinations(sorted(CATEGORIES), size)}
    assert {args.get("detail") for args in asked} == {None, "actionable", "full"}
    assert {args.get("legacy_sample_limit") for args in asked} == {None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)}


def test_the_engine_answers_what_is_drawn_exactly_as_python_does(side, monkeypatch):  # noqa: F811
    # The frame is the one that the drawers give, for every request alike.
    whole = type(side).frame
    monkeypatch.setattr(type(side), "frame", lambda self, _categories=None: whole(self, sorted(CATEGORIES)))

    async def scenario():
        async with serving():
            await side.write(shelf() | {"Notes/Experiments/Glue.md": tried(method() + pending("No safety results yet.", "batch 3", result="Safety results: 2."))}
                             | telling(*told("juniper circle"), "See [[Zelkova Press]].", "[[Zelkova Press]]") | entity("Press Hall"))
            state = await asyncio.to_thread(drawn_audit_recurring.recurring_frame, side.root)
            assert state["recurring"].keys() == {"subjects", "roles", "names"} and None not in state["recurring"].values()
            found = Counter()
            for args in drawn(2, COMPARED):
                assert side.python(args) == side.python(args)
                reply = await side.same(args)
                found.update(finding["category"] for finding in reply["findings"])
            assert set(found) == CATEGORIES, found

    asyncio.run(scenario())
    assert side.told == {"served": COMPARED}
