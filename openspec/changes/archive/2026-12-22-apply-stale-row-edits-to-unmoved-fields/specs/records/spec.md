## MODIFIED Requirements

### Requirement: A row id resolves one row
`edit_record` and every action that takes a row id SHALL resolve the id to one row without rendering or returning the other rows of the collection.

- On a store collection of up to 100,000 rows, for a caller who reads every field, the id SHALL resolve with one key-and-version read, filtered by the caller's read decision on each matching row. This includes a caller to whom some rows are withheld. The guards SHALL be the row's item version and the collection snapshot that the caller's query returns.
- A derived collection, a collection above 100,000 rows, a caller limited to some fields, and a collection the store does not serve SHALL resolve the id through the collection's query, in pages that each fit the response cap.

A row withheld from the caller SHALL be reported exactly as an absent row. A stale id SHALL be refused with the row's current id, unless "A stale row edit applies when its fields did not move" applies it. The mutation receipt SHALL describe only the edited row.

#### Scenario: Editing one row of a 755-row collection
- **WHEN** a caller edits one field of a row in a 755-row store collection by the id a query returned
- **THEN** the edit commits, the receipt names that row only, and no response-size refusal occurs

#### Scenario: A withheld row is not revealed by its id
- **WHEN** a caller who cannot read a row submits that row's id
- **THEN** the refusal is identical to the refusal for an id that names no row

## ADDED Requirements

### Requirement: A stale row edit applies when its fields did not move
An update by a stale id of a store row SHALL apply to the row's current version when the store keeps the version that the id names, and no field that the update changes differs between the two versions. A given body SHALL count as such a field. A busy save SHALL queue such an update. Any other stale update SHALL be refused as before.

#### Scenario: A stale id whose row changed in other fields
- **WHEN** a caller edits the `title` of a row by an id that a later change to the row's `count` made stale
- **THEN** the edit applies to the current version

#### Scenario: A stale id whose row changed in the edited field
- **WHEN** a caller edits the `count` of a row by an id that a later change to the row's `count` made stale
- **THEN** the edit is refused `STALE_ITEM` with the row's current id, and nothing is written

### Requirement: An applied stale edit keeps the version its caller named
The receipt of an update that "A stale row edit applies when its fields did not move" applies SHALL carry `named_item_hash`, the version the id names, beside `before_item_hash`, the version the update was applied to. Row history SHALL show both. The reply SHALL carry `applied_to_current` with the stale id and the applied id.

#### Scenario: History of an applied stale edit
- **WHEN** an edit by a stale id applies to the row's current version
- **THEN** the row's history shows that revision with `named_item_hash` and `before_item_hash`, and they differ
