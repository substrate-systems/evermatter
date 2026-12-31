## MODIFIED Requirements

### Requirement: A create or supersede commits its previewed draft

A commit of `notes.create` or `notes.supersede` SHALL require the draft fields that its preview returned. A commit without all three SHALL refuse with `INVALID_DRAFT_TOKEN` before the leaf runs. The review fields SHALL be optional: a note that links to nothing SHALL commit without them. Neither operation SHALL take `vocabulary_decision`.

#### Scenario: A commit without its draft identity

- **WHEN** a caller sends `notes.create` without `validate_only` and without `draft_token`
- **THEN** the service refuses with `INVALID_DRAFT_TOKEN`
- **AND** the vault holds no new note

#### Scenario: A note without a qualifying relation

- **WHEN** a preview of `notes.create` reports `relation_disposition` as `missing`
- **AND** the caller commits with its draft fields and no review fields
- **THEN** the service creates the note
- **AND** a commit that adds `relation_disposition` set to `reviewed_none`, a reason and the preview's `relation_review_hash` also records the decision

### Requirement: A restore runs the relation review

A status transition that moves a retired or draft note back to a live status SHALL run the relation review of the leaf and SHALL return its finding. The review fields SHALL be optional.

#### Scenario: A restore that needs no review

- **WHEN** a caller sets a `draft` note with a qualifying relation back to `active`
- **THEN** the note's status is `active`

#### Scenario: A restore that needs a review

- **WHEN** a caller sets a retired note with no qualifying relation back to `active` without review fields
- **THEN** the note's status is `active` and one warning of the reply says that no link of the page reaches a page that counts as a connection yet
- **AND** the same transition with `relation_disposition` set to `reviewed_none` and a reason also records the decision
