# Design

## Context

Records references are soft. A write warns when a value names no target row and never refuses for it. The store writer already refuses a natural-key conflict after reading every row, whatever the writer can read. A typed query evaluates a path through a reference on the base-row path, within the row-visit budget. Governed SQL joins a child to its parent through `<field>__ref`.

`make-collections-relational` lets the silent create path declare a reference to an existing collection. This change adds the integrity options that an owner declares on a reference, and a join path for typed queries.

## Goals and non-goals

Goals:
- An owner, or an agent through a revise, can declare one-to-one and "keep rows that others depend on".
- A typed path through a reference costs time in proportion to the matching rows, not a Python lookup per base row, within the same row-visit budget.
- A reader finds the rows that refer to a row without knowing the schema.

Non-goals, decided:
- Cascading deletes or updates; triggers, transactions and DDL.
- `unique` on an arbitrary field set, and CHECK constraints. `unique` applies to a reference only.
- A guarantee enforced by target-side writes. Integrity is checked at the writes named below.

## Decisions

### 1. Integrity options on a reference

`references: {collection, key?, unique?: true, on_retract?: "refuse"}`. Without them, behaviour is unchanged. Only a create or a revise declares them; the automatic create path's `references` stays a map of field to collection and declares neither.

**`unique`.** At most one current row of the declaring collection holds a given value of the reference. Two values are the same when they are equal as stored, or when one is a canonical row ref and the other is a natural key whose derived identity is that ref (the identity the store derives from the collection id and the natural key, computed without reading the target), or when the writer can read the target row the ref names and its natural key equals the other value. The check reads no target row the writer cannot read, so a refusal tells nothing about a withheld row.

- *Limit, stated.* A key string and a ref to a target row that carries an explicit, non-derived identity, and that the writer cannot read, are not detected as the same value.
- *Writes checked.* Create, append, update, `bulk_upsert`, import, and a write that revives a retracted child row. The check reads every current row of the declaring collection; every mutation already requires the complete collection, so the refusal names the conflicting row, like `RECORD_NATURAL_KEY_CONFLICT`.
- *Index.* The check reads the reference index entries for the value. While the index warms, the write is refused as retryable, naming the warm-up, because a scan of a collection without a row cap is unbounded.
- *Revise.* A revise that adds `unique` over current rows that repeat a value is refused with the count of repeated values.

**`on_retract: "refuse"`.** Declaring it needs write authority on the target collection, because it limits what the target's writers can do. A retract of a target row (`writer.retract_record`) is refused while a current row of the declaring collection resolves to it. An update that changes a target row's natural key is refused only while some referrer holds the old key as a string; a referrer holding the row ref still resolves after the change.

- *Hiding.* The refusal names a referring collection and counts its rows only where the writer could expand that reference as an inverse read: the writer can read the collection, the reference field and the natural key it maps to (the conditions of inverse expansion, `admits_reference` and `natural_key_withheld`). It counts only referring rows the writer can read. Every other referrer folds into "others exist", with no name and no count, and the repair says that a principal who can write the referring collection can remove or change those references.
- *Index.* While the index of any protecting declaration warms, a retract of a row in its target is refused as retryable, naming the warm-up. It never fails open.
- *Other removals.* No product path retires a store collection or retracts rows by import today. An operation that adds either must honour `on_retract`.

### 2. A typed path as one SQL join

A typed row page with no aggregate, whose filter, select or order goes through an indexed single-valued reference, runs in the collection store as one statement. The base rows outer-join their reference index entries, then the target rows the caller may read, then the typed operands of both sides. The filter, the order, `combined`, the unresolved counts and the keyset continuation run in SQL. Python decodes and resolves only the rows of the page, and reads the `related` values of a single-valued expansion for those rows.

- **What it buys.** Time, not reach: the join is charged the same row visits as the row scan, so a page the visit budget refuses on the scan is refused on the join too. The gain is CPU time per page, which a before-and-after run on a synthetic vault of invented collections must show before the release. Today the page's followed values are charged twice, once in the aggregate and again when the page resolves; the build stops the second charge.
- **Same answers as the row scan.** An unresolved or withheld target leaves its path fields SQL NULL, so the filter keeps its three-valued logic, and `excluded_unresolved` counts what the scan counts.
- **Continuation.** A cursor binds each target's maintained query basis when its release is uniform, and the cells the caller may read when release is decided row by row.
- **What stays on the row scan, with the same answers:** every aggregate, grouped or not; grouping; many-valued `related` entries; many-valued, composite and member references; inverse reads; chains longer than two hops; a warming index; link fields; an order on `last_change`; a base collection that is not in the store; a filter or order on the raw stored reference or link value; folded and relative-date equality; a literal the store cannot compare; a field the caller reads only in part; and a row-by-row release that the store cannot test in one statement.
- **Refusals.** A reference query that runs out of time names a change that cuts the work. The build pushes the filter's base-only conjuncts into the statement's WHERE so that a narrower base filter does finish the query; until then the repair does not name it.

### 3. A row read names what refers to it

A single-row read (`get` of a row) carries `referred_by`. For each collection that declares a reference to the row's collection, an entry appears only where the caller could expand that reference as an inverse read (the conditions of inverse expansion above). The entry gives the title, ref, reference field and the count of current rows that the caller can read and that resolve to the row. Anything else adds nothing, and its absence reads as no referrer.

- *Budget.* The count reads the reference index. Under row-by-row release, counting readable rows visits at most a bounded number of rows; past it the entry says `at_least` with the number counted. While the index warms, the entry says `counting` with no number.
- *Where.* Only a single-row read carries it, not a row page or a bulk write reply, so it costs one index lookup per declaring collection per read.
- *Bound.* The list is bounded and carries `truncated` with the total.

## Rulings on the open points

1. **Silent declaration.** The automatic create path declares neither option; its `references` stays a map of field to collection, so no tool schema changes. An agent adds `unique` or `on_retract` through a revise, where the refusal of a later write names the existing row to update.
2. **Other ways to remove a target row.** None exists in the product today; see "Other removals".
3. **"Others exist" discloses.** Accepted. A refusal must happen whatever the writer can read, so it tells the writer that something depends on the row. It reveals no name, count or value, and its repair names who can lift it.
4. **Uniqueness cost on import.** An import reads the index entries for each value once, as a single write does; while the index warms, it is refused as retryable.

## Risks and trade-offs

- **A `unique` refusal names a conflicting row of the writer's own collection.** The writer reads that collection completely, as the natural-key conflict already does. It never names or depends on a target row the writer cannot read.
- **`unique` misses one pair.** A key string and a ref to an unreadable target row with an explicit identity; stated above.
- **Warm-up refuses.** Both checks refuse as retryable while their index warms. That is a short window after a restart or a reindex, and failing open would break the promise.
- **`on_retract` limits the target's writers.** Only a principal with write authority on the target declares it.

## Migration

No stored data changes. A reference gains `unique` or `on_retract` only through a create or a revise.
