# Design

## Context

Records references are soft. A write warns when a value names no target row and never refuses for it. The store writer already refuses a natural-key conflict, and every mutation requires the writer to read the whole collection. A typed query evaluates a path through a reference on the base-row path, within the row-visit budget. Governed SQL joins a child to its parent through `<field>__ref`.

`make-collections-relational` lets the silent create path declare a reference to an existing collection. This change adds the integrity options that an owner declares on a reference, and a join path for typed queries.

## Goals and non-goals

Goals:
- An owner, or an agent through a revise, can declare one-to-one and "keep rows that others depend on".
- A typed path through a reference runs in SQL instead of a Python lookup per base row, within the same row-visit budget.
- A reader finds the rows that refer to a row without knowing the schema.

Non-goals, decided:
- Cascading deletes or updates; triggers, transactions and DDL.
- `unique` on an arbitrary field set, and CHECK constraints. `unique` applies to a reference only.
- A guarantee enforced by target-side writes. Integrity is checked at the writes named below.
- Refusing an unresolved value at insert time. A reference stays soft unless an option says otherwise.

## Decisions

### 1. Integrity options on a reference

`references: {collection, key?, unique?: true, on_retract?: "refuse"}`. Without them, behaviour is unchanged. Only a create or a revise declares them; the automatic create path's `references` stays a map of field to collection and declares neither.

**`unique`.** At most one current row of the declaring collection holds a given value of the reference field, like a partial UNIQUE index in Postgres. It gives one-to-one on a reference field that is not the child's natural key.

- *Comparison form.* Each value is compared in a canonical form computed from the value alone, by a deterministic function the projection registers, as it registers the title fold: a value that parses as a row ref (`parse_row_ref`, which accepts both URI schemes, whitespace and percent-encoding) becomes that ref's canonical text; any other text becomes its NFC form. Nothing of the target, row or manifest, is read.
- *No reference.* A row whose value is null, absent or empty is exempt: the index is partial over rows that hold a value.
- *Which references.* Only a single-valued reference over one field takes `unique`. A many-valued, member or composite reference refuses it, naming the reason.
- *Limit, stated.* A key string and a row ref that name one parent are different values. The agent guidance writes the key form.
- *Index build.* The index is part of the collection's projection plan. A revise that adds `unique` first counts the current rows that repeat a value, one scan of the current table at revise time, and is refused with the count if any repeat. Otherwise it commits and installs a projection generation that builds the index in bounded batches. Until that generation is ready, every covered write to the collection is refused as retryable, naming the build. The check never scans per write and never fails open.
- *Writes checked.* Create, append, update, `bulk_upsert`, import, and a write that revives a retracted row. Every one of them already requires the writer to read the complete collection, so the refusal names the conflicting row, like `RECORD_NATURAL_KEY_CONFLICT`.
- *Declaration.* A collection without a published native projection refuses `unique`, naming the projection as missing.

**`on_retract: "refuse"`.** Declaring it needs write authority on the target collection, because it limits what the target's writers can do. It reads the reference index, which records each referring value's `match` (a serialised key or a row ref); the target row is resolved from it when the check runs. A retract of a target row (`writer.retract_record`) is refused while a current row of the declaring collection resolves to it. An update that changes a target row's natural key is refused only while some referrer holds the old key as a string; a referrer holding the row ref still resolves after the change.

- *Hiding.* The refusal names a referring collection and counts its rows only where the writer could expand that reference as an inverse read: the writer can read the collection, every field the reference reads (`admits_reference`, which covers each mapped key part) and the target's natural key (`natural_key_withheld`), the conditions of inverse expansion. It counts only referring rows the writer can read. Every other referrer folds into "others exist", with no name and no count, and the repair says that a principal who can write the referring collection can remove or change those references.
- *Index.* While the index of any protecting declaration warms, a retract or a natural-key update of a row in its target is refused as retryable, naming the warm-up and no protector. It never fails open.
- *Other removals.* No product path retires a store collection or retracts rows by import today. An operation that adds either must honour `on_retract`.

### 2. A typed path as one SQL join

A typed row page with no aggregate, whose filter, select or order goes through an indexed single-valued reference, runs in the collection store as SQL: a page, its aggregate and its boundary are a few statements over one join. The base rows outer-join their reference index entries, then the target rows the caller may read, then the typed operands of both sides. The filter, the order, `combined`, the unresolved counts and the keyset continuation run in SQL. Python decodes and resolves only the rows of the page, and reads the `related` values of a single-valued expansion for those rows.

- **What it buys.** Time, not reach. The combine pass still joins and counts every admitted base row, but in SQL instead of a Python lookup per row: the join is charged the same row visits as the row scan, so a page the visit budget refuses on the scan is refused on the join too. The gain is CPU time per page, which a before-and-after run on a synthetic vault of invented collections must show before the release. Today the page's followed values are charged twice, once in the aggregate and again when the page resolves; the build stops the second charge.
- **Same answers as the row scan.** An unresolved or withheld target leaves its path fields SQL NULL, so the filter keeps its three-valued logic, and `excluded_unresolved` counts what the scan counts.
- **Continuation.** A cursor binds each target's maintained query basis when its release is uniform, and the cells the caller may read when release is decided row by row.
- **What stays on the row scan, with the same answers:** every aggregate, grouped or not; grouping; many-valued `related` entries; many-valued, composite and member references; an inverse read alone and a field read through an inverse alias (an inverse expansion beside a forward path runs on the join, expanded per page row); a base or target collection without a published native projection; a filter or order on an array or object field; chains longer than two hops; a warming index; link fields; an order on `last_change`; a base collection that is not in the store; a filter or order on the raw stored reference or link value; folded and relative-date equality; a literal the store cannot compare; a field the caller reads only in part; and a row-by-row release that the store cannot test in one statement.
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
4. **Uniqueness cost on import.** Each imported row is one lookup in the declaring collection's own index; while the index builds, the import is refused as retryable.

## Risks and trade-offs

- **A `unique` refusal names a conflicting row of the writer's own collection,** which the writer reads completely, as the natural-key conflict already does. It reads nothing of the target.
- **`unique` treats a key string and a row ref as different values.** Stated above; one-to-one holds per stored form.
- **Adding `unique` pauses writes.** Writes to the collection are refused as retryable until the new index builds. The build runs in bounded batches, like any projection change.
- **Warm-up refuses.** A retract or re-key in a protected target is refused as retryable while a protecting index warms, naming no protector. That is a short window after a restart or a reindex, and failing open would break the promise.
- **`on_retract` limits the target's writers.** Only a principal with write authority on the target declares it.

## Migration

No stored data changes. A reference gains `unique` or `on_retract` only through a create or a revise.
