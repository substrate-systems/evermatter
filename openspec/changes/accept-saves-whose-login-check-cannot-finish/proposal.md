## Why

Before the intake accepts a save from a signed-in login, it asks the issuer to verify that login within a short bounded allowance. When the issuer cannot answer in time, the intake refuses the save retryably before it stores anything. A connector does not resend a refusal, so the save is lost unless the agent sends it again.

The drainer already verifies the login before each replay. A refusal at admission therefore protects nothing that the replay does not also protect, and it drops the save.

## What Changes

- A save whose login check cannot finish at admission is accepted and returns the ordinary receipt.
- The receipt names only that save: its reference, state and acceptance time, with no queue position.
- The drainer verifies the login before the replay. A login that has ended settles the save `failed` with `INTAKE_LOGIN_REVOKED`, and its arguments are never applied.
- A login that the issuer reports as ended at admission is still refused at admission.
- Lookups, lists and resends from a login whose check cannot finish keep their retryable refusal.

## Capabilities

### Modified Capabilities

- `busy-write-intake` accepts a save whose login check cannot finish and verifies that login before the replay.

## Impact

`write_intake` admission and its tests. The intake schema, the drainer and the receipt formats do not change. The scenario "The issuer cannot confirm a previously valid login" in the active changes `scope-queued-write-receipts` and `unify-durable-write-receipts` now allows the new save's own reference.
