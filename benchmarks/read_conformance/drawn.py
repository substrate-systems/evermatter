"""Draw lookups for a comparison on a copy of a real store: a seed picks the pages, the tags and the words from what lies there.

Each kind asks one operation of the read engine, and the function of ``evermatter.commands`` that answers the same
arguments. The requests name real pages and quote the beginning of some, so they are as private as the copy itself.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from evermatter import list_trash, name_drift, provenance

Args = dict[str, Any]
#: How many pages with a comment are read for their tags. More of them would only make the first request late.
_READ_FOR_TAGS = 2000
_PAGES = "SELECT path FROM store_pages WHERE path LIKE '%.md' AND '/' || path LIKE ? ORDER BY path"
_REPLACED = """
    SELECT path FROM store_pages
    WHERE path LIKE '%.md' AND (coalesce(json_extract(frontmatter_json, '$.superseded_by'), '[]') NOT IN ('', '[]')
                                OR coalesce(json_extract(frontmatter_json, '$.supersedes'), '[]') NOT IN ('', '[]'))
    ORDER BY path"""


@dataclass(frozen=True)
class Kind:
    """One lookup: how it is drawn, and who answers it."""

    #: Chance, the vault and its store file give requests without end, or until the store has no more.
    draw: Callable[[random.Random, Path, Path], Iterator[Args]]
    #: The engine's name of the operation.
    operation: str
    #: Python's function in ``evermatter.commands``.
    function: str
    #: The parts of the frame's ``state`` beside ``read``: the module below ``evermatter`` and its function, which takes the
    #: vault's root when it has a parameter. The files that ``search`` names are granted beside the store.
    state: dict[str, tuple[str, str]]
    #: What a caller asks next after a reply, such as the next page of a list.
    follow: Callable[[Args, Any], list[Args]] = lambda args, reply: []


def _rows(store: Path, query: str, *values: Any) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(f"{store.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        return conn.execute(query, values).fetchall()


def _paths(store: Path, folder: str) -> list[str]:
    """The pages below each folder of this name."""
    return [path for (path,) in _rows(store, _PAGES, f"%/{folder}/%")]


def _notes(store: Path) -> list[str]:
    """The notes, or every page of a store that has none."""
    return _paths(store, "Notes") or [path for (path,) in _rows(store, _PAGES, "%")]


def _text(store: Path, path: str) -> str:
    """A page's text below its header."""
    found = _rows(store, "SELECT body FROM store_pages WHERE path = ?", path)
    whole = bytes(found[0][0]).decode("utf-8", "replace") if found else ""
    header, mark, text = whole.partition("\n---\n")
    return (text if mark and header.startswith("---\n") else whole).strip()


def _some_words(chance: random.Random, path: str) -> str:
    """One to four words that follow each other in the page's name."""
    words = PurePosixPath(path).stem.replace("-", " ").split() or [PurePosixPath(path).stem]
    start = chance.randrange(len(words))
    return " ".join(words[start:start + chance.randint(1, 4)])


def _links(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """Links for a page that is saved, or for the title and the beginning of a text before it is saved."""
    notes = _notes(store)
    while notes:
        page = chance.choice(notes)
        args: Args = {"path": page}
        if chance.random() < 0.4:
            title = PurePosixPath(page).stem
            args = {"draft_title": title, "draft_body": _text(store, page)[:chance.choice([300, 800, 2000])] or title}
        yield {"operation": "suggest-links", **args} | chance.choice([{}, {}, {"limit": chance.randint(1, 20)}, {"scope": "vault"}])


def _note(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """A note to prepare from one to three Sources, named by their paths or as a link names them."""
    sources = _paths(store, "Sources")
    while sources:
        chosen = chance.sample(sources, min(len(sources), chance.choice([1, 1, 1, 2, 3])))
        args: Args = {"sources": [path if chance.random() < 0.7 else path.removesuffix(".md") for path in chosen]}
        yield args | ({"suggested_title": _some_words(chance, chosen[0])} if chance.random() < 0.4 else {})


def _tags(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """The tags in the comments of one page, or one tag in the whole vault. That reads every page, so one request in twenty asks it."""
    every = [path for (path,) in _rows(store, _PAGES, "%")]
    commented = [path for (path,) in _rows(
        store, "SELECT path FROM store_pages WHERE path LIKE '%.md' AND instr(body, CAST('<!--' AS BLOB)) ORDER BY path")]
    tagged: list[str] = []
    pairs: set[tuple[str, str]] = set()
    for path in chance.sample(commented, min(len(commented), _READ_FOR_TAGS)):
        if found := provenance._scan_body(path, _text(store, path), None, None):  # noqa: SLF001 - what a review calls a tag
            tagged.append(path)
            pairs.update(pair for one in found for pair in one.tags.items())
    known = sorted(pairs) or [("invented", "none")]
    while every:
        key, value = chance.choice(known)
        asked: Args = chance.choice([{"key": key}, {"key": key, "value": value}, {"tag": key}, {"tag": f"{key}:{value}"}])
        if chance.random() < 0.95:
            page = {"path": chance.choice(tagged if tagged and chance.random() < 0.7 else every)}
            asked = page | (asked if chance.random() < 0.4 else {})
        yield {"mode": "provenance", **asked}


def _history(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """How a page changed. The pages that were replaced come often, because the others have no history."""
    notes, replaced = _notes(store), [path for (path,) in _rows(store, _REPLACED)]
    while notes:
        page = chance.choice(replaced if replaced and chance.random() < 0.7 else notes)
        yield {"mode": "evolution", "path": page}


def _topics(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """How a subject changed, asked by words from a note's name."""
    notes = _notes(store)
    while notes:
        asked: Args = {"mode": "evolution", "query": _some_words(chance, chance.choice(notes))}
        yield asked | ({"limit": chance.randint(1, 10)} if chance.random() < 0.3 else {})


def _folders(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """What lies in one folder, or below it."""
    pages = [PurePosixPath(path) for (path,) in _rows(store, _PAGES, "%")]
    folders = sorted({above.as_posix() for page in pages for above in page.parents if above.name})
    while folders:
        args: Args = {"operation": "list", "path": chance.choice(folders)}
        yield args | chance.choice([{}, {}, {"recursive": True}, {"include_hidden": True}])


def _trash(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """What was thrown away: all of it, one day of it, or a day without any. There are no more requests than days."""
    held = list_trash.list_trash(vault).entries
    days = sorted({PurePosixPath(entry.trash_path).parent.name for entry in held})
    asked: list[Args] = [{}, {"date": "1999-01-01"}, *({"date": day} for day in days)]
    chance.shuffle(asked)
    yield from ({"operation": "trash-list", **one} for one in asked)


def _names(chance: random.Random, vault: Path, store: Path) -> Iterator[Args]:
    """The pages whose names no longer follow their titles, from the first one or from any page on."""
    every = [path for (path,) in _rows(store, _PAGES, "%")]
    while every:
        args: Args = {"limit": chance.randint(1, name_drift.MAX_PAGE_SIZE)}
        yield args | ({"cursor": chance.choice(every)} if chance.random() < 0.9 else {})


_SEARCH = {"search": ("read_engine_search_state", "search_frame_state")}
_SUGGEST = _SEARCH | {"suggest": ("read_engine_suggest_state", "suggest_frame_state")}
_REVIEW = {"review": ("read_engine_review_state", "review_frame_state")}
_LISTS = {"browse": ("read_engine_browse_state", "browse_frame_state"),
          "lists": ("read_engine_lists_state", "lists_frame_state")}
_DRIFT = _SEARCH | {"drift": ("read_engine_drift_state", "drift_frame_state")}

#: No reply here holds the clock, draws by chance or depends on an earlier one, and no function writes.
KINDS: dict[str, Kind] = {
    "links": Kind(_links, "suggest", "op_connect_memory", _SUGGEST),
    "note": Kind(_note, "suggest", "op_compile_source", _SUGGEST),
    "tags": Kind(_tags, "review", "op_review_memory", _REVIEW),
    "history": Kind(_history, "review", "op_review_memory", _SEARCH | _REVIEW),
    "topics": Kind(_topics, "review", "op_review_memory", _SEARCH | _REVIEW),
    "folders": Kind(_folders, "lists", "op_manage_memory_file", _LISTS),
    "trash": Kind(_trash, "lists", "op_manage_memory_file", _LISTS),
    "names": Kind(_names, "drift", "op_inspect_name_drift", _DRIFT),
}
