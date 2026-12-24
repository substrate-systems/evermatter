"""Saved originals, what follows them, and what keeps them (OpenSpec forget-a-statement-everywhere, tasks 3.1, 3.9)."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from statement_scan import is_done, places
from test_collection_store_derived import DERIVED, derived, finish  # noqa: F401
from test_pooled_move_trash import _filing, _pool
from test_scene_frames import _FakeImg, _scene

from evermatter import (
    archive_members,
    extraction_parts,
    media_bindings,
    media_jobs,
    media_previews,
    media_store,
    onnx_asr_runtime,
    originals,
    preserve,
    scene_frames,
    source_custody,
    state_paths,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.statement_removal import bin_entries, deletion, report
from evermatter.statement_removal import originals as cleaner
from evermatter.statement_removal.marks import RemovalRefused
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import Wordings

WORDS = Wordings(["Mira swims"])
NEEDLES = ["mira swims", "mira-swims"]
SENTENCE = "Mira swims every Monday before work."
KB = "Knowledge Base"
CLIP = f"{KB}/Evidence/Test/clips/pool.mp4"


@contextlib.contextmanager
def boundary(vault: Path):
    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        yield


def clean(vault: Path, found, *, marked=(), progress: Progress | None = None) -> list[report.Outcome]:
    with boundary(vault):
        return cleaner.clean(vault, found, WORDS, marked=dict.fromkeys(marked, True), progress=progress or Progress())


def page(vault: Path, rel: str, fields: dict, text: str) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(vault_module.render_frontmatter_document(vault_module.serialize_frontmatter(fields), text), "utf-8")
    return path


def recording(vault: Path, *, extra: dict | None = None) -> dict[str, bytes]:
    """A clip with read text on its page, a part page, an older reading with a part, frames, a preview and a job."""
    binary = vault / CLIP
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"\x00video")
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    prior = f"{CLIP}.prior-1.md"
    page(vault, f"{CLIP}.md", {
        "type": "source", "title": "Pool", "evidence_file": CLIP, "binary_sha256": digest, "binary_size": 6,
        "extraction_parts": 2, "prior_extractions": [f"[[{prior.removesuffix('.md')}]]"], **(extra or {}),
    }, SENTENCE)
    page(vault, prior, {"type": "source", "extraction_parts": 2}, SENTENCE)
    for owner in (f"{CLIP}.md", prior):
        page(vault, extraction_parts.part_path(Path(owner), 2).as_posix(), {"type": "source"}, SENTENCE)
    with library_scope():
        scene_frames.write_scene_frames(vault, binary, [(_scene(10.0), _FakeImg())])
    record = media_previews._record_path(media_previews.store_path(vault), CLIP)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"path": CLIP, "sha256": digest}), "utf-8")
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(binary, binary.with_name("pool.mp4.md"), "video", do_ocr=True, do_clip=False))
    progress = onnx_asr_runtime._progress_path(vault, CLIP)
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text(json.dumps({"text": SENTENCE}), "utf-8")
    return tree(vault)


def tree(vault: Path) -> dict[str, bytes]:
    folder = vault / KB / "Evidence/Test"
    return {path.relative_to(vault).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_kept_original_and_its_read_text_stay_unchanged_and_are_named(vault) -> None:
    before = recording(vault)

    [outcome] = clean(vault, [CLIP])

    assert outcome.place == f"original {CLIP}" and outcome.state == "stays" and not outcome.letters_only
    assert "its bytes and its read text are unchanged and hold the words" in outcome.need
    assert SENTENCE in outcome.shown[f"{CLIP}.md"] and SENTENCE in outcome.shown[f"{CLIP}.prior-1.md"]
    assert tree(vault) == before


def test_a_removed_original_goes_with_everything_read_out_of_it(vault) -> None:
    before = recording(vault)
    neighbour = vault / f"{KB}/Evidence/Test/clips/pool.mp4.prior-notes.md"
    neighbour.write_text("John Smithson wrote this himself.", "utf-8")
    assert any(".parts/" in name for name in before) and any("scene-" in name for name in before)
    names = cleaner.family(vault, CLIP).pages
    assert {name for name in before if name.endswith(".md")} == set(names), "the caller cleans their history"

    assert is_done(clean(vault, [CLIP], marked=[CLIP]))

    assert list(tree(vault)) == [neighbour.relative_to(vault).as_posix()]
    assert not media_previews._record_path(media_previews.store_path(vault), CLIP).exists()
    assert not onnx_asr_runtime._progress_path(vault, CLIP).exists()
    assert media_jobs.MediaJobStore(vault).claim_next() is None
    assert places([state_paths.vault_state_dir(vault)], NEEDLES) == []
    assert is_done(clean(vault, [CLIP], marked=[CLIP]))
    assert is_done(clean(vault, [CLIP])), "an original that is gone is not named as kept"


def test_an_original_with_read_text_goes_only_after_that_text_was_shown(vault) -> None:
    before = recording(vault)
    bare = f"{KB}/Evidence/Test/lake.jpg"
    (vault / bare).write_bytes(b"picture")

    with pytest.raises(RemovalRefused) as refused, boundary(vault):
        cleaner.clean(vault, [CLIP], WORDS, marked={CLIP: False}, progress=Progress())
    assert refused.value.code == "REMOVAL_NOT_SHOWN" and before.items() <= tree(vault).items()

    with boundary(vault):
        assert is_done(cleaner.clean(vault, [bare], WORDS, marked={bare: False}, progress=Progress()))
    assert tree(vault) == before, "a picture without a read-out text has none to show"


def test_a_removal_waits_for_the_worker_that_reads_the_original(vault) -> None:
    before = recording(vault)
    store = media_jobs.MediaJobStore(vault)
    job = store.claim_next()

    [outcome] = clean(vault, [CLIP], marked=[CLIP])
    assert outcome.state == "open" and tree(vault) == before

    store.return_for_retry(job, "stopped")
    assert is_done(clean(vault, [CLIP], marked=[CLIP]))
    assert tree(vault) == {}


@pytest.mark.parametrize("count", range(12))
def test_a_stop_after_any_file_ends_as_an_unbroken_run(vault, monkeypatch, count) -> None:
    before = recording(vault)
    unlink, done = deletion._unlink, []

    def stop(root, rel):
        if len(done) == count:
            raise KeyboardInterrupt
        done.append(rel)
        unlink(root, rel)

    progress = Progress()
    with monkeypatch.context() as patched:
        patched.setattr(deletion, "_unlink", stop)
        with pytest.raises(KeyboardInterrupt) if count < len(before) else contextlib.nullcontext():
            clean(vault, [CLIP], marked=[CLIP], progress=progress)

    assert is_done(clean(vault, [CLIP], marked=[CLIP], progress=progress))
    assert tree(vault) == {}
    assert not WORDS.holds(progress.state)


def test_an_original_whose_page_cannot_be_read_stays(vault) -> None:
    recording(vault)
    (vault / f"{CLIP}.md").write_bytes(b"\xff\xfe\xff")

    [outcome] = clean(vault, [CLIP], marked=[CLIP])

    assert outcome.state == "open" and (vault / CLIP).exists()


def test_an_original_whose_name_holds_the_words_is_named_by_its_memory_id(vault) -> None:
    binary = vault / KB / "Evidence/Test/mira-swims.pdf"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"%PDF")
    rel = binary.relative_to(vault).as_posix()
    page(vault, f"{rel}.md", {"type": "source", "evidence_file": rel, "exomem_id": "a-memory-id"}, "A lake.")

    [outcome] = clean(vault, [rel])

    assert outcome.place == "original a-memory-id" and not WORDS.holds(repr(outcome))


# Copies in a separate store


def stored(store: str, name: str) -> dict:
    return originals.StoredObject(1, store, "1", name * 64, "version-1", 50, "b" * 64).fields()


@pytest.mark.parametrize(("adapter", "who"), [
    ("filesystem", "whoever manages that disk"), ("b2", "the owner of the bucket"),
    ("media-edge", "the operator of the service"),
])
def test_a_store_that_forbids_deleting_is_named_with_who_can_delete_there(vault, monkeypatch, adapter, who) -> None:
    recording(vault, extra={"stored_object": stored("far", "a"), "replicas": [stored("second", "c")]})
    monkeypatch.setattr(originals, "configuration", lambda _root: {"store": "far", "adapter": adapter})
    monkeypatch.setattr(originals, "binding_for", lambda _root: None)
    progress = Progress()

    outcomes = clean(vault, [CLIP], marked=[CLIP], progress=progress)

    kept = {outcome.place: outcome.need for outcome in outcomes if outcome.state == "stays"}
    assert set(kept) == {"store far", "store second"}
    assert "still holds a removed original" in kept["store far"] and who in kept["store far"]
    assert tree(vault) == {} and not is_done(outcomes)
    assert clean(vault, [CLIP], marked=[CLIP], progress=progress) == outcomes, "a second run names the stores again"


def test_no_adapter_of_a_separate_store_can_delete_a_copy() -> None:
    """The day one can, `deletion.record_copies` must delete there instead of naming the store."""
    from evermatter import media_b2_store, media_edge_store

    for adapter in (media_store.FilesystemStore, media_b2_store.B2ReplicaStore, media_edge_store.EdgeStore):
        assert not [name for name in dir(adapter) if "delete" in name or "remove" in name], adapter


def test_the_copy_of_a_deleted_bin_entry_is_named_too(vault, monkeypatch) -> None:
    rel = f"{KB}/_trash/2026-01-02/pool.mp4"
    page(vault, f"{rel}.md", {"evidence_file": rel, "binary_sha256": "a" * 64, "binary_size": 5,
                              "stored_object": stored("far", "a")}, SENTENCE)
    (vault / rel).write_bytes(b"video")
    (vault / f"{rel}.meta.json").write_text(json.dumps({"original_path": CLIP, "trashed_at": "2026-01-02T12:00:00Z"}))
    progress = Progress()

    with boundary(vault):
        outcomes = bin_entries.clean(vault, WORDS, marked=[f"bin:{rel}"], progress=progress)

    assert is_done(outcomes)
    assert [outcome.place for outcome in deletion.recorded_copies(progress)] == ["store far"]
    assert not list((vault / rel).parent.glob("*"))


# Shared bytes


def test_shared_bytes_stay_while_another_document_uses_them(vault, monkeypatch) -> None:
    first, first_page = _filing(vault, "one.bin")
    second, _second_page = _filing(vault, "two.bin")
    shared = _pool(vault, monkeypatch, first)
    (vault / second).unlink()
    assert media_bindings.rebuild(vault)

    progress = Progress()
    for _run in range(2):
        held = clean(vault, [first], marked=[first], progress=progress)[-1]
        assert held.state == "stays" and "1 other saved documents hold the same bytes" in held.need
        assert shared.exists() and not (vault / first_page).exists()

    assert is_done(clean(vault, [first, second], marked=[first, second], progress=progress))
    assert not shared.exists()


def test_a_stop_before_the_shared_bytes_go_is_continued(vault, monkeypatch) -> None:
    binary, companion = _filing(vault, "one.bin")
    shared = _pool(vault, monkeypatch, binary)
    assert media_bindings.rebuild(vault)
    progress = Progress()

    def stop(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(deletion, "shared_bytes", stop)
        clean(vault, [binary], marked=[binary], progress=progress)
    assert shared.exists() and not (vault / companion).exists()

    assert is_done(clean(vault, [binary], marked=[binary], progress=progress))
    assert not shared.exists()


# An export, and an original that feeds a derived collection


def export(vault: Path, name: str, members: dict[str, str]) -> str:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        for path, text in members.items():
            zipped.writestr(path, text)
    receipt, _ = archive_members.preserve_members(
        vault, guard=contextlib.nullcontext, scope="device", category="export", filename=name,
        stream=io.BytesIO(data.getvalue()), max_bytes=len(data.getvalue()), verified="upload")
    return receipt["path"]


def test_a_removed_export_goes_with_its_members_except_those_another_export_lists(vault) -> None:
    first = export(vault, "one.zip", {"a.txt": SENTENCE, "b.txt": "shared lines"})
    second = export(vault, "two.zip", {"b.txt": "shared lines"})
    pool = (vault / first).parent / archive_members.POOL_DIRNAME
    kept = archive_members.member_blob(hashlib.sha256(b"shared lines").hexdigest())

    assert is_done(clean(vault, [first], marked=[first]))

    assert [path.relative_to(pool.parent).as_posix() for path in pool.rglob("*.gz")] == [kept]
    assert not (vault / first).exists() and archive_members.read_manifest(vault, second) is not None


def test_an_original_that_feeds_a_derived_collection_stays_with_its_rows_and_both_are_named(derived) -> None:
    writer, job = derived("history")
    assert finish(writer, job)["state"] == "complete"
    store = state_paths.vault_state_dir(writer.root)
    store.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(writer.root.parent / "collections.sqlite")) as source, closing(
            sqlite3.connect(cleaner.connection.store_path(writer.root))) as target:
        source.backup(target)
    [manifest] = [path.relative_to(writer.root).as_posix() for path in writer.root.rglob("*.export.json")]
    member = next((writer.root / manifest).parent.glob(f"{archive_members.POOL_DIRNAME}/*/*.gz")).relative_to(writer.root)

    for original in (manifest, member.as_posix()):
        outcomes = clean(writer.root, [original], marked=[original])

        assert {outcome.place for outcome in outcomes} == {f"original {original}", f"collection {DERIVED}"}
        assert all(outcome.state == "stays" for outcome in outcomes)
        assert (writer.root / manifest).is_file() and (writer.root / member).is_file()


def test_a_member_of_an_export_is_removed_only_with_the_export(vault) -> None:
    manifest = export(vault, "one.zip", {"a.txt": SENTENCE})
    member = next((vault / manifest).parent.glob(f"{archive_members.POOL_DIRNAME}/*/*.gz")).relative_to(vault).as_posix()

    [outcome] = clean(vault, [member], marked=[member])

    assert outcome.state == "open" and (vault / member).exists()


def test_a_source_under_capture_custody_is_left_to_its_own_command(vault, monkeypatch) -> None:
    before = recording(vault)
    monkeypatch.setattr(source_custody, "erase_refusal_at",
                        lambda _root, _path: (source_custody.ERASE_REQUIRED, "remove it with sources.erase"))

    [outcome] = clean(vault, [CLIP], marked=[CLIP])

    assert outcome.state == "stays" and "sources.erase" in outcome.need and tree(vault) == before


def test_a_memory_without_media_work_removes_a_document_and_gets_no_media_store(vault) -> None:
    kept = preserve.preserve_stream(vault, scope="Test", category="exports", filename="days.json",
                                    stream=io.BytesIO(json.dumps({"who": "Mira swims"}).encode()))
    media_jobs.job_store_path(vault).unlink(missing_ok=True)

    assert is_done(clean(vault, [kept.path], marked=[kept.path]))

    assert not (vault / kept.path).exists() and not (vault / kept.sidecar_path).exists()
    assert not media_jobs.job_store_path(vault).exists()
