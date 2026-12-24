"""Take marked words out of one collection of the record store, with its history, its copies and its files.

``remove`` takes the collection through fixed steps, and a second run with the same progress ends in the same state:

1. every mark is checked before the first write;
2. current rows, the description and the text of a log change by an ordinary new version;
3. older, retracted, held and imported content is cut in place under one removal event (``store_history``);
4. archived row files and row files from before an import are cut (``store_files``);
5. the store file is compacted, its copy replaced, and its views and history pages are written again.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any, TypeVar

from .. import privacy_log, structured_collections
from ..cli_ops import OpError
from ..collection_store import chain, connection, native_operands, removals, replica, views
from ..collection_store.writer import CollectionWriter
from . import compaction, store_current, store_files, store_history, store_kept, store_marks
from .marks import RemovalRefused
from .progress import Progress
from .report import (
    KEPT_DECLARED,
    KEPT_DERIVED,
    KEPT_VALUE,
    LOST_ORIGINAL,
    WAITS_CONVERSION,
    WAITS_COPY,
    WAITS_VIEWS,
    Report,
    named,
)
from .store_marks import HeldText, LogText, Marked, Original, RowValue, StoreMark, of_kind
from .wordings import Wordings

_T = TypeVar("_T")

_CURRENT, _HISTORY, _FILES, _COPY = "current", "history", "files", "copy"
#: The time that one replacement of the store's copy may take before the removal reports it as open.
COPY_SECONDS = 60.0


def remove(writer: CollectionWriter, collection: str, marks: Iterable[StoreMark], wordings: Wordings, *,
           progress: Progress, authority_check: Callable[[], bool], copy_seconds: float = COPY_SECONDS) -> Report:
    """Cut the marks out of ``collection`` for good and report what was done, by place and without the words.

    The caller runs on the store's own thread, holds the vault's mutation boundary, and passes the same marks and
    wordings again to continue a removal that was cut off. ``authority_check`` proves the store's lease.
    """
    marked = store_marks.by_place(marks)
    with privacy_log.withholding(wordings.holds):
        run = _Removal(writer, collection, marked, wordings, progress)
        run.check()
        run.renew()
        run.cut()
        run.clean_files()
        run.write_again(authority_check, copy_seconds)
        run.look_again()
        return run.report


def _with_functions(conn: sqlite3.Connection) -> None:
    native_operands.register_native_operands(conn, databases={native_operands.FileRole.STORE: "main"})


class _Removal:
    def __init__(self, writer: CollectionWriter, collection: str, marked: Marked, wordings: Wordings,
                 progress: Progress) -> None:
        self.writer, self.marked, self.wordings, self.progress = writer, marked, wordings, progress
        row, manifest, _ = self._guarded("collection", lambda: self._collection(collection))
        self.cid = row["collection_id"]
        self.name = f"collection {self.cid}"
        self.state: dict[str, Any] = progress.state.setdefault("collections", {}).setdefault(self.cid, {})
        self.report = Report(wordings, progress.state.setdefault("report", {}))
        if manifest.derived and of_kind(marked, RowValue):
            # A rebuild takes these rows from the saved original again, so no cut of them would last.
            self.marked = {place: own for place, own in marked.items() if not isinstance(place, RowValue)}
            self.report.add(self.report.staying, self.name, KEPT_DERIVED)

    def _collection(self, selector: str) -> Any:
        with self.writer.read_snapshot(mutation=True):
            return self.writer._collection(selector)

    def _guarded(self, place: str, step: Callable[[], _T]) -> _T:
        """Run one step. A refusal of the store can quote a value, so only its code and the place go on."""
        try:
            return step()
        except RemovalRefused as error:
            refused = (error.code, error.message, error.remediation)
        except (structured_collections.CollectionError, connection.CollectionStoreError, OpError) as error:
            refused = self._refusal(place, error.code)
        except (chain.StoreChainError, sqlite3.Error, OSError, ValueError, LookupError) as error:
            refused = self._refusal(place, type(error).__name__)
        # Raised out here, so that the refusal carries no earlier exception with it.
        raise RemovalRefused(*refused)

    @staticmethod
    def _refusal(place: str, code: str) -> tuple[str, str, str]:
        return ("REMOVAL_STORE_REFUSED", f"the record store refused the removal at {place} ({code})",
                "Nothing of this step was changed. Settle what the store reports, then run the removal again.")

    def check(self) -> None:
        """Refuse before the first write when a mark does not fit its place."""
        if "removal" in self.state:
            return

        def step() -> None:
            with self.writer.read_snapshot(mutation=True):
                store_current.check(self.writer, self.cid, self.marked)
                if not store_files.waits(self.writer, self.cid, self.marked):
                    store_files.check(self.writer, self.cid, self.marked)
            store_history.check(self.writer, self.cid, self.marked, self.wordings)

        self._guarded(self.name, step)
        self.progress.record(self.state, removal=uuid.uuid4().hex)

    def renew(self) -> None:
        if self.progress.done(self.state, _CURRENT):
            return
        removal = self.state["removal"]
        for (key, newest), groups in store_current.rows(self.marked).items():
            place = f"{self.name} row {named(key, self.wordings)}"
            request = store_current.request_id(removal, "row", key)
            if self._guarded(place, partial(store_current.renew_row, self.writer, self.cid, key, newest, groups, request,
                                            partial(self._keep, place, KEPT_VALUE))):
                self.report.count("rows cut", f"{self.cid}:{key}")
        place = f"{self.name} description"
        self._guarded(place, lambda: store_current.renew_description(
            self.writer, self.cid, self.marked, store_current.request_id(removal, "description"),
            partial(self._keep, place, KEPT_DECLARED)))
        log = self._guarded(f"{self.name} log text", lambda: store_current.renew_log_text(
            self.writer, self.cid, self.marked, store_current.request_id(removal, "log")))
        if not log:
            self.report.add(self.report.kept, f"{self.name} log text", KEPT_DECLARED)
        elif of_kind(self.marked, LogText):
            self.report.count("log texts cut", self.cid)
        self.progress.finish(self.state, _CURRENT)

    def _keep(self, place: str, why: str) -> None:
        """Name what stays before the rest of its place is written, since a later run cannot see the refusal again."""
        self.report.add(self.report.kept, place, why)
        self.progress.save(self.progress.state)

    def cut(self) -> None:
        """Cut everything older in one transaction, unless the removal event of an earlier run is stored."""
        transition = self.state.get("transition")
        if self.progress.done(self.state, _HISTORY):
            return
        if transition is None or not self._stored(transition):
            marked = {place: marks for place, marks in self.marked.items() if not self._gone(place)}
            self._guarded(self.name, lambda: store_history.cut(
                self.writer, self.cid, marked, self.wordings, before_commit=self._note))
        done = self.state["cut"]
        for what, places in done["counts"].items():
            for place, number in places.items():
                self.report.count(what, f"{self.cid}:{place}", number)
        for place, why in done["kept"]:
            self.report.add(self.report.kept, place, why)
        for place, _marks in of_kind(self.marked, Original):
            self.report.add(self.report.lost, f"{self.name} imported original "
                            f"{place.kind}:{named(place.identity, self.wordings)}", LOST_ORIGINAL)
        compaction.not_yet(self._file, self.progress)
        del self.state["cut"]
        self.progress.finish(self.state, _HISTORY)

    def _note(self, transition: str, done: store_history.Done) -> None:
        self.progress.record(self.state, transition=transition, cut={
            "counts": {what: dict(places) for what, places in done.counts.items()},
            "kept": [list(found) for found in done.kept]})

    def _stored(self, transition: str) -> bool:
        return self.writer.connection.execute(
            "SELECT 1 FROM txns WHERE collection_id=? AND transition_id=? AND operation=?",
            (self.cid, transition, removals.OPERATION)).fetchone() is not None

    def _gone(self, place: store_marks.Place) -> bool:
        """Whether a held entry was settled since the marks were checked; nothing of it is left to cut."""
        return isinstance(place, HeldText) and self.writer.connection.execute(
            "SELECT 1 FROM held_candidates WHERE held_id=?", (place.held,)).fetchone() is None

    def clean_files(self) -> None:
        if store_files.waits(self.writer, self.cid, self.marked):
            self.report.add(self.report.waiting, f"{self.name} archive", WAITS_CONVERSION)
        if self.progress.done(self.state, _FILES):
            return
        planned = self.state.setdefault("files", {})
        done = self._guarded(f"{self.name} files", lambda: store_files.cut(
            self.writer, self.cid, self.marked, planned, self.progress))
        for what, places in done.items():
            for place in places:
                self.report.count(what, f"{self.cid}:{place}")
        if not store_files.waits(self.writer, self.cid, self.marked):
            self.progress.finish(self.state, _FILES)

    @property
    def _file(self) -> str:
        return self.writer.handle.path.name

    def write_again(self, authority_check: Callable[[], bool], copy_seconds: float) -> None:
        """Rewrite the store file, its copy and the files that show the collection. Each may run any number of times."""
        self.report.take("record store", compaction.after_cut(
            self.writer.handle.path, self._file, False, self.progress, _with_functions))
        if not self.progress.done(self.state, _COPY):
            result = self._guarded("the copy of the record store", lambda: replica.publish_replica(
                self.writer.root, self.writer.handle, authority_check=authority_check,
                deadline=time.monotonic() + copy_seconds, force=True))
            if result.status == "published":
                self.progress.finish(self.state, _COPY)
            else:
                self.report.add(self.report.waiting, "the copy of the record store", WAITS_COPY)
        self._guarded(f"{self.name} views", lambda: views.drain_pending(self.writer))
        if self.writer.connection.execute("SELECT 1 FROM projection_state WHERE collection_id=? AND state!='current' "
                                          "LIMIT 1", (self.cid,)).fetchone() is not None:
            self.report.add(self.report.waiting, f"{self.name} views", WAITS_VIEWS)

    def look_again(self) -> None:
        found = self._guarded(self.name, lambda: list(store_kept.left(
            self.writer, self.cid, self.wordings, unread=store_files.texts(self.writer, self.cid))))
        self.report.take(self.name, found)
