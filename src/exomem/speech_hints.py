"""Speech hint terms: one validator and one declaration parser for every surface.

A term's bounds and the per-recording list bound are policy data (`speech.hints` in
media_models.json), never constants here; the validator's shape (one line, NFC) is code.
A sidecar records a `speech_hints` declaration the way it records `speech_tracks`: a
declaration, not an extraction fact.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .speech_hints_catalogue import HintTerm

#: The layers a candidate term can come from, in the product's candidate order (design decision 8):
#: the recording's own declaration, each vocabulary its `match` scopes to the recording, the channel
#: prior, then the vocabularies that apply to every recording. A closed set: the spec fixes it, and
#: `HintTerm.source` names each term's layer. `speech.hints.layers` switches each on or off alone,
#: for the hints evaluation's per-layer gate; the two vocabulary kinds carry different risks, so a
#: failure of one kind switches that kind off and leaves the other reaching prompts.
LAYER_RECORDING = "recording"
LAYER_VOCABULARY_SCOPED = "vocabulary_scoped"
LAYER_CHANNEL = "channel"
LAYER_VOCABULARY_UNSCOPED = "vocabulary_unscoped"
HINT_LAYERS = (LAYER_RECORDING, LAYER_VOCABULARY_SCOPED, LAYER_CHANNEL, LAYER_VOCABULARY_UNSCOPED)

#: The candidate layers a declared vocabulary answers to: `match`-scoped or applying to every recording.
VOCABULARY_LAYERS = frozenset({LAYER_VOCABULARY_SCOPED, LAYER_VOCABULARY_UNSCOPED})


def vocabulary_layer(match: object) -> str:
    """The candidate layer a vocabulary answers to: a `match` scopes it to some recordings, none reaches all."""
    return LAYER_VOCABULARY_SCOPED if match else LAYER_VOCABULARY_UNSCOPED


class HintDeclarationError(ValueError):
    """A `speech_hints` value that no surface accepts; the message names what to change."""


@dataclass(frozen=True, slots=True)
class HintsPolicy:
    """The `speech.hints` block of the speech policy: the bounds every engine shares.

    The token budget is per engine (`speech.<engine block>.hints.max_tokens`, `engine_budget`).
    """

    context_tokens: int
    #: Tokens the decoder adds around the hint tokens: previous-text, start, language and task.
    prompt_tokens: int
    #: The generation allowance a budget must leave: the decoding policy's own cap.
    generation_tokens: int
    term_max_characters: int
    max_terms: int
    #: The newest rows the name catalogue reads from one vocabulary; older rows never reach a prompt.
    vocabulary_rows: int
    #: The candidate layers `speech.hints.layers` switches off; an absent layer is on.
    layers_off: frozenset[str]


@cache
def hints_policy() -> HintsPolicy:
    """The shipped hints policy; the media manifest's own load check already bounds each engine's budget."""
    from . import media_models

    spec = media_models.model_spec("speech")
    hints = spec.get("hints") or {}
    layers = hints.get("layers") or {}
    return HintsPolicy(
        context_tokens=int(hints.get("context_tokens", 0)),
        prompt_tokens=int(hints.get("prompt_tokens", 0)),
        generation_tokens=int(spec.get("decoding", {}).get("max_new_tokens", 0)),
        term_max_characters=int(hints.get("term_max_characters", 0)),
        max_terms=int(hints.get("max_terms", 0)),
        vocabulary_rows=int(hints.get("vocabulary_rows", 0)),
        layers_off=frozenset(layer for layer in HINT_LAYERS if layers.get(layer) is False),
    )


def layers_off() -> frozenset[str]:
    """The candidate layers the hints policy switches off; claim resolution and the catalogue skip each."""
    return hints_policy().layers_off


def engine_budget(block: str) -> int:
    """The hint-token budget in one engine's speech policy block (`speech.<block>.hints.max_tokens`).

    0 turns hints off on that engine with a policy-data release; a block with no `hints` has none.
    """
    from . import media_models

    hints = media_models.model_spec("speech").get(block, {}).get("hints") or {}
    return int(hints.get("max_tokens", 0))


def effective_budget(budget: int, context: int | None = None) -> int:
    """The budget an engine packs into: the policy's, held to what the model's own context leaves.

    `context` is the text context the model's own config states (its `max_length`); the
    policy's `context_tokens` stands in where the engine cannot read one. The prompt's
    other tokens and the generation allowance come out of it, as the load check counts them.
    """
    policy = hints_policy()
    room = (context or policy.context_tokens) - policy.prompt_tokens - policy.generation_tokens
    return max(0, min(budget, room))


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


def state_of(backend: object) -> str | None:
    """None when `backend` applies hint terms; `unsupported` when it takes none, `disabled` when its policy
    budget is 0. An engine without support has no budget to disable, so support comes first."""
    if not getattr(backend, "supports_hints", False):
        return "unsupported"
    return "disabled" if getattr(backend, "hints_budget", 0) <= 0 else None


def engine_hints_state() -> str | None:
    """`state_of` the configured speech engine. The reply and the extraction read the same answer."""
    from . import extract

    return state_of(extract.get_transcriber())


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


#: The reply line a call that used an off layer carries: what was written stays written, and the
#: speech engine does not route that layer's terms yet. One note per layer, as `hints_off_note` is
#: one note per engine.
_LAYER_OFF_NOTES = {
    LAYER_RECORDING: (
        "The recording keeps the declaration; "
        "the speech engine does not use a recording's own terms yet."
    ),
    LAYER_VOCABULARY_SCOPED: (
        "The vocabulary keeps the name; "
        "the speech engine does not use vocabularies that apply to some recordings yet."
    ),
    LAYER_VOCABULARY_UNSCOPED: (
        "The vocabulary keeps the name; "
        "the speech engine does not use vocabularies that apply to every recording yet."
    ),
    LAYER_CHANNEL: (
        "The note keeps the link; the speech engine does not use the channel prior yet."
    ),
}


def layer_off_note(layer: str) -> str | None:
    """The reply line that says the layer a call used is off in the hints policy; None when it is on."""
    return _LAYER_OFF_NOTES.get(layer) if layer in layers_off() else None


def used_layer_note(layer: str) -> str | None:
    """The note a reply carries after a call that used `layer`.

    The engine's own off-note wins when the configured engine applies no terms at all: the layer
    note's "yet" would promise routing that no decode can run.
    """
    return hints_off_note() or layer_off_note(layer)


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


@dataclass(frozen=True, slots=True)
class Packed:
    """The terms an engine fits into its budget, in rank order, and the ranked terms that did not fit."""

    applied: tuple[HintTerm, ...]
    dropped: tuple[HintTerm, ...]

    @property
    def text(self) -> str:
        """The hint text both engines encode; empty when nothing applies."""
        return hint_text(entry.term for entry in self.applied)


def hint_text(terms: Iterable[str]) -> str:
    """The terms as the bare list a prompt carries: never a sentence, which would steer the decode's wording."""
    return ", ".join(terms)


def pack_terms(terms: Sequence[HintTerm], budget: int, encode: Callable[[str], Sequence[int]]) -> Packed:
    """Fit whole terms, in rank order, into `budget` tokens of `encode`: the longest prefix that fits.

    A term is never cut. The first term that does not fit ends the packing, so a lower-ranked
    term never takes the place of a higher-ranked one that was dropped; it also keeps the
    work at one encode per packed term plus one, whatever the vocabulary's size. Tokens are
    counted on the text as the decoder reads it: Whisper encodes a prompt with a leading
    space, which `encode` receives.
    """
    applied: list[HintTerm] = []
    for position, entry in enumerate(terms):
        if len(encode(" " + hint_text([*(item.term for item in applied), entry.term]))) > budget:
            return Packed(tuple(applied), tuple(terms[position:]))
        applied.append(entry)
    return Packed(tuple(applied), ())


def applied_as_data(packed: Packed) -> list[dict[str, str]]:
    """The applied terms as `asr_hints` records them: each with its source and, where it has one, its origin."""
    return [
        {"term": entry.term, "source": entry.source, **({"origin": entry.origin} if entry.origin else {})}
        for entry in packed.applied
    ]
