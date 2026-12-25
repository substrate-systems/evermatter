"""The acceptance story for domain packs, run through the grouped command over a temporary vault with an enrolled store.

A person installs the reading-list pack, edits its skill, upgrades it, switches it off and on, and shares it. Each step
calls `manage_packs` as an agent's request reaches it; the narrower tests hold the cases of each operation.
"""

from __future__ import annotations

import zipfile

import pytest
from domain_pack_support import files_of, settled, zipped  # noqa: F401
from test_collection_store_service import OWNER
from test_collection_store_service import call as store_call
from test_collection_store_service import service as service  # noqa: F401
from test_domain_packs_install import SKILL_PAGE, front_of, listed, manifest_of
from test_domain_packs_surface import call, finished, leaf
from test_domain_packs_upgrade import collection_text, with_shelf_skill
from test_skills_context import _activate, _names, _refresh

from evermatter import capture_method
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs import switch
from evermatter.governance.principal import request_scope

# One test runs every operation under a real service, so it takes longer than the suite's 60 second default.
pytestmark = pytest.mark.timeout(900)

SHELF_PAGE = "Knowledge Base/Skills/shelf-review/SKILL.md"
EXPORTED_ZIP = "Knowledge Base/_Packs/exports/reading-copy-1.0.0.zip"


def test_a_pack_is_installed_edited_upgraded_switched_off_and_on_and_exported(service):  # noqa: F811
    def stored(files, name):
        target = service.root / f"Knowledge Base/Evidence/packs/{name}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zipped(files))
        return {"zip": f"Knowledge Base/Evidence/packs/{name}.zip"}

    def collection_id(title):
        return next(item["collection_id"] for item in listed(service) if item["title"] == title)

    def catalogue():
        _refresh(service.root)
        return _names(_activate(service.root)["skills"])

    def method_served():
        with request_scope(OWNER):
            return capture_method.resolve(service.root, manifest_of(service, collection_id("Reading sessions"))[0].capture_method) is not None

    # Install: the plan is previewed, then confirmed by its plan_id.
    first = stored(files_of("v1"), "reading-1.0.0")
    plan_id = leaf(call(service, action="preview", source=first))["plan_id"]
    installed = finished(lambda: leaf(call(service, action="install", source=first, plan_id=plan_id)))
    assert installed["outcome"].startswith("Installed Reading list 1.0.0")
    store_call(service.root, "record_memory", action="append", collection=collection_id("Books"),
               item={"book_key": "dune", "title": "Dune"}, why="a row of the person's own")

    # The person edits the skill, then upgrades to a version that changes the same step, a view, and adds a skill.
    page = service.root / SKILL_PAGE
    page.write_text(page.read_text().replace("Tell the user the one row you wrote.", "Say nothing."))
    second = stored(with_shelf_skill(files_of("v2")), "reading-1.1.0")
    upgrade_id = leaf(call(service, action="preview", source=second))["plan_id"]
    upgraded = finished(lambda: leaf(call(service, action="upgrade", source=second, plan_id=upgrade_id)))
    assert upgraded["held"] == ["reading"]
    assert "Say nothing." in page.read_text() and "total pages read" not in page.read_text()
    assert "long-sittings" in collection_text(service, "Reading sessions")
    assert (service.root / SHELF_PAGE).is_file()

    # Disable: both skills leave the catalogue and capture routing, and every row stays readable.
    finished(lambda: leaf(call(service, action="disable", pack="reading-list")))
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    assert front_of(service.root, SHELF_PAGE)["status"] == switch.off_status()
    assert not {"reading", "shelf-review"} & set(catalogue()) and not method_served()
    rows = store_call(service.root, "record_memory", action="query", collection=collection_id("Books"))["rows"]
    assert [row["title"] for row in rows] == ["Dune"]

    # Enable: both come back, and the person's edit is still in the skill.
    finished(lambda: leaf(call(service, action="enable", pack="reading-list")))
    assert pack_record.read(service.root, "reading-list").entry.state == "installed"
    assert {"reading", "shelf-review"} <= set(catalogue()) and method_served()
    assert "Say nothing." in page.read_text()

    # Export: the check lists what a person must read first, and the zip carries no row.
    selection = {
        "version": "1.0.0", "title": "Reading list", "description": "Track the books you read.",
        "collections": [{"ref": f"Knowledge Base/Records/Reading/{folder}/_collection.md", "id": part}
                        for part, folder in (("books", "Books"), ("sessions", "Sessions"), ("opinions", "Opinions"))],
        "skills": [{"ref": SKILL_PAGE, "id": "reading"}], "vocabulary": {"relations": ["vault.reading_note"]},
    }
    waiting = leaf(call(service, action="export", pack="reading-copy", selection=selection))
    assert not waiting["written"] and {item["kind"] for item in waiting["listed"]} >= {"view_literal", "owner_unchecked"}
    written = leaf(call(service, action="export", pack="reading-copy", selection=selection, accept=[item["id"] for item in waiting["listed"]]))
    assert written["written"] and written["path"] == EXPORTED_ZIP
    with zipfile.ZipFile(service.root / EXPORTED_ZIP) as archive:
        text = b"".join(archive.read(name) for name in archive.namelist()).decode()
    assert "Dune" not in text and "storage:" not in text
