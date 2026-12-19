## ADDED Requirements

### Requirement: The framing asks for a missing goal line

Besides what the framing requirement lists, a profiles block's `about` SHALL say that a lasting goal the person states for a served domain that no line holds is proposed as a line for the person to confirm; if the person goes on without confirming or declining it, it is saved on a compiled note whose `topics` hold that domain, in a listed category, as that domain's capture value allows. A declined line SHALL NOT be saved.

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
