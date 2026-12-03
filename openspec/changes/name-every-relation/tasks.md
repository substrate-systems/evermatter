# Tasks

## 1. Plain link refused for every pair

- [x] 1.1 Make `relation_options.plain_link_allowed` false for any two resolved pages, and true for an unresolved or withheld target. Check: two notes, a note and an entity, and two entities are each refused; an edge to an absent page and to a withheld page read the same.
- [x] 1.2 Let the barrier judge added plain-link facts with origin `frontmatter` as well as the authored origins, and refuse a pair that is not two entities with `PLAIN_LINK_REFUSED`. Its remediation names a listed relation, a proposed relation, or a prose link in the body. Check: a `related:` entry and a `## Relations` plain-link bullet between two notes are each refused; a prose link in the body commits and counts for connectivity; an edit that keeps an existing plain link commits.
- [x] 1.3 Drop the plain-link route from the generic refusal, relation candidates and upkeep proposals, and keep the ranked menu on a candidate with no stated relation. Check: no refusal, candidate or proposal offers a plain link.
- [x] 1.4 Change the entity writer's `connections`: an entry that resolves to an entity page is refused with `UNTYPED_ENTITY_RELATION_REFUSED`; any other entry is written as a prose link on the entity page. Check: both cases through `create_entity`.

## 2. Weak relations from a reviewed preview

- [x] 2.1 Give `mentions` the `fallback` behaviour in the core relation pack; an extension of a fallback relation does not inherit it. The relation compatibility golden holds no behaviours and is unchanged. Check: `mentions` ranks last on every menu; a vault extension of `knows` ranks with the specific relations.
- [x] 2.2 Refuse a write that adds a fallback relation without `review` with `FALLBACK_RELATION_NEEDS_REVIEW`, carrying the ranked menu and the preview route. Accept it when `review` holds a token bound to this exact write: the transition token for an edit, the draft hash for a creation. Check: `knows` and `mentions` without review are refused; the same call with the preview's token commits; a token from another write is refused; a vault extension of `knows` is not weak and commits without review.
- [x] 2.3 Refuse a fallback relation in `supersede_note` and `create_entity` with the route to add it later through a reviewed `edit_note`. Check: both refusals name that route.
- [x] 2.4 Mark the relation queue's accept write with an internal flag that the barrier reads as the review of the accepted edge only; no wire parameter sets it. Check: accepting a `knows` candidate commits; a direct `edit_memory` call cannot set the flag; the generic and plain-link checks still apply to the accepted edge.

## 3. Teaching

- [x] 3.1 Add the paragraph on relations stated in passing to `references/before-writing.md`, update the connectivity rule in `references/mutation-results.md` and the last-resort rule, and make the plain-link guidance in `relation_vocabulary.py`, `commands.py` and `relation_census.py` follow the predicate. Regenerate every generated copy through its generator. Check: the scaffold leak test and the generated-copy checks pass.

## 4. Proof and delivery

- [x] 4.1 Measure the rate of plain links and weak relations that new writes would add on a copy of a vault, so the refusal rate is known before release.
- [x] 4.2 After tasks 1 to 3, run the real-model cases in the design on subscription lanes, including the cases where the right answer is no edge.
- [ ] 4.3 Run the strict OpenSpec gate before and after the work, review, merge, release, and archive this change after `type-relations-between-entities` is archived, because several deltas here modify requirements that change adds.
