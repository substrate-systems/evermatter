## 1. Grammar, fields and identity

- [ ] 1.1 Parse the compact `[a, b]` and rich `category: a, b` lists under D1, with the duplicate, empty-element and ninth-element errors.
- [ ] 1.2 Add `categories` to `SemanticUnit`, keep the scalar fields for the primary, and add `categories` to unit wire shapes only when a unit has two or more.
- [ ] 1.3 Extend `_semantic_unit_signature` under D3. Prove that a fixture vault with single-category units keeps every reference and fingerprint.
- [ ] 1.4 Render lists canonically with `, `, and round-trip them through `observe_memory`.

## 2. Storage and migration

- [ ] 2.1 Add `unit_categories` to the lexical store and `graph_unit_categories` to the graph store. Emit their rows from `unit_rows.py` and the graph builder, and carry the list in `structure_json` and node metadata.
- [ ] 2.2 Bump the lexical `SCHEMA_VERSION` and the owner schema. Make set readers answer `partial`, naming the pass, until a page is rederived.
- [ ] 2.3 Measure the rederive pass once on a synthetic vault at realistic counts, after `harness resources admit`, and record the figure and its source in design.md.

## 3. Readers

- [ ] 3.1 Add `language.unit_has(unit, trait)` over the kind and every category, and route every trait reader through it.
- [ ] 3.2 Switch the candidate SQL in `lexstore.py`, `epistemic_graph.py`, `vocabulary/usage.py` and `dreamer_families.py` to the new tables.
- [ ] 3.3 Apply every SET and PRIMARY ruling of D10, module by module.
- [ ] 3.4 Evaluate `unit.category` and `unit.category_key` filters over the set under D5.
- [ ] 3.5 Replace the category-name tests in `artifact_role_review.py` (`procedure`, `outcome`), `epistemic_graph.py` and `audit.py` (question) with trait reads. Ship the pack entries and traits that keep today's behaviour.
- [ ] 3.6 Add `categories` to the egress unit fields, under the same rule as the primary.

## 4. Definitions, profiles and writes

- [ ] 4.1 Return `description` and `teach` from `schema.inspect` for `categories`, accept a vault `teach`, and ship category `goal`.
- [ ] 4.2 Serve `categories` on profile lines and `category_definitions` in the profile block, inside its budget.
- [ ] 4.3 Accept a string or a list for `category` in `add_observation` and `observe_memory`, with validation equal to commit. Reconcile with `show-existing-observations-before-append` if it has merged.
- [ ] 4.4 Teach the list form in the scaffold skill's capture guidance: add a second category only when the statement must be found under both.

## 5. Proof and delivery

- [ ] 5.1 Run the scoped tests for every module touched, by failure-name diff against the base, and the full corpus once before the PR.
- [ ] 5.2 Run filter p95 through `latency-measurements.yml` before and after merge, and record both run ids in design.md.
- [ ] 5.3 Run the smallest decisive real-model check under the eval-loop skill:
  - agents choose two categories when a statement needs both, and one when it does not;
  - an agent tells a served `goal` line apart from a preference.

  State its cost in the programme ledger first.
- [ ] 5.4 Add a user note, open the PR, pass a blind review, merge, release, and confirm on the installed service that a `[requirement, constraint]` line is found by a constraint search.
- [ ] 5.5 Archive this change with `openspec archive`.
