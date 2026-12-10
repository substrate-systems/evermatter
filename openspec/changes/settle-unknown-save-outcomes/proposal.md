## Why

A save should land, or the person should hear in the same reply that it did not and why. Recent fixes made most outcomes definite. A retained refusal now ends a queued save failed, and a commit whose reply was lost now ends applied. A save whose effect is unknown still has no way out that the agent can take.

- The identical call of a save with an unknown effect never runs again. Its intake row keeps an unbounded retry deadline. For an interactive save or an open receipt, the idempotency claim also answers "outcome unknown" to every later call. The notice tells the agent to send the save again if it did not land, but that call cannot run.
- A save that did land closes only through the person. The agent prepares a dismissal or a settlement, and the person confirms it. Until then, every reply names the save as not confirmed. A Cloud cell cannot close it at all while its person parts are off.
- The notice tells the agent to send an unknown save again when its target lacks it. When something changed that target after the save, the resend can overwrite the newer value.
- A later sign-in of the same client that sends an identical call hears only that an identical save was already sent. This happens whether the earlier save is queued, applied, refused or unknown. The next step names local commands that a person in a chat cannot run.

## What Changes

- An unknown outcome holds no identical call once an intake row records it. The call runs as a new save and closes the unknown save when it applies. The idempotency claim of the call's own identity ends only where an intake row records the outcome.
- A save whose target may have changed is read-first. That is the case when a later save of any scope wrote its target, when it is an update whose call states no exact version, or when it is an update that an earlier release left. Its line tells the agent to read the target and tell the person what it holds, and never to send it again. For one retry window, its identical call runs nothing.
- The agent closes a save that it found by reading the target. Its `landed` settlement completes at once, writes nothing and needs no person, on a personal install and on a Cloud cell. A `not_landed` settlement and a dismissal still need the person.
- Evidence settles more unknown saves: the target check when a queued replay ends unknown, and a claim of the save that may still commit. Queued unknown saves that an earlier release left get the same check and a record of their call.
- Another sign-in's identical call is answered by the earlier save's state, without its reference or arguments. A queued save whose login has ended ends refused, and the call runs.
- An unknown save gets one next step: read the target once, settle it as landed if it is there, or send the same call again. A reply that runs nothing puts the read first and carries no wait and no retry of the same call. No first sentence names a command or an error code.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: an unknown save no longer holds its identical call, a save whose target may have changed is never sent again, the agent settles a save that it found, more unknown saves settle by evidence, and another sign-in hears the earlier save's state.

## Reversal

This change replaces these earlier rules.

- `scope-queued-write-receipts`: an unknown effect keeps its execution claim until the outcome is proved, and a newly signed-in client learns nothing of the earlier save's state.
- `unify-durable-write-receipts`, "A resend of a save that gave up with its effect proved queues it again": a resend of any other failed save returns its failed receipt and runs no write. This stays true for a definite refusal within its retry window.
- `keep-every-write-attempt`, decisions 12 and 19: only the person settles an unknown save, and a Cloud row with an unknown outcome stays listed until the person acts.
- `name-every-failed-save`: a not-confirmed save never clears when its own call lands, a failed queued save takes a dismissal only, and a queued save that landed waits for the person's dismissal.

Decision 12 refused the agent any action that could duplicate a write. A `landed` settlement runs nothing, so it cannot. The resend that this change lets run is the one that the notice already asks for. It now follows a read. It is never asked for where the target may have changed, and a version guard refuses an edit that states a version when its target changed since.

The applied case shows what a hold costs. An identical call to a save that is proven applied runs again once its retry window ends. An unknown save has no result to replay, so a hold only blocks the resend that the agent sends after it reads the target.

## Disclosure

An identical call from another sign-in now learns the earlier save's state. It learns the stored outcome of an applied save only on the basis that already lets the notice name an earlier sign-in's failures: the same client registration and `write_intake._stored_details_admitted`. The reply never carries the earlier reference or the stored arguments. The caller sent the same arguments, so it learns nothing new about them. A later save marks an unknown save of another scope with a time alone, and the mark carries nothing of the later save. A `landed` settlement reaches only a save that the caller can already prepare to dismiss.

## Impact

- `write_intake.py`: an unknown row is no claim unless it is read-first within its window or a claim of it may still commit; the answer by state, with a login check for a queued save; a check before a give-up queues again; the target check when a replay ends unknown; the claim read on a resend; and the reply text, the `unsettled_writes` entry included.
- `writer_lease.py`: an unknown claim ends on the next identical call only where an intake row records its outcome: a row that names the claim, or else a kept row of the same call in the caller's reach. A dismissal ends the claim that its row names. The fail-closed text leads with the read. Every other mutation keeps a fail-closed unknown claim.
- `write_intake_kept.py`: the seam records the call's claim key on an unknown row. The read-first mark of every scope, the call digest and the close by the same call cover unknown rows. The kept lookup of the closing widens to unknown kept rows.
- `write_intake_settle.py` and `public_tools.py`: a `landed` settlement of an unknown save completes at once, on Cloud too. The tool surface contract is regenerated.
- `write_intake_sweep.py`: one bounded step reads the claims of unknown saves that may still commit, and one bounded step brings an earlier release's unknown saves up to date.
- `write_intake_notice.py`, `agent_refusal.py` and `cli_ops.py`: one next step for an unknown save, a read-first line, and no retry in a reply that runs nothing.
- The intake adds two nullable columns, `read_first_at` and `claim_read_at`, one table of one row that records the earlier release's last sequence, and one partial index. The projection triggers do not change. No setting is added.
- This change archives after `scope-queued-write-receipts`, `unify-durable-write-receipts`, `name-every-failed-save` and `keep-every-write-attempt`, because it modifies requirements that those changes add or modify. Task 6.6 of `keep-every-write-attempt` names the Cloud wording that this change replaces.
