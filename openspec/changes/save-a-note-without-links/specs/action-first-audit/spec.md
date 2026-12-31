## MODIFIED Requirements

### Requirement: Default Audit Output Is Action-First

Audit product commands SHALL default to an action-first projection. Current non-grandfathered blockers MUST be ordered first, malformed and unregistered semantic work next, other current findings after that. `RELATION_DISPOSITION_MISSING` findings SHALL be represented as one group of backlog information, for grandfathered pages and for pages saved later alike.

#### Scenario: Current blockers coexist with legacy backlog
- **WHEN** an audit observes a small number of current blockers and hundreds of missing-disposition findings, grandfathered or not
- **THEN** every current blocker appears before the grouped backlog
- **AND** the backlog reports observed count, omissions, completion state, and deterministic representative samples

#### Scenario: Grandfathered missing disposition does not block current work
- **WHEN** a missing-disposition finding is marked grandfathered and is not a current mutation precondition
- **THEN** its audit presentation severity is info/backlog
- **AND** current semantic write enforcement is unchanged
