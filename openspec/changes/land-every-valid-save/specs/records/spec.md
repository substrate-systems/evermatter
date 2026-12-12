## ADDED Requirements

### Requirement: A missing required value is refused with what the field takes

A `record_memory` append or update of one row that leaves a required field without a value, omitted or `null`, SHALL be refused `SCHEMA_REQUIRED_FIELD`. The refusal SHALL name the field's path and type, its declared allowed values within a listing budget, then counted, and its declared description while the reason stays within 512 bytes. It SHALL tell the agent to ask the person. The writer SHALL NOT fill in a default, a guess or another row's value. Imports and bulk reports keep their shape.

#### Scenario: A missing choice names the choices

- **WHEN** a collection declares the required field `status` of type `string` with the allowed values `open` and `closed` and the description "Whether the job is still open"
- **AND** an agent appends a row without `status`
- **THEN** the call returns `SCHEMA_REQUIRED_FIELD`, which names `status`, `string`, `open`, `closed` and "Whether the job is still open"
- **AND** its remediation tells the agent to ask the person for the value
- **AND** no row is written

#### Scenario: A missing free value names its type

- **WHEN** a collection declares the required field `amount` of type `number` with no allowed values and no description
- **AND** an agent appends a row without `amount`
- **THEN** the call returns `SCHEMA_REQUIRED_FIELD`, which names `amount` and `number`
- **AND** it names no allowed values and no default

#### Scenario: A long description stays in the declaration

- **WHEN** a required field's description would carry the refusal's reason past 512 bytes
- **AND** an agent appends a row without that field
- **THEN** the call returns `SCHEMA_REQUIRED_FIELD`, which names the field, its type and its allowed values and leaves the description out

#### Scenario: The busy check and the commit agree where the snapshot checks run

- **WHEN** the snapshot checks run, as they do on a personal install
- **AND** an append without a required value to a collection that the store serves meets the busy intake's declared check
- **THEN** the call returns the refusal with the same code, text and remediation as the commit's refusal of the same append
- **AND** the intake queues nothing for it

#### Scenario: An import keeps its rejection report

- **WHEN** an import holds a row without a required value
- **THEN** the import's rejection report keeps its current shape for that row
