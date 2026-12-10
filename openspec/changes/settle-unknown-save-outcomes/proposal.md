## Why

A save should land, or the person should hear in the same reply that it did not and why. Recent fixes made most outcomes definite. A retained refusal now ends a queued save failed, and a commit whose reply was lost now ends applied. A save whose effect is unknown still has no way out that the agent can take.

- The identical call of a save with an unknown effect never runs again. Its intake row keeps an unbounded retry deadline. For an interactive save or an open receipt, the idempotency claim also answers "outcome unknown" to every later call. The notice tells the agent to send the save again if it did not land, but that call cannot run.
- A save that did land closes only through the person. The agent prepares a dismissal or a settlement, and the person confirms it. Until then, every reply names the save as not confirmed. A Cloud cell cannot close it at all while its person parts are off.
- The notice tells the agent to send an unknown save again when its target lacks it. When something changed that target after the save, the resend can overwrite the newer value.
- A later sign-in of the same client that sends an identical call hears only that an identical save was already sent. This happens whether the earlier save is queued, applied, refused or unknown. The next step names local commands that a person in a chat cannot run.

## What Changes

- An unknown outcome holds no identical call once the intake records it. The call runs as a new save and closes the unknown save when it applies. The idempotency claim of the call's own identity ends only where the intake records the outcome. A dismissed or superseded save leaves a closed-call record for this, which holds none of its arguments.
- A save whose target may have changed is read-first. That is the case when a later save of any scope wrote its target, when it is an update whose call states no exact version, or when it is an update that an earlier release left. The intake decides this once, when it writes the row. The read-first line tells the agent to read the target and tell the person, and never to resend on its own. For one retry window, its identical call runs nothing.
- The agent closes an unknown save without the person in two ways. It settles a save that it found as `landed`. After it tells the person what the target holds, it settles a read-first save as `superseded`. Both complete at once, write nothing to the vault, delete nothing and work on a Cloud cell. A `superseded` settlement classifies an earlier release's save first, and gives a save that is not read-first the plain next step. A `not_landed` settlement and a dismissal still need the person.
- Evidence settles more unknown saves: the target check when a queued replay ends unknown, and a claim of the save that may still commit. Unknown saves that an earlier release left are classified in the background, and queued ones get the same check and a record of their call.
- Another sign-in's identical call is answered by the earlier save's state, without its reference or arguments. A queued save whose login has ended ends refused, and the call runs.
- An unknown save gets one next step: read the target once, settle it as landed if it is there, or send the same call again. A reply that runs nothing puts the read first and names the person's route. It carries no wait and no retry of the same call. No first sentence names a command or an error code.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: an unknown save no longer holds its identical call, a save whose target may have changed is never resent on the agent's own, the agent closes a save that it found or that the person no longer wants, more unknown saves settle by evidence, and another sign-in hears the earlier save's state.

## Reversal

This change replaces these earlier rules.

- `scope-queued-write-receipts`: an unknown effect keeps its execution claim until the outcome is proved, and a newly signed-in client learns nothing of the earlier save's state.
- `unify-durable-write-receipts`, "A resend of a save that gave up with its effect proved queues it again": a resend of any other failed save returns its failed receipt and runs no write. This stays true for a definite refusal within its retry window.
- `keep-every-write-attempt`, decisions 12 and 19: only the person settles an unknown save, and a Cloud row with an unknown outcome stays listed until the person acts.
- `name-every-failed-save`: a not-confirmed save never clears when its own call lands, a failed queued save takes a dismissal only, and a queued save that landed waits for the person's dismissal.

Decision 12 kept the agent away from an unknown row for two reasons: a duplicate write and lost content. A `landed` or `superseded` settlement runs nothing and makes nothing redeemable, so it cannot duplicate a write. It deletes nothing, so no content is lost. A `superseded` row keeps its arguments in owner review, as decision 15 already leaves a superseded kept row without the person. The resend that this change lets run is the one that the notice already asks for. It now follows a read, and it is never asked for where the target may have changed.

The applied case shows what a hold costs. An identical call to a save that is proven applied runs again once its retry window ends. An unknown save has no result to replay, so a hold only blocks the resend that the agent sends after it reads the target.

## Disclosure

An identical call from another sign-in now learns the earlier save's state. It learns the stored outcome of an applied save only on the basis that already lets the notice name an earlier sign-in's failures: the same client registration and `write_intake._stored_details_admitted`. The reply never carries the earlier reference or the stored arguments. The caller sent the same arguments, so it learns nothing new about them. A later save marks an unknown save of another scope with a flag and a time alone, and the mark carries nothing of the later save. A `landed` or `superseded` settlement reaches only a save that the caller can already prepare to dismiss. A closed-call record keeps a dismissed save's scope, command and call digest, but none of its arguments, and no reply shows it.

## Impact

- `write_intake.py`: an unknown row is no claim unless it is read-first within its window or a claim of it may still commit; the classification at finish; the answer by state, with a login check for a queued save; a check before a give-up queues again; the target check when a replay ends unknown; the claim read on a resend; and the reply text, the `unsettled_writes` entry included.
- `writer_lease.py`: an unknown claim ends on the next identical call only where the intake records its outcome. That is a row or a closed-call record that names the claim, or else a kept row or a closed-call record of the same call in the caller's reach. The fail-closed text leads with the read. Every other mutation keeps a fail-closed unknown claim.
- `operation_entries.py`: `_UNIT_GUARD` declares a versioned unit id as an `item_ref` guard, and `names_row_by_key_alone` applies only to a custody with a collection `profile`.
- `write_intake_guard.py`: on the bound path, the version comparison skips an `item_ref` guard that the recorded guards lack, so a row recorded without a unit id keeps its redeem.
- `write_intake_kept.py`: the seam classifies an unknown row and records its claim key. A kept row that the claim lookup matches records the key, and the key moves off a row before its claim takes a new attempt. The later-save mark covers unknown rows of every scope. The call digest and the close by the same call cover unknown rows, and the kept lookup of the close widens to unknown kept rows.
- `write_intake_settle.py`, `write_intake_redeem.py` and `public_tools.py`: `landed` and `superseded` settlements complete at once, on Cloud too. A `superseded` settlement classifies an unclassified row first, and gives a row that is not read-first the plain next step. It and the dismissal of an unknown save write a closed-call record. Redeem refuses a row that carries an unknown outcome in any state. The tool surface contract is regenerated.
- `write_intake_sweep.py`: one bounded step reads the claims of unknown saves that may still commit, and one bounded step classifies an earlier release's unknown saves and brings the queued ones up to date.
- `write_intake_notice.py`, `agent_refusal.py` and `cli_ops.py`: one next step for an unknown save, the read-first line with the person's route, and no retry in a reply that runs nothing.
- The intake adds three nullable columns, `read_first`, `read_first_at` and `claim_read_at`, and two partial indexes. It adds one small table, `intake_closed_calls`, with two indexes, which only the claim lookup reads. The projection triggers do not change. No setting is added.
- This change archives after `scope-queued-write-receipts`, `unify-durable-write-receipts`, `name-every-failed-save` and `keep-every-write-attempt`, because it modifies requirements that those changes add or modify. Task 6.6 of `keep-every-write-attempt` names the Cloud wording that this change replaces.
