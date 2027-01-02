## ADDED Requirements

### Requirement: Bootstrap teaches that a note needs no link to save

The bootstrap contract, the tool descriptions and the shipped skill SHALL tell an agent to save first. They SHALL say that a note without a link saves and waits in the `unlinked` queue. They SHALL tell the agent to link a related page, with a specific kind when the text says it, in the same call. They SHALL NOT tell it to ask the person which pages relate, or that a link, a reason or a review field is needed to save.

#### Scenario: An agent reads the guidance before its first save
- **WHEN** a generic agent reads the bootstrap contract and has a fact that names no related page
- **THEN** the guidance leads it to one save call with no review field and no question to the person

#### Scenario: The guidance still asks for a relation that the text states
- **WHEN** a generic agent reads the same guidance and the text says that one page supports another
- **THEN** the guidance leads it to write that relation in the first call

## MODIFIED Requirements

### Requirement: Executable Reviewed-None Bootstrap Guidance

The bootstrap contract SHALL describe reviewed-none using the exact canonical value
`reviewed_none` and the exact public parameter names. It MUST say that the decision is optional
and records that no truthful relation applies, with an explicit bounded reason. It MUST say
that a decision on a validated draft also sends its returned `relation_review_hash`, and one on
a validated edit its `transition_token` and `relation_review_hash`. A `generic` disposition
needs that token and hash with its reason; the guidance MUST say so. It MUST NOT refer to a
response field that is not present.

#### Scenario: Generic agent can commit a zero-candidate draft

- **WHEN** an agent reads bootstrap guidance and has a draft for which no truthful relation applies
- **THEN** the guidance says that the draft commits as it is
- **AND** it supplies `relation_disposition="reviewed_none"` with an explicit `relation_review_reason` for an agent that knows why the page links to nothing
- **AND** it tells the agent that a validated draft also echoes the returned `relation_review_hash`
- **AND** no undocumented guess is needed to form the commit call

## REMOVED Requirements

### Requirement: Full Bootstrap Teaches Existing Edit Review Recovery

**Reason**: No edit is refused for its relation review, so there is nothing to recover from.

**Migration**: "Executable Reviewed-None Bootstrap Guidance" names the fields of an optional decision on an edit. The round trip itself still works, and the tool descriptions hold its fields.
