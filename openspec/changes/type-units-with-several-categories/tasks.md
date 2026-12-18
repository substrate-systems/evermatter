## 1. Grammar, fields and identity

- [ ] 1.1 Parse the compact `[a, b]` and rich `category: a, b` lists under D1, with the duplicate, empty-element and ninth-element errors.
- [ ] 1.2 Add `categories` to `SemanticUnit` as `(raw, key)` pairs, keep the scalar fields for the primary, and add `categories` to unit wire shapes only when a unit has two or more.
- [ ] 1.3 Extend `_semantic_unit_signature` under D3. Prove that a fixture vault of valid single-category units keeps every reference and fingerprint.
- [ ] 1.4 Render lists canonically with `, `, and round-trip them through `observe_memory`.

## 2. Storage and migration

- [ ] 2.1 Add `unit_categories` to the shared catalogue DDL and `graph_unit_categories` to `epistemic_graph.create_row_schema` under D2. Emit their rows from `unit_rows.py` and the graph builder, and carry the list in `structure_json` and node metadata.
- [ ] 2.2 Raise `PARSER_VERSION`. Add owner version 15 for the new rows, keep `SERVING_OWNER_FLOOR` at 13, and move `SERVING_CHECKED_THROUGH` to 15 after checking each new reader under D9.
- [ ] 2.3 Run the parser pass and re-embed once on a synthetic vault at realistic counts, after `harness resources admit`. Record the figure in the programme's private evidence.

## 3. Readers

- [ ] 3.1 Add `language.unit_has(unit, trait)` over the kind and every category, and route every trait reader through it.
- [ ] 3.2 Switch the candidate SQL in `lexstore.py`, `epistemic_graph.py`, `vocabulary/usage.py` and `dreamer_families.py` to the two-arm `UNION` of D5. Check with `EXPLAIN QUERY PLAN` that both arms use an index.
- [ ] 3.3 Apply every SET and PRIMARY ruling of D11, module by module.
- [ ] 3.4 Evaluate `unit.category` and `unit.category_key` filters over the set under D5.
- [ ] 3.5 Give shipped `question` the `question` trait, and replace the question name tests in `epistemic_graph.py` and `audit.py` with trait reads.
- [ ] 3.6 Add `categories` to the egress unit fields, under the same rule as the primary.
- [ ] 3.7 Switch the `serve-standing-rules` reader's category test to `unit_has`, in whichever of the two pull requests merges second.

## 4. Definitions, profiles and writes

- [ ] 4.1 Accept `teach` and `skill` on category entries in `vocabulary/registry.py`, and return them from `schema.inspect` with the skill resolution rule of D6. Ship category `goal` with a `teach` line. Add `goal` to the shipped `preferences` role's categories in `context-roles.yaml`.
- [ ] 4.2 Serve `categories` and `category_definitions` under D7: `session_units.serve`, `domain_profiles.item_line`, `recall_summary`, and the retrieve-nudge hook's source and generated copies.
- [ ] 4.3 Accept a string or a list for `category` in `add_observation` and `observe_memory`, with validation equal to commit. Apply the multi-category read rule if `show-existing-observations-before-append` has merged.
- [ ] 4.4 Teach the list form in the scaffold skill's capture guidance: add a second category only when the statement must be found under both.

## 5. Proof and delivery

- [ ] 5.1 Run the scoped tests for every module touched, judged by failure-name diff against the base, and the full corpus once before the PR.
- [ ] 5.2 Add multi-category units and a `unit.category` filter case to the latency suite's synthetic vault. Cite the `latency-measurements.yml` run ids from before and after merge in the release evidence.
- [x] 5.3 Run the smallest decisive real-model check under the eval-loop skill. Run 10 invented capture and profile turns on one current Sonnet model, estimated under $0.40, and state the cost in the programme ledger first. The checks:
  - agents choose two categories when a statement needs both, and one when it does not;
  - an agent tells a served `goal` line apart from a preference.
- [ ] 5.4 Add a user note, open the PR, pass a blind review, merge and release. Confirm on the installed service that a `[requirement, constraint]` line is found by a constraint search and that a profile `[goal]` line is served with its category.
- [ ] 5.5 Archive this change with `openspec archive`.
