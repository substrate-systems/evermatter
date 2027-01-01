"""The engine writes into a page that people write in too, and keeps what Python keeps of it.

A new text goes into a section of a page (`edit.apply_section_edit`), and a save adds its line and its counts to the
vault's index (`indexes._patch_top_index`). Each page here is drawn from lines that a person could write, in no order,
and goes through Python and through the engine. Both must give the same text, or the engine must give the save back.

Run it with ``PYTHONPATH=src:benchmarks:tests:native pytest native/test_hand_written_text.py``. It needs the engine's
test binary, as `test_note_plans.py` does.
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
from pathlib import Path
from typing import Any

from test_note_plans import binary  # noqa: F401

from evermatter import edit, indexes

DRIVER = "note::proof::write_into_the_pages"
#: Headings that a reader takes for one another, and some that stand where no heading is.
HEADINGS = ["## Open items", "## open_items", "### Open items", "## OPEN-ITEMS ##", "Open items\n===", "Open\nitems\n---",
            "# Pier", "## Later", "### Deeper", "## ", "  ## Open items", "    ## Open items", "- ## Open items", "> ## Later"]
LINES = ["Plain words.", "  two blanks", "    four blanks", "\ttab", "- item", "- item\n  more", "* star", "1. one", "2) two", "- ",
         "  - deeper", "```", "~~~", "```py\n## Open items\n```", "> quoted", "| a | b |\n|---|---|\n| 1 | 2 |", "| c | d |", "---", "===",
         "<!-- a remark -->", "<!-- open", "-->", "<div>", "</div>", "[rope]: /quay", "[rope]:", "\\# no heading", "***"]
BLANKS = ["", "", "", "\n", "\n\n", "  \n", "\t\n"]
ASKED = ["Open items", "## Open items", "### Open items", "# Open items", "open_items", "## open-items", " OPEN  ITEMS ", "## Open items ##",
         "Later", "## Deeper", "Open\titems", "Open", "No such part", "## No such part", "", "## ", "- Open items", "| a | b |"]


def drawn(lines: random.Random, parts: list[str], most: int) -> str:
    return "".join(lines.choice(parts) + "\n" + lines.choice(BLANKS) for _ in range(lines.randrange(most)))


def section(seed: int) -> dict[str, Any]:
    lines = random.Random(f"section {seed}")
    body, content = drawn(lines, HEADINGS * 2 + LINES, 9), drawn(lines, LINES * 3 + HEADINGS, 4)
    return {"body": lines.choice([body, body.rstrip("\n")]), "content": lines.choice([content, content.rstrip("\n")]),
            "heading": lines.choice(ASKED), "position": lines.choice(["append", "prepend", "replace"]),
            "is_made": lines.random() < 0.3}


def sectioned(case: dict[str, Any], vault: Path) -> str | None:
    """Python's text, or None where it refuses the edit."""
    try:
        return edit.apply_section_edit(case["body"], case["heading"], case["position"], case["content"], vault,
                                       create_missing=case["is_made"])[0]
    except edit.EditError:
        return None


def row(number: int, more: str = "") -> str:
    """The line of a save in the recent activity. A page's title can hold any mark."""
    day, title = f"2026-{number // 28 % 12 + 1:02}-{number % 28 + 1:02}", ["A bell", 'A "bell"', "Bell (two)", "Bell; tags: ['a']"][number % 4]
    end = [f' (insight, mobile via evermatter) — "{title}"', f' (insight, mobile via exomem) — "{title}"; tags: [\'harbor\', \'quay side\']',
           " (evidence, photo via evermatter)", " (Tier 2 create)"][number % 3 if number % 7 else 3]
    return f"- {day} — `Notes/bell-{number}`{end}{more}"


#: What a person does to a line of a save.
ADDED = [" — ask the keeper", "\n  ask the keeper", "\n  - ask the keeper", "\nask the keeper", "\n\n  ask the keeper", ".", ' "so"', "  "]
OWN = ["- Call the keeper", "- 2026-01-02 — the keeper called", "* a star", "1. one", "Plain words.", "- [ ] Oil the bell", "<!-- a remark -->",
       "- Notes: 3", "- [[Tide log]]", "  - deeper"]
RECENT = ["## Recent activity", "## Recent activity (last fifty)", "### Recent activity", "## Recent activity of the pier",
          "Recent activity\n---", "## Recent", "# Recent activity", "```\n## Recent activity\n```"]
COUNTS = ["## Counts", "## Counts (all)", "### Counts", "Counts\n---", "## Numbers"]
TOTALS = ["- Sources: 3 (letter: 2, web: 1)", "- Notes: 9", "- Notes (insight): 4"]
BESIDE = ["- Sources: some", "- Sources: 3", "- Notes (plan): 5", "- Entities: 2", "- Entities (people): 2", "- Notes: many", "  - Notes: 9", "1. Notes: 9",
          "> - Notes: 9", "- Notes: 9 or so", "Plain words."]


def index(seed: int) -> dict[str, Any]:
    lines = random.Random(f"index {seed}")
    newest = lines.choice([3, 49, 51, 53, 56, 60])
    rows = [row(number) for number in range(newest, 0, -1)]
    for _ in range(lines.choice([0, 1, 3, 6])):  # the oldest line is the one that the next save drops
        at = lines.choice([-1, -2, 0, lines.randrange(len(rows))])
        rows[at] += lines.choice(ADDED)
    for _ in range(lines.randrange(3)):
        rows.insert(lines.choice([0, len(rows), lines.randrange(len(rows))]), lines.choice(OWN))
    activity = f"{lines.choice(RECENT)}\n{lines.choice(BLANKS)}" + "".join(f"{each}\n" for each in rows)
    totals = lines.sample(TOTALS, lines.choice([2, 3, 3, 3, 3])) + lines.sample(BESIDE, 3)
    lines.shuffle(totals)
    counts = f"{lines.choice(COUNTS)}\n{lines.choice(BLANKS)}" + "".join(f"{each}{lines.choice(['', '  '])}\n" for each in totals)
    parts = [activity, counts, drawn(lines, HEADINGS + LINES + TOTALS, 3)]
    lines.shuffle(parts)
    added = lines.choice([row(newest + 1), row(newest + 1), row(newest), "- 2026-03-01 — the keeper's own words"])
    return {"text": "# Index\n\n" + lines.choice(BLANKS).join(parts), "line": added, "kind": lines.choice([None, "note", "source"])}


def total(text: str, label: str) -> int | None:
    """The number in the only row of a list with that label, or None."""
    found = re.findall(rf"^- {re.escape(label)}: ([0-9]+)[ \t]*$", text, re.MULTILINE)
    return int(found[0]) if len(found) == 1 else None


def indexed(case: dict[str, Any]) -> tuple[str, str | None] | None:
    """Python's text and what the log says of it, or None where the engine is told too little to count."""
    counts: dict[str, Any] = {}
    if case["kind"] == "source":
        counts["sources_counts"] = {"letter": 3, "web": 1}
    elif case["kind"] == "note":
        every, insights = total(case["text"], "Notes"), total(case["text"], "Notes (insight)")
        if every is None or insights is None or every < insights:
            return None
        counts["notes_counts"] = {"insight": insights + 1, "other": every - insights}
    date, summary = case["line"][2:].split(" — ", 1)
    return indexes._patch_top_index(case["text"], entries=[(date, summary)], **counts)


def made(binary: str, at: Path, cases: dict[str, list[dict[str, Any]]]) -> dict[str, list[Any]]:  # noqa: F811
    """The engine's text of each case, or the reason why it gives the save back."""
    given = at / "pages.json"
    given.write_text(json.dumps({**cases, "recent": indexes.INDEX_RECENT_HEADER}), encoding="utf-8")
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_HAND_WRITTEN": str(given)})  # noqa: S603
    return json.loads(given.with_suffix(".made").read_text(encoding="utf-8"))


def test_a_section_takes_a_text_as_python_puts_it_there(binary, tmp_path):  # noqa: F811
    """Catches an edit that lands below another heading than Python's, one that takes in or drops a line around it, and
    one that the engine makes where Python asks which heading is meant."""
    cases = [section(seed) for seed in range(6000)]
    python = [sectioned(case, tmp_path) for case in cases]
    ours = made(binary, tmp_path, {"sections": cases})["sections"]
    wrong = [(case, theirs, our) for case, theirs, our in zip(cases, python, ours, strict=True)
             if (our != {"refused": "args_unported"} if theirs is None else our != theirs)]
    assert not wrong, (len(wrong), min(wrong, key=lambda each: len(each[0]["body"] + each[0]["content"])))
    assert 1000 < python.count(None) < 4000, "too few of one kind"


def test_an_index_keeps_what_people_wrote_in_it(binary, tmp_path):  # noqa: F811
    """Catches a line of the recent activity that a person added to and that the list then drops, a line that goes to
    another place than Python's, and a count that changes in a row of a person's own."""
    cases = [index(seed) for seed in range(3000)]
    python = [indexed(case) for case in cases]
    ours = made(binary, tmp_path, {"indexes": cases})["indexes"]
    wrong, given_back = [], 0
    for case, theirs, our in zip(cases, python, ours, strict=True):
        if "refused" in our:
            given_back += 1
            # Python adds the row of the sources where there is none. The engine gives such a save back.
            if theirs is not None and theirs[0].count("\n- Sources: ") == case["text"].count("\n- Sources: "):
                wrong.append((case, theirs, our))
        elif theirs is None or our != {"text": theirs[0], "trim": theirs[1]}:
            wrong.append((case, theirs, our))
    assert not wrong, (len(wrong), min(wrong, key=lambda each: len(each[0]["text"])))
    assert given_back < len(cases) / 2, "too few indexes to compare"
