## ADDED Requirements

### Requirement: The engine selects passages within one permitted snapshot

The optional small index SHALL stay off by default. It SHALL count, sample and rank only current passages permitted by the reader's access and filters. It SHALL identify any cut and score finalists from full vectors in the same snapshot. An unproved answer MUST go to Python with a reason.

#### Scenario: Only a narrow subject qualifies

- **WHEN** closer passages fall outside the reader's scope
- **THEN** they consume no places and contribute no names or counts

#### Scenario: A save overlaps a search

- **WHEN** a page changes between selection and scoring
- **THEN** the engine uses one snapshot or refuses the whole search
- **AND** the next current search cannot reuse the old page

#### Scenario: A vector is missing or malformed

- **WHEN** the engine cannot validate a required row
- **THEN** it refuses without scoring that row or returning partial results

#### Scenario: The shortlist omits a possible winner

- **WHEN** the engine has scored only a subset of eligible rows
- **THEN** it marks the result incomplete and cannot serve it as a complete answer

#### Scenario: Only the page stamp changes

- **WHEN** a page becomes owed without a new vector generation
- **THEN** the next request excludes that page before selection
