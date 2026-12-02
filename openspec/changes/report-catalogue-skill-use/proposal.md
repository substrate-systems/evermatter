# Proposal

## Why

The owner served-context readout says, for each method that a recall served, whether the agent then opened it and whether a write followed. It counts only task-context method items: skills that method-fit selection chose, and declared capture-method skills.

Method-fit placement is off by default. On a default install, skills reach the agent through the skills catalogue, and the agent opens one with `read_page` when it fits. The served-context row does not record the catalogue, so the readout has nothing to join for these skills. An owner on a default install cannot see whether a skill was offered, opened or composed with the skills it links.

Skills now compose by links: a step can link another skill, and the `skill` block lists the skills that a body links. The readout cannot show whether the agent opened a linked skill. A write to a linked skill page counts as `followed`, which is not what following a skill means.

## What Changes

- **Each served-context row records which catalogue it carried.** The row keeps the catalogue's generation and the references of the skills chosen for that turn. A small table keeps, once per generation, the references of every skill that the catalogue offered, including skills offered by name only. Only references are kept, never names, summaries or text, and nothing is added to what the agent reads.
- **The readout reports catalogue offers apart from method servings.** For each skill it counts the responses that offered it and the reads of it that followed an offer, under `catalogue`. An offer means the skill was listed among others. The readout never calls it selected or relevant, and it reports no `followed` for it.
- **The readout reports linked skills opened, from the read log.** For each read of a skill that the report counts, it says whether a skill that the body links was read within the window after it. This works whether the skill came from the catalogue or as a method item. A skill page is no longer a destination for `followed`.
- **The readout resolves references in one batch.** Today it resolves one reference per query, which grows with the vault.

## Out of scope

- A join per conversation. The HTTP transport is stateless and has no conversation key. That key is its own design decision.
- Any change to what activation serves or to the catalogue's contents.
- Catalogue collections. Their evidence stays with method items, and the meaning says so.

## Impact

- `served_context`: two columns on `served_context`, one new table, and its retention in `sweep`.
- `method_use.report`: a catalogue section, a linked-open count and batched resolution.
- Activation writes the generation and turn references on each row, and the offered references once per new generation. The join still runs only when the owner reads the report.
