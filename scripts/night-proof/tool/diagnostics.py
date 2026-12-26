"""Report readiness milestones and log events through a payload-free projection."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from evidence import label, read, write

# These literals identify the release's own log messages. The arguments and traceback can contain vault material.
MESSAGES = {
    "read door restarting in": "DoorRestarting",
    "read engine restarting in": "EngineRestarting",
    "the worker took more than": "DoorLeaseTimeout",
    "the worker ended this door's link": "DoorLinkEnded",
    "the read door's control socket could not be opened": "DoorControlBindFailed",
    "the read door's link failed": "DoorControlLinkFailed",
    "the read door does not serve": "DoorControlRefused",
    "the read door did not warm": "DoorWarmFailed",
    "the read door cannot read what it gave back": "DoorShadowOpenFailed",
    "the read door's server failed": "DoorServerFailed",
    "the read door could not have the vault's folders listed": "DoorListingFailed",
    "the read door kept no result": "DoorSettleFailed",
    "event=read_door_lease_slow": "DoorLeaseSlow",
    "disk I/O error": "SqliteIOError",
    "unable to open database file": "SqliteOpenError",
    "No space left on device": "DiskFull",
    "Read-only file system": "ReadOnlyFilesystem",
    "No such file or directory": "FileNotFoundError",
    "collection store takeover is pending": "StoreTakeoverPending",
    "the collection store could not be served": "StoreAdmissionFailed",
    "could not open the vault": "VaultOpenFailed",
    "permission denied": "PermissionError",
    "application startup complete": "ApplicationStarted",
    "shutting down": "ApplicationStopping",
    "oom-kill": "OutOfMemory",
}


def say(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def milestone(role: str, phase: str, detail: str | None = None) -> None:
    folder = os.environ.get("NIGHT27_DIAGNOSTICS")
    if folder:
        # Worker lease replies can repeat every second. Keep the latest transition for each role.
        file = Path(folder) / f"{role}.json"
        data = {"phase": phase, "detail": detail, "pid": os.getpid()}
        if read(file) != data:
            # Several link threads can finish together. Each uses its own role name.
            write(file, data)
            # The manager reads JSON from the standard output of its short probes, so nothing else may go there.
            print(f"night27 {role} {phase}" + (f" {detail}" if detail else ""), file=sys.stderr, flush=True)


def tail(path: Path, limit=65536):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - limit))
        return stream.read(limit).decode(errors="replace").splitlines()


def snapshot(service, folder: Path, reason: str) -> dict:
    try:
        status = service.status(seconds=2) if service is not None else {}
    except (OSError, ValueError):
        status = {}
    safe = {}
    for name in ("read_engine", "read_door"):
        found = status.get(name) or {}
        door = found.get("door") or {}
        safe[name] = {
            "state": label(found.get("state")), "reason": label(found.get("reason")),
            "waiting": label(door.get("waiting")), "pid": found.get("pid"),
            "restarts_by_reason": {label(key): count for key, count in (found.get("restarts_by_reason") or {}).items()},
            "last_exit": {key: label(val) if key == "reason" else val for key, val in (found.get("last_exit") or {}).items()},
        }
    stages = {name.stem: read(name) for name in sorted(folder.glob("*.json"))}
    logs = {}
    files = [folder / "service.log"]
    if service is not None:
        files += sorted((service.root / "logs").glob("*.log"))
    for number, path in enumerate(files):
        if path.is_file():
            lines = tail(path)[-30:]
            logs[f"log_{number}"] = [
                next((cls for text, cls in MESSAGES.items() if text.lower() in line.lower()), "LineRedacted")
                for line in lines
            ]
    said = {"event": reason, "status": safe, "stages": stages, "last_log_lines": logs}
    say(json.dumps(said, sort_keys=True))
    return status
