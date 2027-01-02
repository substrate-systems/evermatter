"""Ask the save core, the write side of ``evermatter-read``, to make one save.

The core commits a save exactly once under its token, or refuses it before it writes anything. The engine's side of
this wire is ``native/read-engine/src/save/mod.rs``, which names every refusal; ``native/test_save_protocol.py`` runs
the two together. The engine refuses a frame that lacks a field or has one that it does not know.

Every reply says who acts next. ``saved`` carries the terminal that the store keeps under the token, and the door makes
the caller's reply from it with `mutation_terminal.project_terminal`, as it does for a retry. ``answered`` carries the
caller's whole reply. After ``refused`` the token is free and Python serves the call, or for `UNPLACED` asks again under
the same token with the places that the reply names. After ``unsettled`` only the store knows: ``save_settle`` decides
the token before anyone serves the call. Silence after the frame was sent is ``unsettled``, because the core may still
commit.
"""

from __future__ import annotations

import itertools
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import __version__, read_engine_client, read_gate, request_budget, save_place, save_reply
from .governance.principal import effective_principal
from .read_engine_client import EngineFailure

logger = logging.getLogger(__name__)

#: What a check or a read of a save raises when it fails. The governance store tells of another write's lock with a cut,
#: which is no `Exception`, so that no read answers without the store.
FAILED = (Exception, request_budget.ReadBudgetExhausted)

#: The public commands that the core knows. Rust's ``save::Command`` holds the same set.
COMMANDS = (  # nosemgrep: ep-word-set -- the wire's closed set of commands
    "add_observation",
    "edit_note",
    "save_episode",
    "create_note",
    "supersede_note",
    "add_record",
    "edit_record",
    "add_plan_item",
    "edit_plan_item",
    "change_records",
    "save_source",
    "save_evidence",
    "decide_review_item",
    "dismiss_saves",
    "memory_settings",
    "configure_memory",
    "connect_memory",
    "schema_memory",
    "manage_memory_file",
    "reserve_source_capture",
    "settle_source_capture",
    "create_guarded_note",
    "supersede_guarded_note",
    "set_guarded_note_status",
    "manage_packs",
)
SAVED, ANSWERED, REFUSED, UNSETTLED = "saved", "answered", "refused", "unsettled"
#: The refusal of a save that needs pages whose places the state does not have.
UNPLACED = "unplaced"
#: The refusal of a save that waited behind another one, so the look at the files beside the store no longer counts.
LOOKED_BEFORE = "looked_before"
#: How many random ids a save gets. One that needs more is refused, and Python serves it.
IDS = 32
#: Makes the moves that the core names, each before a point of `time.monotonic`, and says how much of them stands and
#: why not all of it (`save_place.place`).
Place = Callable[[Any, float], tuple[str, str | None]]
#: How long a grant waits for the core's answer. A grant that is not answered is not held.
GRANT_BOUND_SECONDS = 1.0


@dataclass(frozen=True)
class SaveReply:
    """One save's outcome. ``reason`` names a refusal, or why the outcome is not known."""

    status: str
    reason: str | None
    reply: Any = None
    terminal: dict[str, Any] | None = None
    intents: list[Any] = field(default_factory=list)
    revision: int | None = None
    timings: dict[str, float] = field(default_factory=dict)
    #: The pages that `UNPLACED` is about.
    unplaced: list[str] = field(default_factory=list)
    #: What of the state does not fit the core or the store, for a save refused with ``registry_skew``.
    skew: str | None = None
    #: The field that did not fit, for a save refused with ``bad_frame``. None where the core found no single one.
    field: str | None = None


@dataclass(frozen=True)
class Boundary:
    """The files of the vault's mutation boundary (``mutation_lock``), which the core takes as every writer does."""

    lock: Path
    waiters: Path
    holder: Path
    generation: Path

    def frame(self) -> dict[str, str]:
        return {name: os.fspath(path) for name, path in vars(self).items()}


@dataclass(frozen=True)
class Given:
    """What a save takes from outside the store, so that the core's plan is a function of its inputs."""

    #: The clock of the page text, and the local calendar day that it falls on.
    at_ns: int
    day: str
    release: str
    audience: str
    surface: str
    request_id: str
    receipt_id: str | None
    #: The key that the caller gave itself, which the terminal then names.
    idempotency_key: str | None
    #: Drawn at random, 32 lowercase hexadecimal digits each.
    ids: list[str]
    #: The clock of the commit's rows. None lets the core read its own inside the turn; the write oracle sets one.
    turn_ns: int | None = None

    @classmethod
    def here(cls, *, request_id: str, receipt_id: str | None, idempotency_key: str | None = None) -> Given:
        """The values of this process, for the principal of its request and the ids of the save's claim."""
        who, at_ns = effective_principal(), time.time_ns()
        return cls(
            at_ns=at_ns, day=date.fromtimestamp(at_ns // 1_000_000_000).isoformat(), release=__version__,
            audience=who.audience_id, surface=who.surface, request_id=request_id, receipt_id=receipt_id,
            idempotency_key=idempotency_key,
            ids=[uuid.uuid4().hex for _ in range(IDS)],
        )


def new_token() -> str:
    """A save's token: a UUIDv7 in hexadecimal. It starts with its time, by which the core prunes the outcome rows."""
    made = (time.time_ns() // 1_000_000) << 80 | int.from_bytes(os.urandom(10), "big")
    return uuid.UUID(int=made & ~(0xF << 76 | 0x3 << 62) | 0x7 << 76 | 0x2 << 62).hex


class SaveClient(read_engine_client.ReadEngineClient):
    """The worker's connections for saves, with the one that carries its grant."""

    def __init__(self, socket_path: str | os.PathLike[str], **options: Any):
        super().__init__(socket_path, **options)
        self._save_ids = itertools.count(1)
        self._grant: read_engine_client._Connection | None = None
        self._grant_turn = threading.Lock()

    @property
    def is_open(self) -> bool:
        """Whether this client granted the store and no exclusive window closed it since."""
        return self._epoch is not None

    def save(
        self,
        command: str,
        args: dict[str, Any],
        *,
        token: str,
        principal: dict[str, Any],
        given: Given,
        budget_ms: int,
        store: dict[str, Any],
        digests: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        confirm: Callable[[int], str | None] | None = None,
        place: Place | None = None,
        write_root: Path | None = None,
        looked_at: int | None = None,
    ) -> SaveReply:
        """Ask for one save. The caller has written ``token`` into the save's claim before this.

        ``looked_at`` is the commit generation at which the caller looked at the files beside the store. The core refuses
        with `LOOKED_BEFORE`, before it does any work in its turn, once a writer has committed since.

        The core asks about the targets under ``write_root`` before it stages anything and again if it replans.
        The core asks ``confirm`` inside its transaction, right before the commit, with the grant's fencing token. It
        returns ``digests.governance`` as it is now, and raises when this process does not hold the lease any more. The
        same question names the files of the save that wait for their names, and ``place`` gives them these.
        """
        deadline = time.monotonic() + (budget_ms + self.hard_bound_ms) / 1000
        frame = {
            "id": f"s{os.getpid()}-{next(self._save_ids)}",
            "op": "save",
            "token": token,
            "command": command,
            "args": args,
            "principal": principal,
            "budget_ms": budget_ms,
            "store": store,
            "digests": {"due_state": None, "governance": None, "access": None, "registry": None,
                        "connector_boundary": None, **(digests or {})},
            "state": state or {},
            "given": vars(given),
            **({} if looked_at is None else {"looked_at": looked_at}),
        }
        # Nothing was sent when one of these two fails.
        try:
            body = read_engine_client._encoded(frame)
        except (ValueError, TypeError):
            return SaveReply(REFUSED, "unencodable")
        try:
            connection = self._checkout(deadline)
        except (EngineFailure, OSError) as failure:
            reason = getattr(failure, "reason", "engine_exit")
            self._fail(None, reason)
            return SaveReply(REFUSED, reason)
        try:
            answer = connection.call(frame, deadline, body=body)
            admitted = []
            for _ in range(2):  # the plan and at most one replan
                if answer.get("op") != "may_write":
                    break
                decision = _permission(write_root, frame, answer)
                admitted = decision["allowed"] if decision["allowed"] == answer.get("targets") else []
                answer = connection.call(decision, deadline)
            if answer.get("op") == "confirm":
                # An older engine can ask to place files without ever asking about its plan.
                held = _covers(frame, admitted, answer)
                answer = connection.call(_confirmed(answer, confirm if held else None, place), deadline)
            reply = _read(answer, token)
        except (EngineFailure, OSError) as failure:
            reason = getattr(failure, "reason", "engine_exit")
            self._lost(connection, reason)
            return SaveReply(UNSETTLED, reason)
        self._checkin(connection)
        return reply

    def setting(self, change: dict[str, Any], *, budget_ms: int) -> dict[str, Any]:
        """Ask for one change of a settings file (`save_settings`). The ``status`` of the answer is `SAVED`, `REFUSED` with
        a ``reason``, or `UNSETTLED`. The core writes nothing after ``budget_ms``."""
        deadline = time.monotonic() + (budget_ms + self.hard_bound_ms) / 1000
        until = read_gate.boot_clock() + budget_ms / 1000
        frame = {"id": f"s{os.getpid()}-{next(self._save_ids)}", "op": "setting", "until_ns": int(until * 1e9), "change": change}
        # Nothing was sent when one of these two fails.
        try:
            body = read_engine_client._encoded(frame)
        except (ValueError, TypeError):
            return {"status": REFUSED, "reason": "unencodable"}
        try:
            connection = self._checkout(deadline)
        except (EngineFailure, OSError) as failure:
            reason = getattr(failure, "reason", "engine_exit")
            self._fail(None, reason)
            return {"status": REFUSED, "reason": reason}
        try:
            answer = connection.call(frame, deadline, body=body)
            if answer.get("op") != "setting" or answer.get("status") not in (SAVED, REFUSED, UNSETTLED):
                raise EngineFailure("engine_protocol")
        except (EngineFailure, OSError) as failure:
            reason = getattr(failure, "reason", "engine_exit")
            self._lost(connection, reason)
            return {"status": UNSETTLED, "reason": reason}
        self._checkin(connection)
        return answer

    # -- the grant ---------------------------------------------------------------------------------------

    def grant(
        self,
        *,
        store: dict[str, Any],
        fencing_token: int,
        follows: bool,
        coordinated: bool,
        expires_ns: int,
        sqlite_version: str,
        boundary: Boundary,
        journal: Path,
        pointer_writes: Path | None = None,
    ) -> str | None:
        """Let the core commit to ``store`` until ``expires_ns`` on `read_gate.boot_clock`. The refusal's name, or None.

        ``follows`` says that this process follows the core's commits (``vault_store.foreign_commits``), and
        ``coordinated`` that a coordinator gives it the lease, so another machine can take the store over. Renew the
        grant with the same call. It ends at its time, with `end_grant`, with ``close_store``, or when this process
        dies, because the connection that carries it ends with the process. ``pointer_writes`` is the private folder of
        the records that take a pointer write back (`pointer_write.STORE`); without it the core makes no such write.
        """
        frame = {
            "id": "grant",
            "op": "grant",
            "store": store,
            "fencing_token": fencing_token,
            "follows": follows,
            "coordinated": coordinated,
            "expires_ns": expires_ns,
            "sqlite_version": sqlite_version,
            "boundary": boundary.frame(),
            "journal": os.fspath(journal),
            "pointer_writes": None if pointer_writes is None else os.fspath(pointer_writes),
        }
        deadline = time.monotonic() + GRANT_BOUND_SECONDS
        with self._grant_turn:
            try:
                if self._grant is None:
                    self._grant = self._reach(deadline)
                answer = self._grant.call(frame, deadline)
            except (EngineFailure, OSError) as failure:
                self._drop_grant()
                reason = getattr(failure, "reason", "engine_exit")
                self._lost(None, reason)  # the other connections reached the same process
                return reason
            return None if answer.get("status") == "ok" else str(answer.get("reason"))

    def end_grant(self) -> None:
        """End the grant without waiting. `ReadEngineClient.close_store` is the one that proves no save is left."""
        with self._grant_turn:
            self._drop_grant()

    def _lost(self, connection: read_engine_client._Connection | None, reason: str) -> None:
        """End what a call held. A message that cannot be sent says nothing against the core, so the others keep theirs."""
        if reason != "bad_frame":
            self._fail(connection, reason)
            return
        if connection is not None:
            connection.close()
        with self._lock:
            self._counts[reason] += 1

    def _drop_grant(self) -> None:
        connection, self._grant = self._grant, None
        if connection is not None:
            connection.close()


def _permission(root: Path | None, frame: dict[str, Any], question: dict[str, Any]) -> dict[str, Any]:
    """Bind the answer to this call. No assumed access on a failed check or an incomplete question."""
    answer = {"op": "may_write", "id": frame["id"], "token": frame["token"],
              "governance": frame["digests"]["governance"], "allowed": []}
    targets = question.get("targets")
    if (root is not None and answer["governance"] and isinstance(targets, list) and targets
            and all(question.get(key) == value for key, value in answer.items() if key != "allowed")):
        try:
            from . import save_targets

            answer["allowed"] = save_targets.allowed(root, targets)
        except FAILED as error:
            logger.info("Python must check the save targets (%s)", type(error).__name__)
    return answer


def _covers(frame: dict[str, Any], admitted: list[dict[str, str]], question: dict[str, Any]) -> bool:
    """Only the last admitted plan can name files, and it has to name exactly those originals."""
    if (not admitted or question.get("governance") != frame["digests"]["governance"]
            or any(question.get(key) != frame[key] for key in ("id", "token"))):
        return False
    expected = sorted(target["path"] for target in admitted if target["kind"] == "original")
    moves = question.get("moves")
    return (isinstance(moves, list)
            and all(isinstance(move, dict) and isinstance(move.get("to"), str) for move in moves)
            and sorted(move["to"] for move in moves) == expected)


def _confirmed(
    question: dict[str, Any], confirm: Callable[[int], str | None] | None, place: Place | None,
) -> dict[str, Any]:
    """The answer to the core's question. Whatever goes wrong here ends the save, not the call: Python then serves it.

    ``moves`` are the files that wait for their names (`save_place`), and ``within_ms`` is what is left of the time for
    which the core holds the store. No file gets its name unless the lease holds and the policy is the one that the core
    decided under, which ``governance`` names for a save that rests on it.
    """
    within = question.get("within_ms", 0)
    is_known = type(within) is int
    until = time.monotonic() + (within / 1000 if is_known else 0)
    holds, governance = False, None
    if confirm is not None and is_known:
        try:
            governance, holds = confirm(question["fencing_token"]), True
        except FAILED as error:  # a lease that was taken over, and a coordinator that is not there
            logger.info("a save was not confirmed to the save core (%s)", type(error).__name__)
    placed, refused = save_place.NONE, None
    if holds and question.get("moves"):
        if question.get("governance") not in (None, governance):
            refused = "conflict"
        elif place is not None:
            placed, refused = place(question["moves"], until)
    return {**{name: question.get(name) for name in ("id", "op", "token")}, "holds": holds, "governance": governance,
            "placed": placed, "refused": refused}


def _read(answer: dict[str, Any], token: str) -> SaveReply:
    """The reply in a frame. One that does not say what became of this token is a failure, so it is not trusted."""
    try:
        found = save_reply.REPLY.validate_python(answer)
    except ValidationError:
        raise EngineFailure("engine_protocol") from None
    if found["token"] != token or not _outcome_fits(found):
        raise EngineFailure("engine_protocol")
    # Keep the order and types that the writer used when it kept the terminal.
    return SaveReply(**{name: value for name, value in answer.items() if name not in ("id", "token")})


def _outcome_fits(found: save_reply.Reply) -> bool:
    status, reason = found["status"], found["reason"]
    terminal, intents, answer = found["terminal"], found["intents"], found["reply"]
    field = found["field"]
    # The core also finds a bad frame while it plans or places files, where it has no field to name. Nothing is saved then.
    if field == "" or (field is not None and reason != "bad_frame") or (reason == UNPLACED) != bool(found["unplaced"]):
        return False
    if status == SAVED:
        if (reason is not None or answer is not None or terminal is None or found["revision"] is None
                or found["skew"] is not None or not terminal["leaf_result"]
                or ("path" in terminal) == ("paths" in terminal)):
            return False
        names = [name for intent in intents for name in intent]
        return "wrote" in names and len(names) == len(set(names))
    if terminal is not None or intents or found["revision"] is not None:
        return False
    if status == ANSWERED:
        return reason is None and found["skew"] is None and answer is not None
    # nosemgrep: ep-word-membership -- Refusal.status in the save wire protocol
    unknown = reason in ("token_used", "token_old", "commit_unknown", "files_unsettled")
    return answer is None and reason is not None and (status == UNSETTLED) == unknown
