## 1. Subjects

- [ ] 1.1 Add `graph_unit_subjects` with its `history`, `history_reason` and `until_end` columns, set from unit supersession and the page's status class, and both indexes. Delete its rows wherever a page's `graph_unit_links` rows are deleted. Register it in the store guard, governed views and the table registry (D2).
- [ ] 1.2 Derive `wikilink` and `relation:<kind>` subject rows for each unit, keyed as D2 says. Keep the page-level `links_to` edge unchanged (D1).
- [ ] 1.3 Make the name-mention walk emit one subject row per unit and Entity, without the page-level exclusions. Keep the one-per-page `mentions` edge unchanged (D1).
- [ ] 1.4 Add `units_concerning`: resolve the key set, merge one bounded index scan per key into two groups with an explicit state, merge each unit's origins into one entry, label cross-page supersession on the returned page, apply egress before paging, and report the coverage states (D3, D4).
- [ ] 1.5 Serve the read as `read_page(part="about")`, with each unit's source at its grain and the vault's mode in diagnostics (D4, D6, D7).

## 2. References and writes

- [ ] 2.1 Serve `superseded_by` and the successor on a read by a superseded unit's reference (D7).
- [ ] 2.2 Make `observe_memory` resolve a full unit reference or a bare anchor passed in `unit`. Make its refusal name another note only when egress admits it (D7).
- [ ] 2.3 Make the `create_note` refusal of an Entity field name `connections.create_entity` and its fields, read from that operation's declaration (D8).

## 3. Time, phase 1

- [ ] 3.1 Label a `task_context` candidate whose page status class is `superseded`, `retired` or `abandoned` with its status and `history`, with no date. Name no withheld successor (D9).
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
