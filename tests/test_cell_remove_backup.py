"""One clean point stays in a repository (OpenSpec remove-item-from-cloud-cell, task 5), on a real local repository."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from evermatter import cell_remove, cell_remove_backup
from evermatter.cell_remove_backup import BackupStopped, Stop

WORDS = b"Nine grey boats lay in the harbour. " * 2000


def restic(*arguments: str) -> bytes:
    return subprocess.run(["restic", *arguments], capture_output=True, check=True, timeout=60).stdout


@pytest.fixture
def repository(tmp_path, monkeypatch) -> Path:
    if not shutil.which("restic"):
        pytest.skip("a real repository needs restic")
    for name, value in (("RESTIC_REPOSITORY", str(tmp_path / "repository")), ("RESTIC_PASSWORD", "a test"),
                        ("RESTIC_CACHE_DIR", str(tmp_path / "cache"))):
        monkeypatch.setenv(name, value)
    restic("init")
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def point(data: Path, *arguments: str, **files: bytes | None) -> str:
    for name, body in files.items():
        if body is None:
            (data / name).unlink()
        else:
            (data / name).write_bytes(body)
    lines = restic("backup", "--json", *arguments, str(data)).splitlines()
    return next(each["snapshot_id"] for each in map(json.loads, lines) if each["message_type"] == "summary")


def stopped(run) -> Stop:
    with pytest.raises(BackupStopped) as found:
        run()
    return found.value.code


def ids() -> set[str]:
    return {each["id"] for each in json.loads(restic("snapshots", "--json"))}


def test_only_the_clean_point_and_later_ones_stay(repository, tmp_path):
    """Defect: a tagged point keeps the item, a wrong clock hides one, or a pack keeps bytes that nothing uses."""
    old = [point(repository, item=WORDS, page=b"stays"), point(repository, "--tag", "kept", page=b"stays too"),
           point(repository, "--time", "2040-01-01 00:00:00", page=b"from a wrong clock")]
    clean = point(repository, item=None, page=b"clean")
    listed = cell_remove_backup.older(clean)
    assert set(listed) == set(old)
    later = point(repository, page=b"a later save")

    assert cell_remove_backup.prune(clean, listed) == 2
    assert ids() == {clean, later}
    restic("restore", clean, "--target", str(tmp_path / "back"))
    assert next((tmp_path / "back").rglob("page")).read_bytes() == b"clean"
    assert cell_remove_backup.prune(clean, listed) == 2, "a run that stopped late ends the same way"
    assert json.loads(restic("stats", "--mode", "raw-data", "--json"))["total_size"] < len(WORDS)


def test_a_wrong_list_forgets_nothing(repository):
    first, second = point(repository, page=b"1"), point(repository, page=b"2")
    clean = point(repository, page=b"3")
    everything = ids()
    assert stopped(lambda: cell_remove_backup.prune(clean, [first])) is Stop.UNKNOWN_POINT
    assert stopped(lambda: cell_remove_backup.prune(clean, [first, second, clean])) is Stop.CLEAN_POINT_LISTED
    assert stopped(lambda: cell_remove_backup.prune("0" * 64, [first, second])) is Stop.CLEAN_POINT_MISSING
    assert stopped(lambda: cell_remove_backup.older("0" * 64)) is Stop.CLEAN_POINT_MISSING
    assert ids() == everything


def test_the_command_hands_the_list_from_one_phase_to_the_next(repository, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cell_remove, "TERMINATION_LOG", tmp_path / "termination")
    old, clean = point(repository, page=b"1"), point(repository, page=b"2")

    def run(phase: str, **asked: object) -> tuple[int, dict]:
        (tmp_path / cell_remove_backup.POINTS_FILE).write_text(json.dumps(asked))
        status = cell_remove.main([phase, "--request-dir", str(tmp_path)])
        return status, json.loads(capsys.readouterr().out)

    assert run("older", clean=clean) == (0, {"older": [old]})
    assert run("prune", clean=clean) == (1, {"code": "REQUEST_INVALID"}), "nobody said what goes"
    assert run("prune", clean=clean, older=["latest"]) == (1, {"code": "REQUEST_INVALID"})
    assert run("prune", clean=clean, older=[]) == (1, {"code": "UNKNOWN_POINT"})
    assert run("prune", clean=clean, older=[old]) == (0, {"left": 1})


@pytest.mark.parametrize("broken", [b"", b"[", b'[{"id": "short", "time": "2027-01-01T00:00:00Z"}]',
                                    b'[{"id": "%s", "time": "2027-01-01T00:00:00"}]' % (b"a" * 64)])
def test_an_unreadable_listing_stops_the_run(monkeypatch, broken):
    def listing(arguments, stdout, check):
        assert arguments[1] == "snapshots", "nothing may be forgotten"
        stdout.write(broken)
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(cell_remove_backup.subprocess, "run", listing)
    assert stopped(lambda: cell_remove_backup.prune("a" * 64, [])) is Stop.LISTING_UNREADABLE


@pytest.mark.parametrize(("failing", "code"), [
    ("forget", Stop.FORGET_FAILED), ("prune", Stop.PRUNE_FAILED), ("check", Stop.CHECK_FAILED)])
def test_each_failed_step_has_its_own_name(monkeypatch, failing, code):
    clean, old = "a" * 64, "b" * 64

    def run(arguments, stdout, check):
        if arguments[1] == "snapshots":
            stdout.write(json.dumps([{"id": clean, "time": "2027-01-02T00:00:00Z"},
                                     {"id": old, "time": "2027-01-01T00:00:00Z"}]).encode())
        return subprocess.CompletedProcess(arguments, int(arguments[1] == failing))

    monkeypatch.setattr(cell_remove_backup.subprocess, "run", run)
    assert stopped(lambda: cell_remove_backup.prune(clean, [old])) is code
