# Proposal

## Why

The generic-relation refusal (archived change `2026-11-08-refuse-generic-relation-authoring`) made agents choose between a specific relation, a proposed relation and a plain link.
It kept the plain link as the honest last resort for every pair of pages.
Between two entities that last resort can become the usual answer: an agent writes `links_to` between two people, a person and an organization, or two pieces of equipment, where the relation has a name.
A plain link between two entities says that two real things are connected and nothing about how.

The vocabulary also has gaps that push agents to the plain link.
The core registry can say that two people are relatives (`kin_of`), but not that they are married, partners, friends, colleagues, or that one manages the other.
It cannot say that a person works at or founded an organization, that one organization is a subsidiary of another, that someone uses or lives in something, or that two things work together.

Relationships also live in free text: the `relationship` field on person entities, such as `relationship: friend`, and `[relationship]` observations.
The graph does not see them. Moving them into typed relations needs an identity for the owner's own person page, which the product does not have yet, so a follow-up change handles that field.

The goal is one relationship language: a relation between two entities names how they relate.

## What Changes

- Refuse a write that adds a plain link between two entity pages, with the code `UNTYPED_ENTITY_RELATION_REFUSED`.
  The refusal carries the same ranked menu as the generic-relation refusal and the routes that end it: retry with a specific relation, propose a new relation type, or leave the edge out.
  It offers no plain link.
  Body wikilinks, collection links and plain links with a non-entity page at either end stay writable.
- Offer the plain link only where it stays writable: one predicate decides it for the generic-relation refusal, relation candidates, upkeep proposals and queue acceptance.
- Add core relations so a pair of entities has an honest name:
  - between two people: `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages` with its inverse `reports_to`, and `knows`;
  - between people, organizations and things: `works_at` / `employs`, `founded` / `founded_by`, `subsidiary_of` / `has_subsidiary`, `uses` / `used_by`, `lives_in` / `home_of`, `compatible_with`, `owned_by` (the inverse of `owns`) and `made_by` (the inverse of `produces`).
- Make `knows` the hardest answer to reach: a new `fallback` behaviour ranks it after every other option, so it is on the full list and not in the menu.
- Teach the rule in the shipped skill scaffold: how two entities relate is a typed relation; an observation may quote what was said, but does not replace the relation.

Edits that leave an existing plain link between entities alone are never refused.
Existing pages are not rewritten by this change.

## Impact

Capabilities:

- `relation-vocabulary-evolution`: the untyped-entity refusal, the plain-link predicate, one requirement for what both refusals carry, and the generic refusal, generators, menu ranking and honest outcomes modified to offer the plain link only where the predicate allows it.
- `epistemic-relation-registry`: core relations say how people, organizations and things relate; the `fallback` behaviour.
- `markdown-relations`: bare `connections` between two entities meet the barrier.

Code: `relation_barrier.py`, `relation_options.py`, `relation_queue.py`, `dreamer_families.py`, `epistemic_graph.py` (candidate assembly), `relation_vocabulary.py`, `semantic_writes.py`, `agent_refusal.py`, `commands.py` guidance text, `vocabulary/packs/core/relations.yaml` and `dimensions.yaml`, the scaffold skill and its generated copies.

Data: no page changes. The owner reviews a migration of existing plain links between entities separately, page by page.

Deferred to a follow-up change: an identity for the owner's own person page, retiring the free-text `relationship` field and mapping `[relationship]` observations, a reader that resolves "my friend" through typed relations, and a way to record kin detail and former relationships.
