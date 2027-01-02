"""The engine writes the headers of `supersede_note` as `replace._mark_superseded` and `replace._inject_supersedes` do.

Each page goes through both. The engine must give the same bytes, or give back a page of a form that it leaves to Python.
The transaction writes the older page itself (`save::plan::Write::Superseded`), beside the page that takes
its place (`note::superseded`). `test_served_saves.py` compares whole saves.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_note_supersede.py``. It needs the engine's test binary, as
`test_note_plans.py` does.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_note_plans import binary  # noqa: F401

from evermatter import header_links, replace, vault

pytestmark = pytest.mark.timeout(900)  # without a named test binary, cargo makes one first

DRIVER = "edge::text::superseded::tests::write_the_headers"
AT = "2026-03-10T09:00:24Z"
#: Pages that each takes a link to. The quotes and the backslash need an escape in a header.
LINKS = {"letters": "Knowledge Base/Notes/Insights/Bell chain \u2014 \u6e2f\u53e3",
         "escapes": "Knowledge Base/Notes/Insights/The \"bell\" chain\\rope of the keeper's"}
#: A name with a character that the engine writes into no header, not in quotes either (`recap::is_unwritable`).
UNWRITTEN = "Knowledge Base/Notes/Insights/The bell chain\x7f"
#: Lines of a header, in an order that no sorting makes.
STATUS = ["status: active", "status:", "status: active # so", "  status: active", "status : active", "statuses: active",
          "status: a\x0bb", "status: a\u2028b", "tags: [status]\nstatus: draft\nstatus: active", "note: |\n  a\nstatus:x"]
UPDATED = ["updated: 2026-01-02", "updated:", "updated: '2026-01-02T03:04:05Z'  ", "Updated: 2026-01-02", "updated_by: me"]
ENDS = ["title: Bell rope", "tags: []\n\n", "tags: []\x1c\u00a0\n \t", "sources:\n  - \"[[Tide log]]\""]
BODIES = ["", "\n# Bell rope\n", "\n---\nstatus: active\n---\nsuperseded_by: none\n", "words  \n\n\n"]
#: Pages of a form that the engine leaves to Python, which extends a list, keeps other line ends or refuses the page.
OTHER = ["# Bell rope\n", "---\nstatus: active\n", "\ufeff---\nstatus: active\n---\n\n# Bell rope\n",
         "---\r\nstatus: active\r\n---\r\n\r\n# Bell rope\r\n", "---\nstatus: active\n---\n\nOne\r\ntwo\n",
         "---\nstatus: active\nsuperseded_by:\n---\n\n# Bell rope\n",
         "---\nsuperseded_by: ['[[Worn pier]]']\nstatus: active\n---\n\n# Bell rope\n"]
#: An older `updated` that holds more than its line, which Python takes out as a whole.
NESTED = "updated:\n  status: active"
TAGS = ["harbor", "yes", "#harbor", "a: b", "\u6e2f\u53e3"]


def python_page(page: str, link: str) -> str | None:
    """The page as Python replaces it, None where it refuses."""
    try:
        return replace._mark_superseded(page, link, AT)
    except replace.ReplaceError:
        return None


def is_left_to_python(page: str) -> bool:
    """Whether a header is unreadable to the strict parser or has a field that no change of one line can change."""
    try:
        vault.parse_frontmatter(page, strict=True)
    except vault.FrontmatterError:
        return True
    return NESTED in page


def engine_pages(program: str, tmp_path: Path, pages: list[str], link: str) -> dict[str, Any]:
    given = tmp_path / "pages.json"
    given.write_text(json.dumps({"pages": pages, "tags": TAGS, "link": link, "at": AT}), encoding="utf-8")
    asked = [program, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_NOTE_SUPERSEDED": str(given)})  # noqa: S603
    return json.loads(given.with_suffix(".made").read_text(encoding="utf-8"))


@pytest.mark.parametrize("link", LINKS.values(), ids=LINKS)
def test_both_headers_are_the_ones_that_python_writes(binary, tmp_path: Path, link: str):  # noqa: F811
    """Catches an older page that stays current or that loses another line, a new one that does not name it, and a link
    that reads as the name of another page."""
    fields = [*itertools.product(["", *STATUS], ["", *UPDATED], ENDS), *itertools.product(UPDATED, STATUS, ENDS)]
    headers = ["\n".join(filter(None, lines)) for lines in fields]
    pages = [f"---\n{header}\n---\n{body}" for header in headers for body in BODIES]
    made = engine_pages(binary, tmp_path, pages + OTHER, link)
    older = dict(zip(pages + OTHER, made["older"], strict=True))
    left = [page for page in pages if is_left_to_python(page)]
    assert [page for page in older if older[page] is None] == left + OTHER
    theirs = {page: python_page(page, link) for page in pages}
    assert all(theirs[page] is not None for page in pages if page not in left)
    differ = [(page, theirs[page], older[page]) for page in pages if older[page] not in (None, theirs[page])]
    assert not differ, f"{len(differ)} of {len(pages)}: {differ[:3]}"
    assert all(page != theirs[page] for page in pages)
    assert header_links.link_value(link) in theirs[pages[0]]
    assert len(made["newer"]) == len(TAGS)
    for plain, named in made["newer"]:
        assert named != plain
        assert named == replace._inject_supersedes(plain, link)


def test_a_name_that_the_engine_writes_into_no_header_leaves_every_page_to_python(binary, tmp_path: Path):  # noqa: F811
    """Catches an older page that is marked with a link that does not read back as the name of the new one."""
    pages = [f"---\n{line}\n---\n# Bell rope\n" for line in ENDS]
    assert all(python_page(page, UNWRITTEN) for page in pages)
    assert engine_pages(binary, tmp_path, pages, UNWRITTEN)["older"] == [None] * len(pages)
