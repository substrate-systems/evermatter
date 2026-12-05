# Tasks

Tasks 1.x take over `add-note-type-registry` tasks 2.2-2.17 and `add-vocabulary-registries` tasks 4.2 and 4.3; task 2.x takes over `add-vocabulary-registries` task 5.1.

Dependency: tasks 3.6 and 4.3 and the `heard_of` scenario need `name-every-relation` (open PR #3507) merged first.

## 1. Promoted note types in the typed writer

- [x] 1.1 Red first: promote `meeting-note` under `insight` with folder `Notes/Meetings`, create one through the typed writer, then restore it away with page bytes kept.
- [x] 1.2 Add promotion under a parent that supplies role, flags, partition and stem kinds; verify promotion, history and restore through `schema.save`.
- [x] 1.3 Move folders, partitions, stems, required fields, statuses, sections, claim sections and typed fields onto the registry for `note.py`, `create_file`, `indexes`, `adoption_proposals`, `cloud_plugins` and `commands`. Check: the existing suites pass unchanged.
- [x] 1.4 Give the notes index an entry and count for a new compiled folder. Check: a promoted type's pages appear in `Notes/index.md`.
- [x] 1.5 Replace the sink exemption of `entity` and `production-log`, the experiment-only lifecycle, the experiment-owned `outcome` rule and the singular `project` finding for `pattern` with declared attributes or typed fields. Check: each affected report and finding is unchanged; `outcome` is refused at every frontmatter write boundary as before.
- [x] 1.6 Derive the knowledge-pack primitives from the registry. Check: every shipped pack still loads.
- [x] 1.7 Move each single-key comparison on `entity`, `source`, `evidence` and `collection` that classifies a vault page's type to a role or attribute predicate. Readers of `Entities/` hubs select through the shipped pack's entity role. A recorder that checks a page it writes itself keeps its literal, with a one-line reason in the code. Check: the affected suites pass.
- [x] 1.8 Bind the claim store to the note-type registry's effective digest. Check: a save and a restore change claim scope at the next claim read, without a page write or rebuild.
- [x] 1.9 Align statuses with the note-type admission rule: a caller who cannot admit the status overlay classifies against the shipped pack. Check: the denied-caller indistinguishability tests.
- [x] 1.11 Unify note-type normalisation: every site case-folds and strips before the lookup. Check: `type: Insight ` resolves as `insight` at every predicate site.
- [x] 1.12 A promoted type inherits every parent attribute except `folder`, `index_row` and `profile`. Check: a child of `research-note` counts in its own index row, not in `research`; a child of `profile` is not a profile.
- [x] 1.10 Turn 1.1 green and run the full suite.

## 2. Entity-type behaviour as registry data

- [x] 2.1 Add `claim_sections`, `frontmatter_values` (the allowed values of an `optional_frontmatter` field) and the closed trait `person` to the entity-type pack; replace the key and family comparisons in `link.py`, `claims.py`, `relation_census.py` and `working_set_resolve.py` (`"person"`, lines 3065 and 3081); make the decision statuses the allowed values of `decision_status`. Check: a promoted child of `decision` validates its decision status and keeps its conclusion under `## Decision`; a vault type's field refuses a value it does not allow; the semgrep C6 gate passes on touched lines.
- [x] 2.2 Add `path_label`, `requires_url`, `reserved_path` and `working_context` to source kinds as data, make semantic-category aliases the source of working-set categories, and move the category core into a pack. Check: source-kind and working-set suites pass unchanged.

## 3. Kinds and labels

- [x] 3.1 Read saved kind and label sections through the shared contract; ship this reader one release before 3.2. Check: a registry with a saved kind section loads without an error.
- [x] 3.2 Save kinds and labels as deltas through `schema.save`, remove the leg that refuses an added kind, and record promotions. Ships with 3.6. Check: an added kind commits on an existing registry and parses its heading.
- [x] 3.3 Refuse a heading spelling (a kind's key, an alias or a language label) that matches the relation-section heading the grammar declares; make a kind deprecated with no replacement capture no heading. Check: a kind `relations`, the alias `relations` and a vault label `Relations` are each refused and name the heading; a reverted used kind leaves plain Markdown; a kind deprecated with a replacement still parses.
- [x] 3.4 Before 3.2 ships, measure on a generated vault at the load target the re-parse after a kind save and after a label save, with read and save latency while it runs. Record the result in the eval-runs collection. Check: reads and saves keep their budgets, or 3.5 runs first. The drill ran on a generated 20,000-page vault, the selective re-parse reached exactly the affected pages, overlapping saves slowed during preparation, a cost that design decision 3 accepts. The eval-runs record `kind-save-reparse-drill-3-4` holds the result.
- [x] 3.5 Index each page's rich-heading spellings, so a kind save re-parses only the pages whose headings match the changed kind or its aliases. Check: the drill's re-parse reaches exactly the pages that match.
- [x] 3.6 Make every save that adds a heading spelling (a kind, an alias or a language label) return the takeover preview first: the count of pages whose heading it would take over, from `lexstore.heading_unit_counts`, and up to five paths. Commit only with `review` set to the preview's `review_token`. Check: saving `background` with `assertion` without `review` changes nothing and returns the count, paths and token; the same save with the token commits; a label save takes the same preview; a stale lexical store reports the count as unknown.

## 4. Records and revert

- [x] 4.1 Record self-registered source kinds, domains and document forms after their write commits, and make those writers skip a deprecated key. Check: a self-registered source kind surfaces once in the next session; a deprecated document form with no replacement is written as unregistered.
- [x] 4.2 Make a revert in a registry without a usage check deprecate the key, always, without counting and with no new counter: document forms, statuses, planning values, sync providers, capture-date name formats, page fields, source formats, sensitivity classes, kinds and the label registries. Name a status's replacement by class, and deprecate a used root vault relation with no replacement. Check: a promoted status reverts to its class's shipped status; a reverted document form is deprecated with no dependants listed; a used root relation, kind and category each revert with no replacement; a `deprecate` of a root vault relation without a replacement is still refused.
- [x] 4.3 Let a vault relation declare behaviours from the closed set, and drop its declared behaviours when it is deprecated without a replacement. Check: a vault `fallback` relation ranks last and needs the reviewed preview that `name-every-relation` added; a reverted root `replaces` relation stops hiding pages; a renamed one keeps hiding them.
- [x] 4.4 Keep a deprecated sensitivity class where it is already carried. `replace.py:644-649` carries every class the registry holds, active or deprecated. `sensitivity_classes.validated` (`sensitivity_classes.py:71-91`, used at `records.py:281`) accepts a deprecated class that the row or page already carries; a write may keep one but not add one. Check: after a revert deprecates a promoted class, a page keeps the label through a replacement; the next write to a Records row that carries the class commits and keeps it; a write that adds the class is refused.

## 5. Teaching and domain registers

- [x] 5.1 Carry descriptions on bootstrap's list of new keys. Add new keys with 120-character descriptions in every listed registry to the populated-vault fixture. Check: a promoted relation shows its description in the next session; the vocabulary section stays within its bound on that fixture.
- [x] 5.2 Add the `vocabulary-topics` registry with inspect, save, history, restore, promotion record and a domain filter; count ties when a domain is removed; ignore a tie to a missing key with a finding; serve a tie only to a caller who can admit its entry. Check: inheritance from a parent domain; an unknown topic saves with a finding; a tie leaves every other registry hash unchanged; a restricted caller does not see a tie to a private key.
- [x] 5.3 Rank tied relations after tier and before usage in the relation menu, from the subject page's own `topics`, the domains its project keys map to, and their ancestors. Check: the dentistry scenario.
- [x] 5.4 Add `domain_registers` to the maps response, with its own budget `budgets.domain_registers_max_chars`, continuity-token generations and start-of-turn hook rendering. Check: a turn that serves the dentistry profile carries the inherited `health` keys; a new tie reaches the next response; a repeated turn marks the register `unchanged`; the turn's `budget.used_chars` is the same with and without registers; the hook renders the register whole under a tight render ceiling.
- [x] 5.5 Teach agents in the skill scaffold to tie a promoted entry to its domain when the evidence comes from one domain. Regenerate every generated copy. Check: the scaffold leak test and generated-copy checks pass.
- [x] 5.6 Return the tie step as `next_action` from every `save`, `save-relations` and `save-entity-types` call that registers a key, through the receipt builder those saves share. Check: a `save-relations` promotion's `next_action` names the `vocabulary-topics` save for the new key; a tie save and a rename carry no step; an entity-type promotion carries the step on the served surface.
- [x] 5.7 Warn when a new relation takes its direction from its parent, through `save` and `save-relations`, and return the receipt and tie step from the `infer` saves of `relations` and `categories`. Check: a new `relates_to` relation saved without a direction warns on the served tool and still commits, a stated or an inherited `directed` direction does not warn, and an infer save of a relation and of a kind carries `vocabulary_receipt` and `next_action`.

## 6. Proof

- [x] 6.1 Prove on real models that an agent working on a domain page promotes a specialised relation and ties it to that domain, and reuses an existing tied relation instead of promoting a duplicate. Run a baseline arm on the same cases without the register, and compare the arms case by case. Agents promoted and tied the specialised relation, and reused the tied relation, in every run with the register once the save named the tie step (task 5.6). The baseline arm did nearly as well on these cases, too small a difference to count as a gain, so the register shows no measured gain yet; a case that only the register can surface is a later evaluation. The eval-runs records `domain-registers-6-1-r1` to `-r3` hold the runs.
