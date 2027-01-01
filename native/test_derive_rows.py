"""Derive a vault's rows with the read engine and with Python, and compare them row by row.

Run it explicitly: ``pytest native/test_derive_rows.py``. It uses the binary that ``EVERMATTER_READ_ENGINE_BINARY``
names, or builds the engine. The oracle is `verify.derive_expected`, the proof that store mode activates on.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from evermatter import media_readings, semantic_units

pytestmark = pytest.mark.timeout(600)

ENGINE = Path(__file__).resolve().parent / "read-engine"
REPOSITORY = ENGINE.parent.parent

#: One frontmatter entry each. A page takes a few, so repeated keys and odd neighbours come up by themselves.
FIELDS = (
    "type: insight", "type: Insight ", "type: dataset", "type: source", "type: entity", "type: 12", "type: [a, b]",
    "type:", "status: active", "status: ' Draft '", "status: superseded", "status: 3", "status: no", "status: ~",
    "tags: [harbor, Tide-Log, 2024, null, ẞtraße]", "tags: harbor", "tags: []", "tags:\n- a\n- [b, c]\n- d: e",
    "speakers: [Ada, 'BO']", "source_type: dataset-export", "source_type: ' web '", "domain: tides",
    "data_file: x.csv", "format: CSV", "format: 5",
    "project: harbor", "projects: [harbor, ' pier ', 7, true, '']", "project: ''", "project:",
    "updated: 2024-02-30", "updated: 2024-02-29", "updated: '2024-3-1'", "updated: 2024-02-29T10:00:00Z",
    "updated: 2024-02-29 10:00:00.250 +02:00", "updated: 2024-02-29 10:00", "updated: soon", "updated: 20240229",
    "updated:", "captured: 2023-12-31", "captured: '2023-12-31T23:59:59+05:30'", "updated: [2024-01-01, 2024-01-02]",
    "title: Harbor notes", "title: '  '", "title: 2024-01-01", "title: 1.50", "title: yes", "title: 'a \\ b'",
    'title: "tab\\tand \\u00e9 \\x41"', "title: >\n  folded\n  title\n\n  end", "title: |-\n  kept\n  lines",
    "title: 'Ｆｕｌｌ\u3000width ﬁ'", "title: İstanbul", "title: '#hash: colon'", "title: [x]",
    "name: harbor-walk\ndescription: Walk the harbor", "name: '  two   words '\ndescription: x",
    "superseded_by: 'pages/new.md'", "superseded_by: [a.md, 4, null]", "supersedes: [old.md]",
    "evidence_file: files/scan.bin", "evidence_file: 9", "parent_media: clips/tide.mp4", "frame_ts: 12.5", "frame_ts: 3",
    "binary_sha256: " + "ab" * 32, "original_sha256: " + "cd" * 32, "url: HTTPS://User@Example.ORG:443/a?b#c",
    "url: http://example.org:8080", "url: example.org/a", "url: 'https://example.org/?'", "episode: e1",
    "governance_companion:\n  artifact_path: files/a.bin\n  artifact_sha256: " + "ef" * 32, "governance_companion: x",
    "exomem_id: {id}", "evermatter_id: {id}", "exomem_id: not-an-id", "evermatter_id: '{{{id}}}'", "exomem_id:",
    "scope: [team]", "scopes: private", "visibility: {a: 1, b: [2, 3.0, 1e3, .inf, -.INF, .nan]}", "sensitivity: 0x1F",
    "registry_scope: a", "entity_type: person", "entity_type: 0o17", "audience: 1_000", "audience: 12:30:45",
    "é: ünï", "'quoted key': \"it's\"", "? complex\n: value", "# comment only", "key: value # trailing", "long: " + "w" * 200,
    "moved_from: [old/a.md, {path: old/b.md}]", "moved_from: old\\c.md", "reclassified_from: old/d.md",
    "sources: ['[[Pier-nine]]']", "sources:\n- '[[Harbor/Tide-chart]]'\n- '[[Log-sheet#North|the log]]'\n- Pier-nine", "sources: Pier-nine",
    "superseded_by: '[[Harbor/Tide-chart]]'", "supersedes: ['[[Log-sheet]]', '[[Nobody-yet]]', '[[]]']",
    "related: ['[[harbor/PIER-NINE]]', '[[Sources/Log-sheet.md]]', '[[Notes/]]', '[[#local]]']",
    "evidence: {first: '[[Caf\u00e9-corner]]', second: ['[[Walk/Caf\u00e9-corner]]', 'see [[Walk/Cafe\u0301-corner]] too']}",
    "transcripts: '[[Pier-nine|the pier]] and [[Walk/Ada Lovelace]]'",
    "sources: ['[[Knowledge Base/Notes/Harbor/Pier-nine]]', '[[Notes/Harbor/Far-shoal.md.md]]', '[[knowledge base/sources/far-shoal.MD#North]]']",
    "sources: ['[[/Harbor/Pier-nine/]]', '[[Knowledge Base/]]', '[[Knowledge Base/.md]]', '[[Harbor / Tide-chart.md]]', Knowledge Base/Notes/Walk/Cafe\u0301-corner]",
    "sources: ['[[Knowledge Base.old/Notes/Harbor/Pier-nine]]', '[[Knowledge Base]]', '[[Quay.md/Mooring-list.MD|moorings]]', ' Quay/Mooring-list', exomem://memory/{id}#north]",
    # A label that ends with a bar, a link to nothing, and one page named twice.
    "sources: ['[[Pier-nine|nine|]]', '[[Tide-chart||]]', '[[Log-sheet|]]']", "related: '[[Harbor/Tide-chart|a|b|]] and [[ ]]'",
    "supersedes: ['[[ ]]', '[[ |x]]', '[[Pier-nine]] [[ ]]', '[[\u3000|]]']", "related: ['[[Pier-nine]]', Knowledge Base/Notes/Harbor/Pier-nine]",
    "transcripts: ['[[Tide-chart]]', Notes/Harbor/Tide-chart, '[[Tide-chart|again]]']",
    "title: Harbor/Pier-nine", "sensitivity: [health]", "sensitivity:\n  2026-03-01: health",
    "emoji: 🌊 tide", "nested: {a: {b: {c: [1, {d: e}]}}}", "text: 'multi\n\n  line'", "text: \"a\\\n  b\"",
)

#: One body block each.
BLOCKS = (
    "# Harbor tides", "# Harbor *tides* and `code` #", "#No space", "Harbor tides\n===", "Second\n---", "## Finding\nThe tide turns.",
    "## Finding: early tide\nThe tide turns.\n\n- verdict: confirmed\n- check_by: 2025-01-02\n- tags: #a, b",
    "## Claim\n\n- id: tide-1\n- category: Finding, Risk\n- as_of: 2024-01-01\n- until: 2023-01-01\n\nWater rises.",
    "## Decision ##\n- credence: 0.8\n- asserted_by: [[Ada of the pier]]\n\nMove the pier.\n\n### Question\nWhen?\n\n## Relations\n- supports [[Tide-chart]]",
    "### Risk\n\n| a | b |\n|---|---|\n| [[x\\|y]] | ==z== |", "##   \n\nEmpty title", "####### Seven",
    "- [finding] The tide turns early #tide #log (from the log) ^tide-a", "- [finding] The tide turns early #tide #log (from the log) ^tide-a",
    "- [finding] same words", "- [finding] same words", "* [Risk, Open question] two kinds #x", "+ [ ] a task", "- [x] done",
    "- [Risk, One, Two, Three, Four, Five, Six, Seven] eight kinds", "- [Risk, One, Two, Three, Four, Five, Six, Seven, Eight] nine kinds",
    "## Finding\n- category: One, Two, Three, Four, Five, Six, Seven, Eight, Nine\n\nNine kinds.",
    "- [idea]", "- [idea]no space", "  - [méthode] nested one (a (b) c)", "    - [finding] four spaces", "- [12] digit first",
    "- [finding] ends (with) (two) #a#b ^x ^y", "- [finding] [[Pier-nine|the pier]] and [text](Tide-chart.md) `code`",
    "- supports: [[Knowledge Base/Notes/Harbor/Tide-chart.md]]", "- supports: [[Harbor/PIER-NINE#North pier|north]]",
    "- supports: [[Tide-chart]]", "- part_of [[Harbor log#North pier|north]]", "- Supersedes: [[Old log]] later",
    "## Relations\n\n- supports [[A]]\n- refutes: [[B]]\n- see [[C]] now\n- plain bullet\n\n## After",
    "See [[Tide-chart]], [[ Tide-chart ]], [[tide-chart.md]], [[pages/Tide-chart#^tide-a]], [[#local]], [[]], [[a\nb]], [[a]b]], [[[c]]], ![[d.png]].",
    "[[Unclosed and [[Nested page]] link", "\\[[Escaped once]] and \\\\[[Escaped twice]]", "[[Ünïcode Straße|x]] [[ﬁsh]] [[İ]]", "[[a|b|c]] [[|x]]",
    "[[Tide log|the `tide` log]] and [[Tide `log`]]", "- supports [[Pier-nine `two`|pier `2`]]",
    "[a](b.md) [a][ref] <https://example.org/a_b> https://example.org/(a) www.example.org a@example.org",
    "[ref]: https://example.org 'title'\n\n[ref]", "``` python\n# not a heading\n- [finding] in code [[NotLink]]\n```", "~~~\nopen fence [[x]]",
    "```\nshort\n``\n[[still code]]\n````", "`code [[a]]` and ``b ` [[c]]``", "`open [[a]]", "    indented [[code words]]\n\ntext", "\tTab [[code words]]",
    "> quote\n> - [finding] quoted\n> > deeper [[q]]", "1. one\n2. two\n   - [finding] inside list\n\n   para\n10) ten",
    "<div>\n[[in html]]\n</div>", "<!-- plain comment [[hidden words]] -->", "<!-- open comment\n[[hidden words]]", "<b>bold [[x]]</b> &amp; &copy; &#x41; &bogus;",
    "<!-- exomem-origin:v1 {\"a\": 1} -->", "words <!-- exomem-origin:v1 x --> after", "<!--exomem-origin", "`<!-- exomem-origin:v1 -->` text",
    "- item\n  <!-- exomem-origin:v1 {} -->\n- next", "<!-- EXOMEM-ORIGIN:v1 broken\n\nnext paragraph",
    "A paragraph with a name ^block-one", "- item ^block-two", "^alone", "text\n^under", "| t |\n|---|\n| r |\n\n^table",
    "**bold** _em_ ~~gone~~ ==mark== $x^2$ $$y$$ [^1]\n\n[^1]: note [[Foot of the page]]", "* * *", "---", "***bold*** __x__ a_b_c 2*3*4",
    "The Harbor Master met Ada Lovelace at North Pier. ADA LOVELACE agreed.", "Running runners ran; organizations' boats'll sail.",
    "Лодки плывут к причалу в гавани", "Τα πλοία φεύγουν από το λιμάνι", "港の潮 汐 港湾日誌", "المد والجزر في الميناء", "नाव बंदरगाह", "조수가 바뀐다",
    "Cafe\u0301 café ﬁn ２０２４ ｶﾀｶﾅ ½ x² ẞ ß ŉ ǆ", "zero\u200bwidth \ufeffmark \u00adsoft\u00a0nbsp\u3000wide", "a\u2028b\u2029c\x85d\x0be\x0cf\x1cg",
    "🌊🏴‍☠️👩🏽‍🚀 flags 🇪🇪", "nul-free\ttabs\t\tand   spaces   ", "word " * 60, "x" * 5000, "[[" * 40, "`" * 50 + "a", "*" * 60, "> " * 30 + "deep",
    "- " * 20 + "deep", "\\", "&", "[", "![](", "line with two spaces  \nand break\\\nend", "Setext *a*\nmore\n---\nafter",
    "2024-05-06 at 10:30, 3.14 and 1,000 or v1.2.3 C++ c# e-mail don't can’t", "HTTP://Example.Org/PATH?q=[[x]]", "## Capture\n\nkept words",
)

#: The pages that short links name, some of them by a page of the same name too, and some later or no longer.
ADA = "---\ntype: entity\nentity_type: person\n---\n# Ada Lovelace\n"
#: An Entity whose name the prose of other pages holds: it stands in the folder of its type, and is active.
MASTER = "---\ntype: entity\nentity_type: person\nstatus: active\naliases: [Berth Keeper]\n---\n# Harbor Master\n"
MET = "# Quay meeting\n\nAda Lovelace met the Harbor Master.\n\n- [finding] The quay stays open\n"
NAMED = {
    "Notes/Harbor/Pier-nine.md": None, "Notes/Harbor/Tide-chart.md": None, "Sources/Log-sheet.md": None, "Entities/Log-sheet.md": None,
    "Notes/ Quay/Mooring-list.md": None, "Notes/Quay.md/Mooring-list.md.md": None, "Notes/Quay/Deep/\u1e9eTRA\u1e9eE \u0130.MD": None,
    "Notes/Walk/Cafe\u0301-corner.md": None, "Entities/Walk/Ada Lovelace.md": ADA,
    "Entities/People/Harbor Master.md": MASTER,
    "Notes/quay-meeting.md": MET, "Notes/quay-meeting-linked.md": f"---\nrelated: '[[Walk/Ada Lovelace]]'\n---\n{MET}",
    "Notes/quay-meeting-named.md": f"---\nrelated: '[[People/Harbor Master]]'\n---\n{MET}",
    "Notes/quay-meeting-twice.md": f"---\nrelated: ['[[quay-meeting]]', Knowledge Base/Notes/quay-meeting]\n---\n{MET}",
}
MOVED = {
    **{path: text for path, text in NAMED.items() if path not in {"Notes/Harbor/Pier-nine.md", "Entities/Log-sheet.md"}},
    "Sources/Harbor/Tide-chart.md": None, "Sources/Pier-nine.md": None, "Notes/Nobody-yet.md": None,
}

FOLDERS = ("Notes", "Sources", "Evidence", "Entities", "Sources/Web", "Skills/walk", "_Schema", "Ünï code", "notes.d")


def a_page(chance: random.Random) -> bytes:
    """One page: a few fields, a few blocks, and now and then a broken fence, a mixed line end or no text at all."""
    identity = str(uuid.UUID(int=chance.getrandbits(128), version=4))
    fields = [field.format(id=identity) if "{id}" in field else field
              for field in chance.sample(FIELDS, chance.choice((0, 1, 3, 5, 8)))]
    unique = {field.split(":")[0]: field for field in fields}
    if chance.random() < 0.9:
        fields = list(unique.values())
    opening, closing_fence = chance.choice((("---\n", "\n---\n"),) * 12 + (
        ("---\n", "\n--- \n"), ("---\n", "\n..."), ("--- \n", "\n---"), ("\ufeff---\n", "\n---\n"), ("----\n", "\n---\n"),
        ("\n---\n", "\n---\n"), ("---\n", ""), ("---\n\n", "\n\n---\n\n"),
    ))
    header = f"{opening}{chr(10).join(fields)}{closing_fence}" if fields or chance.random() < 0.3 else ""
    gap = chance.choice(("\n\n", "\n\n", "\n\n", "\n", "\n\n\n", " \n \n"))
    body = gap.join(chance.sample(BLOCKS, chance.choice((0, 1, 2, 4, 7, 12)))) + chance.choice(("\n", "", "\n\n", " "))
    text = header + body
    ending = chance.random()
    if ending < 0.12:
        text = text.replace("\n", "\r\n")
    elif ending < 0.15:
        text = text.replace("\n", "\r")
    elif ending < 0.18:
        text = "".join(chance.choice(("\n", "\r\n", "\r")) if c == "\n" else c for c in text)
    raw = text.encode()
    return raw[:-1] + b"\xff" if raw and chance.random() < 0.01 else raw


def a_picture(chance: random.Random) -> bytes:
    """A picture's page with readings of its words, which correct, revise or retract each other. A hand edit breaks some."""
    digest, other = "ab" * 32, "cd" * 32
    line = [chance.choice(("tide", "Hafen", "Straße", "港", "🌊", "e\u0301bb", "low-water", "[[Pier-nine]]", "7:45"))
            for _ in range(chance.randrange(1, 14))]
    text = chance.choice((" ", "\n", "  ")).join(line)
    width, height = chance.choice(((64, 64), (640, 480), (1000, 333), (7, 3)))

    def a_box() -> tuple[int, int, int, int]:
        left, top = chance.randrange(width), chance.randrange(height)
        return left, top, chance.randrange(width - left + 1), chance.randrange(height - top + 1)

    rows, end = [], 0
    for word in line:
        start = text.index(word, end)
        end = start + len(word)
        rows.append((chance.randrange(101), *a_box(), start, end))
    batches = [media_readings.Batch(
        chance.choice((digest, digest, digest, other)), 12, "reader", media_readings.SERVER, "1", pixels=(width, height),
        words=tuple(rows), text_sha256=hashlib.sha256(text.encode()).hexdigest(),
    )] if chance.random() < 0.8 else []
    heads: list[str] = []
    for number in range(1, chance.randrange(1, 7)):
        revised = heads.pop(chance.randrange(len(heads))) if heads and chance.random() < 0.4 else None
        is_retracted = revised is not None and chance.random() < 0.3
        left, top, across, down = a_box()
        unit = media_readings.Unit(
            f"c{number}", (round(left / width, 5), round(top / height, 5), round(across / width, 5), round(down / height, 5)),
            chance.choice(("high tide", "# Not a title", "```\n[[Pier-nine]] <b> `x`", "Größe 港\r\n#tag", " ")),
            chance.choice((None, 0.25, 1.0)), chance.choice(((), ("low tide",))), revised, is_retracted,
        )
        heads += [] if is_retracted else [unit.id]
        batches.append(media_readings.Batch(
            chance.choice((digest, digest, digest, other)), 12, "reader", chance.choice(media_readings.ATTACHED_KINDS), None, (unit,),
        ))
    page = (f"---\ntype: source\nmedia_type: image\nbinary_sha256: {digest}\n---\n# Picture of a pier\n\nA caption by Ada.\n\n"
            f"## Extracted text\n\n{text}\n\n<!-- exomem:sidecar-preserved-notes -->\n## Preserved notes\n\nMine [[Pier-nine]].\n")
    page = media_readings.with_block(page, batches)
    edit = chance.random()
    if edit < 0.1:
        page = page.replace("## Extracted text\n\n", "## Extracted text\n\nadded ")
    elif edit < 0.15:
        page = page.replace("reading_units: ", "reading_units: 1")
    elif edit < 0.2:
        page = page.replace('"kind":"', '"kind":"un')
    elif edit < 0.3:
        page = page.replace("\n", "\r\n")
    return page.encode()


#: Characters of two, three and four bytes, one that joins the character before it, a digit and a minus sign outside ASCII, and
#: spaces and ends of lines that only some readers count.
LETTERS = ("é", "–", "🛶", "\u0301", "\uff12", "\u2212", "\u00a0", "\u2028", "\r")
TIMES = ("updated: 2026-10-24 09:30:05, approx - later", "updated: '2026-10-24T09:30:05,1234567-02:00'", "captured: 2026-W43-6",
         "updated: 2026-10-24 09:30:05.1234567+02:00", "captured: '20261024T093005Z'")


def lettered(text: str, chance: random.Random) -> str:
    """The text with one of `LETTERS` before, behind or in place of one of its marks."""
    mark = chance.choice([at for at, letter in enumerate(text) if not letter.isalnum()] or [len(text)])
    before, after = chance.choice(((mark, mark), (mark + 1, mark + 1), (mark, mark + 1)))
    return text[:before] + chance.choice(LETTERS) + text[after:]


def a_lettered_page(chance: random.Random) -> str:
    fields = [chance.choice(TIMES), chance.choice([field for field in FIELDS if "{id}" not in field])]
    header, body = (sep.join(lettered(part, chance) for part in parts)
                    for sep, parts in (("\n", fields), ("\n\n", chance.sample(BLOCKS, 4))))
    return f"---\n{header}\n---\n\n{body}\n"


def a_vault(root: Path, pages: int, seed: int, named: dict[str, str | None] = NAMED, managed: str = "Knowledge Base") -> None:
    """`managed` is the folder that holds the pages; without one the vault's root holds them."""
    chance, base = random.Random(seed), root / managed
    if not managed:
        (root / "_Schema").mkdir(parents=True)
        (root / "_Schema/vault-layout.yaml").write_text("layout: root\n", encoding="utf-8")
    for number in range(pages):
        folder = base / chance.choice(FOLDERS)
        folder.mkdir(parents=True, exist_ok=True)
        name = chance.choice(("page {}.md", "tide-log_{}.md", "Page.v{}.md", "ÜNÏ {}.md", "e\u0301 {}.md", "{}.MD", "index {}.md"))
        (folder / name.format(number)).write_bytes(a_page(chance))
    for special in ("Skills/walk/SKILL.md", "Notes/index.md", "Notes/log.md", "Notes/empty-page.md", "Notes/-_.md", "Sources/web-clip.md"):
        path = base / special
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"" if "empty" in special else a_page(chance))
    for name, text in named.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(a_page(chance) if text is None else text.encode())
    for number in range(pages // 8):
        (base / "Sources" / f"picture-{number}.png.md").write_bytes(a_picture(chance))


@pytest.fixture(scope="session")
def engine(tmp_path_factory) -> Path:
    if named := os.environ.get("EVERMATTER_READ_ENGINE_BINARY"):
        return Path(named)
    target = Path(os.environ.get("CARGO_TARGET_DIR") or tmp_path_factory.mktemp("cargo-target"))
    subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(ENGINE / "Cargo.toml")],
                   check=True, env={**os.environ, "CARGO_TARGET_DIR": str(target)})
    return target / "debug" / "evermatter-read"


#: How many pages the engine may leave to Python, in the large generated vault and in the smaller ones.
REFUSED, REFUSED_OF_FEW, REFUSED_OF_LETTERED = 75, 25, 100


@pytest.fixture(scope="module")
def derived(tmp_path_factory) -> tuple[Path, Path]:
    """A generated vault's rows as Python derives them, and the inputs that the engine takes."""
    return pythons_rows(tmp_path_factory.mktemp("derive"), 400, seed=1)


def pythons_rows(work: Path, pages: int, seed: int, named: dict[str, str | None] = NAMED, managed: str = "Knowledge Base") -> tuple[Path, Path]:
    a_vault(work / "vault", pages, seed, named, managed)
    store, inputs = work / "store.sqlite", work / "inputs.json"
    subprocess.run(
        [sys.executable, ENGINE / "tools" / "derive_inputs.py", "--from-files", "--vault", work / "vault",
         "--store", store, "--out", inputs],
        check=True, env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src"), "EVERMATTER_STATE_ROOT": str(work / "state")},
    )
    return store, inputs


def compared(engine: Path, store: Path, inputs: Path, refused: int = 0) -> subprocess.CompletedProcess[str]:
    asked = [engine, "derive", "--store", store, "--inputs", inputs, "--refused-at-most", str(refused)]
    return subprocess.run(asked, capture_output=True, text=True)


def test_every_row_equals_pythons(engine, derived):
    """A page that Rust reads differently would change search, units and links once Rust writes them."""
    result = compared(engine, *derived, REFUSED)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "\npage rows with another time than the stored page 0\n" in result.stdout


def test_every_row_equals_pythons_where_a_letter_of_several_bytes_stands_at_a_mark(engine, tmp_path):
    """A reader that cuts a text by a number of bytes ends the engine there, and with it each save and read that it holds."""
    chance = random.Random(4)
    pages = {f"Notes/Lettered {number}.md": a_lettered_page(chance) for number in range(300)}
    result = compared(engine, *pythons_rows(tmp_path, 0, 1, {**NAMED, **pages}), REFUSED_OF_LETTERED)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_run_that_leaves_more_pages_out_than_stated_is_no_proof(engine, tmp_path):
    """Catches a comparison that ends well because the engine refused the pages, and so compared nothing."""
    named = {f"_trash/2026/Left note {number}.md": "# Left note\n\nSee [[Pier-nine]].\n" for number in range(3)}
    made = pythons_rows(tmp_path, 0, 1, named)
    said = {allowed: compared(engine, *made, allowed) for allowed in (3, 2, 0)}
    assert {allowed: result.returncode for allowed, result in said.items()} == {3: 0, 2: 1, 0: 1}, said[3].stdout + said[3].stderr
    assert "\nrefused 3, and at most 2 may be\n" in said[2].stdout


def test_every_row_equals_pythons_after_the_linked_pages_moved(engine, tmp_path):
    """An edge that keeps the page a short link named before would show a note under a page that is gone, or not at all
    under the one that came. The engine also says whether the keys of a moved page find every link to it."""
    result = compared(engine, *pythons_rows(tmp_path, 120, 1, MOVED), REFUSED_OF_FEW)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_row_equals_pythons_where_the_vaults_root_holds_the_pages(engine, tmp_path):
    """No text shows there that a path is a full one, so a claim that Rust cuts to the full path would leave a page open
    that cites a private one."""
    result = compared(engine, *pythons_rows(tmp_path, 120, 1, managed=""), REFUSED_OF_FEW)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("page", "managed"), [
    ("---\nrelated: '[[Tide chart|the chart|]]'\n---\n# Long walk\n", "Knowledge Base"),
    ("---\ntype: source\nsources: ['[[Tide chart||]]', '[[Tide chart|]]']\n---\n# Long walk\n", "Knowledge Base"),
    ("---\nrelated: '[[ ]]'\nsources: '[[ |x]]'\nsupersedes: '[[Tide chart]] [[ ]]'\ntranscripts: ['[[ ]]', '[[Tide chart]]']\n---\n# Long walk\n",
     "Knowledge Base"),
    ("---\nrelated: ['[[Tide chart]]', Knowledge Base/Notes/Tide chart]\n---\n# Long walk\n\nThe Harbor Master went along.\n", "Knowledge Base"),
    ("---\nrelated: ['[[#Evening]]', '[[Tide chart]]']\nsupersedes: '[[#^one]] and [[ # ]]'\n---\n# Long walk\n\n"
     "The Harbor Master went along.\n", "Knowledge Base"),
    ("# Long walk\n\nSee [[Low water#^low]].\n", ""),
], ids=["a label that ends with a bar", "two bars", "links to nothing", "one page twice", "links to its own lines",
        "a folder named as a key"])
def test_the_links_of_a_page_are_pythons(engine, tmp_path, page, managed):
    """A header link that Rust misreads leaves the page that it names without a way back, and a wrong count lets a save
    compute rows anew or keep old ones."""
    named = {"Notes/Long walk.md": page, "Notes/Tide chart.md": "# Tide chart\n", "Entities/People/Harbor Master.md": MASTER}
    if not managed:
        named["file:walk/Low water.md"] = "# Low water\n\n- [finding] The water is low ^low\n"
    result = compared(engine, *pythons_rows(tmp_path, 0, 1, named, managed))
    assert result.returncode == 0, result.stdout + result.stderr


def an_id(kind: str, number: int) -> str:
    return f"01ARZ3NDEKTSV4RRFFQ69G5{kind}{number:02d}"


def access_rules(*scopes: dict[str, object]) -> dict[str, str]:
    """A policy that shows an outside reader nothing of these scopes, and every other page."""
    files = {}
    for number, selectors in enumerate((*scopes, {"residual": True})):
        own = an_id("S", number)
        rule = {"governance_version": 1, "id": an_id("R", number), "scope_ids": [own], "audience": "external",
                "ceiling": 6 if "residual" in selectors else 0}
        scope = {"governance_version": 1, "id": own, "name": f"scope {number}", **selectors}
        files[f"_Governance/scopes/scope-{number}.yaml"] = json.dumps(scope)
        files[f"_Governance/rules/scope-{number}.yaml"] = json.dumps(rule)
    return files


def stored_scopes(store: Path, *paths: str) -> dict[str, object]:
    """Each page's scopes by the number that `access_rules` gave them, or the state of a row without a set."""
    with closing(sqlite3.connect(store)) as conn:
        rows = conn.execute("SELECT path, state, scope_ids FROM page_scope_set LEFT JOIN scope_set USING (scope_set_id)")
        held = {path: (state, ids) for path, state, ids in rows if path in paths}
    return {path: state if ids is None else [int(one[-2:]) for one in json.loads(ids)]
            for path in paths for state, ids in (held.get(path, (None, None)),)}


#: The record of a move out of the managed folder.
RELAYOUT = {"_Schema/relayout-record.yaml": "schema_version: 1\nrelayouts:\n  a-move:\n    reverted: false\n    rows: []\n"}
HARBOUR = access_rules({"paths": ["Notes/Harbour/**"]})
LATE = ("Knowledge Base/Notes/Harbour/Late.md", "Knowledge Base/Notes/Harbour/Deep/Late.md", "KNOWLEDGE base/Notes/Harbour/Late.md")
#: A frame stands in the folder of its video, so the two come back together.
VIDEO, FRAME = "Knowledge Base/Evidence/Video/ebb.mp4.md", "Knowledge Base/Evidence/Video/ebb.mp4.frames/one.jpg.md"
FRAMES = {VIDEO: "# Ebb\n", FRAME: "---\nparent_media: Knowledge Base/Evidence/Video/ebb.mp4\n---\n# Scene\n"}


@pytest.mark.parametrize(("rules", "record", "late", "harbour", "rest"), [
    (HARBOUR, RELAYOUT, "unresolved", [0], [1]),
    ({}, RELAYOUT, "unresolved", [], []),
    (HARBOUR, {}, [1], [0], [1]),
], ids=["with access rules", "without access rules", "a vault that never moved"])
def test_a_page_that_comes_back_to_the_folder_a_vault_was_moved_out_of_has_the_row_of_python(
        engine, tmp_path, rules, record, late, harbour, rest):
    """A device that was offline brings a restricted page back to its old path, which no rule names any longer. A row that
    says it has its scopes would show it to an outside reader."""
    placed = {"Notes/Harbour/Moved.md": harbour, "Notes/Open.md": rest, "Knowledge Base 2/Notes/Harbour/Open.md": rest}
    pages = {path: f"# {path}\n" for path in (*LATE, *placed)}
    store, inputs = pythons_rows(tmp_path, 0, 1, {**pages, **record, **rules}, managed="")
    assert stored_scopes(store, *LATE, *placed) == {**dict.fromkeys(LATE, late), **placed}
    result = compared(engine, store, inputs)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_frame_in_the_folder_a_vault_was_moved_out_of_has_the_row_of_python(engine, tmp_path):
    """A frame shows a moment of its video, so an open row of it shows a restricted video that came back late."""
    store, inputs = pythons_rows(tmp_path, 0, 1, {**FRAMES, **RELAYOUT, **HARBOUR}, managed="")
    assert stored_scopes(store, VIDEO, FRAME) == dict.fromkeys((VIDEO, FRAME), "unresolved")
    result = compared(engine, store, inputs)
    assert result.returncode == 0, result.stdout + result.stderr


def test_inputs_that_do_not_name_the_former_folder_give_no_row(engine, tmp_path):
    """Catches a core that takes the silence of an older program for a vault that never moved."""
    store, inputs = pythons_rows(tmp_path, 0, 1, {LATE[0]: "# Late\n", **RELAYOUT, **HARBOUR}, managed="")
    stated = json.loads(inputs.read_text(encoding="utf-8"))
    assert stated["policy"].pop("former_folder") == "knowledge base"
    inputs.write_text(json.dumps(stated), encoding="utf-8")
    result = compared(engine, store, inputs)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "former_folder" in result.stderr


#: The pages of an area, and the rule that names the area below `Notes/`. The last rule serves a read view.
AREAS = access_rules(
    {"paths": ["Notes/Harbour/**"]},
    {"refs": ["Notes/Quay/Berth.md"]},
    {"paths": ["Notes/Pier/**"], "exclude": {"paths": ["Notes/Pier/open/**"], "tags": ["open"]}},
    {"paths": ["Notes/Mole/**"], "serves_view": "owner_memory"},
)
A_HOME = {"_Schema/homes.yaml": "schema_version: 1\nentries:\n  harbour:\n    label: Harbour\n"
                                "    attributes: {folder: Notes/Harbour, topics: [ships]}\n"}


@pytest.mark.parametrize(("homes", "placed"), [({}, [[0], [0, 4]]), (A_HOME, [[0, 4], [0]])], ids=["no home", "a home"])
def test_a_page_at_the_other_place_of_a_rule_has_the_row_of_python(engine, tmp_path, homes, placed):
    """A rule for `Notes/Harbour` holds in `Harbour/` as well, whichever of the two a registry names now. A core that knows
    one place alone stores a restricted page as open when a registry gives the folder another home."""
    scopes = {
        **dict(zip(("Notes/Harbour/Tide.md", "Harbour/Tide.md"), placed, strict=True)),
        "Notes/Quay/Berth.md": [1], "Quay/Berth.md": [1, 4], "Quay/Crane.md": [4],
        "Pier/Kept.md": [2, 4], "Pier/open/Board.md": [4], "Pier/Tagged.md": [4],
        "Notes/Mole/Light.md": [3], "Mole/Light.md": [4],
    }
    pages = {path: f"# {path}\n" for path in scopes}
    pages["Pier/Tagged.md"] = "---\ntags: [open]\n---\n# Tagged\n"
    store, inputs = pythons_rows(tmp_path, 0, 1, {**pages, **homes, **AREAS}, managed="")
    assert stored_scopes(store, *scopes) == scopes
    result = compared(engine, store, inputs)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_vault_that_uses_the_name_of_its_former_folder_gives_no_policy(tmp_path, capfd):
    """A page there has a place now, and its old path adds scopes that the core does not know."""
    home = A_HOME["_Schema/homes.yaml"].replace("Notes/Harbour", "Notes/Knowledge Base")
    with pytest.raises(subprocess.CalledProcessError):
        pythons_rows(tmp_path, 0, 1, {LATE[0]: "# Late\n", **RELAYOUT, **HARBOUR, "_Schema/homes.yaml": home}, managed="")
    assert "Unstated: the vault uses the name of the folder that it was moved out of" in capfd.readouterr().err


def test_a_page_whose_header_names_its_tags_twice_has_the_row_of_python(engine, tmp_path):
    """Python takes the later tags. A core that takes the earlier ones hides a page that is open, or opens one. The test of
    a rule for a class is in `test_save_commit`, since Python takes such a rule only for a vault in a store."""
    pages = {"Notes/Secret first.md": "---\ntags: [secret]\ntags: [pier]\n---\n# Twice\n",
             "Notes/Secret last.md": "---\ntags: [pier]\ntags: [secret]\n---\n# Twice\n"}
    store, inputs = pythons_rows(tmp_path, 0, 1, {**pages, **access_rules({"tags": ["secret"]})})
    first, last = (f"Knowledge Base/{path}" for path in pages)
    assert stored_scopes(store, first, last) == {first: [1], last: [0]}
    result = compared(engine, store, inputs)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_name_in_prose_has_its_row(derived):
    """Without an active Entity in the folder of its type no name is looked for, and the comparisons say nothing of it."""
    with closing(sqlite3.connect(derived[0])) as conn:
        found = {path for (path,) in conn.execute("SELECT source_path FROM graph_edges WHERE origin = 'name_mention'")}
    pages = {f"Knowledge Base/Notes/quay-meeting{end}.md" for end in ("", "-linked", "-twice", "-named")}
    assert found & pages == pages - {"Knowledge Base/Notes/quay-meeting-named.md"}


#: A page that the graph does not hold, with a relation of a unit, one of the page, a link and a title with two names.
KEPT_RULES = """# Kept rules

See [[Pier-nine]], [[Pier-nine#^low|the low one]] and [[#Kept rules]].

## Decision: Tie the boat

Twice.

relations:
- derived_from: [[Tide chart]]

- [finding] The water is low ^low

## Relations

- summarizes [[Notes/Plain page]]
- links_to: [[Notes/]]
"""


def test_a_page_whose_names_python_reads_by_another_rule_is_refused_by_name(engine, tmp_path):
    """A copy of a record page holds more than its text says, and a page in the trash answers to the path that it left.
    Rows that Rust gave such a page would open it, or a page that cites it. A page without graph rows names others by its
    text alone, and its rows equal Python's."""
    stamp = "00000000-0000-4000-8000-0000000000a1"
    named = {
        "_trash/2026/Left note.md": ("# Left note\n\nSee [[Pier-nine]].\n", "a page in the trash"),
        "_archive/Row copy.md": (f"# Row copy\n\nHeron\n\n<!-- exomem-record-id: {stamp} -->\n", "the text of a record"),
        "_Schema/Kept rules.md": (KEPT_RULES, None),
        "Notes/Row copy.md": (f"# Row copy\n\nHeron\n\n<!-- exomem-record-id: {stamp} -->\n", "the text of a record"),
        "Notes/View copy.md": ("---\nexomem_view: rows\n---\n# View copy\n", "the text of a record"),
        "Notes/Kept rows.md": (f"---\ncollection_id: {stamp}\n---\n# Kept rows\n", "the text of a record"),
        "Notes/Plain page.md": ("---\ntype: insight\n---\n# Plain page\n\nIt has a collection_id and an exomem_view.\n", None),
    }
    refuses_by_name(engine, tmp_path, named)


def test_a_page_that_the_graph_does_not_hold_names_others_by_its_text(engine, tmp_path):
    """The graph passes over a folder of old pages, but a class that such a page cites has to reach it all the same, and
    a file that it shows has to take its classes."""
    line = f"evermatter://memory/{'a' * 8}-0000-4000-8000-000000000001"
    pages = {
        "_archive/logs/Older entries.md": "# Older entries\n\n---\n\n## [2026-05-01] note | Pier\n\nSee [[Notes/Pier-nine]], "
                                          "[[Pier-nine|the pier]], [[#Below]], [[Notes/]] and ![[quay.png]].\n",
        "_archive/Relates.md": "---\ntype: insight\nsensitivity: [no-such-class]\nsources: ['[[Pier-nine]]']\n---\n# Relates\n\n"
                               "## Finding: Low water\n\nIt falls early.\n\n- derived_from: [[Tide-table]]\n- supports [[Pier-nine]]\n\n"
                               "- [fact] The pier stands. derived_from: [[Harbour-log]] ^stands\n\n"
                               f"## Relations\n\n- derived_from [[Tide-table#Low]]\n- contradicts: [[{line}]]\n- names nothing\n",
        "_archive/In code.md": "# In code\n\n```\n[[Tide-table]]\n```\n\n`[[Pier-nine]]` <!-- [[Harbour-log]] -->\n",
        "_archive/No header.md": "---\ntitle: [open\n---\nSee [[Pier-nine]].\n",
        "_archive/Empty.md": "",
        "_Schema/Kept rules.md": "# Kept rules\n\nSee [[Pier-nine]].\n",
        "Notes/Pier-nine.md": "---\ntype: insight\n---\n# Pier nine\n",
    }
    store, _ = found = pythons_rows(tmp_path, 0, 1, pages)
    with closing(sqlite3.connect(store)) as conn:
        text = {path for (path,) in conn.execute("SELECT i.key FROM sensitivity_claims c JOIN sensitivity_items i "
                                                 "ON i.item_id = c.stater WHERE c.lookup_key = char(0) || 'text:'")}
        related = {key for (key,) in conn.execute("SELECT c.lookup_key FROM sensitivity_claims c JOIN sensitivity_items i ON "
                                                  "i.item_id = c.stater WHERE i.key LIKE '%/Relates.md' AND c.target <> ''")}
    assert {path.removeprefix("Knowledge Base/") for path in text} == {path for path in pages if path.startswith("_")}
    assert related, "a relation in such a page makes a claim"
    result = compared(engine, *found)
    assert result.returncode == 0, result.stdout + result.stderr


def refuses_by_name(engine: Path, work: Path, named: dict[str, tuple[str, str | None]]) -> None:
    """The engine refuses each page that has a reason, by that reason, and gives each other one the rows of Python."""
    store, inputs = pythons_rows(work, 0, 1, {path: text for path, (text, _) in named.items()})
    refused = sum(reason is not None for _, reason in named.values())
    asked = [engine, "derive", "--store", store, "--inputs", inputs, "--refused-at-most", str(refused), "--show"]
    result = subprocess.run(asked, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    said = dict(re.findall(r"^refused .*?((?:_\w+|Notes)/.+?\.md): (.+)$", result.stdout, re.MULTILINE))
    assert {path: said.get(path) for path in named} == {path: reason for path, (_, reason) in named.items()}


def test_a_page_whose_header_link_has_an_escape_is_refused_by_name(engine, tmp_path):
    """Python keeps the name that such a value reads as. A row with the bytes of the header names a page that nobody has,
    so a move of the real one leaves the link behind. In the body a link is what stands there."""
    escape = "a link in the header with an escape"
    named = {
        "Notes/Keeper's log.md": ("# Keeper's log\n", None),
        "Notes/Single quotes.md": ("---\nsources: ['[[Keeper''s log]]']\n---\n# Single quotes\n", escape),
        "Notes/Double quotes.md": ('---\nsources:\n  - "[[Keeper\\x27s log]]"\n---\n# Double quotes\n', escape),
        "Notes/No escape.md": ("---\nsources: [\"[[Keeper's log]]\"]\n---\n# No escape\n", None),
        "Notes/In the body.md": ("---\ntags: []\n---\n# In the body\n\nSee '[[Keeper''s log]]' and [[Keeper\\x27s log]].\n", None),
    }
    refuses_by_name(engine, tmp_path, named)


@pytest.mark.parametrize(("marks", "is_derived"), [
    ({}, False),
    ({"vault_store_category_limit": str(semantic_units.MAX_CATEGORIES)}, True),
    ({"vault_store_category_limit": str(semantic_units.EARLIER_MAX_CATEGORIES)}, False),
    ({"vault_store_category_limit": str(semantic_units.MAX_CATEGORIES), "vault_store_category_limit_pass": "Notes/a.md"}, False),
], ids=["no limit recorded", "the same limit", "another limit", "an open pass"])
def test_a_store_whose_rows_follow_another_category_limit_is_pythons(engine, tmp_path, marks, is_derived):
    """A save by Rust would leave a line that is a unit by today's limit without its row, or give it one too early. A store
    that records no limit is one of the releases before the limit rose."""
    store, inputs = pythons_rows(tmp_path, 1, seed=1)
    with closing(sqlite3.connect(store)) as conn, conn:
        assert conn.execute("DELETE FROM store_meta WHERE key LIKE 'vault_store_category_limit%'").rowcount == 1
        conn.executemany("INSERT INTO store_meta(key, value) VALUES (?, ?)", marks.items())
    result = compared(engine, store, inputs, REFUSED_OF_FEW)
    assert result.returncode == (0 if is_derived else 2), result.stdout + result.stderr
    assert is_derived or "another limit on the categories" in result.stderr


def test_a_raised_limit_asks_for_the_mark_and_then_takes_the_longer_list(engine, tmp_path):
    """The limit is Python's constant. A second copy of it in Rust would drop the longer lists after Python raises it."""
    today = semantic_units.MAX_CATEGORIES
    longer = f"- [{', '.join(['Risk', *(f'Kind {number}' for number in range(today))])}] one kind too many\n"
    store, inputs = pythons_rows(tmp_path, 0, 1, {"Notes/harbour-kinds.md": longer})
    stated = json.loads(inputs.read_text(encoding="utf-8"))
    assert stated["max_categories"] == today
    inputs.write_text(json.dumps({**stated, "max_categories": 2 * today}), encoding="utf-8")
    assert compared(engine, store, inputs).returncode == 2, "the rows of this store are still those of the lower limit"
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("UPDATE store_meta SET value = ? WHERE key = 'vault_store_category_limit'", (str(2 * today),))
    result = compared(engine, store, inputs, REFUSED_OF_FEW)
    assert result.returncode == 1, result.stdout + result.stderr
    units = next(line for line in result.stdout.splitlines() if line.startswith("semantic_units ")).split()
    counts = dict(zip(units[1::2], map(int, units[2::2]), strict=True))
    assert counts == {"stored": counts["stored"], "derived": counts["stored"] + 1, "unequal": 1, "extra": 1}


@pytest.mark.parametrize("change", [
    "UPDATE semantic_units SET tags_json = '[\"other\"]' WHERE parent_path LIKE '%/quay-meeting.md'",
    "UPDATE title_fts SET stemmed = 'other' WHERE rowid = (SELECT rowid FROM pages WHERE path LIKE '%/quay-meeting.md')",
    "DELETE FROM wikilink_keys WHERE path = (SELECT min(path) FROM wikilink_keys)",
    "INSERT INTO unit_row_keys SELECT parent_path, unit_ref, 'verdict' FROM semantic_units WHERE rowid NOT IN "
    "(SELECT u.rowid FROM semantic_units u JOIN unit_row_keys k ON k.occurrence_key = u.unit_ref) LIMIT 1",
    "INSERT INTO fts(rowid, stemmed) VALUES (999999, 'left over')",
])
def test_a_changed_row_is_found(engine, derived, tmp_path, change):
    """A comparison that skips a table, a column or a left-over row would report a broken writer as equal. The changed page
    is one that the engine derives: it leaves the rows of a refused page to Python, and does not compare them."""
    store, inputs = derived
    copy = tmp_path / "store.sqlite"
    copy.write_bytes(store.read_bytes())
    with closing(sqlite3.connect(copy)) as conn, conn:
        assert conn.execute(change).rowcount == 1
    result = compared(engine, copy, inputs, REFUSED)
    assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.parametrize("is_listed", [True, False], ids=["a collection", "no collection any more"])
def test_the_rows_of_a_collections_own_page_are_no_left_overs(engine, derived, tmp_path, is_listed):
    """The page of a collection is its manifest, which `store_pages` does not hold, so a comparison that asks there alone
    reports a difference in every memory with a list. Rows that no page and no collection has any more stay a difference."""
    store, inputs = derived
    copy, manifest = tmp_path / "store.sqlite", "Knowledge Base/Records/Tides/_collection.md"
    copy.write_bytes(store.read_bytes())
    with closing(sqlite3.connect(copy)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS collections(manifest_path TEXT NOT NULL UNIQUE)")
        columns = [name for _, name, *_ in conn.execute("PRAGMA table_info(pages)") if name not in ("path", "id")]
        conn.execute(f"INSERT INTO pages(path, {', '.join(columns)}) SELECT ?, {', '.join(columns)} FROM pages LIMIT 1", (manifest,))
        if is_listed:
            conn.execute("PRAGMA ignore_check_constraints = ON")
            needed = [name for _, name, _, notnull, *_ in conn.execute("PRAGMA table_info(collections)")
                      if notnull and name != "manifest_path"]
            conn.execute(f"INSERT INTO collections({', '.join(['manifest_path', *needed])}) VALUES ({', '.join('?' * (1 + len(needed)))})",
                         (manifest, *([1] * len(needed))))
    result = compared(engine, copy, inputs, REFUSED)
    assert result.returncode == (0 if is_listed else 1), result.stdout + result.stderr
    assert ("without a page" in result.stdout) is not is_listed, result.stdout
