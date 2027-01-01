## Why

Evermatter's Stop hook asks the agent to save durable material before a turn ends. Five faults make that check noisy, opaque or harmful.

- **Two copies run.** The hook installer registers the hooks in the client's settings, and an Evermatter plugin registers them again. The client runs both copies, each with its own cooldown. One turn can get two checks, and one prompt can get two activation texts.
- **The check looks like a failure.** The hook continues the turn with `decision: "block"`. Claude Code shows that as "Stop hook reported a problem", although nothing failed.
- **Its rules have no source.** The check names rules without saying where they come from, so a person cannot find or change them.
- **It draws a second answer.** The person already has the reply when the hook continues the turn. The agent often repeats it, or reports that there was nothing to save.
- **It costs a headless run its answer.** The result of `claude -p` holds only the last message. A turn that goes on after its report returns one more line instead of the report.

The decision is how the check reaches the agent without looking like an error, and what it says about where its rules come from, with no change to when it fires outside headless runs. A durable spec helps because the hook, its plugin packages and the clients must agree.

## What Changes

- **No error on screen.** On Claude Code, the Stop hook sends its text through `hookSpecificOutput.additionalContext`. The turn still continues. Codex has no such channel and keeps `decision: "block"`.
- **A headless run keeps its answer.** In `claude -p` the hook asks nothing. A caller that wants the checks sets `EVERMATTER_CAPTURE_NUDGE_HEADLESS=1`. A program on the Agent SDK receives every message and keeps the checks. One that reads only the result text can set `EVERMATTER_CAPTURE_NUDGE_DISABLE=1`.
- **Named sources.** The check says that the person's capture setting decides what to save, and that its other rules are its own, kept from past save mistakes. It names `memory_settings`, where the setting lives, and `read_instructions`, which returns the full operating contract. It asks the agent to end without comment when nothing is worth saving.
- **One short line at most.** Every text that continues a turn ends by saying that the answer already reached the person, and that the agent closes in at most one short line.

Out of scope: the second copy. The hook cannot tell which settings sources a session loaded, so a copy that yields at run time can leave a session with no Evermatter hook at all. Until a later change makes the installer remove the duplicate, a person with both registrations switches one off in the client configuration.

Outside headless runs, when the check fires does not change: the landing detector, the cooldown, the levels, the episode cadence and the `next-turn` setting stay as they are.

## Impact

- Spec: `agent-bootstrap-contract`. The active change `replace-agent-tool-surface` also modifies "Stop-hook blocks are one short paragraph". The change that archives second refreshes its copy of that requirement first.
- Code: the capture hook and the generated plugin copies.
