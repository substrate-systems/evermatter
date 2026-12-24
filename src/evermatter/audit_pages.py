"""The parsed pages of one corpus read, held so that a check has one page in hand at a time.

An audit runs some thirty checks over the same pages. Held as page objects, the whole corpus stays in memory
until the last check is done, beside the resident semantic corpus, which holds the same text. `HeldPages` keeps
each page's fields in a row instead and makes the page again when a check comes to it. It is one read of the
corpus all the same: every check sees the bytes that the read saw, whatever changes on disk meanwhile.

A check reads the pages in order (`for page in pages`), in path order (`in_path_order`), or by path (`by_path`),
and keeps what it needs of a page, not the page. All three take a plain list of pages too.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import fields
from pathlib import Path
from typing import Any

from .find_types import ParsedPage

_FIELDS = tuple(item.name for item in fields(ParsedPage) if item.name not in ("path", "body"))


class HeldPages(Collection[ParsedPage]):
    """The pages of one corpus read, each made anew for whoever asks for it.

    Two reads of one page give equal pages that share their frontmatter and are not the same object, so
    nothing set on a page outlives the check that set it.
    """

    __slots__ = ("_at", "_rows")

    def __init__(self) -> None:
        self._rows: list[tuple[Path | None, str, int, tuple[Any, ...]]] = []
        self._at: dict[str, int] = {}

    def append(self, page: ParsedPage, resident: str | None = None) -> None:
        """Hold `page`. `resident` is text of the page that is in memory already: when it is the body, it is shared."""
        body, start = page.body, 0
        # The resident text can still open with the blank line that a parsed page drops.
        if resident is not None and resident.endswith(body):
            start = len(resident) - len(body)
            body = resident
        # The path is the root and the relative path again, unless a caller spelled it some other way.
        derived = page.vault_root is not None and str(page.vault_root / page.rel_path) == str(page.path)
        self._at[page.rel_path] = len(self._rows)
        self._rows.append(
            (None if derived else page.path, body, start, tuple(getattr(page, name) for name in _FIELDS))
        )

    def _page(self, index: int) -> ParsedPage:
        path, body, start, values = self._rows[index]
        named = dict(zip(_FIELDS, values, strict=True))
        if path is None:
            path = named["vault_root"] / named["rel_path"]
        return ParsedPage(path=path, body=body[start:], **named)

    def __iter__(self) -> Iterator[ParsedPage]:
        for index in range(len(self._rows)):
            yield self._page(index)

    def __len__(self) -> int:
        return len(self._rows)

    def __contains__(self, page: object) -> bool:
        return isinstance(page, ParsedPage) and self.named(page.rel_path) == page

    def paths(self) -> Iterator[str]:
        return iter(self._at)

    def named(self, rel_path: str) -> ParsedPage | None:
        index = self._at.get(rel_path)
        return None if index is None else self._page(index)


class _ByPath(Mapping[str, ParsedPage]):
    """`{page.rel_path: page}` over held pages, or over those of `paths`, in the order given."""

    __slots__ = ("_pages", "_paths")

    def __init__(self, pages: HeldPages, paths: Iterable[str]) -> None:
        self._pages = pages
        self._paths = dict.fromkeys(paths)

    def __getitem__(self, path: str) -> ParsedPage:
        page = self._pages.named(path) if path in self._paths else None
        if page is None:
            raise KeyError(path)
        return page

    def __contains__(self, path: object) -> bool:
        return path in self._paths

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)


def by_path(pages: Iterable[ParsedPage], paths: Collection[str] | None = None) -> Mapping[str, ParsedPage]:
    """`{page.rel_path: page}` over `pages`, or over the pages of `paths` alone."""
    if isinstance(pages, HeldPages):
        return _ByPath(pages, pages.paths() if paths is None else paths)
    held = {str(page.rel_path): page for page in pages}
    return held if paths is None else {path: held[path] for path in paths}


def in_path_order(pages: Iterable[ParsedPage]) -> Iterable[ParsedPage]:
    """`pages` sorted by `rel_path`, which can be read more than once."""
    if isinstance(pages, HeldPages):
        return _InOrder(pages)
    return sorted(pages, key=lambda page: page.rel_path)


class _InOrder(Sequence[ParsedPage]):
    __slots__ = ("_order", "_pages")

    def __init__(self, pages: HeldPages) -> None:
        self._pages = pages
        self._order = sorted(pages.paths())

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(len(self)))]
        return self._pages.named(self._order[index])

    def __len__(self) -> int:
        return len(self._order)
