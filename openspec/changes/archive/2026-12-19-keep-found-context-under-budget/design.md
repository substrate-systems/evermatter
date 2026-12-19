# Design

## Context

- **The guard on a deadline.** The final guard rechecks task context in `context_task.guarded` (`context_task.py:1039`). On the call deadline, which it allows to run one second past the request deadline (`:286-296`), it returns `empty("partial", reset=True)` (`:1070-1075`). That drops leads it already rechecked, and forces a method reset.
- **The owner's path.** `_current_methods` swallows `TaskDeadline` as `methods=None` (`:216-221`). That makes the held-method check fail (`:410-412`), and the guard takes the mismatch branch (`:1063-1065`). The result is the same reset, unlabelled as a deadline.
- **Check order.** The guard checks candidates before methods (`:1051`). The compile seats selected methods first, so no retrieval lead takes their room (`:916-925`).
- **Block order.** Positions read only task context's reach (`commands.py:8403-8409`) and exclude stance and profile pages themselves (`positions.py:175-181`). Yet they run after profiles and skills (`context_views.py:1635-1680`). The map must come first, because the slice reads its compiled world and the guard releases task context only beside the map record (`egress.py:4586-4598`).
- **Next action.** Its states are fixed prose (`read_next_action.py:16`, `:151-181`), with `say` capped at 240 characters (`:12`). The hook shows the server's `say` whenever one is sent (`_hooks/exomem_retrieve_nudge.py:2200, 2921, 3097`), falling back to a generated table. The hook keeps the continuity token per session and never shows it to the agent.
- **Compile on a deadline.** Compile's `_revalidate` treats every exception, including `TaskDeadline` from `_deadline_check`, as invalidation and resets (`context_task.py:311-312`, `:486-495`), against its own comment that budget must not reset held methods (`:773-774`). Its catch-all also resets for a budget exception escaping discovery (`:999-1003`).
- **`trigger=task_refresh` already exists.** It is a public mode for a new subject without a new user message. Resolution reads `conversation.focus` (`server.py:1079-1080`, `working_set.py:5454-5468`).
- **The carry already stops.** It stops at the request deadline (`working_set_runtime.py:2020-2046`). Its lock waits and readiness checks can finish after that (`lexstore.py:330-331`). It runs on unresolved turns, beside resolved anchors and as a band rival (`working_set.py:5668-5684`, `:6201-6242`). Its live cost relative to its reserve is not yet attributed to its parts.
- **The method-unit warm.** It fails while the lexical catalogue is stale after a cutover, and is never retried (`warmup.py:418-448`).

## Decisions

1. **The guard keeps a checked prefix on the deadline only.**
   - **Check order.** The guard checks in compile's allocation order: selected methods first, then each lead in rank order followed by its own methods.
   - **What a deadline keeps.** When the deadline stops it, the block keeps every item whose check already passed, recomputes its generation for that subset, sets its state to `partial`, and adds `{role: task_context, reason: budget}` to `missing`. The block keeps the reset value that compile gave it.
   - **The owner's path.** It treats `TaskDeadline` in `_current_methods` as a deadline, not a mismatch.
   - **Compile.** `_revalidate` treats `TaskDeadline` as a deadline. Held methods it could not check stay in continuity, unchecked, and the next call rechecks them. `missing` gains the budget reason, and nothing resets.
   - **Compile's catch-all.** For `TaskDeadline` and `BudgetExhausted` only, it returns an empty `partial` block with no reset, and the reach records the budget reason rather than a lane failure. So a deadline never resets on any path.
   - **What still withholds.** A version mismatch, missing record, failed admission or any other error keeps today's behaviour: the whole block is withheld, with a reset.
   - **Logging.** The guard logs `kept` and `found` counts.
2. **Positions run right after task context**, before profiles and skills. Map and stance stay first, because the slice and the guard depend on the map.
3. **A `task_refresh` next-action state.**
   - **When it fires.** The request budget skipped or truncated one of these stages: `working_set.task_context` or any of its sub-stages except `task_context_links`, `working_set.positions` or `working_set.profiles`. A links-only cut leaves the leads served and does not fire it. A character-allowance cut never fires it, because a refresh at the same size cannot fix that. A cut recall that found no lead and kept nothing earlier points at `search_memory` instead, because a second recall can run out of time at the same place and a search is a shorter call.
   - **What it says.** `say` names the cut blocks, as "task context", "positions" or "topic profiles", and up to three resolved subject titles. If the text would pass the 240-character cap, it drops subjects first.
   - **Its arguments.** `tool` is `recall_context`, and `args` carries `trigger: task_refresh`, the same turn, and `conversation.focus` built from resolved anchor titles. With no resolved anchor, focus is omitted. `args` carries no continuity token, because the reply's final token is set after the next action is attached; `say` tells the agent to pass the reply's continuity.
   - **The hook door.** On a call through the REST or hook door, the server sends a subject-free `say` that does not mention continuity, because the hook holds the token itself. The generated fallback table gets the same text.
   - **The refresh itself.** A refresh is the existing mode, unchanged. If a refresh is cut again, the next action is `search_memory` with the subjects as the query, or the turn when no subject resolved.
   - **Precedence.** Below `index_warming` and any `method_reset`. Above `review_due`, `method_selected`, `skill_check`, `task_read` and `slice_empty`.
4. **Measure before changing any stop.** Child spans time the carry's lock wait, readiness check and query, and the task-context entries scan and method search. The next change chooses stops from what these show.
5. **Retry the method-unit warm.** A failed warm registers one retry, which runs when the lexical catalogue next reports ready.

Deferred to later changes, each needing its own evidence:
- stops inside the carry and task discovery;
- holding the skills catalogue between calls;
- a skills budget gate;
- the REST door's guard overruns;
- calls that run past the client timeout;
- a budget abstention before the map, which still gets no next action.

## Scale

- **Added work.** The kept prefix adds none. The reorder moves work and adds none. The spans add timing only. A refresh is the existing mode, called at most once after a cut reply.
- **Live proof.** The activation log gains the call's `trigger`. Over 7 days before and after release, the comparison reports three things:
  - the share of real recalls whose task context or positions were cut;
  - the guard's kept-of-found counts;
  - how often a refresh returned the cut context, and how often it was cut again.

  It excludes the uptime canary by its regular call rhythm, and is split by whether the call overlapped another recall.

## Release and undo

- **Release.** The ordinary release.
- **Undo.** A revert. The new next-action state is additive.
- **Review.** The final egress guard is a fragile surface, so the review applies the risk lens with two passes.

## Proof

1. **Tests through recall:**
   - a deadline during the guard keeps the checked items, selected methods first, with no reset on the owner's path or a restricted path;
   - a deadline during compile's revalidation keeps unchecked held methods in continuity, without a reset, and the next call rechecks them;
   - a budget exception reaching compile's catch-all gives an empty partial block, no reset, and positions report the budget reason;
   - a version mismatch still withholds the block and resets;
   - positions are served when profiles exhaust the budget;
   - a cut reply gives `task_refresh` with the right blocks, subjects and arguments;
   - a size cut does not give `task_refresh`;
   - a cut refresh gives `search_memory`;
   - a reset outranks `task_refresh`;
   - a hook-door call gets the subject-free text with no continuity instruction;
   - the warm retry fires when the catalogue reports ready.
2. **A real-model check on the subscription, before and after:** agents receive cut replies with today's `skill_check` and with `task_refresh`, including hostile cases (a cut reply with no resolved subject, and a cut refresh). The check passes when the agent fetches the cut context more often with `task_refresh`, and never loops.
