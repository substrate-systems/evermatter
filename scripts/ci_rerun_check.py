"""Run each test that passed only on its in-worker rerun again, alone, in a new process.

usage: ci_rerun_check.py RERAN_FILE JUNIT_STEM -- PYTEST_COMMAND...

A rerun in a warm worker hides a failure that only the first call in a process
shows, such as a cache that is wrong when cold. Each test in RERAN_FILE runs as
PYTEST_COMMAND plus its node id, with its junit at JUNIT_STEM-fresh-N.xml. A test
that passes is a flake; one that fails is a breakage and fails this check. The
outcome goes to the log and, as Markdown, to the job summary. A missing or empty
file passes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    reran_file, junit_stem, separator, *command = argv
    if separator != "--" or not command:
        raise SystemExit(__doc__)
    path = Path(reran_file)
    tests = list(dict.fromkeys(filter(None, path.read_text(encoding="utf-8").splitlines()))) if path.is_file() else []
    if not tests:
        return 0
    broken = [
        test
        for number, test in enumerate(tests, 1)
        if subprocess.run([*command, test, f"--junitxml={junit_stem}-fresh-{number}.xml"]).returncode != 0
    ]
    flakes = [test for test in tests if test not in broken]
    summary = "".join(
        f"### {title} ({len(group)})\n\n" + "".join(f"- `{test}`\n" for test in group) + "\n"
        for title, group in (
            ("Tests that passed only on their rerun", flakes),
            ("Tests that failed in a new process after passing their rerun", broken),
        )
        if group
    )
    print(summary)
    if job_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(job_summary, "a", encoding="utf-8") as out:
            out.write(summary)
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
