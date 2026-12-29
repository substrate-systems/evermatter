## MODIFIED Requirements

### Requirement: A short reply keeps the turn's own skills while they fit after the leads

Without room for the catalogue, a compact reply SHALL keep in `turn_items`, while they fit, the turn's items: those the engine named, then, within `skills_turn_max_chars`, those whose page it reached or that share its words. From the default size, it SHALL name others to an unrestricted caller, within 600 characters or `skills_names_max_chars`. `note` SHALL count the rest and how to find them. `turn_items` SHALL yield before what the turn reached and before `user_summary` or `limits` shorten.

#### Scenario: Names cost no find

- **WHEN** a reply has no room for the catalogue
- **THEN** it holds as many finds, rows and rules, and as much of each save notice, as it would without the names

#### Scenario: A listed skill fits the turn

- **WHEN** the owner asks about a price in lower case, one of many listed skills is about prices, and the reply has no room for the list
- **THEN** `turn_items` holds that skill with its `ref`, and `note` counts the others that the reply does not name

#### Scenario: A fitting skill and a lead do not both fit

- **WHEN** a reply has room for the leads or for an own item, but not for both
- **THEN** it holds the leads, and its summary and limits are those of the same packet without own items

#### Scenario: A fitting skill is known by name only

- **WHEN** the catalogue could give a fitting skill by name alone
- **THEN** `turn_items` holds its kind and name, and `names_advice` says how to open it

#### Scenario: No skill fits the turn

- **WHEN** no listed or named item fits the turn
- **THEN** below the default size, and for a caller with limited access, the block holds the count and the two calls, and from the default size up the names that fit their bound, the count and the search call

#### Scenario: Skills without a description
- **WHEN** a reply of the default size to a caller from whom nothing can be withheld has no room for the skills' lines
- **THEN** it names them, and one of the names opens the skill in `read_page`

#### Scenario: A skill in a closed folder

- **WHEN** a skill lies in a folder that the owner set to `excluded`, and any caller, the owner too, sends a default recall
- **THEN** the reply neither names nor counts it

#### Scenario: The vault turned the names of skills off
- **WHEN** the vault sets `skills_names_max_chars` to 0 and a compact connector recall of the default size has no room for the list
- **THEN** the reply names no skill outside `turn_items`, and the note counts them

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, and SHALL NOT reduce the response's `max_chars`.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` with items, `empty` without, `unchanged` when the caller holds the generation, `behind` when a propagation signal marks the rows, `unavailable` when compilation fails; map, stance and turn context stay available.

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

- **WHEN** the stored rows may not show a skill write that Evermatter committed before the request, because its fold failed or waits, a skill page is still owed to the catalogue, or a store-mode request stopped waiting for a queued `SKILL.md` derivation, and the caller may see that page outside the `excluded` folders
- **THEN** `skills.state` is `behind`, the block lists the stored rows with a `note`, and it is never `unchanged`

#### Scenario: An edited skill reaches the next turn

- **WHEN** a skill's description changes through Evermatter after the caller received the catalogue, and the change's fold has completed
- **THEN** the next response carries a new generation and the full current catalogue

## ADDED Requirements

### Requirement: The note about a late skills list follows what the caller may see

The note that the list of skills may be behind SHALL count only skill pages that the caller may see outside the `excluded` folders. When the release rules cannot decide a page for a restricted caller, a deleted page included, that page SHALL NOT count.

#### Scenario: A withheld skill was just written
- **WHEN** a skill page that a restricted caller may not see waits to enter the list
- **THEN** the caller's reply equals the reply without that page, and the owner's reply has the note

#### Scenario: A skill in a closed folder was just written
- **WHEN** a skill page in an `excluded` folder waits to enter the list
- **THEN** no reply has the note for it, the owner's included

### Requirement: The release check decides every skill that the list rests on

On every surface, the terminal egress check SHALL decide each skill and collection that the skills block describes, names or counts, and each that an `unchanged` block stands for. When one of them may no longer be released, the block SHALL be `unavailable` and hold no item, name or count.

#### Scenario: A counted skill is withheld before the reply leaves
- **WHEN** the block counts a skill that it does not name, and that skill may no longer be released when the terminal check runs
- **THEN** `skills.state` is `unavailable` and the block holds no item and no count
