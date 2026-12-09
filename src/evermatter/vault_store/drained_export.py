"""Drain a store-mode vault before an export, and prove the drained export in the exported copy alone.

An export of a store-mode vault reads the projected Markdown, so it first projects every queued intent
(``projector.drain``), as a rollback does. A held item does not refuse the export: the export carries the
store's version at the path and the person's bytes beside it, as D8's rollback keeps them, and the proof
names each held item.

The proof lets an import release the vault's store claim without the owner typing it (OpenSpec
make-vault-store-canonical, plan batch 4 §2). It holds the claim id, the drained store revision, the sorted
``(path, sha256)`` of every page that the store owned at that revision, and the held paths. It is integrity,
not authentication: a forged proof only adopts the owner's own Markdown as canonical.

Only the exported copy carries the proof. The hand-back copies the whole of ``store_meta`` into the replica,
so a proof kept in the live store would ride every later copy. The export therefore enumerates a private
copy of the replica with the proof key added, in place of the live replica member.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .. import vault_portability
from ..collection_store import admission, replica
from . import marker, mode, projection, projector, relationship_files, rollback

#: The ``store_meta`` key of the proof, in the exported replica copy only.
PROOF_KEY = "vault_store_drained_export"
PROOF_VERSION = 1
#: Where in the export scratch the replaced members and the replica copy are written.
_MEMBERS = "members"
_REPLICA = "replica.sqlite"


@dataclass(frozen=True, slots=True)
class Drained:
    """A drained store's proof, and how the export's members differ from the files on disk."""

    proof: dict
    #: Archive path to the scratch file that holds the bytes the export carries there.
    replaced: dict[str, Path]
    #: Paths whose files the store no longer holds: the export carries them only beside their path.
    dropped: frozenset[str]

    def members(self, listed: Iterable[vault_portability.ArchiveMember]) -> Iterator[vault_portability.ArchiveMember]:
        """The archive's members: the listed files with the store's versions and the held copies put in."""
        pending = dict(self.replaced)
        for member in listed:
            if member.path in self.dropped:
                continue
            source = pending.pop(member.path, None)
            yield member if source is None else vault_portability.ArchiveMember(
                member.path, source, member.classification)
        for path, source in sorted(pending.items()):
            yield vault_portability.ArchiveMember(
                path, source, vault_portability.classify_artifact(path).artifact_class.value)


def prepare(vault_root: Path, scratch: Path, *, operator: bool = False) -> Drained | None:
    """Drain a store-mode vault under the lease and stage what its export carries; None in file mode.

    ``scratch`` is a new or empty directory outside the vault that the caller removes after the export.
    ``operator`` runs the drain with the operator credential, for a process that may cut a store fence.
    """
    root = Path(vault_root).resolve()
    if not mode.store_mode_active(root):
        return None
    scratch.mkdir(parents=True, exist_ok=True)
    drained = admission.store_mode_route(
        root, "vault export", lambda session, token, writer: _drain(root, writer.connection, writer, scratch),
        operator=operator,
    )
    # After the hand-back, so the copy carries the drained head that the hand-back published.
    copy = proven_replica(replica.replica_path(root), scratch / _REPLICA, drained.proof)
    replica_member = replica.replica_path(Path()).as_posix()
    return Drained(drained.proof, {**drained.replaced, replica_member: copy}, drained.dropped)


def drain_into(vault_root: Path, writer, scratch: Path) -> Drained:
    """Drain and stage under a writer that the caller holds, for a store that only the caller can reach."""
    return _drain(Path(vault_root), writer.connection, writer, scratch)


def _drain(root: Path, conn: sqlite3.Connection, writer, scratch: Path) -> Drained:
    unsettled = projector.drain(root, writer)
    found = rollback.inspect(root, conn)
    rollback.require_projected(found, unsettled, "Nothing was exported.")
    meta = marker.read_meta(conn)
    decision = marker.standing(meta).order.decision
    claim = decision.id if decision is not None else marker.LEGACY_CLAIM
    (revision,) = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    replaced: dict[str, Path] = {}
    substituted = set(found.edited) | set(found.deleted)
    projected = set(found.projected_blocks)
    pages: list[list[str]] = []
    stored: set[str] = set()
    for rel, sha256, manifest_sha in conn.execute(
        "SELECT p.path, p.sha256, m.sha256 FROM store_pages p LEFT JOIN store_manifest m "
        "ON m.path = p.path AND m.revision = p.revision ORDER BY p.path"
    ):
        stored.add(rel)
        if rel in substituted:
            (body,) = conn.execute("SELECT body FROM store_pages WHERE path = ?", (rel,)).fetchone()
            rendered = (
                relationship_files.splice_block(body, relationship_files.projection_lines(conn, rel))
                if rel.casefold().endswith(".md") else body
            )
            replaced[rel] = projection.write_file(scratch / _MEMBERS, rel, rendered, durable=False)
            pages.append([rel, hashlib.sha256(rendered).hexdigest()])
        else:
            pages.append([rel, manifest_sha if rel in projected else sha256])
    kept, beside = rollback.held_versions(root, found)
    taken = set(stored)
    held: set[str] = set(found.deleted)
    for versions, label in ((kept, "held"), (beside, "on disk")):
        for rel, body in sorted(versions.items()):
            path = _beside(root, rel, label, taken)
            taken.add(path)
            held.add(path)
            replaced[path] = projection.write_file(scratch / _MEMBERS, path, body, durable=False)
    proof = {"v": PROOF_VERSION, "claim": claim, "revision": revision, "pages": pages, "held": sorted(held)}
    return Drained(proof, replaced, frozenset(found.vacated))


def _beside(root: Path, rel: str, label: str, taken: set[str]) -> str:
    """A free sibling path for the person's bytes at ``rel``, named so that a person sees what it holds."""
    path = PurePosixPath(rel)
    for number in range(1, 1000):
        suffix = "" if number == 1 else f" {number}"
        candidate = path.with_name(f"{path.stem} ({label}{suffix}){path.suffix}").as_posix()
        if candidate not in taken and not (root / candidate).exists():
            return candidate
    raise OSError(f"no free name beside {rel}")


def proven_replica(source: Path, target: Path, proof: dict) -> Path:
    """A private copy of the replica at ``source`` with the proof in its ``store_meta``; the source stays."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # The replica is replaced by rename and never written in place, so a byte copy is one version of it.
    shutil.copyfile(source, target)
    write_proof(target, proof)
    return target


def write_proof(replica_copy: Path, proof: dict) -> None:
    """Add the proof to a replica copy that no one else reads yet, leaving no journal beside it."""
    with closing(sqlite3.connect(replica_copy, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (PROOF_KEY, json.dumps(proof, sort_keys=True, separators=(",", ":"))),
        )
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def read_proof(meta: dict[str, str]) -> dict | None:
    """The proof that a replica's ``store_meta`` carries, or None when it carries none or one that does not parse."""
    raw = meta.get(PROOF_KEY)
    if raw is None:
        return None
    try:
        proof = json.loads(raw)
    except ValueError:
        return None
    if (not isinstance(proof, dict) or proof.get("v") != PROOF_VERSION
            or not isinstance(proof.get("claim"), str) or type(proof.get("revision")) is not int
            or not isinstance(proof.get("pages"), list) or not isinstance(proof.get("held"), list)
            or not all(isinstance(entry, list) and len(entry) == 2 and all(isinstance(part, str) for part in entry)
                       for entry in proof["pages"])
            or not all(isinstance(path, str) for path in proof["held"])):
        return None
    return proof
