"""Arm "P": the product speech path under the shipped policy.

The A-arms call `extract._start_decoding` with a capture wrapped around the loaded
model; P calls `FasterWhisperBackend.transcribe` — the same call `extract._transcribe`
makes for a request that names no language and no mode (`forced=None`, `per_window`
resolved on the engine) — then the product's own fact derivation, so the run file
shows the same segments and the same sidecar facts a real extraction writes.
"""

from __future__ import annotations


def decode_product(session, case, audio):
    import run

    extract = session.extract
    forced, source, mode_requested = extract._resolve_language(None, None)
    backend = extract.get_transcriber()
    # `_transcribe`'s resolution for an omitted mode: per window where the engine supports it.
    per_window = forced is None and getattr(backend, "supports_per_window", False)
    report = extract.AsrFacts()
    segments, _engine = backend.transcribe(
        case.wav, language=forced, multilingual=per_window, report=report
    )
    seg_list = list(segments)
    extract.derive_language_facts(report, seg_list)
    facts = extract._asr_facts(report, forced, source, mode_requested)

    records = [
        {
            "start": round(float(segment.start), 3),
            "end": round(float(segment.end), 3),
            "text": segment.text.strip(),
            "language": getattr(segment, "language", None),
            "detected_language": getattr(segment, "detected_language", None),
            "language_probability": run._number(getattr(segment, "language_probability", None)),
            "compression_ratio": run._number(getattr(segment, "compression_ratio", None)),
            "window": getattr(segment, "window", None),
            "top3": None,
            "language_source": "product",
            "capture": None,
        }
        for segment in seg_list
    ]
    check = {
        "decoding": report.decoding,
        "segments": len(records),
        "segments_without_language": sum(1 for record in records if record["language"] is None),
        "asr_facts": facts.as_payload() if facts is not None else None,
    }
    check["ok"] = check["segments_without_language"] == 0
    file_language = {
        "language": report.language,
        "probability": report.language_probability,
        "top3": None,
        "forced": False,
    }
    return run.Decoded(
        records, file_language, report.decoding or "none", report.speech_seconds, [], [], check
    )


ARM = ("P", "product path: the backend call and facts a default request resolves to", decode_product)
