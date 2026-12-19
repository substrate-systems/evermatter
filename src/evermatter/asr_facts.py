"""What the speech engine decided for one recording.

A backend fills one `AsrFacts` as it transcribes; the extraction layer adds where
the language came from. The job runtime carries it as a plain mapping, and the
sidecar records it, so a wrong-language transcript can be diagnosed from the page.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass

from . import language_runs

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


def summed_count(counts: Iterable[int | None]) -> int | None:
    """The sum of the counts that were measured; None when none was, because an unknown count is not zero."""
    known = [count for count in counts if count is not None]
    return sum(known) if known else None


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
    #: A recording read under a declared set of languages: the seconds of speech decoded in each language
    #: of the set. `language` names the one with the most seconds. None when no set decided.
    languages: dict[str, float] | None = None
    #: Under a declared set: the rule that chose the opening language (`language_runs.RULES`); a recording with
    #: several tracks lists each track's rule once, separated by commas, in track order.
    language_rule: str | None = None
    #: Under a declared set: how many detection windows were long enough to vote, summed across tracks.
    voting_windows: int | None = None
    #: The decoding path the backend ran; None when the backend does not say.
    decoding: str | None = None
    #: How many stretches of detected speech gave no text and carry a mark in the transcript, summed across tracks;
    #: None when the engine did not measure it.
    unread_stretches: int | None = None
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
        """Rebuild facts from a job result; a value of the wrong type is a corrupt result."""
        if not isinstance(value, dict) or set(value) - set(cls.__dataclass_fields__):
            raise ValueError("ASR facts must be a mapping of the known fields")
        texts = (
            "language", "language_source", "language_requested", "language_mode", "language_rule", "decoding", "policy",
            "tracks_policy", "tracks_skipped",
        )
        numbers = ("language_probability", "speech_seconds", "duration_seconds")
        for key in texts:
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"ASR fact {key!r} must be text")
        for key in numbers:
            item = value.get(key)
            if item is not None and (isinstance(item, bool) or not isinstance(item, int | float)):
                raise ValueError(f"ASR fact {key!r} must be a number")
        languages = value.get("languages")
        if languages is not None and (
            not isinstance(languages, dict)
            or not all(
                isinstance(code, str) and isinstance(seconds, int | float) and not isinstance(seconds, bool)
                for code, seconds in languages.items()
            )
        ):
            raise ValueError("ASR fact 'languages' must map each language code to seconds")
        for key in ("voting_windows", "unread_stretches"):
            count = value.get(key)
            if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
                raise ValueError(f"ASR fact {key!r} must be a count")
        rule = value.get("language_rule")
        if rule is not None and not set(rule.split(",")) <= set(language_runs.RULES):
            raise ValueError("ASR fact 'language_rule' is not a known rule")
        if value.get("language_source") not in (None, *LANGUAGE_SOURCES):
            raise ValueError("ASR fact 'language_source' is not a known source")
        if value.get("language_mode") not in (None, *LANGUAGE_MODES):
            raise ValueError("ASR fact 'language_mode' is not a known mode")
        if value.get("decoding") not in (None, *DECODING_PATHS):
            raise ValueError("ASR fact 'decoding' is not a known decoding path")
        return cls(**value)
