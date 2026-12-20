## Why

A turn can receive a profile whose subject it never mentions. Profile selection admits a page when its vector score reaches `profile_semantic_floor` or its keyword score reaches `profile_lexical_floor`. The keyword floor is a raw BM25 value, and BM25 grows with the size of the vault, because a rarer word earns a higher inverse document frequency. On a large vault, one incidental shared word clears the floor by itself.

Example: a turn about a sore back says it started "after a long drive". A travel profile line mentions "long drives". The vector reading scores the travel profile far below its floor, but on a large vault the keyword reading admits it, and the summed-score ranking puts it above a profile that the vector reading did select. The block also gives no reason for a profile, so neither the agent nor the person can tell why it appeared.

## What Changes

- When the vector reading ran, it alone admits a turn-selected profile. The keyword score no longer admits a page on its own and no longer ranks pages. When only the keyword reading could run, it keeps today's rule and floor.
- Selected pages rank by their vector score.
- Each served profile entry carries `basis`: which reading or route put it there (`semantic`, `lexical`, `subject` or `ancestor`) and, for a reading, its score and the floor it cleared.
- A turn-selected domain that `profile_domains_max` cuts is listed in `omitted` with `basis`, as a cut subject domain already is.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: the selection rule, the ranking, a `basis` on each served or omitted profile, and listing turn-selected domains that the cap cuts.

## Impact

`domain_profile_selection.select` returns per-page scores beside the pages. `domain_profiles` copies them into each entry. `recall_summary` keeps `basis` in the compact reply. The keyword reading still runs, because the lexical-only mode needs it, and its score stays in the data for diagnosis. No convention value changes. A turn that the keyword reading alone reached will no longer receive that profile; the measurement in the design bounds that loss.
