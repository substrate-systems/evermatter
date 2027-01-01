# Sharpen the text that arrives with a skill

## Why

Two faults of the text that arrives with every opened skill.

- It told the agent to offer a revision whenever a step failed or was skipped. So an agent offered to rewrite a sound skill because the
  person weighed the powders themselves, or because a tool was away for a moment. The person then has to refuse a change that nothing
  called for, and a sound step may be rewritten.
- It asked for each step, and a skill may name a collection outside its steps: "what was fitted before stands in the workshop diary". An
  agent could then advise without that diary, and the person had to say that it exists.

## What changes

- The agent offers a revision when the skill's own text is wrong, outdated or incomplete. A step that the person does, that did not
  apply this time, or that failed for another reason is reported, as before, and brings no offer.
- When a step or a note in the skill names a collection that the request needs, the agent queries it by that name before it answers.

## Ruled out

A list in the reply of every collection that the skill names, each with its call. Agents query what a step or a table of the skill names
without it, the match of titles in running text is unsafe across languages, and one sentence covers the remark outside the steps.

## Impact

- `skill_block.FOLLOW`, which both a page read and a method item serve. No stored data changes.
