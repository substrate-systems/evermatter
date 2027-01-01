"""The relations of a note in shapes that are easy to read otherwise than Python does, and a generator that looks
for more.

The cases go through the service, as `test_served_saves.py` does: one twin of a vault is served by Python and one by the
engine, and every row, file and reply is compared. The generator draws notes and edits from a fixed seed and compares
the plans, as `test_note_plans.py` does.

Run it with ``EVERMATTER_READ_ENGINE_BINARY`` (the engine) and ``EVERMATTER_SAVE_TEST_BINARY`` (its test binary):
``PYTHONPATH=src:benchmarks:native pytest native/test_note_relation_hunt.py``. ``python native/test_note_relation_hunt.py <layout> <seed> <cases>``
runs the generator alone for as many cases as it is told.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "benchmarks")]

import test_note_plans as plans  # noqa: E402
from test_note_plans import (  # noqa: E402
    CREATE,
    EDIT,
    FOG,
    LAYOUTS,
    TIDE,
    UNIT,
    WHY,
    Step,
    change,
    page,
    reworded,
)
from write_conformance import cases, child, cli, histories, planned, score, served  # noqa: E402

pytestmark = pytest.mark.timeout(900)
#: The file that holds the calls for a process of the run.
CALLS = "HUNT_CALLS"
#: The seed of the drawn test. The drawn cases come from this string, so another one would draw other cases.
SEED = "NR"
RECORD, SERVE = "record", "serve"
nfd = partial(unicodedata.normalize, "NFD")


def another(*edits: tuple[str | None, ...]) -> Step:
    """Another writer changes pages: a name, the old text, the new text, and a new name."""
    return histories.ANOTHER, {"edits": [list(edit) for edit in edits]}, None


def by_hand(title: str, number: int, header: str = "", body: str = "Seen by hand.") -> tuple[str, None, str]:
    """A page that a person wrote in an editor."""
    front = f"type: insight\ntitle: {title}\nevermatter_id: {number % 2**32:08x}-0000-4000-8000-{number:012x}\n{header}"
    return title, None, f"---\n{front}---\n# {title}\n\n{body}{UNIT}\n"


def counted(tag: str) -> Step:
    """Any save of Python's after a page came by hand: it brings the index pages up to date, for which the engine waits."""
    return change(FOG, "set_tags", tags=["fog", tag])


def claim(row: str) -> str:
    return f"Seen.\n\n## Decision\n- category: requirement\n- relations: {row}\n\nKeep it lit."


#: The cases of the service, in this order in one vault. A wrong save shows in later steps too, so the refusals are last.
SERVED: dict[str, list[Step]] = {
    "capitals": [another(by_hand("Early source", 1, "superseded_by: BIRCH VISE\n")), counted("one"), page("Birch vise", why=WHY)],
    "decomposed": [
        page("Café sieve", why=WHY), another(by_hand("Newer sieve", 2, f"superseded_by: {nfd('Café sieve')}\n")),
        counted("two"), reworded("Café sieve", "Seen", "Heard"),
    ],
    "second": [
        page("Pine bench", why=WHY),
        another(by_hand("Pine source", 3, body=f"Seen.\n\n- supports: [[{TIDE}]] and [[Pine bench]]")),
        counted("three"), reworded("Pine bench", "Seen", "Heard"),
    ],
    "quoted": [
        another(by_hand("Larch source", 4, body=f"Seen.\n\n- supports: [[{TIDE}]] `[[Larch bench]]`")),
        counted("four"), page("Larch bench", why=WHY),
    ],
    "source": [
        another(by_hand("Ash source", 5, body=f"Seen.\n\n- derived_from: [[{TIDE}]] `[[Ash bench]]`")),
        counted("five"), page("Ash bench", why=WHY),
    ],
    "folder": [
        page("Elm vise", why=WHY), another(by_hand("Newest vise", 6, "superseded_by: insights/ELM VISE\n")),
        counted("six"), reworded("Elm vise", "Seen", "Heard"),
    ],
    "replaced": [
        page("Yew vise", why=WHY), another(by_hand("Yew source", 7, "related: YEW VISE\n")), counted("seven"),
        ("supersede_note", {"note": "Yew vise", "title": "Yew clamp", "why": "An invented change.",
                            "content": f"Seen.{UNIT}", "unlinked_reason": WHY}, None),
    ],
    "row_edit": [
        page("Pulley plan", claim(f"supports: [[{TIDE}]]"), why=WHY),
        reworded("Pulley plan", "supports:", "supports"),
    ],
    "row_create": [page("Lantern plan", claim(f"supports [[{TIDE}]]"), why=WHY)],
}


def loaded() -> list[cases.Case]:
    """The calls of this run as cases of the oracle."""
    made = []
    for name, steps in json.loads(Path(os.environ[CALLS]).read_text(encoding="utf-8")).items():
        each = []
        for tool, arguments in steps:
            is_other = tool == histories.ANOTHER
            edits = tuple(cases.Edit(*edit) for edit in arguments["edits"]) if is_other else ()
            expect = cases.READ if is_other or tool == "read_page" else cases.SAVED
            each.append(cases.Step(tool, {} if is_other else partial(cases._filled, arguments), expect, meanwhile=edits))
        made.append(cases.Case(name, each, cases.OPEN))
    return made


def child_of(arguments: list[str], log: Path, hash_seed: str, seconds: int = cli.CHILD_SECONDS, *, role: str = SERVE,
             **more: str) -> None:
    """A process of the run, which knows the calls beside its log (`cli._child`)."""
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, CALLS: str(log.parent / "calls.json"), **more}
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, __file__, role, *arguments], env=env, stdout=stream,  # noqa: S603
                              stderr=subprocess.STDOUT, timeout=seconds, check=False)
    if done.returncode:
        raise cli.RunError(f"{log.stem} exited {done.returncode}: {log.read_text(encoding='utf-8')[-2500:]}")


def written(out: Path, layout: str, calls: dict[str, list[Step]]) -> None:
    text = {name: [[tool, plans.placed(layout, arguments)] for tool, arguments, _ in steps] for name, steps in calls.items()}
    (out / "calls.json").write_text(json.dumps(text), encoding="utf-8")


def build(out: Path, layout: str) -> Path:
    """A new vault, kept aside. A run has to put it back as ``out / "run"``: a vault's state is named after its place."""
    out.mkdir()
    written(out, layout, {})
    child_of(["--work", str(out / "run"), "--build", cases.OPEN, "--layout", layout], out / "build.log", "0")
    (out / "run").rename(out / "kept")
    return out


def at_once(work: Callable[[str], Any]) -> dict[str, Any]:
    with ThreadPoolExecutor(len(LAYOUTS)) as pool:
        return dict(zip(LAYOUTS, pool.map(work, LAYOUTS), strict=True))


@pytest.fixture(scope="module")
def vaults(tmp_path_factory) -> dict[str, Path]:
    """The invented vault of the oracle in both layouts."""
    place = tmp_path_factory.mktemp("hunt")
    return at_once(lambda layout: build(place / layout, layout))


@pytest.fixture(scope="module")
def twins(request) -> dict[str, score.Run]:
    """Every case of `SERVED` in both layouts, by Python and by the engine."""
    if served.BINARY not in os.environ:
        pytest.skip(f"{served.BINARY} names no engine")
    vaults = request.getfixturevalue("vaults")

    def part(arguments: list[str], log: Path, *more: Any) -> None:
        if "--build" in arguments:
            shutil.copytree(log.parent / "kept", log.parent / "run", symlinks=True)
        else:
            child_of(arguments, log, *more)

    def run(layout: str) -> score.Run:
        written(vaults[layout], layout, SERVED)
        return cli.run_fixture(cases.OPEN, layout, list(SERVED), cli.SERVED, vaults[layout])

    with mock.patch.object(cli, "_child", part):
        return at_once(run)


def judged(run: score.Run, case: str) -> score.Scored:
    """The last step of a case, after steps that the twins made alike."""
    *before, last = [step for step in run.steps if step.at.case == case]
    assert len(before) + 1 == len(SERVED[case])
    assert not [diff for step in before for diff in step.diffs if diff.cls in ("truth", "governance", "lost")]
    return last


def told(step: score.Scored) -> str:
    diffs = sorted(step.diffs, key=lambda diff: diff.cls.startswith("lease:"))  # the stored reply says the most, so it is last
    return "\n".join(f"{diff.cls.rpartition('leaf_result.')[2]}: {diff.example}"[:300] for diff in diffs[:12])


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("case", ["row_create", "row_edit"])
def test_a_relations_row_without_its_colon_is_refused(twins, case, layout):
    """A person writes the row `relations: supports [[Harbor tide log]]` in a decision and forgets the colon after
    `supports`. Python saves nothing and says how to write the row. Catches a save after which the page says that it has
    a relation, no index has it, and nobody is told that it does not count."""
    step = judged(twins[layout], case)
    assert step.says == "malformed_relation"
    assert told(step) == ""


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_new_note_sees_a_page_that_names_it_in_capitals(twins, layout):
    """An older page says in its header `superseded_by: BIRCH VISE`, and a person then saves the note "Birch vise". Python
    knows that the note replaces the older page, and stores a link review that says so. Catches a review by which the note
    has no relation at all, with the caller's reason for that."""
    step = judged(twins[layout], "capitals")
    assert step.says == cases.SAVED
    assert told(step) == ""


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("case", ["decomposed", "folder"])
def test_an_edit_sees_a_page_that_spells_the_name_of_the_note_otherwise(twins, case, layout):
    """The header of a page names "Café sieve" with the accent as a mark of its own, as some systems write it, or a note by
    its folder and title in another case. After an edit of that note Python answers that the note replaces the page.
    Catches an answer that the note has no relation."""
    step = judged(twins[layout], case)
    assert step.says == cases.SAVED
    assert told(step) == ""


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("case", ["second", "quoted", "source"])
def test_the_second_link_of_a_relation_line_counts_for_the_page_that_it_names(twins, case, layout):
    """A page says `- supports: [[Harbor tide log]] and [[Pine bench]]`. When "Pine bench" is edited,
    Python answers that the page supports it. Catches an answer that the note has no relation, and a review of a new note
    that says so, also where the second link stands between backticks."""
    step = judged(twins[layout], case)
    assert step.says == cases.SAVED
    assert told(step) == ""


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_page_that_another_one_names_in_capitals_keeps_that_relation_when_it_is_replaced(twins, layout):
    """The header of a page says `related: YEW VISE`, and a new note takes the place of "Yew vise". Catches a save that
    takes the older note for one that no page relates to."""
    step = judged(twins[layout], "replaced")
    assert step.says == cases.SAVED
    assert told(step) == ""


# The generator.

FIRST = ("Oak", "Pear", "Brass", "Moss", "Café", "Größe", "港口", "Éclair")
SECOND = ("awl", "atlas", "ladder", "orchard", "kiln", "bénch", "塔")
CAFE = "Naïve café — 港口 notes"
STORED = (TIDE, FOG, "Marlowe Co-op", CAFE, "Dockside memo", "Old tide chart")
RELATIONS = ("supports", "refines", "depends_on", "causes", "caused_by", "part_of", "contains", "extends", "precedes",
             "answers", "cites", "derived_from", "implements", "contradicts", "duplicates")
FIELDS = ("related", "evidence", "supersedes", "superseded_by", "sources")
FOLDERS = {"root": "Notes/Insights/", "nested": "Knowledge Base/Notes/Insights/"}


class Drawn:
    """One case of the generator: a few notes that relate to each other, and what happens to them.

    A row without a colon stays out, because Python refuses each later save of its page.
    """

    def __init__(self, seed: str, layout: str, number: int, size: int) -> None:
        self.draw, self.layout, self.number = random.Random(f"{seed}/{number}"), layout, number  # noqa: S311
        self.steps: list[Step] = []
        self.notes: list[dict[str, Any]] = []
        self.words = 0
        while len(self.steps) < size:
            if len(self.notes) < 2 or len(self.notes) < 5 and self.draw.random() < 0.3:
                self.add()
            else:
                self.edit(self.draw.choice(self.notes))

    def word(self) -> str:
        self.words += 1
        return f"w{self.words}"

    def link(self, own: str) -> str:
        return f"[[{self.name(own)}]]"

    def name(self, own: str) -> str:
        draw = self.draw
        title = draw.choice([*(note["title"] for note in self.notes), *STORED, "No such page", own])
        name = draw.choice([
            *[title] * 12, title.upper(), title.lower(), nfd(title), f" {title} ", f"{title[:3]}\u200b{title[3:]}",
            f"Insights/{title}", f"{FOLDERS[self.layout]}{title}.md",
        ])
        name += draw.choice([*[""] * 10, "#one", "#one", "#hold", "#Observations", "#lost", "#^one"])
        return name + draw.choice([*[""] * 6, "|the page", "|x|y", "|"])

    def line(self, own: str) -> str:
        """A relation in a list anywhere on the page."""
        relation = self.draw.choice([*RELATIONS, self.draw.choice(RELATIONS).capitalize(), "depends-on"])
        more = self.draw.choice([*[""] * 6, f" and {self.link(own)}", f" `{self.link(own)}`"])
        start, colon = self.draw.choice(["- ", "* ", "+ ", "  - "]), self.draw.choice([": ", ":  ", " "])
        return f"{start}{relation}{colon}{self.link(own)}{more}"

    def body(self, note: dict[str, Any]) -> str:
        own = note["title"]
        parts = [f"Seen {note['word']}.", "\n".join(note["lines"])]
        if note["section"]:
            parts.append("## Relations\n" + "\n".join(note["section"]))
        for name, rows in note["units"]:
            meta = ([f"- id: {name}"] if name else []) + ([f"- relations: {', '.join(rows)}"] if rows else [])
            parts.append("## Finding\n" + "\n".join(meta) + f"\n\nIt holds {own}.")
        parts.append(f"## Observations\n- [finding] One bell{note['anchor']}")
        return "\n\n".join(filter(None, parts))

    def row(self, own: str) -> str:
        return f"{self.draw.choice(RELATIONS)}: {self.link(own)}"

    def strict(self, own: str) -> str:
        return f"- {self.draw.choice(RELATIONS)} {self.link(own)}"

    def add(self) -> None:
        draw = self.draw
        title = f"{draw.choice(FIRST)} {draw.choice(SECOND)} {self.number}{'abcdefgh'[len(self.notes)]}"
        title = nfd(title) if draw.random() < 0.15 else title
        note = {
            "title": title, "word": self.word(), "anchor": draw.choice(["", " ^one"]),
            "lines": [self.line(title) for _ in range(draw.choice([0, 1, 1, 2]))],
            "section": [self.strict(title) for _ in range(draw.choice([0, 1, 1, 2]))],
            "units": [(draw.choice([None, "hold"]), [self.row(title) for _ in range(draw.choice([1, 1, 2]))])
                      for _ in range(draw.choice([0, 0, 1]))],
        }
        body = self.body(note)
        if draw.random() < 0.3:
            header = draw.choice(["", "", "status: archived\n", "status: superseded\n"])
            for field in draw.sample(FIELDS, draw.choice([0, 1, 2])):
                value: Any = [draw.choice([self.link, self.link, self.name])(title) for _ in range(draw.choice([1, 2]))]
                value = draw.choice([value, value[0], [*value, 7], [*value, True, None], {"a": value}, ""])
                header += f"{field}: {json.dumps(value, ensure_ascii=False)}\n"
            name, _, text = by_hand(title, draw.getrandbits(40), header, body)
            text = text.removesuffix(UNIT + "\n") + "\n"
            self.steps += [another((name, None, text.replace("\n", "\r\n") if draw.random() < 0.1 else text)),
                           counted(self.word())]
        else:
            reason = {"unlinked_reason": WHY} if draw.random() < 0.8 else {}
            self.steps.append((CREATE, {"type": "insight", "title": title, "content": body, **reason}, None))
        self.notes.append(note)

    def edit(self, note: dict[str, Any]) -> None:
        draw, own = self.draw, note["title"]
        call = {"note": own, "why": "An invented change.", "unlinked_reason": WHY}
        old, note["word"] = note["word"], self.word()
        kind = draw.random()
        if kind < 0.5:
            for _ in range(draw.choice([1, 2])):
                where, new = draw.choice([("lines", self.line), ("section", self.strict)])
                held, at = note[where], draw.randrange(len(note[where]) + 1)
                # Adds, repeats, drops or moves a line; between the two forms a line keeps what it states.
                draw.choice([
                    lambda held=held, at=at, new=new: held.insert(at, new(own)), lambda held=held: held.extend(held[:1]),
                    lambda held=held, at=at: held.__delitem__(slice(at, at + 1)),
                    lambda: note["lines"].extend(note["section"][-1:]) or note["section"].__delitem__(slice(-1, None)),
                    lambda: note["units"] and note["units"][0][1].insert(0, self.row(own)),
                ])()
            self.steps.append(("read_page", {"page": own}, None))
            body = f"# {own}\n\n{self.body(note)}\n"
            self.steps.append((EDIT, {**call, "note": {"$reply": [len(self.steps) - 1, "id"]}, "action": "replace_body",
                                      "body": body}, None))
        elif kind < 0.7:
            new_text = f"Seen {note['word']}."
            self.steps.append((EDIT, {**call, "action": "replace_text", "old_text": f"Seen {old}.", "new_text": new_text}, None))
        elif kind < 0.85:
            note["section"], note["word"] = [self.strict(own)], old
            self.steps.append((EDIT, {**call, "action": "replace_section", "heading": "Relations", "position": "replace",
                                      "create_missing": True, "new_text": note["section"][0]}, None))
        else:
            note["word"] = old
            self.steps.append((EDIT, {**call, "action": "set_tags", "tags": [self.word()]}, None))


def compared(binary: str, out: Path, layout: str, seed: str, most: int, size: int = 18) -> tuple[Counter[str], list[str]]:
    """How the calls of the drawn cases ended in the vault of ``out``, and each difference with the steps before it."""
    drawn = {f"hunt/{number}": Drawn(seed, layout, number, size).steps for number in range(most)}
    written(out, layout, drawn)
    work, held = out / "run", out / "held"
    held.mkdir()
    shutil.copytree(out / "kept", work, symlinks=True)
    given = {"NOTE_CAPTURED_TOOL": f"{CREATE},{EDIT}", "NOTE_CAPTURES": str(held)}
    child_of(["--work", str(work), "--out", str(out / "twin.pickle"), "--saves", "drawn"], out / "record.log", "0", role=RECORD, **given)
    plans.ran([binary, "--exact", plans.DRIVER, "--ignored", "--nocapture"],
              {**os.environ, "EVERMATTER_NOTE_CAPTURES": str(held)})
    shutil.rmtree(work)
    ends: Counter[str] = Counter()
    different = []
    for path in sorted(held.glob("*.json")):
        call = json.loads(path.read_text(encoding="utf-8"))
        made = json.loads(path.with_suffix(".made").read_text(encoding="utf-8"))
        if "refused" in made:
            ends[f"refused: {made['refused']}"] += 1
            continue
        try:
            assert "plan" in call, f"Python refused the call: {json.dumps(call['reply'], ensure_ascii=False)[:600]}"
            equal(call, made)
        except AssertionError as error:
            ends["different"] += 1
            case, step = call["at"]
            different.append(f"{layout} seed {seed} {case}#{step}\n{str(error)[:2500]}\nafter "
                             + json.dumps(drawn[case][:step + 1], ensure_ascii=False))
        else:
            ends["equal"] += 1
    return ends, different


def equal(call: dict[str, Any], made: dict[str, Any]) -> None:
    """The plan and the stored result, apart from the advice that the engine leaves out (`test_note_plans`)."""
    made["plan"]["reads"].sort()
    for write in made["plan"]["writes"]:
        if write["base"] is None and write["kind"] in ("create", "shared", "history"):
            del write["base"]
        if write["kind"] == "history":
            name, text = write.pop("page"), write.pop("text")
            write.update(planned._history(json.loads(text), name.rsplit("/", 2)[0]), kind="history")
        elif write["kind"] == "prepared":
            [covers] = [each["covers"] for each in call["plan"]["writes"] if each["kind"] == "prepared"]
            record = json.loads(write.pop("text"))
            assert record.pop("auxiliary_hash") == plans.sealed(covers)
            write.update(fields=record, covers=covers)
    plans.same(call["plan"], made["plan"], sort_keys=True)
    theirs, ours = call["terminal"], made["terminal"]
    del plans.semantic(theirs, call["tool"])["_advice_slot"]
    assert ours.pop("_worker_advice_unavailable") == "advice_skipped"
    route = plans.semantic(ours, call["tool"]).pop("records_routing", None)
    plans.same(theirs, ours)
    plans.same(call["route"], route)


@pytest.mark.skipif(not (os.environ.get(planned.BINARY) or shutil.which("cargo")), reason=f"{planned.BINARY} names no engine")
def test_drawn_notes_and_edits_are_planned_as_python_plans_them(request, vaults):
    """Catches a relation that the engine reads, counts, logs or answers otherwise in notes that nobody thought of."""
    binary = request.getfixturevalue("binary")
    for ends, different in at_once(lambda layout: compared(binary, vaults[layout], layout, SEED, 2)).values():
        assert not different, "\n\n".join(different)
        assert ends["equal"] >= 3, ends


binary = plans.binary  # a fixture of that module


def main(role: str, *arguments: str) -> int:
    if role in LAYOUTS:
        seed, most = arguments
        out = build(Path(tempfile.mkdtemp(prefix="hunt-")) / role, role)
        ends, different = compared(os.environ[planned.BINARY], out, role, seed, int(most))
        print(*different, dict(ends), sep="\n\n")
        return bool(different)
    given = loaded()
    if role == SERVE:
        child.BY_ID.update({case.id: case for case in given})
        return child.main(arguments)
    import note_captures

    child.saves = lambda _file: given
    sys.argv[1:] = arguments
    return note_captures.main()


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
