"""Audio crosses the model window without losing its decoded tail."""

import json
import wave

import numpy as np
import pytest

from evermatter.onnx_asr_runtime import audio_chunks


def test_streamed_audio_keeps_the_tail_after_the_thirty_second_window(tmp_path):
    pytest.importorskip("av")
    path = tmp_path / "stereo.wav"
    source_rate = 48000
    sample_count = source_rate * 31 + source_rate // 8
    samples = np.zeros((sample_count, 2), dtype=np.int16)
    samples[-source_rate // 8:] = 16384
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(source_rate)
        handle.writeframes(samples.tobytes())

    chunks = list(audio_chunks(path, sample_rate=16000, chunk_samples=30 * 16000))

    assert [len(chunk) for chunk in chunks] == [480000, 18000]
    assert all(chunk.dtype == np.float32 for chunk in chunks)
    assert np.max(chunks[-1]) > 0.25


VOCAB = 12
END = 7
TS = 9  # token 8 is a special token between end-of-text and the first timestamp
POLICY = {
    "max_new_tokens": 40,
    "temperatures": [0.0, 0.2],
    "compression_ratio_threshold": 2.4,
    "logprob_threshold": -1.0,
}
RATE = 16000


def _scripted(choices):
    """A decoder that strongly prefers the token at each step's position in `choices`."""

    def step(tokens, state):
        position = len(tokens) - 1
        logits = np.full(VOCAB, -20.0)
        logits[choices[min(position, len(choices) - 1)]] = 10.0
        return logits, state

    return step


def _decode(step, temperature=0.0, **overrides):
    from evermatter.onnx_asr_runtime import decode_window

    options = dict(
        policy=POLICY, suppressed=np.array([], dtype=np.int64), begin_suppressed=np.array([], dtype=np.int64),
        end_token=END, timestamp_begin=TS, max_initial_timestamp=VOCAB - TS - 1,
        detokenize=lambda tokens: " ".join(f"w{token}" for token in tokens),
        temperature=temperature, rng=np.random.default_rng(0),
    )
    options.update(overrides)
    return decode_window(step, [0], **options)


def test_a_repetition_loop_stops_before_the_token_cap():
    looping = _decode(_scripted([TS, 1, 2, *[3] * 60]))

    assert looping.compression_ratio > POLICY["compression_ratio_threshold"]
    assert len(looping.tokens) < POLICY["max_new_tokens"]


def test_fallback_keeps_the_first_attempt_that_is_neither_repetitive_nor_improbable():
    from evermatter.onnx_asr_runtime import decode_with_fallback

    attempts = {0.0: _decode(_scripted([TS, 1, 2, *[3] * 60])), 0.2: _decode(_scripted([TS, 1, 2, 4, 5, END]))}

    chosen = decode_with_fallback(lambda temperature: attempts[temperature], POLICY)

    assert chosen.tokens == (TS, 1, 2, 4, 5)


def test_suppressed_tokens_never_decode_and_begin_suppression_applies_only_at_the_start():
    prefers_blank_then_suppressed = _scripted([TS + 1, 6, 5, END])

    decoded = _decode(
        prefers_blank_then_suppressed,
        suppressed=np.array([5], dtype=np.int64),
        begin_suppressed=np.array([TS + 1], dtype=np.int64),
    )

    assert decoded.tokens[0] != TS + 1
    assert 6 in decoded.tokens
    assert 5 not in decoded.tokens


def test_timestamp_rules_turn_text_first_and_a_backward_timestamp_into_a_valid_sequence():
    choices = [3, 4, TS, END]  # text first, then a closing timestamp below the opening one

    def step(tokens, state):
        logits = np.full(VOCAB, -20.0)
        logits[TS + 1:] = 0.0  # a mild lean to the later timestamps, which the rules leave open
        logits[choices[min(len(tokens) - 1, len(choices) - 1)]] = 10.0
        return logits, state

    decoded = _decode(step)

    stamps = [token for token in decoded.tokens if token >= TS]
    assert decoded.tokens[0] >= TS
    assert len(stamps) == 2 and stamps[0] < stamps[1]


WINDOW = 30 * RATE
STEP = int(RATE * 0.02)


def test_a_closed_final_segment_advances_to_the_next_window():
    from evermatter.onnx_asr_runtime import split_window

    # [0.0] words [10.0]: the closing timestamp ends the window, as Whisper specifies.
    plan = split_window([TS, 1, 2, TS + 500], timestamp_begin=TS, window_samples=WINDOW, rate=RATE)

    assert plan.seek == WINDOW
    assert plan.segments[0].tokens == (1, 2)
    assert plan.segments[0].end == 500 * STEP


def test_a_decode_that_ends_on_text_never_re_decodes_what_it_emitted():
    from evermatter.onnx_asr_runtime import split_window

    plan = split_window([TS + 50, 1, 2, 3], timestamp_begin=TS, window_samples=WINDOW, rate=RATE)

    assert plan.seek == WINDOW


def test_an_unfinished_segment_is_dropped_and_the_seek_stops_at_the_last_complete_timestamp():
    from evermatter.onnx_asr_runtime import split_window

    # (0.0 a 5.0)(5.0 b ...) the second segment never closes.
    plan = split_window([TS, 1, TS + 250, TS + 250, 2, 3], timestamp_begin=TS, window_samples=WINDOW, rate=RATE)

    assert [segment.tokens for segment in plan.segments] == [(1,)]
    assert plan.seek == 250 * STEP


class _Stopped(Exception):
    pass


def _resumable_backend(monkeypatch, recognized, stop_after=None):
    from evermatter import onnx_asr_runtime

    window = onnx_asr_runtime.media_models.model_spec("speech")["sample_rate"] * 30
    monkeypatch.setattr(onnx_asr_runtime, "audio_chunks", lambda *_args: iter([np.full(window, 0.5, dtype=np.float32)] * 3))
    backend = onnx_asr_runtime.OnnxWhisperBackend()
    monkeypatch.setattr(backend, "_load", lambda: None)
    backend._timestamp_begin = TS
    backend._languages = {50259: "<|en|>"}
    backend._language_ids = {"en": 50259}
    monkeypatch.setattr(backend, "_text", lambda tokens: f"window {tokens[0]}")

    class _Speech:
        def segment_batch(self, *_args):
            return iter([iter([(0, 1)])])

    backend._vad = _Speech()

    def recognize(_waveform, language, seed, **_kwargs):
        if stop_after is not None and len(recognized) == stop_after:
            raise _Stopped
        recognized.append(seed)
        # One timestamp pair spanning the whole window; the text token names the window.
        return 50259, None, (TS, seed // window, TS + 1500), None, None, None

    monkeypatch.setattr(backend, "_recognize", recognize)
    return backend, window


RECORDING = "Knowledge Base/Evidence/talk.ogg"


def _recording(vault):
    audio = vault / RECORDING
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"thirty minutes of speech")
    return audio


def test_a_stopped_transcript_resumes_after_its_last_finished_window(monkeypatch, vault):
    from evermatter import onnx_asr_runtime

    audio = _recording(vault)
    first = []
    backend, window = _resumable_backend(monkeypatch, first, stop_after=2)
    segments, _label = backend.transcribe(audio, vault_root=vault)
    with pytest.raises(_Stopped):
        list(segments)
    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 2 * window

    second = []
    backend, _window = _resumable_backend(monkeypatch, second)
    segments, _label = backend.transcribe(audio, vault_root=vault)

    assert [segment.text for segment in segments] == ["window 0", "window 1", "window 2"]
    assert second == [2 * window]
    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 0


def test_progress_from_another_engine_revision_is_not_resumed(monkeypatch, vault):
    from evermatter import onnx_asr_runtime

    audio = _recording(vault)
    backend, window = _resumable_backend(monkeypatch, [], stop_after=1)
    segments, _label = backend.transcribe(audio, vault_root=vault)
    with pytest.raises(_Stopped):
        list(segments)
    path = onnx_asr_runtime._progress_path(vault, RECORDING)
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "engine": "an earlier decoding revision"}))

    again = []
    backend, _window = _resumable_backend(monkeypatch, again)
    segments, _label = backend.transcribe(audio, vault_root=vault)

    assert [segment.text for segment in segments] == ["window 0", "window 1", "window 2"]
    assert again == [0, window, 2 * window]


ESTONIAN = 50267


def _knows_languages(backend):
    backend._languages = {50259: "<|en|>", ESTONIAN: "<|et|>"}
    backend._language_ids = {"en": 50259, "et": ESTONIAN}


def test_a_requested_language_replaces_detection_in_every_window_and_is_reported(monkeypatch, vault):
    from evermatter.asr_facts import AsrFacts

    audio = _recording(vault)
    backend, _window = _resumable_backend(monkeypatch, [])
    _knows_languages(backend)
    asked = []

    def recognize(_waveform, language, seed, **_kwargs):
        asked.append(language)
        return language or 50259, None, (TS, seed, TS + 1500), None, None, None

    monkeypatch.setattr(backend, "_recognize", recognize)
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, language="et", report=report)
    list(segments)

    assert asked == [ESTONIAN] * 3
    assert (report.language, report.language_probability) == ("et", None)


def test_the_detected_language_and_its_probability_are_reported(monkeypatch, vault):
    from evermatter.asr_facts import AsrFacts

    audio = _recording(vault)
    backend, _window = _resumable_backend(monkeypatch, [])
    _knows_languages(backend)
    monkeypatch.setattr(
        backend,
        "_recognize",
        lambda _waveform, language, seed, **_kwargs: (
            ESTONIAN,
            ESTONIAN if language is None else None,
            (TS, 1, TS + 1500),
            0.75 if language is None else None,
            None,
            None,
        ),
    )
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, report=report)
    list(segments)

    assert (report.language, report.language_probability) == ("et", 0.75)


def test_a_language_the_model_does_not_publish_is_refused(monkeypatch, vault):
    from evermatter.extract import UnsupportedLanguage

    audio = _recording(vault)
    backend, _window = _resumable_backend(monkeypatch, [])
    _knows_languages(backend)

    segments, _label = backend.transcribe(audio, vault_root=vault, language="xx")
    with pytest.raises(UnsupportedLanguage):
        list(segments)


def test_progress_made_under_another_language_request_is_not_resumed(monkeypatch, vault):
    audio = _recording(vault)
    backend, window = _resumable_backend(monkeypatch, [], stop_after=1)
    _knows_languages(backend)
    segments, _label = backend.transcribe(audio, vault_root=vault)
    with pytest.raises(_Stopped):
        list(segments)

    again = []
    backend, _window = _resumable_backend(monkeypatch, again)
    _knows_languages(backend)
    segments, _label = backend.transcribe(audio, vault_root=vault, language="et")
    list(segments)

    assert again == [0, window, 2 * window]


def test_a_stop_resumes_the_track_it_stopped_and_never_transcribes_a_finished_track_again(monkeypatch, vault):
    from evermatter import onnx_asr_runtime
    from evermatter.speech_tracks import Track

    host, guest = Track("Host", stream=0), Track("Guest", stream=1)
    audio = _recording(vault)
    first = []
    backend, window = _resumable_backend(monkeypatch, first, stop_after=4)
    assert [s.text for s in backend.transcribe(audio, vault_root=vault, track=host)[0]] == ["window 0", "window 1", "window 2"]
    segments, _label = backend.transcribe(audio, vault_root=vault, track=guest)
    with pytest.raises(_Stopped):
        list(segments)
    # Three windows of the host and one of the guest: a stop that moved either track forward is progress.
    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 4 * window

    second = []
    backend, _window = _resumable_backend(monkeypatch, second)
    assert [s.text for s in backend.transcribe(audio, vault_root=vault, track=host)[0]] == ["window 0", "window 1", "window 2"]
    assert [s.text for s in backend.transcribe(audio, vault_root=vault, track=guest)[0]] == ["window 0", "window 1", "window 2"]

    assert second == [window, 2 * window], "only the guest's two unfinished windows were transcribed"
    onnx_asr_runtime.discard_progress(vault, RECORDING)
    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 0


def test_a_crash_after_every_track_is_transcribed_keeps_each_tracks_progress_until_publication(monkeypatch, vault, tmp_path):
    from evermatter import extract, onnx_asr_runtime, speech_tracks

    class Killed(BaseException):
        """The worker process dies between the last track and publication, as a hard memory limit kills it."""

    def killed(*_args):
        raise Killed

    audio = _recording(vault)
    tracks = [{"name": "Host", "stream": 0}, {"name": "Guest", "stream": 1}]
    first = []
    backend, window = _resumable_backend(monkeypatch, first)
    _knows_languages(backend)
    monkeypatch.setattr(extract, "get_transcriber", lambda: backend)
    monkeypatch.setattr(extract, "_diarizer_sidecar_python", lambda: tmp_path / "python")
    monkeypatch.setattr(speech_tracks, "export_wav", killed)

    with pytest.raises(Killed):
        extract.extract_text(audio, media_type="audio", vault_root=vault, timestamps=True, diarize=True, tracks=tracks)

    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 6 * window

    again = []
    backend, _window = _resumable_backend(monkeypatch, again)
    _knows_languages(backend)
    monkeypatch.setattr(extract, "get_transcriber", lambda: backend)
    result = extract.extract_text(audio, media_type="audio", vault_root=vault, timestamps=True, diarize=False, tracks=tracks)

    assert again == [], "no window of either track is transcribed again"
    assert result.text.splitlines()[0] == "[0:00] [Host]: window 0"


def test_the_language_probability_is_a_softmax_over_the_models_language_tokens(monkeypatch):
    from evermatter import onnx_asr_runtime

    backend = onnx_asr_runtime.OnnxWhisperBackend()
    backend._languages = {50259: "<|en|>", ESTONIAN: "<|et|>"}
    backend._start_token = 1
    logits = np.zeros(ESTONIAN + 1)
    logits[50259], logits[ESTONIAN] = 0.0, 2.0
    monkeypatch.setattr(backend, "_step", lambda _encoding: lambda _tokens, _state: (logits, None))

    token, probability = backend._detect_language(object())

    assert token == ESTONIAN
    assert probability == pytest.approx(np.exp(2.0) / (np.exp(2.0) + 1.0))


def test_removing_a_recording_discards_its_partial_transcript(monkeypatch, vault):
    from evermatter import index_sync, onnx_asr_runtime

    audio = _recording(vault)
    backend, window = _resumable_backend(monkeypatch, [], stop_after=1)
    segments, _label = backend.transcribe(audio, vault_root=vault)
    with pytest.raises(_Stopped):
        list(segments)
    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == window

    audio.unlink()
    index_sync.delete_after_remove(vault, [RECORDING])

    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 0


@pytest.mark.parametrize("content", ["{not json", "[]", '{"format": 1}', '{"next_offset": "48000"}'])
def test_an_unreadable_progress_record_counts_as_no_progress(vault, content):
    from evermatter import onnx_asr_runtime

    path = onnx_asr_runtime._progress_path(vault, RECORDING)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)

    assert onnx_asr_runtime.progress_offset(vault, RECORDING) == 0


def test_a_decode_that_ends_on_a_lone_timestamp_continues_from_it():
    from evermatter.onnx_asr_runtime import split_window

    # (0.0 a 5.0)(5.0 b <lone 10.0>): the cut segment resumes at its own timestamp.
    plan = split_window(
        [TS, 1, TS + 250, TS + 250, 2, TS + 500],
        timestamp_begin=TS,
        window_samples=WINDOW,
        rate=RATE,
    )

    assert plan.seek == 500 * STEP
    assert [segment.tokens for segment in plan.segments] == [(1,), (2,)]


def test_a_lone_timestamp_at_the_window_start_advances_the_whole_window():
    from evermatter.onnx_asr_runtime import split_window

    plan = split_window([TS, 1, TS], timestamp_begin=TS, window_samples=WINDOW, rate=RATE)

    assert plan.seek == WINDOW


def _policy(monkeypatch, *, per_window, continue_single_timestamp):
    """The ONNX decoding switches set as given, through the loader every backend built after this reads."""
    import copy

    from evermatter import media_models

    real = media_models.model_spec

    def spec(kind):
        value = copy.deepcopy(real(kind))
        if kind == "speech":
            value["decoding"].update(per_window=per_window, continue_single_timestamp=continue_single_timestamp)
        return value

    monkeypatch.setattr(media_models, "model_spec", spec)


def _multilingual_backend(monkeypatch, detections, *, shipped_policy=False):
    """A resumable backend whose `_recognize` returns scripted detections; the loop's own choices are what run.

    The shipped policy leaves per-window detection off, so the backend turns both mechanisms on, unless the
    test asks for the shipped policy.
    """
    if not shipped_policy:
        _policy(monkeypatch, per_window=True, continue_single_timestamp=True)
    backend, window = _resumable_backend(monkeypatch, [])
    backend._languages = {50259: "<|en|>", ESTONIAN: "<|et|>"}
    backend._language_ids = {"en": 50259, "et": ESTONIAN}
    backend._start_token = 1
    backend._model = type("_M", (), {"asr": None})()  # _recognize is stubbed below anyway
    calls = []

    def detect(_encoding):
        return detections[min(len(calls) - 1, len(detections) - 1)]

    def recognize(_waveform, language, seed, *, slice_seconds=None):
        calls.append(language)
        detected, probability = detect(None)
        chosen = language if language is not None else detected
        return chosen, detected, (TS, seed // window, TS + 1500), probability, None, None

    monkeypatch.setattr(backend, "_recognize", recognize)
    return backend, window, calls


def test_per_window_detection_never_forces_the_previous_window_language(monkeypatch, vault):
    """The loop cannot look ahead, so a weak change is taken: no window is forced to the one before."""
    audio = _recording(vault)
    backend, _window, calls = _multilingual_backend(
        monkeypatch, [(50259, 0.95), (ESTONIAN, 0.4), (ESTONIAN, 0.97)]
    )

    segments, _label = backend.transcribe(audio, vault_root=vault, multilingual=True)
    languages = [segment.language for segment in segments]

    assert calls == [None, None, None]
    assert languages == ["en", "et", "et"]


def test_per_window_segments_carry_their_windows_detection(monkeypatch, vault):
    from evermatter.asr_facts import AsrFacts

    audio = _recording(vault)
    backend, _window, _calls = _multilingual_backend(monkeypatch, [(50259, 0.95), (ESTONIAN, 0.99)])
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, multilingual=True, report=report)
    segs = list(segments)

    assert [s.language for s in segs] == ["en", "et", "et"]
    assert [s.detected_language for s in segs] == ["en", "et", "et"]
    assert [s.window for s in segs] == [0, 1 * (30 * RATE), 2 * (30 * RATE)]
    assert report.language_mode == "multilingual"


def test_window_slices_detect_each_slice_and_a_refused_decoder_stays_refused(monkeypatch):
    """`language_mixed` reads per-slice detections; a decoder that needs the whole
    window refuses once, and no slice probe runs again."""
    from evermatter.onnx_asr_runtime import OnnxWhisperBackend

    backend = OnnxWhisperBackend()
    backend._languages = {50259: "<|en|>", ESTONIAN: "<|et|>"}
    encoding = np.zeros((1, 1500))
    seen = []

    def detect(enc):
        seen.append(enc.shape[1])
        return (ESTONIAN, 0.93)

    monkeypatch.setattr(backend, "_detect_language", detect)

    slices = backend._detect_slices(encoding, 10.0, 30.0)

    assert slices == (("et", 0.93),) * 3
    assert seen == [500, 500, 500]

    calls = []

    def refuses(enc):
        calls.append(enc.shape[1])
        raise RuntimeError("decoder needs the whole window")

    monkeypatch.setattr(backend, "_detect_language", refuses)

    assert backend._detect_slices(encoding, 10.0, 30.0) is None
    assert backend._slices_refused is True and calls == [500]
    assert backend._detect_slices(encoding, 10.0, 30.0) is None and calls == [500]


def test_window_slices_read_an_ortvalue_encoding_through_its_methods(monkeypatch):
    """`whisper._encode` returns an OrtValue: `shape`/`numpy` are methods and it is not

    sliceable — indexing `shape` crashed every ONNX window before the fix.
    """
    pytest.importorskip("onnxruntime")  # a slice goes back to the decoder as an OrtValue
    from evermatter.onnx_asr_runtime import OnnxWhisperBackend

    backend = OnnxWhisperBackend()
    backend._languages = {50259: "<|en|>", ESTONIAN: "<|et|>"}
    seen = []

    class _Encoding:
        def __init__(self, array) -> None:
            self._array = array

        def shape(self):
            return self._array.shape

        def numpy(self):
            return self._array

    def detect(enc):
        seen.append(enc.numpy().shape[1] if callable(getattr(enc, "numpy", None)) else enc.shape[1])
        return (ESTONIAN, 0.93)

    monkeypatch.setattr(backend, "_detect_language", detect)

    slices = backend._detect_slices(_Encoding(np.zeros((1, 1500))), 10.0, 30.0)

    assert slices == (("et", 0.93),) * 3
    assert seen == [500, 500, 500]


def test_a_record_made_in_the_other_mode_is_not_resumed(monkeypatch, vault):
    import json as _json

    from evermatter import onnx_asr_runtime

    audio = _recording(vault)
    backend, window = _resumable_backend(monkeypatch, [], stop_after=1)
    segments, _label = backend.transcribe(audio, vault_root=vault)
    with pytest.raises(_Stopped):
        list(segments)
    path = onnx_asr_runtime._progress_path(vault, RECORDING)
    assert _json.loads(path.read_text())["per_window"] is False

    again = []
    _policy(monkeypatch, per_window=True, continue_single_timestamp=True)
    backend, _window = _resumable_backend(monkeypatch, again)
    segments, _label = backend.transcribe(audio, vault_root=vault, multilingual=True)
    list(segments)  # a window decoded in another mode does not carry over

    assert again == [0, window, 2 * window]


def test_the_speech_policy_ships_both_onnx_mechanisms_off_until_the_held_out_gate_turns_them_on() -> None:
    from evermatter import media_models

    decoding = media_models.model_spec("speech")["decoding"]

    assert decoding["per_window"] is False
    assert decoding["continue_single_timestamp"] is False
    assert decoding["revision"] == 4 and decoding["revision_without_continuation"] == 2


def test_by_default_the_engine_detects_once_per_file_and_refuses_the_per_window_mode(monkeypatch, vault):
    """The shipped policy is the engine before per-window detection: the first spoken window's language serves the whole file."""
    from evermatter.asr_facts import AsrFacts
    from evermatter.extract import MultilingualUnsupported

    audio = _recording(vault)
    backend, _window, calls = _multilingual_backend(
        monkeypatch, [(50259, 0.95), (ESTONIAN, 0.4), (ESTONIAN, 0.97)], shipped_policy=True
    )

    assert backend.supports_per_window is False
    with pytest.raises(MultilingualUnsupported):
        backend.transcribe(audio, vault_root=vault, multilingual=True)
    report = AsrFacts()
    segments, _label = backend.transcribe(audio, vault_root=vault, report=report)

    assert [segment.language for segment in segments] == ["en", "en", "en"]
    assert calls == [None, 50259, 50259]
    assert report.language_mode == "single"  # the sidecar's asr_language_mode, as mlx-whisper records it
    with pytest.raises(MultilingualUnsupported):
        backend.detect_windows(audio, vault_root=vault)


def test_with_per_window_on_the_engine_detects_each_window(monkeypatch, vault):
    audio = _recording(vault)
    backend, _window, calls = _multilingual_backend(monkeypatch, [(50259, 0.95), (ESTONIAN, 0.97), (ESTONIAN, 0.97)])

    assert backend.supports_per_window is True
    segments, _label = backend.transcribe(audio, vault_root=vault, multilingual=True)

    assert [segment.language for segment in segments] == ["en", "et", "et"]
    assert calls == [None, None, None]


def test_with_the_continuation_off_a_lone_timestamp_skips_the_window_as_before():
    from evermatter.onnx_asr_runtime import split_window

    tokens = [TS, 1, TS + 250, TS + 250, 2, TS + 500]
    options = dict(timestamp_begin=TS, window_samples=WINDOW, rate=RATE)

    continued = split_window(tokens, **options)
    skipped = split_window(tokens, **options, continue_single_timestamp=False)

    assert continued.seek == 500 * STEP
    assert skipped.seek == WINDOW
    assert skipped.segments == continued.segments


def test_by_default_the_decoding_carries_the_previous_revision(monkeypatch, vault):
    audio = _recording(vault)
    backend, _window = _resumable_backend(monkeypatch, [])

    _segments, label = backend.transcribe(audio, vault_root=vault)

    assert label.endswith(":decoding-2")


def test_with_the_continuation_on_the_decoding_carries_the_new_revision(monkeypatch, vault):
    audio = _recording(vault)
    _policy(monkeypatch, per_window=False, continue_single_timestamp=True)
    backend, _window = _resumable_backend(monkeypatch, [])

    _segments, label = backend.transcribe(audio, vault_root=vault)

    assert label.endswith(":decoding-4")


# --- vocabulary hints: terms go before the start token, and only in decoding windows

PREVIOUS, START, ENGLISH, TASK = 4, 5, 1, 6  # token ids inside the stand-in decoder's vocabulary of 12


class _Decoder:
    """The ONNX decoder stand-in: it ends every window after its first timestamp and keeps each prompt it is given."""

    def __init__(self):
        self.prompts = []

    def _encode(self, _waveform, _lengths):
        return object()

    def _create_state(self):
        return []

    def _decode(self, tokens, state, _encoding):
        if not state:  # a decode's first call carries the prompt; later calls repeat it with the tokens generated
            self.prompts.append(tokens[0].tolist())
            state.append(True)
        logits = np.full((1, tokens.shape[1], VOCAB), -20.0)
        logits[..., END] = 10.0
        return logits, state


def _hinting_backend(monkeypatch, *, encoder="bytes"):
    """A backend that runs its own decode over `_Decoder`; `encoder` is its hint tokenizer, None for an artifact without one."""
    backend, _window = _resumable_backend(monkeypatch, [])
    backend.__dict__.pop("_recognize")  # the real decode, not the scripted window
    backend._model = type("_Model", (), {"asr": _Decoder()})()
    backend._start_token, backend._previous_token, backend._prompt_tokens = START, PREVIOUS, (TASK,)
    backend._suppressed = backend._begin_suppressed = np.array([], dtype=np.int64)
    backend._end_token, backend._max_initial_timestamp = END, VOCAB - TS - 1
    backend._languages, backend._language_ids = {ENGLISH: "<|en|>"}, {"en": ENGLISH}
    backend._encode_hints = (lambda text: list(text.encode())) if encoder == "bytes" else encoder
    return backend, backend._model.asr


def _terms(*names):
    from evermatter.speech_hints_catalogue import HintTerm

    return tuple(HintTerm(name, "recording") for name in names)


def test_with_terms_requested_the_shipped_policy_sends_no_prompt_tokens_and_reports_hints_off(monkeypatch, vault):
    """The ONNX engine ships hints off (`decoding.hints.max_tokens: 0`) until a corrected decoder:
    a decode with terms builds the same prompt as one without, and reports `disabled`."""
    from evermatter.asr_facts import AsrFacts

    audio = _recording(vault)
    backend, decoder = _hinting_backend(monkeypatch)
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms("Vantor"), report=report)
    list(segments)

    # The first call is the language detection, which never sees a term; every window then decodes without one.
    assert decoder.prompts[0] == [START]
    assert set(map(tuple, decoder.prompts[1:])) == {(START, ENGLISH, TASK)}
    assert report.hints_state == "disabled" and report.hints is None and report.hints_dropped is None


@pytest.mark.parametrize("hints", [None, ()], ids=["no-argument", "no-term"])
def test_with_no_term_the_prompt_is_the_one_before_hints(monkeypatch, vault, hints):
    audio = _recording(vault)
    backend, decoder = _hinting_backend(monkeypatch)
    options = {} if hints is None else {"hints": hints}

    segments, _label = backend.transcribe(audio, vault_root=vault, **options)
    list(segments)

    assert decoder.prompts[0] == [START]
    assert set(map(tuple, decoder.prompts[1:])) == {(START, ENGLISH, TASK)}


def test_the_terms_that_fit_the_budget_are_packed_whole_and_reported(monkeypatch, vault):
    from evermatter import speech_hints
    from evermatter.asr_facts import AsrFacts

    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 12)  # " Vantor" is 7 tokens; with a second term 21
    audio = _recording(vault)
    backend, decoder = _hinting_backend(monkeypatch)
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms("Vantor", "Kestrel Labs"), report=report)
    list(segments)

    assert set(map(tuple, decoder.prompts[1:])) == {(PREVIOUS, *b" Vantor", START, ENGLISH, TASK)}
    assert report.hints == [{"term": "Vantor", "source": "recording"}] and report.hints_dropped == 1


def test_an_artifact_without_the_tokenizer_file_decodes_as_before_and_reports_unsupported(monkeypatch, vault):
    from evermatter import speech_hints
    from evermatter.asr_facts import AsrFacts

    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 12)  # an enabled engine, for the artifact case
    audio = _recording(vault)
    backend, decoder = _hinting_backend(monkeypatch, encoder=None)
    report = AsrFacts()

    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms("Vantor"), report=report)
    list(segments)

    assert set(map(tuple, decoder.prompts[1:])) == {(START, ENGLISH, TASK)}
    assert (report.hints_state, report.hints) == ("unsupported", None)


def _stopped_after_one_window(monkeypatch, audio, vault, terms):
    from evermatter import speech_hints

    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 220)  # an enabled engine, for the resume key
    backend, window = _resumable_backend(monkeypatch, [], stop_after=1)
    backend._encode_hints = lambda text: list(text.encode())
    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms(*terms))
    with pytest.raises(_Stopped):
        list(segments)
    return window


def test_a_resume_with_other_terms_starts_the_file_again(monkeypatch, vault):
    audio = _recording(vault)
    window = _stopped_after_one_window(monkeypatch, audio, vault, ["Vantor"])

    again = []
    backend, _window = _resumable_backend(monkeypatch, again)
    backend._encode_hints = lambda text: list(text.encode())
    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms("Kestrel"))
    list(segments)

    assert again == [0, window, 2 * window]


def test_a_resume_with_the_same_terms_continues_after_the_last_finished_window(monkeypatch, vault):
    audio = _recording(vault)
    window = _stopped_after_one_window(monkeypatch, audio, vault, ["Vantor"])

    again = []
    backend, _window = _resumable_backend(monkeypatch, again)
    backend._encode_hints = lambda text: list(text.encode())
    segments, _label = backend.transcribe(audio, vault_root=vault, hints=_terms("Vantor"))
    list(segments)

    assert again == [window, 2 * window]
