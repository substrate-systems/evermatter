"""A search tells a restricted caller nothing of a hidden parent.

A search reports a scene or a part as its parent, and filters it by the parent's fields. With a hidden parent the page
stands on its own, as it does when the parent is missing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _hidden_by import hidden_by as hidden_by
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import (
    KB,
    NOTES,
    _call,
    _filler,
    _materialize,
    _page,
    _principal,
    _text,
)

PARENT = f"{NOTES}/Withheld/otter.png"
CHILD = f"{NOTES}/probe.png.md"
RARE = {"page.tags": {"$in": ["rare"]}}

#: The page's own words and fields find it.
FINDS = {
    "keyword": {"query": "marmalade", "mode": "keyword"},
    "keyword, by rank": {"query": "words about marmalade", "mode": "keyword"},
    "hybrid": {"query": "marmalade", "mode": "hybrid"},
    "no query": {"query": "", "mode": "keyword"},
    "units": {"query": "marmalade", "result_level": "unit"},
    "keyword, own field": {"query": "marmalade", "mode": "keyword", "file_types": ["image"]},
    "hybrid, own field": {"query": "marmalade", "file_types": ["image"]},
}
#: Only the parent has the tag.
MISSES = {
    "keyword, tag": {"query": "marmalade", "mode": "keyword", "tags": ["rare"]},
    "hybrid, tag": {"query": "marmalade", "tags": ["rare"]},
    "no query, tag": {"query": "", "mode": "keyword", "tags": ["rare"]},
    "keyword, filter": {"query": "marmalade", "mode": "keyword", "filters": RARE},
    "hybrid, filter": {"query": "marmalade", "filters": RARE},
    "no query, filter": {"query": "", "mode": "keyword", "filters": RARE},
    "units, filter": {"query": "marmalade", "result_level": "unit", "filters": RARE},
}


def _vault(root: Path, scope: str, *, parent: bool) -> Path:
    fields = {"type": "source", "media_type": "image"}
    pages = {**_filler(), CHILD: _page("Probe", "- [fact] Marmalade scene words. ^fruit", parent_media=PARENT, **fields)}
    if parent:
        pages[f"{PARENT}.md"] = _page("Otter", "Withheld words.", tags=["rare"], updated="2026-03-03", **fields)
    return _materialize(root / "vault", pages, "external", scope)


def _found(vault: Path) -> dict[str, bool]:
    found = {}
    for label, asked in {**FINDS, **MISSES}.items():
        for command in ("find", "ask_memory"):
            answer = _text(_call(vault, _principal("external"), command, limit=20, **asked))
            assert "__error__" not in answer, (label, command, answer[:300])
            found[f"{command}: {label}"] = Path(CHILD).name in answer
    return found


WANTED = {f"{command}: {label}": label in FINDS for label in (*FINDS, *MISSES) for command in ("find", "ask_memory")}


@pytest.mark.parametrize("parent", [False, True], ids=["missing", "hidden"])
def test_a_page_is_found_by_its_own_words_and_fields_alone(tmp_path: Path, parent: bool) -> None:
    vault = _vault(tmp_path, "Notes/Withheld/**", parent=parent)
    assert _found(vault) == WANTED


# Here only `_access.yaml` hides the parent.
@pytest.mark.parametrize("hidden_by", ["rule"], indirect=True)
def test_the_answer_changes_with_the_first_search_after_an_exclusion(tmp_path: Path) -> None:
    """The indexes read the vault before the exclusion, so they still hold the parent."""
    vault = _vault(tmp_path, "Notes/Sealed/**", parent=True)
    before = _found(vault)
    # The control: a visible parent takes the page's place in the answer, and its tag counts for the page.
    assert not before["find: keyword"] and before["find: hybrid, tag"]

    (vault / KB / "_access.yaml").write_text("excluded:\n  - Notes/Withheld\n", encoding="utf-8")

    assert _found(vault) == WANTED
