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
`move_file`, which rewrites the links to it. A file whose move `move_file` refuses is skipped and
listed. The apply then removes each listed spelling that the moves left empty, with a held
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
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

from . import access, held_fs, kbdir, maintenance_jobs, request_budget, vault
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
        return f"{self.parent}/{name}" if self.parent else name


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


@dataclasses.dataclass
class _Projection:
    pending: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    vacated: set[str] = dataclasses.field(default_factory=set)

    @classmethod
    def read(cls, view: Any) -> _Projection:
        # A split can stop projection before even its parent reaches disk.
        result = cls()
        if view is not None:
            for path, old in view.projection_paths():
                if old is not None:
                    result.vacated.add(old)
                while path:
                    parent, _, name = path.rpartition("/")
                    children = result.pending.setdefault(parent, set())
                    if name in children:
                        break
                    children.add(name)
                    path = parent
        return result


def sibling_names(
    root: Path, view: Any = None, projection: _Projection | None = None
) -> Iterator[tuple[str, list[str], list[str]]]:
    """Each folder of the vault as an export sees it: `(parent, its folders, every name in it)`.

    The names are the files an export keeps and the folders that hold one, plus, in store mode,
    the stored pages and folders below it. A folder that holds only files the export drops (a
    repository's objects, an editor's cache) is no name here, so its splits are not reported or
    merged. The `path_variants` audit and the merge both group these names.
    """
    projection = projection or _Projection.read(view)
    pending = dict(projection.pending)
    folders: list[tuple[str, list[str], list[str]]] = []
    live: set[str] = set()
    for directory, subdirs, files in os.walk(root):
        request_budget.checkpoint()
        subdirs.sort()
        parent = Path(directory).relative_to(root).as_posix()
        parent = "" if parent == "." else parent
        # The projector owns the old name until it removes its bytes or holds an outside edit.
        kept = [name for name in files if (rel := f"{parent}/{name}" if parent else name) not in projection.vacated
                and _exported(rel)]
        if kept and parent:
            # Every folder above a kept file holds it.
            parts = parent.split("/")
            live.update("/".join(parts[:index]) for index in range(1, len(parts) + 1))
        folders.append((parent, list(subdirs), kept))
    for parent, subdirs, kept in folders:
        names = {*kept, *(name for name in subdirs if (f"{parent}/{name}" if parent else name) in live)}
        if view is not None:
            names.update(child.name for child in view.children(parent))
            pending.pop(parent, None)
        yield parent, subdirs, sorted(names)
    for parent in sorted(pending):
        request_budget.checkpoint()
        yield parent, [], sorted(pending[parent])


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


def _splits(root: Path, view: Any, projection: _Projection) -> list[_Split]:
    """Every group of sibling names that are one name (`sibling_groups`)."""
    found: list[_Split] = []
    for parent, _subdirs, names in sibling_names(root, view, projection):
        entries = _entries_reader(root, view, parent)
        for spellings in sibling_groups(names, lambda name, entries=entries: entries(name) is not None, parent=parent):
            folders = [name for name in spellings if entries(name) is not None]
            # The store decides between the spellings that it holds files under; one that only the disk shows folds
            # into them.
            held = [name for name in folders if view is not None and view.holds_below(f"{parent}/{name}" if parent else name)]
            canonical = (
                vault.canonical_variant(root, parent, held or spellings, entries)
                if len(folders) == len(spellings)
                else None
            )
            if len(folders) < len(spellings):
                refusal = "a file shares its name with another entry; rename one by hand"
            elif not kbdir.is_in_managed_root(f"{parent}/_"):
                # Agents change nothing outside the managed knowledge base.
                refusal = "it is outside the knowledge base; rename one by hand"
            elif canonical is None:
                stored = "stored " if held else ""
                refusal = f"no {stored}spelling is a declared top-level folder; rename one by hand"
            else:
                refusal = None
            found.append(_Split(parent, tuple(spellings), canonical, refusal))
    return found


def _empty_twins(root: Path, view: Any, projection: _Projection) -> list[str]:
    """Every folder with no file in its tree beside a sibling folder of the same name that holds one.

    An earlier merge can leave one behind: in store mode its files leave the disk only after the moves, so the
    folder still held them when that merge looked. No export sees it, so it is no split; it only wants removal.
    """
    found: list[str] = []
    for parent, subdirs, names in sibling_names(root, view, projection):
        held = set(names)
        hollow = {name for name in subdirs if name not in held}
        if not hollow or not kbdir.is_in_managed_root(f"{parent}/_"):
            continue
        # Only a name that a hollow folder could share is read: most folders have a hollow child and no twin.
        shared = {vault.folder_lookalike_key(name) for name in hollow}
        alike = [name for name in names if vault.folder_lookalike_key(name) in shared]
        if not alike:
            continue
        entries = _entries_reader(root, view, parent)
        folders = [name for name in alike if entries(name) is not None]
        for group in sibling_groups([*folders, *sorted(hollow)], lambda _name: True, parent=parent):
            if not hollow.issuperset(group):
                paths = [f"{parent}/{name}" if parent else name for name in group if name in hollow]
                found.extend(path for path in paths if not access.writable_reason(root, path)
                             and _empty_tree(root, view, path) is not None)
    return found


def _entries_reader(root: Path, view: Any, parent: str) -> Callable[[str], set[str] | None]:
    def entries(name: str) -> set[str] | None:
        return vault.folder_entries(root, view, f"{parent}/{name}" if parent else name)

    return entries


def _files_under(root: Path, view: Any, folder: str, *, vacated: Iterable[str] = ()) -> list[str]:
    """Every file below `folder` that an export keeps, hidden ones included, from the disk and the store.

    A file the export drops is never moved, so a folder that holds one is never emptied.
    """
    files: set[str] = set()
    for directory, _subdirs, names in os.walk(root / folder):
        request_budget.checkpoint()
        base = Path(directory).relative_to(root).as_posix()
        files.update(rel for name in names if _exported(rel := f"{base}/{name}"))
    if view is not None:
        files.difference_update(vacated)
        files.update(page.path for page in view.pages(f"{folder}/"))
    return sorted(files)


def _candidates(root: Path, view: Any, folder: str, projection: _Projection) -> tuple[dict[str, str | None], list[dict]]:
    """The files that move out of `folder`, and the hidden files that do not, from one walk.

    A captured artifact moves with its page, so only the page of a pair is a candidate.
    """
    from .move_file import MoveFileError, _paired_artifact
    from .vault_store import ownership

    files = _files_under(root, view, folder, vacated=projection.vacated)
    present = set(files)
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
            if path in held or os.path.lexists(root / path) or vault.vault_name_key(path) in planned:
                for source in _members(unit):
                    yield {"path": source["from"], "code": "DESTINATION_TAKEN", "reason": f"{path} already exists"}
                break
            # A page commits without its folder on disk; a binary's bytes need one.
            on_disk = view is not None and not ownership.is_markdown(path) and os.path.lexists(root / member["from"])
            if on_disk and (twin := vault.folder_twin_on_disk(root, path)):
                reason = f"{twin} stands on disk in place of the stored folder; rename it to the stored spelling by hand"
                for source in _members(unit):
                    yield {"path": source["from"], "code": "PATH_VARIANT_EXISTS", "reason": reason}
                break
        else:
            planned.update(vault.vault_name_key(f["to"]) for f in _members(unit))
            yield unit


def _empty_tree(root: Path, view: Any, folder: str) -> list[str] | None:
    """Every folder of a tree that holds no file, deepest first, or None when it holds one."""
    if _files_under(root, view, folder) or any(files for _directory, _subdirs, files in os.walk(root / folder)):
        return None
    folders = [
        Path(directory).relative_to(root).as_posix() for directory, _subdirs, _files in os.walk(root / folder)
    ]
    return sorted(folders, key=lambda rel: (-rel.count("/"), rel))


def _plan(root: Path) -> dict[str, Any]:
    from .vault_store import read

    with read.request_snapshot(root), _store_view(root) as view:
        projection = _Projection.read(view)
        splits = _splits(root, view, projection)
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
                candidates, hidden = _candidates(root, view, split.path(name), projection)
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
        folders.extend(path for path in _empty_twins(root, view, projection)
                       if not any(path.startswith(f"{folder}/") for folder in folded))
    plan_id = maintenance_jobs.plan_identity(MODE, {}, [
        *(("move", unit["from"], unit["to"]) for unit in moves),
        *(("pair", unit["from"], unit["original"]["from"], unit["original"]["to"]) for unit in moves if "original" in unit),
        *(("folder", rel) for rel in folders),
    ])
    return {
        "moves": moves,
        "folders": folders,
        "blocked": blocked,
        "listed": listed,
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
    # A job's receipt drops a long list from the report, so each row is also an entry.
    maintenance_jobs.record_planned((file["from"], file["to"]) for unit in plan["moves"] for file in _members(unit))
    maintenance_jobs.record_planned((folder, "removed once empty") for folder in plan["folders"])
    maintenance_jobs.record_planned(
        (
            *((row["path"], f"{row['code']}: {row['reason']}") for row in plan["blocked"]),
            *(
                (f"{row['parent']}/{row['variants'][0]['name']}" if row["parent"] else row["variants"][0]["name"], row["reason"])
                for row in plan["listed"]
                if row.get("mergeable") is False
            ),
        ),
        kind=maintenance_jobs.SKIPPED_PAGE,
    )
    public = dict(plan["public"])
    if plan["moves"] or plan["folders"]:
        public["apply"] = {
            "tool": "maintain_memory",
            "args": {"mode": MODE, "dry_run": False, "plan_id": public["plan_id"], "why": "<reason>"},
        }
    return public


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
    total = len(plan["moves"])
    stopped: dict | None = None

    def skip(unit: dict, outcome: dict) -> None:
        skipped.append(outcome)
        maintenance_jobs.record_planned(
            [(file["from"], f"{outcome['code']}: {outcome['reason']}") for file in _members(unit)],
            kind=maintenance_jobs.SKIPPED_PAGE,
        )

    for index, unit in enumerate(plan["moves"]):
        maintenance_jobs.checkpoint("moving", done=index, total=total)
        try:
            outcome = _move(root, unit)
        except maintenance_jobs.HoldUnavailable as busy:
            # The vault stayed busy for the whole wait, so the units left would each wait as long: end with
            # what moved and name every unit not attempted. Raised past the moves, the busy refusal would end the
            # job with its committed moves unreported (an uncertain terminal). The folder clean-up that follows the
            # moves is not attempted either, which empty removed and kept folder lists alone would not say.
            stopped = {"code": busy.code, "reason": f"{busy.message}; folder clean-up was not attempted"}
            for left in plan["moves"][index:]:
                skip(left, _skipped(left, busy.code, f"not attempted: {busy.message}"))
            break
        if "to" in outcome:
            moved.append(outcome)
            maintenance_jobs.record_paths([file["to"] for file in _members(outcome)], committed=True)
        else:
            skip(unit, outcome)
    maintenance_jobs.checkpoint("folders", done=total, total=total)
    removed: list[str] = []
    kept: list[dict] = []
    if stopped is None:
        removed, kept, stopped = _remove_emptied(root, plan["folders"], plan_id, why)
    complete = not skipped and not kept and stopped is None
    outcome = {
        "outcome": "committed" if complete and (moved or removed) else "partial" if moved or removed else "unchanged",
        "moved_count": len(moved),
        "skipped_count": len(skipped),
        "skipped": skipped[:LIST_LIMIT],
        "removed_folders": removed,
        "kept_folders": kept,
        **({"stopped": stopped} if stopped is not None else {}),
    }
    # A job's receipt keeps the compact reply of a write, so the merge's own account goes in its notes.
    maintenance_jobs.note(**outcome)
    return {
        "mode": MODE,
        "plan_id": plan_id,
        **outcome,
        "moved": moved[:LIST_LIMIT],
        # A new preview lists what is left: files that could not move, or a split that remains.
        **({"next": {"tool": "maintain_memory", "args": {"mode": MODE}}} if not complete else {}),
    }


def _remove_emptied(
    root: Path, folders: list[str], plan_id: str, why: str
) -> tuple[list[str], list[dict], dict | None]:
    """Remove each listed spelling that holds no file and is still a split, under the boundary.

    Returns the folders removed, those kept with why, and why removal stopped, if it did.
    """
    removed: list[str] = []
    kept: list[dict] = []

    def remove(_boundary: Any) -> dict | None:
        """Remove what is still an empty split; why removal stopped, if it did."""
        with _store_view(root) as view:
            trees: list[list[str]] = []
            for folder in folders:
                if not (root / folder).is_dir():
                    continue
                parent, _, name = folder.rpartition("/")
                directory = root / parent if parent else root
                reason = access.writable_reason(root, folder)
                tree = None if reason else _empty_tree(root, view, folder)
                if tree is None and reason is None and not _files_under(root, view, folder):
                    # The export drops these files (an editor's or a system's), so the split no longer
                    # blocks it; the merge never deletes a file, so the owner removes the folder.
                    reason = "only files an export drops are under it; remove the folder by hand"
                if tree is None:
                    kept.append({"path": folder, "reason": reason or "files are still under it"})
                elif not any(
                    name in group
                    for group in sibling_groups(
                        vault._listed(directory),  # noqa: SLF001
                        lambda sibling, directory=directory: (directory / sibling).is_dir(),
                        parent=parent,
                    )
                ):
                    kept.append({"path": folder, "reason": "it is no longer a split"})
                else:
                    trees.append(tree)
            if not trees:
                return None
            if _removal_log(root, plan_id, [tree[-1] for tree in trees], why).warning is not None:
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
                vault.batch_atomic_write(list(_removal_log(root, plan_id, removed, why).writes), vault_root=root)
        return None

    try:
        stopped = maintenance_jobs.in_hold(root, "path_variants_commit", remove)
    except maintenance_jobs.HoldUnavailable as busy:
        # Nothing was removed; the moves are committed and the next preview lists these folders again.
        stopped = {"code": busy.code, "reason": busy.message}
    return removed, kept, stopped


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
            root, old_path=unit["from"], new_path=unit["to"], update_wikilinks=True, preview=True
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


def _move(root: Path, unit: dict) -> dict:
    """Preview one move and commit it with that preview's digest: where it landed, or why it did not move."""
    from .move_file import MoveFileError, move_file
    from .pointer_write import PREVIEW_REQUIRED

    for _attempt in (1, 2):
        previewed = _previewed(root, unit)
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
