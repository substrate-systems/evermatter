"""Whether a stored text may be shown while the owner has a folder closed.

A text is shown only when every page that it can belong to is known and open. A page is known by its id, or by a path
at which it stands now and which no other page has left. What leads to no such page is not shown, so a spelling, a
move or a store that nobody thought of here keeps a text back and never lets it out.
"""

from __future__ import annotations

import codecs
import json
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from urllib.parse import unquote

from .. import kbdir
from ..stored_words import StoredWords
from . import folders
from .folders import CLOSED, HOMELESS, MEMORY, File, Places
from .letters import fold
from .passages import HEADER_RE, TITLE_RE, identities
from .ties import (
    LOG_HEADING_RE,
    NOT_IN_PATH_RE,
    UUID_RE,
    WIKILINK_RE,
    Name,
    Names,
    ends,
    mark,
    plain_name,
)
from .unpack import Field, Piece

#: A page's header stands in its first bytes. One that does not end there is read as far as a page can be read.
_HEAD_BYTES = 64 * 1024
_LONG_HEAD_BYTES = 8 * 1024 * 1024
_MOVED_RE = re.compile(r"\s(?:→|->)\s")
_MARKDOWN_LINK_RE = re.compile(r"\]\([ \t]*+<?([^()<>\n]{1,400})")
_CODE_RE = re.compile(r"`([^`\n]{1,400})`")
_ELSEWHERE_RE = re.compile(r"(?i)(?:https?|mailto):")
_WORD_RE = re.compile(r"\w+")
#: What can stand around a path in a sentence.
_AROUND = ".,;:!?*_"
#: A written path with spaces can start this many words before the one with the slash, and end as many after it.
_WORDS_BESIDE = 8
#: The words of a page's name that are compared.
_NAME_WORDS = 16
_VALUE_CHARS = 1000


@dataclass(frozen=True, slots=True)
class Header:
    """What the header of a page says of its place. It outlives a call, so paths and titles are kept as digests."""

    look: object
    ids: frozenset[str] = frozenset()
    #: Its title and the paths that the page has left.
    left: tuple[Name, ...] = ()
    #: The title and the names of those paths, as a sentence says them.
    called: tuple[int, ...] = ()
    #: The original whose page it is.
    original: int = 0
    read: bool = True


@dataclass(slots=True)
class _Index:
    """Where everything stands in one call. Bin entries stand nowhere, but what they left is known."""

    files: set[str] = field(default_factory=set)
    folders: set[str] = field(default_factory=set)
    ids: dict[str, set[str]] = field(default_factory=dict)
    #: By the digest of a path that was left, and of a bare name: the places of the pages it can mean.
    left: dict[int, set[str]] = field(default_factory=dict)
    names: dict[int, set[str]] = field(default_factory=dict)
    originals: dict[int, set[str]] = field(default_factory=dict)
    #: The present and earlier paths of the files in closed folders, their names in a sentence, and those folders.
    closed: Names = field(default_factory=Names)
    called: set[int] = field(default_factory=set)
    roots: list[str] = field(default_factory=list)
    inside: re.Pattern[str] | None = None
    #: The header of a closed page cannot be read, so any path can be one that this page has left.
    blind: bool = False


class Homes:
    """One call's view of the pages and of the access rule. `known` keeps between calls what a page's header said."""

    def __init__(self, places: Places, known: dict[int, Header], look: Callable[[], object]) -> None:
        from .. import access

        self._places, self._known, self._look = places, known, look
        self._open: Callable[[str], bool] | None = lambda _path: False
        try:
            self._open = access.indexable_filter(places.vault_root)[1]
        except (OSError, ValueError):
            pass  # a rule that cannot be read closes everything
        self.closed = self._open is not None
        self._answers: dict[str, bool] = {}
        self._learned: _Index | None = None
        self._judged: dict[tuple[int, ...], str] = {}
        #: What the record of a rebuilt layout says of earlier paths, once it was asked.
        self._moved: tuple[object] | None = None

    def withheld(
        self, file: File, words: StoredWords | None, pieces: Sequence[Piece], *, entry: str = "", looked_up: Iterable[str] = (),
        whole: Callable[[], Iterable[Sequence[Piece] | None]] = lambda: (None,),
    ) -> str:
        """Why the text is not shown now; empty when it is. Every way to show a text asks here, and nothing else decides it.

        `whole` gives every text of the file, and None for one that cannot be read.
        """
        if not self.closed:
            return ""
        if words is not None:
            leads = [value for name in words.home.fields for value in _values(pieces, name)]
            leads += words.home.named(file.rel) if words.home.named is not None else ()
            others = [piece.text for piece in pieces if len(piece.text) <= _VALUE_CHARS and "\n" not in piece.text]
            if words.home.every:
                if any(self._leads_to_closed(piece.text) for piece in pieces):
                    return CLOSED
                leads += filter(_is_reference, others)
            # Beside the id of its page a store can keep a path that it no longer uses. Such a path can only close.
            ids, paths = [], []
            for value in looked_up:
                (ids if _is_id(value) else paths).append(value)
            leads += ids
            (others if any(map(self._by_id, ids)) else leads).extend(paths)
            own = {home for lead in leads for home in self._by_id(lead)}
            closed = [CLOSED for other in others if ("/" in other or UUID_RE.fullmatch(other)) and self._judge(other) == CLOSED]
            return _worst([*(self._judge(lead, own) for lead in leads), *closed])
        listed = bool(entry) and folders.is_list(file)
        if folders.in_bin(file) and ((verdict := self._of_bin(file, pieces, whole)) or not listed):
            return verdict
        if listed:
            return _worst(self._named_in(entry, pieces, file))
        pages = self.learn().originals.get(mark(file.rel), ())
        if any(map(self._is_closed, (file.rel, *pages))):
            return CLOSED
        return "" if pages or folders.kind(file) == "page" else self._of_whole(file, whole)

    def unnamed(self, file: File) -> tuple[str, str]:
        """Why a reply may not say the name of a file, and the folder that it names instead; both empty when it may."""
        if not self.closed:
            return "", ""
        parts, words = file.rel.split("/"), self._places.words(file)
        if file.folder.role == MEMORY and self._is_closed(file.rel):
            root = next(number for number in range(1, len(parts) + 1) if self._is_closed("/".join(parts[:number])))
            return CLOSED, "/".join(parts[:root] if root < len(parts) or file.directory else parts[:-1]) or "."
        if folders.in_bin(file) and (why := self._of_bin_path(file, self.learn())):
            return why, _trash()
        if words is not None and words.home.named is not None and (why := _worst(map(self._judge, words.home.named(file.rel)))):
            return why, parts[0] if len(parts) > 1 else "."
        return "", ""

    def _is_closed(self, path: str) -> bool:
        if path not in self._answers:
            try:
                self._answers[path] = self._open is not None and not self._open(path)
            except Exception:  # noqa: BLE001 - a name that the access rule cannot judge stays closed
                self._answers[path] = True
        return self._answers[path]

    # What one lead means.

    def _by_id(self, lead: str) -> set[str]:
        """Where the page stands that a reference or an id names."""
        found = UUID_RE.search(lead) if _is_id(lead) else None
        return set() if found is None else self.learn().ids.get(found[0].lower(), set())

    def _judge(self, lead: str, own: Iterable[str] = (), base: str = "") -> str:
        """Whether a lead means one known and open page; `own` are the places of the pages that ids beside it name."""
        index, lead = self.learn(), lead.strip("[] \n").partition("|")[0].strip()
        homes = {home for identity in UUID_RE.findall(lead) for home in index.ids.get(identity.lower(), ())} if _is_id(lead) else ()
        if homes or "://" in lead:
            return CLOSED if any(map(self._is_closed, homes)) else "" if self._by_id(lead) else HOMELESS
        path = lead.partition("#")[0].strip().removeprefix(f"{self._places.vault_root.as_posix()}/").rstrip("/")
        if not path:
            return HOMELESS
        starts = dict.fromkeys((path, kbdir.managed_join(path), *([posixpath.normpath(f"{base}/{path}")] if base else ())))
        forms = [form for start in starts for form in (start, f"{start}.md")]
        if "/" in path:
            stand = {form for form in forms if form in index.files} or {form for form in forms if form in index.folders}
            meant = {home for form in forms for home in index.left.get(mark(plain_name(form)), ())}
            # With its id beside it, a path that the page itself has left is known too.
            known = len(stand) == 1 or bool(own and meant and not stand)
            known = known and meant <= {*stand, *own} and bool(own or not index.blind)
        else:
            stand = meant = index.names.get(mark(plain_name(path)), set())
            known = len(stand) == 1 and not index.blind and next(iter(stand)).rpartition("/")[2] in (path, f"{path}.md")
        if any(map(self._is_closed, (*forms, *stand, *meant))):
            return CLOSED
        if known:
            return ""
        return CLOSED if index.closed.same_path(ends(plain_name(path.lstrip("./")))) else HOMELESS

    # What a whole text names.

    def _named_in(self, entry: str, pieces: Sequence[Piece], file: File) -> Iterator[str]:
        """The verdict on each page that an entry of a log or a line of a list names."""
        links = [found for pattern in (LOG_HEADING_RE, WIKILINK_RE, _MARKDOWN_LINK_RE, _CODE_RE) for found in pattern.finditer(entry)]
        for found in links:
            for name in _MOVED_RE.split(found[1]):
                if not _ELSEWHERE_RE.match(name.strip()):
                    yield self._judge(unquote(name).partition("|")[0], base=posixpath.dirname(file.rel))
        # A link that none of the patterns reads can lead anywhere.
        for sign, pattern in (("[[", WIKILINK_RE), ("](", _MARKDOWN_LINK_RE)):
            if entry.count(sign) != sum(found.re is pattern for found in links):
                yield HOMELESS
        rest, read = [], 0
        for start, end in sorted(found.span() for found in links):
            rest += entry[read:start], " " * (end - max(read, start))
            read = max(read, end)
        for spellings in _written("".join((*rest, entry[read:]))):
            verdicts = set(map(self._judge, spellings))
            yield CLOSED if CLOSED in verdicts else "" if "" in verdicts else HOMELESS
        yield from map(self._judge, UUID_RE.findall(entry))
        if self._says_a_closed_name(entry) or any(self._leads_to_closed(piece.text) for piece in pieces):
            yield CLOSED

    def _says_a_closed_name(self, text: str) -> bool:
        called = self.learn().called
        words = _WORD_RE.findall(fold(text)) if called else []
        return any(
            mark(" ".join(words[start:end])) in called
            for start in range(len(words)) for end in range(start + 1, min(len(words), start + _NAME_WORDS) + 1)
        )

    def _leads_to_closed(self, text: str) -> bool:
        """Whether one id, path or link in a text leads to a page in a closed folder."""
        index = self.learn()
        plain = fold(text).replace("\\", "/")
        self._look()
        if index.inside is not None and index.inside.search(plain):
            return True
        if any(self._is_closed(home) for identity in UUID_RE.findall(plain) for home in index.ids.get(identity, ())):
            return True
        for number, spellings in enumerate((
            *((found[1],) for pattern in (WIKILINK_RE, _MARKDOWN_LINK_RE) for found in pattern.finditer(text)),
            *_written(text, index.closed.files),
        )):
            if not number % 1024:
                self._look()
            if any(mark(plain_name(spelling.partition("#")[0]).rpartition("/")[2]) in index.closed.files for spelling in spellings) and (
                CLOSED in map(self._judge, spellings)
            ):
                return True
        return False

    def _of_whole(self, file: File, whole: Callable[[], Iterable[Sequence[Piece] | None]]) -> str:
        """The verdict on a file that nobody vouches for: all of it is asked, also the parts that hold no wording."""
        if file.address not in self._judged:
            verdict = ""
            for pieces in whole():
                if pieces is None:
                    verdict = HOMELESS
                elif any(self._leads_to_closed(piece.text) for piece in pieces):
                    verdict = CLOSED
                    break
            self._judged[file.address] = verdict
        return self._judged[file.address]

    # The bin.

    def _of_bin(self, file: File, pieces: Sequence[Piece], whole: Callable[[], Iterable[Sequence[Piece] | None]]) -> str:
        verdict = self._of_bin_path(file, self.learn())
        # Its side file also keeps lines of the pages that linked to it.
        beside = [self._judge(value) for value in _values(pieces, "inbound_links.path")]
        if verdict or any(beside):
            return verdict or _worst(beside)
        return "" if file.rel.endswith(".md") or beside else self._of_whole(file, whole)

    def _of_bin_path(self, file: File, index: _Index) -> str:
        """A bin entry goes with the path it left, and with each page that has its id or has left that path."""
        homes = self._old_places(file, index)
        if homes is None:
            return HOMELESS
        return CLOSED if any(map(self._is_closed, homes)) else ""

    def _old_places(self, file: File, index: _Index) -> set[str] | None:
        from .. import trash_metadata

        old = _old_path(file)
        if old is None:
            return None
        # The side file goes with its entry.
        name, side, _end = file.path.name.partition(trash_metadata.METADATA_SUFFIX)
        page = self._places.file((*file.address[:-1], mark(name))) if side else file
        ids = self._header(page).ids if page is not None and page.rel.endswith(".md") and page.regular else ()
        return {old, *(home for identity in ids for home in index.ids.get(identity, ())),
                *index.left.get(mark(plain_name(old)), ()), *index.left.get(mark(plain_name(kbdir.managed_join(old))), ())}

    # What stands where.

    def learn(self) -> _Index:
        """Where each page stands now and what it has left. Only a page that is new or changed is opened."""
        from .. import access

        if self._learned is None:
            index = _Index()
            for file in self._places.walk(frozenset(), bool):
                if file.folder.role != MEMORY:
                    break
                self._add(index, file)
            # A closed folder that is gone or empty is still named by the rule.
            index.roots += map(kbdir.managed_join, access._load_config(self._places.vault_root)["excluded"])
            index.closed.add([ends(plain_name(root.rstrip("/"))) for root in index.roots])
            index.inside = _inside(index.roots)
            self._learned = index
        return self._learned

    def _add(self, index: _Index, file: File) -> None:
        closed, binned = self._is_closed(file.rel), folders.in_bin(file)
        if closed and not (index.roots and file.rel.startswith(f"{index.roots[-1]}/")):
            index.roots.append(file.rel)
        if file.directory:
            index.folders.add(file.rel)
            return
        page = file.rel.lower().endswith(".md")
        # A folder that could not be listed is a file here that cannot be read.
        header = self._header(file) if page and file.regular else Header(None, read=file.regular or not (page or file.path.is_dir()))
        home = _old_path(file) if binned else file.rel
        closed = closed or (home is not None and self._is_closed(home))
        index.blind = index.blind or (closed and not header.read)
        if home is None:
            return
        if not binned:
            index.files.add(file.rel)
            index.names.setdefault(mark(plain_name(file.path.name)), set()).add(file.rel)
            for identity in header.ids:
                index.ids.setdefault(identity, set()).add(file.rel)
            if header.original:
                index.originals.setdefault(header.original, set()).add(file.rel)
        for name in header.left:
            index.left.setdefault(name[0], set()).add(home)
            index.names.setdefault(name[-1], set()).add(home)
        # Each folder has a list and a log of its own, whose names say nothing.
        if closed and not folders.is_list(file):
            index.closed.add([*header.left, ends(plain_name(home))])
            index.called.update((*header.called, _called(home)))

    def identities(self, file: File) -> frozenset[str]:
        return self._header(file).ids

    def _header(self, file: File) -> Header:
        from .. import relayout_record

        if self._moved is None:
            try:
                self._moved = (relayout_record.load(self._places.vault_root) or None,)
            except (OSError, ValueError):
                self._moved = (None,)
        key, closed = mark(repr(file.address)), self._is_closed(file.rel)
        look = file.look, closed, mark(repr(self._moved))
        if key not in self._known or self._known[key].look != look:
            self._look()
            self._known[key] = _read_header(file, look, self._moved[0], closed=closed)
        return self._known[key]


def _read_header(file: File, look: object, moved: object, *, closed: bool) -> Header:
    """The header of a page, parsed only where a plain look at it cannot tell what it says."""
    from .. import memory_refs, originals, page_lineage

    try:
        with folders.opened(file) as stream:
            data = stream.read(_HEAD_BYTES)
            header = HEADER_RE.match(data.decode("utf-8-sig", "replace"))
            if header is None and data.removeprefix(codecs.BOM_UTF8).startswith(b"---"):
                header = HEADER_RE.match((data + stream.read(_LONG_HEAD_BYTES)).decode("utf-8-sig", "replace"))
    except OSError:
        return Header(look, read=False)
    if header is None:
        return Header(look)
    ids, original, front = identities(header[1]), "", {}
    if closed or page_lineage.may_hold_lineage(header[1].encode()) or any(
        key in header[1] for key in (*originals.SCALAR_POINTERS, originals.NESTED_PATH_KEY)
    ):
        try:
            front, block = page_lineage.read_front(f"{header[0]}\n")
            own = memory_refs.read_identity(front).id
            original = originals.bound_path(front) or ""
        except Exception:  # noqa: BLE001 - whatever a stored header makes its reader raise, it cannot be read
            block, own = False, None
        if not block:
            return Header(look, frozenset(ids), read=False)
        ids |= {own} if own else set()
    left = list(page_lineage.iter_claims(file.rel, front, next(iter(ids), None), moved))
    if (title := TITLE_RE.search(header[1])) is not None and (name := title[1].strip().strip("\"'")):
        left.append(name.replace("/", " "))
    return Header(look, frozenset(ids), tuple(ends(plain_name(name)) for name in left), tuple(map(_called, left)),
                  mark(original) if original else 0)


def _worst(verdicts: Iterable[str]) -> str:
    """One verdict for a text with several leads. One without any is not known."""
    found = set(verdicts)
    return CLOSED if CLOSED in found else HOMELESS if HOMELESS in found or not found else ""


def _called(path: str) -> int:
    """The name of a file as a sentence can say it, whatever stands between its words."""
    return mark(" ".join(_WORD_RE.findall(plain_name(path).rpartition("/")[2])[:_NAME_WORDS]))


def _inside(roots: Iterable[str]) -> re.Pattern[str] | None:
    """Finds a path into one of the closed folders in a folded text, from the managed folder on or from above it."""
    ways = []
    for root in dict.fromkeys(fold((kbdir.managed_split(root) or root).strip("/").removesuffix(".md")) for root in roots):
        name = re.escape(root)
        # The name of one folder can be any word, so it counts with a slash beside it, or as a whole value.
        ways.append(rf"(?<!\w){name}(?!\w)" if "/" in root else rf"(?<!\w){name}/|/{name}(?!\w)|\A\W*+{name}\W*+\Z")
    return re.compile("|".join(ways)) if ways else None


def _written(text: str, files: set[int] | None = None) -> Iterator[list[str]]:
    """The paths and file names that stand in a text, each with every spelling it can have when it holds spaces.

    With `files`, the digests of file names, only the paths that end with one of them.
    """
    for part in NOT_IN_PATH_RE.split(text):
        part = part.replace("\\", "/")
        if "/" not in part and ".md" not in part.lower():
            continue
        words = part.split()
        for number, word in enumerate(words):
            bare = word.strip(_AROUND)
            if not ("/" in bare or bare.lower().endswith(".md")) or not any(map(str.isalpha, bare)) or _ELSEWHERE_RE.match(bare):
                continue
            last = min(len(words), number + _WORDS_BESIDE) if "/" in bare else number + 1
            stops = [stop for stop in range(number + 1, last + 1) if files is None or "/" not in bare or mark(
                plain_name(" ".join(words[number:stop]).strip(_AROUND)).rpartition("/")[2]) in files]
            yield [" ".join(words[start:stop]).strip(_AROUND) for start in range(max(0, number - _WORDS_BESIDE), number + 1) for stop in stops]


def _is_id(text: str) -> bool:
    """Whether a lead is the id of a page or a reference with one, and no path."""
    return "://" in text or UUID_RE.fullmatch(text) is not None


def _is_reference(text: str) -> bool:
    """Whether a value is as a whole a reference to a page or the path of a file."""
    _name, dot, ending = text.rpartition("/")[2].rpartition(".")
    return not _ELSEWHERE_RE.match(text) and (
        "://memory/" in text or text.endswith(".md") or bool("/" in text and dot and ending.isalnum() and ending[0].isalpha()))


def _values(pieces: Iterable[Piece], name: str) -> Iterator[str]:
    """The texts of one field, named with a dot before each field inside another one."""
    names = name.split(".")[::-1]
    for piece in pieces:
        at: Field | None = piece.where
        for expected in names:
            # An entry of a list and a packed part have no name of their own.
            while at is not None and at.name.startswith((" ", ",")):
                at = at.parent
            if at is None or at.name != expected:
                break
            at = at.parent
        else:
            if at is None:
                yield piece.text


def _trash() -> str:
    from .. import trash_metadata

    return kbdir.managed_join(trash_metadata.TRASH_SUBPATH)


def _old_path(file: File) -> str | None:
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
            return f"{recorded}/{below}".rstrip("/")
        below, rel, path = f"{path.name}/{below}", rel.rpartition("/")[0], path.parent
    return None
