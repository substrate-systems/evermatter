## 1. Subjects

- [ ] 1.1 Add `graph_unit_subjects` to `epistemic_graph.create_row_schema` with both indexes. Delete its rows wherever a page's `graph_unit_links` rows are deleted. Register it in the store guard, governed views and the table registry (D2).
- [ ] 1.2 Derive `wikilink` and `relation:<kind>` subject rows for each unit in both modes. Keep the page-level `links_to` edge unchanged (D1).
- [ ] 1.3 Make the name-mention walk emit one subject row per unit and Entity. Keep the one-per-page `mentions` edge unchanged. Cap a page at 256 rows and report `subjects_truncated` (D1, D2, D13).
- [ ] 1.4 Add `units_concerning`: resolve the key set from path, title and aliases; order current units first; label superseded units with their successor; apply egress; report coverage and continuation (D3, D4).
- [ ] 1.5 Prove an old reference leads to its successor on a read by reference, and add it where it is missing (D6).

## 2. Sources and time on units

- [ ] 2.1 Keep a compact unit's source citation on the unit. Resolve a passage key against the Source's declared passages, and refuse an unknown key identically at validation and commit (D7).
- [ ] 2.2 Compute and keep `known_since` with its source, in both the incremental index and a full rebuild (D8).
- [ ] 2.3 Add `observed_at` with precision as a governed key on rich kinds (D9).

## 3. Time, phase 1

- [ ] 3.1 Label every `task_context` candidate and search hit with status, newest authored date and `history`. Rank a history lead after current material. Name no withheld successor (D10).
- [ ] 3.2 Teach the three capture outcomes in the capture skill text (D11).
- [ ] 3.3 Reproduce the review case read-only. Add a Source's publication time only if it fails (D14).
- [ ] 3.4 Run `add-activation-temporal-currency` task 1.5 through `latency-measurements.yml`, then archive that change (D14).

## 4. Migration and measurement

- [ ] 4.1 Bump `epistemic_graph.SCHEMA_VERSION` to 19. Prove the store-mode rebuild answers `partial` until done, or else use the owner-version mechanism (D12).
- [ ] 4.2 Measure the rebuild once on a synthetic vault; keep the timing in private evidence (D12).
- [ ] 4.3 Add the shared-Entity notes and a `units_concerning` case to the latency suite (D13).

## 5. Proof and delivery

- [ ] 5.1 Write the handler-level test of the proof plan and the tests named there.
- [ ] 5.2 Run the real-model check of the proof plan, stated in the ledger first, and record it in the eval-runs collection.
- [ ] 5.3 Tell the recall-accuracy programme that `units_concerning` has shipped, with its contract.
- [ ] 5.4 Run the full corpus, add a user note, and open the PR. Get a blind review, then merge and release. Accept the real superseded-fact recall after release.
- [ ] 5.5 Sync the specs and archive this change.
