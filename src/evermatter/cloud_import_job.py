"""Stopped-cell import commands; C5 metadata grants one operation in one cell.

The standalone tar validator stays dependency-free. This module owns age,
protected preservation and the private receipt; only content-free results leave it.
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO, Literal
from urllib.request import urlopen

from pydantic import BaseModel, ConfigDict, Field

from . import (
    adoption_run,
    archive_members,
    cloud_containment,
    cloud_grant,
    cloud_job_failure,
    import_stage,
    private_state,
    rename_journal,
    state_paths,
    vault,
)
from .cell_init import _ensure_private_directory
from .cloud_cell import CELL_ID_PATTERN
from .cloud_import import (
    RETRY_OWNER,
    ArchiveRefused,
    flush_to_disk,
    max_members_from_env,
    reserve_bytes_from_env,
    unpack_stream,
)
from .governance.principal import OWNER_AUDIENCE, RequestPrincipal, request_scope
from .governance.transaction import fsync_directory
from .vault_store import cli_fence

CHUNK_BYTES = 1024 * 1024
_IMPORT_KEYS = ".import-keys"
_IDENTITY_NAME = "identity"
_REPLACES_STORE_VAULT = (
    "This vault keeps its notes in the store, so an import cannot replace it as a whole yet. "
    "Import the notes as a folder instead; nothing was changed."
)
_IMPORT_IDENTITY_BYTES = 1024
_RECIPIENT_TIMEOUT_SECONDS = 2


class CloudImportRequest(BaseModel):
    """Immutable controller-created Job payload; no OAuth claims or caller owner flag."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    import_id: str
    cell_id: str
    # C5 fixes these operation tokens; they are not user vocabulary.
    kind: Literal["adopt", "restore", "archive_members"]
    ciphertext_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # SHA-256 wire format
    ciphertext_bytes: int = Field(gt=0)
    declared_bytes: int = Field(ge=0)
    declared_files: int = Field(ge=0)


def _id(value: str) -> str:
    if not vault.is_import_id(value):
        raise ValueError("noncanonical import UUID")
    return value


def _private_json(path: Path, value: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _fsync_file(path: Path) -> None:
    """Flush a file written by a subprocess, whose descriptor is long closed."""
    with path.open("rb+") as stream:
        os.fsync(stream.fileno())


def _check_cell(data_root: Path, cell_id: str) -> None:
    from .cloud_cell import cloud_mode_enabled

    # C1 defines a 16-character base32 cell identifier.
    if not re.fullmatch(CELL_ID_PATTERN, cell_id) or not cloud_mode_enabled() or os.environ.get("EVERMATTER_CLOUD_CELL_ID") != cell_id:
        raise ArchiveRefused("IMPORT_CELL_MISMATCH", "configuration")


def prepare(data_root: Path, import_id: str, cell_id: str) -> str:
    _check_cell(data_root, cell_id)
    directory = data_root / _IMPORT_KEYS / _id(import_id)
    _ensure_private_directory(directory.parent)
    _ensure_private_directory(directory)
    identity = directory / _IDENTITY_NAME
    if not identity.exists():
        # A partial key never becomes the identity used on a later prepare retry.
        temporary = directory / "identity.pending"
        temporary.unlink(missing_ok=True)
        try:
            subprocess.run(["age-keygen", "-o", str(temporary)], check=True, capture_output=True)
            os.chmod(temporary, 0o600)
            os.replace(temporary, identity)
            _fsync_file(identity)
            # `.import-keys` and `<import_id>` may have been created above; a lost name would leave the
            # ciphertext undecryptable, so each directory on the way is flushed too.
            for ancestor in (directory, directory.parent, data_root):
                fsync_directory(ancestor)
        finally:
            temporary.unlink(missing_ok=True)
    result = subprocess.run(["age-keygen", "-y", str(identity)], check=True, capture_output=True)
    return result.stdout.decode("ascii").strip()


@contextmanager
def _hold_import_identity(data_root: Path, import_id: str) -> Iterator[int]:
    with ExitStack() as opened:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(data_root, flags)
        opened.callback(os.close, parent)
        for component in (_IMPORT_KEYS, _id(import_id)):
            parent = os.open(component, flags, dir_fd=parent)
            opened.callback(os.close, parent)
        identity = os.open(_IDENTITY_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        opened.callback(os.close, identity)
        if not stat.S_ISREG(os.fstat(identity).st_mode):
            raise ValueError("the import identity is not a regular file")
        yield identity


def _recipient_of_identity(identity: int) -> str:
    private_key = os.pread(identity, _IMPORT_IDENTITY_BYTES + 1, 0)
    if len(private_key) > _IMPORT_IDENTITY_BYTES:
        raise ValueError("the import identity exceeds its size limit")
    try:
        result = subprocess.run(
            ["age-keygen", "-y"], input=private_key, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=_RECIPIENT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("the import identity could not be read") from None
    recipient = result.stdout.decode("ascii").rstrip("\n")
    # age-keygen verifies the checksum and emits one X25519 recipient for one identity.
    if len(recipient) != 62 or not recipient.startswith("age1") or not recipient.isalnum():
        raise ValueError("the import identity must have one age X25519 recipient")
    return recipient


def read_import_recipient(data_root: Path, import_id: str) -> str:
    """Derive the public recipient of the prepared key without changing the volume."""
    with _hold_import_identity(data_root, import_id) as identity:
        return _recipient_of_identity(identity)


def receipt_directory(vault_root: Path) -> Path:
    directory = state_paths.ensure_vault_state_dir(vault_root) / import_stage.CLOUD_RECEIPTS
    _ensure_private_directory(directory)
    return directory


def _check_cipher(stream: BinaryIO, request: CloudImportRequest, sink=None) -> None:
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(CHUNK_BYTES):
        size += len(chunk)
        if size > request.ciphertext_bytes:
            raise ArchiveRefused("ARCHIVE_DIGEST_MISMATCH", "bytes")
        digest.update(chunk)
        if sink is not None:
            sink.write(chunk)
    if size != request.ciphertext_bytes or digest.hexdigest() != request.ciphertext_sha256:
        raise ArchiveRefused("ARCHIVE_DIGEST_MISMATCH", "digest")


def _prove_manifest(vault_root: Path, reference: str) -> None:
    manifest = archive_members.read_manifest(vault_root, reference)
    if manifest is None:
        raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "manifest")
    for member in manifest.members:
        path = vault_root / Path(reference).parent / member["blob"]
        if path.is_symlink():
            raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "blob")
        digest = hashlib.sha256()
        size = 0
        with gzip.open(path, "rb") as stream:
            while chunk := stream.read(CHUNK_BYTES):
                size += len(chunk)
                if size > member["bytes"]:
                    raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "blob")
                digest.update(chunk)
        if size != member["bytes"] or digest.hexdigest() != member["sha256"]:
            raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "blob")


def run_import(
    request: CloudImportRequest, vault_root: Path, source: Callable[[], BinaryIO],
    *, protected_recipient: str | None = None,
) -> dict:
    """Prove both ciphertext reads and age EOF before the first canonical write."""
    _id(request.import_id)
    _check_cell(vault_root.parent, request.cell_id)
    receipts = (receipt_directory(vault_root) if protected_recipient is None else
                state_paths.vault_state_dir(vault_root) / import_stage.CLOUD_RECEIPTS)
    receipt_path = receipts / f"{request.import_id}.json"
    with request_scope(RequestPrincipal(audience_id=OWNER_AUDIENCE, surface="cloud-import",
                                        issuer_family=f"cloud-cell:{request.cell_id}")), ExitStack() as opened:
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if receipt["request"] != request.model_dump() or receipt.get("recipient") != protected_recipient:
                raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "request")
            if request.kind == "archive_members":
                _prove_manifest(vault_root, receipt["manifest"])
            return receipt["result"]
        if request.kind == "restore":
            _require_replaceable(vault_root, request.import_id)
        identity = vault_root.parent / _IMPORT_KEYS / request.import_id / _IDENTITY_NAME
        inherit = ()
        if protected_recipient is not None:
            try:
                held = opened.enter_context(_hold_import_identity(vault_root.parent, request.import_id))
                if _recipient_of_identity(held) != protected_recipient:
                    raise ValueError("the grant names a different import recipient")
            except (OSError, ValueError):
                raise ArchiveRefused("IMPORT_KEY_UNAVAILABLE", "recipient") from None
            # age reads the same held inode even if the name changes before it starts.
            identity = Path("/proc/self/fd") / str(held)
            inherit = (held,)
            receipt_directory(vault_root)
        with source() as stream:
            _check_cipher(stream, request)
        staging = vault_root.parent / f".import-{request.import_id}"
        shutil.rmtree(staging, ignore_errors=True)
        errors: list[BaseException] = []
        # An adopt import lists the staged files in its receipt, hashed as they are unpacked.
        members: list[dict] = []

        def record_member(path: str, size: int, digest: str) -> None:
            # `unpack_stream` has set the file's time by now, and the directory rename below keeps the
            # file's inode, size and times. A retry that keeps an earlier stage reads its files again below.
            staged = import_stage.Identity.of((staging / path).stat())
            members.append(import_stage.member(path, size, digest, staged))

        process = subprocess.Popen(
            ["age", "-d", "-i", str(identity)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=inherit,
        )

        def feed() -> None:
            try:
                with source() as stream, process.stdin:
                    _check_cipher(stream, request, process.stdin)
            except BaseException as error:  # noqa: BLE001 -- the caller joins and converts feed errors
                errors.append(error)
                process.stdin.close()

        worker = threading.Thread(target=feed, daemon=True)
        worker.start()
        try:
            try:
                with process.stdout:
                    result = unpack_stream(
                        process.stdout, staging, max_bytes=request.declared_bytes,
                        expect_bytes=request.declared_bytes, expect_files=request.declared_files,
                        max_members=max_members_from_env(),
                        reserve_bytes=reserve_bytes_from_env(),
                        on_file=record_member if request.kind == "adopt" else None,
                    )
            except ArchiveRefused:
                # age can close its output before it exits, so one poll races a wrong key. Its output is
                # closed here: a decryptor still writing dies of SIGPIPE (a negative code), never 1. The
                # 10 s bound covers an age still waiting on a stalled feed; the refusal then stands.
                try:
                    code = process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    code = None
                if code is not None and code > 0:
                    raise ArchiveRefused("ARCHIVE_UNDECRYPTABLE", "decrypt") from None
                raise
            # The stopped-cell Job deadline bounds the feed and decryptor before any vault write.
            worker.join()
            if process.wait() != 0:
                raise ArchiveRefused("ARCHIVE_UNDECRYPTABLE", "decrypt")
            if errors:
                raise ArchiveRefused("ARCHIVE_DIGEST_MISMATCH", "consumed")
            public = {"ok": True, "files": result.files, "bytes": result.bytes}
            receipt = {"request": request.model_dump(), "result": public}
            if protected_recipient is not None:
                receipt["recipient"] = protected_recipient
            if request.kind == "archive_members":
                from . import cloud_import_envelope

                envelope = cloud_import_envelope.read(staging)
                from . import embedded_lease
                from .writer_lease import LeaseConfig, LeaseManager

                # A vault with a store commits the members under the import's own lease.
                embedded_lease.embed_for_store("import", vault_root, operator=True)
                manager = LeaseManager(LeaseConfig.from_env())
                with (staging / cloud_import_envelope.ARCHIVE_NAME).open("rb") as archive:
                    saved, _created = archive_members.preserve_members(
                        vault_root, guard=lambda: manager.mutation_guard(vault_root),
                        scope=envelope.scope, category=envelope.category, filename=envelope.filename, stream=archive,
                        max_bytes=request.declared_bytes, verified="upload",
                    )
                receipt["manifest"] = saved["path"]
                _prove_manifest(vault_root, receipt["manifest"])
                # The blobs sit beside the manifest; their bytes and every folder name up to the
                # vault root must be on disk before the receipt reports them kept.
                folder = vault_root / Path(receipt["manifest"]).parent
                flush_to_disk(folder)
                for ancestor in folder.parents:
                    fsync_directory(ancestor)
                    if ancestor == vault_root:
                        break
            elif request.kind == "adopt":
                destination = vault_root / import_stage.STAGE_DIR / request.import_id
                _ensure_private_directory(destination.parent)
                if destination.exists():
                    # A crash after rename is recoverable only with identical staged bytes.
                    trees = []
                    for directory in (staging, destination):
                        hashes = {}
                        for path in directory.rglob("*"):
                            if path.is_symlink():
                                raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "symlink")
                            if path.is_file():
                                with path.open("rb") as stream:
                                    hashes[path.relative_to(directory)] = hashlib.file_digest(stream, "sha256").hexdigest()
                        trees.append(hashes)
                    if trees[0] != trees[1]:
                        raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "committed")
                    # The kept files stay and the new staging is deleted, so the manifest names the kept files' identity.
                    members[:] = [
                        import_stage.member(
                            entry["path"], entry["size"], entry["sha256"],
                            import_stage.Identity.of((destination / entry["path"]).stat()))
                        for entry in members
                    ]
                else:
                    os.rename(staging, destination)
                # The adopted name and the `_Imports` name, when it was created above, land on disk;
                # the staged bytes were already flushed by the unpack. The staging name's removal
                # reaches the parent's flush as well.
                fsync_directory(destination.parent)
                fsync_directory(vault_root)
                fsync_directory(vault_root.parent)
                receipt[import_stage.MEMBERS_KEY] = members
            else:
                _restore(vault_root, staging, request)
            receipt_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private_json(receipt_path, receipt)
            # `cloud-imports` and the vault's state directory may be new: flush each name on the
            # way, or a crash can drop the idempotency record the replay above depends on.
            state_root = state_paths.state_store_root()
            for ancestor in receipt_path.parent.parents:
                fsync_directory(ancestor)
                if ancestor == state_root or ancestor == ancestor.parent:
                    break
            return public
        finally:
            if process.poll() is None:
                process.kill()
            # Reap the Job child before deleting its private staging directory.
            process.wait()
            worker.join(timeout=35)
            shutil.rmtree(staging, ignore_errors=True)


def _prior_root(vault_root: Path, import_id: str) -> Path:
    return vault_root.parent / f".restore-prior-{import_id}"


def _require_replaceable(vault_root: Path, import_id: str) -> None:
    """Refuse a whole-vault import on a store-mode cell before any byte is fetched: it would put the cell on files.

    A replay of an import that already moved the old vault aside must finish: until it does, the missing vault reads
    as a lost one. A vault that is there again was restored since, and is judged like any other.
    """
    from . import cell_store
    from .vault import _is_vault

    if (_prior_root(vault_root, import_id) / "vault").exists() and not _is_vault(vault_root):
        return
    if cell_store.holds_created_store(vault_root):
        refused = ArchiveRefused("IMPORT_REPLACES_STORE_VAULT", "store_vault")
        refused.member = _REPLACES_STORE_VAULT
        raise refused


def _restore(vault_root: Path, staging: Path, request: CloudImportRequest) -> None:
    from .vault import _is_vault

    # Operator tar exports have one fixed vault/ wrapper; mixed archive roots are ambiguous.
    if not _is_vault(staging) and (staging / "vault").exists():
        if staging.is_symlink() or sorted(path.name for path in staging.iterdir()) != ["vault"]:
            raise ArchiveRefused("ARCHIVE_MEMBER_REFUSED", "mixed_vault_roots")
        staging = staging / "vault"
    if not _is_vault(staging):
        raise ArchiveRefused("ARCHIVE_MEMBER_REFUSED", "vault")
    _prove_restore_collections(staging)
    from .collection_store import replica
    from .vault_store import import_release

    # Before any destination rename: an unproven store claim leaves the destination as it was.
    admitted = import_release.admit(staging)
    prior = _prior_root(vault_root, request.import_id)
    _ensure_private_directory(prior)
    marker = prior / "request.json"
    if marker.exists():
        if json.loads(marker.read_text()) != request.model_dump():
            raise ArchiveRefused("IMPORT_RECEIPT_INVALID", "restore_request")
    else:
        if (prior / "vault").exists():
            raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "restore_prior")
        _private_json(marker, request.model_dump())
    state = state_paths.vault_state_dir(vault_root)
    if not (prior / "vault").exists():
        os.rename(vault_root, prior / "vault")
    if not (prior / "state").exists() and state.exists():
        os.rename(state, prior / "state")
    # cell-init can prepare the mount directory, but refuses to initialize a vault during this swap.
    if vault_root.is_dir() and not any(vault_root.iterdir()):
        vault_root.rmdir()
    if not vault_root.exists():
        os.rename(staging, vault_root)
    else:
        # A replay after the final rename may acknowledge only this exact restored tree.
        for directory in (staging, vault_root):
            if any(path.is_symlink() for path in directory.rglob("*")):
                raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "restore_symlink")
        # The release publishes the replica after the swap, so a replay compares the rest of the tree.
        published = replica.replica_path(Path())

        def hashes(directory):
            result = {}
            for path in directory.rglob("*"):
                if path.is_file() and path.relative_to(directory) != published:
                    with path.open("rb") as stream:
                        result[path.relative_to(directory)] = hashlib.file_digest(stream, "sha256").hexdigest()
            return result
        if hashes(staging) != hashes(vault_root):
            raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "restore_committed")
    # The renames' entries: `prior` gained the old vault and state, and the data root gained `prior`
    # and the restored `vault_root`. The trees' bytes were already flushed when staging was unpacked.
    fsync_directory(prior)
    fsync_directory(state.parent)
    fsync_directory(vault_root.parent)
    if admitted is not None:
        # A replay made the receipt directory before the swap, and it stays empty until the receipt is written:
        # beside the swapped vault, it would read as foreign state with no manifest and refuse the state's setup.
        with contextlib.suppress(OSError):
            (state / import_stage.CLOUD_RECEIPTS).rmdir()
        intent = prior / import_release.INTENT_NAME
        if intent.exists():
            admitted = import_release.from_intent(json.loads(intent.read_text(encoding="utf-8")))
        else:
            _private_json(intent, admitted.intent())
        import_release.release_after_swap(vault_root, admitted)


def _prove_restore_collections(staging: Path) -> None:
    """Prove collection bytes in private staging before moving destination vault or state."""
    from . import structured_collections as collections
    from . import vault_portability
    from .collection_store import chain, connection, ownership, preflight

    try:
        with vault_portability.checked_collection_replica(staging) as verified:
            marker = None if verified is None else ownership.declarations(staging, verified.connection)[0]
            proof = ownership.Proof((), marker)
            rows, manifests, _store_ids = preflight.candidates(staging, ownership_proof=proof)
            if manifests:
                with tempfile.TemporaryDirectory(prefix="exomem-cloud-restore-proof-") as private:
                    with connection.staging_store(Path(private) / "staging.sqlite") as store:
                        rows.extend(preflight.prove_into(
                            staging, manifests, store, Path(private), preflight.import_context()))
        if any(row["status"] == "blocked" for row in rows):
            raise ArchiveRefused("ARCHIVE_MEMBER_REFUSED", "collection_proof")
    except (connection.CollectionStoreError, chain.StoreChainError, sqlite3.Error,
            collections.CollectionError, vault_portability.PortabilityError, ValueError, OSError):
        raise ArchiveRefused("ARCHIVE_MEMBER_REFUSED", "collection_proof") from None


def discard(vault_root: Path, import_id: str, *, keep_adoption: bool = False, walk_stage: bool = False) -> None:
    """Remove transport/adoption material. Committed RAW sources remain governed data."""
    _id(import_id)
    if (vault_root / import_stage.STAGE_DIR).is_symlink() or (vault_root.parent / _IMPORT_KEYS).is_symlink():
        raise ArchiveRefused("IMPORT_STAGING_UNAVAILABLE", "symlink")
    if walk_stage and keep_adoption:
        raise ArchiveRefused("IMPORT_REQUEST_INVALID", "walk_stage")
    if not keep_adoption:
        # First, so that a stop between the two steps leaves a stage with no manifest, which nothing consumes.
        _keep_residual(vault_root, import_id, walk_stage=walk_stage)
    for path in [
        vault_root.parent / _IMPORT_KEYS / import_id,
        vault_root.parent / f".import-{import_id}",
    ] + ([] if keep_adoption else [vault_root / import_stage.STAGE_DIR / import_id]):
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)


def _keep_residual(vault_root: Path, import_id: str, *, walk_stage: bool) -> None:
    """Record which staged members adoption did not file, or refuse and leave the stage and its receipt as they are.

    The record goes into the receipt in the write that drops the member manifest, so a stop leaves both changes
    or neither. A retry finds no manifest and keeps the record. When the Job cannot read the receipt of an
    existing stage it refuses, because a discard would erase the only sign that a member was never filed; with
    `walk_stage` it records every staged file in a file of its own instead. Refusal comes first because a read
    that fails once can succeed on a retry.
    """
    stage = vault_root / import_stage.STAGE_DIR / import_id
    receipt = import_stage.read_receipt(vault_root, import_id)
    if walk_stage and receipt is not None:
        # A walk skips the settling of renamed members and records the wrong codes.
        raise ArchiveRefused("IMPORT_REQUEST_INVALID", "walk_stage")
    if receipt is None and stage.exists() and not walk_stage:
        raise ArchiveRefused("IMPORT_RECEIPT_UNREADABLE", "receipt", retry=RETRY_OWNER)
    renamed = rename_journal.pending(vault_root, under=f"{import_stage.STAGE_DIR}/{import_id}")
    if renamed:
        # A renamed member has no stage copy and no page: its manifest entry is all that settles it. The Job does not
        # apply from a stopped cell, so the person or agent settles it and retries, and the status names it. The paths
        # go where the status looks for the window's record: the receipt, or the walk file when the receipt is unreadable.
        pending = sorted(hold.path for hold in renamed)
        if receipt is not None:
            receipt[import_stage.RENAMES_PENDING_KEY] = pending
            _private_json(import_stage.receipt_path(vault_root, import_id), receipt)
        else:
            _write_walk(vault_root, import_id, import_stage.renames_pending_record(pending))
        raise ArchiveRefused("IMPORT_RENAMES_PENDING", "renamed members", retry=RETRY_OWNER)
    if receipt is None:
        if walk_stage:
            _walk(vault_root, import_id)
    else:
        # A window that was discarded before keeps its first record. A restore or an archive has no manifest and no
        # stage, so it gets none. With neither, an earlier discard has removed what the record would list: it records nothing.
        changed = False
        if import_stage.RESIDUAL_KEY not in receipt and (import_stage.MEMBERS_KEY in receipt or stage.exists()):
            unfiled = adoption_run.unfiled_members(vault_root, import_id)
            # The receipt's record outranks a walk's. An empty one would say that every member was filed over the
            # members that a walk listed, so the walk's record stands. One with members carries the walk's.
            if unfiled or not import_stage.read_walk_members(vault_root, import_id):
                receipt[import_stage.RESIDUAL_KEY] = import_stage.residual_record_with_walk(vault_root, import_id, unfiled)
                changed = True
        for key in (import_stage.MEMBERS_KEY, import_stage.RENAMES_PENDING_KEY):
            changed |= receipt.pop(key, None) is not None
        if changed:
            _private_json(import_stage.receipt_path(vault_root, import_id), receipt)


def _walk(vault_root: Path, import_id: str) -> None:
    """Record every staged file but the series file as unfiled, in a file of its own, unless an earlier walk did.

    A stage that is gone gets no record: a record with no member would say that every member was filed.
    """
    if not (vault_root / import_stage.STAGE_DIR / import_id).exists():
        return
    _write_walk(vault_root, import_id, import_stage.residual_record([
        import_stage.residual_member(path, size, import_stage.UNREADABLE_CODE)
        for path, size in import_stage.staged_files(vault_root, import_id)
    ]))


def _write_walk(vault_root: Path, import_id: str, record: dict) -> None:
    """Replace the import's walk file whole and durably, unless it holds the members of a walk; the receipt stays as it was.

    A walk's members are the only sign of what the stage held, so a retried walk, or a refusal that names pending
    renames, keeps them.
    """
    if import_stage.read_walk_members(vault_root, import_id) is not None:
        return
    store = private_state.store(vault_root, import_stage.WALK_RECORDS)
    private_state.write_record(store, import_id, record, temp_suffix=".tmp", durable=True)
    private_state.sync_directory(store)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evermatter cell-import")
    parser.add_argument("operation", choices=("prepare", "import", "discard"))
    parser.add_argument("--vault", type=Path, default=Path("/data/vault"))
    parser.add_argument("--import-id", required=True)
    parser.add_argument("--request")
    parser.add_argument("--url")
    parser.add_argument("--grant")
    parser.add_argument("--require-recipient-grant", action="store_true")
    parser.add_argument("--keep-adoption", action="store_true")
    parser.add_argument("--walk-stage", action="store_true")
    parser.add_argument("--termination-log", type=Path, default=Path("/dev/termination-log"))
    args = parser.parse_args(argv)
    cloud_containment.log_to_stderr()
    try:
        cli_fence.require("cell-import", args.vault)
        cell_id = os.environ["EVERMATTER_CLOUD_CELL_ID"]
        _check_cell(args.vault.parent, cell_id)
        if args.require_recipient_grant and args.operation != "import":
            raise ArchiveRefused("IMPORT_REQUEST_INVALID", "grant")
        if args.operation == "prepare":
            result = {"ok": True, "recipient": prepare(args.vault.parent, args.import_id, cell_id)}
        elif args.operation == "discard":
            discard(args.vault, args.import_id, keep_adoption=args.keep_adoption, walk_stage=args.walk_stage)
            result = {"ok": True}
        else:
            request = CloudImportRequest.model_validate_json(args.request)
            if request.import_id != args.import_id or not args.url.startswith("https://"):
                raise ArchiveRefused("IMPORT_REQUEST_INVALID", "request")
            try:
                # Reports, or in enforce mode checks, the grant and the destination before any byte moves.
                recipient = cloud_grant.authorize_operation(
                    operation=cloud_grant.Operation.IMPORT, operation_id=args.import_id, cell_id=cell_id,
                    urls=[args.url], grant=args.grant,
                    bound={"ciphertext_bytes": request.ciphertext_bytes, "ciphertext_sha256": request.ciphertext_sha256},
                    require_import_recipient=args.require_recipient_grant,
                )
            except cloud_grant.OperationRefused:
                raise ArchiveRefused("IMPORT_REQUEST_INVALID", "grant") from None
            result = run_import(request, args.vault, lambda: urlopen(args.url, timeout=30), protected_recipient=recipient)
    except ArchiveRefused as error:
        result = {"ok": False, "error": error.code}
        if error.retry is not None:
            result["retry"] = error.retry
    except cli_fence.StoreFenceRefusal as refused:
        result = {"ok": False, "error": refused.code}
    except Exception as error:  # noqa: BLE001 -- the message may contain member names or signed URLs
        # The diagnostic keeps the class and function names only, so cellctl can log the cause before it deletes the Job.
        result = {"ok": False, "error": "IMPORT_FAILED", "diagnostic": cloud_job_failure.failure_diagnostic(error)}
    args.termination_log.write_text(json.dumps(result), encoding="ascii")
    return 0 if result["ok"] else 1
