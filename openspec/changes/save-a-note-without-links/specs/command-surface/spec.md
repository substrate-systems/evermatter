## MODIFIED Requirements

### Requirement: Self-Describing Reviewed-None Validation

Creation validation responses SHALL expose an additive `relation_review_hash`. When a
reviewed-none decision applies, because the page has no qualifying connection, it MUST equal the
exact `draft_hash` covered by the commit; otherwise it SHALL be null. It SHALL NOT
mean that one is required. Existing hash fields and their semantics MUST remain available
across MCP, REST, CLI, and direct leaves. Replacement previews MUST rewrite both public fields to
the predecessor-bound hash of the commit.

#### Scenario: Zero-candidate validation returns the commit hash

- **WHEN** a new compiled note has no qualifying relation
- **THEN** the response contains `relation_review_hash == draft_hash` and says that the draft commits without a review
- **AND** the response remains non-mutating

#### Scenario: Reviewed-none is not required

- **WHEN** creation validation is satisfied by a qualifying relation
- **THEN** `relation_review_hash` is null
- **AND** existing validation fields remain unchanged

### Requirement: Reviewed-None Compatibility Alias

The public semantic-write boundary SHALL accept both `reviewed_none` and the previously
advertised `reviewed-none` as input, canonicalize both to `reviewed_none` before hash,
reason, writer-lease idempotency digesting, replay, and persistence checks, and name the
accepted spellings when rejecting any other value. The alias MUST NOT relax applicability,
unchanged-draft, hash-match, reason, or replay requirements.

#### Scenario: Advertised hyphen spelling reaches one canonical receipt

- **WHEN** a caller commits an unchanged reviewed-none draft using `reviewed-none`, the
  returned relation review hash, and a valid explicit reason
- **THEN** the commit succeeds under the same checks as `reviewed_none`
- **AND** durable review state stores only canonical `reviewed_none`

#### Scenario: Alias does not bypass review integrity

- **WHEN** either accepted spelling is supplied with a wrong hash or a changed draft
- **THEN** the existing semantic-contract error is returned
- **AND** no Markdown or auxiliary review state is written
- **AND** either spelling without a reason saves the page, records no decision and returns one
  warning that names the reason

#### Scenario: Alias and canonical spelling share one explicit replay identity

- **WHEN** the same valid mutation and explicit idempotency key are first sent with
  `reviewed-none` and retried with `reviewed_none`
- **THEN** writer-lease digesting treats both requests as the same canonical mutation
- **AND** the stored receipt remains underscore-only

### Requirement: Existing Edit Remediation Matches Its Public Schema

The advice of a relation-disposition finding on an `edit_memory` call SHALL name an edit of the saved page. It SHALL name no call parameter and SHALL NOT describe a second call that repeats the edit, because the edit is saved.

#### Scenario: Edit remediation is checked against discovery
- **WHEN** a relation-disposition finding is rendered for `edit_memory`
- **THEN** its text names no review field, no transition token and no draft field
- **AND** it names a prose link or a specific relation that an edit of the saved page can add
