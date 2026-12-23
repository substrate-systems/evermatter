## ADDED Requirements

### Requirement: A helper's report that the work rests on is kept

A report file that a helper agent or a workflow run hands to the active agent SHALL be kept as exact bytes when the work rests on it, also when the user never sees the file. This is an exception to the rule that a candidate which is never handed to the user stays ephemeral. It SHALL NOT cover a file inside a git working tree. It SHALL obey the `proactive_capture` disposition. The skill's engagement reference SHALL state it.

#### Scenario: A helper's report is kept

- **WHEN** a helper agent writes a report file into a plain folder, names it to the active agent, and the active agent bases a conclusion on it
- **THEN** the active agent keeps the report's exact bytes as a Source or Evidence, under `proactive_capture`

#### Scenario: A helper's scratch file causes no write

- **WHEN** a helper agent leaves a temporary file that no conclusion rests on
- **THEN** the active agent does not keep it

#### Scenario: A helper's file in a repository stays there

- **WHEN** a helper agent writes a file inside a git working tree
- **THEN** the active agent does not keep it under this requirement

#### Scenario: A report that could not be kept is named

- **WHEN** the service refuses to store a helper's report and the retry fails too
- **THEN** the active agent tells the user which file is not kept
