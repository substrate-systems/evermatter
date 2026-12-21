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

### 2. A typed path as one SQL join (placeholder)

A typed filter, select or ordering through a declared single-valued reference may run as one SQL join under the caller's own view. Three-valued logic stays: an unresolved hop is a SQL NULL, so a filter that is unknown because of it excludes the row and counts it in `excluded_unresolved`. `combined` comes from one aggregate over the same join. Continuation is keyset-based. Analytics row pages may use the join path. A `QUERY_TIMEOUT` or an analytics-select refusal names the route that works.

This section is a placeholder. It needs its own design, with the measured before and after on a synthetic vault of invented collections, and its own blind critic before any build.

## Open points

A critic of this change settles each point before the build:

1. **Silent declaration.** The automatic create path accepts `references`. Whether it may also declare `unique` or `on_retract` without a question is open. `on_retract` limits what the target's writers can do, so the automatic path should most likely refuse it.
2. **Other ways to remove a target row.** `on_retract: "refuse"` covers a row retract and a natural-key update. A delete of the whole target collection and an import that replaces the target's rows also leave referrers naming nothing. Each needs a decision.
3. **"Others exist" discloses.** A refusal that says other referrers exist tells the writer that a collection it cannot read refers to the row. Decide whether that disclosure is acceptable, or whether the refusal reads the same whenever any referrer is hidden.
4. **Uniqueness cost on import.** "Read every current row" for each imported row costs rows times imported rows. The check needs an index on the normalised value, or one pass for the whole import.

## Risks and trade-offs

- **A `unique` refusal tells a writer that some row holds the value.** The natural-key upsert already tells the same.
- **`on_retract` limits the target's writers.** Only a principal with write authority on the target declares it.

## Migration

No stored data changes. A reference gains `unique` or `on_retract` only through a create or a revise.
