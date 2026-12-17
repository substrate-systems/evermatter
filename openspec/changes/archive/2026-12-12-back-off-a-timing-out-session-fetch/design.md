## Context

The session-context fetch has a budget of 0.8 s for discovery and the request together. On a slow service the request can outlast that budget. The hook abandons it at the deadline and writes no state from it. The hook persists the continuity token only from an answer that arrived inside the budget. A service that stays slower than the budget therefore never gets a warm request, and every prompt waits the full budget for nothing.

On an install whose service answers the empty-turn request slower than the budget, native session context does not arrive at all: every try times out. No change owns this yet, and it is deferred. `bound-request-latency-across-surfaces` bounds activation latency, but its texts do not name the hook's session fetch, and its warm activation bar is above this hook's budget, so meeting that bar alone would not bring the blocks back. The fix needs either an empty-turn answer inside the hook's budget or a hook that keeps a late answer for the next prompt.

## Decisions

### The fetch backs off after two timeouts in a row

The hook keeps one small state file per session next to the continuity token: the count of consecutive `timeout` outcomes and the time of the last one. After two in a row, a prompt sends no request for one minute after the last timeout, then tries once. Each further timeout doubles the pause, up to ten minutes. An answer inside the budget ends the run, whatever the answer says: a usable one, an abstention, a refusal or a missing lane. A prompt that skips logs `session=skipped` and otherwise behaves as a timeout, so it carries the activation text alone.

- The hook contacts only the first credentialed lane. After HTTP 400 it retries once without repository and workspace identity within the same deadline. The prompt thread records the timeout count after the join. The worker writes no state.
- A record dated in the future (a clock set back) holds nothing, so a clock change cannot freeze the fetch.
- A lifecycle event clears the file with the rest of the session's activation state. A compaction therefore grants two fresh tries.
- A hook that cannot reach the state keeps the earlier behaviour: it fetches on every prompt.

The pause starts short because a session whose first two fetches time out never held the blocks. A service that is only briefly slow, such as one starting cold, reaches the session within a minute or two. A service that stays slow costs about three more waits in the first quarter of an hour, then one per ten minutes. Two timeouts, one minute and ten minutes are judgement, not measurement: two keeps one stray slow answer from pausing a session, and ten minutes bounds what a recovered service waits.

The back-off removes the wait and nothing else. On a service that stays slower than the budget, the map, stance and skills blocks still do not arrive, because each try times out as well.

Rejected: raising the budget. A slower prompt on every turn is the cost being removed, and the service is slower than any budget a prompt can afford. Rejected: one record for the whole machine. A slow service is the likely cause, but the state of a session's token is per session, and a second owner for a machine-wide record adds a lock for a saving of two timeouts per session. Rejected here: keeping a late answer for the next prompt. It would bring the blocks to a slow install, but it needs state written after the deadline, which the fetch rules out today. That is its own design decision.

### The footprint script models native mode

`scripts/context-footprint.py` modelled only the reminder mode. It now also prints what the prompt hook adds in native mode, from the hook's own activation text, for each level. The session-context blocks are left out of that figure.

### The once-per-session activation text was compared and not adopted

This change first also sent the native activation text in full only on a session's first prompt and after a compaction, with a short recall pointer and the capture sentence on every other prompt. That cadence changes what the agent holds on late turns, so it was gated on a real-model comparison. The bar was set before the counted run, after a design critic and before the pilot:

- Three invented long-session cases, of 27 to 28 turns, with pasted working material and late turns whose right reply depends on a stored specific that the person does not ask for.
- Base: the hooks of `origin/main`, which send the full text on every prompt. Candidate: the cadence. Actor `claude-sonnet-5-5`, native MCP hooks, three draws per case.
- Primary measure: a blind reply judge's verdict on those late turns. The judge was not checked against items with known verdicts. Bar: the lower end of the paired 95% interval of (candidate - base) above -0.10.

The run did not meet the bar. A comparison of this size cannot tell a small loss from none, so the run does not show the cadence safe. Every prompt keeps the full text. A later attempt needs many more draws, or a different margin, set before it runs.

## Risks

- **A pause hides a recovered service.** Bounded at ten minutes, and at one minute after the first pause.
- **The back-off does not bring the session blocks to a slow service.** See the Context and the back-off decision.

## Proof plan

The back-off is deterministic. The hook with a scripted service shows two timeouts then no request, one try after the first pause, a doubled pause after a further timeout, and an answer between two timeouts keeping the fetch going. A real `PreCompact` through the checkpoint script ends the pause, and a future-dated record holds nothing. Those tests prove it, and no real-model run gates it, because the activation text the agent receives is unchanged.
