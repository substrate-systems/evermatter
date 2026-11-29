## Context

The intake already retains arguments, a caller binding, and a retry identity in a per-vault database. Its drainer uses the ordinary dispatcher and marks the start of canonical effects. The store's in-memory request queue can still take work before that intake owns it. A caller timeout at that point has no resolvable intake reference.

The receipt-led retrieval overlay proves canonical bytes against their committed hashes. It cannot prove a proposal that has yet to commit.

## Decisions

### Persist covered saves before execution

Use the intake as the only owner of accepted saves on the new path. Commit the existing intake row before dispatch. Reuse the receipt lookup and the existing effect-based admission checks.

Keeping an inline path that registers a receipt after a timeout leaves an interval where the process can exit with a live write and no pollable owner. A second journal would make the dispatcher resolve two owners for the same payload.

Move replay-safe owner saves first. Before applying an operation with borrowed input bytes, prove that the intake can retain the bytes, authorisation, and lifespan that the dispatcher needs across a restart. An operation that cannot establish custody has no accepted outcome. Keep capability issuance, validation calls, and maintenance controls outside the knowledge-write receipt.

Qualify the managed personal MCP ingress first. Cover verified owner sessions that use the implicit retry identity. That identity binds the verified client and payload and stays stable through token refresh. Explicit keys have their own namespace. Use the existing supervisor pause, drain, and promotion to qualify one worker for the covered identity. Keep the original receipt store and intake under that worker's ownership. A later replica rollout needs a recovery proof with separate state directories.

Before accepting a new row, look for an existing intake receipt under the original identity. If none exists, consult the original canonical receipt namespace without claiming execution. Return the existing terminal through its normal replay and release path. Keep an unresolved prior claim unresolved. Treat a lookup failure as unknown. Apply acceptance only when admission can prove that the original identity is free.

The intake lookup and the canonical lookup cannot exclude a competing inline claim on their own. Qualify one dispatcher for each covered original identity first. Every route that can execute under that identity must acquire the same admission fence before choosing inline replay or intake. A takeover must close the previous dispatcher to new calls and prove its outstanding calls have settled or lost writer authority before the new one can accept. Keep the fast path off for an ingress that cannot prove this ownership. A rollback must retain the same intake lookup even when it sends new saves inline. It must also drain rows the new version accepted.

Do not give a pending save a new execution identity merely because a canonical terminal expired. Verify takeover and rollback against both stores, including concurrent calls, an original claim whose owner is still live, an unresolved terminal, and a resend beyond the original terminal's normal retry window. Keep the existing distinct-payload behavior for previously accepted intake rows. Reusing the raw canonical key for those rows would reject a different payload that the existing intake treats as a different save.

### Make terminal state authoritative

Retain the mapping from the original request identity to the same receipt through its retry window. Keep the existing per-attempt claim and canonical proof. Only dispatch a fresh attempt when evidence proves that the previous attempt reached no canonical effect.

A terminal failure records the exact public reason and available commit evidence. A failure with an unknown effect requires reconciliation before another write. Proven no-op results keep their original meaning. The failure notice uses the recorded outcome and never tells a caller that an unproven write saved nothing.

Use `queued_write.ref` as the stable public identity, and add `queued_write.status` with `accepted`, `committed`, or `failed`. Preserve the existing queue state as a compatibility projection. A committed poll returns the released canonical outcome and its existing receipt identity when available. A result that confirms the desired state was already present keeps `mutated: false` and says it was already present. Failed polls carry the existing refusal and `committed` evidence. An unresolved effect has `committed: null`.

An applying receipt can outlive a canonical commit while the worker records its terminal outcome. In that interval, describe the receipt as accepted and awaiting its result. A canonical read can return the committed data as soon as its normal release proof succeeds.

Match hosted reads and notices to the verified owner account, client, and originating login. Token refresh within that login keeps its binding. An unrelated login sees the same exact-lookup outcome as a missing reference. It sees no counts and consumes no notices for that receipt. Keep administrative owner access to prior receipts for recovery. Recheck the originating login against the service that issued it before applying. For a Cloud origin, a cell-owner assertion alone cannot prove that the originating login still holds. Keep covered Cloud acceptance out of rollout until the responsible ingress can supply a revocation check to the worker.

### Keep proposals separate from retrieval evidence

Use the intake's stored, verified caller binding for pending disclosure and confirm current state at release. Where the transport has an authenticated conversation binding, index open references by that binding and return a bounded set. The hosted stateless MCP transport shares login identity across conversations. On that transport, the caller supplies the receipt reference from its write response to recall, search, or a direct read. Each explicit lookup verifies the same account and client as the write. A direct read of a pending creation can return its accepted receipt before a canonical page exists. Recall and search can return an accepted reference without ranking or extracting facts from its pending payload.

Use an opaque receipt to make status lookup a single action. The stateless reads accept up to five explicit references and return only accepted references and statuses. A direct read may use the receipt as its page selector until a canonical page is available. An unreadable intake returns unavailable pending status and leaves the canonical answer intact. Apply current egress authority to receipt details. A reusable OAuth principal or explicit idempotency key alone does not establish a conversation for automatic read disclosure. If the transport cannot establish the required binding, it can still provide authorised exact-receipt lookup.

This follows the separation between action status and useful tool result in [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents), and the enforceable disclosure boundary in [How we contain Claude](https://www.anthropic.com/research/how-we-contain-claude).

## Risks and rollout

The change adds a durable transaction to covered saves. Measure the full public reply on the 8,000-page generated fixture during a held store and on a warm idle store. Require a p95 below one second for admitted saves with owned inputs. Report canonical settlement and committed projection separately.

Bound open saves by a configured per-vault count and total retained input bytes before admission. Maintain the envelope count and charge with receipt row transitions. Read the existing original-byte charge in the same transaction. Backfill old envelopes in bounded sequence batches. Keep retry and drain available during backfill. Check new admissions from every queue producer while the early producer is enabled. An over-cap transaction leaves no new receipt, alias, or transfer. Existing claims may still answer. Drop exact queue position from the new acceptance result to avoid counting the backlog in its write transaction. Keep existing queued rows' order. During transient contention or unavailable authorisation, leave an accepted save visible with its current wait reason. Settle permanent refusals with the evidence that makes them permanent.

Qualify admission under a sustained full queue as well as a single occupied store. Record admission time, refusal rate, oldest queue age, and concurrent read latency. Run the existing post-commit acknowledgement gate on its original boundary. Acceptance timing does not cover that gate.

Retain the queue and receipt formats needed to drain previously accepted saves across an upgrade or rollback. Verify restart and rollback on a disposable cell with the exact candidate.

### Retain attached Source inputs

Reuse the Source attachment checks and acquisition limits. Bound concurrent preparations and charge their bytes before writing them. Stream fetched originals into intake's preparation so acceptance needs no second full copy. Sync each original and its intake-owned directory before writing the receipt. Transfer the preparation's reservation with the ordered attachment manifest and exact request alias in the intake transaction. Record acquisition failures by file position. A batch with no acquired originals returns its existing failure before admission. A mixed batch can accept the files it owns and keeps the other files' refusals. Keep signed URLs and private paths out of receipt arguments. Only remove an unreferenced preparation after proving its preparer has stopped and reading the intake successfully.

If retained originals already use the intake allowance, compare renewed handles in a bounded borrowed stage. Reserve intake space before copying different bytes into custody. Reclaim an accepted copy after the terminal confirms that Source storage owns every original in that preparation. Keep ambiguous or failed originals until their custody decision settles.

Check the exact request alias before fetching an attachment again. Match a refreshed handle only after verifying its original bytes and the fields that affect the Source. For a failed position, require the same hashed original handle identity. Resolve concurrent exact and verified content matches in the same acceptance transaction. If a refreshed handle matches, commit its exact alias before returning the existing receipt. A batch that now acquires a formerly unavailable file has a different identity. A receipt from an older version only supports the identity that version recorded.

The drainer opens the manifest through its internal claim and rebuilds a private attempt stage for the existing Source command. The public tool cannot supply a local path or a manifest. Keep a bounded outcome for every file outside the general reply size cutoff. A partial commit reports applied and failed files. An all-failed batch cannot appear committed. Replay after an interrupted batch requires durable per-file proof. When a file may have committed and its proof is missing, keep its effect unknown and require reconciliation.

Qualify the reader, alias lookup and drainer with new attachment acceptance off before turning on the producer. Keep those capabilities present during an admission rollback. Preserve the old replay for existing Source rows that have raw handles but no manifest. Keep an interrupted attempt's outcome unknown unless its effect can be proved or ruled out. Qualify fetched attachments first. When adding held uploads, keep the verified hold usable until intake commits exclusive custody and reconcile an interrupted handoff. Measure borrowed acquisition separately. Measure acceptance through the reply from the point where acquisition has verified all available bytes.

## Open policy

Choose when an accepted save at the head of the queue ends after a prolonged dependency outage. Keep the original inputs and distinguish proven non-commit from an unknown commit. Choose the retained-byte policy for terminal failures before setting the admission budget.
