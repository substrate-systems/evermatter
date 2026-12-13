"""Recall reads an owner-marked role phrase ("my mother", "minu emal") as the owner's relative.

A person page's `relationship` value is relative to the vault owner. These tests drive the shipped default
packet (`maps`) over generated vaults with invented names, and read the turn slice's anchor leads.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built
from test_remote_owner_consumers import _resolve

from evermatter import (
    activation_conventions,
    lexstore,
    relationship_roles,
    working_set_index,
    working_set_kinship,
    working_set_learning,
    working_set_resolve,
    working_set_runtime,
)
from evermatter.governance import principal

KB = "Knowledge Base"
OWNER = principal.owner_principal(surface="library")


def _page(vault: Path, folder: str, name: str, *, entity_type: str = "person", relationship: str = "", body: str = "") -> str:
    rel = f"{KB}/Entities/{folder}/{name}.md"
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    declared = f"relationship: {relationship}\n" if relationship else ""
    path.write_text(
        f"---\ntype: entity\nentity_type: {entity_type}\n{declared}status: active\n"
        f"created: 2026-08-22\nupdated: 2026-08-22\n---\n\n# {name}\n\n## Summary\n\n- [fact] {body or name} ^e-1\n",
        encoding="utf-8",
    )
    return rel


def _index(vault: Path) -> Path:
    lexstore.ensure_fresh(vault)
    working_set_runtime.reset_caches_for_tests()
    _built(vault).close()
    return vault


def _leads(vault: Path, turn: str, caller: principal.RequestPrincipal = OWNER) -> dict[str, str]:
    """The turn slice's anchors by page, each with how the turn reached it (`resolved`, `partial`, `ambiguous`)."""
    packet = _activate(vault, caller=caller, turn=turn)
    return {item["ref"]: item["match"] for item in packet["turn_slice"]["items"] if item["kind"] == "anchor"}


def _resolved(leads: dict[str, str]) -> set[str]:
    return {ref for ref, match in leads.items() if match == "resolved"}


def _set_overlay(vault: Path, text: str) -> None:
    path = relationship_roles.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def family(vault: Path) -> dict[str, str]:
    """A mother, a colleague, and two shops that share the word "cold" with a turn about her."""
    pages = {
        "mother": _page(vault, "People", "Aino Mets", relationship="mother"),
        "colleague": _page(vault, "People", "Piret Oja", relationship="colleague"),
        "shop_a": _page(vault, "Organizations", "Cold Frame Nursery", entity_type="organization"),
        "shop_b": _page(vault, "Organizations", "Cold Chain Depot", entity_type="organization"),
    }
    _index(vault)
    return pages


def test_a_marked_role_phrase_resolves_the_relative_in_two_languages(vault: Path, family: dict[str, str]) -> None:
    """Without it the shops share "cold" with the turn and the mother, who is named by role only, is never reached."""
    leads = _leads(vault, "my mother caught a cold on her trip")
    assert _resolved(leads) == {family["mother"]}
    assert leads.get(family["shop_a"], "partial") == leads.get(family["shop_b"], "partial") == "partial"

    assert _resolved(_leads(vault, "minu emal on palavik")) == {family["mother"]}


@pytest.mark.parametrize("turn", ["her mother caught a cold", "my friend's mother caught a cold", "Mother's Day is soon", "mother caught a cold"])
def test_a_role_word_without_an_owner_marker_beside_it_names_nobody(vault: Path, family: dict[str, str], turn: str) -> None:
    """Someone else's mother, a holiday and a bare role word are not the owner's relative."""
    assert family["mother"] not in _leads(vault, turn)


def test_a_bare_form_names_the_relative_only_after_the_vault_opts_it_in(vault: Path, family: dict[str, str]) -> None:
    """The shipped roles set no bare form: "mom" is another person's mom as often as the owner's."""
    assert family["mother"] not in _leads(vault, "mom caught a cold on her trip")

    _set_overlay(vault, "schema_version: 1\nentries:\n  mother:\n    attributes: {bare: [mom]}\n")

    assert _resolved(_leads(vault, "mom caught a cold on her trip")) == {family["mother"]}


def test_an_overlay_role_resolves_on_the_next_request_with_no_index_rebuild(vault: Path, family: dict[str, str]) -> None:
    """The index stores the folded value only; the roles are read per request, so the owner's edit lands at once."""
    nan = _page(vault, "People", "Ene Vaher", relationship="guardian")
    working_set_index.WorkingSetIndex(vault).rebuild()
    generation = working_set_index.WorkingSetIndex(vault).generation()
    assert nan not in _leads(vault, "my guardian caught a cold")

    _set_overlay(vault, "schema_version: 1\nentries:\n  guardian:\n    label: Guardian\n")

    assert _resolved(_leads(vault, "my guardian caught a cold")) == {nan}
    assert working_set_index.WorkingSetIndex(vault).generation() == generation


def test_several_holders_of_a_role_resolve_neither_and_leave_the_turns_other_subject(vault: Path) -> None:
    """The role alone does not say which sister was meant, yet the studio the turn names still resolves."""
    sisters = [_page(vault, "People", name, relationship="sister") for name in ("Liis Kask", "Kadri Rebane")]
    studio = _page(vault, "Organizations", "Bluefin Studio", entity_type="organization")
    _index(vault)

    leads = _leads(vault, "my sister is visiting Bluefin Studio")

    assert _resolved(leads) == {studio}
    assert "ambiguous" not in leads.values()
    assert all(leads.get(sister, "partial") == "partial" for sister in sisters)


def test_several_holders_that_hold_the_phrase_as_text_leave_the_turn_unresolved_and_unambiguous(vault: Path) -> None:
    """Both pages are recall hits for "my sister", but only through the role's own words, so they are no second fact."""
    sisters = [
        _page(vault, "People", name, relationship="sister", body="My sister, the one who lives abroad.")
        for name in ("Liis Kask", "Kadri Rebane")
    ]
    _index(vault)

    leads = _leads(vault, "my sister is sick")

    assert _resolved(leads) == set()
    assert "ambiguous" not in leads.values()
    assert set(leads) <= set(sisters)


def test_two_marked_relatives_in_one_turn_are_named_apart_and_both_resolve(vault: Path) -> None:
    """Both phrases begin with "my", which spells neither: only the role words say which relative each phrase names."""
    wife = _page(vault, "People", "Marta Lill", relationship="wife")
    mother = _page(vault, "People", "Aino Mets", relationship="mother")
    _index(vault)

    leads = _leads(vault, "my wife and my mother are visiting")

    assert _resolved(leads) == {wife, mother}
    assert "ambiguous" not in leads.values()


def test_only_the_owner_is_named_by_my(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A connector the deployment does not bind as the owner sees the page and still resolves nobody from "my mother"."""
    mother = _page(vault, "People", "Aino Mets", relationship="mother")
    _index(vault)
    unbound = _resolve(monkeypatch, 4242, bound=False)
    bound = _resolve(monkeypatch, 4242, bound=True)

    assert _resolved(_leads(vault, "my mother caught a cold", caller=bound)) == {mother}
    assert mother not in _leads(vault, "my mother caught a cold", caller=unbound)
    assert _leads(vault, "Aino Mets caught a cold", caller=unbound)[mother] == "resolved"


def test_a_pick_that_the_turn_named_as_the_owners_relative_is_no_missed_naming(vault: Path, family: dict[str, str]) -> None:
    """Else the learner would offer "my mother" as a cue to a page that recall already resolves by that phrase."""
    conventions = activation_conventions.load_conventions(vault).conventions
    analysis = working_set_resolve.analyze_turn("my mother caught a cold", vocabulary=conventions.referential)
    index = working_set_index.WorkingSetIndex(vault)
    rows = working_set_resolve.facts_from_rows(index.anchors())
    with principal.library_scope():
        kinship = working_set_kinship.lexicon(vault, rows, markers=conventions.owner_markers, index_token=index.token())
    pick = dict(
        chosen_path=family["mother"],
        row=next(row for row in rows if row.path == family["mother"]),
        term_anchor_counts=index.term_anchor_counts(),
        leading=(),
        recent=(),
        stopwords=conventions.stopwords,
        filler=conventions.referential_filler,
    )

    assert working_set_learning.classify(analysis, **pick).klass == "naming"
    assert working_set_learning.classify(analysis, kinship=kinship, **pick).klass is None
