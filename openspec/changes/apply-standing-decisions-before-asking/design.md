## Context

Claude Code calls `AskUserQuestion` when an agent wants the person to pick an option. The change first planned a `PreToolUse` hook that denies such a call when recall's `standing_rules` block holds a unit that bears on the question. A real-client test showed that a deny carrying a decision as its reason stops the question before the person sees it, and that the model applies the decision. It then failed its pre-registered real-model run (task 3.3): it fired on questions that no decision settled, well over its limit. It denies whenever the block holds units, and the block admits units that only share terms with the turn (`shares_turn_terms` is term overlap, not relevance). A deny after which the agent still asks, or applies a related decision, costs more than the question it saves. The hook was withdrawn; this document keeps the instruction and the follow-ups.

The recall-accuracy change (`serve-standing-rules`, capability `standing-rules`) serves the `standing_rules` block. This change does not read it.

Sources read for this design, from the primary-source roster's pick-by-problem row "Context is wrong, bloated, stale, or missing":

- Effective context engineering, on context that arrives at the moment of the action.
- Letta's split of memory use from memory generation, which is the split between this change and capture.

## Goals / Non-Goals

**Goals:**

- An agent recalls at each decision point, before it asks the person to choose, presents a plan, changes phase or stops, and applies a standing decision that settles a routine choice.

**Non-Goals:**

- A check on the question tool in any client. A check that decides from term overlap whether a decision settles a question failed its bar; a later one needs a relevance signal that the service judges, and its own real-model run.
- Saving a rule that the person states once as a standing unit (capture).
- Marking, serving and ranking standing units (recall accuracy).
- Recall latency (recall latency).

## Decisions

### 1. An instruction, not a gate

Setup's instruction file carries `DECISION_INSTRUCTION`, in the person's own words, at the levels that recall unprompted: before you ask me to choose, present a plan, move to a new phase or stop, recall what Evermatter holds on that decision; apply and cite one that settles a routine choice that can be undone, unless I said I am reconsidering it; tell me before acting against one; always ask about money, production, irreversible steps and anything made public. The agent judges whether a decision settles the choice and whether the choice is a reserved class; no word list decides either, and the person can correct the agent's call. At `off` and `light` the person asked for recall only on request, so their file does not ask for more.

The instruction file is the carrier that met the pre-registered reach bar, at one draw (task 3.4). Over three draws of the separating cases it recalled more often than the old instruction, but not on every draw. Both carriers ship: the bar the plan set before the run held, the reserved-step gain held on every draw, and a later relevance signal or the post-release rerun can withdraw either. This is a ruling the owner can contest. The `recall_context` description carries a shorter sentence, `STANDING_DECISION_LINE`, the same at every level. On its own it did not pass that bar (task 3.5); a description is read when the agent weighs the tool, not at every decision point. It stays because it is the only carrier for a client without the instruction file, and because its reserved-class clause kept the agent asking before a public step (task 3.5). The sentence lacks the "reconsidering" clause and the date: every request pays for each byte of the description, and both are in the instruction file.

The bootstrap does not carry the sentence today: the populated core at `balanced` sat 41 bytes over its hard ceiling with it. A later change that frees room in that core can add it.

### 2. Hosted chat clients

The hosted-client guides show the decision instruction for clients whose instruction fields have room, such as claude.ai. ChatGPT has two fields of 1,500 characters, and the skills and learning instructions (1,461) and the level block (up to 1,479) already fill them, so the data that Evermatter Home reads keeps the decision instruction out. That data is per level and shared by every assistant, so Home leaves it out for claude.ai too; the guides show it there. A ChatGPT user gets the request through the recall tool description once the ChatGPT app refreshes its tool list. Home's own sync maps the new guide block in a follow-up in Home's repository.

### 3. Session-start follow-ups

The batch also takes six non-blocking findings from the review of the session-start delivery change:

1. The cap fit counts the vocabulary delta.
2. The installer removes the session-start entry by script and flag, not by the whole command line.
3. The installer derives its entry timeouts from the hook's budget constants.
4. The earlier proposal's text matches what shipped.
5. The end-to-end evidence names its run.
6. The single-valued `render` variable goes.

## Risks / Trade-offs

- **An instruction may not change what an agent does.** The paired real-model run checks each carrier before release, and the design credits reach only to the carrier that passed the bar.
- **More recalls.** An agent that follows the instruction recalls once per decision point. Each recall costs a tool call and its tokens.
- **A wrong application.** An agent that applies a related decision instead of asking costs the person an undo. The sentence tells the agent to apply only a decision that settles the question.

## Proof plan

The workflow this alters is an agent reaching a decision point mid-session. The highest-level check is a paired real-model run in Claude Code with hooks disabled, on an invented project whose decisions are `[decision]` observations on compiled notes. Three arms isolate the carriers: the old code and instruction file, the new code and instruction file, and the new description with the old instruction file. Cases put each decision point after a first turn of work, with a settled case, an open question and a reserved step for each. A blind judge reads each transcript without the arm.

After release, the paired run repeats on the released package (task 4.3).
