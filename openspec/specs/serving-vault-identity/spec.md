# serving-vault-identity Specification

## Purpose

Every answer and every write names the vault that served it, so that a person and an agent with several memory connectors can tell which vault holds what. The rules here say how an agent picks the vault for a new item, how a read-only vault sends a save to its primary, and how a failed or unconfirmed save is reported without moving it to another vault.

## Requirements

### Requirement: Every MCP result names the vault that served it

Every MCP tool result that is a JSON object, from a public or an internal tool, SHALL carry a `store` block that names the vault that served the call. Successes, refusals and failure envelopes SHALL carry it. One function SHALL build the block, and bootstrap and the MCP result seam SHALL both use it. The block SHALL follow the leaf's own fields and come before the service, disk and update notices. No leaf SHALL return a top-level `store` key with another meaning.

#### Scenario: A search reply names the vault

- **WHEN** an agent calls `search_memory` on a personal install whose operator set the label "Home notes"
- **THEN** the reply carries `store` with `kind` `personal`, `name` "personal Evermatter", `vault_id` equal to the collection store's `store_id`, and `label` "Home notes"

#### Scenario: Reads, recall and records carry the same block

- **WHEN** the same agent calls `read_page`, `recall_context` and `query_records` on that install
- **THEN** each reply carries the same `store` block as the search reply

#### Scenario: A media reply carries metadata and images

- **WHEN** a caller reads media with matching structured and JSON text metadata
- **THEN** both copies name the same vault and the images stay in order
- **AND** the wrapper leaves any separately redacted text unchanged

#### Scenario: A refusal names the vault

- **WHEN** a `read_page` call is refused because the page does not exist
- **THEN** the refusal carries the same `store` block beside its `error`

#### Scenario: The block sits outside a reply's closed fields

- **WHEN** a rule makes a reply hold exactly its closed fields, such as a guarded note write's reply or a compact `recall_context` reply
- **THEN** the rule applies to the reply without `store`
- **AND** over MCP the reply carries `store` after those fields

### Requirement: A result that cannot take the block passes unchanged

A result that is not a JSON object, and a result whose declared output schema refuses another key, SHALL pass unchanged. Every published public tool SHALL return a JSON object that accepts the block.

#### Scenario: A list result passes unchanged

- **WHEN** an internal tool returns a JSON array
- **THEN** the MCP result is the same array and carries no block

#### Scenario: Every public tool takes the block

- **WHEN** each published public tool returns a result
- **THEN** the result is a JSON object that carries `store`

### Requirement: The block's fields come from the deployment and the store

The block SHALL hold `kind`, `name` and `vault_id`. It SHALL hold `label` only when the operator set a valid label. While the vault serves read-only, it SHALL hold `read_only` with the value `true` and the `pending` and `held` counts that `vault-read-only-mode` defines. `kind` SHALL be `personal`, `hosted` or `cloud`, with the `name` "personal Evermatter", "Evermatter Hosted" or "Evermatter Cloud".

#### Scenario: A personal install names its kind

- **WHEN** a personal install without a label answers any MCP call
- **THEN** `store` holds `kind` `personal`, `name` "personal Evermatter" and `vault_id`, and no `label`, `read_only`, `pending` or `held`

### Requirement: The vault id is stable and never invented

On Cloud, `vault_id` SHALL be the cell id. On a personal or hosted install, it SHALL be the collection store's `store_id`. While no store exists, `vault_id` SHALL be `null`, and the service SHALL look for the store at most once per fixed interval, never once per result. The block SHALL NOT invent an id. Two copies of one vault that share a `store_id` are not supported as two serving writers, because the rules cannot tell them apart.

#### Scenario: A new install has no id yet

- **WHEN** a personal install that has no collection store answers its first call
- **THEN** `store.vault_id` is `null`
- **AND** once the first writer open creates the store and the interval has passed, the next result carries its `store_id`

#### Scenario: Results between two probes take no store read

- **WHEN** a personal install without a store answers many calls within one interval
- **THEN** the service looks for the store at most once in that interval, and each result carries `null`

#### Scenario: A Cloud cell names its cell

- **WHEN** a Cloud cell answers any MCP call
- **THEN** `store.kind` is `cloud`, `store.name` is "Evermatter Cloud", and `store.vault_id` is the cell id

#### Scenario: A takeover keeps the id

- **WHEN** a takeover or an adoption gives the store a new `instance_id`
- **THEN** `store.vault_id` keeps the same `store_id`

### Requirement: The label comes from operator configuration only

Every deployment kind SHALL read the label from the `EVERMATTER_VAULT_LABEL` setting. A valid label SHALL be one line of 1 to 40 characters with no control character and no format character, such as a bidirectional control or a zero-width character. No MCP call, `memory_settings` key, request header or vault file SHALL set the label. The service SHALL omit an invalid label, start, and log one warning that names the setting.

#### Scenario: An operator labels a vault

- **WHEN** the operator sets `EVERMATTER_VAULT_LABEL` to "Home notes" and starts the service
- **THEN** every MCP object result carries `store.label` "Home notes"

#### Scenario: An invalid label does not stop the service

- **WHEN** the operator sets a 60-character label
- **THEN** the service starts, the results carry no `store.label`, and the log names `EVERMATTER_VAULT_LABEL`

#### Scenario: A label cannot hide a character

- **WHEN** the operator sets a label that holds a right-to-left override or a zero-width space
- **THEN** the service starts, the results carry no `store.label`, and the log names `EVERMATTER_VAULT_LABEL`

#### Scenario: An agent cannot set the label

- **WHEN** an agent calls `memory_settings` to change a setting named like the label
- **THEN** the call is refused, because no such setting exists, and the label is unchanged

### Requirement: A Cloud cell takes its label and primary from the operator's Helm values

On Cloud, the operator is the platform operator. It SHALL set one value map keyed by cell id in its private deployment values; the public chart's `values.yaml` keeps it empty. An entry MAY hold a label, a primary and `readOnly`, and a primary SHALL hold its label, address and vault id together. cellctl SHALL validate the map at load and render each entry under the names that a personal install reads, which the chart SHALL admit. A change SHALL restart only the cells whose settings change.

#### Scenario: The operator labels a cell

- **WHEN** the platform operator sets the label "Team archive" for one cell id in its private deployment values and deploys
- **THEN** cellctl renders the label setting for that cell, only that cell restarts, and its results carry `store.label` "Team archive"

#### Scenario: cellctl refuses an invalid entry

- **WHEN** the map holds a key that is not a base32 cell id, a partial primary, or an invalid label, address or vault id
- **THEN** cellctl refuses to load its settings and names the entry

#### Scenario: A tenant cannot set the label

- **WHEN** a request to a cell carries a header or a body field that names a label or a primary
- **THEN** the cell ignores it, and `store.label` keeps the operator's value

### Requirement: The block stays small

The block SHALL take no I/O per result. The service SHALL read the settings once per process, `store_id` once per store, and the counts at most once per fixed interval. The block SHALL stay within 400 bytes as compact UTF-8 JSON. `record_page.wrapper_reserve()` and every other leaf that sizes an MCP result SHALL reserve `copy_cost({"store": block})`. The compact bootstrap core with the widest block SHALL stay within its 15,000-byte ceiling, which SHALL NOT be raised.

#### Scenario: The worst-case block fits its bound

- **WHEN** the block carries a 40-character label of 4-byte characters, a 36-character `vault_id`, `read_only`, a 10-digit `pending` and a 10-digit count for each `held` kind
- **THEN** its compact UTF-8 JSON is at most 400 bytes
- **AND** `copy_cost({"store": block})` is at most 850 bytes

#### Scenario: A full record page still fits

- **WHEN** `query_records` returns a page that fills its byte limit
- **THEN** the MCP result with the block stays within the limit that the page was sized for

#### Scenario: The compact core keeps its ceiling

- **WHEN** the compact bootstrap core of a worst-case vault is measured with the widest block
- **THEN** the measurement is at most 15,000 bytes

#### Scenario: The size report excludes the block

- **WHEN** `activate_context` answers over MCP
- **THEN** `budget.serialized_chars` is the length of the packet without `store`

### Requirement: Recall says which vault answered

The `user_summary` of a `recall_context` reply SHALL end with the vault's label in parentheses, or with its store name when no label is set. A reply from a read-only vault SHALL end with "(<label or name>, read-only; send a save here first; its refusal says where it may go)", so that an agent sends the save here and learns from the refusal whether a primary takes it. The suffix SHALL NOT name the primary. The suffix SHALL NOT add a sentence to the summary.

#### Scenario: A recall names the labelled vault

- **WHEN** an agent calls `recall_context` on a vault labelled "Home notes"
- **THEN** `user_summary` ends with "(Home notes)"

#### Scenario: A recall from a read-only vault says so

- **WHEN** an agent calls `recall_context` on a read-only vault labelled "Archive vault" whose primary is labelled "Home notes"
- **THEN** `user_summary` ends with "(Archive vault, read-only; send a save here first; its refusal says where it may go)"
- **AND** `store.read_only` is `true`

#### Scenario: An unlabelled vault uses its store name

- **WHEN** an agent calls `recall_context` on a Cloud cell without a label
- **THEN** `user_summary` ends with "(Evermatter Cloud)"

### Requirement: A refused write goes only to the vault that the refusal names

The agent SHALL follow rule 1. After a `VAULT_READ_ONLY` refusal that names a primary, it SHALL send the refused call once, only through a memory connector whose earlier result showed the primary's `vault_id` as `store.vault_id` and did not show `store.read_only` `true`. When no such connector exists, the agent SHALL tell the person and write nothing elsewhere. Rule 1 SHALL take precedence over "write nothing elsewhere" for such a refusal only.

#### Scenario: The agent finds the primary by its vault id

- **WHEN** a refusal names a primary whose `vault_id` an earlier result of connector B showed
- **THEN** the agent sends the same call once through connector B and tells the person which vault took it

#### Scenario: A read-only connector to the primary does not count

- **WHEN** the only connector that shows the primary's `vault_id` also shows `store.read_only` `true`
- **THEN** the agent sends nothing through it, tells the person, and writes nothing elsewhere

#### Scenario: A matching label is not enough

- **WHEN** connector C shows the primary's label but a different `store.vault_id`
- **THEN** the agent sends nothing through connector C

#### Scenario: No attached connector shows the primary

- **WHEN** no attached connector shows the primary's `vault_id`, even after a read through each candidate
- **THEN** the agent tells the person that the vault is read-only and writes nothing elsewhere

### Requirement: A failed write is reported and never moved

The agent SHALL follow rule 2. It SHALL report every failed write other than a `VAULT_READ_ONLY` refusal that names a primary, and SHALL never send that content through another memory connector. A failure at the primary itself, such as `MUTATION_OUTCOME_UNKNOWN`, SHALL fall under rule 2.

#### Scenario: The primary's save fails

- **WHEN** the agent sends a refused write to the primary, and the primary answers `MUTATION_OUTCOME_UNKNOWN`
- **THEN** the agent writes nothing through any other connector and tells the person that the write may not have landed

### Requirement: The agent asks first when several writable vaults could take a write

The agent SHALL follow rule 3. With no named destination, the agent SHALL try the default connector first, even when it is read-only; only its refusal with a primary redirects the save. With neither a choice nor a default, when writable servers show distinct `store.vault_id` values, the agent SHALL ask which to use before its first write. A `store.read_only` server SHALL NOT count as writable. A connector the agent only read from SHALL NOT count as a default.

#### Scenario: Two writable servers and no instruction

- **WHEN** two writable memory servers with different `store.vault_id` values are attached and the person asks to save a note without naming one
- **THEN** the agent asks which one to use and writes nothing until the person answers

#### Scenario: Two connectors to one vault

- **WHEN** two writable connectors that show the same `store.vault_id` are attached
- **THEN** the agent writes through either one without asking

#### Scenario: A default connector is read-only

- **WHEN** the person asks to save a note without naming a vault
- **AND** the default connector reports read-only and a different connector accepts writes
- **THEN** the agent tries the default first and follows rule 1 only when the refusal names a primary
- **AND** without a verified route the agent reports the refusal and writes nothing elsewhere

#### Scenario: A read-only server does not count

- **WHEN** no connector is selected and one writable server and one server whose results show `store.read_only` `true` are attached
- **THEN** the agent writes to the writable server without asking

#### Scenario: A standing instruction answers the question

- **WHEN** the person has said which server takes new notes
- **THEN** the agent writes there without asking

### Requirement: Each tool that creates an item carries the ask

Each tool that creates a new item SHALL carry rule 3 in its description, worded as the skills word it: with no chosen or default connector, when writable connectors show different `store.vault_id` values, the agent asks which to use before writing. Two connectors to one vault need no question. An agent that loads no skill reads only the tool it is about to call.

#### Scenario: A client that loads no skill

- **WHEN** two writable memory servers with different `store.vault_id` values are attached, the agent has read from one, and no skill is loaded
- **AND** the person asks to save a note without naming one
- **THEN** the agent asks which one to use and writes nothing until the person answers

### Requirement: The connector rules keep their carriers' limits

The read-only refusal message, the shipped core skill and each standalone workflow skill SHALL carry rule 1. Every other failed-write message SHALL end with rule 2, in one sentence that one constant defines. A refusal whose change was saved SHALL NOT carry it. The compact bootstrap core SHALL carry rule 3. The skills SHALL also carry rules 2 and 3. The server instructions SHALL carry none of the rules and SHALL keep their 900-character bound. The skill text SHALL stay generic.

#### Scenario: Every carrier holds its rules

- **WHEN** the core skill and each standalone workflow skill are read
- **THEN** each carries the three rules

#### Scenario: A failed write carries rule 2

- **WHEN** a write is refused with a code other than `VAULT_READ_ONLY` or `CLOUD_CELL_READ_ONLY`
- **AND** the refusal does not say that the change was saved
- **THEN** its message ends with the rule-2 sentence

#### Scenario: The core carries rule 3

- **WHEN** the compact bootstrap core is read at any engagement level
- **THEN** it carries rule 3

#### Scenario: The instructions keep their bound

- **WHEN** the server instructions are measured
- **THEN** they are at most 900 characters and keep every phrase that their tests pin

#### Scenario: The skill stays generic

- **WHEN** the scaffold leak test reads the shipped skill
- **THEN** it finds no personal name, hostname or product
