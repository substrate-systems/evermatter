"""extract.py — media-type dispatch + soft-fail (engines themselves aren't run here)."""

from __future__ import annotations

import codecs
import json
import logging
import random
import sys
import types
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest
from _identity_pdf import make_pdf

from evermatter import (
    asr_runtime,
    extract,
    speaker_attribution,
    state_paths,
    voice_embed,
    voice_profiles,
)


@pytest.fixture(autouse=True)
def decoded_audio(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """These tests name audio files that do not exist; the decoder returns canned samples."""
    samples = [0.0, 0.25, -0.25]
    monkeypatch.setattr(extract, "_decode_audio_float32", lambda _path: samples)
    return samples


@pytest.mark.parametrize(
    "name,expected",
    [
        ("rec.mp3", "audio"),
        ("rec.WAV", "audio"),
        ("clip.mp4", "video"),
        ("clip.mov", "video"),
        ("shot.png", "image"),
        ("scan.JPG", "image"),
        ("doc.pdf", "pdf"),
        ("report.docx", "docx"),
        ("sheet.xlsx", "xlsx"),
        ("deck.pptx", "pptx"),
        ("page.HTML", "html"),
        ("notes.txt", "text"),
        ("mail.eml", "email"),
        ("cal.ics", "calendar"),
        ("archive.zip", None),
        ("noext", None),
    ],
)
def test_media_type_for(name: str, expected: str | None) -> None:
    assert extract.media_type_for(name) == expected


def test_is_extractable() -> None:
    assert extract.is_extractable("a.mp4") is True
    assert extract.is_extractable("a.docx") is True
    assert extract.is_extractable("a.zip") is False


def test_extraction_enabled_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    assert extract.extraction_enabled() is False
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    assert extract.extraction_enabled() is True


def test_prewarm_loads_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setenv("EVERMATTER_ASR_PREWARM", "1")
    called: list[bool] = []

    class _FakeTranscriber:
        def prewarm(self) -> None:
            called.append(True)

    monkeypatch.setattr(extract, "get_transcriber", lambda: _FakeTranscriber())
    extract.prewarm()
    assert called == [True]  # warmed eagerly


def test_prewarm_soft_fails_when_engine_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setenv("EVERMATTER_ASR_PREWARM", "1")

    class _UnavailableTranscriber:
        def prewarm(self) -> None:
            raise extract.ExtractionUnavailable("faster-whisper not installed")

    monkeypatch.setattr(extract, "get_transcriber", lambda: _UnavailableTranscriber())
    extract.prewarm()  # must not raise — a lean box just stays lazy


def test_prewarm_skipped_when_extraction_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    called: list[bool] = []
    monkeypatch.setattr(extract, "_get_whisper", lambda: called.append(True))
    extract.prewarm()
    assert called == []  # disabled → never touches the model


def test_asr_prewarm_defaults_off_on_apple_silicon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_ASR_PREWARM", raising=False)
    monkeypatch.delenv("EVERMATTER_ENABLE_ASR_PREWARM", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_ASR_PREWARM", raising=False)
    monkeypatch.setattr(extract.sys, "platform", "darwin")
    monkeypatch.setattr(extract.platform, "machine", lambda: "arm64")

    assert extract.asr_prewarm_enabled() is False

    monkeypatch.setenv("EVERMATTER_ASR_PREWARM", "1")
    assert extract.asr_prewarm_enabled() is True



def test_extract_text_routes_by_media_type(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        extract, "_transcribe",
        lambda p, mt, vault_root=None: extract.ExtractResult("T", mt, "whisper"),
    )
    monkeypatch.setattr(extract, "_ocr_image", lambda p, scene_frame=False: extract.ExtractResult("O", "image", "tesseract"))
    monkeypatch.setattr(extract, "_extract_pdf", lambda p: extract.ExtractResult("P", "pdf", "pdfium"))
    monkeypatch.setattr(extract, "_extract_document", lambda p, mt: extract.ExtractResult("D", mt, "markitdown"))
    monkeypatch.setattr(extract, "_extract_textfile", lambda p: extract.ExtractResult("X", "text", "text"))
    monkeypatch.setattr(extract, "_extract_eml", lambda p: extract.ExtractResult("E", "email", "email"))
    monkeypatch.setattr(extract, "_extract_ics", lambda p: extract.ExtractResult("C", "calendar", "ics"))

    assert extract.extract_text("x.mp3").engine == "whisper"
    assert extract.extract_text("x.mp4").media_type == "video"
    assert extract.extract_text("x.png").engine == "tesseract"
    assert extract.extract_text("x.pdf").text == "P"
    assert extract.extract_text("x.docx").engine == "markitdown"
    assert extract.extract_text("x.xlsx").media_type == "xlsx"
    assert extract.extract_text("x.html").engine == "markitdown"
    assert extract.extract_text("x.txt").text == "X"
    assert extract.extract_text("x.eml").engine == "email"
    assert extract.extract_text("x.ics").media_type == "calendar"


@pytest.mark.parametrize(
    ("filename", "media_type"),
    [("recording.m4a", "audio"), ("recording.mp4", "video")],
)
def test_extract_text_explicit_timestamp_request_reaches_asr(
    filename: str,
    media_type: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, bool]] = []

    def _transcribe_spy(path, kind, vault_root=None, *, timestamps=False):
        seen.append((kind, timestamps))
        return extract.ExtractResult("[0:00] transcript", kind, "whisper+timed")

    monkeypatch.setattr(extract, "_transcribe", _transcribe_spy)

    result = extract.extract_text(filename, timestamps=True)

    assert result.media_type == media_type
    assert seen == [(media_type, True)]


def test_extract_text_default_does_not_request_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []

    def _transcribe_spy(path, kind, vault_root=None, *, timestamps=False):
        seen.append(timestamps)
        return extract.ExtractResult("legacy transcript", kind, "whisper")

    monkeypatch.setattr(extract, "_transcribe", _transcribe_spy)

    result = extract.extract_text("recording.m4a")

    assert result.text == "legacy transcript"
    assert seen == [False]


def test_extract_text_unknown_type_raises() -> None:
    with pytest.raises(extract.ExtractionUnavailable):
        extract.extract_text("x.zip")


def test_whisper_uses_asr_runtime_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict] = []

    class _Model:
        pass

    monkeypatch.setitem(sys.modules, "faster_whisper", type("FW", (), {"WhisperModel": lambda *a, **k: made.append(k) or _Model})())
    monkeypatch.setattr(
        asr_runtime,
        "select_asr_runtime",
        lambda: asr_runtime.ASRSelection("cuda", "float16", asr_runtime.ASRProbe(True, frozenset({"float16"}), frozenset({"int8"}), (12, 0))),
    )
    monkeypatch.setattr(extract, "_WHISPER", None)

    extract._get_whisper()

    assert made == [{"device": "cuda", "compute_type": "float16", "cpu_threads": 1, "num_workers": 1}]


def test_constructor_cuda_failure_is_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenModel:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("cuBLAS failed with status CUBLAS_STATUS_NOT_SUPPORTED")

    monkeypatch.setitem(sys.modules, "faster_whisper", type("FW", (), {"WhisperModel": _BrokenModel})())
    monkeypatch.setattr(
        asr_runtime,
        "select_asr_runtime",
        lambda: asr_runtime.ASRSelection("cuda", "float16", asr_runtime.ASRProbe(True, frozenset({"float16"}), frozenset({"int8"}), (12, 0))),
    )
    monkeypatch.setattr(extract, "_WHISPER", None)

    with pytest.raises(asr_runtime.ASRComputeRuntimeError):
        extract._get_whisper()


@pytest.mark.usefixtures("batched_calls")
def test_lazy_segment_cuda_failure_is_typed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _Model:
        feature_extractor = SimpleNamespace(chunk_length=30)

        def transcribe(self, _audio, **_options):
            def segments():
                raise RuntimeError("CUDA driver version is insufficient")
                yield None
            return segments(), None

    monkeypatch.setattr(extract, "_get_whisper", lambda: _Model())
    segments, _ = extract.FasterWhisperBackend().transcribe(tmp_path / "x.m4a")

    with pytest.raises(asr_runtime.ASRComputeRuntimeError):
        list(segments)


def test_extract_textfile_reads_utf8(tmp_path) -> None:
    f = tmp_path / "note.txt"
    f.write_text("plain text marker zylo", encoding="utf-8")
    r = extract._extract_textfile(f)
    assert r.media_type == "text" and r.engine == "text"
    assert "zylo" in r.text


@pytest.mark.parametrize(
    ("bom", "codec", "engine"),
    [
        (codecs.BOM_UTF16_LE, "utf-16-le", "text:utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16-be", "text:utf-16"),
        # The UTF-32 LE mark begins with the UTF-16 LE mark; reading it as UTF-16 garbles every character.
        (codecs.BOM_UTF32_LE, "utf-32-le", "text:utf-32"),
        (codecs.BOM_UTF8, "utf-8", "text:utf-8-sig"),
    ],
)
def test_extract_textfile_reads_the_codec_a_byte_order_mark_names(tmp_path, bom, codec, engine) -> None:
    f = tmp_path / "minutes.txt"
    f.write_bytes(bom + "Minutes\nReference code cobalt-kettle-15851 applies.\n".encode(codec))
    r = extract.extract_text(f)
    assert r.text == "Minutes\nReference code cobalt-kettle-15851 applies."
    assert r.engine == engine


@pytest.mark.parametrize(
    "body",
    [
        # The detector's own ranking reads this short French note as Mac Latin-2 ("cafť ťtait fermť").
        "Le café était fermé, alors nous sommes allés à la gare.",
        # The detector names Code Page 775 for this German note and lists Windows-1252 only in its group.
        "Der Bericht über die Prüfung wird nächste Woche veröffentlicht.",
    ],
)
def test_extract_textfile_decodes_latin1_accents(tmp_path, body) -> None:
    f = tmp_path / "notes.txt"
    f.write_bytes(f"{body}\n".encode("latin-1"))
    r = extract.extract_text(f)
    assert r.text == body
    assert r.engine == "text:cp1252"


def test_extract_textfile_decodes_a_shift_jis_file_longer_than_the_detection_window(tmp_path) -> None:
    # Each 55-byte line puts the 64 KiB mark inside a two-byte character, where a plain cut would
    # split it and the detector would refuse the right codec.
    text = "会議は明日の十時に始まります。資料を準備してください。\n" * 4000
    f = tmp_path / "minutes.txt"
    f.write_bytes(text.encode("shift_jis"))
    r = extract.extract_text(f)
    assert r.text == text.strip()
    assert r.engine == "text:cp932"


def test_extract_textfile_keeps_valid_characters_of_utf8_whose_last_character_is_cut_off(tmp_path) -> None:
    # A detector reads this French text as ISO-8859-10 with high confidence, which turns every valid
    # multi-byte character into two wrong ones; only the cut-off byte should become a replacement.
    data = ("La réunion de l'équipe a lieu à Genève.\n" * 20).encode() + "é".encode()[:1]
    f = tmp_path / "cut.txt"
    f.write_bytes(data)
    r = extract.extract_text(f)
    assert r.text == f.read_text(encoding="utf-8", errors="replace").strip()
    assert r.text.count("La réunion de l'équipe a lieu à Genève.") == 20 and r.engine == "text"


def test_extract_textfile_keeps_the_ascii_words_of_a_short_legacy_file(tmp_path) -> None:
    # Ten bytes are too few to tell encodings apart; a detector read this phrase as UTF-16 CJK.
    f = tmp_path / "label.txt"
    f.write_bytes("river café".encode("latin-1"))
    r = extract.extract_text(f)
    assert r.text.startswith("river caf") and r.engine == "text"


def test_extract_textfile_keeps_a_utf16_file_whose_last_character_is_cut_off(tmp_path) -> None:
    f = tmp_path / "cut.txt"
    f.write_bytes(codecs.BOM_UTF16_LE + "Réunion cobalt-kettle-15851".encode("utf-16-le") + b"R")
    r = extract.extract_text(f)
    assert r.text.startswith("Réunion cobalt-kettle-15851") and r.engine == "text:utf-16"


def test_extract_textfile_replaces_what_no_codec_explains_as_before(tmp_path) -> None:
    noise = random.Random(0).randbytes(2000)
    f = tmp_path / "noise.txt"
    f.write_bytes(noise)
    r = extract.extract_text(f)
    assert r.text == f.read_text(encoding="utf-8", errors="replace").strip()
    assert r.engine == "text"


def test_extract_ics_decodes_a_utf16_calendar(tmp_path) -> None:
    ics = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Réunion Appsignal 7731\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    f = tmp_path / "e.ics"
    f.write_bytes(codecs.BOM_UTF16_LE + ics.encode("utf-16-le"))
    assert "Réunion Appsignal 7731" in extract.extract_text(f).text


def test_extract_eml_pulls_headers_and_body(tmp_path) -> None:
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "Quokka invoice 7731"
    msg.set_content("body marker narwhal")
    p = tmp_path / "m.eml"
    p.write_bytes(msg.as_bytes())
    r = extract._extract_eml(p)
    assert "Quokka invoice 7731" in r.text  # subject header
    assert "narwhal" in r.text              # body
    assert r.media_type == "email"


def test_a_subtitle_file_reads_as_the_timed_lines_of_transcribed_speech(tmp_path) -> None:
    srt = tmp_path / "talk.srt"
    srt.write_bytes(
        b"1\r\n00:00:01,000 --> 00:00:02,500\r\n<font color=\"#ffff00\"><i>Welcome</i> to</font>\r\nthe garden\r\n\r\n"
        b"2\r\n01:02:03,000 --> 01:02:04,000\r\nWater the beans\r\n"
    )
    vtt = tmp_path / "talk.vtt"
    vtt.write_text(
        "WEBVTT\n\nNOTE a comment\n\n00:01.000 --> 00:02.000 align:start\n<v Ann>Salt &amp; pepper?</v> <v Bob>Yes</v>\n\n"
        # A caption that stays on screen is one line; another voice, or the same words later, is another.
        "00:02.000 --> 00:03.000\n<v Bob>Yes</v>\n\n00:03.000 --> 00:04.000\n<v Ann>Yes</v>\n\n"
        "00:09.000 --> 00:10.000\n<v Ann>Yes</v>\n\n00:11.000 --> 00:12.000\n<v Ann>Thanks</v> (bell)\n",
        encoding="utf-8",
    )

    assert extract.extract_text(srt).text == "[0:01] Welcome to the garden\n[1:02:03] Water the beans"
    read = extract.extract_text(vtt)
    assert read.text == (
        "[0:01] [Ann]: Salt & pepper?\n[0:01] [Bob]: Yes\n[0:03] [Ann]: Yes\n[0:09] [Ann]: Yes\n[0:11] [Ann]: Thanks\n[0:11] (bell)"
    )
    assert (read.media_type, read.engine) == ("subtitles", "subtitles")


@pytest.mark.parametrize(
    ("name", "body"),
    [
        # The reader refuses the first two and skips text in the others.
        ("notes.srt", "Just a page of notes\n\nwith no cues"),
        ("empty.vtt", "WEBVTT\n"),
        ("cut.srt", "1\n00:00:01,000 --> 00:00:02,000\nFirst words\n\n2\n00:00:03,000 --> 0"),
        ("bad.vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\nFirst words\n\n00:03.000 --> later\nLast words"),
        ("stray.vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\nFirst words\n\nLast words"),
    ],
)
def test_a_subtitle_file_with_an_unreadable_cue_keeps_all_its_text(tmp_path, name, body) -> None:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")

    read = extract.extract_text(path)

    assert (read.text, read.media_type, read.engine) == (body.strip(), "subtitles", "text")


def test_extract_eml_with_only_an_html_body_files_its_text_not_its_markup(tmp_path) -> None:
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "Tide table"
    msg.set_content("<html><body><h1>Tides</h1><p>Low at <b>06:10</b></p><script>tracker()</script></body></html>", subtype="html")
    p = tmp_path / "m.eml"
    p.write_bytes(msg.as_bytes())
    r = extract.extract_text(p)
    assert "Subject: Tide table" in r.text and "Low at 06:10" in r.text
    assert "<" not in r.text and "tracker" not in r.text  # the markup and the script are not text
    assert r.media_type == "email"


def test_extract_ics_pulls_vevent_fields(tmp_path) -> None:
    ics = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
        "SUMMARY:Appsignal Catchup 7731\r\n"
        "DTSTART:20260513T153000\r\n"
        "LOCATION:TLN-Roseni-3\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    f = tmp_path / "e.ics"
    f.write_text(ics, encoding="utf-8")
    r = extract._extract_ics(f)
    assert "Appsignal Catchup 7731" in r.text
    assert "TLN-Roseni-3" in r.text
    assert r.media_type == "calendar"


def test_unreadable_document_fails_as_the_file_not_as_a_missing_engine(tmp_path) -> None:
    # automatic-media-processing: an unreadable artifact fails with its own reason. Read as
    # a missing engine, it would block and requeue at every start once the engine exists.
    pytest.importorskip("markitdown")
    with pytest.raises(FileNotFoundError):
        extract._extract_document(tmp_path / "does-not-exist.docx", "docx")


# ---------------- optional: ASR speaker diarization (EVERMATTER_DIARIZE, default OFF) ----


class _FakeSeg:
    def __init__(self, text: str, start: float, end: float) -> None:
        self.text = text
        self.start = start
        self.end = end


class _FakeWhisper:
    def __init__(
        self, segs: list, *, info: object | None = None, supported=("en", "et"), device: str = "cpu"
    ) -> None:
        self._segs = segs
        self._info = info
        self.supported_languages = supported
        self.model = SimpleNamespace(device=device)  # where CTranslate2 reports that it runs
        self.feature_extractor = SimpleNamespace(chunk_length=30, nb_max_frames=3000, time_per_frame=0.01)
        self.calls: list[tuple[object, dict]] = []

    def transcribe(self, audio, **options):  # faster-whisper returns (segments_generator, info)
        self.calls.append((audio, options))
        return iter(self._segs), self._info


def test_diarize_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    assert extract._diarize_enabled() is False
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    assert extract._diarize_enabled() is True


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_plain_when_diarize_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "hello there general kenobi"
    assert r.speakers is None
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"


def test_a_gpu_decodes_in_batches_and_keeps_segment_timestamps(
    monkeypatch: pytest.MonkeyPatch, decoded_audio: list[float], batched_calls: list
) -> None:
    from evermatter import media_models

    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)
    info = SimpleNamespace(language="et", language_probability=0.91, duration=61.5, duration_after_vad=40.25)
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], info=info, device="cuda")
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    ((used, audio, options),) = batched_calls
    # The per-window default wraps the shared model in the recording hook; the copy decodes.
    assert used.model._real is model.model and audio is decoded_audio
    assert options == {
        "language": None, "multilingual": True, "batch_size": policy["batched"]["batch_size"],
        "compression_ratio_threshold": policy["options"]["compression_ratio_threshold"],
        **policy["batched"]["options"],
        # The speech cuts come from the policy and the model's window length, so the language check cuts alike.
        "vad_parameters": {**policy["batched"]["vad"], "max_speech_duration_s": 30},
    }
    assert options["without_timestamps"] is False  # the pipeline's own default gives one line per window
    assert result.text == "tere" and result.asr.policy == policy["revision"]
    assert result.asr.decoding == "batched"


@pytest.mark.parametrize(
    ("device", "failure"),
    [("cuda", RuntimeError("CUDA failed with error out of memory")), ("cpu", MemoryError())],
)
def test_a_device_too_small_for_the_batch_decodes_the_file_sequentially_and_records_it(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list, device: str, failure: Exception
) -> None:
    from evermatter import media_models

    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], device=device)
    model.batched_failure = failure
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    assert len(batched_calls) == 1  # the batched pipeline was tried first
    assert model.calls[0][1] == {"language": None, "multilingual": True, **policy["options"]}
    assert result.text == "tere" and result.asr.decoding == "sequential"


def test_a_cpu_run_decodes_in_batches_at_the_policy_cpu_batch_size(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list
) -> None:
    from evermatter import media_models

    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], device="cpu")
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    ((_used, _audio, options),) = batched_calls
    assert options["batch_size"] == policy["batched"]["cpu_batch_size"] > 0
    assert result.text == "tere" and result.asr.decoding == "batched"


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_the_multilingual_mode_reaches_the_engine_on_either_device_and_is_recorded(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list, device: str
) -> None:
    monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, "fi")  # the mode is a request, so it beats the default
    info = SimpleNamespace(language="et", language_probability=0.6, duration=30.0, duration_after_vad=20.0)
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], info=info, device=device)
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract.extract_text(Path("x.wav"), media_type="audio", multilingual=True)

    options = batched_calls[0][2]
    assert options["multilingual"] is True and options["language"] is None
    facts = result.asr
    # A declared mode pins the mode, not the language; detection still owns the source.
    assert (facts.language_mode, facts.language_source, facts.language) == ("multilingual", "detected", "et")
    assert facts.language_mode_requested == "multilingual"
    assert facts.language_requested is None and facts.language_probability == 0.6


def test_a_declared_hallucination_guard_travels_with_the_word_timestamps_it_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import copy

    from evermatter import media_models

    spec = copy.deepcopy(media_models.model_spec("speech"))
    spec["faster_whisper"]["options"]["hallucination_silence_threshold"] = 2.0
    spec["faster_whisper"]["batched"]["cpu_batch_size"] = 0  # the guard lives on the sequential path
    monkeypatch.setattr(media_models, "model_spec", lambda _name: spec)
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)])
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    extract._transcribe(Path("x.wav"), "audio")

    options = model.calls[0][1]
    assert options["hallucination_silence_threshold"] == 2.0 and options["word_timestamps"] is True


def test_an_engine_that_reads_one_language_per_file_refuses_the_multilingual_mode() -> None:
    backend = extract.MlxWhisperBackend()

    with pytest.raises(extract.MultilingualUnsupported):
        backend.transcribe(Path("x.wav"), multilingual=True)


def test_the_speech_policy_reaches_the_model_and_the_engine_decisions_are_recorded(
    monkeypatch: pytest.MonkeyPatch, decoded_audio: list[float], batched_calls: list
) -> None:
    from types import SimpleNamespace

    from evermatter import asr_facts, media_models

    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)
    info = SimpleNamespace(
        language="et", language_probability=0.91, duration=61.5, duration_after_vad=40.25
    )
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 1.0)], info=info)
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    ((_used, audio, options),) = batched_calls
    assert audio is decoded_audio
    assert options == {
        "language": None, "multilingual": True, "batch_size": policy["batched"]["cpu_batch_size"],
        "compression_ratio_threshold": policy["options"]["compression_ratio_threshold"],
        **policy["batched"]["options"],
        "vad_parameters": {**policy["batched"]["vad"], "max_speech_duration_s": 30},
    }
    assert options["vad_filter"] is True  # language is detected on speech, not on a quiet opening
    assert result.asr == asr_facts.AsrFacts(
        language="et", language_probability=0.91, language_source="detected", language_mode="multilingual",
        decoding="batched", speech_seconds=40.25, duration_seconds=61.5, policy=policy["revision"],
        languages={"et": 1.0}, language_seconds={"et": 1.0}, language_probability_seconds={"et": 0.91},
        language_spans=[{"language": "et", "start": 0.0, "end": 1.0}], language_spans_truncated=False,
        flags=[], flags_truncated=False,
        thresholds={
            **policy["detection"],
            "compression_ratio_threshold": policy["options"]["compression_ratio_threshold"],
        },
    )


@pytest.mark.parametrize(
    "requested,configured,forced,source",
    [
        ("et", "fi", "et", "requested"),
        (None, "fi", "fi", "configured"),
        (None, None, None, "detected"),
    ],
)
@pytest.mark.usefixtures("batched_calls")
def test_a_requested_language_beats_the_configured_one_and_both_beat_detection(
    monkeypatch: pytest.MonkeyPatch, requested, configured, forced, source
) -> None:
    from types import SimpleNamespace

    if configured:
        monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, configured)
    else:
        monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)
    info = SimpleNamespace(
        language=forced or "en", language_probability=1.0 if forced else 0.8,
        duration=3.0, duration_after_vad=2.0,
    )
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 1.0)], info=info, supported=("en", "et", "fi"))
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract.extract_text(Path("x.wav"), media_type="audio", language=requested)

    assert model.calls[0][1]["language"] == forced
    assert result.asr.language_source == source
    assert result.asr.language_requested == (forced if source == "requested" else None)
    # A language that was asked for was not measured, so it carries no probability.
    assert (result.asr.language_probability is None) == (source != "detected")


def test_a_language_the_model_does_not_publish_is_refused_not_replaced_by_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 1.0)], supported=("en", "et"))
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    with pytest.raises(extract.UnsupportedLanguage) as refused:
        extract._transcribe(Path("x.wav"), "audio", language="xx")

    assert refused.value.code == "xx" and refused.value.supported == ["en", "et"]
    assert model.calls == []


def test_pdf_text_names_each_page_including_a_page_read_by_ocr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("pypdfium2")
    pdf = make_pdf(
        tmp_path / "case.pdf", ["The first page holds enough text.", "", "The third page holds more text."]
    )
    monkeypatch.setattr(extract, "_ocr_pdf_page", lambda _page: "scanned words")

    result = extract._extract_pdf(pdf)

    assert result.text == (
        "[page 1]\nThe first page holds enough text.\n\n"
        "[page 2]\nscanned words\n\n"
        "[page 3]\nThe third page holds more text."
    )


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_labels_speakers_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    # Stub the raw diarization → two turns mapped to distinct speakers (no real model).
    monkeypatch.setattr(
        extract, "_run_diarization",
        lambda p: [(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")],
    )
    r = extract._transcribe(Path("x.wav"), "audio")
    assert "[Speaker A]: hello there" in r.text
    assert "[Speaker B]: general kenobi" in r.text
    assert r.engine.endswith("+diarized")
    assert r.speakers is not None
    assert [t["speaker"] for t in r.speakers] == ["Speaker A", "Speaker B"]
    assert r.speakers[0]["text"] == "hello there"


@pytest.mark.parametrize(("deployment_default", "requested"), [("1", False), ("0", True)])
@pytest.mark.usefixtures("batched_calls")
def test_speech_item_choice_overrides_deployment_diarization(
    monkeypatch: pytest.MonkeyPatch, deployment_default: str, requested: bool
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", deployment_default)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper([_FakeSeg("hello", 0.0, 1.0)]))
    monkeypatch.setattr(extract, "_run_diarization", lambda _path: [(0.0, 1.0, "SPEAKER_00")])

    result = extract.extract_text(Path("speech.wav"), timestamps=True, diarize=requested)

    assert result.text.startswith("[0:00]")
    assert ("Speaker A" in result.text) is requested


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_merges_consecutive_same_speaker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("part one", 0.0, 1.0), _FakeSeg("part two", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract, "_run_diarization",
        lambda p: [(0.0, 2.0, "SPEAKER_00")],  # one speaker the whole time
    )
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[Speaker A]: part one part two"
    assert len(r.speakers) == 1


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_soft_fails_to_plain_when_diarization_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("solo line", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    # Sidecar venv not provisioned → real _run_diarization runs its locate-then-spawn path,
    # finds no sidecar interpreter, and soft-fails to the plain transcript.
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "solo line"
    assert r.speakers is None
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"


# ---------------- optional: timed transcripts (EVERMATTER_SEMANTIC_SEGMENTS, default OFF) ----


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_gate_off_is_byte_identical_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "hello there general kenobi"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_timed_plain_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 5.0, 8.0), _FakeSeg("general kenobi", 3080.0, 3084.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[0:05] hello there\n[51:20] general kenobi"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"
    assert r.speakers is None


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_explicit_timestamps_override_environment_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("automatic transcript", 65.0, 67.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    result = extract._transcribe(Path("automatic.m4a"), "audio", timestamps=True)

    assert result.text == "[1:05] automatic transcript"
    assert result.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_diarization_records_anonymous_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("unknown participant", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract, "_run_diarization", lambda _path: [(0.0, 1.0, "SPEAKER_00")]
    )
    monkeypatch.setattr(extract, "_resolve_named_labels", lambda *_a, **_kw: None)

    result = extract._transcribe(Path("anonymous.m4a"), "audio", timestamps=True)

    assert result.text == "[0:00] [Speaker A]: unknown participant"
    assert result.speaker_verification == "anonymous"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_profile_label_is_only_used_when_resolver_returns_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("known participant", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract, "_run_diarization", lambda _path: [(0.0, 1.0, "SPEAKER_00")]
    )
    monkeypatch.setattr(
        extract,
        "_resolve_named_labels",
        lambda *_a, **_kw: {"SPEAKER_00": "Enrolled Speaker"},
    )

    result = extract._transcribe(Path("profile.m4a"), "audio", timestamps=True)

    assert result.text == "[0:00] [Enrolled Speaker]: known participant"
    assert result.speaker_verification == "profile-matched"


@pytest.mark.parametrize(
    ("label", "matched_profile", "verification"),
    [
        ("Speaker A", "Speaker A", "profile-matched"),
        ("Speaker 27", None, "anonymous"),
    ],
)
@pytest.mark.usefixtures("batched_calls")
def test_speaker_verification_uses_resolver_match_metadata_not_label_shape(
    label: str,
    matched_profile: str | None,
    verification: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("speaker line", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract, "_run_diarization", lambda _path: [(0.0, 1.0, "SPEAKER_00")]
    )
    monkeypatch.setattr(
        voice_profiles,
        "voice_profiles_path",
        lambda root: state_paths.vault_state_dir(root) / "profiles",
    )
    monkeypatch.setattr(
        voice_profiles,
        "load_profiles",
        lambda _path, **_kwargs: {"profile": object()},
    )
    monkeypatch.setattr(voice_embed, "embed_spans", lambda *_a, **_kw: object())
    monkeypatch.setattr(
        speaker_attribution,
        "attribute_clusters",
        lambda *_a, **_kw: {
            "SPEAKER_00": speaker_attribution.Attribution(label, 0.9, matched_profile)
        },
    )

    result = extract._transcribe(
        Path("metadata.m4a"), "audio", vault_root=tmp_path, timestamps=True
    )

    assert f"[{label}]: speaker line" in result.text
    assert result.speaker_verification == verification


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_accepts_legacy_two_tuple_diarization_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("legacy seam", 0.0, 1.0)]
    speakers = [{"speaker": "Speaker A", "start": 0.0, "end": 1.0, "text": "legacy seam"}]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract,
        "_diarize",
        lambda *_a, **_kw: ("[0:00] [Speaker A]: legacy seam", speakers),
    )

    result = extract._transcribe(Path("legacy.m4a"), "audio", timestamps=True)

    assert result.speaker_verification == "anonymous"


@pytest.mark.parametrize(("deployment_default", "requested"), [("1", None), ("0", True)])
@pytest.mark.usefixtures("batched_calls")
def test_transcribe_records_unavailable_when_requested_diarization_cannot_run(
    monkeypatch: pytest.MonkeyPatch, deployment_default: str, requested: bool | None,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.setenv("EVERMATTER_DIARIZE", deployment_default)
    segs = [_FakeSeg("plain fallback", 2.0, 3.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)

    result = extract.extract_text(Path("no-diarizer.m4a"), timestamps=True, diarize=requested)

    assert result.text == "[0:02] plain fallback"
    assert result.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"
    assert result.speaker_verification == "unavailable"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_timed_diarized_per_segment_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [
        _FakeSeg("part one", 0.0, 1.0),
        _FakeSeg("part two", 1.0, 2.0),
        _FakeSeg("reply", 2.0, 3.0),
    ]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(
        extract, "_run_diarization",
        lambda p: [(0.0, 2.0, "SPEAKER_00"), (2.0, 3.0, "SPEAKER_01")],
    )
    r = extract._transcribe(Path("x.wav"), "audio")
    # Per-segment timed lines with the label repeated — NOT merged turns.
    assert r.text.splitlines() == [
        "[0:00] [Speaker A]: part one",
        "[0:01] [Speaker A]: part two",
        "[0:02] [Speaker B]: reply",
    ]
    # Suffix order is load-bearing: _needs_rediarize matches endswith("+diarized").
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed+diarized"
    # The structured speakers list keeps the MERGED-turn shape (unchanged surface).
    assert [t["speaker"] for t in r.speakers] == ["Speaker A", "Speaker B"]
    assert r.speakers[0]["text"] == "part one part two"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_gate_off_diarized_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("part one", 0.0, 1.0), _FakeSeg("part two", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: [(0.0, 2.0, "SPEAKER_00")])
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[Speaker A]: part one part two"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+diarized"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_timed_survives_diarization_soft_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("solo line", 5.0, 6.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[0:05] solo line"  # timed plain, no speaker labels
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_timed_render_failure_falls_back_flat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    class _BoomSemanticSegments:
        @staticmethod
        def render_timed_lines(_segments):
            raise RuntimeError("boom")

    monkeypatch.setattr(
        extract, "_semantic_segments_module", lambda: _BoomSemanticSegments
    )
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "hello there"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"  # no lying +timed marker


@pytest.mark.usefixtures("batched_calls")
def test_explicit_timestamp_render_failure_does_not_return_untimed_transcript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("must stay timed", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    class _BoomSemanticSegments:
        @staticmethod
        def render_timed_lines(_segments):
            raise RuntimeError("renderer exploded")

    monkeypatch.setattr(extract, "_semantic_segments_module", lambda: _BoomSemanticSegments)

    with pytest.raises(
        extract.TimestampRenderingUnavailable, match="timed transcript rendering failed"
    ):
        extract._transcribe(Path("automatic.m4a"), "audio", timestamps=True)


@pytest.mark.usefixtures("batched_calls")
def test_explicit_timestamp_transcription_treats_silent_audio_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EVERMATTER_SEMANTIC_SEGMENTS", raising=False)
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper([]))

    result = extract._transcribe(Path("silent.m4a"), "audio", timestamps=True)

    assert result.text == "[0:00] (no speech detected)"
    assert result.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"


# ---------------- opt-in env-flag parse + diarization readiness diagnostics ----------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1", True), ("true", True), ("yes", True), ("on", True), ("anything", True),
        ("0", False), ("false", False), ("FALSE", False), ("no", False),
        ("off", False), ("Off", False), ("", False), ("  ", False),
    ],
)
def test_env_flag_truthy_parse(monkeypatch: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    # A bare presence check would read `EVERMATTER_DIARIZE=0` as opted IN — falsy values
    # must count as unset.
    monkeypatch.setenv("EVERMATTER_DIARIZE", value)
    assert extract._diarize_enabled() is expected


def _readiness_record(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    return next(r for r in caplog.records if "diarization readiness" in r.getMessage())


def test_readiness_healthy_logs_info_with_profiles(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setenv("HUGGINGFACE_TOKEN", "hf_secret_value_123")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setattr(
        voice_profiles,
        "load_profiles",
        lambda _path, **_kwargs: {"Fixture Speaker": object(), "Maria": object()},
    )
    monkeypatch.setattr(voice_embed, "installed", lambda: True)
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path)
    rec = _readiness_record(caplog)
    assert rec.levelno == logging.INFO
    msg = rec.getMessage()
    assert "enabled=True" in msg and "sidecar_venv=True" in msg and "hf_token=True" in msg
    assert "profiles=2" in msg and "Fixture Speaker" in msg and "Maria" in msg
    assert "hf_secret_value_123" not in caplog.text  # token presence only, never the value


def test_readiness_warns_when_voiceprints_are_enrolled_but_the_embedder_is_missing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    # A managed install without the `diarization` extra left every cluster anonymous with
    # nothing in the boot log: the worker named no speakers and no line said why.
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setenv("HUGGINGFACE_TOKEN", "x")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setattr(
        voice_profiles, "load_profiles", lambda _path, **_kwargs: {"Maria": object()}
    )
    monkeypatch.setattr(voice_embed, "installed", lambda: False)
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path)
    rec = _readiness_record(caplog)
    assert rec.levelno == logging.WARNING
    assert "voice_embedder=False" in rec.getMessage()
    assert "install the 'diarization' extra" in rec.getMessage()


def test_readiness_warns_when_enabled_but_venv_missing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setenv("HUGGINGFACE_TOKEN", "x")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path)
    assert _readiness_record(caplog).levelno == logging.WARNING


def test_readiness_disabled_logs_info(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    # A lean box with diarization off must not be nagged with warnings.
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path)
    rec = _readiness_record(caplog)
    assert rec.levelno == logging.INFO
    assert "enabled=False" in rec.getMessage()


def test_readiness_never_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")

    def _boom(p):
        raise RuntimeError("profile store exploded")

    monkeypatch.setattr(voice_profiles, "load_profiles", _boom)
    extract.log_diarization_readiness(tmp_path)  # must not raise (prewarm contract)


@pytest.mark.usefixtures("batched_calls")
def test_transcribe_soft_fails_when_diarize_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Spec: Soft-Fail Degradation — an exception ANYWHERE in the optional diarization
    # layer must degrade to the plain transcript, never break extraction. (A mid-run
    # source change once escaped via an unguarded import inside _diarize.)
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("solo line", 0.0, 1.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    def _boom(path, seg_list, vault_root=None):
        raise RuntimeError("import exploded mid-run")

    monkeypatch.setattr(extract, "_diarize", _boom)
    with caplog.at_level(logging.WARNING, logger="evermatter.extract"):
        r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "solo line"
    assert not r.engine.endswith("+diarized")
    assert r.speakers is None
    assert any("diarization failed" in rec.getMessage() for rec in caplog.records)


def test_resolve_named_labels_prefers_explicit_vault_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A caller-supplied vault_root must reach the profile store WITHOUT env resolution —
    # a CLI back-fill run with only --vault has no EVERMATTER_VAULT_PATH exported.
    from evermatter import vault as vault_module

    seen: list[Path] = []

    def _env_resolve_must_not_run():
        raise AssertionError("env vault resolution must not be consulted")

    monkeypatch.setattr(vault_module, "resolve_vault", _env_resolve_must_not_run)

    def _spy_path(root):
        seen.append(root)
        return state_paths.vault_state_dir(root) / ".voice_profiles.json"

    monkeypatch.setattr(voice_profiles, "voice_profiles_path", _spy_path)
    monkeypatch.setattr(voice_profiles, "load_profiles", lambda _path, **_kwargs: {})
    out = extract._resolve_named_labels(
        Path("x.wav"), [(0.0, 1.0, "SPEAKER_00")], vault_root=tmp_path
    )
    assert out is None  # no profiles → anonymous
    assert seen == [tmp_path]


_SAMPLES = Path(__file__).parent / "fixtures" / "media-samples"


@pytest.mark.parametrize(
    "name,library",
    [
        ("sample.epub", "markitdown"),
        ("sample.odt", "odfdo"),
        ("sample.ods", "odfdo"),
        ("sample.odp", "odfdo"),
        ("sample.rtf", "striprtf"),
    ],
)
def test_new_document_formats_extract_their_text(name: str, library: str) -> None:
    pytest.importorskip(library)
    phrase = json.loads((_SAMPLES / "expected.json").read_text(encoding="utf-8"))[name]

    result = extract.extract_text(_SAMPLES / name)

    assert phrase.casefold() in " ".join(result.text.split()).casefold()
    assert result.media_type == extract.media_type_for(name)


def test_ocr_reads_a_script_with_its_own_models_only() -> None:
    from evermatter.ocr_models import Model, passes_for

    def model(name: str, script: str) -> Model:
        return Model(name, script, name[:1].isupper(), name.endswith("_vert"))

    installed = (
        model("Latin", "Latin"), model("Japanese", "Han"), model("Japanese_vert", "Han"),
        model("HanS", "Han"), model("HanS_vert", "Han"), model("Hangul", "Hangul"),
        model("eng", "Latin"), model("est", "Latin"), model("jpn", "Han"), model("jpn_vert", "Han"),
    )

    assert passes_for(installed, "Latin") == [("Latin+eng+est", "3")]
    assert passes_for(installed, "Japanese") == [("Japanese+jpn", "3"), ("Japanese_vert+jpn_vert", "5")]
    # Kanji-only text that OSD calls Han is read with the Japanese packs, not Hangul.
    assert passes_for(installed, "Han") == [("HanS+jpn", "3"), ("HanS_vert+jpn_vert", "5")]


def test_a_memory_error_inside_markitdown_is_a_memory_stop(monkeypatch) -> None:
    # MarkItDown wraps a MemoryError under the child's data limit in its own exception.
    # Read as a corrupt file, an oversized document would fail for good instead of
    # counting towards "exceeds this deployment's processing budget".
    pytest.importorskip("markitdown")
    from markitdown.converters import HtmlConverter, PlainTextConverter

    def exhausted(*_args, **_kwargs):
        raise MemoryError

    # Both converters that accept HTML run out, as each does on an oversized page.
    monkeypatch.setattr(HtmlConverter, "convert", exhausted)
    monkeypatch.setattr(PlainTextConverter, "convert", exhausted)

    with pytest.raises(MemoryError):
        extract.extract_text(_SAMPLES / "sample.html")


def test_a_scanned_page_that_exhausts_memory_while_rendering_is_a_memory_stop(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdfium = pytest.importorskip("pypdfium2")
    pdf = make_pdf(tmp_path / "scan.pdf", ["A page with a text layer.", ""])
    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")

    def exhaust(_page, *_args, **_kwargs):
        raise MemoryError  # the raster's buffer does not fit the child's data limit

    monkeypatch.setattr(pdfium.PdfPage, "render", exhaust)

    with pytest.raises(MemoryError):
        extract.extract_text(pdf)


def test_a_scanned_page_that_tesseract_refuses_is_named_and_the_other_pages_are_kept(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import ocr_models

    pytest.importorskip("pypdfium2")
    pdf = make_pdf(tmp_path / "scan.pdf", ["A page with a text layer.", "", "Another page with text."])
    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")

    def refuse(_cmd: str, _image: Path, **_options):
        raise ocr_models.OcrFailed("Tesseract exited 1")

    monkeypatch.setattr(ocr_models, "read_image", refuse)

    result = extract.extract_text(pdf)

    assert result.text == "[page 1]\nA page with a text layer.\n\n[page 3]\nAnother page with text."
    assert result.warnings == ["OCR refused scanned page(s) 2; they are not in the text"]


def test_a_repaired_pdf_reads_a_page_object_whose_generation_is_not_zero(tmp_path: Path) -> None:
    # A file saved by incremental updates can hold page objects of a later generation.
    pytest.importorskip("pypdfium2")
    pytest.importorskip("pypdf")
    whole = make_pdf(tmp_path / "whole.pdf", ["The first page holds enough text."]).read_bytes()
    regenerated = whole.replace(b"\n4 0 obj", b"\n4 1 obj")
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(regenerated[: regenerated.index(b"\nxref\n")])

    result = extract.extract_text(cut)

    assert result.text == "[page 1]\nThe first page holds enough text."


def test_a_missing_ocr_engine_loses_only_the_scanned_pages_and_never_blocks_the_text_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pypdfium2")
    pdf = make_pdf(tmp_path / "case.pdf", ["A page with a text layer.", "", "Another page with text."])

    def no_tesseract(_page) -> str:
        raise extract.ExtractionUnavailable("Tesseract binary not found")

    monkeypatch.setattr(extract, "_ocr_pdf_page", no_tesseract)

    result = extract.extract_text(pdf)

    assert result.text == "[page 1]\nA page with a text layer.\n\n[page 3]\nAnother page with text."
    assert result.warnings == ["OCR is unavailable for scanned page(s) 2; they are not in the text"]


def test_a_pdf_with_no_text_layer_waits_when_no_ocr_engine_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pypdfium2")
    pdf = make_pdf(tmp_path / "scan.pdf", ["", ""])

    def no_tesseract(_page) -> str:
        raise extract.ExtractionUnavailable("Tesseract binary not found")

    monkeypatch.setattr(extract, "_ocr_pdf_page", no_tesseract)

    with pytest.raises(extract.ExtractionUnavailable):
        extract.extract_text(pdf)


def test_a_corrupt_pdf_is_a_failure_and_not_a_memory_stop(tmp_path) -> None:
    # A memory stop marks the file over budget; a damaged file must stay a failure of its own.
    pytest.importorskip("pypdfium2")
    (tmp_path / "minutes.pdf").write_bytes(b"not a pdf at all")

    with pytest.raises(Exception) as raised:
        extract.extract_text(tmp_path / "minutes.pdf")

    assert not isinstance(raised.value, MemoryError)


def test_a_pdf_cut_short_keeps_the_text_that_can_be_repaired_and_warns(tmp_path: Path) -> None:
    # PDFium cannot open a file with no trailer; pypdf rebuilds it, so the pages that survive are not lost.
    pytest.importorskip("pypdfium2")
    pytest.importorskip("pypdf")
    whole = make_pdf(tmp_path / "whole.pdf", ["The first page holds enough text.", "The second page holds enough text."])
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size * 6 // 10])

    result = extract.extract_text(cut)

    assert result.text.startswith("[page 1]\nThe first page holds enough text.")
    assert result.engine == "pypdf"
    assert result.warnings


def test_a_scanned_pdf_page_releases_its_raster_before_tesseract_starts(tmp_path, monkeypatch) -> None:
    # Tesseract runs under its own data limit beside the media child. A rendered A0 page
    # at 200 dpi is about 59 MB as gray; a child that keeps it during OCR holds two budgets.
    pdfium = pytest.importorskip("pypdfium2")
    import gc
    import weakref

    from evermatter import ocr_models

    pdf = make_pdf(tmp_path / "scan.pdf", [""])  # no text layer, as a scanned page has none
    rendered: list[weakref.ref] = []
    render = pdfium.PdfPage.render

    def render_page(page, *args, **kwargs):
        bitmap = render(page, *args, **kwargs)
        # The pixels live in the buffer, which a Pillow image of the page may still share
        # after the bitmap wrapper is gone, so the buffer is what must be released.
        rendered.append(weakref.ref(bitmap.buffer))
        return bitmap

    alive_when_tesseract_starts: list[int] = []

    def read_image(_cmd: str, image: Path, **_options) -> ocr_models.OcrReading:
        gc.collect()
        alive_when_tesseract_starts.append(sum(ref() is not None for ref in rendered))
        return ocr_models.OcrReading("harbour lantern was repaired", ())

    monkeypatch.setattr(pdfium.PdfPage, "render", render_page)
    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(ocr_models, "read_image", read_image)

    result = extract.extract_text(pdf)

    assert result.text == "[page 1]\nharbour lantern was repaired"
    assert alive_when_tesseract_starts == [0]


def test_a_scanned_pdf_page_reaches_tesseract_as_dark_text_on_white_at_the_ocr_resolution(
    tmp_path, monkeypatch
) -> None:
    # The neighbouring tests stub Tesseract and never open the image, so a blank or inverted raster would
    # read as an empty page, and that empty text would be stored as the page's extraction.
    pdfium = pytest.importorskip("pypdfium2")
    from PIL import Image

    from evermatter import ocr_models

    pdf = make_pdf(tmp_path / "page.pdf", ["A study of harbour lanterns."])
    seen: dict[str, object] = {}

    def read_image(_cmd: str, image: Path, **_options) -> ocr_models.OcrReading:
        with Image.open(image) as page:
            gray = page.convert("L")
            seen["size"] = gray.size
            seen["corner"] = gray.getpixel((2, 2))
            seen["darkest"] = gray.getextrema()[0]
        return ocr_models.OcrReading("harbour lantern", ())

    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(ocr_models, "read_image", read_image)

    document = pdfium.PdfDocument(pdf)
    try:
        assert extract._ocr_pdf_page(document[0]) == "harbour lantern"
    finally:
        document.close()

    assert seen["size"] == (1700, 2200)  # a 612 x 792 pt page at 200 dpi
    assert seen["corner"] == 255 and seen["darkest"] < 64


def test_dark_text_on_a_transparent_image_reaches_tesseract_dark_on_white(tmp_path, monkeypatch) -> None:
    PIL = pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    from evermatter import ocr_models

    source = Image.new("RGBA", (200, 60), (0, 0, 0, 0))
    ImageDraw.Draw(source).rectangle((20, 20, 60, 40), fill=(0, 0, 0, 255))
    source.save(tmp_path / "label.png")
    seen: dict[str, tuple[int, int, int]] = {}

    def read_image(_cmd: str, image: Path, **_options) -> ocr_models.OcrReading:
        with PIL.Image.open(image) as page:
            rgb = page.convert("RGB")
            seen["background"] = rgb.getpixel((150, 50))
            seen["text"] = rgb.getpixel((40, 30))
        return ocr_models.OcrReading("label", ())

    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(ocr_models, "read_image", read_image)

    extract.extract_text(tmp_path / "label.png")

    assert seen == {"background": (255, 255, 255), "text": (0, 0, 0)}


def test_a_phone_photo_stored_sideways_reaches_tesseract_upright(tmp_path, monkeypatch) -> None:
    # A phone stores a portrait shot as landscape pixels with EXIF orientation 6. Read as stored, the
    # text lies on its side and both OCR readers lose most of it.
    PIL = pytest.importorskip("PIL")
    from PIL import Image

    from evermatter import ocr_models

    stored = Image.new("RGB", (300, 100), (255, 255, 255))
    stored.paste((0, 0, 0), (0, 0, 30, 100))  # the top of the upright picture is the stored left edge
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to view
    stored.save(tmp_path / "receipt.jpg", exif=exif)
    seen: dict[str, object] = {}

    def read_image(_cmd: str, image: Path, **_options) -> ocr_models.OcrReading:
        with PIL.Image.open(image) as page:
            rgb = page.convert("RGB")
            seen["size"] = rgb.size
            seen["top"] = rgb.getpixel((50, 5))
            seen["bottom"] = rgb.getpixel((50, 295))
        return ocr_models.OcrReading("receipt", ())

    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")
    monkeypatch.setattr(ocr_models, "read_image", read_image)

    extract.extract_text(tmp_path / "receipt.jpg")

    assert seen["size"] == (100, 300)
    assert max(seen["top"]) < 64 and min(seen["bottom"]) > 192


_FAKE_TESSERACT = '''
import pathlib, sys
args = sys.argv[1:]
if args == ["--list-langs"]:
    print({listing!r})
    sys.exit(0)
if "--psm" in args and args[args.index("--psm") + 1] == "0":
    sys.exit(1)  # OSD is not expected when the inventory is unreadable
base = pathlib.Path(args[1])
tab, newline = chr(9), chr(10)
base.with_suffix(".txt").write_text("harbour lantern was repaired" + newline)
rows = (("level", "conf", "text"), ("5", "91", "harbour"), ("5", "90", "lantern"))
base.with_suffix(".tsv").write_text(newline.join(tab.join(row) for row in rows) + newline)
'''


def _fake_tesseract(tmp_path: Path, listing: str) -> str:
    script = tmp_path / "tesseract"
    script.write_text(f"#!{sys.executable}\n" + _FAKE_TESSERACT.format(listing=listing))
    script.chmod(0o755)
    return str(script)


@pytest.mark.skipif(sys.platform == "win32", reason="the fake Tesseract is a POSIX script")
def test_tesseract_4_without_a_tessdata_path_still_reads_the_image(tmp_path) -> None:
    # Tesseract 4.1 (Ubuntu 22.04) lists its languages without their directory. Taken
    # as "OCR unavailable", every image would block with install wording forever.
    from evermatter import ocr_models

    tesseract = _fake_tesseract(tmp_path, "List of available languages (2):\neng\nosd")
    image = tmp_path / "page.png"
    image.write_bytes(b"png")

    assert ocr_models.read_image(tesseract, image).text == "harbour lantern was repaired"


def _traineddata(path: Path, script: str) -> None:
    """A minimal traineddata: an LSTM entry and an LSTM unicharset in `script`."""
    import struct

    unicharset = f"3\nNULL 0 Common 0\na 3 {script} 1\nb 3 {script} 2\n".encode()
    header = 4 + 22 * 8
    offsets = [-1] * 22
    offsets[17] = header
    offsets[21] = header + 4
    path.write_bytes(struct.pack("<i", 22) + struct.pack("<22q", *offsets) + b"lstm" + unicharset)


_RECORDING_TESSERACT = r'''
import pathlib, sys
args = sys.argv[1:]
if args == ["--list-langs"]:
    print({listing!r})
    sys.exit(0)
with open({calls!r}, "a") as calls:
    calls.write(" ".join(args[2:]) + chr(10))
base = pathlib.Path(args[1])
base.with_suffix(".txt").write_text("harbour" + chr(10))
base.with_suffix(".tsv").write_text("level" + chr(9) + "conf" + chr(9) + "text" + chr(10) + "5" + chr(9) + "91" + chr(9) + "harbour" + chr(10))
'''


def _always_read_install(tmp_path: Path, monkeypatch) -> tuple[str, Path]:
    """A distribution-style tessdata (script models under `script/`), and a Tesseract that records each read."""
    tessdata = tmp_path / "tessdata"
    (tessdata / "script").mkdir(parents=True)
    names = (("eng", "Latin"), ("est", "Latin"), ("script/Latin", "Latin"), ("Arabic", "Arabic"), ("Japanese_vert", "Han"))
    for name, script in names:
        _traineddata(tessdata / f"{name}.traineddata", script)
    calls = tmp_path / "calls"
    listing = f'List of available languages in "{tessdata}/" (5):\n' + "\n".join(name for name, _ in names)
    script = tmp_path / "tesseract"
    script.write_text(f"#!{sys.executable}\n" + _RECORDING_TESSERACT.format(listing=listing, calls=str(calls)))
    script.chmod(0o755)
    monkeypatch.setenv("EVERMATTER_OCR_INVENTORY", str(tmp_path / "inventory.json"))
    monkeypatch.setenv("EVERMATTER_OCR_ALWAYS_LANGS", "eng+Latin+Arabic+Japanese_vert+Thai")
    return str(script), calls


@pytest.mark.skipif(sys.platform == "win32", reason="the fake Tesseract is a POSIX script")
def test_an_always_read_list_reads_each_image_once_with_its_installed_horizontal_models(tmp_path, monkeypatch) -> None:
    # Script detection misroutes photographed pages; a configured list replaces it with one
    # combined pass. A vertical model in that pass would misread the page, a listed model that is
    # not installed would make Tesseract fail every image, and a script model installed by a
    # distribution package is named `script/<Name>`.
    from evermatter import ocr_models
    from evermatter.cloud_cell import CLOUD_MODE_ENV

    tesseract, calls = _always_read_install(tmp_path, monkeypatch)
    image = tmp_path / "page.png"
    image.write_bytes(b"png")

    assert ocr_models.read_image(tesseract, image).text == "harbour"
    [call] = calls.read_text().splitlines()  # one read, and no script detection before it
    assert call.startswith("-l eng+script/Latin+Arabic ")
    # A Cloud cell never reads with the list, even when its environment carries one.
    monkeypatch.setenv(CLOUD_MODE_ENV, "1")
    assert ocr_models.always_read(ocr_models.installed_models(tesseract)).reading == ()


@pytest.mark.skipif(sys.platform == "win32", reason="the fake Tesseract is a POSIX script")
def test_doctor_names_always_read_models_that_are_not_installed(tmp_path, monkeypatch) -> None:
    # OCR skips a listed model that is missing and keeps working, so doctor is where the
    # owner learns that pictures are read with less than they configured.
    from evermatter import doctor, extract

    tesseract, _ = _always_read_install(tmp_path, monkeypatch)
    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: tesseract)

    check = doctor._check_ocr_always_langs()

    assert check.status == "warn"
    assert "Thai" in check.message and "Thai.traineddata" in check.remediation
    assert str(tmp_path / "tessdata") in check.remediation
    # An installed pack the list leaves out stops reading; the owner sees that here too.
    assert "est" in check.details["unlisted"]

    # A list no model of which can read is ignored, and doctor must not report a combined pass.
    monkeypatch.setenv("EVERMATTER_OCR_ALWAYS_LANGS", "Japanese_vert")
    ignored = doctor._check_ocr_always_langs()
    assert ignored.status == "warn" and "routes each picture by its script" in ignored.message


@pytest.mark.skipif(sys.platform == "win32", reason="the fake Tesseract is a POSIX script")
def test_a_fresh_process_reads_the_ocr_inventory_from_its_cache(tmp_path) -> None:
    # Every media child is fresh; re-reading each pack (hundreds of MB) per job is what
    # the inventory cache avoids, while a changed pack set must still be seen.
    import os
    import subprocess

    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    _traineddata(tessdata / "eng.traineddata", "Latin")
    env = {**os.environ, "EVERMATTER_OCR_INVENTORY": str(tmp_path / "inventory.json")}
    probe = "import sys; from evermatter import ocr_models; print([(m.name, m.script) for m in ocr_models.installed_models(sys.argv[1])])"

    def fresh_inventory(listing: str) -> str:
        tesseract = _fake_tesseract(tmp_path, listing)
        result = subprocess.run(
            [sys.executable, "-c", probe, tesseract], env=env, capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    listing = f'List of available languages in "{tessdata}/" (1):\neng'
    assert fresh_inventory(listing) == "[('eng', 'Latin')]"
    # Same name, size and mtime: a fresh process trusts the cache and reads no pack.
    stat = (tessdata / "eng.traineddata").stat()
    (tessdata / "eng.traineddata").write_bytes(b"\0" * stat.st_size)
    os.utime(tessdata / "eng.traineddata", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert fresh_inventory(listing) == "[('eng', 'Latin')]"
    # A pack added to the deployment changes the listing, so the inventory is read again.
    _traineddata(tessdata / "est.traineddata", "Latin")
    assert "('est', 'Latin')" in fresh_inventory(f'List of available languages in "{tessdata}/" (2):\neng\nest')


def test_the_per_window_hooks_call_sites_are_still_where_1_2_x_put_them() -> None:
    """Fails when the pinned faster-whisper moves the internals the hook wraps."""
    pytest.importorskip("faster_whisper")

    import inspect

    from faster_whisper.audio import pad_or_trim
    from faster_whisper.transcribe import BatchedInferencePipeline, WhisperModel

    # The batched path: one detect_language call per window, fed by the encoder
    # output the same forward call produced — the proxy both records and reorders it.
    batched = inspect.getsource(BatchedInferencePipeline.generate_segment_batched)
    assert "self.model.model.detect_language(encoder_output)" in batched
    # The library decodes each window in the first entry of its detection, which the switch rule reorders.
    assert "token_to_id(segment_langs[0][0])" in batched
    # The hook wraps `forward`: its signature and per-chunk offset/mel layout are the contract.
    assert str(inspect.signature(BatchedInferencePipeline.forward)) == (
        "(self, features, tokenizer, chunks_metadata, options)"
    )
    forward = inspect.getsource(BatchedInferencePipeline.forward)
    assert 'chunk_metadata["duration"]' in forward and 'chunk_metadata["offset"]' in forward
    # A segment's seek names its window: int(offset * frames_per_second).
    assert 'seek=int(' in forward and 'chunk_metadata["offset"] * self.model.frames_per_second' in forward
    # The generator pairs features[i] with chunks_metadata[i]; the tail resume slices by it.
    generator = inspect.getsource(BatchedInferencePipeline._batched_segments_generator)
    assert "features[i : i + batch_size]" in generator
    assert "chunks_metadata[i : i + batch_size]" in generator
    # The sequential path detects per window inside generate_segments, after
    # `encoder_output = self.encode(segment)`, and sets tokenizer.language from results[0][0].
    sequential = inspect.getsource(WhisperModel.generate_segments)
    assert "self.model.detect_language(encoder_output)" in sequential
    assert "results[0][0]" in sequential
    assert "tokenizer.language = tokenizer.tokenizer.token_to_id(language_token)" in sequential
    # The resume pads a window's own mel frames the library's way; window seconds come
    # from the feature extractor.
    model_source = inspect.getsource(WhisperModel)
    assert "self.frames_per_second" in model_source
    assert "time_per_frame" in model_source and "nb_max_frames" in model_source
    assert callable(pad_or_trim)


class _FakeView:
    """A ctranslate2 StorageView stand-in: a numpy array plus a device label and a move log."""

    def __init__(self, array, device: str = "cpu") -> None:
        self.array = array
        self.device = device
        self.to_device_calls: list[str] = []
        self.array_reads = 0

    @property
    def shape(self):
        return self.array.shape

    def __getitem__(self, key):
        return self.array[key]

    def __array__(self, dtype=None):
        self.array_reads += 1
        return self.array if dtype is None else self.array.astype(dtype)

    def to_device(self, device):
        label = device if isinstance(device, str) else getattr(device, "name", str(device))
        self.to_device_calls.append(str(label).lower())
        return _FakeView(self.array, str(label).lower())


def _fake_ctranslate2(monkeypatch: pytest.MonkeyPatch):
    """A `ctranslate2` module whose Device/StorageView keep the move log inspectable."""

    class _Device:
        cpu = "cpu"
        cuda = "cuda"

    class _StorageView:
        @staticmethod
        def from_array(array):
            return _FakeView(array, "cpu")

    module = types.ModuleType("ctranslate2")
    module.Device = _Device
    module.StorageView = _StorageView
    monkeypatch.setitem(sys.modules, "ctranslate2", module)
    return module


def test_detect_slices_reads_a_cuda_encoder_output_from_a_host_copy(monkeypatch) -> None:
    """StorageView.device reports the plain string 'cuda'; np.asarray on the device view

    yields a shape-() object array, whose `host.shape[1]` raised IndexError and failed
    every arm-P window on GPU. The host read must go through a moved copy.
    """
    import numpy as np

    _fake_ctranslate2(monkeypatch)
    detections = extract._WindowDetections({"slice_seconds": 10}, window_seconds=30.0, switch=True)
    encoder = _FakeView(np.ones((2, 300, 8), dtype=np.float32), "cuda")
    seen: list[_FakeView] = []

    def detect(view):
        seen.append(view)
        return [(("<|et|>", 0.9),)] * len(view.array)

    slices = detections._detect_slices(encoder, detect)

    # The host read came off a moved copy; the device view itself was never read as an array.
    assert encoder.array_reads == 0 and encoder.to_device_calls == ["cpu"]
    # The slice batch moved back to the model's device before detection.
    assert len(seen) == 1 and seen[0].device == "cuda"
    assert slices is not None and len(slices) == 2 and all(len(each) == 3 for each in slices)
    assert all(code == "et" for each in slices for code, _prob in each)


def test_detect_slices_keeps_cpu_views_on_the_host(monkeypatch) -> None:
    import numpy as np

    _fake_ctranslate2(monkeypatch)
    detections = extract._WindowDetections({"slice_seconds": 10}, window_seconds=30.0, switch=True)
    encoder = _FakeView(np.ones((1, 300, 8), dtype=np.float32), "cpu")

    def detect(view):
        assert view.device == "cpu" and view.to_device_calls == []
        return [(("<|en|>", 0.8),)] * len(view.array)

    slices = detections._detect_slices(encoder, detect)

    assert encoder.array_reads == 1 and encoder.to_device_calls == []
    assert slices == [(("en", 0.8), ("en", 0.8), ("en", 0.8))]


def test_a_window_after_the_first_gets_its_first_voice_activity_chunk() -> None:
    """faster-whisper 1.2.1 leaves that chunk out of `meta["segments"]`; the capture cannot read that list."""
    import numpy as np
    from faster_whisper.transcribe import collect_chunks

    rate = 16000
    clips = [
        {"start": 0 * rate, "end": 1 * rate},
        {"start": 2 * rate, "end": 3 * rate},
        {"start": 4 * rate, "end": 5 * rate},
        {"start": 6 * rate, "end": 7 * rate},
    ]
    _audio_chunks, metas = collect_chunks(np.zeros(8 * rate, dtype=np.float32), clips, max_duration=2.0)

    assert metas[1]["segments"] == [clips[3]]  # chunk 3 opened the window but the library left it out
    entries = extract._window_speech_chunks(clips, metas[1], rate)

    assert entries[0] == {
        "window_start": 0.0,
        "window_end": 1.0,
        "original_start": 4.0,
        "original_end": 5.0,
    }


def test_group_detection_reads_only_each_groups_frames_and_records_its_distribution(monkeypatch) -> None:
    import numpy as np

    _fake_ctranslate2(monkeypatch)
    detections = extract._WindowDetections({"group_min_seconds": 1.0}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    entries = [
        {"window_start": 0.0, "window_end": 0.5, "original_start": 10.0, "original_end": 10.5},
        {"window_start": 0.5, "window_end": 1.0, "original_start": 10.5, "original_end": 11.0},
        {"window_start": 1.0, "window_end": 1.5, "original_start": 12.0, "original_end": 12.5},
        {"window_start": 1.5, "window_end": 2.0, "original_start": 12.5, "original_end": 13.0},
    ]
    detections.window_chunks = [entries]
    encoder = _FakeView(np.arange(1500, dtype=np.float32).reshape(1, 1500, 1), "cpu")
    batches = []

    def detect(view):
        if view.array.shape[1] == 1500:
            return [[("<|en|>", 0.8), ("<|de|>", 0.2)]]
        batches.append(view.array.copy())
        return [
            [("<|de|>", 0.4), ("<|en|>", 0.3), ("<|fr|>", 0.2), ("<|et|>", 0.06), ("<|es|>", 0.04)],
            [("<|de|>", 0.6), ("<|en|>", 0.2), ("<|fr|>", 0.1), ("<|et|>", 0.06), ("<|es|>", 0.04)],
        ]

    detections.record(encoder, detect)

    assert len(batches) == 1
    assert batches[0].shape == (2, 50, 1)
    assert batches[0][0, :, 0].tolist() == list(range(50))
    assert batches[0][1, :, 0].tolist() == list(range(50, 100))
    groups = detections.items[0]["groups"]
    assert [group["start"] for group in groups] == [10.0, 12.0]
    assert [group["end"] for group in groups] == [11.0, 13.0]
    assert [group["speech_seconds"] for group in groups] == [1.0, 1.0]
    assert groups[0]["top5"] == [["de", 0.4], ["en", 0.3], ["fr", 0.2], ["et", 0.06], ["es", 0.04]]
    assert groups[1]["top5"][:2] == [["de", 0.6], ["en", 0.2]]
    assert [group["chosen_probability"] for group in groups] == [0.3, 0.2]


def test_a_window_with_no_detection_holds_the_language_the_rule_keeps() -> None:
    """An empty per-window dist reached the decoder as `()` and crashed it with

    IndexError; the held language decodes it instead, recorded as undetected.
    """
    detections = extract._WindowDetections({}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.previous = "et"
    shown = detections.record(object(), lambda _view: [[("<|et|>", 0.9)], ()])
    assert shown == [[("<|et|>", 0.9)], [("<|et|>", 0.0)]]
    assert detections.items[1]["language"] is None
    assert detections.items[1]["chosen"] == "et" and detections.items[1]["probability"] == 0.0
    assert len(detections.items) == 2  # one item per window keeps by_seek/main aligned


def test_an_undetected_first_window_has_no_language_to_decode_in() -> None:
    """No earlier window holds a language, and the code names none: the decode stops and says why."""
    detections = extract._WindowDetections({}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"

    with pytest.raises(extract.ExtractionUnavailable, match="no language"):
        detections.record(object(), lambda _view: [()])


def _batch(*windows: tuple[str, float]) -> list:
    """One `detect_language` result: like the model's, each window scores every code, top-1 first."""
    codes = sorted({code for code, _ in windows} | {"de", "en"})
    result = []
    for top, probability in windows:
        rest = (1.0 - probability) / (len(codes) - 1)
        result.append([(f"<|{top}|>", probability)] + [(f"<|{code}|>", rest) for code in codes if code != top])
    return result


def _chosen(detections) -> list[str]:
    return [item["chosen"] for item in detections.items]


def test_an_isolated_weak_flip_decodes_in_the_language_around_it() -> None:
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.previous = "de"

    shown = detections.record(object(), lambda _view: _batch(("de", 0.95), ("en", 0.6), ("de", 0.97)))

    assert _chosen(detections) == ["de", "de", "de"]
    assert shown[1][0][0] == "<|de|>"  # the library decodes the first entry
    assert detections.items[1]["overridden"] is True
    # The held window carries the probability of the language it decodes in, not of the rejected one.
    assert detections.items[1]["chosen_probability"] == pytest.approx(0.4)


def test_a_weak_change_is_taken_when_the_next_window_also_leaves_the_language_before_it() -> None:
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.previous = "de"

    detections.record(object(), lambda _view: _batch(("de", 0.95), ("hi", 0.6), ("ur", 0.7), ("hi", 0.8)))

    # The next window need not agree on the new code; it only must not return to "de".
    # Inside the new language, the isolated weak "ur" window is held like any other flip.
    assert _chosen(detections) == ["de", "hi", "hi", "hi"]


def test_the_recordings_last_window_holds_a_weak_change_but_takes_a_confident_one() -> None:
    for probability, expected in ((0.7, "de"), (0.8, "en")):
        detections = extract._WindowDetections(
            {"switch_probability": 0.9, "last_window_probability": 0.75}, window_seconds=30.0, switch=True
        )
        detections.phase = "chunk"
        detections.previous = "de"

        detections.record(object(), lambda _view, probability=probability: _batch(("de", 0.95), ("en", probability)))

        # With no look-ahead this is the recording's last window: no next window can confirm the change.
        assert _chosen(detections) == ["de", expected]


def test_a_resumed_tail_looks_ahead_to_the_main_window_after_its_own() -> None:
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.round, detections.parents, detections.ahead = 1, ["de", "de"], ["en", "de"]

    detections.record(object(), lambda _view: _batch(("en", 0.6), ("en", 0.6)))

    # The first tail's next main window is in "en", the second's returns to "de".
    assert _chosen(detections) == ["en", "de"]


def test_a_path_that_detects_each_window_alone_takes_every_window_s_own_language() -> None:
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=False)
    detections.phase = "chunk"
    detections.previous = "de"

    for window in (("de", 0.95), ("en", 0.6), ("de", 0.97)):
        detections.record(object(), lambda _view, window=window: _batch(window))

    assert _chosen(detections) == ["de", "en", "de"]


def test_a_weak_flip_at_a_batchs_last_window_is_held_like_a_flip_inside_it() -> None:
    """The decision must not change with the batch size: the batch's last window looks

    ahead to the next batch's first window, which the pipeline detects with this batch.
    """
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.previous = "de"
    detections.lookahead = [("<|de|>", 0.91)]  # the next batch's first window, detected with this one

    shown = detections.record(object(), lambda _view: _batch(("de", 0.95), ("en", 0.6)))

    assert _chosen(detections) == ["de", "de"]
    assert shown[1][0][0] == "<|de|>"
    assert detections.items[1]["following"] == "de"


def test_the_window_the_previous_batch_looked_ahead_is_detected_once(monkeypatch) -> None:
    """Its detection from the earlier call is reused as the batch's first result; the

    batch's own `detect_language` sees only the windows after it.
    """
    import numpy as np

    _fake_ctranslate2(monkeypatch)
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    detections.phase = "chunk"
    detections.previous = "de"
    detections.precomputed = _batch(("en", 0.95))[0]  # scored early, for the previous batch's last window
    seen: list[int] = []

    def detect(view):
        seen.append(view.array.shape[0])
        return _batch(("de", 0.9), ("de", 0.95), ("de", 0.92))

    detections.record(_FakeView(np.ones((4, 300, 8))), detect)

    assert seen == [3]  # the first window is not detected again
    assert _chosen(detections) == ["en", "de", "de", "de"]


class _FakeSpeechModel:
    """A WhisperModel stand-in for the per-window pipeline.

    `encode` hands the feature rows back as the encoder output, `.model` is the
    detection proxy over a canned real model, and `outputs` serves each `forward`
    call's decoded windows in order.
    """

    def __init__(self, detections, real, outputs):
        self.model = extract._RecordingModel(real, detections)
        self.feature_extractor = SimpleNamespace(time_per_frame=1.0, nb_max_frames=300)
        self.frames_per_second = 50
        self.outputs = deque(outputs)

    def encode(self, features):
        return features


class _FakePipelineBase:
    """The library's `forward` shape: detect over the batch's encoder output, then decode."""

    def __init__(self, model):
        self.model = model

    def forward(self, features, tokenizer, chunks_metadata, options):
        self.model.model.detect_language(self.model.encode(features))
        return self.model.outputs.popleft()


class _AttrSegment(dict):
    """A dict for the fake library pipeline that also carries tags as attributes."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def __setattr__(self, name, value):
        self[name] = value


def test_group_recording_does_not_change_segments_languages_or_flags(monkeypatch) -> None:
    import numpy as np

    _fake_ctranslate2(monkeypatch)

    def run(with_groups: bool):
        policy = {"group_min_seconds": 1.0} if with_groups else {}
        detections = extract._WindowDetections(policy, window_seconds=30.0, switch=True)
        group_calls = []

        def detect(view):
            if view.array.shape[1] == 1500:
                return [[("<|en|>", 0.8), ("<|de|>", 0.2)]]
            group_calls.append(view.array.copy())
            return [[("<|en|>", 0.7), ("<|de|>", 0.3)]]

        segment = _AttrSegment(text="words.", start=0.0, end=2.0, tokens=[1], compression_ratio=1.0)
        real = SimpleNamespace(detect_language=detect)
        model = _FakeSpeechModel(detections, real, [[[segment]]])
        model.feature_extractor = SimpleNamespace(time_per_frame=0.02, nb_max_frames=1500, sampling_rate=16000)
        encoder = _FakeView(np.arange(1500, dtype=np.float32).reshape(1, 1500, 1), "cpu")
        model.encode = lambda _features: encoder
        pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {})(model)
        options = SimpleNamespace(word_timestamps=False, clip_timestamps=[{"start": 0, "end": 32000}])
        outputs = pipeline.forward(
            np.zeros((1, 3, 1500), dtype=np.float32),
            SimpleNamespace(language_code="en"),
            [{"offset": 0.0, "duration": 2.0}],
            options,
        )
        tagged = list(extract._tag_segments(outputs[0], detections))
        facts = extract.AsrFacts(thresholds={"language_threshold": 0.5})
        extract.derive_language_facts(facts, tagged)
        shape = [
            (segment.start, segment.end, segment.text, segment.language, segment.detected_language, segment.language_probability)
            for segment in tagged
        ]
        return shape, facts.languages, facts.flags, bool(group_calls), detections.items[0]

    without = run(False)
    with_groups = run(True)

    assert without[:3] == with_groups[:3]
    assert without[3] is False and with_groups[3] is True
    assert with_groups[4]["groups"] and without[4]["groups"] is None
    assert without[0][0][3:] == ("en", "en", 0.8)
    assert with_groups[0][0][3:] == ("en", "en", 0.8)


def test_a_start_at_a_window_boundary_snaps_to_the_chunk_the_library_left_out_of_its_window(monkeypatch) -> None:
    """faster-whisper 1.2.1 leaves a later window's first VAD chunk out of `meta["segments"]`;
    the snap must still land on that chunk, not skip its speech to the one after."""
    import numpy as np
    from faster_whisper.transcribe import collect_chunks

    _fake_ctranslate2(monkeypatch)
    rate = 16000
    clips = [{"start": s * rate, "end": (s + 1) * rate} for s in (0, 2, 4, 6)]
    _audio, metas = collect_chunks(np.zeros(8 * rate, dtype=np.float32), clips, max_duration=2.0)
    detections = extract._WindowDetections({"start_snap_seconds": 0.1}, window_seconds=30.0, switch=True)
    real = SimpleNamespace(detect_language=lambda _encoded: [[("<|en|>", 0.9)]] * 2)
    segment = _AttrSegment(text="words.", start=2.98, end=6.5, tokens=[1], compression_ratio=1.0)
    model = _FakeSpeechModel(detections, real, [[[segment], []]])
    model.feature_extractor = SimpleNamespace(time_per_frame=0.02, nb_max_frames=1500, sampling_rate=rate)
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {})(model)
    outputs = pipeline.forward(
        np.zeros((2, 3, 1500), dtype=np.float32),
        SimpleNamespace(language_code="en"),
        metas,
        SimpleNamespace(word_timestamps=False, clip_timestamps=clips),
    )

    tagged = list(extract._tag_segments(outputs[0], detections))

    assert tagged[0].start == pytest.approx(4.0)


def test_a_flip_at_a_batchs_last_window_is_held_by_the_next_batchs_first(monkeypatch) -> None:
    """Two forwards of batch size 4: the first batch's last window flips weakly and is

    held by the second batch's first window, exactly as an in-batch flip is held; the
    flipped window's own batch reuses the detection it got as the look-ahead.
    """
    import numpy as np

    _fake_ctranslate2(monkeypatch)
    metas = [{"offset": float(30 * i), "duration": 30.0} for i in range(8)]
    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque(
        [
            [[("<|de|>", 0.91)]],  # the look-ahead: the next batch's first window
            _batch(("de", 0.95), ("en", 0.6), ("de", 0.9), ("de", 0.95)),
            _batch(("de", 0.9), ("de", 0.95), ("de", 0.9)),
        ]
    )
    seen: list[int] = []
    real = SimpleNamespace(
        detect_language=lambda encoder_output: seen.append(encoder_output.shape[0]) or calls.popleft()
    )
    model = _FakeSpeechModel(
        detections,
        real,
        [
            [[{"text": "esimene.", "end": 5.0}] for _ in range(4)],
            [[{"text": "teine.", "end": 5.0}] for _ in range(4)],
        ],
    )
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {})(model)
    tokenizer = SimpleNamespace(language_code="de")
    features = np.stack([np.full((3, 8), i, dtype=np.float32) for i in range(8)])

    pipeline.forward(features[0:4], tokenizer, metas[0:4], SimpleNamespace(word_timestamps=False))
    pipeline.forward(features[4:8], tokenizer, metas[4:8], SimpleNamespace(word_timestamps=False))

    # Without the cross-batch look-ahead the weak "en" window at index 1 would be taken.
    assert _chosen(detections) == ["de"] * 8
    # The next batch's first window was detected once: look-ahead (1), batch 1 (4), rest of batch 2 (3).
    assert seen == [1, 4, 3]


def test_a_held_window_whose_decode_repeats_decodes_again_in_its_top_language() -> None:
    """A held-back window can be a real switch: when its wrong-language decode repeats one

    line in `redecode_repeats` adjacent segments, it decodes once more in its top-1.
    """
    import numpy as np

    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque(
        [
            _batch(("de", 0.95), ("en", 0.6), ("de", 0.9), ("de", 0.95)),  # window 1 is held
            [[("<|en|>", 0.6), ("<|de|>", 0.4)]],  # the second decode sees the window's own top-1
        ]
    )
    real = SimpleNamespace(detect_language=lambda _enc: calls.popleft())
    repeated = [{"text": " Üks rida.", "end": 5.0}, {"text": "üks rida.", "end": 10.0}, {"text": "ÜKS RIDA.", "end": 15.0}]
    kept = [{"text": "teine tekst.", "end": 15.0}]
    model = _FakeSpeechModel(
        detections,
        real,
        [
            [[{"text": "esimene.", "end": 5.0}], repeated, [{"text": "kolmas.", "end": 5.0}], [{"text": "neljas.", "end": 5.0}]],
            [kept],
        ],
    )
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {"redecode_repeats": 3})(model)
    features = np.stack([np.full((3, 8), i, dtype=np.float32) for i in range(4)])
    metas = [{"offset": float(30 * i), "duration": 30.0} for i in range(4)]

    outputs = pipeline.forward(features[0:4], SimpleNamespace(language_code="de"), metas, SimpleNamespace(word_timestamps=False))

    item = detections.items[1]
    assert outputs[1] is kept
    assert (item["chosen"], item["redecoded"]) == ("en", True)
    assert item["chosen_probability"] == pytest.approx(0.6)
    assert len(detections.items) == 4  # the second decode adds no window
    assert not calls


def test_a_held_window_with_a_weak_top_language_keeps_its_decode_instead_of_translating() -> None:
    """When the window's top-1 is weak too, the model reads neither language: decoding in the
    top-1 would write the speech as a translation, so the held window keeps its first decode."""
    import numpy as np

    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque([_batch(("de", 0.95), ("en", 0.3), ("de", 0.9), ("de", 0.95))])
    real = SimpleNamespace(detect_language=lambda _enc: calls.popleft())
    repeated = [{"text": " Üks rida.", "end": 5.0}, {"text": "üks rida.", "end": 10.0}, {"text": "ÜKS RIDA.", "end": 15.0}]
    model = _FakeSpeechModel(
        detections,
        real,
        [[[{"text": "esimene.", "end": 5.0}], repeated, [{"text": "kolmas.", "end": 5.0}], [{"text": "neljas.", "end": 5.0}]]],
    )
    pipeline = extract._per_window_pipeline(
        _FakePipelineBase, detections, {"redecode_repeats": 3, "hold_min_top_probability": 0.5}
    )(model)
    features = np.stack([np.full((3, 8), i, dtype=np.float32) for i in range(4)])
    metas = [{"offset": float(30 * i), "duration": 30.0} for i in range(4)]

    outputs = pipeline.forward(features[0:4], SimpleNamespace(language_code="de"), metas, SimpleNamespace(word_timestamps=False))

    item = detections.items[1]
    assert outputs[1] is repeated
    assert item["chosen"] == "de" and not item.get("redecoded")


def test_a_dropped_tail_claims_no_language_over_its_span() -> None:
    detections = extract._WindowDetections({}, window_seconds=30.0, switch=True)
    detections.items = [
        {"language": "en", "probability": 0.6, "chosen": "de", "chosen_probability": 0.4, "slices": None, "dropped": True}
    ]
    detections.last_chunk = 0
    placeholder = SimpleNamespace(start=5.0, end=30.0, seek=-1, text="")

    list(extract._tag_segments(iter([placeholder]), detections))

    assert placeholder.language is None and placeholder.language_probability is None
    assert placeholder.text_dropped is True


def test_a_held_window_whose_decode_does_not_repeat_keeps_the_held_language() -> None:
    """The same hold with distinct adjacent lines is left alone: one decode per window."""
    import numpy as np

    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque([_batch(("de", 0.95), ("en", 0.6), ("de", 0.9), ("de", 0.95))])
    real = SimpleNamespace(detect_language=lambda _enc: calls.popleft())
    distinct = [{"text": "esimene lause.", "end": 5.0}, {"text": "teine lause.", "end": 10.0}]
    model = _FakeSpeechModel(
        detections,
        real,
        [[[{"text": "esimene.", "end": 5.0}], distinct, [{"text": "kolmas.", "end": 5.0}], [{"text": "neljas.", "end": 5.0}]]],
    )
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {"redecode_repeats": 3})(model)
    features = np.stack([np.full((3, 8), i, dtype=np.float32) for i in range(4)])
    metas = [{"offset": float(30 * i), "duration": 30.0} for i in range(4)]

    outputs = pipeline.forward(features[0:4], SimpleNamespace(language_code="de"), metas, SimpleNamespace(word_timestamps=False))

    item = detections.items[1]
    assert outputs[1] is distinct
    assert item["chosen"] == "de" and "redecoded" not in item
    assert not calls  # no second decode



def test_a_confident_tail_change_is_not_held_to_the_language_around_it() -> None:
    detections = extract._WindowDetections(
        {"switch_probability": 0.9, "tail_switch_probability": 0.5}, window_seconds=30.0, switch=True
    )
    detections.phase = "chunk"
    detections.round, detections.parents, detections.ahead = 1, ["kn"], ["kn"]

    detections.record(object(), lambda _view: _batch(("ko", 0.6)))

    assert _chosen(detections) == ["ko"]


def test_the_hold_floor_lets_a_weak_change_through_when_the_previous_language_is_absent() -> None:
    detections = extract._WindowDetections(
        {"switch_probability": 0.9, "hold_min_probability": 0.05}, window_seconds=30.0, switch=True
    )
    detections.phase = "chunk"
    detections.previous = "de"

    detections.record(
        object(),
        lambda _view: [
            [("<|en|>", 0.6), ("<|de|>", 0.01), ("<|fr|>", 0.39)],
            [("<|de|>", 0.95), ("<|en|>", 0.04), ("<|fr|>", 0.01)],
        ],
    )

    assert _chosen(detections) == ["en", "de"]


def test_a_decode_starts_at_its_first_timestamp_not_the_window_offset() -> None:
    import numpy as np

    detections = extract._WindowDetections({}, window_seconds=30.0, switch=True)
    real = SimpleNamespace(detect_language=lambda _enc: _batch(("en", 0.95)))
    timestamp_begin = 1000
    segment = {"text": "late words", "start": 30.0, "end": 40.0, "tokens": [timestamp_begin + 300, 4], "compression_ratio": 1.0}
    model = _FakeSpeechModel(detections, real, [[[segment]]])
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {}, compression_ratio_threshold=None)(model)
    features = np.stack([np.full((3, 8), 1, dtype=np.float32)])
    metas = [{"offset": 30.0, "duration": 30.0}]

    outputs = pipeline.forward(
        features,
        SimpleNamespace(language_code="en", timestamp_begin=timestamp_begin),
        metas,
        SimpleNamespace(word_timestamps=False),
    )

    assert outputs[0][0]["start"] == pytest.approx(36.0)


def _looping_window_pipeline(looping_redecode: bool, policy: dict | None = None):
    import numpy as np

    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque(
        [
            _batch(("de", 0.95), ("en", 0.6), ("en", 0.8)),
            _batch(("de", 0.95)),
        ]
    )
    real = SimpleNamespace(detect_language=lambda _enc: calls.popleft())
    looping = [{"text": "loop loop loop", "start": 30.0, "end": 55.0, "tokens": [1], "compression_ratio": 3.0}]
    redone = [
        {
            "text": "loop loop loop" if looping_redecode else "plain words",
            "start": 30.0,
            "end": 55.0,
            "tokens": [1],
            "compression_ratio": 3.0 if looping_redecode else 1.0,
        }
    ]
    model = _FakeSpeechModel(
        detections,
        real,
        [
            [
                [{"text": "first", "start": 0.0, "end": 30.0, "tokens": [1], "compression_ratio": 1.0}],
                looping,
                [{"text": "third", "start": 60.0, "end": 90.0, "tokens": [1], "compression_ratio": 1.0}],
            ],
            [redone],
        ],
    )
    pipeline = extract._per_window_pipeline(
        _FakePipelineBase, detections, policy or {}, compression_ratio_threshold=2.4
    )(model)
    features = np.stack([np.full((3, 8), i, dtype=np.float32) for i in range(3)])
    metas = [{"offset": float(30 * i), "duration": 30.0} for i in range(3)]
    outputs = pipeline.forward(
        features, SimpleNamespace(language_code="de"), metas, SimpleNamespace(word_timestamps=False)
    )
    return outputs, detections, looping, redone, calls


def test_a_looping_window_decodes_again_in_the_previous_language_and_keeps_a_clean_decode() -> None:
    outputs, detections, _looping, redone, _calls = _looping_window_pipeline(False)

    item = detections.items[1]
    assert outputs[1] is redone
    assert (item["chosen"], item["redecoded"]) == ("de", True)
    assert item["chosen_probability"] == pytest.approx(0.4)


def test_a_looping_window_keeps_its_original_decode_when_the_previous_language_still_loops() -> None:
    outputs, detections, looping, _redone, _calls = _looping_window_pipeline(True)

    item = detections.items[1]
    assert outputs[1] is looping
    assert item["chosen"] == "en" and "redecoded" not in item


def test_a_window_whose_short_segments_repeat_one_line_is_marked_as_looping() -> None:
    """No segment passes the compression threshold, but the joined text does; the flag must follow the decoder's rule."""
    import numpy as np

    detections = extract._WindowDetections({}, window_seconds=30.0, switch=True)
    real = SimpleNamespace(detect_language=lambda _enc: _batch(("de", 0.95)))
    repeated = [
        {"text": " Thank you.", "start": float(i), "end": i + 1.0, "tokens": [1], "compression_ratio": 0.6}
        for i in range(12)
    ]
    model = _FakeSpeechModel(detections, real, [[repeated]])
    pipeline = extract._per_window_pipeline(_FakePipelineBase, detections, {}, compression_ratio_threshold=2.4)(model)
    outputs = pipeline.forward(
        np.stack([np.zeros((3, 8), dtype=np.float32)]),
        SimpleNamespace(language_code="de"),
        [{"offset": 0.0, "duration": 30.0}],
        SimpleNamespace(word_timestamps=False),
    )
    tagged = list(extract._tag_segments(iter([SimpleNamespace(**s, seek=0) for s in outputs[0]]), detections))

    assert detections.items[0]["loops"] is True
    assert all(segment.window_loops for segment in tagged)


def test_a_looping_window_keeps_its_decode_when_it_barely_hears_the_previous_language() -> None:
    """A clean second decode in a language the window scores under the hold floor is a translation."""
    outputs, detections, looping, _redone, _calls = _looping_window_pipeline(False, {"hold_min_probability": 0.5})

    item = detections.items[1]
    assert outputs[1] is looping
    assert item["chosen"] == "en" and "redecoded" not in item


def _tail_pipeline(redecode_loops: bool):
    import numpy as np

    detections = extract._WindowDetections({"switch_probability": 0.9}, window_seconds=30.0, switch=True)
    calls = deque(
        [
            _batch(("de", 0.95), ("de", 0.94)),
            _batch(("en", 0.6)),
            _batch(("en", 0.6)),
        ]
    )
    real = SimpleNamespace(detect_language=lambda _enc: calls.popleft())
    main = [
        [{"text": "first", "start": 0.0, "end": 5.0, "tokens": [1], "compression_ratio": 1.0}],
        [{"text": "second", "start": 30.0, "end": 60.0, "tokens": [1], "compression_ratio": 1.0}],
    ]
    looping_tail = [{"text": "loop loop loop", "start": 5.0, "end": 10.0, "tokens": [1], "compression_ratio": 3.0}]
    redone_tail = [
        {
            "text": "loop loop loop" if redecode_loops else "tail words",
            "start": 5.0,
            "end": 10.0,
            "tokens": [1],
            "compression_ratio": 3.0 if redecode_loops else 1.0,
        }
    ]
    model = _FakeSpeechModel(detections, real, [main, [looping_tail], [redone_tail]])
    pipeline = extract._per_window_pipeline(
        _FakePipelineBase,
        detections,
        {"tail_min_seconds": 2.0, "tail_rounds": 1},
        compression_ratio_threshold=2.4,
    )(model)
    features = np.stack([np.full((3, 1500), i, dtype=np.float32) for i in range(2)])
    metas = [{"offset": 0.0, "duration": 30.0}, {"offset": 30.0, "duration": 30.0}]
    outputs = pipeline.forward(
        features, SimpleNamespace(language_code="de"), metas, SimpleNamespace(word_timestamps=False)
    )
    return outputs, detections, redone_tail


def test_a_held_looping_tail_decodes_once_in_its_own_language_and_keeps_a_clean_decode() -> None:
    outputs, detections, redone_tail = _tail_pipeline(False)

    item = detections.items[2]
    assert outputs[0][-1] is redone_tail[0]
    assert (item["chosen"], item["redecoded"]) == ("en", True)
    assert item["chosen_probability"] == pytest.approx(0.6)
    assert len(detections.items) == 3  # the forced re-decode adds no window


def test_a_tail_that_still_loops_drops_its_text_over_the_tail_region() -> None:
    outputs, detections, _redone_tail = _tail_pipeline(True)

    item = detections.items[2]
    placeholder = outputs[0][-1]
    assert placeholder["text"] == "" and placeholder["tokens"] == []
    assert (placeholder["start"], placeholder["end"]) == (5.0, 30.0)
    assert placeholder["compression_ratio"] == 0.0
    assert item["dropped"] is True


def test_a_restored_segment_start_snaps_across_a_removed_span() -> None:
    detections = extract._WindowDetections({"start_snap_seconds": 0.1}, window_seconds=30.0, switch=True)
    detections.speech = [(10.0, 20.0), (35.0, 45.0)]
    detections.speech_ends = [20.0, 45.0]
    moved = SimpleNamespace(start=19.96, end=44.0, seek=-1)
    unchanged = SimpleNamespace(start=19.0, end=44.0, seek=-1)

    list(extract._tag_segments(iter([moved, unchanged]), detections))

    assert moved.start == pytest.approx(35.0)
    assert unchanged.start == pytest.approx(19.0)
    assert detections.speech_ends == [end for _start, end in detections.speech]


@pytest.mark.usefixtures("batched_calls")
def test_the_flat_transcript_join_skips_blank_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    segs = [_FakeSeg("first", 0.0, 1.0), _FakeSeg("   ", 1.0, 2.0), _FakeSeg("second", 2.0, 3.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    result = extract._transcribe(Path("x.wav"), "audio")

    assert result.text == "first second"


def test_detect_windows_carries_each_windows_full_language_probabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    import faster_whisper.audio
    import faster_whisper.vad

    class _Features:
        chunk_length = 30

        def __call__(self, waveform):
            return waveform

    class _Model:
        feature_extractor = _Features()
        model = SimpleNamespace(
            detect_language=lambda _encoded: [[( "<|en|>", 0.6), ("<|de|>", 0.3), ("<|fr|>", 0.1)]]
        )

        def encode(self, features):
            return features

    monkeypatch.setattr(extract, "_get_whisper", lambda: _Model())
    monkeypatch.setattr(faster_whisper.vad, "get_speech_timestamps", lambda *_args, **_kwargs: [{"start": 0, "end": 16000}])
    monkeypatch.setattr(
        faster_whisper.vad,
        "collect_chunks",
        lambda *_args, **_kwargs: ([[0.0] * 16000], [{"duration": 1.0}]),
    )
    monkeypatch.setattr(faster_whisper.audio, "pad_or_trim", lambda features: features)

    windows, _report = extract.FasterWhisperBackend().detect_windows(Path("x.wav"))

    assert windows[0]["probabilities"] == {"en": 0.6, "de": 0.3, "fr": 0.1}
