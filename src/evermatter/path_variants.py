"""Merge folder splits: sibling folders whose names are one name after NFC, casefold and separators.

A split folder (`Garden/` beside `garden/`) blocks a whole-vault export with `CASE_COLLISION`.
A folder pair that differs only by separators (`garden-tools/` beside `garden_tools/`) exports,
but divides one collection in two (`vault.folder_lookalike_key`). Writes already land in the
split's canonical spelling (`vault.canonical_variant`); this module folds what is already under
the other spellings into it.

`preview` (the dry run) lists every split with its canonical spelling, each move of a file into
it, the files that cannot move and why, and the other spellings that the apply removes once they
are empty, with those that an earlier merge left empty. Its `plan_id` binds the moves and those folders. `apply` (`dry_run=false` with that
`plan_id` and a one-line `why`) plans again, refuses a changed plan, then moves each file through
`move_file`, which rewrites the links to it. If a move would open a spelling in the store, a known blocker
leaves the vault unchanged and the preview offers no apply. A merge into an existing spelling can skip
a refused move. An interruption can leave a split to finish by repeating the merge. The apply then
removes each listed spelling that the moves left empty, with a held
`rmdir`, and logs the removal.

The merge is one-way: the bytes are kept, links are rewritten and each moved page's lineage names
its old path, but no operation moves the files back.

Each move scans the vault for the pages that link to the file, so a merge costs the vault's size
times the files it moves. A remote owner's preview and apply therefore each run as a maintenance
job (`maintenance_jobs`): neither is bound to one request, the apply reports its progress and
stops between moves when cancelled, and the job's receipt lists every planned and moved file.

The walk keeps the files an export keeps (`vault_portability.classify_artifact`), so the splits
found here are the ones that block an export.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import os
import re
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

from . import access, foreground_priority, held_fs, kbdir, maintenance_jobs, request_budget, vault
from .cli_ops import OpError

log = logging.getLogger(__name__)

MODE = "path-variants"
#: The splits, moves and other rows one answer lists; the counts cover all of them, and a job's
#: receipt lists every move and blocked file as entries.
LIST_LIMIT = 50
_WHY_BYTES = 512


@dataclasses.dataclass(frozen=True)
class _Split:
    parent: str
    spellings: tuple[str, ...]
    canonical: str | None
    #: Why the merge leaves this split to the owner, or None when it merges it.
    refusal: str | None = None

    def path(self, name: str) -> str:
        return _join(self.parent, name)


def _join(parent: str, name: str) -> str:
    return f"{parent}/{name}" if parent else name


@contextmanager
def _store_view(root: Path) -> Iterator[Any]:
    from .vault_store import mode, read

    if not mode.store_mode_for_reads(root):
        yield None
        return
    with read.snapshot(root) as view:
        yield view


def _exported(rel: str) -> bool:
    from .vault_portability import ArtifactClass, classify_artifact

    return classify_artifact(rel).artifact_class is not ArtifactClass.DISPOSABLE_RUNTIME


def _vacated(view: Any) -> frozenset[str]:
    """The disk names that the store has given up and the projector has not cleared yet."""
    return frozenset(old for _path, old in view.projection_paths() if old is not None) if view is not None else frozenset()


def sibling_names(
    root: Path, view: Any = None, vacated: Collection[str] = ()
) -> Iterator[tuple[str, list[str], list[str]]]:
    """Each folder of the vault as an export sees it: `(parent, its folders, every name in it)`.

    The names are the files an export keeps and the folders that hold one, plus, in store mode, each page and binary
    that the store holds and the folders above them, with or without a file on disk. A folder that holds only files
    the export drops (a repository's objects, an editor's cache) is no name here, so its splits are not reported or
    merged. The `path_variants` audit and the merge both group these names. A folder comes before those below it.
    A file or folder that `_access.yaml` excludes is no name here either: no reply may name it.
    """
    indexable = access.indexable_filter(root)[1]

    def opened(parent: str, names: Iterable[str]) -> list[str]:
        return [name for name in names if indexable is None or indexable(_join(parent, name))]

    folders: list[tuple[str, list[str], list[str]]] = []
    live: set[str] = set()
    for directory, subdirs, files in os.walk(root):
        request_budget.checkpoint()
        parent = Path(directory).relative_to(root).as_posix()
        parent = "" if parent == "." else parent
        subdirs[:] = sorted(opened(parent, subdirs))
        # The projector owns the old name until it removes its bytes or holds an outside edit.
        kept = [name for name in opened(parent, files)
                if (rel := _join(parent, name)) not in vacated and _exported(rel)]
        if kept and parent:
            # Every folder above a kept file holds it.
            parts = parent.split("/")
            live.update("/".join(parts[:index]) for index in range(1, len(parts) + 1))
        folders.append((parent, list(subdirs), kept))
    walked = {parent for parent, _subdirs, _kept in folders}
    # A split can stop projection before even its parent reaches the disk, so the store leads to its own folders.
    unwalked: list[str] = []

    def stored(parent: str) -> set[str]:
        if view is None:
            return set()
        children = {child.name: child.is_dir for held in (view.children, view.binary_children) for child in held(parent)}
        names = opened(parent, children)
        unwalked.extend(rel for name in names if children[name] and (rel := _join(parent, name)) not in walked)
        return set(names)

    for parent, subdirs, kept in folders:
        names = {*kept, *(name for name in subdirs if _join(parent, name) in live)}
        yield parent, subdirs, sorted(names | stored(parent))
    while unwalked:
        request_budget.checkpoint()
        parent = unwalked.pop()
        yield parent, [], sorted(stored(parent))


def sibling_groups(names: Iterable[str], is_folder: Callable[[str], bool], *, parent: str) -> list[list[str]]:
    """The sibling names under the vault-relative folder `parent` that are one name, in groups of two or more.

    Names with one `vault_name_key` group. Groups of folders only that share a
    `vault.folder_lookalike_key` join into one where `vault.separator_rule_applies(parent)`. A file never joins by separators, because `a-b.md`
    and `ab.md` can be different pages. The audit and the merge both group siblings by this rule.
    """
    by_case: dict[str, list[str]] = {}
    for name in names:
        by_case.setdefault(vault.vault_name_key(name), []).append(name)
    by_folder: dict[str, list[list[str]]] = {}
    for spellings in by_case.values():
        # Names with one case key have one folder key, so the first stands for the group.
        by_folder.setdefault(vault.folder_lookalike_key(spellings[0]), []).append(spellings)
    separators = vault.separator_rule_applies(parent)
    groups: list[list[str]] = []
    for folder_key, case_groups in by_folder.items():
        joined: list[str] = []
        for spellings in case_groups:
            # Only a group that another could join needs its names read as folders or files.
            if separators and folder_key and len(case_groups) > 1 and all(is_folder(name) for name in spellings):
                joined.extend(spellings)
            elif len(spellings) > 1:
                groups.append(spellings)
        if len(joined) > 1:
            groups.append(joined)
    return groups


def _splits(root: Path, view: Any, vacated: Collection[str]) -> tuple[list[_Split], list[str]]:
    """Every group of sibling names that are one name (`sibling_groups`), and the empty spellings to remove.

    `vault.canonical_variant` alone picks the right spelling, among the empty folders too: code or an export can need
    one that holds nothing yet. A spelling is empty when no file that an export keeps and nothing that the store holds
    lies below it, so the store's pending writes and renames, whose paths it holds, keep a folder. An earlier merge
    can leave one behind: in store mode its files leave the disk only after the moves. When every other spelling is
    empty and one of them is not the right one, there is no split; the empty ones only want removal.
    """
    found: list[_Split] = []
    emptied: list[str] = []
    for parent, subdirs, names in sibling_names(root, view, vacated):
        def is_folder(name: str, parent: str = parent) -> bool:
            return vault.folder_entries(root, view, _join(parent, name)) is not None

        # Agents change nothing outside the managed knowledge base.
        managed = kbdir.is_in_managed_root(f"{parent}/_")
        empty: set[str] = set()
        if managed and (bare := set(subdirs).difference(names)):
            # Most folders have an empty child and no twin of it: only a name that another shares is read.
            shared = {vault.folder_lookalike_key(name) for name in names}
            empty = {name for name in bare if vault.folder_lookalike_key(name) in shared and is_folder(name)}
        for group in sibling_groups([*names, *sorted(empty)], is_folder, parent=parent):
            held = [name for name in group if name not in empty]
            if not all(is_folder(name) for name in held):
                if len(held) > 1:
                    reason = "a file shares its name with another entry; rename one by hand"
                    found.append(_Split(parent, tuple(held), None, reason))
                continue
            if not held:
                continue
            canonical = vault.canonical_variant(root, parent, group, view)
            if canonical is None and managed:
                reason = "no spelling is a declared top-level folder; rename one by hand"
                found.append(_Split(parent, tuple(group), None, reason))
                continue
            spellings = [name for name in group if name in held or name == canonical]
            if len(spellings) > 1:
                reason = None if managed else "it is outside the knowledge base; rename one by hand"
                found.append(_Split(parent, tuple(spellings), canonical, reason))
            emptied.extend(
                rel for name in group if name not in spellings
                and not access.writable_reason(root, rel := _join(parent, name))
                and _kept_reason(root, view, rel) is None
            )
    return found, emptied


def _files_under(root: Path, view: Any, folder: str, *, vacated: Iterable[str] = ()) -> list[str]:
    """Every file below `folder` that an export keeps, hidden ones included, from the disk and the store's records.

    A file the export drops is never moved, so a folder that holds one is never emptied.
    """
    files: set[str] = set()
    for directory, _subdirs, names in os.walk(root / folder):
        request_budget.checkpoint()
        base = Path(directory).relative_to(root).as_posix()
        files.update(rel for name in names if _exported(rel := f"{base}/{name}"))
    if view is not None:
        files.difference_update(vacated)
        files.update(held.path for records in (view.pages, view.binaries) for held in records(f"{folder}/"))
    return sorted(files)


def _lost_originals(root: Path, view: Any, folder: str) -> set[str]:
    """The binaries that the store records below `folder` and whose bytes are neither at that path nor held elsewhere.

    The file is missing, or an earlier move of it is not finished. A move of the record alone, or of its card alone,
    would leave the bytes in one place and what names them in another.
    """
    from . import originals, reserved_paths
    from .vault_store import targets

    lost: set[str] = set()
    for record in view.binaries(f"{folder}/"):
        if (root / record.path).is_file():
            continue
        try:
            held = originals.pooled(root, record.path) or targets.evicted_original(root, record.path)
        except (ValueError, OpError, reserved_paths.ReservedPathLeafError):
            held = None  # Nothing proves where its bytes are.
        if held is None:
            lost.add(record.path)
    return lost


def _candidates(
    root: Path, view: Any, folder: str, vacated: Collection[str]
) -> tuple[dict[str, str | None], list[dict]]:
    """The files that move out of `folder`, and the ones that do not with the reason, from one walk.

    A captured artifact moves with its page, so only the page of a pair is a candidate.
    """
    from .move_file import MoveFileError, _paired_artifact
    from .vault_store import ownership

    indexable = access.indexable_filter(root)[1]
    # A file in an `excluded` folder stays where it is, and the plan does not name it.
    files = [rel for rel in _files_under(root, view, folder, vacated=vacated) if indexable is None or indexable(rel)]
    present = set(files)
    lost = _lost_originals(root, view, folder) if view is not None else set()
    candidates: dict[str, str | None] = {}
    hidden: list[dict] = []
    partners: dict[str, tuple[str, str]] = {}
    # Classify either half once, with the same bounded body window used for generic page reads.
    with view.prefetch(files, max_bytes=8 * 1024 * 1024) if view is not None else nullcontext():
        held = view.page_metas(files).__contains__ if view is not None else None
        for rel in files:
            request_budget.checkpoint()
            if Path(rel).name.startswith("."):
                hidden.append({"path": rel, "code": "HIDDEN_FILE", "reason": "move or delete a hidden file by hand"})
                continue
            try:
                pair = partners.pop(rel, None) or _paired_artifact(root, rel, held)
            except MoveFileError as error:
                hidden.append({"path": rel, **error.as_dict()})
                continue
            # A card whose picture is missing is no pair, so its name says which one it describes.
            named = rel if rel in lost else pair[1] if pair is not None else rel.removesuffix(".md")
            if named in lost:
                reason = f"the file of {named} is missing; restore it, or merge again once its last move is finished"
                hidden.append({"path": rel, "code": "MISSING_ORIGINAL", "reason": reason})
                continue
            if pair is not None:
                page, original = pair
                if rel == page and ownership.is_markdown(original) and original not in present:
                    if vault.folder_entries(root, view, original) is not None or (root / original).is_symlink():
                        # The move refuses a folder or a link at the original's path as it does here: no
                        # restore can clear it, and a link to a folder is no folder to `folder_entries`.
                        code, reason = "MOVE_FAILED", f"{original} is not one ordinary file; make it one before merging"
                    else:
                        code, reason = "MISSING_ORIGINAL", f"restore {original} before merging"
                    hidden.append({"path": rel, "code": code, "reason": reason})
                    continue
                sibling = original if rel == page else page
                if sibling > rel and sibling in present:
                    partners[sibling] = pair
                if rel == original and page in present:
                    continue
            candidates[rel] = pair[1] if pair is not None and pair[0] == rel else None
    return candidates, hidden


def _destinations(
    root: Path, view: Any, split: _Split, name: str, candidates: dict[str, str | None], planned: set[str]
) -> Iterator[dict]:
    """Read the store's destinations in batches, then reserve both names of each pair in plan order."""
    from .move_file import _original_destination
    from .vault_store import ownership

    units = []
    for rel, original in candidates.items():
        rest = rel[len(split.path(name)) + 1 :]
        target = vault.respell_new_path(root, f"{split.path(split.canonical)}/{rest}", replacing=rel)
        unit = {"from": rel, "to": target}
        if original is not None:
            unit["original"] = {"from": original, "to": _original_destination(rel, original, target)}
        units.append(unit)
    held = view.held_pages(f["to"] for unit in units for f in _members(unit)) if view is not None else ()
    for unit in units:
        for member in _members(unit):
            path = member["to"]
            if (protected := access.writable_reason(root, path)) is not None:  # Before the look at what lies there.
                for source in _members(unit):
                    yield {"path": source["from"], "code": "READONLY_PROTECTED", "reason": protected}
                break
            page = ownership.is_markdown(path)
            recorded = path in held or view is not None and not page and view.binary(path) is not None
            if recorded or os.path.lexists(root / path) or vault.vault_name_key(path) in planned:
                for source in _members(unit):
                    yield {"path": source["from"], "code": "DESTINATION_TAKEN", "reason": f"{path} already exists"}
                break
            # A page commits without its folder on disk; a binary's bytes need one.
            on_disk = view is not None and not page and os.path.lexists(root / member["from"])
            if on_disk and (twin := vault.folder_twin_on_disk(root, path)):
                folder = "/".join(path.split("/")[: twin.count("/") + 1])
                reason = vault.barred_folder_reason(root, folder, twin)
                for source in _members(unit):
                    yield {"path": source["from"], "code": "PATH_VARIANT_EXISTS", "reason": reason}
                break
        else:
            planned.update(vault.vault_name_key(f["to"]) for f in _members(unit))
            yield unit


def _kept_reason(root: Path, view: Any, folder: str) -> str | None:
    """Why the merge may not remove `folder` as an empty tree, or None when its tree is folders only."""
    if _files_under(root, view, folder):
        return "files are still under it"
    for directory, subdirs, files in os.walk(root / folder):
        request_budget.checkpoint()
        if any((Path(directory) / name).is_symlink() for name in (*subdirs, *files)):
            return "a link is under it; remove the folder by hand"
        if files:
            # The export drops these files (an editor's or a system's), so the split no longer blocks it; the merge
            # never deletes a file, so the owner removes the folder.
            return "only files an export drops are under it; remove the folder by hand"
    return None


def _tree(root: Path, folder: str) -> list[str]:
    """Every folder of a tree, deepest first."""
    folders = [Path(directory).relative_to(root).as_posix() for directory, _subdirs, _files in os.walk(root / folder)]
    return sorted(folders, key=lambda rel: (-rel.count("/"), rel))


def _spelling_reason(root: Path, view: Any, folder: str) -> str | None:
    """Why the merge may not remove the spelling `folder`, or None when another spelling beside it is the right one.

    `vault.canonical_variant` answers from what the store and the disk hold now, after the moves.
    """
    parent, _, name = folder.rpartition("/")
    names = {*vault._listed(root / parent), *(vault.stored_names(view, parent) if view is not None else ())}  # noqa: SLF001
    folders = [other for other in names if vault.folder_entries(root, view, _join(parent, other)) is not None]
    group = next((group for group in sibling_groups(folders, lambda _name: True, parent=parent) if name in group), None)
    if group is None:
        return "it is no longer a split"
    canonical = vault.canonical_variant(root, parent, group, view)
    if canonical is None:
        return "no spelling is a declared top-level folder; rename one by hand"
    return "it is the right spelling now; merge again" if canonical == name else None


def _plan(root: Path) -> dict[str, Any]:
    from .vault_store import read

    with read.request_snapshot(root), _store_view(root) as view:
        vacated = _vacated(view)
        splits, emptied = _splits(root, view, vacated)
        moves: list[dict] = []
        blocked: list[dict] = []
        folders: list[str] = []
        listed: list[dict] = []
        folded: list[str] = []
        planned: set[str] = set()
        for split in splits:
            maintenance_jobs.checkpoint("planning")
            if any(split.parent == path or split.parent.startswith(f"{path}/") for path in folded):
                # A split inside a spelling that folds into another is planned with that spelling.
                continue
            row: dict[str, Any] = {"parent": split.parent, "canonical": split.canonical, "variants": []}
            refusal = split.refusal or next(
                (reason for name in split.spellings if (reason := access.writable_reason(root, split.path(name)))),
                None,
            )
            if refusal is not None:
                row["mergeable"] = False
                row["reason"] = refusal
                row["variants"] = [{"name": name} for name in split.spellings]
                listed.append(row)
                continue
            folded.extend(split.path(name) for name in split.spellings if name != split.canonical)
            for name in split.spellings:
                if name == split.canonical:
                    row["variants"].append({"name": name, "canonical": True})
                    continue
                folders.append(split.path(name))
                candidates, hidden = _candidates(root, view, split.path(name), vacated)
                blocked.extend(hidden)
                for unit in _destinations(root, view, split, name, candidates, planned):
                    if "to" in unit:
                        moves.append(unit)
                    else:
                        blocked.append(unit)
                files = len(hidden) + len(candidates) + sum(original is not None for original in candidates.values())
                row["variants"].append({"name": name, "files": files})
            listed.append(row)
        # Below a spelling that folds, the removal of its emptied tree takes them along.
        folders.extend(path for path in emptied if not any(path.startswith(f"{folder}/") for folder in folded))
        opens_spelling = view is not None and any(
            not view.holds_below(folder) for folder in dict.fromkeys(map(_fold, moves))
        )
    plan_id = maintenance_jobs.plan_identity(MODE, {}, [
        *(("move", unit["from"], unit["to"]) for unit in moves),
        *(("pair", unit["from"], unit["original"]["from"], unit["original"]["to"]) for unit in moves if "original" in unit),
        *(("folder", rel) for rel in folders),
    ])
    return {
        "moves": moves,
        "folders": folders,
        "blocked": blocked,
        "refused_splits": [row for row in listed if row.get("mergeable") is False],
        "opens_spelling": opens_spelling,
        "public": {
            "mode": MODE,
            "plan_id": plan_id,
            "split_count": len(splits),
            "splits": listed[:LIST_LIMIT],
            "move_count": len(moves),
            "moves": moves[:LIST_LIMIT],
            "blocked_count": len(blocked),
            "blocked": blocked[:LIST_LIMIT],
            # The other spellings: the apply removes each one that its moves leave empty.
            "folder_count": len(folders),
            "folders": folders[:LIST_LIMIT],
        },
    }


def _members(unit: dict) -> Iterator[dict]:
    """A capture is one move for cancellation and two paths in the owner's receipt."""
    yield unit
    if "original" in unit:
        yield unit["original"]


def preview(vault_root: Path) -> dict[str, Any]:
    """Read-only: each split, every move into its canonical spelling, and the folders the merge removes.

    A list longer than `LIST_LIMIT` is cut, and its count says so; a job's receipt lists every move
    and every blocked file as entries.
    """
    root = Path(vault_root)
    plan = _plan(root)
    stopped = _check_new_spelling(root, plan)
    public = dict(plan["public"])
    # A job's receipt drops a long list from the report, so each row is also an entry.
    if stopped is None:
        maintenance_jobs.record_planned((file["from"], file["to"]) for unit in plan["moves"] for file in _members(unit))
        maintenance_jobs.record_planned((folder, "removed once empty") for folder in plan["folders"])
        if plan["moves"] or plan["folders"]:
            public["apply"] = {
                "tool": "maintain_memory",
                "args": {"mode": MODE, "dry_run": False, "plan_id": public["plan_id"], "why": "<reason>"},
            }
    else:
        public.update(
            move_count=0, moves=[], folder_count=0, folders=[],
            blocked_count=len(plan["blocked"]), blocked=plan["blocked"][:LIST_LIMIT],
            message=stopped["reason"],
        )
    maintenance_jobs.record_planned(
        (
            *((row["path"], f"{row['code']}: {row['reason']}") for row in plan["blocked"]),
            *(
                (f"{row['parent']}/{row['variants'][0]['name']}" if row["parent"] else row["variants"][0]["name"], row["reason"])
                for row in plan["refused_splits"]
            ),
        ),
        kind=maintenance_jobs.SKIPPED_PAGE,
    )
    return public


def _check_new_spelling(root: Path, plan: dict[str, Any]) -> dict | None:
    """Find blockers before any move can leave a new split in the store."""
    if not plan["opens_spelling"]:
        return None
    blocked = plan["blocked"]
    if not (blocked or plan["refused_splits"]):
        checked_moves = []
        total = len(plan["moves"])
        for index, unit in enumerate(plan["moves"]):
            maintenance_jobs.checkpoint("checking", done=index, total=total)
            try:
                checked = _previewed(root, unit)
            except maintenance_jobs.HoldUnavailable as busy:
                return {"code": busy.code, "reason": f"Nothing will move until the vault is free. {busy.message}"}
            if "digest" in checked:
                checked_moves.append(checked)
            else:
                blocked.extend(
                    {"path": file["from"], "code": checked["code"], "reason": checked["reason"]}
                    for file in _members(unit)
                )
        if not blocked:
            plan["moves"] = checked_moves
            return None
    return {"code": "MERGE_BLOCKED", "reason": "Nothing will move until the blockers are cleared."}


def _validate(plan_id: object, why: object) -> None:
    if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_id):
        raise ValueError("INVALID_ARGUMENTS: path-variants apply requires the preview plan_id")
    if not isinstance(why, str) or not why.strip() or len(why.encode("utf-8")) > _WHY_BYTES or "\n" in why:
        raise ValueError("INVALID_ARGUMENTS: path-variants apply requires a one-line why")


def apply(vault_root: Path, *, plan_id: str, why: str) -> dict[str, Any]:
    """Move every planned file into its canonical spelling, then remove the spellings left empty."""
    _validate(plan_id, why)
    root = Path(vault_root)
    # Planning walks the vault, so it holds no boundary; each move holds it only while it commits.
    plan = _plan(root)
    maintenance_jobs.require_current_plan(MODE, plan_id, plan["public"]["plan_id"], "the folder splits")
    moved: list[dict] = []
    skipped: list[dict] = []
    # Each reason says what a person does first, before a new preview.
    remaining = [
        {"parent": row["parent"], "spellings": [variant["name"] for variant in row["variants"]], "reason": row["reason"]}
        for row in plan["refused_splits"]
    ]
    stopped = _check_new_spelling(root, plan)
    blocked = plan["blocked"]
    total = len(plan["moves"])
    interruption: BaseException | None = None
    unattempted = total
    if stopped is not None:
        maintenance_jobs.record_planned(
            ((row["path"], f"{row['code']}: {row['reason']}") for row in blocked),
            kind=maintenance_jobs.SKIPPED_PAGE,
        )

    def skip(unit: dict, outcome: dict) -> None:
        skipped.append(outcome)
        maintenance_jobs.record_planned(
            [(file["from"], f"{outcome['code']}: {outcome['reason']}") for file in _members(unit)],
            kind=maintenance_jobs.SKIPPED_PAGE,
        )

    for index, unit in enumerate(plan["moves"] if stopped is None else ()):
        try:
            maintenance_jobs.checkpoint("moving", done=index, total=total)
            outcome = _move(root, unit)
        except maintenance_jobs.HoldUnavailable as busy:
            stopped = {"code": busy.code, "reason": f"{busy.message.rstrip('.')}. The folder clean-up was not attempted"}
            unattempted = index
            break
        except (maintenance_jobs.JobStop, foreground_priority.BulkCancelled) as error:
            interruption = error
            stopped = _interrupted(error)
            unattempted = index
            break
        if "to" in outcome:
            moved.append(outcome)
            maintenance_jobs.record_paths([file["to"] for file in _members(outcome)], committed=True)
        else:
            skip(unit, outcome)
            if plan["opens_spelling"]:
                # This refusal appeared after checking the plan. Keep the work
                # already done and let a new preview see the changed vault.
                stopped = {"code": outcome["code"], "reason": outcome["reason"]}
                unattempted = index + 1
                break
    if stopped is not None:
        for unit in plan["moves"][unattempted:]:
            skip(unit, _skipped(unit, stopped["code"], "not attempted"))
    removed: list[str] = []
    kept: list[dict] = []
    rebuilt: str | None = None
    if stopped is None:
        try:
            maintenance_jobs.checkpoint("folders", done=total, total=total)
            removed, kept, stopped, rebuilt = _remove_emptied(root, plan["folders"], plan_id, why)
        except (maintenance_jobs.JobStop, foreground_priority.BulkCancelled) as error:
            interruption = error
            stopped = _interrupted(error)
    unfinished_folders = []
    if stopped is not None and (moved or removed or interruption is not None or unattempted < total):
        reason = stopped["reason"].rstrip(".")
        stopped["reason"] = f"{reason}. Preview and repeat the merge to finish any split it left."
        removed_paths = set(removed)
        unfinished_folders = [folder for folder in plan["folders"] if folder not in removed_paths]
    # A blocked file can lie in a folder that only the store holds, so no kept folder on disk speaks for it.
    complete = not (skipped or kept or blocked or remaining) and stopped is None
    outcome = {
        "outcome": "committed" if complete and (moved or removed) else "partial" if moved or removed else "unchanged",
        "moved_count": len(moved),
        "moved": moved[:LIST_LIMIT],
        "skipped_count": len(skipped),
        "skipped": skipped[:LIST_LIMIT],
        **({"blocked_count": len(blocked), "blocked": blocked[:LIST_LIMIT]} if blocked else {}),
        "removed_folders": removed,
        "kept_folders": kept,
        **({"unfinished_folder_count": len(unfinished_folders),
            "unfinished_folders": unfinished_folders[:LIST_LIMIT]} if unfinished_folders else {}),
        "remaining_split_count": len(remaining),
        "remaining_splits": remaining[:LIST_LIMIT],
        **({"stopped": stopped} if stopped is not None else {}),
        **({"warnings": [rebuilt]} if rebuilt is not None else {}),
        **({"next": {"tool": "maintain_memory", "args": {"mode": MODE}}} if not complete else {}),
    }
    # A cancelled job keeps its terminal state and names completed moves in its receipt.
    maintenance_jobs.note(**outcome)
    if interruption is not None:
        raise interruption
    return {"mode": MODE, "plan_id": plan_id, **outcome}


def _interrupted(error: maintenance_jobs.JobStop | foreground_priority.BulkCancelled) -> dict[str, str]:
    return {"code": getattr(error, "code", "INTERRUPTED"), "reason": "The merge was interrupted"}


def _remove_emptied(
    root: Path, folders: list[str], plan_id: str, why: str
) -> tuple[list[str], list[dict], dict | None, str | None]:
    """Remove each listed spelling that holds nothing and is not the right one, under the boundary.

    Returns the folders removed, those kept with why, why removal stopped, if it did, and the
    warning when the log was missing and built again.
    """
    removed: list[str] = []
    kept: list[dict] = []
    rebuilt: str | None = None

    def remove(_boundary: Any) -> dict | None:
        """Remove what is still an empty split; why removal stopped, if it did."""
        nonlocal rebuilt
        with _store_view(root) as view:
            trees: list[list[str]] = []
            for folder in folders:
                parent, _, name = folder.rpartition("/")
                # A volume that folds case answers for a spelling that it does not list: that folder is another one.
                if name not in vault._listed(root / parent):  # noqa: SLF001
                    continue
                reason = (
                    access.writable_reason(root, folder)
                    or _kept_reason(root, view, folder)
                    or _spelling_reason(root, view, folder)
                )
                if reason is not None:
                    kept.append({"path": folder, "reason": reason})
                else:
                    trees.append(_tree(root, folder))
            if not trees:
                return None
            if _removal_log(root, plan_id, [tree[-1] for tree in trees], why).entry_left_out:
                # The log entry is the record of what was removed; without it nothing is removed.
                return {
                    "code": "PATH_VARIANT_AUDIT_UNAVAILABLE",
                    "reason": "the vault log is required to record the removal; no folder was removed",
                }
            for tree in trees:
                done = _remove_tree(root, tree)
                removed.extend(done)
                if len(done) < len(tree):
                    # Only a write from outside the service can refill a folder checked under the boundary.
                    kept.append({"path": tree[-1], "reason": "a file appeared in it during the removal"})
            if removed:
                # The entry names what was removed.
                log_plan = _removal_log(root, plan_id, removed, why)
                vault.batch_atomic_write(list(log_plan.writes), vault_root=root)
                rebuilt = log_plan.warning
        return None

    try:
        stopped = maintenance_jobs.in_hold(root, "path_variants_commit", remove)
    except maintenance_jobs.HoldUnavailable as busy:
        # Nothing was removed; the moves are committed and the next preview lists these folders again.
        stopped = {"code": busy.code, "reason": busy.message}
    return removed, kept, stopped, rebuilt


def _remove_tree(root: Path, tree: list[str]) -> list[str]:
    """Remove an empty tree's folders, deepest first, stopping at the first that cannot go."""
    removed: list[str] = []
    acquired = held_fs.acquire(root)
    if not acquired.ok:
        raise ValueError("PATH_GUARD_UNSAFE: held filesystem route is unavailable")
    with acquired.require() as filesystem:
        for rel in tree:
            found = filesystem.parent(rel, access="mutate")
            if not found.ok:
                break
            with found.require() as held:
                if not filesystem.unlink_directory(held).ok:
                    break
            removed.append(rel)
    return removed


def _removal_log(root: Path, plan_id: str, folders: list[str], why: str) -> Any:
    return vault.plan_log_writes(
        root,
        date_iso=dt.date.today().isoformat(),
        op="maintain_memory",
        rel_path_no_ext=folders[-1],
        body="Removed empty path-variant folders "
        + json.dumps(
            {"plan_id": plan_id, "folders": folders, "rationale": why},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
        operation_token=f"{MODE}:{plan_id}",
    )


def _previewed(root: Path, unit: dict) -> dict:
    """The unit with its `move_file` preview: the digest the commit passes, or why it is blocked."""
    from .move_file import MoveFileError, move_file

    try:
        result = move_file(
            root, old_path=unit["from"], new_path=unit["to"], update_wikilinks=True, preview=True,
            folds_into=_fold(unit),
        )
    except (MoveFileError, OpError) as error:
        # A preview writes nothing, so a refusal skips only this unit; a programming error is neither and
        # keeps its traceback. A derived store that lags (DERIVED_BEHIND) is one such refusal; a job's stop
        # (JobStop, BulkCancelled) is a BaseException and still ends the job.
        if isinstance(error, OpError) and error.code == "MUTATION_BUSY":
            # The vault stayed busy for the whole wait of the preview, as for a commit hold that never began: the
            # units left would each wait as long, so `apply` ends with what moved and names them not attempted.
            raise maintenance_jobs.HoldUnavailable(
                error.code, error.message, error.remediation, details=error.details
            ) from error
        # Names the refusal without the page text its reason may carry; the unit's row has the reason.
        log.warning("path-variants preview skipped a unit: code=%s error=%s", error.code, type(error).__name__)
        if isinstance(error, MoveFileError):
            return {**unit, **error.as_dict()}
        return {**unit, "code": error.code, "reason": error.message}
    refused = [row for row in result.referrers if row.get("outcome") == "refused"]
    if refused or result.preview_digest is None:
        first = refused[0] if refused else {"code": "MOVE_REFUSED", "cause": "the move cannot commit"}
        return {**unit, "code": first.get("code"), "reason": f"{first.get('path', unit['from'])}: {first.get('cause')}"}
    return {**unit, "digest": result.preview_digest}


def _fold(unit: dict) -> str:
    """The folder that the unit's split folds into: its new path up to the first name that the merge respells."""
    new = unit["to"].split("/")
    depth = next(index for index, (old, name) in enumerate(zip(unit["from"].split("/"), new, strict=False)) if old != name)
    return "/".join(new[: depth + 1])


def _move(root: Path, unit: dict) -> dict:
    """Preview one move and commit it with that preview's digest: where it landed, or why it did not move."""
    from .move_file import MoveFileError, move_file
    from .pointer_write import PREVIEW_REQUIRED

    for attempt in (1, 2):
        previewed = unit if attempt == 1 and "digest" in unit else _previewed(root, unit)
        if "digest" not in previewed:
            return _skipped(unit, previewed["code"], previewed["reason"], previewed.get("diagnostics", ""))
        try:
            # The hold waits out another writer's turn instead of failing the move.
            result = maintenance_jobs.in_hold(
                root,
                "path_variants_move",
                lambda _boundary, digest=previewed["digest"]: move_file(
                    root,
                    old_path=unit["from"],
                    new_path=unit["to"],
                    update_wikilinks=True,
                    preview_digest=digest,
                    # Keeps the bytes of each append-only page the move repoints, owner-only.
                    record_repoints=True,
                    folds_into=_fold(unit),
                ),
            )
        except MoveFileError as error:
            if error.code == PREVIEW_REQUIRED:
                # A page this move rewrites changed between its preview and its commit.
                continue
            return _skipped(unit, error.code, error.reason, error.diagnostics)
        moved = {"from": result.old_path, "to": result.new_path}
        if result.paired_original is not None:
            original, destination = result.paired_original
            moved["original"] = {"from": original, "to": destination}
        return moved
    return _skipped(unit, PREVIEW_REQUIRED, "its referrers kept changing; preview again")


def _skipped(unit: dict, code: str, reason: str, diagnostics: str = "") -> dict:
    """A unit that did not move, and why: a capture names its original beside its note."""
    row = {"path": unit["from"], "code": code, "reason": reason}
    if diagnostics:
        row["diagnostics"] = diagnostics
    if "original" in unit:
        row["original"] = unit["original"]["from"]
    return row
