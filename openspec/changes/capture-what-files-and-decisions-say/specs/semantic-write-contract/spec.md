## ADDED Requirements

### Requirement: A replaced standing choice is superseded on its own page

The agent SHALL save a standing choice and read `possible_supersedes` in the reply. When the new choice replaces a listed `standing` unit, the agent SHALL write the replacement with `edit_note` `supersede_observation` on that unit's own page, with no new argument and no `supersedes` link. The saved note keeps its copy. Where the page is not writable or the replacement is unsure, the agent SHALL name the candidate to the person.

#### Scenario: A saved decision is superseded on the earlier page

- **WHEN** an agent saves a decision and the reply lists a decision unit in force on another page that the new one replaces
- **THEN** the agent calls `edit_note` with `supersede_observation` on the older unit's page, in place of a new unit
- **AND** the note that the save produced keeps its copy of the rule
- **AND** recall serves the new rule with what it replaced, and not the old unit as in force

#### Scenario: An unwritable page leaves the choice to the person

- **WHEN** the earlier unit sits on a Source or on a page that the caller cannot write
- **THEN** the agent names the candidate to the person and writes no edge

#### Scenario: An unsure replacement is named, not written

- **WHEN** the agent is unsure that the new rule replaces the old one
- **THEN** the agent names the candidate to the person and leaves both in force

### Requirement: A save of a standing choice lists the earlier ones still in force

A `create_note` or `add_observation` save whose category has the `standing` trait SHALL list, as `possible_supersedes`, up to three in-force `standing` units on pages sharing a domain, project or topic, strongest match first, with a reference and one line each. Only a caller from whom nothing can be withheld gets the list. A non-empty list SHALL come with a `next_action` that says what to do with it. A reading that did not cover the subject SHALL say so in `warnings`, never as an empty list.

#### Scenario: A newer decision lists the older one

- **WHEN** an agent saves a decision on a domain for which an earlier decision is in force on another page of that domain
- **THEN** the reply carries `possible_supersedes` with that decision's reference and one line
- **AND** the earlier decision stays in force until the agent supersedes it

#### Scenario: A non-empty list says what to do with it

- **WHEN** a save's reply lists at least one candidate
- **THEN** its `next_action` says to supersede a replaced candidate on its own page with `edit_note` `supersede_observation`, or to name the candidate to the person when unsure which
- **AND** a reply with no list carries no such step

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

#### Scenario: A queued save still gets its list

- **WHEN** a standing save is answered with a busy-intake receipt
- **THEN** `possible_supersedes` was computed at call time and the reply carries it

#### Scenario: A rule line holding a credential is blocked

- **WHEN** an earlier decision on the shared subject holds a credential-shaped token
- **THEN** the list shows that line as blocked, as recall's standing rules do, and never the token

#### Scenario: A subject larger than one reading says so

- **WHEN** the shared subject holds more pages than one reading covers
- **THEN** the reply carries a warning that the earlier choices were only partly checked, or not checked
- **AND** it does not carry an empty list as if none existed

#### Scenario: Two decisions that both hold are left alone

- **WHEN** the agent receives `possible_supersedes` and the new decision does not replace the old
- **THEN** the agent supersedes nothing and both stay in force

### Requirement: The earlier-choice list neither delays a save nor reveals a withheld page

The reading for `possible_supersedes` SHALL end within its own time limit, whether or not the call carries a deadline. A page that changed since the subject index was last brought up to date is part of the subject. A caller from whom a page could be withheld SHALL get the not-checked warning and no list, whatever the subject holds. A resend of a save that the server holds SHALL get the not-checked warning and no list.

#### Scenario: A slow reading ends with the warning

- **WHEN** the reading of a subject takes longer than its time limit
- **THEN** the save goes on, and its reply says that the earlier choices were not checked or only partly checked

#### Scenario: A restricted caller cannot tell a withheld subject from an empty one

- **WHEN** a caller from whom a page could be withheld saves or previews a decision on a domain that holds a visible decision, on one that holds only withheld pages, and on one that holds no page
- **THEN** each reply carries the same not-checked warning and no `possible_supersedes`

#### Scenario: A decision saved a moment ago is listed

- **WHEN** an agent saves a second decision on a domain before the subject index holds the first
- **THEN** the reply lists the first, or carries the partly-checked or not-checked warning

#### Scenario: A replayed save does not list itself

- **WHEN** a client sends a save of a decision again, whether the first send landed, waits, or landed with a receipt that does not say so yet
- **THEN** the reply carries the not-checked warning and no `possible_supersedes`, so it never names that save's own rule
- **AND** the first send's reply carries the list, also when it cannot confirm the save yet
