"""extract.py — media-type dispatch + soft-fail (engines themselves aren't run here)."""

from __future__ import annotations

import codecs
import json
import logging
import random
import sys
import types
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from _identity_pdf import make_pdf

from evermatter import (
    asr_runtime,
    extract,
    media_models,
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


def test_a_job_moved_to_the_cpu_loads_the_model_there_and_a_gpu_load_keeps_the_reading_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a job moved to the CPU that decodes on the cached GPU model again, and a GPU load with no reading to retry from."""
    made: list[str] = []

    class _Model:
        def __init__(self, _name, *, device, **_options) -> None:
            made.append(device)
            self.model = SimpleNamespace(device=device)

    monkeypatch.setitem(sys.modules, "faster_whisper", type("FW", (), {"WhisperModel": _Model})())
    monkeypatch.delenv(asr_runtime.ASR_DEVICE_ENV, raising=False)  # automatic mode
    probe = asr_runtime.ASRProbe(True, frozenset({"float16"}), frozenset({"int8"}), (8, 9), free_mib=6144)
    monkeypatch.setattr(asr_runtime, "probe_asr_runtime", lambda: probe)
    monkeypatch.setattr(extract, "_WHISPER", None)
    monkeypatch.setattr(extract, "_WHISPER_FREE_MIB", None)

    extract._get_whisper()
    assert made == ["cuda"] and extract.held_free_mib() == 6144
    with extract.speech_posture(asr_runtime.ON_CPU):
        extract._get_whisper()

    assert made == ["cuda", "cpu"] and extract.held_free_mib() is None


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


def test_lazy_segment_cuda_failure_is_typed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _Model:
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
        self.seek = 0  # the frame where the engine's window starts


class _FakeWhisper:
    frames_per_second = 100

    def __init__(
        self, segs: list, *, info: object | None = None, supported=("en", "et"), device: str = "cpu"
    ) -> None:
        self._segs = segs
        self._info = info
        self.supported_languages = supported
        self.model = SimpleNamespace(device=device)  # where CTranslate2 reports that it runs
        self.calls: list[tuple[object, dict]] = []

    def transcribe(self, audio, **options):  # faster-whisper returns (segments_generator, info)
        self.calls.append((audio, options))
        return iter(self._segs), self._info


def test_diarize_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    monkeypatch.setattr(extract.diarizer_sidecar, "installed", lambda: False)
    assert extract._diarize_enabled() is False
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    assert extract._diarize_enabled() is True


def test_who_installed_the_speaker_part_gets_speaker_turns_without_a_setting(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a person installs the speaker part, and their recordings still come without speakers."""
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    monkeypatch.delenv("EVERMATTER_DIARIZE_SIDECAR_PYTHON", raising=False)
    sidecar = extract.diarizer_sidecar
    monkeypatch.setattr(sidecar, "venv_dir", lambda: tmp_path / "diarizer" / "this-release")
    assert extract._diarize_enabled() is False

    # Built for an earlier release: the upgrade then builds this release's, and speakers stay on.
    built = tmp_path / "diarizer" / "an-earlier-release" / sidecar._PYTHON
    built.parent.mkdir(parents=True)
    built.write_text("")
    assert sidecar.python() is None and extract._diarize_enabled() is True
    monkeypatch.setenv("EVERMATTER_DIARIZE", "0")
    assert extract._diarize_enabled() is False


def test_transcribe_plain_when_diarize_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "hello there general kenobi"
    assert r.speakers is None
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"


@pytest.fixture
def batched_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, object, dict]]:
    """faster-whisper's batched pipeline, recording the model, audio and options it is given."""
    calls: list[tuple[object, object, dict]] = []

    class _Pipeline:
        def __init__(self, model) -> None:
            self.model = model

        def transcribe(self, audio, **options):
            calls.append((self.model, audio, options))
            failure = getattr(self.model, "batched_failure", None)

            def decode():
                if failure is not None:  # the engine fails when it decodes the first batch
                    raise failure
                yield from self.model._segs

            return decode(), self.model._info

    module = types.ModuleType("faster_whisper")
    module.__spec__ = ModuleSpec("faster_whisper", loader=None)  # engine selection asks importlib for it
    module.BatchedInferencePipeline = _Pipeline
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    # The stub's transcribe method bypasses forward, where the real pipeline uses these options.
    vad = types.ModuleType("faster_whisper.vad")
    vad.VadOptions = lambda: SimpleNamespace(speech_pad_ms=400)
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    return calls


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
    assert used is model and audio is decoded_audio
    assert options == {
        "language": None, "multilingual": False, "batch_size": policy["batched"]["batch_size"],
        **policy["batched"]["options"],
    }
    assert options["without_timestamps"] is False  # the pipeline's own default gives one line per window
    assert model.calls == []
    assert result.text == "tere" and result.asr.policy == policy["revision"]
    assert result.asr.decoding == "batched"


def test_a_batched_decode_that_runs_out_of_gpu_memory_ends_the_speech_stage_with_the_reading_before_the_load(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list
) -> None:
    """Catches a sequential retry in the same process, on the device context that the failed allocation left."""
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], device="cuda")
    model.batched_failure = RuntimeError("CUDA failed with error out of memory")
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)
    monkeypatch.setattr(extract, "_WHISPER_FREE_MIB", 5120)  # what the probe read before this model loaded

    with pytest.raises(asr_runtime.ASROutOfMemory) as raised:
        extract._transcribe(Path("x.wav"), "audio")

    assert raised.value.free_mib == 5120
    assert len(batched_calls) == 1 and model.calls == []


def test_a_job_pinned_after_running_out_of_gpu_memory_decodes_sequentially_and_records_why(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list
) -> None:
    """Catches a pinned job that tries the batch that failed again, or a sequential GPU decode that says nothing of why."""
    from evermatter import media_models

    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], device="cuda")
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    with extract.speech_posture(asr_runtime.UNBATCHED):
        result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    assert batched_calls == []
    assert model.calls[0][1] == {"language": None, "multilingual": False, **policy["options"]}
    assert result.text == "tere"
    assert (result.asr.decoding, result.asr.decoding_reason) == ("sequential", "out-of-memory")


def test_a_cpu_run_decodes_sequentially_even_where_the_batched_pipeline_exists(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list
) -> None:
    from evermatter import media_models

    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], device="cpu")
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract._transcribe(Path("x.wav"), "audio")

    policy = media_models.model_spec("speech")["faster_whisper"]
    assert batched_calls == []
    assert model.calls[0][1] == {"language": None, "multilingual": False, **policy["options"]}
    assert result.asr.decoding == "sequential"


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_the_multilingual_mode_reaches_the_engine_in_either_pipeline_and_is_recorded(
    monkeypatch: pytest.MonkeyPatch, batched_calls: list, device: str
) -> None:
    monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, "fi")  # the mode is a request, so it beats the default
    info = SimpleNamespace(language="et", language_probability=0.6, duration=30.0, duration_after_vad=20.0)
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)], info=info, device=device)
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    result = extract.extract_text(Path("x.wav"), media_type="audio", multilingual=True)

    options = batched_calls[0][2] if device == "cuda" else model.calls[0][1]
    assert options["multilingual"] is True and options["language"] is None
    facts = result.asr
    assert (facts.language_mode, facts.language_source, facts.language) == ("multilingual", "requested", "et")
    assert facts.language_requested is None and facts.language_probability is None


def test_a_declared_hallucination_guard_travels_with_the_word_timestamps_it_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import copy

    from evermatter import media_models

    spec = copy.deepcopy(media_models.model_spec("speech"))
    spec["faster_whisper"]["options"]["hallucination_silence_threshold"] = 2.0
    monkeypatch.setattr(media_models, "model_spec", lambda _name: spec)
    model = _FakeWhisper([_FakeSeg("tere", 0.0, 4.0)])
    monkeypatch.setattr(extract, "_get_whisper", lambda: model)

    extract._transcribe(Path("x.wav"), "audio")

    options = model.calls[0][1]
    assert options["hallucination_silence_threshold"] == 2.0 and options["word_timestamps"] is True


@pytest.mark.parametrize("engine", ["mlx", "onnx"])
def test_an_engine_that_reads_one_language_per_file_refuses_the_multilingual_mode(engine: str) -> None:
    from evermatter import onnx_asr_runtime

    backend = extract.MlxWhisperBackend() if engine == "mlx" else onnx_asr_runtime.OnnxWhisperBackend()

    with pytest.raises(extract.MultilingualUnsupported):
        backend.transcribe(Path("x.wav"), multilingual=True)
    with pytest.raises(extract.MultilingualUnsupported):  # a set is read per window too, so it is refused the same way
        backend.transcribe(Path("x.wav"), multilingual=True, languages=("et", "en"))


def test_the_speech_policy_reaches_the_model_and_the_engine_decisions_are_recorded(
    monkeypatch: pytest.MonkeyPatch, decoded_audio: list[float]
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
    audio, options = model.calls[0]
    assert audio is decoded_audio
    assert options == {"language": None, "multilingual": False, **policy["options"]}
    assert options["vad_filter"] is True  # language is detected on speech, not on a quiet opening
    assert result.asr == asr_facts.AsrFacts(
        language="et", language_probability=0.91, language_source="detected", language_mode="single",
        decoding="sequential", speech_seconds=40.25, duration_seconds=61.5, policy=policy["revision"],
    )


@pytest.mark.parametrize(
    "requested,configured,forced,source",
    [
        ("et", "fi", "et", "requested"),
        (None, "fi", "fi", "configured"),
        (None, None, None, "detected"),
    ],
)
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
    monkeypatch.setattr(extract, "_ocr_pdf_page", lambda _page: ("scanned words", False))

    result = extract._extract_pdf(pdf)

    assert result.text == (
        "[page 1]\nThe first page holds enough text.\n\n"
        "[page 2]\nscanned words\n\n"
        "[page 3]\nThe third page holds more text."
    )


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
def test_speech_item_choice_overrides_deployment_diarization(
    monkeypatch: pytest.MonkeyPatch, deployment_default: str, requested: bool
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", deployment_default)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper([_FakeSeg("hello", 0.0, 1.0)]))
    monkeypatch.setattr(extract, "_run_diarization", lambda _path: [(0.0, 1.0, "SPEAKER_00")])

    result = extract.extract_text(Path("speech.wav"), timestamps=True, diarize=requested)

    assert result.text.startswith("[0:00]")
    assert ("Speaker A" in result.text) is requested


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


def test_transcribe_gate_off_is_byte_identical_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "hello there general kenobi"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}"


def test_transcribe_timed_plain_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("hello there", 5.0, 8.0), _FakeSeg("general kenobi", 3080.0, 3084.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[0:05] hello there\n[51:20] general kenobi"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"
    assert r.speakers is None


def test_transcribe_explicit_timestamps_override_environment_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    monkeypatch.delenv("EVERMATTER_DIARIZE", raising=False)
    segs = [_FakeSeg("automatic transcript", 65.0, 67.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))

    result = extract._transcribe(Path("automatic.m4a"), "audio", timestamps=True)

    assert result.text == "[1:05] automatic transcript"
    assert result.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"


def test_transcribe_diarization_records_anonymous_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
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


def test_transcribe_profile_label_is_only_used_when_resolver_returns_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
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
    monkeypatch.setattr(
        voice_embed,
        "embed_turns",
        lambda _path, spans: {label: [np.ones(3)] * len(label_spans) for label, label_spans in spans.items()},
    )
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
def test_transcribe_records_unavailable_when_requested_diarization_cannot_run(
    monkeypatch: pytest.MonkeyPatch, deployment_default: str, requested: bool | None,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    monkeypatch.setenv("EVERMATTER_DIARIZE", deployment_default)
    segs = [_FakeSeg("plain fallback", 2.0, 3.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: None)

    result = extract.extract_text(Path("no-diarizer.m4a"), timestamps=True, diarize=requested)

    assert result.text == "[0:02] plain fallback"
    assert result.engine == f"faster-whisper:{extract.WHISPER_MODEL}+timed"
    assert result.speaker_verification == "unavailable"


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


def test_transcribe_gate_off_diarized_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    segs = [_FakeSeg("part one", 0.0, 1.0), _FakeSeg("part two", 1.0, 2.0)]
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(segs))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: [(0.0, 2.0, "SPEAKER_00")])
    r = extract._transcribe(Path("x.wav"), "audio")
    assert r.text == "[Speaker A]: part one part two"
    assert r.engine == f"faster-whisper:{extract.WHISPER_MODEL}+diarized"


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


def test_explicit_timestamp_render_failure_does_not_return_untimed_transcript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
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


def test_explicit_timestamp_transcription_treats_silent_audio_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "0")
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


@pytest.fixture
def embedder_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Install a stand-in `speechbrain` whose embedder module has the given source, for this process
    and for the interpreter that the readiness check starts; the import verdict is cleared around the test."""
    root = tmp_path / "site"

    def install(source: str) -> None:
        package = root / "speechbrain" / "inference"
        package.mkdir(parents=True)
        (root / "speechbrain" / "__init__.py").write_text("", encoding="utf-8")
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "speaker.py").write_text(source, encoding="utf-8")
        monkeypatch.syspath_prepend(str(root))
        monkeypatch.setenv("PYTHONPATH", str(root))

    voice_embed.import_failure.cache_clear()
    yield install
    voice_embed.import_failure.cache_clear()


def test_a_release_that_each_load_refuses_is_not_called_usable(monkeypatch: pytest.MonkeyPatch, embedder_module) -> None:
    """The module imports, but the loader takes no speechbrain below the extra's floor."""
    from importlib import metadata

    real = metadata.version
    embedder_module("class EncoderClassifier: pass\n")
    monkeypatch.setattr(metadata, "version", lambda name: "1.0.3" if name == "speechbrain" else real(name))
    failure = voice_embed.import_failure()
    assert failure is not None and "older than 1.1" in failure


def test_readiness_healthy_logs_info_with_profiles(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path, embedder_module
) -> None:
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setenv("HUGGINGFACE_TOKEN", "hf_secret_value_123")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setattr(
        voice_profiles,
        "load_profiles",
        lambda _path, **_kwargs: {"Fixture Speaker": object(), "Maria": object()},
    )
    embedder_module("class EncoderClassifier:\n    pass\n")
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path, check_embedder=True)
    rec = _readiness_record(caplog)
    assert rec.levelno == logging.INFO
    msg = rec.getMessage()
    assert "enabled=True" in msg and "sidecar_venv=True" in msg and "hf_token=True" in msg
    assert "voice_embedder=True" in msg
    assert "profiles=2" in msg and "Fixture Speaker" in msg and "Maria" in msg
    assert "hf_secret_value_123" not in caplog.text  # token presence only, never the value


def test_readiness_warns_when_the_installed_embedder_does_not_import(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path, embedder_module
) -> None:
    # A torchaudio built for another CUDA version than torch refused to import, so every recording
    # lost its named speakers while this line, which only looked the package up, said the embedder was there.
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setenv("HUGGINGFACE_TOKEN", "x")
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: Path(sys.executable))
    monkeypatch.setattr(voice_profiles, "load_profiles", lambda _path, **_kwargs: {"Maria": object()})
    embedder_module(
        'raise RuntimeError("Detected that PyTorch and TorchAudio were compiled with different CUDA versions.")\n'
    )
    with caplog.at_level(logging.INFO, logger="evermatter.extract"):
        extract.log_diarization_readiness(tmp_path, check_embedder=True)
    rec = _readiness_record(caplog)
    assert rec.levelno == logging.WARNING
    assert "voice_embedder=False" in rec.getMessage()
    assert "different CUDA versions" in rec.getMessage()


def test_readiness_warns_when_voiceprints_are_enrolled_but_the_embedder_is_missing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path, embedder_module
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
        assert extract._ocr_pdf_page(document[0]) == ("harbour lantern", False)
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


# ---------------- a declared set of languages: each stretch is read in the language it is spoken in ----

_RATE = 16000


def _clip_pairs(options: dict) -> list[tuple[float, float]] | None:
    """The clips an engine call was given, as (start, end) seconds, in either pipeline's form."""
    clips = options.get("clip_timestamps")
    if clips is None:
        return None
    if clips and isinstance(clips[0], dict):
        return [(clip["start"], clip["end"]) for clip in clips]
    return list(zip(clips[::2], clips[1::2], strict=True))


def _spoken(options: dict) -> list[_FakeSeg]:
    """One line per clip, naming the language the engine was told to read it in and where it starts."""
    return [_FakeSeg(f"{options['language']}@{start:g}", start, end) for start, end in _clip_pairs(options) or [(0.0, 1.0)]]


class _Features:
    """The model's feature extractor, reduced to a marker: the second of the recording a window starts at."""

    n_samples = 30 * _RATE
    nb_max_frames = 3

    def __call__(self, padded):
        import numpy as np

        return np.full((1, 5), padded[0])


class _SetModel(_FakeWhisper):
    """A model that hears a planted probability of each language in each stretch, and decodes each clip as one line."""

    def __init__(self, heard: dict[int, dict[str, float]], *, device: str = "cpu") -> None:
        super().__init__([], supported=("en", "et", "fi"), device=device)
        self.heard = heard  # the second a window starts at -> the probabilities the model gives it
        self.detections: list[int] = []  # the number of windows in each detection call
        self.detect_fails_above: int | None = None
        self.refuses_batched_for: set[str] = set()
        self.feature_extractor = _Features()
        self.model = SimpleNamespace(device=device, detect_language=self._detect_language)

    def encode(self, features):
        return features

    def _detect_language(self, features):
        self.detections.append(len(features))
        if self.detect_fails_above is not None and len(features) > self.detect_fails_above:
            raise RuntimeError("CUDA failed with error out of memory")
        return [[(f"<|{code}|>", p) for code, p in self.heard[int(row[0, 0])].items()] for row in features]

    def transcribe(self, audio, **options):
        self.calls.append((audio, options))
        info = SimpleNamespace(language=options["language"] or "en", language_probability=0.7, duration=60.0, duration_after_vad=48.0)
        return iter(_spoken(options) if options["language"] else [_FakeSeg("detected", 0.0, 1.0)]), info


@pytest.fixture
def recording(monkeypatch: pytest.MonkeyPatch):
    """Install a 60 second recording whose speech sits in `spans` (seconds), read by `_SetModel`.

    Returns `(read, batched_calls, vad_calls)`: `read(model, **request)` runs `extract_text` on it.
    """
    import numpy as np

    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)
    audio = np.repeat(np.arange(60, dtype=np.float32), _RATE)  # a sample holds the second it sits in
    monkeypatch.setattr(extract, "_decode_audio_float32", lambda _path: audio)
    spans: list[tuple[float, float]] = []
    batched_calls: list[dict] = []
    vad_calls: list[int] = []
    current: list[_SetModel] = []

    class _Pipeline:
        def __init__(self, model) -> None:
            self.model = model

        def transcribe(self, audio, **options):
            if options["language"] in self.model.refuses_batched_for:
                raise RuntimeError("CUDA failed with error out of memory")
            batched_calls.append(options)
            return iter(_spoken(options)), SimpleNamespace(language=options["language"], duration=60.0, duration_after_vad=48.0)

    vad = types.ModuleType("faster_whisper.vad")
    vad.VadOptions = lambda **options: options

    def get_speech_timestamps(audio, options):
        vad_calls.append(len(audio))
        vad.options = options
        return [{"start": int(a * _RATE), "end": int(b * _RATE)} for a, b in spans]

    vad.get_speech_timestamps = get_speech_timestamps
    module = types.ModuleType("faster_whisper")
    module.__spec__ = ModuleSpec("faster_whisper", loader=None)
    module.BatchedInferencePipeline = _Pipeline
    module.vad = vad
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)

    def read(model: _SetModel, speech: list[tuple[float, float]], **request):
        spans[:] = speech
        current[:] = [model]
        monkeypatch.setattr(extract, "_get_whisper", lambda: model)
        return extract.extract_text(Path("x.wav"), media_type="audio", **request)

    return read, batched_calls, vad_calls


#: Speech at 0-20 s and 50-60 s is Estonian and at 25-45 s English; a window is 10 seconds long.
_SWITCHING_SPEECH = [(0.0, 20.0), (25.0, 45.0), (50.0, 60.0)]
_SWITCHING_HEARD = {
    0: {"et": 0.9, "en": 0.04, "fi": 0.03},
    10: {"et": 0.85, "en": 0.1, "fi": 0.03},
    25: {"et": 0.05, "en": 0.9, "fi": 0.02},
    35: {"et": 0.1, "en": 0.8, "fi": 0.05},
    50: {"et": 0.9, "en": 0.05, "fi": 0.03},
}


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_a_recording_that_switches_reads_each_stretch_in_its_language_and_keeps_time_order(recording, device: str) -> None:
    read, batched_calls, _vad = recording
    model = _SetModel(_SWITCHING_HEARD, device=device)

    result = read(model, _SWITCHING_SPEECH, language="et,en")

    # The clips of each language go in as one call with that language forced and the engine's own VAD off.
    calls = batched_calls if device == "cuda" else [options for _audio, options in model.calls]

    def clips(language: str) -> list[tuple[float, float]]:
        return [clip for options in calls if options["language"] == language for clip in _clip_pairs(options)]

    assert clips("et") == [(0.0, 20.0), (50.0, 60.0)] and clips("en") == [(25.0, 45.0)]
    assert all(options["vad_filter"] is False and options["multilingual"] is False for options in calls)
    assert result.text == "et@0 en@25 et@50"  # one clip per language read first; the lines are in the recording's order
    facts = result.asr
    assert (facts.language, facts.languages) == ("et", {"et": 30.0, "en": 20.0})
    assert (facts.language_mode, facts.language_source, facts.language_requested) == ("multilingual", "requested", "et,en")
    assert (facts.language_probability, facts.speech_seconds, facts.duration_seconds) == (None, 50.0, 60.0)
    assert facts.decoding == ("batched" if device == "cuda" else "sequential")


@pytest.mark.parametrize("stage", ["detection", "decode"])
def test_a_declared_set_that_runs_out_of_gpu_memory_ends_the_speech_stage(
    recording, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """Catches a detection or per-language decode that retries on the device context that the failed allocation left."""
    read, batched_calls, _vad = recording
    model = _SetModel(_SWITCHING_HEARD, device="cuda")
    if stage == "detection":
        model.detect_fails_above = 1
    else:
        model.refuses_batched_for = {"en"}
    monkeypatch.setattr(extract, "_WHISPER_FREE_MIB", 5120)

    with pytest.raises(asr_runtime.ASROutOfMemory) as raised:
        read(model, _SWITCHING_SPEECH, language="et,en")

    assert raised.value.free_mib == 5120
    assert model.detections == [5]  # one batch of the five windows, never read again one at a time here
    assert model.calls == []  # no sequential decode in this process
    assert [options["language"] for options in batched_calls] == ([] if stage == "detection" else ["et"])


def test_a_declared_set_pinned_after_running_out_of_gpu_memory_detects_and_decodes_unbatched(recording) -> None:
    """Catches a pinned job that sends the batch of windows or the batched decode that failed to the GPU again."""
    read, batched_calls, _vad = recording
    model = _SetModel(_SWITCHING_HEARD, device="cuda")

    with extract.speech_posture(asr_runtime.UNBATCHED):
        result = read(model, _SWITCHING_SPEECH, language="et,en")

    assert model.detections == [1, 1, 1, 1, 1]  # the CPU's detection batch
    assert batched_calls == []
    assert sorted(options["language"] for _audio, options in model.calls) == ["en", "et"]
    assert result.text == "et@0 en@25 et@50" and result.asr.languages == {"et": 30.0, "en": 20.0}
    assert (result.asr.decoding, result.asr.decoding_reason) == ("sequential", "out-of-memory")


def test_a_recording_that_never_switches_decodes_whole_in_its_one_language(recording) -> None:
    read, _batched, _vad = recording
    heard = {start: {"et": 0.9, "en": 0.05} for start in (0, 10, 25, 35, 50)}
    model = _SetModel(heard)

    result = read(model, _SWITCHING_SPEECH, language="et,en")

    ((_audio, options),) = model.calls
    assert (options["language"], options["multilingual"], options["vad_filter"]) == ("et", False, True)
    assert "clip_timestamps" not in options  # today's decode, with the engine's own VAD
    assert result.asr.languages == {"et": 50.0, "en": 0.0} and result.asr.language == "et"  # seconds from the windows


def test_a_window_too_short_to_vote_is_never_detected(recording) -> None:
    """Catches the detection pass paying for windows whose probabilities the vote never reads."""
    read, _batched, _vad = recording
    model = _SetModel(_SWITCHING_HEARD)

    result = read(model, [*_SWITCHING_SPEECH[:2], (46.0, 47.0), _SWITCHING_SPEECH[2]], language="et,en")

    assert sum(model.detections) == 5  # the five 10-second windows; the one-second phrase is not read
    assert result.asr.languages == {"et": 30.0, "en": 21.0}  # the phrase keeps the current language


def test_windows_are_split_at_a_pause_before_they_reach_the_window_length(recording) -> None:
    """Catches windows cut at fixed points inside continuous speech, which cost a word at every run edge."""
    read, _batched, _vad = recording

    read(_SetModel(_SWITCHING_HEARD), _SWITCHING_SPEECH, language="et,en")

    window = media_models.model_spec("speech")["faster_whisper"]["declared_set"]["window_seconds"]
    assert sys.modules["faster_whisper.vad"].options["max_speech_duration_s"] == window


def test_the_cpu_detects_one_window_at_a_time(recording) -> None:
    read, _batched, _vad = recording
    model = _SetModel(_SWITCHING_HEARD, device="cpu")

    read(model, _SWITCHING_SPEECH, language="et,en")

    assert model.detections == [1, 1, 1, 1, 1]  # detection_batch_cpu, not the CUDA batch


def test_a_recording_of_only_short_phrases_takes_the_likeliest_language_of_the_set(recording) -> None:
    """Catches a recording of only short phrases leaving the set: detected across every language, or forced to its first code."""
    read, _batched, _vad = recording
    model = _SetModel({0: {"et": 0.1, "en": 0.3, "fi": 0.5}, 4: {"et": 0.2, "en": 0.6, "fi": 0.1}})

    result = read(model, [(0.0, 2.0), (4.0, 6.0)], language="et,en")

    ((_audio, options),) = model.calls
    assert (options["language"], options["multilingual"], options["vad_filter"]) == ("en", False, True)
    assert (result.asr.language, result.asr.languages) == ("en", {"et": 0.0, "en": 4.0})
    assert result.asr.language_mode == "multilingual"


def test_a_recording_with_no_speech_under_a_set_is_forced_to_its_first_code_and_holds_zero_seconds(recording) -> None:
    """Catches a speechless recording leaving the set or reporting no seconds where the set says none spoke."""
    read, _batched, _vad = recording
    model = _SetModel({})

    result = read(model, [], language="et,en")

    ((_audio, options),) = model.calls
    assert (options["language"], options["multilingual"]) == ("et", False)
    assert (result.asr.languages, result.asr.speech_seconds) == ({"et": 0.0, "en": 0.0}, 0.0)
    assert (result.asr.language_rule, result.asr.voting_windows) == ("none", 0)


def test_a_code_the_model_does_not_publish_fails_the_set_before_any_detection(recording) -> None:
    read, _batched, vad_calls = recording
    model = _SetModel(_SWITCHING_HEARD)

    with pytest.raises(extract.UnsupportedLanguage) as refused:
        read(model, _SWITCHING_SPEECH, language="et,xx")

    assert refused.value.code == "xx"
    assert vad_calls == [] and model.detections == [] and model.calls == []


@pytest.mark.parametrize(
    ("request_", "deployment"),
    [
        ({"language": "et"}, None),  # one language
        ({"language": " ET, et "}, None),  # the same code twice is one code
        ({}, "et"),  # the deployment's one code
    ],
)
def test_a_recording_with_no_set_runs_no_detection_pass(recording, monkeypatch, request_: dict, deployment) -> None:
    read, _batched, vad_calls = recording
    model = _SetModel(_SWITCHING_HEARD)
    if deployment:
        monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, deployment)

    result = read(model, _SWITCHING_SPEECH, **request_)

    assert vad_calls == [] and model.detections == []
    assert [options["language"] for _audio, options in model.calls] == ["et"]
    assert result.asr.languages is None and result.asr.language_mode == "single"


def test_a_set_comes_only_from_the_request_which_pins_it(recording, monkeypatch) -> None:
    read, _batched, vad_calls = recording
    model = _SetModel(_SWITCHING_HEARD)
    monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, "fi")

    result = read(model, _SWITCHING_SPEECH, language="et,en")

    assert len(vad_calls) == 1 and result.asr.languages == {"et": 30.0, "en": 20.0}
    facts = result.asr
    assert (facts.language_mode, facts.language_source, facts.language_requested) == ("multilingual", "requested", "et,en")


def test_a_deployment_value_with_several_codes_is_not_a_set(recording, monkeypatch) -> None:
    """Catches the deployment value starting a detection pass on every recording, and on engines that cannot read a set."""
    read, _batched, vad_calls = recording
    model = _SetModel(_SWITCHING_HEARD)
    monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, "et,en")

    with pytest.raises(extract.UnsupportedLanguage):
        read(model, _SWITCHING_SPEECH)

    assert vad_calls == [] and model.detections == []


@pytest.mark.parametrize("deployment", [None, "et", "et,en"])
def test_the_bare_multilingual_mode_still_detects_per_window_without_a_set(recording, monkeypatch, deployment) -> None:
    read, _batched, vad_calls = recording
    model = _SetModel(_SWITCHING_HEARD)
    if deployment:
        monkeypatch.setenv(extract.ASR_LANGUAGE_ENV, deployment)

    result = read(model, _SWITCHING_SPEECH, multilingual=True)

    ((_audio, options),) = model.calls
    assert (options["language"], options["multilingual"]) == (None, True) and vad_calls == []
    assert result.asr.languages is None and result.asr.language_mode == "multilingual"


def test_a_split_line_is_read_again_in_its_own_language(recording, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a line of the second language that spans a speaker change is replaced by a text in the first."""
    read, _batched, _vad = recording
    monkeypatch.setattr(extract, "_run_diarization", lambda _path: [
        (0.0, 30.0, "SPEAKER_00"), (30.0, 45.0, "SPEAKER_01"), (45.0, 60.0, "SPEAKER_00")])

    result = read(_SetModel(_SWITCHING_HEARD), _SWITCHING_SPEECH, language="et,en", diarize=True)

    assert (result.asr.lines_split, result.asr.lines_left_whole) == (1, 0)
    assert [word.split("@")[0] for word in result.text.split() if "@" in word] == ["et", "en", "en", "et"]


def test_a_split_line_of_a_declared_set_keeps_its_word_timings(recording, monkeypatch: pytest.MonkeyPatch) -> None:
    """A decode that gives word timings needs no second decode to split a line, in a declared set too."""
    read, _batched, _vad = recording
    monkeypatch.setattr(extract, "_run_diarization", lambda _path: [(0.0, 5.0, "SPEAKER_00"), (5.0, 10.0, "SPEAKER_01")])
    line = _FakeSeg("tere hello", 0.0, 10.0)
    line.words = [SimpleNamespace(word=" tere", start=1.0, end=2.0), SimpleNamespace(word=" hello", start=7.0, end=8.0)]
    model = _SetModel({0: {"et": 0.9, "en": 0.05}})
    monkeypatch.setattr(model, "transcribe", lambda audio, **options: model.calls.append((audio, options)) or (
        iter([line]), SimpleNamespace(language="et", language_probability=0.7, duration=60.0, duration_after_vad=10.0)))

    result = read(model, [(0.0, 10.0)], language="et,en", diarize=True)

    assert result.text == "[Speaker A]: tere\n[Speaker B]: hello"
    assert len(model.calls) == 1


def test_a_line_whose_language_is_unknown_stays_whole(recording, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the bare multilingual mode the recording's main language says nothing about one line."""
    read, _batched, _vad = recording
    monkeypatch.setattr(extract, "_run_diarization", lambda _path: [(0.0, 5.0, "SPEAKER_00"), (5.0, 10.0, "SPEAKER_01")])
    model = _FakeWhisper([_FakeSeg("tere and hello", 0.0, 10.0)], info=SimpleNamespace(
        language="et", language_probability=0.7, duration=60.0, duration_after_vad=10.0))

    result = read(model, [(0.0, 10.0)], multilingual=True, diarize=True)

    assert "tere and hello" in result.text and len(model.calls) == 1
    assert (result.asr.lines_split, result.asr.lines_left_whole) == (0, 1)


def test_a_run_in_this_process_is_read_again_without_batches_after_it_ran_out_of_gpu_memory() -> None:
    """Defect: a backfill, which has no fresh child process, fails a recording that a sequential read can take."""
    postures = []

    def run() -> str:
        postures.append(extract._SPEECH_POSTURE.get())
        if len(postures) == 1:
            raise extract.asr_runtime.ASROutOfMemory("out of memory", free_mib=100)
        return "read"

    assert extract.retried_unbatched(run) == "read"
    assert postures == [None, extract.asr_runtime.UNBATCHED]
