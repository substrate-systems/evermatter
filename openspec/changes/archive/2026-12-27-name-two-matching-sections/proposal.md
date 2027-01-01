# Proposal

## Why

An agent edits a page by naming a heading. When two sections matched that name, the first one changed and the caller heard that the edit had worked. The text could land in the wrong section, and nobody was told.

## What changes

- A heading that matches one section works as before.
- When several sections match, an exact title wins over a loose one, and the `#` marks that the caller gave choose the level.
- When several sections still match, the edit is refused with `AMBIGUOUS_MATCH`. The refusal lists them and says what to send instead. Nothing is written.
- New text that would leave a Markdown block open over the text below it is refused with the way to close it.
- The rest of the page keeps its bytes, line endings included.

No argument, command or stored form changes.

## Impact

`edit_memory` with `edit_section`, and the two reviewed ways to accept a relation, which use the same code. A caller that relied on the first of two equal headings now gets a refusal that names its choices.
