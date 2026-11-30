# Tasks

## 1. Barrier

- [ ] 1.1 Add the pack-only entity-type attribute `requires_named_relation`, set on person, and `relation_options.plain_link_allowed`, false only for two entity pages whose types declare it and that an admissible relation's own endpoints name. Check: false for two persons; true for a person and an organization, two concepts, a note and a person, and an unresolved target.
- [ ] 1.2 Refuse an added plain link that the predicate does not allow with `UNTYPED_ENTITY_RELATION_REFUSED`; give `Refusal` its code, reason, remediation and conditional plain-link route, and read the code in `semantic_writes.py`. Check: a create and an edit that add a plain link between two persons are refused with no plain link offered; the retry with the top option commits; a plain link between two concepts, a body wikilink, a note-to-person plain link, a legacy plain link and an `adoption_compile` write commit; a withheld person target gives the result of an absent one.
- [ ] 1.3 Leave out the plain-link route and candidate of `GENERIC_RELATION_REFUSED` where the predicate refuses the plain link. Check: a generic edge between two persons is refused with two routes and a remediation without the plain link.

## 2. Generators and guidance

- [ ] 2.1 Offer no plain link on a relation candidate where the predicate refuses it, in the queue item, the choice refusal and the upkeep accept route, and refuse it on acceptance with `UNTYPED_ENTITY_RELATION_REFUSED`. Check: a shared-source candidate between two persons carries no plain link, its upkeep route still requires a choice, and accepting it with the plain link is refused.
- [ ] 2.2 Say in `relation_vocabulary.py` and the `create_note` guidance in `commands.py` where the plain link is refused.

## 3. Vocabulary

- [ ] 3.1 Add `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages`, `reports_to` and `knows` to the core relations pack with person endpoints and `knows` carrying a new `fallback` behaviour that ranks it last whatever its usage, and update the relation compatibility golden. Check: the menu for two persons lists them first and `knows` last even when the vault uses it most; a vault alias `partner_of` saved earlier keeps its binding, and the menu spells the core relation `core.partner_of`.

## 4. Teaching

- [ ] 4.1 Teach the rule in the scaffold skill and its references, and regenerate every generated copy through its generator. Check: the scaffold leak test and the generated-copy checks pass.

## 5. Proof and delivery

- [ ] 5.1 Prove on a real model that an agent given the refusal for a plain link between two people retries with a person relation, and does not retry with the plain link or a body wikilink.
- [ ] 5.2 Run the strict OpenSpec gate before and after the work, review, merge, release, and archive this change.
