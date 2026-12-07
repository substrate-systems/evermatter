"""Arms "P", "P-A1R", "P-A1", "O0" and "O1": the product speech paths under their policies.

P calls `FasterWhisperBackend.transcribe` — the same call `extract._transcribe`
makes for a request that names no language and no mode (`forced=None`, `per_window`
resolved on the engine) — then the product's own fact derivation, so the run file
shows the same segments and the same sidecar facts a real extraction writes.

P-A1R and P-A1 are the same product decode under an in-process policy override
(protocol amendments 12 and 16): the loaded policy dict gets `switch_probability`
set to 0, and for P-A1 also `tail_rounds` 0. `media_models.json` is never edited.

O0 and O1 call the product's ONNX backend (`OnnxWhisperBackend.transcribe`), on CPU:
O0 with `multilingual=False` (the engine's default), O1 per window. The shipped ONNX policy
detects once per file, so O1 turns `decoding.per_window` and `decoding.continue_single_timestamp`
on through the same in-process policy patch, and its run header records that override.

Each arm's window records come from the product's own detections: for faster-whisper,
the `_WindowDetections` items the decode creates (their seek and round), plus the
VAD speech list and chunk metadata the library computed; for ONNX, the windows the
backend's own `_recognize` ran. The harness observes all of it in-process and never
changes what the product does.
"""

from __future__ import annotations

from bisect import bisect_right


def _policy_patch(overrides, section=("faster_whisper", "detection")):
    """Wrap `media_models.model_spec` so the speech policy the product loads carries `overrides`.

    `section` names the policy dict the overrides update: the faster-whisper detection settings
    by default, `("decoding",)` for the ONNX engine's switches. The patch sits on the module the
    product imports (`evermatter.media_models`); the returned spec is a deep copy, so the JSON data
    and any other caller's spec are untouched.
    """
    import copy

    from evermatter import media_models

    original = media_models.model_spec

    def patched(kind):
        spec = original(kind)
        if kind == "speech":
            spec = copy.deepcopy(spec)
            target = spec
            for key in section:
                target = target[key]
            target.update(overrides)
        return spec

    def restore():
        media_models.model_spec = original

    media_models.model_spec = patched
    return restore


def _observe_windows(extract, observed):
    """Wrap the product's detection recorder and the library's VAD calls for one decode.

    `_WindowDetections` instances are kept (the product creates a fresh one for a sequential
    fallback after a batched out-of-memory attempt, so the last one is the used one); the
    `collect_chunks` chunk metadata and the `get_speech_timestamps` VAD speech list are what
    the product's own decode ran with. Both wrappers return the real calls' results.
    """
    original_detections = extract._WindowDetections

    class ObservedDetections(original_detections):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            observed["detections"].append(self)

    extract._WindowDetections = ObservedDetections
    import faster_whisper.transcribe as fw_transcribe
    real_timestamps, real_chunks = fw_transcribe.get_speech_timestamps, fw_transcribe.collect_chunks

    def noted_timestamps(*args, **kwargs):
        clips = real_timestamps(*args, **kwargs)
        observed["clips"] = clips
        return clips

    def noted_chunks(audio, chunks, **kwargs):
        audio_chunks, metas = real_chunks(audio, chunks, **kwargs)
        observed["metas"] = metas
        return audio_chunks, metas

    fw_transcribe.get_speech_timestamps, fw_transcribe.collect_chunks = noted_timestamps, noted_chunks

    def restore():
        extract._WindowDetections = original_detections
        fw_transcribe.get_speech_timestamps, fw_transcribe.collect_chunks = real_timestamps, real_chunks

    return restore


def _observe_generation(extract, calls):
    """Record each CTranslate2 `generate` call of one decode: the window's language, prompt length and generated length.

    The model `_get_whisper` returns is swapped, for the decode only, for a shallow copy whose `.model`
    notes every `generate` and delegates it unchanged. The hints evaluation reads the notes for windows
    that reach the generation limit. The language comes from the prompt's own language token, so a
    window needs no mapping to the detection records.
    """
    import copy

    real_getter = extract._get_whisper

    class GenerateNotes:
        def __init__(self, real, tokenizer):
            self._real, self._tokenizer = real, tokenizer

        def __getattr__(self, name):
            return getattr(self._real, name)

        def generate(self, encoder_output, prompts, *args, **kwargs):
            results = self._real.generate(encoder_output, prompts, *args, **kwargs)
            start = self._tokenizer.token_to_id("<|startoftranscript|>")
            for prompt, result in zip(prompts, results, strict=True):
                starts = [index for index, token_id in enumerate(prompt) if token_id == start]
                token = self._tokenizer.id_to_token(prompt[starts[-1] + 1]) if starts else None
                limit = kwargs.get("max_length")
                calls.append(
                    {
                        "language": token[2:-2] if token and token.startswith("<|") else None,
                        "prompt_tokens": len(prompt),
                        "generated": len(result.sequences_ids[0]),
                        # CTranslate2 stops Whisper after max_length // 2 generated tokens whatever the prompt's
                        # length (measured at 17, 45 and 95 prompt tokens), so `max_length - len(prompt)` would
                        # overstate the room and a window would never read as having reached it.
                        "limit": None if limit is None else int(limit) // 2,
                    }
                )
            return results

    def noted():
        model = real_getter()
        observed = copy.copy(model)
        observed.model = GenerateNotes(model.model, model.hf_tokenizer)
        return observed

    extract._get_whisper = noted

    def restore():
        extract._get_whisper = real_getter

    return restore


def _product_windows(session, report, decoding, records, observed) -> list[dict]:
    """One window record per `_WindowDetections` item, with VAD speech in file time.

    A main window's chunk is found by order; a tail's parent chunk is the chunk whose joined-audio
    range holds the tail's seek, and its intervals run from `from_s` to the chunk's speech end.
    `before` (the language each window is compared with) and `confirmed` are reconstructed exactly
    as the rule computes them: a main window compares with the previous main window's choice (the
    first with the file-level language), a tail with its parent decode's choice; a change is
    confirmed when the next main window of its batch does not return to `before`, or there is none.
    """
    import run

    extract = session.extract
    if (
        decoding != extract.DECODING_BATCHED
        or not observed["detections"]
        or observed["metas"] is None
        or observed["clips"] is None
    ):
        return []
    detections = observed["detections"][-1]
    metas, clips = observed["metas"], observed["clips"]
    items = detections.items
    seek_of = {index: seek for seek, index in detections.by_seek.items()}
    fps = session.whisper.frames_per_second
    batch_size = int(
        session.policy["batched"]["batch_size" if session.device == "cuda" else "cpu_batch_size"]
    )
    offsets = [meta["offset"] for meta in metas]
    mains = [i for i, item in enumerate(items) if item.get("round", 0) == 0]
    n_main = len(mains)
    n_segments: dict[int, int] = {}
    for record in records:
        if record["window"] is not None:
            n_segments[record["window"]] = n_segments.get(record["window"], 0) + 1

    def following(position: int) -> str | None:
        """The next main window's top-1, only inside its own batch (a batch's last has none)."""
        nxt = position + 1
        if nxt < n_main and nxt % batch_size:
            return items[mains[nxt]]["language"]
        return None

    windows = []
    previous = report.language  # the library's resolved file language compares the first window
    chosen_by_chunk: dict[int, str | None] = {}
    main_position = -1
    for index, item in enumerate(items):
        if item.get("round", 0) == 0:
            main_position += 1
            position = main_position
            meta = metas[position]
            offset, duration = meta["offset"], meta["duration"]
            intervals = run.chunk_intervals(clips, offset, duration)
            before = previous
            previous = item["chosen"]
            kind, from_s = "chunk", None
        else:
            offset = seek_of.get(index)
            if offset is None:
                continue  # a tail detection the pipeline never mapped; reported via checks
            offset = offset / fps
            position = bisect_right(offsets, offset) - 1
            meta = metas[position]
            duration = meta["offset"] + meta["duration"] - offset
            intervals = run.chunk_intervals(clips, offset, duration)
            before = chosen_by_chunk.get(position)
            kind, from_s = "tail", round(offset - meta["offset"], 3)
        top, chosen = item["language"], item["chosen"]
        look = following(position)
        confirmed = top is not None and top != before and (look is None or look != before)
        windows.append(
            {
                "kind": kind,
                "round": item.get("round", 0),
                "index": index,
                "seek": int(offset * fps),
                "offset": round(offset, 3),
                "duration": round(duration, 3),
                "from_s": from_s,
                "to_s": None,
                "intervals": [[round(a, 3), round(b, 3)] for a, b in intervals],
                "detected": top,
                "probability": run._number(item["probability"]),
                "chosen": chosen,
                "chosen_probability": run._number(item["chosen_probability"]),
                "held_back": bool(item.get("overridden")),
                "confirmed": confirmed,
                "routed": False,
                "dropped": False,
                "slices": [list(s) for s in item["slices"]] if item.get("slices") else None,
                "n_segments": n_segments.get(index, 0),
            }
        )
        chosen_by_chunk[position] = chosen
    return windows


def decode_product(session, case, audio, policy_patch=None, hints=(), generation=False):
    """The product decode. `hints` are ranked `HintTerm`s the backend packs; `generation` notes each window's token counts."""
    import run

    extract = session.extract
    forced, source, mode_requested = extract._resolve_language(None, None)
    backend = extract.get_transcriber()
    # `_transcribe`'s resolution for an omitted mode: per window where the engine supports it.
    per_window = forced is None and getattr(backend, "supports_per_window", False)
    report = extract.AsrFacts()
    observed = {"detections": [], "clips": None, "metas": None}
    generated: list[dict] = []
    restore_windows = _observe_windows(extract, observed)
    restore_policy = _policy_patch(policy_patch) if policy_patch else None
    restore_generation = _observe_generation(extract, generated) if generation else None
    # The keyword is passed only with terms: a stand-in copy's base product code takes no `hints`.
    extra = {"hints": hints} if hints else {}
    try:
        segments, _engine = backend.transcribe(
            case.wav, language=forced, multilingual=per_window, report=report, **extra
        )
        seg_list = list(segments)
    finally:
        if restore_generation is not None:
            restore_generation()
        if restore_policy is not None:
            restore_policy()
        restore_windows()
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
    if policy_patch:
        check["policy_patch"] = dict(policy_patch)
    file_language = {
        "language": report.language,
        "probability": report.language_probability,
        "top3": None,
        "forced": False,
    }
    windows = _product_windows(session, report, report.decoding, records, observed)
    return run.Decoded(
        records, file_language, report.decoding or "none", report.speech_seconds, [], [], check, windows,
        generated,
    )


def decode_onnx(session, case, audio, *, multilingual: bool, hints=(), generation=False):
    """The product's ONNX backend on CPU: O0 with `multilingual=False`, O1 per window.

    `backend._recognize` is wrapped for the decode so each spoken window's seek, length,
    detection, probability and slice detections are recorded; the wrapper returns the
    real call's result unchanged. Windows skipped by the backend's VAD produce no call
    and no record, as with a dropped VAD chunk on the faster-whisper path.
    """
    import run

    backend = session.backend
    report = session.extract.AsrFacts()
    rate = int(session.spec["sample_rate"])
    seen: list[tuple[int, int, tuple]] = []
    original = backend._recognize

    def noted(waveform, language, seed, **kwargs):
        result = original(waveform, language, seed, **kwargs)
        seen.append((seed, len(waveform), result))
        return result

    backend._recognize = noted
    # The keyword is passed only with terms: a stand-in copy's base product code takes no `hints`.
    extra = {"hints": hints} if hints else {}
    try:
        segments, _engine = backend.transcribe(
            case.wav, language=None, multilingual=multilingual, report=report, **extra
        )
        seg_list = list(segments)
    finally:
        del backend._recognize  # the instance attribute goes; the class method stays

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
    n_segments: dict[int, int] = {}
    for record in records:
        if record["window"] is not None:
            n_segments[record["window"]] = n_segments.get(record["window"], 0) + 1
    windows = []
    for seed, length, out in seen:
        if len(out) == 6:  # the commit under test: (language, detected, tokens, probability, ratio, slices)
            language, detected, _tokens, probability, _ratio, slices = out
        else:  # the base commit's (language, tokens, probability): the window's language is its detection
            language, _tokens, probability = out
            detected, slices = (language if probability is not None else None), None
        windows.append(
            {
                "kind": "window",
                "round": 0,
                "index": len(windows),
                "seek": int(seed),
                "offset": round(seed / rate, 3),
                "duration": round(length / rate, 3),
                "from_s": None,
                "to_s": None,
                # The backend's VAD gates whole windows; a passed window's speech is its span.
                "intervals": [[round(seed / rate, 3), round((seed + length) / rate, 3)]],
                "detected": backend._language_code(detected) if detected is not None else None,
                "probability": run._number(probability),
                "chosen": backend._language_code(language),
                "chosen_probability": run._number(probability),
                "held_back": False,
                "confirmed": False,
                "routed": False,
                "dropped": False,
                "slices": [list(s) for s in slices] if slices else None,
                "n_segments": n_segments.get(int(seed), 0),
            }
        )
    check = {
        "decoding": "onnx",
        "multilingual": multilingual,
        "segments": len(records),
        "segments_without_language": sum(1 for record in records if record["language"] is None),
        "asr_facts": report.as_payload() if report.reported else None,
    }
    check["ok"] = check["segments_without_language"] == 0
    file_language = {
        "language": report.language,
        "probability": report.language_probability,
        "top3": None,
        "forced": False,
    }
    # `_recognize` returns the generated tokens without the end token; `max_new_tokens` is the engine's own limit.
    limit = int(backend.spec["decoding"]["max_new_tokens"])
    generated = (
        [
            {"language": backend._language_code(out[0]), "generated": len(out[2]), "limit": limit}
            for _seed, _length, out in seen
            if len(out) == 6
        ]
        if generation
        else []
    )
    return run.Decoded(
        records, file_language, "onnx", report.speech_seconds, [], [], check, windows, generated
    )


ARM = ("P", "product path: the backend call and facts a default request resolves to", decode_product)
ARM_A1R = (
    "P-A1R",
    "the product decode with the policy's switch_probability set to 0 in-process (equals A1R)",
    lambda session, case, audio: decode_product(session, case, audio, {"switch_probability": 0.0}),
)
ARM_A1 = (
    "P-A1",
    "the product decode with switch_probability and tail_rounds set to 0 in-process (equals A1)",
    lambda session, case, audio: decode_product(
        session, case, audio, {"switch_probability": 0.0, "tail_rounds": 0}
    ),
)
ARM_O0 = (
    "O0",
    "the product's ONNX backend on CPU with multilingual=False (today's ONNX default)",
    lambda session, case, audio: decode_onnx(session, case, audio, multilingual=False),
)
# What O1 switches on: the shipped policy has both off, and an O1 that passed only `multilingual=True`
# would raise on the engine that detects once per file.
O1_DECODING = {"per_window": True, "continue_single_timestamp": True}
ARM_O1 = (
    "O1",
    "the product's ONNX backend on CPU with decoding.per_window and continue_single_timestamp switched on in-process: "
    "per-window detection with the single-timestamp continuation",
    lambda session, case, audio: decode_onnx(session, case, audio, multilingual=True),
)
