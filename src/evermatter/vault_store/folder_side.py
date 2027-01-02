"""The vault folder of a store that a command or the terminal UI serves (OpenSpec make-vault-store-canonical, D15).

A service writes each saved page to its file with the projector, and takes in what a person edited by hand with the
file watcher's sweep. A command and the terminal UI start no service, so a vault that only they use would keep its pages
out of its folder and show no edit made there. This runs the same projector and the same sweep in their process.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .. import embedded_lease
from . import mode, projector
from .importer import BOUNDARY_BUSY, Importer

if TYPE_CHECKING:
    from ..collection_store.connection import CollectionWriter

log = logging.getLogger(__name__)

#: How long the end of a command writes files. It ends as soon as nothing is left, or another process takes over.
DRAIN_SECONDS = 600.0
#: A person who works in the terminal UI sends several requests a second. One look at the folder answers them.
LOOK_AGAIN_SECONDS = 2.0
#: How long the first request of a service waits while it takes in many changed files. Its file watcher takes in the rest.
FIRST_LOOK_SECONDS = 10.0
#: How long a look goes on trying while background work of this process holds the vault, and how often it tries.
BUSY_SECONDS = 10.0
BUSY_RETRY_SECONDS = 0.05
#: When a command or the terminal UI, which nothing else can do it for, says why it takes so long.
TELL_AFTER_SECONDS = 5.0


class FolderSide:
    """Keeps the folder and the store of one vault together for as long as this process serves the store.

    A ``service`` has its own projector and file watcher. The watcher's first sweep runs beside the first requests,
    so there this looks once, before the first request.
    """

    def __init__(self, vault_root: Path, *, service: bool = False) -> None:
        self._root = Path(vault_root)
        self._importer = Importer(self._root)
        self._projector = None if service else projector.Projector(self._root)
        if self._projector is not None:
            self._projector.start()
        self._look = threading.Lock()
        self._looked_at: float | None = None

    def take_in(self) -> None:
        """Bring what a person changed in the folder into the store, before a request reads or saves.

        A failure costs only the edit's visibility: the request goes on, and the next look tries again.
        """
        with self._look:
            if self._looked_at is not None and (
                    self._projector is None or time.monotonic() - self._looked_at < LOOK_AGAIN_SECONDS):
                return
            service = self._projector is None
            slow = threading.Timer(TELL_AFTER_SECONDS, log.warning, (
                "taking in the files that changed in the vault folder; with many files this takes minutes",))
            slow.daemon = True
            if not service:
                slow.start()
            try:
                self._sweep(time.monotonic() + FIRST_LOOK_SECONDS if service else None)
            except Exception:  # noqa: BLE001 - an edit that cannot be read now must not refuse the person's request
                log.warning("changes in the vault folder could not be taken in; the next request tries again",
                            exc_info=True)
            finally:
                slow.cancel()
            self._looked_at = time.monotonic()

    def _sweep(self, settle_until: float | None) -> None:
        """Take the changes in, and try again while the vault is busy.

        A commit here never waits for the vault boundary: it gives way at once to a job that holds it, such as the
        work that a starting service does. Nothing else looks before this request is answered, so it asks again.
        """
        give_up = settle_until
        settled = left = 0
        while True:
            busy: projector.BoundaryBusy | None = None
            try:
                report = self._importer.sweep(upkeep=False, settle_until=settle_until)
                settled, left = settled + report.settled, len(report.unjudged)
            except projector.BoundaryBusy as error:
                busy = error
            if give_up is None:
                give_up = time.monotonic() + BUSY_SECONDS
            if busy is None and BOUNDARY_BUSY not in report.unjudged.values():
                break
            if time.monotonic() >= give_up:
                if busy is not None:
                    raise busy
                break
            time.sleep(BUSY_RETRY_SECONDS)
        if settled or left:
            log.info("took in %d change(s) from the vault folder and left %d file(s)", settled, left)

    def stop(self) -> None:
        """Write what is saved and not yet in the folder. What a kill or a peer cuts short stays queued."""
        if self._projector is not None:
            self._projector.stop(drain=DRAIN_SECONDS)


def write_owner_step(vault_root: Path, writer: CollectionWriter) -> None:
    """Write the files of what an offline owner's step just saved, in a vault that brings its own coordinator.

    Such a vault may have no service to do it later. With a configured coordinator the service writes them.
    """
    if not embedded_lease.shares_lease():
        return
    try:
        projector.drain(vault_root, writer)
    except Exception:  # noqa: BLE001 - the save is durable, and the next process of any kind writes what is queued
        log.warning("saved pages wait for the next Evermatter process to write their files", exc_info=True)


def of(vault_root: Path, *, service: bool = False) -> FolderSide | None:
    """The folder side of a vault in store mode, or None: the files of any other vault are its pages."""
    return FolderSide(vault_root, service=service) if mode.store_mode_active(vault_root) else None
