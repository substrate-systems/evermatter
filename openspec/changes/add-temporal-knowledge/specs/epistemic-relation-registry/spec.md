## ADDED Requirements

### Requirement: A relation pair records alternatives

The core registry SHALL declare `considers` and `considered_by` as directed inverses. Readers SHALL use registry behaviours for direction and role. An edge SHALL establish only that the decision or deliberation considered the alternative.

#### Scenario: Both directions identify the same option

- **WHEN** a decision considers an option or that option names the decision with the inverse relation
- **THEN** the trajectory identifies the option in either direction
- **AND** the relation alone supplies no acceptance or rejection
