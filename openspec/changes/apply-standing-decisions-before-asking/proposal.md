## Why

A person states a decision once, such as "Remove the old network tool; the new one is the only private network on every machine". Later, an agent working on that subject asks the person to choose between the two tools. Memory held the answer, but it did not reach the agent when it built the question. The person then has to restate a decision that memory already keeps.

A `PreToolUse` check on `AskUserQuestion` was built and then withdrawn: it failed the pre-registered bar of task 3.3, with 10 wrong fires in 10 open-question runs, because it fired on term overlap. What remains is the instruction to recall before asking, and the session-start follow-ups.

Four things have to hold for the decision to reach the agent at that moment:

1. The decision is saved as a standing unit, with the unit it replaced.
2. Recall marks that unit as standing and serves it with its trail, ranked above incidental notes on the subject.
3. Recall finishes in time.
4. The agent recalls at the moment of decision.

Other changes own the first three: capture owns the first, recall accuracy the second and recall latency the third. This change owns the fourth, as an instruction only. A decision point is wider than a question: the agent also decides when it presents a plan, moves to a new phase or stops. It does not prevent the incident on its own; it closes the last step once the others land, for every client that reads the instruction.

## What Changes

- The `recall_context` tool description tells the agent to recall at each decision point: before it asks the person to choose, presents a plan, changes phase or stops. It applies and cites a standing decision that settles a routine choice, says so before acting against one, and always asks about money, production, irreversible or public steps. Every MCP client lists this description, including Codex, Devin and Cloud clients, which have no hook on their question tool.
- Setup's instruction file carries the same request in the person's own words at the levels that recall unprompted. The instruction file reaches every turn of a coding agent without a hook.
- The bootstrap no longer carries the sentence: the populated core at `balanced` has no room for it under its hard ceiling.
- The installer removes the question-check entry that an earlier build of this change wrote, so no settings file keeps an entry the hook no longer serves.
- Six follow-ups from the review of the session-start delivery change join this batch.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: the recall tool description tells an agent to consult standing decisions at each decision point.
- `guided-setup`: setup's instruction adds the decision instruction at the levels that recall unprompted.
- `retrieve-inject-hook`: the installer matches the retrieve hook's flagged entries by script and flag, and removes the retired question-check entry.

## Impact

- The client instructions, the retrieve hook and its installer.
- The instruction costs one sentence in the recall tool description, which every client receives with the tool list, and one paragraph in setup's instruction file. It adds no wait and no deny.
- The withdrawn check would have waited up to 7 s on each question and could have made the agent act on a related decision. Neither cost remains.
