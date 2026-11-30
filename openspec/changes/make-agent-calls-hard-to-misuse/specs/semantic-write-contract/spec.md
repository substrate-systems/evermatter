## ADDED Requirements

### Requirement: A Row Write Returns The Id The Next Edit Takes

A committed add_record, edit_record, add_plan_item or edit_plan_item reply SHALL carry the row's short id at its committed version as `id`. An edit by that id SHALL pass the stale-edit check while the row is unchanged.

#### Scenario: Edit the row just added
- **WHEN** a client adds a record and then edits it by the `id` from the add reply
- **THEN** the edit commits without a query in between

#### Scenario: A stale id from an older reply
- **WHEN** a client edits a row by an `id` from a reply that a later edit superseded
- **THEN** the edit is refused as stale with the row's current id
