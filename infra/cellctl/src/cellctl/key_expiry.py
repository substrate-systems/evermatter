"""make-cloud-cells-operator-resistant D2: when the platform copies of a deleted cell's keys expire.

The date is a forecast, `keys_expire_at`: the latest end among the deployed backup stores' windows. A window
that the provider enforces counts from the cell's last live key (`last_live_key`). The locked cell-data
bucket's window depends on the purge job, so it counts from the hide that cellctl's own listing observed
(`observed_hide`). Unknown stays unknown: an unobserved window, a cell in the founder bucket, which has no
source, two sources for one store, and a source that was too old at the last live key all leave the date empty.

Every window already includes the provider's delay: the render adds it when it writes the sources.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

logger = logging.getLogger("cellctl")

# The protocol that the chart's `keyRetentionSources` schema declares: the closed sets that this code reads.
CONTROL_DATABASE = "control_database"
CLUSTER_DATASTORE = "cluster_datastore"
OBJECT_VERSIONS = "object_versions"
LAST_LIVE_KEY = "last_live_key"
OBSERVED_HIDE = "observed_hide"
# The bucket an `object_versions` source describes: the locked bucket of a new cell. The founder bucket that an
# old cell keeps (`manifests.backup_store`) never deletes a hidden version, so it has no source.
CELL_DATA_BUCKET = "cell_data"
# A source that is never counted: stamped into the retained inventory at the last live key (see below).
STALE = "stale"


@dataclass(frozen=True)
class _Source:
    kind: str
    starts: str
    seconds: int


def backup_expiry(inventory: list, *, last_live_key: datetime, legacy_store: bool,
                  hidden_at: datetime | None) -> datetime | None:
    """Forecast the cell's backup window from its own retained source."""
    if legacy_store:
        return None
    object_entries = [
        entry for entry in inventory if isinstance(entry, dict) and entry.get("kind") == OBJECT_VERSIONS
    ]
    if len(object_entries) != 1 or (source := _read(object_entries[0], last_live_key)) is None:
        return None
    try:
        return _window_end(source, last_live_key, hidden_at)
    except OverflowError:
        return None


def _window_end(source: _Source, last_live_key: datetime, hidden_at: datetime | None) -> datetime | None:
    start = hidden_at if source.starts == OBSERVED_HIDE else last_live_key
    return start + timedelta(seconds=source.seconds) if start is not None else None


def retained_inventory(sources: list, last_live_key: datetime, max_age_seconds: int | None) -> list:
    """What the deletion record retains: each deployed source as configured, plus `stale: true` on one whose
    observation was older than the maximum age at the last live key. The age is checked here once, and the
    stamp keeps the verdict, so a later change of the maximum age cannot turn an unknown date into a known one.
    Without a maximum age no source can be called fresh. Entries that carry no readable observation time
    stay as they are; the forecast reads them as unknown."""

    inventory = []
    for source in sources:
        observed = _observed_at(source)
        if observed is not None and (max_age_seconds is None or (last_live_key - observed).total_seconds() > max_age_seconds):
            logger.error("cellctl: retention source %r was observed at %s, older than the maximum age at the last live "
                         "key; keys_expire_at stays unknown", source.get("source"), observed.isoformat())
            source = {**source, STALE: True}
        inventory.append(source)
    return inventory


def key_expiry(inventory: list, *, last_live_key: datetime, legacy_store: bool,
               hidden_at: datetime | None, absent_at: datetime | None) -> datetime | None:
    """The forecast, or None while a window is unknown. `legacy_store` says that the cell's backups live in the
    founder bucket, so the date stays unknown for good. `hidden_at` and `absent_at` are cellctl's recorded
    listings of the cell's backup prefix: the newest hide marker once no current file remained, and the first
    listing with no file version. A listing that finds no version meets the cell-data window, so it needs no hide
    to end it."""

    if legacy_store:
        return None
    # Two sources for one store leave unknown which window the deployment meant.
    sources: dict[str, _Source] = {}
    ends: list[datetime] = []
    try:
        for entry in inventory:
            source = _read(entry, last_live_key)
            if source is None or source.kind in sources:
                return None
            sources[source.kind] = source
            if (end := _window_end(source, last_live_key, hidden_at)) is not None:
                ends.append(end)
        own = sources.get(OBJECT_VERSIONS)
        if own is None or not {CONTROL_DATABASE, CLUSTER_DATASTORE} <= sources.keys():
            return None
        if own.starts == OBSERVED_HIDE and hidden_at is None and absent_at is None:
            return None
        return max(ends)
    except OverflowError:
        return None


def _observed_at(source: object) -> datetime | None:
    if not isinstance(source, dict) or not isinstance(source.get("observed_at"), str):
        return None
    try:
        observed = datetime.fromisoformat(source["observed_at"])
    except ValueError:
        return None
    return observed if observed.tzinfo is not None and observed.utcoffset() is not None else None


def _read(entry: object, last_live_key: datetime) -> _Source | None:
    """One source if it is complete and fresh; None otherwise, which makes the whole forecast unknown."""

    if not isinstance(entry, dict) or entry.get(STALE):
        return None
    kind, starts, name, seconds = entry.get("kind"), entry.get("starts"), entry.get("source"), entry.get("retention_seconds")
    observed = _observed_at(entry)
    if kind not in (CONTROL_DATABASE, CLUSTER_DATASTORE, OBJECT_VERSIONS):
        return None
    if starts not in (LAST_LIVE_KEY, OBSERVED_HIDE) or (starts == OBSERVED_HIDE and kind != OBJECT_VERSIONS):
        return None
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        return None
    if observed is None or observed > last_live_key or type(seconds) is not int or seconds < 0:
        return None
    if kind == OBJECT_VERSIONS and entry.get("bucket") != CELL_DATA_BUCKET:
        return None
    return _Source(kind, starts, seconds)
