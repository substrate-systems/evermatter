"""Speech terms: the words a vault asks the speech engine to hear and spell its way (D11).

The terms are one registry, `speech-terms`: an empty shipped pack plus the vault overlay `_Schema/speech-terms.yaml`,
which a person or an agent extends through `schema_memory(subject='speech-terms')`. Each entry's label is a term as it
is spelled. Code holds no term. faster-whisper receives the terms as `hotwords`: a hint that it reads as text before
each window. The hint shares the decoder's context, so the engine takes only the leading whole terms that fit its
hint budget, and the sidecar records how many it used and dropped, with a fingerprint of the applied list.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .asr_facts import TERMS_APPLIED, TERMS_NONE, TERMS_UNSUPPORTED_ENGINE
from .vault import kb_root
from .vocabulary import registry

log = logging.getLogger(__name__)

PACK = "speech-terms.yaml"
# The hint is one line of text, so the terms are written as a list a person would write.
SEPARATOR = ", "


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "speech-terms.yaml"


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    # The label is the term itself: without one there is nothing to hear, and a second line would split the hint.
    if not entry.label.strip() or "\n" in entry.label or "\r" in entry.label:
        raise registry.RegistryError("INVALID_SPEECH_TERM: the label holds the term as it is spelled, on one line")


SPEC = registry.RegistrySpec(
    name="speech-terms",
    stem="speech-terms",
    overlay=registry_path,
    adapter=registry.FixedPackAdapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "status"}),
    # A vault's terms are many and private names; an agent reads them with schema.inspect when it needs them.
    summarize_keys=False,
    # No page's derived rows read the terms, so saving one derives no page again.
    page_input=False,
)


def terms(vault_root: Path | None) -> tuple[str, ...]:
    """The vault's active terms as spelled, in registry order; none without a vault."""
    if vault_root is None:
        return ()
    snapshot = registry.load(SPEC, vault_root)
    if snapshot.findings:
        # The registry reports the finding to the owner; the decode runs without the overlay meanwhile.
        log.warning("speech terms overlay has %s finding(s); decoding without the vault's terms", len(snapshot.findings))
    return tuple(entry.label.strip() for entry in snapshot.active)


@dataclass(frozen=True)
class Hint:
    """The hint one decode receives: the joined leading terms, or None, and what the sidecar records of it."""

    hotwords: str | None
    state: str
    used: int
    dropped: int
    fingerprint: str | None


def fit(listed: Sequence[str], encode: Callable[[str], Sequence[int]], budget: int) -> Hint:
    """The leading whole terms whose hint encodes to at most `budget` tokens, as `encode` counts them.

    `encode` is the engine's own tokenizer on the text the engine will encode, so the count is the engine's, and the
    engine never cuts a term in half. A term that does not fit ends the list: the registry order is the priority.
    """
    used = 0
    for count in range(1, len(listed) + 1):
        if len(encode(SEPARATOR.join(listed[:count]))) > budget:
            break
        used = count
    if not used:
        # Not even the first term fits: the decode gets no hint, and the dropped count says why.
        return Hint(None, TERMS_NONE, 0, len(listed), None)
    applied = listed[:used]
    return Hint(SEPARATOR.join(applied), TERMS_APPLIED, used, len(listed) - used, fingerprint(applied))


def fingerprint(applied: Sequence[str]) -> str:
    """A short hash of the applied terms in order, so a reader can tell which list decoded a recording."""
    # 64 bits tell one vault's lists apart; the sidecar line stays short.
    return hashlib.sha256("\n".join(applied).encode("utf-8")).hexdigest()[:16]


def without_hint(vault_root: Path | None) -> str:
    """`asr_terms` for an engine that takes no hint words: `unsupported-engine` when the vault lists terms."""
    return TERMS_UNSUPPORTED_ENGINE if terms(vault_root) else TERMS_NONE
