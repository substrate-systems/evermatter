## ADDED Requirements

### Requirement: A decision the person replaces is superseded

The capture skill, its references and the capture check SHALL tell the agent that a decision, rule or plan that the person replaces is superseded on its own page with `add_observation` and `replaces`, and that a refuted claim keeps its verdict. The skill SHALL tell the agent to read `possible_supersedes` from the save's reply. The check SHALL name standing choices, not conclusions.

#### Scenario: A replaced choice is superseded

- **WHEN** the person replaces an earlier standing choice and the save's reply lists it in `possible_supersedes`
- **THEN** the agent writes the new choice with `add_observation` and `replaces` on that unit's page

#### Scenario: A refuted claim keeps its verdict

- **WHEN** the person shows that an earlier claim is false
- **THEN** the agent records the verdict on the claim and does not supersede it

### Requirement: The capture skill keeps a file's row and an event's named place

When a file shows a row of one of the person's collections, the capture skill SHALL tell the agent to find the collection with `query_records` and add the row in the same turn, whether the file goes through `save_evidence` or `save_source`. The server SHALL suggest no collection. A venue named for an event SHALL stay in the event's row, in a declared field or `new_fields`, or in the event's note line. The rules SHALL live in the capture skill, and the generated skill copies SHALL carry it.

#### Scenario: A photo that shows a row brings its row

- **WHEN** the person shares a photo of a meal and a meals collection exists
- **THEN** the agent finds the collection with `query_records` and adds the row in the same turn

#### Scenario: A named venue stays with its event

- **WHEN** the person tells the agent where an event took place
- **THEN** the venue lands in the event's row or note line, not only in the conversation

#### Scenario: The generated skill copies carry the rules

- **WHEN** the skill scaffold is regenerated for its packaged copies
- **THEN** every copy of the capture skill carries both rules, and the supersession reference carries the supersession rule
