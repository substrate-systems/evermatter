"""What the speech engine decided for one recording.

A backend fills one `AsrFacts` as it transcribes; the extraction layer adds where
the language came from. The job runtime carries it as a plain mapping, and the
sidecar records it, so a wrong-language transcript can be diagnosed from the page.
"""

from __future__ import annotations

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
#: Why a decode that could run batched ran sequentially: the GPU ran out of memory, or the tokens failed the check
#: that reading on in a window needs.
DECODING_OUT_OF_MEMORY = "out-of-memory"
DECODING_TOKEN_CHECK = "token-check"
DECODING_REASONS = frozenset({DECODING_OUT_OF_MEMORY, DECODING_TOKEN_CHECK})
#: What the decode did with the vault's speech terms (`speech_terms`): received them, found none listed, or ran on an
#: engine that takes no hint words.
TERMS_APPLIED = "applied"
TERMS_NONE = "none"
TERMS_UNSUPPORTED_ENGINE = "unsupported-engine"
TERMS_STATES = frozenset({TERMS_APPLIED, TERMS_NONE, TERMS_UNSUPPORTED_ENGINE})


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
    #: Why a decode ran sequentially where it would have run batched (`DECODING_REASONS`); None otherwise.
    decoding_reason: str | None = None
    #: What the decode did with the vault's speech terms (`TERMS_STATES`); None when the backend does not say.
    terms: str | None = None
    #: How many of the listed terms the decode received, and how many the hint budget left out.
    terms_used: int | None = None
    terms_dropped: int | None = None
    #: A hash of the applied terms in order (`speech_terms.fingerprint`); None when none was applied.
    terms_fingerprint: str | None = None
    #: How many stretches of detected speech carry a mark in the transcript because no sure text came of them;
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
            "tracks_policy", "tracks_skipped", "decoding_reason", "terms", "terms_fingerprint",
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
        for key in ("voting_windows", "unread_stretches", "terms_used", "terms_dropped"):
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
        if value.get("decoding_reason") not in (None, *DECODING_REASONS):
            raise ValueError("ASR fact 'decoding_reason' is not a known reason")
        if value.get("terms") not in (None, *TERMS_STATES):
            raise ValueError("ASR fact 'terms' is not a known state")
        return cls(**value)
