"""What a page of an unusual shape says, read by the engine and by Python: its units, links, names and graph.

These stand beside `test_derive_rows.py` and `test_served_saves.py`. Each holds a shape that the engine once read in
another way than Python, or a rule whose loss no other test noticed.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_derive_hard_pages.py``.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "benchmarks")]

import test_derive_rows  # noqa: E402
from test_derive_rows import compared, engine, pythons_rows  # noqa: E402, F401
from write_conformance import between, cases, child, cli, served  # noqa: E402

pytestmark = pytest.mark.timeout(600)

#: An invented wallet address: a whole number of 160 bits, as YAML reads it.
WIDE = "0x" + "12ab" * 10


def a_person(name: str, more: str = "", kind: str = "person", folder: str = "People") -> dict[str, str]:
    """An active Entity in a registered folder: only such a page is found by its name in other pages' text."""
    header = f"type: entity\nentity_type: {kind}\nstatus: active\n{more}"
    return {f"Entities/{folder}/{name}.md": f"---\n{header}---\n# {name}\n\nAn invented page.\n"}


def only(engine: Path, work: Path, pages: dict[str, str], managed: str = "") -> tuple[int, str, Path]:  # noqa: F811
    """Whether the engine derives `pages` as Python did: its exit code, the tables that differ, and Python's store."""
    store, inputs = pythons_rows(work, 0, 1, pages, managed)
    result = compared(engine, store, inputs)
    said = [line for line in result.stdout.splitlines() if " unequal " in line and " unequal      0" not in line]
    return result.returncode, "\n".join([*said, result.stderr]), store


def rows(store: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(store)) as conn:
        return conn.execute(sql).fetchall()


MENTIONS = """SELECT s.path, d.path FROM graph_edges g JOIN graph_nodes s ON s.node_key = g.src_key
JOIN graph_nodes d ON d.node_key = g.dst_key WHERE g.origin = 'name_mention' ORDER BY 1, 2"""


@pytest.mark.parametrize("managed", ["", "Knowledge Base"], ids=["root", "nested"])
def test_the_entities_that_a_text_names_are_those_that_python_finds(engine, tmp_path, managed):  # noqa: F811
    """A person's page would list a note that names somebody else, or miss one. `test_derive_rows.py` has no edge of a
    name: an engine that gave a shared name to its first owner, counted each name once or read a name over two lines passed."""
    pages = {
        **a_person("Zeno Harbor", 'aliases: ["Tide Keeper"]\n'), **a_person("Orla Finch", 'aliases: ["Tide Keeper", "OX"]\n'),
        **a_person("Mira Quay", "name_mentions: off\n"), **a_person("Basalt Pier", kind="concept", folder="Concepts"),
        "Notes/shared alias.md": "# Shared alias\n\nThe Tide Keeper rang the bell.\n",
        "Notes/named and linked.md": "# Named and linked\n\nOrla Finch rang it, says [[Orla Finch]].\n",
        "Notes/several times.md": "# Several times\n\nZeno Harbor came. Zeno Harbor left; zeno harbor slept.\n",
        "Notes/two lines.md": "# Two lines\n\nThe bell of Zeno\nHarbor rang near Basalt  Pier.\n",
        "Notes/other case.md": "# Other case\n\nAn ox stood there, and OX signed ORLA FINCH.\n",
        "Notes/in a unit.md": "# In a unit\n\nOrla Finch came.\n\n- [finding] Orla Finch saw Zeno Harbor ^seen-1\n\n"
                              "## Risk\n- id: rope-1\n\nBasalt Pier leans.\n",
        "Notes/not in words.md": "# Not in words\n\n`Orla Finch` and [Zeno Harbor](other.md) and Mira Quay.\n",
    }
    code, said, store = only(engine, tmp_path, pages, managed)
    assert code == 0, said
    named = {(source.rsplit("/", 1)[-1], target.rsplit("/", 1)[-1]) for source, target in rows(store, MENTIONS)}
    assert ("several times.md", "Zeno Harbor.md") in named, "nothing was compared"
    assert ("in a unit.md", "Zeno Harbor.md") in named
    assert not {source for source, _target in named} & {"shared alias.md", "named and linked.md"}


def test_a_link_to_a_name_that_two_units_carry_reaches_neither(engine, tmp_path):  # noqa: F811
    """A reader would be sent to the first of two claims as if it were the one that the link means."""
    pages = {
        "Notes/twice named.md": "# Twice named\n\n- [finding] one ^bell-1\n- [finding] two ^bell-1\n\n## Risk\n- id: rope-1\n\nThe rope frays.\n\n- a strand ^strand-1\n\n"
                                "## Claim\n- id: tide-1\n\nThe tide turns.\n\n- a strand ^strand-1\n",
        "Notes/linking page.md": "# Linking page\n\nSee [[twice named#^strand-1]], [[twice named#^bell-1]], "
                                 "[[twice named#^rope-1]] and [[twice named#^gone-1]].\n",
    }
    code, said, store = only(engine, tmp_path, pages)
    assert code == 0, said
    landed = rows(store, "SELECT resolution FROM graph_unit_links WHERE source_path LIKE '%linking page.md' ORDER BY occurrence")
    assert [each for each, in landed] == ["ambiguous", "ambiguous", "unit", "missing"]


def test_a_path_whose_new_page_has_no_identity_still_means_the_page_that_left_it(engine, tmp_path):  # noqa: F811
    """A link to a page that moved would lead to a stray file that somebody put at the old path."""
    pages = {
        "Notes/moved pier.md": a_page("Moved pier", "Words.", "moved_from: [Notes/old pier.md]\n"),
        "Notes/old pier.md": "# Stray file\n\nOther words.\n", "Notes/linking page.md": "# Linking page\n\nSee [[Notes/old pier]].\n",
    }
    code, said, store = only(engine, tmp_path, pages)
    assert code == 0, said
    assert rows(store, "SELECT dst_key FROM graph_edges WHERE origin = 'wikilink' AND src_key LIKE '%linking page.md'") == [
        ("file:Notes/moved pier.md",)]


def test_a_later_row_of_a_unit_replaces_an_earlier_one(engine, tmp_path):  # noqa: F811
    """A claim that its author corrected with a second row would keep the older date and the older verdict."""
    text = ("# Corrected claim\n\n## Hypothesis\n- verdict: open\n- check_by: 2025-12-31\n- check_by: 2026-01-01\n"
            "- verdict: refuted\n- credence: 0.9\n- credence: 0.1\n\nThe quay sinks.\n")
    code, said, store = only(engine, tmp_path, {"Notes/corrected claim.md": text})
    assert code == 0, said
    assert rows(store, "SELECT verdict, check_by_day FROM semantic_units WHERE parent_path LIKE '%corrected claim.md'") == [
        ("refuted", "2026-01-01")]


@pytest.mark.parametrize("header", [
    f"wallet: {WIDE}", "meter: 340282366920938463463374607431768211456", "meter: -340282366920938463463374607431768211456",
    "mask: 0b" + "10" * 70, "mask: 0" + "7" * 50, "clock: 1" + ":59" * 24, f"{WIDE}: x", f"seen: [{WIDE}, 1]",
], ids=["an address", "39 digits", "a negative one", "binary", "octal", "base 60", "a key", "in a list"])
def test_a_header_with_a_wide_number_is_read_or_handed_back(engine, tmp_path, header):  # noqa: F811
    """The page's type, identity, state and class of access would be gone in what the engine derives. It may hand such a
    page back, as it does for a number of 20 digits, but not read it as a page without a header."""
    pages = {"Notes/wide number.md": a_page("Wide number", "Words.", f"{header}\nstatus: superseded\nsensitivity: [health]\n")}
    code, said, _store = only(engine, tmp_path, pages)
    assert code == 0, said


@pytest.mark.parametrize(("name", "text"), [
    ("Zeno 𠮷野.jp", "The bell of Zeno 𠮷野.jp rang."), ("harbor.io", "See 🔗harbor.io today."),
    ("𠮷野.jp", "We asked 𠮷野.jp today."),
], ids=["a rare letter in a name", "emoji before a domain", "a rare letter"])
def test_a_name_beside_a_letter_beyond_the_first_plane_is_found(engine, tmp_path, name, text):  # noqa: F811
    """A note names a company by its domain right after an emoji, or a person whose name has a rare Chinese letter. An
    engine that takes the words for a web link loses the note on that Entity's page: linkify-it-py's own class of the
    letters of a host ends at U+FFFF."""
    code, said, store = only(engine, tmp_path, {**a_person(name), "Notes/quay letter.md": f"# Quay letter\n\n{text}\n"})
    assert rows(store, MENTIONS), "Python finds the name"
    assert code == 0, said


def test_a_link_to_an_empty_block_name_lands_where_python_lands_it(engine, tmp_path):  # noqa: F811
    """`[[#^]]` beside a unit whose `id:` row is still blank: Python shows the link as one to that unit. An empty name
    should name nothing, but rows that differ with the writer would come and go with each save."""
    text = "# Blank name\n\nSee [[#^]].\n\n### Risk\n- id: \n\nThe rope frays.\n"
    code, said, store = only(engine, tmp_path, {"Notes/blank name.md": text})
    assert rows(store, "SELECT resolution FROM graph_unit_links"), "the store holds the link"
    assert code == 0, said


@pytest.mark.parametrize("stated", [
    "2026-03-01 10:00:00 +0200", "2026-03-01 10:00:00 +02:00", "2026-03-01T10:00x+02:00", "2026-03-01\\u00a010:00:00",
    "2026-03-01T23:00:00+02:60", "2026-03-01T24:00:00", "2026-03-01T1000", "2026-03-01T10:00:00+02:00:00.5",
    "2026-03-01 (a guess)", "2026-03-01T9:00", "2026-03-01T",
])
def test_a_time_in_an_unusual_form_is_read_or_handed_back(engine, tmp_path, stated):  # noqa: F811
    """A page dated as `git log` writes a time would stand as one without a day, last in each list by date."""
    pages = {"Notes/rare time.md": a_page("Rare time", "Words.", f'updated: "{stated}"\n')}
    code, said, _store = only(engine, tmp_path, pages)
    assert code == 0, said


NAMES = ("Zinc quay", "Harbor deck", "Café corner", "Cafe\u0301 corner", "Straße Nord", "STRASSE NORD", "ﬁsh pond", "Orla Finch",
         "Logs/Zinc quay", "Knowledge Base/Logs/Harbor deck", "नाव list", "Mooring%20list", "Harbor#log", "İzmir dock")
ENDS = ("", "", "", "", ".md", "#^bell-1", "#bell-1", "#Finding", "#a#b", "#^bell-1 ", "#unit-" + "ab" * 32)
FORMS = ("[[%s]]",) * 9 + ("[[%s|the quay]]", "[[%s|a|b]]", "![[%s]]", "\\[[%s]]", "[[[%s]]]", "[[%s]", "`[[%s]]`", "<b>[[%s]]</b>", "<!-- [[%s]] -->",
                           "[^1]: [[%s]]", "[t]([[%s]])", "| a | [[%s\\|b]] |\n|---|---|\n", "- supports: [[%s]]\n", "- refutes [[%s]] tail\n",
                           "- relations: supports: [[%s]], refutes: [[Zinc quay|a, b]]\n", "    [[%s]]\n", "## See [[%s]]\n", "[[%s\n]]")
PIECES = ("\n",) * 9 + ("\n\n",) * 7 + (" ",) * 12 + (
    "\t", "\r\n", "\r", "\v", "\u2028", "\x85", "\u00a0", "\u200b", "\ufeff", "## Finding\n", "### Risk\n", "## Claim: x\n", "# ", "## Relations\n",
    "- [finding] ", "- [Risk, idea] ", "+ [question] ", "- [x] ", "  - [finding] ", "    - [risk] ", "1. [finding] ", "> - [finding] ", "- - ",
    " ^bell-1", " ^bell-2", "^bell-1", " #tag/sub", " #1", " (a (b) c)", "- id: bell-1\n", "- id: bell-2\n", "- category: Risk, Finding\n",
    "- as_of: 2024-02-30\n", "- until: 2025-12-31\n", "- as_of: 2026-01-01T00:00:00+02:00\n", "- credence: 1e999\n", "- credence: 0.5\n",
    "- verdict: refuted\n", "- status: superseded\n", "- superseded_by: [[Zinc quay]]\n", "- Id:: q\n", "`", "``", "```\n", "~~~\n", "<!--", "-->",
    "<div>\n", "</div>\n", "<b>", "[", "]", "(", ")", "[[", "]]", "|", "\\", "\n---\n", "[a]: b.md\n", "&amp;", "x.md", "https://pier.example/a",
    "Orla Finch", "Orla\nFinch", "Orla  Finch", "ORLA FINCH", "**Orla** Finch", "[Orla Finch](x.md)", "Orla Finch's", "Tide Keeper", "Zinc quay",
    "e\u0301", "é", "ß", "ẞ", "ſ", "港、港", "नाव", "٣", "18446744073709551616", "word",
)
HEADERS = (
    "type: Insight", "type: 12", "status: superseded", "status: ' Draft '", "status: no", "superseded_by: '[[Harbor deck]]'",
    "supersedes: ['[[Zinc quay]]', '[[]]', '[[Nobody yet]]']", "sources: ['[[Café corner#^bell-1]]', Zinc quay]", "updated: 2024-02-30",
    "updated: '2025-12-31T23:59:59-05:30'", "title: '007'", "title: 2026-01-01", "title: Zinc quay", "title: '  '", "tags: [2024, null, ẞ]",
    "moved_from: Logs/Zinc quay.md", "big: 9223372036854775807", "project: harbor", "sensitivity: [health]", "related: '[[#^bell-1]]'",
)


def a_mixed_page(chance: random.Random) -> bytes:
    """A page of Markdown pieces that fit together by chance alone, as a hand-written page never puts them."""
    def piece() -> str:
        if chance.random() > 0.2:
            return chance.choice(PIECES)
        return chance.choice(FORMS) % (chance.choice(NAMES) + chance.choice(ENDS))

    fields = chance.sample(HEADERS, chance.choice((0, 1, 2, 4)))
    if chance.random() < 0.7:
        fields += ["type: insight", f"evermatter_id: {uuid.UUID(int=chance.getrandbits(128), version=4)}"]
    fields = list({field.split(":")[0]: field for field in fields}.values())
    body = "".join(piece() for _ in range(chance.choice((3, 8, 20, 40, 90))))
    text = ("---\n" + "\n".join(fields) + "\n---\n" if fields else "") + body
    return (text.replace("\n", "\r\n") if chance.random() < 0.15 else text).encode()


@pytest.mark.parametrize(("managed", "seed"), [("", 41), ("Knowledge Base", 42)], ids=["root", "nested"])
def test_pages_put_together_by_chance_give_pythons_rows(engine, tmp_path, monkeypatch, managed, seed):  # noqa: F811
    """A unit, a link or a name that the engine reads otherwise in a page of an unusual shape. The shapes of the defects
    above are left out, so that this finds the next one."""
    monkeypatch.setattr(test_derive_rows, "a_page", a_mixed_page)
    monkeypatch.setattr(test_derive_rows, "a_picture", a_mixed_page)
    named = {f"Logs/{name}.md": None for name in ("Zinc quay", "Harbor deck", "Cafe\u0301 corner", "Straße Nord", "İzmir dock")}
    named |= {"Notes/Zinc quay.md": None, **a_person("Orla Finch", 'aliases: ["Tide Keeper"]\n'), **a_person("Zeno Harbor", 'aliases: ["word"]\n')}
    store, inputs = pythons_rows(tmp_path, 600, seed, named, managed)
    result = compared(engine, store, inputs)
    assert result.returncode == 0, result.stdout + result.stderr
    counted = {line.split()[0]: line.split() for line in result.stdout.splitlines() if " derived " in line and " stored " in line}
    least = {"pages": 200, "semantic_units": 200, "graph_unit_links": 40, "graph_edges": 400, "name_mention_fts": 200}
    assert {table: int(counted[table][4]) for table in least if int(counted[table][4]) < least[table]} == {}, "too little was compared"
    assert len(rows(store, MENTIONS)) >= 10


# Real saves. The twins of `write_conformance` serve the same calls on two copies of one store: Python alone, and Python
# with the engine behind its door. This file is also the program of each twin, which adds what the shared cases have no
# word for: pages that another writer left in the store before a call.

PLAN = "HARD_PAGES_PLAN"
KIND = "add_observation/of a plan"
STANDALONE = "Invented standalone page."


def the_case(plan: list[dict]) -> str:
    """The plan as one case of `write_conformance`."""
    def step(call: dict) -> cases.Step:
        def arguments(replies: list) -> dict:
            return {name: replies[value["$reply"][0]][value["$reply"][1]] if isinstance(value, dict) else value
                    for name, value in call["arguments"].items()}
        return cases.Step(call["tool"], arguments, "saved")

    cases.BY_ID[KIND] = cases.Case(KIND, [step(call) for call in plan])
    return KIND


def twin(arguments: list[str]) -> int:
    """One twin. Before a call it commits the pages that the plan says another writer left."""
    from evermatter.kbdir import managed_join
    from evermatter.vault_store import write

    plan = json.loads(Path(os.environ[PLAN]).read_text(encoding="utf-8"))
    the_case(plan)
    if "--build" not in arguments:
        coming, look = iter(plan), child._titles_at_hand

        def titles(vault: Path, *more):  # each call of the twin begins with this look at the vault
            if left := next(coming).get("left"):
                puts = tuple(write.PagePut(managed_join(path), text.encode()) for path, text in left.items())
                change = write.StoreChange(write.Origin.GOVERNED, "another writer", puts=puts)
                between.with_writer(vault, lambda writer: write.commit(writer, change))
            return look(vault, *more)

        child._titles_at_hand = titles
    return child.main(arguments)


class Saved(NamedTuple):
    by: str
    #: Each class of difference between the twins, with an example.
    different: dict[str, str]


def saved(work: Path, layout: str, plan: list[dict], monkeypatch: pytest.MonkeyPatch) -> list[Saved]:
    """Who made each call, and what differs after it. A commit from outside stamps the time on a page, so times are out."""
    (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def spawn(arguments: list[str], log: Path, seed: str) -> None:
        with log.open("w", encoding="utf-8") as said:
            done = subprocess.run([sys.executable, __file__, *arguments], stdout=said, stderr=subprocess.STDOUT, timeout=500,
                                  env={**os.environ, "PYTHONHASHSEED": seed, PLAN: str(work / "plan.json")}, check=False)
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-3000:]

    monkeypatch.setattr(cli, "_child", spawn)
    monkeypatch.setitem(cases.BY_ID, KIND, None)
    score, kept = cli.score, []
    monkeypatch.setattr(cli, "score", lambda *given: kept.append(given) or score(*given))
    run = cli.run_fixture("open", layout, [the_case(plan)], cli.SERVED, work)
    [(_fixture, reference, _candidate, *_more)] = kept
    assert [step["says"] for step in reference["steps"]] == ["saved"] * len(plan), "each call of the plan is a save"
    opening, *steps = run.steps
    assert (run.broken, opening.diffs) == ([], []), "the twins differ before the first call"
    return [Saved(step.python_made or "core", {each.cls: each.example for each in step.diffs if ".mtime_ns" not in each.cls})
            for step in steps]


def a_page(title: str, body: str, more: str = "") -> str:
    identity = uuid.uuid5(uuid.NAMESPACE_URL, title)
    return f"---\ntype: insight\ntitle: {json.dumps(title, ensure_ascii=False)}\nevermatter_id: {identity}\n{more}---\n# {title}\n\n{body}\n"


def create(title: str, text: str = "A board hangs here.", **more) -> dict:
    return {"tool": "create_note", "arguments": {
        "title": title, "type": "insight", "content": f"{text}\n\n- [finding] The {title} holds\n", "unlinked_reason": STANDALONE}, **more}


def observe(note: object, text: str, **more) -> dict:
    return {"tool": "add_observation", "arguments": {
        "note": note, "category": "finding", "text": text, "unlinked_reason": STANDALONE, **more}}


needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_a_new_page_moves_every_link_that_now_means_it(tmp_path, monkeypatch, layout):
    """A page that waited for the new one would stay unlinked, or keep pointing at the page that had the name before.
    The links find the new page by its title alone, by another spelling of one letter, and in place of a page whose
    name differs in case. The last of these loses the unit that it named: the store must say so, and still say so after
    the next save that touches the page. An engine that forgot either passed the cases of `test_served_saves.py` for
    `add_observation`, `create_note` and `edit_note`."""
    left = {
        "Logs/waiting for a title.md": a_page("Waiting page", "See [[Rope: the deck?]]."),
        "Logs/other spelling.md": a_page("Other spelling", "See [[Café corner]] and [[Cafe\u0301 corner]]."),
        "Logs/Zinc Quay.md": a_page("Old holder", "- [finding] The quay is old ^bell-1"),
        **{f"Logs/crowd {number:02}.md": a_page(f"Crowd {number}", "See [[Broad pier]] and [[Broad steps]].") for number in range(32)},
        "Logs/one too many.md": a_page("One too many", "See [[Broad steps]]."),
        **a_person("Orla Finch"),
    }
    later = {"Logs/keeps a unit.md": a_page("Keeps a unit", "See [[zinc quay#^bell-1]] and [[Harbor deck]].")}
    run = saved(tmp_path, layout, [
        create("Quiet start", left=left), create("Quiet end", left=later), create("Quiet middle"), create("Rope: the deck?"),
        create("Cafe\u0301 corner"), create("zinc quay"), create("Harbor deck"), create("Broad pier"), create("Broad steps"),
    ], monkeypatch)
    assert [step.different for step in run] == [{}] * len(run)
    # Python makes one of the first: the engine waits for it to count the pages of the index after a commit from outside.
    assert [step.by for step in run[3:]] == ["core"] * 5 + ["dependents"]


def replace(note: object, old: str, new: str) -> dict:
    return {"tool": "edit_note", "arguments": {
        "note": note, "why": "An invented correction.", "unlinked_reason": STANDALONE, "action": "replace_text", "old_text": old, "new_text": new}}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_an_edit_carries_the_names_of_units_and_what_relates_to_them(tmp_path, monkeypatch, layout):
    """A claim that supports a unit of another page would point at a unit that is gone once that unit's words change, and
    a name that a page gave up would still lead to it, so that nobody can give the name to another unit."""
    def note(at: int) -> dict:
        return {"$reply": [at, "path"]}

    run = saved(tmp_path, layout, [
        create("Quiet start", "A board hangs. ^board-1\n\nSee [[Harbor tide log]] and [[Nobody yet]]."),
        create("Zinc quay", "A rope lies here. ^rope-1\n\n- [finding] The quay is old ^zinc-1"),
        observe(note(0), "The board leans on it", links=[{"relation": "supports", "page": "Zinc quay"}]),
        observe(note(0), "The board rests on a unit", links=[{"relation": "supports", "page": "Zinc quay#^zinc-1"}]),
        replace(note(1), "A rope lies here. ^rope-1", "A rope lay here."), replace(note(1), "The quay is old", "The quay was old"),
        replace(note(0), "See [[Harbor tide log]] and [[Nobody yet]].", "See nothing."), observe(note(1), "A second of that name", anchor="rope-1"),
    ], monkeypatch)
    assert [step.different for step in run] == [{}] * len(run)
    assert [step.by for step in run[4:]] == ["core"] * 4


@pytest.fixture(scope="module", params=["root", "nested"])
def after_hard_pages(request, tmp_path_factory) -> list[Saved]:
    """Saves that derive, or make, one page of a hard shape each."""
    if served.BINARY not in os.environ:
        pytest.skip(f"{served.BINARY} names no engine")
    left = {
        "Logs/wide number.md": a_page("Wide number", "See [[Tide board]].", f'wallet: {WIDE}\nstatus: superseded\nsuperseded_by: "[[Tide board]]"\n'),
        "Logs/far letter.md": a_page("Far letter", "See [[Rope locker]] and 🔗harbor.io today."), **a_person("harbor.io"),
        "Logs/blank name.md": a_page("Blank name", "See [[Mooring list]] and [[#^]].\n\n### Risk\n- id: \n\nThe rope frays."),
    }
    with pytest.MonkeyPatch.context() as patch:
        return saved(tmp_path_factory.mktemp("hard"), request.param, [
            create("Quiet start", left=left), create("Quiet end"), create("Tide board"), create("Rope locker"), create("Mooring list"),
            create("Zinc buoy", "This [[Zinc buoy]] rings."),
        ], patch)


def test_a_save_keeps_what_a_page_with_a_wide_number_says_of_itself(after_hard_pages):
    """A page holds a wallet address or a checksum in its header and links to a page that does not exist yet. When somebody
    creates that page, an engine that takes the header for none stores the first page again without its state, its type
    and its identity: a superseded note stands as if it were current, until it is saved again."""
    assert after_hard_pages[2].different == {}
    assert after_hard_pages[2].by != "core", "the engine holds no number of that width"


def test_a_save_keeps_the_names_beside_an_emoji(after_hard_pages):
    """The note would leave the Entity's page with the save of another page."""
    assert after_hard_pages[3] == ("core", {})


def test_a_save_keeps_a_link_to_an_empty_block_name(after_hard_pages):
    """The store would get a review of a lost link that nobody lost."""
    assert after_hard_pages[4] == ("core", {})


def test_a_new_page_that_names_itself_is_pythons(after_hard_pages):
    """Python answers such a page with its own title among the names that no page has, because it looks at the vault before
    the save. The core looks after it, so a caller would get another answer with each writer."""
    assert after_hard_pages[5] == ("name_unresolved", {})


if __name__ == "__main__":
    raise SystemExit(twin(sys.argv[1:]))
