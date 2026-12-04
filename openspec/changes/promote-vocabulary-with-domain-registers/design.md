# Design

## Context

The product has 16 registries on one contract (`src/exomem/vocabulary/__init__.py:36-76`).
`manage_memory(operation="schema.save")` takes a hash-guarded delta and a reason (`commands.py:14826-14900`, `vocabulary/contract.py:852`).
`registry.commit` keeps history and records each added key as a promotion (`vocabulary/registry.py:929-976`, `promotions.py:327-352`).
An owner's save takes effect at once.

The canonical `referent-promotion` spec reverts a registry addition by a `remove` save: the key is removed when nothing uses it, and deprecated otherwise.
`remove` is allowed only where the registry declares a usage check.
Document forms, statuses, planning values, sync providers, capture-date name formats, page fields, source formats and sensitivity classes declare none.
A replacement of a page keeps only the sensitivity classes that are still active (`replace.py:644-649`), and `sensitivity_classes.validated` (`sensitivity_classes.py:71-91`, used at `records.py:281`) refuses a class that is not active.

The canonical `semantic-unit-language` spec lets a reviewed registry extension add a rich kind.
The code refuses an added kind once the registry file exists (`commands.py:14293-14306`) and marks that refusal as debt.

Every page binds the semantic-language registry's whole content hash (`semantic_contract.py:1587-1589`).
A change to that hash re-parses every page (`semantic_contract.py:5385-5392`) and makes embedding proofs stale (`embeddings.py:2041`).

## Decisions

### 1. Note types: the write side of `add-note-type-registry`

This change delivers S4b, the write side that `add-note-type-registry` planned. That change's recorded S4b decisions hold:

- Partition kinds (`project`, `domain`, `medium`, `none`) and stem kinds (`slug`, `dated`, `started`) are closed values that code implements. The shipped pack reproduces today's layout.
- A promoted type names a registered parent. It inherits as the `note-type-registry` requirement "Promoted note types inherit their parent's attributes" states: every attribute except `folder`, `index_row` and `profile`. A compiled type declares its own folder.
- The typed writer reads folders, partitions, stems, required fields, statuses, sections, claim sections and typed fields from the registry.
- The notes index counts each compiled folder, including a new one.
- The generic `fields` tool parameter stays deferred until a vault type declares typed fields of its own.
- Single-key comparisons on `entity`, `source`, `evidence` and `collection` that classify a vault page's type become role or attribute predicates. A recorder that checks a page it writes itself keeps its literal with a reason.

### 2. Entity-type behaviour as registry data

Code that branches on an entity-type key reads entity-type data instead:

- `claim_sections` names the section that holds a page's conclusion. It replaces the `decision` branch in `claims.py:133`.
- `optional_frontmatter` already lists the extra fields a type takes, such as `project` and `decision_status` for `decision`, and `domain` for `concept`. A new attribute, `frontmatter_values`, names a field's allowed values, so saved overlays need no migration. The decision statuses (`link.py:73`) become the allowed values of `decision_status`. This replaces the branches in `link.py:311`, `link.py:641-667` and `link.py:817`.
- A closed trait `person` marks the person family for the census (`relation_census.py:1355`) and for working-set name resolution (`working_set_resolve.py:3065`, `:3081`).

A child type inherits all three from its parent.
The requirement that forbids a literal entity-type comparison covers only these three behaviours.
Entity types already carry `cue_nouns` as pack data that a vault can set (`entity_types.py`). The lists `_PERSON_NOUNS` and `_TYPE_NOUNS` in `referent_resolution.py:86-131` are separate word lists in code that decide a referent's type. They stay as debt that the change moving word lists to model judgement owns. Source kinds gain `path_label`, `requires_url`, `reserved_path` and `working_context` as data, and the working-set categories come from semantic-category aliases (task 5.1 of `add-vocabulary-registries`).
That task's line "key relation behaviour on family" is dropped: the repository rule forbids branching on a `family` value.

### 3. Kinds and labels on the shared contract

Semantic kinds and the label registries (verdicts, belief levels, modalities, inference modes, dimensions) move onto the shared registry contract, beside categories.
They save as deltas, keep history, write promotion records and revert in one call. The leg that refuses an added kind is removed.

- **Takeover preview.** A save that adds a heading spelling can turn existing headings into units, and a kind with a claim trait turns them into claims. A spelling is a kind's key, an alias or a language label (`kinds.yaml:3-6`). So every such save first returns a preview: how many pages have a heading that the spelling would take over, and up to five example paths. The save commits only when `review` holds the preview's `review_token`, the reviewed-preview pattern of a weak relation (`name-every-relation`) and of a profile page (`semantic_writes.require_profile_preview`). The count reuses the lexical store's stored-heading count (`lexstore.heading_unit_counts`), which the label-change sentence already reads (`memory_schema._stored_heading_counts`). An unknown count is reported as unknown, never as zero. A promoted kind may declare claim traits, behind this preview (decision 3 in the proposal).
- **Reserved heading.** A kind or alias may not match the relation-section heading that the markdown-relations grammar declares, because the relation parser consumes that section. Note-type sections and claim sections are not reserved: shipped kinds such as `claim` and `decision` already share their names by design.
- **A reverted kind captures no heading.** A reverted kind that pages use is deprecated with no replacement, and its headings become plain Markdown again. Page bytes do not change. A kind deprecated with a replacement keeps parsing as today.
- **Order of release.** The reader of saved kind and label sections ships one release before any writer, because older code reads those sections as errors.
- **Cost.** A kind or language-label save that changes heading spellings re-parses only the pages whose headings match the changed spellings. Each page's parse state keeps the heading forms it spells, and the save prepares that re-parse before the commit (`kind_takeover.prospective_change`, `semantic_contract.prepare_heading_enrichment`). A page that the catalogue does not hold as it is on disk re-parses too. An ordinary save that overlaps this preparation runs slower while it runs; this change accepts that cost, because heading saves are rare and reviewed. The absolute latency budget of an ordinary save belongs to a separate change. A save that changes anything beside kind, alias and language-label heading data, such as a category or the verdict labels, still re-derives every page, as a category save does today. Task 3.4 records the drill at the load target, and task 3.5 is the selective re-parse.

Every vocabulary set is promotable, semantic kinds included. The line in `activate-agent-led-vocabulary-evolution` that forbids an agent to introduce new semantic kinds does not carry into the canonical specs.

### 4. Every promotion is recorded

A writer that registers a key on its own (source kinds, domains, document forms) records the promotion after its batch commits, through the same recorder as `registry.commit`.
A writer that meets a deprecated key with no replacement writes the value as unregistered, which surfaces as a finding, and does not select the deprecated key.

### 5. One-call revert on every registry

A registry with a usage check keeps today's rule: remove an unused vault key, otherwise deprecate it and list the dependants.
A registry without a usage check reverts by deprecation, always, without counting. This adds no counter and no page walk, and the revert preview (`promotion_revert.py:441`) reads no usage for it. The eight registries above, semantic kinds and the label registries follow this rule.
A deprecated sensitivity class keeps applying to every page and Records row that carries it, so a revert never strips a label. A write may keep a deprecated class that it already carries but may not add one. Task 4.4 changes the replacement and the validator.
A deprecation that a revert produces names a replacement where its registry needs one: the parent for an entry with a parent, and for a status the first shipped status of the same `class` (`lifecycle_statuses.pack_status_for_class`).
A deprecation that a revert produces for a vault relation, kind or category with no parent carries no replacement; pages and edges that use it stay readable. Naming the generic relation instead would turn typed edges into plain links. Every other deprecation keeps the canonical rule: an active replacement, with rename chains allowed. The `deprecate` verb enforces that rule. The stored-registry validators (`semantic_language_registry.py:1698-1704`, `registry.validate_replacements`) accept a no-replacement deprecation of a parentless vault relation, kind or category, because the overlay does not record which verb produced it. `relation-vocabulary-evolution` gains a requirement for the relation case.
The canonical requirement "Each promotion reverts in one call" is replaced by one requirement per behaviour, because its refusal of `remove` in a registry without a usage check no longer applies.

### 6. Teaching new entries

Bootstrap's vocabulary section already lists keys added in the last 14 days, at most `NEW_KEYS` per registry.
Each listed key carries its description, cut to one line of at most 120 characters, for registries whose entries have one (relations, kinds, categories, note types, statuses).
The section's byte bound stays. The populated-vault bootstrap fixture gains new keys with full-length descriptions in every listed registry, so its bound test covers the worst case. A vault entry's `teach` stays forbidden so that pack teaching lines stay product text.

### 7. Domain ties in one table

A new overlay-only registry, `vocabulary-topics` (`_Schema/vocabulary-topics.yaml`, empty shipped pack), holds the ties.
Each entry names a registry, a key in it and its `topics`.
It has the substrate's inspect, save, history, restore and promotion record.

Three shapes were weighed:

- A `topics` field on each entry would put the tie inside the registry's content hash. Retagging a kind or category would re-parse every page, and retagging a relation would change the relation save guard.
- An overlay file per domain would make a key's meaning depend on the page's domain, and a page can have several domains or none.
- Registry instances allow one instance per page and are keyed to privacy scopes.

One table keeps one meaning per key and stays out of every hash that pages bind.

Rules:

- The tie is soft. A tied entry stays valid on every page and only ranks first in its domains. A page gets some of its domains from carriers at read time, so a hard tie would make existing pages invalid whenever a carrier changes.
- A domain inherits the ties of its ancestors.
- A topic that names no registered domain is a finding, not a refusal.
- Keys and aliases stay unique across the vault.
- A domain's removal counts its ties as dependants.
- A tie is not usage of its entry. A tie to a key that its registry no longer holds is a finding and is ignored.
- A tie is served only to a caller who can admit the tied entry, so a tie never discloses a private key.

### 8. Where the register shows

- **Relation menu.** The menu sorts by fallback, tier, usage, rank and order (`relation_options.py:57-67`). A tie to the subject page's domains sorts after tier and before usage. The full order lives in one place, the `relation-vocabulary-evolution` requirement "The refusal menu ranks admissible relations from registry data and usage"; `vocabulary-promotion` defines only the page's domains. The page's domains are those its own `topics` and project keys resolve to through the topic carriers, with their ancestors. This is a subset of what the context catalogue reads: folder, tag and home carriers and membership relations are left out, because the menu adds no query or path lookup.
  Ranking by usage within a domain, with no tie, was weighed. Usage already ranks the menu; the tie adds the register that a vault states on purpose.
- **Maps response.** A `domain_registers` block, beside `domain_profiles`, serves up to eight tied keys for each domain whose profile the response serves, ordered by registry then key, with a count of keys left out. Only a profile page makes a turn touch a domain today, so a domain without a profile page has no register in maps; it still has one in `inspect` and on the menu. The block reads registry data, not pages, so no withheld page affects it. It follows the three rules of every profile block: its own size budget (`budgets.domain_registers_max_chars`), the continuity token (an unchanged register is sent as `unchanged`), and the start-of-turn hook, which renders it outside its render ceiling.
- **Inspect.** `schema.inspect` on `vocabulary-topics` filters by domain and marks inherited ties.

Entity-type resolution is an exact lookup and category offers are not ranked, so neither changes.

### 9. Pack-only fields

- `generic`: the generic relation is a single product role, not vocabulary.
- `frontmatter_fields`: binding a relation to a frontmatter field changes how every page's frontmatter is read. A later change may open it.
- `teach`: pack teaching lines are product text; a vault entry is taught from its description.
- The page-field pointer role protects append-only pages.
- `behaviours`: a vault relation may declare behaviours from the closed set (decision 2 in the proposal). A vault relation deprecated with no replacement, as a revert of a root relation is, keeps the behaviours it inherits and drops those it declared, so a revert undoes a wrong behaviour even when edges use the relation. A relation deprecated with a replacement keeps them, so a rename does not change old edges; without that rule a deprecated relation's edges keep behaving (`relation_registry.py:316-319`).

### 10. Note-type contract and status admission

- The experiment `outcome` rule becomes a typed field of the `experiment` type whose values are the verdict registry's keys. A write refuses `outcome` on a page whose note type does not declare the field (`vault.py:270-273`), so a promoted child of `experiment` takes it. The accepted set is unchanged for the shipped packs.
- Every site that reads a note type case-folds and strips it before the lookup.
- The claim store binds to the note-type registry's digest, so a save or restore reaches claim scope at the next read.
- A caller who cannot admit the status overlay classifies against the shipped pack instead of losing every classification. An unfamiliar label stays opaque, so denied absent and denied present overlays stay indistinguishable.

### 11. Dependencies and archive order

The weak-relation preview gate (`FALLBACK_RELATION_NEEDS_REVIEW`) comes from `name-every-relation` (open PR #3507), which this change builds on. Tasks 3.6 and 4.3 and the `heard_of` scenario wait for that change to merge.
The requirement that a promoted relation may declare behaviours carries out decision 2 in the proposal.

This change takes over `add-note-type-registry` tasks 2.2 to 2.17 (S4b), and those tasks name this change as their owner.
This change owns the S4b write side, so it removed the two S4b note-type requirements and the claim-store exception sentence from that change's delta, and adds their replacements in its own.
The two changes touch no common requirement, so they archive in either order.

## Out of scope

- Shipped domain packs (decided against for now: decision 1 in the proposal).
- Language packs, the move of word lists (`_PERSON_NOUNS` and `_TYPE_NOUNS` included) to model judgement, and nudges for repeated unregistered values.
- An alias that differs per domain.
- The generic `fields` tool parameter.
