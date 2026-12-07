"""Fail unless every media kind the image serves extracts from a real sample.

Usage: python check-media-samples.py <samples directory> <engines>

`<engines>` is the comma-separated engines this image ships, such as
`documents,ocr`. Every kind in the media registry whose engine the image ships, or
which needs no engine, must have a sample. Each sample must extract to text in which
find's lexical presence check finds the phrase `expected.json` gives for it. A sample whose
entry is `{"passages": [{"phrase": ..., "language": ...}, ...]}` holds one passage per language:
each phrase must sit on a timed line whose time falls in a language span of that language.
When the ONNX speech policy switches per-window detection off (`decoding.per_window`), that engine
reads one language per file, so the gate checks only that it produced a transcript in one language.
A failing speech sample prints its whole transcript and the sidecar's language facts.

The Cloud image build runs this with networking off. It is the proof that the image
reads each format it serves (`cloud-multimodal-processing`, "Cloud engines are
pre-baked in a Cloud-only build stage and load offline"). It also fails when a CUDA
wheel or PyTorch reached the image.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import sys
from pathlib import Path

from evermatter import extract, find_results, media_engines, media_types, semantic_segments
from evermatter.asr_facts import ENGINE_ONNX
from evermatter.find_types import ParsedPage

#: A failing speech sample prints at most this many characters of its transcript and of each language fact;
#: the multilingual fixture is short, so its whole transcript fits under this bound.
PRINT_LIMIT = 8000


def _found(phrase: str, text: str) -> bool:
    # Find's own lexical presence check, with the query normalised as find does. A line
    # wrap passes; a CJK phrase that OCR spaced apart fails here, as it fails recall.
    page = ParsedPage(Path("sample.md"), "sample.md", {}, text, "", 0.0)
    return find_results.stem_tokens_present(page, phrase.lower().strip())


def _bounded(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= PRINT_LIMIT else f"{text[:PRINT_LIMIT]}... (cut: {len(text)} characters in all)"


def _onnx_switches(result: extract.ExtractResult) -> tuple[bool, bool] | None:
    """`decoding.per_window` and `decoding.continue_single_timestamp` of the ONNX speech policy, or None.

    The runtime's own loader and defaults read them, so the gate and the engine cannot disagree on a switch.
    None when another engine made the transcript: the switches bind the ONNX engine only.
    """
    if not result.engine.startswith(ENGINE_ONNX):
        return None
    from evermatter import media_models, onnx_asr_runtime

    decoding = media_models.model_spec("speech")["decoding"]
    return onnx_asr_runtime.per_window_enabled(decoding), onnx_asr_runtime.continuation_enabled(decoding)


def _speech_report(result: extract.ExtractResult) -> str:
    """What a reader of one CI log needs to tell a missed switch from a translation or a dropped passage."""
    asr = result.asr
    lines = [f"  engine: {result.engine}", f"  decoding revision: {asr.policy if asr else None}"]
    switches = _onnx_switches(result)
    if switches is not None:
        lines.append(f"  ONNX speech policy: per_window={switches[0]}, continue_single_timestamp={switches[1]}")
    for key, value in (
        ("asr_languages", asr.languages if asr else None),
        ("asr_language_spans", asr.language_spans if asr else None),
        ("asr_flags", asr.flags if asr else None),
    ):
        lines.append(f"  {key}: {_bounded(value)}")
    lines.append(f"  transcript ({len(result.text)} characters): {_bounded(result.text)}")
    return "\n".join(lines)


def _missing_phrase(name: str, phrase: str, result: extract.ExtractResult) -> str:
    if result.asr is None:  # not speech: the opening of the text says enough
        return f"{name}: phrase {phrase!r} missing from {result.text[:160]!r}"
    return f"{name}: phrase {phrase!r} missing from the transcript\n{_speech_report(result)}"


def _one_language_failures(name: str, result: extract.ExtractResult) -> list[str]:
    # With per-window detection off the ONNX engine writes the first window's language over the whole file,
    # so a passage in another language is not expected to read in it; only the transcript's existence is checked.
    language = result.asr.language if result.asr else None
    if not result.text.strip() or not language:
        return [f"{name}: no transcript in one language was produced\n{_speech_report(result)}"]
    print(
        f"ok {name}: decoding.per_window is false in the ONNX speech policy, so the per-language phrase checks "
        f"do not apply; checked only that a transcript in one language ({language}) was produced"
    )
    return []


def _passage_failures(name: str, passages: list[dict], result: extract.ExtractResult) -> list[str]:
    # The language of a span comes from the engine's own per-window detection, so this proves
    # the sidecar's spans and the text agree on where each language was spoken.
    switches = _onnx_switches(result)
    if switches is not None:
        print(f"{name}: ONNX speech policy per_window={switches[0]}, continue_single_timestamp={switches[1]}")
        if not switches[0]:
            return _one_language_failures(name, result)
    spans = (result.asr.language_spans if result.asr else None) or []
    lines = semantic_segments.parse_timed_lines(result.text)
    failures: list[str] = []
    for passage in passages:
        phrase, language = passage["phrase"], passage["language"]
        line = next((line for line in lines if _found(phrase, line.text)), None)
        if line is None:
            failures.append(f"{name}: phrase {phrase!r} missing from the transcript")
            continue
        # A timed line shows whole seconds, so ask for the span at the middle of its second.
        at = line.ts + 0.5
        heard = next((span["language"] for span in spans if span["start"] <= at < span["end"]), None)
        if heard == language:
            print(f"ok {name}: {phrase!r} at {line.ts:.0f}s in {language}")
        else:
            failures.append(f"{name}: {phrase!r} at {line.ts:.0f}s is in language {heard!r}, expected {language!r}")
    if failures:  # once for the sample, not once per passage
        failures.append(f"{name}: the engine's facts\n{_speech_report(result)}")
    return failures


def main(root: Path, engines: set[str]) -> int:
    expected = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    failures: list[str] = []
    unknown = engines.difference(media_engines.ENGINES)
    if unknown:
        failures.append(f"unknown engines: {', '.join(sorted(unknown))}")
    served = {
        kind
        for kind in media_types.KINDS
        if media_engines.engine_for(kind) is None or media_engines.engine_for(kind) in engines
    }
    samples = sorted(path for path in root.iterdir() if path.name != "expected.json")
    covered = {media_types.media_type_for(path) for path in samples}
    # Image-kind coverage alone cannot prove that the HEIC codec ships and works offline.
    if "ocr" in engines and not any(path.suffix.lower() == ".heic" for path in samples):
        failures.append("no HEIC sample for the shipped OCR engine")
    for kind in sorted(served - covered):
        failures.append(f"no sample for media kind {kind!r}, which this image serves")
    for path in samples:
        if media_types.media_type_for(path) not in served:
            print(f"skip {path.name}: its engine is not shipped in this image")
            continue
        phrase = expected.get(path.name)
        if phrase is None:
            failures.append(f"{path.name}: no phrase in expected.json")
            continue
        try:
            # A passage entry reads the timed lines, so it asks for them.
            result = extract.extract_text(path, timestamps=isinstance(phrase, dict))
        except Exception as error:  # noqa: BLE001 - every failure is reported, then the build fails
            failures.append(f"{path.name}: {type(error).__name__}: {error}")
            continue
        if isinstance(phrase, dict):
            failures.extend(_passage_failures(path.name, phrase["passages"], result))
        elif _found(phrase, result.text):
            print(f"ok {path.name} via {result.engine}")
        else:
            failures.append(_missing_phrase(path.name, phrase, result))
    # NVIDIA publishes its CUDA runtime wheels under the `nvidia-` name prefix.
    cuda = sorted(
        str(dist.metadata["Name"])
        for dist in importlib.metadata.distributions()
        if str(dist.metadata["Name"]).lower().startswith("nvidia-")
    )
    if cuda:
        failures.append(f"CUDA wheels reached the image: {', '.join(cuda)}")
    if importlib.util.find_spec("torch") is not None:
        failures.append("PyTorch reached the image")
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), {part.strip() for part in sys.argv[2].split(",") if part.strip()}))
