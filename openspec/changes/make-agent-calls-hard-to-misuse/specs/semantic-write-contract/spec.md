## ADDED Requirements

### Requirement: A Record Key Is Refused Before The Write Is Admitted

edit_record and edit_plan_item SHALL refuse a `record` or `plan_item` value shaped like a record key or another memory id, any UUID-form value, before the write is admitted or queued. The refusal SHALL say the value looks like one, not that it is this record's key, because the check reads the value's shape and no page. It SHALL name the row `id` and say that nothing was saved. It SHALL refuse no other string.

#### Scenario: The record key is refused at once while the store is busy
- **WHEN** a client calls edit_record with a row's record key while writes are being queued
- **THEN** the call is refused before queueing, the refusal says the value looks like a record key or another memory id and names the row `id`, and no save is queued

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
