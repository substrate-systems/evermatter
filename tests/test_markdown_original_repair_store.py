"""The `.md.bin` repair in a store-mode vault: a Markdown original that an earlier release stored as `.md.bin`
becomes searchable once the repair runs and the media worker drains its job."""

from __future__ import annotations

import io
import json

from test_vault_store_write_path import (  # noqa: F401 - the fixtures are the write-path suite's store-mode vault
    bm25_paths,
    coordinator_url,
    selected_store,
    served,
    stored,
    vault,
    writer,
)

from evermatter import (
    add,
    commands,
    markdown_original_repair,
    media_jobs,
    media_worker,
    state_paths,
    writer_lease,
)
from evermatter.governance.principal import library_scope
from evermatter.vault import content_hash, parse_frontmatter
from evermatter.vault_store import read

WORD = "zebrafish"
# A UTF-16 file with a byte order mark: the bytes that a UTF-8-only reader turns into nothing.
ORIGINAL = f"# Tank log\n\nThe {WORD} tank is cleaned on Friday.\n".encode("utf-16")


def _capture_as_the_earlier_release_did(root, source_schema, monkeypatch):
    """Capture a Markdown original under `.md.bin`, the stored name that the earlier release gave it."""
    monkeypatch.setattr(add, "stored_artifact_suffix", lambda suffix: ".md.bin" if suffix.lower() == ".md" else suffix)
    with writer_lease.active_manager().mutation_guard(root):
        return add.add(
            root, source_schema, title="Tank log", content="", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(ORIGINAL), "tank-log.md", "text/markdown"),
        )


def _drain_the_media_worker(root) -> None:
    store = media_jobs.MediaJobStore(root)
    worker = media_worker.MediaWorker(root, execution_mode="inline")
    while (claimed := store.claim_next()) is not None:
        outcome = worker._process(claimed)  # noqa: SLF001 - one claimed job, settled as the service's child loop settles it
        if outcome.state == media_jobs.FAILED:
            store.mark(claimed, media_jobs.FAILED, outcome.error)
        else:
            store.complete(claimed)


def test_a_markdown_original_stored_as_md_bin_is_searchable_after_the_repair_and_the_worker_drain(
    served, source_schema, selected_store, monkeypatch,  # noqa: F811
):
    """Catches a repair that finds no page in the store, edits more than the two fields, queues no job,
    or leaves the original unextracted, so search still sees only the title."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    saved = _capture_as_the_earlier_release_did(served, source_schema, monkeypatch)
    binary = served / saved.artifact_path
    assert saved.artifact_path.endswith(".md.bin")
    before = read.owned_bytes(served, saved.path)
    _drain_the_media_worker(served)
    assert bm25_paths(served, WORD) == []  # the defect: nothing extracts the original

    with library_scope():
        preview = commands.op_maintain_memory(served, mode="markdown-originals")

        assert (preview["to_repair"], preview["recorded"]["pages"]) == (1, 0)
        assert preview["to_repair_listed"] == [saved.path]
        assert read.owned_bytes(served, saved.path) == before
        assert media_jobs.MediaJobStore(served).get_by_binary(binary, media_type="text") is None
        assert not (state_paths.vault_state_dir(served) / markdown_original_repair.RECORD_FILE).exists()

        report = commands.op_maintain_memory(served, mode="markdown-originals", dry_run=False)

    after = read.owned_bytes(served, saved.path)
    assert (report["updated"], report["queued"]) == (1, 1)
    (fields_before, body_before), (fields_after, body_after) = (parse_frontmatter(page.decode())[:2] for page in (before, after))
    assert fields_after == {**fields_before, "media_type": "text", "extracted_by": "pending"}
    assert body_after == body_before
    recorded = [json.loads(line) for line in (state_paths.vault_state_dir(served) / markdown_original_repair.RECORD_FILE).read_text().splitlines()]
    assert [(line["kind"], line["path"]) for line in recorded] == [("before", saved.path), ("committed", saved.path)]
    assert (recorded[0]["media_type_before"], recorded[0]["extracted_by_before"]) == (None, None)
    assert recorded[0]["page_sha256_before"] == content_hash(before.decode())  # the record names the page without keeping its text
    job = media_jobs.MediaJobStore(served).get_by_binary(binary, media_type="text")
    assert job is not None and job.state == media_jobs.PENDING
    assert binary.read_bytes() == ORIGINAL

    _drain_the_media_worker(served)

    assert bm25_paths(served, WORD) == [saved.path]
    with library_scope():
        settled = commands.op_maintain_memory(served, mode="markdown-originals")
    assert (settled["to_repair"], settled["recorded"]["extracted"]) == (0, 1)
    assert "extracted_by: text:utf-16" in read.owned_bytes(served, saved.path).decode()
