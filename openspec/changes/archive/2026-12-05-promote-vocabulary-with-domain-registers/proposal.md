# Proposal

## Why

Evermatter keeps every category set in a registry: a shipped pack plus the vault's overlay.
An agent can already promote a new relation, entity type, status or other entry through `manage_memory(operation="schema.save")`.
The save keeps history, surfaces once in the next session and, on most registries, reverts in one call.

The goal of this change: promotion is the path for all vocabulary, a promoted entry behaves exactly like a shipped one, and a vault can hold specialised vocabulary for a domain beside its global vocabulary.
Five gaps stand in the way.

1. Some promoted entries are second class.
   The typed note writer accepts only shipped note types (`note.py:116-118`).
   Entity-type behaviour hangs on keys in code (`link.py`, `claims.py`, `relation_census.py`), so a promoted child of `decision` or `concept` misses it.
   Bootstrap teaches only pack entries (`vocabulary/registry.py:223-234`).
2. Semantic kinds and their labels cannot be promoted once the vault's registry file exists: an older save route refuses an added kind (`commands.py:14293-14306`).
3. Keys that writers register on their own (source kinds, domains, document forms) leave no promotion record, which `referent-promotion` requires.
4. Eight registries have no usage check, so their promotions cannot be reverted at all (`vocabulary/registry.py:822-826`).
5. No entry can be tied to a domain: a relation's `scope` is a hard validity check, and registry instances are keyed to privacy.

## What Changes

- **Promoted note types work in the typed writer.** A promoted type inherits its parent's attributes except its folder, index row and profile flag, as one `note-type-registry` requirement states. It lands in its own folder with its parent's compiled behaviour. This takes over the write-side work of `add-note-type-registry` (S4b).
- **Entity-type behaviour becomes registry data.** Claim sections, the allowed values of optional frontmatter fields (a new `frontmatter_values` attribute) and a closed `person` trait move into the entity-type pack, so a promoted child inherits them.
- **Kinds and labels are promoted like other entries.** They join the shared registry contract. A kind cannot take a reserved heading. A save that adds a heading spelling (a kind, an alias or a language label) first previews how many pages' headings it would take over, and commits only from that preview.
- **Every promotion is recorded and reverts in one call.** Self-registered keys write promotion records. A registry without a usage check reverts by deprecation, always, without counting. A deprecated sensitivity class keeps its pages labelled.
- **New vault entries are taught.** Bootstrap's list of recently added keys carries each key's description, within the section's existing bound.
- **Domain registers.** One tie table, `_Schema/vocabulary-topics.yaml`, ties registry entries to domains. An untied entry is global. A domain inherits its ancestors' ties. A tie never makes an entry invalid elsewhere.
- **The register shows where it helps.** The relation menu ranks a domain's relations first on pages of that domain. The maps response serves the registers of the domains a turn touches, with the budget, continuity and hook rules of domain profiles. `schema.inspect` filters by domain.

Existing pages are not rewritten. The skill's rule "reuse before promotion" stays.

## Decided

The owner settled the first two choices on 2026-12-01. The third was settled on its recommendation.

1. **Shipped domain packs.** Decided: promotion only for now.
   Agents build each domain's register from the vault's own material.
   A shipped pack of terms for a domain, such as medicine or law, would be a later change once vaults show which domains need one.
2. **Behaviours on promoted relations.** Decided: a promoted relation may declare behaviours from the closed set that code implements, such as `replaces` or `fallback`.
   Today a promoted relation only inherits its parent's behaviours, so a promoted relation with no parent has none, and a vault cannot mark one of its own relations as weak.
   The risk is an agent that gives a relation a behaviour it should not have. Example: a promoted `overrules` that declares `replaces` hides every page it points at as superseded.
   The undo: reverting the relation deprecates it, and a deprecated vault relation drops the behaviours it declared, so its edges stop hiding pages. The edges themselves stay until someone removes them.
3. **Claim traits on promoted kinds.** Decided: a promoted kind may declare claim traits (`assertion`, `page_claim`, `replacement`), behind the takeover preview.
   The risk is a kind that turns existing sections into claims. Example: saving `background` with `assertion` turns every `## Background` section in the vault into claims.
   The preview names how many pages that save would change, with up to five example paths, before it commits.

Settled in `design.md` and open to challenge: the tie is soft (a tied entry stays valid on every page), ties live in one table rather than on each entry, and `generic`, `frontmatter_fields`, `teach` and the page-field pointer role stay pack-only.

## What stays configurable, and where

Every vocabulary entry is registry data: a pack entry or a vault entry, global or tied to domains.
Code branches only on closed values that a registry schema declares and code implements: behaviours, traits, roles, status classes, and the note-type partition and stem kinds.
These stay out of a vault's reach, each for a stated reason in `design.md`:
the closed value sets themselves; the generic relation; a relation's binding to a frontmatter field; pack `teach` lines; the page-field pointer role.
Word lists that decide what a person meant are not made configurable: a configurable word list is still a word list. They move to model judgement in a separate change.

## Impact

Capabilities:

- `vocabulary-promotion` (new): first-class entries, entity-type data, kind promotion, teaching of new entries, domain registers, menu ranking.
- `note-type-registry`: promoted note types and typed creation from the registry.
- `referent-promotion`: one-call revert on every registry.
- `domain-profiles`: the maps response serves domain registers.
- `relation-vocabulary-evolution`: a revert may deprecate a root vault relation without a replacement, and the menu order gains the domain tie.

Dependency: this change builds on `name-every-relation` (open PR #3507), which adds the reviewed preview for weak relations. Tasks 3.6 and 4.3 and the `heard_of` scenario need that change merged first.

Related active changes:

- `add-note-type-registry`: this change takes over its tasks 2.2 to 2.17 (the write side, S4b), and those tasks name this change as their owner. This change removed that change's two S4b requirements and its claim-store exception sentence, and adds their replacements. The two changes archive in either order.
- `add-vocabulary-registries`: this change delivers the work of its tasks 4.2, 4.3 and 5.1 and does not edit that change.
- `activate-agent-led-vocabulary-evolution`: its line that forbids an agent to introduce semantic kinds does not carry into the canonical specs. This change does not edit that change.

Additional capabilities touched: `note-type-contract` (the experiment outcome becomes a typed field), `lifecycle-status-registry` (a caller who cannot admit the status overlay classifies against the shipped pack) and `sensitivity-classification` (a revert may deprecate a vault-added class, never a shipped one).

Load: the store load drill's target (20,000 pages; `openspec/changes/make-vault-store-canonical/design.md`, D13).
Ranking and register reads use the in-memory registry snapshots, bounded by each registry's cap.
A kind or language-label save that changes heading spellings re-parses only the pages whose headings match the changed spellings, prepared before the commit. An ordinary save that overlaps that preparation runs slower while it runs. This change accepts that cost, because heading saves are rare and reviewed; the absolute budget of an ordinary save belongs to a separate change. A save that changes anything beside those headings, such as a category or the verdict labels, re-derives every page, as a category save does today. Task 3.4 records the drill at the load target.
