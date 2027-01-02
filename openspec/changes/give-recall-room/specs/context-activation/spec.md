## MODIFIED Requirements

### Requirement: Read-only activation operation
The product SHALL expose a read-only `activate_context` that takes a non-empty `turn`, an optional `max_chars`, `purpose`
and `include_timings`, and returns a working-memory packet. MCP, the CLI and REST (`/api/activate_context`) SHALL reach
one leaf function. It SHALL perform no vault write, SHALL NOT change the hits, order or envelope of `ask_memory`/`find`,
and SHALL run no model other than the retrieval scorers that ordinary recall runs.

#### Scenario: Same packet on every door
- **WHEN** the same turn is submitted through MCP, the CLI and the REST facade against
  the same vault state and index generation
- **THEN** the three responses carry the same anchors, roles, units, pointers and
  budget accounting

#### Scenario: Ordinary recall is untouched
- **WHEN** `ask_memory` is called with any arguments before and after this change is
  installed and the activation index exists
- **THEN** its hits, ordering and envelope are byte-identical

#### Scenario: Kill switch abstains without building
- **WHEN** `EXOMEM_DISABLE_WORKING_SET` is set in the server process
- **THEN** `activate_context` returns a packet with `abstained: true` and
  `abstention.reason = "disabled"`, no activation index is created or opened, and the
  tool remains on the surface so the tool-surface digest is independent of the switch

### Requirement: The default connector reply fits the size asked for

The JSON text of a default connector recall SHALL be at most `max_chars` long, with keys, escapes, the store block and every notice. It SHALL be longer only where no answer fits. A connector SHALL clamp `max_chars` to 500..20000, with 20000 when unset; every other door to 500..8000, with 6000 when unset. A reply that fits SHALL be unchanged, apart from first pages with their counts and an owed saving policy. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

#### Scenario: A short reply from a memory with many skills

- **WHEN** a caller asks for 2,500 characters and the skills list alone is longer
- **THEN** the whole returned text is at most 2,500 characters long

#### Scenario: Escaped and non-Latin text

- **WHEN** the leads hold quotes, tabs, newlines and non-Latin text
- **THEN** the returned text, with its escapes, is at most `max_chars` long

#### Scenario: A notice arrives after the packet

- **WHEN** a service notice, a disk warning or a save notice joins the reply
- **THEN** the reply with that notice is at most `max_chars` long

#### Scenario: A small memory

- **WHEN** the whole reply is shorter than `max_chars` and the caller holds the saving policy
- **THEN** the caller gets the same content as before this bound existed, beside the counts and `more` of a list that goes on

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds the whole released packet

## ADDED Requirements

### Requirement: No recall is refused for its size

The connector SHALL answer a recall at every `max_chars`. The status of a reply with no room for an answer SHALL take its shorter forms, and save notices SHALL shorten, before a found item goes. When the size asked still holds no answer, the reply SHALL grow until one fits.

#### Scenario: A small size
- **WHEN** a caller asks for 500 characters and the shortest status with the first find is longer
- **THEN** the reply is the shortest step above 500 characters that holds an answer, and no error

#### Scenario: The engine had room for no lead
- **WHEN** the packet holds no lead and its limits say that more matched than the reply could hold
- **THEN** the reply is an answer, and `limits` still says so and how to search

### Requirement: The room of a recall holds what was found and brings no weaker leads

A connector reply SHALL choose its leads for 6000 characters, or for the size asked where that lies between 6000 and 8000. Room above that SHALL hold the rows, the rules in force, the skills and the status. The rules in force and the rows SHALL each take up to 8000 characters in such a packet, unless the vault sets the bound. A packet that its reader gets uncut, which is every packet of the command line, the API and the prompt hook, SHALL keep the shipped bounds.

#### Scenario: Many rules and skills
- **WHEN** a turn reaches a page with fourteen rules in force, and the memory has a dozen skills with long summaries
- **THEN** the default reply holds every one of them and no `omitted`

#### Scenario: Pages that share only a word
- **WHEN** one word of a turn stands in many pages
- **THEN** the default reply leads to the pages that a reply of 6000 characters leads to

#### Scenario: The vault sets its own bound
- **WHEN** the vault's conventions file sets `standing_rules_max_chars`, also to 0
- **THEN** that value holds in the connector's reply too

## REMOVED Requirements

### Requirement: A recall without room for what it found is a refusal

**Reason**: a refusal left the agent without the memory that the recall had already found.

**Migration**: "No recall is refused for its size" replaces it. A caller that handled `RECALL_NEEDS_ROOM` gets an answer instead.
