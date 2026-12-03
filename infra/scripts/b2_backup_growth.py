#!/usr/bin/env python3
"""Measure completed backup versions, including the versions under hide markers."""

from __future__ import annotations

import heapq
import json
import os
import sys
import time
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from typing import Any, TypeVar
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from b2_key_watcher import (
    FILE_PAGE_SIZE,
    HIDE_ACTION,
    MAX_RETAINED_BYTES,
    START_ACTION,
    UPLOAD_ACTION,
    ApiError,
    ConfigError,
    Opener,
    Session,
    _call_json,
    _cell_of,
    authorize,
    default_opener,
    iter_versions,
    parse_alert_url,
    parse_pinned_set,
    receiver_capability,
)

# The provider uses this action for a virtual directory in a delimiter listing.
FOLDER_ACTION = "folder"
# These bounds are part of the backup growth report contract in OpenSpec.
BATCH_SIZE = 1_000
MAX_BATCHES = 20
SCAN_PARALLELISM = 32
SCAN_SECONDS = 8 * 60  # Leave time to send the bounded report before its 15-minute lease expires.
Item = TypeVar("Item")


def _batches(items: Iterable[Item], size: int) -> Iterator[tuple[Item, ...]]:
    source = iter(items)
    while batch := tuple(islice(source, size)):
        yield batch


@dataclass(frozen=True)
class GrowthReceiver:
    opener: Opener
    url: str
    run_id: str

    def send(self, action: str, **fields: Any) -> dict[str, Any]:
        data = {"schema_version": 1, "run_id": self.run_id, "action": action, **fields}
        request = urllib.request.Request(
            self.url, data=json.dumps(data, separators=(",", ":")).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        response = _call_json(self.opener, request)
        if response.get("success") is not True:
            raise ApiError("growth report was refused")
        return response


def _receiver_url(raw_url: str) -> str:
    parsed = urlsplit(parse_alert_url(raw_url))
    token = receiver_capability(raw_url)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigError("the growth receiver needs a plain HTTPS alert URL")
    return urlunsplit((parsed.scheme, parsed.netloc, f"/api/exomem/backup-growth/{token}", "", ""))


def _valid_cell(cell: object) -> bool:
    return isinstance(cell, str) and _cell_of(f"cells/{cell}/") == cell


def active_cells(receiver: GrowthReceiver, after: str | None, listing_open: Callable[[], bool]) -> Iterator[str]:
    while listing_open():
        response = receiver.send("active", after=after)
        cells = response.get("cells")
        if not isinstance(cells, list) or len(cells) > BATCH_SIZE:
            raise ApiError("active growth state is unreadable")
        for cell in cells:
            if not _valid_cell(cell) or (after is not None and cell <= after):
                raise ApiError("active growth state did not advance")
            yield cell
            after = cell
        next_after = response.get("next_after")
        if next_after is None and "next_after" in response:
            return
        if not cells or next_after != after:
            raise ApiError("active growth state has an invalid cursor")
    raise ApiError("active growth listing reached its deadline")


def backup_cells(
    opener: Opener, session: Session, bucket_id: str, after: str | None, listing_open: Callable[[], bool]
) -> Iterator[str]:
    """Discover cells even when every retained version under their prefix is hidden."""
    last_cell = ""
    start_name = f"cells/{after}/" if after is not None else None
    for entry in iter_versions(opener, session, bucket_id, "cells/", delimiter="/", start_name=start_name,
                               listing_open=listing_open):
        if entry["action"] != FOLDER_ACTION:
            if entry["action"] not in (UPLOAD_ACTION, HIDE_ACTION, START_ACTION):
                raise ApiError("backup cell listing contains an unknown action")
            continue
        name = entry["fileName"]
        cell = _cell_of(name)
        if cell is None or name != f"cells/{cell}/":
            continue
        if cell == after:
            continue
        if after is not None and cell < after:
            raise ApiError("backup cell listing went before its start")
        if cell <= last_cell:
            raise ApiError("backup cell listing did not advance")
        last_cell = cell
        yield cell


def retained_bytes(
    opener: Opener, session: Session, bucket_id: str, cell: str, listing_open: Callable[[], bool]
) -> int:
    """Return a total only once the provider ends the complete prefix listing."""
    prefix = f"cells/{cell}/"
    total = 0
    last_order = ("", 0)
    tied_ids: set[str] = set()
    for entry in iter_versions(opener, session, bucket_id, prefix, listing_open=listing_open):
        name = entry["fileName"]
        if not name.startswith(prefix):
            raise ApiError("backup listing left its cell prefix")
        action = entry["action"]
        if action in (HIDE_ACTION, START_ACTION):
            continue
        size = entry.get("contentLength")
        file_id = entry.get("fileId")
        if action != UPLOAD_ACTION or type(size) is not int or size < 0 or not isinstance(file_id, str) or not file_id:
            raise ApiError("backup version size is unknown")
        # B2 lists versions by name, newest first. Only versions tied at this position need an ID check.
        order = name, -entry["uploadTimestamp"]
        if order < last_order:
            raise ApiError("backup version listing did not advance")
        if order != last_order:
            tied_ids.clear()
            last_order = order
        if file_id in tied_ids:
            raise ApiError("backup version was listed twice")
        if len(tied_ids) == FILE_PAGE_SIZE:
            raise ApiError("too many backup versions share one name and upload time")
        tied_ids.add(file_id)
        total += size
        if total > MAX_RETAINED_BYTES:
            raise ApiError("backup size exceeds the report range")
    return total


@dataclass
class Discovery:
    complete: bool = True

    def read(self, cells: Iterator[str], active: bool) -> Iterator[tuple[str, bool]]:
        try:
            for cell in cells:
                yield cell, active
        except ApiError:
            self.complete = False


def scan(
    receiver: GrowthReceiver, session: Session, bucket_id: str, ceiling: int,
    resume_after: str | None, listing_open: Callable[[], bool]
) -> tuple[list[dict[str, str]], bool, str | None]:
    """Measure a bounded window. Only explicit, complete observations may clear a cell."""
    discovery = Discovery()
    discovered = discovery.read(backup_cells(receiver.opener, session, bucket_id, resume_after, listing_open), False)
    active = discovery.read(active_cells(receiver, resume_after, listing_open), True)
    limit = BATCH_SIZE * MAX_BATCHES

    def measure(cell: str) -> int | None:
        try:
            return retained_bytes(receiver.opener, session, bucket_id, cell, listing_open)
        except ApiError:
            return None

    pending: deque[tuple[str, Future[int | None]]] = deque()
    measurements: dict[str, int | None] = {}
    previously_active: set[str] = set()
    last_cell = resume_after
    resume_cell = resume_after
    processed = 0
    more = False
    with ThreadPoolExecutor(max_workers=SCAN_PARALLELISM) as pool:
        for cell, was_active in heapq.merge(discovered, active):
            if cell == last_cell:
                if was_active:
                    previously_active.add(cell)
                continue
            if processed == limit or not listing_open():
                more = True
                break
            if len(pending) == SCAN_PARALLELISM:
                measured_cell, future = pending.popleft()
                measurements[measured_cell] = future.result()
                if not listing_open():
                    more = True
                    break
            if was_active:
                previously_active.add(cell)
            # Start work before pulling the next prefix, since that can require another page.
            pending.append((cell, pool.submit(measure, cell)))
            last_cell = cell
            if discovery.complete:
                resume_cell = cell
            processed += 1
        for cell, future in pending:
            measurements[cell] = future.result()
    more = more or not listing_open() or not discovery.complete
    observations = [
        {"cell_id": cell, "retained_bytes": str(total), "ceiling_bytes": str(ceiling)}
        for cell, total in measurements.items()
        if total is not None and (total > ceiling or (discovery.complete and cell in previously_active))
    ]
    has_gaps = not discovery.complete or None in measurements.values() or (more and resume_cell is None)
    return observations, has_gaps, resume_cell if more else None


def run(environ: Mapping[str, str], opener: Opener) -> int:
    watch = parse_pinned_set(environ.get("KEY_WATCHER_PINNED_SET", "")).deletions
    ceiling = watch.backup_growth_ceiling_bytes if watch is not None else None
    if watch is None or ceiling is None:
        print("backup growth: disabled")
        return 0
    receiver = GrowthReceiver(opener, _receiver_url(environ.get("KEY_WATCHER_ALERT_URL", "")), str(uuid4()))
    key_id, key = environ.get(watch.backup_key_id_env), environ.get(watch.backup_key_env)
    if not key_id or not key:
        raise ConfigError("the backup growth listing credential is missing")

    session = authorize(opener, key_id, key)
    opened = receiver.send("open")
    resume_after = opened.get("resume_after")
    if "resume_after" not in opened or (resume_after is not None and not _valid_cell(resume_after)):
        raise ApiError("the growth receiver returned an invalid resume prefix")
    prior_gaps = opened.get("prior_gaps")
    if type(prior_gaps) is not bool:
        raise ApiError("the growth receiver returned invalid coverage")
    deadline = time.monotonic() + SCAN_SECONDS

    def listing_open() -> bool:
        return time.monotonic() < deadline

    observations, has_gaps, resume_after = scan(
        receiver, session, watch.backup_bucket_id, ceiling, resume_after, listing_open,
    )
    has_gaps = has_gaps or prior_gaps
    complete = resume_after is None and not has_gaps
    observed_through = datetime.now(UTC).isoformat()
    batch_count = 0
    for batch_count, batch in enumerate(_batches(observations, BATCH_SIZE), start=1):
        receiver.send("batch", ordinal=batch_count, observations=batch)
    result = receiver.send("accept", batch_count=batch_count, complete=complete, has_gaps=has_gaps,
                           resume_after=resume_after, observed_through=observed_through)
    crossed = result.get("crossed_count")
    if type(crossed) is not int or not 0 <= crossed <= len(observations):
        raise ApiError("the growth receiver did not confirm the report")
    print(f"backup growth: {'complete' if complete else 'incomplete'} report accepted")
    return int(not complete or any(int(observation["retained_bytes"]) > ceiling for observation in observations))


def main() -> int:
    try:
        return run(os.environ, default_opener())
    except ConfigError:
        print("backup growth: configuration invalid", file=sys.stderr)
        return 2
    except ApiError:
        print("backup growth: coverage or report unavailable", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - public logs must never include a credential or object name.
        print(f"backup growth: unexpected {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
