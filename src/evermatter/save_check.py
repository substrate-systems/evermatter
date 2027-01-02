"""Check each save by the core right after its commit, and withdraw its command when the save is wrong (OpenSpec change
`move-the-evermatter-core-to-rust`, D12).

The daily audit (`save_audit`) finds a wrong save up to a day later, and until then the command goes on saving. So a
thread of the service has the audit's own process judge each save by the audit's own rules (`save_audit_child.check`). That
is about half a minute after a save of the service's own process, which wakes the thread (`wake`), and up to about five
minutes after one of another process. The caller waits for none of it.

The store itself is the list of what is to be checked. Each save leaves its token there in its own commit, and the record
of the checks says how far they have come. So a service that ended between a commit and its check finds the save at its
next start, and `status` counts the saves that still wait.

A difference turns the switch of the command off, as `evermatter save-core off` does: Python makes the next save and
rebuilds what the core derived. The status names the save and the page, so that the owner can put the earlier text back.
What could not be judged is counted by its reason, withdraws nothing and never reads as equal. No check comes back to such a
save, also not to one whose page a later save had replaced by then (`changed_since`); the daily audit still looks at it. An
outcome that cannot be read is no such case but a difference: the core writes it in the save's own commit, and one that it
spoils can hide every fault.

The core makes no save without a check behind it. A save whose check did not come to its end goes on waiting, whatever the
cause: little memory, a check that fails or runs out of time, a thread that ended, a record that cannot be read. When the
oldest one waits for more than ten minutes, or more than fifty wait, Python makes the next saves of every command
(`holds`) until none waits. No switch is moved for that, and the core goes on by itself. `status` says the cause.

One save can end every check that comes to it. It then gets a process of its own, and after at least five of these over at
least an hour the others no longer wait for it. Where an error of the check itself ended them, it counts as a wrong save
(`check_failed`) and its command goes back to Python. A rule that raises at a save is such an error too: it ends the judgement
of that save alone, and what the other rules found there counts at once. Time, memory and a kill from outside say nothing of
the save: it is told once by name (`check_ran_out`). When that happens to three saves in a row, the check does not fit this
machine, and Python saves until a check comes to its end or the owner lets the third save go (`evermatter save-core seen`).

The check reads the live store in one transaction, because a copy for each save would cost the whole store each time. Of the
rows that are derived from a page it judges only the scope set, which decides who may read the page. The core writes that one
in the save's own commit, and Python makes it anew when the page, the page that it comes from or the policy has changed. One
that says other than Python's is a difference. Only while the store has yet to derive one of these pages, or the policy cannot
be read, the page waits in the record, and its save waits with it. A page that Python gives none, such as a registry, is right
without one at once. After seven days a scope set that stands is judged as it is. A page that is owed one and has none is let
go then: its save is told once by name (`scope_unmade`), and nothing waits for it any longer. Nothing promises that the page
gets one after that. Until then it is closed to readers whose access is limited, unless its own bytes and the policy open it.
The other derived rows, the receipts of the store, a kept save that is spoiled later and a store that was put back stay with
the daily audit.
"""

from __future__ import annotations

import datetime as dt
import errno
import json
import logging
import os
import shutil
import sys
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import replace
from functools import cache
from pathlib import Path
from types import NoneType
from typing import (
    Any,
    NamedTuple,
    NewType,
    TypedDict,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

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
#: How far back each turn looks for a save that no check has reached. A save has its token before it commits, for as long as the
#: core allows, and the ten minutes beside that are for a clock that was put back.
REACH_MS = save_settle.FRESH_MS + 600_000
#: How many wrong saves the summary shows, and how many places of damage in the store's chain the record names.
SHOWN_FOUND, KEPT_DAMAGED = 5, 50
#: Of how many earlier releases the record keeps what the checks found of their requests.
KEPT_RELEASES = 30
#: A save at which every check ends is given up after at least this many tries of its own, the last one at least this long after
#: the first: as a wrong one where the check's own error ended so many, and else without a verdict.
TRIES, TRIED_MS, CHECK_FAILED, CHECK_RAN_OUT = 5, 3_600_000, "check_failed", "check_ran_out"
#: When so many saves in a row ran out, the last one is not given up, and Python saves until a check comes to its end or the
#: owner closes the finding that says so. It is no finding on the save itself, and it goes when the hold does.
MOST_RAN_OUT, CHECKS_HOLD = 3, "checks_hold"
#: A page whose scope set was not made for so long is let go. The store keeps the result of its save for a week, and without
#: that nothing tells whether the page is still that save's.
UNMADE_MS, SCOPE_UNMADE = 7 * 86_400_000, "scope_unmade"
#: What the store's thread calls the snapshot that a check holds.
HOLDER = "the check of a save"
#: After every token that there can be.
_FOREVER_MS = 1 << 48


# --- the record -------------------------------------------------------------------------------


#: The name of a save (`save_audit_saves.is_token`).
_Token = NewType("_Token", str)


class _Tried(TypedDict):
    times: int
    failed: int
    since_ms: int
    last_ms: int


class _Beside(TypedDict, total=False):
    beside: list[str]


class _Found(_Beside):
    at: str
    release: str
    command: str
    check: str | None
    token: _Token
    page: str | None
    classes: list[str]


class _Left(TypedDict):
    saves: int
    last: list[str]


class _Halted(TypedDict):
    reason: str
    since_ms: int
    times: int


class _Record(TypedDict):
    """The fields of the record, each with the kind of its items (`_fit`)."""

    schema: int
    #: The release whose checks ``commands`` counts, since when, and what each check of each command found.
    release: str
    since_ms: int
    commands: dict[str, dict[str, dict[str, int]]]
    #: What it found of the requests of each operation (`save_audit.Report.requests`), and ``different``: its wrong saves.
    requests: dict[str, dict[str, int]]
    #: The same of each earlier release that had any, the oldest first, and at most `KEPT_RELEASES` of them.
    earlier: dict[str, dict[str, dict[str, int]]]
    #: Every save up to this time is accounted for, and so are the ``judged`` ones after it.
    through_ms: int
    judged: list[_Token]
    #: The saves that wait, those at which a check ended with their tries, those that ran out since a check last came to its
    #: end, and the pages whose scope set has yet to be made.
    waiting: list[_Token]
    stuck: dict[_Token, _Tried]
    ran_out: list[_Token]
    pages: list[tuple[str, _Token, str]]
    #: What the person has to hear of and nobody has closed, the commands withdrawn for it, and those that are still to be. An
    #: entry without a ``check`` is of a save that no check could judge, and no command is withdrawn for it.
    found: list[_Found]
    withdrawn: dict[str, str]
    owed: list[str]
    #: The saves that nothing judged, by reason, the damage that was there before a save, and how many items of this record
    #: were damaged and left out. An upgrade keeps these counts.
    left: dict[str, _Left]
    unread: dict[str, int]
    damaged_at: list[int]
    dropped: int
    #: Whether Python saves until no save waits, why the last check did not end, when the last turn was, and when this record
    #: took the place of one that could not be read.
    behind: bool
    halted: _Halted | None
    turn_ms: int
    begun_again: str | None


def _record_path(vault: Path) -> Path:
    return state_paths.vault_state_dir(vault) / save_audit.STORE_DIRNAME / f"{RECORD_STEM}.json"


_fields = cache(get_type_hints)


def _empty(kind: Any) -> Any:
    if kind is _Token:
        raise TypeError("a save has a name")
    return None if NoneType in get_args(kind) else (get_origin(kind) or kind)()


def _fit(value: Any, kind: Any, bad: list[Any]) -> Any:
    """``value`` as its ``kind`` has it. Each item of another kind is left out and added to ``bad``, and a missing field that each
    one has is empty. TypeError where the value itself is of another kind."""
    from .save_audit_saves import is_token

    def kept(each: Any, kind: Any) -> list[Any]:
        try:
            return [_fit(each, kind, bad)]
        except TypeError:
            bad.append(each)
            return []

    parts, plain = get_args(kind), get_origin(kind) or kind
    if NoneType in parts:
        return None if value is None else _fit(value, parts[0], bad)
    is_fixed, is_fields = plain is tuple, is_typeddict(kind)
    if not isinstance(value, str if kind is _Token else list if is_fixed else dict if is_fields else plain) or (
            kind is _Token and not is_token(value)) or (is_fixed and len(value) != len(parts)):
        raise TypeError(kind)
    if is_fields:
        return value | {name: _fit(value[name], each, bad) if name in value else _empty(each) for name, each in _fields(kind).items()
                        if name in value or name in kind.__required_keys__}
    if is_fixed:
        return [_fit(each, part, bad) for each, part in zip(value, parts, strict=True)]
    if plain is dict:
        return {key: each for name, held in value.items() for key in kept(name, parts[0]) for each in kept(held, parts[1])}
    return [each for held in value for each in kept(held, parts[0])] if plain is list else value


def _read(vault: Path) -> dict[str, Any] | None:
    """The record, or None where there is none that can be read. Damage inside it costs the damaged item alone, and a record of an
    earlier release has each field that came since, but empty."""
    try:
        kept = json.loads(_record_path(vault).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(kept, dict) or kept.get("schema") != SCHEMA:
        return None
    bad: list[Any] = []
    record = {}
    for name, kind in _fields(_Record).items():
        try:
            record[name] = _fit(kept[name], kind, bad) if name in kept else _empty(kind)
        except TypeError:
            bad.append(kept[name])
            record[name] = _empty(kind)
    record["dropped"] += len(bad)
    return record


def _write(vault: Path, record: dict[str, Any]) -> None:
    """Write the record and flush it to the disk: it says which command is still to be withdrawn. The journal of each save that it
    has a finding on is kept before."""
    holds_on = {*record["stuck"]} if len(record["ran_out"]) >= MOST_RAN_OUT else set()
    over = [token for token in _holding(record) if token not in holds_on]
    record["found"] = [each for each in record["found"] if not (_is_hold(each) and each["token"] in over)]
    save_findings.hold(vault, record["found"])
    store = private_state.store(vault, save_audit.STORE_DIRNAME)
    private_state.write_record(store, RECORD_STEM, record, temp_suffix=".tmp", durable=True)
    private_state.sync_directory(store)
    save_findings.release(vault, over)


def _begun(vault: Path, now_ms: int) -> dict[str, Any]:
    """A record of a store that has none that can be read. Every save of this release that the store holds is to be checked."""
    return {name: _empty(kind) for name, kind in _fields(_Record).items()} | {
        "schema": SCHEMA, "release": __version__, "since_ms": now_ms, "turn_ms": now_ms,
        "through_ms": min(now_ms, save_audit.release_ms(vault, now_ms)), "begun_again": _now() if _record_path(vault).exists() else None}


def _record(vault: Path, now_ms: int) -> dict[str, Any]:
    """The record of this release. What the checks of a release found of its requests is kept under its name, for the proof of an
    operation (design D10). What an earlier one left wrong, unjudged or waiting stays, and the pass of this release makes the
    scope set of each page that waits for one."""
    kept = _read(vault)
    record = kept or _begun(vault, now_ms)
    if record["release"] != __version__:
        if record["requests"]:
            before = record["earlier"].pop(record["release"], {})
            record["earlier"][record["release"]] = {
                name: dict(Counter(before.get(name, {})) + Counter(record["requests"].get(name, {})))
                for name in {**before, **record["requests"]}}
            record["earlier"] = dict([*record["earlier"].items()][-KEPT_RELEASES:])
        record |= {"release": __version__, "since_ms": now_ms, "commands": {}, "requests": {}}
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


def _give_up(record: dict[str, Any], reason: str, command: str, token: str, page: str | None = None) -> None:
    """Count a save that no check could judge, under the ``reason``, and let the person hear of it once. Nothing shows that the
    core made it wrong, so its command stays."""
    if not any(each["token"] == token and reason in each["classes"] for each in record["found"]):
        _leave(record, reason, [token])
    _tell(record, reason, command, token, page)


def _tell(record: dict[str, Any], reason: str, command: str, token: str, page: str | None = None) -> None:
    """Let the person hear once of a save that nothing shows to be wrong."""
    record["found"].append({"at": _now(), "release": __version__, "command": command, "check": None, "token": token, "page": page,
                            "classes": [reason]})


def _is_hold(finding: dict[str, Any]) -> bool:
    return CHECKS_HOLD in finding["classes"]


def _holding(record: dict[str, Any]) -> list[str]:
    """The saves whose checks keep the core from saving (`MOST_RAN_OUT`)."""
    return [each["token"] for each in record["found"] if _is_hold(each)]


def _let_go(vault: Path, record: dict[str, Any]) -> None:
    """Take a save whose checks keep the core from saving out of the ``record`` once its owner has closed that finding. It then
    counts like the others whose checks ran out, and the row of these begins anew."""
    closed = save_findings.known(vault, []) if record["stuck"] else set()
    gone = [token for token in record["stuck"] if (token, None, CHECKS_HOLD) in closed]
    if gone:
        _leave(record, CHECK_RAN_OUT, gone)
        record |= {"ran_out": [], "judged": [*record["judged"], *gone],
                   "waiting": [token for token in record["waiting"] if token not in gone],
                   "stuck": {token: tried for token, tried in record["stuck"].items() if token not in gone},
                   "pages": [page for page in record["pages"] if page[1] not in gone]}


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


def _unproven(record: dict[str, Any], waiting: list[str]) -> list[str]:
    """The saves that no check has come to the end of, oldest first: those ``waiting`` for one, and those of which the scope set
    of a page has yet to be judged."""
    return sorted({*waiting, *(token for _command, token, _page in record["pages"])})


# --- the core and its checks ------------------------------------------------------------------


def holds(vault: Path) -> bool:
    """Whether Python makes the next save, because the checks are too far behind the saves of the core.

    Each save asks the store itself, so this also holds where the thread ended or its record cannot be read.
    """
    now_ms = _now_ms()
    try:
        record = _read(vault) or _begun(vault, now_ms)
        _let_go(vault, record)  # at once, and not at the next turn of the thread
        if record["owed"]:  # a command found wrong, whose switch could not be turned off yet, so none is trusted
            return True
        waiting = _unproven(record, _unchecked(vault, record, now_ms))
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
    from . import save_route
    from .collection_store import connection
    from .save_audit_saves import command_of, made_ms, operation

    now_ms = _now_ms()
    record = _record(vault, now_ms)
    # What was found wrong stays until the owner closes it.
    record["found"] = save_findings.not_seen(vault, record["found"])
    _let_go(vault, record)
    _withdraw(vault, record)
    # A command that its owner has turned on again is off no more.
    record["withdrawn"] = {command: at for command, at in record["withdrawn"].items()
                           if command in record["owed"] or not save_route.is_on(command)}
    waiting = _unchecked(vault, record, now_ms)
    _leave(record, "outcome_gone", sorted({*record["waiting"]} - {*waiting}))
    _wait(record, waiting, now_ms)
    if not waiting and not record["pages"]:
        record["halted"] = None
        _write(vault, record)
        return _pause(record, [], now_ms)
    if _is_short_of_memory():
        _halt(record, "short_of_memory", now_ms)
        _write(vault, record)
        return ROOM_SECONDS  # the store keeps these saves for the next turn
    due, pages = _due(record, waiting, now_ms)
    held = {*due, *(token for _command, token, _page in pages)}
    if not held:
        _write(vault, record)
        return _pause(record, waiting, now_ms)
    order = save_audit.Order(
        vault=os.fspath(vault), store="", journals=os.fspath(save_audit.journals_of(vault)),
        # The saves since the oldest of these say what it left, when they replaced it.
        since_ms=min(map(made_ms, held)),
        until_ms=_FOREVER_MS, kept_ms=_FOREVER_MS, first_saves=tuple(due), first_pages=tuple(map(tuple, pages)),
        base_seq=0, base_head=None, pages=0, own_pages=0, seconds=save_audit.CHECK_SECONDS,
        release_ms=save_audit.release_ms(vault, now_ms), is_check=True, without=tuple({*record["stuck"]} - held),
        let_go_ms=now_ms - UNMADE_MS,
    )
    report = save_audit.Report(order.since_ms, order.until_ms, save_audit.Past(first_pages=order.first_pages),
                               most=sys.maxsize)
    with connection.pinned_read(connection.store_path(vault), HOLDER):
        save_audit.judge(vault, report, lambda scratch: replace(order, store=os.fspath(_linked(vault, scratch))),
                         prefix=SCRATCH, stop=stop)
    if report.stopped == "service_stops":
        return None  # the next start finds these saves again
    left = due if report.saves_wait is None else [*report.saves_wait]
    alone = next(iter(held)) if len(held) == 1 else None
    is_halted = not report.ended and (
        alone is not None or left == due and [*report.pages_wait] == [(token, page) for _command, token, page in pages])
    # A check that never came to a save, and one that the machine's memory ended, say nothing of any save.
    blamed = alone or report.at or next(iter(left), None) if (
        is_halted and report.saves_wait is not None and report.stopped != "pressure") else None
    if is_halted:
        _halt(record, str(report.stopped), now_ms)
    else:
        record["halted"] = None
        if report.ended and (due or alone in record["stuck"]):
            record["ran_out"] = []
        if alone not in report.failed:
            record["stuck"].pop(alone, None)
    ended_at = dict.fromkeys(report.failed, True) | (
        {blamed: blamed in report.failed or report.stopped == "failed"} if blamed else {})
    for token, is_own in ended_at.items():
        reason = _given_up(record, token, now_ms, is_alone=token == alone, is_own=is_own)
        _take_failed(vault, record, report, token, is_over=reason is not None)
        if reason is None:
            left += [token] * (token in due and token not in left)
            if token in record["ran_out"] and token not in _holding(record):
                _tell(record, CHECKS_HOLD, command_of(order, token), token)
            continue
        report.pages_wait.clear()  # the others need not wait for it
        left = []
        if reason == CHECK_FAILED:  # nothing vouches for this save, so it counts as a wrong one of its command
            _leave(record, reason, [token])
            report.take({"text": command_of(order, token), "token": token, "page": None, "classes": [reason],
                         "operation": operation(order, token)})
        else:
            _give_up(record, reason, command_of(order, token), token)
    record["pages"] = [page for page in record["pages"] if page not in pages]
    waits = sorted({*waiting} - {*due} | {*left})
    _keep(vault, record, report, waiting, waits, now_ms)
    _wait(record, waits, now_ms)
    _write(vault, record)
    if record["owed"]:
        # The record comes first, so that a service that ends here withdraws them at its next start.
        log.warning("the check of a save found a difference: commands %s, saves %s", record["owed"],
                    sorted({each["token"] for each in report.examples if each["classes"]}))
        _withdraw(vault, record)
    return _pause(record, waits, now_ms) if blamed is not None or not is_halted else _later(record["halted"]["times"])


def _take_failed(vault: Path, record: dict[str, Any], report: save_audit.Report, token: str, *, is_over: bool) -> None:
    """Count what a check found of a save at which one of its rules raised: a difference at once, although each try finds it
    again, and everything else when the save is given up (``is_over``)."""
    known = save_findings.known(vault, record["found"])
    for line in report.failed.get(token, ()):
        if "error" in line:
            log.warning("a rule of the check raised at the save %s: %s", token, line["error"])
        news = [cls for cls in line.get("classes", ()) if (token, line["page"] or line.get("row"), cls) not in known]
        if news or is_over and not line.get("classes"):
            # Its pages wait with the save itself, so the line leaves none behind.
            report.take({**line, "stands": False} | ({"classes": news} if news else {}))


def _due(record: dict[str, Any], waiting: list[str], now_ms: int) -> tuple[list[str], list[list[str]]]:
    """The saves and the pages that the next process judges. A save at which one ended waits until no other save does, and then
    has a process of its own when its time has come."""
    stuck, pages = record["stuck"], record["pages"]
    due = [token for token in waiting if token not in stuck]
    alone = None if due else next((token for token, tried in stuck.items() if not _rest(tried, now_ms)), None)
    if alone is None:
        return due, [page for page in pages if page[1] not in stuck]
    return [alone] if alone in waiting else [], [page for page in pages if page[1] == alone]


def _pause(record: dict[str, Any], waiting: list[str], now_ms: int) -> float | None:
    """How many seconds until the next turn has something to do, or None when it has nothing."""
    from .save_audit_saves import made_ms

    stuck = record["stuck"]
    if any(token not in stuck for token in waiting):
        return 0.0
    pauses = [_rest(tried, now_ms) for tried in stuck.values()] + [RETRY_SECONDS] * bool(record["owed"])
    if pages := [token for _command, token, _page in record["pages"] if token not in stuck]:
        # The longer the pass of the scopes takes, the less often a process looks for what it made.
        pauses.append(min(max(RETRY_SECONDS, (now_ms - made_ms(min(pages))) / 2_000), MOST_RETRY_SECONDS))
    return min(pauses, default=None)


def _later(times: int) -> float:
    """How long to wait after the last of so many failures in a row."""
    return min(RETRY_SECONDS * 2 ** min(times - 1, 9), MOST_RETRY_SECONDS)


def _rest(tried: dict[str, int], now_ms: int) -> float:
    """How many seconds until a save at which a check ended has its next process. A clock that was put back does not delay it."""
    passed = (now_ms - tried["last_ms"]) / 1000
    return _later(tried["times"]) - passed if tried["times"] and 0 <= passed < _later(tried["times"]) else 0.0


def _given_up(record: dict[str, Any], token: str, now_ms: int, *, is_alone: bool, is_own: bool) -> str | None:
    """Keep that a check ended at the save, and say why no other one follows, or None where one does. Only a process that judged
    nothing else proves that this save ends it, and only an error of its own (``is_own``) is a sign that the save is wrong."""
    tried = record["stuck"].setdefault(token, {"times": 0, "failed": 0, "since_ms": now_ms, "last_ms": now_ms})
    if not is_alone:
        return None
    tried |= {"times": tried["times"] + 1, "failed": tried["failed"] + is_own, "last_ms": now_ms,
              "since_ms": min(tried["since_ms"], now_ms) if tried["times"] else now_ms}
    has_failed = tried["failed"] >= TRIES
    if now_ms - tried["since_ms"] < TRIED_MS or not (has_failed or tried["times"] - tried["failed"] >= TRIES):
        return None
    if not has_failed:
        record["ran_out"] = sorted({*record["ran_out"], token})
        if len(record["ran_out"]) >= MOST_RAN_OUT:
            return None  # it goes on waiting, and for that Python saves (`holds`)
    del record["stuck"][token]
    return CHECK_FAILED if has_failed else CHECK_RAN_OUT


def _wait(record: dict[str, Any], waiting: list[str], now_ms: int) -> None:
    """Keep which saves wait now, and whether Python saves until none does."""
    unproven = _unproven(record, waiting)
    record |= {"turn_ms": now_ms, "waiting": waiting,
               "stuck": {token: tried for token, tried in record["stuck"].items() if token in unproven},
               "behind": bool(unproven) and (record["behind"] or _is_behind(unproven, now_ms))}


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
    from . import save_route
    from .save_audit_saves import made_ms

    for (token, page), command in report.pages_wait.items():
        if (token, page) in report.pages_unmade and token not in report.failed and now_ms - made_ms(token) >= UNMADE_MS:
            _give_up(record, SCOPE_UNMADE, command, token, page)
        else:
            record["pages"].append([command, token, page])
    for command, checks in report.counts.items():
        kept = record["commands"].setdefault(command, {})
        for check, count in checks._asdict().items():
            kept[check] = dict(Counter(kept.get(check, {})) + count)
    record["unread"] = dict(Counter(record["unread"]) + report.unread)
    record["damaged_at"] = sorted({*record["damaged_at"], *report.damaged})[-KEPT_DAMAGED:]
    at, known = _now(), save_findings.known(vault, record["found"])
    # Two turns can each find something else wrong in one save. `_tell` keeps names of saves that are not wrong.
    before = {token for token, _page, cls in known if cls not in (CHECKS_HOLD, SCOPE_UNMADE, CHECK_RAN_OUT)}
    for name in {*report.requests, *report.wrong}:
        figures = report.requests.get(name, Counter()) + Counter({"different": len(report.wrong.get(name, set()) - before)})
        record["requests"][name] = dict(Counter(record["requests"].get(name, {})) + figures)
    found = [{"at": at, "release": __version__, **each, "classes": news} for each in report.examples
             if (news := [cls for cls in each["classes"] if (each["token"], each["page"], cls) not in known])]
    record["found"] = [*record["found"], *found]  # every one: the owner closes them, and the withdrawal ends their number
    through = record["through_ms"] = min([now_ms - REACH_MS, *map(made_ms, waits)])
    record["judged"] = sorted(token for token in {*record["judged"], *waited} - {*waits} if made_ms(token) >= through)
    wrong = {each["command"] for each in found}
    commands = {*save_route.commands()}
    if not wrong <= commands:  # a wrong save whose journal does not say its command can be of any that is on
        wrong = {command for command in commands if save_route.is_on(command)} or commands
    record["owed"] = sorted({*record["owed"], *wrong})


def _withdraw(vault: Path, record: dict[str, Any]) -> None:
    """Withdraw every command that the ``record`` owes. One that cannot be withdrawn stays in it."""
    from . import save_route

    if not record["owed"]:
        return
    try:
        save_route.switch(record["owed"], "off")
    except Exception:  # noqa: BLE001 - a locked or damaged config file must not end the checks
        log.warning("the switch of %s could not be turned off; it is tried again", record["owed"], exc_info=True)
        return
    record["withdrawn"] |= dict.fromkeys(record["owed"], _now())
    record["owed"] = []
    _write(vault, record)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


# --- the status -------------------------------------------------------------------------------


def status(vault_root: Path | None) -> dict[str, Any]:
    """What the checks judged since this release began, each difference with its save and its page, and what still waits. It
    shows no text of a page. It is for the owner's own machine."""
    try:
        return _status(vault_root)
    except Exception:  # noqa: BLE001 - a damaged record must not cost the owner the rest of the status
        log.warning("the status of the checks could not be made", exc_info=True)
        return {"state": save_audit.INCOMPLETE, "summary": "The record of the checks is damaged, so what they found cannot be shown. "
                                                           "The log of the service says more."}


class _LookedUp(NamedTuple):
    """What the status looks up beside the record."""

    #: Why saves wait for their check, as a sentence.
    cause: str | None
    #: The pages of the record by whose scope set readers go already (`_standing`).
    standing: set[str] | None
    #: The saves whose journal is still kept while no finding stands against them, and those with a finding and no journal.
    loose: list[str]
    gone: list[str]
    #: Whether an assistant of the owner may read the kept text and prepare the closing in this vault, asked where there is some.
    is_in_apps: bool


def _status(vault_root: Path | None) -> dict[str, Any]:
    record = None if vault_root is None else _read(Path(vault_root))
    if record is not None:
        record["found"] = save_findings.not_seen(Path(vault_root), record["found"])
        _let_go(Path(vault_root), record)
    else:
        return {"state": save_audit.NEVER if save_audit.enabled() else save_audit.OFF,
                "summary": "No save of the save core has been checked right after its commit."
                           + (" The record of the checks cannot be read, and the next check begins a new one."
                              if vault_root is not None and _record_path(Path(vault_root)).exists() else "")}
    commands = {command: {check: save_audit._figures(Counter(count)) for check, count in checks.items()}
                for command, checks in sorted(record["commands"].items())}
    shares, *before = ({name: save_audit._by_request(save_audit._figures(Counter(count)), save_audit.ANOTHER_RELEASE)
                        for name, count in sorted(requests.items())} for requests in (record["requests"], *record["earlier"].values()))
    releases = dict(zip(record["earlier"], before, strict=True))
    releases[record["release"]] = save_audit.in_sum({"now": shares, "before": releases.pop(record["release"], {})})  # it can come back
    now_ms = _now_ms()
    try:
        tokens = _unchecked(Path(vault_root), record, now_ms)
        waiting: int | None = len(tokens)
        unproven = _unproven(record, tokens)
        is_held = bool(unproven) and (record["behind"] or _is_behind(unproven, now_ms))
    except Exception:  # noqa: BLE001 - a store that cannot be read is told by the parts of the status that are about it
        waiting, is_held = None, True
    cause = _cause(Path(vault_root), record, now_ms) if waiting or record["pages"] else None
    judged = sum(share["judged"] for share in shares.values())
    wrong = [each for each in record["found"] if each["check"]]
    pages = dict.fromkeys(page for _command, _token, page in record["pages"])
    standing = _standing(Path(vault_root), [*pages]) if pages else set()
    found = {each["token"] for each in record["found"]}
    # A finding can be closed or lost with its record before its journal is dropped, and then only this names the journal.
    loose = sorted({*save_findings.held(Path(vault_root))} - found)
    beside = _LookedUp(
        cause, standing, loose=loose,
        gone=sorted(token for token in found if not save_findings.has_journal(Path(vault_root), token)),
        is_in_apps=bool(found or loose or is_held) and save_findings.in_apps(Path(vault_root)))
    return {
        "state": (save_audit.DIFFERENT if wrong
                  else save_audit.INCOMPLETE if waiting != 0 or any(
                      record[name] for name in ("unread", "left", "damaged_at", "dropped", "pages"))
                  else save_audit.EQUAL if judged else save_audit.INCOMPLETE if shares else save_audit.NO_SAVES),
        "summary": _summary(record, commands, shares, releases, waiting, is_held, beside),
        "release": record["release"], "since": _day(record["since_ms"]), "commands": commands,
        "judged_by_request": save_audit.in_sum(releases), "judged_by_release": releases,
        "mostly_unjudged": save_audit._few_judged(shares), "saves_unread": record["unread"], "waiting": waiting,
        "scope_sets_waiting": len(record["pages"]), "scope_sets_wait_for": record["pages"],
        "waits_because": cause, "python_saves_until_checked": is_held, "python_saves_until_seen": _holding(record),
        "ended_at_these_saves": [*record["stuck"]], "never_judged": record["left"], "history_damaged_at": record["damaged_at"],
        "record_begun_again": record["begun_again"], "record_items_dropped": record["dropped"],
        "wrong_saves": len({each["token"] for each in wrong}), "differences": wrong,
        "given_up": [each for each in record["found"] if not each["check"] and not _is_hold(each)],
        "journals_without_a_finding": beside.loose, "findings_without_a_journal": beside.gone,
        "withdrawn": record["withdrawn"], "not_withdrawn_yet": record["owed"],
    }


def _standing(vault: Path, pages: list[str]) -> set[str] | None:
    """Those of the ``pages`` that have a scope set by which readers go now, or None where the store cannot say."""
    from .collection_store import connection
    from .governance import scope_sets
    from .vault_store import sensitivity_lineage

    try:
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as conn:
            # A row that was made under a policy with a class selector names the classes that it was made from. Readers go by it
            # only while the page still has these and they are proven.
            settled = ("AND (s.sensitivity_generation IS NULL OR "
                       f"{sensitivity_lineage.settled_sql('s.path', 's.sha256', 's.sensitivity_generation')})"
                       if sensitivity_lineage.owner_tables_present(conn) else "")
            return {path for path, in conn.execute(
                f"SELECT p.path FROM store_pages AS p JOIN page_scope_set AS s ON {scope_sets.proof_conditions('s', 'p', None)} "  # noqa: S608
                f"WHERE p.path IN (SELECT value FROM json_each(?)) {settled}", (json.dumps(pages),))}
    except Exception:  # noqa: BLE001 - it must not cost the owner the rest of the status
        log.warning("which pages have a scope set could not be read", exc_info=True)
        return None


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
        return ("The next check takes them." if record["waiting"] or not record["pages"] else
                "The check also compares the entry that says who may read the page. It waits until Evermatter has derived that page and "
                "the page that the entry comes from, until it has tried again an entry that it could not make, and until the policy "
                "can be read.")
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
    if reason == "killed":
        return f"The machine or somebody on it ended the process of the check ({said})."
    return f"The check failed ({reason}, {said}). The log of the service says more."


def _of_save(token: str, lines: list[dict[str, Any]], *, has_journal: bool) -> str:
    """What the checks found wrong in one save, and why they gave it up, as sentences."""
    quoted = save_findings.quoted
    save = f"{lines[0]['at'][:10]}: the save {token} of {lines[0]['command']}"
    what = "; ".join(f"{quoted([each['page']]) if each['page'] else 'an outcome that nobody can tell'} "
                     f"({each['check']}: {', '.join(each['classes'])})" for each in lines
                     if each["check"] and CHECK_FAILED not in each["classes"])
    beside = sorted({page for each in lines for page in each.get("beside", ())})
    return " ".join(filter(None, (
        what and f"{save} left other than Python would: {what}.",
        any(CHECK_FAILED in each["classes"] for each in lines)
        and f"{save} could not be judged, because an error of the check itself ended each try ({CHECK_FAILED}). Nothing says that it is "
            "wrong and nothing that it is right.",
        beside and f"The same save wrote {quoted(beside)}.",
        *(f"{save} could not be judged ({', '.join([*each['classes'], *([quoted([each['page']])] if each['page'] else ())])}), and its "
          "command was not turned off for that." for each in lines if not each["check"]),
        not has_journal and "Its journal is gone, and with it what was asked and that copy of the earlier text.")))


def _moment(at_ms: int) -> str:
    return dt.datetime.fromtimestamp(at_ms / 1000, dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


def _day(at_ms: int) -> str:
    return dt.datetime.fromtimestamp(at_ms / 1000, dt.UTC).date().isoformat()


def _not_judged(checks: dict[str, Any]) -> dict[str, int]:
    """Why requests of a command were not judged, and how often a rule failed, whatever it was about."""
    counts = dict((checks.get("asked") or {}).get("unchecked") or {})
    failed = sum(figures[kind].get(save_audit.JUDGE_FAILED, 0) for figures in checks.values() for kind in ("unchecked", "unjudged"))
    return counts | ({save_audit.JUDGE_FAILED: failed} if failed else {})


def _summary(
    record: dict[str, Any], commands: dict[str, dict[str, Any]], shares: dict[str, dict[str, int]],
    releases: dict[str, dict[str, dict[str, int]]], waiting: int | None, is_held: bool, beside: _LookedUp,
) -> str:
    """What the owner reads."""
    from .save_audit_saves import EARLIER_UNKEPT

    standing, loose = beside.standing, ", ".join(beside.loose[:SHOWN_FOUND])
    saves, judged = (sum(share[name] for share in shares.values()) for name in ("saves", "judged"))
    unread = sum(record["unread"].values())
    found: dict[str, list[dict[str, Any]]] = {}
    for each in record["found"]:
        if not _is_hold(each):
            found.setdefault(each["token"], []).append(each)
    reasons = {command: counts for command, checks in commands.items() if (counts := _not_judged(checks))}
    return " ".join(filter(None, (
        *(_of_save(token, lines, has_journal=token not in beside.gone) for token, lines in [*found.items()][-SHOWN_FOUND:]),
        len(found) > SHOWN_FOUND and f"{len(found) - SHOWN_FOUND} earlier such saves stand in the status as JSON.",
        found and f"Read each page or row and compare it with what was asked. {save_findings.read_by_name(is_in_apps=beside.is_in_apps)}. Where it is right, change "
                  "nothing. Only where text of the earlier version was lost, edit_note with the action revert puts it back from the history of the page, and where the history itself "
                  f"is wrong ({EARLIER_UNKEPT}), that reply has it. The earlier values of a row are in the history of its collection. "
                  f"Once a difference needs nothing more, close it: {save_findings.close_by(is_in_apps=beside.is_in_apps)}.",
        # A damaged record can have lost a finding, so this comes before the texts that no finding names.
        record["dropped"] and f"{record['dropped']} damaged entries of the record of the checks were left out.",
        record["begun_again"] and f"The record of the checks could not be read and began again on {record['begun_again'][:10]}. Every "
                                  "save of this release that the store holds was taken again.",
        loose and f"What the save {loose} was asked for and its earlier text are still kept, but no finding stands against it: its "
                  "finding was closed or was lost with a damaged record. Look at the text first and compare the page with it. "
                  f"{save_findings.read_by_name(is_in_apps=beside.is_in_apps)}. Then close it: {save_findings.close_by(is_in_apps=beside.is_in_apps)}.",
        (found or loose or _holding(record)) and save_findings.AFTER_CLOSING,
        record["withdrawn"] and "The service turned the save core off for " + ", ".join(
            f"{command} ({at[:10]})" for command, at in sorted(record["withdrawn"].items())) + " after such a check.",
        record["owed"] and f"The switch of {', '.join(record['owed'])} could not be turned off yet. The service tries again every minute.",
        f"Since {_day(record['since_ms'])}, {saves} saves of the save core were checked right after their commit, and {judged} of "
        "them were judged by what their requests asked for.",
        judged and not any(each["check"] for each in record["found"]) and "No difference was found in these.",
        save_audit.said_of(releases),
        reasons and "Not judged: " + "; ".join(
            f"{command} ({', '.join(f'{reason} {count}' for reason, count in counts.items())})" for command, counts in reasons.items()) + ".",
        any("changed_since" in counts for counts in reasons.values())
        and "A later save had already replaced what the saves under changed_since wrote, and this check does not come back to them. The daily audit still "
            "looks at each of them, with the requests of all saves of its day.",
        (few := save_audit._few_judged(shares)) and f"Fewer than half of the saves of {', '.join(few)} could be judged, so these checks do not "
                                              "speak for them.",
        unread and f"{unread} saves could not be read whole.",
        record["damaged_at"] and "The history of the store was already damaged before some saves, at entry "
                                 f"{', '.join(map(str, record['damaged_at'][:SHOWN_FOUND]))} of its chain. These saves were not judged, and no "
                                 "command is blamed for it.",
        waiting and f"{waiting} saves wait for their check.",
        record["pages"] and f"{len(_unproven(record, []))} saves wait for the second part of their check, which is about who may read "
                            "the page: " + "; ".join(f"the save {token} of {command} with {save_findings.quoted([page])}"
                                                     for command, token, page in record["pages"][:SHOWN_FOUND])
                            + f". After {UNMADE_MS // 86_400_000} days such an entry is judged as it stands, and a page without one is "
                              "waited for no longer: its save is then named here. Both only once the policy can be read.",
        beside.cause,
        standing and f"Readers go by the entry of {save_findings.quoted(sorted(standing))} already, and it has yet to be compared.",
        (standing is not None and any(page not in standing for _command, _token, page in record["pages"])
         or any(SCOPE_UNMADE in each["classes"] for each in record["found"])) and save_findings.WITHOUT_ENTRY,
        waiting is None and "Whether a save waits for its check is not known, because the store could not be read.",
        is_held and "Until none waits, Python makes the saves of every command. No switch was changed, and the save core goes on "
                    "by itself after that.",
        is_held and len(record["ran_out"]) >= MOST_RAN_OUT
        and f"The checks of {len(record['ran_out'])} saves in a row did not come to their end on this machine. No save is blamed for that. "
            "A check that comes to its end gives the saves back to the save core, and the service tries again every few minutes. You can "
            f"end it now, which lets that save go without a check: {save_findings.close_by(_holding(record), is_in_apps=beside.is_in_apps)}.",
        record["stuck"] and f"No check came to the end of the save {', '.join([*record['stuck']][:SHOWN_FOUND])}: it ended there, or one "
                           f"of its rules failed. It is tried again by itself. After at least {TRIES} tries over at least "
                           f"{TRIED_MS // 60_000} minutes the others no longer wait for it, and where errors of the check itself ended "
                           "these, its command is turned off.",
        *(f"{each['saves']} saves were never judged ({reason}), such as {', '.join(each['last'])}."
          for reason, each in record["left"].items()),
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
