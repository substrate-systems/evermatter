"""The bin, unapplied media text, corrected texts, uploads and links (OpenSpec forget-a-statement-everywhere, 3.7, 3.9)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from statement_scan import is_done, places
from test_upload_sessions import _open, _verified

from evermatter import (
    add,
    delete_file,
    extraction_parts,
    held_uploads,
    link_acquisition,
    list_trash,
    media_jobs,
    onnx_asr_runtime,
    private_state,
    source_corrections,
    state_paths,
    upload_handoff,
    upload_sessions,
    upload_stage,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.governance import lifecycle
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import (
    bin_entries,
    corrected_texts,
    deletion,
    media_text,
    report,
    unfinished,
    waiting,
)
from evermatter.statement_removal.marks import RemovalRefused
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import REMOVED, Wordings

WORDS = Wordings(["Mira swims"])
NEEDLES = ["mira swims", "mira-swims"]
SENTENCE = "Mira swims every Monday before work."
KB = "Knowledge Base"


@contextmanager
def boundary(vault: Path):
    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        yield


def run(vault: Path, part, **more) -> list[report.Outcome]:
    with boundary(vault):
        return part(vault, WORDS, **more)


def where(outcomes: list[report.Outcome]) -> dict[str, str]:
    return {outcome.place: outcome.state for outcome in outcomes}


def in_bin(vault: Path, name: str, text: str) -> str:
    page = vault / KB / "Notes/Insights" / f"{name}.md"
    page.write_text(f"---\ntype: insight\ntitle: {name}\nstatus: active\n---\n# {name}\n\n{text}\n", "utf-8")
    delete_file.delete_file(vault, path=page.relative_to(vault).as_posix(), confirm=True)
    return next(entry.trash_path for entry in list_trash.list_trash(vault).entries if name in entry.trash_path)


# The bin


def test_a_bin_entry_is_shown_and_then_deleted_with_its_side_file_and_parts(vault) -> None:
    path = in_bin(vault, "pool-days", SENTENCE)
    other = in_bin(vault, "lake-days", "John Smithson likes the lake.")
    part = vault / extraction_parts.part_path(Path(path), 2)
    part.parent.mkdir()
    part.write_text(SENTENCE, "utf-8")

    [shown] = run(vault, bin_entries.clean, progress=Progress())
    assert shown.state == "stays" and SENTENCE in shown.shown[path]
    assert (vault / path).is_file(), "looking deletes nothing"

    assert where(run(vault, bin_entries.clean, marked=[shown.place], progress=Progress())) == {"bin": "done"}
    assert not (vault / path).exists() and not part.parent.exists()
    assert not (vault / f"{path}.meta.json").exists()
    assert (vault / other).is_file()
    assert run(vault, bin_entries.clean, marked=[shown.place], progress=Progress()) == [report.Outcome("bin", "done")]


def test_a_bin_entry_whose_name_holds_the_words_is_named_by_hash(vault) -> None:
    in_bin(vault, "mira-swims", "A page about a lake.")

    [shown] = run(vault, bin_entries.clean, progress=Progress())

    assert not WORDS.holds(repr(shown))
    assert is_done(run(vault, bin_entries.clean, marked=[shown.place], progress=Progress()))
    assert not [place for place in places([vault / KB / "_trash"], NEEDLES)]


def test_a_bin_entry_waits_for_the_deletion_that_made_it(vault, monkeypatch) -> None:
    path = in_bin(vault, "pool-days", SENTENCE)
    marker = {"operation": "deletion", "state": "pending", "manifest": [{"trash_path": path}]}
    monkeypatch.setattr(lifecycle, "_iter_tombstones", lambda root: [(root, marker)])
    monkeypatch.setattr(lifecycle, "reconcile", lambda root: None)
    name = bin_entries.entry_id(path, WORDS)

    assert where(run(vault, bin_entries.clean, marked=[name], progress=Progress())) == {name: "open"}
    assert (vault / path).is_file()

    monkeypatch.setattr(lifecycle, "reconcile", lambda root: marker.update(state="complete"))
    assert is_done(run(vault, bin_entries.clean, marked=[name], progress=Progress()))
    assert not (vault / path).exists()


def test_a_deletion_cut_off_between_two_files_of_an_entry_ends_the_same(vault, monkeypatch) -> None:
    path = in_bin(vault, "pool-days", SENTENCE)
    name = bin_entries.entry_id(path, WORDS)
    unlink, calls = deletion._unlink, []

    def stop_after_one(root, rel):
        if calls:
            raise KeyboardInterrupt
        calls.append(rel)
        unlink(root, rel)

    monkeypatch.setattr(deletion, "_unlink", stop_after_one)
    with pytest.raises(KeyboardInterrupt):
        run(vault, bin_entries.clean, marked=[name], progress=Progress())
    monkeypatch.setattr(deletion, "_unlink", unlink)
    assert (vault / f"{path}.meta.json").is_file(), "the side file goes last, so the entry is still found"

    assert is_done(run(vault, bin_entries.clean, marked=[name], progress=Progress()))
    assert places([vault / KB / "_trash"], ["pool-days"]) == []


def test_nothing_goes_whole_that_was_shown_by_a_passage_only(vault, source_schema) -> None:
    fill(vault, source_schema)
    marked = {outcome.place: True for outcome in everything(vault)}
    shown_by_passage = next(name for name in marked if name.startswith("bin:"))
    before = held_places(vault)

    with pytest.raises(RemovalRefused) as refused:
        everything(vault, {**marked, shown_by_passage: False})

    assert refused.value.code == "REMOVAL_NOT_SHOWN" and "Fetch the whole text first" in refused.value.remediation
    assert held_places(vault) == before, "one such mark stops the whole call before it changes anything"
    corrected = next(name for name in marked if name.startswith(corrected_texts.PREFIX))
    assert is_done(everything(vault, {**marked, corrected: False})), "its words are cut and the page stays"


# Text read out of media


def recording(vault: Path, name: str, text: str | None = None) -> media_jobs.MediaJobStore:
    binary = vault / KB / "Evidence/Audio" / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"sound")
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(binary, binary.with_name(f"{name}.md"), "audio", do_ocr=True, do_clip=False))
    if text is not None:
        assert store.record_result(
            store.claim_next(), kind="extraction", sidecar_before_hash="a" * 64,
            binary_identity={"stat": [1, 2, 3, 4, 5], "sha256": "b" * 64}, payload={"text": text, "engine": "test"})
    return store


def test_text_read_out_but_never_applied_is_shown_then_deleted_and_not_made_again(vault) -> None:
    store = recording(vault, "walk.m4a", SENTENCE)
    [shown] = run(vault, media_text.clean, progress=Progress())
    assert shown.state == "stays" and shown.shown["text"] == SENTENCE

    outcomes = run(vault, media_text.clean, marked=[shown.place], progress=Progress())

    assert where(outcomes) == {media_text.PLACE: "done"}
    assert places([state_paths.vault_state_dir(vault)], NEEDLES) == []
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT state, last_error FROM jobs").fetchall() == [("failed", REMOVED)]
    media_jobs.MediaJobStore(vault).recover_transient_failures()
    assert store.claim_next() is None and not store.pending_results()


def test_a_half_read_recording_loses_its_text_once_no_worker_reads_it(vault) -> None:
    store = recording(vault, "walk.m4a")
    relative = f"{KB}/Evidence/Audio/walk.m4a"
    record = onnx_asr_runtime._progress_path(vault, relative)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"segments": [{"text": SENTENCE}]}), "utf-8")
    job = store.claim_next()
    [shown] = run(vault, media_text.clean, progress=Progress())
    assert shown.shown == [{"segments": [{"text": SENTENCE}]}]

    assert run(vault, media_text.clean, marked=[shown.place], progress=Progress())[0].state == "open"
    assert record.exists(), "a worker still reads this recording"

    store.return_for_retry(job, "stopped")
    assert is_done(run(vault, media_text.clean, marked=[shown.place], progress=Progress()))
    assert not record.exists() and store.claim_next() is None


def test_a_memory_without_media_work_has_no_text_to_clean_and_gets_no_store(vault) -> None:
    assert run(vault, media_text.clean, progress=Progress()) == [report.Outcome(media_text.PLACE, "done")]
    assert not media_jobs.job_store_path(vault).exists()


# Corrected texts


def corrected(vault: Path, source_schema) -> tuple[Path, Path]:
    old = add.add(vault, source_schema, source_type="session", title="Pool notes", content=f"{SENTENCE} Ada walks.")
    text = (vault / old.path).read_text("utf-8")
    new = add.add(vault, source_schema, source_type="session", title="Pool notes again", content="Ada walks.", correction={
        "supersedes": old.path, "expected_hash": vault_module.content_hash(text), "reason": "It was wrong."})
    return vault / old.path, vault / new.path


def test_the_old_text_of_a_correction_loses_the_words_and_keeps_its_link(vault, source_schema) -> None:
    old, new = corrected(vault, source_schema)
    receipts = {path: path.read_bytes() for path in source_corrections.receipt_root(vault).iterdir()}
    before = old.read_text("utf-8")

    def write(path: str, text: str) -> None:
        (vault / path).write_text(text, "utf-8")

    [shown] = run(vault, corrected_texts.clean, write=write)
    assert shown.state == "stays" and shown.shown == before and old.read_text("utf-8") == before

    assert is_done(run(vault, corrected_texts.clean, marked=[shown.place], write=write))

    assert old.read_text("utf-8") == before.replace("Mira swims", REMOVED)
    assert {path: path.read_bytes() for path in source_corrections.receipt_root(vault).iterdir()} == receipts
    assert source_corrections.resolve_current(vault, old.relative_to(vault).as_posix()).selected_path == (
        new.relative_to(vault).as_posix())


# Unfinished uploads and downloaded links


def arriving(vault: Path, data: bytes) -> upload_sessions.Session:
    """An upload that has sent all but its last byte."""
    session, _secret = _open(vault, data)
    patch = upload_sessions.Patch(session, 0, len(data) - 1)
    patch.write(data[:-1])
    patch.close()
    return session


def record(vault: Path, store: str, name: str, value: dict) -> Path:
    folder = private_state.store(vault, store)
    private_state.write_record(folder, name, value, temp_suffix=".part")
    return folder / f"{name}.json"


def test_an_unfinished_upload_is_shown_and_deleted_and_one_without_the_words_is_left(vault) -> None:
    held = arriving(vault, json.dumps({"note": SENTENCE}).encode())
    other = arriving(vault, b"John Smithson likes the lake.")

    [shown] = run(vault, unfinished.clean)
    assert shown.place == f"upload:{held.record['id']}" and SENTENCE in shown.shown["text"][".part"]
    assert held.part.exists()

    assert where(run(vault, unfinished.clean, marked=[shown.place])) == {unfinished.PLACE: "done"}
    assert not held.part.exists() and other.part.exists()


def test_an_upload_that_is_being_stored_keeps_the_removal_open(vault) -> None:
    session, _secret = _verified(vault, SENTENCE.encode())

    [outcome] = run(vault, unfinished.clean, marked=[f"upload:{session.record['id']}"])

    assert outcome.state == "open" and session.part.exists()


def test_an_ended_upload_keeps_its_record_without_the_text(vault) -> None:
    session, _secret = _open(vault, b"data")
    upload_sessions._write_record(session.store, {
        **session.record, "state": "failed", "target": {**session.record["target"], "description": SENTENCE}})

    assert is_done(run(vault, unfinished.clean))

    kept = upload_sessions._read_record(session.store, session.record["id"])
    assert kept["state"] == "failed" and kept["target"]["description"] == REMOVED
    assert kept["target"]["filename"] == "samples.json"


@pytest.mark.parametrize(("store", "kind", "value"), [
    (upload_handoff.STORE_DIRNAME, "upload-ticket", {"filename": "mira-swims.txt", "expires_at": 9e12}),
    (upload_handoff._SOURCE_TICKET_STORE, "upload-ticket", {"save": {"content": SENTENCE}, "expires_at": 9e12}),
    (link_acquisition.RECORDS, "link", {"request": {"title": SENTENCE}, "state": "done", "scopes": []}),
])
def test_an_announced_upload_or_a_link_is_shown_and_deleted(vault, store, kind, value) -> None:
    path = record(vault, store, "a" * 32, value)
    other = record(vault, store, "b" * 32, {**value, "filename": "lake.txt", "save": {}, "request": {}})

    [shown] = run(vault, unfinished.clean)
    assert shown.place == f"{kind}:{path.stem}" and WORDS.holds(shown.shown)
    assert path.exists()

    assert is_done(run(vault, unfinished.clean, marked=[shown.place]))
    assert not path.exists() and other.exists()


def test_an_upload_status_keeps_its_record_without_the_text(vault) -> None:
    path = record(vault, upload_handoff.STATUS_STORE_DIRNAME, "a" * 32, {"state": "stored", "title": SENTENCE})

    assert is_done(run(vault, unfinished.clean))

    assert json.loads(path.read_text("utf-8")) == {"state": "stored", "title": REMOVED}


def test_a_held_upload_is_deleted_with_its_bytes_unless_a_save_has_claimed_it(vault) -> None:
    path = record(vault, held_uploads.STORE_DIRNAME, "c" * 32, {"filename": "walk.txt", "size": 9, "lane": "source"})
    payload = path.with_suffix(".bin")
    payload.write_bytes(SENTENCE.encode())
    [shown] = run(vault, unfinished.clean)
    assert SENTENCE in shown.shown["text"][".bin"]
    claim = path.with_name(f"{path.stem}.claimed-1")
    payload.rename(claim)

    assert run(vault, unfinished.clean, marked=[shown.place])[0].state == "open"
    assert path.exists() and claim.exists()

    claim.rename(payload)
    assert is_done(run(vault, unfinished.clean, marked=[shown.place]))
    assert not path.exists() and not payload.exists()


def test_a_downloaded_link_is_shown_and_deleted(vault) -> None:
    folder = private_state.store(vault, link_acquisition.STAGING) / "one"
    folder.mkdir()
    (folder / "page.html").write_text(f"<p>{SENTENCE}</p>", "utf-8")
    copy = state_paths.state_store_root() / "link-save" / "two"
    copy.mkdir(parents=True)
    (copy / "page.html").write_text(f"<p>{SENTENCE}</p>", "utf-8")

    shown = run(vault, unfinished.clean)
    assert {outcome.place for outcome in shown} == {"link-download:one", "link-copy:two"}
    assert all(WORDS.holds(outcome.shown) for outcome in shown)

    assert is_done(run(vault, unfinished.clean, marked=[outcome.place for outcome in shown]))
    assert not folder.exists() and not copy.exists()


def test_a_file_that_is_still_arriving_keeps_the_removal_open(vault, monkeypatch) -> None:
    monkeypatch.setattr(upload_stage, "sweep", lambda root: None)
    folder = upload_stage.stage_root(vault)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "arriving.part").write_text(SENTENCE, "utf-8")

    [outcome] = run(vault, unfinished.clean, marked=["upload-on-its-way:arriving"])

    assert outcome.state == "open" and (folder / "arriving.part").exists()


# All of them together


def fill(vault: Path, source_schema) -> None:
    in_bin(vault, "pool-days", SENTENCE)
    corrected(vault, source_schema)
    recording(vault, "walk.m4a", SENTENCE)
    arriving(vault, json.dumps({"note": SENTENCE}).encode())
    record(vault, link_acquisition.RECORDS, "a" * 32, {"request": {"title": SENTENCE}, "state": "done", "scopes": []})


def held_places(vault: Path) -> list[str]:
    """What these cleaners answer for: the bin, the texts of corrections and the waiting state."""
    owned = [vault / KB / "_trash", vault / KB / "Sources/Sessions", state_paths.vault_state_dir(vault) / "upload-sessions",
             media_jobs.job_store_path(vault).parent / "media-progress", private_state.store(vault, link_acquisition.RECORDS)]
    found = places([path for path in owned if path.exists()], NEEDLES)
    with sqlite3.connect(media_jobs.job_store_path(vault)) as conn:
        found += [str(row) for row in conn.execute("SELECT payload_json FROM media_job_results") if WORDS.holds(row)]
    return found


def everything(vault: Path, marked=None, progress: Progress | None = None) -> list[report.Outcome]:
    def write(path: str, text: str) -> None:
        (vault / path).write_text(text, "utf-8")

    return run(vault, waiting.clean, marked=marked, progress=progress or Progress(), write=write)


STEPS = [
    (bin_entries, "clean"), (corrected_texts, "clean"), (media_text, "clean"), (unfinished, "clean"),
    (deletion, "delete"), (deletion, "remove_empty_folders"), (deletion, "recorded_copies"),
    (media_jobs.MediaJobStore, "terminalize_result"), (upload_sessions, "delete"), (link_acquisition, "discard"),
]


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize(("owner", "name"), STEPS, ids=[name + str(number) for number, (_o, name) in enumerate(STEPS)])
def test_a_stop_at_any_step_ends_as_an_unbroken_run(vault, source_schema, monkeypatch, owner, name, after) -> None:
    fill(vault, source_schema)
    assert held_places(vault), "the scanner finds the words before the removal"
    marked = {outcome.place: True for outcome in everything(vault) if outcome.state == "stays"}
    assert len(marked) == 5
    real = getattr(owner, name)

    def stop(*args, **more):
        if after:
            real(*args, **more)
        raise KeyboardInterrupt

    progress = Progress()
    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(owner, name, stop)
        everything(vault, marked, progress)

    assert is_done(everything(vault, marked, progress))
    assert held_places(vault) == []
    assert not WORDS.holds(progress.state)
    assert is_done(everything(vault, marked, progress)), "a further run finds nothing to do"


def test_no_log_line_and_no_outcome_text_repeats_the_words(vault, source_schema, caplog) -> None:
    fill(vault, source_schema)
    caplog.clear()
    shown = everything(vault)
    done = everything(vault, {outcome.place: True for outcome in shown})

    assert not WORDS.holds([repr(outcome) for outcome in (*shown, *done)])
    assert not WORDS.holds(caplog.text)
