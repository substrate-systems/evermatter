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
import logging
import threading
import time
from collections.abc import Callable, Collection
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
    owned = write_intake_kept.claims_named(root, [key for key, row, _ in claims if row[1] == "executing"])
    # A claim that ended as unknown keeps its input until a row has it, for the process may stop between the two.
    unknown = [key for key, row, _ in claims if row[1] != "executing"]
    owned |= write_intake_kept.claims_named(root, unknown, ended=True)
    recorded = write_intake_kept.claims_recorded(root, unknown)
    settled = 0
    for key, row, stored in claims:
        if key in owned:
            continue  # its open receipt or its redeem settles it
        with manager.idempotency.dead_claim(key, row) as holder:
            settled += holder is not None and _end_claim(
                root, manager, key, row, stored, holder, recorded=key in recorded)
    return settled


def _end_claim(root: Path, manager: Any, key: str, row: tuple[Any, ...], stored: str, holder: Any, *,
               recorded: bool = False) -> bool:
    """End one dead claim that this sweep holds; False leaves it, with its input, for the next pass.

    ``recorded`` says that a row of the intake has the input already, so no second one is written: what the store
    says about the claim's token ends that row.
    """
    from . import write_intake_unknown

    key_digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    evidence = partial(manager.exact_commit_evidence, root, key_digest)
    decided = None
    if (token := manager.idempotency.open_token(key)) is not None:
        try:
            decided = save_settle.settle(root, token)
        except OpError:
            return False  # the store cannot be asked now
    if recorded and decided is not None:
        write_intake_unknown.end_kept(root, key, since=row[3], saved=decided.saved, answer=decided.result)
    committed = manager.idempotency.claim_committed(row, evidence) or decided is not None and decided.saved
    # The executing timestamp bounds inference after a create's owner disappeared. A claim that ended has another one.
    started = row[3] if row[1] == "executing" else float("inf")
    expires = started + manager.config.mutation_timeout_seconds + 2 * SWEEP_INTERVAL_SECONDS
    return (
        (recorded or _keep_claim(root, key, stored, committed, cancelled=decided is not None,
                                 result=decided.result if decided is not None else None, digest=row[0],
                                 within_window=lambda: started <= manager.idempotency.clock() <= expires))
        and manager.idempotency.settle_dead_claim(
            key, holder, evidence, decided, input_kept=not recorded, follow=partial(_follow, root, stored))
    )


def settle_named(root: Path, keys: Collection[str]) -> None:
    """Have the store decide the claims `keys` that wait for its answer only, for a redeem of the row that names them.

    A claim that runs, that an open row owns, or that the store cannot be asked about stays: the redeem reads that.
    """
    from . import write_intake_kept, writer_lease

    manager = writer_lease.get_manager()
    for key, row, stored in manager.idempotency.dead_claims_with_input(str(root), limit=SWEEP_BATCH, keys=keys):
        if (manager.idempotency.open_token(key) is None
                or write_intake_kept.claims_named(root, [key], ended=row[1] != "executing")):
            continue
        with manager.idempotency.dead_claim(key, row) as holder:
            if holder is not None:
                _end_claim(root, manager, key, row, stored, holder,
                           recorded=key in write_intake_kept.claims_recorded(root, [key]))


def _follow(root: Path, stored: str, settled: save_settle.Settled) -> dict[str, Any]:
    """Do what comes after the commit of a save that the core made for the dead claim of the input ``stored``."""
    from . import save_door, write_intake_kept

    captured = write_intake_kept.Capture.decode(stored)
    return save_door.follow_settled(root, captured.command, settled, login=captured.principal)


def _keep_claim(vault_root: Path, key: str, stored: str, committed: bool, *,
                within_window: Callable[[], bool], cancelled: bool = False,
                result: dict[str, Any] | None = None, digest: str = "") -> bool:
    """Write the claim's row; whether the row exists now. The row names the claim, with its ``digest``, as the one that
    the same call takes when it is sent again.

    Commit evidence clears the input only where the answer of the save, or its kind, accounts for the whole of it. An
    authoritative absent create target gives a safe resend, and so does a save that the store holds as ``cancelled``
    (`save_settle`): neither can have landed. ``result`` is the answer that the save core stored with its commit.
    """
    from . import (
        cli_ops,
        write_intake,
        write_intake_kept,
        write_intake_redeem,
        write_intake_settle,
        writer_lease,
    )
    from .mutation_terminal import whole_landing

    captured = replace(write_intake_kept.Capture.decode(stored), resend_claim=f"{digest}:{key}" if digest else None)
    custody, files = write_intake_kept.save_requirements(write_intake.command_named(captured.command), captured.leaf())
    whole = whole_landing(custody, result, committed=True, files=files, full_reply=result is not None)
    unknown = writer_lease._mutation_outcome_unknown_error()  # noqa: SLF001
    ended = cli_ops.public_refusal(unknown) or {}
    target = "unknown" if committed or cancelled else _target_verdict(vault_root, captured, within_window=within_window)
    if committed and whole:
        attempt = captured.attempted(ended, told=False, claim_key=key, state=write_intake.APPLIED,
                                     outcome={"swept": True, "committed": True})
        attempt = replace(attempt, keeps_input=False)
    elif committed:
        attempt = captured.attempted(write_intake_redeem.lost_reply(), told=False, claim_key=key,
                                     state=write_intake.FAILED, outcome={"swept": True, "committed": True})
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
                                     outcome={"swept": True, "outcome_unknown": True})
        # Classified while the call is in memory (OpenSpec settle-unknown-save-outcomes, decision 3).
        attempt = replace(attempt, read_first=write_intake_kept.read_first_of(captured.command, captured.leaf()))
    # A crash row records how its save ended even past a cap, without its input (`Attempt.ending`).
    return write_intake_kept.keep(vault_root, replace(attempt, ending=True)).intake_id is not None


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
