"""Host-local state of each connected source: its run state, the items kept once and its refresh lock.

A refresh, scheduled or asked for, records what it did here, never in the vault, so a refresh that finds nothing new
leaves the vault unchanged (OpenSpec `connected-sources`, design D3 and D4). The state lives under the service's state
directory, as the import filer's records do, one small file per connection and kind. A connection is one provider:
a vault connects one account of a provider to one collection.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import private_state

STORE = "connected-sources"
STATE_VERSION = 1
#: The most provider digests of invalid items kept per connection; the oldest go first.
INVALID_CAP = 10_000
#: The newest kept files whose import skip tally is remembered, so a tally read twice is added once.
_COUNTED_CAP = 256
#: The imports still running when their refresh answered, whose skip tally a later refresh adds.
_PENDING_CAP = 32
#: Serialises each read-modify-write of a state file in this process; one serving process owns a vault's state.
_WRITE = threading.Lock()


def now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stem(provider: str) -> str:
    # A provider key is pack data with no filename rule of its own, so the file is named by its digest.
    return hashlib.sha256(provider.encode("utf-8")).hexdigest()[:24]


def _store(vault_root: Path) -> Path:
    """The store, created owner-only: for a write."""
    return private_state.store(Path(vault_root), STORE)


def _where(vault_root: Path) -> Path:
    """The store's path, created by no one: a read, such as a query's coverage, writes nothing."""
    from . import state_paths

    return state_paths.vault_state_dir(Path(vault_root)) / STORE


def read(vault_root: Path, provider: str, kind: str) -> dict[str, Any] | None:
    """The connection's record of `kind`, or None when it has none or it cannot be read."""
    try:
        path = _where(vault_root) / f"{_stem(provider)}.{kind}.json"
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = isinstance(document, dict) and document.get("provider") == provider
    return document if ok else None


def write(vault_root: Path, provider: str, kind: str, record: dict[str, Any]) -> None:
    store = _store(vault_root)
    private_state.write_record(store, f"{_stem(provider)}.{kind}", {**record, "provider": provider},
                               temp_suffix=".tmp", durable=True)
    private_state.sync_directory(store)


def remove(vault_root: Path, provider: str, kind: str) -> None:
    with _WRITE:
        private_state.remove(_where(vault_root) / f"{_stem(provider)}.{kind}.json")


def update(vault_root: Path, provider: str, kind: str,
           change: Callable[[dict[str, Any]], bool | None]) -> dict[str, Any]:
    """Read the record (empty when absent), let `change` edit it in place and write it; False from `change` skips the write."""
    with _WRITE:
        record = read(vault_root, provider, kind) or {"version": STATE_VERSION}
        if change(record) is not False:
            write(vault_root, provider, kind, record)
        return record


def records(vault_root: Path, kind: str) -> list[dict[str, Any]]:
    """Every connection's record of `kind` on this host."""
    try:
        store = _where(vault_root)
    except (OSError, ValueError):
        return []
    found = []
    for path in sorted(store.glob(f"*.{kind}.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and isinstance(document.get("provider"), str):
            found.append(document)
    return found


@contextlib.contextmanager
def refreshing(vault_root: Path, provider: str) -> Iterator[bool]:
    """Hold the connection's refresh lock while the block runs: True when held, False when another refresh holds it.

    One lock serves asked-for and scheduled refreshes alike, in this process or another, so two refreshes of one
    connection never keep the same items twice.
    """
    import filelock

    lock = filelock.FileLock(str(_store(vault_root) / f"{_stem(provider)}.lock"), timeout=0)
    try:
        lock.acquire()
    except filelock.Timeout:
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


# --- Items kept once ------------------------------------------------------------------------------------------------


def digest(item: Any) -> str:
    """The provider item's own digest: its canonical JSON, whatever numbers it carries."""
    text = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:32]


def invalid_digests(vault_root: Path, provider: str) -> set[str]:
    record = read(vault_root, provider, "invalid") or {}
    listed = record.get("digests")
    return set(listed) if isinstance(listed, list) else set()


def add_invalid(vault_root: Path, provider: str, digests: Iterable[str]) -> None:
    """Remember invalid items a refresh kept, so a later refresh does not keep them again; the oldest go past the cap."""
    added = list(dict.fromkeys(digests))
    if not added:
        return

    def change(record: dict[str, Any]) -> bool | None:
        listed = record.get("digests") if isinstance(record.get("digests"), list) else []
        known = set(listed)
        fresh = [value for value in added if value not in known]
        if not fresh:
            return False
        record["digests"] = [*listed, *fresh][-INVALID_CAP:]
        return None

    update(vault_root, provider, "invalid", change)


# --- Run state ------------------------------------------------------------------------------------------------------


def run_state(vault_root: Path, provider: str) -> dict[str, Any]:
    return read(vault_root, provider, "run") or {}


def count_skipped(record: dict[str, Any], source_ref: str, rejected: int) -> None:
    """Add a kept file's import skip tally to the cumulative count once, however often it is read."""
    counted = record.get("counted") if isinstance(record.get("counted"), dict) else {}
    before = counted.pop(source_ref, 0)
    record["skipped_total"] = int(record.get("skipped_total") or 0) + rejected - before
    counted[source_ref] = rejected
    record["counted"] = dict(list(counted.items())[-_COUNTED_CAP:])


def record_run(vault_root: Path, provider: str, run: Mapping[str, Any]) -> dict[str, Any]:
    """Record one refresh's attempt in the connection's run state, and return the state."""

    def change(record: dict[str, Any]) -> None:
        record.setdefault("counting_since", run["attempted_at"])
        record.setdefault("skipped_total", 0)
        for name in ("collection_id", "manifest_path"):
            if run.get(name):
                record[name] = run[name]
        record["last_attempt"] = {name: run.get(name) for name in (
            "attempted_at", "outcome", "error", "fetched", "kept", "inserted", "updated", "skipped")}
        if run.get("succeeded"):
            record["last_success"] = run["attempted_at"]
        if run.get("count_read"):
            # A failed count read replaces the last one: a count from before is no longer this run's evidence.
            record["provider_count"] = run.get("provider_count")
            record["provider_count_read_at"] = run["attempted_at"] if run.get("provider_count") is not None else None
        if run.get("provider_oldest") is not None:
            record["provider_oldest"] = run["provider_oldest"]
        record["skipped_total"] = int(record["skipped_total"]) + int(run.get("unstorable") or 0)
        if run.get("import_ref") and run.get("import_rejected") is not None:
            count_skipped(record, run["import_ref"], int(run["import_rejected"]))
        pending = [entry for entry in record.get("pending") or () if isinstance(entry, dict)
                   and entry.get("continuation") not in set(run.get("settled") or ())]
        if run.get("import_pending"):
            pending.append(run["import_pending"])
        record["pending"] = pending[-_PENDING_CAP:]
        for ref, rejected in (run.get("settled_tallies") or {}).items():
            count_skipped(record, ref, int(rejected))
        # The run began from both, so its values replace them: the range still waiting for duplicate marking, and
        # where the next read of the export imports starts.
        if "sweep" in run:
            record["sweep"] = run["sweep"]
        if run.get("exports") is not None:
            record["exports"] = run["exports"]

    return update(vault_root, provider, "run", change)
