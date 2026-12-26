"""Each ported command writes to an open target on twin vaults, with Python's answer and stored rows."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from write_conformance import cli, served
from write_conformance.cases import OPEN, SAVED

from evermatter import save_route


@pytest.mark.timeout(3600)
@pytest.mark.skipif(served.BINARY not in os.environ, reason="the comparison needs the read engine")
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_each_open_target_has_pythons_answer(tmp_path: Path, layout: str) -> None:
    cases = [
        "add_observation/plain", "create_note/plain", "edit_note/replace_text", "supersede_note/plain",
        "save_episode/new_and_revised", "save_source/plain", "save_evidence/plain_text", "manage_memory_file/append",
        "add_record/plain", "edit_record/plain", "change_records/retract", "add_plan_item/plain", "edit_plan_item/plain",
        "add_record/new_collection_order",
    ]
    assert {case.partition("/")[0] for case in cases} == set(save_route.commands())
    run = cli.run_fixture(OPEN, layout, cases, cli.SERVED, tmp_path)
    assert not run.broken, run.broken
    assert not [(step.name, step.diffs) for step in run.steps if step.diffs]
    for case in cases:
        command = case.partition("/")[0]
        tool = "manage_memory" if command in ("change_records", "manage_memory_file") else command
        turns = [step for step in run.steps if step.at.case == case and step.tool == tool and step.says == SAVED]
        assert any(step.python_made is None for step in turns), (case, [step.python_made for step in turns])


def test_a_confirmation_cannot_place_another_original_or_reuse_an_old_grant() -> None:
    from evermatter import save_protocol

    frame = {"id": "s1", "token": "one", "digests": {"governance": "first"}}
    admitted = [{"kind": "page", "path": "order.txt.md"}, {"kind": "original", "path": "order.txt"}]
    question = {"id": "s1", "token": "one", "governance": "first", "moves": [{"to": "order.txt"}]}
    assert save_protocol._covers(frame, admitted, question)
    assert not save_protocol._covers(frame, [], question)
    for change in ({"token": "two"}, {"governance": "later"}, {"moves": [{"to": "order.txt.md"}]}, {"moves": []}):
        assert not save_protocol._covers(frame, admitted, {**question, **change})
