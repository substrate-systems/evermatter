"""The room of a recall reply: what was found stays in an ordinary reply, and no size is refused.

Each subject is an invented memory. The packets are compiled by the engine and read at the connector's seam.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastmcp.tools.base import default_serializer
from test_activation_conventions import _override
from test_context_catalogue import _built, _page
from test_records_digest import depot

from evermatter import (
    command_surface,
    commands,
    disk_report,
    lexstore,
    recall_fit,
    unit_corrections,
    working_set,
)
from evermatter.governance import principal


class Subject(NamedTuple):
    page: str
    turn: str
    rule: str
    skill: str


SUBJECTS = (
    Subject("orchard-pruning-plan", "How do we do the orchard pruning this winter?",
            "Orchard pruning of row {n} starts only after two frost free nights and ends before the buds open", "orchard-check"),
    Subject("ferry-crew-roster", "Who can take the ferry crew roster on Sunday?",
            "Ferry crew roster slot {n} goes to a hand who has slept nine hours and holds a valid radio card", "ferry-drill"),
    Subject("choir-rehearsal-rota", "What applies to the choir rehearsal rota?",
            "Choir rehearsal rota week {n} keeps the altos beside the organ and ends with the slow psalm", "choir-warm-up"),
)
RULES = 12


@pytest.fixture(params=SUBJECTS, ids=lambda subject: subject.page)
def subject(request) -> Subject:
    return request.param


@pytest.fixture
def recall(vault: Path, subject: Subject, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    """The connector's recall over a memory with many rules in force, many skills, rows and a dozen notes."""
    return connector(vault, subject, monkeypatch, RULES)


def connector(vault: Path, subject: Subject, monkeypatch: pytest.MonkeyPatch, rules: int) -> Callable[..., dict[str, Any]]:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(disk_report, "warning", lambda vault_root: None)
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    _page(vault, subject.page, body="\n".join(
        [subject.turn, "", *(f"- [decision] {subject.rule.format(n=n)}. {'It was agreed by all. ' * 4}\n" for n in range(rules))]))
    word = subject.page.partition("-")[0]
    for n in range(12):
        _page(vault, f"{word}-note-{n}", body=f"The {word} in short, part {n}. " * 5 + "\n")
        folder = vault / "Knowledge Base" / "Notes" / "Skills" / f"{subject.skill}-{n}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {subject.skill}-{n}\ndescription: Step {n} of the work. {'It has a list. ' * 9}\n---\n\nSteps.\n", encoding="utf-8")
    depot(vault, rows=tuple((f"2026-11-{day:02}", f"sled-{day}", "in depot after a long repair") for day in range(1, 8)))
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, vault, command=command)

    def call(turn: str = subject.turn, **arguments: Any) -> dict[str, Any]:
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            return json.loads(default_serializer(bound(turn=turn, **arguments)))

    return call


def _leads(reply: dict[str, Any]) -> list[str]:
    return [lead["ref"] for lead in reply["task_context"]["candidates"]]


def test_an_ordinary_reply_holds_every_rule_and_skill_that_was_found(recall, subject: Subject) -> None:
    """Rules and the skill list were cut out to make a fixed small size, so the agent never learned of them."""
    reply = recall()

    assert "omitted" not in reply
    assert len(reply["standing_rules"]["items"]) == RULES
    skills = reply["skills"]
    named = [*(item["name"] for item in skills["items"]), *skills["names"]["skill"]]
    assert sum(name.startswith(subject.skill) for name in named) == 12
    assert recall_fit.text_chars(reply) <= working_set.REPLY_CHARS


def test_an_ordinary_reply_holds_the_rows_that_were_found(recall) -> None:
    reply = recall("What is in the Depot stock after the long repair?")

    assert "omitted" not in reply
    assert len(reply["records"]["entries"][0]["rows"]) == 7


def test_every_size_gets_an_answer(recall) -> None:
    """A small size was an error, and the agent went on without its memory."""
    for size in (1, 500, 900, 1500):
        reply = recall(max_chars=size)
        assert "error" not in reply, size
        assert any(recall_fit._items(reply.get(name), name) for name in recall_fit._REACHED), size
        assert recall_fit.text_chars(reply) <= 4000


def test_a_larger_reply_brings_no_weaker_leads(recall) -> None:
    """With the larger room given to the leads, pages that share one word with the turn filled it."""
    page = _leads(recall())
    assert page == _leads(recall(max_chars=6000, response_detail="full"))[:len(page)]


def test_a_bound_that_the_vault_sets_still_holds(recall, vault: Path) -> None:
    _override(vault, {"schema_version": 1, "budgets": {"standing_rules_max_chars": 900}})
    assert 0 < len(recall()["standing_rules"]["items"]) < RULES
    _override(vault, {"schema_version": 1, "budgets": {"standing_rules_max_chars": 0}})
    assert not recall()["standing_rules"]["items"]
