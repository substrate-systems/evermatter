## ADDED Requirements

### Requirement: A hook without a REST lane reads the saved level from the agent's own bootstrap reply

When a client hook has no credentialed REST lane, the prompt hook SHALL read the newest `engagement` block from an Evermatter `read_instructions` tool result within a bounded tail of the client transcript. It SHALL store that level as the `hook_cadence` record only when its source is a saved preference, under the same precedence, expiry and clearing rules as a level from the session fetch.

#### Scenario: A Cloud hook runs at the saved level
- **WHEN** a Cloud hook has no REST lane, the person's saved level is `maximal`, and the agent's `read_instructions` reply in the transcript names `maximal` from a saved preference
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: A default level is never stored
- **WHEN** the newest `read_instructions` reply names a level whose source is the default or the configuration
- **THEN** the hook stores a `hook_cadence` record that names no level

### Requirement: Only the Evermatter server's own tool result supplies a level from the transcript

A hook SHALL accept an `engagement` block only from a tool result of the Evermatter server, never from user or assistant text.

#### Scenario: Text that imitates the block is ignored
- **WHEN** a user message or a page the agent quoted contains an `engagement` block naming `maximal`
- **THEN** the hook stores no level from it
