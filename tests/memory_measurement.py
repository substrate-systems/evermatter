"""Keep process-wide memory measurements independent of earlier tests."""

import os
import subprocess
import sys
import tracemalloc
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import pytest_timeout

# This marker identifies the exact pytest node that the child must measure.
_CHILD_NODE = "EVERMATTER_TEST_FRESH_INTERPRETER"
# Settling keeps this many names alive, which covers one resize of any intern table a test sees.
_SETTLE_LIMIT = 1 << 21
# A chunk of short names allocates far less than this; the table's own growth allocates more.
_RESIZE_BYTES = 1 << 20


def settle_intern_table() -> None:
    """Grow the interpreter's intern table once, just before a traced window.

    A measured call's first imports intern new names. When those cross the table's load limit,
    the table resizes, and its new keys block (several megabytes on CPython 3.13) lands in the
    traced peak although the code under test allocated none of it. Interning throwaway names
    until that resize happens here leaves the table about half full, so the window cannot meet it.
    """
    kept: list[str | None] = [None] * _SETTLE_LIMIT
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for start in range(0, _SETTLE_LIMIT, 1024):
            for index in range(start, start + 1024):
                kept[index] = sys.intern(f"exomem-settle-{index}")
            now = tracemalloc.get_traced_memory()[0]
            if now - before > _RESIZE_BYTES:
                break
            before = now
    finally:
        tracemalloc.stop()
    # The names stay interned while the module keeps them, so the grown table keeps its size.
    _SETTLED.append(kept)


_SETTLED: list[list[str | None]] = []


def run_in_fresh_process(request, directory: Path) -> bool:
    """Return whether a fresh child completed this test; the child runs its body."""
    if os.environ.get(_CHILD_NODE) == request.node.nodeid:
        return False
    report = directory / "memory-measurement.xml"
    # The parent's thread-mode timeout ends the whole worker process, so the child must end inside
    # the parent's budget: it runs without the timeout plugin, dumps its stacks 20 s before the parent
    # stops it, and the parent stops it early enough to leave its own setup and teardown a sixth of
    # the budget (10 s at least), failing this test instead of the worker.
    # pytest-timeout's own resolver applies its marker, option, environment and ini precedence.
    budget = pytest_timeout._get_item_settings(request.node).timeout or None
    stop = max(budget - max(budget / 6, 10), 1) if budget else None
    stack_dump = ["-o", f"faulthandler_timeout={max(stop - 20, 1)}"] if stop else []
    # Earlier tests can make an intern-table resize contaminate the traced peak.
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "no:timeout",
                *stack_dump,
                "--junitxml",
                str(report),
                f"{request.node.path}::{request.node.name}",
            ],
            capture_output=True,
            text=True,
            timeout=stop,
            env={**os.environ, _CHILD_NODE: request.node.nodeid},
            cwd=directory,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        output = [
            part.decode(errors="replace") if isinstance(part, bytes) else part or ""
            for part in (expired.stdout, expired.stderr)
        ]
        pytest.fail(
            f"The fresh child did not finish within {stop:.0f} s of this test's {budget} s timeout.\n{output[0][-4000:]}{output[1][-4000:]}"
        )
    assert completed.returncode == 0, completed.stdout[-4000:] + completed.stderr[-2000:]
    # Exit zero also covers skips; the report must identify the one measured case.
    cases = list(ET.parse(report).iter("testcase"))
    assert len(cases) == 1, "Expected one child memory measurement."
    case = cases[0]
    assert case.get("name") == request.node.name, "The child ran a different test."
    if (skipped := case.find("skipped")) is not None:
        pytest.skip(skipped.get("message") or "The child memory measurement was skipped.")
    return True
