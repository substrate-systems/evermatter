## ADDED Requirements

### Requirement: The framing asks for a missing goal line

For a lasting goal the person states or defends that a served profile lacks, `about` SHALL ask the agent to offer exact words.
Even under silent capture, wait for a later user message before saving automatically. Never save a declined line.
If the person moves on, save only as the domain allows, on a compiled note with the domain in `topics` and a listed category.
An explicit save request follows existing write rules immediately.

#### Scenario: The person has a chance to decline

- **WHEN** the person states a missing goal in passing under silent capture
- **THEN** the agent offers the exact line and saves neither a note nor a profile change for that goal in that turn

#### Scenario: The person asks to save directly

- **WHEN** the person explicitly asks the agent to save a goal without asking again and the write is allowed
- **THEN** the agent saves it in that turn without asking for confirmation of the offer

#### Scenario: A stated goal reaches curation
- **WHEN** the served `atlas` profile holds no line about offline use, the person says Atlas must always work offline and goes on without confirming or declining the offered line, and the capture value for `atlas` allows saving
- **THEN** the goal is saved as a unit of a curation-mapped category on a compiled note whose `topics` hold `atlas`, and the next upkeep pass raises the `atlas` curation item naming it

#### Scenario: Capture off saves nothing
- **WHEN** the capture value for `atlas` is off
- **THEN** the agent may propose the line but saves nothing unasked

#### Scenario: A declined line is not saved
- **WHEN** the agent proposes an `atlas` line and the person declines it
- **THEN** nothing is saved and no curation item is raised for it

### Requirement: The framing lists the categories that curation reads

The sentence SHALL list the categories that profile curation reads in this vault. A restricted caller's `about` SHALL leave out the save and those categories.

#### Scenario: The vault's own category is listed
- **WHEN** a vault maps its own category `house_aim` to a role that curation reads, and the owner's recall serves a profile with lines
- **THEN** `about` lists `house_aim`, and a restricted caller's `about` does not
