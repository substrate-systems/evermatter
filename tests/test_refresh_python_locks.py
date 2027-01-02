"""The weekly refresh of the Python locks holds back what needs a change of its own (scripts/refresh_python_locks.py)."""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

import pytest

from scripts import refresh_python_locks as refresh

NOW = dt.datetime(2026, 8, 17, tzinfo=dt.UTC)
WINDOWS, REST = "sys_platform == 'win32'", "sys_platform != 'win32'"


def _package(name: str, version: str, marker: str = "", day: int = 1, needs: str = "") -> str:
    lines = ["[[package]]", f'name = "{name}"', f'version = "{version}"', 'source = { registry = "https://pypi.org/simple" }']
    if marker:
        lines.append(f'resolution-markers = ["{marker}"]')
    if needs:
        lines.append(f'dependencies = [{{ name = "{needs}" }}]')
    lines.append(f'sdist = {{ url = "https://example.org/x", upload-time = "2026-08-{day:02}T00:00:00Z" }}')
    return "\n".join(lines) + "\n"


def _why(name: str, before: list[str], after: list[str]) -> str | None:
    return refresh.unwanted(name, refresh.versions("\n".join(before))[name], refresh.versions("\n".join(after))[name])


@pytest.mark.parametrize(("name", "before", "after", "reason"), [
    ("torch", "2.9.1", "2.9.2", "is held"),
    ("example", "1.9.0", "2.0.0", "is a new major version"),
    ("example", "0.22.4", "0.23.0", "is a new major version"),
    ("example", "1.9.0", "1.8.9", "is lower on a platform"),
    ("example", "1.9.0", "1.9.0rc1", "is lower on a platform"),
    ("example", "1.9.0", "1.10.0", None),
])
def test_what_needs_a_change_of_its_own(name: str, before: str, after: str, reason: str | None) -> None:
    said = _why(name, [_package(name, before)], [_package(name, after)])
    assert said == (reason and f"{name} {before} -> {after} {reason}")


def test_a_platform_that_loses_its_higher_version_is_seen() -> None:
    before = [_package("example", "1.1.0", WINDOWS), _package("example", "1.3.0", REST)]
    assert _why("example", before, [_package("example", "1.2.0")]) == "example 1.1.0, 1.3.0 -> 1.2.0 is lower on a platform"
    assert _why("example", before, [_package("example", "1.3.0")]) is None


def test_the_same_versions_under_other_words_are_no_change() -> None:
    before = refresh.versions(_package("torch", "2.9.1", "python_full_version >= '3.14'") + _package("torch", "2.9.0", "python_full_version < '3.14'"))
    after = refresh.versions(_package("torch", "2.9.1", "python_full_version == '3.14.*'") + _package("torch", "2.9.0", "python_full_version < '3.14'")
                             + _package("torch", "2.9.1", "python_full_version >= '3.15'"))
    assert before == after


class Uv:
    """Stands in for uv: it writes the lock of the first rule whose words are all in the command."""

    def __init__(self, *rules: tuple[str, str]) -> None:
        self.rules, self.calls = rules, []

    def __call__(self, command: list[str], check: bool) -> None:
        assert check
        self.calls.append(command)
        if "--check" not in command:
            lock = Path(command[command.index("--project") + 1]) / "uv.lock"
            lock.write_text(next(text for word, text in self.rules if any(word in part for part in command)), encoding="utf-8")


def _refresh(tmp_path: Path, monkeypatch, before: str, *rules: tuple[str, str]) -> tuple[bool, list[str], str, list[list[str]]]:
    lock = tmp_path / "uv.lock"
    lock.write_text(before, encoding="utf-8")
    uv = Uv(*rules)
    monkeypatch.setattr(subprocess, "run", uv)
    fine, said = refresh.refresh(lock, NOW - refresh.WAIT)
    return fine, said, lock.read_text(encoding="utf-8"), uv.calls


def test_an_update_that_lowers_another_package_waits_and_the_rest_goes_on(tmp_path: Path, monkeypatch) -> None:
    before = _package("reader", "1.0", needs="magic") + _package("magic", "1.3") + _package("other", "1.0")
    lowered = _package("reader", "1.1", needs="magic") + _package("magic", "1.2") + _package("other", "1.1")
    good = _package("reader", "1.0", needs="magic") + _package("magic", "1.3") + _package("other", "1.1")
    fine, said, after, _ = _refresh(tmp_path, monkeypatch, before, ("reader<2", lowered), ("other<2", good))
    assert fine and after == good
    assert said == ["other 1.0 -> 1.1", "magic waits, because otherwise magic 1.3 -> 1.2 is lower on a platform",
                    "reader waits, because otherwise magic 1.3 -> 1.2 is lower on a platform"]


def test_a_lock_that_cannot_be_refreshed_safely_stays_as_it_is(tmp_path: Path, monkeypatch) -> None:
    before = _package("torch", "2.9.1") + _package("other", "1.0")
    fine, said, after, _ = _refresh(tmp_path, monkeypatch, before, ("lock", _package("torch", "2.9.2") + _package("other", "1.1")))
    assert (fine, after) == (False, before)
    assert said == ["left as it is, because torch 2.9.1 -> 2.9.2 is held"]


def test_a_version_younger_than_the_wait_keeps_its_date_and_no_date_stays_in_the_lock(tmp_path: Path, monkeypatch) -> None:
    before = _package("young", "1.4", day=15) + '\n[[package]]\nname = "evermatter"\nversion = "9.9.9" # x-release-please-version\nsource = { editable = "." }\n'
    found = "version = 1\n\n[options]\nexclude-newer = \"2026-08-10T00:00:00Z\"\n\n[options.exclude-newer-package]\nyoung = \"2026-08-15T00:00:01Z\"\n\n"
    found += _package("young", "1.4", day=15) + _package("other", "1.0") + before[before.index('\n[[package]]\nname = "evermatter"'):].replace(refresh.MARK, "")
    fine, _, after, calls = _refresh(tmp_path, monkeypatch, before, ("lock", found))
    assert fine and "--exclude-newer-package=young=2026-08-15T00:00:01Z" in calls[0]
    assert not [part for part in calls[0] if part.startswith("--upgrade-package=young")]
    assert "options" not in after and "exclude-newer" not in after
    assert 'version = "9.9.9" # x-release-please-version\n' in after
