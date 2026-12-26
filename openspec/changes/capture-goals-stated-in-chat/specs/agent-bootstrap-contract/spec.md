## MODIFIED Requirements

### Requirement: The capture predicate covers what the person says about themselves, whatever the task

The agent SHALL save lasting personal facts at their true strength in the same turn under `proactive_capture`, whatever the task.
These include aims, priorities, relationships, belongings and history useful later.
For a missing goal on a served profile, `domain-profiles` governs when to save.
Save named relationships on the unique matching Entity. Leave incidental associations and momentary reactions unwritten as `durable-personal-baseline-capture` requires.

#### Scenario: A durable statement in passing is saved whatever the task

- **WHEN** a session's task is operational, such as coordinating other sessions or watching CI, and the person mentions in passing that a colleague they know built a tool with a partner, and that they think they started their current project in the spring
- **THEN** under `silent` the agent saves both statements in that turn, the second attributed to the person with its hedge, and under `advisory` it offers the save in one line
- **AND** it saves the relationship on the colleague's Entity when one resolves uniquely, without being asked
- **AND** the agent judges what counts; no word list or detector decides it

#### Scenario: A momentary reaction about a person stays unwritten

- **WHEN** the person says during an operational task that a colleague's new dashboard looks great today
- **THEN** the agent performs no durable write for that reaction

#### Scenario: An offer takes precedence over same-turn automatic capture

- **WHEN** the person states a lasting goal missing from a served profile alongside a separate durable personal fact under silent capture
- **THEN** the agent saves the separate fact in that turn and offers the goal line without saving the goal
