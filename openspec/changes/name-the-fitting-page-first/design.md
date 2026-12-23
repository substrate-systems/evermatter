## Context

`working_set_index.lede` feeds both the descriptions and the text that pages are matched by. The catalogue stores descriptions by page signature, so neither new code nor a registry edit reaches a page whose bytes did not change.

## Decisions

### The first candidate keeps a place

A slice item carries `match` and `evidence`. A candidate carries its origin, turn or focus, and no strength. The packet therefore cannot say whether a candidate fits better than the slice. A full slice gives up its third place in the summary to the first candidate, always, instead of guessing.

### One state, two sentences

The step stays `task_read`, so no client sees a new state. Its text comes from two entries of the one template table, chosen by whether the slice has items. The reply's size fit cuts the task context before the slice and replaces a step whose block is gone, so the sentence needs no second choice there. The hook's copy is generated from the same table.

### The description reads prepared prose

`lede` stays as it is. Headings become blank lines before it is called. The old rule also hid what stood right under a heading, so the same step leaves out a unit's metadata rows and a section whose heading names a contact category. Contact is registry data: the categories of the roles with the contact intent, with every spelling that the vault's semantic-language registry resolves to them.

### Each row says what its description was made on

Each row carries a mark: a digest of the rule's revision and the contact spellings. A row with another mark is owed a new description. A background pass makes these in small batches, each a commit and a job of its own in the vault's one background slot. A save needs that slot too, so it waits for one batch at most and never for the pass. A pass that is stopped goes on where it ended. An old description is no missing page, so it does not count as lag: a restricted caller, who abstains while the listing lags, is served as before.

An older release that shares the catalogue writes rows without the mark, so the next pass of this release finds them again. One mark for the whole catalogue could not say that, and it owed a full fold that every change to the vault had to wait for. `FOLD_BASIS` would also cause a full fold, but it empties the catalogue for every caller first.

Outside a managed runtime nothing runs in the background, so each call that looks at the catalogue makes one batch.

### A broken registry file changes no description

While the role file or the semantic-language file cannot be read, the registries answer with what ships. The catalogue then keeps the contact spellings of its last fold. Otherwise a slip in that file would put phone numbers back and cost a pass over every page, and its repair another.

## Risks

- A description made before the update can show a contact line until the background pass reaches its page.
- A category alias that only a project's own registry instance declares is not read as contact.
