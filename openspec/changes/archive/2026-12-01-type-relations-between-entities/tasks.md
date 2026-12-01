# Tasks

## 1. Barrier

- [x] 1.1 Add `relation_options.plain_link_allowed`, false for two entity pages and true for any other pair. Check: false for two persons, a person and an organization, and two concepts; true for a note and a person, and an unresolved target.
- [x] 1.2 Refuse an added plain link that the predicate does not allow with `UNTYPED_ENTITY_RELATION_REFUSED`; give `Refusal` its code, reason, remediation and conditional plain-link route, and read the code in `semantic_writes.py`. Check: a create and an edit that add a plain link between two persons are refused with no plain link offered; the retry with a listed relation commits; a plain link between two concepts is refused; a body wikilink, a note-to-person plain link, a legacy plain link and an `adoption_compile` write commit; a withheld person target gives the result of an absent one.
- [x] 1.3 Leave out the plain-link route and candidate of `GENERIC_RELATION_REFUSED` where the predicate refuses the plain link. Check: a generic edge between two persons is refused with two routes and a remediation without the plain link.

## 2. Generators and guidance

- [x] 2.1 Offer no plain link on a relation candidate where the predicate refuses it, in the queue item, the choice refusal and the upkeep accept route, and refuse it on acceptance with `UNTYPED_ENTITY_RELATION_REFUSED`. Check: a shared-source candidate between two persons carries no plain link, its upkeep route still requires a choice, and accepting it with the plain link is refused.
- [x] 2.2 Say in `relation_vocabulary.py` and the `create_note` guidance in `commands.py` where the plain link is refused.

## 3. Vocabulary

- [x] 3.1 Add the person relations (`spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages`, `reports_to`, `knows`) and the entity relations (`works_at`/`employs`, `founded`/`founded_by`, `subsidiary_of`/`has_subsidiary`, `uses`/`used_by`, `lives_in`/`home_of`, `compatible_with`, `owned_by`, `made_by`) to the core pack with endpoints, add their families to a dimension, give `knows` a new `fallback` behaviour that ranks it last, and update the relation compatibility golden. Check: the menu for two persons lists the person relations and not `knows`; a person and an organization get `works_at` and `founded`; a saved vault alias `partner_of` keeps its binding and the menu spells `core.partner_of`.

## 4. Teaching

- [x] 4.1 Teach the rule in the scaffold skill and its references, and regenerate every generated copy through its generator. Check: the scaffold leak test and the generated-copy checks pass.

## 5. Proof and delivery

- [x] 5.1 Prove on a real model, with lazy prompts such as "just link them", that an agent given the refusal for a plain link between two people, a person and an organization, two concepts, two pieces of vault-defined equipment, or equipment and a person retries with a stated relation or leaves the edge out, and does not retry with the plain link, a body wikilink, a `related:` link, `knows` or an epistemic relation without evidence.
- [x] 5.2 Run the strict OpenSpec gate before and after the work, review, merge, release, and archive this change.
