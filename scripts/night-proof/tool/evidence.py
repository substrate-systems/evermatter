"""Private correlation records and a countable journal of completed judge rows."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

PAGE, RECORD, SEARCH, RECALL, REST = (
    "read_memory", "record_memory", "ask_memory", "activate_context", "activate_context_rest",
)
COMMANDS = (PAGE, RECORD, SEARCH, RECALL, REST)
PRIMARY = COMMANDS[:2]
JUDGE = 2
TARGET, DISTINCT = 1050, 100
HEADER = b"x-night27-attempt"
CLASSES = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:+-]{0,95}\Z")
TOKEN = re.compile(rb"[0-9a-f]{32}\Z")


def label(value):
    if value is None:
        return None
    return value if isinstance(value, str) and CLASSES.fullmatch(value) else "unclassified"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def write(path: Path, value) -> None:
    temp = path.with_suffix(".new")
    temp.write_text(encoded(value) + "\n")
    temp.replace(path)


def read(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def events(work: Path):
    file = work / "asked.jsonl"
    if file.exists():
        with file.open() as stream:
            for line in stream:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue


def append(work: Path, entry) -> None:
    # Each lane writes one complete line in one append. Preserve prior lines after an interrupted write.
    with (work / "asked.jsonl").open("ab", buffering=0) as stream:
        stream.write(b"\n" + encoded(entry).encode() + b"\n")


def entries(work: Path, key: str):
    latest = {}
    for entry in events(work):
        if entry.get("key") == key:
            latest[entry["attempt"]] = entry
    return latest


def full(row):
    return row.get("judge") == JUDGE and row.get("whole") == 1 and row.get("verdict") in ("same", "differs")


def unjudged(row):
    """The two replies differed, and the store changed between them, so the judge could not say whose fault it is."""
    return "store_moved" in (row.get("reason"), row.get("verdict"))


def selected(rows):
    # A transport retry of the same slot adds no credit. Preserve a whole row if a later retry is incomplete.
    slots = {}
    for row in rows:
        slot = row["command"], row["request"], row["repeat"]
        prior = slots.get(slot)
        if prior is None or full(row) and prior.get("verdict") != "differs" or not full(prior):
            slots[slot] = row
    return list(slots.values())


def totals(rows, command):
    compared = [row for row in rows if row["command"] == command and full(row)]
    return len(compared), len({row["request"] for row in compared})


def row_for(rows, copy, version, command):
    if not copy:
        return None
    row = rows.execute(
        "SELECT judge, whole, verdict, reason, classes, blocks, worker_ms, door_ms, first_verdict, first_classes"
        " FROM reads WHERE copy = ? AND release = ? AND judge = ? AND command = ?"
        " AND retry_of IS NULL AND NOT canary",
        (copy, version, JUDGE, command),
    ).fetchone()
    if row is None:
        return None
    judge, whole, verdict, reason, classes, blocks, worker, door, first, first_classes = row
    return dict(judge=judge, whole=whole, verdict=label(verdict), reason=label(reason),
                classes=[label(cls) for cls in json.loads(classes or "[]")], blocks=bool(blocks),
                worker_ms=worker, door_ms=door, first_verdict=label(first),
                first_classes=[label(cls) for cls in json.loads(first_classes or "[]")])


def recover(work: Path, shadow: Path, key: str, version: str) -> int:
    """After the service stops, recover committed originals whose caller was interrupted."""
    if not shadow.is_file():
        return 0
    recovered = 0
    with sqlite3.connect(f"{shadow.as_uri()}?mode=ro", uri=True, timeout=2) as rows:
        for attempt, old in entries(work, key).items():
            if old.get("finished") and old.get("judge") == JUDGE:
                continue
            link = read(work / "links" / f"{attempt}.json", {})
            found = row_for(rows, link.get("copy"), version, old["command"])
            if found:
                append(work, {**old, **found, "finished": True})
                recovered += 1
    return recovered
