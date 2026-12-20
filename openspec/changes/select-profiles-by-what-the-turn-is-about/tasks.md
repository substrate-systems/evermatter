## 1. Measurement first

- [ ] 1.1 Build the synthetic fixture, the 48 turns and their keys in three separate lanes, as the design's Measurement section says, and freeze them before any run.
- [ ] 1.2 Run the old rule on the fixture through `recall_context` at the MCP door and record per-turn served domains.

## 2. Selection

- [ ] 2.1 Make the semantic reading alone select and rank when it ran; keep the keyword rule for the lexical-only mode.
- [ ] 2.2 Return each selected page's admitting reading, score and floor from `domain_profile_selection.select`.
- [ ] 2.3 Add `basis` to every served and omitted profile entry, for the semantic, lexical, subject and ancestor routes.
- [ ] 2.4 List a turn-selected domain that `profile_domains_max` cuts in `omitted`, after admission.
- [ ] 2.5 Keep `basis` in the compact reply.
- [ ] 2.6 Add the incidental-shared-word regression case with the real encoder, and update the tests that pin the summed ranking.

## 3. Proof

- [ ] 3.1 Run the new rule on the frozen fixture, compare with 1.2 against the design's bar, and record the run in the eval-runs collection.
- [ ] 3.2 Add a user note.
