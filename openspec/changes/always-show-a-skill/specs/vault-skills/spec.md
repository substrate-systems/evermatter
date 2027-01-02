## ADDED Requirements

### Requirement: The owner can mark a skill as always shown

A skill page with `always-show: true` SHALL have the invocation mode `always`, unless another key or its status keeps it from being offered. Marked skills SHALL come in `always`, within 1200 characters, and a marked skill without room there SHALL stand first in the listing, which `always_advice` then says, with the call that lists it.

#### Scenario: A marked skill that is switched off

- **WHEN** a marked skill also has `disable-model-invocation: true` or a status that switches it off
- **THEN** no recall shows it

#### Scenario: More marked skills than `always` has room for

- **WHEN** the owner marks four skills and two of them fit
- **THEN** `always` holds two, the other two stand first in the listing, and `always_advice` says so

#### Scenario: A caller who cannot see the page

- **WHEN** a caller may not see a marked skill
- **THEN** the reply neither shows it nor says that one exists

### Requirement: Every recall shows the marked skills

`always` SHALL be sent with every recall, also when the listing is `unchanged`. A change to a marked skill SHALL change `generation`. `always_advice` SHALL say that these skills are marked for use unasked, within existing authority.

#### Scenario: A later turn of a conversation

- **WHEN** a caller that holds the listing sends a turn that names no skill
- **THEN** the listing comes back `unchanged` and the reply carries the marked skill with its reference

#### Scenario: A client whose hook injects the recall

- **WHEN** the hook renders a recall whose listing the client does not hold
- **THEN** the injected text has the marked skill with its reference

### Requirement: A short reply gives up the marked skills late and one at a time

A reply that is cut to its size SHALL give up the listing and the later finds before these, and a rule in force, a row whose title the message writes, a selected method and the first lead after them. It SHALL give these up one at a time, the last first. It SHALL NOT shorten its status or an agenda row to raise for them.

#### Scenario: A short reply to a message that names no skill

- **WHEN** the whole list does not fit the reply, and the message shares no word with the marked skill
- **THEN** the reply carries the marked skill with its reference, and `omitted` still names the skills list

#### Scenario: A size that holds the finds but no marked skill

- **WHEN** the reply has no room for a marked skill beside a rule in force and the first lead
- **THEN** the reply is the one that it would be without the mark

#### Scenario: The size holds only the status

- **WHEN** a caller asks for a size that holds the status of a recall and nothing more
- **THEN** the recall answers without the marked skill and is not refused because of it

## MODIFIED Requirements

### Requirement: The catalogue's listing does not depend on the turn

Whole items SHALL fit within `skills_max_chars`: skills before collections, each in name order, but marked skills without room in `always` before all others.
The listing, `omitted` and `generation` SHALL NOT depend on the turn.

#### Scenario: A catalogue that fits ignores the turn

- **WHEN** every visible item fits within `skills_max_chars`
- **THEN** the catalogue lists them all in fit order, whatever the turn touches

### Requirement: Maps responses carry a catalogue of skills and collections

Unless `EXOMEM_ACTIVATION_SKILLS=off`, each maps response SHALL carry `skills` with `state`, `generation`, `items` and `omitted`.
Each item SHALL carry `kind` (`skill` or `collection`), `name`, a `summary` and a `ref` that opens its page.
Skill items SHALL list visible skill pages not in `always`; collection items, visible Records collections by manifest title.
A summary SHALL be the first sentence of the description or manifest body, cut at a whole word to `skill_summary_max_chars`.

#### Scenario: A collection is listed beside the skills

- **WHEN** a vault holds two visible skills and one visible Records collection
- **THEN** the catalogue lists the two skills and then the collection, each with its kind, name, summary and ref

#### Scenario: Opening an item gives its full text

- **WHEN** the agent reads an item's `ref`
- **THEN** it receives the whole skill page or collection manifest, as a native skill load would

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, not the response's `max_chars`.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` with items or marked skills, `empty` without, `unchanged` when the caller holds the generation, `behind` when a propagation signal marks the rows or time ran out, `unavailable` when compilation fails; other context stays.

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
