"""The `.md.bin` repair's choice of pages, and its reruns, on a file-mode vault.

Every case starts from one page that an earlier release left: a Markdown original stored as `.md.bin`
with a page that declares no media type. The store-mode end to end case is in
`test_markdown_original_repair_store.py`.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from evermatter import (
    add,
    extract,
    markdown_original_repair,
    media_jobs,
    media_worker,
    preserve,
    state_paths,
)
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope

ORIGINAL = "# Tank log\n\nThe zebrafish tank is cleaned on Friday.\n".encode("utf-16")


def _legacy_capture(vault: Path, source_schema, monkeypatch) -> tuple[Path, Path]:
    """The page and original that the earlier release's capture of a `.md` file left."""
    monkeypatch.setattr(add, "stored_artifact_suffix", lambda suffix: ".md.bin" if suffix.lower() == ".md" else suffix)
    saved = add.add(
        vault, source_schema, title="Tank log", content="", source_type="session",
        artifact=add.SourceArtifact(io.BytesIO(ORIGINAL), "tank-log.md", "text/markdown"),
    )
    assert saved.artifact_path.endswith(".md.bin")
    return vault / saved.path, vault / saved.artifact_path


def _declare(page: Path, **fields: str) -> None:
    text = page.read_text(encoding="utf-8")
    for name, value in fields.items():
        text = preserve._set_frontmatter_field(text, name, value)  # noqa: SLF001 - the sidecar's own field writer
    page.write_text(text, encoding="utf-8")


def _repair(vault: Path, **arguments) -> dict:
    with library_scope():
        return markdown_original_repair.repair(vault, **arguments)


def _drain(vault: Path) -> None:
    store = media_jobs.MediaJobStore(vault)
    worker = media_worker.MediaWorker(vault, execution_mode="inline")
    while (claimed := store.claim_next()) is not None:
        outcome = worker._process(claimed)  # noqa: SLF001 - one claimed job, settled as the service's child loop settles it
        if outcome.state == media_jobs.FAILED:
            store.mark(claimed, media_jobs.FAILED, outcome.error)
        else:
            store.complete(claimed)


def _legacy(vault, page, original) -> None:
    """The page as captured: it declares nothing."""


def _a_user_file(vault, page, original) -> None:
    text = page.read_text(encoding="utf-8").replace("original_filename: tank-log.md\n", "original_filename: tank-log.md.bin\n")
    page.write_text(text, encoding="utf-8")


def _already_extracted(vault, page, original) -> None:
    """The page after the repair and the worker's drain: its text is in the page."""
    _repair(vault, dry_run=False)
    _drain(vault)
    assert "extracted_by: text:utf-16" in page.read_text(encoding="utf-8")


def _another_media_type(vault, page, original) -> None:
    _declare(page, media_type="image", extracted_by="pending")


def _original_missing(vault, page, original) -> None:
    original.unlink()


def _read_only_folder(vault, page, original) -> None:
    (vault / "Knowledge Base" / "_access.yaml").write_text("readonly:\n  - Sources\n", encoding="utf-8")


def _closed_folder(vault, page, original) -> None:
    (vault / "Knowledge Base" / "_access.yaml").write_text("excluded:\n  - Sources\n", encoding="utf-8")


def _declared_and_waiting_with_no_job(vault, page, original) -> None:
    _declare(page, media_type="text", extracted_by="pending")


def _declared_and_waiting_with_a_job(vault, page, original) -> None:
    _declare(page, media_type="text", extracted_by="pending")
    media_jobs.MediaJobStore(vault).enqueue(media_jobs.MediaJob(binary_path=original, sidecar_path=page, media_type="text"))


@pytest.mark.parametrize(
    ("arrange", "expected"),
    [
        pytest.param(_legacy, {"to_repair": 1}, id="a page that declares nothing is repaired"),
        pytest.param(_a_user_file, {}, id="a user's own x.md.bin is not repaired"),
        pytest.param(_already_extracted, {"already_extracted": 1}, id="a page that already holds its text is not repaired"),
        pytest.param(_another_media_type, {"skipped": 1}, id="a page that declares another media type is left alone"),
        pytest.param(_original_missing, {"skipped": 1}, id="a page whose original is missing is skipped"),
        pytest.param(_read_only_folder, {"skipped": 1}, id="a page in a read-only folder is skipped"),
        pytest.param(_closed_folder, {}, id="a page in a closed folder is in no count"),
        pytest.param(_declared_and_waiting_with_no_job, {"to_repair": 1}, id="a page that waits with no job is repaired again"),
        pytest.param(_declared_and_waiting_with_a_job, {"in_progress": 1}, id="a page that waits with a live job is left to the worker"),
    ],
)
def test_the_repair_selects_only_a_page_that_a_markdown_original_left_unextracted(
    vault, source_schema, monkeypatch, arrange, expected
):
    """Catches a repair that declares a user's own binary as text, rewrites a page that holds its text or has
    a worker, writes a page whose original is gone or whose folder is read-only, or skips one that waits."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    page, original = _legacy_capture(vault, source_schema, monkeypatch)
    arrange(vault, page, original)
    before = page.read_bytes()

    report = _repair(vault)

    counted = {
        "to_repair": report["to_repair"], "already_extracted": report["already_extracted"],
        "in_progress": report["in_progress"], "skipped": sum(report["skipped"].values()),
    }
    assert {name: count for name, count in counted.items() if count} == expected
    assert page.read_bytes() == before  # a preview writes nothing
    if expected.get("skipped"):
        assert len(report["skipped_listed"]) == 1 and report["skipped_listed"][0]["path"].endswith(".md.bin.md")
    if expected.get("to_repair"):  # a preview shows the owner which pages it would repair, not only how many
        assert [path.endswith(".md.bin.md") for path in report["to_repair_listed"]] == [True]


def test_a_failed_extraction_is_reset_by_the_next_run_and_then_extracts(vault, source_schema, monkeypatch):
    """Catches a rerun that leaves a failed job failed, so the page never gets its text."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    page, original = _legacy_capture(vault, source_schema, monkeypatch)
    _repair(vault, dry_run=False)
    real = extract.extract_text
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("the reader crashed")))
    _drain(vault)
    assert "extracted_by: failed:ValueError" in page.read_text(encoding="utf-8")
    assert _repair(vault)["recorded"] == {
        "pages": 1, "extracted": 0, "pending": 0, "failed": 1, "not_repaired": 0, "page_not_found": 0,
    }

    monkeypatch.setattr(extract, "extract_text", real)
    report = _repair(vault, dry_run=False)
    _drain(vault)

    assert (report["to_repair"], report["reset"], report["updated"]) == (1, 1, 1)
    assert "extracted_by: text:utf-16" in page.read_text(encoding="utf-8")
    assert _repair(vault)["recorded"]["extracted"] == 1


def test_a_failed_job_that_the_store_does_not_reset_leaves_its_page_as_it_is(vault, source_schema, monkeypatch):
    """Catches a write that moves a page from failed to pending while its job stays failed, because the store
    refuses to reset a row that holds an explicit reprocess request."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    page, original = _legacy_capture(vault, source_schema, monkeypatch)
    _repair(vault, dry_run=False)
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("the reader crashed")))
    _drain(vault)
    store = media_jobs.MediaJobStore(vault)
    with contextlib.closing(store._connect()) as conn, conn:  # noqa: SLF001 - the request a person's reprocess leaves on a row
        conn.execute("UPDATE jobs SET reprocess = 1")
    failed = page.read_bytes()

    preview = _repair(vault)
    written = _repair(vault, dry_run=False)

    assert preview["to_repair"] == 0
    assert list(preview["skipped"].values()) == [1] and preview["skipped_listed"][0]["path"].endswith(".md.bin.md")
    assert written["updated"] == 0 and page.read_bytes() == failed
    assert store.get_by_binary(original, media_type="text").state == media_jobs.FAILED


def test_the_record_keeps_the_earlier_media_type_and_extraction_state_and_no_page_text(vault, source_schema, monkeypatch):
    """Catches a record that copies the page, which erasing a captured Source would leave behind, or one that
    loses the state a later undo needs."""
    page, _original = _legacy_capture(vault, source_schema, monkeypatch)
    _declare(page, media_type="text", extracted_by="failed:ValueError")  # no job row: the failure was recorded, the job lost
    legacy_text = page.read_text(encoding="utf-8")
    record = state_paths.vault_state_dir(vault) / markdown_original_repair.RECORD_FILE

    _repair(vault, dry_run=False)

    (line,) = [json.loads(text) for text in record.read_text().splitlines() if '"before"' in text]
    assert (line["media_type_before"], line["extracted_by_before"]) == ("text", "failed:ValueError")
    assert "Tank log" not in record.read_text() and legacy_text not in record.read_text()


@pytest.mark.parametrize("crash", ["before the page is committed", "after the page is committed"])
def test_a_run_that_stopped_inside_a_chunk_is_finished_by_the_next_without_a_second_record(
    vault, source_schema, monkeypatch, crash
):
    """Catches a rerun that records the repaired text as the page's earlier text, leaves the earlier run's line
    unmarked, or leaves the page without its job."""
    page, original = _legacy_capture(vault, source_schema, monkeypatch)
    commit = preserve.commit_media_sidecar_writes

    def stops(root, writes):
        if crash.startswith("before"):
            raise RuntimeError("the process stopped")
        commit(root, writes)
        raise RuntimeError("the process stopped")

    monkeypatch.setattr(preserve, "commit_media_sidecar_writes", stops)
    with pytest.raises(RuntimeError, match="the process stopped"):
        _repair(vault, dry_run=False)
    monkeypatch.setattr(preserve, "commit_media_sidecar_writes", commit)
    record = state_paths.vault_state_dir(vault) / markdown_original_repair.RECORD_FILE
    assert [json.loads(line)["kind"] for line in record.read_text().splitlines()] == ["before"]
    assert media_jobs.MediaJobStore(vault).get_by_binary(original, media_type="text") is None

    report = _repair(vault, dry_run=False)

    lines = [json.loads(line) for line in record.read_text().splitlines()]
    assert [line["kind"] for line in lines] == ["before", "committed"]
    assert (lines[0]["media_type_before"], lines[0]["extracted_by_before"]) == (None, None)  # the page declared neither
    assert "Tank log" not in record.read_text()  # the record holds no page text
    assert (report["updated"], report["queued"]) == (1, 1)
    job = media_jobs.MediaJobStore(vault).get_by_binary(original, media_type="text")
    assert job is not None and job.state == media_jobs.PENDING
    assert vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))[0]["media_type"] == "text"
