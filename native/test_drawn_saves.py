"""The saves that `write_conformance.drawn` draws for a night on a copy of a real store, on a small invented vault.

A drawer that asks for what the engine hands back compares Python with itself, and nobody sees it in the morning."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from read_conformance import fixtures
from write_conformance import cli, drawn, served
from write_conformance.cases import OPEN
from write_conformance.score import OPENING

pytestmark = [
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
    pytest.mark.timeout(1500),
]


@pytest.mark.parametrize("layout", fixtures.LAYOUTS)
def test_the_engine_makes_the_drawn_saves_of_whole_collections_and_registries(tmp_path: Path, layout: str):
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    draw = drawn._Draw(cli._copy_store(vault, state), 7)  # noqa: SLF001
    lines = []
    for number in range(1000, 1012):
        kind = draw.new_collection if number % 2 else draw.vocabulary
        steps = kind(number)
        lines.append(json.dumps({"id": f"{steps[-1]['tool']}/{number}", "steps": steps}))
    asked = {json.loads(line)["steps"][-1]["arguments"]["arguments"].get("subject") for line in lines}
    assert asked == {None, *drawn._REGISTRIES}, "no save of one of the registries is drawn"  # noqa: SLF001
    file = tmp_path / "cases.jsonl"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(lines), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [(step.at, step.python_made) for step in saves if step.python_made is not None] == []
