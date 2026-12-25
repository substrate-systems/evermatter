"""`add_observation` by the engine against `add_observation` by Python: on a vault with words of its own, and on random pages.

Each run serves the same calls twice from copies of one small vault: by Python, and by Python's door with the engine
behind it (`write_conformance`). It compares every row, file, log line and reply. A vault with kinds of its own is
handed back to Python, and each test on it names what the person would get from an engine that kept the save.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_observation_twins.py``.
``EVERMATTER_OBSERVATION_TWINS=<seed>:<layout>:<calls>:<odd>`` makes the generator's run another or a longer one; `odd` is
the share of calls and pages with unusual values.
"""

from __future__ import annotations

import os
import pickle
import random
import shutil
import subprocess
import sys
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import between, child, cli, served  # noqa: E402
from write_conformance.cases import BY_ID, READ, SAVED, Case, Step  # noqa: E402

pytestmark = [
    pytest.mark.timeout(1500),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

SPEC = "EVERMATTER_OBSERVATION_TWINS"
SMALL = "14:root:4:0.15"
ALONE = "An invented page that stands alone."
QUIET = "Harbor tide log"
REFUSED, REPLACED = "INVALID_SEMANTIC_UNIT", "ALREADY_SUPERSEDED"
OBSERVED = "## Observations\n\n- [finding] An old line #tools\n"

# -- the vault with words of its own ----------------------------------------------------------------------------------

#: Why the engine leaves each save of such a vault to Python.
HANDED_BACK = "registry_skew"
#: Two kinds that own a heading, and a category that a shipped one hides, of which Python warns.
OWN_WORDS = """schema_version: 1
categories:
  fact: {description: An invented second meaning}
kinds:
  field_log: {description: A log of the field, heading_aliases: [observations]}
  recipe: {description: A recipe for glue}
"""


def own_words(layout: str) -> list[Case]:
    def about(note: str, text: str, expect: str = SAVED, **more: Any) -> Step:
        return Step("add_observation", {"note": note, "category": "finding", "text": text, "unlinked_reason": ALONE,
                                        **more}, expect)

    pages = {"Elm bench": OBSERVED, "Glue shelf": "## Recipe\n\nMix the glue.\n", "Oak shelf": "The oak is dry.\n",
             "Fern shelf": "The fern\u2028is green.\n"}
    return [
        # Before the vault has words of its own, so that the engine makes this save and the audit has it to judge.
        Case("line mark", (
            putting(lambda: [(place(layout, title), page(title, body)) for title, body in pages.items()]),
            Step("read_page", {"page": QUIET}, READ),
            about("Fern shelf", "The fern is dry", kind="hypothesis"))),
        # Without a page that says what replaced it, only the status tells that this one is history.
        Case("replaced page", (
            putting(lambda: [(place(layout, "Old bench"), page("Old bench", OBSERVED, status="superseded"))]),
            about(place(layout, "Old bench"), "The bench creaks", REPLACED))),
        # The reader of the headings ends a line there, and an edit of the lines does not.
        Case("lone return", (
            putting(lambda: [(place(layout, "Rope shelf"), page("Rope shelf", "The rope\ris dry.\n\n## After"))]),
            # A date alone puts the remark into the section, so that the engine looks for its line.
            about(place(layout, "Rope shelf"), "The rope is dry", as_of="2026-03-04"))),
        Case("own words", (
            putting(lambda: [("_Schema/semantic-language-registry.yaml", OWN_WORDS.encode())]),
            Step("read_page", {"page": QUIET}, READ))),
        Case("own section", (
            about("Elm bench", "The glue sets slowly", REFUSED),
            Step("read_page", {"page": "Elm bench", "part": "units"}, READ))),
        Case("own heading", (about("Glue shelf", "The glue sets slowly", kind="hypothesis", detail="full"),)),
        Case("own warning", (about("Oak shelf", "The oak is ready", kind="hypothesis", detail="full"),)),
    ]


#: Words that break a line with a carriage return alone, for a page of their own that has no such mark yet. Python lets
#: them in with a date or with a kind that takes several lines.
RETURNS = {
    "Cedar lid": ("The lid\ris waxed", {"as_of": "2026-03-04"}),
    "Cedar box": ("Wax\rdries\rslowly\rhere", {"as_of": "2026-03-04", "until": "2026-03-09", "detail": "full"}),
    "Cedar peg": ("The peg\r\nsits\rdeep", {"kind": "hypothesis"}),
    "Cedar tray": ("A tray\r\r\rfor [[Cedar box]] #tools", {"kind": "decision", "as_of": "2026-03-04"}),
    "Cedar foot": ("\u2013 õli \U0001f6f6\r\u0301kuivab", {"as_of": "2026-03-04"}),
}


def lone_returns(layout: str) -> list[Case]:
    """Such words on pages with and without a section for them, then a second remark on two of the pages."""
    def about(title: str, text: str, expect: str = SAVED, **more: Any) -> Step:
        return Step("add_observation", {"note": place(layout, title), "category": "finding", "text": text,
                                        "unlinked_reason": ALONE, **more}, expect)

    bodies = dict.fromkeys(RETURNS, f"{OBSERVED}\n## After\n\nThe end.") | {
        "Cedar peg": "The cedar is dry.\n\n## After\n", "Cedar nail": OBSERVED}
    return [Case("lone returns", (
        putting(lambda: [(place(layout, title), page(title, body)) for title, body in bodies.items()]),
        Step("read_page", {"page": QUIET}, READ),
        *(about(title, text, **more) for title, (text, more) in RETURNS.items()),
        about("Cedar lid", "The lid is dry", as_of="2026-03-05"),
        about("Cedar peg", "The peg is dry"),
        about("Cedar nail", "The nail\ris bent", "INVALID_COMPACT_CONTENT"),
        *(Step("read_page", {"page": place(layout, title), "part": "units"}, READ) for title in bodies),
        *(Step("search_memory", {"query": words}, READ) for words in ("dries slowly here", "lid is waxed"))))]


# -- the generator ----------------------------------------------------------------------------------------------------


def nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


WORDS = (
    "oak plane", "brass caliper", "marking gauge", "Orchard Street", "fern bed", "bookbinding awl", "copper kettle",
    "höövel töölaual", "šerbett köögis", "õunapuu õitses", "žanr ja žürii", "Süngla ürdiaed",
    "木工道具を研ぐ。", "がぎぐげご帳", "ガーデニングの本", "ＡＢＣ１２３の棚。", "庭のバラ、コーヒー", "ｶﾀｶﾅ",
    "Ωmega ὀδός", "ınce İnce", "Straße ﬁle", "Привет сад", "x²+½", "a\u00a0b\u2009c",
)
TITLES = (
    "Elm bench log", "Höövli päevik", "木工の覚え書き", "ガーデン帳 がぎ", "Twin Title", "Twin Title", "fern-atlas: notes",
    "Many remarks", "Two sections", "Moss garden", "No section", "Archived rake", "Dotted v1.2", "2026",
)
CATEGORIES = ("finding", "decision", "fact", "insight", "constraint", "question")
KINDS = ("claim", "decision", "hypothesis", "prediction", "record", "open question", "timeline_event", "observation")
RELATIONS = ("supports", "refines", "contradicts", "derived_from", "depends_on", "relates_to", "links_to", "Supports")
TAGS = ("tools", "garden", "#tools", "TOOLS", "õues", nfd("õues"), "木工", "a/b", "two words", "2026", "ｔｏｏｌｓ", "ガ", "")
DATES = ("2026-02-01", "2026-03-10", "2025-12-31", "2024-02-29", "0001-01-01", "9999-12-31")
NO_DATES = ("2026-02-30", "2026-03", "yesterday", "２０２６-０２-０１", "2026-02-01T10:00:00Z", " 2026-02-01 ")
HEADINGS = ("## Observations ##", "##  Observations", "## observations", "### Observations", "## Tähelepanekud",
            "##\tObservations", "# Observations", "## **Observations**")
BLOCKS = ("Plain words about {w}.", "> quoted {w}", "```\n## Observations\n- [fact] inside {w}\n```", "- [ ] task {w}",
          "| a | b |\n|---|---|\n| {w} | 2 |", "<details>\n{w}\n</details>", "---", "    indented {w}", "Text {w}\n=====",
          "See [[Elm bench log|the log]] and [[Moss garden#Notes]].", "Text\u2028separated {w}", "<!-- {w} -->", "a\x0bb")
LINES = ("{w}", "{w} beside the {w}", "{w} #tools (spring)", "{w} (春)", "see [[Elm bench log]] {w}", "[[木工の覚え書き]]",
         "see [[No such page]]", "*{w}*", "`{w}`", "{w}\u2028{w}", "\u200b{w}", "# {w}", "- {w}", "{w} # tools", "{w} ()")
ODD_LINES = ("a", "{w} ^obs-abcdef123456", "[fact] {w}", "<b>{w}</b>", "see [[Twin Title]]", "[[#Notes]]", "```", "---",
             "category: fact", "\u3000{w}\u3000", "{w}\x0b{w}", "\ufeff{w}", "![[Elm bench log]]", "{w}\\", "[[]] {w}")
BLOCK_TEXTS = ("{w}\n{w}", "{w}\n\n{w}", "- a {w}\n- b", "| a |\n|---|\n| {w} |", "```\n## Observations\n```\n\n{w}",
               "#### {w}\n\ntext", "<div>\n{w}\n</div>", "{w}\n\nmore: {w}")
ODD_BLOCK_TEXTS = ("## {w}\n\ntext", "{w}\r\n{w}", "~~~\n{w}", "category: fact\n\n{w}", "{w}\n- supports [[Elm bench log]]",
                   "{w}\n===", "{w}\n---", "\n\n{w}\n\n", "{w}\n\n^abc")
HEADER_ROWS = ("aliases: [Bench]", "note: |\n  updated: never\n  more", "# comment", "weight: 1_000", "ratio: .5",
               "size: 99999999999999999999999", "nested:\n  updated: 2020-01-01", '"quoted key": yes', "1: one",
               "sexa: 1:30:00", "category: tools", "tab: \"a\\tb\"")
UPDATED = ('"2026-03-01"', "2026-03-01  ", "2026-03-01 # by hand", "", "soon", "2026-03-01T23:59:59+02:00")


def filled(r: random.Random, text: str) -> str:
    def words(_: object) -> str:
        said = " ".join(r.sample(WORDS, r.randint(1, 2)))
        return nfd(said) if r.random() < 0.12 else said

    first, *rest = text.split("{w}")
    return first + "".join(words(None) + part for part in rest)


def place(layout: str, name: str, folder: str = "Insights") -> str:
    return f"{'Notes/' if layout == 'nested' else ''}{folder}/{name}.md"


def page(title: str, body: str, *, ident: str | None = None, kind: str = "insight", status: str = "active",
         updated: str = "2026-03-01T10:00:00Z", tags: str = "[tools]", rows: Iterable[str] = ()) -> bytes:
    ident = ident or str(uuid.uuid5(uuid.NAMESPACE_URL, title))
    header = [f"type: {kind}", f"evermatter_id: {ident}", f'title: "{title}"', f"status: {status}",
              "created: 2026-01-01T10:00:00Z", f"updated: {updated}", "sources: []", f"tags: {tags}", *rows]
    return ("---\n" + "\n".join(header) + f"\n---\n\n# {title}\n\n{body}").encode()


def drawn_page(r: random.Random, title: str, ident: str, odd: float) -> bytes:
    def section() -> str:
        heading = r.choice(HEADINGS) if r.random() < odd else "## Observations"
        count = 40 if title == "Many remarks" else r.choice((0, 1, 2, 3))
        lines = [filled(r, f"- [{r.choice(CATEGORIES)}] {{w}}{r.choice(('', ' #õues', ' (spring)', f' ^my-{number}'))}")
                 for number in range(count)]
        return "\n\n".join([heading, r.choice(("\n", "\n\n")).join(lines)]) if lines else heading

    parts = [filled(r, r.choice(BLOCKS)) for _ in range(r.randint(0, 2))]
    parts += [section() for _ in range({"No section": 0, "Two sections": 2}.get(title, 1))]
    if r.random() < 0.4:
        parts += [filled(r, "## Notes on {w}"), filled(r, r.choice(BLOCKS))]
    text = page(
        title, "\n\n".join(parts) + r.choice(("\n", "\n", "\n", "", "\n\n\n", "  \n")), ident=ident,
        kind=r.choice(("insight", "pattern", "failure")), status="archived" if title == "Archived rake" else "active",
        updated=r.choice(UPDATED) if r.random() < odd else "2026-03-01T10:00:00Z",
        tags=r.choice(("[]", "[tools, garden]", "tools", "[2026, true, 1.5]", "null", "[木工]", "\n- a\n- b")),
        rows=[r.choice(HEADER_ROWS)] if r.random() < odd else [])
    return text.replace(b"\n", b"\r\n") if r.random() < odd * 0.1 else text


def drawn_call(r: random.Random, names: list[tuple[str, ...]], odd: float) -> dict[str, Any]:
    is_odd, is_rich = r.random() < odd, r.random() < 0.4
    texts = (BLOCK_TEXTS + is_odd * ODD_BLOCK_TEXTS if is_rich else ()) + LINES + is_odd * ODD_LINES
    found: dict[str, Any] = {
        "note": r.choice(r.choice(names)), "text": filled(r, r.choice(texts)), "unlinked_reason": ALONE,
        "category": r.choice(CATEGORIES) if r.random() < 0.7 else r.sample(CATEGORIES, 2)}
    if is_rich:
        found["kind"] = r.choice(KINDS)
        for name in ("as_of", "until", "check_by"):
            if r.random() < 0.3:
                found[name] = r.choice(NO_DATES if is_odd and r.random() < 0.3 else DATES)
        if r.random() < 0.3:
            found["links"] = [{"relation": r.choice(RELATIONS), "page": r.choice(r.choice(names))}
                              for _ in range(r.choice((1, 1, 2, 3)))]
        if r.random() < 0.2:
            found["verdict"] = r.choice(("confirmed", "Qualified", " refuted ", "maybe"))
    if r.random() < 0.4:
        found["tags"] = r.choices(TAGS if is_odd else ("tools", "õues", "木工"), k=r.randint(1, 3))
    if r.random() < 0.2:
        found["context"] = r.choice(("spring", "õhtu", "春の庭", *is_odd * ("a (b)", "", "x #tools", "line\nline")))
    if r.random() < 0.15:
        found["anchor"] = r.choice(("my-1", "my-2", "unit-1", *is_odd * ("My-1", "õ", "a b", "^x")))
    if is_odd and r.random() < 0.4:
        found.update(r.choice(({"unlinked_reason": None}, {"unlinked_reason": "理由\nkaks"}, {"detail": "full"},
                               {"note": "No such page"}, {"text": "pikk õun " * 890})))
    return {name: value for name, value in found.items() if value is not None}


def drawn(seed: str, layout: str, calls: int, odd: float) -> list[Case]:
    """One random store and random calls on it. After each tenth call Python saves on the page, and both are read."""
    r = random.Random(f"{seed}/{layout}")
    names, pages = [], []
    for number, title in enumerate(TITLES):
        ident = str(uuid.UUID(int=r.getrandbits(128), version=4))
        stem = title.replace(":", "") + (" two" if title in TITLES[:number] else "")
        path = place(layout, nfd(stem) if r.random() < 0.15 else stem, r.choice(("Insights", "Patterns", "Failures")))
        pages.append((path, drawn_page(r, title, ident, odd)))
        names.append((title, title, path, f"evermatter://memory/{ident}"))
    steps, sent = [putting(lambda: pages)], None
    for number in range(1, calls + 1):
        sent = sent if sent and r.random() < 0.08 else drawn_call(r, names, odd)  # some calls come twice
        steps.append(Step("add_observation", sent, SAVED))
        if number % 10 == 0 or number == calls:
            steps += [
                Step("edit_note", {"note": sent["note"], "action": "replace_section", "heading": f"Shelf {number}",
                                   "new_text": "Words.", "create_missing": True, "why": "A shelf.",
                                   "unlinked_reason": ALONE}, SAVED),
                Step("read_page", {"page": sent["note"]}, READ),
                Step("search_memory", {"query": sent["text"][:40]}, READ)]
    return [Case(f"drawn {seed}", tuple(steps))]


# -- the runs ---------------------------------------------------------------------------------------------------------


def putting(pages: Callable[[], list[tuple[str, bytes]]]) -> Step:
    """Another writer's pages, which a read then follows."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        from evermatter.kbdir import managed_join
        from evermatter.vault_store.write import Origin, PagePut, StoreChange, commit

        change = StoreChange(Origin.GOVERNED, "another hand",
                             puts=tuple(PagePut(managed_join(path), text) for path, text in pages()))
        between.with_writer(Path(os.environ["EVERMATTER_VAULT_PATH"]), lambda writer: commit(writer, change))
        return {"page": QUIET}

    return Step("read_page", arguments, READ)


def registered(spec: str) -> tuple[str, list[str]]:
    seed, layout, calls, odd = spec.split(":")
    fixed = {"own": own_words, "returns": lone_returns}.get(seed)
    cases = fixed(layout) if fixed else drawn(seed, layout, int(calls), float(odd))
    BY_ID.update({case.id: case for case in cases})
    return layout, [case.id for case in cases]


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The folder of every run here. The product names a vault's state after its path, so a vault that is built once can
    only stand there again."""
    return tmp_path_factory.mktemp("twins")


def compared(spec: str, out: Path) -> tuple[Any, dict[str, Any]]:
    """The verdict on each step, and what each twin kept."""
    def run(arguments: list[str], log: Path, hash_seed: str, seconds: int = cli.CHILD_SECONDS) -> None:
        here = Path(__file__).resolve()
        built = out / f"built-{layout}"
        if "--build" in arguments:
            # A comparison that broke off leaves these here, and the next one would stop at them and hide its own result.
            for left in ("run", "base"):
                shutil.rmtree(out / left, ignore_errors=True)
            if built.exists():
                shutil.copytree(built, out / "run", symlinks=True)
                return
        path = os.pathsep.join([str(here.parent.parent / name) for name in ("src", "benchmarks")])
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(here), *arguments], check=False, stdout=stream, stderr=stream,
                                  timeout=seconds,
                                  env={**os.environ, SPEC: spec, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": path})
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]
        if "--build" in arguments:
            shutil.copytree(out / "run", built, symlinks=True)

    layout, cases = registered(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "_child", run)
        found = cli.run_fixture("open", layout, cases, cli.SERVED, out)
    return found, {role: pickle.loads((out / f"{role}.pickle").read_bytes()) for role in ("reference", "candidate")}


@pytest.fixture(scope="module")
def own(shared: Path) -> dict[str, Any]:
    """The steps of each twin by case and number, and what the daily audit says of the engine's saves."""
    twins = compared("own:root:0:0", shared)[1]
    steps = {role: {tuple(step["at"]): step for step in twin["steps"]} for role, twin in twins.items()}
    return {**steps, "audit": twins["candidate"]["audit"]}


def contract(step: dict[str, Any]) -> dict[str, Any]:
    """What a full answer says of the page's units."""
    return step["reply"]["diagnostics"]["leaf_result"]["semantic"]["contract_result"]


def test_a_remark_is_not_saved_where_a_section_of_the_vault_swallows_it(own) -> None:
    """Catches a "Saved" for a remark that is none: no reader finds it as one, and the unit's reference that the answer
    gives leads nowhere. The vault has a kind of its own whose heading is "Observations", so all lines under
    it are the text of one unit. Python refuses the save, because it cannot read the new unit back."""
    python, engine = own["reference"]["own section", 0], own["candidate"]["own section", 0]
    assert (python["says"], engine["python_made"]) == (REFUSED, HANDED_BACK)
    units = own["candidate"]["own section", 1]["reply"]["units"]
    is_there = (engine["reply"] or {}).get("unit_ref") in {unit["unit_ref"] for unit in units}
    assert engine["says"] == python["says"], f"the engine says {engine['says']}; the page has the unit: {is_there}"


def test_a_full_answer_counts_the_units_of_the_vaults_own_kinds(own) -> None:
    """Catches a full answer that leaves out the page's recipe: one unit where the page has two."""
    python, engine = own["reference"]["own heading", 0], own["candidate"]["own heading", 0]
    assert engine["python_made"] == HANDED_BACK
    names = ("semantic_unit_count", "rich_unit_count", "kind_counts", "category_counts")
    assert contract(python)["kind_counts"] == {"hypothesis": 1, "recipe": 1}
    assert {name: contract(engine)[name] for name in names} == {name: contract(python)[name] for name in names}


def test_a_full_answer_names_what_is_wrong_with_the_vaults_own_words(own) -> None:
    """Catches a full answer that says nothing was found, where a category of the vault has the name of a shipped one and
    is ignored. Python's says so at each save."""
    python, engine = own["reference"]["own warning", 0], own["candidate"]["own warning", 0]
    assert engine["python_made"] == HANDED_BACK
    codes = [[finding["code"] for finding in contract(step)["findings"]] for step in (python, engine)]
    assert "core_category_shadowed" in codes[0]
    assert codes[1] == codes[0]


def test_the_daily_audit_can_judge_a_save_with_a_line_separator(own) -> None:
    """Catches an audit that takes a line separator (U+2028) in a saved page for the end of the journal's line, which
    keeps that mark as it is. The owner then reads each day that saves could not be judged, and a wrong save of such a
    page is never found."""
    saved = own["candidate"]["line mark", 2]
    assert (saved["says"], saved["python_made"]) == (SAVED, None)
    assert (own["audit"]["saves"], own["audit"]["saves_unread"]) == ({"add_observation": 1}, {})


def test_a_page_that_another_one_replaced_gets_no_remark(own) -> None:
    """Catches a remark that the engine adds to history, where Python tells the person to change the newer page."""
    python, engine = own["reference"]["replaced page", 1], own["candidate"]["replaced page", 1]
    assert (python["says"], engine["says"], engine["python_made"]) == (REPLACED, REPLACED, "page_unported")


def test_a_remark_on_a_page_with_a_carriage_return_inside_a_line_goes_back_to_python(own) -> None:
    """Catches an engine that ends, and every save and read with it, because it looks for the line of a heading behind the
    last one that it knows."""
    python, engine = own["reference"]["lone return", 1], own["candidate"]["lone return", 1]
    assert (python["says"], engine["says"], engine["python_made"]) == (SAVED, SAVED, "page_unported")


@pytest.mark.parametrize("layout", ["root", "nested"])
def test_words_with_a_carriage_return_inside_a_line_are_saved_as_python_saves_them(shared: Path, layout: str) -> None:
    """Catches an engine that ends at such words, and one that writes the next remark on such a page in another way than
    Python. It gives these words back, because a page read again has a line feed where the caller wrote a carriage
    return. The next remark on the page is its own."""
    found, _ = compared(f"returns:{layout}:0:0", shared)
    made = [step.python_made for step in found.steps if step.tool == "add_observation"]
    print(layout, made)
    first, later, refused = made[:len(RETURNS)], made[len(RETURNS):-1], made[-1]
    assert first == ["page_unported"] * len(RETURNS), made
    assert later == [None, None], made
    assert refused is not None, "the engine saved words of two lines as a remark of one"
    assert found.broken == []
    assert {step.name: [f"{diff.cls} | {diff.example}" for diff in step.diffs] for step in found.steps if step.diffs} == {}


def test_random_calls_are_saved_as_python_saves_them(shared: Path) -> None:
    """Catches a row, a file or a field of the answer that the engine gets wrong on a random store and random calls."""
    spec = os.environ.get(SPEC, SMALL)
    found, _ = compared(spec, shared)
    saves = [step for step in found.steps if step.tool == "add_observation"]
    made = Counter(step.python_made or "engine" for step in saves)
    print(f"{spec}: {len(saves)} calls, {dict(made)}")
    assert made["engine"] >= max(1, len(saves) // 5), made  # otherwise the run compared nothing
    assert {step.name: [f"{diff.cls} | {diff.example}" for diff in step.diffs] for step in found.steps if step.diffs} == {}


def main(arguments: list[str]) -> int:
    """One twin, in a process of its own."""
    from read_conformance import fixtures

    small = [("create_note", {"type": "insight", "title": QUIET, "content": f"Tides were low.\n\n{OBSERVED}",
                              "unlinked_reason": ALONE})]
    fixtures.steps = lambda *_: small  # the random pages take the place of the shared fixture's
    registered(os.environ[SPEC])
    return child.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
