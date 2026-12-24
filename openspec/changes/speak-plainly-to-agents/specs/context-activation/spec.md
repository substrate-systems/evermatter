## ADDED Requirements

### Requirement: The recall reply leads with its outcome

A `recall_context` reply SHALL lead with `user_summary`: at most two plain sentences, plus, when memory searched and `limits` is not empty, one sentence saying it could not search everything; all from closed packet states. They SHALL tell apart: found leads (up to three titles), found nothing in a finished search, did not finish and found nothing, or did not search (and why). A reply SHALL NOT state or imply that the person has none of something. MCP, REST and CLI replies SHALL carry it.

#### Scenario: Leads are found
- **WHEN** recall finds task-context candidates, turn-slice items or recorded positions
- **THEN** `user_summary` gives their number, names up to three by title, and says to open one with read_page before relying on it

#### Scenario: Nothing matches
- **WHEN** a full recall finds no lead
- **THEN** `user_summary` says that nothing in the part of memory that was searched matches, and carries no claim of absence

#### Scenario: Recall did not search
- **WHEN** recall abstains
- **THEN** `user_summary` says that memory did not search and gives the abstention's reason in plain words

### Requirement: The recall reply names what it did not check

A recall reply SHALL carry `limits` when part of memory was not checked: one plain sentence per closed cause, at most four. A reply with no such cause SHALL carry none. The causes are the deadline reached or a block missing for its budget, a block unavailable, a stale index or map, collections among the turn's items (recall does not search rows), and the collections list unavailable. Sentences SHALL name blocks in words, read no turn text, and live in one module.

#### Scenario: Recall runs out of time
- **WHEN** a recall reaches its request deadline before the task context finishes
- **THEN** `limits` says that memory ran out of time and part of it was not searched
- **AND** `user_summary` adds that memory could not search everything, or opens with that when the recall found no lead

#### Scenario: Collections that the turn reached are named
- **WHEN** the packet names a collection among the turn's items
- **THEN** `limits` names the collection by title, says that Records were not searched, and points at `query_records`

#### Scenario: The collections list fails
- **WHEN** the skills and collections block is unavailable
- **THEN** `limits` says that the list of Records collections could not be loaded and that `query_records` lists them

#### Scenario: An incomplete recall points at Records
- **WHEN** another limit fired and the packet lists collections, none of them among the turn's items
- **THEN** `limits` adds that recall never reads Records rows and was incomplete, and points at `query_records` before saying what the person has, bought or planned

#### Scenario: Recent changes are not indexed yet
- **WHEN** the packet reports a stale index or a stale map
- **THEN** `limits` says that recent changes may be missing or shown as they were before
- **AND** no other sentence and no cut to the caller's size takes its place

### Requirement: Recall machinery travels behind response_detail

`recall_context` SHALL accept `response_detail`, `compact` by default or `full`. A compact MCP reply SHALL keep only the keys that one closed classification names: what the agent tells the person, what it must do and what its next calls take. Every other key SHALL travel under `diagnostics`, which only `full` returns. Packet assembly, budget accounting and the REST, CLI and hook replies SHALL NOT change. An unclassified top-level packet key SHALL fail a test.

#### Scenario: Compact keeps content and drops machinery
- **WHEN** an MCP client calls `recall_context` without `response_detail`
- **THEN** the reply carries `user_summary`, `next_action`, `continuity`, `served_context_id` and its leads with titles, refs, descriptions and dates
- **AND** it carries no `generation`, `budget`, `served_context_evidence`, block state, per-item `source_version`, origin, match or evidence code

#### Scenario: Compact keeps what tells the agent how to act
- **WHEN** the packet carries `later_turns`, approved or served methods, or a block's own guidance text
- **THEN** the compact reply keeps `later_turns`, each method's title, read ref, approval and prose line, and the guidance text of every block it serves

#### Scenario: Full keeps everything
- **WHEN** the same call sets `response_detail` to `full`
- **THEN** `diagnostics` holds every key that compact left out, with its value unchanged

#### Scenario: Empty and unchanged blocks are carried in words
- **WHEN** a block is empty, unavailable or unchanged
- **THEN** the compact reply leaves the block out, and `user_summary`, `limits` or `next_action` says what it means for the agent

#### Scenario: A reset of earlier methods becomes an instruction
- **WHEN** the packet resets the methods of earlier recalls
- **THEN** the first sentence of `next_action` tells the agent to drop the skills, collections and approaches from earlier recalls

#### Scenario: The hook path is unchanged
- **WHEN** the retrieve hook calls recall through REST or the CLI
- **THEN** it receives the packet that it received before this change, plus `user_summary` and `limits`

#### Scenario: The existing diagnostics list moves inside
- **WHEN** a packet carries the existing top-level `diagnostics` list of codes and the call sets `full`
- **THEN** the codes appear under `diagnostics.notes`, and a compact reply carries none of them

#### Scenario: A new packet key must be classified
- **WHEN** a change adds a top-level key, or an item key inside a kept block, to the recall packet without classifying it
- **THEN** the classification test fails and names the key
