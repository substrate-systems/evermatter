## Why

An agent can notice that a Records row is out of date, say so in its answer, and leave the row wrong. The next reader then gets the old value again. The capture rules tell an agent to save a corrected claim, but they do not say that a stale row is one.

## What Changes

- The always-loaded capture rules gain one sentence. When the person, or a note that the agent already read, shows a Records row out of date, the agent fixes the row and cites the source.
- The sentence tells the agent not to search for such a note, so it costs no extra reads.
- It follows the capture setting that the person chose. With capture off, nothing changes.

## Capabilities

### Modified Capabilities

- `agent-prominence-control`: one sentence on stale Records rows in the capture rules.

## Impact

- Code: `prominence.py`, in the two contracts that carry the capture rules and in the activation block.
- People: tracked lists stay correct after a newer note or a correction in conversation.
- Undo: remove the sentence.
