"""Python's twin and the engine's twin of some cases, with what `probe_child` tells of both. A probe, not a test.

``probe_hosted.py LABEL LAYOUT FLIPS WATCHED WORDS CASE...``
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(given: list[str]) -> None:
    label, layout, flips, watched, words, *cases = given
    from write_conformance import cli

    shadowed = cases == ["shadowed"]
    if shadowed:
        sys.path.insert(0, str(HERE.parent / "native"))
        from test_shadowed_relation import served_cases
        from write_conformance.cases import BY_ID

        BY_ID.update({case.id: case for case in served_cases()})
        cases = ["unused"]

    def child(arguments: list[str], log: Path, hash_seed: str, seconds: int = 900) -> None:
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PROBE_FLIP": flips, "PROBE_TITLE": watched, "PROBE_SHADOWED": "1" if shadowed else ""}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(HERE / "probe_child.py"), *arguments], env=env, stdout=stream,  # noqa: S603
                                  stderr=subprocess.STDOUT, timeout=seconds, check=False)
        if done.returncode:
            raise RuntimeError(log.read_text(encoding="utf-8")[-3000:])

    cli._child = child
    out = Path(tempfile.mkdtemp())
    found = cli.run_fixture("open", layout, cases, cli.SERVED, out)
    print(f"##### {label} {layout} flips={flips or '-'}: {sum(1 for step in found.steps if step.diffs)} steps differ, broken {found.broken[:2]}")
    for step in found.steps:
        for diff in step.diffs:
            print("DIFF", ":".join(map(str, step.at)), diff.cls, "|", diff.example[:420])
    keep = words.split("|")
    for role in ("reference", "candidate"):
        lines = [line[6:] for line in (out / f"{role}.log").read_text(encoding="utf-8").splitlines()
                 if line.startswith("PROBE ") and any(word in line for word in keep)]
        print(f"--- {role}: {len(lines)} lines")
        print("\n".join(line[:520] for line in lines[:170]))


if __name__ == "__main__":
    main(sys.argv[1:])
