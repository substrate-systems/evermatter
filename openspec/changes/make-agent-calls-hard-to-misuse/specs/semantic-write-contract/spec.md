## ADDED Requirements

### Requirement: An Unusable Row Id Is Refused Before Queueing

edit_record and edit_plan_item SHALL refuse a `record` or `item` value shaped like a record key, and a value shaped like no row id, before the write is queued or applied. The refusal SHALL say that the call takes the row `id` from a write reply or a query row, and SHALL state that nothing was saved. The check SHALL read no page, so an edit of a row that an earlier queued save will create is not refused by it.

#### Scenario: The record key is refused at once while the store is busy
- **WHEN** a client calls edit_record with a row's record key while writes are being queued
- **THEN** the call is refused before queueing, the refusal names the row `id`, and no save is queued

### Requirement: A Row Write Returns The Id The Next Edit Takes

A committed add_record, edit_record, add_plan_item or edit_plan_item reply SHALL carry the row's short id at its committed version, under the name a query row would use. An edit by that id SHALL pass the stale-edit check while the row is unchanged.

#### Scenario: Edit the row just added
- **WHEN** a client adds a record and then edits it by the `id` from the add reply
- **THEN** the edit commits without a query in between

#### Scenario: A stale id from an older reply
- **WHEN** a client edits a row by an `id` from a reply that a later edit superseded
- **THEN** the edit is refused as stale with the row's current id
