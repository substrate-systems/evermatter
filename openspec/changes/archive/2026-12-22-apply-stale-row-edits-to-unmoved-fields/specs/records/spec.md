## MODIFIED Requirements

### Requirement: A row id resolves one row
`edit_record` and every action that takes a row id SHALL resolve the id to one row without rendering or returning the other rows of the collection.

- On a store collection of up to 100,000 rows, for a caller who reads every field, the id SHALL resolve with one key-and-version read, filtered by the caller's read decision on each matching row. This includes a caller to whom some rows are withheld. The guards SHALL be the row's item version and the collection snapshot that the caller's query returns.
- A derived collection, a collection above 100,000 rows, a caller limited to some fields, and a collection the store does not serve SHALL resolve the id through the collection's query, in pages that each fit the response cap.

A row withheld from the caller SHALL be reported exactly as an absent row. A stale id SHALL be refused with the row's current id, unless "A stale row edit applies when nothing it writes moved" applies it. The mutation receipt SHALL describe only the edited row.

#### Scenario: Editing one row of a 755-row collection
- **WHEN** a caller edits one field of a row in a 755-row store collection by the id a query returned
- **THEN** the edit commits, the receipt names that row only, and no response-size refusal occurs

#### Scenario: A withheld row is not revealed by its id
- **WHEN** a caller who cannot read a row submits that row's id
- **THEN** the refusal is identical to the refusal for an id that names no row

## ADDED Requirements

### Requirement: A stale row edit applies when nothing it writes moved
An update by a stale id of a store row SHALL apply to the row's current version when the store keeps exactly one version that the id names, the row was not retracted since that version, and nothing that the edit writes moved since that version. Any other stale update SHALL be refused `STALE_ITEM` with the row's current id and, where the store can tell, the fields that moved. A refused update SHALL write nothing, and SHALL NOT declare a field that `new_fields` names.

#### Scenario: A stale id whose row changed in other fields
- **WHEN** a caller edits the `title` of a row by an id that a later change to the row's `count` made stale
- **THEN** the edit applies to the current version

#### Scenario: A stale id whose row changed in the edited field
- **WHEN** a caller edits the `count` of a row by an id that a later change to the row's `count` made stale
- **THEN** the edit is refused `STALE_ITEM` with the row's current id and `count` as the moved field, and nothing is written

#### Scenario: A row that was retracted and came back
- **WHEN** a caller edits a row by an id read before the row was retracted and added again
- **THEN** the edit is refused `STALE_ITEM`

### Requirement: A stale edit counts every value it writes and every later value as moved
What a stale edit writes SHALL include the changes of the held candidate that it resumes. A correction that names no field SHALL count as writing the fields of the write it corrects. A field SHALL count as moved when a later version recorded a value of it, whether as its current value, at a past effective time or as a correction. A body that the edit gives SHALL count as moved when it differs between the two versions.

#### Scenario: A held candidate holds a field that moved
- **WHEN** a held edit of `count` and `title` is resumed by a stale id with a new `title`, and a later change wrote `count`
- **THEN** the edit is refused `STALE_ITEM` and names `count`, and the later value of `count` stays

#### Scenario: A later change wrote the field at a past effective time
- **WHEN** a caller records a past value of `count` by a stale id, and a later change recorded another past value of `count`
- **THEN** the edit is refused `STALE_ITEM`, though the current value of `count` is the same in both versions

### Requirement: A stale edit counts a removed field as written and as moved
A field that a stale edit removes SHALL count as a field that it writes, also when the held candidate that it resumes carries the removal. A field that a later version removed SHALL count as moved.

#### Scenario: A stale edit removes a field that moved
- **WHEN** a caller removes `count` from a row by an id that a later change to the row's `count` made stale
- **THEN** the edit is refused `STALE_ITEM` and names `count`, and the later value of `count` stays

#### Scenario: A later change removed the field that a stale edit sets
- **WHEN** a caller sets `count` by a stale id, and a later change removed `count` from the row
- **THEN** the edit is refused `STALE_ITEM` and names `count`, and the row still has no `count`

#### Scenario: A busy save only removes a field that moved
- **WHEN** the store is busy and a caller sends an update by a stale id that only removes a field that moved
- **THEN** the save is refused `STALE_ITEM` at the call and is not queued

### Requirement: A busy save checks a stale edit as the commit does
A busy save SHALL check an update by a stale id as it checks one by the current id. An update that the commit would refuse for its id or for a value SHALL be refused at the call, and an update that the commit would apply SHALL be queued. On a collection that the store serves, this SHALL hold for an update that adds fields with `new_fields`, checked under the fields it adds, unless it resumes a held candidate or declares references.

#### Scenario: A busy save by a stale id carries a value the commit refuses
- **WHEN** the store is busy and a caller sends an update by a stale id with an undeclared field or a value of the wrong type
- **THEN** the call is refused as the same update by the current id is, and nothing is queued

#### Scenario: A busy stale edit that adds a field carries a value the commit refuses
- **WHEN** the store is busy and a caller sends an update by a stale id that adds `colour` with `new_fields` and gives `title` a value of the wrong type
- **THEN** the call is refused as the commit refuses that value, nothing is queued, and `colour` is not declared

### Requirement: A save that adds fields ends as its row's save ends
A Records add or update with `new_fields` SHALL check its row, with the values its save writes and under the fields it adds, before it declares them. A row that its save refuses SHALL be refused with that save's code and message, with no field declared. A row that only its commit refuses SHALL end the save as that refusal, with its input kept, never as saved. The same SHALL hold for the window fields that a Planning add or update declares first.

#### Scenario: An add that adds a field carries a value of the wrong type
- **WHEN** a caller adds a row with `new_fields` naming `colour` and gives `count` a value of the wrong type
- **THEN** the add is refused as the same add without `colour` is, the input is kept, no row is written, and `colour` is not declared

#### Scenario: An add that adds a field gives it a measured value
- **WHEN** a caller adds a row with `new_fields` naming `mass` and gives it `{"value": 5, "unit": "g"}`
- **THEN** the row is saved with `mass` 5 in grams, directly and through the busy intake, as an add of a declared measured field is

#### Scenario: A resumed held candidate that adds a field still carries a refused value
- **WHEN** a caller resumes a held candidate whose `title` has the wrong type, with `new_fields` naming `colour`
- **THEN** the resume is refused as the held candidate was, and `colour` is not declared

#### Scenario: An edit that adds a field deletes another
- **WHEN** a caller edits a row with `new_fields` naming `colour` and `delete_fields` naming a field that the collection does not declare
- **THEN** the edit is refused as the same edit without `colour` is, and `colour` is not declared

#### Scenario: The row's commit refuses the row after its fields were declared
- **WHEN** the fields that `new_fields` names commit and the row's own commit then refuses the row
- **THEN** the save ends refused with that commit's code and its input kept, directly and through the busy intake, and is not reported as saved

### Requirement: An applied stale edit keeps the version its caller named
The receipt of an update that "A stale row edit applies when nothing it writes moved" applies SHALL carry `named_item_hash`, the version the id names, beside `before_item_hash`, the version the update was applied to. Row history SHALL show both. The reply SHALL carry `applied_to_current` with the stale id and the applied id. An update that adds fields with `new_fields` SHALL carry the same.

#### Scenario: History of an applied stale edit
- **WHEN** an edit by a stale id applies to the row's current version
- **THEN** the row's history shows that revision with `named_item_hash` and `before_item_hash`, and they differ
