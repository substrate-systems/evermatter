# Tasks

## 1. Implementation

- [x] 1.1 Check selected methods first and keep the checked prefix on a guard deadline. Treat a deadline in `_current_methods`, `_revalidate` and compile's catch-all as a deadline, never a reset. Log kept and found counts.
- [x] 1.2 Build positions directly after task context.
- [x] 1.3 Add the `task_refresh` next-action state with its stage-based trigger, bounded `say`, arguments, precedence, hook-door text and `search_memory` fallback, and log the call's trigger.
- [x] 1.4 Add child spans to the carry and the task-context sub-lanes.
- [x] 1.5 Retry a failed method-unit warm when the lexical catalogue reports ready.

## 2. Proof

- [x] 2.1 Cover the design's test cases through recall.
- [ ] 2.2 Run the before-and-after real-model check on the subscription.
- [ ] 2.3 Compare 7 days of real recalls before and after release on the activation log.

## 3. Delivery

- [x] 3.1 Update the tool description and the shipped skill to say what `task_refresh` asks, and add the user note.
- [ ] 3.2 Complete two independent review passes and CI, publish through the ordinary release, and verify the published wheel.
- [ ] 3.3 Sync and archive the change after the live comparison. First carry the wording that `serve-current-records-at-decision-time` adds to the vault-skills requirement "The catalogue's turn points the agent at it" into this change's MODIFIED block.
