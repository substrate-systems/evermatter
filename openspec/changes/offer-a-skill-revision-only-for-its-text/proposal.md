# Offer a skill revision only for the skill's own text

## Why

The text that arrives with a skill told the agent to offer a revision whenever a step failed or was skipped. So an agent offered to
rewrite a sound skill because the person weighed the powders themselves, or because a tool was away for a moment. The person then has
to refuse a change that nothing called for, and a sound step may be rewritten.

## What changes

- The agent offers a revision when the skill's own text is wrong, outdated or incomplete.
- A step that the person does, that did not apply this time, or that failed for another reason is reported, as before, and brings no
  offer.

## Impact

- `skill_block.FOLLOW`, which both a page read and a method item serve. No stored data changes.
