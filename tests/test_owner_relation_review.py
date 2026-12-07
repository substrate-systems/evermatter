"""The upkeep item for a person page that records the owner's words and holds no relation to the owner's page.

These tests drive the real audit, the real attention listing, the real triage call and the real due-state
projection on a copy of the fixture vault, with the context catalogue and the relation graph built as the
background upkeep leaves them. Each names the failure only it catches.
"""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

import pytest
from conftest import _drain_background_threads

from evermatter import (
    attention,
    commands,
    context_catalogue,
    due_state,
    epistemic_graph,
    owner_relation_review,
    working_set_index,
)
from evermatter import audit as audit_module

TODAY = dt.date(2026, 11, 30)
FAMILY = owner_relation_review.CATEGORY
PEOPLE = "Knowledge Base/Entities/People"
OWNER = f"{PEOPLE}/Owner Birch.md"


@pytest.fixture
def vault(vault: Path) -> Path:
    """The fixture vault without its own people, so each case lists exactly the pages it writes."""
    shutil.rmtree(vault / PEOPLE)
    return vault


def _person(
    vault: Path,
    name: str,
    *,
    number: int,
    relationship: str | None = None,
    relations: str = "",
    owner: bool = False,
) -> str:
    rel = f"{PEOPLE}/{name}.md"
    fields = f"exomem_id: 00000000-0000-4000-8000-{number:012d}\n"
    fields += "self: true\n" if owner else ""
    fields += f"relationship: {relationship}\n" if relationship else ""
    body = f"## Relations\n\n{relations}\n" if relations else ""
    page = vault / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: entity\nentity_type: person\nstatus: active\n{fields}---\n\n# {name}\n\n"
        f"## Summary\n\n{name}.\n\n{body}",
        encoding="utf-8",
    )
    return rel


def _link(relation: str) -> str:
    return f"- {relation} [[{OWNER.removesuffix('.md')}]]"


def _built(vault: Path, *, graph: bool = True) -> None:
    """Fold the vault into the context catalogue and the relation graph, as the background upkeep does."""
    _drain_background_threads()
    if graph:
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    working_set_index.WorkingSetIndex(vault).rebuild()
    context_catalogue.ContextCatalogue(vault).rebuild()


def _audited(vault: Path):
    return audit_module.audit(vault, categories=[FAMILY], today=TODAY)


def _listed(vault: Path) -> dict[str, attention.AttentionItem]:
    report = attention.attention(vault, categories=[FAMILY], today=TODAY)
    return {item.path: item for item in report.items}


def _dismiss(vault: Path, item: attention.AttentionItem) -> None:
    commands.op_triage_memory(
        vault,
        ref=item.ref,
        action="dismiss",
        why="intentional: kept unlinked on purpose",
        expected_fingerprint=item.fingerprint,
    )


def test_a_person_page_with_the_owners_words_and_no_relation_is_listed_and_counted_once(vault: Path) -> None:
    """The one failure that matters: a page written before the owner's page existed never reaches the user."""
    _person(vault, "Owner Birch", number=1, owner=True)
    cedar = _person(vault, "Cedar Wren", number=2, relationship="friend from school")
    alder = _person(vault, "Alder Finch", number=3, relationship="former colleague")
    _person(vault, "Elm Rowan", number=4)
    _built(vault)

    assert sorted(_listed(vault)) == [alder, cedar]
    default = attention.attention(vault, today=TODAY)
    assert FAMILY not in {category for item in default.items for category in item.categories}

    due_state.reconcile(vault, today=TODAY)
    rows = [row for row in due_state.served_entries(vault, today=TODAY) if row["category"] == FAMILY]
    assert due_state.block(rows)["categories"][FAMILY] == 2


def test_a_page_with_any_specific_relation_to_the_owners_page_is_not_listed(vault: Path) -> None:
    """A relation counts from either end, and a plain link is not one: it says connected, not how."""
    _person(vault, "Owner Birch", number=1, owner=True)
    _person(vault, "Cedar Wren", number=2, relationship="friend", relations=_link("friend_of"))
    _person(vault, "Alder Finch", number=3, relationship="daughter")
    _person(
        vault,
        "Hazel Pine",
        number=5,
        relationship="neighbour",
        relations="See [[" + OWNER.removesuffix(".md") + "]] about the fence.",
    )
    owner = vault / OWNER
    owner.write_text(
        owner.read_text(encoding="utf-8") + f"\n## Relations\n\n- parent_of [[{PEOPLE}/Alder Finch]]\n",
        encoding="utf-8",
    )
    _built(vault)

    assert sorted(_listed(vault)) == [f"{PEOPLE}/Hazel Pine.md"]


def test_a_dismissal_holds_and_survives_a_rebuild_of_the_projection(vault: Path) -> None:
    _person(vault, "Owner Birch", number=1, owner=True)
    cedar = _person(vault, "Cedar Wren", number=2, relationship="friend from school")
    _built(vault)
    _dismiss(vault, _listed(vault)[cedar])

    assert _listed(vault) == {}
    due_state.reconcile(vault, today=TODAY)
    rows = [row for row in due_state.served_entries(vault, today=TODAY) if row["category"] == FAMILY]
    assert rows == []


def test_changing_the_owners_words_reopens_a_dismissed_item_and_a_case_change_does_not(vault: Path) -> None:
    _person(vault, "Owner Birch", number=1, owner=True)
    cedar = _person(vault, "Cedar Wren", number=2, relationship="friend from school")
    _built(vault)
    first = _listed(vault)[cedar]
    _dismiss(vault, first)

    _person(vault, cedar.rsplit("/", 1)[-1].removesuffix(".md"), number=2, relationship="Friend  from school")
    assert _listed(vault) == {}

    _person(vault, cedar.rsplit("/", 1)[-1].removesuffix(".md"), number=2, relationship="neighbour")
    reopened = _listed(vault)[cedar]
    assert reopened.ref == first.ref
    assert reopened.fingerprint != first.fingerprint


def test_without_an_identified_owner_page_nothing_is_listed(vault: Path) -> None:
    """No page is the owner's, so there is nothing for a relation to point at."""
    _person(vault, "Cedar Wren", number=2, relationship="friend from school")
    _built(vault)

    report = _audited(vault)

    assert report.findings == []
    assert report.metadata["coverage"][FAMILY] == "complete"


def test_a_graph_that_cannot_answer_reads_unknown_never_clean(vault: Path) -> None:
    """A relation graph still building says nothing about a page, so no item is listed and coverage says so."""
    _person(vault, "Owner Birch", number=1, owner=True)
    _person(vault, "Cedar Wren", number=2, relationship="friend", relations=_link("friend_of"))
    _built(vault, graph=False)

    report = _audited(vault)

    assert report.findings == []
    assert report.metadata["coverage"][FAMILY] == "unknown"


def test_an_ended_relation_to_the_owners_page_still_counts_as_linked(vault: Path) -> None:
    """A former colleague is linked: an edge marked as history must not put the page back on the list."""
    _person(vault, "Owner Birch", number=1, owner=True)
    page = _person(vault, "Robin Larch", number=2, relationship="old colleague")
    (vault / page).write_text(
        (vault / page).read_text(encoding="utf-8")
        + f"## Timeline event\n- id: stint\n- relations: colleague_of: [[{OWNER.removesuffix('.md')}]]\n"
        + "- until: 2019-12-31\n- until_precision: on_or_before\n\nWorked together, years ago.\n",
        encoding="utf-8",
    )
    _built(vault)

    assert _listed(vault) == {}
