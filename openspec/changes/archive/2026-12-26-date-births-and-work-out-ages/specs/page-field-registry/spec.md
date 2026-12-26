## ADDED Requirements

### Requirement: Life date fields are registry data
The shipped pack SHALL declare the fields that hold a birth or a death with the role `life-date` and a closed `bound`, `start` or `end`. Code SHALL find them by role and bound, never by name. A vault overlay SHALL NOT grant the role.

#### Scenario: An overlay tries to grant the role
- **WHEN** a vault overlay declares a field with the role `life-date`
- **THEN** the entry is refused, as for every other role
