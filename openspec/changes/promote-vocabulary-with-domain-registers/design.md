# Design

## Context

The product has 16 registries on one contract (`src/exomem/vocabulary/__init__.py:36-76`).
`manage_memory(operation="schema.save")` takes a hash-guarded delta and a reason (`commands.py:14826-14900`, `vocabulary/contract.py:852`).
`registry.commit` keeps history and records each added key as a promotion (`vocabulary/registry.py:929-976`, `promotions.py:327-352`).
An owner's save takes effect at once.

The canonical `referent-promotion` spec reverts a registry addition by a `remove` save: the key is removed when nothing uses it, and deprecated otherwise.
`remove` is allowed only where the registry declares a usage check.
Document forms, statuses, planning values, sync providers, capture-date name formats, page fields, source formats and sensitivity classes declare none.

The canonical `semantic-unit-language` spec lets a reviewed registry extension add a rich kind.
The code refuses an added kind once the registry file exists (`commands.py:14293-14306`) and marks that refusal as debt.

Every page binds the semantic-language registry's whole content hash (`semantic_contract.py:1587-1589`).
A change to that hash re-parses every page (`semantic_contract.py:5385-5392`) and makes embedding proofs stale (`embeddings.py:2041`).

## Decisions

### 1. Note types: the write side of `add-note-type-registry`

This change takes over S4b of `add-note-type-registry`, by agreement with that change's owner. Its recorded decisions hold:

- Partition kinds (`project`, `domain`, `medium`, `none`) and stem kinds (`slug`, `dated`) are closed values that code implements. The shipped pack reproduces today's layout.
- A promoted type names a registered parent and inherits its role, flags, partition and stem kinds. A compiled type declares its own folder.
- The typed writer reads folders, partitions, stems, required fields, statuses, sections, claim sections and typed fields from the registry.
- The notes index counts each compiled folder, including a new one.
- The generic `fields` tool parameter stays deferred until a vault type declares typed fields of its own.
- Single-key comparisons on `entity`, `source`, `evidence` and `collection` become role or attribute predicates.

### 2. Entity-type behaviour as registry data

Code that branches on an entity-type key reads entity-type data instead:

- `claim_sections` names the section that holds a page's conclusion. It replaces the `decision` branch in `claims.py:133`.
- `optional_frontmatter` names the extra fields a type takes, such as `project` and `decision_status` for `decision`, and `domain` for `concept`. It replaces the branches in `link.py:311`, `link.py:641-667` and `link.py:817`. Decision statuses move to the lifecycle-status registry.
- `cue_nouns` becomes the only source of the nouns that resolve a referent's type, replacing the lists in `referent_resolution.py:86-131`.
- A closed trait `person` marks the person family for the census (`relation_census.py:1355`).

A child type inherits all four from its parent. Source kinds gain `path_label`, `requires_url`, `reserved_path` and `working_context` as data, and the working-set categories come from semantic-category aliases (task 5.1 of `add-vocabulary-registries`).
That task's line "key relation behaviour on family" is dropped: the repository rule forbids branching on a `family` value.

### 3. Kinds and labels on the shared contract

Semantic kinds and the label registries (verdicts, belief levels, modalities, inference modes, dimensions) move onto the shared registry contract, beside categories.
They save as deltas, keep history, write promotion records and revert in one call. The leg that refuses an added kind is removed.

- **Reserved headings.** A kind or alias may not match a heading that the product parses for structure. The set is derived, not listed: the relation-section heading that the markdown-relations grammar declares, plus every section and claim section that the note-type registry declares.
- **A deprecated kind captures no heading.** A reverted kind that pages use is deprecated, and its headings become plain Markdown again. Page bytes do not change.
- **Order of release.** The reader of saved kind and label sections ships one release before any writer, because older code reads those sections as errors.
- **Cost.** A kind or category save changes the registry hash and re-parses every page, as an owner's category save does today. Task 3.4 measures a kind save on a generated vault at the load target before agents get kind promotion. If the re-parse runs longer than ten minutes there, kind promotion stays an owner save and the measurement is recorded in the change.

The owner's direction that all vocabulary is promotable supersedes the line in `activate-agent-led-vocabulary-evolution` that forbids an agent to introduce new semantic kinds; that change's owner does not carry the line forward.

### 4. Every promotion is recorded

A writer that registers a key on its own (source kinds, domains, document forms) records the promotion after its batch commits, through the same recorder as `registry.commit`.
A writer that meets a deprecated key with no replacement writes the value as unregistered, which surfaces as a finding, and does not select the deprecated key.

### 5. One-call revert on every registry

Each of the eight registries without a usage check gains one: the count of pages, plan items or settings that carry the key, as its adapter defines.
The canonical revert rule then holds on every registry: remove an unused vault key, otherwise deprecate it and list the dependants.
A deprecation names a replacement where the registry requires one: the parent for a relation or a typed entry, and for a status the first shipped status of the same `class` (`lifecycle_statuses.pack_status_for_class`).

### 6. Teaching new entries

Bootstrap's vocabulary section already lists keys added in the last 14 days, at most `NEW_KEYS` per registry.
Each listed key carries its description, cut to one line of at most 120 characters, for registries whose entries have one (relations, kinds, categories, note types, statuses).
The section's byte bound and the populated-vault bootstrap tests stay as they are; a vault entry's `teach` stays forbidden so that pack teaching lines stay product text.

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

### 8. Where the register shows

- **Relation menu.** The menu sorts by fallback, tier, usage, rank and order (`relation_options.py:57-67`). A tie to the subject page's domains sorts after tier and before usage. The page's domains are its own `domain` and `topics` fields and their ancestors, read from the draft and the in-memory domain registry, with no carrier lookup.
  Ranking by usage within a domain, with no tie, was weighed. Usage already ranks the menu; the tie adds the register that a vault states on purpose.
- **Maps response.** A `domain_registers` block, beside `domain_profiles`, serves up to eight tied keys per touched domain, ordered by registry then key, with a count of keys left out. The touched domains are the ones profile selection already computes. The block reads registry data, not pages, so no withheld page affects it.
- **Inspect.** `schema.inspect` on `vocabulary-topics` filters by domain and marks inherited ties.

Entity-type resolution is an exact lookup and category offers are not ranked, so neither changes.

### 9. Pack-only fields

- `generic`: the generic relation is a single product role, not vocabulary.
- `frontmatter_fields`: binding a relation to a frontmatter field changes how every page's frontmatter is read. A later change may open it.
- `teach`: pack teaching lines are product text; a vault entry is taught from its description.
- The page-field pointer role protects append-only pages.
- `behaviours`: pending the owner's decision 2. The recommendation lets a vault entry declare behaviours from the closed set.

## Out of scope

- Shipped domain packs (pending the owner's decision 1).
- Language packs, the move of word lists to model judgement, and nudges for repeated unregistered values.
- An alias that differs per domain.
- The generic `fields` tool parameter.
