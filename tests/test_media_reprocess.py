"""Explicit reprocess of a completed extraction, through the real job runtime.

Only the speech engine is replaced: a fake `extract_text` records the language it is
given and returns text that depends on it. Sidecars, jobs, the child/parent handoff and
the atomic commit are real.
"""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    commands,
    extract,
    extraction_parts,
    media_jobs,
    media_processing,
    media_worker,
    preserve,
    prior_extraction,
)
from evermatter.asr_facts import AsrFacts
from evermatter.vault import parse_frontmatter

WRONG = "[0:01] wrong language text"
RIGHT = "[0:01] tere maailm"


@pytest.fixture(autouse=True)
def _isolated_runtime(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-state"))
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda *_args, **_kwargs: None)


class _Engine:
    """A speech engine that mis-detects with no language and reads correctly with one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.languages: list[str | None] = []
        self.multilingual: list[bool] = []
        self.diarize: list[bool | None] = []
        self.fail_with: Exception | None = None
        self.during_run = lambda: None
        monkeypatch.setattr(extract, "extract_text", self)
        # The engine that a request's language set is checked against; this one detects per window.
        monkeypatch.setenv("EVERMATTER_ASR_BACKEND", "faster-whisper")

    def __call__(
        self, path, *, media_type=None, vault_root=None, timestamps=False, language=None,
        multilingual=False, diarize=None,
    ):
        self.languages.append(language)
        self.multilingual.append(multilingual)
        self.diarize.append(diarize)
        self.during_run()
        if self.fail_with is not None:
            raise self.fail_with
        if media_type == "pdf":
            return extract.ExtractResult(text="[page 1]\nnew words", media_type="pdf", engine="pdfium")
        if multilingual:
            facts = AsrFacts(
                language="et", language_source="requested", language_mode="multilingual",
                speech_seconds=40.0, duration_seconds=61.5, policy="fw-policy-2",
            )
            return extract.ExtractResult(f"{RIGHT} (several)", "audio", "faster-whisper:test+timed", asr=facts)
        if language is not None and "," in language:  # a set of languages: the first code speaks most
            first, *rest = language.split(",")
            facts = AsrFacts(
                language=first, language_source="requested", language_requested=language, language_mode="multilingual",
                languages={first: 30.0, **dict.fromkeys(rest, 10.0)}, language_rule="lead", voting_windows=4,
                decoding="batched", unread_stretches=2, speech_seconds=40.0, duration_seconds=61.5, policy="fw-policy-3",
            )
            return extract.ExtractResult(f"{RIGHT} ({language})", "audio", "faster-whisper:test+timed", asr=facts)
        if language is None:
            facts = AsrFacts(
                language="en", language_probability=0.35, language_source="detected", language_mode="single",
                speech_seconds=40.0, duration_seconds=61.5, policy="fw-policy-1",
            )
            return extract.ExtractResult(WRONG, "audio", "faster-whisper:test+timed", asr=facts)
        facts = AsrFacts(
            language=language, language_source="requested", language_requested=language,
            language_mode="single", decoding="batched", speech_seconds=40.0, duration_seconds=61.5,
            policy="fw-policy-1", terms="applied", terms_used=3, terms_dropped=1, terms_fingerprint="0f1e2d3c4b5a6978",
        )
        return extract.ExtractResult(f"{RIGHT} ({language})", "audio", "faster-whisper:test+timed", asr=facts)


def _run_to_idle(vault, worker) -> None:
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()


def _completed(vault, filename: str):
    """A recording that the automatic pipeline has already transcribed."""
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename=filename, data=b"FAKEBYTES"
    )
    binary, sidecar = vault / stub.path, vault / stub.sidecar_path
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    media_processing.reconcile_media(vault, binary, explicit=False)
    _run_to_idle(vault, worker)
    assert media_processing.has_completed_transcript(
        sidecar.read_text(encoding="utf-8"), media_type="audio"
    )
    return binary, sidecar, worker


def _frontmatter(path) -> dict:
    return _frontmatter_of(path.read_text(encoding="utf-8"))


def _frontmatter_of(content: str) -> dict:
    return parse_frontmatter(content)[0]


def test_reprocess_replaces_a_completed_transcript_and_keeps_the_old_one(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    first = sidecar.read_text(encoding="utf-8")
    assert _frontmatter(sidecar)["asr_language_source"] == "detected"

    # The automatic pipeline leaves a valid completed transcript alone.
    media_processing.reconcile_media(vault, binary, explicit=False)
    _run_to_idle(vault, worker)
    assert engine.languages == [None]
    assert sidecar.read_text(encoding="utf-8") == first

    queued = media_processing.reprocess_media(vault, binary, language="et")
    assert queued.requeued == 1
    _run_to_idle(vault, worker)

    assert engine.languages == [None, "et"]
    now = sidecar.read_text(encoding="utf-8")
    assert RIGHT in now and WRONG not in now
    facts = _frontmatter(sidecar)
    assert (facts["asr_language"], facts["asr_language_source"]) == ("et", "requested")
    assert facts["asr_language_requested"] == "et"
    assert facts["asr_language_probability"] is None
    assert facts["asr_duration_seconds"] == 61.5 and facts["asr_policy"] == "fw-policy-1"
    assert facts["asr_decoding"] == "batched"
    # The speech terms that decoded the recording cross the child's result into the sidecar.
    assert (facts["asr_terms"], facts["asr_terms_used"], facts["asr_terms_dropped"]) == ("applied", 3, 1)
    assert facts["asr_terms_fingerprint"] == "0f1e2d3c4b5a6978"
    assert media_jobs.status(vault)["jobs"] == []

    (link,) = prior_extraction.links_of(now)
    prior = vault / f"{link}.md"
    assert prior.parent == sidecar.parent
    kept = prior.read_text(encoding="utf-8")
    assert WRONG in kept and "faster-whisper:test+timed" in kept
    marker = _frontmatter(prior)
    assert marker["status"] == "superseded"
    assert marker["superseded_by"] == [f"[[{prior_extraction.link_to(vault, sidecar)}]]"]
    # It is a page about the old extraction, never an item to process.
    assert "media_type" not in marker and "evidence_file" not in marker

    # Nothing about the finished reprocess queues work again.
    media_processing.reconcile_media(vault, binary, explicit=False)
    media_processing.retry_media(vault, binary)
    worker.scan_pending()
    assert media_jobs.MediaJobStore(vault).counts()["pending"] == 0
    assert sidecar.read_text(encoding="utf-8") == now


def test_reprocess_keeps_the_whole_old_extraction_on_its_page_and_leaves_no_old_part_beside_the_sidecar(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preserve, "_MAX_EXTRACT_BYTES", 600)
    old_text = "\n\n".join(f"[0:{number:02d}] wrong {number} " + "alpha " * 40 for number in range(12)).strip()
    monkeypatch.setitem(globals(), "WRONG", old_text)
    _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    assert extraction_parts.folder_for(sidecar).is_dir()

    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)

    now = sidecar.read_text(encoding="utf-8")
    assert RIGHT in now
    assert not extraction_parts.folder_for(sidecar).exists()
    (link,) = prior_extraction.links_of(now)
    prior = vault / f"{link}.md"
    assert extraction_parts.whole_text(vault, prior, prior.read_text(encoding="utf-8")) == old_text


def test_reprocess_publishes_when_a_part_of_the_old_extraction_is_missing(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preserve, "_MAX_EXTRACT_BYTES", 600)
    old_text = "\n\n".join(f"[0:{number:02d}] wrong {number} " + "alpha " * 40 for number in range(12)).strip()
    monkeypatch.setitem(globals(), "WRONG", old_text)
    _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    extraction_parts.part_path(sidecar, 3).unlink()

    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)

    now = sidecar.read_text(encoding="utf-8")
    assert RIGHT in now
    # The ledger keeps one row per recording. Only the transcript comparison that the first transcription queued is
    # left on it, waiting for the full-text index that this vault does not build; the reprocess leaves no stage.
    assert [
        (job.do_ocr, job.do_clip, job.do_reembed, job.do_offload, job.do_match)
        for job in media_jobs.MediaJobStore(vault).pending_jobs()
    ] == [(False, False, False, False, True)]
    assert not extraction_parts.folder_for(sidecar).exists()
    (link,) = prior_extraction.links_of(now)
    kept = extraction_parts.whole_text(vault, vault / f"{link}.md", (vault / f"{link}.md").read_text(encoding="utf-8"))
    assert "[part 3 of this extraction was missing when it was replaced]" in kept


def test_a_language_hint_is_pinned_until_a_later_request_replaces_it(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")

    for requested in ("et", None, "fi"):
        media_processing.reprocess_media(vault, binary, language=requested)
        _run_to_idle(vault, worker)

    assert engine.languages == [None, "et", "et", "fi"]
    assert _frontmatter(sidecar)["asr_language_requested"] == "fi"
    assert len(prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))) == 3


def test_a_recording_whose_bytes_change_is_read_again_in_its_pinned_language(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)

    binary.write_bytes(b"THE SAME TALK, RE-EXPORTED")
    media_processing.reconcile_media(vault, binary)
    assert preserve.asr_language_pin(sidecar.read_text(encoding="utf-8")) == ("et", False)
    _run_to_idle(vault, worker)

    assert engine.languages == [None, "et", "et"]


def test_an_explicit_diarization_choice_persists_for_later_reprocessing(
    vault, monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    path = binary.relative_to(vault).as_posix()

    for choice in (True, None, False, None):
        commands.op_process_media(vault, path=path, operation="reprocess", diarize=choice)
        _run_to_idle(vault, worker)

    assert engine.diarize == [None, True, True, False, False]
    assert _frontmatter(sidecar)["diarize_requested"] is False
    prior = prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))
    assert _frontmatter(vault / f"{prior[2]}.md")["diarize_requested"] is True


def test_the_multilingual_mode_is_pinned_until_a_later_language_replaces_it(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")

    media_processing.reprocess_media(vault, binary, multilingual=True)
    _run_to_idle(vault, worker)
    facts = _frontmatter(sidecar)
    assert (facts["asr_language_mode"], facts["asr_language_source"]) == ("multilingual", "requested")
    assert facts["asr_language"] == "et" and facts.get("asr_language_requested") is None

    media_processing.reprocess_media(vault, binary)  # no declaration: the pinned mode carries over
    _run_to_idle(vault, worker)
    assert engine.multilingual == [False, True, True]

    media_processing.reprocess_media(vault, binary, language="fi")
    _run_to_idle(vault, worker)
    facts = _frontmatter(sidecar)
    assert (engine.languages[-1], engine.multilingual[-1]) == ("fi", False)
    assert (facts["asr_language_mode"], facts["asr_language_requested"]) == ("single", "fi")


def test_a_set_of_languages_is_pinned_with_its_seconds_until_a_later_language_replaces_it(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    path = binary.relative_to(vault).as_posix()

    commands.op_process_media(vault, path=path, operation="reprocess", languages=["no", "en"])
    _run_to_idle(vault, worker)
    facts = _frontmatter(sidecar)
    # `no` is Norwegian here; written bare, a YAML reader would take it for a boolean.
    assert facts["asr_languages"] == {"no": 30.0, "en": 10.0}
    assert (facts["asr_language_rule"], facts["asr_voting_windows"], facts["asr_unread_stretches"]) == ("lead", 4, 2)
    assert (facts["asr_language"], facts["asr_language_mode"], facts["asr_language_requested"]) == (
        "no", "multilingual", "no,en"
    )

    media_processing.reprocess_media(vault, binary)  # no declaration: the pinned set carries over
    _run_to_idle(vault, worker)
    assert (engine.languages, engine.multilingual) == ([None, "no,en", "no,en"], [False, False, False])

    media_processing.reprocess_media(vault, binary, language="fi")
    _run_to_idle(vault, worker)
    facts = _frontmatter(sidecar)
    assert (facts["asr_language_mode"], facts["asr_language_requested"]) == ("single", "fi")
    # Nothing of the earlier read stays.
    assert not {"asr_languages", "asr_language_rule", "asr_voting_windows", "asr_unread_stretches"} & set(facts)


@pytest.mark.parametrize(
    ("language", "multilingual", "languages", "declared"),
    [
        (None, False, ["et", "en"], ("et,en", "multilingual")),
        ("et,en", False, None, ("et,en", "multilingual")),  # the stored form is accepted again as it is
        (None, False, [" EN", "et", "en"], ("en,et", "multilingual")),
        (None, False, ["et"], ("et", "single")),  # a set of one code is a language
        (" ET, et", False, None, ("et", "single")),
        (None, True, None, (None, "multilingual")),
        (None, False, [], (None, None)),
    ],
)
def test_a_set_of_languages_is_stored_as_its_codes_and_a_set_of_one_is_a_language(
    language, multilingual, languages, declared
) -> None:
    assert media_processing.declared_language(language, multilingual, languages) == declared
    stored, mode = declared
    assert media_processing.declared_language(stored, stored is None and mode == "multilingual") == declared


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"languages": ["et", "en"], "language": "et"}, "LANGUAGE_MODE_CONFLICT"),
        ({"languages": ["et", "en"], "multilingual": True}, "LANGUAGE_MODE_CONFLICT"),
        ({"language": "et,en"}, "INVALID_LANGUAGE"),  # a set is declared as `languages`, never as a list in `language`
        ({"languages": ["et", "e1"]}, "INVALID_LANGUAGE"),
    ],
)
def test_a_set_that_gives_two_declarations_or_a_bad_code_is_refused_before_any_work(
    vault, monkeypatch: pytest.MonkeyPatch, arguments: dict, code: str
) -> None:
    from evermatter.cli_ops import OpError

    engine = _Engine(monkeypatch)
    binary, _sidecar, _worker = _completed(vault, "rec.mp3")

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, path=binary.relative_to(vault).as_posix(), operation="reprocess", **arguments)

    assert refused.value.code == code
    assert media_jobs.status(vault)["jobs"] == [] and engine.languages == [None]


@pytest.mark.parametrize("backend", ["onnx", "mlx"])
def test_an_engine_that_reads_one_language_per_file_refuses_a_set_before_any_work(
    vault, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """Catches a set accepted on a Cloud or Mac host and then failing as a queued job."""
    from evermatter.cli_ops import OpError

    engine = _Engine(monkeypatch)
    monkeypatch.setenv("EVERMATTER_ASR_BACKEND", backend)
    binary, _sidecar, _worker = _completed(vault, "rec.mp3")
    path = binary.relative_to(vault).as_posix()

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, path=path, operation="reprocess", languages=["et", "en"])

    assert refused.value.code == "LANGUAGES_UNSUPPORTED" and "faster-whisper engine" in refused.value.message
    assert media_jobs.status(vault)["jobs"] == [] and engine.languages == [None]
    commands.op_process_media(vault, path=path, operation="reprocess", language="et")  # one language still works
    assert len(media_jobs.status(vault)["jobs"]) == 1


def test_a_set_a_request_declared_pins_on_the_sidecar(vault) -> None:
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    before = (vault / stub.sidecar_path).read_text(encoding="utf-8")
    requested = AsrFacts(
        language="et", language_source="requested", language_requested="et,en", language_mode="multilingual",
        languages={"et": 30.0, "en": 10.0}, policy="fw-policy-3",
    )

    from_request = preserve.render_sidecar_extraction(before, text="[0:01] one", engine="test", asr=requested)

    assert preserve.asr_language_pin(from_request) == ("et,en", False)


def test_an_extraction_that_reports_no_speech_facts_keeps_the_pinned_mode(vault) -> None:
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    before = (vault / stub.sidecar_path).read_text(encoding="utf-8")
    several = AsrFacts(
        language="et", language_source="requested", language_mode="multilingual", policy="fw-policy-2"
    )
    pinned = preserve.render_sidecar_extraction(before, text="[0:01] one", engine="test", asr=several)

    rerun = preserve.render_sidecar_extraction(pinned, text="[0:01] two", engine="test", asr=None)

    assert preserve.asr_language_pin(rerun) == (None, True)
    assert "asr_language" not in _frontmatter_of(rerun)  # the facts of the old run are gone


def test_a_recording_can_be_declared_multilingual_before_the_pipeline_reads_it(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    binary, sidecar = vault / stub.path, vault / stub.sidecar_path
    worker = media_worker.MediaWorker(vault, execution_mode="process")

    media_processing.process_declared_media(vault, binary, multilingual=True)
    _run_to_idle(vault, worker)

    assert (engine.languages, engine.multilingual) == ([None], [True])
    assert _frontmatter(sidecar)["asr_language_mode"] == "multilingual"


def test_a_declaration_is_not_refused_when_the_worker_claims_the_job_right_after_it_is_attached(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    attach = media_jobs.MediaJobStore.request_extraction

    def attach_then_claim(self, *args, **kwargs):
        row_id = attach(self, *args, **kwargs)
        if row_id:  # a refusal has no row to claim
            assert self.claim_next() is not None  # the worker wins the race for the attached row
        return row_id

    monkeypatch.setattr(media_jobs.MediaJobStore, "request_extraction", attach_then_claim)

    result = media_processing.process_declared_media(vault, vault / stub.path, multilingual=True)

    assert (result.state, result.requeued) == (media_jobs.RUNNING, 1)  # applied, so no second reprocess


def test_a_language_and_the_multilingual_mode_together_are_refused_before_any_work(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.cli_ops import OpError

    engine = _Engine(monkeypatch)
    binary, _sidecar, _worker = _completed(vault, "rec.mp3")
    relative = binary.relative_to(vault).as_posix()

    for operation in ("process", "reprocess"):
        with pytest.raises(OpError) as refused:
            commands.op_process_media(
                vault, path=relative, operation=operation, language="et", multilingual=True
            )
        assert refused.value.code == "LANGUAGE_MODE_CONFLICT"

    assert media_jobs.status(vault)["jobs"] == [] and engine.languages == [None]


def test_a_declaration_the_process_operation_cannot_apply_is_refused_not_ignored(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.cli_ops import OpError

    _Engine(monkeypatch)
    pdf = preserve.preserve_bytes(
        vault, scope="Rental", category="documents", filename="case.pdf", data=b"%PDF-1.4 fake"
    )
    binary, _sidecar, _worker = _completed(vault, "rec.mp3")

    with pytest.raises(OpError) as on_pdf:
        commands.op_process_media(vault, path=pdf.path, operation="process", multilingual=True)
    with pytest.raises(OpError) as on_complete:
        commands.op_process_media(
            vault, path=binary.relative_to(vault).as_posix(), operation="process", language="et"
        )

    assert on_pdf.value.code == "LANGUAGE_NOT_APPLICABLE"
    assert on_complete.value.code == "TRANSCRIPT_COMPLETE"
    assert media_jobs.status(vault)["jobs"] == []


def test_an_unsupported_language_fails_the_job_and_leaves_the_transcript_alone(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    before = sidecar.read_bytes()
    engine.fail_with = extract.UnsupportedLanguage("xx", ["en", "et"])

    media_processing.reprocess_media(vault, binary, language="xx")
    _run_to_idle(vault, worker)

    assert sidecar.read_bytes() == before
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.FAILED
    assert "xx" in job["error"] and "language" in job["next_action"]
    assert not list(sidecar.parent.glob("*.prior-*.md"))


def test_an_engine_that_cannot_detect_per_window_fails_the_multilingual_job_and_leaves_the_transcript_alone(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    before = sidecar.read_bytes()
    engine.fail_with = extract.MultilingualUnsupported("onnx-asr")

    media_processing.reprocess_media(vault, binary, multilingual=True)
    _run_to_idle(vault, worker)

    assert sidecar.read_bytes() == before
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.FAILED and job["retryable"] is False
    assert "onnx-asr" in job["error"]
    assert "one language code" in job["next_action"] and "faster-whisper engine" in job["next_action"]


def test_a_transcript_edited_during_the_run_is_not_replaced(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")

    def edit_the_transcript() -> None:
        sidecar.write_text(
            sidecar.read_text(encoding="utf-8").replace("wrong language text", "corrected by hand"),
            encoding="utf-8",
        )

    engine.during_run = edit_the_transcript
    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)

    now = sidecar.read_text(encoding="utf-8")
    assert "corrected by hand" in now and RIGHT not in now
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.FAILED and "transcript changed" in job["error"]
    assert "unchanged" not in job["next_action"]  # the person's edit is the change
    assert not list(sidecar.parent.glob("*.prior-*.md"))


def test_a_completed_pdf_is_reprocessed_but_takes_no_language(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="documents", filename="case.pdf", data=b"%PDF-1.4 fake"
    )
    binary, sidecar = vault / stub.path, vault / stub.sidecar_path
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    media_processing.reconcile_media(vault, binary, explicit=False)
    _run_to_idle(vault, worker)

    with pytest.raises(media_processing.MediaProcessingError) as refused:
        media_processing.reprocess_media(vault, binary, language="et")
    assert refused.value.code == "LANGUAGE_NOT_APPLICABLE"

    media_processing.reprocess_media(vault, binary)
    _run_to_idle(vault, worker)

    assert len(prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))) == 1
    assert engine.languages == [None, None]


def test_a_job_store_from_before_reprocessing_opens_and_takes_a_request(vault) -> None:
    store = media_jobs.MediaJobStore(vault)
    with store._connect() as conn:  # the schema an earlier release created
        conn.execute("ALTER TABLE jobs DROP COLUMN reprocess")
        conn.execute("ALTER TABLE jobs DROP COLUMN language")
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    job = media_jobs.MediaJob(
        binary_path=vault / stub.path, sidecar_path=vault / stub.sidecar_path, media_type="audio"
    )

    upgraded = media_jobs.MediaJobStore(vault)

    assert upgraded.request_extraction(job, "et", "single", reprocess=True)
    claimed = upgraded.claim_next()
    assert claimed is not None and (claimed.reprocess, claimed.language) == (True, "et")


def test_a_job_store_from_before_the_language_mode_opens_and_takes_a_declaration(vault) -> None:
    store = media_jobs.MediaJobStore(vault)
    with store._connect() as conn:  # the schema of the release that added `language`
        conn.execute("ALTER TABLE jobs DROP COLUMN language_mode")
        conn.execute("ALTER TABLE jobs DROP COLUMN diarize")
    stub = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename="rec.mp3", data=b"FAKEBYTES"
    )
    job = media_jobs.MediaJob(
        binary_path=vault / stub.path, sidecar_path=vault / stub.sidecar_path, media_type="audio",
        diarize=False,
    )

    upgraded = media_jobs.MediaJobStore(vault)

    assert upgraded.request_extraction(job, None, "multilingual", reprocess=False)
    claimed = upgraded.claim_next()
    assert claimed is not None
    assert (claimed.reprocess, claimed.language, claimed.language_mode) == (False, None, "multilingual")
    assert claimed.diarize is False


def test_a_prior_page_owes_no_compilation_and_a_deleted_page_number_is_not_reused(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    live_type = _frontmatter(sidecar)["type"]

    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)
    (first_link,) = prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))
    first = vault / f"{first_link}.md"
    kept = _frontmatter(first)
    # The old text is a former extraction of the same source, so it carries the sidecar's own kind.
    assert kept["type"] == live_type and kept["source_type"] == _frontmatter(sidecar)["source_type"]

    flagged = commands.op_audit(vault, categories=["unprocessed_source"])["findings"]
    paths = {finding["path"] for finding in flagged}
    assert sidecar.relative_to(vault).as_posix() in paths  # a live Source still waits
    assert first.relative_to(vault).as_posix() not in paths

    first.unlink()  # the user deletes the page; its number stays taken
    media_processing.reprocess_media(vault, binary, language="fi")
    _run_to_idle(vault, worker)
    assert [link.rpartition(".prior-")[2] for link in prior_extraction.links_of(
        sidecar.read_text(encoding="utf-8")
    )] == ["1", "2"]
    assert not first.exists()


def test_a_blocked_reprocess_leaves_the_completed_sidecar_alone_and_is_not_retried_by_the_pass(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    media_processing.reprocess_media(vault, binary, language="et")
    before = sidecar.read_bytes()

    try:
        media_processing.mark_processing_unavailable(
            vault, reason="MediaRuntimeUnavailable: no worker", next_action="start the worker"
        )
        assert sidecar.read_bytes() == before
        assert media_processing.has_completed_transcript(
            sidecar.read_text(encoding="utf-8"), media_type="audio"
        )
        (job,) = media_jobs.status(vault)["jobs"]
        assert job["state"] == media_jobs.BLOCKED and job["retryable"] is False
        # The start that follows the fix requeues the request, so the restart is the whole remedy.
        assert job["next_action"].endswith("restart the service")

        # The completed transcript stays complete for reconcile, and the request is refused.
        media_processing.reconcile_media(vault, binary, explicit=False)
        assert sidecar.read_bytes() == before
        with pytest.raises(media_processing.MediaProcessingError) as refused:
            media_processing.reprocess_media(vault, binary, language="et")
        assert refused.value.code == "MEDIA_RUNTIME_UNAVAILABLE"
        # A reprocess row never holds a place in the automatic retry pass.
        assert media_jobs.MediaJobStore(vault).retryable_jobs() == []
    finally:
        media_processing.set_media_runtime_available(vault)

    # Once the pause ends, a retry still leaves the blocked reprocess to a new request.
    assert media_processing.retry_media(vault, binary).requeued == 0
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.BLOCKED

    media_processing.reprocess_media(vault, binary, language="et")
    _run_to_idle(vault, worker)
    assert engine.languages == [None, "et"]
    assert RIGHT in sidecar.read_text(encoding="utf-8")
    assert len(prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))) == 1


def test_a_reprocess_a_paused_start_blocked_runs_with_its_language_after_a_start_with_extraction(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import server_runtime

    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    media_processing.reprocess_media(vault, binary, language="et")
    # The supervisor requeues the request but starts no media child; the test runs the child itself.
    monkeypatch.setattr(media_worker.MediaWorker, "_launch_child", lambda _self: None)
    monkeypatch.setattr(media_worker, "_probe_writer_authority", lambda: None)
    started = None
    try:
        monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
        assert server_runtime._start_media_worker(vault) is None
        (paused,) = media_jobs.status(vault)["jobs"]

        monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION")
        started = server_runtime._start_media_worker(vault)
        assert started is not None
        deadline = time.monotonic() + 10
        while media_jobs.MediaJobStore(vault).runtime_blocked_jobs():
            assert time.monotonic() < deadline, "the supervisor did not requeue the paused request"
            time.sleep(0.02)
        (resumed,) = media_jobs.status(vault)["jobs"]
    finally:
        if started is not None:
            started.stop()
        media_processing.set_media_runtime_available(vault)

    # A retry leaves a reprocess alone, and the start requeues it with its request, so the
    # paused request says to restart and nothing more.
    assert paused["state"] == media_jobs.BLOCKED and paused["retryable"] is False
    assert paused["next_action"].endswith("restart the service")
    assert "retry" not in paused["next_action"] and "reprocess" not in paused["next_action"]
    assert resumed["state"] == media_jobs.PENDING
    _run_to_idle(vault, worker)
    assert engine.languages == [None, "et"]
    assert RIGHT in sidecar.read_text(encoding="utf-8")


def test_a_failed_reprocess_does_not_starve_the_retry_pass(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Engine(monkeypatch)
    binary, sidecar, worker = _completed(vault, "rec.mp3")
    engine.fail_with = extract.UnsupportedLanguage("xx", ["en", "et"])
    media_processing.reprocess_media(vault, binary, language="xx")
    _run_to_idle(vault, worker)
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.FAILED

    assert media_jobs.MediaJobStore(vault).retryable_jobs() == []


_DIARIZER = """
import json, os, sys
if os.environ.get("DIARIZER_FAILS"):
    sys.exit("diarizer worker failed: RuntimeError: cuDNN error: CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH")
with open(sys.argv[2], "w", encoding="utf-8") as out:
    json.dump({"turns": [{"start": 0.0, "end": 1.0, "label": "SPEAKER_00"}, {"start": 1.0, "end": 2.0, "label": "SPEAKER_01"}]}, out)
"""


def test_a_reprocess_whose_diarizer_fails_keeps_the_labelled_transcript_and_says_why(
    vault, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # The real extraction and sidecar launch; only the speech model and the sidecar's script are stand-ins.
    heard = [SimpleNamespace(text="hello there", start=0.0, end=1.0), SimpleNamespace(text="general kenobi", start=1.0, end=2.0)]

    class _Transcriber:
        def transcribe(self, path, **_options):
            return iter(heard), "faster-whisper:test"

    monkeypatch.setattr(extract, "get_transcriber", lambda: _Transcriber())
    diarizer = tmp_path / "diarizer.py"
    diarizer.write_text(_DIARIZER, encoding="utf-8")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setattr(extract, "_diarizer_worker_script", lambda: diarizer)
    monkeypatch.setenv("EVERMATTER_DIARIZE_TIMEOUT", "30")
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    binary, sidecar, worker = _completed(vault, "talk.mp3")
    labelled = sidecar.read_bytes()
    assert "[Speaker B]: general kenobi" in labelled.decode("utf-8")

    monkeypatch.setenv("DIARIZER_FAILS", "1")
    commands.op_process_media(vault, path=binary.relative_to(vault).as_posix(), operation="reprocess", diarize=True)
    _run_to_idle(vault, worker)

    assert sidecar.read_bytes() == labelled
    assert not list(sidecar.parent.glob("*.prior-*.md"))
    (job,) = media_jobs.status(vault)["jobs"]
    assert job["state"] == media_jobs.FAILED and job["retryable"] is False
    assert "CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH" in job["error"]
    assert job["next_action"] == media_jobs.LABELS_KEPT_ACTION
