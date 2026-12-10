"""Admit a restored archive that carries a store claim, and release that claim after the swap.

A Cloud import (``cloud_import_job``, kind ``restore``) replaces the cell's vault with an archive's files and
moves the old state aside, so the vault starts in file mode. An archive whose replica says that a store holds
its pages would refuse that start with ``VAULT_STORE_ELSEWHERE``. The import therefore releases the carried
claim itself, but only when a drained-export proof (``drained_export``) shows that the archive's files are the
store's pages at a drained revision. A raw folder copy carries no proof and refuses before the swap, so the
destination stays as it was.

The release runs inside the import's idempotent replay. A release intent beside the old vault records the
claim, and the local register under the new state root shows whether the release committed: a repeated release
refuses with ``VAULT_STORE_RELEASE_NOTHING_HELD``, so the replay reads the register, not the replica.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from ..cloud_import import ArchiveRefused, member_parts
from ..collection_store import authority, connection, replica
from . import drained_export, marker, mode

MARKER_GENERATION = "IMPORT_STORE_MARKER_GENERATION"
CLAIM_UNPROVEN = "IMPORT_STORE_CLAIM_UNPROVEN"
#: How many differing paths a refusal names before it counts the rest.
_PATHS_NAMED = 20
#: The release intent's file in the import's ``.restore-prior-<id>`` directory, written before the release.
INTENT_NAME = "store-release.json"
_REMEDY = ("Export the vault again with Evermatter, from Evermatter Cloud or with a local Evermatter export, "
           "and import that export: its proof lets the import release the store claim.")
# Nothing in the archive tells a Cloud source from a local one, so the remedy names both.
_GENERATION_REMEDY = ("The source's collection store was fenced after an earlier move, and only the coordinator "
                      "that holds that fence can serve it. From a local install, stop the service, run "
                      "`evermatter collections export` there, then export the vault again. From Evermatter Cloud, "
                      "export the vault again from its source after that source drains, then import that export.")


@dataclass(frozen=True, slots=True)
class Admitted:
    """A proven store claim that the import releases after its swap."""

    claim: str
    #: The ``n`` of the replica's decision that made the claim: the release's decision is newer.
    claim_n: int
    revision: int

    def intent(self) -> dict:
        return {"claim": self.claim, "claim_n": self.claim_n, "revision": self.revision}


def admit(staging: Path) -> Admitted | None:
    """Check the staged archive before any destination rename; None when it carries no store claim.

    A collection marker at fence generation 2 or later refuses: only the coordinator that holds that fence
    may serve the store, and a cell's fresh coordinator cuts only generation 1. A replica that says store
    needs a proof that names its claim, every listed page at its listed sha256 and every held path present.
    """
    raw = authority.read_marker(staging)
    if raw is not None:
        fence = authority.parse_marker(staging, raw).get("collection_store_fence") or {}
        generation = fence.get("generation") if isinstance(fence, dict) else None
        if type(generation) is int and generation >= 2:
            refused = ArchiveRefused(MARKER_GENERATION, "store_marker")
            refused.member = _GENERATION_REMEDY
            raise refused
    found = marker.read_replica(staging)
    if found.state != marker.STORE:
        return None
    decision = found.order.decision
    claim = decision.id if decision is not None else marker.LEGACY_CLAIM
    proof = drained_export.read_proof(_replica_meta(replica.replica_path(staging)))
    if proof is None or proof["claim"] != claim:
        raise _unproven(["the export carries no drained-export proof for this vault's store claim"])
    outside = [path for path in [*(path for path, _ in proof["pages"]), *proof["held"]] if not _inside(path)]
    if outside:
        raise _unproven(sorted(set(outside)))
    differing = [path for path, sha256 in proof["pages"] if _sha256(staging, path) != sha256]
    differing += [path for path in proof["held"] if _sha256(staging, path) is None]
    if differing:
        raise _unproven(sorted(set(differing)))
    return Admitted(claim, 0 if decision is None else decision.n, proof["revision"])


def _replica_meta(path: Path) -> dict[str, str]:
    """The staged replica's ``store_meta``; nothing writes staging, so the read leaves no file beside it."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?immutable=1", uri=True)) as reader:
            return dict(reader.execute("SELECT key, value FROM store_meta"))
    except (sqlite3.Error, OSError):
        return {}


def _inside(rel: str) -> bool:
    """Whether a proof path names a file inside staging by the archive member rule.

    The archive author writes the proof, so an absolute or ``..`` path would hash a file outside the archive and
    answer whether that file exists or what it holds.
    """
    try:
        return bool(member_parts(rel, 0))
    except ArchiveRefused:
        return False


def _sha256(root: Path, rel: str) -> str | None:
    path = root / rel
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None


def _unproven(paths: list[str]) -> ArchiveRefused:
    refused = ArchiveRefused(CLAIM_UNPROVEN, "store_claim")
    named = ", ".join(paths[:_PATHS_NAMED])
    more = f" and {len(paths) - _PATHS_NAMED} more" if len(paths) > _PATHS_NAMED else ""
    # The termination log carries the code alone; the paths stay with a local caller, as a member name does.
    refused.member = f"These paths differ from the export's proof: {named}{more}. {_REMEDY}"
    refused.paths = paths
    return refused


def release_after_swap(vault_root: Path, admitted: Admitted) -> None:
    """Release the proven claim under the import's own coordinator, or finish a release that a kill interrupted.

    The caller has written the release intent. When the local register already holds a newer ``file`` decision,
    the release committed and only its replica publication may be missing, so the replay publishes it.
    """
    from .. import cell_lease, state_migration
    from ..collection_store import admission
    from . import release

    # The swapped vault's state is new, or holds only what a replay wrote; cell-init readies it the same way.
    state_migration.migrate_vault_state_offline(
        vault_root, authority=state_migration.assert_offline_migration_authority(source="exomem cell-import"))
    cell_lease.embed("import", vault_root, operator=True)
    if released(vault_root, admitted):
        # A hand-back with nothing to change publishes the replica, which the newer decision forces.
        admission.store_mode_route(vault_root, "cloud import release", lambda session, token, writer: None)
        return
    release.apply_route(vault_root, claim=admitted.claim, why="a Cloud import of a drained Evermatter export")


def released(vault_root: Path, admitted: Admitted) -> bool:
    """Whether the local register under the state root holds a ``file`` decision newer than the claim."""
    meta = marker.read_store_meta(connection.store_path(vault_root))
    decision = None if meta is None else marker.order(meta).decision
    return decision is not None and decision.mode == mode.FILE_MODE and decision.n > admitted.claim_n


def from_intent(value: dict) -> Admitted:
    return Admitted(str(value["claim"]), int(value["claim_n"]), int(value["revision"]))
