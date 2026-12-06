"""The protected executor's cleanup of owner exports (contain-cloud-controller-compromise D4, "Owner exports").

One pass ends attempts that can no longer finish or whose link ran out, removes the objects of ended attempts and
purges the `exports/` prefix of deleted cells. Substrate's attempt row is the queue: each selector is one statement
over a partial index and takes at most `SWEEP_LIMIT` rows, so a pass costs the same on a large fleet. Every call to
the storage runs outside a database transaction, and every removal is safe to repeat, so a second executor or a
crash between a removal and its stamp only repeats work. The bucket's lifecycle rule stays the backstop.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from .cloud_export_attempts import ExportAttempts
from .cloud_export_storage import ExportStorage, StorageUnavailable

logger = logging.getLogger(__name__)

# The removal of an ended attempt is overdue after five minutes, which is ten passes: the executor or the storage is unwell.
OVERDUE_GRACE_SECONDS = 300.0
PASS_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class SweepResult:
    ended: int
    removed: int
    purged: int
    # Ended attempts still holding objects past the grace, and deleted cells still holding an `exports/` prefix.
    overdue_attempts: int
    pending_cells: int


class ExportSweeper:
    def __init__(
        self, attempts: ExportAttempts, storage: ExportStorage, *, report: Callable[[SweepResult], None] = lambda _: None,
        period: float = PASS_SECONDS,
    ) -> None:
        self._attempts, self._storage, self._report, self._period = attempts, storage, report, period

    async def run_once(self) -> SweepResult:
        ended = await self._attempts.end_unpublished_due() + await self._attempts.end_published_due()
        removed: list[UUID] = []
        for export_id, cell_id in await self._attempts.unremoved():
            try:
                await self._storage.remove_key(cell_id, str(export_id))
            except StorageUnavailable:
                continue  # the next pass asks again; one unreachable key does not hold the rest
            removed.append(export_id)
        if removed:
            await self._attempts.mark_removed(removed)
        purged: list[str] = []
        for cell_id in await self._attempts.unpurged_cells():
            try:
                if await self._storage.purge_prefix(cell_id):
                    purged.append(cell_id)
            except StorageUnavailable:
                continue
        if purged:
            await self._attempts.mark_purged(purged)
        overdue_attempts, pending_cells = await self._attempts.overdue(OVERDUE_GRACE_SECONDS)
        return SweepResult(ended, len(removed), len(purged), overdue_attempts, pending_cells)

    async def run(self) -> None:
        while True:
            try:
                self._report(await self.run_once())
            except Exception as error:  # noqa: BLE001 -- a failed pass must not stop the next one.
                logger.error("export sweep failed: %s", type(error).__name__)
            await asyncio.sleep(self._period)
