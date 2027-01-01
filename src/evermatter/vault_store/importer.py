"""The importer of a store-mode vault (OpenSpec make-vault-store-canonical D5, tasks 4.2 and 4.3).

The store holds each page's exact bytes and the Markdown files are its projection (``projector``).
A person can still change a file outside Evermatter, in an editor, with git or by restoring a backup.
The importer reads those changes from the disk and settles each one for its path:

* A file that holds bytes Evermatter put there is not a change. Whose bytes a file holds is judged by
  hash alone: the projection manifest, the stored page, and the bytes that the audit trail shows
  Evermatter wrote after the manifest. This is the projector's own rule (``Facts.own_hashes``), so
  Evermatter's projections cause no import and no hold.
* Removing the whole managed relationships block queues a projection of the page. The importer
  keeps any authored body edit and reprojects a block-only change without an import.
* A change that the store has not moved past is an audited import. "Not moved past" is one test,
  the ``Expect(revision, projected=True)`` of the commit that adopts the bytes: the manifest
  names the stored revision and bytes, no projection is queued, and nothing is held.
* A change that races an Evermatter change, or lands on a held path, is held with the person's latest
  bytes. One row stands for each path and keeps its first detection time. A person's delete of a
  page is held too, and the hold clears when the file returns with Evermatter's own bytes.
* A binary is disk-canonical: the store records its path, hash and size and holds no bytes, so a
  hold would keep nothing. An outside change, delete or rename of a binary imports as an audited
  record change. A binary is held only when an Evermatter delete of it is queued and the file differs.

The importer never writes, replaces or removes a file. A path that it cannot judge stays as it is.
It reads the disk on the caller's thread and runs each decision on the store thread, one commit
for each path, so a kill between two paths leaves the earlier ones settled and the later ones to
the next sweep, which repeats nothing: every decision is rederived from the hashes. One lock lets
one ``import_paths`` or ``sweep`` run at a time, and the store thread never takes it. The store
thread also looks at each file again just before it commits what an earlier read saw, and leaves
a path whose file changed in between to the next event or sweep.
"""

from __future__ import annotations

import enum
import json
import logging
import os
import sqlite3
import stat
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from .. import (
    foreground_priority,
    held_fs,
    lexstore,
    media_capacity,
    memory_refs,
    privacy_log,
    private_state,
    recall_policy,
    sidecar_store,
    state_paths,
    unit_references,
    vault,
)
from ..cli_ops import OpError
from ..collection_store import edit_back
from ..collection_store import ownership as collection_ownership
from ..collection_store.connection import STORE_BUSY
from ..media_store import DEFER, SUPPRESS
from . import media, name_advice, ownership, projector, read, relationship_files, removal, write
from .projector import HELD_DELETE, HELD_EDIT, Facts, OnDisk, Runner

if TYPE_CHECKING:
    from ..collection_store.writer import CollectionWriter

log = logging.getLogger(__name__)

_Item = TypeVar("_Item")

#: What ``ImportReport.unjudged`` says of a file that changed between a read and its commit.
CHANGED_WHILE_READ = "the file changed after it was read"

#: What ``ImportReport.unjudged`` says of a missing binary when the media store cannot say whether
#: it evicted it: the record stays until a later sweep can tell.
MEDIA_STORE_UNREADABLE = "the media store could not say whether this original was evicted"

#: What ``ImportReport.unjudged`` says of a path whose commit met a busy vault boundary: ordinary
#: contention, which the next event or sweep settles.
BOUNDARY_BUSY = "the vault boundary was busy; the next event or sweep settles it"
#: What ``ImportReport.unjudged`` says of a page that the commit cannot turn into rows.
UNSTORABLE = "the page holds a value that cannot be stored"
RENAME_PENDING = "the exact outside rename is waiting for revalidation"

#: How often a periodic sweep hashes every owned file, whatever its version shows: an edit that keeps
#: identity, size, modification time and change time is settled within this time.
FULL_HASH_SECONDS = 86_400.0

#: Paths settled by one store-thread job. A job holds the store thread, so a large change (a git
#: pull) is cut into jobs that let a governed write run between them; each path is its own commit.
APPLY_BATCH = 32
_RENAME_STORE = "outside-renames"
_RENAME_DATABASE = "pending.sqlite"
_RENAME_COLUMNS = "id, source, destination, revision, sha256, version"

#: The hash of the bytes that each unowned file's rows were derived from: its lexical row's, or, for
#: a page that recall policy keeps out of the lexical rows (a raw Records item), its identity row's.
_RECORDED_HASHES = (
    "SELECT path, content_hash FROM {pages} WHERE content_hash IS NOT NULL "
    "UNION ALL SELECT path, source_hash FROM identities "
    "WHERE path NOT IN (SELECT path FROM {pages} WHERE content_hash IS NOT NULL)"
)
#: ``_RECORDED_HASHES`` for one path: one row, whose value is None when no row describes the file.
_RECORDED_HASH = (
    "SELECT COALESCE((SELECT content_hash FROM {pages} WHERE path = ?1), "
    "(SELECT source_hash FROM identities WHERE path = ?1))"
)


class Verdict(enum.Enum):
    """What one path's disk state means for the store: the closed set that ``judge`` returns."""

    #: Nothing to settle: the file holds bytes of Evermatter's, or the store expects it missing.
    OWN = enum.auto()
    #: The file holds the stored page without its managed relationships block.
    REPROJECT = enum.auto()
    #: A person's bytes are at the path: import them, or hold them.
    ADOPT = enum.auto()
    #: A projected file is missing and Evermatter did not remove it: a person deleted it.
    GONE = enum.auto()
    #: A hold whose file has Evermatter's own bytes: nothing is left to review.
    CLEAR = enum.auto()


class _RenameOutcome(enum.Enum):
    """How one rename commit ended: committed, refused by the store, or left for settled bytes."""

    COMMITTED = enum.auto()
    REFUSED = enum.auto()
    UNSETTLED = enum.auto()


def judge(facts: Facts, disk: OnDisk | None) -> Verdict:
    """Whether the file at a path is a person's change, from the store's facts and one disk read.

    A held page is already settled for a person: bytes that the hold already keeps are nothing new,
    a later change replaces the held bytes, and a later delete leaves the held row as it is. A hold
    of a delete is the exception that clears, because the file is back and nothing was lost. A
    binary's hold keeps no bytes, so it settles nothing. A hold of an edit clears too when the bytes
    that it keeps are the ones that Evermatter recorded as its own file.
    """
    if (
        disk is not None and facts.held_kind == HELD_EDIT and facts.manifest is not None
        and disk.sha256 == facts.held_sha256 == facts.manifest.sha256
    ):
        return Verdict.CLEAR
    if ownership.relation_source(facts.path) is not None:
        if disk is None:
            if facts.intent is not None and facts.intent.operation == "delete":
                return Verdict.OWN
            return Verdict.GONE if facts.manifest is not None and not facts.held else Verdict.OWN
        recorded = None if facts.manifest is None else facts.manifest.sha256
        if disk.sha256 == recorded:
            return Verdict.CLEAR if facts.held_kind == HELD_DELETE else Verdict.OWN
        return Verdict.OWN if disk.sha256 == facts.held_sha256 else Verdict.ADOPT
    page = ownership.classify(facts.path) is ownership.Ownership.PAGE
    if not page and facts.moves_away and not facts.held:
        # The file at a queued binary move's source is the projector's to move: the writer renames
        # it after the commit, so a sweep between the two must not record it here again. The
        # projector moves only the bytes that the move recorded and drops the intent otherwise,
        # and the next sweep judges the file then. A missing file at the move's new path is OWN
        # below, for the same reason, because its intent is queued.
        return Verdict.OWN
    if disk is None:
        # A removal that Evermatter queued or made, whose manifest write a kill lost, is not an outside
        # delete: ``removed`` is the audit trail's own word for it. A page that the store dropped
        # is the same, and a path that was never projected has no file to lose.
        if (facts.held and page) or facts.removed or facts.stored_sha256 is None:
            return Verdict.OWN
        return Verdict.GONE if _was_projected(facts) else Verdict.OWN
    if facts.held_kind == HELD_DELETE and disk.sha256 in facts.own_hashes:
        return Verdict.CLEAR
    if page and _orphaned_manifest(facts):
        return Verdict.ADOPT
    if (
        disk.sha256 == facts.stored_sha256 and facts.intent is None and not facts.held
        and _had_managed_block(facts)
    ):
        return Verdict.REPROJECT
    if disk.sha256 in facts.own_hashes or disk.sha256 in (facts.stored_sha256, facts.held_sha256):
        return Verdict.OWN
    return Verdict.ADOPT


def _had_managed_block(facts: Facts) -> bool:
    page, manifest = facts.page, facts.manifest
    return (
        page is not None and manifest is not None and page.revision == manifest.revision
        and page.sha256 != manifest.sha256
    )


def _orphaned_manifest(facts: Facts) -> bool:
    """Whether a manifest row outlives the page that it describes, with nothing of Evermatter's pending.

    An Evermatter delete or move keeps the manifest row of its old path beside a queued intent until the
    projector removes the file. A row with no page, intent, hold or audited removal is what a page
    that the store lost leaves, so its file is a new page to adopt, whatever bytes the row records.
    """
    return (
        facts.manifest is not None
        and facts.page is None
        and facts.intent is None
        and not (facts.moves_away or facts.removed or facts.held)
    )


def _was_projected(facts: Facts) -> bool:
    # A binary's file is never written by the store, so a recorded binary is on disk by definition.
    return facts.manifest is not None or (facts.binary is not None and facts.intent is None)


@dataclass(slots=True)
class ImportReport:
    """What one import or sweep settled, by path; ``unjudged`` names paths it left alone."""

    #: Paths whose bytes or record the store now holds from the disk, a rename's new path included.
    imported: list[str] = field(default_factory=list)
    #: Each renamed path as ``new path -> old path``.
    moved: dict[str, str] = field(default_factory=dict)
    #: Paths held for a person to resolve: a racing edit, a delete, or a file too large to copy.
    held: list[str] = field(default_factory=list)
    #: Binaries whose outside delete the store now records.
    removed: list[str] = field(default_factory=list)
    #: Held deletes that cleared because the file came back with Evermatter's own bytes.
    cleared: list[str] = field(default_factory=list)
    #: Markdown files that the store does not own, whose derived rows were rederived from the file.
    refreshed: list[str] = field(default_factory=list)
    #: Imported or renamed media binaries whose derived media rows the store thread reconciled.
    media_derived: list[str] = field(default_factory=list)
    #: Media binaries whose reconciliation failed, each with its code; the next sweep tries again.
    media_failed: dict[str, str] = field(default_factory=dict)
    #: Media binaries that a sweep's recovery pass attempted because their rows were missing.
    media_attempted: int = 0
    #: Media binaries whose file the media store itself evicted or restored: no outside change.
    managed: list[str] = field(default_factory=list)
    #: Paths that the watcher looks at again. A media read can hold a binary or a page can still be settling.
    deferred: list[str] = field(default_factory=list)
    #: Files of a removed Source that came back: the store takes none of them, and each removal records it.
    returned: list[str] = field(default_factory=list)
    #: Paths whose stored content needed no change or hold.
    unchanged: int = 0
    #: What a sweep's walk of the lexical corpus cost: the Markdown files it reached, and the
    #: seconds it took, which include the walk itself. Zero for an import, which walks nothing.
    corpus_files: int = 0
    corpus_seconds: float = 0.0
    #: A path the importer left alone, with the reason: a refusal of the file system or the store,
    #: or a file that changed after it was read.
    unjudged: dict[str, str] = field(default_factory=dict)

    @property
    def settled(self) -> int:
        return (
            len(self.imported)
            + len(self.moved)
            + len(self.held)
            + len(self.removed)
            + len(self.cleared)
            + len(self.refreshed)
        )


@dataclass(frozen=True, slots=True)
class _Look:
    """One path as the importer judged it: the facts, the disk read, and the verdict."""

    rel: str
    facts: Facts
    disk: OnDisk | None
    verdict: Verdict


@dataclass(frozen=True, slots=True)
class _Rename:
    src: str
    dst: str
    disk: OnDisk
    page: bool
    revision: int
    #: The two names open one file, because the filesystem folds case: the old name is not gone, and
    #: the rename holds while both still open the file that was read.
    in_place: bool = False


@dataclass(frozen=True, slots=True)
class _PendingRename:
    id: int
    src: str
    dst: str
    revision: int
    sha256: str
    version: str


def _version(version: held_fs.FileVersion | None) -> str | None:
    if version is None:
        return None
    return json.dumps(asdict(version), sort_keys=True, separators=(",", ":"))


def _walk_matches(info: os.stat_result, version: held_fs.FileVersion) -> bool:
    # On Windows the walk reports creation time in st_ctime, which survives an in-place edit.
    return vault.STAT_GENERATION_TRUSTED and held_fs.stat_witness(info) == (
        version.identity.device, version.identity.inode, version.size, version.mtime_ns, version.change_time_ns,
    )


def _still_settling(version: held_fs.FileVersion | None) -> bool:
    """Whether the file's bytes may still be moving: the ordinary import path's settle rule."""
    if version is None:
        return False
    latest = max(version.mtime_ns, version.change_time_ns)
    return time.time_ns() - latest < edit_back.SETTLE_SECONDS * 1_000_000_000


class Importer:
    """Settles a store-mode vault's outside changes: ``import_paths`` and ``sweep`` are the job."""

    def __init__(self, vault_root: Path, *, run: Runner | None = None) -> None:
        self._root = Path(vault_root)
        self._run = run or projector.store_thread_runner(
            self._root, operation="vault_store_import"
        )
        # One settle at a time: two that overlap could each commit bytes that the other has since
        # replaced. The store thread never takes this lock, so a settle that waits on it cannot
        # deadlock with the job that it waits for.
        self._exclusive = threading.Lock()
        self._refresh_lock = threading.Lock()
        #: Unowned Markdown paths to refresh, each with the hash of its bytes when it had no row to
        #: compare them with (None otherwise).
        self._refresh: dict[str, str | None] = {}
        #: The hash of each unowned Markdown file whose refresh left it with no row, because recall
        #: policy withholds it. Set only after that refresh committed.
        self._rowless: dict[str, str] = {}
        #: A stable held version and the hash that matched the store. A reliable walk can verify
        #: that version without opening the file. On Windows only an open handle can do so.
        self._hashed: dict[str, tuple[held_fs.FileVersion, str]] = {}
        #: When the last sweep that trusted no kept version began (``time.monotonic``), None before the first.
        self._full_hash_at: float | None = None
        #: Each stored path that the media store keeps as an evicted or pooled original, with the
        #: hashes that the store recorded for it when a sweep found it missing and the media store
        #: answered SUPPRESS. A later sweep that is not full does not settle it again until its
        #: hashes change or a file with one of them arrives.
        self._evicted: dict[str, frozenset[str]] = {}
        self._rename_cursor = 0
        self._name_advice_cursor = ""
        #: Whether the store records a removed Source, as of this pass. Without one, no file is compared with the keys.
        self._removals = False

    @staticmethod
    def takes(rel: str) -> bool:
        """Whether the store owns this path: the importer settles it, not the file-mode watcher."""
        return ownership.classify(rel) is not ownership.Ownership.NONE or ownership.relation_source(rel) is not None

    # -- the two entry points ---------------------------------------------------------------------

    def import_paths(
        self, rels: Iterable[str], moves: Mapping[str, str] | None = None
    ) -> ImportReport:
        """Settle each path that an event named; ``moves`` maps a new path to its old path.

        A move event is a hint that pairs two paths; it never decides alone. A rename is imported as
        a rename only when the old file is gone and the new file holds the old file's exact bytes.
        An event always hashes the file: only a sweep trusts a file's unchanged version.
        """
        report = ImportReport()
        with self._exclusive, self._filesystem() as filesystem:
            self._look_for_removals()
            self._settle(filesystem, sorted(set(rels)), dict(moves or {}), report)
            self._refresh_noted(report)
            self._derive_media(report)
        return report

    def sweep(self, *, on_listing: Callable[..., None] | None = None) -> ImportReport:
        """Hash every file that the store owns and settle what differs from the store's records.

        A file whose walk shows the version that an earlier sweep hashed (identity, size,
        modification and change time) is not opened again: its kept hash stands for its bytes, and is
        still compared with the store's record and held deletes. An unreliable walk opens binaries
        to check their native change time and hashes other files again. An edit that keeps
        every field is caught by the full pass that trusts no kept version, once in
        ``FULL_HASH_SECONDS``. A stored path with no file is judged
        missing only when the walk that looked for it was whole: a folder or file that the walk
        could not read leaves its paths as they are. ``on_listing`` hears of each owned folder's listing
        (``ownership.iter_owned``), which the listing cache compares with what it holds.
        """
        report = ImportReport()
        skipped: list[ownership.Skipped] = []
        began = time.monotonic()
        full = self._full_hash_at is None or began - self._full_hash_at >= FULL_HASH_SECONDS
        with self._exclusive, self._filesystem() as filesystem:
            self._look_for_removals()
            self._retry_renames(filesystem, report)
            known = self._known_hashes()
            settled_holds = self._settled_holds()
            seen: set[str] = set()
            hashed: dict[str, tuple[held_fs.FileVersion, str]] = {}
            differing: list[str] = []
            arrived: set[str] = set()
            owned_files = ownership.iter_owned(
                self._root, on_skip=skipped.append, include_relations=True, on_listing=on_listing
            )
            # Inside a periodic sweep's bulk pass, give way to requests between files (file_watcher).
            for owned in foreground_priority.yielding_in_bulk(owned_files):
                rel = owned.rel
                seen.add(rel)
                kept = None if full else self._hashed.get(rel)
                if kept is None or not _walk_matches(owned.stat, kept[0]):
                    binary = owned.ownership is ownership.Ownership.BINARY
                    hashed_at = time.time_ns()
                    disk = self._observe(filesystem, rel, report, trusted=kept if binary else None)
                    if disk is None:
                        continue
                    sha256, version = disk.sha256, disk.version
                    kept = None
                    if version is not None and (binary or _walk_matches(owned.stat, version)):
                        # The held change time is reliable even when the walk's change time is not.
                        newest = max(version.mtime_ns, version.change_time_ns)
                        if hashed_at - newest > vault.GENERATION_RACY_WINDOW_NS:
                            kept = (version, sha256)
                else:
                    sha256 = kept[1]
                # Such a hold is settled even when the file has the recorded bytes: only the settle can
                # clear it, and tell a person's restore from a file that was never missing.
                if sha256 in known.get(rel, ()) and rel not in settled_holds:
                    report.unchanged += 1
                    if kept is not None:
                        hashed[rel] = kept
                else:
                    differing.append(rel)
                    arrived.add(sha256)
            self._hashed = hashed
            if full:
                self._full_hash_at = began
                self._evicted = {}
            # An evicted original has no file, so without this memo every sweep re-settles it; the
            # removal of a row whose binding vanished while its file stays absent waits for the
            # next full pass. A file that arrived with its bytes may be its rename, which pairs
            # only inside the settle, so that sweep settles it again.
            carried: dict[str, frozenset[str]] = {}
            missing: list[str] = []
            for rel, hashes in known.items():
                if rel in seen:
                    continue
                if self._evicted.get(rel) == hashes and not hashes & arrived:
                    carried[rel] = hashes
                elif not _below_any(rel, skipped):
                    missing.append(rel)
            self._settle(filesystem, sorted({*differing, *missing}), {}, report)
            suppressed = set(report.managed)
            self._evicted = {**carried, **{rel: known[rel] for rel in missing if rel in suppressed}}
            unowned_from = datetime.now(UTC).isoformat(timespec="seconds")
            left_before = set(report.unjudged)
            self._sweep_unowned(filesystem, report)
            self._refresh_noted(report)
            if report.unjudged.keys() <= left_before:
                # A sweep that left an unowned file unjudged leaves the record of the last complete
                # one, which is still the oldest that any unowned row can be.
                self._record_unowned_sweep(unowned_from, report.corpus_files)
            self._compact_name_advice()
            self._derive_media(report)
            report.media_attempted = media.recover(self._root)
        return report

    def _look_for_removals(self) -> None:
        with read.snapshot(self._root) as view:
            self._removals = removal.present(view.connection)

    def _may_have_returned(self, facts: Facts, disk: OnDisk | None) -> bool:
        """Whether a file that the store holds nothing for may be a removed Source's: ``judge`` reads the bytes that
        Evermatter once wrote there as its own, whose removal is the projector's."""
        return self._removals and disk is not None and facts.stored_sha256 is None and facts.intent is None

    @staticmethod
    def _record_returned(
        writer: CollectionWriter, rel: str, sha256: str, body: bytes | None, report: ImportReport
    ) -> None:
        with writer.handle.transaction(collection_free=True) as tx:
            removal.note_returned(tx, removal.file_keys(rel, sha256, body))
        report.returned.append(rel)

    def _compact_name_advice(self) -> None:
        """Remove resolved outside-name advice, at most one bounded batch in a sweep."""
        try:
            with read.snapshot(self._root) as view:
                rows = view.connection.execute(
                    "SELECT key, value FROM store_meta WHERE key LIKE ? AND key > ? ORDER BY key LIMIT 64",
                    (name_advice.KEY_PREFIX + "%", self._name_advice_cursor),
                ).fetchall()
                if len(rows) < 64:
                    rows.extend(
                        row for row in view.connection.execute(
                            "SELECT key, value FROM store_meta WHERE key LIKE ? AND key <= ? ORDER BY key LIMIT ?",
                            (name_advice.KEY_PREFIX + "%", self._name_advice_cursor, 64 - len(rows)),
                        ).fetchall()
                        if row not in rows
                    )
                removals = []
                for key, value in rows:
                    advice = name_advice.decode(value)
                    if advice is not None and not name_advice.still_needed(self._root, view, advice):
                        removals.append(key)
                if rows:
                    self._name_advice_cursor = rows[-1][0]
            if not removals:
                return

            def work(writer: CollectionWriter) -> None:
                write.commit(
                    writer,
                    write.StoreChange(
                        write.Origin.OUTSIDE_EDITOR,
                        "resolved name advice",
                        meta_removals=tuple(removals),
                    ),
                )

            self._run(work)
        except Exception as error:  # noqa: BLE001 - review compaction never fails the person's import sweep
            log.debug("resolved name advice compaction unavailable (%s)", type(error).__name__)

    def _take_refresh(self) -> dict[str, str | None]:
        """The unowned Markdown paths whose derived rows are stale, in order; clears the list."""
        with self._refresh_lock:
            taken, self._refresh = dict(sorted(self._refresh.items())), {}
        return taken

    def _derive_media(self, report: ImportReport) -> None:
        """Derive the media rows of each binary that this settle recorded.

        The sidecar page commits on the store thread. A renamed binary derives under its new path.
        A deleted one keeps its sidecar page, which holds extracted text that a person may have
        edited; file mode keeps it too.
        """
        report.media_derived, report.media_failed = media.derive(
            self._root, (*report.imported, *report.moved)
        )

    # -- reading the disk -------------------------------------------------------------------------

    @contextmanager
    def _filesystem(self) -> Iterator[held_fs.HeldFilesystem]:
        with held_fs.acquire(projector.anchor(self._root)).require() as filesystem:
            yield filesystem

    @staticmethod
    def _observe(
        filesystem: held_fs.HeldFilesystem,
        rel: str,
        report: ImportReport,
        *,
        keep_body: bool = False,
        trusted: tuple[held_fs.FileVersion, str] | None = None,
    ) -> OnDisk | None:
        """The file at ``rel``, or None when it is missing or the file system will not show it.

        A refusal (a symlink, an unreadable folder) is recorded and reads as no change, never as a
        deleted file: ``unjudged`` keeps it visible, and the path is looked at again next time.
        """
        try:
            return projector.observe(filesystem, rel, keep_body=keep_body, trusted=trusted)
        except (held_fs.HeldFsError, OSError) as refusal:
            report.unjudged[rel] = getattr(refusal, "code", type(refusal).__name__)
            return None

    def _known_hashes(self) -> dict[str, frozenset[str]]:
        """The hashes that the store expects a file to hold at each path: manifest, page, binary.

        A manifest row counts beside its page, or beside a queued intent at or from its path or a
        hold: an Evermatter delete or move in flight, whose file the projector settles, so the sweep
        need not read the store's facts for it again. With none of these the row is a page that the
        store lost, which ``judge`` adopts, so the sweep settles the file.
        A decorated page's canonical hash also goes to ``judge`` in case its block needs recovery.
        """
        known: dict[str, set[str]] = defaultdict(set)
        with read.snapshot(self._root) as view:
            for meta in view.pages():
                known[meta.path].add(meta.sha256)
            for path, sha256, canonical_sha256 in view.connection.execute(
                "SELECT m.path, m.sha256, CASE WHEN m.revision = p.revision THEN p.sha256 END "
                "FROM store_manifest AS m LEFT JOIN store_pages AS p ON p.path = m.path "
                "WHERE p.path IS NOT NULL OR m.path LIKE '%' || ? "
                "OR m.path IN (SELECT path FROM store_projection_queue) "
                "OR m.path IN (SELECT from_path FROM store_projection_queue WHERE from_path IS NOT NULL) "
                "OR m.path IN (SELECT path FROM store_held)",
                (relationship_files.RELATIONS_FILE_SUFFIX,),
            ):
                if canonical_sha256 is not None:
                    known[path].discard(canonical_sha256)
                known[path].add(sha256)
            for path, sha256 in view.connection.execute("SELECT path, sha256 FROM store_binaries"):
                known[path].add(sha256)
        return {path: frozenset(hashes) for path, hashes in known.items()}

    def _settled_holds(self) -> frozenset[str]:
        """The holds that a sweep settles although it knows the file's bytes: each held delete, and each
        held edit whose bytes are the ones that Evermatter recorded as its own file."""
        with read.snapshot(self._root) as view:
            rows = view.connection.execute(
                "SELECT h.path FROM store_held h LEFT JOIN store_manifest m ON m.path = h.path "
                "WHERE h.kind = ? OR h.sha256 = m.sha256", (HELD_DELETE,)
            )
            return frozenset(path for (path,) in rows)

    @contextmanager
    def _rename_db(self, *, writable: bool = False) -> Iterator[sqlite3.Connection | None]:
        directory = (private_state.store(self._root, _RENAME_STORE) if writable
                     else state_paths.vault_state_dir(self._root) / _RENAME_STORE)
        path = directory / _RENAME_DATABASE
        try:
            entry = path.lstat()
        except FileNotFoundError:
            if not writable:
                yield None
                return
        else:
            if not stat.S_ISREG(entry.st_mode):
                raise OSError("outside rename state is not a regular file")
        # Existing databases open without creation, but SQLite may need to
        # roll back a hot journal left by a stopped importer.
        target = str(path) if writable else path.absolute().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(target, uri=not writable, timeout=0.25)) as db:
            sidecar_store.overwrite_deleted(db)
            if writable:
                db.execute("PRAGMA synchronous=FULL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, "
                "source TEXT NOT NULL UNIQUE, destination TEXT NOT NULL UNIQUE, "
                "revision INTEGER NOT NULL, sha256 TEXT NOT NULL, version TEXT NOT NULL) STRICT"
            )
            yield db

    def _pending_endpoints(self, rels: list[str]) -> set[str]:
        endpoints = set()
        if not rels:
            return endpoints
        with self._rename_db() as db:
            if db is None:
                return endpoints
            for batch in _chunks(rels, read.KEYS_PER_QUERY // 2):
                marks = ", ".join("?" * len(batch))
                pairs = db.execute(
                    f"SELECT source, destination FROM pending WHERE source IN ({marks}) "
                    f"OR destination IN ({marks})", (*batch, *batch),
                )
                endpoints.update(path for pair in pairs for path in pair)
        return endpoints

    def _remember_rename(self, rename: _Rename) -> _PendingRename | None:
        version = _version(rename.disk.version)
        if version is None:
            return None
        pair = (rename.src, rename.dst, rename.revision, rename.disk.sha256, version)
        with self._rename_db(writable=True) as db:
            assert db is not None
            with db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    f"SELECT {_RENAME_COLUMNS} FROM pending WHERE source IN (?, ?) "
                    "OR destination IN (?, ?)", (rename.src, rename.dst, rename.src, rename.dst),
                ).fetchall()
                if existing:
                    return _PendingRename(*existing[0]) if len(existing) == 1 and existing[0][1:] == pair else None
                row = db.execute(
                    "INSERT INTO pending(source, destination, revision, sha256, version) "
                    "VALUES (?, ?, ?, ?, ?) RETURNING id", pair,
                ).fetchone()
            directory = state_paths.vault_state_dir(self._root) / _RENAME_STORE
            private_state.sync_directory(directory)
            private_state.sync_directory(directory.parent)
        return _PendingRename(row[0], *pair)

    def _retire_rename(self, pending: _PendingRename) -> None:
        with self._rename_db(writable=True) as db:
            assert db is not None
            with db:
                db.execute(
                    f"DELETE FROM pending WHERE ({_RENAME_COLUMNS}) = (?, ?, ?, ?, ?, ?)",
                    (pending.id, pending.src, pending.dst, pending.revision, pending.sha256, pending.version),
                )

    def _refresh_rename_version(self, pending: _PendingRename, version: str) -> _PendingRename | None:
        with self._rename_db(writable=True) as db:
            assert db is not None
            with db:
                saved = db.execute(
                    f"UPDATE pending SET version = ? WHERE ({_RENAME_COLUMNS}) = (?, ?, ?, ?, ?, ?)",
                    (version, pending.id, pending.src, pending.dst, pending.revision, pending.sha256, pending.version),
                ).rowcount
        return replace(pending, version=version) if saved else None

    def _current_renames(self, pending: list[_PendingRename]) -> set[int]:
        # Each of at most APPLY_BATCH pairs probes existing path keys. The
        # write's expectations recheck the projected source under the writer.
        values = ", ".join("(?, ?, ?, ?, ?)" for _ in pending)
        parameters = [value for pair in pending for value in (pair.id, pair.src, pair.dst, pair.revision, pair.sha256)]
        with read.snapshot(self._root) as view:
            return {row[0] for row in view.connection.execute(
                f"WITH pairs(id, src, dst, revision, sha256) AS (VALUES {values}) "
                "SELECT id FROM pairs WHERE EXISTS (SELECT 1 FROM store_pages AS p "
                "JOIN store_manifest AS m ON m.path = p.path "
                "WHERE p.path = pairs.src AND p.revision = pairs.revision AND m.revision = p.revision "
                "AND m.sha256 = pairs.sha256) "
                "AND NOT EXISTS (SELECT 1 FROM store_pages WHERE path = pairs.dst) "
                "AND NOT EXISTS (SELECT 1 FROM store_binaries WHERE path = pairs.dst) "
                "AND NOT EXISTS (SELECT 1 FROM store_manifest WHERE path = pairs.dst) "
                "AND NOT EXISTS (SELECT 1 FROM store_held WHERE path = pairs.dst)",
                parameters,
            )}

    def _retry_renames(self, filesystem: held_fs.HeldFilesystem, report: ImportReport) -> None:
        query = f"SELECT {_RENAME_COLUMNS} FROM pending WHERE id > ? ORDER BY id LIMIT ?"
        with self._rename_db() as db:
            if db is None:
                return
            rows = db.execute(query, (self._rename_cursor, APPLY_BATCH)).fetchall()
            if not rows and self._rename_cursor:
                rows = db.execute(query, (0, APPLY_BATCH)).fetchall()
        self._rename_cursor = rows[-1][0] if rows else 0
        pending = [_PendingRename(*row) for row in rows]
        if not pending:
            return
        current = self._current_renames(pending)
        ready = []
        for pair in pending:
            if pair.id not in current:
                self._retire_rename(pair)
                report.unjudged[pair.src] = report.unjudged[pair.dst] = CHANGED_WHILE_READ
                continue
            try:
                source_present = projector.witness(filesystem, pair.src) is not None
                version = projector.witness(filesystem, pair.dst)
            except (held_fs.HeldFsError, OSError) as error:
                report.unjudged[pair.src] = report.unjudged[pair.dst] = getattr(error, "code", type(error).__name__)
                continue
            if source_present or version is None:
                self._retire_rename(pair)
                report.unjudged[pair.src] = report.unjudged[pair.dst] = CHANGED_WHILE_READ
                continue
            if _version(version) == pair.version:
                # The initial held read hashed this exact file version.
                disk = OnDisk(pair.sha256, version.size, version.mtime_ns, version.identity, None, version=version)
                ready.append((pair, _Rename(pair.src, pair.dst, disk, True, pair.revision)))
                continue

            # An editor can save the same bytes under a new native identity.
            # A stable held read may refresh the proof but still needs admission.
            disk = self._observe(filesystem, pair.dst, report)
            reason = report.unjudged.get(pair.dst, CHANGED_WHILE_READ)
            if disk is None or disk.version is None:
                report.unjudged[pair.src] = report.unjudged[pair.dst] = reason
                continue
            rename = _Rename(pair.src, pair.dst, disk, True, pair.revision)
            if not self._same_files(filesystem, rename):
                report.unjudged[pair.src] = report.unjudged[pair.dst] = CHANGED_WHILE_READ
                continue
            if disk.sha256 != pair.sha256:
                self._retire_rename(pair)
                report.unjudged[pair.src] = report.unjudged[pair.dst] = CHANGED_WHILE_READ
                continue
            saved_version = _version(disk.version)
            assert saved_version is not None
            refreshed = self._refresh_rename_version(pair, saved_version)
            if refreshed is None:
                report.unjudged[pair.src] = report.unjudged[pair.dst] = RENAME_PENDING
                continue
            ready.append((refreshed, rename))

        def settle(writer: CollectionWriter, unit: tuple[_PendingRename, _Rename]) -> None:
            pair, rename = unit
            self._settle_marked_rename(writer, filesystem, rename, report, pending=pair)

        for pair, _rename in self._in_holds(ready, settle):
            report.unjudged[pair.src] = report.unjudged[pair.dst] = BOUNDARY_BUSY

    # -- judging and settling ---------------------------------------------------------------------

    def _settle(
        self,
        filesystem: held_fs.HeldFilesystem,
        rels: list[str],
        moves: dict[str, str],
        report: ImportReport,
    ) -> None:
        looks: dict[str, _Look] = {}
        pending = self._pending_endpoints(rels)
        # A yield sits between chunks, never between a file's read and the read of its facts, which
        # must stay close together.
        for chunk in foreground_priority.yielding_in_bulk(_chunks(rels, APPLY_BATCH)):
            observed: dict[str, OnDisk | None] = {}
            for rel in chunk:
                if rel in pending:
                    report.unjudged.setdefault(rel, RENAME_PENDING)
                if rel in report.unjudged:
                    continue
                if not self.takes(rel):
                    self._judge_unowned(filesystem, rel, report)
                    continue
                disk = self._observe(filesystem, rel, report)
                if rel not in report.unjudged:
                    observed[rel] = disk
            if not observed:
                continue
            batch = projector.observed_facts(self._root, observed)
            for rel, disk in observed.items():
                facts = batch[rel]
                verdict = judge(facts, disk)
                if verdict is Verdict.OWN and not self._may_have_returned(facts, disk):
                    report.unchanged += 1
                else:
                    looks[rel] = _Look(rel, facts, disk, verdict)
        renames = _pair_renames(
            {rel: look for rel, look in looks.items() if ownership.relation_source(rel) is None}, moves,
        )
        renames.extend(self._case_only_renames(filesystem, looks, renames))
        renamed = {path for rename in renames for path in (rename.src, rename.dst)}
        singles = self._without_media_store_changes(
            [rel for rel in looks if rel not in renamed], report
        )
        # A rename that the store refused is two changes, each held to its own path's rule,
        # including the media store's: its source may be an original that the media store evicted.
        refused = self._apply_renames(filesystem, renames, report)
        singles.extend(
            self._without_media_store_changes(
                [rel for rename in refused for rel in (rename.src, rename.dst)], report
            )
        )
        for chunk in foreground_priority.yielding_in_bulk(_chunks(sorted(singles), APPLY_BATCH)):
            units: list[tuple[_Look, OnDisk | None]] = []
            for rel in chunk:
                disk = self._bytes_to_keep(filesystem, looks[rel], report)
                if rel not in report.unjudged:
                    units.append((looks[rel], disk))
            self._apply(filesystem, units, report)

    def _case_only_renames(
        self, filesystem: held_fs.HeldFilesystem, looks: Mapping[str, _Look], paired: list[_Rename]
    ) -> list[_Rename]:
        """The renames that a filesystem which folds case hides from a pairing by gone paths.

        A person's rename of a stored path to another spelling of it leaves no path gone: the old
        name still opens the one file. A new path whose stored twin opens that same file, with the
        bytes that the store holds, is therefore that rename. Where the twin is another file, the new
        path is a page of its own, and the import takes it at the person's path.
        """
        if not vault.vault_casefolds(self._root):
            # Two names of one file there are two hard links, which a rename does not describe.
            return []
        taken = {path for rename in paired for path in (rename.src, rename.dst)}
        created = {
            rel: look
            for rel, look in looks.items()
            if look.verdict is Verdict.ADOPT
            and rel not in taken
            and look.facts.stored_sha256 is None
            and look.facts.manifest is None
            and not look.facts.held
            and look.disk is not None
            and look.disk.version is not None
            and ownership.relation_source(rel) is None
        }
        if not created:
            return []
        with read.snapshot(self._root) as view:
            twins = view.file_twins(created)
        renames = []
        for dst, src in twins.items():
            disk = created[dst].disk
            assert disk is not None and disk.version is not None
            if src in taken or ownership.classify(src) is not ownership.classify(dst):
                continue
            try:
                opened = projector.witness(filesystem, src)
            except (held_fs.HeldFsError, OSError):
                continue
            if opened is None or opened.identity != disk.version.identity:
                continue
            stored = projector.read_facts(self._root, src)
            page = ownership.classify(dst) is ownership.Ownership.PAGE
            recorded = stored.manifest if page else stored.binary
            if recorded is None or stored.stored_sha256 != disk.sha256 or stored.held:
                continue
            taken.update((src, dst))
            renames.append(_Rename(src, dst, disk, page, recorded.revision, in_place=True))
        return renames

    def _without_media_store_changes(self, rels: list[str], report: ImportReport) -> list[str]:
        """The paths that remain once the media store's own eviction and restore are set aside.

        This runs after the renames pair by hash, so a person's rename of an original keeps its
        record. A missing original that the media store holds as evicted keeps its record, as file
        mode keeps it: a person's delete of a stored original reads the same way.
        """
        settled: list[str] = []
        for rel in foreground_priority.yielding_in_bulk(rels):
            if ownership.relation_source(rel) is not None:
                settled.append(rel)
                continue
            answer = media.managed(self._root, rel)
            if answer is None:
                settled.append(rel)
            elif answer == SUPPRESS:
                report.managed.append(rel)
            elif answer == DEFER:
                report.deferred.append(rel)
            else:
                report.unjudged[rel] = MEDIA_STORE_UNREADABLE
        return settled

    def _bytes_to_keep(
        self, filesystem: held_fs.HeldFilesystem, look: _Look, report: ImportReport
    ) -> OnDisk | None:
        """The disk read that a decision commits: a page's changed bytes are read for the commit.

        A binary is recorded by hash and size, and a delete or a clearing needs no bytes, so those
        keep the read that judged them. The bytes of a page come from one read with their hash.
        """
        readable = ownership.classify(look.rel) is ownership.Ownership.PAGE or ownership.relation_source(look.rel) is not None
        # An own file that stays to be settled may be a removed page's, which its text can tell.
        if look.verdict not in (Verdict.ADOPT, Verdict.OWN) or not readable:
            return look.disk
        return self._observe(filesystem, look.rel, report, keep_body=True)

    def _apply_renames(
        self, filesystem: held_fs.HeldFilesystem, renames: list[_Rename], report: ImportReport
    ) -> list[_Rename]:
        """Commit each rename; return the ones that the store refused."""
        refused: list[_Rename] = []
        pages = tuple(write.PageMove(rename.src, rename.dst, on_disk=True) for rename in renames if rename.page)
        marked = {}
        if pages:
            change = write.StoreChange(write.Origin.OUTSIDE_EDITOR, "an outside rename", moves=pages)
            with read.snapshot(self._root) as view:
                marked = write._marked_moves(view.connection, change)

        def settle(writer: CollectionWriter, rename: _Rename) -> None:
            if rename.src in marked:
                self._settle_marked_rename(writer, filesystem, rename, report)
                return
            outcome = self._commit_rename(writer, filesystem, rename)
            if outcome is _RenameOutcome.COMMITTED:
                report.moved[rename.dst] = rename.src
            elif outcome is _RenameOutcome.UNSETTLED:
                report.deferred.extend((rename.src, rename.dst))
            else:
                refused.append(rename)

        for rename in self._in_holds(renames, settle):
            # Neither half was settled; both stay for the next event or sweep, as one rename.
            report.unjudged[rename.src] = report.unjudged[rename.dst] = BOUNDARY_BUSY
        return refused

    def _in_holds(
        self, units: list[_Item], settle: Callable[[CollectionWriter, _Item], None]
    ) -> list[_Item]:
        """Settle each unit on the store thread, as many to one hold of the vault boundary as
        ``projector.HOLD_BUDGET_SECONDS`` allows; return the units that a busy boundary left."""
        left = list(units)
        while left:
            settled = 0

            def work(writer: CollectionWriter, batch: list[_Item] = left) -> None:
                nonlocal settled
                began = time.monotonic()
                for unit in batch:
                    settle(writer, unit)
                    settled += 1
                    if time.monotonic() - began >= projector.HOLD_BUDGET_SECONDS:
                        return

            try:
                self._run(work)
            except projector.BoundaryBusy:
                return left
            left = left[settled:]
        return []

    def _settle_marked_rename(
        self, writer: CollectionWriter, filesystem: held_fs.HeldFilesystem, rename: _Rename, report: ImportReport,
        *, pending: _PendingRename | None = None,
    ) -> None:
        try:
            outcome = self._commit_rename(writer, filesystem, rename, marked=True, pending=pending)
        except OpError as refusal:
            if refusal.code != media_capacity.UPLOAD_SPACE_BUSY:
                raise
            report.unjudged[rename.src] = report.unjudged[rename.dst] = refusal.code
        else:
            if outcome is _RenameOutcome.COMMITTED:
                report.moved[rename.dst] = rename.src
            elif outcome is _RenameOutcome.UNSETTLED:
                report.deferred.extend((rename.src, rename.dst))
            else:
                # These were paired already. Neither path may take the unmarked
                # single-file route after pressure or a conflicting observation.
                report.unjudged[rename.src] = report.unjudged[rename.dst] = CHANGED_WHILE_READ

    def _commit_rename(
        self, writer: CollectionWriter, filesystem: held_fs.HeldFilesystem, rename: _Rename,
        *, marked: bool = False, pending: _PendingRename | None = None,
    ) -> _RenameOutcome:
        if not self._same_files(filesystem, rename):
            return _RenameOutcome.REFUSED
        if rename.page:
            stored = read.page_source(writer.connection, self._root, rename.src)
            advice = name_advice.folder_advice(self._root, rename.dst, replacing=rename.src)
            if stored is not None:
                advice = tuple(dict.fromkeys((
                    *advice, *name_advice.vocabulary_advice(self._root, rename.dst, stored[0])
                )))
            change = write.StoreChange(
                write.Origin.OUTSIDE_EDITOR,
                "an outside rename",
                moves=(write.PageMove(
                    rename.src, rename.dst, on_disk=True, on_disk_sha256=rename.disk.sha256,
                ),),
                expect={
                    rename.src: write.Expect(revision=rename.revision),
                    rename.dst: write.Expect(absent=True),
                },
                meta_entries=advice,
            )
        else:
            # The store has no binary move: the new record and the old one's removal are one commit.
            # A hold on a binary keeps no bytes, so the commit that settles either path ends it.
            source = projector.read_facts(self._root, rename.src)
            stored = source.binary
            if (stored is None or stored.revision != rename.revision
                    or source.stored_sha256 != rename.disk.sha256):
                return _RenameOutcome.REFUSED
            destination = projector.read_facts(self._root, rename.dst)
            change = write.StoreChange(
                write.Origin.OUTSIDE_EDITOR,
                "an outside rename",
                binaries=(write.BinaryRecord(rename.dst, rename.disk.sha256, rename.disk.size),),
                binary_deletes=(write.BinaryDelete(rename.src, on_disk=True),),
                expect={
                    rename.src: write.Expect(revision=stored.revision, sha256=source.stored_sha256),
                    rename.dst: write.Expect(absent=True),
                },
                resolves_held=_held_rows(source, destination),
            )
        if marked and pending is None:
            # Persist the pairing before the allocation check can interrupt the
            # move. A fresh watcher will otherwise see just unrelated names.
            pending = self._remember_rename(rename)
            if pending is None or not self._same_files(filesystem, rename):
                return _RenameOutcome.REFUSED

        if rename.page and advice and _still_settling(rename.disk.version):
            # A rename moves the file's change time, so a just-renamed page with advice
            # defers until the next event or sweep re-pairs it, as the ordinary path does.
            # A marked rename's pairing is already persisted above, so the retry retakes it.
            return _RenameOutcome.UNSETTLED

        def validate() -> None:
            if not self._same_files(filesystem, rename):
                raise write.StoreConflict(rename.dst, CHANGED_WHILE_READ)

        try:
            write.commit(writer, change, before_move_commit=validate)
        except write.StoreConflict:
            return _RenameOutcome.REFUSED
        if pending is not None:
            self._retire_rename(pending)
        return _RenameOutcome.COMMITTED

    @staticmethod
    def _same_files(filesystem: held_fs.HeldFilesystem, rename: _Rename) -> bool:
        """Whether the old file is still gone and the new file still the one that was read.

        A rename in place keeps its old name open, so the old name must open the file that was read.
        """
        try:
            old = projector.witness(filesystem, rename.src)
            gone = old is None or (rename.in_place and old.identity == rename.disk.version.identity)
            return gone and projector.witness(filesystem, rename.dst) == rename.disk.version
        except (held_fs.HeldFsError, OSError):
            return False

    def _apply(
        self,
        filesystem: held_fs.HeldFilesystem,
        units: list[tuple[_Look, OnDisk | None]],
        report: ImportReport,
    ) -> None:
        def settle(writer: CollectionWriter, unit: tuple[_Look, OnDisk | None]) -> None:
            self._settle_one(writer, filesystem, *unit, report)

        for look, _disk in self._in_holds(units, settle):
            report.unjudged[look.rel] = BOUNDARY_BUSY

    def _settle_one(
        self,
        writer: CollectionWriter,
        filesystem: held_fs.HeldFilesystem,
        look: _Look,
        disk: OnDisk | None,
        report: ImportReport,
    ) -> None:
        """Decide one path inside the store thread's job, from facts read now: commit or hold."""
        rel = look.rel
        facts = projector.read_facts(self._root, rel)
        verdict = judge(facts, disk)
        # Rebuilding a relations block can scan every edge of a hub. Retry outside the writer hold
        # if the queued rendering or the observed bytes changed since the first look.
        if (
            verdict is Verdict.ADOPT and facts.page is not None and facts.intent is not None
            and facts.intent.operation == "write" and disk is not None
            and (
                facts != look.facts or look.disk is None or disk.version != look.disk.version
                or disk.size != look.disk.size or disk.sha256 != look.disk.sha256
            )
        ):
            report.deferred.append(rel)
            return
        if self._may_have_returned(facts, disk) and removal.returned_file(
            writer.connection, rel, disk.sha256, disk.body
        ):
            self._record_returned(writer, rel, disk.sha256, disk.body, report)
            return
        if verdict is Verdict.OWN:
            report.unchanged += 1
            return
        if not self._unchanged_since_read(filesystem, rel, disk, report):
            return
        if verdict is Verdict.REPROJECT:
            assert facts.page is not None and facts.manifest is not None
            if write.queue_projection_repair(writer, facts.page, facts.manifest.sha256):
                report.unchanged += 1
            else:
                report.unjudged[rel] = "the page's projection changed before it could be repaired"
            return
        if ownership.relation_source(rel) is not None:
            self._settle_relation_file(writer, rel, facts, disk, verdict, report)
            return
        page = ownership.classify(rel) is ownership.Ownership.PAGE
        if verdict is Verdict.CLEAR:
            projector.release_hold(writer, facts.held_row)
            report.cleared.append(rel)
        elif verdict is Verdict.GONE:
            if page:
                recorded = facts.manifest.sha256 if facts.manifest else facts.stored_sha256
                assert recorded is not None
                self._hold(writer, rel, HELD_DELETE, facts, recorded, None, report)
            else:
                self._remove_binary(writer, rel, facts, report)
        else:
            assert disk is not None
            if page:
                self._import_page(writer, rel, facts, disk, report)
            else:
                self._import_binary(writer, rel, facts, disk, report)

    def _settle_relation_file(
        self, writer: CollectionWriter, rel: str, facts: Facts, disk: OnDisk | None,
        verdict: Verdict, report: ImportReport,
    ) -> None:
        if verdict is Verdict.CLEAR:
            projector.release_hold(writer, facts.held_row)
            report.cleared.append(rel)
            return
        if disk is None:
            assert facts.manifest is not None
            self._hold(writer, rel, HELD_DELETE, facts, facts.manifest.sha256, None, report)
            return
        if disk.body is not None and not facts.held:
            page = relationship_files.source_path(rel)
            revision = None if page is None else relationship_files.rendered_revision(writer.connection, page, disk.body)
            if revision is not None:
                # Evermatter's own file, whose record a crash lost.
                with writer.handle.transaction(collection_free=True) as tx:
                    write.record_manifest(tx, rel, disk.sha256, disk.size, disk.mtime_ns, revision)
                report.unchanged += 1
                return
            try:
                decoded = relationship_files.parse(disk.body.splitlines(keepends=True))
                change = relationship_files.plan_import(
                    writer.connection, rel, decoded, actor=write.Origin.OUTSIDE_EDITOR.value,
                    allowed_type=relationship_files.type_admission(self._root, writer.connection, decoded.source),
                )
                write.commit(writer, write.StoreChange(
                    write.Origin.OUTSIDE_EDITOR, "an edited relations file",
                    relationship_change=change,
                    files_seen=(write.FileSeen(rel, disk.sha256, disk.size, disk.mtime_ns),),
                ))
            except (OpError, sqlite3.IntegrityError) as refusal:
                if getattr(refusal, "code", None) == STORE_BUSY:
                    raise  # It says nothing about the file: the next sweep imports the edit.
                # Keep the exact external bytes for the owner to resolve.
            else:
                report.imported.append(rel)
                return
        self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, disk.body, report)

    @staticmethod
    def _unchanged_since_read(
        filesystem: held_fs.HeldFilesystem, rel: str, disk: OnDisk | None, report: ImportReport
    ) -> bool:
        """Whether the file is still the one that the earlier read saw: the last look before commit.

        A commit of bytes read earlier could replace a newer change, so a file whose identity, size
        or times moved is left for the next event or sweep, which reads it afresh.
        """
        try:
            now = projector.witness(filesystem, rel)
        except (held_fs.HeldFsError, OSError) as refusal:
            report.unjudged[rel] = getattr(refusal, "code", type(refusal).__name__)
            return False
        if now == (None if disk is None else disk.version):
            return True
        report.unjudged[rel] = CHANGED_WHILE_READ
        return False

    def _import_page(
        self,
        writer: CollectionWriter,
        rel: str,
        facts: Facts,
        disk: OnDisk,
        report: ImportReport,
    ) -> None:
        # A held path stays held, and a file too large to copy has no bytes to import.
        if facts.held or disk.body is None:
            self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, disk.body, report)
            return
        advice = name_advice.entries_for_import(self._root, rel, disk.body)
        if (facts.page is not None or advice) and _still_settling(disk.version) and (
            unit_references.has_stored_references(writer.connection, rel) or advice
        ):
            # A still-moving file may be rewritten under the advice the import would leave.
            report.deferred.append(rel)
            return
        base = facts.manifest or facts.page
        # One test says whether the store has moved since the file was projected: the commit's own.
        # An orphaned manifest row is no base: the store holds no page there to overwrite.
        expect = (
            write.Expect(absent=True)
            if base is None or _orphaned_manifest(facts)
            else write.Expect(revision=base.revision, projected=True)
        )
        try:
            put, seen = write.outside_page(
                writer.connection, rel, disk.body, disk.sha256, disk.mtime_ns,
            )
        except OpError:
            self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, disk.body, report)
            return
        change = write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "an outside change", puts=(put,),
            expect={rel: expect}, files_seen=seen, meta_entries=advice,
        )
        try:
            write.commit(writer, change)
        except write.StoreConflict:
            self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, disk.body, report)
        except OpError as refusal:
            self._not_owned(writer, rel, refusal, report, disk)
        except ValueError as error:
            # The commit rolled back and the file stays as it is, so the pages after it still settle.
            report.unjudged[rel] = UNSTORABLE
            page = "a page" if privacy_log.content_private_logging_enabled() else rel
            log.warning("the vault importer left %s: its commit raised %s", page, type(error).__name__)
        else:
            report.imported.append(rel)

    def _import_binary(
        self,
        writer: CollectionWriter,
        rel: str,
        facts: Facts,
        disk: OnDisk,
        report: ImportReport,
    ) -> None:
        if facts.intent is not None:
            # An Evermatter removal is queued and the file is not the one it names: keep the race.
            self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, None, report)
            return
        expect = (
            write.Expect(absent=True)
            if facts.binary is None
            else write.Expect(revision=facts.binary.revision, sha256=facts.binary.sha256)
        )
        change = write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside change",
            binaries=(write.BinaryRecord(rel, disk.sha256, disk.size),),
            expect={rel: expect},
            # A hold on a binary keeps no bytes, so the import that settles the path ends it.
            resolves_held=_held_rows(facts),
        )
        try:
            write.commit(writer, change)
        except write.StoreConflict:
            self._hold(writer, rel, HELD_EDIT, facts, disk.sha256, None, report)
        except OpError as refusal:
            self._not_owned(writer, rel, refusal, report, disk)
        else:
            report.imported.append(rel)

    def _remove_binary(
        self, writer: CollectionWriter, rel: str, facts: Facts, report: ImportReport
    ) -> None:
        binary = facts.binary
        assert binary is not None
        change = write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside delete",
            binary_deletes=(write.BinaryDelete(rel, on_disk=True),),
            expect={rel: write.Expect(revision=binary.revision, sha256=binary.sha256)},
            resolves_held=_held_rows(facts),
        )
        try:
            write.commit(writer, change)
        except write.StoreConflict:
            self._hold(writer, rel, HELD_DELETE, facts, binary.sha256, None, report)
        except OpError as refusal:
            self._not_owned(writer, rel, refusal, report)
        else:
            report.removed.append(rel)

    def _not_owned(
        self, writer: CollectionWriter, rel: str, refusal: OpError, report: ImportReport, disk: OnDisk | None = None
    ) -> None:
        if isinstance(refusal, removal.SourceRemoved) and disk is not None:
            # The removal came after this pass began, or the file took the place of another page.
            self._record_returned(writer, rel, disk.sha256, disk.body, report)
            return
        if refusal.code != write.NOT_OWNED:
            raise refusal
        report.unjudged[rel] = refusal.code

    def _hold(
        self,
        writer: CollectionWriter,
        rel: str,
        kind: str,
        facts: Facts,
        sha256: str,
        body: bytes | None,
        report: ImportReport,
    ) -> None:
        stored = facts.page or facts.binary
        revision = stored.revision if stored is not None else None
        if ownership.relation_source(rel) is not None and facts.manifest is not None:
            revision = facts.manifest.revision
        # A hold is the vault store's own row: no collection's release reads it.
        with writer.handle.transaction(collection_free=True) as tx:
            held = projector.record_held(
                tx,
                rel,
                kind,
                None if facts.manifest is None else facts.manifest.revision,
                revision,
                sha256,
                body,
            )
        if not held:  # the queued delete of a removed Source comes first; the next look says what the file is
            report.deferred.append(rel)
            return
        report.held.append(rel)
        log.warning(
            "the vault importer held %s: a person's %s met a change in the store", rel, kind
        )

    # -- Markdown that the store does not own ----------------------------------------------------

    def _refresh_noted(self, report: ImportReport) -> None:
        """Rederive, on the store thread, the rows of each unowned Markdown file that was noted.

        The store holds no bytes for such a file, so nothing is imported: ``StoreChange.refresh``
        derives its lexical, graph and identity rows from the file at the commit's revision. A
        failure that is not a refusal puts the paths back for the next settle and is raised.
        """
        noted = self._take_refresh()
        pending = list(noted)
        try:
            for chunk in _chunks(list(noted), APPLY_BATCH):
                self._refresh_rows(chunk, noted, report)
                pending = pending[len(chunk) :]
        except Exception:
            for rel in pending:
                self._note_refresh(rel, noted[rel])
            raise

    def _refresh_rows(
        self, rels: list[str], noted: Mapping[str, str | None], report: ImportReport
    ) -> None:
        change = write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside change to a file that the store does not own",
            refresh=tuple(rels),
        )

        def work(writer: CollectionWriter) -> None:
            write.commit(writer, change)

        try:
            self._run(work)
        except projector.BoundaryBusy:
            # Remembered again, so the next settle refreshes them.
            for rel in rels:
                self._note_refresh(rel, noted[rel])
                report.unjudged[rel] = BOUNDARY_BUSY
        except OpError as refusal:
            if refusal.code == STORE_BUSY:
                raise  # Each path would wait as long for the same store.
            if len(rels) > 1:
                # A refusal names no path: ask for each, so one bad path holds back no other.
                for rel in rels:
                    self._refresh_rows([rel], noted, report)
                return
            # Nothing is remembered, so the next settle notes the path and asks again.
            report.unjudged[rels[0]] = refusal.code
        else:
            report.refreshed.extend(rels)
            self._remember_rowless(rels, noted)

    def _remember_rowless(self, rels: list[str], noted: Mapping[str, str | None]) -> None:
        """Remember the bytes of each refreshed file that still has no row, and forget the rest.

        A file with no row after its refresh is one that recall policy withholds: its bytes are
        refreshed once, not at each sweep. A file that has rows is current by its hash alone.
        """
        marks = ",".join("?" * len(rels))
        with read.snapshot(self._root) as view:
            rowed = {
                rel
                for (rel,) in view.connection.execute(
                    f"SELECT path FROM {lexstore.lexical_source(view.connection, 'pages')} "
                    f"WHERE content_hash IS NOT NULL AND path IN ({marks}) "
                    f"UNION SELECT path FROM identities WHERE path IN ({marks})",
                    [*rels, *rels],
                )
            }
        for rel in rels:
            sha256 = noted[rel]
            if rel in rowed or sha256 is None:
                self._rowless.pop(rel, None)
            else:
                self._rowless[rel] = sha256

    def _judge_unowned(
        self, filesystem: held_fs.HeldFilesystem, rel: str, report: ImportReport
    ) -> None:
        """Note a Markdown file outside the store's ownership whose derived rows are stale.

        The store does not hold such a file's bytes, so nothing is imported: ``_refresh_noted``
        rederives the page's rows from the file. A file with no row is noted only when a walk that
        gives it rows reaches it: the managed root or vault corpus walk, as the sweep's corpus is
        both, or the reference scan, which gives a raw Records item its identity row.
        """
        if not ownership.is_markdown(rel):
            return
        disk = self._observe(filesystem, rel, report)
        if rel in report.unjudged:
            return
        with read.snapshot(self._root) as view:
            (recorded,) = view.connection.execute(
                _RECORDED_HASH.format(pages=lexstore.lexical_source(view.connection, "pages")), (rel,)
            ).fetchone()
        if recorded is None and not (
            memory_refs.is_scanned_page(rel)
            or any(read.corpus_member(rel, scope) for scope in ("kb", "vault"))
        ):
            return
        self._check_unowned(rel, disk, recorded, report)

    def _sweep_unowned(self, filesystem: held_fs.HeldFilesystem, report: ImportReport) -> None:
        """Compare each unowned Markdown file with its rows, and find the files that have none.

        A file with a row is judged by its hash. A file that no row describes is new, or its rows
        are withheld by recall policy. Two walks find it: the corpus walk that file mode makes, and
        the reference scan of the collection layers, whose raw pages that corpus leaves out and
        whose identity rows file mode keeps. The corpus walk reads the vault's whole Markdown tree,
        so the report carries what it cost (``corpus_files``, ``corpus_seconds``).
        """
        with read.snapshot(self._root) as view:
            rows = view.connection.execute(
                _RECORDED_HASHES.format(pages=lexstore.lexical_source(view.connection, "pages"))
            ).fetchall()
            held = frozenset(
                row[0] for row in view.connection.execute("SELECT path FROM store_pages")
            )
        judged: set[str] = set()
        for rel, content_hash in foreground_priority.yielding_in_bulk(rows):
            if self._owned_or_not_markdown(rel, held):
                continue
            judged.add(rel)
            disk = self._observe(filesystem, rel, report)
            if rel in report.unjudged:
                continue
            self._check_unowned(rel, disk, content_hash, report)
        # The walk below starts with one more read of every stored page and then lists the vault's tree.
        # Neither holds a lock a request waits on, and the loop above yields only before an item.
        foreground_priority.yield_in_bulk()
        started = time.monotonic()
        # One read of the pages that the store holds decides the whole walk; without it, each stored
        # page that the walk reaches opens a store reader of its own.
        with recall_policy.held_pass(self._root):
            corpus = lexstore.corpus_paths(self._root)
        report.corpus_seconds = time.monotonic() - started
        report.corpus_files = len(corpus)
        walked = [vault.relative_posix(path, self._root) for path in corpus]
        for rel in foreground_priority.yielding_in_bulk((*walked, *self._layer_pages())):
            if rel in judged or self._owned_or_not_markdown(rel, held):
                continue
            judged.add(rel)  # both walks reach a layer page that the corpus holds
            disk = self._observe(filesystem, rel, report)
            if rel in report.unjudged:
                continue
            self._check_unowned(rel, disk, None, report)

    def _record_unowned_sweep(self, started: str, corpus_files: int) -> None:
        """Record that the rows of the files that the store does not own reflect them from ``started``.

        Readers show it as how fresh those rows are (``read.readiness``). Only a sweep that judged
        every unowned file records it. It is no derived row, so the write moves no revision.
        """

        def work(writer: CollectionWriter) -> None:
            # The sweep's record is the vault store's own `store_meta` key: no collection's release reads it.
            with writer.handle.transaction(collection_free=True) as tx:
                row = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
                record = {
                    "revision": None if row is None else row[0],
                    "at": started,
                    "corpus_files": corpus_files,
                }
                tx.execute(
                    "INSERT INTO store_meta(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (read.UNOWNED_SWEEP, json.dumps(record, sort_keys=True)),
                )

        try:
            self._run(work)
        except projector.BoundaryBusy:
            pass  # The previous record stands; it is still the oldest any unowned row can be.

    def _layer_pages(self) -> list[str]:
        """The pages of the collection layers that the reference scan reads, by a walk of each layer."""
        found = []
        for folder in collection_ownership.layer_folders():
            for path in (self._root / folder).rglob("*"):
                rel = vault.relative_posix(path, self._root)
                if memory_refs.is_scanned_page(rel):
                    found.append(rel)
        return sorted(found)

    @staticmethod
    def _owned_or_not_markdown(rel: str, held: frozenset[str]) -> bool:
        """Whether the store owns ``rel``, so the disk is not the source of its rows.

        Held means a ``store_pages`` row, not a ``PAGE`` spelling: a file at a page path that the
        store holds no row for is a file the disk still owns, and the sweep judges it like any
        unowned file so its derived rows track its bytes.
        """
        return rel in held or not ownership.is_markdown(rel)

    def _check_unowned(
        self, rel: str, disk: OnDisk | None, content_hash: str | None, report: ImportReport
    ) -> None:
        """Note ``rel`` for a refresh when its row differs from the file; else it is unchanged."""
        rowless_sha256 = None
        if disk is None:
            stale = content_hash is not None  # the rows of a file that is gone
        elif content_hash is not None:
            stale = disk.sha256 != content_hash
        else:
            # No row for these bytes: a new file, or one whose rows the recall policy withholds.
            # The second kind stays rowless after a refresh: refresh its bytes once, not each sweep.
            rowless_sha256 = disk.sha256
            stale = self._rowless.get(rel) != rowless_sha256
        if stale:
            if self._removals and disk is not None and self._returned(rel, disk):
                # The refresh below derives no row from it (``read.page_source``).
                self._run(lambda writer: self._record_returned(writer, rel, disk.sha256, self._body(rel), report))
            self._note_refresh(rel, rowless_sha256)
        else:
            report.unchanged += 1

    def _returned(self, rel: str, disk: OnDisk) -> bool:
        with read.snapshot(self._root) as view:
            return removal.returned_file(view.connection, rel, disk.sha256, self._body(rel))

    def _body(self, rel: str) -> bytes | None:
        try:
            return vault.read_disk_bytes_without_pinning(self._root / rel)
        except OSError:  # its next sweep reads it
            return None

    def _note_refresh(self, rel: str, rowless_sha256: str | None = None) -> None:
        with self._refresh_lock:
            self._refresh[rel] = rowless_sha256


def _held_rows(*facts: Facts) -> tuple[write.HeldRow, ...]:
    """The holds that ``facts`` read, which the commit of their paths resolves."""
    return tuple(found.held_row for found in facts if found.held_row is not None)


def _below_any(rel: str, skipped: list[ownership.Skipped]) -> bool:
    """Whether a walk left ``rel`` unread: skipped, or under a folder that it could not read."""
    return any(rel == found.rel or rel.startswith(found.rel + "/") for found in skipped)


def _chunks(items: list[_Item], size: int) -> Iterator[list[_Item]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _pair_renames(looks: Mapping[str, _Look], hints: Mapping[str, str]) -> list[_Rename]:
    """The renames among a batch: an old file that is gone and a new file with its exact bytes.

    A move event names its pair. Without one, a gone file and a new file pair only when each is the
    only one in the batch with those bytes, so that two copies of one file cannot swap identities.
    A page pairs with a page and a binary with a binary.
    """
    gone = {}
    for rel, look in looks.items():
        if look.verdict is Verdict.GONE:
            facts = look.facts
            recorded = facts.manifest if facts.page is not None else facts.binary
            if recorded is not None:
                gone[rel] = recorded
    created = {
        rel: look
        for rel, look in looks.items()
        if look.verdict is Verdict.ADOPT
        and look.facts.stored_sha256 is None
        and look.facts.manifest is None
        and not look.facts.held
    }

    def same_bytes(src: str, dst: str) -> bool:
        disk = created[dst].disk
        return (
            disk is not None
            and gone[src].sha256 == disk.sha256
            and ownership.classify(src) is ownership.classify(dst)
        )

    pairs: dict[str, str] = {}
    for dst, src in hints.items():
        if dst in created and src in gone and src not in pairs.values() and same_bytes(src, dst):
            pairs[dst] = src
    by_stored: dict[tuple[ownership.Ownership, str], list[str]] = defaultdict(list)
    for rel, recorded in gone.items():
        if rel not in pairs.values():
            by_stored[(ownership.classify(rel), recorded.sha256)].append(rel)
    by_disk: dict[tuple[ownership.Ownership, str], list[str]] = defaultdict(list)
    for rel, look in created.items():
        if rel not in pairs and look.disk is not None:
            by_disk[(ownership.classify(rel), look.disk.sha256)].append(rel)
    for key, sources in by_stored.items():
        targets = by_disk.get(key, [])
        if len(sources) == 1 and len(targets) == 1:
            pairs[targets[0]] = sources[0]
    renames = []
    for dst, src in sorted(pairs.items()):
        disk = created[dst].disk
        page = ownership.classify(dst) is ownership.Ownership.PAGE
        if disk is not None:
            renames.append(_Rename(src, dst, disk, page, gone[src].revision))
    return renames
