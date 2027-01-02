# Proposal

## Why

Some skills must be known in every conversation, because nothing in the person's message names the moment to use them. A skill that logs a fault, unasked, is one: the person says that something went wrong, and no word of it matches the skill. A recall lists the owner's skills, but the list is long and gives way first when the reply is short. The reply then only counts what it left out. A client without hooks or a skill list of its own has nothing that tells it which skill it missed.

## What Changes

- **A key on the skill page.** `always-show: true` marks a skill that the owner wants shown in every recall. The key is off by default, and the owner or an agent sets it as it sets the other invocation keys.
- **A place of its own in the reply.** The marked skills stand apart from the long list, in every recall of a conversation, with their name, when to use them and the page to open. One sentence says to use them unasked, within existing authority. A short reply gives up the list and most of what it found before them, and only a rule in force, a row that the message names, a method selected for it and the first lead stay longer.
- **The hook shows them too.** A client whose hook injects the recall gets them with the list.
- **A room of their own.** It holds two or three skills. A further marked skill stands first in the list, and the reply says so.
- **No skill is marked by this change.** The owner marks one, or asks an assistant to.

## Capabilities

### Modified Capabilities

- `vault-skills`: a skill can be marked as always shown.

## Impact

The list, its place in the reply and the key are general: the change knows no kind of skill and reads no word of a message. A skill that is switched off, or that runs only when the person names it, is not shown. A caller sees a marked skill only when it may see the page. A memory without a marked skill gets the same replies as before.

Undo: remove the key from the page, or revert the change. It changes no stored schema.
