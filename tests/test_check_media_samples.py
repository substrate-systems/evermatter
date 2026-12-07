"""The Cloud image's speech gate (`scripts/check-media-samples.py`) runs only inside the image build,
so a gate that fails by construction or hides its cause costs a whole image build to find.
Only the engine's transcript and facts are replaced; the gate's own logic and policy loader run as built.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from evermatter import extract, media_models, media_types
from evermatter.asr_facts import AsrFacts

GATE = Path(__file__).resolve().parents[1] / "scripts" / "check-media-samples.py"
ONNX_ENGINE = "onnx-asr:test-model:0123456789abcdef:decoding-3+timed"
TRANSCRIPT = "\n".join(f"[0:{second:02d}] Das ist Satz {second} der Aufnahme." for second in range(0, 60, 2)) + "\n[1:58] ENDMARKER"


@pytest.fixture
def run_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Callable[..., tuple[str, str]]:
    """Run the gate over one multilingual sample; returns what it printed to stdout and stderr."""
    samples = tmp_path / "samples"
    samples.mkdir()
    (samples / "speech-languages.ogg").write_bytes(b"stub")
    passages = [{"language": "de", "phrase": "guten Morgen zusammen"}, {"language": "fr", "phrase": "bonjour tout le monde"}]
    (samples / "expected.json").write_text(json.dumps({"speech-languages.ogg": {"passages": passages}}), encoding="utf-8")
    monkeypatch.setattr(media_types, "KINDS", frozenset({"audio"}))
    spec = importlib.util.spec_from_file_location("check_media_samples", GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    def run(*, per_window: bool) -> tuple[str, str]:
        speech = copy.deepcopy(media_models.model_spec("speech"))
        speech["decoding"]["per_window"] = per_window
        real = media_models.model_spec
        monkeypatch.setattr(media_models, "model_spec", lambda kind: speech if kind == "speech" else real(kind))
        facts = AsrFacts(
            language="de", languages={"de": 1.0}, language_spans=[{"language": "de", "start": 0.0, "end": 118.0}],
            flags=[], policy="decoding-3",
        )
        monkeypatch.setattr(extract, "extract_text", lambda path, **kw: extract.ExtractResult(TRANSCRIPT, "audio", ONNX_ENGINE, asr=facts))
        gate.main(samples, {"speech"})
        out = capsys.readouterr()
        return out.out, out.err

    return run


def test_a_failing_speech_sample_prints_its_whole_transcript_and_the_engine_facts(run_gate) -> None:
    _, err = run_gate(per_window=True)

    assert "FAIL speech-languages.ogg: phrase 'bonjour tout le monde' missing" in err
    assert "ENDMARKER" in err, "the transcript is printed whole, not cut near its opening"
    for fact in ("asr_languages", "asr_language_spans", "asr_flags", ONNX_ENGINE, "decoding-3", "per_window=True"):
        assert fact in err


def test_with_per_window_detection_off_the_onnx_gate_checks_only_that_one_language_was_produced(run_gate) -> None:
    out, err = run_gate(per_window=False)

    assert "FAIL speech-languages.ogg" not in err
    assert "checked only that a transcript in one language (de) was produced" in out
