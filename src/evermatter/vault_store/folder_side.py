"""The vault folder of a store that a command or the terminal UI serves (OpenSpec make-vault-store-canonical, D15).

A service writes each saved page to its file with the projector, and takes in what a person edited by hand with the
file watcher's sweep. A command and the terminal UI start no service, so a vault that only they use would keep its pages
out of its folder and show no edit made there. This runs the same projector and the same sweep in their process.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .. import embedded_lease
from . import mode, projector
from .importer import Importer

if TYPE_CHECKING:
    from ..collection_store.connection import CollectionWriter
    from ..writer_lease import LeaseManager

log = logging.getLogger(__name__)

#: How long the end of a command writes files. It ends as soon as nothing is left, or another process takes over.
DRAIN_SECONDS = 600.0
#: A person who works in the terminal UI sends several requests a second. One look at the folder answers them.
LOOK_AGAIN_SECONDS = 2.0


class FolderSide:
    """Keeps the folder and the store of one vault together for as long as this process serves the store.

    A ``service`` has its own projector and file watcher. The watcher's first sweep runs beside the first requests,
    so there this looks once, before the first request.
    """

    def __init__(self, vault_root: Path, manager: LeaseManager, *, service: bool = False) -> None:
        self._root, self._manager = Path(vault_root), manager
        self._bookkeeping = projector.store_thread_runner(self._root, operation="vault_store_import")
        self._importer = Importer(self._root, run=self._in_turn)
        self._projector = None if service else projector.Projector(self._root)
        if self._projector is not None:
            self._projector.start()
        self._look = threading.Lock()
        self._looked_at: float | None = None

    def _in_turn(self, work: Callable[[CollectionWriter], None]) -> None:
        # A person's edit is no background work: another local process gives it the lease, as it does for a save.
        with self._manager.peer_request():
            self._bookkeeping(work)

    def take_in(self) -> None:
        """Bring what a person changed in the folder into the store, before a request reads or saves.

        A failure costs only the edit's visibility: the request goes on, and the next look tries again.
        """
        with self._look:
            if self._looked_at is not None and (
                    self._projector is None or time.monotonic() - self._looked_at < LOOK_AGAIN_SECONDS):
                return
            try:
                report = self._importer.sweep(upkeep=False)
                if report.settled or report.unjudged:
                    log.info("took in %d change(s) from the vault folder and left %d file(s)",
                             report.settled, len(report.unjudged))
            except Exception:  # noqa: BLE001 - an edit that cannot be read now must not refuse the person's request
                log.warning("changes in the vault folder could not be taken in; the next request tries again",
                            exc_info=True)
            self._looked_at = time.monotonic()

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


def of(vault_root: Path, manager: LeaseManager, *, service: bool = False) -> FolderSide | None:
    """The folder side of a vault in store mode, or None: the files of any other vault are its pages."""
    return FolderSide(vault_root, manager, service=service) if mode.store_mode_active(vault_root) else None
