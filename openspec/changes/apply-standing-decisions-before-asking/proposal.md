## Why

A person states a decision once, such as "MapLibre is the only map renderer; Leaflet is removed". Later, an agent building a map layer asks the person to choose between MapLibre and Leaflet. Memory held the answer, but it did not reach the agent when it built the question. The person then has to restate a decision that memory already keeps.

A `PreToolUse` check on `AskUserQuestion` was built and then withdrawn: it failed the pre-registered bar of task 3.3, with 10 wrong fires in 10 open-question runs, because it fired on term overlap. What remains is the instruction to recall before asking, and the session-start follow-ups.

Four things have to hold for the decision to reach the agent at that moment:

1. The decision is saved as a standing unit, with the unit it replaced.
2. Recall marks that unit as standing and serves it with its trail, ranked above incidental notes on the subject.
3. Recall finishes in time.
4. The agent recalls at the moment of decision.

Other changes own the first three: capture owns the first, recall accuracy the second and recall latency the third. This change owns the fourth, as an instruction only. A decision point is wider than a question: the agent also decides when it presents a plan, moves to a new phase or stops. The instruction does not save a decision or rank it; it closes the last step once the others land, for every client that reads it.

## What Changes

- Setup's instruction file asks, in the person's own words and at the levels that recall unprompted, for a recall at each decision point: before the agent asks the person to choose, presents a plan, changes phase or stops. The agent applies and cites a standing decision that settles a routine choice that can be undone, says so before acting against one, and always asks about money, production, irreversible or public steps. The instruction file reaches every turn of a coding agent without a hook. It met the paired run's pre-registered reach bar at one draw; over three draws of the separating cases it recalled more often than before, but not on every draw (task 3.4).
- The `recall_context` tool description carries the same request in one sentence. It is the only carrier for a client without setup's instruction file, such as ChatGPT, whose instruction fields have no room left. On its own it did not pass the reach bar; it is kept for its reserved-class clause (task 3.5).
- The hosted-client guides show the decision instruction for clients whose instruction fields have room.
- The bootstrap does not carry the sentence: the populated core at `balanced` has no room for it under its hard ceiling.
- Six follow-ups from the review of the session-start delivery change join this batch, among them installer matching by script and flag.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `agent-prominence-control`: the recall tool description tells an agent to consult standing decisions at each decision point.
- `guided-setup`: setup's instruction adds the decision instruction at the levels that recall unprompted.
- `retrieve-inject-hook`: the installer matches the retrieve hook's flagged entries by script and flag.

## Impact

- The client instructions, the retrieve hook and its installer.
- The sentence adds 283 characters to the recall tool description, which every client receives with the tool list. The paragraph adds 563 characters to setup's instruction file at `balanced` and `maximal`. An agent that follows them recalls more often: once per decision point. They add no hook wait and no deny; each recall is a tool call the agent waits on.
- The withdrawn check would have waited up to 7 s on each question and could have made the agent act on a related decision. Neither cost remains.
