## ADDED Requirements

### Requirement: A Stand-In Rank Is Named As One
The explanation of a statement without a vector SHALL hold no vector lane entry. When its word rank stands in, hybrid mode SHALL report `vector_stand_in_rank` and `vector_stand_in_contribution` under `fusion`, as part of `rrf_sum`. Vector mode SHALL report `bm25` as participated, and each final sort tuple SHALL hold the merged place and the word place, as `final_ordering` names them. The profile SHALL report the vector lane with `coverage: incomplete`.

#### Scenario: The borrowed rank adds up in hybrid mode
- **WHEN** an explained hybrid search of a category puts a statement without a vector first by its words
- **THEN** its only lane entry is `bm25`, and `fusion` reports `vector_stand_in_rank` 1
- **AND** its word contribution and `vector_stand_in_contribution` add up to `rrf_sum` within the documented rounding

#### Scenario: The merged places explain the order in vector mode
- **WHEN** the same search runs in vector mode, with two more statements that have vectors and no word match
- **THEN** the profile reports `bm25` as participated and the vector lane with `coverage: incomplete`
- **AND** the sort tuples put the statement without a vector before the statement on the same place
