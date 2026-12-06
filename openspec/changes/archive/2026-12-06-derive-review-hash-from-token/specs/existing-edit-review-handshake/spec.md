## MODIFIED Requirements

### Requirement: Review Intent Is Non-Circular During Validation

A validation-only existing edit with `relation_disposition="reviewed_none"` and a non-empty `relation_review_reason` SHALL validate every other constraint without requiring or comparing `relation_review_hash`. Where a link review applies, a commit that carries the `transition_token` of its validation SHALL NOT require that hash, because the server derives it from the token. A hash that the commit does send MUST equal it; only a wrong one yields `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`.

#### Scenario: Validation omits the unknown review hash
- **WHEN** a client validates an otherwise valid edit with reviewed-none intent and no `relation_review_hash`
- **THEN** validation succeeds and returns the required `relation_review_hash`

#### Scenario: Commit supplies the wrong review hash
- **WHEN** a client commits reviewed-none intent to a page that takes a link review, with a hash other than the validated `relation_review_hash`
- **THEN** the write is refused with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`

#### Scenario: Commit omits the review hash
- **WHEN** a client commits reviewed-none intent with a reason, the `transition_token` of its validation and no `relation_review_hash` to a page that takes a link review
- **THEN** the write commits with the decision bound to the validated transition

#### Scenario: Commit to a page that takes no review omits the review hash
- **WHEN** a client commits reviewed-none intent with a reason and no `relation_review_hash` to an entity page
- **THEN** the write commits, records no review decision, and returns one warning that the review fields were ignored
