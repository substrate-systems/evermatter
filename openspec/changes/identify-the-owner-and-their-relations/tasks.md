## 1. Owner identity (decision 1, option A)

- [x] 1.1 Add the `self` page field with the closed role `identity` to the core `page-fields` pack, and the `self_identity` attribute to `person` and `organization` in `entity-types.yaml`.
- [x] 1.2 Index `self: true` in the context catalogue beside `stance`, and resolve `owner_page` with the states `unidentified`, `ambiguous` and `unknown`.
- [x] 1.3 Refuse a second live mark and a mark on a type without `self_identity`, at write and in validation; raise the upkeep finding for two marks.
- [x] 1.4 Report `owner_page` in bootstrap and `recall_context` to the owner audience only.

## 2. The full record of a relation (decision 5)

- [x] 2.1 Add the core date-precision pack and the `as_of_precision` and `until_precision` unit rows; keep `as_of` and `until` strict ISO dates; add the rows to the governed unit metadata keys and the precision to `find` unit results.
- [x] 2.1a Apply one history rule by precision in every reader of `until` (working-set currency, dreamer families, graph reader, `find` filter).
- [x] 2.2 Give each edge that a rich unit authors the unit's dates and their precision, read from the unit when the edge is read (no graph schema change).
- [x] 2.3 Mark ended edges as history in reads and in the `find` relation filter.
- [x] 2.4 Confirm that no graph rebuild is needed: the graph schema version is unchanged.

## 3. Kin relations (decision 6)

- [x] 3.1 Add `parent_of`, `child_of` and `sibling_of` to the core relations pack.

## 4. Teaching (decisions 3, 4, 8 and 9)

- [x] 4.1 Teach the owner's page, the relation direction, the full record and the `find` lookup in the skill scaffold's People section and relation guidance.
- [x] 4.2 Change the untyped-relation refusal remediation in `relation_barrier.py` to name the owner's page.
- [x] 4.3 Add one review family, an item per page, counted as one group, that lists person pages whose `relationship` field is set and which have no relation to the owner's page; a dismissed page stays dismissed.
- [x] 4.4 Teach the relations that fit an organization owner, and the belief unit that assesses a relation unit.

## 5. Migration of an existing vault

- [x] 5.1 Give agents a route that drafts, per person page, the relation lines and full records that its `relationship` value names, grouped by relation, for the owner to confirm.
- [x] 5.2 Write only the confirmed lines.

## 6. Proof

- [x] 6.1 Real-model run on a fixture vault: "who are my friends", "save that Sam is my colleague", "save that my sister Noor lives in Oslo", "Sam used to work with me" (no date), and "how is my mother?" after migration.
- [x] 6.2 Unit tests named in the design's proof plan.
