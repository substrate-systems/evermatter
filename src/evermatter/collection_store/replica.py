"""Dark, authority-bound publication of collection-store replicas."""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import secrets
import sqlite3
import stat
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path

from .. import call_spans, held_fs, reserved_paths, state_paths
from ..cli_ops import OpError
from ..kbdir import Layout, managed_root, managed_root_rel
from . import authority, chain, connection, legacy_originals, schema, snapshot, tokens

logger = logging.getLogger(__name__)

_OWNER = "collection_store.replica"
_DESCRIPTOR = reserved_paths.REPLICA_DESCRIPTOR_ID
_TOKEN = snapshot._TOKEN
_PENDING = schema.META_PENDING_REPLICA_PUBLICATION
_DIGEST = schema.META_LAST_PUBLISHED_REPLICA_SHA256
_PUBLISHED = schema.META_PUBLISHED_REPLICA_HEAD
_EPOCH = schema.META_PUBLISHED_REPLICA_EPOCH
_INTENT = schema.META_PUBLISHED_INTENT_SHA256
_HELD = schema.META_REPLICA_PUBLICATION_HELD
_AMBIGUOUS_REPLICA = "replica file has ambiguous identity"


@dataclass(frozen=True, slots=True)
class PublicationResult:
    """The actual installed business head, or an honest unresolved outcome."""

    status: str
    commit_seq: int | None = None
    head_hash: str | None = None
    reason: str | None = None
    #: A ``retry_pending`` attempt that stopped at its time limit or was cancelled, which a later copy can finish.
    stopped: bool = False
    #: Nothing was tried, because this process already runs another publication of the replica.
    running: bool = False


#: Each publication's private workspace beside the replica is this prefix and its intent token.
WORKSPACE_PREFIX = ".exomem-collection-replica-work-"
#: A copy writes its stage within its publication deadline. A workspace that nothing has touched for
#: this long belongs to no running copy, so doctor reports it as kept.
KEPT_WORKSPACE_AGE_SECONDS = 60 * 60
#: Each kept workspace can hold a copy of the store. Publication allocates no new one while this many
#: stay, so repeated interruptions cannot fill the disk; it resumes once the owner deletes them.
KEPT_WORKSPACE_CAP = 2
#: The bytes of a stage's first page: a copy has SQLite's default page size.
_FIRST_PAGE = 4096
#: The error code of a publication that kept workspaces hold.
HELD_CODE = "COLLECTION_STORE_PUBLICATION_HELD"


def replica_path(vault_root: Path, *, layout: Layout | None = None) -> Path:
    """The fixed vault-side replica; the live store remains external."""
    return managed_root(Path(vault_root), layout=layout) / "_Collections" / connection.STORE_FILENAME


def relayout_predecessor(reader: sqlite3.Connection) -> str:
    """Return the replica bytes that the next publisher can replace at the new path."""
    digest, pending, diverged = (
        reader.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
        for key in (_DIGEST, _PENDING, schema.META_REPLICA_DIVERGENCE)
    )
    if digest is not None and pending is None and diverged is None:
        try:
            return tokens._hex64(digest[0], "published replica digest")
        except ValueError:
            pass
    raise OpError("RELAYOUT_REPLICA_UNVERIFIED", "Finish publishing a verified collection replica before relayout.")


def read_copy_meta(vault_root: Path, keys: tuple[str, ...], *, leaf: str | None = None) -> dict[str, str]:
    """The ``keys`` that the vault's replica holds in its ``store_meta``, read without writing; raises what the read raises.

    ``store_meta`` is a generic key and value table at every schema, so it is read without the store's schema
    ceiling: a replica that an older or a newer build wrote reads too. Whether a missing file is absent or
    unreadable is the caller's to decide. ``leaf`` names a replica that was set aside beside the published one.
    """
    path = replica_path(Path(vault_root)).resolve()
    if leaf is not None:
        path = path.with_name(leaf)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True,
                                 timeout=connection.BUSY_TIMEOUT_MS / 1000)) as reader:
        return dict(reader.execute(
            f"SELECT key, value FROM store_meta WHERE key IN ({', '.join('?' * len(keys))})", keys))


def installed_digests(predecessor, pending):
    """Only a ready intent can have placed new bytes at the canonical name."""
    if pending is not None and pending["phase"] == "ready":
        return (predecessor, pending["sha256"])
    return (predecessor,)


class _Retry(Exception):
    pass


class _Stopped(_Retry):
    """The attempt reached its deadline or its cancellation check before it finished."""


def _stopped(error):
    """Whether ``error`` ended an attempt at its time limit or by cancellation, never judged by its text."""
    if isinstance(error, held_fs.HeldFsError):
        return error.code == held_fs.COPY_STOPPED
    if isinstance(error, connection.CollectionStoreError):
        return error.code == "COLLECTION_SNAPSHOT_CANCELLED"
    return isinstance(error, (_Stopped, snapshot.DeadlineElapsed))


class _Diverged(Exception):
    pass


class _Held(Exception):
    """Kept workspaces reached the cap, so publication allocates no new one until the owner deletes them."""


def _held_reason(kept):
    return (f"publication is held by {len(kept)} leftover staging entries under _Collections "
            f"({', '.join(kept)}); delete them to resume it")


def _recorded_hold(raw):
    """The hold verdict that ``raw`` records, or None when it records none or cannot be read."""
    try:
        verdict = None if raw is None else json.loads(raw)
        if verdict is not None and not (isinstance(verdict["names"], list) and isinstance(verdict["since"], str)):
            return None
        return verdict
    except (ValueError, TypeError, KeyError):
        # Only publication writes it; an unreadable one is rewritten at the next held attempt.
        return None


def recorded_hold(vault_root):
    """The hold that the last staging attempt for this vault's live store recorded, else None.

    The verdict names the entries that held it and since when. None also when the vault has no
    live store. Raises what opening or reading the store raises.
    """
    path = connection.store_path(Path(vault_root))
    if not path.exists():
        return None
    reader, _ = connection._open_read_only(path, connection.BUSY_TIMEOUT_MS)
    with closing(reader):
        row = reader.execute("SELECT value FROM store_meta WHERE key=?", (_HELD,)).fetchone()
    return None if row is None else _recorded_hold(row[0])


def _empty_stage(workspace_leaf, name, *, regular, links, start):
    """Whether ``name``, the only entry of the workspace ``workspace_leaf``, is a stage that holds no store.

    A copy is one transaction, and SQLite writes a new file's first page at its commit, never before. So a
    copy that a killed process left in the middle starts with a blank page: no SQLite opens it, and its
    content can never prove it. A rollback truncates the stage to zero bytes. Removing either loses
    nothing, as removing an empty folder does. Only the stage that the workspace's own token names
    qualifies: a regular file with one link and, being the only entry, no SQLite companion.
    ``start()`` reads the file's first page (``_FIRST_PAGE`` bytes, or all of a shorter file).
    """
    token = workspace_leaf.removeprefix(WORKSPACE_PREFIX)
    return (_TOKEN.fullmatch(token) is not None and name == f"{snapshot._PREFIX}{token}.sqlite"
            and regular and links == 1 and not any(start()))


def _first_page(descriptor):
    os.lseek(descriptor, 0, os.SEEK_SET)
    return os.read(descriptor, _FIRST_PAGE)


def _first_page_at(path):
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))) as file:
        return file.read(_FIRST_PAGE)


def keeps_entry(parent, leaf):
    """Whether the folder ``leaf`` under ``parent`` keeps an entry that publication cannot retire.

    It reads plain paths for a caller that holds no publication; ``_Publisher.keeps_entries``
    decides the same under the name-change gate. A folder that cannot be read keeps one.
    """
    folder = parent / leaf
    try:
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            return False
        with os.scandir(folder) as found:
            entries = list(itertools.islice(found, 2))
        if len(entries) != 1:
            return bool(entries)
        info = entries[0].stat(follow_symlinks=False)
        if not info.st_nlink:
            # A directory entry's own stat withholds the link count (zero) on Windows; `lstat` reads it, as the
            # vault census does (`semantic_contract._file_entry`).
            info = os.lstat(entries[0].path)
        return not _empty_stage(leaf, entries[0].name, regular=stat.S_ISREG(info.st_mode),
                                links=info.st_nlink, start=lambda: _first_page_at(entries[0].path))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def standing_hold(vault_root, conn):
    """Why the next staging attempt would hold again under the hold that the live store ``conn`` records, else None.

    The hold stands while at least ``KEPT_WORKSPACE_CAP`` of the folders it names keep an entry that
    publication cannot retire; once the owner deletes them, it no longer does.
    """
    row = conn.execute("SELECT value FROM store_meta WHERE key=?", (_HELD,)).fetchone()
    verdict = None if row is None else _recorded_hold(row[0])
    kept = None if verdict is None else still_kept(vault_root, verdict)
    return None if kept is None else _held_reason(kept)


def still_kept(vault_root, verdict):
    """The folders of the recorded hold ``verdict`` that keep an entry while the hold stands, else None.

    The hold stands while at least ``KEPT_WORKSPACE_CAP`` of them keep one (``keeps_entry``).
    """
    parent = replica_path(Path(vault_root)).parent
    kept = [leaf for leaf in verdict["names"] if keeps_entry(parent, leaf)]
    return kept if len(kept) >= KEPT_WORKSPACE_CAP else None


@dataclass(slots=True)
class _Verification:
    file: held_fs.HeldFile
    parent: held_fs.HeldDirectory
    leaf: str
    version: held_fs.FileVersion
    digest: str | None = None
    fsynced: bool = False
    intent_loaded: bool = False
    intent_raw: str | None = None


def _metadata(writer: connection.WriterConnection) -> dict[str, str]:
    return legacy_originals.metadata(writer.connection)


def _head(metadata: dict[str, str]) -> dict:
    return {
        "store_id": metadata[schema.META_STORE_ID],
        "instance_id": metadata[schema.META_INSTANCE_ID],
        "commit_seq": int(metadata[schema.META_COMMIT_SEQ]),
        "head_hash": metadata.get(schema.META_STORE_HEAD_HASH),
    }


def _json(value: dict) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _intent_digest(metadata: Mapping[str, str | None]) -> str | None:
    """The digest of the store's pending intent row, or None when it has none."""
    raw = metadata.get(authority.PENDING_CREATE)
    return None if raw is None else hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _published_metadata_current(metadata, *, copied_raw=None, raw_marker=None):
    """Completed local intent cleanup leaves the authentic replica bookkeeping intact."""
    if metadata.get(_EPOCH) != metadata.get(schema.META_LEASE_EPOCH):
        return False
    if _intent_digest(metadata) == metadata.get(_INTENT):
        return True
    if (metadata.get(authority.PENDING_CREATE) is not None or copied_raw is None
            or raw_marker is None or json.loads(metadata[_PUBLISHED]) != _head(metadata)
            or _intent_digest({authority.PENDING_CREATE: copied_raw}) != metadata.get(_INTENT)):
        return False
    intent = authority.parse_pending_create(copied_raw)
    # Only a cleanup after the marker named the create leaves the copy current. An adopter's wider acceptance
    # of a routine create at its expected marker does not apply: such a cleanup abandoned the create.
    return intent["kind"] != authority.EXPORT and intent["target_marker"].encode() == raw_marker


def covering_head(conn, intent):
    """The published head when the installed replica carries ``intent``'s create, else None.

    It reads ``store_meta`` and the create's ``txns`` row only, so the head reader serves it outside the
    vault boundary, and the cutover rechecks it under the boundary. The replica covers the create when
    its published head is at or past the create's commit, at the live lease epoch, with the live intent,
    and no publication has reached its ready phase, which renames the installed replica aside.
    Malformed bookkeeping is the publisher's to settle, so it covers nothing.
    """
    keys = (_PUBLISHED, _EPOCH, _INTENT, _PENDING, _DIGEST, schema.META_LEASE_EPOCH, authority.PENDING_CREATE)
    metadata = dict(conn.execute(
        f"SELECT key,value FROM store_meta WHERE key IN ({','.join('?' * len(keys))})", keys))
    row = conn.execute("SELECT commit_seq FROM txns WHERE txn_id=?", (intent["txn_id"],)).fetchone()
    try:
        published = json.loads(metadata[_PUBLISHED])
        phase = None if metadata.get(_PENDING) is None else json.loads(metadata[_PENDING])["phase"]
        covered = (row is not None and int(published["commit_seq"]) >= row[0]
                   and metadata.get(_DIGEST) is not None
                   and metadata.get(_EPOCH) is not None
                   and metadata.get(_EPOCH) == metadata.get(schema.META_LEASE_EPOCH)
                   and _intent_digest(metadata) is not None
                   and _intent_digest(metadata) == metadata.get(_INTENT)
                   and (phase is None or phase == "staging"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return {**published, "sha256": metadata[_DIGEST]} if covered else None


def published_evidence(metadata):
    """The bookkeeping proving the installed replica carries this live head, epoch and intent, else None.

    A re-admission that finds the same evidence under the boundary, with the replica bytes
    it names, has nothing to publish. Any pending intent, divergence or foreign adoption
    record is the full publication path's to settle.
    """
    if (metadata.get(_PENDING) is not None or metadata.get(authority.PENDING_CREATE) is not None
            or metadata.get(schema.META_REPLICA_DIVERGENCE) is not None
            or metadata.get(schema.META_ADOPTED_FOREIGN_REPLICA) is not None
            or metadata.get(authority.MARKER_REQUIRED) != "1"
            or metadata.get(_DIGEST) is None
            # Published heads are written only as ``_json``; a malformed one is the full path's to judge.
            or metadata.get(_PUBLISHED) != _json(_head(metadata))
            or not _published_metadata_current(metadata)):
        return None
    return (_json(_head(metadata)), metadata[_DIGEST], metadata.get(_EPOCH), metadata.get(_INTENT))


def _private_copy_metadata(filesystem, file, version, *, digest=None, deadline=None, cancelled=None, check):
    """The ``store_meta`` of a private copy of the held ``file``, which must stay at ``version``.

    SQLite opens only the private copy, never a vault name. With ``digest``, the copy must hash to it.
    A copy that ``deadline`` or ``cancelled`` stops raises ``_Stopped``, so no caller reads it as unproven bytes.
    """
    check()
    with reserved_paths.private_copy_directory() as private:
        with held_fs.acquire(private).require() as private_fs:
            with private_fs.parent(".").require() as parent:
                if file.version() != version:
                    raise _Retry("held copy changed before private copy")
                copied = filesystem.copy(
                    file, parent, connection.STORE_FILENAME, max_bytes=version.size, deadline=deadline,
                    cancelled=cancelled,
                )
                if copied.error is not None and copied.error.code == held_fs.COPY_STOPPED:
                    raise _Stopped("the private verification copy stopped") from copied.error
                copied.require()
                check()
                if file.version() != version:
                    raise _Retry("held copy changed during private copy")
                with private_fs.file(parent, connection.STORE_FILENAME).require() as copied:
                    copied_version = copied.version()
                    if (copied_version.size != version.size
                            or (digest is not None and snapshot._file_sha256(copied.descriptor, check) != digest)
                            or copied.version() != copied_version):
                        raise _Retry("private copy differs from the held file")
                    reader, _ = connection._open_read_only(private / connection.STORE_FILENAME, 50)
                    try:
                        metadata = legacy_originals.metadata(reader)
                    finally:
                        reader.close()
                    with private_fs.file(parent, connection.STORE_FILENAME).require() as current:
                        if current.version() != copied_version or copied.version() != copied_version:
                            raise _Retry("private copy changed while reading metadata")
    check()
    return metadata


def _read_copied_intent(filesystem, witness, *, digest, head, epoch, deadline=None, cancelled=None, progress=None):
    """Read metadata from a private copy of the authenticated retained descriptor."""
    metadata = _private_copy_metadata(
        filesystem, witness.file, witness.version, digest=digest, deadline=deadline, cancelled=cancelled,
        check=progress if progress is not None else lambda: None,
    )
    try:
        copied_head = _head(metadata)
    except (KeyError, ValueError, TypeError) as error:
        raise _Retry("private copy metadata is invalid") from error
    if copied_head != head or metadata.get(schema.META_LEASE_EPOCH) != epoch:
        raise _Retry("private copy metadata differs from the published replica")
    return metadata.get(authority.PENDING_CREATE)


def file_writer_marker(root, acquired=None):
    """Prove current local publication and complete routing without admitting a store producer."""
    from ..writer_lease import CollectionStoreHead

    raw = authority.read_marker(root)
    if raw is None:
        return None
    marker = authority.parse_marker(root, raw)
    if marker["version"] != 2:
        return None
    with closing(connection.open_ownership_reader(connection.store_path(root))) as reader:
        reader.execute("BEGIN")
        metadata = legacy_originals.metadata(reader)
        head = CollectionStoreHead.from_json(_head(metadata))
        tail = reader.execute(
            "SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC LIMIT 1"
        ).fetchone()
        # Only current local published evidence relaxes the file fence; business heads omit intent changes.
        if ((tail or (0, None)) != (head.commit_seq, head.head_hash)
                or marker["store_id"] != head.store_id
                or authority.PENDING_CREATE in metadata or _PENDING in metadata
                or schema.META_REPLICA_DIVERGENCE in metadata):
            return None
        if {entry["collection_id"] for entry in marker["collections"]} != {
                row[0] for row in reader.execute("SELECT collection_id FROM collections")}:
            return None
        for entry in marker["collections"]:
            authority.require_selected(reader, marker, entry, root=root)
        digest = metadata.get(_DIGEST)
        tokens._hex64(digest, "published replica digest")
        if CollectionStoreHead.from_json(json.loads(metadata[_PUBLISHED])) != head:
            return None
        if acquired is not None and (
                not acquired.granted or acquired.collection_store_head != head
                or acquired.required_collection_store_capability != marker["collection_store_fence"]["capability"]
                or acquired.collection_store_fence_generation != marker["collection_store_fence"]["generation"]):
            return None
        relative = replica_path(root).relative_to(root)
        with held_fs.acquire(root).require() as filesystem:
            with filesystem.parent(relative.parent.as_posix()).require() as parent:
                with filesystem.file(parent, relative.name).require() as file:
                    version = file.version()
                    if snapshot._file_sha256(file.descriptor) != digest or file.version() != version:
                        return None
                    # A publisher older than the epoch and intent bookkeeping recorded neither key, so
                    # nothing can bind them; the digest-checked copy at the current head is its proof.
                    # The store's own producer republishes it and stamps the epoch on its first publication.
                    legacy = _EPOCH not in metadata and _INTENT not in metadata
                    copied_raw = None
                    if not legacy and not _published_metadata_current(metadata):
                        copied_raw = _read_copied_intent(
                            filesystem, _Verification(file, parent, relative.name, version),
                            digest=digest, head=_head(metadata), epoch=metadata.get(_EPOCH),
                        )
                    if not legacy and not _published_metadata_current(
                            metadata, copied_raw=copied_raw, raw_marker=raw):
                        return None
                    filesystem.validate_directory(parent).require()
                    with filesystem.file(parent, relative.name).require() as current:
                        if (not held_fs._same_file_identity(file.identity, current.identity)
                                or current.version() != version):
                            return None
        return raw if authority.read_marker(root) == raw else None


class _Publisher:
    def __init__(self, root, writer, authority_check, deadline, cancelled):
        self.root = Path(root).resolve()
        self.writer = writer
        self.authority_check = authority_check
        self.deadline = deadline
        self.cancelled = cancelled
        #: Ends a copy, and never a swap: between its two renames the vault has no replica at its name.
        self.copy_ended = None
        self.metadata = _metadata(writer)
        self.identity = _head(self.metadata)
        self.epoch = self.metadata.get(schema.META_LEASE_EPOCH)
        self.pending_raw = self.metadata.get(_PENDING)
        self.filesystem = None
        self.kb_parent = None
        self.parent = None
        self.workspace = None
        self.workspace_relative = None
        self.relative = replica_path(self.root).parent.relative_to(self.root)
        self.steps = None
        self.step = None
        self.patience = 0.0
        # ``(first, longest)`` once the swap holds a finished copy: a busy step is then tried again (`enter_store_step`).
        self.swap_retry = None
        self.verifications = {}
        self.locations = {}
        # The token whose stage a committed ready intent owns. Before that, the stage's own context retires it.
        self.claimed = None

    def enter_step(self, *, advance_identity=True):
        writer, self.authority_check = self.enter_store_step()
        self.writer = writer
        if advance_identity:
            self.enter_identity_step()
        else:
            self.steps.enter_context(state_paths.resolution_scope())

    def enter_store_step(self):
        """Enter the next boundary step; during a swap, keep the finished copy while the store is too busy for it.

        A refused step has no effect, and the copy took long to make. So the swap's first step, and each step
        that resumes it after a hash or fsync outside the boundary (`outside`), is tried again in this call.
        Between ticks an orderly publication could settle and retire the stage under the open copy. The
        swap rechecks metadata, topology and versions before any effect, so a copy gone stale fails there.
        """
        pause = None
        while True:
            try:
                return self.steps.enter_context(self.step(self.patience, self.cancelled))
            except connection.CollectionStoreError as error:
                if self.swap_retry is None or error.code != "COLLECTION_STORE_BUSY":
                    raise
                first, longest = self.swap_retry
                # Every arrival waited at the gate of a step that held it, so the next one comes after the pause
                # the publisher takes after such a step; a step that gated nobody tries again sooner.
                pause = longest if getattr(error, "gate_held", False) else (
                    first if pause is None else min(pause * 2, longest))
                if time.monotonic() + pause >= self.deadline:
                    raise
                refused = error
            resume = time.monotonic() + pause
            while (left := resume - time.monotonic()) > 0:
                if self.cancelled is not None and self.cancelled():
                    raise refused
                time.sleep(min(0.05, left))

    def enter_identity_step(self, *, required=True):
        # An advancing name operation can try the gate while holding write
        # admission. A scan holding it must never make that window wait.
        try:
            self.steps.enter_context(reserved_paths._identity_coordination_scope(
                self.root, descriptor_ids=(_DESCRIPTOR,), deadline=time.monotonic()
            ))
        except OpError as error:
            if error.code != "MUTATION_BUSY":
                raise
            if not required:
                return False
            # Return the idle borrowed writer normally so the next request can reuse it.
            self.steps.close()
            self.writer = self.authority_check = None
            raise _Retry(str(error)) from error
        # Placement is resolved once per step, after the boundary is held, as a request does.
        self.steps.enter_context(state_paths.resolution_scope())
        return True

    def forget(self, leaf, parent=None):
        witness = self.verifications.pop((id(parent or self.parent), leaf), None)
        if witness is not None:
            witness.file.close()

    def close_verifications(self):
        for witness in self.verifications.values():
            witness.file.close()
        self.verifications.clear()

    @contextmanager
    def outside(self, *, allow_diverged=False, advance_identity=True):
        """Release exclusion for verification, then compare its complete observation."""
        self.check(allow_diverged=allow_diverged, effect=False)
        metadata = _metadata(self.writer)
        # Business commits and pending creates may advance while the copy is verified.
        fixed = {key: metadata.get(key) for key in (
            _PENDING, _DIGEST, _PUBLISHED, _EPOCH, _INTENT, schema.META_REPLICA_DIVERGENCE,
            schema.META_ADOPTED_FOREIGN_REPLICA,
        )}
        topology = [(parent, set(self.filesystem.iter_names(parent)))
                    for parent in (self.parent, self.workspace) if parent is not None] if advance_identity else ()
        if self.steps is not None:
            self.steps.close()
            self.writer = self.authority_check = None
        yield
        if self.steps is not None:
            self.enter_step(advance_identity=advance_identity)
        self.check(allow_diverged=allow_diverged, effect=False)
        current = _metadata(self.writer)
        if any(current.get(key) != value for key, value in fixed.items()):
            raise _Retry("publication metadata changed during verification")
        if any(set(self.filesystem.iter_names(parent)) != names for parent, names in topology):
            raise _Retry("publication names changed during verification")
        for witness in self.verifications.values():
            with self.filesystem.file(witness.parent, witness.leaf).require() as current:
                if current.version() != witness.version or witness.file.version() != witness.version:
                    raise _Retry("publication file changed during verification")

    def check(self, *, allow_diverged=False, effect=True):
        """Recheck authority, identity, epoch, intent and directories before going on.

        Only the authority callback asks the coordinator (A3); the writer's guard repeats its
        evaluation. A check after which this publisher changes nothing on disk but a flush before
        its next check passes ``effect=False`` and may trust a fresh local lease grant. A store
        transaction asks the coordinator as it begins, and its inner check asks again before the
        commit, so no filesystem or SQL effect follows a lost lease.
        """
        from ..writer_lease import progress_check

        with progress_check():
            self.writer.require_write_authority(allow_diverged=allow_diverged)
        with nullcontext() if effect else progress_check():
            if not self.authority_check():
                raise _Retry("publication authority was lost")
        if self.writer.path != connection.store_path(self.root).resolve():
            raise _Retry("live store binding changed")
        if self.cancelled is not None and self.cancelled():
            raise _Stopped("publication was cancelled")
        if time.monotonic() >= self.deadline:
            raise _Stopped("publication deadline elapsed")
        current = _metadata(self.writer)
        if any(current[key] != self.identity[key] for key in ("store_id", "instance_id")):
            raise _Retry("store identity changed")
        if current.get(schema.META_LEASE_EPOCH) != self.epoch:
            raise _Retry("lease epoch changed")
        if current.get(_PENDING) != self.pending_raw:
            raise _Retry("publication intent changed")
        for parent in (self.kb_parent, self.parent, self.workspace):
            if parent is not None:
                # The vault root of a `root` vault has no name in a parent to check.
                self.filesystem.validate_directory(
                    parent, require_name=bool(getattr(parent, "named", False))
                ).require()

    def validate_head(self, value):
        if not isinstance(value, dict):
            raise ValueError("invalid published head")
        for key in ("store_id", "instance_id"):
            snapshot._uuid(value[key])
            if value[key] != self.identity[key]:
                raise ValueError("publication identity is foreign")
        sequence, head = value["commit_seq"], value["head_hash"]
        snapshot._head(sequence, head)
        current = _head(_metadata(self.writer))
        if sequence > current["commit_seq"]:
            raise ValueError("publication is ahead of live store")
        if sequence:
            found = self.writer.connection.execute(
                "SELECT store_head_hash FROM txns WHERE commit_seq=?", (sequence,)
            ).fetchone()
            if found != (head,):
                raise ValueError("publication head is not an ancestor")
        return {key: value[key] for key in self.identity}

    def pending(self):
        if self.pending_raw is None:
            return None
        try:
            value = json.loads(self.pending_raw)
            fields = {
                "version",
                "phase",
                "token",
                "workspace_leaf",
                "workspace_identity",
                "stage_leaf",
                "store_id",
                "instance_id",
                "lease_epoch",
            }
            if value.get("phase") == "ready":
                fields |= {"sha256", "commit_seq", "head_hash"}
            elif value.get("phase") != "staging":
                raise ValueError("invalid publication phase")
            if set(value) != fields:
                raise ValueError("invalid publication intent")
            if type(value["version"]) is not int or value["version"] != 2:
                raise ValueError("unsupported publication intent")
            if not isinstance(value["token"], str) or not _TOKEN.fullmatch(value["token"]):
                raise ValueError("invalid publication token")
            if value["workspace_leaf"] != f"{WORKSPACE_PREFIX}{value['token']}":
                raise ValueError("invalid owned workspace")
            if value["stage_leaf"] != f"{snapshot._PREFIX}{value['token']}.sqlite":
                raise ValueError("invalid owned stage")
            for key in ("store_id", "instance_id"):
                if value[key] != self.identity[key]:
                    raise ValueError("publication identity is foreign")
            identity = value["workspace_identity"]
            if identity is not None:
                if not isinstance(identity, dict) or set(identity) != {
                    "device",
                    "inode",
                    "kind",
                    "link_count",
                }:
                    raise ValueError("invalid workspace identity")
                if identity["kind"] != "directory" or any(
                    type(identity[key]) is not int or identity[key] < 0
                    for key in ("device", "inode", "link_count")
                ):
                    raise ValueError("invalid workspace identity")
            if value["phase"] == "ready":
                if identity is None:
                    raise ValueError("ready workspace identity is missing")
                tokens._hex64(value["sha256"], "replica digest")
                self.validate_head(value)
            if value["lease_epoch"] != self.epoch:
                raise _Retry("pending publication belongs to another lease epoch")
            return value
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            self.diverge("invalid pending publication")
            raise _Diverged from error

    def published(self):
        metadata = _metadata(self.writer)
        digest, raw = metadata.get(_DIGEST), metadata.get(_PUBLISHED)
        if digest is None and raw is None:
            return None, None
        try:
            tokens._hex64(digest, "published replica digest")
            if raw is None:
                # Only a tenure adopted at this head knows the replica's exact bytes but
                # not its own published head; it must republish before reporting one.
                entry = json.loads(metadata[schema.META_LINEAGE])[-1]
                if (entry["instance_id"] != metadata[schema.META_INSTANCE_ID]
                        or entry["adopted_from"] is None
                        or entry["adopted_at_commit_seq"] != int(metadata[schema.META_COMMIT_SEQ])):
                    raise ValueError("a published digest needs its published head")
                return digest, None
            return digest, self.validate_head(json.loads(raw))
        except (ValueError, TypeError, LookupError, AttributeError) as error:
            self.diverge("invalid published replica head")
            raise _Diverged from error

    def bookkeeping(self, values):
        # The check inside the transaction asks the coordinator last before the commit.
        self.check(effect=False)
        # Writes only `store_meta`, never a row a collection's release reads: collection-free keeps the kept
        # view decisions (#3978). `release_cache.account` is not called here: it ends the collection-free
        # accounting at its first change, which is the drop this flag exists to avoid.
        with self.writer.transaction(collection_free=True) as conn:
            self.check()
            for key, value in values.items():
                if value is None:
                    conn.execute("DELETE FROM store_meta WHERE key=?", (key,))
                else:
                    conn.execute(
                        "INSERT INTO store_meta(key,value) VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value),
                    )
        if _PENDING in values:
            self.pending_raw = values[_PENDING]
        self.metadata = _metadata(self.writer)

    def diverge(self, reason, *, foreign=None, leaf=None, parent=None):
        marker = {"reason": reason}
        if foreign is not None:
            marker.update(self.aside(foreign, leaf, parent))
        self.bookkeeping({schema.META_REPLICA_DIVERGENCE: _json(marker)})
        if foreign is not None:
            # Durable divergence fences business writes before preservation.
            self.preserve(foreign, leaf, parent, marker)
        raise _Diverged(reason)

    def aside(self, foreign, leaf, parent):
        return {
            "source_leaf": self.leaf_relative(leaf, parent).as_posix(),
            "foreign_leaf": f".foreign-{self.identity['instance_id']}-{secrets.token_hex(16)}",
            "sha256": self.digest(foreign),
        }

    def preserve(self, foreign, leaf, parent, marker):
        """Keep foreign bytes aside, no-clobber; this seam retains every other authority check."""
        self.check(allow_diverged=True)
        with self.moved(foreign, self.parent, marker["foreign_leaf"]) as (result, effect):
            result.require()
            self.forget(leaf, parent)
            self.check(allow_diverged=True)
            with self.file(marker["foreign_leaf"], required=True) as preserved:
                # Before the hash, which lets other owners go on meanwhile: whatever file it is, the name is private.
                self.record(marker["foreign_leaf"], preserved.identity)
                effect.done = False
                if (
                    not held_fs._same_file_identity(foreign.identity, preserved.identity)
                    or self.digest(preserved, allow_diverged=True) != marker["sha256"]
                ):
                    raise _Diverged("foreign preservation identity changed; all bytes retained")
        self.record(leaf, None, parent=parent)
        for directory in (self.parent, self.workspace):
            if directory is not None:
                self.check(allow_diverged=True, effect=False)
                self.filesystem.flush_directory(directory).require()

    def file(self, leaf, *, required=False, parent=None, access="mutate", preserve_ambiguous=False):
        result = self.filesystem.file(parent or self.parent, leaf, access=access)
        if result.error is not None:
            if result.error.code == "MISSING":
                if required:
                    raise _Retry("publication file disappeared before verification")
                return None
            if (result.error.code == "UNSAFE_PATH" and leaf == connection.STORE_FILENAME
                    and (parent is None or parent is self.parent)):
                self.diverge(_AMBIGUOUS_REPLICA)
        file = result.require()
        if file.identity.link_count != 1:
            file.close()
            if preserve_ambiguous:
                raise _Retry(_AMBIGUOUS_REPLICA)
            self.diverge(_AMBIGUOUS_REPLICA)
        self.locations[id(file)] = (parent or self.parent, leaf)
        return file

    def digest(self, file, *, allow_diverged=False, advance_identity=True):
        """Keep the verified inode until a coordinated replacement handle compares equal."""
        parent, leaf = self.locations[id(file)]
        key = (id(parent), leaf)
        witness = self.verifications.get(key)
        version = file.version()
        if witness is not None:
            if witness.version != version:
                raise _Retry("publication file changed after verification")
            if witness.digest is not None:
                return witness.digest
        else:
            retained = self.filesystem.file(parent, leaf).require()
            if retained.version() != version:
                retained.close()
                raise _Retry("publication name changed before verification")
            witness = _Verification(retained, parent, leaf, version)
            self.verifications[key] = witness
        with self.outside(allow_diverged=allow_diverged, advance_identity=advance_identity):
            found = snapshot._file_sha256(witness.file.descriptor, self._progress)
            if witness.file.version() != version:
                raise _Retry("publication file changed while hashing")
            witness.digest = found
        return found

    def matches_digest(self, file, expected):
        return expected is not None and self.digest(file) == expected

    def _progress(self):
        if self.cancelled is not None and self.cancelled():
            raise _Stopped("publication was cancelled")
        if time.monotonic() >= self.deadline:
            raise _Stopped("publication deadline elapsed")

    def leaf_relative(self, leaf, parent=None):
        return (
            self.workspace_relative / leaf
            if parent is self.workspace and parent is not None
            else self.relative / leaf
        )

    def expect(self, relative):
        """Log a name that the next effect makes, before it does. The step can end before ``record``, and a walk for the
        private files that this step crosses reads only the logged names again."""
        reserved_paths._note_identity_changes(self.root, _DESCRIPTOR, (relative.as_posix(),))

    @contextmanager
    def moved(self, file, parent, leaf):
        """Rename ``file`` and give the result. The name is recorded in this block: without it, this process's list of
        the private files ends, because it would lack the name."""
        self.expect(self.leaf_relative(leaf, parent))
        with reserved_paths._effect_registered_or_dropped(self.root, applies=True) as effect:
            yield effect.attempt(
                lambda: self.filesystem.rename(file, parent, leaf, replace=False),
                lambda: not reserved_paths._name_holds(self.filesystem, parent, leaf, file.identity),
            ), effect

    def record(self, leaf, identity, *, parent=None):
        reserved_paths._replace_published_owner_path(
            self.root, _DESCRIPTOR, self.leaf_relative(leaf, parent), identity
        )

    def remove(self, leaf, expected):
        if self.workspace is None:
            return
        file = self.file(leaf, parent=self.workspace)
        if file is None:
            return
        with file:
            if self.digest(file) != expected:
                self.diverge(
                    "unexpected publication cleanup content",
                    foreign=file,
                    leaf=leaf,
                    parent=self.workspace,
                )
            self.check()
            self.filesystem.unlink(file).require()
            self.forget(leaf, self.workspace)
        self.record(leaf, None, parent=self.workspace)

    def flush(self, *, after_name_change=False):
        """Make earlier effects in both directories durable; it changes no name or byte.

        ``after_name_change``: since their last flush, only a held rename or directory unlink
        changed them, so a filesystem whose name changes flush their parents has nothing left.
        """
        if after_name_change and self.filesystem.name_changes_flush_parents:
            return
        self.check(effect=False)
        self.filesystem.flush_directory(self.parent).require()
        if self.workspace is not None:
            self.check(effect=False)
            self.filesystem.flush_directory(self.workspace).require()

    def rename(self, file, leaf, *, parent=None, capture=False):
        parent = parent or self.parent
        self.check()
        with self.moved(file, parent, leaf) as (result, _effect):
            if result.error is not None and result.error.code == "DESTINATION_EXISTS":
                unexpected = self.file(leaf, parent=parent)
                if unexpected is not None:
                    with unexpected:
                        self.diverge(
                            "publication destination arrived or collided",
                            foreign=unexpected,
                            leaf=leaf,
                            parent=parent,
                        )
                self.diverge("publication destination arrived or collided")
            result.require()
            source_parent, source_leaf = self.locations[id(file)]
            self.forget(source_leaf, source_parent)
            with self.file(leaf, required=True, parent=parent) as installed:
                if not capture and not held_fs._same_file_identity(file.identity, installed.identity):
                    self.diverge(
                        "publication identity changed during rename",
                        foreign=installed,
                        leaf=leaf,
                        parent=parent,
                    )
                self.record(leaf, installed.identity, parent=parent)

    def open_workspace(self, pending, *, create=False, recovery=False):
        """Hold the intent's workspace, or leave none held when the directory is missing.

        ``recovery``: a restored vault holds the same files under new inodes, so another directory at the
        recorded name is taken over. `resolve` proves each file in it by content before it uses or removes one.
        """
        self.check()
        self.workspace_relative = self.relative / pending["workspace_leaf"]
        if create:
            self.expect(self.workspace_relative)
        result = self.filesystem.parent(
            self.workspace_relative.as_posix(), create=create, exclusive=create, access="mutate"
        )
        if result.error is not None and result.error.code == "MISSING" and not create:
            return
        self.workspace = result.require()
        identity = self.workspace.identity
        recorded = pending["workspace_identity"]
        same = recorded is None or held_fs._same_file_identity(identity, held_fs.StableIdentity(**recorded))
        if identity.device != self.parent.identity.device or not same and not recovery:
            raise _Retry("publication workspace identity changed")
        if not same:
            pending["workspace_identity"] = asdict(identity)
            self.bookkeeping({_PENDING: _json(pending)})
        elif recorded is None:
            if set(self.filesystem.iter_names(self.workspace)):
                raise _Retry("unrecorded publication workspace is not empty")
            self.flush()
            pending["workspace_identity"] = asdict(identity)
            self.bookkeeping({_PENDING: _json(pending)})
        self.record(pending["workspace_leaf"], identity)

    def retire_staging_workspace(self, pending):
        """Remove an interrupted stage's workspace when nothing unproven is left; return whether it stays.

        This process first retires a stage that it still holds open; any process retires a stage
        that its content proves. An empty directory holds no bytes, so its removal needs no
        allocation proof, and neither does a lone stage that holds none (``_empty_stage``).
        Anything else at the name stays for the owner, so that it never stalls the intent's
        retirement. A ``pending`` without a ``stage_leaf`` names a workspace that no intent owns,
        and only its emptiness retires it.
        """
        self.check()
        relative = self.relative / pending["workspace_leaf"]
        result = self.filesystem.parent(relative.as_posix(), access="mutate")
        if result.error is not None:
            return result.error.code != "MISSING"
        with result.require() as workspace:
            if workspace.parent_identity is None or not held_fs._same_file_identity(
                workspace.parent_identity, self.parent.identity
            ):
                return True
            self.check()
            if "stage_leaf" in pending and (
                    snapshot.retire_held_stage(self.root, self.filesystem, workspace, pending["stage_leaf"], self.check)
                    or self.retire_proven_stage(workspace, pending)):
                reserved_paths._replace_published_owner_path(
                    self.root, _DESCRIPTOR, relative / pending["stage_leaf"], None
                )
                self.check(effect=False)
                self.filesystem.flush_directory(workspace).require()
            # The proven unlink rechecks authority, then removes the name only while it still holds
            # the observed file at the observed version, size included, with no companion beside it.
            # Windows refuses the unlink while another handle holds the file open; the stage then stays
            # for a later attempt, as after a failed proof (`snapshot.retire_held_stage`).
            try:
                empty = self.empty_stage(workspace, pending["workspace_leaf"])
                retired = empty is not None and snapshot._unlink_proven_stage(
                    self.filesystem, workspace, *empty, self.check)
            except (held_fs.HeldFsError, OSError):
                retired = False
            if retired:
                reserved_paths._replace_published_owner_path(self.root, _DESCRIPTOR, relative / empty[0], None)
                self.check(effect=False)
                self.filesystem.flush_directory(workspace).require()
            with closing(self.filesystem.iter_names(workspace)) as names:
                if next(names, None) is not None:
                    return True
            self.check()
            # A name created after the listing makes the removal fail, and the workspace stays.
            if self.filesystem.unlink_directory(workspace).error is not None:
                return True
        self.record(pending["workspace_leaf"], None)
        self.flush(after_name_change=True)
        return False

    def empty_stage(self, workspace, workspace_leaf):
        """``(leaf, identity, version)`` of the held ``workspace``'s only entry when ``_empty_stage`` holds for it, else None."""
        with closing(self.filesystem.iter_names(workspace)) as names:
            leaf, other = next(names, None), next(names, None)
        if leaf is None or other is not None:
            return None
        found = self.filesystem.file(workspace, leaf)
        if found.error is not None:
            return None
        # Closed before any unlink: Windows finishes a deletion only when the last handle closes.
        with found.require() as file:
            # The version comes first, so a write after it makes the unlink's proof fail.
            identity, version = file.identity, file.version()
            if not _empty_stage(workspace_leaf, leaf, regular=identity.kind == "file", links=identity.link_count,
                                start=lambda: _first_page(file.descriptor)):
                return None
        return leaf, identity, version

    def retire_proven_stage(self, workspace, intent):
        """Unlink ``intent``'s stage when its content proves that it is the intent's own copy; return whether it did.

        The stage copies the live store's metadata after the intent commits, so it holds the intent's
        token and the store's identities. A new process proves custody by that content, read from a
        private copy of the held file, never by inode. A companion file, other bytes, or a stage that
        does not open as a store stays for the owner.
        """
        leaf = intent["stage_leaf"]
        found = self.filesystem.file(workspace, leaf, access="mutate")
        if found.error is not None:
            return False
        with found.require() as file:
            identity, version = file.identity, file.version()
            if identity.link_count != 1:
                return False
            metadata = None
            with self.outside():
                # Reading many bytes releases the writer, as hashing does.
                try:
                    metadata = _private_copy_metadata(
                        self.filesystem, file, version, deadline=self.deadline, cancelled=self.cancelled,
                        check=self._progress,
                    )
                except (sqlite3.DatabaseError, connection.CollectionStoreError, held_fs.HeldFsError, OSError):
                    pass
            try:
                copied = json.loads(metadata.get(_PENDING) or "null") if metadata is not None else None
            except ValueError:
                return False
            if not (isinstance(copied, dict) and copied.get("token") == intent["token"]
                    and metadata.get(schema.META_STORE_ID) == intent.get("store_id")
                    and metadata.get(schema.META_INSTANCE_ID) == intent.get("instance_id")):
                return False
        # Windows finishes a deletion when the last handle closes, so the proving handle is closed first.
        # The name must still hold that unchanged file, whose version carries its change time, with no
        # SQLite companion beside it.
        return snapshot._unlink_proven_stage(self.filesystem, workspace, leaf, identity, version, self.check)

    def unlink_workspace_file(self, leaf, file, version):
        self.check()
        with self.filesystem.file(self.workspace, leaf, access="identity").require() as named:
            if named.version() != version or file.version() != version:
                raise _Retry("publication file changed before cleanup")
        self.filesystem.unlink(file).require()
        self.forget(leaf, self.workspace)

    def clean_workspace(self, pending):
        if self.workspace is None:
            self.flush()
            return
        with closing(self.filesystem.iter_names(self.workspace)) as names:
            if next(names, None) is not None:
                raise _Retry("publication workspace cleanup is incomplete")
        self.flush()
        self.check()
        self.filesystem.unlink_directory(self.workspace).require()
        self.workspace.close()
        self.workspace = None
        self.record(pending["workspace_leaf"], None)
        self.flush(after_name_change=True)

    def flush_installed(self, expected):
        leaf = connection.STORE_FILENAME
        with self.file(leaf, required=True) as installed:
            if self.digest(installed) != expected:
                with self.file(leaf, required=True) as foreign:
                    self.diverge("installed replica changed", foreign=foreign, leaf=leaf)
            witness = self.verifications[(id(self.parent), leaf)]
            if not witness.fsynced:
                with self.file(leaf, required=True, access="write") as flushable:
                    if flushable.version() != witness.version:
                        raise _Retry("installed replica changed before flush")
                    with self.outside():
                        os.fsync(flushable.descriptor)
                        if flushable.version() != witness.version:
                            raise _Retry("installed replica changed during flush")
                        witness.fsynced = True
            self.check(effect=False)
            self.filesystem.flush_directory(self.parent).require()
            with self.file(leaf, required=True) as current:
                if (
                    not held_fs._same_file_identity(installed.identity, current.identity)
                    or current.version() != witness.version
                ):
                    raise _Retry("installed replica changed during flush")
                self.record(leaf, current.identity)

    def resolve(self, pending, *, finish_staging=None, artifact=None):
        if pending["phase"] == "staging":
            # The stage has no recorded digest. Inode reuse can fool a new process, so
            # only its content proves it, and an older version's rollback journal keeps it.
            self.settle_installed()
            retained = self.retire_staging_workspace(pending)
            self.bookkeeping({_PENDING: None})
            if retained:
                logger.warning(
                    "Retired an interrupted replica staging intent and kept its workspace under _Collections.",
                    extra={"fields": {"workspace_leaf": pending["workspace_leaf"]}},
                )
            return None
        if self.workspace is None:
            self.open_workspace(pending, recovery=True)
        predecessor, _ = self.published()
        aside_leaf = f".exomem-collection-replica-aside-{pending['token']}"
        target_leaf = connection.STORE_FILENAME
        aside = stage = None
        with ExitStack() as readers:
            target = self.file(target_leaf)
            if target is not None:
                readers.enter_context(target)
            if self.workspace is not None:
                if set(self.filesystem.iter_names(self.workspace)) - {
                    aside_leaf,
                    pending["stage_leaf"],
                }:
                    raise _Retry("publication workspace contains unknown entries")
                aside = self.file(aside_leaf, parent=self.workspace)
                if aside is not None:
                    readers.enter_context(aside)
                stage = self.file(pending["stage_leaf"], parent=self.workspace)
                if stage is not None:
                    readers.enter_context(stage)
            target_digest = self.digest(target) if target is not None else None
            if aside is not None and not self.matches_digest(aside, predecessor):
                self.diverge(
                    "unexpected predecessor aside",
                    foreign=aside,
                    leaf=aside_leaf,
                    parent=self.workspace,
                )
            if stage is not None and not self.matches_digest(stage, pending["sha256"]):
                self.diverge(
                    "unexpected publication stage",
                    foreign=stage,
                    leaf=pending["stage_leaf"],
                    parent=self.workspace,
                )
            if target_digest == pending["sha256"]:
                self.flush()
            else:
                if target is not None and target_digest != predecessor:
                    self.diverge("unexpected replica target", foreign=target, leaf=target_leaf)
                if target is not None and aside is not None:
                    self.diverge("publication aside collision")
                if target is None and predecessor is not None and aside is None and not self.sole():
                    self.diverge("published predecessor disappeared")
                if stage is None:
                    if target is None and aside is not None:
                        self.rename(aside, target_leaf)
                        self.record(aside_leaf, None, parent=self.workspace)
                        self.flush_installed(predecessor)
                    readers.close()
                    if finish_staging is not None:
                        finish_staging()
                    self.clean_workspace(pending)
                    self.bookkeeping({_PENDING: None})
                    return None
                if target is not None:
                    self.rename(target, aside_leaf, parent=self.workspace, capture=True)
                    self.record(target_leaf, None)
                    # Hash the actual displaced name: a pre-rename reader can
                    # still refer to the old inode after a sync replacement.
                    with self.file(aside_leaf, required=True, parent=self.workspace) as displaced:
                        if self.digest(displaced) != predecessor:
                            self.diverge(
                                "displaced replica was replaced",
                                foreign=displaced,
                                leaf=aside_leaf,
                                parent=self.workspace,
                            )
                    self.flush(after_name_change=True)
                self.rename(stage, target_leaf)
                self.record(pending["stage_leaf"], None, parent=self.workspace)
                self.flush(after_name_change=True)
        # Windows deletion completes only after every reader and snapshot owner closes.
        if finish_staging is not None:
            finish_staging()
        self.remove(pending["stage_leaf"], pending["sha256"])
        if predecessor is not None:
            self.remove(aside_leaf, predecessor)
        self.clean_workspace(pending)
        # A matching replacement after cleanup still needs its own file flush.
        self.flush_installed(pending["sha256"])
        head = {key: pending[key] for key in self.identity}
        # A business commit can change the live intent while verification runs.
        # Only the installed copy proves which intent a successor will read.
        self.bookkeeping({_DIGEST: pending["sha256"], _PUBLISHED: _json(head),
                          _EPOCH: pending["lease_epoch"], _PENDING: None,
                          _INTENT: _intent_digest({authority.PENDING_CREATE: self.copied_intent(pending, artifact)})})
        return head

    def put_back(self):
        """Undo the first rename of a swap that stopped before its second; returns why it could not, else None.

        The former replica takes its name again, proven by content, and the intent then describes a swap that has
        not begun, which `resolve` settles as any other. No other file is touched.
        """
        pending = self.pending()
        if pending is None or pending["phase"] != "ready":
            return "no publication stopped inside its swap"
        self.open_workspace(pending, recovery=True)
        if self.workspace is None:
            return "the stopped publication's workspace is missing"
        predecessor, _ = self.published()
        leaf = f".exomem-collection-replica-aside-{pending['token']}"
        aside = self.file(leaf, parent=self.workspace)
        if aside is None:
            return "the stopped publication's workspace holds no former replica"
        with aside:
            if predecessor is None or self.digest(aside) != predecessor:
                return "the replica that the stopped publication set aside is not the one that this store published"
            arrived = self.file(connection.STORE_FILENAME)
            if arrived is not None:
                arrived.close()
                return "a replica arrived meanwhile"
            self.rename(aside, connection.STORE_FILENAME)
            self.record(leaf, None, parent=self.workspace)
        self.flush_installed(predecessor)
        return None

    @contextmanager
    def bound(self):
        """Hold the replica directory under this subsystem's reserved-path authority."""
        with (
            reserved_paths._subsystem_authority_scope(_OWNER),
            ExitStack() as coordination,
            held_fs.acquire(self.root).require() as filesystem,
            filesystem.parent(managed_root_rel(), access="flush").require() as kb_parent,
        ):
            if self.steps is None:
                coordination.enter_context(reserved_paths._identity_coordination_scope(
                    self.root, descriptor_ids=(_DESCRIPTOR,)
                ))
            self.filesystem = filesystem
            self.kb_parent = kb_parent
            self.check()
            self.expect(self.relative)
            with filesystem.parent(
                self.relative.as_posix(), create=True, access="mutate"
            ).require() as parent:
                self.parent = parent
                try:
                    self.check()
                    filesystem.flush_directory(kb_parent).require()
                    reserved_paths._replace_published_owner_path(
                        self.root, _DESCRIPTOR, self.relative, parent.identity
                    )
                    yield
                finally:
                    self.close_verifications()
                    if self.workspace is not None:
                        self.workspace.close()
                        self.workspace = None
                    self.parent = self.kb_parent = self.filesystem = None

    def copied_intent(self, pending, artifact):
        """Bind pending-create metadata to the artifact or an isolated held-descriptor copy."""
        leaf = connection.STORE_FILENAME
        with self.file(leaf, required=True) as installed:
            if self.digest(installed) != pending["sha256"]:
                raise _Retry("installed copy changed before reading its intent")
            witness = self.verifications[(id(self.parent), leaf)]
            if artifact is not None:
                if (artifact.file_sha256 != pending["sha256"]
                        or artifact.lease_epoch != pending["lease_epoch"]
                        or any(getattr(artifact, key) != pending[key] for key in self.identity)):
                    raise _Retry("snapshot metadata differs from the ready intent")
                witness.intent_raw = artifact.pending_create_raw
                witness.intent_loaded = True
            if not witness.intent_loaded:
                with self.outside():
                    witness.intent_raw = _read_copied_intent(
                        self.filesystem, witness, digest=pending["sha256"],
                        head={key: pending[key] for key in self.identity}, epoch=pending["lease_epoch"],
                        deadline=self.deadline, cancelled=self.cancelled, progress=self._progress,
                    )
                    witness.intent_loaded = True
            return witness.intent_raw

    def abandon(self, intent, predecessor):
        """Remove an adopted-over tenure's publication workspace: bounded recovery (A4).

        Only that intent's own stage family and an aside holding ``predecessor`` (the old
        tenure's own replica) are removed. Anything else keeps the workspace in place and
        returns why; None means it is gone or never existed.
        """
        if not isinstance(intent.get("token"), str) or not _TOKEN.fullmatch(intent["token"]) or (
                intent.get("workspace_leaf") != f"{WORKSPACE_PREFIX}{intent['token']}"):
            return "the abandoned intent names no owned workspace; nothing was removed"
        if type(intent.get("version")) is not int or intent["version"] != 2:
            return "the abandoned intent has an unknown version; nothing was removed"
        self.workspace_relative = self.relative / intent["workspace_leaf"]
        result = self.filesystem.parent(self.workspace_relative.as_posix(), access="mutate")
        if result.error is not None and result.error.code == "MISSING":
            return None
        self.workspace = result.require()
        recorded = intent.get("workspace_identity")
        if recorded is None or self.workspace.identity.device != self.parent.identity.device:
            return "the abandoned workspace has a different identity; it was kept"
        changed = not held_fs._same_file_identity(self.workspace.identity, held_fs.StableIdentity(**recorded))
        aside = f".exomem-collection-replica-aside-{intent['token']}"
        names = set(self.filesystem.iter_names(self.workspace))
        stage = f"{snapshot._PREFIX}{intent['token']}.sqlite"
        if changed and (intent.get("phase") != "ready" or not names):
            return "the abandoned workspace has a different identity; it was kept"
        if intent.get("phase") == "staging" and names:
            if names != {stage} or not self.retire_proven_stage(self.workspace, {**intent, "stage_leaf": stage}):
                return "the abandoned stage has no verified content; its workspace was kept"
            self.record(stage, None, parent=self.workspace)
            names = set()
        if names - {stage, aside}:
            return "the abandoned workspace holds unknown entries; it was kept"
        with ExitStack() as owners:
            verified = {}
            for leaf in sorted(names):
                file = owners.enter_context(self.file(
                    leaf, required=True, parent=self.workspace, access="read" if changed else "mutate",
                    preserve_ambiguous=changed,
                ))
                version = file.version()
                expected = predecessor if leaf == aside else intent.get("sha256")
                if not self.matches_digest(file, expected):
                    return "the abandoned workspace holds unverified replica bytes; it was kept"
                verified[leaf] = (file, version)
            if changed:
                return "the abandoned workspace has a different identity and was kept. Its files match the recorded digests."
            for leaf, (file, version) in verified.items():
                self.unlink_workspace_file(leaf, file, version)
                file.close()
                self.record(leaf, None, parent=self.workspace)
        self.flush()
        self.check()
        self.filesystem.unlink_directory(self.workspace).require()
        self.workspace.close()
        self.workspace = None
        self.record(intent["workspace_leaf"], None)
        self.flush()
        return None

    def carries_metadata(self):
        """Whether the installed replica holds the current pending intent and lease epoch.

        An intent (an export's above all) can change without a commit, so a published head
        alone does not prove that a host adopting the replica reads it.
        """
        metadata = _metadata(self.writer)
        if _published_metadata_current(metadata):
            return True
        if (metadata.get(authority.PENDING_CREATE) is not None
                or metadata.get(_EPOCH) != metadata.get(schema.META_LEASE_EPOCH)
                or metadata.get(_PUBLISHED) is None
                or json.loads(metadata[_PUBLISHED]) != _head(metadata)):
            return False
        marker = authority.read_marker(self.root)
        if marker is None:
            return False
        pending = {**_head(metadata), "sha256": metadata[_DIGEST], "lease_epoch": metadata.get(_EPOCH)}
        copied_raw = self.copied_intent(pending, None)
        # Exclusion was released for verification; a new intent or commit must not borrow the old proof.
        current = _metadata(self.writer)
        if (current.get(authority.PENDING_CREATE) != metadata.get(authority.PENDING_CREATE)
                or _head(current) != _head(metadata) or authority.read_marker(self.root) != marker):
            raise _Retry("live intent, head or marker changed during verification")
        return _published_metadata_current(current, copied_raw=copied_raw, raw_marker=marker)

    def run(self, stage_new, *, force=False):
        """Orderly publication: settle, then copy and swap the head known at entry, all under the boundary.

        It copies at a published head too when the intent or lease epoch changed since that copy.
        """
        self.check()
        requested = _head(_metadata(self.writer))
        with self.bound():
            if stage_new:
                self.held_unchanged()
            digest, head = self.settle()
            if (not force and head == requested and self.carries_metadata()) or not stage_new:
                return self.current(digest, head)
            while force or head is None or head["commit_seq"] < requested["commit_seq"] or not self.carries_metadata():
                pending = self.begin()
                with ExitStack() as staging:
                    artifact = staging.enter_context(snapshot.staged_collection_snapshot(
                        self.root,
                        directory=self.root / self.workspace_relative,
                        deadline=self.deadline,
                        cancelled=self._staging_cancelled,
                        scratch_token=pending["token"],
                        cleanup=False,
                        workspace_identity=held_fs.StableIdentity(**pending["workspace_identity"]),
                        claimed=lambda token=pending["token"]: self.claimed == token,
                        lease=self.check,
                    ))
                    head = self.install(pending, artifact, staging.close)
                    force = head is None
            return PublicationResult("published", head["commit_seq"], head["head_hash"])

    def prepare(self, *, stage_new):
        """Concurrent publication, first boundary step: settle and record the staging intent.

        Returns the recorded intent, or the outcome when nothing needs copying.
        """
        self.check()
        if not self.enter_identity_step(required=stage_new):
            with state_paths.resolution_scope():
                head = self.verify_installed_without_name_changes()
            if head is None:
                raise _Retry("replica publication waits for the identity inventory")
            # The installed bytes are the recorded publication, so the watch needs no repeat while the scan runs.
            return PublicationResult("published", head["commit_seq"], head["head_hash"])
        requested = _head(_metadata(self.writer))
        with self.bound():
            if stage_new:
                self.held_unchanged()
            digest, head = self.settle()
            if not stage_new or (head == requested and self.carries_metadata()):
                return self.current(digest, head)
            return self.begin()

    def verify_installed_without_name_changes(self):
        """Fence a changed replica while the identity scan excludes vault name changes.

        Returns the published head when the installed bytes are that publication, else None.
        """
        expected, published_head = self.published()
        pending = self.pending()
        leaf = connection.STORE_FILENAME
        with (
            held_fs.acquire(self.root).require() as filesystem,
            filesystem.parent(managed_root_rel()).require() as kb_parent,
        ):
            self.filesystem, self.kb_parent = filesystem, kb_parent
            try:
                parent = self.verified_child_directory(self.relative, kb_parent)
                if parent is None:
                    if expected is not None and not self.sole():
                        self.diverge("published replica disappeared")
                    return None
                with parent:
                    self.parent = parent
                    installed = self.file(leaf, access="read")
                    if installed is None:
                        if (expected is not None and not self.sole()
                                and not self.displaced_predecessor_matches(pending, expected)):
                            self.diverge("published replica disappeared")
                        return None
                    with installed:
                        digest = self.digest(installed, advance_identity=False)
                        if digest not in installed_digests(expected, pending):
                            if digest == _metadata(self.writer).get(schema.META_ADOPTED_FOREIGN_REPLICA):
                                # Owner adopt-local previewed these bytes; settlement keeps them once the gate is free.
                                return None
                            if self.earlier_output():
                                return None
                            reason = "unexpected replica target"
                            self.bookkeeping({schema.META_REPLICA_DIVERGENCE: _json({
                                "reason": reason, "source_leaf": self.leaf_relative(leaf).as_posix(),
                                "sha256": digest,
                            })})
                            raise _Diverged(reason)
                        return published_head if digest == expected else None
            finally:
                self.close_verifications()
                self.filesystem = self.kb_parent = self.parent = None

    def verified_child_directory(self, relative, parent):
        result = self.filesystem.parent(relative.as_posix())
        if result.error is not None and result.error.code == "MISSING":
            # A rooted walk can sample a different tree. Confirm absence in the held parent.
            probe = self.filesystem.file(parent, relative.name, access="identity")
            if probe.ok:
                probe.require().close()
            if probe.error is not None and probe.error.code == "MISSING":
                return None
            raise _Retry("replica directory changed during verification")
        child = result.require()
        if child.parent_identity is None or not held_fs._same_file_identity(child.parent_identity, parent.identity):
            child.close()
            raise _Retry("replica directory belongs to a different managed tree")
        return child

    def displaced_predecessor_matches(self, pending, expected):
        """During a ready swap the predecessor may occupy the operation's aside.

        Its bytes prove it, not the directory's inode, which a restore replaces."""
        if pending is None or pending["phase"] != "ready":
            return False
        relative = self.relative / pending["workspace_leaf"]
        workspace = self.verified_child_directory(relative, self.parent)
        if workspace is None:
            return False
        with workspace:
            self.workspace = workspace
            try:
                aside = self.file(f".exomem-collection-replica-aside-{pending['token']}",
                                  parent=workspace, access="read")
                if aside is None:
                    return False
                with aside:
                    matches = self.digest(aside, advance_identity=False) == expected
                leaf = self.file(connection.STORE_FILENAME, access="identity")
                if leaf is not None:
                    leaf.close()
                    raise _Retry("replica appeared during displaced predecessor verification")
                return matches
            finally:
                self.workspace = None

    def swap(self, pending, artifact, finish_staging):
        """Concurrent publication, second boundary step: verify the copy and swap it in.

        The intent must be the one ``prepare`` recorded and its workspace unchanged; the
        copied head must still be in this store's chain, and the installed replica must
        still be the one this store last published (check-then-swap, A4).
        """
        self.check()
        if self.pending_raw is None or json.loads(self.pending_raw) != pending:
            raise _Retry("publication intent changed")
        with self.bound():
            self.open_workspace(pending)
            if self.workspace is None:
                raise _Retry("publication workspace disappeared")
            head = self.install(pending, artifact, finish_staging)
            if head is None:
                return PublicationResult("retry_pending", reason="publication stage disappeared")
            return PublicationResult("published", head["commit_seq"], head["head_hash"])

    def settle(self):
        """Resolve leftover intent and check the installed replica; returns the published digest and head."""
        pending = self.pending()
        if pending is not None:
            self.resolve(pending)
        return self.settle_installed()

    def settle_installed(self):
        digest, head = self.published()
        current = self.file(connection.STORE_FILENAME)
        if current is not None:
            with current:
                found = self.digest(current)
                adopted = self.metadata.get(schema.META_ADOPTED_FOREIGN_REPLICA)
                if found != digest and found == adopted:
                    # Owner adopt-local previewed exactly these bytes: keep them as
                    # evidence and publish over the freed name.
                    self.preserve(current, connection.STORE_FILENAME, None,
                                  self.aside(current, connection.STORE_FILENAME, None))
                    self.bookkeeping({schema.META_ADOPTED_FOREIGN_REPLICA: None})
                elif found != digest and self.earlier_output():
                    self.preserve(current, connection.STORE_FILENAME, None,
                                  self.aside(current, connection.STORE_FILENAME, None))
                    return self.forget_published()
                elif found != digest:
                    self.diverge(
                        "unexpected replica target",
                        foreign=current,
                        leaf=connection.STORE_FILENAME,
                    )
        elif digest is not None:
            if self.sole():
                return self.forget_published()
            self.diverge("published replica disappeared")
        return digest, head

    def sole(self):
        """Whether the replica is only this store's output, which it writes again when it is gone."""
        from .. import embedded_lease

        return embedded_lease.sole_store(self.root)

    def earlier_output(self):
        """Whether the installed replica is a damaged or an older one of this store, as a backup or a sync tool leaves.

        One with commits that this store does not have is newer: a backup put an older store back. Another root that
        holds the vault's claim wrote a later decision into its replica, so that one is no older output either. If it
        is damaged on its way, that root writes it again when the replica of this store arrives there.
        """
        if not self.sole():
            return False
        from ..vault_store import marker

        found, here = marker.read_replica(self.root), marker.order(self.metadata)
        if found.state == marker.UNREADABLE:
            return True
        lineage = {entry["instance_id"] for entry in json.loads(self.metadata[schema.META_LINEAGE])}
        if not (found.readable and found.store_id == self.identity["store_id"] and found.instance_id in lineage
                and found.order.known and here.known
                and (found.order.n < here.n or found.order.decision == here.decision)):
            return False
        try:
            head = read_copy_meta(self.root, (schema.META_COMMIT_SEQ, schema.META_STORE_HEAD_HASH))
        except (sqlite3.Error, OSError):
            return False
        commit_seq = int(head.get(schema.META_COMMIT_SEQ, "0"))
        # Every store begins at commit 0, which has no transaction to compare.
        return commit_seq == 0 or chain.head_relation(
            self.writer.connection, commit_seq, head.get(schema.META_STORE_HEAD_HASH)) in {"same", "ancestor"}

    def forget_published(self):
        """Record that no replica is published, so the next step publishes one as for a new store."""
        self.bookkeeping({_DIGEST: None, _PUBLISHED: None})
        return None, None

    def current(self, digest, head):
        if head is not None:
            self.flush_installed(digest)
        return PublicationResult(
            "published" if head is not None else "retry_pending",
            head["commit_seq"] if head else None,
            head["head_hash"] if head else None,
        )

    def workspace_directories(self):
        """The prefixed directories under the parent, sorted; a file or an alias with the prefix is no workspace."""
        with closing(self.filesystem.iter_names(self.parent)) as names:
            leaves = sorted(name for name in names if name.startswith(WORKSPACE_PREFIX))
        return [leaf for leaf in leaves if self.is_directory(leaf)]

    def is_directory(self, leaf):
        result = self.filesystem.parent((self.relative / leaf).as_posix(), access="read")
        if result.error is None:
            result.require().close()
        return result.error is None

    def keeps_entries(self, leaf):
        """Whether the prefixed directory ``leaf`` keeps a name that the next attempt cannot retire.

        An unreadable one counts as keeping. A lone stage that holds no store (``_empty_stage``)
        does not: the next attempt retires it, as it does an empty folder.
        """
        result = self.filesystem.parent((self.relative / leaf).as_posix(), access="read")
        if result.error is not None:
            return result.error.code != "MISSING"
        with result.require() as workspace:
            try:
                with closing(self.filesystem.iter_names(workspace)) as names:
                    if next(names, None) is None:
                        return False
                return self.empty_stage(workspace, leaf) is None
            except (held_fs.HeldFsError, OSError):
                return True  # one that cannot be read stays, as an unreadable folder does

    def kept_workspaces(self):
        """The workspaces that hold publication: each prefixed directory that keeps a name after the empty ones go.

        An empty directory holds no bytes, so nothing keeps it for the owner; a copy that died before
        it staged anything would otherwise count toward the cap. Nor does a lone empty stage whose
        removal the filesystem refused: it holds no store either, and ``standing_hold`` and doctor
        apply the same test (``keeps_entries``).
        """
        return [leaf for leaf in self.workspace_directories()
                if self.retire_staging_workspace({"workspace_leaf": leaf}) and self.keeps_entries(leaf)]

    def held_unchanged(self):
        """Refuse again without hashing the replica while the recorded hold still describes this directory.

        Settlement would find what the held attempt found: no intent waits, the same entries stay,
        and the installed replica keeps the file version, change time included, that it verified.
        """
        verdict = _recorded_hold(self.metadata.get(_HELD))
        if verdict is None or self.pending_raw is not None or self.workspace_directories() != verdict["names"]:
            return
        # An owner can empty a held entry and keep its folder, and an earlier release recorded lone empty
        # stages as held; the next attempt then removes them.
        if not all(self.keeps_entries(leaf) for leaf in verdict["names"]):
            return
        current, version = self.file(connection.STORE_FILENAME), None
        if current is not None:
            with current:
                version = asdict(current.version())
        if version == verdict.get("replica"):
            raise _Held(_held_reason(verdict["names"]))

    def record_hold(self, kept):
        """Record the entries that hold this attempt and the replica version that settlement verified."""
        witness = self.verifications.get((id(self.parent), connection.STORE_FILENAME))
        replica = None if witness is None else asdict(witness.version)
        recorded = _recorded_hold(self.metadata.get(_HELD))
        if recorded is not None and (recorded["names"], recorded.get("replica")) == (kept, replica):
            return
        since = (recorded["since"] if recorded is not None and recorded["names"] == kept
                 else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        self.bookkeeping({_HELD: _json({"names": kept, "replica": replica, "since": since})})

    def begin(self):
        """Record a staging intent and create its empty private workspace."""
        self.check(effect=False)
        # Settlement resolved any intent under the boundary, so no running copy owns a workspace here.
        kept = self.kept_workspaces()
        if len(kept) >= KEPT_WORKSPACE_CAP:
            self.record_hold(kept)
            raise _Held(_held_reason(kept))
        token = secrets.token_hex(16)
        pending = {
            "version": 2,
            "phase": "staging",
            "token": token,
            "workspace_leaf": f"{WORKSPACE_PREFIX}{token}",
            "workspace_identity": None,
            "stage_leaf": f"{snapshot._PREFIX}{token}.sqlite",
            "store_id": self.identity["store_id"],
            "instance_id": self.identity["instance_id"],
            "lease_epoch": self.epoch,
        }
        self.bookkeeping({_PENDING: _json(pending), _HELD: None})
        self.open_workspace(pending, create=True)
        return pending

    def install(self, pending, artifact, finish_staging):
        """Verify a staged copy against this store and the intent, mark it ready and swap it in."""
        self.check(effect=False)
        copied = {key: getattr(artifact, key) for key in self.identity}
        if any(copied[key] != self.identity[key] for key in ("store_id", "instance_id")):
            raise _Retry("store identity changed")
        self.validate_head(copied)
        if artifact.lease_epoch != self.epoch:
            raise _Retry("snapshot lease epoch changed")
        with self.file(artifact.path.name, required=True, parent=self.workspace) as staged:
            if staged.identity != artifact.file_identity or self.digest(staged) != artifact.file_sha256:
                self.diverge(
                    "verified snapshot changed",
                    foreign=staged,
                    leaf=artifact.path.name,
                    parent=self.workspace,
                )
            self.record(artifact.path.name, staged.identity, parent=self.workspace)
        self.flush()
        if self.copy_ended is not None and self.copy_ended():
            raise _Stopped("the copy was ended before its swap")
        pending.update(phase="ready", sha256=artifact.file_sha256, **copied)
        ready = _json(pending)
        try:
            self.bookkeeping({_PENDING: ready})
        finally:
            # A committed ready intent owns the stage, even when a later read fails.
            if self.pending_raw == ready:
                self.claimed = pending["token"]
        return self.resolve(pending, finish_staging=finish_staging, artifact=artifact)

    def _staging_cancelled(self):
        self.check()
        return False


@call_spans.timed("collection_store.replica_publish")
def publish_replica(
    vault_root: Path,
    writer: connection.WriterConnection,
    *,
    authority_check: Callable[[], bool],
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
    force: bool = False,
) -> PublicationResult:
    """Resolve pending work, then flush the committed head known at entry.

    This is deliberately not wired to a public or service adapter. The caller
    supplies mode/adoption/fence authority, holds the mutation boundary and
    guarantees exclusive custody of the operation workspace for the entire call.
    ``authority_check`` must validate the fencing token with the lease coordinator:
    it is the only coordinator check before each name change and commit (A3).
    Every sync client must exclude that subtree from incoming and outgoing sync;
    a random name, permissions or the lease alone cannot establish custody.
    Disposable isolated callers supply their own custody. No replica is ever
    opened by SQLite for writing; this foundation proves no live sync configuration.
    The vault's ordinary managed root directory must already exist.
    """
    return _run(vault_root, writer, authority_check, deadline, cancelled, stage_new=True, force=force)


@call_spans.timed("collection_store.replica_recover")
def recover_replica(
    vault_root: Path,
    writer: connection.WriterConnection,
    *,
    authority_check: Callable[[], bool],
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
) -> PublicationResult:
    """Resolve only existing intent, returning its actual published head."""
    return _run(vault_root, writer, authority_check, deadline, cancelled, stage_new=False)


def discard_abandoned_publication(
    vault_root: Path,
    writer: connection.WriterConnection,
    intent: str,
    *,
    predecessor: str | None,
    authority_check: Callable[[], bool],
    deadline: float,
) -> str | None:
    """Remove the workspace of a publication intent that adopt-local dropped.

    Same authority and custody contract as ``publish_replica``. Returns None when the
    workspace is gone, or why it was kept: unknown entries, foreign bytes or an
    unresolved filesystem state each keep it rather than guess.
    """
    publisher = _publisher(vault_root, writer, authority_check, deadline, None)
    try:
        with _alone(publisher.root, deadline), publisher.bound():
            return publisher.abandon(json.loads(intent), predecessor)
    except (_Diverged, _Retry, TimeoutError, held_fs.HeldFsError, OSError, ValueError, TypeError,
            AttributeError) as error:
        return f"the abandoned workspace was kept: {error}"


def put_back_former(
    vault_root: Path, writer: connection.WriterConnection, *, authority_check: Callable[[], bool], deadline: float,
) -> str | None:
    """Give the former replica its name back when this store's publication stopped between its two renames.

    Same authority and custody contract as ``publish_replica``. Returns None when the replica is back, or why not.
    """
    publisher = _publisher(vault_root, writer, authority_check, deadline, None)
    try:
        with _alone(publisher.root, deadline), publisher.bound():
            return publisher.put_back()
    except (_Diverged, _Retry, TimeoutError, held_fs.HeldFsError, OSError) as error:
        return f"the former replica was not put back: {error}"


def _publisher(root, writer, authority_check, deadline, cancelled):
    writer.require_owner_thread()
    if writer.path != connection.store_path(root).resolve():
        raise connection.CollectionStoreError(
            "COLLECTION_STORE_VAULT_MISMATCH", "replica publisher requires this vault's live store"
        )
    if writer._closed:
        raise connection.CollectionStoreError("COLLECTION_STORE_WRITER_CLOSED", "writer is closed")
    if writer.connection.in_transaction:
        raise ValueError("replica publication must run after business commit")
    return _Publisher(root, writer, authority_check, deadline, cancelled)


def publish_replica_concurrently(
    vault_root, *, step, deadline, cancelled=None, copy_ended=None, lease=None, patience=5.0, stage_new=True,
    swap_retry=None,
) -> PublicationResult:
    """Coalesced publication (A9) with witnessed, optimistic boundary steps.

    ``step(patience, cancelled)`` is the caller's context manager for one brief
    boundary step: within ``patience`` seconds it holds the boundary, rechecks lease and
    custody, and yields this vault's writer with its authority check, which must
    validate the fencing token with the lease coordinator (A3). Copying,
    byte verification and file fsync run outside canonical and identity exclusion.
    Each resumed step compares metadata, name topology and exact held versions
    before effects. A changed observation leaves the v2 intent for recovery.

    ``cancelled`` stops the publication between any two steps. ``copy_ended`` ends only the copy: once the intent is
    ready, this signal no longer stops the swap. An attempt that ends inside it is for the caller to take up again.

    With stage_new disabled, settle the recorded replica and verify filenames without building another copy.
    ``lease`` asks the coordinator and raises once the lease is lost; an unclaimed stage is retired only after it passes.
    ``swap_retry`` is ``(first, longest)``: once the copy is finished, a step refused as busy, the swap's
    first or one that resumes it after a hash or fsync, is tried again with the copy kept, until the
    deadline or a stop. It pauses ``longest`` seconds after a step that held the gate, else ``first``
    seconds, doubling up to ``longest``. None tries each step once.

    The result can carry a head older than the live one: the next window or orderly
    boundary publishes the newer head. Orderly publication in this process stops the
    copy and runs alone.
    """
    root = Path(vault_root).resolve()
    serial = _serial(root)
    if not serial.lock.acquire(blocking=False):
        return PublicationResult("retry_pending", reason="another replica publication is running", running=True)
    publisher = None
    unwatched = ExitStack()
    try:
        def stop():
            return serial.waiters > 0 or (cancelled is not None and cancelled())

        def end_copy():
            return stop() or (copy_ended is not None and copy_ended())

        unwatched.enter_context(_unwatched(serial, deadline, stop))

        with reserved_paths._subsystem_authority_scope(_OWNER):
            with ExitStack() as steps:
                writer, authority_check = steps.enter_context(step(patience, stop))
                publisher = _publisher(root, writer, authority_check, deadline, stop)
                del writer, authority_check
                publisher.steps, publisher.step, publisher.patience = steps, step, patience
                publisher.copy_ended = copy_ended
                pending = _outcome(None, lambda: publisher.prepare(stage_new=stage_new),
                                   metadata=lambda: publisher.metadata)
                publisher.writer = publisher.authority_check = None
                if isinstance(pending, PublicationResult):
                    return pending

            with ExitStack() as staging:
                artifact = staging.enter_context(snapshot.staged_collection_snapshot(
                    root,
                    directory=replica_path(root).parent / pending["workspace_leaf"],
                    deadline=deadline,
                    cancelled=end_copy,
                    scratch_token=pending["token"],
                    cleanup=False,
                    workspace_identity=held_fs.StableIdentity(**pending["workspace_identity"]),
                    claimed=lambda: publisher.claimed == pending["token"],
                    lease=lease,
                ))
                with ExitStack() as steps:
                    publisher.steps, publisher.swap_retry = steps, swap_retry
                    publisher.enter_step()
                    return _outcome(None, lambda: publisher.swap(pending, artifact, staging.close),
                                    metadata=lambda: publisher.metadata)
    except connection.CollectionStoreError as error:
        # Before publisher construction, no publication effect occurred; preserve the caller's busy retry.
        if error.code == "COLLECTION_STORE_BUSY" and publisher is None:
            raise
        if error.code not in {"COLLECTION_STORE_BUSY", "COLLECTION_STORE_LEASE_REQUIRED",
                              "COLLECTION_STORE_CUSTODY_UNVERIFIED", "COLLECTION_SNAPSHOT_CANCELLED"}:
            raise
        return PublicationResult("retry_pending", reason=error.code, stopped=_stopped(error))
    except (_Retry, TimeoutError, held_fs.HeldFsError, OSError, sqlite3.OperationalError) as error:
        return PublicationResult("retry_pending", reason=_reason(error), stopped=_stopped(error))
    except OpError as error:
        # Either step's authority check: the lease manager fenced this token or could not
        # reach the coordinator. The copy is abandoned like a lost lease; the next window retries.
        return PublicationResult("retry_pending", reason=str(error))
    finally:
        if publisher is not None:
            publisher.writer = publisher.authority_check = None
        unwatched.close()
        serial.lock.release()


class _Serial:
    """One vault's replica work in this process: a concurrent copy yields to orderly publication."""

    def __init__(self):
        self.lock = threading.Lock()
        self.waiters = 0
        #: Held by a publication for its whole run, and by the replica watch while it hashes the replica.
        self.watch_gate = threading.Lock()


_SERIAL_GUARD = threading.Lock()
_SERIALS = weakref.WeakValueDictionary()


def _serial(root):
    with _SERIAL_GUARD:
        serial = _SERIALS.get(root)
        if serial is None:
            serial = _SERIALS[root] = _Serial()
        return serial


def _reason(error):
    """The error's text, with the system error number of a held refusal's cause when it has one.

    A refusal's text names no path; the number tells a sharing violation from a denied access.
    """
    cause = getattr(error, "cause", None) if isinstance(error, held_fs.HeldFsError) else None
    code = getattr(cause, "winerror", None) or getattr(cause, "errno", None)
    return f"{error} (system error {code})" if code else str(error)


@contextmanager
def _alone(root, deadline):
    """Run orderly replica work alone: this process's concurrent copy stops first."""
    serial = _serial(Path(root).resolve())
    with _SERIAL_GUARD:
        serial.waiters += 1
    try:
        acquired = serial.lock.acquire(timeout=max(0.0, deadline - time.monotonic()))
    finally:
        with _SERIAL_GUARD:
            serial.waiters -= 1
    if not acquired:
        raise _Retry("a concurrent replica copy did not stop")
    try:
        with _unwatched(serial, deadline):
            yield
    finally:
        serial.lock.release()


#: How often a publication waiting out the watch's hash checks its deadline and its stop.
_GATE_POLL_SECONDS = 0.05


@contextmanager
def _unwatched(serial, deadline, stopped=None):
    """Keep the replica watch's hash out of one publication, waiting out a hash already running.

    On Windows the hash's open has no share-delete, so a publication's delete-access open of the
    replica is refused while it runs. The publication waits instead of skipping its window: the
    watch takes this gate without blocking, so it never makes a publication give up. The wait ends
    at the deadline or when ``stopped`` says so, such as an orderly publication waiting.
    """
    while not serial.watch_gate.acquire(
            timeout=min(_GATE_POLL_SECONDS, max(0.0, deadline - time.monotonic()))):
        # Both end the attempt as a stop, which a later copy finishes, as a stop between steps does.
        if time.monotonic() >= deadline:
            raise _Stopped("publication deadline elapsed")
        if stopped is not None and stopped():
            raise _Stopped("publication was cancelled")
    try:
        yield
    finally:
        serial.watch_gate.release()


@contextmanager
def watch_turn(root):
    """Yield whether the replica watch may hash ``root``'s replica now, holding the gate if so.

    True holds the gate that every publication of this vault holds for its run; False means one
    is running. The gate's owner stays referenced here while it is held: ``_SERIALS`` keeps an
    owner only while someone references it, and a freed owner gives the next publication a new gate.
    """
    serial = _serial(Path(root).resolve())
    if not serial.watch_gate.acquire(blocking=False):
        yield False
        return
    try:
        yield True
    finally:
        serial.watch_gate.release()


def _run(root, writer, authority_check, deadline, cancelled, *, stage_new, force=False):
    publisher = _publisher(root, writer, authority_check, deadline, cancelled)

    def attempt():
        # The caller holds the boundary, so placement is resolved once for the whole run.
        with _alone(publisher.root, deadline), state_paths.resolution_scope():
            return publisher.run(stage_new, force=force)

    return _outcome(writer, attempt)


def _outcome(writer, attempt, *, metadata=None):
    """Run one publication attempt and map its failure to an honest outcome."""
    try:
        return attempt()
    except _Held as error:
        return PublicationResult("held", reason=str(error))
    except _Diverged as error:
        return PublicationResult("diverged", reason=str(error))
    except connection.CollectionStoreError as error:
        if error.code == "COLLECTION_STORE_DIVERGED":
            return PublicationResult("diverged", reason=error.code)
        if error.code not in {"COLLECTION_STORE_LEASE_REQUIRED", "COLLECTION_SNAPSHOT_CANCELLED"}:
            raise
        if schema.META_REPLICA_DIVERGENCE in (metadata() if metadata else _metadata(writer)):
            return PublicationResult(
                "diverged", reason=f"foreign preservation pending: {error.code}"
            )
        return PublicationResult("retry_pending", reason=error.code, stopped=_stopped(error))
    except (_Retry, TimeoutError, held_fs.HeldFsError, OSError, sqlite3.OperationalError, OpError) as error:
        if isinstance(error, OpError) and error.code != connection.STORE_BUSY:
            raise
        if schema.META_REPLICA_DIVERGENCE in (metadata() if metadata else _metadata(writer)):
            return PublicationResult("diverged", reason=f"foreign preservation pending: {error}")
        return PublicationResult("retry_pending", reason=_reason(error), stopped=_stopped(error))
