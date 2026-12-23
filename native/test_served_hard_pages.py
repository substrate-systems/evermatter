"""What a page is: header, text, words, time. The engine beside Python, on the pages that people write by hand.

These stand beside `test_derive_hard_pages.py`. Two judges. `derive` compares every row that Python stored of a page with the row that the engine derives from the same
bytes. `write_conformance` serves the same calls twice, by Python and by Python's door with the engine behind it, and
compares every row, file and reply. A call that the engine hands back to Python is never a difference.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_served_hard_pages.py``. A longer search:
``EVERMATTER_HARD_PAGES_SEEDS=2-40 pytest native/test_served_hard_pages.py -k generated``.
"""

from __future__ import annotations

import os
import pickle
import random
import re
import subprocess
import sys
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NamedTuple

import pytest

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent.parent / "benchmarks"), str(HERE.parent)]

from write_conformance import cases, cli  # noqa: E402
from write_conformance.cases import (  # noqa: E402
    _ROSTER,
    SAVED,
    TIDE,
    Case,
    Edit,
    Step,
    _create,
    _edit,
    _episode,
    _observe,
    _reply,
)

BINARY = "EVERMATTER_READ_ENGINE_BINARY"
SEEDS, STEPS = "EVERMATTER_HARD_PAGES_SEEDS", "EVERMATTER_HARD_PAGES_STEPS"
LAYOUTS = ("nested", "root")
pytestmark = [
    pytest.mark.timeout(3600),
    pytest.mark.skipif(BINARY not in os.environ, reason=f"{BINARY} names no engine"),
]

#: An invented number of 160 bits, as a wallet or a commit is written.
WALLET = "wallet: 0x" + "12ab" * 10
_FINDING = "## Observations\n\n- [finding] Three tucks hold #harbor\n"


# ---- pages, judged by `derive`

def _headed(fields: str, body: str = "# Pier log\n\nWords stand here.\n") -> str:
    return f"---\ntype: insight\ntitle: Winter splice\n{fields}\n---\n{body}"


def _pictured(fields: str) -> str:
    return f"---\ntype: source\ntitle: Winter splice\nmedia_type: image\n{fields}\n---\n# Pier log\n"


#: What each test reads: one page for each name.
PAGES = {
    "a mark in the header": "---\n\ufefftype: insight\ntitle: Winter splice\n---\n# Pier log\n",
    "a zone after a space": _headed("updated: 2026-01-01 23:30 -05:00"),
    "a Z after a space": _headed("updated: 2026-01-01 23:30 Z"),
    "seconds and a zone in quotes": _headed("updated: '2026-01-01T23:30:00 -05:00'"),
    "a narrow space before the time": _headed("updated: '2026-01-01\u202f23:30'"),
    "a fraction of a minute": _headed("updated: 2026-01-01 23:30.5"),
    "an offset of 75 minutes": _headed("updated: '2026-01-01T23:30+01:75'"),
    "a tab before the time": _headed("updated: 2026-01-01\t23:30:00"),
    "a tab before the zone": _headed("updated: 2026-01-01 23:30:00\t-05:00"),
    "a tab and no such day": _headed("updated: 2026-02-30 \t23:30:00"),
    "a Greek until": _headed("lang: el", "# Pier log\n\nΜένω έως αύριο.\n"),
    "a Greek until alone": "---\ntype: insight\ntitle: έως\n---\n",
    "an id with a mark for hex": _headed('exomem_id: "0xf33418f3d4e7115804f92283868a29"'),
    # Rules whose loss no other test noticed.
    "two ids": _headed(
        "exomem_id: 3f0b7a52-6c1e-4d0f-9a5b-1c2d3e4f5a6b\nevermatter_id: 8c2d1e90-1b7a-4f3c-8d6e-5a4b3c2d1e0f"),
    "a frame": _pictured("parent_media: Evidence/Harbor walk/pier.mp4\ncaptured: 2026-01-01"),
    "a saved name": _pictured("capture_saved_date: '2025-12-24'\ncaptured: 2026-01-01"),
    "a day in another zone": _pictured("capture_date: '2026-01-01T23:30-05:00'"),
    "a name without a word": "---\ntype: insight\n---\nWords stand here.\n",
    **{f"a folded line of {width}": _headed(f"sources: {'oar ' * 16}{'k' * (width - 73)} rope and a sail")
       for width in range(76, 84)},
}


#: The pages whose file name matters.
_NAMED = {"a name without a word": "Notes/-_-.md"}


class Compared(NamedTuple):
    #: The rows of each page that differ, as the engine prints them.
    differences: dict[str, list[str]]
    refused: dict[str, str]
    #: The pages whose rows were compared.
    derived: int
    told: str


def _derived(work: Path, pages: dict[str, str], managed: str = "Knowledge Base") -> Compared:
    """Python's rows of ``pages``, each under a number of its own in Notes, and what the engine derives otherwise."""
    from test_derive_rows import pythons_rows

    named = {_NAMED.get(name, f"Notes/{number:03} page.md"): text for number, (name, text) in enumerate(pages.items())}
    before = f"{managed}/" if managed else ""
    names = dict(zip((before + path for path in named), pages, strict=True))
    store, inputs = pythons_rows(work, 0, 1, named, managed)
    done = subprocess.run([os.environ[BINARY], "derive", "--store", store, "--inputs", inputs, "--show"],
                          capture_output=True, text=True, check=False)
    assert done.returncode in (0, 1), done.stderr
    differences: dict[str, list[str]] = {}
    refused, derived, page = {}, 0, None
    for line in done.stdout.splitlines():
        if line.startswith("refused "):
            path, _, reason = line.removeprefix("refused ").rpartition(": ")
            refused[names.get(path, path)] = reason
        elif found := re.match(r"pages \d+: derived (\d+)", line):
            derived = int(found[1])
            break
        elif line.startswith("  "):
            differences.setdefault(names.get(page, str(page)), []).append(line)
        else:
            page = line
    return Compared(differences, refused, derived, done.stdout)


@pytest.fixture(scope="module")
def pages(tmp_path_factory: pytest.TempPathFactory) -> Compared:
    return _derived(tmp_path_factory.mktemp("pages"), PAGES)


def _same(pages: Compared, name: str, *, is_read: bool = False) -> None:
    """The engine derives Python's rows of the page, or hands it back where it need not read it."""
    assert not (is_read and name in pages.refused), pages.refused[name]
    assert not pages.differences.get(name), "\n".join(pages.differences[name][:12])


def test_a_byte_order_mark_below_the_fence_does_not_empty_the_header(pages: Compared) -> None:
    """A page put together from two files has a byte order mark on the first line of its header. libyaml skips it for
    Python. An engine that takes the header for broken loses the note's title and its type."""
    _same(pages, "a mark in the header")


@pytest.mark.parametrize("name", [
    "a zone after a space", "a Z after a space", "seconds and a zone in quotes", "a narrow space before the time",
    "a fraction of a minute", "an offset of 75 minutes"])
def test_a_time_that_python_reads_is_a_time(pages: Compared, name: str) -> None:
    """`2026-01-01 23:30 -05:00` is how people and other programs write a time. Kept as mere text it gives the note no day,
    so that no search by date finds it, and sorts it by its text and not by its moment. The engine may hand it back."""
    _same(pages, name)


@pytest.mark.parametrize("name", ["a tab before the time", "a tab before the zone", "a tab and no such day"])
def test_a_tab_in_a_time_is_a_space(pages: Compared, name: str) -> None:
    """YAML allows tabs between day, time and zone. An engine that takes such a value for text loses the day of the page,
    and keeps a header that Python calls broken because the day does not exist."""
    _same(pages, name, is_read=True)


@pytest.mark.parametrize("name", ["a Greek until", "a Greek until alone"])
def test_a_greek_word_that_is_all_ending_stays_a_word(pages: Compared, name: str) -> None:
    """The Greek stemmer leaves nothing of `έως` (until) and `εις` (into). Python keeps that empty word in the page's set,
    where the same word of a question finds it. Without it the note no longer holds each word asked for."""
    _same(pages, name, is_read=True)


def test_an_id_that_python_accepts_is_the_id_of_the_page(pages: Compared) -> None:
    """Python's UUID also reads `0x` and 30 digits. Called broken, the note has no address any more. The engine may hand it
    back, as it does the other odd forms."""
    _same(pages, "an id with a mark for hex")


# ---- saves, judged by `write_conformance`

class Served(NamedTuple):
    steps: dict[tuple[str, int], Any]
    #: The two twins' own records of each step.
    python: dict[tuple[str, int], dict[str, Any]]
    engine: dict[tuple[str, int], dict[str, Any]]
    broken: list[str]
    audit: dict[str, Any]

    def files(self, at: tuple[str, int], name: str) -> list[dict[str, Any]]:
        """The files whose path holds ``name`` that the step wrote, in Python's twin and in the engine's."""
        return [{str(address.key[0]): row and row[0] for address, row in twin[at]["changed"].items()
                 if address.sink == "vault" and name in str(address.key[0])} for twin in (self.python, self.engine)]

    def is_engines(self, at: tuple[str, int]) -> bool:
        return self.engine[at]["python_made"] is None

    def differences(self, at: tuple[str, int], name: str = "") -> list[str]:
        return [f"{diff.cls}: {diff.example}" for diff in self.steps[at].diffs if name in diff.example]


def _serve(out: Path, layout: str, make: str) -> Served:
    """The cases that the function ``make`` of this module gives, served in this layout by Python and by the engine."""
    def child(arguments: list[str], log: Path, hash_seed: str) -> None:
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "EVERMATTER_HARD_PAGES_CASES": make,
               "PYTHONPATH": os.pathsep.join([*sys.path[:2], os.environ.get("PYTHONPATH", "")])}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(HERE), *arguments], env=env, stdout=stream, stderr=subprocess.STDOUT,
                                  timeout=1800, check=False)
        assert not done.returncode, "\n".join(log.read_text(encoding="utf-8").splitlines()[-15:])

    out.mkdir(parents=True, exist_ok=True)
    chosen, builtin = _cases(make), cli._child
    cli._child = child
    try:
        run = cli.run_fixture(chosen[0].fixture, layout, [case.id for case in chosen], "served", out)
    finally:
        cli._child = builtin
    python, engine = ({tuple(step["at"]): step for step in pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]}
                      for role in ("reference", "candidate"))
    return Served({tuple(step.at): step for step in run.steps[1:]}, python, engine, run.broken, run.audit or {})


def _cases(make: str) -> Sequence[Case]:
    name, _, seed = make.partition(":")
    return globals()[name](*map(int, filter(None, [seed])))


def _child(arguments: list[str]) -> int:
    from write_conformance import child

    cases.BY_ID.update({case.id: case for case in _cases(os.environ["EVERMATTER_HARD_PAGES_CASES"])})
    return child.main(arguments)


def _letter(title: str, number: int, fields: str, text: str = "The ice is a foot thick.") -> Edit:
    return Edit(f"Sources/Ice letters/{title}", None, f"---\ntype: source\nsource_type: letter\ntitle: {title}\nevermatter_id: "
                f"00000000-0000-4000-8000-{number:012x}\n{fields}\n---\n\n# {title}\n\n{text}\n")


def _cites(title: str, letter: str) -> Step:
    return _create(title, f"Words about rope.\n\n{_FINDING}", sources=[f"[[{letter}]]"])


_ZONED, _SPACED, _RULED, _TWICE = (
    "create_note/hard_zoned", "create_note/hard_spaced", "add_observation/hard_ruled", "save_episode/hard_twice")
#: What the owner's editor put above the first line of a recap's header.
_DOUBLED = {
    "save_episode/hard_wallet": ("Yarn loft", "yarn-loft", f"{WALLET}\n"),
    "save_episode/hard_mark": ("Oil cellar", "oil-cellar", "\ufeff"),
}


def _of_hard_headers() -> Sequence[Case]:
    another = (
        _letter("Zoned letter", 0xF1, "captured: 2026-01-01 23:30 -05:00\ningested_into: []"),
        _letter("Folded letter", 0xF2, "captured: 2026-01-01\ningested_into:\n  - Winter splice\n"),
        # The first letter opens a folder that no index page counts yet, so Python makes the first note.
        _letter("Marlin letter", 0xF3, "captured: 2026-01-01\ningested_into: []"),
    )
    return (
        Case(_ZONED, (_observe(_ROSTER, "The rota was agreed", meanwhile=another), _cites("Rope yarn", "Marlin letter"),
                      _cites("Rope care", "Zoned letter"))),
        Case(_SPACED, (_cites("Bight ends", "Folded letter"),)),
        *(Case(id, (
            _episode(subject, "Sorted the shelf", worked_on=["Counted the boxes"]),
            _observe(TIDE, f"The {subject} was swept", meanwhile=(Edit(f"%{name}%", "type: source\n", f"{line}type: source\n"),)),
            _episode(subject, "Sorted the shelf again", worked_on=["Counted them twice"], episode=_reply(0, "episode")),
        )) for id, (subject, name, line) in _DOUBLED.items()),
    )


@pytest.fixture(scope="module")
def saves(tmp_path_factory: pytest.TempPathFactory) -> Served:
    return _serve(tmp_path_factory.mktemp("saves"), "nested", "_of_hard_headers")


@pytest.mark.parametrize("case", _DOUBLED)
def test_a_second_recap_of_a_conversation_makes_no_second_page(saves: Served, case: str) -> None:
    """The owner keeps a wallet in the header of a recap, or an editor put a byte order mark there. An engine that reads the
    header as broken finds no `episode` in it and takes the conversation for a new one. The next recap then says "Saved",
    and the vault holds two pages of one conversation: the old one goes on as if it were current, and the new one has
    another id. Python rewrites the page, or says that it cannot."""
    python, engine = (
        {path for path in files if "/Episodes/" in path and files[path]}
        for files in saves.files((case, 2), _DOUBLED[case][1])
    )
    assert not saves.is_engines((case, 2)) or engine == python


def test_a_cited_letter_keeps_its_day(saves: Served) -> None:
    """A new note cites a letter that says `captured: 2026-01-01 23:30 -05:00`. An engine that knows no such time leaves the
    letter without a day in the index: a search for the letters of January no longer finds it, though nobody edited it.
    It may hand the save back."""
    assert not saves.is_engines((_ZONED, 2)) or not saves.differences((_ZONED, 2), "Zoned letter")


def test_a_cited_letter_gains_its_line_where_python_writes_it(saves: Served) -> None:
    """A letter's header ends with a list and an empty line. The new item belongs right below the list, not below that line."""
    assert saves.is_engines((_SPACED, 0))
    python, engine = saves.files((_SPACED, 0), "Folded letter")
    assert engine == python


# ---- rules whose loss no other test noticed

@pytest.mark.parametrize("name", ["two ids", "a frame", "a saved name", "a day in another zone", "a name without a word"]
                         + [f"a folded line of {width}" for width in range(76, 84)])
def test_a_page_gives_pythons_rows(pages: Compared, name: str) -> None:
    """Each page shows one rule: two ids that contradict each other are no id, a frame of a video has no day of its own, a
    picture's day comes from its saved name first, a day is that of the moment in UTC, a long text of the header
    folds behind column 80, and a page whose file name holds no word is called by its
    path. A search by day or by id would else show another page."""
    assert name not in pages.refused
    _same(pages, name)


def _of_rules() -> Sequence[Case]:
    def page(title: str, number: int, fields: str, text: str) -> Edit:
        return Edit(title, None, f"---\ntype: insight\ntitle: {title}\nevermatter_id: 00000000-0000-4000-8000-{number:012x}\n"
                    f"updated: 2026-01-01\n{fields}---\n{text}")

    another = (
        page("Ruled wharf", 0xE1, "", f"# Ruled wharf\n\n{_FINDING}\n## Older words\n\n---\n\nAfter the rule.\n"),
        page("Keel paper", 0xE2, f"transcription: {{sha256: {'ab' * 32}, origin: a paper}}\n",
             f"\n# Keel paper\n\nWords stand here.\n\n{_FINDING}"),
    )

    def status(name: str, old: str, new: str) -> Step:
        return _observe(TIDE, f"The {name} was seen", meanwhile=(Edit(f"%{name}%", old, new),))

    def recap(subject: str, summary: str) -> Step:
        return _episode(subject, summary, worked_on=[f"{summary} by hand"], episode=_reply(0, "episode"))

    return (
        Case(_RULED, (
            _observe(_ROSTER, "The rota was agreed", meanwhile=another),
            _observe("Ruled wharf", "The mist rose"),
            _edit("Keel paper", "replace_text", old_text="Words", new_text="Terms"),
        )),
        Case(_TWICE, (
            _episode("Sail loft", "Cut the sail", worked_on=["Measured it"]),
            status("sail-loft", "source_type: ", "status: superseded\nsource_type: "),
            recap("Mast loft", "Cut the mast"),
            status("sail-loft", "status: superseded\n", ""),
            recap("Mast loft", "Planed the mast"),
        )),
    )


@pytest.fixture(scope="module")
def rules(tmp_path_factory: pytest.TempPathFactory) -> Served:
    return _serve(tmp_path_factory.mktemp("rules"), "nested", "_of_rules")


@pytest.mark.parametrize("at", [(_RULED, 1), (_RULED, 2), (_TWICE, 4)])
def test_a_save_leaves_what_python_leaves(rules: Served, at: tuple[str, int]) -> None:
    """A rule in the text below an observation, a page that was written from an original, and the latest of
    two live recaps of one conversation. The engine may hand each back, and else saves as Python."""
    assert rules.python[at]["says"] == SAVED
    assert not rules.steps[at].diffs, [f"{diff.cls}: {diff.example}" for diff in rules.steps[at].diffs[:5]]


# ---- generated stores and calls

_TITLES = (
    "Winter splice", "Anchor paint", "Tide clock", "Jõe kaart", "Речной лоцман", "Σκάφος ρυμουλκό", "Հին նավամատույց", "潮汐 記録",
    "سجل الميناء", "Çelik halat", "Zinc bucket", "Straße nach Norden", "Éclair bleu", "Oak barrel", "Mooring ring", "Fog horn",
    "Quay lamp", "Ĳsselmeer boot", "İskele defteri", "Bilge pump",
)
_WORDS = (
    "rope", "Tide", "jäämurdja", "ледокол", "Θάλασσα", "σκάφος", "նավակ", "港の灯", "ميناء", "e\u0301tale", "so\u00adft", "ﬁne",
    "naïve", "🛥️", "👩‍🔧", "1:30", "012", "0x1f", "ẞ", "İstanbul", "ice-cold", "don't", "C++", "a_b", "x" * 130, "٣٤", "½", "ǅ", "ςΣ",
    "έως", "ΕΙΣ",
)
#: What people write behind a key.
_VALUES = (
    "yes", "No", "~", "''", "012", "1:30", ".5", "-0.0", "1e3", "0x1F", "0b11", "1_000", "9223372036854775807", ".inf", "2026-12-31",
    "2026-01-01T00:00:00+14:00", "2025-12-31T23:59:59.9-11:00", "'2024-02-29'", "2024-2-9 1:02:03", "[a, [b]]", "{k: v}", "&a x",
    "!!str 7", "|\n  one\n   two\n", ">-\n  one\n  two", "plain # said", "'it''s'", '"\\u00e9\\n"', "[]", "[1, 1.0, '1']",
    WALLET.removeprefix("wallet: "), "2026-01-01 23:30 -05:00", "2026-01-01\t23:30:00 \tZ", "*",
)
_PICTURED = (
    ("parent_media", "Evidence/Harbor walk/pier.mp4"), ("capture_saved_date", "'2025-12-24'"), ("captured", "2026-01-01"),
    ("capture_date", "'2026-01-01T23:30-05:00'"), ("camera_model", "Brass eye"), ("sources", f"{'oar ' * 16}kkkkkkkk rope and a sail"),
)
_KEYS = (
    "project", "aliases", "status", "captured", "source", "topics", "summary", "capture_date", "created", "domain", "scope", "related",
    "speakers", "note", "url", "frame_ts", "capture_lat", "description", "sources",
)


#: What the letters of the generated stores say of the notes made from them.
_INGESTED = {"two": " []", "one": "", "ten": "\n- Winter splice", "six": " [Tide clock]", "nine": "\n  - Winter splice\n"}


def _words(c: random.Random, most: int) -> str:
    text = " ".join(c.choice(_WORDS) for _ in range(c.randint(1, most)))
    return unicodedata.normalize(c.choice(("NFC", "NFD")), text) if c.random() < 0.3 else text


def _odd_page(c: random.Random, title: str, number: int, *, is_wild: bool) -> str:
    """A page of an invented harbor. A wild one may have a header that is none and values that no save would take."""
    fields = {"type": "insight", "title": title, "evermatter_id": f"00000000-0000-4000-8000-{number:012x}",
              "updated": "2026-01-01"}
    if is_wild:
        fields.update((c.choice(_KEYS), c.choice(_VALUES)) for _ in range(c.randint(0, 4)))
        if c.random() < 0.4:
            fields.update({"media_type": "image", **dict(c.sample(_PICTURED, 2))})
        if c.random() < 0.1:
            fields["exomem_id"] = f"00000000-0000-4000-8000-{c.choice((number, 0xC00)):012x}"
        for key in ("type", "updated", "title", "tags"):
            if c.random() < 0.15:
                fields[key] = c.choice(_VALUES)
    else:
        fields.update((c.choice(("note", "keeper", "berth")), c.choice(_VALUES[:-1])) for _ in range(c.randint(0, 2)))
    lines = [f"{key}: {value}" for key, value in fields.items()]
    c.shuffle(lines)
    if c.random() < 0.3:
        lines.insert(c.randrange(len(lines)), "# a remark")
    if is_wild and c.random() < 0.1:
        lines.append(c.choice(("tags: [", "\tx: 1", "title: twice", "- item", "x: *none", "...")))
    body = [f"# {title}", "", f"Words stand here, {_words(c, 9)}.", ""]
    if c.random() < 0.5:
        blocks = ("- one\n  - two", "> said", "```\n## Observations\n```", "~~~\n[[no link]]\n~~~", "a | b\n--|--\n1 | 2", "* * *")
        body += [c.choice(blocks), ""]
    body += [f"See [[{c.choice(_TITLES)}]] and [[Notes/Insights/{c.choice(_TITLES)}|{_words(c, 1)}]].", "", "## Observations", ""]
    body += [f"- [finding] {_words(c, 6)} #harbor" for _ in range(c.randint(1, 3))]
    if c.random() < 0.3:
        body += ["", "## Later", "", "---", "", _words(c, 3)]
    fence = "" if is_wild and c.random() < 0.05 else "---"
    text = "\n".join(["---", *lines, fence, *([""] if c.random() < 0.6 else []), *body]) + c.choice(("\n", "\n", "", "\n\n\n"))
    return text.replace("\n", "\r\n") if c.random() < 0.15 else text


@pytest.mark.parametrize("layout", LAYOUTS)
def test_generated_pages_give_pythons_rows(tmp_path: Path, layout: str) -> None:
    """Pages with odd headers, letters and line ends: every row that Python keeps of them is the engine's too."""
    for seed in _seeds():
        c = random.Random(f"pages {seed}")
        pages = {f"{seed}-{n}": _odd_page(c, c.choice(_TITLES), n + 1, is_wild=True) for n in range(150)}
        (work := tmp_path / str(seed)).mkdir()
        found = _derived(work, pages, "Knowledge Base" if layout == "nested" else "")
        assert not found.differences, "\n\n".join(
            f"{pages.get(name)}\n" + "\n".join(lines[:6]) for name, lines in list(found.differences.items())[:3])
        assert found.derived > len(pages) // 2, found.told[-2000:]


def _generated(seed: int) -> Sequence[Case]:
    """Eight odd pages of another writer, and random saves on them while that writer moves, archives and removes some."""
    c = random.Random(f"calls {seed}")
    titles = c.sample(_TITLES, 9)
    written = {title: _odd_page(c, title, 0xA00 + n, is_wild=False) for n, title in enumerate(titles[:7])}
    ids = {title: f"00000000-0000-4000-8000-{0xA00 + n:012x}" for n, title in enumerate(written)}
    # The same title twice, under another file name.
    twin = Edit("Second berth", None, _odd_page(c, titles[0], 0xAFF, is_wild=False))
    letters = [_letter(f"Letter {word}", 0xB00 + n, f"captured: 2026-01-0{n + 1}\ningested_into:{value}")
               for n, (word, value) in enumerate(_INGESTED.items())]
    another = (*(Edit(title, None, text) for title, text in written.items()), twin, *letters)
    steps = [_observe(_ROSTER, "The rota was agreed", meanwhile=another)]
    whole, live, episodes, fresh = list(written)[1:], list(written)[1:], [], iter(titles[7:])
    made = {"observe": 4, "edit": 3, "tag": 2, "create": 2, "recap": 2, "revise": 2, "other": 2}
    while len(steps) < 1 + int(os.environ.get(STEPS, "5")):
        kind = c.choices(list(made), list(made.values()))[0]
        text = " ".join(_words(c, 5).split())
        if kind == "observe":
            steps.append(_observe(c.choice(live), f"{text} {len(steps)}", tags=["harbor"]))
        elif kind == "edit" and whole:
            page = whole.pop(c.randrange(len(whole)))
            steps.append(_edit(page, "replace_text", old_text="Words stand here", new_text=text))
        elif kind == "tag":
            steps.append(_edit(c.choice(live), "set_tags", tags=c.sample(["harbor", "ice", "No", "1:30", "õli", "a-b", "2026-01-01"], 2)))
        elif kind == "create" and (title := next(fresh, None)):
            linked = c.choice(live)
            links = f"[[{linked}]] and [[{ids[linked]}]]" if c.random() < 0.5 else f"[[Notes/Insights/{linked}]]"
            letter = f"[[Letter {c.choice(list(_INGESTED))}]]"
            steps.append(_create(title, f"About {text}, see {links}.\n\n{_FINDING}", sources=[letter]))
        elif kind == "recap":
            episodes.append(len(steps))
            steps.append(_episode(
                f"Berth {len(steps)} log", text, worked_on=[text], decided=[f"{text} stays"], open=[_words(c, 2)]))
        elif kind == "revise" and episodes:
            step = c.choice(episodes)
            steps.append(_episode(
                f"Berth {step} log", f"{text} again", worked_on=[f"{text} {len(steps)}"], episode=_reply(step, "episode")))
        elif kind == "other" and len(live) > 3:
            page = live.pop(c.randrange(len(live)))
            whole = [title for title in whole if title != page]
            change = c.choice((
                Edit(page, "", "", f"Moved berth {len(steps)}"), Edit(page),
                Edit(page, "updated: ", "status: archived\nupdated: ")))
            steps.append(_observe(TIDE, f"{text} {len(steps)}", meanwhile=(change,)))
    return (Case(f"add_observation/hard_generated_{seed}", steps),)


def _seeds() -> range:
    first, _, last = os.environ.get(SEEDS, "1").partition("-")
    return range(int(first), int(last or first) + 1)


@pytest.mark.skipif(SEEDS not in os.environ, reason=f"{SEEDS} names no seeds")
@pytest.mark.parametrize("layout", LAYOUTS)
def test_generated_saves_leave_what_python_leaves(tmp_path: Path, layout: str) -> None:
    """Random saves on odd pages beside another writer: rows, files and replies of both twins are the same after each, and
    the rows that Python derives anew from the saved pages are the stored ones."""
    for seed in _seeds():
        served = _serve(tmp_path / str(seed), layout, f"_generated:{seed}")
        wrong = [f"seed {seed} {at[1]} {step.command} {diff.cls}: {diff.example}"
                 for at, step in served.steps.items() for diff in step.diffs]
        assert not wrong, "\n".join(wrong[:12])
        assert served.audit["state"] != "different", served.audit["examples"]
        own = sum(step["python_made"] is None and step["says"] == SAVED for step in served.engine.values())
        assert own >= 2, f"seed {seed}: the engine made {own} saves"


if __name__ == "__main__":
    raise SystemExit(_child(sys.argv[1:]))
