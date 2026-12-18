## 1. Subjects

- [ ] 1.1 Add `graph_unit_subjects` and both indexes, with no currency columns. Delete its rows wherever a page's `graph_unit_links` rows are deleted. Register it in the store guard, governed views and the table registry (D2).
- [ ] 1.2 Derive `wikilink` and `relation:<kind>` subject rows for each unit, keyed as D2 says. Keep the page-level `links_to` edge unchanged (D1).
- [ ] 1.3 Make the name-mention walk emit one subject row per unit and Entity, without the page-level exclusions. Keep the one-per-page `mentions` edge unchanged (D1).
- [ ] 1.4 Add `units_concerning`. Resolve the key set, merge one bounded index scan per key, and merge each unit's origins into one entry. Return the working set's lifecycle class, history flag, review date and same-page successor for each returned unit, and `unavailable` when currency cannot be read. Apply egress before paging within the read budget, and report the coverage states (D3, D4).
- [ ] 1.5 Serve the read as `read_page(part="about")`, with each unit's source at its grain and the vault's mode in diagnostics (D4, D6, D7).

## 2. References and writes

- [ ] 2.1 Serve `superseded_by` and the successor on a read by a superseded unit's reference (D7).
- [ ] 2.2 Confirm that the uploads-and-saves programme's `observe_memory` full-reference fix has merged, and record its PR (dependency, D7).
- [ ] 2.3 Make the `create_note` refusal of an Entity field name `connections.create_entity` and its fields, read from that operation's declaration (D8).
- [ ] 2.4 Follow-up of the merged categories batch: where an agent writes a unit's category, serve the registry's category keys and when a unit takes several, so the agent picks registry keys and a second category when a statement needs one. Rerun the two-category capture cases of that batch's real-model check.

## 3. Time, phase 1

- [ ] 3.1 Label each `task_context` candidate with its page status and the lifecycle ordering's `history` verdict, with no date. Name no withheld successor (D9).
- [ ] 3.2 Teach the three capture outcomes in the capture skill text (D10).
- [ ] 3.3 Run `add-activation-temporal-currency` task 1.5 through `latency-measurements.yml`, then archive that change (D12).

## 4. Migration and measurement

- [ ] 4.1 Take owner version 16 and graph `SCHEMA_VERSION` 19. Prove the read answers `pending` until the rebuild is done, in both modes (D11).
- [ ] 4.2 Measure the rebuild once on a synthetic vault. Keep the timing in private evidence (D11).
- [ ] 4.3 Add shared-Entity notes and a `read_page(part="about")` case to the latency suite. Cite the `latency-measurements.yml` run ids after release.

## 5. Proof and delivery

- [ ] 5.1 Write the handler-level test of the proof plan and the tests named there.
- [ ] 5.2 Have a blind evaluator label the capture cases. State the cost in the ledger, then run the paired real-model check and record it in the eval-runs collection.
- [ ] 5.3 Send the recall-accuracy programme the `units_concerning` contract when it ships.
- [ ] 5.4 Run the full corpus, add a user note, and open the PR. Get a blind review, then merge after `type-units-with-several-categories`, and release.
- [ ] 5.5 Sync the specs and archive this change.
