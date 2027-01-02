## ADDED Requirements

### Requirement: An aggregate written as an object is read when it means one form

In `query_records` and `query_plan_items`, an `options.aggregate` object with one group column and only a count SHALL be read as `group:<column>`. An object with one function, one column and no group SHALL be read as `<func>:<column>`, and an object that only counts as `count`. Every other object SHALL be refused with `BAD_AGGREGATE`. An unknown part SHALL be refused by name and never dropped.

The tool text SHALL name these three forms.

#### Scenario: Count the rows per value

- **WHEN** a query of a collection sends `{"group_by": ["status"], "op": "count"}` as its aggregate
- **THEN** the reply is the same as for `group:status`

#### Scenario: An unknown part

- **WHEN** the object also holds `having`
- **THEN** the query is refused, the reply names `having`, and no total is given

#### Scenario: A withheld column

- **WHEN** the object groups by a column that the caller may not see
- **THEN** the refusal is the same as for a column that does not exist

### Requirement: A refused aggregate holds the query that answers it

When the typed query of `query_records` can answer a refused aggregate object, the refusal SHALL hold the complete call to send, with the caller's collection, columns, filters and dates. For a query of plan items it SHALL also keep the lifecycle that the query reads. The refusal SHALL say that a collection that is kept in files does not answer that query. When no query can answer it, the refusal SHALL say so.

#### Scenario: Two group columns

- **WHEN** a query with a filter sends `{"group_by": ["kind", "status"], "op": "count"}` for a collection in the store
- **THEN** the refusal holds a call that returns one row per pair of values, counted over the same filtered rows

#### Scenario: The latest value per group

- **WHEN** the object asks for `latest` of a column per group
- **THEN** the refusal says that no query gives it

### Requirement: A refused search scope names the field that does the work

The text of `options.scope` in `search_memory` SHALL name its three values. Another value SHALL be refused. When a field of `search_memory` takes what the value names, the refusal SHALL name that field with the value to send, and any part of the named folder that the value does not cover. Otherwise it SHALL say that no field takes a folder and name the fields that narrow a search. A search SHALL NOT run with a scope that the caller did not ask for.

#### Scenario: A folder of one page type

- **WHEN** a search sends the scope `Knowledge Base/Entities`
- **THEN** it is refused and the reply holds `"types": ["entity"]`

#### Scenario: A folder inside that one

- **WHEN** a search sends the scope `Entities/People/Harbour Crew`
- **THEN** the refusal holds the fields for people, and says that no field takes `Harbour Crew`

#### Scenario: A kind of content

- **WHEN** a search sends the scope `observations`
- **THEN** it is refused and the reply holds the option that searches observations

### Requirement: create_note says which fields each type needs

The text of `type` in `create_note` SHALL name each shipped type that needs more than the common fields, with those fields. The text SHALL be made from the note type registry. `read_instructions` on `create_note` SHALL also name the needs of the types that the vault adds. A save without such a field SHALL still be refused, and Evermatter SHALL NOT fill in a date.

#### Scenario: An experiment

- **WHEN** an agent reads the tool list
- **THEN** the text of `type` names `fields.domain`, `fields.started` and `fields.duration` for an experiment

#### Scenario: A type of the vault

- **WHEN** a vault adds a type under `experiment`, and an agent reads the instructions of `create_note`
- **THEN** they name the same fields for that type
