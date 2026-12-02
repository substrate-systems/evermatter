# Design

## Context

- **Name and alias matching.** Recall builds turn phrases as n-grams that keep stopwords and order (`working_set_resolve.py`, `analyze_turn` and `_turn_phrases`). So "my mother" is already a phrase of the turn "my mother caught a cold". An `exact_alias` from a spelled phrase carries the phrase and its span. Those drive named-apart checks, consumption, subsumption and every naming path: resolution, conversation and learning.
- **Learned aliases are not the right channel.** `learned_aliases` is activation-only (`working_set_index.py:1282-1297`). It is per page, though, applies to every caller, and is not driven by the `relationship` field.
- **`relationship` is unread by recall.** It is free text, declared as optional frontmatter on person types (`vocabulary/packs/core/entity-types.yaml`, `entity_types.py:32-44`). Nothing documents that it is relative to the vault owner.
- **The owner test exists.** Recall already reads the principal per request (`raw_protection.is_owner`; `band_audience_allowed` in `working_set.py`). The packet cache stores only owner views (`working_set_runtime.py:3071-3076`). Owners include the CLI, local MCP, the REST shared key, the hook, local ingress and the cloud cell owner. A remote OAuth connector counts as the owner only when `EXOMEM_OWNER_OAUTH_SUBJECT` is set (`principal.py:475-496`).
- **Grouping.** Resolved anchors of one kind that share no anchor neighbour form a competing group. A group with a spelled member demotes groups without one (`working_set_resolve.py:2916-2939`). The carry runs only when the turn is unresolved (`working_set.py:5795`).

## Decisions

1. **A `relationship-roles` registry.** A `RegistrySpec` registry, in the `entity-types` pattern: core pack `vocabulary/packs/core/relationship-roles.yaml`, vault overlay `_Schema/relationship-roles.yaml`.
   - Each entry is a role key with a label and two attributes:
     - `labels`: every form that names the role, including plurals and inflected forms ("mother", "mother's", "mom", "ema", "emal", "emaga"). One flat list, not split by language.
     - `bare`: forms that name the owner's holder without a marker. The core pack sets none.
   - The core pack ships common family and partner roles with English and Estonian forms.
2. **Exact value mapping.** An entity's `relationship` value, folded with NFKC and casefold, maps to a role when it equals the key or a label.
   - "mother-in-law" maps to nothing unless the overlay lists it.
   - Audit reports each unmapped value once as an attention item with a ready overlay proposal. Unlike an unregistered entity type, the owner can dismiss it, because many values ("colleague") are deliberately not family roles. For the same reason it stays out of the default Inbox union and is listed by its category.
   - `find`'s referent lane keeps its own matching on the same field; aligning it is out of scope.
   - The shipped skill documents that `relationship` is relative to the vault owner.
3. **Owner markers in the activation conventions.** A flat `owner_markers` list ("my", "minu", "mu"), with a vault `add` hook like stopwords. It goes into the conventions turn hash, so editing it rebuilds nothing.
4. **The index stores the folded value only.**
   - Each entity anchor that declares `relationship` records the folded value, whatever its entity type.
   - The mapping from value to role, and the labels, bare forms and markers, are read from the registry and conventions on each request. So an overlay edit that adds a form or a role takes effect immediately.
   - The registry's content hash joins the packet cache key, so an overlay edit takes effect on the next request with no rebuild.
   - Role phrases never enter `spellings`, so link and egress name matching are unaffected.
   - The index version increments once, for the relationship value column.
5. **Owner-only role phrases on the existing alias path.**
   - **Owner gate:** when `is_owner` is true for the request, the resolver adds a request-scoped name lexicon of phrases "marker label" for every marker and label.
   - **Bare forms:** the overlay's `bare` forms are added as one-word phrases.
   - **Holders:** each phrase names every entity that holds the role.
   - **Matching:** the phrases join the anchor's names only, never its name terms, terms or term counts. Their span comes from the phrase match itself. So the bare word "mother" never counts towards lexical overlap. A phrase matches through the ordinary n-gram path, giving an `exact_alias` with its phrase and full span. Its spelled tokens are the form's tokens only, not the marker's. That keeps "my mother and my sister" apart: "my" appears twice, but it is not counted.
   - **One holder:** that entity resolves.
   - **Several holders:** each gets `rare_term` evidence for the phrase instead of `exact_alias`. Under the existing rule, that kind is partial alone and resolves only with a second contact kind. So the turn picks none of them on the role alone, does not abstain, and keeps its other subjects. No subject tally runs for them. The role `rare_term` carries no name contact, so holders never join a bare-name group, and a turn with nothing else resolved does not turn ambiguous on them. A recall hit on a holder's page counts as a second contact only if it survives the existing dependence check (`retrieval_without`) with the role form's words as the excluded set, so the role word is never counted twice.
6. **Grouping is unchanged.** A resolved holder demotes a competing group that has no spelled member, as any named anchor does. Spelled members are set apart from each other as usual, so "my mother and Kati" serves both.

## Known risk

- **Marked phrases:**
  - "my late mother" does not match: the marker must be adjacent.
  - The Estonian reflexive "oma" ("helistasin oma emale") is not seeded, because it also refers to people other than the owner. It is a known miss; the owner may add it knowing that.
  - A role assigned to the wrong person by an agent resolves that person. Documenting the field as owner-relative reduces this.
  - Compounds resolve: "my mother tongue" names the mother and "my sister company" the sister.
  - A form with a second meaning misleads. The Estonian forms of `parent` ("vanem") also mean "older", so the core pack leaves them out; a vault may add them.
- **Bare forms over-match.** If the owner opts a form into `bare`, it matches wherever it appears:
  - in English compounds ("soccer mom");
  - after another person's name or possessive ("Mari's mom", "her mom");
  - in Estonian after any genitive noun ("naabri ema", the neighbour's mother), because Estonian marks possession without an apostrophe.

  The core pack sets no bare form. Adding one is the owner's decision, made after seeing this risk.

## Scale

- **Index build:** the folded `relationship` value is stored per entity; no mapping runs at build time.
- **Per request:** the lexicon is markers × labels, a few hundred short phrases, cached on the registry hash, the conventions turn hash and the index generation.
- **Turn matching:** turn n-grams are already computed, so the added cost is a set lookup per n-gram.

## Release and undo

- **Release:** ordinary. The index rebuilds once.
- **Undo:** a revert. An overlay edit takes effect on the next request.
- **Operator step:** any bare form is added only after the operator decides with the risk above in front of them.

## Proof

These run through recall on generated vaults with invented names.

- **Marked phrases resolve.** "my mother caught a cold on her trip" resolves the single entity whose `relationship` is `mother`. Two shop entities that share a word with the turn stay partial, and no carry runs. "minu emal on palavik" resolves the same entity.
- **Never resolve:** "her mother", "my friend's mother", "Mother's Day", and "mother" with no marker.
- **Bare forms are opt-in.** Bare "mom" resolves only after the overlay marks it bare.
- **Several holders.** Two entities holding `sister` stay partial, and the turn's other named subject still resolves. In the lower-case turn "my sister is sick", with nothing else resolved and both sister pages containing the words "my sister", the turn does not abstain on them and neither resolves.
- **Two marked relatives.** In "my wife and my mother are visiting", with unlinked pages, both resolve and the turn is not ambiguous.
- **Restricted caller.** A caller who can see the mother's page, but is not the owner, resolves nobody from "my mother".
- **Remote owner.** An OAuth owner with the binding set resolves "my mother", and one without the binding does not.
- **Live edits.** An overlay edit takes effect on the next request without a rebuild.
- **Audit.** Audit reports "mother-in-law" once as unmapped.
