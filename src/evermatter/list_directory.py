"""The `list_directory` Tier 2 op: list files/subfolders at a vault path.

Read-only. Works anywhere under vault root, including curated trees
(consistent with `get`). For files with frontmatter, surfaces the
`type` field so callers can scan typed content quickly.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from . import access, privacy_log, reserved_paths
from .collection_store import ownership
from .vault import (
    VaultPathError,
    VaultPathResolution,
    parse_frontmatter,
    resolve_under_vault,
)

log = logging.getLogger(__name__)

#: A cursor holds one vault path and two small fields; anything longer is not one.
_MAX_CURSOR_CHARS = 4096


@dataclass
class DirectoryEntry:
    name: str
    type: str  # "file" or "directory"
    path: str  # vault-relative POSIX
    size_bytes: int | None
    updated: str | None  # ISO date if available
    frontmatter_type: str | None = None  # for .md files only
    #: The file's modification time in seconds, for a caller that keys a cache on it; not part of the wire shape.
    mtime: float | None = None

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "path": self.path,
            "size_bytes": self.size_bytes,
            "updated": self.updated,
            "frontmatter_type": self.frontmatter_type,
        }


@dataclass
class SkippedEntry:
    """An entry the listing could not open, so it is missing from `entries`."""

    name: str
    path: str  # vault-relative POSIX
    code: str

    def as_dict(self) -> dict:
        return {"name": self.name, "path": self.path, "code": self.code}


@dataclass
class ListDirectoryResult:
    path: str
    entries: list[DirectoryEntry]
    #: More visible entries follow this page; always False for a whole listing.
    truncated: bool = False
    #: Entries that the caller may see but that could not be opened. A listing with any is partial.
    skipped: list[SkippedEntry] = field(default_factory=list)
    #: A read failed for an entry the listing can report without giving its name.
    unnamed_failure: bool = False
    unnamed_unsafe_name: bool = False
    #: Entries whose names the vault's path rules refuse, such as a literal colon: counted, never named.
    refused_names: int = 0
    #: False when the caller deferred the owner's terminal egress pass (`release_pass=False`) and owes it on `entries`.
    released: bool = True
    resume_after: tuple[int, str, str] | None = None

    def as_dict(self) -> dict:
        payload: dict = {
            "path": self.path,
            "entries": [e.as_dict() for e in self.entries],
        }
        sentences: list[str] = []
        if self.unnamed_failure or self.skipped:
            count = len(self.skipped)
            if self.unnamed_failure:
                sentences.append("This listing is partial. Some entries could not be opened.")
            else:
                sentences.append(
                    f"This listing is partial: {count} {'entry' if count == 1 else 'entries'} "
                    f"could not be opened, so {'it is' if count == 1 else 'they are'} missing from it."
                )
            if self.unnamed_unsafe_name or any(entry.code == "UNSAFE_NAME" for entry in self.skipped):
                sentences.append("Rename files with unsafe names on disk before opening them.")
        if self.refused_names:
            count = self.refused_names
            them = "it" if count == 1 else "them"
            sentences.append(
                f"This listing leaves out {count} {'entry' if count == 1 else 'entries'} whose "
                f"{'name breaks' if count == 1 else 'names break'} the vault's file-name rules, such as a colon "
                f"or a trailing dot or space. Rename {them} on disk to open {them}."
            )
        if sentences:
            # One outcome holds every omission; the key comes first so an agent reads it before the entries.
            payload = {"outcome": " ".join(sentences), **payload}
        if self.skipped:
            payload["diagnostics"] = {"skipped_entries": [entry.as_dict() for entry in self.skipped]}
        return payload


@dataclass
class ListDirectoryError(Exception):
    code: str
    reason: str
    #: Whether the folder is there and open to this caller, and only its listing failed. The reply does not say so.
    unread: bool = False

    def as_dict(self) -> dict:
        return {"code": self.code, "reason": self.reason}


def entry_sort_key(entry_type: str, path: str) -> tuple[int, str, str]:
    """Directories first, then files; by path without regard to case, then exactly."""
    return (0 if entry_type == "directory" else 1, path.lower(), path)


def encode_cursor(listing: str, recursive: bool, last: tuple[int, str, str]) -> str:
    """An opaque continuation after `last`, bound to one listing.

    It carries only a path the caller already received, so it is not signed: a
    forged cursor can only start this listing at another point of the folder.
    """
    payload = {"v": 1, "path": listing, "recursive": recursive, "after": list(last)}
    # ASCII escapes keep a name that is not valid UTF-8 encodable; it round-trips.
    raw = json.dumps(payload, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: object, listing: str, recursive: bool) -> tuple[int, str, str]:
    """The sort key a cursor resumes after; INVALID_CURSOR for any other listing."""
    try:
        if not isinstance(token, str) or not 0 < len(token) <= _MAX_CURSOR_CHARS:
            raise ValueError
        payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        after = payload["after"]
        if (payload["v"] != 1 or payload["path"] != listing or payload["recursive"] is not recursive
                or not isinstance(after, list) or len(after) != 3 or after[0] not in (0, 1)
                or not all(isinstance(part, str) for part in after[1:])):
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise ListDirectoryError(
            code="INVALID_CURSOR", reason="cursor does not continue this listing"
        ) from None
    return (after[0], after[1], after[2])


@ownership.reader
def list_directory(
    vault_root: Path,
    *,
    path: str,
    recursive: bool = False,
    include_hidden: bool = False,
    limit: int | None = None,
    after: tuple[int, str, str] | None = None,
    exclude: Callable[[str], bool] | None = None,
    release_pass: bool = True,
) -> ListDirectoryResult:
    """List a folder; with `limit`, one page after the `after` sort key.

    A page inspects candidate content floors through one authorized lookahead.
    It renders full entries only for the returned page. The folder's children
    are still each opened and stat'ed once to enumerate it. `exclude` drops
    vault paths before they can take a place on the page.

    `release_pass=False` leaves the owner's terminal egress pass to a caller
    that runs one pass over several listings at once; the result's `released`
    says whether that pass is owed.
    """
    from .governance import egress
    from .vault_store import mode
    from .vault_store import read as store_read

    # A restricted caller's listing and its page cut read one store snapshot, which the cut needs (D9).
    restricted = mode.store_mode_for_reads(vault_root) and egress.caller_restricted(vault_root)
    with store_read.request_snapshot(vault_root) if restricted else nullcontext():
        return _list_directory(
            vault_root, path=path, recursive=recursive, include_hidden=include_hidden, limit=limit, after=after,
            exclude=exclude, release_pass=release_pass,
        )


def _list_directory(
    vault_root: Path,
    *,
    path: str,
    recursive: bool,
    include_hidden: bool,
    limit: int | None,
    after: tuple[int, str, str] | None,
    exclude: Callable[[str], bool] | None,
    release_pass: bool,
    refill: bool = True,
) -> ListDirectoryResult:
    """`list_directory`'s listing, read in the snapshot that `list_directory` holds."""
    from .governance import egress, lifecycle

    # A caller other than the owner lists what it may see: a withheld file is
    # not an entry, and a folder holding only withheld files reads as a folder
    # that is not there. The owner's listing is unchanged (`keep` is None).
    collapsed: dict[str, bool] = {}
    # Empty string means vault root.
    if path is None or not str(path).strip():
        rel_path = ""
        resolved_path = ""
    else:
        try:
            resolution = _resolve_folder(vault_root, path, return_details=True)
        except VaultPathError as e:
            raise ListDirectoryError(code=e.code, reason=e.reason) from e
        assert isinstance(resolution, VaultPathResolution)
        rel_path, resolved_path = resolution.relative, resolution.resolved_relative
        # Scoped-probe refusal: an excluded dir OR an excluded file probed as
        # `path` reads as missing — byte-identical to resolve_under_vault's own
        # must_exist failure — before the must_be_dir check below can leak an
        # excluded file's existence via NOT_A_DIR.
        if access.refuse_if_excluded(vault_root, rel_path) or access.refuse_if_excluded(vault_root, resolved_path):
            raise ListDirectoryError(
                code="NOT_FOUND", reason=f"path does not exist: {rel_path}"
            )
    # Capture both spellings and their ancestors before any tree read can outlive a namespace change.
    if any(ownership.relevant("" if relative == "." else relative, ancestors=True)
           for relative in (rel_path, resolved_path)):
        ownership.current(vault_root)
    unavailable_before_release: set[str] = set()
    keep = egress.cut_release_filter(vault_root, egress.restricted_release_filter(
        vault_root, on_path_unavailable=unavailable_before_release.add,
    ))
    path_concealed = egress.browse_path_concealment(vault_root)
    if rel_path:
        if keep is not None and any(_withheld_target(
            vault_root, place, keep, include_hidden, collapsed, path_concealed=path_concealed,
        ) for place in dict.fromkeys((rel_path, resolved_path))):
            raise ListDirectoryError(
                code="NOT_FOUND", reason=f"path does not exist: {rel_path}"
            )
        try:
            _target_abs, rel_path = _resolve_folder(vault_root, path, must_be_dir=True)
        except VaultPathError as e:
            raise ListDirectoryError(code=e.code, reason=e.reason) from e

    def child_path(relative_path: str) -> str:
        return relative_path if not rel_path else f"{rel_path.rstrip('/')}/{relative_path}"

    def places(relative_path: str) -> tuple[str, ...]:
        """The entry as the folder was named and, below a link, where it lies."""
        named = child_path(relative_path)
        return (named,) if resolved_path == rel_path else (named, f"{resolved_path}/{relative_path}")

    omission_visibility = egress.browse_omission_visibility(vault_root)
    # Keep one sort key for each kind of omission so lookahead does not report it on the wrong page.
    first_omissions: dict[bool, tuple[int, str, str]] = {}
    # A refused name may spell an alias of a protected path, so it is counted and never named.
    refused_names: set[tuple[int, str, str]] = set()

    def eligible(relative_path: str) -> bool:
        parts = relative_path.split("/")
        if not recursive and len(parts) != 1:
            return False
        if not _listable(parts, include_hidden):
            return False
        child_rel = child_path(relative_path)
        if any(access.refuse_if_excluded(vault_root, place) for place in places(relative_path)):
            return False
        if exclude is not None and exclude(child_rel):
            return False
        return True

    def remember_omission(relative: str, kind: str) -> None:
        path = child_path(relative)
        key = entry_sort_key(kind, path)
        unsafe_name = reserved_paths.classify_logical(path).invalid_code == "UNSAFE_NAME"
        first = first_omissions.get(unsafe_name)
        if (first is None or key < first) and omission_visibility(path)[0]:
            first_omissions[unsafe_name] = key

    def remember_refused_name(relative: str, kind: str) -> None:
        path = child_path(relative)
        key = entry_sort_key(kind, path)
        # An entry at or before the cursor was counted on the page that reached it.
        if (after is None or key > after) and omission_visibility(path)[0]:
            refused_names.add(key)

    def listed(relative_path: str, is_dir: bool) -> bool:
        if not eligible(relative_path):
            return False
        child_rel = child_path(relative_path)
        classified = reserved_paths.classify_logical(child_rel)
        if classified.disposition is reserved_paths.PathDisposition.INVALID and classified.invalid_code is None:
            if reserved_paths.omission_code(child_rel) == reserved_paths.REFUSED_NAME:
                remember_refused_name(relative_path, "directory" if is_dir else "file")
            return False
        if classified.invalid_code == "UNSAFE_NAME":
            _report, name_allowed = omission_visibility(child_rel)
            if not name_allowed:
                remember_omission(relative_path, "directory" if is_dir else "file")
            return name_allowed
        allowed = keep is None or not any(_withheld_target(
            vault_root, place, keep, include_hidden, collapsed, is_dir=is_dir,
            path_concealed=path_concealed,
        ) for place in places(relative_path))
        if not allowed and child_rel in unavailable_before_release:
            remember_omission(relative_path, "directory" if is_dir else "file")
        return allowed

    truncated = False
    selected: list[tuple[str, str]] = []

    def released(batch: list[tuple[str, str]]) -> list[tuple[str, str]]:
        # The owner's leaf keeps everything (`keep` is None), yet the terminal
        # egress pass still drops tombstoned pages, and every entry while
        # governance fails closed. A cursor names the page's last entry, so the
        # page holds only what that pass releases, decided by the pass itself.
        if keep is not None or not batch or not release_pass:
            return batch
        unavailable: set[str] = set()
        payload = egress.filter_withheld_entries(
            vault_root, {"entries": [{"path": child_path(relative)} for relative, _ in batch]},
            on_path_unavailable=unavailable.add,
        )
        kept = {entry["path"] for entry in payload.get("entries") or ()}
        for relative, kind in batch:
            path = child_path(relative)
            if path in unavailable and path not in kept:
                remember_omission(relative, kind)
        return [candidate for candidate in batch if child_path(candidate[0]) in kept]

    def page(candidates: list[tuple[str, str]]) -> list[str]:
        # One visible entry past the page decides `truncated`, so a page that
        # ends exactly at the last entry reports no further page.
        nonlocal truncated, selected
        chosen: list[tuple[str, str]] = []
        batch: list[tuple[str, str]] = []
        want = limit + 1
        for relative_path, kind in sorted(
            candidates, key=lambda candidate: entry_sort_key(candidate[1], child_path(candidate[0]))
        ):
            if after is not None and entry_sort_key(kind, child_path(relative_path)) <= after:
                continue
            if not listed(relative_path, kind == "directory"):
                continue
            batch.append((relative_path, kind))
            if len(batch) >= want:
                kept = released(batch)
                chosen.extend(kept)
                dropped = len(batch) - len(kept)
                batch = []
                if len(chosen) > limit:
                    break
                # Ask for what the page still needs, doubling while drops go on:
                # a long run of dropped entries costs a logarithmic count of
                # egress calls, and a single drop one small batch.
                want = max(limit + 1 - len(chosen), 2 * dropped)
        chosen.extend(released(batch))
        truncated = len(chosen) > limit
        selected = chosen[:limit]
        return [relative for relative, _ in selected]

    skipped: list[SkippedEntry] = []
    skipped_candidates: dict[str, tuple[str, str]] = {}

    def unreadable(relative_path: str, kind: str, code: str) -> None:
        # A withheld or hidden entry is never named: `listed` hides it from `entries` the same way.
        # The name is the entry's own path, not its content, so an unreadable page still shows it.
        if code == reserved_paths.REFUSED_NAME:
            if eligible(relative_path):
                remember_refused_name(relative_path, kind)
            return
        if listed(relative_path, kind == "directory"):
            path = child_path(relative_path)
            skipped.append(SkippedEntry(relative_path.rsplit("/", 1)[-1], path, code))
            skipped_candidates[path] = (relative_path, kind)
        elif code != "UNSAFE_NAME" and eligible(relative_path):
            remember_omission(relative_path, kind)

    try:
        held_entries = reserved_paths.list_generic_tree(
            vault_root, rel_path or ".", recursive=recursive,
            select=None if limit is None else page, entry_failed=unreadable,
        )
    except reserved_paths.ReservedPathLeafError:
        raise ListDirectoryError(
            code="NOT_FOUND", reason=f"path does not exist: {rel_path}", unread=True
        ) from None

    entries = [
        _entry_for_held(held_entry, child_path(held_entry.relative_path))
        for held_entry in held_entries
        # A page's entries were decided while it was chosen.
        if limit is not None
        or listed(held_entry.relative_path, held_entry.kind == "directory")
    ]
    entries.sort(key=lambda e: entry_sort_key(e.type, e.path))

    if keep is None and skipped:
        basis = egress.release_basis(vault_root)
        if basis.withheld:
            skipped = []
        elif egress.policy_empty_without_writer(vault_root, basis.policy):
            # An unrestricted owner can see the names without reading any content to classify it.
            skipped = [entry for entry in skipped if not lifecycle.is_tombstoned_in(basis.tombstones, entry.path)]
        else:
            # Publish the count only after the terminal check of these paths.
            payload = egress.filter_withheld_entries(vault_root, {"entries": [{"path": entry.path} for entry in skipped]})
            allowed = {entry["path"] for entry in payload["entries"]}
            for entry in skipped:
                if entry.path not in allowed:
                    remember_omission(*skipped_candidates[entry.path])
            skipped = [entry for entry in skipped if entry.path in allowed]
    # A failure discovered in the lookahead belongs to the page whose cursor reaches it.
    last_selected = entry_sort_key(selected[-1][1], child_path(selected[-1][0])) if selected else None
    omissions_here = {unsafe for unsafe, first in first_omissions.items()
                      if not truncated or (last_selected is not None and first <= last_selected)}
    skipped.sort(key=lambda entry: entry.path)
    resume_after = None
    if truncated:
        # A page may end at an unreadable entry whose released name is in diagnostics.
        visible = {entry.path for entry in entries} | {entry.path for entry in skipped}
        resume_after = next(
            (entry_sort_key(kind, child_path(relative)) for relative, kind in reversed(selected)
             if child_path(relative) in visible),
            None,
        )
    # The next page starts after its cursor, or after the cut that the refill below seeks past, and counts from there.
    counted_through = resume_after if resume_after is not None else last_selected
    refused_here = sum(1 for key in refused_names
                       if not truncated or (counted_through is not None and key <= counted_through))
    if truncated and resume_after is None and selected and refill:
        # The entire cut lost release. Seek past it within this request, without publishing its path.
        relative, kind = selected[-1]
        later = _list_directory(
            vault_root, path=path, recursive=recursive, include_hidden=include_hidden, limit=limit,
            after=entry_sort_key(kind, child_path(relative)), exclude=exclude, release_pass=release_pass,
            refill=False,
        )
        later.unnamed_failure |= bool(omissions_here)
        later.unnamed_unsafe_name |= True in omissions_here
        later.refused_names += refused_here
        return later
    return ListDirectoryResult(
        path=rel_path, entries=entries, truncated=truncated, skipped=skipped,
        unnamed_failure=bool(omissions_here), unnamed_unsafe_name=True in omissions_here, refused_names=refused_here,
        released=release_pass or keep is not None or limit is None, resume_after=resume_after,
    )


def _resolve_folder(vault_root: Path, path: str, **options):
    """``resolve_under_vault`` for a folder that must exist: the store's folders exist as well as
    the disk's.
    """
    from .vault_store import read

    try:
        return resolve_under_vault(vault_root, path, must_exist=True, **options)
    except VaultPathError as error:
        if error.code != "NOT_FOUND":
            raise
        found = resolve_under_vault(vault_root, path, return_details=True)
        assert isinstance(found, VaultPathResolution)
        if not read.holds_folder(vault_root, found.resolved_relative):
            raise
        return resolve_under_vault(vault_root, path, **options)


def _listable(parts: list[str], include_hidden: bool) -> bool:
    if any(privacy_log.is_reserved_hosted_vault_path(part) for part in parts):
        return False
    return include_hidden or not any(
        part.startswith(".") or part == "_attachments" for part in parts
    )


def folder_withheld(vault_root: Path, rel_path: str, *, path_concealed: Callable[[str, bool], bool]) -> bool:
    """Whether a listing leaves this folder out for a restricted caller, because all that it holds is hidden from them."""
    from .governance import egress

    keep = egress.restricted_release_filter(vault_root)
    return keep is not None and _withheld_target(
        vault_root, rel_path, keep, False, {}, path_concealed=path_concealed, is_dir=True)


def _withheld_target(
    vault_root: Path,
    rel_path: str,
    keep,
    include_hidden: bool,
    collapsed: dict[str, bool],
    *,
    path_concealed: Callable[[str, bool], bool],
    is_dir: bool | None = None,
) -> bool:
    """True when the caller may not see this file, or anything in this folder.

    A folder is withheld when it holds at least one listable file the caller
    may not see and none it may: in a vault without those files the folder
    would not exist. A folder with no listable files can still be withheld by
    a scope that selects the folder itself. Files are decided lazily, in walk
    order, and the walk stops at the first visible one.
    """
    if is_dir is None:
        from .vault_store import read

        is_dir = (Path(vault_root) / rel_path).is_dir() or read.holds_folder(vault_root, rel_path)
    if not is_dir:
        return not keep(rel_path)
    cached = collapsed.get(rel_path)
    if cached is not None:
        return cached
    withheld_seen = False

    def listable_file(relative_path: str) -> str | None:
        if not _listable(relative_path.split("/"), include_hidden):
            return None
        # `keep` refuses an excluded file, so a folder that holds nothing else counts as withheld.
        return f"{rel_path.rstrip('/')}/{relative_path}" if rel_path else relative_path

    def observe_unsafe_file(relative_path: str) -> None:
        nonlocal withheld_seen
        if not withheld_seen and (child := listable_file(relative_path)) is not None:
            withheld_seen = path_concealed(child, False)

    try:
        # Names and kinds decide this; no file in the subtree is opened.
        held = reserved_paths.list_generic_names(
            vault_root, rel_path or ".", recursive=True, on_unsafe_file=observe_unsafe_file,
        )
    except reserved_paths.ReservedPathLeafError:
        held = ()
        withheld_seen = False
    result = False
    for relative_path, kind in held:
        if kind == "directory":
            continue
        child_rel = listable_file(relative_path)
        if child_rel is None:
            continue
        if keep(child_rel):
            break
        withheld_seen = True
    else:
        result = withheld_seen or path_concealed(rel_path, True)
    collapsed[rel_path] = result
    return result


def _entry_for_held(
    entry: reserved_paths.GenericTreeEntry, rel_path: str
) -> DirectoryEntry:
    is_dir = entry.kind == "directory"
    updated: str | None = None
    fm_type: str | None = None

    if entry.mtime is not None:
        updated = dt.datetime.fromtimestamp(entry.mtime).date().isoformat()

    if not is_dir and entry.markdown is not None:
        try:
            text = entry.markdown.decode("utf-8")
            fm, _, _ = parse_frontmatter(text)
            t = fm.get("type")
            if t:
                fm_type = str(t)
        except (OSError, UnicodeDecodeError):
            pass

    return DirectoryEntry(
        name=entry.relative_path.rsplit("/", 1)[-1],
        type="directory" if is_dir else "file",
        path=rel_path,
        size_bytes=entry.size_bytes,
        updated=updated,
        frontmatter_type=fm_type,
        mtime=entry.mtime,
    )
