"""The protected executor's cleanup of owner exports (contain-cloud-controller-compromise D4, "Owner exports").

One pass ends attempts that can no longer finish or whose link ran out, removes the objects of ended attempts and
purges the `exports/` prefix of deleted cells. Substrate's attempt row is the queue: each selector scans its
partial index until it finds at most `SWEEP_LIMIT` due rows. Every call to the storage runs outside a database
transaction, and every removal is safe to repeat, so a second executor or a crash between a removal and its stamp
only repeats work. The bucket's lifecycle rule stays the backstop.
"""

from __future__ import annotations

import asyncio
import logging
import time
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
        # One process's memory of removals that storage refused. The cap is the same overdue grace whose count the
        # pass already reports, so no operator setting is needed for the queue to keep moving.
        self._removal_backoff: dict[UUID, tuple[int, float]] = {}
        self._clock = time.monotonic

    def _backed_off(self, now: float) -> list[UUID]:
        for export_id, (_, eligible_at) in list(self._removal_backoff.items()):
            if now >= eligible_at:
                del self._removal_backoff[export_id]
        return [export_id for export_id, (_, eligible_at) in self._removal_backoff.items() if now < eligible_at]

    def _failed_removal(self, export_id: UUID, now: float) -> None:
        failures, _ = self._removal_backoff.get(export_id, (0, 0.0))
        failures += 1
        delay = min(self._period * 2 ** (failures - 1), OVERDUE_GRACE_SECONDS)
        self._removal_backoff[export_id] = (failures, now + delay)

    async def run_once(self) -> SweepResult:
        ended = await self._attempts.end_unpublished_due() + await self._attempts.end_published_due()
        removed: list[UUID] = []
        now = self._clock()
        for export_id, cell_id in await self._attempts.unremoved(excluding=self._backed_off(now)):
            try:
                await self._storage.remove_key(cell_id, str(export_id))
            except StorageUnavailable:
                # Back off the key that failed, then pass its id to the next selector: newer removals do not wait
                # behind it. A restart loses only this timing, never the removal itself, because the row is unmarked.
                self._failed_removal(export_id, now)
                continue
            self._removal_backoff.pop(export_id, None)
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
