"""Retained media computation survives bookkeeping without replacing user evidence."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest

from evermatter import (
    deferred_index,
    extract,
    media_jobs,
    media_processing,
    media_worker,
    preserve,
    provenance,
)


def _pending_job(vault, *, durable: bool):
    result = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="retained.mp3", data=b"media"
    )
    job = media_jobs.MediaJob(
        binary_path=vault / result.path,
        sidecar_path=vault / result.sidecar_path,
        media_type="audio",
    )
    store = media_jobs.MediaJobStore(vault) if durable else None
    if store is not None:
        store.enqueue(job)
        job = store.claim_next()
        assert job is not None
    return job, store


def _backlink(sidecar, destination="compiled"):
    before = sidecar.read_text(encoding="utf-8")
    sidecar.write_text(
        preserve._set_frontmatter_field(before, "ingested_into", f"[{destination}]"), encoding="utf-8"
    )


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("failed", [False, True])
def test_backlinks_during_extraction_keep_computation_and_latest_metadata(
    vault, monkeypatch, durable, failed
):
    job, store = _pending_job(vault, durable=durable)
    original = job.sidecar_path.read_text(encoding="utf-8")
    calls = []

    def compute(*_args, **_kwargs):
        calls.append(True)
        _backlink(job.sidecar_path)
        if failed:
            raise extract.ExtractionUnavailable("decoder missing")
        return extract.ExtractResult(text="retained transcript", media_type="audio", engine="test")

    monkeypatch.setattr(extract, "extract_text", compute)
    worker = media_worker.MediaWorker(vault, execution_mode="process" if durable else "inline")
    worker._process(job)
    if store is not None:
        [retained] = store.pending_results()
        assert retained.sidecar_before_evidence_version == provenance.evidence_version(original)
        worker._drain_parent_results()
        assert store.pending_result_count() == 0
    content = job.sidecar_path.read_text(encoding="utf-8")
    assert "ingested_into: [compiled]" in content
    assert ("processing_state: blocked" if failed else "retained transcript") in content
    assert calls == [True]


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("edit", ["body", "metadata", "binary"])
def test_material_or_binary_edits_with_backlinks_never_publish_old_transcript(
    vault, monkeypatch, durable, edit
):
    job, store = _pending_job(vault, durable=durable)

    def compute(*_args, **_kwargs):
        _backlink(job.sidecar_path)
        if edit == "body":
            with job.sidecar_path.open("a", encoding="utf-8") as stream:
                stream.write("\nuser evidence\n")
        elif edit == "metadata":
            before = job.sidecar_path.read_text(encoding="utf-8")
            job.sidecar_path.write_text(before.replace("---\n", "---\nconfidentiality: restricted\n", 1))
        else:
            job.binary_path.write_bytes(b"replacement media")
        return extract.ExtractResult(text="obsolete transcript", media_type="audio", engine="test")

    monkeypatch.setattr(extract, "extract_text", compute)
    worker = media_worker.MediaWorker(vault, execution_mode="process" if durable else "inline")
    worker._process(job)
    if store is not None:
        worker._drain_parent_results()
        assert store.pending_result_count() == 0
        assert store.get(job.id).do_ocr
    content = job.sidecar_path.read_text(encoding="utf-8")
    assert "obsolete transcript" not in content
    assert "ingested_into: [compiled]" in content
    if edit == "body":
        assert "user evidence" in content
    elif edit == "metadata":
        assert "confidentiality: restricted" in content


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("edit", ["backlink", "body"])
def test_media_cas_race_revalidates_before_reusing_computation(vault, monkeypatch, durable, edit):
    job, store = _pending_job(vault, durable=durable)
    calls = []
    publications = []
    real_commit = preserve.commit_media_sidecar_writes

    def compute(*_args, **_kwargs):
        calls.append(True)
        return extract.ExtractResult(text="one computation", media_type="audio", engine="test")

    def race(root, writes, **kwargs):
        publications.append(True)
        if len(publications) == 1:
            _backlink(job.sidecar_path)
            if edit == "body":
                with job.sidecar_path.open("a", encoding="utf-8") as stream:
                    stream.write("\nlatest user evidence\n")
        return real_commit(root, writes, **kwargs)

    monkeypatch.setattr(extract, "extract_text", compute)
    monkeypatch.setattr(preserve, "commit_media_sidecar_writes", race)
    worker = media_worker.MediaWorker(vault, execution_mode="process" if durable else "inline")
    worker._process(job)
    if store is not None:
        worker._drain_parent_results()
        worker._drain_parent_results()
        assert store.pending_result_count() == 0
    content = job.sidecar_path.read_text(encoding="utf-8")
    assert ("one computation" in content) is (edit == "backlink")
    assert "ingested_into: [compiled]" in content
    assert calls == [True]
    assert len(publications) == (2 if edit == "backlink" else 1)
    if edit == "body":
        assert "latest user evidence" in content


@pytest.mark.parametrize("published", [False, True])
def test_parent_recovers_prepared_result_after_backlinks_without_replacing_completed_bytes(
    vault, monkeypatch, published
):
    job, store = _pending_job(vault, durable=True)
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: extract.ExtractResult(
        text="retained across restart", media_type="audio", engine="test"
    ))
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._process(job)
    real_commit = preserve.commit_media_sidecar_writes
    real_complete = worker._complete_deferred_graph_completion
    if published:
        monkeypatch.setattr(worker, "_complete_deferred_graph_completion", lambda *_a, **_k: False)
    else:
        def fail_before_publish(*_args, **_kwargs):
            raise OSError("publication interrupted")
        monkeypatch.setattr(preserve, "commit_media_sidecar_writes", fail_before_publish)
    worker._drain_parent_results()
    [retained] = store.pending_results()
    assert retained.target_evidence_version is not None
    _backlink(job.sidecar_path)
    latest = job.sidecar_path.read_bytes()
    monkeypatch.setattr(preserve, "commit_media_sidecar_writes", real_commit)
    monkeypatch.setattr(worker, "_complete_deferred_graph_completion", real_complete)
    worker._drain_parent_results()
    assert store.pending_result_count() == 0
    content = job.sidecar_path.read_text(encoding="utf-8")
    assert "retained across restart" in content
    assert "ingested_into: [compiled]" in content
    assert deferred_index.snapshot_full(vault) == []
    if published:
        assert job.sidecar_path.read_bytes() == latest


def test_parent_does_not_call_changed_binary_a_foreign_completed_extraction(vault, monkeypatch):
    job, store = _pending_job(vault, durable=True)
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: extract.ExtractResult(
        text="old computation", media_type="audio", engine="test"
    ))
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._process(job)
    before = job.sidecar_path.read_text(encoding="utf-8")
    job.sidecar_path.write_text(preserve.render_sidecar_extraction(
        before, text="foreign completed transcript", engine="manual"
    ))
    job.binary_path.write_bytes(b"new binary")
    latest = job.sidecar_path.read_bytes()
    worker._drain_parent_results()
    # The transcript written meanwhile stays, and the result of the old bytes ends only the stage that it holds.
    assert job.sidecar_path.read_bytes() == latest
    assert store.pending_result_count() == 0
    assert store.get(job.id) is None


@pytest.mark.parametrize("original", ["replaced", "unreadable"])
def test_a_failure_of_older_bytes_never_ends_the_job_of_the_current_original(vault, monkeypatch, original):
    """Defect: a failure computed from an original that was then replaced reached the new original's page, and nothing
    read the new bytes. The page must wait, and the job must run again on the original as it is."""
    stored = preserve.preserve_bytes(
        vault, scope="Rental", category="documents", filename="lease.pdf", data=b"first pdf bytes"
    )
    binary, sidecar = vault / stored.path, vault / stored.sidecar_path
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(binary_path=binary, sidecar_path=sidecar, media_type="pdf"))
    job = store.claim_next()
    assert job is not None
    before = sidecar.read_text(encoding="utf-8")
    assert store.record_result(
        job, kind="failure", sidecar_before_hash=media_worker.content_hash(before),
        sidecar_before_evidence_version=media_worker._basis_version_or_none(before),
        binary_identity=media_worker._result_binary_identity(media_worker._binary_identity(binary)),
        payload={"error": "decoder failed", "next_action": "replace the file"},
        terminal_state=media_jobs.FAILED,
    )
    if original == "replaced":
        binary.write_bytes(b"second pdf bytes")
        media_processing.reconcile_media(vault, binary)  # renders the page for the new bytes
    else:
        binary.unlink()

    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._drain_parent_results()

    page = sidecar.read_text(encoding="utf-8")
    assert "decoder failed" not in page and "processing_state: pending" in page
    waiting = store.get(job.id)
    assert waiting is not None and waiting.state == media_jobs.PENDING and waiting.do_ocr
    with sqlite3.connect(media_jobs.job_store_path(vault)) as ledger:
        ledger.execute("UPDATE jobs SET retry_at = NULL")  # the wait before the next claim has passed
    if original == "unreadable":
        binary.write_bytes(b"first pdf bytes")  # the original is back, as a sync restores it
    monkeypatch.setattr(extract, "extract_text", lambda path, **_kwargs: extract.ExtractResult(
        text=f"Read from {Path(path).read_bytes().decode()}.", media_type="pdf", engine="test"))
    assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1) == 0
    worker._drain_parent_results()
    page = sidecar.read_text(encoding="utf-8")
    current = "second pdf bytes" if original == "replaced" else "first pdf bytes"
    assert f"Read from {current}." in page and "processing_state: completed" in page


@pytest.mark.parametrize("original", ["replaced", "unreadable"])
def test_an_original_that_changes_under_every_run_ends_its_job_failed_on_the_page(vault, monkeypatch, original):
    """Defect: a result whose original changed, or could not be read, sent its job back at once, with no wait and no
    bound, so the page said pending for good. Each return must wait, and after the last one the page and the job must
    say that the job failed, and why."""
    stored = preserve.preserve_bytes(
        vault, scope="Rental", category="documents", filename="lease.pdf", data=b"pdf bytes 0"
    )
    binary, sidecar = vault / stored.path, vault / stored.sidecar_path
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(binary_path=binary, sidecar_path=sidecar, media_type="pdf"))
    monkeypatch.setattr(extract, "extract_text", lambda path, **_kwargs: extract.ExtractResult(
        text=f"Read from {Path(path).read_bytes().decode()}.", media_type="pdf", engine="test"))
    worker = media_worker.MediaWorker(vault, execution_mode="process")

    for run in range(1, media_jobs.STALE_RESULT_RETURNS + 2):
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1) == 0
        if original == "replaced":
            binary.write_bytes(f"pdf bytes {run}".encode())  # a sync rewrites the file after each read
        else:
            binary.unlink()
        worker._drain_parent_results()
        if original == "unreadable":
            binary.write_bytes(b"pdf bytes 0")
        [job] = media_jobs.status(vault)["jobs"]
        if run > media_jobs.STALE_RESULT_RETURNS:
            break
        assert (job["state"], job["attempts"]) == (media_jobs.PENDING, run)
        assert "processing_state: pending" in sidecar.read_text(encoding="utf-8")
        with sqlite3.connect(media_jobs.job_store_path(vault)) as ledger:
            [(retry_at,)] = ledger.execute("SELECT retry_at FROM jobs").fetchall()
            assert retry_at is not None and retry_at > time.time()
            ledger.execute("UPDATE jobs SET retry_at = NULL")  # the wait before the next claim has passed

    reason = media_jobs.STALE_ORIGINAL_CHANGED if original == "replaced" else media_jobs.STALE_ORIGINAL_UNREADABLE
    assert (job["state"], job["attempts"], job["error"]) == (media_jobs.FAILED, run, reason)
    page = sidecar.read_text(encoding="utf-8")
    assert "processing_state: failed" in page and reason in page and "Read from" not in page
    assert store.pending_result_count() == 0


def test_invalid_yaml_never_matches_another_invalid_evidence_version(vault, monkeypatch):
    job, _store = _pending_job(vault, durable=False)
    job.sidecar_path.write_text("---\ninvalid: [\n---\n## Extracted text\n")

    def compute(*_args, **_kwargs):
        job.sidecar_path.write_text("---\ninvalid: {\n---\n## Extracted text\n")
        return extract.ExtractResult(text="unsafe result", media_type="audio", engine="test")

    monkeypatch.setattr(extract, "extract_text", compute)
    worker = media_worker.MediaWorker(vault, execution_mode="inline")
    worker._process(job)
    assert "unsafe result" not in job.sidecar_path.read_text(encoding="utf-8")


def test_legacy_result_keeps_exact_byte_protection_after_backlinks(vault):
    job, store = _pending_job(vault, durable=True)
    before = job.sidecar_path.read_text(encoding="utf-8")
    identity = media_worker._binary_identity(job.binary_path)
    assert store.record_result(
        job, kind="extraction", sidecar_before_hash=media_worker.content_hash(before),
        binary_identity=media_worker._result_binary_identity(identity),
        payload={"text": "legacy computation", "engine": "test"},
    )
    _backlink(job.sidecar_path)
    latest = job.sidecar_path.read_bytes()
    media_worker.MediaWorker(vault, execution_mode="process")._drain_parent_results()
    assert job.sidecar_path.read_bytes() == latest
    returned = store.get(job.id)
    assert (returned.state, returned.last_error) == (media_jobs.PENDING, media_jobs.STALE_SIDECAR_CHANGED)
    assert returned.do_ocr
