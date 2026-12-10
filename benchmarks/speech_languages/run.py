"""Real-model evaluation of multilingual speech transcription: language per chunk and code-switching.

Three subcommands, one script (see README.md for the method, licences and the held-out rule):

    build  recipes -> FLEURS utterances -> case WAVs + truth JSON + manifest
    run    one arm over a case directory -> one JSONL of per-case records
    score  case directory + run files -> per-region, per-case and per-category metrics, paired differences

The run path drives the product's own decoding (`evermatter.extract._get_whisper`, `_decode_audio_float32`,
`_start_decoding`, the policy in `media_models.json`) so an arm measures what the product would do.
Python standard library, numpy, `huggingface_hub` and the product's own dependencies only.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import functools
import hashlib
import itertools
import json
import math
import os
import posixpath
import random
import struct
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import unicodedata
import wave
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import numpy as np

HERE = Path(__file__).resolve().parent
# `python -I` (the documented way to run this on downloaded audio) drops the script's own folder from sys.path.
sys.path.insert(0, str(HERE))
import map_score  # noqa: E402
import product_arm  # noqa: E402

REPO = HERE.parents[1]
RELATIVES = HERE / "close_relatives.json"

# FLEURS config -> Whisper language code where the first config component is not the code (both sets are fixed by
# the dataset and the model).
LANG = {"nb_no": "no", "cmn_hans_cn": "zh", "yue_hant_hk": "yue", "jv_id": "jw"}


def whisper_code(config: str) -> str:
    return LANG.get(config, config.split("_")[0])

FLEURS_REPO = "google/fleurs"
FLEURS_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
DEFAULT_ROOT = Path("/tmp/speech-languages/fleurs")  # public data only
SAMPLE_RATE = 16_000
COMPRESSION_RATIO_LIMIT = 2.4  # the product's compression_ratio_threshold (media_models.json decoding)
BOOTSTRAP_SEED = 20261205
BOOTSTRAP_RESAMPLES = 10_000
GPU_POLL_SECONDS = 0.25
NOISE_KINDS = ("white", "pink")  # the two generators this script implements

RATE_METRICS = ("cer", "passage_cer", "wer", "wrong_language_share", "switch_error_s", "switch_found_rate")
COUNT_METRICS = ("repetitions", "high_compression_segments", "noise_chars", "gap_chars", "timestamp_faults", "segments")
TIMING_METRICS = ("wall_seconds", "gpu_peak_mib")
# The tail-resume arms (A1R, A1Rq). Each value is the experiment's setting, one reason per line.
TAIL_MIN_S = 2.0  # speech left after a chunk's last decoded segment that is worth another decode: the bench's early-stop line
MAX_RESUMES = 3  # each tail decode starts where the one before stopped; three rounds bound the work per chunk
TAIL_NO_SPEECH_PROB = 0.6  # WhisperModel's no_speech_threshold default; the batched pipeline carries it but never applies it
TAIL_LOGPROB_FLOOR = -1.0  # WhisperModel's log_prob_threshold default: only a tail that is also low-confidence counts as silence
# The language switch rule (A1RH): a window keeps its own top-1 language when it matches the language before it or
# is at least this sure; otherwise it decodes in the language before it. 0 never overrides, so the arm equals A1R.
SWITCH_PROBABILITY = 0.9
METRICS = RATE_METRICS + COUNT_METRICS + TIMING_METRICS


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def dump_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def fail(message: str) -> NoReturn:
    raise SystemExit(f"error: {message}")


class SupplyShort(SystemExit):
    """A speech part asks for more utterances than its config has left; the recipe generator reads which."""

    def __init__(self, case_id: str, config: str, message: str):
        super().__init__(f"error: {message}")
        self.case_id = case_id
        self.config = config


# --------------------------------------------------------------------------------------- recipes


def load_recipes(path: Path) -> dict:
    """The recipe file, checked for the shape `build` relies on. Languages and categories are data."""
    recipes = json.loads(path.read_text(encoding="utf-8"))
    for key in ("name", "utterance_seconds", "cases"):
        if key not in recipes:
            fail(f"{path.name}: missing '{key}'")
    seen = set()
    for case in recipes["cases"]:
        for key in ("id", "category", "gap_seconds", "seed", "parts"):
            if key not in case:
                fail(f"{path.name}: case {case.get('id')!r} is missing '{key}'")
        if case["id"] in seen:
            fail(f"{path.name}: duplicate case id {case['id']!r}")
        seen.add(case["id"])
        for part in case["parts"]:
            if part.get("type") == "speech":
                for key in ("config", "split", "utterances", "language"):
                    if key not in part:
                        fail(f"{path.name}: {case['id']}: speech part is missing '{key}'")
            elif part.get("type") == "noise":
                if part.get("kind") not in NOISE_KINDS or "seconds" not in part or "level_db" not in part:
                    fail(f"{path.name}: {case['id']}: noise part needs kind {NOISE_KINDS}, seconds, level_db")
            else:
                fail(f"{path.name}: {case['id']}: part type must be 'speech' or 'noise'")
    return recipes


# ------------------------------------------------------------------------------------------ build


@dataclasses.dataclass(frozen=True)
class Utterance:
    sentence_id: int
    file_name: str
    raw_text: str
    text: str
    samples: int
    gender: str

    @property
    def seconds(self) -> float:
        return self.samples / SAMPLE_RATE


def fetch(rel_path: str, root: Path, sources: dict) -> Path:
    """One pinned FLEURS file into the download cache; its sha256 goes into the manifest."""
    from huggingface_hub import hf_hub_download

    path = Path(
        hf_hub_download(
            FLEURS_REPO,
            rel_path,
            repo_type="dataset",
            revision=FLEURS_REVISION,
            cache_dir=str(root / "cache"),
        )
    )
    sources[rel_path] = sha256_file(path)
    return path


def read_tsv(path: Path) -> list[Utterance]:
    """FLEURS TSV columns: id, file name, raw text, text, characters, sample count, gender. No header."""
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        cells = line.split("\t")
        if len(cells) != 7:
            fail(f"{path}: line {number} has {len(cells)} columns, expected 7")
        rows.append(Utterance(int(cells[0]), cells[1], cells[2], cells[3], int(cells[5]), cells[6]))
    return rows


def select_utterances(recipes: dict, tables: dict) -> dict:
    """Pick every case's utterances: seeded, within the length window, never reusing a source utterance.

    A sentence id is one sentence read by several speakers, and FLEURS translates the same id into every
    language; a case therefore never takes one id twice, and no two cases share a (config, split, id).
    The TSV carries no speaker id, so distinct speakers cannot be enforced.
    """
    window = recipes["utterance_seconds"]
    excluded = {(e["config"], int(e["sentence_id"])) for e in recipes.get("exclude", [])}
    used: set[tuple[str, str, int]] = set()
    plan: dict[str, list] = {}
    for case in recipes["cases"]:
        case_ids: set[int] = set()
        picks = []
        for index, part in enumerate(case["parts"]):
            if part["type"] != "speech":
                picks.append(None)
                continue
            config, split = part["config"], part["split"]
            low = part.get("min_seconds", window["min"])
            high = part.get("max_seconds", window["max"])
            by_id: dict[int, list[Utterance]] = {}
            for row in tables[(config, split)]:
                if low <= row.seconds <= high and (config, row.sentence_id) not in excluded:
                    by_id.setdefault(row.sentence_id, []).append(row)
            candidates = sorted(
                sid
                for sid in by_id
                if sid not in case_ids and (config, split, sid) not in used
            )
            rng = random.Random(f"{case['seed']}|{index}|{config}|{split}")
            rng.shuffle(candidates)
            if len(candidates) < part["utterances"]:
                raise SupplyShort(
                    case["id"], config,
                    f"{case['id']}: part {index} needs {part['utterances']} utterances of {config}/{split} "
                    f"({low}-{high} s); only {len(candidates)} remain",
                )
            chosen = []
            for sid in candidates[: part["utterances"]]:
                chosen.append(rng.choice(sorted(by_id[sid], key=lambda row: row.file_name)))
                case_ids.add(sid)
                used.add((config, split, sid))
            picks.append(chosen)
        plan[case["id"]] = picks
    return plan


def check_no_excluded(recipes: dict, plan: dict) -> None:
    """Refuse the build when a case holds an `exclude`d sentence id (protocol 2 section 4 item 5).

    select_utterances already filters excluded ids out of the candidates; this pass checks the
    finished plan and names the case, so no path to a case can carry a spent id unchecked.
    """
    excluded = {(e["config"], int(e["sentence_id"])) for e in recipes.get("exclude", [])}
    for case in recipes["cases"]:
        for part, chosen in zip(case["parts"], plan[case["id"]], strict=True):
            if part["type"] != "speech" or not chosen:
                continue
            for row in chosen:
                if (part["config"], row.sentence_id) in excluded:
                    fail(f"{case['id']}: sentence id {row.sentence_id} of {part['config']} is excluded")


def extract_utterances(tar_path: Path, wanted: set[str], dest: Path) -> None:
    """Write only the wanted WAVs from a FLEURS tar. Member names are matched by base name, never used as paths."""
    dest.mkdir(parents=True, exist_ok=True)
    missing = {name for name in wanted if not (dest / name).exists()}
    if not missing:
        return
    with tarfile.open(tar_path, "r:*") as archive:  # FLEURS ships gzip, ASCEND bzip2
        for member in archive:
            name = posixpath.basename(member.name)
            if member.isreg() and name in missing:
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                (dest / name).write_bytes(handle.read())
                missing.discard(name)
                if not missing:
                    break
    if missing:
        fail(f"{tar_path.name} does not contain {len(missing)} expected files, e.g. {sorted(missing)[0]}")


def read_wav(path: Path) -> np.ndarray:
    """Mono 16 kHz samples as float64 in [-1, 1] from a RIFF WAV of 16-bit PCM or 32-bit float.

    FLEURS ships 32-bit float WAVs, which the standard library's `wave` module cannot read.
    """
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        fail(f"{path.name}: not a RIFF WAVE file")
    position, fmt, body = 12, None, None
    while position + 8 <= len(data):
        tag, size = data[position : position + 4], struct.unpack_from("<I", data, position + 4)[0]
        chunk = data[position + 8 : position + 8 + size]
        if tag == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", chunk)
        elif tag == b"data":
            body = chunk
            break
        position += 8 + size + (size & 1)
    if fmt is None or body is None:
        fail(f"{path.name}: no fmt or data chunk")
    form, channels, rate, _, _, bits = fmt
    if channels != 1 or rate != SAMPLE_RATE:
        fail(f"{path.name}: expected mono {SAMPLE_RATE} Hz, got {channels} channels at {rate} Hz")
    if (form, bits) == (1, 16):
        return np.frombuffer(body[: len(body) // 2 * 2], dtype="<i2").astype(np.float64) / 32768
    if (form, bits) == (3, 32):
        return np.frombuffer(body[: len(body) // 4 * 4], dtype="<f4").astype(np.float64)
    fail(f"{path.name}: unsupported WAV format {form} at {bits} bits")


def write_wav(path: Path, samples: np.ndarray) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples.astype("<i2").tobytes())


#: Every utterance is brought to this active-speech level before a part's `gain_db` applies. FLEURS clips
#: differ by tens of dB as recorded; one recorder in one room does not, and an unlevelled mix makes VAD
#: drop whole utterances in every whole-file arm, which measures the corpus and not the engine.
SPEECH_LEVEL_DB = -26.0
#: Frames this far below the loudest 20 ms frame are pauses and do not count towards the speech level.
ACTIVE_FRAME_RANGE_DB = 30.0


def speech_level_db(samples: np.ndarray) -> float:
    """The RMS level in dBFS of the frames that hold speech: 20 ms frames within ACTIVE_FRAME_RANGE_DB of the loudest."""
    frame = SAMPLE_RATE // 50
    count = len(samples) // frame
    if count == 0:
        fail("an utterance shorter than one 20 ms frame cannot be levelled")
    power = np.mean(samples[: count * frame].reshape(count, frame) ** 2, axis=1)
    loudest = float(np.max(power))
    if loudest <= 0:
        fail("an utterance of digital silence cannot be levelled")
    active = power[power >= loudest * 10 ** (-ACTIVE_FRAME_RANGE_DB / 10)]
    return 10 * math.log10(float(np.mean(active)))


def make_noise(kind: str, seconds: float, level_db: float, rng: np.random.Generator) -> np.ndarray:
    """Float noise at the given RMS level in dBFS."""
    count = int(round(seconds * SAMPLE_RATE))
    signal = rng.standard_normal(count)
    if kind == "pink":
        spectrum = np.fft.rfft(signal)
        frequency = np.fft.rfftfreq(count, 1 / SAMPLE_RATE)
        frequency[0] = frequency[1]
        signal = np.fft.irfft(spectrum / np.sqrt(frequency), count)
    return signal * (10 ** (level_db / 20) / math.sqrt(float(np.mean(signal**2))))


def synthesize_case(case: dict, picks: list, audio_dir: Path,
                    trim: Callable[[np.ndarray], list[dict]] | None = None) -> tuple[np.ndarray, dict]:
    """The case audio (int16) and its truth: speech and noise regions in seconds, gaps of digital silence between.

    With `trim` (a speech finder over one levelled utterance, see `silero_speech`) each utterance keeps only
    its first to last speech sample; the caller sets the case's gap to 0 for a trimmed build.
    """
    gap = np.zeros(int(round(case["gap_seconds"] * SAMPLE_RATE)))
    pieces: list[np.ndarray] = [gap]
    regions = []
    cursor = len(gap)
    clipped = 0

    def place(signal: np.ndarray, region: dict) -> None:
        nonlocal cursor, clipped
        clipped += int(np.sum(np.abs(signal) > 1.0))
        region["start"] = round(cursor / SAMPLE_RATE, 3)
        cursor += len(signal)
        region["end"] = round(cursor / SAMPLE_RATE, 3)
        pieces.extend((np.clip(signal, -1.0, 32767 / 32768), gap))
        cursor += len(gap)
        regions.append(region)

    for index, (part, chosen) in enumerate(zip(case["parts"], picks, strict=True)):
        if part["type"] == "noise":
            rng = np.random.default_rng([int(case["seed"]), index])
            noise = make_noise(part["kind"], part["seconds"], part["level_db"], rng)
            place(
                noise,
                {
                    "kind": "noise", "noise_kind": part["kind"], "level_db": part["level_db"],
                    "language": None, "config": None, "utterance_id": None, "reference_text": "",
                },
            )
            continue
        gain_db = part.get("gain_db", 0.0)
        for utterance in chosen:
            source = audio_dir / part["config"] / part["split"] / utterance.file_name
            raw = read_wav(source)
            source_level = speech_level_db(raw)
            samples = raw * 10 ** ((SPEECH_LEVEL_DB - source_level + gain_db) / 20)
            trimmed = None
            if trim is not None:
                speech = trim(samples)
                if speech:
                    first, last = speech[0]["start"], speech[-1]["end"]
                    trimmed = {"source_seconds": round(len(samples) / SAMPLE_RATE, 3),
                               "kept_from": round(first / SAMPLE_RATE, 3), "kept_to": round(last / SAMPLE_RATE, 3)}
                    samples = samples[first:last]
                else:
                    # The product's filter hears no speech here, so the product drops it in either build; it stays
                    # whole, and the join check counts any pause it leaves.
                    trimmed = {"source_seconds": round(len(samples) / SAMPLE_RATE, 3), "kept_whole": "no speech found"}
            place(
                samples,
                {
                    "kind": "speech", "language": part["language"], "config": part["config"],
                    "split": part["split"], "utterance_id": utterance.file_name.removesuffix(".wav"),
                    "sentence_id": utterance.sentence_id, "reference_text": utterance.text,
                    "raw_text": utterance.raw_text, "gender": utterance.gender, "gain_db": gain_db,
                    "source_level_db": round(source_level, 2), "level_db": round(SPEECH_LEVEL_DB + gain_db, 2),
                    "scored_wer": part.get("wer", True), "source_sha256": sha256_file(source),
                    **({"trim": trimmed} if trimmed is not None else {}),
                },
            )
    audio = np.concatenate(pieces)
    truth = {
        "case_id": case["id"], "category": case["category"], "seed": case["seed"],
        "gap_seconds": case["gap_seconds"], "sample_rate": SAMPLE_RATE, "clipped_samples": clipped,
        "duration_seconds": round(len(audio) / SAMPLE_RATE, 3), "regions": regions,
        **({"trimmed": True} if trim is not None else {}),
    }
    return np.round(audio * 32768).astype(np.int16), truth


#: The trimmed build (`build --trim`): the product's own speech filter at zero padding finds each utterance's first
#: and last speech sample. The library default pads 400 ms on each side, which leaves a pause at every join, and a
#: filter with other thresholds than the product's leaves edges the product still hears as a pause.
TRIM_VAD = {"speech_pad_ms": 0}
#: Its build check: a cut of the product's own speech filter this close to a join hands the map a pause there.
JOIN_CUT_RADIUS_SECONDS = 0.2
#: The share of joins that must have no such cut, or the build fails.
JOIN_CHECK_SHARE = 0.95


def silero_speech(samples: np.ndarray, options: dict) -> list[dict]:
    """Speech pieces as {start, end} samples, from faster-whisper's own Silero filter under `options` (VadOptions)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    return get_speech_timestamps(samples.astype(np.float32), VadOptions(**options))


def product_vad_options() -> dict:
    """The product's own speech cuts (`extract.vad_parameters`: the policy's `batched.vad`, the model's window length).

    Read from this checkout's src/, so a run measures the policy under test. The window length is the library's
    feature extractor's, which is what large-v3 loads with.
    """
    sys.path.insert(0, str(REPO / "src"))
    from faster_whisper.feature_extractor import FeatureExtractor

    from evermatter import extract, media_models

    policy = media_models.model_spec("speech")["faster_whisper"]
    if "vad" not in policy.get("batched", {}):
        fail(f"policy {policy.get('revision')} has no batched.vad; run from a checkout whose product cuts speech with it")
    return extract.vad_parameters(policy, FeatureExtractor().chunk_length)


def join_check(regions: list[dict], pieces: list[dict], duration: float) -> list[dict]:
    """Per join of two neighbouring speech regions: whether a pause of `pieces` (VAD speech, samples) lies near it.

    A pause is any stretch outside the pieces, including before the first and after the last. A join is cut when
    a pause reaches within JOIN_CUT_RADIUS_SECONDS of it.
    """
    bounds = [(piece["start"] / SAMPLE_RATE, piece["end"] / SAMPLE_RATE) for piece in pieces]
    pauses = [(0.0, bounds[0][0]) if bounds else (0.0, duration)]
    pauses += [(left[1], right[0]) for left, right in itertools.pairwise(bounds)]
    if bounds:
        pauses.append((bounds[-1][1], duration))
    joins = []
    for left, right in itertools.pairwise(regions):
        if left["kind"] != "speech" or right["kind"] != "speech":
            continue
        at = right["start"]
        cut = any(start - JOIN_CUT_RADIUS_SECONDS <= at <= end + JOIN_CUT_RADIUS_SECONDS for start, end in pauses)
        joins.append({"at": at, "cut": cut, "switch": left["language"] != right["language"]})
    return joins


def join_check_summary(joins_by_case: dict[str, list[dict]], vad: dict) -> dict:
    """The trimmed build's check over every join of the build: share without a cut, and whether it holds."""
    joins = [join for case in joins_by_case.values() for join in case]
    clean = sum(1 for join in joins if not join["cut"])
    share = clean / len(joins) if joins else None
    return {
        "product_vad": vad, "radius_seconds": JOIN_CUT_RADIUS_SECONDS, "required_share": JOIN_CHECK_SHARE,
        "joins": len(joins), "joins_without_cut": clean, "share": None if share is None else round(share, 4),
        "passed": share is not None and share >= JOIN_CHECK_SHARE,
        "cut_joins": {case: [join["at"] for join in case_joins if join["cut"]]
                      for case, case_joins in sorted(joins_by_case.items()) if any(join["cut"] for join in case_joins)},
    }


def cmd_build(args: argparse.Namespace) -> None:
    recipes_path = Path(args.recipes).resolve()
    recipes = load_recipes(recipes_path)
    root = Path(args.root)
    out = Path(args.out) if args.out else root / "cases" / (recipes["name"] + ("-trim" if args.trim else ""))
    only = set(args.only or [])
    unknown = only - {case["id"] for case in recipes["cases"]}
    if unknown:
        fail(f"unknown case ids: {sorted(unknown)}")

    sources: dict[str, str] = {}
    tables = {}
    for config, split in sorted({(p["config"], p["split"]) for c in recipes["cases"] for p in c["parts"] if p["type"] == "speech"}):
        tables[(config, split)] = read_tsv(fetch(f"data/{config}/{split}.tsv", root, sources))
    plan = select_utterances(recipes, tables)  # over every case, so a subset build picks the same utterances
    check_no_excluded(recipes, plan)

    cases = [case for case in recipes["cases"] if not only or case["id"] in only]
    wanted: dict[tuple[str, str], set[str]] = {}
    for case in cases:
        for part, chosen in zip(case["parts"], plan[case["id"]], strict=True):
            if chosen:
                wanted.setdefault((part["config"], part["split"]), set()).update(u.file_name for u in chosen)
    audio_dir = root / "audio"
    for (config, split), names in sorted(wanted.items()):
        tar_path = fetch(f"data/{config}/audio/{split}.tar.gz", root, sources)
        extract_utterances(tar_path, names, audio_dir / config / split)

    out.mkdir(parents=True, exist_ok=True)
    trim = vad = None
    joins: dict[str, list[dict]] = {}
    if args.trim:
        import faster_whisper

        vad = product_vad_options()
        (out / "manifest.json").unlink(missing_ok=True)  # a trimmed build whose check fails leaves no usable directory
        trim = functools.partial(silero_speech, options={**vad, **TRIM_VAD})
    manifest_cases = {}
    for case in cases:
        if args.trim:
            case = {**case, "gap_seconds": 0}
        samples, truth = synthesize_case(case, plan[case["id"]], audio_dir, trim)
        if args.trim:
            pieces = silero_speech(samples.astype(np.float64) / 32768, vad)
            truth["join_check"] = joins[case["id"]] = join_check(truth["regions"], pieces, truth["duration_seconds"])
        write_wav(out / f"{case['id']}.wav", samples)
        dump_json(out / f"{case['id']}.truth.json", truth)
        manifest_cases[case["id"]] = {
            "category": case["category"],
            "duration_seconds": truth["duration_seconds"],
            "wav_sha256": sha256_file(out / f"{case['id']}.wav"),
            "truth_sha256": sha256_file(out / f"{case['id']}.truth.json"),
        }
        print(f"{case['id']:<34} {case['category']:<12} {truth['duration_seconds']:>7.1f} s", file=sys.stderr)
    manifest = {
        "recipes": recipes["name"],
        "recipes_sha256": sha256_file(recipes_path),
        "excluded_sentence_ids": len(recipes.get("exclude", [])),
        "fleurs": {"repo": FLEURS_REPO, "revision": FLEURS_REVISION, "license": "CC BY 4.0"},
        "source_files": dict(sorted(sources.items())),
        "speech_level_db": SPEECH_LEVEL_DB,
        "cases": manifest_cases,
    }
    if args.trim:
        check = join_check_summary(joins, vad)
        manifest["trim"] = {"silero": {**vad, **TRIM_VAD}, "silero_other_options": "the product's batched.vad",
                            "faster_whisper": faster_whisper.__version__, "gap_seconds": 0, "join_check": check}
        if not check["passed"]:
            dump_json(out / "join-check.json", check)
            fail(f"trimmed build check: {check['joins_without_cut']} of {check['joins']} joins have no cut of the "
                 f"product's speech filter within {JOIN_CUT_RADIUS_SECONDS} s; {JOIN_CHECK_SHARE:.0%} are required. "
                 f"No manifest written; the cut joins are in {out / 'join-check.json'}")
        print(f"join check: {check['joins_without_cut']} of {check['joins']} joins without a cut", file=sys.stderr)
    dump_json(out / "manifest.json", manifest)
    print(f"built {len(cases)} cases into {out}")


# ------------------------------------------------------------------------------------------ cases


@dataclasses.dataclass
class Case:
    case_id: str
    category: str
    wav: Path
    truth: dict | None  # None for an arbitrary audio file


def load_cases(directory: Path) -> tuple[list[Case], str]:
    """The cases in a build directory, each file checked against the manifest. Also the manifest's sha256."""
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        fail(f"{directory} has no manifest.json; run `build` first")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cases = []
    for case_id, entry in sorted(manifest["cases"].items()):
        wav, truth_path = directory / f"{case_id}.wav", directory / f"{case_id}.truth.json"
        if sha256_file(wav) != entry["wav_sha256"] or sha256_file(truth_path) != entry["truth_sha256"]:
            fail(f"{case_id}: files differ from the manifest; rebuild {directory}")
        cases.append(Case(case_id, entry["category"], wav, json.loads(truth_path.read_text(encoding="utf-8"))))
    return cases, sha256_file(manifest_path)


def cpu_scope_ids(cases: list[Case], dir_name: str) -> list[str]:
    """The amendments 14-15 CPU-arm scope of a build: long monolingual, switch into a
    low-confidence language, and noise-between cases. A build dir named *lowconf* is the
    development counterpart of `switch_lowconf`: its cases read `sustained`, so the whole
    directory is in scope. `decide` and the drivers share this one definition."""
    lowconf_dir = "lowconf" in dir_name
    return [
        case.case_id
        for case in cases
        if case.category in ("monolingual_long", "switch_lowconf")
        or lowconf_dir
        or (case.category == "noise" and any(r["kind"] == "speech" for r in case.truth["regions"]))
    ]


def within_languages(cases: list[Case], languages_file: Path | None, one_language: bool) -> list[Case]:
    """`--within` and `--one-language`: the cases whose every truth speech language is in the file's `languages`.

    A case without speech is left out: it has no language to test against the set and no text to score.
    """
    if languages_file is None and not one_language:
        return cases
    if any(case.truth is None for case in cases):
        fail("--within and --one-language read case truth; give a --cases build, not --audio")
    allowed = set(load_json(languages_file)["languages"]) if languages_file is not None else None
    picked = []
    for case in cases:
        languages = map_score.truth_languages(case.truth)
        if languages and (allowed is None or languages <= allowed) and (len(languages) == 1 or not one_language):
            picked.append(case)
    return picked


# ------------------------------------------------------------------------------- capture and arms


class Capture:
    """Every `detect_language` call the engine makes, mapped to the audio window it ran on.

    `phase` is "file" while the product's file-level detection runs (it runs eagerly inside
    `transcribe()`), and "chunk" for the per-window detections of `multilingual=True`.
    """

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.phase = "file"
        self.items: list[dict] = []  # one per audio window, in call order
        self.calls = 0
        self.chunks: list[dict] = []  # batched path: one per VAD chunk, in the order segments are yielded
        self.last_chunk_capture: int | None = None  # sequential path: the latest per-window detection
        self.truth: list[dict] | None = None  # the truth speech regions, set when per-chunk detection is replaced
        self.routed: list[str | None] | None = None  # the truth language of each chunk in the batch being decoded
        self.resume: dict | None = None  # {"drop_silent": bool} when the batched path resumes after an early stop
        self.round = 0  # 0 for a chunk's first decode; 1.. for its tail decodes
        self.switch: dict | None = None  # {"probability": T, "previous": language, "lookahead": bool} when the switch rule is on
        self.parents: list[str] | None = None  # switch rule, tail decodes: the language each tail's parent decode used
        self.ahead: list[str | None] | None = None  # look-ahead rule, tail decodes: the next main chunk's top-1 language
        self.prompt_languages: list[str] | None = None  # direction C: every language named in each window's prompt

    def record(self, result):
        """Record one `detect_language` call and return what the engine should see.

        That is the model's answer, except in a routing run: there each per-chunk window shows the truth
        language of its chunk as a one-hot distribution, and the model's own top three stay in `detected`.
        A chunk with no truth speech in it keeps the model's answer (`routed` False).
        """
        call, self.calls = self.calls, self.calls + 1
        routed = self.routed if self.phase == "chunk" else None
        if routed is not None and len(routed) != len(result):
            raise CaptureMismatch(f"{len(result)} detections for {len(routed)} routed chunks")
        shown = []
        for position, window in enumerate(result):
            dist = [[token[2:-2], round(float(prob), 5)] for token, prob in window]
            item = {"phase": self.phase, "call": call, "dist": dist}
            if self.round:
                item["round"] = self.round  # a tail decode: the audio after a chunk's early stop
            if self.switch is not None and self.phase == "chunk":
                top, probability = dist[0]
                before = self.parents[position] if self.round else self.switch["previous"]
                # Look-ahead: only a next main chunk of the same batch that returns to the language before holds a
                # weak change back; a batch's last chunk has no next chunk, so nothing holds it.
                if self.round:
                    following = self.ahead[position]
                else:
                    following = result[position + 1][0][0][2:-2] if position + 1 < len(result) else None
                if self.switch["lookahead"] == "same":  # A1RHL: the next chunk shares the new language
                    confirmed = following == top
                elif self.switch["lookahead"] == "leaves":  # A1RHS: the next chunk does not return to the one before
                    confirmed = following is None or following != before
                else:
                    confirmed = False
                chosen = top if top == before or probability >= self.switch["probability"] or confirmed else before
                item.update(chosen=chosen, overridden=chosen != top, confirmed=confirmed and top != before)
                if not self.round:
                    self.switch["previous"] = chosen  # tails never move the language that the next main chunk is compared with
                if chosen != top:  # the library takes the first entry; put the chosen language there
                    window = [entry for entry in window if entry[0] == f"<|{chosen}|>"] + [
                        entry for entry in window if entry[0] != f"<|{chosen}|>"]
                    if window[0][0] != f"<|{chosen}|>":
                        raise CaptureMismatch(f"the detection holds no entry for the chosen language {chosen!r}")
            language = routed[position] if routed is not None else None
            if routed is not None:
                item["routed"] = language is not None
            if language is not None:
                item.update(dist=[[language, 1.0]], detected=dist[:3])
                window = [(f"<|{language}|>", 1.0)]
            shown.append(window)
            self.items.append(item)
            if self.phase == "chunk":
                self.last_chunk_capture = len(self.items) - 1
        return result if routed is None and self.switch is None else shown


class RecordingModel:
    """The loaded CTranslate2 model with every call delegated; `detect_language` is also recorded."""

    def __init__(self, real, capture: Capture, device: str | None = None):
        self._real = real
        self._capture = capture
        if device is not None:
            self.device = device  # verification only: lets the product's own CUDA branch run on a CPU

    def __getattr__(self, name):
        return getattr(self._real, name)

    def detect_language(self, *args, **kwargs):
        return self._capture.record(self._real.detect_language(*args, **kwargs))


class CaptureMismatch(RuntimeError):
    """The captured detections do not line up with the chunks or segments the engine produced."""


def chunk_intervals(clips: list[dict], offset: float, duration: float) -> list[tuple[float, float]]:
    """The speech a chunk holds, as (start, end) seconds in the file's own time.

    `clips` is the file's VAD speech list in samples (`options.clip_timestamps`). A chunk is a run of them
    joined end to end; its `offset` and `duration` count seconds of that joined audio. The chunk's own
    `segments` list is not used: faster-whisper 1.2.1's `collect_chunks` leaves the first segment of every
    chunk after the first out of it.
    """
    low, high = round(offset * SAMPLE_RATE), round((offset + duration) * SAMPLE_RATE)
    intervals, joined = [], 0
    for clip in clips:
        length = clip["end"] - clip["start"]
        first, last = max(joined, low), min(joined + length, high)
        if last > first:
            intervals.append(((clip["start"] + first - joined) / SAMPLE_RATE, (clip["start"] + last - joined) / SAMPLE_RATE))
        joined += length
    if abs(sum(b - a for a, b in intervals) - duration) > 0.01:
        raise CaptureMismatch(f"the VAD speech list does not add up to the chunk at {offset:.3f} s ({duration:.3f} s)")
    return intervals


def routed_language(truth_regions: list[dict], intervals: list[tuple[float, float]]) -> str | None:
    """The truth language with the most speech time inside the chunk (the earlier region on a tie); None without any."""
    seconds: dict[str, float] = {}
    for region in truth_regions:
        amount = sum(overlap(a, b, region["start"], region["end"]) for a, b in intervals)
        if amount > 0:
            seconds[region["language"]] = seconds.get(region["language"], 0.0) + amount
    return max(seconds, key=seconds.__getitem__) if seconds else None


def with_prompt_languages(tokenizer, languages: list[str]):
    """A copy of `tokenizer` whose start sequence names every language in `languages` (direction C's prompt).

    faster-whisper builds each window's prompt and its word alignment from the `sot_sequence` property, so a subclass
    that overrides it changes the prompt without editing the library (an instance attribute would not shadow a
    property). The forced language must come first: it stays the tokenizer's `language`, which the library reads
    elsewhere.
    """
    if tokenizer.language_code != languages[0]:
        raise CaptureMismatch(f"the forced language {tokenizer.language_code!r} is not the prompt's first {languages[0]!r}")
    sequence = [tokenizer.sot, *(tokenizer.tokenizer.token_to_id(f"<|{code}|>") for code in languages), tokenizer.task]

    class PromptTokenizer(type(tokenizer)):
        @property
        def sot_sequence(self) -> list[int]:
            return sequence

    shown = copy.copy(tokenizer)
    shown.__class__ = PromptTokenizer
    return shown


def capturing_pipeline(base: type, capture: Capture) -> type:
    """A BatchedInferencePipeline whose `forward` tags each batch's detections and keeps its chunk metadata.

    With `capture.resume` set it also resumes after an early stop: see `resume_tails`.
    """

    class CapturingPipeline(base):
        def resume_tails(self, features, tokenizer, chunks_metadata, options, outputs, main) -> list[list[dict]]:
            """Decode the audio a chunk's decode left behind, and append the tails' segments to `outputs`.

            A chunk whose last segment ends more than TAIL_MIN_S before its speech does is decoded again from
            that segment's end to its speech end: the chunk's own mel frames from there, padded to the full window
            as the library pads them, through the library's own `forward` (so `generate_segment_batched`, which
            detects each tail's language, and `_split_segments_by_timestamps`). All tails of a round decode as one
            batch. A tail that stops early starts the next round, at most MAX_RESUMES rounds per chunk.
            `main` holds each chunk's detection index; with the switch rule on, a tail is compared with the language
            of the decode before it (its chunk's, then the previous round's).
            Returns one list of tail records per chunk.
            """
            from faster_whisper.audio import pad_or_trim

            fps = self.model.frames_per_second
            tails: list[list[dict]] = [[] for _ in outputs]
            start: dict[int, float] = {}  # chunk position -> where its next tail starts, seconds into the chunk
            used = {position: capture.items[index].get("chosen") for position, index in enumerate(main)} if capture.switch else {}
            for position, (meta, segments) in enumerate(zip(chunks_metadata, outputs, strict=True)):
                if segments:  # a chunk without a decoded segment would only repeat the same input
                    ended = segments[-1]["end"] - meta["offset"]
                    if meta["duration"] - ended > TAIL_MIN_S:
                        start[position] = ended
            for number in range(1, MAX_RESUMES + 1):
                if not start:
                    break
                positions, windows, metas = list(start), [], []
                for position in positions:
                    meta, begin = chunks_metadata[position], start[position]
                    last = min(round(meta["duration"] * fps), features.shape[-1])
                    windows.append(pad_or_trim(features[position][:, round(begin * fps) : last]))
                    metas.append({"offset": meta["offset"] + begin, "duration": meta["duration"] - begin})
                before, capture.round = len(capture.items), number
                capture.parents = [used[position] for position in positions] if capture.switch else None
                capture.ahead = [capture.items[main[position + 1]]["dist"][0][0] if position + 1 < len(main) else None
                                 for position in positions] if capture.switch else None
                try:
                    results = super().forward(np.stack(windows), tokenizer, metas, options)
                finally:
                    capture.round, capture.parents, capture.ahead = 0, None, None
                indices = range(before, len(capture.items))
                if len(indices) != len(positions):
                    raise CaptureMismatch(f"{len(indices)} detections for {len(positions)} tails")
                begun, start = start, {}
                for position, segments, index in zip(positions, results, indices, strict=True):
                    meta, begin = chunks_metadata[position], begun[position]
                    if capture.switch:
                        used[position] = capture.items[index]["chosen"]
                    # The no-speech rule reads the whole tail: its segments share one probability and one score.
                    silent = bool(segments) and capture.resume["drop_silent"] and (
                        segments[0]["no_speech_prob"] > TAIL_NO_SPEECH_PROB and segments[0]["avg_logprob"] < TAIL_LOGPROB_FLOOR)
                    span = (chunk_intervals(options.clip_timestamps, meta["offset"] + begin, meta["duration"] - begin)
                            if options.clip_timestamps else [])
                    record = {"round": number, "from_s": round(begin, 3), "capture": index, "dropped": silent,
                              "no_speech_prob": round(float(segments[0]["no_speech_prob"]), 4) if segments else None,
                              "avg_logprob": round(float(segments[0]["avg_logprob"]), 4) if segments else None,
                              "intervals": [[round(a, 3), round(b, 3)] for a, b in span],
                              "n_segments": 0, "to_s": None, "recovered_s": 0.0}
                    tails[position].append(record)
                    if silent:
                        capture.items[index]["dropped"] = True
                        continue
                    for segment in segments:
                        # A tail is padded to the full window, and the decoder can stamp a segment's end inside the padding.
                        segment["end"] = min(segment["end"], meta["offset"] + meta["duration"])
                    outputs[position].extend(segments)
                    ended = segments[-1]["end"] - meta["offset"] if segments else begin
                    record.update(n_segments=len(segments), to_s=round(ended, 3), recovered_s=round(max(ended - begin, 0.0), 3))
                    if ended > begin and meta["duration"] - ended > TAIL_MIN_S:
                        start[position] = ended
            return tails

        def forward(self, features, tokenizer, chunks_metadata, options):
            if type(self) is not CapturingPipeline:
                # The product wrapped this pipeline in its own per-window decoding, so a stand-in would stack its
                # resume and rule on the product's: stand-in arms measure the library path on the base code.
                fail(f"the product in {REPO / 'src'} already wraps the batched pipeline ({type(self).__name__}); "
                     "run stand-in arms from a checkout whose src/ is the base commit's (README, 'Stand-in arms')")
            before, previous = len(capture.items), capture.phase
            capture.phase = "chunk"
            intervals = [
                chunk_intervals(options.clip_timestamps, meta["offset"], meta["duration"])
                if options.clip_timestamps else []
                for meta in chunks_metadata
            ]
            routed = None
            if capture.truth is not None:
                routed = [routed_language(capture.truth, spans) for spans in intervals]
            capture.routed = routed
            if capture.prompt_languages is not None:
                tokenizer = with_prompt_languages(tokenizer, capture.prompt_languages)
            if capture.switch is not None and capture.switch["previous"] is None:
                capture.switch["previous"] = tokenizer.language_code  # the file-level detection, as the library resolved it
            try:
                outputs = super().forward(features, tokenizer, chunks_metadata, options)
                new = list(range(before, len(capture.items)))
                if new and len(new) != len(chunks_metadata):
                    raise CaptureMismatch(f"{len(new)} detections for a batch of {len(chunks_metadata)} chunks")
                main = [len(output) for output in outputs]
                tails = None
                if capture.resume is not None:
                    if options.word_timestamps:
                        raise CaptureMismatch("tail resume does not handle word timestamps")
                    tails = self.resume_tails(features, tokenizer, chunks_metadata, options, outputs, new)
            finally:
                capture.phase, capture.routed = previous, None
            for position, (meta, output) in enumerate(zip(chunks_metadata, outputs, strict=True)):
                chunk = {
                    "offset": meta["offset"], "duration": meta["duration"],
                    "n_segments": len(output), "main_segments": main[position], "capture": new[position] if new else None,
                    "routed_language": routed[position] if routed else None,
                    "intervals": [[round(a, 3), round(b, 3)] for a, b in intervals[position]],
                }
                if tails is not None:
                    chunk.update(tails=tails[position], resumes=len(tails[position]),
                                 dropped_tails=sum(1 for t in tails[position] if t["dropped"]),
                                 recovered_s=round(sum(t["recovered_s"] for t in tails[position]), 3))
                capture.chunks.append(chunk)
            return outputs

    return CapturingPipeline


@dataclasses.dataclass
class Decoded:
    segments: list[dict]
    file_language: dict | None
    decoding: str
    speech_seconds: float | None
    captures: list[dict]
    chunks: list[dict]
    capture_check: dict
    windows: list[dict] = dataclasses.field(default_factory=list)


def _window_record(kind: str, record: dict, items: list[dict], file_language: dict,
                   chunk_offset: float, chunk_duration: float) -> dict:
    """One decoding window of a batched decode: its VAD speech in file time and its language answer.

    The chunk's record carries `offset`/`duration` of the joined audio; a tail's `from_s`/`to_s` are
    seconds into its chunk, so its joined span starts at `chunk_offset + from_s` and runs to the
    chunk's speech end. `detected` is the model's own top-1 (kept under `detected` on a routed
    window), `chosen` the language the window decoded in, `held_back`/`confirmed` the switch rule's
    outcome. A window without a capture item (the file-detection path) decodes in the file's
    language.
    """
    index = record.get("capture")
    item = items[index] if index is not None else None
    if item is None:
        detected = probability = chosen_p = None
        chosen, held, confirmed, routed, slices, groups = file_language["language"], False, False, False, None, None
    elif item.get("routed"):
        detected, probability = item["detected"][0] if item.get("detected") else (None, None)
        chosen, chosen_p = item["dist"][0]
        held, confirmed, routed, slices, groups = False, False, True, None, None
    else:
        dist = item["dist"]
        detected, probability = dist[0]
        chosen = item.get("chosen", dist[0][0])
        chosen_p = dict(dist).get(chosen)
        held, confirmed, routed = bool(item.get("overridden")), bool(item.get("confirmed")), False
        slices = item.get("slices")
        groups = item.get("groups")
    from_s = record.get("from_s")
    offset = record.get("offset")
    if offset is None:
        offset = chunk_offset + (from_s or 0.0)
    duration = record.get("duration")
    if duration is None:
        duration = chunk_offset + chunk_duration - offset
    return {
        "kind": kind, "round": record.get("round", 0), "index": index,
        "offset": round(offset, 3), "duration": round(duration, 3),
        "from_s": from_s, "to_s": record.get("to_s"),
        "intervals": record.get("intervals") or [],
        "detected": detected, "probability": _number(probability),
        "chosen": chosen, "chosen_probability": _number(chosen_p),
        "held_back": held, "confirmed": confirmed, "routed": routed,
        "dropped": bool(record.get("dropped")), "slices": slices, "groups": groups,
        "n_segments": record.get("n_segments", 0),
    }


class Session:
    """The product's loaded Whisper model, its speech policy, and the capture around them."""

    def __init__(self, device: str, model: str, batch_size: int | None, force_batched: bool, chunk_seconds: int | None = None,
                 force_sequential: bool = False, switch_probability: float | None = None, threads: int | None = None):
        os.environ["EVERMATTER_ASR_DEVICE"] = device
        os.environ["EVERMATTER_WHISPER_MODEL"] = model
        self.threads = threads
        sys.path.insert(0, str(REPO / "src"))  # this checkout's product code, not an editable install elsewhere
        import ctranslate2
        import faster_whisper

        from evermatter import extract, media_models

        self.extract, self.faster_whisper, self.ctranslate2 = extract, faster_whisper, ctranslate2
        self.policy = copy.deepcopy(media_models.model_spec("speech")["faster_whisper"])
        if batch_size is not None:  # the override holds on either device
            self.policy["batched"]["batch_size"] = self.policy["batched"]["cpu_batch_size"] = batch_size
        if force_sequential:  # a batch size of 0 is the product's own sequential path
            self.policy["batched"]["batch_size"] = self.policy["batched"]["cpu_batch_size"] = 0
        if chunk_seconds is not None:  # the batched pipeline's `chunk_length`: the longest VAD chunk
            self.policy["batched"]["options"]["chunk_length"] = chunk_seconds
        self.chunk_seconds = chunk_seconds
        self.model_name, self.device, self.force_batched = extract.WHISPER_MODEL, device, force_batched
        self.force_sequential = force_sequential
        self.switch_probability = switch_probability
        self.whisper = extract._get_whisper()
        self.real = self.whisper.model
        self.capture = Capture()
        self.whisper.model = RecordingModel(self.real, self.capture, "cuda" if force_batched else None)

    def describe(self) -> dict:
        return {
            "model": self.model_name,
            "device": self.device,
            "compute_type": getattr(self.real, "compute_type", None),
            "batch_size": self.policy["batched"]["batch_size" if self.device == "cuda" else "cpu_batch_size"],
            "chunk_seconds": self.chunk_seconds,
            "policy_revision": self.policy["revision"],
            "policy": self.policy,
            "forced_batched": self.force_batched,
            "forced_sequential": self.force_sequential,
            "switch_probability": self.switch_probability,
            "threads": self.threads,
            "faster_whisper": self.faster_whisper.__version__,
            "ctranslate2": self.ctranslate2.__version__,
            "evermatter_module": self.extract.__file__,
        }

    def load_audio(self, path: Path) -> np.ndarray:
        return self.extract._decode_audio_float32(path)

    def decode(self, audio: np.ndarray, *, language: str | None, multilingual: bool,
               route: list[dict] | None = None, resume: dict | None = None, switch: str | None = None,
               prompt_languages: list[str] | None = None) -> Decoded:
        """One decode under the product's policy. A forced `language` skips detection altogether.

        `route` is a list of truth speech regions: every per-chunk detection is then replaced by the truth
        language of its chunk. That needs the batched path, the only one that shows its chunks. `resume` is
        `{"drop_silent": bool}` to resume each early-stopped chunk (see `capturing_pipeline`); batched path only.
        `switch` applies the language switch rule at `self.switch_probability` to every window: "causal" (A1RH) or
        "lookahead" (A1RHL: the next main chunk of the same batch may confirm a change); batched path only.
        `prompt_languages` names every language in each window's prompt, the forced `language` first (direction C);
        batched path only.
        """
        supported = self.whisper.supported_languages
        for wanted in [language, *(region["language"] for region in route or []), *(prompt_languages or [])]:
            if wanted is not None and wanted not in supported:
                fail(f"the model does not support language code {wanted!r}")
        capture, extract = self.capture, self.extract
        capture.reset()
        capture.truth = route
        capture.resume = resume
        capture.prompt_languages = prompt_languages
        capture.switch = {"probability": self.switch_probability, "previous": None, "lookahead": {"lookahead": "same", "leaves": "leaves"}.get(switch)} if switch else None
        original, runs_on_cuda = self.faster_whisper.BatchedInferencePipeline, extract._runs_on_cuda
        # The product builds its batched pipeline by name inside `_start_decoding`; the subclass is the only
        # way to see each batch's chunks without editing the installed library. Restored below.
        self.faster_whisper.BatchedInferencePipeline = capturing_pipeline(original, capture)
        if self.force_sequential:
            # The base code takes its sequential branch only when the model is not on CUDA, so the harness answers
            # "not on CUDA" for this one call; the model itself stays on the GPU. (Newer code also reads batch size 0.)
            extract._runs_on_cuda = lambda model: False
        try:
            segments, info, decoding = extract._start_decoding(
                self.whisper, self.policy, audio, language=language, multilingual=multilingual
            )
            if decoding != extract.DECODING_BATCHED:
                # A CUDA out-of-memory error in the batched attempt falls back to this sequential decode;
                # whatever the failed attempt captured per chunk does not belong to this path.
                for item in capture.items:
                    if item["phase"] == "chunk":
                        item["phase"] = "aborted_batched"
                capture.chunks.clear()
                capture.last_chunk_capture = None
            capture.phase = "chunk"  # `transcribe()` has returned: file-level detection is over
            produced = [(segment, capture.last_chunk_capture) for segment in segments]
        finally:
            self.faster_whisper.BatchedInferencePipeline = original
            extract._runs_on_cuda = runs_on_cuda
        if (route is not None or resume is not None or switch or prompt_languages) and decoding != extract.DECODING_BATCHED:
            raise CaptureMismatch("routing, tail resume, the switch rule and a language-set prompt need the batched path; "
                                  f"this decode ran {decoding}")
        # produced[i][1] was read when segment i was yielded; a segment of the sequential path gets the
        # detection of its own window because the generator yields only after that window's detection.
        if decoding == extract.DECODING_BATCHED:
            flat = []  # a chunk's own segments take its detection; each tail's segments take the tail's
            for chunk in capture.chunks:
                flat += [chunk["capture"]] * chunk["main_segments"]
                for tail in chunk.get("tails", []):
                    flat += [tail["capture"]] * tail["n_segments"]
            if len(flat) != len(produced):
                raise CaptureMismatch(f"{len(flat)} chunk-mapped segments for {len(produced)} segments")
            capture_of = flat
        else:
            capture_of = [index for _, index in produced]

        file_language = {
            "language": info.language,
            "probability": round(float(info.language_probability), 5),
            "top3": [[lang, round(float(p), 5)] for lang, p in (info.all_language_probs or [])[:3]] or None,
            "forced": language is not None,
        }
        records = []
        for (segment, _), index in zip(produced, capture_of, strict=True):
            if index is not None and capture.items[index].get("routed"):
                item = capture.items[index]  # the truth language; its probability is not a measurement
                found = (item["dist"][0][0], None, item["detected"], "routed")
            elif index is not None:
                item = capture.items[index]
                dist = item["dist"]
                chosen = item.get("chosen", dist[0][0])  # the switch rule's language, else the window's own top-1
                found = (chosen, dict(dist)[chosen], dist[:3], "switch_override" if item.get("overridden") else "chunk_detection")
            elif language is not None:
                found = (language, None, None, "forced")
            else:
                found = (file_language["language"], file_language["probability"], file_language["top3"], "file_detection")
            records.append(
                {
                    "start": round(float(segment.start), 3), "end": round(float(segment.end), 3),
                    "text": segment.text.strip(), "language": found[0], "language_probability": found[1],
                    "top3": found[2], "language_source": found[3], "capture": index,
                }
            )
        chunk_items = [item for item in capture.items if item["phase"] == "chunk"]
        used = len({index for index in capture_of if index is not None})
        check = {
            "decoding": decoding, "multilingual": multilingual, "segments": len(records),
            "segments_without_language": sum(1 for r in records if r["language"] is None),
            "file_detections": sum(1 for item in capture.items if item["phase"] == "file"),
            "aborted_batched_detections": sum(1 for item in capture.items if item["phase"] == "aborted_batched"),
            "chunk_detections": len(chunk_items),
            "chunks": len(capture.chunks) if decoding == extract.DECODING_BATCHED else None,
            "windows_without_segments": len(chunk_items) - used,
        }
        if resume is not None:
            check["tail_detections"] = sum(len(chunk["tails"]) for chunk in capture.chunks)
            check["tails_dropped"] = sum(chunk["dropped_tails"] for chunk in capture.chunks)
            check["recovered_seconds"] = round(sum(chunk["recovered_s"] for chunk in capture.chunks), 3)
        if switch:
            check["switch_overrides"] = sum(1 for item in chunk_items if item.get("overridden"))
            check["switch_confirmations"] = sum(1 for item in chunk_items if item.get("confirmed"))
        if route is not None:
            check["segments_routed"] = sum(1 for r in records if r["language_source"] == "routed")
            check["segments_unrouted"] = len(records) - check["segments_routed"]  # no truth speech in their chunk
            check["chunks_unrouted"] = sum(1 for chunk in capture.chunks if chunk["routed_language"] is None)
        if not multilingual:
            check["ok"] = check["chunk_detections"] == 0 and check["segments_without_language"] == 0
        elif decoding == extract.DECODING_BATCHED:
            check["ok"] = (check["chunk_detections"] == check["chunks"] + check.get("tail_detections", 0)
                           and check["segments_without_language"] == 0)
        else:  # the engine's windows are not countable from outside; every segment must still carry a detection
            check["ok"] = check["segments_without_language"] == 0
        windows = []
        if decoding == extract.DECODING_BATCHED:
            for chunk in capture.chunks:
                windows.append(_window_record("chunk", chunk, capture.items, file_language,
                                              chunk["offset"], chunk["duration"]))
                for tail in chunk.get("tails", []):
                    windows.append(_window_record("tail", tail, capture.items, file_language,
                                                  chunk["offset"], chunk["duration"]))
        return Decoded(
            records, file_language, decoding, _number(getattr(info, "duration_after_vad", None)),
            [dict(item, index=i) for i, item in enumerate(capture.items)], list(capture.chunks), check,
            windows,
        )


class OnnxSession:
    """The product's ONNX ASR backend on CPU: the engine for arms O0 and O1, loaded once per run.

    There is no faster-whisper model here: `decode` calls `OnnxWhisperBackend.transcribe`, which reads
    the WAV itself, so `load_audio` only sizes the case record. Threading is `EVERMATTER_CPU_THREADS`, set
    by `run --threads` before this session loads.
    """

    def __init__(self, threads: int | None = None, decoding_override: dict | None = None):
        sys.path.insert(0, str(REPO / "src"))
        from evermatter import extract, onnx_asr_runtime

        self.extract, self.onnx = extract, onnx_asr_runtime
        self.decoding_override = decoding_override
        if decoding_override:
            # The backend binds the policy at construction, so it is built under the patch; it stays out of the
            # process-wide `get_backend` singleton, which keeps the shipped policy.
            restore = product_arm._policy_patch(decoding_override, ("decoding",))
            try:
                self.backend = onnx_asr_runtime.OnnxWhisperBackend()
            finally:
                restore()
        else:
            self.backend = onnx_asr_runtime.get_backend()
        self.spec = self.backend.spec
        self.threads = threads
        self.device = "cpu"
        self.policy = self.spec["decoding"]

    def describe(self) -> dict:
        return {
            "model": f"onnx-asr:{self.spec['model']}",
            "device": "cpu",
            "compute_type": self.spec.get("precision"),
            "batch_size": None,
            "chunk_seconds": self.spec.get("chunk_seconds"),
            "policy_revision": self.policy["revision"],
            "policy": self.policy,
            **({"policy_override": {"decoding": dict(self.decoding_override)}} if self.decoding_override else {}),
            "forced_batched": False,
            "forced_sequential": False,
            "switch_probability": None,
            "threads": self.threads,
            "evermatter_module": self.extract.__file__,
        }

    def load_audio(self, path: Path) -> np.ndarray:
        return self.onnx.decode_audio(path, int(self.spec["sample_rate"]))


def hub_revision(repo_id: str | None) -> str | None:
    """The commit of a Hugging Face repository's snapshot in the local cache: the one a load by name just used."""
    try:
        from huggingface_hub import snapshot_download

        return Path(snapshot_download(repo_id, local_files_only=True)).name
    except Exception:  # noqa: BLE001 - no repository id or a cache this cannot read: recorded as unknown
        return None


class ParakeetSession:
    """Parakeet TDT 0.6B v3 through onnx-asr on CPU, the engine of arm PK, loaded once per run.

    onnx-asr cuts the file at Silero's speech segments and transcribes each one with a vocabulary shared by
    all of the model's languages, so a segment has text and times but no language. `run --threads` sets ONNX
    Runtime's intra-op thread count. This engine is not the product's; it runs from the stand-in copy.
    """

    # The arm's fixed setting (onnx-asr names): the int8 export of nvidia/parakeet-tdt-0.6b-v3 and onnx-asr's Silero VAD.
    MODEL, QUANTIZATION, VAD = "nemo-parakeet-tdt-0.6b-v3", "int8", "silero"

    def __init__(self, threads: int | None = None):
        import onnx_asr
        import onnx_asr.resolver
        import onnxruntime

        options = onnxruntime.SessionOptions()
        if threads is not None:
            options.intra_op_num_threads = threads
        runtime = {"sess_options": options, "providers": ["CPUExecutionProvider"]}
        vad = onnx_asr.load_vad(self.VAD, **runtime)
        self.engine = onnx_asr.load_model(self.MODEL, quantization=self.QUANTIZATION, **runtime).with_vad(vad)
        repos = getattr(onnx_asr.resolver, "model_repos", {})  # onnx-asr's own name-to-repository map
        self.sources = {
            "model_repo": repos.get(self.MODEL), "model_revision": hub_revision(repos.get(self.MODEL)),
            "vad_repo": repos.get(self.VAD), "vad_revision": hub_revision(repos.get(self.VAD)),
        }
        self.versions = {"onnx_asr": onnx_asr.__version__, "onnxruntime": onnxruntime.__version__}
        self.threads = threads
        self.device = "cpu"

    def describe(self) -> dict:
        return {
            "model": f"onnx-asr:{self.MODEL}",
            "device": "cpu",
            "compute_type": self.QUANTIZATION,
            "batch_size": None,
            "chunk_seconds": None,
            "vad": self.VAD,
            "vad_options": "onnx-asr defaults",
            **self.sources,
            "forced_batched": False,
            "forced_sequential": False,
            "switch_probability": None,
            "threads": self.threads,
            **self.versions,
        }

    def load_audio(self, path: Path) -> np.ndarray:
        return read_wav(path).astype(np.float32)


def decode_parakeet(session: ParakeetSession, case: Case, audio: np.ndarray) -> Decoded:
    """The whole file through onnx-asr's VAD and Parakeet. No segment names a language; the run records it as unknown."""
    # recognize returns a lazy iterator: the decode runs here, inside the timed call.
    parts = list(session.engine.recognize(audio, sample_rate=SAMPLE_RATE))
    segments = [{"start": round(part.start, 3), "end": round(part.end, 3), "text": part.text.strip(), "language": None}
                for part in parts]
    # There is no language detection to capture, so the check has nothing to pass or fail.
    check = {"decoding": "onnx-asr-vad", "segments": len(segments), "ok": None}
    return Decoded(segments, None, "onnx-asr-vad", round(sum(part.end - part.start for part in parts), 3), [], [], check)


def _number(value) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def peak_rss_mib() -> float | None:
    """The process's maximum resident set so far, in MiB (Linux `ru_maxrss` counts KiB)."""
    try:
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except (ImportError, ValueError, OSError):
        return None


@dataclasses.dataclass(frozen=True)
class Arm:
    """One way to transcribe a case. A new arm is one entry in ARMS: a `decode` and, optionally, a `transform`."""

    name: str
    description: str
    decode: Callable[[Session, Case, np.ndarray], Decoded]
    transform: Callable[[np.ndarray], np.ndarray] = lambda audio: audio  # applied to the whole case audio first
    needs_truth: bool = False  # the arm reads the case's truth, so it cannot run on an arbitrary --audio file
    batched_only: bool = False  # the arm reads the batched path's chunks, so it cannot run sequentially
    resume: dict | None = None  # tail resume after an early stop: {"drop_silent": bool}
    switch: str | None = None  # the language switch rule on every window, "causal" or "lookahead" (needs a tail-resume arm)
    product: bool = False  # the product's own decode: it runs on the commit under test, never from a stand-in copy
    onnx: bool = False  # the ONNX backend's session (CPU): an OnnxSession, not a faster-whisper Session
    onnx_decoding: dict | None = None  # ONNX `decoding` switches the arm turns on in-process; its run header records them
    engine: Callable[[int | None], object] | None = None  # an engine of the arm's own on CPU, built from --threads
    language_labels: bool = True  # the decode names each segment's language; without, language metrics do not apply


def decode_whole_file(multilingual: bool, resume: dict | None = None,
                      switch: str | None = None) -> Callable[[Session, Case, np.ndarray], Decoded]:
    def decode(session: Session, case: Case, audio: np.ndarray) -> Decoded:
        return session.decode(audio, language=None, multilingual=multilingual, resume=resume, switch=switch)

    return decode


def decode_oracle_isolated(session: Session, case: Case, audio: np.ndarray) -> Decoded:
    """Each speech region decoded alone with its true language forced. Noise regions are not decoded."""
    segments, paths, speech, checks = [], set(), 0.0, []
    for region in case.truth["regions"]:
        if region["kind"] != "speech":
            continue
        piece = audio[int(round(region["start"] * SAMPLE_RATE)) : int(round(region["end"] * SAMPLE_RATE))]
        part = session.decode(piece, language=region["language"], multilingual=False)
        for segment in part.segments:
            segment["start"] = round(segment["start"] + region["start"], 3)
            segment["end"] = round(segment["end"] + region["start"], 3)
        segments += part.segments
        paths.add(part.decoding)
        speech += part.speech_seconds or 0.0
        checks.append(part.capture_check)
    decoding = paths.pop() if len(paths) == 1 else "mixed" if paths else "none"
    check = {"decoding": decoding, "regions_decoded": len(checks), "segments": len(segments),
             "segments_without_language": 0, "ok": all(c["ok"] for c in checks)}
    return Decoded(segments, None, decoding, speech, [], [], check)


def decode_oracle_routing(session: Session, case: Case, audio: np.ndarray) -> Decoded:
    """The A1 decode of the whole file, with every chunk's language detection replaced by its truth language."""
    speech = [region for region in case.truth["regions"] if region["kind"] == "speech"]
    return session.decode(audio, language=None, multilingual=True, route=speech)


def truth_prompt_languages(truth: dict, relatives: dict, supported) -> list[str]:
    """Direction C's ceiling prompt: the truth languages, the main one first, then the others as first heard.

    A one-language case gets one wrong extra language, its first close relative the model knows: the screen's false
    admissions so far were close relatives, so that is the realistic wrong token.
    """
    main = map_score.host_language(truth)
    speech = map_score.speech_regions(truth)
    languages = [main, *dict.fromkeys(r["language"] for r in speech if r["language"] != main)]
    if len(languages) == 1:
        config = next(r["config"] for r in speech)
        extra = next((whisper_code(c) for c in relatives.get(config, [])
                      if whisper_code(c) != main and whisper_code(c) in supported), None)
        if extra is None:
            fail(f"no close relative of {config!r} that the model knows in {RELATIVES.name}")
        languages.append(extra)
    return languages


def decode_truth_prompt(session: Session, case: Case, audio: np.ndarray) -> Decoded:
    relatives = json.loads(RELATIVES.read_text())
    languages = truth_prompt_languages(case.truth, relatives, session.whisper.supported_languages)
    return session.decode(audio, language=languages[0], multilingual=False, prompt_languages=languages)


def decode_main_forced(session: Session, case: Case, audio: np.ndarray) -> Decoded:
    return session.decode(audio, language=map_score.host_language(case.truth), multilingual=False)


ARMS = {
    arm.name: arm
    for arm in (
        Arm("A0", "product default: no language, multilingual off (one language for the whole file)", decode_whole_file(False)),
        Arm("A1", "multilingual=True: the language is detected again for every chunk", decode_whole_file(True)),
        Arm("A1R", "A1, then each chunk that stopped early is decoded again from where it stopped (language detected again)",
            decode_whole_file(True, {"drop_silent": False}), batched_only=True, resume={"drop_silent": False}),
        Arm("A1Rq", "A1R, but a tail the no-speech rule calls silence is dropped",
            decode_whole_file(True, {"drop_silent": True}), batched_only=True, resume={"drop_silent": True}),
        Arm("A1RH", "A1R, and a window whose top-1 language differs from the one before it, with a probability under "
            "--switch-probability, decodes in the one before it",
            decode_whole_file(True, {"drop_silent": False}, switch="causal"), batched_only=True, resume={"drop_silent": False},
            switch="causal"),
        Arm("A1RHL", "A1RH, but the next main chunk of the same batch confirms a change: a window whose top-1 language "
            "equals the next chunk's top-1 keeps it at any probability",
            decode_whole_file(True, {"drop_silent": False}, switch="lookahead"), batched_only=True,
            resume={"drop_silent": False}, switch="lookahead"),
        Arm("A1RHS", "A1RH, but a weak change is held back only when the next main chunk of the same batch returns to the "
            "language before it (an isolated flip); a batch's last chunk has no look-ahead and keeps its own top-1",
            decode_whole_file(True, {"drop_silent": False}, switch="leaves"), batched_only=True,
            resume={"drop_silent": False}, switch="leaves"),
        Arm("OracleIsolated", "each truth region decoded alone with its true language forced", decode_oracle_isolated,
            needs_truth=True),
        Arm("OracleRouting", "the whole file as A1 decodes it, each chunk's detection replaced by the truth language",
            decode_oracle_routing, needs_truth=True, batched_only=True),
        Arm(*product_arm.ARM, product=True),
        Arm(*product_arm.ARM_A1R, product=True),
        Arm(*product_arm.ARM_A1, product=True),
        Arm(*product_arm.ARM_O0, onnx=True),
        Arm(*product_arm.ARM_O1, product=True, onnx=True, onnx_decoding=product_arm.O1_DECODING),
        Arm("CP", "direction C's ceiling: the whole file with the main truth language forced and every truth language in "
            "each window's prompt, main first; a one-language case gets its first close relative as a wrong extra "
            "language. Segments carry the main language, so language metrics do not apply",
            decode_truth_prompt, needs_truth=True, batched_only=True, language_labels=False),
        Arm("CF", "CP's comparator: the whole file with the main truth language forced and no other language in the prompt",
            decode_main_forced, needs_truth=True),
        Arm("PK", "Parakeet TDT 0.6B v3 (int8) through onnx-asr with Silero VAD on CPU: no language token, so no "
            "segment language", decode_parakeet, engine=ParakeetSession, language_labels=False),
    )
}
ARM_ALIASES = {"Oracle": "OracleIsolated"}  # the arm's first name; run files written under it still score


class GpuPoll:
    """Polls `nvidia-smi` for device 0's used memory (device-wide, so other processes count) while a case runs."""

    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.before = self.peak = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    @staticmethod
    def _read() -> int | None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "-i", "0", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5, check=True,
            ).stdout
            return int(out.splitlines()[0].strip())
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None

    def _sample(self) -> None:
        value = self._read()
        if value is not None and (self.peak is None or value > self.peak):
            self.peak = value

    def _loop(self) -> None:
        while not self._stop.wait(GPU_POLL_SECONDS):
            self._sample()

    def __enter__(self):
        if self.enabled:
            self._sample()
            self.before = self.peak
            self._thread.start()
        return self

    def __exit__(self, *exc):
        if self.enabled:
            self._stop.set()
            self._thread.join()
            self._sample()

    def report(self) -> dict | None:
        if not self.enabled:
            return None
        return {"device": 0, "before_mib": self.before, "peak_mib": self.peak, "interval_seconds": GPU_POLL_SECONDS,
                "scope": "device-wide memory.used", "available": self.peak is not None}


def run_case(session: Session, arm: Arm, label: str, case: Case) -> dict:
    settings = session.describe()
    record = {"record": "case", "case_id": case.case_id, "category": case.category, "arm": label,
              **{key: settings[key] for key in ("model", "compute_type", "batch_size", "chunk_seconds", "device",
                                                "forced_sequential", "threads")},
              "language_labels": arm.language_labels}
    try:
        started = time.perf_counter()
        audio = arm.transform(session.load_audio(case.wav))
        record["audio_seconds"] = round(len(audio) / SAMPLE_RATE, 3)
        record["audio_load_seconds"] = round(time.perf_counter() - started, 3)
        with GpuPoll(session.device == "cuda") as gpu:
            started = time.perf_counter()
            cpu_started = time.process_time()
            decoded = arm.decode(session, case, audio)
            wall = time.perf_counter() - started
            cpu_seconds = time.process_time() - cpu_started
        record.update(
            status="ok", error=None, wall_seconds=round(wall, 3),
            cpu_seconds=round(cpu_seconds, 3), peak_rss_mib=round(peak_rss_mib() or 0.0, 1),
            gpu_memory=gpu.report(),
            decoding=decoded.decoding, file_language=decoded.file_language, speech_seconds=decoded.speech_seconds,
            capture_check=decoded.capture_check, segments=decoded.segments, captures=decoded.captures,
            chunks=decoded.chunks, windows=decoded.windows,
        )
    except Exception as error:  # noqa: BLE001 - one failed case is recorded and stays in the denominator
        # The innermost frames say where it failed, so a failed case is diagnosed from its record, not a rerun.
        where = [f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
                 for frame in traceback.extract_tb(error.__traceback__)[-4:]]
        record.update(status="failed", error=f"{type(error).__name__}: {error}", error_frames=where, segments=[])
    return record


def repo_head() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def src_dirty() -> bool | None:
    """Whether the checkout's src/ has uncommitted changes, so the commit alone does not name the product code."""
    try:
        return bool(subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "src"], capture_output=True,
                                   text=True, timeout=10, check=True).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


STANDIN_FILE = "standin.json"  # in a stand-in copy: the commits its harness and its base product code came from


def code_identity() -> dict:
    """The commits this run's harness and product code came from, and whether this is a stand-in copy."""
    marker = REPO / STANDIN_FILE
    if not marker.exists():
        head = repo_head()
        return {"harness": head, "product": head, "standin_copy": False, "src_dirty": src_dirty()}
    recorded = json.loads(marker.read_text(encoding="utf-8"))
    if not all(isinstance(recorded.get(key), str) and len(recorded[key]) == 40 for key in ("harness", "base")):
        fail(f"{marker} must name the harness and base commits as full SHAs (README, 'Stand-in arms')")
    return {"harness": recorded["harness"], "product": recorded["base"], "standin_copy": True}


def cmd_run(args: argparse.Namespace) -> None:
    name = ARM_ALIASES.get(args.arm, args.arm)
    if name not in ARMS:
        fail(f"unknown arm {args.arm!r}; choose from {sorted(ARMS)}")
    arm = ARMS[name]
    label = args.label or arm.name  # a repeat of an arm needs its own name in the run file and the score
    code = code_identity()
    if arm.product and code["standin_copy"]:
        fail(f"the {arm.name} arm measures the commit under test; run it from that checkout, not from a stand-in copy")
    if not arm.product and not code["standin_copy"]:
        fail(f"the {arm.name} arm is a stand-in and runs on the base commit's product code; "
             "run it from the copy in the README's 'Stand-in arms'")
    if bool(args.audio) == bool(args.cases):
        fail("give exactly one of --cases DIR or --audio FILE")
    if arm.needs_truth and args.audio:
        fail(f"the {arm.name} arm needs the truth of a --cases build; it cannot run on an arbitrary --audio file")
    # Every chunk is padded or trimmed to Whisper's 30-second window, so a longer chunk would lose audio.
    if args.chunk_seconds is not None and not 1 <= args.chunk_seconds <= 30:
        fail("--chunk-seconds takes a whole number of seconds from 1 to 30")
    if args.switch_probability is not None and not arm.switch:
        fail(f"--switch-probability applies to the language switch arms, not {arm.name}")
    if args.switch_probability is not None and not 0.0 <= args.switch_probability <= 1.0:
        fail("--switch-probability takes a probability from 0 to 1")
    switch_probability = (SWITCH_PROBABILITY if args.switch_probability is None else args.switch_probability) if arm.switch else None
    if args.force_sequential and arm.batched_only:
        fail(f"the {arm.name} arm reads the batched path's chunks; it cannot run with --force-sequential")
    if args.force_sequential and (args.force_batched or args.chunk_seconds is not None or args.batch_size is not None):
        fail("--force-sequential cannot combine with --force-batched, --chunk-seconds or --batch-size: "
             "the sequential path has no batches or chunk length")
    if arm.onnx or arm.engine:
        if args.device != "cpu":
            fail(f"the {arm.name} arm runs its ONNX engine on CPU; run it with --device cpu")
        for flag in (args.force_batched, args.force_sequential, args.batch_size is not None,
                     args.chunk_seconds is not None, args.switch_probability is not None):
            if flag:
                fail(f"the {arm.name} arm takes neither batching, device nor switch flags: its ONNX engine decodes itself")
    if args.audio:
        audio = Path(args.audio).resolve()
        cases, manifest_sha = [Case(audio.stem, "adhoc", audio, None)], None
    else:
        cases, manifest_sha = load_cases(Path(args.cases))
    if args.only:
        wanted = set(args.only)
        cases = [case for case in cases if case.case_id in wanted]
        if missing := sorted(wanted - {case.case_id for case in cases}):
            fail(f"no case in {args.cases} is named {missing}")
    cases = within_languages(cases, Path(args.within) if args.within else None, args.one_language)
    if not cases:
        fail("no case of the build is left after --within and --one-language")
    out = Path(args.out)
    done: set[str] = set()
    if out.exists():
        if not args.resume:
            fail(f"{out} exists; pass --resume to continue it or choose another file")
        for line in out.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("record") == "case" and record["status"] == "ok":
                done.add(record["case_id"])
    if args.threads is not None:
        if args.threads < 1:
            fail("--threads takes a positive whole number")
        os.environ["EVERMATTER_CPU_THREADS"] = str(args.threads)  # read when the engine loads, product's own mechanism
    if arm.onnx:
        session = OnnxSession(args.threads, arm.onnx_decoding)
    elif arm.engine:
        session = arm.engine(args.threads)
    else:
        session = Session(args.device, args.model, args.batch_size, args.force_batched, args.chunk_seconds,
                          args.force_sequential, switch_probability, args.threads)
    header = {"record": "run", "arm": label, "arm_class": arm.name, "arm_description": arm.description, **session.describe(),
              "language_labels": arm.language_labels,
              "selection": {"within": args.within, "one_language": args.one_language, "cases": len(cases)},
              **({"tail_resume": {**arm.resume, "min_s": TAIL_MIN_S, "max_rounds": MAX_RESUMES,
                                  "no_speech_prob": TAIL_NO_SPEECH_PROB, "logprob_floor": TAIL_LOGPROB_FLOOR}} if arm.resume else {}),
              "cases_dir": args.cases, "manifest_sha256": manifest_sha, "repo_head": code["harness"], "code": code,
              "started_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    out.parent.mkdir(parents=True, exist_ok=True)
    is_new = not out.exists()
    with out.open("w" if is_new else "a", encoding="utf-8") as handle:
        if is_new:
            handle.write(json.dumps(header, ensure_ascii=False) + "\n")
        for case in cases:
            if case.case_id in done:
                continue
            record = run_case(session, arm, label, case)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            state = record["status"] if record["status"] != "ok" else (
                f"{record['decoding']} {record['wall_seconds']:.1f}s segments={len(record['segments'])} "
                f"capture_ok={record['capture_check']['ok']}")
            print(f"{label} {case.case_id:<34} {state}", file=sys.stderr)
            if args.audio and record["status"] == "ok":
                for segment in record["segments"]:
                    print(f"[{segment['start']:7.2f} {segment['end']:7.2f}] {segment['language']} {segment['text']}")
    print(f"wrote {out}")


# --------------------------------------------------------------------------------------------- map

MAP_SETTINGS = HERE / "map-settings.json"
MAP_PARTS = HERE / "map-parts.json"
ECAPA_LABELS = HERE / "ecapa-labels.json"
SAME_SPOKEN = HERE / "same-spoken.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def scored_ids(cases: list[Case], parts: dict) -> list[str]:
    """The cases of a build that a kill part scores: by category (parts 1, 2, 5) or by case id (part 3)."""
    categories = {category for part in parts["parts"].values() for category in part.get("categories", [])}
    ids = {case_id for part in parts["parts"].values() for case_id in part.get("case_ids", [])}
    return [case.case_id for case in cases if case.category in categories or case.case_id in ids]


def case_form(directory: Path) -> str:
    """'trimmed' for a `build --trim` directory, else 'built'."""
    return "trimmed" if "trim" in load_json(directory / "manifest.json") else "built"


def whisper_revision(model_name: str) -> str | None:
    """The snapshot (commit) of the converted Whisper model in the local cache, which the product loads by name."""
    try:
        from faster_whisper.utils import download_model

        return Path(download_model(model_name, local_files_only=True)).name
    except Exception:  # noqa: BLE001 - a model given as a path, or a cache layout this cannot read: recorded as unknown
        return None


def map_outputs(template: str, kind: str, device: str, names: list[str]) -> dict[str, Path]:
    """One output file per setting: the --out template filled with {setting}, {map} and {device}."""
    if len(names) > 1 and "{setting}" not in template:
        fail("several --setting names write one file each; put {setting} in --out")
    try:
        return {name: Path(template.format(setting=name, map=kind, device=device)) for name in names}
    except (KeyError, IndexError, ValueError) as error:
        fail(f"--out may hold only {{setting}}, {{map}} and {{device}}: {error}")


def cmd_map(args: argparse.Namespace) -> None:
    import language_map

    kind = args.map
    try:
        fixed, settings = language_map.load_settings(MAP_SETTINGS, args.setting)
        same_spoken = language_map.load_same_spoken(SAME_SPOKEN)
    except ValueError as error:
        fail(str(error))
    roles = {language_map.MAPS[kind]["screen"], language_map.MAPS[kind]["naming"]}
    if args.a0_peak and args.device != "cuda":
        fail("--a0-peak measures GPU memory; it needs --device cuda")
    if args.threads is not None and args.threads < 1:
        fail("--threads takes a positive whole number")
    code = code_identity()
    if code["standin_copy"]:
        fail("the map reads the product's speech cuts under test; run it from that checkout, not from a stand-in copy")
    cases_dir = Path(args.cases)
    cases, manifest_sha = load_cases(cases_dir)
    form = case_form(cases_dir)
    if args.scored:
        keep = set(scored_ids(cases, load_json(MAP_PARTS)))
        cases = [case for case in cases if case.case_id in keep]
    if args.only:
        wanted = set(args.only)
        cases = [case for case in cases if case.case_id in wanted]
        if missing := sorted(wanted - {case.case_id for case in cases}):
            fail(f"no case in {args.cases} is named {missing}" + (" among the scored cases" if args.scored else ""))
    outs = map_outputs(args.out, kind, args.device, [setting.name for setting in settings])
    done: dict[str, set[str]] = {}
    for name, out in outs.items():
        done[name] = set()
        if out.exists():
            if not args.resume:
                fail(f"{out} exists; pass --resume to continue it or choose another file")
            for line in out.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if record.get("record") == "case" and record["status"] == "ok":
                    done[name].add(record["case_id"])

    if args.threads is not None:
        os.environ["EVERMATTER_CPU_THREADS"] = str(args.threads)  # read when the engine loads, product's own mechanism
    instruments, load_seconds, models = {}, {}, {}
    session = None
    if "whisper" in roles or args.a0_peak:
        started = time.perf_counter()
        session = Session(args.device, args.model, None, False, threads=args.threads)
        load_seconds["whisper"] = round(time.perf_counter() - started, 3)
        described = session.describe()
        models["whisper"] = {**{key: described[key] for key in ("model", "device", "compute_type", "faster_whisper",
                                                                 "ctranslate2", "policy_revision", "threads")},
                             "revision": whisper_revision(session.model_name)}
        if "whisper" in roles:
            instruments["whisper"] = language_map.WhisperInstrument(session.whisper)
    if "ecapa" in roles:
        labels = load_json(ECAPA_LABELS)
        ecapa = language_map.EcapaInstrument(labels["model"]["source"], labels["model"]["revision"],
                                             labels["to_whisper"], args.threads)
        instruments["ecapa"] = ecapa
        load_seconds["ecapa"] = round(ecapa.load_seconds, 3)
        import speechbrain
        import torch

        models["ecapa"] = {**labels["model"], "device": "cpu", "torch_threads": torch.get_num_threads(),
                           "speechbrain": speechbrain.__version__, "torch": torch.__version__,
                           "labels_sha256": sha256_file(ECAPA_LABELS)}
    if session is not None:
        if "vad" not in session.policy["batched"]:
            fail(f"policy {session.policy['revision']} has no batched.vad; run from a checkout whose product cuts speech with it")
        vad = session.extract.vad_parameters(session.policy, session.whisper.feature_extractor.chunk_length)
    else:
        vad = product_vad_options()
    load_audio = session.load_audio if session is not None else product_audio_loader()

    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    handles = {}
    for setting in settings:
        out = outs[setting.name]
        out.parent.mkdir(parents=True, exist_ok=True)
        is_new = not out.exists()
        handles[setting.name] = out.open("w" if is_new else "a", encoding="utf-8")
        if is_new:
            header = {
                "record": "map-run", "map": kind, "map_roles": language_map.MAPS[kind], "setting": setting.name,
                "parameters": dataclasses.asdict(setting), "fixed": dataclasses.asdict(fixed),
                "settings_sha256": sha256_file(MAP_SETTINGS), "same_spoken_sha256": sha256_file(SAME_SPOKEN),
                "shared_with": [other.name for other in settings if other.name != setting.name],
                "device": args.device, "threads": args.threads, "models": models, "model_load_seconds": load_seconds,
                "product_vad": vad, "a0_peak": args.a0_peak, "cases_dir": args.cases, "form": form,
                "manifest_sha256": manifest_sha, "repo_head": code["harness"], "code": code, "started_utc": started_utc,
            }
            handles[setting.name].write(json.dumps(header, ensure_ascii=False) + "\n")
    try:
        for case in cases:
            if all(case.case_id in done[setting.name] for setting in settings):
                continue
            records = map_one_case(session, instruments, same_spoken, kind, settings, fixed, vad, load_audio, case,
                                   args, form)
            for setting in settings:
                handle = handles[setting.name]
                handle.write(json.dumps(records[setting.name], ensure_ascii=False) + "\n")
                handle.flush()
            first = records[settings[0].name]
            state = first["status"] if first["status"] != "ok" else (
                f"{first['main_language']} {'+'.join(first['languages'])} screen={first['passes']['screen']}")
            print(f"{kind} {case.case_id:<34} {state}", file=sys.stderr)
    finally:
        for handle in handles.values():
            handle.close()
    for out in outs.values():
        print(f"wrote {out}")


def product_audio_loader() -> Callable[[Path], np.ndarray]:
    """The product's own decoder (`extract._decode_audio_float32`) when no Whisper session is loaded."""
    sys.path.insert(0, str(REPO / "src"))
    from evermatter import extract

    return extract._decode_audio_float32


def map_one_case(session: Session | None, instruments: dict, same_spoken: dict, kind: str, settings: list, fixed,
                 vad: dict, load_audio: Callable[[Path], np.ndarray], case: Case, args: argparse.Namespace,
                 form: str) -> dict[str, dict]:
    """Every setting's record of one case: its map, its seconds per phase, and its GPU memory."""
    import language_map

    base = {"record": "case", "case_id": case.case_id, "category": case.category, "map": kind,
            "device": args.device, "form": form}
    try:
        started = time.perf_counter()
        audio = load_audio(case.wav)
        audio_load = time.perf_counter() - started
        with GpuPoll(args.device == "cuda") as gpu:
            started = time.perf_counter()
            pieces = [(piece["start"], piece["end"]) for piece in silero_speech(audio, vad)]
            vad_seconds = time.perf_counter() - started
            maps, shared = language_map.map_case(kind, settings, fixed, audio, pieces, instruments, same_spoken)
        memory = gpu.report()
        if memory is not None:
            memory = {"before_mib": memory["before_mib"], "map_peak_mib": memory["peak_mib"], "a0_peak_mib": None,
                      "a0_wall_seconds": None, "interval_seconds": memory["interval_seconds"], "scope": memory["scope"],
                      "available": memory["available"]}
        if args.a0_peak:
            with GpuPoll(True) as decode_gpu:
                started = time.perf_counter()
                ARMS["A0"].decode(session, case, audio)
                memory.update(a0_peak_mib=decode_gpu.peak, a0_wall_seconds=round(time.perf_counter() - started, 3))
    except Exception as error:  # noqa: BLE001 - one failed case is recorded and stays in the denominator
        where = [f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
                 for frame in traceback.extract_tb(error.__traceback__)[-4:]]
        return {setting.name: {**base, "setting": setting.name, "status": "failed",
                               "error": f"{type(error).__name__}: {error}", "error_frames": where} for setting in settings}
    common = {"status": "ok", "error": None, "audio_seconds": round(len(audio) / SAMPLE_RATE, 3),
              "audio_load_seconds": round(audio_load, 3), "pieces": len(pieces),
              "speech_seconds": round(sum(end - start for start, end in pieces) / SAMPLE_RATE, 3), "gpu": memory,
              "shared": {"settings": [setting.name for setting in settings], **shared}}
    return {name: {**base, "setting": name, **common, **record, "wall": {"vad": round(vad_seconds, 4), **record["wall"]}}
            for name, record in maps.items()}


ASCEND_SPEC = HERE / "ascend.json"


def write_case(out: Path, case_id: str, samples: np.ndarray, truth: dict) -> dict:
    """One case's WAV (16-bit PCM) and truth file; returns its manifest entry."""
    write_wav(out / f"{case_id}.wav", np.clip(np.round(samples * 32768), -32768, 32767).astype(np.int16))
    dump_json(out / f"{case_id}.truth.json", truth)
    return {"category": truth["category"], "duration_seconds": truth["duration_seconds"],
            "wav_sha256": sha256_file(out / f"{case_id}.wav"), "truth_sha256": sha256_file(out / f"{case_id}.truth.json")}


def cmd_build_ascend(args: argparse.Namespace) -> None:
    """The ASCEND test split as one case per utterance; its truth is the utterance's language label only."""
    import csv

    from huggingface_hub import hf_hub_download

    spec = load_json(ASCEND_SPEC)
    root = Path(args.root)
    out = Path(args.out) if args.out else root / "cases" / "ascend-test"
    sources: dict[str, str] = {}

    def get(rel_path: str) -> Path:
        path = Path(hf_hub_download(spec["repo"], rel_path, repo_type="dataset", revision=spec["revision"],
                                    cache_dir=str(root / "cache")))
        sources[rel_path] = sha256_file(path)
        return path

    with get(spec["metadata"]).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        row["case_id"] = posixpath.basename(row["file_name"]).removesuffix(".wav")
        if row["language"] not in spec["languages"]:
            fail(f"{spec['metadata']}: {row['case_id']} has label {row['language']!r}, which ascend.json does not map")
    if args.only:
        wanted_ids = set(args.only)
        rows = [row for row in rows if row["case_id"] in wanted_ids]
        if missing := sorted(wanted_ids - {row["case_id"] for row in rows}):
            fail(f"no ASCEND test utterance is named {missing}")
    audio_dir = root / "audio"
    extract_utterances(get(spec["audio"]), {f"{row['case_id']}.wav" for row in rows}, audio_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest_cases = {}
    for row in rows:
        samples = read_wav(audio_dir / f"{row['case_id']}.wav")
        languages = spec["languages"][row["language"]]
        duration = round(len(samples) / SAMPLE_RATE, 3)
        truth = {"case_id": row["case_id"], "category": spec["category"], "label": row["language"],
                 "languages": languages, "sample_rate": SAMPLE_RATE, "duration_seconds": duration,
                 "regions": [{"kind": "speech", "start": 0.0, "end": duration,
                              "language": languages[0] if len(languages) == 1 else None,
                              "reference_text": row["transcription"]}],
                 "speaker": row["original_speaker_id"], "session": row["session_id"], "topic": row["topic"]}
        manifest_cases[row["case_id"]] = write_case(out, row["case_id"], samples, truth)
    dump_json(out / "manifest.json", {
        "recipes": "ascend-test", "ascend": {key: spec[key] for key in ("repo", "revision", "license")},
        "source_files": dict(sorted(sources.items())), "cases": manifest_cases})
    print(f"built {len(rows)} ASCEND cases into {out}")


def key_seconds(text: str) -> float:
    """A key line's start: seconds ("35", "35.5") or minutes and seconds ("0:35", "1:02:03")."""
    value = 0.0
    for part in text.split(":"):
        value = value * 60 + float(part)
    return value


def read_key(path: Path) -> list[dict]:
    """Key lines `<start> <language code> <what was said>`, one per sentence; blank lines and # comments skipped."""
    lines = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = line.split(maxsplit=2)
        if len(cells) < 2:
            fail(f"{path.name}: line {number} needs a start and a language code")
        try:
            start = key_seconds(cells[0])
        except ValueError:
            fail(f"{path.name}: line {number} starts with {cells[0]!r}, not seconds or m:ss")
        lines.append({"start": start, "language": cells[1], "text": cells[2] if len(cells) > 2 else ""})
    if not lines or any(b["start"] < a["start"] for a, b in itertools.pairwise(lines)):
        fail(f"{path.name}: a key needs at least one line, in time order")
    return lines


def cmd_build_keyed(args: argparse.Namespace) -> None:
    """Keyed owner clips as cases: each `<name>.key.txt` beside its audio `<name>.<ext>`. Private: never in the repo."""
    clips, out = Path(args.clips).resolve(), Path(args.out).resolve()
    for path in (clips, out):
        if path == REPO or REPO in path.parents:
            fail(f"{path} is inside the repository; keyed owner clips and their cases stay outside it")
    category = load_json(MAP_PARTS)["parts"]["5"]["categories"][0]
    decode = product_audio_loader()
    out.mkdir(parents=True, exist_ok=True)
    manifest_cases = {}
    for key_path in sorted(clips.glob("*.key.txt")):
        name = key_path.name.removesuffix(".key.txt")
        audio = [path for path in clips.iterdir() if path.stem == name and path.suffix != ".txt"]
        if len(audio) != 1:
            fail(f"{key_path.name}: expected one audio file named {name}.<ext> beside it, found {len(audio)}")
        samples = np.asarray(decode(audio[0]), dtype=np.float64)
        duration = round(len(samples) / SAMPLE_RATE, 3)
        key = read_key(key_path)
        regions = [{"kind": "speech", "start": line["start"], "end": following, "language": line["language"],
                    "reference_text": line["text"]}
                   for line, following in zip(key, [*(line["start"] for line in key[1:]), duration], strict=True)]
        truth = {"case_id": name, "category": category, "sample_rate": SAMPLE_RATE, "duration_seconds": duration,
                 "key_starts_are_rough": True, "regions": regions}
        manifest_cases[name] = write_case(out, name, samples, truth)
    if not manifest_cases:
        fail(f"{clips} holds no <name>.key.txt")
    dump_json(out / "manifest.json", {"recipes": "keyed", "private": True, "cases": manifest_cases})
    print(f"built {len(manifest_cases)} keyed cases into {out}")


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def cmd_map_score(args: argparse.Namespace) -> None:
    parts = load_json(MAP_PARTS)
    grid = load_json(MAP_SETTINGS)
    builds: dict[str, dict] = {}  # manifest sha256 -> the build's form and cases
    cases_by_form: dict[str, dict] = {}
    for directory in args.cases:
        cases, sha = load_cases(Path(directory))
        form = case_form(Path(directory))
        builds[sha] = {"dir": directory, "form": form, "cases": len(cases)}
        for case in cases:
            if case.case_id in cases_by_form.get(form, {}):
                fail(f"case id {case.case_id} appears in two {form} directories; score each set on its own")
            cases_by_form.setdefault(form, {})[case.case_id] = (case.category, case.truth)

    def build_of(path: Path, header: dict) -> dict:
        build = builds.get(header.get("manifest_sha256"))
        if build is None:
            fail(f"{path} was run over {header.get('cases_dir')}, which no --cases directory matches by manifest")
        return build

    groups: dict[tuple, dict] = {}
    for name in args.runs:
        path = Path(name)
        lines = read_jsonl(path)
        header = lines[0] if lines else {}
        if header.get("record") != "map-run":
            fail(f"{path} is not a `run.py map` file")
        committed = grid["settings"].get(header["setting"])
        if committed != {key: value for key, value in header["parameters"].items() if key != "name"}:
            fail(f"{path}: setting {header['setting']} ran with {header['parameters']}, not the committed grid's {committed}")
        build = build_of(path, header)
        key = (map_score.DEVICE_CLASS[header["device"]], header["map"], header["setting"])
        group = groups.setdefault(key, {"device_class": key[0], "map": key[1], "setting": key[2], "records": {},
                                        "runs": [], "duplicates": 0, "failed_records": []})
        group["runs"].append({"file": str(path), "form": build["form"], "cases_dir": build["dir"],
                              "repo_head": header["repo_head"], "models": header["models"]})
        for record in lines[1:]:
            if record.get("record") != "case":
                continue
            case_key = (build["form"], record["case_id"])
            if record["status"] != "ok":
                group["failed_records"].append(f"{build['form']}/{record['case_id']}")
            elif case_key in group["records"]:
                group["duplicates"] += 1  # a resumed or repeated file: the first record counts, except that a
                # record with the A0 peak (a part-4 timing run) replaces one without, whatever order the files come in
                if (record.get("gpu") or {}).get("a0_peak_mib") is not None and \
                        (group["records"][case_key].get("gpu") or {}).get("a0_peak_mib") is None:
                    group["records"][case_key] = record
            else:
                group["records"][case_key] = record

    baselines: dict[str, dict] = {}
    for name in args.baseline or []:
        path = Path(name)
        lines = read_jsonl(path)
        header = lines[0] if lines else {}
        if header.get("record") != "run":
            fail(f"{path} is not a `run.py run` file")
        device_class = map_score.DEVICE_CLASS[header["device"]]
        expected = parts["parts"]["4"]["baseline_arm"][header["device"]]
        if header["arm"] != expected:
            fail(f"{path}: the {device_class} class's baseline is {expected}, not {header['arm']}")
        build = build_of(path, header)
        baseline = baselines.setdefault(device_class, {"arm": expected, "files": [], "walls": {}, "peaks": {}})
        baseline["files"].append(str(path))
        for record in lines[1:]:
            if record.get("record") == "case" and record["status"] == "ok":
                case_key = (build["form"], record["case_id"])
                baseline["walls"].setdefault(case_key, []).append(record["wall_seconds"])
                peak = (record.get("gpu_memory") or {}).get("peak_mib")
                if peak is not None:
                    baseline["peaks"][case_key] = max(peak, baseline["peaks"].get(case_key, peak))
    for baseline in baselines.values():  # several draws of the baseline: the mean wall per case
        baseline["cases"] = {key: {"wall": sum(walls) / len(walls), "peak": baseline["peaks"].get(key)}
                             for key, walls in baseline["walls"].items()}

    scored = []
    for key in sorted(groups):
        group = groups[key]
        body = map_score.score_group(group, cases_by_form, parts, baselines.get(group["device_class"]))
        scored.append({"device_class": group["device_class"], "map": group["map"], "setting": group["setting"],
                       "runs": group["runs"], "records": len(group["records"]), "duplicates": group["duplicates"],
                       "failed_records": group["failed_records"], **body})
    summary = {
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "parts_sha256": sha256_file(MAP_PARTS), "settings_sha256": sha256_file(MAP_SETTINGS),
        "builds": list(builds.values()),
        "baselines": {cls: {"arm": b["arm"], "files": b["files"], "cases": len(b["cases"])} for cls, b in baselines.items()},
        "groups": scored, "verdict": map_score.verdict(scored),
    }
    dump_json(Path(args.out), summary)
    print_map_summary(summary)
    print(f"wrote {args.out}")


def print_map_summary(summary: dict) -> None:
    """One row per device class, map and setting: each part's state and counts per form."""
    def cell(part: dict) -> str:
        if "forms" in part:
            counts = " ".join(f"{form[0]}{body['passed']}/{body['found']}" for form, body in part["forms"].items())
            return f"{part['state']} {counts}"
        if part.get("cost_share") is not None:
            return f"{part['state']} share {part['cost_share']:.3f}"
        if "found" in part and part["found"]:
            return f"{part['state']} {part['passed']}/{part['found']}"
        return part["state"]

    print("| class | map | setting | 1 one-language | 2 passages | 3 regression | 4 cost | 5 keyed |")
    print("|---|---|---|---|---|---|---|---|")
    for group in summary["groups"]:
        cells = " | ".join(cell(group["parts"][number]) for number in ("1", "2", "3", "4", "5"))
        print(f"| {group['device_class']} | {group['map']} | {group['setting']} | {cells} |")
    print("(b = as built, t = trimmed: passed/found)")
    for device_class, row in summary["verdict"].items():
        print(f"{device_class}: {row['call']}")


# ------------------------------------------------------------------------------------------ score


def normalise(text: str) -> str:
    """Language-agnostic: NFKC, casefold, drop punctuation and symbols (Unicode categories P*, S*), collapse spaces."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(ch for ch in folded if unicodedata.category(ch)[0] not in "PS").split())


def align(reference: list, hypothesis: list) -> list[tuple[str, int | None, int | None]]:
    """Levenshtein alignment of two sequences (characters or words), in order.

    Each step is ("=" or "S", reference index, hypothesis index) for a match or a substitution,
    ("D", reference index, None) for a reference item the hypothesis lacks, or ("I", None, hypothesis index)
    for a hypothesis item the reference lacks. The table is filled row by row with numpy, which keeps a case
    of minutes fast; it holds 4 bytes per cell, so it does not suit hours of audio. A tie in the backtrace
    takes the diagonal first, then the deletion.
    """
    m, n = len(reference), len(hypothesis)
    codes: dict = {}
    ref = np.fromiter((codes.setdefault(item, len(codes)) for item in reference), dtype=np.int64, count=m)
    hyp = np.fromiter((codes.setdefault(item, len(codes)) for item in hypothesis), dtype=np.int64, count=n)
    columns = np.arange(n + 1, dtype=np.int32)
    table = np.empty((m + 1, n + 1), dtype=np.int32)
    table[0] = columns
    for i in range(1, m + 1):
        row = np.empty(n + 1, dtype=np.int32)
        row[0] = i
        row[1:] = np.minimum(table[i - 1, 1:] + 1, table[i - 1, :-1] + (hyp != ref[i - 1]))
        # row[j] = min(row[j], row[j - 1] + 1) for every j at once: min over k <= j of row[k] + (j - k)
        table[i] = np.minimum.accumulate(row - columns) + columns
    steps: list[tuple[str, int | None, int | None]] = []
    i, j = m, n
    while i or j:
        if i and j and table[i, j] == table[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]):
            steps.append(("=" if ref[i - 1] == hyp[j - 1] else "S", i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i and table[i, j] == table[i - 1, j] + 1:
            steps.append(("D", i - 1, None))
            i -= 1
        else:
            steps.append(("I", None, j - 1))
            j -= 1
    steps.reverse()
    return steps


def attribute_edits(reference: list, hypothesis: list, owners: list[int], regions: int) -> tuple[list[dict], list[list]]:
    """Align the whole hypothesis to the whole reference; give each edit to the region that owns its reference item.

    `owners[k]` is the region of reference item k. A substitution or a deletion belongs to the region of the
    reference item it touches. An insertion belongs to the region of the next reference item (the last
    region after the final one); inside a region that is the nearest item, and at a boundary the later
    region takes it. Also returns the hypothesis items each region received (matches, substitutions, insertions).
    """
    counts = [{"sub": 0, "del": 0, "ins": 0} for _ in range(regions)]
    received: list[list] = [[] for _ in range(regions)]
    consumed = 0  # reference items passed so far
    for kind, ref_index, hyp_index in align(reference, hypothesis):
        if kind == "I":
            region = owners[min(consumed, len(owners) - 1)] if owners else 0
            counts[region]["ins"] += 1
            received[region].append(hypothesis[hyp_index])
            continue
        region = owners[ref_index]
        consumed = ref_index + 1
        if kind == "D":
            counts[region]["del"] += 1
        else:
            counts[region]["sub"] += kind == "S"
            received[region].append(hypothesis[hyp_index])
    return counts, received


def overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def union_length(intervals: list[tuple[float, float]]) -> float:
    total, end = 0.0, -math.inf
    for start, stop in sorted(intervals):
        if stop > max(start, end):
            total += stop - max(start, end)
            end = stop
    return total


def assign_segments(regions: list[dict], segments: list[dict]) -> list[int | None]:
    """The index of the region each segment overlaps most; None when it overlaps none."""
    assigned = []
    for segment in segments:
        best, best_overlap = None, 0.0
        for index, region in enumerate(regions):
            amount = overlap(segment["start"], segment["end"], region["start"], region["end"])
            if amount > best_overlap:
                best, best_overlap = index, amount
        assigned.append(best)
    return assigned


def switch_errors(speech: list[dict], segments: list[dict]) -> list[float | None]:
    """Seconds by which each true language switch is missed; None where no boundary to that language exists.

    A predicted boundary sits between two consecutive labelled segments of different languages. A true
    switch spans the gap between the last speech of one language and the first of the next, so a boundary
    anywhere in that gap scores 0.
    """
    labelled = sorted((s for s in segments if s["language"]), key=lambda s: s["start"])
    transitions = [
        (after["language"], (before["end"] + after["start"]) / 2)
        for before, after in zip(labelled, labelled[1:], strict=False)
        if before["language"] != after["language"]
    ]
    errors: list[float | None] = []
    for previous, following in zip(speech, speech[1:], strict=False):
        if previous["language"] == following["language"]:
            continue
        times = [t for language, t in transitions if language == following["language"]]
        errors.append(
            min(max(previous["end"] - t, t - following["start"], 0.0) for t in times) if times else None
        )
    return errors


#: A segment may start this much before the previous one ends without counting as overlapping it.
TIMESTAMP_SLACK_S = 0.5


def timestamp_faults(segments: list[dict], duration: float) -> int:
    """Segments, in the engine's own order, that break timestamp integrity.

    A fault is a segment that ends before it starts, starts before 0, ends past the file, starts before the
    previous segment started, or starts more than TIMESTAMP_SLACK_S before the previous segment ended.
    """
    faults, previous = 0, None
    for s in segments:
        bad = s["end"] < s["start"] or s["start"] < 0 or s["end"] > duration + TIMESTAMP_SLACK_S
        if previous is not None:
            bad = bad or s["start"] < previous["start"] or s["start"] < previous["end"] - TIMESTAMP_SLACK_S
        faults += bad
        previous = s
    return faults


def score_case(truth: dict, record: dict) -> dict:
    """Text metrics on the whole transcript, time metrics per region.

    CER and WER compare the time-ordered concatenation of every segment's text with the concatenation of every
    speech region's reference (noise regions have none), so a segment that spans two utterances costs nothing.
    Each edit is then given to the region that owns the aligned reference item, for the per-region figures.
    Passage CER pools the regions outside the case's host language (`map_score.host_language`).

    An arm that names no segment language (`language_labels` false) gets no wrong-language share and no switch
    metrics: None, never 0, because it was not measured.
    """
    regions, segments = truth["regions"], record["segments"]
    labelled = record.get("language_labels", True)  # files from before the flag hold only arms that label
    ordered = sorted(segments, key=lambda s: (s["start"], s["end"]))  # a stable sort keeps the engine's order on ties
    hypothesis = normalise(" ".join(s["text"] for s in ordered))
    speech_ids = [i for i, r in enumerate(regions) if r["kind"] == "speech"]
    references = [normalise(regions[i]["reference_text"]) for i in speech_ids]
    # A region owns its text and the space that follows it, so the spans add up to the case reference.
    spans = [text + (" " if k < len(references) - 1 else "") for k, text in enumerate(references)]
    char_ref = "".join(spans)
    char_owner = [k for k, span in enumerate(spans) for _ in span]
    word_ref = [word for text in references for word in text.split()]
    word_owner = [k for k, text in enumerate(references) for _ in text.split()]
    char_counts, char_received = attribute_edits(list(char_ref), list(hypothesis), char_owner, len(spans)) if spans else ([], [])
    word_counts, _ = attribute_edits(word_ref, hypothesis.split(), word_owner, len(spans)) if spans else ([], [])

    assigned = assign_segments(regions, segments)  # noise and gap characters only: they are about where text appears
    scored_regions = []
    char_edits = word_edits = word_total = 0
    char_ops = {"sub": 0, "del": 0, "ins": 0}
    wrong_time = speech_time = 0.0
    noise_chars = 0
    position = {region_id: k for k, region_id in enumerate(speech_ids)}
    for index, region in enumerate(regions):
        if region["kind"] == "noise":
            emitted = normalise(" ".join(s["text"] for s, a in zip(segments, assigned, strict=True) if a == index))
            noise_chars += len(emitted)
            scored_regions.append({"index": index, "kind": "noise", "start": region["start"], "end": region["end"],
                                   "chars_emitted": len(emitted), "hypothesis": emitted})
            continue
        k = position[index]
        edits = sum(char_counts[k].values())
        entry = {"index": index, "kind": "speech", "language": region["language"], "config": region["config"],
                 "start": region["start"], "end": region["end"], "ref_chars": len(spans[k]),
                 "char_edits": edits, "char_ops": char_counts[k], "cer": edits / max(len(spans[k]), 1), "wer": None,
                 "hypothesis": "".join(char_received[k]).strip()}
        char_edits += edits
        for name, count in char_counts[k].items():
            char_ops[name] += count
        if region.get("scored_wer", True):
            words, ref_words = sum(word_counts[k].values()), len(references[k].split())
            entry.update(wer=words / max(ref_words, 1), word_edits=words, ref_words=ref_words)
            word_edits, word_total = word_edits + words, word_total + ref_words
        wrong = union_length([
            (max(s["start"], region["start"]), min(s["end"], region["end"]))
            for s in segments
            if s["language"] is not None and s["language"] != region["language"]
            and overlap(s["start"], s["end"], region["start"], region["end"]) > 0
        ])
        duration = region["end"] - region["start"]
        entry["wrong_language_share"] = wrong / duration if labelled else None
        wrong_time, speech_time = wrong_time + wrong, speech_time + duration
        scored_regions.append(entry)
    gap_chars = sum(len(normalise(s["text"])) for s, a in zip(segments, assigned, strict=True) if a is None)
    speech = [regions[i] for i in speech_ids]
    switches = switch_errors(speech, segments) if labelled else []
    found = [e for e in switches if e is not None]
    host = map_score.host_language(truth) if speech else None
    passages = [r for r in scored_regions if r["kind"] == "speech" and r["language"] != host]
    passage_chars = sum(r["ref_chars"] for r in passages)
    texts = [normalise(s["text"]) for s in segments]
    return {
        "status": "ok",
        "metrics": {
            "cer": char_edits / len(char_ref) if char_ref else None,
            "passage_cer": sum(r["char_edits"] for r in passages) / passage_chars if passage_chars else None,
            "wer": word_edits / word_total if word_total else None,
            "wrong_language_share": wrong_time / speech_time if speech_time and labelled else None,
            "switch_error_s": sum(found) / len(found) if found else None,
            "switch_found_rate": len(found) / len(switches) if switches else None,
            "repetitions": sum(1 for a, b in zip(texts, texts[1:], strict=False) if a and a == b),
            "high_compression_segments": sum(
                1 for s in segments
                if s["text"] and len(s["text"].encode()) / len(zlib.compress(s["text"].encode())) > COMPRESSION_RATIO_LIMIT
            ),
            "noise_chars": noise_chars if any(r["kind"] == "noise" for r in regions) else None,
            "gap_chars": gap_chars,
            "timestamp_faults": timestamp_faults(segments, truth["duration_seconds"]),
            "segments": len(segments),
            "wall_seconds": record.get("wall_seconds"),
            "gpu_peak_mib": (record.get("gpu_memory") or {}).get("peak_mib"),
        },
        "switches": {"total": len(switches), "found": len(found), "errors": switches} if labelled else None,
        "decoding": record.get("decoding"),
        "capture_ok": (record.get("capture_check") or {}).get("ok"),
        "char_ops": char_ops,
        "hypothesis": hypothesis,
        "regions": scored_regions,
    }


def load_run(path: Path) -> tuple[dict, dict[str, dict]]:
    header, cases = None, {}
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["record"] == "run":
            header = record
        else:
            cases[record["case_id"]] = record
    if header is None:
        fail(f"{path} has no run header")
    return header, cases


def aggregate(scored: list[dict], expected: int) -> dict:
    """Per-metric mean and sum over the scored cases that have the metric; failures stay in `n_total`."""
    result = {"n_total": expected, "n_ok": sum(1 for s in scored if s["status"] == "ok")}
    result["n_failed"] = expected - result["n_ok"]
    for name in METRICS:
        values = [s["metrics"][name] for s in scored if s["status"] == "ok" and s["metrics"][name] is not None]
        result[name] = {"n": len(values), "mean": sum(values) / len(values) if values else None,
                        "sum": sum(values) if values and name in COUNT_METRICS else None}
    return result


def bootstrap_difference(differences: list[float]) -> dict:
    """Mean paired difference with a 95% percentile interval over cases (fixed seed, 10,000 resamples)."""
    n = len(differences)
    if n == 0:
        return {"n": 0, "mean": None, "lo": None, "hi": None}
    values = np.asarray(differences, dtype=float)
    if n == 1:
        return {"n": 1, "mean": float(values[0]), "lo": None, "hi": None}
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    means = values[rng.integers(0, n, size=(BOOTSTRAP_RESAMPLES, n))].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {"n": n, "mean": float(values.mean()), "lo": float(lo), "hi": float(hi)}


def score_records(cases: list[Case], records: dict[str, dict]) -> dict[str, dict]:
    """`score_case` over the case list; a case the run missed or failed keeps its status."""
    scored = {}
    for case in cases:
        record = records.get(case.case_id)
        if record is None:
            scored[case.case_id] = {"status": "missing"}
        elif record["status"] != "ok":
            scored[case.case_id] = {"status": "failed", "error": record.get("error")}
        else:
            scored[case.case_id] = score_case(case.truth, record)
    return scored


def cmd_score(args: argparse.Namespace) -> None:
    cases, manifest_sha = load_cases(Path(args.cases))
    cases = within_languages(cases, Path(args.within) if args.within else None, args.one_language)
    if not cases:
        fail("no case of the build is left after --within and --one-language")
    runs = {}
    for path in args.runs:
        header, records = load_run(Path(path))
        if header["arm"] in runs:
            fail(f"arm {header['arm']} appears in two run files")
        if header.get("manifest_sha256") not in (None, manifest_sha):
            fail(f"{path} was run on a different case build than {args.cases}")
        runs[header["arm"]] = (header, records)
    categories = sorted({c.category for c in cases})
    scored: dict[str, dict[str, dict]] = {}
    for arm, (_, records) in runs.items():
        scored[arm] = score_records(cases, records)

    def ok_metrics(entry: dict) -> dict:
        return entry if entry["status"] == "ok" else {"status": entry["status"], "metrics": dict.fromkeys(METRICS)}

    summary: dict = {"cases_dir": args.cases, "manifest_sha256": manifest_sha,
                     "normalisation": "NFKC, casefold, drop Unicode categories P* and S*, collapse whitespace",
                     "bootstrap": {"seed": BOOTSTRAP_SEED, "resamples": BOOTSTRAP_RESAMPLES, "interval": "95% percentile"},
                     "selection": {"within": args.within, "one_language": args.one_language,
                                   "case_ids": [c.case_id for c in cases]},
                     "arms": {}, "pairs": []}
    for arm, (header, _) in runs.items():
        labelled = header.get("language_labels", True)
        by_category = {}
        for category in [*categories, "all"]:
            ids = [c.case_id for c in cases if category in (c.category, "all")]
            by_category[category] = aggregate([ok_metrics(scored[arm][i]) for i in ids], len(ids))
        entries = [(i, e) for i, e in scored[arm].items() if e["status"] == "ok"]
        paths: dict[str, int] = {}
        for _, entry in entries:
            paths[entry["decoding"]] = paths.get(entry["decoding"], 0) + 1
        summary["arms"][arm] = {"run": {**{k: header.get(k) for k in ("model", "device", "compute_type", "batch_size", "chunk_seconds", "forced_batched")},
                                        "language_labels": labelled},
                                "decoding_paths": paths,
                                # The capture check follows language detection; an arm without labels has none (None).
                                "capture_check_failed": [i for i, e in entries if e["capture_ok"] is not True] if labelled else None,
                                "aggregates": by_category, "cases": scored[arm]}
    names = list(runs)
    if any(p.count(":") != 1 for p in args.pair or []):
        fail("--pair takes A:B, for example --pair A1:A0")
    pairs = [tuple(p.split(":")) for p in args.pair] if args.pair else [(n, names[0]) for n in names[1:]]
    for first, second in pairs:
        if first not in runs or second not in runs:
            fail(f"--pair {first}:{second} names an arm that has no run file")
        by_category = {}
        for category in [*categories, "all"]:
            by_category[category] = {}
            for name in METRICS:
                differences = []
                for case in cases:
                    if category not in (case.category, "all"):
                        continue
                    a, b = scored[first][case.case_id], scored[second][case.case_id]
                    if a["status"] == b["status"] == "ok" and a["metrics"][name] is not None and b["metrics"][name] is not None:
                        differences.append(a["metrics"][name] - b["metrics"][name])
                # The protocol's per-category interval: Student-t under 20 cases, whose critical values
                # T_CRIT_975 holds, and the bootstrap from 20.
                by_category[category][name] = {**bootstrap_difference(differences),
                                               "protocol_interval": case_interval(differences)}
        summary["pairs"].append({"difference": f"{first} - {second}", "by_category": by_category})
    dump_json(Path(args.out), summary)
    print_tables(summary, categories)
    print(f"\nwrote {args.out}")


# ------------------------------------------------------------------------------------------ decide

T_CRIT_975 = {  # t(0.975, df) for the protocol's small-category intervals (n < 20 -> df < 19)
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306,
    9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
}


def t_interval(differences: list[float]) -> dict:
    """95% Student-t interval of a mean over cases: mean ± t(0.975, n-1)·s/√n; s = 0 gives the point."""
    n = len(differences)
    if n == 0:
        return {"n": 0, "mean": None, "lo": None, "hi": None, "method": "t"}
    mean = sum(differences) / n
    if n == 1:
        return {"n": 1, "mean": mean, "lo": None, "hi": None, "method": "t"}
    spread = math.sqrt(sum((d - mean) ** 2 for d in differences) / (n - 1))
    if spread == 0:
        return {"n": n, "mean": mean, "lo": mean, "hi": mean, "method": "t"}
    half = T_CRIT_975[n - 1] * spread / math.sqrt(n)
    return {"n": n, "mean": mean, "lo": mean - half, "hi": mean + half, "method": "t"}


def case_interval(differences: list[float]) -> dict:
    """The protocol's per-category interval: Student-t under 20 cases, the fixed-seed bootstrap over them."""
    if len(differences) < 20:
        return t_interval(differences)
    return {**bootstrap_difference(differences), "method": "bootstrap"}


def wilson_interval(successes: int, n: int, z: float = 1.959964) -> dict:
    """95% Wilson score interval of a proportion."""
    if n == 0:
        return {"n": 0, "k": 0, "p": None, "lo": None, "hi": None}
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"n": n, "k": successes, "p": p, "lo": max(0.0, centre - half), "hi": min(1.0, centre + half)}


MIX_MIN_SECONDS = 2.0  # section 4: a truly mixed window holds at least 2.0 s per language
MONOLINGUAL_CATEGORIES = ("monolingual", "monolingual_long")


def window_truth_seconds(regions: list[dict], intervals: list[list[float]]) -> dict[str, float]:
    """Truth speech seconds per language inside a window's VAD speech intervals (file time)."""
    seconds: dict[str, float] = {}
    for region in regions:
        if region["kind"] != "speech":
            continue
        amount = sum(overlap(a, b, region["start"], region["end"]) for a, b in intervals)
        if amount > 0:
            seconds[region["language"]] = seconds.get(region["language"], 0.0) + amount
    return seconds


def window_class(seconds: dict[str, float]) -> tuple[str, str | None]:
    """`pure` (one truth language), `mixed` (>= 2.0 s of each of >= 2), `thin` (mixed under the
    depth), `none` (no truth speech); with the window's majority truth language."""
    if not seconds:
        return "none", None
    majority = max(seconds, key=seconds.get)
    if len(seconds) == 1:
        return "pure", majority
    if sum(1 for s in seconds.values() if s >= MIX_MIN_SECONDS) >= 2:
        return "mixed", majority
    return "thin", majority


def _rate(table: dict[str, list[int]]) -> dict:
    return {key: {"n": n, "k": k, "rate": k / n if n else None} for key, (k, n) in table.items()}


def arm_window_stats(records: dict[str, dict], cases: list[Case], *, language_threshold: float = 0.5,
                     slice_probability: float = 0.9) -> dict:
    """Section 4's window truth and measures for one arm, from its run records and the truths.

    A dropped tail's window is out of every measure (it decoded nothing into the output). The false
    switch reads `detected` (the model's answer, before the rule) as section 4 states, with the
    `chosen` variant alongside. `language_uncertain` precision is per cause as amendment 13 defines a
    correct flag; `language_mixed` needs the arm's slices, so only arms that record them get numbers.
    """
    counts = {"pure": 0, "mixed": 0, "thin": 0, "none": 0}
    false_detected = {"all": [0, 0], "monolingual": [0, 0]}
    false_chosen = {"all": [0, 0], "monolingual": [0, 0]}
    held_back = confirmed = dropped = 0
    uncertain = {"held_back": [0, 0], "below_threshold": [0, 0], "no_truth": 0}
    mixed_flags = {"flagged": 0, "correct": 0, "true_mixed": 0,
                   "no_truth": 0, "on_monolingual_cases": set()}
    for case in cases:
        record = records.get(case.case_id)
        if record is None or record.get("status") != "ok":
            continue
        regions = case.truth["regions"]
        mono = case.category in MONOLINGUAL_CATEGORIES
        for window in record.get("windows") or []:
            if window.get("dropped"):
                dropped += 1
                continue
            cls, truth_lang = window_class(window_truth_seconds(regions, window["intervals"]))
            counts[cls] += 1
            held_back += bool(window.get("held_back"))
            confirmed += bool(window.get("confirmed"))
            if cls == "pure":
                for table, key in ((false_detected, "detected"), (false_chosen, "chosen")):
                    miss = window.get(key) is not None and window[key] != truth_lang
                    table["all"][0] += miss
                    table["all"][1] += 1
                    if mono:
                        table["monolingual"][0] += miss
                        table["monolingual"][1] += 1
            for cause, flagged in (
                ("held_back", window.get("held_back")),
                ("below_threshold", window.get("chosen_probability") is not None
                 and window["chosen_probability"] < language_threshold),
            ):
                if not flagged:
                    continue
                if cls == "none":
                    uncertain["no_truth"] += 1
                    continue
                uncertain[cause][1] += 1
                uncertain[cause][0] += cls == "mixed" or window.get("chosen") != truth_lang
            slices = window.get("slices")
            if slices is None:
                continue
            flagged = len({code for code, p in slices if p >= slice_probability}) >= 2
            mixed_flags["true_mixed"] += cls == "mixed"
            if flagged:
                mixed_flags["flagged"] += 1
                if cls == "none":
                    mixed_flags["no_truth"] += 1
                else:
                    mixed_flags["correct"] += cls == "mixed"
                if mono:
                    mixed_flags["on_monolingual_cases"].add(case.case_id)
    evaluable = mixed_flags["flagged"] - mixed_flags["no_truth"]
    precision = wilson_interval(mixed_flags["correct"], evaluable)
    return {
        "windows": sum(counts.values()), "classes": counts, "dropped_tails": dropped,
        "held_back": held_back, "confirmed": confirmed,
        "false_switches": {"detected": _rate(false_detected), "chosen": _rate(false_chosen)},
        "language_uncertain": {
            "held_back": wilson_interval(uncertain["held_back"][0], uncertain["held_back"][1]),
            "below_threshold": wilson_interval(uncertain["below_threshold"][0], uncertain["below_threshold"][1]),
            "no_truth_windows": uncertain["no_truth"],
        },
        "language_mixed": {
            "flagged": mixed_flags["flagged"], "not_evaluable_no_truth": mixed_flags["no_truth"],
            "precision": precision,
            "recall": mixed_flags["correct"] / mixed_flags["true_mixed"] if mixed_flags["true_mixed"] else None,
            "true_mixed_windows": mixed_flags["true_mixed"],
            "on_monolingual_cases": sorted(mixed_flags["on_monolingual_cases"]),
        },
    }


def chain_differences(first: dict[str, dict], second: dict[str, dict]) -> list[str]:
    """Case ids whose decoded segment lists differ (start, end, text, language); a case one run
    misses or failed counts as a difference."""
    diffs = []
    for case_id in sorted(set(first) | set(second)):
        a, b = first.get(case_id), second.get(case_id)
        if a is None or b is None or a.get("status") != "ok" or b.get("status") != "ok":
            diffs.append(case_id)
            continue
        def key(record):
            return [(s["start"], s["end"], s["text"], s["language"]) for s in record["segments"]]
        if key(a) != key(b):
            diffs.append(case_id)
    return diffs


def cmd_compare(args: argparse.Namespace) -> None:
    _, first = load_run(Path(args.first))
    _, second = load_run(Path(args.second))
    diffs = chain_differences(first, second)
    common = sum(1 for i in set(first) & set(second)
                 if first[i].get("status") == "ok" and second[i].get("status") == "ok")
    print(json.dumps({"first": args.first, "second": args.second,
                      "cases_compared": common, "differing": diffs}, indent=2))
    if args.out:
        dump_json(Path(args.out), {"differing": diffs, "cases_compared": common})
    if diffs:
        sys.exit(1)


def screen_report(cases: list[Case], records: dict[str, dict]) -> dict[str, dict]:
    """Per-config tally of the language screen: how many of the config's cases the run detected
    as a language other than the truth language. A missing or failed record, or one without a
    file language, counts as a miss: the screen cannot confirm the language either way."""
    rows: dict[str, dict] = {}
    for case in cases:
        if case.category != "screen" or case.truth is None:
            continue
        speech = [region for region in case.truth["regions"] if region["kind"] == "speech"]
        if not speech:
            continue
        config, truth_language = speech[0]["config"], speech[0]["language"]
        row = rows.setdefault(config, {"config": config, "language": truth_language,
                                       "cases": 0, "misses": 0, "missed_cases": []})
        row["cases"] += 1
        record = records.get(case.case_id)
        detected = None
        if record is not None and record.get("status") == "ok":
            detected = (record.get("file_language") or {}).get("language")
        if detected != truth_language:
            row["misses"] += 1
            row["missed_cases"].append(case.case_id)
    return rows


def screen_allow_list(rows: dict[str, dict]) -> list[str]:
    """The screen's allow list: every config with zero missed cases, sorted."""
    return sorted(config for config, row in rows.items() if row["misses"] == 0)


def cmd_screen_report(args: argparse.Namespace) -> None:
    cases, _ = load_cases(Path(args.cases))
    _, records = load_run(Path(args.run))
    rows = screen_report(cases, records)
    for config in sorted(rows):
        row = rows[config]
        print(f"{config:<14} {row['language']:<5} {row['misses']} of {row['cases']} missed"
              + (f": {', '.join(row['missed_cases'])}" if row["missed_cases"] else ""))
    allow = screen_allow_list(rows)
    print(f"allow: {len(allow)} of {len(rows)} configs had zero misses")
    if args.out:
        dump_json(Path(args.out), allow)
        print(f"wrote {args.out}")


# protocol-heldout.md's gates, as fractions (1 CER point = 0.01)
L_SUSTAINED = 0.01      # CER vs OracleRouting, t upper bound, sustained and quiet_second
L_MONOLINGUAL = 0.005   # CER vs A0, t upper bound
L_MINORITY = 0.01       # CER and WLS vs A0, t upper bound, minority and rapid
WLS_SUSTAINED_MAX = 0.05
WLS_MONOLINGUAL_MAX = 0.01
L_NOISE_BETWEEN = 0.01  # of the case's reference characters
WALL_LIMIT = 1.25
L_MONOLONG_CASE = 0.01  # amendment 12: per case vs A0 (vs O0 on gate O, vs S0-cpu for P-cpu)
L_LOWCONF_CASE = 0.01   # amendment 12: per case vs A1R
L_CPU_LOWCONF = 0.02    # amendment 15: P-cpu per case vs P
CPU_SECONDS_LIMIT = 1.10
WLS_EXCLUSION = 0.5     # amendment 12: the long-monolingual check excludes a case whose baseline is here
CLOSE_PAIR_CASE = "heldout-sustained-cs-sk"
CLOSE_PAIR_WLS = 0.05
GATE_F_MIN_FLAGS = 10
GATE_F_LOWER = 0.60
GATED_ARMS = ("A1", "A1R", "P")           # section 5 judged in this order (amendment 12's order)
PRODUCT_ROLES = {"P", "P-A1R", "P-A1", "P-cpu", "O1"}
CPU_ROLES = {"S0-cpu", "P-cpu"}
ARM_ROLES = ["A0", "A1", "A1R", "A1RH", "A1RHS", "OracleRouting", "OracleIsolated",
             "P", "P-A1R", "P-A1", "S0-cpu", "P-cpu", "O0", "O1"]
SPEC_LIMIT_MARKERS = ("holds two languages", "two languages in one window")


def cpu_per_audio_hour(records: dict[str, dict], field: str) -> float | None:
    """Sum of `field` (wall_seconds or cpu_seconds) over the ok records, per hour of their audio."""
    spent = audio = 0.0
    for r in records.values():
        if r.get("status") == "ok" and r.get(field) is not None:
            spent += r[field]
            audio += r.get("audio_seconds") or 0.0
    return spent * 3600 / audio if audio else None


def arm_resources(records: dict[str, dict]) -> dict:
    """Amendment 14's reported-not-gated figures for one draw: wall and CPU seconds per hour
    of audio (user+system of the process, threads included) and the run's peak resident set."""
    rss_values = [r["peak_rss_mib"] for r in records.values()
                  if r.get("status") == "ok" and r.get("peak_rss_mib") is not None]
    return {"wall_s_per_audio_h": cpu_per_audio_hour(records, "wall_seconds"),
            "cpu_s_per_audio_h": cpu_per_audio_hour(records, "cpu_seconds"),
            "peak_rss_mib": max(rss_values) if rss_values else None}


def merge_shards(entries: list[tuple]) -> list[dict]:
    """One logical draw per run label. Files that share a label and cover disjoint cases are
    the same draw continued across dispatches (an `only` subset per CI job), not a repeated
    decode; a repeat decode carries the -r2/-r3 labels. Overlapping same-label files stay
    separate draws, so a mislabeled rerun still shows as a draw instead of corrupting one."""
    merged: list[dict] = []
    for path, header, records in entries:
        slot = next((m for m in merged if m["ids"].isdisjoint(records)), None)
        if slot is None:
            slot = {"paths": [], "headers": [], "records": {}, "ids": set()}
            merged.append(slot)
        slot["paths"].append(path)
        slot["headers"].append(header)
        slot["records"].update(records)
        slot["ids"] |= set(records)
    return merged


def _metric_of(entry: dict, name: str):
    return entry["metrics"][name] if entry.get("status") == "ok" else None


def _mean_of(scored: dict[str, dict], ids: list[str], name: str):
    values = [v for cid in ids if (v := _metric_of(scored.get(cid, {}), name)) is not None]
    return sum(values) / len(values) if values else None


def _sum_of(scored: dict[str, dict], ids: list[str], name: str):
    values = [v for cid in ids if (v := _metric_of(scored.get(cid, {}), name)) is not None]
    return sum(values) if values else None


def _case_diffs(x: dict[str, dict], base: dict[str, dict], ids: list[str], name: str) -> list[float]:
    return [
        a - b
        for cid in ids
        if (a := _metric_of(x.get(cid, {}), name)) is not None and (b := _metric_of(base.get(cid, {}), name)) is not None
    ]


def _interval_verdict(diffs: list[float], bound: float) -> dict:
    """upper interval bound <= bound; a single case's measured difference is the point."""
    iv = case_interval(diffs)
    if not diffs:
        return {"verdict": "unavailable", "interval": iv, "bound": bound}
    ok = iv["mean"] <= bound if iv["hi"] is None else iv["hi"] <= bound
    return {"verdict": "pass" if ok else "fail", "interval": iv, "bound": bound}


def _per_case_verdict(x: dict[str, dict], base: dict[str, dict], ids: list[str], name: str, margin: float,
                      exclude=None) -> dict:
    """Per case: x's metric may pass the baseline's by at most `margin`; `exclude` drops a case on
    the baseline's record (amendment 12 excludes on the baseline's own wrong-language share)."""
    bad, excluded, compared = [], [], 0
    for cid in ids:
        a, b = _metric_of(x.get(cid, {}), name), _metric_of(base.get(cid, {}), name)
        if a is None or b is None:
            bad.append(cid)  # a pair that cannot be compared cannot pass
            continue
        if exclude is not None and exclude(base[cid]):
            excluded.append(cid)
            continue
        compared += 1
        if a > b + margin:
            bad.append(cid)
    verdict = "pass" if not bad and compared else ("fail" if bad or compared else "unavailable")
    return {"verdict": verdict, "failed": bad, "excluded": excluded, "n": compared}


def _emitted_zero(x: dict[str, dict], ids: list[str]) -> dict:
    """Noise-only: the case's normalised hypothesis must be empty."""
    bad = [cid for cid in ids
           if x.get(cid, {}).get("status") != "ok" or len(x[cid].get("hypothesis") or "")]
    return {"verdict": "pass" if not bad and ids else ("unavailable" if not ids else "fail"), "failed": bad}


def _ins_over(x: dict[str, dict], base: dict[str, dict], ids: list[str], share: float) -> dict:
    """Noise-between: per case, insertions <= baseline's insertions + `share` of its reference chars."""
    bad, compared = [], 0
    for cid in ids:
        a, b = x.get(cid, {}), base.get(cid, {})
        if a.get("status") != "ok" or b.get("status") != "ok":
            bad.append(cid)
            continue
        compared += 1
        ref_chars = sum(r["ref_chars"] for r in a.get("regions", []) if r["kind"] == "speech")
        if a["char_ops"]["ins"] > b["char_ops"]["ins"] + share * ref_chars:
            bad.append(cid)
    return {"verdict": "pass" if not bad and compared else ("unavailable" if not compared and not bad else "fail"),
            "failed": bad, "n": compared}


def _noise_gap_over(x: dict[str, dict], base: dict[str, dict], ids: list[str], share: float) -> dict:
    """Noise-between, protocol 2's measure: per case, the characters written over noise and over
    the silence between utterances (noise_chars + gap_chars) may pass the baseline's by at most
    `share` of the case's reference characters. An insertion inside speech never reaches this."""
    bad, compared = [], 0
    for cid in ids:
        a, b = x.get(cid, {}), base.get(cid, {})
        if a.get("status") != "ok" or b.get("status") != "ok":
            bad.append(cid)
            continue
        compared += 1
        ref_chars = sum(r["ref_chars"] for r in a.get("regions", []) if r["kind"] == "speech")

        def over(entry):
            metrics = entry.get("metrics") or {}
            return (metrics.get("noise_chars") or 0) + (metrics.get("gap_chars") or 0)
        if over(a) > over(b) + share * ref_chars:
            bad.append(cid)
    return {"verdict": "pass" if not bad and compared else ("unavailable" if not compared and not bad else "fail"),
            "failed": bad, "n": compared}


def _wall_mean_check(x_draws: list, base_draws: list, ids: list[str]) -> dict:
    """Protocol 2's throughput check: the mean of an arm's per-draw wall totals against the mean
    of A0's. A single draw's machine swing cannot read it. Each element of `x_draws`/`base_draws`
    is a draw's scored records."""
    def totals(draws):
        return [t for scored in draws if (t := _sum_of(scored, ids, "wall_seconds")) is not None]
    mine, base = totals(x_draws), totals(base_draws)
    mean_x, mean_b = (sum(v) / len(v) if v else None for v in (mine, base))
    verdict = ("unavailable" if mean_x is None or mean_b is None
               else "pass" if mean_x <= WALL_LIMIT * mean_b else "fail")
    return {"verdict": verdict, "value": mean_x, "baseline": mean_b, "draws": [len(mine), len(base)]}


def _run_check_decoding(records: dict[str, dict], need_device: str | None, need_decoding: str) -> dict:
    """Every ok case ran the expected device and decoding path."""
    bad = [cid for cid, r in records.items()
           if r.get("status") == "ok" and ((need_device and r.get("device") != need_device)
                                          or r.get("decoding") != need_decoding)]
    return {"verdict": "pass" if not bad else "fail", "failed": bad}


def _spec_limit_check() -> dict:
    """Section 5's spec row: the product's spec states the two-languages-in-one-window limit."""
    hits = []
    for spec in (REPO / "openspec").glob("**/specs/**/spec.md"):
        try:
            text = spec.read_text(encoding="utf-8")
        except OSError:
            continue
        if any(marker in text for marker in SPEC_LIMIT_MARKERS):
            hits.append(str(spec.relative_to(REPO)))
    return {"verdict": "pass" if hits else "fail", "files": hits}


def gate_g_checks(x: dict[str, dict], ctx: dict, group: dict, arm_label: str,
                  protocol: int = 1) -> list[dict]:
    """The section 5 table for one judged arm, plus amendment 12's extra rows. `protocol` picks
    protocol-heldout-2.md's readings where section 2 changes them: noise-between scores noise
    and gap characters, and the per-draw wall row is absent (decide adds the mean-over-draws
    check once per arm)."""
    checks = []
    cases = group["cases"]

    def ids_of(*cats):
        return [c.case_id for c in cases if c.category in cats]
    a0, oracle, a1r = ctx.get("A0"), ctx.get("OracleRouting"), ctx.get("A1R")

    def named(name, result):
        result["check"] = name
        checks.append(result)
        return result

    def no_cases():
        return {"verdict": "n/a", "why": "the build has no such cases"}

    for category in ("sustained", "quiet_second"):
        ids = ids_of(category)
        mean = _mean_of(x, ids, "wrong_language_share")
        named(f"{category}: mean wrong-language share ≤ {WLS_SUSTAINED_MAX}",
              no_cases() if not ids else
              {"verdict": "pass" if mean is not None and mean <= WLS_SUSTAINED_MAX else
               ("fail" if mean is not None else "unavailable"), "value": mean, "n": len(ids)})
        named(f"{category}: CER vs OracleRouting upper ≤ {L_SUSTAINED}",
              no_cases() if not ids else
              (_interval_verdict(_case_diffs(x, oracle, ids, "cer"), L_SUSTAINED) if oracle
               else {"verdict": "unavailable", "why": "no OracleRouting run"}))

    ids = ids_of("monolingual")
    mean = _mean_of(x, ids, "wrong_language_share")
    named(f"monolingual: mean wrong-language share ≤ {WLS_MONOLINGUAL_MAX}",
          no_cases() if not ids else
          {"verdict": "pass" if mean is not None and mean <= WLS_MONOLINGUAL_MAX else
           ("fail" if mean is not None else "unavailable"), "value": mean, "n": len(ids)})
    named(f"monolingual: CER vs A0 upper ≤ {L_MONOLINGUAL}",
          no_cases() if not ids else
          (_interval_verdict(_case_diffs(x, a0, ids, "cer"), L_MONOLINGUAL) if a0
           else {"verdict": "unavailable", "why": "no A0 run"}))

    for category in ("minority", "rapid"):
        ids = ids_of(category)
        for metric in ("cer", "wrong_language_share"):
            named(f"{category}: {metric} vs A0 upper ≤ {L_MINORITY}",
                  no_cases() if not ids else
                  (_interval_verdict(_case_diffs(x, a0, ids, metric), L_MINORITY) if a0
                   else {"verdict": "unavailable", "why": "no A0 run"}))

    noise = [c for c in cases if c.category == "noise"]
    noise_only = [c.case_id for c in noise if not any(r["kind"] == "speech" for r in c.truth["regions"])]
    noise_between = [c.case_id for c in noise if any(r["kind"] == "speech" for r in c.truth["regions"])]
    named("noise-only: emitted characters = 0 on each case",
          no_cases() if not noise_only else _emitted_zero(x, noise_only))
    if protocol == 2:
        named(f"noise-between: noise + gap chars ≤ A0's + {L_NOISE_BETWEEN:.0%} of reference chars per case",
              no_cases() if not noise_between else
              (_noise_gap_over(x, a0, noise_between, L_NOISE_BETWEEN) if a0
               else {"verdict": "unavailable", "why": "no A0 run"}))
    else:
        named(f"noise-between: insertions ≤ A0's + {L_NOISE_BETWEEN:.0%} of reference chars per case",
              no_cases() if not noise_between else
              (_ins_over(x, a0, noise_between, L_NOISE_BETWEEN) if a0 else {"verdict": "unavailable", "why": "no A0 run"}))

    all_ids = [c.case_id for c in cases]
    named("timestamp faults ≤ A0's total",
          {"verdict": "pass" if (m := _sum_of(x, all_ids, "timestamp_faults")) is not None
           and _sum_of(a0, all_ids, "timestamp_faults") is not None and m <= _sum_of(a0, all_ids, "timestamp_faults")
           else ("fail" if m is not None else "unavailable"), "value": m} if a0 else
          {"verdict": "unavailable", "why": "no A0 run"})
    if protocol == 1:  # protocol 2 replaces this row with one mean-over-draws check per arm
        wall_x, wall_a0 = _sum_of(x, all_ids, "wall_seconds"), _sum_of(a0, all_ids, "wall_seconds") if a0 else None
        named(f"wall time ≤ {WALL_LIMIT} × A0",
              {"verdict": "pass" if wall_x is not None and wall_a0 is not None and wall_x <= WALL_LIMIT * wall_a0
               else ("fail" if wall_x is not None and wall_a0 is not None else "unavailable"),
               "value": wall_x, "baseline": wall_a0})
    named("spec states the two-languages-in-one-window limit", _spec_limit_check())

    ids = ids_of("monolingual_long")
    if ids:
        for metric in ("cer", "wrong_language_share"):
            named(f"monolingual_long: per case {metric} ≤ A0 + {L_MONOLONG_CASE} (amendment 12)",
                  _per_case_verdict(x, a0, ids, metric, L_MONOLONG_CASE,
                                    exclude=lambda b: _metric_of(b, "wrong_language_share") > WLS_EXCLUSION) if a0
                  else {"verdict": "unavailable", "why": "no A0 run"})
    ids = ids_of("switch_lowconf") or ([c.case_id for c in cases] if group.get("lowconf_dir") else [])
    if ids:
        if arm_label == "P":  # the rule-bearing judged arm compares with A1R
            for metric in ("cer", "wrong_language_share"):
                named(f"switch_lowconf: per case {metric} ≤ A1R + {L_LOWCONF_CASE} (amendment 12)",
                      _per_case_verdict(x, a1r, ids, metric, L_LOWCONF_CASE) if a1r
                      else {"verdict": "unavailable", "why": "no A1R run"})
        elif arm_label == "A1R":
            named("switch_lowconf: A1R is the baseline of this check", {"verdict": "n/a"})
        else:
            named("switch_lowconf: not a rule-bearing arm", {"verdict": "n/a"})
    return checks


def gate_o_checks(o1: dict[str, dict], o1_records: dict[str, dict], o0: dict[str, dict] | None,
                  o0_records: dict[str, dict], group: dict) -> list[dict]:
    """Section 9: the section 5 table with O0 in place of A0, plus CPU seconds per hour ≤ 1.10×."""
    checks = []
    cases = group["cases"]

    def ids_of(*cats):
        return [c.case_id for c in cases if c.category in cats]

    def named(name, result):
        result["check"] = name
        checks.append(result)
        return result

    if o0 is None:
        return [{"check": "gate O: no O0 run", "verdict": "unavailable"}]
    for category in ("sustained", "quiet_second"):
        ids = ids_of(category)
        mean = _mean_of(o1, ids, "wrong_language_share")
        named(f"O1 {category}: mean wrong-language share ≤ {WLS_SUSTAINED_MAX}",
              {"verdict": "pass" if mean is not None and mean <= WLS_SUSTAINED_MAX else
               ("fail" if mean is not None else "unavailable"), "value": mean})
        named(f"O1 {category}: CER vs O0 upper ≤ 0 (section 9)",
              _interval_verdict(_case_diffs(o1, o0, ids, "cer"), 0.0))
    ids = ids_of("monolingual")
    mean = _mean_of(o1, ids, "wrong_language_share")
    named(f"O1 monolingual: mean wrong-language share ≤ {WLS_MONOLINGUAL_MAX}",
          {"verdict": "pass" if mean is not None and mean <= WLS_MONOLINGUAL_MAX else
           ("fail" if mean is not None else "unavailable"), "value": mean})
    named(f"O1 monolingual: CER vs O0 upper ≤ {L_MONOLINGUAL}",
          _interval_verdict(_case_diffs(o1, o0, ids, "cer"), L_MONOLINGUAL))
    for category in ("minority", "rapid"):
        ids = ids_of(category)
        for metric in ("cer", "wrong_language_share"):
            named(f"O1 {category}: {metric} vs O0 upper ≤ {L_MINORITY}",
                  _interval_verdict(_case_diffs(o1, o0, ids, metric), L_MINORITY))
    noise = [c for c in cases if c.category == "noise"]
    noise_only = [c.case_id for c in noise if not any(r["kind"] == "speech" for r in c.truth["regions"])]
    noise_between = [c.case_id for c in noise if any(r["kind"] == "speech" for r in c.truth["regions"])]
    named("O1 noise-only: emitted characters = 0 on each case", _emitted_zero(o1, noise_only))
    named(f"O1 noise-between: insertions ≤ O0's + {L_NOISE_BETWEEN:.0%} of reference chars",
          _ins_over(o1, o0, noise_between, L_NOISE_BETWEEN))
    all_ids = [c.case_id for c in cases]
    x_faults, b_faults = _sum_of(o1, all_ids, "timestamp_faults"), _sum_of(o0, all_ids, "timestamp_faults")
    named("O1 timestamp faults ≤ O0's total",
          {"verdict": "pass" if x_faults is not None and b_faults is not None and x_faults <= b_faults
           else ("fail" if x_faults is not None and b_faults is not None else "unavailable"),
           "value": x_faults, "baseline": b_faults})
    wall_x, wall_b = _sum_of(o1, all_ids, "wall_seconds"), _sum_of(o0, all_ids, "wall_seconds")
    named(f"O1 wall time ≤ {WALL_LIMIT} × O0",
          {"verdict": "pass" if wall_x is not None and wall_b is not None and wall_x <= WALL_LIMIT * wall_b
           else ("fail" if wall_x is not None and wall_b is not None else "unavailable"),
           "value": wall_x, "baseline": wall_b})
    named("O1 spec states the two-languages-in-one-window limit", _spec_limit_check())
    ids = ids_of("monolingual_long")
    if ids:
        for metric in ("cer", "wrong_language_share"):
            named(f"O1 monolingual_long: per case {metric} ≤ O0 + {L_MONOLONG_CASE} (amendment 12)",
                  _per_case_verdict(o1, o0, ids, metric, L_MONOLONG_CASE,
                                    exclude=lambda b: _metric_of(b, "wrong_language_share") > WLS_EXCLUSION))
    # CPU seconds per hour of audio: user+system of the decode, over the cases' audio time
    x_rate = cpu_per_audio_hour(o1_records, "cpu_seconds")
    b_rate = cpu_per_audio_hour(o0_records, "cpu_seconds")
    named(f"O1 CPU seconds per hour ≤ {CPU_SECONDS_LIMIT} × O0",
          {"verdict": "pass" if x_rate is not None and b_rate is not None and x_rate <= CPU_SECONDS_LIMIT * b_rate
           else ("fail" if x_rate is not None and b_rate is not None else "unavailable"),
           "value": x_rate, "baseline": b_rate})
    return checks


def cmd_decide(args: argparse.Namespace) -> None:
    role_map = {}
    for spec in [s for group_specs in args.role or [] for s in group_specs]:
        if "=" not in spec or not spec.split("=", 1)[0]:
            fail("--role takes ROLE=LABEL, for example --role P=P5")
        role_map[spec.split("=", 1)[0]] = spec.split("=", 1)[1]

    # group the run files by the case build they ran on: the manifest sha256 names the build,
    # so a run file from another machine (the CPU arms run on CI) groups with a local build
    # whose manifest matches even though the recorded cases_dir paths differ
    groups: dict[str, dict] = {}
    for name in args.runs:
        path = Path(name)
        header, records = load_run(path)
        if not header.get("cases_dir"):
            fail(f"{path}: the run header names no cases_dir")
        key = header.get("manifest_sha256") or str(Path(header["cases_dir"]).resolve())
        group = groups.setdefault(key, {"dirs": []})
        group["dirs"].append(Path(header["cases_dir"]))
        label = header["arm"]
        group.setdefault("runs", {}).setdefault(label, []).append((path, header, records))
    for key, group in groups.items():
        existing = [d for d in group["dirs"] if (d / "manifest.json").exists()]
        if not existing:
            fail(f"{group['dirs'][0]}: the cases dir of a run is not a build (no manifest.json)")
        matching = [d for d in existing if sha256_file(d / "manifest.json") == key]
        group["dir"] = (matching or existing)[0]  # truth and WAVs are read from this local copy
        group["lowconf_dir"] = any("lowconf" in d.name for d in group["dirs"])
        group["cases"], group["manifest_sha"] = load_cases(group["dir"])
        group["cat"] = {c.case_id: c.category for c in group["cases"]}

    # summaries, one per manifest, when the caller has them; decide computes the same metrics itself
    summaries = {}
    for name in args.summary or []:
        body = json.loads(Path(name).read_text(encoding="utf-8"))
        summaries[body["manifest_sha256"]] = body

    out = {"protocol": args.protocol,
           "runs": [str(p) for _, group in groups.items() for runs in group["runs"].values() for p, _, _ in runs],
           "groups": {}, "arms": {}, "verdict": {}}
    for key, group in sorted(groups.items()):
        group["summary"] = summaries.get(group["manifest_sha"])
        out["groups"][key] = {"manifest_sha256": group["manifest_sha"], "cases": len(group["cases"]),
                              "summary": bool(group["summary"])}

    def draws_of(role: str, group: dict) -> list[dict]:
        """Every draw of a role: the label's files (disjoint shards merged by `merge_shards`),
        then label-r2, label-r3, ... in order."""
        label = role_map.get(role, role)
        runs = group["runs"]
        draws = merge_shards(list(runs.get(label, [])))
        draw = 2
        while (label_r := f"{label}-r{draw}") in runs:
            draws += merge_shards(list(runs[label_r]))
            draw += 1
        return draws

    def scored_draws(role: str, group: dict) -> list[tuple[dict, dict[str, dict]]]:
        """(draw, scored records) per draw."""
        return [(d, score_records(group["cases"], d["records"])) for d in draws_of(role, group)]

    # ---- partial-run conditions and provenance, per arm in each group it ran in
    def arm_state(role: str, group: dict) -> dict:
        draws = draws_of(role, group)
        state = {"draws": len(draws), "partial": [],
                 "files": [str(p) for d in draws for p in d["paths"]]}
        if not draws:
            state["partial"].append("no run")
            return state
        scope = (set(cpu_scope_ids(group["cases"], "+".join(d.name for d in group["dirs"])))
                 if role in CPU_ROLES else {c.case_id for c in group["cases"]})
        for d in draws:
            names = "+".join(p.name for p in d["paths"])
            records = d["records"]
            missing = sorted(cid for cid in scope if records.get(cid, {}).get("status") != "ok")
            if missing:
                state["partial"].append(f"{names}: cases missing or failed {missing}")
            failed_check = sorted(cid for cid in scope
                                  if (records.get(cid, {}).get("capture_check") or {}).get("ok") is False)
            if failed_check:
                state["partial"].append(f"{names}: capture check failed on {failed_check}")
            if any(h.get("manifest_sha256") not in (None, group["manifest_sha"]) for h in d["headers"]):
                state["partial"].append(f"{names}: a file's manifest differs from the build's {group['manifest_sha']}")
            for path in d["paths"]:
                if Path(str(path) + ".gpu-busy").exists():
                    state["partial"].append(f"{path.name}: another process was on the GPU during this timed arm")
            decoding_of = [r.get("decoding") for cid, r in records.items()
                           if cid in scope and r.get("status") == "ok"]
            if any(h.get("device") == "cuda" for h in d["headers"]) and any(x != "batched" for x in decoding_of):
                state["partial"].append(f"{names}: a GPU arm left the batched path")
            if role == "P-cpu" and (any(h.get("device") != "cpu" for h in d["headers"])
                                    or any(x != "batched" for x in decoding_of)):
                state["partial"].append(f"{names}: amendment 15 wants device cpu and decoding batched on every case")
        # provenance (amendment 16): every file's header, also inside a merged draw
        product_role = role in PRODUCT_ROLES
        for d in draws:
            for path, header in zip(d["paths"], d["headers"], strict=True):
                code = header.get("code")
                if not code:
                    state["partial"].append(f"{path.name}: no code record in the run header")
                    continue
                if product_role:
                    if code.get("standin_copy"):
                        state["partial"].append(f"{path.name}: a product arm ran from a stand-in copy")
                    if code.get("src_dirty") is not False:
                        state["partial"].append(f"{path.name}: src/ was dirty")
                    if args.expect_product and code.get("product") != args.expect_product:
                        state["partial"].append(f"{path.name}: product code {code.get('product')} ≠ {args.expect_product}")
                else:
                    if not code.get("standin_copy"):
                        state["partial"].append(f"{path.name}: a base-code arm ran outside a stand-in copy")
                    if args.expect_base and code.get("product") != args.expect_base:
                        state["partial"].append(f"{path.name}: base code {code.get('product')} ≠ {args.expect_base}")
        base_commits = {h.get("code", {}).get("product") for d in draws for h in d["headers"]
                        if not product_role and h.get("code")}
        if not product_role and len(base_commits) > 1:
            state["partial"].append(f"base-code runs name different base commits {sorted(base_commits)}")
        return state

    verdict = {"order": [], "ship": None, "detail": []}
    for key, group in sorted(groups.items()):
        # scored draw pools per role; a check of draw i pairs with the baseline's draw i (or its last)
        pools = {role: scored_draws(role, group) for role in ARM_ROLES}
        all_ids = [c.case_id for c in group["cases"]]

        def pool(role: str, i: int = 0, pools=pools) -> dict[str, dict] | None:
            draws = pools[role]
            return draws[min(i, len(draws) - 1)][1] if draws else None

        for role in ARM_ROLES:
            draws = draws_of(role, group)
            if not draws:
                continue
            state = arm_state(role, group)
            state["checks"] = []
            # gate G for the judged arms (every draw must pass: pass^k)
            if role in GATED_ARMS:
                for i, d in enumerate(draws):
                    x = score_records(group["cases"], d["records"])
                    ctx = {r: pool(r, i) for r in ARM_ROLES}
                    state["checks"] += [dict(c, draw=i + 1)
                                        for c in gate_g_checks(x, ctx, group, role, protocol=args.protocol)]
                if args.protocol == 2:
                    # protocol 2 section 2 item 5: throughput is the mean over this arm's draws
                    # against the mean of A0's, so one slow machine run cannot read the check
                    state["checks"].append(
                        {"check": f"wall time ≤ {WALL_LIMIT} × A0 (mean over draws)",
                         **_wall_mean_check([scored for _d, scored in pools[role]],
                                            [scored for _d, scored in pools["A0"]], all_ids)})
            if role == "P":
                # section 6: the close pair
                for i, d in enumerate(draws):
                    records = d["records"]
                    x = score_records(group["cases"], records)
                    if CLOSE_PAIR_CASE in group["cat"]:
                        share = _metric_of(x.get(CLOSE_PAIR_CASE, {}), "wrong_language_share")
                        state["checks"].append({"check": f"close pair {CLOSE_PAIR_CASE}: wrong-language share ≤ {CLOSE_PAIR_WLS}",
                                                "verdict": "pass" if share is not None and share <= CLOSE_PAIR_WLS
                                                else ("fail" if share is not None else "unavailable"),
                                                "value": share, "draw": i + 1})
                    else:
                        state["checks"].append({"check": f"close pair {CLOSE_PAIR_CASE}", "verdict": "n/a",
                                                "why": "the case is not in this build", "draw": i + 1})
                # chain: P vs A1RHS (the product's shipped rule); protocol 2 reads the check only
                # when the chain arm is present — it does not run in the second held-out set
                a1rhs = draws_of("A1RHS", group)
                if a1rhs:
                    for i, d in enumerate(draws):
                        diffs = chain_differences(d["records"], a1rhs[min(i, len(a1rhs) - 1)]["records"])
                        state["checks"].append({"check": "chain: P's segments equal A1RHS's", "verdict":
                                                "pass" if not diffs else "fail", "differing": diffs, "draw": i + 1})
                elif args.protocol == 1:
                    state["checks"].append({"check": "chain: P's segments equal A1RHS's", "verdict": "unavailable",
                                            "why": "no A1RHS run"})
            for pair_role, against in (("P-A1R", "A1R"), ("P-A1", "A1")):
                if role == pair_role:
                    base_draws = draws_of(against, group)
                    for i, d in enumerate(draws):
                        if not base_draws:
                            if args.protocol == 1:
                                state["checks"].append({"check": f"chain: {pair_role}'s segments equal {against}'s",
                                                        "verdict": "unavailable", "why": f"no {against} run"})
                            continue
                        diffs = chain_differences(d["records"], base_draws[min(i, len(base_draws) - 1)]["records"])
                        state["checks"].append({"check": f"chain: {pair_role}'s segments equal {against}'s",
                                                "verdict": "pass" if not diffs else "fail", "differing": diffs,
                                                "draw": i + 1})
            # run-check + amendment 14/15 for the CPU arms
            if role == "P-cpu":
                d0 = draws[0]
                state["checks"].append({"check": "P-cpu run check: device cpu, decoding batched on every case",
                                        **_run_check_decoding(d0["records"], "cpu", "batched")})
                frozen = (d0["headers"][0].get("policy") or {}).get("batched", {}).get("cpu_batch_size")
                wrong_batch = [h.get("batch_size") for h in d0["headers"] if h.get("batch_size") != frozen]
                state["checks"].append({"check": "P-cpu ran at the frozen cpu_batch_size (amendment 15)",
                                        "verdict": "pass" if not wrong_batch else "fail",
                                        "value": [h.get("batch_size") for h in d0["headers"]],
                                        "expected": frozen})
                s0 = pool("S0-cpu")
                x = score_records(group["cases"], d0["records"])
                ids = [c.case_id for c in group["cases"] if c.category == "monolingual_long"]
                for metric in ("cer", "wrong_language_share"):
                    state["checks"].append(
                        {"check": f"P-cpu monolingual_long: per case {metric} ≤ S0-cpu + {L_MONOLONG_CASE}",
                         **({"verdict": "n/a", "why": "the build has no such cases"} if not ids else
                            (_per_case_verdict(x, s0, ids, metric, L_MONOLONG_CASE,
                                               exclude=lambda b: _metric_of(b, "wrong_language_share") > WLS_EXCLUSION)
                             if s0 else {"verdict": "unavailable", "why": "no S0-cpu run"}))})
                p_gpu = pool("P")
                ids = [c.case_id for c in group["cases"]
                       if c.category == "switch_lowconf" or group["lowconf_dir"]]
                for metric in ("cer", "wrong_language_share"):
                    state["checks"].append(
                        {"check": f"P-cpu switch_lowconf: per case {metric} ≤ P + {L_CPU_LOWCONF} (amendment 15)",
                         **({"verdict": "n/a", "why": "the build has no such cases"} if not ids else
                            (_per_case_verdict(x, p_gpu, ids, metric, L_CPU_LOWCONF) if p_gpu
                             else {"verdict": "unavailable", "why": "no P run"}))})
                noise_between = [c.case_id for c in group["cases"] if c.category == "noise"
                                 and any(r["kind"] == "speech" for r in c.truth["regions"])]
                if args.protocol == 2:
                    state["checks"].append(
                        {"check": f"P-cpu noise-between: noise + gap chars ≤ S0-cpu + {L_NOISE_BETWEEN:.0%} of reference chars",
                         **({"verdict": "n/a", "why": "the build has no such cases"} if not noise_between else
                            (_noise_gap_over(x, s0, noise_between, L_NOISE_BETWEEN) if s0
                             else {"verdict": "unavailable", "why": "no S0-cpu run"}))})
                else:
                    state["checks"].append(
                        {"check": f"P-cpu noise-between: insertions ≤ S0-cpu + {L_NOISE_BETWEEN:.0%} of reference chars",
                         **({"verdict": "n/a", "why": "the build has no such cases"} if not noise_between else
                            (_ins_over(x, s0, noise_between, L_NOISE_BETWEEN) if s0
                             else {"verdict": "unavailable", "why": "no S0-cpu run"}))})
            # gate O for O1 vs O0 — protocol 2 does not run it (section 2 item 7)
            if role == "O1" and args.protocol == 1:
                d0 = draws[0]
                o0_draws = draws_of("O0", group)
                x = score_records(group["cases"], d0["records"])
                state["checks"].append({"check": "O1 run check: device cpu, decoding onnx on every case",
                                        **_run_check_decoding(d0["records"], "cpu", "onnx")})
                state["checks"] += gate_o_checks(x, d0["records"], pool("O0"),
                                                 o0_draws[0]["records"] if o0_draws else {}, group)
            out["arms"].setdefault(role, {})[key] = state

    # ---- the verdict: the simplest passing arm ships, in the order A1, A1R, P
    ship_chain = {"A1": ("P-A1", "A1"), "A1R": ("P-A1R", "A1R"), "P": (None, None)}
    for arm in GATED_ARMS:
        states = out["arms"].get(arm, {})
        if not states:
            verdict["order"].append({"arm": arm, "result": "no run"})
            continue
        failed = []
        hard_failed = []
        partial_failed = []
        for _key, state in states.items():
            hard = [c["check"] for c in state["checks"] if c.get("verdict") in ("fail", "unavailable")]
            # a check that could not run is not a passed check; n/a marks a category the build lacks
            failed += state["partial"] + hard
            hard_failed += hard
            partial_failed += state["partial"]
        if args.protocol == 2 and arm == "P":
            # Protocol 2 section 2 item 8 makes every P-cpu gate row a row of P's verdict.
            cpu_states = out["arms"].get("P-cpu", {})
            if not cpu_states:
                partial_failed.append("P-cpu partial: no run")
            for state in cpu_states.values():
                hard_failed += [c["check"] for c in state["checks"] if c.get("verdict") in ("fail", "unavailable")]
                partial_failed += [f"P-cpu partial: {reason}" for reason in state["partial"]]
            failed = hard_failed + partial_failed
        product_form, _ = ship_chain[arm]
        chain_ok = True
        if product_form is not None:
            chain_checks = [c for state in out["arms"].get(product_form, {}).values()
                            for c in state["checks"] if c["check"].startswith("chain:")]
            # protocol 1 requires the chain evidence to exist; protocol 2 reads it only when
            # the chain arms are present, so an absent check cannot block the verdict
            chain_ok = all(c["verdict"] == "pass" for c in chain_checks)
            if args.protocol == 1:
                chain_ok = bool(chain_checks) and chain_ok
            chain_ok = chain_ok and all(not s["partial"] for s in out["arms"].get(product_form, {}).values())
        if args.protocol == 2 and arm == "P":
            result = ("fail" if hard_failed else "partial" if partial_failed
                      else "pass" if chain_ok else "blocked")
        else:
            result = "pass" if not failed and chain_ok else "fail" if failed else "blocked"
        verdict["order"].append({"arm": arm, "result": result,
                                 "product_form": product_form,
                                 "failed": failed or None,
                                 "chain": None if product_form is None else
                                 ("pass" if chain_ok else "fail")})
        if result == "pass":
            verdict["ship"] = product_form or arm
            break
    if verdict["ship"] is None:
        verdict["detail"].append("gate G: no arm ships")
    else:
        verdict["detail"].append(f"gate G: {verdict['ship']} ships "
                                 f"(the simplest passing arm; checked in order A1, A1R, P)")
    out["verdict"] = verdict

    # ---- window measures and gate F, reported per arm
    for role, by_group in out["arms"].items():
        for key, state in by_group.items():
            group = groups[key]
            draws = draws_of(role, group)
            for i, d in enumerate(draws):
                policy = d["headers"][0].get("policy") or {}
                detection = policy.get("detection", {})
                stats = arm_window_stats(
                    d["records"], group["cases"],
                    language_threshold=float(detection.get("language_threshold", 0.5)),
                    slice_probability=float(detection.get("slice_probability", 0.9)))
                entry = {"draw": i + 1, **stats}
                if role in ("P", "O1") and stats["language_mixed"]["flagged"]:
                    w = stats["language_mixed"]["precision"]
                    entry["gate_F"] = ("ships" if w["n"] >= GATE_F_MIN_FLAGS and (w["lo"] or 0) >= GATE_F_LOWER
                                       else "undetermined" if w["n"] < GATE_F_MIN_FLAGS else "does not ship")
                state.setdefault("windows", []).append(entry)
                # amendment 14/15, section 9: cost figures for the CPU and ONNX arms, reported not gated
                if role in CPU_ROLES or role in ("O0", "O1"):
                    state.setdefault("resources", []).append({"draw": i + 1, **arm_resources(d["records"])})

    if args.out:
        dump_json(Path(args.out), out)
    print_decision(out)
    bad = any(s.get("partial") for arm in out["arms"].values() for s in arm.values())
    if out["verdict"]["ship"] is None or bad:
        sys.exit(1)


def _rate_text(rate: dict) -> str:
    return f"{rate['k']}/{rate['n']}" + (f" ({rate['rate']:.3f})" if rate.get("rate") is not None else "")


def print_decision(out: dict) -> None:
    print("| arm | check | draw | verdict | detail |")
    print("|---|---|---|---|---|")
    for arm, by_group in out["arms"].items():
        for _key, state in by_group.items():
            for c in state.get("checks", []):
                detail = c.get("failed") or c.get("differing") or c.get("why") or ""
                if c.get("excluded"):
                    detail = (f"{detail} " if detail else "") + f"excluded {c['excluded']}"
                if not detail and isinstance(c.get("value"), float):
                    detail = f"{c['value']:.4f}"
                print(f"| {arm} | {c['check']} | {c.get('draw', '')} | {c['verdict']} | {detail} |")
            for reason in state.get("partial", []):
                print(f"| {arm} | partial | – | partial | {reason} |")
            for w in state.get("windows", []):
                if not w["windows"] and not w["dropped_tails"]:
                    print(f"| {arm} | windows | {w['draw']} | reported | no window records in this run file |")
                    continue
                cls = w["classes"]
                det = w["false_switches"]["detected"]
                lm = w["language_mixed"]
                print(f"| {arm} | windows: pure/mixed/thin/none | {w['draw']} | reported | "
                      f"{cls['pure']}/{cls['mixed']}/{cls['thin']}/{cls['none']} |")
                print(f"| {arm} | false switches detected/chosen (all, monolingual) | {w['draw']} | reported | "
                      f"{_rate_text(det['all'])}/{_rate_text(w['false_switches']['chosen']['all'])} "
                      f"{_rate_text(det['monolingual'])}/{_rate_text(w['false_switches']['chosen']['monolingual'])} |")
                print(f"| {arm} | held back / confirmed / dropped tails | {w['draw']} | reported | "
                      f"{w['held_back']} / {w['confirmed']} / {w['dropped_tails']} |")
                for cause in ("held_back", "below_threshold"):
                    iv = w["language_uncertain"][cause]
                    print(f"| {arm} | language_uncertain ({cause}) precision | {w['draw']} | reported | "
                          f"{_rate_text({'k': iv['k'], 'n': iv['n']})}"
                          + (f" lo={iv['lo']:.3f}" if iv["lo"] is not None else "") + " |")
                prec = lm["precision"]
                line = f"{lm['flagged']} flagged, precision {prec['k']}/{prec['n']}"
                if prec["lo"] is not None:
                    line += f" [{prec['lo']:.3f}, {prec['hi']:.3f}]"
                if lm["recall"] is not None:
                    line += f", recall {lm['recall']:.3f}"
                print(f"| {arm} | language_mixed precision (Wilson 95%) | {w['draw']} | "
                      f"{w.get('gate_F', 'reported')} | {line} |")
                if lm["on_monolingual_cases"]:
                    print(f"| {arm} | language_mixed flags on monolingual cases | {w['draw']} | reported | "
                          f"{', '.join(lm['on_monolingual_cases'])} |")
            for res in state.get("resources", []):
                print(f"| {arm} | resources: wall s/audio-h, cpu s/audio-h, peak RSS MiB | {res['draw']} | reported | "
                      f"{cell(res['wall_s_per_audio_h'], '.1f')} / {cell(res['cpu_s_per_audio_h'], '.1f')} "
                      f"/ {cell(res['peak_rss_mib'], '.0f')} |")
    for step in out["verdict"]["order"]:
        line = f"{step['arm']}: {step['result']}"
        if step.get("product_form"):
            line += f" (product form {step['product_form']}: {step['chain']})"
        if step.get("failed"):
            line += f" — {step['failed'][:3]}"
        print(line)
    for line in out["verdict"]["detail"]:
        print(line)


def cell(value, spec: str = ".3f") -> str:
    return "–" if value is None else format(value, spec)


def print_tables(summary: dict, categories: list[str]) -> None:
    print("| arm | category | ok/total | CER | passage CER | WER | wrong-lang share | switch err s (found) | repeats | hi-compr | noise chars | gap chars | ts faults |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for arm, body in summary["arms"].items():
        for category in [*categories, "all"]:
            agg = body["aggregates"][category]
            switch = agg["switch_error_s"]
            rate = agg["switch_found_rate"]
            print(
                f"| {arm} | {category} | {agg['n_ok']}/{agg['n_total']} | {cell(agg['cer']['mean'])} "
                f"| {cell(agg['passage_cer']['mean'])} | {cell(agg['wer']['mean'])} "
                f"| {cell(agg['wrong_language_share']['mean'])} | {cell(switch['mean'], '.2f')} (rate {cell(rate['mean'], '.2f')}) "
                f"| {cell(agg['repetitions']['sum'], '.0f')} | {cell(agg['high_compression_segments']['sum'], '.0f')} "
                f"| {cell(agg['noise_chars']['sum'], '.0f')} | {cell(agg['gap_chars']['sum'], '.0f')} "
                f"| {cell(agg['timestamp_faults']['sum'], '.0f')} |"
            )
    print()
    for arm, body in summary["arms"].items():
        paths = ", ".join(f"{path} x{count}" for path, count in sorted(body["decoding_paths"].items())) or "no case ok"
        failed = ("not applicable (no language labels)" if body["capture_check_failed"] is None
                  else ", ".join(body["capture_check_failed"]) or "none")
        print(f"{arm}: decoding path {paths}; capture check failed: {failed}")
    for pair in summary["pairs"]:
        print(f"\nPaired difference {pair['difference']} (mean over cases, bootstrap 95% interval; an interval with 0 is no change)")
        print("| category | n | CER | passage CER | WER | wrong-lang share |")
        print("|---|---|---|---|---|---|")
        for category in [*categories, "all"]:
            row = pair["by_category"][category]
            cells = []
            for name in ("cer", "passage_cer", "wer", "wrong_language_share"):
                d = row[name]
                cells.append("–" if d["mean"] is None else f"{d['mean']:+.3f} [{cell(d['lo'], '+.3f')}, {cell(d['hi'], '+.3f')}] n={d['n']}")
            print(f"| {category} | {row['cer']['n']} | " + " | ".join(cells) + " |")


# ----------------------------------------------------------------------------------------- command line


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="download FLEURS utterances and write case WAVs, truth and a manifest")
    build.add_argument("--recipes", required=True, help="recipes-dev.json or recipes-heldout.json")
    build.add_argument("--out", help="case directory (default: <root>/cases/<recipe name>)")
    build.add_argument("--root", default=str(DEFAULT_ROOT), help="download cache, extracted audio and cases")
    build.add_argument("--only", nargs="+", metavar="CASE_ID", help="build only these cases (the picks match a full build)")
    build.add_argument("--trim", action="store_true",
                       help="keep each utterance from its first to its last speech sample (Silero, zero padding), join "
                            "with no gap, and fail unless the product's speech filter leaves the joins uncut "
                            "(default out: <root>/cases/<recipe name>-trim)")
    build.set_defaults(handler=cmd_build)

    ascend = commands.add_parser("build-ascend", help="the ASCEND test split as cases (ascend.json; development only)")
    ascend.add_argument("--root", default="/tmp/speech-languages/ascend", help="download cache, extracted audio and cases")
    ascend.add_argument("--out", help="case directory (default: <root>/cases/ascend-test)")
    ascend.add_argument("--only", nargs="+", metavar="CASE_ID", help="build only these utterances")
    ascend.set_defaults(handler=cmd_build_ascend)

    keyed = commands.add_parser("build-keyed", help="keyed owner clips as cases; the clips and the cases stay outside the repo")
    keyed.add_argument("--clips", required=True,
                       help="directory of <name>.<audio ext> with <name>.key.txt: one line per sentence, "
                            "'<start s or m:ss> <Whisper language code> <what was said>'")
    keyed.add_argument("--out", required=True, help="case directory to write, outside the repository")
    keyed.set_defaults(handler=cmd_build_keyed)

    run = commands.add_parser("run", help="decode every case with one arm; one JSONL record per case")
    run.add_argument("--arm", required=True, help=f"one of {', '.join(ARMS)} (Oracle is the old name of OracleIsolated)")
    run.add_argument("--label", help="name for this run in the file and the score (default: the arm name); use it for repeats")
    run.add_argument("--cases", help="case directory from `build`")
    run.add_argument("--audio", help="one arbitrary audio file instead of --cases (no truth, so no Oracle arm)")
    run.add_argument("--out", required=True, help="JSONL file to write")
    run.add_argument("--device", required=True, choices=("cuda", "cpu"))
    run.add_argument("--model", default="large-v3")
    run.add_argument("--batch-size", type=int, help="override the policy's batched batch_size")
    run.add_argument("--chunk-seconds", type=int, metavar="N",
                     help="longest VAD chunk of the batched path, passed as its chunk_length (default: the library's 30)")
    run.add_argument("--switch-probability", type=float, metavar="T",
                     help=f"A1RH: a window with a new top-1 language keeps it only from this probability up (default {SWITCH_PROBABILITY}; "
                          "0 never overrides)")
    run.add_argument("--resume", action="store_true", help="append to --out, skipping cases it already holds")
    run.add_argument("--force-batched", action="store_true",
                     help="verification only: report the model as on CUDA, so a CPU run takes the CUDA batch size; never measure with it")
    run.add_argument("--force-sequential", action="store_true",
                     help="decode with the product's sequential path (WhisperModel.transcribe, policy options) even on CUDA; "
                          "records decoding=sequential. Not with OracleRouting, --chunk-seconds or --batch-size")
    run.add_argument("--only", nargs="+", metavar="CASE_ID", help="decode only these cases of the build")
    run.add_argument("--within", metavar="JSON",
                     help="decode only the cases whose every truth speech language is in this file's `languages`, "
                          "for example parakeet-languages.json")
    run.add_argument("--one-language", action="store_true", help="decode only the cases with one truth speech language")
    run.add_argument("--threads", type=int, metavar="N",
                     help="fixed CPU thread count (EVERMATTER_CPU_THREADS) for the CPU arms; recorded in the run header")
    run.set_defaults(handler=cmd_run)

    map_parser = commands.add_parser("map", help="the language map stand-in over a case directory; one JSONL per setting")
    map_parser.add_argument("--map", required=True, choices=("W", "EW", "E"),
                            help="W: Whisper screens and names; EW: ECAPA screens, Whisper names; E: ECAPA only")
    map_parser.add_argument("--setting", required=True, nargs="+", metavar="NAME",
                            help="settings from map-settings.json; several share the readings of one process")
    map_parser.add_argument("--cases", required=True, help="case directory from `build`, `build --trim`, "
                                                           "`build-ascend` or `build-keyed`")
    map_parser.add_argument("--device", required=True, choices=("cuda", "cpu"), help="where Whisper runs; ECAPA runs on CPU")
    map_parser.add_argument("--out", required=True,
                            help="JSONL to write; with several settings a template holding {setting} (also {map}, {device})")
    map_parser.add_argument("--model", default="large-v3")
    map_parser.add_argument("--threads", type=int, metavar="N",
                            help="CPU threads for Whisper on CPU (EVERMATTER_CPU_THREADS) and for ECAPA (torch)")
    map_parser.add_argument("--scored", action="store_true", help="only the cases a kill part scores (map-parts.json)")
    map_parser.add_argument("--only", nargs="+", metavar="CASE_ID", help="map only these cases of the build")
    map_parser.add_argument("--a0-peak", action="store_true",
                            help="after each case's map, run one A0 decode in the same process and record its GPU peak "
                                 "(part 4, GPU class)")
    map_parser.add_argument("--resume", action="store_true", help="append to the output files, skipping cases they hold")
    map_parser.set_defaults(handler=cmd_map)

    map_score_parser = commands.add_parser(
        "map-score", help="the language map's kill parts per device class, map and setting, with the non-gating reports")
    map_score_parser.add_argument("--cases", nargs="+", required=True,
                                  help="every case directory the runs mapped, as built and trimmed")
    map_score_parser.add_argument("--runs", nargs="+", required=True, help="`run.py map` JSONL files")
    map_score_parser.add_argument("--baseline", nargs="+", metavar="JSONL",
                                  help="part 4: the class's baseline `run.py run` files (A0 on CUDA, S0-cpu on CPU)")
    map_score_parser.add_argument("--out", required=True, help="map-summary.json to write")
    map_score_parser.set_defaults(handler=cmd_map_score)

    score = commands.add_parser("score", help="metrics per region, case and category; paired differences between arms")
    score.add_argument("--cases", required=True)
    score.add_argument("--runs", nargs="+", required=True, help="one JSONL per arm")
    score.add_argument("--out", required=True, help="summary JSON to write")
    score.add_argument("--pair", nargs="+", metavar="A:B", help="differences A minus B (default: every arm minus the first)")
    score.add_argument("--within", metavar="JSON",
                       help="score only the cases whose every truth speech language is in this file's `languages`")
    score.add_argument("--one-language", action="store_true", help="score only the cases with one truth speech language")
    score.set_defaults(handler=cmd_score)

    compare = commands.add_parser("compare", help="the chain check between two run files: differing case ids")
    compare.add_argument("first")
    compare.add_argument("second")
    compare.add_argument("--out", help="write the comparison JSON here too")
    compare.set_defaults(handler=cmd_compare)

    screen_report_parser = commands.add_parser(
        "screen-report",
        help="the language screen's tally: per config, how many cases the run detected as the wrong language; "
             "--out writes the zero-miss allow list the held-out generator takes")
    screen_report_parser.add_argument("--cases", required=True, help="case directory of the screen build")
    screen_report_parser.add_argument("--run", required=True, help="the A0 run JSONL over the screen build")
    screen_report_parser.add_argument("--out", help="write the zero-miss allow list (JSON list of configs) here")
    screen_report_parser.set_defaults(handler=cmd_screen_report)

    decide = commands.add_parser(
        "decide",
        help="the frozen held-out decision: every gated check of sections 5-9 and the amendments, per arm, "
             "with the verdict of 'the simplest passing arm ships'")
    decide.add_argument("--protocol", type=int, choices=(1, 2), default=1,
                        help="which protocol's gates apply: 1 = protocol-heldout.md (default), "
                             "2 = protocol-heldout-2.md, which protocol-heldout-3.md keeps (no gate O, mean-over-draws wall time, "
                             "noise-between on noise + gap characters, chain checks only when run)")
    decide.add_argument("--runs", nargs="+", required=True, help="every run JSONL of the decision run")
    decide.add_argument("--summary", nargs="+", metavar="JSON",
                        help="score summaries of the same builds; decide computes the same metrics when absent")
    decide.add_argument("--role", nargs="+", action="append", metavar="ROLE=LABEL",
                        help="a run label stands in for a protocol arm, for example --role P=P5")
    decide.add_argument("--expect-base", metavar="SHA", help="the base commit every base-code run must name")
    decide.add_argument("--expect-product", metavar="SHA", help="the commit under test every product run must name")
    decide.add_argument("--out", help="write the decision JSON here")
    decide.set_defaults(handler=cmd_decide)

    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
