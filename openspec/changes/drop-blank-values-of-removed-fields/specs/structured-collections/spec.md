## ADDED Requirements

### Requirement: A revise drops removed fields that items hold only as blanks

A store-mode Records revise that removes a field SHALL drop that field from each current item that holds it only as `null`, an empty string, an empty list or an empty object. Dropping such a value is not schema coercion, and the item counts as valid under the guarded audited revision requirement. A removed field that holds any other value in some item SHALL still refuse the revise.

#### Scenario: A removed field held only as blanks leaves the items
- **WHEN** a store-mode Records revise removes a field that some current items hold as an empty string or `null` and no item holds with another value
- **THEN** the revise commits, and those items read back without the field and with their other values unchanged

### Requirement: Blank-field rewrites commit with the revise

The store SHALL write each item that loses a blank field as a new item version, in `bulk_upsert` transitions of at most 500 items that carry the revise's rationale. They SHALL commit before the revise transition in the same atomic mutation. The caller's container guard SHALL be checked before the rewrites, and the revise event's `before_container_hash` SHALL be the container hash after them. The revise event stays one content-free lifecycle event.

#### Scenario: Rewritten items keep an audited history
- **WHEN** a revise drops a blank field from 501 items
- **THEN** each of those items has a new version from a `bulk_upsert` transition with the revise's rationale, no transition holds more than 500 items, and the audit chain verifies

#### Scenario: The rewrite and the revise fail together
- **WHEN** a revise that rewrites blank items fails after the rewrites and before it commits
- **THEN** no item version, no `bulk_upsert` transition and no manifest change remains

### Requirement: A removed field with a value names the items that hold it

A revise refused because a removed field still holds a value SHALL refuse with `SCHEMA_UNKNOWN_FIELD` before any write. The refusal SHALL name the field, the number of items that hold a value in it and at most ten of their item keys. It SHALL tell the caller to empty that field in those items or delete them, then revise again.

#### Scenario: A removed field that still holds a value names the items
- **WHEN** a store-mode Records revise removes a field that one current item holds with a non-empty value
- **THEN** the revise refuses before any write, and the refusal names the field, one item and that item's key, with the remedy

### Requirement: Planning, edit-back and file mode keep the refusal

Planning collections, manifest edits applied through edit-back and file-mode collections SHALL keep refusing a revise that removes a field any current item holds, empty or not.

#### Scenario: Planning and edit-back keep the refusal
- **WHEN** a revise of a Planning collection, or a manifest edit applied through edit-back, removes a field that a current item holds only as an empty value
- **THEN** the revise refuses as before, and the edit-back edit is held as a view correction
