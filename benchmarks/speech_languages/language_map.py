"""The language map stand-in of the step-1 probe: where each language is spoken, read before any text is decoded.

`run.py map` drives it. `map_case` takes the case audio, the product's speech pieces, the instruments, each a
`read(audio) -> [(language code, probability), ...]`, and the same-spoken groups, so tests stub the instruments
and no model loads.

The three maps (README, "Language map probe"):
    W   Whisper screens every unit; its probabilities pooled over units name the main language and every run.
    EW  ECAPA screens every unit and every boundary clip; Whisper names the main language from one clip of
        main-label speech and admits each run from one clip of the run.
    E   ECAPA does both, its labels mapped to Whisper's codes by `ecapa-labels.json`.

Two admission rules apply on top of the main floor and the heard floor. In EW, a run is admitted only when Whisper's language agrees
with one of the run's ECAPA labels. In every map, a run heard as one spoken language with the main language
(`same-spoken.json`) keeps the main language, and the main language of such a group is named from the naming clip
pooled with every run heard as a member of the group.

All positions are in samples of the 16 kHz case audio; records carry seconds.
"""

from __future__ import annotations

import dataclasses
import json
import math
import time
from collections import deque
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000

#: Each map's instruments: which one screens units and boundary clips, and which one names the main language and
#: the runs ("pooled" pools the screen's own probabilities). The spec defines exactly these three maps.
#: "agreement": a run is admitted only when the naming instrument's language agrees with one of the run's screen
#: labels. Only EW sets it: in W and E the naming pools the screen's own readings, so there is no second opinion.
MAPS = {
    "W": {"screen": "whisper", "naming": "pooled", "agreement": False},
    "EW": {"screen": "ecapa", "naming": "whisper", "agreement": True},
    "E": {"screen": "ecapa", "naming": "pooled", "agreement": False},
}

Spans = tuple[tuple[int, int], ...]  # pieces of file audio, in order; a unit or a clip is their concatenation
Dist = list[tuple[str, float]]  # language code and probability, most probable first
SpokenGroups = dict[str, dict]  # language code -> {"group": name, "languages": [codes]}, from same-spoken.json


@dataclasses.dataclass(frozen=True)
class Setting:
    name: str
    unit_min_seconds: float
    unit_max_seconds: float
    run_min_seconds: float
    main_floor: float
    heard_floor: float = 0.0  # a default, so the earlier settings keep their committed meaning without the key


@dataclasses.dataclass(frozen=True)
class Fixed:
    naming_clip_seconds: float
    boundary_shift_seconds: float
    quiet_frame_seconds: float
    quiet_radius_seconds: float
    top: int


def load_settings(path: Path, names: list[str]) -> tuple[Fixed, list[Setting]]:
    """The named settings of the committed grid; a name the grid lacks is refused, so nothing unlisted is scored."""
    grid = json.loads(path.read_text(encoding="utf-8"))
    unknown = [name for name in names if name not in grid["settings"]]
    if unknown:
        raise ValueError(f"{path.name} lists no setting {unknown}; it has {sorted(grid['settings'])}")
    return Fixed(**grid["fixed"]), [Setting(name, **grid["settings"][name]) for name in names]


def load_same_spoken(path: Path) -> SpokenGroups:
    """Each code of the same-spoken registry and its group. A code in two groups is refused, since it would join
    the two groups' languages, which no source joins; a group without a source is refused too."""
    registry = json.loads(path.read_text(encoding="utf-8"))
    groups: SpokenGroups = {}
    for name, group in registry["groups"].items():
        if not group.get("source"):
            raise ValueError(f"{path.name}: group {name} names no source")
        for code in group["languages"]:
            if code in groups:
                raise ValueError(f"{path.name}: {code} is in group {groups[code]['group']} and in group {name}")
            groups[code] = {"group": name, "languages": sorted(group["languages"])}
    return groups


def one_spoken_language(first: str, second: str, groups: SpokenGroups) -> bool:
    """True for one language, or for two members of one same-spoken group."""
    if first == second:
        return True
    return first in groups and second in groups and groups[first]["group"] == groups[second]["group"]


def samples(seconds: float) -> int:
    return int(round(seconds * SAMPLE_RATE))


def seconds(position: float) -> float:
    return round(position / SAMPLE_RATE, 3)


def speech_length(spans: Spans) -> int:
    return sum(end - start for start, end in spans)


# ------------------------------------------------------------------------------------------- units


def split_equal(spans: list[tuple[int, int]], parts: int) -> list[Spans]:
    """Cut the spans into `parts` pieces of equal speech time; a cut may fall inside a span or on its edge."""
    total = speech_length(tuple(spans))
    cuts = deque(round(k * total / parts) for k in range(1, parts))
    units, current, offset = [], [], 0
    for start, end in spans:
        position = start
        while cuts and cuts[0] < offset + (end - start):
            at = start + (cuts.popleft() - offset)
            if at > position:
                current.append((position, at))
            units.append(tuple(current))
            current, position = [], at
        if end > position:
            current.append((position, end))
        offset += end - start
    units.append(tuple(current))
    return units


def build_units(pieces: list[tuple[int, int]], unit_min: int, unit_max: int) -> list[Spans]:
    """Screening units from the speech pieces: neighbours merge until a unit holds `unit_min` of speech, a short
    remainder joins the unit before it, and a unit longer than `unit_max` splits into equal parts."""
    groups: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    for start, end in pieces:
        if end <= start:
            continue
        current.append((start, end))
        if speech_length(tuple(current)) >= unit_min:
            groups.append(current)
            current = []
    if current:
        if groups:
            groups[-1].extend(current)
        else:
            groups.append(current)
    units: list[Spans] = []
    for group in groups:
        units.extend(split_equal(group, max(1, math.ceil(speech_length(tuple(group)) / unit_max))))
    return units


def speech_slice(spans: Spans, low: int, high: int) -> Spans:
    """The file spans that hold speech offsets [low, high) of the spans laid end to end."""
    out, offset = [], 0
    for start, end in spans:
        first, last = max(low, offset), min(high, offset + end - start)
        if last > first:
            out.append((start + first - offset, start + last - offset))
        offset += end - start
    return tuple(out)


def speech_to_file(spans: Spans, offset: float) -> float:
    """The file position of a speech offset; an offset on the edge of two spans maps to the end of the first."""
    passed = 0
    for start, end in spans:
        if offset <= passed + end - start:
            return start + (offset - passed)
        passed += end - start
    return spans[-1][1]


def middle_clip(spans: Spans, length: int) -> Spans:
    """Up to `length` samples of speech from the middle of the spans' speech."""
    total = speech_length(spans)
    if total <= length:
        return spans
    low = (total - length) // 2
    return speech_slice(spans, low, low + length)


# ---------------------------------------------------------------------------------- main and runs


def pool(dists: list[Dist], weights: list[float]) -> Dist:
    """The weighted mean of several distributions, most probable first (ties by code, so the order is stable)."""
    total = sum(weights)
    acc: dict[str, float] = {}
    for dist, weight in zip(dists, weights, strict=True):
        for code, probability in dist:
            acc[code] = acc.get(code, 0.0) + probability * weight
    return sorted(((code, value / total) for code, value in acc.items()), key=lambda item: (-item[1], item[0]))


def main_label(labels: list[str], weights: list[float]) -> str:
    """The label with the most speech; on a tie, the one heard first."""
    totals: dict[str, float] = {}
    for label, weight in zip(labels, weights, strict=True):
        totals[label] = totals.get(label, 0.0) + weight
    return max(totals, key=lambda label: (totals[label], -labels.index(label)))


def candidate_runs(labels: list[str], weights: list[float], main: str, run_min: float) -> list[tuple[int, int]]:
    """Maximal stretches of consecutive units labelled other than `main` with at least `run_min` speech, as
    (first, last) unit indices. A shorter stretch stays with the main language."""
    runs, first = [], None
    for index, label in enumerate([*labels, main]):
        if label != main and first is None:
            first = index
        elif label == main and first is not None:
            if sum(weights[first:index]) >= run_min:
                runs.append((first, index - 1))
            first = None
    return runs


def admit(pooled: Dist, main_language: str, main_floor: float, heard_floor: float) -> bool:
    """A run joins the map when its pooled top language is not the main one, the main one is below the main floor,
    and the heard language reaches the heard floor (a close relative of the main language is often heard with
    middling confidence; a run of another language is usually heard with high confidence)."""
    main_probability = dict(pooled).get(main_language, 0.0)
    return pooled[0][0] != main_language and main_probability < main_floor and pooled[0][1] >= heard_floor


# --------------------------------------------------------------------------------------- boundary


def boundary_clips(left: Spans, right: Spans, clip: int, shift: int) -> tuple[Spans, int, list[tuple[int, int]]]:
    """The clips that straddle the join of two touching units: length `clip`, starts every `shift` from ending at
    the join to starting at it, kept inside the two units. Returns the joined spans, the join's speech offset and
    each clip as speech offsets."""
    spans = left + right
    total, join = speech_length(spans), speech_length(left)
    length = min(clip, total)
    starts = []
    for k in range(clip // shift + 1):
        start = min(max(join - clip + k * shift, 0), total - length)
        if start not in starts:
            starts.append(start)
    return spans, join, [(start, start + length) for start in starts]


def place_boundary(sides: list[bool], centres: list[float], shift: int, total: int) -> float:
    """The speech offset between the last clip on the left side and the first clip on the right side.

    `sides[k]` is True when clip k reads as the right-hand unit's side. With no clip on the right side the
    boundary goes half a shift past the last clip; with every clip on it, half a shift before the first.
    """
    for k, right in enumerate(sides):
        if right:
            point = centres[k] - shift / 2
            break
    else:
        point = centres[-1] + shift / 2
    return min(max(point, 0.0), float(total))


def quietest_point(audio: np.ndarray, spans: Spans, point: float, frame: int, radius: int) -> float:
    """The centre of the quietest `frame` of speech within `radius` of `point` (speech offsets); ties go nearest."""
    total = speech_length(spans)
    best = None
    start = point - radius
    while start + frame <= point + radius + 1e-9:
        low, high = int(round(start)), int(round(start)) + frame
        if low >= 0 and high <= total:
            piece = np.concatenate([audio[a:b] for a, b in speech_slice(spans, low, high)])
            energy = float(np.mean(piece.astype(np.float64) ** 2)) if len(piece) else 0.0
            centre = low + frame / 2
            key = (energy, abs(centre - point))
            if best is None or key < best[0]:
                best = (key, centre)
        start += frame
    return point if best is None else best[1]


# ----------------------------------------------------------------------------------- one case


class Readings:
    """Every instrument reading of one case, made once and shared by every setting that asks for the same audio.

    Each setting is charged the measured seconds of every reading it uses, as if it had run alone.
    """

    def __init__(self, audio: np.ndarray, instruments: dict):
        self.audio, self.instruments = audio, instruments
        self.cache: dict[tuple[str, Spans], tuple[Dist, float]] = {}
        self.spent = 0.0  # seconds inside instruments so far

    def read(self, instrument: str, spans: Spans) -> tuple[Dist, float]:
        key = (instrument, spans)
        if key not in self.cache:
            clip = np.concatenate([self.audio[start:end] for start, end in spans]).astype(np.float32)
            started = time.perf_counter()
            dist = self.instruments[instrument].read(clip)
            elapsed = time.perf_counter() - started
            self.spent += elapsed
            self.cache[key] = (sorted(dist, key=lambda item: (-item[1], item[0])), elapsed)
        return self.cache[key]


class Charges:
    """One setting's use of the readings: per phase, the distinct readings and their seconds."""

    def __init__(self, readings: Readings):
        self.readings = readings
        self.phase_of: dict[tuple[str, Spans], str] = {}

    def read(self, phase: str, instrument: str, spans: Spans) -> Dist:
        dist, _ = self.readings.read(instrument, spans)
        self.phase_of.setdefault((instrument, spans), phase)
        return dist

    def totals(self) -> tuple[dict[str, int], dict[str, float]]:
        passes = {"screen": 0, "naming": 0, "boundary": 0}
        wall = {"screen": 0.0, "naming": 0.0, "boundary": 0.0}
        for key, phase in self.phase_of.items():
            passes[phase] += 1
            wall[phase] += self.readings.cache[key][1]
        return passes, wall


def top(dist: Dist, count: int) -> list[list]:
    return [[code, round(float(probability), 5)] for code, probability in dist[:count]]


def map_one(kind: str, setting: Setting, fixed: Fixed, audio: np.ndarray, pieces: list[tuple[int, int]],
            readings: Readings, same_spoken: SpokenGroups) -> dict:
    """One setting's map of one case: units, main language, runs, boundaries and the labelled timeline."""
    roles = MAPS[kind]
    charges = Charges(readings)
    spent_before, started = readings.spent, time.perf_counter()
    duration = len(audio)
    units = build_units(pieces, samples(setting.unit_min_seconds), samples(setting.unit_max_seconds))
    record: dict = {"units": [], "main_label": None, "main_language": None, "main_spoken_group": None,
                    "main_naming": None, "runs": [], "boundaries": [], "timeline": [], "languages": []}
    if not units:
        return {**record, **_totals(charges, started, spent_before)}

    dists = [charges.read("screen", roles["screen"], unit) for unit in units]
    labels = [dist[0][0] for dist in dists]
    weights = [speech_length(unit) / SAMPLE_RATE for unit in units]
    main = main_label(labels, weights)
    main_units = [unit for unit, label in zip(units, labels, strict=True) if label == main]
    if roles["naming"] == "pooled":
        main_weights = [w for w, label in zip(weights, labels, strict=True) if label == main]
        clip_named = pool([d for d, label in zip(dists, labels, strict=True) if label == main], main_weights)
        naming_clip, clip_weight = None, sum(main_weights)
    else:
        naming_clip = middle_clip(tuple(span for unit in main_units for span in unit), samples(fixed.naming_clip_seconds))
        clip_named = charges.read("naming", roles["naming"], naming_clip)
        clip_weight = speech_length(naming_clip) / SAMPLE_RATE

    heard_runs = []  # (first, last, clip, pooled): read before the main language is named, since naming uses them
    for first, last in candidate_runs(labels, weights, main, setting.run_min_seconds):
        if roles["naming"] == "pooled":
            pooled = pool(dists[first : last + 1], weights[first : last + 1])
            clip = None
        else:
            clip = middle_clip(tuple(span for unit in units[first : last + 1] for span in unit),
                               samples(fixed.naming_clip_seconds))
            pooled = charges.read("naming", roles["naming"], clip)
        heard_runs.append((first, last, clip, pooled))

    # One naming clip cannot tell a same-spoken group's members apart (a Hindustani recording read 30 s at a time
    # leans either way), so the main language's group is named from every reading the map already holds of it:
    # the naming clip plus each run heard as a member of the group. A language without a group keeps the clip's name.
    group = same_spoken.get(clip_named[0][0])
    siblings = [(pooled, sum(weights[first : last + 1])) for first, last, _, pooled in heard_runs
                if group and pooled[0][0] in group["languages"]]
    named = (pool([clip_named, *(p for p, _ in siblings)], [clip_weight, *(w for _, w in siblings)])
             if siblings else clip_named)
    main_language = named[0][0]

    language = [main_language] * len(units)
    runs = []
    for first, last, clip, pooled in heard_runs:
        heard, run_labels = pooled[0][0], sorted(set(labels[first : last + 1]))
        # The screen's labels are already Whisper codes (ecapa-labels.json); a label of the heard language's
        # same-spoken group agrees too, since ECAPA cannot tell the group's members apart either.
        agrees = (any(one_spoken_language(heard, label, same_spoken) for label in run_labels)
                  if roles["agreement"] else None)
        same_as_main = heard != main_language and one_spoken_language(heard, main_language, same_spoken)
        admitted = admit(pooled, main_language, setting.main_floor, setting.heard_floor) and agrees is not False and not same_as_main
        if admitted:
            language[first : last + 1] = [heard] * (last - first + 1)
        runs.append({"units": [first, last], "start": seconds(units[first][0][0]), "end": seconds(units[last][-1][1]),
                     "speech_seconds": round(sum(weights[first : last + 1]), 3),
                     "labels": run_labels, "pooled": top(pooled, fixed.top),
                     "main_probability": round(dict(pooled).get(main_language, 0.0), 5),
                     "screen_agrees": agrees, "same_spoken_as_main": same_as_main, "admitted": admitted,
                     "language": heard if admitted else main_language,
                     "clip": None if clip is None else [[seconds(a), seconds(b)] for a, b in clip]})

    cuts = []  # (file position, index of the unit after it)
    for index in range(len(units) - 1):
        if language[index] == language[index + 1]:
            continue
        left, right = units[index], units[index + 1]
        if right[0][0] > left[-1][1]:  # the speech filter put a pause here: the boundary is its middle
            at = (left[-1][1] + right[0][0]) / 2
            record["boundaries"].append({"at": seconds(at), "pause": True, "clips": []})
        else:
            spans, join, clips = boundary_clips(left, right, samples(setting.unit_min_seconds),
                                                samples(fixed.boundary_shift_seconds))
            right_is_main = language[index + 1] == main_language
            sides, reads = [], []
            for low, high in clips:
                label = charges.read("boundary", roles["screen"], speech_slice(spans, low, high))[0][0]
                sides.append((label == main) == right_is_main)
                reads.append({"start": seconds(speech_to_file(spans, low)), "end": seconds(speech_to_file(spans, high)),
                              "label": label})
            placed = place_boundary(sides, [(low + high) / 2 for low, high in clips],
                                    samples(fixed.boundary_shift_seconds), speech_length(spans))
            snapped = quietest_point(audio, spans, placed, samples(fixed.quiet_frame_seconds),
                                     samples(fixed.quiet_radius_seconds))
            at = speech_to_file(spans, snapped)
            record["boundaries"].append({"at": seconds(at), "pause": False, "join": seconds(speech_to_file(spans, join)),
                                         "placed": seconds(speech_to_file(spans, placed)), "clips": reads})
        if cuts and at < cuts[-1][0]:  # both boundaries of a one-unit run fell inside it, crossed: it holds no speech
            at = cuts[-1][0]
            record["boundaries"][-1]["squeezed"] = True
        cuts.append((at, index + 1))

    cut_before = {after: at for at, after in cuts}
    for run in runs:  # an admitted run's extent runs from the boundary before it to the boundary after it
        if run["admitted"]:
            first, last = run["units"]
            run["start"] = seconds(cut_before.get(first, 0.0))
            run["end"] = seconds(cut_before.get(last + 1, float(duration)))
    edges = [0.0, *[at for at, _ in cuts], float(duration)]
    owners = [0, *[after for _, after in cuts]]
    timeline: list[dict] = []
    for k, owner in enumerate(owners):
        if edges[k + 1] <= edges[k]:
            continue
        if timeline and timeline[-1]["language"] == language[owner]:
            timeline[-1]["end"] = seconds(edges[k + 1])
        else:
            timeline.append({"start": seconds(edges[k]), "end": seconds(edges[k + 1]), "language": language[owner]})

    record.update(
        units=[{"start": seconds(unit[0][0]), "end": seconds(unit[-1][1]), "speech_seconds": round(weight, 3),
                "label": label, "top": top(dist, fixed.top)}
               for unit, weight, label, dist in zip(units, weights, labels, dists, strict=True)],
        main_label=main, main_language=main_language, main_spoken_group=same_spoken.get(main_language),
        main_naming={"by": roles["naming"], "top": top(named, fixed.top), "clip_top": top(clip_named, fixed.top),
                     "group_runs": [[seconds(units[first][0][0]), seconds(units[last][-1][1])]
                                    for first, last, _, pooled in heard_runs
                                    if group and pooled[0][0] in group["languages"]],
                     "clip": None if naming_clip is None else [[seconds(a), seconds(b)] for a, b in naming_clip]},
        runs=runs, timeline=timeline, languages=sorted({segment["language"] for segment in timeline}),
    )
    return {**record, **_totals(charges, started, spent_before)}


def _totals(charges: Charges, started: float, spent_before: float) -> dict:
    """The setting's passes and seconds; `map` is its own logic: everything outside the instruments."""
    passes, wall = charges.totals()
    wall["map"] = time.perf_counter() - started - (charges.readings.spent - spent_before)
    return {"passes": passes, "wall": {key: round(value, 4) for key, value in wall.items()}}


def map_case(kind: str, settings: list[Setting], fixed: Fixed, audio: np.ndarray, pieces: list[tuple[int, int]],
             instruments: dict, same_spoken: SpokenGroups) -> tuple[dict[str, dict], dict]:
    """Every setting's map of one case, sharing readings. Also what the case cost the process as a whole."""
    readings = Readings(audio, instruments)
    maps = {setting.name: map_one(kind, setting, fixed, audio, pieces, readings, same_spoken) for setting in settings}
    shared = {"readings": len(readings.cache), "instrument_seconds": round(readings.spent, 4)}
    return maps, shared


# ----------------------------------------------------------------------------------- instruments


class WhisperInstrument:
    """Whisper's language detection on one clip, through the public `WhisperModel.detect_language(audio=...)`.

    The model is the product's own, loaded once by the run; a clip is at most 30 s, so one window reads it all.
    """

    def __init__(self, model):
        self.model = model

    def read(self, audio: np.ndarray) -> Dist:
        _, _, probabilities = self.model.detect_language(audio=audio)
        return [(code, float(probability)) for code, probability in probabilities]


class EcapaInstrument:
    """The VoxLingua107 ECAPA classifier through speechbrain, on CPU threads, pinned by revision.

    Its labels ("iw: Hebrew") become codes, mapped to Whisper's codes by the label registry; two labels that map
    to one code add up.
    """

    def __init__(self, source: str, revision: str, to_whisper: dict, threads: int | None):
        import torch
        from speechbrain.inference.classifiers import EncoderClassifier
        from speechbrain.utils.fetching import FetchConfig

        if threads is not None:
            torch.set_num_threads(threads)
        self.torch = torch
        started = time.perf_counter()
        # No savedir: the files stay in the Hugging Face cache, which the CI job already keeps between runs.
        self.model = EncoderClassifier.from_hparams(
            source=source, fetch_config=FetchConfig(revision=revision), run_opts={"device": "cpu"},
        )
        self.load_seconds = time.perf_counter() - started
        encoder = self.model.hparams.label_encoder
        self.codes = [to_whisper.get(code, code)
                      for code in (encoder.ind2lab[index].split(":")[0].strip() for index in range(len(encoder)))]

    def read(self, audio: np.ndarray) -> Dist:
        with self.torch.no_grad():
            out_prob, _, _, _ = self.model.classify_batch(self.torch.from_numpy(audio).unsqueeze(0))
            probabilities = self.torch.softmax(out_prob[0], dim=-1).tolist()
        acc: dict[str, float] = {}
        for code, probability in zip(self.codes, probabilities, strict=True):
            acc[code] = acc.get(code, 0.0) + probability
        return list(acc.items())
