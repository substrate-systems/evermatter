"""New notes as people send them, made by Python and by the engine: five shapes on which the two can differ, and a generator
of random ones.

The first tests serve each shape twice through the service's own door, by Python and by the engine (`write_conformance`,
candidate `served`), in both layouts. The engine may give such a call back. The shapes come in a new note, and also in one
that takes the place of another and in an append. The last test makes random notes in random small vaults, has the engine
plan what Python saved (`note_captures`), and compares every row, file and answer.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_new_note_hunt.py``. The generator builds the engine's test binary
with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names. ``NEW_NOTE_SEEDS=5,6 NEW_NOTE_CALLS=45`` makes its
run longer. Run as a program, the file is the child that serves the cases.
"""

from __future__ import annotations

import json
import os
import pickle
import random
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "benchmarks")]

import test_note_plans as plans  # noqa: E402
from test_note_plans import LAYOUTS, UNIT, binary, declared, page, placed, row  # noqa: E402, F401
from write_conformance import cases, child, cli, planned, served  # noqa: E402

pytestmark = pytest.mark.timeout(900)
#: The file with the calls of a child, and the tool of a step in which another program changes the vault.
CASES, ANOTHER = "NEW_NOTE_CASES", "another_writer"
CREATE = "create_note"


def _cases(file: Path) -> list[cases.Case]:
    """The calls of a JSONL file. Unlike `cases.saves`, a step may be another writer's edits."""
    made = []
    for line in file.read_text(encoding="utf-8").splitlines():
        given = json.loads(line)
        made.append(cases.Case(given["id"], [cases.Step(
            step["tool"], partial(cases._filled, step.get("arguments", {})),
            cases.READ if step["tool"] == ANOTHER else step.get("expect", cases.SAVED),
            meanwhile=tuple(cases.Edit(*each) for each in step.get("edits", ())),
        ) for step in given["steps"]]))
    return made


def _write(file: Path, steps: dict[str, list[dict[str, Any]]], layout: str) -> None:
    file.write_text("".join(json.dumps({"id": f"{CREATE}/{name}", "steps": [
        {**step, "arguments": placed(layout, step.get("arguments", {}))} for step in each
    ]}) + "\n" for name, each in steps.items()), encoding="utf-8")


@pytest.fixture(scope="module")
def vaults(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """For each layout a folder with the fixture vault under ``kept``. The product names a vault's state after its path,
    so a run works on a copy at ``run``, where the vault was built, and one run of a layout comes after another."""
    def build(layout: str) -> Path:
        place = tmp_path_factory.mktemp(f"vault-{layout}")
        plans.ran([sys.executable, "-m", "write_conformance", "child", "--work", str(place / "run"), "--build", cases.OPEN,
                   "--layout", layout], {**os.environ, "PYTHONHASHSEED": "0"})
        (place / "run").rename(place / "kept")
        return place

    with ThreadPoolExecutor(len(LAYOUTS)) as pool:
        return dict(zip(LAYOUTS, pool.map(build, LAYOUTS), strict=True))


# --- The five shapes, seen from the service's door ---------------------------------------------------------------------


def _step(title: str, content: str = "Seen from the pier.", *, expect: str = cases.SAVED, **more: Any) -> dict[str, Any]:
    tool, arguments, _ = page(title, content, **more)
    return {"tool": tool, "arguments": arguments, "expect": expect}


def _instead(older: str, title: str, content: str = "Seen from the pier.", *, expect: str = cases.SAVED, **more: Any,
             ) -> list[dict[str, Any]]:
    """An ordinary note, and another one that takes its place."""
    newer = _step(title, content, expect=expect, **more)
    arguments = {"note": older, "why": "An invented change.", **newer["arguments"]}
    return [_step(older), {**newer, "tool": "supersede_note", "arguments": arguments}]


def _append(title: str, content: str, *, expect: str = cases.SAVED) -> dict[str, Any]:
    arguments = {"operation": "files.append", "arguments": {"path": f"Insights/{title}.md", "content": content}}
    return {"tool": "manage_memory", "arguments": arguments, "expect": expect}


CRANE = "- [finding] The crane is green ^crane"
RED = "\n\n## Decision\n- id: quay\n\nPaint it red. ^crane"
SHAPES = {
    "hub": [_step("Quarry road map", tags=["hub"])],
    "linked_tag": [_step("Quarry gate notes", tags=["[[tide]]"])],
    "nul": [_step("Quarry lamp notes", "The lamp\x00 is lit.", expect="INVALID_DRAFT_SOURCE")],
    "one_name_twice": [_step(
        "Quarry crane notes", CRANE + RED, units="", expect="DUPLICATE_SEMANTIC_ANCHOR")],
    "names_itself": [_step("Quarry stone list", "This is the [[Quarry stone list]].")],
}
#: The same shapes in the other commands that can hold them. An edit has its own in `test_note_plans`. A page with a NUL
#: comes last, because Python keeps it.
ELSEWHERE = {
    # Python takes no snapshot as the note that follows another.
    "instead_hub": _instead("Quarry path map", "Quarry path chart", tags=["#Snapshot"], expect="INACTIVE_SUCCESSOR"),
    "instead_linked_tag": _instead("Quarry fence notes", "Quarry fence rules", tags=["[[tide]]"]),
    "instead_nul": _instead("Quarry bell notes", "Quarry bell rules", "The bell\x00 rings.", expect="INVALID_DRAFT_SOURCE"),
    "instead_one_name_twice": _instead(
        "Quarry winch notes", "Quarry winch rules", CRANE + RED, units="", expect="DUPLICATE_SEMANTIC_ANCHOR"),
    "instead_names_itself": _instead("Quarry slate list", "Quarry slate table", "This is the [[Quarry slate table]]."),
    "append_one_name_twice": [_step("Quarry hoist notes", CRANE, units=""), _append(
        "Quarry hoist notes", RED[1:] + "\n", expect="DUPLICATE_SEMANTIC_ANCHOR")],
    "append_nul": [_step("Quarry sand notes"), _append("Quarry sand notes", "\nThe sand\x00 is wet.\n")],
}


class Made(NamedTuple):
    """One call as Python and as the engine's service served it."""

    python: dict[str, Any]
    engine: dict[str, Any]
    differences: list[str]

    def files(self, writer: str) -> dict[str, str | None]:
        """The vault's files that the call changed, with their new text."""
        changed = getattr(self, writer)["changed"]
        text = lambda value: value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)  # noqa: E731
        return {address.key[0]: None if values is None else text(values[0]) for address, values in changed.items()
                if (address.sink, address.table) == ("vault", "file")}

    def log(self, writer: str) -> str:
        """The newest entry of the activity log."""
        [text] = [text for path, text in self.files(writer).items() if path.endswith("log.md") and text]
        return text.split("\n## [", 2)[1]


@pytest.fixture(scope="module")
def saved(vaults: dict[str, Path]) -> Callable[[str], list[Made]]:
    """What became of the last call of one of the cases above, in each layout."""
    if served.BINARY not in os.environ:
        pytest.skip(f"{served.BINARY} names no engine")

    def ran(arguments: list[str], log: Path, hash_seed: str, seconds: int = cli.CHILD_SECONDS) -> None:
        if "--build" in arguments:
            shutil.copytree(log.with_name("kept"), log.with_name("run"), symlinks=True)
            return
        environment = {**os.environ, "PYTHONHASHSEED": hash_seed, CASES: str(log.with_name("cases.jsonl"))}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, __file__, "served", *arguments], env=environment, stdout=stream,  # noqa: S603
                                  stderr=subprocess.STDOUT, timeout=seconds, check=False)
        assert not done.returncode, log.read_text(encoding="utf-8")[-3000:]

    def serve(layout: str) -> dict[str, Made]:
        out = vaults[layout]
        given = SHAPES | ELSEWHERE
        _write(out / "cases.jsonl", given, layout)
        run = cli.run_fixture(cases.OPEN, layout, [f"{CREATE}/{name}" for name in given], cli.SERVED, out)
        python, engine = (pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]  # noqa: S301
                          for role in ("reference", "candidate"))
        scored = {step.at.case: step for step in run.steps}
        return {ours["at"][0].partition("/")[2]: Made(
            ours, theirs, [f"{each.cls}: {each.example}" for each in scored[ours["at"][0]].diffs],
        ) for ours, theirs in zip(python, engine, strict=True)}

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(len(LAYOUTS)) as pool:
        patch.setattr(cli, "_child", ran)
        held = list(pool.map(serve, LAYOUTS))
    return lambda name: [each[name] for each in held]


def test_a_hub_page_is_not_reviewed_for_links_and_the_answer_says_so(saved) -> None:
    """A page that is tagged `hub` or `snapshot` is broad on purpose, so nobody reviews its links, and the answer says that
    the reason was not recorded. Catches a review of it in the vault, and a record of one in the activity log."""
    dropped = "No link review applies to this page, so the unlinked reason was not recorded."
    for made in saved("hub"):
        assert dropped in made.python["reply"]["warnings"]
        assert not [path for path in made.files("python") if "relation-reviews" in path]
        assert "exomem-operation" not in made.log("python")
        assert dropped in made.engine["reply"]["warnings"], "the engine keeps back that it dropped the reason"
        assert not [path for path in made.files("engine") if "relation-reviews" in path]
        assert "exomem-operation" not in made.log("engine")
        assert made.differences == []


def test_a_tag_in_brackets_makes_no_link_in_the_activity_log(saved) -> None:
    """The log repeats the tags of a new note, and takes the brackets from one such as `[[tide]]`. Catches a log that
    links to a page which nobody wrote."""
    for made in saved("linked_tag"):
        assert "tags: ['`tide`']" in made.log("python")
        assert "[[tide]]" not in made.log("engine"), made.log("engine")
        assert made.differences == []


def test_a_text_with_a_nul_character_is_refused(saved) -> None:
    """A text that a program cut out of a binary file can hold a NUL character. Catches a Markdown file in the vault that
    other programs take for a binary one."""
    for made in saved("nul"):
        assert (made.python["says"], made.files("python")) == ("INVALID_DRAFT_SOURCE", {})
        kept = [path for path, text in made.files("engine").items() if "\x00" in (text or "")]
        assert (made.engine["says"], kept) == ("INVALID_DRAFT_SOURCE", [])
        assert made.differences == []


def test_two_claims_of_a_new_note_do_not_share_one_name(saved) -> None:
    """Two claims of the note have the block name `^crane`: one line, and a decision that also has an `id`. Catches a note
    in which one link names two claims."""
    for made in saved("one_name_twice"):
        assert (made.python["says"], made.files("python")) == ("DUPLICATE_SEMANTIC_ANCHOR", {})
        kept = [path for path in made.files("engine") if "Quarry crane notes" in path]
        assert (made.engine["says"], kept) == ("DUPLICATE_SEMANTIC_ANCHOR", [])
        assert made.differences == []


def test_a_note_that_links_to_itself_gets_the_same_advice(saved) -> None:
    """The text of the note links to the note's own title. Python's answer lists that title among the names that no page
    answers to yet, and keeps that it has asked. Catches an answer that lists no name."""
    for made in saved("names_itself"):
        named = [[each["name"] for each in reply.get("undeclared_referents", {}).get("names", ())]
                 for reply in (made.python["reply"], made.engine["reply"])]
        assert named[0] == ["Quarry stone list"]
        assert named[1] == named[0], "the engine's answer leaves the name out"
        assert made.differences == []


@pytest.mark.parametrize("name", ELSEWHERE)
def test_another_command_treats_the_shape_as_python_does(saved, name: str) -> None:
    """Catches one of the shapes above in a save that shares its rules with a new note, or should."""
    expected = ELSEWHERE[name][-1]["expect"]
    for made in saved(name):
        assert (made.python["says"], made.engine["says"], made.differences) == (expected, expected, [])


# --- Random notes in random vaults -------------------------------------------------------------------------------------

FIRST = ["Copper", "Amber", "Birch", "Ölzeug", "Étude", "港口", "Ночной", "Καλός", "مرسى", "İnce", "straße", "ﬁne", "Ⅷ",
         "𝒜nchor", "e\u0301cole", "N\u0303andu", "가방"]
SECOND = ["winch", "pulley", "anchor", "barrel", "capstan", "ferry", "lantern", "fern", "planing tool", "book shelf",
          "σοφός", "灯台"]
MARKS = ["", "", "", ":", "/", "#", "?", '"', "'", "(2)", "-2", ".", "...", "|", "^", "&", "%", "*", "\\", " — ", "’",
         "!", "@", "~", "_", ",", "\u00a0", "\u200d", "\u3000", "🚢"]
WHOLE = ["2026", "true", "null", "1.5", "- item", "~", "0x1F", "2026-02-29", "12:30", "!tag", "&ref", "*star", "'q'"]
FIXED = [plans.TIDE, plans.FOG, "Dockside memo", "Naïve café — 港口 notes", "Lighthouse keeper roster"]
LOOSE = ["No such page", plans.COOP, "Harbor deliveries", "index", "log", "Insights/Dockside memo", "Dockside memo.md",
         "./Dockside memo", "insights/dockside memo", "Sources/index"]
WORDS = ["the", "seen from the pier", "**bold**", "`[[x]]`", "#tag", "1.50", "2026-02-30", "a\\*b", "\\[\\[x\\]\\]",
         "http://example.org/a?b=c#d", "%%hid%%", "e\u0301", "(ctx)", "&amp;"]
BLOCKS = ["## Part one", "## Part one", "## 注記", "```py\n## Decision\n[[No such page]]\n```", "~~~\n- [finding] hid\n~~~",
          "| a | b |\n|---|:-:|\n| 1 | [[Dockside memo]] |", "- item\n  - deeper\n1. one", "> quoted\n> - x", "***",
          "    indented [[Dockside memo]]", "- [ ] todo\n- [x] done", "Setext\n---", "<div>\nx\n</div>", "# Another head"]
TAGS = ["harbor", "Harbor Watch", "tide_log", "ropes", " ", "", "1", "true", "2026-01-01", "é", "E\u0301", "ß", "x:y",
        "hub", "[[tide]]", "#pound", "a,b", "it's", '"q"', "日本", "İ", "null", "1.0", "-dash", "a/b", "{a}", "&x", "*y", "!z", "`t`", "x" * 80]
SUMMARIES = ["a\n b\t\tc", " x ", "true", "1", "it: is", "- list", "'q'", '"q" \\ b', "é" * 1000, "# h", "null", "",
             "x\u2028y", "a\0b"]
FRONT = ["tags: harbor", "tags: [1, true, Harbor]", "aliases: [Second name]", "status: archived", "n: " + "9" * 30,
         "f: 1.50", "x: &a [1]\ny: *a", "summary: >\n  folded\n  text", "updated: 2026-12-31T23:59:59+14:00"]
#: The number of the first step sets the clock, one second a step. These lead a run over the end of a month and of a year.
CLOCKS = [None, 1_868_380, 25_628_380]


class Notes:
    """Random calls for one vault."""

    def __init__(self, seed: int) -> None:
        self.chance, self.names, self.letters, self.count = random.Random(seed), [*FIXED], [], 0

    def _odds(self, share: float) -> bool:
        return self.chance.random() < share

    def _title(self) -> str:
        pick = self.chance.choice
        if self._odds(0.12):  # taken already, or alike
            known = pick([*self.names, *self.letters, plans.COOP, "Insights", "Sources", "index"])
            return pick([known, known.lower(), known.swapcase(), known + ".", f" {known} ",
                         unicodedata.normalize("NFD", known), unicodedata.normalize("NFKC", known)])
        if self._odds(0.04):
            return pick(WHOLE)
        title = f"{pick(FIRST)} {pick(SECOND)}{pick(MARKS)}{pick(['', '', pick(SECOND)])}"
        return title * self.chance.randrange(4, 12) if self._odds(0.04) else title

    def _link(self) -> str:
        pick = self.chance.choice
        target = pick(self.names) if self._odds(0.6) else pick([*self.letters, *LOOSE])
        target += pick(["", "", "", "", "#Observations", "#^one", "#", "|the page", "|a|b", "|日誌"])
        return f"[[{target}]]"

    def _words(self) -> str:
        pick = self.chance.choice
        return " ".join(pick([*FIRST, *SECOND, *WORDS]) if self._odds(0.8) else self._link()
                        for _ in range(self.chance.randrange(1, 7)))

    def _relation(self) -> str:
        return f"{self.chance.choice(['supports', 'refines', 'depends_on', 'cites', 'implements', 'uses'])} {self._link()}"

    def _unit(self) -> str:
        pick = self.chance.choice
        if self._odds(0.65):
            kind = pick(["finding", "decision", "Finding", "finding, open", "question", "barnacle", "problem,risk", "ünit"])
            tail = pick(["", "", "", " #harbor", " #Quay #ropes", " (at dusk)", " ^one", f" ^k{self.chance.randrange(99)}"])
            return f"- [{kind}] {self._words()}{tail}"
        rows = [f"- category: {pick(['finding', 'decision', 'finding, open', 'barnacle'])}",
                *self.chance.sample([f"- id: lamp-{self.chance.randrange(999)}", "- tags: harbor, ropes", "- context: at dusk",
                                     "- as_of: 2024-02-29", "- verdict: Refuted", "- check_by: 2026-12-31",
                                     f"- relations: {self._relation().replace(' ', ': ', 1)}"], self.chance.randrange(3))]
        self.chance.shuffle(rows)
        rows = "\n".join(rows)
        return f"\n{pick(['##', '###'])} {pick(['Decision', 'Risk', 'Claim', 'Open question'])}\n{rows}\n\n{self._words()}.\n"

    def _content(self) -> str:
        pick, some = self.chance.choice, self.chance.randrange
        parts = [pick([self._words(), self._words(), pick(BLOCKS)]) for _ in range(some(5))]
        if self._odds(0.3):
            parts.append("## Relations\n" + "\n".join(f"- {self._relation()}" for _ in range(some(1, 4))))
        parts.insert(some(len(parts) + 1), pick(["## Observations\n", "## Observations\n\n", ""])
                     + "\n".join(self._unit() for _ in range(some(1, 5))))
        return pick(["\n\n", "\n\n", "\n"]).join(parts) + pick(["", "", "", "\n\n", "\n```\nnever ends"])

    def _source(self) -> str:
        known = self.chance.choice(self.letters)
        return self.chance.choice([known, known, f"[[{known}]]", f"[[{known}|x]]", known.upper(), f" {known} "])

    def note(self) -> dict[str, Any]:
        """One new note."""
        pick, title = self.chance.choice, self._title()
        kind = pick(["insight", "insight", "insight", "failure", "pattern", "procedure", "research-note"])
        given: dict[str, Any] = {"title": title, "content": self._content(), "type": kind}
        fields: dict[str, Any] = {"summary": pick(SUMMARIES)} if self._odds(0.25) else {}
        if kind == "failure" and self._odds(0.4):
            fields["severity"] = pick(["critical", "minor", "Minor"])
        if self._odds(0.3) or kind == "research-note":
            given["project"] = pick(["harbor", "work", "project-alpha"])
        elif self._odds(0.2):
            given["projects"] = self.chance.sample(["harbor", "work", "personal"], 2)
        given |= {"tags": self.chance.choices(TAGS, k=self.chance.randrange(5))} if self._odds(0.45) else {}
        given |= {"sources": [self._source() for _ in range(self.chance.randrange(4))]} if self._odds(0.4) else {}
        given |= {"domain": pick(["equipment", "research", "travel"])} if self._odds(0.15) else {}
        given |= {"fields": fields} if fields else {}
        if self._odds(0.95):
            given["unlinked_reason"] = pick([plans.WHY, 'It stands alone: "yes", 1/2', "Два слова\nand a line", "  e\u0301 "])
        self.names.append(title.strip())
        return {"tool": CREATE, "arguments": given}

    def letter(self) -> dict[str, Any]:
        self.count += 1
        title = f"Keeper letter {self.chance.choice(SECOND)} {self.count}{self.chance.choice(['', ': two', '?'])}"
        self.letters.append(title)
        return {"tool": "save_source", "arguments": {
            "title": title, "source_kind": "letter", "content": f"{title}, and the lamp is lit.\n"}}

    def another(self) -> dict[str, Any]:
        """Another program writes, renames or removes a page."""
        self.count += 1
        old = self.chance.choice(["Dockside memo", plans.FOG])
        if self._odds(0.4) and old in self.names:
            self.names.remove(old)
            to = f"Moved memo {self.count}"
            moves = self._odds(0.5)
            self.names += [to] if moves else []
            return {"tool": ANOTHER, "edits": [[old, "", "", to] if moves else [old, None, None, None]]}
        title = f"Another hand {self.count}"
        self.names.append(title)
        text = (f"---\ntype: insight\ntitle: {title}\nexomem_id: 00000000-0000-4000-8000-{0xB00000 + self.count:012x}\n"
                f"{self.chance.choice(FRONT)}\n---\n# {title}\n\nSee {self._link()}.{UNIT}\n")
        return {"tool": ANOTHER, "edits": [[title, None, text, None]]}

    def collection(self) -> list[dict[str, Any]]:
        """Collections that say which notes are theirs, and rows whose repeated words count."""
        steps = []
        for number, title in enumerate(("Lamp faults", "Winch faults"), 1):
            terms = self.chance.sample(["lantern", "anchor", "copper", "amber", "pulley", "ferry", "港口", "灯台", "fern"], 5)
            match = self.chance.sample(["type: [insight, failure]", "project: [harbor, work]", "tags: [harbor, ropes]",
                                        "category: [finding, risk]"], 2)
            steps += [declared(title, number, f"claims:\n  terms: [{', '.join(terms)}]\n  match: {{{', '.join(match)}}}\n"),
                      *(row(title, subject=side, state="flickering", tags=["jetty"]) for side in ("north", "south"))]
        return [{"tool": tool, "arguments": arguments} for tool, arguments, _ in steps]

    def steps(self, calls: int, *, routed: bool) -> list[dict[str, Any]]:
        made = [self.letter(), self.letter(), *(self.collection() if routed else ())]
        while calls:
            if self._odds(0.12):
                made.append(self.chance.choice([self.letter, self.another])())
            else:
                made.append(self.note())
                calls -= 1
        return made


def difference(call: dict[str, Any]) -> str | None:
    """What the engine would store or answer otherwise than Python did, or None."""
    made = call["made"]
    if "plan" not in call:
        return f"the engine saves what Python refuses: {json.dumps(call['reply'])[:400]}"
    theirs, ours = call["plan"], made["plan"]
    ours["reads"].sort()  # as `planned.plan` gives them
    covers = [write["covers"] for write in theirs["writes"] if write["kind"] == "prepared"]
    for write in ours["writes"]:
        if write["base"] is None and write["kind"] in ("create", "shared", "history"):
            del write["base"]  # such a write has none in any plan
        if write["kind"] == "history":
            path, text = write.pop("page"), write.pop("text")
            write.update(planned._history(json.loads(text), path.rsplit("/", 2)[0]), kind="history")
        elif write["kind"] == "prepared" and covers:
            record = json.loads(write.pop("text"))
            is_sealed = record.pop("auxiliary_hash") == plans.sealed(covers[0])
            write.update(fields=record, covers=covers[0] if is_sealed else "another digest")
    told, answer = call["terminal"], made["terminal"]
    plans.semantic(told, CREATE).pop("_advice_slot", None)
    answer.pop("_worker_advice_unavailable", None)
    route = plans.semantic(answer, CREATE).pop("records_routing", None)
    before = [intent["named_before"] for intent in made["intents"] if "named_before" in intent]
    asked = {"entity_candidate", "undeclared_referents"} & set(call["advice"])
    names = call["named_before"] if before or asked else None
    try:
        plans.same(theirs, ours, sort_keys=True)
        plans.same(told, answer)
        plans.same([call["route"], names], [route, before[0] if before else None])
    except AssertionError as error:
        return str(error)
    return None


def test_random_notes_are_saved_as_python_saves_them(binary, vaults, tmp_path) -> None:  # noqa: F811
    """A new note of which Python would have written one byte, row or word of the answer otherwise. The engine may give a
    call back; a run in which it gives nearly all of them back, or in which nothing was compared, fails too."""
    seeds = [int(seed) for seed in os.environ.get("NEW_NOTE_SEEDS", "3,4").split(",")]
    calls = int(os.environ.get("NEW_NOTE_CALLS", "8"))

    def compared(seed: int) -> tuple[Counter[str], list[str]]:
        # The two seeds of a pair take the two layouts. The clock changes with each pair, and each second one has collections.
        layout, pair = LAYOUTS[seed % 2], seed // 2
        out = tmp_path / str(seed)
        held, given, work = out / "held", out / "cases.jsonl", vaults[layout] / "run"
        held.mkdir(parents=True)
        shutil.copytree(work.with_name("kept"), work, symlinks=True)
        _write(given, {f"seed-{seed}": Notes(seed).steps(calls, routed=pair % 2 == 0)}, layout)
        environment = {**os.environ, "PYTHONHASHSEED": "0", "NOTE_CAPTURED_TOOL": CREATE, "NOTE_CAPTURES": str(held)}
        clock = CLOCKS[pair % len(CLOCKS)]
        plans.ran([sys.executable, __file__, "captured", "--work", str(work), "--out", str(work / "twin.pickle"),
                   "--saves", str(given), *(["--first", str(clock)] if clock else [])], environment)
        plans.ran([binary, "--exact", plans.DRIVER, "--ignored", "--nocapture"],
                  {**environment, "EVERMATTER_NOTE_CAPTURES": str(held)})
        shutil.rmtree(work)
        assert not [*held.glob("*.unprepared")]
        counts, found = Counter(), []
        for file in held.glob("*.json"):
            call = json.loads(file.read_text(encoding="utf-8"))
            call["made"] = json.loads(file.with_suffix(".made").read_text(encoding="utf-8"))
            if reason := call["made"].get("refused"):
                counts[reason] += 1
            elif text := difference(call):
                found.append(f"seed {seed}, {layout}: {json.dumps(call['args'], ensure_ascii=False)}\n{text}")
            else:
                counts["equal"] += 1
        return counts, found

    with ThreadPoolExecutor(len(LAYOUTS)) as pool:
        by_layout = [[seed for seed in seeds if seed % 2 == at] for at in range(2)]
        ran = [each for made in pool.map(lambda mine: [compared(seed) for seed in mine], by_layout) for each in made]
    counts = sum((each for each, _ in ran), Counter())
    print(f"random notes: {dict(counts)}")
    assert not [each for _, found in ran for each in found], "\n\n".join(each for _, found in ran for each in found)
    assert all(each["equal"] for each, _ in ran) and sum(counts.values()) == calls * len(seeds), counts
    assert counts["equal"] * 8 >= calls * len(seeds), f"the engine hands nearly every note back: {counts}"


if __name__ == "__main__":
    kind = sys.argv.pop(1)
    if kind == "served":
        for case in _cases(Path(os.environ[CASES])):
            cases.BY_ID[case.id] = case
        raise SystemExit(child.main(sys.argv[1:]))
    import note_captures

    child.saves = _cases
    raise SystemExit(note_captures.main())
