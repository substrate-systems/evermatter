## ADDED Requirements

### Requirement: One installed copy of a client hook answers each event

Where a plugin and the client's user settings both register the same Evermatter hook for an event, the plugin copy SHALL exit without output and without changing state when the settings command's script exists and the settings run the prompt hook against the native MCP connection. The capture hook's own settings command SHALL select that connection too. In every other case, including an absent, unreadable or malformed settings file, the plugin copy SHALL answer.

#### Scenario: Both copies are registered

- **WHEN** the user settings run the capture hook against the native MCP connection, an Evermatter plugin registers it too, and a turn lands work
- **THEN** the agent receives one capture check, from the settings copy

#### Scenario: The settings copy is not equal

- **WHEN** the settings command's script is missing, or the settings do not select the native MCP connection
- **THEN** the plugin copy answers

#### Scenario: A resumed session gets its continuation text once

- **WHEN** both copies register the continuation hook, the settings run the prompt hook against the native MCP connection, and a session resumes
- **THEN** only the settings copy answers, and the plugin copy writes no state

#### Scenario: Only the plugin is installed

- **WHEN** the user settings register no Evermatter hook for the event
- **THEN** the plugin copy answers

### Requirement: Stop feedback is not shown as an error

Where an Evermatter Stop hook continues a turn, it SHALL use the client's documented non-error feedback channel when the client's version is known to support it, and SHALL otherwise return a decision to block. The channel SHALL NOT change when the capture check, the episode ask or the candidate-coverage ask fires, or its text.

#### Scenario: Claude Code shows the check as feedback

- **WHEN** the capture check fires on a Claude Code version that supports Stop feedback
- **THEN** the hook returns the check as `hookSpecificOutput.additionalContext`, returns no decision to block, and the turn continues

#### Scenario: A client without the channel still gets the check

- **WHEN** the capture check fires on Codex, or on a Claude Code version that is older or unknown
- **THEN** the hook returns a decision to block with the same text

### Requirement: The capture check names its rules and their sources

The capture check SHALL name the rules that prevent known incidents: no transcripts, a contradicted conclusion or advice the user says failed is superseded at once, intent goes to Planning and outcomes to Records, transient code, test and CI output stays out. It SHALL say that the person's capture setting decides what to save and that the other rules come from the Evermatter skill. It SHALL ask the agent to end without comment when nothing is worth saving.

#### Scenario: The person can find where a rule comes from

- **WHEN** the capture check is shown
- **THEN** it names the capture setting and the Evermatter skill as the sources of its rules

### Requirement: The capture check points at rules the agent can read

The capture check SHALL carry a pointer to the installed Evermatter skill, or to compact bootstrap when the skill is unavailable. The agent SHALL reuse an already-held current operating contract. The pointer SHALL NOT require a vault copy of the shipped references.

#### Scenario: The skill is not installed

- **WHEN** an agent without the installed skill follows the pointer
- **THEN** compact bootstrap returns the portable operating contract

### Requirement: Stop feedback tells the user when nothing can be saved

When the Stop hook runs against the native MCP connection, its text SHALL start with a preamble of at most 190 bytes. The preamble SHALL tell the agent to tell the user that nothing is saved when Evermatter is not connected or cannot capture, and to read the operating contract first when it is absent. The episode ask SHALL keep the record call, the episode key and its do-nothing escape.

#### Scenario: Evermatter is disconnected

- **WHEN** the capture check or the episode ask fires and Evermatter is not connected
- **THEN** its text tells the agent to say that nothing is saved and how to reconnect

### Requirement: The reminder delivery setting resolves in one order

The delivery setting SHALL resolve from the environment variable `EVERMATTER_CAPTURE_NUDGE_DELIVERY`, then from the key `capture_nudge_delivery` of the machine config file, then default to `stop`. The first layer that sets a value decides. Any value other than `next-turn` SHALL mean `stop`.

#### Scenario: The environment decides over the config file

- **WHEN** the environment variable is `stop` and the config file says `next-turn`
- **THEN** the reminder is delivered at the stop

### Requirement: A deferred reminder keeps every gate

In `next-turn` mode the Stop hook SHALL apply every gate of the per-turn reminder, including the landing or length gate, the knowledge-base write gate, `stop_hook_active` and the cooldown. It SHALL then record the cooldown, log `nudge deferred` and leave a pending marker for the session beside its cooldown stamp. If it cannot write the marker, it SHALL continue the turn as in `stop` mode.

#### Scenario: A gated turn defers nothing

- **WHEN** `next-turn` is set and a landing turn already wrote to the knowledge base
- **THEN** no pending marker is written

### Requirement: A pending reminder is delivered once

On the session's next prompt the UserPromptSubmit hook SHALL add the pending reminder to its `additionalContext`, whatever its own gates decided, then delete the marker and log `nudge delivered`. It SHALL drop a marker older than six hours without delivering it. A failure to read or delete the marker SHALL NOT fail the prompt hook. Both hooks SHALL resolve the same state directory for each client.

#### Scenario: An unreadable marker does not fail the prompt

- **WHEN** the pending marker cannot be read at the session's next prompt
- **THEN** the prompt hook finishes without the reminder


## MODIFIED Requirements

### Requirement: Stop-hook blocks are one short paragraph

Where a client Stop hook continues the turn, on any channel, to ask for a capture or an episode record, the text SHALL be one short paragraph, asserted by a byte ceiling per text. The capture check SHALL be the same short text on every fire, with no first-fire or post-compaction full text, and SHALL NOT carry the capture doctrine. Shortening a text SHALL NOT change when it fires.

#### Scenario: Every capture fire is the short check

- **WHEN** the capture check fires three times in one session, or fires after a compaction
- **THEN** each fire carries the same short check

#### Scenario: A block is short in MCP mode

- **WHEN** the capture check or the episode ask fires against the native MCP connection
- **THEN** the whole reason, preamble included, is within its byte ceiling and the preamble is at most 190 bytes

#### Scenario: The pointer reaches the rules

- **WHEN** an agent with only the MCP connection follows the capture check's pointer
- **THEN** compact bootstrap returns the portable operating contract without a vault reference read

#### Scenario: A current contract remains reusable

- **WHEN** the agent already holds the current operating contract or can read the installed Exomem skill
- **THEN** the capture check does not require another bootstrap or a vault reference read

### Requirement: The client capture reminder can be delivered on the session's next prompt

Where a client hook sends the per-turn capture reminder, a delivery setting SHALL choose when the reminder reaches the agent. The value `stop` SHALL continue the turn with the reminder. The value `next-turn` SHALL leave the reminder for the session's next prompt and SHALL NOT continue the turn. The episode ask and the candidate-coverage ask SHALL continue the turn in both modes.

#### Scenario: A deferred reminder arrives on the next prompt

- **WHEN** `next-turn` is set and a turn at `balanced` runs `git push` successfully and wrote nothing to the knowledge base
- **THEN** the turn ends and the session's pending marker exists
- **AND** the session's next prompt carries the capture reminder in its `additionalContext`, even when the prompt is too short for the retrieval hook to answer

#### Scenario: A deferred reminder is delivered once

- **WHEN** the prompt after a deferred reminder has carried it
- **THEN** the pending marker is gone and the following prompt carries no capture reminder

#### Scenario: A stale reminder is dropped

- **WHEN** a pending marker is more than six hours old at the session's next prompt
- **THEN** the prompt carries no capture reminder and the marker is deleted

#### Scenario: The episode ask still blocks

- **WHEN** `next-turn` is set and the episode ask is due on a Stop
- **THEN** the turn continues with the episode ask and no pending marker is written

#### Scenario: The default stays stop

- **WHEN** no delivery setting is present, or its value is not `next-turn`
- **THEN** a landing turn continues with the capture reminder

#### Scenario: A reminder that cannot be deferred still arrives

- **WHEN** `next-turn` is set and the pending marker cannot be written
- **THEN** the turn continues with the capture reminder
