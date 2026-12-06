## Why

A reviewed edit that carries `unlinked_reason` could never commit through the typed tools. On a profile page that links nowhere, `add_observation` and `edit_note` commit only with the preview's `review` token, which reaches the writer as `transition_token`. The writer then also demanded `relation_review_hash`, which the typed tools cannot send. Every attempt was refused with `INVALID_RELATION_REVIEW`.

The hash is the sha256 of the transition token, so requiring it proved nothing that the token did not already prove.

## What Changes

- A commit that carries the `transition_token` of its validation, a reviewed-none decision and no `relation_review_hash` commits. The server binds the decision to the hash it derives from the token.
- A `relation_review_hash` that the commit does send must still equal that hash, or the write is refused with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`.
- The missing-hash refusal for an existing edit is removed. A creation commit that names a validated draft still needs its three review fields.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `existing-edit-review-handshake`: the requirement "Review Intent Is Non-Circular During Validation" no longer refuses a commit that omits the hash.

## Impact

`semantic_writes.preflight_existing`, the wording of `relation_review.missing_review_fields_error`, the typed tools' spelling of `transition_token` as `review` (`add_observation`, `edit_note`), and the preview's `next_action`, which now asks for `unlinked_reason` when the page needs that decision. The `relation_review_hash` field stays accepted and is still returned by validation.
