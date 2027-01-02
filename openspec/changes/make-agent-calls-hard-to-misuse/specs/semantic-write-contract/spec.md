## ADDED Requirements

### Requirement: A Record Key Is Refused Before The Write Is Admitted

edit_record and edit_plan_item SHALL refuse a `record` or `plan_item` in the form of a UUID, as a record key and a memory id have, before the write is queued, unless the Records rule for an edit by key applies it. The refusal SHALL say that nothing was saved. Where the caller may read that row in time, it SHALL name the row's current id. Otherwise it SHALL say that the value looks like a key and ask for the row `id`, without saying whether a row has it. It SHALL refuse no other string.

#### Scenario: The record key is refused at once while the store is busy
- **WHEN** a client calls edit_record with a row's record key and a field that changed since the row was added, while writes are being queued
- **THEN** the call is refused before queueing, the refusal names the row's current id, and no save is queued

#### Scenario: A key and another mistake in one call
- **WHEN** a client calls edit_plan_item with a plan item's key and a value of the wrong type
- **THEN** the call is refused for the key, and the wrong value may be refused only on the next try

#### Scenario: The key check does not refuse a well-formed row id
- **WHEN** a client calls edit_record with a row id while writes are being queued
- **THEN** the key check passes the call on to the store's own admission

### Requirement: A Row Write Returns The Id The Next Edit Takes

A committed add_record, edit_record, add_plan_item or edit_plan_item reply SHALL carry the row's short id at its committed version as `id`. An edit by that id SHALL pass the stale-edit check while the row is unchanged.

#### Scenario: Edit the row just added
- **WHEN** a client adds a record and then edits it by the `id` from the add reply
- **THEN** the edit commits without a query in between

#### Scenario: A stale id from an older reply
- **WHEN** a client edits a row by an `id` from a reply that a later edit superseded
- **THEN** the edit is refused as stale with the row's current id
