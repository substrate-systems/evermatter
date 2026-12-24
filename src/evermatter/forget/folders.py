"""What a search reads, in which order, and whose text a reply may show."""

from __future__ import annotations

import os
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..stored_words import HELPERS, JOURNALS, LEASES, LOGS, MEMORY, SHARED, StoredWords, declaration
from .ties import mark

#: The name of the places that a search on this computer cannot reach.
HELPERS_ELSEWHERE = "helper files on your other computers"
UNKNOWN = "unknown"
STATE = "state"

#: Why a place is listed without its text.
UNVOUCHED = "a file of this kind can hold a key or a sign-in, so its text is not shown"
SECRET = "the words stand in a key or a token, which is not shown"  # noqa: S105 - a sentence for the reply
CLOSED = "this folder is closed to assistants, so its text is not shown"
HOMELESS = "a folder is closed to assistants and nothing says to which page this text belongs, so it is not shown"
#: The reasons that go when the owner opens the folder.
OF_A_CLOSED_FOLDER = (CLOSED, HOMELESS)
SHARED_ENTRY = "several memories share this place and the entry does not say whose it is, so its text is not shown"
OTHER_MEMORY = "the entry belongs to another memory, so its text is not shown"
ON_ITS_PAGE = "a picture, a recording or a PDF is judged by the text on its own page"
REBUILT = "the program builds this again from your pages and records, so its text is not shown"


@dataclass(frozen=True, slots=True)
class Folder:
    """One searched folder, with the name a reply gives it."""

    label: str
    path: Path
    role: str
    #: The kind of a file in it that nothing more exact names.
    kind: str = UNKNOWN
    skip: Callable[[str], bool] | None = None


@dataclass(frozen=True, slots=True)
class Address:
    """Where a text stands, without a word of it: names of folders and files can be made of the words."""

    #: The folder's number and a digest of each name below it.
    file: tuple[int, ...]
    table: int = 0
    row: tuple[object, ...] = ()
    #: The part of a long file: its first byte and first line, and how many of its lines the part before it ends with.
    start: int = 0
    line: int = 1
    over: int = 0


@dataclass(frozen=True, slots=True)
class File:
    folder: Folder
    #: The path inside the folder, with forward slashes.
    rel: str
    path: Path
    size: int
    #: Neither a link nor a pipe, so its bytes can be read.
    regular: bool = True
    directory: bool = False
    mtime: int = 0

    @property
    def look(self) -> tuple[int, int]:
        """What tells without opening the file whether it was written since."""
        return self.size, self.mtime

    @property
    def address(self) -> tuple[int, ...]:
        return mark(f"{self.folder.label}\n{self.folder.path}"), *map(mark, self.rel.split("/"))


class Places:
    """The folders of one search and what is known about the computer that keeps them."""

    def __init__(self, vault_root: Path) -> None:
        from .. import logging_config, machine_paths, query_log, state_paths, writer_lease

        self.vault_root = Path(vault_root)
        own, root = state_paths.vault_state_dir(vault_root), state_paths.state_store_root()
        leases = writer_lease.get_manager().config.state_dir
        listed = [
            Folder("memory folder", self.vault_root, MEMORY),
            Folder("program state folder", own, STATE),
            # Beside the folder of this memory stand files that all memories share, and folders of other memories.
            Folder("program state folder", root, SHARED, skip=state_paths.is_vault_state_key),
            Folder("program state folder", leases, LEASES),
            *(Folder("log folder", path, LOGS, "program log")
              for path in dict.fromkeys((logging_config.resolve_log_dir(), query_log.current_log_dir()))),
            *(Folder("import journal folder", machine_paths.resolved_journal_folder(name), JOURNALS, "import journal")
              for name in machine_paths.JOURNAL_FOLDERS),
        ]
        helpers = [folder for folder in _helpers() if _stands(folder.path)]
        self.helpers_here = bool(helpers)
        self.folders = [folder for folder in listed if _stands(folder.path)] + helpers
        #: State folders of other memories, or of this one before it was moved. Their names carry a folder's name.
        served = writer_lease._commit_generation_path(leases, self.vault_root)
        states, memories = _names(root), _names(served.parent)
        self.other_states = sum(
            state_paths.is_vault_state_key(name) and Path(root, name) != own and os.path.isdir(Path(root, name))
            for name in states or ()
        )
        # Where a list of the memories cannot be read, there can be others.
        self._shared = states is None or memories is None or self.other_states > 0 or any(
            name.endswith(served.suffix) and name != served.name for name in memories
        )

    def walk(self, done: set[int] | frozenset[int], look: Callable[[], object]) -> Iterator[File]:
        """Every file and folder once, except those in `done`. A folder joins `done` when all in it was handed out."""
        seen: set[str] = set()
        # A searched folder inside another one is read once, under its own name.
        own = {os.path.realpath(folder.path) for folder in self.folders}
        for folder in self.folders:
            if (single := _single(folder)) is not None:
                yield single
                continue
            pending = [("", iter(_entries(folder, "", folder.path, seen)))]
            while pending:
                prefix, entries = pending[-1]
                file = next(entries, None)
                if file is None:
                    pending.pop()
                    if prefix and isinstance(done, set):
                        done.add(mark(repr(File(folder, prefix, folder.path, 0).address)))
                elif not file.directory:
                    yield file
                elif not (folder.skip and folder.skip(file.path.name)) and mark(repr(file.address)) not in done:
                    if os.path.realpath(file.path) not in own:
                        yield file
                        # Not at each file: what earlier calls have read must cost this one next to nothing.
                        look()
                        pending.append((file.rel, iter(_entries(folder, file.rel, file.path, seen))))

    def file(self, address: tuple[int, ...]) -> File | None:
        """The file at an address, found by looking into the folders on its way alone."""
        for folder in self.folders:
            if (single := _single(folder)) is not None:
                if single.address == address:
                    return single
            elif File(folder, "", folder.path, 0).address[0] == address[0]:
                rel, path, found = "", folder.path, None
                for part in address[1:]:
                    found = next((file for file in _entries(folder, rel, path, set()) if mark(file.path.name) == part), None)
                    if found is None:
                        break
                    rel, path = found.rel, found.path
                if found is not None:
                    return found
        return None

    def left(self, rank: int, done: set[int], again: set[int], stop: Callable[[], bool]) -> tuple[Counter[str], bool]:
        """The files still to read after pass `rank` by kind, not opened, and whether the time was enough to count them."""
        kinds: Counter[str] = Counter()
        for file in self.walk(frozenset(), bool):
            if file.directory:
                if sum(kinds.values()) > _QUICKLY_COUNTED and stop():
                    return kinds, False
                continue
            own, key = self.rank(file), mark(repr(file.address))
            if own > rank or (own == rank and key not in done) or (key in again and not (rank == LAST and key in done)):
                kinds[kind(file)] += 1
        return kinds, True

    def rank(self, file: File) -> int:
        """When a file is read: first what nothing can build again, then what no rule places, last what can be rebuilt."""
        family = _family(file)
        if file.directory:
            return 0
        if family in _rebuildable() and file.folder.role == STATE:
            return LAST
        if file.folder.role == MEMORY:
            return int(family is None and not (file.rel.lower().endswith(".md") or in_bin(file) or is_list(file)))
        return int(self.words(file) is None)

    @staticmethod
    def words(file: File) -> StoredWords | None:
        return declaration(_family(file), file.folder.role, file.rel)

    def records(self, file: File) -> bool:
        """Whether the file is the program's own record store or its copy, in the place where the program keeps it."""
        from .. import reserved_paths

        words = self.words(file)
        kept = {item.id: item.placement for item in reserved_paths.internal_state_registry()}
        return words is not None and words.records and (file.folder.role == MEMORY) is (
            kept.get(words.family) == reserved_paths.StatePlacement.VAULT_CANONICAL)

    def hidden(self, file: File) -> str:
        """Why the file is listed without its text; empty when it is shown."""
        return CLOSED if file.folder.role == MEMORY and self.closed(file.rel) else self.unvouched(file)

    def unvouched(self, file: File) -> str:
        """Why no reply shows the text of the file, whatever folder is open; empty when only a closed folder can hide it."""
        if file.folder.role != MEMORY or _family(file) is not None:
            return "" if self.words(file) is not None else UNVOUCHED
        dotted = any(part.startswith(".") for part in file.rel.split("/"))
        return UNVOUCHED if dotted and not file.rel.lower().endswith(".md") else ""

    def closed(self, page: str) -> bool:
        from .. import access

        try:
            return access.refuse_if_excluded(self.vault_root, page)
        except Exception:  # noqa: BLE001 - a name that the access rule cannot judge stays closed
            return True

    def whose(self, file: File, named: str, words: StoredWords | None) -> str:
        """Why an entry of a shared place is not shown, from the memory that it names."""
        if file.folder.role in (MEMORY, STATE):
            return ""
        if named and words is not None and words.is_memory is not None:
            return "" if words.is_memory(named, self.vault_root) else OTHER_MEMORY
        return SHARED_ENTRY if self._shared else ""


LAST = 2
#: Files that are counted whatever the time, because it takes a moment.
_QUICKLY_COUNTED = 10_000


def _stands(path: Path) -> bool:
    """Whether anything stands at a path. What only cannot be looked at stands there, and the walk counts it as not read."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def _single(folder: Folder) -> File | None:
    """A searched folder that is one file."""
    try:
        info = os.stat(folder.path)
    except OSError:
        return None
    return File(folder, folder.path.name, folder.path, info.st_size, mtime=info.st_mtime_ns) if stat.S_ISREG(info.st_mode) else None


def _names(path: Path) -> list[str] | None:
    """The names in a folder; None when it stands there and cannot be listed."""
    try:
        return os.listdir(path)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return None


def _helpers() -> Iterator[Folder]:
    """The files that the assistants' helpers keep on this computer. Nothing else in an assistant's folder is read."""
    from .. import install_hook
    from .._hooks import evermatter_continuation_checkpoint as checkpoint
    from .._hooks import evermatter_retrieve_nudge as nudge

    seen: set[Path] = set()
    for client in nudge._CLIENTS:
        try:
            home = checkpoint.resolve_home(client)
        except RuntimeError:  # this process has no home folder
            continue
        paths = [checkpoint.client_state_root(home, client), checkpoint.hook_cadence_path(home).parent]
        paths += [Path(install_hook._log_summary("claude", kind, home)["path"]) for kind in ("retrieve", "capture")]  # nosemgrep: ep-word-set -- the two hooks that keep a log
        for path in paths:
            if path not in seen:
                seen.add(path)
                yield Folder("assistant helper folder", path, HELPERS, "helper file")


def _entries(folder: Folder, prefix: str, directory: Path, seen: set[str]) -> list[File]:
    """What stands in one folder, by name. A folder that cannot be listed is itself a file that cannot be read."""
    real = os.path.realpath(directory)
    if real in seen:
        return []
    seen.add(real)
    try:
        with os.scandir(directory) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
    except OSError:
        return [File(folder, prefix or ".", directory, 0, regular=False)]
    files = []
    for entry in entries:
        rel = f"{prefix}/{entry.name}" if prefix else entry.name
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            files.append(File(folder, rel, Path(entry.path), 0, regular=False))
            continue
        files.append(File(folder, rel, Path(entry.path), info.st_size,
                          regular=stat.S_ISREG(info.st_mode), directory=stat.S_ISDIR(info.st_mode), mtime=info.st_mtime_ns))
    return files


def opened(file: File):  # noqa: ANN201
    """The file for reading, or an `OSError` when a link or a pipe has taken its place since it was listed."""
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):  # nosemgrep: ep-word-set -- Names of `os`.
        flags |= getattr(os, name, 0)
    return os.fdopen(os.open(file.path, flags), "rb")


def _family(file: File) -> str | None:
    from .. import reserved_paths

    if file.folder.role not in (MEMORY, STATE):
        return None
    return reserved_paths.classify_logical(file.rel).descriptor_id


@lru_cache(maxsize=1)
def _rebuildable() -> frozenset[str]:
    from .. import reserved_paths

    return frozenset(item.id for item in reserved_paths.internal_state_registry() if item.rebuildable is True)


def kind(file: File) -> str:
    """What a reply calls the place: the registry's name for the program's own files, else what the path shows."""
    from .. import media_types

    if (family := _family(file)) is not None:
        return family.replace("-", " ")
    words = Places.words(file)
    if file.folder.role != MEMORY or words is not None:
        return words.kind if words is not None and words.kind else file.folder.kind
    if in_bin(file):
        return "bin entry"
    if is_list(file):
        return "index or activity log"
    if file.rel.lower().endswith(".md"):
        return "page"
    media = media_types.media_type_for(file.rel)
    return UNKNOWN if media is None else f"{media} file"


def in_bin(file: File) -> bool:
    from .. import kbdir, trash_metadata

    return (kbdir.managed_split(file.rel) or "").split("/")[0] == trash_metadata.TRASH_SUBPATH


def is_list(file: File) -> bool:
    """Whether the file is a generated listing or activity log, whose lines each speak of another page."""
    from .. import fold_leaf, kbdir

    return file.folder.role == MEMORY and (
        fold_leaf.is_navigation(file.rel) or (kbdir.managed_split(file.rel) or "").startswith("_archive/logs/")
    )
