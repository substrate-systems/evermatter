# A stated correction needs no second yes

## Why

Evermatter gives an agent two rules for the same moment. The capture check said to replace at once what the person corrects. The served envelope and the skill say that every supersession needs the person's confirmation first. The contract for capture already files such a correction under unasked saving, so the envelope is the text that disagrees. An agent that follows the second rule asks "shall I replace it?" right after the person said that the old line is wrong. An agent that stops there leaves the wrong line as the current answer.

Four texts also still send a correction of one claim to `edit_note`, which overwrites. `add_observation` with `replaces` does it without an overwrite, and the supersession reference already teaches it.

## What Changes

- When the person says that a saved claim, decision or rule no longer holds, and says what holds now, that statement is the confirmation for replacing it. Where the person lets the agent save without asking, it replaces the line at once and says so in one line. At the level that asks first it offers the replacement, and with saving off it waits for a request.
- Everything that the agent concludes by itself still needs a yes: a replacement that follows from a source, a choice between two notes, the merge of two pages or two entities, and a deletion.
- A new decision or rule that the person states, and that plainly replaces a saved one, counts as such a statement.
- When it is not clear which saved line the person means, the agent asks. It never picks the nearest one.
- The served envelope, the skill, the writing guide, the guide on prominence and the capture check say this in the same way.
- The merge workflow, the writing guide, the guide on learning from context and the supersession reference send a corrected claim to `add_observation` with `replaces`. `edit_note` keeps the small fixes that change no claim, such as a misspelt name.

## Not in this change

- The ceiling of `restructure_execution` stays confirm-required at every level, and no setting lifts it. This change says what counts as the confirmation.
- No tool, parameter or server-side check changes.

## Impact

- Served texts: `src/evermatter/envelope.py`, the capture check in `src/evermatter/_hooks/evermatter_capture_nudge.py`, the skill and its references, `docs/prominence.md`, and the generated copies.
- OpenAI's apps read the same skill and references.
- That agents then act this way is expected and not shown yet: the chats of task 2.1 are still to run.
