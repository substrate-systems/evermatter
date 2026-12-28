#!/usr/bin/env python3
"""Bring every Python lock to the newest releases of the same major version that are at least a week old.

Run it from a clean checkout with the uv version that pyproject.toml requires: `python3 scripts/refresh_python_locks.py`.
It prints what changed. A new major version, and a package of `HELD`, is a change of its own.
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
    "onnxruntime", "optimum", "optimum-onnx", "pyannote-audio", "sentence-transformers", "speechbrain", "tokenizers",
    "torch", "torchaudio", "transformers",
}
WAIT = dt.timedelta(days=7)
#: uv drops this comment. A release finds the version by it (tests/test_uv_lock_policy.py).
MARK = " # x-release-please-version"


def locks() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*uv.lock"], cwd=ROOT, check=True, capture_output=True, text=True)
    return [ROOT / line for line in listed.stdout.splitlines()]


def versions(text: str) -> dict[str, str]:
    """Each package that the lock takes from an index in one version."""
    found = re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"[^\n]*\nsource = \{ registry', text)
    names = [name for name, _ in found]
    return {name: version for name, version in found if names.count(name) == 1}


def same_major(version: str) -> str:
    """The first version that is a new major one. Below 1.0 each minor version counts as one."""
    major, minor = (int(part) for part in (re.findall(r"\d+", version) + ["0"])[:2])
    return f"{major + 1}" if major else f"0.{minor + 1}"


def refresh(lock: Path, before: dt.datetime) -> None:
    text = lock.read_text(encoding="utf-8")
    old = versions(text)
    wanted = [f"--upgrade-package={name}<{same_major(version)}" for name, version in old.items() if name not in HELD]
    # No package may run its own build code here, only tell its published metadata.
    uv = ["uv", "lock", "--no-build", "--project", str(lock.parent)]
    subprocess.run([*uv, f"--exclude-newer={before:%Y-%m-%dT%H:%M:%SZ}", *wanted], check=True, capture_output=True)
    subprocess.run(uv, check=True, capture_output=True)  # Without the date, which uv would keep in the lock.
    new = lock.read_text(encoding="utf-8")
    if MARK in text:
        new = re.sub(r'(\nname = "evermatter"\nversion = "[^"]+")\n', rf"\1{MARK}\n", new)
        lock.write_text(new, encoding="utf-8")
    changed = [f"{name} {old[name]} -> {version}" for name, version in versions(new).items() if old.get(name, version) != version]
    print(f"{lock.relative_to(ROOT)}: {', '.join(changed) or 'nothing new'}")


def main() -> None:
    before = dt.datetime.now(dt.UTC) - WAIT
    for lock in locks():
        refresh(lock, before)


if __name__ == "__main__":
    main()
