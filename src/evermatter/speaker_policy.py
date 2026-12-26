"""The speaker policy: every threshold of speaker matching, line splits and voice prints, read from data.

The values live in `speech.speaker_policy` of `media_models.json`, with the source of the measured values
and a reason for each product choice. An `EVERMATTER_VOICE_*` override wins over the record, and a
profile's stored threshold overrides the floor for that profile only.

A rule whose values the record lacks stays off: per-turn matching without `turn_threshold` or
`min_turn_seconds`, and the centroid and print joins without `print_join` or `print_margin`. Those values
enter the record only after a calibration passes its held-out confirmation, so no naming rule runs on a
guessed value.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from functools import cache
from typing import Any

#: The overrides that existed before the record; each still wins over the record's value.
_OVERRIDES = {
    "margin": "EVERMATTER_VOICE_MARGIN",
    "merge_threshold": "EVERMATTER_VOICE_MERGE_THRESHOLD",
    "confident_delta": "EVERMATTER_VOICE_CONFIDENT_DELTA",
    "relative_gap": "EVERMATTER_VOICE_REL_GAP",
}
#: Values that a person chose rather than measured; the record states a reason for each.
_CHOICES = (
    "min_split_seconds",
    "min_print_seconds",
    "named_share",
    "recurring_after",
    "single_recording_days",
    "ignored_prints_max",
)
_COSINES = ("floor", "merge_threshold", "turn_threshold", "print_join")
_GAPS = ("margin", "confident_delta", "relative_gap", "print_margin")
_SECONDS = ("min_split_seconds", "min_print_seconds", "min_turn_seconds")
_COUNTS = {"recurring_after": 2, "single_recording_days": 1, "ignored_prints_max": 1}


@dataclass(frozen=True)
class SpeakerPolicy:
    floor: float
    margin: float
    confident_delta: float
    relative_gap: float
    merge_threshold: float
    min_split_seconds: float
    min_print_seconds: float
    named_share: float
    recurring_after: int
    single_recording_days: int
    ignored_prints_max: int
    turn_threshold: float | None = None
    min_turn_seconds: float | None = None
    print_join: float | None = None
    print_margin: float | None = None

    @property
    def turns_on(self) -> bool:
        """Per-turn matching runs only with both of its calibrated values."""
        return self.turn_threshold is not None and self.min_turn_seconds is not None

    @property
    def join_on(self) -> bool:
        """The centroid join and voice prints run only with both of their calibrated values."""
        return self.print_join is not None and self.print_margin is not None


_FIELDS = tuple(field.name for field in fields(SpeakerPolicy))
_OPTIONAL = ("turn_threshold", "min_turn_seconds", "print_join", "print_margin")


def check(kind: str, record: Any) -> None:
    """Refuse a record that lacks a value, holds an unknown key or a value out of range, or a choice without its reason.

    An unknown key is refused because a misspelt optional value would otherwise leave its rule off unseen.
    """
    where = f"{kind}: speaker_policy"
    if not isinstance(record, dict):
        raise ValueError(f"{where} is not an object")
    if not isinstance(record.get("source"), str) or not record["source"].strip():
        raise ValueError(f"{where} names no source for its values")
    unknown = sorted(set(record) - set(_FIELDS) - {"revision", "source", "reasons"})
    if unknown:
        raise ValueError(f"{where} holds unknown keys: {', '.join(unknown)}")
    missing = [key for key in _FIELDS if key not in _OPTIONAL and key not in record]
    if missing:
        raise ValueError(f"{where} lacks {', '.join(missing)}")
    for pair in (("turn_threshold", "min_turn_seconds"), ("print_join", "print_margin")):
        present = [key for key in pair if key in record]
        if len(present) == 1:
            # One value alone would leave its rule off without a word: the values enter together.
            raise ValueError(f"{where} holds {present[0]} without {(set(pair) - set(present)).pop()}")
    reasons = record.get("reasons") if isinstance(record.get("reasons"), dict) else {}
    unreasoned = [key for key in _CHOICES if not str(reasons.get(key) or "").strip()]
    if unreasoned:
        raise ValueError(f"{where} states no reason for {', '.join(unreasoned)}")
    for key in _FIELDS:
        if key not in record:
            continue
        value = record[key]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{where}.{key} is not a number")
        if key in _COSINES and not -1.0 < value <= 1.0:
            raise ValueError(f"{where}.{key} is a cosine and must be above -1 and at most 1")
        if key in _GAPS and not 0.0 <= value <= 2.0:
            raise ValueError(f"{where}.{key} is a difference of cosines and must be from 0 to 2")
        if key in _SECONDS and value <= 0:
            raise ValueError(f"{where}.{key} must be above 0 seconds")
        if key == "named_share" and not 0.0 < value <= 1.0:
            raise ValueError(f"{where}.named_share is a share and must be above 0 and at most 1")
        if key in _COUNTS and (not isinstance(value, int) or value < _COUNTS[key]):
            raise ValueError(f"{where}.{key} must be a whole number of at least {_COUNTS[key]}")


@cache
def _record() -> dict[str, Any]:
    from . import media_models

    return dict(media_models.model_spec("speech")["speaker_policy"])


def current() -> SpeakerPolicy:
    """The record's values with the environment overrides applied; read the overrides on every call."""
    record = _record()
    values = {key: record[key] for key in _FIELDS if key in record}
    for key, name in _OVERRIDES.items():
        raw = os.environ.get(name)
        if raw is None:
            continue
        try:
            values[key] = float(raw)
        except ValueError:
            continue  # an unreadable override leaves the record's value, as the old constants did
    return SpeakerPolicy(**values)
