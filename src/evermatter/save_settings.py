"""The settings of the person that the Rust core changes: files beside the store, each under the lock of its Python writer.

Python judges the call and speaks the reply. Each writer asks the core for the change alone
(`native/read-engine/src/settings`), just before it would make it. Whatever the core does not say that it changed, that
writer changes itself. It takes the same lock, so the core is done by then, and making a change twice gives the same file.
After each change of the core, this process reads the file back and compares it with what its own writer would have made
(`found`), and puts that in place if they differ. The core refuses a file that changed since this process read it, so the
two start from the same one.

Each program reads these files anew, or by their number and time (`review_state.ReviewStateStore.load_shared`), so a
change of the core reaches every reader as one of Python does.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .review_state import ReviewStateStore

logger = logging.getLogger(__name__)

#: The commands with a switch whose changes go this way. None of them changes a page or a row of the store.
COMMANDS = ("memory_settings", "configure_memory")  # nosemgrep: ep-word-set -- the commands that the core ports

#: How long the core may wait for a lock. Then this process waits for it, as it did before.
BUDGET_MS = 1000
#: The two locks of the review state are waited for one after the other, inside `BUDGET_MS`.
_LOCK_MS = {"state": 400, "domain": 200}
#: What a file that is not there has for a digest.
ABSENT = "missing"
#: What `found` says of the file after a change of the core.
EQUAL, DIFFERENT, LATER = "equal", "different", "later"
#: `vocabulary_review_index.signature`: which file it is, and when it last changed.
Mark = tuple[int, int, int, int, int]

#: The command whose changes go to the core, and its vault.
_SERVED: ContextVar[tuple[str, Path] | None] = ContextVar("evermatter_settings_by_the_core", default=None)
#: The commands whose change the core wrote otherwise than this process would have, and whose switch is still on.
_WRONG: set[str] = set()


@contextmanager
def serving(command: str, root: Path) -> Iterator[None]:
    """Send the changes of settings that this call makes to the core first. A command that the core once wrote wrongly is
    switched off at the end of that call, after this process put the file right."""
    token = _SERVED.set(None if command in _WRONG else (command, root))
    try:
        yield
    finally:
        _SERVED.reset(token)
        if command in _WRONG:
            _withdraw(command)


def _withdraw(command: str) -> None:
    """Turn the switch of ``command`` off. One that cannot be turned off stays in `_WRONG`, which keeps the core out as well."""
    from . import save_route

    try:
        save_route.switch([command], "off")
    except Exception:  # noqa: BLE001 - a locked or damaged config file must not fail a change that is made
        logger.warning("the switch of %s could not be turned off; the next change tries it again", command, exc_info=True)
        return
    _WRONG.discard(command)


def is_served() -> bool:
    """Whether the changes of this call go to the core first."""
    return _SERVED.get() is not None


def digest(content: str | bytes | None) -> str:
    """The digest of a file that holds ``content``, or `ABSENT` for no file."""
    if content is None:
        return ABSENT
    return hashlib.sha256(content if isinstance(content, bytes) else content.encode("utf-8")).hexdigest()


def place(file: Path, lock: Path) -> dict[str, str]:
    """A settings file and its lock, for the core."""
    return {"file": os.fspath(file), "lock": os.fspath(lock)}


def held(file: Path) -> tuple[bytes | None, Mark | None]:
    """The bytes of a settings file and the mark of the very file that they come from, or None twice for no file."""
    from . import vocabulary_review_index

    try:
        with open(file, "rb") as opened:
            return opened.read(), vocabulary_review_index.signature(os.fstat(opened.fileno()))
    except FileNotFoundError:
        return None, None


def made(change: dict[str, Any], text: str | None, write: Callable[[], object]) -> bool:
    """Whether the core made ``change``, so that Python has nothing left to do.

    ``text`` is what Python would have written, or None to take the file away. ``write`` does it, should the core have
    written anything else. This waits for the lock no longer than the writers do.
    """
    if (answer := ask(change)) is None:
        return False
    file, lock = Path(change["place"]["file"]), change["place"]["lock"]
    try:
        if found(change, answer, None if text is None else text.encode("utf-8"), held(file)) != DIFFERENT:
            return True
        from filelock import FileLock

        with FileLock(lock, timeout=BUDGET_MS / 1000):
            # A later writer went on from the core's file, so this one goes on from that writer's.
            if is_ours := is_own(answer, held(file)[1]):
                write()
            return is_ours
    except OSError:
        logger.warning("a settings file could not be read after the core changed it, so this process makes the change again")
        _count(change, by="python", reason="unreadable")
        return False


def marks(answer: dict[str, Any]) -> list[Mark | None]:
    """The marks of the file before and after the core's change, None where there was no file."""
    return [mark and tuple(mark) for mark in map(answer["marks"].get, ("before", "after"))]


def is_own(answer: dict[str, Any], mark: Mark | None) -> bool:
    """Whether the file with this ``mark`` is the one that the core found or left, so that no other writer came after it.

    A missing file is the core's own only when the core left none. Otherwise another writer took it away.
    """
    return mark in marks(answer) if mark is not None else answer["marks"]["after"] is None


def found(change: dict[str, Any], answer: dict[str, Any], wanted: bytes | None, now: tuple[bytes | None, Mark | None]) -> str:
    """Count what the file holds ``now``, after the core said that it made ``change``: `EQUAL` for the ``wanted`` bytes of
    Python's own writer, `DIFFERENT`, or `LATER` once another writer replaced the file. The daily audit sees no settings
    file, so this is the proof of the core's changes to them.
    """
    from . import metrics, save_route

    content, mark = now
    result = EQUAL if content == wanted else DIFFERENT if is_own(answer, mark) or answer["digest"] != digest(wanted) else LATER
    metrics.inc_counter(save_route.READ_BACK_METRIC, {**_labels(change), "found": result})
    if result == DIFFERENT:
        logger.warning("the core changed a setting otherwise than this process would have, which now makes the change itself")
        _count(change, by="python", reason="differs")
        if (served := _SERVED.get()) is not None:
            _WRONG.add(served[0])
    else:
        _count(change, by="core")
    return result


def ask(change: dict[str, Any]) -> dict[str, Any] | None:
    """The core's answer once it says that it made ``change``, or None when Python has to make it."""
    if (served := _SERVED.get()) is None:
        return None
    from . import save_protocol, save_route

    try:
        route = save_route._route(served[1])
        if route.is_silent():
            raise save_route._Passed("core_silent")
        answer = route.client.setting(change, budget_ms=BUDGET_MS)
        is_made = answer["status"] == save_protocol.SAVED
        reason = answer.get("reason") or answer["status"]
        route.heard(None if is_made else reason)
        if is_made:
            return answer
    except save_route._Passed as passed:
        reason = str(passed)
    except save_protocol.FAILED as error:
        logger.warning("a change of a setting could not be put to the core (%s)", type(error).__name__,
                       exc_info=logger.isEnabledFor(logging.DEBUG))
        reason = "error"
    _count(change, by="python", reason=reason)
    return None


def _count(change: dict[str, Any], **how: str) -> None:
    from . import metrics, save_route

    metrics.inc_counter(save_route.SAVES_METRIC, {**_labels(change), **how})


def _labels(change: dict[str, Any]) -> dict[str, str]:
    served = _SERVED.get()
    return {"command": served[0] if served else "", "operation": change.get("name", change["kind"])}


def review_place(store: ReviewStateStore) -> dict[str, Any]:
    """`review::state::Place`: the file of the review state, and its two locks as Python takes them."""
    from . import mutation_lock, writer_lease

    vault, domain = mutation_lock.canonical_mutation_identity(store.vault_root), "review-state"
    locks = {
        "state": store.coordinator(),
        "domain": writer_lease.active_manager()._mutation_coordinator_for(
            writer_lease.reserved_identity_lock_identity(domain, vault), kind=mutation_lock.COORDINATOR_IDENTITY_DOMAIN, name=domain),
    }
    return {"file": os.fspath(store.path), **{name: {
        "lock": os.fspath(lock.lock_path), "metadata_lock": os.fspath(lock.metadata_lock_path),
        "holder": os.fspath(lock.metadata_path), "wait_ms": _LOCK_MS[name],
        "poll_ms": int(lock.poll_interval_seconds * 1000),
    } for name, lock in locks.items()}}


def review_rules() -> dict[str, Any]:
    """`review::Rules`: each value is a constant that Python's own writer reads."""
    from . import review_state as of

    return {
        "schema_version": of.SCHEMA_VERSION, "readable_schema_versions": sorted(of._READABLE_SCHEMA_VERSIONS),
        "state_read_limit": of._STATE_READ_LIMIT, "action_state": of._ACTION_STATE, "snooze": "snooze", "reopen": "reopen",
        "standing": sorted(word for word in of._RECORDING_ACTIONS if of._is_standing({"action": word})),
        "reason_codes": of.REASON_CODES, "default_reason": of.DEFAULT_REASON,
        "origins": of.ORIGINS, "manual": of.MANUAL, "automatic": of.AUTOMATIC, "review_prefix": of.REVIEW_PREFIX,
        "recovered": "current",
        "snooze_retention_days": of._SNOOZE_RETENTION_DAYS, "ledger_retention_days": of._LEDGER_RETENTION_DAYS,
        "compact_byte_threshold": of._COMPACT_BYTE_THRESHOLD, "compact_record_threshold": of._COMPACT_RECORD_THRESHOLD,
        "compact_rescan_growth": of._COMPACT_RESCAN_GROWTH,
        "compact_rescan_after_seconds": int(of._COMPACT_RESCAN_AFTER.total_seconds()),
    }
