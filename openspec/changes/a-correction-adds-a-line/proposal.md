# A correction adds a line

## Why

By default, Codex asks the person before a call of a tool that is marked as destructive, and refuses it in a run without a person. The mark belongs to the whole tool, and `edit_note` holds overwrites, so it carries the mark.

The replacement of one claim overwrites nothing. It adds a line, links it to the old one, and leaves the old text as it is. But it was an action of `edit_note`. So Codex stopped the agent when it corrected an outdated claim, while a new note passed. The outdated claim then stayed the current answer. Another client that acts on the mark does the same.

## What Changes

- `add_observation` takes `replaces`: the line that the new one corrects, by its id, its anchor or its exact text. It stays an additive tool with no destructive mark.
- The exact text finds each line: one that is itself a correction, one of a single word, one in a script that writes no spaces, and one with the context that recall shows after it. A text that fits two lines, or is only a part of a block of several lines or sentences, is refused. A part of one list item still names that whole item, as before, unless the part holds no space.
- The reply quotes the line that was replaced, shortened when it is long, so that a wrong one is seen.
- `edit_note` no longer lists `supersede_observation`. It still accepts the action from a caller that learned it earlier.
- The supersession reference and the reply that lists earlier choices send the replacement of an outdated line to `add_observation`.

## Not in this change

- **A small correction in place.** Some texts still send a slip, such as a misspelt name, to `edit_note`, which overwrites it. Codex still asks there.
- **The mark of the tools that overwrite.** `edit_note`, `edit_record`, `edit_plan_item` and `manage_memory` replace or revert content. The kept history does not make that additive: OpenAI's rules for apps say that an undo does not justify a tool without the mark.
- **`supersede_note`.** It changes the status of the old page, so it keeps the mark.
- **The tools that keep files.** They fetch from links and are marked as reaching outside. Codex asks there too.
- **A client that asks before every write.** The mark plays no part there, so nothing changes for it.

## Impact

- `src/evermatter/public_tools.py`, `observe_memory.py` (how a text finds its line), the reply, the supersession reference, the merge workflow and the generated copies. No stored data changes.
- Two active changes that tell the agent to use the earlier action now name this one: `capture-what-files-and-decisions-say` and `make-vault-store-canonical`. The second modifies the same requirement as this change. Its text already names this change's route, so this change is archived first, and the second one then adds what it says about the store.
