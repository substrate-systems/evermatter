## MODIFIED Requirements

### Requirement: Coverage distinguishes complete, partial and blocked ledgers
Records inspection SHALL extend its coverage report with `unreflected` (the count and a bounded list of claimed observations not yet reflected in the collection, at most 20 references) and `pending` (observations still inside the grace window), and the inventory SHALL report the `unreflected` count per collection. A collection that declares `claims.match` SHALL read as complete when it holds no held candidates and no unreflected observations, partial when unreflected observations exist, and blocked when held candidates exist. Every count and reference SHALL pass the requesting audience's release filter for both the observation page and the manifest.

#### Scenario: Evidence without a record reads as partial
- **WHEN** an Evidence artifact that satisfies a collection's `match` was preserved and the grace window has passed with no record linking it
- **THEN** inspection reports one unreflected observation naming the artifact, inventory reports the count, and the collection reads as partial

#### Scenario: A linking record completes the ledger
- **WHEN** a record is appended to that collection with a `sources` link to the artifact
- **THEN** the unreflected count returns to zero without any dismissal and the collection reads as complete

#### Scenario: Pending is visible on request only
- **WHEN** the observation is younger than the grace window
- **THEN** inspection lists it under `pending`, and no carrier or attention listing serves it yet

#### Scenario: A withheld page is invisible
- **WHEN** the observation page is withheld from the requesting audience
- **THEN** neither the count nor the reference is served to that audience

## ADDED Requirements

### Requirement: Coverage of a collection without a declaration is unknown

No page is compared with a collection that declares no `claims.match`. Its `unreflected` and `pending` SHALL be null, in inspection and in the inventory. The collection SHALL read as unknown, or as blocked when it holds held candidates, and SHALL NOT read as complete or partial.

#### Scenario: A collection that nothing is compared with does not read as complete
- **WHEN** a collection declares no `claims.match` and holds no held candidate
- **THEN** inspection and the inventory report `unreflected` as null, and inspection reads the collection as unknown
