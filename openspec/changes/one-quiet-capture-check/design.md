## Context

The Stop hook is enforcement only. The connected agent decides what to save, and clients without hooks get the same rules from the server.

## Decisions

### The plugin copy yields to an equal settings copy

Claude Code sets `CLAUDE_PLUGIN_ROOT` for a plugin's hook, so the hook knows that it is a plugin copy. It reads the client's user settings file and yields only when all of these hold for the same event:

1. A command runs the same Evermatter hook script, under its current or former name.
2. That script file exists.
3. The command selects `--activation-mode mcp`.

The third condition keeps a plugin copy from yielding to the older reminder, or to a copy that stays silent until the client restarts. In MCP mode that silence does not apply. In every other case, an unreadable settings file included, the plugin copy runs, because a repeated check costs less than no check.

One function holds this rule, and the three hooks call it.

- Rejected: a shared claim file that the first copy wins. Either copy could win, and an older one would decide the text.

### Stop feedback uses the client's non-error channel

Claude Code documents `hookSpecificOutput.additionalContext` on Stop as non-error feedback that continues the conversation. Its changelog lists that output under 2.1.163. The hook reads the client version from the transcript's latest row that carries one, and compares it as numbers. At 2.1.163 or later it uses the channel. An older, absent or unreadable version keeps the block, because an older client could drop the text without a sign.

### The check fires when it did before

- Rejected: checking only turns that a person started. The transcript does not reliably say who started a turn: the mark is undocumented, has several values, and often lies outside the part of the transcript that the hook reads. Checks after unattended turns also prompt real saves.
- Rejected: a longer cooldown. It removes a small share of the checks, and some of those prompt saves.
- Rejected: `next-turn` as the default. That was tried, and the count did not support it.

### The text names its sources

The check stays one short paragraph. Naming two sources raises the byte ceiling of the MCP-mode check from 470 to 520. No rule is dropped.

## Risks

- The text still appears on screen as "Stop hook says: …" each time the check fires. No documented field hides it while the agent still reads it.
- The agent may still comment that there is nothing to save. The text asks it not to, and cannot force it. Task 4.3 measures this, and the result is reported as found.
- The check still runs after unattended turns.

## Spec shape

Two long requirements are split into shorter ones, because the strict gate takes no new over-length text. The split keeps their rules, with one correction: the spec capped the MCP preamble at 90 bytes and told the agent to skip in silence, while the shipped text and its test use 190 bytes and tell the user that nothing is saved.
