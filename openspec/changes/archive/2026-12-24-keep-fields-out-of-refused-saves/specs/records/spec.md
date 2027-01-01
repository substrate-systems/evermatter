## MODIFIED Requirements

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
- **WHEN** the fields that `new_fields` names commit in a file-backed collection and the row's own write then refuses the row
- **THEN** the save ends refused with that write's code and its input kept, directly and through the busy intake, and is not reported as saved

## ADDED Requirements

### Requirement: A refused save leaves no new field in a store collection
On a collection that the store serves, the fields that `new_fields` names and the row SHALL commit together, as one event for the fields and one for the row. Such a save that ends as refused SHALL leave the collection's manifest as it was, whatever refuses it. The window fields that a Planning write declares first SHALL keep their own commit.

#### Scenario: Only the row's commit refuses the row in the store
- **WHEN** a caller adds a row to a collection that the store serves, with `new_fields` naming `colour` and an `item_key` that names another row
- **THEN** the save ends refused `RECORD_ID_CONFLICT` with its input kept, directly and through the busy intake, no row is written, and `colour` is not declared

#### Scenario: A row lands with its field in the store
- **WHEN** a caller adds a row to a collection that the store serves, with `new_fields` naming `colour`, and nothing refuses it
- **THEN** one commit holds the event that declares `colour` and, after it, the event that adds the row

#### Scenario: Two saves add different fields at the same time
- **WHEN** two callers add rows to one collection that the store serves at the same time, one with `new_fields` naming `colour` and one naming `shape`
- **THEN** both rows land and the collection declares both fields
