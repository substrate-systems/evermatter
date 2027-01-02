# Proposal

## Why

The Stop hook asks the assistant at the end of a turn whether something should be kept. Each ask costs one more turn, which reads the whole conversation again. In a session that runs for hours by itself, most turns start with a notification, a goal check-in or a message of another agent. They seldom hold anything to keep, and at the most aggressive level each of them may be asked after a minute.

## What Changes

- **A longer pause after turns that no person started.** While no person has written anything since the last ask, the next one waits at least 30 minutes. This holds for the capture check and for the episode ask.
- **A person's words bring the ordinary pause back.** They also do so when the turn that follows is not theirs.
- **Nothing changes where the hook cannot tell.** A client whose prompt hook leaves no mark keeps its pause. So does a person who set a pause.

## Capabilities

### Modified Capabilities

- `agent-bootstrap-contract`: the pause between two asks depends on whether a person wrote.

## Impact

One hook file and its packaged copies. What an assistant saves without being asked does not change. A save that only the ask brings about can come up to 30 minutes later, or at the person's next words. It does not come when the session ends before that.

Undo: revert the change, or set `EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC` and `EVERMATTER_EPISODE_ASK_COOLDOWN_SEC`. It changes no stored data.
