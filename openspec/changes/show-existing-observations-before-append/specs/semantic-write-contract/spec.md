## ADDED Requirements

### Requirement: Read existing observations before adding to a populated category

If the caller can read the note's units and the requested category already contains an observation, a new append SHALL require the proof issued by a bounded read of the current category. The caller SHALL be able to add a distinct observation after the read.

#### Scenario: Blind repeat or paraphrase
- **WHEN** a caller adds an observation to a populated category without proof from a current category read
- **THEN** the response SHALL say nothing was saved and instruct the caller to read and compare the requested category before retrying
- **AND** a hash or identifier from a write response SHALL NOT serve as the read proof

#### Scenario: Preview a new append without proof
- **WHEN** the caller previews an append that needs proof and supplies none
- **THEN** the preview returns the same read instruction and saves nothing

#### Scenario: First observation in a category
- **WHEN** the caller adds to a category with no prior observations and supplies no proof
- **THEN** the existing governed write checks SHALL apply without this read requirement

#### Scenario: Distinct observation after a read
- **WHEN** the caller confirms a distinct observation with the proof from the current category read of the target note for that text
- **THEN** the writer SHALL admit it under the normal write checks
- **AND** each prior observation SHALL keep its identity and content

#### Scenario: Concurrent change after the read
- **WHEN** the note or the selected vocabulary changes after the category read and before the append commits
- **THEN** the proof from the earlier version SHALL allow no append, even if the category is now empty
- **AND** the response SHALL instruct the caller to read the current units before retrying

#### Scenario: A large category takes multiple pages
- **WHEN** the category or an individual observation exceeds one response
- **THEN** the first response SHALL fit the response budget, show relevant prior units with an exact text match first when available, and issue proof
- **AND** an incomplete response SHALL identify the omission and offer a continuation
- **AND** a distinct observation SHALL be able to save after the first page, without reading further pages
- **AND** no page SHALL include the full note body

#### Scenario: The view changes between pages
- **WHEN** the caller continues from an older note, vocabulary, or admitted view
- **THEN** the reader SHALL ask the caller to restart the category read and return no proof

#### Scenario: Unit view is unavailable to the caller
- **WHEN** the category view is unavailable under read policy or current vocabulary definitions
- **THEN** the writer SHALL apply the existing write checks without introducing a read requirement for that caller
- **AND** withheld observations SHALL have no effect on the response

#### Scenario: Queued append needs a read
- **WHEN** a queued append reaches the read check with missing or stale proof
- **THEN** its original receipt SHALL record a definite no-save outcome with the read instruction
- **AND** the caller SHALL settle the original receipt before submitting a confirmed append under a new identity

#### Scenario: Replay after a commit
- **WHEN** an append already committed and the caller retries with the original mutation identity and payload within the existing replay window
- **THEN** the existing terminal response SHALL replay without another append or a new read

## MODIFIED Requirements

### Requirement: Structured Semantic Unit Mutation
The system SHALL expose `observe_memory` with `add`, `update`, `remove`, and `validate` operations for writable compiled pages. It SHALL accept parent path/reference, category, content, optional kind/tags/context, expected parent hash, and current unit reference/fingerprint where required. Update and remove SHALL require both the current expected parent hash and current unit fingerprint. Compact observation SHALL be the default authoring form. Typed `relations` SHALL be rejected unless an explicit governed non-observation kind selects rich form; remediation SHALL tell the caller to select rich form or author a canonical note-level relation.
Unit lookup, page short IDs and returned units SHALL use the parent page's admitted definitions through the selected parent adapter.
Kind and verdict validation SHALL use the same selected categories snapshot and retain the page's project scope.
Shared parent and lexical sidecars SHALL retain neutral structure without caller-selected meanings.
Registry-label changes SHALL affect selected reads without rebuilding those sidecars.
When definitions are unavailable, dependent unit resolution SHALL report unavailable rather than missing.
The complete unit list SHALL report unavailable rather than an exact empty list.
Core-safe units SHALL retain the selected adapter's existing availability and validation contract.

#### Scenario: Add compact observation
- **WHEN** `observe_memory(operation="add")` receives a parent, category, and content and meets the read requirement for that category
- **THEN** it writes one canonical compact observation under `## Observations`, returns its unit reference, and refreshes derived indexes

#### Scenario: Update uses drift guards
- **WHEN** an update supplies a stale parent hash or stale anonymous unit fingerprint
- **THEN** the operation fails without changing Markdown or indexes

#### Scenario: Validate performs no write
- **WHEN** `observe_memory(operation="validate")` receives a proposed unit and meets any applicable read requirement
- **THEN** it returns normalized unit and contract findings without modifying the vault or sidecars

#### Scenario: Compact relation input is rejected clearly
- **WHEN** `observe_memory` receives `relations` without an explicit non-observation governed kind
- **THEN** it performs no write and returns remediation for rich-unit or note-level relation authoring

#### Scenario: Immutable trees refuse observation mutation
- **WHEN** `observe_memory` targets Sources, Evidence, a read-only/excluded subtree, or a path outside the governed KB
- **THEN** it refuses with the existing write-boundary error contract

#### Scenario: A selected vault label remains addressable through an update
- **WHEN** retrieval finds an anchored unit under a vault kind or translated label
- **THEN** direct read and page short IDs identify the same selected unit
- **AND** validate and update preserve its address, metadata and selected kind while returning the new content
- **AND** a conflicting public label does not change the private page's selected kind or verdict

#### Scenario: Unavailable definitions do not become a proved unit miss
- **WHEN** a caller loses admission to a warmed page's selected definitions while retaining access to the page
- **THEN** the raw page remains readable and core-safe unit reads retain their existing availability
- **AND** the complete unit list and dependent unit reads report unavailable
- **AND** dependent updates by reference or short ID fail with `REGISTRY_UNAVAILABLE` without changing the page

### Requirement: Entity Pages Accept Unit Writes

`observe_memory` SHALL accept every unit operation, including `supersede` and the assess or link operation, on a page whose
note-type role is `entity`, with the drift guards of a compiled page. A compact `add` SHALL add one line to
`## Observations` on the server and SHALL NOT require `expected_hash`. Role `compiled` SHALL NOT
widen. `OBSERVE_TARGET_NOT_WRITABLE_COMPILED_PAGE` SHALL still refuse other roles and any tier that
is not read-write.

#### Scenario: A compact observation appends to an entity page
- **WHEN** `add_observation` targets an entity page with an empty category and supplies its category and text
- **THEN** the page gains one compact line at the end of the compact lines in `## Observations`, above canonical child headings
- **AND** every other line of the page is unchanged

#### Scenario: A rich observation with links appends to an entity page
- **WHEN** `add_observation` targets an entity page with `kind="correction"`, links, and `as_of` and meets the read requirement for that category
- **THEN** the write commits and the new unit carries the links and `as_of`

#### Scenario: A read-only entity page still refuses
- **WHEN** `add_observation` targets an entity page whose access tier is `readonly`
- **THEN** it refuses with `OBSERVE_TARGET_NOT_WRITABLE_COMPILED_PAGE` and names the tier
