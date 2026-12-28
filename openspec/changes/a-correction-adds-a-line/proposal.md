# A correction adds a line

## Why

Some clients ask the person before each call of a tool that is marked as destructive. In a run without a person they refuse it. The mark belongs to the whole tool, and `edit_note` holds overwrites, so it carries the mark.

The replacement of one claim overwrites nothing. It adds a line, links it to the old one, and leaves the old text as it is. But it was an action of `edit_note`. So these clients stopped the agent when it corrected an outdated claim, while a new note passed. The outdated claim then stayed the current answer.

## What Changes

- `add_observation` takes `replaces`: the line that the new one corrects. It stays an additive tool with no destructive mark.
- `edit_note` no longer lists `supersede_observation`. It still accepts the action from a caller that learned it earlier.
- The texts, the skill and the reply that lists earlier choices send a correction to `add_observation`.
- A recall no longer says "save under proactive_capture", which agents read as the name of a help section. A request for that section now gets the part that holds the setting.

## Not in this change

- **The mark of the tools that overwrite.** `edit_note`, `edit_record`, `edit_plan_item` and `manage_memory` replace or revert content. The kept history does not make that additive, and the rules of the app directories say so.
- **`supersede_note`.** It changes the status of the old page, so it keeps the mark.
- **The tools that keep files.** They fetch from links and are marked as reaching outside. The same clients ask there too.

## Impact

`src/evermatter/public_tools.py`, the supersession reference, the merge workflow and the generated copies. No stored data changes.
