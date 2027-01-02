"""The engine writes the links of a caller's text as `vault.normalize_body_wikilinks` does, in each layout of a vault.

Each text goes through both. The engine must give the same text and the same warnings, or give the text back where
Python's answer holds a character that nobody sees or a link that ends inside code.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_note_links.py``. It needs the engine's test binary, as
`test_note_plans.py` does.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from test_note_plans import binary  # noqa: F401

from evermatter import kbdir, save_state_notes, vault

pytestmark = pytest.mark.timeout(900)  # without a named test binary, cargo makes one first

DRIVER = "note::proof::write_the_links"
#: The pages of an invented vault, with their titles.
PAGES = {
    "Insights/Tide log.md": "Tide log",
    "Patterns/Tide log.md": "Tide pattern",
    "Insights/Worn pier.md": "The old pier",
    "Insights/bay/Wet rope.md": "Rope of the bay",
    "Patterns/bay/Wet rope.md": "Wet rope",
    "Patterns/Wet rope.md": None,
    "Insights/Old rota.md.md": None,
    'Insights/Boat\'s "log".md': 'Boat\'s "log"',
    "Insights/Quay \u2014 \u00e9t\u00e9.md": "Quay \u2014 \u00e9t\u00e9",
    "Insights/Twin a.md": "Twin lamps",
    "Insights/Twin b.md": "twin lamps",
    "Insights/Thick fog.md": "Thick fog",
    "Insights/Garden shed.md": "Garden / shed",
}
#: Files that an editor lists though no link leads to them, below a folder that the resolver skips.
LOOSE = ["Thick fog.md", "bay/Worn pier.md"]
ODD = ["No such page", "Insights/No such page", "Nofolder/No such page", "log/Tide", "bay/Wet rope",
       "Bay/WET ROPE.md", "#here", " ", "/", "it's", 'a "word"', 'it\'s a "word"', "back\\slash", "dots\u2026",
       "\u6e2f\u53e3", "Twin lamps", "TWIN LAMPS", "Old rota.md", "[[Worn pier"]
#: Characters that nobody sees, as a warning shows them. The engine gives back a text whose warning would have one.
HIDDEN = {"\\u200b": "no\u200bwidth", "\\xa0": "no\u00a0break"}
FORMS = ["[[{}]]", "see [[ {} |a `word`]] and [[{}|]].", "![[{}#Part one]]", "[[{}#^unit-1|{}]], [[{}]]", "`[[{}]]` [[{}",
         "```\n[[{}]]\n```\n[[{}]]", "[[[{}]]]"]
#: A link whose code holds the mark that ends a link.
CUT = "[[Worn pier `]]` |x]]"


@pytest.fixture(params=["root", "nested", "opened_inside"])
def rooted(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[Path, str]]:
    before = kbdir.bound()
    kbdir.bind(kbdir.Managed(kbdir.Layout.ROOT if request.param == "root" else kbdir.Layout.NESTED))
    inner = tmp_path / kbdir.managed_join("")
    for name in LOOSE:
        file = inner / vault._MACHINERY_FOLDER_NAMES[0] / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("A page that was put away.\n", encoding="utf-8")
    if request.param == "opened_inside":
        (inner / ".obsidian").mkdir()
    yield tmp_path, kbdir.managed_join("")
    kbdir.bind(before)


def test_a_text_is_stored_with_the_links_that_python_writes(binary, rooted):  # noqa: F811
    """Catches a link that the engine stores in another spelling, one that it leads to another page, and a warning that
    the caller would read in other words."""
    root, prefix = rooted
    pages = {prefix + path: title for path, title in PAGES.items()}
    names = {part for path, title in pages.items() for part in (path, path[:-3], path[len(prefix):], Path(path).stem, title)}
    named = sorted(names - {None}) + [name.upper() for name in sorted(names - {None})]
    texts = [form.replace("{}", name) for name in [*named, *ODD, *HIDDEN.values()] for form in FORMS] + [CUT]
    given = root / "links.json"
    with closing(sqlite3.connect(given.with_suffix(".sqlite"))) as store, store:
        store.executescript("CREATE TABLE pages(path, title, in_vault); CREATE TABLE identities(path, status);"
                            "CREATE TABLE prior_paths(prior_path, path, prior_stem);"
                            "CREATE TABLE wikilink_keys(path, path_key, stem_key, title_key);")
        store.executemany("INSERT INTO pages VALUES(?, ?, 1)", pages.items())
        keys = ((path, *vault.wikilink_keys(path, title)) for path, title in pages.items())
        store.executemany("INSERT INTO wikilink_keys VALUES(?, ?, ?, ?)", keys)
    layout = {"prefix": prefix, "outside": [], "curated": []}
    given.write_text(json.dumps({"layout": layout, "editor": save_state_notes.editor(root), "texts": texts}))
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_NOTE_LINKS": str(given)})  # noqa: S603
    made: list[Any] = json.loads(given.with_suffix(".made").read_text(encoding="utf-8"))
    resolver = vault.WikilinkResolver.from_entries(root, list(pages.items()))
    theirs = [list(vault.normalize_body_wikilinks(text, root, resolver=resolver)) for text in texts]
    assert {json.dumps(each) for each in theirs if "matches" in str(each)}, "no name is shared by two pages"
    refused = {text for text, ours in zip(texts, made, strict=True) if isinstance(ours, str)}
    escaped = {text for text, (_, told) in zip(texts, theirs, strict=True) if any(mark in str(told) for mark in HIDDEN)}
    assert refused == {*escaped, CUT} and escaped
    differ = [(text, python, ours) for text, python, ours in zip(texts, theirs, made, strict=True)
              if text not in refused and python != ours]
    assert not differ, f"{len(differ)} of {len(texts)}: {differ[:5]}"
