"""Why a part of a recall is in it: the `because` of each note lead, rule in force, position and followed link.

`attach` runs on the packet that the release guard returned, so a reason can name only what the reply already holds,
and it takes no room from the blocks, whose budgets are spent by then. `context_task.pin` digests the task context
after it. The native engine follows this module in `recall/because.rs`.

A reason that nothing here can establish is left out. `close` is never sent: no floor is stored with the encoder, and
the band that reaches a page by meaning is measured anew for each message. `standing` is never sent either: no rule in
force has a field that declares it for every conversation or for an act.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import bm25, context_refs, request_budget, working_set_index, working_set_resolve

log = logging.getLogger(__name__)

#: How many shared words a reason names: the message's first ones.
MOST_WORDS = 8


def attach(
    vault_root: Path, packet: dict[str, Any], *, turn: str, focus: str, anchors: Sequence[Any], whole: bool,
) -> None:
    """Put `because` on the parts of `packet`. A failure leaves every part as it was.

    `whole` says that nothing is withheld from the caller. Only then are `anchors`, a page's other names and the words
    of its text read: for any other caller a reason comes from what the reply shows.
    """
    try:
        found = _Reasons(
            Path(vault_root), packet, turn=turn, focus=focus, anchors=anchors if whole else (), whole=whole
        ).all()
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a reason never costs the reply
        log.debug("recall reasons unavailable", exc_info=True)
        return
    for item, because in found:
        item["because"] = because


class _Message:
    """The words of the turn and of its focus, each text on its own."""

    def __init__(self, *texts: str) -> None:
        self.texts = [working_set_resolve.analyze_turn(text) for text in texts if text]
        said = dict.fromkeys(
            working_set_index.fold_possessive(token) for text in self.texts for token in text.tokens
            if token not in working_set_index.STOPWORDS
        )
        self.words = [
            (word, units) for word in said
            if word not in working_set_index.STOPWORDS and (units := bm25.token_units(word, query=True))
        ]

    def naming(self, names: Iterable[str]) -> str | None:
        """The words that say one of `names` in full and inside one clause."""
        for name in names:
            words = working_set_index.tokens_of(working_set_index.normalize(name))
            if all(word in working_set_index.STOPWORDS for word in words):
                continue
            for text in self.texts:
                for start, end in working_set_resolve._phrase_spans(text.tokens, words):  # noqa: SLF001
                    if not any(start < at < end for at in text.run_breaks):
                        return " ".join(text.tokens[start:end])
        return None

    def shared(self, *texts: Any, stems: Iterable[str] = ()) -> dict[str, Any] | None:
        """The reason `words`, when the message shares some with `texts` or with the stems of a page."""
        held = set(stems)
        for text in texts:
            held.update(bm25.tokenize(str(text or "")))
        words = [
            word for word, units in self.words
            if all(bm25.unit_present(unit, held) for unit in units)
        ][:MOST_WORDS]
        return {"reason": "words", "of": words} if words else None


@dataclass(frozen=True, slots=True)
class _Page:
    """A page that the reply leads with, by the reference that the reply shows, and the words that name it."""

    shown: str
    path: str
    named: str | None


class _Reasons:
    def __init__(
        self, vault_root: Path, packet: Mapping[str, Any], *, turn: str, focus: str, anchors: Sequence[Any], whole: bool,
    ) -> None:
        self.message = _Message(turn, focus)
        self.candidates = _items(packet, "task_context", "candidates")
        self.rules = _items(packet, "standing_rules", "items")
        self.positions = _items(packet, "positions", "items")
        #: Each lead with its reference and its path.
        self.leads = [
            (item, _ref(item.get("ref")), str(item.get(key) or ""))
            for items, key in ((_items(packet, "turn_slice", "items"), "path"), (self.candidates, "source_ref"))
            for item in items
        ]
        paths = {path for _item, _ref, path in self.leads if path}
        aliases: dict[str, list[str]] = {path: _aliases(vault_root, path) for path in paths} if whole else {}
        #: The pages that each lead is linked to, of those that the activation index holds.
        self.beside: dict[str, set[str]] = {}
        for row in anchors:
            if row.path in paths:
                aliases[row.path].extend(sorted(row.aliases))
                self.beside.setdefault(row.path, set()).update(row.neighbourhood)
        self.pages: dict[str, _Page] = {}
        for item, ref, path in self.leads:
            if ref not in self.pages:
                names = (str(item.get("title") or ""), *aliases.get(path, ()))
                self.pages[ref] = _Page(
                    context_refs.emitted(str(item.get("ref") or "")), path, self.message.naming(names),
                )
        self.named = [(ref, page.path) for ref, page in self.pages.items() if page.named is not None]
        #: The links that the reply lists, by the references of both ends.
        self.links = {
            (_ref(item.get("ref")), _ref(link.get("target_ref"))) for item in self.candidates for link in _links(item)
        }
        self.stems = _page_stems(vault_root, paths) if whole and paths and self.message.words else {}

    def all(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        shared = self.message.shared
        found: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        for item, ref, path in self.leads:
            found.append((item, self._reason(ref, "", lambda item=item, path=path: shared(
                item.get("title"), item.get("description"), stems=self.stems.get(path, ()),
            ))))
        for item in self.candidates:
            for link in _links(item):
                title = str(link.get("title") or "")
                found.append((link, self._reason(
                    _ref(link.get("target_ref")), title, lambda title=title: shared(title), lead=_ref(item.get("ref")),
                )))
        for item in self.rules:
            # The flag says that the message reached the rule by its own words, and not by its page alone.
            found.append((item, self._reason(
                _ref(item.get("page_ref")), str(item.get("title") or ""),
                lambda item=item: shared(item.get("text")) if item.get("shares_turn_terms") else None,
            )))
        for item in self.positions:
            found.append((item, self._reason(
                _ref(str(item.get("ref") or "").partition("#")[0]), str(item.get("title") or ""),
                lambda item=item: shared(item.get("title"), item.get("text")),
            )))
        return [(item, because) for item, because in found if because is not None]

    def _reason(
        self, ref: str, title: str, words: Callable[[], dict[str, Any] | None], *, lead: str = "",
    ) -> dict[str, Any] | None:
        """The strongest reason for what stands on the page `ref`, which the reply may or may not lead with.

        `lead` is the lead that lists it as a link, which speaks for it before any other."""
        page = self.pages.get(ref)
        named = page.named if page is not None else None
        if named is None and title:
            named = self.message.naming((title,))
        if named is not None:
            return {"reason": "named", "of": named}
        # A page without an identity goes by its path.
        path = page.path if page is not None else ref
        for other, other_path in sorted(self.named, key=lambda one: one[0] != lead):
            if other != ref and (
                (other, ref) in self.links
                or (ref, other) in self.links
                or path in self.beside.get(other_path, ())
                or other_path in self.beside.get(path, ())
            ):
                return {"reason": "belongs", "of": self.pages[other].shown}
        return words()


def _items(packet: Mapping[str, Any], block: str, key: str) -> list[dict[str, Any]]:
    held = packet.get(block)
    items = held.get(key) if isinstance(held, Mapping) else None
    return [item for item in items or () if isinstance(item, dict)]


def _links(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [link for link in item.get("links") or () if isinstance(link, dict)]


def _ref(value: Any) -> str:
    """The page that `value` refers to. One without an identity goes by its path, which a unit's reference encodes."""
    text = str(value or "")
    path = context_refs.parse_ref(text, context_refs.VAULT)
    return context_refs.emitted(text) if path is None else unquote(path)


def _aliases(vault_root: Path, path: str) -> list[str]:
    """The other names in a page's front matter. None when one of them is a day, which no store tells from text."""
    from . import find

    page = find._CACHE.get(vault_root / path, vault_root)  # noqa: SLF001
    names = (page.frontmatter.get("aliases") if page is not None else None) or ()
    names = [names] if isinstance(names, str) else list(names) if isinstance(names, (list, tuple)) else [names]
    return [] if any(not isinstance(name, str) or _dated(name) for name in names) else names


def _dated(text: str) -> bool:
    if text[4:5] != "-" or text[7:8] != "-":
        return False
    try:
        date.fromisoformat(text[:10])
    except ValueError:
        return False
    return True


def _page_stems(vault_root: Path, paths: Iterable[str]) -> Mapping[str, frozenset[str]]:
    from . import lexstore

    return lexstore.page_stems(vault_root, paths)
