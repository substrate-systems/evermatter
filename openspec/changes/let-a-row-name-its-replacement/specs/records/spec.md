## ADDED Requirements

### Requirement: A retraction can name the row that replaces the removed one
`records.retract` SHALL accept `replaced_by`, the id of a current row of the same collection other than the removed row. It SHALL refuse any other value before it writes, and SHALL name what is wrong with it. The replacement SHALL be part of the retraction's audited effect, and row history SHALL report it.

#### Scenario: One concert saved twice
- **WHEN** an agent retracts the row saved from a concert ticket with `replaced_by` naming the row saved from the programme
- **THEN** the first row leaves current state, and its history names the second row as its replacement

#### Scenario: The replacement is itself removed
- **WHEN** `replaced_by` names a retracted row, a row of another collection or the removed row itself
- **THEN** the call is refused and both rows stay as they were

#### Scenario: A retraction without a replacement
- **WHEN** a row is retracted without `replaced_by`
- **THEN** its audited effect is the same as before this change, and existing history verifies unchanged

### Requirement: A removal says what only the removed row held
The reply of a retraction with `replaced_by` SHALL name each field that holds a value in the removed row and none in the replacing row. It SHALL give the count of current rows that link to the removed row, and name up to ten that the caller can read. It SHALL rewrite no link and no value.

#### Scenario: Only the removed row held the seat
- **WHEN** the removed row holds `seat` and the replacing row does not
- **THEN** the reply names `seat`, and the replacing row is unchanged

### Requirement: A move records the row that replaces the old one
A restructure that takes a row out under one key and stores it under another SHALL record the new row as the replacement of the old one. An undo that brings the old row back SHALL end the replacement.

#### Scenario: A list gains a date in its key
- **WHEN** a rekey moves a row from the key `espresso machine` to the key `espresso machine` and `2026-03-04`
- **THEN** a call by the row's old id is answered with the id of the moved row

### Requirement: The id of a replaced row leads to its replacement
A read, edit or history call by the id of a replaced row SHALL be refused `RECORD_NOT_FOUND` with `replaced_by`, the id of the current row at the end of at most 16 replacements. A caller who cannot read the whole collection of each row on that way SHALL get the refusal without it, and so SHALL a call whose replacements loop or end in a removed row. No call SHALL be redirected without the caller naming the new id.

#### Scenario: An old id from an earlier conversation
- **WHEN** an agent edits a row by the id of a removed duplicate
- **THEN** nothing is written, and the refusal carries the id of the row that replaced it

#### Scenario: A caller with a restricted view
- **WHEN** a caller who cannot read the whole collection sends the id of a replaced row
- **THEN** the refusal is the one that an unknown id gets

### Requirement: A replaced row that is saved again comes back and says so
A save with the natural key of a replaced row SHALL bring the row back into current state, as for any retracted row. Its reply SHALL name the row that had replaced it.

#### Scenario: The same ticket is imported twice
- **WHEN** a row that a duplicate's removal took out is saved again
- **THEN** the save succeeds, and the reply names the row that had replaced it
