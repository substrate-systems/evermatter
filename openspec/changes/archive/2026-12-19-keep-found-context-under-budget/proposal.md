# Keep found context when recall runs out of time

## Why

When a recall call runs out of its request budget, it loses more than it must:
- On the call deadline, the final egress guard withholds all of task context, including the leads it had already rechecked.
- On the owner's path, that same deadline also resets held methods.
- Positions run after profiles and skills, although they need only task context, so a slow profile stage can crowd them out.
- The reply's next action falls back to a generic skill check, never naming what was cut or how to get it.

Agents then answer without the answer-bearing context and do not know how to ask for it.

## What Changes

- **The guard keeps checked items.** On the call deadline, the egress guard keeps the task-context items it already rechecked. Selected methods are checked first, then leads in rank order. A deadline never causes a method reset, on any path. A version change or failed admission still withholds the whole block.
- **Positions run right after task context**, before profiles and skills.
- **A new `task_refresh` next-action state** for a recall whose request budget cut task context, positions or profiles. It names those blocks and the resolved subjects, and gives the call: the existing `trigger=task_refresh` mode with the same turn and a focus naming the subjects. The mode itself is unchanged. A cut reply to a refresh points at `search_memory`, and so does a cut recall that found no lead and kept nothing earlier.
- **Measurement.** Child timing spans inside the retrieval carry and the task-context sub-lanes, and a kept-of-found count at the guard. They measure where cut calls spend their time, before any stop is changed.
- **The method-unit warm retries** once the lexical catalogue is ready after a cutover.

## Capabilities

### Modified Capabilities

- `connector-request-budget`: a recall cut by the budget keeps checked context and names its follow-up call.
- `vault-skills`: a budget cut of task context, positions or profiles takes precedence over the skill check.

## Impact

- **Tool surface.** `recall_context` replies gain a `task_refresh` next-action state. This changes the public tool surface.
- **Review.** The final egress guard changes how it ends on a deadline, so the review applies the risk lens.
- **Logging.** The activation log gains spans and a kept-of-found count.
