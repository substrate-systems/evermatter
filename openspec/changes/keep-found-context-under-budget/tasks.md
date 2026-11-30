# Tasks

## 1. Implementation

- [ ] 1.1 Check selected methods first, keep the checked prefix on a guard deadline, treat the owner-path deadline as a deadline, keep the compiled reset value, and log kept and found counts.
- [ ] 1.2 Build positions directly after task context.
- [ ] 1.3 Add the `task_refresh` next-action state with its stage-based trigger, bounded `say`, arguments, precedence, hook template and `search_memory` fallback.
- [ ] 1.4 Add child spans to the carry and the task-context sub-lanes.
- [ ] 1.5 Retry a failed method-unit warm when the lexical catalogue reports ready.

## 2. Proof

- [ ] 2.1 Cover the design's test cases through recall.
- [ ] 2.2 Run the before-and-after real-model check on the subscription.
- [ ] 2.3 Compare 7 days of real recalls before and after release on the activation log.

## 3. Delivery

- [ ] 3.1 Update the tool description and the shipped skill to say what `task_refresh` asks, and add the user note.
- [ ] 3.2 Complete two independent review passes and CI, publish through the ordinary release, and verify the published wheel.
- [ ] 3.3 Sync and archive the change after the live comparison.
