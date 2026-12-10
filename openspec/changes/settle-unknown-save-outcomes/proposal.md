## Why

A save should land, or the person should hear in the same reply that it did not and why. Recent fixes made most outcomes definite. A retained refusal now ends a queued save failed, and a commit whose reply was lost now ends applied. Three gaps stay where the same call is sent again.

- A later sign-in of the same client that sends an identical call is told only that an identical save was already sent. This happens whether the earlier save is queued, applied, refused or unknown. The next step names local commands that a person in a chat cannot run.
- A save that gave up with no effect holds the identical call of every other sign-in until the owner dismisses it.
- A save whose effect is unknown holds the identical call for good. Its intake row keeps an unbounded retry deadline. For an interactive save or an open receipt, the idempotency claim of the call's own identity also answers "outcome unknown" to every later call. The notice tells the agent to send the save again if it did not land, but that call cannot run.

A later sign-in already hears of an earlier sign-in's failed saves through the save notice. This change covers the reply to the identical call itself, and the saves that are open, applied or unknown.

## What Changes

- Hold an identical call of a save with an unknown effect for a bounded time: the save's own retry window or a configured hold, whichever is longer. After the hold, the identical call runs as a new save. The same bound ends the idempotency claim of a save that the intake or the kept-save seam records.
- Answer an identical call from another sign-in by the earlier save's state. An open save runs nothing, and the reply says that it is on its way. An applied save runs nothing, and the reply says that it is saved. A refused save, a save that gave up with no effect and an unknown save after its hold let the call run as a new save. The reply never carries the earlier sign-in's reference or arguments.
- Settle more unknown saves by evidence. A queued save that ends unknown takes the target check, as a kept save already does. A save that settles through an earlier claim is settled when that claim records a definite outcome, by a resend or by the sweep.
- Close an unknown save when its own call runs again and applies. When the save adds content, that reply tells the agent once to check for a second copy.
- Give the agent one plain next step for an unknown save: read its target once, and send the same save again if it is missing. No reply asks the person to settle it by default. No first sentence names a command or an error code.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: an unknown save holds its identical call for a bounded time, another sign-in of the same client hears the earlier save's state, more unknown saves settle by evidence, and an unknown save closes when its own call lands.

## Reversal

This change replaces these earlier rules within the bounds above.

- `scope-queued-write-receipts`: an unknown effect keeps its execution claim until the outcome is proved, and a newly signed-in client learns nothing of the earlier save's outcome.
- `unify-durable-write-receipts`, "A resend of a save that gave up with its effect proved queues it again": a resend of any other failed save returns its failed receipt and runs no write. This stays true for the login that sent it, within its retry window or its hold.
- `keep-every-write-attempt`, decision 12: no agent sends an unknown save again, and the person settles it. The person can still settle or dismiss it, but that is no longer the default next step.
- `name-every-failed-save`: a not-confirmed save never clears when its own call lands, and a not-confirmed kept save tells the agent to have the person settle it.

The reason is the applied case. An identical call to a save that is proven applied already runs again once its retry window ends. An unbounded hold on an unknown save prevents no duplicate that the applied case prevents. It only blocks the resend that the agent is told to send.

A save that is proven applied still never runs again within its retry window. A save with an unknown effect never runs again within its hold.

## Disclosure

An identical call from another sign-in now learns the earlier save's state. It learns the stored outcome of an applied save only under the basis that already lets the notice name an earlier sign-in's failures: the same client registration and `write_intake._stored_details_admitted`. The reply never carries the earlier reference or the stored arguments. The caller sent the same arguments, so it learns nothing new about them. A held reply says when the hold ends, which tells the caller roughly when the earlier outcome was recorded.

## Impact

- `write_intake.py`: the hold, the answer by state, the target check when a replay ends unknown, the claim read on a resend, a check before a give-up queues again, and the reply text.
- `writer_lease.py`: the same identity's next call ends the unknown claim of a save that the intake or the kept-save seam records, once its hold ends. Within the hold, the refusal says when. Every other mutation keeps a fail-closed unknown claim.
- `write_intake_sweep.py`: one bounded step reads the claims of unknown saves that settle through an earlier claim.
- `write_intake_kept.py`, `write_intake_notice.py` and `write_intake_settle.py`: an unknown queued save records its call digest and closes when that call lands, and the not-confirmed line names one next step.
- The intake keeps its tables and its projection triggers. One partial index is created with the first unknown save that settles through an earlier claim.
- The setting `EVERMATTER_UNCONFIRMED_SAVE_HOLD_SECONDS` sets the configured hold. The default is 600 seconds.
- This change archives after `scope-queued-write-receipts`, `unify-durable-write-receipts` and `name-every-failed-save`, because it modifies requirements that those changes add or modify.
