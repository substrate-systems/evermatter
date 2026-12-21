## ADDED Requirements

### Requirement: A replaced standing choice is superseded on its own page

The agent SHALL preview a standing choice. One that replaces an earlier `standing` unit SHALL be written with `edit_note` `supersede_observation` on that unit's own page, in place of a new unit, with no new argument and no `supersedes` link. A replacement learned from a committed save's reply SHALL still be superseded there, and the note keeps its copy. Where the page is not writable or the replacement is unsure, the agent SHALL name the candidate to the person.

#### Scenario: A previewed decision is written as a supersession

- **WHEN** an agent previews a decision and the preview lists a decision unit in force on another page that the new one replaces
- **THEN** the agent calls `edit_note` with `supersede_observation` on the older unit's page, in place of a new unit
- **AND** recall serves the new rule with what it replaced, and not the old unit as in force

#### Scenario: A replacement learned after the save is still superseded

- **WHEN** a committed save's reply lists a decision that the new one replaces
- **THEN** the agent supersedes the older unit on its own page
- **AND** the note that the save produced keeps its copy of the rule

#### Scenario: An unwritable page leaves the choice to the person

- **WHEN** the earlier unit sits on a Source or on a page that the caller cannot write
- **THEN** the agent names the candidate to the person and writes no edge

#### Scenario: An unsure replacement is named, not written

- **WHEN** the agent is unsure that the new rule replaces the old one
- **THEN** the agent names the candidate to the person and leaves both in force

### Requirement: A save of a standing choice lists the earlier ones still in force

When a `create_note` or `add_observation` save's category carries the registry trait `standing`, its reply SHALL list up to three earlier `standing` units in force on pages that share a domain, project or topic with the save, as `possible_supersedes`, each with a reference and one line, ranked by retrieval. A `preview` of the save SHALL return the same list without writing. A save with no domain, project or topic SHALL get none. No code SHALL name a category in place of the trait.

#### Scenario: A newer decision lists the older one

- **WHEN** an agent saves a decision on a domain for which an earlier decision is in force on another page of that domain
- **THEN** the reply carries `possible_supersedes` with that decision's reference and one line
- **AND** the earlier decision stays in force until the agent supersedes it

#### Scenario: A preview lists the candidates and writes nothing

- **WHEN** an agent previews a decision on a domain with an earlier decision in force on another page
- **THEN** the preview carries `possible_supersedes` with that decision
- **AND** nothing is written

#### Scenario: A save with no shared subject lists nothing

- **WHEN** an agent saves a decision with no domain, project or topic
- **THEN** the reply carries no `possible_supersedes`

#### Scenario: A save without the standing trait lists nothing

- **WHEN** an agent saves a fact whose category lacks the `standing` trait
- **THEN** the reply carries no `possible_supersedes`

#### Scenario: The list is bounded and holds only what is in force

- **WHEN** four earlier decisions on the shared subject are in force and one is already superseded
- **THEN** `possible_supersedes` holds at most three, none of them the superseded one

#### Scenario: Two decisions that both hold are left alone

- **WHEN** the agent receives `possible_supersedes` and the new decision does not replace the old
- **THEN** the agent supersedes nothing and both stay in force

### Requirement: A file save names the collection its row may belong to

The `save_evidence` reply SHALL name at most one collection the file may hold a row for, as `record_candidates`, with the line "If the file shows a row for this collection, add it now with add_record". A collection with `claims` SHALL be chosen by `collection_claims.route`. An automatic collection, which declares none, SHALL be matched by title and field names through the same normaliser and coverage floor. The higher match SHALL win; no match names none. No list of kinds SHALL live in code.

#### Scenario: A meal photo names the collection whose claims match it

- **WHEN** an agent saves a photo with a description of a meal and a meals collection declares claims that match it
- **THEN** the reply carries `record_candidates` naming that one collection and the line to add the row now

#### Scenario: An automatic collection is matched by its title and fields

- **WHEN** an agent saves a file and an automatic collection that the agent created has a title and field names that match it above the coverage floor
- **THEN** the reply carries `record_candidates` naming that collection

#### Scenario: The higher match wins

- **WHEN** a collection with claims and an automatic collection both match the file
- **THEN** the reply names only the one with the higher score

#### Scenario: A file that matches nothing names none

- **WHEN** an agent saves a file that matches no collection's claims, title or field names above the floor
- **THEN** the reply carries no `record_candidates`
