## Why

A save whose commit Evermatter could not prove ends `MUTATION_OUTCOME_UNKNOWN`, and its claim never ends. Two gaps follow.

- An identical call from a later sign-in of the same client gets only "an identical save was already sent", even when the earlier save is proven saved or proven refused. The person never hears what happened to the save.
- An unknown save that no evidence ever settles holds its identical call forever. The person can only resend it after the owner dismisses the receipt by hand.

The goal is that every save lands, or the person hears in the same reply that it failed and why.

## What Changes

- An identical call from a later sign-in of the same client gets the settled outcome of the earlier save within its retry window. A proven-applied save answers with that save and runs nothing. A proven-refused save no longer holds the call, which runs as a new save. The reply never carries the earlier login's reference or arguments.
- An unknown save holds its claim for a bounded eligibility, not forever. The settlement sweep settles it before that bound when the writer's claim proves an outcome.
- When the bound ends and the outcome is still unproved, an identical call runs as a new save. Its reply says that an earlier identical save was never confirmed and tells the caller to check the target for a second copy. The earlier receipt stays until the owner dismisses it.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: a later sign-in of the same client gets a settled outcome, and an unknown save's claim has a bound.

## Reversal

`scope-queued-write-receipts` says that an unknown effect keeps its execution claim until the outcome is proved, and that a newly signed-in client learns nothing of the earlier save's outcome. This change replaces both within the bounds above. A save that is proven applied is never run a second time inside its retry window.

## Open decision

The length of the eligibility. It is a setting, not a constant. A longer bound protects an unproved save longer; a shorter bound frees the person's identical call sooner.

## Impact

The intake store keeps its tables. The change archives after `scope-queued-write-receipts`, because it modifies two requirements that change adds or modifies.
