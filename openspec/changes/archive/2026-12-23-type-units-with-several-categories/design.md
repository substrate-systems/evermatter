## Context

A semantic unit carries one `kind` and one category. The category is stored three ways: `category_raw` as written, the authored canonical `category_key`, and the registry-resolved `category`.

- The lexical store keeps registry-independent rows: `semantic_units.category` is `normalize_label(category_raw)`, written by `unit_rows.py`. The registry resolves it at read time.
- The graph store keeps the same value in `graph_nodes.unit_category`.
- Categories are open registry data. Code reads what a category does only through closed traits (`semantic_kinds.KIND_TRAITS`), via `categories_with(trait)`.

An inventory of `src/evermatter` at this change's base found 76 places that read a unit's category. Each has a ruling in D11.

## Goals / Non-Goals

**Goals**
- A unit carries an ordered set of categories. Every reader that asks whether a unit means something sees all of them.
- No wire field changes its type. No unit that parses today with one valid category changes its reference.
- An agent can read what a category means, and which skill applies to it, when it meets one. Bootstrap does not grow.
- A served profile line says which categories it carries, so an agent can tell a goal from a preference.

**Non-goals**
- No change to `kind`: a unit still has exactly one kind.
- Pack changes are limited to two: shipped category `question` gains the existing `question` trait, and shipped category `goal` is added with no trait. No other shipped entry changes.
- Goal capture and enforcement stay separate. This change adapts the reader that `serve-standing-rules` shipped.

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
- The CLI and REST accept text or an array of strings. Both retain support for encoded arrays and quoted strings.
- The adapter preserves text such as `true`. Each category must still start with a Unicode letter and pass the category grammar.
- The adapter rejects other input types before the writer can turn a number or object into an unintended label. A false refusal costs the caller one retry.

**What starts to parse differently:**
- A compact line whose bracket holds comma-separated valid labels, such as `- [Alice, Bob] met`, becomes a unit. A one-label line such as `- [Alice] met` already is one, so this keeps the grammar consistent.
- A rich block whose `category:` row holds a comma is emitted today with a title-derived category and an `invalid_rich_category` error. It now carries the listed categories, and its reference changes once.

### D2. Fields and storage

- `SemanticUnit` keeps `category_raw`, `category_key` and `category` for the primary, and gains `categories`: an ordered tuple of `(raw, key)` pairs, primary first. Resolved values are computed per read from the registry, as for the primary.
- `to_dict` and every unit wire shape keep the scalar fields. They add `categories` as a list of resolved keys only when the unit has two or more, so a single-category unit's wire output is unchanged.
- **Lexical store:** a new `unit_categories(parent_path, occurrence_key, position, category_key)` table.
  - Primary key `(parent_path, occurrence_key, position)`, so the per-page delete that every write and rederive runs uses the key prefix.
  - Index on `category_key`.
  - It follows `unit_row_keys`: one row per extra category, positions 1 and up. The primary stays in `semantic_units.category` and is not repeated.
  - `category_key` is the registry-independent normalized label, so no registry save makes a row stale.
- **Graph store:** the same rows in `graph_unit_categories`, keyed on the unit node, created by the graph's own row DDL (`epistemic_graph.create_row_schema`).
- **Summaries:** `structure_json` summaries and graph node `metadata` carry `categories` as an additive list. A reader that finds no list reads `[primary]`. `STRUCTURAL_FORMAT` does not change, because occurrence keys stay as they are.

### D3. Identity

An anonymous unit's reference is its fingerprint: `parent#unit-<fingerprint>` (`semantic_units._bind_identities`). A category is meaning, and a meaning edit already changes an anonymous reference, as a content edit does. That keeps stale-mutation protection: a writer holding an old reference cannot overwrite a unit whose categories changed.

- The signature keeps its present fields, built from the primary.
- It adds `categories` (the canonical keys, in order) only when there are two or more.
- A unit that parses today with one valid category keeps its signature, fingerprint and reference.
- The units that D1 names as parsing differently change their reference once.
- An anchored unit keeps its reference through any edit.
- The writer docs say that changing any category of an anonymous unit gives it a new reference.

### D4. Traits

`language.unit_has(unit, trait)` is true when the unit's kind or any of its categories carries the trait. Retrieval, routing and review classify units through it. Candidate SQL uses `categories_with(trait)`. The kind alone governs structure and metadata. A category with `credence` cannot make a unit a belief or permit a credence field.

**Positions and standing rules.** `serve-standing-rules` leaves a unit that carries `position` out of the standing-rules block. Under the union, a `[preference, constraint]` unit is a position and is served as one, not as a standing rule. The standing reader uses `unit_has` for both inclusion and position exclusion.

### D5. Filters

`unit.category` and `unit.category_key` stay string fields with today's operators. Each predicate is evaluated over every category of the unit:
- `$eq` and `$in` match when any category matches.
- `$ne` matches when no category equals the operand.
- `$contains` keeps its substring meaning, and matches when any category contains the operand.
- `$exists` is unchanged. `$all` stays refused, as for every string field.

A positive `unit.category` equality or inclusion can seed a search. SQL joins the primary category and kind fallback to a secondary lookup with `OR`. The independent `IN` subquery seeks matching keys in `unit_categories` and finds occurrences by parent and unit reference. The graph uses node keys. SQLite can use an index for each arm. A match in both arms proposes the unit once.

When a parent index drives the read, each selected unit probes its own secondary rows with `EXISTS`. Profile curation uses the same approach within each page. This avoids collecting every matching unit in the vault for each chunk.

`unit.category_key` compares authored keys. It supplies no category seed. Eligibility checks the primary column for a single category. A lookup by parent and occurrence leaves a unit with extra rows undecided until the exact check. Existence keeps its scalar test. No negative, substring or arbitrary Boolean filter promises an indexed seed. The exact check evaluates the predicate on the interpreted unit.

### D6. Definitions and skills on demand

- Category entries gain two optional attributes in the categories registry only:
  - `teach`: at most 160 characters;
  - `skill`: the name of the skill that applies to units of the category. A save checks only its shape, because skills can be added later. A read serves the name only when it resolves to a skill the caller can see (`skills_context.live_skills`); otherwise it serves `skill_state: unresolved` and no name.

  Kinds and relations keep their own `teach` rule, and no other registry changes.
- `schema.inspect` with subject `categories` returns each entry's `description`, `teach` and `skill`, with the same resolution rule.
- The shipped `goal` entry carries a `teach` line.
- The shipped context-roles registry (`_scaffold/_Schema/context-roles.yaml`) adds `goal` to the `preferences` role's `categories`. This role also selects ordinary working-set items. Goals share its existing budget and can displace preferences. They keep their category in provenance. The mapping adds no cue or position trait.
- Curation reads roles with `projection: curation`. A visible, live page outside the profiles must belong to the domain or have a link from the profile. The page and the current unit must pass the profile's freshness checks. Within the existing limits, the unit supplies evidence for review. Only an explicit edit changes the profile.
- Bootstrap does not change.

### D7. Profiles

Each served profile line that is a semantic unit carries `categories`. The block carries `category_definitions`: for each category its lines use, the `teach` line or else the `description`, and the `skill` when set.

Profile lines are budgeted first. Definitions fill what is left of `budgets.profiles_max_chars`, and a definition that does not fit is counted in `definitions_omitted`, an integer, never in `omitted`. The compact reply keeps `definitions_omitted`. The hook shows the count beside other omissions, even when the profile lines fill their budget. A reader uses `schema.inspect` only in the page's registry. An unknown scope leaves the meaning unresolved. These readers change:
- `session_units.serve` adds `categories` to each `{ref, text}` line.
- `domain_profiles.item_line` writes `[goal]` before the text, so the budget counts what the hook writes.
- The retrieve-nudge hook renders the category prefix and one definitions line. `scripts/refresh-skill-contract.py` embeds the service formatters in `src/evermatter/_hooks`. Packaging copies that hook to the plugins.
- Each line uses its page's admitted category registry. Each vault definition names the served lines it covers. A client may still hold a different meaning from an earlier turn. Only shipped meanings apply across registries. A changed meaning refreshes the profile even when the words on its page stay the same.
- `recall_summary` keeps `category_definitions` in the compact block, and `categories` on each item.

### D8. Writes

- `add_observation` and `observe_memory` accept `category` as a string or a list of strings.
- Validation runs the parser's list rules, so validate and commit agree.
- An update with a new list replaces the whole list, and an update without `category` keeps it.
- With the same kind and text, a category change keeps omitted context, tags, attribution, dates and relations. This applies to authored links and stored relationships. An explicit replacement still takes effect. Rewriting the text or changing the kind retains the existing update rules. Assessment and supersession keep their own rules.
- `show-existing-observations-before-append` owns read proofs. When that change adds the check, it must cover every populated category in the list.

### D9. Migration through the parser pass

- The grammar change raises `semantic_index.PARSER_VERSION`, because a newer parser must not reuse an older parser's interpretation of the same bytes. `STRUCTURAL_FORMAT` does not change.
- The lexical `SCHEMA_VERSION` does not change. A lexical bump leaves every catalogue behind this build (`vault_store/rederive.py`), so all lexical reads would stop until a full rebuild. The new tables are created with `CREATE TABLE IF NOT EXISTS`. `unit_categories` is created in the shared catalogue DDL (`create_catalogue_schema`), which both the file-mode sidecar setup and the store's owner schema run. `graph_unit_categories` is created in `epistemic_graph.create_row_schema`, which the store's owner schema also runs.
- File graphs advance to schema 19. An older graph lacks the secondary rows and must rebuild before it can answer a category search. File readers wait for the rebuild even if only one category appears in their vault. Current store readers use the owner version. During an upgrade, they check for each table because the pass creates it before it stamps the version.
- **Store mode.**
  - The owner schema rises to version 15, `UNIT_CATEGORIES_OWNER_VERSION`, whose pass fills the new rows.
  - `SERVING_OWNER_FLOOR` stays at 13, so answers keep serving during the pass. That holds because every reader of the new rows treats a parent the pass has not reached as unproven (below).
  - `SERVING_CHECKED_THROUGH` moves to 15 in the same change, after those readers are checked. Without the move, the build refuses during its pass.
- The parser pass rederives every page and fills the new rows. During the pass, the existing `serve-recall-during-parser-pass` behaviour applies:
  - a parent the pass has not reached is a page hit, not a unit match;
  - only current units qualify a page for a unit filter;
  - results lead with the warning that they may be incomplete.

  A missing extra category on an unreached page therefore never reads as an exact miss.
- **Vectors.** The vector coverage proof includes the parser version, so the pass embeds every unit again, as every earlier parser bump has. This is the main cost of the release. Task 2.3 measures it with the pass.
- **Rollback.** Revert the release. The older parser ignores the new tables and parses a multi-category line as it does today.

### D10. Measurement

- **Pass duration.** Run the parser pass and re-embed once on a synthetic vault at realistic counts, on a local machine after `harness resources admit`. The figure goes to the programme's private evidence. This design records only whether the release note must warn about a long pass.
- **Filter latency.** The latency suite's synthetic vault gains multi-category units, and its cases gain a `unit.category` filter. Each arm records its p95 in the JUnit results from `latency-measurements.yml`. Release evidence cites the runs before and after merge.

### D11. Category readers (76 sites)

**SET** means the reader tests all of a unit's categories. **PRIMARY** means it keeps the single primary. **DS** marks a reader whose candidate source is a SQL column or stored summary, so it also reads the new table or list.

| Module | Sites | Ruling |
|---|---|---|
| `semantic_units.py` | structural summaries and rebuild (529-538, 662-708, 782); per-unit resolution (1361, 1504) | SET, DS |
| `semantic_units.py` | `SemanticUnit` fields and `to_dict` | PRIMARY plus list (D2) |
| `semantic_units.py` | `_semantic_unit_signature` | D3 |
| `unit_rows.py` | `build`, `lexical_columns` | SET, DS: emits `unit_categories` rows |
| `lexstore.py` | `_UNIT_AXIS_COLUMNS`, `_selected_axis_labels`, `_SelectedUnits.predicate` | SET, DS. D5 distinguishes resolved category seeds, parent probes and authored-key checks. |
| `lexstore.py` | `_SelectedUnits.matches`, eligibility unit dicts | SET |
| `lexstore.py` | `excluded_categories_by_parent` | SET: a unit is excluded when any category is excluded |
| `lexstore.py` | `unit_categories_of`, `units_of` | SET: return the category set per unit |
| `lexstore.py` | `_unit_hit` | PRIMARY plus list |
| `structured_filters.py` | field sets, `_predicate_seed`, `unit_view`, `foreign_entry` | SET (D5) |
| `find.py` | staleness check (3756), `unit_view.update` (6342) | SET: compare the list |
| `find.py`, `find_types.py`, `retrieval_models.py` | hit shapes | PRIMARY plus list |
| `epistemic_graph.py` | `unit_category` column, node query, `_plan_matches` | SET, DS: `graph_unit_categories` |
| `epistemic_graph.py` | `_question_label_clause`, `_QUESTION_CATEGORIES` | SET. Reads the `question` trait instead of the two names; C4 fixed here. |
| `epistemic_graph.py` | node and edge metadata | PRIMARY plus list in metadata |
| `vocabulary/usage.py` | `categories()` counts | SET, DS: one count per category |
| `dreamer_families.py` | term labels, curation candidates, category filter | SET, DS |
| `audit.py` | routing facets, claim terms | SET |
| `audit.py` | question aging (7548) | SET. Reads the `question` trait instead of `"question"`; C4 fixed here. |
| `positions.py` | `categories_with("position")` test | SET (D4) |
| `working_set.py` | method lane seed, conclusion pages, role-lane shortcuts, `_carry_roles`, `_unit_categories`, `names_subject` | SET |
| `working_set.py` | lane provenance label; `LaneItem` | PRIMARY plus list |
| `working_set_state.py` | `CANONICAL_CATEGORIES` seed | SET. The name list stays as reported debt (C4). |
| `context_views.py`, `context_task.py`, `procedure_approval.py` | topic union, role selection, method units | SET |
| `context_roles.py` | `CONCLUSION_CATEGORIES` | No unit read. Reported debt (C4). |
| `topic_brief.py` | served `category` string | PRIMARY: a list would break the wire shape. `categories` is added beside it. |
| `artifact_role_review.py` | `procedure`, `outcome`, `synthesis` name tests | SET over the same names. Reported debt (C4, C11), unchanged. Replacing them needs shipped entries for `procedure`, `outcome` and `result`, which would change how existing vaults resolve those labels. That is its own decision. |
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
| `session_units.py`, `domain_profiles.py`, `recall_summary.py`, retrieve-nudge hook | profile lines | D7 |
| `governance/egress.py` | `_UNIT_FIELDS` | Adds `categories`. A restricted reader receives only categories that pass the same rule as the primary. |
| `vocabulary/registry.py` | category entry grammar | D6: `teach` and `skill` on category entries |
| collection facets (`collection_claims.py`, `structured_collections.py`, `records_disposition.py`) | consume multi-valued facets | No change |

Write-side parse and validation sites (`semantic_units.py`, `observe_memory.py`, `public_tools.py`, `operation_entries.py`, `semantic_authoring.py`) take the list form under D1 and D8.

## Risks / Trade-offs

- **Over-tagging.** An agent may attach every plausible category, and every reader then widens. Mitigation: the capture guidance says to add a second category only when the statement must be found under both. The real-model check measures over-tagging against single-category controls.
- **Re-embed cost.** The parser pass embeds every unit again (D9). D10 measures it before release.
- **Brackets that become units.** Comma lists of valid labels in brackets now parse (D1). Review and search show them as units from then on.

## Migration Plan

1. Merge `serve-standing-rules` first where possible, so D4's switch of its reader lands with this change.
2. Release with the parser bump. The service runs the parser pass and serves under the parser-pass rules meanwhile.
3. Rollback: revert the release (D9).

## Open Questions

None. The naming ruling stands: "semantic-unit language". A unit's meanings are its categories, and "signal" is not a third name.
