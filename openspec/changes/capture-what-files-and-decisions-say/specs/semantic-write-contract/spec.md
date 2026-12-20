## ADDED Requirements

### Requirement: A replaced standing choice is superseded on its own page

A standing choice that replaces an earlier `standing` unit SHALL be superseded with `edit_note` `supersede_observation` on that unit's own page. The save SHALL add no argument and no `supersedes` link. A note that the save produces SHALL link to the replacing unit and hold no second copy. Where the page is not writable for the caller, or the replacement is unsure, the agent SHALL name the candidate to the person.

#### Scenario: A newer decision supersedes the older unit on its page

- **WHEN** an agent saves a decision that replaces a decision unit in force on another page
- **THEN** the agent calls `edit_note` with `supersede_observation` on the older unit's page
- **AND** recall serves the new rule with what it replaced, and not the old unit as in force

#### Scenario: The note links to the replacing unit

- **WHEN** the save also produces a note
- **THEN** the note links to the replacing unit and holds no second copy of the rule

#### Scenario: An unwritable page leaves the choice to the person

- **WHEN** the earlier unit sits on a Source or on a page that the caller cannot write
- **THEN** the agent names the candidate to the person and writes no edge

#### Scenario: An unsure replacement is named, not written

- **WHEN** the agent is unsure that the new rule replaces the old one
- **THEN** the agent names the candidate to the person and leaves both in force

### Requirement: A save of a standing choice lists the earlier ones still in force

When a `create_note` or `add_observation` save's category carries the registry trait `standing`, its reply SHALL list up to three earlier `standing` units in force on pages that share a domain, project or topic with the save, as `possible_supersedes`, each with a reference and one line, ranked by retrieval. A save with no domain, project or topic SHALL get none. No code SHALL name a category in place of the trait.

#### Scenario: A newer decision lists the older one

- **WHEN** an agent saves a decision on a domain for which an earlier decision is in force on another page of that domain
- **THEN** the reply carries `possible_supersedes` with that decision's reference and one line
- **AND** the earlier decision stays in force until the agent supersedes it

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

### Requirement: A file save lists the collections its row may belong to

The `save_evidence` reply SHALL list up to three collections that share the save's domain or project, ranked by how well their description and fields match the file's description, as `record_candidates`, with the line "If the file shows a row for one of these, add it now with add_record". A save with no domain or project SHALL get none. No list of kinds of file or row SHALL live in code.

#### Scenario: A meal photo lists the meals collection in its domain

- **WHEN** an agent saves a photo with a description of a meal and a domain, and a meals collection shares that domain
- **THEN** the reply carries `record_candidates` naming that collection and the line to add the row now

#### Scenario: A save with no domain or project lists nothing

- **WHEN** an agent saves a file with neither a domain nor a project
- **THEN** the reply carries no `record_candidates`

#### Scenario: A collection outside the domain is not listed

- **WHEN** a collection matches the description but shares neither the save's domain nor its project
- **THEN** the reply does not list it
