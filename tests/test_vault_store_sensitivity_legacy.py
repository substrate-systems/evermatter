"""Only authored evidence can require a legacy citation binding."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import relation_registry, semantic_index
from evermatter.vault_store import page_sensitivity, sensitivity_legacy
from evermatter.vocabulary import instances

PAGE = "Knowledge Base/Notes/Sample.md"


def _initial_classes(root: Path, source: str) -> page_sensitivity.Classes | None:
    neutral = semantic_index.current_parent_index_state(root, PAGE, source=source)
    return sensitivity_legacy.classes_for_unbound_page(
        root, neutral, instances.DefinitionsSelection(root, ("categories", "relations")),
    )


@pytest.mark.parametrize("claim", [
    "---\ntype: note\nsources: ['[[Unverified source]]']\n---\n# Note\n",
    "---\ntype: note\nevidence: ['[[Unverified source]]']\n---\n# Note\n",
    "# Note\n\n## Relations\n- cites [[Unverified source]]\n",
    "# Note\n\n## Claim\n- relations: derived_from: [[Unverified source]]\n\nA supported conclusion.\n",
    "---\nsource_type: episode\nabout: ['exomem://memory/unverified']\n---\n# Recap\n",
], ids=["sources", "frontmatter-relation", "note-relation", "unit-relation", "episode-about"])
def test_an_authored_claim_without_a_binding_has_unresolved_classes(tmp_path, claim):
    assert _initial_classes(tmp_path, claim) is None


def test_a_plain_link_unit_and_reverse_pointer_leave_local_classes_proven(tmp_path):
    source = (
        "---\ntype: note\nsensitivity: [health]\ninherited_sensitivity: [identity, financial]\n"
        "sensitivity_mask: [health, financial]\nsuperseded_by: '[[Later page]]'\n"
        "about: '[[Ordinary metadata link]]'\n---\n# Note\n\n"
        "- [rule] A plain mention of [[Another page]].\n"
    )
    assert _initial_classes(tmp_path, source) == page_sensitivity.Classes(
        frozenset({"health", "identity"}), frozenset(),
    )


def test_a_saved_extension_uses_its_parent_sensitivity_behaviour(tmp_path):
    relation_registry.save_registry(tmp_path, {
        "schema_version": 1,
        "extensions": {
            "research.quotes": {"parent": "cites", "description": "Quotes an earlier document"},
        },
    })
    assert _initial_classes(tmp_path, "# Note\n\n## Relations\n- research.quotes [[Earlier document]]\n") is None


def test_an_unavailable_page_registry_cannot_prove_local_classes(tmp_path):
    source = "---\nregistry_scope: unavailable\nsensitivity: [health]\n---\n# Note\n"
    assert _initial_classes(tmp_path, source) is None
