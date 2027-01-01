## MODIFIED Requirements

### Requirement: Additive adoption and compatibility
Planning SHALL come into a memory only through an explicit manifest, `create`, or the list that a new memory starts with. It SHALL NOT rewrite existing notes, task files, issue trackers, Records, or arbitrary vault folders. An existing `semantic_profile: planning` manifest that does not satisfy the first product schema SHALL remain inspectable as a collection and SHALL refuse Planning mutation with actionable diagnostics.

#### Scenario: Records stay as they are
- **WHEN** a memory with Records takes a Planning collection
- **THEN** the behavior, manifests, `record_id`, `record_audit`, `exomem://record/...` references, tracker compatibility and response shapes of its Records remain unchanged

#### Scenario: Existing planning note is not auto-adopted
- **WHEN** the vault contains ordinary Markdown discussing goals or a roadmap without a Planning manifest
- **THEN** Exomem leaves it untouched and does not enumerate or mutate it as a Planning collection

#### Scenario: Record command still refuses Planning
- **WHEN** a Planning manifest is supplied to `record_memory`
- **THEN** the existing Records-profile refusal remains in force and no Planning file changes

#### Scenario: Planning command refuses Records
- **WHEN** a Records manifest is supplied to a mutating `plan_memory` action
- **THEN** Planning returns the corresponding profile-required refusal and no Record changes

## ADDED Requirements

### Requirement: A new memory starts with a plan list

Creating a new memory, local or in the Cloud, SHALL create one Planning collection at `Planning/Inbox` with an id of its own. It SHALL come from the shipped Planning example and SHALL count a plan that names nobody, or `me`, as the owner's. Where that folder exists already, creation SHALL leave it as it is. The example itself SHALL NOT say whose its plans are. Setting up an existing memory again SHALL create no Planning collection.

#### Scenario: The first promise

- **WHEN** a person states a commitment in a memory that was just created
- **THEN** an add to `Planning/Inbox` saves it, with no collection created first

#### Scenario: Two new memories

- **WHEN** two memories are created from the same release
- **THEN** their plan lists have different ids

#### Scenario: A removed list

- **WHEN** a person removes the list from a memory of plain files, and that memory is set up again with `--force`
- **THEN** the list does not come back

#### Scenario: A Cloud cell starts again

- **WHEN** the set-up of a Cloud cell runs again on its existing memory
- **THEN** it creates no list

#### Scenario: Two setups at once

- **WHEN** a second setup of the same new memory reaches the list after the first one made it and saved a plan
- **THEN** the list keeps its id and its plan

#### Scenario: A list made later

- **WHEN** an assistant creates another list from the shipped example
- **THEN** its agreed plans without a date stay unassigned until the person says whose they are
