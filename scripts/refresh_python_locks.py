#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["packaging==26.3"]
# ///
"""Bring the Python locks to the newest releases of the same major version that are at least a week old.

Run it from a clean checkout with the uv version that pyproject.toml requires:
`uv run --script scripts/refresh_python_locks.py`.

No platform gets a new major version, a lower version, or another version of a package of `HELD`. An update that would
bring one waits, and the script names it with the reason. When it cannot tell which update does, the whole lock stays as
it is and the script ends with status 3.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from packaging.markers import Marker
from packaging.version import Version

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
#: What a lock tells apart: the Python version, the system and the processor.
PLATFORMS = [
    {"python_version": python, "python_full_version": f"{python}.0", "sys_platform": system, "platform_machine": machine,
     "platform_system": {"win32": "Windows", "linux": "Linux", "darwin": "Darwin"}[system]}
    for python, (system, machine) in itertools.product(
        ("3.11", "3.12", "3.13", "3.14", "3.15"),
        (("win32", "AMD64"), ("linux", "x86_64"), ("linux", "aarch64"), ("darwin", "arm64"), ("darwin", "x86_64")))
]


def locks() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*uv.lock"], cwd=ROOT, check=True, capture_output=True, text=True)
    return [ROOT / line for line in listed.stdout.splitlines() if line != BY_HAND]


def versions(text: str) -> dict[str, list[Version | None]]:
    """The version of each package that the lock takes from an index, for each of `PLATFORMS`."""
    found: dict[str, list[Version | None]] = {}
    for package in tomllib.loads(text)["package"]:
        if "registry" not in package["source"]:
            continue
        markers = [Marker(marker) for marker in package.get("resolution-markers", ())]
        held = found.setdefault(package["name"], [None] * len(PLATFORMS))
        for place, platform in enumerate(PLATFORMS):
            if not markers or any(marker.evaluate(platform) for marker in markers):
                held[place] = Version(package["version"])
    return found


def young(text: str, before: dt.datetime) -> dict[str, dt.datetime]:
    """The packages whose locked version is younger than the wait, with the moment after its upload. Without a date of
    their own, uv would go back to an older version of them."""
    found: dict[str, dt.datetime] = {}
    for package in tomllib.loads(text)["package"]:
        files = [*package.get("wheels", ()), *([package["sdist"]] if "sdist" in package else ())]
        for uploaded in (dt.datetime.fromisoformat(file["upload-time"]) for file in files if "upload-time" in file):
            if uploaded >= before:
                after = uploaded + dt.timedelta(seconds=1)
                found[package["name"]] = max(after, found.get(package["name"], after))
    return found


def major(version: Version) -> tuple[int, int]:
    """What a new major version changes. Below 1.0 each minor version counts as one."""
    return (version.major, 0) if version.major else (0, version.minor)


def below_next_major(name: str, held: list[Version | None]) -> str:
    first, second = max(major(version) for version in held if version)
    return f"{name}<{first + 1}" if first else f"{name}<0.{second + 1}"


def change(old: list[Version | None], new: list[Version | None]) -> str:
    def said(held: list[Version | None], none: str) -> str:
        return ", ".join(map(str, sorted({version for version in held if version}))) or none

    return f"{said(old, 'new')} -> {said(new, 'gone')}"


def unwanted(name: str, old: list[Version | None], new: list[Version | None]) -> str | None:
    """Why this change needs a pull request of its own, or None."""
    both = [(was, now) for was, now in zip(old, new, strict=True) if was and now]
    if name in HELD and old != new:
        return f"{name} {change(old, new)} is held"
    if any(major(now) > major(was) for was, now in both):
        return f"{name} {change(old, new)} is a new major version"
    if any(now < was for was, now in both):
        return f"{name} {change(old, new)} is lower on a platform"
    return None


def refresh(lock: Path, before: dt.datetime) -> tuple[bool, list[str]]:
    """Whether the lock may have what uv found, and the changes or the reasons."""
    text = lock.read_text(encoding="utf-8")
    if "\n[options]\n" in text:
        raise SystemExit(f"{lock} has options of its own, which this script would drop")
    old, nothing = versions(text), [None] * len(PLATFORMS)
    dates = [f"--exclude-newer-package={name}={after:%Y-%m-%dT%H:%M:%SZ}" for name, after in young(text, before).items()]
    # No package may run its own build code here, only tell its published metadata.
    uv = ["uv", "lock", "--quiet", "--no-build", "--project", str(lock.parent)]
    left = HELD | young(text, before).keys()
    waits: list[str] = []
    try:
        while True:
            lock.write_text(text, encoding="utf-8")
            wanted = [f"--upgrade-package={below_next_major(name, held)}" for name, held in old.items() if name not in left]
            subprocess.run([*uv, f"--exclude-newer={before:%Y-%m-%dT%H:%M:%SZ}", *dates, *wanted], check=True)
            # The dates are for this search only. With them in the lock, the next plain `uv lock` would search again.
            fresh = re.sub(r"\n\[options\]\n.*?\n(?=\[\[package\]\]|\[manifest\])", "\n", lock.read_text(encoding="utf-8"),
                           count=1, flags=re.DOTALL)
            new = versions(fresh)
            names = sorted(old.keys() | new.keys())
            stop = {name: why for name in names if (why := unwanted(name, old.get(name, nothing), new.get(name, nothing)))}
            if not stop:
                break
            # The package itself waits first. If it still changes, one that needs it brings that: its updates wait too.
            needing = {name: why for name, why in stop.items() if name not in left} or {
                package["name"]: stop[need["name"]] for package in tomllib.loads(fresh)["package"]
                for need in package.get("dependencies", ()) if need["name"] in stop
                and package["name"] not in left and old.get(package["name"]) != new.get(package["name"])
            }
            if not needing:
                lock.write_text(text, encoding="utf-8")
                return False, [f"left as it is, because {why}" for why in stop.values()]
            left |= needing.keys()
            waits += [f"{name} waits, because otherwise {why}" for name, why in sorted(needing.items())]
        if MARK in text:
            fresh = re.sub(r'(\nname = "evermatter"\nversion = "[^"]+")\n', rf"\1{MARK}\n", fresh)
        lock.write_text(text if new == old else fresh, encoding="utf-8")
        subprocess.run([*uv, "--check"], check=True)
    except BaseException:
        lock.write_text(text, encoding="utf-8")
        raise
    changed = [f"{name} {change(old.get(name, nothing), new.get(name, nothing))}"
               for name in names if old.get(name) != new.get(name)]
    return True, [*changed, *waits]


def main() -> int:
    before = dt.datetime.now(dt.UTC) - WAIT
    found = locks()
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda lock: refresh(lock, before), found))
    for lock, (_, said) in zip(found, results, strict=True):
        print(f"{lock.relative_to(ROOT)}: {'; '.join(said) or 'nothing new'}", flush=True)
    return 0 if all(fine for fine, _ in results) else 3


if __name__ == "__main__":
    sys.exit(main())
