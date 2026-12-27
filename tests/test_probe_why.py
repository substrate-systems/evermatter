"""Runs `probe_child` step by step, because one call has little time. A probe, not a test."""

from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLACE = ROOT / "target" / "probe"
ASKED = ROOT / "tests" / "probe.env"
if ASKED.exists():
    os.environ.update(line.split("=", 1) for line in ASKED.read_text(encoding="utf-8").splitlines() if "=" in line)


def _child(arguments, **env):
    path = os.pathsep.join([str(ROOT / "src"), str(ROOT / "benchmarks"), str(ROOT / "tests")])
    began = time.time()
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "tests" / "probe_child.py"), *arguments], capture_output=True, text=True, check=False,
        env={**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": "1", **env},
        preexec_fn=lambda: ctypes.CDLL(None).prctl(1, signal.SIGKILL),
    )
    print(f"exit {done.returncode}, {time.time() - began:.0f} s")
    return done


def test_build():
    layout = os.environ.get("PROBE_LAYOUT", "root")
    base = PLACE / f"base-{layout}"
    if base.exists():
        return
    work = PLACE / "run"
    shutil.rmtree(work, ignore_errors=True)
    PLACE.mkdir(parents=True, exist_ok=True)
    done = _child(["--work", str(work), "--build", "open", "--layout", layout])
    print(done.stdout[-1500:], done.stderr[-1500:])
    assert done.returncode == 0
    work.rename(base)


def test_twin():
    layout = os.environ.get("PROBE_LAYOUT", "root")
    work = PLACE / "run"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(PLACE / f"base-{layout}", work, symlinks=True)
    cases = os.environ["PROBE_CASES"].split(",")
    done = _child(["--work", str(work), "--out", str(PLACE / "python.pickle"), "--unadvised", *(p for name in cases for p in ("--case", name))])
    text = done.stdout + done.stderr
    (PLACE / "python.log").write_text(text, encoding="utf-8")
    keep = os.environ.get("PROBE_GREP", "").split("|")
    del keep
    print(done.stderr[-1500:])
    shutil.rmtree(work, ignore_errors=True)
    assert done.returncode == 0


def test_show():
    keep = os.environ.get("PROBE_GREP", "").split("|")
    first, last = (int(part) for part in os.environ.get("PROBE_LINES", "0-44").split("-"))
    lines = [line[6:] if line.startswith("PROBE ") else line for line in (PLACE / "python.log").read_text(encoding="utf-8").splitlines()
             if any(word in line for word in keep)]
    parts = [line[at:at + 230] for line in lines for at in range(0, max(1, len(line)), 230)]
    print(len(parts), "parts")
    print("\n".join(parts[first:last]))


def test_clean():
    shutil.rmtree(PLACE, ignore_errors=True)
