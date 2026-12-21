## ADDED Requirements

### Requirement: A revise drops removed fields that items hold only as blanks

A store-mode revise that removes a field SHALL drop that field from each current item that holds it only as `null`, an empty string, an empty list or an empty object. This SHALL hold for Records and Planning collections and for manifest edits applied through edit-back, and validation SHALL report the same outcome. Dropping such a value is not schema coercion, and the item counts as valid under the guarded audited revision requirement.

#### Scenario: A removed field held only as blanks leaves the items
- **WHEN** a store-mode revise removes a field that some current items hold as an empty string or `null` and no item holds with another value
- **THEN** the revise commits, those items read back without the field and with their other values unchanged, and the result reports how many items lost the field

#### Scenario: Validation agrees with the revise
- **WHEN** a caller validates that proposed manifest before the revise
- **THEN** validation accepts it and reports the same count of items that would lose the field

#### Scenario: Planning and edit-back drop blanks too
- **WHEN** a Planning revise, or a manifest edit applied through edit-back, removes a field that current items hold only as blanks
- **THEN** the change commits, the items lose the field, and the collection's history and queries stay readable

### Requirement: Blank-field rewrites commit with the revise and stay bounded

The store SHALL write each item that loses a blank field as a new item version through the route's single-item transition, carrying the revise's rationale, in the revise's mutation and before its transition. A revise SHALL rewrite at most the store's revise rewrite limit of items. The caller's container guard SHALL be checked before the rewrites, and the revise receipt's `before_container_hash` SHALL be the container hash after them.

#### Scenario: Rewritten items keep an audited history
- **WHEN** a revise drops a blank field from several items
- **THEN** each of those items has a new version with the revise's rationale, and the audit chain verifies

#### Scenario: The rewrite and the revise fail together
- **WHEN** a revise that rewrites blank items fails after the rewrites and before it commits
- **THEN** no item version, no transition and no manifest change remains

#### Scenario: Too many blank items refuse
- **WHEN** a revise would rewrite more items than the store's revise rewrite limit
- **THEN** it refuses before any write with the remedy that names the items

### Requirement: A store-mode revise refusal on a removed field names the remedy

A store-mode revise refused because a removed field holds a value, or because its blanks exceed the rewrite limit, SHALL refuse with `SCHEMA_UNKNOWN_FIELD` before any write. It SHALL name the field, how many items hold it, at most ten of their item keys, the `exists` query that lists all of them and the call that clears them for that collection. For a required field it SHALL say to make the field optional with a revise first.

#### Scenario: A removed field that still holds a value names the remedy
- **WHEN** a store-mode Records revise removes a field that one current item holds with a non-empty value
- **THEN** the revise refuses before any write, names the field, the item's key, the `exists` query and a `bulk_upsert` of the item without the field

### Requirement: File-mode revise keeps its unknown-field refusal

A file-mode revise that removes a field any current item holds, empty or not, SHALL refuse with `SCHEMA_UNKNOWN_FIELD` and the reason that the item uses fields outside the schema.

#### Scenario: File mode refuses a removed blank field
- **WHEN** a file-mode revise removes a field that a current item holds as an empty string
- **THEN** the revise refuses with `SCHEMA_UNKNOWN_FIELD` and changes nothing
