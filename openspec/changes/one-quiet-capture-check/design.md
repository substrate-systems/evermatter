## Context

The Stop hook is enforcement only. The connected agent decides what to save, and clients without hooks get the same rules from the server. This change must not reduce what is saved.

## Decisions

### The plugin copy yields to the settings copy

The plugin copy knows it is one, because its registration passes `--hook-home-env CLAUDE_PLUGIN_DATA`. It reads the client's user settings file and looks for a command that runs the same Evermatter hook script under the same event. If it finds one, it exits without output.

- The settings copy wins because the installer updates it with each release. A plugin copy updates on the marketplace's schedule.
- An unreadable or malformed settings file means "not registered", so the copy runs. A repeated check costs less than no check.
- Rejected: a shared claim file that the first copy wins. The older copy would win at random, and its text would be the one shown.

### Stop feedback uses the client's non-error channel

Claude Code documents `hookSpecificOutput.additionalContext` on Stop as non-error feedback that continues the conversation. `--client claude` selects it. Codex documents only the block.

An older Claude Code that does not know the field would drop the check without a sign. The hook therefore keeps the block unless the transcript's client version is at least the oldest version on which the new field was seen to continue the turn. An absent or unreadable version keeps the block.

### A client-started turn remembers its landing

Claude Code records `origin.kind` on the message that starts a turn. `task-notification` marks a turn that a finished background task started. The field is not documented, so an absent or unknown value counts as a person's turn, which is today's behaviour.

On a `task-notification` turn the hook applies every gate, then sets a per-session flag in place of the check. The next turn that a person started counts as a landing turn when the flag is set. A successful save clears the flag.

- Rejected: checking only turns that a person started, and forgetting the others. Unattended work lands most commits, and its checks prompt real saves.
- Rejected: moving the check to the next prompt by default. That was already tried as `next-turn`, and the count did not support it.

### The text names its sources

The check stays one short paragraph under its byte ceiling. Each group of rules is followed by its source: the person's capture setting, which `memory_settings` reads, or the Evermatter skill.

## Risks

- A session that ends with no further turn from a person loses the remembered check. The episode ask still covers it, when it is due.
- A prompt that another program types into the terminal is recorded as a person's. The hook cannot tell them apart, and does not guess from the text.
