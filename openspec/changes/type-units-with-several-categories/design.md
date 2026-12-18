## Context

A semantic unit carries one `kind` and one category. The category is stored three ways: `category_raw` as written, the authored canonical `category_key`, and the registry-resolved `category`. Each has a single column in the lexical store's `semantic_units` table and in the graph's `graph_nodes.unit_category`. Categories are open registry data. Code reads what a category does only through closed traits (`semantic_kinds.KIND_TRAITS`), via `categories_with(trait)`.

An inventory of `src/evermatter` at this change's base found 76 places that read a unit's category. Each has a ruling below.

## Goals / Non-Goals

**Goals**
- A unit carries an ordered set of categories. Every reader that asks whether a unit means something sees all of them.
- No existing unit changes its reference, and no wire field changes its type.
- An agent can read what a category means when it meets one, without bootstrap growing.

**Non-goals**
- No new trait, except giving shipped category `question` the existing `question` trait.
- No change to `kind`: a unit still has exactly one kind.
- The `standing` trait, goal capture, goal enforcement and the standing-rule readers belong to `serve-standing-rules`.

## Decisions

### D1. Grammar

- Compact: `- [a, b] text`.
- Rich: `category: a, b`.
- Each element follows the existing category grammar and canonicalization, and the list is split on commas.
- The order is the author's, and the first element is the primary category.
- At most 8 categories. A ninth is an error.
- Two elements with the same canonical key are an error that names the key.
- An empty element (`[a, , b]`) is an error.
- A bracket whose text breaks the grammar after splitting stays ordinary Markdown, as today, so workflow rows such as `[take: ]` remain untouched.
- The canonical rendering writes `", "` between elements.

### D2. Fields and storage

- `SemanticUnit` keeps `category_raw`, `category_key` and `category` for the primary, and gains `categories`: an ordered tuple of `(raw, key, resolved)` entries, primary first.
- `to_dict` and every unit wire shape keep the scalar fields, and add `categories` as a list of resolved keys only when the unit has two or more. A single-category unit's wire output is unchanged.
- Storage:
  - Lexical store: a new `unit_categories(unit_id, position, category_key, category)` table, indexed on `category`.
  - Graph store: the same rows in `graph_unit_categories`.
  - Stored `structure_json` summaries and graph node `metadata` carry the list.
  - The scalar columns stay and hold the primary.

### D3. Identity

An anonymous unit's reference is its fingerprint: `parent#unit-<fingerprint>`. So "adding a category keeps the reference" cannot hold for anonymous units. A category is meaning, and a meaning edit already changes an anonymous reference, as a content edit does. That keeps stale-mutation protection: a writer holding an old reference cannot overwrite a unit whose categories changed.

- The signature keeps its present fields, built from the primary.
- It adds `categories` (the canonical keys, in order) only when there are two or more.
- Every existing unit therefore keeps its signature, fingerprint and reference.
- An anchored unit keeps its reference through any edit.
- The writer docs say that changing any category of an anonymous unit gives it a new reference.

### D4. Traits

`language.unit_has(unit, trait)` is true when the unit's kind or any of its categories carries the trait. Every trait reader goes through it, so `standing` gets the union without a change of its own. `categories_with(trait)` stays for building candidate SQL.

### D5. Filters

`unit.category` and `unit.category_key` stay scalar-typed fields for validation, so existing filters keep compiling. They are evaluated over the unit's category set:
- `$eq` and `$in` match when any category matches.
- `$ne` matches when no category equals the operand.
- `$exists` is unchanged.
- `$contains` and `$all` are accepted on these two fields and test set membership.

This is a stated exception to "`$eq` on an array field is a validation error". The field reads as one value per category, so a filter written before this change keeps its meaning for single-category units and widens correctly for multi-category ones.

The candidate SQL joins `unit_categories`. The exact check runs on the interpreted unit, as today.

### D6. Definitions on demand

- `schema.inspect` with subject `categories` returns each entry's `description` and `teach`. A vault entry may now set `teach`; before, only the shipped pack could.
- Served profile lines carry `categories`. The profile block carries `category_definitions`: one `teach` line, or else the `description`, per category its lines use, at most 160 characters each. It counts inside `budgets.profiles_max_chars`, and a definition that does not fit is omitted and counted.
- Bootstrap does not change.

### D7. Writes

- `add_observation` and `observe_memory` accept `category` as a string or a list of strings.
- Validation runs the parser's list rules, so validate and commit agree.
- An update with a new list replaces the whole list, and an update without `category` keeps it.
- `show-existing-observations-before-append`: an append to a category reads that category. A unit with categories `[a, b]` counts in both category reads.

### D8. Migration and partial answers

- The lexical `SCHEMA_VERSION` and the store's owner schema both bump, and the rederive pass fills the new tables.
- Until a page's rows are rederived, a reader that needs every category reports `partial` and names the pass. It never reports an exact miss, through `SERVING_OWNER_FLOOR`, as other derived fields do.
- After the pass, a vault with no multi-category unit answers exactly as before.

### D9. Measurement

- **Rederive duration.** Measure the full pass once, on a synthetic vault generated at a realistic page and unit count, on a local machine after `harness resources admit`. It is a one-off duration figure for the release note, not a gate.
- **Filter latency.** Measure filter p95 through the nightly `latency-measurements.yml` before and after merge. The design records the run ids.

### D10. Category readers (76 sites)

**SET** means the reader tests all of a unit's categories. **PRIMARY** means it keeps the single primary. **DS** marks a reader whose candidate source is a SQL column or stored summary, so it also needs the new table or field.

| Module | Sites | Ruling |
|---|---|---|
| `semantic_units.py` | structural summaries and rebuild (529-538, 662-708, 782); per-unit resolution (1361, 1504) | SET, DS |
| `semantic_units.py` | `SemanticUnit` fields and `to_dict` | PRIMARY plus list (D2) |
| `semantic_units.py` | `_semantic_unit_signature` | D3 |
| `unit_rows.py` | `build`, `lexical_columns` | SET, DS: emits side-table rows |
| `lexstore.py` | `_UNIT_AXIS_COLUMNS`, `_selected_axis_labels`, `_SelectedUnits.predicate` | SET, DS: join `unit_categories` |
| `lexstore.py` | `_SelectedUnits.matches`, eligibility unit dicts, `excluded_categories_by_parent` | SET. A unit is excluded when any category is excluded. |
| `lexstore.py` | `unit_categories_of`, `units_of` | SET: return the category set per unit |
| `lexstore.py` | `_unit_hit` | PRIMARY plus list |
| `structured_filters.py` | field sets, `_predicate_seed`, `unit_view`, `foreign_entry` | SET (D5) |
| `find.py` | staleness check (3756), `unit_view.update` (6342) | SET: compare the list |
| `find.py`, `find_types.py`, `retrieval_models.py` | hit shapes | PRIMARY plus list |
| `epistemic_graph.py` | `unit_category` column, node query, `_plan_matches` | SET, DS: `graph_unit_categories` |
| `epistemic_graph.py` | `_question_label_clause`, `_QUESTION_CATEGORIES` | SET. Reads the `question` trait instead of the two names (C4 fixed here). |
| `epistemic_graph.py` | node and edge metadata | PRIMARY plus list in metadata |
| `vocabulary/usage.py` | `categories()` counts | SET, DS: one count per category |
| `dreamer_families.py` | term labels, curation candidates, category filter | SET, DS |
| `audit.py` | routing facets, claim terms | SET |
| `audit.py` | question aging (7548) | SET. Reads the `question` trait instead of `"question"` (C4 fixed here). |
| `positions.py` | `categories_with("position")` test | SET (D4) |
| `working_set.py` | method lane seed, conclusion pages, role-lane shortcuts, `_carry_roles`, `_unit_categories`, `names_subject` | SET |
| `working_set.py` | lane provenance label | PRIMARY |
| `working_set_state.py` | `CANONICAL_CATEGORIES` seed | SET. The name list stays as reported debt (C4). |
| `context_views.py`, `context_task.py`, `procedure_approval.py` | topic union, role selection, method units | SET |
| `context_roles.py` | `CONCLUSION_CATEGORIES` | No unit read. Reported debt (C4). |
| `topic_brief.py` | served `category` string | PRIMARY: a list would break the wire shape. `categories` is added beside it. |
| `artifact_role_review.py` | `procedure`, `outcome` | SET through traits. The name sets go: shipped `technique` gains `procedure`, and the pack ships `procedure`, `outcome` and `result` entries with their traits (C4 fixed here). |
| `artifact_role_review.py` | `synthesis` | SET over names. Reported debt (C11), unchanged. |
| `artifact_role_review.py` | candidate hash (137) | PRIMARY: hash stability |
| `artifact_role_review.py` | dedupe signature (234) | SET: whole tuple |
| `artifact_role_state.py` | exported rows | PRIMARY plus list |
| `sensed_model.py`, `sensing.py` | `UnitScope.admits` | PRIMARY: the `units-v1` instrument is frozen. Reported debt (C10). |
| `semantic_contract.py` | category feedback, page category set, counts | SET |
| `memory_schema.py` | page category sets, profiling observations, contract rules | SET: one profiling observation per category |
| `memory_schema.py` | examples | PRIMARY plus list |
| `semantic_census.py` | frequencies | SET. Unit totals stay per unit. |
| `semantic_writes.py` | routing facets, page-state signature | SET |
| `unit_moves.py` | generated anchor | PRIMARY: existing anchors stay stable |
| `observe_memory.py` | unit list output, claim classification | PRIMARY plus list |
| `observe_memory.py` | `_unchanged_unit`, round-trip equality | SET: a change to any category is a change |
| `context_pack.py` | unit display | PRIMARY plus list |
| `governance/egress.py` | `_UNIT_FIELDS` | Adds `categories`. A restricted reader receives only categories that pass the same rule as the primary. |
| collection facets (`collection_claims.py`, `structured_collections.py`, `records_disposition.py`) | consume multi-valued facets | No change |

Write-side parse and validation sites (`semantic_units.py`, `observe_memory.py`, `public_tools.py`, `operation_entries.py`, `semantic_authoring.py`) take the list form under D1 and D7.

## Risks / Trade-offs

- **Over-tagging.** An agent may attach every plausible category, and every reader then widens. Mitigation: the capture guidance says "add a second category only when the statement must be found under both". The real-model check measures over-tagging against single-category controls.
- **Wider review queues.** A unit with a `position` category and a `standing` category appears in both lanes. That is intended: each lane shows a different meaning.
- **Rederive cost.** The pass rewrites every unit row once. D9 measures it before release.

## Migration Plan

1. Merge `serve-standing-rules` first where possible, so this change's trait union covers its reader from the start.
2. Release with both schema bumps. The service rederives in the background and answers `partial` meanwhile.
3. Rollback: revert the release. The old schema version rebuilds the single-column tables from Markdown. A multi-category line then parses as invalid, as it does today, and is kept in the file.

## Open Questions

None. The naming ruling stands: "semantic-unit language". A unit's meanings are its categories, and "signal" is not a third name.
