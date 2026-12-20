## Why

A person states a decision once, such as "Remove the old network tool; the new one is the only private network on every machine". Later, an agent working on that subject asks the person to choose between the two tools. Memory held the answer, but it did not reach the agent when it built the question. The person then has to restate a decision that memory already keeps.

A `PreToolUse` check on `AskUserQuestion` was built and then withdrawn: it failed the pre-registered bar of task 3.3, with 10 wrong fires in 10 open-question runs, because it fired on term overlap. What remains is the instruction to recall before asking, and the session-start follow-ups.

Four things have to hold for the decision to reach the agent at that moment:

1. The decision is saved as a standing unit, with the unit it replaced.
2. Recall marks that unit as standing and serves it with its trail, ranked above incidental notes on the subject.
3. Recall finishes in time.
4. The agent recalls before it asks.

Other changes own the first three: capture owns the first, recall accuracy the second and recall latency the third. This change owns the fourth, as an instruction only. It does not prevent the incident on its own; it closes the last step once the others land, for every client that reads the instruction.

## What Changes

- The client instructions that every client reads tell the agent to recall with the question as the turn before it asks the person to choose. This is the only lever for every client, including Codex, Devin and Cloud clients, which have no hook on their question tool.
- The installer removes the question-check entry that an earlier build of this change wrote, so no settings file keeps an entry the hook no longer serves.
- Six follow-ups from the review of the session-start delivery change join this batch.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: the balanced recall contract and the recall tool description tell an agent to recall with the question before asking the person to choose.
- `retrieve-inject-hook`: the installer matches the retrieve hook's flagged entries by script and flag, and removes the retired question-check entry.

## Impact

- The client instructions, the retrieve hook and its installer.
- The instruction costs one sentence in the balanced contract and in the recall tool description. It adds no wait and no deny.
- The withdrawn check would have waited up to 7 s on each question and could have made the agent act on a related decision. Neither cost remains.
