## ADDED Requirements

### Requirement: An Evermatter tool result stores the saved level for the hooks

A `PostToolUse` hook SHALL store the person's saved coding level as the `hook_cadence` record, with the one-day expiry of a level from the session fetch. It SHALL take the level from the `engagement` of a structured `read_instructions` result, whatever context the server placed the connection in, or from a coding level that a `memory_settings` call changed. Only a saved-preference source counts, and a tool result SHALL NOT clear a stored level.

#### Scenario: A Cloud hook runs at the saved level
- **WHEN** a Cloud hook has no REST lane, the person's saved level is `maximal`, and the agent's `read_instructions` result names `maximal` from a saved preference
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: A call from Codex code mode still counts
- **WHEN** the agent calls `read_instructions` from a Codex code-mode cell
- **THEN** the `PostToolUse` hook stores the saved level from the call's result

#### Scenario: A default or machine level stores nothing
- **WHEN** the result's `engagement` source is `default`, `config`, `env` or `preference:unavailable`
- **THEN** the hook leaves the stored record unchanged

#### Scenario: A connection in the conversation context
- **WHEN** the result's `engagement` has the context `conversation`, and its `preference` names `light` as the saved coding level with no operator override
- **THEN** the hook stores `light`, not the conversation's level

#### Scenario: The level changes during a conversation
- **WHEN** the agent sets involvement to `off` through `memory_settings` and the reply shows `off` in force for coding
- **THEN** the hooks resolve `off` from then on

#### Scenario: A settings call that changes no coding level
- **WHEN** a `memory_settings` call only shows the settings, changes the conversation level, resets a level or is refused
- **THEN** the hook leaves the stored record unchanged

#### Scenario: A Grok Build result
- **WHEN** Grok Build passes the result as its MCP output type with the text of a successful reply
- **THEN** the hook reads the level from that text, and an error variant, a cut payload or another output type stores nothing

### Requirement: A hook of a remote account never guesses the level

A hook in an edition of a remote account SHALL resolve the level from the environment, else from a stored level of the last day, else as unknown. With an unknown level the prompt hook SHALL serve the level-neutral activation text and the Stop hook SHALL ask for no save. Such a hook SHALL NOT fall back to `balanced` or to the configuration of the machine that it runs on. A local install and the packaged self-hosted archive SHALL keep the configuration and the default in their precedence.

#### Scenario: A day passes after the person saved off
- **WHEN** a person saved `off`, the stored level is older than a day, and a turn lands work in Codex
- **THEN** the prompt hook serves the level-neutral text, and the Stop hook asks for nothing

#### Scenario: No level was ever read
- **WHEN** a Cloud edition runs its first turn on a machine whose configuration file says `maximal`
- **THEN** the prompt hook serves the level-neutral text, and the Stop hook asks for nothing

#### Scenario: A local install
- **WHEN** hooks from `install-hook` hold no stored level and the configuration file says `light`
- **THEN** they act at `light`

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

#### Scenario: A refused or failed save is not a write
- **WHEN** the result of an Evermatter write is an error, or a successful call whose text is a refusal
- **THEN** the hook records no write
