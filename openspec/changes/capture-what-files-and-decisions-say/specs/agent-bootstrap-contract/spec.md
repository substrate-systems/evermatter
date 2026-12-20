## ADDED Requirements

### Requirement: A decision the person replaces is superseded

The capture skill, its references and the capture check SHALL tell the agent that a decision, rule or plan that the person replaces is superseded on its own page with `edit_note` `supersede_observation`, and that a refuted claim keeps its verdict. The check SHALL name standing choices, not conclusions. The agent SHALL name the candidate to the person when that page is not writable or the replacement is unsure.

#### Scenario: A replaced choice is superseded

- **WHEN** the person replaces an earlier standing choice and the save's reply lists it in `possible_supersedes`
- **THEN** the agent supersedes that unit on its own page with `supersede_observation`

#### Scenario: A refuted claim keeps its verdict

- **WHEN** the person shows that an earlier claim is false
- **THEN** the agent records the verdict on the claim and does not supersede it

### Requirement: The capture skill keeps a file's row and an event's named place

When a file shows a row that one of the person's collections expects, the capture skill SHALL tell the agent to add the row in the same turn, using `record_candidates` where the `save_evidence` reply lists it. A venue named for an event SHALL stay in the event's row, in a declared field or `new_fields`, or in the event's note line. Every generated copy of the skill SHALL carry both rules.

#### Scenario: A photo that shows a row brings its row

- **WHEN** the person shares a photo of a meal and the reply lists their meals collection in `record_candidates`
- **THEN** the agent adds the row in the same turn

#### Scenario: A named venue stays with its event

- **WHEN** the person tells the agent where an event took place
- **THEN** the venue lands in the event's row or note line, not only in the conversation

#### Scenario: The generated skill copies carry the rules

- **WHEN** the skill scaffold is regenerated for its packaged copies
- **THEN** every copy carries both rules and the supersession rule
