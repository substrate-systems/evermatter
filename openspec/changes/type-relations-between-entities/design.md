# Design

## Context

`relation_barrier.evaluate` runs before commit on every live governed write and refuses a generic relation that the write adds.
It judges only added edges (`relation_census.added_edges`), skips pages that are not live and the operations in `semantic_contract.BARRIER_EXEMPT_OPERATIONS`, and builds its menu with `relation_options.ranked_options`.
The plain link is the core relation with the `plain_link` behaviour; `RelationRegistry.link_key` finds it through its `wikilink` origin.
A page is an entity when its note type's role is `entity` (`relation_endpoints.page_kind`).
`ranked_options` puts a relation whose own declared endpoints name both pages in its first tier.

## Decisions

### 1. One predicate decides where the plain link answers an edge

`relation_options.plain_link_allowed(registry, subject, target, types, accepts=...)` is false only when both pages are entities whose types declare `requires_named_relation`, and an admissible relation's own endpoints name both pages, which is the menu's first tier.
For every other pair the plain link stays the last resort.

`requires_named_relation` is a pack-only entity-type attribute, like the relation registry's `generic`: `SPEC.attributes` omits it, so no delta sets it, and `EntityTypeRegistry.requires_named_relation` reads it through the parent chain, so a vault subtype of person inherits it.
Only the person type declares it.
The registry declares endpoints that name organizations too (`member_of`, `operates`, `supplies`), but none says "works at" or "founded", so refusing the plain link there would push agents to a wrong relation.
A later change that adds such relations sets the attribute on organization.

The tier condition keeps the refusal honest.
Core entity types include concepts, libraries and decisions; between two concepts the only admissible relations are epistemic ones such as `supports` or `refines`.
Refusing the plain link there would push the writer to a relation that claims more than the evidence holds.
Where the registry declares a relation for both ends, as the new person relations do for two people, the relation has a name and the plain link is no answer.

The predicate reads declared data only: the note type's role, the entity types' `requires_named_relation`, declared endpoints, and the caller's scope check.
It compares no relation key, family or entity type.

### 2. The barrier refuses a plain link that the predicate does not allow

An added fact is refused when the registry gives its relation the `plain_link` behaviour, its origin is in `relation_registry.AUTHORED_ORIGINS` (a `## Relations` bullet or a semantic relation), its target resolves, and the predicate is false.
A body wikilink and a collection link have other origins and are never refused.
A frontmatter relation field (`related:`) is out of scope: the registry treats it as derived structure, not an authored edge, so it remains a way to write a plain link that this barrier does not see.

The barrier keeps its scope: added edges only, the same operations, live pages only, `adoption_compile` exempt.
An edit that leaves an existing plain link between entities alone commits.
Only an entity page can author such an edge, so the barrier stops at once for any other page that adds no generic relation, and loads the entity-type registry only after a plain relation appears.

What the control prevents: a new relation between two entities that says only that they are connected, where the registry can say how.
What it costs when it fires wrongly: the writer names a listed relation, proposes a durable relation type, or leaves the edge out.
The control fires on declared attributes of the edge the writer chose, not on an unexpected state, so it is not fail-closed against the environment.

### 3. Each refusal carries its own code, reason, remediation and routes

The new code is `UNTYPED_ENTITY_RELATION_REFUSED`.
`Refusal` carries `code` and `plain_link`; `REMEDIATIONS` maps each code to its remediation, and the public error reads the refusal's code.
The refusal carries the ranked menu, the route to the full list, the `specific` route and the `propose` route; it has a `plain_link` route and a plain-link candidate only when the predicate allows the plain link.
A generic relation between two people therefore gets `GENERIC_RELATION_REFUSED` without the plain-link route, and its reason and remediation say so.
When one write adds both a generic relation and a refused plain link, the generic refusal comes first.
The `specific` route names the top relation and tells the writer to use the listed relation that is true, not any listed key.

### 4. Privacy is unchanged

`semantic_contract.writer_authored_facts` resolves a restricted writer's targets only over the pages that writer may see.
A withheld target reads as unresolved, and an unresolved target keeps the plain link, as a target that does not exist does.
So a restricted writer cannot learn from this refusal that a hidden page is an entity.

### 5. Every surface asks the same predicate

- `relation_queue.generic_choice` sets `plain_link` to None for a candidate the predicate refuses it for; `RelationFit.plain_link_allowed` computes it with the candidate's two pages and the same scope check as its options.
- The queue's choice refusal (`RELATION_CHOICE_REQUIRED`) leaves out the plain link for such a pair.
- Queue acceptance with the plain link for such a pair raises `UNTYPED_ENTITY_RELATION_REFUSED` with the options, not the vocabulary-decision route.
- The upkeep link proposal (`dreamer_families._link_route`) keys its `choose` block on the presence of `plain_link`, so a candidate with no plain link still requires a choice.
- A generated candidate with no plain link also carries `when_none_is_stated`: choose a relation only when the evidence states it, since two pages citing one source do not, and otherwise dismiss the candidate. The upkeep route copies it into `choose`.
- The untyped refusal's remediation says to leave the edge out when the evidence does not say how two people relate, and to record a relationship to the user in that person's `relationship` field.
- A queue item for a body wikilink keeps its bullet, because the batch read holds no page type for the pair. Accepting it without a chosen relation, where the predicate refuses the plain link, raises `RELATION_CHOICE_REQUIRED` with the menu, and a relation from the menu is accepted (`RelationFit.plain_link_refused`). Only an entity source reads its target page.
- `relation_vocabulary.py` and the `create_note` guidance in `commands.py` say where the plain link is refused.

### 6. Core person relations

The core pack adds these relations after `kin_of`, each with `origins: [semantic_relation]` and endpoints `{subject: [entity:person], object: [entity:person]}`:

| Key | Direction | Meaning |
|---|---|---|
| `spouse_of` | symmetric | Is married to or in a civil union with. |
| `partner_of` | symmetric | Is in a romantic partnership with; does not assert marriage. |
| `friend_of` | symmetric | Is a friend of. |
| `colleague_of` | symmetric | Works or has worked with. |
| `manages` | directed, inverse `reports_to` | Manages at work. |
| `reports_to` | directed, inverse `manages` | Reports to at work. |
| `knows` | symmetric | Knows personally; use only when the evidence shows that they know each other and states no more specific relation. Carries `fallback`. |

They go in the core pack because every personal memory holds people.
With `kin_of` they fill the eight menu slots for two people. `knows` carries a new closed behaviour, `fallback`, and `ranked_options` gives a fallback relation no usage boost, so a vault that writes `knows` often still sees the named person relations first and `knows` last among them. `supplies` moves to the full list, which the refusal links.
A vault that saved an alias equal to a new core key, such as `partner_of`, keeps that binding with a `core_shadowed` warning (`relation_registry.load_registry`).
A menu option for such a core relation carries `write: core.partner_of`, the spelling that resolves to the core relation, and the retry route uses it.

### 7. Teaching

The scaffold skill says: name a specific relation; propose a durable relation type when none fits; between two entities that the registry has a relation for, such as two people, a plain link is refused; an observation may quote what was said about a relationship, but the relation carries the fact.
Until the follow-up change gives the owner's own page an identity, how a person relates to the user stays in that person's `relationship` field, and the scaffold says so; a relation between two other people is a typed relation and never also a `relationship` value.
Generated copies are regenerated through their generators.

## Out of scope

- Rewriting existing pages. A separate, owner-confirmed migration handles existing plain links between entities.
- Retiring the free-text `relationship` field and mapping `[relationship]` observations. Both need an identity for the owner's own person page, a referent reader that resolves "my friend" through typed relations, and a way to keep kin detail and former relationships, which a canonical relation bullet cannot qualify. A follow-up change takes them.
- A page of a non-entity note type that describes a person. The barrier reads the note type's role and does not judge what a page is about.
- A body wikilink, which a writer could use in place of a refused relation. Task 5.1's real-model check, run on the final commit, measures whether agents retry with a relation instead of a prose link.
