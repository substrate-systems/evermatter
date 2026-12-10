## 1. Turns between logins

- [x] 1.1 Record `turn_effect` at acceptance from the operation entry's declared effect, with the partial index `intake_open_effect` over open rows.
- [x] 1.2 Claim the next due login head in scope-key order after the last claimed login; hold a head that may not run before earlier saves of other logins; fall back to acceptance order while the scope index is not ready.
- [x] 1.3 Count the head wait and failed refusal lookups per save.
- [x] 1.4 Update the docstrings that promise one global order.

## 2. A failed queued save names a later save of its target

- [x] 2.1 Record the exact target key and scope of a queued create or update that failed with nothing committed, with the partial index `intake_failed_target`.
- [x] 2.2 Mark such rows with `later_save_at` when a covered save of the same scope and key commits; clear the mark when the save queues again.
- [x] 2.3 Name marked rows in `unsettled_writes` with `later_save: true` and their own sentence.
- [x] 2.4 Prove on real models that an agent reading the new sentence neither tells the user an unchecked save is saved nor sends the whole content again. Done on invented cases: with the new sentence the agent checked the target and sent only what was missing, where the old sentence led it to tell the user the save was not stored.

## 3. Delivery

- [ ] 3.1 Tests for each scenario, a user note, review, merge and release.
- [ ] 3.2 Archive after `unify-durable-write-receipts` and `keep-every-write-attempt`.
