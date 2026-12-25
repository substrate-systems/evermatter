"""Fetch the test times that CI measured, and merge the times of a Full run into them.

No commit holds a measured time of the tests under `tests/`. The `test-times` job of a Full run on
`main` (`ci.yml`) merges the times of the test jobs that passed into the last published ones and
publishes the result as an artifact:

    python3 scripts/refresh_test_durations.py test-times.json test-times

`scripts/ci_change_scope.py` and `scripts/test_change.py` read that artifact through `recorded_times`.
The times only size an estimate, so a reader without them goes on. The job stops instead when it
cannot read the last ones, because its artifact would replace them.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = "test-times"
#: The largest file that counts as test times, far above what the suite needs.
MAX_BYTES = 32 * 1024**2
#: No test takes a day. The limit also keeps every sum of times finite.
MAX_SECONDS = 24 * 3600
#: How long a fetched copy serves without a new request. The Full tier runs every night.
COPY_SECONDS = 24 * 3600
#: No request may hold up a job or a local run for longer than this.
REQUEST_SECONDS = 20


class NoTimes(ValueError):
    """There is an answer or a file, and it holds no usable test times."""


def valid_times(raw: bytes) -> dict[str, float]:
    """The times in a file, or `NoTimes` unless each test id has a number from 0 to `MAX_SECONDS`."""
    if len(raw) > MAX_BYTES:
        raise NoTimes("the file is too large")
    try:
        times = json.loads(raw)
        valid = isinstance(times, dict) and all(
            # `true` is an int in Python.
            "::" in test and type(seconds) in (int, float) and 0 <= seconds <= MAX_SECONDS
            for test, seconds in times.items()
        )
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        raise NoTimes("the file does not hold test times")
    return times


def newest(artifacts: list[dict]) -> dict | None:
    """The newest usable artifact of a run on this repository's `main`.

    A fork can have a branch `main` and an artifact of the same name, and a pull request can upload one too.
    """
    own = [
        artifact for artifact in artifacts
        if artifact["name"] == ARTIFACT and not artifact["expired"] and artifact["size_in_bytes"] <= MAX_BYTES
        and (run := artifact["workflow_run"]) and run["head_branch"] == "main"
        and run["head_repository_id"] == run["repository_id"]
    ]
    return max(own, key=lambda artifact: artifact["created_at"], default=None)


def _get(path: str) -> bytes:
    # gh fills in the repository of this checkout.
    done = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/actions/artifacts{path}"], cwd=ROOT,
                          capture_output=True, timeout=REQUEST_SECONDS)
    if done.returncode:
        raise OSError(" ".join(done.stderr.decode(errors="replace").split())[:200])
    return done.stdout


def published_times() -> dict[str, float]:
    """The times in the newest usable artifact, or `NoTimes` when GitHub answers and has none."""
    artifact = newest(json.loads(_get(f"?name={ARTIFACT}&per_page=100"))["artifacts"])
    if artifact is None:
        raise NoTimes("no Full run on main has published any")
    with zipfile.ZipFile(io.BytesIO(_get(f"/{artifact['id']}/zip"))) as archive:
        with archive.open(f"{ARTIFACT}.json") as file:
            return valid_times(file.read(MAX_BYTES + 1))


def recorded_times(copy: Path) -> dict[str, float]:
    """CI's times: from `copy` while it is new, else fetched into it, else the old copy, else none."""
    kept: dict[str, float] = {}
    try:
        kept = valid_times(copy.read_bytes())
        if time.time() - copy.stat().st_mtime < COPY_SECONDS:
            return kept
    except (OSError, ValueError):
        pass  # No copy, or a broken one.
    try:
        times = published_times()
    except Exception as error:  # noqa: BLE001 - an estimate never fails its reader, whatever GitHub or gh answers.
        use = "this run uses its last copy" if kept else "each test counts as one without a recorded time"
        # Not on stdout, which carries the readers' results.
        print(f"No new test times from CI, so {use}: {error}", file=sys.stderr)
        return kept
    try:
        copy.parent.mkdir(parents=True, exist_ok=True)
        partial = copy.with_suffix(f".{os.getpid()}")
        partial.write_text(json.dumps(times), encoding="utf-8")
        partial.replace(copy)
    except OSError:
        pass  # A sandbox may refuse the folder. The next run fetches again.
    return times


def merged(last: dict[str, float], measured: dict[str, float], root: Path = ROOT) -> dict[str, float]:
    """The measured times, plus the last ones of the test functions that still exist and did not run."""
    # A function that ran keeps only its measured cases, because an old case may be gone.
    ran = {test.split("[")[0] for test in measured}
    # A class can inherit a test from another module, so the name may stand in any of them.
    names = {name for path in (root / "tests").rglob("*.py")
             for name in re.findall(r"def (test\w*)", path.read_text(encoding="utf-8", errors="replace"))}
    kept = {test: seconds for test, seconds in last.items()
            if (function := test.split("[")[0]) not in ran
            and (root / test.split("::")[0]).is_file() and function.split("::")[-1] in names}
    return kept | measured


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path, help="the file to publish")
    parser.add_argument("measured", type=Path, help="the folder with the times that each test job measured")
    args = parser.parse_args(argv)
    measured: dict[str, float] = {}
    for path in sorted(args.measured.rglob("*.json")):
        measured |= valid_times(path.read_bytes())
    if not measured:
        print("No test job passed with new times, so the last published ones stay in use.")
        return 0
    try:
        last = published_times()
    except NoTimes as error:
        print(f"This run starts a new list: {error}")
        last = {}
    except Exception as error:  # Publishing now would drop the times of the tests that did not run.
        raise SystemExit(f"::error::The last test times could not be read, so this run publishes none: {error}") from error
    times = merged(last, measured)
    args.output.write_text(json.dumps(times, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(times)} test times, {len(measured)} of them new")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
