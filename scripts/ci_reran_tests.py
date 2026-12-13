"""Print the tests that passed only on their pytest-rerunfailures rerun, as Markdown.

usage: ci_reran_tests.py JUNIT_XML

A rerun test appears as more than one testcase with the same classname and name. It is a
flake when its last testcase holds no failure or error; one that failed every time is a
failure and is not listed. Prints nothing when the file is missing or no test reran.
"""

import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path


def flakes(junit: Path) -> list[tuple[str, str]]:
    if not junit.is_file():
        return []
    runs: dict[tuple[str, str], list[bool]] = {}
    for case in ElementTree.parse(junit).iter("testcase"):
        failed = case.find("failure") is not None or case.find("error") is not None
        runs.setdefault((case.get("classname") or "", case.get("name") or ""), []).append(failed)
    return sorted(key for key, outcomes in runs.items() if len(outcomes) > 1 and not outcomes[-1])


if __name__ == "__main__":
    tests = flakes(Path(sys.argv[1]))
    if tests:
        print(f"### Tests that passed only on their rerun ({len(tests)})\n")
        print("\n".join(f"- `{classname}::{name}`" for classname, name in tests))
