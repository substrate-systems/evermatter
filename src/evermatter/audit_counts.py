"""Dated default audit counts in private derived state."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from . import access, request_budget, serving_vault, state_paths
from .audit import ALL_CATEGORIES, AuditReport

STEM = "audit-counts"
FILENAME = f"{STEM}.json"
_VERSION = 2
# Two records with at most one integer per implemented check fit comfortably here.
_MAX_BYTES = 16_384


@dataclass(frozen=True)
class Measurement:
    vault: str
    started_at: dt.datetime
    finished_at: dt.datetime
    counts: dict[str, int | None]
    #: Whether every check ran to its end. A check that ran may still have no count, such as one without its index.
    every_check_ran: bool
    #: How many folders, pages and schema files no check could read. The counts leave them out.
    unreadable_inputs: int = 0

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "counts": dict(self.counts),
            "every_check_ran": self.every_check_ran,
            "unreadable_inputs": self.unreadable_inputs,
        }

    @classmethod
    def from_report(cls, vault: str, started_at: dt.datetime, report: AuditReport) -> Measurement | None:
        coverage = (report.metadata or {}).get("coverage", {})
        checks = coverage.get("checks", {})
        if checks.keys() != set(ALL_CATEGORIES):
            return None
        counts = {name: check["count"] for name, check in checks.items()}
        finished_at = dt.datetime.now(dt.UTC)
        if finished_at < started_at or all(count is None for count in counts.values()):
            return None
        every_check_ran = all(check["status"] not in ("skipped", "interrupted") for check in checks.values())
        return cls(vault, started_at, finished_at, counts, every_check_ran,
                   coverage.get("unreadable_inputs", {}).get("count", 0))


@dataclass(frozen=True)
class History:
    latest_attempt: Measurement | None = None
    last_full_pass: Measurement | None = None

    def with_measurement(self, measurement: Measurement) -> History:
        latest, full = self.latest_attempt, self.last_full_pass
        if latest is None or latest.started_at < measurement.started_at:
            latest = measurement
        if measurement.every_check_ran and (full is None or full.started_at < measurement.started_at):
            full = measurement
        return History(latest, full)

    def as_dict(self) -> dict:
        return {
            "latest_attempt": self.latest_attempt.as_dict() if self.latest_attempt is not None else None,
            "last_full_pass": self.last_full_pass.as_dict() if self.last_full_pass is not None else None,
        }


class BoundResult(dict):
    """An audit result with private evidence for the final release boundary."""

    def __init__(self, value: dict, vault: str, measurement: Measurement | None = None):
        super().__init__(value)
        self.vault = vault
        self.measurement = measurement


def unavailable() -> dict:
    return {"status": "unavailable", **History().as_dict()}


def _rules_binding(vault_root: Path) -> str:
    """Identify the access rules by their bytes, and each governance rule file and rule folder by when it was written.

    The times also tell a rule file or a rule folder that went away and came back during one pass. The governance folder
    itself is left out, because a receipt creates a folder in it, and so is the device number, as below.
    """
    from .governance import policy

    folders, files = policy.files_stamp(vault_root)
    written: list[object] = [(name, mtime, ctime, inode) for name, mtime, ctime, _size, _device, inode in files]
    written.extend(folder[1:] if isinstance(folder, tuple) else folder for folder in folders)
    try:
        info = access.access_config_path(vault_root).stat()
        written.append(("", info.st_mtime_ns, info.st_ctime_ns, info.st_ino))
    except FileNotFoundError:
        pass
    return hashlib.sha256(f"{access.policy_fingerprint(vault_root)}:{written}".encode()).hexdigest()


def vault_binding(vault_root: Path) -> str | None:
    """Identify the vault at this path and the rules for its pages without walking it or waiting for the store.

    Those rules decide which pages the counts leave out. So counts from before they changed are not of this vault.
    """
    from .collection_store import connection

    request_budget.checkpoint()
    try:
        root = vault_root.stat()
        if not stat.S_ISDIR(root.st_mode) or not root.st_ino:
            return None
        # The device number is left out: a filesystem can get another one at each boot, and the counts outlive a boot.
        key = f"{state_paths.vault_state_key(vault_root)}:{_rules_binding(vault_root)}"
        path = connection.store_path(vault_root)
        try:
            store = path.lstat()
        except FileNotFoundError:
            # A files-only vault has no UUID. Replacing its root entries also invalidates the history.
            return f"{key}:files:{root.st_ino}:{root.st_mtime_ns}:{root.st_ctime_ns}"
        if not stat.S_ISREG(store.st_mode) or not store.st_ino:
            return None
        store_id = serving_vault.valid_vault_id(serving_vault.read_store_id(vault_root, busy_timeout_ms=0))
        request_budget.checkpoint()
        current = path.lstat()
        current_root = vault_root.stat()
        if (store_id is None or (store.st_dev, store.st_ino) != (current.st_dev, current.st_ino)
                or (root.st_dev, root.st_ino) != (current_root.st_dev, current_root.st_ino)):
            return None
        return f"{key}:store:{store_id}"
    except (OSError, ValueError):
        return None


def _parse_measurement(value: object, vault: str, now: dt.datetime) -> Measurement | None:
    if value is None:
        return None
    # nosemgrep: ep-word-set -- The measurement format declares these exact fields.
    if not isinstance(value, dict) or value.keys() != {
        "started_at", "finished_at", "counts", "every_check_ran", "unreadable_inputs",
    }:
        raise ValueError("invalid audit measurement shape")
    started, finished = (dt.datetime.fromisoformat(value[key]) for key in ("started_at", "finished_at"))
    if (started.utcoffset() != dt.timedelta(0) or finished.utcoffset() != dt.timedelta(0)
            or not started <= finished <= now):
        raise ValueError("invalid audit measurement interval")
    counts = value["counts"]
    if (not isinstance(counts, dict) or counts.keys() != set(ALL_CATEGORIES)
            or all(count is None for count in counts.values())
            or any(count is not None and (type(count) is not int or count < 0) for count in counts.values())):
        raise ValueError("invalid audit measurement counts")
    ran, unreadable = value["every_check_ran"], value["unreadable_inputs"]
    if type(ran) is not bool or type(unreadable) is not int or unreadable < 0:
        raise ValueError("invalid audit measurement coverage")
    return Measurement(vault, started, finished, counts, ran, unreadable)


def read(vault_root: Path, vault: str | None) -> History:
    """Read a small regular file without creating state or waiting on the refresh."""
    if vault is None:
        return History()
    try:
        path = state_paths.vault_state_dir(vault_root) / FILENAME
        if path.is_symlink():
            return History()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_BYTES:
                return History()
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            return History()
        payload = json.loads(raw)
        if (not isinstance(payload, dict)
                or payload.keys() != {"version", "vault", "latest_attempt", "last_full_pass"}  # nosemgrep: ep-word-set -- Versioned state fields.
                or type(payload["version"]) is not int or payload["version"] != _VERSION
                or payload["vault"] != vault):
            return History()
        now = dt.datetime.now(dt.UTC)
        latest = _parse_measurement(payload["latest_attempt"], vault, now)
        full = _parse_measurement(payload["last_full_pass"], vault, now)
        if full is not None and (not full.every_check_ran or latest is None
                                 or full.started_at > latest.started_at):
            return History()
        if latest is not None and latest.every_check_ran and latest != full:
            return History()
        return History(latest, full)
    except (OSError, ValueError, TypeError, RecursionError):
        return History()


def record(vault: str, history: History) -> dict:
    return {"version": _VERSION, "vault": vault, **history.as_dict()}
