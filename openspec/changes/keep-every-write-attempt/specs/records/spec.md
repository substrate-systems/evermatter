## ADDED Requirements

### Requirement: An exact scalar mismatch is repaired, not refused

A Records or Planning append or update SHALL convert a value whose JSON type differs from the field's declared type when converting it back gives exactly the supplied value. The allowed conversions SHALL be a non-boolean integer to a string, canonical integer text to an integer, an integral number up to 2^53 to an integer, JSON-number text to a number, and a scalar to a one-item array. The reply SHALL report each conversion as `coerced` with the field, the supplied value and the stored value.

#### Scenario: An integer for a string field is stored as text

- **WHEN** the owner appends an item with the integer 42 for a field declared `string`
- **THEN** the item commits with the value "42"
- **AND** the reply reports `coerced` with the field, 42 and "42"

#### Scenario: Canonical integer text for an integer field is stored as a number

- **WHEN** an update sends "42" for a field declared `integer`
- **THEN** the item commits with 42 and the reply reports the conversion

#### Scenario: A single value for an array field becomes a one-item array

- **WHEN** an append sends "red" for a field declared `array` of strings
- **THEN** the item commits with ["red"] and the reply reports the conversion

#### Scenario: A Planning item is repaired the same way

- **WHEN** an `add_plan_item` call sends the integer 3 for a string field of the plan's collection
- **THEN** the item commits with "3" and the reply reports the conversion

### Requirement: A Planning motivation is not converted

A Planning append or update SHALL NOT convert a `motivation` that the collection declares as an array. A value that is not a list SHALL stay refused before schema type-checking.

#### Scenario: A single motivation reference is refused

- **WHEN** an `add_plan_item` call sends one `exomem://memory/<uuid>` reference as `motivation`, not a list
- **THEN** the call is refused because motivation must be a list
- **AND** nothing is converted

### Requirement: Only a write's own fields are repaired

The conversion SHALL apply only to the fields that an append or update writes. Enum values SHALL NOT be case-folded, and every other mismatch SHALL stay refused. Revalidation of stored values, a manifest revision included, SHALL NOT convert.

#### Scenario: A conversion that is not exact is refused

- **WHEN** an append sends "042" or 3.5 for a field declared `integer`
- **THEN** the call is refused with the field's type error
- **AND** nothing is converted

#### Scenario: A boolean for a string field is refused

- **WHEN** an append sends true for a field declared `string`
- **THEN** the call is refused with the field's type error

#### Scenario: An enum value keeps its case

- **WHEN** an append sends "Open" for an enum field that declares "open"
- **THEN** the call is refused as an undeclared value

#### Scenario: A manifest revision does not repair stored values

- **WHEN** a revision changes a field from `integer` to `string`
- **AND** stored items hold integers in that field
- **THEN** revalidation converts none of the stored values

### Requirement: A record reference sent as JSON object text with its version binds as the versioned row id

`edit_record.record` SHALL stay a string. A `record` string that names no row and is JSON text of an object with exactly the Records profile's item id key and the `item_version` key SHALL bind as the versioned row id that the two name, under its strict guard. Text with the id key alone SHALL be read as that record id. JSON text with any other key, and a non-string `record`, SHALL be refused with `INVALID_ARGUMENT`, name the versioned row id as the accepted form and be kept.

#### Scenario: An edit sent as JSON text with its version applies inside the answer budget

- **WHEN** an `edit_record` whose `record` is the text `{"record_id": ..., "item_version": ...}` meets a store hold that ends inside W
- **AND** no other save changed the row before the store takes the edit
- **THEN** the edit commits on that version of the row, and the call answers applied
- **AND** it is not refused with `ITEM_NOT_FOUND`

#### Scenario: JSON text with a stated version keeps the strict guard

- **WHEN** the agent sends `edit_record` with `record` set to the text `{"record_id": ..., "item_version": ...}`
- **AND** another save changed the row after that version
- **THEN** the call is refused with `STALE_ITEM` and the row's current id, and the save is kept

#### Scenario: JSON text without a version is read as its record id

- **WHEN** the agent sends `edit_record` with `record` set to the text `{"record_id": "<a row's record id>"}`
- **THEN** the call gets the same reply as an `edit_record` whose `record` is that record id

#### Scenario: JSON text with another key is refused with the accepted form

- **WHEN** the agent sends `edit_record` with `record` set to the text `{"record_id": ..., "collection": ...}`
- **THEN** the call is refused with `INVALID_ARGUMENT`, and the binder does not guess a row from the known key
- **AND** the refusal names a versioned row id as the accepted form
- **AND** the save is kept

#### Scenario: An object at the wire is refused with the accepted form

- **WHEN** the agent sends `edit_record` with `record` set to an object instead of a string
- **THEN** the call is refused at once with `INVALID_ARGUMENT`
- **AND** the refusal names a versioned row id as the accepted form
- **AND** the save is kept
