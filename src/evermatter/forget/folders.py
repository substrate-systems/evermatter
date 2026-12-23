"""What a search reads: every file in the memory folder, the program's own folders and the helpers' folders."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

#: The name of the places that a search on this computer cannot reach.
HELPERS_ELSEWHERE = "helper files on your other computers"
UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Folder:
    """One searched folder, with the name a reply gives it."""

    label: str
    path: Path
    #: The kind of a file in it that nothing more exact names.
    kind: str = UNKNOWN
    memory: bool = False
    #: The state folder of this memory, whose file families the registry knows.
    state: bool = False
    #: Files written line by line, each line an entry of its own.
    lines: bool = False
    skip: Callable[[str], bool] | None = None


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


def searched(vault_root: Path) -> tuple[list[Folder], bool]:
    """The folders to search in reading order, and whether a helper folder is on this computer."""
    from .. import logging_config, machine_paths, query_log, state_paths, writer_lease

    folders = [
        Folder("memory folder", Path(vault_root), memory=True),
        Folder("program state folder", state_paths.vault_state_dir(vault_root), state=True),
        # Beside the folder of this memory stand files that all memories share, and folders of other memories.
        Folder("program state folder", state_paths.state_store_root(), skip=state_paths.is_vault_state_key),
        Folder("program state folder", writer_lease.get_manager().config.state_dir),
        *(
            Folder("import journal folder", machine_paths.resolved_journal_folder(name), "import journal")
            for name in machine_paths.JOURNAL_FOLDERS
        ),
        *(
            Folder("log folder", path, "program log", lines=True)
            for path in dict.fromkeys((logging_config.resolve_log_dir(), query_log.current_log_dir()))
        ),
    ]
    helpers = [folder for folder in _helpers() if folder.path.exists()]
    return [folder for folder in folders if folder.path.exists()] + helpers, bool(helpers)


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
                yield Folder("assistant helper folder", path, "helper file", lines=path.suffix == ".log")


def walk(folders: list[Folder], stop: Callable[[], bool]) -> Iterator[File]:
    """Every file of the folders once, the pages of the memory first. A folder is reported for its name alone."""
    seen: set[str] = set()
    # A searched folder inside another one is read once, under its own name.
    own = {os.path.realpath(folder.path) for folder in folders}
    for folder in folders:
        if folder.path.is_file():
            yield File(folder, folder.path.name, folder.path, folder.path.stat().st_size)
            continue
        found = list(_walk(folder, seen, own, stop))
        yield from sorted(found, key=lambda file: (not file.rel.lower().endswith(".md"), file.rel)) if folder.memory else found


def _walk(folder: Folder, seen: set[str], own: set[str], stop: Callable[[], bool]) -> Iterator[File]:
    pending = [(folder.path, "")]
    while pending and not stop():
        directory, prefix = pending.pop()
        real = os.path.realpath(directory)
        if real in seen or (prefix and real in own):
            continue
        seen.add(real)
        try:
            with os.scandir(directory) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        except OSError:
            yield File(folder, prefix.rstrip("/") or ".", directory, 0, regular=False)
            continue
        for entry in entries:
            rel = prefix + entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                yield File(folder, rel, Path(entry.path), 0, regular=False)
                continue
            if stat.S_ISDIR(info.st_mode):
                if folder.skip is None or not folder.skip(entry.name):
                    yield File(folder, rel, Path(entry.path), 0, directory=True)
                    pending.append((Path(entry.path), rel + "/"))
            else:
                yield File(folder, rel, Path(entry.path), info.st_size, regular=stat.S_ISREG(info.st_mode))


def kind(file: File) -> str:
    """What a reply calls the place: the registry's name for the program's own files, else what the path shows."""
    from .. import kbdir, media_types, reserved_paths, trash_metadata

    if file.folder.memory or file.folder.state:
        classified = reserved_paths.classify_logical(file.rel)
        if classified.descriptor_id is not None:
            return classified.descriptor_id.replace("-", " ")
    if not file.folder.memory:
        return file.folder.kind
    inside = kbdir.managed_split(file.rel) or ""
    if inside.split("/")[0] == trash_metadata.TRASH_SUBPATH:
        return "bin entry"
    if is_list(file):
        return "index or activity log"
    if file.rel.lower().endswith(".md"):
        return "page"
    media = media_types.media_type_for(file.rel)
    return UNKNOWN if media is None else f"{media} file"


def is_list(file: File) -> bool:
    """Whether the file is a generated listing or activity log, whose lines each speak of another page."""
    from .. import fold_leaf, kbdir

    return file.folder.memory and (
        fold_leaf.is_navigation(file.rel) or (kbdir.managed_split(file.rel) or "").startswith("_archive/logs/")
    )


def rebuilt(file: File) -> bool:
    """Whether the program builds the file again from the pages, so that it holds no text of its own."""
    from .. import reserved_paths

    if not file.folder.state:
        return False
    family = reserved_paths.classify_logical(file.rel).descriptor_id
    return any(item.id == family and item.rebuildable is True for item in reserved_paths.internal_state_registry())
