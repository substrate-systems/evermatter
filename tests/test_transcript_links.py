"""A recording and the transcript that arrived as its own file, linked by their wording (OpenSpec
match-standalone-transcripts).

The vault, the media worker, its ledger and the full-text index are real. The speech engine is
scripted: it hears, in each window it is given, the words that the scripted talk holds there, with
their times, so a recording's samples are what an engine would return. Every talk is invented.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import random
import sqlite3
import struct
from pathlib import Path

import pytest
import yaml

from evermatter import (
    extract,
    media_jobs,
    media_processing,
    media_worker,
    preserve,
    semantic_segments,
    transcript_links,
    transcript_match,
)
from evermatter import vault as vault_module

SECONDS = 300.0
CUE_SECONDS = 5.0


def invented_talk(seed: int, cues: int = int(SECONDS / CUE_SECONDS)) -> list[str]:
    """Lines of an invented talk: random words of an invented vocabulary, so every triple is rare."""
    rng = random.Random(seed)
    words = ["".join(rng.choice("bdfgklmnprstvz") + rng.choice("aeiou") for _ in range(3)) for _ in range(400)]
    return [" ".join(rng.choice(words) for _ in range(12)) for _ in range(cues)]


def srt(lines: list[str], *, shift: float = 0.0) -> str:
    def stamp(seconds: float) -> str:
        whole = int(seconds)
        return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d},{int(round((seconds - whole) * 1000)):03d}"

    return "\n".join(
        f"{at + 1}\n{stamp(at * CUE_SECONDS + shift)} --> {stamp(at * CUE_SECONDS + shift + CUE_SECONDS - 0.5)}\n{line}\n"
        for at, line in enumerate(lines)
    )


def wav(seconds: float = SECONDS, rate: int = 8000) -> bytes:
    """Silence of the recording's length: the scripted engine decides what is heard, PyAV what is decoded."""
    data = b"\0\0" * int(seconds * rate)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", len(data)
    )
    return header + data


def needs_decoder(test):
    """For a test that samples a recording: PyAV decodes the windows, and every speech extra brings it.

    CI runs these tests in its frame-codec job (`-m frame_codecs`). Without PyAV they skip, because the comparison
    that they prove cannot run there, so they would fail, or pass without proving anything.
    """
    missing = importlib.util.find_spec("av") is None
    return pytest.mark.frame_codecs(pytest.mark.skipif(missing, reason="PyAV is not installed")(test))


class ScriptedEngine:
    """Hears `talk` in each sample window: the window's index in its file name says where it starts."""

    def __init__(self, talk: list[str], heard: list[str], duration: float = SECONDS) -> None:
        self.talk = talk
        self.duration = duration
        self.heard = heard

    def transcribe(self, path: Path):
        self.heard.append(Path(path).name)
        index = int(Path(path).stem.rsplit("-", 1)[1])
        start = self.duration * transcript_match.SAMPLE_POSITIONS[index]
        heard = []
        for at, line in enumerate(self.talk):
            begins = at * CUE_SECONDS
            if start <= begins < start + transcript_match.SAMPLE_SECONDS:
                heard.append(Segment(begins - start, begins - start + CUE_SECONDS, line))
        return heard, "scripted"


class Segment:
    def __init__(self, start: float, end: float, text: str) -> None:
        self.start, self.end, self.text = start, end, text


@pytest.fixture
def speech(monkeypatch: pytest.MonkeyPatch):
    """The scripted engine for samples and for whole transcriptions, and the whole transcriptions it made."""
    state = {"talk": invented_talk(1), "transcribed": [], "sampled": [], "fails": False}

    def transcribe_whole(path, **kwargs):
        media_type = kwargs.get("media_type")
        if media_type not in {"audio", "video"}:
            return real_extract(path, **kwargs)
        state["transcribed"].append(Path(path).name)
        if state["fails"]:
            raise RuntimeError("the engine cannot read this recording")
        text = semantic_segments.render_timed_lines(
            [(at * CUE_SECONDS, at * CUE_SECONDS + CUE_SECONDS, line, None) for at, line in enumerate(state["talk"])]
        )
        return extract.ExtractResult(text=text, media_type=media_type, engine="scripted-engine")

    real_extract = extract.extract_text
    monkeypatch.setattr(extract, "extract_text", transcribe_whole)
    monkeypatch.setattr(extract, "get_transcriber", lambda: ScriptedEngine(state["talk"], state["sampled"]))
    return state


@pytest.fixture
def vault(duplicate_index: Path) -> Path:
    """The fixture vault with its full-text index and graph built, as a running service keeps them."""
    from evermatter import epistemic_graph

    epistemic_graph.EpistemicGraphIndex(duplicate_index).rebuild_all()
    return duplicate_index


def file(vault: Path, name: str, data: bytes):
    stored = preserve.preserve_bytes(vault, scope="Talks", category="audio", filename=name, data=data)
    media_processing.reconcile_media(vault, vault / stored.path, explicit=False)
    return stored


def run_worker(vault: Path, *, rounds: int = 6) -> None:
    """The media child works the ledger until it is idle and the serving process publishes what it left, until
    no stage is left: a published text queues its comparison, which the next child runs."""
    ledger = media_jobs.MediaJobStore(vault)
    for _ in range(rounds):
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
        worker = media_worker.MediaWorker(vault, execution_mode="process")
        worker._drain_parent_results()
        worker._start_handoff()
        if worker._handoff_thread is not None:
            worker._handoff_thread.join(60)
        if not ledger.pending_result_count() and not [job for job in ledger.pending_jobs() if job.state == "pending"]:
            return


def page(vault: Path, stored) -> tuple[dict, str]:
    content = (vault / stored.sidecar_path).read_text(encoding="utf-8")
    raw, body = content.removeprefix("---\n").split("\n---\n", 1)
    return yaml.safe_load(raw), body


def link(stored) -> str:
    return transcript_links.link_to(Path(stored.sidecar_path).as_posix())


@needs_decoder
def test_subtitles_filed_before_their_recording_give_it_their_text_and_a_visible_link(vault, speech):
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, body = page(vault, recording)
    assert speech["transcribed"] == []
    assert fields["transcripts"] == [link(subtitles)]
    assert fields["transcripts_matched"] == [link(subtitles)]
    assert fields["text_from"] == link(subtitles)
    assert fields["transcripts_matched_at"]
    assert fields["extracted_by"] == "subtitles"
    assert speech["talk"][30] in body
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None


def test_a_transcript_filed_after_its_recording_was_transcribed_is_linked_and_the_recording_keeps_its_text(vault, speech):
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    assert speech["transcribed"] == ["talk.wav"]
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(subtitles)]
    assert fields["transcripts_matched"] == [link(subtitles)]
    assert "text_from" not in fields
    assert fields["extracted_by"] == "scripted-engine"
    assert speech["transcribed"] == ["talk.wav"]
    assert media_jobs.MediaJobStore(vault).pending_jobs() == []


def supplied_recording(vault: Path, speech, *, second_version: bool = False):
    """A recording whose text its subtitles supplied, the subtitles that supplied it and, when asked, a shorter
    version of the same subtitles that matched too."""
    second = file(vault, "talk.en.srt", srt(speech["talk"]).encode()) if second_version else None
    subtitles = file(vault, "talk.srt", srt(speech["talk"] + ["thank you all for listening tonight"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    assert page(vault, recording)[0]["text_from"] == link(subtitles)
    return recording, subtitles, second


def unlink(vault: Path, recording, kept: list[str]) -> None:
    """A person's agent removes links from the recording's page by a curation edit, the route that an append-only
    Evidence page offers: it proposes the edit, the person confirms it, and it applies the sealed bytes."""
    from evermatter import curation

    rel = Path(recording.sidecar_path).as_posix()
    step = {
        "step_id": "unlink-transcript",
        "kind": "edit",
        "args": {
            "path": rel,
            "why": "these subtitles belong to another recording",
            "operation": {
                "kind": "patch_frontmatter", "field": "transcripts", "value": kept,
                "expected_hash": vault_module.content_hash((vault / rel).read_text(encoding="utf-8")),
            },
        },
    }
    proposed = curation.propose(vault, {"version": 1, "title": "Unlink a transcript", "steps": [step]})
    result = curation.apply(
        vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"], why="The person confirmed it.",
    )
    while result["phase"] == "executing":
        result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert result["phase"] == "completed", result


@needs_decoder
def test_removing_the_link_that_supplied_the_text_transcribes_the_recording_once(vault, speech):
    recording, subtitles, _copy = supplied_recording(vault, speech)
    unlink(vault, recording, [])

    fields, body = page(vault, recording)
    assert fields["transcripts"] == [] and fields["transcripts_matched"] == []
    assert speech["talk"][30] in body  # the supplied text stays readable until the new text is published
    queued = media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path)
    assert queued is not None and queued.do_ocr and queued.reprocess

    run_worker(vault)
    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert fields["extracted_by"] == "scripted-engine"
    assert "text_from" not in fields
    assert fields["transcripts"] == []  # the link a person removed does not return

    media_processing.reconcile_media(vault, vault / recording.path, explicit=False)
    run_worker(vault)
    assert speech["transcribed"] == ["talk.wav"]
    # Nothing on the recording's page names the subtitles now, so a delete of them meets no inbound link.
    linking = vault_module.find_inbound_wikilinks(vault, Path(subtitles.sidecar_path).as_posix())
    assert Path(recording.sidecar_path).as_posix() not in {inbound.path for inbound in linking}


@needs_decoder
def test_a_recording_that_fails_after_the_undo_is_not_queued_again(vault, speech):
    recording, _subtitles, _copy = supplied_recording(vault, speech)
    speech["fails"] = True
    unlink(vault, recording, [])
    run_worker(vault)
    ledger = media_jobs.MediaJobStore(vault)
    failed = ledger.get_by_binary(vault / recording.path)
    assert failed is not None and speech["transcribed"] == ["talk.wav"]

    for _ in range(2):
        media_processing.reconcile_media(vault, vault / recording.path, explicit=False)
    after = ledger.get_by_binary(vault / recording.path)
    assert after is not None and (after.id, after.state, after.attempts) == (failed.id, failed.state, failed.attempts)
    assert page(vault, recording)[0]["text_from"]  # the supplied text stays while the recording cannot be transcribed


def test_a_request_to_transcribe_again_queues_no_comparison(vault, speech, monkeypatch):
    compared = []
    real = transcript_links.compare_published
    monkeypatch.setattr(transcript_links, "compare_published", lambda root, rel: compared.append(rel) or real(root, rel))
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    assert compared == [Path(recording.sidecar_path).as_posix()]

    media_processing.reprocess_media(vault, vault / recording.path)
    run_worker(vault)
    assert speech["transcribed"] == ["talk.wav", "talk.wav"]
    assert len(compared) == 1


@needs_decoder
def test_removing_the_link_in_the_file_itself_queues_the_same_transcription(vault, speech):
    recording, subtitles, _copy = supplied_recording(vault, speech)
    sidecar = vault / recording.sidecar_path
    content = sidecar.read_text(encoding="utf-8")
    sidecar.write_text(content.replace(f'transcripts: ["{link(subtitles)}"]', "transcripts: []", 1), encoding="utf-8")
    assert page(vault, recording)[0]["transcripts"] == []

    media_processing.reconcile_all_media(vault)  # the sweep a running service makes, not a call for this file
    queued = media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path)
    assert queued is not None and queued.do_ocr and queued.reprocess


@needs_decoder
def test_a_removed_link_that_cannot_queue_its_transcription_is_not_reconciled_again(vault, speech, monkeypatch):
    """With speech switched off the undo cannot queue. A sweep that kept returning to the page would hash the whole
    recording and take the vault's write lock on every pass, for as long as speech stays off."""
    recording, subtitles, _copy = supplied_recording(vault, speech)
    sidecar = vault / recording.sidecar_path
    content = sidecar.read_text(encoding="utf-8")
    sidecar.write_text(content.replace(f'transcripts: ["{link(subtitles)}"]', "transcripts: []", 1), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "documents,ocr,frames")

    assert [media_processing.reconcile_all_media(vault) for _ in range(2)] == [0, 0]
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None
    assert page(vault, recording)[0]["text_from"] == link(subtitles)  # the supplied text stays until speech is on


@needs_decoder
def test_a_transcript_read_again_after_a_person_removed_its_link_does_not_link_again(vault, speech):
    recording, subtitles, second = supplied_recording(vault, speech, second_version=True)
    unlink(vault, recording, [link(subtitles)])

    # The second version's file changes, so its text is published again and compared again.
    (vault / second.path).write_bytes(srt(speech["talk"] + ["a line the new version adds"]).encode())
    media_processing.reconcile_media(vault, vault / second.path, explicit=False)
    run_worker(vault)

    assert "a line the new version adds" in page(vault, second)[1]
    assert page(vault, recording)[0]["transcripts"] == [link(subtitles)]


@needs_decoder
def test_new_bytes_for_a_recording_keep_its_links_and_get_the_speech_engine(vault, speech):
    recording, subtitles, _copy = supplied_recording(vault, speech)
    (vault / recording.path).write_bytes(wav(seconds=290))

    media_processing.reconcile_media(vault, vault / recording.path, explicit=False)
    fields, _body = page(vault, recording)
    assert fields["extracted_by"] == "pending"
    assert fields["transcripts"] == [link(subtitles)] and fields["transcripts_matched"] == [link(subtitles)]
    assert "text_from" not in fields

    run_worker(vault)
    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert fields["transcripts"] == [link(subtitles)]


@needs_decoder
def test_moving_the_transcript_that_supplied_the_text_queues_nothing(vault, speech):
    from evermatter import move_file

    recording, subtitles, _copy = supplied_recording(vault, speech)
    moved = Path(subtitles.path).parent / "Moved" / Path(subtitles.path).name
    ends = {"old_path": Path(subtitles.path).as_posix(), "new_path": moved.as_posix()}
    # The move repoints the recording's append-only page, which a person reviews in a preview first.
    preview = move_file.move_file(vault, **ends, validate_only=True, preview=True)
    move_file.move_file(vault, **ends, preview_digest=preview.preview_digest)

    media_processing.reconcile_media(vault, vault / recording.path, explicit=False)
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None
    fields, _body = page(vault, recording)
    assert [fields["text_from"]] == fields["transcripts"] == fields["transcripts_matched"] == [transcript_links.link_to(f"{moved.as_posix()}.md")]


@needs_decoder
def test_removing_another_link_or_deleting_the_transcript_queues_nothing(vault, speech):
    recording, subtitles, second = supplied_recording(vault, speech, second_version=True)
    assert set(page(vault, recording)[0]["transcripts"]) == {link(subtitles), link(second)}

    unlink(vault, recording, [link(subtitles)])
    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(subtitles)] and fields["transcripts_matched"] == [link(subtitles)]
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None

    # A person deletes the transcript's files: the recording's two fields still agree on the link.
    (vault / subtitles.path).unlink()
    (vault / subtitles.sidecar_path).unlink()
    media_processing.reconcile_media(vault, vault / recording.path, explicit=False)
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None


@pytest.mark.parametrize("recording_first", [True, False], ids=["recording-first", "subtitles-first"])
@needs_decoder
def test_one_filing_call_with_both_files_gives_the_recording_the_subtitles_text(vault, speech, tmp_path, monkeypatch, recording_first):
    import hashlib
    import uuid

    from evermatter import client_artifacts, commands

    payloads = {"talk.wav": wav(), "talk.srt": srt(speech["talk"]).encode()}
    names = ["talk.wav", "talk.srt"] if recording_first else ["talk.srt", "talk.wav"]

    def staged(file, _budget, **_kwargs):
        data = payloads[file["file_id"]]
        path = tmp_path / f"{uuid.uuid4().hex}.bin"
        path.write_bytes(data)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=path, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            content_type="application/octet-stream", filename=file["file_id"],
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", staged)
    result = commands.op_preserve_artifacts(
        vault, scope="Talks", category="audio",
        files=[{"download_url": f"https://files.example/{name}", "file_id": name} for name in names],
    )
    assert [item["file_id"] for item in result["files"]] == names  # the reply keeps the caller's order
    stored = {item["file_id"]: item for item in result["files"]}
    ledger = media_jobs.MediaJobStore(vault)
    jobs = {job.media_type: job.id for job in ledger.pending_jobs()}
    assert jobs["subtitles"] < jobs["audio"]

    run_worker(vault)
    recording = vault / stored["talk.wav"]["path"]
    fields = yaml.safe_load((Path(str(recording) + ".md")).read_text(encoding="utf-8").split("\n---\n", 1)[0].removeprefix("---\n"))
    assert speech["transcribed"] == []
    assert fields["text_from"] == transcript_links.link_to(stored["talk.srt"]["path"] + ".md")


@pytest.mark.parametrize("recording_first", [True, False], ids=["recording-first", "subtitles-first"])
@needs_decoder
def test_one_source_capture_with_both_files_gives_the_recording_the_subtitles_text(vault, speech, tmp_path, monkeypatch, recording_first, source_schema):
    import hashlib
    import uuid

    from evermatter import client_artifacts, commands, writer_lease

    payloads = {"talk.wav": wav(), "talk.srt": srt(speech["talk"]).encode()}
    names = ["talk.wav", "talk.srt"] if recording_first else ["talk.srt", "talk.wav"]

    def staged(file, _budget, **_kwargs):
        data = payloads[file["file_id"]]
        path = tmp_path / f"{uuid.uuid4().hex}.bin"
        path.write_bytes(data)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=path, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            content_type="application/octet-stream", filename=file["file_id"],
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", staged)
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "capture_source")
    result = writer_lease.invoke_command(
        command, vault, source_schema=source_schema, title="A recorded talk", source_kind="session",
        files=[{"download_url": f"https://files.example/{name}", "file_id": name} for name in names],
    )
    assert result["summary"] == {"stored": 2, "failed": 0}
    jobs = {job.media_type: job for job in media_jobs.MediaJobStore(vault).pending_jobs()}
    assert jobs["subtitles"].id < jobs["audio"].id

    run_worker(vault)
    recording = vault / jobs["audio"].sidecar_path
    fields = yaml.safe_load(recording.read_text(encoding="utf-8").split("\n---\n", 1)[0].removeprefix("---\n"))
    assert speech["transcribed"] == []
    assert fields["text_from"] == transcript_links.link_to(Path(jobs["subtitles"].sidecar_path).relative_to(vault).as_posix())


@pytest.mark.parametrize(
    ("subtitles_state", "holds"),
    [
        ("pending", True),
        ("running", True),
        ("fresh result", True),
        ("blocked", False),
        ("failed", False),
        ("result older than the wait", False),
    ],
)
def test_speech_waits_only_for_subtitles_that_can_still_publish(vault, subtitles_state, holds):
    import sqlite3
    import time

    ledger = media_jobs.MediaJobStore(vault)
    subtitles = media_jobs.MediaJob(vault / "talk.srt", vault / "talk.srt.md", "subtitles")
    recording = media_jobs.MediaJob(vault / "talk.wav", vault / "talk.wav.md", "audio")
    ledger.enqueue(subtitles)
    ledger.enqueue(recording)
    if subtitles_state != "pending":
        claimed = ledger.claim_next()
        assert claimed is not None and claimed.media_type == "subtitles"
        if subtitles_state in {"blocked", "failed"}:
            assert ledger.mark(claimed, subtitles_state, "the reader stopped")
        elif subtitles_state != "running":
            assert ledger.record_result(
                claimed, kind="extraction", sidecar_before_hash="0" * 64,
                binary_identity={"stat": [1, 2, 3, 4, 5], "sha256": None}, payload={"text": "[0:00] words", "engine": "subtitles"},
            )
            if subtitles_state == "result older than the wait":
                with sqlite3.connect(media_jobs.job_store_path(vault)) as conn:
                    conn.execute("UPDATE media_job_results SET created_at = ?", (time.time() - media_jobs.SUBTITLES_RESULT_WAIT_SECONDS - 1,))

    assert ledger.speech_waits_for_subtitles() is holds
    # The supervisor starts a child only for work that the child would claim, so a waiting recording alone starts none.
    assert ledger.needs_worker() is (subtitles_state != "fresh result")
    claimed = ledger.claim_next(skip_media_types={"audio", "video"} if ledger.speech_waits_for_subtitles() else ())
    if holds:
        assert claimed is None or claimed.media_type == "subtitles"
    else:
        assert claimed is not None and claimed.media_type == "audio"


# --- Disclosure (D6) ------------------------------------------------------------------

SCOPE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
RULE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FB0"


def restrict(vault: Path, glob: str, *, ceiling: int | None = None) -> None:
    """A governance scope over `glob` and, with `ceiling`, a rule that caps what an external reader sees of it."""
    from evermatter.governance import egress, membership, policy

    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "scopes" / "talks.yaml").write_text(
        f'governance_version: 1\nid: {SCOPE_ID}\nname: Private talks\npaths: ["{glob}"]\n', encoding="utf-8"
    )
    if ceiling is not None:
        (governance / "rules").mkdir(parents=True, exist_ok=True)
        (governance / "rules" / "talks-external.yaml").write_text(
            f'governance_version: 1\nid: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: external\nceiling: {ceiling}\n',
            encoding="utf-8",
        )
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()


@pytest.fixture(autouse=True)
def _fresh_governance():
    from evermatter.governance import egress, membership, policy

    yield
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()


@needs_decoder
def test_a_transcript_under_another_policy_is_neither_used_nor_named(vault, speech):
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    restrict(vault, "**/talk.srt*")
    run_worker(vault)

    fields, body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert "transcripts" not in fields and "text_from" not in fields
    assert link(subtitles) not in body


@needs_decoder
def test_a_raw_protected_transcript_is_neither_used_nor_named(vault, speech):
    stored = preserve.preserve_bytes(
        vault, scope="Talks", category="audio", filename="talk.srt", data=srt(speech["talk"]).encode(), raw_protection=True
    )
    media_processing.reconcile_media(vault, vault / stored.path, explicit=False)
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert "transcripts" not in fields


@needs_decoder
def test_a_scope_added_between_the_comparison_and_the_commit_transcribes_the_recording(vault, speech, monkeypatch):
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
    assert media_jobs.MediaJobStore(vault).pending_result_count() == 1  # the comparison chose the subtitles

    restrict(vault, "**/talk.srt*")
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._drain_parent_results()

    ledger = media_jobs.MediaJobStore(vault)
    returned = ledger.get_by_binary(vault / recording.path)
    assert ledger.pending_result_count() == 0 and returned is not None and returned.state == "pending"
    assert "transcripts" not in page(vault, recording)[0]  # nothing was published
    with sqlite3.connect(media_jobs.job_store_path(vault)) as conn:
        conn.execute("UPDATE jobs SET retry_at = NULL")  # the returned job's wait is over
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert "transcripts" not in fields and "text_from" not in fields
    assert link(subtitles) not in (vault / recording.sidecar_path).read_text(encoding="utf-8")


@needs_decoder
def test_a_reader_who_may_not_see_a_linked_transcript_sees_the_recording_without_any_link_to_it(vault, speech):
    import json

    from evermatter import commands
    from evermatter.governance import egress
    from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

    recording, subtitles, _second = supplied_recording(vault, speech)
    restrict(vault, "**/talk.srt*", ceiling=egress.LEVEL_NONE)
    rel = Path(recording.sidecar_path).as_posix()

    with request_scope(owner_principal()):
        owner = commands.op_get(vault, path=rel, include_raw=True)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", purpose=None)):
        reader = commands.op_get(vault, path=rel, include_raw=True)

    assert owner["frontmatter"]["text_from"] == link(subtitles)
    assert owner["content"] == (vault / recording.sidecar_path).read_text(encoding="utf-8")
    for name in {"transcripts", "transcripts_matched", "text_from"} & set(reader["frontmatter"]):  # the marker names nothing
        assert reader["frontmatter"][name] in (egress.UNAVAILABLE_REFERENCE, [egress.UNAVAILABLE_REFERENCE])
    assert Path(subtitles.path).as_posix() not in json.dumps(reader, default=str)  # not in the raw text either
    assert speech["talk"][30] in reader["body"]  # text already copied stays, as copied text does


def test_a_document_inside_a_signed_container_is_not_linked_to_a_recording_outside_it(vault, speech):
    """The container's rules also decide who reads a document inside it, and no recording is ever inside one."""
    import io

    from test_document_containers import container_bytes

    stored = preserve.preserve_stream(
        vault, scope="Talks", category="Documents", filename="bundle.asice",
        stream=io.BytesIO(container_bytes([("talk-notes.docx", b"document bytes")])),
    )
    child = stored.document_container["payloads"][0]
    media_processing.reconcile_media(vault, child)
    preserve.update_sidecar_extraction(vault, vault / (child + ".md"), text="\n".join(speech["talk"]), engine="upload")
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    assert speech["transcribed"] == ["talk.wav"]
    assert "transcripts" not in page(vault, recording)[0]


# --- Before transcription (D3 step 1, D5) ---------------------------------------------


@pytest.mark.parametrize(
    "subtitles",
    [
        pytest.param(lambda talk: srt(talk, shift=6.0), id="an-offset"),
        pytest.param(lambda talk: "\n".join(block for block in srt(talk).split("\n\n") if not 31 <= int(block.split("\n", 1)[0] or 0) <= 37), id="a-cue-gap"),
    ],
)
@needs_decoder
def test_subtitles_that_cannot_stand_in_for_the_speech_are_linked_and_the_recording_is_transcribed(vault, speech, subtitles):
    transcript = file(vault, "talk.srt", subtitles(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert fields["transcripts"] == [link(transcript)] and "text_from" not in fields


@pytest.mark.parametrize("asked_by", ["job", "page"])
@needs_decoder
def test_a_request_for_speaker_labels_transcribes_the_recording(vault, speech, asked_by):
    file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    if asked_by == "job":
        media_processing.process_declared_media(vault, vault / recording.path, diarize=True)
    else:
        sidecar = vault / recording.sidecar_path
        sidecar.write_text(sidecar.read_text(encoding="utf-8").replace("---\n", "---\ndiarize_requested: true\n", 1), encoding="utf-8")
    run_worker(vault)

    assert speech["sampled"] == []
    assert speech["transcribed"] == ["talk.wav"]
    assert "text_from" not in page(vault, recording)[0]


@needs_decoder
def test_a_transcript_that_changed_before_the_commit_is_compared_again(vault, speech):
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
    sidecar = vault / subtitles.sidecar_path
    content = sidecar.read_text(encoding="utf-8")
    assert speech["talk"][34] in content
    sidecar.write_text(content.replace(speech["talk"][34], "a person corrected this line"), encoding="utf-8")

    media_worker.MediaWorker(vault, execution_mode="process")._drain_parent_results()
    assert "transcripts" not in page(vault, recording)[0]  # the stale text was not published
    with sqlite3.connect(media_jobs.job_store_path(vault)) as conn:
        conn.execute("UPDATE jobs SET retry_at = NULL")
    run_worker(vault)

    fields, body = page(vault, recording)
    assert len(speech["sampled"]) == 4  # sampled once per comparison
    assert fields["text_from"] == link(subtitles) and "a person corrected this line" in body


@pytest.mark.parametrize("failure", ["engine unavailable", "engine defect", "disclosure defect", "search defect"])
@needs_decoder
def test_a_comparison_that_fails_leaves_the_recording_to_the_speech_engine(vault, speech, monkeypatch, caplog, failure):
    """An engine that cannot run is expected, and the log shows it as a warning. Any other failure is a defect,
    which the log shows as an error with its traceback, wherever in the comparison it happens."""
    from evermatter import document_containers, lexstore

    def raises(error: Exception):
        def fail(*_args, **_kwargs):
            raise error

        return fail

    file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    if failure == "engine unavailable":
        broken = raises(extract.ExtractionUnavailable("no speech engine is installed"))
        monkeypatch.setattr(extract, "get_transcriber", lambda: type("Broken", (), {"transcribe": broken})())
    elif failure == "engine defect":
        broken = raises(TypeError("the engine adapter passed the wrong argument"))
        monkeypatch.setattr(extract, "get_transcriber", lambda: type("Broken", (), {"transcribe": broken})())
    elif failure == "disclosure defect":
        monkeypatch.setattr(document_containers, "parent_for_path", raises(TypeError("the container lookup broke")))
    else:
        monkeypatch.setattr(lexstore, "phrase_candidates", raises(RuntimeError("the search broke")))
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert speech["transcribed"] == ["talk.wav"]
    assert fields["extracted_by"] == "scripted-engine" and "text_from" not in fields
    logged = [record for record in caplog.records if "transcript comparison" in record.getMessage()]
    errors = [record for record in logged if record.levelno >= logging.ERROR and record.exc_info]
    assert bool(errors) is (failure != "engine unavailable"), [record.getMessage() for record in logged]
    if failure == "engine unavailable":
        assert any(record.levelno == logging.WARNING for record in logged)


@needs_decoder
def test_a_vault_without_subtitles_takes_no_sample(vault, speech):
    file(vault, "notes.txt", "\n".join(speech["talk"]).encode())  # a transcript, but one that cannot supply text
    run_worker(vault)
    file(vault, "talk.wav", wav())
    run_worker(vault)
    assert speech["sampled"] == [] and speech["transcribed"] == ["talk.wav"]


def test_a_vault_without_recordings_says_so_from_an_index(vault, monkeypatch):
    """Each published text asks whether the vault holds a recording page. A lookup that walks the page catalogue in
    path order reads every page to answer no, and SQLite counts that as a search, so the plan must name the type."""
    import contextlib

    from evermatter import lexstore, media_types

    store = lexstore.get_store(vault)
    real = store._query_connection
    plans: list[str] = []

    @contextlib.contextmanager
    def traced():
        with real() as conn:
            statements: list[str] = []
            conn.set_trace_callback(statements.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)
                plans.extend(
                    " | ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql))
                    for sql in statements if " FROM pages " in sql
                )

    monkeypatch.setattr(store, "_query_connection", traced)
    talk = "\n".join(invented_talk(1))
    assert transcript_links.worth_comparing(vault, media_types.SUBTITLES, talk) is False  # the vault holds no recording
    assert plans, "the lookup must read the page catalogue"
    assert all("file_type=?" in plan for plan in plans), plans


def test_a_build_without_phrase_search_queues_no_comparison_and_ends_one_already_queued(vault, monkeypatch):
    """A search that is switched off never answers. Queueing a comparison it can never finish, or returning the
    stage for a retry, would retry the stage without end."""
    from evermatter import lexstore, media_types

    monkeypatch.setattr(lexstore, "pages_of_types", lambda *_args, **_kwargs: ["Notes/talk.wav.md"])  # a recording
    talk = "\n".join(invented_talk(1))
    assert transcript_links.worth_comparing(vault, media_types.SUBTITLES, talk) is True
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    assert transcript_links.worth_comparing(vault, media_types.SUBTITLES, talk) is False


@needs_decoder
def test_a_build_without_fts5_samples_no_recording_and_retries_no_stage(vault, speech, monkeypatch):
    """A SQLite build without FTS5 keeps the page catalogue, so step 1 still sees the free subtitles, but neither
    step can find a transcript. Sampling a recording would spend speech recognition on a comparison that cannot
    match, and a stage that asks to be retried would never end."""
    from evermatter import lexstore

    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    monkeypatch.setattr(lexstore, "fts5_available", lambda: False)
    assert transcript_links.free_transcripts(vault)  # the catalogue still answers
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert speech["sampled"] == [] and speech["transcribed"] == ["talk.wav"]
    assert "transcripts" not in fields
    assert transcript_links.compare_published(vault, Path(subtitles.sidecar_path).as_posix()) == []
    assert media_jobs.MediaJobStore(vault).pending_jobs() == []


@needs_decoder
def test_a_vault_whose_subtitles_all_belong_to_recordings_takes_no_sample(vault, speech):
    supplied_recording(vault, speech)
    sampled = list(speech["sampled"])
    file(vault, "other.wav", wav())
    run_worker(vault)
    assert speech["sampled"] == sampled and speech["transcribed"] == ["other.wav"]


@needs_decoder
def test_a_resumed_transcription_is_not_sampled_again(vault, speech):
    import json

    from evermatter import onnx_asr_runtime

    file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    record = onnx_asr_runtime._progress_path(vault, recording.path)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"next_offset": 16000 * 60}), encoding="utf-8")
    assert onnx_asr_runtime.progress_offset(vault, recording.path) > 0
    run_worker(vault)

    assert speech["sampled"] == []
    assert speech["transcribed"] == ["talk.wav"]


# --- After publication (D3 step 2) -----------------------------------------------------


def test_a_document_that_holds_the_talk_is_linked_to_a_recording_transcribed_before_it(vault, speech):
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    notes = file(vault, "talk-notes.txt", "\n".join(speech["talk"]).encode())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(notes)] and "text_from" not in fields
    assert media_jobs.MediaJobStore(vault).pending_jobs() == []  # the link write queued no comparison


@pytest.mark.parametrize("limit", ["time budget", "read cap"])
def test_a_comparison_after_publication_stops_at_its_limits(vault, speech, monkeypatch, limit):
    """Step 2 scores no candidate once its time is spent, and reads no page longer than its cap (D7)."""
    if limit == "time budget":
        monkeypatch.setattr(transcript_links, "COMPARISON_SECONDS", 0.0)
    else:
        monkeypatch.setattr(transcript_links, "READ_CHARACTERS", 1000)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    file(vault, "talk-notes.txt", "\n".join(speech["talk"]).encode())
    run_worker(vault)

    assert "transcripts" not in page(vault, recording)[0]
    assert media_jobs.MediaJobStore(vault).pending_jobs() == []  # a comparison that stopped is not retried


def test_a_talk_whose_every_word_carries_an_accent_is_linked(vault, speech):
    speech["talk"] = [line.translate(str.maketrans("aeiou", "áéíóú")) for line in invented_talk(2)]
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)

    assert page(vault, recording)[0]["transcripts"] == [link(subtitles)]


def test_a_document_in_a_script_without_spaces_is_linked(vault, speech):
    rng = random.Random(3)
    words = ["".join(chr(0x4E00 + rng.randrange(0x5000)) for _ in range(2)) for _ in range(400)]
    speech["talk"] = ["".join(rng.choice(words) for _ in range(6)) for _ in range(int(SECONDS / CUE_SECONDS))]
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    notes = file(vault, "talk-notes.txt", "。".join(speech["talk"]).encode())  # one run of text, with no space in it
    run_worker(vault)

    assert page(vault, recording)[0]["transcripts"] == [link(notes)]


@needs_decoder
def test_attached_speech_is_compared_with_the_transcripts_already_filed(vault, speech):
    import hashlib

    from evermatter import commands

    notes = file(vault, "talk-notes.txt", "\n".join(speech["talk"]).encode())
    run_worker(vault)
    data = wav()
    recording = preserve.preserve_bytes(vault, scope="Talks", category="audio", filename="talk.wav", data=data)
    segments = [
        {"start": at * CUE_SECONDS, "end": at * CUE_SECONDS + CUE_SECONDS - 0.5, "text": line}
        for at, line in enumerate(speech["talk"])
    ]
    reply = commands.op_process_media(
        vault, path=recording.path, operation="attach-speech", binary_sha256=hashlib.sha256(data).hexdigest(),
        binary_size=len(data), segments=segments, engine="a-client-engine",
    )
    assert reply["outcome"] == "attached"
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(notes)] and fields["extracted_by"] == "a-client-engine"
    assert speech["transcribed"] == []


def test_two_recordings_of_one_talk_do_not_become_each_others_transcripts(vault, speech):
    first = file(vault, "talk.wav", wav())
    second = file(vault, "talk-again.wav", wav(rate=11025))
    run_worker(vault)

    assert speech["transcribed"] == ["talk.wav", "talk-again.wav"]
    assert "transcripts" not in page(vault, first)[0] and "transcripts" not in page(vault, second)[0]


def test_a_comparison_whose_worker_stopped_runs_again(vault, speech):
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    notes = file(vault, "talk-notes.txt", "\n".join(speech["talk"]).encode())
    assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
    media_worker.MediaWorker(vault, execution_mode="process")._drain_parent_results()
    ledger = media_jobs.MediaJobStore(vault)
    stage = ledger.claim_next()  # a child claims the comparison and stops before it records anything
    assert stage is not None and stage.do_match and not stage.do_ocr
    assert ledger.recover_interrupted() == 1  # what a new worker does with the claim that it finds running

    run_worker(vault)
    assert page(vault, recording)[0]["transcripts"] == [link(notes)]


# --- The link on the page (D4) ----------------------------------------------------------


@needs_decoder
def test_the_link_reads_as_one_relation_from_both_pages_and_the_page_tells_a_match_from_a_persons_link(vault, speech):
    from evermatter import epistemic_graph, set_frontmatter_field

    recording, subtitles, second = supplied_recording(vault, speech, second_version=True)
    unlink(vault, recording, [link(subtitles)])
    recording_rel, subtitles_rel = Path(recording.sidecar_path).as_posix(), Path(subtitles.sidecar_path).as_posix()
    set_frontmatter_field.set_pointer_field(
        vault, path=recording_rel, field="transcripts", value=[link(subtitles), link(second)],
        why="a person links the other version again", expected_hash=None,
    )
    run_worker(vault)

    graph = epistemic_graph.EpistemicGraphIndex(vault)
    seen_from_transcript = {(n.other_rel, n.relation_type, n.direction) for n in graph.neighbors_for([subtitles_rel])}
    seen_from_recording = {(n.other_rel, n.relation_type, n.direction) for n in graph.neighbors_for([recording_rel])}
    assert (recording_rel, "transcript_of", "outbound") in seen_from_transcript
    assert (subtitles_rel, "transcript_of", "inbound") in seen_from_recording

    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(subtitles), link(second)]
    assert fields["transcripts_matched"] == [link(subtitles)]  # the person's link is in `transcripts` alone
    assert fields["transcripts_matched_at"] and fields["text_from"] == link(subtitles)
    assert (vault / subtitles.sidecar_path).read_text(encoding="utf-8").count("transcripts") == 0  # the transcript's page never changes


# --- The search (D2) --------------------------------------------------------------------


def test_the_search_ranks_the_right_transcript_first_beside_an_excerpt_a_recording_and_unrelated_transcripts(tmp_path):
    """The phrase search returns at most eight pages with the right one first, even beside a short excerpt of the
    same talk, which ranks higher on the one sample it holds, and a recording whose page holds the same words."""
    from evermatter import lexstore
    from evermatter.init import init_vault

    vault = tmp_path / "vault"
    init_vault(vault)
    talk = invented_talk(1)
    evidence = vault / "Knowledge Base" / "Evidence" / "Generated"
    evidence.mkdir(parents=True)

    def transcript(name: str, lines: list[str], media_type: str = "subtitles") -> str:
        text = semantic_segments.render_timed_lines([(at * CUE_SECONDS, 0.0, line, None) for at, line in enumerate(lines)])
        (evidence / name).write_text(
            f"---\ntype: source\nsource_type: media\nmedia_type: {media_type}\n---\n\n## Extracted text\n\n{text}\n",
            encoding="utf-8",
        )
        return f"Knowledge Base/Evidence/Generated/{name}"

    target = transcript("talk.srt.md", talk)
    excerpt = transcript("talk-excerpt.srt.md", talk[15:30])
    others = [transcript(f"other-{n}.srt.md", invented_talk(10 + n)) for n in range(10)]
    recording = transcript("talk.wav.md", talk, media_type="audio")
    assert lexstore.get_store(vault).rebuild_atomic()

    samples = [
        transcript_match.Sample.of(SECONDS * position, " ".join(talk[int(SECONDS * position / CUE_SECONDS) :][:6]))
        for position in transcript_match.SAMPLE_POSITIONS
    ]
    found = transcript_links.search(vault, samples, file_types={"subtitles"})

    assert found is not None and found[0] == target
    assert len(found) <= transcript_links.CANDIDATE_LIMIT
    assert recording not in found and set(found) <= {target, excerpt, *others}
