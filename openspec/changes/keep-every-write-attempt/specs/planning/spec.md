## ADDED Requirements

### Requirement: A plan item edit names its item by item id, plan id or natural key

`edit_plan_item.plan_item` SHALL take a versioned item id, the item's `plan_id` or a single-field natural key value, tried in that order. A versioned item id SHALL keep its strict guard: a stale one is refused with `STALE_ITEM` and the current id. A `plan_id` or a natural key value SHALL bind the item's current version. A natural key value that two items share SHALL be refused, naming both ids.

#### Scenario: An edit by plan id binds the current version

- **WHEN** another save changed a plan item after the agent read it
- **AND** the agent sends `edit_plan_item` naming the item by its `plan_id`
- **THEN** the edit commits on the current version of the item

#### Scenario: A stale versioned item id keeps its guard

- **WHEN** the agent sends `edit_plan_item` with a versioned item id after another save changed the item
- **THEN** the call is refused with `STALE_ITEM` and the item's current id

### Requirement: Plan item edits bound by a stable identity land field by field

An edit by `plan_id` or natural key SHALL carry no item-version or container-hash guard. The writer SHALL bind the current item inside its commit, under the vault mutation boundary, and apply the sent fields, with no retry. A status move SHALL pass the transition rule against that item. Unsent fields SHALL keep their values. Two edits of one field SHALL land in commit order, the later winning. A list sent whole SHALL replace the stored one.

#### Scenario: A status move and a field edit both land

- **WHEN** one agent moves a plan item's status while another edits its `health`, both by its `plan_id`
- **THEN** the item holds the new status and the new health

#### Scenario: A status move is checked against the newer item

- **WHEN** an agent sends `edit_plan_item` by `plan_id` to move an item's status
- **AND** another save moved the item first to a status from which that move is not allowed
- **THEN** the edit is refused by the transition rule
- **AND** the item keeps the other save's status, and the refused edit is kept

#### Scenario: A whole list replaces the stored list

- **WHEN** an edit by `plan_id` sends a list field
- **THEN** the item holds exactly the sent list

### Requirement: Plan item replies carry the plan id and the item id

The replies of `add_plan_item` and `edit_plan_item` SHALL carry `plan_id` and `id`, the item's versioned id after the write, so an agent can name the item in a later edit without a query.

#### Scenario: An added plan item can be edited by the id its reply gave

- **WHEN** the agent adds a plan item and then edits it by the `plan_id` that the add's reply carried
- **THEN** the edit commits on that item

## MODIFIED Requirements

### Requirement: Guarded Planning mutation and audit

Planning `create`, `add`, `update` and `triage` SHALL require a non-empty single-line reason of at most 512 UTF-8 bytes, serialize per vault, validate the final schema and hierarchy before staging, publish in a guarded batch and return the exact receipt. They SHALL honor every exact container and item guard sent, a versioned item id included. An update or triage by `plan_id` or natural key with no guards SHALL bind the current item inside the commit, on every surface that reaches the leaf.

#### Scenario: Exact add retry creates one item

- **WHEN** a client retries one add with the same identity and payload
- **THEN** Planning returns the existing committed item without adding a duplicate

#### Scenario: A reused plan ID with different content refuses

- **WHEN** an add reuses an existing plan ID with a different normalized payload
- **THEN** Planning refuses the add and changes nothing

#### Scenario: A missing ID never falls back to fuzzy matching

- **WHEN** a call names an item ID that no item holds
- **THEN** Planning refuses the call
- **AND** it does not pick an item by a similar title or body

#### Scenario: Stale update preserves direct edit

- **WHEN** a user changes a canonical item before an agent update carrying prior hashes
- **THEN** update refuses and every canonical byte from the user's edit remains unchanged

#### Scenario: A guard-free update by plan id lands on every surface

- **WHEN** a caller sends a `plan_memory` update with a `plan_id` and no guards, through MCP, REST or the CLI
- **AND** another save changed the item after the caller read it
- **THEN** the update binds the current item inside the commit, under the vault mutation boundary, and applies its changes to it

#### Scenario: An update replaces one property per change

- **WHEN** an update sends `changes`
- **THEN** each non-null value replaces one authored top-level property
- **AND** null deletes only optional `health`, `window_start`, `window_end`, `area`, `parent`, `progress_evidence`, `execution`, `tags` or a manifest-declared optional domain field
- **AND** null refuses for required core fields, required domain fields and all system and audit fields
- **AND** the complete resulting item validates before publication, and a deleted field is absent rather than persisted as YAML null

#### Scenario: A successful mutation returns the exact receipt

- **WHEN** a Planning mutation or an exact add replay succeeds
- **THEN** it returns exactly `_plan_receipt: "exomem.planning-mutation"`, `receipt_version: 1`, `operation`, `collection_id`, `plan_id` (null for create), `before_item_hash`, `after_item_hash`, `before_container_hash`, `after_container_hash`, `affected_paths`, `payload_hash`, `outcome` and `audit_correlation`
- **AND** each hash is lowercase SHA-256 or null as appropriate, `operation` is `create`, `add`, `update` or `triage`, `outcome` is `committed` or `replayed`, and the correlation is 24 lowercase hex

#### Scenario: A mutation records its audit head and item marker

- **WHEN** a Planning mutation commits
- **THEN** a new manifest carries `plan_audit: {version: 1, head: <24-lowercase-hex-transition-id>}`
- **AND** each agent-touched Markdown item carries exactly one latest content-free YAML comment `# exomem-plan-audit: <transition-id>`

#### Scenario: Activity lines carry the Planning audit prefix

- **WHEN** a Planning mutation writes its activity line
- **THEN** the line starts with `Planning audit-v1 ` followed by the existing strict content-free event keys, with operation `plan_create`, `plan_add`, `plan_update` or `plan_triage`
- **AND** a create event has a null `item_key` and names the declared source as `canonical_path`
- **AND** an add, update or triage event has the normalized UUID in `item_key` and a canonical Markdown item path inside the declared source

#### Scenario: Failed semantic validation publishes nothing

- **WHEN** hierarchy, schema, governance, or drift validation refuses
- **THEN** no item, manifest audit head, activity event, or committed terminal is published

#### Scenario: Caught publication error rolls back

- **WHEN** a caught error occurs after one planned replacement but before the guarded batch completes
- **THEN** Exomem restores every completed replacement and returns no committed receipt

#### Scenario: Abrupt interruption remains detectable

- **WHEN** the process terminates after canonical replacement but before the activity event is durable
- **THEN** canonical Markdown remains truth and report-only inspection returns a positive audit gap

#### Scenario: Same-vault writes serialize

- **WHEN** cooperating agents mutate one Planning collection concurrently
- **THEN** the existing writer boundary prevents torn or silently lost updates while separate vaults remain independent
