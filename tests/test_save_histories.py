"""The histories of the save oracle: the same saves from the same seed, every kind among them, and no empty success."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from read_conformance.fixtures import NESTED, ROOT
from write_conformance import child, cli, histories, report
from write_conformance.cases import READ, SAVED, Row, Step
from write_conformance.histories import ANOTHER, WINDOW, History, history
from write_conformance.score import BEHIND, OPENING, READS, At, Run, Scored, _named, score, thin
from write_conformance.sources import Mint

from evermatter import save_route
from evermatter.reply_judge import Diff

SEEDS = range(1, 6)
#: What a page collects at least, and how many saves are asked for in the runs that this is about.
REMARKS, STEPS = 40, 200


class _Like(str):
    """A text that is found wherever one is looked for."""

    def __eq__(self, _other: object) -> bool:
        return True

    __hash__ = str.__hash__


def _replies(count: int) -> list[Any]:
    """A reply to each step that names the step in all that a later one asks it for."""
    return [{
        "path": f"Folder {step}/page.md", "id": f"id {step}", "episode": f"episode {step}",
        "units": [{"text": _Like(), "unit_ref": f"unit {step}"}], "rows": [{"item": _Like(), "id": f"row {step}"}],
        "revision_history": {"revisions": [{"version": f"version {step}"}]}, "preview_digest": f"digest {step}",
        "diagnostics": {"leaf_result": {"saved": {"content_hash": f"hash {step}"}}},
    } for step in range(count)]


def _shown(made: History) -> list[Any]:
    """The steps as the calls that they make."""
    replies = _replies(len(made.case.steps))
    return [[step.tool, step.arguments(replies) if callable(step.arguments) else step.arguments, step.expect,
             [[type(edit).__name__, *edit] for edit in step.meanwhile]] for step in made.case.steps]


def test_a_seed_makes_the_same_history_in_every_process() -> None:
    # The two twins are two processes. An order that leaks from a set gives them other saves, and each difference is then
    # one of this package.
    code = "import json, test_save_histories as t; print(json.dumps([t._shown(t.history(seed, 60)) for seed in (1, 2)]))"
    path = os.pathsep.join([str(Path(__file__).parent), *filter(None, sys.path)])
    told = [subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": path},
                           capture_output=True, text=True, encoding="utf-8", check=True).stdout for seed in ("1", "2")]
    assert told[0] == told[1]
    first, second = json.loads(told[0])
    assert first != second


@pytest.mark.parametrize("seed", SEEDS)
def test_a_shorter_history_is_the_beginning_of_a_longer_one(seed: int) -> None:
    # Otherwise a red run cannot be repeated with fewer saves.
    whole = history(seed, STEPS)
    for steps in (1, 43, 50):
        part = history(seed, steps)
        assert len(part.saves) == steps and part.saves == whole.saves[:steps]
        assert _shown(part) == _shown(whole)[:len(part.case.steps)]
        assert part.checks[-1] == len(part.case.steps) - 1 and part.checks[:-1] == whole.checks[:len(part.checks) - 1]


@pytest.mark.parametrize("seed", SEEDS)
def test_every_kind_occurs_in_each_history(seed: int) -> None:
    made = history(seed, STEPS)
    found = histories.kinds(made)
    wanted = [*histories._DECK, *(f"inside {kind}" for kind in histories._INSIDE), *(f"between {kind}" for kind in histories._BETWEEN)]
    assert [kind for kind in wanted if not found[kind]] == []
    steps = [made.case.steps[save.step] for save in made.saves]
    asked = Counter(save.command for save in made.saves)
    assert asked.keys() == {*save_route.commands(), "manage_memory"}
    assert {command for command, _ in asked.most_common(3)} == {"add_observation", "save_episode", "create_note"}
    calls = [call for call, step in zip(_shown(made), made.case.steps, strict=True) if step.expect == SAVED]
    remarks = [call[1] for call in calls if call[0] == "add_observation"]
    assert max(Counter(str(remark["note"]) for remark in remarks).values()) >= REMARKS
    assert max(Counter((str(remark["note"]), remark["text"]) for remark in remarks).values()) > 1
    assert {"files.move", "files.delete"} <= {call[1].get("operation") for call in calls}
    # A second writer comes in one save of eight, and as often between two; one save of twenty is refused. A header that a
    # person has edited comes before each note that cites its source, besides those.
    drawn = [kind for kind in made.between.values() if kind not in histories._BY_HAND]
    assert len(drawn) == STEPS // 8 and sum(bool(save.other) for save in made.saves) >= STEPS // 8 - 1
    assert STEPS // 25 <= sum(step.expect not in (SAVED, READ) for step in steps) <= STEPS // 10


def _run(made: History, *, python: dict[int, str] | None = None, apart: int | None = None, reached: int | None = None) -> Run:
    """The run of a history in which the core made each save that a ported command asked for, but for the steps in ``python``.
    Step ``apart`` differs, and the run ended after step ``reached``."""
    run, ported = Run("open", ROOT, commits=Counter(core=1)), save_route.commands()
    saves = {save.step for save in made.saves if save.command in ported}
    run.steps.append(Scored(OPENING, "opening", "", ROOT))
    for number, step in enumerate(made.case.steps[:None if reached is None else reached + 1]):
        by = (python or {}).get(number, None if number in saves else READS)
        diffs = [Diff("pages.title:value", "python 'a' / candidate 'b'")] if number == apart else []
        run.steps.append(Scored(At(made.case.id, number), "history", step.expect, ROOT, diffs, python_made=by, tool=step.tool))
    return run


def _thin(made: History, run: Run) -> list[str]:
    return thin(made, run, save_route.commands())


def test_a_run_in_which_the_core_saved_is_no_empty_one() -> None:
    made = history(1, STEPS)
    assert _thin(made, _run(made)) == []


def test_a_core_that_hands_back_more_than_half_is_red() -> None:
    # Python makes such a save in both twins, so a core that does little never differs.
    made = history(1, STEPS)
    saves = [save for save in made.saves if save.command in save_route.commands()]
    asked = [save.step for save in saves]
    kept = {next(save.step for save in saves if save.command == command) for command in save_route.commands()}
    kept |= {next(save.step for save in saves if save.other)}
    rest = [step for step in asked if step not in kept]
    more = len(asked) // 2 + 1
    [reason] = _thin(made, _run(made, python=dict.fromkeys(rest[:more], "args_unported")))
    assert "less than half" in reason
    assert _thin(made, _run(made, python=dict.fromkeys(rest[:len(asked) // 2], "args_unported"))) == []


@pytest.mark.parametrize("command", save_route.commands())
def test_a_ported_command_without_a_save_of_the_core_is_red(command: str) -> None:
    made = history(1, STEPS)
    python = {save.step: "args_unported" for save in made.saves if save.command == command}
    [reason] = _thin(made, _run(made, python=python))
    assert reason.startswith(command)


def test_a_save_that_met_a_store_that_was_behind_says_nothing_about_its_command() -> None:
    """Catches a history that is red by chance: its one save of a command came right after a large one."""
    made = history(1, STEPS)
    rarest = min(save_route.commands(), key=[save.command for save in made.saves].count)
    python = {save.step: BEHIND for save in made.saves if save.command == rarest}
    assert _thin(made, _run(made, python=python)) == []


def test_a_second_writer_whom_the_core_never_met_is_red() -> None:
    # The core gives a save back when it finds that the page moved. If it always does, nothing shows what it would write.
    made = history(1, STEPS)
    [reason] = _thin(made, _run(made, python={save.step: "replaced" for save in made.saves if save.other}))
    assert "no second writer" in reason


def test_a_run_that_ended_before_its_last_comparison_is_red() -> None:
    made = history(1, STEPS)
    [reason] = _thin(made, _run(made, reached=made.checks[-1] - 1))
    assert f"{STEPS // WINDOW - 1} of {STEPS // WINDOW}" in reason
    # Python against itself has no core to count, and can end early all the same.
    assert thin(made, _run(made), []) == [] and thin(made, _run(made, reached=5), []) != []


def test_the_first_difference_is_told_with_its_window_and_the_shortest_way_back_to_it() -> None:
    made = history(3, STEPS)
    save = made.saves[36]
    told = report.history(made, _run(made, apart=save.step), "served", save_route.commands())
    first = told["first"]
    assert (told["comparisons"], told["comparisons_that_differed"], first["window"], first["after_save"]) == (20, 1, 4, 37)
    assert [row["save"] for row in first["saves"]] == [*range(31, 41)] and first["classes"].keys() == {"pages.title:value"}
    assert first["again"].endswith("--history 3 --steps 37 --candidate served --layout root")
    assert first["again"] in report.histories_markdown([told], "served")
    # A read at the end of a window is there only with all ten saves of it, and one before a save only with that save.
    assert (made.shortest(made.checks[3]), made.shortest(made.saves[35].step + 1)) == (40, 37)


def test_a_difference_after_the_last_comparison_is_told_and_is_no_comparison() -> None:
    made = history(3, STEPS)
    save = made.saves[36]
    told = report.history(made, _run(made, apart=save.step, reached=save.step), "served", save_route.commands())
    assert (told["comparisons"], told["comparisons_that_differed"], told["first"]["after_save"]) == (3, 0, 37)
    assert told["red"][0] == "comparisons that differ: 0, and the saves after the last one differ too"


def test_a_save_that_the_daily_audit_names_is_told_by_its_number() -> None:
    # The audit names a save by its token alone, which nobody finds in two hundred saves.
    made = history(1, STEPS)
    save = made.saves[147]
    audit = {"state": "different", "examples": [{"command": "create_note", "token": "0a1b"}], "commands": {}, "planted": {},
             "without_a_fault": {}}
    steps = [{"at": (made.case.id, number), "changed": {"claim": (b"core_token 0a1b",) if number == save.step else None}}
             for number in range(len(made.case.steps))]
    run = _run(made)
    run.audit, run.audited = audit, _named({"audit": audit, "steps": steps})
    [reason] = report.history(made, run, "served", save_route.commands())["red"]
    assert "the saves [148]" in reason and "--history 1 --steps 148 --candidate served --layout root" in reason
    assert _named({"audit": None, "steps": steps}) == []


def test_what_two_twins_did_before_one_of_them_ended_is_still_compared() -> None:
    # A fault that stops the engine's twin late in a run would otherwise hide every difference before it.
    def twin(steps: int, title: str, ended: str | None) -> dict[str, Any]:
        told = {"tool": "read_page", "expect": "read", "says": "read", "error": False, "claims": False, "changed": {}, "minted": [],
                "python_made": None, "titles_behind": False, "advice_left_out": []}
        return {"columns": {}, "append_only": frozenset(), "opening": {}, "missed": [], "unasked": [], "commits": {}, "audit": None,
                "ended": ended, "proofs": {"integrity": ["ok"], "chain": [steps]},
                "steps": [{**told, "at": ("history/1", number), "reply": {"title": title}} for number in range(steps)]}

    run = score("open", twin(4, "a", None), twin(2, "b", "history/1#2 read_page: an invented end"), "served")
    assert len(run.steps) == 3 and all(step.diffs for step in run.steps[1:])
    assert ["an invented end" in line for line in run.broken] == [True]


def test_two_python_twins_find_the_title_index_alike_after_another_writer() -> None:
    # Python waits for the index within such a save, and both twins are Python here. Only a core leaves it behind.
    def twin() -> dict[str, Any]:
        told = {"tool": "add_observation", "expect": SAVED, "says": SAVED, "error": False, "claims": False, "changed": {},
                "reply": {}, "minted": [], "python_made": None, "titles_behind": False, "advice_left_out": []}
        return {"columns": {}, "append_only": frozenset(), "opening": {}, "missed": [], "unasked": [], "commits": {}, "audit": None,
                "ended": None, "proofs": {"integrity": ["ok"], "chain": []},
                "steps": [{**told, "at": ("history/1", number), "titles_withdrawn": number == 0} for number in range(2)]}

    assert [step.classes for step in score("open", twin(), twin(), "python").steps] == [[], [], []]


def test_a_core_gets_no_id_of_a_view_for_its_page() -> None:
    # The view of another writer's row is written before Python's save or after it. The core takes the ids in their order,
    # so it once named a page's history entry by a view's id, which was no fault of its own.
    view, page = (Mint("1", site, site.encode()) for site in ("collection_store.views.PublicationBatch.prepare<x", "semantic_writes.x"))
    row = Row("Harbor deliveries", {"quantity": 1})
    assert child._in_turn(Step("add_observation", {}, SAVED, meanwhile=(row,)), [view, page]) == [page, view]
    # A save of a row writes its own view within its turn, and keeps its order.
    assert child._in_turn(Step("add_record", {}, SAVED), [view, page]) == [view, page]


def _met(other: str, *before: str) -> histories._Writer:
    """A writer after one new page and the saves ``before``, that lets the second writer do ``other`` in the next save."""
    writer = histories._Writer(1)
    writer._note()
    writer.vault.pages = writer.vault.own()
    for kind in before:
        assert getattr(writer, f"_{kind}")()
    writer._inside_due, writer._others[histories._INSIDE] = 1, [other, *histories._INSIDE]
    writer._other_kind = ""
    return writer


@pytest.mark.parametrize("kind", ["claim", "removed_claim"])
@pytest.mark.parametrize(("other", "anchored", "expect"), [
    ("same_page", False, "STALE_UNIT_REFERENCE"), ("rename", False, "STALE_UNIT_REFERENCE"),
    ("same_page", True, SAVED), ("rename", True, SAVED), ("row", False, SAVED),
])
def test_a_claim_named_by_its_place_is_stale_once_another_hand_changed_the_page(
    kind: str, other: str, anchored: bool, expect: str,
) -> None:
    writer = _met(other)
    [page] = writer.vault.pages
    page.claims.append("The mast was oiled on watch 1")
    page.anchored = {*page.claims} if anchored else set()
    was = [*page.claims]
    assert getattr(writer, f"_{kind}")() and writer._other_kind == other
    assert writer.steps[-1].expect == expect
    # A refused save changes nothing, so the later saves go on from the page as it was.
    assert (set(was) <= {*page.claims}) == (expect != SAVED)


def test_a_title_that_another_hand_frees_within_the_save_still_has_its_file() -> None:
    for seed in range(8):  # the new page is of the same type as the old one, or of another and in another folder
        writer = _met("removal")
        writer.draw.seed(seed)
        [page] = writer.vault.pages
        assert writer._taken_note() and writer._other_kind == "removal"
        same = writer.steps[-1].arguments([])["type"] == page.type
        assert writer.steps[-1].expect == ("DRAFT_DESTINATION_OCCUPIED" if same else SAVED)
        assert len(writer.vault.pages) == (0 if same else 1)


@pytest.mark.parametrize("seed", SEEDS)
def test_no_later_step_names_a_page_that_another_one_replaced(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # Python refuses to change such a page, so a history that names one ends in a refusal that it did not foresee.
    name, named = histories._Vault.name, []
    monkeypatch.setattr(histories._Vault, "name", lambda vault, page: named.append(page.replaced) or name(vault, page))
    assert histories.kinds(history(seed, STEPS))["replaced_page"] and named and not any(named)


@pytest.mark.parametrize("cites", [True, False])
def test_a_page_that_a_source_names_is_moved_with_the_digest_of_its_preview(cites: bool) -> None:
    # Python changes no source that the call does not name, so without the digest the page would keep its place, and each
    # later step that names the new one would stop the run.
    writer = histories._Writer(1)
    writer._create("Copper winch ledger", **({"sources": ["[[Amber pulley notes letter]]"]} if cites else {}))
    writer._turns["removal_or_move"] = 1
    assert writer._removal_or_move()
    [made, *preview, move] = writer.steps
    where = move.arguments(_replies(2))["arguments"]
    assert [step.tool for step in preview] == ["inspect_memory"] * cites
    assert where.pop("preview_digest", None) == ("digest 1" if cites else None)
    assert all(step.arguments(_replies(1)) == {"operation": "files.move", "arguments": where} for step in preview)
    assert made.tool == "create_note" and where["new_path"] != where["old_path"] == "Folder 0/Copper winch ledger.md"


@pytest.mark.parametrize("seed", SEEDS)
def test_a_second_writer_comes_only_inside_a_save_that_the_engine_is_asked_for(seed: int) -> None:
    # He comes once the engine has its plan. Inside any other save he would never come, which stops the run.
    assert {save.command for save in history(seed, STEPS).saves if save.other} <= {*save_route.commands()}


def test_a_page_in_the_place_of_another_is_found_when_another_hand_took_its_name() -> None:
    writer = _met("same_name")
    [old] = writer.vault.pages
    assert writer._replaced_page() and writer._other_kind == "same_name"
    _, taken, new = writer.vault.pages
    assert old.replaced and new.title == taken.title and writer.steps[-1].expect == SAVED
    # The product numbers the file, so only the reply tells its name. It gives the older page first.
    replies = [*_replies(len(writer.steps) - 1), {"paths": ["Folder/old.md", "Folder/new-2.md"]}]
    assert writer.vault.name(new)(replies) == "Folder/new-2.md"


def test_a_row_that_another_hand_changed_within_the_save_is_not_taken_back() -> None:
    stale = set()
    for seed in range(8):  # the other hand changes this row, or adds one
        writer = _met("row", "row")
        writer.draw.seed(seed)
        [row] = writer.vault.rows
        assert writer._retracted_row() and writer._other_kind == "row"
        stale.add(row in writer.vault.rows)
        assert writer.steps[-1].expect == ("STALE_ITEM" if row in writer.vault.rows else SAVED)
        assert (row.version is None) == (row in writer.vault.rows)
    assert stale == {True, False}


@pytest.mark.parametrize(("change", "code"), [
    ({}, 0), ({"apart": 30}, 1), ({"reached": 30}, 1), ("handed back", 1), ("broken", 1), ("not run", 2),
])
def test_the_exit_code_of_a_history(
    change: Any, code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def served(_fixture: str, layout: str, _cases: list[str], _candidate: str, _out: Path, *, history: History, fault: Any) -> Run:
        if change == "not run":
            raise cli.RunError("an invented fault of the machine")
        everything = {number: "args_unported" for number in range(len(history.case.steps))}
        run = _run(history, **({"python": everything} if change == "handed back" else {} if isinstance(change, str) else change))
        run.layout = layout
        run.broken += ["history/1#3: expected 'saved', python answered 'NOT_FOUND'"] if change == "broken" else []
        return run

    monkeypatch.setattr(cli, "run_fixture", served)
    assert cli.main(["--history", "1", "--steps", "80", "--candidate", "served", "--out", str(tmp_path)]) == code
    if code < 2:
        told = json.loads((tmp_path / "histories.json").read_text(encoding="utf-8"))
        assert [(one["layout"], bool(one["red"])) for one in told] == [(ROOT, bool(code)), (NESTED, bool(code))]
        assert ("RED" in capsys.readouterr().out) == bool(code)


def test_a_history_is_asked_for_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for more in (["--case", "edit_note/revert"], ["--candidate", "planned"], ["--steps", "0"], ["--candidate", "doctored", "--steps", "50"]):
        assert cli.main(["--history", "1", "--out", str(tmp_path), *more]) == 2
        assert "write_conformance:" in capsys.readouterr().err


@pytest.mark.parametrize("where", ["there", "later", "nowhere"])
def test_a_doctored_core_has_to_be_named_in_the_window_of_its_fault(where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def served(_fixture: str, _layout: str, _cases: list[str], _candidate: str, _out: Path, *, history: History, fault: str) -> Run:
        first = histories.FAULTS[fault].saves(history)[0]
        return _run(history, apart={"there": first.step, "later": history.checks[-1], "nowhere": None}[where])

    monkeypatch.setattr(cli, "run_fixture", served)
    assert histories.FAULTS["late_index"].saves(history(1, STEPS))[0].number >= histories.LATE
    code = cli.main(["--history", "1", "--steps", "130", "--candidate", "doctored", "--out", str(tmp_path)])
    assert code == (0 if where == "there" else 1)


def test_the_second_writer_between_two_saves_is_no_call() -> None:
    made = history(1, STEPS)
    assert {number for number, step in enumerate(made.case.steps) if step.tool == ANOTHER} == made.between.keys()
    assert all(made.case.steps[number].meanwhile for number in made.between)
