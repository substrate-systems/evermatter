# Design

## Context

The artifact broker admits a Cloud acquire request under a gateway grant for the cell and the original address. The broker has bounded pools and one replica. Its scratch volume and in-memory counters end with that replica. The current platform plans for 10,000 cells.

## Decisions

### Admit the requested parts

`choose-video-text-parts` supplies `save_source(parts=...)`, the hosted defaults and the bound on comments and replies. The default requests details and captions. Set the hosted column of the existing YouTube `media-text` row to `on`. Dispatch based on the row's route and the deployment column. Apply the cell list as a second check. Other rows and direct origin grants keep their existing rules.

On the hosted `save_source` path, the Substrate gateway looks up the authenticated tenant's unique owner and billing account. The gateway issues a single-use broker grant for the supplier operation. It binds the cell incarnation, stable billing account, canonical provider item, allowed parts, limits and expiry. Use the requested-parts contract published by Evermatter for gateway validation and defaults. The envelope permits the words required on a first save, even when the caller asked only for comments. Only the authenticated cell may consume that permission, after the normal Source check finds no saved video Source. If it finds one, the cell requests only the explicit parts or the hosted defaults when `parts` is omitted. The broker verifies the grant against its current platform-managed eligibility and allowance configuration. Two cells under one account share its allowance. An expired cell incarnation, stale account binding, missing policy or unbound fields keep the route closed. Caller fields cannot change that identity, plan or grant.

A grant starts one bounded job. The broker can make internal calls only within its signed parts, page limit and deadline. A new same-link save requesting more discussion gets a fresh grant for that item, part and limit. The broker selects its stored cursor by the granted item, part, and thread when reading replies. It uses only an entry owned by that account or covered by current public proof. The broker checks every selected cursor against that identity before dispatch. The caller never receives or supplies a provider cursor. A grant for details cannot fetch a discussion or extend one.

Use the canonical item ID and a fixed supplier endpoint. The adapter returns a bounded document for that part. The cell uses the existing media-link writer. Reserve `unavailable` for a confirmed absence. Report privacy and uncertainty with their own reasons and do not infer that a part is absent. Keep captions in the supplier's reported track. Record the acquisition route and retrieval time per part separately from the cell's filing time. A cache hit retains the original acquisition and retrieval facts. Do not request a translation or speech recognition.

### Use the broker's existing scale boundary

Keep the credit ledger and public cache in separate durable volumes owned by the broker. Reuse the media edge's volume pattern for the broker's existing single replica. Credit transactions end before HTTP requests. Limit the cache by total bytes, part size, page count and retention. Use indexed lookups and bounded eviction batches. Exclude active pages from eviction and decline a new cache write when bounds still cannot be met. Cache storage pressure leaves accounting available.

Give supplier work its own bounded workers, queue and waiter slots per cell and fleet. Share the broker listener's connection budget with a supplier ceiling that leaves the origin capacity available. Admit a waiter before retaining its request. Reject excess supplier work as busy and keep the link. Retain the media-link response budget of 25 seconds for captions and 40 seconds for the foreground response. Discussion continues only inside the job deadline. Test a fleet-shaped load of 10,000 configured cells and a same-item burst with loopback suppliers while saving a direct origin link.

### Keep one copy of public parts

Each cache key combines a canonical address, supplier, part and cursor. Store typed text, source, fetch time, retrieval status and the next cursor. Keep reply threads separate from top-level comment pages. The broker continues from the last stored cursor. It refreshes details after their configured age. Caption and discussion entries retain their provenance when reused.

Require trustworthy positive public proof for the matching item and result, with an expiry no longer than the approved retention. Check proof before a cross-account cache read, in-flight join or continuation. Before that proof, accounts use separate work and cannot read each other's result. A new page or reply needs its own proof before sharing. A successful response alone supplies no visibility proof. The supplier endpoints probed so far did not return that signal. Keep the route disabled until the supplier or another approved source supplies it.

Drop credentials, expiring media URLs and unrelated fields. Keep account activity outside the public store. Each cell creates its own governed Source. Apply the retention limit to parts and cursor state. A content notice removes matching cache entries and advances a durable item fence. Jobs capture the fence at admission and recheck it before publishing or sharing a result. A cleared notice requires fresh public proof before the item can enter the cache again. Keep the fence through any admitted job's maximum lifetime.

### Reserve credits before a request

Use the configured allowance for the billing account's plan and one fleet allowance for the UTC month. The operator also configures a provider balance floor. Each call reserves its maximum charge before dispatch. The same transaction marks the request and decrements available allowance. Parallel requests cannot take the same remaining credit.

Use a supplier account dedicated to this broker. Pause dispatch and drain in-flight transport before initializing or raising the balance bound. Read a verified balance and subtract every unresolved maximum charge the receipt cannot prove was reflected. When an in-flight call has no response, keep its reservation across restart and month rollover. Allow reports during normal dispatch only to lower the conservative bound. Confirmed charges can release surplus from the original reservation. Store operation identity and totals for reconciliation outside the public cache. An unknown balance or unavailable ledger pauses paid calls while cache reads and link saves continue.

The cell reports the cap, used allowance and UTC reset date when the account reaches its limit. When the fleet cap or floor stops the route, report that state and raise one operator alert for the stop. Treat an unissued or refused supplier call as a known state, and a missing charge receipt as unknown. Do not automatically retry a call whose charge is unknown.

## Deployment and undo

Ship an empty list of enabled cells. Without a trusted account mapping, spend configuration, retention policy or supplier key, the broker makes no paid calls. Before activation, prove Cloud Source removal and confirm the supplier terms, charge receipts, balance semantics and public classification. Keep the feature off until the operator approves that activation.

To stop new paid calls, remove the cell from the list. Preserve the accounting and public store across a rollback. A later deployment reads and reconciles that state before it admits another paid call.
