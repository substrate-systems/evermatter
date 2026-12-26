"""Check release rules that bind to literal paths outside the scope lattice."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .. import held_operation, originals, reserved_paths
from ..governance import lifecycle, policy, raw_protection
from ..vault_store import read as store_read

RAW_PROTECTION = "raw_protection"
LIFECYCLE_TOMBSTONE = "lifecycle_tombstone"
TOMBSTONE_AT_NEW_PATH = "lifecycle_tombstone_at_new_path"
EXACT_RELEASE = "exact_release_grant"
FIELD_RELEASE = "collection_field_release"
#: A removal marker outlives a crash and stands until a recovery is settled. The running service settles a recovery only
#: after the page is embedded, and a page that leaves the vault before that keeps its marker for good.
SETTLE_MARKERS = "run manage_memory operation maintenance.reconcile"
#: How the owner goes on from the files that `LIFECYCLE_TOMBSTONE` names, most often copies in the trash.
MOVE_OUT_MARKED = (
    "Start the service. For a file in the trash, recover its page if you still need it, or move the file out of the "
    f"vault. For a file at another place, {SETTLE_MARKERS}, which ends an interrupted deletion or recovery. Move that "
    f"file out only when this refusal names it again. {held_operation.REMOVE_THE_PAGE_TOO} Then stop the service, back up "
    "the store again and run this command again."
)


@dataclass(frozen=True, slots=True)
class Change:
    path: str
    new_path: str
    rule: str
    approval: str | None = None

    def resolution(self) -> str:
        """How the owner goes on from this change alone. `MOVE_OUT_MARKED` answers all of `LIFECYCLE_TOMBSTONE` at once."""
        if self.rule == RAW_PROTECTION:
            return f"Keep RAW protection on {self.path} before relayout."
        if self.rule == TOMBSTONE_AT_NEW_PATH:
            # Two pages cannot share an identity, so a recovery refuses while the page that moves stands. That page
            # never goes through the trash, because a recovery also refuses a page with a contract finding.
            return (
                f"Evermatter deleted a copy at {self.new_path}, which blocks that place, so {self.path} cannot go there. "
                f"Start the service, recover that copy from the trash and {SETTLE_MARKERS}, which ends the block. Then "
                f"move the copy out of the vault. If the recovery refuses because {self.path} has the same identity, move "
                f"{self.path} out first. At the end, put the same file back to the same path. "
                f"{held_operation.REMOVE_THE_PAGE_TOO} Then stop the service, back up the store again and run this command "
                "again."
            )
        if self.rule == FIELD_RELEASE:
            return f"Review the collection field release in {self.approval} before moving {self.path}."
        return f"Review the exact release in {self.approval} for {self.path} before relayout."


@dataclass(frozen=True, slots=True)
class Comparison:
    changes: tuple[Change, ...]
    unresolved: str | None
    membership: str | None


def membership(paths: Iterable[str], tombstones: lifecycle.TombstoneSnapshot) -> str:
    """Seal which projected coordinates retain the RAW or lifecycle floor."""
    protected = []
    for path in sorted(paths):
        raw = raw_protection.marked(path)
        deleted = bool(tombstones.paths) and lifecycle.is_tombstoned_in(tombstones.paths, path)
        if raw or deleted:
            protected.append((path, raw, deleted))
    return hashlib.sha256(json.dumps(protected, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _raw_digest(root: Path, path: str) -> str | None:
    try:
        canonical = store_read.owned_meta(root, path)
    except FileNotFoundError:
        return None
    if canonical is not None:
        return canonical.sha256
    try:
        # Planning must never hydrate a pooled original. Hash resident bytes through the held file.
        with reserved_paths.hold_generic_file(root, path, recorded_sha256=lambda _: None, strict_exit=True) as original:
            return original.sha256
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING" and not originals.original_state(root, path).present:
            return None
        raise


def compare(
    root: Path,
    paths: Mapping[str, str],
    changed_bytes: Collection[str],
    compiled: policy.Policy | None,
    tombstones: lifecycle.TombstoneSnapshot,
    *,
    retired: Collection[str] = (),
    restored: Mapping[str, bytes] | None = None,
) -> Comparison:
    """Refuse to silently change a path floor or the coordinates of an exact approval."""
    if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones.paths:
        return Comparison((), "Verify the vault's lifecycle records before moving it.", None)
    changes = []
    for current, new in paths.items():
        if raw_protection.marked(current) != raw_protection.marked(new):
            changes.append(Change(current, new, RAW_PROTECTION))
        if tombstones.paths:
            closed = lifecycle.is_tombstoned_in(tombstones.paths, new)
            if lifecycle.is_tombstoned_in(tombstones.paths, current) != closed:
                changes.append(Change(current, new, TOMBSTONE_AT_NEW_PATH if closed else LIFECYCLE_TOMBSTONE))

    restored = restored or {}
    changed_presence = set(retired) | restored.keys()
    for path in sorted(changed_presence):
        if raw_protection.marked(path):
            changes.append(Change(path, path, RAW_PROTECTION))
        if tombstones.paths and lifecycle.is_tombstoned_in(tombstones.paths, path):
            # A restored page has no file yet, so only the end of the marker opens its place.
            changes.append(Change(path, path, TOMBSTONE_AT_NEW_PATH if path in restored else LIFECYCLE_TOMBSTONE))

    approved = []
    raw_digests: dict[str, str | None] = {}
    for grant in compiled.release_grants if compiled is not None else ():
        if grant.field_release is not None:
            if paths.get(grant.path, grant.path) != grant.path or grant.path in changed_presence:
                # Governance requires the declared manifest path even when removing a stale field release.
                changes.append(Change(grant.path, paths.get(grant.path, grant.path), FIELD_RELEASE, grant.source))
            continue
        if grant.raw_protection is not None:
            candidate = raw_protection.binding(root, grant.path, page_snapshot=restored.get(grant.path))
            if candidate is None or not raw_protection.release_matches_binding(grant, candidate):
                continue
            block, companion, _ = candidate
            artifact = block["artifact_path"]
            affected = next((path for path in (companion, artifact)
                             if paths.get(path, path) != path or path in changed_bytes or path in changed_presence), None)
            if affected is not None:
                if artifact not in raw_digests:
                    try:
                        raw_digests[artifact] = _raw_digest(root, artifact)
                    except (OSError, originals.RetirementUnconfirmed, reserved_paths.ReservedPathLeafError):
                        return Comparison(tuple(changes), f"Verify the RAW original approved at {artifact}.", None)
                if raw_digests[artifact] == block["artifact_sha256"]:
                    changes.append(Change(affected, paths.get(affected, affected), EXACT_RELEASE, grant.source))
            continue
        witnesses = {grant.path: grant.content_hash, **{dep.path: dep.content_hash for dep in grant.bridge_of}}
        affected = next((path for path in witnesses
                         if paths.get(path, path) != path or path in changed_bytes or path in changed_presence), None)
        if affected is not None and witnesses.keys() <= (paths.keys() | changed_presence):
            approved.append((grant.source, affected, witnesses))
    hashes = {}
    if approved:
        exact_paths = {path for _, _, witnesses in approved for path in witnesses}
        with reserved_paths.prefetch_generic_pages(root, exact_paths - restored.keys(), max_bytes=8 * 1024 * 1024):
            for path in sorted(exact_paths):
                try:
                    body = restored[path] if path in restored else reserved_paths.read_generic_bytes(root, path).data
                    hashes[path] = hashlib.sha256(body).hexdigest()
                except (OSError, reserved_paths.ReservedPathLeafError):
                    return Comparison(tuple(changes), f"Verify the bytes approved for release at {path}.", None)
        for approval, affected, witnesses in approved:
            if all(hashes.get(path) == digest for path, digest in witnesses.items()):
                changes.append(Change(affected, paths.get(affected, affected), EXACT_RELEASE, approval))
    return Comparison(tuple(changes), None, membership((*paths.values(), *restored), tombstones))
