#!/usr/bin/env python3
"""Measure completed backup versions, including the versions under hide markers."""

from __future__ import annotations

import heapq
import json
import os
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched, groupby
from typing import Any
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


def active_cells(receiver: GrowthReceiver, listing_open: Callable[[], bool]) -> Iterator[str]:
    after = None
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
    opener: Opener, session: Session, bucket_id: str, listing_open: Callable[[], bool]
) -> Iterator[str]:
    """Discover cells even when every retained version under their prefix is hidden."""
    last_cell = ""
    for entry in iter_versions(opener, session, bucket_id, "cells/", delimiter="/", listing_open=listing_open):
        if entry["action"] != FOLDER_ACTION:
            if entry["action"] not in (UPLOAD_ACTION, HIDE_ACTION, START_ACTION):
                raise ApiError("backup cell listing contains an unknown action")
            continue
        name = entry["fileName"]
        cell = _cell_of(name)
        if cell is None or name != f"cells/{cell}/":
            continue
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
    discovered = discovery.read(backup_cells(receiver.opener, session, bucket_id, listing_open), False)
    active = discovery.read(active_cells(receiver, listing_open), True)
    candidates: list[tuple[str, bool]] = []
    more = False
    for cell, entries in groupby(heapq.merge(discovered, active), key=lambda entry: entry[0]):
        was_active = any(active for _, active in entries)
        if resume_after is not None and cell <= resume_after:
            continue
        if len(candidates) < BATCH_SIZE * MAX_BATCHES:
            candidates.append((cell, was_active))
        else:
            more = True

    def measure(cell: str) -> int | None:
        try:
            return retained_bytes(receiver.opener, session, bucket_id, cell, listing_open)
        except ApiError:
            return None

    observations: list[dict[str, str]] = []
    all_measured = True
    last_cell = resume_after
    with ThreadPoolExecutor(max_workers=SCAN_PARALLELISM) as pool:
        for group in batched(candidates, SCAN_PARALLELISM):
            if not listing_open():
                more = True
                break
            totals = pool.map(measure, (cell for cell, _ in group))
            for (cell, was_active), total in zip(group, totals, strict=True):
                last_cell = cell
                if total is None:
                    all_measured = False
                elif total > ceiling or (was_active and discovery.complete):
                    observations.append({"cell_id": cell, "retained_bytes": str(total), "ceiling_bytes": str(ceiling)})
    has_gaps = not discovery.complete or not all_measured or (more and last_cell is None)
    if more:
        return observations, has_gaps, last_cell
    return observations, has_gaps, None if discovery.complete else resume_after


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
    for batch_count, batch in enumerate(batched(observations, BATCH_SIZE), start=1):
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
