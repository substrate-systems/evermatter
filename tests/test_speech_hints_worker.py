"""A claimed speech job resolves its hint terms from its sidecar and the published catalogue.

The jobs, sidecars, published catalogue, worker and the faster-whisper wrapper are real; the speech model is a stand-in
that reads each token of a term as one byte. Cases read what the claim resolved, what the decode was handed and what the
sidecar recorded.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    commands,
    extract,
    find,
    media_jobs,
    media_processing,
    media_worker,
    preserve,
    prior_extraction,
    source_coverage,
    speech_hints,
    speech_hints_catalogue,
)
from evermatter.epistemic_graph import EpistemicGraphIndex
from evermatter.vault import parse_frontmatter

WHY = "testing speech hints"


def _switch_layers(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, **switches: bool
) -> None:
    """Set `speech.hints.layers` in the shipped hints policy as the evaluation writes it."""
    from evermatter import media_models

    shipped = media_models.model_spec

    def patched(kind: str) -> dict:
        spec = shipped(kind)
        if kind == "speech":
            layers = {**spec["hints"].get("layers", {}), **switches}
            spec = {**spec, "hints": {**spec["hints"], "layers": layers}}
        return spec

    monkeypatch.setattr(media_models, "model_spec", patched)
    speech_hints.hints_policy.cache_clear()  # the policy is read once per process
    request.addfinalizer(speech_hints.hints_policy.cache_clear)


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A speech model that returns one line for any recording."""
    monkeypatch.setattr(
        extract,
        "extract_text",
        lambda path, *, media_type, **_options: extract.ExtractResult(
            text="[0:00] One voice.", media_type=media_type, engine="stand-in+timed"
        ),
    )


def _recording(vault: Path, name: str, *, scope: str = "Rental", hints: list[str] | None = None) -> Path:
    """A preserved recording with a queued job; returns its binary."""
    held = preserve.preserve_bytes(
        vault, scope=scope, category="audio", filename=name, data=b"stand-in recording bytes"
    )
    options = {} if hints is None else {"hints": hints}
    commands.op_process_media(vault, path=held.path, operation="process", **options)
    return vault / held.path


def _vocabulary(vault: Path, title: str, term: str, *, match: dict | None = None) -> None:
    declaration = {"term": "term", **({"match": match} if match else {})}
    commands.op_record_memory(
        vault, "append", collection=title, item={"term": term}, why=WHY,
        new_collection={"natural_key": ["term"], "speech_hints": declaration},
    )


def _publish(vault: Path) -> None:
    """What the serving process does after a vault change."""
    speech_hints_catalogue.publish(vault, speech_hints_catalogue.build(vault))


def _claim(vault: Path) -> tuple[media_worker.MediaWorker, object, str]:
    job = media_jobs.MediaJobStore(vault).claim_next()
    assert job is not None, "no job was queued"
    return media_worker.MediaWorker(vault, execution_mode="inline"), job, job.sidecar_path.read_text(encoding="utf-8")


def _resolved(vault: Path) -> speech_hints_catalogue.ResolvedHints:
    worker, job, content = _claim(vault)
    resolved = worker._resolve_speech_hints(job, content)  # noqa: SLF001 - the claim's resolution, which engines read next
    assert resolved is not None
    return resolved


def test_a_claimed_job_ranks_its_own_terms_then_matching_then_unscoped_vocabularies_and_skips_other_channels(
    vault: Path,
) -> None:
    _vocabulary(vault, "Rental names", "Jarn", match={"tags": ["rental"]})
    _vocabulary(vault, "Studio names", "Elsewhere", match={"tags": ["studio"]})
    _vocabulary(vault, "Every recording", "Kestrel")
    _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)

    resolved = _resolved(vault)

    assert [(term.term, term.source) for term in resolved.terms] == [
        ("Vantor", "recording"), ("Jarn", "vocabulary_scoped"), ("Kestrel", "vocabulary_unscoped"),
    ]
    assert resolved.state == "ok"


def test_a_term_added_while_jobs_wait_reaches_the_jobs_claimed_after_the_write(vault: Path) -> None:
    _vocabulary(vault, "Every recording", "Kestrel")
    _recording(vault, "first.mp3")
    _recording(vault, "second.mp3")
    _publish(vault)
    before = _resolved(vault)

    commands.op_record_memory(
        vault, "append", collection="Every recording", item={"term": "Mu 630"}, why=WHY
    )
    _publish(vault)
    after = _resolved(vault)

    assert before.strings == ("Kestrel",)
    assert after.strings == ("Mu 630", "Kestrel")


def test_a_reprocess_without_hints_decodes_with_the_terms_the_recording_declared(
    vault: Path, engine: None
) -> None:
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    worker, job, _content = _claim(vault)
    worker._process(job)  # noqa: SLF001 - one claimed job, as the loop runs it
    media_jobs.MediaJobStore(vault).complete(job)

    commands.op_process_media(vault, path=binary.relative_to(vault).as_posix(), operation="reprocess")

    resolved = _resolved(vault)
    assert [(term.term, term.source) for term in resolved.terms] == [("Vantor", "recording")]


def test_new_bytes_keep_the_declared_terms(vault: Path) -> None:
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    media_jobs.MediaJobStore(vault).claim_next()  # the first job is claimed and left unfinished

    binary.write_bytes(b"the same call, re-exported")
    media_processing.reconcile_media(vault, binary)

    sidecar = binary.with_name(binary.name + ".md")
    assert preserve.speech_hints_pin(sidecar.read_text(encoding="utf-8")) == ["Vantor"]


@pytest.mark.parametrize(
    "published",
    [b"not a catalogue", json.dumps({"format": 1, "digest": "d", "vocabularies": [3], "entities": []}).encode()],
    ids=["unparsable-file", "catalogue-that-cannot-be-ranked"],
)
def test_an_unreadable_catalogue_leaves_the_recording_terms_and_does_not_stop_the_transcript(
    vault: Path, engine: None, published: bytes
) -> None:
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    speech_hints_catalogue.snapshot_path(vault).parent.mkdir(parents=True, exist_ok=True)
    speech_hints_catalogue.snapshot_path(vault).write_bytes(published)
    worker, job, content = _claim(vault)

    resolved = worker._resolve_speech_hints(job, content)  # noqa: SLF001 - the claim's resolution
    worker._process(job)  # noqa: SLF001 - one claimed job, as the loop runs it

    assert resolved is not None and resolved.state == "vocabulary_unreadable"
    assert resolved.strings == ("Vantor",)
    sidecar = binary.with_name(binary.name + ".md")
    assert "One voice." in preserve.extracted_text(sidecar.read_text(encoding="utf-8"))


class _Model:
    """A faster-whisper stand-in whose tokenizer reads each byte of a hint as one token."""

    supported_languages = ("en",)
    model = SimpleNamespace(device="cpu")
    feature_extractor = SimpleNamespace(chunk_length=30, nb_max_frames=3000, time_per_frame=0.01)
    hf_tokenizer = SimpleNamespace(
        encode=lambda text, add_special_tokens: SimpleNamespace(ids=list(text.encode()))
    )

    def transcribe(self, audio, **options):
        segment = SimpleNamespace(text="One voice.", start=0.0, end=1.0)
        info = SimpleNamespace(language="en", language_probability=0.9, duration=1.0, duration_after_vad=1.0)
        return iter([segment]), info


@pytest.fixture
def whisper(monkeypatch: pytest.MonkeyPatch, batched_calls: list) -> list:
    """The real faster-whisper wrapper over a stand-in model; returns the decodes it was given: (model, audio, options)."""
    monkeypatch.setenv("EVERMATTER_ASR_BACKEND", "faster-whisper")
    monkeypatch.setattr(extract, "_decode_audio_float32", lambda *_track: [0.0])
    monkeypatch.setattr(extract, "_get_whisper", _Model)
    return batched_calls


def _transcribed(vault: Path, binary: Path) -> dict:
    """Run the claimed job and return the sidecar's front matter."""
    worker, job, _content = _claim(vault)
    worker._process(job)  # noqa: SLF001 - one claimed job, as the loop runs it
    media_jobs.MediaJobStore(vault).complete(job)
    return parse_frontmatter(binary.with_name(binary.name + ".md").read_text(encoding="utf-8"))[0]


def test_the_terms_that_fit_reach_the_decode_and_the_sidecar_records_them_with_the_dropped_count(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 12)  # " Vantor" is 7 tokens, with a second term 21
    _vocabulary(vault, "Every recording", "Kestrel Labs")
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)

    facts = _transcribed(vault, binary)

    assert whisper[0][2]["hotwords"] == "Vantor"
    assert facts["asr_hints_state"] == "applied"
    assert facts["asr_hints"] == [{"term": "Vantor", "source": "recording"}]
    assert facts["asr_hints_dropped"] == 1
    assert "asr_hints_withheld" not in facts
    assert facts["asr_hints_vocabulary"]


# --- the per-layer switches: an off layer feeds no terms and the sidecar records it --------------------------------


def _entity(vault: Path, name: str) -> str:
    page = vault / "Knowledge Base" / "Entities" / "People" / f"{name}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"---\ntype: entity\nentity_type: person\n---\n\n# {name}\n", encoding="utf-8")
    return page.relative_to(vault).as_posix()


def _note(vault: Path, source_rel: str, entity_rel: str) -> None:
    page = vault / "Knowledge Base" / "Notes" / "compiled.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: research-note\nstatus: active\ncreated: 2026-11-20\nupdated: 2026-11-20\n"
        f'sources:\n  - "[[{source_rel.removesuffix(".md")}]]"\n---\n\n# Compiled\n\n'
        f"Mentions [[{entity_rel.removesuffix('.md')}]].\n",
        encoding="utf-8",
    )


def _preserved(vault: Path, name: str) -> str:
    held = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename=name, data=b"stand-in recording bytes"
    )
    assert held.sidecar_path is not None
    return held.sidecar_path


def test_an_unscoped_vocabulary_layer_switched_off_feeds_no_terms_and_the_sidecar_says_so(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 30)
    _vocabulary(vault, "Every recording", "Kestrel")
    _vocabulary(vault, "Rental names", "Jarn", match={"tags": ["rental"]})
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)
    _switch_layers(monkeypatch, request, vocabulary_unscoped=False, channel=True)

    facts = _transcribed(vault, binary)

    assert whisper[0][2]["hotwords"] == "Vantor, Jarn"
    assert [(term["term"], term["source"]) for term in facts["asr_hints"]] == [
        ("Vantor", "recording"), ("Jarn", "vocabulary_scoped"),
    ]
    assert facts["asr_hints_layers_off"] == ["vocabulary_unscoped"]


def test_a_scoped_vocabulary_layer_switched_off_feeds_no_terms_and_the_sidecar_says_so(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 30)
    _vocabulary(vault, "Rental names", "Jarn", match={"tags": ["rental"]})
    _vocabulary(vault, "Every recording", "Kestrel")
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)
    _switch_layers(monkeypatch, request, vocabulary_scoped=False, channel=True)

    facts = _transcribed(vault, binary)

    assert whisper[0][2]["hotwords"] == "Vantor, Kestrel"
    assert [(term["term"], term["source"]) for term in facts["asr_hints"]] == [
        ("Vantor", "recording"), ("Kestrel", "vocabulary_unscoped"),
    ]
    assert facts["asr_hints_layers_off"] == ["vocabulary_scoped"]


def test_the_recording_layer_switched_off_drops_only_the_declared_terms(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 30)
    _vocabulary(vault, "Every recording", "Kestrel")
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)
    _switch_layers(monkeypatch, request, recording=False, channel=True)

    facts = _transcribed(vault, binary)

    assert whisper[0][2]["hotwords"] == "Kestrel"
    assert [(term["term"], term["source"]) for term in facts["asr_hints"]] == [
        ("Kestrel", "vocabulary_unscoped")
    ]
    assert facts["asr_hints_layers_off"] == ["recording"]
    sidecar = binary.with_name(binary.name + ".md")
    assert preserve.speech_hints_pin(sidecar.read_text(encoding="utf-8")) == ["Vantor"]  # declaration kept


def test_the_channel_prior_switched_off_feeds_no_prior_names(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 30)
    entity_rel = _entity(vault, "Vantor Halden")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    binary = _recording(vault, "second.mp3", hints=["Vantor"])
    _publish(vault)
    _switch_layers(monkeypatch, request, channel=False)

    facts = _transcribed(vault, binary)

    assert whisper[0][2]["hotwords"] == "Vantor"
    assert facts["asr_hints_layers_off"] == ["channel"]
    assert "asr_hints_withheld" not in facts  # the off layer's names are out, not withheld


def test_a_budget_of_zero_decodes_without_terms_and_records_disabled(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 0)
    binary = _recording(vault, "call.mp3", hints=["Vantor"])

    facts = _transcribed(vault, binary)

    assert "hotwords" not in whisper[0][2]
    assert facts["asr_hints_state"] == "disabled"
    assert "asr_hints" not in facts


def test_a_recording_with_no_applicable_term_decodes_as_before_and_records_none(vault: Path, whisper: list) -> None:
    binary = _recording(vault, "call.mp3")
    _publish(vault)  # a catalogue that holds nothing for this recording; an unpublished one reads as unreadable

    facts = _transcribed(vault, binary)

    assert "hotwords" not in whisper[0][2]
    assert facts["asr_hints_state"] == "none"
    assert "asr_hints" not in facts


def test_the_compile_proposal_lists_the_applied_terms_with_their_sources(
    vault: Path, whisper: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 12)
    _vocabulary(vault, "Every recording", "Kestrel Labs")
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _publish(vault)
    _transcribed(vault, binary)
    sidecar = binary.with_name(binary.name + ".md")

    described = source_coverage.describe(vault, find._CACHE.get(sidecar, vault))

    assert described["asr_hints"] == [{"term": "Vantor", "source": "recording"}]
    assert (described["asr_hints_state"], described["asr_hints_dropped"]) == ("applied", 1)


def test_a_reprocess_moves_the_hint_facts_of_the_old_extraction_to_its_prior_page(
    vault: Path, whisper: list
) -> None:
    binary = _recording(vault, "call.mp3", hints=["Vantor"])
    _transcribed(vault, binary)
    commands.op_process_media(
        vault, path=binary.relative_to(vault).as_posix(), operation="reprocess", hints=["Kestrel"]
    )

    live = _transcribed(vault, binary)

    sidecar = binary.with_name(binary.name + ".md")
    (link,) = prior_extraction.links_of(sidecar.read_text(encoding="utf-8"))
    prior = parse_frontmatter((vault / f"{link}.md").read_text(encoding="utf-8"))[0]
    assert prior["asr_hints"] == [{"term": "Vantor", "source": "recording"}]
    assert live["asr_hints"] == [{"term": "Kestrel", "source": "recording"}]
