"""The correction that a page's short preview owes its reader.

A preview stands for a page in a few words: its authored `summary`, or its first paragraph. A correction
is added further down and the corrected text stays, so a preview built from the top of the page alone keeps
stating the old claim. Each preview therefore names the page's later correction beside its own words.

What counts as a correction is only what the page or the store records: a unit whose relation has the
registry behaviour `replaces` and names another unit of the same page
(`working_set_currency.same_page_supersessions`). A later paragraph that names nothing it replaces is an
addition, and nothing here calls it more than that. No date, category or word decides it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import relation_registry

if TYPE_CHECKING:
    from . import semantic_units

log = logging.getLogger(__name__)

#: What stands between a preview's own words and the text that holds now.
LEAD_IN = "Later correction: "
#: The most characters of corrected text one preview carries.
NOTICE_MAX_CHARS = 100


@dataclass(frozen=True, slots=True)
class Correction:
    """One replaced text of a page and the text that holds in its place now."""

    replaced: str
    current: str


def of_document(
    document: semantic_units.SemanticUnitDocument, path: str, registry: relation_registry.RelationRegistry,
    stored: Sequence[tuple[str, str]] = (),
) -> tuple[Correction, ...]:
    """Each replaced unit of a parsed page with its last successor, in the order the page writes the successors.

    A correction that was itself corrected gives the last text. Units that replace each other in a ring
    have no last text, so they give nothing.
    """
    from . import working_set_currency

    pairs = working_set_currency.same_page_supersessions(document, path, registry, stored)
    if not pairs:
        return ()
    successors: dict[int, list[semantic_units.SemanticUnit]] = {}
    for successor, target in pairs:
        successors.setdefault(id(target), []).append(successor)
    place = {id(unit): at for at, unit in enumerate(document.units)}
    found: list[tuple[int, Correction]] = []
    for target in {id(target): target for _successor, target in pairs}.values():
        seen = {id(target)}
        waiting = list(successors[id(target)])
        while waiting:
            unit = waiting.pop()
            if id(unit) in seen:
                continue
            seen.add(id(unit))
            if id(unit) in successors:
                waiting.extend(successors[id(unit)])
                continue
            current = _words(unit.content, path)
            if current:
                found.append((place[id(unit)], Correction(_words(target.content, path), current)))
    return tuple(correction for _at, correction in sorted(found, key=lambda item: item[0]))


def of_page(
    root: Path, path: str, frontmatter: Mapping[str, Any], body: str, *,
    stored: Mapping[str, Sequence[tuple[str, str]]] | None = None,
) -> tuple[Correction, ...]:
    """A page's corrections, read for the caller that reads the page.

    Nearly every page has none, so the page is parsed only when its text holds a name of a relation that
    replaces, or the store holds such an edge. `stored` is that edge read for several pages at once. A page
    whose units cannot be read keeps its preview without a notice, and the log says so.
    """
    from . import semantic_index, unit_edges
    from .governance import egress

    try:
        registry = relation_registry.load_for_page(root, path, frontmatter)
        if stored is None:
            stored = unit_edges.current_supersessions(root, (path,), registry)
        edges = stored.get(path, ())
        if not edges and not _names_a_replacement(body, registry):
            return ()
        state = semantic_index.selected_parent_index_state(root, path)
        if state.definitions is not None:
            registry = state.definitions.snapshots["relations"].typed
        return of_document(state.document, path, registry, edges)
    except egress.ReaderViewUnavailable:
        raise
    except Exception:  # noqa: BLE001 - one page's units never cost the reply or the fold its other pages
        log.warning("the corrections of a page could not be read, so its preview names none", exc_info=True)
        return ()


def notice(corrections: Iterable[Correction], quoted: str, *, keep_stated: bool = False) -> str:
    """What a preview that shows `quoted` owes its reader: the lead-in and the text that holds now, or empty.

    A correction of what `quoted` states comes first, then the newest. One whose text `quoted` already
    states, without the text it replaced, is left out, unless `keep_stated`.
    """
    said = _folded(quoted)
    stated: dict[str, None] = {}
    others: dict[str, None] = {}
    for correction in reversed(tuple(corrections)):
        if correction.replaced and _folded(correction.replaced) in said:
            stated.setdefault(correction.current)
        elif keep_stated or _folded(correction.current) not in said:
            others.setdefault(correction.current)
    texts = [*stated, *(text for text in others if text not in stated)]
    if not texts:
        return ""
    shown = cut(texts[0], NOTICE_MAX_CHARS)
    count = 1
    for text in texts[1:len(stated)]:
        if len(shown) + len(text) + 2 > NOTICE_MAX_CHARS:
            break
        shown = f"{shown}; {text}"
        count += 1
    left = len(texts) - count
    return f"{LEAD_IN}{shown} (+{left} more)" if left else LEAD_IN + shown


def noted(text: str, mark: str, limit: int) -> str:
    """`text` with the notice `mark` after it, in at most `limit` characters.

    Where both do not fit, the text gives way down to a third of the room, and then the notice. Without a
    notice the text comes back as it is. The native engine has the same rule (`links.rs`).
    """
    if not mark:
        return text
    if not text:
        return cut(mark, limit)
    room = limit - len(mark) - 1
    if len(text) > room:
        room = max(room, min(len(text), limit // 3))
        mark = cut(mark, limit - room - 1)
        text = cut(text, room)
    return f"{text} {mark}"


def cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending after a whole word with a mark, never inside a `[[link]]`."""
    from . import working_set_state

    if len(text) <= limit:
        return text
    kept = text[: max(limit - 1, 0)]
    kept = kept.rpartition(" ")[0] or kept
    return working_set_state.without_open_link(kept).rstrip() + "…"


def _words(content: str, path: str) -> str:
    """A unit's text on one line, without origin carriers and links: a preview is shared by every caller."""
    from . import provenance
    from .governance import egress

    return " ".join(egress.without_wikilinks(provenance.withheld_prose(content, owner_path=path)).split())


def _folded(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(".")


def _names_a_replacement(body: str, registry: relation_registry.RelationRegistry) -> bool:
    """Whether the text holds any spelling of a relation that replaces, as the registry declares them."""
    keys = registry.keys_with("replaces")
    spellings = keys | {alias for alias, key in registry.aliases.items() if key in keys}
    text = body.lower().replace("-", "_").replace(" ", "_")
    return any(spelling in text for spelling in spellings)
