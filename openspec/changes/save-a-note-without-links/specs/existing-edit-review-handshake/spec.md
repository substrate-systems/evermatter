## MODIFIED Requirements

### Requirement: Review Intent Is Non-Circular During Validation

A validation-only existing edit carrying `relation_disposition="reviewed_none"` and a non-empty `relation_review_reason` SHALL validate all other transition and governance constraints without requiring or comparing `relation_review_hash`. Where a link review applies to the page, a decision is recorded only when the supplied review hash exactly equals the validated transition fingerprint. A commit that omits the hash SHALL save the edit without the decision and SHALL return one warning with a pointer to `semantic.relation_review_hash`; a present, wrong hash yields `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`. Where no link review applies, such as an entity page, the review fields SHALL be ignored and no refusal follows.

#### Scenario: Validation omits the unknown review hash
- **WHEN** a client validates an otherwise valid edit with reviewed-none intent and no `relation_review_hash`
- **THEN** validation succeeds and returns the `relation_review_hash` that a commit needs to record the decision

#### Scenario: Commit supplies the wrong review hash
- **WHEN** a client commits reviewed-none intent to a page that takes a link review, with a hash other than the validated `relation_review_hash`
- **THEN** the write is refused with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`

#### Scenario: Commit omits the review hash
- **WHEN** a client commits a validated edit with reviewed-none intent, a reason and no `relation_review_hash` to a page that takes a link review
- **THEN** the edit commits, records no review decision, and returns one warning that the decision was not recorded
- **AND** the warning names `semantic.relation_review_hash` as the source of the value

#### Scenario: Commit to a page that takes no review omits the review hash
- **WHEN** a client commits reviewed-none intent with a reason and no `relation_review_hash` to an entity page
- **THEN** the write commits, records no review decision, and returns one warning that the review fields were ignored

### Requirement: Every Edit Kind Can Recover From A Stale Disposition

All advertised edit kinds, including fill-row, SHALL support validation and the transition and relation-review fields that record a decision for a page whose finding is `RELATION_DISPOSITION_STALE`, without changing to another operation. No edit kind SHALL need those fields to commit.

#### Scenario: Fill-row page has stale disposition
- **WHEN** a client validates a fill-row edit on a page with a stale relation disposition and then commits with the returned transition and review values
- **THEN** the row edit commits through the same governed existing-page transition contract and records the decision

#### Scenario: Fill-row page has stale disposition and the client sends no review
- **WHEN** a client commits the same row edit without review fields
- **THEN** the row edit commits with the `RELATION_DISPOSITION_STALE` warning
