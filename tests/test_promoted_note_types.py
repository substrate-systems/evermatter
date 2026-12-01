"""Promoted note types in the typed writer (`promote-vocabulary-with-domain-registers`, slice 1).

An owner promotes `meeting-note` under `insight` with folder `Notes/Meetings`.
The typed writer files its page there with the parent's compiled behaviour, the
notes index counts the folder, and a restore removes the type while the page
keeps its bytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exomem import commands, homes, indexes

MEETING_PAGE = "Knowledge Base/Notes/Meetings/quillwort-sync.md"
NOTES_INDEX = "Knowledge Base/Notes/index.md"
MEETING_TYPE = {
    "label": "Meeting note",
    "description": "The agreed outcome of one meeting.",
    "parent": "insight",
    "attributes": {"folder": "Notes/Meetings"},
}


def _save(vault: Path, delta: dict, why: str) -> dict:
    from exomem.governance.principal import library_scope

    with library_scope():
        inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")
        return commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="save",
            proposal=delta,
            expected_hash=inspected["content_hash"],
            why=why,
        )


def _debt(vault: Path) -> set[str]:
    from exomem import audit

    return {
        finding.path
        for finding in audit.audit(vault, categories=["frontmatter_compliance"]).findings
        if (finding.meta or {}).get("code") == "unregistered_note_type"
    }


def test_a_promoted_type_writes_counts_and_restores(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from exomem.governance.principal import library_scope

    monkeypatch.setenv("EXOMEM_LEXICAL_BACKEND", "python")
    with library_scope():
        from exomem import claims

        claim_identity = claims._claim_identity(vault)
        # A vault that keeps a notes index sees the new folder's section appear with the write.
        commands.op_manage_memory_file(
            vault,
            operation="create",
            path=NOTES_INDEX,
            content="# Notes — Index\n\n## By type\n\n### Insights — distilled lessons (0)\n",
        )
        saved = _save(
            vault, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings are conclusions"
        )
        assert saved["valid"] and saved["saved"]
        assert claims._claim_identity(vault) != claim_identity

        commands.op_note(
            vault,
            note_type="meeting-note",
            title="Quillwort sync",
            content=(
                "## Observations\n\n"
                "- [agreement] The quillwort crew agreed the tide schedule #meetings"
            ),
            slug="quillwort-sync",
            relation_disposition="reviewed_none",
            relation_review_reason="The meeting has no related pages yet",
        )
        page = vault / MEETING_PAGE
        assert page.exists()
        text = page.read_text(encoding="utf-8")
        assert "type: meeting-note" in text

        counts = indexes._count_notes(
            vault / "Knowledge Base" / "Notes",
            home_set=homes.load(vault),
            vault_root=vault,
        )
        assert counts["meeting-note"] == 1
        notes_index = (vault / NOTES_INDEX).read_text(encoding="utf-8")
        assert "### Meetings — The agreed outcome of one meeting. (1)" in notes_index
        assert MEETING_PAGE not in _debt(vault)
        original = page.read_bytes()

        history = commands.op_schema_memory(vault, subject="note-types", operation="history")
        restored = commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="restore",
            version=history["versions"][0]["version"],
            expected_hash=history["content_hash"],
            why="the owner keeps meetings as plain pages",
        )
        assert restored["removed_keys"] == ["meeting-note"]
        assert claims._claim_identity(vault) == claim_identity
        assert page.read_bytes() == original
        assert MEETING_PAGE in _debt(vault)

        with pytest.raises(Exception, match="INVALID_NOTE"):
            commands.op_note(
                vault,
                note_type="meeting-note",
                title="Another sync",
                content="The crew met again.",
                slug="another-sync",
            )


def test_a_promoted_type_keeps_its_own_index_row_and_is_never_a_profile(vault: Path) -> None:
    from exomem import note_types
    from exomem.governance.principal import library_scope

    notes = vault / "Knowledge Base" / "Notes"
    with library_scope():
        before = indexes._count_notes(notes, home_set=homes.load(vault), vault_root=vault)
        saved = _save(
            vault,
            {
                "upsert": {
                    "lab-note": {
                        "label": "Lab note",
                        "description": "One bench run and its result.",
                        "parent": "research-note",
                        "attributes": {"folder": "Notes/Lab"},
                    },
                    "diet-profile": {
                        "label": "Diet profile",
                        "description": "Notes about meals and their effects.",
                        "parent": "profile",
                        "attributes": {"folder": "Notes/Diet"},
                    },
                }
            },
            "bench runs and diet notes get their own folders",
        )
        assert saved["valid"] and saved["saved"]
        written = commands.op_remember(
            vault,
            title="Bench run",
            note_type="lab-note",
            project="project-alpha",
            content="## Observations\n\n- [finding] The bench run held its temperature.\n",
            status="draft",
        )
        assert written["path"].startswith("Knowledge Base/Notes/Lab/")

        counts = indexes._count_notes(notes, home_set=homes.load(vault), vault_root=vault)
        # `research-note` writes the `research` row; its child counts in a row of its own.
        assert counts["lab-note"] == 1
        assert counts["research"] == before["research"]
        # A child of `profile` is not served as a preference profile.
        profiles = note_types.Basis(vault, owner_local=True).keys(note_types.profile)
        assert "profile" in profiles
        assert "diet-profile" not in profiles


def test_a_used_promoted_type_takes_guidance_deprecation_and_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save that touches a promoted type writes only the vault's own row, never inherited ones."""
    import yaml
    from test_registry_remove import _save as _served_save
    from test_vocabulary_registries import _served

    from exomem import graph_sync, note_types

    vault, call = _served(tmp_path, monkeypatch)
    standup = {
        **MEETING_TYPE,
        "label": "Standup note",
        "description": "What the crew agreed at one standup.",
        "attributes": {"folder": "Notes/Standups"},
    }
    promoted = _served_save(
        call,
        "note-types",
        {"upsert": {"meeting-note": MEETING_TYPE, "standup-note": standup}},
        "meetings and standups are conclusions",
    )
    assert promoted["valid"]
    for note_type, title in (("meeting-note", "Quillwort sync"), ("standup-note", "Tide standup")):
        call(
            "create_note",
            {
                "note_type": note_type,
                "title": title,
                "status": "draft",
                "content": "## Observations\n\n- [agreement] The crew agreed the tide schedule.\n",
                "response_detail": "full",
            },
        )
    assert graph_sync.drain_active_rebuilds(timeout=60)

    guided = _served_save(
        call,
        "note-types",
        {"upsert": {"meeting-note": {"guidance": "Record the agreed outcome, not the minutes."}}},
        "say what a meeting page holds",
    )
    assert guided["valid"]
    deprecated = _served_save(
        call, "note-types", {"deprecate": {"standup-note": None}}, "standups fold into meetings"
    )
    assert deprecated["valid"]
    removed = _served_save(
        call, "note-types", {"remove": ["meeting-note"]}, "the owner undid the promotion"
    )
    # The type has a page, so the remove keeps it as deprecated instead of dropping it.
    assert removed["removal"]["meeting-note"]["action"] == "deprecated"

    rows = yaml.safe_load(note_types.overlay_path(vault).read_text(encoding="utf-8"))
    assert rows["entries"]["meeting-note"]["attributes"] == {"folder": "Notes/Meetings"}
    assert rows["entries"]["standup-note"]["attributes"] == {"folder": "Notes/Standups"}
    assert {key: row["status"] for key, row in rows["entries"].items()} == {
        "meeting-note": "deprecated",
        "standup-note": "deprecated",
    }
