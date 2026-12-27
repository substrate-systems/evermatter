"""In store mode no save, read or search decides from a folder on disk.

The Markdown files are a copy that the store writes. The same calls run on one stored vault in three disk
states: the files are written, the files and their folders are gone, and leftover folders and stray files stand
where the store has nothing. Each call must answer the same in all three.

`test_vault_store_read_surface` proves the registered reads with lost and damaged page files. This module adds the
saves, and the folders and files that only the disk has.
"""

# ruff: noqa: F811
from __future__ import annotations

import shutil

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    add,
    commands,
    entity_registry,
    entity_types,
    link,
    project_keys,
    vault_skills,
    working_set,
)
from evermatter import vault as vault_module
from evermatter.governance import egress
from evermatter.vault_store import directory, projector, read, write

KB = "Knowledge Base"
CLOCK = f"{KB}/Notes/Insights/Tide clock.md"
MOORING = f"{KB}/Notes/Insights/Harbour/Mooring.md"
LOG = f"{KB}/Notes/Harbour log.md"
ADA = f"{KB}/Entities/People/ada-harbour.md"
SKILL = f"{KB}/_Skills/tide-reading/SKILL.md"
INSIGHT = "---\ntitle: {0}\ntype: insight\nexomem_id: {1}\nstatus: active\n---\n# {0}\n\n{2}\n"
NEW = (
    "---\ntitle: {0}\ntype: insight\nstatus: active\n---\n# {0}\n\n{1}\n\n"
    "## Observations\n- [operating constraint] Keep the harbour light on #light\n\n"
    "## Relations\n- supports [[Knowledge Base/Notes/Insights/Tide clock]]\n"
)
PLAIN = "---\ntitle: Harbour log\ntype: note\n---\n# Harbour log\n\n{}\n"
PAGES = {
    CLOCK: INSIGHT.format("Tide clock", "11111111-1111-4111-8111-111111111111", "The clock follows the tide."),
    MOORING: INSIGHT.format("Mooring", "22222222-2222-4222-8222-222222222222", "A mooring is near [[Tide clock]]."),
    LOG: PLAIN.format("The saved text."),
    ADA: (
        "---\ntitle: Ada Harbour\ntype: entity\nentity_type: person\n"
        "exomem_id: 33333333-3333-4333-8333-333333333333\n---\n# Ada Harbour\n\nKeeps the harbour.\n"
    ),
    SKILL: "---\nname: tide-reading\ndescription: Read a tide table.\n---\n# Tide reading\n",
}
#: Folders and files that only the disk has: twins of stored folders, an empty folder and a page nobody saved.
LEFTOVER_FOLDERS = ("Notes/insights", "Notes/Insights/harbour", "Entities/people", "Notes/experiments")
STRAY = f"{KB}/Notes/Insights/Stray.md"
STRAY_ENTITY = f"{KB}/Entities/People/ben-quay.md"


@pytest.fixture(params=["written", "gone", "leftovers"])
def harbour(served, writer, request):
    """The stored vault in one disk state."""
    puts = tuple(write.PagePut(path, text.encode()) for path, text in PAGES.items())
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "seed", puts=puts))
    if request.param == "written":
        projector.Projector(served, run=lambda work: work(writer)).run_pass()
        assert (served / CLOCK).is_file()
        return served
    for path in PAGES:
        (served / path).unlink(missing_ok=True)
    for folder in ("Notes/Insights/Harbour", "Entities/People", "_Skills/tide-reading"):
        shutil.rmtree(served / KB / folder, ignore_errors=True)
    if request.param == "leftovers":
        for folder in LEFTOVER_FOLDERS:
            (served / KB / folder).mkdir(parents=True, exist_ok=True)
        for path in (STRAY, STRAY_ENTITY):
            (served / path).parent.mkdir(parents=True, exist_ok=True)
            (served / path).write_text(PLAIN.format("Nobody saved this."), encoding="utf-8")
    return served


def body(root, path):
    return rows(root, "SELECT body FROM store_pages WHERE path = ?", path)[0][0].decode()


def test_a_saved_page_takes_its_path(harbour):
    with pytest.raises(ValueError, match="FILE_EXISTS"):
        commands.op_create_file(harbour, path=LOG, content=PLAIN.format("Another text."))
    assert "The saved text." in body(harbour, LOG)


def test_a_file_that_no_page_owns_takes_no_path(harbour):
    commands.op_create_file(harbour, path=STRAY, content=NEW.format("Stray", "Saved on purpose."))
    assert "Saved on purpose." in body(harbour, STRAY)


def test_a_new_page_goes_to_the_folder_that_holds_pages(harbour):
    for asked, name in (("Harbour", "Red buoy"), ("harbour", "Green buoy")):
        saved = commands.op_create_file(
            harbour, path=f"{KB}/Notes/Insights/{asked}/{name}.md", content=NEW.format(name, "A buoy."),
        )
        assert saved["path"] == f"{KB}/Notes/Insights/Harbour/{name}.md"
        assert not [warning for warning in saved["warnings"] if "also exists as" in warning]


def test_the_name_of_a_saved_entity_is_taken(harbour):
    holder = harbour / ADA
    assert link._name_holder(harbour, ADA, holder) == "ada-harbour.md"
    twin = holder.with_name("Ada-Harbour.md")
    assert link._name_holder(harbour, ADA.replace("ada-harbour", "Ada-Harbour"), twin) == "ada-harbour.md"
    assert link._name_holder(harbour, STRAY_ENTITY, harbour / STRAY_ENTITY) is None


def test_a_saved_entity_is_known(harbour):
    assert [path for path in entity_registry._build_registry(harbour) if "/People/" in path] == [ADA]


def test_the_headers_of_a_folder_take_one_read(harbour, monkeypatch):
    """Defect: the entity types in use were found with one store read for each entity."""
    monkeypatch.setattr(read.StoreSnapshot, "page", lambda *_: pytest.fail("a page was read on its own"))
    monkeypatch.setattr(vault_module, "read_bytes_without_pinning", lambda *_: pytest.fail("a page was read on its own"))
    [(path, header)] = directory.page_headers(harbour, f"{KB}/Entities/People")
    assert (path, header["type"]) == (ADA, "entity")
    assert entity_types.observed_extension_ids(harbour) == frozenset()


def test_an_earlier_revision_that_is_saved_can_be_superseded(harbour):
    folder = harbour / f"{KB}/Notes/Insights"
    assert add._supersede_targets(harbour, folder, [(CLOCK, "hash")]) == ((harbour / CLOCK, "hash"),)
    with pytest.raises(add.AddError):
        add._supersede_targets(harbour, folder, [(STRAY, "hash")])


def test_a_new_project_reuses_the_spelling_of_a_stored_folder(harbour):
    names = project_keys.child_folder_names(harbour, harbour / f"{KB}/Notes/Insights", ["harbour"])
    assert [name for name in names if name.casefold() == "harbour"] == ["Harbour"]


def test_a_reference_points_at_the_saved_page(harbour):
    assert egress._resolve_reference_targets(harbour, ["Notes/Insights/Tide clock"]) == {CLOCK}


def test_recall_keeps_what_was_meant_when_a_saved_page_proves_it(harbour):
    for path, status in ((CLOCK, "resolved"), (STRAY, "unavailable")):
        meant = working_set.IntentResolution(status="resolved", witnesses=[{"path": path}])
        egress.guard_working_set(harbour, {}, egress.AnnotatedHits(hits=[]), intent_resolution=meant)
        assert (path, meant.status) == (path, status)


def test_a_reference_file_of_a_saved_skill_belongs_to_it(harbour):
    assert vault_skills.in_skill_folder(harbour, SKILL.replace("SKILL.md", "references/tables.md"))
    assert not vault_skills.in_skill_folder(harbour, MOORING)


def test_a_deleted_page_and_folder_are_in_the_trash_list(harbour):
    commands.op_delete(harbour, path=LOG, confirm=True)
    commands.op_delete(harbour, path=f"{KB}/Notes/Insights/Harbour", confirm=True, recursive=True, force_orphan=True)
    trash = commands.op_list_trash(harbour)
    assert sorted((entry["original_path"], entry["kind"]) for entry in trash["entries"]) == [
        (LOG, "file"), (f"{KB}/Notes/Insights/Harbour", "directory"),
    ]
    assert trash["orphan_sidecars"] == trash["orphan_files"] == []
