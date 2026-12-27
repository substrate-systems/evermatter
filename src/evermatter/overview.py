"""overview: bounded, read-only vault-structure report.

Answers "what does this vault look like?" in one cheap pass so agents never
bulk-read a vault for a structural question, and so the setup wizard can scan a
vault BEFORE `init` lays down the managed root (this module takes a raw path
and never goes through `vault.resolve_vault`, which refuses un-initialized
roots).

Measurement only: one `os.walk`, `stat()` for everything, capped content reads
for markdown link/frontmatter stats. Output is bounded by construction — depth
and breadth caps on the tree, capped lists with exact totals alongside, a
per-file read cap — so the report stays token-bounded on arbitrarily large
vaults. Skips are reported, never silent.

The skip-set deliberately differs from `vault.VAULT_SCAN_SKIP_DIRS`: `_Schema`
is NOT skipped here (a structure report should show the schema tree), while
dot-directories are skipped unless `include_hidden=True`.
"""

from __future__ import annotations

import os
import re
import stat
from collections import Counter
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import access, published_admission, reserved_paths
from .collection_store.ownership import reader
from .governance.policy import GOVERNANCE_DIRNAME, is_governance_path
from .kbdir import Layout, bound, managed_root_key, managed_root_label, managed_root_rel
from .vault import _operation_log_paths, iter_markdown_links, iter_wikilinks, relative_posix
from .vault_store import directory as store_directory
from .vault_store import mode as store_mode
from .vault_store import read as store_read
from .vault_store.directory import unowned_disk_children

DEFAULT_MAX_DEPTH = 3
BREADTH_CAP = 12           # tree entries per parent folder
JUNK_LIST_CAP = 20         # listed junk paths per category (counts stay exact)
TOP_FILES_CAP = 5          # largest / oldest-unmodified entries
PATTERN_CAP = 3            # dominant name patterns per folder
CONTENT_READ_CAP = 512 * 1024  # bytes; larger md files are counted, not read
CONTENT_BATCH_FILES = 32
CONTENT_BATCH_BYTES = CONTENT_BATCH_FILES * CONTENT_READ_CAP

#: `_Governance/` is the policy tree, not vault content, and it is skipped for
#: EVERY audience including the owner — the same reasoning that keeps it out of
#: `find` (`test_governance_dir_never_surfaces_in_find`). It holds YAML rather
#: than markdown, so before this it sailed past the release walk filter and
#: enumerated the policy filenames themselves — `rules/['r.yaml']`,
#: `scopes/['patterns.yaml']` — telling a restricted audience how the vault is
#: governed and how many rules constrain it. Excluded outright rather than
#: decided, because a decision is the wrong shape: the answer never depends on
#: who is asking.
_SKIP_ALWAYS = frozenset({".git", "node_modules", GOVERNANCE_DIRNAME})
_SKIP_DEFAULT = frozenset({"_trash", "_attachments", ".trash"})

_WIKILINK = re.compile(r"\[\[[^\]]+\]\]")
_MD_LINK = re.compile(r"(?<!\[)\[[^\]\[]*\]\([^)]+\)")
_CONFLICT_NAME = re.compile(r"^(?P<base>.+) \d+(?P<ext>\.[^.]+)$")
_CONFLICT_TOKENS = ("conflicted copy", "sync-conflict")

def scope_note(*, layout: Layout | None = None) -> str:
    """The write boundary, phrased for `layout`, or for the bound layout when none is given.

    A `root` vault has no folder that holds everything the product writes, so the sentence names what is
    outside it instead: the entries that the layout record lists as `unmanaged`.
    """
    if (bound().layout if layout is None else Layout(layout)) is Layout.ROOT:
        scope = (
            "Evermatter writes anywhere in the vault except dot-named entries, the import staging folder and "
            "the entries that init found there, which the layout record lists as `unmanaged`. Those are "
            "read-only input"
        )
    else:
        scope = (
            f"Evermatter writes only under {managed_root_label(layout=layout)}. Anything else in the vault "
            "is read-only input"
        )
    return f"{scope} — never modified, still searchable via find scope=\"vault\"."


class OverviewError(Exception):
    """Structured failure: `code` is machine-readable, `reason` human-readable."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclass
class _DirStat:
    path: str
    depth: int
    files_direct: int = 0
    md_direct: int = 0
    bin_direct: int = 0
    fm_yes: int = 0
    fm_total: int = 0
    wikilinks: int = 0
    md_links: int = 0
    names: list[str] = field(default_factory=list)
    children: list[str] = field(default_factory=list)
    # recursive accumulators, filled deepest-first after the walk
    files_rec: int = 0
    md_rec: int = 0
    bin_rec: int = 0
    fm_yes_rec: int = 0
    fm_total_rec: int = 0
    wl_rec: int = 0
    ml_rec: int = 0
    # Entries the release walk pruned, direct and recursive. A folder that only
    # has pruned entries reads as absent.
    pruned_direct: int = 0
    pruned_rec: int = 0


def _resolve_subtree(root: Path, path: str) -> tuple[Path, str]:
    rel = (path or "").replace("\\", "/").strip("/")
    if rel == ".":
        # Product CLI callers conventionally spell the selected vault root as
        # ``.``.  Normalize that selector before the closed path classifier;
        # dot components remain forbidden everywhere below the root.
        rel = ""
    store_mode_read = store_mode.store_mode_for_reads(root)

    def refuse_leaf(resolved_rel: str | None = None) -> None:
        from .governance import egress

        if egress.caller_restricted(root):
            keep = egress.cut_release_filter(root, egress.release_walk_filter(root))
            if keep is not None and (
                not keep(rel) or (resolved_rel is not None and not keep(resolved_rel))
            ):
                raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
        raise OverviewError("NOT_A_DIR", f"not a directory: {rel}")

    if store_mode_read and rel and (
        store_read.serves(root, rel) or store_read.holds_folder(root, rel)
    ):
        if (is_governance_path(rel) or reserved_paths.classify_logical(rel).blocked
                or access.refuse_if_excluded(root, rel)):
            raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
        if store_read.holds_folder(root, rel):
            return root / rel, rel
        if not store_read.page_exists(root, rel):
            raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
        refuse_leaf()
    if rel:
        if Path(rel).is_absolute() or rel.startswith(".."):
            raise OverviewError("INVALID_PATH", f"path escapes the vault: {path!r}")
        scan = root / rel
        try:
            inside = scan.resolve().is_relative_to(root.resolve())
        except OSError as e:  # unresolvable component
            raise OverviewError("INVALID_PATH", str(e)) from e
        if not inside:
            raise OverviewError("INVALID_PATH", f"path escapes the vault: {path!r}")
    else:
        scan = root
    # A scan rooted AT (or inside) the policy tree walks it: pruning by child
    # dirname never fires, because a directory is not a child of itself. Same
    # NOT_FOUND shape the withheld-subtree probe uses, and ordered before
    # `exists()` so a present-but-excluded tree cannot answer differently from
    # an absent one.
    if rel and (
        is_governance_path(rel)
        or reserved_paths.classify_logical(rel).blocked
    ):
        raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
    # …and again on the RESOLVED root, because a symlink launders the name:
    # `Notes/gov-link -> _Governance` carries no `_Governance` component in
    # `rel`, so the check above never fires, and `os.walk` follows the scan
    # root it is handed regardless of `followlinks=False` — that flag governs
    # descent, not the starting point.
    resolved, resolved_rel = scan, rel
    try:
        target = scan.resolve()
        resolved_rel = target.relative_to(root.resolve()).as_posix()
        if store_mode_read:
            resolved = target
        if rel and (
            is_governance_path(resolved_rel)
            or reserved_paths.classify_logical(resolved_rel).blocked
        ):
            raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
    except (OSError, ValueError):
        # Unresolvable or outside the root — the checks below own that case.
        pass
    # Scoped-probe refusal: an excluded scan root (dir OR file) reads as
    # missing — byte-identical to the NOT_FOUND below — before `scan.exists()`
    # can let an excluded-but-present subtree succeed with an empty-but-valid
    # report, or `scan.is_dir()` can leak an excluded file via NOT_A_DIR.
    if rel and (
        access.refuse_if_excluded(root, rel)
        or (resolved_rel != rel and access.refuse_if_excluded(root, resolved_rel))
    ):
        raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")
    if not resolved.exists():
        raise OverviewError("NOT_FOUND", f"no such vault path: {rel or '.'}")
    if not resolved.is_dir():
        refuse_leaf(resolved_rel if resolved_rel != rel else None)
    return scan, rel


def _walk(root: Path, scan: Path):
    if not store_mode.store_mode_for_reads(root):
        for directory, dirs, files in os.walk(scan):
            yield directory, dirs, files, {}, None
        return
    source = store_directory.Reader(root, max_batch_files=CONTENT_BATCH_FILES)
    pending = [scan]
    while pending:
        directory = pending.pop()
        entries = source.entries(directory)
        dirs = [entry.name for entry in entries if entry.directory]
        files = [entry.name for entry in entries if not entry.directory]
        stored = {entry.name: entry for entry in entries if entry.disk is None}
        yield str(directory), dirs, files, stored, source
        pending.extend(directory / name for name in reversed(dirs))


def _skips_directory(name: str, include_hidden: bool) -> bool:
    return name in _SKIP_ALWAYS or (
        not include_hidden and (name.startswith(".") or name in _SKIP_DEFAULT)
    )


def _directory_kept(root: Path, rel: str, include_hidden: bool, disk: Path | None) -> bool:
    """Whether the walk enters the folder at `rel`; `disk` names a folder that the store does not hold."""
    name = rel.rpartition("/")[2]
    if name == GOVERNANCE_DIRNAME or _skips_directory(name, include_hidden):
        # The governance folder is pruned SILENTLY — not even a `skipped.dirs` entry. Naming it
        # there just relocates the oracle: "this vault is governed" is exactly the fact the entry
        # would carry, and it is the first thing a restricted audience wants to know.
        return False
    # Excluded subtrees are pruned silently — no skipped-dir entry, no "hidden N" marker (either
    # would itself leak the subtree's existence/size). They simply never entered the walk.
    if reserved_paths.classify_logical(rel).blocked:
        return False
    if disk is not None:
        try:
            info = disk.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode) or bool(getattr(os.path, "isjunction", lambda _path: False)(disk)):
            return False
    return access.access_tier(root, rel) != access.TIER_EXCLUDED


def _file_kept_by_rules(root: Path, rel: str, include_hidden: bool) -> bool:
    """The walk's file rules before release admission."""
    if not include_hidden and rel.rpartition("/")[2].startswith("."):
        return False
    if reserved_paths.classify_logical(rel).blocked:
        return False
    # Excluded-tier files never enter the walk (access.py contract) …
    return access.access_tier(root, rel) != access.TIER_EXCLUDED


def _kept_where_it_lies(keep, spelled: str, lies: str):
    """`keep` for a walk whose start `spelled` is a link to the folder `lies`: a file is judged under both names."""
    return lambda path: keep(path) and keep((lies + path[len(spelled):]).removeprefix("./"))


def _overview_walk(root, scan, rel, include_hidden, release_keep, skipped_dirs, omission_visibility, path_concealed):
    """Prune one directory at a time using the same rules for counts and root presence."""
    from .governance import egress

    # The walk follows no link but its own start, so only there a path can lie elsewhere than it is spelled.
    lies = scan.resolve()
    linked = lies != root.resolve() / rel and lies.is_relative_to(root.resolve())
    if linked and release_keep is not None:
        release_keep = _kept_where_it_lies(release_keep, rel, lies.relative_to(root.resolve()).as_posix())
    # A folder of withheld files only is not counted for a restricted caller, whichever way they are withheld. For the
    # owner, a folder whose files are excluded reads as an empty one.
    hides_folders = release_keep is not None and egress.caller_restricted(root)
    # Only a link to a folder that is there comes among the folders, so its name would tell of a place that is hidden.
    hides_links = release_keep is not None or access.indexable_filter(root)[1] is not None
    for dirpath, dirnames, filenames, stored_entries, source in _walk(root, scan):
        dirnames.sort()
        filenames.sort()

        rp = os.path.relpath(dirpath, scan)
        rp = "" if rp == "." else rp.replace(os.sep, "/")
        # vault-relative (from `root`, not `scan`) form for access-tier checks —
        # `_access.yaml` entries are keyed from the vault root, not the scanned
        # subtree.
        root_rp = f"{rel}/{rp}" if rel and rp else (rel or rp)
        closed = {
            name for name in (*dirnames, *filenames)
            if access.refuse_if_excluded(root, (lies / rp / name).relative_to(root.resolve()).as_posix())
        } if linked else set()

        unsafe_name = False
        excluded_files = 0
        kept: list[str] = []
        for d in dirnames:
            if d in closed:
                continue
            child_rel = f"{root_rp}/{d}" if root_rp else d
            if _skips_directory(d, include_hidden) and d != GOVERNANCE_DIRNAME:
                # The contents of a skipped folder do not establish that the caller may see it.
                if (skipped_dirs is not None and not access.refuse_if_excluded(root, child_rel)
                        and not (hides_links and (Path(dirpath) / d).is_symlink())):
                    skipped_dirs.add(d)
                continue
            disk = None if d in stored_entries else Path(dirpath) / d
            if _directory_kept(root, child_rel, include_hidden, disk):
                kept.append(d)
            elif hides_folders and access.refuse_if_excluded(root, child_rel):
                excluded_files += disk is not None and any(files for _, _, files in os.walk(disk))
            elif (not unsafe_name
                  and reserved_paths.omission_code(child_rel) is not None
                  and not access.refuse_if_excluded(root, child_rel)
                  and omission_visibility(child_rel)[0]
                  and (disk is None or not (disk.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(disk)))):
                # The owner sees that the overview skipped a folder, without opening it under another path.
                unsafe_name = True
        dirnames[:] = kept

        kept_files = []
        pruned = excluded_files
        for fn in filenames:
            child_rel = f"{root_rp}/{fn}" if root_rp else fn
            if fn in closed or (hides_folders and access.refuse_if_excluded(root, child_rel)):
                pruned += hides_folders
                continue
            if not _file_kept_by_rules(root, child_rel, include_hidden):
                # Any name the path rules refuse, such as a colon or a trailing dot, is one to rename.
                if ((include_hidden or not fn.startswith("."))
                        and reserved_paths.omission_code(child_rel) is not None
                        and not access.refuse_if_excluded(root, child_rel)):
                    withheld = release_keep is not None and path_concealed(child_rel, False)
                    report = not withheld and not unsafe_name and omission_visibility(child_rel)[0]
                    if (withheld or report) and _file_measurement(Path(dirpath) / fn, stored_entries.get(fn)) is not None:
                        pruned += int(withheld)
                        unsafe_name |= report
                continue
            # … and neither do withheld pages, so they cannot reach a count, a
            # sample, a size ranking or a junk list. Pruned silently: a
            # "hidden N" marker would itself be the oracle.
            if release_keep is not None and not release_keep(child_rel):
                pruned += 1
                continue
            kept_files.append(fn)

        yield dirpath, rp, root_rp, dirnames, filenames, kept_files, stored_entries, source, pruned, unsafe_name


def _file_measurement(path: Path, entry: store_directory.Entry | None) -> tuple[int, float] | None:
    if entry is not None and entry.meta is not None:
        return entry.meta.size, entry.meta.mtime
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or bool(
        getattr(os.path, "isjunction", lambda _path: False)(path)
    ):
        return None
    return info.st_size, info.st_mtime


def _managed_has_file(root: Path, kb_path: str, include_hidden: bool, release_keep) -> bool:
    """Whether the overview walk of the managed root would count a file, without walking its folders in the store.

    Stored pages come from one indexed read of the root's path range and are admitted in announced, prefetched
    batches; loose files come from one disk walk that stops at the first admitted file. Both apply the walk's
    folder and file rules. The marker releases nothing, so its decisions record no disclosure receipt.
    """
    from . import runtime_resources
    from .governance import egress

    if (_skips_directory(kb_path, include_hidden) or reserved_paths.classify_logical(kb_path).blocked
            or access.refuse_if_excluded(root, kb_path) or not store_directory.is_dir(root, kb_path)):
        return False
    keep = release_keep if release_keep is not None else (lambda _path: True)
    folders: dict[str, bool] = {kb_path: True}
    held: dict[str, set[str]] = {}

    def inside_kept_folders(rel: str) -> bool:
        parent = rel.rpartition("/")[0]
        if parent not in folders:
            folders[parent] = inside_kept_folders(parent) and _directory_kept(root, parent, include_hidden, None)
        return folders[parent]

    with egress.decide_without_receipt(root), store_read.snapshot(root) as view:

        def any_admitted(paths: list[str]) -> bool:
            if not paths:
                return False
            if isinstance(keep, egress.CutRelease):
                # The caller's page cut decides a stored page by membership, so no page body is read for it.
                return any(keep(path) for path in paths)
            with published_admission.deciding(paths), view.prefetch(
                paths, max_bytes=runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES,
            ):
                return bool(egress.admitted(keep, paths))

        batch: list[str] = []
        for meta in view.pages(f"{kb_path}/"):
            parent, _, name = meta.path.rpartition("/")
            held.setdefault(parent, set()).add(name)
            if inside_kept_folders(meta.path) and _file_kept_by_rules(root, meta.path, include_hidden):
                batch.append(meta.path)
            if len(batch) >= store_read.KEYS_PER_QUERY:
                if any_admitted(batch):
                    return True
                batch.clear()
        if any_admitted(batch):
            return True
        # Loose files have no admission facts, so each is decided alone; stop at the first admitted one.
        return any(keep(path) for path in _loose_managed_files(root, kb_path, include_hidden, held, set(folders)))


def _walk_enters(root: Path, kb_path: str, rel: str, include_hidden: bool) -> bool:
    """Whether the managed root's walk reaches the folder `rel` below it, under the walk's folder rules."""
    if rel != kb_path and not rel.startswith(f"{kb_path}/"):
        return False
    parts = rel.split("/")
    depth = kb_path.count("/") + 1
    return all(
        _directory_kept(root, "/".join(parts[:end]), include_hidden, None) for end in range(depth, len(parts) + 1)
    )


def _loose_managed_files(
    root: Path, kb_path: str, include_hidden: bool, held: dict[str, set[str]], stored_folders: set[str],
) -> Iterator[str]:
    """The files under the managed root that the store does not own, with the walk's rules applied.

    `held` maps a folder to the names of its stored pages, which shadow a disk file of that name. A folder
    in `stored_folders` holds pages, so the walk enters it as a stored folder and counts its disk files.
    """
    pending = [root / kb_path]
    while pending:
        directory = pending.pop()
        rel = directory.relative_to(root).as_posix()
        try:
            children = sorted(
                unowned_disk_children(root, directory, held.get(rel, ())), key=lambda child: child.name,
            )
        except (FileNotFoundError, NotADirectoryError):
            continue
        for child in children:
            child_rel = f"{rel}/{child.name}"
            if child.is_dir(follow_symlinks=False):
                disk = None if child_rel in stored_folders else Path(child.path)
                if _directory_kept(root, child_rel, include_hidden, disk):
                    pending.append(Path(child.path))
            elif (_file_kept_by_rules(root, child_rel, include_hidden)
                    and _file_measurement(Path(child.path), None) is not None):
                yield child_rel


@reader
def overview(
    root: Path | str,
    path: str = "",
    max_depth: int = DEFAULT_MAX_DEPTH,
    include_hidden: bool = False,
    samples: int = 5,
) -> dict:
    """Structure report for `root` (or the subtree `path` under it). Read-only.

    Works on vaults with no initialized managed root — the report simply
    carries `kb: {present: false}`.
    """
    from .governance import egress as _egress

    root = Path(root)
    # A restricted caller's walk and its page cut read one store snapshot, which the cut needs (D9).
    restricted = store_mode.store_mode_for_reads(root) and _egress.caller_restricted(root)
    with store_read.request_snapshot(root) if restricted else nullcontext():
        return _overview_report(root, path, max_depth, include_hidden, samples)


def _overview_report(root: Path, path: str, max_depth: int, include_hidden: bool, samples: int) -> dict:
    """`overview`'s report, read in the snapshot that `overview` holds."""
    if not root.is_dir():
        raise OverviewError("NOT_FOUND", f"no such directory: {root}")
    scan, rel = _resolve_subtree(root, path)

    # Release-plane pruning, at the walk (design D1 / finding N1c). Imported
    # lazily so this module keeps no import-time dependency on governance, and
    # `None` on an ungoverned vault means the loop below is untouched.
    #
    # It has to happen HERE rather than at the dispatcher because every number
    # this function returns — per-folder counts, frontmatter coverage, totals,
    # `largest`, `oldest_unmodified`, junk lists — is a reduction over the
    # walk. Filtering the rendered rows afterwards leaves the counts standing,
    # and a count is a sharper oracle than the row it replaced.
    from .governance import egress as _egress

    omission_visibility = _egress.browse_omission_visibility(root)
    path_concealed = _egress.browse_path_concealment(root)
    unreadable_release = False

    def note_unavailable(path: str) -> None:
        nonlocal unreadable_release
        if not unreadable_release and omission_visibility(path)[0]:
            unreadable_release = True

    release_keep = _egress.cut_release_filter(root, _egress.release_walk_filter(root, on_path_unavailable=note_unavailable))
    restricted_store_read = (
        store_mode.store_mode_for_reads(root) and _egress.caller_restricted(root)
    )

    dirstats: dict[str, _DirStat] = {}
    skipped_dirs: set[str] = set()
    oversized = 0
    zero_byte: list[str] = []
    conflicts: list[str] = []
    # The log of the saves and its archives are no files of the person, and their size tells of saves that are withheld.
    bookkeeping = {relative_posix(path, root) for path in _operation_log_paths(root)}
    sizes: list[tuple[int, str]] = []
    mtimes: list[tuple[float, str]] = []
    total_bytes = 0
    unreadable_files = 0
    skipped_unsafe_names = False
    max_depth_seen = 0

    skipped = None if restricted_store_read else skipped_dirs
    for dirpath, rp, root_rp, dirnames, filenames, kept_files, stored_entries, source, pruned, unsafe_name in _overview_walk(
        root, scan, rel, include_hidden, release_keep, skipped, omission_visibility, path_concealed,
    ):
        depth = 0 if not rp else rp.count("/") + 1
        max_depth_seen = max(max_depth_seen, depth)
        st = dirstats.setdefault(rp, _DirStat(path=rp, depth=depth))
        st.children = [f"{rp}/{d}" if rp else d for d in dirnames]

        st.pruned_direct += pruned
        skipped_unsafe_names |= unsafe_name
        if source is not None:
            source.prefetch(
                [stored_entries[fn] for fn in kept_files
                 if fn in stored_entries and stored_entries[fn].meta is not None
                 and stored_entries[fn].meta.size <= CONTENT_READ_CAP],
                max_files=CONTENT_BATCH_FILES, max_bytes=CONTENT_BATCH_BYTES,
            )
        for fn in kept_files:
            child_rel = f"{root_rp}/{fn}" if root_rp else fn
            fpath = Path(dirpath) / fn
            entry = stored_entries.get(fn)
            meta = entry.meta if entry is not None else None
            measurement = _file_measurement(fpath, entry)
            if measurement is None:
                continue
            fst_size, fst_mtime = measurement
            frel = f"{rp}/{fn}" if rp else fn
            text: str | None = None
            if fn.lower().endswith(".md") and fst_size <= CONTENT_READ_CAP:
                try:
                    if meta is not None:
                        raw = source.body(entry, max_files=CONTENT_BATCH_FILES, max_bytes=CONTENT_BATCH_BYTES)
                    else:
                        # The walk already found this entry's physical name.
                        snapshot = reserved_paths.read_generic_bytes(root, child_rel, physical=True)
                        raw, fst_mtime = snapshot.data, snapshot.mtime
                except reserved_paths.ReservedPathLeafError:
                    unreadable_files += 1
                    continue
                fst_size = len(raw)
                if fst_size <= CONTENT_READ_CAP:
                    text = raw.decode("utf-8", errors="replace")
            st.files_direct += 1
            st.names.append(fn)
            total_bytes += fst_size
            if child_rel not in bookkeeping:
                sizes.append((fst_size, frel))
            mtimes.append((fst_mtime, frel))
            if fst_size == 0:
                zero_byte.append(frel)
            low = fn.lower()
            if low.endswith(".md"):
                st.md_direct += 1
                if fst_size > CONTENT_READ_CAP:
                    oversized += 1
                    continue
                if text is None:
                    continue
                st.fm_total += 1
                if text.lstrip("﻿").startswith("---"):
                    st.fm_yes += 1
                st.wikilinks += sum(1 for _ in iter_wikilinks(_WIKILINK, text))
                st.md_links += sum(1 for _ in iter_markdown_links(_MD_LINK, text))
            else:
                st.bin_direct += 1
        name_set = set(st.names if restricted_store_read else filenames)
        for fn in st.names:
            m = _CONFLICT_NAME.match(fn)
            if (m and (m["base"] + m["ext"]) in name_set) or any(
                t in fn.lower() for t in _CONFLICT_TOKENS
            ):
                conflicts.append(f"{rp}/{fn}" if rp else fn)

    # roll direct stats up into recursive accumulators, deepest-first
    for rp in sorted(dirstats, key=lambda r: dirstats[r].depth, reverse=True):
        st = dirstats[rp]
        st.files_rec += st.files_direct
        st.md_rec += st.md_direct
        st.bin_rec += st.bin_direct
        st.fm_yes_rec += st.fm_yes
        st.fm_total_rec += st.fm_total
        st.wl_rec += st.wikilinks
        st.ml_rec += st.md_links
        st.pruned_rec += st.pruned_direct
        if rp:
            parent = rp.rsplit("/", 1)[0] if "/" in rp else ""
            pst = dirstats[parent]
            pst.files_rec += st.files_rec
            pst.md_rec += st.md_rec
            pst.bin_rec += st.bin_rec
            pst.fm_yes_rec += st.fm_yes_rec
            pst.fm_total_rec += st.fm_total_rec
            pst.wl_rec += st.wl_rec
            pst.ml_rec += st.ml_rec
            pst.pruned_rec += st.pruned_rec

    # The walk visits parents first. An empty child of a withheld folder must also disappear from totals.
    absent: set[str] = set()
    if release_keep is not None or restricted_store_read:
        for rp, st in dirstats.items():
            if not rp or st.files_rec:
                continue
            if (restricted_store_read or st.pruned_rec or rp.rpartition("/")[0] in absent
                    or path_concealed(f"{rel}/{rp}" if rel else rp, True)):
                absent.add(rp)

    # select shown folders: depth cap rolls deeper folders into ancestors,
    # breadth cap keeps the busiest children with an explicit omitted count
    shown: dict[str, int] = {}

    def _select(rp: str) -> None:
        st = dirstats[rp]
        children = st.children
        if release_keep is not None and (st.depth < max_depth or restricted_store_read):
            # Use the same visible children for the tree and its omitted count.
            children = [child for child in children if dirstats[child].files_rec > 0]
        if st.depth >= max_depth:
            shown[rp] = sum(child not in absent for child in children) if absent else len(children)
            return
        ranked = sorted(children, key=lambda c: (-dirstats[c].files_rec, c))
        keep = ranked[:BREADTH_CAP]
        shown[rp] = len(ranked) - len(keep)
        for child in sorted(keep):
            _select(child)

    _select("")

    # Scoped-probe refusal, the same shape PR #321 used for excluded subtrees:
    # A withheld subtree answers like a missing one. An owner who can learn of
    # an omission gets a partial report even if the walk could read nothing.
    if (release_keep is not None and rel and dirstats[""].files_rec == 0
            and not (unreadable_release or skipped_unsafe_names)):
        raise OverviewError("NOT_FOUND", f"no such vault path: {rel}")

    tree: list[dict] = []
    for rp in sorted(shown):
        st = dirstats[rp]
        buckets = Counter(re.sub(r"\d", "N", n) for n in st.names)
        patterns = [
            {"pattern": p, "count": c}
            for p, c in sorted(buckets.items(), key=lambda kv: (-kv[1], kv[0]))
            if c >= 2
        ][:PATTERN_CAP]
        fm_pct = (
            round(100 * st.fm_yes_rec / st.fm_total_rec, 1) if st.fm_total_rec else None
        )
        tree.append(
            {
                "path": rp,
                "depth": st.depth,
                "files_direct": st.files_direct,
                "files_recursive": st.files_rec,
                "markdown": st.md_rec,
                "binary": st.bin_rec,
                "frontmatter_pct": fm_pct,
                "wikilinks": st.wl_rec,
                "md_links": st.ml_rec,
                "name_patterns": patterns,
                "sample_names": st.names[: max(samples, 0)],
                "children_omitted": shown[rp],
            }
        )

    kb_key = managed_root_key()
    kb_path = managed_root_rel()
    kb_stat = dirstats.get(kb_key)
    kb_files = kb_stat.files_rec if kb_stat is not None else 0
    if restricted_store_read and kb_key:
        if not rel:
            kb_present = kb_files > 0
        else:
            # A scope inside the managed root that the walk would enter and that counted a file proves the marker.
            kb_present = (
                _walk_enters(root, kb_path, rel, include_hidden) and dirstats[""].files_rec > 0
            ) or _managed_has_file(root, kb_path, include_hidden, release_keep)
    else:
        # In `root` the managed root is the vault root, which exists whoever asks, so it hides nothing.
        kb_present = store_directory.is_dir(root, kb_key)
    kb: dict = {"present": False}
    if kb_present:
        kb = {"present": True, "path": kb_path}
        if not rel:
            kb["files"] = kb_files

    root_stat = dirstats[""]
    # Totals are counted after the release walk: a folder that held only
    # withheld files is not a folder the caller can see, so it is neither
    # counted nor measured for depth. (Nothing is pruned for a caller who may
    # see everything, so these are the unfiltered totals for them.)
    if absent:
        max_depth_seen = max(
            (st.depth for rp, st in dirstats.items() if rp not in absent), default=0
        )
    return {
        "scope_note": scope_note(),
        "root": rel,
        "totals": {
            "files": root_stat.files_rec,
            "dirs": len(dirstats) - 1 - len(absent),
            "markdown": root_stat.md_rec,
            "binary": root_stat.bin_rec,
            "bytes": total_bytes,
            "max_depth_seen": max_depth_seen,
        },
        "kb": kb,
        "tree": tree,
        "junk": {
            "zero_byte": sorted(zero_byte)[:JUNK_LIST_CAP],
            "sync_conflicts": sorted(conflicts)[:JUNK_LIST_CAP],
            "counts": {
                "zero_byte": len(zero_byte),
                "sync_conflicts": len(conflicts),
            },
        },
        "largest": [
            {"path": p, "bytes": s}
            for s, p in sorted(sizes, key=lambda t: (-t[0], t[1]))[:TOP_FILES_CAP]
        ],
        "oldest_unmodified": [
            {
                "path": p,
                "modified": datetime.fromtimestamp(m, tz=UTC).date().isoformat(),
            }
            for m, p in sorted(mtimes, key=lambda t: (t[0], t[1]))[:TOP_FILES_CAP]
        ],
        "skipped": {
            "dirs": sorted(skipped_dirs),
            "oversized_files": oversized,
        },
        "warnings": (["Some files could not be read. The overview is partial."]
                     if unreadable_files or unreadable_release else [])
        + (["Some names must be renamed before Evermatter can read them. The overview is partial."]
           if skipped_unsafe_names else []),
    }
