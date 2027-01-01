"""The order of a save's own work, held the same for both twins: commit, derived rows, reply, files.

Python answers a save on one thread while a second derives the rows that the commit still owes and a third writes the
files. Two parts of a reply depend on which of them is first: a created page is named by title and id once its file
is there and by its path before, and the vocabulary advice is there once the page's graph rows are. A served process
looks for files to write once a second, so its usual save answers before its files. Both twins do that here, always,
and both derive the rows before the advice, so that the advice is there to compare.

The pages that show a collection are files too, and the store thread writes them, in a turn that it takes once no request
runs. Each page keeps which version of itself it replaced. In Python's twin another writer commits before the save, so such
a turn fitted between the two on some runs, and the page of the other writer's commit was the one replaced. In the engine's
twin that commit comes inside the save, where the store thread takes no turn. So it takes none before the reply in either.

A turn that has worked for a quarter of a second also stops for a request that waits. When it stops between the commit that
prepares a page and the write of its file, the next turn prepares the page once more, and the page keeps its own unwritten
version among those that it may replace. Only a slow machine gets there, in either twin. So here a turn ends the page that
it began.

A written file carries the step's time, because the store keeps the time of each file.

Python also gives up on some small reads of a save after 10 ms to 1 s, and then stores or says less: a kept refusal loses the
version that it was held to, a standing choice is answered without the earlier ones on its subject, and the offer of a topic page is
not kept. Whether that happens depends on the machine's load, so these limits are out of reach here.

The offer to file a folder, tag or project under a topic has limits of its own. Its guard gets half a second. It asks each
lock once and does not wait, while the due-state thread may hold the review state for a moment. And it counts again after
half an hour, which a long run reaches. An offer that changed is written to the review state, and that moves the revision
of the review index. So one twin stood a revision ahead of the other whenever only one of them made the offer. Here the
offer waits as the other advice does, and a count holds for the whole run. The note of what a reply has shown first asks
the same lock once, so it waits too.

Python derives a save's pages in as many commits as it expects to fit in a moment, from what the last page took. Each commit
moves the store's revision, which later rows keep, so here one commit derives the whole save. The pass that derives every page
again, after a save that adds a project, is cut by the clock too: here each of its commits takes a full batch. A turn of
the store thread also ends after a second, and what it leaves goes into one commit with the pages of the next save. So here
a turn has the time to derive all that is owed.

A save's report on its indexes is made before that commit, and says that the rows wait. The core commits them with the
page and says that they are there. Both twins say the second here; the comparison of the rows shows that it is true.

Python derives a page that moved away from the store out of the file at its old path for as long as that file is there, and
then keeps a second item of its classes for good. A served process often renames the file first. The core never reads it. So
a file that the projector is about to take away is gone here for the derivation, in both twins.

A new relation needs no pass over every page when Python proves that no page uses it. The proof reads a table that a service
keeps in memory for its own last commit, so a twin whose service just started, or whose last save the core made, may have no
such table. A save without the proof makes the pass and leaves the same rows, but at later revisions. So here neither twin
has the proof. `tests/test_vault_store_relation_additions.py` holds the proof itself.

One more thread writes state for a save that is long answered: the vocabulary recovery, which runs when the server
starts and after the graph changes. `Order.owed` says while it works, so that no step ends in the middle of it.
"""

from __future__ import annotations

import asyncio
import importlib
import math
import os
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any

ADVICE_WAIT_SECONDS = 30.0
#: How long the store thread waits for the reply before it looks for a request again.
_HELD_SECONDS = 0.01
#: How long a pass over the rows waits for more commits. Each step waits for the pass, and the commits of one step come at once.
_JOIN_SECONDS = 0.5
# The limits of those reads, by module: how long one may take before the save goes on without it.
_SHORT_LIMITS = {
    "mutation_lock": ("OPTIONAL_WAIT_SECONDS",),
    "supersession_candidates": ("MAX_SECONDS",),
    "topic_carrier_considerations": ("GUARD_SECONDS",),
    "write_advice": ("ADVICE_SECONDS",),
    "write_intake": ("_PENDING_READ_SECONDS", "_UNSETTLED_READ_SECONDS"),
    "write_intake_kept": ("WRITE_BOUND_SECONDS", "_FAILURE_KEY_SECONDS"),
    "write_intake_notice": ("_LOCK_SECONDS", "_READ_SECONDS"),
}


class Order:
    """Install it after the process is isolated and before the product serves."""

    def __init__(self) -> None:
        self._files, self._views = threading.Lock(), threading.Lock()
        self._lock = threading.Lock()
        self._recovering, self._recovered = 0, False

    def install(self) -> None:
        from evermatter import (
            held_fs,
            mutation_lock,
            record_word_index,
            review_state,
            server_runtime,
            topic_carrier_considerations,
            write_advice,
        )
        from evermatter.collection_store import runtime
        from evermatter.vault_store import derivation, projector, read, rederive, relation_additions

        write_files, advise, publish = projector.Projector.run_pass, write_advice.Run.before, held_fs.publish_bytes

        def files_after_reply(this: Any) -> Any:
            if not self._files.acquire(blocking=False):
                return projector.PassReport()
            try:
                return write_files(this)
            finally:
                self._files.release()

        write_views = runtime.StoreServer._views_tick
        if not hasattr(runtime.StoreServer, "_window_stop"):
            raise AttributeError("find where a turn of the store thread stops for a request now")
        runtime.StoreServer._window_stop = lambda _thread, _minimum=None: lambda: False

        def views_after_reply(this: Any) -> float:
            """The seconds until the next turn, as the turn itself gives them."""
            if not self._views.acquire(timeout=_HELD_SECONDS):
                return _HELD_SECONDS
            try:
                return write_views(this)
            finally:
                self._views.release()

        def advice_after_rows(run: Any) -> None:
            _await_rows(run.collector.vault_root)
            advise(run)

        def stamped(*arguments: Any, prepare: Callable[[Any], None] | None = None, **more: Any) -> Any:
            def stamp(staged: Any) -> None:
                if prepare:
                    prepare(staged)
                now = time.time_ns()
                os.utime(staged.descriptor, ns=(now, now))

            return publish(*arguments, prepare=stamp, **more)

        if not hasattr(record_word_index, "JOIN_SECONDS"):
            raise AttributeError("find how long a pass over the rows waits for more commits now")
        record_word_index.JOIN_SECONDS = _JOIN_SECONDS

        for name, limits in _SHORT_LIMITS.items():
            module = importlib.import_module(f"evermatter.{name}")
            for limit in limits:
                if not hasattr(module, limit):
                    raise AttributeError(f"evermatter.{name} has no {limit}: find where the product bounds that read now")
                setattr(module, limit, ADVICE_WAIT_SECONDS)
        if not hasattr(topic_carrier_considerations, "COUNT_TTL_SECONDS"):
            raise AttributeError("find how long the count of a topic offer holds now")
        topic_carrier_considerations.COUNT_TTL_SECONDS = math.inf
        waiting_until, locked = mutation_lock.waiting_until, review_state.ReviewStateStore.locked
        mutation_lock.waiting_until = lambda deadline: waiting_until(deadline + ADVICE_WAIT_SECONDS)
        review_state.ReviewStateStore.locked = lambda store, **_limit: locked(store, timeout_seconds=ADVICE_WAIT_SECONDS)
        if not hasattr(derivation, "_estimated_pages"):
            raise AttributeError("find where derivation sizes its commits now")
        derivation._estimated_pages = lambda _writer, _seconds: derivation.BATCH_PAGES
        drain = derivation.drain

        def whole_drain(*queue: Any, deadline: float | None = None, **more: Any) -> Any:
            return drain(*queue, deadline=deadline and time.monotonic() + ADVICE_WAIT_SECONDS, **more)

        derivation.drain = whole_drain
        if not hasattr(rederive, "_derive_pieces"):
            raise AttributeError("find where a pass over every page sizes its commits now")
        pieces = rederive._derive_pieces
        rederive._derive_pieces = lambda *batch, **_limits: pieces(*batch, deadline=None, stop=None)
        if not hasattr(relation_additions, "prepare"):
            raise AttributeError("find where a save proves that no page uses its new relation now")
        relation_additions.prepare = lambda *_save: None
        source = read.page_source

        def source_after_files(reader: Any, vault_root: Path, rel: str) -> tuple[bytes, int] | None:
            leaves = reader.execute(
                "SELECT 1 FROM main.store_projection_queue q WHERE (q.from_path = ?1 OR q.path = ?1 AND q.operation = 'delete') "
                "AND NOT EXISTS (SELECT 1 FROM main.store_pages p WHERE p.path = ?1)", (rel,)).fetchone()
            return None if leaves else source(reader, vault_root, rel)

        read.page_source = source_after_files
        state, waits, derived = derivation._outcome_of, derivation._outcome_of((0, None)), derivation._outcome_of(None)
        derivation._outcome_of = lambda worst: derived if state(worst) == waits else state(worst)
        projector.Projector.run_pass = files_after_reply
        runtime.StoreServer._views_tick = views_after_reply
        write_advice.Run.before = advice_after_rows
        held_fs.publish_bytes = stamped
        for name in ("drain_vocabulary_recovery", "redrain_after_publish"):
            setattr(server_runtime, name, self._counted(getattr(server_runtime, name)))

    def _counted(self, recover: Callable[..., Any]) -> Callable[..., Any]:
        def counted(*arguments: Any, **more: Any) -> Any:
            with self._lock:
                self._recovering += 1
            try:
                return recover(*arguments, **more)
            finally:
                with self._lock:
                    self._recovering -= 1
                    self._recovered = True

        return counted

    def owed(self) -> bool:
        """Whether the vocabulary recovery works, or has not yet had the turn that each start of the server gives it."""
        with self._lock:
            return self._recovering > 0 or not self._recovered

    @asynccontextmanager
    async def reply_first(self) -> AsyncIterator[None]:
        """Write no file until the block ends. A pass or a turn that has begun finishes first."""
        await asyncio.to_thread(self._files.acquire)
        try:
            await asyncio.to_thread(self._views.acquire)
            try:
                yield
            finally:
                self._views.release()
        finally:
            self._files.release()


def _await_rows(root: Path) -> None:
    from evermatter.collection_store import connection
    from evermatter.stored_rows import reader
    from evermatter.vault_store import derivation

    def owed() -> bool:
        with closing(reader(connection.store_path(root))) as conn:
            return conn.execute(
                "SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL LIMIT 1"
            ).fetchone() is not None

    if not derivation.caught_up(owed, ADVICE_WAIT_SECONDS, may_progress=lambda: True, root=root):
        raise TimeoutError(f"the store still owes derived rows {ADVICE_WAIT_SECONDS:.0f} s after its commit")
