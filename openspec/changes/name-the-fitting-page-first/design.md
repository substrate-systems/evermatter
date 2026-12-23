## Context

`working_set_index.lede` feeds both the descriptions and the text that pages are matched by. The catalogue stores descriptions by page signature, so neither new code nor a registry edit reaches a page whose bytes did not change.

## Decisions

### The first candidate keeps a place

A slice item carries `match` and `evidence`. A candidate carries its origin, turn or focus, and no strength. The packet therefore cannot say whether a candidate fits better than the slice. A full slice gives up its third place in the summary to the first candidate, always, instead of guessing.

### One state, two sentences

The step stays `task_read`, so no client sees a new state. Its text comes from two entries of the one template table, chosen by whether the slice has items. The reply's size fit cuts the task context before the slice and replaces a step whose block is gone, so the sentence needs no second choice there. The hook's copy is generated from the same table.

### The description reads prepared prose

`lede` stays as it is. Headings become blank lines before it is called. The old rule also hid what stood right under a heading, so the same step leaves out a unit's metadata rows and a section whose heading names a contact category. Contact is registry data: the categories of the roles with the contact intent, with every spelling that the vault's semantic-language registry resolves to them.

### One full fold, without a wipe

The catalogue records what its descriptions were made on: a revision number and the contact spellings. Another value owes one full fold, as unfilled tags do. The fold reads pages, not their units. Until it lands, an owner's recall serves the stored rows as stale, and a restricted caller is told that the index is warming. `FOLD_BASIS` would also cause a full fold, but it empties the catalogue for every caller first.

## Risks

- A description made before the update can show a contact line until the background fold lands.
- A category alias that only a project's own registry instance declares is not read as contact.
