#!/usr/bin/env python3
"""Bring the Python locks to the newest releases of the same major version that are at least a week old.

Run it from a clean checkout with the uv version that pyproject.toml requires: `python3 scripts/refresh_python_locks.py`.
It prints every change. A new major version, and a package of `HELD`, is a change of its own: a lock that would get one
stays as it is, and the script says why.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: They turn text and voices into the vectors that a vault stores. A new version can change them, so it needs its own
#: comparison.
HELD = {
    "onnx", "onnxruntime", "optimum", "optimum-onnx", "pyannote-audio", "sentence-transformers", "speechbrain",
    "tokenizers", "torch", "torchaudio", "transformers",
}
#: Its versions are proven together on a graphics card, which no workflow has (its pyproject.toml says more).
BY_HAND = "src/evermatter/_sidecars/diarizer/uv.lock"
WAIT = dt.timedelta(days=7)
#: uv drops this comment. A release finds the version by it (tests/test_uv_lock_policy.py).
MARK = " # x-release-please-version"


def locks() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*uv.lock"], cwd=ROOT, check=True, capture_output=True, text=True)
    return [ROOT / line for line in listed.stdout.splitlines() if line != BY_HAND]


def versions(text: str) -> dict[str, set[str]]:
    """The versions of each package that the lock takes from an index. A lock can hold two, for two Python versions."""
    found: dict[str, set[str]] = {}
    for name, version in re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"[^\n]*\nsource = \{ registry', text):
        found.setdefault(name, set()).add(version)
    return found


def major(version: str) -> tuple[int, int]:
    """What a new major version changes. Below 1.0 each minor version counts as one."""
    first, second = (int(part) for part in (re.findall(r"\d+", version) + ["0"])[:2])
    return (first, 0) if first else (0, second)


def below_next_major(name: str, held: set[str]) -> str:
    first, second = max(major(version) for version in held)
    return f"{name}<{first + 1}" if first else f"{name}<0.{second + 1}"


def refused(old: dict[str, set[str]], new: dict[str, set[str]]) -> list[str]:
    """The changes that need a pull request of their own. uv treats the versions of a lock as a wish, so a newer package
    can bring any of them along."""
    return [
        f"{name} {', '.join(sorted(new[name] - old[name]))}"
        for name in sorted(old.keys() & new.keys())
        if new[name] - old[name]
        and (name in HELD or max(map(major, new[name])) > max(map(major, old[name])))
    ]


def refresh(lock: Path, before: dt.datetime) -> str:
    text = lock.read_text(encoding="utf-8")
    old = versions(text)
    wanted = [f"--upgrade-package={below_next_major(name, held)}" for name, held in old.items() if name not in HELD]
    # No package may run its own build code here, only tell its published metadata.
    uv = ["uv", "lock", "--quiet", "--no-build", "--project", str(lock.parent)]
    subprocess.run([*uv, f"--exclude-newer={before:%Y-%m-%dT%H:%M:%SZ}", *wanted], check=True)
    subprocess.run(uv, check=True)  # Without the date, which uv would keep in the lock.
    fresh = lock.read_text(encoding="utf-8")
    new = versions(fresh)
    if stop := refused(old, new):
        lock.write_text(text, encoding="utf-8")
        return f"left as it is, because these need a change of their own: {'; '.join(stop)}"
    if MARK in text:
        lock.write_text(re.sub(r'(\nname = "evermatter"\nversion = "[^"]+")\n', rf"\1{MARK}\n", fresh), encoding="utf-8")
    changed = [
        f"{name} {', '.join(sorted(old.get(name, {'new'})))} -> {', '.join(sorted(new.get(name, {'gone'})))}"
        for name in sorted(old.keys() | new.keys())
        if old.get(name) != new.get(name)
    ]
    return "; ".join(changed) or "nothing new"


def main() -> None:
    before = dt.datetime.now(dt.UTC) - WAIT
    for lock in locks():
        print(f"{lock.relative_to(ROOT)}: {refresh(lock, before)}", flush=True)


if __name__ == "__main__":
    main()
