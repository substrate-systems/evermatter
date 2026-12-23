"""Saves of an uploaded file that the engine names otherwise than Python, and many odd saves that both make alike.

The comparison is that of `test_source_file_saves.py`: the cases run on two copies of one vault, and each reply, row and
file of the engine's save has to be Python's. A save that the engine hands to Python is no difference. The cases of this
file are not in the harness's own list, so its two processes start through this file (`python THIS child ...`).

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_hunt_S2b.py``.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import random
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from write_conformance import cases, cli, served
from write_conformance.cases import READ, SAVED, Case, Step
from write_conformance.cases_source_files import _keep
from write_conformance.score import Run, score

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

KIND = "app-note"
LAYOUT = "nested"
CHILD_SECONDS = 600


# --- the generated case -----------------------------------------------------------------------

#: No title here has a full-width apostrophe or a reference such as `&amp;` in other letter forms: the two tests of the
#: names below are about those.
WORDS = ["Buoy list", "kelp", "LAMP", "Straße", "naïve", "it's", "don’t", "1,000", "№ 5", "ﬁne", "½", "ropes—old", "“bell”",
         "a.b", "R&D", "🌱", "e\u0301clat", "[old]", "a|b", "true", "null", "K\u212a", "x" * 60]
STEMS = ["buoy list", "true", "1.5", "2026-03-10", "~", "- dash", "it's 'q'", "a, b", "ключ", "e\u0301", "é", "#1", "@at", "%25",
         "0x1F", "1_000", "a: b", "x" * 200, "[x]", "1:30", "a\u00a0b", "tail."]
SUFFIXES = [".csv", ".CSV", ".json", ".txt", ".log", ".md", ".yaml", ".dat", ".7z"]
BODIES = [b"a,b\n%d,2\n", b"text %d\r\nx\r\n", b'{"a": {"b": %d}}', b"\xff\xfe\x00%d", b"---\ntitle: x\n---\n# H %d\n"]
TYPES = ["text/csv", None, "text/plain; charset=utf-8", "a/b: c", "#x"]
FIELDS: dict[str, list[Any]] = {
    "url": ["https://a.invalid/x?utm_source=q", "HTTPS://A.invalid/x#f", "not a url", "https://\u00e9.invalid/a b", "true"],
    "tags": [["Tide", "a_b"], ["2024", "true"], ["o'x", "", " x "], ['q"r', "1.0"], ["- a", "#h", "null"], ["a: b", "é"]],
    "why": ["One\n\ntwo", " x \n", "x" * 280, "x" * 281, "> q", "---", "\\n \\1 $x", "\U0001f331" * 150],
    "domain": ["business", "health"],
    "projects": [["harbor"], ["harbor", "harbor"], []],
}


def _sources() -> list[Path]:
    """The pages that this run has kept."""
    return sorted(Path(os.environ["EVERMATTER_VAULT_PATH"]).rglob("Sources/**/2026-03-10-*.md"))


def _corrected(pick: float, text: str) -> Callable[[Any], dict[str, Any]]:
    """A text that corrects one of the pages."""
    def arguments(_replies: Any) -> dict[str, Any]:
        said = {"title": f"Correct {text}", "source_kind": KIND, "content": text}
        if pages := _sources():
            page = pages[int(pick * len(pages))]
            said["options"] = {"correction": {
                "supersedes": page.relative_to(os.environ["EVERMATTER_VAULT_PATH"]).as_posix(),
                "expected_hash": hashlib.sha256(page.read_bytes()).hexdigest(), "reason": "An invented slip"}}
        return said
    return arguments


def _planted(pick: float) -> Callable[[Any], dict[str, Any]]:
    """A file that only the disk holds, under the name that the next file with the title of a page would get."""
    def arguments(_replies: Any) -> dict[str, Any]:
        if pages := _sources():
            page = pages[int(pick * len(pages))]
            stem, dot, ending = page.name.removesuffix(".md").rpartition(".")
            taken = page.with_name(f"{stem}-2{dot}{ending}")
            if stem and not taken.exists():
                taken.write_bytes(b"planted")
        return {"page": cases.TIDE}
    return arguments


def generated(seed: int, count: int) -> Case:
    draw = random.Random(f"S2b {seed}")
    titles: list[str] = []
    steps: list[Step] = []
    for number in range(count):
        roll = draw.random()
        if roll < 0.1 and number > 2:
            steps.append(Step("save_source", _corrected(draw.random(), f"Corrected {number}."), SAVED))
        elif roll < 0.2 and number > 2:
            steps.append(Step("read_page", _planted(draw.random()), READ))
        else:
            if titles and draw.random() < 0.4:
                said = draw.choice(titles)
                title = draw.choice([said, said, said.upper(), f" {said} ", f"{said} 2"])
            else:
                title = " ".join(draw.choices(WORDS, k=draw.choice([1, 2, 2, 8])))
                titles.append(title)
            more = {name: draw.choice(values) for name, values in FIELDS.items() if draw.random() < 0.25}
            content = draw.choice(BODIES) % (seed * 1000 + number)
            steps.append(_keep(title, draw.choice(STEMS) + draw.choice(SUFFIXES), content,
                               content_type=draw.choice(TYPES), **more))
    return Case(f"save_source/hunt-{seed}", tuple(steps))


# --- the run ----------------------------------------------------------------------------------

CASES = {case.id: case for case in (
    Case("save_source/wide_apostrophe", (_keep("Harbor keeper\uff07s log", "keeper-log.csv", b"day\n1\n"),)),
    Case("save_source/wide_reference", (_keep("Rope \uff06amp\uff1b tar", "rope-list.csv", b"rope\n1\n"),)),
    generated(1, 9),
)}


def _child(arguments: list[str], log: Path, hash_seed: str) -> None:
    """`cli._child`, whose process also knows the cases of this file."""
    env = {**os.environ, "PYTHONHASHSEED": hash_seed,
           "PYTHONPATH": os.pathsep.join([str(cli.PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])}
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, __file__, "child", *arguments], env=env, stdout=stream,
                              stderr=subprocess.STDOUT, timeout=CHILD_SECONDS, check=False)
    assert done.returncode == 0, log.read_text(encoding="utf-8")[-3000:]


@pytest.fixture(scope="module")
def work(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Where both sides run, one after the other: the product names a vault's state after its path. The vault that each
    of them gets a copy of lies beside it."""
    out = tmp_path_factory.mktemp("hunt")
    _child(["--work", str(out / "run"), "--build", "open", "--layout", LAYOUT], out / "build.log", "0")
    (out / "run").rename(out / "base")
    return out / "run"


def _served(case: str, work: Path) -> tuple[Run, list[list[str]]]:
    """`cli.run_fixture` on the vault that is there: the comparison, and the paths that Python and the engine's side say
    they saved to."""
    recorded = {}
    for role, more in (("reference", []), ("candidate", ["--served", "--reference", str(work.parent / "reference.pickle")])):
        shutil.copytree(work.parent / "base", work, symlinks=True)
        file = work.parent / f"{role}.pickle"
        _child(["--work", str(work), "--out", str(file), "--case", case, "--unadvised", *more],
               work.parent / f"{role}.log", "1" if role == "reference" else "2")
        recorded[role] = pickle.loads(file.read_bytes())
        shutil.rmtree(work)
    paths = [[step["reply"]["path"] for step in recorded[role]["steps"] if step["at"][0] == case and "path" in step["reply"]]
             for role in recorded]
    return score("open", recorded["reference"], recorded["candidate"], cli.SERVED, LAYOUT), paths


def _differences(run: Run) -> list[str]:
    return [f"{step.at}: {diff.cls} {diff.example}"[:600] for step in run.steps for diff in step.diffs]


# --- the tests --------------------------------------------------------------------------------


def test_a_full_width_apostrophe_joins_the_words_of_the_name(work: Path) -> None:
    """A person saves a file with the title "Harbor keeper＇s log", with the apostrophe of a Japanese or Chinese keyboard.
    Python names it `harbor-keepers-log`, the engine `harbor-keeper-s-log`, so the file and its page lie under another
    name than the one that every other save of this title gets."""
    run, (python, engine) = _served("save_source/wide_apostrophe", work)
    assert python and engine == python
    assert (_differences(run), run.broken) == ([], [])


def test_a_character_reference_in_wide_letters_is_read_in_the_name(work: Path) -> None:
    """A person saves a file with the title "Rope ＆amp； tar", with a full-width `&` and `;`. Python makes them plain
    first, reads `&amp;` as a mark and names the file `rope-tar`. The engine looks for the reference in the title as it
    was typed, misses it, and names the file `rope-amp-tar`."""
    run, (python, engine) = _served("save_source/wide_reference", work)
    assert python and engine == python
    assert (_differences(run), run.broken) == ([], [])


def test_generated_saves_of_files_are_pythons(work: Path) -> None:
    """Odd titles, file names, types and fields, titles that are taken, corrected pages and names that only the disk
    holds. The engine has to make most of the saves, or the run compares nothing."""
    run, (python, engine) = _served("save_source/hunt-1", work)
    assert engine == python
    assert (_differences(run), run.broken) == ([], [])
    made = [step for step in run.steps if step.at.case == "save_source/hunt-1" and step.tool == "save_source"]
    assert sum(step.python_made is None for step in made) >= 5, [step.python_made for step in made]


if __name__ == "__main__" and sys.argv[1:2] == ["child"]:
    from write_conformance import child

    cases.BY_ID.update(CASES)
    raise SystemExit(child.main(sys.argv[2:]))
