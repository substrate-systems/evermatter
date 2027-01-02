"""The engine gives an observation links, and writes the line of an accepted suggestion, as Python does, or hands the call back.

The service answers the cases of `write_conformance/cases_unit_links.py` and `cases_accept.py` twice, by Python and by Python's
door with the engine behind it. Every row, file, log line and reply is compared, the daily audit judges each save, and it has
to find each fault that `write_conformance.planted` puts in one. Then the core and the worker die in such a save, or its caller
hangs up, at a moment that `native/test_save_kills.py` draws.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_links_saved.py``.
"""

from __future__ import annotations

import json
import os
import pickle
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import test_save_kills as kills
from read_door_service import Service
from test_read_door_service import created
from test_read_engine import built_engine  # noqa: F401
from test_save_withdrawal import _suggested
from write_conformance import cases, cases_accept, cases_unit_links, cli, score, served

pytestmark = pytest.mark.timeout(1500)

PARTS = {"links": cases_unit_links.CASES, "accepted": cases_accept.CASES}
#: The saves of the cases that the engine hands back, with the reason, by the operation of the door.
BACK: dict[tuple[str, int], str] = {
    ("linked_line", 7): "args_unported", ("linked_line", 9): "args_unported",
    ("links_back", 2): "args_unported", ("links_back", 3): "name_unresolved", ("links_back", 5): "name_unresolved",
    ("links_back", 7): "args_unported",
    ("relation_of_an_entity", 2): "page_unported",
    ("accepted_after_another_save", 6): score.READS,  # the suggestion is gone, so no page is written
    ("accepted_of_a_page_that_changed", 3): "graph_behind",
    ("accepted_with_a_relation_that_replaces", 3): "args_unported",
}


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("layout", cases.LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_the_cases_as_python_does(
    part: str, layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong link, row, count, page or answer, and a call that comes back for another reason."""
    ours = PARTS[part]
    asked = [part for case in ours for part in ("--case", case.id)]
    code = cli.main(["--candidate", "served", *asked, "--layout", layout, "--out", str(tmp_path)])
    said = "\n".join(capsys.readouterr())
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    tools = {(case.id, number): step.tool for case in ours for number, step in enumerate(case.steps)}
    found = {(step["at"][0].partition("/")[2], step["at"][1]): step["python_made"] for step in steps
             if tools.get(tuple(step["at"][:2])) in ("edit_note", "decide_review_item") and step["python_made"] is not None}
    named = {at: why for at, why in BACK.items() if any(case.id.endswith(f"/{at[0]}") for case in ours)}
    assert found == named, f"{sorted(found.items() ^ named.items())}\n{said}"
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (code, board["different"], board["broken"]) == (0, 0, []), said
    assert board["layouts"][layout]["commits"]["core"] > 0


# --- a service that dies ------------------------------------------------------------------------


def _calls(service: Service) -> dict[str, Callable[[str], dict[str, Any]]]:
    """A link for a claim of its own, and a suggestion of a page of its own, each with the mark in its words."""
    crane, quay = (created(service, title, f"The invented {title.lower()} is green.")["path"] for title in ("Crane care", "Quay care"))

    def prepared(tool: str, arguments: dict[str, Any]) -> None:
        reply = kills._answered(service, tool, {**arguments, **kills.ALONE}, None)
        assert "error" not in reply, reply
        service.until(lambda: not kills._owed(service), 60)

    def linked(mark: str) -> dict[str, Any]:
        """The claim stands under a heading, so the page keeps its bytes when the claim gets the link."""
        prepared("add_observation", {"note": crane, "category": "finding", "kind": "hypothesis", "anchor": mark,
                                     "text": f"The gauge said {mark}."})
        return {"note": crane, "action": "link_observation", "unit": mark, "kind": "hypothesis", "why": "An invented change.",
                "links": [{"relation": "supports", "page": quay}]}

    def accepted(mark: str) -> dict[str, Any]:
        title = f"Round {mark}"
        prepared("create_note", {"title": title, "type": "insight", "content": (
            f"The gauge said {mark}, as [[Quay care]] has it.\n\n## Observations\n- [finding] The round is long.\n")})
        return {"review_item": _suggested(service, title), "decision": "accept", "relation": "supports", "why": "The text says so."}

    return {"edit_note": linked, "connect_memory": accepted}


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with kills.serving(tmp_path_factory.mktemp("links"), built_engine, _calls) as found:
        yield found


TOOLS = {"edit_note": "edit_note", "connect_memory": "decide_review_item"}


class Linked(kills.Kind):
    """A save that adds one link: to the claim named by the mark, or on the page that has the mark in its title."""

    OF_A_MARKED_PAGE = tuple(TOOLS)

    def held(self, mark: str) -> dict[str, Any]:
        with kills._store(self.service) as store:
            links = store.execute(
                "SELECT h.action, r.relation_type FROM store_relationship_history AS h "
                "JOIN store_relationships AS r ON r.id = h.relationship_id "
                "JOIN store_unit_ids AS u ON u.id = r.source_unit_id WHERE u.anchor = ?", (mark,)).fetchall()
        lines = sum(body.count("- supports [[") for path, body in kills._pages(self.service, mark).items() if mark in path)
        return {**super().held(mark), "links": links, "lines": lines}


EACH, KEYED = pytest.mark.parametrize("command", TOOLS), kills.KEYED


@EACH
@KEYED
@pytest.mark.parametrize("seed", kills.SEEDS)
def test_a_link_in_which_the_core_and_the_worker_die_is_made_once(service: Service, seed: int, keyed: bool, command: str) -> None:
    """Catches a link that is lost, made twice or there without its rows, and an answer that says otherwise than the store."""
    chance = random.Random(f"{seed} {keyed} {command}")
    kind = Linked(service, command, keyed=keyed, tool=TOOLS[command])
    assert len(kind.once["links"]) + kind.once["lines"] == 1, kind.once
    assert any(kills._die_in(kind, chance) for _ in range(kills.TRIES)), f"seed {seed}: no kill fell inside a save of {command}"
    Linked(service, command, keyed=keyed, tool=TOOLS[command])  # the core saves on after it
    kills._is_sound(service, command)


@EACH
@KEYED
def test_a_link_whose_caller_hangs_up_before_the_answer_is_made_once(service: Service, keyed: bool, command: str) -> None:
    """Catches a second link for a caller that lost its connection after the commit and sends the call again."""
    kind = Linked(service, command, keyed=keyed, tool=TOOLS[command])
    assert any(kills._hang_up_in(kind) for _ in range(kills.TRIES)), f"the core made no {command} whose caller hung up"
    kills._is_sound(service, command)
