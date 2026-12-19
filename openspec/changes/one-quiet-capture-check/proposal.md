## Why

Evermatter's Stop hook asks the agent to save durable material before a turn ends. Three faults make that check noisy or opaque.

- **Two copies run.** The hook installer registers the hooks in the client's settings, and an Evermatter plugin registers them again. The client runs both copies, each with its own cooldown. One turn can get two checks, and one prompt can get two activation texts.
- **The check looks like a failure.** The hook continues the turn with `decision: "block"`. Claude Code shows that as "Stop hook reported a problem", although nothing failed.
- **Its rules have no source.** The check names rules without saying where they come from, so a person cannot find or change them.

The decision is how one check reaches the agent without looking like an error, with no change to when it fires. A durable spec helps because several hooks, plugin packages and clients must agree.

## What Changes

- **One copy.** A plugin copy of an Evermatter hook exits without output when the user settings already register the same hook and run Evermatter's hooks against the native MCP connection.
- **No error on screen.** On Claude Code, the Stop hook sends its text through `hookSpecificOutput.additionalContext`. The turn still continues. Codex has no such channel and keeps `decision: "block"`.
- **Named sources.** The check says that the person's capture setting decides what to save, and that its other rules come from the Evermatter skill. It asks the agent to end without comment when nothing is worth saving.

When the check fires does not change: the landing detector, the cooldown, the levels, the episode cadence and the `next-turn` setting stay as they are.

## Impact

- Spec: `agent-bootstrap-contract`. The active change `replace-agent-tool-surface` also modifies "Stop-hook blocks are one short paragraph". The change that archives second refreshes its copy of that requirement first.
- Code: the capture, retrieve and continuation hooks, and the generated plugin copies.
- A plugin copy older than this change does not yield. Its owner updates it or switches it off.
