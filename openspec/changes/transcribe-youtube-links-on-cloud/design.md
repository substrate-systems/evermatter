# Design

## Context

The artifact broker admits a Cloud acquire request under a gateway grant for the cell and the original address. The broker has bounded pools and one replica. Its scratch volume and in-memory counters end with that replica. The current platform plans for 10,000 cells.

## Decisions

### Resolve the account at admission

The gateway and the platform own the mapping from a cell to its billing account. Use the broker's trusted mapping and grant subject to select the account and its allowance. Two cells for one account use one allowance. The request body carries the requested parts and no account or allowance override. A missing mapping leaves the link as a citation.

Use the existing provider row and canonical video ID. The broker is the only service with the supplier key. The adapter sends one address and one part to a fixed API endpoint. It returns a bounded document for that part. The cell files it with the existing media-link writer. Private and unknown availability use the existing unavailable part state. Keep captions in the supplier's reported track with its original provenance. Do not request a translation or speech recognition.

### Use the broker's existing scale boundary

Keep credit accounting and the public cache in durable state owned by the broker. Reuse the media edge's persistent volume pattern for the broker's existing single replica. Give the broker its own volume and database. A database transaction reserves the account and fleet cap in one write. It ends before the HTTP request begins. The cache uses indexed part lookups and one active fetch per part and cursor. Requests waiting for the same part join that fetch.

Share the media-link job deadline. Do not extend the foreground wait to fetch more pages. Put supplier calls in a bounded pool and stop each call within the grant's remaining window. A queued or incomplete job reports the missing parts. Use the configured page limit and paginate all scans over retained entries.

### Keep one copy of public parts

Each cache key combines a canonical address, supplier, part and cursor. Store typed text, source, fetch time, retrieval status and the next cursor. Keep reply threads separate from top-level comment pages. The broker continues from the last stored cursor. It refreshes details after their configured age. Caption and discussion entries retain their provenance when reused.

Store a public part only when the supplier positively identifies it as public. Do not make a shared entry from an unlisted, private or unknown result. Discard credentials, expiring media URLs and unrelated payload fields. Keep account identity and query history out of the public store. A cell makes its own governed Source from the returned parts. Use a configured retention period and the Cloud content notice path for removing a shared entry.

### Reserve credits before a request

Use the configured allowance for the billing account's plan and one fleet allowance for the UTC month. The operator also configures a provider balance floor. Each call reserves its maximum charge before dispatch. The same transaction marks the request and decrements available allowance. Parallel requests cannot take the same remaining credit.

Settle a reservation using a confirmed supplier charge. Release surplus only when the supplier confirms it. Keep a request with an unknown charge reserved across restarts. Apply provider balance reports conservatively when responses arrive out of order. An unknown balance or unavailable ledger blocks paid calls. Cache reads and link saves still work. Store operation identity and totals for reconciliation without storing the address in the credit ledger.

The cell reports the cap, used allowance and UTC reset date when the account reaches its limit. When the fleet cap or floor stops the route, report that state and raise one operator alert for the stop. Treat an unissued or refused supplier call as a known state, and a missing charge receipt as unknown. Do not automatically retry a call whose charge is unknown.

## Deployment and undo

Ship an empty list of enabled cells. Without a trusted account mapping, spend configuration, retention policy or supplier key, the broker makes no paid calls. Before activation, prove Cloud Source removal and confirm the supplier terms, charge receipts, balance semantics and public classification. Keep the feature off until the operator approves that activation.

To stop new paid calls, remove the cell from the list. Preserve the accounting and public store across a rollback. A later deployment reads and reconciles that state before it admits another paid call.
