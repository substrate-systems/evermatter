"""Speech hint terms: one validator and one declaration parser for every surface.

A term's bounds and the per-recording list bound are policy data (`speech.hints` in
media_models.json), never constants here; the validator's shape (one line, NFC) is code.
A sidecar records a `speech_hints` declaration the way it records `speech_tracks`: a
declaration, not an extraction fact.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import cache


class HintDeclarationError(ValueError):
    """A `speech_hints` value that no surface accepts; the message names what to change."""


@dataclass(frozen=True, slots=True)
class HintsPolicy:
    """The `speech.hints` block of the speech policy."""

    max_tokens: int
    context_tokens: int
    generation_tokens: int
    term_max_characters: int
    max_terms: int


@cache
def hints_policy() -> HintsPolicy:
    """The shipped hints policy; the media manifest's own load check already bounds the budget."""
    from . import media_models

    spec = media_models.model_spec("speech")
    hints = spec.get("hints") or {}
    return HintsPolicy(
        max_tokens=int(hints.get("max_tokens", 0)),
        context_tokens=int(hints.get("context_tokens", 0)),
        generation_tokens=int(spec.get("decoding", {}).get("max_new_tokens", 0)),
        term_max_characters=int(hints.get("term_max_characters", 0)),
        max_terms=int(hints.get("max_terms", 0)),
    )


def term_error(term: object) -> str | None:
    """Why `term` is not a hint term: a non-string, empty, over-long, multi-line or non-NFC value.

    None when it is a term. The message names the rule the way a refusal reason does.
    """
    policy = hints_policy()
    if not isinstance(term, str):
        return "a hint term must be a string"
    if not term:
        return "a hint term must not be empty"
    if len(term) > policy.term_max_characters:
        return f"a hint term holds at most {policy.term_max_characters} characters"
    if len(term.splitlines()) != 1:
        return "a hint term is one line"
    if unicodedata.normalize("NFC", term) != term:
        return "a hint term is NFC text"
    return None


def engine_hints_state() -> str | None:
    """None when the configured speech engine applies hint terms; `disabled` when the policy's budget
    is 0, `unsupported` when the engine takes none. The reply and the claim read only this."""
    if hints_policy().max_tokens <= 0:
        return "disabled"
    from . import extract

    return None if getattr(extract.get_transcriber(), "supports_hints", False) else "unsupported"


def hints_off_note() -> str | None:
    """The reply line that tells a caller the configured engine applies no hint terms; None when it does."""
    state = engine_hints_state()
    if state is None:
        return None
    if state == "disabled":
        return (
            "Hint terms are off: the speech policy's hints budget is 0. "
            "The recording keeps the declaration but decodes without it."
        )
    from . import extract

    family = getattr(extract.get_transcriber(), "family", "configured")
    return (
        f"Hint terms are off on the configured speech engine ({family}). "
        "The recording keeps the declaration but decodes without it."
    )


def declaration(value: object) -> tuple[str, ...]:
    """A `hints` request value or a sidecar `speech_hints` pin as terms, in declared order.

    Raises `HintDeclarationError` naming the term or the limit to change. An empty list is a
    real declaration (it clears the one held); the per-term and per-list bounds come from the
    policy, so every refusal a commit could raise is raised here first.
    """
    if not isinstance(value, list | tuple):
        raise HintDeclarationError("hints must be a list of terms")
    terms: list[str] = []
    for item in value:
        if (error := term_error(item)) is not None:
            raise HintDeclarationError(f"{error}: {item!r}")
        terms.append(item)
    declared = tuple(terms)
    if len(declared) > hints_policy().max_terms:
        raise HintDeclarationError(
            f"a recording declares at most {hints_policy().max_terms} hint terms; got {len(declared)}"
        )
    return declared


def as_data(terms: tuple[str, ...]) -> list[str]:
    """The declaration as the sidecar's `speech_hints` field keeps it: a list of term strings."""
    return list(terms)
