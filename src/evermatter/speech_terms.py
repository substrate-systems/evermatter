"""Speech terms: the names and words a vault lists so that a reader of its transcripts can spell them its way (D11).

The terms are one registry, `speech-terms`: an empty shipped pack plus the vault overlay `_Schema/speech-terms.yaml`,
which a person or an agent extends through `schema_memory(subject='speech-terms')`. Each entry's label is a term as it
is spelled. Code holds no term.

The speech engine never receives the terms: a decode-time hint shares the decoder's context, so it can make the
decoder drop speech. A read or a search that returns a recording's transcript text carries them instead
(`reader_field`), so the agent reading a misheard name can resolve it to the listed term, and the stored transcript
stays what the engine heard.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

from . import media_types
from .vault import kb_root
from .vocabulary import registry

log = logging.getLogger(__name__)

PACK = "speech-terms.yaml"
#: The key of the labelled terms in a read or a search result.
FIELD = "speech_terms"
#: The most characters of terms one result carries, counted over the terms themselves. About a hundred tokens: the
#: field rides on every transcript read, so a long list must not crowd out the transcript it serves.
MAX_CHARS = 400
# The label tells the reader what to write, not only what it may read: a weaker model given only leave to read a
# misheard name as a term kept the misheard spelling (task 4.3's reading check).
LABEL = (
    "Names and terms this vault lists for its recordings. Speech recognition can misspell them: when a word in the "
    "transcript sounds like one of these and the context supports it, write the term as spelled here. Keep every "
    "other word as the transcript has it."
)
LEFT_OUT = " More are listed than fit here; {inspect} lists them all."
UNREAD = (
    "The vault's speech terms could not be read, or their list is invalid, so a misheard name cannot be checked "
    "against them. {inspect} shows why."
)


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "speech-terms.yaml"


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    # The label is the term itself: without one there is nothing to show, and a second line would read as two terms.
    if not entry.label.strip() or "\n" in entry.label or "\r" in entry.label:
        raise registry.RegistryError("INVALID_SPEECH_TERM: the label holds the term as it is spelled, on one line")


SPEC = registry.RegistrySpec(
    name="speech-terms",
    stem="speech-terms",
    overlay=registry_path,
    adapter=registry.FixedPackAdapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "status"}),
    # A vault's terms are many and private names; a transcript read carries them, and schema.inspect lists them.
    summarize_keys=False,
    # No page's derived rows read the terms, so saving one derives no page again.
    page_input=False,
)


def terms(vault_root: Path | None) -> tuple[str, ...]:
    """The vault's active terms as spelled, in registry order; none without a vault.

    Raises `RegistryError` when the registry finds the overlay invalid, as it raises for one it cannot read.
    """
    if vault_root is None:
        return ()
    snapshot = registry.load(SPEC, vault_root)
    errors = [item for item in snapshot.findings if item.get("severity", "error") == "error"]
    if errors:
        # The fixed-pack adapter answers a broken overlay with the shipped pack and one error finding. That pack is
        # not the vault's list (it ships empty), so returning its terms would tell a reader that the vault lists none.
        raise registry.RegistryError(
            f"REGISTRY_UNAVAILABLE: {SPEC.name} could not be read ({errors[0].get('code')}: {errors[0].get('detail')})"
        )
    return tuple(entry.label.strip() for entry in snapshot.active)


def _inspect_call() -> str:
    # Spelled for the surface serving this read: `schema_memory` is the grouped command, which no public surface lists.
    from . import capabilities

    return capabilities.active_call_text("schema_memory", {"subject": SPEC.name, "operation": "inspect"})


def reader_field(vault_root: Path) -> dict | None:
    """The labelled terms that a result holding a recording's transcript text carries; None when it carries none.

    A registry that cannot be read, or whose overlay is invalid, gives an `unchecked` field with no terms, so the
    reader never takes the gap for an empty list.

    The terms go in registry order, whole, until the next one would pass `MAX_CHARS`; `left_out` counts the rest.
    Only an unrestricted caller receives them: the list is the whole vault's, not part of the page or hit it rides on.
    """
    from .governance import egress

    try:
        if egress.caller_restricted(vault_root):
            return None
        listed = terms(vault_root)
    except Exception:  # noqa: BLE001 - the terms never break a read; the field says they could not be checked
        log.warning("speech terms unavailable beside a transcript", exc_info=True)
        return {"label": UNREAD.format(inspect=_inspect_call()), "unchecked": True}
    if not listed:
        return None
    shown: list[str] = []
    size = 0
    for term in listed:
        size += len(term)
        if size > MAX_CHARS:
            # The registry order is the priority, so a term that does not fit ends the list.
            break
        shown.append(term)
    field: dict = {"label": LABEL, "terms": shown}
    if len(shown) < len(listed):
        field["label"] += LEFT_OUT.format(inspect=_inspect_call())
        field["left_out"] = len(listed) - len(shown)
    return field


def is_recording(fields: object) -> bool:
    """Whether a page's front matter, or a search hit, is a recording's, whose text is its transcript."""
    return isinstance(fields, Mapping) and fields.get("media_type") in media_types.SPEECH_KINDS


def shows_transcript(hit: object) -> bool:
    """Whether a search hit returns transcript text: a recording's hit with an excerpt or a passage."""
    return isinstance(hit, Mapping) and is_recording(hit) and bool(hit.get("excerpt") or hit.get("passage"))
