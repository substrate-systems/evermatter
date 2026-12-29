"""Check each save by the core right after its commit, and withdraw its command when the save is wrong (OpenSpec change
`move-the-evermatter-core-to-rust`, D12).

The daily audit (`save_audit`) finds a wrong save up to a day later, and until then the command goes on saving. So a
thread of the service has the audit's own process judge each save within a minute, by the audit's own rules
(`save_audit_child.check`). The caller waits for none of it: a committed save only wakes the thread (`wake`).

The store itself is the list of what is to be checked. Each save leaves its token there in its own commit, and the record
of the checks says how far they have come. So a service that ended between a commit and its check finds the save at its
next start, and `status` counts the saves that still wait.

A difference turns the switch of the command off, as `evermatter save-core off` does: Python makes the next save and
rebuilds what the core derived. The status names the save and the page, so that the owner can put the earlier text back.
What could not be judged is counted by its reason, withdraws nothing and never reads as equal.

The core makes no save without a check behind it. A save whose check did not come to its end goes on waiting, whatever the
cause: little memory, a check that fails or runs out of time, a thread that ended, a record that cannot be read. When the
oldest one waits for more than ten minutes, or more than fifty wait, Python makes the next saves of every command
(`holds`) until none waits. No switch is moved for that, and the core goes on by itself. `status` says the cause.

The check reads the live store in one transaction, because a copy for each save would cost the whole store each time. Of the
rows that are derived from a page it judges only the scope set, which decides who may read the page. That one is made after
the commit, so the page waits for it in the record, for ten minutes at most (`SCOPES_MS`). The other derived rows, the
receipts of the store, a kept save that is spoiled later and a store that was put back stay with the daily audit.
"""

from __future__ import annotations

import datetime as dt
import errno
import json
import logging
import os
import shutil
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import (
    __version__,
    media_brakes,
    private_state,
    runtime_resources,
    save_audit,
    save_findings,
    save_settle,
    state_paths,
)
from .governance.principal import owner_local_thread

log = logging.getLogger(__name__)

#: The record lies beside the daily audit's own, and each folder of a check has this at the start of its name.
RECORD_STEM, SCRATCH = "checks", "check-"
SCHEMA = 1
#: How long the thread waits for more saves after the first one, so that a burst shares one process.
GATHER_SECONDS = 20.0
#: How long until the thread looks again without being woken, because another process can have made a save.
IDLE_SECONDS = 300.0
#: How long until a switch that could not be written, or a turn that failed, is tried again. Each failure in a row doubles it.
RETRY_SECONDS, MOST_RETRY_SECONDS = 60.0, 480.0
#: How long until a machine that was short of memory is asked again.
ROOM_SECONDS = 30.0
#: Python makes the saves when the oldest one waits for its check for longer than this, or when more than this many wait.
BEHIND_MS, BEHIND_SAVES = 600_000, 50
#: With less room than this on its disk the status names the disk.
DISK_FLOOR_BYTES = 64 << 20
#: How long after its save a page waits here for its scope set. After that only the daily audit judges it.
SCOPES_MS = 600_000
#: How far back each turn looks for a save that no check has reached. A save has its token before it commits.
REACH_MS = 600_000
#: How many differences the record names, and how many of them the summary shows.
KEPT_FOUND, SHOWN_FOUND = 50, 5
#: What the store's thread calls the snapshot that a check holds.
HOLDER = "the check of a save"
#: After every token that there can be.
_FOREVER_MS = 1 << 48


# --- the record -------------------------------------------------------------------------------


def _record_path(vault: Path) -> Path:
    return state_paths.vault_state_dir(vault) / save_audit.STORE_DIRNAME / f"{RECORD_STEM}.json"


def _read(vault: Path) -> dict[str, Any] | None:
    try:
        record = json.loads(_record_path(vault).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("schema") == SCHEMA else None


def _write(vault: Path, record: dict[str, Any]) -> None:
    """Write the record and flush it to the disk: it says which command is still to be withdrawn."""
    store = private_state.store(vault, save_audit.STORE_DIRNAME)
    private_state.write_record(store, RECORD_STEM, record, temp_suffix=".tmp", durable=True)
    private_state.sync_directory(store)


def _begun(vault: Path, now_ms: int) -> dict[str, Any]:
    """A record of a store that has none that can be read. Every save of this release that the store holds is to be checked."""
    return {"schema": SCHEMA, "through_ms": min(now_ms, save_audit.release_ms(vault, now_ms)), "judged": [], "found": [],
            "withdrawn": {}, "owed": [], "waiting": [], "stuck": [], "pages": [], "behind": False, "halted": None, "turn_ms": now_ms,
            "begun_again": _now() if _record_path(vault).exists() else None}


def _record(vault: Path, now_ms: int) -> dict[str, Any]:
    """The record of this release. Its counts speak for one release, and what an earlier one left wrong stays named."""
    kept = _read(vault)
    record = kept or _begun(vault, now_ms)
    if record.get("release") != __version__:
        record |= {"release": __version__, "since_ms": now_ms, "commands": {}, "unread": {}, "left": {}, "damaged_at": [],
                   "pages": []}
    if kept is None:
        # No check of this release can say what the writers of an older one should have made.
        _leave(record, save_audit.ANOTHER_RELEASE, _tokens(vault, 0, min(record["through_ms"], now_ms - REACH_MS)))
        _write(vault, record)
    return record


def _leave(record: dict[str, Any], reason: str, tokens: list[str]) -> None:
    """Count saves that no check judged and none will judge, under the ``reason``. The last ones keep their names."""
    if tokens:
        kept = record["left"].setdefault(reason, {"saves": 0, "last": []})
        kept["saves"] += len(tokens)
        kept["last"] = [*kept["last"], *tokens][-SHOWN_FOUND:]


def _tokens(vault: Path, since_ms: int, until_ms: int) -> list[str]:
    """The saves whose result the store holds, by the times in their tokens, oldest first."""
    from .collection_store import connection
    from .save_audit_saves import is_token

    path = connection.store_path(vault)
    if not path.is_file():
        return []
    with closing(connection.open_reader(path, governed=False)) as conn:
        tokens = [key.removeprefix(save_settle.RESULT) for (key,) in conn.execute(
            "SELECT key FROM store_meta WHERE key >= ? AND key < ? ORDER BY key",
            (f"{save_settle.RESULT}{max(0, since_ms):012x}", f"{save_settle.RESULT}{until_ms:012x}"))]
    return [*filter(is_token, tokens)]  # the daily audit names a damaged one


def _unchecked(vault: Path, record: dict[str, Any], now_ms: int) -> list[str]:
    """The saves in the store that no check has accounted for, oldest first."""
    # A clock that was put back gives new saves older tokens than the record has come to.
    judged = {*record["judged"]}
    return [token for token in _tokens(vault, min(record["through_ms"], now_ms - REACH_MS), _FOREVER_MS) if token not in judged]


# --- the core and its checks ------------------------------------------------------------------


def holds(vault: Path) -> bool:
    """Whether Python makes the next save, because the checks are too far behind the saves of the core.

    Each save asks the store itself, so this also holds where the thread ended or its record cannot be read.
    """
    now_ms = _now_ms()
    try:
        record = _read(vault) or _begun(vault, now_ms)
        waiting = _unchecked(vault, record, now_ms)
    except Exception:  # noqa: BLE001 - what cannot be asked cannot say that a check stands behind the next save
        log.warning("whether the checks of the saves are behind could not be read, so Python saves", exc_info=True)
        return True
    return bool(waiting) and (record["behind"] or _is_behind(waiting, now_ms))


def _is_behind(waiting: list[str], now_ms: int) -> bool:
    from .save_audit_saves import made_ms

    return len(waiting) > BEHIND_SAVES or now_ms - made_ms(waiting[0]) > BEHIND_MS


# --- one turn ---------------------------------------------------------------------------------


def check_now(vault: Path, *, stop: threading.Event) -> float | None:
    """Check the saves that no check has reached, and withdraw the commands of the wrong ones. How many seconds later to come
    again, or None when nothing is left to do."""
    from .collection_store import connection
    from .save_audit_saves import made_ms

    now_ms = _now_ms()
    record = _record(vault, now_ms)
    is_withdrawn = _withdraw(vault, record)
    try:
        save_findings.still_open(vault, record)
    except Exception:  # noqa: BLE001 - a finding that stays named too long must not end the checks
        log.warning("whether a wrong save was put right could not be read", exc_info=True)
    waiting = _unchecked(vault, record, now_ms)
    _leave(record, "outcome_gone", sorted({*record["waiting"]} - {*waiting}))
    _wait(record, waiting, now_ms)
    if not waiting and not record["pages"]:
        record["halted"] = None
        _write(vault, record)
        return None if is_withdrawn else RETRY_SECONDS
    if _is_short_of_memory():
        _halt(record, "short_of_memory", now_ms)
        _write(vault, record)
        return ROOM_SECONDS  # the store keeps these saves for the next turn
    # A save at which a check ended waits until the others are judged, and then has a process of its own.
    due = [token for token in waiting if token not in record["stuck"]] or record["stuck"][:1]
    order = save_audit.Order(
        vault=os.fspath(vault), store="", journals=os.fspath(save_audit.journals_of(vault)),
        # The saves since the oldest of these say what it left, when they replaced it.
        since_ms=min(map(made_ms, [*due, *(token for _command, token, _page in record["pages"])])),
        until_ms=_FOREVER_MS, kept_ms=_FOREVER_MS, first_saves=tuple(due), first_pages=tuple(map(tuple, record["pages"])),
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=save_audit.CHECK_SECONDS,
        release_ms=save_audit.release_ms(vault, now_ms), is_check=True,
    )
    report = save_audit.Report(order.since_ms, order.until_ms, save_audit.Past(first_pages=order.first_pages))
    with connection.pinned_read(connection.store_path(vault), HOLDER):
        save_audit.judge(vault, report, lambda scratch: replace(order, store=os.fspath(_linked(vault, scratch))),
                         prefix=SCRATCH, stop=stop)
    if report.stopped == "service_stops":
        return None  # the next start finds these saves again
    left = due if report.saves_wait is None else [*report.saves_wait]
    is_halted = not report.ended and len(left) == len(due)
    if is_halted:
        _halt(record, str(report.stopped), now_ms)
        if left and report.saves_wait is not None and report.stopped != "pressure":  # it began to judge, and ended at the first one
            record["stuck"] = [*(token for token in record["stuck"] if token != left[0]), left[0]]
    else:
        record["halted"] = None
    waits = sorted({*waiting} - {*due} | {*left})
    _keep(vault, record, report, waiting, waits, now_ms)
    _wait(record, waits, now_ms)
    _write(vault, record)
    if record["owed"]:
        # The record comes first, so that a service that ends here withdraws them at its next start.
        log.warning("the check of a save found a difference: commands %s, saves %s", record["owed"],
                    sorted({each["token"] for each in report.examples if each["classes"]}))
        is_withdrawn = _withdraw(vault, record)
    if is_halted:
        return min(RETRY_SECONDS * 2 ** (record["halted"]["times"] - 1), MOST_RETRY_SECONDS)
    return 0.0 if waits else None if is_withdrawn and not record["pages"] else RETRY_SECONDS


def _wait(record: dict[str, Any], waiting: list[str], now_ms: int) -> None:
    """Keep which saves wait now, and whether Python saves until none does."""
    record |= {"turn_ms": now_ms, "waiting": waiting, "stuck": [token for token in record["stuck"] if token in waiting],
               "behind": bool(waiting) and (record["behind"] or _is_behind(waiting, now_ms))}


def _halt(record: dict[str, Any], reason: str, now_ms: int) -> None:
    """Keep why no check came to its end, since when, and how many times in a row for this reason."""
    before = record["halted"] or {"reason": reason, "since_ms": now_ms, "times": 0}
    record["halted"] = {"reason": reason, "since_ms": before["since_ms"],
                        "times": before["times"] + 1 if before["reason"] == reason else 1}


def _failed(vault: Path, error: Exception) -> float:
    """Keep that a turn ended with an ``error``, where the record can be written, and say when to come again."""
    now_ms = _now_ms()
    try:
        record = _record(vault, now_ms)
        _halt(record, "disk_full" if getattr(error, "errno", None) == errno.ENOSPC else type(error).__name__, now_ms)
        _write(vault, record)
    except Exception:  # noqa: BLE001 - the saves wait in the store, and `status` sees that no turn came to its end
        log.debug("the record of the checks could not be written", exc_info=True)
    return RETRY_SECONDS


def _is_short_of_memory() -> bool:
    """Whether the machine cannot give a check the most memory that its process may take. Where it does not say how much it has,
    the stalls of its programs decide."""
    return bool(runtime_resources.memory_short(save_audit.MEMORY_BYTES)) or media_brakes.short_of_memory()


def _linked(vault: Path, scratch: Path) -> Path:
    """The live store under its own name in the state root ``scratch``, with what the daily audit has beside its copy."""
    from . import save_audit_scopes
    from .collection_store import connection

    source = connection.store_path(vault)
    store = scratch / state_paths.vault_state_key(vault) / source.name
    store.parent.mkdir(mode=0o700)
    store.symlink_to(source)
    save_audit_scopes.keep(vault, store, save_audit_scopes.observed(vault))
    return store


def _keep(
    vault: Path, record: dict[str, Any], report: save_audit.Report, waited: list[str], waits: list[str], now_ms: int,
) -> None:
    """Add what a check found to the ``record``: its counts, its differences, how far it came and what it withdraws. The saves
    that ``waited`` before it are judged, except those that it left in ``waits``."""
    from . import save_audit_scopes, save_route
    from .save_audit_saves import made_ms

    record["pages"] = []
    for (token, page), command in report.pages_wait.items():
        if made_ms(token) > now_ms - SCOPES_MS:
            record["pages"].append([command, token, page])
        else:
            report.take({"rows": command, "token": token, "page": page, "unchecked": save_audit_scopes.WAITS, "stays": True})
    for command, checks in report.counts.items():
        kept = record["commands"].setdefault(command, {})
        for check, count in checks._asdict().items():
            kept[check] = dict(Counter(kept.get(check, {})) + count)
    record["unread"] = dict(Counter(record["unread"]) + report.unread)
    record["damaged_at"] = sorted({*record["damaged_at"], *report.damaged})[-KEPT_FOUND:]
    at = _now()
    found = [{"at": at, "release": __version__, **each} for each in report.examples if each["classes"]]
    if found:
        after = save_findings.place_in_store(vault)
        found = [{**each, **after} for each in found]
    record["found"] = [*record["found"], *found][-KEPT_FOUND:]
    through = record["through_ms"] = min([now_ms - REACH_MS, *map(made_ms, waits)])
    record["judged"] = sorted(token for token in {*record["judged"], *waited} - {*waits} if made_ms(token) >= through)
    wrong = {command for command, checks in report.counts.items() if any(count["different"] for count in checks)}
    commands = {*save_route.commands()}
    if not wrong <= commands:  # a wrong save whose journal does not say its command can be of any that is on
        wrong = {command for command in commands if save_route.is_on(command)} or commands
    record["owed"] = sorted({*record["owed"], *wrong})


def _withdraw(vault: Path, record: dict[str, Any]) -> bool:
    """Whether every command that the ``record`` owes is withdrawn. One that is not stays in it."""
    from . import save_route

    if not record["owed"]:
        return True
    try:
        save_route.switch(record["owed"], "off")
    except Exception:  # noqa: BLE001 - a locked or damaged config file must not end the checks
        log.warning("the switch of %s could not be turned off; it is tried again", record["owed"], exc_info=True)
        return False
    record["withdrawn"] |= dict.fromkeys(record["owed"], _now())
    record["owed"] = []
    _write(vault, record)
    return True


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


# --- the status -------------------------------------------------------------------------------


def status(vault_root: Path | None) -> dict[str, Any]:
    """What the checks judged since this release began, each difference with its save and its page, and what still waits. It
    shows no text of a page. It is for the owner's own machine."""
    record = None if vault_root is None else _read(Path(vault_root))
    if record is not None:
        record["found"] = save_findings.not_seen(Path(vault_root), record["found"])
    else:
        return {"state": save_audit.NEVER if save_audit.enabled() else save_audit.OFF,
                "summary": "No save of the save core has been checked right after its commit."
                           + (" The record of the checks cannot be read, and the next check begins a new one."
                              if vault_root is not None and _record_path(Path(vault_root)).exists() else "")}
    commands = {command: {check: save_audit._figures(Counter(count)) for check, count in checks.items()}
                for command, checks in sorted(record["commands"].items())}
    shares = {command: save_audit._by_request(checks, save_audit.ANOTHER_RELEASE) for command, checks in commands.items()}
    now_ms = _now_ms()
    try:
        tokens = _unchecked(Path(vault_root), record, now_ms)
        waiting: int | None = len(tokens)
        is_held = bool(tokens) and (record["behind"] or _is_behind(tokens, now_ms))
    except Exception:  # noqa: BLE001 - a store that cannot be read is told by the parts of the status that are about it
        waiting, is_held = None, True
    cause = _cause(Path(vault_root), record, now_ms) if waiting else None
    judged = sum(share["judged"] for share in shares.values())
    return {
        "state": (save_audit.DIFFERENT if record["found"]
                  else save_audit.INCOMPLETE if waiting != 0 or any(record[name] for name in ("unread", "left", "damaged_at", "pages"))
                  else save_audit.EQUAL if judged else save_audit.INCOMPLETE if shares else save_audit.NO_SAVES),
        "summary": _summary(record, commands, shares, waiting, is_held, cause),
        "release": record["release"], "since": _day(record["since_ms"]), "commands": commands, "judged_by_request": shares,
        "mostly_unjudged": _mostly_unjudged(shares), "saves_unread": record["unread"], "waiting": waiting,
        "scope_sets_waiting": len(record["pages"]), "waits_because": cause, "python_saves_until_checked": is_held, "ended_at_these_saves": record["stuck"],
        "never_judged": record["left"], "history_damaged_at": record["damaged_at"], "record_begun_again": record["begun_again"],
        "differences": record["found"], "withdrawn": record["withdrawn"], "not_withdrawn_yet": record["owed"],
    }


def _cause(vault: Path, record: dict[str, Any], now_ms: int) -> str:
    """Why saves wait for their check, as a sentence."""
    halted = record["halted"]
    reason = halted["reason"] if halted else ""
    try:
        is_full = shutil.disk_usage(_record_path(vault).parent).free < DISK_FLOOR_BYTES
    except OSError:
        is_full = False
    if is_full or reason == "disk_full":
        return "The disk that holds the store is full, so no check can keep its record."
    if now_ms - record["turn_ms"] > BEHIND_MS + int(IDLE_SECONDS * 1000):
        return f"No check has run since {_moment(record['turn_ms'])}. The service that runs the checks does not run, or its thread ended."
    if not halted:
        return "The next check takes them."
    said = f"since {_moment(halted['since_ms'])}, {halted['times']} times in a row"
    if reason == "short_of_memory":
        return (f"The machine has less than {save_audit.MEMORY_BYTES >> 20} MiB of free memory for a check ({said}), and none starts "
                "before it has.")
    if reason == "pressure":
        return f"The machine ran short of memory during the check ({said})."
    if reason == "time":
        return f"The check did not end within its {save_audit.CHECK_SECONDS:.0f} seconds ({said})."
    if reason == "memory":
        return f"The check needed more memory than it may take ({said})."
    return f"The check failed ({reason}, {said}). The log of the service says more."


def _moment(at_ms: int) -> str:
    return dt.datetime.fromtimestamp(at_ms / 1000, dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


def _day(at_ms: int) -> str:
    return dt.datetime.fromtimestamp(at_ms / 1000, dt.UTC).date().isoformat()


def _mostly_unjudged(shares: dict[str, dict[str, int]]) -> list[str]:
    return [command for command, share in shares.items()
            if share["saves"] >= save_audit.TELLING_SAVES and share["judged"] < share["saves"] * save_audit.JUDGED_SHARE]


def _summary(
    record: dict[str, Any], commands: dict[str, dict[str, Any]], shares: dict[str, dict[str, int]], waiting: int | None,
    is_held: bool, cause: str | None,
) -> str:
    """What the owner reads."""
    saves, judged = (sum(share[name] for share in shares.values()) for name in ("saves", "judged"))
    found, unread = record["found"], sum(record["unread"].values())
    reasons = {command: counts for command, checks in commands.items()
               if (counts := (checks.get("asked") or {}).get("unchecked"))}
    return " ".join(filter(None, (
        *(f"{each['at'][:10]}: the save {each['token']} of {each['command']} left {each['page'] or 'a page'} other than Python "
          f"would ({each['check']}: {', '.join(each['classes'])})."
          + (f" The same save wrote {', '.join(each['beside'])}." if each.get("beside") else "") for each in found[-SHOWN_FOUND:]),
        len(found) > SHOWN_FOUND and f"{len(found) - SHOWN_FOUND} earlier differences stand in the status as JSON.",
        found and "The earlier text of a page is in its history: read_page with the part history shows it, and edit_note with "
                  "the action revert puts it back. The earlier values of a row are in the history of its collection. "
                  "`evermatter save-core request` with the name of a save prints what was asked and the earlier text, and "
                  "`evermatter save-core seen` closes a difference that needs nothing.",
        record["withdrawn"] and "The service turned the save core off for " + ", ".join(
            f"{command} ({at[:10]})" for command, at in sorted(record["withdrawn"].items())) + " after such a check.",
        record["owed"] and f"The switch of {', '.join(record['owed'])} could not be turned off yet. The service tries again every minute.",
        f"Since {_day(record['since_ms'])}, {saves} saves of the save core were checked right after their commit, and {judged} of "
        "them were judged by what their requests asked for.",
        not found and judged and "No difference was found in these.",
        reasons and "Not judged: " + "; ".join(
            f"{command} ({', '.join(f'{reason} {count}' for reason, count in counts.items())})" for command, counts in reasons.items()) + ".",
        (few := _mostly_unjudged(shares)) and f"Fewer than half of the saves of {', '.join(few)} could be judged, so these checks do not "
                                              "speak for them.",
        unread and f"{unread} saves could not be read whole.",
        record["damaged_at"] and "The history of the store was already damaged before some saves, at entry "
                                 f"{', '.join(map(str, record['damaged_at'][:SHOWN_FOUND]))} of its chain. These saves were not judged, and no "
                                 "command is blamed for it.",
        waiting and f"{waiting} saves wait for their check. {cause}",
        waiting is None and "Whether a save waits for its check is not known, because the store could not be read.",
        is_held and "Until none waits, Python makes the saves of every command. No switch was changed, and the save core goes on "
                    "by itself after that.",
        record["stuck"] and f"A check ended at the save {', '.join(record['stuck'][:SHOWN_FOUND])}. It is tried again by itself.",
        *(f"{each['saves']} saves were never judged ({reason}), such as {', '.join(each['last'])}."
          for reason, each in record["left"].items()),
        record["begun_again"] and f"The record of the checks could not be read and began again on {record['begun_again'][:10]}. Every "
                                  "save of this release that the store holds was taken again.",
    )))


# --- the thread -------------------------------------------------------------------------------

_LOCK = threading.Lock()
_stop, _wake = threading.Event(), threading.Event()
_thread: threading.Thread | None = None


def wake() -> None:
    """A save by the core committed. The thread takes it from the store; without one, the next start of the service does."""
    _wake.set()


def start(vault_root: Path) -> threading.Thread | None:
    """Start the thread of the checks where the daily audit may run, because only there can a save go to the core.
    Idempotent: a second call returns the live one."""
    global _thread
    if not save_audit.enabled():
        return None
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            if _stop.is_set():
                raise RuntimeError("the check of the saves is stopping")
            return _thread
        _stop.clear()
        _thread = threading.Thread(target=owner_local_thread(_run), args=(Path(vault_root).resolve(),),
                                   name="exomem-save-check", daemon=True)
        _thread.start()
        return _thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the thread and wait briefly. A running check ends its process within a second."""
    global _thread
    with _LOCK:
        thread = _thread
        if worker is not None and thread is not worker:
            return
        _stop.set()
        _wake.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _LOCK:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None


def _run(vault: Path) -> None:
    is_first = True
    while not _stop.is_set():
        _wake.clear()  # before the store is read, so that a save which commits meanwhile wakes it again
        try:
            if is_first:  # what a killed service left behind. It follows no link
                for left in private_state.store(vault, save_audit.STORE_DIRNAME).glob(f"{SCRATCH}*"):
                    shutil.rmtree(left, ignore_errors=True)
                is_first = False
            pause = check_now(vault, stop=_stop)
        except Exception as error:  # noqa: BLE001 - a failed check must not end the thread or deny the service
            log.warning("the check of the saves did not run; it is tried again", exc_info=True)
            pause = _failed(vault, error)
        if pause != 0.0:
            _wake.wait(IDLE_SECONDS if pause is None else pause)
            _stop.wait(GATHER_SECONDS)
