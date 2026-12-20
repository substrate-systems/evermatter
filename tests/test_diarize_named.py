"""Named-speaker attribution wired into extract._diarize (pyannote + ECAPA patched).

No real models run: `_run_diarization` is stubbed to fixed turns, `voice_embed.embed_clusters` to
fixed vectors, and the profile store / vault resolution are patched. Covers the contract cases —
enrolled→named, unknown→anonymous, no-profiles→byte-identical, too-short→anonymous,
embedder-failure→unavailable — plus that the resolved name reaches the structured `speakers` field
that flows to the sidecar.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import extract, vault, voice_embed, voice_profiles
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


class _FakeWhisper:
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
    if embed is not None:  # None keeps the real embed_clusters
        monkeypatch.setattr(
            voice_embed,
            "embed_clusters",
            lambda path, spans_by_label: {label: embed(path, spans) for label, spans in spans_by_label.items()},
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

