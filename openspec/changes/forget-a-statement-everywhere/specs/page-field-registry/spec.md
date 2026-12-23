## MODIFIED Requirements

### Requirement: Only the shipped pack grants a pointer role

The pointer set defines what may change on an append-only page, so widening it is a contract change that ships through review. The shipped pack SHALL be the only source of a `role`.
- A vault overlay or a `schema_memory` save MAY retire a shipped entry by setting its status to deprecated. It SHALL NOT add an entry or change any other value of one.
- No source SHALL declare a key that the write protocol maintains.
- An entry MAY name a `writer`, a closed attribute whose values are `reclassify`, `custody`, `closure` and `classify`. Such a field changes on an append-only page only through that operation, or loses marked words through statement removal, as the `statement-removal` capability defines it.

#### Scenario: Refusal codes

- **WHEN** an overlay row adds an entry, changes a fixed value, or declares `exomem_id`, `moved_from`, `reclassified_from`, `type` or `updated`
- **THEN** it refuses with `PAGE_FIELD_SHIPPED_ONLY`, `PACK_ENTRY_FIXED` or `PAGE_FIELD_PROTOCOL_OWNED`
- **AND** a malformed overlay leaves every shipped entry in force and reports a finding

#### Scenario: An agent widens the pointer set

- **WHEN** an agent proposes and saves a `page-fields` entry that declares `url` with `role: pointer`, then patches a Source's `url`
- **THEN** the save refuses with `PAGE_FIELD_SHIPPED_ONLY` and the Source is unchanged

#### Scenario: An overlay retires a shipped pointer

- **WHEN** the overlay sets the shipped `project` entry's status to deprecated
- **THEN** `project` is no longer a pointer field, and a pointer write that changes it refuses with `APPEND_ONLY`

#### Scenario: An overlay names a protocol key

- **WHEN** the overlay declares `exomem_id` with `role: pointer`
- **THEN** the registry reports a finding, and every shipped entry stays in force

#### Scenario: Only classify writes a Source's sensitivity

- **WHEN** a curation edit step patches `sensitivity` on a Source
- **THEN** it refuses and names the classify operation, and the Source is unchanged
