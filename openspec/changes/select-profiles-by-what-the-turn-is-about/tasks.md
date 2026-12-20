## 1. Measurement first

- [ ] 1.1 Build the synthetic fixture, the 60 turns and their keys in separate lanes, as the design's Measurement section says, and freeze them before any run.
- [ ] 1.3 Time the `working_set.profiles` span through `recall_context` on the fixture before the change.
- [ ] 1.2 Run the old rule on the fixture through `recall_context` at the MCP door and record per-turn served domains.

## 2. Selection

- [x] 2.1 Select a page by its vector score when it has one and by the keyword floor when it has none; run the keyword query only when some page has no vector score; rank by score over floor.
- [x] 2.2 Return each selected page's admitting reading, score and floor from `domain_profile_selection.select`.
- [x] 2.3 Add `basis` to every served and omitted profile entry, for the semantic, lexical, subject and ancestor routes.
- [x] 2.4 List a turn-selected domain that `profile_domains_max` cuts in `omitted`, after admission.
- [x] 2.5 Keep `basis` in the compact reply.
- [x] 2.6 Add the incidental-shared-word regression case with planted vectors, and update the tests that pin the summed ranking.

- [ ] 2.7 Add `profile_lexical_support_floor` (0.45, 0..1) to the activation conventions and let a keyword match select a scored page only at or above it, with the cosine in `basis`.

## 3. Proof

- [ ] 3.1 Run the D1 arm on the frozen fixture, judge it against 1.2 as the design's bar says, and record the run in the eval-runs collection.
- [ ] 3.2 Time the same span after the change and record both results.
- [ ] 3.3 Add a user note.
- [ ] 3.4 Sync the delta into the canonical specs and archive the change with `openspec archive`, with the strict gate before and after.
