## ADDED Requirements

### Requirement: A kind-changing move records its prior fields

The lineage entry of a move with `fields` SHALL record, beside the old path, each key the move set with its prior value and each key it removed with its prior value.
A move back that sets those prior values and removes the keys the move added SHALL restore the page's kind, fields and path.

#### Scenario: A move back restores the page
- **WHEN** a profile note moved to the people folder as a person is moved back with the prior values its lineage entry records, and `entity_type` set to null
- **THEN** the page is again a profile note at its prior path with its identity, and links follow it
