"""The correction that a page's short preview owes its reader.

A preview stands for a page in a few words: its authored `summary`, or its first paragraph. A correction
is added further down and the corrected text stays, so a preview built from the top of the page alone keeps
stating the old claim. A preview that states a corrected claim therefore gives the text that holds now beside
its own words. A preview that stands for the whole page and states none of the page's corrected claims only
counts them: the page does not say when its summary was written, so the words can be newer than the
correction. They can also state the old claim in other words, which nothing here sees.

What counts as a correction is only what the page or the store records: a unit whose relation has the
registry behaviour `replaces` and names another unit of the same page
(`working_set_currency.same_page_supersessions`). A later paragraph that names nothing it replaces is an
addition, and nothing here calls it more than that. No date, category or word decides it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import relation_registry

if TYPE_CHECKING:
    from . import semantic_units

log = logging.getLogger(__name__)

#: What stands between a preview's own words and the text that holds now.
LEAD_IN = "Later correction: "
#: What stands for each character of a link's name in words that are compared (`noted`): no page holds it.
UNNAMED = "\0"
#: What a preview says of corrections that it does not quote.
ONE_LINE = "(1 corrected line on this page)"
MORE_LINES = "({} corrected lines on this page)"


@dataclass(frozen=True, slots=True)
class Correction:
    """One replaced text of a page and the text that holds in its place now, both folded for comparison.

    `shown` is what a notice quotes of the text that holds, or empty where it cannot be quoted: without its links it
    would have a hole, or it has an end date, and a row that every caller shares is not made again on that day.
    """

    replaced: str
    current: str
    shown: str

    @classmethod
    def of(cls, replaced: str, current: str, *, quotable: bool = True) -> Correction:
        return cls(_folded(replaced), _folded(current), current if quotable else "")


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
            replaced, _whole = _words(target.content, path)
            current, whole = _words(unit.content, path)
            quotable = whole and bool(current) and not unit.until
            found.append((place[id(unit)], Correction.of(replaced, current, quotable=quotable)))
    return tuple(correction for _at, correction in sorted(found, key=lambda item: item[0]))


def of_page(
    root: Path, path: str, frontmatter: Mapping[str, Any], body: str, *,
    stored: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    registries: dict[str | None, relation_registry.RelationRegistry] | None = None,
) -> tuple[Correction, ...]:
    """A page's corrections, read for the caller that reads the page.

    Nearly every page has none, so the page is parsed only when its text holds a name of a relation that
    replaces, or the store holds such an edge. `stored` is that edge read for several pages at once. A fold of
    many pages gives `registries`, which keeps each registry that it loads, and reads each page that it parses in
    one view of the store. A page whose units cannot be read keeps its preview without a notice, and the log says so.
    """
    from . import semantic_index, unit_edges
    from .governance import egress

    try:
        registry = relation_registry.load_for_page(root, path, frontmatter, kept=registries)
        if stored is None:
            stored = unit_edges.current_supersessions(root, (path,), registry)
        edges = stored.get(path, ())
        if not edges and not _names_a_replacement(body, registry):
            return ()
        with nullcontext() if registries is None else _one_view(root):
            state = semantic_index.selected_parent_index_state(root, path)
        if state.definitions is not None:
            registry = state.definitions.snapshots["relations"].typed
        return of_document(state.document, path, registry, edges)
    except egress.ReaderViewUnavailable:
        raise
    except Exception:  # noqa: BLE001 - one page's units never cost the reply or the fold its other pages
        log.warning("the corrections of a page could not be read, so its preview names none", exc_info=True)
        return ()


@contextmanager
def _one_view(root: Path) -> Iterator[None]:
    """Let the reads inside share one view of a vault that the store serves."""
    from .vault_store import mode, read

    if not mode.store_mode_for_reads(root):
        yield
        return
    with read.snapshot(root) as view, read.pinned(root, view):
        yield


def notice(
    corrections: Sequence[Correction], quoted: str, room: int, *, seen: int | None = None, whole_page: bool = True,
) -> str:
    """What the words `quoted` owe their reader, or empty. The native engine has the same rule (`links.rs`).

    Where they state a replaced text, it is the lead-in and the text that holds now, the newest first, cut to `room`
    characters with the number of the corrections that it leaves out. Otherwise a preview that stands for the whole
    page counts the lines that were corrected, without the ones whose current text it already states. A quoted line
    (`whole_page=False`) stands for itself, so it owes nothing for the rest of its page. Of the folded words the
    reader sees the first `seen` characters, or all: a text that starts behind them is not stated.
    """
    from .governance import egress

    said = _folded(egress.without_wikilinks(quoted)) if corrections else ""
    if not said:
        return ""
    seen = len(said) if seen is None else seen
    owed: list[Correction] = []
    stated: dict[str, str] = {}
    for correction in reversed(corrections):
        if 0 <= _stated_at(said, correction) < seen:
            stated.setdefault(correction.current, correction.shown)
        elif not whole_page or (correction.replaced != correction.current and 0 <= _place_of(said, correction.current) < seen):
            continue
        owed.append(correction)
    texts = [shown for shown in stated.values() if shown]
    if not texts:
        lines = len({correction.replaced for correction in owed})
        return "" if not lines else ONE_LINE if lines == 1 else MORE_LINES.format(lines)
    count = len({correction.current for correction in owed})

    def mark(quote: str, named: int) -> str:
        return f"{LEAD_IN}{quote} (+{count - named} more)" if count > named else LEAD_IN + quote

    quote, named = texts[0], 1
    for text in texts[1:]:
        if len(mark(f"{quote}; {text}", named + 1)) > room:
            break
        quote, named = f"{quote}; {text}", named + 1
    return mark(cut(quote, room - len(mark("", named))), named)


def states_a_replaced_text(corrections: Iterable[Correction], quoted: str) -> bool:
    """Whether the words `quoted` state a claim that the page corrected."""
    from .governance import egress

    said = _folded(egress.without_wikilinks(quoted))
    return any(_stated_at(said, correction) >= 0 for correction in corrections)


def to_row(corrections: Sequence[Correction]) -> str:
    """The corrections as the catalogue keeps them for both engines, empty when there are none."""
    rows = [(correction.replaced, correction.current, correction.shown) for correction in corrections]
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")) if rows else ""


def from_row(text: str) -> tuple[Correction, ...]:
    return tuple(Correction(*row) for row in json.loads(text)) if text else ()


def noted(
    text: str, corrections: Sequence[Correction], limit: int, *, said: str = "", unnamed: str = "", whole_page: bool = True,
) -> str:
    """`text` with its notice after it, in at most `limit` characters, or empty where it owes none.

    The result is the longest start of `text` that has room for its own notice. So a correction is quoted only where
    the claim that it replaced starts inside the words that are shown, and a claim that the cut shortens is still
    stated. Words of a third of the limit always stay, and a quoted correction that does not fit beside them is cut.

    `said` is the text as the page writes it, where `text` is a part of it or shows its links by name. In the second
    case `unnamed` is `text` with `UNNAMED` for each character of such a name, because `said` is compared without its
    links. The native engine has the same rule (`links.rs`).
    """
    from . import working_set_state
    from .governance import egress

    least = cut(text, limit // 3)
    room = limit - len(least) - 1
    if not corrections or not text or room < 1:
        return ""
    words = full = cut(text, limit)
    while True:
        shown = (unnamed or text)[: len(text) if words == text else len(words) - 1].replace(UNNAMED, "")
        # `text` can end inside a link, as a first sentence does. `said` holds nothing of that link.
        seen = len(_folded(egress.without_wikilinks(working_set_state.without_open_link(shown))))
        mark = cut(notice(corrections, said or text, room, seen=seen, whole_page=whole_page), room)
        if mark and len(words) + 1 + len(mark) <= limit:
            return f"{words} {mark}"
        if not mark:
            return "" if words == full else words
        words = max(least, cut(text, len(words) - 1), key=len)


def cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending after a whole word with a mark, never inside a `[[link]]`."""
    from . import working_set_state

    if len(text) <= limit:
        return text
    kept = text[: max(limit - 1, 0)]
    kept = kept.rpartition(" ")[0] or kept
    return working_set_state.without_open_link(kept).rstrip() + "…"


def _words(content: str, path: str) -> tuple[str, bool]:
    """A unit's text on one line, without origin carriers and links, and whether it held no link.

    Every caller shares a preview, so it names no link's target.
    """
    from . import provenance
    from .governance import egress

    prose = provenance.withheld_prose(content, owner_path=path)
    unlinked = egress.without_wikilinks(prose)
    return " ".join(unlinked.split()), unlinked == prose


def _folded(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(" .")


def _stated_at(said: str, correction: Correction) -> int:
    """Where the words first state the replaced text, other than inside the text that holds now, or -1."""
    if correction.replaced and correction.replaced in correction.current:
        said = said.replace(correction.current, UNNAMED * len(correction.current))
    return _place_of(said, correction.replaced)


def _place_of(words: str, text: str) -> int:
    """Where `text` first stands in `words` without a part of a word or a number at either end, or -1."""
    at = words.find(text) if text else -1
    while at >= 0:
        end = at + len(text)
        if not (words[max(at - 1, 0):at].isalnum() and text[0].isalnum()) and not (
            text[-1].isalnum() and words[end:end + 1].isalnum()
        ):
            return at
        at = words.find(text, at + 1)
    return -1


def _names_a_replacement(body: str, registry: relation_registry.RelationRegistry) -> bool:
    """Whether the text holds any spelling of a relation that replaces, as the registry declares them."""
    keys = registry.keys_with("replaces")
    spellings = keys | {alias for alias, key in registry.aliases.items() if key in keys}
    text = body.lower().replace("-", "_").replace(" ", "_")
    return any(spelling in text for spelling in spellings)
