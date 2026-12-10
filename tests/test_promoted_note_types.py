"""Promoted note types in the typed writer (`promote-vocabulary-with-domain-registers`, slice 1).

An owner promotes `meeting-note` under `insight` with folder `Notes/Meetings`.
The typed writer files its page there with the parent's compiled behaviour, the
notes index counts the folder, and a restore removes the type while the page
keeps its bytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import commands, homes, indexes

MEETING_PAGE = "Knowledge Base/Notes/Meetings/quillwort-sync.md"
NOTES_INDEX = "Knowledge Base/Notes/index.md"
MEETING_TYPE = {
    "label": "Meeting note",
    "description": "The agreed outcome of one meeting.",
    "parent": "insight",
    "attributes": {"folder": "Notes/Meetings"},
}


def _save(vault: Path, delta: dict, why: str) -> dict:
    from evermatter.governance.principal import library_scope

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
    from evermatter import audit

    return {
        finding.path
        for finding in audit.audit(vault, categories=["frontmatter_compliance"]).findings
        if (finding.meta or {}).get("code") == "unregistered_note_type"
    }


def test_a_promoted_type_writes_counts_and_restores(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import library_scope

    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    with library_scope():
        from evermatter import claims

        claim_identity = claims.claim_identity(vault)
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
        assert claims.claim_identity(vault) != claim_identity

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
        assert claims.claim_identity(vault) == claim_identity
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
    from evermatter import note_types
    from evermatter.governance.principal import library_scope
    from evermatter.vocabulary import registry

    notes = vault / "Knowledge Base" / "Notes"
    lab_note = {
        "label": "Lab note",
        "description": "One bench run and its result.",
        "parent": "research-note",
        "attributes": {"folder": "Notes/Lab"},
    }
    with library_scope():
        before = indexes._count_notes(notes, home_set=homes.load(vault), vault_root=vault)
        # A vault type's row is its own key, so it can never take over a shipped row's count.
        with pytest.raises(registry.RegistryError, match="does not take: index_row"):
            _save(
                vault,
                {
                    "upsert": {
                        "lab-note": {
                            **lab_note,
                            "attributes": {"folder": "Notes/Lab", "index_row": "research"},
                        }
                    }
                },
                "count bench runs with research",
            )
        saved = _save(
            vault,
            {
                "upsert": {
                    "lab-note": lab_note,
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
        for title in ("Bench run", "Second bench run"):
            written = commands.op_remember(
                vault,
                title=title,
                note_type="lab-note",
                project="project-alpha",
                content="## Observations\n\n- [finding] The bench run held its temperature.\n",
                status="draft",
            )
            assert written["path"].startswith("Knowledge Base/Notes/Lab/")

        counts = indexes._count_notes(notes, home_set=homes.load(vault), vault_root=vault)
        # `research-note` writes the `research` row; its child counts in a row of its own.
        assert counts["lab-note"] == 2
        assert counts["research"] == before["research"]
        # A child of `profile` is not served as a preference profile.
        profiles = note_types.Basis(vault, owner_local=True).keys(note_types.profile)
        assert "profile" in profiles
        assert "diet-profile" not in profiles


def test_a_graph_build_and_a_filtered_search_load_the_overlay_a_fixed_number_of_times(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each build or search loads the note-type overlay a fixed number of times, not once per page.

    Four times as many pages of a vault type never take more overlay loads.
    """
    from evermatter import epistemic_graph, note_types
    from evermatter import find as find_module
    from evermatter.governance.principal import library_scope

    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    loads: list[Path | None] = []
    load = note_types.Basis._load

    def counted_load(basis: note_types.Basis) -> None:
        loads.append(basis.root)
        load(basis)

    monkeypatch.setattr(note_types.Basis, "_load", counted_load)
    meetings = vault / "Knowledge Base" / "Notes" / "Meetings"

    def loads_over(pages: int) -> tuple[int, int, int]:
        meetings.mkdir(parents=True, exist_ok=True)
        for n in range(pages):
            (meetings / f"bench-sync-{n}.md").write_text(
                f"---\ntype: meeting-note\nproject: project-alpha\nupdated: 2026-11-0{n + 1}\n---\n"
                f"# Bench sync {n}\n\nThe team agreed to keep the bench rig at temperature.\n",
                encoding="utf-8",
            )
        counts = []
        loads.clear()
        report = epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        counts.append(len(loads))
        assert report["indexed_files"] >= pages
        search = {"query": "bench rig", "mode": "keyword", "graph": False, "limit": 50}
        loads.clear()
        by_kind = find_module.find(vault, file_types=["note"], **search)
        counts.append(len(loads))
        loads.clear()
        by_type = find_module.find(vault, filters={"page.type": {"$in": ["meeting-note"]}}, **search)
        counts.append(len(loads))
        assert sum(hit.type == "meeting-note" for hit in by_kind) == pages
        assert sum(hit.type == "meeting-note" for hit in by_type) == pages
        return counts[0], counts[1], counts[2]

    with library_scope():
        saved = _save(vault, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings get a folder")
        assert saved["valid"] and saved["saved"]
        loads_over(1)  # A first build and search fill the caches that later ones reuse.
        two = loads_over(2)
        eight = loads_over(8)
    assert all(more <= fewer for more, fewer in zip(eight, two, strict=True)), (two, eight)


def test_a_used_promoted_type_takes_guidance_deprecation_and_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save that touches a promoted type writes only the vault's own row, never inherited ones."""
    import yaml
    from test_registry_remove import _save as _served_save
    from test_vocabulary_registries import _served

    from evermatter import graph_sync, note_types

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


@pytest.mark.parametrize(
    ("deprecation", "instead"),
    [
        ({"standup-note": None}, "'insight', its parent type"),
        ({"standup-note": "meeting-note"}, "'meeting-note', its replacement"),
    ],
)
def test_a_deprecated_type_refuses_a_new_page_and_names_what_to_write(
    vault: Path, deprecation: dict, instead: str
) -> None:
    from evermatter.governance.principal import library_scope

    notes = vault / "Knowledge Base" / "Notes"
    standup = {
        "label": "Standup note",
        "description": "What the crew agreed at one standup.",
        "parent": "insight",
        "attributes": {"folder": "Notes/Standups"},
    }
    with library_scope():
        saved = _save(
            vault,
            {"upsert": {"meeting-note": MEETING_TYPE, "standup-note": standup}},
            "meetings and standups are conclusions",
        )
        assert saved["valid"] and saved["saved"]
        written = commands.op_remember(
            vault,
            title="Tide standup",
            note_type="standup-note",
            project="project-alpha",
            content="## Observations\n\n- [agreement] The crew agreed the tide schedule.\n",
            status="draft",
        )
        assert written["path"].startswith("Knowledge Base/Notes/Standups/")

        deprecated = _save(vault, {"deprecate": deprecation}, "standups fold into meetings")
        assert deprecated["valid"] and deprecated["saved"]
        with pytest.raises(Exception, match=f"deprecated. Write new pages as {instead}"):
            commands.op_remember(
                vault,
                title="Second tide standup",
                note_type="standup-note",
                project="project-alpha",
                content="## Observations\n\n- [agreement] The crew moved the tide schedule.\n",
                status="draft",
            )

        # The page written before the deprecation keeps its type and its row in the notes index.
        assert (vault / written["path"]).exists()
        counts = indexes._count_notes(notes, home_set=homes.load(vault), vault_root=vault)
        assert counts["standup-note"] == 1
