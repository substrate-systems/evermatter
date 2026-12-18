## ADDED Requirements

### Requirement: The report counts extension reads

Each `resources/read` of a skill's `SKILL.md` through the MCP skills extension SHALL record one invocation row with the time, principal, binding and the skill's ref, apart from the served-context rows.
The report SHALL count these rows as `extension_reads`. It SHALL report this count separately from observed use.

#### Scenario: An extension read is counted

- **WHEN** a client reads `skill://plan-a-trip/SKILL.md` once
- **THEN** the report counts one `extension_reads` row for `plan-a-trip`

### Requirement: The report states what the service cannot see

The report's meaning SHALL say that the service cannot see a skill that the client loads from its own skill folder, or a client's cached copy of an extension skill.
The report SHALL NOT claim that a read belongs to the conversation that a serving reached, because no key reaches both the recall and the read.

#### Scenario: The meaning names the client-skill limit

- **WHEN** the owner reads the report
- **THEN** its meaning says that the client's own skills are invisible to the service
