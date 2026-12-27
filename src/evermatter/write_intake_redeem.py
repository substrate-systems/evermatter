"""Send a kept save again, once, with the agent's corrections (`review.redeem_save`).

A kept row holds a covered save that did not land, as its caller spelled it. A redeem merges the
corrections into that call, validates the result as a direct call is validated, and dispatches it
once through `invoke_command` as the target command, under the caller's own authorization. The
merged call never queues and keeps no row of its own. Only an outcome for the original target
settles the kept row (OpenSpec keep-every-write-attempt, design decision 11).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock, get_ident
from typing import TYPE_CHECKING, Any

from . import save_settle, write_intake_pins
from .cli_ops import OpError

if TYPE_CHECKING:
    from .writer_lease import ReplayOrigin, WriteEffect

log = logging.getLogger(__name__)

#: The `triage_memory` action that redeems a kept save; the door renders it as `review.redeem_save`.
ACTION = "redeem-save"
#: The phase of a `redeeming` row whose merged call has not inserted its claim yet.
BEFORE_CLAIM = "before_claim"
#: The phase of a `redeeming` row whose merged call holds its claim, so it may have written.
CLAIMED = "claimed"
#: These phases retain the original state when a different target owns the dispatch.
_OTHER_TARGET_KEPT = "other_target_kept"
_OTHER_TARGET_FAILED = "other_target_failed"

_BUSY_RETRY_MS = 1000
#: What a refused redeem did, where the kept save itself may have landed.
_REDEEM_WROTE_NOTHING = "This redeem wrote nothing."

#: One ending of a redeem: the row's state, error code, stored refusal and stored outcome.
_Ending = tuple[str, str | None, Mapping[str, Any] | None, Mapping[str, Any] | None]


@dataclass(frozen=True, slots=True)
class _PendingSettlement:
    claim: str
    request_claim: str
    restore: str | None
    applied: bool
    committed: bool | None
    #: The failure a partial redeem leaves on its row: its bounded reply, which names the rows or files
    #: that landed and the ones that did not, so a retry writes it as the redeem would have. `_take`
    #: checks access again before a retry returns it.
    incomplete: Mapping[str, Any] | None = None
    #: The identity of the caller's fresh call of the merged save, which an applied row answers.
    origin: ReplayOrigin | None = None
    # Retain only the refusal code. A validator can echo a discarded override in its message.
    override_refusal: str | None = None
    #: The time of the row's last refusal, which a restored row keeps where the same call may have landed since.
    refused_at: float | None = None


# A redeem that finished its work but could not update the receipt leaves a retry of that update,
# which carries at most a partial save's bounded failure.
# The row still holds the input and the original reply's release authority may have changed.
_PENDING_SETTLEMENTS: dict[tuple[Path, str, str], _PendingSettlement] = {}
_PENDING_SETTLEMENTS_LOCK = Lock()


@dataclass(slots=True)
class Running:
    """The redeem that this call runs: its vault, its row and the claim its merged call takes."""

    vault_root: Path
    intake_id: str
    claim: str | None
    caller_thread: int
    request_claim: str | None
    phase: str = CLAIMED
    detached: bool = False
    effect: WriteEffect | None = None
    whole: bool = False
    #: The reply that names input the vault does not hold, before it is shortened for the caller.
    left_out: Mapping[str, Any] | None = None
    #: The bytes of the files that the merged call stored or found stored (`write_intake_pins.stored_contents`).
    stored: frozenset[str] = frozenset()
    #: Whether the merged call left out a file that the row keeps (`_sent_every_file`).
    unsent: bool = False
    #: Whether a later redeem finds the files that are stored already (`Custody.finds_copies`), else it stores them again.
    finds_copies: bool = True
    #: Whether the merged call reached a commit gate (`write_intake.mark_replay_reached_commit`).
    commit_reached: bool = False
    #: Whether an earlier send saved a part of the row's input (`_Taken.partial`).
    after_a_part: bool = False
    #: The claim of the row's first call, where the merged call runs under it (`_first_claim`), by `writer_lease._claim_name`.
    first_call: str | None = None
    #: Whether the merged call holds its claim, so its leaf may have run (`claimed`).
    started: bool = False
    #: Whether the queue has the same call, so that the merged call gave the claim back unused (`claimed`).
    overtaken: bool = False


def merge(stored: Any, overrides: Any) -> Any:
    """`overrides` applied to `stored` as a JSON merge patch (RFC 7386).

    An object merges into an object field by field, a null removes the field, and any other value
    replaces it.
    """
    if not isinstance(overrides, Mapping):
        return overrides
    merged = dict(stored) if isinstance(stored, Mapping) else {}
    for name, value in overrides.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = merge(merged.get(name), value)
    return merged


def _overrides_the_batch(stored: Mapping[str, Any], overrides: Any) -> bool:
    """Whether `overrides` changed the rows or files of `stored`, the lists that a partial save's positions index."""
    merged = merge(stored, overrides)
    # `rows` and `files` are the leaf parameters that carry a batch; a merge patch replaces a list whole.
    return isinstance(merged, Mapping) and any(merged.get(name) != stored.get(name) for name in ("rows", "files"))


def idempotency_key(ref: str, overrides: Mapping[str, Any] | None, generation: int = 0) -> str:
    """The merged call's key, from the reference and a digest of the canonical overrides.

    The same redeem sent twice is one call, whichever scheme its reference carries. The row's `generation` counts the
    redeems that landed without an answer for their files, so the next one runs again and finds those files stored.
    """
    from . import context_refs

    ref = context_refs.stored(ref)
    text = json.dumps(overrides or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    redeem_key = f"{ref}\0{hashlib.sha256(text.encode('utf-8')).hexdigest()}"
    if generation:
        redeem_key += f"\0{generation}"
    return f"redeem:{hashlib.sha256(redeem_key.encode('utf-8')).hexdigest()}"


def redeem(vault_root: Path, ref: Any, overrides: Any) -> Any:
    """Run the kept save that `ref` names once, with `overrides` merged in.

    Its outcome ends its row if it sends the original target.
    """
    from . import (
        commands,
        context_refs,
        write_intake,
        write_intake_guard,
        write_intake_kept,
        writer_lease,
    )
    from .governance.principal import effective_principal, request_scope

    if overrides is not None and not isinstance(overrides, Mapping):
        raise OpError(
            "INVALID_ARGUMENT",
            "redeem-save: `overrides` must be an object",
            "Send `overrides` as an object that names each field to change; a null removes one.",
        )
    intake_id = (
        context_refs.parse_ref(ref, write_intake.NAMESPACE) if isinstance(ref, str) else None
    )
    if not intake_id:
        raise OpError(
            "INVALID_REVIEW",
            f"redeem-save takes a ref of the form {write_intake.REF_PREFIX}<id>",
            "Pass the kept save's ref from the reply that kept it.",
        )
    write_intake.touched(intake_id)
    # Never `current_principal()`: an unbound call would read as None, which `access` admits as the owner.
    principal = effective_principal()
    principal_scope = getattr(principal, "audience_id", None)
    caller = access(vault_root, principal)
    _settle_own_claims(vault_root, intake_id, caller)
    taken = _take(vault_root, ref, intake_id, principal, overrides or {}, caller)
    if isinstance(taken, _PendingSettlement):
        return _retry_settlement(vault_root, intake_id, taken)
    if not isinstance(taken, _Taken):
        return taken
    key, claim = taken.key, taken.claim
    held = None
    kept = None
    try:
        command, injected, leaf = _merged_call(vault_root, taken, overrides or {})
        # The guard adds its own values to the leaf; a fresh call of the same save carries only these.
        resend_leaf = dict(leaf)
        if writer_lease._invocation_reads_only(command, leaf):  # noqa: SLF001 - share the dispatcher's classification
            raise OpError(
                "INVALID_ARGUMENT",
                "These overrides select a preview or a read.",
                "Remove the override that selects it and send the kept save again.",
                details={"committed": False},
            )
        custody = commands.save_custody(command, leaf)
        original_leaf = write_intake_kept._leaf_of(  # noqa: SLF001 - as the keep-time read uses it
            taken.command, taken.arguments, taken.form, taken.tool,
        )
        original = (commands.save_custody(command, original_leaf)
                    if original_leaf is not None else None)
        if not write_intake_guard.same_edit(original, custody) and (
            write_intake_guard.supports(original) or write_intake_guard.supports(custody)
        ):
            raise OpError(
                "INVALID_ARGUMENT", "Overrides must keep the original collection edit operation."
            )
        if custody is not None and write_intake_guard.supports(custody):
            target = taken.resolved_target
            if target is None and (custody.binding == "relation_review" or custody.values is not None):
                # The resend index already holds the canonical key for these binders.
                target = taken.target
            kept = write_intake_guard.Kept(
                ref, taken.title, taken.attempts, target, taken.guard, original_leaf or {}, taken.superseded,
                taken.written_since,
            )
            held = write_intake_guard.hold(vault_root, custody, leaf, kept)
            leaf = held.leaf
    except write_intake_guard.TargetChanged:
        landed = _landed_meanwhile(taken)
        _finish(vault_root, intake_id, claim, restore=taken.state, committed=False,
                refused_at=taken.refused_at if landed else None)
        if landed:
            # The change is this save's own: the same call came again and landed after this redeem took the row.
            raise _busy("Not sent: the same save is being sent again already.") from None
        raise
    except Exception as error:  # noqa: BLE001 - re-raised; nothing was dispatched
        # The row is kept as it was, with this refusal.
        _finish(vault_root, intake_id, claim, _refused(error, taken, overrides), restore=taken.state, committed=False)
        raise _kept(error, intake_id, taken, overrides) from None
    same_row = held is None or held.same_row
    running = Running(Path(vault_root).resolve(), intake_id, claim, get_ident(), claim)
    running.after_a_part = taken.partial
    running.finds_copies = all(each.finds_copies for each in (original, custody) if each is not None)
    declared = write_intake_pins.parameters(command.name, "leaf", None)
    if not same_row:
        # A replay of this key can only return a different target's outcome.
        key = f"other-target:{key}"
        other_claim = writer_lease.explicit_claim_key(Path(vault_root), key, principal_scope)
        phase = _OTHER_TARGET_FAILED if taken.state == write_intake.FAILED else _OTHER_TARGET_KEPT
        try:
            _move_claim(running, other_claim, phase)
        except OpError:
            _finish(vault_root, intake_id, claim, restore=taken.state, committed=False)
            raise
        running.claim = other_claim
        running.phase = phase
    else:
        try:
            running.first_call = _first_claim(taken, command, resend_leaf)
            if running.first_call is not None:
                first = running.first_call.partition(":")[2]
                _move_claim(running, first, BEFORE_CLAIM)
                claim = running.claim = first
        except Exception:
            _finish(vault_root, intake_id, claim, restore=taken.state, committed=False)
            raise
    token = write_intake._REDEEM.set(running)  # noqa: SLF001
    try:
        # The merged call runs as the caller whose ownership and claim this redeem checked, and it
        # resolves this row's pinned files, and no others, past the scope check.
        with request_scope(principal), write_intake_pins.redeeming(taken.scope, taken.pins):
            result = writer_lease.invoke_command(
                command,
                *injected,
                idempotency_key=key,
                idempotency_principal_scope=principal_scope,
                **leaf,
            )
    except Exception as error:
        if not same_row:
            raise
        if running.first_call is not None and not running.started and (running.overtaken or _still_being_saved(error)):
            # The same call came again and is saved without this redeem, which ran nothing and gives the row back. The
            # row keeps the time of its refusal, because that call can have landed already.
            _finish(vault_root, intake_id, claim, restore=taken.state, committed=False, refused_at=taken.refused_at)
            raise _busy("Not sent: the same save is being sent again already.") from None
        if _uncommitted(error):
            if held is not None and custody is not None and kept is not None:
                try:
                    changed = write_intake_guard.has_changed(vault_root, custody, held, kept, error)
                except Exception:
                    _finish(vault_root, intake_id, claim, restore=taken.state, committed=False)
                    raise
                if changed is not None:
                    _finish(vault_root, intake_id, claim, restore=taken.state, committed=False)
                    raise changed from None
            _finish(vault_root, intake_id, claim, _refused(error, taken, overrides),
                    restore=taken.state, committed=False)
            raise _kept(error, intake_id, taken, overrides) from None
        if write_intake_kept.commit_answer(error) is True:
            # The save committed and only its reply was lost: it is applied, and a resend of this redeem reads it.
            reply = {**write_intake.saved_without_reply(), "redeemed": {"ref": ref, "state": write_intake.APPLIED},
                     **({"saved_before": taken.saved} if taken.saved else {})}
            from .mutation_terminal import whole_landing

            files = len(write_intake_pins.files_sent(leaf, declared))
            lost = (None if whole_landing(custody, committed=True, files=files)
                    else lost_reply(files=bool(files and running.finds_copies)))
            if not _sent_every_file(running, taken, leaf, original_leaf, declared):
                # A redeem that sent no file at all left out no text or field either, so its key stays: it never runs twice.
                lost = _without_a_file(lost, running.finds_copies)
            if lost is not None:
                return _unanswered(vault_root, intake_id, claim, reply, lost)
            _finish(vault_root, intake_id, claim, (write_intake.APPLIED, None, None, reply), committed=True,
                    origin=_resend_origin(command, injected, resend_leaf))
            return reply
        # An unknown outcome, or a fault past the dispatch: only the owner settles it (decision 12).
        _finish(vault_root, intake_id, claim, _unknown(error, overrides))
        reply = _unknown_reply(error, taken)
        if reply is error:
            raise
        raise reply from error
    finally:
        write_intake._REDEEM.reset(token)  # noqa: SLF001
        if not same_row and not running.detached:
            _finish(vault_root, intake_id, running.claim, restore=taken.state,
                    request_claim=running.request_claim)
    wrote_nothing = running.effect is writer_lease.WriteEffect.NO_WRITE
    running.unsent = same_row and not _sent_every_file(running, taken, leaf, original_leaf, declared)
    if same_row and not running.unsent and wrote_nothing and running.whole:
        # The vault already had its copy, so the save is done and its input has nothing left to send.
        result = {**result, "redeemed": {"ref": ref, "state": write_intake.APPLIED}}
        outcome = write_intake._bounded_outcome(result)  # noqa: SLF001
        _finish(vault_root, intake_id, claim, (write_intake.APPLIED, None, None, outcome), committed=False,
                origin=_resend_origin(command, injected, resend_leaf))
        return result
    if not same_row or wrote_nothing:
        if same_row:
            _finish(vault_root, intake_id, claim, restore=taken.state, committed=False)
        if isinstance(result, Mapping):
            return {**_with_closing(result, running), "redeemed": {"ref": ref, "state": taken.state}}
        return result
    whole = running.effect is writer_lease.WriteEffect.COMPLETE
    if running.effect is writer_lease.WriteEffect.PARTIAL or (whole and (running.left_out or running.unsent)):
        incomplete = incomplete_save(leaf, running.left_out or result)
        if whole and running.unsent:
            incomplete = _without_a_file(incomplete, running.finds_copies)
        if incomplete is not None and "unapplied" in incomplete and _overrides_the_batch(taken.arguments, overrides):
            # `unapplied` and the per-row outcomes index the call that the overrides produced, not the input this row keeps.
            incomplete = {**incomplete, "remediation": f"{incomplete['remediation']} The positions count the rows or "
                          "files that the redeem sent, which its overrides changed from the kept input."}
        if incomplete is not None:
            # A file that failed is still to send, so the kept save stays in use until then.
            result = {**(_with_closing(result, running) if whole else result),
                      "redeemed": {"ref": ref, "state": write_intake.FAILED},
                      **({"saved_before": taken.saved} if taken.saved else {})}
            ending = (write_intake.FAILED, write_intake.INCOMPLETE_SAVE, incomplete, None)
            _finish(vault_root, intake_id, claim, ending, committed=True)
            return result
    if whole and not running.whole:
        return _unanswered(vault_root, intake_id, claim, write_intake.saved_without_reply(),
                           lost_reply(files=_must_check_copies(custody, leaf, declared)))
    if not whole:
        unknown = write_intake._unproved_replay_effect("redeemed save")  # noqa: SLF001 - the same receipt refusal
        _finish(vault_root, intake_id, claim, _unknown(unknown))
        raise unknown
    if isinstance(result, Mapping):
        result = {
            **result,
            "redeemed": {"ref": write_intake.ref_for(intake_id), "state": write_intake.APPLIED},
            # A partly saved capture's first attempt stored these; the redeem sent only the rest.
            **({"saved_before": taken.saved} if taken.saved else {}),
        }
    # The drainer's own bound on a stored outcome.
    outcome = write_intake._bounded_outcome(result)  # noqa: SLF001
    _finish(vault_root, intake_id, claim, (write_intake.APPLIED, None, None, outcome), committed=True,
            origin=_resend_origin(command, injected, resend_leaf))
    return result


def _unanswered(vault_root: Path, intake_id: str, claim: str | None, reply: Mapping[str, Any],
                lost: Mapping[str, Any]) -> dict[str, Any]:
    """End the row of a save that landed without its answer and may still lack a part (`lost`), and say so."""
    from . import write_intake

    _finish(vault_root, intake_id, claim, (write_intake.FAILED, write_intake.INCOMPLETE_SAVE, dict(lost), None),
            committed=True)
    unsure = ("so this answer cannot say whether every part was saved"
              if lost.get("reply_recorded") is False else "and the kept save still holds a file that this redeem did not store")
    return {**reply, "next_action": lost["remediation"], "user_summary": f"Saved, but its reply was lost, {unsure}.",
            "redeemed": {"ref": write_intake.ref_for(intake_id), "state": write_intake.FAILED}}


def _sent_every_file(running: Running, taken: _Taken, leaf: Mapping[str, Any], original: Mapping[str, Any] | None,
                     declared: write_intake_pins.FileParameters) -> bool:
    """Whether the redeem sent every file that the row keeps: an override can replace the list, or select one of it."""
    # An override can also select another command, which declares other file parameters.
    kept = write_intake_pins.files_sent(original or {}, write_intake_pins.parameters(taken.command, "leaf", None))
    return len(write_intake_pins.files_sent(leaf, declared)) >= len(kept) and write_intake_pins.sends_every_pin(
        leaf, running.vault_root, taken.file_states, running.stored, declared)


def _must_check_copies(custody: Any, leaf: Mapping[str, Any], declared: write_intake_pins.FileParameters) -> bool:
    """Whether a save that landed can have left a text or field out: a page that is there already answers for one of its
    files. A save that wrote its text found no earlier copy of that text."""
    return bool(custody is not None and custody.finds_copies and write_intake_pins.files_sent(leaf, declared))


def _resend_origin(command: Any, injected: tuple[Any, ...], leaf: Mapping[str, Any]) -> ReplayOrigin | None:
    """The identity that the caller's fresh MCP call of the merged save carries, as the intake derives it on admission.

    An applied row filed under it answers that call within its retry window instead of saving it a second time.
    None when the caller's call carries no MCP retry scope, or when the identity cannot be derived. A miss only
    leaves a later identical call to run as before; it never answers a different call.
    """
    from pydantic_core import to_jsonable_python

    from . import command_surface, writer_lease

    try:
        # The redeem's own call takes no implicit claim, so its leaf reads the scope that the MCP binding derives.
        scope = command_surface.mcp_retry_scope()
        if scope is None:
            return None
        call = command_surface.mcp_call_arguments(command, len(injected), leaf)
        return writer_lease.replay_origin(
            command, injected, {**to_jsonable_python(call), "implicit_idempotency_scope": scope},
        )
    except Exception:  # noqa: BLE001 - the row ends applied without a resend identity, as before
        log.debug("redeem could not derive the resend identity of a %s save", command.name, exc_info=True)
        return None


class _Taken:
    """A kept row that this redeem moved to `redeeming`, with what its merged call needs."""

    def __init__(self, row: Mapping[str, Any], key: str, claim: str | None) -> None:
        from . import write_intake

        self.key, self.claim = key, claim
        self.first_claim = row["resend_claim"]
        #: When the row was last refused, before this redeem took it.
        self.refused_at = row["updated_at"]
        self.state = str(row["state"])
        #: Whether an earlier send saved a part of this input. A refused redeem keeps this answer on the row (`_refused`).
        self.partial = row["error_code"] == write_intake.INCOMPLETE_SAVE
        self.command = str(row["command"])
        self.form = row["argument_form"] or "leaf"
        self.arguments = json.loads(row["arguments"])
        self.tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool")
        self.attempts = int(row["attempt_count"] or 0)
        self.fill = row["redeem_fill"]
        self.title = row["title"]
        self.read_first = bool(row["read_first"])
        self.target = (row["target_collection"], row["target_item"])
        self.superseded = row["superseded_at"] is not None
        self.written_since = self.superseded or bool(row["written_since"])
        target = json.loads(row["resolved_target"]) if row["resolved_target"] else None
        self.resolved_target = (target[0], target[1]) if (
            isinstance(target, list) and len(target) == 2 and all(isinstance(part, str) for part in target)
        ) else None
        guard = json.loads(row["resolved_guard"]) if row["resolved_guard"] else None
        self.guard = guard if isinstance(guard, Mapping) else None
        self.scope = row["scope"]
        self.pins = write_intake_pins.pinned_ids(row["file_states"])
        self.saved = write_intake_pins.saved_before(row["file_states"])
        self.file_states = row["file_states"]


@dataclass(frozen=True, slots=True)
class Access:
    """The caller's reach over kept rows, checked once before the store is read.

    `reach` is the key range of the client registration whose saves the notice names to the caller, or None.
    `details` admits stored display text. A caller can reach its own row without that admission.
    """

    started_at: float
    scopes: Any
    current: Any
    reach: tuple[str, str] | None
    details: bool


def access(vault_root: Path, principal: Any) -> Access:
    """The receipt read's own login checks, for a call that acts on one kept row."""
    from . import write_intake, write_intake_access

    started_at = time.perf_counter()
    if principal is not None:
        # One issuer check, before the row is read. A repeat of an applied redeem lands here too,
        # so a refusal leaves the save's outcome unknown rather than claiming nothing was saved.
        write_intake._require_login(  # noqa: SLF001
            write_intake_access.release_state(principal, exact=True), write=True,
        )
    # Before the store opens: the stored-details check can reach the issuer and the policy.
    details = write_intake._stored_details_admitted(Path(vault_root), principal)  # noqa: SLF001
    reach = write_intake._registration_reach(principal, details)  # noqa: SLF001
    return Access(
        started_at,
        write_intake._read_scope(principal),  # noqa: SLF001
        write_intake.principal_record(principal) if principal is not None else None,
        reach,
        details,
    )


def reaches(conn: Any, intake_id: str, caller: Access, *, include_registration: bool = True) -> bool:
    """Whether the row `intake_id` is the caller's own or one that the notice names to it, read in its transaction.

    A caller redeems or prepares the same set it reads, so the notice never offers an act that the product refuses.
    """
    binding = conn.execute("SELECT principal FROM intake WHERE id = ?", (intake_id,)).fetchone()
    return reaches_binding(conn, binding, caller, include_registration=include_registration)


def reaches_binding(conn: Any, binding: Any, caller: Access, *, include_registration: bool = True) -> bool:
    """Apply the same reach check to a binding that the caller already read."""
    from . import write_intake_access

    return (write_intake_access.exact_lookup_matches(conn, binding, caller.current, caller.scopes)
            or (include_registration and write_intake_access.in_range(binding, caller.reach)))


def _settle_own_claims(vault_root: Path, intake_id: str, caller: Access) -> None:
    """Have the store say how the first call of this row ended, and the same call sent again, where only it knows.

    Before `_take`, whose write transaction must not wait for the store. A failure leaves the claims open, and
    `_take` answers from them as they stand.
    """
    from . import write_intake, write_intake_kept, write_intake_sweep

    root = Path(vault_root).resolve(strict=False)
    try:
        deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
        with write_intake._store(root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            if not reaches(conn, intake_id, caller):
                return
            resend = "resend_claim" if write_intake_kept._names_resend_claims(conn) else "NULL"  # noqa: SLF001
            row = conn.execute(f"SELECT claim_key, {resend} FROM intake WHERE id = ? AND kept_custody = 1",
                               (intake_id,)).fetchone()
        if row is not None and any(row):
            own, again = row
            write_intake_sweep.settle_named(
                root, {key for key in (own, (again or "").partition(":")[2]) if key})
    except FileNotFoundError:
        return  # no store: `_take` says that the reference names nothing
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError, OpError):
        log.warning("the earlier claims of a kept save could not be settled", exc_info=True)


def _take(
    vault_root: Path, ref: str, intake_id: str, principal: Any, overrides: Mapping[str, Any], caller: Access,
) -> _Taken | _PendingSettlement | dict[str, Any]:
    """Move the row to `redeeming` under one conditional update, or answer without a dispatch."""
    from . import write_intake, write_intake_access, write_intake_kept, writer_lease

    started_at = caller.started_at
    owner = writer_lease.get_manager().idempotency.owner_id
    if owner is None:
        # Without its process lock, no sweep could ever tell that this redeem died.
        raise _busy("Not sent: Evermatter cannot send a kept save right now.")
    try:
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            row = None
            if reaches(conn, intake_id, caller):
                unresolved = write_intake_access.unresolved_effect_sql()
                titled = write_intake._has_table(conn, "intake_titles")  # noqa: SLF001
                resend = "resend_claim" if write_intake_kept._names_resend_claims(conn) else "NULL AS resend_claim"  # noqa: SLF001
                title = ("(SELECT title FROM intake_titles WHERE intake_titles.seq = intake.seq)"
                         if titled else "NULL")
                row = conn.execute(
                    "SELECT state, command, arguments, argument_form, surface, attempt_count, "
                    "redeem_key, redeem_fill, outcome, error_code, kept_custody, owner_attempt, target_collection, generation, "
                    "target_item, resolved_target, superseded_at, updated_at, "
                    f"json_extract(outcome, '{write_intake_kept.WRITTEN_SINCE}') AS written_since, "
                    f"scope, file_states, resolved_guard, {title} AS title, {resend}, {write_intake_kept.unknown_columns(conn)}"
                    # A superseded unknown save keeps its unknown code in the `kept` state: no redeem runs it either.
                    f"({unresolved} OR error_code IS '{write_intake_kept.OUTCOME_UNKNOWN}') AS unresolved "
                    "FROM intake WHERE id = ?",
                    (intake_id,),
                ).fetchone()
            if row is None or not row["kept_custody"]:
                raise write_intake.reference_unavailable(started_at, lookup=False)
            key = idempotency_key(ref, overrides, row["generation"])
            # The row records the claim that its merged call takes, so a sweep can tell whose claim it is.
            claim = writer_lease.explicit_claim_key(Path(vault_root), key, getattr(principal, "audience_id", None))
            ref = write_intake.ref_for(intake_id)
            prior_claim = row["redeem_key"]
            if row["state"] == write_intake_kept.REDEEMING:
                if claim is not None and prior_claim is not None and row["owner_attempt"] == owner:
                    identity = (Path(vault_root).resolve(), intake_id, prior_claim)
                    with _PENDING_SETTLEMENTS_LOCK:
                        pending = _PENDING_SETTLEMENTS.get(identity)
                    if pending is not None and (pending.request_claim == claim or _ran_as_first_call(row, overrides)):
                        return pending
                raise _busy("Not sent: this kept save is being sent already.")
            if prior_claim is not None:
                identity = (Path(vault_root).resolve(), intake_id, prior_claim)
                with _PENDING_SETTLEMENTS_LOCK:
                    _PENDING_SETTLEMENTS.pop(identity, None)
            if row["state"] == write_intake.APPLIED:
                return _applied(ref, row, claim, overrides)
            if row["unresolved"]:
                from .write_intake_settle import unknown_step

                # The row stores no mark of whether a redeem or the first send left it unknown (the sweep clears
                # the redeem's key), so this refusal keeps the first send's step. The redeem's own reply knows.
                help_text = (unknown_step(row["title"], read_first=bool(row["read_first"]))
                             if row["state"] == write_intake.FAILED
                             else "It was settled as superseded. If the person still wants the change, send it again.")
                raise OpError(
                    "KEPT_SAVE_NEEDS_OWNER",
                    "Not sent: nobody knows whether this save landed, so it is not sent again.",
                    help_text,
                    details={"committed": False, "ref": ref, "fate": _REDEEM_WROTE_NOTHING},
                )
            if (
                row["state"] not in (write_intake_kept.KEPT, write_intake.FAILED)
                or row["arguments"] is None
            ):
                from . import write_intake_settle

                # Nothing to send: the agent sends the save again itself.
                raise OpError(
                    "KEPT_SAVE_INPUT_MISSING",
                    write_intake_settle.input_not_kept(row["target_item"] is not None),
                    "Send the save again once with its full arguments.",
                    details={"committed": False, "ref": ref},
                )
            try:
                # The same call may have been sent again since, and its landing could not close the row.
                resent = write_intake_kept.resent(conn, intake_id, writer_lease.get_manager().idempotency)
            except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
                raise _busy("Not sent: Evermatter could not check whether this save landed already.") from error
            if resent == "open":
                raise _busy("Not sent: the same save is being sent again already.")
            if resent is not None and resent != "applied":
                raise OpError(
                    "KEPT_SAVE_NEEDS_OWNER",
                    "Not sent: the same save was sent again and may have landed, at least in part.",
                    _resent_step(row["title"], partly=resent == "partial"),
                    details={"committed": False, "ref": ref, "fate": _REDEEM_WROTE_NOTHING},
                )
            if resent is None:
                conn.execute(
                    "UPDATE intake SET state = ?, redeem_key = ?, owner_attempt = ?, owner_phase = ?, "
                    "updated_at = ? WHERE id = ? AND state = ?",
                    (
                        write_intake_kept.REDEEMING,
                        claim,
                        owner,
                        BEFORE_CLAIM,
                        time.time(),
                        intake_id,
                        row["state"],
                    ),
                )
                return _Taken(row, key, claim)
    except FileNotFoundError:
        raise write_intake.reference_unavailable(started_at, lookup=False) from None
    return _applied(ref, row, claim, overrides)


def _applied(ref: str, row: Mapping[str, Any] | None, claim: str | None,
             overrides: Mapping[str, Any]) -> dict[str, Any]:
    """A redeem of an applied row: its own first outcome, else a reply that writes nothing.

    That reply leads with a correction in `overrides`, which this redeem did not save, unless this same redeem applied
    the row before. Another login's redeem may have saved the same correction, so the next step reads first.
    """
    from . import write_intake

    outcome = json.loads(row["outcome"]) if row is not None and row["outcome"] else None
    outcome = outcome if isinstance(outcome, Mapping) else {}
    mine = row is not None and claim is not None and (row["redeem_key"] == claim or _ran_as_first_call(row, overrides))
    if mine and "redeemed" in outcome:
        return outcome  # the reply of the redeem that applied it; a sweep leaves none
    reply = {
        "user_summary": (
            "Already saved: this kept save was applied earlier, so nothing was written now."
        ),
        "outcome": "already_applied",
        "mutated": False,
        "redeemed": {"ref": ref, "state": write_intake.APPLIED},
    }
    # The value that only fills the row's slot corrects nothing.
    applied_by_this = mine and not outcome.get("settled_by_resend")
    if row is not None and not applied_by_this and set(overrides) - {row["redeem_fill"]}:
        reply["user_summary"] = ("This correction was not saved now: the kept save was applied earlier, so nothing was "
                                 "written.")
        reply["next_step"] = "Read what is saved now. If it lacks the correction, send the correction as a new save."
    return reply


def _ran_as_first_call(row: Mapping[str, Any], overrides: Mapping[str, Any]) -> bool:
    """Whether the redeem that holds or ended the row ran under the claim of the row's first call (`_first_claim`).

    Its merged call was that call, so a redeem without overrides is the same one.
    """
    first = (row["resend_claim"] or "").partition(":")[2]
    return bool(first) and not overrides and row["redeem_key"] == first


def _first_claim(taken: _Taken, command: Any, leaf: Mapping[str, Any]) -> str | None:
    """The claim of the row's first call for a merged call that is that very call, or None for a claim of its own.

    One save has one claim, whoever asks for it: the same call sent again beside the redeem waits for it, or the redeem
    for that call. It holds for the saves that one transaction holds whole. A claim that keeps a refusal would only repeat
    it, and one that landed before the row's last refusal is another save (`write_intake_kept.resent`), so the redeem
    then runs under its own. Raises where the claim is busy or cannot be read.
    """
    from . import save_route, writer_lease

    if (first := taken.first_claim) is None:
        return None
    try:
        if not (writer_lease.takes_claim(first, command, leaf) and save_route.is_whole(command, leaf)):
            return None
        claims = writer_lease.get_manager().idempotency
        standing = claims.standings([first]).get(first)
        free = standing is None or standing[0] == "unknown" and claims.ended_cancelled(first.partition(":")[2])
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
        raise _busy("Not sent: Evermatter could not check whether this save landed already.") from error
    if free or standing[0] == "applied" and standing[1] >= taken.refused_at:
        return first
    if standing[0] == "open":
        raise _busy("Not sent: the same save is being sent again already.")
    return None


def _landed_meanwhile(taken: _Taken) -> bool:
    """Whether the row's first call was sent again and landed after this redeem took the row. False where nobody can say."""
    from . import writer_lease

    if (first := taken.first_claim) is None:
        return False
    try:
        standing = writer_lease.get_manager().idempotency.standings([first]).get(first)
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError):
        return False
    return standing is not None and standing[0] == "applied" and standing[1] >= taken.refused_at


def _still_being_saved(error: Exception) -> bool:
    from .cli_ops import public_refusal

    return (public_refusal(error) or {}).get("code") == "MUTATION_ACKNOWLEDGEMENT_PENDING"


def _merged_call(
    vault_root: Path, row: _Taken, overrides: Mapping[str, Any]
) -> tuple[Any, tuple[Any, ...], dict]:
    """The target command, its injected arguments and its leaf call.

    They are validated as a direct call of the row's argument form is validated.
    """
    from . import commands
    from .command_surface import resolve_command
    from .public_surface import public_surface

    surface_commands = commands.product_commands_for("mcp")
    merged = merge(row.arguments, overrides)
    declared = write_intake_pins.parameters(row.command, row.form, row.tool)
    missing, handles = write_intake_pins.unattached(merged, row.file_states, declared)
    if missing:
        # The row dropped a link that it never staged, at its grace end (`drop_links`).
        raise OpError(
            "KEPT_FILE_LINK_DROPPED",
            f"the link to {', '.join(missing)} was dropped when this kept save's grace ended, "
            "so the file must be attached again.",
            "Send the save's whole file list in `overrides`, with a new `download_url` for each "
            "file named; the diagnostics list the files that the save sends now.",
            details={"committed": False, "attach_again": missing, "files": handles},
        )
    if row.form == "wire" and isinstance(row.tool, str):
        # The typed tool's own wire model and translation, which name every failing field.
        command, leaf = public_surface().resolve(
            row.tool, merged, surface_commands, strict=True, passthrough=frozenset()
        )
    else:
        command = resolve_command(row.command, surface_commands)
        if command is None:
            raise OpError(
                "INVALID_OPERATION",
                f"{row.command} is not available on this server.",
                details={"committed": False},
            )
        if unknown := sorted(set(merged) - {param.name for param in command.params}):
            raise OpError(
                "INVALID_ARGUMENT",
                f"{row.command} takes no {', '.join(unknown)}",
                "Remove each named field with a null in `overrides`.",
                details={"committed": False},
            )
        # The grouped command's own argument rules and types.
        checked = public_surface()._checked  # noqa: SLF001
        stored_fields = frozenset(row.arguments.keys() - overrides.keys())
        leaf = checked(row.command, command, dict(merged), strict=True, stored_fields=stored_fields)
    if command.needs_schema:
        from . import schema as schema_module

        return command, (vault_root, schema_module.load_source_schema(vault_root)), leaf
    return command, (vault_root,), leaf


def _uncommitted(error: Exception) -> bool:
    """Whether a refusal proves that nothing was written, read as the seam reads one it keeps."""
    from . import write_intake_kept

    return write_intake_kept.commit_answer(error) is False


_GENERIC_OVERRIDE_REFUSAL = "The save was refused. Correct the input and send your overrides again."
# A key is named back only when it has a field name's shape: a key that carries other text is counted, never stored.
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def _override_fields(taken: _Taken, overrides: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The override keys that are fields of the kept save's tool, and those that are not.

    Both lists are empty when the tool's fields cannot be read.
    """
    from . import commands
    from .command_surface import resolve_command
    from .public_tools import TOOLS

    if taken.form == "wire":
        tool = TOOLS.get(taken.tool or "")
        names = set(tool.model.model_fields) if tool is not None else None
    else:
        command = resolve_command(taken.command, commands.product_commands_for("mcp"))
        names = {param.name for param in command.params} if command is not None else None
    if names is None:
        return [], []
    keys = {str(key) for key in overrides}
    return sorted(keys & names), sorted(keys - names)


def _override_refusal(
    code: str, fields: list[str] | None = None, unknown: list[str] | None = None, tool: str | None = None,
) -> _Ending:
    """Record the refusal code and declared field names. Validator prose can contain transformed values."""
    from . import cli_ops, write_intake_kept

    stored: dict[str, Any] = {"code": code, "message": _GENERIC_OVERRIDE_REFUSAL}
    if fields:
        stored["overrides_fields"] = fields
        stored["message"] = f"The save was refused. Check these override fields: {', '.join(fields)}."
        stored["remediation"] = "Send the corrected overrides again."
    elif unknown and tool:
        named = [key for key in unknown if _FIELD_NAME.fullmatch(key)]
        others = len(unknown) - len(named)
        parts = [f"`{key}`" for key in named] + ([f"{others} other key{'s' if others != 1 else ''}"] if others else [])
        verb = "is" if len(unknown) == 1 else "are"
        stored["overrides_unknown"] = named
        stored["message"] = f"The save was refused: {', '.join(parts)} {verb} not a field of {tool}."
        stored["remediation"] = cli_ops.remediation_for(code) or (
            f"Send the overrides again under the field names that {tool} takes."
        )
    stored[write_intake_kept.OVERRIDES_NOT_KEPT] = True
    return write_intake_kept.KEPT, code, stored, None


def _refused(error: Exception, taken: _Taken, overrides: Any) -> _Ending | None:
    """The ending of a refused redeem: the row returns to `kept` with the refusal.

    None leaves a row that was saved in part as it was. Its answer names what is left; without it the whole batch
    would be offered again and could store a file twice.
    """
    return None if taken.partial else _returned(error, taken, overrides)


def _returned(error: Exception, taken: _Taken | None = None, overrides: Any = None) -> _Ending:
    """A refusal returns the row to `kept` with that refusal: nothing was written.

    When the redeem sent overrides, store only the code and declared fields.
    """
    from . import cli_ops, write_intake_kept

    refusal = cli_ops.public_refusal(error) or {"code": "OP_ERROR"}
    code = str(refusal.get("code") or "OP_ERROR")
    if overrides:
        if taken is None or not isinstance(overrides, Mapping):
            return _override_refusal(code)
        fields, unknown = _override_fields(taken, overrides)
        return _override_refusal(code, fields, unknown, taken.tool if taken.form == "wire" else taken.command)
    stored: dict[str, Any] = {
        name: refusal[name]
        for name in ("code", "message", "remediation")
        if refusal.get(name) is not None
    }
    return write_intake_kept.KEPT, code, stored, None


def _resent_step(title: Any, *, partly: bool) -> str:
    """The step of a kept save whose own call was sent again and may have landed.

    That call sent once more saves it and closes the row, unless it landed in part: its landed parts would be written
    again. A memory that takes no dismissal yet names none.
    """
    from . import write_intake_kept
    from .write_intake_settle import named

    closing = "dismiss the kept save" if write_intake_kept.person_parts_on() else "leave the kept save as it is"
    if partly:
        steps = f"If it does not hold all of this save, send only what is missing as a new save. Then {closing}."
    else:
        steps = f"If it does not hold this save, send the same call again, unchanged. If it does, {closing}."
    return f"Read {named(title)} once. {steps}"


def incomplete_save(arguments: Mapping[str, Any], result: Any, *,
                    attached_source: bool = False) -> dict[str, Any] | None:
    """The failure of a save that landed without all of its input, else None: rows or files it did not apply, a text
    or field of a file that was there already, or a relation of a new page (`mutation_terminal.left_input_out`)."""
    from . import relation_barrier, write_intake
    from .mutation_terminal import (
        input_not_recorded,
        not_recorded_step,
        omitted_input,
        recap_links_not_saved,
        relations_not_saved,
    )

    if (unapplied := write_intake._incomplete_save(  # noqa: SLF001 - the drainer's own
        arguments, result, attached_source=attached_source,
    )) is not None:
        return unapplied
    if edges := relations_not_saved(result):
        step = result.get("next_action") or "Read the page, and add each relation that it lacks."
        return {"code": write_intake.INCOMPLETE_SAVE, "committed": True,
                "message": relation_barrier.left_out_outcome(edges, preview=False),
                "remediation": f"{step} {_closing_step()}"}
    if recap_links_not_saved(result):
        return {"code": write_intake.INCOMPLETE_SAVE, "committed": True,
                "message": "the recap was saved without some of the links it was given",
                "remediation": "Compare the kept links with the recap. Add the missing links that the vault can resolve."}
    if not (names := omitted_input(result)):
        return None
    step = (not_recorded_step(result) if input_not_recorded(result) else
            "Compare the kept input with what was saved. Send only the missing input.")
    return {"code": write_intake.INCOMPLETE_SAVE, "committed": True,
            "message": f"the save landed without its {', '.join(names)}",
            "remediation": f"{step} {_closing_step()}"}


def lost_reply(*, files: bool = False) -> dict[str, Any]:
    """The failure of a save that landed and lost the reply that could say what it left out.

    `reply_recorded` false gives the row's next redeem a key of its own (`_end`): under the same key it would read this
    save's claim, which has no answer either.
    """
    from . import write_intake

    step = ("Redeem the kept save again. The redeem checks the stored files for anything missing." if files
            else "Compare the kept input with what was saved. Send only what is missing.")
    return {"code": write_intake.INCOMPLETE_SAVE, "committed": True, "reply_recorded": False,
            "message": "the save landed and its reply was lost, so the service cannot tell whether it saved every part",
            "remediation": step}


def _send_every_file(finds_copies: bool) -> str:
    """What to do with a kept save that still holds a file which the redeem did not send. A save that finds no earlier
    copy, such as an owner-only Source without a key, would store the files that are saved already a second time."""
    from . import write_intake_kept

    dismissable = write_intake_kept.person_parts_on()
    holds = "The kept save still holds a file that this redeem did not store."
    if not finds_copies:
        closing = "dismiss the kept save" if dismissable else "leave the kept save as it is"
        return (f"{holds} Check which of its files are saved, because a redeem can store a saved one a second time. Redeem "
                f"it with `files` naming only the missing ones, if any, then {closing}.")
    unwanted = "dismiss it or " if dismissable else ""
    return (f"{holds} Redeem it again without an override that replaces its file list or selects one file. If that file "
            f"is not wanted, {unwanted}leave the kept save as it is.")


def _without_a_file(incomplete: Mapping[str, Any] | None, finds_copies: bool) -> dict[str, Any]:
    """The failure of a redeem that left out a kept file. The next redeem names again what else is missing."""
    from . import write_intake

    message = "the redeem does not show that the vault holds every file of the kept save"
    if incomplete is not None:
        message = f"{incomplete['message']}; {message}"
    return {"code": write_intake.INCOMPLETE_SAVE, "committed": True, **(incomplete or {}), "message": message,
            "remediation": _send_every_file(finds_copies)}


def _closing_step() -> str:
    """What to do with a kept save once the vault holds all of it. A memory that takes no dismissal yet names none."""
    from . import write_intake_kept

    return ("Once it is saved, dismiss the kept save." if write_intake_kept.person_parts_on()
            else "Once it is saved, leave the kept save as it is.")


def _with_closing(result: Mapping[str, Any], running: Running) -> dict[str, Any]:
    """The reply whose next step names what was not saved, with what to do with the kept save after it."""
    step = result.get("next_action")
    if running.unsent:
        return {**result, "next_action": " ".join(filter(None, (step, _send_every_file(running.finds_copies))))}
    return {**result, **({"next_action": f"{step} {_closing_step()}"} if running.left_out and step else {})}


def _wrote_nothing() -> _Ending:
    """A redeem whose save ran and wrote nothing returns the row to `kept`, with that reason for the notice to state."""
    from . import write_intake_kept, write_intake_settle

    reason = {"code": write_intake_settle.NOT_LANDED_CODE, "message": "The redeemed save ran and wrote nothing.",
              "remediation": "Read its target first: it may already hold this change."}
    return write_intake_kept.KEPT, write_intake_settle.NOT_LANDED_CODE, reason, None


def _unknown_reply(error: Exception, taken: _Taken) -> Exception:
    """The refusal of a redeem whose outcome is now unknown. It advises no retry: a second redeem is refused."""
    from .write_intake_settle import unknown_step
    from .writer_lease import _HeadUnreported

    if not isinstance(error, OpError):
        return error
    details = error.details or {}
    # A fault that states its commit is known: its own reply says what to send next. A head report still owed is the
    # exception, because its own advice is the same-identity retry that a second redeem refuses.
    committed = details.get("committed") is True or (details.get("outcome") or {}).get("committed") is True
    if committed and not isinstance(error, _HeadUnreported):
        return error
    details = {key: value for key, value in details.items() if key != "retry_after_ms"}
    step = unknown_step(taken.title, read_first=taken.read_first, redeemed=True)
    # The fault's own remediation, or its code's default, may advise that same retry; the settlement step replaces it.
    return OpError(error.code, error.message, step,
                   details={**details, "committed": None, "fate": f"Whether it was saved is not known. {step}"})


def _unknown(error: Exception, overrides: Any = None) -> _Ending:
    """An outcome nobody can tell: the row fails as outcome unknown and keeps its input."""
    from . import cli_ops, write_intake, write_intake_access

    refusal = cli_ops.public_refusal(error) or {}
    fields = ("code",) if overrides else ("code", "message")
    stored = {name: refusal[name] for name in fields if refusal.get(name) is not None}
    return (
        write_intake.FAILED,
        write_intake_access.UNKNOWN_EFFECT,
        {**stored, "committed": None},
        {"outcome_unknown": True},
    )


def _finish(
    vault_root: Path,
    intake_id: str,
    claim: str | None,
    ending: _Ending | None = None,
    *,
    restore: str | None = None,
    committed: bool | None = None,
    request_claim: str | None = None,
    origin: ReplayOrigin | None = None,
    refused_at: float | None = None,
) -> None:
    """Retry a failed final transition with the same claim and no prior reply content."""
    from . import write_intake, write_intake_kept

    try:
        if ending is None:
            _release(vault_root, intake_id, claim, restore, refused_at=refused_at)
        else:
            _end(vault_root, intake_id, claim, ending, origin=origin)
    except (OSError, sqlite3.Error, OpError) as error:
        if claim is not None:
            identity = (Path(vault_root).resolve(), intake_id, claim)
            applied = ending is not None and ending[0] == write_intake.APPLIED
            incomplete = ending[2] if ending is not None and ending[1] == write_intake.INCOMPLETE_SAVE else None
            refused = None
            if (ending is not None and ending[0] == write_intake_kept.KEPT and ending[2]
                    and ending[2].get(write_intake_kept.OVERRIDES_NOT_KEPT)):
                refused = ending[1]
            with _PENDING_SETTLEMENTS_LOCK:
                _PENDING_SETTLEMENTS[identity] = _PendingSettlement(
                    claim, request_claim or claim, restore, applied, committed, incomplete, origin, refused, refused_at,
                )
        raise _settlement_pending(committed) from error


def _settlement_pending(committed: bool | None) -> OpError:
    from . import writer_lease

    if committed is True:
        return writer_lease._PostCommitOutcomeUncertain()  # noqa: SLF001
    if committed is False:
        return _busy("Nothing was saved. The kept save's receipt update is pending.")
    return OpError(
        "MUTATION_ACKNOWLEDGEMENT_PENDING",
        "The kept save's receipt update is pending.",
        "Send the same redeem again to finish updating the receipt.",
        details={"status": "uncertain", "committed": None},
    )


def _retry_settlement(vault_root: Path, intake_id: str, pending: _PendingSettlement) -> dict[str, Any]:
    from . import write_intake

    identity = (Path(vault_root).resolve(), intake_id, pending.claim)
    with _PENDING_SETTLEMENTS_LOCK:
        if _PENDING_SETTLEMENTS.get(identity) is not pending:
            raise _settlement_pending(pending.committed)
        del _PENDING_SETTLEMENTS[identity]
    ref = write_intake.ref_for(intake_id)
    if pending.restore is not None:
        refusal = _override_refusal(pending.override_refusal) if pending.override_refusal else None
        _finish(vault_root, intake_id, pending.claim, refusal, restore=pending.restore,
                committed=pending.committed, request_claim=pending.request_claim, refused_at=pending.refused_at)
        summary = "The original save is still kept."
        if refusal:
            summary += " Send your overrides again."
        if pending.committed is None:
            # A different target's edit ran under its own key, so sending the same redeem again reads its outcome.
            summary += " The other change may have been saved; send the same redeem again to read what happened to it."
        return {
            "user_summary": summary,
            **({"mutated": False} if pending.committed is False else {"committed": None}),
            "redeemed": {"ref": ref, "state": refusal[0] if refusal else pending.restore},
        }
    if pending.incomplete is not None:
        ending = (write_intake.FAILED, write_intake.INCOMPLETE_SAVE, pending.incomplete, None)
        _finish(vault_root, intake_id, pending.claim, ending, committed=pending.committed)
        return {
            **pending.incomplete,
            "redeemed": {"ref": ref, "state": write_intake.FAILED},
        }
    if pending.applied:
        reply = _applied(ref, None, pending.claim, {})
        _finish(vault_root, intake_id, pending.claim, (write_intake.APPLIED, None, None, reply),
                committed=pending.committed, origin=pending.origin)
        return reply
    unknown = write_intake._unproved_replay_effect("redeemed save")  # noqa: SLF001 - the same receipt refusal
    _finish(vault_root, intake_id, pending.claim, _unknown(unknown), committed=pending.committed)
    raise unknown


def _end(vault_root: Path, intake_id: str, claim: str | None, ending: _Ending, *, unknown_row: bool = False,
         origin: ReplayOrigin | None = None) -> None:
    """Write the redeem's outcome onto its own row, only while this redeem still holds it.

    `unknown_row`: the row is one this redeem's claim left failed with an unknown outcome, which the sweep settles.
    `origin`: an applied row is filed under the identity of the caller's fresh call of the merged save, as a queued
    row is filed under its call's, so that call is answered with this save.
    A row whose save landed without its answer moves to its next generation (`lost_reply`).
    """
    from . import write_intake, write_intake_kept

    held = write_intake_kept.unknown_redeem_sql() if unknown_row else "state = ?"
    state, code, error, outcome = ending
    now = time.time()
    applied = state == write_intake.APPLIED
    returned = state == write_intake_kept.KEPT
    unanswered = error is not None and error.get("reply_recorded") is False
    resend = origin if applied else None
    pins: tuple[str, ...] = ()
    with write_intake._write(vault_root) as conn:  # noqa: SLF001
        ended = conn.execute(
            "UPDATE intake SET state = ?, error_code = ?, error = COALESCE(?, error), "
            "outcome = COALESCE(?, outcome), updated_at = ?, finished_at = ?, "
            "owner_attempt = NULL, owner_phase = NULL, attempt_count = attempt_count + ?, "
            "generation = generation + ?, arguments = CASE WHEN ? THEN NULL ELSE arguments END, "
            "redeem_key = CASE WHEN ? THEN NULL ELSE redeem_key END, "
            "origin = COALESCE(?, origin), origin_ttl = COALESCE(?, origin_ttl) "
            f"WHERE id = ? AND {held} AND redeem_key IS ?",
            (
                state,
                code,
                write_intake._report_json(error) if error else None,  # noqa: SLF001
                write_intake._report_json(outcome) if outcome else None,  # noqa: SLF001
                now,
                None if returned else now,
                int(returned),
                int(unanswered),
                applied,
                returned,
                resend.intake_key if resend is not None else None,
                resend.expires_after if resend is not None else None,
                intake_id,
                *(() if unknown_row else (write_intake_kept.REDEEMING,)),
                claim,
            ),
        ).rowcount
        if ended and applied:
            # The save landed: its kept files go with its input.
            pins = write_intake_pins.drop(conn, intake_id)
    write_intake_pins.release(vault_root, pins)
    if ended and resend is not None:
        write_intake._note_finished(  # noqa: SLF001 - the claim index that admits a fresh call
            vault_root, resend.intake_key, intake_id, now + resend.expires_after, state=write_intake.APPLIED,
        )


def _kept(error: Exception, intake_id: str, row: _Taken, overrides: Any) -> Exception:
    """The refusal, marked as kept on the same row, with the redeem that sends it again, its overrides included."""
    from . import write_intake, write_intake_kept, write_intake_refused

    if not write_intake.refuses_login(error):
        write_intake_kept.mark(
            error, write_intake_kept.Keeping(intake_id, attempts=row.attempts + 1), fill=row.fill,
            overrides=overrides,
            places=write_intake_kept.place_slots(
                merge(row.arguments, overrides or {}), row.tool, write_intake_refused.arguments(error, row.tool),
                write_intake_refused.missing(error)),
        )
    return error


def _busy(message: str) -> OpError:
    return OpError(
        "MUTATION_BUSY",
        message,
        "Wait a moment, then send the same redeem again; it runs once.",
        details={"status": "retryable", "committed": False, "retry_after_ms": _BUSY_RETRY_MS},
    )


def claimed(key: str) -> None:
    """Record on the running redeem's row that its merged call holds its claim `key`.

    The dispatcher calls it once the claim exists and before the leaf runs. A phase that cannot
    be written refuses the call before it writes anything: a redeem that dies after its claim
    expired must be known to have run, never sent again. So does the same call in the queue, which runs it there.
    """
    from . import write_intake, write_intake_kept

    running = write_intake._REDEEM.get()  # noqa: SLF001
    if isinstance(running, Running) and running.claim == key:
        _move_claim(running, key, running.phase)
        if running.first_call is not None:
            try:
                running.overtaken = write_intake_kept.queued_since(running.vault_root, running.intake_id)
            except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
                running.overtaken = True
                raise _busy("Not sent: Evermatter could not check whether this save landed already.") from error
            if running.overtaken:
                raise _busy("Not sent: the same save is being sent again already.")
        running.started = True


def _move_claim(running: Running, claim: str | None, phase: str) -> None:
    """Set this redeem's dispatch claim and phase while it owns the row."""
    from . import write_intake, write_intake_kept

    try:
        with write_intake._write(running.vault_root) as conn:  # noqa: SLF001
            moved = conn.execute(
                "UPDATE intake SET redeem_key = ?, owner_phase = ? "
                "WHERE id = ? AND state = ? AND redeem_key IS ?",
                (claim, phase, running.intake_id, write_intake_kept.REDEEMING, running.claim),
            ).rowcount
    except Exception as error:  # noqa: BLE001 - refused before the leaf: nothing was written
        raise _busy("Not sent: Evermatter is busy.") from error
    if moved != 1:
        raise _busy("Not sent: this kept save changed while it was being sent.")


def detach(vault_root: Path) -> Running | None:
    """Give an accepted request the original row's hold if its caller stops waiting."""
    from . import write_intake

    running = write_intake._REDEEM.get()  # noqa: SLF001
    if (
        isinstance(running, Running)
        and _other_target_state(running.phase) is not None
        and running.caller_thread == get_ident()
        and running.vault_root == vault_root
        and not running.detached
    ):
        running.detached = True
        return running
    return None


def release_detached(running: Running) -> None:
    """Return the original row after the accepted request finishes."""
    try:
        _finish(running.vault_root, running.intake_id, running.claim,
                restore=_other_target_state(running.phase), request_claim=running.request_claim)
    except OpError:
        # `_finish` left the restore pending for a resend or the sweep (`finish_pending_restores`).
        # The worker must still settle its other receipts, so this never raises.
        log.warning("a detached redeem could not return its kept row; the sweep will", exc_info=True)


def _other_target_state(phase: str | None) -> str | None:
    from . import write_intake, write_intake_kept

    if phase == _OTHER_TARGET_KEPT:
        return write_intake_kept.KEPT
    if phase == _OTHER_TARGET_FAILED:
        return write_intake.FAILED
    return None


def finish_pending_restores(vault_root: Path) -> int:
    """Return this process's own `redeeming` rows whose restore failed; the number returned.

    A restore carries no content and needs no caller, so a pass finishes it, where only a resend or
    a restart would. A pending outcome (`applied`, partial or unknown) stays for its own redeem.
    """
    root = Path(vault_root).resolve()
    with _PENDING_SETTLEMENTS_LOCK:
        restores = [(identity[1], pending) for identity, pending in _PENDING_SETTLEMENTS.items()
                    if identity[0] == root and pending.restore is not None]
    returned = 0
    for intake_id, pending in restores:
        # A resend that took the entry first finishes it; a restore that fails again stays pending.
        with suppress(OpError):
            _retry_settlement(vault_root, intake_id, pending)
            returned += 1
    return returned


def sweep_dead(vault_root: Path, manager: Any, limit: int) -> int:
    """End this vault's `redeeming` rows whose process is provably gone; the number ended.

    By the row's phase and its claim (design decision 11):

    1. `before_claim` and no claim: the merged call never ran, so the row returns to `kept`.
    2. A terminal claim: the row takes its outcome, as a live redeem would.
    3. An open claim whose owner is gone: the retry path's transition first, then case 2.
    4. `claimed` and no claim: the claim expired, so nobody knows the outcome; the row waits for
       the owner and never returns to `kept`.
    5. A different target: once the dispatch cannot still run, restore the original state.
    """
    from . import write_intake, write_intake_kept

    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        store = write_intake._store(vault_root, mode="read", deadline=deadline)  # noqa: SLF001
        with store as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
            if "owner_phase" not in columns:
                return 0  # a store from before kept rows holds no redeem
            rows = conn.execute(
                "SELECT id, redeem_key, owner_attempt, owner_phase, command, principal FROM intake "
                "WHERE state = ? ORDER BY seq LIMIT ?",
                (write_intake_kept.REDEEMING, limit),
            ).fetchall()
    except FileNotFoundError:
        return 0
    ended = 0
    for intake_id, claim, owner, phase, *caller in rows:
        if not manager.idempotency.process_gone(owner):
            continue
        stands, found = _claim_stands(vault_root, manager, claim, caller=caller)
        if stands == "open":
            continue  # its claim's owner may still run: the next pass reads it again
        if (state := _other_target_state(phase)) is not None:
            _release(vault_root, intake_id, claim, state)
        elif stands == "uncommitted" or (stands == "missing" and phase == BEFORE_CLAIM):
            _release(vault_root, intake_id, claim)
        elif (ending := _settled(vault_root, intake_id, stands, found)) is not None:
            _end(vault_root, intake_id, claim, ending)
        else:
            _end(vault_root, intake_id, claim, _swept_unknown())
        ended += 1
    return ended + _sweep_unknown(vault_root, manager, limit)


#: Where the next pass over a vault's unknown redeem rows starts, so rows that stay unknown never starve later ones.
_UNKNOWN_AFTER: dict[Path, int] = {}


def _sweep_unknown(vault_root: Path, manager: Any, limit: int) -> int:
    """Settle a redeem that ended with an unknown outcome once its claim says how the save ended.

    A complete save ends applied, a save that left parts unapplied ends `SAVE_INCOMPLETE` naming them, a
    refusal returns the row to `kept` with that refusal, and a completion that wrote nothing returns it to `kept`.
    An open or unreadable claim leaves it unknown; a missing one leaves it unknown and out of later passes.
    """
    from . import write_intake, write_intake_kept

    after = _UNKNOWN_AFTER.get(vault_root, 0)
    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            if not write_intake_kept.unknown_redeems_indexed(conn):
                return 0  # the index arrives with the store's next write
            rows = conn.execute(
                f"SELECT seq, id, redeem_key, command, principal FROM intake "
                f"INDEXED BY {write_intake_kept.UNKNOWN_REDEEM_INDEX} "
                f"WHERE {write_intake_kept.unknown_redeem_sql()} AND seq > ? ORDER BY seq LIMIT ?",
                (after, limit),
            ).fetchall()
    except FileNotFoundError:
        return 0
    _UNKNOWN_AFTER[vault_root] = rows[-1][0] if len(rows) == limit else 0
    ended = 0
    for _seq, intake_id, claim, *caller in rows:
        stands, found = _claim_stands(vault_root, manager, claim, caller=caller)
        if stands == "missing":
            # Without this, every pass would read the gone claim again for as long as the row lives.
            _retire(vault_root, intake_id, claim)
            continue
        if stands == "uncommitted":
            # A completion that wrote nothing proves the save did not land, as `sweep_dead` reads it.
            ending: _Ending | None = _wrote_nothing() if found is None else _returned(found)
        else:
            # An executing claim of an older release stays unknown: nothing proves how it ended.
            ending = _settled(vault_root, intake_id, stands, found)
        if ending is not None:
            _end(vault_root, intake_id, claim, ending, unknown_row=True)
            ended += 1
    return ended


def _claim_stands(
    vault_root: Path, manager: Any, claim: str | None, *, read_timeout: float | None = None,
    caller: Sequence[str] | None = None,
) -> tuple[str, Any]:
    """How the claim stands. A sweep gives the row's command and principal, for a save of the core that it settles."""
    if claim is None:
        return "missing", None
    key_digest = hashlib.sha256(claim.encode("utf-8")).hexdigest()
    evidence = partial(manager.exact_commit_evidence, vault_root, key_digest)
    if read_timeout is None:
        # The sweep checks a collection create's head report, so its save ends applied once the coordinator has
        # acknowledged the head; until then the claim reads "owed", and the row stays for the next pass.
        def follow(settled: save_settle.Settled) -> Any:
            from . import save_door

            command, principal = caller or ("", "null")
            return save_door.follow_settled(vault_root, command, settled, login=json.loads(principal))

        return manager.idempotency.dead_redeem_claim(
            claim, evidence, report_head=manager.report_collection_head,
            settle=partial(save_settle.settle, vault_root), follow=follow)
    return manager.idempotency.dead_redeem_claim(claim, evidence, read_timeout=read_timeout)


def _settled(vault_root: Path, intake_id: str, stands: str, found: Any) -> _Ending | None:
    """The ending that a claim's terminal proves: applied, or `SAVE_INCOMPLETE` naming what it left out."""
    from . import write_intake

    ref = write_intake.ref_for(intake_id)
    if stands == "applied" and (incomplete := _unproved_input(vault_root, intake_id, found)) is not None:
        return write_intake.FAILED, write_intake.INCOMPLETE_SAVE, incomplete, None
    if stands == "applied":
        outcome: dict[str, Any] = {"swept": True, "committed": True}
        if isinstance(found, Mapping):
            # The claim kept the save's reply: a resend of this redeem names the saved page from it.
            outcome = {**write_intake._bounded_outcome(found), **outcome,  # noqa: SLF001
                       "redeemed": {"ref": ref, "state": write_intake.APPLIED}}
        return write_intake.APPLIED, None, None, outcome
    if stands == "partial":
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            row = conn.execute("SELECT arguments FROM intake WHERE id = ?", (intake_id,)).fetchone()
        arguments = json.loads(row[0]) if row is not None and row[0] else {}
        incomplete = incomplete_save(arguments, found)
        if incomplete is not None:
            return write_intake.FAILED, write_intake.INCOMPLETE_SAVE, incomplete, None
    return None


def _unproved_input(vault_root: Path, intake_id: str, found: Any) -> dict[str, Any] | None:
    """The failure of a landed redeem whose stored reply does not show that the vault holds the whole kept save."""
    from . import write_intake, write_intake_kept
    from .mutation_terminal import whole_landing

    with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
        row = conn.execute("SELECT file_states, redeem_key, generation, principal FROM intake "
                           "WHERE id = ? AND arguments IS NOT NULL", (intake_id,)).fetchone()
        if row is None:
            return None
        sent, custody = write_intake_kept.landing_requirements(conn, intake_id)
    can_leave_out = bool(sent and custody is not None and custody.finds_copies)
    if not whole_landing(custody, found, committed=True, full_reply=True, files=sent):
        return lost_reply(files=can_leave_out)
    if not isinstance(found, Mapping):
        # A redeem with overrides may have left out a file, and no reply is there to show it.
        return None if not sent or _redeemed_as_kept(vault_root, intake_id, row) else _without_a_file(None, can_leave_out)
    # A file that was never fetched has no bytes to compare, so it counts.
    files = [file for file in found.get("files") or ()
             if isinstance(file, Mapping) and file.get("outcome") != "unselected"]
    kept = write_intake_pins.kept_contents(vault_root, row["file_states"])
    whole = (len(files) >= sent and kept is not None
             and write_intake_pins.all_bytes(kept) <= {f"sha256:{file.get('hash')}" for file in files})
    return None if whole else _without_a_file(None, can_leave_out or not sent)


def _redeemed_as_kept(vault_root: Path, intake_id: str, row: Mapping[str, Any]) -> bool:
    """Whether the row's claim is that of a redeem without overrides, which sent every file of the kept save."""
    from . import write_intake, writer_lease
    from .governance.principal import request_scope

    login = write_intake.restore_principal(json.loads(row["principal"]))
    # The claim's name holds the login that redeemed, so another login's redeem reads as one with overrides.
    with request_scope(login):
        return row["redeem_key"] == writer_lease.explicit_claim_key(
            Path(vault_root), idempotency_key(write_intake.ref_for(intake_id), None, row["generation"]),
            login.audience_id)


def _swept_unknown() -> _Ending:
    from . import writer_lease

    unknown = writer_lease._mutation_outcome_unknown_error()  # noqa: SLF001
    state, code, error, _outcome = _unknown(unknown)
    return state, code, error, {"swept": True, "outcome_unknown": True}


def _release(vault_root: Path, intake_id: str, claim: str | None, state: str | None = None, *,
             refused_at: float | None = None) -> None:
    """Give up the redeem's claim on the row, preserving its previous state, and its last refusal's time, where known."""
    from . import write_intake, write_intake_kept

    returned = state or write_intake_kept.KEPT
    with write_intake._write(vault_root) as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE intake SET state = ?, redeem_key = NULL, owner_attempt = NULL, "
            "owner_phase = NULL, updated_at = ? WHERE id = ? AND state = ? AND redeem_key IS ?",
            (returned, refused_at if refused_at is not None else time.time(), intake_id, write_intake_kept.REDEEMING,
             claim),
        )


def _retire(vault_root: Path, intake_id: str, claim: str) -> None:
    """Take an unknown row whose claim is gone out of the sweep: nothing can settle it now, so only the owner can."""
    from . import write_intake, write_intake_kept

    with write_intake._write(vault_root) as conn:  # noqa: SLF001
        conn.execute(
            f"UPDATE intake SET redeem_key = NULL WHERE id = ? AND {write_intake_kept.unknown_redeem_sql()} "
            "AND redeem_key IS ?",
            (intake_id, claim),
        )
