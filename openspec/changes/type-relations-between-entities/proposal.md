# Proposal

## Why

The generic-relation refusal (archived change `2026-11-08-refuse-generic-relation-authoring`) made agents choose between a specific relation, a proposed relation and a plain link.
It kept the plain link as the honest last resort for every pair of pages.
Between two entities that last resort became the usual answer: agents write `links_to` between two people, where the relation has a name.
A plain link between two entities says that two real things are connected and nothing about how.

The vocabulary also has gaps that push agents to the plain link.
The core registry can say that two people are relatives (`kin_of`), but not that they are married, partners, friends, colleagues, or that one manages the other.

Relationships also live in free text: the `relationship` field on person entities, such as `relationship: friend`, and `[relationship]` observations.
The graph does not see them. Moving them into typed relations needs an identity for the owner's own person page, which the product does not have yet, so a follow-up change handles that field.

The owner asked for one relationship language: a relation between two entities names how they relate.

## What Changes

- Refuse a write that adds a plain link between two entity pages whose types both declare `requires_named_relation`, when the registry declares a relation whose own endpoints name both pages, with the code `UNTYPED_ENTITY_RELATION_REFUSED`.
  In the core pack only the person type declares it. Organizations keep the plain link until the registry can say "works at" or "founded".
  The refusal carries the same ranked menu as the generic-relation refusal and two routes: retry with a specific relation, or propose a new relation type.
  It offers no plain link.
  Body wikilinks, collection links, plain links with a non-entity page at either end, and plain links between other entities stay writable.
- Offer the plain link only where it stays writable: one predicate decides it for the generic-relation refusal, relation candidates, upkeep proposals and queue acceptance.
- Add core person-to-person relations: `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages` with its inverse `reports_to`, and `knows`.
  Each declares person endpoints, so the menu ranks them first for two people.
- Teach the rule in the shipped skill scaffold: a relationship between two people is a typed relation; an observation may quote what was said, but does not replace the relation.

Edits that leave an existing plain link between entities alone are never refused.
Existing pages are not rewritten by this change.

## Impact

Capabilities:

- `relation-vocabulary-evolution`: the untyped-entity refusal, the plain-link predicate, one requirement for what both refusals carry, and the generic refusal, generators and honest outcomes modified to offer the plain link only where the predicate allows it.
- `epistemic-relation-registry`: core relations say how two people relate.
- `markdown-relations`: bare `connections` between two people meet the barrier.

Code: `entity_types.py` and `vocabulary/packs/core/entity-types.yaml` (the `requires_named_relation` attribute), `relation_barrier.py`, `relation_options.py`, `relation_queue.py`, `dreamer_families.py`, `epistemic_graph.py` (candidate assembly), `relation_vocabulary.py`, `semantic_writes.py`, `commands.py` guidance text, `vocabulary/packs/core/relations.yaml`, the scaffold skill and its generated copies.

Data: no page changes. The owner reviews a migration of existing plain links between entities separately, page by page.

Deferred to a follow-up change: retiring the free-text `relationship` field and mapping `[relationship]` observations, which need an owner identity, a reader that resolves "my friend" through typed relations, and a way to record kin detail and former relationships.
