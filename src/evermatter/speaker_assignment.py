"""Max-overlap assignment of transcript segments to diarization turns.

Each transcript unit (a Whisper segment) is assigned to the turn it overlaps most; ties go to
the earliest turn for determinism. Replaces naive midpoint assignment, which loses short turns
and mis-attributes boundary-straddling units.

Pure / torch-free (stdlib only) so it unit-tests without a GPU. Ported from a production
`speaker_assignment` module; consumed by `label_transcript`, the one place that turns ASR
segments and speaker turns into a labelled transcript, for in-cell speech (`extract._diarize`)
and for an attached speech result (`speech_attach`).
"""
from __future__ import annotations

import bisect
import logging
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import text_scripts

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Turn:
    start: float
    end: float
    label: str  # diarization cluster id or resolved speaker label
    track: str | None = None  # the microphone or stream whose voices the turn labels


def overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    """Length of the temporal intersection of [a0,a1] and [b0,b1] (0 if disjoint)."""
    return max(0.0, min(a1, b1) - max(a0, b0))


def assign_span(start: float, end: float, turns: Sequence[Turn]) -> str | None:
    """Label of the turn with the greatest overlap with [start, end]; None if none overlaps.

    Ties (equal overlap) are broken toward the earliest-starting turn for determinism.
    """
    best_key: tuple[float, float] | None = None
    best_label: str | None = None
    for t in turns:
        ov = overlap(start, end, t.start, t.end)
        if ov <= 0.0:
            continue
        key = (ov, -t.start)  # maximize overlap, then prefer the earliest-starting turn
        if best_key is None or key > best_key:
            best_key = key
            best_label = t.label
    return best_label


def assign_spans(
    spans: Sequence[tuple[float, float]], turns: Sequence[Turn]
) -> list[str | None]:
    """Assign a label to each (start, end) span by max overlap."""
    return [assign_span(s, e, turns) for (s, e) in spans]


@dataclass(frozen=True)
class Part:
    """A piece of a split line, shaped like the ASR segment it came from."""

    text: str
    start: float
    end: float
    track: str | None = None
    language: str | None = None


@dataclass(frozen=True)
class Splits:
    segments: list = field(default_factory=list)
    #: Lines split at a turn boundary, and lines that stayed whole although another speaker's turn crossed them.
    split: int = 0
    left_whole: int = 0


#: Decodes the parts `(start, end, track, language)` alone, one text per part, or None when the engine cannot.
PartDecoder = Callable[[list[tuple[float, float, str | None, str | None]]], list[str] | None]


def _pieces(start: float, end: float, turns: Sequence[Turn], speaker_of: Callable[[Turn], str]) -> list[list]:
    """The line cut at every turn edge inside it, each piece with the speaker of the turn that covers it most."""
    cuts = sorted({start, end, *(edge for t in turns for edge in (t.start, t.end) if start < edge < end)})
    pieces: list[list] = []
    for a, b in zip(cuts, cuts[1:], strict=False):
        covering = [t for t in turns if t.start <= a and t.end >= b]
        # Where turns overlap, the earliest-starting turn keeps the piece, as `assign_span` breaks its ties.
        speaker = speaker_of(min(covering, key=lambda t: t.start)) if covering else None
        if pieces and pieces[-1][2] == speaker:
            pieces[-1][1] = b
        else:
            pieces.append([a, b, speaker])
    return pieces


def _parts(pieces: list[list], shortest: float) -> list[list]:
    """Join each piece of no turn, and each piece shorter than `shortest`, to its longer neighbour.

    A part is decoded alone, and the engine answers a fraction of a second with a stock phrase that nobody said.
    So what counts is the length of each part, never the sum of a speaker's pieces in the line.
    """
    parts = [list(piece) for piece in pieces]
    while len(parts) > 1:
        at = min(range(len(parts)), key=lambda i: (parts[i][2] is not None, parts[i][1] - parts[i][0]))
        start, end, speaker = parts[at]
        if speaker is not None and end - start >= shortest:
            break
        into = max((i for i in (at - 1, at + 1) if 0 <= i < len(parts)), key=lambda i: parts[i][1] - parts[i][0])
        parts[into][:2] = min(start, parts[into][0]), max(end, parts[into][1])
        del parts[at]
        joined = parts[:1]
        for part in parts[1:]:  # the two neighbours of the joined piece can be one speaker
            if part[2] == joined[-1][2]:
                joined[-1][1] = part[1]
            else:
                joined.append(part)
        parts = joined
    return parts


def _units(text: str) -> list[str]:
    """The words of a text without case and punctuation; each character of a script without spaces counts as one."""
    plain = unicodedata.normalize("NFKC", text).casefold()
    spaced = "".join(
        f" {c} " if text_scripts.is_scriptio_continua(c) else c if c.isalnum() else "" if c in "'\u2019" else " " for c in plain)
    return spaced.split()


def _loses_a_word(line: str, parts: Sequence[str]) -> bool:
    """Whether the parts say less than the line at some place. A word that they give as another word is no loss."""
    changes = SequenceMatcher(None, _units(line), [unit for part in parts for unit in _units(part)], autojunk=False)
    return any(ended - began > stop - start for _change, began, ended, start, stop in changes.get_opcodes())


def split_lines(
    segments: Sequence[object],
    turns: Sequence[Turn],
    *,
    speaker_of: Callable[[Turn], str],
    min_split_seconds: float,
    decode_parts: PartDecoder | None,
    language: str | None = None,
    unread: str | None = None,
) -> Splits:
    """Split each line at the turn edges into parts of at least `min_split_seconds`, one speaker each.

    Each part takes the words whose midpoint it holds where the engine returned word timings, else the
    text of the part decoded again alone (`decode_parts`) in the line's language. A line whose part
    gives no text, or whose parts together lack a word of it, or whose engine cannot decode parts, stays whole:
    a second decode can miss a word at a part's edge, and guessing which words a speaker said would put words in
    the wrong mouth. A shorter overlap leaves the line whole without counting it. So does a
    line whose text is `unread`, the mark for speech that the engine did not read.
    """
    # Turns sorted by start per track: a line looks only at the turns that can reach it, not at every turn.
    by_track: dict[str | None, tuple[list[float], list[Turn], float]] = {}
    for track in {t.track for t in turns}:
        ordered = sorted((t for t in turns if t.track == track), key=lambda t: t.start)
        longest = max(t.end - t.start for t in ordered)
        by_track[track] = ([t.start for t in ordered], ordered, longest)
    plans: list[tuple[object, list[list] | None]] = []
    for seg in segments:
        start = float(getattr(seg, "start", 0.0) or 0.0)
        end = float(getattr(seg, "end", start) or start)
        starts, ordered, longest = by_track.get(getattr(seg, "track", None), ([], [], 0.0))
        near = ordered[bisect.bisect_left(starts, start - longest) : bisect.bisect_left(starts, end)]
        pieces = _pieces(start, end, near, speaker_of)
        text = str(getattr(seg, "text", "")).strip()
        parts = _parts(pieces, min_split_seconds) if text and text != unread else []
        plans.append((seg, parts if len(parts) > 1 else None))
    wanted = [
        (a, b, getattr(seg, "track", None), getattr(seg, "language", None) or language)
        for seg, parts in plans
        if parts is not None and not getattr(seg, "words", None)
        for a, b, _speaker in parts
    ]
    decoded = iter(decode_parts(wanted) or ()) if wanted and decode_parts is not None else iter(())
    out: list = []
    split = whole = 0
    for seg, parts in plans:
        if parts is None:
            out.append(seg)
            continue
        words = getattr(seg, "words", None)
        if words:
            # Each word goes to the part that holds its midpoint; one before the first part or after the last
            # goes to the nearest part, so no word is lost.
            bins: list[list[str]] = [[] for _ in parts]
            edges = [a for a, _b, _speaker in parts[1:]]
            for w in words:
                bins[bisect.bisect_right(edges, (float(w.start) + float(w.end)) / 2)].append(str(w.word))
            texts = ["".join(chunk).strip() for chunk in bins]
        else:
            texts = [next(decoded, "").strip() for _ in parts]
        if not all(texts) or _loses_a_word(str(getattr(seg, "text", "")), texts):
            out.append(seg)
            whole += 1
            continue
        track = getattr(seg, "track", None)
        lang = getattr(seg, "language", None) or language
        out.extend(Part(text, a, b, track, lang) for (a, b, _speaker), text in zip(parts, texts, strict=True))
        split += 1
    return Splits(out, split, whole)


def _letters(index: int) -> str:
    """The letters of the `index`-th voice of a track: A to Z, then AA, AB and on, so a label stays one closed shape."""
    letters, rest = "", index + 1
    while rest:
        rest, digit = divmod(rest - 1, 26)
        letters = chr(ord("A") + digit) + letters
    return letters


def label_transcript(
    segments: Sequence[object],
    turns: Sequence[Turn],
    *,
    resolved_labels: Mapping[str, str] | None = None,
    timed: bool = False,
    require_timed: bool = False,
    description: str = "the recording",
) -> tuple[str, list[dict]] | None:
    """Label ASR segments with speakers and render the transcript; None when nothing can be labelled.

    Each segment goes to the turn that overlaps it most (`assign_span`), among the turns of its own
    track. Raw turn labels become `Speaker A`, `Speaker B`, ... `Speaker Z`, `Speaker AA`, ... in order of first appearance within
    the track; a label in `resolved_labels` keeps the name it maps to instead, and takes no letter.
    A segment of a named track reads `<track>: <label>`, or the track alone where no turn of the
    track overlaps it. A segment of no track that overlaps no turn carries no label: no voice was
    heard there to name. Consecutive same-speaker segments merge into one turn. Returns
    `(text, merged_turns)`: `merged_turns` is the structured turn list that the `speakers` front
    matter and its filters read, without the unlabelled stretches, and `text` is one timed line per
    segment when `timed` renders, else the merged turns as `[Speaker A]: ...` with each unlabelled
    stretch as a plain line. A result with neither turns nor tracks has no labels: its text is the
    timed lines alone and its turn list is empty.

    A timed rendering that fails or is empty falls back to the merged turns, whether `timed` or
    `require_timed` asked for it. The caller sees from the text whether it carries times.
    """
    from . import semantic_segments

    by_track: dict[str | None, list[Turn]] = {}
    for turn in turns:
        by_track.setdefault(turn.track, []).append(turn)
    label_names: dict[tuple[str | None, str], str] = {}
    letters: dict[str | None, int] = {}

    def name_of(track: str | None, raw: str) -> str:
        if resolved_labels is not None and raw in resolved_labels:
            return resolved_labels[raw]
        if (track, raw) not in label_names:
            index = letters.get(track, 0)
            letters[track] = index + 1
            label_names[(track, raw)] = f"Speaker {_letters(index)}"
        return label_names[(track, raw)]

    labelled = bool(turns) or any(getattr(seg, "track", None) for seg in segments)
    runs: list[dict] = []  # the merged turns, unlabelled stretches included
    timed_segs: list[tuple[float, float, str, str | None]] = []
    for seg in segments:
        seg_text = seg.text.strip()  # type: ignore[attr-defined]
        if not seg_text:
            continue
        start = float(getattr(seg, "start", 0.0) or 0.0)
        end = float(getattr(seg, "end", start) or start)
        track = getattr(seg, "track", None)
        speaker: str | None = None
        if labelled:
            raw = assign_span(start, end, by_track.get(track, ()))
            # No overlapping turn names no voice: the first voice's label would put the words in its mouth.
            speaker = name_of(track, raw) if raw is not None else None
            if track:
                speaker = f"{track}: {speaker}" if speaker else track
        timed_segs.append((start, end, seg_text, speaker))
        if not labelled:
            continue
        if runs and runs[-1]["speaker"] == speaker:
            runs[-1]["text"] += " " + seg_text
            runs[-1]["end"] = end
        else:
            runs.append({"speaker": speaker, "start": start, "end": end, "text": seg_text})
    if not timed_segs:
        return None
    merged = [run for run in runs if run["speaker"] is not None]
    # Timed rendering: one line per ASR segment with the label repeated, because merged
    # multi-minute turns would destroy segmentation windows and match localization. The
    # structured `merged` list keeps the merged-turn shape either way.
    if timed or require_timed or not labelled:
        try:
            timed_text = semantic_segments.render_timed_lines(timed_segs).strip()
            if timed_text:
                return timed_text, merged
            if require_timed:
                raise RuntimeError("timed diarized rendering produced no output")
        except Exception:  # noqa: BLE001 - labelling is optional and soft-failing
            log.warning("timed diarized rendering failed for %s; using merged turns", description)
    if not labelled:
        return "\n".join(text for _start, _end, text, _speaker in timed_segs), merged
    return "\n".join(f"[{m['speaker']}]: {m['text']}" if m["speaker"] else m["text"] for m in runs).strip(), merged
