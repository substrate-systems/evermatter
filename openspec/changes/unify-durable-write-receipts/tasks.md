## Prerequisite

Use the shipped `retain-failed-write-receipts` and `scope-queued-write-receipts` contracts before enabling pre-dispatch intake.

## 1. Receipt settlement

- [ ] 1.1 Apply current caller authority to polling and terminal release. Verify that another client or login gets the same response for a known and a missing reference and that revocation withholds the data.
- [ ] 1.2 Prove the existing receipt lookups and dispatcher fence establish exclusive ownership before new acceptance. Verify takeover and rollback against a competitive inline claim, a previous unresolved terminal, and a matching resend after expiry.

## 2. Durable admission

- [ ] 2.1 Submit covered replay-safe owner writes to the existing intake before dispatch. Exercise a public MCP Records append and `add_observation`. Verify ordered validation, same-reference retries, an unavailable intake, and process exit before response or during application.
- [ ] 2.2 Route public MCP `save_source` calls with attachments through admission after input custody is proven. Verify expiry, restart, mixed acquisition, and a competing resend with the same bytes. Verify that a fully refused batch creates no receipt and that a save already taken retains its reference when the reply deadline passes.
- [ ] 2.3 Bound open work per vault. Verify expiry and removal of retained input do not let a full queue oversubscribe.
- [ ] 2.4 Compare public admission during an occupied store, on a warm idle store, and at full backlog on the 8,000-page fixture. Include an attached Source batch near the configured byte cap. Verify admitted writes with owned inputs stay below one second p95. Record queue age, refusals, concurrent reads, settlement, and projection durations.

## 3. Caller visibility

- [x] 3.1 Add bounded disclosure to recall, direct reads, and search. Verify two conversations under one login, a guessed reference from another account, a pending creation, and an unreadable intake.
- [x] 3.2 Verify the handover to the existing committed overlay and the removal of failed writes. Exercise both outcomes over MCP with the durable projection delayed.
- [ ] 3.3 Teach the public tool contract to check the same reference until it settles. Prove with a real model that accepted, failed, and unknown results do not lead to duplicate writes or canonical claims. Obtain spend authority before any metered run.

## 5. Failure visibility

- [ ] 5.1 Refuse at admission every queued save that the command's own validation refuses. Verify a schema enum value, a record id used as a row id, and an oversized episode entry each return the commit refusal with no receipt while the store is held.
- [ ] 5.2 Tell every verified owner login once about a failed save, with a content-free notice for logins that did not send it. Verify two clients under one owner, a revoked login, and per-login once-only delivery.
- [ ] 5.3 List failed saves newest first with a continuation in the local intake command and the owner's queued-write review. Verify a page cut at its limit reports the total.

## 4. Integration

- [ ] 4.1 Exercise accepted, committed, and failed responses on the installed candidate in disposable state. Verify old canonical identities, non-attachment receipts, and old raw-handle rows with live or expired handles and with interrupted effects. With acceptance off after rollback, match a handle renewed for the first time, drop the reply, expire the handle, and retry it.
- [ ] 4.2 Audit scope on all list and notice surfaces. Prove issuer-backed origin revocation before extending acceptance to a Cloud ingress.
