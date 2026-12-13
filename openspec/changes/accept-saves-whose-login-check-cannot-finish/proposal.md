## Why

Before the intake accepts a save from a signed-in login, it asks the issuer to verify that login within a short bounded allowance. When the issuer cannot answer in time, the intake refuses the save retryably before it stores anything. A connector does not resend a refusal, so the save is lost unless the agent sends it again.

The drainer already verifies the login before each replay, so a save stored without that check is never applied for a login that has ended. The intake accepts four costs for this:

- A save from a login that turns out to have ended is stored but never applied. It counts against the per-login bound, and the owner's list shows it as failed.
- A save over a small per-login bound is refused and not kept. The bound protects the queue that all logins share. It counts only the saves stored since the issuer last verified that login, so a login that the issuer answers for meets it only after a run of checks that cannot finish.
- A fetched Source save from a login that the issuer has not verified is refused and not kept, because the service fetches no link for such a login.
- While the issuer still cannot answer for a login when the drainer reaches its save, that save holds the head of the shared queue for the head-of-queue wait (30 minutes by default) before it fails. The saves of other logins wait behind it. Up to the per-login bound of such saves can hold the head in turn. Moving such a save to the tail would change the queue's ordering contract, so a separate change decides it.

## What Changes

- A new save whose login check cannot finish at admission is accepted and returns the ordinary receipt.
- The receipt names only that save: its reference, state and acceptance time, with no queue position, no `save_notice` and no named `unsettled_writes` block. The transport releases it with the bounded admission check, and an issuer that still cannot answer there does not withhold it.
- A send from such a login that meets an existing receipt (an open receipt, a retained claim or a stored Source with the same content) keeps the retryable refusal. Lookups and lists keep theirs too.
- One login holds at most 8 open saves stored before its login is verified. `EXOMEM_WRITE_INTAKE_MAX_UNVERIFIED_PER_LOGIN` changes the bound. A further save gets the retryable `WRITE_INTAKE_BUSY` refusal for that login only, and the service keeps no copy of its input. An admission or release check that verifies the login clears its count.
- A fetched Source save keeps the retryable refusal while its login check cannot finish, so no link is fetched for a login that the issuer has not verified.
- The drainer verifies the login before the replay. A login found ended settles the save `failed` with `INTAKE_LOGIN_REVOKED`, and its arguments are never applied. The failure says that the service could not verify the login when the save arrived.
- A login that stays unreadable through the head-of-queue wait fails the save with `INTAKE_LOGIN_UNREADABLE`, and its arguments stay kept. The failure says that the service could not verify the login.
- A login that the issuer reports as ended at admission is still refused at admission.

## Capabilities

### Modified Capabilities

- `busy-write-intake` accepts a new save whose login check cannot finish, bounds such saves per login and verifies their login before the replay.

## Impact

`write_intake` admission and release, `write_intake_capacity`, `write_intake_notice`, and their tests. The intake table gains a nullable `unverified_login` column and a partial index on the first such save; an earlier release ignores both. In the active changes `scope-queued-write-receipts` and `unify-durable-write-receipts`, the requirement text excepts a new save's own reference in the reply that accepts it, and the scenario "The issuer cannot confirm a previously valid login" accepts a new save within its login's bound, except a fetched Source. The `scope-queued-write-receipts` design states the same rule.
