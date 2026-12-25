## ADDED Requirements

### Requirement: A Records update can remove fields from an item

The Records update SHALL accept `delete_fields`, a list of declared field names, and SHALL remove those fields from the item with the ordinary update guards and history. It SHALL refuse a name that the schema does not declare, and an update that would leave a required field absent. When an update resumes a held candidate, a name in the call's own `delete_fields` or `changes` SHALL win over the same name in the candidate.

#### Scenario: An update removes an optional field
- **WHEN** a caller updates an item with `delete_fields` naming an optional field that the item holds as an empty string
- **THEN** the item reads back without the field, with its other values unchanged and a new audited version

#### Scenario: A resumed update removes a field that the held candidate sets

- **GIVEN** a refused update that is held and sets an optional field `note`
- **WHEN** an update resumes it with a correction and `delete_fields: ["note"]`
- **THEN** the item holds the correction and no `note`

#### Scenario: An update cannot remove a required field
- **WHEN** a caller updates an item with `delete_fields` naming a required field
- **THEN** the update refuses and the item is unchanged

### Requirement: A revise refused by a removed field names the remedy

A store-mode revise refused because a removed field is held by some current item SHALL keep `SCHEMA_UNKNOWN_FIELD` and SHALL name the field, how many items hold it, at most ten of their item keys, a Records `query` that lists them (the `is_missing` filter on a filterable field, else a select of the field) and the call that removes the field for that collection. For a required field it SHALL say to make the field optional with a revise first.

#### Scenario: The refusal leads to a revise that commits
- **WHEN** a store-mode Records revise removing an optional field is refused because two items hold it, and the caller removes it from the items that the named query lists with the named call
- **THEN** a revise of the same manifest, with fresh guards from validate, commits

#### Scenario: A field held only as blanks refuses with the remedy
- **WHEN** a store-mode Records revise removes an optional field that current items hold only as empty strings or `null`
- **THEN** the revise refuses before any write, changes nothing, and names the items and the `delete_fields` update

#### Scenario: A required field asks for the optional step
- **WHEN** a store-mode revise removes a required field that items hold
- **THEN** the refusal says to make the field optional with a revise first

#### Scenario: Edit-back holds the edit with the remedy
- **WHEN** a manifest edit applied through edit-back removes a field that a current item holds
- **THEN** the edit is held as a view correction whose reason names the remedy
