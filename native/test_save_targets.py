"""Each ported command writes to an open target on twin vaults, with Python's answer and stored rows."""

from __future__ import annotations

import os

import pytest
from write_conformance import cli, score, served
from write_conformance.cases import OPEN, READ, SAVED

from evermatter import save_route


@pytest.fixture(scope="module", params=["root", "nested"])
def twins(request, tmp_path_factory) -> tuple[list[str], score.Run]:
    if served.BINARY not in os.environ:
        pytest.skip("the comparison needs the read engine")
    cases = [
        "add_observation/plain", "create_note/plain", "edit_note/replace_text", "supersede_note/plain",
        "save_episode/new_and_revised", "save_source/plain", "save_evidence/plain_text", "manage_memory_file/delete_note",
        "add_record/plain", "edit_record/plain", "change_records/retract", "add_plan_item/plain", "edit_plan_item/plain",
        "add_record/new_collection_order", "connect_memory/connected", "schema_memory/binding", "manage_packs/skill",
    ]
    assert {case.partition("/")[0] for case in cases} == set(save_route.commands())
    run = cli.run_fixture(OPEN, request.param, cases, cli.SERVED, tmp_path_factory.mktemp("twins"))
    assert not run.broken, run.broken
    return cases, run


@pytest.mark.timeout(3600)
def test_each_open_target_has_pythons_answer(twins) -> None:
    cases, run = twins
    missed = {}
    for case in cases:
        command = case.partition("/")[0]
        # The route names the command of a grouped call.
        # A binding and an exported pack store no page or row, so their steps say less than a save's.
        says = (SAVED, READ) if command in ("schema_memory", "manage_packs") else (SAVED,)
        turns = [step for step in run.steps if step.at.case == case and step.tool == command and step.says in says]
        if case == "add_record/new_collection_order":
            turns = turns[:1]  # The later append cannot prove that the engine created the collection.
        if not any(step.python_made is None for step in turns):
            missed[case] = [step.python_made for step in turns]
    answers = [(step.name, diff) for step in run.steps for diff in step.diffs if not diff.cls.startswith("state:")]
    assert not (missed or answers), (missed, answers)


@pytest.mark.timeout(3600)
def test_the_twins_also_agree_on_local_state(twins) -> None:
    _, run = twins
    first = {}
    for step in run.steps:
        for diff in step.diffs:
            if diff.cls.startswith("state:"):
                first.setdefault(diff.cls, (step.name, diff.example))
    if first:
        pytest.fail("\n".join(f"{step} {kind} {example}" for kind, (step, example) in first.items()))


def test_a_confirmation_cannot_place_another_original_or_reuse_an_old_grant() -> None:
    from evermatter import save_protocol

    frame = {"id": "s1", "token": "one", "digests": {"governance": "first"}}
    admitted = [{"kind": "page", "path": "order.txt.md"}, {"kind": "original", "path": "order.txt"}]
    question = {"id": "s1", "token": "one", "governance": "first", "moves": [{"to": "order.txt"}]}
    assert save_protocol._covers(frame, admitted, question)
    assert not save_protocol._covers(frame, [], question)
    for change in ({"token": "two"}, {"governance": "later"}, {"moves": [{"to": "order.txt.md"}]}, {"moves": []}):
        assert not save_protocol._covers(frame, admitted, {**question, **change})
