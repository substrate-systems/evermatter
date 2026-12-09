"""What the speech engine decided for one recording.

A backend fills one `AsrFacts` as it transcribes; the extraction layer adds where
the language came from. The job runtime carries it as a plain mapping, and the
sidecar records it, so a wrong-language transcript can be diagnosed from the page.

When the engine detects the language per window, each segment carries the language
it was decoded in; `derive_language_facts` turns those tags into the recording's
`languages` shares, dominant `language`, `language_spans` and `flags` — one rule
for every engine, and for a multitrack recording's merged segment list.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass

#: How a transcript's language was chosen. The precedence among them lives in `extract`.
LANGUAGE_REQUESTED = "requested"
LANGUAGE_CONFIGURED = "configured"
LANGUAGE_DETECTED = "detected"
LANGUAGE_SOURCES = frozenset({LANGUAGE_REQUESTED, LANGUAGE_CONFIGURED, LANGUAGE_DETECTED})

#: Whether the engine read one language for the whole file or detected the language per window.
LANGUAGE_MODE_SINGLE = "single"
LANGUAGE_MODE_MULTILINGUAL = "multilingual"
LANGUAGE_MODES = frozenset({LANGUAGE_MODE_SINGLE, LANGUAGE_MODE_MULTILINGUAL})

#: How the engine walked through the audio: windows decoded together on a GPU, or one after another.
DECODING_BATCHED = "batched"
DECODING_SEQUENTIAL = "sequential"
DECODING_PATHS = frozenset({DECODING_BATCHED, DECODING_SEQUENTIAL})

#: The speech engine families, as a sidecar's `extracted_by` and a recorded language check name them.
#: A closed set: one entry per backend this code implements, not a vocabulary a deployment edits.
ENGINE_FASTER_WHISPER = "faster-whisper"
ENGINE_ONNX = "onnx-asr"
ENGINE_MLX = "mlx-whisper"
ENGINE_FAMILIES = (ENGINE_FASTER_WHISPER, ENGINE_ONNX, ENGINE_MLX)

#: The reasons a decoded passage is flagged for a reader's doubt.
FLAG_REPETITION = "repetition"
FLAG_LANGUAGE_UNCERTAIN = "language_uncertain"
FLAG_LANGUAGE_MIXED = "language_mixed"
FLAG_TEXT_DROPPED = "text_dropped"
FLAG_REASONS = frozenset({FLAG_REPETITION, FLAG_LANGUAGE_UNCERTAIN, FLAG_LANGUAGE_MIXED, FLAG_TEXT_DROPPED})


@dataclass
class AsrFacts:
    language: str | None = None
    #: Only a detection has a probability; a language that was asked for has none.
    language_probability: float | None = None
    language_source: str | None = None
    #: The language the caller pinned, kept so a later run on the same recording reuses it.
    language_requested: str | None = None
    #: The mode the engine ran in. In `multilingual` mode `language` is the engine's report for the file.
    language_mode: str | None = None
    #: The mode a request declared; only a request writes this pin on the sidecar.
    language_mode_requested: str | None = None
    #: Each detected language's share of the decoded speech seconds; the shares sum to 1.
    languages: dict[str, float] | None = None
    #: Merged time spans per language, in recording order: [{language, start, end}].
    language_spans: list[dict] | None = None
    #: True when `language_spans` was cut at the policy's span limit.
    language_spans_truncated: bool | None = None
    #: Spans a reader should doubt: [{reason, start, end}]; reasons in `FLAG_REASONS`.
    flags: list[dict] | None = None
    #: True when `flags` was cut at the policy's bound.
    flags_truncated: bool | None = None
    #: Absolute decoded seconds per language; `languages` is this mapping normalised.
    language_seconds: dict[str, float] | None = None
    #: The sum of top detection probability times duration per language, for a weighted mean.
    language_probability_seconds: dict[str, float] | None = None
    #: The detection and flag thresholds the engine ran under, as flat policy data.
    thresholds: dict | None = None
    #: The decoding path the backend ran; None when the backend does not say.
    decoding: str | None = None
    #: Seconds of audio that held speech, after the engine removed silence.
    speech_seconds: float | None = None
    duration_seconds: float | None = None
    #: The revision of the decoding policy the engine ran with.
    policy: str | None = None
    #: The revision of the track policy (dominance margin and published track fields) that a multitrack recording ran under.
    tracks_policy: str | None = None
    #: The declared tracks that the file does not have, each with the reason; the recording was read without them.
    tracks_skipped: str | None = None

    @property
    def reported(self) -> bool:
        """False when the backend reported nothing, so the sidecar records nothing."""
        return any(
            value is not None
            for value in (self.language, self.speech_seconds, self.duration_seconds, self.policy)
        )

    def as_payload(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_payload(cls, value: object) -> AsrFacts:
        """Rebuild facts from a job result; a value of the wrong type is a corrupt result.

        Fields a newer writer added are ignored: a job result is read, never probed,
        so an unknown key is data for someone else, not corruption.
        """
        if not isinstance(value, dict):
            raise ValueError("ASR facts must be a mapping of the known fields")
        value = {key: item for key, item in value.items() if key in cls.__dataclass_fields__}
        texts = (
            "language", "language_source", "language_requested", "language_mode",
            "language_mode_requested", "decoding", "policy", "tracks_policy", "tracks_skipped",
        )
        numbers = ("language_probability", "speech_seconds", "duration_seconds")
        for key in texts:
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"ASR fact {key!r} must be text")
        for key in numbers:
            item = value.get(key)
            if item is not None and (isinstance(item, bool) or not isinstance(item, int | float)):
                raise ValueError(f"ASR fact {key!r} must be a number")
        for key in ("languages", "language_seconds", "language_probability_seconds"):
            item = value.get(key)
            if item is not None and (
                not isinstance(item, dict)
                or any(not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int | float) for k, v in item.items())
            ):
                raise ValueError(f"ASR fact {key!r} must be a mapping of codes to numbers")
        for key in ("language_spans", "flags"):
            item = value.get(key)
            if item is not None and (not isinstance(item, list) or any(not isinstance(span, dict) for span in item)):
                raise ValueError(f"ASR fact {key!r} must be a list of spans")
        for key in ("language_spans_truncated", "flags_truncated"):
            if value.get(key) is not None and not isinstance(value[key], bool):
                raise ValueError(f"ASR fact {key!r} must be true or absent")
        if value.get("thresholds") is not None and not isinstance(value["thresholds"], dict):
            raise ValueError("ASR fact 'thresholds' must be a mapping")
        if value.get("language_source") not in (None, *LANGUAGE_SOURCES):
            raise ValueError("ASR fact 'language_source' is not a known source")
        if value.get("language_mode") not in (None, *LANGUAGE_MODES):
            raise ValueError("ASR fact 'language_mode' is not a known mode")
        if value.get("language_mode_requested") not in (None, *LANGUAGE_MODES):
            raise ValueError("ASR fact 'language_mode_requested' is not a known mode")
        if value.get("decoding") not in (None, *DECODING_PATHS):
            raise ValueError("ASR fact 'decoding' is not a known decoding path")
        return cls(**value)


def vad_groups(
    intervals: Sequence[tuple[float, float]], min_seconds: float
) -> list[list[tuple[float, float]]]:
    """A window's consecutive voice-activity chunks grouped into at least `min_seconds` of speech.

    A chunk joins the open group until that group reaches the minimum, then the next chunk opens
    the next one. A short last group merges into the group before it; when the whole window is
    short, its one group stays short.
    """
    groups: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    speech = 0.0
    for start, end in intervals:
        if end <= start:
            continue
        current.append((float(start), float(end)))
        speech += float(end) - float(start)
        if speech >= min_seconds:
            groups.append(current)
            current, speech = [], 0.0
    if current:
        if groups:
            groups[-1].extend(current)
        else:
            groups.append(current)
    return groups


def switch_choice(
    top: str,
    probability: float,
    before: str | None,
    following: str | None,
    threshold: float,
    *,
    before_probability: float | None = None,
    hold_min: float = 0.0,
    hold_top: float = 0.0,
    last_probability: float | None = None,
) -> str:
    """The language a window decodes in under the switch rule.

    A window keeps its own top-1 language unless that is a weak change from `before`
    (below `threshold`) and `following`, the next window's top-1, returns to `before`:
    an isolated flip. `following` is None in the recording's last window, where no next
    window can confirm the change, so only a change at `last_probability` is taken.
    A `before` that the window scores under `hold_min` is not held, but only when the top-1
    reaches `hold_top`: when neither language is confident the window keeps `before`.
    A threshold of 0 disables the rule.
    """
    if before is None or top == before or threshold <= 0.0 or probability >= threshold:
        return top
    if before_probability is not None and before_probability < hold_min and probability >= hold_top:
        return top
    if following is None:
        return before if last_probability is not None and probability < last_probability else top
    return before if following == before else top


def choose_window_languages(
    detected: Sequence[tuple[str | None, float, Mapping[str, float] | None]],
    threshold: float,
    before: str | None,
    *,
    hold_min: float = 0.0,
    hold_top: float = 0.0,
    last_probability: float | None = None,
) -> list[str | None]:
    """The language the switch rule picks for each of a recording's windows, in order.

    `detected` holds each window's top-1 language, probability and full probability mapping;
    `before` is the language the first window compares with. Every window looks ahead to the
    next one. A window with no detection keeps `before`.
    """
    chosen: list[str | None] = []
    for position, (top, probability, probabilities) in enumerate(detected):
        following = detected[position + 1][0] if position + 1 < len(detected) else None
        before_probability = probabilities.get(before, 0.0) if probabilities is not None else None
        language = before if top is None else switch_choice(
            top,
            probability,
            before,
            following,
            threshold,
            before_probability=before_probability,
            hold_min=hold_min,
            hold_top=hold_top,
            last_probability=last_probability,
        )
        chosen.append(language)
        before = language
    return chosen


def other_languages_heard(
    windows: Sequence[Mapping],
    recorded: str | None,
    threshold: float,
    *,
    hold_min: float = 0.0,
    hold_top: float = 0.0,
    last_probability: float | None = None,
) -> dict[str, float]:
    """The speech seconds of each language other than the transcript's own, as a language check counts them.

    A window holds `language`, `probability`, `speech_seconds` and, for a recording read by track, `track`.
    The transcript's own language is the recorded one. With none recorded, it is the language that the
    one-language rule forced, which is where the old default detected: the top-1 language of the first
    window of speech of each track, so a recording that the old decode wrote wholly in that language is
    kept and one whose later speech is another language is not. Each track's windows run the switch
    rule in order from that language, and the seconds of every track count.
    """
    by_track: dict[object, list[Mapping]] = {}
    for window in windows:
        by_track.setdefault(window.get("track"), []).append(window)
    heard: dict[str, float] = {}
    for track_windows in by_track.values():
        # A window the engine detected nothing in decides nothing, so the first detected one is the reference.
        own = recorded or next((window["language"] for window in track_windows if window.get("language")), None)
        chosen = choose_window_languages(
            [
                (window.get("language"), float(window.get("probability") or 0.0), window.get("probabilities"))
                for window in track_windows
            ],
            threshold,
            own,
            hold_min=hold_min,
            hold_top=hold_top,
            last_probability=last_probability,
        )
        for window, language in zip(track_windows, chosen, strict=True):
            if language and language != own:
                heard[language] = heard.get(language, 0.0) + float(window.get("speech_seconds") or 0.0)
    return heard


#: The detection values that a language check reads. A recorded check holds while these stay as they were,
#: so an edit to another detection value (span or flag limits, tail settings) reopens no recorded check.
CHECK_SETTING_KEYS = (
    "check_min_seconds",
    "switch_probability",
    "hold_min_probability",
    "hold_min_top_probability",
    "last_window_probability",
)


def check_settings(detection: Mapping, **cuts: object) -> dict:
    """What a language check ran under: the detection values it reads, and the speech cuts it read the windows with."""
    return {**{key: detection[key] for key in CHECK_SETTING_KEYS if key in detection}, **cuts}


def _tag(segment: object, name: str) -> object:
    """A per-segment value the engine attached; None when it says nothing."""
    return getattr(segment, name, None)


def _blank_text(segment: object) -> bool:
    """Whether the segment carries text and it is blank; a missing text attribute says nothing."""
    text = _tag(segment, "text")
    return isinstance(text, str) and not text.strip()


@dataclass
class _Window:
    """One decoding window's detection, gathered from the segments it produced."""

    probability: float | None
    slices: object
    start: float
    end: float
    held_back: bool = False
    redecoded: bool = False
    loops: bool = False  # the decoder's whole-window loop check held for the decode it kept
    repetition: bool = False  # a segment of the window already carries a `repetition` flag


def language_spans(
    entries: Sequence[tuple[float, float, str | None]],
    *,
    min_seconds: float = 0.0,
    limit: int | None = None,
) -> tuple[list[dict], bool]:
    """Merged time spans per language, in recording order.

    A run of segments in one language forms one span. A span shorter than
    `min_seconds` merges into its neighbour — the previous one, or the next when it
    is first — which may reunite two runs of one language around it. The list is
    cut at `limit`; the second return says whether it was.
    """
    spans: list[dict] = []
    for start, end, language in entries:
        if language is None:
            continue
        if spans and spans[-1]["language"] == language:
            spans[-1]["end"] = max(spans[-1]["end"], end)
        else:
            spans.append({"language": language, "start": start, "end": end})

    def coalesce() -> None:
        merged = [spans[0]]
        for span in spans[1:]:
            if span["language"] == merged[-1]["language"]:
                merged[-1]["end"] = max(merged[-1]["end"], span["end"])
            else:
                merged.append(span)
        spans[:] = merged

    while spans and len(spans) > 1:
        short = next((i for i, s in enumerate(spans) if s["end"] - s["start"] < min_seconds), None)
        if short is None:
            break
        if short == 0:
            spans[1]["start"] = spans[0]["start"]
        else:
            spans[short - 1]["end"] = spans[short]["end"]
        del spans[short]
        coalesce()
    truncated = limit is not None and len(spans) > limit
    return spans[:limit], truncated


def language_flags(
    segments: Iterable[object],
    entries: Sequence[tuple[float, float, str | None]],
    policy: Mapping,
) -> tuple[list[dict], bool]:
    """The passages a reader should doubt, in recording order: `[{reason, start, end}]`.

    `repetition` marks a segment over the decoder's compression threshold, and a
    window whose kept decode loops by the decoder's whole-window rule;
    `language_uncertain` marks a window whose top detection was below the language
    threshold, and a window the switch rule held back — its top detection differed
    from the language it decoded in (its span is the extent of that window's
    segments); `language_mixed` marks a window whose slices detected different
    languages, each at least at the slice probability; `text_dropped` marks a span whose
    decode kept looping, so the transcript holds no text there. None of them changes the text.
    """
    compression = policy.get("compression_ratio_threshold")
    language_threshold = policy.get("language_threshold")
    slice_probability = policy.get("slice_probability")
    flags: list[dict] = []
    windows: dict[object, _Window] = {}
    for segment, (start, end, _language) in zip(segments, entries, strict=True):
        blank = _blank_text(segment)
        if _tag(segment, "text_dropped"):
            flags.append({"reason": FLAG_TEXT_DROPPED, "start": start, "end": end})
        if compression is not None and not blank:
            ratio = _tag(segment, "compression_ratio")
            if isinstance(ratio, int | float) and ratio > compression:
                flags.append({"reason": FLAG_REPETITION, "start": start, "end": end})
                repeated = True
            else:
                repeated = False
        else:
            repeated = False
        window_id = _tag(segment, "window")
        if window_id is None or blank:
            continue
        probability = _tag(segment, "language_probability")
        slices = _tag(segment, "window_slices")
        # The switch rule held the window back when its top-1 detection was not the
        # language it decoded in; both tags are absent when no rule ran. A held window
        # whose wrong-language decode repeated was decoded again in its own top-1: the
        # tags match once more, and the `window_redecoded` tag keeps the doubt.
        detected = _tag(segment, "detected_language")
        chosen = _tag(segment, "language")
        held_back = detected is not None and chosen is not None and detected != chosen
        redecoded = bool(_tag(segment, "window_redecoded"))
        loops = bool(_tag(segment, "window_loops"))
        window = windows.get(window_id)
        if window is None:
            windows[window_id] = _Window(probability, slices, start, end, held_back, redecoded, loops, repeated)
        else:
            window.end = end
            window.held_back = window.held_back or held_back
            window.redecoded = window.redecoded or redecoded
            window.loops = window.loops or loops
            window.repetition = window.repetition or repeated
            if probability is not None:
                window.probability = probability
            if slices is not None:
                window.slices = slices
    for window in windows.values():
        span = {"start": window.start, "end": window.end}
        # One line repeated over short segments loops by the decoder's joined-text rule while no single segment does.
        if window.loops and not window.repetition:
            flags.append({"reason": FLAG_REPETITION, **span})
        if window.held_back or window.redecoded or (
            language_threshold is not None and window.probability is not None and window.probability < language_threshold
        ):
            flags.append({"reason": FLAG_LANGUAGE_UNCERTAIN, **span})
        if slice_probability is not None and window.slices:
            heard = {code for code, prob in window.slices if prob is not None and prob >= slice_probability}
            if len(heard) > 1:
                flags.append({"reason": FLAG_LANGUAGE_MIXED, **span})
    flags.sort(key=lambda flag: flag["start"])
    limit = policy.get("flag_limit")
    truncated = limit is not None and len(flags) > limit
    return flags[:limit], truncated


def derive_language_facts(report: AsrFacts, segments: Sequence[object]) -> None:
    """Fill `report`'s language maps, spans and flags from the segments' own tags.

    A segment carries `language` (the code it was decoded in), `language_probability`
    (its window's top detection probability), `compression_ratio`, `window` (an id
    shared by one window's segments) and `window_slices` (the window's per-slice
    top languages). Segments with no tag fall back to the engine's file-level
    `report.language`. No decoded speech records no language.
    """
    policy = report.thresholds or {}
    entries = []
    for segment in segments:
        language = _tag(segment, "language") or report.language
        if _blank_text(segment):
            language = None
        entries.append(
            (
                float(_tag(segment, "start") or 0.0),
                float(_tag(segment, "end") or 0.0),
                language,
            )
        )
    seconds: dict[str, float] = {}
    mass: dict[str, float] = {}
    for segment, (start, end, language) in zip(segments, entries, strict=True):
        if language is None:
            continue
        duration = max(end - start, 0.0)
        seconds[language] = seconds.get(language, 0.0) + duration
        probability = _tag(segment, "language_probability")
        if probability is None:
            probability = report.language_probability  # one detection for the file counts for its every segment
        if isinstance(probability, int | float):
            mass[language] = mass.get(language, 0.0) + float(probability) * duration
    total = sum(seconds.values())
    if total <= 0:
        report.languages = None
        report.language = None
        report.language_probability = None
        report.language_spans = None
        report.language_spans_truncated = None
        report.language_seconds = None
        report.language_probability_seconds = None
        report.flags, report.flags_truncated = language_flags(segments, entries, policy)
        return
    report.language_seconds = {code: round(value, 6) for code, value in seconds.items()}
    report.language_probability_seconds = {code: round(value, 6) for code, value in mass.items()}
    report.languages = {code: seconds[code] / total for code in seconds}
    # max keeps the first code on a tie: the earlier passage wins over the later one.
    report.language = max(seconds, key=seconds.__getitem__)
    dominant_seconds = seconds[report.language]
    dominant_mass = mass.get(report.language, 0.0)
    report.language_probability = dominant_mass / dominant_seconds if dominant_mass else None
    report.language_spans, report.language_spans_truncated = language_spans(
        entries, min_seconds=float(policy.get("span_min_seconds") or 0.0), limit=policy.get("span_limit")
    )
    report.flags, report.flags_truncated = language_flags(segments, entries, policy)
