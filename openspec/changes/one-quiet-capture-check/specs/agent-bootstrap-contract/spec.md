## ADDED Requirements

### Requirement: One installed copy of a client hook answers each event

Where a client runs both a hook that the Evermatter plugin registers and the same Evermatter hook registered in the client's user settings, only the settings copy SHALL answer. The plugin copy SHALL exit without output for an event whose user settings entry runs the same hook. When the settings file is absent, unreadable or malformed, the plugin copy SHALL answer.

#### Scenario: Both copies are registered

- **WHEN** the user settings and the plugin both register the capture hook and a turn lands work
- **THEN** the agent receives one capture check, from the settings copy

#### Scenario: Only the plugin is installed

- **WHEN** the user settings register no Evermatter hook for the event
- **THEN** the plugin copy answers

### Requirement: Stop feedback is not shown as an error

Where an Evermatter Stop hook asks the agent to continue a turn, it SHALL use the client's documented non-error feedback channel when the client has one and its version is known to continue the turn. Otherwise it SHALL block the stop. This applies to the capture check, the episode ask and the candidate-coverage ask, and it changes neither when they fire nor their text.

#### Scenario: Claude Code shows the check as feedback

- **WHEN** the capture check fires on a Claude Code version known to continue on Stop feedback
- **THEN** the hook returns the check as `hookSpecificOutput.additionalContext`, the turn continues and no decision to block is returned

#### Scenario: A client without the channel still gets the check

- **WHEN** the capture check fires on Codex, or on a Claude Code version that is older or unknown
- **THEN** the hook blocks the stop with the same text

## MODIFIED Requirements

### Requirement: The client capture nudge fires on landings

Where a client hook enforces the capture contract, at every prominence level
below the most aggressive it SHALL send the per-turn capture reminder only when
the latest turn contains a landing or a hand-over. A landing is a shell command that did not fail and runs
`git commit`, `git push`, `git merge`, `git tag`, `yadm commit`, `yadm push`,
`gh pr create`, `gh pr merge` or `gh release create`. A hand-over is a call of Claude's `Write` tool that did not fail, whose written file name the turn's reply also names as a whole token. The detector SHALL match
parsed command words, not substrings of prose, SHALL recognise the Claude and
Codex transcript shapes, and SHALL NOT count a command that reports an explicit non-zero exit code or an error result. A command with no reported exit code, such as a Codex call that returned while the command was still running, counts. A dry run, a merge `--abort` or `--quit`, a push that deletes a remote ref, and a `git tag` that only lists, verifies or deletes are not landings.
A hand-over SHALL NOT count for the episode ask, which follows its own landing rule. The most aggressive level SHALL keep the reply-length gate. At every level the
reminder SHALL stay silent for a turn that already wrote to the knowledge base,
SHALL respect `stop_hook_active` and the cooldown, and the episode ask SHALL
follow its own landing rule.

Where the client's transcript marks the turn as started by a background task, the hook SHALL remember that the reminder is due and SHALL NOT send it on that turn. The next turn that the transcript does not mark so SHALL count as a landing turn. A successful write to the knowledge base SHALL clear the remembered reminder. A turn with no mark, or an unknown one, SHALL count as started by a person.

#### Scenario: A long reply without a landing is not nudged

- **WHEN** a turn at `balanced` ends with a long reply and its only commands are reads such as `git log` or `gh pr view`
- **THEN** the capture nudge does not fire

#### Scenario: A landing is nudged

- **WHEN** a turn at `balanced` runs `git push` successfully and wrote nothing to the knowledge base
- **THEN** the capture nudge fires, whatever the reply length

#### Scenario: A failed landing is not a landing

- **WHEN** the turn's `git push` reports an error or a non-zero exit code
- **THEN** the capture nudge does not fire

#### Scenario: The most aggressive level keeps the length gate

- **WHEN** a turn at `maximal` has a long reply and no landing
- **THEN** the capture nudge fires

#### Scenario: A file the reply hands over is nudged

- **WHEN** a turn at `balanced` writes a file with Claude's `Write` tool, names that file in its reply, runs no landing command and wrote nothing to the knowledge base
- **THEN** the capture nudge fires

#### Scenario: A file the reply does not name is not nudged

- **WHEN** a turn at `balanced` edits a file and its reply never names that file
- **THEN** the capture nudge does not fire

#### Scenario: An unattended landing is checked on the person's next turn

- **WHEN** a background task starts a turn at `balanced` that runs `git push` successfully and saves nothing, and the person's next turn lands nothing
- **THEN** the capture nudge does not fire on the first turn and fires once at the end of the second

#### Scenario: A save clears a remembered reminder

- **WHEN** a reminder is remembered and a later turn writes to the knowledge base before the person's next turn ends
- **THEN** the remembered reminder does not fire

### Requirement: Stop-hook blocks are one short paragraph

Where a client Stop hook blocks to ask for a capture or an episode record, the reason SHALL be one short paragraph, asserted by a byte ceiling per block. The capture check SHALL be the same short text on every fire, with no first-fire or post-compaction full text, and SHALL NOT carry the capture doctrine. It SHALL name the rules that prevent known incidents (the live-policy pointer, no transcripts, `replace_memory` supersedes a contradicted conclusion and, at once, advice the user says failed, stated intent to Planning and observed outcome to Records, transient code, test and CI output stays out, and nothing durable means stop).

The capture check SHALL name the source of each group of rules: the person's capture setting or the Evermatter skill. It SHALL tell the agent to end without mentioning the check when nothing is worth saving.

The capture check SHALL end with a pointer to the installed Exomem skill or compact bootstrap when the skill is unavailable. The agent SHALL reuse an already-held current operating contract. The pointer SHALL NOT require a vault copy of the shipped references.

The episode ask SHALL keep the `episode_memory` record call, the episode key and its do-nothing escape. When the hook runs against the native MCP connection, its preamble SHALL be one clause of at most 90 bytes that says to skip when Exomem is not connected or cannot capture and to bootstrap first if the contract is absent. Shortening a block SHALL NOT change when it fires.

#### Scenario: Every capture fire is the short check

- **WHEN** the capture check fires three times in one session, or fires after a compaction
- **THEN** each fire carries the same short check

#### Scenario: A block is short in MCP mode

- **WHEN** the capture check or the episode ask fires against the native MCP connection
- **THEN** the whole reason, preamble included, is within its byte ceiling and the preamble is at most 90 bytes

#### Scenario: The pointer reaches the rules

- **WHEN** an agent with only the MCP connection follows the capture check's pointer
- **THEN** compact bootstrap returns the portable operating contract without a vault reference read

#### Scenario: A current contract remains reusable

- **WHEN** the agent already holds the current operating contract or can read the installed Exomem skill
- **THEN** the capture check does not require another bootstrap or a vault reference read

#### Scenario: The person can find where a rule comes from

- **WHEN** the capture check is shown
- **THEN** each group of rules in it names the capture setting or the Evermatter skill as its source
