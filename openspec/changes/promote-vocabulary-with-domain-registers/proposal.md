# Proposal

## Why

Evermatter keeps every category set in a registry: a shipped pack plus the vault's overlay.
An agent can already promote a new relation, entity type, status or other entry through `manage_memory(operation="schema.save")`.
The save keeps history, surfaces once in the owner's next session and reverts in one call.

The owner's direction is that promotion is the path for all vocabulary, and that a promoted entry is first class.
The owner also asked for a global register plus specialised vocabulary per domain.
Five gaps stand in the way.

1. Some promoted entries are second class.
   A saved note type joins the ranking but the typed note writer accepts only shipped types (`note.py:116-118`).
   Bootstrap teaches only pack entries (`vocabulary/registry.py:223-234`), so a promoted relation is never taught.
   Code that branches on an entity-type key (`link.py`, `claims.py`) misses a promoted child of that type.
2. Semantic kinds and their labels cannot be promoted.
   They save through an older whole-document route, which refuses an added kind once the file exists (`commands.py:14293-14306`).
3. Some promotions leave no record.
   Source kinds, domains and document forms register themselves from the writer, but do not write the promotion record that the canonical `referent-promotion` spec requires for every registry addition.
4. Some promotions cannot be reverted in one call.
   The revert removes the key, and removal refuses on eight registries that have no usage check (`vocabulary/registry.py:822-826`).
5. No entry can be tied to a domain.
   A relation's `scope` is a hard validity check, and registry instances are keyed to privacy, so neither can hold a domain register.

## What Changes

- **Promoted means first class.** A vault entry goes through the same read, rank, validate, offer, teach and recall path as a pack entry.
  Only the fields the registry schema marks as pack-only stay pack-only.
- **Kinds and labels join the shared registry contract.** Agents promote semantic kinds, verdicts and the other epistemic labels like any other entry.
  A guard refuses a kind or alias that would capture a heading the product reserves, such as `Relations`.
- **Every promotion is recorded.** A key that registers itself from a writer writes the same promotion record as a saved key.
- **Every promotion reverts in one call.** The revert removes an unused key, and deprecates a key that pages use or whose use cannot be counted.
- **Entity-type behaviour follows traits, not keys.** Code that branches on an entity-type key reads a declared trait instead, so a promoted child inherits it.
- **Domain registers.** A registry entry may carry `topics`: the domains it belongs to.
  An entry with no topics is global. A domain inherits the entries of its ancestor domains.
  The domain register is a view over one namespace, so each key keeps one meaning.
- **The register shows where it helps.** Writers rank a domain's entries first on pages in that domain.
  A domain profile carries its register's keys within its own budget, and `schema.inspect` filters by domain.

## Decisions for the owner

1. **Soft or hard domain tie.** Recommended: soft.
   A tied entry is offered first in its domain and stays valid everywhere.
   A hard tie refuses the entry outside its domain. A page gets its domains from carriers at read time, so editing a carrier could make existing pages invalid.
2. **Shipped domain packs.** Recommended: promotion only for now.
   Agents build each domain's register from the owner's own material.
   A shipped pack of jargon for a domain, such as medicine or law, is a later change once a vault shows which domains need one.

Every other choice is settled in `design.md` and open to challenge there.

## What stays configurable, and where

Every vocabulary entry is registry data: a pack entry or a vault entry, global or tied to domains.
Code branches only on closed values that a registry schema declares and code implements: behaviours, traits, roles and status classes.
Three things stay out of reach on purpose.
The closed value sets themselves stay in code, because code implements each one.
The page-field pointer role stays pack-only, because it protects append-only pages.
Word lists that decide what a person meant are not made configurable, because a configurable word list is still a word list; they move to model judgement in a separate change.

## Impact

Capabilities:

- `vocabulary-promotion` (new): first-class promoted entries, promotion records, one-call revert, kind promotion, domain registers.
- `domain-profiles`: a profile carries its domain's register keys.

Code: the shared registry contract (`vocabulary/`), `semantic_language_registry.py`, `source_taxonomy.py`, `promotions.py`, the relation menu (`relation_options.py`), entity-type resolution, category offers, bootstrap, the maps response and `schema.inspect`.

Related active changes: `add-vocabulary-registries` and `activate-agent-led-vocabulary-evolution` stay with their owner.
This change extends them and edits neither. Their open note-type and cue-noun tasks move here only if that owner agrees.

Load: the store load drill's target (20,000 pages; `openspec/changes/make-vault-store-canonical/design.md`, D13). Ranking reads the in-memory registry snapshot, which the registry cap bounds at 512 vault entries.
