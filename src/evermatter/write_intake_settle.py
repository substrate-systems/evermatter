"""The owner's settlement or dismissal of a kept save.

OpenSpec keep-every-write-attempt, decision 12.

Nobody can tell whether an outcome-unknown save landed, so no agent sends it again or closes it. An
agent prepares the decision through `decide_review_item`: the row records it, nothing else changes,
and the reply gives the person a single-use link. Only the person completes the decision: on the
confirmation page, which calls `confirm`, or with `evermatter intake settle` on the vault's host,
which calls `settle`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import quote, urlsplit

from . import write_intake_pins
from .cli_ops import OpError

Decision = Literal["settle", "dismiss"]
Outcome = Literal["landed", "not_landed", "superseded"]
SETTLE, DISMISS = get_args(Decision)
LANDED, NOT_LANDED, SUPERSEDED = get_args(Outcome)

#: The error code of a failed row that the owner settled as not landed; its save can be sent again.
NOT_LANDED_CODE = "SAVE_NOT_LANDED"
#: How long a confirmation link works (decision 12).
LINK_SECONDS = 24 * 60 * 60
#: The confirmation page's path on the personal service.
CONFIRM_PATH = "/review/confirm"

#: The row's columns whose change makes a prepared decision stale: its version.
_VERSION_COLUMNS = (
    "state, attempt_count, argument_digest, error_code, superseded_at, updated_at, redeem_key"
)


#: The review tool name is the same on every surface.
SETTLE_CALL = "decide_review_item"
DISMISSAL_OFFER = "It stays listed until the person dismisses it."
DISMISSAL_GATHER = (
    "Prepare one dismissal only at task wrap-up or when the person asks to dismiss failed saves. "
    "If the person only asks what saved, report the status and wait to prepare the dismissal. "
    f"Call {SETTLE_CALL}(decision='dismiss', review_item=['<save ref>', ...], why='<reason>'). "
    "Use the refs of saves replaced by a landed correction, saves the person dropped, "
    "and saved writes whose follow-up failure you reported. Keep saves that still need correction open. "
    "This call only prepares the dismissal. Give the person the returned confirmation link or the commands "
    "they can run on the machine that serves Evermatter."
)
_CONFIRMATION_UNAVAILABLE = (
    "This memory cannot take the person's confirmation yet, so it cannot dismiss a save or settle one as not landed."
)
#: Landed and superseded settlements need no confirmation, so they still run where confirmation is off.
_CONFIRMATION_UNAVAILABLE_HELP = (
    f"{_CONFIRMATION_UNAVAILABLE} When a save's step says so, settle it as landed or superseded with {SETTLE_CALL}; "
    "that still works."
)
_DISMISS_LIMIT = 20
_DETAILS_BYTES = 512
_INPUT_BYTES = 4096
#: The next step of a save whose outcome is not known and whose target cannot have changed after it: one read, then
#: the `landed` settlement or the same call again (OpenSpec settle-unknown-save-outcomes, decision 7). Each entry is
#: (sentence, whether it settles the row); a save that no row kept leaves the settling sentences out. A read that lacks
#: the change leaves the save not confirmed, never failed. The step does not claim
#: that the repeat cannot add the change twice: a repeat of an append or a create that carries no pin does (decision 1).
NEXT_STEP = (
    ("Read {title} once.", False),
    ("If it holds this save, settle it as landed with {call}.", True),
    # Agents that found nothing led with "not saved", which turns an unknown outcome into a failed one.
    ("If the read does not show this save, tell the person it is not confirmed yet, not that it failed or was not "
     "saved; send the same call again, unchanged.", False),
)
#: The last step of a kept save that a redeem left unknown. Redeem refuses that row until the person confirms it as not
#: landed (decision 12), so "send the same call again" would be refused.
REDEEM_STEP = (
    "If it does not, prepare its settlement as not landed with {call} for the person to confirm, "
    "then redeem the kept save once.",
    True,
)
#: `REDEEM_STEP` where the memory cannot take the person's confirmation: that settlement would be refused.
REDEEM_STEP_UNCONFIRMABLE = (
    "If it does not, tell the person it is not confirmed yet, not that it failed, and that it stays listed. "
    + _CONFIRMATION_UNAVAILABLE,
    False,
)
#: Read-first replies separate a save the agent sent in this conversation from one an earlier conversation left. Its
#: own save waits for the person's next message, because the first write may still land late and a resend in the same
#: reply could apply it twice. An earlier conversation's save is decided by the person's current request, which the
#: agent can see; worded around what the person "has heard", an agent in a later conversation paused even when asked.
READ_FIRST_PAUSE = (
    "If the change is absent and you sent this save in this conversation, tell the person only what the target says "
    "now and end your reply. Leave any kept copy of this change for review."
)
READ_FIRST_CONFIRMATION = (
    (READ_FIRST_PAUSE, False),
    ("If the person then asks for the change again or says to drop it, or this save came from an earlier "
     "conversation and the person's current request asks for this change or says to drop it, first settle the "
     "earlier save as superseded with {call}.", True),
    # Part of the settling sequence: a save that no row keeps has no earlier save to settle, and this line after
    # "end your reply" would read as leave to resend in the same reply, where nothing holds the call.
    ("Then send the change once, only if that request asks for it.", True),
)
#: The line of a read-first save, whose target may have changed after it (decision 3): the person decides.
READ_FIRST_READ = "Read {title} and tell the person what it holds now."
READ_FIRST_STEP = (
    ("{title} may have changed after this save.", False),
    (READ_FIRST_READ, False),
    ("If it holds this save, settle it as landed with {call}.", True),
    *READ_FIRST_CONFIRMATION,
)
#: The answer to an identical call that a read-first save holds within its window (decision 3). It runs nothing.
HELD_READ_FIRST = "Not sent again: {title} may have changed after an identical save that was never confirmed."
#: The agent's sentence when a call that ran may have added content a second time (decision 6).
SECOND_COPY = (
    "An identical save sent earlier may have landed already.",
    "If {title} now holds this twice, tell the person.",
)


def named(title: Any) -> str:
    """A save's title as a step names it: quoted, or its target where it has none.

    It stays in one line and cannot close its quotation, so that none of its words reads as the step's own.
    """
    words = " ".join(title.split()).replace('"', "'") if isinstance(title, str) else ""
    return f'"{words}"' if words else "its target"


def _worded(sentences: Any, title: Any) -> str:
    # A sentence that opens with the title capitalises "its target".
    filled = (text.format(title=named(title), call=SETTLE_CALL) for text in sentences)
    return " ".join(text[:1].upper() + text[1:] for text in filled)


def unknown_step(title: Any, *, read_first: bool, kept: bool = True, redeemed: bool = False) -> str:
    """The step of a save whose outcome is not known: `READ_FIRST_STEP` or `NEXT_STEP`.

    `kept` is false where no row holds the save, so it names no settlement. `redeemed` is true for a kept save that
    a redeem left unknown: a second redeem is refused until the row is settled, so its last step is `REDEEM_STEP`,
    or `REDEEM_STEP_UNCONFIRMABLE` where the memory cannot take the person's confirmation of that settlement.
    """
    from . import write_intake_kept

    steps = READ_FIRST_STEP if read_first else NEXT_STEP
    if redeemed and not read_first:
        last = REDEEM_STEP if write_intake_kept.person_parts_on() else REDEEM_STEP_UNCONFIRMABLE
        steps = (*NEXT_STEP[:-1], last)
    return _worded((text for text, settles in steps if kept or not settles), title)


def held_read_first(title: Any, *, owned: bool) -> str:
    if not owned:
        return _worded((HELD_READ_FIRST, READ_FIRST_READ, READ_FIRST_PAUSE), title)
    return _worded((HELD_READ_FIRST, "The earlier save's reference is in diagnostics.",
                    *(text for text, _ in READ_FIRST_STEP[1:])), title)


def second_copy(title: Any) -> str:
    return _worded(SECOND_COPY, title)


def input_not_kept(targeted: bool) -> str:
    """What a row without arguments says once it is settled as not landed, and on each redeem."""
    from . import write_intake_kept

    if targeted:
        return "Input not kept. Send the save again once; this entry closes when it lands."
    if not write_intake_kept.person_parts_on():
        return "Input not kept. Send the save again once. This entry stays listed."
    return "Input not kept. Send the save again once; this entry stays until the owner removes it."


def left_open(ref: str, *, dismissible: bool) -> str:
    """How a kept save ends that no new edit is sure to close, with its one call where the person can dismiss it."""
    if not dismissible:
        return "A new edit may not close it: then it stays listed."
    return ("A new edit may not close it: then it stays listed until the person dismisses it. To prepare that at task "
            f"wrap-up, call {SETTLE_CALL}(decision='dismiss', review_item=['{ref}'], why='<reason>').")


def dismissal_help() -> str:
    """The guidance matches the confirmation capability of the serving vault."""
    from . import write_intake_kept

    return DISMISSAL_GATHER if write_intake_kept.person_parts_on() else _CONFIRMATION_UNAVAILABLE_HELP


def require_confirmation_available(ref: str | None = None) -> None:
    """Keep every decision that needs the person disabled while Cloud lacks a gateway confirmation assertion."""
    from . import write_intake_kept

    if not write_intake_kept.person_parts_on():
        raise OpError(
            "KEPT_DECISION_UNAVAILABLE",
            _CONFIRMATION_UNAVAILABLE,
            "Nothing more is needed from you.",
            details={"committed": False, **({"ref": ref} if ref else {})},
        )


def settles_immediately(decision: Any, outcome: Any) -> bool:
    return decision == SETTLE and outcome in (LANDED, SUPERSEDED)


def prepare(vault_root: Path, ref: Any, decision: Any, outcome: Any, why: Any) -> dict[str, Any]:
    """Settle landed or superseded now, or prepare another decision for the person to confirm.

    The row is a kept save, or a failed queued save for a `dismiss`. It is the caller's own, or one that the save
    notice names to the caller: a row of the caller's own client registration, for a caller that may read stored details.
    """
    from . import save_findings, save_findings_review, write_intake, write_intake_redeem
    from .governance.principal import effective_principal

    if save_findings.names_one(ref):
        return save_findings_review.prepare(vault_root, ref, decision, outcome, why)
    intake_id = _intake_id(ref)
    write_intake.touched(intake_id)
    _check_arguments(decision, outcome, why)
    if settles_immediately(decision, outcome):
        return _settle_now(Path(vault_root), intake_id, outcome, why)
    require_confirmation_available(write_intake.ref_for(intake_id))
    # Never `current_principal()`: an unbound agent call would read as None, which `access` admits as the owner.
    principal = effective_principal()
    caller = write_intake_redeem.access(Path(vault_root), principal)
    if caller.details:
        # A title in the reply needs the stored-details check again at delivery.
        write_intake.require_receipt_release(principal)
    base = _service_base()
    try:
        with write_intake._write(Path(vault_root)) as conn:  # noqa: SLF001
            named = write_intake_redeem.reaches(conn, intake_id, caller)
            row = _row(conn, intake_id, queued=decision == DISMISS, details=caller.details) if named else None
            if row is None:
                raise write_intake.reference_unavailable(caller.started_at, lookup=False)
            _check_open(row, decision)
            if base is None:
                return _command_reply(intake_id, decision, outcome, row)
            # Lowercase hex: the egress scrubber blocks mixed-case high-entropy text, which would
            # replace the person's link with its notice.
            secret = secrets.token_hex(32)
            expires_at = time.time() + LINK_SECONDS
            prepared = {
                "decision": decision,
                "outcome": outcome,
                "why": why,
                "version": _version(row),
                "digest": _digest(secret),
                "expires_at": expires_at,
            }
            conn.execute(
                "UPDATE intake SET prepared_decision = ? WHERE id = ?",
                (json.dumps(prepared, sort_keys=True), intake_id),
            )
    except FileNotFoundError:
        raise write_intake.reference_unavailable(caller.started_at, lookup=False) from None
    link = f"{base}{CONFIRM_PATH}?link={quote(f'{intake_id}.{secret}', safe='')}"
    asked = _asked(decision, outcome, row)
    return {
        "user_summary": "Prepared: nothing changes until the person confirms it at the link.",
        "for_the_person": (
            f"{asked} Open this link and confirm: {link} It works once, for 24 hours."
        ),
        "prepared": {
            "ref": write_intake.ref_for(intake_id),
            "decision": decision,
            **({"outcome": outcome} if decision == SETTLE else {}),
            "confirm_url": link,
            "expires_at": write_intake._iso(expires_at),
        },  # noqa: SLF001
    }


def prepare_dismissals(
    vault_root: Path, refs: list[str], why: str | None, *, outcome: str | None = None,
) -> dict[str, Any]:
    """Prepare a shared dismissal after checking every named save in the same transaction."""
    from . import (
        context_refs,
        save_findings,
        write_intake,
        write_intake_access,
        write_intake_redeem,
    )
    from .governance.principal import effective_principal

    # Both reference spellings may name the same row. Keep the first spelling in any refusal.
    named: dict[tuple[bool, str], str] = {}
    for ref in refs:
        intake_id = context_refs.parse_ref(ref, write_intake.NAMESPACE)
        named.setdefault((bool(intake_id), intake_id or ref), ref)
    if not named:
        raise OpError("INVALID_ARGUMENT", "Not prepared: no saves were named.", "Name at least one kept save.")
    if any(map(save_findings.names_one, named.values())):
        if len(named) == 1:
            return prepare(vault_root, refs[0], DISMISS, outcome, why)
        raise OpError(
            "INVALID_REVIEW",
            "Not prepared: what a check found in a save needs a link of its own.",
            f"Send each {save_findings.ref_for('<name>')} ref in a call of its own, and the other saves together.",
        )
    if len(named) > _DISMISS_LIMIT:
        raise OpError(
            "INVALID_ARGUMENT",
            f"Not prepared: one link covers at most {_DISMISS_LIMIT} saves.",
            "Send the rest in a second call.",
        )
    ids = [value for valid, value in named if valid]
    if len(named) == len(ids) == 1:
        return prepare(vault_root, next(iter(named.values())), DISMISS, outcome, why)
    _check_arguments(DISMISS, outcome, why)
    require_confirmation_available()
    root = Path(vault_root)
    principal = effective_principal()  # see `prepare`
    caller = write_intake_redeem.access(root, principal)
    if caller.details:
        # The unknown-outcome refusal can carry a title too.
        write_intake.require_receipt_release(principal)
    base = _service_base()
    invalid = {
        ref: "Pass a kept save's ref from the reply that kept it."
        for (valid, _), ref in named.items() if not valid
    }
    unavailable = write_intake.reference_unavailable(None, lookup=False)
    no_access = f"{unavailable.message}. {unavailable.remediation}"
    try:
        with write_intake._write(root) as conn:  # noqa: SLF001
            rows = _dismissal_rows(conn, ids, details=caller.details)
            exact = write_intake_access.exact_lookup_matches_many(conn, rows, caller.current, caller.scopes)
            for intake_id in ids:
                ref = named[(True, intake_id)]
                row = rows.get(intake_id)
                if intake_id not in exact and not write_intake_access.in_range(row, caller.reach):
                    invalid[ref] = no_access
                elif not _dismissible(row):
                    invalid[ref] = "This save is no longer open."
                elif step := _shared_dismissal_refusal(row):
                    invalid[ref] = step
            if not invalid:
                if base is None:
                    return _dismissal_commands(rows, ids)
                # The egress scrubber preserves lowercase hex links, as on the single-save path.
                secret = secrets.token_hex(32)
                expires_at = time.time() + LINK_SECONDS
                anchor = ids[0]
                shared = {"decision": DISMISS, "anchor": anchor, "digest": _digest(secret),
                          "expires_at": expires_at}
                marks = (
                    (
                        json.dumps({
                            **shared, "version": _version(rows[intake_id]),
                            **({"members": ids, "why": why[:_WHY_CHARS]} if intake_id == anchor else {}),
                        }),
                        intake_id,
                    )
                    for intake_id in ids
                )
                conn.executemany("UPDATE intake SET prepared_decision = ? WHERE id = ?", marks)
    except FileNotFoundError:
        invalid.update({named[(True, intake_id)]: no_access for intake_id in ids})
    if invalid:
        if no_access in invalid.values():
            write_intake.reference_unavailable(caller.started_at, lookup=False)
        raise OpError(
            "INVALID_REVIEW",
            f"Not prepared: {len(invalid)} of the {len(named)} saves cannot go in one link.",
            "Send the call again without the saves listed here.",
            details={"committed": False, "saves": [
                {"ref": ref, "next_step": step} for ref, step in invalid.items()
            ]},
        )
    saves = [
        {"ref": write_intake.ref_for(intake_id), "title": _text(rows[intake_id]["title"]),
         "later_save": bool(rows[intake_id]["later"])}
        for intake_id in ids
    ]
    total = len(saves)
    later = sum(save["later_save"] for save in saves)
    follow_up = sum(_confirmed_cleanup(row) for row in rows.values())
    link = f"{base}{CONFIRM_PATH}?link={quote(f'{anchor}.{secret}', safe='')}"
    return {
        "user_summary": f"Prepared: one link for {total} failed saves. Nothing is removed until the person confirms it.",
        "for_the_person": (
            f"Your assistant asks you to remove {total} failed saves. "
            + (f"A later save of the same target landed for {later} of them. " if later else "")
            + (f"{follow_up} of them saved, but a follow-up step failed. " if follow_up else "")
            + f"Open this link, check each one and confirm: {link} "
            "It works once, for 24 hours, and replaces any earlier link for these saves."
        ),
        "prepared": {"decision": DISMISS, "confirm_url": link, "saves": saves,
                     "expires_at": write_intake._iso(expires_at)},  # noqa: SLF001
    }


def _dismissal_commands(rows: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    from . import write_intake

    commands = []
    for checked in (False, True):
        refs = [write_intake.ref_for(intake_id) for intake_id in ids if _confirmed_cleanup(rows[intake_id]) == checked]
        if refs:
            flag = " --effect-checked" if checked else ""
            commands.append(f"evermatter intake dismiss {' '.join(refs)}{flag}")
    return {
        "user_summary": "Not changed: only the person can decide this, with the commands below.",
        "for_the_person": "On the machine that runs Evermatter, run:\n" + "\n".join(commands),
        "prepared": {"decision": DISMISS, "commands": commands},
    }


def confirm(vault_root: Path, link: str) -> dict[str, Any]:
    """Complete the prepared decision that `link` names, once.

    Only the confirmation page calls this.
    """
    from . import save_findings_review, write_intake

    require_confirmation_available()
    if save_findings_review.takes(link):
        return save_findings_review.confirm(vault_root, link)
    kept_inputs, pins = False, ()
    try:
        with write_intake._write(Path(vault_root)) as conn:  # noqa: SLF001
            intake_id, row, prepared = _prepared_row(conn, link)
            if "members" in prepared:
                reply, kept_inputs, pins = _confirm_dismissals(conn, prepared)
            else:
                reply, kept_inputs, pins = _apply(
                    conn, intake_id, row, prepared["decision"], prepared.get("outcome")
                )
    except FileNotFoundError:
        raise _stale("this link was used, replaced or never issued") from None
    if kept_inputs:
        write_intake.release_inputs(Path(vault_root))
    write_intake_pins.release(Path(vault_root), pins)
    return reply


def preview(vault_root: Path, link: str, *, details: bool) -> dict[str, Any]:
    """Check a link without changing the row. Only the authenticated page reads its details."""
    from . import save_findings_review, write_intake, write_intake_kept

    if save_findings_review.takes(link):
        return save_findings_review.preview(vault_root, link, details=details)
    try:
        with write_intake._store(Path(vault_root), mode="read") as conn:  # noqa: SLF001
            if not write_intake_kept.ready(conn):
                raise _stale("this link was used, replaced or never issued")
            # The anchor and the member rows must be read from the same snapshot.
            conn.execute("BEGIN")
            _, row, prepared = _prepared_row(conn, link, preview=details)
            if details and "members" in prepared:
                return _preview_dismissals(conn, prepared)
    except FileNotFoundError:
        raise _stale("this link was used, replaced or never issued") from None
    if not details:
        return {}
    return {
        "title": row["title"], "command": row["command"], "arguments": row["arguments"],
        "why": prepared["why"], "decision": prepared["decision"], "outcome": prepared["outcome"],
        "target": _preview_target(vault_root, row),
    }


def _dismissal_rows(conn: Any, ids: list[str], *, preview: bool = False, details: bool = True) -> dict[str, Any]:
    """Read the named rows in one indexed lookup. Only the owner preview needs the bounded input."""
    from . import write_intake, write_intake_kept

    titled = details and write_intake._has_table(conn, "intake_titles")  # noqa: SLF001
    title = "(SELECT title FROM intake_titles WHERE intake_titles.seq = intake.seq)" if titled else "NULL"
    marked = write_intake._has_table(conn, write_intake_kept.LATER_COUNTS)  # noqa: SLF001
    later = "superseded_at IS NOT NULL" + (" OR later_save_at IS NOT NULL" if marked else "")
    preview_columns = (
        ", substr(CAST(command AS BLOB), 1, :details) AS command, "
        "substr(CAST(CASE WHEN json_valid(error) THEN json_extract(error, '$.message') END AS BLOB), "
        "1, :details) AS message, "
        "substr(CAST(arguments AS BLOB), 1, :input) AS input_excerpt" if preview else ""
    )
    rows = conn.execute(
        f"SELECT id, principal, kept_custody, commit_reached, prepared_decision, "
        f"{write_intake_kept.unknown_columns(conn)} "
        f"substr(CAST({title} AS BLOB), 1, :details) AS title, "
        f"({later}) AS later, {_VERSION_COLUMNS}{preview_columns} "
        "FROM intake WHERE id IN (SELECT value FROM json_each(:ids))",
        {"ids": json.dumps(ids), "details": _DETAILS_BYTES, "input": _INPUT_BYTES + 1},
    )
    return {row["id"]: row for row in rows}


def _confirmed_cleanup(row: Any) -> bool:
    from .write_intake_access import CONFIRMED_CLEANUP

    return row["error_code"] == CONFIRMED_CLEANUP


def _dismissible(row: Any) -> bool:
    from .write_intake import FAILED
    from .write_intake_kept import KEPT

    return row["state"] == FAILED or (row["state"] == KEPT and row["kept_custody"])


def shared_dismissal_allowed(error_code: str | None, commit_reached: bool) -> bool:
    from .write_intake_access import CONFIRMED_CLEANUP
    from .write_intake_kept import OUTCOME_UNKNOWN

    return error_code != OUTCOME_UNKNOWN and (not commit_reached or error_code == CONFIRMED_CLEANUP)


def _shared_dismissal_refusal(row: Any) -> str | None:
    from .write_intake_kept import OUTCOME_UNKNOWN

    if row["error_code"] == OUTCOME_UNKNOWN:
        return unknown_step(
            _text(row["title"]), read_first=bool(row["read_first"]), redeemed=row["redeem_key"] is not None,
        )
    if not shared_dismissal_allowed(row["error_code"], row["commit_reached"]):
        return "Prepare this save alone because it reached its commit without a confirmed cleanup."
    return None


def _text(value: bytes | None) -> str | None:
    # A byte bound can cut the last UTF-8 character.
    return value.decode("utf-8", errors="ignore") if value is not None else None


def _dismissal_members(conn: Any, prepared: dict, *, preview: bool = False):
    """Classify every member for both preview and confirmation."""
    ids = prepared["members"]
    rows = _dismissal_rows(conn, ids, preview=preview)
    for intake_id in ids:
        row = rows.get(intake_id)
        mark = json.loads(row["prepared_decision"]) if row and row["prepared_decision"] else {}
        covered = mark.get("digest") == prepared["digest"] and mark.get("anchor") == prepared["anchor"]
        if row is None:
            reason = "Already removed"
        elif not covered:
            reason = "No longer covered by this link"
        elif not _dismissible(row):
            reason = "No longer open"
        elif mark["version"] != _version(row) or not shared_dismissal_allowed(
            row["error_code"], row["commit_reached"],
        ):
            # Recheck the commit boundary before deleting even if the row's version did not record it.
            reason = "Changed after this link was made"
        else:
            reason = None
        yield intake_id, row, covered, reason


def _preview_dismissals(conn: Any, prepared: dict) -> dict[str, Any]:
    from . import write_intake

    saves = []
    for intake_id, row, _, reason in _dismissal_members(conn, prepared, preview=True):
        excerpt = row["input_excerpt"] if row is not None else None
        saves.append({
            "ref": write_intake.ref_for(intake_id),
            "title": _text(row["title"]) if row is not None else None,
            "command": _text(row["command"]) if row is not None else None,
            "message": _text(row["message"]) if row is not None else None,
            "later_save": None if row is None else bool(row["later"]),
            "follow_up_failed": row is not None and _confirmed_cleanup(row),
            "arguments": _text(excerpt[:_INPUT_BYTES]) if excerpt is not None else None,
            "shortened": excerpt is not None and len(excerpt) > _INPUT_BYTES,
            "reason": reason,
        })
    return {"why": prepared["why"], "saves": saves}


def _confirm_dismissals(conn: Any, prepared: dict) -> tuple[dict[str, Any], bool, tuple[str, ...]]:
    from . import write_intake

    remove_ids, left, clear = [], [], []
    for intake_id, row, covered, reason in _dismissal_members(conn, prepared):
        if reason is None:
            remove_ids.append(intake_id)
        else:
            left.append({"ref": write_intake.ref_for(intake_id),
                         "title": _text(row["title"]) if row is not None else None,
                         "reason": reason})
            if covered:
                clear.append((intake_id,))
    pins = write_intake_pins.held_by(conn, *remove_ids)
    kept_inputs = write_intake.delete_rows(conn, *remove_ids)
    conn.executemany("UPDATE intake SET prepared_decision = NULL WHERE id = ?", clear)
    removed = [write_intake.ref_for(intake_id) for intake_id in remove_ids]
    count = len(removed)
    summary = f"Removed {count} {'save' if count == 1 else 'saves'}."
    if left:
        summary += f" Left {len(left)} {'save' if len(left) == 1 else 'saves'} unchanged."
    return {"user_summary": summary, "dismissed": removed, "left": left}, kept_inputs, pins


def _preview_target(vault_root: Path, row: Any) -> dict[str, Any] | None:
    """Read the fields a kept edit sets, using the target's own bounded read."""
    from . import commands, request_budget, write_intake_kept, write_intake_target
    from .command_surface import resolve_command

    if row["arguments"] is None:
        return None
    tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool")
    leaf = write_intake_kept._leaf_of(  # noqa: SLF001 - same call representation as redeem
        row["command"], json.loads(row["arguments"]), row["argument_form"] or "leaf", tool,
    )
    command = resolve_command(row["command"], commands.product_commands_for("mcp"))
    if command is None or leaf is None:
        return None
    custody = commands.save_custody(command, leaf)
    if custody is None or custody.values is None:
        return None
    values = leaf.get(custody.values)
    if not isinstance(values, Mapping) or not values:
        return None
    budget = request_budget.RequestBudget(seconds=write_intake_kept.WRITE_BOUND_SECONDS)
    checkpoint = request_budget.ReadCheckpoint(
        budget, bound_store_reads=True, parent=request_budget.current_checkpoint(),
    )
    try:
        with request_budget.checking(checkpoint):
            target = write_intake_target.find_row(vault_root, custody, leaf, list(values))
    except request_budget.ReadBudgetExhausted:
        request_budget.checkpoint()  # the caller's own deadline still ends the call
        return None
    except Exception:  # noqa: BLE001 - a target that cannot be read is shown as unknown
        return None
    if target is None:
        return None
    current = {field: target[field] for field in values if field in target}
    return {"values": current, "partial": len(current) < len(values)} if current else None


def _prepared_row(conn: Any, link: str, *, preview: bool = False) -> tuple[str, Any, dict]:
    intake_id, _, secret = str(link).partition(".")
    row = _row(conn, intake_id, preview=preview, unfiltered=True) if intake_id and secret else None
    prepared = json.loads(row["prepared_decision"]) if row and row["prepared_decision"] else None
    if prepared is None or not hmac.compare_digest(str(prepared.get("digest")), _digest(secret)):
        raise _stale("this link was used, replaced or never issued")
    if float(prepared["expires_at"]) <= time.time():
        raise _stale("this link expired")
    if "anchor" in prepared:
        members = prepared.get("members")
        if (prepared["anchor"] != intake_id or not isinstance(members, list)
                or not 1 < len(members) <= _DISMISS_LIMIT or members[0] != intake_id):
            raise _stale("this link was used, replaced or never issued")
    else:
        from .write_intake import FAILED

        if not (row["kept_custody"] or row["state"] == FAILED):
            raise _stale("this link was used, replaced or never issued")
        if prepared["version"] != _version(row):
            raise _stale("the save changed after this link was made")
    return intake_id, row, prepared


def settle(vault_root: Path, ref: Any, outcome: Any) -> dict[str, Any]:
    """Settle the outcome-unknown row `ref` as the owner on the vault's host.

    `evermatter intake settle` calls this.
    """
    from . import write_intake

    intake_id = _intake_id(ref)
    write_intake.touched(intake_id)
    if outcome not in (LANDED, NOT_LANDED):
        raise OpError(
            "INVALID_ARGUMENT",
            "Not settled: say whether the save landed.",
            "Pass --landed or --not-landed.",
        )
    # Landed needs no confirmation, as in the agent's call (`settles_immediately`); only not landed waits for it.
    if outcome == NOT_LANDED:
        require_confirmation_available(write_intake.ref_for(intake_id))
    try:
        with write_intake._write(Path(vault_root)) as conn:  # noqa: SLF001
            row = _row(conn, intake_id, queued=False)
            if row is None:
                raise _not_found(intake_id)
            _check_open(row, SETTLE)
            reply, _, pins = _apply(conn, intake_id, row, SETTLE, outcome)
    except FileNotFoundError:
        raise _not_found(intake_id) from None
    write_intake_pins.release(Path(vault_root), pins)
    return reply


#: The agent's reason that a settlement keeps on the row, at most this many characters.
_WHY_CHARS = 1000


def _pending_settlement(title: str = "") -> dict[str, Any]:
    from .write_intake_kept import pending_save_summary

    return {"state": "applying", "committed": None, "user_summary": pending_save_summary(title)}


def _settle_now(vault_root: Path, intake_id: str, outcome: str, why: str) -> dict[str, Any]:
    """Complete a `landed` or `superseded` settlement in the agent's call (OpenSpec settle-unknown-save-outcomes,
    decision 6). Neither runs a save or deletes content, so neither waits for the person, and both run on a Cloud
    cell while its switch is off. They reach the rows that a dismissal reaches, a failed queued row included.

    `landed` ends an unknown save applied and inferred, with its arguments, from now. `superseded` ends a read-first
    save as `kept` with `superseded_at`, keeping its arguments, pinned files and unknown code, which ends its
    read-first window. A save that is not read-first changes nothing, and the reply gives its next step.
    """
    from . import (
        write_intake,
        write_intake_access,
        write_intake_kept,
        write_intake_redeem,
        write_intake_unknown,
    )
    from .governance.principal import effective_principal

    principal = effective_principal()  # see `prepare`
    caller = write_intake_redeem.access(vault_root, principal)
    # Check release for refusals and pending replies too, before learning whether the receipt exists.
    write_intake.require_receipt_release(principal)
    ref = write_intake.ref_for(intake_id)
    reason = why.strip()[:_WHY_CHARS]
    unresolved = write_intake_access.unresolved_effect_sql()
    now = time.time()
    ended, pins = None, ()
    try:
        deadline = time.monotonic() + write_intake._RECEIPT_SNAPSHOT_SECONDS  # noqa: SLF001
        with write_intake._bounded_receipt_snapshot(vault_root) as conn:  # noqa: SLF001
            if not write_intake_redeem.reaches(conn, intake_id, caller):
                raise write_intake.reference_unavailable(caller.started_at, lookup=False)
            observed = write_intake_unknown.read_unknown_row(conn, intake_id)
        if observed is not None and not observed["kept_custody"] and observed["claim_read_at"] is None:
            # Check the earlier writer before taking the intake write lock. If the check ends the row,
            # the write below answers from that outcome and cannot supersede a save that already landed.
            if write_intake_unknown.settle_by_claims(vault_root, observed, deadline=deadline) == "open":
                return _pending_settlement()
        if (outcome == SUPERSEDED and observed is not None and observed["read_first_mark"] is None
                and write_intake_unknown._classify_met(  # noqa: SLF001 - share legacy classification with the queue
                    vault_root, observed, now=now, window=0, deadline=deadline,
                ) == "open"):
            return _pending_settlement()
        with write_intake._write(vault_root) as conn:  # noqa: SLF001
            # The read-first mark below names the late columns, which a store of an earlier release lacks.
            write_intake_kept._add_late_columns(conn)  # noqa: SLF001
            if not write_intake_redeem.reaches(conn, intake_id, caller):
                raise write_intake.reference_unavailable(caller.started_at, lookup=False)
            row = _row(conn, intake_id, settled=True, details=caller.details)
            if row is None:
                raise write_intake.reference_unavailable(caller.started_at, lookup=False)
            # A claim or sweep may already have settled the receipt before the first read.
            if row["state"] == write_intake.APPLIED:
                # Another sign-in can finish checking the unresolved receipt it read in this call.
                same_unresolved = observed is not None and observed["generation"] == row["generation"]
                if not same_unresolved and not write_intake_redeem.reaches(
                    conn, intake_id, caller, include_registration=False,
                ):
                    raise write_intake.reference_unavailable(caller.started_at, lookup=False)
                return {"user_summary": "Already settled: the earlier save landed.",
                        "settled": {"ref": ref, "outcome": LANDED}}
            if outcome == SUPERSEDED and row["state"] == write_intake_kept.KEPT and row["superseded_at"] is not None:
                return {"user_summary": "Already settled: the earlier save was superseded.",
                        "settled": {"ref": ref, "outcome": SUPERSEDED}}
            _check_open(row, SETTLE)
            if not row["kept_custody"]:
                current = write_intake_unknown.read_unknown_row(conn, intake_id)
                if observed is None or current["generation"] != observed["generation"] or current["claim_read_at"] is None:
                    return _pending_settlement(row["title"] or "")
            if outcome == LANDED:
                # The state that a target check match writes, arguments kept; `finished_at` starts the applied
                # answer's window. Its kept files go, as the person's own `landed` settlement releases them.
                pins = write_intake_pins.drop(conn, intake_id)
                ended = conn.execute(
                    "UPDATE intake SET state = ?, error_code = NULL, prepared_decision = NULL, outcome = ?, "
                    f"updated_at = ?, finished_at = ? WHERE id = ? AND {unresolved} RETURNING origin, origin_ttl",
                    (write_intake.APPLIED, json.dumps({"inferred": True, "committed": True, "settled": LANDED,
                                                       "why": reason}), now, now, intake_id),
                ).fetchone()
            else:
                marked = conn.execute("SELECT read_first FROM intake WHERE id = ?", (intake_id,)).fetchone()
                if not marked["read_first"]:
                    return _not_read_first(ref, row["title"])
                conn.execute(
                    "UPDATE intake SET state = ?, superseded_at = ?, prepared_decision = NULL, "
                    "outcome = json_set(COALESCE(outcome, '{}'), '$.settled', ?, '$.why', ?), updated_at = ? "
                    f"WHERE id = ? AND {unresolved}",
                    (write_intake_kept.KEPT, now, SUPERSEDED, reason, now, intake_id),
                )
    except FileNotFoundError:
        raise write_intake.reference_unavailable(caller.started_at, lookup=False) from None
    write_intake_pins.release(vault_root, pins)
    if ended is not None:
        # The settled row answers its origin for one retry window, as a replay's own finish does.
        origin, ttl = ended
        write_intake._note_finished(vault_root, origin, intake_id, now + ttl if ttl is not None else None,  # noqa: SLF001
                                    state=write_intake.APPLIED)
    write_intake._note_failed(vault_root)  # noqa: SLF001 - the reply's block reads the row again
    if outcome == LANDED:
        summary = "Settled: the save landed, so its entry is closed."
    else:
        summary = ("Settled as superseded: the earlier save leaves the open saves. Send the change once now, only "
                   "if the person asked for it after hearing what the target holds, or if the save came from an "
                   "earlier conversation and the person's current request asks for it.")
    return {"user_summary": summary, "settled": {"ref": ref, "outcome": outcome}}


def _not_read_first(ref: str, title: Any) -> dict[str, Any]:
    """`superseded` on a save whose target cannot have changed after it: nothing changes, and no retry."""
    return {
        "user_summary": f"Not changed: this save may simply be missing. {unknown_step(title, read_first=False)}",
        "diagnostics": {"code": "KEPT_SAVE_NOT_READ_FIRST", "ref": ref},
    }


# --------------------------------------------------------------------------- the row


def _row(conn: Any, intake_id: str, *, preview: bool = False, queued: bool = True,
         settled: bool = False, unfiltered: bool = False, details: bool = True) -> Any:
    """Read a kept row and any failed or settled queued row that the caller handles."""
    from . import write_intake, write_intake_access, write_intake_kept

    titled = details and write_intake._has_table(conn, "intake_titles")  # noqa: SLF001
    title = (
        "(SELECT title FROM intake_titles WHERE intake_titles.seq = intake.seq)"
        if titled
        else "NULL"
    )
    # Shared links read bounded inputs for all members in one separate query, including the anchor.
    preview_columns = (
        "command, CASE WHEN json_type(prepared_decision, '$.anchor') IS NULL THEN arguments END AS arguments, "
        "argument_form, surface, " if preview else ""
    )
    return conn.execute(
        f"SELECT kept_custody, prepared_decision, generation, arguments IS NOT NULL AS holds, "
        f"target_item IS NOT NULL AS targeted, {title} AS title, "
        f"{preview_columns}{write_intake_access.unresolved_effect_sql()} AS unresolved, "
        f"{_VERSION_COLUMNS} "
        "FROM intake WHERE id = ? AND (? OR kept_custody = 1 OR (? AND state = ?) "
        "OR (? AND (state = ? OR (state = ? AND superseded_at IS NOT NULL))))",
        (intake_id, unfiltered, queued, write_intake.FAILED, settled, write_intake.APPLIED, write_intake_kept.KEPT),
    ).fetchone()


def _version(row: Any) -> str:
    values = [row[name.strip()] for name in _VERSION_COLUMNS.split(",")]
    return hashlib.sha256(json.dumps(values, default=str).encode("utf-8")).hexdigest()


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _check_open(row: Any, decision: str) -> None:
    """Settle takes an outcome-unknown row; dismiss takes a kept or failed one."""
    from . import write_intake, write_intake_kept

    if decision == SETTLE and not row["unresolved"]:
        raise OpError(
            "KEPT_SAVE_NOT_UNKNOWN",
            "Not changed: this save's outcome is known, so there is nothing to settle.",
            "Send it again with review.redeem_save, or prepare `dismiss` to remove it.",
        )
    if decision == DISMISS and row["state"] not in (write_intake_kept.KEPT, write_intake.FAILED):
        raise OpError(
            "KEPT_SAVE_NOT_OPEN",
            f"Not changed: this save is {row['state']}, so there is nothing to dismiss.",
            "Wait until it ends, then look at it again in review.",
        )


def _apply(
    conn: Any, intake_id: str, row: Any, decision: str, outcome: Any
) -> tuple[dict[str, Any], bool, tuple[str, ...]]:
    """Apply a confirmed decision inside the caller's transaction. The kept-custody mark stays.

    Returns the reply, whether kept originals need release, and the pinned files to release once the
    transaction commits.
    """
    from . import write_intake

    ref = write_intake.ref_for(intake_id)
    if decision == DISMISS:
        pins = write_intake_pins.held_by(conn, intake_id)
        kept_inputs = write_intake.delete_rows(conn, intake_id)
        return {
            "user_summary": "Dismissed: the kept save is removed.",
            "dismissed": ref,
        }, kept_inputs, pins
    now = time.time()
    pins: tuple[str, ...] = ()
    if outcome == LANDED:
        # The save is there: its kept files go with its input.
        pins = write_intake_pins.drop(conn, intake_id)
        conn.execute(
            "UPDATE intake SET state = ?, arguments = NULL, error_code = NULL, error = NULL, "
            "outcome = ?, "
            "prepared_decision = NULL, updated_at = ?, finished_at = ? WHERE id = ?",
            (
                write_intake.APPLIED,
                json.dumps({"committed": True, "settled": LANDED}),
                now,
                now,
                intake_id,
            ),
        )
        summary = "Settled: the save landed, so its entry is closed."
    else:
        message = (
            input_not_kept(bool(row["targeted"]))
            if not row["holds"]
            else "Not landed: the owner checked, and this save is not there. It can be sent again."
        )
        conn.execute(
            "UPDATE intake SET state = ?, error_code = ?, error = ?, commit_reached = 0, "
            "outcome = ?, "
            "prepared_decision = NULL, updated_at = ?, finished_at = ? WHERE id = ?",
            (
                write_intake.FAILED,
                NOT_LANDED_CODE,
                json.dumps({"code": NOT_LANDED_CODE, "message": message}),
                json.dumps({"committed": False, "settled": NOT_LANDED}),
                now,
                now,
                intake_id,
            ),
        )
        summary = f"Settled: the save did not land. {message}"
    return {"user_summary": summary, "settled": {"ref": ref, "outcome": outcome}}, False, pins


# --------------------------------------------------------------------------- the replies


def _intake_id(ref: Any) -> str:
    from . import context_refs, write_intake

    intake_id = (
        context_refs.parse_ref(ref, write_intake.NAMESPACE) if isinstance(ref, str) else None
    )
    if not intake_id:
        raise OpError(
            "INVALID_REVIEW",
            f"Not prepared: name a kept save as {write_intake.REF_PREFIX}<id>.",
            "Pass the kept save's ref from the reply that kept it.",
        )
    return intake_id


def _check_arguments(decision: Any, outcome: Any, why: Any) -> None:
    if decision == SETTLE and outcome not in get_args(Outcome):
        raise OpError(
            "INVALID_ARGUMENT",
            "Not prepared: `settle` needs `outcome`.",
            "Set `outcome` to landed, not_landed or superseded, as the save's target holds it.",
        )
    if decision == DISMISS and outcome is not None:
        raise OpError(
            "INVALID_ARGUMENT",
            "Not prepared: `outcome` applies to `settle` only.",
            "Remove `outcome`, or send `settle`.",
        )
    if not isinstance(why, str) or not why.strip():
        raise OpError(
            "INVALID_ARGUMENT",
            "Not prepared: say why in `why`.",
            "Set `why` to one sentence the person reads before confirming.",
        )


def _service_base() -> str | None:
    """The personal service's own address, which serves the confirmation page; None without one."""
    base = os.environ.get("EVERMATTER_BASE_URL", "").strip().rstrip("/")
    url = urlsplit(base)
    if (
        url.scheme not in ("http", "https")
        or not url.netloc
        or url.username
        or url.query
        or url.fragment
    ):
        return None
    return base


def _asked(decision: str, outcome: Any, row: Any) -> str:
    """The sentence that tells the person what they confirm."""
    title = row["title"]
    named = f'"{title.strip()}"' if isinstance(title, str) and title.strip() else "a save"
    if decision == DISMISS:
        if _confirmed_cleanup(row):
            return f"Your assistant asks you to remove the follow-up warning for {named}, which saved."
        # Only a definite refusal did not save; a save with an unknown outcome may have landed.
        why = ("whose outcome is not known" if row["unresolved"]
               else "which Evermatter kept" if row["kept_custody"] else "which did not save")
        return f"Your assistant asks you to remove {named}, {why}."
    if outcome == LANDED:
        return f"Your assistant found that {named} was saved, and asks you to confirm it."
    return (
        f"Your assistant found that {named} was not saved, and asks you to confirm it so it "
        "can be sent again."
    )


def _command_reply(intake_id: str, decision: str, outcome: Any, row: Any) -> dict[str, Any]:
    """No page serves a link here: the person decides with the local command instead."""
    from . import write_intake

    ref = write_intake.ref_for(intake_id)
    asked = _asked(decision, outcome, row)
    if decision == DISMISS:
        checked = " --effect-checked" if row["unresolved"] else ""
        command = f"evermatter intake dismiss {ref}{checked}"
    else:
        command = f"evermatter intake settle {ref} --{str(outcome).replace('_', '-')}"
    return {
        "user_summary": "Not changed: only the person can decide this, with the command below.",
        "for_the_person": f"{asked} On the machine that runs Evermatter, "
        f"run: {command}",
        "prepared": {
            "ref": ref,
            "decision": decision,
            **({"outcome": outcome} if decision == SETTLE else {}),
            "command": command,
        },
    }


def _stale(why: str) -> OpError:
    return OpError(
        "CONFIRM_LINK_STALE",
        f"Not changed: {why}.",
        "Ask your assistant to prepare the decision again for a new link.",
    )


def _not_found(intake_id: str) -> OpError:
    return OpError(
        "QUEUED_WRITE_NOT_FOUND",
        f"no kept save {intake_id}",
        "List saves with `evermatter intake list`.",
    )
