## ADDED Requirements

### Requirement: The framing asks for a missing goal line

Besides what the framing requirement lists, a profiles block's `about` SHALL say that a lasting goal the person states for a served domain that no line holds is proposed as a line for the person to confirm, or else saved in that domain as that domain's capture value allows.

#### Scenario: A stated goal reaches curation
- **WHEN** the served `atlas` profile holds no line about offline use, the person says Atlas must always work offline and does not confirm a line now, and the capture value for `atlas` allows saving
- **THEN** the goal is saved as a preference or constraint unit in the `atlas` domain, and the next upkeep pass raises the `atlas` curation item naming it

#### Scenario: Capture off saves nothing
- **WHEN** the capture value for `atlas` is off
- **THEN** the agent may propose the line but saves nothing unasked
