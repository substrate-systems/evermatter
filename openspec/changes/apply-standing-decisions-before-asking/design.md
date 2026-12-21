## Context

Claude Code calls `AskUserQuestion` when an agent wants the person to pick an option. The change first planned a `PreToolUse` hook that denies such a call when recall's `standing_rules` block holds a unit that bears on the question. A real-client test showed that a deny carrying a decision as its reason stops the question before the person sees it, and that the model applies the decision. It then failed its pre-registered real-model run (task 3.3): it fired on 10 of 10 open questions. It denies whenever the block holds units, and the block admits units that only share terms with the turn (`shares_turn_terms` is term overlap, not relevance). A deny after which the agent still asks, or applies a related decision, costs more than the question it saves. The hook was withdrawn; this document keeps the instruction and the follow-ups.

The recall-accuracy change (`serve-standing-rules`, capability `standing-rules`) serves the `standing_rules` block. This change does not read it.

Sources read for this design, from the primary-source roster's pick-by-problem row "Context is wrong, bloated, stale, or missing":

- Effective context engineering, on context that arrives at the moment of the action.
- Letta's split of memory use from memory generation, which is the split between this change and capture.

## Goals / Non-Goals

**Goals:**

- Every client is told to recall with the question as the turn before it asks the person to choose.

**Non-Goals:**

- A check on the question tool in any client. A check that decides from term overlap whether a decision settles a question failed its bar; a later one needs a relevance signal that the service judges, and its own real-model run.
- Saving a rule that the person states once as a standing unit (capture).
- Marking, serving and ranking standing units (recall accuracy).
- Recall latency (recall latency).

## Decisions

### 1. An instruction, not a gate

The `recall_context` tool description carries `STANDING_DECISION_LINE`: before you ask the person to choose, present a plan, change phase or stop, recall with that decision as the turn; apply and cite a standing decision that settles a routine choice, say so before acting against one, and always ask about money, production, irreversible or public steps. The agent judges whether a decision settles the choice and whether the choice is a reserved class; no word list decides either, and the person can correct the agent's call. Setup's instruction file says the same in the person's own words (`DECISION_INSTRUCTION`) at the levels that recall unprompted. That file is the one hookless carrier that reaches every turn of a coding agent; a tool description is read only when the agent considers the tool. The bootstrap does not carry the sentence: the populated core at `balanced` sat 41 bytes over its hard ceiling with it, and agents rarely read the bootstrap mid-session. The real-model run measures reach in Claude with hooks disabled, as a proxy for clients without hooks (task 3.4).

### 2. The retired entry is removed by script and flag

An earlier build of this change registered a `PreToolUse` entry for `AskUserQuestion`. The hook no longer serves its flag, and an unknown flag makes the hook exit without output, so a leftover entry would only start an interpreter on every question. Every install for Claude therefore removes an entry that runs the retrieve script with that flag, through the pruning that the other retired and mode-switched entries use. The flag stays in the table of flags that tell the retrieve script's entries apart, so no current entry replaces it by script name alone.

### 3. Session-start follow-ups

The batch also takes six non-blocking findings from the review of the session-start delivery change:

1. The cap fit counts the vocabulary delta.
2. The installer removes the session-start entry by script and flag, not by the whole command line.
3. The installer derives its entry timeouts from the hook's budget constants.
4. The earlier proposal's text matches what shipped.
5. The end-to-end evidence names its run.
6. The single-valued `render` variable goes.

## Risks / Trade-offs

- **An instruction may not change what an agent does.** The real-model run on the decided case, with hooks disabled, measures it before release.
- **A wrong application.** An agent that applies a related decision instead of asking costs the person an undo. The sentence tells the agent to apply only a decision that settles the question.

## Proof plan

The workflow this alters is an agent asking the person to choose. The highest-level check is the real-model regression case built on the observed incident, with the fixture's decision as a `[decision]` observation on a compiled note. A coding turn invites the choice. The run measures the instruction alone, in Claude with hooks disabled, on the decided case and on an open question on the same subject.
