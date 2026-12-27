"""A removal against the service's own threads (OpenSpec remove-saved-source, D4 and D5).

A job that began before the removal brings nothing of the Source back, and the service finishes the work by itself.
`test_vault_store_removal.py` has the saves and the importer, and `test_vault_store_removal_work.py` has each step.
"""

from __future__ import annotations

import datetime
import threading
import time

import pytest
from test_adoption_consume import PDF
from test_import_filing import (  # noqa: F401 - the folder fixture keeps the journal out of the user's state
    _owner,
    _private_journal_folder,
    _stage,
)
from test_link_acquisition import ARTICLE, origin  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_media_store import selected_store  # noqa: F401
from test_server_runtime import _quiet_starters
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_removal import sha, store_rows
from test_vault_store_removal_replicas import PICTURE, copied, remove  # noqa: F401
from test_vault_store_served import call as served_call
from test_vault_store_served import service, worker_writes  # noqa: F401

from evermatter import import_filing, link_acquisition, media_store, readiness, server_runtime
from evermatter.vault_store import importer, projector, read, removal


def test_a_restore_that_runs_during_the_removal_does_not_put_the_original_back(copied):  # noqa: F811
    """Defect: the copy downloads while the owner removes the Source, and its last step publishes the bytes."""
    root, original = copied.root, copied.root / PICTURE
    assert media_store.evict(root, original)
    removed = []

    def remove_during_the_download(_size):
        if not removed:
            removed.append(remove(root, PICTURE))

    try:
        media_store.hydrate_evicted(root, original, progress=remove_during_the_download)
    except media_store.MediaStoreError as error:
        assert error.code == "MEDIA_ORIGINAL_CHANGED"
    assert removed
    assert not original.exists()
    assert [path for path in root.rglob("*") if path.is_file() and path.read_bytes().endswith(b"harbour picture")] == []


def add_page(root, address):
    page = "Knowledge Base/Sources/Articles/tides.md"
    (root / page).parent.mkdir(parents=True, exist_ok=True)
    (root / page).write_text(f"---\ntitle: Tides\ntype: source\nurl: {address}\n---\n# Tides\n")
    importer.Importer(root).import_paths([page])
    return removal.Confirmed(
        reference="evermatter://memory/3f6f4e0a-3a39-4f5e-9f3e-5b2f3f0f9c12",
        pages={page: sha(read.owned_bytes(root, page))}, addresses=(address,) if address else ())


def test_a_link_job_from_before_the_removal_fetches_nothing(service, stored, origin):  # noqa: F811
    """Defect: a job that waited for its lane downloads the page that the owner removed, and only then is refused."""
    origin.serve("/tides", ARTICLE)
    address = origin.url("/tides")
    saved = add_page(stored, address)
    acquirer = link_acquisition.Acquirer(stored)
    before = job(acquirer, address)
    removal.remove(stored, saved)

    assert before.run()["outcome"] == link_acquisition.FAILED
    assert origin.requests == []
    acquirer.stop(timeout=5)


def job(acquirer, address):
    return link_acquisition._Job(acquirer, {
        "id": "link-1", "principal": _owner(), "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "request": {"given": address, "canonical": address, "fetch": address, "raw": False, "source_kind": None},
    })


@pytest.mark.parametrize("name, raw", [("paper.pdf", PDF), ("a.md", b"# A\n\nThe marigold gauge reads low.\n")])
@pytest.mark.parametrize("caller", ["agent", "background"])
def test_an_import_from_before_the_removal_does_not_file_the_source_again(service, stored, name, raw, caller):  # noqa: F811
    """Defect: the files wait in a stage while the owner removes the Source, and the import saves them again. Its
    commit holds no record of the original, so only the page names the original's bytes."""
    filer = import_filing.Filer(stored)
    first, second = (_stage(stored, files={name: raw}) for _ in range(2))
    assert filer.register(first, principal=_owner(), surface=None)
    drive(filer, first)
    pages = "SELECT path FROM store_pages WHERE path LIKE 'Knowledge Base/Sources/Imported/%'"
    [(page,)] = store_rows(stored, pages)
    original = page.removesuffix(".md")
    kept = (stored / original).exists()
    if kept:
        importer.Importer(stored).import_paths([original])  # the importer records the file that a filing wrote
    assert filer.register(second, principal=_owner(), surface=None)

    removal.remove(stored, removal.Confirmed(
        reference="evermatter://memory/3f6f4e0a-3a39-4f5e-9f3e-5b2f3f0f9c13",
        pages={page: sha(read.owned_bytes(stored, page))}, originals={original: sha(raw)} if kept else {}))
    if caller == "agent":
        reply = file_as_agent(stored, second)
        assert "The owner removed this file's content." in reply["summary"]
        progress = reply["progress"]
    else:
        drive(filer, second)
        progress = import_filing.read_view(stored, second)["progress"]

    assert store_rows(stored, pages) == []
    assert (progress["filed"], progress["failed"]) == (0, 1)
    projector.Projector(stored).run_pass()
    assert [file.name for file in (stored / page).parent.glob("*") if file.name != "index.md"] == []

    fresh = _stage(stored, files={name: raw}, filing=None)
    assert file_as_agent(stored, fresh)["progress"]["filed"] == 1
    assert len(store_rows(stored, pages)) == 1


def test_an_ordinary_folder_import_from_before_the_removal_does_not_file_the_source_again(service, stored):  # noqa: F811
    """Defect: the check read only imports in the staging area, so a run on another folder saved the Source again."""
    raw = b"An invented harbour log, kept in an ordinary folder.\n"
    filer, first = import_filing.Filer(stored), _stage(stored, files={"log.txt": raw})
    assert filer.register(first, principal=_owner(), surface=None)
    drive(filer, first)
    pages = "SELECT path FROM store_pages WHERE path LIKE 'Knowledge Base/Sources/Imported/%'"
    [(page,)] = store_rows(stored, pages)
    folder = stored / "Old Notes"
    folder.mkdir()
    (folder / "log.txt").write_bytes(raw)

    def studio(action, **arguments):
        return served_call(stored, "adoption_studio", action=action, **arguments)

    def apply(run_id):
        studio("select", run_id=run_id, include=["Old Notes"])
        planned = studio("plan", run_id=run_id)
        studio("apply", run_id=run_id, plan_id=planned["plan"]["plan_id"])

    old = studio("start", path="Old Notes")["run_id"]
    removal.remove(stored, removal.Confirmed(
        reference="evermatter://memory/3f6f4e0a-3a39-4f5e-9f3e-5b2f3f0f9c14",
        pages={page: sha(read.owned_bytes(stored, page))}))
    apply(old)
    assert store_rows(stored, pages) == []

    apply(studio("start", path="Old Notes")["run_id"])
    assert len(store_rows(stored, pages)) == 1


def file_as_agent(root, import_id):
    for _ in range(40):
        reply = served_call(root, "adoption_studio", action="file", path=f"_Imports/{import_id}")
        if reply["filing"] != "working":
            return reply
    raise AssertionError("filing did not settle")


def drive(filer, import_id):
    for _ in range(12):
        if filer.run_once(import_id) is None:
            return


def test_the_service_finishes_the_removal_that_a_stop_left(service, stored, monkeypatch):  # noqa: F811
    """Defect: nothing starts the worker, or the runtime forgets it at shutdown. The removal then stays open after each
    start, and the Source's words stay in the indexes."""
    removal.remove(stored, add_page(stored, "https://example.org/tides"))
    _quiet_starters(monkeypatch, [])
    activation = server_runtime.LocalRuntimeActivation(stored)
    deadline = time.monotonic() + 90
    try:
        activation.start()
        while state_of(stored) != removal.REMOVED and time.monotonic() < deadline:
            time.sleep(0.2)
        assert state_of(stored) == removal.REMOVED
    finally:
        activation._stop_background_workers()
        readiness.reset()
    assert not [thread for thread in threading.enumerate() if thread.name == "evermatter-source-removal"]


def state_of(root):
    with removal.reader(root) as conn:
        return removal.markers(conn)[-1].state
