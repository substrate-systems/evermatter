## ADDED Requirements

### Requirement: An Evermatter tool result stores the saved level for the hooks

A `PostToolUse` hook matched to the Evermatter tools SHALL read the top-level `engagement` of a `read_instructions` or `memory_settings` result from the client's structured tool result. It SHALL store the level as the `hook_cadence` record only for a saved-preference source, with the same precedence and one-day expiry as a level from the session fetch. It SHALL NOT clear a stored level from a tool result.

#### Scenario: A Cloud hook runs at the saved level
- **WHEN** a Cloud hook has no REST lane, the person's saved level is `maximal`, and the agent's `read_instructions` result names `maximal` from a saved preference
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: A call from Codex code mode still counts
- **WHEN** the agent calls `read_instructions` from a Codex code-mode cell
- **THEN** the `PostToolUse` hook stores the saved level from the call's result

#### Scenario: A default or machine level stores nothing
- **WHEN** the result's `engagement` source is `default`, `config`, `env` or `preference:unavailable`
- **THEN** the hook leaves the stored record unchanged

### Requirement: Only a structured Evermatter tool result supplies the level

Within a conversation, a hook SHALL take a level only from the structured result of an Evermatter tool, never from transcript, user or assistant text. The environment, the configuration and the REST session fetch keep their places in the precedence.

#### Scenario: Text that imitates the block is ignored
- **WHEN** a user message, a page the agent quoted or a script's printed output contains an `engagement` block naming `maximal`
- **THEN** the hook stores no level from it

### Requirement: An Evermatter tool result records the agent's writes for the Stop hook

The `PostToolUse` hook SHALL record each successful Evermatter write and episode record in the session state that the Stop hook reads, so the capture reminder and the episode ask treat a write made from any calling mode as a write.

#### Scenario: A code-mode save quiets the capture reminder
- **WHEN** the agent saves a note from a Codex code-mode cell in a turn
- **THEN** the Stop hook of that turn does not ask for a capture check
