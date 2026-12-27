"""The media allowance in store mode counts from the binding projection, never by a walk under the boundary.

OpenSpec count-media-allowance-from-bindings, tasks 3.1, 3.2, 3.6, 3.8, 3.11, 3.13, 3.14 and 3.15. The vault is
the migration suite's generated vault in store mode, with the media store suite's real age store and an
allowance. Counted versions are companion pages that a governed commit writes on the store thread, so each page
is one audit row that the projection follows; no original's bytes are needed for the allowance to count them.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import hashlib
import inspect
import json
import math
import os
import sqlite3
import subprocess
import sys
import threading
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest
import test_vault_store_media as store_media_suite
from test_agent_upload_handoff import _prepare
from test_agent_upload_handoff import upload_env as upload_env
from test_collection_query_index_migrations import indexed_text
from test_collection_store_migration import stop_writer
from test_collection_store_writer import CID
from test_vault_store_importer import StoreThread
from test_vault_store_media import PICTURE, PICTURE_BYTES, on_store_thread, serve_through
from test_vault_store_migration import build_indexes, migrate_apply, rollback_apply
from test_vault_store_projector import NOTES
from test_vault_store_rederive import settle_to_the_end

from evermatter import (
    artifact_lifecycle,
    delete_file,
    file_watcher,
    freshness,
    media_allowance,
    media_bindings,
    media_jobs,
    media_protection,
    media_replicas,
    media_storage_record,
    media_store,
    media_version_counts,
    media_worker,
    mutation_lock,
    original_pool,
    originals,
    preserve,
    recover_from_trash,
    reserved_paths,
    server_transfer,
    trash_metadata,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.collection_store import connection as collection_connection
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, held, importer, projector, read, rederive, write

coordinator_url = store_media_suite.coordinator_url
vault = store_media_suite.vault
stored = store_media_suite.stored
selected_store = store_media_suite.selected_store


@pytest.fixture
def store_thread(stored, monkeypatch):
    thread = StoreThread(stored)
    serve_through(monkeypatch, thread)
    yield thread
    thread.close()


def allow(selected_store, root, allowance_bytes):
    """Set the vault's media allowance size; None turns the allowance off."""
    values, config = selected_store
    config.write_text(json.dumps({"vaults": {str(root): {**values, "allowance_bytes": allowance_bytes}}}))


def counted_page(binary: str, size: int, version: str, *, store: str = "test-store") -> bytes:
    """A companion that binds ``binary`` and records one stored version of ``size`` bytes in ``store``."""
    digest = hashlib.sha256(binary.encode()).hexdigest()
    return (f"---\nevidence_file: {binary}\nbinary_sha256: {digest}\nbinary_size: {size}\nstored_object:\n"
            f"  schema: 1\n  store: {store}\n  key_version: '1'\n  object: {digest}\n  version: {version}\n"
            f"  ciphertext_size: {size + 100}\n  ciphertext_sha256: {hashlib.sha256(version.encode()).hexdigest()}\n"
            "---\n").encode()


def bind(store_thread, numbers, *, size, prefix="counted"):
    """Commit one counted companion per number in one governed change: one audit row each."""
    puts = tuple(write.PagePut(f"{NOTES}/{prefix}-{number}.bin.md",
                               counted_page(f"{NOTES}/{prefix}-{number}.bin", size, f"v-{prefix}-{number}"))
                 for number in numbers)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=puts)))


def put_page(store_thread, rel, body: bytes):
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(rel, body),))))


def checkpoint_of(root):
    with closing(media_jobs.MediaJobStore(root, create=False)._connect(readonly=True)) as conn:
        return media_bindings.checkpoint(conn)


def side_row(root, rel):
    with closing(media_jobs.MediaJobStore(root)._connect(readonly=True)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT counted, flagged, reason, binary_rel FROM media_reference_rows "
                            "WHERE companion_rel = ?", (rel,)).fetchone()


def lag_of(root):
    with read.snapshot(root, join_request=False) as view:
        head = view.connection.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]
    return head - checkpoint_of(root).seq


@contextmanager
def boundary_held_elsewhere(root):
    """Another thread holds the vault's mutation boundary until the block ends, as a long save would."""
    held, release = threading.Event(), threading.Event()

    def hold():
        with media_store._guard(root, "test_long_save"):
            held.set()
            release.wait(60)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(30)
    try:
        yield
    finally:
        release.set()
        holder.join(30)


def run_beside(*works, timeout=30):
    """Run each work on its own thread and return the results; a work that blocks past ``timeout`` fails."""
    results, errors = [None] * len(works), []

    def run(index, work):
        try:
            results[index] = work()
        except BaseException as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(index, work), daemon=True) for index, work in enumerate(works)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
    assert not any(thread.is_alive() for thread in threads), "a work waited on the held boundary"
    assert not errors, errors
    return results


def stored_original(stored, store_thread):
    """A real original that offload can store: a picture the store's importer has recorded."""
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    importer.Importer(stored, run=store_thread.run).import_paths([PICTURE])
    return stored / PICTURE


def run_media_child(stored, log_dir):
    result = subprocess.run(
        [sys.executable, "-m", "evermatter.media_worker_child", "--vault", str(stored),
         "--parent-pid", str(os.getpid()), "--idle-seconds", "0.1"],
        env={**os.environ, "EVERMATTER_LOG_DIR": str(log_dir)},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    # A store-mode child cannot commit an offload, so it leaves the offload to the serving process, which this
    # test process stands for. That process settles the job: the child's own answer is only the hand-off.
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    worker._drain_parent_results()
    handoff = worker._handoff_thread
    assert handoff is not None, "the child must leave its offload to the serving process"
    handoff.join(60)
    assert not handoff.is_alive()


def test_version_occurrences_correct_a_suffix_without_scanning_shared_filings(tmp_path):
    """Each removed occurrence changes the extrema only when it removes the last copy of a value."""
    with closing(sqlite3.connect(tmp_path / "allowance.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE media_access (binary_rel TEXT PRIMARY KEY)")
        media_bindings.initialize(conn)
        reference = json.dumps({"object": "archive", "version": "one"})
        key = ("archive", "one")
        conn.executemany(
            "INSERT INTO media_bindings VALUES (?, ?, 'hash', 'physical', 'digest', 37, 0, ?)",
            ((f"base-{i}", f"page-{i}", reference) for i in range(100_000)),
        )
        conn.execute("INSERT INTO media_bindings VALUES "
                     "('exception', 'exception-page', 'hash', 'physical', 'digest', 91, 0, ?)", (reference,))
        outside = media_bindings.SideRow("outside", True, object=key[0], version=key[1], sha256="digest",
                                         size=11, reference=reference)
        media_bindings._put_sides(conn, (outside,))
        used, conflicts = media_version_counts.build(conn, "media_bindings", "media_reference_rows", suffix="_test")
        assert (used, conflicts) == (37, 1)
        for table in (media_version_counts.COUNTS, media_version_counts.FIGURES):
            conn.execute(f"INSERT INTO {table} SELECT * FROM {table}_test")
        old_facts = (
            (media_version_counts.BINDING, "exception-page", 91, "digest", reference),
            (media_version_counts.SIDE, "outside", 11, "digest", reference),
            (media_version_counts.BINDING, "page-0", 37, "digest", reference),
        )
        delta = media_version_counts.changes(old_facts, ())
        # At most a handful of indexed seeks. A full read of the shared aliases exceeds this watchdog.
        conn.set_progress_handler(lambda: 1, 2_000)
        before = media_version_counts.figure(conn, key)
        assert media_version_counts.revised(conn, key, delta, before) == media_version_counts.Figure(
            37, "digest", reference, False,
        )
        media_version_counts.publish(
            conn, key, delta, media_version_counts.Figure(37, "digest", reference, False), None,
        )
        assert media_version_counts.conflict_paths(conn, limit=5) == []
        conn.set_progress_handler(None, 0)


def test_the_audit_head_moves_with_page_writers_and_not_with_derived_rows(
        vault, selected_store, tmp_path):
    """A write that changes canonical pages must leave a trail that the allowance can follow."""
    def source():
        with closing(collection_connection.open_reader(collection_connection.store_path(vault))) as conn:
            pages = conn.execute("SELECT path, body FROM store_pages ORDER BY path").fetchall()
            audit = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]
        return pages, audit

    def changes(label, run):
        before, cursor = source()
        run()
        after, head = source()
        assert before != after and head > cursor, label

    changes("migration", lambda: migrate_apply(vault))
    thread = StoreThread(vault)
    serving = pytest.MonkeyPatch()
    serve_through(serving, thread)
    note, renamed, outside = (f"{NOTES}/{name}.md" for name in ("Audit", "Renamed", "Outside edit"))
    body = b"# Audit\n\nA changed canonical page.\n"

    def commit(**change):
        thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", **change)))

    try:
        changes("save", lambda: commit(puts=(write.PagePut(note, body),)))
        changes("move", lambda: commit(moves=(write.PageMove(note, renamed),)))
        changes("delete", lambda: commit(deletes=(write.PageDelete(renamed),)))

        (vault / outside).write_bytes(body)
        changes("sweep import", importer.Importer(vault, run=thread.run).sweep)
        changes("save before projection", lambda: commit(puts=(write.PagePut(note, body),)))
        before_project = source()
        projector.Projector(vault, run=thread.run).run_pass()
        assert (vault / note).read_bytes() == body
        assert source() == before_project

        assert media_bindings.rebuild(vault)
        before_rederive = source()
        revision = read.current_revision(vault)

        def refresh(writer):
            with writer.handle.transaction() as conn:
                rederive.record_overlay_change(conn, revision + 1)
            settle_to_the_end(vault, writer)

        thread.run(refresh)
        assert read.current_revision(vault) > revision
        assert source() == before_rederive
        with closing(media_jobs.MediaJobStore(vault, create=False)._connect(readonly=True)) as conn:
            assert media_bindings.current(vault, conn)
    finally:
        serving.undo()
        thread.close()

    stop_writer()
    changes("rollback", lambda: rollback_apply(vault, tmp_path / "export"))


# Task 3.15: upload admission at the store's head.

def test_an_upload_counts_the_versions_that_the_projection_has_not_followed_yet(stored, selected_store, store_thread):
    """Catches upload admission that reads only the published total: versions bound since the last follow would
    let an upload past the allowance. Two uploads decide beside a held boundary, so admission takes none."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(20), size=1_000)
    before = checkpoint_of(stored)
    remaining = 100_000 - 20 * 1_000

    with boundary_held_elsewhere(stored):
        over, fits = run_beside(
            lambda: media_store.upload_refusal(stored, remaining + 1, "clip.mp4", "source"),
            lambda: media_store.upload_refusal(stored, remaining, "clip.mp4", "source"))

    assert isinstance(over, str)
    assert fits is None
    assert checkpoint_of(stored) == before
    assert lag_of(stored) == 20


def test_an_upload_decides_at_the_head_while_a_follow_round_is_publishing(
        stored, selected_store, store_thread, monkeypatch):
    """A reader beside an open publication transaction still sees a complete cursor and replays its suffix."""
    allow(selected_store, stored, 1_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(2), size=400)
    previous = checkpoint_of(stored)
    publishing, admit_done = threading.Event(), threading.Event()
    publish = media_bindings._publish

    def park_publication(*args, **kwargs):
        publishing.set()
        assert admit_done.wait(30), "admission waited on the follow transaction"
        return publish(*args, **kwargs)

    monkeypatch.setattr(media_bindings, "_publish", park_publication)

    def admit():
        try:
            assert publishing.wait(30)
            assert checkpoint_of(stored) == previous
            return media_store.upload_refusal(stored, 201, "clip.mp4", "source")
        finally:
            admit_done.set()

    followed, refused = run_beside(lambda: media_bindings.follow_store(stored), admit)

    assert followed and lag_of(stored) == 0
    assert isinstance(refused, str)


def test_an_upload_past_the_suffix_bound_is_answered_busy_before_its_body_until_the_projection_follows(
        stored, selected_store, store_thread, monkeypatch, caplog):
    """Catches a before-body check that admits on lag: past the upload's suffix bound the total is not known, so the
    upload must wait for the follow while the client still holds its bytes, with a retry hint, and then decide on
    the exact total."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    rows = media_bindings.UPLOAD_SUFFIX_ROWS + 4
    bind(store_thread, range(rows), size=40)
    previous = checkpoint_of(stored)
    placement = "Knowledge Base/_trash/archived.bin.meta.json"

    def blocked_behind_projection(*_args, **_kwargs):
        raise trash_metadata.PlacementChanged(placement)

    with monkeypatch.context() as blocked, caplog.at_level("INFO", logger="evermatter.media_bindings"):
        blocked.setattr(media_bindings, "_derive_round", blocked_behind_projection)
        followed = media_bindings.follow(stored)
        busy = media_store.upload_refusal(stored, 10, "clip.mp4", "source", before_body=True)
        answer = asyncio.run(server_transfer._allowance_refused(stored, 10, "clip.mp4", "source", before_body=True))

    assert followed.state == media_bindings.LAGGING
    assert placement in caplog.text
    assert checkpoint_of(stored) == previous
    assert isinstance(busy, media_store.UploadBusy) and busy.rows == rows
    # No watcher runs for this vault, so the hint is one reconcile interval.
    assert busy.retry_after == math.ceil(file_watcher.RECONCILE_INTERVAL_SECONDS)
    assert (answer.status, answer.body["code"], answer.headers["Retry-After"]) == (
        503, media_store.STORE_BUSY_CODE, str(busy.retry_after))
    assert answer.body["diagnostics"] == {"audit_rows": rows}
    media_bindings.follow_until(stored)
    remaining = 100_000 - rows * 40
    assert isinstance(media_store.upload_refusal(stored, remaining + 1, "clip.mp4", "source"), str)
    assert media_store.upload_refusal(stored, remaining, "clip.mp4", "source") is None


@pytest.mark.parametrize("cause", ["withdrawn", "no audit position", "side table generation", "store read error",
                                   "placement changed"])
def test_an_upload_whose_total_cannot_be_read_now_is_admitted_as_unknown_without_a_rebuild(
        stored, selected_store, store_thread, monkeypatch, cause):
    """Catches an upload refused, or a rebuild started on a request thread, when the projection cannot count now:
    the upload is admitted and offload's own admission decides later."""
    allow(selected_store, stored, 1_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(3), size=400)
    if cause == "withdrawn":
        media_bindings.withdraw(stored)
    elif cause == "no audit position":  # as a pooled vault's projection from file mode records none
        with closing(media_jobs.MediaJobStore(stored)._connect()) as conn, conn:
            media_bindings._record(conn, dataclasses.replace(checkpoint_of(stored), seq=None))
    elif cause == "side table generation":
        with closing(media_jobs.MediaJobStore(stored)._connect()) as conn, conn:
            media_bindings._put_meta(conn, media_bindings._SIDE, checkpoint_of(stored).generation + 1)
    else:
        error = (sqlite3.OperationalError("disk I/O error") if cause == "store read error"
                 else trash_metadata.PlacementChanged("a Trash placement changed while the suffix read it"))

        def unreadable(*_args, **_kwargs):
            raise error
        monkeypatch.setattr(media_bindings, "_derive_round", unreadable)
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("an upload started a rebuild"))

    assert media_store.upload_refusal(stored, 900, "clip.mp4", "source") is None


def test_a_ticket_answered_busy_before_its_body_keeps_the_ticket(stored, selected_store, store_thread, upload_env):
    """Catches a busy answer that spends the upload link: the uploader is told to retry, so the same link must
    still work once the projection has followed, and then decide on the exact total."""
    import httpx

    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    rows = media_bindings.UPLOAD_SUFFIX_ROWS + 4
    bind(store_thread, range(rows), size=40)
    token = _prepare(upload_env)["token"]
    remaining = 100_000 - rows * 40

    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upload_env[-1]),
                                     base_url="https://capture.example") as client:
            return await client.post("/upload", content=b"--part\r\n", headers={
                "Authorization": "Bearer " + token, "Content-Type": "multipart/form-data; boundary=part",
                "Content-Length": str(remaining + 1 + server_transfer._FORM_OVERHEAD_BYTES)})

    busy = asyncio.run(send())
    media_bindings.follow_until(stored)
    refused = asyncio.run(send())

    assert busy.status_code == 503, busy.text
    assert busy.json()["code"] == media_store.STORE_BUSY_CODE and int(busy.headers["Retry-After"]) >= 1
    assert "handoff_spent" not in busy.json()
    assert refused.status_code == 413, refused.text
    assert refused.json()["code"] == media_allowance.MEDIA_ALLOWANCE_EXCEEDED


def test_a_ticket_file_that_arrives_during_a_large_backlog_is_held_as_unknown(
        stored, selected_store, store_thread, upload_env):
    """Catches a busy answer once the file has arrived: the link is spent by then, so the uploader would have to
    request a new link and send the file again, though offload checks the allowance before any byte is stored."""
    import httpx

    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    rows = media_bindings.UPLOAD_SUFFIX_ROWS + 4
    bind(store_thread, range(rows), size=40)
    data = b"a picture that a person took"
    descriptor = _prepare(upload_env, data, lane="evidence")

    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upload_env[-1]),
                                     base_url="https://capture.example") as client:
            return await client.post("/upload", headers={"Authorization": "Bearer " + descriptor["token"]},
                                     files={"file": ("photo.png", data, "image/png")},
                                     data={"hold": "1", "lane": "evidence"})

    held = asyncio.run(send())

    assert held.status_code == 201, held.text
    assert lag_of(stored) == rows


def test_concurrent_upload_checks_at_one_audit_head_derive_the_suffix_once(
        stored, selected_store, store_thread, monkeypatch):
    """Catches each concurrent upload deriving the same audit suffix on its own request thread: a burst of uploads
    during a backlog would each read every page that the suffix names. The second check joins the first's
    derivation, and both decide on it."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(20), size=1_000)
    derive, derivations = media_bindings._derive_round, []
    deriving, joined = threading.Event(), threading.Event()

    def parked(*args, **kwargs):
        derivations.append(args[4])
        deriving.set()
        assert joined.wait(30), "the second check derived the suffix itself"
        return derive(*args, **kwargs)

    class Joined(concurrent.futures.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    monkeypatch.setattr(media_bindings, "_derive_round", parked)
    monkeypatch.setattr(media_bindings, "Future", Joined)

    def second():
        assert deriving.wait(30)
        return media_bindings.head_total(stored)

    first, later = run_beside(lambda: media_bindings.head_total(stored), second)

    assert len(derivations) == 1
    assert (first.state, first.used_bytes) == (later.state, later.used_bytes) == (media_bindings.COUNTED, 20 * 1_000)


# Tasks 3.1 and 3.2: offload in store mode.

@pytest.mark.parametrize("versions", [100, 1_000])
def test_offload_reads_no_note_and_replays_a_bounded_suffix_while_it_holds_the_boundary(
        stored, selected_store, store_thread, monkeypatch, versions):
    """Catches the owner census walking every note under the boundary at each hold, and a hold that replays an
    unbounded audit suffix: 600 saves land while the bytes go to the store, between admission and publication."""
    assert media_bindings.recover(stored)
    bind(store_thread, range(versions), size=10)
    path = stored_original(stored, store_thread)
    monkeypatch.setattr(media_allowance, "reference_usage", lambda *a, **k: pytest.fail("a census walked the notes"))
    monkeypatch.setattr(media_allowance, "bound_references", lambda *a, **k: pytest.fail("a census walked the notes"))
    replayed: list[int] = []
    derive = media_bindings._derive_round

    def counted(root, conn, view, paths, selected, **kwargs):
        paths = tuple(paths)
        if mutation_lock.current_thread_holds_boundary():
            replayed.append(len(paths))
        return derive(root, conn, view, paths, selected, **kwargs)

    monkeypatch.setattr(media_bindings, "_derive_round", counted)
    upload = media_store.FilesystemStore.upload

    def saves_land(*args, **kwargs):
        bind(store_thread, range(600), size=1, prefix="during-upload")
        with read.snapshot(stored, join_request=False) as view:
            last_write = view.connection.execute("SELECT revision FROM store_audit ORDER BY seq DESC LIMIT 1").fetchone()
            assert view.revision > last_write[0], "the derivation drain must run for the writes"
        return upload(*args, **kwargs)

    monkeypatch.setattr(media_store.FilesystemStore, "upload", saves_land)

    assert media_store.offload(stored, path) is not None
    assert replayed, "no hold counted the saves that landed before it"
    assert max(replayed) <= media_bindings.REPLAY_ROWS


def test_the_projection_counts_the_same_versions_as_the_census_after_writes_and_moves(
        stored, selected_store, store_thread):
    """A move must retire the old binding, and two filings of a single version count only once."""
    allow(selected_store, stored, 100)
    assert media_bindings.recover(stored)
    files = projector.Projector(stored, run=store_thread.run)
    original = f"{NOTES}/original.bin"
    shared = f"{NOTES}/shared.bin"
    moved = f"{NOTES}/moved.bin"
    original_body = counted_page(original, 30, "shared-version")
    shared_body = original_body.replace(original.encode(), shared.encode())

    def compare(expected):
        files.run_pass()
        assert media_bindings.follow_store(stored)
        total = media_bindings.head_total(stored)
        assert total.used_bytes == media_allowance.reference_usage(stored).used_bytes == expected

    put_page(store_thread, f"{original}.md", original_body)
    compare(30)
    put_page(store_thread, f"{shared}.md", shared_body)
    put_page(store_thread, f"{NOTES}/foreign.bin.md", counted_page(f"{NOTES}/foreign.bin", 60, "v1", store="foreign"))
    compare(30)

    def move(writer):
        new_body = original_body.replace(original.encode(), moved.encode())
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", moves=(
            write.PageMove(f"{original}.md", f"{moved}.md", body=new_body),)))

    store_thread.run(move)
    compare(30)

    put_page(store_thread, f"{shared}.md", shared_body.replace(b"binary_size: 30", b"binary_size: 31"))
    compare(None)

    def delete(writer):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=(
            write.PageDelete(f"{shared}.md"), write.PageDelete(f"{moved}.md"),)))

    store_thread.run(delete)
    compare(0)


def test_a_confirmed_old_version_counts_once_on_both_a_moved_page_and_a_sync_copy(
        stored, selected_store, store_thread):
    """Count live, displaced and Trash versions once, without taking an uncountable reference as zero."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    original = path.relative_to(stored).as_posix()
    companion = f"{original}.md"
    assert media_store.offload(stored, path) is not None
    old_version = read.owned_bytes(stored, companion)
    new_body = counted_page(original, 30, "new-version")
    old_page = f"{NOTES}/Older reference.md"
    outside_copy = stored / f"{NOTES}/Older reference.sync-conflict-20260101-120000-ABCDEFG.md"
    trash_original = path.with_name("other.png")
    trash_content = PICTURE_BYTES + b" distinct original"
    trash_original.write_bytes(trash_content)
    trash_rel = trash_original.relative_to(stored).as_posix()
    importer.Importer(stored, run=store_thread.run).import_paths([trash_rel])
    assert media_store.offload(stored, trash_original) is not None
    on_store_thread(store_thread, lambda: delete_file.delete_file(stored, path=trash_rel, confirm=True))

    put_page(store_thread, companion, new_body)
    put_page(store_thread, old_page, old_version)
    foreign = f"{NOTES}/foreign-reference.bin"
    put_page(store_thread, f"{foreign}.md", counted_page(foreign, 60, "v1", store="another-store"))
    outside_copy.write_bytes(old_version)
    reserved = stored / "Knowledge Base/_Governance/ignored.bin.md"
    reserved.parent.mkdir(exist_ok=True)
    reserved.write_bytes(counted_page(reserved.relative_to(stored).as_posix()[:-3], 99, "reserved"))
    assert media_bindings.rebuild(stored)
    files = projector.Projector(stored, run=store_thread.run)
    files.run_pass()

    total = media_bindings.head_total(stored)
    expected = len(PICTURE_BYTES) + len(trash_content) + 30
    assert total.used_bytes == media_allowance.reference_usage(stored).used_bytes == expected
    assert side_row(stored, old_page)["counted"] == 1
    assert side_row(stored, outside_copy.relative_to(stored).as_posix())["counted"] == 1

    changed = f"{NOTES}/extra.bin"
    conflicting = new_body.replace(original.encode(), changed.encode()).replace(b"binary_size: 30", b"binary_size: 31")
    for uncertain in (
        conflicting,
        b"---\nstored_object:\n  schema: 1\n---\n",
        new_body.replace(f"evidence_file: {original}\n".encode(), b""),
    ):
        put_page(store_thread, f"{changed}.md", uncertain)
        files.run_pass()
        assert media_bindings.follow_store(stored)
        assert media_bindings.head_total(stored).used_bytes is None
        assert media_allowance.reference_usage(stored).used_bytes is None


def test_the_allowance_follows_recopy_release_and_trash_recovery(stored, selected_store, store_thread):
    """Replacing a damaged pointer and retiring it must each leave only the versions the census counts."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    relative = path.relative_to(stored).as_posix()
    files = projector.Projector(stored, run=store_thread.run)

    def compare(expected):
        files.run_pass()
        assert media_bindings.follow_store(stored)
        assert media_bindings.head_total(stored).used_bytes == media_allowance.reference_usage(stored).used_bytes == expected

    first = media_store.offload(stored, path)
    assert first is not None
    compare(len(PICTURE_BYTES))

    values, _config = selected_store
    (Path(values["root"]) / first.object / first.version).write_bytes(b"damaged ciphertext")
    media_replicas.quarantine(stored, relative, first, level=media_replicas.CONTENT, failure="digest_mismatch")
    replacement = media_store.recopy(stored, path, first.store)
    assert replacement is not None and replacement != first
    compare(len(PICTURE_BYTES))
    [(filing, reference)] = media_bindings.reuse_versions(
        stored, hashlib.sha256(PICTURE_BYTES).hexdigest(), len(PICTURE_BYTES), replacement.key_version,
    )
    assert filing == relative
    assert originals.stored_reference(json.loads(reference)) == replacement

    media_store.forget_original(stored, path)
    compare(0)

    assert media_store.offload(stored, path) is not None
    trashed = on_store_thread(store_thread, lambda: delete_file.delete_file(stored, path=relative, confirm=True))
    compare(len(PICTURE_BYTES))

    restored = on_store_thread(store_thread, lambda: recover_from_trash.recover_from_trash(
        stored, trash_path=trashed.trash_path))
    assert restored.restored_path == relative
    compare(0)

    assert media_store.offload(stored, path) is not None
    trashed = on_store_thread(store_thread, lambda: delete_file.delete_file(stored, path=relative, confirm=True))
    compare(len(PICTURE_BYTES))
    trash = stored / trashed.trash_path
    trash_page = originals.sidecar_path(trash)
    for removed in (trash, trash_page, Path(f"{trash}{trash_metadata.METADATA_SUFFIX}")):
        removed.unlink(missing_ok=True)
    report = importer.Importer(stored, run=store_thread.run).sweep()
    trash_companion = trash_page.relative_to(stored).as_posix()
    assert trash_companion in report.held
    [item] = [item for item in held.list_held(stored) if item.path == trash_companion]
    on_store_thread(store_thread, lambda: held.resolve_held(
        stored, item.path, held.KEEP_MINE, why="Empty this Trash entry", seen=item.item_version))
    compare(0)


@pytest.mark.parametrize("phase", ["admission", "publication", "scan"])
def test_a_save_commits_while_the_owner_total_is_being_read(stored, selected_store, store_thread, monkeypatch, phase):
    """Catches an owner-total read that holds the mutation boundary: a person's save waits behind it, as it did
    behind the census for the whole walk of the notes."""
    if phase == "scan":
        allow(selected_store, stored, 1)  # an allowance refusal, so that the scan reads the total
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    if phase == "scan":
        with pytest.raises(media_store.MediaStoreError):
            media_store.offload(stored, path)
    parked, release, uploaded = threading.Event(), threading.Event(), threading.Event()
    upload = media_store.FilesystemStore.upload

    def mark_upload(*args, **kwargs):
        uploaded.set()
        return upload(*args, **kwargs)

    monkeypatch.setattr(media_store.FilesystemStore, "upload", mark_upload)
    # Admission and the scan read the total at the head; publication first follows, after the bytes are stored.
    target = "follow_until" if phase == "publication" else "head_total"
    real = getattr(media_bindings, target)

    def park(*args, **kwargs):
        if (phase != "publication" or uploaded.is_set()) and not parked.is_set():
            parked.set()
            release.wait(60)
        return real(*args, **kwargs)

    monkeypatch.setattr(media_bindings, target, park)
    work = media_store.enqueue_offloads if phase == "scan" else (lambda root: media_store.offload(root, path))
    worker = threading.Thread(target=work, args=(stored,), daemon=True)
    worker.start()
    assert parked.wait(60), "the owner total was never read"
    saved = []

    def save():
        def governed(_writer):
            # A served store's lease check requires the writing thread to hold the vault boundary.
            with media_store._guard(stored, "test_governed_save"), library_scope():
                saved.append(preserve.preserve(stored, scope="Test", category="landed", filename="landed.txt",
                                               content="A note that a person saved while media moved to the store."))
        store_thread.run(governed)

    try:
        run_beside(save, timeout=10)
    finally:
        release.set()
        worker.join(60)
    assert saved and read.owned_bytes(stored, saved[0].sidecar_path)


def scannable_original(stored, store_thread):
    """An original whose companion the projector has written to the vault, where the offload scan's walk finds it."""
    path = stored_original(stored, store_thread)
    projector.Projector(stored, run=store_thread.run).run_pass()
    return path


def refused_and_unqueued(stored, path, code):
    """Leave the refusal row that the worker records for an original's current bytes, and no queued offload."""
    ledger = media_jobs.MediaJobStore(stored)
    with pytest.raises(media_store.MediaStoreError):
        media_store._require_allowance(ledger, originals.original_state(stored, path), code)
    with closing(ledger._connect()) as conn, conn:  # the import queued an offload; the scan must decide anew
        conn.execute("DELETE FROM jobs WHERE media_type = ?", (media_jobs.OFFLOAD_MEDIA_TYPE,))
    return ledger


def test_the_offload_scan_decides_an_allowance_refusal_before_the_hold_of_its_original(
        stored, selected_store, store_thread, monkeypatch):
    """Catches the allowance verdict (reuse selection and its ledger reads) running inside the scan's
    per-original hold: a save waits behind it, and, being re-entrant, it logs no hold of its own."""
    allow(selected_store, stored, 1 << 30)
    assert media_bindings.recover(stored)
    path = scannable_original(stored, store_thread)
    refused_and_unqueued(stored, path, media_allowance.MEDIA_ALLOWANCE_UNKNOWN)
    held_at_admission: list[bool] = []
    admission = media_store._offload_admission

    def record(*args, **kwargs):
        held_at_admission.append(mutation_lock.current_thread_holds_boundary())
        return admission(*args, **kwargs)

    monkeypatch.setattr(media_store, "_offload_admission", record)

    assert media_store.enqueue_offloads(stored) == 1  # the counted total admits what the unknown one refused

    assert held_at_admission == [False]


def test_the_offload_scan_does_not_admit_an_original_on_a_verdict_for_other_bytes(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a verdict that the scan decided before the hold being used for bytes that changed since: an original
    that the allowance refuses would be queued."""
    allow(selected_store, stored, 1)
    assert media_bindings.recover(stored)
    path = scannable_original(stored, store_thread)
    ledger = refused_and_unqueued(stored, path, media_allowance.MEDIA_ALLOWANCE_EXCEEDED)
    read = media_store.original_state

    def other_bytes_until_the_hold(*args, **kwargs):
        snapshot = read(*args, **kwargs)
        # The bytes at the walk's and the scan's own reads are not the bytes that the refusal row names.
        return snapshot if mutation_lock.current_thread_holds_boundary() else dataclasses.replace(
            snapshot, binary_sha256="0" * 64)

    monkeypatch.setattr(media_store, "original_state", other_bytes_until_the_hold)

    assert media_store.enqueue_offloads(stored) == 0

    assert ledger.get_by_binary(path, media_type=media_jobs.OFFLOAD_MEDIA_TYPE) is None


def unqueued_originals(stored, store_thread, count):
    """`count` real originals that no store holds, each with the companion that the importer wrote, none queued."""
    paths = [f"{NOTES}/unreferenced-{number}.png" for number in range(count)]
    for number, rel in enumerate(paths):
        (stored / rel).write_bytes(PICTURE_BYTES + bytes([number]))
    importer.Importer(stored, run=store_thread.run).import_paths(paths)
    projector.Projector(stored, run=store_thread.run).run_pass()
    # The import queued each one; the scan must decide anew.
    with closing(media_jobs.MediaJobStore(stored)._connect()) as conn, conn:
        conn.execute("DELETE FROM jobs WHERE media_type = ?", (media_jobs.OFFLOAD_MEDIA_TYPE,))
    return paths


def plain_notes(store_thread, count, *, first=0):
    for number in range(first, first + count):
        put_page(store_thread, f"{NOTES}/plain-{number}.md", b"A note that binds no original.\n")


def test_a_page_that_breaks_its_binding_does_not_send_the_offload_scan_through_every_note(
        stored, selected_store, store_thread, monkeypatch):
    """Catches an offload scan that, once any page holds a binding the projection cannot resolve, walks and parses
    every note on every pass because the candidate read took that page as a stale projection, and a scan that
    then drops an original whose companion the projection flags while the walk still finds it."""
    allow(selected_store, stored, 1 << 30)
    assert media_bindings.recover(stored)
    originals_rel = unqueued_originals(stored, store_thread, 3)
    plain_notes(store_thread, 20)
    # A page that names an original but carries no digest for it.
    put_page(store_thread, f"{NOTES}/card-a.md", f"---\nevidence_file: {NOTES}/a.json\n---\nA.\n".encode())
    # A page that names a real original with its digest, but is not that original's companion.
    data = (stored / originals_rel[0]).read_bytes()
    put_page(store_thread, f"{NOTES}/card-b.md",
             (f"---\nevidence_file: {originals_rel[0]}\nbinary_sha256: {hashlib.sha256(data).hexdigest()}\n"
              f"binary_size: {len(data)}\n---\nB.\n").encode())
    # A real companion whose recovery reference is malformed: flagged, and still its original's companion.
    companion = originals_rel[1] + ".md"
    put_page(store_thread, companion,
             (stored / companion).read_bytes().replace(b"\n---\n", b"\nstored_object:\n  schema: 1\n---\n", 1))
    media_bindings.follow_until(stored)
    with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
        assert {path for path, _reason in media_bindings.flagged_pages(conn, limit=10)} == {
            f"{NOTES}/card-a.md", f"{NOTES}/card-b.md", companion}
    walked = sorted(snapshot.path.name for snapshot in media_store.bound_originals(stored))
    pages_read: list[str] = []
    read_page = reserved_paths.read_generic_bytes

    def reading(vault, rel, *args, **kwargs):
        pages_read.append(rel)
        return read_page(vault, rel, *args, **kwargs)

    monkeypatch.setattr(reserved_paths, "read_generic_bytes", reading)

    scanned = sorted(snapshot.path.name for snapshot in media_store._offload_candidates(stored))

    assert scanned == walked == sorted(Path(rel).name for rel in originals_rel)
    # The walk would read every note; the scan reads none that binds nothing.
    assert not [rel for rel in pages_read if Path(rel).name.startswith("plain-")]


def test_the_offload_scan_reads_only_the_unreferenced_bindings_of_an_archive_with_no_pool(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a scan that walks every note of a store-mode archive, whose projection is current, because the
    archive holds no shared pool: each pass then read every page, and resolved each binding three times."""
    allow(selected_store, stored, 1 << 30)
    assert media_bindings.recover(stored)
    originals_rel = unqueued_originals(stored, store_thread, 3)
    plain_notes(store_thread, 4)
    assert not original_pool.enabled(stored)
    pages_read: list[str] = []
    resolved: list[tuple[str, bool]] = []
    read_page, resolve = reserved_paths.read_generic_bytes, media_store.original_state

    def reading(vault, rel, *args, **kwargs):
        pages_read.append(rel)
        return read_page(vault, rel, *args, **kwargs)

    def resolving(vault, path, *args, **kwargs):
        resolved.append((Path(path).relative_to(stored).as_posix() if Path(path).is_absolute() else str(path),
                         mutation_lock.current_thread_holds_boundary()))
        return resolve(vault, path, *args, **kwargs)

    monkeypatch.setattr(reserved_paths, "read_generic_bytes", reading)
    monkeypatch.setattr(media_store, "original_state", resolving)

    assert media_store.enqueue_offloads(stored) == 3

    companions = {rel + ".md" for rel in originals_rel}
    assert set(pages_read) <= companions
    # Outside the boundary the scan resolves each binding once; its hold reads that original again.
    assert Counter(resolved) == Counter({(rel, held): 1 for rel in originals_rel for held in (False, True)})
    reads_before = len(pages_read)

    plain_notes(store_thread, 4, first=4)  # twice the notes, the same bindings
    pages_read.clear()
    media_store.enqueue_offloads(stored)

    assert len(pages_read) == reads_before


def test_a_bounded_offload_scan_covers_every_unreferenced_binding_over_its_passes(
        stored, selected_store, store_thread):
    """Catches a bounded pass that starts over at the first binding each time, or skips the rows behind its limit."""
    allow(selected_store, stored, 1 << 30)
    assert media_bindings.recover(stored)
    originals_rel = unqueued_originals(stored, store_thread, 5)
    ledger = media_jobs.MediaJobStore(stored)

    def queued():
        with closing(ledger._connect(readonly=True)) as conn:
            return {row[0] for row in conn.execute(
                "SELECT binary_rel FROM jobs WHERE media_type = ?", (media_jobs.OFFLOAD_MEDIA_TYPE,))}

    passes = [media_store.enqueue_offloads(stored, limit=2) for _ in range(3)]

    assert passes == [2, 2, 1]
    assert queued() == set(originals_rel)
    assert ledger.offload_scan_cursor() == ""  # the third pass reached the end, so the next one starts over


# Tasks 2.4, 2.7 and 3.6: a total that is not known now.

def test_offload_waits_if_publication_loses_its_total_stamp(stored, selected_store, store_thread, monkeypatch):
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    ledger = media_jobs.MediaJobStore(stored)
    publish = media_store._publishing

    def without_stamp(vault, operation, unit, **kwargs):
        with closing(ledger._connect()) as conn, conn:
            before = media_bindings.checkpoint(conn)
            assert conn.execute("DELETE FROM meta WHERE key = ?", (media_bindings._TOTAL,)).rowcount == 1
        assert before.complete and checkpoint_of(stored) == before
        return publish(vault, operation, unit, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(media_store, "_publishing", without_stamp)
        with pytest.raises(media_store.MediaStoreError) as returned:
            media_store.offload(stored, path)

    assert returned.value.code == media_store.STORE_BUSY_CODE
    assert media_bindings.head_total(stored).state == media_bindings.WAIT
    assert media_store.original_state(stored, path).reference is None
    assert media_bindings.recover(stored)
    assert media_store.offload(stored, path) is not None


def test_an_offload_that_meets_a_projection_needing_a_rebuild_returns_its_job_and_records_the_wait(
        stored, selected_store, store_thread, caplog):
    """Catches a projection that is not current spending the job's attempt or refusing it, and a wait that no log
    shows: the job returns busy, its first wait stays on its row, and publication logs the whole wait."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    ledger = media_jobs.MediaJobStore(stored)
    media_store.enqueue_offload(stored, path)
    job = ledger.claim_next()
    media_bindings.withdraw(stored)

    with pytest.raises(media_store.MediaStoreError) as returned:
        media_store.offload(stored, path, job=job)

    assert returned.value.code == media_store.STORE_BUSY_CODE
    with closing(ledger._connect(readonly=True)) as conn:
        since, waits = conn.execute("SELECT offload_wait_since, offload_waits FROM jobs WHERE id = ?",
                                    (job.id,)).fetchone()
    assert since is not None and waits == 1
    assert media_bindings.recover(stored)
    caplog.clear()  # Count only the publication's log; a shard already logging INFO also captured the return.
    with caplog.at_level("INFO"):
        assert media_store.offload(stored, path, job=job) is not None
    with closing(ledger._connect(readonly=True)) as conn:
        assert tuple(conn.execute("SELECT offload_wait_since, offload_waits FROM jobs WHERE id = ?",
                                  (job.id,)).fetchone()) == (None, 0)
    waits_logged = [record for record in caplog.records if "media_offload_wait" in record.getMessage()]
    assert len(waits_logged) == 1


def test_the_media_worker_refunds_the_attempt_while_the_projection_needs_rebuilding(
        stored, selected_store, store_thread, monkeypatch, tmp_path):
    """A waiting offload returns to its queue with all of its attempts available."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    ledger = media_jobs.MediaJobStore(stored)
    ledger.retire_ocr(path, "image")
    job_id = ledger.enqueue(media_jobs.MediaJob(
        path, path.with_name(f"{path.name}.md"), media_jobs.OFFLOAD_MEDIA_TYPE,
        do_ocr=False, do_offload=True,
    ))
    media_bindings.withdraw(stored)
    stop_writer()
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        put_page(store_thread, f"{NOTES}/owed-derivation.md", b"# A note awaiting derivation\n")
    entered, release = threading.Event(), threading.Event()
    derive = derivation._derive

    def pending(*args):
        entered.set()
        assert release.wait(45)
        return derive(*args)

    monkeypatch.setattr(derivation, "_derive", pending)
    draining = threading.Thread(
        target=store_thread.run, args=(lambda writer: derivation.drain(stored, writer),), daemon=True)
    draining.start()

    try:
        assert entered.wait(30), "the store must have a real derivation to drain"
        run_media_child(stored, tmp_path / "media-logs")
    finally:
        release.set()
        draining.join(40)
    assert not draining.is_alive()

    with closing(ledger._connect(readonly=True)) as conn:
        returned = conn.execute("SELECT state, attempts, returns, offload_waits FROM jobs WHERE id = ?",
                                (job_id,)).fetchone()
    assert tuple(returned) == (media_jobs.PENDING, 0, 1, 1)
    assert not checkpoint_of(stored).complete
    assert path.is_file()


def test_the_media_worker_reads_a_failed_rebuild_from_the_ledger(
        stored, selected_store, store_thread, monkeypatch, tmp_path):
    """The worker reads the named failure from the ledger, not from the process that recorded it."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    ledger = media_jobs.MediaJobStore(stored)
    ledger.retire_ocr(path, "image")
    job_id = ledger.enqueue(media_jobs.MediaJob(
        path, path.with_name(f"{path.name}.md"), media_jobs.OFFLOAD_MEDIA_TYPE,
        do_ocr=False, do_offload=True,
    ))
    note = f"{NOTES}/cannot-read.md"

    def cannot_read(_root, reading):
        reading[:] = [note]
        raise OSError("the note could not be read")

    with monkeypatch.context() as unreadable:
        unreadable.setattr(media_bindings, "_left_out", cannot_read)
        assert media_bindings.rebuild(stored) is False
    put_page(store_thread, f"{NOTES}/after-failure.md", b"# A new note\n")
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("an unrelated save triggered a rebuild"))
    assert not media_bindings.recover(stored)
    stop_writer()

    run_media_child(stored, tmp_path / "media-logs")

    with closing(ledger._connect(readonly=True)) as conn:
        state, reason = conn.execute("SELECT state, last_error FROM jobs WHERE id = ?", (job_id,)).fetchone()
    assert state == media_jobs.FAILED and media_allowance.MEDIA_ALLOWANCE_UNKNOWN in reason
    entries, _ = media_store.offload_refusals(stored)
    assert any(item.get("blocked_by") == [{"path": note, "reason": "the note could not be read"}] for item in entries)


def test_a_note_the_projection_cannot_count_refuses_offload_by_name_until_a_save_fixes_it(
        stored, selected_store, store_thread, monkeypatch, tmp_path):
    """Catches an uncountable note that the total skips (an offload past the allowance) or that only a rebuild
    clears: the refusal names the note, and the save that fixes it makes the total known through the follow."""
    assert media_bindings.recover(stored)
    broken = f"{NOTES}/broken-reference.md"
    put_page(store_thread, broken, b"---\nstored_object:\n  schema: 1\n---\nAn owner's hand edit.\n")
    path = stored_original(stored, store_thread)
    assert media_bindings.follow_store(stored)
    ledger = media_jobs.MediaJobStore(stored)
    ledger.retire_ocr(path, "image")
    job_id = ledger.enqueue(media_jobs.MediaJob(
        path, originals.sidecar_path(path), media_jobs.OFFLOAD_MEDIA_TYPE, do_ocr=False, do_offload=True,
    ))
    stop_writer()

    run_media_child(stored, tmp_path / "media-logs")

    with closing(ledger._connect(readonly=True)) as conn:
        state, reason = conn.execute("SELECT state, last_error FROM jobs WHERE id = ?", (job_id,)).fetchone()
    assert state == media_jobs.FAILED and media_allowance.MEDIA_ALLOWANCE_UNKNOWN in reason
    entries, _ = media_store.offload_refusals(stored)
    assert any(blocker.get("path") == broken for item in entries for blocker in item.get("blocked_by", ()))
    assert checkpoint_of(stored).complete
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("the fix waited for a rebuild"))
    put_page(store_thread, f"{NOTES}/unrelated.md", b"# An unrelated note\n")
    with pytest.raises(media_store.MediaStoreError) as still_refused:
        media_store.offload(stored, path)
    assert still_refused.value.code == "MEDIA_ALLOWANCE_UNKNOWN"
    assert side_row(stored, broken)["counted"] == 0
    put_page(store_thread, broken, b"---\ntitle: fixed\n---\nAn owner's hand edit, fixed.\n")
    assert media_store.offload(stored, path) is not None


def test_a_page_nested_too_deep_to_read_is_named_in_the_total_instead_of_stopping_the_follow(
        stored, selected_store, store_thread):
    """Catches front matter nested past the parser's depth limit taken for a race: every follow would lag at that
    page, and the total would neither count it nor name it. A save accepts such a page, because only the
    projection's parser, which refuses duplicate keys, builds each nested mapping by recursion."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    rel = f"{NOTES}/nested.bin.md"
    depth = 300  # within the default recursion limit for the save's own walk on every supported Python
    put_page(store_thread, rel, b"---\nstored_object: " + b"{a: " * depth + b"1" + b"}" * depth + b"\n---\n")

    # Frames per nesting level differ between Python versions, so a fixed depth cannot sit past the parser's limit
    # and within the save's on all of them. The follow's own calls fit in ``depth`` more frames; the parser's
    # nesting, at one frame or more per level, does not.
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack()) + depth)
    try:
        followed = media_bindings.follow_until(stored)
    finally:
        sys.setrecursionlimit(limit)

    row = side_row(stored, rel)
    assert followed.state == media_bindings.HEAD
    assert (row["counted"], row["flagged"]) == (0, 1), row["reason"]
    head = media_bindings.head_total(stored)
    assert head.state == media_bindings.UNKNOWN
    assert [path for path, _reason in head.blockers] == [rel]


def test_a_bound_page_edited_to_lose_its_binding_keeps_the_total_unknown(stored, selected_store, store_thread):
    """Catches a page whose edit removed its stored-object reference after the original was stored: the total would
    count it as a page that never named an original, and an upload would then be admitted on a total that has
    lost that original's bytes. The total stays unknown, naming the page, until a save restores the binding."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    assert media_bindings.follow_store(stored)
    companion = originals.sidecar_path(path).relative_to(stored).as_posix()
    assert media_bindings.head_total(stored).state == media_bindings.COUNTED

    put_page(store_thread, companion, b"---\ntitle: an owner's edit\n---\n")
    assert media_bindings.follow_store(stored)

    head = media_bindings.head_total(stored)
    assert head.state == media_bindings.UNKNOWN
    assert [blocked for blocked, _reason in head.blockers] == [companion]


def test_a_rebuild_keeps_the_original_a_page_lost_so_a_later_edit_cannot_forget_it(stored, selected_store, store_thread):
    """Catches a rebuild that reads a bound page without its earlier binding: a page edited to a broken reference
    would get an unknown row that names no original, and the next edit that drops the reference would then leave
    the total counted with that original's bytes gone. The unknown row names the original, so the total stays
    unknown until a save restores the binding."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    assert media_bindings.follow_store(stored)
    companion = originals.sidecar_path(path).relative_to(stored).as_posix()
    assert media_bindings.head_total(stored).state == media_bindings.COUNTED
    bound = originals.sidecar_path(path).with_suffix("").relative_to(stored).as_posix()

    put_page(store_thread, companion, b"---\nstored_object:\n  schema: 1\n---\n")
    assert media_bindings.rebuild(stored)
    row = side_row(stored, companion)
    assert (row["counted"], row["flagged"], row["binary_rel"]) == (0, 1, bound), row["reason"]

    put_page(store_thread, companion, b"---\ntitle: an owner's edit\n---\n")
    assert media_bindings.follow_store(stored)

    head = media_bindings.head_total(stored)
    assert head.state == media_bindings.UNKNOWN
    assert [blocked for blocked, _reason in head.blockers] == [companion]


def stuck_reading(monkeypatch, page):
    """Make every read of ``page`` by the projection fail, as a page whose stored bytes cannot be read does."""
    classify = media_bindings.classify

    def unreadable(vault, rel, data, **kwargs):
        if rel == page:
            raise PermissionError("the page's bytes cannot be read")
        return classify(vault, rel, data, **kwargs)

    monkeypatch.setattr(media_bindings, "classify", unreadable)


def frozen_clock(monkeypatch) -> list[float]:
    """Hold the stall clock at its current time; the test moves it by changing the returned list's one item."""
    now = [media_bindings._now()]
    monkeypatch.setattr(media_bindings, "_now", lambda: now[0])
    return now


def test_a_follow_stuck_on_one_page_names_it_until_the_page_can_be_read(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a follow that lags on one unreadable page forever: offload would wait and refund its attempt on every
    pass, uploads would be answered busy once saves pile up past the upload bound, and nothing would name the page.
    Once the page can be read again, the follow passes it and the total counts without a rebuild."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_bindings.follow_store(stored)
    stuck = f"{NOTES}/unreadable.bin.md"
    put_page(store_thread, stuck, counted_page(f"{NOTES}/unreadable.bin", 30, "v-unreadable"))
    saves_after = media_bindings.UPLOAD_SUFFIX_ROWS + 4
    bind(store_thread, range(saves_after), size=1)
    now = frozen_clock(monkeypatch)

    with monkeypatch.context() as failing:
        stuck_reading(failing, stuck)
        for _ in range(media_bindings.STALL_PASSES - 1):
            assert media_bindings.follow(stored).stalled == ()
        assert isinstance(media_store.upload_refusal(stored, 10, "clip.mp4", "source", before_body=True),
                          media_store.UploadBusy)
        now[0] += media_bindings.STALL_SECONDS
        followed = media_bindings.follow(stored)

        assert followed.state == media_bindings.LAGGING
        assert followed.stalled == ((stuck, "the page's bytes cannot be read"),)
        with pytest.raises(media_store.MediaStoreError) as refused:
            media_store.offload(stored, path)
        assert refused.value.code == media_allowance.MEDIA_ALLOWANCE_UNKNOWN
        entries, _ = media_store.offload_refusals(stored)
        assert [blocker["path"] for item in entries for blocker in item.get("blocked_by", ())] == [stuck]
        assert media_store.upload_refusal(stored, 10, "clip.mp4", "source", before_body=True) is None

    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("the fix waited for a rebuild"))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    assert media_bindings.head_total(stored).used_bytes == 30 + saves_after
    assert media_store.offload(stored, path) is not None


@pytest.mark.parametrize(("passes", "seconds"), [
    pytest.param(media_bindings.STALL_PASSES * 3, media_bindings.STALL_SECONDS - 1, id="many passes, short time"),
    pytest.param(media_bindings.STALL_PASSES - 1, media_bindings.STALL_SECONDS * 3, id="few passes, long time"),
])
def test_a_follow_that_lags_briefly_waits_without_naming_the_page(
        stored, selected_store, store_thread, monkeypatch, passes, seconds):
    """Catches a race that settles on its own (a Trash placement the projector has not moved yet, a page replaced
    mid-read) reported to the owner as an unreadable page and refused instead of waited for."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_bindings.follow_store(stored)
    racing = f"{NOTES}/racing.bin.md"
    put_page(store_thread, racing, counted_page(f"{NOTES}/racing.bin", 30, "v-racing"))
    now = frozen_clock(monkeypatch)

    with monkeypatch.context() as failing:
        stuck_reading(failing, racing)
        assert media_bindings.follow(stored).stalled == ()
        now[0] += seconds
        for _ in range(passes - 2):
            assert media_bindings.follow(stored).stalled == ()
        # Offload's own follow is the last pass.
        with pytest.raises(media_store.MediaStoreError) as waited:
            media_store.offload(stored, path)

    assert waited.value.code == media_store.STORE_BUSY_CODE
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_follow_whose_publication_the_ledger_refuses_waits_then_names_the_media_ledger(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a publication error that is not a race, such as cache rows that disagree about one original, raised
    out of offload as an unclassified failure that spends the job's attempt instead of returning it to wait. Once the
    stall stands, it also catches the stall naming the round's pages, which read cleanly: the owner would look for a
    fault in notes that have none, while the ledger's own reason went unshown."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    bind(store_thread, range(media_bindings.REPLAY_ROWS + 50), size=1)
    before = checkpoint_of(stored)
    now = frozen_clock(monkeypatch)
    refusal = "physical cache rows disagree about one original"

    def cache_disagrees(*_args, **_kwargs):
        raise ValueError(refusal)

    with monkeypatch.context() as refusing:
        refusing.setattr(media_bindings, "_write_round", cache_disagrees)
        # Offload's own follow is the first pass.
        with pytest.raises(media_store.MediaStoreError) as waited:
            media_store.offload(stored, path)
        assert waited.value.code == media_store.STORE_BUSY_CODE
        assert checkpoint_of(stored) == before
        for _ in range(media_bindings.STALL_PASSES - 2):
            assert media_bindings.follow(stored).stalled == ()
        now[0] += media_bindings.STALL_SECONDS
        followed = media_bindings.follow(stored)

        assert followed.stalled == ((media_bindings.MEDIA_LEDGER, refusal),)
        with pytest.raises(media_store.MediaStoreError) as refused:
            media_store.offload(stored, path)
        assert refused.value.code == media_allowance.MEDIA_ALLOWANCE_UNKNOWN
        entries, _ = media_store.offload_refusals(stored)
        assert [(blocker["path"], blocker["reason"]) for item in entries for blocker in item.get("blocked_by", ())] \
            == [(media_bindings.MEDIA_LEDGER, refusal)]

    assert media_store.offload(stored, path) is not None


def test_a_follow_whose_store_read_fails_outside_any_page_names_the_vault_store(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a stall whose read error carries no file and arrives after every page was read, such as a ledger or
    snapshot error, naming the round's pages: they read cleanly, so the owner would look for a fault in notes that
    have none."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(8), size=1)
    now = frozen_clock(monkeypatch)
    failure = "disk I/O error"

    def read_fails(*_args, **_kwargs):
        raise sqlite3.OperationalError(failure)

    with monkeypatch.context() as failing:
        failing.setattr(media_bindings, "_affected_bindings", read_fails)
        for _ in range(media_bindings.STALL_PASSES - 1):
            assert media_bindings.follow(stored).stalled == ()
        now[0] += media_bindings.STALL_SECONDS
        followed = media_bindings.follow(stored)

    assert followed.stalled == ((media_bindings.VAULT_STORE, failure),)
    assert media_bindings.follow(stored).state in {media_bindings.HEAD, media_bindings.ADVANCED}


def test_a_different_custody_seam_can_fail_without_withdrawing_the_media_projection(
        stored, selected_store, store_thread, monkeypatch):
    assert media_bindings.recover(stored)
    before = checkpoint_of(stored)
    monkeypatch.setattr(freshness, "_custody_seams", dict(freshness._custody_seams))
    media_store.register_path_custody()

    def broken(*_args):
        raise OSError("another projection could not apply its receipt")

    freshness.register_custody_seam(freshness.CustodySeam(name="failed-test-projection", apply=broken))
    report = freshness.apply_receipt_paths(stored, changed=[f"{NOTES}/Alpha.md"])

    assert ("failed-test-projection", f"{NOTES}/Alpha.md") in report.mismatches
    assert checkpoint_of(stored) == before
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert media_bindings.current(stored, conn)


def test_the_first_sweep_counts_a_reference_written_while_the_service_was_stopped(
        stored, selected_store, store_thread, monkeypatch):
    """A disk edit enters the owner total through the store import and its audit row."""
    allow(selected_store, stored, 100)
    assert media_bindings.recover(stored)
    before = media_bindings.source_checkpoint(stored)[1]
    original = f"{NOTES}/offline.bin"
    companion = f"{original}.md"
    old_file = counted_page(original, 30, "offline-version")
    (stored / companion).write_bytes(old_file)

    sweep = importer.Importer(stored, run=store_thread.run).sweep
    result = sweep()
    assert companion in result.imported
    assert media_bindings.source_checkpoint(stored)[1] > before
    assert media_bindings.recover(stored, sweep=True)

    total = media_bindings.head_total(stored)
    assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 30)
    (stored / companion).write_bytes(counted_page(original, 50, "next-version"))
    assert companion in sweep().imported
    assert media_bindings.recover(stored)
    assert media_bindings.head_total(stored).used_bytes == 50

    (stored / companion).write_bytes(old_file)
    with monkeypatch.context() as paused:
        paused.setattr(media_bindings, "follow", lambda *_args, **_kwargs: media_bindings.Followed(media_bindings.LAGGING))
        assert companion in sweep().imported
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn)
    assert media_bindings.recover(stored)
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_restore_of_an_older_store_withdraws_the_projection_once_saves_pass_its_followed_row(
        stored, selected_store, store_thread, tmp_path):
    """Catches a projection that keeps counting a store restored from an older copy: once saves after the restore
    reach the followed audit position again, a follow that compared positions alone would count versions that the
    restored store no longer holds, and miss the ones saved since."""
    allow(selected_store, stored, 100)
    assert media_bindings.recover(stored)
    backup_path = tmp_path / "older-store.sqlite"
    with (closing(collection_connection.open_reader(collection_connection.store_path(stored))) as previous,
          closing(sqlite3.connect(backup_path)) as backup):
        previous.backup(backup)
    original = f"{NOTES}/reused-audit.bin"
    put_page(store_thread, f"{original}.md", counted_page(original, 40, "initial-version"))
    put_page(store_thread, f"{NOTES}/before-restore.md", b"# Saved before the restore\n")
    assert media_bindings.follow_store(stored)
    before = checkpoint_of(stored)
    assert media_bindings.head_total(stored).used_bytes == 40

    def restore(writer):
        with closing(sqlite3.connect(backup_path)) as backup:
            backup.backup(writer.handle.connection)

    store_thread.run(restore)
    assert media_bindings.source_checkpoint(stored)[1] < before.seq
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn, kind=media_bindings.CURSOR)
    assert media_bindings.head_total(stored).state == media_bindings.WAIT

    put_page(store_thread, f"{original}.md", counted_page(original, 15, "restored-version"))
    for number in range(2):
        put_page(store_thread, f"{NOTES}/after-restore-{number}.md", b"# Saved after the restore\n")
    assert media_bindings.source_checkpoint(stored)[1] > before.seq
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn, kind=media_bindings.CURSOR)
    assert media_bindings.head_total(stored).state == media_bindings.WAIT

    assert media_bindings.follow(stored).state == media_bindings.REBUILD
    assert not checkpoint_of(stored).complete
    assert media_bindings.recover(stored)
    total = media_bindings.head_total(stored)
    assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 15)


def test_a_schema_change_in_the_store_leaves_the_projection_current_without_a_rebuild(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a followed position that names the store's schema: an index build, a typed-storage migration or a
    store upgrade in the same database would then withdraw the projection, and offload would wait while a full
    rebuild walked every note again."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(2), size=10)
    assert media_bindings.follow_store(stored)

    def schema_version():
        with read.snapshot(stored, join_request=False) as view:
            return view.connection.execute("PRAGMA schema_version").fetchone()[0]

    cookie = schema_version()

    def create_indexed_collection(writer):
        # The generated vault already holds the writer suite's collection, so this one takes its own id and folder.
        text = indexed_text().replace(CID, "5f8e2a1c-3b7d-4c9e-8a6f-1d2e3f4a5b6c")
        with library_scope():
            writer.create_collection("Knowledge Base/Records/Indexed/_collection.md", text, why="create", scaffold=False)

    store_thread.run(create_indexed_collection)
    assert schema_version() != cookie
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("a schema change started a rebuild"))
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert media_bindings.current(stored, conn, kind=media_bindings.CURSOR)

    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert media_bindings.current(stored, conn, kind=media_bindings.ALLOWANCE)
    total = media_bindings.head_total(stored)
    assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 20)


def test_an_outside_page_that_keeps_changing_is_counted_on_the_next_sweep(
        stored, selected_store, store_thread, monkeypatch):
    """A raced outside read keeps the last complete projection until a later sweep can count the new version."""
    allow(selected_store, stored, 100)
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "first-version"))
    assert media_bindings.recover(stored)
    before = checkpoint_of(stored)
    assert media_bindings.head_total(stored).used_bytes == 20
    companion.write_bytes(counted_page(outside, 40, "next-version"))
    read_header = vault_module.read_frontmatter_header
    changes = []

    def change_while_reading(*args, **kwargs):
        header = read_header(*args, **kwargs)
        if b"next-version" in header:
            with companion.open("ab") as file:
                file.write(b"\nA concurrent edit.\n")
            changes.append(1)
        return header

    with monkeypatch.context() as racing:
        racing.setattr(vault_module, "read_frontmatter_header", change_while_reading)
        assert not media_bindings.check_outside(stored)
    assert len(changes) == 2
    assert checkpoint_of(stored) == before
    assert media_bindings.head_total(stored).used_bytes == 20

    assert media_bindings.check_outside(stored)
    assert media_bindings.head_total(stored).used_bytes == 40


def test_a_save_of_an_owned_page_can_land_during_the_outside_walk(
        stored, selected_store, store_thread, monkeypatch):
    """A write to a page on the audit trail does not block this census of files outside the store."""
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "outside-version"))
    assert media_bindings.recover(stored)
    edited = f"{NOTES}/Edit while counting.md"
    body = b"# Edit while counting\n"
    read_header = vault_module.read_frontmatter_header
    saved = False

    def save_during_the_walk(*args, **kwargs):
        nonlocal saved
        header = read_header(*args, **kwargs)
        if b"outside-version" in header and not saved:
            saved = True
            put_page(store_thread, edited, body)
            projector.Projector(stored, run=store_thread.run).run_pass()
        return header

    monkeypatch.setattr(vault_module, "read_frontmatter_header", save_during_the_walk)

    assert media_bindings.check_outside(stored)
    assert (stored / edited).read_bytes() == body
    assert checkpoint_of(stored).complete
    assert media_bindings.head_total(stored).used_bytes == 20


def test_the_sweeps_outside_walk_reads_no_page_while_a_request_runs(stored, selected_store, store_thread, monkeypatch):
    """Defect: every sweep walked the whole managed tree outside its bulk pass, so the walk never waited for requests
    and slowed each one that ran beside it (GIL)."""
    import time

    from evermatter import foreground_priority

    allow(selected_store, stored, 100)
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "first-version"))
    assert media_bindings.recover(stored)
    read_header, first_read = vault_module.read_frontmatter_header, []

    def stamping(*args, **kwargs):
        first_read.append(time.monotonic())
        return read_header(*args, **kwargs)

    monkeypatch.setattr(vault_module, "read_frontmatter_header", stamping)
    running, request_ended = threading.Event(), []

    def request():
        with foreground_priority.foreground():
            running.set()
            time.sleep(0.5)
            request_ended.append(time.monotonic())

    beside = threading.Thread(target=request, daemon=True)
    beside.start()
    assert running.wait(timeout=5)
    assert media_bindings.check_outside(stored)
    beside.join(timeout=5)

    assert first_read and first_read[0] >= request_ended[0]


def test_an_outside_change_is_counted_when_a_follow_publishes_during_the_walk(
        stored, selected_store, store_thread, monkeypatch):
    """Catches the sweep's check giving up whenever a follow publishes during its walk: under steady saves a follow
    publishes after each one, so a changed page outside the store would never be counted again."""
    allow(selected_store, stored, 100)
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "first-version"))
    assert media_bindings.recover(stored)
    companion.write_bytes(counted_page(outside, 40, "next-version"))
    edited = f"{NOTES}/Edit while counting.md"
    read_header = vault_module.read_frontmatter_header
    followed = []

    def save_and_follow_during_the_walk(*args, **kwargs):
        header = read_header(*args, **kwargs)
        if b"next-version" in header and not followed:
            put_page(store_thread, edited, b"# Edit while counting\n")
            followed.append(media_bindings.follow_until(stored).state)
        return header

    monkeypatch.setattr(vault_module, "read_frontmatter_header", save_and_follow_during_the_walk)

    assert media_bindings.check_outside(stored)
    assert followed == [media_bindings.HEAD]
    assert media_bindings.head_total(stored).used_bytes == 40


def test_the_drain_census_rebuild_publishes_when_a_follow_publishes_during_its_census(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a rebuild that gives up whenever a follow publishes during its census. The drain census rebuilds while
    the projection is current, and a follow publishes after each save, so under steady saves it would never publish."""
    allow(selected_store, stored, 100)
    bind(store_thread, range(2), size=10)
    assert media_bindings.recover(stored)
    confirm = media_bindings._confirm_pages
    followed = []

    def save_and_follow_during_the_census(*args, **kwargs):
        if not followed:
            put_page(store_thread, f"{NOTES}/saved-while-counting.bin.md",
                     counted_page(f"{NOTES}/saved-while-counting.bin", 15, "saved-while-counting"))
            followed.append(media_bindings.follow_until(stored).state)
        return confirm(*args, **kwargs)

    monkeypatch.setattr(media_bindings, "_confirm_pages", save_and_follow_during_the_census)
    with closing(media_jobs.MediaJobStore(stored)._connect()) as conn:
        assert media_bindings.rebuild(stored, drain=media_bindings.DrainSnapshot(conn))

    assert followed == [media_bindings.HEAD]
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    assert media_bindings.head_total(stored).used_bytes == 35


def test_a_rebuild_names_its_store_snapshot_and_releases_it_before_staging(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a rebuild whose store snapshot the WAL bound cannot name, or that holds it through staging and
    publication, which keeps every store commit made meanwhile in the WAL."""
    from evermatter.collection_store import connection as store_connection

    allow(selected_store, stored, 100)
    bind(store_thread, range(2), size=10)
    store = store_connection.store_path(stored).resolve()
    confirm, fill = media_bindings._confirm_pages, media_bindings._fill_staged
    pins = {}

    def note_census_pin(*args, **kwargs):
        pins["census"] = store_connection.oldest_pin(store)
        return confirm(*args, **kwargs)

    def note_staging_pin(*args, **kwargs):
        pins["staging"] = store_connection.oldest_pin(store)
        return fill(*args, **kwargs)

    monkeypatch.setattr(media_bindings, "_confirm_pages", note_census_pin)
    monkeypatch.setattr(media_bindings, "_fill_staged", note_staging_pin)
    assert media_bindings.rebuild(stored)

    assert pins["census"][1] == "media allowance"
    assert pins["staging"] is None
    assert media_bindings.head_total(stored).used_bytes == 20


def save_while_parked(stored, store_thread, monkeypatch, step, publish):
    """Park ``publish`` in its ledger transaction at its call of ``step``, then run a governed save under the vault
    mutation boundary. Returns whether the save committed while the publication stayed parked, and what the
    publication returned once released."""
    parked, release, saved = threading.Event(), threading.Event(), threading.Event()
    real = getattr(media_bindings, step)

    def park(*args, **kwargs):
        parked.set()
        assert release.wait(120), "the test never released the publication"
        return real(*args, **kwargs)

    def save():
        with writer_lease.get_manager().mutation_guard(stored, operation="test_save", holder_kind="command"):
            put_page(store_thread, f"{NOTES}/Saved while publishing.md", b"# Saved while publishing\n")
        saved.set()

    returned = []
    monkeypatch.setattr(media_bindings, step, park)
    publisher = threading.Thread(target=lambda: returned.append(publish()), daemon=True)
    saver = threading.Thread(target=save, daemon=True)
    publisher.start()
    try:
        assert parked.wait(120), "the publication never reached its transaction"
        saver.start()
        landed = saved.wait(15)
    finally:
        release.set()
        publisher.join(120)
    saver.join(120)
    monkeypatch.setattr(media_bindings, step, real)
    return landed, returned


def test_a_governed_save_commits_while_a_follow_publishes(stored, selected_store, store_thread, monkeypatch):
    """Catches a follow publication that holds the vault mutation boundary in store mode: every governed save would
    wait for each round's ledger transaction. The round still publishes once the save has moved the audit head."""
    allow(selected_store, stored, 100_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(3), size=10)

    landed, returned = save_while_parked(stored, store_thread, monkeypatch, "_write_round",
                                         lambda: media_bindings.follow(stored))

    assert landed
    assert [followed.state for followed in returned] == [media_bindings.HEAD]
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_governed_save_commits_while_a_rebuild_swaps_its_tables(stored, selected_store, store_thread, monkeypatch):
    """Catches a staged swap that holds the vault mutation boundary in store mode: every governed save would wait for
    the rename transaction. The swap still publishes at the audit row that it read before the save."""
    allow(selected_store, stored, 100_000)
    bind(store_thread, range(3), size=10)

    landed, returned = save_while_parked(stored, store_thread, monkeypatch, "_publish_swap",
                                         lambda: media_bindings.rebuild(stored))

    assert landed
    assert returned == [True]
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_governed_save_commits_while_the_outside_check_publishes_and_the_check_moves_no_commit_generation(
        stored, selected_store, store_thread, monkeypatch):
    """Catches the sweep's check of pages outside the store taking the vault mutation boundary: a governed save would
    wait for it, and each publication would advance the commit generation, which voids every captured validity stamp
    though no canonical content changed."""
    allow(selected_store, stored, 100)
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "first-version"))
    assert media_bindings.recover(stored)
    companion.write_bytes(counted_page(outside, 40, "next-version"))

    landed, returned = save_while_parked(stored, store_thread, monkeypatch, "_put_sides",
                                         lambda: media_bindings.check_outside(stored))

    assert landed
    assert returned == [True]
    assert media_bindings.head_total(stored).used_bytes == 40
    companion.write_bytes(counted_page(outside, 50, "third-version"))
    generation = writer_lease.read_commit_generation(stored)
    assert media_bindings.check_outside(stored)
    assert writer_lease.read_commit_generation(stored) == generation
    assert media_bindings.head_total(stored).used_bytes == 50


def test_a_rebuild_catches_up_a_legacy_cache_row_after_staging(
        stored, selected_store, store_thread, monkeypatch):
    """Catch-up transfers the filing's age and keeps the physical proof, even after a late read."""
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(stored)
    original = "Knowledge Base/Evidence/Archive/pooled.bin"
    second_filing = "Knowledge Base/Evidence/Archive/another-filing.bin"
    put_page(store_thread, f"{original}.md", counted_page(original, 12, "pooled-version"))
    assert media_bindings.recover(stored)
    ledger = media_jobs.MediaJobStore(stored)
    with closing(ledger._connect()) as conn, conn:
        physical, digest, reference = conn.execute(
            "SELECT object_key, sha256, reference FROM media_bindings WHERE binary_rel = ?", (original,)).fetchone()
        assert physical != original
        parsed = originals.stored_reference(json.loads(reference))
        assert parsed is not None
        reference = media_store._reference_key(parsed)
        conn.execute("INSERT INTO media_cache(binary_rel, reference, sha256, identity, last_read, size, owner_read) "
                     "VALUES (?, ?, ?, 'physical-proof', 10, 12, 10)", (physical, reference, digest))
    before = checkpoint_of(stored)
    stage = media_bindings._stage_cache
    publish = media_bindings._publish_staged
    staged = 0
    late_read = False

    def add_legacy_after_staging(conn):
        nonlocal staged
        staged += 1
        stage(conn)
        with closing(ledger._connect()) as other, other:
            other.execute("INSERT INTO media_cache(binary_rel, reference, sha256, identity, last_read, size, owner_read) "
                          "VALUES (?, ?, ?, 'filing-proof', 20, 12, 20)", (original, reference, digest))

    def record_a_read_at_publish(*args, **kwargs):
        nonlocal late_read
        if not late_read:
            with closing(ledger._connect()) as other, other:
                other.execute("UPDATE media_cache SET owner_read = 30 WHERE binary_rel = ?", (original,))
                media_bindings.record_cache_witness(other, second_filing, reference, digest)
            late_read = True
        return publish(*args, **kwargs)

    with monkeypatch.context() as racing:
        racing.setattr(media_bindings, "_stage_cache", add_legacy_after_staging)
        racing.setattr(media_bindings, "_publish_staged", record_a_read_at_publish)
        assert media_bindings.rebuild(stored)
    assert staged == 1
    assert checkpoint_of(stored).generation == before.generation + 1
    with closing(ledger._connect(readonly=True)) as conn:
        proofs = [tuple(row) for row in conn.execute("SELECT binary_rel, identity, owner_read FROM media_cache")]
        assert media_bindings.recorded_cache_versions(
            conn, [(original, reference, digest), (second_filing, reference, digest)],
        ) == [True, True]
    assert proofs == [(physical, "physical-proof", 30)]


def test_rebuild_retains_a_pooled_displaced_receipt_across_repeated_publication(
        stored, selected_store, store_thread, monkeypatch):
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(stored)
    assert media_bindings.rebuild(stored)
    original = "Knowledge Base/Evidence/Archive/pooled.bin"
    moved = f"{NOTES}/moved-companion.md"
    body = counted_page(original, 12, "pooled-version")
    fields, _, _ = vault_module.parse_frontmatter(body.decode(), custody=True)
    reference = media_store._reference_key(originals.stored_reference(fields["stored_object"]))
    digest = fields["binary_sha256"]
    physical = original_pool.object_path(stored, digest).relative_to(stored).as_posix()
    put_page(store_thread, moved, body)
    ledger = media_jobs.MediaJobStore(stored)
    with closing(ledger._connect()) as conn, conn:
        conn.execute("INSERT INTO media_cache(binary_rel, reference, sha256, identity, last_read, size, evicted) "
                     "VALUES (?, ?, ?, '', 0, 12, 1)", (original, reference, digest))

    for _ in range(2):
        assert media_bindings.rebuild(stored)
        assert side_row(stored, moved)["counted"] == 1
        assert media_bindings.head_total(stored).used_bytes == 12
        with closing(ledger._connect(readonly=True)) as conn:
            assert [row[0] for row in conn.execute("SELECT binary_rel FROM media_cache")] == [physical]
            assert media_bindings.recorded_cache_versions(conn, [(original, reference, digest)]) == [True]


@pytest.mark.parametrize("recorded", [False, True], ids=["unproved", "recorded"])
def test_rebuild_catches_up_removal_of_a_cache_row_it_would_move(
        stored, selected_store, store_thread, monkeypatch, recorded):
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(stored)
    original = "Knowledge Base/Evidence/Archive/pooled.bin"
    body = counted_page(original, 12, "pooled-version")
    fields, _, _ = vault_module.parse_frontmatter(body.decode(), custody=True)
    reference = media_store._reference_key(originals.stored_reference(fields["stored_object"]))
    digest = fields["binary_sha256"]
    put_page(store_thread, f"{original}.md", body)
    assert media_bindings.rebuild(stored)
    ledger = media_jobs.MediaJobStore(stored)
    with closing(ledger._connect()) as conn, conn:
        conn.execute("INSERT INTO media_cache(binary_rel, reference, sha256, identity, last_read, size, evicted) "
                     "VALUES (?, ?, ?, '', 0, 12, 1)", (original, reference, digest))
    stage = media_bindings._stage_cache

    def remove_original_after_staging(conn):
        stage(conn)
        with closing(ledger._connect()) as other, other:
            if recorded:
                media_bindings.record_cache_witness(other, original, reference, digest)
            other.execute("DELETE FROM media_cache WHERE binary_rel = ?", (original,))

    with monkeypatch.context() as race:
        race.setattr(media_bindings, "_stage_cache", remove_original_after_staging)
        assert media_bindings.rebuild(stored)
    with closing(ledger._connect(readonly=True)) as conn:
        assert not conn.execute("SELECT 1 FROM media_cache").fetchone()
        assert media_bindings.recorded_cache_versions(conn, [(original, reference, digest)]) == [recorded]


def test_a_rebuild_keeps_its_projection_while_another_ledger_writer_has_the_slot(
        stored, selected_store, monkeypatch):
    """A lock wait inside the vault guard would stall saves and could withdraw a usable projection."""
    assert media_bindings.rebuild(stored)
    previous = checkpoint_of(stored)
    ledger = media_jobs.MediaJobStore(stored)
    stage = media_bindings._journal_refresh

    with closing(ledger._connect()) as other, monkeypatch.context() as busy:
        def hold_writer_after_catchup(conn):
            caught_up = stage(conn)
            other.execute("BEGIN IMMEDIATE")
            return caught_up

        busy.setattr(media_bindings, "_journal_refresh", hold_writer_after_catchup)
        assert media_bindings.rebuild(stored) is None
        assert checkpoint_of(stored) == previous
        assert media_bindings.head_total(stored).state == media_bindings.COUNTED

    assert media_bindings.rebuild(stored)


def test_a_busy_ledger_leaves_follow_behind_without_losing_its_checkpoint(stored, selected_store, store_thread):
    from evermatter.writer_lease import read_commit_generation

    assert media_bindings.rebuild(stored)
    previous = checkpoint_of(stored)
    bind(store_thread, [0], size=12, prefix="busy-ledger")
    generation = read_commit_generation(stored)
    assert generation is not None
    with closing(media_jobs.MediaJobStore(stored)._connect()) as holder:
        holder.execute("BEGIN IMMEDIATE")
        result = media_bindings.follow(stored)
        assert result.state == media_bindings.LAGGING
        assert checkpoint_of(stored) == previous
        assert media_bindings.head_total(stored).used_bytes == 12
        assert read_commit_generation(stored) == generation
    assert media_bindings.follow_store(stored)
    assert checkpoint_of(stored).generation > previous.generation
    assert read_commit_generation(stored) == generation


@pytest.mark.parametrize("confirmed", [False, True], ids=["new-witness", "lost-witness"])
def test_rebuild_defers_when_the_exact_displaced_witness_changes(
        stored, selected_store, store_thread, monkeypatch, confirmed):
    assert media_bindings.rebuild(stored)
    previous = checkpoint_of(stored)
    original = f"{NOTES}/absent.bin"
    moved = f"{NOTES}/moved-companion.md"
    body = counted_page(original, 12, "one")
    fields, _, _ = vault_module.parse_frontmatter(body.decode(), custody=True)
    ref = originals.stored_reference(fields["stored_object"])
    assert ref is not None
    binary = originals.binary_binding(fields)
    assert binary is not None
    put_page(store_thread, moved, body)
    ledger = media_jobs.MediaJobStore(stored)

    def record_witness(conn):
        conn.execute(
            "INSERT INTO media_cache(binary_rel, reference, sha256, identity, last_read, size, evicted) "
            "VALUES (?, ?, ?, '', 0, 12, 1)", (original, media_store._reference_key(ref), binary.sha256),
        )

    if confirmed:
        with closing(ledger._connect()) as conn, conn:
            record_witness(conn)
    stage = media_bindings._stage_cache

    def change_after_staging(conn):
        stage(conn)
        with closing(ledger._connect()) as other, other:
            if confirmed:
                other.execute("DELETE FROM media_cache WHERE binary_rel = ?", (original,))
            else:
                record_witness(other)

    with monkeypatch.context() as race:
        race.setattr(media_bindings, "_stage_cache", change_after_staging)
        assert media_bindings.rebuild(stored) is None
    assert checkpoint_of(stored) == previous
    assert media_bindings.rebuild(stored)
    assert side_row(stored, moved)["counted"] == int(not confirmed)


def test_an_existing_pooled_projection_rebuilds_once_when_it_has_no_audit_identity(
        stored, selected_store, store_thread, monkeypatch):
    """An old projection can be complete and at the audit head without proving which row it followed."""
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(stored)
    assert media_bindings.recover(stored)
    legacy = checkpoint_of(stored)
    ledger = media_jobs.MediaJobStore(stored)
    with closing(ledger._connect()) as conn, conn:
        conn.execute("DROP TABLE media_reference_rows")
        conn.execute("DELETE FROM meta WHERE key IN (?, ?)", (media_bindings._IDENTITY, media_bindings._SIDE))
    assert legacy.complete and media_bindings.source_checkpoint(stored)[1] == legacy.seq

    assert media_bindings.recover(stored)
    rebuilt = checkpoint_of(stored)
    assert rebuilt.complete and rebuilt.generation > legacy.generation
    assert rebuilt.seq == legacy.seq
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("recovery rebuilt the projection twice"))

    assert media_bindings.recover(stored)
    assert checkpoint_of(stored) == rebuilt


# Tasks 3.8 and 3.13: the page classifier.

UNPARSED = b"---\nevidence_file: [unclosed\n---\n"


def _bound(fields: str, rel: str) -> bytes:
    return f"---\nevidence_file: {rel[:-3]}\n{fields}---\n".encode()


@pytest.mark.parametrize(("body", "flagged"), [
    pytest.param(lambda rel: UNPARSED, True, id="does not parse"),
    pytest.param(lambda rel: _bound("", rel), True, id="incomplete identity"),
    pytest.param(lambda rel: (f"---\nevidence_file: ../outside.bin\nbinary_sha256: {'a' * 64}\n"
                              "binary_size: 3\n---\n").encode(), True, id="unsafe path"),
    pytest.param(lambda rel: _bound(f"binary_sha256: {'a' * 64}\nbinary_size: 3\nstored_object:\n  schema: 1\n",
                                    rel), True, id="incomplete recovery reference"),
    pytest.param(lambda rel: b"---\nstored_object:\n  schema: 1\n---\n", False, id="malformed reference unbound"),
    pytest.param(lambda rel: counted_page("x", 3, "v1").replace(b"evidence_file: x\n", b""), False,
                 id="valid reference without a binding"),
])
def test_a_page_the_projection_cannot_count_gets_an_unknown_row_flagged_only_for_a_custody_fault(
        stored, selected_store, store_thread, body, flagged):
    """Catches a fault that the follow drops (a silent undercount), and a flag on a page whose fault only the
    allowance cares about, which would stop eviction for nothing."""
    assert media_bindings.recover(stored)
    rel = f"{NOTES}/classified.bin.md"
    put_page(store_thread, rel, body(rel))

    followed = media_bindings.follow_until(stored)

    row = side_row(stored, rel)
    assert followed.state == media_bindings.HEAD and checkpoint_of(stored).complete
    assert (row["counted"], row["flagged"]) == (0, int(flagged)), row["reason"]


@pytest.mark.parametrize("body", [
    pytest.param(lambda rel: _bound("", rel), id="incomplete identity"),
    pytest.param(lambda rel: (f"---\nevidence_file: ../outside.bin\nbinary_sha256: {'a' * 64}\n"
                              "binary_size: 3\n---\n").encode(), id="unsafe path"),
])
def test_a_page_without_a_stored_copy_reference_keeps_the_owner_total_known_and_still_stops_eviction(
        stored, selected_store, store_thread, body):
    """Catches one companion page with no stored copy, which the allowance counts as zero bytes, making every
    offload refuse `MEDIA_ALLOWANCE_UNKNOWN`; and a fix that also lifts the page's eviction flag."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    rel = f"{NOTES}/classified.bin.md"
    put_page(store_thread, rel, body(rel))

    media_bindings.follow_until(stored)

    total = media_bindings.head_total(stored)
    assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 30), total.blockers
    with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as ledger:
        assert [path for path, _reason in media_bindings.flagged_pages(ledger)] == [rel]


# A lost line break runs one field into the next, as a hand edit can leave it.
RUN_ON = "---\ntype: task\nlinks:\n  - kind: x\n    label: some text readytags: [a, b]\n# comment\n{}---\nBody.\n"


def _names_nothing(_header):
    return False


@pytest.mark.parametrize("rel", [f"{NOTES}/a-note.md", "Knowledge Base/_trash/a-note.md"], ids=["live", "trash"])
def test_a_broken_page_that_can_name_no_original_stops_neither_the_total_nor_eviction_and_needs_no_rebuild(
        stored, selected_store, store_thread, monkeypatch, rel):
    """Catches one damaged note without a stored original that refuses every offload and keeps every local copy."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("a damaged page started a rebuild"))
    for body in (RUN_ON.format(""), "---\ntype: task\n---\nRepaired.\n", RUN_ON.format("")):
        put_page(store_thread, rel, body.encode())
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        total = media_bindings.head_total(stored)
        assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 30), total.blockers
        assert side_row(stored, rel) is None
        with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
            assert media_bindings.current(stored, conn, kind=media_bindings.EVICTION)


@pytest.mark.parametrize("rel", [f"{NOTES}/a-note.md", "Knowledge Base/_trash/a-note.md"], ids=["live", "trash"])
@pytest.mark.parametrize("named", ["stored_object:\n  schema: 1\n", '"stored\\x5fobject":\n  schema: 1\n', "evidence_file: a.bin\n"],
                         ids=["reference", "escaped", "original-without-reference"])
def test_a_broken_page_that_may_name_an_original_stays_unknown_until_it_is_repaired_without_a_rebuild(
        stored, selected_store, store_thread, monkeypatch, rel, named):
    """Catches a damaged companion that the projection reads as an ordinary note, which undercounts the store."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("a damaged page started a rebuild"))
    put_page(store_thread, rel, RUN_ON.format(named).encode())
    media_bindings.follow_until(stored)
    total = media_bindings.head_total(stored)
    assert total.state == media_bindings.UNKNOWN and [path for path, _reason in total.blockers] == [rel]
    assert side_row(stored, rel)["flagged"] == 1

    put_page(store_thread, rel, b"---\ntype: task\n---\nRepaired.\n")
    media_bindings.follow_until(stored)
    total = media_bindings.head_total(stored)
    assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 30), total.blockers


def test_a_bound_page_whose_broken_header_lost_its_fields_keeps_the_total_unknown(stored, selected_store, store_thread):
    """Catches damage that removes a page's original from the total: the text names none, but the page was bound."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    assert media_bindings.follow_store(stored)
    companion = originals.sidecar_path(path).relative_to(stored).as_posix()
    put_page(store_thread, companion, RUN_ON.format("").encode())
    for refresh in (media_bindings.follow_store, media_bindings.rebuild):
        assert refresh(stored)
        head = media_bindings.head_total(stored)
        assert head.state == media_bindings.UNKNOWN
        assert [blocked for blocked, _reason in head.blockers] == [companion]


def test_a_broken_companion_that_was_moved_after_the_damage_keeps_the_total_unknown(stored, selected_store, store_thread):
    """Catches a prior binding that is looked up by the new path only: the move would drop the original's bytes."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    assert media_bindings.follow_store(stored)
    companion = originals.sidecar_path(path).relative_to(stored).as_posix()
    put_page(store_thread, companion, RUN_ON.format("").encode())
    assert media_bindings.follow_store(stored)
    moved = f"Knowledge Base/_trash/{PurePosixPath(companion).name}"
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(moved, RUN_ON.format("").encode()),),
        deletes=(write.PageDelete(companion),))))
    for refresh in (media_bindings.follow_store, media_bindings.rebuild):
        refresh(stored)
        head = media_bindings.head_total(stored)
        assert head.state == media_bindings.UNKNOWN
        assert moved in [blocked for blocked, _reason in head.blockers]


def _unknown_after(stored, page):
    """The total is unknown because of ``page``, now and after a rebuild."""
    for refresh in (lambda: None, lambda: media_bindings.rebuild(stored)):
        refresh()
        head = media_bindings.head_total(stored)
        assert head.state == media_bindings.UNKNOWN
        assert page in [blocked for blocked, _reason in head.blockers]


@pytest.mark.parametrize("renamed", [f"{NOTES}/renamed.md", f"{NOTES}/moved/counted-1.bin.md",
                                     "Knowledge Base/_trash/2026-01-01/counted-1.bin.md"], ids=["name", "folder", "trash"])
def test_a_broken_companion_that_is_moved_keeps_the_total_unknown(stored, selected_store, store_thread, renamed):
    """Catches an owner who moves the page that blocks the total: a rebuild then knows nothing of the original."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    companion = f"{NOTES}/counted-1.bin.md"
    media_bindings.follow_until(stored)
    assert media_bindings.head_total(stored).used_bytes == 30
    put_page(store_thread, companion, RUN_ON.format("").encode())
    media_bindings.follow_until(stored)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", moves=(write.PageMove(companion, renamed),))))
    media_bindings.follow_until(stored)
    _unknown_after(stored, renamed)
    assert side_row(stored, renamed)["binary_rel"] == f"{NOTES}/counted-1.bin"


def test_a_harmless_broken_note_that_moves_with_a_broken_companion_stays_out_of_the_total(
        stored, selected_store, store_thread):
    """Catches a deleted folder in which one broken companion makes every other broken note block the total."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    media_bindings.follow_until(stored)
    broken, trash = RUN_ON.format("").encode(), "Knowledge Base/_trash/2026-01-01"
    put_page(store_thread, f"{NOTES}/plain.md", broken)
    put_page(store_thread, f"{NOTES}/counted-1.bin.md", broken)
    media_bindings.follow_until(stored)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", moves=tuple(
        write.PageMove(f"{NOTES}/{name}", f"{trash}/{name}") for name in ("counted-1.bin.md", "plain.md")))))
    media_bindings.follow_until(stored)
    _unknown_after(stored, f"{trash}/counted-1.bin.md")
    assert side_row(stored, f"{trash}/plain.md") is None


def test_a_note_that_took_over_an_original_by_mistake_is_cleared_by_a_move(stored, selected_store, store_thread):
    """Catches the takeover's known limit becoming permanent: the owner must have a way to clear the note."""
    assert media_bindings.recover(stored)
    bind(store_thread, [1], size=30)
    companion, note, moved = f"{NOTES}/counted-1.bin.md", f"{NOTES}/plain.md", f"{NOTES}/plain moved.md"
    media_bindings.follow_until(stored)
    assert media_bindings.head_total(stored).used_bytes == 30
    put_page(store_thread, companion, RUN_ON.format("").encode())
    media_bindings.follow_until(stored)
    put_page(store_thread, note, RUN_ON.format("").encode())
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(companion),))))
    media_bindings.follow_until(stored)
    put_page(store_thread, note, b"---\ntype: task\n---\nRepaired.\n")
    media_bindings.follow_until(stored)
    _unknown_after(stored, note)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", moves=(write.PageMove(note, moved),))))
    media_bindings.follow_until(stored)
    assert media_bindings.head_total(stored).state == media_bindings.COUNTED


#: Damage that removes every field in one save, and damage whose first save still leaves one.
DAMAGE = pytest.mark.parametrize(
    "damage", [("",), ("evidence_file: x\n", "")], ids=["one-save", "two-saves"])


@DAMAGE
@pytest.mark.parametrize("refresh", [media_bindings.check_outside, media_bindings.rebuild], ids=["sweep", "rebuild"])
def test_a_counted_page_outside_the_store_that_breaks_makes_the_total_unknown(
        stored, selected_store, store_thread, refresh, damage):
    """Catches a page that counts through a side row only, whose damage would drop its original from the total."""
    allow(selected_store, stored, 100)
    outside = f"{NOTES}/.outside/original.bin"
    companion = stored / f"{outside}.md"
    companion.parent.mkdir()
    companion.write_bytes(counted_page(outside, 20, "first-version"))
    assert media_bindings.recover(stored)
    for left in damage:
        companion.write_bytes(RUN_ON.format(left).encode())
        assert refresh(stored)
    _unknown_after(stored, f"{outside}.md")


def test_a_page_outside_the_store_that_never_closes_its_header_leaves_the_total_known(stored, selected_store, store_thread):
    """Catches a projection that calls a page unknown which the census leaves out."""
    allow(selected_store, stored, 100)
    page = stored / f"{NOTES}/.outside/plain.md"
    page.parent.mkdir()
    page.write_bytes(b"---\nA rule, then prose.\n")
    assert media_bindings.recover(stored)
    assert media_bindings.head_total(stored).state == media_bindings.COUNTED
    assert media_allowance.reference_usage(stored).used_bytes == 0


@DAMAGE
def test_a_displaced_page_that_breaks_keeps_the_total_unknown(stored, selected_store, store_thread, damage):
    """Catches an older version that only a page elsewhere names: its damage would drop that version from the total."""
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    original = path.relative_to(stored).as_posix()
    assert media_store.offload(stored, path) is not None
    older, old_page = read.owned_bytes(stored, f"{original}.md"), f"{NOTES}/Older reference.md"
    put_page(store_thread, f"{original}.md", counted_page(original, 30, "new-version"))
    put_page(store_thread, old_page, older)
    assert media_bindings.rebuild(stored)
    assert media_bindings.head_total(stored).state == media_bindings.COUNTED
    for left in damage:
        put_page(store_thread, old_page, RUN_ON.format(left).encode())
        media_bindings.follow_until(stored)
    _unknown_after(stored, old_page)


def test_a_projection_from_the_release_before_drops_the_row_of_a_broken_page_that_names_no_original(
        stored, selected_store, store_thread, monkeypatch):
    """Catches an upgrade that changes the rule but keeps the old row, so offload stays refused until someone edits
    the damaged note."""
    rel = f"{NOTES}/a-note.md"
    put_page(store_thread, rel, RUN_ON.format("").encode())
    with monkeypatch.context() as before:
        before.setattr(originals, "refused_header_names_none", _names_nothing)
        before.setattr(media_bindings, "_RULE", "names-reference-v1")
        assert media_bindings.rebuild(stored)
        assert media_bindings.head_total(stored).state == media_bindings.UNKNOWN

    assert media_bindings.recover(stored)

    assert media_bindings.head_total(stored).state == media_bindings.COUNTED
    assert side_row(stored, rel) is None


def test_the_doctor_names_the_companion_notes_that_block_eviction_by_path(stored, selected_store, store_thread):
    """Catches an owner who learns only that eviction stopped, with no note to repair."""
    from evermatter import doctor

    assert media_bindings.recover(stored)
    rel = f"{NOTES}/classified.bin.md"
    put_page(store_thread, rel, _bound("", rel))
    media_bindings.follow_until(stored)

    check = doctor._check_media_blocking_companions(stored)

    assert check.status == "warn" and rel in check.message
    assert [page["path"] for page in check.details["pages"]] == [rel]


@pytest.mark.parametrize(("flagged", "says", "more"), [(5, "5 companion note(s) stop", False),
                                                       (7, "At least 5 companion note(s) stop", True)])
def test_the_doctor_does_not_report_the_notes_it_names_as_the_total(stored, flagged, says, more):
    """Catches a doctor that prints the five notes it names as the count of every note that blocks eviction."""
    from evermatter import doctor

    with closing(media_jobs.MediaJobStore(stored)._connect()) as conn, conn:
        media_bindings._create_projection_tables(conn)
        conn.executemany(
            "INSERT INTO media_reference_rows (companion_rel, counted, flagged, displaced, owned, reason) "
            "VALUES (?, 0, 1, 0, 0, 'unreadable')", [(f"{NOTES}/note-{number}.bin.md",) for number in range(flagged)])

    check = doctor._check_media_blocking_companions(stored)

    assert check.status == "warn" and says in check.message
    assert len(check.details["pages"]) == 5 and check.details["more"] is more


def test_the_doctor_counts_the_incomplete_texts_and_names_the_first_of_them(stored, selected_store, store_thread, monkeypatch):
    """Catches an owner who cannot learn which texts a stopped reading left incomplete without opening every page."""
    from evermatter import doctor, prior_extraction

    monkeypatch.setattr(doctor, "_INCOMPLETE_SHOWN", 2)
    page = f"---\ntype: source\nmedia_type: image\nevidence_file: {NOTES}/a.png\nextracted_by: {{engine}}\n---\n\n# Evidence\n"
    put_page(store_thread, f"{NOTES}/whole.png.md", page.format(engine="ocr-v1:1:tesseract").encode())
    for number in (1, 2):  # what a reprocess keeps of the incomplete texts that it replaced
        prior = prior_extraction.render(
            page.format(engine="ocr-v1:1:tesseract+incomplete"), artifact_name="whole.png",
            sidecar_link=f"{NOTES}/whole.png", ordinal=number, date_iso="2026-01-01", text="harbour",
        )
        assert "tesseract+incomplete" in prior
        put_page(store_thread, f"{NOTES}/whole.png.prior-{number}.md", prior.encode())
    put_page(store_thread, f"{NOTES}/quoted.md", b"---\ntype: note\nextracted_by: a+incomplete\n---\n\n# Note\n")
    assert doctor._check_incomplete_readings(stored).message.startswith("No picture or document")

    names = [f"{NOTES}/cut-{number}.png.md" for number in range(3)]
    for name, engine in zip(names, ("tesseract+incomplete", "ocr-v1:1:tesseract+incomplete", "pdfium+tesseract+incomplete"), strict=True):
        put_page(store_thread, name, page.format(engine=engine).encode())
    check = doctor._check_incomplete_readings(stored)

    assert check.message.startswith("3 picture(s) or document(s) have an incomplete text")
    assert check.details == {"count": 3, "pages": names[:2]} and "and 1 more" in check.message


def test_a_trash_page_without_a_placement_marks_the_reference_unknown(stored, selected_store, store_thread):
    assert media_bindings.recover(stored)
    rel = "Knowledge Base/_trash/unplaced.bin.md"
    put_page(store_thread, rel, counted_page(f"{NOTES}/original.bin", 30, "stored-version"))

    assert media_bindings.follow_store(stored)

    row = side_row(stored, rel)
    assert (row["counted"], row["flagged"]) == (0, 1)
    assert "trustworthy placement" in row["reason"]


def test_the_follow_waits_for_a_queued_trash_placement_move(stored, selected_store, store_thread):
    assert media_bindings.recover(stored)
    before = checkpoint_of(stored)
    original = f"{NOTES}/parked.bin"
    trash = "Knowledge Base/_trash/2026-01-01/parked.bin"
    placement = trash + trash_metadata.METADATA_SUFFIX
    staged = f"{NOTES}/staged-placement.json"
    data = json.dumps({"original_path": original}).encode()
    (stored / staged).write_bytes(data)
    (stored / trash).parent.mkdir(parents=True, exist_ok=True)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(f"{trash}.md", counted_page(original, 30, "v1")),),
        binary_moves=(write.BinaryMove(staged, placement, hashlib.sha256(data).hexdigest(), len(data)),))))

    assert media_bindings.follow_until(stored).state == media_bindings.LAGGING
    assert checkpoint_of(stored) == before
    assert side_row(stored, f"{trash}.md") is None

    projector.Projector(stored, run=store_thread.run).run_pass()

    assert (stored / placement).read_bytes() == data
    assert media_bindings.follow_store(stored)
    assert media_bindings.head_total(stored).used_bytes == 30


@pytest.mark.parametrize("fault", ["broken witness", "deleted Trash companion"])
def test_a_retirement_requires_the_current_authoritative_trash_companion(
        stored, selected_store, store_thread, monkeypatch, fault):
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    relative = path.relative_to(stored).as_posix()
    source_companion = originals.sidecar_path(Path(relative)).as_posix()
    with monkeypatch.context() as parked:
        parked.setattr(media_bindings, "repair_paths", lambda *_args: None)
        trashed = on_store_thread(store_thread, lambda: delete_file.delete_file(stored, path=relative, confirm=True))
        projector.Projector(stored, run=store_thread.run).run_pass()
        trash_companion = originals.sidecar_path(Path(trashed.trash_path)).as_posix()
        assert (stored / trash_companion).is_file()
        if fault == "broken witness":
            body = read.owned_bytes(stored, source_companion)
            put_page(store_thread, source_companion, body + b"\nAn unwitnessed edit.\n")
        else:
            store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "test", deletes=(write.PageDelete(trash_companion),))))

    if fault == "broken witness":
        assert media_bindings.rebuild(stored)
        row = side_row(stored, source_companion)
        assert (row["counted"], row["flagged"]) == (0, 1)
        assert "witnessed companion" in row["reason"]
    else:
        assert (stored / trash_companion).is_file(), "the pending projector delete must leave a stale disk copy"
        assert media_bindings.follow_store(stored)
        with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as ledger:
            assert ledger.execute("SELECT companion_rel FROM media_bindings WHERE binary_rel = ?",
                                  (relative,)).fetchone()[0] == source_companion
            assert media_bindings.flagged_pages(ledger) == ()


@pytest.mark.parametrize("failure", ["read", "changed", "gone at recheck"])
def test_a_trash_placement_read_failure_withdraws_the_rebuild_without_flagging_a_page(
        stored, selected_store, store_thread, monkeypatch, failure):
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    relative = path.relative_to(stored).as_posix()
    trashed = on_store_thread(store_thread, lambda: delete_file.delete_file(stored, path=relative, confirm=True))
    projector.Projector(stored, run=store_thread.run).run_pass()
    assert media_bindings.follow_store(stored)
    source_page = originals.sidecar_path(Path(relative)).as_posix()
    placement = trashed.trash_path + trash_metadata.METADATA_SUFFIX

    with monkeypatch.context() as failing:
        if failure == "gone at recheck":
            require_current = trash_metadata.PlacementCensus.require_current

            def disappeared(census):
                assert placement in census.versions
                (stored / placement).unlink()
                require_current(census)

            failing.setattr(trash_metadata.PlacementCensus, "require_current", disappeared)
        else:
            document = trash_metadata._document

            def unreadable(root, rel):
                if rel == placement:
                    if failure == "changed":
                        raise trash_metadata.PlacementChanged(rel)
                    raise OSError("could not read the Trash placement")
                return document(root, rel)

            failing.setattr(trash_metadata, "_document", unreadable)
            if failure == "changed":
                before = checkpoint_of(stored)
                original_body = read.owned_bytes(stored, source_page)
                put_page(store_thread, source_page, original_body + b"\n")
                assert media_bindings.follow_until(stored).state == media_bindings.LAGGING
                assert checkpoint_of(stored) == before
        assert media_bindings.rebuild(stored) is False

    assert not checkpoint_of(stored).complete
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as ledger:
        assert ledger.execute("SELECT companion_rel FROM media_reference_rows WHERE flagged = 1").fetchall() == []


def test_two_companions_that_claim_one_original_block_eviction_until_one_is_removed(
        stored, selected_store, store_thread):
    assert media_bindings.recover(stored)
    original = "Knowledge Base/Sources/Archive/original.md"
    current, legacy = originals.companion_paths(original)
    body = counted_page(original, 30, "stored-version")
    put_page(store_thread, current, body)
    assert media_bindings.follow_store(stored)
    put_page(store_thread, legacy, body)

    assert media_bindings.follow_store(stored)

    assert side_row(stored, current)["flagged"] == side_row(stored, legacy)["flagged"] == 1
    assert media_bindings.head_total(stored).state == media_bindings.UNKNOWN
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(legacy),))))
    assert media_bindings.follow_store(stored)
    assert side_row(stored, current) is None and side_row(stored, legacy) is None
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_companion_that_loses_its_binding_keeps_eviction_blocked_until_it_is_fixed(
        stored, selected_store, store_thread):
    assert media_bindings.recover(stored)
    original = f"{NOTES}/kept.bin"
    rel = f"{original}.md"
    body = counted_page(original, 30, "stored-version")
    put_page(store_thread, rel, body)
    assert media_bindings.follow_store(stored)
    assert media_bindings.head_total(stored).used_bytes == 30

    put_page(store_thread, rel, b"# The preserved note\n")
    assert media_bindings.follow_store(stored)

    assert side_row(stored, rel)["flagged"] == 1
    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn)
    assert media_bindings.rebuild(stored)
    assert side_row(stored, rel)["flagged"] == 1

    put_page(store_thread, rel, body)
    assert media_bindings.follow_store(stored)
    assert side_row(stored, rel) is None
    assert media_bindings.head_total(stored).used_bytes == 30


def test_a_flagged_page_stops_eviction_and_names_itself_in_the_drain_without_a_rebuild(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a custody fault that eviction trusts past, or that `recover` answers with a rebuild loop."""
    from test_media_policy_bindings import _policy

    values, config = selected_store
    config.write_text(json.dumps({"vaults": {str(stored): {**values, media_protection.POLICY_FIELD: _policy()}}}))
    assert media_bindings.recover(stored)
    with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
        assert media_bindings.policy_keys(stored, conn, limit=4) is not None
    rel = f"{NOTES}/unparsed.bin.md"
    put_page(store_thread, rel, UNPARSED)
    with monkeypatch.context() as no_rebuild:
        no_rebuild.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("a flagged row started a rebuild"))
        assert not media_bindings.recover(stored)

    with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
        assert media_bindings.current(stored, conn, kind=media_bindings.ALLOWANCE)
        assert not media_bindings.current(stored, conn, kind=media_bindings.EVICTION)
        assert media_bindings.policy_keys(stored, conn, limit=4) is None
    with pytest.raises(media_store.MediaStoreError):
        media_store.drain_census(stored)
    assert media_store.drain_record(stored).blocked_by == (rel,)


def test_an_unknown_unbound_reference_does_not_stop_eviction(stored, selected_store, store_thread):
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    assert media_store.offload(stored, path) is not None
    note = f"{NOTES}/broken-unbound-reference.md"
    put_page(store_thread, note, b"---\nstored_object:\n  schema: 1\n---\n")

    assert media_bindings.follow_store(stored)
    assert media_bindings.head_total(stored).state == media_bindings.UNKNOWN
    assert media_store.evict(stored, path)
    assert not path.exists()


def test_a_page_moved_away_from_its_original_withdraws_the_projection(stored, selected_store, store_thread):
    """Catches a displaced reference that the follow counts or drops without the ledger's confirmation."""
    assert media_bindings.recover(stored)
    companion = f"{NOTES}/elsewhere.md"
    put_page(store_thread, companion, counted_page(f"{NOTES}/kept.bin", 5, "v1"))

    media_bindings.repair_paths(stored, [companion])

    assert not checkpoint_of(stored).complete
    assert media_bindings.rebuild(stored)
    row = side_row(stored, companion)
    assert (row["counted"], row["flagged"]) == (0, 1)


def test_a_transient_ledger_read_failure_leaves_the_custody_projection_to_follow(
        stored, selected_store, store_thread, monkeypatch):
    """A failed ledger read leaves the old checkpoint complete so the next follow can advance it."""
    allow(selected_store, stored, 100)
    assert media_bindings.recover(stored)
    before = checkpoint_of(stored)
    original = f"{NOTES}/from-the-next-follow.bin"
    companion = f"{original}.md"
    put_page(store_thread, companion, counted_page(original, 30, "followed-version"))

    def unreadable(_conn):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as failing:
        failing.setattr(media_bindings, "checkpoint", unreadable)
        media_bindings.repair_paths(stored, [companion])
    assert checkpoint_of(stored) == before and lag_of(stored) > 0
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("a read failure triggered a rebuild"))

    assert media_bindings.recover(stored)
    assert media_bindings.head_total(stored).used_bytes == 30


# Task 3.14: `recover` follows to the head that it read when its pass started.

def test_recover_follows_past_eight_rounds_to_the_head_it_read_and_leaves_later_saves_to_the_next_pass(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a pass bounded at eight rounds (a backlog never caught up) and one that chases saves forever."""
    assert media_bindings.recover(stored)
    rows = media_bindings.PUBLISH_ROWS * (media_bindings.FOLLOW_ROUNDS + 1) + 10
    bind(store_thread, range(rows), size=1)
    with read.snapshot(stored, join_request=False) as view:
        start = media_bindings._head(view)
    follow = media_bindings.follow
    rounds: list[int] = []

    def saves_land(root, **kwargs):
        rounds.append(1)
        if len(rounds) == 1:
            bind(store_thread, range(300), size=1, prefix="during-the-pass")
        return follow(root, **kwargs)

    monkeypatch.setattr(media_bindings, "follow", saves_land)
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("lag started a rebuild"))

    media_bindings.recover(stored)

    assert len(rounds) > media_bindings.FOLLOW_ROUNDS
    # The pass ends with the round that reaches the head it read; the saves after that wait for the next pass.
    assert checkpoint_of(stored).seq >= start and lag_of(stored) > 0
    media_bindings.recover(stored)
    assert lag_of(stored) == 0


def test_saves_between_offloads_follow_and_its_hold_fit_in_the_holds_replay(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a pre-hold follow that stops one full replay behind the head: any save between that follow and the
    hold then pushes the hold past its replay bound, and offload waits for as long as people keep saving."""
    allow(selected_store, stored, 10_000_000)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    bind(store_thread, range(media_bindings.REPLAY_ROWS + 50), size=1, prefix="backlog")
    # A burst that fits the hold's replay after a follow to within one batch, and overflows it after one to within a
    # whole replay.
    burst = media_bindings.REPLAY_ROWS - 2 * media_bindings.PUBLISH_ROWS
    follow = media_store._follow_before_hold
    bursts: list[int] = []

    def saves_land(root):
        follow(root)
        bursts.append(burst)
        bind(store_thread, range(burst), size=1, prefix=f"burst-{len(bursts)}")

    monkeypatch.setattr(media_store, "_follow_before_hold", saves_land)

    assert media_store.offload(stored, path) is not None
    assert bursts


def test_offload_catch_up_follows_again_after_another_follower_wins_a_round(
        stored, selected_store, store_thread, monkeypatch):
    """Catches catch-up that ends at the first round that another writer of the projection published first: with
    a backlog past one replay, offload then waits although nothing stops it from following."""
    allow(selected_store, stored, 10_000_000)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    bind(store_thread, range(media_bindings.REPLAY_ROWS + 50), size=1, prefix="backlog")
    derive = media_bindings._derive_round
    rival: list[media_bindings.Followed | None] = []

    def another_follower_publishes_first(*args, **kwargs):
        if not rival:
            rival.append(None)
            rival[0] = run_beside(lambda: media_bindings.follow(stored))[0]
        return derive(*args, **kwargs)

    monkeypatch.setattr(media_bindings, "_derive_round", another_follower_publishes_first)

    assert media_store.offload(stored, path) is not None
    assert rival[0] is not None and rival[0].state == media_bindings.ADVANCED


def test_a_new_allowance_size_decides_at_once_and_a_change_that_reaches_the_bindings_rebuilds(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a new allowance size, or an allowance turned off and on again, that withdraws the projection: offload
    would wait and uploads would be admitted as unknown until the next sweep's rebuild walked every note, though no
    binding row depends on the size. A change that reaches the binding rows, a new hydration bound, still rebuilds."""
    allow(selected_store, stored, 1_000_000)
    assert media_bindings.recover(stored)
    bind(store_thread, range(1), size=60)
    assert media_bindings.follow_store(stored)
    assert media_store.upload_refusal(stored, 10, "clip.mp4", "source") is None

    with monkeypatch.context() as no_rebuild:
        no_rebuild.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("an allowance change started a rebuild"))
        allow(selected_store, stored, 65)
        with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
            assert media_bindings.current(stored, conn, kind=media_bindings.ALLOWANCE)
        # The upload's 10 bytes fit the old size and exceed the new one; a refusal is the only text it returns.
        assert isinstance(media_store.upload_refusal(stored, 10, "clip.mp4", "source"), str)

        allow(selected_store, stored, None)
        bind(store_thread, range(1), size=5, prefix="saved-while-off")
        allow(selected_store, stored, 65)
        assert media_bindings.recover(stored)
        total = media_bindings.head_total(stored)
        assert (total.state, total.used_bytes) == (media_bindings.COUNTED, 65)

    values, config = selected_store
    config.write_text(json.dumps({"vaults": {str(stored): {**values, "allowance_bytes": 65,
                                                          "max_temporary_bytes": 5_000_000}}}))
    with closing(media_jobs.MediaJobStore(stored)._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn, kind=media_bindings.ALLOWANCE)
    assert media_bindings.recover(stored)
    assert checkpoint_of(stored).policy == media_bindings.policy_key(stored)


def test_a_pooled_vault_rebuilds_its_file_projection_after_migrating_to_store_mode(
        vault, selected_store, monkeypatch):
    """A file projection has no audit position that store-mode recovery can follow."""
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    assert media_bindings.rebuild(vault)
    before = checkpoint_of(vault)
    assert before.complete and before.seq is None
    stop_writer()
    build_indexes(vault)

    assert migrate_apply(vault) == 0
    assert media_bindings.recover(vault)

    after = checkpoint_of(vault)
    assert after.complete and after.generation > before.generation
    assert after.seq == media_bindings.source_checkpoint(vault)[1]


def test_a_pending_access_edit_does_not_make_the_media_projection_rebuild(
        stored, selected_store, store_thread, monkeypatch):
    """The access reconciliation can stay pending while the media audit trail is current."""
    assert media_bindings.recover(stored)
    before = checkpoint_of(stored)
    watcher = file_watcher.FileWatcher(stored, importer=importer.Importer(stored, run=store_thread.run))
    policy = stored / "Knowledge Base/_access.yaml"
    policy.write_text("excluded: []\n", encoding="utf-8")
    watcher._record(policy, deleted=False)
    monkeypatch.setattr(watcher, "_recover_external_pending", lambda _epoch: None)
    watcher._reconcile_access_policy(watcher._pending_external_epoch)
    assert freshness.external_pending(stored)
    monkeypatch.setattr(media_bindings, "rebuild", lambda _root: pytest.fail("access reconcile triggered a rebuild"))

    assert media_bindings.recover(stored)
    assert checkpoint_of(stored) == before


# Task 3.11: what the batch census pinned, in store mode.

def test_each_offload_member_counts_both_the_previous_member_and_a_save_between_them(
        stored, selected_store, store_thread):
    first = stored / PICTURE
    second = first.with_name("second.png")
    second_body = PICTURE_BYTES + b" different bytes"
    first.write_bytes(PICTURE_BYTES)
    second.write_bytes(second_body)
    importer.Importer(stored, run=store_thread.run).import_paths([PICTURE, second.relative_to(stored).as_posix()])
    allow(selected_store, stored, len(PICTURE_BYTES) + len(second_body) + 10)
    assert media_bindings.recover(stored)
    batch = media_store.OffloadBatch(stored)
    assert media_store.offload(stored, first, batch=batch) is not None
    bind(store_thread, range(1), size=11, prefix="saved-between-members")

    with pytest.raises(media_store.MediaStoreError) as refused:
        media_store.offload(stored, second, batch=batch)

    assert refused.value.code == media_allowance.MEDIA_ALLOWANCE_EXCEEDED
    assert media_bindings.head_total(stored).used_bytes == len(PICTURE_BYTES) + 11


def test_a_status_of_allowance_refusals_reports_a_total_still_being_counted(stored, selected_store, store_thread):
    """Catches a status that shows a stale or zero total while the projection counts: it says it is counting."""
    allow(selected_store, stored, 1)
    assert media_bindings.recover(stored)
    path = stored_original(stored, store_thread)
    with pytest.raises(media_store.MediaStoreError):
        media_store.offload(stored, path)
    media_bindings.withdraw(stored)

    entries, _summary = media_store.offload_refusals(stored)

    allowance_entries = [entry for entry in entries if entry["code"] in media_allowance.ALLOWANCE_REFUSAL_CODES]
    assert allowance_entries and all(entry.get("counting") is True for entry in allowance_entries)
    assert media_store.take_census(stored).counting


def test_window_status_and_the_storage_record_use_the_current_projection(stored, selected_store, store_thread,
                                                                monkeypatch):
    from test_media_store import _window_policy, _window_status

    _window_policy(selected_store, monkeypatch)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    assert media_bindings.recover(stored)
    bind(store_thread, range(1), size=30)
    assert media_bindings.follow_store(stored)
    stale = "2025-01-01T00:00:00+00:00"
    with closing(media_jobs.MediaJobStore(stored)._connect()) as conn, conn:
        conn.execute("INSERT INTO media_owner_census(singleton, used_bytes, observed_at) VALUES (1, 80, ?)", (stale,))
    monkeypatch.setattr(media_allowance, "reference_usage", lambda *_args: pytest.fail("store mode walked the vault"))
    now = datetime.now(UTC)

    status = _window_status(stored, series_id="test-series", next_window_bytes=1)["media_allowance"]
    assert status["used_bytes"] == 30 and status["observed_at"] > stale
    assert media_storage_record.refresh(stored, now=now)
    assert media_storage_record.read_record(stored).media_used_bytes == 30

    put_page(store_thread, f"{NOTES}/broken-use.md", b"---\nstored_object:\n  schema: 1\n---\n")
    assert media_bindings.follow_store(stored)
    status = _window_status(stored, series_id="test-series", next_window_bytes=1)["media_allowance"]
    assert "used_bytes" not in status and status["unknown"]
    assert media_storage_record.refresh(stored, now=now + timedelta(seconds=media_storage_record.REFRESH_SECONDS))
    written = media_storage_record.read_record(stored)
    assert written.media_used_bytes is None and written.media_observed_at is None


# Tasks 1.5 and 3.3: the running total against rules that do not share its code.

# Design D1's covering aggregate. It groups the published rows by version through the partial covering index
# `media_bindings_version`. It is an independent check outside every request path, so it lives only here.
BINDING_AGGREGATE = (
    "SELECT COUNT(*), COALESCE(SUM(size), 0), COALESCE(SUM(conflict), 0) FROM ("
    " SELECT MIN(size) AS size, MIN(size) <> MAX(size) OR MIN(sha256) <> MAX(sha256) "
    "  OR MIN(reference) <> MAX(reference) AS conflict"
    " FROM media_bindings WHERE reference IS NOT NULL"
    " GROUP BY json_extract(reference, '$.object'), json_extract(reference, '$.version'))"
)
# The same figures over the binding rows and the counted side rows, which also catches a version that only a
# side row names and a disagreement between the two tables. A binding's size is the one that a version charges.
VERSION_AGGREGATE = (
    "SELECT COALESCE(SUM(size), 0), COALESCE(SUM(conflict), 0) FROM ("
    " SELECT COALESCE(MIN(size) FILTER (WHERE source = 0), MIN(size)) AS size,"
    "  MIN(size) <> MAX(size) OR MIN(sha256) <> MAX(sha256) OR MIN(reference) <> MAX(reference) AS conflict"
    " FROM (SELECT 0 AS source, json_extract(reference, '$.object') AS object,"
    "        json_extract(reference, '$.version') AS version, size, sha256, reference"
    "       FROM media_bindings WHERE reference IS NOT NULL"
    "       UNION ALL SELECT 1, object, version, size, sha256, reference"
    "       FROM media_reference_rows WHERE counted = 1)"
    " GROUP BY object, version)"
)


def aggregate(root) -> tuple[int, int]:
    """The covering aggregate's (bytes, conflicting versions) over the published rows."""
    with closing(media_jobs.MediaJobStore(root, create=False)._connect(readonly=True)) as conn:
        return tuple(conn.execute(VERSION_AGGREGATE).fetchone())


def stamped(root) -> media_bindings.TotalStamp:
    """The running total, which a reader may use only with the exact checkpoint and side generation that wrote it."""
    with closing(media_jobs.MediaJobStore(root, create=False)._connect(readonly=True)) as conn:
        conn.execute("BEGIN")
        stamp, state, side = media_bindings._total_stamp(conn), media_bindings.checkpoint(conn), \
            media_bindings.side_generation(conn)
        conn.rollback()
    assert stamp is not None and stamp.checkpoint == state and stamp.side == side == state.generation
    return stamp


def like(binary: str, page: bytes, of: str) -> bytes:
    """A companion of ``binary`` that records the stored version that ``page`` records for its original ``of``."""
    return page.replace(f"evidence_file: {of}\n".encode(), f"evidence_file: {binary}\n".encode())


def bind_shared(store_thread, numbers, *, size, version, prefix="shared"):
    """Commit one companion per number, each for its own original, all recording one stored version."""
    first = f"{NOTES}/{prefix}-0.bin"
    page = counted_page(first, size, version)
    puts = tuple(write.PagePut(f"{NOTES}/{prefix}-{number}.bin.md", like(f"{NOTES}/{prefix}-{number}.bin", page, first))
                 for number in numbers)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=puts)))


def test_the_version_aggregates_group_by_version_and_the_binding_one_scans_only_the_covering_index(tmp_path):
    """Catches an index that stops covering the aggregate (a dropped column, or a filter that the partial index no
    longer implies), which would sort the filings or look each one up in the table. It also pins what the two
    aggregates count, since the other tests use them as the independent rule."""
    def binding(conn, binary, version, size, digest="digest"):
        reference = None if version is None else json.dumps({"object": "archive", "version": version})
        conn.execute("INSERT INTO media_bindings VALUES (?, ?, 'hash', 'physical', ?, ?, 0, ?)",
                     (binary, f"{binary}.md", digest, size, reference))

    with closing(sqlite3.connect(tmp_path / "plan.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE media_access (binary_rel TEXT PRIMARY KEY)")
        media_bindings.initialize(conn)
        binding(conn, "a-1", "agree", 10)
        binding(conn, "a-2", "agree", 10)
        binding(conn, "b-1", "disagree", 7)
        binding(conn, "b-2", "disagree", 9)
        binding(conn, "c-1", None, 99)  # no stored reference: counted by nobody
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + BINDING_AGGREGATE)]
        assert tuple(conn.execute(BINDING_AGGREGATE).fetchone()) == (2, 10 + 7, 1)
        assert tuple(conn.execute(VERSION_AGGREGATE).fetchone()) == (10 + 7, 1)
        # A side row of a version that no binding names adds it; one that disagrees with a binding adds a conflict.
        reference = json.dumps({"object": "archive", "version": "agree"})
        media_bindings._put_sides(conn, (
            media_bindings.SideRow("outside-only", True, object="archive", version="only", sha256="digest",
                                   size=5, reference="{}"),
            media_bindings.SideRow("outside-agree", True, object="archive", version="agree", sha256="digest",
                                   size=12, reference=reference)))
        assert tuple(conn.execute(VERSION_AGGREGATE).fetchone()) == (10 + 7 + 5, 2)

    assert plan[1] == "SCAN media_bindings USING COVERING INDEX media_bindings_version", plan
    assert not any("TEMP B-TREE" in step for step in plan), plan


def table_shape(conn, table):
    """A table's columns in order, its foreign keys and its indexes' key columns, with staged names read as live."""
    columns = [tuple(row) for row in conn.execute(f"PRAGMA table_info({table})")]
    keys = [(row[2].removesuffix("_staged"), row[3], row[4], row[6])
            for row in conn.execute(f"PRAGMA foreign_key_list({table})")]
    indexes = sorted((unique, origin, partial, [tuple(row) for row in conn.execute(f"PRAGMA index_xinfo({name})")])
                     for _seq, name, unique, origin, partial in conn.execute(f"PRAGMA index_list({table})"))
    return columns, keys, indexes


@pytest.mark.parametrize("ledger", ["new", "upgraded from the first cache columns"])
def test_a_rebuild_stages_each_projected_table_in_its_live_shape(tmp_path, ledger):
    """Catches a column or index added to a live projected table and not to its staged twin, or the reverse: the
    swap would publish a table without it, and an older package's positional inserts would shift its values. The
    upgraded cache also keeps each original's read time as the owner's, so the upgrade evicts nothing earlier."""
    store = media_jobs.MediaJobStore(tmp_path)
    if ledger != "new":
        with closing(store._connect()) as conn, conn:
            conn.execute("DROP TABLE media_cache")
            conn.execute("CREATE TABLE media_cache (binary_rel TEXT PRIMARY KEY, reference TEXT NOT NULL, "
                         "sha256 TEXT NOT NULL, identity TEXT NOT NULL, last_read REAL NOT NULL)")
            conn.execute("INSERT INTO media_cache VALUES ('Notes/a.bin', '{}', 'digest', 'identity', 12.5)")

    # The schema change above moves the ledger's schema cookie, so this open upgrades the cache table.
    with closing(store._connect()) as conn, conn:
        media_bindings._create_staged(conn, 7)
        live = {table: table_shape(conn, table) for table in media_bindings._SWAP_TABLES}
        staged = {table: table_shape(conn, f"{table}_staged") for table in media_bindings._SWAP_TABLES}
        read_times = [tuple(row) for row in conn.execute("SELECT last_read, owner_read FROM media_cache")]

    assert live == staged
    assert read_times == ([] if ledger == "new" else [(12.5, 12.5)])


def test_the_covering_aggregate_matches_the_total_that_deltas_and_a_rebuild_stamp(
        stored, selected_store, store_thread):
    """Catches a running total that drifts from the rows it summarises: a delta that counts a shared version twice
    or loses a conflict, and a rebuild that totals differently from the deltas it replaces."""
    assert media_bindings.recover(stored)
    bind_shared(store_thread, range(5), size=30, version="shared")
    bind(store_thread, range(3), size=10, prefix="single")
    odd = f"{NOTES}/shared-odd.bin"
    first = f"{NOTES}/shared-0.bin"
    put_page(store_thread, f"{odd}.md", like(odd, counted_page(first, 31, "shared"), first))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD

    with closing(media_jobs.MediaJobStore(stored, create=False)._connect(readonly=True)) as conn:
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + BINDING_AGGREGATE)]
        versions, _bytes, _conflicts = conn.execute(BINDING_AGGREGATE).fetchone()
    # A rebuild's swap renames the staged table and keeps its index under the staged name, which ends in `_version`.
    scans = [step for step in plan if step.startswith("SCAN media_bindings USING COVERING INDEX ")]
    assert len(scans) == 1 and scans[0].endswith("_version"), plan
    assert not any("TEMP B-TREE" in step for step in plan), plan
    assert versions == 4

    stamp = stamped(stored)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (30 + 3 * 10, 1)
    assert media_bindings.rebuild(stored)
    stamp = stamped(stored)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (30 + 3 * 10, 1)

    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(f"{odd}.md"),))))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    stamp = stamped(stored)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (30 + 3 * 10, 0)
    assert media_bindings.rebuild(stored)
    stamp = stamped(stored)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (30 + 3 * 10, 0)


@pytest.mark.parametrize("cause", ["side table ahead", "checkpoint moved by an older package"])
def test_a_side_generation_that_differs_from_the_checkpoints_is_never_counted_from_the_stamp(
        stored, selected_store, store_thread, cause):
    """Catches a reader that serves the stamped total once the side table and the checkpoint disagree: an older
    package that moved one of them wrote the rows that the total no longer describes."""
    assert media_bindings.recover(stored)
    bind(store_thread, range(3), size=400)
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    ledger = media_jobs.MediaJobStore(stored)
    with closing(ledger._connect(readonly=True)) as conn:
        conn.execute("BEGIN")
        counted = media_bindings._read_total(conn)
    assert (counted.used_bytes, counted.conflicts) == (3 * 400, 0)
    assert media_bindings.head_total(stored).used_bytes == 3 * 400
    state = checkpoint_of(stored)

    with closing(ledger._connect()) as conn, conn:
        if cause == "side table ahead":
            media_bindings._put_meta(conn, media_bindings._SIDE, state.generation + 1)
        else:  # an older package moves the checkpoint and knows neither the side table nor the stamp
            media_bindings._record(conn, dataclasses.replace(state, generation=state.generation + 1))

    with closing(ledger._connect(readonly=True)) as conn:
        conn.execute("BEGIN")
        uncounted = media_bindings._read_total(conn)
    assert uncounted.side_generation != uncounted.checkpoint.generation
    assert (uncounted.used_bytes, uncounted.conflicts) == (None, None)
    waiting = media_bindings.head_total(stored)
    assert (waiting.state, waiting.used_bytes) == (media_bindings.WAIT, None)
    with closing(ledger._connect(readonly=True)) as conn:
        assert not media_bindings.current(stored, conn, kind=media_bindings.ALLOWANCE)

    assert media_bindings.recover(stored)
    assert media_bindings.head_total(stored).used_bytes == 3 * 400


def test_a_version_shared_by_many_filings_counts_once_through_a_save_a_move_and_a_delete(
        stored, selected_store, store_thread):
    """Catches a delta that counts each filing of a shared version, or drops the version while another filing
    still names it: the running total, the covering aggregate and the census must agree after each write."""
    assert media_bindings.recover(stored)
    files = projector.Projector(stored, run=store_thread.run)
    filings = 60
    shared = [f"{NOTES}/shared-{number}.bin" for number in range(filings)]
    page = counted_page(shared[0], 30, "shared")

    def commit(**change):
        store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", **change)))

    def compare(expected):
        files.run_pass()
        suffix = media_bindings.head_total(stored)  # the projection has not followed the write yet
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        followed = media_bindings.head_total(stored)
        stamp = stamped(stored)
        census = media_allowance.reference_usage(stored)
        assert (suffix.state, followed.state) == (media_bindings.COUNTED, media_bindings.COUNTED)
        assert suffix.used_bytes == followed.used_bytes == census.used_bytes == expected
        assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (expected, 0)

    bind_shared(store_thread, range(filings), size=30, version="shared")
    compare(30)

    # A save: one filing records its own version, so two versions are counted and the shared one stays.
    commit(puts=(write.PagePut(f"{shared[0]}.md", counted_page(shared[0], 45, "own")),))
    compare(30 + 45)

    # A move: the filing keeps the shared version at a new path.
    moved = f"{NOTES}/moved.bin"
    commit(moves=(write.PageMove(f"{shared[1]}.md", f"{moved}.md", body=like(moved, page, shared[0])),))
    compare(30 + 45)

    # Deletes: the shared version stays while two filings name it, and leaves with the last of them.
    commit(deletes=tuple(write.PageDelete(f"{path}.md") for path in shared[2:-1]))
    compare(30 + 45)
    commit(deletes=(write.PageDelete(f"{shared[-1]}.md"), write.PageDelete(f"{moved}.md")))
    compare(45)
    commit(deletes=(write.PageDelete(f"{shared[0]}.md"),))
    compare(0)


@pytest.mark.parametrize("fix", ["save the governed page", "edit the outside copy"])
def test_a_binding_and_an_outside_page_that_disagree_make_both_totals_unknown_until_one_is_fixed(
        stored, selected_store, store_thread, fix):
    """Catches a total that picks one of two disagreeing rows (an undercount that admits an upload the census
    refuses), and a conflict that no later fix clears. The outside copy counts through a side row, as a sync
    copy does; the governed page counts through a binding."""
    outside = f"{NOTES}/.outside/original.bin"
    copy = stored / f"{outside}.md"
    copy.parent.mkdir()
    copy.write_bytes(counted_page(outside, 20, "shared-version"))
    assert media_bindings.recover(stored)
    files = projector.Projector(stored, run=store_thread.run)

    def totals():
        files.run_pass()
        return media_bindings.head_total(stored), media_allowance.reference_usage(stored), stamped(stored)

    head, census, stamp = totals()
    assert (head.used_bytes, census.used_bytes) == (20, 20)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (20, 0)

    governed = f"{NOTES}/conflicting.bin"
    put_page(store_thread, f"{governed}.md", like(governed, counted_page(outside, 25, "shared-version"), outside))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    head, census, stamp = totals()

    pages = {f"{outside}.md", f"{governed}.md"}
    assert (head.state, head.used_bytes, census.used_bytes) == (media_bindings.UNKNOWN, None, None)
    assert head.blockers and {path for path, _reason in head.blockers} <= pages
    assert census.blockers and {blocker.path for blocker in census.blockers} <= pages
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (25, 1)

    if fix == "save the governed page":
        put_page(store_thread, f"{governed}.md", like(governed, counted_page(outside, 20, "shared-version"), outside))
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    else:
        copy.write_bytes(counted_page(outside, 25, "shared-version"))
        assert media_bindings.check_outside(stored)
    head, census, stamp = totals()
    expected = 20 if fix == "save the governed page" else 25
    assert (head.state, head.used_bytes, census.used_bytes) == (media_bindings.COUNTED, expected, expected)
    assert (stamp.used_bytes, stamp.conflicts) == aggregate(stored) == (expected, 0)


def bind_reuse_candidates(store_thread, numbers, *, size):
    """One companion per number, each for its own original, each recording its own version of the same bytes."""
    first = f"{NOTES}/reuse-0.bin"
    puts = tuple(write.PagePut(f"{NOTES}/reuse-{number}.bin.md",
                               like(f"{NOTES}/reuse-{number}.bin", counted_page(first, size, f"reuse-{number}"), first))
                 for number in numbers)
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=puts)))


def bind_conflicts(store_thread, numbers):
    """Two companions per number that record one stored version with two sizes, so the version conflicts."""
    puts = []
    for number in numbers:
        first, second = f"{NOTES}/conflict-{number}-a.bin", f"{NOTES}/conflict-{number}-b.bin"
        puts.append(write.PagePut(f"{first}.md", counted_page(first, 30, f"conflict-{number}")))
        puts.append(write.PagePut(f"{second}.md", like(second, counted_page(first, 31, f"conflict-{number}"), first)))
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(puts))))


def unparsed_pages(numbers) -> list[str]:
    return [f"{NOTES}/unparsed-{number:02d}.bin.md" for number in numbers]


def put_unparsed(store_thread, numbers):
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, UNPARSED) for rel in unparsed_pages(numbers)))))


def test_one_total_read_names_at_most_five_blockers_and_offers_at_most_eight_reuse_versions(
        stored, selected_store, store_thread):
    """Catches a read whose cost or answer grows with the pages that block the total or the filings that could be
    reused: each read stays at five named pages and eight reuse versions however many exist."""
    assert media_bindings.recover(stored)
    digest = hashlib.sha256(f"{NOTES}/reuse-0.bin".encode()).hexdigest()
    reuse = digest, 30, "1"
    bind_reuse_candidates(store_thread, range(12), size=30)
    bind_conflicts(store_thread, range(7))
    put_unparsed(store_thread, range(2))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    ledger = media_jobs.MediaJobStore(stored)

    def read():
        with closing(ledger._connect(readonly=True)) as conn:
            conn.execute("BEGIN")
            return media_bindings._read_total(conn, reuse=reuse)

    # Two unknown rows and seven conflicting versions: the five names are the two rows, then three witnesses.
    total = read()
    assert total.conflicts == 7
    assert [path for path, _reason in total.unknown[:2]] == unparsed_pages(range(2))
    assert [reason for _path, reason in total.unknown[2:]] == [media_bindings._CONFLICT] * 3
    # Twelve versions share these bytes: the slice is the eight lowest originals, one filing each.
    assert [binary for binary, _reference in total.reuse] == sorted(
        f"{NOTES}/reuse-{number}.bin" for number in range(12))[:media_bindings.REUSE_LIMIT]
    assert len(media_bindings.reuse_versions(stored, *reuse)) == media_bindings.REUSE_LIMIT == 8
    assert len(media_bindings.head_total(stored).blockers) == 5

    # Seven unknown rows: all five names are rows, and no conflict is named.
    put_unparsed(store_thread, range(2, 7))
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    total = read()
    assert [path for path, _reason in total.unknown] == unparsed_pages(range(5))
    assert total.conflicts == 7

    # Three more pages that the projection has not followed: the suffix's blockers join and are cut at five again.
    put_unparsed(store_thread, range(7, 10))
    head = media_bindings.head_total(stored)
    assert head.state == media_bindings.UNKNOWN and head.rows == 3
    assert len(head.blockers) == 5


def test_a_total_read_that_a_publication_interrupts_still_answers_from_one_checkpoint(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a read that spans two ledger transactions: the reuse slice and the followed row would come from a
    projection that a follow published after the checkpoint was read, so the answer would describe no projection."""
    assert media_bindings.recover(stored)
    digest = hashlib.sha256(f"{NOTES}/reuse-0.bin".encode()).hexdigest()
    reuse = digest, 30, "1"
    bind_reuse_candidates(store_thread, range(10), size=30)
    assert media_bindings.follow_until(stored).state == media_bindings.HEAD
    before = checkpoint_of(stored)
    leaving = [f"{NOTES}/reuse-{number}.bin" for number in range(3)]
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=tuple(write.PageDelete(f"{binary}.md") for binary in leaving))))
    reuse_rows = media_bindings._reuse_rows

    def publish_then_read(*args, **kwargs):
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        return reuse_rows(*args, **kwargs)

    ledger = media_jobs.MediaJobStore(stored)
    with monkeypatch.context() as interrupted, closing(ledger._connect(readonly=True)) as conn:
        interrupted.setattr(media_bindings, "_reuse_rows", publish_then_read)
        conn.execute("BEGIN")
        during = media_bindings._read_total(conn, reuse=reuse)

    assert checkpoint_of(stored).seq > before.seq
    assert (during.checkpoint, during.identity.seq) == (before, before.seq)
    assert [binary for binary, _reference in during.reuse] == [f"{NOTES}/reuse-{number}.bin" for number in range(8)]
    with closing(ledger._connect(readonly=True)) as conn:
        conn.execute("BEGIN")
        after = media_bindings._read_total(conn, reuse=reuse)
    assert after.checkpoint.seq == after.identity.seq > before.seq
    assert [binary for binary, _reference in after.reuse] == [f"{NOTES}/reuse-{number}.bin" for number in range(3, 10)]


def count_ledger_steps(monkeypatch) -> list[int]:
    """Count the SQLite virtual-machine steps of every ledger connection opened from now on, in units of 100."""
    steps = [0]
    connect = media_jobs.MediaJobStore._connect

    def count():
        steps[0] += 1
        return 0

    def counting(self, *args, **kwargs):
        conn = connect(self, *args, **kwargs)
        conn.set_progress_handler(count, 100)
        return conn

    monkeypatch.setattr(media_jobs.MediaJobStore, "_connect", counting)
    return steps


def bind_a_conflicted_version(store_thread, name, filings, *, odd_pages):
    """``filings`` companions that record one stored version at one size, and ``odd_pages`` that record another size."""
    bind_shared(store_thread, range(filings), size=30, version=name, prefix=name)
    first = f"{NOTES}/{name}-0.bin"
    odd = [f"{NOTES}/{name}-odd-{number}.bin" for number in range(odd_pages)]
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(f"{path}.md", like(path, counted_page(first, 31, name), first)) for path in odd))))
    return odd


def steps_to_read_the_filings(stored, steps, name) -> int:
    """What one read of every filing of a stored version costs: the yardstick for a read that must not do it."""
    ledger = media_jobs.MediaJobStore(stored)
    object_id = hashlib.sha256(f"{NOTES}/{name}-0.bin".encode()).hexdigest()
    with closing(ledger._connect(readonly=True)) as conn:
        before = steps[0]
        conn.execute("SELECT companion_rel, binary_rel FROM media_bindings WHERE reference IS NOT NULL "
                     "AND json_extract(reference, '$.object') = ? AND json_extract(reference, '$.version') = ?",
                     (object_id, name)).fetchall()
        return steps[0] - before


def commit_deletes(store_thread, pages):
    store_thread.run(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=tuple(write.PageDelete(f"{page}.md") for page in pages))))


@pytest.mark.parametrize("resolution", ["delete the odd page", "save the odd page with the shared size"])
def test_a_suffix_that_resolves_a_conflict_counts_without_reading_the_filings(
        stored, selected_store, store_thread, monkeypatch, resolution):
    """Catches a suffix correction that reads every filing of the version to learn that it no longer conflicts: the
    work must follow the filings that the suffix changes, not the filings that the version has. The same suffix
    resolves a conflict among 20 filings and among 600, and the larger one may cost no more than a quarter of
    one read of its filings more than the smaller."""
    assert media_bindings.recover(stored)
    steps = count_ledger_steps(monkeypatch)
    cost, yardstick = {}, {}
    for name, filings in (("small", 20), ("large", 600)):
        [odd] = bind_a_conflicted_version(store_thread, name, filings, odd_pages=1)
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        assert media_bindings.head_total(stored).state == media_bindings.UNKNOWN
        assert (stamped(stored).used_bytes, stamped(stored).conflicts) == aggregate(stored) == (
            30 * (1 if name == "small" else 2), 1)
        yardstick[name] = steps_to_read_the_filings(stored, steps, name)
        if resolution == "delete the odd page":
            commit_deletes(store_thread, [odd])
        else:
            first = f"{NOTES}/{name}-0.bin"
            put_page(store_thread, f"{odd}.md", like(odd, counted_page(first, 30, name), first))
        before = steps[0]
        total = media_bindings.head_total(stored)
        cost[name] = steps[0] - before

        assert (total.state, total.used_bytes, total.rows) == (
            media_bindings.COUNTED, 30 * (1 if name == "small" else 2), 1)
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        assert aggregate(stored) == (30 * (1 if name == "small" else 2), 0)

    print("STEPS", cost, yardstick)
    assert (cost["large"] - cost["small"]) * 4 < yardstick["large"], (cost, yardstick)


def test_a_suffix_that_leaves_a_conflict_names_a_surviving_page_without_reading_the_filings(
        stored, selected_store, store_thread, monkeypatch):
    """Catches a suffix correction that reads every filing of a still conflicting version to find a page to name:
    it seeks one witness that the suffix did not remove, among 20 filings or among 600."""
    assert media_bindings.recover(stored)
    steps = count_ledger_steps(monkeypatch)
    cost, yardstick = {}, {}
    for name, filings in (("small", 20), ("large", 600)):
        odd = bind_a_conflicted_version(store_thread, name, filings, odd_pages=2)
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        assert stamped(stored).conflicts == 1
        yardstick[name] = steps_to_read_the_filings(stored, steps, name)
        commit_deletes(store_thread, odd[:1])
        before = steps[0]
        total = media_bindings.head_total(stored)
        cost[name] = steps[0] - before

        assert (total.state, total.used_bytes, total.rows) == (media_bindings.UNKNOWN, None, 1)
        [(witness, _reason)] = total.blockers
        assert witness != f"{odd[0]}.md" and witness.startswith(f"{NOTES}/{name}-")
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        assert stamped(stored).conflicts == 1
        commit_deletes(store_thread, odd[1:])
        assert media_bindings.follow_until(stored).state == media_bindings.HEAD
        assert stamped(stored).conflicts == 0

    print("STEPS", cost, yardstick)
    assert (cost["large"] - cost["small"]) * 4 < yardstick["large"], (cost, yardstick)
