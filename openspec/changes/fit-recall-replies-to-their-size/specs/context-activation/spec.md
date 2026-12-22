## ADDED Requirements

### Requirement: The default connector reply fits the size asked for

The JSON text that the connector returns for a default `activate_context` call SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, also one that the transport adds after the tool returns. This bound comes after each block's own bound. A reply that already fits SHALL be unchanged, byte for byte. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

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

- **WHEN** the whole reply is shorter than `max_chars`
- **THEN** the caller gets the same text as before this bound existed

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds the whole released packet

### Requirement: The fit reads only the released packet

The connector SHALL fit the packet that the serving engine released, after the terminal filter and before the transport. It SHALL use the packet's wire fields and SHALL need no other state of the engine.

#### Scenario: Two engines release the same packet

- **WHEN** two engines release equal packets for one call
- **THEN** the fitted replies are equal

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL drop the general skills list, the map, the standing preferences and the saving policy before the rows, positions and leads, and those before the rules in force and the pages that the message names. A list SHALL shorten from its end and never inside an item. Rows SHALL shorten by whole collections. Room that a dropped block leaves SHALL go back to the blocks dropped before it, the most wanted first.

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list, the map, the preferences and the policy are cut, and the named pages and the rules in force stay

#### Scenario: A large block leaves room

- **WHEN** the reply drops the saving policy and the preferences that were dropped before it now fit
- **THEN** the reply holds the preferences

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `store`, the abstention, the caller's unsettled saves and an order to discard held skills. It MAY shorten them only when the turn's material would otherwise get no room: first the agenda to its counts, cut rows and unchecked coverage, then `limits` and `next_action`, then the summary and the thread, then the list of cut blocks.

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** it does not count the agreed follow-ups, whose rule on when to raise them left with their part

#### Scenario: The status does not fit

- **WHEN** even the shortest status is longer than `max_chars`
- **THEN** the reply is the refusal `RECALL_NEEDS_ROOM` with the store block and a retry at the default size, or in full detail when that size was already asked for

### Requirement: A cut reply says what it left out

`omitted` SHALL name each block that the reply holds in part or not at all. `user_summary` SHALL say that the reply was cut, and `limits` SHALL say that missing material may still be in memory and how to get it. When the saving policy was cut, `limits` SHALL say to read the settings before an unasked save. No sentence SHALL claim content that was cut, and `next_action` SHALL NOT point at a block that the reply no longer holds.

#### Scenario: The rows were cut

- **WHEN** a reply that said it holds every row of a collection loses those rows
- **THEN** `limits` says instead to query the records before relying on them

#### Scenario: The list that the next step names was cut

- **WHEN** `next_action` points at a block that the reply no longer holds
- **THEN** it names a step for what the reply still holds, or a new recall with more room

### Requirement: Only what a reply holds counts as delivered

The continuity token SHALL NOT attest a block that the reply cut, and the served-context row SHALL describe only what the reply holds. A notice that comes once SHALL count as given only when the reply holds it. A refusal delivers nothing and SHALL leave no served-context row.

#### Scenario: The next call sends the cut block

- **WHEN** a reply cut the map and the caller returns its token
- **THEN** the token does not name the map's generation, so the next recall does not call the map unchanged

#### Scenario: A vocabulary notice did not fit

- **WHEN** a reply has no room for a new vocabulary notice
- **THEN** the notice is still owed to that conversation
