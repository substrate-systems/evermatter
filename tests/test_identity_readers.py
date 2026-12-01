"""A note's identity may sit under `exomem_id` or `evermatter_id`, and a reference may carry either scheme.

This release only reads both names. The writer still emits `exomem_id` and new references still carry `exomem://`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from exomem import audit, context_refs, memory_refs

NOTES = "Knowledge Base/Notes"


def _note(*lines: str) -> str:
    fields = "".join(f"{line}\n" for line in lines)
    return f"---\ntype: insight\ncreated: 2026-07-09\n{fields}---\n\n# Page\n"


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_notes_with_either_identity_key_resolve_in_either_scheme_and_a_conflict_resolves_nowhere(
    tmp_path: Path, scheme: str
) -> None:
    vault = tmp_path / "vault"
    (vault / NOTES).mkdir(parents=True)
    ids = {name: memory_refs.new_id() for name in ("old", "new", "both", "left", "right")}
    pages = {
        "old": _note(f"exomem_id: {ids['old']}"),
        "new": _note(f"evermatter_id: {ids['new']}"),
        "both": _note(f"exomem_id: {ids['both']}", f"evermatter_id: {ids['both'].upper()}"),
        "conflict": _note(f"exomem_id: {ids['left']}", f"evermatter_id: {ids['right']}"),
    }
    for name, text in pages.items():
        (vault / NOTES / f"{name}.md").write_text(text, encoding="utf-8")
    index = memory_refs.ReferenceIndex(vault)
    index.rebuild_all()

    for name in ("old", "new", "both"):
        reference = f"{scheme}://memory/{ids[name]}"
        assert memory_refs.resolve_identifier(vault, reference) == f"{NOTES}/{name}.md"
        assert memory_refs.resolve_identifier_read_only(vault, reference) == f"{NOTES}/{name}.md"

    # The conflicting note stays in the index under its path with no identity, so neither value names it.
    with sqlite3.connect(index.path) as connection:
        row = connection.execute(
            "SELECT exomem_id, status FROM identities WHERE path=?", (f"{NOTES}/conflict.md",)
        ).fetchone()
    assert row == (None, "conflict")
    for value in (ids["left"], ids["right"]):
        for resolve in (memory_refs.resolve_identifier, memory_refs.resolve_identifier_read_only):
            with pytest.raises(memory_refs.ReferenceError):
                resolve(vault, f"{scheme}://memory/{value}")

    findings = [
        finding
        for finding in audit._check_reference_identity(vault)
        if finding.path == f"{NOTES}/conflict.md"
    ]
    assert [finding.meta["kind"] for finding in findings] == ["conflict"]
    assert "Keep one value" in findings[0].proposed_fix


def test_the_writer_emits_the_old_key_and_leaves_a_note_that_already_has_an_identity_alone() -> (
    None
):
    identity = memory_refs.new_id()

    written, written_id = memory_refs.add_id_to_markdown(
        "---\ntype: insight\n---\n\n# Page\n", identity
    )
    assert f"exomem_id: {identity}" in written and written_id == identity

    already_new = f"---\nevermatter_id: {identity}\n---\n\n# Page\n"
    assert memory_refs.add_id_to_markdown(already_new) == (already_new, identity)

    conflicting = (
        f"---\nexomem_id: {identity}\nevermatter_id: {memory_refs.new_id()}\n---\n\n# Page\n"
    )
    with pytest.raises(memory_refs.ReferenceError) as caught:
        memory_refs.add_id_to_markdown(conflicting)
    assert caught.value.code == "IDENTITY_CONFLICT"


@pytest.mark.parametrize(
    ("frontmatter", "status"),
    [
        ({}, "missing"),
        ({"exomem_id": None}, "missing"),
        ({"evermatter_id": "not-a-uuid"}, "malformed"),
        ({"exomem_id": "not-a-uuid", "evermatter_id": "not-a-uuid"}, "malformed"),
        ({"exomem_id": "not-a-uuid", "evermatter_id": memory_refs.new_id()}, "conflict"),
    ],
)
def test_a_note_without_a_usable_identity_has_no_id(frontmatter: dict, status: str) -> None:
    identity = memory_refs.read_identity(frontmatter)
    assert (identity.status, identity.id) == (status, None)


@pytest.mark.parametrize("scheme", context_refs.SCHEMES)
def test_a_memory_reference_in_either_scheme_is_found_in_text_that_leaves_the_vault(
    scheme: str,
) -> None:
    # Output gating finds references by this pattern, so a scheme it missed would pass a withheld page's ref.
    identity = memory_refs.new_id()
    matches = context_refs.ARTIFACT_REFERENCE_TOKEN.findall(
        f"See {scheme}://memory/{identity} for more."
    )
    assert matches == [f"{scheme}://memory/{identity}"]
    assert memory_refs.parse_memory_ref(matches[0]) == identity


def test_new_references_still_carry_the_old_scheme() -> None:
    assert memory_refs.memory_ref(memory_refs.new_id()).startswith("exomem://memory/")
