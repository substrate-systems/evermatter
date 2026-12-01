# Design

## Context

The product has 16 registries on one contract (`src/exomem/vocabulary/__init__.py:36-76`).
`manage_memory(operation="schema.save")` takes a hash-guarded delta and a reason (`commands.py:14826-14900`, `vocabulary/contract.py:852`).
`registry.commit` keeps history and restore, and records each added key as a promotion (`vocabulary/registry.py:929-976`, `promotions.py:327-352`).
An owner's save takes effect at once.
A restricted principal's save is queued for review on entity types and relations, and refused on every other registry (`commands.py:14081`).

A vault relation already ranks before core relations on the refusal menu (`relation_options.py`).
Bootstrap ranks keys by use and marks a new key for 14 days (`vocabulary/bootstrap.py:109,130`).

The canonical spec `semantic-unit-language` ("Registry-Driven Rich Kinds") already says a reviewed registry extension adds a rich kind without a code release.
The code refuses that addition once the registry file exists (`commands.py:14293-14306`), and marks the refusal as debt.

A domain carries a label, aliases and a parent chain (`source_taxonomy.py:1312-1324`).
Topic carriers join a project key, folder or tag to domains at read time (`topic_carriers.py`).
Homes and profile pages name their domains with `topics`.

## Decisions

### 1. One path for pack and vault entries

A vault entry is read, ranked, validated, offered, taught and recalled through the same code as a pack entry.
The registry schema names its pack-only fields: `behaviours`, `generic`, `frontmatter_fields`, `teach` and the page-field pointer role.
A vault entry cannot set them; it inherits behaviours from its parent, as today.
Teaching changes in one place: bootstrap teaches a vault entry from its `description`, because `teach` stays pack-only so that one vault's words never reach another vault.

### 2. Kinds and labels on the shared contract

Semantic kinds and the label registries (verdicts, belief levels, modalities, inference modes, dimensions) move onto the shared registry contract, beside categories.
They then save as deltas, keep history, write promotion records and revert in one call.
The leg that refuses an added kind is removed.

A new kind changes how every page parses, so two guards come first:

- A kind or alias that would capture a heading the product reserves (`Relations`, and the other structural headings) is refused at validation.
- The reader of saved kind and label sections ships one release before any writer, because older code reads those sections as errors.

The active change `activate-agent-led-vocabulary-evolution` holds a requirement that an agent's definition "SHALL NOT introduce … new governed semantic kinds".
That change is not canonical yet. Its owner rules on that line before archiving it; this change does not edit it.

### 3. Every promotion is recorded

`source_taxonomy.py` writes auto-registered keys through `registry_history.plan_snapshot`, which writes no promotion record.
It calls the same recorder as `registry.commit`, so a source kind, domain or document form that registers itself surfaces once in the next session, like a saved key.
A bulk writer adds one record per originating write, as `referent-promotion` already requires.

### 4. One-call revert on every registry

A revert removes the key when its usage reads zero.
It deprecates the key when pages use it, or when the registry has no usage check.
The result names which one happened.
A deprecated key stays readable on existing pages and drops out of offers.

### 5. Entity-type traits replace key branches

`link.py` (decision handling), `claims.py:133` and `relation_census.py:1355` branch on an entity-type key or family.
Each reads a declared trait instead.
A promoted child type inherits its parent's traits, so it behaves like its parent.
`traits` is a closed set that the entity-type schema declares, so code may branch on it under the repository rule.

### 6. A domain register is `topics` on the entry

Three shapes were weighed: a `topics` field on each entry, a separate overlay file per domain, or a registry instance per domain.
This change uses `topics` on the entry.

- One key keeps one meaning in a vault. With overlays per domain, a word's meaning would depend on the page's domain, and a page can have several domains or none.
- One history, restore, promotion record and digest per registry stay as they are.
- Registry instances allow one instance per page and are keyed to privacy scopes, so they do not fit.

Rules:

- A registry opts in by listing `topics` in its fields. Relations, entity types, categories, kinds, statuses and note types opt in first.
- `topics` is editable in place on an existing entry.
- An entry with no topics is global.
- A domain inherits the entries tied to its ancestors, as profiles do.
- A topic that names no registered domain is a finding, not a refusal.
- Keys and aliases stay unique across the vault.

The tie is soft, pending the owner's choice: a tied entry stays valid everywhere and only ranks first in its domains.

### 7. Where the register shows

- **Writing.** The relation menu, entity-type resolution and category offers rank tied entries first when the page's topics resolve to that domain or a descendant.
- **Reading.** Each served domain profile carries up to eight register keys inside its own budget. The most-used keys come first.
- **Inspecting.** `schema.inspect` accepts a `topics` filter and returns the domain's register, inherited entries marked.

A domain with no profile page gets the write-time ranking and `inspect`, and no maps lines.

### 8. Cost

Ranking reads the in-memory registry snapshot, which the cap bounds at 512 vault entries per registry, and adds no projection or query.
`topics` stays out of the relation-registry hash that the graph binds, so retagging an entry does not rebuild the graph.
A domain's removal counts the entries tied to it, so a tied domain is not removed silently.

## Out of scope

- Shipped domain packs (pending the owner's choice).
- Language packs and the move of word lists to model judgement.
- Nudges for repeated unregistered values.
- An alias that differs per domain.
- Note-type promotion through the typed note writer and entity cue nouns, unless the owner of `add-note-type-registry` and `add-vocabulary-registries` agrees to move those tasks here.
