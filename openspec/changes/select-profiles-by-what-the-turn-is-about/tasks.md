## 1. Measurement first

- [ ] 1.1 Build the synthetic fixture, the 60 turns and their keys in separate lanes, as the design's Measurement section says, and freeze them before any run.
- [ ] 1.3 Time the `working_set.profiles` span through `recall_context` on the fixture before the change.
- [ ] 1.2 Run the old rule on the fixture through `recall_context` at the MCP door and record per-turn served domains.

## 2. Selection

- [ ] 2.1 Select a page by its vector score when it has one and by the keyword floor when it has none; run the keyword query only when some page has no vector score; rank by score over floor.
- [ ] 2.2 Return each selected page's admitting reading, score and floor from `domain_profile_selection.select`.
- [ ] 2.3 Add `basis` to every served and omitted profile entry, for the semantic, lexical, subject and ancestor routes.
- [ ] 2.4 List a turn-selected domain that `profile_domains_max` cuts in `omitted`, after admission.
- [ ] 2.5 Keep `basis` in the compact reply.
- [ ] 2.6 Add the incidental-shared-word regression case with the real encoder, and update the tests that pin the summed ranking.
- [ ] 2.7 Last, skip heading-only chunk rows of profile pages in the semantic reading (D0), with a per-page keep mask keyed by page path and its own rows, rebuilt only for changed profile pages within the stage budget.

## 3. Proof

- [ ] 3.1 Run the D1-alone arm at the commit before 2.7 and the D0-with-D1 arm after it on the frozen fixture. Judge D1 against 1.2 and D0 against D1, as the design's bars say, and record the run in the eval-runs collection.
- [ ] 3.2 Time the same span after the change and record both results.
- [ ] 3.3 If D0 does not meet its bar, revert 2.7 and remove its spec lines and scenario from the delta.
- [ ] 3.4 Add a user note.
- [ ] 3.5 Sync the delta into the canonical specs and archive the change with `openspec archive`, with the strict gate before and after.
