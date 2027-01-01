"""Named-speaker attribution wired into extract._diarize (pyannote + ECAPA patched).

No real models run: `_run_diarization` is stubbed to fixed turns, `voice_embed.embed_turns` to
fixed vectors, and the profile store / vault resolution are patched. Covers the contract cases —
enrolled→named, unknown→anonymous, no-profiles→byte-identical, too-short→anonymous,
embedder-failure→unavailable — plus that the resolved name reaches the structured `speakers` field
that flows to the sidecar.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import (
    extract,
    media_models,
    speaker_assignment,
    speaker_policy,
    vault,
    voice_embed,
    voice_profiles,
)
from evermatter.speaker_attribution import Profile


@pytest.fixture(autouse=True)
def decoded_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests name audio files that do not exist; the decoder returns canned samples."""
    monkeypatch.setattr(extract, "_decode_audio_float32", lambda _path: [0.0])


class _FakeSeg:
    def __init__(self, text: str, start: float, end: float) -> None:
        self.text = text
        self.start = start
        self.end = end
        self.seek = 0  # the frame where the engine's window starts


class _FakeWhisper:
    frames_per_second = 100

    def __init__(self, segs: list) -> None:
        self._segs = segs

    def transcribe(self, audio, **options):  # faster-whisper returns (segments_generator, info)
        return iter(self._segs), None


# Orthogonal unit "voiceprints": the enrolled owner vs. two distinct unknown voices (cosine ~0,
# so the two strangers don't merge into one anonymous cluster either).
_OWNER = np.array([1.0, 0.0, 0.0])
_STRANGER = np.array([0.0, 1.0, 0.0])
_STRANGER2 = np.array([0.0, 0.0, 1.0])

# Two segments diarized into two distinct raw clusters, one per second.
_SEGS = [_FakeSeg("hello there", 0.0, 1.0), _FakeSeg("general kenobi", 1.0, 2.0)]
_TURNS = [(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")]


def _wire(monkeypatch, *, profiles, embed):
    """Enable diarization and patch the whisper, pyannote, profile-store, and embedder seams."""
    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(list(_SEGS)))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(_TURNS))
    monkeypatch.setattr(vault, "resolve_vault", lambda: Path("/vault"))
    monkeypatch.setattr(
        voice_profiles,
        "load_profiles",
        lambda _path, **_kwargs: dict(profiles),
    )
    if embed is not None:  # None keeps the real embed_turns
        monkeypatch.setattr(
            voice_embed,
            "embed_turns",
            lambda path, spans_by_label: {
                label: [embed(path, [span]) for span in spans] for label, spans in spans_by_label.items()
            },
        )


def test_enrolled_voice_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    # SPEAKER_00 (starts at 0.0) is the owner; SPEAKER_01 is unknown.
    def embed(_path, spans):
        return _OWNER if spans[0][0] < 1.0 else _STRANGER

    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=embed)
    r = extract._transcribe(Path("x.wav"), "audio")

    assert "[Alex]: hello there" in r.text
    assert "[Speaker A]: general kenobi" in r.text  # the unknown cluster stays anonymous
    assert r.engine.endswith("+diarized")
    # The resolved name reaches the structured field that media_worker → preserve persist.
    assert [t["speaker"] for t in r.speakers] == ["Alex", "Speaker A"]


def test_unknown_voice_stays_anonymous(monkeypatch: pytest.MonkeyPatch) -> None:
    # Both clusters embed far from the only profile (and from each other) → two anonymous voices.
    def embed(_path, spans):
        return _STRANGER if spans[0][0] < 1.0 else _STRANGER2

    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=embed)
    r = extract._transcribe(Path("x.wav"), "audio")

    assert "Alex" not in r.text
    assert "[Speaker A]: hello there" in r.text
    assert "[Speaker B]: general kenobi" in r.text
    assert all(t["speaker"].startswith("Speaker ") for t in r.speakers)


def test_no_profiles_is_byte_identical_to_anonymous(monkeypatch: pytest.MonkeyPatch) -> None:
    # Zero profiles → the named layer returns None and never loads the embedder.
    def _must_not_embed(_p, _s):
        raise AssertionError("the embedder must not run when no profiles are enrolled")

    _wire(monkeypatch, profiles={}, embed=_must_not_embed)
    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == "[Speaker A]: hello there\n[Speaker B]: general kenobi"
    assert [t["speaker"] for t in r.speakers] == ["Speaker A", "Speaker B"]


def test_a_voice_too_short_to_embed_leaves_every_voice_anonymous(monkeypatch: pytest.MonkeyPatch) -> None:
    # No span long enough to embed → None → wholly anonymous (never partially named).
    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=lambda _p, _s: None)
    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == "[Speaker A]: hello there\n[Speaker B]: general kenobi"
    assert [t["speaker"] for t in r.speakers] == ["Speaker A", "Speaker B"]
    assert r.speaker_verification == "anonymous"


def _cuda_mismatch(*_args) -> None:
    raise RuntimeError("Detected that PyTorch and TorchAudio were compiled with different CUDA versions.")


@pytest.mark.parametrize("fails_at", ["model load", "every span"])
def test_an_embedder_that_cannot_embed_records_attribution_unavailable(
    monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    # A torchaudio built for another CUDA version stopped the model from loading; the page said
    # `anonymous`, which claims the voices were compared and none matched.
    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=None)
    monkeypatch.setattr(voice_embed, "_VOICE_MODEL", None)
    if fails_at == "model load":
        monkeypatch.setattr(voice_embed, "_load_voice_model", _cuda_mismatch)
    else:
        monkeypatch.setattr(voice_embed, "_load_voice_model", lambda: SimpleNamespace(encode_batch=_cuda_mismatch))
        monkeypatch.setattr(voice_embed, "_load_audio", lambda _path: (np.zeros((1, 32000), dtype=np.float32), 16000))
        monkeypatch.setattr(voice_embed, "_disable_tf32", lambda: None)

    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.speaker_verification == "unavailable"
    assert r.text == "[Speaker A]: hello there\n[Speaker B]: general kenobi"  # the turns stay, unnamed
    assert r.engine.endswith("+diarized")


def test_resolution_failure_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    # resolve_vault blowing up (e.g. EVERMATTER_VAULT_PATH unset) must degrade, not crash.
    def _boom():
        raise RuntimeError("EVERMATTER_VAULT_PATH is not set")

    monkeypatch.setenv("EVERMATTER_DIARIZE", "1")
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(list(_SEGS)))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(_TURNS))
    monkeypatch.setattr(vault, "resolve_vault", _boom)
    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == "[Speaker A]: hello there\n[Speaker B]: general kenobi"
    assert r.speaker_verification == "unavailable"  # no profile was read, so nothing was compared



# A far-field voice as the replay on public meeting audio showed it: the cluster's mean misses the floor,
# because the room's reverberation and the other turns in the cluster pull it away from the close-enrolled
# profile, while its longest turn still points at the profile.
_FAR_TURN = 0.6 * _OWNER + 0.8 * _STRANGER  # cosine 0.6 with the owner
_FAR_TURNS = [(0.0, 4.0, "SPEAKER_00"), (4.0, 5.0, "SPEAKER_00"), (5.0, 7.0, "SPEAKER_01")]
_FAR_SEGS = [_FakeSeg("the budget is fine", 0.0, 4.0), _FakeSeg("mm hm", 4.0, 5.0), _FakeSeg("agreed", 5.0, 7.0)]


@pytest.mark.parametrize("enrolled", [True, False])
def test_a_diarized_recording_yields_prints_only_of_the_voices_no_profile_names(monkeypatch, enrolled: bool) -> None:
    """Catches a print of the owner's own enrolled voice, or no print when nobody is enrolled yet."""
    def embed(_path, spans):
        return _OWNER if spans[0][0] < 1.0 else _STRANGER

    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)} if enrolled else {}, embed=embed)
    _with_turn_values(monkeypatch, min_print_seconds=0.5)
    monkeypatch.setattr(extract, "_prints_wanted", lambda _vault: True)

    r = extract._transcribe(Path("x.wav"), "audio")

    starts = sorted(found["turns"][0][0] for found in r.voice_prints)
    assert starts == ([1.0] if enrolled else [0.0, 1.0])
    stranger = next(found for found in r.voice_prints if found["turns"][0][0] == 1.0)
    assert np.allclose(stranger["centroid"], _STRANGER)


def test_no_print_is_taken_while_prints_are_off(monkeypatch) -> None:
    """Catches a stranger's voiceprint computed for a vault whose owner never turned prints on."""
    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=lambda _p, spans: _STRANGER)
    _with_turn_values(monkeypatch, min_print_seconds=0.5)
    monkeypatch.setattr(extract, "_prints_wanted", lambda _vault: False)

    assert extract._transcribe(Path("x.wav"), "audio").voice_prints is None


def _far_field_vectors(_path, spans):
    start = spans[0][0]
    return {0.0: _FAR_TURN, 4.0: _STRANGER, 5.0: _STRANGER2}[start]


def _with_turn_values(monkeypatch, **values) -> None:
    policy = dataclasses.replace(speaker_policy.current(), **values)
    monkeypatch.setattr(speaker_policy, "current", lambda: policy)


@pytest.mark.parametrize("calibrated", [True, False])
def test_a_far_field_turn_is_named_only_with_calibrated_turn_values(monkeypatch, calibrated: bool) -> None:
    """Catches a far-field voice that stays anonymous, and a turn named on a guessed value."""
    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=_far_field_vectors)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(list(_FAR_SEGS)))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(_FAR_TURNS))
    if calibrated:
        _with_turn_values(monkeypatch, turn_threshold=0.5, min_turn_seconds=2.0)
    else:
        _with_turn_values(monkeypatch, turn_threshold=None, min_turn_seconds=None)

    r = extract._transcribe(Path("x.wav"), "audio")

    if calibrated:
        # The long turn takes the name; the cluster's short turn and the other voice keep anonymous labels.
        assert r.text == "[Alex]: the budget is fine\n[Speaker A]: mm hm\n[Speaker B]: agreed"
        assert r.speaker_verification == "profile-matched"
    else:
        assert r.text == "[Speaker A]: the budget is fine mm hm\n[Speaker B]: agreed"
        assert r.speaker_verification == "anonymous"


def test_a_turn_that_scores_almost_as_high_on_a_second_profile_is_not_named(monkeypatch) -> None:
    """Catches a turn of another enrolled speaker that takes the owner's name."""
    close_voice = np.array([0.97, 0.0, 0.243])  # an enrolled voice that sounds like the owner's
    profiles = {"Alex": Profile("Alex", _OWNER), "Sam": Profile("Sam", close_voice)}
    _wire(monkeypatch, profiles=profiles, embed=_far_field_vectors)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(list(_FAR_SEGS)))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(_FAR_TURNS))
    _with_turn_values(monkeypatch, turn_threshold=0.5, min_turn_seconds=2.0)

    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == "[Speaker A]: the budget is fine mm hm\n[Speaker B]: agreed"


def test_every_cluster_and_turn_of_a_recording_takes_one_model_load_and_one_decode(monkeypatch) -> None:
    """Catches matching single turns by decoding the recording again for each turn or cluster."""
    loads: list[int] = []
    decodes: list[int] = []

    def load():
        loads.append(1)
        return SimpleNamespace(encode_batch=lambda chunk: np.ones((1, 1, 3), dtype=np.float32))

    def decode(_path):
        decodes.append(1)
        return np.zeros((1, 16000 * 8), dtype=np.float32), 16000

    _wire(monkeypatch, profiles={"Alex": Profile("Alex", _OWNER)}, embed=None)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(list(_FAR_SEGS)))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(_FAR_TURNS))
    monkeypatch.setattr(voice_embed, "_VOICE_MODEL", None)
    monkeypatch.setattr(voice_embed, "_load_voice_model", load)
    monkeypatch.setattr(voice_embed, "_load_audio", decode)
    monkeypatch.setattr(voice_embed, "_disable_tf32", lambda: None)
    _with_turn_values(monkeypatch, turn_threshold=0.99, min_turn_seconds=0.5)

    extract._transcribe(Path("x.wav"), "audio")

    assert (len(loads), len(decodes)) == (1, 1)


_RATE = media_models.model_spec("speech")["sample_rate"]


def _timed_audio(_path) -> np.ndarray:
    """Ten seconds whose every sample holds its own time, so a fake engine can tell which stretch it decodes."""
    return np.arange(10 * _RATE) / _RATE


class _ClipWhisper(_FakeWhisper):
    """Returns the whole transcript, and for a clip the text that `parts` gives for the time where it starts."""

    def __init__(self, segs: list, parts: dict) -> None:
        super().__init__(segs)
        self._parts = parts

    def transcribe(self, audio, **options):
        clip = options.get("clip_timestamps")
        if clip is None:
            return super().transcribe(audio, **options)
        start = round(float(audio[round(float(clip[0]) * _RATE)]), 3)
        text = self._parts[start]
        return iter([_FakeSeg(text, start, start + float(clip[1]) - float(clip[0]))] if text else []), None


_LONG_LINE = [_FakeSeg("so the plan is yes exactly and then we ship it", 0.0, 10.0)]


@pytest.mark.parametrize(
    ("interjection", "parts", "expected", "counts"),
    [
        pytest.param(
            (4.0, 6.0),
            {0.0: "so the plan is", 4.0: "yes exactly", 6.0: "and then we ship it"},
            "[Speaker A]: so the plan is\n[Speaker B]: yes exactly\n[Speaker A]: and then we ship it",
            ("1", "0"),
            id="an interjection gets its own line",
        ),
        pytest.param(
            (4.0, 4.5),
            {},
            "[Speaker A]: so the plan is yes exactly and then we ship it",
            ("0", "0"),
            id="a short overlap stays whole",
        ),
        pytest.param(
            (4.0, 6.0),
            {0.0: "so the plan is", 4.0: "", 6.0: "and then we ship it"},
            "[Speaker A]: so the plan is yes exactly and then we ship it",
            ("0", "1"),
            id="a part without text leaves the line whole",
        ),
        pytest.param(
            (4.0, 6.0),
            {0.0: "so the plan is", 4.0: "yes exactly", 6.0: "then we ship it"},
            "[Speaker A]: so the plan is yes exactly and then we ship it",
            ("0", "1"),
            id="a word lost at the edge of a part leaves the line whole",
        ),
        pytest.param(
            (4.0, 6.0),
            {0.0: "So, the plan is...", 4.0: "Yes, exactly!", 6.0: "And than we ship it."},
            "[Speaker A]: So, the plan is...\n[Speaker B]: Yes, exactly!\n[Speaker A]: And than we ship it.",
            ("1", "0"),
            id="a word heard as another one is no loss",
        ),
    ],
)
def test_a_line_that_spans_an_interjection_is_split_at_the_turn(monkeypatch, tmp_path, interjection, parts, expected, counts):
    """Catches an interjection inside a long line that keeps the other speaker's label."""
    from evermatter import preserve

    a, b = interjection
    turns = [(0.0, a, "SPEAKER_00"), (a, b, "SPEAKER_01"), (b, 10.0, "SPEAKER_00")]
    _wire(monkeypatch, profiles={}, embed=None)
    monkeypatch.setattr(extract, "_decode_audio_float32", _timed_audio)
    monkeypatch.setattr(extract, "_get_whisper", lambda: _ClipWhisper(list(_LONG_LINE), parts))
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(turns))

    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == expected
    # The sidecar counts what was split and what stayed whole, so a reader sees how far the lines are cut.
    sidecar = preserve._set_asr_facts("---\ntitle: x\n---\n", r.asr)
    assert (f"asr_lines_split: {counts[0]}" in sidecar, f"asr_lines_left_whole: {counts[1]}" in sidecar) == (True, True)


@pytest.mark.parametrize(
    ("turns", "decoded"),
    [
        pytest.param([(0.0, 0.3, "B"), (0.3, 6.0, "A"), (6.0, 8.0, "B"), (8.0, 10.0, "A")],
                     [(0.0, 6.0), (6.0, 8.0), (8.0, 10.0)], id="a sliver at the edge of a line that is split elsewhere"),
        pytest.param([(0.0, 3.0, "A"), (3.0, 3.4, "B"), (3.4, 5.0, "A"), (5.0, 5.4, "B"), (5.4, 7.0, "A"), (7.0, 7.4, "B"),
                      (7.4, 10.0, "A")], [], id="slivers that only together reach the shortest part"),
        pytest.param([(0.0, 4.0, "A"), (4.2, 4.5, "C"), (4.5, 10.0, "B")], [(0.0, 4.2), (4.2, 10.0)],
                     id="a gap and a third voice between two speakers"),
    ],
)
def test_no_part_is_shorter_than_the_shortest_that_is_decoded_alone(turns, decoded) -> None:
    """Catches a fraction of a second decoded alone, which the engine answers with a phrase that nobody said."""
    asked: list = []

    def decode(parts):
        asked.extend((start, end) for start, end, _track, _language in parts)
        return [_LONG_LINE[0].text] * len(parts)

    held = speaker_assignment.split_lines(
        list(_LONG_LINE), [speaker_assignment.Turn(*turn) for turn in turns],
        speaker_of=lambda turn: turn.label, min_split_seconds=1.0, decode_parts=decode,
    )

    assert asked == decoded
    assert (held.split, len(held.segments)) == (int(bool(decoded)), len(decoded) or 1)


def test_what_the_engine_says_of_a_short_rest_of_a_part_is_left_out(monkeypatch) -> None:
    """Catches the phrase that the engine makes up when it reads on into the last fraction of a second of a part."""
    lines = [_FakeSeg("we start here", 0.0, 3.0), _FakeSeg("and we end here", 3.0, 5.4), _FakeSeg("Thank you.", 5.4, 6.0)]
    lines[1].seek, lines[2].seek = 300, 540
    monkeypatch.setattr(extract, "_get_whisper", lambda: _FakeWhisper(lines))
    monkeypatch.setattr(extract, "_decode_audio_float32", _timed_audio)

    assert extract.FasterWhisperBackend().decode_parts(Path("x.wav"), [(0.0, 6.0, None, "en")]) == ["we start here and we end here"]


@pytest.mark.parametrize(("parts", "split"), [(["今日は潮の話です。", "はい、わかりました"], 1), (["今日は潮の話", "はい、わかりました"], 0)])
def test_a_script_without_spaces_loses_no_character_to_a_split(parts: list[str], split: int) -> None:
    """Catches a line without spaces that counts as one word, so most of it can go unseen."""
    held = speaker_assignment.split_lines(
        [_FakeSeg("今日は潮の話です、はいわかりました", 0.0, 10.0)],
        [speaker_assignment.Turn(0.0, 5.0, "A"), speaker_assignment.Turn(5.0, 10.0, "B")],
        speaker_of=lambda turn: turn.label, min_split_seconds=1.0, decode_parts=lambda _parts: parts,
    )
    assert (held.split, held.left_whole) == (split, 1 - split)


def test_the_mark_for_unread_speech_is_never_split() -> None:
    """Catches a mark that is decoded again, so doubted text takes its place."""
    line = _FakeSeg(extract.UNREAD_SPEECH, 0.0, 10.0)
    held = speaker_assignment.split_lines(
        [line], [speaker_assignment.Turn(0.0, 5.0, "A"), speaker_assignment.Turn(5.0, 10.0, "B")],
        speaker_of=lambda turn: turn.label, min_split_seconds=1.0, decode_parts=lambda parts: ["words"] * len(parts),
        unread=extract.UNREAD_SPEECH,
    )

    assert held.segments == [line]


def test_a_line_with_word_timings_is_split_by_its_words_without_a_second_decode(monkeypatch) -> None:
    """Catches words put in the other speaker's line, or a clip decode when the engine gave word timings."""
    line = _FakeSeg("so the plan yes exactly and then", 0.0, 10.0)
    line.words = [
        SimpleNamespace(word=" so the", start=0.0, end=1.5),
        SimpleNamespace(word=" plan", start=1.5, end=3.8),
        SimpleNamespace(word=" yes exactly", start=4.1, end=5.7),
        SimpleNamespace(word=" and then", start=6.2, end=9.0),
    ]
    turns = [(0.0, 4.0, "SPEAKER_00"), (4.0, 6.0, "SPEAKER_01"), (6.0, 10.0, "SPEAKER_00")]
    _wire(monkeypatch, profiles={}, embed=None)
    clips: list = []
    whisper = _ClipWhisper([line], {})
    monkeypatch.setattr(whisper, "transcribe", lambda audio, **o: clips.append(o) or _FakeWhisper([line]).transcribe(audio))
    monkeypatch.setattr(extract, "_get_whisper", lambda: whisper)
    monkeypatch.setattr(extract, "_run_diarization", lambda p: list(turns))

    r = extract._transcribe(Path("x.wav"), "audio")

    assert r.text == "[Speaker A]: so the plan\n[Speaker B]: yes exactly\n[Speaker A]: and then"
    assert not [o for o in clips if "clip_timestamps" in o]


@pytest.mark.parametrize("enrolled, stored", [(True, 0), (False, 1)])
def test_a_voice_that_no_profile_was_compared_with_is_no_stranger(monkeypatch, enrolled: bool, stored: int) -> None:
    """Defect: an enrolled voice is kept as an unknown one, because another speaker was too short to embed."""
    owner = np.eye(1, 192, dtype=np.float32)[0]
    _wire(monkeypatch, profiles={"Alex": Profile("Alex", owner)} if enrolled else {}, embed=None)
    monkeypatch.setattr(voice_embed, "embed_turns", lambda _path, _spans: {"SPEAKER_00": [owner], "SPEAKER_01": [None]})
    prints: dict = {}

    named = extract._resolve_named_labels(
        Path("x.wav"), [(0.0, 12.0, "SPEAKER_00"), (12.0, 12.2, "SPEAKER_01")], vault_root=Path("/vault"), prints=prints)

    assert named is None
    assert len(prints.get("found", ())) == stored
