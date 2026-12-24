"""Repair the links to a page that got another name, or that is gone."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .. import obsidian_links, page_lineage, vault
from ..kbdir import managed_relative, managed_split
from . import memory
from .wordings import REMOVED, Wordings


@dataclass(frozen=True, slots=True)
class Names:
    """Every way that a link can name one page: by a path it has or had, by its file name, by a title."""

    paths: frozenset[str] = field(repr=False)
    bare: frozenset[str] = field(repr=False)

    def match(self, target: str) -> bool:
        plain = _key(obsidian_links.without_suffix(target))
        return plain in (self.paths if "/" in plain else self.bare)

    def with_words(self, wordings: Wordings) -> Names:
        """Only the names that a wording stands in: a link by another name still finds the page."""
        return Names(
            frozenset(filter(wordings.stand_in_name, self.paths)), frozenset(filter(wordings.stand_in_name, self.bare)),
        )


def _key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def names(root: Path, paths: Iterable[str], texts: Iterable[str], *, own: Iterable[str] = ()) -> Names:
    """The names of the page that had ``paths`` and ``texts``. ``own`` is where it stands now.

    A bare name that another page answers to as well is no name of this one: such a link was
    ambiguous before, and it may mean the other page.
    """
    known, bare = set(paths), set()
    for text in texts:
        try:
            front, body, _block = vault.parse_frontmatter(text)
        except ValueError:
            continue
        known.update(page_lineage.prior_paths(front, ""))
        title = vault.resolve_display_title(front, body, "")
        if title:
            bare.add(_key(title))
    full = {_key(form) for path in known for form in _forms(path)}
    bare |= {_key(obsidian_links.without_suffix(path.rsplit("/", 1)[-1])) for path in known}
    ours = {*known, *own}
    for rel in memory.pages(root):
        if rel in ours:
            continue
        bare.discard(_key(obsidian_links.without_suffix(rel.rsplit("/", 1)[-1])))
        found = memory.read(root, rel)
        if found is not None and bare:
            front, body, _block = vault.parse_frontmatter(found[0])
            bare.discard(_key(vault.resolve_display_title(front, body, "")))
    return Names(frozenset(full), frozenset(bare))


def _forms(path: str) -> tuple[str, str]:
    plain = obsidian_links.without_suffix(path)
    return plain, managed_relative(plain)


def rewrite(text: str, replace: Callable[[str, str, str], str], known: Names) -> tuple[str, int]:
    """``text`` with ``replace(target, anchor, alias)`` in place of each live link to the page."""
    pieces: list[str] = []
    kept = changed = 0
    for start, end in vault.rewritable_link_ranges(text):
        target, bar, label = text[start + 2 : end - 2].partition("|")
        page, anchor = vault.split_wikilink_target(target)
        if not page or not known.match(page):
            continue
        new = replace(page, anchor, bar + label)
        if new == text[start:end]:
            continue
        embed = not new.startswith("[[") and text[:start].endswith("!") and start > kept
        pieces += (text[kept : start - embed], new)
        kept = end
        changed += 1
    pieces.append(text[kept:])
    return "".join(pieces), changed


def repointed(text: str, known: Names, new_rel: str, wordings: Wordings) -> tuple[str, int]:
    """Every link to the page under its new name, in the form that it was written in."""
    plain = obsidian_links.page_text(new_rel)

    def replace(target: str, anchor: str, alias: str) -> str:
        if "/" not in target:
            named = plain.rsplit("/", 1)[-1]
        else:
            named = plain if managed_split(target) is not None else managed_relative(plain)
        kept_anchor = "" if wordings.stand_in(anchor) else anchor
        kept_alias = "" if wordings.stand_in(alias) else alias
        return f"[[{named}{kept_anchor}{kept_alias}]]"

    return rewrite(text, replace, known)


def unlinked(text: str, known: Names, wordings: Wordings) -> tuple[str, int]:
    """Every link to the page as plain words, or as the fixed words where a wording stood in it."""

    def replace(target: str, anchor: str, alias: str) -> str:
        if wordings.stand_in_name(target) or wordings.stand_in((anchor, alias)):
            return REMOVED
        return alias[1:].strip() or obsidian_links.without_suffix(target.rsplit("/", 1)[-1])

    return rewrite(text, replace, known)
