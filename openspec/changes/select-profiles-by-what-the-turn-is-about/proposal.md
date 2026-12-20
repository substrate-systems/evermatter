## Why

A turn can receive profiles whose subject it never mentions. One route is shown, and a second is suspected. Profile selection admits a page when its vector score reaches `profile_semantic_floor` or its keyword score reaches `profile_lexical_floor`. The keyword floor is a raw BM25 value, and BM25 grows with the size of the vault, because a rarer word earns a higher inverse document frequency. On a large vault, one incidental shared word clears the floor by itself.

The vector reading scores a page by its best chunk, and the chunker makes a chunk of the page title and a bare section heading. In a scratch run that chunk was each profile page's best chunk and sat just under the floor, so a small change in the turn could decide whether an unrelated profile is served. This route is not reproduced and affects all retrieval, so this change leaves it to the recall owner.

Example: a turn about a sore back says it started "after a long drive". A travel profile line mentions "long drives". The vector reading scores the travel profile far below its floor, but on a large vault the keyword reading admits it, and the summed-score ranking puts it above a profile that the vector reading did select. The block also gives no reason for a profile, so neither the agent nor the person can tell why it appeared.

## What Changes

- A profile page that the vector reading scored is selected by its vector score, or by a keyword match only when its vector score is just under the floor (at least the new `profile_lexical_support_floor`, 0.45). A keyword score alone no longer selects a scored page. A page with no vector score, such as one edited since the last embedding pass or any page on a vault with no encoder, keeps today's keyword rule. The keyword query runs only when such a page, or a page just under the floor, exists.
- Selected pages rank by their selecting score against its floor, not by the sum of both scores.
- Each served or omitted profile entry carries `basis`: which reading or route put it there (`semantic`, `lexical`, `subject` or `ancestor`) and, for a reading, its score and the floor it cleared. `basis` stays out of the profile's generation.
- A turn-selected domain that `profile_domains_max` cuts is listed in `omitted` with `basis`, as a cut subject domain already is, unless it is already served as an ancestor.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: the selection rule, the ranking, a `basis` on each served or omitted profile, and listing turn-selected domains that the cap cuts.

## Impact

`domain_profile_selection.select` returns per-page scores beside the pages. `domain_profiles` copies them into each entry. `recall_summary` keeps `basis` in the compact reply. The keyword query no longer runs on a fully embedded vault. No convention value changes. A turn that only the keyword reading reached will no longer receive that profile; the measurement in the design bounds that loss, and a timing of the profile selection stage on the measurement fixture shows the net cost.
