"""Keep the input of a keyed covered save whose process died before it answered.

A keyed covered save stores its input on its idempotency claim, and the claim's terminal update
clears it (`writer_lease.IdempotencyStore`). A process that dies mid-save leaves the claim
`executing` with that input. Once the claim's owner is provably gone, the sweep writes the intake
row that says how the save ended, then applies the transition that a retry of the same key would
apply, which clears the claim's input (OpenSpec keep-every-write-attempt, design decisions 8 and 9).
The row names its claim, so a sweep cut short between the two steps resumes on its next pass with no
second row.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from . import save_settle, write_intake_target
from .cli_ops import OpError

log = logging.getLogger(__name__)

#: How often the serving process sweeps. The intake's idle drainer waits up to 300 s, too long for
#: crash cover.
SWEEP_INTERVAL_SECONDS = 30.0
#: Claims read in one pass. Only a covered save in flight holds an input, so a pass sees every such
#: claim.
SWEEP_BATCH = 64


def run(vault_root: Path, stop: threading.Event) -> None:
    """Sweep at start and then on every interval until `stop`, in the serving process."""
    from . import write_intake_kept

    write_intake_kept.upgrade_at_start(Path(vault_root))
    while True:
        sweep(vault_root)
        if stop.wait(SWEEP_INTERVAL_SECONDS):
            return


def sweep(vault_root: Any, manager: Any = None, *, limit: int = SWEEP_BATCH) -> int:
    """One bounded pass over this vault's claims whose owner died; the number settled.

    Never raises: a pass that fails leaves its claims for the next one.
    """
    try:
        return _sweep(Path(vault_root), manager, limit)
    except Exception:  # noqa: BLE001 - a pass that fails leaves its claims for the next one
        log.warning("the dead-claim sweep could not finish", exc_info=True)
        return 0


def _sweep(vault_root: Path, manager: Any, limit: int) -> int:
    from . import (
        write_intake_kept,
        write_intake_pins,
        write_intake_redeem,
        write_intake_unknown,
        writer_lease,
    )

    manager = manager or writer_lease.get_manager()
    # The claim stores the root as the invocation resolved it (`LeaseManager._receipt_vault_root`).
    root = vault_root.resolve(strict=False)
    # A redeem whose process died ends on its own row, by its phase and its claim.
    claims = _sweep_claims(root, manager, limit)
    ended = write_intake_redeem.sweep_dead(root, manager, limit)
    # A kept save that was sent again and landed, where the landing could not close its row.
    try:
        ended += write_intake_kept.settle_landed(root, manager.idempotency)
    except Exception:  # noqa: BLE001 - its read of the claims has a short bound; the steps below never wait for it
        log.warning("the kept saves that landed could not be checked", exc_info=True)
    # An unknown queued save whose claim settled ends as its replay would have; earlier-release rows get classified.
    ended += write_intake_unknown.sweep_claims(root)
    ended += write_intake_unknown.sweep_unclassified(root)
    # A restore that this process's own redeem could not write goes back on its row, with no caller to ask.
    ended += write_intake_redeem.finish_pending_restores(root)
    # A kept row's link that was never staged goes at the grace end (design decision 13).
    write_intake_kept.drop_links(root, limit=limit)
    write_intake_pins.sweep_pending(root, limit=limit, deadline=time.monotonic() + write_intake_kept.WRITE_BOUND_SECONDS)
    return claims + ended


def _sweep_claims(root: Path, manager: Any, limit: int) -> int:
    from . import write_intake_kept

    claims = manager.idempotency.dead_claims_with_input(str(root), limit=limit)
    if not claims:
        return 0
    owned = write_intake_kept.claims_named(root, [key for key, _, _ in claims])
    settled = 0
    for key, row, stored in claims:
        if key in owned:
            continue  # its open receipt or its redeem settles it
        try:
            with manager.idempotency.dead_claim(key, row) as holder:
                settled += holder is not None and _end_claim(root, manager, key, row, stored, holder)
        except Exception:  # noqa: BLE001 - the claim keeps its input for the next pass, and the next claim needs its own work
            log.warning("a dead claim could not be ended", exc_info=True)
    return settled


def _restore_unsaved(root: Path, key: str, listed: str, parts: Mapping[int, save_settle.Settled]) -> None:
    """Put the uploads of a dead batch back that no save of it can store any more, before its row looks for them."""
    from . import client_artifacts, held_uploads

    held_uploads.restore_batch(root, (
        client_artifacts.batch_part(key, index) for index in range(len(json.loads(listed)))
        if index not in parts or not (parts[index].saved or parts[index].left)))


def _landed_answer(decided: save_settle.Settled) -> dict[str, Any] | None:
    """The answer that the core stored with the commit. A call of several files has none, so its files' rows stand for it."""
    if not decided.saved or decided.parts is None:
        return decided.result
    answers = [decided.parts[index].result for index in sorted(decided.parts)]
    if any(answer is None for answer in answers):
        return None  # Python saved one of them, and its commit holds no answer
    return {"files": [row for answer in answers for row in answer["leaf_result"]["files"]]}


def _end_claim(root: Path, manager: Any, key: str, row: tuple[Any, ...], stored: str, holder: Any) -> bool:
    """End one dead claim that this sweep holds; False leaves it, with its input, for the next pass. An error does too."""
    key_digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    evidence = partial(manager.exact_commit_evidence, root, key_digest)
    decided = None
    if (token := manager.idempotency.open_token(key)) is not None:
        try:
            decided = save_settle.settle_claim(root, token)
            if decided.parts is not None:
                _restore_unsaved(root, key, token, decided.parts)
        except (OpError, OSError):
            return False  # the store or the held uploads cannot be asked now
    committed = manager.idempotency.claim_committed(row, evidence) or decided is not None and decided.saved
    # A call of several files that stopped between two of them landed in part, and its receipt says "outcome unknown".
    is_cancelled = decided is not None and not decided.left and not any(part.saved for part in (decided.parts or {}).values())
    # The executing timestamp bounds inference after a create's owner disappeared.
    started = row[3]
    expires = started + manager.config.mutation_timeout_seconds + 2 * SWEEP_INTERVAL_SECONDS
    ended = (
        _keep_claim(root, key, stored, committed, cancelled=is_cancelled, left=decided.left if decided is not None else (),
                    result=_landed_answer(decided) if decided is not None else None,
                    within_window=lambda: started <= manager.idempotency.clock() <= expires,
                    digest=row[0], began=started, idempotency=manager.idempotency)
        and manager.idempotency.settle_dead_claim(
            key, holder, evidence, decided, follow=partial(_follow, root, stored))
    )
    if ended and token is not None and decided is not None and decided.parts is not None:
        _follow_parts(root, key, stored, json.loads(token), decided.parts)
    return ended


def _follow(root: Path, stored: str, settled: save_settle.Settled, part: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Do what comes after the commit of a save that the core made for the dead claim of the input ``stored``."""
    from . import save_door, write_intake_kept

    captured = write_intake_kept.Capture.decode(stored)
    return save_door.follow_settled(
        root, captured.command, settled, arguments=captured.leaf(), login=captured.principal, part=part)


def _follow_parts(root: Path, key: str, stored: str, files: list[Any], parts: Mapping[int, save_settle.Settled]) -> None:
    """`_follow` for each file that the core stored of a call of several. The call has no answer that could name them."""
    for index, settled in parts.items():
        if settled.result is None:
            continue
        try:
            _follow(root, stored, settled, {"key": key, "index": index, "kept": files[index]})
        except Exception:  # noqa: BLE001 - the file is stored, and the next one needs its own work
            log.warning("what follows a settled file could not be done", exc_info=True)


def _keep_claim(vault_root: Path, key: str, stored: str, committed: bool, *,
                within_window: Callable[[], bool], cancelled: bool = False, left: tuple[str, ...] = (),
                result: dict[str, Any] | None = None, digest: str | None = None, began: float | None = None,
                idempotency: Any = None) -> bool:
    """Write the claim's row; whether the row exists now.

    ``digest`` is the claim's own and ``began`` the time of the try. With them the row of a try that did not land is
    closed at once where the same call landed meanwhile, and one that landed closes the others
    (`write_intake_kept.answer_not_landed`).

    Commit evidence clears the input only where the answer of the save, or its kind, accounts for the whole of it. An
    authoritative absent create target gives a safe resend, and so does a save that the store holds as ``cancelled``
    (`save_settle`): neither can have landed. A save that did not land and ``left`` files in the vault gives none, whatever
    its target says, and its row names them for the person. ``result`` is the answer that the save core stored with its commit.
    """
    from . import (
        cli_ops,
        write_intake,
        write_intake_kept,
        write_intake_redeem,
        write_intake_settle,
        writer_lease,
    )
    from .governance.principal import request_scope
    from .mutation_terminal import whole_landing

    captured = write_intake_kept.Capture.decode(stored)
    custody, files = write_intake_kept.save_requirements(write_intake.command_named(captured.command), captured.leaf())
    whole = whole_landing(custody, result, committed=True, files=files, full_reply=result is not None)
    unknown = writer_lease._mutation_outcome_unknown_error(left)  # noqa: SLF001
    ended = cli_ops.public_refusal(unknown) or {}
    target = "unknown" if committed or cancelled or left else _target_verdict(vault_root, captured, within_window=within_window)
    stand = {"left_files": list(left)} if left else {}
    if committed and whole:
        attempt = captured.attempted(ended, told=False, claim_key=key, state=write_intake.APPLIED,
                                     outcome={"swept": True, "committed": True})
        attempt = replace(attempt, keeps_input=False)
    elif committed:
        lost = write_intake_redeem.lost_reply()
        if left:
            lost["message"] += f"; {writer_lease.left_there(left)}"
        attempt = captured.attempted(lost, told=False, claim_key=key,
                                     state=write_intake.FAILED, outcome={"swept": True, "committed": True, **stand})
    elif target == "match" and whole:
        attempt = captured.attempted(ended, told=False, claim_key=key, state=write_intake.APPLIED,
                                     outcome={"swept": True, "inferred": True})
    elif cancelled or target == "absent" and within_window():
        uncommitted = cli_ops.OpError(
            write_intake_settle.NOT_LANDED_CODE,
            # What the store holds as cancelled may have been for a page that exists.
            "Nothing was saved." if cancelled else "The save did not create its destination.",
            "Send the save again.", details={"committed": False},
        )
        attempt = captured.attempted(cli_ops.public_refusal(uncommitted) or {}, told=False, claim_key=key,
                                     state=write_intake.FAILED, outcome={"swept": True, "committed": False})
    else:
        attempt = captured.attempted(ended, told=False, claim_key=key, state=write_intake.FAILED,
                                     outcome={"swept": True, "outcome_unknown": True, **stand})
        # Classified while the call is in memory (OpenSpec settle-unknown-save-outcomes, decision 3).
        # A resend of a save that left its file in the vault would put a second one there, so the intake holds it back too.
        attempt = replace(attempt, read_first=bool(left) or write_intake_kept.read_first_of(captured.command, captured.leaf()))
    # A crash row records how its save ended even past a cap, without its input (`Attempt.ending`).
    attempt = replace(attempt, ending=True)
    claim = None if digest is None else writer_lease._claim_name(digest, key)  # noqa: SLF001
    if attempt.error_code == write_intake_settle.NOT_LANDED_CODE:
        # Only such a row: a redeem reads the claim of another one as a resend that may have written (`resent`).
        attempt = replace(attempt, began=began, resend_claim=claim)
    if write_intake_kept.keep_with_files(vault_root, attempt, borrow_holds=False).intake_id is None:
        return False
    if idempotency is not None and claim is not None:
        if committed and whole:
            # The process died after the commit, so the landing itself closed nothing. It was no earlier than its start.
            with request_scope(write_intake.restore_principal(captured.principal)):
                write_intake_kept.answer_not_landed(vault_root, claim, began or 0.0, idempotency)
        else:
            write_intake_kept.close_answered(vault_root, key, idempotency)
    return True


def _target_verdict(vault_root: Path, captured: Any, *, within_window: Callable[[], bool]) -> write_intake_target.Verdict:
    """The target check of the save's effect kind, read as the save's own login reads it."""
    from . import commands, write_intake
    from .command_surface import resolve_command
    from .governance.principal import request_scope

    try:
        leaf = captured.leaf()
        command = resolve_command(captured.command, commands.product_commands_for("mcp"))
        if leaf is None or command is None:
            return "unknown"
        custody = commands.save_custody(command, leaf)
        if custody is None:
            return "unknown"
        with request_scope(write_intake.restore_principal(captured.principal)):
            return write_intake_target.check(vault_root, custody, leaf, allow_create_absence=within_window())
    except Exception:  # noqa: BLE001 - an unreadable target leaves the outcome for the owner
        log.debug("a swept claim's target could not be read", exc_info=True)
        return "unknown"
