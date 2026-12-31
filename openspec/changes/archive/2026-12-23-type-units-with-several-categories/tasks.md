## 1. Grammar, fields and identity

- [x] 1.1 Parse the compact `[a, b]` and rich `category: a, b` lists under D1, with the duplicate, empty-element and ninth-element errors.
- [x] 1.2 Add `categories` to `SemanticUnit` as `(raw, key)` pairs, keep the scalar fields for the primary, and add `categories` to unit wire shapes only when a unit has two or more.
- [x] 1.3 Extend `_semantic_unit_signature` under D3. Prove that a fixture vault of valid single-category units keeps every reference and fingerprint.
- [x] 1.4 Render lists canonically with `, `, and round-trip them through `observe_memory`.

## 2. Storage and migration

- [x] 2.1 Add `unit_categories` to the shared catalogue DDL and `graph_unit_categories` to `epistemic_graph.create_row_schema` under D2. Emit their rows from `unit_rows.py` and the graph builder, and carry the list in `structure_json` and node metadata.
- [x] 2.2 Raise `PARSER_VERSION`. Add owner version 15 for the new rows, keep `SERVING_OWNER_FLOOR` at 13, and move `SERVING_CHECKED_THROUGH` to 15 after checking each new reader under D9.
- [x] 2.3 Run the parser pass and re-embed once on a synthetic vault at realistic counts, after `harness resources admit`. Record the figure in the programme's private evidence.

## 3. Readers

- [x] 3.1 Add `language.unit_has(unit, trait)` over the kind and every category, and route classification through it. Keep metadata validation on the kind.
- [x] 3.2 Use indexed category searches and bounded parent lookups under D5. Check both plans with `EXPLAIN QUERY PLAN`. Count secondary categories in vocabulary usage.
- [x] 3.3 Apply every SET and PRIMARY ruling of D11, module by module.
- [x] 3.4 Evaluate `unit.category` and `unit.category_key` filters over the set under D5.
- [x] 3.5 Give shipped `question` the `question` trait, and replace the question name tests in `epistemic_graph.py` and `audit.py` with trait reads.
- [x] 3.6 Add `categories` to the egress unit fields, under the same rule as the primary.
- [x] 3.7 Switch the `serve-standing-rules` reader's category test to `unit_has`, in whichever of the two pull requests merges second.

## 4. Definitions, profiles and writes

- [x] 4.1 Accept `teach` and `skill` on category entries in `vocabulary/registry.py`, and return them from `schema.inspect` with the skill resolution rule of D6. Ship category `goal` with a `teach` line. Add `goal` to the shipped `preferences` role's categories in `context-roles.yaml`.
- [x] 4.2 Serve `categories` and `category_definitions` under D7: `session_units.serve`, `domain_profiles.item_line`, `recall_summary`, and the retrieve-nudge hook's source and generated copies.
- [x] 4.3 Accept a string or a list for `category` in `add_observation` and `observe_memory`, with validation equal to commit. Apply the multi-category read rule if `show-existing-observations-before-append` has merged.
- [x] 4.4 Teach the list form in the scaffold skill's capture guidance: add a second category only when the statement must be found under both.

## 5. Proof and delivery

- [x] 5.1 Run the scoped tests for every module touched, judged by failure-name diff against the base, and the full corpus once before the PR.
- [x] 5.2 Measure primary and secondary `unit.category` filter p95 on the synthetic vault in CI. Cite the `latency-measurements.yml` run ids from before and after merge in the release evidence. Shipped with #4300, which added `test_category_filtered_unit_recall_stays_bounded`, so `main` holds no earlier measurement. Nightly runs 50844898945 and 51052273128 passed it after the merge.
- [x] 5.3 Run a small real-model probe of authoring and rendered profile answers. The model chose single categories but missed the case requiring two. The fixture blocked writes before commit. Supplying rendered profiles tested interpretation only. Capture and installed profile delivery remain unproven. The subject and time change carries the authoring guidance and the capture rerun.
- [x] 5.4 Add a user note, open the PR, pass a blind review, merge and release. Confirm on the installed service that a `[requirement, constraint]` line is found by a constraint search and that a profile `[goal]` line is served with its category. Shipped in #4300 and released in v0.253.0. On the installed service, recall served a profile `[goal]` line with its category, and a filter on a line's second category found a two-category line.
- [x] 5.5 Archive this change with `openspec archive`.
