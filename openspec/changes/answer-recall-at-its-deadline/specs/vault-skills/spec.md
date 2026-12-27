## ADDED Requirements

### Requirement: A listing that the deadline cut says so

When the request deadline passed before each skill and collection was decided, `skills.state` SHALL be `behind`, with a note that time ran out and items may be missing. The block SHALL NOT be `unchanged` and its generation SHALL NOT be held. The note SHALL give no count, and a refusal that only the deadline caused SHALL NOT be kept for a later request.

#### Scenario: Time runs out in the middle of the listing

- **WHEN** the deadline passes after half of the collections were decided
- **THEN** the block lists those that were admitted, its state is `behind`, and its note says that items may be missing

#### Scenario: The next request has time

- **WHEN** the same caller recalls again and every item is decided in time
- **THEN** the block is complete and `ready`

#### Scenario: A caller who may not see every skill

- **WHEN** the deadline cuts the listing of a restricted caller
- **THEN** the note is the same whether or not a hidden skill exists

## MODIFIED Requirements

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, not the response's `max_chars`.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` with items, `empty` without, `unchanged` when the caller holds the generation, `behind` when a propagation signal marks the rows or time ran out, `unavailable` when compilation fails; map, stance and turn context stay available.

#### Scenario: A vault sets its own catalogue bounds

- **WHEN** a vault's activation-conventions override sets `budgets.skills_max_chars` and `budgets.skill_summary_max_chars`
- **THEN** the catalogue fits within that size and cuts each summary at that length, and a vault with no override keeps 8000 and 200

#### Scenario: A vault's skills are all listed under the shipped bound

- **WHEN** a vault with no override holds 25 visible, live skills, each with a 200-character summary and none with a `when_to_use` line, and two collections
- **THEN** the catalogue lists all 25 skills with their summaries before any collection

#### Scenario: A when_to_use line counts in the same bound

- **WHEN** a vault with no override holds live skills whose lines each carry a `when_to_use` of the summary's length
- **THEN** the catalogue fits fewer skills with their summaries than it does without that line, and names the rest

#### Scenario: An invalid bound keeps the shipped value

- **WHEN** an override sets a bound that is not a whole number inside its range
- **THEN** the shipped value applies and `generation.conventions_findings` names the rejected bound

#### Scenario: The first turn of a conversation receives the catalogue

- **WHEN** a caller with no continuity token activates context in a vault with three visible skills
- **THEN** `skills.state` is `ready` and the block lists three items in name order

#### Scenario: A later turn does not repeat an unchanged catalogue

- **WHEN** the caller's continuity token records the current catalogue generation
- **THEN** `skills.state` is `unchanged`, the block carries the generation and no items, and it spends no catalogue allowance

#### Scenario: A listing that may miss a skill write is behind

- **WHEN** the stored rows may not show a skill write that Evermatter committed before the request, because its fold failed or waits, a skill page is still owed to the catalogue, or a store-mode request stopped waiting for a queued `SKILL.md` derivation
- **THEN** `skills.state` is `behind`, the block lists the stored rows with a `note`, and it is never `unchanged`

#### Scenario: An edited skill reaches the next turn

- **WHEN** a skill's description changes through Evermatter after the caller received the catalogue, and the change's fold has completed
- **THEN** the next response carries a new generation and the full current catalogue
