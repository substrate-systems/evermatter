"""Once a day, check what the save core wrote on this machine (OpenSpec change `move-the-evermatter-core-to-rust`).

A save that the core commits is Python's own save in another language, and the save oracle holds the two equal on
invented vaults. This audit looks at the real ones. Outside any request it takes the core's saves since the last
audit and proves three things on a private copy of the store: each page holds the bytes that its save committed,
the rows of a sample of the pages are the ones that Python derives from the same bytes, and the receipts of the
records form one chain. A sample of Python's own pages is derived beside them, so that a difference which every
page shows is not taken for the core's. It does not plan a save again, so a text that the core planned
otherwise than Python would, such as a link to another page or a wrong count, stays unseen here.

It changes nothing. A difference stands in the service's status with the command that made it, whose switch the owner
can then put back to Python. What could not be judged is counted by reason and never reads as equal.

It is off unless `EVERMATTER_SAVE_AUDIT` is ``on``, and runs only in the process that serves one owner's machine. The
work is a child process at low priority with a bound on its pages, its time and its memory (`save_audit_child`), which
holds a copy of the store and no way to the live one. The service ends it when memory runs short.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    cloud_cell,
    foreground_activity,
    media_brakes,
    private_state,
    service_standby,
    state_paths,
)
from .governance.principal import owner_local_thread
from .sensor_worker import child_env

log = logging.getLogger(__name__)

SETTING = "EVERMATTER_SAVE_AUDIT"
STORE_DIRNAME = "save-audit"
#: The private folder beside the store in which the core keeps each save's request and the bytes that it replaced.
JOURNAL_DIRNAME = "save-core"
RECORD_STEM = "status"
SCHEMA = 1

#: The local hour at which a day's audit falls due. It then waits for a quiet moment.
DUE_HOUR = 3
#: How long no request may have run before an audit starts, so that it never starts under a conversation.
IDLE_SECONDS = 60.0
#: How long the core keeps a save's outcome and journal, and so the longest window that an audit can look back on.
KEPT_SECONDS = 7 * 86_400.0
#: The bounds of one audit. A derivation of one page takes well under a second, so the pages bound a normal audit and
#: the time bounds one on a slow or busy disk.
PAGES, OWN_PAGES = 200, 20
AUDIT_SECONDS, COPY_SECONDS = 600.0, 900.0
#: An audit that the service ended starts again after an hour, at most this often in one day.
RETRY_SECONDS, ATTEMPTS = 3600.0, 3
#: A save whose token is younger may still commit, so it belongs to the next audit.
SETTLED_SECONDS = 60.0
_POLL_SECONDS = 300.0
_WATCH_SECONDS = 1.0
#: How many audits the record keeps, and how many differing pages of each it names.
KEPT_AUDITS, KEPT_EXAMPLES = 14, 50

# State values are this status protocol's own, not vault vocabulary.
OFF, NEVER, NO_SAVES = "off", "never", "no_saves"
#: ``checked_pages_equal`` says nothing about the pages that the same record counts as unchecked.
EQUAL, DIFFERENT, INCOMPLETE = "checked_pages_equal", "different", "incomplete"
#: The receipts of a store that was put back or rewritten since the last audit, and of one that is damaged.
_UNPROVED = ("rewritten", "broken")
_CHECKS = ("text", "rows")


#: The command under which Python's own pages of the day count: how far a page that no core wrote differs.
PYTHON = "python"
#: The most memory that this process may take. The names of every page of a large vault fit in a fraction of it.
MEMORY_BYTES = 1 << 30


def enabled() -> bool:
    return os.environ.get(SETTING, "").strip().lower() == "on"


# --- one audit --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    """What the service asks for. The window is in milliseconds since the epoch, as a save's token states its time."""

    vault: str
    store: str
    journals: str
    since_ms: int
    until_ms: int
    #: The head that the last audit proved; ``(0, None)`` is genesis.
    base_seq: int
    base_head: str | None
    #: The most pages whose rows are derived again, and the most of Python's own that are derived beside them.
    pages: int
    own_pages: int
    seconds: float


class Report:
    """What the lines of one audit's process add up to."""

    def __init__(self, since_ms: int, until_ms: int) -> None:
        self.since_ms, self.until_ms = since_ms, until_ms
        self.saves: Counter[str] = Counter()
        self.unread: Counter[str] = Counter()
        self.due: Counter[str] = Counter()
        self.chain: dict[str, Any] | None = None
        #: Why the audit ended before it had judged everything that it took on, or None.
        self.stopped: str | None = None
        self.ended = False
        self.counts: dict[str, dict[str, Counter[str]]] = {}
        self.examples: list[dict[str, Any]] = []

    def _count(self, command: str, check: str) -> Counter[str]:
        return self.counts.setdefault(command, {each: Counter() for each in _CHECKS})[check]

    def take(self, line: dict[str, Any]) -> None:
        """Add one line of the process to the report."""
        for check in _CHECKS:
            if (command := line.get(check)) is None:
                continue
            count = self._count(command, check)
            if (reason := line.get("unchecked")) is not None:
                count[f"unchecked:{reason}"] += 1
                continue
            count["checked"] += 1
            count["different"] += bool(line["classes"])
            for cls in sorted(set(line["classes"])):
                count[f"class:{cls}"] += 1
            for name in line.get("unjudged", ()):
                count[f"unjudged:{name}"] += 1
            if line["classes"] and len(self.examples) < KEPT_EXAMPLES:
                self.examples.append({"command": command, "check": check, "token": line["token"], "page": line["page"],
                                      "classes": sorted(set(line["classes"]))})
        self.saves.update(line.get("saves", {}))
        self.unread.update(line.get("unread", {}))
        self.due.update(line.get("due", {}))
        if "chain" in line:
            self.chain = line
        self.stopped = line.get("stopped", self.stopped)
        self.ended = self.ended or bool(line.get("end"))

    def record(self) -> dict[str, Any]:
        """The finished report. A page that was due and has no line is counted with the reason that the audit ended."""
        for command, due in self.due.items():
            count = self._count(command, "rows")
            waiting = due - count["checked"] - count["unchecked:not_derived_yet"]
            if waiting > 0:
                count["unchecked:over_limit" if self.ended else f"unchecked:stopped_{self.stopped}"] += waiting
        commands = {
            command: {check: _figures(count) for check, count in checks.items()}
            for command, checks in sorted(self.counts.items())
        }
        own = commands.pop(PYTHON, None)
        return {
            "since_ms": self.since_ms, "until_ms": self.until_ms, "state": self._state(commands),
            "stopped": None if self.ended else self.stopped, "saves": dict(self.saves), "saves_unread": dict(self.unread),
            "commands": commands, "python": own, "chain": self.chain, "examples": self.examples,
        }

    def _state(self, commands: dict[str, Any]) -> str:
        checks = [figures for command in commands.values() for figures in command.values()]
        if any(figures["different"] for figures in checks) or (self.chain or {}).get("chain") in _UNPROVED:
            return DIFFERENT
        if not self.ended or self.unread or (checks and not any(figures["checked"] for figures in checks)):
            return INCOMPLETE
        return EQUAL if checks else NO_SAVES


def _figures(count: Counter[str]) -> dict[str, Any]:
    def named(kind: str) -> dict[str, int]:
        return {name.removeprefix(kind): number for name, number in sorted(count.items()) if name.startswith(kind) and number}

    return {"checked": count["checked"], "different": count["different"],
            "classes": named("class:"), "unchecked": named("unchecked:"), "unjudged": named("unjudged:")}


class _Stopped(Exception):
    """The service ended the audit, for the reason that it states."""


def run(vault: Path, since_ms: int, until_ms: int, base: tuple[int, str | None], *, stop: threading.Event) -> dict[str, Any]:
    """Audit the core's saves of the window, and return the record of it."""
    from .collection_store import connection

    report = Report(since_ms, until_ms)
    folder = private_state.store(vault, STORE_DIRNAME)
    scratch = Path(tempfile.mkdtemp(prefix="scratch-", dir=folder))
    try:
        order = Order(
            vault=os.fspath(vault), store=os.fspath(_copy(vault, scratch, stop)),
            journals=os.fspath(connection.store_path(vault).with_name(JOURNAL_DIRNAME)), since_ms=since_ms, until_ms=until_ms,
            base_seq=base[0], base_head=base[1], pages=PAGES, own_pages=OWN_PAGES, seconds=AUDIT_SECONDS,
        )
        _judge(order, scratch, report, stop)
    except _Stopped as ended:
        report.stopped = str(ended)
    except Exception:  # noqa: BLE001 - an audit that fails is an audit that proved nothing, which its record says
        log.warning("the save audit failed", exc_info=True)
        report.stopped = "failed"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return report.record()


def _hold(stop: threading.Event, ends: float) -> None:
    """Raise when the audit must end now."""
    if stop.is_set():
        raise _Stopped("service_stops")
    if time.monotonic() >= ends:
        raise _Stopped("time")
    if media_brakes.short_of_memory():
        raise _Stopped("pressure")


def _copy(vault: Path, scratch: Path, stop: threading.Event) -> Path:
    """Copy the store as it stands now into a state root of its own, a few pages at a time."""
    from .collection_store import connection, snapshot

    source = connection.store_path(vault)
    if shutil.disk_usage(scratch).free < 3 * source.stat().st_size:
        raise _Stopped("no_room")
    target = scratch / state_paths.vault_state_key(vault) / source.name
    target.parent.mkdir(mode=0o700)
    ends = time.monotonic() + COPY_SECONDS
    checked = 0.0

    def check() -> None:
        nonlocal checked
        if time.monotonic() - checked >= _WATCH_SECONDS:
            checked = time.monotonic()
            _hold(stop, ends)

    with connection.pinned_read(source, snapshot.COPY_HOLDER), closing(sqlite3.connect(target)) as destination:
        snapshot._backup_fill(source, preserve_schema=False)(destination, check, check)
    return target


def _judge(order: Order, scratch: Path, report: Report, stop: threading.Event) -> None:
    """Run the audit's process and take its lines, until it ends or must end."""
    env = {**child_env(os.environ), "EVERMATTER_STATE_ROOT": os.fspath(scratch)}
    errors = scratch / "errors.txt"
    with errors.open("wb") as told:
        child = subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [sys.executable, "-m", "evermatter.save_audit_child"], env=env, text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=told,
        )
    lines: queue.Queue[str | None] = queue.Queue()

    def listen() -> None:
        for line in child.stdout:
            lines.put(line)
        lines.put(None)

    try:
        child.stdin.write(json.dumps(vars(order)) + "\n")
        child.stdin.close()
        threading.Thread(target=listen, name="exomem-save-audit-lines", daemon=True).start()
        ends = time.monotonic() + AUDIT_SECONDS + COPY_SECONDS
        while True:
            _hold(stop, ends)
            try:
                line = lines.get(timeout=_WATCH_SECONDS)
            except queue.Empty:
                continue
            if line is None:
                break
            report.take(json.loads(line))
        if not report.ended and report.stopped is None:
            log.warning("the save audit's process ended early: %s", errors.read_text("utf-8", "replace")[-2000:])
            raise _Stopped("failed")
    finally:
        child.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=10)


# --- the record -------------------------------------------------------------------------------


def _record_path(vault: Path) -> Path:
    return state_paths.vault_state_dir(Path(vault)) / STORE_DIRNAME / f"{RECORD_STEM}.json"


def _audits(vault: Path) -> list[dict[str, Any]] | None:
    """The kept audits, oldest first, or None when the record is missing or cannot be read."""
    try:
        record = json.loads(_record_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record["audits"] if isinstance(record, dict) and record.get("schema") == SCHEMA else None


def _whole(audit: dict[str, Any]) -> bool:
    """Whether the audit used its share, so that the next one starts where it ended."""
    return audit["stopped"] in (None, "time")


def due(audits: list[dict[str, Any]], now: dt.datetime) -> bool:
    """Whether the audit of the day of ``now`` (a local time) is still to be made."""
    slot = now.replace(hour=DUE_HOUR, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= dt.timedelta(days=1)
    today = [audit for audit in audits if audit["at"] >= slot.timestamp()]
    if any(map(_whole, today)) or len(today) >= ATTEMPTS:
        return False
    return not today or now.timestamp() - today[-1]["at"] >= RETRY_SECONDS


def audit_now(vault: Path, *, stop: threading.Event) -> dict[str, Any]:
    """Audit the saves since the last whole audit and keep the record."""
    audits = _audits(vault) or []
    now = time.time()
    since = max([now - KEPT_SECONDS, *(audit["until_ms"] / 1000 for audit in audits if _whole(audit))])
    base = next(((audit["chain"]["seq"], audit["chain"]["head"]) for audit in reversed(audits)
                 if (audit["chain"] or {}).get("head")), (0, None))
    made = {"at": now, **run(vault, int(since * 1000), int((now - SETTLED_SECONDS) * 1000), base, stop=stop)}
    made["seconds"] = round(time.time() - now, 1)
    store = private_state.store(vault, STORE_DIRNAME)
    private_state.write_record(
        store, RECORD_STEM, {"schema": SCHEMA, "audits": [*audits, made][-KEPT_AUDITS:]}, temp_suffix=".tmp")
    if made["state"] == DIFFERENT:
        log.warning("the save audit found a difference: commands %s, receipts %s",
                    sorted(_differing([made])) or "none", (made["chain"] or {}).get("chain"))
    return made


def _differing(audits: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each command with a difference in one of ``audits``: its classes, when an audit last found one, and whether that
    audit found all of these classes in Python's own pages too."""
    found: dict[str, dict[str, Any]] = {}
    for audit in audits:
        own = {name for figures in (audit["python"] or {}).values() for name in figures["classes"]}
        for command, checks in audit["commands"].items():
            classes = Counter[str]()
            for figures in checks.values():
                classes.update(figures["classes"])
            if classes:
                seen = dt.datetime.fromtimestamp(audit["at"], dt.UTC).isoformat(timespec="seconds")
                found[command] = {"last_found": seen, "classes": dict(classes), "python_too": classes.keys() <= own}
    return found


def status(vault_root: Path | None) -> dict[str, Any]:
    """The last audit, and every command that a kept audit found a difference in. It names no page."""
    audits = None if vault_root is None else _audits(Path(vault_root))
    last = {key: value for key, value in audits[-1].items() if key != "examples"} if audits else None
    differing = _differing(audits or [])
    receipts = next((_day(audit) for audit in reversed(audits or []) if (audit["chain"] or {}).get("chain") in _UNPROVED), None)
    return {
        "state": last["state"] if last else NEVER if enabled() else OFF,
        "summary": _summary(last, differing, receipts),
        "differences": differing,
        "last": last,
    }


def _day(audit: dict[str, Any]) -> str:
    return dt.datetime.fromtimestamp(audit["at"], dt.UTC).date().isoformat()


def _summary(last: dict[str, Any] | None, differing: dict[str, dict[str, Any]], receipts: str | None) -> str:
    """What the owner reads. ``receipts`` is the last day whose audit could not follow the records' receipts: the next audit
    starts from what then stood, so it finds nothing wrong with them."""
    if differing or receipts:
        def named(python_too: bool) -> str:
            return ", ".join(f"{command} (last found {found['last_found'][:10]})"
                             for command, found in sorted(differing.items()) if found["python_too"] == python_too)

        core, both = named(False), named(True)
        return " ".join(filter(None, (
            receipts and "The receipts of the records did not follow from the ones that an earlier audit had proved "
                         f"(last found {receipts}).",
            core and f"The save core stored something other than Python would for {core}. "
                     "Put the save switch of each back to Python.",
            both and f"The audit found differences for {both}, and the same kinds in pages that Python wrote. "
                     "Find out first why it reads both otherwise: a fault of the save core is not shown.",
        )))
    if last is None:
        return "The save core's saves have not been audited."
    checked = sum(checks[check]["checked"] for checks in last["commands"].values() for check in _CHECKS)
    unchecked = sum(sum(checks[check]["unchecked"].values()) for checks in last["commands"].values() for check in _CHECKS)
    unread = sum(last["saves_unread"].values())
    return (f"The last audit ({_day(last)}) made {checked} checks on the save core's pages and found no difference; "
            f"{unchecked} checks and {unread} saves could not be judged"
            + (f", and it ended early ({last['stopped']})." if last["stopped"] else "."))


# --- the thread -------------------------------------------------------------------------------

_LOCK = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None


def start(vault_root: Path) -> threading.Thread | None:
    """Start the audit's thread when the setting is on. Idempotent: a second call returns the live one."""
    global _thread
    if not enabled() or cloud_cell.cloud_mode_enabled():
        return None
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            if _stop.is_set():
                raise RuntimeError("the save audit is stopping")
            return _thread
        _stop.clear()
        _thread = threading.Thread(target=owner_local_thread(_run), args=(Path(vault_root).resolve(),),
                                   name="exomem-save-audit", daemon=True)
        _thread.start()
        return _thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the thread and wait briefly. A running audit ends its process within a second."""
    global _thread
    with _LOCK:
        thread = _thread
        if worker is not None and thread is not worker:
            return
        _stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _LOCK:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None


def _quiet(vault: Path) -> bool:
    return (not service_standby.in_standby() and not media_brakes.short_of_memory()
            and foreground_activity.idle_seconds(vault) >= IDLE_SECONDS)


def _run(vault: Path) -> None:
    for left in private_state.store(vault, STORE_DIRNAME).glob("scratch-*"):
        shutil.rmtree(left, ignore_errors=True)  # a copy that a killed service left behind
    while not _stop.is_set():
        try:
            if due(_audits(vault) or [], dt.datetime.now().astimezone()) and _quiet(vault):
                audit_now(vault, stop=_stop)
        except Exception:  # noqa: BLE001 - a failed audit must not end the thread or deny the service
            log.warning("the save audit did not run; it is tried again at the next poll", exc_info=True)
        _stop.wait(_POLL_SECONDS)
