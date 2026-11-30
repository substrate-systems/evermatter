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

### Requirement: An edit names its row by row id, record id or natural key

`edit_record.record` SHALL take a versioned row id, a record id or a single-field natural key value, tried in that order, and SHALL resolve each to one row as a row id resolves. A versioned row id SHALL keep its strict guard: a stale one is refused with `STALE_ITEM` and the current id. A record id or a natural key value SHALL bind the row's current version. A natural key value that two rows share SHALL be refused, naming both ids.

#### Scenario: An edit by record id binds the current version

- **WHEN** another save changed a row after the agent read it
- **AND** the agent sends `edit_record` naming the row by its record id
- **THEN** the edit commits on the current version of the row
- **AND** the call is not refused with `ITEM_ID_IS_KEY`

#### Scenario: An edit by natural key finds its row

- **WHEN** a collection declares a single-field natural key
- **AND** the agent sends `edit_record` naming a row by that key's value
- **THEN** the edit commits on that row

#### Scenario: A stale versioned id keeps its guard

- **WHEN** the agent sends `edit_record` with a versioned row id after another save changed the row
- **THEN** the call is refused with `STALE_ITEM` and the row's current id

#### Scenario: Natural key twins are refused

- **WHEN** two rows hold the same natural key value
- **AND** the agent sends `edit_record` naming that value
- **THEN** the call is refused, and the refusal names both rows' ids

#### Scenario: A record id wins over a natural key value

- **WHEN** a string is one row's record id and another row's natural key value
- **THEN** `edit_record` with that string edits the row whose record id it is

### Requirement: A record reference sent as JSON object text binds as its record id

`edit_record.record` SHALL stay a string. A `record` string that names no row in the three forms and is JSON text of an object with the Records profile's item id key and an optional `item_version` key SHALL be read as that object. Without a version it SHALL bind as the record id does; with one, it SHALL keep the versioned row id's strict guard. JSON text with any other key, and a non-string `record`, SHALL be refused with `INVALID_ARGUMENT`, name the three accepted forms and be kept.

#### Scenario: JSON text without a version binds the current row

- **WHEN** another save changed a row after the agent read it
- **AND** the agent sends `edit_record` with `record` set to the text `{"record_id": "<the row's record id>"}`
- **THEN** the edit commits on the current version of the row

#### Scenario: JSON text with a stated version keeps the strict guard

- **WHEN** the agent sends `edit_record` with `record` set to the text `{"record_id": ..., "item_version": ...}`
- **AND** another save changed the row after that version
- **THEN** the call is refused with `STALE_ITEM` and the row's current id, and the save is kept

#### Scenario: A real id wins over the JSON reading

- **WHEN** a `record` string names a row as a versioned row id, record id or natural key value
- **THEN** the edit binds that row, and the string is not read as JSON

#### Scenario: JSON text with another key is refused with the accepted forms

- **WHEN** the agent sends `edit_record` with `record` set to the text `{"record_id": ..., "collection": ...}`
- **THEN** the call is refused with `INVALID_ARGUMENT`, and the binder does not guess a row from the known key
- **AND** the refusal names a versioned row id, a record id and a natural key value as the accepted forms
- **AND** the save is kept

#### Scenario: An object at the wire is refused with the accepted forms

- **WHEN** the agent sends `edit_record` with `record` set to an object instead of a string
- **THEN** the call is refused at once with `INVALID_ARGUMENT`
- **AND** the refusal names a versioned row id, a record id and a natural key value as the accepted forms
- **AND** the save is kept

### Requirement: Edits bound by a stable identity land field by field

An edit that names its row by record id or natural key SHALL carry no item-version or container-hash guard. The writer SHALL bind the row's current version inside its own commit, under the vault mutation boundary, and apply the sent fields to it, with no retry loop. Fields that the edit does not send SHALL keep their stored values. Two edits of one field SHALL land in commit order, and the later SHALL win. A list or body field sent whole SHALL replace the stored one.

#### Scenario: Two edits of different fields both land

- **WHEN** two agents edit the same row by its record id at the same time, one changing `status` and one changing `owner`
- **THEN** the row holds both new values

#### Scenario: The later edit of one field wins

- **WHEN** two agents edit the same field of a row by its record id at the same time
- **THEN** the row holds the value of the edit that committed last

#### Scenario: A queued edit by record id applies after the wait

- **WHEN** an `edit_record` that names its row by record id queued behind a store hold
- **AND** another save changed the row before the replay
- **THEN** the replay applies the edit's fields to the current row
- **AND** it is not refused with `ITEM_ID_IS_KEY` or `STALE_ITEM`

#### Scenario: A queued edit that names its row by JSON text applies after the wait

- **WHEN** an `edit_record` whose `record` is the text `{"record_id": ...}` queued behind a store hold
- **AND** another save changed the row before the replay
- **THEN** the replay applies the edit's fields to the current row
- **AND** it is not refused with `ITEM_NOT_FOUND`

#### Scenario: A whole list replaces the stored list

- **WHEN** an edit by record id sends a list field
- **THEN** the row holds exactly the sent list

### Requirement: A guard-free Records update binds on every surface that reaches the leaf

`record_memory` update SHALL honor every exact `expected_container_hash` and `expected_item_version` guard that the caller sends, a versioned row id included. An update that names its row by `item_key` with no guards SHALL bind the current row inside the commit, as an edit by record id does. That leaf path SHALL be open on every surface that reaches it: MCP, REST and the CLI. The leaf is the one place the rule lives.

#### Scenario: A guard-free update by item key lands through REST

- **WHEN** a REST caller sends a `record_memory` update with an `item_key` and no guards
- **AND** another save changed the row after the caller read it
- **THEN** the update binds the current row inside the commit and applies its changes to it

#### Scenario: A sent guard stays exact

- **WHEN** a caller sends a `record_memory` update with an `item_key` and a stale `expected_item_version`
- **THEN** the update is refused as stale and the row is unchanged

#### Scenario: An outside edit during the write refuses the save and keeps it

- **WHEN** the writer of a guard-free update has read a file-backed row inside its commit
- **AND** an edit from outside Evermatter changes that file before the writer replaces it
- **THEN** the writer's own file check refuses the update uncommitted
- **AND** the outside edit is unchanged, and the refused update is kept

### Requirement: Record replies carry the record id and the row id

The replies of `add_record` and `edit_record` SHALL carry `record_id` and `id`, the row's versioned id after the write, so an agent can name the row in a later edit without a query.

#### Scenario: An added record can be edited by the id its reply gave

- **WHEN** the agent adds a record and then edits it by the `record_id` that the add's reply carried
- **THEN** the edit commits on that row
