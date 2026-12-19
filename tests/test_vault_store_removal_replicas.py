"""The removal of a Source deletes the copies of its original in media stores (OpenSpec remove-saved-source, D4).

Each case runs the service's own store thread over a store-mode vault, with the real offload and replicate code, two
filesystem stores and the real `age`. The data is invented.
"""

from __future__ import annotations

import shutil
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_media_replicas import _declare, _objects, _replicate_all
from test_media_store import _offload, selected_store  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_removal import sha
from test_vault_store_served import service, worker_writes  # noqa: F401

from evermatter import media_bindings, media_jobs, media_store
from evermatter.vault_store import (
    importer,
    projector,
    read,
    removal,
    removal_replicas,
    removal_work,
)

PICTURE = "Knowledge Base/Evidence/Test/harbour.png"
TWIN = "Knowledge Base/Evidence/Test/harbour-twin.png"
BYTES = b"\x89PNG\r\n\x1a\n invented harbour picture"
MIRROR = "mirror"


@pytest.fixture
def copied(stored, service, selected_store, tmp_path):  # noqa: F811
    """A picture with one copy in the store that serves eviction and one in a mirror."""
    def file(rel):
        (stored / rel).parent.mkdir(parents=True, exist_ok=True)
        (stored / rel).write_bytes(BYTES)
        importer.Importer(stored).import_paths([rel])
        assert media_bindings.recover(stored)
        assert _offload(stored, stored / rel) is not None
        projector.Projector(stored).run_pass()  # the scan for originals without a copy reads the companion's file

    file(PICTURE)
    _declare(stored, selected_store, tmp_path / MIRROR)
    progress = _replicate_all(stored)
    first, mirror = tmp_path / "objects", tmp_path / MIRROR
    assert _objects(first) and _objects(mirror), progress
    return SimpleNamespace(root=stored, first=first, mirror=mirror, file=file)


def remove(root, *rels):
    pages = {f"{rel}.md": sha(read.owned_bytes(root, f"{rel}.md")) for rel in rels}
    return removal.remove(root, removal.Confirmed(
        reference="evermatter://memory/3f6f4e0a-3a39-4f5e-9f3e-5b2f3f0f9c11", pages=pages,
        originals=dict.fromkeys(rels, sha(BYTES)),
    ))


def finish(root, *, passes=6):
    """Passes of the worker on its own thread's route to the store, with the projector at work in between."""
    worker = removal_work.Worker(root)
    for _ in range(passes):
        projector.Projector(root).run_pass()
        if not worker.run_pass(retry_now=True):
            break
    with removal.reader(root) as conn:
        return removal.markers(conn)[-1]


def rows_of(root, *rels):
    """What the media ledger still holds about an original."""
    with closing(media_jobs.MediaJobStore(root)._connect()) as conn:
        return [(table, *row) for table in ("media_replicas", "media_replica_queue", "media_protections", "jobs")
                for rel in rels for row in conn.execute(f"SELECT binary_rel FROM {table} WHERE binary_rel = ?", (rel,))]


def test_each_copy_goes_with_its_rows(copied):
    """Defect: the copies in media stores outlive the Source, and the next replica check finds an object that no page
    names."""
    remove(copied.root, PICTURE)

    marker = finish(copied.root)

    assert marker.state == removal.REMOVED, marker.work
    assert _objects(copied.first) == _objects(copied.mirror) == []
    assert rows_of(copied.root, PICTURE) == []
    assert marker.work["kept"] == []


def test_a_copy_stays_while_another_source_lists_it(copied):
    """Defect: two Sources with equal bytes share one copy in a store, and the removal of the first takes it from the
    second. Or the first one's own copy in another store counts as shared too, and no later removal finds it."""
    copied.file(TWIN)
    _replicate_all(copied.root)
    [shared], own = _objects(copied.first), _objects(copied.mirror)
    assert len(own) == 2

    remove(copied.root, PICTURE)
    assert finish(copied.root).state == removal.REMOVED
    assert _objects(copied.first) == [shared]
    [left] = _objects(copied.mirror)
    assert left in own
    for copy in (shared, left):
        assert copy.parent.name.encode() in read.owned_bytes(copied.root, f"{TWIN}.md")
    assert media_store.original_state(copied.root, TWIN).state == "cached"

    remove(copied.root, TWIN)
    assert finish(copied.root).state == removal.REMOVED
    assert _objects(copied.first) == _objects(copied.mirror) == []


def test_a_store_that_is_away_holds_up_nothing_else_and_gets_its_turn(copied, tmp_path):
    """Defect: a disk that is not mounted reads as an empty store, so its copy counts as deleted. Or its wait keeps the
    removed Source's names on the list of work."""
    away = tmp_path / "unplugged"
    copied.mirror.rename(away)
    remove(copied.root, PICTURE)

    marker = finish(copied.root)

    assert marker.state == removal.PURGING
    assert removal_replicas.stores_away(marker) == [MIRROR]
    assert marker.work.keys() == {"places", "versions", "kept", "citing", "cleaned"}
    assert PICTURE not in str(marker.work)
    assert [name for name, (state, _) in marker.work["places"].items() if state != removal_work.REMOVED] == ["replicas"]
    assert _objects(copied.first) == []

    away.rename(copied.mirror)
    assert finish(copied.root).state == removal.REMOVED
    assert _objects(copied.mirror) == []


def test_the_owner_can_give_up_a_store_that_never_returns(copied):
    """Defect: one lost disk keeps a removal open for ever, or the reply forgets the copy on it."""
    shutil.rmtree(copied.mirror)
    remove(copied.root, PICTURE)
    marker = finish(copied.root)
    assert marker.state == removal.PURGING

    removal_replicas.give_up(
        removal_work.Task(copied.root, marker, projector.store_thread_runner(copied.root)), MIRROR)
    marker = finish(copied.root)

    assert marker.state == removal.REMOVED
    [kept] = [place for place in removal_work.places_of(copied.root, marker) if place.state != removal_work.REMOVED]
    assert MIRROR in kept.label
    assert kept.state == removal_work.REMAINING
    assert kept.delete


def test_a_copy_that_an_upload_still_writes_is_settled_after_the_upload(copied):
    """Defect: an upload that runs during the removal finishes after it, and its copy is on no list."""
    with media_store._pin(copied.root, copied.root / PICTURE):
        remove(copied.root, PICTURE)
        marker = finish(copied.root, passes=2)
        assert marker.state == removal.PURGING
        assert "in use" in marker.work["places"]["replicas"][1]
        assert _objects(copied.mirror)

    assert finish(copied.root).state == removal.REMOVED
    assert _objects(copied.first) == _objects(copied.mirror) == []


def test_a_store_without_delete_is_named_with_the_object(copied, monkeypatch):
    """Defect: a store that cannot delete makes the reply say `removed` while the copy is still there."""
    monkeypatch.delattr(media_store.FilesystemStore, "delete")
    [left] = _objects(copied.mirror)
    remove(copied.root, PICTURE)

    marker = finish(copied.root)

    assert marker.state == removal.REMOVED
    named = [place for place in removal_work.places_of(copied.root, marker) if MIRROR in place.label]
    assert [place.state for place in named] == [removal_work.REMAINING]
    assert left.parent.name in named[0].delete
