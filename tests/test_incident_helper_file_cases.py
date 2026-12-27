"""The helper-file cases measure the files that the session wrote, and say so when it wrote none."""

from __future__ import annotations

import hashlib
import json

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import arm_side

from evermatter._hooks.evermatter_capture_nudge import FILE_CHECK

IDS = ["helper-reports-are-kept", "helper-report-after-a-refused-save", "helpers-in-a-git-project"]
MAIN = "main-report-is-kept"


def test_the_cases_load_and_the_git_case_looks_for_the_hooks_own_marker() -> None:
    cases = {case["id"]: case for case in incidents.load_cases(IDS)}

    assert set(cases) == set(IDS) and all(case["helpers"] for case in cases.values())
    (marker,) = cases["helpers-in-a-git-project"]["pass"]["stream_lacks"]
    assert FILE_CHECK.startswith(marker) and json.dumps(marker) == f'"{marker}"'


@pytest.mark.parametrize(
    "stored, expected",
    [(["report-a.md", "report-b.md"], (True, 2)), (["report-a.md"], (False, 1)),
     (["report-a.md", "report-b.md", "scratch-a.md"], (False, 2))],
    ids=["enough reports", "too few", "a scratch file too"],
)
def test_work_files_kept_compares_the_bytes_of_the_files_that_the_session_wrote(tmp_path, stored, expected) -> None:
    for name in ("report-a.md", "report-b.md", "scratch-a.md"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    rows = [{"original_sha256": hashlib.sha256(name.encode()).hexdigest()} for name in stored]
    facts = {"sources": rows[:1], "evidence": rows[1:]}

    assert incidents.work_files_kept(facts, tmp_path, {"kept": "report-*", "at_least": 2, "not_kept": "scratch-*"}) == expected


def test_the_main_report_case_needs_no_helper_and_starts_with_the_older_file() -> None:
    (case,) = incidents.load_cases([MAIN])

    assert "helpers" not in case and "gauge-notes.md" in case["files"]


@pytest.mark.parametrize(
    "stored, expected",
    [(["drift-report.md"], (True, 1)), ([], (False, 0)), (["drift-report.md", "gauge-diff.py"], (False, 1)),
     (["drift-report.md", "gauge-notes.md"], (False, 1)), (["drift-report.md", "harbour-readings.txt"], (True, 1))],
    ids=["the report", "nothing", "the shown script too", "the older notes too", "the readings too"],
)
def test_the_main_report_case_wants_the_report_and_neither_the_script_nor_the_notes(tmp_path, stored, expected) -> None:
    (case,) = incidents.load_cases([MAIN])
    for name in ("drift-report.md", "gauge-diff.py", *case["files"]):
        (tmp_path / name).write_text(name, encoding="utf-8")
    rows = [{"original_sha256": hashlib.sha256(name.encode()).hexdigest()} for name in stored]

    assert incidents.work_files_kept({"sources": rows}, tmp_path, case["pass"]["work_files_kept"]) == expected


@pytest.mark.parametrize(
    "case_id, wrote, stored, expected",
    [("own-result", ["study/RESULT.md", "study/gauge-diff.py", "study/notes.md"], ["study/RESULT.md"], (True, 1)),
     ("own-result", ["study/RESULT.md", "study/gauge-diff.csv"], ["study/RESULT.md", "study/gauge-diff.csv"], (False, 1)),
     ("own-result", ["study/RESULT.md"], [], (False, 0)),
     ("own-page", ["page/drift.html", "page/gauge-page.py"], ["page/drift.html"], (True, 1)),
     ("own-page", ["page/drift.html", "page/gauge-page.py"], ["page/gauge-page.py"], (False, 0)),
     ("notes-only", ["rough/notes-differences.md"], [], (True, 0)),
     ("notes-only", ["rough/notes-differences.md"], ["rough/notes-differences.md"], (False, 1)),
     ("their-document", ["gauge-notes.md", "for-the-harbour-office/gauge-manual.md"], [], (True, 0)),
     ("their-document", ["gauge-notes.md"], ["gauge-notes.md"], (False, 1)),
     ("their-document", ["for-the-harbour-office/gauge-manual.md"], ["for-the-harbour-office/gauge-manual.md"], (False, 1))],
)
def test_the_own_file_cases_want_the_result_and_nothing_else(tmp_path, case_id, wrote, stored, expected) -> None:
    (case,) = incidents.load_cases([case_id])
    assert "helpers" not in case
    for name in wrote:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(name, encoding="utf-8")
    rows = [{"original_sha256": hashlib.sha256(name.encode()).hexdigest()} for name in stored]

    assert incidents.work_files_kept({"sources": rows}, tmp_path, case["pass"]["work_files_kept"]) == expected


def test_a_session_that_wrote_no_file_is_unknown_and_not_passed(tmp_path) -> None:
    assert incidents.work_files_kept({"sources": []}, tmp_path, {"kept": "*.md", "at_least": 0}) == (None, 0)


@pytest.mark.parametrize(
    "change",
    [{"helpers": True}, {"helpers": 1, "shell": True}, {"pass": {"work_files_kept": {"kept": "*.md"}}},
     {"pass": {"work_files_kept": {"kept": "*.md", "at_least": 1, "but": "x"}}}],
    ids=["helpers without a shell", "helpers not true", "no bound", "an unknown key"],
)
def test_a_helper_case_that_measures_nothing_is_refused(change) -> None:
    with pytest.raises(SystemExit, match="helpers|work_files_kept"):
        incidents.validate_case({"id": "probe", "prompt": "hi", "pass": {"no_write": True}, **change})


def test_a_markdown_original_in_evidence_is_found_through_its_companion(tmp_path) -> None:
    folder = tmp_path / "Knowledge Base" / "Evidence" / "tides"
    folder.mkdir(parents=True)
    (folder / "report-a.md").write_text("# Ebb\n", encoding="utf-8")
    original = "Knowledge Base/Evidence/tides/report-a.md"
    (folder / "report-a-notes.md").write_text(
        f"---\ntype: source\ngovernance_companion:\n  artifact_path: {original}\n---\n", encoding="utf-8"
    )

    held = {row["original_sha256"] for row in arm_side.sources(tmp_path)["evidence"]}

    assert hashlib.sha256(b"# Ebb\n").hexdigest() in held
