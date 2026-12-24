"""The saves that `write_conformance.drawn` draws for a night on a copy of a real store, on a small invented vault.

A drawer that asks for what the engine hands back compares Python with itself, and nobody sees it in the morning."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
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


#: The kinds that draw a proposal and its save, and the first number of their cases: one that changes an entry.
OWN = (drawn._Draw.home_saved, drawn._Draw.carrier_saved, drawn._Draw.vocabulary_topic_saved)  # noqa: SLF001
FIRST = 1002


@pytest.fixture
def copy(tmp_path: Path) -> tuple[Path, Path]:
    # `_Draw` looks for its pages below a folder that only this layout has.
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", fixtures.NESTED], tmp_path / "build.log", "0")  # noqa: SLF001
    return built / "vault", built / "state"


def test_the_engine_makes_the_drawn_saves_of_homes_carriers_and_ties(tmp_path: Path, copy: tuple[Path, Path]):
    vault, state = copy
    draw = drawn._Draw(cli._copy_store(vault, state), 7)  # noqa: SLF001
    numbered = [(kind(draw, number), number) for number in range(FIRST, FIRST + 6) for kind in OWN]
    file = tmp_path / "cases.jsonl"
    file.write_text("".join(json.dumps({"id": f"{steps[-1]['tool']}/{at}", "steps": steps}) + "\n"
                            for at, (steps, _number) in enumerate(numbered)), encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=fixtures.NESTED,
                       candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    # The first case of each kind finds no entry to change, so it makes one before.
    assert not run.broken and len(saves) == len(numbered) + len(OWN), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [(step.at, step.python_made) for step in saves if step.python_made is not None] == []


def test_a_seed_draws_fifty_cases_of_each_kind_and_no_two_alike(tmp_path: Path, copy: tuple[Path, Path]):
    vault, state = copy
    store = cli._copy_store(vault, state)  # noqa: SLF001
    drawn_ones = [_fifty(store, kind) for kind in OWN]
    for cases in drawn_ones:
        assert len({json.dumps(steps) for steps in cases}) == 50
        assert all(len(steps) == 2 and steps[-1]["arguments"]["operation"] == "schema.save" for steps in cases)
    assert drawn_ones == [_fifty(store, kind) for kind in OWN]


def _fifty(store: Path, kind: Callable[..., drawn.Steps]) -> list[drawn.Steps]:
    draw = drawn._Draw(store, 3)  # noqa: SLF001
    return [kind(draw, number) for number in range(1000, 1050)]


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


#: Builds the vault of the other tests with pages that a row can cite: two that the service saved, two that another writer
#: left, and one whose custody Python keeps.
SOURCES = """
import sys
from pathlib import Path
from read_conformance import fixtures
from write_conformance import between, child
from write_conformance.cases import Edit, _letter

build, work = fixtures.build, Path(sys.argv[sys.argv.index("--work") + 1])

async def with_sources(call, name, layout):
    made = await build(call, name, layout)
    for title in ("Rope maker letter", "Sail maker letter"):
        saved = await call("save_source", {"title": title, "source_kind": "letter", "content": f"The {title} says that six coils lie there.\\n"})
        assert "error" not in saved.reply, saved.reply
    letters = [_letter(title, number) for title, number in (("Loft letter", 0xC1), ("Quay letter", 0xC2), ("Kept letter", 0xC3))]
    between.before(work / "vault", letters)
    between.with_writer(work / "vault", lambda writer: keep(writer))
    return made

def keep(writer):
    from evermatter import memory_refs, source_custody
    from evermatter.collection_store import preview
    (held,) = writer.connection.execute("SELECT sha256 FROM store_pages WHERE path LIKE '%/Kept letter.md'").fetchone()
    reference = memory_refs.memory_ref(f"00000000-0000-4000-8000-{0xC3:012x}")
    root = writer.root
    with preview.source_metadata_phase(root).source_metadata():
        source_custody.publish(root, source_custody.prepare_enrollment(root, reference=reference, source_hash=held))

fixtures.build = with_sources
raise SystemExit(child.main(sys.argv[1:]))
"""


def _with_sources(work: Path, layout: str) -> tuple[Path, Path]:
    path = os.pathsep.join([str(cli.PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])
    told = subprocess.run([sys.executable, "-c", SOURCES, "--work", str(work), "--build", OPEN, "--layout", layout],  # noqa: S603
                          env={**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": "0"}, capture_output=True, text=True, check=False)
    assert told.returncode == 0, told.stderr[-3000:]
    return work / "vault", work / "state"


def test_the_engine_makes_the_drawn_saves_of_many_rows(tmp_path: Path):
    """Catches a drawn call that Python refuses or that the engine hands back for a reason that nobody named, a store that
    differs after one, and a drawer that always draws the same kind of call."""
    # A vault whose pages stand at its root has no folder of notes, and without one nothing is drawn.
    layout = fixtures.NESTED
    vault, state = _with_sources(tmp_path / "built", layout)
    store = cli._copy_store(vault, state)  # noqa: SLF001
    many = drawn._Draw(store, 7)  # noqa: SLF001
    drawn_ones = [many.rows_saved_together(number) for number in range(1000, 1050)]
    assert len({json.dumps(steps) for steps in drawn_ones}) == 50 and {len(steps) for steps in drawn_ones} == {2}
    calls = [steps[-1]["arguments"]["arguments"] for steps in drawn_ones]
    assert {len(call["rows"]) for call in calls} >= {1, 12} and max(len(call["rows"]) for call in calls) == 12
    assert all("source" in call or all("source" in row for row in call["rows"]) for call in calls)

    draw, lines = drawn._Draw(store, 7), []  # noqa: SLF001
    for number in range(1000, 1015):
        lines.append(json.dumps({"id": f"manage_memory/{number}", "steps": draw.rows_saved_together(number)}))
    file = tmp_path / "cases.jsonl"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(lines), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    kept = [step.python_made for step in saves if step.python_made is not None]
    # A page whose custody Python keeps, and a row that cited one before. The engine makes four of five at the least.
    assert {*kept} == {"page_unported"} and len(kept) * 5 <= len(saves), kept
    assert run.commits["core"] >= len(saves) - len(kept) > 0, run.commits
