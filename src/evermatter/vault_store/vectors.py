"""Vectors for a store-mode vault: computed after commit from the store's page bytes.

OpenSpec make-vault-store-canonical, task 6.1 (design D2, D7). In store mode the Markdown on disk is
a projection that may lag the store, so nothing here reads it: the drain takes each changed page's
exact bytes from a store snapshot, and the vector sidecar records which bytes (and which store
revision) each page's rows were computed from, in the transaction that writes the rows. A reader
compares that stamp with ``store_pages.sha256``: a page whose vectors do not match is left out of
the vector lane for that query, and the lexical and graph lanes still serve it. The drain runs after
the commit and off the store transaction, so a kill between the two leaves the sidecar behind the
store, never ahead of it.

Change detection reads the store's audit rows past the sidecar's cursor, never a file event or a
file time. The cursor is ``(revision, audit seq)``: the audit trail has no index by revision, and
its ``seq`` is the key that a range scan follows. A migration or a rollback writes one audit row
with no path, which says that every page's life restarts. A sidecar with no cursor has never caught
up, and one whose cursor lies past the end of the audit trail belongs to another store: all three
make the drain compare every stored page with the sidecar. That census judges only the pages that
the store owns; the sidecar's rows for other files (collection layers, dot-folders, the vault
outside the managed root) are not the store's to keep or to delete.

The cursor moves only after every page that its audit rows name is stamped, purged, owed or left to
a newer row that a later turn meets. A page whose attempt failed is owed: its stamp says so, readers
withhold it, and a turn with nothing newer retries it.

A turn also puts a few pages of the newest audit rows before its own (`_put_saves_first`), or a page
saved during a long import would wait until all of the import is done. The cursor does not move for
them, so a later turn meets their rows again and skips the pages by their stamps.

A stamp says which bytes a page's rows were cut from, not which parser cut them, and statement
search serves only rows of the current parser version. So once per process, when the trail is level,
the drain walks the coverage records and writes the statement rows of each page again whose record
names another version, with the stored vectors of unchanged text. The page's chunk rows stay, and so
does their generation, which every reader of the chunk vectors follows. The stamp does not hold the version, and
a failed renewal does not make the page owed: either would withhold the page's text hits, which are
still right. The walk's position is in memory and not in the sidecar: an earlier release, back after
a rollback, can cut rows in ways that a stored position does not show, but it always means a new
process, and a page that is already renewed is no work for the new walk.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from .. import (
    index_paths,
    kbdir,
    picture_terms,
    recall_policy,
    reserved_paths,
    runtime_resources,
    semantic_index,
    vault,
)
from ..embedding_index import (
    EmbeddingIndex,
    StoreRecord,
    StoreStamp,
    stamp_basis,
)
from ..find_corpus import walk_name_admits
from . import mode, ownership, read

if TYPE_CHECKING:
    from ..embeddings import ParentRows

log = logging.getLogger(__name__)

#: What one turn does at most: audit rows read, pages embedded, pages published together, owed pages
#: retried, and paths purged together. They bound a turn, not what the drain reaches: the next turn
#: continues from what the sidecar already holds. A retry is small because a page that keeps failing
#: costs a full attempt each time.
AUDIT_ROWS_PER_TURN = 256
PAGES_PER_TURN = 32
PAGES_PER_PUBLICATION = 8
OWED_RETRIES_PER_TURN = 4
#: A failed page rests this many times as long as its attempt took, so that one page that fails for good
#: takes a small share of a core. It rests only once it has failed so often on the same bytes that no reader waits for it
#: (``vector_coverage.FAILED_ATTEMPTS``), so a passing cause costs no rest. A rest shorter than the idle poll is none.
FAILED_PAGE_REST_FACTOR = 20.0
FAILED_PAGE_REST_MAX_SECONDS = 60 * 60.0
PURGES_PER_CALL = 512
#: How many pages of the newest saves one turn puts before its other work, and how many of the newest
#: audit rows it looks at to find them.
SAVES_FIRST_PER_TURN = 4
NEWEST_ROWS_PER_TURN = 4096
#: How long a turn follows one plan before a newer save makes it plan again: on a slow machine a whole turn takes
#: many minutes.
SAVE_WAITS_SECONDS = 60.0
#: Coverage records that one turn of the renewal walk reads.
RECORDS_PER_TURN = 256
#: How long after a renewal walk that left failed pages behind the next one starts.
RENEWAL_REST_SECONDS = 60 * 60.0


@dataclass(frozen=True, slots=True)
class Withheld:
    """The pages whose vector rows a reader must leave out, or all if the store cannot say."""

    paths: frozenset[str] = frozenset()
    everything: bool = False

    def __contains__(self, path: object) -> bool:
        return self.everything or path in self.paths

    def __bool__(self) -> bool:
        return self.everything or bool(self.paths)


NOTHING_WITHHELD = Withheld()

#: Per vault, why `withheld` last found the mode or the store unreadable: it logs when this changes.
_UNREADABLE: dict[str, str] = {}


def in_store_mode(vault_root: Path) -> bool:
    """Whether this vault's vectors follow the store, as ``mode.store_mode_for_reads`` says.

    A mode record that cannot be read does not stop a vault that the store itself says is not in
    store mode (its mode row is absent or says ``file``): it runs as a file-mode vault. Where the
    store says ``store`` or cannot be read either, the mode is unknown and the first error stands.
    """
    try:
        return mode.store_mode_for_reads(vault_root)
    except Exception:  # noqa: BLE001 - re-raised unless the store's own row rules store mode out
        try:
            recorded = mode._stored_mode(vault_root)
        except Exception:  # noqa: BLE001 - an unreadable store leaves the mode unknown
            recorded = mode.STORE_MODE
        if recorded == mode.STORE_MODE:
            raise
        return False


def withheld(vault_root: Path, index: EmbeddingIndex) -> Withheld:
    """The pages whose vectors the store does not vouch for; nothing when the vault is in file mode.

    A page is proven when its stamp, written with its rows, names the bytes that the store holds
    now. The cursor says which pages can have changed since the sidecar last caught up, so only
    those, and the owed ones, are compared; where the cursor cannot be followed (`_followed_seq`)
    every owned page that the sidecar holds rows for is. A mode or a store that cannot be read
    withholds everything: an unknown state is never proof.
    """
    key = os.fspath(vault_root)
    try:
        found = _withheld(vault_root, index) if in_store_mode(vault_root) else NOTHING_WITHHELD
    except Exception as error:  # noqa: BLE001 - an unreadable store withholds, not breaks, a query
        reason = f"{type(error).__name__}: {error}"
        if _UNREADABLE.get(key) != reason:  # a query per second must not log per second
            _UNREADABLE[key] = reason
            log.warning(
                "store-mode vectors withheld: the mode or the store was unreadable (%s)", reason
            )
        return Withheld(everything=True)
    _UNREADABLE.pop(key, None)
    return found


def _withheld(vault_root: Path, index: EmbeddingIndex) -> Withheld:
    if not index.path.exists():
        return NOTHING_WITHHELD  # no sidecar, no rows to serve
    with index.store_record() as record, read.snapshot(vault_root) as view:
        cursor = current_cursor(record)
        seq = _followed_seq(view, cursor)
        if seq is None:
            stored = {meta.path: _basis(meta) for meta in view.pages()}
            candidates = {path for path in record.row_paths() if owned(path)}
            stamps = record.stamps()
        else:
            candidates = {
                path
                for (path,) in view.connection.execute(
                    "SELECT DISTINCT path FROM store_audit WHERE seq > ? AND path IS NOT NULL",
                    (seq,),
                )
            }
            stored = {
                path: _basis(meta)
                for path in candidates
                if (meta := view.page_meta(path)) is not None
            }
            stamps = record.stamps(candidates, with_owed=True)
            candidates |= {path for path, stamp in stamps.items() if stamp.owed}
    return Withheld(
        frozenset(path for path in candidates if not _proves(stamps.get(path), stored.get(path)))
    )


def coverage_due(vault_root: Path) -> bool:
    """Whether the drain still has a first pass, or a backlog of failed pages, to work off.

    True from a restore, an import or a change of mode until one whole pass ends, because the cursor
    moves only then. After it, true while more pages are owed than one retry turn takes: a few pages
    that keep failing do not mark every answer for good. It reads the cursor, the audit trail and a
    bounded number of stamps, never the pages. An unreadable store proves no coverage, so it counts
    as due.
    """
    from .. import embeddings

    try:
        with embeddings.get_embedding_index(vault_root).store_record() as record:
            cursor = record.cursor()
            if len(record.owed_paths(OWED_RETRIES_PER_TURN + 1)) > OWED_RETRIES_PER_TURN:
                return True
        with read.snapshot(vault_root) as view:
            return _followed_seq(view, cursor) is None
    except Exception:  # noqa: BLE001 - `withheld` logs the same failure for the same query
        return True


def _proves(stamp: StoreStamp | None, basis: str | None) -> bool:
    """Whether the stamp shows that the page's rows were computed from the bytes and terms of this basis."""
    return stamp is not None and not stamp.owed and basis is not None and stamp.sha256 == basis


def current_cursor(record: StoreRecord) -> tuple[int, int] | None:
    """The sidecar's cursor, or None when its picture stamps were cut with other picture terms.

    None makes `_followed_seq` call for a census, and `_basis` then names the picture pages whose
    rows predate the current picture terms.
    """
    cursor = record.cursor()
    return cursor if record.picture_terms() == picture_terms.PICTURE_TERMS_VERSION else None


#: Whether the page with these bytes is a picture, per byte hash. A census reads every page's
#: frontmatter on each query until it finishes, and the same bytes always give the same answer.
_PICTURED: dict[str, bool] = {}
_PICTURED_LIMIT = 65536


def _basis(meta: read.PageMeta) -> str:
    """What a current stamp of this page records: its byte hash, plus the picture-terms version for a picture."""
    pictured = _PICTURED.get(meta.sha256)
    if pictured is None:
        if len(_PICTURED) >= _PICTURED_LIMIT:
            _PICTURED.clear()
        try:
            frontmatter = json.loads(meta.frontmatter_json) if meta.frontmatter_json else None
        except ValueError:
            frontmatter = None
        pictured = _PICTURED[meta.sha256] = isinstance(frontmatter, dict) and picture_terms.is_picture(frontmatter)
    return stamp_basis(meta.sha256, picture_terms.PICTURE_TERMS_VERSION if pictured else None)


def proves_page(stamp: StoreStamp | None, meta: read.PageMeta) -> bool:
    """Check the same basis for deferred release and for the installed rehearsal as for recall."""
    return _proves(stamp, _basis(meta))


def current_page_hashes(root: Path, index: EmbeddingIndex, paths: set[str]) -> dict[str, str]:
    """Return byte hashes only where the vector stamp still proves the page and its current terms."""
    with read.snapshot(root, join_request=False) as view:
        metadata = view.page_metas(paths)
    stamps = index.store_stamps(paths)
    return {
        path: meta.sha256 for path, meta in metadata.items()
        if proves_page(stamps.get(path), meta)
    }


def owned(path: str) -> bool:
    """Whether the store owns the page at `path`; its rows for other files are not the drain's."""
    return ownership.classify(path) is ownership.Ownership.PAGE


def _audit_head(view: read.StoreSnapshot) -> int:
    return view.connection.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


def _followed_seq(view: read.StoreSnapshot, cursor: tuple[int, int] | None) -> int | None:
    """The audit seq to read past, or None when the trail cannot say what changed (a census).

    The trail cannot say with no cursor, with a cursor beyond the end of the trail (one that
    another or an older store left), and after a migration or a rollback, whose audit row has no
    path. Every page is then compared with the sidecar.
    """
    if cursor is None or cursor[1] > _audit_head(view):
        return None
    restarted = view.connection.execute(
        "SELECT 1 FROM store_audit WHERE seq > ? AND path IS NULL LIMIT 1", (cursor[1],)
    ).fetchone()
    return None if restarted is not None else cursor[1]


def embeddable(rel: str) -> bool:
    """Whether the embedding walk would reach the stored page `rel`, judged by its path alone.

    The walk (`index_paths.iter_index_markdown`) also looks at each file on disk, and a stored
    page may have no file yet, so this keeps the walk's path tests: the Markdown suffix, the pages
    it skips by name, the excluded folders of the index scope and the reserved registry. Content
    admission (the access policy, a Records manifest) is judged on the page's bytes by the drain.
    """
    if not index_paths.is_embeddable_path(Path(rel)) or vault.in_excluded_scan_dir(rel):
        return False
    if index_paths.index_scope() == "vault":
        inside = rel
    else:
        inside = kbdir.managed_split(rel)
        if inside is None:
            return False
        *folders, name = inside.split("/")
        if not walk_name_admits(name, directory=False) or not all(
            walk_name_admits(folder, directory=True) for folder in folders
        ):
            return False
    parts = inside.split("/")
    # The walk prunes a blocked folder, so a page below one is unreachable whatever its own name.
    return not any(
        reserved_paths.classify_logical("/".join(parts[: count + 1])).blocked
        for count in range(len(parts))
    )


@dataclass(frozen=True, slots=True)
class Drained:
    """What one `drain` call did. ``more`` says that the next call has work waiting."""

    embedded: int = 0
    purged: int = 0
    owed: int = 0
    more: bool = False
    #: The planned pages that the call got to, whatever became of them.
    handled: int = 0
    #: A newer save ended a slow plan before its last page: the call goes on with a new one.
    cut: bool = False
    #: Why nothing ran: the vector backend is off or cannot load. The work stays where it was.
    blocked: str | None = None

    @property
    def progressed(self) -> bool:
        return bool(self.embedded or self.purged)


@dataclass(slots=True)
class _Walk:
    """This process's walk over the pages whose rows another parser version cut."""

    #: The last path walked; None when the walk is over.
    after: str | None = ""
    #: Whether a page's renewal failed since the walk began.
    left_pages: bool = False
    #: The monotonic time before which the next walk does not start.
    rests_until: float = 0.0
    #: The monotonic time before which this walk's turns retry no owed page.
    owed_rest_until: float = 0.0


#: One walk per open sidecar, so a process that starts, or that opens another sidecar, walks once.
_WALKS: weakref.WeakKeyDictionary[EmbeddingIndex, _Walk] = weakref.WeakKeyDictionary()

#: The sidecars whose last turn went to a rebuild (`save_rebuild_vectors`), so their next one follows the saves.
_REBUILT: weakref.WeakSet[EmbeddingIndex] = weakref.WeakSet()


#: The monotonic time before which a failed page's stored bytes are not tried again, per open sidecar.
_RESTS: weakref.WeakKeyDictionary[EmbeddingIndex, dict[str, float]] = weakref.WeakKeyDictionary()


def _resting(index: EmbeddingIndex) -> dict[str, float]:
    """The failed pages that still rest."""
    now = time.monotonic()
    rests = _RESTS[index] = {rel: until for rel, until in list(_RESTS.get(index, {}).items()) if until > now}
    return rests


def _rest_failed(index: EmbeddingIndex, took: dict[str, float]) -> None:
    """Let each page rest whose failed attempt is recorded; `took` is how long each attempt was."""
    from .. import semantic_drain
    from . import vector_coverage

    rests = {rel: min(FAILED_PAGE_REST_FACTOR * seconds, FAILED_PAGE_REST_MAX_SECONDS) for rel, seconds in took.items()}
    rests = {rel: rest for rel, rest in rests.items() if rest > semantic_drain.IDLE_POLL_SECONDS}
    if not rests:
        return
    with index.store_record() as record:
        lasting = record.failed_bytes(vector_coverage.FAILED_ATTEMPTS)
    now = time.monotonic()
    _RESTS.setdefault(index, {}).update({rel: now + rest for rel, rest in rests.items() if rel in lasting})


@dataclass(slots=True)
class _Renewal:
    """One turn's part of the walk."""

    walk: _Walk
    #: Where the walk stands once this turn's pages are handled; None at its end.
    reaches: str | None
    #: The pages of the plan's work that are only renewed, each with its stamped basis.
    pages: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _Plan:
    """One turn's pages, read from one store snapshot and the sidecar's cursor."""

    #: The last audit seq that this plan has seen: a row past it is a save, which the next plan puts first.
    #: None for a rebuild's batch, which no save ends: it records its place only at its end, and the next turn is the saves'.
    level_seq: int | None = None
    #: Pages to (re)embed, in order.
    work: list[str] = field(default_factory=list)
    #: Pages the store no longer holds, or that no embedding walk reaches: their rows go.
    drop: list[str] = field(default_factory=list)
    #: A moved page's old paths. Their rows seed the new page's, so a move costs no encode.
    reuse: dict[str, list[str]] = field(default_factory=dict)
    #: Where the cursor goes once every page above is handled; None for a retry of owed pages.
    cursor: tuple[int, int] | None = None
    #: How many pages the turn does before a newer save can end the plan. None where no backlog waits.
    at_least: int = 0
    #: The same for a plan that only runs long. With one page, steady saves of one page would hold up all others.
    at_least_slow: int = 2
    #: The commands with more pages waiting than a turn takes. Their own newer rows end no plan.
    bulk: frozenset[str | None] = frozenset()
    #: The saves that go first and whose rows, with those before them, do not wait for the pages behind them.
    publish: set[str] = field(default_factory=set)
    #: The audit read stopped at its limit, so more rows may follow the cursor.
    more_audit: bool = False
    #: A retry took as many owed pages as one turn may, so more may be owed.
    retry_full: bool = False
    #: The renewal of rows of another parser version, when this turn goes on with it.
    renewal: _Renewal | None = None
    #: A withdrawal must encode again even if the old vector has the right text.
    reuse_current: bool = True


def owe(vault_root: Path, paths: Sequence[str]) -> None:
    """Owe new rows for pages whose derived units changed while their bytes stayed the same.

    A stamp proves a page by its bytes alone, so a derivation that reads the same bytes into other units, as
    a raised category limit does, leaves rows that the stamp still proves. Marking the stamp owed is the
    drain's own per-page debt: readers withhold those rows and the retry turn embeds the page again. A page
    with no stamp needs nothing: the drain has not embedded it yet. Call it before the derivation commits,
    so a kill between the two leaves the debt and at worst one page embedded twice, never a page without it.
    """
    from .. import embeddings

    index = embeddings.get_embedding_index(vault_root)
    if not paths or not index.path.exists():
        return
    owed = {rel: stamp._replace(owed=True) for rel, stamp in index.store_stamps(paths).items() if not stamp.owed}
    if owed:
        index.record_store_stamps(owed)


def needs_vectors(stamp: StoreStamp | None, sha256: str) -> bool:
    """Whether a page whose current stamp would record `sha256` (`_basis`) is owed new rows, given its stamp.

    An owed stamp on these very bytes waits for the retry turn: its attempt just failed, and a plan
    that took it again would never end.
    """
    return stamp is None or stamp.sha256 != sha256


def drain(
    vault_root: Path,
    *,
    stop: threading.Event | None = None,
    pages: int = PAGES_PER_TURN,
    publication: int = PAGES_PER_PUBLICATION,
    audit_rows: int = AUDIT_ROWS_PER_TURN,
) -> Drained:
    """Bring the vector sidecar of a store-mode vault one bounded step toward the store.

    Run it from the semantic drain, after the commit and never inside it. Each call plans from the
    sidecar's cursor, so a call that a kill or a stop cut short is resumed, not repeated: a page
    whose rows carry the stamp of the store's bytes is skipped, and a batch's rows commit with their
    stamps. Nothing here reads the projected Markdown: each page's bytes come from a store snapshot.
    """
    from .. import embeddings, foreground_priority, save_rebuild_vectors

    with (
        foreground_priority.bulk(stop=stop),
        runtime_resources.model_work("bulk", cancel_event=stop),
    ):
        blocked = embeddings.backend_disabled()
        if blocked is not None:
            return Drained(blocked=blocked)
        index = embeddings.get_embedding_index(vault_root)
        follows_saves = index in _REBUILT
        _REBUILT.discard(index)
        if not follows_saves:
            repair = save_rebuild_vectors.turn(vault_root, index, stop, pages, publication)
            if repair is not None:
                _REBUILT.add(index)
                return repair
        plan = _plan(vault_root, index, audit_rows)
        # The model loads only for pages to embed: an idle poll must not reload one that the reaper unloaded.
        blocked = embeddings.backend_unavailable() if plan.work else None
        if blocked is not None:
            return Drained(blocked=blocked)
        with runtime_resources.parser_preparation(0) as waiting:
            done = _carry_out(vault_root, index, plan, stop, pages, publication, waiting)
            while done.cut:
                # Within the same turn: an overloaded machine rests after each one, however few pages it did.
                plan = _plan(vault_root, index, audit_rows)
                after = _carry_out(vault_root, index, plan, stop, pages - done.handled, publication, waiting)
                done = replace(
                    after,
                    embedded=done.embedded + after.embedded,
                    purged=done.purged + after.purged,
                    owed=done.owed + after.owed,
                    handled=done.handled + after.handled,
                )
        return replace(done, more=True) if follows_saves else done


def _plan(vault_root: Path, index: EmbeddingIndex, audit_rows: int) -> _Plan:
    with index.store_record() as record:
        cursor = current_cursor(record)
    with read.snapshot(vault_root) as view:
        seq = _followed_seq(view, cursor)
        if seq is None:
            return _census_plan(index, view)
        rows = _audit_rows(view, seq, audit_rows)
        if not rows:
            return _level_plan(index, view, seq)
        last = rows[-1]
        plan = _Plan(_audit_head(view), cursor=(last.revision, last.seq), more_audit=len(rows) == audit_rows)
        named: dict[str, None] = {}
        for row in rows:
            named.pop(row.path, None)  # a page saved again counts from its last save
            named[row.path] = None
        # Past the cursor's rows, for the saves that go first.
        newest = _newest_rows(view, last.seq)
        moved = {row.path for row in rows if row.from_path is not None}
        for row in newest:
            if row.path not in moved:  # a moved page takes its old path's rows, which go with this turn
                named.pop(row.path, None)  # a later turn meets this row, so steady saves do not hold the cursor
        rows += newest
        for row in rows:
            if row.from_path is not None:
                # The new path inherits what the old one had, itself moved or not.
                plan.reuse[row.path] = [row.from_path, *plan.reuse.pop(row.from_path, [])]
        stamps = index.store_stamps({row.path for row in rows})
        _file_pages(plan, view, named, stamps)
        # The last page saved goes first: a long recording saved before it can take minutes.
        plan.work.reverse()
        _put_saves_first(plan, view, rows, stamps, backlog=plan.more_audit)
        return plan


class _AuditRow(NamedTuple):
    """One audit row that names a page."""

    seq: int
    revision: int
    path: str
    #: The old path of a move.
    from_path: str | None
    #: Names the command that saved.
    reason: str | None
    #: Whether the row left the path without a page: a delete, or the old side of a move.
    gone: int


def _audit_rows(view: read.StoreSnapshot, after: int, limit: int) -> list[_AuditRow]:
    """The next rows that name a page, oldest first."""
    from .write import ENDS_A_LIFE

    return [
        _AuditRow(*row)
        for row in view.connection.execute(
            f"SELECT seq, revision, path, from_path, reason, {ENDS_A_LIFE} FROM store_audit "
            "WHERE seq > ? AND path IS NOT NULL ORDER BY seq LIMIT ?",
            (after, limit),
        )
    ]


def _newest_rows(view: read.StoreSnapshot, after: int) -> list[_AuditRow]:
    """The newest rows past `after`, as many as a turn looks at."""
    return _audit_rows(view, max(after, _audit_head(view) - NEWEST_ROWS_PER_TURN), NEWEST_ROWS_PER_TURN)


def _put_saves_first(
    plan: _Plan,
    view: read.StoreSnapshot,
    rows: list[_AuditRow],
    stamps: dict[str, StoreStamp],
    *,
    backlog: bool,
) -> None:
    """Put a few pages of the newest saves before the plan's work, so that none waits for a long import.

    A command with more pages waiting than a turn takes is a bulk one, such as an import, and its pages go after
    those of every other command. `backlog` says that more waits than the plan's own rows show.
    """
    waiting: dict[str, str | None] = {}
    for row in rows:
        waiting.pop(row.path, None)
        stamp = stamps.get(row.path)
        # A stamp of this save's revision or a later one: the drain read the page after it. A page that is gone, or
        # that no embedding walk reaches, never gets a stamp, so it does not wait and counts for no command.
        if not row.gone and (stamp is None or stamp.revision < row.revision) and embeddable(row.path):
            waiting[row.path] = row.reason
    plan.bulk = frozenset(reason for reason, count in Counter(waiting.values()).items() if count > PAGES_PER_TURN)
    first: list[str] = []
    for path in sorted(reversed(waiting), key=lambda rel: waiting[rel] in plan.bulk):
        meta = view.page_meta(path)
        if meta is not None and needs_vectors(stamps.get(path), _basis(meta)):
            first.append(path)
            if len(first) == SAVES_FIRST_PER_TURN:
                break
    # Notes saved together become searchable together.
    plan.publish.update([path for path in first if waiting[path] not in plan.bulk][-1:])
    rest = [path for path in plan.work if path not in first]
    plan.work = first + rest
    if first and backlog:
        plan.at_least = len(first)
        if rest:
            # The second place is the backlog's own in every turn, for the page that has waited longest: the newest
            # of the rest can be saves again, and saves that never stop would then hold up the backlog for ever.
            places = {path: place for place, path in enumerate(waiting)}  # a page without one was saved before them
            own = min(rest, key=lambda path: places.get(path, -1))
            rest.remove(own)
            plan.work = [first[0], own, *first[1:], *rest]
            plan.at_least = 2
            plan.publish.add(first[0])


def _census_plan(index: EmbeddingIndex, view: read.StoreSnapshot) -> _Plan:
    """Every page against every stamp: the first pass, and the one after a migration or rollback."""
    head = _audit_head(view)
    plan = _Plan(head, cursor=(view.revision, head))
    stored = {meta.path: meta for meta in view.pages()}
    stamps = index.store_stamps()
    _file_pages(plan, view, sorted(stored), stamps, metas=stored)
    _put_saves_first(plan, view, _newest_rows(view, 0), stamps, backlog=True)
    if len(plan.work) <= PAGES_PER_TURN:
        # Only a turn that does all of them moves the cursor, and saves that never stop would end each one.
        plan.at_least_slow = PAGES_PER_TURN
    # A path that only the sidecar knows, and that the store would own (a page deleted before the
    # sidecar caught up), has no meta. The sidecar's rows for files the store does not own stay.
    plan.drop += sorted(path for path in index.row_paths() if path not in stored and owned(path))
    return plan


def _level_plan(index: EmbeddingIndex, view: read.StoreSnapshot, seq: int) -> _Plan:
    """What waits when the sidecar is level with the store: failed pages, then rows of another parser.

    A few of the owed pages that were tried least come first. The renewal shares their turn, since a
    page that fails for good would otherwise keep every other page from its renewal. The walk's turns
    follow each other without a poll between them, so owed pages that all failed sit out a poll.
    """
    plan = _Plan(seq)
    walk = _walk_due(index)
    owed: list[str] = []
    outdated: list[tuple[str, str]] = []
    reaches = None
    resting = _resting(index)
    with index.store_record() as record:
        if walk is None or time.monotonic() >= walk.owed_rest_until:
            least_tried = record.owed_paths(OWED_RETRIES_PER_TURN + len(resting))
            owed = [path for path in least_tried if path not in resting][:OWED_RETRIES_PER_TURN]
        # Another drain can finish the walk while the read of owed paths is in progress.
        after = walk.after if walk is not None else None
        if after is not None:
            outdated, reaches = record.outdated_pages(
                semantic_index.PARSER_VERSION, after, RECORDS_PER_TURN
            )
    plan.retry_full = len(owed) == OWED_RETRIES_PER_TURN
    for path in owed:
        meta = view.page_meta(path)
        if meta is None or not embeddable(path):
            plan.drop.append(path)
        else:
            plan.work.append(path)
    if walk is not None and after is not None:
        plan.renewal = _Renewal(walk, reaches)
        for path, basis in outdated:
            meta = view.page_meta(path)
            if meta is not None and basis == _basis(meta) and embeddable(path):
                plan.renewal.pages[path] = basis
                plan.work.append(path)
    return plan


def _walk_due(index: EmbeddingIndex) -> _Walk | None:
    """This process's renewal walk, or None while it is over or rests."""
    walk = _WALKS.setdefault(index, _Walk())
    return walk if walk.after is not None and time.monotonic() >= walk.rests_until else None


def _advance_walk(walk: _Walk, reached: str | None, failed: bool) -> None:
    """Record that the walk got as far as `reached` (None: its end).

    A walk that left failed pages behind starts again after a rest, and never at the next poll.
    """
    walk.after = reached
    walk.left_pages = walk.left_pages or failed
    if reached is None and walk.left_pages:
        walk.after, walk.left_pages = "", False
        walk.rests_until = time.monotonic() + RENEWAL_REST_SECONDS


def _save_waits(vault_root: Path, plan: _Plan) -> bool:
    """Whether a command that is not a bulk one saved or removed a page after the plan was made."""
    if plan.level_seq is None:
        return False
    with read.snapshot(vault_root) as view:
        return any(
            row.reason not in plan.bulk and embeddable(row.path) for row in _newest_rows(view, plan.level_seq)
        )


def _file_pages(
    plan: _Plan,
    view: read.StoreSnapshot,
    paths: Iterable[str],
    stamps: dict[str, StoreStamp],
    *,
    metas: dict[str, read.PageMeta] | None = None,
) -> None:
    """File each path under work (owed vectors), drop (nothing to keep) or neither (current)."""
    for path in paths:
        meta = metas.get(path) if metas is not None else view.page_meta(path)
        if meta is None or not embeddable(path):
            plan.drop.append(path)
        elif needs_vectors(stamps.get(path), _basis(meta)):
            plan.work.append(path)


def _carry_out(
    vault_root: Path,
    index: EmbeddingIndex,
    plan: _Plan,
    stop: threading.Event | None,
    pages: int,
    publication: int,
    waiting: runtime_resources.SemanticPreparation,
) -> Drained:
    """Prepare and publish the planned pages. `waiting` holds the reservation of rows not yet published."""
    from .. import foreground_priority, semantic_drain

    embedded = owed = 0
    turn_began = time.monotonic()
    long_page = False
    batch: list[tuple[str, StoreStamp, ParentRows]] = []
    handled = 0
    renewal = plan.renewal
    renewing = renewal.pages if renewal is not None else {}
    reached = renewal.walk.after if renewal is not None else None
    renewal_failed = cut = False
    took: dict[str, float] = {}  # the seconds that each page's preparation took
    def flush() -> None:
        nonlocal embedded, owed, renewal_failed
        if not batch:
            return
        try:
            index.upsert_batch(
                [rows.replacement for _rel, _stamp, rows in batch if rows.replacement is not None],
                [rows.unit for _rel, _stamp, rows in batch],
                identity=batch[0][2].producer,
                store_stamps={rel: stamp for rel, stamp, _rows in batch},
            )
            embedded += len(batch)
        except Exception as error:  # noqa: BLE001 - a failed batch is owed, not lost
            log.warning("store-mode vector batch failed: %s", error)
            # A page that was only renewed keeps its stamp: its old rows still match its bytes.
            failed = {
                rel: stamp._replace(owed=True) for rel, stamp, _rows in batch if rel not in renewing
            }
            index.record_store_stamps(failed)
            _rest_failed(index, {rel: took[rel] for rel in failed})
            owed += len(failed)
            renewal_failed = renewal_failed or len(failed) < len(batch)
        # Not reached when the debt cannot be recorded either: the pages stay in the batch for the next flush,
        # and the last one raises, so the cursor never passes a page that has neither rows nor a debt.
        batch.clear()
        waiting.release()

    gone: list[str] = []
    try:
        for rel in foreground_priority.yielding_in_bulk(plan.work):  # a request runs ahead of each page
            if handled >= pages or (stop is not None and stop.is_set()):
                break
            save_first = long_page or rel in renewing
            slow = handled >= plan.at_least_slow and time.monotonic() - turn_began >= SAVE_WAITS_SECONDS
            if (save_first or slow) and handled >= plan.at_least and _save_waits(vault_root, plan):
                cut = not save_first
                break
            if rel in renewing:
                reached = rel
            handled += 1
            long_page = False
            began = time.monotonic()
            _RESTS.get(index, {}).pop(rel, None)  # a saved page is tried while its old bytes still rest
            # The pages prepared before a transcript, a save among them, do not wait for its topics.
            result = _prepare(
                vault_root, index, rel, plan.reuse.get(rel, ()), renewing.get(rel), reuse_current=plan.reuse_current,
                waiting=waiting, before_topics=flush,
            )
            took[rel] = time.monotonic() - began
            if result is None:
                gone.append(rel)
                continue
            stamp, rows = result
            if rows is None and stamp.owed and rel in renewing:
                # Not owed, for the same reason. A page over the budget would only fail again.
                renewal_failed = renewal_failed or not stamp.parked
            elif rows is None and stamp.owed:
                index.record_store_stamps({rel: stamp})
                _rest_failed(index, {rel: took[rel]})
                owed += 1
            elif rows is None:
                # Not admitted to recall: no rows, and a stamp so that the page is not examined again.
                index.purge_paths_if_present([rel])
                index.record_store_stamps({rel: stamp})
            else:
                other_model = bool(batch) and batch[0][2].producer != rows.producer
                if other_model:
                    with waiting.set_apart(_rows_bytes(rows)):
                        flush()
                batch.append((rel, stamp, rows))
                long_page = rows.scored_in_batches
                result = rows = None  # else a published page would stay alive while the next one is prepared
                # Under the small reserve, waiting rows never keep a page that fits its own budget from
                # being prepared. So a page that goes over it is published at once.
                over = waiting.reserved > runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES
                if long_page or len(batch) >= publication or over or other_model:
                    flush()
            if rel in plan.publish:  # also when this page failed: those before it do not wait
                flush()
    except foreground_priority.BulkCancelled:
        flush()  # The pages finished before the stop: a long one took minutes, and its rows are right.
        raise
    flush()
    finished = handled == len(plan.work)
    purged = 0
    walk_waits = renewal is not None and renewal.reaches is not None
    if renewal is not None:
        retries = len(plan.work) - len(renewing)
        if retries and owed == retries:  # `owed` counts no failed renewal
            renewal.walk.owed_rest_until = time.monotonic() + semantic_drain.IDLE_POLL_SECONDS
        _advance_walk(renewal.walk, renewal.reaches if finished else reached, renewal_failed)
    if finished:
        # After the work, so that a moved page's new rows could take what the old path's rows held.
        drop = plan.drop + gone
        for start in range(0, len(drop), PURGES_PER_CALL):
            purged += index.purge_paths_if_present(drop[start : start + PURGES_PER_CALL])
        if plan.cursor is not None:
            index.set_store_cursor(*plan.cursor, picture_terms=picture_terms.PICTURE_TERMS_VERSION)
            # Else each save would send the walk to the idle poll, and steady saves would stop it.
            walk_waits = _walk_due(index) is not None
    return Drained(
        embedded=embedded,
        purged=purged,
        owed=owed,
        more=not finished
        or plan.more_audit
        or (plan.retry_full and bool(embedded or purged))
        or walk_waits,
        handled=handled,
        cut=cut,
    )


#: What the record of one statement takes beside its text and vector.
_STATEMENT_RECORD_BYTES = 4096


def _rows_bytes(rows: ParentRows) -> int:
    """The bound on one page's prepared rows and its text, with the copy of each row that publication makes."""
    state, unit_vectors, _mtime = rows.unit
    _path, chunks, vectors, _ = rows.replacement or ("", [], unit_vectors[:0], 0.0)
    text_bytes = sum(len(chunk.encode("utf-8")) for chunk in chunks)
    text_bytes += sum(len(unit.content.encode("utf-8")) for unit in state.occurrences)
    # Every chunk repeats the title, and one wide character in it widens the whole chunk in memory.
    held_text = sum(sys.getsizeof(chunk) for chunk in chunks) + sum(sys.getsizeof(unit.content) for unit in state.occurrences)
    return (
        2 * (vectors.nbytes + unit_vectors.nbytes) + text_bytes + held_text
        + _STATEMENT_RECORD_BYTES * len(state.occurrences)
        + runtime_resources.text_in_memory(state.body)
        + runtime_resources.sections_in_memory(state.body)
    )


def _prepare(
    vault_root: Path,
    index: EmbeddingIndex,
    rel: str,
    reuse_from: Sequence[str],
    stamped: str | None = None,
    *,
    reuse_current: bool = True,
    waiting: runtime_resources.SemanticPreparation,
    before_topics: Callable[[], None],
) -> tuple[StoreStamp, ParentRows | None] | None:
    """One page's rows from its stored bytes, and the stamp that goes with them.

    None means that the store no longer holds the page. Rows None with an owed stamp means that the
    attempt failed on these bytes, and a parked one that they exceed the preparation budget; with a
    plain stamp, that recall policy does not admit them. `stamped` is the basis that a renewed page's
    stored rows were cut from: while the page still has it, only its statement rows are prepared.
    `waiting` takes over the reservation for the rows, which stay in memory until they are published.
    `before_topics` runs before a timed transcript's topics are encoded, which can take minutes.
    """
    from .. import embeddings

    with read.snapshot(vault_root) as view:
        meta = view.page_meta(rel)
        revision = view.revision
    if meta is None:
        return None
    stamp = StoreStamp(_basis(meta), revision)
    try:
        with runtime_resources.parser_preparation(meta.size) as preparation:
            preparation.reserve_source(meta.size)
            with read.snapshot(vault_root) as view:
                page = view.page(rel)
                revision = view.revision
            if page is None:
                return None
            if len(page.body) > meta.size:
                preparation.reserve_source(len(page.body))
            stamp = StoreStamp(_basis(page.meta), revision)
            if not recall_policy.admits_markdown_content(vault_root, rel, page.body):
                return stamp, None
            preparation.hold(page.body, vectors=True)
            rows = embeddings.parent_rows_from_source(
                vault_root,
                index,
                rel,
                page.body,
                mtime=page.meta.mtime_ns / 1e9,
                preparation=preparation,
                reuse_from=reuse_from,
                statements_only=stamp.sha256 == stamped,
                reuse_current=reuse_current,
                before_topics=before_topics,
            )
            preparation.hand_over(waiting, _rows_bytes(rows))
    except runtime_resources.PreparationBudgetExceeded:
        # These bytes can never fit the bulk budget, so a retry would fail the same way on every turn.
        # The page stays owed, so the failure stays visible, but parked: tried again when it changes, or
        # once under a build that admits more (`embedding_index.PARKED_ATTEMPTS`).
        log.warning("store-mode vectors for %s fail until it changes: it exceeds the preparation budget", rel)
        return stamp._replace(owed=True, parked=True), None
    except Exception as error:  # noqa: BLE001 - a page that fails is owed, not skipped
        log.warning("store-mode vectors for %s failed: %s", rel, error)
        return stamp._replace(owed=True), None
    return stamp, rows
