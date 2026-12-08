"""Top-index writers use stored pages while their projections lag or disappear."""

from __future__ import annotations

import datetime as dt

import pytest
from test_vault_store_write_path import coordinator_url, served, stored, vault, writer  # noqa: F401

from evermatter import adopt, create_file, link, preserve
from evermatter import vault as vault_module
from evermatter.vault_store import read, write

pytestmark = pytest.mark.timeout(180)


@pytest.mark.parametrize("projection", ["stale", "deleted"])
def test_adoption_manifest_keeps_unprojected_recent_activity(served, writer, projection):  # noqa: F811
    """Saving a manifest must not overwrite activity that only the store holds."""
    rel = "Knowledge Base/index.md"
    path = served / rel
    earlier = "- 2026-01-01: Captured the harbour survey.\n"
    with read.snapshot(served) as view:
        current = view.page(rel).body.decode("utf-8")
    updated = current.replace("## Recent activity\n", "## Recent activity\n\n" + earlier)
    assert earlier in updated
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(rel, updated.encode("utf-8")),),
    ))
    assert earlier not in path.read_text(encoding="utf-8")
    if projection == "deleted":
        path.unlink()

    result = adopt.adopt(served, mode="save-manifest", today=dt.date(2026, 1, 2))

    with read.snapshot(served) as view:
        actual = view.page(rel).body.decode("utf-8")
        assert view.page(result["manifest"]["path"]) is not None
    assert earlier in actual
    assert "adoption manifest" in actual
    assert not any("index.md missing" in warning for warning in result["manifest"]["warnings"])


def test_preserve_updates_a_stored_top_index_without_a_projection(served):  # noqa: F811
    """Preserving evidence must not skip recent activity because its index file is absent."""
    rel = "Knowledge Base/index.md"
    (served / rel).unlink()

    result = preserve.preserve(
        served, scope="Survey", category="records", filename="tide.txt",
        content="High tide at noon.", today=dt.date(2026, 1, 2),
    )

    with read.snapshot(served) as view:
        assert result.path.removeprefix("Knowledge Base/") in view.page(rel).body.decode("utf-8")
    assert not any("index.md missing" in warning for warning in result.warnings)


@pytest.mark.parametrize("creation", ["entity", "note"])
def test_creation_records_activity_in_a_stored_top_index_without_a_projection(served, creation):  # noqa: F811
    """Creating a page must not skip recent activity because the index file is not projected yet."""
    rel = "Knowledge Base/index.md"
    with read.snapshot(served) as view:
        before = view.page(rel).body
    (served / rel).unlink()

    if creation == "entity":
        result = link.link(
            served, entity_type="organization", name="Harbour Survey Office",
            summary="An invented office for the activity check.", today=dt.date(2026, 1, 2),
        )
    else:
        result = create_file.create_file(
            served, path="Knowledge Base/Notes/Insights/tide-tables-drift.md",
            content="---\ntitle: Tide tables drift\ntype: insight\n---\n# Tide tables drift\n\n## Observations\n\n- [operating constraint] Re-read the tide tables each season #survey\n",
            today=dt.date(2026, 1, 2),
        )

    with read.snapshot(served) as view:
        assert view.page(rel).body != before
    assert not any("index.md missing" in warning for warning in result.warnings)


def test_adoption_manifest_refuses_a_top_index_changed_before_commit(served, writer, monkeypatch):  # noqa: F811
    """A commit between the manifest's read and its write must refuse, not be overwritten."""
    rel = "Knowledge Base/index.md"
    with read.snapshot(served) as view:
        current = view.page(rel).body.decode("utf-8")
    concurrent = current + "\n- 2026-01-02: Captured the estuary survey.\n"
    commit = adopt.batch_atomic_write

    def change_before_commit(writes, **kwargs):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(rel, concurrent.encode("utf-8")),),
        ))
        return commit(writes, **kwargs)

    monkeypatch.setattr(adopt, "batch_atomic_write", change_before_commit)

    with pytest.raises(vault_module.PathGuardError):
        adopt.adopt(served, mode="save-manifest", today=dt.date(2026, 1, 2))

    with read.snapshot(served) as view:
        assert view.page(rel).body.decode("utf-8") == concurrent


@pytest.mark.parametrize("backend", ["file", "store"])
def test_preserve_refuses_a_top_index_changed_before_commit(backend, request, monkeypatch):
    """A concurrent activity update must refuse preserve without publishing its evidence."""
    root = request.getfixturevalue("served" if backend == "store" else "vault")
    rel = "Knowledge Base/index.md"
    path = root / rel
    current, _guard = vault_module.read_guarded_text(root, path)
    concurrent = current + "\n- 2026-01-02: Captured the estuary survey.\n"
    commit = preserve.batch_atomic_write

    def change_before_commit(writes, **kwargs):
        if backend == "store":
            store_writer = request.getfixturevalue("writer")
            write.commit(store_writer, write.StoreChange(
                write.Origin.GOVERNED, "test",
                puts=(write.PagePut(rel, concurrent.encode("utf-8")),),
            ))
        else:
            path.write_text(concurrent, encoding="utf-8")
        return commit(writes, **kwargs)

    monkeypatch.setattr(preserve, "batch_atomic_write", change_before_commit)

    with pytest.raises(vault_module.ContentHashMismatchError):
        preserve.preserve(
            root, scope="Survey", category="records", filename="tide.txt",
            content="High tide at noon.", today=dt.date(2026, 1, 2),
        )

    assert vault_module.read_guarded_text(root, path)[0] == concurrent
    assert not read.holds_file(root, "Knowledge Base/Evidence/Survey/records/tide.txt.md")
    assert not (root / "Knowledge Base/Evidence/Survey/records/tide.txt").exists()


def test_adoption_manifest_refuses_a_stored_manifest_whose_projection_is_gone(served):  # noqa: F811
    """A second save to a named manifest must not overwrite the stored one while its file is absent."""
    first = adopt.adopt(
        served, mode="save-manifest", manifest_path="harbour-survey.md", today=dt.date(2026, 1, 2)
    )
    rel = first["manifest"]["path"]
    with read.snapshot(served) as view:
        saved = view.page(rel).body
    (served / rel).unlink(missing_ok=True)

    with pytest.raises(adopt.AdoptError) as refused:
        adopt.adopt(
            served, mode="save-manifest", manifest_path="harbour-survey.md", today=dt.date(2026, 1, 3)
        )

    assert refused.value.code == "MANIFEST_EXISTS"
    with read.snapshot(served) as view:
        assert view.page(rel).body == saved


def test_adoption_manifest_refuses_a_file_that_the_store_has_not_imported(served):  # noqa: F811
    """A person's file at the manifest path that the store has not adopted yet is not overwritten."""
    rel = adopt.managed_join(f"{adopt.ADOPTION_DIR}/delta-survey.md")
    target = served / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    own = "---\ntitle: My survey\n---\n# My survey\n"
    target.write_text(own, encoding="utf-8")

    with pytest.raises(adopt.AdoptError) as refused:
        adopt.adopt(served, mode="save-manifest", manifest_path="delta-survey.md", today=dt.date(2026, 1, 2))

    assert refused.value.code == "MANIFEST_EXISTS"
    assert target.read_text(encoding="utf-8") == own


def test_adoption_manifest_refuses_a_manifest_created_before_commit(served, writer, monkeypatch):  # noqa: F811
    """A manifest that another write creates between the existence check and the commit stays."""
    commit = adopt.batch_atomic_write
    rel = adopt.managed_join(f"{adopt.ADOPTION_DIR}/estuary-survey.md")
    raced = b"---\ntitle: Raced manifest\n---\n# Raced manifest\n"

    def create_before_commit(writes, **kwargs):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(rel, raced),),
        ))
        return commit(writes, **kwargs)

    monkeypatch.setattr(adopt, "batch_atomic_write", create_before_commit)

    with pytest.raises(adopt.AdoptError) as refused:
        adopt.adopt(
            served, mode="save-manifest", manifest_path="estuary-survey.md", today=dt.date(2026, 1, 2)
        )

    assert refused.value.code == "MANIFEST_EXISTS"
    with read.snapshot(served) as view:
        assert view.page(rel).body == raced


def test_an_artifact_page_backfill_keeps_a_stored_page_whose_projection_is_gone(served):  # noqa: F811
    """A backfill over a binary whose page the store holds answers 'already there', not a failure."""
    result = preserve.preserve(
        served, scope="Survey", category="records", filename="tide.txt",
        content="High tide at noon.", today=dt.date(2026, 1, 2),
    )
    rel = result.sidecar_path
    page = served / rel
    with read.snapshot(served) as view:
        saved = view.page(rel).body
    page.unlink(missing_ok=True)

    found, created = preserve.ensure_artifact_page(served, served / result.path)

    assert (found, created) == (page, False)
    with read.snapshot(served) as view:
        assert view.page(rel).body == saved
