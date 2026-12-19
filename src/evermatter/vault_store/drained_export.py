"""Drain a store-mode vault before an export, and prove the drained export in the export's collection member alone.

An export of a store-mode vault reads the projected Markdown, so it first projects every queued intent
(``projector.drain``), as a rollback does. A held item does not refuse the export: the export carries the
store's version at the path and the person's bytes beside it, as D8's rollback keeps them, and the proof
names each held item.

The proof lets an import release the vault's store claim without the owner typing it (OpenSpec
make-vault-store-canonical, plan batch 4 §2). It holds the claim id, the drained store revision, the sorted
``(path, sha256)`` of every page that the store owned at that revision, and the held paths. It is integrity,
not authentication: a forged proof only adopts the owner's own Markdown as canonical.

Only the export's collection member carries the proof. The hand-back copies the whole of ``store_meta`` into
the replica, so a proof kept in the live store would ride every later copy. The export therefore carries a
snapshot of the live collection store, taken inside the drain's hold so that it sits at the proof's revision,
with the proof key added, in place of the vault's replica (``export_member``).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .. import vault_portability
from ..collection_store import admission, export_member, replica
from . import marker, mode, projection, projector, relationship_files, rollback

#: The ``store_meta`` key of the proof, in the export's collection member only.
PROOF_KEY = "vault_store_drained_export"
PROOF_VERSION = 1
#: Where in the export scratch the replaced members are written.
_MEMBERS = "members"


@dataclass(frozen=True, slots=True)
class Drained:
    """What an export carries in place of files on disk: a drained store's proof and versions, and the collection member."""

    #: None for a file-mode vault, whose export proves no claim and only swaps the collection member.
    proof: dict | None
    #: Archive path to the scratch file that holds the bytes the export carries there.
    replaced: dict[str, Path]
    #: Paths whose files the store no longer holds: the export carries them only beside their path.
    dropped: frozenset[str]

    def members(self, listed: Iterable[vault_portability.ArchiveMember]) -> Iterator[vault_portability.ArchiveMember]:
        """The archive's members: the listed files with the store's versions, the held copies and the collection member put in."""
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

    def hold(session, token, writer):
        drained = _drain(root, writer.connection, writer, scratch)
        # Inside the hold, so the member sits at the revision that the proof names.
        return drained, export_member.stage(root, scratch)

    drained, member = admission.store_mode_route(root, "vault export", hold, operator=operator)
    write_proof(member.path, drained.proof)
    # After the hand-back, which publishes the snapshot's own head: that is no change, another host's publication
    # is. After the proof, so that the restore check reads the member as the archive carries it.
    export_member.confirm(root, member)
    replica_member = replica.replica_path(Path()).as_posix()
    return Drained(drained.proof, {**drained.replaced, replica_member: member.path}, drained.dropped)


def prepare_member(vault_root: Path, scratch: Path) -> Drained | None:
    """What a file-mode export carries in place of the vault's collection copy: a snapshot of the live store.

    None when the vault routes no live store on this host, so the export carries the copy as it lies.
    ``scratch`` is a new or empty directory outside the vault that the caller removes after the export.
    """
    root = Path(vault_root).resolve()
    if not export_member.routes_live_store(root):
        return None
    scratch.mkdir(parents=True, exist_ok=True)
    member = export_member.stage(root, scratch)
    export_member.confirm(root, member)
    return Drained(None, {replica.replica_path(Path()).as_posix(): member.path}, frozenset())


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
    # The body is read only for a substituted page (body is NOT NULL, so None means "not substituted"); SQLite
    # loads a column only when the CASE takes it, so the other pages' bodies are never read.
    for rel, sha256, manifest_sha, body in conn.execute(
        "SELECT p.path, p.sha256, m.sha256, CASE WHEN p.path IN (SELECT value FROM json_each(?)) THEN p.body END "
        "FROM store_pages p LEFT JOIN store_manifest m ON m.path = p.path AND m.revision = p.revision "
        "ORDER BY p.path", (json.dumps(sorted(substituted)),)
    ):
        stored.add(rel)
        if body is not None:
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


def write_proof(member: Path, proof: dict) -> None:
    """Add the proof to the export's collection member in scratch, which no one else reads yet, leaving no journal beside it."""
    with closing(sqlite3.connect(member, isolation_level=None)) as conn:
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
