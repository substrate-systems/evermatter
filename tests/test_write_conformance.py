"""The save oracle: which stored difference it names, and that a run on a copy of a store leaves the copy as it was."""

from __future__ import annotations

import base64
import hashlib
import json
import pickle
import random
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from read_conformance.fixtures import LAYOUTS, NESTED, ROOT
from write_conformance import (
    between,
    cases_source_files,
    cli,
    compare,
    drawn,
    report,
)
from write_conformance import score as scoring
from write_conformance.cases import CASES, OF_A_FILE, SAVED, Case, CaseError, Edit, saves
from write_conformance.change_capture import (
    Captured,
    CopySpent,
    Recorded,
    Undo,
    Watch,
    kept_copy,
    note,
)
from write_conformance.declared import entries
from write_conformance.image import NOTED, STORE, Address, Camera, Whole, taken_apart
from write_conformance.parts import new_bytes, told
from write_conformance.score import READS, Run, idle, misdeclared, score
from write_conformance.served import advise_as_the_engine, stored_ids
from write_conformance.served import made as made_so_far

from evermatter import public_tools, save_audit, save_route, stored_rows
from evermatter.collection_store import preview
from evermatter.vault_store import media, projector

PAGE, LOG, HISTORY = "Insights/Tide log.md", "log.md", "_Compiled/history/ab/1.json"
COLUMNS = {
    (STORE, "store_pages"): ("path", "body", "sha256", "revision"),
    (STORE, "store_audit"): ("seq", "path", "sha256", "revision", "from_path", "operation"),
    (STORE, "store_meta"): ("key", "value"),
    (STORE, "held_candidates"): ("held_id", "view_path"),
    (STORE, "store_relationships"): ("id", "source_unit_id"),
    (STORE, "store_relationship_history"): ("relationship_id", "revision", "action"),
    (STORE, "store_unit_ids"): ("id", "parent_path"),
}
OLD, NEW = b"# Tide log\n- it was high\n", b"# Tide log\n- it was low\n"
TOKEN = Address(STORE, "store_meta", ("revision_token",))
PAGE_AT = Address(STORE, "store_pages", (PAGE,))


def _page(path: str, body: bytes, revision: int) -> tuple[Address, tuple[Any, ...]]:
    return Address(STORE, "store_pages", (path,)), (path, body, hashlib.sha256(body).hexdigest(), revision)


def _audit(path: str, body: bytes, revision: int, operation: str = "write") -> tuple[Address, tuple[Any, ...]]:
    row = (revision, path, hashlib.sha256(body).hexdigest(), revision, None, operation)
    return Address(STORE, "store_audit", (revision, path)), row


KEPT = json.dumps({"text": OLD.decode()}).encode()
OPENING = dict([_page(PAGE, OLD, 1), _audit(PAGE, OLD, 1), _page(LOG, b"- first\n", 1), (TOKEN, ("revision_token", "a"))])
SAVE = dict([
    _page(PAGE, NEW, 2), _audit(PAGE, NEW, 2), _page(LOG, b"- first\n- second\n", 2), _audit(LOG, b"- first\n- second\n", 2),
    _page(HISTORY, KEPT, 2), _audit(HISTORY, KEPT, 2), (TOKEN, ("revision_token", "b")),
])


def _judged(theirs: dict[Address, Any], reply: Any = None, before: dict[Address, Any] | None = None) -> dict[str, str]:
    """The classes that the comparison gives a candidate that stored ``theirs`` where Python stored `SAVE`."""
    python, candidate = (compare.Twin(COLUMNS, {}) for _ in range(2))
    compare.opened(python, candidate, OPENING, {**OPENING, **(before or {})})
    told = {"reply": {"path": PAGE}, "error": False, "claims": True}
    verdict = compare.judge(python, candidate, {**told, "changed": SAVE}, {**told, "reply": reply or told["reply"], "changed": theirs})
    found: dict[str, str] = {}
    for diff in verdict.diffs:
        found[diff.cls] = f"{found.get(diff.cls, '')}{diff.example}\n"
    return found


def _without(*addresses: Address) -> dict[Address, Any]:
    return {address: row for address, row in SAVE.items() if address not in addresses}


def _twins(
    python: dict[str, Any], candidate: dict[str, Any], columns: dict[Any, Any] = COLUMNS, made: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """The records of one save that Python made as `SAVE`, and that the candidate recorded as ``candidate``."""
    told = {
        "at": ("edit_note/one", 0), "tool": "edit_note", "expect": SAVED, "says": SAVED, "error": False, "claims": True,
        "reply": {"path": PAGE}, "changed": SAVE, "minted": [], "python_made": None, "titles_behind": False,
        "advice_left_out": [],
    }
    return [{
        "columns": columns, "append_only": frozenset(), "opening": OPENING, "steps": [{**told, **step}], "missed": [], "unasked": [],
        "commits": made or {}, "audit": None, "proofs": {"integrity": ["ok"], "chain": []},
    } for step in (python, candidate)]


def _board(python: dict[str, Any], candidate: dict[str, Any], columns: dict[Any, Any] = COLUMNS) -> dict[str, Any]:
    twins = _twins(python, candidate, columns)
    return report.build([score("open", *twins, "served")], {"candidate": "served", "fixtures": ["open"]})


def test_a_save_that_python_made_is_never_a_match() -> None:
    # Python makes that save in both twins, so it always looks right: a core that hands everything back would pass.
    handed_back, made = (_board({}, {"python_made": why})["commands"]["edit_note"] for why in ("not_ported", None))
    assert (handed_back["matched"], handed_back["different"], handed_back["uncompared"]) == (0, 0, 1)
    assert (made["matched"], made["different"], made["uncompared"]) == (1, 0, 0)


def test_only_the_command_that_made_the_save_gets_credit() -> None:
    step = {"at": ("change_records/one", 0), "tool": "add_record"}
    twins = _twins(step, {**step, "routed": "add_record"})
    for twin in twins:
        for index, why in enumerate(("args_unported", READS), 1):
            twin["steps"].append({**twin["steps"][0], "at": ("change_records/one", index), "tool": "manage_memory",
                                  "routed": "change_records" if why != READS else None, "changed": {}, "claims": False,
                                  "python_made": why})
    run = score("open", *twins, "served")
    assert "change_records" in idle([run])[0]
    counted = report.build([run], {"candidate": "served", "fixtures": ["open"]})["by_save"]
    assert counted["add_record"]["engine"] == counted["add_record"]["matched"] == 1
    assert counted["change_records"]["engine"] == 0
    assert counted["change_records"]["handed_back"] == counted["change_records"]["preparation"] == 1


def test_a_run_in_which_the_engine_could_not_save_is_no_result() -> None:
    # An engine that the lease refuses hands every save back. Python then makes it in both twins, nothing differs, and
    # the run would look clean though it compared nothing.
    def told(*reasons: str | None) -> tuple[list[str], list[str]]:
        runs = [score("open", *_twins({}, {"python_made": reason}), "served") for reason in reasons]
        return [line for run in runs for line in run.broken], idle(runs)

    [refused], [unproved] = told("no_lease")
    assert "no_lease" in refused and "edit_note" in unproved
    # A call that the engine does not serve says nothing against the run, as long as the engine made another of its kind.
    assert told("args_unported", None) == told(READS) == ([], [])
    assert told("args_unported")[0] == [] and "edit_note" in told("args_unported")[1][0]
    # A step that another command's case needs on its way asks nothing about its own command.
    on_the_way = _twins({"tool": "create_note"}, {"tool": "create_note", "python_made": "args_unported"})
    assert idle([score("open", *on_the_way, "served")]) == []


def test_a_case_that_compares_none_of_the_engines_saves_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    # A case whose save goes back to Python finds no difference whatever the engine does. When another case of its command
    # is served, only its own line can show that it tests nothing, or that it does again once the engine takes the call.
    def told(python_made: str | None, why: str, layouts: Sequence[str] = LAYOUTS) -> list[str]:
        monkeypatch.setitem(scoring.BY_ID, "edit_note/one", Case("edit_note/one", (), python=why, python_in=layouts))
        run = score("open", *_twins({}, {"python_made": python_made}), "served")
        board = report.build([run], {"candidate": "served", "fixtures": ["open"]})
        assert board["silent"] == ({"edit_note/one": why if ROOT in layouts else ""} if python_made else {})
        assert board["kept"] == (0 if python_made else 1)
        return misdeclared([run])

    [silent], [outdated] = told("args_unported", ""), told(None, "not ported yet")
    assert "compares nothing" in silent and "out of date" in outdated
    assert told("args_unported", "not ported yet") == told(None, "") == []
    # What holds in the other layout alone says nothing of this one.
    assert told("args_unported", "not ported yet", (NESTED,)) == [silent] and told(None, "not ported yet", (NESTED,)) == []
    # One save of Python's is enough: then the case is none of those that the candidate made itself.
    run = score("open", *_twins({}, {}), "served")
    run.steps.append(replace(run.steps[-1], at=scoring.At("edit_note/one", 1), python_made="args_unported"))
    assert scoring.kept([run]) == []


def test_a_late_save_is_a_fault_of_the_run_unless_its_step_is_named(monkeypatch) -> None:
    """Catches a run that proves nothing, because its engine was late for each save."""
    python, core = _twins({}, {})
    core = {**core, "steps": [{**step, "python_made": "deadline"} for step in core["steps"]]}
    assert any("reason of the run" in line for line in score("open", python, core, "served").broken)
    monkeypatch.setattr(scoring, "_MAY_BE_LATE", frozenset({scoring.At(*step["at"]) for step in core["steps"]}))
    assert not any("reason of the run" in line for line in score("open", python, core, "served").broken)


def test_each_case_of_a_file_belongs_to_one_part() -> None:
    assert sorted(case.id for part in OF_A_FILE.values() for case in part) == sorted(
        case.id for case in CASES if case.command == "manage_memory_file")


def test_no_two_pages_of_another_writer_have_one_id() -> None:
    """The cases share a vault, and two branches that each add some take the same free numbers."""
    pages = [edit.new for case in CASES for step in case.steps for edit in step.meanwhile
             if isinstance(edit, Edit) and edit.old is None and edit.new]
    ids = [line for page in pages for line in page.splitlines() if line.startswith("evermatter_id: ")]
    assert [number for number, times in Counter(ids).items() if times > 1] == [] != ids


def test_a_case_with_a_refused_step_says_what_python_said_and_leaves_the_others_standing() -> None:
    refused = {"says": "INVALID_PLAN", "reply": {"error": {"code": "INVALID_PLAN", "message": "an invented reason"}}, "claims": False}
    twins = [{**twin, "unasked": ["edit_note/one#1 asks an earlier reply for 'id'"]} for twin in _twins(refused, refused)]
    [unasked, answered] = score("open", *twins, "served").broken
    assert "no call: edit_note/one#1 asks" in unasked and "'INVALID_PLAN': an invented reason" in answered


def test_the_first_save_of_a_second_command_counts_as_the_cores() -> None:
    from evermatter import metrics, save_route

    # The run learns who made a save from what the total gained. A total that kept one command's count would miss it.
    metrics.reset()
    metrics.inc_counter(save_route.SAVES_METRIC, {"command": "save_episode", "operation": "save_episode", "by": "core"}, 2)
    before = made_so_far()
    metrics.inc_counter(save_route.SAVES_METRIC, {"command": "add_observation", "operation": "add_observation", "by": "core"})
    assert made_so_far() - before == {"core": 1}
    metrics.reset()


def test_waiting_for_the_title_index_does_not_hide_that_one_twin_had_lost_it() -> None:
    # A door that throws the index away with each save of the core makes Python's next save warn. The run waits for the
    # index before each save of Python's, so only the state that it found can show that.
    lost, both = (_board({"titles_behind": python}, {"titles_behind": True}) for python in (False, True))
    assert (set(lost["classes"]), set(both["classes"])) == ({"title_index:behind"}, set())
    assert "Before 1 of the saves" in report.markdown(both) and "made 1 of these saves" in report.markdown(both)


def test_a_delayed_title_build_before_a_read_and_a_wrong_target_are_distinct() -> None:
    def classes(behind: bool, path: str) -> set[str]:
        ours = {"tool": "read_page", "expect": "read", "says": "read", "claims": False, "titles_behind": behind,
                "titles": {"low water": ("Notes/Tides",)}}
        theirs = {**ours, "titles_behind": False, "titles": {"low water": (path,)}, "python_made": READS}
        return set(_board(ours, theirs)["classes"])

    assert classes(True, "Notes/Tides") == set()
    assert classes(False, "Notes/Other") == {"title_index:targets"}
    assert classes(True, "Notes/Other") == {"title_index:targets"}


def test_a_call_that_one_twin_repeated_shifts_no_log_line_of_a_later_save() -> None:
    # The core's twin asked twice in the first step, so its log has one line more. Without a number within the step, each
    # later line is compared with the line of another save and every later save differs.
    log = "log:mutations.jsonl"

    def lines(first: int, *tools: str) -> dict[Address, Any]:
        return {Address(log, "line", (first + number,)): (json.dumps({"tool": tool}).encode(),) for number, tool in enumerate(tools)}

    def after(last: str) -> list[set[str]]:
        twins = _twins({"changed": lines(9, "a")}, {"changed": lines(9, "a", "a")}, {**COLUMNS, (log, "line"): ("line",)})
        for twin, first, tool in zip(twins, (10, 11), ("b", last), strict=True):
            twin["steps"].append({**twin["steps"][0], "at": ("edit_note/one", 1), "changed": lines(first, tool), "claims": False})
        return [{diff.cls.rpartition("/")[2].partition(".")[0] for diff in step.diffs if diff.cls.startswith("log:")}
                for step in score("open", *twins, "served").steps[1:]]

    assert after("b") == [{"line:extra"}, set()]
    assert after("c") == [{"line:extra"}, {"line"}]


@pytest.mark.parametrize("found", [(False, True), (True, False)])
def test_a_reader_in_the_background_decides_which_title_index_is_behind_after_a_commit(found: tuple[bool, bool]) -> None:
    # The due list can build the index of either twin between two steps. Without this a run accuses a save by chance. A twin
    # that is behind after a step that stored nothing has lost its index, and one that calls an old map current is wrong.
    def after(changed: dict[Any, Any], withdrawn: bool = False, titles: tuple[str, ...] | None = None) -> set[str]:
        twins = _twins(*({"changed": changed, "claims": bool(changed), "titles_withdrawn": withdrawn} for _ in range(2)))
        for twin, behind, path in zip(twins, found, titles or (None, None), strict=True):
            twin["steps"].append({**twin["steps"][0], "at": ("edit_note/one", 1), "changed": {}, "claims": False, "titles_behind": behind,
                                  "titles_withdrawn": False, "titles": path and {"low water": (path,)}})
        return {diff.cls for diff in score("open", *twins, "served").steps[-1].diffs}

    assert after(SAVE) == after({}, withdrawn=True) == after(SAVE, titles=("Notes/Tides", "Notes/Tides")) == set()
    assert after({}) == {"title_index:behind"}
    assert after(SAVE, titles=("Notes/Tides", "Notes/Other")) == {"title_index:targets"}


@pytest.fixture
def advised(monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[str]]:
    """`advise_as_the_engine` for one test: what it replaces for the rest of a twin's process is put back."""
    from evermatter import records, write_advice
    from evermatter.collection_store import related_pages

    def begin() -> list[str]:
        for owner, name in ((records, "_due_state_carrier"), (records, "_capture_sweep_carrier"),
                            (records._RecurrenceAdvice, "due"), (related_pages.RelatedPages, "notes"),
                            (write_advice.Run, "_advice_inside")):
            monkeypatch.setattr(owner, name, getattr(owner, name))
        return advise_as_the_engine()

    return begin


def test_the_advice_of_a_row_is_worked_out_and_named_and_the_answer_holds_the_reminder_alone(
    monkeypatch: pytest.MonkeyPatch, advised: Callable[[], list[str]],
) -> None:
    # Python's advice beside a row would be a difference of every save. Left out without its name, an engine that never
    # gives it would look complete.
    from evermatter import records, save_door
    from evermatter.collection_store import related_pages

    marked: list[Any] = []
    monkeypatch.setattr(save_door, "_defer", lambda _root, advice: marked.append(advice.ref))
    monkeypatch.setattr(records, "_structured_reference", lambda _manifest, key: f"the row {key}")
    monkeypatch.setattr(records, "_due_state_carrier", lambda *_row, **_said: {"open": 1})
    monkeypatch.setattr(records, "_capture_sweep_carrier", lambda *_row, **_said: {"writes": 3})
    monkeypatch.setattr(records._RecurrenceAdvice, "due", lambda _this: {"recurrence": {"every": "week"}})
    monkeypatch.setattr(related_pages.RelatedPages, "notes", lambda _this, _created=None: {"related_pages": [PAGE]})
    left_out = advised()
    assert records._due_state_carrier(Path(), None, path=PAGE, key="a", values={}) is None
    assert records._capture_sweep_carrier(Path(), None, key="a") == {"writes": 3}
    assert records._RecurrenceAdvice(None).due() == {}  # type: ignore[arg-type]
    assert related_pages.RelatedPages(SimpleNamespace(root=Path(), _operation=SimpleNamespace(allows_file=None)), None).notes() == {}
    assert (left_out, marked) == (["due_state", "recurrence", "related_pages"], ["the row a"])


def test_advice_that_the_engine_leaves_out_still_stores_what_python_stores(
    monkeypatch: pytest.MonkeyPatch, advised: Callable[[], list[str]],
) -> None:
    # A reference that skips the advice whole also skips the question that a created page is asked once, and then the
    # engine's save, which never records that question, looks equal.
    from evermatter import semantic_writes, write_advice

    asked: list[str] = []

    def inside(_advice: Any) -> dict[str, Any]:
        asked.append(PAGE)
        return {"structure_suggestion": {"question": "whose"}, "capture_scope": None, "records_routing": {"to": "Log"}}

    monkeypatch.setattr(semantic_writes._PageAdvice, "inside", inside)
    left_out = advised()
    advice = semantic_writes._PageAdvice(Path(), None, None, None, None, None, created=True)
    run = write_advice.Run(write_advice.Collector(Path()), {})
    assert run._advice_inside(advice) == {"records_routing": {"to": "Log"}}
    assert (asked, left_out, run.inside_skipped) == ([PAGE], ["structure_suggestion"], True)


def test_left_out_advice_is_named_beside_the_matches() -> None:
    # Counted as equal it would say that the engine advises as Python does; as different it would hide the real ones.
    python = {"advice_left_out": ["structure_suggestion"]}
    made, handed_back = (_board(python, {"python_made": why}) for why in (None, "args_unported"))
    assert (made["matched"], made["different"]) == (1, 0)
    assert made["advice_left_out"] == {"structure_suggestion": ["edit_note/one#0"]}
    assert "| structure_suggestion | edit_note/one#0 |" in report.markdown(made)
    assert handed_back["advice_left_out"] == {}


def test_what_the_core_need_not_write_is_still_asked_of_a_save_that_it_handed_back() -> None:
    # A save of the core need not read a changed registry into the index. A door that drops that look on the way back to
    # Python leaves the index with the old one.
    owed = Address("state:.working-set.sqlite", "meta", ("semantic_language_version",))
    columns = {**COLUMNS, (owed.sink, owed.table): ("key", "value")}
    python, candidate = ({"changed": {**SAVE, owed: (*owed.key, version)}} for version in ("b2", "a1"))
    classes = {why: set(_board(python, candidate | {"python_made": why}, columns)["classes"]) for why in (None, "args_unported")}
    assert classes == {None: set(), "args_unported": {"state:.working-set.sqlite/meta.value:value"}}


@pytest.mark.parametrize("why", [None, "args_unported"])
@pytest.mark.parametrize("part", ["item", "count"])
def test_a_list_of_due_items_that_only_one_save_refreshed_is_a_difference(part: str, why: str | None) -> None:
    # Both saves refresh the list for the page of a kept file, and count that save once. The core's save can write the list
    # before the count goes up, so the list's copy of the count may differ there. The count has a file of its own.
    listed = Address("state", "file", (".due-state.json",))
    columns = {**COLUMNS, (listed.sink, listed.table): ("bytes",)}

    def held(is_new: bool) -> tuple[bytes]:
        items = {"Evidence/harbor/logs/wicks.txt.md": {"pending": []}} if is_new and part == "item" else {}
        writes = 9 + (is_new and part == "count")
        return (json.dumps({"categories": {"unprocessed_source": items}, "emission": {"writes": writes}}).encode(),)

    python, candidate = ({"changed": {**SAVE, listed: held(is_new)}} for is_new in (False, True))
    assert bool(_board(python, candidate | {"python_made": why}, columns)["classes"]) == (part == "item" or why is not None)


@pytest.mark.parametrize(("signature", "found"), [
    ("a1|8:588", set()), ("b2|8:588", {"source_signature.manifest:value"}), ("a1|8:589", {"source_signature.size:value"}),
])
def test_only_the_time_of_a_collection_page_may_differ_in_the_catalogue(signature: str, found: set[str]) -> None:
    # A catalogue that keeps an older manifest serves the collection as it was before the save.
    entry = Address("state:.context-catalogue.sqlite", "entries", ("Records/Log/_collection.md",))
    columns = {**COLUMNS, (entry.sink, entry.table): ("entry_id", "source_signature", "entry_digest")}
    python, candidate = ({"changed": {**SAVE, entry: (*entry.key, signed, digest)}}
                         for signed, digest in (("a1|7:588", "c3"), (signature, "d4")))
    assert set(_board(python, candidate, columns)["classes"]) == {f"{entry.sink}/{entry.table}.{name}" for name in found}


@pytest.mark.parametrize("candidate", ["python", "served"])
def test_only_filesystem_inode_and_change_time_are_drawn_in_artifact_roles(candidate: str) -> None:
    page = Address("state:.artifact-role-state.sqlite", "rows", ("pages", "Records/Log/_collection.md"))
    columns = {(page.sink, page.table): ("section", "key", "payload")}

    def compare_roles(left: list[int], right: list[int], changed: bool = False) -> compare.Verdict:
        twins = [compare.Twin(columns, {}, declared=entries(candidate)) for _ in range(2)]
        rows = [{page: (*page.key, json.dumps({"generation": gen, "seen": seen}, separators=(",", ":")))}
                for gen, seen in ((left, False), (right, changed))]
        return compare.opened(*twins, *rows)

    first, second = [2, 3, 5, 7, 11], [2, 13, 5, 7, 17]
    result = compare_roles(first, second)
    assert not result.diffs and sum(result.declared.values()) == 2
    assert compare_roles(first, second, changed=True).diffs
    for index in (0, 2, 3):
        altered = second.copy()
        altered[index] += 1
        assert compare_roles(first, altered).diffs
    # In a store generation the second number is the size.
    assert compare_roles(first[:3], second[:3]).diffs


def test_the_same_save_has_no_difference_though_the_revision_token_is_random() -> None:
    assert _judged({**SAVE, TOKEN: ("revision_token", "c")}) == {}


@pytest.mark.parametrize(("after", "last"), [("one", ["ab" * 16]), ("another", [])], ids=["a kept page", "a changed page"])
def test_the_engine_gets_the_id_that_only_the_reply_names(after: str, last: list[str]) -> None:
    """Catches a page that keeps its text while its relations change, whose token differs by an id that no row holds. The id
    of a changed page stands in its history entry, so one that is missing there stays a difference."""
    said = {"transition_id": "-".join(("ab" * 4, *["ab" * 2] * 3, "ab" * 6)), "before_hash": "one", "after_hash": after}
    token = base64.urlsafe_b64encode(json.dumps(said).encode()).decode().rstrip("=")
    step = {"mints": [("relationships.add", "cd" * 16)], "changed": {
        Address(STORE, "store_relationship_history", (1,)): ("cd" * 12,),
        Address(STORE, "store_meta", ("invented.reply",)): (pickle.dumps({"transition_token": token}),)}}
    assert stored_ids(step) == ["cd" * 16, *last]


def test_a_random_identity_is_not_opened_as_a_pickled_reply() -> None:
    # The run would end without a result, once in many, at an identity that begins as a pickle does.
    identity = b"\x80:" + bytes(14)
    values = {"transition_id": identity, "result": pickle.dumps({"outcome": "committed"})}
    assert taken_apart(values, is_file=False) == {"transition_id": identity, "result.outcome": "committed"}


def test_an_index_row_is_read_by_its_key_and_not_by_a_scan() -> None:
    """Defect: each changed full-text row was looked up by a read of the whole index, on both sides of each save."""
    asked: list[str] = []
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE semantic_units(id TEXT PRIMARY KEY, body TEXT)")
        conn.execute("CREATE VIRTUAL TABLE unit_fts USING fts5(body)")
        conn.executemany("INSERT INTO semantic_units VALUES (?, ?)", [("one", "first"), ("two", "second")])
        conn.executemany("INSERT INTO unit_fts(rowid, body) VALUES (?, ?)", [(1, "first"), (2, "second")])
        conn.set_trace_callback(asked.append)
        rows, _ = stored_rows.read(conn, STORE, {"unit_fts": [(2,)]})
        conn.set_trace_callback(None)
        (query,) = [text for text in asked if 'FROM "unit_fts"' in text]
        plan = [step[3] for step in conn.execute(f"EXPLAIN QUERY PLAN {query}")]
    assert rows == {Address(STORE, "unit_fts", ("two",)): ("second",)}
    assert plan[0].endswith("INDEX 0:="), plan


def test_a_revision_token_that_did_not_move_is_a_difference() -> None:
    # A cached reader would keep serving the page as it was before the save.
    assert _judged(_without(TOKEN)).keys() == {"store_meta.value:value"}


@pytest.mark.parametrize(("earlier", "found"), [(None, []), ("8:1", ["projection_state.stat_identity:value"])])
def test_a_file_identity_may_come_a_turn_late_but_not_move_in_one_twin_alone(earlier: str | None, found: list[str]) -> None:
    # The store thread's turn ends by time, so it can leave the last file without its identity until the next step. A save
    # that writes a file again where Python leaves it alone moves an identity that was there.
    view = Address(STORE, "projection_state", ("Records/Tides.md",))
    columns = {(STORE, "projection_state"): ("path", "stat_identity")}
    python, candidate = (compare.Twin(columns, {}) for _ in range(2))
    compare.opened(python, candidate, {view: (*view.key, "8:7")}, {view: (*view.key, earlier)})
    told = {"reply": {}, "error": False, "claims": False}
    verdict = compare.judge(python, candidate, {**told, "changed": {}}, {**told, "changed": {view: (*view.key, "8:9")}})
    assert [diff.cls for diff in verdict.diffs] == found


@pytest.mark.parametrize("candidate", ["python", "served"])
@pytest.mark.parametrize(("moved", "found"), [
    ({"ab.txt": b"33"}, []), ({}, ["lease.bytes:value"]), ({"ab.txt": b"33", "cd.txt": b"44"}, ["lease:extra"]),
])
def test_the_token_of_the_private_names_may_be_another_but_moves_in_both_twins(
    candidate: str, moved: dict[str, bytes], found: list[str],
) -> None:
    # The token is random, and Python draws it once more where its view writer takes one more turn. A reader that keeps the
    # private names asks whether it moved, so a save that leaves it alone hides the new names from that reader.
    def at(name: str) -> Address:
        return Address("lease", "file", (f"reserved-identity-generations/{name}",))

    held = entries(candidate)
    twins = [compare.Twin({("lease", "file"): ("bytes",)}, {}, declared=held) for _ in range(2)]
    compare.opened(*twins, *({at("ab.txt"): (b"11",)} for _ in twins))
    told = {"reply": {}, "error": False, "claims": False}
    verdict = compare.judge(*twins, {**told, "changed": {at("ab.txt"): (b"22",)}},
                            {**told, "changed": {at(name): (token,) for name, token in moved.items()}})
    assert [diff.cls for diff in verdict.diffs] == found


@pytest.mark.parametrize(("candidate", "python_at", "candidate_at", "found"), [
    ("served", "7", "9", []), ("served", "9", "7", ["state.bytes.audit:value"]), ("python", "7", "9", ["state.bytes.audit:value"]),
])
def test_the_due_list_may_have_read_further_after_a_save_of_the_core_but_never_less(
    candidate: str, python_at: str, candidate_at: str, found: list[str],
) -> None:
    # A list that is behind has not read the pages of a save, so something due in them would be missing from it.
    at = Address("state", "file", (".due-state-covered.json",))
    twins = [compare.Twin({("state", "file"): ("bytes.audit",)}, {}, declared=entries(candidate)) for _ in range(2)]
    compare.opened(*twins, *({at: ("5",)} for _ in twins))
    told = {"reply": {}, "error": False, "claims": False}
    verdict = compare.judge(*twins, *({**told, "changed": {at: (value,)}} for value in (python_at, candidate_at)))
    assert [diff.cls for diff in verdict.diffs] == found


def test_an_earlier_page_that_no_history_entry_keeps_is_lost() -> None:
    entry, audit = _page(HISTORY, KEPT, 2)[0], _audit(HISTORY, KEPT, 2)[0]
    found = _judged(_without(entry, audit))
    assert "it was high" in found["lost"]


def test_a_shortened_log_is_lost_though_its_hash_and_audit_row_agree() -> None:
    short = b"- second\n"
    found = _judged({**SAVE, **dict([_page(LOG, short, 2), _audit(LOG, short, 2)])})
    assert "- first" in found["lost"]


def test_a_reply_that_says_saved_over_an_unchanged_store_is_unproved() -> None:
    assert "the reply says saved" in _judged({})["unproved"]


def test_a_repeat_is_proved_only_by_a_page_that_the_store_holds() -> None:
    # A repeated save changes nothing, and a core that lost the first one would answer the same way.
    assert "unproved" not in _judged({}, {"path": PAGE, "idempotent": True})
    assert "the reply says saved" in _judged({}, {"path": "Insights/Gone page.md", "idempotent": True})["unproved"]


def test_a_link_that_leaves_the_page_alone_is_proved_by_the_page_that_has_it() -> None:
    link = {Address(STORE, "store_relationships", ("a",)): ("a", "unit"),
            Address(STORE, "store_unit_ids", ("unit",)): ("unit", PAGE),
            Address(STORE, "store_relationship_history", ("a", 2, "add")): ("a", 2, "add")}
    for reply, proved in (({"path": PAGE}, True), ({"path": "Insights/Other page.md"}, False)):
        assert ("the reply says saved" not in _judged(link, reply).get("unproved", "")) is proved
    unsaid = {address: row for address, row in link.items() if address.table != "store_relationship_history"}
    assert "the reply says saved" in _judged(unsaid)["unproved"]


def test_a_reply_that_names_its_page_by_the_title_is_proved_by_that_page_only() -> None:
    for reply, proved in (({"title": "Tide log"}, True), ({"title": "Other page"}, False), ({"kind": "log"}, False)):
        assert ("the reply says saved" not in _judged(SAVE, reply).get("unproved", "")) is proved


def test_a_discarded_row_is_proved_only_by_the_refusal_that_is_gone() -> None:
    # The history says nothing of it, because it was never part of the collection.
    row, page = Address(STORE, "held_candidates", ("a",)), "Records/Tide log/Held/a.md"
    kept, gone = (_judged(changed, {"paths": [page]}, {row: ("a", page)}) for changed in ({}, {row: None}))
    assert "the reply says saved" in kept["unproved"]
    assert "unproved" not in gone


def test_a_changed_page_without_its_audit_row_is_unproved() -> None:
    assert "no store_audit row" in _judged(_without(_audit(PAGE, NEW, 2)[0]))["unproved"]


def test_a_page_that_has_its_text_and_revision_still_needs_no_audit_row() -> None:
    """The page that a link led to gets a new time when the link is withdrawn."""
    for body, revision, proved in ((OLD, 1, True), (OLD, 2, False), (NEW, 1, False)):
        found = _judged({**_without(PAGE_AT, _audit(PAGE, NEW, 2)[0]), **dict([_page(PAGE, body, revision)])})
        assert ("no store_audit row" not in found.get("unproved", "")) is proved


def test_a_page_that_is_gone_needs_an_audit_row_that_deletes_it() -> None:
    gone = {**SAVE, _page(PAGE, OLD, 1)[0]: None}
    assert "is gone" in _judged(gone)["unproved"]
    assert "is gone" not in _judged({**gone, **dict([_audit(PAGE, OLD, 2, "delete")])}).get("unproved", "")


def test_an_entry_that_the_save_writes_twice_is_named() -> None:
    double = b"- first\n- second\n- second\n"
    found = _judged({**SAVE, **dict([_page(LOG, double, 2), _audit(LOG, double, 2)])})
    assert "stored 2 times" in found["twice"]


NOTE = Address(STORE, "store_meta", ("note",))


def _stepped(before: tuple[Any, Any], *steps: tuple[Any, Any]) -> list[tuple[list[str], int]]:
    """For each step what the comparison says of one value: Python's and the candidate's at first, then after each step."""
    def rows(value: Any) -> dict[Address, Any]:
        return {} if value is None else {NOTE: ("note", value)}

    python, candidate = (compare.Twin(COLUMNS, {}) for _ in range(2))
    compare.opened(python, candidate, *({**OPENING, **rows(value)} for value in before))
    told, found = {"reply": {}, "error": False, "claims": False}, []
    for values in steps:
        verdict = compare.judge(python, candidate, *({**told, "changed": {NOTE: rows(value).get(NOTE)}} for value in values))
        found.append(([diff.cls for diff in verdict.diffs], verdict.carried))
    return found


@pytest.mark.parametrize(("before", "after"), [
    (("a", "b"), ("a", "b")),
    ((5, 6), (6, 7)),
    (("5", "6"), ("6", "7")),
    (("- a\n", "- b\n"), ("- a\n- new\n", "- b\n- new\n")),
    (('{"count": 5, "last": "x"}', '{"count": 6, "last": "x"}'), ('{"count": 6, "last": "y"}', '{"count": 7, "last": "y"}')),
    ((None, "b"), (None, "b")),
    (("a", None), ("a", None)),
])
def test_a_difference_from_an_earlier_step_is_not_blamed_on_this_one(before: tuple[Any, Any], after: tuple[Any, Any]) -> None:
    # Otherwise one fault fails every later step, and the report names the wrong command.
    assert _stepped(before, after) == [([], 1)]


@pytest.mark.parametrize(("before", "after", "found"), [
    (("a", "b"), ("a2", "b2"), "store_meta.value:value"),
    (("- a\n", "- b\n"), ("- a\n- new\n", "- b\n- new\n- new\n"), "store_meta.value:value"),
    (("- a\n", "- b\n"), ("- a\n- new\n", "- b\n"), "store_meta.value:value"),
    (("- a\n- c\n", "- b\n- c\n"), ("- a\n- new\n- c\n", "- b\n- c\n- new\n"), "store_meta.value:value"),
    (('{"count": 5, "last": "x"}', '{"count": 6, "last": "x"}'), ('{"count": 6, "last": "y"}', '{"count": 7, "last": "z"}'),
     "store_meta.value:value"),
    (('{"count": 5}', '{"count": 6}'), ('{"count": 6}', '{"count": 8}'), "store_meta.value:value"),
    ((None, "b"), (None, "b2"), "store_meta:extra"),
    (("a", None), ("a2", None), "store_meta:missing"),
    ((None, "b"), ("a", "b"), "store_meta.value:value"),
])
def test_a_second_fault_in_a_value_that_already_differs_is_a_difference(
    before: tuple[Any, Any], after: tuple[Any, Any], found: str,
) -> None:
    # Taken for the first one, it stays unseen until the first is repaired, and the run then calls this save equal.
    assert _stepped(before, after) == [([found], 0)]


def test_a_counter_that_each_save_moves_twice_as_far_is_a_difference_of_each_save() -> None:
    assert _stepped((5, 5), (6, 7), (7, 9), (8, 10)) == [(["store_meta.value:value"], 0)] * 2 + [([], 1)]


def test_a_log_that_already_differed_is_not_lost_again_by_the_next_save() -> None:
    # The text that this save replaces is one that Python never had, so it says nothing about this save.
    after = b"- odd\n- second\n"
    found = _judged({**SAVE, **dict([_page(LOG, after, 2), _audit(LOG, after, 2)])}, before=dict([_page(LOG, b"- odd\n", 1)]))
    # Two hashes that both move do not tell whether their texts moved the same way.
    assert found.keys() == {"store_audit.sha256:value", "store_pages.sha256:value"}


# A small store of the product's shape: rows under a surrogate number, a full-text index, and the change journal.
_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE catalogue_changes(seq INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, stamp TEXT);
CREATE TABLE pages(path TEXT PRIMARY KEY, title TEXT);
CREATE TABLE item_rows(row_id INTEGER PRIMARY KEY, collection_id TEXT, item_key TEXT, amount INTEGER);
CREATE TABLE cells(row_id INTEGER, field TEXT, value TEXT, PRIMARY KEY(row_id, field)) WITHOUT ROWID;
CREATE VIRTUAL TABLE fts USING fts5(stemmed);
INSERT INTO pages(rowid, path, title) VALUES (1, 'a.md', 'A'), (2, 'b.md', 'B');
INSERT INTO fts(rowid, stemmed) VALUES (1, 'alpha'), (2, 'beta');
INSERT INTO item_rows VALUES (1, 'c', 'k1', 5), (2, 'c', 'k2', 6);
INSERT INTO cells VALUES (1, 'f', 'one'), (2, 'f', 'two');
"""


@pytest.fixture
def copy(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault, state = tmp_path / "vault", tmp_path / "state"
    vault.mkdir()
    state.mkdir()
    (vault / "a.md").write_bytes(b"A\n")
    (vault / "b.md").write_bytes(b"B\n")
    (state / "events.jsonl").write_bytes(b'{"n": 1}\n')
    with closing(sqlite3.connect(state / "collections.sqlite")) as conn:
        conn.executescript(_SCHEMA)
    return vault, state, state / "collections.sqlite"


def _writer(store: Path, watch: Watch) -> sqlite3.Connection:
    conn = sqlite3.connect(store, isolation_level=None)
    conn.execute("PRAGMA recursive_triggers=ON")
    watch.attach(conn)
    return conn


def _save(conn: sqlite3.Connection, vault: Path, state: Path) -> None:
    conn.executescript("""
        BEGIN IMMEDIATE;
        INSERT OR REPLACE INTO pages(path, title) VALUES ('a.md', 'A2');
        DELETE FROM fts WHERE rowid = 1;
        INSERT INTO fts(rowid, stemmed) SELECT rowid, 'gamma' FROM pages WHERE path = 'a.md';
        UPDATE cells SET value = 'three' WHERE row_id = 2;
        DELETE FROM item_rows WHERE row_id = 1;
        DELETE FROM cells WHERE row_id = 1;
        INSERT INTO catalogue_changes(path, stamp) VALUES ('a.md', 'random');
        INSERT INTO pages(path, title) VALUES (char(0) || 'path:it''s', 'a key that begins with NUL');
        CREATE TABLE typed(name TEXT PRIMARY KEY);
        INSERT INTO typed VALUES ('made by this save');
        COMMIT;
    """)
    (vault / "a.md").write_bytes(b"A2\n")
    (vault / "b.md").unlink()
    (vault / "folder").mkdir()
    (vault / "folder" / "c.md").write_bytes(b"C\n")
    with (state / "events.jsonl").open("ab") as stream:
        stream.write(b'{"n": 2}\n')


@pytest.mark.parametrize("watched", [True, False])
def test_the_capture_reads_what_a_whole_image_reads_and_the_undo_returns_every_byte(
    copy: tuple[Path, Path, Path], tmp_path: Path, watched: bool,
) -> None:
    """Also of a connection that nobody watches, as the engine's is: then the store itself notes the keys."""
    vault, state, store = copy
    if not watched:
        note(store)
    was = {path: path.read_bytes() for root in (vault, state) for path in root.rglob("*") if path.is_file()}
    keep, watch = tmp_path / "kept", Watch()
    undo = Undo([vault, state], store, keep)
    places = {"vault": vault, "state": state}
    with undo.blocked(), closing(_writer(store, watch)) as ours, closing(sqlite3.connect(store, isolation_level=None)) as theirs:
        for pragma in ("wal_autocheckpoint=0", "recursive_triggers=ON"):
            theirs.execute(f"PRAGMA {pragma}")
        conn = ours if watched else theirs
        whole = Whole(Camera(places, store))
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        so_far = Recorded(Camera(places, store))
        captured.ready()
        _save(conn, vault, state)
        assert bool(watch.keys()) == watched
        seen = captured.look()
        assert seen == whole.look()
        assert so_far.add(seen, captured.before) == (seen, [])
        assert {address.table for address in seen} >= {"pages", "fts", "cells", "item_rows", "typed", "file", "line"}
        assert seen[Address(STORE, "cells", ("c/k2", "f"))] == ("c/k2", "f", "three")
        assert Address(STORE, "pages", ("\0path:it's",)) in seen
        # The table that the last save made has no trigger yet.
        captured.ready()
        conn.execute("INSERT INTO typed VALUES ('made by the next save')")
        seen = captured.look()
        assert seen == whole.look() != {}
        assert (so_far.add(seen, captured.before)[1], so_far.end()) == ([], [])
        # What the product does when it closes or settles: with the reader held, nothing reaches the main file.
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
        captured.close()
    undo()
    undo.prove()
    assert {path: path.read_bytes() for root in (vault, state) for path in root.rglob("*") if path.is_file()} == was
    assert not (vault / "folder").exists()


def test_a_row_whose_owner_gets_another_name_is_read_though_nothing_touched_it(
    copy: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """The names of a page stand under the page, so a page that goes to the bin takes each of them to another address."""
    vault, state, store = copy
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    with closing(_writer(store, watch)) as conn:
        whole, checked = Whole(Camera(places, store)), Recorded(Camera(places, store))
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        captured.ready()
        conn.execute("UPDATE item_rows SET item_key = 'k9' WHERE row_id = 2")
        seen = captured.look()
        assert seen == whole.look()
        assert (seen[Address(STORE, "cells", ("c/k2", "f"))], seen[Address(STORE, "cells", ("c/k9", "f"))]) == (
            None, ("c/k9", "f", "two"))
        assert (checked.add(seen, captured.before)[1], checked.end()) == ([], [])


def test_a_text_that_stands_while_its_entry_changes_is_read_under_the_new_name(
    copy: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """A full-text row is named by all of its entry's columns where the entry has no key, and one of them is the page's hash.
    A core that writes only what differs leaves the text alone, and the capture once kept it under the old name."""
    vault, state, store = copy
    with closing(sqlite3.connect(store)) as conn:
        conn.executescript("""CREATE TABLE semantic_units(parent_path TEXT, hash TEXT);
            CREATE VIRTUAL TABLE unit_fts USING fts5(stemmed);
            INSERT INTO semantic_units VALUES ('a.md', 'one'), ('b.md', 'one');
            INSERT INTO unit_fts(rowid, stemmed) VALUES (1, 'tide'), (2, 'pier');""")
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    with closing(_writer(store, watch)) as conn:
        whole, checked = Whole(Camera(places, store)), Recorded(Camera(places, store))
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        captured.ready()
        conn.execute("UPDATE semantic_units SET hash = 'two' WHERE parent_path = 'a.md'")
        seen = captured.look()
        assert seen == whole.look()
        texts = {address.key: row for address, row in seen.items() if address.table == "unit_fts"}
        assert texts == {("a.md", "one"): None, ("a.md", "two"): ("tide",)}
        assert (checked.add(seen, captured.before)[1], checked.end()) == ([], [])


def test_a_change_between_two_steps_is_read_with_the_second_of_them(copy: tuple[Path, Path, Path], tmp_path: Path) -> None:
    """The store's own thread writes when it finds the time, also after a step was read and before the next one began.
    The capture once began each step anew, lost such a row, and the run then proved nothing."""
    vault, state, store = copy
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    pages = {name: Address(STORE, "pages", (name,)) for name in ("a.md", "b.md")}
    with closing(_writer(store, watch)) as conn:
        whole = Whole(Camera(places, store))
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        checked = Recorded(Camera(places, store))

        def step(**titles: str) -> dict[Address, Any]:
            captured.ready()
            for name, title in titles.items():
                conn.execute("UPDATE pages SET title = ? WHERE path = ?", (title, f"{name}.md"))
            moved = captured.look()
            assert moved == whole.look()
            assert checked.add(moved, captured.before)[1] == []
            return moved

        assert set(step(a="A2")) >= {pages["a.md"]}
        conn.execute("UPDATE pages SET title = 'between two steps' WHERE path = 'b.md'")
        moved = step(a="A3")
        assert moved[pages["b.md"]] == ("b.md", "between two steps") and captured.opening[pages["b.md"]] == ("b.md", "B")
        conn.execute("UPDATE pages SET title = 'after the last step' WHERE path = 'b.md'")
        assert step() == {pages["b.md"]: ("b.md", "after the last step")}
        assert checked.end() == []
        captured.close()


def test_a_key_that_is_reported_while_a_step_is_read_is_read_with_the_next_one(
    copy: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """A writer reports the key of a row before it commits the row. The look that takes the key may have opened its
    snapshot before the commit, so it sees nothing at that key, and the next look has to ask for it again."""
    vault, state, store = copy
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    page = Address(STORE, "pages", ("b.md",))
    with closing(_writer(store, watch)) as conn:
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        captured.ready()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE pages SET title = 'not committed yet' WHERE path = 'b.md'")
        assert page not in captured.look()
        conn.execute("COMMIT")
        assert captured.look()[page] == ("b.md", "not committed yet")
        captured.close()


def test_a_change_that_no_look_saw_is_named_at_the_next_one_of_its_row_or_at_the_end(
    copy: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """A row that the capture misses is one that a run on a real store calls equal. The line of a missed row says what
    it is and which of its values moved, and nothing of what it holds."""
    vault, state, store = copy
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    pages = {name: Address(STORE, "pages", (name,)) for name in ("a.md", "b.md")}
    with closing(_writer(store, watch)) as conn:
        camera = Camera(places, store)
        captured = Captured(camera, store, watch, kept_copy(keep, [vault, state]))
        checked, bare = Recorded(Camera(places, store)), Recorded()

        def rename(name: str, title: str) -> None:
            conn.execute("UPDATE pages SET title = ? WHERE path = ?", (title, name))

        def missed(title: str | None) -> list[list[Address]]:
            captured.ready()
            if title:
                rename("a.md", title)
                (vault / "a.md").write_text(title, encoding="utf-8")
            moved = captured.look()
            assert not title or pages["a.md"] in moved and Address("vault", "file", ("a.md",)) in moved
            return [record.add(moved, captured.before)[1] for record in (checked, bare)]

        assert missed("A2") == [[], []] == [checked.end(), bare.end()]
        assert missed(None) == [[], []]  # no key is left that a look has still to ask for again
        for name in pages:
            rename(name, "between two looks")
        watch.clear()  # as if no trigger had reported them
        assert missed(None) == [[], []]
        assert missed("the third title") == [[pages["a.md"]], [pages["a.md"]]]
        assert checked.apart(pages["a.md"], camera.columns) == bare.apart(pages["a.md"], camera.columns) == "a row, whose title moved"
        assert checked.end() == [pages["b.md"]]
        assert checked.apart(pages["b.md"], camera.columns) == "a row, whose title moved"
        captured.close()


def test_a_missed_row_is_named_by_its_kind_and_by_the_values_that_moved() -> None:
    at = Address(STORE, "projection_state", ("Records/tides/_history/1.md",))
    columns = {(STORE, "projection_state"): ("path", "kind", "state", "digest")}
    record = Recorded()
    assert record.add({at: (at.key[0], "history", "pending", "one")}, {})[1] == []
    assert record.add({at: (at.key[0], "history", "current", "three")}, {at: (at.key[0], "history", "current", "two")})[1] == [at]
    assert record.apart(at, columns) == "a row of the kind history, whose state, digest moved"
    assert record.add({at: None}, {})[1] == [at]
    assert record.apart(at, columns) == "a row of the kind history, which was recorded and not found"


@pytest.mark.parametrize("opening", ["opening.md", "first.md"], ids=["new_to_the_journal", "in_the_opening_journal"])
@pytest.mark.parametrize("is_cut", [False, True])
def test_a_path_that_the_full_journal_dropped_is_not_missed_and_one_of_a_whole_journal_is(
    copy: tuple[Path, Path, Path], tmp_path: Path, is_cut: bool, opening: str,
) -> None:
    """The journal keeps its newest rows alone, so in a long run the paths of the first steps are no longer in it."""
    vault, state, store = copy
    with closing(sqlite3.connect(store)) as conn:
        conn.executescript(f"INSERT INTO catalogue_changes(path) VALUES ('{opening}');")
    record = Recorded(Camera({"vault": vault, "state": state}, store))
    first, last = (Address(STORE, "catalogue_changes", (name,)) for name in ("first.md", "last.md"))
    record.add({first: (1,), last: (2,)}, {})
    with closing(sqlite3.connect(store)) as conn, conn:
        # What stays of the journal at the end: with ``is_cut`` the row of the first step was written and dropped.
        conn.executemany("INSERT INTO catalogue_changes(path) VALUES (?)", [("first.md",), ("last.md",)] if is_cut else [("last.md",)])
        if is_cut:
            conn.execute("DELETE FROM catalogue_changes WHERE seq < (SELECT max(seq) FROM catalogue_changes)")
    assert record.end() == ([] if is_cut else [first])


@pytest.mark.parametrize(("other", "found"), [("b" * 32, []), ("short", ["store_audit.from_path:value"])])
def test_the_random_name_under_which_a_file_waits_is_no_difference(other: str, found: list[str]) -> None:
    """A save that found the boundary busy is tried again, and draws another name. Any other name is a difference."""
    at, columns = Address(STORE, "store_audit", (1,)), {**COLUMNS, (STORE, "store_audit"): ("seq", "from_path")}
    ours, theirs = ({at: (1, f"_trash/2030-01-01/.exomem-pending-{name}")} for name in ("a" * 32, other))
    python, candidate = (compare.Twin(columns, {}) for _ in range(2))
    assert [diff.cls for diff in compare.opened(python, candidate, ours, theirs).diffs] == found


@pytest.mark.parametrize(("folder", "root"), [("Shed/Notes/Insights", "Shed/"), ("Insights", "")])
def test_the_draws_find_the_notes_of_both_layouts(folder: str, root: str) -> None:
    """A run on a vault in the root layout ended before its first case."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("CREATE TABLE identities(path TEXT, status TEXT);")
        conn.executemany("INSERT INTO identities VALUES (?, 'valid')", [
            (f"{folder}/Knot.md",), (f"{root}Sources/Letter.md",), (f"{root}Records/Ropes/_collection.md",)])
        assert drawn._notes(conn) == (root, f"{root}Notes/" if root else "", [f"{folder}/Knot.md"])  # noqa: SLF001


def test_a_row_that_a_timer_writes_by_itself_is_never_called_missed_and_one_of_the_core_is(
    copy: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    """The store's own thread says between two saves how far the write-ahead log has grown. A run that called this a
    missed change would fail on each store that is large enough."""
    vault, state, store = copy
    log, claim = (Address(STORE, "store_meta", (key,)) for key in ("vault_store_wal", "core.outcome.0"))
    with closing(sqlite3.connect(store)) as conn:
        conn.executescript("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;"
                           "INSERT INTO store_meta VALUES ('vault_store_wal', 'one'), ('core.outcome.0', 'one');")
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    with closing(_writer(store, watch)) as conn:
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        record = Recorded(Camera(places, store))
        conn.execute("UPDATE store_meta SET value = 'between two looks'")
        assert record.end() == [claim]
        captured.ready()
        conn.execute("UPDATE store_meta SET value = 'three'")
        moved = captured.look()
        assert {log, claim} <= set(moved)
        assert record.add(moved, captured.before)[1] == [claim]


def test_a_database_beside_the_store_is_read_by_table_as_a_whole_image_reads_it(tmp_path: Path) -> None:
    file = tmp_path / ".working-set.sqlite"
    with closing(sqlite3.connect(file)) as conn:
        conn.executescript("""
            CREATE TABLE kept(place INTEGER, key TEXT, value BLOB, PRIMARY KEY(key, place)) WITHOUT ROWID;
            CREATE TABLE empty_keys(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE keyless(value TEXT);
            CREATE TABLE counted(id INTEGER PRIMARY KEY, value TEXT, twice TEXT AS (value || value));
            CREATE VIRTUAL TABLE words USING fts5(line);
            CREATE TABLE catalogue_changes(seq INTEGER PRIMARY KEY, path TEXT);
            INSERT INTO kept VALUES (2, 'a', x'00ff'), (1, 'a', 'text');
            INSERT INTO empty_keys VALUES (NULL, 'one'), (NULL, 'two'), ('c', 'three');
            INSERT INTO keyless VALUES ('same'), ('same');
            INSERT INTO counted(value) VALUES ('x'), (NULL);
            INSERT INTO words VALUES ('alpha beta');
            INSERT INTO catalogue_changes VALUES (1, 'a.md');
        """)
    whole, by_table = (Camera({"state": tmp_path}, tmp_path / "collections.sqlite") for _ in range(2))
    rows = whole.file("state:.working-set.sqlite", file)
    assert {Address(*table, key): row for table, held in by_table.by_table("state:.working-set.sqlite", file).items()
            for key, row in held.items()} == rows
    assert by_table.columns == whole.columns and len(rows) == 10


def test_a_long_value_is_recorded_by_its_new_bytes_alone() -> None:
    """A real store has state files of many megabytes, and a save changes an entry of one."""
    at, drawn = Address("state", "file", ("due.json",)), b"\x01\n}\n}\x02" + bytes(range(20, 30))
    old = json.dumps({f"note-{number}": {"due": number, "words": "harbor " * 9} for number in range(2000)}).encode()
    new = old.replace(b'"due": 1000', b'"due": "' + drawn.hex().encode() + b'"').replace(b'"note-7"', drawn) + b" "
    moved = told({at: (new,)}, {at: (old,)})
    assert len(pickle.dumps(moved)) < 2000 < len(old) / 50
    # The run finds what a step drew at random by looking for it in the new bytes.
    assert drawn in new_bytes(moved.values()) and drawn.hex().encode() in new_bytes(moved.values())
    twin = compare.Twin({("state", "file"): ("bytes",)}, {at: (old,)})
    twin.advance(moved)
    assert twin.rows == {at: (new,)}
    with pytest.raises(ValueError, match="another one"):
        twin.advance(moved)
    assert told({at: ("short",), PAGE_AT: None}, {at: (old,), PAGE_AT: ("x",)}) == {at: ("short",), PAGE_AT: None}


def test_what_one_twin_stored_in_a_step_of_its_own_is_there_before_its_next_one() -> None:
    # One twin refuses what a later step of a drawn case goes on from. The other one's next change is told by that step's.
    at, texts = Address("state", "file", ("notes.txt",)), [(b"- one line\n" * 1000 + b"- %d\n" % number,) for number in range(3)]
    reference, candidate = twins = _twins({}, {}, {**COLUMNS, ("state", "file"): ("bytes",)})
    for twin in twins:
        twin.update(real=True, opening={**OPENING, at: texts[0]})
    for twin, steps in ((reference, [(1, 0, 1), (2, 1, 2)]), (candidate, [(2, 0, 2)])):
        twin["steps"] += [{**twin["steps"][0], "at": ("edit_note/one", number), "claims": False,
                           "changed": told({at: texts[new]}, {at: texts[old]})} for number, old, new in steps]
    run = score("open", *twins, "served")
    assert [(step.at.step, step.diffs) for step in run.steps] == [(0, []), (0, []), (2, [])]


@pytest.mark.parametrize(("name", "after", "found"), [
    (".due-state-covered.json", b'{"audit": 7}', []),
    (".due-state-covered.json", b'{"audit": 3}', ["state.bytes.audit:value"]),
    ("notes.json", b'{"audit": 7}', ["state.bytes.audit:value"]),
    ("notes.json", None, ["state:missing"]),
])
def test_a_file_that_only_the_candidate_changes_is_held_to_what_is_declared_of_it(
    name: str, after: bytes | None, found: list[str],
) -> None:
    """A captured run tells the opening of the rows that it touched. A file that Python left alone was then not there for the
    comparison, so a declared field of it was a difference in every step, and each of them hid what really differed."""
    at = Address("state", "file", (name,))
    columns = {**COLUMNS, ("state", "file"): ("bytes",)}
    reference, candidate = _twins({}, {"changed": {**SAVE, at: after and (after,)}}, columns)
    # A table that only one twin read has its columns there alone.
    reference["columns"] = COLUMNS
    for twin in (reference, candidate):
        twin["opening_of_the_touched"] = True
    candidate["opening"] = {**OPENING, at: (b'{"audit": 5}',)}
    run = score("open", reference, candidate, "served")
    assert [(step.command, [diff.cls for diff in step.diffs]) for step in run.steps] == [("opening", []), ("edit_note", found)]


def test_a_row_that_a_step_made_is_none_that_the_run_found(copy: tuple[Path, Path, Path], tmp_path: Path) -> None:
    """Its next change named it as a row of the vault that both twins were copied from."""
    vault, state, store = copy
    keep, watch, places = tmp_path / "kept", Watch(), {"vault": vault, "state": state}
    Undo([vault, state], store, keep)
    old, new = (Address(STORE, "pages", (name,)) for name in ("a.md", "made.md"))
    with closing(_writer(store, watch)) as conn:
        captured = Captured(Camera(places, store), store, watch, kept_copy(keep, [vault, state]))
        for change in ("INSERT INTO pages(path, title) VALUES ('made.md', 'M')", "UPDATE pages SET title = 'N'",
                       "UPDATE pages SET title = 'O'"):
            captured.ready()
            conn.execute(change)
            captured.look()
    assert old in captured.opening
    assert new not in captured.opening


def test_the_store_notes_nothing_of_a_watched_connection(copy: tuple[Path, Path, Path]) -> None:
    """The product counts the rows that its own connection changed, and a note is one more."""
    vault, state, store = copy
    note(store)
    with closing(_writer(store, Watch())) as conn:
        before = conn.total_changes
        conn.execute("UPDATE pages SET title = 'Z' WHERE path = 'a.md'")
        assert conn.total_changes == before + 1
        assert conn.execute(f"SELECT count(*) FROM {NOTED}").fetchone() == (0,)


def test_a_save_that_reached_the_main_file_spends_the_copy(copy: tuple[Path, Path, Path], tmp_path: Path) -> None:
    # Dropping the log would then leave half a save behind, and the next twin would start from it.
    vault, state, store = copy
    undo = Undo([vault, state], store, tmp_path / "kept")
    with closing(_writer(store, Watch())) as conn:
        conn.execute("UPDATE pages SET title = 'Z'")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    with pytest.raises(CopySpent, match="take a new copy"):
        undo()


def test_two_stores_that_number_their_rows_in_another_order_read_the_same(tmp_path: Path) -> None:
    images = []
    for order in (("k1", "k2"), ("k2", "k1")):
        store = tmp_path / order[0] / "store.sqlite"
        store.parent.mkdir()
        with closing(sqlite3.connect(store)) as conn:
            conn.executescript(_SCHEMA + "DELETE FROM item_rows; DELETE FROM cells;"
                               "CREATE VIRTUAL TABLE anchor_terms USING fts5(terms, anchor_id UNINDEXED);")
            for number, key in enumerate(order, 1):
                conn.execute("INSERT INTO item_rows VALUES (?, 'c', ?, 5)", (number, key))
                conn.execute("INSERT INTO cells VALUES (?, 'f', ?)", (number, key))
                conn.execute("INSERT INTO anchor_terms(terms, anchor_id) VALUES (?, ?)", (f"words of {key}", key))
            conn.commit()
        rows = Camera({"state": store.parent}, store).shoot()
        images.append({address: row for address, row in rows.items() if address.table in ("cells", "anchor_terms")})
    assert images[0] == images[1] and len(images[0]) == 4


def test_a_copy_run_refuses_the_state_root_that_this_machine_uses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    # The run ends by dropping the store's log: on a live store that would drop other saves.
    live = tmp_path / "live"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(live))
    cases = tmp_path / "saves.jsonl"
    cases.write_text('{"id": "add_observation/one", "steps": []}\n', encoding="utf-8")
    arguments = ["--saves", str(cases), "--vault", str(tmp_path), "--state-root", str(live), "--out", str(tmp_path / "out")]
    assert cli.main(arguments) == 2
    assert "give the run a copy" in capsys.readouterr().err


def test_a_private_case_can_use_an_earlier_reply_and_a_broken_line_is_named(tmp_path: Path) -> None:
    file = tmp_path / "saves.jsonl"
    steps = [{"tool": "edit_record", "arguments": {"record": {"$reply": [0, "id"]}, "changes": {"n": [1]}}}]
    file.write_text(json.dumps({"id": "edit_record/one", "steps": steps}) + "\n", encoding="utf-8")
    [case] = saves(file)
    assert case.steps[0].arguments([{"id": "a.b"}]) == {"record": "a.b", "changes": {"n": [1]}}
    file.write_text('{"id": "edit_record/one"}\n', encoding="utf-8")
    with pytest.raises(CaseError, match="line 1"):
        saves(file)


def test_a_run_judges_both_layouts_and_a_core_that_leaves_one_to_python_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # A core that hands back each save in a vault with a folder inside looked right while the vaults had none.
    def served(fixture: str, layout: str, cases: list[str], candidate: str, out: Path) -> Run:
        return score(fixture, *_twins({}, {}, made={"core": 1} if layout in made else {}), candidate, layout)

    monkeypatch.setattr(cli, "run_fixture", served)
    arguments = ["--candidate", "served", "--case", "edit_note/replace_text", "--out"]
    made = {"root", "nested"}
    assert cli.main([*arguments, str(tmp_path / "both")]) == 0
    assert [line.split(":")[0] for line in capsys.readouterr().out.splitlines() if line.startswith("- Layout")] == [
        "- Layout root", "- Layout nested"]
    made = {"root"}
    assert cli.main([*arguments, str(tmp_path / "one")]) == 1
    assert "nested: the core made no commit" in capsys.readouterr().out
    assert cli.main([*arguments, str(tmp_path / "picked"), "--layout", "root"]) == 0


def test_a_run_whose_audit_finds_a_page_different_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit reads the rows that the engine left at the end. It said `different` in a run that ended as a good one, and
    # rules that find no planted fault would call every save right. A save that the rules blame gets no fault, so a run that is
    # silent about it says nothing for its command.
    def served(fixture: str, layout: str, cases: list[str], candidate: str, out: Path) -> Run:
        run = score(fixture, *_twins({}, {}, made={"core": 1}), candidate, layout)
        run.audit = {"state": state, "commands": {}, "examples": [], "planted": {
            "edit_note": {"line lost": {"planted": 3, "found": found, "unjudged": 1, "missed": []}}},
            "without_a_fault": {"add_record": {said: {"saves": 1, "first": [["0a1b", None]]}}}}
        return run

    monkeypatch.setattr(cli, "run_fixture", served)
    codes = []
    for number, (state, found, said) in enumerate((
            (save_audit.EQUAL, 2, "no_rule"), (save_audit.DIFFERENT, 2, "no_rule"), (save_audit.EQUAL, 1, "no_rule"),
            (save_audit.EQUAL, 2, "row.value:changed"))):
        codes.append(cli.main(["--candidate", "served", "--case", "edit_note/replace_text", "--out", str(tmp_path / str(number))]))
    assert codes == [0, 1, 1, 1]
    told = (tmp_path / "3" / "conformance.md").read_text(encoding="utf-8")
    assert "BLAMED: add_record row.value:changed: 1 saves" in told
    assert "no fault planted in add_record, because its saves were not judged: no_rule 1" in (
        tmp_path / "0" / "conformance.md").read_text(encoding="utf-8")


@pytest.mark.timeout(600)
@pytest.mark.parametrize("arguments", [
    pytest.param(["--candidate", "doctored"], id="each doctored core fails in the class that names its fault"),
    pytest.param(["--captured", "--case", "add_observation/plain", "--case", "add_record/new_collection"],
                 id="the capture misses no row of a served save"),
])
def test_a_served_run(arguments: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main([*arguments, "--out", str(tmp_path / "out")])
    told = capsys.readouterr()
    assert code == 0, told.out[-3000:] + told.err[-3000:]


@pytest.mark.parametrize("held", [0, 2, 10_000])
def test_another_writers_commit_waits_for_background_work(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, held: int) -> None:
    """A commit that gave up at once came to the caller as a save of unknown outcome, and the run called that a difference."""
    asked, made = [], []

    @contextmanager
    def boundary(_vault: Path, operation: str) -> Iterator[None]:
        asked.append(operation)
        if len(asked) <= held:
            raise projector.BoundaryBusy("background work has the boundary")
        yield

    monkeypatch.setattr(projector, "_holding_boundary", boundary)
    monkeypatch.setattr(preview, "bound_writer", lambda _vault: "writer")
    monkeypatch.setattr(media, "BUSY_POLL_SECONDS", 0.001)
    monkeypatch.setattr(media, "BUSY_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(between, "_commit", lambda writer, edits: made.append((writer, edits)))
    edits = (Edit(PAGE, "high", "low"),)
    commit = between.on_store_thread(tmp_path, edits)
    if held > 10:
        with pytest.raises(projector.BoundaryBusy):
            commit()
        assert (len(asked), made) == (10, [])
    else:
        commit()
        assert (len(asked), made) == (held + 1, [("writer", edits)])


def test_the_draws_have_values_that_a_document_and_a_cell_keep_otherwise() -> None:
    """Catches draws that compare nothing of a row that is kept as one document beyond what a row of cells has."""
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    assert json.dumps(draw._value({"type": "object"}, 1)) == (  # noqa: SLF001
        '{"zone": {"y": -0.0, "x": [1, null]}, "Zone": 1.5, "anchors": {}}')
    instants = {draw._value({"type": "datetime"}, number)[10:] for number in range(9)}  # noqa: SLF001
    assert len(instants) == 3 and all(text.endswith(("Z", ":00")) for text in instants)


def test_a_round_of_draws_makes_every_edit_that_the_core_gets(tmp_path: Path) -> None:
    """Catches a run on a large vault that is read as proof for an edit that it never made there."""
    store = tmp_path / "store.sqlite"
    text = "---\ntitle: Knot\n---\nThe long rope was bent twice.\n\n## Observations\n\n- [finding] The short rope held all day\n"
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("CREATE TABLE store_pages(path TEXT, body BLOB)")
        conn.executemany("INSERT INTO store_pages VALUES (?, ?)", [("Notes/Knot.md", text.encode()), ("Notes/Bare.md", b"")])
        conn.commit()
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    draw._store, draw._chance, draw._edits = store, random.Random(1), 0  # noqa: SLF001
    draw._pages = ["Notes/Knot.md", "Notes/Bare.md"]  # noqa: SLF001
    asked = [draw.note_change(number)[-1]["arguments"] for number in range(drawn._ROUND[drawn._Draw.note_change])]  # noqa: SLF001
    [judged] = [save_audit.JUDGED["edit_note"].operations]
    assert {save_audit.edit_operation(each) for each in asked} == set(judged)
    assert any(each.get("heading") == "Observations" for each in asked)
    assert {each["note"] for each in asked if each["action"] != "replace_section"} == {"Notes/Knot.md"}


def test_the_draws_save_and_restore_a_registry() -> None:
    """Catches an operation of the vocabulary that no run on a copy can prove, and a call that the public tools refuse."""
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    kinds = (drawn._Draw.registry, drawn._Draw.registry_restored)  # noqa: SLF001
    assert {*kinds} <= {*drawn._ROUND} and {*kinds} <= {*drawn._LAST}  # noqa: SLF001
    steps = [kind(draw, number)[-1] for kind in kinds for number in range(6)]
    assert {step["arguments"]["operation"] for step in steps} == {"schema.save", "schema.restore"}
    assert {step["arguments"]["arguments"]["subject"] for step in steps} == {"document-forms", "sync-providers"}


def test_the_draws_keep_texts_and_files_for_each_operation_of_a_source_and_of_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches an operation that no run on a copy can prove, because no draw asks for it, and a file that the run never uploads."""
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    draw._chance, draw._pages = random.Random(1), ["Notes/Knot.md"]  # noqa: SLF001
    kinds = (drawn._Draw.source, drawn._Draw.source_file, drawn._Draw.evidence, drawn._Draw.evidence_file)  # noqa: SLF001
    assert {*kinds} <= {*drawn._ROUND}  # noqa: SLF001
    [*steps] = (step for kind in kinds for number in (1, 2) for step in kind(draw, number))
    counted = {save_audit.operation_of(step["tool"], step["arguments"]) for step in steps}
    assert counted == {f"{command} {name}" for command in ("save_source", "save_evidence")
                       for name in save_route._ACCEPTED[command]}  # noqa: SLF001
    for step in steps:
        files = {"files": [{"file_id": "x", "download_url": "https://example.org/x"}]} if "files" in step["arguments"] else {}
        public_tools.TOOLS[step["tool"]].model.model_validate({**step["arguments"], **files})

    sent: list[tuple[str, str, bytes]] = []
    monkeypatch.setattr(cases_source_files, "_held", lambda name, content, *_, lane: sent.append((lane, name, content)) or {"file_id": name})
    file = tmp_path / "saves.jsonl"
    file.write_text("".join(json.dumps({"id": f"x/{at}", "steps": [step]}) + "\n" for at, step in enumerate(steps)), encoding="utf-8")
    asked = [case.steps[0].arguments([]) for case in saves(file)]
    assert [each["files"] for each in asked if "files" in each] == [[{"file_id": name}] for _, name, _ in sent]
    assert [lane for lane, _, _ in sent] == ["source", "source", "evidence", "evidence"]
    assert all(content.startswith((b"An invented list", b"rope,fathoms")) for _, _, content in sent)


def test_the_draws_fill_the_rows_of_a_child_table() -> None:
    """Catches draws that leave each such row empty, as the schema alone does, which has none of the table's columns."""
    schema = {"fields": {"boat": {"type": "string"}, "soundings": {"type": "array", "items": {"type": "object"}}}}
    manifest = ("---\nrecord_presentation:\n  tables:\n    - field: soundings\n      columns:\n        - {field: name, type: string}\n"
                "        - {field: depth, type: number}\n---\n")
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    draw._chance = random.Random(1)  # noqa: SLF001
    field = drawn._with_tables(schema, manifest)["fields"]["soundings"]  # noqa: SLF001
    rows = [draw._value(field, number)[0] for number in range(40)]  # noqa: SLF001
    assert {tuple(row) for row in rows} >= {("name", "depth"), ("depth", "name"), ("name",), ("depth",)}
    assert all(row.get("depth", number + 0.5) == number + 0.5 for number, row in enumerate(rows))
