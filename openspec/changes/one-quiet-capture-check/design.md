## Context

The Stop hook is enforcement only. The connected agent decides what to save, and clients without hooks get the same rules from the server.

## Decisions

### No run-time yield between copies

- Rejected: a plugin copy that yields when the user settings file registers the same hook. Claude Code can run a session without the user settings (`--setting-sources project`, SDK sessions), and the hook cannot see which sources a session loaded. Review reproduced a session where the plugin copy yielded to a settings copy that never ran, so the session got no Evermatter hook at all. A repeated check costs less than none.
- Deferred: a claim taken when a copy fires, keyed by session and turn, in a location both copies share. It works whatever settings a session loaded, but the plugin's data home is not shared with the settings copy. The later change weighs it against removal at install time.

Until then, a person who has both registrations switches one off in the client's configuration. The later change makes the installer remove the duplicate.

### Stop feedback uses the client's non-error channel

Claude Code documents `hookSpecificOutput.additionalContext` on Stop as non-error feedback that continues the conversation. Its changelog lists that output under 2.1.163. The hook reads the client version from the transcript's latest row that carries one, and compares it as numbers. At 2.1.163 or later it uses the channel. An older, absent or unreadable version keeps the block, because an older client could drop the text without a sign.

### Outside headless runs, the check fires when it did before

- Rejected: checking only turns that a person started. The transcript does not reliably say who started a turn: the mark is undocumented, has several values, and often lies outside the part of the transcript that the hook reads. Checks after unattended turns also prompt real saves.
- Rejected: a longer cooldown. It removes a material share of the checks, and a material share of the saves that follow them.
- Rejected: `next-turn` as the default. That was tried, and the count did not support it.

### A headless run asks nothing

The result of `claude -p` holds only the last message. A Stop that continues the turn makes the agent write one more, so the caller loses the answer it asked for. The client says in `CLAUDE_CODE_ENTRYPOINT` how it was started, and `sdk-cli` stands for `claude -p`. A program on the Agent SDK has another value there. It receives every message, so it keeps the checks.

Cost: nothing reminds the agent of such a run to save. The start instructions still tell it to. The variable `EVERMATTER_CAPTURE_NUDGE_HEADLESS` turns the checks on. A program on the Agent SDK that reads only the result text gets the closing line there, not the report. The hook cannot tell it from a program that shows every message, and a person sits in front of many of those. It can set `EVERMATTER_CAPTURE_NUDGE_DISABLE=1`.

Not covered:

- `claude -p` that is started from the shell of an editor, the desktop app or a program on the Agent SDK. The client replaces an inherited `cli` with `sdk-cli`, but it keeps other inherited values, so the hook takes the run for a person's session. A caller there can unset the variable first.
- `codex exec`. Whether it has the same fault was not tested.

Rejected:

- A text that asks the agent to repeat its answer. It costs the whole answer again, and the caller depends on the agent's obedience.
- Next-turn delivery. A headless run mostly has no next turn, so the reminder would be left for nobody.

### The text names its sources

The check says that the capture setting decides what to save, and that its listed rules are its own, kept from past save mistakes. The installed skill does not hold all of them, so the check does not name the skill as their source. It points at `memory_settings` for the setting and at `read_instructions` for the full contract. The check stays one short paragraph. The short text's ceiling rises from 320 to 365 bytes, and the MCP-mode check's from 470 to 545. No rule is dropped.

### A continued turn adds one short line

A client needs some text to end a turn, so "end without comment" alone leaves the agent to choose one, and it often repeats its answer or reports that it saved nothing. The hook therefore ends each text that continues a turn with one fixed line of at most 120 bytes: the answer already reached the person, so do what the text asks and close in at most one short line. The line is added where the turn is continued. A reminder that waits for the next prompt does not carry it, because there the person's new question needs a full answer.

Rejected: holding a due episode ask for one turn when a person typed the last message. Where a person types every turn, it only moves the ask, and a session that ends on that turn loses its recap.

## Risks

- Two registered copies still give two checks until the duplicate is removed. An installed copy older than this change can still show the error line until the installer updates it.
- The check's own rules disagree with the shipped skill twice: the skill gives conversation transcripts a home, and its supersession reference says a contradiction alone does not supersede a conclusion. This change does not settle either; it only stops naming the skill as the rules' source. A later change moves the incident rules into the served contract, so they have one home that the check can name.
- The text still appears on screen as "Stop hook says: …" each time the check fires. No documented field hides it while the agent still reads it.
- The agent may still comment that there is nothing to save. The text asks it not to, and cannot force it. Task 3.3 measures this, and the result is reported as found.
- The check still runs after unattended turns.

## Spec shape

Two long requirements are split into shorter ones, because the strict gate takes no new over-length text. The split keeps their rules, with one correction: the spec capped the MCP preamble at 90 bytes and told the agent to skip in silence, while the shipped text and its test use 190 bytes and tell the user that nothing is saved.
