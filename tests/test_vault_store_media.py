"""Store mode's media writer: an outside media binary gets its derived rows from the store thread,
and the media store's own eviction and restore are no outside change.

OpenSpec make-vault-store-canonical tasks 6.4 and 6.5. The vault is the migration suite's generated
vault, moved into store mode by ``store-mode migrate``. The importer, the store writer and the media
job ledger are real, and the thread that owns the writer binds it as the service's store thread
does. A fake extraction engine stands in where the media tests already use one. Each outcome is
read back from the store's rows, never from the importer's own report.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import io
import logging
import os
import sqlite3
import threading
import time
import types
from pathlib import PurePosixPath

import pytest
import test_media_store as media_store_suite
import test_vault_store_importer as importer_suite
from test_collection_store_migration import stop_writer
from test_media_store import _offload, _preserved
from test_vault_store_importer import StoreThread, rows, sha, wait_for
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_projector import NOTES

from evermatter import (
    artifact_lifecycle,
    delete_directory,
    delete_file,
    extract,
    file_watcher,
    foreground_priority,
    media_allowance,
    media_bindings,
    media_jobs,
    media_processing,
    media_store,
    media_worker,
    memory_refs,
    move_file,
    original_pool,
    originals,
    preserve,
    recover_from_trash,
    reserved_paths,
)
from evermatter.collection_store import preview, runtime
from evermatter.collection_store.source_dependencies import StoreUnitOutcome
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.vault_store import batch, derivation, importer, projector, read, write
from evermatter.vault_store import media as store_media

# The generated vault is the importer suite's fixture; the media store's key is the sibling's.
coordinator_url = importer_suite.coordinator_url
vault = importer_suite.vault
stored = importer_suite.stored
selected_store = media_store_suite.selected_store

PICTURE = f"{NOTES}/plain.png"
PICTURE_BYTES = b"\x89PNG plain"
CHANGED_BYTES = b"\x89PNG a person replaced the picture"
MOVED = f"{NOTES}/moved.png"


def serve_through(monkeypatch, thread):
    """The service's one door to the store thread; a bare test has no running service for it."""

    def call_store_unit(work, **_options):
        """One unit's result as the store server hands it back; a failure raises from ``run``.

        The unit runs in the caller's context with the store thread's writer bound, as the server runs it.
        """
        caller = contextvars.copy_context()
        results = []

        def unit(_writer):
            bound = preview._BOUND.get()

            def served():
                preview._BOUND.set(bound)
                return work()

            results.append(caller.run(served))

        thread.run(unit)
        return StoreUnitOutcome(results[0])

    door = types.SimpleNamespace(
        call=lambda work, **_options: thread.run(lambda _writer: work()), call_store_unit=call_store_unit,
        thread=thread._thread, has_queued_requests=lambda: False,
    )
    monkeypatch.setattr(runtime, "_server", lambda _root: door)


@pytest.fixture
def store_thread(stored, monkeypatch):
    thread = StoreThread(stored)
    serve_through(monkeypatch, thread)
    yield thread
    thread.close()


def sidecar_of(rel):
    return f"{rel}.md"


def stored_sidecar(root, rel):
    return read.owned_bytes(root, sidecar_of(rel))


VOLATILE = (f"{memory_refs.ID_FIELD}:".encode(), b"binary_mtime_ns:", b"binary_ctime_ns:")


def without_volatile(page):
    """A page without the fields that differ between two derivations of equal bytes: the id that
    each draws afresh and the stat times of the file that each reads."""
    return b"\n".join(line for line in page.split(b"\n") if not line.startswith(VOLATILE))


def commit_threads(monkeypatch):
    """The thread of every governed batch that the store commits, recorded as it commits."""
    seen = []
    commit = batch.commit_batch

    def recording(*arguments, **keywords):
        seen.append(threading.get_ident())
        return commit(*arguments, **keywords)

    monkeypatch.setattr(batch, "commit_batch", recording)
    return seen


@pytest.fixture
def file_mode_sidecar(vault, tmp_path):
    """The sidecar that file mode derives for ``PICTURE_BYTES``, from a second file-mode vault."""
    other = tmp_path / "file-mode-vault"
    init_vault(other)
    (other / PICTURE).parent.mkdir(parents=True, exist_ok=True)
    (other / PICTURE).write_bytes(PICTURE_BYTES)
    with library_scope():
        media_processing.reconcile_media(other, other / PICTURE, explicit=False)
    return (other / sidecar_of(PICTURE)).read_bytes()


def test_an_outside_new_or_changed_media_file_gets_its_rows_from_the_store_thread(
    file_mode_sidecar, stored, store_thread, monkeypatch
):
    """A store-mode importer that leaves an outside media file with no sidecar page and no job, that
    writes the page from the watcher's thread (which the store refuses), or derives other rows than
    file mode derives for the same bytes."""
    threads = commit_threads(monkeypatch)
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)

    report = settling.import_paths([PICTURE])

    assert without_volatile(stored_sidecar(stored, PICTURE)) == without_volatile(file_mode_sidecar)
    assert media_jobs.MediaJobStore(stored).get_by_binary(stored / PICTURE) is not None
    assert threads and set(threads) == {store_thread.ident}
    assert report.media_derived == [PICTURE] and report.media_failed == {}

    (stored / PICTURE).write_bytes(CHANGED_BYTES)
    report = settling.import_paths([PICTURE])

    assert sha(CHANGED_BYTES).encode() in stored_sidecar(stored, PICTURE)
    assert sha(PICTURE_BYTES).encode() not in stored_sidecar(stored, PICTURE)
    assert set(threads) == {store_thread.ident}
    assert report.imported == [PICTURE] and report.media_derived == [PICTURE]


def test_an_outside_rename_and_delete_settle_the_binary_record_and_keep_the_extracted_page(
    stored, store_thread
):
    """A rename that leaves the new path with no sidecar page, a delete that drops the page that
    holds the file's extracted text, or a record that still names a path with no file."""
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])

    (stored / PICTURE).rename(stored / MOVED)
    report = settling.import_paths([PICTURE, MOVED], {MOVED: PICTURE})

    assert rows(stored, "SELECT path FROM store_binaries WHERE path IN (?, ?)", PICTURE, MOVED) == [
        (MOVED,)
    ]
    assert sha(PICTURE_BYTES).encode() in stored_sidecar(stored, MOVED)
    assert report.moved == {MOVED: PICTURE} and report.media_derived == [MOVED]
    # The old page stays, as file mode keeps it: it may hold text that a person edited.
    assert stored_sidecar(stored, PICTURE)

    (stored / MOVED).unlink()
    report = settling.import_paths([MOVED])

    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", MOVED) == []
    assert stored_sidecar(stored, MOVED)
    assert report.removed == [MOVED] and report.media_derived == []


def test_the_sweep_derives_the_rows_that_a_failed_derivation_left_missing(
    stored, store_thread, monkeypatch
):
    """A binary whose derivation failed once and that no event names again: its record is current
    and the sweep finds it unchanged, so without a recovery pass it never gets a sidecar page."""
    settling = importer.Importer(stored, run=store_thread.run)
    real = media_processing.reconcile_media
    fail = [True]

    def unreliable(*arguments, **keywords):
        if fail[0]:
            raise media_processing.MediaProcessingError("MEDIA_NOT_FOUND", "the engine was down")
        return real(*arguments, **keywords)

    monkeypatch.setattr(media_processing, "reconcile_media", unreliable)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)

    failed = settling.import_paths([PICTURE])

    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", PICTURE) != []
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", sidecar_of(PICTURE)) == []

    fail[0] = False
    swept = settling.sweep()

    assert stored_sidecar(stored, PICTURE)
    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", PICTURE) != []
    assert failed.media_failed == {PICTURE: "MEDIA_NOT_FOUND"} and failed.media_derived == []
    assert swept.media_attempted >= 1


@pytest.fixture
def stored_original(vault, selected_store):
    """An offloaded original that file mode preserved, in a vault that then entered store mode."""
    path = _preserved(vault)
    _offload(vault, path)
    stop_writer()  # file mode's writes started this process's writer; the offline route refuses it
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    return path.relative_to(vault).as_posix()


@pytest.fixture
def original_thread(vault, stored_original, monkeypatch):
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    yield thread
    thread.close()


def test_an_offloaded_original_gains_its_reader_under_the_sweeps_guard(vault, selected_store, monkeypatch):
    """A reader declared while the caller holds the boundary, which a store-mode commit refuses:
    the page then stays undeclared and the original is never read."""
    from evermatter import media_types

    with monkeypatch.context() as earlier, library_scope():
        earlier.delitem(media_types._KIND_BY_EXT, ".srt")
        captured = preserve.preserve(vault, scope="Test", category="samples", filename="walk.srt",
                                     content="1\n00:00:01,000 --> 00:00:02,000\nWater the beans\n",
                                     description="A walk around the beds")
        path = vault / captured.path
        _offload(vault, path)
        assert media_store.evict(vault, path)
        stop_writer()
        build_indexes(vault)
        assert migrate_apply(vault) == 0
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    try:
        result = media_processing.reconcile_media(
            vault, path, explicit=False, commit_guard=lambda: file_watcher._media_mutation_guard(vault)
        )
    finally:
        thread.close()

    assert result.state == "pending" and result.job_id is not None
    assert b"media_type: subtitles" in stored_sidecar(vault, captured.path)


def media_state(root, rel):
    """Every row that a media binary has in the store, and the revision that the store stands at."""
    return {
        "binary": rows(root, "SELECT * FROM store_binaries WHERE path = ?", rel),
        "sidecar": rows(root, "SELECT * FROM store_pages WHERE path = ?", sidecar_of(rel)),
        "held": rows(root, "SELECT * FROM store_held"),
        "revision": read.current_revision(root),
    }


def test_evicting_and_restoring_an_original_is_no_outside_change(
    vault, stored_original, original_thread
):
    """An importer that reads an eviction as an outside delete (it drops the binary record and the
    store then holds the sidecar's text with no file) or a restore as an outside create."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", rel) != []
    settling.sweep()
    before = media_state(vault, rel)

    assert media_store.evict(vault, vault / rel)
    assert not (vault / rel).exists()
    evicted = settling.sweep()
    named = settling.import_paths([rel])

    assert evicted.removed == [] and named.removed == []
    assert media_state(vault, rel) == before

    assert media_store.hydrate_evicted(vault, vault / rel)
    restored = settling.sweep()
    named = settling.import_paths([rel])

    assert restored.imported == [] and named.imported == []
    assert media_state(vault, rel) == before


def test_a_sweep_does_not_settle_an_evicted_original_again_until_the_next_full_pass(
    vault, stored_original, original_thread, monkeypatch
):
    """A sweep that settles every evicted original again on each pass, because its file is gone and
    the walk never sees it: a vault that offloaded many originals pays that per-path work at every
    sweep, while the full pass is the one that still looks at each of them."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    before = media_state(vault, rel)
    assert media_store.evict(vault, vault / rel)

    first, second = settling.sweep(), settling.sweep()

    assert rel in first.managed and rel not in second.managed
    assert second.removed == [] and second.unjudged == {} and second.deferred == []
    assert media_state(vault, rel) == before

    monkeypatch.setattr(importer, "FULL_HASH_SECONDS", 0)
    full = settling.sweep()

    assert rel in full.managed and full.removed == []
    assert media_state(vault, rel) == before


def test_a_person_renaming_a_fetched_original_before_the_next_sweep_keeps_one_record(
    vault, stored_original, original_thread
):
    """A sweep that skips the remembered evicted path also takes it out of the rename pairing: a
    person who fetched the original back and renamed it outside Evermatter gets a second record, and
    the old one fetches the bytes back to the old path."""
    rel = stored_original
    renamed = str(PurePosixPath(rel).with_name("renamed-" + PurePosixPath(rel).name))
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    assert media_store.evict(vault, vault / rel)
    settling.sweep()
    assert rel not in settling.sweep().managed
    recorded = rows(vault, "SELECT sha256 FROM store_binaries WHERE path = ?", rel)
    assert media_store.hydrate_evicted(vault, vault / rel)
    os.rename(vault / rel, vault / renamed)

    report = settling.sweep()

    assert report.moved == {renamed: rel}
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", rel) == []
    assert rows(vault, "SELECT sha256 FROM store_binaries WHERE path = ?", renamed) == recorded


def test_a_missing_original_the_media_store_could_not_answer_for_is_asked_about_again(
    vault, stored_original, original_thread, monkeypatch
):
    """A sweep that also remembers a path the media store could not read: one transient read error
    then hides a person's delete of the original until the full pass."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    (vault / rel).unlink()
    monkeypatch.setattr(store_media, "managed", lambda *_: store_media.UNREADABLE)
    assert rel in settling.sweep().unjudged
    monkeypatch.setattr(store_media, "managed", lambda *_: None)

    deleted = settling.sweep()

    assert deleted.removed == [rel]
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", rel) == []


def test_a_replaced_original_that_goes_missing_is_settled_not_skipped_as_evicted(
    vault, stored_original, original_thread
):
    """A sweep that skips an evicted path by its path alone: a person replaced the restored original
    and then deleted it, and the delete of the new bytes stays unrecorded until the full pass."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    assert media_store.evict(vault, vault / rel)
    settling.sweep()
    assert rel not in settling.sweep().managed
    recorded = rows(vault, "SELECT sha256 FROM store_binaries WHERE path = ?", rel)
    assert media_store.hydrate_evicted(vault, vault / rel)
    (vault / rel).write_bytes((vault / rel).read_bytes() + b" and a person's edit")
    assert settling.import_paths([rel]).imported == [rel]
    assert rows(vault, "SELECT sha256 FROM store_binaries WHERE path = ?", rel) != recorded
    (vault / rel).unlink()

    changed = settling.sweep()

    assert changed.removed == [rel] and changed.managed == []
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", rel) == []


def test_settling_evicted_originals_gives_way_to_a_request(vault, stored_original, original_thread, monkeypatch):
    """A pass that settles each evicted original without a pause: on a vault with many of them, the daily
    full pass competes with every request until it ends."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    assert media_store.evict(vault, vault / rel)
    running = threading.Event()

    def request():
        with foreground_priority.foreground():
            running.set()
            threading.Event().wait(0.3)

    caller = threading.Thread(target=request, daemon=True)
    managed = importer.media.managed

    def checked(*arguments):  # a request that arrives while the pass checks its first original
        answer = managed(*arguments)
        if not running.is_set():
            caller.start()
            assert running.wait(10)
        return answer

    monkeypatch.setattr(importer.media, "managed", checked)
    budget = foreground_priority.PassBudget()
    with foreground_priority.bulk(budget=budget):
        kept = settling._without_media_store_changes([rel, rel], importer.ImportReport())
    caller.join(10)

    assert kept == []
    assert budget.waited > 0


def test_moving_an_evicted_original_fetches_it_first_and_the_media_store_still_knows_it(
    vault, stored_original, original_thread
):
    """A move that strands an evicted original's record where the media store cannot find it, or
    that the next sweep reads as an outside delete."""
    rel = stored_original
    folder, name = rel.rsplit("/", 1)
    moved = f"{folder}-moved/{name}"
    assert media_store.evict(vault, vault / rel)
    results = []

    original_thread.run(
        lambda _writer: results.append(move_file.move_file(vault, old_path=rel, new_path=moved))
    )

    assert results[0].new_path == sidecar_of(moved)
    assert (vault / moved).is_file()
    assert rows(vault, "SELECT path FROM store_binaries WHERE path IN (?, ?)", rel, moved) == [
        (moved,)
    ]
    assert media_store.evict(vault, vault / moved)
    assert store_media.managed(vault, moved) == media_store.SUPPRESS
    swept = importer.Importer(vault, run=original_thread.run).sweep()
    assert swept.removed == [] and swept.imported == []
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", moved) == [(moved,)]


ORIGINAL_BYTES = b"original bytes"


def offloaded(vault, rel):
    """An original at ``rel`` that file mode extracted and offloaded to the media store."""
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ORIGINAL_BYTES)
    with library_scope():
        media_processing.reconcile_media(vault, path)
        preserve.update_sidecar_extraction(
            vault, path.with_name(f"{path.name}.md"), text="extracted text", engine="text"
        )
    media_jobs.MediaJobStore(vault).retire_ocr(path, "text")
    _offload(vault, path)
    return path


def enter_store_mode(vault):
    stop_writer()  # file mode's writes started this process's writer; the offline route refuses it
    build_indexes(vault)
    assert migrate_apply(vault) == 0


def on_store_thread(thread, work):
    """Run a write door on the store thread, with its writer bound, as the service runs it."""
    results = []
    thread.run(lambda _writer: results.append(work()))
    return results[0]


def test_a_moved_and_a_recovered_video_are_read_again_without_a_restart(vault, selected_store, monkeypatch):
    """Defect: both lost their picture rows at the old path, and a finished video got new ones only at the next start."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    rel, moved = f"{NOTES}/Media/talk.mp4", f"{NOTES}/Talks/talk.mp4"
    (vault / rel).parent.mkdir(parents=True)
    (vault / rel).write_bytes(ORIGINAL_BYTES)
    with library_scope():
        media_processing.reconcile_media(vault, vault / rel)
        preserve.update_sidecar_extraction(vault, vault / f"{rel}.md", text="extracted text", engine="text")
    jobs = media_jobs.MediaJobStore(vault)
    jobs.retire_ocr(vault / rel, "text")
    picture = vault / f"{rel}.frames/scene-000-t5000ms.jpg"
    picture.parent.mkdir()
    picture.write_bytes(b"picture")
    picture.with_name(f"{picture.name}.md").write_text("---\ntype: source\ntitle: Slide\n---\n\nOur own remark.\n", encoding="utf-8")
    enter_store_mode(vault)
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    asked = []
    queue = media_processing.queue_frame_vectors
    monkeypatch.setattr(media_processing, "queue_frame_vectors", lambda root, path, kind: (
        asked.append(path.relative_to(root).as_posix()), queue(root, path, kind))[1])
    try:
        on_store_thread(thread, lambda: move_file.move_file(vault, old_path=rel, new_path=moved))
        trashed = on_store_thread(thread, lambda: delete_file.delete_file(vault, path=moved, confirm=True))
        on_store_thread(thread, lambda: recover_from_trash.recover_from_trash(vault, trash_path=trashed.trash_path))
    finally:
        thread.close()

    assert asked == [moved, moved]
    [kept] = rows(vault, "SELECT path FROM store_pages WHERE path LIKE '%scene-000%'")
    assert "/_trash/" in kept[0] and not picture.exists(), "a page that somebody may have edited goes to Trash"
    assert jobs.get_by_binary(vault / moved).do_clip


def test_an_original_evicted_before_store_mode_comes_back_from_the_trash_without_a_record(
    vault, selected_store, monkeypatch
):
    """A store-mode recovery that looks for a binary only in the store's records: an original that
    was evicted in the trash before the vault entered store mode has none, and its dry run and its
    recovery answered NOT_FOUND although the media store holds its bytes."""
    rel = f"{NOTES}/Media/loose.txt"
    offloaded(vault, rel)
    trashed = delete_file.delete_file(vault, path=rel, confirm=True)
    with media_store.open_original(vault, vault / trashed.trash_path):
        pass  # a read records the cache binding that an eviction at the trash path needs
    assert media_store.evict(vault, vault / trashed.trash_path)
    enter_store_mode(vault)
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", trashed.trash_path) == []
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    try:
        planned = on_store_thread(thread, lambda: recover_from_trash.recover_from_trash(
            vault, trash_path=trashed.trash_path, validate_only=True))
        recovered = on_store_thread(thread, lambda: recover_from_trash.recover_from_trash(
            vault, trash_path=trashed.trash_path))
    finally:
        thread.close()

    assert planned.restored_path == recovered.restored_path == rel
    assert (vault / rel).read_bytes() == ORIGINAL_BYTES
    assert not (vault / trashed.trash_path).exists()


def test_a_trashed_folder_that_holds_a_recorded_evicted_original_comes_back_whole(
    vault, selected_store, monkeypatch
):
    """A store-mode folder recovery that lists the folder before it fetches: the store records the
    evicted original below the folder, the disk does not hold it, and the dry run and the recovery
    refused with RECOVER_FAILED."""
    folder = f"{NOTES}/Album"
    rel = f"{folder}/sample.txt"
    (vault / folder).mkdir(parents=True)
    (vault / rel).write_bytes(ORIGINAL_BYTES)
    trashed = delete_directory.delete_directory(vault, path=folder, confirm=True, recursive=True)
    entry = f"{trashed.trash_path}/sample.txt"
    offloaded(vault, entry)  # the media worker settles the original where it now lies
    enter_store_mode(vault)
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", entry) == [(entry,)]
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    try:
        with media_store.open_original(vault, vault / entry):
            pass  # a read records the cache binding that an eviction needs
        assert media_store.evict(vault, vault / entry)
        planned = on_store_thread(thread, lambda: recover_from_trash.recover_from_trash(
            vault, trash_path=trashed.trash_path, validate_only=True))
        recovered = on_store_thread(thread, lambda: recover_from_trash.recover_from_trash(
            vault, trash_path=trashed.trash_path))
    finally:
        thread.close()

    assert planned.restored_path == recovered.restored_path == folder
    assert (vault / rel).read_bytes() == ORIGINAL_BYTES
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", rel) == [(rel,)]


def test_a_folder_dry_run_reads_the_store_as_often_for_four_evicted_originals_as_for_two(
    vault, selected_store, monkeypatch
):
    """A store-mode folder dry run that resolves each evicted original below the folder with its own read
    of the companion's body, though the recovery has read the folder's pages in one batch: every evicted
    original added one statement. Both folders hold four originals and four pages, so they differ only in
    how many originals are evicted. Each folder's dry run runs once before the counted one, so the
    registries that the first recovery loads are not counted."""
    trashed = {}
    for evicted in (2, 4):
        folder = f"{NOTES}/Album {evicted}"
        (vault / folder).mkdir(parents=True)
        for index in range(4):
            (vault / folder / f"sample-{index}.txt").write_bytes(ORIGINAL_BYTES)
        trash = delete_directory.delete_directory(vault, path=folder, confirm=True, recursive=True).trash_path
        trashed[evicted] = (folder, trash, [f"{trash}/sample-{index}.txt" for index in range(evicted)])
        for index in range(4):
            offloaded(vault, f"{trash}/sample-{index}.txt")  # the media worker settles each original where it lies
    enter_store_mode(vault)
    thread = StoreThread(vault)
    serve_through(monkeypatch, thread)
    statements = {}
    planned = {}
    real = read.connection.store_reader

    def traced(trash):
        log = statements[trash] = []

        @contextlib.contextmanager
        def tracing(*arguments, **keywords):
            with real(*arguments, **keywords) as reader:
                reader.set_trace_callback(log.append)
                try:
                    yield reader
                finally:
                    reader.set_trace_callback(None)

        def dry_run(writer):
            writer.connection.set_trace_callback(log.append)
            try:
                with monkeypatch.context() as patch:
                    patch.setattr(read.connection, "store_reader", tracing)
                    planned[trash] = recover_from_trash.recover_from_trash(
                        vault, trash_path=trash, validate_only=True)
            finally:
                writer.connection.set_trace_callback(None)

        thread.run(dry_run)

    try:
        for _folder, _trash, entries in trashed.values():
            for entry in entries:
                with media_store.open_original(vault, vault / entry):
                    pass  # a read records the cache binding that an eviction needs
                assert media_store.evict(vault, vault / entry)
        for _round in range(2):  # each call starts its folder's log afresh, so the second round counts
            for _folder, trash, _entries in trashed.values():
                traced(trash)
    finally:
        thread.close()

    assert [planned[trash].restored_path for _folder, trash, _entries in trashed.values()] == [
        folder for folder, _trash, _entries in trashed.values()]
    two, four = (statements[trashed[evicted][1]] for evicted in (2, 4))
    assert two and len(four) == len(two)


@pytest.mark.frame_codecs
@pytest.mark.usefixtures("lineage_read_time")
def test_a_crop_keeps_its_citation_and_private_receipt_before_projection(stored, store_thread, tmp_path, monkeypatch):
    """A writer that reads the Markdown projection misses a parent that already lives in the store."""
    import json

    from test_image_view import _flat_png, _panel, _save_panel

    from evermatter import schema, source_imports, transcript_links
    from evermatter import vault as pages

    original = _flat_png(80, 40)
    parents = []

    def file_original(_writer):
        with library_scope():
            parents.append(preserve.preserve(
                stored, scope="Test", category="photo", filename="panels.png", content_stream=io.BytesIO(original),
                text="A pair of panels.",
            ))

    store_thread.run(file_original)
    [parent] = parents
    with library_scope():
        data, claim = _panel(stored, parent.path, 0)

    saves = []

    def save_crop(_writer):
        with library_scope():
            saves.append(_save_panel(stored, schema.load_source_schema(stored), tmp_path, monkeypatch, data, claim))

    store_thread.run(save_crop)
    [item] = saves
    assert (stored / parent.path).read_bytes() == original
    fields = pages.parse_frontmatter(read.owned_bytes(stored, item["page"]).decode())[0]
    assert fields["sources"] == [transcript_links.link_to(parent.sidecar_path)]
    prefix = source_imports.receipt_root(stored).relative_to(stored).as_posix() + "/"
    [(body,)] = rows(stored, "SELECT body FROM store_pages WHERE path GLOB ?", prefix + "*.json")
    receipt = json.loads(body)
    assert receipt["page"] == item["page"]
    assert receipt["derivative"]["verdict"] == "verified"


@pytest.mark.frame_codecs
def test_a_crop_keeps_its_citation_when_each_check_of_its_parent_is_slow(stored, store_thread, tmp_path, monkeypatch):
    """The first check in a new process on a busy machine is slow, and the parent is readable and unchanged all along."""
    from test_image_view import _flat_png, _panel, _save_panel

    from evermatter import image_lineage, schema, transcript_links
    from evermatter import vault as pages

    parents, saves = [], []

    def file_original(_writer):
        with library_scope():
            parents.append(preserve.preserve(
                stored, scope="Test", category="photo", filename="panels.png",
                content_stream=io.BytesIO(_flat_png(80, 40)), text="A pair of panels.",
            ))

    store_thread.run(file_original)
    [parent] = parents
    with library_scope():
        data, claim = _panel(stored, parent.path, 0)
    for name in ("_read_parent", "_parent_is_current"):
        check = getattr(image_lineage.LineageCheck, name)

        def slow(self, check=check):
            time.sleep(0.3)
            return check(self)

        monkeypatch.setattr(image_lineage.LineageCheck, name, slow)

    def save_crop(_writer):
        with library_scope():
            saves.append(_save_panel(stored, schema.load_source_schema(stored), tmp_path, monkeypatch, data, claim))

    store_thread.run(save_crop)
    [item] = saves
    fields = pages.parse_frontmatter(read.owned_bytes(stored, item["page"]).decode())[0]
    assert fields.get("sources") == [transcript_links.link_to(parent.sidecar_path)]


def test_a_new_original_that_a_store_mode_vault_offloads_can_then_be_evicted_and_restored(
    stored, selected_store, store_thread
):
    """An offload that reads the sidecar back from a Markdown file that store mode has not
    projected: it commits the reference, then raises and leaves the original unfinished (cached,
    its protection kept, no proof that the cache matches), so the eviction has nothing to rest on.
    """
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(stored)

    reference = _offload(stored, stored / PICTURE)

    assert reference is not None
    assert reference.object.encode() in stored_sidecar(stored, PICTURE)
    assert media_store.original_state(stored, PICTURE).state == "cached"
    assert media_store.cache_matches(stored, stored / PICTURE)
    with sqlite3.connect(media_jobs.job_store_path(stored)) as ledger:
        assert ledger.execute("SELECT count(*) FROM media_protections").fetchone() == (0,)
    settling.sweep()
    before = media_state(stored, PICTURE)

    assert media_store.evict(stored, stored / PICTURE)
    assert not (stored / PICTURE).exists()
    evicted = settling.sweep()

    assert evicted.removed == [] and media_state(stored, PICTURE) == before

    assert media_store.hydrate_evicted(stored, stored / PICTURE)
    restored = settling.sweep()

    assert restored.imported == [] and media_state(stored, PICTURE) == before
    assert before["held"] == []


def test_a_pooled_original_can_be_evicted_after_an_unrelated_save_is_derived(
    stored, selected_store, store_thread, monkeypatch
):
    """Derivation advances the store revision without changing the pages eviction checks."""
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(stored)
    content = b"One original for the recovery store."
    filings = []

    def file_original(_writer):
        with library_scope():
            filings.append(preserve.preserve_stream(
                stored, scope="Archive", category="documents", filename="pooled.txt", stream=io.BytesIO(content)))

    store_thread.run(file_original)
    filing, = filings
    assert media_bindings.recover(stored)
    assert _offload(stored, stored / filing.path) is not None
    assert media_bindings.rebuild(stored)
    physical = original_pool.object_path(stored, hashlib.sha256(content).hexdigest())
    assert physical.is_file()
    assert media_store.cache_matches(stored, stored / filing.path)

    note = write.PagePut(f"{NOTES}/Unrelated.md", b"# Unrelated\n\nA new canonical note.\n")
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        store_thread.run(lambda writer: write.commit(
            writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(note,))))
    assert media_bindings.follow_store(stored)
    revision, audit = media_bindings.source_checkpoint(stored)

    store_thread.run(lambda writer: derivation.drain(stored, writer))

    derived_revision, derived_audit = media_bindings.source_checkpoint(stored)
    assert derived_revision > revision
    assert derived_audit == audit
    assert media_store.evict(stored, stored / filing.path)
    assert not physical.exists()


@pytest.mark.parametrize("disk_source", ["earlier body", "missing"])
def test_trash_retirement_tracks_the_authoritative_companion_before_markdown_projection(
    stored, selected_store, store_thread, disk_source
):
    """Disk-only retirement validation loses a stored companion or rejects a legitimate stored edit."""
    import json

    from evermatter import delete_file, originals, trash_metadata
    from evermatter.vault import PlannedWrite

    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(stored)
    assert _offload(stored, stored / PICTURE) is not None
    companion = originals.sidecar_path(stored / PICTURE)
    companion_rel = companion.relative_to(stored).as_posix()
    unretired = read.owned_bytes(stored, companion_rel)
    results = []
    store_thread.run(lambda _writer: results.append(delete_file.delete_file(stored, path=PICTURE, confirm=True)))
    trashed = results[0]
    before = read.owned_bytes(stored, companion_rel).decode("utf-8")
    assert not originals.sidecar_path(stored / trashed.trash_path).exists()
    store_thread.run(lambda writer: batch.commit_batch(
        writer, [PlannedWrite(companion, before + "\nAn updated stored observation.\n")], vault_root=stored,
    ))

    metadata = json.loads((stored / (trashed.trash_path + trash_metadata.METADATA_SUFFIX)).read_bytes())
    current = read.owned_bytes(stored, companion_rel)
    assert metadata["original_retirement"]["after"] == sha(current)
    assert media_store.drain_census(stored) == (0, 0)
    with media_store.open_original(stored, trashed.trash_path) as source:
        assert source.stream.read() == PICTURE_BYTES

    if disk_source == "missing":
        companion.unlink(missing_ok=True)
    else:
        companion.write_bytes(unretired)
    assert media_bindings.rebuild(stored)
    with sqlite3.connect(media_jobs.job_store_path(stored)) as ledger:
        assert media_bindings.flagged_pages(ledger, limit=1) == ()
    assert media_bindings.head_total(stored).used_bytes == len(PICTURE_BYTES)

    projector.Projector(stored, run=store_thread.run).run_pass()
    usage = media_bindings.head_total(stored).used_bytes
    assert usage == media_allowance.reference_usage(stored).used_bytes == len(PICTURE_BYTES)


def test_a_media_result_that_lands_while_the_store_is_busy_commits_on_the_store_thread(
    stored, store_thread, monkeypatch
):
    """A worker whose result commits from the worker's own thread (the store refuses it, and the
    extracted text never reaches the page) or that commits ahead of the write queued before it."""
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    jobs = media_jobs.MediaJobStore(stored)
    job = jobs.claim_next()
    assert job is not None and job.binary_path == stored / PICTURE
    monkeypatch.setattr(
        extract,
        "extract_text",
        lambda *_args, **_kwargs: extract.ExtractResult(
            text="Words read from the picture.", media_type="image", engine="test"
        ),
    )
    threads = commit_threads(monkeypatch)
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    worker._process(job)
    assert jobs.pending_result_count() == 1

    gate = threading.Event()
    busy = threading.Thread(target=store_thread.run, args=(lambda _writer: gate.wait(60),))
    busy.start()
    publishing = threading.Thread(target=worker._drain_parent_results)
    publishing.start()
    publishing.join(0.5)
    still_waiting = publishing.is_alive()
    gate.set()
    busy.join(60)
    publishing.join(60)

    assert still_waiting and not publishing.is_alive()
    assert jobs.pending_result_count() == 0
    assert b"Words read from the picture." in stored_sidecar(stored, PICTURE)
    assert threads and set(threads) == {store_thread.ident}


@pytest.mark.frame_codecs
def test_a_heic_photo_waits_in_the_store_and_is_read_with_a_newer_library(stored, store_thread, monkeypatch, libheif):
    """Failure caught: a photo that waits for a newer libheif has no waiting page in store mode, or never returns."""
    from pathlib import Path

    from evermatter.ocr_models import OcrReading

    photo = PICTURE.replace(".png", ".heic")
    original = (Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.heic").read_bytes()
    monkeypatch.setattr(extract, "_ocr_png", lambda *_args, **_kwargs: OcrReading("Words in the photo.", ()))
    monkeypatch.setattr(media_worker.media_engines, "stage_available", lambda _kind: True)
    libheif("1.23.6")
    (stored / photo).write_bytes(original)
    importer.Importer(stored, run=store_thread.run).import_paths([photo])
    jobs = media_jobs.MediaJobStore(stored)
    worker = media_worker.MediaWorker(stored, execution_mode="process")

    def read_once():
        job = jobs.claim_next()
        assert job is not None and job.binary_path == stored / photo
        worker._process(job)
        worker._drain_parent_results()

    read_once()
    page = stored_sidecar(stored, photo)
    assert b"processing_state: pending" in page and b"the photo is saved" in page
    worker._converge_engines(jobs.engine_waits())
    assert jobs.claim_next() is None

    libheif("1.23.7")
    worker._converge_engines(jobs.engine_waits())
    read_once()
    page = stored_sidecar(stored, photo)
    assert b"processing_state: completed" in page and b"Words in the photo." in page
    assert (stored / photo).read_bytes() == original


def test_a_picture_read_before_its_offload_commits_still_gets_its_text(
    stored, selected_store, store_thread, monkeypatch
):
    """The media child reads the page, then the parent's offload commits where the original is kept, and the
    picture's text waits for the next publication. A result compared with the whole page failed for good there and
    left the page pending, so the picture never got its text."""
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    assert media_bindings.recover(stored)
    jobs = media_jobs.MediaJobStore(stored)
    media_store.enqueue_offload(stored, stored / PICTURE)
    assert jobs.get_by_binary(stored / PICTURE, media_type=media_jobs.OFFLOAD_MEDIA_TYPE) is not None
    monkeypatch.setattr(
        extract,
        "extract_text",
        lambda *_args, **_kwargs: extract.ExtractResult(
            text="Words read from the picture.", media_type="image", engine="test"
        ),
    )
    with monkeypatch.context() as child:
        child.setattr(runtime, "_server", lambda _root: None)  # the media child serves no store
        assert media_worker.run_child(stored, parent_pid=os.getpid(), idle_seconds=0.05) == 0
    assert b"stored_object" not in stored_sidecar(stored, PICTURE)

    worker = media_worker.MediaWorker(stored, execution_mode="process")
    worker._start_handoff()
    assert worker._handoff_thread is not None
    worker._handoff_thread.join(60)
    assert b"stored_object" in stored_sidecar(stored, PICTURE)
    worker._drain_parent_results()

    page = stored_sidecar(stored, PICTURE)
    assert b"Words read from the picture." in page and b"stored_object" in page
    assert b"processing_state: completed" in page
    assert jobs.pending_result_count() == 0


def test_a_running_watcher_derives_the_rows_of_a_media_file_that_a_person_adds(
    stored, store_thread, caplog
):
    """A watcher that calls media processing from its own thread, which the store refuses: the log
    shows a traceback for every binary a person adds and the file never gets its sidecar page."""
    caplog.set_level(logging.INFO, logger="evermatter.file_watcher")
    watching = file_watcher.FileWatcher(
        stored, debounce_seconds=0.2, importer=importer.Importer(stored, run=store_thread.run)
    )
    assert watching.start()
    try:
        assert watching.wait_until_seeded(120)
        (stored / PICTURE).write_bytes(PICTURE_BYTES)
        sidecar_rows = "SELECT path FROM store_pages WHERE path = ?"
        wait_for(
            lambda: rows(stored, sidecar_rows, sidecar_of(PICTURE)), "the picture's sidecar page"
        )
    finally:
        watching.stop()

    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", PICTURE) != []
    assert media_jobs.MediaJobStore(stored).get_by_binary(stored / PICTURE) is not None
    assert [record for record in caplog.records if record.exc_info or record.levelno >= 40] == []


def test_a_hard_linked_or_symlinked_binary_is_judged_as_it_is_without_a_media_store(
    vault, stored_original, original_thread
):
    """An importer that reads a binary that the media store cannot inspect as a file in flight: it
    records no hard link, never says why it refused a symlink, and asks the watcher to look again,
    for ever."""
    settling = importer.Importer(vault, run=original_thread.run)
    outside = vault / "outside.png"
    outside.write_bytes(PICTURE_BYTES)
    linked, symlinked = f"{NOTES}/linked.png", f"{NOTES}/symlinked.png"
    os.link(outside, vault / linked)
    os.symlink(outside, vault / symlinked)

    report = settling.import_paths([linked, symlinked])

    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", linked) != []
    assert rows(vault, "SELECT path FROM store_binaries WHERE path = ?", symlinked) == []
    assert report.unjudged == {symlinked: "UNSAFE_PATH"}
    assert report.deferred == [] and report.managed == []


def test_a_media_ledger_that_cannot_be_read_keeps_the_record_of_a_missing_original(
    vault, stored_original, original_thread
):
    """An importer that reads an eviction as a delete when the ledger that would say so is corrupt,
    or that stops importing a changed original because of it."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    before = media_state(vault, rel)
    media_jobs.job_store_path(vault).write_bytes(b"this is not a database")
    original = (vault / rel).read_bytes()
    (vault / rel).unlink()

    report = settling.import_paths([rel])

    assert report.removed == [] and report.deferred == [] and rel in report.unjudged
    assert media_state(vault, rel) == before

    (vault / rel).write_bytes(original + b" and a person's edit")
    report = settling.import_paths([rel])

    assert report.imported == [rel] and report.unjudged == {}
    assert media_state(vault, rel)["binary"] != before["binary"]


def test_a_person_renaming_a_stored_original_moves_its_record_by_hash(
    vault, stored_original, original_thread
):
    """An importer that sets a stored original aside as evicted before it pairs the rename: the old
    record stays, the new path imports as a second binary, and nothing joins them."""
    rel = stored_original
    moved = f"{NOTES}/renamed-sample.txt"
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    (vault / rel).rename(vault / moved)

    report = settling.sweep()

    assert rows(vault, "SELECT path FROM store_binaries WHERE path IN (?, ?)", rel, moved) == [
        (moved,)
    ]
    assert report.moved == {moved: rel} and report.managed == []


def test_a_media_store_that_cannot_be_inspected_keeps_the_record_of_a_missing_original(
    vault, stored_original, original_thread, monkeypatch
):
    """An importer that reads a missing original as deleted when the media store fails to inspect
    it for a reason other than its ledger, and so drops the record that an eviction would keep."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    before = media_state(vault, rel)
    (vault / rel).unlink()

    def unreadable(_root, _path):
        raise OSError("input/output error")

    monkeypatch.setattr(media_store, "managed_event", unreadable)
    report = settling.import_paths([rel])

    assert report.removed == [] and rel in report.unjudged
    assert media_state(vault, rel) == before


@pytest.mark.parametrize("selection", ["no store", "another store"])
def test_a_vault_served_without_its_media_store_keeps_the_records_of_its_evicted_originals(
    vault, stored_original, original_thread, monkeypatch, selection
):
    """A sweep that reads every evicted original as an outside delete, because a restored vault runs
    before its media store is selected or with another one, and so drops their records."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    before = media_state(vault, rel)
    assert media_store.evict(vault, vault / rel)
    other = None if selection == "no store" else originals.StoreBinding("another-store")
    monkeypatch.setattr(originals, "binding_for", lambda _vault: other)

    swept = importer.Importer(vault, run=original_thread.run).sweep()
    named = settling.import_paths([rel])

    assert swept.removed == [] and named.removed == []
    assert media_state(vault, rel) == before


def test_an_original_that_was_never_stored_is_still_an_outside_delete_without_a_media_store(
    vault, stored, store_thread
):
    """An importer that keeps the record of every missing binary once no media store is selected."""
    (vault / PICTURE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PICTURE).write_bytes(PICTURE_BYTES)
    settling = importer.Importer(vault, run=store_thread.run)
    settling.sweep()
    (vault / PICTURE).unlink()

    assert settling.sweep().removed == [PICTURE]


def test_a_copy_that_took_an_evicted_originals_record_leaves_the_restored_original_its_own(
    vault, stored_original, original_thread
):
    """An importer that trusts the media store's cache for a file that has no record: a copy added
    during an eviction pairs as a rename and takes the record, and the restored original then reads
    as the media store's own bytes at every sweep and never gets a record back."""
    rel = stored_original
    copy = f"{NOTES}/copy-of-stored-original.txt"
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    original = (vault / rel).read_bytes()
    assert media_store.evict(vault, vault / rel)
    (vault / copy).write_bytes(original)

    assert settling.sweep().moved == {copy: rel}

    assert media_store.hydrate_evicted(vault, vault / rel)
    settling.sweep()
    settling.sweep()

    assert rows(
        vault, "SELECT path FROM store_binaries WHERE path IN (?, ?) ORDER BY path", rel, copy
    ) == sorted([(rel,), (copy,)])


def test_a_path_that_a_media_store_read_holds_open_is_left_for_the_watcher_to_look_at_again(
    vault, stored_original, original_thread
):
    """An importer that settles a stored original while a read of it is in flight, or that forgets
    the path so that the edit made meanwhile never imports."""
    rel = stored_original
    settling = importer.Importer(vault, run=original_thread.run)
    settling.sweep()
    before = media_state(vault, rel)
    edited = (vault / rel).read_bytes() + b" and a person's edit"

    # The read itself fails when it closes, because the file changed under it.
    with pytest.raises(reserved_paths.ReservedPathLeafError), media_store.open_original(
        vault, vault / rel
    ):
        (vault / rel).write_bytes(edited)
        report = settling.import_paths([rel])

        assert report.deferred == [rel] and report.imported == []
        assert media_state(vault, rel) == before

    assert settling.import_paths([rel]).imported == [rel]


def test_a_commit_on_the_stores_own_thread_never_hops_to_its_own_queue(stored, monkeypatch):
    """A commit that runs on the store's server thread after it dropped its writer binding (a create
    that left the store pending does) would queue behind itself and wait for ever."""
    assert store_media.off_store_thread(stored)

    server = types.SimpleNamespace(thread=threading.current_thread())
    monkeypatch.setitem(runtime._SERVERS, stored.resolve(), server)

    assert not store_media.off_store_thread(stored)


@pytest.mark.parametrize(
    "recording_first",
    [
        pytest.param(True, id="recording-first"),
        pytest.param(False, id="subtitles-first", marks=pytest.mark.frame_codecs),
    ],
)
def test_a_recording_and_its_subtitles_link_in_store_mode_and_the_link_comes_undone(
    stored, store_thread, monkeypatch, recording_first
):
    """Store mode commits a page only on its store thread: the supplied text and its link arrive in one
    commit there, the link that a later transcript adds too, and removing the link transcribes the recording."""
    if not recording_first:
        pytest.importorskip("av")  # subtitles supply the text only after PyAV decodes the recording's samples
    import test_transcript_links as matching

    from evermatter import set_frontmatter_field, transcript_links

    talk = matching.invented_talk(1)
    transcribed: list[str] = []

    def transcribe_whole(path, **kwargs):
        transcribed.append(os.path.basename(path))
        text = matching.semantic_segments.render_timed_lines(
            [(at * matching.CUE_SECONDS, at * matching.CUE_SECONDS + matching.CUE_SECONDS, line, None) for at, line in enumerate(talk)]
        )
        return extract.ExtractResult(text=text, media_type=kwargs.get("media_type"), engine="scripted-engine")

    real_extract = extract.extract_text
    monkeypatch.setattr(extract, "extract_text", lambda path, **kw: transcribe_whole(path, **kw) if kw.get("media_type") in {"audio", "video"} else real_extract(path, **kw))
    monkeypatch.setattr(extract, "get_transcriber", lambda: matching.ScriptedEngine(talk, []))
    filing = importer.Importer(stored, run=store_thread.run)
    recording, subtitles = f"{NOTES}/talk.wav", f"{NOTES}/talk.srt"

    def file(rel, data):
        (stored / rel).write_bytes(data)
        filing.import_paths([rel])

    def run_worker():
        ledger = media_jobs.MediaJobStore(stored)
        for _ in range(6):
            assert media_worker.run_child(stored, parent_pid=os.getpid(), idle_seconds=0.05) == 0
            worker = media_worker.MediaWorker(stored, execution_mode="process")
            worker._drain_parent_results()
            worker._start_handoff()
            if worker._handoff_thread is not None:
                worker._handoff_thread.join(60)
            if not ledger.pending_result_count() and not [job for job in ledger.pending_jobs() if job.state == "pending"]:
                return

    def fields():
        return preserve.parse_frontmatter(stored_sidecar(stored, recording).decode("utf-8"))[0]

    first, then = ((recording, matching.wav()), (subtitles, matching.srt(talk).encode()))
    if not recording_first:
        first, then = then, first
    file(*first)
    run_worker()
    file(*then)
    run_worker()

    link = transcript_links.link_to(sidecar_of(subtitles))
    assert fields()["transcripts"] == [link]
    if recording_first:
        assert transcribed == ["talk.wav"] and "text_from" not in fields()
        return
    assert transcribed == [] and fields()["text_from"] == link

    store_thread.run(lambda _writer: set_frontmatter_field.set_pointer_field(
        stored, path=sidecar_of(recording), field="transcripts", value=[], why="not this talk", expected_hash=None,
    ))
    run_worker()
    assert transcribed == ["talk.wav"]
    assert fields()["transcripts"] == [] and "text_from" not in fields()
