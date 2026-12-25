"""scripts/refresh_test_durations.py: which published test times a reader takes, and what it does without any."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "refresh_test_durations_script", Path(__file__).resolve().parents[1] / "scripts" / "refresh_test_durations.py"
)
times = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(times)

OURS, FORK = 11, 22
DAY = 24 * 3600


def _artifact(number: int, day: int, *, branch: str = "main", head: int | None = OURS, **other) -> dict:
    run = {"id": number, "repository_id": OURS, "head_repository_id": head, "head_branch": branch}
    return {"id": number, "name": "test-times", "expired": False, "size_in_bytes": 100,
            "created_at": f"2026-01-{day:02}T00:00:00Z", "workflow_run": run, **other}


def _publish(monkeypatch, content: bytes, *artifacts: dict) -> list[str]:
    """GitHub's answers for these artifacts, and the requests made."""
    asked: list[str] = []

    def get(path: str) -> bytes:
        asked.append(path)
        if path.startswith("?"):
            return json.dumps({"artifacts": artifacts}).encode()
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("test-times.json", content)
        return packed.getvalue()

    monkeypatch.setattr(times, "_get", get)
    return asked


def test_only_the_newest_times_of_a_run_on_this_repositorys_main_count():
    refused = [
        _artifact(1, 9, head=FORK),
        _artifact(2, 9, head=None),  # The fork is gone.
        _artifact(3, 9, branch="topic"),
        _artifact(4, 9, branch="merge-queue/main"),
        _artifact(5, 9, expired=True),
        _artifact(6, 9, workflow_run=None),
        _artifact(7, 9, size_in_bytes=times.MAX_BYTES + 1),
        _artifact(8, 9, name="test-times-old"),
    ]

    assert times.newest([*refused, _artifact(20, 2), _artifact(21, 3), _artifact(22, 1)])["id"] == 21
    assert times.newest(refused) is None


@pytest.mark.parametrize("content", [
    b"", b"not json", b"[]", b"3", b"\xff\xfe\x00", b'{"t.py::a": "1"}', b'{"t.py::a": true}', b'{"t.py::a": null}',
    b'{"t.py::a": -1}', b'{"t.py::a": NaN}', b'{"t.py::a": 1e999}', b'{"t.py::a": 1' + b"0" * 400 + b"}",
    b'{"t.py::a": 1e308}',  # Finite, but two of them add up to infinity.
    b'{"no test id": 1}', b"[" * 200_000, b" " * (times.MAX_BYTES + 1),
], ids=["empty", "text", "list", "number", "bytes", "string", "bool", "null", "negative", "nan", "infinite",
        "huge", "absurd", "no-id", "deep", "large"])
def test_a_file_that_holds_no_test_times_counts_as_absent(tmp_path, monkeypatch, capsys, content):
    _publish(monkeypatch, content, _artifact(1, 1))
    copy = tmp_path / "cache" / "test-times.json"

    assert times.recorded_times(copy) == {}
    assert not copy.exists()
    captured = capsys.readouterr()
    # Standard output carries the readers' results.
    assert captured.out == "" and len(captured.err.splitlines()) == 1
    assert "without a recorded time" in captured.err


@pytest.mark.parametrize("fault", ["no artifact", "no gh", "gh refuses", "gh hangs"])
def test_a_reader_without_times_says_so_in_one_line_and_goes_on(tmp_path, monkeypatch, capsys, fault):
    def run(command, *, timeout, **_options):
        if fault == "no gh":
            raise FileNotFoundError(command[0])
        if fault == "gh hangs":
            raise subprocess.TimeoutExpired(command, timeout)
        if fault == "gh refuses":
            return subprocess.CompletedProcess(command, 1, b"", b"no network\nat all\n")
        return subprocess.CompletedProcess(command, 0, b'{"total_count": 0, "artifacts": []}', b"")

    monkeypatch.setattr(times.subprocess, "run", run)

    assert times.recorded_times(tmp_path / "test-times.json") == {}
    error = capsys.readouterr().err
    assert len(error.splitlines()) == 1 and "without a recorded time" in error
    assert fault != "gh refuses" or "no network at all" in error


def test_a_new_copy_needs_no_request_and_an_old_one_is_fetched_again(tmp_path, monkeypatch, capsys):
    copy = tmp_path / "cache" / "test-times.json"
    asked = _publish(monkeypatch, b'{"t.py::a": 1.5}', _artifact(1, 1))

    assert times.recorded_times(copy) == {"t.py::a": 1.5}
    assert asked == ["?name=test-times&per_page=100", "/1/zip"]
    assert times.recorded_times(copy) == {"t.py::a": 1.5}
    assert len(asked) == 2

    old = copy.stat().st_mtime - 2 * DAY
    os.utime(copy, (old, old))
    _publish(monkeypatch, b'{"t.py::a": 2.5}', _artifact(2, 2))
    assert times.recorded_times(copy) == {"t.py::a": 2.5}
    assert capsys.readouterr().err == ""

    # Without a newer one, the old copy stays in use.
    os.utime(copy, (old, old))
    _publish(monkeypatch, b"{}")
    assert times.recorded_times(copy) == {"t.py::a": 2.5}
    assert "last copy" in capsys.readouterr().err


def test_a_folder_that_refuses_the_copy_does_not_lose_the_times(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    _publish(monkeypatch, b'{"t.py::a": 1.5}', _artifact(1, 1))

    assert times.recorded_times(tmp_path / "file" / "test-times.json") == {"t.py::a": 1.5}


def test_the_published_times_keep_a_test_that_did_not_run_and_drop_one_that_is_gone(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/base.py").write_text("class Base:\n    def test_inherited(self): ...\n")
    (tmp_path / "tests/test_here.py").write_text("def test_ran(): ...\nasync def test_waits(case): ...\n")
    here = "tests/test_here.py"
    last = {f"{here}::test_ran": 1.0, f"{here}::test_waits[a::b]": 2.0, f"{here}::TestGroup::test_inherited": 3.0,
            f"{here}::test_gone": 4.0, "tests/test_deleted.py::test_ran": 5.0}

    assert times.merged(last, {f"{here}::test_ran": 9.0, f"{here}::test_new": 6.0}, tmp_path) == {
        f"{here}::test_ran": 9.0, f"{here}::test_waits[a::b]": 2.0, f"{here}::TestGroup::test_inherited": 3.0,
        f"{here}::test_new": 6.0}


def test_a_function_that_ran_keeps_only_the_cases_that_ran(tmp_path):
    """Catches the time of a removed case that stays as long as its function does."""
    (tmp_path / "tests").mkdir()
    for name in ("here", "other"):
        (tmp_path / f"tests/test_{name}.py").write_text("def test_case(size): ...\ndef test_case_too(size): ...\n")
    here = "tests/test_here.py::test_case"
    unmeasured = {"tests/test_here.py::test_case_too[1]": 3.0, "tests/test_other.py::test_case[1]": 4.0}

    assert times.merged({f"{here}[1]": 1.0, f"{here}[removed]": 2.0, **unmeasured}, {f"{here}[1]": 9.0}, tmp_path) == {
        f"{here}[1]": 9.0, **unmeasured}


def _measured(folder: Path, *measured: dict[str, float]) -> Path:
    """The folder of a publishing job that downloaded one artifact for each of these."""
    for number, seconds in enumerate(measured):
        (folder / "measured" / f"job-{number}").mkdir(parents=True)
        (folder / "measured" / f"job-{number}" / "test-durations.json").write_text(json.dumps(seconds))
    return folder / "measured"


@pytest.mark.parametrize("published", ["none", "damaged"])
def test_the_publishing_job_starts_a_list_when_github_has_no_usable_one(tmp_path, monkeypatch, published):
    _publish(monkeypatch, b"[]", *([_artifact(1, 1)] if published == "damaged" else []))
    folder = _measured(tmp_path, {"tests/test_x.py::test_1": 1}, {"tests/test_x.py::test_2": 2})
    output = tmp_path / "test-times.json"

    assert times.main([str(output), str(folder)]) == 0

    assert times.valid_times(output.read_bytes()) == {"tests/test_x.py::test_1": 1, "tests/test_x.py::test_2": 2}


@pytest.mark.parametrize("fault", ["listing", "listing content", "download", "download content"])
def test_the_publishing_job_publishes_nothing_when_it_cannot_read_the_last_times(tmp_path, monkeypatch, fault):
    """Catches a failed request that drops the last known time of every test that did not run."""
    _publish(monkeypatch, b'{"tests/test_x.py::test_1": 1}', _artifact(1, 1))
    answer = times._get

    def get(path: str) -> bytes:
        if path.startswith("?") == fault.startswith("listing"):
            if fault.endswith("content"):
                return b"<html>"
            raise OSError("no network")
        return answer(path)

    monkeypatch.setattr(times, "_get", get)
    output = tmp_path / "test-times.json"

    with pytest.raises(SystemExit, match="publishes none"):
        times.main([str(output), str(_measured(tmp_path, {"tests/test_x.py::test_2": 2}))])
    assert not output.exists()


@pytest.mark.parametrize("measured", [(), ({},)], ids=["no job", "no test"])
def test_a_run_without_new_times_publishes_nothing_and_does_not_fail(tmp_path, monkeypatch, capsys, measured):
    _publish(monkeypatch, b'{"tests/test_x.py::test_1": 1}', _artifact(1, 1))
    folder = _measured(tmp_path, *measured)

    assert times.main([str(tmp_path / "test-times.json"), str(folder)]) == 0

    assert not (tmp_path / "test-times.json").exists()
    assert "stay in use" in capsys.readouterr().out
