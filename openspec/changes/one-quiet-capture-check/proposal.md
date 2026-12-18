## Why

Evermatter's Stop hook asks the agent to save durable material before a turn ends. Three faults make that check noisy.

- **Two copies run.** The hook installer registers the hooks in the client's settings. The Evermatter plugin registers them again. The client runs both copies, each with its own cooldown, so one turn can get two checks and one prompt can get two activation texts.
- **The check looks like a failure.** The hook continues the turn with `decision: "block"`. Claude Code shows that as "Stop hook reported a problem", although nothing failed.
- **It repeats on turns that no person started.** A background task that finishes starts a turn. When that turn pushes a commit, the check fires again, and the agent often answers only that there is nothing to save.

The check also names rules without saying where they come from, so a person cannot find or change them.

The decision is how one check reaches the agent quietly without losing the saves it prompts. A durable spec helps because two hooks, two installers and two clients must agree.

## What Changes

- **One copy.** A plugin copy of a hook does nothing for an event when the client's user settings already register the same Evermatter hook for that event.
- **No error on screen.** On Claude Code, the Stop hook sends its text through `hookSpecificOutput.additionalContext`. The turn still continues. Codex has no such channel and keeps `decision: "block"`.
- **Fewer checks.** A landing in a turn that the client itself started is remembered. The check runs at the end of the next turn that a person started. The episode ask keeps its own cadence on every turn, so unattended work is still recorded.
- **Named sources.** The check says which of its rules come from the person's capture setting and which come from the Evermatter skill. It tells the agent to end without mentioning the check when nothing is worth saving.

The default delivery stays `stop`. The `next-turn` setting, the landing detector, the cooldown and the levels do not change.

## Impact

- Spec: `agent-bootstrap-contract`.
- Code: the capture and retrieve hooks, and the generated plugin copies.
- Not covered: a plugin copy older than this change still runs beside the installed hooks until the plugin is updated or switched off.
