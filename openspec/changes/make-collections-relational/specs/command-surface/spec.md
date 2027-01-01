## MODIFIED Requirements

### Requirement: Records actions validate arguments explicitly

Each action SHALL define required and forbidden arguments. `describe` SHALL accept an optional `collection` and no mutation arguments. Collection-less `inspect` SHALL inventory Records and targeted `inspect` SHALL remain report-only. `create` SHALL use create-only guards and SHALL NOT adopt or rewrite an existing tracker implicitly. `query` SHALL support bounded filters, `include_agent_history`, saved-view selection, and `output_format` without writing exports.

#### Scenario: Read action rejects mutation payload
- **WHEN** `describe`, `inspect`, `validate`, or `query` receives an argument outside its declared shape
- **THEN** validation refuses the invocation rather than ignoring ambiguous input

#### Scenario: Describe takes a collection
- **WHEN** `describe` receives a `collection` and no other argument
- **THEN** validation accepts it and the action stays read-only

#### Scenario: Validate needs no mutation rationale
- **WHEN** a client submits a manifest through either read-only `validate` form without `why`
- **THEN** argument validation accepts the read-only preflight
- **AND** supplying `why` to `validate` is refused as a cross-action argument

#### Scenario: Create does not silently adopt tracker
- **WHEN** `create` targets a path that already contains a tracker, manifest, or canonical source
- **THEN** create-only guards refuse and direct the user to add an explicit reviewed manifest instead

#### Scenario: Validate forms cannot be mixed
- **WHEN** `validate` receives both `manifest_path` and `collection`, or receives neither selector form
- **THEN** it refuses with actionable argument guidance and performs no mutation

#### Scenario: Revision guards are mandatory
- **WHEN** `revise` or `rebaseline` omits `expected_manifest_hash`, `expected_container_hash`, exact required `acknowledged_gap_codes`, or `why`
- **THEN** argument validation refuses before writer authority can publish canonical state

#### Scenario: Inspection returns a closed lifecycle guard object
- **WHEN** targeted `inspect` or revision-mode `validate` can safely expose a selected collection
- **THEN** it returns exactly `expected_manifest_hash` and `expected_container_hash` and no alternate guard aliases or audit fields

## ADDED Requirements

### Requirement: Records manifest validation takes one of two forms

Create-mode `validate` SHALL require `manifest_path` and `manifest_text`; revision-mode `validate` SHALL require `collection` and `manifest_text`; the two forms SHALL be mutually exclusive and read-only.

#### Scenario: A manifest text needs a place or a collection
- **WHEN** `validate` receives only `manifest_text`
- **THEN** it is refused with the two forms named, and nothing is written

### Requirement: Records row writes carry a reason and their guards

`append` and `update` SHALL require structured item data and a concise reason; `update` SHALL additionally require the collection-scoped item key and current stale-write guards.

#### Scenario: An update without its guards is refused
- **WHEN** `update` names an item key but carries no stale-write guard
- **THEN** it is refused before anything is written

### Requirement: Records lifecycle writes name their exact guards

`revise` SHALL require `collection`, complete `manifest_text`, `expected_manifest_hash`, `expected_container_hash`, and `why`. `rebaseline` SHALL require `collection`, `expected_manifest_hash`, `expected_container_hash`, `acknowledged_gap_codes`, and `why`; alternate lifecycle guard or acknowledgement argument names SHALL be refused.

#### Scenario: Another name for a guard is refused
- **WHEN** `revise` carries its manifest hash under another argument name
- **THEN** it is refused before anything is written

### Requirement: Records lifecycle guards have one closed shape

Targeted `inspect` and revision-mode `validate` SHALL return lifecycle guards only as the closed object `{"expected_manifest_hash":"<sha256>","expected_container_hash":"<sha256>"}`. It SHALL contain exactly those two non-null SHA-256 values, or be omitted when the collection cannot be safely exposed.

#### Scenario: Guards of an unexposed collection are left out
- **WHEN** the selected collection cannot be safely exposed
- **THEN** the reply holds no lifecycle guards object
