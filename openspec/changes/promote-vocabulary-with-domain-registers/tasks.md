# Tasks

## 1. Promoted entries are first class

- [ ] 1.1 Teach a vault entry from its `description` in bootstrap; keep `teach` pack-only. Check: a promoted relation appears in the next bootstrap's teaching lines.
- [ ] 1.2 Add the entity-type traits that `link.py`, `claims.py` and `relation_census.py` need, and replace each key or family branch with a trait read. Check: a promoted child of `decision` behaves like `decision`; the semgrep C6 gate passes on the touched lines.
- [ ] 1.3 Write the promotion record for keys that `source_taxonomy.py` registers on its own. Check: a self-registered source kind surfaces once in the next session and reverts in one call.
- [ ] 1.4 Make a registry revert remove an unused key and deprecate a used key or one without a usage check, and say which. Check: a status on three pages is deprecated; a sensitivity class reverts without refusal.

## 2. Kinds and labels

- [ ] 2.1 Read saved kind and label sections through the shared contract, and ship that reader one release before 2.2. Check: a registry with a saved kind section loads without an error on the reader release.
- [ ] 2.2 Save kinds and labels as deltas through `schema.save`, remove the leg that refuses an added kind, and record promotions. Check: an added kind commits on an existing registry and parses its heading.
- [ ] 2.3 Refuse a kind or alias that matches a reserved heading. Check: the alias `relations` is refused and names the heading.

## 3. Domain registers

- [ ] 3.1 Add `topics` to the fields of the relation, entity-type, category, kind, status and note-type registries; validate topics against registered domains as a finding. Check: an unknown topic saves with a finding.
- [ ] 3.2 Rank tied entries first in the relation menu, entity-type resolution and category offers when the page's topics resolve to the domain or a descendant. Keep `topics` out of the graph-bound relation hash. Check: the menu on a `dentistry` page lists a `health` relation first; retagging does not rebuild the graph.
- [ ] 3.3 Add `register` to served profile entries within the profile budget. Check: the maps response for a `dentistry` turn carries the inherited keys.
- [ ] 3.4 Add the `topics` filter to `schema.inspect`, and count tied entries when a domain is removed. Check: inspect lists inherited entries marked; a domain removal reports its tied entries.

## 4. Teaching and proof

- [ ] 4.1 Teach agents, in the skill scaffold, to give a promoted entry `topics` when the evidence comes from one domain, and to promote rather than reuse a weak entry. Regenerate every generated copy. Check: the scaffold leak test and generated-copy checks pass.
- [ ] 4.2 Prove on real models that an agent working on a domain page promotes a specialised relation with that domain's topic, and reuses an existing tied entry instead of promoting a duplicate.
