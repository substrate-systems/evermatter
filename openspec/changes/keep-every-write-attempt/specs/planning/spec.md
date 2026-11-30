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

### Requirement: A plan item reference sent as JSON object text binds as its plan id

`edit_plan_item.plan_item` SHALL stay a string. A `plan_item` string that names no item in the three forms and is JSON text of an object with the Planning profile's item id key and an optional `item_version` key SHALL be read as that object. Without a version it SHALL bind as the `plan_id` does; with one, it SHALL keep the versioned id's strict guard. JSON text with any other key, and a non-string `plan_item`, SHALL be refused with `INVALID_ARGUMENT`, name the three accepted forms and be kept.

#### Scenario: JSON text naming a plan id binds the current item

- **WHEN** another save changed a plan item after the agent read it
- **AND** the agent sends `edit_plan_item` with `plan_item` set to the text `{"plan_id": "<the item's plan id>"}`
- **THEN** the edit commits on the current version of the item

#### Scenario: JSON text with another key is refused with the accepted forms

- **WHEN** the agent sends `edit_plan_item` with `plan_item` set to the text `{"plan_id": ..., "status": ...}`
- **THEN** the call is refused with `INVALID_ARGUMENT`, names the three accepted forms, and the save is kept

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

### Requirement: A guard-free Planning update binds on every surface that reaches the leaf

`plan_memory` `update` and `triage` SHALL honor every exact container and item guard that the caller sends, a versioned item id included. An `update` or `triage` that names its item by `plan_id` or natural key with no guards SHALL bind the current item inside the commit, under the vault mutation boundary, as an edit by `plan_id` does. That leaf path SHALL be open on every surface that reaches it: MCP, REST and the CLI. The leaf is the one place the rule lives.

#### Scenario: A sent Planning guard stays exact

- **WHEN** a caller sends a `plan_memory` update with a `plan_id` and a stale item guard
- **THEN** the update is refused as stale and the item is unchanged

### Requirement: Plan item replies carry the plan id and the item id

The replies of `add_plan_item` and `edit_plan_item` SHALL carry `plan_id` and `id`, the item's versioned id after the write, so an agent can name the item in a later edit without a query.

#### Scenario: An added plan item can be edited by the id its reply gave

- **WHEN** the agent adds a plan item and then edits it by the `plan_id` that the add's reply carried
- **THEN** the edit commits on that item

## MODIFIED Requirements

### Requirement: Guarded Planning mutation and audit
Planning `create`, `add`, `update`, and `triage` SHALL require a non-empty single-line reason of at most 512 UTF-8 bytes, enter same-vault mutation serialization, validate the final schema and hierarchy before staging, honor exact sent container/item guards, use guarded batch publication, and return the exact receipt below. Caught publication errors SHALL roll completed replacements back; abrupt termination MAY leave canonical truth plus a detectable positive audit gap. New Planning manifests SHALL use `plan_audit: {version: 1, head: <24-lowercase-hex-transition-id>}` and each agent-touched Markdown item SHALL carry exactly one latest content-free YAML comment `# exomem-plan-audit: <transition-id>`. An exact add retry with the same plan ID and normalized payload SHALL be idempotent; reusing the ID with different content SHALL refuse. Missing IDs SHALL never fall back to fuzzy title or body matching.

For update, each non-null `changes` value SHALL replace one authored top-level property. Null SHALL delete only optional `health`, `window_start`, `window_end`, `area`, `parent`, `progress_evidence`, `execution`, `tags`, or a manifest-declared optional domain field. Null SHALL refuse for required core fields, required domain fields, and all system/audit fields. The complete resulting item SHALL validate before publication; deleting a date, relationship, or optional domain field is not represented by persisting YAML null.

Every successful mutation or exact add replay SHALL return exactly `_plan_receipt: "exomem.planning-mutation"`, `receipt_version: 1`, `operation`, `collection_id`, `plan_id` (null for create), `before_item_hash`, `after_item_hash`, `before_container_hash`, `after_container_hash`, `affected_paths`, `payload_hash`, `outcome`, and `audit_correlation`. Hashes are lowercase SHA-256 or null as appropriate; operation is `create`, `add`, `update`, or `triage`; outcome is `committed` or `replayed`; transition correlation is 24 lowercase hex. Planning activity lines SHALL use prefix `Planning audit-v1 ` followed by the existing strict content-free event keys, with operation `plan_create`, `plan_add`, `plan_update`, or `plan_triage`. Create events SHALL have null `item_key` and name the declared source as `canonical_path`; add/update/triage events SHALL have the normalized UUID in `item_key` and a canonical Markdown item path contained by the declared source.

#### Scenario: Exact add retry creates one item
- **WHEN** a client retries one add with the same identity and payload
- **THEN** Planning returns the existing committed item without adding a duplicate

#### Scenario: Stale update preserves direct edit
- **WHEN** a user changes a canonical item before an agent update that carries the prior hashes or a versioned item id as its guards
- **THEN** the guarded update refuses and every canonical byte from the user's edit remains unchanged

#### Scenario: A guard-free update by plan id lands on every surface
- **WHEN** a caller sends a `plan_memory` update with a `plan_id` and no guards, through MCP, REST or the CLI
- **AND** another save changed the item after the caller read it
- **THEN** the update binds the current item inside the commit, under the vault mutation boundary, and applies its changes to it

#### Scenario: A guard-free update replaces a field changed after the read
- **WHEN** an agent reads a plan item
- **AND** a person or another login then changes the item's `health`
- **AND** the agent sends an update by `plan_id` with no guards that sets `health`
- **THEN** the agent's value replaces the other change, because the later writer of a field wins
- **AND** every field that the update did not send keeps the other change's value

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
- **THEN** the existing writer boundary prevents torn updates and silently lost guarded updates while separate vaults remain independent
