# Design

## Context

Records references are soft. A write warns when a value names no target row and never refuses for it. The store writer already refuses a natural-key conflict after reading every row, whatever the writer can read. A typed query evaluates a path through a reference on the base-row path, within the row-visit budget. Governed SQL joins a child to its parent through `<field>__ref`.

`make-collections-relational` lets the silent create path declare a reference to an existing collection. This change adds the integrity options that an owner declares on a reference, and a join path for typed queries.

## Goals and non-goals

Goals:
- An owner can declare one-to-one and "keep rows that others depend on".
- A typed path through a reference answers at a scale that the row-visit budget refuses today.

Non-goals:
- Cascading deletes or updates.
- Triggers, transactions and DDL.

## Decisions

### 1. Integrity options on a reference

`references: {collection, key?, unique?: true, on_retract?: "refuse"}`. Without them, behaviour is unchanged.

**`unique`.** At most one current row holds a given normalised value. Normalisation turns a canonical row ref that resolves into the target row's natural key, so a row ref and a key string that name one parent conflict. A row ref that resolves to nothing compares as stored. The check does not depend on resolution, because a write with an unresolved value commits. The check reads all rows, as the natural-key conflict check in the store writer does. A writer who cannot read the conflicting row gets the same refusal, which names no row. While the reference index warms, the check scans the source collection, which its row cap bounds. A revise that adds `unique` over existing duplicates is refused with their count.

**`on_retract: "refuse"`.** Declaring it needs write authority on the target collection, because it limits what the target's writers can do. Read access is not enough. A retract of a target row that current rows resolve to is refused. The refusal names the referring collections that the writer can read, and says that others exist without a count. An update that changes the natural-key value of a referred-to row is refused the same way.

### 2. A typed path as one SQL join

A typed row page whose filter, select or order goes through an indexed single-valued reference runs in the collection store as one statement. The base rows outer-join their reference index entries, then the target rows the caller may read, then the typed operands of both sides. The filter, the order, `combined`, the unresolved counts and the keyset continuation run in SQL. Python decodes and resolves only the rows of the page.

- **Same answers as the row scan.** An unresolved or withheld target leaves its path fields SQL NULL, so the filter keeps its three-valued logic. A row whose whole filter is unknown only because a hop failed is excluded and counted in `excluded_unresolved`.
- **One aggregate.** `combined`, the unresolved counts and the visit count come from one aggregate statement over the same join and snapshot as the page.
- **Continuation.** A cursor binds each target's maintained query basis when its release is uniform. When release is decided row by row, the cursor binds the cells the caller may read, so an edit to a withheld field does not stale an outside caller's cursor.
- **What stays on the row scan.** Many-valued, composite and member references, inverse reads, chains longer than two hops, a warming index, link fields, a field the caller reads only in part, and a row-by-row release that the store cannot test in one statement. A row-by-row release that it can test joins as a filter on the target rows. The scan gives the same answers within the row-visit budget.
- **Refusals.** A reference query that runs out of time names the change that can finish it, and is not marked retryable. A row field selected beside aggregates names `group_by` or a row page as the fix.
- **Analytics.** A row page may run under the analytics profile when the session runs it.

Before and after are measured on a synthetic vault of invented collections, and the result is kept as private evidence.

### 3. A row read names what refers to it

A row read (`get`, a row page with the row's id, and the record reply of a write) carries `referred_by`: for each collection that declares a reference to the row's collection and that the caller can read, its title, ref, the reference field and the count of current rows the caller can read that resolve to this row. A collection or row the caller cannot read adds nothing, and its absence reads as no referrer. The count comes from the reference index; while it warms, the entry says `counting` with no number. The list is bounded, and a bounded list carries `truncated` with the total.

The reader no longer has to know the schema to find the children of a row.

## Rulings on the open points

1. **Silent declaration.** The automatic create path accepts `unique`, because it limits only the collection being created, which has no rows yet. It refuses `on_retract`, because that limits what the target's writers can do; an owner adds it through a revise.
2. **Other ways to remove a target row.** A retire of the whole target collection is refused while a current row of a collection that declares `on_retract: "refuse"` on it resolves into it, with the same refusal. An import that replaces the target's rows checks each row it retracts or whose natural key it changes, in one pass, and refuses the import whole.
3. **"Others exist" discloses.** Accepted. A refusal must happen whatever the writer can read, so it tells the writer that something depends on the row; the natural-key upsert and `unique` already tell as much. The refusal names readable collections with their counts and adds "and others" with no name or count.
4. **Uniqueness cost on import.** An import builds the set of normalised values once from the reference index, or from one scan while the index warms, and checks each imported row against it. A single write reads the index entries for its one value.

## Risks and trade-offs

- **A `unique` refusal tells a writer that some row holds the value.** The natural-key upsert already tells the same.
- **`on_retract` limits the target's writers.** Only a principal with write authority on the target declares it.

## Migration

No stored data changes. A reference gains `unique` or `on_retract` only through a create or a revise.
