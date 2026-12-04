"""The CLI commands that serve a store-mode vault run on one that `store-mode migrate` moved.

Each case starts from the migration suite's vault, which the real migration route put in store mode, and
runs the command through the CLI dispatcher. A command that serves the store changes no Markdown or schema
file itself: the store holds those pages and its projector writes their files.
"""

from __future__ import annotations

import json
import zipfile

import pytest
import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_availability import _entry_arguments
from test_vault_store_migration import OPERATOR, OPERATOR_SECRET, vault  # noqa: F401
from test_vault_store_write_path import store_rows, tree

from exomem import __main__ as cli
from exomem import init as init_module
from exomem.collection_store import connection
from exomem.collection_store.writer import CollectionWriter
from exomem.vault_store import cli_fence, ownership, write

# The migration suite's store-mode vault, re-exported by assignment: a test that takes it is then no redefinition.
stored = read_write.stored

PROJECT_KEYS = "Knowledge Base/_Schema/project-keys.yaml"
KEYS_BODY = b"projects:\n  only-in-the-store:\n    path: Projects/Only\n"


def run(capsys, *argv):
    capsys.readouterr()  # the fixture's migration prints its report; this call hears only its own command
    status = cli._dispatch_main(list(argv))
    heard = capsys.readouterr()
    return status, heard.out, heard.err


def commit_pages(root, pages):
    """Commit pages to the store alone, as a served write does before its projector writes the files."""
    change = write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, body) for rel, body in pages.items())
    )
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), change)


def stored_pages(root):
    return store_rows(root, "SELECT path, body FROM store_pages ORDER BY path")


def changed_files(before, root):
    after = tree(root)
    return {path.relative_to(root).as_posix() for path in after if before.get(path) != after[path]} | {
        path.relative_to(root).as_posix() for path in before if path not in after
    }


def test_reclaim_schema_removes_the_stored_legacy_copy_and_leaves_the_files_to_the_projector(
    stored, monkeypatch, capsys
):
    """Defect: the fence keeps the owner of a store-mode vault from reclaiming the superseded schema copy,
    or the command unlinks a file that the store still holds."""
    source = next(iter(init_module.shipped_schema_sources()))
    relative = source.relative_to(init_module._SCAFFOLD).as_posix().split("/", 1)[1]
    legacy = f"Knowledge Base/_Schema/{relative}"
    deployed = init_module.shipped_schema_target(stored) / relative
    deployed.parent.mkdir(parents=True, exist_ok=True)
    deployed.write_bytes(source.read_bytes())
    (stored / legacy).parent.mkdir(parents=True, exist_ok=True)
    (stored / legacy).write_bytes(source.read_bytes())
    commit_pages(stored, {legacy: source.read_bytes()})
    before = tree(stored)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)

    status, out, err = run(capsys, "reclaim-schema", "--vault", str(stored), "--apply")

    assert status == 0, err
    assert relative in out
    assert store_rows(stored, "SELECT 1 FROM store_pages WHERE path = ?", legacy) == []
    assert tree(stored) == before


def test_import_stages_outside_the_folder_that_the_store_owns(stored, tmp_path, capsys):
    """Defect: an import into a store-mode vault writes a file where the store holds the pages, or the fence
    refuses the staging that touches no page."""
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.txt").write_text("hello\n")
    before = tree(stored)
    pages = stored_pages(stored)

    status, out, err = run(capsys, "import", str(folder), "--vault", str(stored))

    assert status == 0, err
    assert json.loads(out)["staged"] == {"files": 1, "bytes": 6}
    changed = changed_files(before, stored)
    assert len(changed) == 1
    assert all(ownership.classify(rel) is ownership.Ownership.NONE for rel in changed)
    assert stored_pages(stored) == pages


def test_personalize_writes_only_the_access_file_that_the_vault_keeps_on_disk(stored, capsys):
    """Defect: personalize rewrites a page that the store owns, or cannot scan the sibling folders of a
    store-mode vault."""
    sibling = stored / "Reference"
    sibling.mkdir()
    (sibling / "handbook.md").write_text("# Handbook\n")
    before = tree(stored)
    pages = stored_pages(stored)

    status, out, err = run(capsys, "personalize", "--vault", str(stored), "--yes")

    assert status == 0, err
    assert "wrote 1 readonly" in out
    access = "Knowledge Base/_access.yaml"
    assert changed_files(before, stored) == {access}
    assert ownership.classify(access) is ownership.Ownership.BINARY
    assert "Reference" in (stored / access).read_text()
    assert stored_pages(stored) == pages


def test_package_skills_reads_the_project_keys_from_the_store_and_writes_outside_its_pages(
    stored, capsys
):
    """Defect: a personalized archive carries the registry that the file holds, behind the store's page that
    the service serves."""
    commit_pages(stored, {PROJECT_KEYS: KEYS_BODY})
    assert (stored / PROJECT_KEYS).read_bytes() != KEYS_BODY, "the file is behind the store's page"
    out_dir = stored / "skills-out"

    status, out, err = run(capsys, "package-skills", "--vault", str(stored), "--out", str(out_dir))

    assert status == 0, err
    with zipfile.ZipFile(out_dir / "evermatter.zip") as archive:
        assert archive.read("project-keys.yaml") == KEYS_BODY


@pytest.mark.parametrize(
    "out_dir",
    [None, "Knowledge Base/_Schema/private-skills"],
    ids=["default folder", "folder the store owns"],
)
def test_package_skills_refuses_an_output_folder_that_the_store_owns_and_names_the_flag(
    stored, capsys, out_dir
):
    """Defect: an archive lands as a file in the store's page namespace, which the importer then takes for
    an outside edit of a page."""
    before = tree(stored)
    argv = ["package-skills", "--vault", str(stored)]
    if out_dir is not None:
        argv += ["--out", str(stored / out_dir)]

    status, out, err = run(capsys, *argv)

    assert status == 1
    assert "--out" in err
    assert "Traceback" not in err
    assert tree(stored) == before


def test_relations_census_counts_the_pages_that_only_the_store_holds(stored, capsys):
    """Defect: the census answers from a file-mode sidecar that store mode does not maintain, so a page
    committed to the store never shows in its counts."""
    def census():
        status, out, err = run(capsys, "relations", "census", "--vault", str(stored), "--json")
        assert status == 0, err
        report = json.loads(out)
        assert report["available"] is True, report
        assert report["served_by"] == "local-snapshot"
        return report["cohort"]

    first = census()
    commit_pages(
        stored,
        {
            "Knowledge Base/Notes/Gamma.md": (
                b"---\ntitle: Gamma\ntype: insight\nstatus: active\n---\n# Gamma\n\nOnly the store holds this page.\n"
            )
        },
    )
    assert not (stored / "Knowledge Base/Notes/Gamma.md").exists()

    second = census()

    assert second["eligible_pages"] == first["eligible_pages"] + 1


def test_collections_migrate_answers_on_a_store_mode_vault_and_changes_no_page(
    stored, monkeypatch, capsys
):
    """Defect: the preview or the apply of the collection migration fails on a store-mode vault or rewrites
    a page that the store owns, which only a step that swaps the live store may put at risk."""
    before = tree(stored)
    pages = stored_pages(stored)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)

    preview = run(capsys, "collections", "migrate", "--dry-run", "--vault", str(stored))
    applied = run(capsys, "collections", "migrate", "--vault", str(stored), "--apply")

    assert preview[0] == 0, preview[2]
    assert applied[0] == 0, applied[2]
    assert stored_pages(stored) == pages
    pages_changed = {
        rel
        for rel in changed_files(before, stored)
        if ownership.classify(rel) is ownership.Ownership.PAGE
    }
    assert pages_changed == set()


def test_each_retired_command_refuses_a_migrated_vault_with_its_remedy_and_writes_nothing(
    stored, monkeypatch, tmp_path, capsys
):
    """Defect: a retired command runs on the store-mode vault anyway, or its refusal names no way forward."""
    monkeypatch.delenv("EXOMEM_DISABLE_EMBEDDINGS", raising=False)  # `warm` skips the vault it has no model for
    retired = [name for name, declared in cli_fence.ACCESS.items() if declared.access is cli_fence.VaultAccess.RETIRED]
    assert retired
    before = tree(stored)

    for name in retired:
        scratch = tmp_path / name.replace(" ", "-")
        scratch.mkdir()
        status, out, err = run(capsys, *_entry_arguments(name, stored, scratch))
        heard = out + err

        assert status != 0, name
        assert cli_fence.REFUSED in heard, name
        assert cli_fence.ACCESS[name].remedy in heard, name
        assert tree(stored) == before, name
