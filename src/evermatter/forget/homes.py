"""Whether a stored text may be shown while the owner has a folder closed: by where its page or collection stands now."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Sequence

from ..stored_words import StoredWords
from . import folders
from .folders import CLOSED, HOMELESS, MEMORY, File, Places
from .passages import HEADER_RE, identities
from .ties import LOG_HEADING_RE, UUID_RE, WIKILINK_RE, mark, plain_name
from .unpack import Field, Piece

#: A page's header stands in its first bytes.
_HEAD_BYTES = 64 * 1024
_MOVED_RE = re.compile(r" (?:→|->) ")


class Homes:
    """One call's view of the pages and of the access rule. `known` keeps between calls what a page's header said."""

    def __init__(self, places: Places, known: dict[int, tuple[tuple[int, int], frozenset[str]]], look: Callable[[], object]) -> None:
        from .. import access

        self._places, self._known, self._look = places, known, look
        try:
            self.closed = access.indexable_filter(places.vault_root)[1] is not None
        except (OSError, ValueError):
            self.closed = True
        self._pages: dict[str, list[str]] | None = None
        self._closed_names: dict[str, str] = {}

    def withheld(
        self, file: File, words: StoredWords | None, pieces: Sequence[Piece], *, entry: str = "", looked_up: Iterable[str] = (),
    ) -> str:
        """Why the text is not shown now; empty when it is. Every way to show a text asks here, and nothing else decides it.

        A page's id is followed to where that page stands. What names no page that still stands is judged by the
        path that it records.
        """
        if not self.closed:
            return ""
        leads = [*looked_up, *self._leads(file, words, pieces, entry)]
        ids = {found[0].lower() for lead in leads if "/" not in lead or "://" in lead for found in [UUID_RE.search(lead)] if found}
        stand = [path for identity in ids for path in self.pages().get(identity, ())]
        if not ids or any(identity not in self.pages() for identity in ids):
            stand += [lead for lead in leads if "://" not in lead and ("/" in lead or lead.lower().endswith(".md"))]
        if not stand:
            return HOMELESS
        return CLOSED if any(map(self._is_closed, stand)) else ""

    def _is_closed(self, path: str) -> bool:
        path = posixpath.normpath(path.replace("\\", "/"))
        # A link and a log name a page without the ending of its file.
        return self._places.closed(path) or self._places.closed(f"{path}.md")

    def _leads(self, file: File, words: StoredWords | None, pieces: Sequence[Piece], entry: str) -> Iterator[str]:
        if words is not None:
            for name in words.home.fields:
                yield from _values(pieces, name)
            if words.home.named is not None:
                yield from words.home.named(file.rel)
        elif folders.in_bin(file):
            yield from _old_path(file)
            # Its side file also keeps lines of the pages that linked to it.
            yield from _values(pieces, "inbound_links.path")
        else:
            yield file.rel
            for pattern in (LOG_HEADING_RE, WIKILINK_RE) if entry else ():
                for name in (name for found in pattern.finditer(entry) for name in _MOVED_RE.split(found[1].strip())):
                    self.pages()
                    yield name if "/" in name else self._closed_names.get(plain_name(name), file.rel)

    def pages(self) -> dict[str, list[str]]:
        """Where each page stands now, by its id. Only a page that is new or changed is opened."""
        if self._pages is None:
            pages: dict[str, list[str]] = {}
            for file in self._places.walk(frozenset(), bool):
                if file.folder.role != MEMORY:
                    break
                if not file.regular or file.directory or folders.kind(file) != "page":
                    continue
                if self._places.closed(file.rel):
                    self._closed_names[plain_name(file.path.name)] = file.rel
                for identity in self.identities(file):
                    pages.setdefault(identity, []).append(file.rel)
            self._pages = pages
        return self._pages

    def identities(self, file: File) -> frozenset[str]:
        key = mark(repr(file.address))
        if key not in self._known or self._known[key][0] != file.look:
            self._look()
            try:
                with folders.opened(file) as stream:
                    header = HEADER_RE.match(stream.read(_HEAD_BYTES).decode("utf-8-sig", "replace"))
            except OSError:
                header = None
            self._known[key] = file.look, frozenset() if header is None else frozenset(identities(header[1]))
        return self._known[key][1]


def _values(pieces: Iterable[Piece], name: str) -> Iterator[str]:
    """The texts of one field, named with a dot before each field inside another one."""
    names = name.split(".")[::-1]
    for piece in pieces:
        field: Field | None = piece.where
        for expected in names:
            # An entry of a list and a packed part have no name of their own.
            while field is not None and field.name.startswith((" ", ",")):
                field = field.parent
            if field is None or field.name != expected:
                break
            field = field.parent
        else:
            if field is None:
                yield piece.text.strip("[] \n").partition("|")[0]


def _old_path(file: File) -> Iterator[str]:
    """Where a bin entry stood, as the side file of the entry or of the folder around it records it."""
    from .. import trash_metadata

    rel, path, below = file.rel, file.path, ""
    if rel.endswith(trash_metadata.METADATA_SUFFIX):
        rel, path = rel.removesuffix(trash_metadata.METADATA_SUFFIX), path.with_name(path.name.removesuffix(trash_metadata.METADATA_SUFFIX))
    while trash_metadata.TRASH_SUBPATH in rel.split("/")[:-1]:
        try:
            recorded = json.loads(path.with_name(path.name + trash_metadata.METADATA_SUFFIX).read_bytes())["original_path"]
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            recorded = None
        if isinstance(recorded, str):
            yield f"{recorded}/{below}".rstrip("/")
            return
        below, rel, path = f"{path.name}/{below}", rel.rpartition("/")[0], path.parent
