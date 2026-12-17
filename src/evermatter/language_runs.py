"""Give each window of speech a language of the declared set, then join the windows into runs.

A pure function of the windows and the model's own language probabilities, so a test plants the
probabilities and never loads a speech model. The thresholds are the decoding policy's
(`faster_whisper.declared_set` in `media_models.json`).

The probabilities are the model's over every language it knows, not rescaled to the set. A noise
window gives every language of the set a low probability, so none of them leads it by the margin
and it keeps the current language.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

# The rules that can choose a recording's opening language, as the sidecar records them (`asr_language_rule`):
# a voting window gave a language the switch lead; no voting window did, so the language ahead in the most
# voting windows; no window was long enough to vote, so the likeliest language by weighted seconds; no speech.
RULE_LEAD = "lead"
RULE_MOST_OFTEN_AHEAD = "most_often_ahead"
RULE_LIKELIEST = "likeliest"
RULE_NONE = "none"
RULES = (RULE_LEAD, RULE_MOST_OFTEN_AHEAD, RULE_LIKELIEST, RULE_NONE)


@dataclass(frozen=True)
class Window:
    """A stretch of speech, in seconds, with the model's probability of each language of the set."""

    start: float
    end: float
    probabilities: Mapping[str, float]

    @property
    def seconds(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Run:
    """Adjacent windows of one language, decoded as one clip."""

    start: float
    end: float
    language: str


@dataclass(frozen=True)
class Thresholds:
    min_vote_seconds: float
    switch_margin: float
    max_gap_seconds: float
    max_run_seconds: float

    @classmethod
    def from_policy(cls, policy: Mapping[str, float]) -> Thresholds:
        return cls(
            policy["min_vote_seconds"], policy["switch_margin"], policy["max_gap_seconds"], policy["max_run_seconds"]
        )


@dataclass(frozen=True)
class Assignment:
    """What the windows decided.

    `voted` is False when no window was long enough to vote: the whole recording then takes the language
    of the set with the most speech weighted by the model's probability. `runs` cover every window, and
    `language` is the recording's language when no window made a switch.
    """

    voted: bool
    #: The rule that chose the opening language: `lead`, `most_often_ahead`, `likeliest` or `none` (RULES).
    rule: str
    #: How many windows were long enough to vote.
    voting_windows: int = 0
    runs: tuple[Run, ...] = ()
    #: Seconds of speech that the windows gave each language of the set; every language of the set is a key.
    speech_seconds: Mapping[str, float] = field(default_factory=dict)

    @property
    def languages(self) -> tuple[str, ...]:
        """The languages that hold at least one run, in the order they first speak."""
        return tuple(dict.fromkeys(run.language for run in self.runs))

    @property
    def switched(self) -> bool:
        return len(self.languages) > 1

    @property
    def language(self) -> str | None:
        """The one language of a recording without a switch; None when the recording switches or nothing voted."""
        languages = self.languages
        return languages[0] if len(languages) == 1 else None


def assign(windows: Sequence[Window], declared: Sequence[str], thresholds: Thresholds) -> Assignment:
    """The runs of `windows`, each in one language of `declared`.

    A window shorter than `min_vote_seconds` does not vote; it takes the current language, and its
    probabilities are not read, so the caller need not detect it. When no window votes, the caller detects
    every window and the recording takes `_most_likely` of them. The opening
    language is the first that a voting window gives the lead over every other language of the set, and
    the windows before that window take it. When no window gives a language that lead, the whole recording
    takes the language that leads the most voting windows. After that a voting window switches the current
    language only when another language leads it by the same criterion, so that a set of three or more
    languages opens and switches by one rule.
    """
    voting = [window for window in windows if window.seconds >= thresholds.min_vote_seconds]
    if not windows:  # no speech: every language of the set holds zero seconds
        return Assignment(voted=False, rule=RULE_NONE, speech_seconds=dict.fromkeys(declared, 0.0))
    if not voting:  # only short phrases: the caller detected every window, and the set still decides
        languages = [_most_likely(windows, declared)] * len(windows)
        return Assignment(
            voted=False, rule=RULE_LIKELIEST,
            runs=_join(windows, languages, thresholds), speech_seconds=_seconds(windows, languages, declared),
        )
    opening = next(
        (lead for window in voting if (lead := _leader(window, declared, thresholds.switch_margin)) is not None), None
    )
    rule = RULE_LEAD
    if opening is None:
        rule = RULE_MOST_OFTEN_AHEAD
        opening = _most_often_ahead(voting, declared)
        languages = [opening] * len(windows)
    else:
        languages = []
        current = opening
        for window in windows:
            if window.seconds >= thresholds.min_vote_seconds:
                current = _leader(window, declared, thresholds.switch_margin) or current
            languages.append(current)
    return Assignment(
        voted=True, rule=rule, voting_windows=len(voting),
        runs=_join(windows, languages, thresholds), speech_seconds=_seconds(windows, languages, declared),
    )


def _seconds(windows: Sequence[Window], languages: Sequence[str], declared: Sequence[str]) -> dict[str, float]:
    seconds = dict.fromkeys(declared, 0.0)
    for window, language in zip(windows, languages, strict=True):
        seconds[language] += window.seconds
    return seconds


def _most_likely(windows: Sequence[Window], declared: Sequence[str]) -> str:
    """The language of the set with the most seconds of speech weighted by its probability; a tie goes to the earlier."""
    return max(declared, key=lambda language: sum(w.seconds * w.probabilities.get(language, 0.0) for w in windows))


def _leader(window: Window, declared: Sequence[str], margin: float) -> str | None:
    """The language that leads every other language of the set by at least `margin`, if there is one.

    A margin above 0 lets at most one language qualify, so the order of the set never decides.
    """
    for language in declared:
        ahead = window.probabilities.get(language, 0.0)
        if all(
            ahead - window.probabilities.get(other, 0.0) >= margin for other in declared if other != language
        ):
            return language
    return None


def _most_often_ahead(voting: Sequence[Window], declared: Sequence[str]) -> str:
    """The language with the highest probability in the most voting windows; a tie goes to the earlier in the set."""
    counts = dict.fromkeys(declared, 0)
    for window in voting:
        counts[max(declared, key=lambda language: window.probabilities.get(language, 0.0))] += 1
    return max(declared, key=lambda language: counts[language])


def _join(windows: Sequence[Window], languages: Sequence[str], thresholds: Thresholds) -> tuple[Run, ...]:
    """Windows of one language that sit within `max_gap_seconds` of each other, up to `max_run_seconds` a run."""
    runs: list[Run] = []
    for window, language in zip(windows, languages, strict=True):
        last = runs[-1] if runs else None
        if (
            last is not None
            and last.language == language
            and window.start - last.end <= thresholds.max_gap_seconds
            and window.end - last.start <= thresholds.max_run_seconds
        ):
            runs[-1] = Run(last.start, window.end, language)
        else:
            runs.append(Run(window.start, window.end, language))
    return tuple(runs)
