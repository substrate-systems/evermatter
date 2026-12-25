"""The names of a page that was merged, where a write or an index asks who bears them.

OpenSpec merge-two-pages-in-one-call, tasks A.6 and A.8. The merge itself has its own module; here the pages stand
as the merge writes them. `test_vault_store_activation_listing` holds the lookup of a name in a store's index.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evermatter import (
    commands,
    link,
    memory_refs,
    page_lineage,
    working_set_index,
)

PEOPLE = "Knowledge Base/Entities/People"
KEPT = f"{PEOPLE}/Bryony Vale.md"
MERGED = f"{PEOPLE}/Bryony.md"
ARCHIVED = f"{PEOPLE}/_archive/Bryony.md"
KEPT_ID = "7d8f1c52-0e63-4a1e-9b57-2f6f3f4f8a01"
MERGED_ID = "11111111-2222-4333-8444-555555555555"


def _person(title: str, identity: str, **fields: object) -> str:
    front = {"type": "entity", "entity_type": "person", "status": "active", "title": title, "exomem_id": identity,
             "created": "2026-05-01", "updated": "2026-05-01", **fields}
    lines = [f"{key}: {json.dumps(value)}" for key, value in front.items()]
    return "\n".join(["---", *lines, "---", f"# {title}", "", "Repairs clocks.", ""])


def _kept(*, merged: bool = True) -> str:
    entry = page_lineage.MergedPage(MERGED_ID, "Bryony", MERGED, (), archived=ARCHIVED).as_entry()
    return _person("Bryony Vale", KEPT_ID, **({"aliases": ["Bryony"], "merged_from": [entry]} if merged else {}))


def _save(vault: Path, pages: dict[str, str]) -> None:
    for rel, text in pages.items():
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def after_merge(vault: Path) -> Path:
    _save(vault, {KEPT: _kept(), ARCHIVED: _person("Bryony", MERGED_ID, status="archived")})
    memory_refs.ReferenceIndex(vault).rebuild_all()
    return vault


# ---- A.6: a second page with the merged page's name ----------------------------------------------------------


def _create(vault: Path, **arguments: object) -> dict:
    return commands.op_connect_memory(
        vault, operation="create-entity", entity_type="person", name="Bryony",
        summary="A second person of that first name.", **arguments,
    )


def test_a_second_person_with_a_merged_name_is_asked_about_and_then_gets_the_next_number(after_merge: Path) -> None:
    """A second page that takes the name with no question, or a decision that no call can carry out, because the path
    that the first page left stays reserved for it."""
    with pytest.raises(ValueError, match="candidate_fingerprint: ") as asked:
        _create(after_merge)
    fingerprint = str(asked.value).rpartition("candidate_fingerprint: ")[2].partition(")")[0]
    assert not (after_merge / MERGED).exists()

    created = _create(after_merge, identity_decision={"outcome": "distinct", "candidate_fingerprint": fingerprint})

    assert created["path"] == f"{PEOPLE}/Bryony-2.md"
    assert not (after_merge / MERGED).exists()


def test_a_distinct_identity_still_needs_a_slug_where_a_page_stands(vault: Path) -> None:
    """A page that gets a number although a live page holds the name's path, where the person must choose a name."""
    _save(vault, {MERGED: _person("Bryony", MERGED_ID)})
    memory_refs.ReferenceIndex(vault).rebuild_all()
    with pytest.raises(link.LinkError) as asked:
        link.link(vault, entity_type="person", name="Bryony", summary="Another person.")
    decision = {"outcome": "distinct", "candidate_fingerprint": asked.value.candidate_fingerprint}

    with pytest.raises(link.LinkError, match="needs its own `slug`"):
        link.link(vault, entity_type="person", name="Bryony", summary="Another person.", identity_decision=decision)


# ---- A.8: the pages that a turn names ------------------------------------------------------------------------


def test_a_merged_page_is_no_anchor_until_it_stands_again(after_merge: Path) -> None:
    """A turn that says the name and gets the archived page beside the page that it went into."""
    def people() -> set[str]:
        index = working_set_index.WorkingSetIndex(after_merge)
        index.rebuild()
        return {row.path for row in index.anchors() if "bryony" in row.title.casefold()}

    assert people() == {KEPT}

    _save(after_merge, {KEPT: _kept(merged=False), MERGED: _person("Bryony", MERGED_ID)})
    (after_merge / ARCHIVED).unlink()
    assert people() == {KEPT, MERGED}
