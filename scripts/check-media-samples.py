"""Fail unless every media kind the image serves extracts from a real sample.

Usage: python check-media-samples.py <samples directory> <engines>

`<engines>` is the comma-separated engines this image ships, such as
`documents,ocr`. Every kind in the media registry whose engine the image ships, or
which needs no engine, must have a sample. Each sample must extract to text in which
find's lexical presence check finds the phrase `expected.json` gives for it. A sample whose
entry is `{"passages": [{"phrase": ..., "language": ...}, ...]}` holds one passage per language:
each phrase must sit on a timed line whose time falls in a language span of that language.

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

from exomem import extract, find_results, media_engines, media_types, semantic_segments
from exomem.find_types import ParsedPage


def _found(phrase: str, text: str) -> bool:
    # Find's own lexical presence check, with the query normalised as find does. A line
    # wrap passes; a CJK phrase that OCR spaced apart fails here, as it fails recall.
    page = ParsedPage(Path("sample.md"), "sample.md", {}, text, "", 0.0)
    return find_results.stem_tokens_present(page, phrase.lower().strip())


def _passage_failures(name: str, passages: list[dict], result: extract.ExtractResult) -> list[str]:
    # The language of a span comes from the engine's own per-window detection, so this proves
    # the sidecar's spans and the text agree on where each language was spoken.
    spans = (result.asr.language_spans if result.asr else None) or []
    lines = semantic_segments.parse_timed_lines(result.text)
    failures: list[str] = []
    for passage in passages:
        phrase, language = passage["phrase"], passage["language"]
        line = next((line for line in lines if _found(phrase, line.text)), None)
        if line is None:
            failures.append(f"{name}: phrase {phrase!r} missing from {result.text[:160]!r}")
            continue
        # A timed line shows whole seconds, so ask for the span at the middle of its second.
        at = line.ts + 0.5
        heard = next((span["language"] for span in spans if span["start"] <= at < span["end"]), None)
        if heard == language:
            print(f"ok {name}: {phrase!r} at {line.ts:.0f}s in {language}")
        else:
            failures.append(f"{name}: {phrase!r} at {line.ts:.0f}s is in language {heard!r}, expected {language!r}; spans {spans}")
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
            failures.append(f"{path.name}: phrase {phrase!r} missing from {result.text[:160]!r}")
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
