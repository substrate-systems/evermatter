"""Send a kept save again, once, with the agent's corrections (`review.redeem_save`).

A kept row holds a covered save that did not land, as its caller spelled it. A redeem merges the
corrections into that call, validates the result as a direct call is validated, and dispatches it
once through `invoke_command` as the target command, under the caller's own authorization. The
merged call never queues and keeps no row of its own: its outcome is written onto the kept row
(OpenSpec keep-every-write-attempt, design decision 11).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .cli_ops import OpError

#: The `triage_memory` action that redeems a kept save; the door renders it as `review.redeem_save`.
ACTION = "redeem-save"
#: The phase of a `redeeming` row whose merged call has not inserted its claim yet.
BEFORE_CLAIM = "before_claim"

_BUSY_RETRY_MS = 1000

#: One ending of a redeem: the row's state, error code, stored refusal and stored outcome.
_Ending = tuple[str, str | None, Mapping[str, Any] | None, Mapping[str, Any] | None]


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


def idempotency_key(ref: str, overrides: Mapping[str, Any] | None) -> str:
    """The merged call's key, from the reference and a digest of the canonical overrides.

    The same redeem sent twice is one call.
    """
    text = json.dumps(overrides or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    redeem_key = f"{ref}\0{hashlib.sha256(text.encode('utf-8')).hexdigest()}"
    return f"redeem:{hashlib.sha256(redeem_key.encode('utf-8')).hexdigest()}"


def redeem(vault_root: Path, ref: Any, overrides: Any) -> Any:
    """Run the kept save that `ref` names once, with `overrides` merged in.

    Its outcome ends its row.
    """
    from . import context_refs, write_intake, writer_lease
    from .governance.principal import current_principal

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
    principal = current_principal()
    principal_scope = getattr(principal, "audience_id", None)
    key = idempotency_key(ref, overrides)
    # The row records the claim that its merged call takes, so a sweep can tell whose claim it is.
    claim = writer_lease.explicit_claim_key(Path(vault_root), key, principal_scope)
    taken = _take(vault_root, intake_id, claim, principal)
    if not isinstance(taken, _Taken):
        return taken
    try:
        command, injected, leaf = _merged_call(vault_root, taken, overrides or {})
    except Exception as error:  # noqa: BLE001 - re-raised; nothing was dispatched
        # The row is kept as it was, with this refusal.
        _end(vault_root, intake_id, claim, _returned(error))
        raise _kept(error, intake_id, taken) from None
    # The merged call queues nothing and keeps no row of its own.
    token = write_intake._REDEEM.set(claim)  # noqa: SLF001
    try:
        result = writer_lease.invoke_command(
            command,
            *injected,
            idempotency_key=key,
            idempotency_principal_scope=principal_scope,
            **leaf,
        )
    except Exception as error:
        if _uncommitted(error):
            _end(vault_root, intake_id, claim, _returned(error))
            raise _kept(error, intake_id, taken) from None
        # A committed or unknown outcome, or a fault past the dispatch: only the owner settles it
        # (decision 12).
        _end(vault_root, intake_id, claim, _unknown(error))
        raise
    finally:
        write_intake._REDEEM.reset(token)  # noqa: SLF001
    if isinstance(result, Mapping):
        result = {
            **result,
            "redeemed": {"ref": write_intake.ref_for(intake_id), "state": write_intake.APPLIED},
        }
    # The drainer's own bound on a stored outcome.
    outcome = write_intake._bounded_outcome(result)  # noqa: SLF001
    _end(vault_root, intake_id, claim, (write_intake.APPLIED, None, None, outcome))
    return result


class _Taken:
    """A kept row that this redeem moved to `redeeming`, with what its merged call needs."""

    def __init__(self, row: Mapping[str, Any]) -> None:
        self.command = str(row["command"])
        self.form = row["argument_form"] or "leaf"
        self.arguments = json.loads(row["arguments"])
        self.tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool")
        self.attempts = int(row["attempt_count"] or 0)
        self.fill = row["redeem_fill"]


def _take(
    vault_root: Path, intake_id: str, claim: str | None, principal: Any
) -> _Taken | dict[str, Any]:
    """Move the row to `redeeming` under one conditional update, or answer without a dispatch."""
    from . import write_intake, write_intake_access, write_intake_kept, writer_lease

    started_at = time.perf_counter()
    # The receipt read's own login checks.
    write_intake._check_login(principal, write=True, exact=True)  # noqa: SLF001
    if (
        principal is not None
        and write_intake_access.needs_authoritative_release(principal)
        and not write_intake_access.can_release(principal, exact=True)
    ):
        raise write_intake.reference_unavailable(started_at)
    scopes = write_intake._read_scope(principal)  # noqa: SLF001
    current = write_intake.principal_record(principal) if principal is not None else None
    try:
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            binding = conn.execute(
                "SELECT principal FROM intake WHERE id = ?", (intake_id,)
            ).fetchone()
            row = None
            if write_intake_access.exact_lookup_matches(conn, binding, current, scopes):
                unresolved = write_intake_access.unresolved_effect_sql()
                row = conn.execute(
                    "SELECT state, command, arguments, argument_form, surface, attempt_count, "
                    f"redeem_key, redeem_fill, outcome, kept_custody, {unresolved} AS unresolved "
                    "FROM intake WHERE id = ?",
                    (intake_id,),
                ).fetchone()
            if row is None or not row["kept_custody"]:
                raise write_intake.reference_unavailable(started_at)
            ref = write_intake.ref_for(intake_id)
            if row["state"] == write_intake.APPLIED:
                return _applied(ref, row, claim)
            if row["state"] == write_intake_kept.REDEEMING:
                raise OpError(
                    "MUTATION_BUSY",
                    "Not sent: this kept save is being sent already.",
                    "Wait a moment, then send the same redeem again; it runs once.",
                    details={
                        "status": "retryable",
                        "committed": False,
                        "retry_after_ms": _BUSY_RETRY_MS,
                    },
                )
            if row["unresolved"]:
                raise OpError(
                    "KEPT_SAVE_NEEDS_OWNER",
                    "Not sent: nobody knows whether this save landed, so it is not sent again.",
                    "Check whether the save is there. The owner settles this entry in review; "
                    "do not send the save again until then.",
                    details={"committed": False, "ref": ref},
                )
            if (
                row["state"] not in (write_intake_kept.KEPT, write_intake.FAILED)
                or row["arguments"] is None
            ):
                raise OpError(
                    "KEPT_SAVE_INPUT_MISSING",
                    "Not sent: this entry holds no input to send.",
                    "Send the save again once with its full arguments; this entry closes when it "
                    "lands.",
                    details={"committed": False, "ref": ref},
                )
            conn.execute(
                "UPDATE intake SET state = ?, redeem_key = ?, owner_attempt = ?, owner_phase = ?, "
                "updated_at = ? WHERE id = ? AND state = ?",
                (
                    write_intake_kept.REDEEMING,
                    claim,
                    writer_lease.get_manager().idempotency.owner_id,
                    BEFORE_CLAIM,
                    time.time(),
                    intake_id,
                    row["state"],
                ),
            )
            write_intake_kept.bump_sequence(conn)
            return _Taken(row)
    except FileNotFoundError:
        raise write_intake.reference_unavailable(started_at) from None


def _applied(ref: str, row: Mapping[str, Any], claim: str | None) -> dict[str, Any]:
    """A redeem of an applied row: its own first outcome, else a reply that writes nothing."""
    from . import write_intake

    if row["redeem_key"] is not None and row["redeem_key"] == claim and row["outcome"]:
        return json.loads(row["outcome"])
    return {
        "user_summary": (
            "Already saved: this kept save was applied earlier, so nothing was written now."
        ),
        "outcome": "already_applied",
        "mutated": False,
        "redeemed": {"ref": ref, "state": write_intake.APPLIED},
    }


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
        leaf = checked(row.command, command, dict(merged), strict=True)
    if command.needs_schema:
        from . import schema as schema_module

        return command, (vault_root, schema_module.load_source_schema(vault_root)), leaf
    return command, (vault_root,), leaf


def _uncommitted(error: Exception) -> bool:
    """Whether a refusal proves that nothing was written, read as the seam reads one it keeps."""
    from . import cli_ops, write_intake_kept

    refusal = cli_ops.public_refusal(error)
    if refusal is None or refusal.get("code") == write_intake_kept.OUTCOME_UNKNOWN:
        return False
    return write_intake_kept._committed(refusal) is False  # noqa: SLF001


def _returned(error: Exception) -> _Ending:
    """A refusal returns the row to `kept` with that refusal: nothing was written."""
    from . import cli_ops, write_intake_kept

    refusal = cli_ops.public_refusal(error) or {"code": "OP_ERROR"}
    stored = {
        name: refusal[name]
        for name in ("code", "message", "remediation")
        if refusal.get(name) is not None
    }
    return write_intake_kept.KEPT, str(refusal.get("code") or "OP_ERROR"), stored, None


def _unknown(error: Exception) -> _Ending:
    """An outcome nobody can tell: the row fails as outcome unknown and keeps its input."""
    from . import cli_ops, write_intake, write_intake_access

    refusal = cli_ops.public_refusal(error) or {}
    stored = {name: refusal[name] for name in ("code", "message") if refusal.get(name) is not None}
    return (
        write_intake.FAILED,
        write_intake_access.UNKNOWN_EFFECT,
        {**stored, "committed": None},
        {"outcome_unknown": True},
    )


def _end(vault_root: Path, intake_id: str, claim: str | None, ending: _Ending) -> None:
    """Write the redeem's outcome onto its own row, only while this redeem still holds it."""
    from . import write_intake, write_intake_kept

    state, code, error, outcome = ending
    now = time.time()
    applied = state == write_intake.APPLIED
    returned = state == write_intake_kept.KEPT
    with write_intake._write(vault_root) as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE intake SET state = ?, error_code = ?, error = COALESCE(?, error), "
            "outcome = COALESCE(?, outcome), updated_at = ?, finished_at = ?, "
            "owner_attempt = NULL, owner_phase = NULL, attempt_count = attempt_count + ?, "
            "arguments = CASE WHEN ? THEN NULL ELSE arguments END, "
            "redeem_key = CASE WHEN ? THEN NULL ELSE redeem_key END "
            "WHERE id = ? AND state = ? AND redeem_key IS ?",
            (
                state,
                code,
                write_intake._report_json(error) if error else None,  # noqa: SLF001
                write_intake._report_json(outcome) if outcome else None,  # noqa: SLF001
                now,
                None if returned else now,
                int(returned),
                applied,
                returned,
                intake_id,
                write_intake_kept.REDEEMING,
                claim,
            ),
        )
        write_intake_kept.bump_sequence(conn)


def _kept(error: Exception, intake_id: str, row: _Taken) -> Exception:
    """The refusal, marked as kept on the same row, with the redeem that sends it again."""
    from . import write_intake, write_intake_kept

    if not write_intake.refuses_login(error):
        write_intake_kept.mark(
            error, write_intake_kept.Keeping(intake_id, attempts=row.attempts + 1), fill=row.fill
        )
    return error
