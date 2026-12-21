## ADDED Requirements

### Requirement: A revise clears blanks of a removed optional field

A store-mode revise that removes an optional field SHALL first clear that field from each current item that holds it as `null` or an empty string, the values the `exists` predicate treats as absent. It SHALL clear them through the collection's ordinary batched writes, each batch its own commit. This SHALL hold for Records and Planning revises and for manifest edits applied through edit-back.

#### Scenario: A removed optional field held only as blanks leaves the items
- **WHEN** a store-mode revise removes an optional field that some current items hold as an empty string or `null` and no item holds with a value
- **THEN** the revise commits, those items read back without the field and with their other values unchanged, and each cleared item has a new audited version

#### Scenario: Planning and edit-back clear blanks too
- **WHEN** a Planning revise, or a manifest edit applied through edit-back, removes an optional field that current items hold only as blanks
- **THEN** the change commits, the items lose the field, and the collection's history and queries stay readable

#### Scenario: A blank added during the clearing is cleared with the revise
- **WHEN** a write adds a blank of the removed field after the clearing batches and before the revise
- **THEN** the revise clears it in its own mutation and commits

### Requirement: Validate and the revise result report the cleared items

Validation of a proposed manifest SHALL report how many items would be cleared of a removed field's blanks. The revise result SHALL report how many items were cleared, beside its unchanged receipt. A replay of the revise SHALL report none.

#### Scenario: Validation agrees with the revise
- **WHEN** a caller validates a proposed manifest that removes an optional field held only as blanks
- **THEN** validation accepts it and reports the count of items that the revise then clears

### Requirement: A store-mode revise refusal on a removed field names the remedy

A store-mode revise that removes a field SHALL refuse with `SCHEMA_UNKNOWN_FIELD` before any write when an item holds a value in it, or when the field is required and an item holds a blank. It SHALL name the field, how many items hold it, at most ten of their item keys, the `exists` query that lists them and the call that clears them for that collection. For a required field it SHALL say to make the field optional with a revise first.

#### Scenario: A removed field that still holds a value names the remedy
- **WHEN** a store-mode Records revise removes a field that one current item holds with a non-empty value
- **THEN** the revise refuses before any write, names the field, the item's key, the `exists` query and a `bulk_upsert` of the item without the field

#### Scenario: A required field with blanks asks for the optional step
- **WHEN** a store-mode revise removes a required field that an item holds as `null`
- **THEN** the revise refuses before any write and says to make the field optional with a revise first

### Requirement: File-mode revise keeps its unknown-field refusal

A file-mode revise that removes a field any current item holds, blank or not, SHALL refuse with `SCHEMA_UNKNOWN_FIELD` and the reason that the item uses fields outside the schema.

#### Scenario: File mode refuses a removed blank field
- **WHEN** a file-mode revise removes a field that a current item holds as an empty string
- **THEN** the revise refuses with `SCHEMA_UNKNOWN_FIELD` and changes nothing
