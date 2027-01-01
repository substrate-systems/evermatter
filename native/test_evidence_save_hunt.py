"""A hunt through the saves of evidence: random stores and calls, made by Python alone and by the engine behind its door.

Both twins start from copies of one vault at one path and run the same steps, each in a process of its own. The
comparison is that of `write_conformance`: every table, file, log line and reply after each step. Three steps of this
file's own come on top: a loose file or folder that a person puts into the vault, the page of a save that another
writer changes or removes, and the tree of the evidence with the mode of each entry, which the comparison does not see.

Two of the tests are single cases: a text with a line separator, and a log that has to rotate.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_evidence_save_hunt.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import pickle
import random
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))

LAYOUTS = {"root": "", "nested": "Knowledge Base/"}
CASE = "save_evidence/hunt"
#: The steps that this file adds to the tools.
DISK, PAGE, TREE = "a person's file", "another writer's page", "the tree"


# --- the child: one twin ----------------------------------------------------------------------


def _own_step(vault: Path, tool: str, given: Mapping[str, Any]) -> Any:
    """Do a step that is no tool's, and return what it saw."""
    from write_conformance import between

    from evermatter.vault_store import write

    if tool == DISK:
        path = vault / given["path"]
        if given["text"] is None:
            path.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(given["text"].encode())
        return None
    if tool == TREE:
        return {path.relative_to(vault).as_posix(): oct(path.lstat().st_mode)
                for path in vault.rglob("*") if "Evidence" in path.relative_to(vault).parts}

    def work(writer: Any) -> None:
        page, old = given["page"], given["old"]
        row = writer.connection.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (page,)).fetchone()
        if row is None:
            return
        if old is not None:
            put = write.PagePut(page, row[0].replace(old, given["new"], 1).encode())
            change = write.StoreChange(write.Origin.GOVERNED, "another writer", puts=(put,))
        else:
            file = page.removesuffix(".md")
            change = write.StoreChange(write.Origin.GOVERNED, "another writer", deletes=(write.PageDelete(page),),
                                       binary_deletes=(write.BinaryDelete(file),))
        write.commit(writer, change)

    between.with_writer(vault, work)
    return None


def child(argv: list[str]) -> int:
    """`write_conformance.child` with the case of the file ``argv[0]`` and the steps that are no tool's."""
    from read_conformance.serve import Outcome
    from write_conformance import candidate, cases
    from write_conformance import child as one_twin

    steps = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    if steps:
        cases.BY_ID[CASE] = cases.Case(CASE, tuple(
            cases.Step(step["tool"], step["arguments"], cases.SAVED, False, tuple(cases.Edit(*edit) for edit in step.get("meanwhile", ())))
            for step in steps))
    product = candidate.Python.call

    async def call(self: Any, at: Any, step: Any, arguments: Mapping[str, Any]) -> Any:
        if step.tool not in (DISK, PAGE, TREE):
            return await product(self, at, step, arguments)
        vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
        try:
            return Outcome(False, {"seen": await asyncio.to_thread(_own_step, vault, step.tool, arguments)})
        except (OSError, ValueError) as error:  # such as a file where the step needs a folder
            return Outcome(False, {"left undone": type(error).__name__})

    candidate.Python.call = call
    return one_twin.main(argv[1:])


if __name__ == "__main__":
    raise SystemExit(child(sys.argv[1:]))

import pytest  # noqa: E402
from write_conformance import compare, image, served  # noqa: E402
from write_conformance.score import Run, score  # noqa: E402

from evermatter import save_audit  # noqa: E402

pytestmark = [
    pytest.mark.timeout(600),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]


# --- the twins --------------------------------------------------------------------------------


@dataclass
class Twins:
    """What the two recorded: ``run`` compares them step by step."""

    run: Run
    python: dict[str, Any]
    engine: dict[str, Any]

    @property
    def refused(self) -> Counter[str]:
        """How often the engine handed a save of evidence back, by its reason."""
        return Counter(step.python_made for step in self.run.steps if step.tool == "save_evidence" and step.python_made)

    @property
    def made(self) -> int:
        return sum(step.tool == "save_evidence" and step.python_made is None for step in self.run.steps)

    def differences(self) -> list[str]:
        """Each difference that a person or a reader of the store could see, with its step."""
        found = [line for line in self.run.broken if "the reply says saved" not in line]
        for step in self.run.steps:
            for diff in step.diffs:
                # Python proves its own saves nowhere: a call that finds the bytes saved already writes no row.
                is_unproved = step.python_made and diff.cls == "unproved"
                # How far the database file may still grow. It follows the file's free pages.
                is_growth = diff.cls.endswith("store_pages.target_bytes:value")
                if not is_unproved and not is_growth:
                    found.append(f"step {step.at.step}, made by {step.python_made or 'the engine'}: {diff.cls} {diff.example[:300]}")
        return found


def _spawn(folder: Path, name: str, arguments: list[str], env: Mapping[str, str], steps: list[dict[str, Any]]) -> None:
    given, log = folder / f"{name}.json", folder / f"{name}.log"
    given.write_text(json.dumps(steps), encoding="utf-8")
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, __file__, str(given), *arguments], cwd=ROOT, stdout=stream,  # noqa: S603
                              stderr=subprocess.STDOUT, env={**os.environ, **env}, timeout=500, check=False)
    assert done.returncode == 0, log.read_text(encoding="utf-8")[-3000:]


@pytest.fixture(scope="module")
def vault(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    """The folder that holds the built vault of a layout. It is built once, when a test first asks for it."""

    @cache
    def built(layout: str) -> Path:
        folder = tmp_path_factory.mktemp(f"hunt-{layout}")
        _spawn(folder, "build", ["--work", str(folder / "work"), "--build", "open", "--layout", layout], {}, [])
        (folder / "work").rename(folder / "base")
        return folder

    return built


@pytest.fixture(scope="module", params=LAYOUTS)
def layout(request: pytest.FixtureRequest, vault: Callable[[str], Path]) -> str:
    """Each layout, with its vault built before the test starts."""
    vault(request.param)
    return request.param


@pytest.fixture
def twins(vault: Callable[[str], Path]) -> Callable[..., Twins]:
    """Run steps on two copies of the vault, which stand at one path one after the other: state is named by it."""

    def run(layout: str, steps: list[dict[str, Any]], env: Mapping[str, str] | None = None) -> Twins:
        folder, recorded = vault(layout), {}
        for role, options in {"python": [], "engine": ["--served", "--reference", str(folder / "python.pickle")]}.items():
            shutil.copytree(folder / "base", folder / "work", symlinks=True)
            try:
                file = folder / f"{role}.pickle"
                _spawn(folder, role, ["--work", str(folder / "work"), "--out", str(file), "--unadvised", "--case", CASE, *options],
                       env or {}, steps)
                recorded[role] = pickle.loads(file.read_bytes())  # noqa: S301 - this test's own child wrote it
            finally:
                shutil.rmtree(folder / "work")
        for twin in recorded.values():
            for step in twin["steps"]:
                step["changed"] = _renamed(step["changed"])
        for step in recorded["python"]["steps"]:
            step["expect"] = step["says"]  # whatever Python does is right here
        return Twins(score("open", recorded["python"], recorded["engine"], "served", layout), **recorded)

    return run


@pytest.fixture(autouse=True)
def bytes_that_are_no_pickle(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison opens each value that starts as a pickle does. One random secret in 256 starts so too."""
    plain = image.taken_apart

    def taken_apart(values: dict[str, Any], *, is_file: bool) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for name, value in values.items():
            try:
                found.update(plain({name: value}, is_file=is_file))
            except (pickle.UnpicklingError, ValueError, EOFError, KeyError, IndexError):
                found[name] = value
        return found

    monkeypatch.setattr(compare, "taken_apart", taken_apart)


def _renamed(changed: dict[Any, Any]) -> dict[Any, Any]:
    """The rows of a step, with a number for each name that SQLite itself drew for a removed page."""
    found: dict[Any, Any] = {}
    seen: Counter[str] = Counter()
    for at, row in sorted(changed.items(), key=lambda pair: (pair[0].table, repr(pair[1]) if pair[1] is None else repr(pair[1][:2]))):
        if at.table in ("sensitivity_retired", "sensitivity_retired_unknown") and row is not None:
            drawn = [part for part in row if isinstance(part, str) and len(part) == 32 and part in at.key]
            rest = repr([part for part in row if part not in drawn])
            seen[at.table + rest] += 1
            new = {part: f"{rest} {seen[at.table + rest]}" for part in drawn}
            at, row = type(at)(at.sink, at.table, tuple(new.get(part, part) for part in at.key)), tuple(new.get(part, part) for part in row)
        found[at] = row
    return found


def _save(name: str, text: str, **more: str) -> dict[str, Any]:
    return {"tool": "save_evidence", "arguments": {"scope": "Harbor watch", "category": "Lamp logs", "name": name, "text": text, **more}}


# --- the differences --------------------------------------------------------------------------


def test_the_audit_reads_the_save_of_a_text_with_a_line_separator(twins: Any) -> None:
    """A person pastes a letter that has U+2028 in it, as many editors and chat programs write for a line break.

    The save itself is right. But a daily audit that cannot read it counts the save under ``journal_unreadable``, checks
    none of its pages, and calls the whole day ``incomplete``.
    The engine's journal has each entry on a line of its own and keeps U+2028 as it is, which JSON allows
    (`save/journal.rs`: `begin`, `keep`), so `str.splitlines` would cut there and at U+0085. A replaced page with such a mark, such as ``log.md``, does the same to every
    later save.
    """
    found = twins("root", [_save("pasted letter.txt", "Dear harbor,\u2028the ice is thin.\n")])
    assert (found.made, found.differences()) == (1, []), "the engine made this save, and as Python does"
    audit = found.engine["audit"]
    assert audit["saves_unread"] == {}
    assert audit["state"] in save_audit.SOUND


def test_the_log_rotates_at_the_size_that_the_owner_set(twins: Any) -> None:
    """An owner lowers ``EVERMATTER_LOG_ROTATE_BYTES``, so that the activity log stays short.

    A save that takes ``log.md`` past that size moves the oldest entries to ``_archive/logs``. The engine knows only the
    size that the product sets, so the save is Python's.
    """
    found = twins("root", [_save("tide count.txt", "Nine wicks were counted.\n")], {"EVERMATTER_LOG_ROTATE_BYTES": "600"})

    def archives(twin: dict[str, Any]) -> set[str]:
        return {str(at.key[0]) for step in twin["steps"] for at in step["changed"]
                if at.table == "store_pages" and "_archive/logs/" in str(at.key[0])}

    assert archives(found.python), "Python rotates the log here"
    assert found.refused or archives(found.engine) == archives(found.python), "the engine saved and rotated nothing"


# --- the generator ----------------------------------------------------------------------------

SCOPES = ["Pier office", "Tide & tar", "Évents café", "港口 記錄", "O'Brien [old]", "a, b", "true", "2024-01-02", "Sources", "Templates",
          "#1 crew", "{pier}", "-dash rope", "~tilde", "0x1F", "Straße", "İstanbul", "ΣΑΣ", "1_000", "Trash", "x" * 120]
CATEGORIES = ["Lamp logs", "Œuvre", "1", "yes", "~", "key; value", "“quoted”", "="]
STEMS = ["tide table", "bell.watch", "mast (2)", "港口", "naïve list", "true", "2024-02-30", "index", "a, b", "[x]", "Fog — hours", "log",
         "#7", "bell #2", "e\u0301clair", "½ rope", "&amp;", "a  b", "`q`", "@pier", "!a", "tide.md", "x" * 200]
ENDINGS = [".txt", ".txt", ".TXT", ".log", ".html", ".htm", ".text", ".srt", ".md", ".csv", ""]
PARTS = ["The tide table hung by the door.", "The letter of Dr. Kelp on the 3. Mai asks for oil.", "Bells rang all night! Who came?",
         "## Observations\n- [finding] The rope is worn #harbor", "- [decision] Buy rope (soon) #pier ^rope-one",
         "## Relations\n- relates_to Harbor tide log", "---", "```\ncode [x]\n```", "| a | b |\n|---|---|\n| 1 | 2 |",
         "Marlowe Tide Cooperative paid on 2026-03-09.", "## Extracted text", "<!-- a comment -->", "due: 2026-04-01",
         "Rope: \"new\" # not old", "\ttabbed\tline", "a\n\n\n\nb", "- [ ] a task", "Straße ẞ İ ı", "\u00a0nbsp\u2003em", "Rope " * 60,
         "## [2026-01-01] note | Fake entry\n\n> nothing", "e\u0301te\u0301 \u200d 👩‍👧"]
TITLES = ["Order of new wicks", " Order  of\tnew   wicks ", "true", "null", "2024-01-01", "1:30", "1e5", "'quoted'", "a: b", "a #b", "- x", "[a]",
          "&a", "~", "é" * 120, "x" * 121, "", "  ", "Harbor tide log", "a\nb", ".5", "12345678901234567890123", "👩‍👧 pair"]
TEXTS = ["Nine wicks\r\n\r\nand two were wet\n", "\ufeffbom first\n", "a\rb\r", "---\ntitle: x\n---\nbody\n", "[[Harbor tide log]]\n",
         "<p>High water</p>\n", "\x0c\x0b", "{\"a\": 1}\n", "4111 1111 1111 1111\n"]


def generate(seed: str, layout: str, count: int) -> list[dict[str, Any]]:
    """The steps that ``seed`` draws: saves of evidence, and between them what other hands do to the vault.

    No other writer changes a saved page here: the store settles only half a minute after that. The last test does it.
    """
    draw = random.Random(seed)  # noqa: S311 - the same steps for the same seed
    tree = f"{LAYOUTS[layout]}Evidence/"
    scopes, categories = [*draw.sample(SCOPES, 2), "Harbor watch"], draw.sample(CATEGORIES, 2)
    steps: list[dict[str, Any]] = []
    saves: list[dict[str, str]] = []

    def save() -> dict[str, str]:
        number = draw.randint(1, 10**6)
        text = draw.choice(TEXTS) if draw.random() < 0.3 else "\n".join(draw.sample(PARTS, draw.randint(1, 3)))
        given = {"scope": draw.choice(scopes), "category": draw.choice(categories),
                 "name": f"{draw.choice(STEMS)} {number % 90}{draw.choice(ENDINGS if draw.random() < 0.1 else ENDINGS[:8])}",
                 "text": f"{text}{number}" + draw.choice(["", "\n", "\r\n", "\n\n\n"])}
        if draw.random() < 0.6:
            given["description"] = draw.choice(["", " ", "\n"]) + draw.choice([" ", "\n", "\n\n"]).join(draw.sample(PARTS, draw.randint(1, 3)))
        if draw.random() < 0.4:
            given["title"] = draw.choice(TITLES)
        if draw.random() < 0.15:
            given["domain"] = draw.choice(["equipment", "health", "travel"])
        return given

    while len(steps) < count:
        if not saves or draw.random() < 0.7:
            given = save()
            if saves and draw.random() < 0.15:  # a call again, or one that differs from it in one word
                other = draw.choice(saves)
                given = draw.choice([other, {**other, "name": given["name"]}, {**given, "name": other["name"].swapcase()},
                                     {**given, "name": unicodedata.normalize("NFD", other["name"])}])
            step = {"tool": "save_evidence", "arguments": given}
            if len(saves) == 1:  # another writer commits while the save waits for its turn
                given = step["arguments"] = {"scope": "Harbor watch", "category": categories[0], "name": "hand count.txt", "text": "By hand.\n"}
                text = "---\ntype: insight\ntitle: Another hand\n---\n# Another hand\n\nA page about hand count.txt\n"
                step["meanwhile"] = [["Another hand", None, text, None]]
            saves.append(given)
            steps.append(step)
            continue
        given = draw.choice(saves)
        if draw.random() < 0.5:
            path = f"{tree}{draw.choice(scopes)}/{draw.choice(categories)}/loose {draw.randint(1, 9)}.txt"
            steps.append({"tool": DISK, "arguments": {"path": path, "text": given["text"]}})
        else:
            steps.append({"tool": DISK, "arguments": {"path": f"{tree}{draw.choice(scopes)}/New {draw.randint(1, 9)}", "text": None}})
    return [*steps, {"tool": TREE, "arguments": {}}]


#: Seeds of longer runs, with a comma between them. Without it one short run is made.
SEEDS = [seed for seed in os.environ.get("EVERMATTER_HUNT_SEEDS", "").split(",") if seed]


@pytest.mark.parametrize("seed", SEEDS or ["harbor watch"])
def test_random_saves_of_evidence_leave_what_python_leaves(twins: Any, layout: str, seed: str) -> None:
    """A row, a byte, a mode or an answer that the engine gives and Python does not, in one run of the generator."""
    found = twins(layout, generate(f"{seed} {layout}", layout, 40 if SEEDS else 10))
    assert found.differences() == []
    seen = [step for step in found.python["steps"] if step["tool"] == TREE]
    assert seen and seen[0]["reply"]["seen"], "the run compared no tree of evidence"
    assert found.made >= 3, f"the run compared next to nothing: the engine refused {dict(found.refused)}"
    audit = found.engine["audit"]
    assert (audit["state"] in save_audit.SOUND, audit["saves_unread"]) == (True, {}), audit


def test_evidence_that_was_corrected_or_removed_is_saved_again_as_python_does(twins: Any) -> None:
    """A save that is lost, or taken for a page that is gone, after its correction was removed or its header has a key twice."""
    tree = "Evidence/Harbor watch/Lamp logs/"

    def page(name: str, old: str | None, new: str = "") -> dict[str, Any]:
        return {"tool": PAGE, "arguments": {"page": f"{tree}{name}.md", "old": old, "new": new}}

    corrected = "ingested_into: []\nstatus: superseded\nsuperseded_by: \"[[new count.txt]]\"\n"
    found = twins("root", [
        _save("old count.txt", "Nine wicks.\n", title="Order of wicks"), _save("new count.txt", "Ten wicks.\n", title="Order of new wicks"),
        page("old count.txt", "ingested_into: []\n", corrected), page("new count.txt", None),
        _save("third count.txt", "Ten wicks.\n", title="Order of new wicks"), _save("fourth count.txt", "Four wicks.\n", title="Order of wicks"),
        page("third count.txt", "type: source\n", f"type: source\nbinary_sha256: {'0' * 64}\n"),
        _save("fifth count.txt", "Ten wicks.\n"), _save("new count.txt", "Six wicks.\n"), {"tool": TREE, "arguments": {}},
    ])
    assert found.differences() == []
    assert found.made >= 4, dict(found.refused)
