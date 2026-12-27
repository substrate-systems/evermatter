## ADDED Requirements

### Requirement: A listing that the deadline cut says so

When the request deadline passed before each skill and collection was decided, `skills.state` SHALL be `behind`, with a note that time ran out and items may be missing. The block SHALL NOT be `unchanged` and its generation SHALL NOT be held. The note SHALL give no count, and a refusal that only the deadline caused SHALL NOT be kept for a later request.

#### Scenario: Time runs out in the middle of the listing

- **WHEN** the deadline passes after half of the collections were decided
- **THEN** the block lists those that were admitted, its state is `behind`, and its note says that items may be missing

#### Scenario: The next request has time

- **WHEN** the same caller recalls again and every item is decided in time
- **THEN** the block is complete and `ready`

#### Scenario: A caller who may not see every skill

- **WHEN** the deadline cuts the listing of a restricted caller
- **THEN** the note is the same whether or not a hidden skill exists
