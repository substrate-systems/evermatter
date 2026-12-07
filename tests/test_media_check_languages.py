"""A `check_languages` reprocess detects each window's language and decodes only where
another language holds the policy's minimum speech seconds (design D7, decision 11).

Real pieces: the media job store, the child/parent handoff, the atomic commit, the prior
page, the vault-log entry, `ingested_into`, the due-state refresh and the coverage
predicate. Only the speech engine's decode and detection passes are replaced.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from evermatter import audit as audit_module
from evermatter import (
    commands,
    extract,
    media_models,
    media_processing,
    media_worker,
    preserve,
    prior_extraction,
    speech_tracks,
)
from evermatter import note as note_module
from evermatter.asr_facts import AsrFacts
from evermatter.cli_ops import OpError
from evermatter.vault import parse_frontmatter

MINIMUM = 5.0


@pytest.fixture(autouse=True)
def _isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-state"))
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault: None)


def _engine(
    monkeypatch: pytest.MonkeyPatch, texts: list[str], *, options: list[dict] | None = None, facts: list[dict] | None = None
) -> None:
    """The decode returns each text in turn, as one detected `en` transcript unless `facts` says otherwise.

    `options` collects what each decode was asked for; `facts[n]` overrides the nth decode's facts. A decode asked
    for a mode records it as the producer does: `multilingual=False` pins `single`, `True` pins `multilingual`.
    """
    remaining = iter(texts)
    overrides = iter(facts or [])

    def extract_text(path, *, media_type=None, **asked):
        if options is not None:
            options.append(asked)
        fields = dict(
            language="en", language_source="detected", language_mode="single",
            speech_seconds=40.0, duration_seconds=61.5, policy="fw-policy-1",
        )
        if asked.get("multilingual") is not None:
            fields["language_mode_requested"] = "multilingual" if asked["multilingual"] else "single"
        fields.update(next(overrides, {}))
        return extract.ExtractResult(next(remaining), "audio", "faster-whisper:test+timed", asr=AsrFacts(**fields))

    monkeypatch.setattr(extract, "extract_text", extract_text)


def _detection(
    monkeypatch: pytest.MonkeyPatch,
    windows: list[dict],
    *,
    switch_probability: float | None = None,
    asked: list[dict] | None = None,
) -> None:
    """The check returns `windows`, or, for a declaration of tracks, `windows` once per declared track.

    Each track's copy carries the track's name in `track`, as `extract.detect_language_windows` tags it;
    `asked` collects the declaration each check was given.
    """
    report = {
        "engine": "faster-whisper",
        "model": extract.WHISPER_MODEL,
        "detection": {"check_min_seconds": MINIMUM},
    }
    if switch_probability is not None:
        report["detection"]["switch_probability"] = switch_probability

    def detect_language_windows(view, *, media_type=None, vault_root=None, tracks=None):
        if asked is not None:
            asked.append({"tracks": tracks})
        if not tracks:
            return [dict(window) for window in windows], dict(report)
        return [{**window, "track": track["name"]} for track in tracks for window in windows], dict(report)

    monkeypatch.setattr(extract, "detect_language_windows", detect_language_windows)


def _window(language: str, seconds: float, at: float = 0.0, probability: float = 0.97) -> dict:
    return {"language": language, "probability": probability, "speech_seconds": seconds,
            "start": at, "end": at + seconds}


def _recording(vault: Path, monkeypatch: pytest.MonkeyPatch, *, worker=None):
    """A completed `en` transcript, and the running worker pair that made it."""
    worker = worker or media_worker.MediaWorker(vault, execution_mode="process")
    stub = preserve.preserve_bytes(vault, scope="Rental", category="audio", filename="talk.mp3", data=b"FAKEBYTES")
    binary, sidecar = vault / stub.path, vault / stub.sidecar_path
    media_processing.reconcile_media(vault, binary, explicit=False)
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()
    assert parse_frontmatter(sidecar.read_text(encoding="utf-8"))[0]["asr_language"] == "en"
    return binary, sidecar, worker


def _check_reprocess(vault: Path, binary: Path, worker: media_worker.MediaWorker) -> None:
    media_processing.reprocess_media(vault, binary, check_languages=True)
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()


def _log_lines(vault: Path) -> str:
    log = vault / "Knowledge Base" / "log.md"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_a_check_below_the_minimum_keeps_the_transcript_and_records_the_check(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript"])
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM - 0.5, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    fields = parse_frontmatter(text)[0]
    check = preserve.asr_language_check(text)
    assert check["result"] == "kept" and check["engine"] == "faster-whisper"
    assert check["model"] == extract.WHISPER_MODEL and check["detection"]["check_min_seconds"] == MINIMUM
    assert check["checked_at"]
    assert "[0:00] first transcript" in text
    assert "extraction_replaced_at" not in fields
    assert prior_extraction.links_of(text) == ()
    assert "reprocess" not in _log_lines(vault)


def test_an_isolated_weak_window_does_not_trigger_a_re_decode(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check counts a window as a decode would choose it: a weak flip between windows of the recorded language stays in it."""
    _engine(monkeypatch, ["[0:00] first transcript"])
    windows = [_window("en", 30.0), _window("es", 30.0, 30.0, probability=0.6), _window("en", 30.0, 60.0)]
    _detection(monkeypatch, windows, switch_probability=0.9)
    binary, sidecar, worker = _recording(vault, monkeypatch)

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    assert preserve.asr_language_check(text)["result"] == "kept"
    assert "[0:00] first transcript" in text


def test_a_check_at_the_minimum_decodes_replacing_the_transcript(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] nueva transcripción"])
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    assert "[0:00] nueva transcripción" in text
    assert parse_frontmatter(text)[0].get("extraction_replaced_at")
    assert prior_extraction.links_of(text)


def test_a_replacing_reprocess_writes_the_log_entry_the_stamp_and_keeps_ingested_into(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] segunda transcripción"])
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM + 2.0, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    rel = sidecar.relative_to(vault).as_posix().removesuffix(".md")

    _ = note_module.note(
        vault,
        content="## Claim\n\nCompiled before the re-decode.\n",
        note_type="insight",
        title="Cites the recording",
        status="active",
        sources=[rel],
        relation_disposition="reviewed_none",
        relation_review_reason="the test needs a citing note, not a relation",
    )
    sidecar_text = sidecar.read_text(encoding="utf-8")
    assert parse_frontmatter(sidecar_text)[0]["ingested_into"], "the note's back-ref names it"

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    fields = parse_frontmatter(text)[0]
    assert "[0:00] segunda transcripción" in text
    assert fields["ingested_into"], "a replacing reprocess keeps ingested_into"
    replaced_at = fields["extraction_replaced_at"]
    assert replaced_at
    assert "[0:00] first transcript" in (vault / f"{prior_extraction.links_of(text)[0]}.md").read_text(
        encoding="utf-8"
    )
    log = _log_lines(vault)
    kb_rel = rel.removeprefix("Knowledge Base/")
    assert f"reprocess | {kb_rel}" in log


def _without_field(sidecar: Path, name: str) -> None:
    lines = sidecar.read_text(encoding="utf-8").split("\n")
    sidecar.write_text("\n".join(line for line in lines if not line.startswith(f"{name}:")), encoding="utf-8")


def _with_field(sidecar: Path, line: str) -> None:
    text = sidecar.read_text(encoding="utf-8")
    sidecar.write_text(text.replace("\nprocessing_state:", f"\n{line}\nprocessing_state:", 1), encoding="utf-8")


def test_a_transcript_with_no_recorded_language_is_kept_when_its_windows_hold_one_language(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transcript made before the language facts existed has no `asr_language`: its own language is the one its first window detects."""
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] second transcript"])
    _detection(monkeypatch, [_window("es", 40.0), _window("es", 20.0, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _without_field(sidecar, "asr_language")

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    assert preserve.asr_language_check(text)["result"] == "kept"
    assert "[0:00] first transcript" in text


def test_a_transcript_with_no_recorded_language_still_decodes_when_another_language_holds_the_minimum(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] second transcript"])
    _detection(monkeypatch, [_window("es", 40.0), _window("en", MINIMUM, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _without_field(sidecar, "asr_language")

    _check_reprocess(vault, binary, worker)

    assert "[0:00] second transcript" in sidecar.read_text(encoding="utf-8")


def test_a_transcript_with_no_recorded_language_is_decoded_again_when_the_old_decode_forced_the_first_window_language(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one-language rule forced the first window's language on the whole file, so speech after it in another language, longer than the minimum, was written as a translation."""
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] second transcript"])
    _detection(monkeypatch, [_window("en", 3.0), _window("es", 40.0, 3.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _without_field(sidecar, "asr_language")

    _check_reprocess(vault, binary, worker)

    assert "[0:00] second transcript" in sidecar.read_text(encoding="utf-8")


def test_each_track_with_no_recorded_language_takes_its_own_first_window_as_the_language(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old decode detected on each track alone, so a recording with one language per track was not translated."""
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] second transcript"])
    monkeypatch.setattr(
        extract,
        "detect_language_windows",
        lambda view, *, media_type=None, vault_root=None, tracks=None: (
            [
                {**_window("en", 40.0), "track": "0:0"},
                {**_window("es", 30.0), "track": "0:1"},
            ],
            {"engine": "faster-whisper", "model": extract.WHISPER_MODEL, "detection": {"check_min_seconds": MINIMUM}},
        ),
    )
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _without_field(sidecar, "asr_language")
    declaration = (speech_tracks.Track("Left", 0, 0), speech_tracks.Track("Right", 0, 1))

    media_processing.reprocess_media(vault, binary, check_languages=True, tracks=declaration)
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()

    text = sidecar.read_text(encoding="utf-8")
    assert preserve.asr_language_check(text)["result"] == "kept"
    assert "[0:00] first transcript" in text


def test_a_one_language_pin_from_an_earlier_request_does_not_stop_a_check_from_decoding_per_window(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check is the newer request: it decodes per window and writes no single-mode pin, so the audit stops listing the Source."""
    asked: list[dict] = []
    per_window = {"language_mode": "multilingual", "languages": {"en": 0.85, "es": 0.15}}
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] segunda transcripción"], options=asked, facts=[{}, per_window])
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM + 2.0, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _with_field(sidecar, "asr_language_mode_requested: single")
    rel = sidecar.relative_to(vault).as_posix()
    assert [item.path for item in _audit(vault, "single_language_transcript", rel)] == [rel], "the pinned sidecar is a candidate"

    _check_reprocess(vault, binary, worker)

    text = sidecar.read_text(encoding="utf-8")
    assert "[0:00] segunda transcripción" in text
    assert "multilingual" not in asked[-1] and "language" not in asked[-1], "the decode runs per window"
    assert "asr_language_mode_requested" not in parse_frontmatter(text)[0]
    assert _audit(vault, "single_language_transcript", rel) == []


def test_a_requested_language_still_decides_the_decode_of_a_checked_reprocess(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[dict] = []
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] segunda transcripción"], options=asked)
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM + 2.0, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    _with_field(sidecar, "asr_language_requested: en")

    _check_reprocess(vault, binary, worker)

    assert asked[-1]["language"] == "en"


def test_a_check_reads_every_declared_track_and_counts_the_windows_of_all_of_them(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another language on a track other than the first is as much a reason to decode as on the first."""
    asked_tracks: list[dict] = []
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] second transcript"])
    declaration = (speech_tracks.Track("Left", 0, 0), speech_tracks.Track("Right", 0, 1))
    monkeypatch.setattr(
        extract,
        "detect_language_windows",
        lambda view, *, media_type=None, vault_root=None, tracks=None: (
            asked_tracks.append(tracks) or [
                {**_window("en", 40.0), "track": "0:0"},
                {**_window("es", MINIMUM + 2.0), "track": "0:1"},
            ],
            {"engine": "faster-whisper", "model": extract.WHISPER_MODEL, "detection": {"check_min_seconds": MINIMUM}},
        ),
    )
    binary, sidecar, worker = _recording(vault, monkeypatch)
    media_processing.reprocess_media(vault, binary, check_languages=True, tracks=declaration)
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()

    assert asked_tracks[-1] == speech_tracks.as_data(declaration)
    assert "[0:00] second transcript" in sidecar.read_text(encoding="utf-8")


def test_check_languages_refusals_on_every_surface(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript"])
    binary, sidecar, worker = _recording(vault, monkeypatch)
    rel = sidecar.relative_to(vault).as_posix()

    for kwargs in ({"language": "en"}, {"multilingual": False}):
        with pytest.raises(media_processing.MediaProcessingError) as refused:
            media_processing.reprocess_media(vault, binary, check_languages=True, **kwargs)
        assert refused.value.code == "CHECK_LANGUAGES_NOT_APPLICABLE"
    for kwargs in (
        {"operation": "process", "check_languages": True},
        {"operation": "reprocess", "check_languages": True, "language": "en"},
        {"operation": "reprocess", "check_languages": True, "multilingual": False},
        {"operation": "status", "check_languages": True},
    ):
        with pytest.raises(OpError) as refused:
            commands.op_process_media(vault, path=rel, **kwargs)
        assert refused.value.code == "CHECK_LANGUAGES_NOT_APPLICABLE"


def test_a_check_on_an_engine_that_cannot_detect_windows_fails_without_retry(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engine(monkeypatch, ["[0:00] first transcript"])
    binary, sidecar, worker = _recording(vault, monkeypatch)

    def detect_language_windows(view, *, media_type=None, vault_root=None, tracks=None):
        raise extract.MultilingualUnsupported("the engine reads one language for the whole file")

    monkeypatch.setattr(extract, "detect_language_windows", detect_language_windows)
    before = sidecar.read_text(encoding="utf-8")

    _check_reprocess(vault, binary, worker)

    assert sidecar.read_text(encoding="utf-8") == before, "a failed check leaves the transcript where it was"


def test_a_rejected_batch_writes_no_reprocess_log_entry(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prior page, the stamp and the `reprocess` entry ride one batch; a batch the
    guard rejects commits none of them."""
    _engine(monkeypatch, ["[0:00] first transcript", "[0:00] segunda transcripción"])
    _detection(monkeypatch, [_window("en", 40.0), _window("es", MINIMUM + 2.0, 40.0)])
    binary, sidecar, worker = _recording(vault, monkeypatch)

    # Corrupt the sidecar after it is read so the planned write's content hash mismatches.
    original_read = media_worker.read_guarded_text

    def read_then_drift(root, path):
        before, guard = original_read(root, path)
        sidecar.write_text(before + "\n drift\n", encoding="utf-8")
        return before, guard

    monkeypatch.setattr(media_worker, "read_guarded_text", read_then_drift)
    media_processing.reprocess_media(vault, binary, check_languages=True)
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()

    log = _log_lines(vault)
    assert "reprocess" not in log
    assert prior_extraction.links_of(sidecar.read_text(encoding="utf-8")) == ()


SOURCE_REL = "Knowledge Base/Sources/Articles/imported-recording.md"


def _speech_source(vault: Path, rel: str, *, stamp: str | None = None, check: dict | None = None,
                   source: str = "detected", mode: str = "single", derivatives: list[str] = (),
                   engine: str = "faster-whisper:test") -> None:
    """A completed speech sidecar written straight to disk with the fields under test."""
    entries = "".join(f"  - '[[{d}]]'\n" for d in derivatives)
    fields = (
        "type: source\nmedia_type: audio\nprocessing_state: completed\n"
        f"extracted_by: {engine}\nasr_language: en\n"
        f"asr_language_source: {source}\nasr_language_mode: {mode}\n"
        "asr_speech_seconds: 40.0\n"
        f"ingested_into:{chr(10) + entries if entries else ' []'}\n"
    )
    if stamp is not None:
        fields += f"extraction_replaced_at: {stamp}\n"
    if check is not None:
        fields += f"asr_language_check: {json.dumps(check, separators=(',', ':'))}\n"
    target = vault / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"---\n{fields}---\n\n# Imported recording\n\n[0:00] transcript\n", encoding="utf-8")


def _citing_note(vault: Path, slug: str, *, cites: str, updated: str, status: str = "active") -> None:
    target = vault / "Knowledge Base" / "Notes" / "Insights" / f"{slug}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"---\ntitle: {slug}\ntype: insight\nstatus: {status}\nupdated: {updated}\n"
        f"sources:\n  - '[[{cites}]]'\n---\n\n# {slug}\n\nA claim.\n",
        encoding="utf-8",
    )


def _audit(vault: Path, category: str, rel: str | None = None):
    findings = audit_module.audit(vault, categories=[category]).findings
    if rel is not None:
        findings = [item for item in findings if item.path == rel]
    return findings


def test_a_note_updated_before_the_replacement_stamp_is_an_outdated_derivative(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, stamp="2026-12-05T12:00:00Z", derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-11-20")

    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)
    assert {row["reference"]: row["reason"] for row in finding.meta["derivatives"]} == {
        "[[Notes/Insights/old-note]]": "outdated"
    }
    assert "in place" in finding.proposed_fix and "new note" in finding.proposed_fix


def test_a_source_whose_only_live_note_is_outdated_says_the_note_is_outdated_not_that_nothing_compiles_it(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, stamp="2026-12-05T12:00:00Z", derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-11-20")

    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)

    assert "outdated" in finding.detail and "1 note(s) to revise in place" in finding.detail
    assert "no live note compiles it" not in finding.detail


def test_a_source_with_an_outdated_note_and_a_missing_one_keeps_a_detail_that_is_true_for_both(vault: Path) -> None:
    _speech_source(
        vault, SOURCE_REL, stamp="2026-12-05T12:00:00Z",
        derivatives=["Notes/Insights/old-note", "Notes/Insights/never-written"],
    )
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-11-20")

    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)

    assert "no live note compiles it" not in finding.detail
    assert "1 note(s) to revise in place" in finding.detail and "plus 1 missing derivative(s)" in finding.detail
    # Both reasons get their remedy: revising the outdated note leaves the missing derivative unfixed.
    assert "in place" in finding.proposed_fix and "propose_compilation" in finding.proposed_fix


def test_a_source_whose_notes_are_all_outdated_offers_only_the_in_place_remedy(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, stamp="2026-12-05T12:00:00Z", derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-11-20")

    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)

    assert "in place" in finding.proposed_fix and "propose_compilation" not in finding.proposed_fix


def test_a_bare_date_updated_counts_older_than_a_same_day_stamp(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, stamp="2026-12-05T12:00:00Z", derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-12-05")

    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)
    assert finding.meta["derivatives"][0]["reason"] == "outdated"


def test_no_replacement_stamp_flags_nothing_and_an_edit_clears_the_reason(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-11-20")
    assert _audit(vault, "unprocessed_source", SOURCE_REL) == []

    # Stamp the source, then edit the note in place: the new `updated` clears `outdated`.
    source = vault / SOURCE_REL
    source.write_text(
        source.read_text(encoding="utf-8").replace(
            "asr_speech_seconds: 40.0\n", "asr_speech_seconds: 40.0\nextraction_replaced_at: 2026-12-05T12:00:00Z\n"
        ),
        encoding="utf-8",
    )
    (finding,) = _audit(vault, "unprocessed_source", SOURCE_REL)
    assert finding.meta["derivatives"][0]["reason"] == "outdated"

    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-12-06")
    assert _audit(vault, "unprocessed_source", SOURCE_REL) == []


def test_the_single_language_transcript_family_lists_an_unchecked_transcript(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, derivatives=["Notes/Insights/old-note"])
    _citing_note(vault, "old-note", cites="Sources/Articles/imported-recording", updated="2026-12-06")

    (finding,) = _audit(vault, "single_language_transcript", SOURCE_REL)
    assert finding.category == "single_language_transcript" and finding.path == SOURCE_REL
    assert finding.meta["language"] == "en" and finding.meta["speech_seconds"] == 40.0
    assert "check_languages" in finding.proposed_fix


@pytest.fixture
def fresh_speech_policy():
    """The review reads the speech policy once per process; a test that patches it starts and ends with none read."""
    media_processing._speech_policy.cache_clear()
    yield
    media_processing._speech_policy.cache_clear()


def test_an_onnx_transcript_offers_the_check_only_when_the_policy_detects_per_window(
    vault: Path, monkeypatch: pytest.MonkeyPatch, fresh_speech_policy: None
) -> None:
    """The shipped policy has `decoding.per_window` off, so the engine reads one language per file and a `check_languages` reprocess fails."""
    _speech_source(vault, SOURCE_REL, engine="onnx-asr:test")
    (finding,) = _audit(vault, "single_language_transcript", SOURCE_REL)
    assert "check_languages" not in finding.proposed_fix
    assert media_processing.LANGUAGE_REVIEW_ACTIONS["language"] in finding.proposed_fix

    spec = copy.deepcopy(media_models.model_spec("speech"))
    spec["decoding"]["per_window"] = True
    real = media_models.model_spec
    monkeypatch.setattr(media_models, "model_spec", lambda kind: spec if kind == "speech" else real(kind))
    media_processing._speech_policy.cache_clear()

    (finding,) = _audit(vault, "single_language_transcript", SOURCE_REL)
    assert "check_languages" in finding.proposed_fix


def _review_fields(**more: object) -> dict:
    return {
        "asr_language_source": "detected", "asr_language_mode": "single", "asr_language": "en",
        "asr_speech_seconds": 40.0, "extracted_by": "faster-whisper:test", **more,
    }


def test_a_review_of_a_transcript_with_no_recorded_check_reads_no_speech_policy(
    monkeypatch: pytest.MonkeyPatch, fresh_speech_policy: None
) -> None:
    """The compile proposal asks per Source; a Source with no check to compare must not parse the policy."""
    reads: list[str] = []
    real = media_models.model_spec
    monkeypatch.setattr(media_models, "model_spec", lambda kind: reads.append(kind) or real(kind))

    for _ in range(3):
        assert media_processing.one_language_transcript_review(_review_fields()) is not None

    assert reads == []


def test_reviews_of_checked_transcripts_read_the_speech_policy_once_per_process(
    monkeypatch: pytest.MonkeyPatch, fresh_speech_policy: None
) -> None:
    model, settings = extract.FasterWhisperBackend.check_basis()
    checked = _review_fields(asr_language_check={"result": "kept", "engine": "faster-whisper", "model": model, "detection": settings})
    reads: list[str] = []
    real = media_models.model_spec
    monkeypatch.setattr(media_models, "model_spec", lambda kind: reads.append(kind) or real(kind))

    assert media_processing.one_language_transcript_review(checked) is None
    reads_for_the_first = len(reads)
    for _ in range(5):
        assert media_processing.one_language_transcript_review(checked) is None

    assert reads_for_the_first > 0 and len(reads) == reads_for_the_first


def test_a_kept_language_check_takes_the_source_off_the_family(vault: Path) -> None:
    model, settings = extract.FasterWhisperBackend.check_basis()
    kept = {
        "result": "kept", "engine": "faster-whisper", "model": model, "detection": settings,
        "checked_at": "2026-12-05T12:00:00Z",
    }
    _speech_source(vault, SOURCE_REL, check=kept)
    assert _audit(vault, "single_language_transcript", SOURCE_REL) == []

    # A check recorded under another model no longer holds: the family lists the Source again.
    kept_other = {**kept, "model": "whisper-older"}
    _speech_source(vault, SOURCE_REL, check=kept_other)
    assert _audit(vault, "single_language_transcript", SOURCE_REL)


def test_a_declared_or_multilingual_transcript_is_never_listed(vault: Path) -> None:
    _speech_source(vault, SOURCE_REL, source="requested")
    assert _audit(vault, "single_language_transcript", SOURCE_REL) == []
    _speech_source(vault, SOURCE_REL, mode="multilingual")
    assert _audit(vault, "single_language_transcript", SOURCE_REL) == []


def test_describe_carries_the_speech_facts_and_the_warning(vault: Path) -> None:
    from evermatter import find, source_coverage

    _speech_source(vault, SOURCE_REL)
    source = find._CACHE.get(vault / SOURCE_REL, vault)
    described = source_coverage.describe(vault, source)
    assert described["asr_language_mode"] == "single"
    assert "check the languages" in described["language_check_warning"]

    model, settings = extract.FasterWhisperBackend.check_basis()
    kept = {
        "result": "kept", "engine": "faster-whisper", "model": model, "detection": settings,
        "checked_at": "2026-12-05T12:00:00Z",
    }
    _speech_source(vault, SOURCE_REL, check=kept)
    source = find._CACHE.get(vault / SOURCE_REL, vault)
    assert "language_check_warning" not in source_coverage.describe(vault, source)
